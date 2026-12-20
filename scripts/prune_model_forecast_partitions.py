#!/usr/bin/env python3
"""
Release bulk grid data by dropping aged weekly partitions of model_forecasts.

model_forecasts is the firehose: ~50 GB/day, 2.4 billion rows, 619 GB across two
live partitions as of 2026-12-19. RETENTION_DATABASE_DAYS has been set to 30 the
whole time and nothing ever enforced it on this table, so the volume had about
16 days of runway left.

This is the job retain_station_forecasts.py was written to make safe. Its
docstring states the contract: "Bulk grid data is released by dropping whole
weekly partitions, which is instant and leaves no vacuum debt. That is only safe
if the rows we must keep have already been copied somewhere no timer touches."
The copy has been running hourly since 2026-12-06. The drop was never written.

Dropping is safe here because model_forecasts is staging, not the record. The
selector serves from forecast_station_points_canon, verify_live.py builds the
lattice from it, and both survive a partition drop by design. What a drop costs
is the ability to re-derive points at a grid cell nobody has registered yet --
so register new sites BEFORE pruning, not after.

Interlocks, in the order they are checked:
  * the DEFAULT partition is never dropped -- inserts outside every range land
    there, and without it they fail;
  * a partition whose range has not fully aged past --keep-days is kept, and
    pre-created future partitions are kept by the same rule;
  * a partition the station lift has not covered is BLOCKED, never dropped,
    whatever its age: that copy is the only thing between a drop and permanent
    loss;
  * a lift that is itself stale blocks every drop, because from the age rule's
    point of view a broken lift looks exactly like a working one.

DESTRUCTIVE and unrecoverable. Dropping is opt-in (--yes); without it this
reports what it would drop and changes nothing.

    scripts/prune_model_forecast_partitions.py                 # dry run
    scripts/prune_model_forecast_partitions.py --yes
    scripts/prune_model_forecast_partitions.py --keep-days 14 --yes
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
load_dotenv(_ROOT / '.env')

from src.utils.database import get_db_connection  # noqa: E402

PARENT = 'model_forecasts'

# Weekly partitions mean the held window oscillates between keep-days and
# keep-days + 7. At 50 GB/day, 10 days holds 502-853 GB. Shorter is cheaper and
# costs re-derivation headroom; see the module docstring on registering sites
# first. Overridable from .env so the figure lives with the other retention
# settings rather than only here.
DEFAULT_KEEP_DAYS = int(os.getenv('RETENTION_GRID_DAYS', '10'))

# If the lift has not finished a healthy run inside this window, drop nothing.
DEFAULT_MAX_LIFT_LAG_H = 24.0

# Dropping a partition needs ACCESS EXCLUSIVE on the parent, which the
# collectors never willingly release -- the first run found two backends
# inserting and one idle in transaction, and both drops timed out. DETACH
# PARTITION CONCURRENTLY is the usual answer and is unavailable here: Postgres
# refuses it outright while a DEFAULT partition exists, which this table has.
#
# So: ask with a short timeout and ask repeatedly. The timeout must stay short
# because a waiting ACCESS EXCLUSIVE request queues ahead of new inserts, so a
# long wait would stall the firehose rather than just fail to drop. Ingest comes
# in bursts, and a gap of a few seconds is all this needs.
LOCK_TIMEOUT = '5s'
RETRY_MINUTES = 45
RETRY_INTERVAL = 20.0


def classify(parts, keep_days, now, lift_through):
    """Decide each partition's fate. Pure, so the policy is testable.

    Returns a list of (partition, verdict, reason) where verdict is one of
    'drop', 'keep' or 'blocked'.
    """
    cutoff = now - timedelta(days=keep_days)
    out = []
    for p in parts:
        if p['is_default']:
            out.append((p, 'keep', 'DEFAULT partition; inserts outside every '
                                   'range land here'))
            continue
        if p['upper'] is None or p['lower'] is None:
            out.append((p, 'keep', 'unbounded partition; not a weekly range'))
            continue
        if p['lower'] <= now < p['upper']:
            # Identified by containing now, not by being the newest on the
            # list: "newest" is whatever the list happens to hold, and a
            # partial list must not be able to promote an aged partition into
            # looking like the live one.
            out.append((p, 'keep', 'the range containing now; being written to'))
            continue
        if p['upper'] > cutoff:
            age = (now - p['upper']).total_seconds() / 86400
            out.append((p, 'keep', f'range ends {p["upper"]:%Y-%m-%d}, '
                                   f'{age:+.1f} days old, inside the '
                                   f'{keep_days}-day window'))
            continue
        if lift_through is None:
            out.append((p, 'blocked', 'the station lift has never recorded a '
                                      'successful run'))
            continue
        if lift_through < p['upper']:
            out.append((p, 'blocked',
                        f'the station lift has only covered rows written up to '
                        f'{lift_through:%Y-%m-%d %H:%M}, which does not reach '
                        f'this range\'s end {p["upper"]:%Y-%m-%d}'))
            continue
        age = (now - p['upper']).total_seconds() / 86400
        out.append((p, 'drop', f'range ended {age:.1f} days ago and the lift '
                               f'covered it'))
    return out


def read_partitions(cur):
    cur.execute("""
        SELECT c.relname,
               pg_get_expr(c.relpartbound, c.oid),
               pg_total_relation_size(c.oid),
               c.reltuples::bigint
        FROM pg_class c
        JOIN pg_inherits i ON i.inhrelid = c.oid
        JOIN pg_class p ON p.oid = i.inhparent
        WHERE p.relname = %s
        ORDER BY c.relname
    """, (PARENT,))
    rows = cur.fetchall()

    out = []
    for name, bound, nbytes, reltuples in rows:
        is_default = bound is not None and 'DEFAULT' in bound
        lower = upper = None
        if not is_default and bound:
            # Pull the two literals out in Python, then let Postgres cast
            # them: their text form carries a UTC offset that shifts across
            # DST, and the server's own parser is the authority on what the
            # bound means.
            m = re.search(r"FROM \('([^']+)'\) TO \('([^']+)'\)", bound)
            if not m:
                logger.warning(f'{name}: bound {bound!r} is not a simple '
                               f'two-sided range; keeping it')
            else:
                try:
                    cur.execute('SELECT %s::timestamptz, %s::timestamptz',
                                (m.group(1), m.group(2)))
                    lower, upper = cur.fetchone()
                except Exception as exc:                      # noqa: BLE001
                    logger.warning(f'{name}: cannot read bounds ({exc}); '
                                   f'treating as unbounded, which keeps it')
        out.append({'name': name, 'lower': lower, 'upper': upper,
                    'bytes': int(nbytes or 0),
                    'rows': max(int(reltuples or 0), 0),
                    'is_default': is_default})
    return out


def lift_high_water(cur):
    """How far the station lift has examined, by created_at. None if never."""
    cur.execute("""SELECT max(window_to) FROM retention_runs
                   WHERE ok AND finished_at IS NOT NULL""")
    return (cur.fetchone() or [None])[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep-days', type=int, default=DEFAULT_KEEP_DAYS,
                    help=f'hold ranges ending inside this window '
                         f'(default {DEFAULT_KEEP_DAYS})')
    ap.add_argument('--max-lift-lag-hours', type=float,
                    default=DEFAULT_MAX_LIFT_LAG_H,
                    help='drop nothing if the lift is staler than this')
    ap.add_argument('--yes', action='store_true',
                    help='actually drop. Without this nothing is dropped.')
    ap.add_argument('--retry-minutes', type=float, default=RETRY_MINUTES,
                    help='keep asking for the lock for this long')
    ap.add_argument('--lock-timeout', default=LOCK_TIMEOUT,
                    help='how long each individual attempt waits')
    a = ap.parse_args()

    now = datetime.now(timezone.utc)
    with get_db_connection() as conn:
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute(f"SET lock_timeout = '{a.lock_timeout}'")

        parts = read_partitions(cur)
        if not parts:
            logger.error(f'{PARENT} has no partitions; is it partitioned?')
            return 1

        lift = lift_high_water(cur)
        if lift is None:
            logger.warning('the station lift has never recorded a successful '
                           'run; nothing can be dropped')
        else:
            lag = (now - lift).total_seconds() / 3600
            logger.info(f'station lift has covered rows written up to '
                        f'{lift:%Y-%m-%d %H:%M} ({lag:.1f} h ago)')
            if lag > a.max_lift_lag_hours:
                logger.error(
                    f'the station lift is {lag:.1f} h stale (limit '
                    f'{a.max_lift_lag_hours:.0f} h). Dropping nothing: an aged '
                    f'partition looks identical whether the copy ran or not. '
                    f'Fix retain_station_forecasts.py first.')
                return 1

        verdicts = classify(parts, a.keep_days, now, lift)
        total = sum(p['bytes'] for p in parts)
        logger.info(f'{PARENT}: {len(parts)} partitions, '
                    f'{total/2**30:.1f} GiB, holding {a.keep_days} days')

        drop = [(p, why) for p, v, why in verdicts if v == 'drop']
        blocked = [(p, why) for p, v, why in verdicts if v == 'blocked']
        for p, v, why in verdicts:
            if v == 'keep' and (p['rows'] or 0) == 0 and p['bytes'] < 2**20:
                continue                      # pre-created and empty; quiet
            line = f'  {v.upper():7s} {p["name"]:32s} {p["bytes"]/2**30:7.1f} GiB  {why}'
            (logger.warning if v == 'blocked' else
             logger.info if v == 'keep' else logger.success)(line)

        for p, why in blocked:
            logger.error(f'BLOCKED {p["name"]}: {why}')
        if not drop:
            logger.success('nothing to prune')
            return 1 if blocked else 0

        gib = sum(p['bytes'] for p, _ in drop) / 2**30
        if not a.yes:
            logger.info(f'dry run: pass --yes to drop. {gib:.1f} GiB would be '
                        f'reclaimed from {len(drop)} partition(s)')
            return 0

        reclaimed = 0
        deadline = time.monotonic() + a.retry_minutes * 60
        for p, _why in drop:
            attempts = 0
            while True:
                attempts += 1
                try:
                    # Its own statement, not a batch: a lock timeout on one
                    # partition must not abandon the rest.
                    cur.execute(f'DROP TABLE IF EXISTS {p["name"]}')  # noqa: S608
                    break
                except Exception as exc:                          # noqa: BLE001
                    blocked = 'lock timeout' in str(exc).lower()
                    if not blocked:
                        logger.error(f'could not drop {p["name"]}: {exc}')
                        break
                    if time.monotonic() >= deadline:
                        logger.warning(
                            f'{p["name"]}: the parent lock stayed busy for '
                            f'{a.retry_minutes:.0f} min over {attempts} '
                            f'attempts. Nothing is lost -- it stays droppable '
                            f'and the next run will try again.')
                        break
                    time.sleep(RETRY_INTERVAL)
            # Confirm it is actually gone before counting the bytes.
            cur.execute("SELECT to_regclass(%s) IS NULL", (p['name'],))
            if (cur.fetchone() or [False])[0]:
                reclaimed += p['bytes']
                logger.success(
                    f'dropped {p["name"]} ({p["bytes"]/2**30:.1f} GiB '
                    f'reclaimed) after {attempts} attempt(s)')
        logger.success(f'reclaimed {reclaimed/2**30:.1f} GiB')
        cur.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
