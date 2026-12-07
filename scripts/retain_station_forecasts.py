#!/usr/bin/env python3
"""
Lift forecast rows at protected points out of model_forecasts.

model_forecasts is a weekly-partitioned firehose: ~78.7M rows/day over ~673k
grid points, of which ~0.6% sit at a point where an observation exists. Only
that 0.6% can ever be verified, so only that 0.6% can train the selector.

Bulk grid data is released by dropping whole weekly partitions, which is
instant and leaves no vacuum debt. That is only safe if the rows we must keep
have already been copied somewhere no timer touches. This script is that copy.

Run it more often than partitions are dropped. Hourly is ample; the window is
driven off created_at with an overlap, and the insert is idempotent, so running
it twice over the same period costs time and changes nothing.

    scripts/retain_station_forecasts.py                 # incremental
    scripts/retain_station_forecasts.py --since 7d      # explicit lookback
    scripts/retain_station_forecasts.py --all           # everything on disk
    scripts/retain_station_forecasts.py --dry-run       # count, insert nothing
"""
import argparse
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

# A grid cell further than this from the protected point is not a usable
# stand-in for it. The coarsest grid we keep is GFS at 0.25 deg, whose worst
# case against our station list is 32.1 km, so 35 admits every legitimate
# match and rejects the accidental ones (Open-Meteo samples only its own
# 16-city list, leaving some protected points 40+ km from any stored cell).
DEFAULT_MAX_DISTANCE_KM = 35.0

# created_at overlap re-examined each run, so a collector still writing when
# the previous run took its high-water mark is not skipped.
OVERLAP = timedelta(hours=3)

# Fallback lookback when retention_runs is empty.
COLD_START = timedelta(days=14)

BATCH_INTERVAL = timedelta(hours=6)


def parse_since(text):
    m = re.fullmatch(r"(\d+)([hd])", text.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError("use forms like 36h or 7d")
    n, unit = int(m.group(1)), m.group(2)
    return timedelta(hours=n) if unit == "h" else timedelta(days=n)


def window_start(cur, since, do_all):
    """Where to resume from, on created_at."""
    if do_all:
        cur.execute("SELECT min(created_at) FROM model_forecasts")
        got = cur.fetchone()[0]
        return got or datetime.now(timezone.utc)
    if since:
        return datetime.now(timezone.utc) - since
    cur.execute(
        "SELECT max(window_to) FROM retention_runs WHERE ok AND window_to IS NOT NULL"
    )
    high = cur.fetchone()[0]
    if high is None:
        logger.info("no prior successful run; cold start")
        return datetime.now(timezone.utc) - COLD_START
    return high - OVERLAP


# Joining on exact float equality is correct here and not luck:
# station_grid_points.location_lat/lon were themselves selected from
# model_forecasts, so the bit patterns match by construction. Any drift means
# the mapping is stale and must be refreshed by
# sql/refresh_retention_points.sql, which is the behaviour we want -- a silent
# near-match would retain the wrong cell.
LIFT = """
INSERT INTO forecast_station_points
    (model_name, point_id, variable, init_time, valid_time,
     lead_time_hours, value, units, distance_km)
SELECT f.model_name, g.point_id, f.variable, f.init_time, f.valid_time,
       f.lead_time_hours, f.value, f.units, g.distance_km
FROM model_forecasts f
JOIN station_grid_points g
  ON  g.model_name   = f.model_name
  AND g.location_lat = f.location_lat
  AND g.location_lon = f.location_lon
WHERE f.created_at >= %s
  AND f.created_at <  %s
  AND g.distance_km <= %s
  AND f.value IS NOT NULL
ON CONFLICT (model_name, point_id, variable, init_time, valid_time)
DO NOTHING
"""

COUNT = """
SELECT count(*)
FROM model_forecasts f
JOIN station_grid_points g
  ON  g.model_name   = f.model_name
  AND g.location_lat = f.location_lat
  AND g.location_lon = f.location_lon
WHERE f.created_at >= %s
  AND f.created_at <  %s
  AND g.distance_km <= %s
  AND f.value IS NOT NULL
"""


# Models flagged archive_raw cannot be re-acquired from a public archive, so
# their COMPLETE grid is kept, not just the protected points. ECMWF open data
# is a rolling window of days; once a partition goes, that grid is gone. The
# flag lives in model_retention_policy so the list is operational data rather
# than something buried in this file.
RAW_MODELS = """
SELECT model_name FROM model_retention_policy
WHERE archive_raw AND active
ORDER BY model_name
"""

RAW_LIFT = """
INSERT INTO model_forecasts_archive
    (id, model_name, init_time, valid_time, lead_time_hours,
     location_lat, location_lon, variable, value, units, created_at)
SELECT f.id, f.model_name, f.init_time, f.valid_time, f.lead_time_hours,
       f.location_lat, f.location_lon, f.variable, f.value, f.units,
       f.created_at
FROM model_forecasts f
WHERE f.model_name = %s
  AND f.created_at >= %s
  AND f.created_at <  %s
  AND f.value IS NOT NULL
ON CONFLICT (model_name, init_time, valid_time,
             location_lat, location_lon, variable)
DO NOTHING
"""

RAW_COUNT = """
SELECT count(*) FROM model_forecasts f
WHERE f.model_name = %s
  AND f.created_at >= %s
  AND f.created_at <  %s
  AND f.value IS NOT NULL
"""


def lift_raw_models(conn, cur, start, end, dry_run):
    """Copy the full grid of irreplaceable models into model_forecasts_archive."""
    cur.execute(RAW_MODELS)
    models = [r[0] for r in cur.fetchall()]
    if not models:
        logger.info("no models flagged archive_raw; skipping full-grid lift")
        return 0
    logger.info(f"full-grid retention for {', '.join(models)}")

    total = 0
    for m in models:
        if dry_run:
            cur.execute(RAW_COUNT, (m, start, end))
            n = cur.fetchone()[0]
            logger.info(f"  {m}: would archive {n:,} grid rows")
        else:
            cur.execute(RAW_LIFT, (m, start, end))
            n = cur.rowcount
            conn.commit()
            logger.info(f"  {m}: archived {n:,} grid rows")
        total += n
    return total


def _run(conn, cur, args):
    cur.execute("SELECT count(*) FROM station_grid_points WHERE distance_km <= %s",
                (args.max_distance_km,))
    n_map = cur.fetchone()[0]
    if n_map == 0:
        logger.error("station_grid_points is empty within %.0f km -- run "
                     "sql/refresh_retention_points.sql first. Refusing to "
                     "proceed: dropping partitions after a no-op lift would "
                     "lose data.", args.max_distance_km)
        return 2

    start = window_start(cur, args.since, args.do_all)
    end = datetime.now(timezone.utc)
    logger.info(f"window {start.isoformat()} -> {end.isoformat()}  "
                f"({n_map} model-point mappings <= {args.max_distance_km:.0f} km)")

    run_id = None
    if not args.dry_run:
        cur.execute(
            """INSERT INTO retention_runs (window_from, window_to, models)
               VALUES (%s, %s, (SELECT array_agg(DISTINCT model_name)
                                FROM station_grid_points))
               RETURNING id""",
            (start, end),
        )
        run_id = cur.fetchone()[0]
        conn.commit()

    examined = retained = 0
    lo = start
    try:
        while lo < end:
            hi = min(lo + BATCH_INTERVAL, end)
            if args.dry_run:
                cur.execute(COUNT, (lo, hi, args.max_distance_km))
                n = cur.fetchone()[0]
                examined += n
                logger.info(f"  {lo:%m-%d %H:%M} -> {hi:%m-%d %H:%M}: "
                            f"would retain {n:,}")
            else:
                cur.execute(LIFT, (lo, hi, args.max_distance_km))
                n = cur.rowcount
                retained += n
                conn.commit()
                logger.info(f"  {lo:%m-%d %H:%M} -> {hi:%m-%d %H:%M}: "
                            f"retained {n:,}")
            lo = hi
    except Exception as exc:
        conn.rollback()
        if run_id is not None:
            cur.execute(
                "UPDATE retention_runs SET finished_at=now(), ok=false, note=%s "
                "WHERE id=%s", (str(exc)[:500], run_id))
            conn.commit()
        logger.exception("lift failed; retention_runs row marked not-ok")
        return 1

    raw_n = lift_raw_models(conn, cur, start, end, args.dry_run)

    if args.dry_run:
        logger.success(f"DRY RUN: {examined:,} rows would be retained at "
                       f"protected points; {raw_n:,} full-grid rows archived")
    else:
        cur.execute(
            """UPDATE retention_runs
               SET finished_at=now(), ok=true,
                   rows_examined=%s, rows_retained=%s
               WHERE id=%s""",
            (retained, retained, run_id))
        conn.commit()
        cur.execute("SELECT count(*) FROM forecast_station_points")
        n_fsp = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM model_forecasts_archive")
        n_raw = cur.fetchone()[0]
        logger.success(f"retained {retained:,} rows at protected points "
                       f"({n_fsp:,} total) and {raw_n:,} full-grid rows "
                       f"({n_raw:,} total)")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--since", type=parse_since,
                    help="lookback on created_at, e.g. 36h or 7d")
    ap.add_argument("--all", action="store_true", dest="do_all",
                    help="lift everything currently in model_forecasts")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would be lifted; insert nothing")
    ap.add_argument("--max-distance-km", type=float,
                    default=DEFAULT_MAX_DISTANCE_KM)
    args = ap.parse_args()

    if args.since and args.do_all:
        ap.error("--since and --all are mutually exclusive")

    with get_db_connection() as conn:
        conn.autocommit = False
        with conn.cursor() as cur:
            return _run(conn, cur, args)


if __name__ == "__main__":
    sys.exit(main())
