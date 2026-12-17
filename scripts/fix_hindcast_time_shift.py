#!/usr/bin/env python3
"""
Correct the hindcast rows that landed 7-8 hours late.

scripts/ingest_hindcast_pairs.py wrote naive timestamps to CSV and COPYed them
into timestamptz columns. COPY resolved that text in the session's zone
(America/Los_Angeles), so every hindcast row is late by the UTC offset in force
on its own date: 7 hours under PDT, 8 under PST. The data spans 2024-04-01 to
2026-12-01, so both apply and a flat shift would be wrong on one side of every
transition. The inverse is

    (valid_time AT TIME ZONE 'America/Los_Angeles') AT TIME ZONE 'UTC'

which reads the stored instant as a local wall clock -- recovering the digits
the CSV actually carried -- then reinterprets those digits as UTC.

WHY TWO PASSES over lattice_cases:

The unique index (station_id, canon_variable, valid_time, lead_time_hours) is
not deferrable, and the correction maps the hourly series onto an overlapping
one, so a single UPDATE collides with rows it has not reached yet. Dropping the
index is not an option either: verify_live.py:275 does ON CONFLICT on exactly
that key and would ERROR, not skip, breaking the hourly scoring that stage 9
depends on. So the rows move out to a vacant offset first and come back after,
leaving the index enforced the whole time. The correction is computed in pass 1,
on the original timestamps -- computing it after the offset would ask
America/Los_Angeles about the year 2124.
"""
import argparse
import sys
from pathlib import Path

from loguru import logger

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from src.utils.database import get_db_connection  # noqa: E402

ZONE = 'America/Los_Angeles'
PARK = "interval '100 years'"
CORRECT = f"(({{col}} AT TIME ZONE '{ZONE}') AT TIME ZONE 'UTC')"


def counts(cur):
    cur.execute("SELECT count(*) FROM lattice_cases WHERE source='hindcast'")
    cases = cur.fetchone()[0]
    cur.execute("""
        SELECT count(*) FROM lattice_scores s
        WHERE EXISTS (SELECT 1 FROM lattice_cases c
                      WHERE c.case_id = s.case_id AND c.source='hindcast')
    """)
    return cases, cur.fetchone()[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--yes', action='store_true',
                    help='actually write; without it, counts only')
    args = ap.parse_args()

    with get_db_connection() as conn:
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
            cur.execute("SET statement_timeout='0'")
            n_cases, n_scores = counts(cur)
            logger.info(f"hindcast cases: {n_cases:,}")
            logger.info(f"hindcast scores: {n_scores:,}")

            cur.execute("""
                SELECT min(valid_time), max(valid_time),
                       count(DISTINCT (valid_time AT TIME ZONE 'America/Los_Angeles'
                                       - valid_time AT TIME ZONE 'UTC'))
                FROM lattice_cases WHERE source='hindcast'
            """)
            lo, hi, n_offsets = cur.fetchone()
            logger.info(f"span {lo} -> {hi}, {n_offsets} distinct UTC offsets "
                        "(2 confirms both PST and PDT are present)")

            if not args.yes:
                logger.warning("dry run: pass --yes to write")
                conn.rollback()
                return

            logger.info("pass 1/3: lattice_cases -> corrected, parked forward")
            cur.execute(f"""
                UPDATE lattice_cases
                   SET valid_time = {CORRECT.format(col='valid_time')} + {PARK},
                       obs_time   = {CORRECT.format(col='obs_time')} + {PARK}
                 WHERE source = 'hindcast'
            """)
            logger.success(f"  {cur.rowcount:,} rows parked")

            logger.info("pass 2/3: lattice_cases -> back from the offset")
            cur.execute(f"""
                UPDATE lattice_cases
                   SET valid_time = valid_time - {PARK},
                       obs_time   = obs_time - {PARK}
                 WHERE source = 'hindcast'
            """)
            logger.success(f"  {cur.rowcount:,} rows returned")

            logger.info("pass 3/3: lattice_scores.init_time")
            # init_time is not in any unique index here (the PK is
            # case_id, model_name), so this needs no parking.
            cur.execute(f"""
                UPDATE lattice_scores s
                   SET init_time = {CORRECT.format(col='s.init_time')}
                  FROM lattice_cases c
                 WHERE c.case_id = s.case_id AND c.source = 'hindcast'
            """)
            logger.success(f"  {cur.rowcount:,} scores corrected")

            conn.commit()
            logger.success("committed")

    # VACUUM needs its own connection outside a transaction. Not FULL: that
    # takes ACCESS EXCLUSIVE and would block verify_live.
    with get_db_connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            for t in ('lattice_cases', 'lattice_scores'):
                logger.info(f"VACUUM ANALYZE {t} (three rewrites left bloat)")
                cur.execute(f'VACUUM ANALYZE {t}')
    logger.success("done")


if __name__ == '__main__':
    main()
