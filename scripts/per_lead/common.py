"""Shared pieces of the per-lead test: sites, taus, archive access.

Public archives only. Nothing here touches weather_dev.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(os.environ.get('PER_LEAD_DATA', 'output/per_lead'))
GHCNH = 'https://noaa-ghcnh-pds.s3.amazonaws.com/hourly'

CORE = ('KSAN KLAX KSBA KONT KSDM KBUR KDEN KCOS KGJT KAPA KPUB KORD KCLE KDTW '
        'KMKE KBUF KIAH KMSY KMOB KHOU KLCH KSEA KPDX KGEG KBLI KEUG').split()
# DOE hindcast ASOS sites not already in CORE.
HINDCAST = ('KHII KSMO KBVU KTSP KEDW KRIL KMNH KLXV KFEW KPWK KOLZ KMWC KCMI '
            'KMOP KVPZ KPQL KBTR KGZH KEDC KLXY KTME KSMP KSFF KTTD KBFI KELN').split()
TAUS = [12, 18, 24, 30, 36, 42, 48] + list(range(60, 169, 12))
VARIABLES = ('temperature_2m', 'wind_speed_10m')


def sites() -> pd.DataFrame:
    """The 52 land sites, with coordinates from the GHCN-Hourly station list."""
    cache = OUT / 'sites.csv'
    if not cache.exists():
        OUT.mkdir(parents=True, exist_ok=True)
        st = pd.read_csv(f'{GHCNH}/doc/ghcnh-station-list.csv', dtype=str)
        st = st[st.ICAO.isin(CORE + HINDCAST)]
        st = st.rename(columns={'ICAO': 'site', 'GHCN_ID': 'ghcn_id',
                                'LATITUDE': 'lat', 'LONGITUDE': 'lon'})
        dup = st.site[st.site.duplicated()].tolist()
        gone = sorted(set(CORE + HINDCAST) - set(st.site))
        if dup or gone:
            raise RuntimeError(f'station list: duplicated {dup}, missing {gone}')
        st['core'] = st.site.isin(CORE)
        st[['site', 'ghcn_id', 'lat', 'lon', 'core']].sort_values('site').to_csv(
            cache, index=False)
    return pd.read_csv(cache)


def corners(lat, lon, grid_lat, grid_lon):
    """Four surrounding cells and their bilinear weights on a regular grid.

    Works for either latitude order and for 0..360 or -180..180 longitudes.
    """
    grid_lat, grid_lon = np.asarray(grid_lat, float), np.asarray(grid_lon, float)
    lon = np.asarray(lon, float)
    if grid_lon.max() > 180:
        lon = np.where(lon < 0, lon + 360, lon)
    dy, dx = grid_lat[1] - grid_lat[0], grid_lon[1] - grid_lon[0]
    fy = (np.asarray(lat, float) - grid_lat[0]) / dy
    fx = (lon - grid_lon[0]) / dx
    y0, x0 = np.floor(fy).astype(int), np.floor(fx).astype(int)
    wy, wx = fy - y0, fx - x0
    iy = np.stack([y0, y0, y0 + 1, y0 + 1])
    ix = np.stack([x0, x0 + 1, x0, x0 + 1])
    w = np.stack([(1 - wy) * (1 - wx), (1 - wy) * wx, wy * (1 - wx), wy * wx])
    return iy, ix, w
