#!/usr/bin/env python3
"""Point forecasts from Open-Meteo's public run archive (s3://openmeteo/data_run).

Each run is stored under its true init time, so leads are exact -- unlike the
live API, which serves a spliced series. The archive keeps about 90 days and
drops its oldest day every day.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor

import fsspec
import numpy as np
import omfiles
import pandas as pd

from common import OUT, TAUS, corners, sites

ROOT = 'openmeteo/data_run'
# model name used by the project -> (archive slug, grid). A regular grid is
# (lat0, dlat, lon0, dlon); None means ICON's native cells.
MODELS = {
    'CMC_GDPS': ('cmc_gem_gdps_15km', (-90, 0.15, -180, 0.15)),
    'UKMO_GLOBAL': ('ukmo_global_deterministic_10km', (-90, 0.09375, -180, 0.140625)),
    'JMA_GSM': ('jma_gsm', (-90, 0.5, -180, 0.5)),
    'MF_ARPEGE_WORLD': ('meteofrance_arpege_world025', (-90, 0.25, -180, 0.25)),
    'DWD_ICON_GLOBAL': ('dwd_icon_global_native', None),
}


def native_coordinates(fs, slug):
    """Cell-centre latitude and longitude, in degrees, of ICON's native grid."""
    local = OUT / f'{slug}_coordinates.om'
    if not local.exists():                      # 7,000 small chunks: download it whole
        fs.get(f'openmeteo/data/{slug}/static/coordinates.om', str(local))
    with omfiles.OmFileReader.from_path(str(local)) as r:
        kids = {c.name: c for c in map(r.get_child_by_index, range(r.num_children))}
        return tuple(np.asarray(kids[k][:]).ravel() for k in ('lat', 'lon'))


def native_index(lat, lon, st):
    idx = []
    for la, lo in zip(st.lat, st.lon):
        dlon = (lon - lo + 180) % 360 - 180
        idx.append(int(np.argmin((lat - la) ** 2 + (dlon * np.cos(np.radians(la))) ** 2)))
    return np.array(idx)


def series(reader, iy, ix, w):
    """Weighted (site, time) series. One small block read per site, in parallel:
    the four corners sit in adjacent cells, so they come back in one request."""
    n = 1 if iy.shape[0] == 1 else 2

    def one(s):
        y, x = int(iy[0, s]), int(ix[0, s])
        block = np.asarray(reader[y:y + n, x:x + n, :]).reshape(n * n, -1)
        return w[:, s] @ block                  # corner order is row-major, as in corners()

    with ThreadPoolExecutor(26) as ex:
        return np.stack(list(ex.map(one, range(iy.shape[1]))))


def fetch(fs, model, st, idx, day):
    slug, _ = MODELS[model]
    path = OUT / 'open_meteo' / model / f'{day:%Y%m%d}.parquet'
    if path.exists():
        return 'cached'
    run = f'{ROOT}/{slug}/{day:%Y/%m/%d}/0000Z'
    if not fs.exists(f'{run}/meta.json'):
        return 'no run'
    meta = json.loads(fs.cat(f'{run}/meta.json'))
    if pd.Timestamp(meta['reference_time']).tz_localize(None) != day:
        raise ValueError(f'{run}: reference_time {meta["reference_time"]}')
    vt = pd.to_datetime(pd.Series(meta['valid_times'])).dt.tz_localize(None)
    tau = ((vt - day).dt.total_seconds() / 3600).round().astype(int).to_numpy()
    want = [t for t in TAUS if t in set(tau)]
    ti = [int(np.where(tau == t)[0][0]) for t in want]
    iy, ix, w = idx

    def read(var):
        with omfiles.OmFileReader.from_fsspec(fs, f'{run}/{var}.om') as r:
            if r.shape[2] != len(tau):
                raise ValueError(f'{run}/{var}: {r.shape} against {len(tau)} times')
            return r, series(r, iy, ix, w)[:, ti]

    _, t2 = read('temperature_2m')
    if model in ('CMC_GDPS', 'UKMO_GLOBAL'):
        _, spd = read('wind_speed_10m')          # speed is scalar, safe to weight
    else:
        spd = np.hypot(read('wind_u_component_10m')[1], read('wind_v_component_10m')[1])
    rows = [pd.DataFrame({'site': np.repeat(st.site.values, len(want)),
                          'tau': np.tile(want, len(st)), 'model': model,
                          'variable': v, 'value': a.ravel().astype('float32')})
            for v, a in (('temperature_2m', t2), ('wind_speed_10m', spd))]
    out = pd.concat(rows, ignore_index=True).dropna(subset=['value'])
    out.insert(0, 'init', day)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(path, index=False)
    return 'ok'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('model', choices=MODELS)
    ap.add_argument('--start', default='2026-09-22')
    ap.add_argument('--end', default='2026-12-20')
    ap.add_argument('--workers', type=int, default=3)
    a = ap.parse_args()
    fs = fsspec.filesystem('s3', anon=True, client_kwargs={'region_name': 'us-west-2'})
    st = sites()
    slug, grid = MODELS[a.model]
    if grid:
        lat0, dlat, lon0, dlon = grid
        idx = corners(st.lat, st.lon, lat0 + dlat * np.arange(3), lon0 + dlon * np.arange(3))
    else:
        lat, lon = native_coordinates(fs, slug)
        ix = native_index(lat, lon, st)
        print('ICON cell offsets, deg:', np.abs(lat[ix] - st.lat).max().round(3),
              np.abs(lon[ix] - st.lon).max().round(3))
        idx = np.zeros((1, len(st)), int), ix[None], np.ones((1, len(st)))

    def one(d):
        for _ in range(3):
            try:
                return d, fetch(fs, a.model, st, idx, d)
            except Exception as exc:  # noqa: BLE001
                err = f'FAILED {exc!r}'[:200]
        return d, err

    tally = {}
    with ThreadPoolExecutor(a.workers) as ex:
        for d, res in ex.map(one, pd.date_range(a.start, a.end)):
            tally[res] = tally.get(res, 0) + 1
            if res not in ('ok', 'cached'):
                print(a.model, d.date(), res, flush=True)
    print(a.model, 'done', tally, flush=True)


if __name__ == '__main__':
    main()
