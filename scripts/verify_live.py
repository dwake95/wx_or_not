#!/usr/bin/env python3
"""
Verify the live forecast path by building comparison-lattice cases from it.

Why this replaces the old verifier
----------------------------------
run_verification.py wrote 48-442 scores/day against an ingest of ~78.7M
forecast rows/day. At that ratio nothing is ever verified, which is how an
age-based purge came to be deleting data that had never been scored.

It also scored one model at a time against whichever grid point was nearest,
with no control over lead time. Because every model sits on a different grid,
no two models landed on the same (station, variable, valid_time, lead) cell:
1.28 models per situation, so there was never anything to rank.

This builds the cases first and keeps a cell only when two or more models can
fill it, so every row is by construction a situation with a comparable
winner. Same contract as the hindcast lattice, which did 114.5M scores in
2h25m, so throughput is not the constraint it was.

Reads forecast_station_points_canon, not model_forecasts. That matters twice:
the retained store survives partition drops, and the canon view normalises
units (16 models reported temperature in K, two in Celsius) and screens
non-finite and physically impossible values.

    scripts/verify_live.py --days 2
    scripts/verify_live.py --start 2026-12-06 --end 2026-12-08
    scripts/verify_live.py --days 2 --dry-run
    scripts/verify_live.py --report
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

SOURCE = "live"

# Anything in these views is absent from the lattice without saying so, which
# is the failure mode that let 41,504 defective scores accumulate before.
PREFLIGHT = """
SELECT 'forecast' AS side, variable, units, rows FROM unmapped_forecast_units
UNION ALL
SELECT 'obs', variable, units, rows FROM unmapped_obs_units
ORDER BY 4 DESC
"""

# Why this is three staged temp tables and not one query.
#
# As a single statement with CTEs, the planner estimated rows=1 coming out of
# every CTE -- it cannot see through the canon views (view -> join to
# lattice_unit_norm -> left join to bounds -> OR-filter -> anti-join to
# exclusions). Actual cardinalities are ~33k observations and ~8k u/v pairs.
# Believing rows=1, it chose a Nested Loop with a Join Filter for the final
# scored-to-kept join, which is O(n*m) over tens of thousands of rows a side.
# The query had not finished in 560 s while each piece measured 152 ms, 1.8 s
# and 386 ms alone. Marking the CTEs MATERIALIZED did not help: that forces
# one evaluation but keeps the same wrong estimates.
#
# Writing real temp tables and running ANALYZE between stages gives the
# planner true statistics at each boundary, which is the standard remedy for
# this pathology. It also makes each stage separately measurable.

# Stage 1: observations folded onto canonical names and snapped to the nearest
# model hour. METAR reports land at :51-:56, so 23:53 belongs to valid hour
# 00:00. Where a station reports twice in an hour, the closest to the hour wins.
OBS_SQL = """
CREATE TEMP TABLE t_obs AS
SELECT station_id, canon_variable, valid_time, obs_time, value
FROM (
    SELECT o.station_id, m.canon_variable,
           date_trunc('hour', o.obs_time + interval '30 minutes') AS valid_time,
           o.obs_time, o.value,
           row_number() OVER (
               PARTITION BY o.station_id, m.canon_variable,
                            date_trunc('hour', o.obs_time + interval '30 minutes')
               ORDER BY abs(extract(epoch FROM o.obs_time
                        - date_trunc('hour', o.obs_time + interval '30 minutes')))
           ) AS rn
    FROM observations_canon o
    JOIN lattice_obs_map m ON m.obs_variable = o.variable
    WHERE o.obs_time >= %(start)s - interval '1 hour'
      AND o.obs_time <  %(end)s   + interval '1 hour'
) z
WHERE rn = 1
"""

# Stage 2: one forecast value per model per cell.
# pref=0 keeps a natively published field ahead of the same quantity derived
# from components -- 9 models carry wind direction as a field and 7 as u/v, and
# taking both would make the dedupe arbitrary. Then latest init wins.
FC_SQL = """
CREATE TEMP TABLE t_fc AS
SELECT canon_variable, station_id, model_name, valid_time, lead_time_hours,
       init_time, distance_km, point_id, value
FROM (
    SELECT f.*, row_number() OVER (
               PARTITION BY f.model_name, f.station_id, f.canon_variable,
                            f.valid_time, f.lead_time_hours
               ORDER BY f.pref, f.init_time DESC) AS rn
    FROM (
        SELECT mm.canon_variable, rp.station_id, f.model_name, f.valid_time,
               f.lead_time_hours, f.init_time, f.distance_km, f.point_id,
               f.value, 0 AS pref
        FROM forecast_station_points_canon f
        JOIN lattice_model_map mm
          ON mm.model_variable = f.variable AND mm.derivation = 'direct'
        JOIN retention_points rp
          ON rp.point_id = f.point_id AND rp.kind = 'station'
        WHERE f.valid_time >= %(start)s AND f.valid_time < %(end)s

        UNION ALL

        SELECT 'wind_speed_10m', station_id, model_name, valid_time,
               lead_time_hours, init_time, distance_km, point_id,
               sqrt(u * u + v * v), 1
        FROM t_uv

        UNION ALL

        SELECT 'wind_direction_10m', station_id, model_name, valid_time,
               lead_time_hours, init_time, distance_km, point_id,
               lattice_uv_to_direction(u, v), 1
        FROM t_uv
        WHERE lattice_uv_to_direction(u, v) IS NOT NULL
    ) f
) z
WHERE rn = 1
"""

# Stage 2a: wind components paired at the same point, init and valid time.
# Separated out so it is analyzed before stage 2 consumes it twice.
UV_SQL = """
CREATE TEMP TABLE t_uv AS
SELECT u.model_name, rp.station_id, u.valid_time, u.lead_time_hours,
       u.init_time, u.distance_km, u.point_id,
       u.value AS u, v.value AS v
FROM forecast_station_points_canon u
JOIN forecast_station_points_canon v
  ON  v.model_name = u.model_name
  AND v.point_id   = u.point_id
  AND v.init_time  = u.init_time
  AND v.valid_time = u.valid_time
  AND v.variable   = 'v_wind_10m'
JOIN retention_points rp
  ON rp.point_id = u.point_id AND rp.kind = 'station'
WHERE u.variable = 'u_wind_10m'
  AND u.valid_time >= %(start)s AND u.valid_time < %(end)s
"""

# Stage 3: pair, score, and keep only cells two or more models can fill.
# No comparison, no label, no row -- that is the whole point of the lattice.
SCORE_SQL = """
CREATE TEMP TABLE tmp_live_rows AS
WITH scored AS (
    SELECT f.station_id, f.canon_variable, f.valid_time, f.lead_time_hours,
           f.model_name, f.init_time, f.distance_km, f.point_id, o.obs_time,
           CASE WHEN v.censor_max IS NOT NULL THEN LEAST(o.value, v.censor_max)
                ELSE o.value END AS obs_v,
           CASE WHEN v.censor_max IS NOT NULL THEN LEAST(f.value, v.censor_max)
                ELSE f.value END AS fc_v,
           -- mod() rather than the modulo operator: psycopg2 reads that
           -- character as a placeholder even inside a comment.
           CASE WHEN v.is_circular
                THEN (mod(((CASE WHEN v.censor_max IS NOT NULL THEN LEAST(f.value, v.censor_max) ELSE f.value END)
                         - (CASE WHEN v.censor_max IS NOT NULL THEN LEAST(o.value, v.censor_max) ELSE o.value END)
                         + 540.0)::numeric, 360.0) - 180.0)::double precision
                ELSE (CASE WHEN v.censor_max IS NOT NULL THEN LEAST(f.value, v.censor_max) ELSE f.value END)
                   - (CASE WHEN v.censor_max IS NOT NULL THEN LEAST(o.value, v.censor_max) ELSE o.value END)
           END AS err,
           CASE WHEN v.is_circular
                THEN lattice_angular_error(
                        CASE WHEN v.censor_max IS NOT NULL THEN LEAST(f.value, v.censor_max) ELSE f.value END,
                        CASE WHEN v.censor_max IS NOT NULL THEN LEAST(o.value, v.censor_max) ELSE o.value END)
                ELSE abs((CASE WHEN v.censor_max IS NOT NULL THEN LEAST(f.value, v.censor_max) ELSE f.value END)
                       - (CASE WHEN v.censor_max IS NOT NULL THEN LEAST(o.value, v.censor_max) ELSE o.value END))
           END AS aerr
    FROM t_fc f
    JOIN t_obs o
      ON o.station_id = f.station_id
     AND o.canon_variable = f.canon_variable
     AND o.valid_time = f.valid_time
    JOIN lattice_variables v ON v.canon_variable = f.canon_variable
    WHERE NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = f.model_name
          AND (x.canon_variable IS NULL OR x.canon_variable = f.canon_variable))
)
SELECT s.*
FROM scored s
WHERE EXISTS (
    SELECT 1 FROM scored k
    WHERE k.station_id = s.station_id
      AND k.canon_variable = s.canon_variable
      AND k.valid_time = s.valid_time
      AND k.lead_time_hours = s.lead_time_hours
      AND k.model_name <> s.model_name
)
"""


def preflight(cur):
    cur.execute(PREFLIGHT)
    bad = cur.fetchall()
    if bad:
        for side, var, unit, rows in bad:
            logger.error(f"  {side}: {var} [{unit}] -- {rows:,} rows have no "
                         f"unit conversion and would be silently omitted")
        logger.error("Refusing to build. Add rows to lattice_unit_norm "
                     "(sql/create_canon_units.sql) first.")
        return False
    logger.info("preflight: every (variable, units) pair has a conversion")
    return True


def build(conn, cur, start, end, dry_run):
    logger.info(f"live lattice for valid_time in [{start}, {end})")
    params = {"start": start, "end": end}

    # Staged, with ANALYZE between each, so the planner has real statistics
    # instead of the rows=1 it guesses through the canon views.
    stages = [
        ("t_uv", UV_SQL), ("t_obs", OBS_SQL),
        ("t_fc", FC_SQL), ("tmp_live_rows", SCORE_SQL),
    ]
    for name, _ in stages:
        cur.execute(f"DROP TABLE IF EXISTS {name}")

    for name, sql in stages:
        t0 = datetime.now(timezone.utc)
        cur.execute(sql, params)
        cur.execute(f"ANALYZE {name}")
        cur.execute(f"SELECT count(*) FROM {name}")
        n = cur.fetchone()[0]
        dt = (datetime.now(timezone.utc) - t0).total_seconds()
        logger.info(f"  {name:<16}{n:>9,} rows  {dt:>6.1f}s")

    cur.execute("SELECT count(*) FROM tmp_live_rows")
    n_rows = cur.fetchone()[0]
    if n_rows == 0:
        logger.warning("nothing to insert: no cell had two or more models")
        return 0, 0

    cur.execute("""
        SELECT canon_variable, count(*) rows,
               count(DISTINCT (station_id, valid_time, lead_time_hours)) cells,
               count(DISTINCT model_name) models
        FROM tmp_live_rows GROUP BY 1 ORDER BY 2 DESC
    """)
    for var, rows, cells, models in cur.fetchall():
        logger.info(f"    {var:<22} {rows:>8,} rows  {cells:>7,} cells  "
                    f"{models} models")

    if dry_run:
        logger.success("DRY RUN: nothing written")
        return 0, 0

    # The unique key on lattice_cases is (station, variable, valid_time, lead)
    # and does NOT include source. All 28 hindcast stations are also live
    # stations, so without the WHERE guard below a live build could overwrite
    # a hindcast case. The valid-time ranges do not overlap today; that is not
    # a thing to depend on.
    cur.execute("""
        INSERT INTO lattice_cases
              (station_id, canon_variable, valid_time, lead_time_hours,
               observed_value, obs_time, n_models, source)
        SELECT station_id, canon_variable, valid_time, lead_time_hours,
               min(obs_v), min(obs_time), count(DISTINCT model_name), %s
        FROM tmp_live_rows
        GROUP BY 1, 2, 3, 4
        ON CONFLICT (station_id, canon_variable, valid_time, lead_time_hours)
        DO UPDATE SET observed_value = EXCLUDED.observed_value,
                      obs_time = EXCLUDED.obs_time,
                      n_models = EXCLUDED.n_models,
                      built_at = now()
        WHERE lattice_cases.source <> 'hindcast'
    """, (SOURCE,))
    logger.info(f"  {cur.rowcount:,} cases written")
    n_cases = cur.rowcount

    cur.execute("""
        INSERT INTO lattice_scores
              (case_id, model_name, forecast_value, init_time, distance_km,
               error, absolute_error, squared_error, rank_in_case)
        SELECT c.case_id, r.model_name, r.fc_v, r.init_time, r.distance_km,
               r.err, r.aerr, r.aerr * r.aerr,
               rank() OVER (PARTITION BY c.case_id ORDER BY r.aerr)
        FROM tmp_live_rows r
        JOIN lattice_cases c
          ON c.station_id = r.station_id AND c.canon_variable = r.canon_variable
         AND c.valid_time = r.valid_time AND c.lead_time_hours = r.lead_time_hours
         AND c.source = %s
        ON CONFLICT (case_id, model_name)
        DO UPDATE SET forecast_value = EXCLUDED.forecast_value,
                      init_time = EXCLUDED.init_time,
                      distance_km = EXCLUDED.distance_km,
                      error = EXCLUDED.error,
                      absolute_error = EXCLUDED.absolute_error,
                      squared_error = EXCLUDED.squared_error,
                      rank_in_case = EXCLUDED.rank_in_case
    """, (SOURCE,))
    n_scores = cur.rowcount
    logger.info(f"  {n_scores:,} scores written")

    # Resolve which model won, and by how much.
    #
    # This lived only in build_lattice.py, which is the one pipeline stage that
    # was never put in the crontab. The consequence was invisible for nine days:
    # verify_live kept writing cases and scores hourly, so every freshness check
    # and every row count looked healthy, while best_model stayed NULL for
    # everything after 2026-12-06 -- 630,168 cases. build_feature_store filters
    # on `best_model IS NOT NULL`, so training_cases could not advance past the
    # last time somebody ran build_lattice by hand. A full rebuild of
    # temperature_2m on 2026-12-15 reproduced exactly its previous 7,418,783
    # rows and stopped at the same date, which is what finally showed it.
    #
    # It belongs here because this function has just written the scores the
    # margin is derived from. A second job that must be remembered is a job that
    # stops, and nothing downstream of it says so.
    #
    # Recomputed over the whole window rather than only where best_model IS
    # NULL: a late-arriving model adds a score to an existing case and can
    # change who won, so a once-only resolution would freeze the first answer.
    #
    # Scoped to this run's window, which matters. The unscoped form in
    # build_lattice regroups all 42.6 M cases; cancelled after 30 minutes on
    # 2026-12-15. Bounded by valid_time, which is indexed, a day takes seconds.
    cur.execute("""
        UPDATE lattice_cases c
           SET best_model = w.best_model, margin = w.margin
          FROM (
            SELECT s.case_id,
                   (array_agg(s.model_name ORDER BY s.absolute_error))[1] AS best_model,
                   CASE WHEN count(*) > 1
                        THEN (array_agg(s.absolute_error ORDER BY s.absolute_error))[2]
                           - (array_agg(s.absolute_error ORDER BY s.absolute_error))[1]
                   END AS margin
            FROM lattice_scores s
            JOIN lattice_cases c2 ON c2.case_id = s.case_id
            WHERE c2.valid_time >= %s AND c2.valid_time < %s
            GROUP BY s.case_id
          ) w
         WHERE w.case_id = c.case_id
           AND (c.best_model IS DISTINCT FROM w.best_model
                OR c.margin  IS DISTINCT FROM w.margin)
    """, (start, end))
    logger.info(f"  {cur.rowcount:,} cases resolved (best_model, margin)")

    # The point of all this: mark retained rows as consumed so retention can
    # eventually release them. Until this ran, verified_at was never set and
    # nothing could ever be released.
    cur.execute("""
        UPDATE forecast_station_points f
           SET verified_at = now()
         FROM tmp_live_rows r
        WHERE f.model_name = r.model_name
          AND f.point_id   = r.point_id
          AND f.init_time  = r.init_time
          AND f.valid_time = r.valid_time
          AND f.verified_at IS NULL
    """)
    logger.info(f"  {cur.rowcount:,} retained rows stamped verified")
    conn.commit()
    return n_cases, n_scores


def report(cur):
    cur.execute("""
        SELECT c.canon_variable, count(DISTINCT c.case_id) cases,
               round(avg(c.n_models)::numeric, 2) models_per_case,
               count(DISTINCT c.station_id) stations,
               count(DISTINCT s.model_name) models
        FROM lattice_cases c
        JOIN lattice_scores s USING (case_id)
        WHERE c.source = %s
        GROUP BY 1 ORDER BY 2 DESC
    """, (SOURCE,))
    rows = cur.fetchall()
    if not rows:
        logger.warning("no live cases yet")
        return
    logger.info(f"{'variable':<22}{'cases':>9}{'mdl/case':>10}"
                f"{'stations':>10}{'models':>8}")
    for var, cases, mpc, st, md in rows:
        logger.info(f"{var:<22}{cases:>9,}{mpc:>10}{st:>10}{md:>8}")

    cur.execute("""
        SELECT s.model_name, count(*) n,
               round(100.0 * count(*) FILTER (WHERE s.rank_in_case = 1)
                     / count(*), 1) win_pct
        FROM lattice_scores s JOIN lattice_cases c USING (case_id)
        WHERE c.source = %s GROUP BY 1 ORDER BY 3 DESC
    """, (SOURCE,))
    logger.info("--- win rate across all live cases ---")
    for m, n, w in cur.fetchall():
        logger.info(f"  {m:<20}{n:>9,}  {w:>5}%")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--days", type=int, default=2)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    with get_db_connection() as conn:
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            if args.report:
                report(cur)
                return 0
            if not preflight(cur):
                return 2
            if args.start:
                start = datetime.fromisoformat(args.start).replace(
                    tzinfo=timezone.utc)
                end = (datetime.fromisoformat(args.end).replace(
                       tzinfo=timezone.utc) if args.end
                       else datetime.now(timezone.utc))
            else:
                end = datetime.now(timezone.utc) + timedelta(days=1)
                start = end - timedelta(days=args.days + 1)
            build(conn, cur, start, end, args.dry_run)
            report(cur)
    return 0


if __name__ == "__main__":
    sys.exit(main())
