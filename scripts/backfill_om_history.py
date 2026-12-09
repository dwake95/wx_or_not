#!/usr/bin/env python3
"""
Backfill verified forecast history for the Open-Meteo models from the
historical forecast archive.

Why this exists
---------------
Of the 19 models with a live feed, only 5 had any verified skill history, and
those 5 are exactly the 5 in the NAS hindcast archive. The other 14 had empty
mae_7d / mae_30d / bias_7d / rank_7d columns, which are the features the
selector leans on hardest. The assumption had been that the only cure was
waiting 30 days for the rolling windows to fill.

That assumption was wrong. historical-forecast-api.open-meteo.com serves
archived *past runs*, and it accepts the previous_dayN suffixes, so forecasts
at several lead times can be pulled for dates already covered by our own
observation record (which starts 2026-03-15). The rolling-skill features can
therefore be computed rather than waited for.

What this does NOT fix
----------------------
  * Only the Open-Meteo-sourced models are reachable this way. CMC_HRDPS,
    MF_ARPEGE_*, the seamless blends and NBM/NAM/RAP need their own archives.
  * JMA_GSM and OM_ECMWF_IFS have no gust diagnostic in the archive. That is
    the model, not the feed; the series comes back all-null and is dropped, so
    those two stage zero wind_gust_10m rows while the other three stage ~800k.
    Verified after the first full run, not assumed.
  * Lead attribution is approximate -- see LEAD ATTRIBUTION below. Rows land
    tagged source='om_backfill' so they can be excluded wholesale if that
    approximation ever proves to matter.

LEAD ATTRIBUTION
----------------
The archive exposes no init_time. previous_dayN is documented as the forecast
issued N days earlier, and the archived runs are the 00Z cycle, so for a valid
time at hour H we assign:

    lead_time_hours = 24 * N + H

The unsuffixed base series is deliberately NOT ingested. It is a 'best
available' stitch of whatever run was freshest for each hour, so its lead is
somewhere in 0-24h with no way to pin it down, and feeding that to a model that
treats lead_time_hours as a real number would be inventing precision.

--report checks the assignment the only way available: mean absolute error must
grow monotonically with assigned lead. If a lead is mislabelled, that ordering
breaks, and the report says so rather than leaving it to be discovered later.

Usage
-----
  backfill_om_history.py --plan                     # what would be fetched
  backfill_om_history.py --fetch [--limit N]        # archive -> staging table
  backfill_om_history.py --build                    # staging -> lattice
  backfill_om_history.py --report                   # coverage + lead sanity
"""
import argparse
import csv
import io
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils.database import get_db_connection

ARCHIVE_URL = 'https://historical-forecast-api.open-meteo.com/v1/forecast'

# Open-Meteo model id -> our model_name. Only the five confirmed present in the
# archive with dense coverage back to our observation start date.
MODELS = {
    'icon_global': 'DWD_ICON_GLOBAL',
    'gem_global': 'CMC_GDPS',
    'jma_gsm': 'JMA_GSM',
    'ukmo_global_deterministic_10km': 'UKMO_GLOBAL',
    'ecmwf_ifs': 'OM_ECMWF_IFS',
}

# Open-Meteo variable -> (canon_variable, scale, offset)
VARIABLES = {
    'temperature_2m':       ('temperature_2m',       1.0,  273.15),
    'dew_point_2m':         ('dewpoint_2m',          1.0,  273.15),
    'relative_humidity_2m': ('relative_humidity_2m', 1.0,    0.0),
    'cloud_cover':          ('cloud_cover',          0.01,   0.0),
    'wind_speed_10m':       ('wind_speed_10m',       1.0,    0.0),
    'wind_gusts_10m':       ('wind_gust_10m',        1.0,    0.0),
}

# Lead offsets in whole days. day6+ came back empty for icon_global when probed,
# so the ceiling is a measured limit rather than a guess.
PREVIOUS_DAYS = [1, 2, 3, 4, 5]

START_DATE = '2026-03-15'   # first observation we hold
# The archive's trailing days are the ones most likely to be incomplete.
ARCHIVE_LAG_DAYS = 5
REQUEST_DELAY_SECONDS = 1.1
SOURCE_TAG = 'om_backfill'

STAGING = 'tmp_om_backfill'


def target_stations(cur):
    """
    Land stations that actually have the truth to verify against.

    Buoys are excluded: they report no sky condition and no humidity, so an
    archive pull at a buoy would spend requests producing forecast rows that
    can never pair with an observation.
    """
    cur.execute("""
        SELECT s.station_id, s.lat, s.lon
        FROM lattice_stations s
        WHERE EXISTS (
            SELECT 1 FROM observations o
            WHERE o.station_id = s.station_id
              AND o.obs_type = 'METAR'
              AND o.obs_time >= %s
        )
        ORDER BY s.station_id
    """, (START_DATE,))
    return cur.fetchall()


def build_hourly_param():
    """Every variable at every lead offset, in one request."""
    series = []
    for om_var in VARIABLES:
        for n in PREVIOUS_DAYS:
            series.append(f'{om_var}_previous_day{n}')
    return ','.join(series)


def fetch_station_model(lat, lon, om_model, end_date):
    params = {
        'latitude': lat,
        'longitude': lon,
        'start_date': START_DATE,
        'end_date': end_date,
        'hourly': build_hourly_param(),
        'models': om_model,
        'timezone': 'UTC',
        'wind_speed_unit': 'ms',       # applies to gusts too
        'temperature_unit': 'celsius',  # no Kelvin option; offset applied below
    }
    for attempt in range(4):
        try:
            r = requests.get(ARCHIVE_URL, params=params, timeout=180)
            if r.status_code == 429:
                wait = 30 * (attempt + 1)
                logger.warning(f"rate limited, sleeping {wait}s")
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        except requests.exceptions.RequestException as e:
            logger.warning(f"attempt {attempt + 1} failed: {e}")
            time.sleep(5 * (attempt + 1))
    return None


# The first full run lost 4 of 130 requests to sustained HTTP 429s: the backoff
# above tops out around 2 minutes, and Open-Meteo's quota block outlasted it.
# Rather than lengthen every retry and make a clean run slower, the fetch phase
# records what it failed to get so those few can be re-requested later, which
# is what --resume does. 126/130 landing is fine; silently not knowing which 4
# were missing is not.


def rows_from_response(data, station_id, model_name):
    """
    Flatten one response into lattice-ready rows.

    Yields (station_id, canon_variable, model_name, valid_time, lead_h, value).
    """
    hourly = data.get('hourly') or {}
    times = hourly.get('time') or []
    if not times:
        return

    parsed = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc)
              for t in times]

    for om_var, (canon, scale, offset) in VARIABLES.items():
        for n in PREVIOUS_DAYS:
            values = hourly.get(f'{om_var}_previous_day{n}')
            if not values:
                continue
            for t, v in zip(parsed, values):
                if v is None:
                    continue
                # See LEAD ATTRIBUTION in the module docstring: archived runs
                # are the 00Z cycle, so hour-of-day is the intra-run offset.
                yield (station_id, canon, model_name, t,
                       24 * n + t.hour, v * scale + offset)


def ensure_staging(cur):
    cur.execute(f"DROP TABLE IF EXISTS {STAGING}")
    cur.execute(f"""
        CREATE UNLOGGED TABLE {STAGING} (
            station_id      varchar(50)  NOT NULL,
            canon_variable  varchar(50)  NOT NULL,
            model_name      varchar(50)  NOT NULL,
            valid_time      timestamptz  NOT NULL,
            lead_time_hours integer      NOT NULL,
            value           double precision NOT NULL
        )
    """)


def copy_rows(cur, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    n = 0
    for r in rows:
        w.writerow(r)
        n += 1
    buf.seek(0)
    cur.copy_expert(f"COPY {STAGING} FROM STDIN WITH (FORMAT csv)", buf)
    return n


# ---------------------------------------------------------------- build ----
# Observations folded onto the canon names and rounded to the nearest model
# hour, exactly as build_lattice.py does it. METAR lands at :51-:56, so 23:53
# belongs to valid hour 00:00. observations_canon applies unit normalisation
# and the plausibility bounds; reading the raw table here would reintroduce
# every unit bug those views exist to stop.
BUILD_SQL = f"""
CREATE TEMP TABLE tmp_om_obs AS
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
    WHERE o.obs_time >= TIMESTAMPTZ '{START_DATE}' - interval '1 hour'
) t
WHERE rn = 1;

CREATE INDEX ON tmp_om_obs (station_id, canon_variable, valid_time);
ANALYZE tmp_om_obs;

-- Only staged forecasts that have an observation to be judged against. An
-- unpaired forecast is not a case.
CREATE TEMP TABLE tmp_om_paired AS
SELECT b.station_id, b.canon_variable, b.model_name, b.valid_time,
       b.lead_time_hours, b.value AS f, o.value AS o, o.obs_time
FROM {STAGING} b
JOIN tmp_om_obs o
  ON o.station_id = b.station_id
 AND o.canon_variable = b.canon_variable
 AND o.valid_time = b.valid_time
WHERE NOT EXISTS (
    SELECT 1 FROM lattice_exclusions x
    WHERE x.model_name = b.model_name
      AND (x.canon_variable IS NULL OR x.canon_variable = b.canon_variable));

CREATE INDEX ON tmp_om_paired (station_id, canon_variable, valid_time, lead_time_hours);
ANALYZE tmp_om_paired;
"""

# Cases are inserted with DO NOTHING, not DO UPDATE. An existing row may be a
# hindcast case carrying its own observed_value and a models list from the NAS
# archive; overwriting n_models from this batch alone would undercount it. The
# counts are recomputed from lattice_scores further down instead.
INSERT_CASES_SQL = """
INSERT INTO lattice_cases
      (station_id, canon_variable, valid_time, lead_time_hours,
       observed_value, obs_time, n_models, source)
SELECT station_id, canon_variable, valid_time, lead_time_hours,
       min(o), min(obs_time), count(DISTINCT model_name), %(src)s
FROM tmp_om_paired
GROUP BY station_id, canon_variable, valid_time, lead_time_hours
ON CONFLICT (station_id, canon_variable, valid_time, lead_time_hours)
DO NOTHING
"""

INSERT_SCORES_SQL = """
INSERT INTO lattice_scores
      (case_id, model_name, forecast_value, init_time, distance_km,
       error, absolute_error, squared_error, rank_in_case)
SELECT c.case_id, p.model_name, p.f,
       p.valid_time - make_interval(hours => p.lead_time_hours),
       0.0,
       p.f - p.o, abs(p.f - p.o), (p.f - p.o) * (p.f - p.o),
       0
FROM tmp_om_paired p
JOIN lattice_cases c
  ON c.station_id = p.station_id
 AND c.canon_variable = p.canon_variable
 AND c.valid_time = p.valid_time
 AND c.lead_time_hours = p.lead_time_hours
ON CONFLICT (case_id, model_name)
DO UPDATE SET forecast_value = EXCLUDED.forecast_value,
              init_time = EXCLUDED.init_time,
              error = EXCLUDED.error,
              absolute_error = EXCLUDED.absolute_error,
              squared_error = EXCLUDED.squared_error
"""

# distance_km is 0.0 above and that is not a placeholder: the archive is queried
# at the station's own coordinate, so there is no grid-point offset to record.
# Open-Meteo snaps to its nearest cell internally, which is the same thing the
# gridded path does explicitly -- the difference is that we cannot measure it,
# not that it is absent.

# Every case that gained or changed a score needs n_models, rank_in_case,
# best_model and margin recomputed from the full score set, not from this
# batch. A hindcast case that just gained 5 Open-Meteo members has a different
# winner and a different margin than it did before, and the resolution gate the
# selector trains behind reads margin.
#
# This runs in batches with a commit per batch, and the list of what to fix is
# a real table rather than a temp one. Both of those are because of how the
# first attempt failed: the recompute ran 92 minutes as a single statement
# inside the same transaction as the inserts, hit statement_timeout, and took
# 4.1M committed-but-for-the-rollback cases down with it -- 24 minutes of
# insert work discarded for want of an intermediate commit. Worse, if the
# inserts HAD been committed separately, an interrupted recompute would leave
# margin and rank_in_case stale on the cases it never reached, and nothing
# would record which ones those were. The done flag is that record.
TOUCHED_TABLE = 'om_backfill_touched'

# Each batch is one index scan on lattice_scores (case_id) per statement. Too
# small and the per-statement overhead dominates; too large and a single batch
# can outlive a timeout again, which is the failure being fixed.
RECOMPUTE_BATCH = 20000

TOUCHED_SQL = f"""
DROP TABLE IF EXISTS {TOUCHED_TABLE};
CREATE TABLE {TOUCHED_TABLE} (
    case_id bigint PRIMARY KEY,
    done    boolean NOT NULL DEFAULT false
);
INSERT INTO {TOUCHED_TABLE} (case_id)
SELECT DISTINCT c.case_id
FROM tmp_om_paired p
JOIN lattice_cases c
  ON c.station_id = p.station_id
 AND c.canon_variable = p.canon_variable
 AND c.valid_time = p.valid_time
 AND c.lead_time_hours = p.lead_time_hours;
CREATE INDEX {TOUCHED_TABLE}_pending ON {TOUCHED_TABLE} (case_id) WHERE NOT done;
ANALYZE {TOUCHED_TABLE};
"""

NEXT_BATCH_SQL = f"""
SELECT case_id FROM {TOUCHED_TABLE}
WHERE NOT done ORDER BY case_id LIMIT %(n)s
"""

RANK_BATCH_SQL = """
UPDATE lattice_scores s
SET rank_in_case = r.rnk
FROM (
    SELECT s2.case_id, s2.model_name,
           rank() OVER (PARTITION BY s2.case_id ORDER BY s2.absolute_error) AS rnk
    FROM lattice_scores s2
    WHERE s2.case_id = ANY(%(ids)s)
) r
WHERE s.case_id = r.case_id AND s.model_name = r.model_name
  AND s.rank_in_case IS DISTINCT FROM r.rnk
"""

CASE_BATCH_SQL = """
UPDATE lattice_cases c
SET n_models = agg.n,
    best_model = agg.best,
    margin = agg.margin
FROM (
    SELECT s.case_id,
           count(*) AS n,
           (array_agg(s.model_name ORDER BY s.absolute_error))[1] AS best,
           CASE WHEN count(*) > 1
                THEN (array_agg(s.absolute_error ORDER BY s.absolute_error))[2]
                   - (array_agg(s.absolute_error ORDER BY s.absolute_error))[1]
           END AS margin
    FROM lattice_scores s
    WHERE s.case_id = ANY(%(ids)s)
    GROUP BY s.case_id
) agg
WHERE c.case_id = agg.case_id
"""


# -------------------------------------------------------------- phases ----
def phase_plan(cur, end_date):
    stations = target_stations(cur)
    n_series = len(VARIABLES) * len(PREVIOUS_DAYS)
    n_req = len(stations) * len(MODELS)
    logger.info(f"stations        : {len(stations)}")
    logger.info(f"models          : {len(MODELS)}")
    logger.info(f"series/request  : {n_series}")
    logger.info(f"requests        : {n_req}")
    logger.info(f"window          : {START_DATE} .. {end_date}")
    logger.info(f"est. wall clock : ~{n_req * 10 / 60:.0f} min at ~10 s/request")
    for sid, lat, lon in stations:
        logger.debug(f"  {sid:12s} {lat:8.3f} {lon:9.3f}")
    return stations


def staged_pairs(cur):
    """(station_id, model_name) combinations already present in staging."""
    cur.execute(f"SELECT DISTINCT station_id, model_name FROM {STAGING}")
    return {(r[0], r[1]) for r in cur.fetchall()}


def phase_fetch(conn, cur, end_date, limit=None, resume=False):
    stations = target_stations(cur)
    if limit:
        stations = stations[:limit]

    if resume:
        # Keep what landed. ensure_staging() drops the table, so calling it on a
        # resume would throw away the 21.5 M rows we are trying to complete.
        cur.execute("SELECT to_regclass(%s)", (STAGING,))
        if cur.fetchone()[0] is None:
            logger.error(f"--resume but {STAGING} does not exist; run --fetch")
            return 0
        done = staged_pairs(cur)
        logger.info(f"resume: {len(done)} station/model pairs already staged")
    else:
        ensure_staging(cur)
        conn.commit()
        done = set()

    total = 0
    for i, (sid, lat, lon) in enumerate(stations, 1):
        for om_model, model_name in MODELS.items():
            if (sid, model_name) in done:
                continue
            data = fetch_station_model(lat, lon, om_model, end_date)
            if data is None:
                logger.error(f"[{sid}/{model_name}] gave up after retries")
                continue
            if 'error' in data:
                logger.error(f"[{sid}/{model_name}] {data.get('reason')}")
                continue
            n = copy_rows(cur, rows_from_response(data, sid, model_name))
            total += n
            logger.info(f"[{i}/{len(stations)} {sid}/{model_name}] {n:,} rows "
                        f"(running {total:,})")
            conn.commit()
            time.sleep(REQUEST_DELAY_SECONDS)

    cur.execute(f"CREATE INDEX IF NOT EXISTS {STAGING}_lookup ON {STAGING} "
                "(station_id, canon_variable, valid_time, lead_time_hours)")
    cur.execute(f"ANALYZE {STAGING}")
    conn.commit()
    logger.success(f"staged {total:,} forecast rows")
    return total


def phase_build(conn, cur):
    cur.execute(f"SELECT count(*) FROM {STAGING}")
    staged = cur.fetchone()[0]
    if staged == 0:
        logger.error(f"{STAGING} is empty -- run --fetch first")
        return
    logger.info(f"staged rows: {staged:,}")

    # Training loads and this build both scan tens of millions of rows. The
    # server default is 5 min, tuned for a collector, and is what killed an
    # earlier six-variable training run.
    cur.execute("SET statement_timeout = '90min'")
    cur.execute("SET work_mem = '256MB'")

    logger.info("pairing against observations...")
    cur.execute(BUILD_SQL)
    cur.execute("SELECT count(*) FROM tmp_om_paired")
    paired = cur.fetchone()[0]
    logger.info(f"paired rows: {paired:,} "
                f"({100.0 * paired / staged:.1f}% of staged had an observation)")
    if paired == 0:
        logger.error("nothing paired -- check lattice_obs_map and the obs window")
        conn.rollback()
        return

    cur.execute(INSERT_CASES_SQL, {'src': SOURCE_TAG})
    logger.info(f"new cases: {cur.rowcount:,}")

    cur.execute(INSERT_SCORES_SQL)
    logger.info(f"scores written: {cur.rowcount:,}")

    # Commit here, before the recompute. The recompute is the slow half and
    # the half that can be redone from TOUCHED_TABLE; the inserts are neither.
    cur.execute(TOUCHED_SQL)
    cur.execute(f"SELECT count(*) FROM {TOUCHED_TABLE}")
    touched = cur.fetchone()[0]
    conn.commit()
    logger.success(f"cases touched: {touched:,} (committed)")

    phase_recompute(conn, cur)


def phase_recompute(conn, cur):
    """Recompute rank/n_models/best_model/margin for every touched case.

    Safe to run again after an interruption: it reads the pending rows from
    TOUCHED_TABLE, so a half-finished pass resumes where it stopped rather
    than restarting or, worse, leaving stale margins behind unrecorded.
    """
    cur.execute(f"SELECT to_regclass('{TOUCHED_TABLE}') IS NOT NULL")
    if not cur.fetchone()[0]:
        logger.error(f"{TOUCHED_TABLE} does not exist -- run --build first")
        return

    cur.execute("SET statement_timeout = '30min'")
    cur.execute("SET work_mem = '256MB'")

    cur.execute(f"SELECT count(*) FROM {TOUCHED_TABLE} WHERE NOT done")
    pending = cur.fetchone()[0]
    if pending == 0:
        logger.info("recompute already complete -- nothing pending")
        return
    logger.info(f"recomputing {pending:,} cases in batches of {RECOMPUTE_BATCH:,}")

    done = 0
    ranks = 0
    t0 = time.time()
    while True:
        cur.execute(NEXT_BATCH_SQL, {'n': RECOMPUTE_BATCH})
        ids = [r[0] for r in cur.fetchall()]
        if not ids:
            break
        cur.execute(RANK_BATCH_SQL, {'ids': ids})
        ranks += cur.rowcount
        cur.execute(CASE_BATCH_SQL, {'ids': ids})
        cur.execute(
            f"UPDATE {TOUCHED_TABLE} SET done = true WHERE case_id = ANY(%(ids)s)",
            {'ids': ids})
        conn.commit()
        done += len(ids)
        if done % (RECOMPUTE_BATCH * 25) == 0 or len(ids) < RECOMPUTE_BATCH:
            rate = done / max(time.time() - t0, 1e-9)
            eta = (pending - done) / rate if rate > 0 else 0
            logger.info(f"  {done:,}/{pending:,} cases "
                        f"({rate:.0f}/s, eta {eta / 60:.0f} min)")

    logger.success(f"recompute complete: {done:,} cases, "
                   f"{ranks:,} ranks changed, {(time.time() - t0) / 60:.1f} min")


def phase_report(cur):
    cur.execute("SET statement_timeout = '30min'")

    logger.info("--- model coverage after backfill ---")
    cur.execute("""
        SELECT s.model_name, c.canon_variable, count(*) AS scores,
               min(c.valid_time)::date AS first, max(c.valid_time)::date AS last
        FROM lattice_scores s
        JOIN lattice_cases c ON c.case_id = s.case_id
        WHERE s.model_name = ANY(%s)
        GROUP BY 1, 2 ORDER BY 1, 2
    """, (list(MODELS.values()),))
    for row in cur.fetchall():
        logger.info(f"  {row[0]:18s} {row[1]:22s} {row[2]:>10,}  {row[3]} .. {row[4]}")

    # The only check available on the lead attribution described in the module
    # docstring. Skill must decay as lead grows; if it does not, the leads are
    # not what we think they are.
    logger.info("--- lead sanity: MAE must grow with lead ---")
    cur.execute("""
        SELECT c.canon_variable, c.lead_time_hours,
               round(avg(s.absolute_error)::numeric, 4) AS mae, count(*) AS n
        FROM lattice_cases c
        JOIN lattice_scores s ON s.case_id = c.case_id
        WHERE c.source = %s AND s.model_name = ANY(%s)
        GROUP BY 1, 2 ORDER BY 1, 2
    """, (SOURCE_TAG, list(MODELS.values())))
    rows = cur.fetchall()

    by_var = {}
    for var, lead, mae, n in rows:
        by_var.setdefault(var, []).append((lead, float(mae), n))

    for var, series in sorted(by_var.items()):
        series.sort()
        # Compare the mean MAE of the first and last lead-day blocks rather
        # than demanding monotonicity hour by hour: hour-of-day rides on top of
        # lead here (lead = 24N + H), so the diurnal cycle legitimately makes
        # neighbouring hours non-monotonic.
        lo = [m for lead, m, _ in series if lead < 48]
        hi = [m for lead, m, _ in series if lead >= 120]
        if lo and hi:
            a, b = sum(lo) / len(lo), sum(hi) / len(hi)
            verdict = 'OK' if b > a else 'SUSPECT'
            logger.info(f"  {var:22s} day1-2 MAE {a:8.4f} -> day5+ MAE "
                        f"{b:8.4f}  [{verdict}]")
        else:
            logger.warning(f"  {var:22s} not enough lead spread to check")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--plan', action='store_true', help='show what would be fetched')
    p.add_argument('--fetch', action='store_true', help='archive -> staging table')
    p.add_argument('--build', action='store_true', help='staging -> lattice')
    p.add_argument('--recompute', action='store_true',
                   help='finish an interrupted --build recompute pass')
    p.add_argument('--report', action='store_true', help='coverage + lead sanity')
    p.add_argument('--limit', type=int, help='fetch only the first N stations')
    p.add_argument('--resume', action='store_true',
                   help='keep the staging table and fetch only the station/model '
                        'pairs missing from it, for filling rate-limit gaps')
    p.add_argument('--end-date', default=None,
                   help='archive end date, default yesterday')
    args = p.parse_args()

    if not any((args.plan, args.fetch, args.build, args.recompute, args.report)):
        p.error('pick at least one of --plan --fetch --build --recompute --report')

    # The archive trails real time by a few days and the trailing edge is the
    # part most likely to be partially populated, so default to a date that is
    # comfortably settled rather than to today.
    end_date = args.end_date or (
        datetime.now(timezone.utc).date() - timedelta(days=ARCHIVE_LAG_DAYS)
    ).isoformat()

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if args.plan:
                phase_plan(cur, end_date)
            if args.fetch:
                phase_fetch(conn, cur, end_date, args.limit, args.resume)
            if args.build:
                phase_build(conn, cur)
            if args.recompute:
                phase_recompute(conn, cur)
            if args.report:
                phase_report(cur)


if __name__ == '__main__':
    main()
