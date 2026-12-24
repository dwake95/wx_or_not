#!/usr/bin/env python3
"""Point forecasts from the dynamical.org archives (NOAA GFS/GEFS/HRRR, ECMWF).

One parquet per source and init: site, tau, model, variable, value.
Restartable: an init already on disk is skipped.

NOAA and ECMWF data processed by dynamical.org, CC BY 4.0.
"""
import argparse
import warnings
from concurrent.futures import ThreadPoolExecutor

import icechunk
import numpy as np
import pandas as pd
import xarray as xr

from common import OUT, TAUS, corners, sites

warnings.filterwarnings('ignore')

SOURCES = {
    'gfs': ('dynamical-noaa-gfs', 'noaa-gfs-forecast/v0.2.7.icechunk'),
    'aifs': ('dynamical-ecmwf-aifs-single', 'ecmwf-aifs-single-forecast/v0.1.0.icechunk'),
    'hrrr': ('dynamical-noaa-hrrr', 'noaa-hrrr-forecast-48-hour/v0.1.0.icechunk'),
    'gefs': ('dynamical-noaa-gefs', 'noaa-gefs-forecast-35-day/v0.2.0.icechunk'),
    'ifs_ens': ('dynamical-ecmwf-ifs-ens',
                'ecmwf-ifs-ens-forecast-15-day-0-25-degree/v0.1.0.icechunk'),
    'aifs_ens': ('dynamical-ecmwf-aifs-ens', 'ecmwf-aifs-ens-forecast/v0.1.0.icechunk'),
}


def open_source(key):
    bucket, prefix = SOURCES[key]
    store = icechunk.s3_storage(bucket=bucket, prefix=prefix, region='us-west-2',
                                anonymous=True)
    repo = icechunk.Repository.open(store)
    return xr.open_zarr(repo.readonly_session('main').store, consolidated=False,
                        chunks=None)


def points(ds, key, st):
    """Cell indexers and weights, (corner, site)."""
    if key == 'hrrr':
        glat, glon = ds.latitude.values, ds.longitude.values
        iy, ix = [], []
        for la, lo in zip(st.lat, st.lon):
            d = (glat - la) ** 2 + ((glon - lo) * np.cos(np.radians(la))) ** 2
            j, i = np.unravel_index(np.argmin(d), d.shape)
            iy.append(j), ix.append(i)
        return 'y', 'x', np.array([iy]), np.array([ix]), np.ones((1, len(st)))
    iy, ix, w = corners(st.lat, st.lon, ds.latitude.values, ds.longitude.values)
    return 'latitude', 'longitude', iy, ix, w


def fetch(ds, key, st, idx, init):
    path = OUT / 'dynamical' / key / f'{pd.Timestamp(init):%Y%m%d}.parquet'
    if path.exists():
        return 'cached'
    ydim, xdim, iy, ix, w = idx
    leads = (ds.lead_time.values / np.timedelta64(1, 'h')).round().astype(int)
    taus = [t for t in TAUS if t in set(leads)]
    li = [int(np.where(leads == t)[0][0]) for t in taus]
    try:
        run = ds.sel(init_time=init)
    except KeyError:
        return 'no run'
    sel = {ydim: xr.DataArray(iy, dims=('corner', 'site')),
           xdim: xr.DataArray(ix, dims=('corner', 'site'))}
    wt = xr.DataArray(w, dims=('corner', 'site'))

    def read(v):
        # Wind components are interpolated before the speed is taken, member by
        # member, so the ensemble-mean speed is a mean of speeds.
        a = run[v].isel(sel).isel(lead_time=li).load()
        return (a * wt).sum('corner', skipna=False)

    t2, u, v = read('temperature_2m'), read('wind_u_10m'), read('wind_v_10m')
    fields = {}
    if 'ensemble_member' in t2.dims:
        spd = np.hypot(u, v)
        name = {'gefs': 'GEFS_MEAN', 'ifs_ens': 'ECMWF_ENS_MEAN',
                'aifs_ens': 'AIFS_ENS_MEAN'}[key]
        mean = lambda a: a.mean('ensemble_member', skipna=False)
        fields[name, 'temperature_2m'] = mean(t2)
        fields[name, 'wind_speed_10m'] = mean(spd)
        fields[name, 'wind_speed_10m_vector'] = np.hypot(mean(u), mean(v))
        fields[name, 'temperature_2m_sd'] = t2.std('ensemble_member', ddof=1)
        fields[name, 'wind_speed_10m_sd'] = spd.std('ensemble_member', ddof=1)
        if key == 'ifs_ens':
            c = dict(ensemble_member=0)
            fields['ECMWF_IFS', 'temperature_2m'] = t2.isel(c)
            fields['ECMWF_IFS', 'wind_speed_10m'] = spd.isel(c)
    else:
        name = {'gfs': 'GFS', 'aifs': 'ECMWF_AIFS', 'hrrr': 'HRRR'}[key]
        fields[name, 'temperature_2m'] = t2
        fields[name, 'wind_speed_10m'] = np.hypot(u, v)
    rows = []
    for (model, var), a in fields.items():
        a = a.transpose('lead_time', 'site').values
        rows.append(pd.DataFrame({
            'site': np.tile(st.site.values, len(taus)),
            'tau': np.repeat(taus, len(st)), 'model': model, 'variable': var,
            'value': a.ravel().astype('float32')}))
    out = pd.concat(rows, ignore_index=True)
    out.insert(0, 'init', pd.Timestamp(init))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    out.to_parquet(tmp, index=False)
    tmp.replace(path)
    return 'ok'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('source', choices=SOURCES)
    ap.add_argument('--start', default='2025-07-15')
    ap.add_argument('--end', default='2026-12-20')
    ap.add_argument('--workers', type=int, default=4)
    a = ap.parse_args()
    st = sites()
    ds = open_source(a.source)
    idx = points(ds, a.source, st)
    inits = pd.date_range(a.start, a.end, freq='D')

    def one(d):
        for attempt in range(3):
            try:
                return d, fetch(ds, a.source, st, idx, np.datetime64(d))
            except Exception as exc:  # noqa: BLE001 - retried, then reported
                err = f'FAILED {exc!r}'[:200]
        return d, err

    tally = {}
    with ThreadPoolExecutor(a.workers) as ex:
        for d, r in ex.map(one, inits):
            tally[r] = tally.get(r, 0) + 1
            if r not in ('ok', 'cached'):
                print(a.source, d.date(), r, flush=True)
    print(a.source, 'done', tally, flush=True)


if __name__ == '__main__':
    main()
