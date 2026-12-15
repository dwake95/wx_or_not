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
    a = ap.parse_args()
    inits = [pd.Timestamp(s, tz='UTC') for s in a.inits.split(',')]
    out = Path(a.out_dir).expanduser()
    B, C, shares = [], [], {}
    for v in VARIABLES:
        sel = selector(v)
        df = load_cases(v, [STATION], min(inits), max(inits) + pd.Timedelta(hours=121))
        df['init'] = df.valid_time - pd.to_timedelta(df.lead_time_hours, unit='h')
        df = df[df.init.isin(inits) & df.lead_time_hours.isin(LEADS) & (df.decision_time == df.init)]
        df = score(df, sel)
        b = pick(df)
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
    C['weights'] = C.weights.map(json.dumps)
    for x in (B, C):
        x['init'] = x.init.dt.strftime('%Y-%m-%d')
    B.sort_values(['init', 'lead_h', 'variable']).to_parquet(out / 'inputs_B.parquet', index=False)
    C.sort_values(['init', 'lead_h', 'variable']).to_parquet(out / 'inputs_C.parquet', index=False)
    (out / 'n6_pick_shares.json').write_text(json.dumps(
        {'station': STATION, 'note': 'share of arm-B cases (every 3 h, leads 24-120) won by each model',
         'shares': shares}, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
