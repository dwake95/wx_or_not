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
SELECT DISTINCT ON (COALESCE(mi.canonical_model, f.model_name))
       COALESCE(mi.canonical_model, f.model_name) AS model_name,
       f.value        AS forecast_value,
       f.init_time,
       f.lead_time_hours,
       f.distance_km
FROM forecast_station_points_canon f
LEFT JOIN model_identity mi ON mi.model_name = f.model_name
WHERE f.point_id = %(station)s
  AND f.variable = %(variable)s
  AND f.valid_time = %(valid_time)s
  AND NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = COALESCE(mi.canonical_model, f.model_name)
          AND (x.canon_variable IS NULL OR x.canon_variable = %(variable)s))
ORDER BY COALESCE(mi.canonical_model, f.model_name), f.init_time DESC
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


def _fetch(cur, sql, params):
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


def build_features(variable: str, station_id: str, valid_time: datetime,
                   cur) -> Optional[pd.DataFrame]:
    """
    Assemble the candidate table with all 19 features, or None if the case
    cannot be formed.

    Returns a frame with one row per candidate model.
    """
    valid_time = valid_time.astimezone(timezone.utc)

    cand = _fetch(cur, CANDIDATES_SQL,
                  {'station': station_id, 'variable': variable,
                   'valid_time': valid_time})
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


def select(variable: str, station_id: str, valid_time: datetime) -> Dict[str, Any]:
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
            cand = build_features(variable, station_id, valid_time, cur)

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

    best = cand.iloc[0]
    with_history = int(cand.mae_7d.notna().sum())

    return {
        'status': 'ok',
        'variable': variable,
        'station_id': station_id,
        'valid_time': valid_time.astimezone(timezone.utc).isoformat(),
        'recommended_model': best.model_name,
        'forecast_value': float(best.forecast_value),
        'predicted_abs_error': float(best.predicted_abs_error),
        # Normalised to UTC. Postgres hands back the session timezone, and an
        # init_time rendered with a local offset in a forecast payload invites
        # exactly the off-by-hours mistakes this project already fought once.
        'init_time': best.init_time.astimezone(timezone.utc).isoformat(),
        'lead_time_hours': int(best.lead_time_hours),
        'n_candidates': len(cand),
        # The caller needs this to know how much to trust the pick. With zero,
        # every rolling-skill feature was NaN and the choice rests entirely on
        # conditions and inter-model spread.
        'n_with_skill_history': with_history,
        'fcst_sd': float(cand.fcst_sd.iloc[0]) if pd.notna(cand.fcst_sd.iloc[0]) else None,
        'ranking': [
            {'model': r.model_name,
             'forecast_value': float(r.forecast_value),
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
