#!/usr/bin/env python3
"""
N6-2 step 1 (eoir-tda Phase N6): arm B (selector) and arm C (blend) point forecasts at the littoral
site for the N-12 GFS runs, every 3 h from lead 24 to 120 h (the feature store has nothing under 24 h
at KSAN; eoir-tda uses GFS for hours 0-21 in every arm).

Only the case's 00 UTC decision (= the GFS init) is used: lead_time_hours == valid - init.
Writes, for each (init, lead, variable): arm B's value and chosen model, arm C's value, weights and
number of candidates used. The observed value is never written. Run only after eoir-tda
docs/PREREG_N6.md is committed.

Usage: python scripts/n6/n6_arm_inputs.py --inits 2026-10-01,... --out-dir ~/projects/eoir-tda/output/n6
"""
import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import VARIABLES, blend, load_cases, pick, score, selector  # noqa: E402

STATION = 'KSAN'
LEADS = list(range(24, 121, 3))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--inits', required=True)
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--arms', default='B,C', help='B, C or B,C (pre-registration: C on 2026-12-14, B after 12-18)')
    ap.add_argument('--model-dir', default=None, help='selector directory (default: the main checkout models/)')
    a = ap.parse_args()
    arms = set(a.arms.split(','))
    assert arms <= {'B', 'C'} and arms, arms
    inits = [pd.Timestamp(s, tz='UTC') for s in a.inits.split(',')]
    out = Path(a.out_dir).expanduser()
    B, C, shares, snap, sha = [], [], {}, [], {}
    for v in VARIABLES:
        df = load_cases(v, [STATION], min(inits), max(inits) + pd.Timedelta(hours=121))
        df['init'] = df.valid_time - pd.to_timedelta(df.lead_time_hours, unit='h')
        df = df[df.init.isin(inits) & df.lead_time_hours.isin(LEADS) & (df.decision_time == df.init)]
        # Candidate forecasts as read today, observed value excluded, so arm B can later be checked
        # against the same store snapshot.
        snap.append(df[['case_id', 'init', 'lead_time_hours', 'canonical_model', 'forecast_value', 'mae_7d']]
                    .assign(variable=v))
        if 'B' in arms:
            sel = selector(v, a.model_dir)
            sha[v] = sel['sha256']
            df = score(df, sel)
            b = pick(df)
        else:
            b = df.iloc[:0].assign(p_best=[])
        c = blend(df)
        c = c.merge(df.groupby('case_id').init.first().reset_index(), on='case_id')
        for x in (b, c):
            x['variable'] = v
        B.append(b[['init', 'lead_time_hours', 'variable', 'forecast_value', 'canonical_model']]
                 .rename(columns={'forecast_value': 'value', 'canonical_model': 'model'}))
        C.append(c[['init', 'lead_time_hours', 'variable', 'forecast_value', 'n_used', 'weights']]
                 .rename(columns={'forecast_value': 'value'}))
        shares[v] = b.canonical_model.value_counts(normalize=True).round(4).to_dict()
        print(v, 'cases', df.case_id.nunique(), 'B', len(b), 'C', len(c), 'picks', shares[v], flush=True)
    B = pd.concat(B).rename(columns={'lead_time_hours': 'lead_h'})
    C = pd.concat(C).rename(columns={'lead_time_hours': 'lead_h'})
    S = pd.concat(snap).rename(columns={'lead_time_hours': 'lead_h'})
    C['weights'] = C.weights.map(json.dumps)
    for x in (B, C, S):
        x['init'] = pd.to_datetime(x.init).dt.strftime('%Y-%m-%d')
    S = S.sort_values(['init', 'lead_h', 'variable', 'canonical_model'])
    if 'C' in arms:
        C.sort_values(['init', 'lead_h', 'variable']).to_parquet(out / 'inputs_C.parquet', index=False)
        S.to_parquet(out / 'candidates_snapshot.parquet', index=False)
    if 'B' in arms:
        old = out / 'candidates_snapshot.parquet'
        if old.exists():
            k = ['init', 'lead_h', 'variable', 'canonical_model']
            m = pd.read_parquet(old).merge(S, on=k, how='outer', suffixes=('_snap', '_now'), indicator=True)
            diff = int((m._merge != 'both').sum() + (m.forecast_value_snap - m.forecast_value_now).abs().gt(1e-9).sum())
            print('candidate rows differing from the 2026-12-14 snapshot:', diff, flush=True)
            shares['_snapshot_rows_differing'] = diff
        B.sort_values(['init', 'lead_h', 'variable']).to_parquet(out / 'inputs_B.parquet', index=False)
        (out / 'n6_pick_shares.json').write_text(json.dumps(
            {'station': STATION, 'note': 'share of arm-B cases (every 3 h, leads 24-120) won by each model',
             'selector_sha256': sha, 'shares': shares}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
