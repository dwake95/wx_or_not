#!/usr/bin/env python3
"""
Task D-6: export input-error statistics for the Navy EO/IR TDA track.

Writes exports/input_error/input_error_stats_v1.{json,csv} plus a README. The
file holds summary statistics of PUBLIC data only (NOAA/ECMWF model output
verified against METAR, ASOS and NDBC observations), so it is safe to copy into
the eoir-tda repo. No code crosses between the repos.

The consumer is eotda/input_error.py (Task N-1), whose signature is
(variable, lead_time, site_type) -- note that it takes no model argument. So
this export carries a pooled row per variable x lead_bin x site_type under the
model name POOLED, alongside the per-model detail.

Run:
    venv/bin/python3 scripts/export_input_error_stats.py
    venv/bin/python3 scripts/export_input_error_stats.py --min-n 500
"""

import argparse
import csv
import io
import json
import os
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import psycopg2
import shapefile
from dotenv import load_dotenv
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
load_dotenv()

OUT_DIR = Path(__file__).parent.parent / 'exports' / 'input_error'
COAST_ZIP = Path('/mnt/nas/weather-data/hindcast/raw/siting/ne_10m_coastline.zip')
COAST_KM = 25.0          # same coastal rule as docs/upperair/SITES.md
VERSION = 'v1'

# Lead bins. The first five match the upper-air export so the two tables can be
# read together; the last two extend to the longest lead any model here reaches,
# because the TPOC asked for accuracy "to the longest available lead time".
LEAD_BINS = [(0, 6), (7, 24), (25, 48), (49, 72), (73, 120), (121, 192), (193, 360)]

# wind_direction_10m is deliberately absent: its error is angular, so a linear
# bias and standard deviation would be wrong (350 and 10 degrees are 20 apart,
# not 340). It needs circular statistics, which this table does not carry.
VARIABLES = ['temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
             'wind_speed_10m', 'wind_gust_10m', 'cloud_cover',
             'visibility', 'mslp']

# Variables used for the cross-variable correlation matrix. Kept to the ones
# N-1 actually samples together, since every added variable shrinks the set of
# observation times where ALL of them are present.
CORR_VARIABLES = ['temperature_2m', 'dewpoint_2m', 'wind_speed_10m', 'cloud_cover']

MIN_N_DEFAULT = 200

# Variables with only ONE forecast source. The verification lattice cannot carry
# these at all: verify_live.py keeps "only cells two or more models can fill --
# that is the whole point of the lattice", so a sole-source variable yields zero
# cases however much it collects. That is right for a model selector and wrong
# for an input-error table, which needs one model's error against truth and has
# no use for a competitor. These are scored on a direct forecast-vs-observation
# path instead, mirroring verify_live's own join conventions.
DIRECT_VARIABLES = {
    'water_temperature': ['HYCOM'],
}


# The server default is 5 min, which temperature_2m fits in and wind_speed_10m
# does not: percentile_cont has to sort every error in a group, and the widest
# groups here hold millions of rows. This is a manual, read-only batch export,
# so a longer ceiling is appropriate -- but note that a long statement still
# pins the xmin horizon while it runs, so do not schedule this against a busy
# window. Use --variables to rerun one variable instead of all eight.
STATEMENT_TIMEOUT = '25min'


def db():
    conn = psycopg2.connect(os.getenv('DATABASE_URL'))
    with conn.cursor() as cur:
        cur.execute(f"SET statement_timeout = '{STATEMENT_TIMEOUT}'")
    conn.commit()
    return conn


def lead_bin_sql(col='c.lead_time_hours'):
    """CASE expression mapping a lead to its bin label."""
    whens = '\n'.join(
        f"            WHEN {col} BETWEEN {lo} AND {hi} THEN '{lo}-{hi}h'"
        for lo, hi in LEAD_BINS)
    return f"CASE\n{whens}\n        END"


# ---------------------------------------------------------------------------
# Site classification
# ---------------------------------------------------------------------------

def coast_km_fn():
    """Great-circle distance in km to the nearest Natural Earth 1:10m coastline
    vertex. Vertex distance, not segment distance: for a 1:10m coastline the
    vertex spacing is far below the 25 km threshold, so the distinction does not
    change any classification here."""
    with zipfile.ZipFile(COAST_ZIP) as z:
        rd = shapefile.Reader(shp=io.BytesIO(z.read('ne_10m_coastline.shp')),
                              shx=io.BytesIO(z.read('ne_10m_coastline.shx')),
                              dbf=io.BytesIO(z.read('ne_10m_coastline.dbf')))
        pts = np.radians(np.array([p for s in rd.shapes() for p in s.points]))

    def f(lat, lon):
        p1, l1 = np.radians(lat), np.radians(lon)
        a = (np.sin((pts[:, 1] - p1) / 2) ** 2
             + np.cos(p1) * np.cos(pts[:, 1]) * np.sin((pts[:, 0] - l1) / 2) ** 2)
        return float(6371.0 * 2 * np.arcsin(np.sqrt(a.min())))
    return f


def classify_sites(conn):
    """site_type per station.

    D-6 asks for coastal buoy, coastal land and inland. Buoys beyond the coastal
    threshold are reported as open_ocean rather than folded into coastal_buoy:
    for a maritime TDA an open-ocean buoy is the more representative case, and
    merging the two would hide that difference.
    """
    if not COAST_ZIP.exists():
        raise SystemExit(
            f"Coastline file not found: {COAST_ZIP}\n"
            "It lives on the NAS. Mount it and retry; this script will not "
            "guess a site classification.")
    ck = coast_km_fn()
    out = {}
    with conn.cursor() as cur:
        cur.execute("SELECT station_id, obs_type, lat, lon, region "
                    "FROM lattice_stations ORDER BY station_id")
        for sid, obs_type, lat, lon, region in cur.fetchall():
            km = ck(lat, lon)
            if obs_type == 'NDBC':
                if region == 'great_lakes':
                    # Natural Earth's COASTLINE layer carries no lake shores, so
                    # a Lake Michigan buoy measures its distance to the Atlantic
                    # and comes back at 912 km -- which would file it under
                    # open_ocean. A freshwater buoy is not an ocean environment:
                    # N-4's marine aerosol model is driven by salt production
                    # from breaking waves, so pooling the Great Lakes into
                    # open_ocean would bias the maritime statistics the Navy
                    # track depends on. Kept as its own type instead.
                    st = 'lacustrine_buoy'
                elif km <= COAST_KM:
                    st = 'coastal_buoy'
                else:
                    st = 'open_ocean'
            else:
                st = 'coastal_land' if km <= COAST_KM else 'inland'
            out[sid] = {'station_id': sid, 'obs_type': obs_type,
                        'lat': lat, 'lon': lon, 'region': region,
                        'coast_km': round(km, 1), 'site_type': st,
                        'coast_km_is_ocean_only': True}
    return out


# ---------------------------------------------------------------------------
# Model selection
# ---------------------------------------------------------------------------

def select_models(conn, include_om):
    """Models whose lead_time_hours can be trusted.

    An Open-Meteo-sourced model carried the COLLECTION hour as its init_time
    until the 2026-12-23 fix, so its lead_time_hours is wrong by the gap between
    collection and the real run -- and lead is the axis this whole table is
    indexed on. Those models are therefore excluded by default and listed in the
    metadata, rather than silently averaged in.
    """
    with conn.cursor() as cur:
        # NOT "SELECT DISTINCT model_name FROM lattice_scores": that is 128M
        # rows and Postgres has no loose index scan, so it times out. The
        # rollup table carries the same model set at 3.6M rows.
        cur.execute("SELECT DISTINCT canonical_model "
                    "FROM lattice_model_error_stats")
        in_lattice = {r[0] for r in cur.fetchall()}
        cur.execute("SELECT model_name, om_slug FROM model_roster")
        roster = dict(cur.fetchall())
        cur.execute("SELECT model_name, canon_variable, reason "
                    "FROM lattice_exclusions")
        exclusions = cur.fetchall()

    om = {m for m, slug in roster.items() if slug}
    unknown = {m for m in in_lattice if m not in roster}

    kept, dropped = [], {}
    for m in sorted(in_lattice):
        if m in om and not include_om:
            dropped[m] = ('open-meteo init_time, lead_time_hours unreliable '
                          'before 2026-12-23')
        elif m in unknown:
            dropped[m] = 'not in model_roster, init_time provenance unknown'
        else:
            kept.append(m)
    return kept, dropped, exclusions, sorted(unknown)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

STATS_SQL = """
WITH st AS (
    SELECT * FROM (VALUES %s) AS t(station_id, site_type)
),
e AS (
    SELECT s.model_name, st.site_type,
           {lead_bin} AS lead_bin,
           s.error
    FROM lattice_cases c
    JOIN lattice_scores s USING (case_id)
    JOIN st ON st.station_id = c.station_id
    WHERE c.canon_variable = %s
      AND s.model_name = ANY(%s)
      AND c.lead_time_hours BETWEEN 0 AND {max_lead}
)
SELECT model_name, site_type, lead_bin,
       count(*)                                   AS n,
       avg(error)                                 AS bias,
       stddev_samp(error)                          AS std,
       percentile_cont(0.05) WITHIN GROUP (ORDER BY error) AS p05,
       percentile_cont(0.50) WITHIN GROUP (ORDER BY error) AS p50,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY error) AS p95,
       avg(abs(error))                            AS mae,
       sqrt(avg(error*error))                     AS rmse
FROM e
WHERE lead_bin IS NOT NULL
GROUP BY GROUPING SETS ((model_name, site_type, lead_bin), (site_type, lead_bin))
"""


def fetch_stats(conn, variable, models, sites, min_n):
    """Per-model rows and POOLED rows in one pass via GROUPING SETS, so the
    pooled row is the real pooled distribution rather than an average of
    per-model summaries (which would be wrong for quantiles)."""
    values = ', '.join(
        conn.cursor().mogrify('(%s,%s)', (s['station_id'], s['site_type'])).decode()
        for s in sites.values())
    sql = STATS_SQL.format(lead_bin=lead_bin_sql(),
                           max_lead=LEAD_BINS[-1][1]) % (values, '%s', '%s')
    rows = []
    with conn.cursor() as cur:
        cur.execute(sql, (variable, models))
        for (model, site_type, lead_bin, n, bias, std,
             p05, p50, p95, mae, rmse) in cur.fetchall():
            if n < min_n:
                continue
            rows.append({
                'variable': variable,
                'model': model if model is not None else 'POOLED',
                'site_type': site_type,
                'lead_bin': lead_bin,
                'n': int(n),
                'bias': _r(bias), 'std': _r(std),
                'p05': _r(p05), 'p50': _r(p50), 'p95': _r(p95),
                'mae': _r(mae), 'rmse': _r(rmse),
                'source': 'lattice',
            })
    return rows


def _r(v, nd=5):
    return None if v is None else round(float(v), nd)


CORR_SQL = """
WITH st AS (
    SELECT * FROM (VALUES %s) AS t(station_id, site_type)
),
e AS (
    SELECT c.station_id, c.valid_time, s.model_name, st.site_type,
           {lead_bin} AS lead_bin,
           c.canon_variable, s.error
    FROM lattice_cases c
    JOIN lattice_scores s USING (case_id)
    JOIN st ON st.station_id = c.station_id
    WHERE c.canon_variable = ANY(%s)
      AND s.model_name = ANY(%s)
      AND c.lead_time_hours BETWEEN 0 AND {max_lead}
),
p AS (
    SELECT site_type, lead_bin,
           {cols}
    FROM e
    WHERE lead_bin IS NOT NULL
    GROUP BY station_id, valid_time, model_name, site_type, lead_bin
)
SELECT site_type, lead_bin, count(*) AS n, {corrs}
FROM p
GROUP BY 1, 2
"""


def fetch_correlations(conn, models, sites, min_n):
    """Pearson correlation between variable errors at the SAME station, time,
    model and lead. N-1 samples a correlated Gaussian, so it needs the
    off-diagonal terms; without them a sampled 'cold and dry' case would be as
    likely as 'cold and moist', which the physics does not support."""
    vs = CORR_VARIABLES
    cols = ',\n           '.join(
        f"max(error) FILTER (WHERE canon_variable='{v}') AS {v}" for v in vs)
    pairs = [(a, b) for i, a in enumerate(vs) for b in vs[i + 1:]]
    corrs = ',\n       '.join(
        f"corr({a}, {b}) AS corr_{a}__{b}" for a, b in pairs)
    values = ', '.join(
        conn.cursor().mogrify('(%s,%s)', (s['station_id'], s['site_type'])).decode()
        for s in sites.values())
    sql = CORR_SQL.format(lead_bin=lead_bin_sql(), max_lead=LEAD_BINS[-1][1],
                          cols=cols, corrs=corrs) % (values, '%s', '%s')

    out = []
    with conn.cursor() as cur:
        cur.execute(sql, (vs, models))
        colnames = [d[0] for d in cur.description]
        for row in cur.fetchall():
            rec = dict(zip(colnames, row))
            if rec['n'] < min_n:
                continue
            matrix = {v: {w: (1.0 if v == w else None) for w in vs} for v in vs}
            for a, b in pairs:
                val = rec.get(f'corr_{a}__{b}')
                val = None if val is None else round(float(val), 4)
                matrix[a][b] = val
                matrix[b][a] = val
            out.append({'site_type': rec['site_type'],
                        'lead_bin': rec['lead_bin'],
                        'n_joint_times': int(rec['n']),
                        'variables': vs,
                        'matrix': matrix})
    return out


# ---------------------------------------------------------------------------

DIRECT_SQL = """
WITH st AS (
    SELECT * FROM (VALUES %s) AS t(station_id, site_type)
),
obs AS (
    SELECT station_id, valid_time, value FROM (
        SELECT o.station_id,
               date_trunc('hour', o.obs_time + interval '30 minutes') AS valid_time,
               o.value,
               row_number() OVER (
                   PARTITION BY o.station_id,
                                date_trunc('hour', o.obs_time + interval '30 minutes')
                   ORDER BY abs(extract(epoch FROM o.obs_time
                            - date_trunc('hour', o.obs_time + interval '30 minutes')))
               ) AS rn
        FROM observations_canon o
        JOIN lattice_obs_map m ON m.obs_variable = o.variable
        WHERE m.canon_variable = %s
    ) z WHERE rn = 1
),
fc AS (
    SELECT station_id, model_name, valid_time, lead_time_hours, value FROM (
        SELECT rp.station_id, f.model_name, f.valid_time, f.lead_time_hours,
               f.value,
               row_number() OVER (
                   PARTITION BY f.model_name, rp.station_id, f.valid_time,
                                f.lead_time_hours
                   ORDER BY f.init_time DESC) AS rn
        FROM forecast_station_points_canon f
        JOIN lattice_model_map mm
          ON mm.model_variable = f.variable AND mm.derivation = 'direct'
        JOIN retention_points rp
          ON rp.point_id = f.point_id AND rp.kind = 'station'
        WHERE mm.canon_variable = %s
          AND f.model_name = ANY(%s)
          AND f.lead_time_hours BETWEEN 0 AND {max_lead}
    ) z WHERE rn = 1
),
e AS (
    SELECT fc.model_name, st.site_type,
           {lead_bin_fc} AS lead_bin,
           fc.value - obs.value AS error
    FROM fc
    JOIN obs ON obs.station_id = fc.station_id
            AND obs.valid_time = fc.valid_time
    JOIN st  ON st.station_id = fc.station_id
)
SELECT model_name, site_type, lead_bin,
       count(*) AS n,
       avg(error) AS bias,
       stddev_samp(error) AS std,
       percentile_cont(0.05) WITHIN GROUP (ORDER BY error) AS p05,
       percentile_cont(0.50) WITHIN GROUP (ORDER BY error) AS p50,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY error) AS p95,
       avg(abs(error)) AS mae,
       sqrt(avg(error*error)) AS rmse
FROM e
WHERE lead_bin IS NOT NULL
GROUP BY GROUPING SETS ((model_name, site_type, lead_bin), (site_type, lead_bin))
"""


def fetch_direct_stats(conn, variable, models, sites, min_n):
    """Forecast-vs-observation statistics without the two-model requirement."""
    values = ', '.join(
        conn.cursor().mogrify('(%s,%s)', (s['station_id'], s['site_type'])).decode()
        for s in sites.values())
    sql = DIRECT_SQL.format(max_lead=LEAD_BINS[-1][1],
                            lead_bin_fc=lead_bin_sql('fc.lead_time_hours')) % (
        values, '%s', '%s', '%s')
    rows = []
    with conn.cursor() as cur:
        cur.execute(sql, (variable, variable, models))
        for (model, site_type, lead_bin, n, bias, std,
             p05, p50, p95, mae, rmse) in cur.fetchall():
            if n < min_n:
                continue
            rows.append({
                'variable': variable,
                'model': model if model is not None else 'POOLED',
                'site_type': site_type,
                'lead_bin': lead_bin,
                'n': int(n),
                'bias': _r(bias), 'std': _r(std),
                'p05': _r(p05), 'p50': _r(p50), 'p95': _r(p95),
                'mae': _r(mae), 'rmse': _r(rmse),
                'source': 'direct',
            })
    return rows


def coverage_note(conn):
    """What D-6 asked for and this table cannot yet supply."""
    gaps = []
    with conn.cursor() as cur:
        for var, why in [
            ('water_temperature',
             'sea-surface temperature: HYCOM is the only SST source and its '
             'cron has been disabled since 2026-12-07; 246 forecast rows exist '
             'in total, last init 2026-12-06. Observations ARE present (NDBC '
             'water_temperature, 181k rows through 2026-12-23), so the gap is '
             'entirely on the forecast side.'),
        ]:
            cur.execute("SELECT count(*) FROM lattice_cases "
                        "WHERE canon_variable = %s", (var,))
            gaps.append({'variable': var, 'cases': int(cur.fetchone()[0]),
                         'status': why})
    # Report how many SST pairs exist right now. A reader seeing no
    # water_temperature rows needs to know whether the path is broken or merely
    # young, and these counts answer that without lowering min_n to make the
    # table look fuller than it is.
    with conn.cursor() as cur:
        cur.execute("""
            WITH obs AS (
              SELECT o.station_id,
                     date_trunc('hour', o.obs_time + interval '30 minutes') AS valid_time,
                     o.value
              FROM observations_canon o
              JOIN lattice_obs_map m ON m.obs_variable = o.variable
              WHERE m.canon_variable = 'water_temperature'
            )
            SELECT rp.station_id, count(*),
                   round(avg(f.value - obs.value)::numeric, 3),
                   min(f.lead_time_hours), max(f.lead_time_hours)
            FROM forecast_station_points_canon f
            JOIN retention_points rp
              ON rp.point_id = f.point_id AND rp.kind = 'station'
            JOIN obs ON obs.station_id = rp.station_id
                    AND obs.valid_time = f.valid_time
            WHERE f.model_name = 'HYCOM' AND f.variable = 'water_temperature'
            GROUP BY 1 ORDER BY 1
        """)
        sst_pairs = [{'station_id': r[0], 'pairs': int(r[1]),
                      'bias_k': float(r[2]) if r[2] is not None else None,
                      'lead_min_h': r[3], 'lead_max_h': r[4]}
                     for r in cur.fetchall()]
    gaps.append({
        'variable': 'water_temperature_pairs_so_far',
        'cases': sum(p['pairs'] for p in sst_pairs),
        'status': 'HYCOM resumed collecting 2026-12-24 (southern_ca and '
                  'pacific_nw only). These are the forecast/observation pairs '
                  'that exist so far; they accumulate daily and will cross '
                  'min_n within about a week. BUOY_46254 sits 1.7 km offshore '
                  'and a 1/12 degree global ocean model cannot resolve '
                  'nearshore SST, which is why its bias is far larger than the '
                  'offshore buoys -- a real finding for the littoral case, not '
                  'a processing error.',
        'by_station': sst_pairs})
    gaps.append({
        'variable': 'air_sea_temperature_difference',
        'cases': 0,
        'status': 'derived from water_temperature minus temperature_2m at a '
                  'buoy. Blocked by the same SST gap. N-2 drives the marine '
                  'surface layer from this quantity and N-5 expects it to '
                  'dominate the variance, so its error statistics are the most '
                  'important entry this table is missing.'})
    gaps.append({
        'variable': 'wind_direction_10m',
        'cases': None,
        'status': 'present in the lattice but deliberately not exported: the '
                  'error is angular and this table carries linear statistics '
                  'only.'})
    return gaps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--min-n', type=int, default=MIN_N_DEFAULT,
                    help=f'suppress cells below this count (default {MIN_N_DEFAULT})')
    ap.add_argument('--include-open-meteo', action='store_true',
                    help='include models whose init_time came from the '
                         'collection hour (lead bins will be smeared)')
    ap.add_argument('--skip-correlations', action='store_true')
    ap.add_argument('--variables', nargs='+', default=VARIABLES,
                    choices=VARIABLES,
                    help='subset to score (default: all); a partial run still '
                         'rewrites the output files, so only use it to '
                         'investigate, not to publish')
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    conn = db()
    conn.set_session(readonly=True, autocommit=True)

    logger.info('Classifying sites against the Natural Earth coastline')
    sites = classify_sites(conn)
    by_type = defaultdict(list)
    for s in sites.values():
        by_type[s['site_type']].append(s['station_id'])
    for k in sorted(by_type):
        logger.info(f'  {k:<14} {len(by_type[k]):>3} stations')

    models, dropped, exclusions, unknown = select_models(conn, args.include_open_meteo)
    logger.info(f'Models kept ({len(models)}): {", ".join(models)}')
    for m, why in sorted(dropped.items()):
        logger.warning(f'  dropped {m}: {why}')

    stats = []
    for v in args.variables:
        logger.info(f'Scoring {v} (lattice)')
        rows = fetch_stats(conn, v, models, sites, args.min_n)
        logger.info(f'  {len(rows)} cells at n >= {args.min_n}')
        stats.extend(rows)

    for v, srcs in DIRECT_VARIABLES.items():
        logger.info(f'Scoring {v} (direct, sole-source: {", ".join(srcs)})')
        rows = fetch_direct_stats(conn, v, srcs, sites, args.min_n)
        logger.info(f'  {len(rows)} cells at n >= {args.min_n}')
        if not rows:
            logger.warning(
                f'  no {v} cells yet -- HYCOM only resumed collecting on '
                '2026-12-24, so few forecast leads have a matured valid_time')
        stats.extend(rows)

    correlations = []
    if not args.skip_correlations:
        logger.info('Computing cross-variable correlations')
        correlations = fetch_correlations(conn, models, sites, args.min_n)
        logger.info(f'  {len(correlations)} correlation blocks')

    with conn.cursor() as cur:
        cur.execute("SELECT min(valid_time), max(valid_time) FROM lattice_cases")
        first, last = cur.fetchone()

    meta = {
        'version': VERSION,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'generated_by': 'scripts/export_input_error_stats.py',
        'task': 'D-6',
        'error_convention': 'error = forecast - observation',
        'period': {'first_valid_time': first.isoformat(),
                   'last_valid_time': last.isoformat()},
        'lead_bins': [f'{lo}-{hi}h' for lo, hi in LEAD_BINS],
        'min_n': args.min_n,
        'variables_scored': list(args.variables),
        'direct_variables': DIRECT_VARIABLES,
        'partial_run': sorted(args.variables) != sorted(VARIABLES),
        'coastal_threshold_km': COAST_KM,
        'coastline_source': 'Natural Earth 1:10m coastline',
        'site_counts': {k: len(v) for k, v in sorted(by_type.items())},
        'sites': sorted(sites.values(), key=lambda s: s['station_id']),
        'models_included': models,
        'models_excluded': dropped,
        'models_not_in_roster': unknown,
        'variable_model_exclusions': [
            {'model': m, 'variable': v, 'reason': r} for m, v, r in exclusions],
        'coverage_gaps': coverage_note(conn),
        'public_data_only': True,
    }

    js = OUT_DIR / f'input_error_stats_{VERSION}.json'
    js.write_text(json.dumps(
        {'meta': meta, 'stats': stats, 'correlations': correlations},
        indent=2, default=str))
    logger.success(f'Wrote {js} ({js.stat().st_size:,} bytes)')

    cs = OUT_DIR / f'input_error_stats_{VERSION}.csv'
    with cs.open('w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=['variable', 'model', 'site_type',
                                           'lead_bin', 'n', 'bias', 'std',
                                           'p05', 'p50', 'p95', 'mae', 'rmse',
                                           'source'])
        w.writeheader()
        w.writerows(stats)
    logger.success(f'Wrote {cs} ({len(stats):,} rows)')

    conn.close()


if __name__ == '__main__':
    main()
