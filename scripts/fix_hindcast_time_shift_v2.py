#!/usr/bin/env python3
"""
Correct the hindcast rows that landed 7-8 hours late. Second attempt.

WHAT WAS WRONG WITH THE FIRST ONE (scripts/fix_hindcast_time_shift.py)

Two mistakes, both mine, and the second is the expensive one.

1. All three passes shared a single transaction, so pass 3 running long put
   passes 1 and 2 at risk: cancelling pass 3 rolls back the lattice_cases
   correction with it. Here the lattice_cases work commits on its own, before
   lattice_scores is touched.

2. I launched a 114-million-row hash join without looking at work_mem. It is
   12 MB on this server. Hashing the 38 M hindcast rows of lattice_cases needs
   well over a gigabyte, so the planner split it into on the order of a hundred
   spill batches and wrote every one to the same saturated spinning disk. Pass 1
   -- a plain seq-scan UPDATE of 37.8 M rows, no join, no spill -- took 51
   minutes. Pass 3 ran 11 hours without finishing. The fix is to give the
   session enough work_mem to hash in one batch, and to drive the update from an
   indexed key list in committed batches so progress is kept and the table is
   never held under one long transaction.

THE CORRECTION ITSELF (unchanged, it was right)

COPY resolved naive CSV text in the session's zone (America/Los_Angeles), so
every hindcast row is late by the UTC offset in force on its own date: 7 hours
under PDT, 8 under PST. The data spans 2024-04-01 to 2026-12-01, so both apply
and a flat shift would be wrong on one side of every transition. The inverse is

    (valid_time AT TIME ZONE 'America/Los_Angeles') AT TIME ZONE 'UTC'

which reads the stored instant as a local wall clock -- recovering the digits
the CSV actually carried -- then reinterprets those digits as UTC.

WHY lattice_cases STILL NEEDS TWO PASSES

The unique index (station_id, canon_variable, valid_time, lead_time_hours) is
not deferrable, and the correction maps the hourly series onto an overlapping
one, so a single UPDATE collides with rows it has not reached yet. Dropping the
index is not an option: verify_live.py:275 does ON CONFLICT on exactly that key
and would ERROR, not skip, breaking the hourly scoring stage 9 depends on. So
the rows move out to a vacant offset and come back, inside one transaction, so
the parked state is never visible to another session. The correction is computed
in pass 1, on the original timestamps -- computing it after the offset would ask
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

# Enough to hash the 38 M-row hindcast side in one batch instead of ~100 spill
# batches. The box has 94 GB with 64 GB free, so a single session taking 4 GB is
# not close to a risk; the 12 MB default is what cost us 11 hours.
WORK_MEM = '4GB'

# lattice_scores is driven off its primary key (case_id, model_name), so a
# case_id range is an index range scan. 2 M keys per batch keeps each
# transaction to a couple of minutes.
BATCH = 2_000_000


def session_setup(cur):
    cur.execute("SET TIME ZONE 'UTC'")
    cur.execute("SET statement_timeout='0'")
    cur.execute(f"SET work_mem='{WORK_MEM}'")


def fix_cases(conn):
    """Passes 1 and 2, in one transaction of their own, then commit."""
    with conn.cursor() as cur:
        session_setup(cur)
        cur.execute("SELECT count(*) FROM lattice_cases WHERE source='hindcast'")
        logger.info(f"hindcast cases: {cur.fetchone()[0]:,}")

        cur.execute("""
            SELECT min(valid_time), max(valid_time),
                   count(DISTINCT (valid_time AT TIME ZONE 'America/Los_Angeles'
                                   - valid_time AT TIME ZONE 'UTC'))
            FROM lattice_cases WHERE source='hindcast'
        """)
        lo, hi, n_offsets = cur.fetchone()
        logger.info(f"span {lo} -> {hi}, {n_offsets} distinct UTC offsets "
                    "(2 confirms both PST and PDT are present)")

        logger.info("cases pass 1/2: corrected, parked forward")
        cur.execute(f"""
            UPDATE lattice_cases
               SET valid_time = {CORRECT.format(col='valid_time')} + {PARK},
                   obs_time   = {CORRECT.format(col='obs_time')} + {PARK}
             WHERE source = 'hindcast'
        """)
        logger.success(f"  {cur.rowcount:,} rows parked")

        logger.info("cases pass 2/2: back from the offset")
        cur.execute(f"""
            UPDATE lattice_cases
               SET valid_time = valid_time - {PARK},
                   obs_time   = obs_time - {PARK}
             WHERE source = 'hindcast'
        """)
        logger.success(f"  {cur.rowcount:,} rows returned")
    conn.commit()
    logger.success("lattice_cases committed -- this is now banked, whatever "
                   "happens to the scores pass")


def fix_scores(conn):
    """
    lattice_scores.init_time, in committed case_id batches.

    The hindcast case_ids go into an unlogged table first, so each batch is an
    index range scan over the primary key rather than a re-hash of the whole
    38 M-row set. Unlogged because it is scratch: losing it to a crash costs one
    cheap rebuild, and it keeps 300 MB of WAL off a disk that is the bottleneck.
    """
    with conn.cursor() as cur:
        session_setup(cur)
        logger.info("building the hindcast case_id list")
        cur.execute("DROP TABLE IF EXISTS hindcast_case_ids")
        cur.execute("""
            CREATE UNLOGGED TABLE hindcast_case_ids AS
            SELECT case_id FROM lattice_cases WHERE source = 'hindcast'
        """)
        n_ids = cur.rowcount
        cur.execute("ALTER TABLE hindcast_case_ids ADD PRIMARY KEY (case_id)")
        cur.execute("SELECT min(case_id), max(case_id) FROM hindcast_case_ids")
        lo, hi = cur.fetchone()
    conn.commit()
    logger.success(f"  {n_ids:,} case_ids, range {lo:,} .. {hi:,}")

    total = 0
    start = lo
    while start <= hi:
        end = start + BATCH - 1
        with conn.cursor() as cur:
            session_setup(cur)
            cur.execute(f"""
                UPDATE lattice_scores s
                   SET init_time = {CORRECT.format(col='s.init_time')}
                  FROM hindcast_case_ids h
                 WHERE h.case_id = s.case_id
                   AND s.case_id BETWEEN %s AND %s
            """, (start, end))
            n = cur.rowcount
        conn.commit()
        total += n
        pct = 100.0 * (end - lo + 1) / max(hi - lo + 1, 1)
        logger.info(f"  case_id {start:,}..{end:,}: {n:,} scores "
                    f"({total:,} so far, {min(pct, 100.0):.1f}% of the range)")
        start = end + 1
    logger.success(f"  {total:,} scores corrected")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--yes', action='store_true',
                    help='actually write; without it, counts only')
    ap.add_argument('--skip-cases', action='store_true',
                    help='lattice_cases is already corrected and committed; '
                         'do only lattice_scores')
    ap.add_argument('--skip-scores', action='store_true')
    args = ap.parse_args()

    if not args.yes:
        with get_db_connection() as conn, conn.cursor() as cur:
            session_setup(cur)
            cur.execute("SELECT count(*) FROM lattice_cases WHERE source='hindcast'")
            logger.info(f"hindcast cases: {cur.fetchone()[0]:,}")
            logger.warning("dry run: pass --yes to write")
        return

    with get_db_connection() as conn:
        conn.autocommit = False
        if not args.skip_cases:
            fix_cases(conn)
        if not args.skip_scores:
            fix_scores(conn)

    # VACUUM needs its own connection outside a transaction. Not FULL: that
    # takes ACCESS EXCLUSIVE and would block verify_live.
    with get_db_connection() as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            for t in ('lattice_cases', 'lattice_scores'):
                logger.info(f"VACUUM ANALYZE {t} (the rewrites left bloat)")
                cur.execute(f'VACUUM ANALYZE {t}')
    logger.success("done")


if __name__ == '__main__':
    main()
