"""Point values from the public NOAA and ECMWF archives on AWS.

Why this exists beside the collectors: it needs no database. The dashboards'
storm page has to be reproducible by anyone who doubts it, and a session that
cannot reach weather_dev still has to be able to build it. Everything here is
read with HTTP byte ranges from public buckets; nothing is written anywhere but
a local cache of extracted point values.

The truth used is NOAA's URMA analysis (2.5 km, hourly), which blends station
reports into a short HRRR forecast. It is NOT a station observation. Two
consequences travel with every number made from it:

  * NBM is calibrated toward URMA, so NBM is scored on home ground here.
  * URMA smooths single-station extremes: a gust of 85 mph at one airport can
    read lower in the analysis.

Once the pages run on weather_dev the truth is the station report itself.
"""
from __future__ import annotations

import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import eccodes
import numpy as np
import requests
from urllib3.util.retry import Retry

S3 = 'https://{}.s3.amazonaws.com/{}'
# ECMWF's own mirror on Google Cloud; its AWS bucket answers most requests with 503.
GCS = 'https://storage.googleapis.com/{}/{}'
KT = 1.9438444924406
_S = requests.Session()
_S.mount('https://', requests.adapters.HTTPAdapter(
    pool_maxsize=32, max_retries=Retry(total=14, backoff_factor=0.4, backoff_max=6,
                                       status_forcelist=(500, 502, 503, 504))))

# (idx pattern) per variable. u and v are fetched together for models that do
# not publish speed, and speed is formed on the native grid before any
# interpolation, so a wind that turns between two cells is not averaged away.
MODELS = {
    'GFS': dict(
        bucket='noaa-gfs-bdp-pds', grid='latlon', max_lead=240, runs=(0, 6, 12, 18),
        key='gfs.{d:%Y%m%d}/{d:%H}/atmos/gfs.t{d:%H}z.pgrb2.0p25.f{f:03d}',
        vars={'gust': ':GUST:surface:', 't2m': ':TMP:2 m above ground:',
              'u': ':UGRD:10 m above ground:', 'v': ':VGRD:10 m above ground:'}),
    'GEFS_MEAN': dict(
        bucket='noaa-gefs-pds', grid='latlon', max_lead=240, runs=(0, 6, 12, 18),
        key='gefs.{d:%Y%m%d}/{d:%H}/atmos/pgrb2sp25/geavg.t{d:%H}z.pgrb2s.0p25.f{f:03d}',
        vars={'gust': ':GUST:surface:', 't2m': ':TMP:2 m above ground:',
              'u': ':UGRD:10 m above ground:', 'v': ':VGRD:10 m above ground:'}),
    'HRRR': dict(
        bucket='noaa-hrrr-bdp-pds', grid='proj', max_lead=48, runs=(0, 6, 12, 18),
        key='hrrr.{d:%Y%m%d}/conus/hrrr.t{d:%H}z.wrfsfcf{f:02d}.grib2',
        vars={'gust': ':GUST:surface:', 't2m': ':TMP:2 m above ground:',
              'u': ':UGRD:10 m above ground:', 'v': ':VGRD:10 m above ground:'}),
    'NBM': dict(
        bucket='noaa-nbm-grib2-pds', grid='proj', max_lead=240, runs=(0, 6, 12, 18),
        key='blend.{d:%Y%m%d}/{d:%H}/core/blend.t{d:%H}z.core.f{f:03d}.co.grib2',
        vars={'gust': r':GUST:10 m above ground:[^:]*:$',
              'gust_sd': ':GUST:10 m above ground:.*std dev',
              't2m': r':TMP:2 m above ground:[^:]*:$',
              'wind': r':WIND:10 m above ground:[^:]*:$'}),
    'ECMWF_IFS': dict(
        bucket='ecmwf-open-data', grid='latlon', max_lead=240, runs=(0, 12), ecmwf=True,
        key='{d:%Y%m%d}/{d:%H}z/ifs/0p25/oper/{d:%Y%m%d%H}0000-{f}h-oper-fc.grib2',
        vars={'gust': '10fg', 't2m': '2t', 'u': '10u', 'v': '10v'}),
    'ECMWF_AIFS': dict(
        bucket='ecmwf-open-data', grid='latlon', max_lead=240, runs=(0, 12), ecmwf=True,
        key='{d:%Y%m%d}/{d:%H}z/aifs-single/0p25/oper/{d:%Y%m%d%H}0000-{f}h-oper-fc.grib2',
        vars={'t2m': '2t', 'u': '10u', 'v': '10v'}),
    'URMA': dict(
        bucket='noaa-urma-pds', grid='proj', max_lead=0, runs=tuple(range(24)),
        key='urma2p5.{d:%Y%m%d}/urma2p5.t{d:%H}z.2dvaranl_ndfd.grb2_wexp',
        vars={'gust': ':GUST:10 m above ground:', 't2m': ':TMP:2 m above ground:',
              'wind': ':WIND:10 m above ground:'}),
}


def _url(m, key):
    return (GCS if m.get('ecmwf') else S3).format(m['bucket'], key)


def _get(url, headers=None):
    r = _S.get(url, headers=headers or {}, timeout=120)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r


def ranges(model, run, lead):
    """{var: (first_byte, last_byte)} for the fields wanted, from the index."""
    m = MODELS[model]
    key = m['key'].format(d=run, f=lead)
    out = {}
    if m.get('ecmwf'):
        r = _get(_url(m, key[:-len('.grib2')] + '.index'))
        if r is None:
            return key, out
        for line in r.text.splitlines():
            e = json.loads(line)
            for v, p in m['vars'].items():
                # Past 90 h ECMWF renames the same field 10fg3.
                if e.get('param') in (p, p + '3') and e.get('levtype') == 'sfc':
                    out[v] = (e['_offset'], e['_offset'] + e['_length'] - 1)
        return key, out
    r = _get(_url(m, key + '.idx'))
    if r is None:
        return key, out
    lines = r.text.strip().splitlines()
    starts = [int(x.split(':', 2)[1]) for x in lines]
    for v, pat in m['vars'].items():
        for i, line in enumerate(lines):
            if re.search(pat, line):
                nxt = [s for s in starts[i + 1:] if s > starts[i]]
                out[v] = (starts[i], (nxt[0] - 1) if nxt else '')
                break
    return key, out


def decode(buf):
    """(values 2-D, grid key, coordinate function inputs) of one GRIB message."""
    h = eccodes.codes_new_from_message(buf)
    try:
        ni, nj = eccodes.codes_get(h, 'Ni'), eccodes.codes_get(h, 'Nj')
        eccodes.codes_set(h, 'missingValue', 9.999e20)
        a = eccodes.codes_get_values(h).reshape(nj, ni).astype('float32')
        a[a > 1e19] = np.nan
        # NBM writes every other row right to left. Read straight, half its
        # rows are mirrored across the country: Seattle came back 28 F colder
        # than the nearest-point lookup said it was.
        if eccodes.codes_get(h, 'alternativeRowScanning'):
            a[1::2] = a[1::2, ::-1].copy()
        gt = eccodes.codes_get(h, 'gridType')
        g = {'type': gt, 'ni': ni, 'nj': nj,
             'lat1': eccodes.codes_get(h, 'latitudeOfFirstGridPointInDegrees'),
             'lon1': eccodes.codes_get(h, 'longitudeOfFirstGridPointInDegrees')}
        if gt == 'regular_ll':
            g['dx'] = eccodes.codes_get(h, 'iDirectionIncrementInDegrees')
            g['dy'] = eccodes.codes_get(h, 'jDirectionIncrementInDegrees')
            g['jpos'] = eccodes.codes_get(h, 'jScansPositively')
        elif gt == 'lambert':
            g.update(dx=eccodes.codes_get(h, 'DxInMetres'), dy=eccodes.codes_get(h, 'DyInMetres'),
                     lov=eccodes.codes_get(h, 'LoVInDegrees'),
                     sp1=eccodes.codes_get(h, 'Latin1InDegrees'),
                     sp2=eccodes.codes_get(h, 'Latin2InDegrees'),
                     radius=_radius(h))
        else:
            raise ValueError(f'grid {gt} not handled')
        return a, g
    finally:
        eccodes.codes_release(h)


def _radius(h):
    try:
        return float(eccodes.codes_get(h, 'radius'))
    except Exception:  # noqa: BLE001
        return 6371200.0


def index_of(g, lat, lon):
    """Fractional (i, j) of a point in the decoded array."""
    if g['type'] == 'regular_ll':
        i = ((lon - g['lon1']) % 360) / g['dx']
        j = (lat - g['lat1']) / g['dy'] if g['jpos'] else (g['lat1'] - lat) / g['dy']
        return i, j
    # Spherical Lambert conformal, one or two standard parallels.
    rad = math.pi / 180
    p1, p2 = g['sp1'] * rad, g['sp2'] * rad
    n = (math.sin(p1) if abs(p1 - p2) < 1e-9 else
         math.log(math.cos(p1) / math.cos(p2))
         / math.log(math.tan(math.pi / 4 + p2 / 2) / math.tan(math.pi / 4 + p1 / 2)))
    F = math.cos(p1) * math.tan(math.pi / 4 + p1 / 2) ** n / n
    R = g['radius']

    def xy(la, lo):
        rho = R * F / math.tan(math.pi / 4 + la * rad / 2) ** n
        th = n * (((lo - g['lov'] + 540) % 360) - 180) * rad
        return rho * math.sin(th), -rho * math.cos(th)
    x0, y0 = xy(g['lat1'], g['lon1'])
    x, y = xy(lat, lon)
    return (x - x0) / g['dx'], (y - y0) / g['dy']


def sample(a, g, lat, lon, bilinear):
    i, j = index_of(g, lat, lon)
    if g['type'] == 'regular_ll':
        i %= g['ni']
    if not (0 <= i <= g['ni'] - 1 and 0 <= j <= g['nj'] - 1):
        return None
    if not bilinear:
        v = a[int(round(j)), int(round(i))]
    else:
        i0, j0 = int(i), int(j)
        i1, j1 = min(i0 + 1, g['ni'] - 1), min(j0 + 1, g['nj'] - 1)
        fi, fj = i - i0, j - j0
        v = ((1 - fi) * (1 - fj) * a[j0, i0] + fi * (1 - fj) * a[j0, i1]
             + (1 - fi) * fj * a[j1, i0] + fi * fj * a[j1, i1])
    return None if np.isnan(v) else float(v)


def fetch_fields(model, run, lead, want):
    """{var: (array, grid)} with wind formed from u and v where needed."""
    m = MODELS[model]
    key, rng = ranges(model, run, lead)
    need = set()
    for v in want:
        if v == 'wind' and 'wind' not in m['vars']:
            need |= {'u', 'v'}
        elif v in m['vars']:
            need.add(v)
    raw = {}
    for v in need:
        if v not in rng:
            continue
        a, b = rng[v]
        r = _get(_url(m, key), {'Range': f'bytes={a}-{b}'})
        if r is not None:
            raw[v] = decode(r.content)
    out = {v: raw[v] for v in want if v in raw}
    if 'wind' in want and 'u' in raw and 'v' in raw:
        out['wind'] = (np.hypot(raw['u'][0], raw['v'][0]), raw['u'][1])
    return out


def points(model, run, lead, want, sites):
    """{var: {site_id: value}}; wind and gust in m/s, temperature in K."""
    bil = MODELS[model]['grid'] == 'latlon'
    return {v: {s['id']: sample(a, g, s['lat'], s['lon'], bil) for s in sites}
            for v, (a, g) in fetch_fields(model, run, lead, want).items()}


def nbm_snow(run, end_leads, sites):
    """Snowfall in inches at each site, summed over NBM's six-hour totals."""
    m, tot = MODELS['NBM'], {s['id']: 0.0 for s in sites}
    for lead in end_leads:
        key = m['key'].format(d=run, f=lead)
        lines = _get(_url(m, key + '.idx')).text.strip().splitlines()
        i = next(k for k, x in enumerate(lines)
                 if x.endswith(f':ASNOW:surface:{lead - 6}-{lead} hour acc fcst:'))
        a, b = (int(lines[k].split(':', 2)[1]) for k in (i, i + 1))
        arr, g = decode(_get(_url(m, key), {'Range': f'bytes={a}-{b - 1}'}).content)
        for s in sites:
            tot[s['id']] += sample(arr, g, s['lat'], s['lon'], False) * 39.3701
    return tot


def many(jobs, fn, workers=8):
    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(fn, jobs))


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


def hours(a, b, step):
    t = a
    while t <= b:
        yield t
        t += timedelta(hours=step)
