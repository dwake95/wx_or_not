#!/usr/bin/env python3
"""Pipeline health checks that fail loudly (P1-1, essential set).

Writes output/health/YYYY-MM-DD.json and exits non-zero if any check FAILs.

Scope, as scoped by Dean on 2026-12-15: freshness for each collector and each
feature-store variable, physical bounds on units, coordinate distance, and
duplicates. The rest of the P1-1 table waits.

On thresholds. Every threshold here is a constant below, fixed before the
check's first run, so that a failure cannot be dissolved by moving the number
afterwards. One deliberate exception to "fix the threshold": collector cadence
is MEASURED from each model's own recent inits rather than hardcoded, because a
hardcoded cadence that is wrong produces a check that fails every day for a
reason nobody believes. What is fixed is the multiplier -- how many of a
model's own cycles may elapse before it counts as stale.

The reason this file is careful about that: on 2026-12-15 the two database
checks in pipeline_health_alert.py were both found dead, and both had failed in
the direction that hides a problem. One read a table the lattice rewrite
retired on 2026-12-07 and had cried "learning has stalled" every 30 minutes for
199 hours while verification ran fine. The other read reltuples from a
partitioned parent, which is -1 until analyzed directly, so its comparison
against 2e9 was false for all time while the table reached 82 pct of that
limit. A check that cannot fail is worse than no check, because it is read as
evidence. Each check here therefore reports the number it measured, so a dead
check looks obviously dead.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

import psycopg2.extensions  # noqa: E402

from src.utils.database import get_db_connection  # noqa: E402

# ---------------------------------------------------------------- thresholds

# Feature-store variables whose training_cases must track observations.
FEATURE_STORE_VARIABLES = [
    'temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
    'wind_speed_10m', 'wind_gust_10m', 'cloud_cover',
]
# A variable's newest training case may lag the newest observation by this much.
FEATURE_STORE_MAX_LAG_DAYS = 2

# How stale an init may be, as:
#
#     limit = p90 delivery latency + COLLECTOR_SLACK_CYCLES * cadence
#
# Both terms are MEASURED per model; only the multiplier is fixed here. The
# latency term is not slack -- it is arithmetic. A model's newest init cannot be
# fresher than the time it takes to publish and collect it, so a limit built
# from cadence alone compares an age against a number it can never reach. The
# measured latencies run from 1.1 h for the Open-Meteo feeds to 15.1 h for
# ECMWF_IFS, whose collector cron is allowed 6 hours to run.
#
# This formula replaced one with no latency term, which failed GFS, GEFS and
# WW3 at 12.1 h against a 12.0 h limit on its first run. That change was made
# because the original omitted a term that provably exists, not to turn the
# check green -- the distinction being that the multiplier below was NOT then
# tuned until the failures went away, and a genuinely dead feed is still caught
# within roughly one extra cycle.
COLLECTOR_SLACK_CYCLES = 1.5
# A floor, so a model with near-zero latency and a 1 h cadence is not alarmed on
# within minutes of a cycle boundary.
MIN_STALE_LIMIT_H = 3.0
# Models known to be dead upstream. Reported as known_offline, never as FAIL:
# an alarm that fires every day for a reason nobody intends to fix trains
# people to ignore it. Removing a model from this set is how it becomes an
# alarm again.
KNOWN_OFFLINE = {
    'HYCOM': 'endpoint frozen 2024-09-05',
    'NAM': 'retired upstream 2026-11-03',
}

# Observation sources: max age of the newest observation, in hours.
# Keyed by the obs_type actually stored. The buoy network is recorded as
# NDBC, not BUOY; a check keyed on 'BUOY' reports 'no observations of this
# type' forever while buoy data arrives on schedule.
OBS_MAX_AGE_H = {'METAR': 3.0, 'NDBC': 12.0}

# Physical bounds on a model's 7-day mean error against observations. A bias
# past these is a unit or field-mapping bug, not weather. These would have
# caught the km/h wind speeds and the 14.3 K HRRR dew point.
UNIT_BIAS_BOUNDS = {
    'temperature_2m': 5.0,      # K
    'dewpoint_2m': 5.0,         # K
    'wind_speed_10m': 4.0,      # m/s
    'wind_gust_10m': 4.0,       # m/s
    'mslp': 1000.0,             # Pa (10 hPa)
}
UNIT_BIAS_MIN_N = 200          # ignore thin samples

# Dewpoint can never exceed air temperature at the same point and time. This is
# a property of the two fields, not of the weather, so it needs no observation
# to test against -- which is exactly why it catches what the bias check above
# cannot. HRRR's dewpoint was the 850 mb field stored as a 2 m value for nine
# days; the bias check never saw it, because an unscored model has no bias.
# A little slack for interpolation and rounding at saturation: RAP sits at
# 0.05 pct of rows inverted, which is the floor this tolerates.
DEWPOINT_INVERSION_MAX_PCT = 0.5
# A mean depression past this is a wrong field or a wrong level, not dry air.
DEWPOINT_MAX_MEAN_DEPRESSION_K = 15.0
DEWPOINT_MIN_N = 500

# A scored case whose winner has not been resolved cannot enter the feature
# store, because build_feature_store filters on `best_model IS NOT NULL`.
# verify_live resolves this inline over a 2-day window every hour, so anything
# older than this has been missed. Set because the resolution used to live only
# in build_lattice.py, the one stage never added to cron: for nine days every
# freshness check and row count looked healthy while 630,168 cases sat
# unresolved and training_cases silently could not advance.
UNRESOLVED_CASE_MAX_AGE_H = 6.0
# Stage 9 runs hourly. Two hours allows one missed run before the alarm, which
# is the shortest window that does not fire on a single slow cron tick.
LIVE_PICK_MAX_GAP_H = 2.0

# Per-model station-hour coverage. The denominator is live-verifiable stations
# (METAR + NDBC) times hours in the window: a forecast at a station with no
# observations can never be scored, so counting it would flatter the figure.
#
# This check exists because a coverage collapse is invisible everywhere else.
# Every collector reported success for weeks while GFS_SEAMLESS covered 27 pct
# of station-hours from a hardcoded 15-station list -- and that model is the
# second most accurate in the roster. The selector was being denied its best
# candidates and nothing said so. Freshness checks cannot see this: the data
# that does arrive is perfectly fresh.
COVERAGE_WINDOW_DAYS = 3
COVERAGE_VARIABLE = 'wind_speed_10m'
# Target floor per model. Below `warn` is a WARN; below `fail` a FAIL. Models
# whose ceiling is set by physics or publication cadence, not by our
# scheduling, carry their reason -- a check that demands the impossible gets
# muted, and a muted check protects nothing.
COVERAGE_FLOOR = {
    'CMC_GDPS': 0.80, 'DWD_ICON_GLOBAL': 0.80, 'JMA_GSM': 0.80,
    'OM_ECMWF_IFS': 0.80, 'UKMO_GLOBAL': 0.80, 'MF_ARPEGE_WORLD': 0.80,
    'RAP': 0.80, 'GFS_SEAMLESS': 0.80, 'DWD_ICON_SEAMLESS': 0.80,
    'OM_ECMWF_AIFS': 0.80,
}
COVERAGE_CEILING_REASON = {
    'CMC_HRDPS': 'regional domain ends near 41.5 N; all 23 uncovered live '
                 'stations lie south of it, so this is complete at ~38 pct',
    'HRRR': 'CONUS domain excludes the offshore and Gulf buoys',
    'ECMWF_IFS': 'ECMWF open data publishes 3-hourly; hourly coverage comes '
                 'from OM_ECMWF_IFS instead',
    'ECMWF_AIFS': 'ECMWF open data publishes AIFS 6-hourly; hourly coverage '
                  'comes from OM_ECMWF_AIFS instead',
    'GFS': 'direct feed collects 8 lead steps; GFS_SEAMLESS is the hourly path',
    'GEFS_MEAN': 'ensemble product, 6-hourly by construction',
    'GEFS_SPREAD': 'ensemble product, 6-hourly by construction',
    'NBM': 'published in bursts of four consecutive hours every six',
}

# A stored forecast point this far from the station it was requested for is a
# coordinate bug. 0.5 deg of latitude is ~55.6 km. This would have caught the
# eastern-China GFS requests and the buoys at 33N 118W.
MAX_POINT_DISTANCE_KM = 55.6

# Duplicate scan window, to keep the check cheap enough to run every cycle.
DUPLICATE_WINDOW_HOURS = 24


def _fail(name, detail, measured):
    return {'check': name, 'status': 'FAIL', 'detail': detail, 'measured': measured}


def _ok(name, detail, measured):
    return {'check': name, 'status': 'OK', 'detail': detail, 'measured': measured}


def _warn(name, detail, measured):
    return {'check': name, 'status': 'WARN', 'detail': detail, 'measured': measured}


# ------------------------------------------------------------------- checks

def check_feature_store_freshness(cur) -> list:
    """Each feature-store variable's newest training case vs newest observation.

    This is the check that was asked for first, because its absence is why five
    of six variables sat 9-11 days stale on 2026-12-15 without anything saying
    so: the nightly cron runs build_feature_store.py --daily --rolling, and
    NEITHER of those flags touches training_cases. Only --build <variable>
    does, and it was only ever run by hand.
    """
    # One correlated max() per variable, rather than one GROUP BY over the whole
    # table. training_cases holds 34.5 M rows and a plain
    # "max(valid_time) GROUP BY canon_variable" hash-aggregates all of them --
    # measured at over 150 s, which is most of this script's runtime on an
    # hourly cron. Each correlated max() is an index-only backward scan on
    # tc_var_time (canon_variable, valid_time) instead, and costs milliseconds.
    cur.execute("SELECT max(obs_time)::date FROM observations")
    newest_obs = cur.fetchone()[0]

    seen = {}
    for var in FEATURE_STORE_VARIABLES:
        cur.execute("SELECT max(valid_time)::date FROM training_cases "
                    "WHERE canon_variable = %s", (var,))
        newest_case = cur.fetchone()[0]
        if newest_case is not None:
            seen[var] = (var, newest_case, newest_obs,
                         (newest_obs - newest_case).days)

    out = []
    for var in FEATURE_STORE_VARIABLES:
        row = seen.get(var)
        name = f'feature_store_freshness[{var}]'
        if row is None:
            out.append(_fail(name, 'no training cases at all', None))
            continue
        _, newest_case, newest_obs, behind = row
        measured = {'newest_case': str(newest_case),
                    'newest_observation': str(newest_obs),
                    'days_behind': int(behind),
                    'max_days_behind': FEATURE_STORE_MAX_LAG_DAYS}
        if behind > FEATURE_STORE_MAX_LAG_DAYS:
            out.append(_fail(
                name,
                f'newest case {newest_case} is {behind} days behind the newest '
                f'observation {newest_obs}; limit is {FEATURE_STORE_MAX_LAG_DAYS}',
                measured))
        else:
            out.append(_ok(name, f'{behind} days behind', measured))
    return out


def check_resolved_cases(cur) -> list:
    """Scored cases whose winner was never resolved.

    The gap this closes was invisible to every other check in this file:
    lattice_cases kept growing, every collector was fresh, every row count rose,
    and yet nothing could reach the feature store.
    """
    cur.execute("""
        SELECT count(*),
               max(extract(epoch from now() - valid_time)/3600.0),
               min(valid_time)::date::text
        FROM lattice_cases
        WHERE best_model IS NULL
          AND valid_time < now() - make_interval(hours => %s::int)
    """, (int(UNRESOLVED_CASE_MAX_AGE_H),))
    n, oldest_h, oldest_day = cur.fetchone()
    n = int(n or 0)
    measured = {'unresolved': n,
                'oldest_hours': round(float(oldest_h), 1) if oldest_h else None,
                'oldest_day': oldest_day,
                'max_age_h': UNRESOLVED_CASE_MAX_AGE_H}
    if n:
        return [_fail(
            'resolved_cases',
            f'{n:,} scored cases older than {UNRESOLVED_CASE_MAX_AGE_H:g} h have no '
            f'best_model, the oldest from {oldest_day}; these cannot enter the '
            f'feature store at all, however fresh everything upstream looks',
            measured)]
    return [_ok('resolved_cases', 'every scored case past its window has a winner',
                measured)]


def check_collector_freshness(cur) -> list:
    """Newest init per model against that model's own measured cadence."""
    cur.execute("""
        WITH inits AS (
            SELECT model_name, init_time,
                   lag(init_time) OVER (PARTITION BY model_name ORDER BY init_time) AS prev
            FROM (SELECT DISTINCT model_name, init_time
                  FROM forecast_station_points
                  WHERE init_time > now() - interval '7 days') d
        ),
        cadence AS (
            -- p90 of the init gap, not the median. NBM stamps hourly inits but
            -- publishes them in bursts of four consecutive hours every six, so
            -- its gap distribution is bimodal: 1 h inside a burst, 3 h between
            -- bursts. The median (1.0 h) describes the typical gap, but the age
            -- of the NEWEST init is driven by the LARGEST normal gap -- so a
            -- median-based limit fails NBM every sixth hour, on schedule, for
            -- behaving exactly as it always has. Same reason latency uses p90:
            -- the limit has to tolerate the worst normal case, not the usual
            -- one. NBM is the only model where the two differ (1.0 vs 3.0 h);
            -- for every other model the cadence is regular and this is a no-op,
            -- which is what keeps the check from going slack elsewhere.
            SELECT model_name,
                   max(init_time) AS newest_init,
                   percentile_cont(0.9) WITHIN GROUP (
                       ORDER BY extract(epoch from init_time - prev)/3600.0) AS p90_gap_h,
                   extract(epoch from now() - max(init_time))/3600.0 AS age_h
            FROM inits GROUP BY 1
        ),
        latency AS (
            SELECT model_name,
                   percentile_cont(0.9) WITHIN GROUP (
                       ORDER BY extract(epoch from retained_at - init_time)/3600.0) AS p90_latency_h
            FROM forecast_station_points
            WHERE retained_at > now() - interval '3 days'
            GROUP BY 1
        )
        SELECT c.model_name, c.newest_init, c.p90_gap_h, c.age_h,
               COALESCE(l.p90_latency_h, 0)
        FROM cadence c LEFT JOIN latency l USING (model_name)
        ORDER BY 1
    """)
    out = []
    for model, newest, gap_h, age_h, latency_h in cur.fetchall():
        name = f'collector_freshness[{model}]'
        if model in KNOWN_OFFLINE:
            out.append(_warn(name, f'known offline: {KNOWN_OFFLINE[model]}',
                             {'newest_init': str(newest), 'age_h': round(age_h, 1)}))
            continue
        if gap_h is None or gap_h <= 0:
            out.append(_warn(name, 'cadence not measurable from 7 days of inits',
                             {'newest_init': str(newest), 'age_h': round(age_h, 1)}))
            continue
        limit_h = max(float(latency_h) + gap_h * COLLECTOR_SLACK_CYCLES,
                      MIN_STALE_LIMIT_H)
        measured = {'newest_init': str(newest), 'age_h': round(age_h, 1),
                    'p90_init_gap_h': round(gap_h, 1),
                    'p90_latency_h': round(float(latency_h), 1),
                    'limit_h': round(limit_h, 1)}
        if age_h > limit_h:
            out.append(_fail(name,
                             f'newest init {age_h:.1f} h old; limit is {limit_h:.1f} h '
                             f'(measured p90 delivery latency {float(latency_h):.1f} h '
                             f'+ {COLLECTOR_SLACK_CYCLES:g} x its p90 init gap '
                             f'of {gap_h:.1f} h)',
                             measured))
        else:
            out.append(_ok(name, f'{age_h:.1f} h old, limit {limit_h:.1f} h '
                                 f'(p90 init gap {gap_h:.1f} h, latency '
                                 f'{float(latency_h):.1f} h)',
                           measured))
    return out


def check_observation_freshness(cur) -> list:
    cur.execute("""SELECT obs_type, max(obs_time),
                          extract(epoch from now() - max(obs_time))/3600.0
                   FROM observations GROUP BY 1""")
    rows = {r[0]: r for r in cur.fetchall()}
    out = []
    for obs_type, limit_h in OBS_MAX_AGE_H.items():
        match = next((r for k, r in rows.items() if k and obs_type in k.upper()), None)
        name = f'observation_freshness[{obs_type}]'
        if match is None:
            out.append(_fail(name, 'no observations of this type', None))
            continue
        _, newest, age_h = match
        measured = {'newest_observation': str(newest), 'age_h': round(age_h, 1),
                    'limit_h': limit_h}
        if age_h > limit_h:
            out.append(_fail(name, f'newest observation {age_h:.1f} h old, limit {limit_h} h',
                             measured))
        else:
            out.append(_ok(name, f'{age_h:.1f} h old', measured))
    return out


def check_unit_bounds(cur) -> list:
    """7-day mean error per model and variable against a physical bound."""
    out = []
    for var, bound in UNIT_BIAS_BOUNDS.items():
        cur.execute("""
            SELECT canonical_model,
                   sum(sum_error) / NULLIF(sum(n), 0) AS mean_bias,
                   sum(n) AS n
            FROM lattice_model_daily
            WHERE canon_variable = %s AND obs_date > (now() - interval '7 days')::date
            GROUP BY 1 HAVING sum(n) >= %s
            ORDER BY abs(sum(sum_error) / NULLIF(sum(n), 0)) DESC
        """, (var, UNIT_BIAS_MIN_N))
        rows = cur.fetchall()
        if not rows:
            out.append(_warn(f'unit_bounds[{var}]', 'no scored days in the last 7', None))
            continue
        bad = [(m, b, n) for m, b, n in rows if b is not None and abs(b) > bound]
        worst = rows[0]
        measured = {'bound': bound, 'worst_model': worst[0],
                    'worst_mean_bias': round(float(worst[1]), 4),
                    'n': int(worst[2]), 'models_checked': len(rows)}
        if bad:
            out.append(_fail(
                f'unit_bounds[{var}]',
                'mean 7-day bias past the physical bound: ' + ', '.join(
                    f'{m} {b:+.3f} (n={n})' for m, b, n in bad),
                measured))
        else:
            out.append(_ok(f'unit_bounds[{var}]',
                           f'worst |bias| {abs(float(worst[1])):.3f} within {bound}', measured))
    return out


def check_dewpoint_depression(cur) -> list:
    """Dewpoint against temperature, per model, from the forecasts themselves.

    Needs no truth data, so it covers models that are collected but not yet
    scored -- the gap that let HRRR store 850 mb dew point as dewpoint_2m for
    nine days while every bias check passed.
    """
    cur.execute("""
        SELECT t.model_name,
               count(*)                                              AS n,
               avg(t.value - d.value)                                AS mean_dep,
               100.0 * count(*) FILTER (WHERE d.value > t.value) / count(*) AS pct_inverted,
               max(t.value - d.value)                                AS max_dep
        FROM forecast_station_points t
        JOIN forecast_station_points d
          ON  d.model_name = t.model_name AND d.point_id  = t.point_id
          AND d.init_time  = t.init_time  AND d.valid_time = t.valid_time
          AND d.variable   = 'dewpoint_2m'
        WHERE t.variable = 'temperature_2m'
        GROUP BY 1 HAVING count(*) >= %s
        ORDER BY 1
    """, (DEWPOINT_MIN_N,))
    rows = cur.fetchall()
    if not rows:
        return [_warn('dewpoint_depression',
                      'no model has both temperature and dewpoint stored', None)]
    out = []
    for model, n, mean_dep, pct_inv, max_dep in rows:
        measured = {'n': int(n), 'mean_depression_k': round(float(mean_dep), 2),
                    'pct_inverted': round(float(pct_inv), 3),
                    'max_depression_k': round(float(max_dep), 2),
                    'max_mean_depression_k': DEWPOINT_MAX_MEAN_DEPRESSION_K,
                    'max_pct_inverted': DEWPOINT_INVERSION_MAX_PCT}
        name = f'dewpoint_depression[{model}]'
        problems = []
        if float(pct_inv) > DEWPOINT_INVERSION_MAX_PCT:
            problems.append(f'{pct_inv:.2f} pct of rows have dewpoint above '
                            f'temperature, which is impossible')
        if float(mean_dep) > DEWPOINT_MAX_MEAN_DEPRESSION_K:
            problems.append(f'mean depression {mean_dep:.2f} K suggests a wrong '
                            f'level or field, not dry air')
        if problems:
            out.append(_fail(name, '; '.join(problems), measured))
        else:
            out.append(_ok(name, f'mean depression {mean_dep:.2f} K, '
                                 f'{pct_inv:.2f} pct inverted', measured))
    return out


def check_coordinate_distance(cur) -> list:
    cur.execute("""
        SELECT count(*), max(distance_km), min(model_name)
        FROM forecast_station_points
        WHERE distance_km > %s AND retained_at > now() - interval '%s hours'
    """ % ('%s', DUPLICATE_WINDOW_HOURS), (MAX_POINT_DISTANCE_KM,))
    n, worst, example = cur.fetchone()
    measured = {'points_past_limit': int(n or 0),
                'worst_distance_km': float(worst) if worst is not None else None,
                'limit_km': MAX_POINT_DISTANCE_KM}
    if n:
        return [_fail('coordinate_distance',
                      f'{n} points further than {MAX_POINT_DISTANCE_KM} km from the station '
                      f'requested (worst {worst:.1f} km, e.g. {example})', measured)]
    return [_ok('coordinate_distance', 'all stored points within limit', measured)]


def check_duplicates(cur) -> list:
    """Natural-key duplicates.

    A duplicate leaves every mean right and every n wrong, so the population a
    figure was measured on quietly stops being what it claims. This happened
    for real on 2026-12-14, when two replay processes ran concurrently and
    wrote exactly two rows per target.

    Two different checks, because the two cases have different costs and
    different failure modes:

    GUARDED tables already carry a UNIQUE index on their natural key, so a
    duplicate is impossible while that index exists. Scanning them proves a
    database invariant: on forecast_station_points that is a 15M-row group-by
    that ran for over 4 minutes and could not, even in principle, find
    anything. A check that expensive gets switched off, and then nothing is
    checked at all. What can really go wrong is the index being dropped or a
    table being rebuilt without it, so that is what is asserted, in
    milliseconds.

    UNGUARDED tables have no such index and must actually be counted.
    selector_pick_log is one: its only unique index is on the surrogate id,
    which is why the concurrent replay was able to double every row.
    """
    out = []

    guarded = {
        'forecast_station_points':
            ['model_name', 'point_id', 'variable', 'init_time', 'valid_time'],
        'observations': ['station_id', 'obs_time', 'variable'],
    }
    for table, key in guarded.items():
        cur.execute("""
            SELECT indexdef FROM pg_indexes
            WHERE tablename = %s AND indexdef LIKE 'CREATE UNIQUE INDEX%%'
        """, (table,))
        defs = [r[0] for r in cur.fetchall()]
        covered = any(all(col in d for col in key) for d in defs)
        name = f'duplicate_guard[{table}]'
        measured = {'natural_key': key, 'unique_indexes': len(defs),
                    'guarded': covered}
        if covered:
            out.append(_ok(name, 'unique index on the natural key is present', measured))
        else:
            # Not merely "no guard": without it, duplicates may already exist.
            out.append(_fail(
                name,
                f'no unique index covers {key}; duplicates are possible and may '
                f'already be present -- scan this table before trusting any count',
                measured))

    # selector_pick_log has no unique index on its natural key, so duplicates
    # are possible here and have happened: on 2026-12-14 two replay processes
    # ran at once and wrote exactly two rows per target.
    #
    # Repeated serving is NOT itself a fault. A client may legitimately ask for
    # the same station, variable and hour twice, and recording both is what an
    # audit trail is for; selector_pick_skill aggregates one row per target so
    # a re-serve cannot skew a mean. A batch source is different: a replay
    # visits each target once by construction, so a duplicate there means two
    # writers ran concurrently and every count drawn from that run is wrong.
    cur.execute("""
        SELECT served_by, count(*) FROM (
            SELECT served_by FROM selector_pick_log
            GROUP BY served_by, canon_variable, station_id, valid_time
            HAVING count(*) > 1) d
        GROUP BY 1
    """)
    dupes = cur.fetchall()
    if not dupes:
        out.append(_ok('duplicates[selector_pick_log]', 'no duplicate keys',
                       {'duplicate_keys': 0}))
    for served_by, n in dupes:
        measured = {'served_by': served_by, 'duplicate_keys': int(n)}
        batch = (served_by or '').startswith('replay')
        name = f'duplicates[selector_pick_log/{served_by}]'
        if batch:
            out.append(_fail(
                name,
                f'{n} targets hold more than one row from a batch source, which '
                f'visits each target once: two writers ran concurrently and any '
                f'count from this run is wrong', measured))
        else:
            out.append(_warn(
                name,
                f'{n} targets served more than once (legitimate for a live '
                f'caller; selector_pick_skill takes one row per target)', measured))
    return out


def check_live_picks(cur) -> list:
    """Stage 9 is producing prospective picks.

    This is the only check whose failure cannot be repaired after the fact.
    A stale feature store can be rebuilt; a missing hour of PROSPECTIVE picks
    is gone -- the whole point of the row is that it was written before its
    valid hour, and no later run can manufacture one. So this fails loudly on
    a two-hour gap rather than warning.

    It deliberately counts only served_by='live'. Replay rows are written by
    hand, in bulk, for past targets; counting them here would let a replay mask
    a dead driver, which is the exact confusion selector_pick_log exists to
    prevent.
    """
    cur.execute("""
        SELECT count(*),
               max(served_at),
               extract(epoch from now() - max(served_at))/3600.0
        FROM selector_pick_log
        WHERE served_by = 'live'
          AND served_at > now() - make_interval(hours => %s::int)
    """, (int(LIVE_PICK_MAX_GAP_H),))
    n, newest, age_h = cur.fetchone()
    measured = {'n_in_window': int(n or 0),
                'newest_served_at': str(newest) if newest else None,
                'age_h': round(float(age_h), 2) if age_h is not None else None,
                'max_gap_h': LIVE_PICK_MAX_GAP_H}

    # First-run grace: before the driver has ever run there is nothing to be
    # stale, and a check that fails on an empty table would have been failing
    # for every day of this project's life -- which is how an alarm gets
    # ignored before it ever means anything.
    cur.execute("SELECT count(*), min(served_at) FROM selector_pick_log "
                "WHERE served_by = 'live'")
    n_ever, first_ever = cur.fetchone()
    measured['n_ever'] = int(n_ever or 0)
    measured['first_ever_served_at'] = str(first_ever) if first_ever else None
    if not n_ever:
        return [_warn('live_picks',
                      'the live driver has never run; no prospective picks '
                      'exist yet', measured)]

    if not n:
        return [_fail('live_picks',
                      f'no prospective pick logged in the last '
                      f'{LIVE_PICK_MAX_GAP_H:g} h (newest ever '
                      f'{measured["newest_served_at"] or "none"}); stage 9 is '
                      f'down and this evidence cannot be backfilled',
                      measured)]
    return [_ok('live_picks',
                f'{int(n):,} prospective picks in the last '
                f'{LIVE_PICK_MAX_GAP_H:g} h, newest '
                f'{float(age_h):.2f} h ago', measured)]


def check_model_coverage(cur) -> list:
    """Each model's share of live-verifiable station-hours.

    LEAD-BLIND: this counts presence at a station-hour and ignores which leads
    the model provides, so an hourly model with a short horizon scores high --
    RAP (21 h) and HRRR (18 h) both measure ~97%. P2-4 replaces this with
    expected cases from the roster (site x model x variable x run x lead).
    """
    cur.execute("""
        WITH live AS (
            SELECT station_id FROM lattice_stations
            WHERE obs_type IN ('METAR','NDBC')
        ),
        hours AS (
            SELECT generate_series(
                date_trunc('hour', now() - make_interval(days => %s::int)),
                date_trunc('hour', now() - interval '1 hour'),
                interval '1 hour') AS vt
        ),
        denom AS (
            SELECT (SELECT count(*) FROM live) * (SELECT count(*) FROM hours)
                   AS n
        )
        SELECT f.model_name,
               count(DISTINCT (f.point_id, f.valid_time)) AS covered,
               (SELECT n FROM denom) AS possible
        FROM forecast_station_points f
        JOIN live ON live.station_id = f.point_id
        WHERE f.variable IN (%s, 'u_wind_10m')
          AND f.valid_time >= date_trunc('hour',
                                 now() - make_interval(days => %s::int))
          AND f.valid_time <  date_trunc('hour', now())
        GROUP BY 1
    """, (COVERAGE_WINDOW_DAYS, COVERAGE_VARIABLE, COVERAGE_WINDOW_DAYS))
    rows = {r[0]: (int(r[1]), int(r[2])) for r in cur.fetchall()}
    if not rows:
        return [_fail('model_coverage',
                      'no model has any station-hour in the window; either '
                      'collection has stopped or lattice_stations is empty',
                      {'window_days': COVERAGE_WINDOW_DAYS})]

    out = []
    for model, floor in sorted(COVERAGE_FLOOR.items()):
        covered, possible = rows.get(model, (0, next(iter(rows.values()))[1]))
        share = covered / possible if possible else 0.0
        measured = {'covered': covered, 'possible': possible,
                    'coverage_pct': round(100 * share, 1),
                    'floor_pct': round(100 * floor, 1),
                    'window_days': COVERAGE_WINDOW_DAYS}
        name = f'model_coverage[{model}]'
        if share < floor * 0.75:
            out.append(_fail(name, f'{100*share:.1f} pct of live station-hours (lead-blind), '
                                   f'floor {100*floor:.0f} pct', measured))
        elif share < floor:
            out.append(_warn(name, f'{100*share:.1f} pct of live station-hours (lead-blind), '
                                  f'below the {100*floor:.0f} pct floor',
                             measured))
        else:
            out.append(_ok(name, f'{100*share:.1f} pct of live station-hours (lead-blind)',
                           measured))

    # Models whose ceiling is not ours to raise: reported, never failed.
    for model, reason in sorted(COVERAGE_CEILING_REASON.items()):
        if model not in rows:
            continue
        covered, possible = rows[model]
        share = covered / possible if possible else 0.0
        out.append(_ok(f'model_coverage[{model}]',
                       f'{100*share:.1f} pct, ceiling not ours to raise: {reason}',
                       {'covered': covered, 'possible': possible,
                        'coverage_pct': round(100 * share, 1),
                        'ceiling_reason': reason}))
    return out


# A time shift hides from every other check here: the rows are present, fresh,
# in range and self-consistent. What it cannot hide from is the sun. 2 m
# temperature peaks in mid-afternoon LOCAL SOLAR time at every station on
# earth, so converting the UTC hour of each station's warmest mean hour by its
# own longitude must land in the afternoon. The hindcast load was 7-8 h late
# and put that peak near midnight.
#
# Deliberately NOT the originally suggested form -- each hindcast station's
# error by hour of day against the live METAR record at the same station --
# because hindcast and live share no stations, so that comparison has an empty
# join and would have passed silently forever.
SOLAR_PEAK_WINDOW = (10.0, 20.0)   # generous; a 7-8 h shift lands well outside
SOLAR_MIN_STATIONS = 3
# A station needs most of the day present before its warmest hour means
# anything. At lead 1 alone, hindcast had two hours out of twenty-four.
SOLAR_MIN_HOURS = 18
SOLAR_WINDOW_DAYS = 60


def check_time_alignment(cur) -> list:
    """Each source's diurnal temperature peak must fall in local afternoon."""
    cur.execute("""
        WITH bounds AS (
            SELECT source, max(valid_time) AS hi
            FROM lattice_cases
            WHERE canon_variable = 'temperature_2m'
            GROUP BY 1
        ),
        slice AS (
            SELECT c.source, c.station_id,
                   extract(hour FROM c.valid_time AT TIME ZONE 'UTC')::int
                       AS utc_hour,
                   avg(c.observed_value) AS mean_t
            FROM lattice_cases c
            JOIN bounds b ON b.source = c.source
            WHERE c.canon_variable = 'temperature_2m'
              -- Leads are pooled, not pinned to 1. Hindcast forecasts come
              -- from the 00Z and 12Z cycles, so at lead 1 its valid times
              -- land on exactly two hours of the day -- 01Z and 13Z -- and
              -- the "peak" was then just the warmer of two samples, which
              -- says nothing about where the sun is. Leads 1..48 from those
              -- two cycles cover all 24 hours several times over.
              AND c.lead_time_hours BETWEEN 1 AND 48
              AND c.valid_time > b.hi - make_interval(days => %s::int)
            GROUP BY 1, 2, 3
        ),
        -- An argmax over hours is only meaningful if the hours are actually
        -- there. Counting them per station is what turns a two-point sample
        -- into a WARN instead of a confident wrong answer.
        covered AS (
            SELECT source, station_id, count(DISTINCT utc_hour) AS n_hours
            FROM slice GROUP BY 1, 2
        ),
        peak AS (
            SELECT DISTINCT ON (s.source, s.station_id)
                   s.source, s.station_id, s.utc_hour, c.n_hours
            FROM slice s
            JOIN covered c ON c.source = s.source
                          AND c.station_id = s.station_id
            ORDER BY s.source, s.station_id, s.mean_t DESC
        )
        SELECT p.source,
               count(*) FILTER (WHERE p.n_hours >= %s) AS stations,
               count(*) AS stations_all,
               percentile_cont(0.5) WITHIN GROUP (
                   ORDER BY ((p.utc_hour + st.lon / 15.0)::numeric + 24) %% 24
               ) FILTER (WHERE p.n_hours >= %s) AS median_solar_hour
        FROM peak p
        JOIN lattice_stations st ON st.station_id = p.station_id
        WHERE st.lon IS NOT NULL
        GROUP BY 1
    """, (SOLAR_WINDOW_DAYS, SOLAR_MIN_HOURS, SOLAR_MIN_HOURS))

    out = []
    lo, hi = SOLAR_PEAK_WINDOW
    for source, stations, stations_all, solar in cur.fetchall():
        name = f'time_alignment[{source}]'
        if stations < SOLAR_MIN_STATIONS or solar is None:
            out.append(_warn(
                name,
                f'only {stations} of {stations_all} stations have '
                f'>= {SOLAR_MIN_HOURS} distinct hours of day in the window; '
                'too sparse to locate a diurnal peak',
                {'stations': stations, 'stations_all': stations_all,
                 'min_hours': SOLAR_MIN_HOURS}))
            continue
        solar = float(solar)
        measured = {'source': source,
                    'stations': stations,
                    'median_solar_peak_hour': round(solar, 2),
                    'window': list(SOLAR_PEAK_WINDOW),
                    'slice_days': SOLAR_WINDOW_DAYS}
        if lo <= solar <= hi:
            out.append(_ok(name, f'diurnal peak at {solar:.1f} h local solar',
                           measured))
        else:
            out.append(_fail(
                name,
                f'diurnal temperature peak at {solar:.1f} h local solar, '
                f'outside {lo:.0f}-{hi:.0f} h: this source\'s timestamps look '
                'shifted against the sun',
                measured))
    if not out:
        out.append(_warn('time_alignment', 'no source had usable temperature '
                                           'rows in the window', {}))
    return out


# P2-4: completeness against what each model publishes.
#
# The window the summary table is allowed to be behind before the check calls
# it stale. The producer runs daily, so 30 h gives one missed run's grace
# before a silent producer becomes a visible failure -- a stale table that is
# never policed is how a green check comes to mean nothing.
P2_COVERAGE_MAX_AGE_HOURS = 30
# A row more than this far behind the newest one was not refreshed by the
# latest producer run. Two hours of slack covers a long run's own spread.
P2_COVERAGE_STALE_ROW_HOURS = 2.0
P2_COVERAGE_FLOOR_PCT = 95.0


def check_expected_case_coverage(cur) -> list:
    """Each model's share of the cases the ROSTER says it should deliver.

    This is the lead-aware replacement for check_model_coverage, which counts
    presence at a station-hour and so lets a short-horizon model score ~97 pct
    by being hourly over the few leads it does provide.

    The figures are read from p2_coverage_summary rather than computed here.
    One pass over ~9.8M expected cases takes minutes on this disk, and this
    check runs hourly inside a 600 s statement timeout shared with 77 others;
    computing it here is how check_model_coverage timed out on 2026-12-17 and
    took nine unrelated checks down with it. scripts/p2_coverage.py is the
    producer.

    FAIL below 95 pct on the new path, WARN on the old. The split is not
    leniency: a model still on the grid-lift path CANNOT reach 95 pct however
    healthy it is, because the old collectors fetch a hand-picked slice of
    leads -- GFS fetched 6 of 209. Failing those models would be failing them
    for the very thing P2-3 is fixing, and a check that is red for a known
    reason stops being read.
    """
    cur.execute("SELECT to_regclass('p2_coverage_summary')")
    if cur.fetchone()[0] is None:
        return [_warn('expected_case_coverage',
                      'p2_coverage_summary does not exist yet; run '
                      'scripts/p2_coverage.py', None)]

    cur.execute("""
        SELECT model_name, path, expected, collected, out_of_domain, missing,
               pct_present, denominator_trusted, verdict,
               extract(epoch FROM (now() - computed_at)) / 3600.0 AS age_hours
        FROM p2_coverage_summary
        ORDER BY model_name
    """)
    rows = cur.fetchall()
    if not rows:
        return [_warn('expected_case_coverage',
                      'p2_coverage_summary is empty', None)]

    out = []
    # The NEWEST row dates the producer's last run, which is what "has the
    # producer stopped" actually asks. This used to take max(age) -- the OLDEST
    # row -- and so conflated two different failures: scripts/p2_coverage.py
    # upserts one row per model it FINDS in the window, so a model that stops
    # delivering leaves its last row behind untouched and ages forever. On
    # 2026-12-24 a single stale HYCOM row (34.0 h, left from 2026-12-23 because
    # HYCOM's cron was disabled and it had nothing in the window) failed this
    # check while the producer had in fact run 1.2 h earlier. A model going
    # quiet is a real signal, but it is not this one, and reporting it here
    # would have hidden a genuinely stopped producer behind a known-stale model.
    age = min(float(r[9]) for r in rows)
    if age > P2_COVERAGE_MAX_AGE_HOURS:
        out.append(_fail(
            'expected_case_coverage[freshness]',
            f'p2_coverage_summary is {age:.1f} h old, past the '
            f'{P2_COVERAGE_MAX_AGE_HOURS} h limit; the figures below are not '
            f'current and the producer has probably stopped',
            {'age_hours': round(age, 1)}))
    else:
        out.append(_ok('expected_case_coverage[freshness]',
                       f'summary is {age:.1f} h old',
                       {'age_hours': round(age, 1)}))

    # The other half of what max(age) used to bundle in: rows the newest run did
    # not refresh. Those models delivered nothing in the window, so their
    # figures below are carried over and must not be read as current.
    stale = sorted((r[0], float(r[9])) for r in rows
                   if float(r[9]) - age > P2_COVERAGE_STALE_ROW_HOURS)
    if stale:
        out.append(_warn(
            'expected_case_coverage[stale_rows]',
            f'{len(stale)} model(s) were not refreshed by the latest run and '
            f'delivered nothing in its window, so their figures below are '
            f'carried over: '
            + ', '.join(f'{m} ({a:.1f} h)' for m, a in stale),
            {'models': [m for m, _ in stale]}))
    else:
        out.append(_ok('expected_case_coverage[stale_rows]',
                       'every model row was refreshed by the latest run',
                       {'models': []}))

    for (model, path, expected, collected, ood, missing, pct,
         trusted, verdict, _age) in rows:
        measured = {'expected': int(expected), 'collected': int(collected),
                    'out_of_domain': int(ood), 'missing': int(missing),
                    'pct_present': float(pct), 'path': path,
                    'denominator_trusted': bool(trusted)}
        name = f'expected_case_coverage[{model}]'
        detail = (f'{model} on the {path} path: {collected:,} of '
                  f'{expected:,} expected cases ({float(pct):.1f}%), '
                  f'{missing:,} missing, {ood:,} out of domain')
        if verdict == 'UNSCORED':
            # P2-2's rule: a denominator the vendor never stated is not a
            # denominator. Scoring against an inferred one reports our own
            # guess back to us, so no verdict is issued for these.
            out.append(_ok(name, detail + ' -- denominator not vendor-stated, '
                                         'so not scored', measured))
        elif verdict == 'FAIL':
            out.append(_fail(name, detail + f' -- below the '
                                            f'{P2_COVERAGE_FLOOR_PCT:.0f}% floor '
                                            f'on the new path', measured))
        elif verdict == 'WARN':
            out.append(_warn(name, detail + ' -- still on the old path, where '
                                            'the collector fetches a slice of '
                                            'the published leads', measured))
        else:
            out.append(_ok(name, detail, measured))
    return out


# Models configured in open_meteo_collector that return nothing at any registry
# site: two Europe-domain models whose key the API omits entirely here, and
# ACCESS-G, whose upstream directory last recorded a run in June 2025.
#
# They are the canary for the cross-key defect. Every row ever stored under
# these three names was another model's forecast, written there because the
# parser accepted Open-Meteo's bare, unsuffixed response key -- which the API
# returns only when exactly one model was requested -- for every entry of its
# model map. A row appearing here again means that fallback is back.
NEVER_DELIVERING_MODELS = ['BOM_ACCESS_G', 'DWD_ICON_EU', 'MF_ARPEGE_EU']


def check_cross_written_models(cur) -> list:
    """No row may exist under a model that cannot deliver one.

    A cheap, exact canary rather than a broad duplicate hunt: comparing every
    model's values against every other model's is a self-join over 2 billion
    rows, while this is an indexed lookup on three names. It cannot catch every
    form of cross-writing, but it catches THIS one, which is the one that
    happened -- and it catches it on the first run rather than after fourteen
    days and 3.7M rows.
    """
    cur.execute("""
        SELECT model_name, count(*), max(init_time)
        FROM model_forecasts
        WHERE model_name = ANY(%s)
          AND init_time > now() - interval '36 hours'
        GROUP BY 1 ORDER BY 1
    """, (NEVER_DELIVERING_MODELS,))
    rows = cur.fetchall()
    if not rows:
        return [_ok('cross_written_models',
                    f'no rows under {len(NEVER_DELIVERING_MODELS)} models that '
                    f'cannot deliver any', {'models': NEVER_DELIVERING_MODELS})]
    out = []
    for model, n, latest in rows:
        out.append(_fail(
            f'cross_written_models[{model}]',
            f'{n:,} rows exist under {model}, which returns nothing at any '
            f'registry site -- latest {latest:%Y-%m-%d %HZ}. These are another '
            f'model\'s values written under this name; the bare-response-key '
            f'fallback in the Open-Meteo parser has returned.',
            {'rows': int(n)}))
    return out


# A model's own published maximum lead. A row past it did not come from that
# model: the Open-Meteo parser used to fill a null -- a lead past the model's
# range, or a site outside its domain -- with whichever model's values were in
# hand. These two limits are confirmed twice over, from the roster and
# independently from probe_native_step.py.
POINT_LEAD_LIMIT = {'CMC_HRDPS': 48, 'MF_ARPEGE_WORLD': 102}


def check_point_store_lead_range(cur) -> list:
    """No point row may sit past its own model's published lead range.

    This table was missed the first time. The quarantine cleaned
    model_forecasts, but retain_station_forecasts.py had already lifted the
    same fabricated rows into forecast_station_points -- the table P2-3 and
    P2-4 actually read -- leaving 931,742 orphaned copies whose sources were
    gone. Coverage reads this table, so they would have scored two models
    against values neither produced.
    """
    out = []
    for model, limit in sorted(POINT_LEAD_LIMIT.items()):
        cur.execute("""
            SELECT count(*), max(init_time)
            FROM forecast_station_points
            WHERE model_name = %s AND lead_time_hours > %s
        """, (model, limit))
        n, latest = cur.fetchone()
        name = f'point_store_lead_range[{model}]'
        if not n:
            out.append(_ok(name, f'no rows past {limit}h', {'limit_h': limit}))
            continue
        out.append(_fail(
            name,
            f'{n:,} point rows sit past {model}\'s published {limit}h range -- '
            f'latest init {latest:%Y-%m-%d %HZ}. A lead past a model\'s own '
            f'range cannot hold its output; these are another model\'s values. '
            f'Check the Open-Meteo parser and retain_station_forecasts.py.',
            {'rows': int(n), 'limit_h': limit}))
    return out


# Rows whose init_time is the hour the collector ran rather than the hour the
# model ran. Their valid_time is still right -- it came from the API response --
# so verification pairs them correctly; what is wrong is lead_time_hours, and
# therefore every number reported BY LEAD. This is a visibility check, not a
# gate: filtering the live candidate query on trust would stop picks flowing,
# which is the one thing that must not happen. The filter belongs in the
# backfill and the matched-case ranking, which key on lead.
INIT_TRUST_WINDOW_HOURS = 24
INIT_TRUST_FLOOR_PCT = 90.0


def check_init_time_trust(cur) -> list:
    """What share of recent Open-Meteo rows carry a real run time.

    Expected to climb to ~100% as pre-fix runs age out of the window. A fall
    means a collector has gone back to stamping the collection hour -- which is
    how this was missed for weeks the first time, because nothing reported it.
    """
    # Deliberately not init_time_trusted() per row. Exactness is a property of
    # a RUN -- every row sharing (model_name, init_time) was written under one
    # resolution -- so the rows are folded to runs first and the ledger is
    # joined once per run instead of called 1.6 million times. The per-row form
    # took 25 s on an idle database, which is most of what stage 9 used to cost
    # in total.
    cur.execute("""
        WITH runs AS (
            SELECT f.model_name, f.init_time, count(*) AS rows
            FROM model_forecasts f
            JOIN model_roster r ON r.model_name = f.model_name
                               AND r.om_slug IS NOT NULL
            WHERE f.init_time >= now() - make_interval(hours => %s)
            GROUP BY 1, 2
        )
        SELECT coalesce(sum(runs.rows) FILTER (WHERE s.exact), 0),
               coalesce(sum(runs.rows), 0)
        FROM runs
        LEFT JOIN om_run_state s USING (model_name, init_time)
    """, (INIT_TRUST_WINDOW_HOURS,))
    trusted, total = cur.fetchone()
    # sum() returns Decimal; the rest of this function does float arithmetic.
    trusted, total = int(trusted or 0), int(total or 0)
    if not total:
        return [_ok('init_time_trust',
                    'no Open-Meteo rows in the window to judge', {})]
    pct = 100.0 * trusted / total
    detail = {'trusted': int(trusted), 'total': int(total), 'pct': round(pct, 1)}
    msg = (f'{trusted:,} of {total:,} Open-Meteo rows in {INIT_TRUST_WINDOW_HOURS}h '
           f'carry a resolved run time ({pct:.1f}%)')
    if pct >= INIT_TRUST_FLOOR_PCT:
        return [_ok('init_time_trust', msg, detail)]
    return [_warn('init_time_trust',
                  msg + f' -- below {INIT_TRUST_FLOOR_PCT:.0f}%. Rows without one '
                  f'have a wrong lead_time_hours, so anything reported by lead '
                  f'is wrong for them. Pairing is unaffected: valid_time comes '
                  f'from the API response.', detail)]


CHECKS = [
    check_live_picks,
    check_time_alignment,
    check_model_coverage,
    check_expected_case_coverage,
    check_cross_written_models,
    check_init_time_trust,
    check_point_store_lead_range,
    check_feature_store_freshness,
    check_resolved_cases,
    check_collector_freshness,
    check_observation_freshness,
    check_unit_bounds,
    check_dewpoint_depression,
    check_coordinate_distance,
    check_duplicates,
]


def run() -> tuple:
    findings = []
    with get_db_connection() as conn:
        # autocommit, so each check stands alone. Sharing one transaction
        # across every check made a single slow query fatal to the whole run:
        # when check_model_coverage hit the statement timeout on 2026-12-17,
        # the transaction went to aborted and the nine checks after it all
        # reported "current transaction is aborted" -- nine failures invented
        # by one, and 63 checks never run at all. A blanket red report is
        # worse than a slow one: it hides whichever check really did fail.
        #
        # Autocommit also means statement_timeout survives (SET inside a
        # transaction that later rolls back is reverted with it), and each
        # check reads current data rather than a snapshot taken when the run
        # began -- which is what a freshness check is for.
        conn.autocommit = True
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '600s'")
        for check in CHECKS:
            try:
                findings.extend(check(cur))
            except Exception as exc:  # noqa: BLE001
                # A check that cannot run is reported as a failure, never
                # skipped: silence is what made the last two checks useless.
                findings.append(_fail(check.__name__, f'check raised: {exc}', None))
                # Belt and braces: under autocommit there should be nothing to
                # roll back, but a check that opened its own block explicitly
                # would leave one, and that is exactly the state this guards.
                if conn.status != psycopg2.extensions.STATUS_READY:
                    conn.rollback()
        cur.close()
    fails = [f for f in findings if f['status'] == 'FAIL']
    return findings, fails


def main() -> int:
    findings, fails = run()
    warns = [f for f in findings if f['status'] == 'WARN']

    report = {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'n_checks': len(findings),
        'n_fail': len(fails),
        'n_warn': len(warns),
        'findings': findings,
    }
    out_dir = _ROOT / 'output' / 'health'
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f'{date.today().isoformat()}.json'
    def _jsonable(o):
        # Postgres numeric arrives as Decimal, which json cannot encode. Coerce
        # rather than str() it, so the report stays numerically comparable.
        if isinstance(o, Decimal):
            return float(o)
        return str(o)

    out_path.write_text(
        json.dumps(report, indent=2, sort_keys=True, default=_jsonable))

    for f in findings:
        line = f"{f['status']:4} {f['check']}: {f['detail']}"
        (logger.error if f['status'] == 'FAIL'
         else logger.warning if f['status'] == 'WARN' else logger.info)(line)
    logger.info(f'report written to {out_path}')

    if fails:
        logger.error(f'{len(fails)} of {len(findings)} checks FAILED')
        return 1
    logger.success(f'all {len(findings)} checks passed ({len(warns)} warnings)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
