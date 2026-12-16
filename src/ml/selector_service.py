#!/usr/bin/env python3
"""
Serve the trained per-candidate selectors against live forecasts.

What this is
------------
The six models in models/selector_<variable>_error.pkl score ONE candidate
forecast at a time and predict its absolute error. The selector's answer is the
argmin over candidates. This module is the serve-time half of that: it builds
the same 19 features the trainer used, from data that exists before any
observation does, and returns the pick.

Why it is a new module rather than a change to model_recommender.recommend()
---------------------------------------------------------------------------
They are different models of the problem, not two versions of one. The old
recommender classifies over a fixed roster of model NAMES for a whole region,
so adding a member means retraining and its output cannot rank a model it never
saw. These selectors score a candidate from its conditions and recent skill, so
the roster is free to change -- which is the entire reason model_id was dropped
as a feature. Bending recommend() into this shape would have left a function
whose name, arguments and docstring all described the old contract.

The feature contract, and why serving is possible at all
-------------------------------------------------------
Of the 19 features, none requires an observation:

  from the request      lead_time_hours, lead_bucket, month, hour_sin,
                        hour_cos, doy_sin, doy_cos, lat, lon
  from the candidates   n_models, fcst_sd, fcst_range, dev_from_mean, z_in_case
  from past skill       mae_7d, mae_30d, bias_7d, n_7d, rank_7d

The last group is the only external dependency, and it reads
lattice_model_rolling addressed by DECISION date -- the same point-in-time join
the feature store uses. That is what stops a live pick from being scored with
skill statistics that did not exist when the forecast was issued.

Every derivation below is a deliberate mirror of build_feature_store.py and
train_selector.py. A serving path that computes a feature even slightly
differently from the trainer produces a model that is quietly wrong rather than
loudly broken, so each one carries a pointer to its source of truth.
"""
from __future__ import annotations

import pickle
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
from loguru import logger

from src.utils.database import get_db_connection

MODEL_DIR = Path(__file__).resolve().parents[2] / 'models'

# Mirrors lead_bucket() in sql/create_feature_store.sql. Kept as data rather
# than a chain of ifs so it reads against the SQL side by side.
LEAD_BUCKET_EDGES = [(6, 1), (12, 2), (24, 3), (48, 4), (96, 5), (168, 6), (240, 7)]

# OBS_LAG_DAYS in build_feature_store.py. The rolling windows end this many
# days before the decision date, because an observation is not available the
# instant its valid time passes.
OBS_LAG_DAYS = 1

_BUNDLES: Dict[str, Dict[str, Any]] = {}


def lead_bucket(lead_hours: int) -> int:
    for edge, bucket in LEAD_BUCKET_EDGES:
        if lead_hours < edge:
            return bucket
    return 8


def load_selector(variable: str) -> Optional[Dict[str, Any]]:
    """Load and cache one variable's selector bundle."""
    if variable in _BUNDLES:
        return _BUNDLES[variable]
    path = MODEL_DIR / f'selector_{variable}_error.pkl'
    if not path.exists():
        logger.error(f"no selector for {variable} at {path}")
        return None
    with open(path, 'rb') as fh:
        bundle = pickle.load(fh)
    if bundle.get('objective') != 'error':
        logger.warning(f"{path.name} has objective={bundle.get('objective')}; "
                       "this module assumes per-candidate error regression")
    _BUNDLES[variable] = bundle
    logger.info(f"loaded {path.name}: {len(bundle['features'])} features, "
                f"trained on {bundle['n_train_cases']:,} cases")
    return bundle


def available_variables() -> List[str]:
    return sorted(p.name[len('selector_'):-len('_error.pkl')]
                  for p in MODEL_DIR.glob('selector_*_error.pkl'))


# ------------------------------------------------------------ candidates ----
# One row per model, taking the FRESHEST init for that valid time. A model that
# has issued several runs covering the same hour is one candidate, not several,
# and the newest run is the one a forecaster would actually be looking at.
#
# Reads forecast_station_points_canon, not the raw table: the canonical view
# applies unit normalisation and the plausibility bounds. Reading the raw table
# here would serve a selector values in whatever unit each collector happened
# to write, which is the bug class those views exist to prevent.
CANDIDATES_SQL = """
WITH direct AS (
    SELECT COALESCE(mi.canonical_model, f.model_name) AS model_name,
           f.value        AS forecast_value,
           f.init_time,
           f.lead_time_hours,
           f.distance_km,
           0              AS pref
    FROM forecast_station_points_canon f
    LEFT JOIN model_identity mi ON mi.model_name = f.model_name
    WHERE f.point_id   = %(station)s
      AND f.variable   = %(variable)s
      AND f.valid_time = %(valid_time)s
      -- as_of_time caps the model runs this decision is allowed to see. NULL
      -- means "everything available", which is right when serving a future
      -- target. It is wrong for a backtest: replaying a target that has
      -- already passed without a cap takes the freshest init, which for a past
      -- hour sits almost on top of it -- a first replay over the last 72 hours
      -- produced an average lead of 2.7 hours and told us nothing about the
      -- 6-240 hour range the system is claimed over.
      AND (%(as_of_time)s::timestamptz IS NULL
           OR f.init_time <= %(as_of_time)s::timestamptz)
),
-- Wind speed reconstructed from its components, for the models that publish
-- u and v and no speed field. Without this the live candidate pool held only
-- the models that happen to carry speed directly, while the selector had been
-- trained on a population that included the component models -- measured on
-- 2026-12-14 for wind_speed_10m since the 2026-09-01 holdout, the unservable
-- half was 50.2 pct of the scored training observations (GFS 15.5, GEFS_MEAN
-- 12.1, IFS_ENS_CTRL 9.6, ECMWF_AIFS 7.2, HRRR 5.3, RAP 0.4, ECMWF_IFS 0.1).
-- Percent signs are spelled out above because psycopg2 reads that character
-- as a placeholder even inside a SQL comment, which is the same trap
-- verify_live.py documents for the modulo operator.
-- always-GFS, the fixed-model baseline the reported gain is measured against,
-- was in that half, so the headline comparison could not be reproduced at
-- serve time at all.
--
-- The pairing conditions match verify_live.py's UV_SQL exactly -- same model,
-- point, init AND valid time -- because a u from one run paired with a v from
-- another is not a wind vector. Direction is deliberately not derived here:
-- its error is angular, and its selector is trained on 23,544 cases against
-- wind speed's 7.3M.
derived AS (
    SELECT COALESCE(mi.canonical_model, u.model_name) AS model_name,
           sqrt(u.value * u.value + v.value * v.value) AS forecast_value,
           u.init_time,
           u.lead_time_hours,
           u.distance_km,
           1              AS pref
    FROM forecast_station_points_canon u
    JOIN forecast_station_points_canon v
      ON  v.model_name = u.model_name
      AND v.point_id   = u.point_id
      AND v.init_time  = u.init_time
      AND v.valid_time = u.valid_time
      AND v.variable   = 'v_wind_10m'
    LEFT JOIN model_identity mi ON mi.model_name = u.model_name
    -- The canonical view bounds u and v separately at +/-120, which does not
    -- bound their magnitude: two in-range components can combine to ~170 m/s,
    -- past the 120 m/s ceiling for speed. The derived value is therefore
    -- checked against wind_speed_10m's own bound, which the view never saw.
    LEFT JOIN lattice_variable_bounds b ON b.variable = 'wind_speed_10m'
    WHERE %(variable)s   = 'wind_speed_10m'
      AND u.variable     = 'u_wind_10m'
      AND u.point_id     = %(station)s
      AND u.valid_time   = %(valid_time)s
      AND (%(as_of_time)s::timestamptz IS NULL
           OR u.init_time <= %(as_of_time)s::timestamptz)
      AND (b.variable IS NULL
           OR sqrt(u.value * u.value + v.value * v.value)
              BETWEEN b.plausible_min AND b.plausible_max)
),
candidates AS (
    SELECT * FROM direct
    UNION ALL
    SELECT * FROM derived
)
-- One row per model, taking the FRESHEST init for that valid time. A model
-- that has issued several runs covering the same hour is one candidate, not
-- several, and the newest run is the one a forecaster would be looking at.
-- pref orders a natively published field ahead of the same quantity derived
-- from components, so a model carrying both (NBM carries speed; HRRR carries
-- gust and components) contributes its published field rather than an
-- arbitrary one of the two.
SELECT DISTINCT ON (c.model_name)
       c.model_name,
       c.forecast_value,
       c.init_time,
       c.lead_time_hours,
       c.distance_km
FROM candidates c
WHERE NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = c.model_name
          AND (x.canon_variable IS NULL OR x.canon_variable = %(variable)s))
ORDER BY c.model_name, c.pref, c.init_time DESC
"""

# Point-in-time rolling skill, addressed by decision date exactly as
# build_feature_store.py addresses it. The stored columns are sums, so the
# means are derived here the same way the feature store derives them.
ROLLING_SQL = """
SELECT canonical_model,
       CASE WHEN n_7d  > 0 THEN sae_7d  / n_7d  END AS mae_7d,
       CASE WHEN n_30d > 0 THEN sae_30d / n_30d END AS mae_30d,
       CASE WHEN n_7d  > 0 THEN se_7d   / n_7d  END AS bias_7d,
       n_7d
FROM lattice_model_rolling
WHERE canon_variable = %(variable)s
  AND lead_bucket    = %(bucket)s
  AND as_of_date     = %(as_of)s
  AND canonical_model = ANY(%(models)s)
"""

STATION_SQL = "SELECT lat, lon FROM lattice_stations WHERE station_id = %s"

# --------------------------------------------------- verified error stats ----
# The Dec 2026 blind hindcast (docs/hindcast/SCORECARD.md on branch
# feature/hindcast-sbir) found that choosing a model per situation is NOT where
# the value is: HD1 and HD2 both failed, and selection contributed +0.3 pp of a
# 12.7% capacity gain. What passed was HD1b and HD3 -- a value corrected by each
# model's verified local error, a band at a chosen risk level, and a Marginal
# flag when the error spread is unusually wide. Everything above this line
# implements the component that failed; this section adds the three that worked.
#
# Note that bias_7d already existed as a FEATURE above: a pooled 7-day bias fed
# to the selector to help it pick. It was never used to correct the value it
# served. The information was present and discarded at the last step.
#
# Addressed by the candidate's own as_of (its init date), the same instant the
# rolling-skill features are addressed by, so this file keeps one point-in-time
# convention. Takes the latest row at or before that date rather than requiring
# an exact match, because the stats job runs nightly and a forecast issued
# early in the day would otherwise find nothing.
MIN_N_ROLL = 20          # hindcast: minimum n for a bias or a sigma
Q_MIN_N = 50             # hindcast: minimum n for a quantile
POOLED_STATION = '*'

# Scopes that carry a verified bias (n_bias >= MIN_N_ROLL). A model resolving to
# anything else gets no correction and no band, so it is not servable as a pick.
ELIGIBLE_SCOPES = ('local', 'pooled')     # the pooled-over-sites fallback row
STATS_MAX_STALE_DAYS = 7  # refuse a stat older than this rather than trust it

ERROR_STATS_SQL = """
SELECT DISTINCT ON (canonical_model, lead_bucket, station_id)
       canonical_model, lead_bucket, station_id, as_of_date,
       n_bias, bias, n_sigma, sigma, n_q, q05, q10, q50, q90, q95, q99
FROM lattice_model_error_stats
WHERE canon_variable  = %(variable)s
  AND station_id      IN (%(station)s, %(pooled)s)
  AND canonical_model = ANY(%(models)s)
  AND lead_bucket     = ANY(%(buckets)s)
  AND as_of_date     <= %(as_of)s
  AND as_of_date     >= %(stale_floor)s
ORDER BY canonical_model, lead_bucket, station_id, as_of_date DESC
"""

MARGINAL_THRESHOLD_SQL = """
SELECT lead_bucket, sigma_threshold
FROM marginal_thresholds
WHERE canon_variable = %(variable)s
"""

# The hindcast clipped every bias-corrected value to the variable's physical
# range -- `(f - bias).clip(lo, hi)` in bias_correct(). Without it a correction
# walks a value outside what the quantity can be: an uncorrected cloud_cover of
# 1.0 with a -0.035 bias becomes 1.035 cloud cover, and its q05 band edge 1.62.
# Reuses lattice_variable_bounds, the same table the canonical views enforce, so
# serving and ingestion cannot disagree about what is physical.
BOUNDS_SQL = """
SELECT plausible_min, plausible_max
FROM lattice_variable_bounds
WHERE variable = %(variable)s
"""


def attach_error_stats(cand: pd.DataFrame, variable: str, station_id: str,
                       cur) -> pd.DataFrame:
    """
    Bias-correct each candidate's value and attach its verified-error band and
    Marginal flag.

    Resolution order per candidate, mirroring the hindcast's qs/qp pair in
    hd1b_ratings(): the site's own stat if it clears the minimum n, else the
    pooled-over-sites stat if that clears it, else nothing. A stat that clears
    neither leaves corrected_value equal to forecast_value and the band NULL --
    never a silent zero, because "no measured bias" and "a measured bias of
    zero" are different claims and only one of them is earned.

    Adds: bias_applied, bias_scope, corrected_value, sigma_verified,
    band_low/band_high, marginal.

    The band is placed around the RAW forecast, not the corrected one, and
    that is deliberate. The stored quantiles are of the signed error
    (forecast - obs) with the bias still in them, so obs's 5th percentile is
    forecast - q95 and its 95th is forecast - q05. Centring them on the
    corrected value would subtract the bias twice, once through the
    correction and again through the quantiles that still contain it.
    """
    out = cand.copy()
    for col in ('bias_applied', 'corrected_value', 'sigma_verified',
                'band_low', 'band_high', 'stats_as_of',
                'band_low_raw', 'band_high_raw', 'band_lambda',
                'band_lambda_as_of'):
        out[col] = None
    out['bias_scope'] = 'none'
    out['marginal'] = None
    out['band_calibrated'] = None
    out['corrected_value'] = out.forecast_value

    if out.empty:
        return out

    # Fetched once per call, not per candidate: the factor depends only on
    # (variable, lead bucket), and every candidate in a case shares the lead.
    lambdas = band_lambdas(cur, variable)

    # One query covers every candidate. as_of varies per candidate (each model
    # has its own init), so take the newest date present and let the per-row
    # merge pick the right row; the DISTINCT ON already collapses to the latest
    # at or before it.
    as_of = max(out['as_of'])
    stats = _fetch(cur, ERROR_STATS_SQL, {
        'variable': variable,
        'station': station_id,
        'pooled': POOLED_STATION,
        'models': out.model_name.tolist(),
        'buckets': [int(b) for b in out.lead_bucket.unique()],
        'as_of': as_of,
        'stale_floor': as_of - timedelta(days=STATS_MAX_STALE_DAYS),
    })
    if stats.empty:
        return out

    local = stats[stats.station_id != POOLED_STATION].set_index(
        ['canonical_model', 'lead_bucket'])
    pooled = stats[stats.station_id == POOLED_STATION].set_index(
        ['canonical_model', 'lead_bucket'])

    thr = _fetch(cur, MARGINAL_THRESHOLD_SQL, {'variable': variable})
    thresholds = dict(zip(thr.lead_bucket, thr.sigma_threshold)) if not thr.empty else {}

    bnd = _fetch(cur, BOUNDS_SQL, {'variable': variable})
    if bnd.empty:
        # No bounds registered is a reason to refuse to clip, not to invent a
        # range. An unclipped value is at least traceable to its inputs.
        lo = hi = None
        logger.warning(f"no plausibility bounds for {variable}; serving unclipped")
    else:
        lo, hi = float(bnd.plausible_min.iloc[0]), float(bnd.plausible_max.iloc[0])

    def _clip(v):
        if v is None or pd.isna(v) or lo is None:
            return v
        return min(max(float(v), lo), hi)

    for i, r in out.iterrows():
        key = (r.model_name, int(r.lead_bucket))
        row, scope = None, 'none'
        for frame, name in ((local, 'local'), (pooled, 'pooled')):
            if key in frame.index:
                c = frame.loc[key]
                if pd.notna(c.bias) and c.n_bias is not None and c.n_bias >= MIN_N_ROLL:
                    row, scope = c, name
                    break
        if row is None:
            # No bias earned. Still take a sigma and band from whichever scope
            # has one, so an uncorrected value can still carry honest spread.
            for frame, name in ((local, 'local'), (pooled, 'pooled')):
                if key in frame.index:
                    row, scope = frame.loc[key], f'{name}_no_bias'
                    break
        if row is None:
            continue

        out.at[i, 'stats_as_of'] = str(row.as_of_date)
        out.at[i, 'bias_scope'] = scope

        if not scope.endswith('_no_bias') and pd.notna(row.bias):
            out.at[i, 'bias_applied'] = float(row.bias)
            out.at[i, 'corrected_value'] = _clip(
                float(r.forecast_value) - float(row.bias))

        if pd.notna(row.sigma) and row.n_sigma and row.n_sigma >= MIN_N_ROLL:
            out.at[i, 'sigma_verified'] = float(row.sigma)
            t = thresholds.get(int(r.lead_bucket))
            if t is not None:
                out.at[i, 'marginal'] = bool(float(row.sigma) > float(t))

        # The band comes off the RAW forecast, not the corrected value.
        #
        # error e = forecast - obs, so obs = forecast - e, and the interval on
        # obs is [forecast - q95, forecast - q05]. The stored quantiles are of
        # raw error, so they already carry the central tendency that `bias`
        # measures. Hanging them on the corrected value would subtract the bias
        # a second time and shift every band by -bias -- a silent error that
        # would look like a plausible interval. Deriving the band from the raw
        # value is also identical to centring de-biased quantiles on the
        # corrected one, so nothing is lost by taking the simpler route.
        #
        # Signed, so the band is asymmetric when the error distribution is --
        # which is the whole reason the quantiles are stored signed.
        if row.n_q and row.n_q >= Q_MIN_N and pd.notna(row.q05) and pd.notna(row.q95):
            raw_low = _clip(float(r.forecast_value) - float(row.q95))
            raw_high = _clip(float(r.forecast_value) - float(row.q05))
            out.at[i, 'band_low_raw'] = raw_low
            out.at[i, 'band_high_raw'] = raw_high

            # P1-7: inflate by the factor fitted for this (variable, lead
            # bucket) on a trailing window. The nominal q05-q95 band was
            # measured covering 82.0 pct where it claims 90 pct, uniformly
            # across sample size, selection, lead and scope -- see
            # docs/P1_7_RESULTS.md. Both half-widths scale by the SAME factor,
            # and the band stays centred on the raw forecast for the reason
            # above; re-centring here would reintroduce the double-subtraction
            # the comment warns about.
            lam = lambdas.get(int(r.lead_bucket))
            if lam is None:
                # No fitted factor: serve the band RAW and say so. Guessing a
                # factor for an uncalibrated cell is how a band stops meaning
                # anything, and a silent 1.0 is indistinguishable from a fitted
                # one to every downstream reader.
                out.at[i, 'band_low'] = raw_low
                out.at[i, 'band_high'] = raw_high
                out.at[i, 'band_lambda'] = 1.0
                out.at[i, 'band_calibrated'] = False
            else:
                f = float(r.forecast_value)
                out.at[i, 'band_low'] = _clip(f - lam['lambda'] * (f - raw_low))
                out.at[i, 'band_high'] = _clip(f + lam['lambda'] * (raw_high - f))
                out.at[i, 'band_lambda'] = lam['lambda']
                out.at[i, 'band_lambda_as_of'] = lam['as_of_date']
                out.at[i, 'band_calibrated'] = True

    return out


def band_lambdas(cur, variable: str) -> dict:
    """Newest inflation factor per lead bucket, at or before today.

    One query per select() call, keyed on the index band_calibration_lookup.
    DISTINCT ON takes the newest as_of_date that is not in the future: a factor
    dated tomorrow must never serve today's pick, or the band would be carrying
    information from after the decision -- the same leak the error statistics
    avoid with window_end = as_of - 1 day.
    """
    cur.execute("""
        SELECT DISTINCT ON (lead_bucket)
               lead_bucket, lambda, as_of_date, n_cal, inherited
        FROM band_calibration
        WHERE canon_variable = %s AND as_of_date <= current_date
        ORDER BY lead_bucket, as_of_date DESC
    """, (variable,))
    return {int(r[0]): {'lambda': float(r[1]), 'as_of_date': r[2],
                        'n_cal': int(r[3]), 'inherited': bool(r[4])}
            for r in cur.fetchall()}


def _fetch(cur, sql, params):
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


def build_features(variable: str, station_id: str, valid_time: datetime,
                   cur, as_of_time: Optional[datetime] = None
                   ) -> Optional[pd.DataFrame]:
    """
    Assemble the candidate table with all 19 features, or None if the case
    cannot be formed.

    as_of_time caps which model runs the decision may use, so a target that has
    already passed can be replayed at the lead it would really have been asked
    at. Leaving it None uses every run available, which is correct for serving
    and wrong for measuring.

    Returns a frame with one row per candidate model.
    """
    valid_time = valid_time.astimezone(timezone.utc)
    if as_of_time is not None:
        as_of_time = as_of_time.astimezone(timezone.utc)

    cand = _fetch(cur, CANDIDATES_SQL,
                  {'station': station_id, 'variable': variable,
                   'valid_time': valid_time, 'as_of_time': as_of_time})
    if cand.empty:
        logger.warning(f"no candidate forecasts for {station_id}/{variable} "
                       f"at {valid_time:%Y-%m-%d %H:%M}Z")
        return None
    if len(cand) < 2:
        # One candidate is not a selection problem. Saying so beats returning
        # the only option dressed up as a recommendation.
        logger.warning(f"only {len(cand)} candidate for {station_id}/{variable} "
                       f"at {valid_time:%Y-%m-%d %H:%M}Z -- nothing to choose between")
        return None

    cur.execute(STATION_SQL, (station_id,))
    row = cur.fetchone()
    if row is None:
        logger.error(f"unknown station {station_id}")
        return None
    lat, lon = row

    # Case shape, mirroring the aggregate in build_feature_store.py. ddof=1 is
    # not cosmetic: the trainer's fcst_sd came from Postgres stddev_samp, which
    # is the sample standard deviation, and pandas .std() defaults to the same.
    # numpy's .std() does NOT -- it would hand the model a systematically
    # smaller spread than it trained on, worst at exactly the small candidate
    # counts a live feed produces.
    fcst_mean = cand.forecast_value.mean()
    fcst_sd = cand.forecast_value.std(ddof=1)
    fcst_range = cand.forecast_value.max() - cand.forecast_value.min()

    # Lead is taken from the candidates rather than the request: the whole
    # point of picking the freshest init per model is that leads differ between
    # them, and lead_time_hours is a per-candidate feature.
    cand['lead_bucket'] = cand.lead_time_hours.apply(lead_bucket)

    cand['n_models'] = len(cand)
    cand['fcst_sd'] = fcst_sd
    cand['fcst_range'] = fcst_range
    cand['dev_from_mean'] = cand.forecast_value - fcst_mean
    # Matches the CASE WHEN t.fcst_sd > 0 guard in the feature store: with no
    # spread there is no z-score, and NULL is what the trainer saw.
    cand['z_in_case'] = ((cand.forecast_value - fcst_mean) / fcst_sd
                         if fcst_sd and fcst_sd > 0 else np.nan)

    # Calendar features come from valid_time in UTC, as in the feature store.
    vt = valid_time
    cand['month'] = vt.month
    doy = int(vt.strftime('%j'))
    hour = vt.hour
    cand['hour_sin'] = np.sin(2 * np.pi * hour / 24)
    cand['hour_cos'] = np.cos(2 * np.pi * hour / 24)
    cand['doy_sin'] = np.sin(2 * np.pi * doy / 365.25)
    cand['doy_cos'] = np.cos(2 * np.pi * doy / 365.25)
    cand['lat'] = lat
    cand['lon'] = lon

    # Rolling skill, one lookup per distinct lead bucket present. The decision
    # date is the init date of each candidate, so two candidates from different
    # cycles get skill as of their own decision points.
    cand['as_of'] = cand.init_time.apply(
        lambda t: t.astimezone(timezone.utc).date())
    frames = []
    for (bucket, as_of), grp in cand.groupby(['lead_bucket', 'as_of']):
        roll = _fetch(cur, ROLLING_SQL,
                      {'variable': variable, 'bucket': int(bucket),
                       'as_of': as_of, 'models': grp.model_name.tolist()})
        merged = grp.merge(roll, how='left',
                           left_on='model_name', right_on='canonical_model')
        frames.append(merged)
    cand = pd.concat(frames, ignore_index=True)

    for col in ('mae_7d', 'mae_30d', 'bias_7d', 'n_7d'):
        if col not in cand:
            cand[col] = np.nan
        cand[col] = pd.to_numeric(cand[col], errors='coerce')

    # rank_7d is derived, never stored -- same window function the trainer
    # applies in load(). NULLS LAST means a model with no history ranks last
    # rather than first, which is the honest default: unknown is not good.
    cand['rank_7d'] = cand.mae_7d.rank(method='min', na_option='bottom')

    return cand


def _f(v) -> Optional[float]:
    """float() that survives None and NaN. Every error-stat column is
    legitimately absent when a model has not earned the statistic, and an
    absent stat must serialise as null, not as 0.0."""
    return None if v is None or pd.isna(v) else float(v)


def select(variable: str, station_id: str, valid_time: datetime,
           require_verified: bool = True,
           as_of_time: Optional[datetime] = None) -> Dict[str, Any]:
    """
    Pick the model to trust for one station, variable and valid time.

    Returns a dict carrying the pick, its predicted absolute error, the full
    ranking, and enough provenance to tell a confident answer from a guess --
    specifically how many candidates had rolling-skill history, because a pick
    made with none is running on conditions alone.
    """
    bundle = load_selector(variable)
    if bundle is None:
        return {'status': 'no_model', 'variable': variable}

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cand = build_features(variable, station_id, valid_time, cur,
                              as_of_time=as_of_time)
            # Attached before prediction only because the cursor is open here.
            # The selector still predicts on the raw features it was trained on
            # -- the extra columns are not in bundle['features'], so they
            # cannot leak into X.
            if cand is not None:
                cand = attach_error_stats(cand, variable, station_id, cur)

    if cand is None:
        return {'status': 'no_case', 'variable': variable,
                'station_id': station_id,
                'valid_time': valid_time.isoformat()}

    feats = bundle['features']
    missing = [f for f in feats if f not in cand.columns]
    if missing:
        # Loud, not silent. A missing feature column would otherwise be filled
        # with NaN and produce a plausible-looking number from a model that was
        # never given the input it was trained on.
        return {'status': 'feature_mismatch', 'missing': missing,
                'variable': variable}

    X = cand[feats].astype(float)
    cand['predicted_abs_error'] = bundle['model'].predict(X)
    cand = cand.sort_values('predicted_abs_error').reset_index(drop=True)

    # ---- eligibility gate ------------------------------------------------
    # A model with no verified error history AT THIS LEAD cannot be bias
    # corrected and carries no band, so serving it as the pick hands the
    # consumer the one forecast the system knows least about -- and the
    # predicted error that won it the top slot is an extrapolation, since the
    # rolling-skill features behind it were NaN.
    #
    # The hindcast's amendment 2 (ELIG_MIN = 0.90) guarded a different hole:
    # it tested input *delivery* over the train period, to keep the scored
    # population common. That rule belongs in training, where the baseline
    # comparison lives. This one tests verified *error* history at the lead
    # being served, which is the property the correction and the band need.
    # Both are needed; neither substitutes for the other.
    cand['eligible'] = cand.bias_scope.isin(ELIGIBLE_SCOPES)
    n_eligible = int(cand.eligible.sum())

    if require_verified and n_eligible:
        best, gate = cand[cand.eligible].iloc[0], 'verified_bias'
    elif require_verified:
        # Serving nothing is worse than serving an unverified pick, but the
        # caller is told which happened rather than left to infer it from a
        # null bias_scope.
        best, gate = cand.iloc[0], 'no_eligible_candidate'
    else:
        best, gate = cand.iloc[0], 'off'

    with_history = int(cand.mae_7d.notna().sum())

    return {
        'status': 'ok',
        'variable': variable,
        'station_id': station_id,
        'valid_time': valid_time.astimezone(timezone.utc).isoformat(),
        'recommended_model': best.model_name,
        'forecast_value': float(best.forecast_value),
        'predicted_abs_error': float(best.predicted_abs_error),

        # The three mechanisms the blind hindcast credited. corrected_value is
        # what a consumer should use; forecast_value is kept beside it so the
        # correction is always auditable rather than baked in invisibly.
        'corrected_value': _f(best.corrected_value),
        'bias_applied': _f(best.bias_applied),
        'bias_scope': best.bias_scope,
        'sigma_verified': _f(best.sigma_verified),
        'band_low': _f(best.band_low),
        'band_high': _f(best.band_high),
        # The uninflated band and the factor that produced the served one, so a
        # reader can always recover what was measured from what was served.
        'band_low_raw': _f(best.band_low_raw),
        'band_high_raw': _f(best.band_high_raw),
        'band_lambda': _f(best.band_lambda),
        'band_lambda_as_of': (best.band_lambda_as_of
                              if pd.notna(best.band_lambda_as_of) else None),
        'band_calibrated': (bool(best.band_calibrated)
                            if pd.notna(best.band_calibrated) else None),
        'marginal': bool(best.marginal) if pd.notna(best.marginal) else None,
        'stats_as_of': best.stats_as_of,
        # Normalised to UTC. Postgres hands back the session timezone, and an
        # init_time rendered with a local offset in a forecast payload invites
        # exactly the off-by-hours mistakes this project already fought once.
        'init_time': best.init_time.astimezone(timezone.utc).isoformat(),
        'lead_time_hours': int(best.lead_time_hours),
        'n_candidates': len(cand),
        # Which rule chose the pick, and how many candidates could have been
        # chosen under it. gate == 'no_eligible_candidate' means the served
        # value is uncorrected and unbanded.
        'eligibility_gate': gate,
        'n_eligible': n_eligible,
        # The caller needs this to know how much to trust the pick. With zero,
        # every rolling-skill feature was NaN and the choice rests entirely on
        # conditions and inter-model spread.
        'n_with_skill_history': with_history,
        'fcst_sd': float(cand.fcst_sd.iloc[0]) if pd.notna(cand.fcst_sd.iloc[0]) else None,
        'ranking': [
            {'model': r.model_name,
             'forecast_value': float(r.forecast_value),
             'corrected_value': _f(r.corrected_value),
             'bias_applied': _f(r.bias_applied),
             'bias_scope': r.bias_scope,
             'band_low': _f(r.band_low),
             'band_high': _f(r.band_high),
             'marginal': bool(r.marginal) if pd.notna(r.marginal) else None,
             'eligible': bool(r.eligible),
             'predicted_abs_error': float(r.predicted_abs_error),
             'mae_7d': float(r.mae_7d) if pd.notna(r.mae_7d) else None,
             'lead_time_hours': int(r.lead_time_hours)}
            for r in cand.itertuples()
        ],
        'trained_on_cases': bundle['n_train_cases'],
        'training_holdout': str(bundle['holdout']),
    }


def main():
    import argparse
    import json

    p = argparse.ArgumentParser(
        description='Pick the model to trust for a station/variable/valid time.')
    p.add_argument('--variable', default='temperature_2m')
    p.add_argument('--station', default='KSEA')
    p.add_argument('--valid-time', default=None,
                   help='ISO UTC; default the next whole hour +6h')
    p.add_argument('--list', action='store_true',
                   help='list variables with a trained selector')
    p.add_argument('--survey', action='store_true',
                   help='try every variable at this station and report which '
                        'ones can actually be served right now')
    args = p.parse_args()

    if args.list:
        for v in available_variables():
            b = load_selector(v)
            print(f"  {v:22s} {len(b['features'])} features, "
                  f"{b['n_train_cases']:,} training cases")
        return

    if args.valid_time:
        vt = datetime.fromisoformat(args.valid_time)
        if vt.tzinfo is None:
            vt = vt.replace(tzinfo=timezone.utc)
    else:
        vt = (datetime.now(timezone.utc).replace(
            minute=0, second=0, microsecond=0) + timedelta(hours=6))

    if args.survey:
        for v in available_variables():
            r = select(v, args.station, vt)
            if r['status'] == 'ok':
                print(f"  {v:22s} OK   {r['recommended_model']:18s} "
                      f"{r['n_candidates']:2d} candidates, "
                      f"{r['n_with_skill_history']} with history")
            else:
                print(f"  {v:22s} {r['status']}")
        return

    print(json.dumps(select(args.variable, args.station, vt),
                     indent=2, default=str))


if __name__ == '__main__':
    main()
