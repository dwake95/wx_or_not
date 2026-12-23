#!/usr/bin/env python3
"""
N6-2 step 2 (eoir-tda Phase N6): input-error statistics for one N6 arm, in the schema of
input_error_stats_v1 (bias, std, p05, p50, p95, skew, n per variable x model x lead bin x site type,
and T/Td/wind/cloud error correlation matrices per model x lead bin x site type), so eoir-tda's
InputErrorModel reads them unchanged.

  --arm gfs       the GFS candidate's error
  --arm selector  the error of the candidate the committed selector ranks first
  --arm blend     the error of the 1/mae_7d-weighted mean of the candidates

Error = forecast - observed. Window [--t0, --t1). Site type coastal_land. Stations within 50 km of
the N6 test sites (KSAN, BUOY_46086, BUOY_46254) are refused. Groups with n < 200 carry n only.
Run only after eoir-tda docs/PREREG_N6.md is committed.

Usage: python scripts/n6/n6_error_stats.py --arm selector --stations KLAX,KSBA,... --out <json>
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import VARIABLES, Release, blend, get_db_connection, load_cases, parse_overrides, pick, score, selector  # noqa: E402

LEAD_BINS = ['0-6h', '7-24h', '25-48h', '49-72h', '73-120h', '121-168h', '169-240h', '241-360h']
UNITS = {'temperature_2m': 'K', 'dewpoint_2m': 'K', 'wind_speed_10m': 'm s-1', 'cloud_cover': 'fraction'}
TEST_SITES = ['KSAN', 'BUOY_46086', 'BUOY_46254']
# Positions as in eoir-tda scripts/run_demo.py (the snapshot has few or no cases at these buoys).
TEST_BUOYS = {'BUOY_46086': (32.50, -118.03), 'BUOY_46254': (32.87, -117.27)}
EXCLUDE_KM = 50.0
MIN_N = 200
MODEL_KEY = {'gfs': 'N6_GFS', 'selector': 'N6_SELECTOR', 'blend': 'N6_BLEND'}


def lead_bin(h):
    for b in LEAD_BINS:
        lo, hi = (int(x) for x in b.rstrip('h').split('-'))
        if lo <= h <= hi:
            return b
    return None


def km(a, b):
    la1, lo1, la2, lo2 = map(np.radians, (a['lat'], a['lon'], b['lat'], b['lon']))  # by label (pandas 3)
    h = np.sin((la2 - la1) / 2) ** 2 + np.cos(la1) * np.cos(la2) * np.sin((lo2 - lo1) / 2) ** 2
    return 6371.0 * 2 * np.arcsin(np.sqrt(h))


def check_stations(stations, rel):
    with get_db_connection() as conn:
        st = pd.read_sql(f"SELECT DISTINCT station_id, lat, lon FROM {rel.table('training_cases')} "
                         "WHERE station_id = ANY(%s) AND canon_variable = 'temperature_2m'", conn,
                         params=(stations + ['KSAN'],)).groupby('station_id')[['lat', 'lon']].mean()
    for s, c in TEST_BUOYS.items():
        st.loc[s] = c
    dist = {}
    for s in stations:
        d = min(km(st.loc[s, ['lat', 'lon']], st.loc[t, ['lat', 'lon']]) for t in TEST_SITES)
        if d < EXCLUDE_KM:
            raise SystemExit(f'{s} is {d:.1f} km from a test site (< {EXCLUDE_KM} km)')
        dist[s] = round(float(d), 1)
    return dist


def arm_errors(arm, v, stations, t0, t1, rel, overrides=None):
    df = load_cases(v, stations, t0, t1, rel)
    if arm == 'gfs':
        x = df[df.canonical_model == 'GFS']
    elif arm == 'selector':
        x = pick(score(df, selector(v, rel, (overrides or {}).get(v))))
    else:
        x = blend(df)
    x = x[['station_id', 'valid_time', 'lead_time_hours', 'forecast_value', 'observed_value']].copy()
    x['err'] = x.forecast_value - x.observed_value
    x['lead_bin'] = x.lead_time_hours.map(lead_bin)
    return x.dropna(subset=['err', 'lead_bin'])


def summarise(e):
    n = int(e.size)
    if n < MIN_N:
        return {'n': n}
    m, s = float(e.mean()), float(e.std(ddof=1))
    p05, p50, p95 = (float(q) for q in np.percentile(e, [5, 50, 95]))
    sp = float(e.std(ddof=0))
    skew = float(((e - m) ** 3).mean() / sp ** 3) if sp > 0 else 0.0
    return dict(n=n, bias=m, std=s, p05=p05, p50=p50, p95=p95, skew=skew)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--arm', choices=list(MODEL_KEY), required=True)
    ap.add_argument('--stations', required=True)
    ap.add_argument('--t0', default='2026-09-01')
    ap.add_argument('--t1', default='2026-12-01')
    ap.add_argument('--out', required=True)
    ap.add_argument('--release', required=True, help='snapshot id, e.g. S-2026-12-16')
    ap.add_argument('--selector-override', action='append', default=[],
                    help='EXPLORATORY only: <variable>=<path>@<sha256>, a selector file outside the release')
    a = ap.parse_args()
    ov = parse_overrides(a.selector_override)
    if ov and a.arm != 'selector':
        raise SystemExit('--selector-override applies to --arm selector only')
    stations = a.stations.split(',')
    rel = Release(a.release)
    dist = check_stations(stations, rel)
    key = MODEL_KEY[a.arm]
    E = {v: arm_errors(a.arm, v, stations, a.t0, a.t1, rel, ov) for v in VARIABLES}
    stats, corrs = [], []
    for v, x in E.items():
        for b in LEAD_BINS:
            r = summarise(x.loc[x.lead_bin == b, 'err'].to_numpy())
            stats.append(dict(variable=v, unit=UNITS[v], source='n6', model=key, lead_bin=b,
                              site_type='coastal_land', **r))
            print(v, b, r.get('n'), {k: round(r[k], 3) for k in ('bias', 'std') if k in r}, flush=True)
    W = None
    for v, x in E.items():
        y = x.set_index(['station_id', 'valid_time', 'lead_time_hours'])[['err', 'lead_bin']].rename(columns={'err': v})
        W = y if W is None else W.join(y[[v]], how='inner')
    for b in LEAD_BINS:
        w = W[W.lead_bin == b][VARIABLES].dropna()
        if len(w) >= MIN_N:
            corrs.append(dict(model=key, lead_bin=b, site_type='coastal_land', n=int(len(w)), variables=VARIABLES,
                              matrix=np.round(np.corrcoef(w.to_numpy().T), 4).tolist()))
    meta = dict(version='n6', arm=a.arm, model_key=key, created_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                script='scripts/n6/n6_error_stats.py (wx_or_not, branch feature/n6-arms)',
                snapshot_id=rel.id, source_db=f"weather_dev: {rel.table('training_cases')} x "
                f"{rel.table('training_candidates')} (error = forecast - observed)",
                window=[a.t0, a.t1], stations=stations, km_to_nearest_test_site=dist, test_sites=TEST_SITES,
                exclude_km=EXCLUDE_KM, lead_bins=LEAD_BINS, min_n=MIN_N, site_type='coastal_land',
                selector_overrides={v: dict(path=str(f), sha256=h) for v, (f, h) in ov.items()} or None)
    Path(a.out).expanduser().write_text(json.dumps(dict(meta=meta, stats=stats, correlations=corrs), indent=1))
    print('wrote', a.out, len(stats), 'stat rows', len(corrs), 'correlation matrices')
    return 0


if __name__ == '__main__':
    sys.exit(main())
