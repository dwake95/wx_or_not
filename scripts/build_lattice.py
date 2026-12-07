#!/usr/bin/env python3
"""
Build the Wx_or_0 comparison lattice.

Why this exists
---------------
The old verifier ran one model at a time and matched each observation to
whichever forecast point was nearest in space, within a 50 km / 1 h window,
with no control over lead time. Every model sits on a different grid, so no
two of them landed on the same (station, valid time, variable, lead) case.
Result: 1.28 models per situation across 103,834 scores, and nothing for a
selector to rank.

This builds the cases first. The lattice is anchored on the 37 observing
stations, because that is the only place ground truth exists. For every
(station, variable, valid_time, lead_time) cell, each model is asked for the
value at its own nearest grid point to that station. A cell is kept only when
two or more models can fill it, so every row of lattice_cases is by
construction a situation with a comparable winner.

Usage
-----
  build_lattice.py --refresh-stations --refresh-points
  build_lattice.py --build --start 2026-12-06 --end 2026-12-08
  build_lattice.py --refresh-stations --refresh-points --build --days 7
  build_lattice.py --report
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from loguru import logger

from src.utils.database import get_db_connection

# Region bounds, mirroring src/config/regions.py. Used only to label stations.
REGIONS = {
    'southern_ca': (30.0, 36.0, -122.0, -114.0),
    'colorado':    (37.0, 42.0, -110.0, -104.0),
    'great_lakes': (40.0, 48.0,  -92.0,  -78.0),
    'gulf_coast':  (26.0, 32.0,  -98.0,  -87.0),
    'pacific_nw':  (43.0, 50.0, -128.0, -116.0),
}

# A station further than this from a model's nearest grid point is not scored
# against that model at all: the comparison would be between two places.
DEFAULT_MAX_DISTANCE_KM = 25.0


def region_for(lat, lon):
    for name, (la1, la2, lo1, lo2) in REGIONS.items():
        if la1 <= lat <= la2 and lo1 <= lon <= lo2:
            return name
    return None


def refresh_stations(cur):
    """Take each station's most recent position. KCLE moved ~80 m in September,
    so 'most recent' matters and 'any' would be ambiguous."""
    cur.execute("""
        SELECT DISTINCT ON (station_id) station_id, obs_type, location_lat, location_lon
        FROM observations
        ORDER BY station_id, obs_time DESC
    """)
    rows = cur.fetchall()
    for station_id, obs_type, lat, lon in rows:
        cur.execute("""
            INSERT INTO lattice_stations (station_id, obs_type, lat, lon, region, refreshed_at)
            VALUES (%s, %s, %s, %s, %s, now())
            ON CONFLICT (station_id) DO UPDATE
              SET obs_type = EXCLUDED.obs_type, lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                  region = EXCLUDED.region, refreshed_at = now()
        """, (station_id, obs_type, lat, lon, region_for(lat, lon)))
    logger.success(f"lattice_stations: {len(rows)} stations")
    return len(rows)


def refresh_points(cur, max_km):
    """Precompute each model's nearest grid point to each station, per variable.

    Grids are static, so this is done once rather than per observation. It is
    what turns verification from a distance search into a join.
    """
    logger.info("Collecting distinct model grid points...")
    cur.execute("DROP TABLE IF EXISTS tmp_grid_points")
    cur.execute("""
        CREATE TEMP TABLE tmp_grid_points AS
        SELECT DISTINCT model_name, variable, location_lat AS lat, location_lon AS lon
        FROM model_forecasts
    """)
    cur.execute("CREATE INDEX ON tmp_grid_points (model_name, variable, lat, lon)")
    cur.execute("ANALYZE tmp_grid_points")
    cur.execute("SELECT count(*) FROM tmp_grid_points")
    logger.info(f"  {cur.fetchone()[0]:,} distinct (model, variable, point) rows")

    cur.execute("DELETE FROM lattice_model_points")
    cur.execute("""
        INSERT INTO lattice_model_points
              (model_name, variable, station_id, fcst_lat, fcst_lon, distance_km, refreshed_at)
        SELECT mv.model_name, mv.variable, s.station_id, n.lat, n.lon, n.dist, now()
        FROM lattice_stations s
        CROSS JOIN (SELECT DISTINCT model_name, variable FROM tmp_grid_points) mv
        CROSS JOIN LATERAL (
            SELECT p.lat, p.lon,
                   lattice_haversine_km(s.lat, s.lon, p.lat, p.lon) AS dist
            FROM tmp_grid_points p
            WHERE p.model_name = mv.model_name AND p.variable = mv.variable
              -- Cheap box prefilter before the trigonometry. 1.5 deg of
              -- longitude is under 130 km at these latitudes, comfortably
              -- wider than any tolerance we would accept.
              AND p.lat BETWEEN s.lat - 1.5 AND s.lat + 1.5
              AND p.lon BETWEEN s.lon - 1.5 AND s.lon + 1.5
            ORDER BY dist
            LIMIT 1
        ) n
        WHERE n.dist <= %s
    """, (max_km,))
    logger.success(f"lattice_model_points: {cur.rowcount} (model, variable, station) mappings")
    return cur.rowcount


BUILD_SQL = """
WITH
-- Observations folded onto the canon variable names and rounded to the nearest
-- model hour. METAR reports land at :51-:56, so 23:53 belongs to valid hour 00:00.
obs AS (
    SELECT o.station_id, m.canon_variable,
           date_trunc('hour', o.obs_time + interval '30 minutes') AS valid_time,
           o.obs_time, o.value,
           row_number() OVER (
               PARTITION BY o.station_id, m.canon_variable,
                            date_trunc('hour', o.obs_time + interval '30 minutes')
               ORDER BY abs(extract(epoch FROM o.obs_time
                        - date_trunc('hour', o.obs_time + interval '30 minutes')))
           ) AS rn
    FROM observations o
    JOIN lattice_obs_map m ON m.obs_variable = o.variable
    WHERE o.obs_time >= %(start)s - interval '1 hour'
      AND o.obs_time <  %(end)s   + interval '1 hour'
),
-- Model fields taken straight from the grid point mapped to each station.
fc_direct AS (
    SELECT mm.canon_variable, lp.station_id, f.model_name, f.valid_time,
           f.lead_time_hours, f.init_time, lp.distance_km, f.value
    FROM model_forecasts f
    JOIN lattice_model_map mm
      ON mm.model_variable = f.variable AND mm.derivation = 'direct'
    JOIN lattice_model_points lp
      ON lp.model_name = f.model_name AND lp.variable = f.variable
     AND lp.fcst_lat = f.location_lat AND lp.fcst_lon = f.location_lon
    WHERE f.valid_time >= %(start)s AND f.valid_time < %(end)s
),
-- Wind as u/v components, paired at the same point, init and valid time.
-- NBM carries speed directly; the GRIB models do not.
uv AS (
    SELECT u.model_name, lp.station_id, u.valid_time, u.lead_time_hours,
           u.init_time, lp.distance_km, u.value AS u, v.value AS v
    FROM model_forecasts u
    JOIN model_forecasts v
      ON v.model_name = u.model_name AND v.init_time = u.init_time
     AND v.valid_time = u.valid_time
     AND v.location_lat = u.location_lat AND v.location_lon = u.location_lon
     AND v.variable = 'v_wind_10m'
    JOIN lattice_model_points lp
      ON lp.model_name = u.model_name AND lp.variable = 'u_wind_10m'
     AND lp.fcst_lat = u.location_lat AND lp.fcst_lon = u.location_lon
    WHERE u.variable = 'u_wind_10m'
      AND u.valid_time >= %(start)s AND u.valid_time < %(end)s
),
fc_all AS (
    SELECT canon_variable, station_id, model_name, valid_time, lead_time_hours,
           init_time, distance_km, value
    FROM fc_direct
    UNION ALL
    SELECT 'wind_speed_10m', station_id, model_name, valid_time, lead_time_hours,
           init_time, distance_km, sqrt(u * u + v * v)
    FROM uv
    UNION ALL
    SELECT 'wind_direction_10m', station_id, model_name, valid_time, lead_time_hours,
           init_time, distance_km, lattice_uv_to_direction(u, v)
    FROM uv
    WHERE lattice_uv_to_direction(u, v) IS NOT NULL
),
-- One value per model per cell. Later init times win, which only matters if a
-- model ever republishes the same valid time at the same lead.
fc AS (
    SELECT * FROM (
        SELECT f.*, row_number() OVER (
                   PARTITION BY f.model_name, f.station_id, f.canon_variable,
                                f.valid_time, f.lead_time_hours
                   ORDER BY f.init_time DESC) AS rn
        FROM fc_all f
    ) z WHERE rn = 1
),
paired AS (
    SELECT f.station_id, f.canon_variable, f.valid_time, f.lead_time_hours,
           f.model_name, f.init_time, f.distance_km, o.obs_time,
           v.is_circular,
           CASE WHEN v.censor_max IS NOT NULL THEN LEAST(o.value, v.censor_max)
                ELSE o.value END AS obs_v,
           CASE WHEN v.censor_max IS NOT NULL THEN LEAST(f.value, v.censor_max)
                ELSE f.value END AS fc_v
    FROM fc f
    JOIN obs o
      ON o.station_id = f.station_id AND o.canon_variable = f.canon_variable
     AND o.valid_time = f.valid_time AND o.rn = 1
    JOIN lattice_variables v ON v.canon_variable = f.canon_variable
    WHERE NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = f.model_name
          AND (x.canon_variable IS NULL OR x.canon_variable = f.canon_variable))
),
scored AS (
    SELECT p.*,
           -- mod() rather than the modulo operator: psycopg2 reads that
           -- character as a placeholder, even inside a comment, and then
           -- refuses to mix it with named parameters.
           CASE WHEN p.is_circular
                THEN (mod((p.fc_v - p.obs_v + 540.0)::numeric, 360.0) - 180.0)::double precision
                ELSE p.fc_v - p.obs_v END AS err,
           CASE WHEN p.is_circular
                THEN lattice_angular_error(p.fc_v, p.obs_v)
                ELSE abs(p.fc_v - p.obs_v) END AS aerr
    FROM paired p
),
-- A cell is only a case if at least two models can fill it. This is the whole
-- point: no comparison, no label, no row.
kept AS (
    SELECT station_id, canon_variable, valid_time, lead_time_hours
    FROM scored
    GROUP BY 1, 2, 3, 4
    HAVING count(DISTINCT model_name) >= 2
),
final AS (
    SELECT s.* FROM scored s JOIN kept k
      ON k.station_id = s.station_id AND k.canon_variable = s.canon_variable
     AND k.valid_time = s.valid_time AND k.lead_time_hours = s.lead_time_hours
)
SELECT station_id, canon_variable, valid_time, lead_time_hours, obs_time,
       obs_v, model_name, fc_v, init_time, distance_km, err, aerr
FROM final
"""


def build(cur, start, end):
    logger.info(f"Building lattice for valid_time in [{start}, {end})")
    cur.execute("DROP TABLE IF EXISTS tmp_lattice_rows")
    cur.execute("CREATE TEMP TABLE tmp_lattice_rows AS " + BUILD_SQL,
                {'start': start, 'end': end})
    cur.execute("SELECT count(*) FROM tmp_lattice_rows")
    n_rows = cur.fetchone()[0]
    logger.info(f"  {n_rows:,} model-case rows survived pairing")
    if n_rows == 0:
        logger.warning("Nothing to insert. Either no overlap, or no forecasts in range.")
        return 0, 0

    # Cases first, so scores can reference them.
    cur.execute("""
        INSERT INTO lattice_cases
              (station_id, canon_variable, valid_time, lead_time_hours,
               observed_value, obs_time, n_models)
        SELECT station_id, canon_variable, valid_time, lead_time_hours,
               min(obs_v), min(obs_time), count(DISTINCT model_name)
        FROM tmp_lattice_rows
        GROUP BY 1, 2, 3, 4
        ON CONFLICT (station_id, canon_variable, valid_time, lead_time_hours)
        DO UPDATE SET observed_value = EXCLUDED.observed_value,
                      obs_time = EXCLUDED.obs_time,
                      n_models = EXCLUDED.n_models,
                      built_at = now()
    """)
    n_cases = cur.rowcount
    logger.info(f"  {n_cases:,} cases written")

    cur.execute("""
        INSERT INTO lattice_scores
              (case_id, model_name, forecast_value, init_time, distance_km,
               error, absolute_error, squared_error, rank_in_case)
        SELECT c.case_id, r.model_name, r.fc_v, r.init_time, r.distance_km,
               r.err, r.aerr, r.aerr * r.aerr,
               rank() OVER (PARTITION BY c.case_id ORDER BY r.aerr)
        FROM tmp_lattice_rows r
        JOIN lattice_cases c
          ON c.station_id = r.station_id AND c.canon_variable = r.canon_variable
         AND c.valid_time = r.valid_time AND c.lead_time_hours = r.lead_time_hours
        ON CONFLICT (case_id, model_name)
        DO UPDATE SET forecast_value = EXCLUDED.forecast_value,
                      init_time = EXCLUDED.init_time,
                      distance_km = EXCLUDED.distance_km,
                      error = EXCLUDED.error,
                      absolute_error = EXCLUDED.absolute_error,
                      squared_error = EXCLUDED.squared_error,
                      rank_in_case = EXCLUDED.rank_in_case
    """)
    n_scores = cur.rowcount
    logger.info(f"  {n_scores:,} scores written")

    # The label the selector trains on: who won, and by how much. A thin margin
    # means the win is noise, which the selector needs to know.
    cur.execute("""
        UPDATE lattice_cases c
        SET best_model = w.best_model, margin = w.margin
        FROM (
            SELECT case_id,
                   (array_agg(model_name ORDER BY absolute_error))[1] AS best_model,
                   CASE WHEN count(*) > 1
                        THEN (array_agg(absolute_error ORDER BY absolute_error))[2]
                           - (array_agg(absolute_error ORDER BY absolute_error))[1]
                   END AS margin
            FROM lattice_scores GROUP BY case_id
        ) w
        WHERE w.case_id = c.case_id
    """)
    logger.success(f"Lattice built: {n_cases:,} cases, {n_scores:,} scores")
    return n_cases, n_scores


def report(cur):
    print("\n--- Lattice coverage ---")
    cur.execute("""
        SELECT canon_variable, count(*) AS cases, sum(n_models) AS scores,
               round(avg(n_models)::numeric, 2) AS models_per_case,
               min(lead_time_hours) AS min_lead, max(lead_time_hours) AS max_lead
        FROM lattice_cases GROUP BY 1 ORDER BY 2 DESC
    """)
    print(f"{'variable':<22}{'cases':>9}{'scores':>9}{'models/case':>13}{'leads':>14}")
    for v, c, s, m, lo, hi in cur.fetchall():
        print(f"{v:<22}{c:>9,}{s:>9,}{m:>13}{f'{lo}-{hi}h':>14}")

    print("\n--- Skill on shared cases (all leads) ---")
    cur.execute("""
        SELECT s.model_name, c.canon_variable, count(*) AS n,
               round(avg(s.absolute_error)::numeric, 3) AS mae,
               round((count(*) FILTER (WHERE s.rank_in_case = 1)::numeric
                      / count(*) * 100), 1) AS win_pct
        FROM lattice_scores s JOIN lattice_cases c USING (case_id)
        GROUP BY 1, 2 HAVING count(*) >= 20
        ORDER BY 2, 4
    """)
    print(f"{'model':<14}{'variable':<22}{'cases':>8}{'MAE':>12}{'win %':>8}")
    for m, v, n, mae, w in cur.fetchall():
        print(f"{m:<14}{v:<22}{n:>8,}{mae:>12}{w:>8}")

    cur.execute("SELECT count(*), round(avg(n_models)::numeric,2) FROM lattice_cases")
    n, avg = cur.fetchone()
    print(f"\nTotal: {n:,} cases, {avg} models per case "
          f"(the old verifier managed 1.28)")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--refresh-stations', action='store_true')
    p.add_argument('--refresh-points', action='store_true')
    p.add_argument('--build', action='store_true')
    p.add_argument('--report', action='store_true')
    p.add_argument('--start', help='ISO date/time, inclusive')
    p.add_argument('--end', help='ISO date/time, exclusive')
    p.add_argument('--days', type=int, help='build the last N days instead of --start/--end')
    p.add_argument('--max-distance-km', type=float, default=DEFAULT_MAX_DISTANCE_KM,
                   help=f'station-to-grid-point tolerance (default {DEFAULT_MAX_DISTANCE_KM})')
    args = p.parse_args()

    if not any([args.refresh_stations, args.refresh_points, args.build, args.report]):
        p.error("nothing to do: pass --refresh-stations, --refresh-points, --build or --report")

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = 0")
            if args.refresh_stations:
                refresh_stations(cur)
            if args.refresh_points:
                refresh_points(cur, args.max_distance_km)
            if args.build:
                if args.days:
                    end = datetime.now(timezone.utc) + timedelta(days=1)
                    start = end - timedelta(days=args.days + 1)
                elif args.start and args.end:
                    start = datetime.fromisoformat(args.start)
                    end = datetime.fromisoformat(args.end)
                else:
                    p.error("--build needs --days, or both --start and --end")
                build(cur, start, end)
            if args.report:
                report(cur)


if __name__ == '__main__':
    main()
