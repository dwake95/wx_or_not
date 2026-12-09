#!/usr/bin/env python3
"""
Backfill METAR observations over the verification window.

Why this exists
---------------
The METAR parser requested `data=all` from IEM and then mapped only nine of the
fields it got back, dropping `relh` and `skyc1..4`. So the observations table
held no humidity and no cloud truth at all, even though every request had been
paying for those bytes since March. Two of the six trained selectors
(relative_humidity_2m, cloud_cover) therefore had no live truth to be verified
against, and both trained purely on NAS hindcast pairs.

The parser now reads both fields. This script re-walks the window IEM already
holds so the history matches: the insert is ON CONFLICT DO NOTHING, so dates we
already collected cost only the rows that were missing, and nothing already
stored is touched or overwritten.

Cloud cover arrives as the METAR sky-cover category mapped to the midpoint of
its octa range -- see SKY_COVER_FRACTION in the collector. That gives five
distinct truth values, which is a real limit on how well cloud_cover can ever
be verified from an ASOS, not a defect in this backfill.

Usage
-----
  backfill_metar_history.py --plan
  backfill_metar_history.py --run [--start 2026-03-15] [--limit N]
  backfill_metar_history.py --report
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.collectors.metar_collector import (
    fetch_metar_data, parse_and_store_observations)
from src.utils.database import get_db_connection

DEFAULT_START = '2026-03-15'

# IEM serves a month comfortably in one request and rate-limits bulk callers
# with HTTP 429; the collector already backs off and retries on that.
CHUNK_DAYS = 30

# The variables this backfill exists to add. Everything else in the window is
# already stored and will be skipped by ON CONFLICT DO NOTHING.
NEW_VARIABLES = ('relative_humidity_2m', 'cloud_cover')


def metar_stations(cur):
    cur.execute("""
        SELECT DISTINCT s.station_id
        FROM lattice_stations s
        JOIN observations o
          ON o.station_id = s.station_id AND o.obs_type = 'METAR'
        ORDER BY s.station_id
    """)
    return [r[0] for r in cur.fetchall()]


def chunks(start: datetime, end: datetime):
    cur = start
    while cur < end:
        nxt = min(cur + timedelta(days=CHUNK_DAYS), end)
        yield cur, nxt
        cur = nxt


def phase_plan(cur, start, end):
    stations = metar_stations(cur)
    n_chunks = len(list(chunks(start, end)))
    logger.info(f"stations : {len(stations)}")
    logger.info(f"window   : {start.date()} .. {end.date()}")
    logger.info(f"chunks   : {n_chunks} of {CHUNK_DAYS} days")
    logger.info(f"requests : {len(stations) * n_chunks}")
    return stations


def phase_run(cur, start, end, limit=None):
    stations = metar_stations(cur)
    if limit:
        stations = stations[:limit]

    total = 0
    for i, sid in enumerate(stations, 1):
        station_total = 0
        for c_start, c_end in chunks(start, end):
            rows = fetch_metar_data(sid, c_start, c_end)
            if not rows:
                logger.warning(f"[{sid}] {c_start.date()}..{c_end.date()} empty")
                continue
            n = parse_and_store_observations(rows, sid)
            station_total += n
        total += station_total
        logger.info(f"[{i}/{len(stations)} {sid}] +{station_total:,} rows "
                    f"(running {total:,})")
    logger.success(f"inserted {total:,} observation rows")
    return total


def phase_report(cur):
    cur.execute("""
        SELECT variable, count(*) AS rows,
               min(obs_time)::date AS first, max(obs_time)::date AS last,
               count(DISTINCT station_id) AS stations
        FROM observations
        WHERE variable = ANY(%s)
        GROUP BY variable ORDER BY variable
    """, (list(NEW_VARIABLES),))
    rows = cur.fetchall()
    if not rows:
        logger.error("no humidity or cloud observations stored -- backfill did "
                     "not land")
        return
    for var, n, first, last, stns in rows:
        logger.info(f"  {var:22s} {n:>9,} rows  {first} .. {last}  "
                    f"{stns} stations")

    # Cloud cover should land on the five octa midpoints and nothing else. A
    # value outside that set means the category mapping grew a case it should
    # not have.
    cur.execute("""
        SELECT value, count(*) FROM observations
        WHERE variable = 'cloud_cover' GROUP BY value ORDER BY value
    """)
    dist = cur.fetchall()
    if dist:
        logger.info("  cloud_cover value distribution:")
        for v, n in dist:
            logger.info(f"    {v:.4f}  {n:>9,}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--plan', action='store_true')
    p.add_argument('--run', action='store_true')
    p.add_argument('--report', action='store_true')
    p.add_argument('--start', default=DEFAULT_START)
    p.add_argument('--end', default=None)
    p.add_argument('--limit', type=int)
    args = p.parse_args()

    if not any((args.plan, args.run, args.report)):
        p.error('pick at least one of --plan --run --report')

    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    end = (datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc)
           if args.end else datetime.now(timezone.utc))

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if args.plan:
                phase_plan(cur, start, end)
            if args.run:
                phase_run(cur, start, end, args.limit)
            if args.report:
                phase_report(cur)


if __name__ == '__main__':
    main()
