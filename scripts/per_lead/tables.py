#!/usr/bin/env python3
"""Markdown tables for docs/per_lead/RESULTS.md, from the CSVs score.py wrote."""
import sys
from pathlib import Path

import pandas as pd

R = Path(sys.argv[1])
UNIT = {'temperature_2m': 'Temperature, deg C', 'wind_speed_10m': 'Wind speed, m/s'}
COLS = [('pick_run', 'one pick per run'), ('pick_tau', 'pick per lead'),
        ('blend_tau', '**our blend**'), ('blend_tau_plus', 'our blend + ensembles'),
        ('ens:NBM', 'NBM'), ('ens:ECMWF_ENS_MEAN', 'ECMWF ENS'),
        ('ens:AIFS_ENS_MEAN', 'AIFS ENS'), ('ens:GEFS_MEAN', 'GEFS')]


def scorecard(test):
    mae = pd.read_csv(R / f'{test}_mae.csv').query("season == 'all'")
    pairs = pd.read_csv(R / f'{test}_pairs.csv', dtype={'scope': str})
    pairs = pairs[(pairs.season == 'all') & (pairs.ours == 'blend_tau')]
    mark = {'win': '', 'tie': ' =', 'loss': ' *'}
    for var, unit in UNIT.items():
        m = mae[mae.variable == var]
        w = m.pivot(index='tau', columns='arm', values='mae')
        singles = [c for c in w if c.startswith('single:')]
        v = pairs[pairs.variable == var].set_index(['scope', 'opponent']).verdict
        print(f'\n**{unit}** (mean absolute error)\n')
        print('| lead, h | best single | ' + ' | '.join(n for _, n in COLS) + ' |')
        print('|---:' * (len(COLS) + 2) + '|')
        for tau, r in w.iterrows():
            best = r[singles].idxmin()
            cells = [f'{r[k]:.2f}' + (mark[v[str(tau), k]] if (str(tau), k) in v.index else '')
                     for k, _ in COLS]
            print(f'| {tau} | {best[7:]} {r[best]:.2f} | ' + ' | '.join(cells) + ' |')


def verdicts(test):
    p = pd.read_csv(R / f'{test}_pairs.csv', dtype={'scope': str}).query("season == 'all'")
    tau = p[p.scope.str.isdigit()]
    n = tau.groupby(['variable', 'ours', 'opponent']).verdict.value_counts().unstack(fill_value=0)
    n = n.reindex(columns=['win', 'tie', 'loss'], fill_value=0)
    pooled = p[p.scope == 'all'].set_index(['variable', 'ours', 'opponent'])
    print('\n| variable | arm | against | all leads, % | leads won / tied / lost | meets the rule |')
    print('|---|---|---|---:|---:|---|')
    for k, r in n.iterrows():
        q = pooled.loc[k]
        ok = 'yes' if r.win > r.sum() / 2 and r.loss == 0 else 'no'
        print(f'| {k[0]} | {k[1]} | {k[2]} | {q.gain_pct:+.1f} [{q.lo:+.1f}, {q.hi:+.1f}] | '
              f'{r.win} / {r.tie} / {r.loss} | {ok} |')


for name in sys.argv[2:]:
    print(f'\n### {name}: scorecard')
    scorecard(name)
    print(f'\n### {name}: every comparison')
    verdicts(name)
