#!/usr/bin/env python3
"""
EXPLORATORY (eoir-tda docs/LOG.md, 2026-12-16): inputs for a bias-corrected GFS arm.

  <out-dir>/ksan_obs_<release>.parquet   hourly KSAN T, Td (deg C) and wind, true UTC
  <out-dir>/export_stats_gfs_bc.json     error statistics of GFS after a trailing 30-day bias is
                                         removed at each station, same schema as n6_error_stats.py
  <out-dir>/exploratory_tz_check.json    arm A statistics with the window in stored and in true UTC

Hindcast rows in the feature store carry valid/decision times 7-8 h late (naive UTC read as Pacific
time on ingest). true_utc() undoes that here; the store itself is not touched.

Usage: python scripts/n6/n6_exploratory_bias.py --out-dir ~/projects/eoir-tda/output/n6 --release S-2026-12-16
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import VARIABLES, Release, get_db_connection  # noqa: E402
from n6_error_stats import EXCLUDE_KM, LEAD_BINS, MIN_N, TEST_SITES, UNITS, check_stations, lead_bin, summarise  # noqa: E402

KEY = 'N6_GFS_BC'
STATIONS = ['BFI', 'PQL', 'SMO']
T0, T1 = pd.Timestamp('2026-09-01', tz='UTC'), pd.Timestamp('2026-12-01', tz='UTC')
DAYS, MIN_BIAS_N = 30, 10
CORRECTED = ['temperature_2m', 'dewpoint_2m', 'wind_speed_10m']


def true_utc(t):
    """Undo the ingest shift: the stored instant's Pacific wall clock is the real UTC time."""
    return pd.to_datetime(t, utc=True).dt.tz_convert('America/Los_Angeles').dt.tz_localize(None).dt.tz_localize('UTC')


def trailing_bias(d):
    """Per row, the mean error of the same station, variable, decision cycle, valid hour and lead block
    over valid times in [decision - 30 d, decision). Returns (bias, n). Point-in-time by construction."""
    bias, cnt = np.full(len(d), np.nan), np.zeros(len(d), int)
    d = d.reset_index(drop=True)
    for _, g in d.groupby(['station_id', 'variable', 'cycle', 'hour', 'block']):
        g = g.sort_values('valid')
        v, e = g.valid.to_numpy('datetime64[ns]'), np.r_[0.0, np.cumsum(g.err.to_numpy())]
        q = g.decision.to_numpy('datetime64[ns]')
        lo = np.searchsorted(v, q - np.timedelta64(DAYS, 'D'), 'left')
        hi = np.searchsorted(v, q, 'left')
        n = hi - lo
        bias[g.index] = np.where(n > 0, (e[hi] - e[lo]) / np.maximum(n, 1), np.nan)
        cnt[g.index] = n
    return bias, cnt


def load(conn, rel, stations):
    q = f"""SELECT c.station_id, c.canon_variable AS variable, c.valid_time, c.lead_time_hours AS lead_h,
                   c.observed_value, d.forecast_value
            FROM {rel.table('training_cases')} c JOIN {rel.table('training_candidates')} d USING (case_id)
            WHERE c.station_id = ANY(%s) AND c.canon_variable = ANY(%s) AND c.source = 'hindcast'
              AND d.canonical_model = 'GFS' AND c.valid_time >= '2026-07-20' AND c.valid_time < '2026-12-03'"""
    d = pd.read_sql(q, conn, params=(stations, VARIABLES))
    d['stored'] = pd.to_datetime(d.valid_time, utc=True)
    d['valid'] = true_utc(d.valid_time)
    d['decision'] = d.valid - pd.to_timedelta(d.lead_h, unit='h')
    d['cycle'] = d.decision.dt.hour
    assert set(d.cycle) <= {0, 12}, sorted(set(d.cycle))
    d['err'] = d.forecast_value - d.observed_value
    return d


def stat_rows(E, key):
    return [dict(variable=v, unit=UNITS[v], source='n6', model=key, lead_bin=b, site_type='coastal_land',
                 **summarise(E.loc[(E.variable == v) & (E.lead_bin == b), 'err'].to_numpy()))
            for v in VARIABLES for b in LEAD_BINS]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--release', required=True)
    a = ap.parse_args()
    rel, out = Release(a.release), Path(a.out_dir).expanduser()
    dist = check_stations(STATIONS, rel)
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET statement_timeout = '15min'")
            cur.execute("SET TIME ZONE 'UTC'")
        s, o = load(conn, rel, STATIONS), load(conn, rel, ['SAN'])

    o = o[o.variable.isin(CORRECTED)].drop_duplicates(['variable', 'valid'])[['variable', 'valid', 'observed_value']]
    o['value'] = np.where(o.variable == 'wind_speed_10m', o.observed_value, o.observed_value - 273.15)
    o.assign(snapshot_id=rel.id)[['variable', 'valid', 'value', 'snapshot_id']].sort_values(['variable', 'valid']).to_parquet(
        out / f'ksan_obs_{rel.id}.parquet', index=False)
    print('KSAN obs', o.groupby('variable').valid.agg(['size', 'min', 'max']).to_string(), flush=True)

    s['lead_bin'] = s.lead_h.map(lead_bin)
    s = s.dropna(subset=['err', 'lead_bin'])
    W = {'stored': s[(s.stored >= T0) & (s.stored < T1)], 'true_utc': s[(s.valid >= T0) & (s.valid < T1)]}
    (out / 'exploratory_tz_check.json').write_text(json.dumps(
        dict(snapshot_id=rel.id, note='arm A (N6_GFS) statistics with the window in stored and in true UTC',
             **{k: stat_rows(x, 'N6_GFS') for k, x in W.items()}), indent=1))

    d = s[s.lead_h.between(24, 120) & (s.lead_h % 3 == 0)].reset_index(drop=True)
    d['hour'], d['block'] = d.valid.dt.hour, np.minimum(d.lead_h // 24, 4)
    d['bias'], d['n_bias'] = trailing_bias(d)
    fix = d.variable.isin(CORRECTED) & (d.n_bias >= MIN_BIAS_N)
    d['corrected'] = fix
    # wind floored at 0, as in the arm itself
    f = d.forecast_value - np.where(fix, d.bias, 0.0)
    f = np.where(d.variable == 'wind_speed_10m', np.maximum(f, 0.0), f)
    d['err'] = f - d.observed_value
    d = d[(d.valid >= T0) & (d.valid < T1)]
    stats, corrs = stat_rows(d, KEY), []
    w = d.pivot_table(index=['station_id', 'valid', 'lead_h', 'lead_bin'], columns='variable', values='err')[VARIABLES].dropna()
    for b in LEAD_BINS:
        x = w[w.index.get_level_values('lead_bin') == b]
        if len(x) >= MIN_N:
            corrs.append(dict(model=KEY, lead_bin=b, site_type='coastal_land', n=int(len(x)), variables=VARIABLES,
                              matrix=np.round(np.corrcoef(x.to_numpy().T), 4).tolist()))
    unc = {v: int((~g.corrected).sum()) for v, g in d[d.variable.isin(CORRECTED)].groupby('variable')}
    meta = dict(version='n6-exploratory', label='EXPLORATORY, not pre-registered', arm='gfs_bc', model_key=KEY,
                created_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                script='scripts/n6/n6_exploratory_bias.py (wx_or_not, branch feature/n6-arms)', snapshot_id=rel.id,
                method='GFS minus trailing 30-day mean error (station, cycle, valid hour, lead block); cloud uncorrected',
                window=[str(T0.date()), str(T1.date())], window_clock='true UTC', stations=STATIONS,
                km_to_nearest_test_site=dist, test_sites=TEST_SITES, exclude_km=EXCLUDE_KM, lead_bins=LEAD_BINS,
                min_n=MIN_N, site_type='coastal_land', uncorrected_rows=unc)
    (out / 'export_stats_gfs_bc.json').write_text(json.dumps(dict(meta=meta, stats=stats, correlations=corrs), indent=1))
    for r in stats:
        if 'std' in r:
            print(r['variable'], r['lead_bin'], r['n'], round(r['bias'], 2), round(r['std'], 2))
    print('uncorrected', unc, 'correlations', len(corrs))
    return 0


if __name__ == '__main__':
    sys.exit(main())
