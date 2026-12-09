#!/usr/bin/env python3
"""
Partition maintenance for model_forecasts: create ahead, drop behind.

Retention on a multi-billion-row staging table cannot be done with DELETE --
a single model-day delete did not finish in 10 minutes on this hardware,
because every removed row must be unlinked from six indexes. Dropping a
partition is a catalogue operation and returns the space immediately.

Weekly partitions. The longest verification window in the system is 14 days
(GEFS publishes to 240 h, plus p99 processing lag and margin), so a partition
whose newest possible row is older than KEEP_DAYS has certainly been verified
or will never be. Rows that cannot be re-acquired from a public archive live
in model_forecasts_archive and are untouched by this.

Default is a dry run; pass --execute to actually create and drop.
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

PARENT = "model_forecasts"
KEEP_DAYS = 21          # 14-day verification window rounded up to whole weeks
WEEKS_AHEAD = 8


def week_start(d: date) -> date:
    return d - timedelta(days=d.isoweekday() - 1)


def existing(cur):
    cur.execute(
        """
        SELECT c.relname,
               pg_get_expr(c.relpartbound, c.oid) AS bound
        FROM pg_class c
        JOIN pg_inherits i ON i.inhrelid = c.oid
        WHERE i.inhparent = %s::regclass
        ORDER BY c.relname
        """,
        (PARENT,),
    )
    return cur.fetchall()


# A partition may only be dropped once every row in it that sits at a protected
# point has been copied into forecast_station_points by
# scripts/retain_station_forecasts.py. This is checked exactly rather than
# inferred from run timestamps: the lift windows on created_at while partitions
# are bounded on the partition key, so a backfill can put an old key in a new
# window and any timestamp-based inference would be wrong in the unsafe
# direction.
# The coordinate match is a 1e-6 degree (~0.11 m) range, not equality, and here
# that is safety-critical rather than merely correct. This query is the guard
# that authorises dropping a 74 GB partition: it counts rows at a protected
# point that have NOT yet been copied to forecast_station_points. An exact
# float match made the un-copied Open-Meteo METAR rows invisible to it after
# their coordinates drifted in the last two decimal places on 2026-12-07, so it
# would have returned zero unretained and approved the drop -- deleting the
# only copy of forecasts that had never been lifted. A tolerance that cannot
# reach a neighbouring grid cell is strictly safer here than an equality that
# can silently match nothing. See the comment in retain_station_forecasts.py.
UNRETAINED = """
SELECT count(*)
FROM {part} f
JOIN station_grid_points g
  ON  g.model_name = f.model_name
  AND g.location_lat BETWEEN f.location_lat - 1e-6 AND f.location_lat + 1e-6
  AND g.location_lon BETWEEN f.location_lon - 1e-6 AND f.location_lon + 1e-6
LEFT JOIN forecast_station_points r
  ON  r.model_name = f.model_name
  AND r.point_id   = g.point_id
  AND r.variable   = f.variable
  AND r.init_time  = f.init_time
  AND r.valid_time = f.valid_time
WHERE g.distance_km <= %s
  AND f.value IS NOT NULL
  AND r.model_name IS NULL
"""

MAX_DISTANCE_KM = 35.0


def unretained_rows(cur, part, max_km=MAX_DISTANCE_KM):
    """Rows in `part` at a protected point that the lift has not copied yet."""
    cur.execute(UNRETAINED.format(part=part), (max_km,))
    return cur.fetchone()[0]


# Second condition on dropping: models flagged archive_raw cannot be
# re-acquired from any public archive, so their complete grid -- not just the
# protected points -- must already be in model_forecasts_archive.
UNARCHIVED_RAW = """
SELECT count(*)
FROM {part} f
JOIN model_retention_policy p
  ON p.model_name = f.model_name AND p.archive_raw AND p.active
LEFT JOIN model_forecasts_archive a
  ON  a.model_name   = f.model_name
  AND a.init_time    = f.init_time
  AND a.valid_time   = f.valid_time
  AND a.location_lat = f.location_lat
  AND a.location_lon = f.location_lon
  AND a.variable     = f.variable
WHERE f.value IS NOT NULL
  AND a.model_name IS NULL
"""


def unarchived_raw_rows(cur, part):
    """Full-grid rows of irreplaceable models not yet copied out of `part`."""
    cur.execute(UNARCHIVED_RAW.format(part=part))
    return cur.fetchone()[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--keep-days", type=int, default=KEEP_DAYS)
    args = ap.parse_args()
    mode = "EXECUTE" if args.execute else "DRY RUN"

    logger.info("=" * 64)
    logger.info(f"PARTITION MAINTENANCE [{mode}] keep={args.keep_days}d")
    logger.info("=" * 64)

    created = dropped = skipped = 0
    cutoff = week_start(date.today() - timedelta(days=args.keep_days))

    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '600s'")

        # --- create ahead so an insert never lands in DEFAULT ---
        wk = week_start(date.today())
        for _ in range(WEEKS_AHEAD):
            name = f"model_forecasts_w{wk.strftime('%G%V')}"
            cur.execute("SELECT to_regclass(%s)", (name,))
            if cur.fetchone()[0] is None:
                sql = (f'CREATE TABLE {name} PARTITION OF {PARENT} '
                       f"FOR VALUES FROM ('{wk}') TO ('{wk + timedelta(days=7)}')")
                if args.execute:
                    cur.execute(sql); conn.commit()
                    logger.success(f"created {name} [{wk} .. {wk + timedelta(days=7)})")
                else:
                    logger.info(f"would create {name}")
                created += 1
            wk += timedelta(days=7)

        # --- drop behind ---
        for name, bound in existing(cur):
            if bound is None or "DEFAULT" in (bound or ""):
                continue
            # bound looks like: FOR VALUES FROM ('2026-11-17...') TO ('2026-11-24...')
            try:
                upper = bound.split("TO (")[1].split("'")[1][:10]
                upper_d = date.fromisoformat(upper)
            except (IndexError, ValueError):
                logger.warning(f"{name}: cannot parse bound {bound!r}, skipping")
                continue
            if upper_d <= cutoff:
                pending = unretained_rows(cur, name)
                raw_pending = unarchived_raw_rows(cur, name)
                if pending or raw_pending:
                    logger.error(
                        f"{name}: REFUSING to drop - {pending:,} rows at "
                        f"protected points not in forecast_station_points, "
                        f"{raw_pending:,} full-grid rows of irreplaceable "
                        f"models not in model_forecasts_archive. Run "
                        f"scripts/retain_station_forecasts.py --all first.")
                    skipped += 1
                    continue
                if args.execute:
                    cur.execute(f"DROP TABLE {name}"); conn.commit()
                    logger.success(f"dropped {name} (ended {upper_d}, "
                                   f"retention verified)")
                else:
                    logger.info(f"would drop {name} (ended {upper_d}, "
                                f"retention verified)")
                dropped += 1

        # --- the DEFAULT partition should stay empty; warn if not ---
        # resolve the DEFAULT partition by catalogue rather than by a
        # guessed name -- it is model_forecasts_new_default on this database.
        cur.execute(
            """
            SELECT c.relname FROM pg_class c
            JOIN pg_inherits i ON i.inhrelid = c.oid
            WHERE i.inhparent = %s::regclass
              AND pg_get_expr(c.relpartbound, c.oid) LIKE '%%DEFAULT%%'
            """,
            (PARENT,),
        )
        row = cur.fetchone()
        n = 0
        if row:
            cur.execute(f"SELECT count(*) FROM {row[0]}")
            n = cur.fetchone()[0]
        if n:
            logger.warning(f"{row[0]} holds {n:,} rows - a weekly "
                           f"partition was missing when those arrived")
        cur.close()

    logger.info("=" * 64)
    logger.info(f"created={created} dropped={dropped} skipped={skipped} cutoff={cutoff}")
    return 1 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())
