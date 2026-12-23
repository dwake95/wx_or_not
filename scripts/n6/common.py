"""Shared pieces for the eoir-tda N6 exports: load feature-store cases for a set of stations and a
time window (the same columns and exclusions as train_selector.load), and score them with the
committed selectors exactly as train_selector.population_report does."""
import hashlib
import json
import pickle
import re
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
# Snapshots are released by the main checkout (releases/<id>.json); only read from here.
MAIN = Path.home() / 'projects/weather-model-selector'

# lattice_exclusions is not part of the snapshot, so its two rows (as read on 2026-12-14) are fixed here.
EXCLUSIONS = [('GEFS_SPREAD', None), ('HRRR', 'dewpoint_2m')]

# The selector files named in eoir-tda docs/PREREG_N6.md (committed 2026-12-14, af4444d).
PREREG_SHA256 = {
    'temperature_2m': '61546924bf9d07049942eefc3a38749e84d53442e4350ae3df4b88ed37b40674',
    'dewpoint_2m': '6b6ef11c3d3bfb60f2beb11265c23acdc3a8efe9053836c947a5e27d15e30746',
    'wind_speed_10m': '620b342243b165856745e0d72342532ce91b5a71432c4619d7d3faef6715a1e4',
    'cloud_cover': 'ecbfea7de3b3693a3d974bf34307ce9e64af45bbddbdd5aa26942c8964ea5282',
}


class Release:
    """One released snapshot. Tables and models resolve through its manifest or not at all."""

    def __init__(self, snapshot_id, root=MAIN):
        self.root = Path(root)
        self.manifest = json.loads((self.root / 'releases' / f'{snapshot_id}.json').read_text())
        if self.manifest['snapshot_id'] != snapshot_id or self.manifest['layout'] != 'public_prefix':
            raise ValueError(f'unexpected manifest for {snapshot_id}')
        self.id = snapshot_id
        self._tables = {t.split('.')[-1].removeprefix(self.manifest['table_prefix']): t
                        for t in self.manifest['read_from']}

    def table(self, name):
        return self._tables[name]

    def model(self, filename):
        sha = {m['file']: m['sha256'] for m in self.manifest['models']}[filename]
        return self.root / self.manifest['model_dir'] / filename, sha


def exclusion_clause(model='d.canonical_model', variable='c.canon_variable'):
    return ' AND '.join(f"NOT ({model} = '{m}'" + (f" AND {variable} = '{v}')" if v else ')')
                        for m, v in EXCLUSIONS)


def cases_sql(rel):
    return f"""
    SELECT c.case_id, c.station_id, c.source, c.valid_time, c.lead_time_hours, c.lead_bucket,
           c.decision_time, c.month, c.doy, c.hour_utc, c.lat, c.lon, c.n_models,
           c.fcst_sd, c.fcst_range, c.observed_value,
           d.canonical_model, d.forecast_value, d.dev_from_mean, d.z_in_case,
           d.mae_7d, d.mae_30d, d.bias_7d, d.n_7d, d.is_best, c.label_resolved,
           rank() OVER (PARTITION BY c.case_id ORDER BY d.mae_7d NULLS LAST) AS rank_7d
    FROM {rel.table('training_cases')} c
    JOIN {rel.table('training_candidates')} d USING (case_id)
    WHERE c.canon_variable = %s
      AND c.station_id = ANY(%s)
      AND c.valid_time >= %s AND c.valid_time < %s
      AND {exclusion_clause()}
    """


def load_cases(variable, stations, t0, t1, rel) -> pd.DataFrame:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET statement_timeout = '45min'")
            cur.execute("SET TIME ZONE 'UTC'")
        df = pd.read_sql(cases_sql(rel), conn, params=(variable, list(stations), t0, t1))
    for c in ('valid_time', 'decision_time'):
        df[c] = pd.to_datetime(df[c], utc=True)
    return featurise(df)


def parse_overrides(items):
    """EXPLORATORY: ['<variable>=<path>@<sha256>', ...] -> {variable: (Path, sha256)}."""
    out = {}
    for s in items or []:
        v, _, rest = s.partition('=')
        path, at, sha = rest.rpartition('@')
        if v not in VARIABLES or not at or not path or not re.fullmatch(r'[0-9a-f]{64}', sha):
            raise ValueError(f'override must be <variable>=<path>@<sha256>, got {s!r}')
        out[v] = (Path(path), sha)
    return out


def selector(variable, rel, override=None):
    """Load a selector from the snapshot. Its sha256 must match both the release manifest and the
    pre-registration; objective, labels and holdout are checked as pre-registered.

    override=(path, sha256) is EXPLORATORY only: it reads that one file instead (the release's file
    is not read), requires the stated sha256, and keeps the objective, label and holdout checks."""
    if override is not None:
        f, sha = override
        b = Path(f).read_bytes()
        got = hashlib.sha256(b).hexdigest()
        if got != sha:
            raise ValueError(f'{f}: sha256 {got}, override names {sha}')
        source = f'EXPLORATORY override {f}'
    else:
        f, sha = rel.model(f'selector_{variable}_error.pkl')
        b = f.read_bytes()
        got = hashlib.sha256(b).hexdigest()
        if got != sha or got != PREREG_SHA256[variable]:
            raise ValueError(f'{f}: sha256 {got}, manifest {sha}, pre-registration {PREREG_SHA256[variable]}')
        source = f'release {rel.id}'
    d = pickle.loads(b)
    assert d['objective'] == 'error' and d['train_on'] == 'resolved', d
    assert str(d['holdout']) <= '2026-09-01', ('holdout after the test window start', d['holdout'])
    d['sha256'] = got
    d['source'] = source
    print(f'selector {variable}: {f} sha256 {got} holdout {d["holdout"]} ({source})', flush=True)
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
