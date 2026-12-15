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

from loguru import logger  # noqa: E402

from src.utils.database import get_db_connection  # noqa: E402

# The four tables P1-2 names: cases, candidates, rolling skill, verified-error
# layer. Sizes as of 2026-12-15, because the total is the thing people are
# surprised by: candidates 34 GB / 133 M rows, cases 13 GB / 34 M rows,
# error stats 959 MB, rolling 96 MB -- about 48 GB per snapshot.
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
    try:
        out = subprocess.run(['git', 'status', '--porcelain'], cwd=_ROOT,
                             capture_output=True, text=True,
                             check=True).stdout.strip()
        return bool(out)
    except Exception:  # noqa: BLE001
        return True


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


def table_stats(cur, tables) -> dict:
    out = {}
    for t in tables:
        cur.execute(f'SELECT count(*) FROM {t}')          # noqa: S608
        n = cur.fetchone()[0]
        newest = None
        col = TIME_COLUMN.get(t)
        if col:
            cur.execute(f'SELECT max({col})::text FROM {t}')  # noqa: S608
            newest = cur.fetchone()[0]
        cur.execute('SELECT pg_size_pretty(pg_total_relation_size(%s))', (t,))
        out[t] = {'rows': int(n), 'newest': newest, 'size': cur.fetchone()[0]}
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
    ap.add_argument('--allow-health-fail', action='store_true',
                    help='freeze even though the health check FAILs. Records the '
                         'failures in the release file; use only deliberately.')
    a = ap.parse_args()

    schema = 'snap_' + a.id.removeprefix('S-').replace('-', '_')
    logger.info(f'snapshot {a.id} -> schema {schema}')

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

        stats = table_stats(cur, a.tables)
        for t, s in stats.items():
            logger.info(f"  {t}: {s['rows']:,} rows, {s['size']}"
                        + (f", newest {s['newest']}" if s['newest'] else ''))

        if a.dry_run:
            logger.info('dry run: nothing copied')
            return 0

        cur.execute(f'CREATE SCHEMA {schema}')             # noqa: S608
        for t in a.tables:
            logger.info(f'copying {t} ...')
            cur.execute(f'CREATE TABLE {schema}.{t} AS SELECT * FROM public.{t}')  # noqa: S608
            conn.commit()
            logger.success(f'  {schema}.{t} created')
        # Read-only by convention; the grant makes it explicit.
        cur.execute(f'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES '
                    f'IN SCHEMA {schema} FROM PUBLIC')     # noqa: S608
        conn.commit()
        cur.close()

    model_dir = _ROOT / 'models' / 'snapshots' / a.id
    model_dir.mkdir(parents=True, exist_ok=True)
    models = model_manifest()
    for entry in models:
        shutil.copy2(_ROOT / 'models' / entry['file'], model_dir / entry['file'])
    logger.success(f'{len(models)} model files copied to {model_dir}')

    release = {
        'snapshot_id': a.id,
        'schema': schema,
        'created_at': datetime.now(timezone.utc).isoformat(),
        'git_sha': _git_sha(),
        'git_dirty': _git_dirty(),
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
    logger.info(f'consumers should read schema {schema} and models under '
                f'{model_dir.relative_to(_ROOT)}, by this id')
    return 0


if __name__ == '__main__':
    sys.exit(main())
