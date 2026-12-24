#!/usr/bin/env python3
"""Truth from GHCN-Hourly: the routine report nearest each valid hour."""
import argparse
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from common import GHCNH, OUT, sites

BOUNDS = {'temperature': (-60, 60), 'wind_speed': (0, 40)}
FAILED_QC = {'2', '3', '4', '6', '7'}          # suspect or erroneous, ISD codes
# A report this far from BOTH the hours either side is a bad report. GHCN-Hourly
# carries unflagged wind speeds above 30 m/s between two ordinary hours.
SPIKE = {'temperature': 12.0, 'wind_speed': 12.0}


def one(site, ghcn_id, years):
    keep = []
    for y in years:
        d = pd.read_parquet(
            f'{GHCNH}/access/by-year/{y}/parquet/GHCNh_{ghcn_id}_{y}.parquet',
            columns=['DATE'] + [f'{v}{s}' for v in BOUNDS for s in
                                ('', '_Quality_Code', '_Report_Type')])
        keep.append(d)
    d = pd.concat(keep, ignore_index=True)
    d['t'] = pd.to_datetime(d.DATE)
    # valid hour H takes reports from H-20 min to H+10 min
    d['valid'] = (d.t + pd.Timedelta(minutes=20)).dt.floor('h')
    d['off'] = (d.t - d.valid).dt.total_seconds() / 60
    d = d[d.off <= 10]
    out = []
    for v, name in (('temperature', 'temperature_2m'), ('wind_speed', 'wind_speed_10m')):
        x = d[['valid', 'off', v, f'{v}_Quality_Code', f'{v}_Report_Type']].copy()
        x.columns = ['valid', 'off', 'obs', 'qc', 'kind']
        x['obs'] = pd.to_numeric(x.obs, errors='coerce')
        lo, hi = BOUNDS[v]
        x = x[x.obs.between(lo, hi) & ~x.qc.astype(str).isin(FAILED_QC)]
        x = x.assign(special=(x.kind.astype(str).str.startswith('FM16')).astype(int),
                     dist=x.off.abs())
        x = x.sort_values(['valid', 'special', 'dist']).drop_duplicates('valid')
        h = x.set_index('valid').obs
        jump = [(h - h.reindex(h.index + pd.Timedelta(hours=k)).to_numpy()).abs()
                for k in (-1, 1)]
        spike = (jump[0] > SPIKE[v]) & (jump[1] > SPIKE[v])
        x = x[~spike.to_numpy()]
        out.append(x.assign(site=site, variable=name)[
            ['site', 'variable', 'valid', 'obs', 'qc', 'off']])
    return pd.concat(out, ignore_index=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--years', default='2025,2026')
    a = ap.parse_args()
    st, years = sites(), a.years.split(',')
    with ThreadPoolExecutor(6) as ex:
        parts = list(ex.map(lambda r: one(r.site, r.ghcn_id, years), st.itertuples()))
    o = pd.concat(parts, ignore_index=True)
    print('quality codes seen:', o.qc.astype(str).value_counts().to_dict())
    print(o.groupby('variable').obs.describe().round(2).to_string())
    n = o[o.valid >= '2025-08-01'].groupby(['variable', 'site']).size().unstack(0)
    print('hours per site, lowest:\n', n.sort_values('wind_speed_10m').head(8))
    print('last valid hour per site, earliest:', o.groupby('site').valid.max().min())
    o['qc'] = o.qc.astype(str)
    o.to_parquet(OUT / 'obs.parquet', index=False)


if __name__ == '__main__':
    main()
