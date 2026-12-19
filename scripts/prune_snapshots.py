#!/usr/bin/env python3
"""Snapshot retention: keep the newest N, drop the rest.

Policy: KEEP = 2. One snapshot is what consumers read; the second is what they
fall back to when the newest turns out to be wrong. A third has never been
asked for and costs ~48 GB.

Why a policy at all. A snapshot is a physical copy -- Postgres has no cheap
copy-on-write for this -- so each one is roughly the size of the feature store.
Unbounded snapshot growth on this disk has already blocked work once.

Pinning. A release manifest may set "do_not_prune" to a reason string, and a
pinned snapshot is never dropped, at any --keep. A pin does not spend a keep
slot: retention keeps the newest N *unpinned* snapshots alongside every pinned
one, because counting the pin inside the window would evict the current
snapshot to preserve a superseded one. The cost is explicit -- each pin is a
standing ~48 GB -- so the pinned total is logged every run. To unpin, edit the
manifest; there is deliberately no flag for it.

DESTRUCTIVE. Dropping is opt-in (--yes). Without it this reports what it would
drop and changes nothing, because a snapshot that something is still reading is
indistinguishable from one that is merely old -- the release file records who
it was cut for, not who is currently reading it.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

from src.utils.database import get_db_connection  # noqa: E402

KEEP = 2
REL_DIR = _ROOT / 'releases'


def db_snapshots(cur) -> dict:
    """Every snapshot actually present in the database, by schema name.

    Read from the database, not from releases/: a release file can be deleted,
    moved or never written, and the bytes on disk are what the retention policy
    is about. Orphans -- present in the database with no release file -- are
    reported separately rather than silently pruned, because an orphan is as
    likely to be a release file someone lost as a snapshot nobody wants.
    """
    out: dict = {}
    cur.execute("""
        SELECT schema_name FROM information_schema.schemata
        WHERE schema_name ~ '^snap_[0-9]{4}_[0-9]{2}_[0-9]{2}'
    """)
    for (s,) in cur.fetchall():
        cur.execute("""SELECT COALESCE(sum(pg_total_relation_size(c.oid)),0)
                       FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                       WHERE n.nspname=%s AND c.relkind IN ('r','p','m')""", (s,))
        out[s] = {'layout': 'schema', 'bytes': int(cur.fetchone()[0]),
                  'objects': [s]}

    cur.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema='public'
          AND table_name ~ '^snap_[0-9]{4}_[0-9]{2}_[0-9]{2}__'
    """)
    for (t,) in cur.fetchall():
        prefix = t.split('__', 1)[0]
        e = out.setdefault(prefix, {'layout': 'public_prefix', 'bytes': 0,
                                    'objects': []})
        cur.execute("SELECT pg_total_relation_size(%s)", ('public.' + t,))
        e['bytes'] += int(cur.fetchone()[0])
        e['objects'].append('public.' + t)
    return out


def pin_reason(d: dict) -> str | None:
    """Why this snapshot must not be pruned, or None.

    Two spellings are honored. The canonical one is a top-level "do_not_prune",
    either a reason string or true. The second is data_correction.do_not_delete,
    which is where the first such marker was written by hand -- as prose, before
    this script read any marker at all. It is honored so that the manifest which
    motivated the pin is protected exactly as it was written, with no edit
    needed to make it take effect.
    """
    v = d.get('do_not_prune')
    if isinstance(v, str) and v.strip():
        return v.strip()
    if v is True:
        return 'pinned (no reason recorded)'
    legacy = (d.get('data_correction') or {}).get('do_not_delete')
    if isinstance(legacy, str) and legacy.strip():
        return legacy.strip()
    return None


def plan(present, rel: dict, keep: int) -> tuple[list, list, list]:
    """Split the snapshots into (pinned, keep, drop).

    Pure, so the policy can be tested without a database. Newest first, by the
    manifest's created_at when known and otherwise by schema name, which embeds
    the date and orders correctly as a string.
    """
    def key(s):
        return (rel.get(s, {}).get('created_at') or '', s)

    ordered = sorted(present, key=key, reverse=True)
    pinned = [s for s in ordered if rel.get(s, {}).get('pinned')]
    spent = set(pinned)
    unpinned = [s for s in ordered if s not in spent]
    return pinned, unpinned[:keep], unpinned[keep:]


def releases() -> dict:
    out = {}
    for p in sorted(REL_DIR.glob('S-*.json')) if REL_DIR.exists() else []:
        try:
            d = json.loads(p.read_text())
        except Exception as exc:                              # noqa: BLE001
            logger.warning(f'{p.name}: unreadable ({exc})')
            continue
        schema = d.get('schema') or (d.get('table_prefix') or '').rstrip('_')
        out[schema or p.stem] = {'path': p, 'id': d.get('snapshot_id', p.stem),
                                 'created_at': d.get('created_at', ''),
                                 'pruned_at': d.get('pruned_at'),
                                 'pinned': pin_reason(d)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', type=int, default=KEEP)
    ap.add_argument('--yes', action='store_true',
                    help='actually drop. Without this nothing is dropped.')
    ap.add_argument('--include-orphans', action='store_true',
                    help='also drop snapshots with no release file')
    a = ap.parse_args()

    rel = releases()
    with get_db_connection() as conn:
        cur = conn.cursor()
        present = db_snapshots(cur)
        if not present:
            logger.info('no snapshots present in the database')
            return 0

        pinned, keep, drop = plan(present, rel, a.keep)

        total = sum(present[s]['bytes'] for s in present)
        logger.info(f'{len(present)} snapshot(s), {total/2**30:.1f} GiB total; '
                    f'policy keeps {a.keep} unpinned'
                    + (f' plus {len(pinned)} pinned' if pinned else ''))
        for s in pinned:
            logger.success(f'  PINNED {s}  {present[s]["bytes"]/2**30:6.1f} GiB'
                           f'   {rel[s]["pinned"].splitlines()[0][:110]}')
        for s in keep:
            logger.success(f'  KEEP  {s}  {present[s]["bytes"]/2**30:6.1f} GiB'
                           + ('' if s in rel else '   (no release file)'))
        if pinned:
            held = sum(present[s]['bytes'] for s in pinned)
            logger.info(f'{held/2**30:.1f} GiB is held by {len(pinned)} pin(s) '
                        f'and will not be reclaimed by any --keep. Unpin by '
                        f'removing "do_not_prune" from the manifest.')
        for s in drop:
            orphan = s not in rel
            verb = 'DROP ' if (a.yes and (not orphan or a.include_orphans)) else 'would drop'
            logger.warning(f'  {verb} {s}  {present[s]["bytes"]/2**30:6.1f} GiB'
                           + ('   (ORPHAN, needs --include-orphans)' if orphan else ''))

        if not drop:
            logger.success('nothing to prune')
            return 0
        if not a.yes:
            logger.info('dry run: pass --yes to drop. '
                        f'{sum(present[s]["bytes"] for s in drop)/2**30:.1f} GiB '
                        f'would be reclaimed')
            return 0

        reclaimed = 0
        for s in drop:
            if rel.get(s, {}).get('pinned'):
                # plan() already excluded these. Checked again because the cost
                # of a wrong answer here is unrecoverable and the check is free.
                logger.error(f'refusing to drop pinned snapshot {s}')
                continue
            if s not in rel and not a.include_orphans:
                continue
            e = present[s]
            if e['layout'] == 'schema':
                cur.execute(f'DROP SCHEMA IF EXISTS {s} CASCADE')  # noqa: S608
            else:
                for obj in e['objects']:
                    cur.execute(f'DROP TABLE IF EXISTS {obj}')     # noqa: S608
            conn.commit()
            reclaimed += e['bytes']
            logger.success(f'dropped {s} ({e["bytes"]/2**30:.1f} GiB)')
            # Mark the release file rather than deleting it: the manifest is the
            # record of what a past figure was computed on, and that record
            # outlives the bytes.
            r = rel.get(s)
            if r:
                d = json.loads(r['path'].read_text())
                d['pruned_at'] = __import__('datetime').datetime.now(
                    __import__('datetime').timezone.utc).isoformat()
                d['pruned_note'] = ('Tables dropped by the retention policy. '
                                    'This manifest is kept as the record of '
                                    'what was frozen; the data is gone.')
                r['path'].write_text(json.dumps(d, indent=2, sort_keys=True,
                                                default=str))
        logger.success(f'reclaimed {reclaimed/2**30:.1f} GiB')
        cur.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
