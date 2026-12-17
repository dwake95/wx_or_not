#!/usr/bin/env python3
"""
Ingest the NAS hindcast forecast/observation pairs into the comparison lattice.

Why this exists
---------------
The live Postgres path can only verify forecasts whose valid time has already
passed, and the forecast table was rebuilt on 2026-12-06, so it holds a few
hours of verifiable history. That is not enough for a hindcast.

/mnt/nas/weather-data/hindcast/pairs/ holds 25.7 M forecast/observation pairs
for 5 models over 28 ASOS stations, 2024-04-01 to 2026-12-15, already
station-anchored with forecast and observation side by side. On temperature
alone that is 6.6 M cells with two or more models, 2.40 models per cell.
Those files are read only -- this script never writes to the NAS.

The pairs land in the same lattice_cases / lattice_scores tables the live path
uses, tagged source='hindcast', so one schema serves both and the selector
trains on a single table.

Usage
-----
  ingest_hindcast_pairs.py --register
  ingest_hindcast_pairs.py --stage
  ingest_hindcast_pairs.py --build temperature_2m
  ingest_hindcast_pairs.py --build all
  ingest_hindcast_pairs.py --report
"""
import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from loguru import logger

from src.utils.database import get_db_connection

PAIRS_DIR = Path('/mnt/nas/weather-data/hindcast/pairs')
MODELS = ['GFS', 'HRRR', 'AIFS', 'GEFS_MEAN', 'IFS_ENS_CTRL']

# Written to the data drive, not /tmp: the root filesystem has under 20 GB free
# and the staging CSVs run to a few GB.
WORK_DIR = Path('/data/weather/tmp/hindcast_stage')

# Station coordinates from the IEM ASOS metadata shipped alongside the pairs
# (raw/siting/iem_*_ASOS.geojson, retrieved 2026-12-04). Embedded so the
# lattice can be rebuilt when the NAS is not mounted.
STATIONS = {
    'BFI': (47.5300, -122.3000, 'pacific_nw',  'Seattle/Boeing Field, WA'),
    'BTR': (30.5372,  -91.1469, 'gulf_coast',  'Baton Rouge/Ryan, LA'),
    'BVU': (35.9475, -114.8611, None,          'Boulder City, NV'),
    'CMI': (40.0324,  -88.2755, 'great_lakes', 'Champaign/Willard, IL'),
    'EDC': (30.3926,  -97.5621, None,          'Austin Executive, TX'),
    'EDW': (34.9054, -117.8837, 'southern_ca', 'Edwards AFB, CA'),
    'ELN': (47.0330, -120.5307, 'pacific_nw',  'Ellensburg/Bowers, WA'),
    'FEW': (41.1333, -104.8672, None,          'Cheyenne FEW, WY'),
    'GZH': (31.4158,  -87.0441, 'gulf_coast',  'Evergreen, AL'),
    'HII': (34.5711, -114.3583, None,          'Lake Havasu City, AZ'),
    'LXV': (39.2281, -106.3161, 'colorado',    'Leadville/Lake Co., CO'),
    'LXY': (31.6412,  -96.5145, None,          'Mexia Limestone, TX'),
    'MNH': (39.2231, -104.6422, 'colorado',    'Monument/Elbert, CO'),
    'MOP': (43.6217,  -84.7372, 'great_lakes', 'Mount Pleasant, MI'),
    'MWC': (43.1104,  -88.0344, 'great_lakes', 'Milwaukee/Lawrence, WI'),
    'OLZ': (42.6831,  -91.9760, 'great_lakes', 'Oelwein, IA'),
    'PQL': (30.4636,  -88.5319, 'gulf_coast',  'Pascagoula, MS'),
    'PUB': (38.2900, -104.4983, 'colorado',    'Pueblo Memorial, CO'),
    'PWK': (42.1208,  -87.9047, 'great_lakes', 'Palwaukee, IL'),
    'RIL': (39.5263, -107.7269, 'colorado',    'Rifle/Garfield Rgnl, CO'),
    'SAN': (32.7339, -117.1845, 'southern_ca', 'San Diego/Lindbergh, CA'),
    'SFF': (47.6828, -117.3226, 'pacific_nw',  'Spokane/Felts Field, WA'),
    'SMO': (34.0210, -118.4471, 'southern_ca', 'Santa Monica Muni, CA'),
    'SMP': (47.2767, -121.3372, 'pacific_nw',  'Stampede Pass, WA'),
    'TME': (29.8050,  -95.8979, None,          'Houston Executive, TX'),
    'TSP': (35.1350, -118.4392, 'southern_ca', 'Tehachapi, CA'),
    'TTD': (45.5510, -122.4098, 'pacific_nw',  'Portland/Troutdale, OR'),
    'VPZ': (41.4540,  -87.0071, 'great_lakes', 'Valparaiso, IN'),
}

# canon_variable -> (forecast column, observation column, unit, circular, censor, note)
PAIR_VARIABLES = {
    'temperature_2m':       ('f_t2m',   'o_t2m',   'K',       False, None,
                             '2 m air temperature.'),
    'dewpoint_2m':          ('f_td2m',  'o_td2m',  'K',       False, None,
                             '2 m dewpoint.'),
    'relative_humidity_2m': ('f_rh',    'o_rh',    'percent', False, None,
                             'Relative humidity, 0-100.'),
    'wind_speed_10m':       ('f_wspd',  'o_wspd',  'm s**-1', False, None,
                             '10 m wind speed.'),
    'wind_gust_10m':        ('f_gust',  'o_gust',  'm s**-1', False, None,
                             'Wind gust. Observations are only reported when a '
                             'gust occurs, so absence is not zero.'),
    'cloud_cover':          ('f_cloud', 'o_cloud', 'fraction', False, None,
                             'Total cloud cover as a 0-1 fraction.'),
}

STAGE_COLUMNS = ['station', 'valid_time', 'lead_h', 'model'] + [
    c for v in PAIR_VARIABLES.values() for c in (v[0], v[1])
]


def register(cur):
    logger.info("Registering hindcast stations and variables...")
    for sid, (lat, lon, region, name) in STATIONS.items():
        cur.execute("""
            INSERT INTO lattice_stations (station_id, obs_type, lat, lon, region, refreshed_at)
            VALUES (%s, 'ASOS_HINDCAST', %s, %s, %s, now())
            ON CONFLICT (station_id) DO UPDATE
              SET obs_type = EXCLUDED.obs_type, lat = EXCLUDED.lat,
                  lon = EXCLUDED.lon, region = EXCLUDED.region, refreshed_at = now()
        """, (sid, lat, lon, region))
    logger.success(f"  {len(STATIONS)} hindcast stations registered")

    for canon, (fcol, ocol, unit, circular, censor, note) in PAIR_VARIABLES.items():
        cur.execute("""
            INSERT INTO lattice_variables (canon_variable, unit, is_circular, censor_max, notes)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (canon_variable) DO UPDATE
              SET unit = EXCLUDED.unit, is_circular = EXCLUDED.is_circular,
                  censor_max = EXCLUDED.censor_max,
                  notes = COALESCE(lattice_variables.notes, '') || ' ' || EXCLUDED.notes
        """, (canon, unit, circular, censor, note))
    logger.success(f"  {len(PAIR_VARIABLES)} pair variables registered")

    cur.execute("""
        ALTER TABLE lattice_cases
          ADD COLUMN IF NOT EXISTS source varchar(20) NOT NULL DEFAULT 'live'
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS lattice_cases_source ON lattice_cases (source)")
    logger.success("  lattice_cases.source present")


def to_csv(model):
    """Convert one model's pairs parquet to a CSV the server can COPY."""
    import pyarrow.parquet as pq
    import pyarrow as pa
    import pyarrow.csv as pacsv
    import pyarrow.compute as pc

    src = PAIRS_DIR / f'{model}.parquet'
    dst = WORK_DIR / f'{model}.csv'
    cols = ['station', 'valid_time', 'lead_h'] + [
        c for v in PAIR_VARIABLES.values() for c in (v[0], v[1])
    ]
    t = pq.read_table(src, columns=cols)

    # Drop rows where no variable has both sides: they can never make a case.
    usable = None
    for fcol, ocol, *_ in PAIR_VARIABLES.values():
        both = pc.and_(pc.is_valid(t[fcol]), pc.is_valid(t[ocol]))
        usable = both if usable is None else pc.or_(usable, both)
    t = t.filter(usable)

    # valid_time is timestamp[ns] in the parquet -- naive, and UTC by
    # construction in build_pairs.py. pyarrow renders a naive timestamp with no
    # zone marker, and COPY then resolves that text in the SESSION's TimeZone.
    # This server runs America/Los_Angeles, so every row landed 7 or 8 hours
    # late depending on daylight saving. Casting to a UTC-aware type attaches
    # the zone WITHOUT moving the instant (the epoch integers are unchanged)
    # and makes pyarrow emit a trailing Z, which COPY reads unambiguously
    # whatever the session zone is.
    vt = t.column('valid_time').cast(pa.timestamp('ns', tz='UTC'))
    t = t.set_column(t.schema.get_field_index('valid_time'), 'valid_time', vt)

    t = t.append_column('model', pa.array([model] * t.num_rows, pa.string()))
    t = t.select(STAGE_COLUMNS)
    pacsv.write_csv(t, dst, write_options=pacsv.WriteOptions(include_header=False))
    return dst, t.num_rows


def stage(cur):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    cols_ddl = ",\n            ".join(
        ['station varchar(10)', 'valid_time timestamptz', 'lead_h double precision',
         'model varchar(30)'] +
        [f'{c} double precision' for v in PAIR_VARIABLES.values() for c in (v[0], v[1])])
    cur.execute("DROP TABLE IF EXISTS lattice_pairs_stage")
    # UNLOGGED: this is a rebuildable staging table, so WAL for it is wasted work.
    cur.execute(f"CREATE UNLOGGED TABLE lattice_pairs_stage (\n            {cols_ddl}\n        )")

    total = 0
    for model in MODELS:
        if not (PAIRS_DIR / f'{model}.parquet').exists():
            logger.warning(f"{model}: no pairs file, skipping")
            continue
        logger.info(f"{model}: converting...")
        path, n = to_csv(model)
        logger.info(f"{model}: {n:,} usable rows -> {path.stat().st_size / 1e9:.2f} GB, copying...")
        with open(path, 'r') as fh:
            cur.copy_expert(
                f"COPY lattice_pairs_stage ({','.join(STAGE_COLUMNS)}) FROM STDIN WITH CSV", fh)
        os.unlink(path)
        total += n
        logger.success(f"{model}: staged ({total:,} rows so far)")

    cur.execute("CREATE INDEX ON lattice_pairs_stage (station, valid_time, lead_h)")
    cur.execute("ANALYZE lattice_pairs_stage")
    logger.success(f"lattice_pairs_stage: {total:,} rows")
    return total


BUILD_ONE = """
WITH long AS (
    SELECT s.station, s.valid_time, s.lead_h::int AS lead_h, s.model,
           s.{fcol} AS f, s.{ocol} AS o
    FROM lattice_pairs_stage s
    WHERE s.{fcol} IS NOT NULL AND s.{ocol} IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM lattice_exclusions x
          WHERE x.model_name = s.model
            AND (x.canon_variable IS NULL OR x.canon_variable = %(canon)s))
),
-- A cell is a case only when two or more models can fill it. Everything the
-- selector learns from comes out of this HAVING clause.
kept AS (
    SELECT station, valid_time, lead_h
    FROM long GROUP BY 1, 2, 3 HAVING count(DISTINCT model) >= 2
),
final AS (
    SELECT l.* FROM long l JOIN kept k
      ON k.station = l.station AND k.valid_time = l.valid_time AND k.lead_h = l.lead_h
)
SELECT * FROM final
"""


def build_variable(cur, canon):
    fcol, ocol = PAIR_VARIABLES[canon][0], PAIR_VARIABLES[canon][1]
    logger.info(f"[{canon}] pairing...")
    cur.execute("DROP TABLE IF EXISTS tmp_hc_rows")
    cur.execute("CREATE UNLOGGED TABLE tmp_hc_rows AS "
                + BUILD_ONE.format(fcol=fcol, ocol=ocol), {'canon': canon})
    cur.execute("SELECT count(*) FROM tmp_hc_rows")
    n = cur.fetchone()[0]
    logger.info(f"[{canon}] {n:,} model-case rows")
    if n == 0:
        cur.execute("DROP TABLE IF EXISTS tmp_hc_rows")
        return 0, 0
    cur.execute("CREATE INDEX ON tmp_hc_rows (station, valid_time, lead_h)")
    cur.execute("ANALYZE tmp_hc_rows")

    cur.execute("""
        INSERT INTO lattice_cases
              (station_id, canon_variable, valid_time, lead_time_hours,
               observed_value, obs_time, n_models, source)
        SELECT station, %(canon)s, valid_time, lead_h,
               min(o), min(valid_time), count(DISTINCT model), 'hindcast'
        FROM tmp_hc_rows GROUP BY station, valid_time, lead_h
        ON CONFLICT (station_id, canon_variable, valid_time, lead_time_hours)
        DO UPDATE SET observed_value = EXCLUDED.observed_value,
                      n_models = EXCLUDED.n_models, source = 'hindcast',
                      built_at = now()
    """, {'canon': canon})
    n_cases = cur.rowcount
    logger.info(f"[{canon}] {n_cases:,} cases")

    cur.execute("""
        INSERT INTO lattice_scores
              (case_id, model_name, forecast_value, init_time, distance_km,
               error, absolute_error, squared_error, rank_in_case)
        SELECT c.case_id, r.model, r.f,
               r.valid_time - make_interval(hours => r.lead_h), 0.0,
               r.f - r.o, abs(r.f - r.o), (r.f - r.o) * (r.f - r.o),
               rank() OVER (PARTITION BY c.case_id ORDER BY abs(r.f - r.o))
        FROM tmp_hc_rows r
        JOIN lattice_cases c
          ON c.station_id = r.station AND c.canon_variable = %(canon)s
         AND c.valid_time = r.valid_time AND c.lead_time_hours = r.lead_h
        ON CONFLICT (case_id, model_name)
        DO UPDATE SET forecast_value = EXCLUDED.forecast_value,
                      error = EXCLUDED.error,
                      absolute_error = EXCLUDED.absolute_error,
                      squared_error = EXCLUDED.squared_error,
                      rank_in_case = EXCLUDED.rank_in_case
    """, {'canon': canon})
    n_scores = cur.rowcount
    logger.info(f"[{canon}] {n_scores:,} scores")

    cur.execute("""
        UPDATE lattice_cases c
        SET best_model = w.best_model, margin = w.margin
        FROM (
            SELECT s.case_id,
                   (array_agg(s.model_name ORDER BY s.absolute_error))[1] AS best_model,
                   (array_agg(s.absolute_error ORDER BY s.absolute_error))[2]
                 - (array_agg(s.absolute_error ORDER BY s.absolute_error))[1] AS margin
            FROM lattice_scores s JOIN lattice_cases cc USING (case_id)
            WHERE cc.canon_variable = %(canon)s AND cc.source = 'hindcast'
            GROUP BY s.case_id
        ) w
        WHERE w.case_id = c.case_id
    """, {'canon': canon})
    cur.execute("DROP TABLE IF EXISTS tmp_hc_rows")
    logger.success(f"[{canon}] done: {n_cases:,} cases, {n_scores:,} scores")
    return n_cases, n_scores


def report(cur):
    print("\n=== Lattice, by source ===")
    cur.execute("""
        SELECT source, canon_variable, count(*) AS cases, sum(n_models) AS scores,
               round(avg(n_models)::numeric, 2) AS models_per_case,
               min(valid_time)::date AS first, max(valid_time)::date AS last
        FROM lattice_cases GROUP BY 1, 2 ORDER BY 1, 3 DESC
    """)
    print(f"{'source':<10}{'variable':<22}{'cases':>11}{'scores':>12}"
          f"{'mdl/case':>10}  {'span'}")
    for src, v, c, s, m, f, l in cur.fetchall():
        print(f"{src:<10}{v:<22}{c:>11,}{s:>12,}{m:>10}  {f} to {l}")

    print("\n=== Head to head on shared cases ===")
    cur.execute("""
        SELECT c.canon_variable, s.model_name, count(*) AS n,
               round(avg(s.absolute_error)::numeric, 3) AS mae,
               round(sqrt(avg(s.squared_error))::numeric, 3) AS rmse,
               round(avg(s.error)::numeric, 3) AS bias,
               round((count(*) FILTER (WHERE s.rank_in_case = 1)::numeric
                      / count(*) * 100), 1) AS win_pct
        FROM lattice_scores s JOIN lattice_cases c USING (case_id)
        WHERE c.source = 'hindcast'
        GROUP BY 1, 2 HAVING count(*) >= 1000
        ORDER BY 1, 4
    """)
    print(f"{'variable':<22}{'model':<15}{'cases':>11}{'MAE':>9}{'RMSE':>9}"
          f"{'bias':>9}{'win %':>8}")
    for v, m, n, mae, rmse, bias, w in cur.fetchall():
        print(f"{v:<22}{m:<15}{n:>11,}{mae:>9}{rmse:>9}{bias:>9}{w:>8}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--register', action='store_true')
    p.add_argument('--stage', action='store_true')
    p.add_argument('--build', metavar='VARIABLE',
                   help="canon variable to build, or 'all'")
    p.add_argument('--report', action='store_true')
    args = p.parse_args()

    if not any([args.register, args.stage, args.build, args.report]):
        p.error("nothing to do")

    with get_db_connection() as conn:
        conn.autocommit = False
        with conn.cursor() as cur:
            # Belt and braces with the Z marker above: if any future writer
            # emits a naive timestamp again, it is at least resolved as UTC
            # rather than as whatever zone the server happens to run in.
            cur.execute("SET TIME ZONE 'UTC'")
            cur.execute("SET statement_timeout = 0")
            cur.execute("SET work_mem = '512MB'")
            cur.execute("SET maintenance_work_mem = '1GB'")
            if args.register:
                register(cur)
                conn.commit()
            if args.stage:
                stage(cur)
                conn.commit()
            if args.build:
                todo = list(PAIR_VARIABLES) if args.build == 'all' else [args.build]
                for canon in todo:
                    if canon not in PAIR_VARIABLES:
                        p.error(f"unknown variable {canon}; "
                                f"choose from {', '.join(PAIR_VARIABLES)}")
                    build_variable(cur, canon)
                    conn.commit()
            if args.report:
                report(cur)


if __name__ == '__main__':
    main()
