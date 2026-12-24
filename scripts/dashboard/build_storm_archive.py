#!/usr/bin/env python3
"""Build the storm page's data from public archives.

For each forecast issued 4, 3, 2 and 1 days before the storm's peak it takes the
strongest gust each model showed over the storm window, on a 0.1 degree grid and
at named sites, and sets it beside NOAA's URMA analysis of what happened.

Like for like: GFS, GEFS, NBM and HRRR give the gust AT a valid time, so they
are compared with URMA at the same three-hourly times. ECMWF gives the highest
gust over the three hours BEFORE a valid time, so it is compared with URMA's
highest hourly value over the same three hours. Scoring a snapshot against an
hourly maximum would charge the model for hours it was never asked about.

    build_storm_archive.py STORM.json OUT.json
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import noaa_archive as A  # noqa: E402

MPH = 2.2369362920544
WINDOW_MAX = {'ECMWF_IFS'}


def inside(rings, lat, lon):
    """Even-odd test over every ring of a state, islands included."""
    hit = False
    for r in rings:
        for (x1, y1), (x2, y2) in zip(r, r[1:] + r[:1]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                hit = not hit
    return hit


def main() -> int:
    cfg = json.loads(Path(sys.argv[1]).read_text())
    t0, t1 = (datetime.fromisoformat(x).astimezone(timezone.utc) for x in cfg['window'])
    steps = list(A.hours(t0, t1, 3))
    box = cfg['box']
    d = box['step']
    lats = np.round(np.arange(box['lat_max'], box['lat_min'] - 1e-9, -d), 3)
    lons = np.round(np.arange(box['lon_min'], box['lon_max'] + 1e-9, d), 3)
    sites = cfg['sites']
    states = json.loads((Path(sys.argv[1]).parent / cfg['land']['file']).read_text())
    rings = [r for n in cfg['land']['states'] for r in states[n]]
    # Scored on land only: that is where the lines are.
    land = np.array([[inside(rings, la, lo) for lo in lons] for la in lats])
    thr = cfg['threshold_mph']
    cache = {}

    def grid_idx(g):
        k = (g['type'], g['ni'], g['nj'], g['lat1'], g['lon1'])
        if k not in cache:
            ij = np.array([[A.index_of(g, la, lo) for lo in lons] for la in lats])
            i, j = np.rint(ij[..., 0]).astype(int), np.rint(ij[..., 1]).astype(int)
            ok = (i >= 0) & (i < g['ni']) & (j >= 0) & (j < g['nj'])
            cache[k] = (np.clip(i, 0, g['ni'] - 1), np.clip(j, 0, g['nj'] - 1), ok)
        return cache[k]

    def one(job):
        model, run, lead = job
        # A field that will not download is reported as missing on the page. It
        # must not take the other two hundred with it.
        try:
            return read(job)
        except Exception as e:  # noqa: BLE001
            print('failed', model, run, lead, repr(e)[:120], flush=True)
            return job, None

    def read(job):
        model, run, lead = job
        f = A.fetch_fields(model, run, lead, ['gust'])
        if 'gust' not in f:
            return job, None
        a, g = f['gust']
        i, j, ok = grid_idx(g)
        fld = np.where(ok, a[j, i], np.nan) * MPH
        bil = A.MODELS[model]['grid'] == 'latlon'
        pts = {s['id']: A.sample(a, g, s['lat'], s['lon'], bil) for s in sites}
        pts = {k: (None if v is None else v * MPH) for k, v in pts.items()}
        return job, (fld, pts)

    truth_h = list(A.hours(t0 - timedelta(hours=2), t1, 1))
    jobs = [('URMA', t, 0) for t in truth_h]
    for r in cfg['runs']:
        run = datetime.fromisoformat(r['init']).astimezone(timezone.utc)
        for m in cfg['models']:
            for t in steps:
                lead = int((t - run).total_seconds() // 3600)
                if 0 < lead <= A.MODELS[m]['max_lead'] and run.hour in A.MODELS[m]['runs']:
                    jobs.append((m, run, lead))
    res = dict(A.many(jobs, one, 12))
    missing = [f'{m} {r:%m-%d %HZ} f{l}' for (m, r, l), v in res.items() if v is None]

    tr = {t: res[('URMA', t, 0)] for t in truth_h if res.get(('URMA', t, 0))}
    snap = np.fmax.reduce([tr[t][0] for t in steps if t in tr])
    hourly = np.fmax.reduce([tr[t][0] for t in truth_h if t in tr])
    snap_p = {s['id']: max(tr[t][1][s['id']] for t in steps if t in tr) for s in sites}
    hour_p = {s['id']: max(tr[t][1][s['id']] for t in truth_h if t in tr) for s in sites}

    def score(fld, ref):
        ok = land & ~np.isnan(fld) & ~np.isnan(ref)
        e, f, o = (fld - ref)[ok], fld[ok] >= thr, ref[ok] >= thr
        return {'land_mae': round(float(np.abs(e).mean()), 1), 'land_bias': round(float(e.mean()), 1),
                'caught_pct': round(100 * float((f & o).sum() / o.sum())),
                'false_pct': round(100 * float((f & ~o).sum() / max(f.sum(), 1)))}

    enc = lambda a: [None if np.isnan(x) else int(round(x)) for x in a.ravel()]  # noqa: E731
    out = {'schema': 'storm.v1', 'generated_at': datetime.now(timezone.utc).isoformat(),
           'storm': {k: cfg[k] for k in ('name', 'window', 'box', 'reports', 'land',
                                         'threshold_mph')},
           'sites': sites, 'lats': lats.tolist(), 'lons': lons.tolist(),
           'truth': {'source': 'NOAA URMA 2.5 km analysis', 'peak': enc(hourly),
                     'series': {s['id']: [[t.isoformat(), round(tr[t][1][s['id']], 1)]
                                          for t in truth_h if t in tr] for s in sites},
                     'site_peak': {k: round(v, 1) for k, v in hour_p.items()},
                     'site_peak_3h': {k: round(v, 1) for k, v in snap_p.items()}},
           'land_cells': int(land.sum()), 'states': states,
           'forecasts': [], 'missing': missing}
    out['truth']['land_pct_over'] = round(100 * float((hourly[land] >= thr).mean()))
    for r in cfg['runs']:
        run = datetime.fromisoformat(r['init']).astimezone(timezone.utc)
        for m in cfg['models']:
            got = [(t, res.get((m, run, int((t - run).total_seconds() // 3600)))) for t in steps]
            have = [(t, x) for t, x in got if x]
            # A model that stops part way through the storm has no storm peak.
            if len(have) < len(steps):
                if have:
                    out['missing'].append(f'{m} {run:%m-%d %HZ}: {len(have)}/{len(steps)} steps')
                continue
            fld = np.fmax.reduce([x[0] for _, x in have])
            ref = hourly if m in WINDOW_MAX else snap
            refp = hour_p if m in WINDOW_MAX else snap_p
            pk = {s['id']: max(x[1][s['id']] for _, x in have) for s in sites}
            out['forecasts'].append({
                'model': m, 'init': run.isoformat(), 'days': r['days'], 'peak': enc(fld),
                'ref': 'hourly' if m in WINDOW_MAX else '3-hourly',
                'site_peak': {k: round(v, 1) for k, v in pk.items()},
                'site_err': {k: round(pk[k] - refp[k], 1) for k in pk},
                'series': {s['id']: [[t.isoformat(), round(x[1][s['id']], 1)] for t, x in have]
                           for s in sites},
                **score(fld, ref)})
    out['truth']['peak_3h'] = enc(snap)
    if cfg.get('snow'):
        # NBM only: it is the one source here that publishes snowfall itself
        # rather than liquid water, so no snow-to-water ratio is assumed.
        c = cfg['snow']
        ends = [datetime.fromisoformat(x).astimezone(timezone.utc) for x in c['six_hour_ends']]
        at = [s for s in sites if s['id'] == c['site']]
        out['snow'] = dict(c, forecasts=[])
        for r in cfg['runs']:
            run = datetime.fromisoformat(r['init']).astimezone(timezone.utc)
            leads = [int((e - run).total_seconds() // 3600) for e in ends]
            out['snow']['forecasts'].append(
                {'days': r['days'], 'inches': round(A.nbm_snow(run, leads, at)[c['site']], 1)})
    Path(sys.argv[2]).write_text(json.dumps(out, separators=(',', ':')))
    for f in out['forecasts']:
        print(f['days'], f['model'], f['land_mae'], f['land_bias'], f['caught_pct'], f['false_pct'])
    print('truth', out['truth']['site_peak'], out['truth']['site_peak_3h'], 'missing', out['missing'])
    return 0


if __name__ == '__main__':
    sys.exit(main())
