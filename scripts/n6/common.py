"""Shared pieces for the eoir-tda N6 exports: load feature-store cases for a set of stations and a
time window (the same columns and exclusions as train_selector.load), and score them with the
committed selectors exactly as train_selector.population_report does."""
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

from src.utils.database import get_db_connection  # noqa: E402
from train_selector import featurise  # noqa: E402

VARIABLES = ['temperature_2m', 'dewpoint_2m', 'wind_speed_10m', 'cloud_cover']
# The committed selectors (holdout 2026-09-01, objective error, train_on resolved). Read from the
# main checkout, where they were trained; never rewritten here.
MODEL_DIR = Path.home() / 'projects/weather-model-selector/models'

SQL = """
    SELECT c.case_id, c.station_id, c.source, c.valid_time, c.lead_time_hours, c.lead_bucket,
           c.decision_time, c.month, c.doy, c.hour_utc, c.lat, c.lon, c.n_models,
           c.fcst_sd, c.fcst_range, c.observed_value,
           d.canonical_model, d.forecast_value, d.dev_from_mean, d.z_in_case,
           d.mae_7d, d.mae_30d, d.bias_7d, d.n_7d, d.is_best, c.label_resolved,
           rank() OVER (PARTITION BY c.case_id ORDER BY d.mae_7d NULLS LAST) AS rank_7d
    FROM training_cases c
    JOIN training_candidates d USING (case_id)
    WHERE c.canon_variable = %s
      AND c.station_id = ANY(%s)
      AND c.valid_time >= %s AND c.valid_time < %s
      AND NOT EXISTS (
            SELECT 1 FROM lattice_exclusions x
            WHERE x.model_name = d.canonical_model
              AND (x.canon_variable IS NULL OR x.canon_variable = c.canon_variable))
"""


def load_cases(variable, stations, t0, t1) -> pd.DataFrame:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET statement_timeout = '45min'")
            cur.execute("SET TIME ZONE 'UTC'")
        df = pd.read_sql(SQL, conn, params=(variable, list(stations), t0, t1))
    for c in ('valid_time', 'decision_time'):
        df[c] = pd.to_datetime(df[c], utc=True)
    return featurise(df)


def selector(variable, model_dir=None):
    """Load a selector and check the pre-registered conditions: objective error, trained on resolved
    labels, holdout no later than the test window start (2026-09-01). Prints the file's sha256."""
    import hashlib
    f = Path(model_dir or MODEL_DIR).expanduser() / f'selector_{variable}_error.pkl'
    b = f.read_bytes()
    d = pickle.loads(b)
    assert d['objective'] == 'error' and d['train_on'] == 'resolved', d
    assert str(d['holdout']) <= '2026-09-01', ('holdout after the test window start', d['holdout'])
    d['sha256'] = hashlib.sha256(b).hexdigest()
    print(f'selector {variable}: {f} sha256 {d["sha256"]} holdout {d["holdout"]}', flush=True)
    return d


def score(df: pd.DataFrame, sel: dict) -> pd.DataFrame:
    """Add p_best (higher = better), as population_report does."""
    df = df.copy()
    df['model_id'] = df.canonical_model.map(sel['model_ids']).fillna(-1).astype(int)
    pred = sel['model'].predict(df[sel['features']])
    df['p_best'] = -pred
    return df


def pick(df: pd.DataFrame) -> pd.DataFrame:
    """Arm B: per case, the candidate with the highest p_best (ties: first after a stable sort by
    model name, so the choice is reproducible)."""
    t = df.sort_values(['case_id', 'p_best', 'canonical_model'], ascending=[True, False, True], kind='mergesort')
    return t.groupby('case_id', sort=False).first().reset_index()


def blend(df: pd.DataFrame) -> pd.DataFrame:
    """Arm C: per case, the mean of candidates weighted by 1/mae_7d; candidates without mae_7d (or
    mae_7d <= 0) are left out. Cases with no weighted candidate are dropped."""
    d = df[df.mae_7d.notna() & (df.mae_7d > 0)].copy()
    d['w'] = 1.0 / d.mae_7d
    d['wf'] = d.w * d.forecast_value
    g = d.groupby('case_id')
    out = g.agg(w_sum=('w', 'sum'), wf_sum=('wf', 'sum'), n_used=('w', 'size'))
    out['forecast_value'] = out.wf_sum / out.w_sum
    keep = ['station_id', 'source', 'valid_time', 'lead_time_hours', 'decision_time', 'observed_value']
    out = out.join(g[keep].first())
    # Built per group, not with groupby.apply: pandas 3 expands a returned dict into columns, and
    # an empty frame makes apply return a frame (N6 bug, 2026-12-14).
    out['weights'] = pd.Series({k: dict(zip(x.canonical_model, np.round(x.w / x.w.sum(), 4))) for k, x in g},
                               dtype=object)
    if out.empty:
        out['weights'] = pd.Series(dtype=object)
    return out.reset_index()
