#!/usr/bin/env python3
"""P2-3: add the provenance columns the point store needs.

Three columns:
  init_time_exact    false means the init time was stamped at collection rather
                     than read from the run. P2-7 excludes these from
                     lead-bucketed skill.
  extraction_method  how the point was taken from the grid: nearest_same_surface,
                     bilinear, api_point, or grid_lift for rows that came out of
                     model_forecasts before P2-3 existed.
  source             live, archive_backfill, grid_lift. P2-5 needs backfilled
                     rows to be distinguishable so they never land in anything
                     labelled prospective.

All three are added with a constant default, which is metadata-only on
PostgreSQL 11+ and so does not rewrite the table. The default for
init_time_exact is FALSE because 25.1M of 26.9M rows are Open-Meteo and
inexact; the 2.9M cycle-derived rows are then corrected upward in batches.

ACCESS EXCLUSIVE is needed briefly, and this table takes continuous inserts, so
the lock is requested with a short timeout and retried rather than waited on: a
queued lock request blocks every insert behind it.
"""
import argparse
import os
import sys
import time

import psycopg2
from dotenv import load_dotenv
from loguru import logger

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

LOCK_TIMEOUT = '5s'
RETRY_MINUTES = 45
RETRY_INTERVAL = 20.0
BATCH = 200_000

# Models whose init_time is derived from the run, not stamped at collection.
# Read from the roster so this never drifts from P2-2.
EXACT_SQL = """
    SELECT model_name FROM model_roster WHERE init_time_exact
"""

ADD_COLUMNS = [
    ("init_time_exact",
     "ALTER TABLE forecast_station_points "
     "ADD COLUMN IF NOT EXISTS init_time_exact boolean NOT NULL DEFAULT false"),
    ("extraction_method",
     "ALTER TABLE forecast_station_points "
     "ADD COLUMN IF NOT EXISTS extraction_method text NOT NULL DEFAULT 'grid_lift'"),
    ("source",
     "ALTER TABLE forecast_station_points "
     "ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'grid_lift'"),
]


def with_lock_retry(conn, label, sql, deadline):
    """Run one DDL statement, retrying while the ingest holds the table."""
    attempts = 0
    while True:
        attempts += 1
        try:
            with conn.cursor() as cur:
                cur.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
                cur.execute(sql)
            conn.commit()
            logger.success(f'{label}: done after {attempts} attempt(s)')
            return True
        except psycopg2.errors.LockNotAvailable:
            conn.rollback()
        except psycopg2.Error as exc:
            conn.rollback()
            if 'lock timeout' not in str(exc).lower():
                logger.error(f'{label}: {exc}')
                return False
        if time.time() > deadline:
            logger.error(f'{label}: gave up after {attempts} attempt(s); '
                         f'the ingest never yielded the lock')
            return False
        time.sleep(RETRY_INTERVAL)


def backfill_exact(conn, models):
    """Correct the cycle-derived rows upward, in one sequential pass.

    Not per model and not in batches. Both of those produce scattered reads:
    the rows of any one model are spread across the whole 8.6 GB table, so a
    bitmap index scan turns into ~84k random page reads per model, and on a
    7200 RPM disk that is about eleven minutes for even a small model -- which
    is how this first hit the 5 min statement_timeout. One sequential scan
    reads the table once and writes the 2.9M row versions as it goes.

    The index scans are disabled explicitly rather than hoped against: the
    planner's estimate is reasonable, it is the disk that makes random access
    the wrong choice here, and random_page_cost on this database is still set
    for an SSD.
    """
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = '45min'")
        cur.execute("SET LOCAL enable_bitmapscan = off")
        cur.execute("SET LOCAL enable_indexscan = off")
        cur.execute("SET LOCAL lock_timeout = '10s'")
        cur.execute("""
            UPDATE forecast_station_points
            SET init_time_exact = true
            WHERE model_name = ANY(%s) AND NOT init_time_exact
        """, (models,))
        n = cur.rowcount
    conn.commit()
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--yes', action='store_true', help='apply; otherwise report only')
    args = ap.parse_args()

    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = False

    with conn.cursor() as cur:
        cur.execute(EXACT_SQL)
        exact = [r[0] for r in cur.fetchall()]
        cur.execute("""
            SELECT count(*) FILTER (WHERE model_name = ANY(%s)),
                   count(*) FILTER (WHERE NOT (model_name = ANY(%s)))
            FROM forecast_station_points
        """, (exact, exact))
        n_exact, n_inexact = cur.fetchone()
    conn.rollback()

    logger.info(f'roster says init_time is exact for {len(exact)} models: '
                f'{", ".join(sorted(exact))}')
    logger.info(f'{n_exact:,} rows to mark exact; {n_inexact:,} stay inexact')

    if not args.yes:
        logger.info('report only; pass --yes to apply')
        return 0

    deadline = time.time() + RETRY_MINUTES * 60
    for label, sql in ADD_COLUMNS:
        if not with_lock_retry(conn, f'add {label}', sql, deadline):
            return 1

    logger.info('correcting the cycle-derived rows')
    n = backfill_exact(conn, exact)
    logger.success(f'marked {n:,} rows init_time_exact = true')
    return 0


if __name__ == '__main__':
    sys.exit(main())
