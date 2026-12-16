#!/usr/bin/env python3
"""Freeze a versioned snapshot of the feature store (P1-2).

Consumers -- the Navy N6 test, the DOE hindcast, TotalEnergies analyses, any
number quoted in a proposal -- read a named snapshot, never the live tables.
The reason is on the record: on 2026-12-14 the wind feature store was rebuilt in
the middle of an N6 export. That was not bad luck. build_feature_store.py
--build DELETEs a variable and re-INSERTs it, so any reader spanning that window
sees a table that is missing rows it had a moment ago, and a reader cannot tell
that from a table that never had them.

A snapshot is a physical copy in its own schema. Postgres has no cheap
copy-on-write for this, so the cost is real -- see --dry-run before you run it.

Rules, from the P1 plan:
  - Rebuilds go to the live tables and the next snapshot. A snapshot in use is
    never rewritten; this script refuses to touch a schema that exists.
  - The health check must pass before a freeze. Snapshotting a pipeline you
    know to be stale just preserves the staleness behind a version number.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pickle
import shutil
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

import psycopg2  # noqa: E402
from loguru import logger  # noqa: E402

from src.utils.database import get_db_connection  # noqa: E402

# The four tables P1-2 names: cases, candidates, rolling skill, verified-error
# layer. Sizes as of 2026-12-15, because the total is the thing people are
# surprised by: candidates 34 GB / 133 M rows, cases 13 GB / 34 M rows,
# error stats 959 MB, rolling 96 MB -- about 48 GB per snapshot.
# Only these two carry per-case history worth trimming. The rolling and
# error-statistic tables are small and are always copied whole: a trimmed skill
# history is not comparable with an untrimmed one, which is the kind of
# mismatch nobody notices until two numbers disagree.
TRIMMABLE = ('training_cases', 'training_candidates')

DEFAULT_TABLES = [
    'training_cases',
    'training_candidates',
    'lattice_model_rolling',
    'lattice_model_error_stats',
]

# Tables carrying a valid_time, for the "newest row" line in the release file.
TIME_COLUMN = {
    'training_cases': 'valid_time',
    'lattice_model_rolling': 'as_of_date',
    'lattice_model_error_stats': 'as_of_date',
}


def _git_sha() -> str:
    try:
        return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=_ROOT,
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception as exc:  # noqa: BLE001
        return f'unknown ({exc})'


def _git_dirty() -> bool:
    """Was the CODE uncommitted when this snapshot was cut?

    Excludes the snapshot's own outputs. S-2026-12-16 recorded git_dirty=True
    whose only cause was the untracked releases/ and models/snapshots/
    directories that the same run had just created -- the flag was reporting
    the snapshot's existence back to itself. The question it is meant to answer
    is whether the code that produced the snapshot was committed, so paths the
    snapshot writes are not evidence either way.
    """
    ignore = ('releases/', 'models/snapshots/', 'logs/', 'output/')
    try:
        out = subprocess.run(['git', 'status', '--porcelain'], cwd=_ROOT,
                             capture_output=True, text=True,
                             check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return True
    for line in out.splitlines():
        path = line[3:].strip().strip('"')
        if not path.startswith(ignore):
            return True
    return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def run_health_check() -> dict:
    """Run P1-1 and return its report. A FAIL blocks the freeze by default."""
    proc = subprocess.run(
        [sys.executable, str(_ROOT / 'scripts' / 'health' / 'check_pipeline.py')],
        capture_output=True, text=True)
    report_path = _ROOT / 'output' / 'health' / f'{date.today().isoformat()}.json'
    report = {}
    if report_path.exists():
        report = json.loads(report_path.read_text())
    return {'exit_code': proc.returncode,
            'n_fail': report.get('n_fail'),
            'n_warn': report.get('n_warn'),
            'n_checks': report.get('n_checks'),
            'failures': [f['check'] for f in report.get('findings', [])
                         if f.get('status') == 'FAIL'],
            'report_path': str(report_path)}


def estimate_rows(cur, qualified: str) -> int:
    """Planner estimate, summed over partitions if the relation is partitioned.

    A partitioned PARENT carries reltuples = -1 until it is analyzed directly,
    and autovacuum never does that because the parent holds no rows itself --
    the same trap that left the retention guard in pipeline_health_alert.py
    unable to fire for months. So: sum the children when there are children.
    """
    cur.execute("""
        SELECT COALESCE(NULLIF(sum(c.reltuples), -1), 0)::bigint
        FROM pg_class c
        JOIN pg_inherits i ON i.inhrelid = c.oid
        WHERE i.inhparent = %s::regclass
    """, (qualified,))
    child = cur.fetchone()[0]
    if child and child > 0:
        return int(child)
    cur.execute("SELECT GREATEST(reltuples, 0)::bigint FROM pg_class "
                "WHERE oid = %s::regclass", (qualified,))
    return int(cur.fetchone()[0])


def table_stats(cur, tables, schema: str = 'public',
                exact: bool = True, override: dict | None = None) -> dict:
    """Row counts and sizes, for `schema`.

    exact=False uses planner estimates. --dry-run wants that: an exact
    count(*) on training_candidates reads all 133 M rows and 34 GB, which
    blew the 5 min statement_timeout and is a silly price for a size preview.

    The real run counts the COPY, not the live table, and counts it exactly.
    That is not just cheaper (the pages are hot from CREATE TABLE AS) -- it is
    the only count worth recording. A count of the live table is taken at a
    different instant from the copy, so it can disagree with what was actually
    frozen, and a manifest that disagrees with its own snapshot is worse than
    one with no counts at all.
    """
    out = {}
    override = override or {}
    for t in tables:
        q = override.get(t) or f'{schema}.{t}'
        if exact:
            cur.execute(f'SELECT count(*) FROM {q}')      # noqa: S608
            n, estimated = int(cur.fetchone()[0]), False
        else:
            n, estimated = estimate_rows(cur, q), True
        newest = None
        col = TIME_COLUMN.get(t)
        if col:
            cur.execute(f'SELECT max({col})::text FROM {q}')  # noqa: S608
            newest = cur.fetchone()[0]
        cur.execute('SELECT pg_size_pretty(pg_total_relation_size(%s))', (q,))
        out[t] = {'rows': n, 'rows_estimated': estimated,
                  'newest': newest, 'size': cur.fetchone()[0]}
    return out


def model_manifest() -> list:
    """Every selector pickle, with its hash and the provenance pickled inside."""
    out = []
    for p in sorted((_ROOT / 'models').glob('*.pkl')):
        entry = {'file': p.name, 'sha256': _sha256(p), 'bytes': p.stat().st_size}
        try:
            d = pickle.load(p.open('rb'))
            if isinstance(d, dict):
                entry.update({
                    'variable': d.get('variable'),
                    'holdout': d.get('holdout'),
                    'objective': d.get('objective'),
                    'train_on': d.get('train_on'),
                    'n_train_cases': d.get('n_train_cases'),
                    'results': d.get('results'),
                })
        except Exception as exc:  # noqa: BLE001
            # Recorded, not hidden: a model whose provenance cannot be read is
            # a model whose results cannot be attributed.
            entry['provenance_error'] = str(exc)
        out.append(entry)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--id', default=f'S-{date.today().isoformat()}',
                    help='snapshot id, e.g. S-2026-12-16')
    ap.add_argument('--tables', nargs='*', default=DEFAULT_TABLES)
    ap.add_argument('--dry-run', action='store_true',
                    help='report what would be copied, and how large, without '
                         'copying anything')
    ap.add_argument('--since', default=None, metavar='YYYY-MM-DD',
                    help='SLIM snapshot: copy only training_cases (and their '
                         'candidates) with valid_time >= this date. The rolling '
                         'and error-statistic tables are always copied whole -- '
                         'they are small and a trimmed skill history is not '
                         'comparable with an untrimmed one. What was trimmed is '
                         'recorded in the release file.')
    ap.add_argument('--allow-health-fail', action='store_true',
                    help='freeze even though the health check FAILs. Records the '
                         'failures in the release file; use only deliberately.')
    a = ap.parse_args()

    schema = 'snap_' + a.id.removeprefix('S-').replace('-', '_')
    logger.info(f'snapshot {a.id} -> schema {schema}')

    # Captured before the run writes anything, so the flag describes the tree
    # the snapshot was cut FROM rather than the tree the snapshot created.
    git_sha, git_dirty = _git_sha(), _git_dirty()

    health = run_health_check()
    if health['exit_code'] != 0:
        logger.error(f"health check FAILED: {health['failures']}")
        if not (a.allow_health_fail or a.dry_run):
            logger.error('refusing to freeze a pipeline that is failing its own '
                         'checks; fix them or pass --allow-health-fail')
            return 2
    else:
        logger.success(f"health check passed ({health['n_checks']} checks)")

    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name = %s",
                    (schema,))
        if cur.fetchone():
            logger.error(f'{schema} already exists; a snapshot in use is never '
                         f'rewritten. Use a new --id.')
            return 3
        # The fallback layout has to be checked for existence too, or a rerun
        # after a privilege error would append to half-copied tables.
        cur.execute("SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema='public' AND table_name LIKE %s",
                    (schema + '\\_\\_%',))
        if cur.fetchone():
            logger.error(f'public.{schema}__* tables already exist; a snapshot '
                         f'in use is never rewritten. Use a new --id.')
            return 3

        # A 34 GB CREATE TABLE AS does not finish inside the 5 min default,
        # and neither does an exact count of 133 M rows. Raising it here is not
        # papering over slowness: a snapshot copy is inherently long, and a
        # timeout mid-copy throws away the work and leaves a half-built schema
        # behind. Scoped to this session only.
        cur.execute("SET statement_timeout = '6h'")

        preview = table_stats(cur, a.tables, exact=False)
        for t, s in preview.items():
            logger.info(f"  {t}: ~{s['rows']:,} rows (estimate), {s['size']}"
                        + (f", newest {s['newest']}" if s['newest'] else ''))

        if a.dry_run:
            logger.info('dry run: nothing copied')
            return 0

        # A schema is the clean contract -- "read schema snap_YYYY_MM_DD" -- but
        # it needs CREATE on the database, which the application role does not
        # have and does not otherwise need. Rather than fail on a privilege the
        # job does not require, fall back to prefixed tables in public and
        # RECORD WHICH LAYOUT WAS USED, so a consumer is never left guessing
        # where the snapshot is. Grant CREATE ON DATABASE to get the schema
        # layout; nothing else changes.
        layout = 'schema'
        try:
            cur.execute(f'CREATE SCHEMA {schema}')         # noqa: S608
            conn.commit()
        except psycopg2.errors.InsufficientPrivilege:
            conn.rollback()
            layout = 'public_prefix'
            logger.warning(f'no CREATE on this database; falling back to '
                           f'public.{schema}__* tables. Grant CREATE ON '
                           f'DATABASE weather_dev to use the schema layout.')

        # Re-apply after the branch above. A plain SET belongs to the
        # transaction that issued it, so the rollback in that handler silently
        # reverted statement_timeout to the 5 min default -- and the first 13 GB
        # CREATE TABLE AS then died on it. The symptom (a timeout) pointed at
        # the copy; the cause was a rollback three lines earlier.
        cur.execute("SET statement_timeout = '6h'")
        conn.commit()

        def target(t: str) -> str:
            return f'{schema}.{t}' if layout == 'schema' else f'public.{schema}__{t}'

        trim = {'applied': bool(a.since), 'since': a.since,
                'trimmed_tables': [], 'untrimmed_tables': list(a.tables)}
        if a.since:
            trim['trimmed_tables'] = [t for t in a.tables if t in TRIMMABLE]
            trim['untrimmed_tables'] = [t for t in a.tables if t not in TRIMMABLE]
            trim['note'] = ('Rows before --since are absent from this snapshot. '
                            'Any figure computed on it is computed on the '
                            'retained period only.')

        for t in a.tables:
            where = ''
            if a.since and t == 'training_cases':
                where = cur.mogrify(' WHERE valid_time >= %s::timestamptz',
                                    (a.since,)).decode()
            elif a.since and t == 'training_candidates':
                where = cur.mogrify(
                    ' WHERE case_id IN (SELECT case_id FROM public.training_cases'
                    ' WHERE valid_time >= %s::timestamptz)', (a.since,)).decode()
            logger.info(f'copying {t}{" (trimmed)" if where else ""} ...')
            cur.execute(f'CREATE TABLE {target(t)} AS '      # noqa: S608
                        f'SELECT * FROM public.{t}{where}')
            conn.commit()
            logger.success(f'  {target(t)} created')

        # CREATE TABLE AS copies ROWS. It does not copy indexes, constraints,
        # defaults or statistics. S-2026-12-16 was cut with zero indexes
        # against the nine on its source tables, which left any consumer
        # joining 42 M cases to 137 M candidates on an unindexed case_id --
        # the snapshot was complete and effectively unusable at the same time.
        # Replicated here rather than left to the reader, because a consumer
        # who adds their own indexes is modifying a frozen artefact.
        for t in a.tables:
            cur.execute("""
                SELECT indexname, indexdef FROM pg_indexes
                WHERE schemaname='public' AND tablename=%s
                ORDER BY indexname
            """, (t,))
            for idx_name, idx_def in cur.fetchall():
                # Index names are database-wide for uniqueness purposes within
                # a schema, so the copy's indexes need their own names.
                new_name = f'{schema}__{idx_name}'[:63]
                sql_idx = idx_def.replace(f' INDEX {idx_name} ',
                                          f' INDEX {new_name} ')
                sql_idx = sql_idx.replace(f' ON public.{t} ',
                                          f' ON {target(t)} ')
                if f' ON {target(t)} ' not in sql_idx:
                    logger.warning(f'  could not retarget index {idx_name}; '
                                   f'skipped. Definition: {idx_def}')
                    continue
                logger.info(f'  index {new_name} ...')
                cur.execute(sql_idx)
                conn.commit()
        logger.success('indexes replicated from the source tables')

        if layout == 'schema':
            cur.execute(f'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES '
                        f'IN SCHEMA {schema} FROM PUBLIC')   # noqa: S608
        else:
            for t in a.tables:
                cur.execute(f'REVOKE INSERT, UPDATE, DELETE, TRUNCATE '
                            f'ON {target(t)} FROM PUBLIC')   # noqa: S608
        conn.commit()

        # Count what was frozen, from the frozen copy. See table_stats.
        stats = {}
        for t in a.tables:
            one = table_stats(cur, [t], schema='', exact=True,
                              override={t: target(t)})
            stats.update(one)
        for t, st in stats.items():
            logger.info(f"  frozen {t}: {st['rows']:,} rows, {st['size']}"
                        + (f", newest {st['newest']}" if st['newest'] else ''))
        cur.close()

    model_dir = _ROOT / 'models' / 'snapshots' / a.id
    model_dir.mkdir(parents=True, exist_ok=True)
    models = model_manifest()
    for entry in models:
        shutil.copy2(_ROOT / 'models' / entry['file'], model_dir / entry['file'])
    logger.success(f'{len(models)} model files copied to {model_dir}')

    release = {
        'snapshot_id': a.id,
        'schema': schema if layout == 'schema' else None,
        'layout': layout,
        'table_prefix': None if layout == 'schema' else f'{schema}__',
        'read_from': ([f'{schema}.{t}' for t in a.tables] if layout == 'schema'
                      else [f'public.{schema}__{t}' for t in a.tables]),
        'trim': trim,
        'created_at': datetime.now(timezone.utc).isoformat(),
        'git_sha': git_sha,
        'git_dirty': git_dirty,
        'tables': stats,
        'models': models,
        'model_dir': str(model_dir.relative_to(_ROOT)),
        'health': health,
    }
    rel_dir = _ROOT / 'releases'
    rel_dir.mkdir(exist_ok=True)
    rel_path = rel_dir / f'{a.id}.json'
    rel_path.write_text(json.dumps(release, indent=2, sort_keys=True, default=str))
    logger.success(f'release written to {rel_path}')
    # Name the ACTUAL relations. The earlier version of this line always said
    # "read schema <name>", which is false under the public_prefix fallback --
    # it would send a consumer looking for a schema that does not exist, which
    # is precisely the ambiguity the layout field was added to remove.
    if layout == 'schema':
        logger.info(f'consumers should read schema {schema} and models under '
                    f'{model_dir.relative_to(_ROOT)}, by this id')
    else:
        logger.info(f'consumers should read tables public.{schema}__* '
                    f'(layout=public_prefix) and models under '
                    f'{model_dir.relative_to(_ROOT)}, by this id')
        for t in a.tables:
            logger.info(f'    public.{schema}__{t}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
