#!/usr/bin/env python3
"""Site results from public archives, in the shape the site page reads.

A stand-in for export_dashboard_data.py while the page is not connected to
weather_dev. The forecasts and the outcome are real, but this is NOT our
pipeline's output: no bias correction, no picks, and the truth is NOAA's URMA
analysis rather than the station's own report.

Two steps, so a scoring change never needs a second download:

    build_site_archive.py fetch POINTS.jsonl --from 2026-12-09 --to 2026-12-23
    build_site_archive.py score POINTS.jsonl OUT.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import noaa_archive as A  # noqa: E402
from schema import BUCKETS, VARIABLES, MODEL_LABELS, bucket_of, summarise  # noqa: E402
from src.config.regions import OBSERVATION_STATIONS, REGIONS  # noqa: E402

LEADS = [6, 12, 18, 24, 36, 48, 72, 96, 120, 144]
MODELS = ['GFS', 'GEFS_MEAN', 'HRRR', 'NBM', 'ECMWF_IFS', 'ECMWF_AIFS']
WANT = ['wind', 'gust', 't2m']
VAR_OF = {'wind': 'wind_speed_10m', 'gust': 'wind_gust_10m', 't2m': 'temperature_2m'}
# regions.py puts KLAX in downtown Los Angeles, 20 km from the airport.
COORD_FIX = {'KLAX': (33.938, -118.389)}


def sites():
    reg = {s: k for k, r in REGIONS.items() for s in r['metar_stations']}
    out = []
    for sid, s in OBSERVATION_STATIONS.items():
        la, lo = COORD_FIX.get(sid, (s['lat'], s['lon']))
        out.append({'id': sid, 'name': s['name'], 'lat': la, 'lon': lo,
                    'region': REGIONS[reg[sid]]['name']})
    return out


def fetch(a):
    t0 = datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc)
    t1 = datetime.fromisoformat(a.end).replace(tzinfo=timezone.utc)
    out, S = Path(a.points), sites()
    done = set()
    if out.exists():
        for line in out.open():
            r = json.loads(line)
            done.add((r['m'], r['run'], r['lead']))
    jobs = [('URMA', t, 0) for t in A.hours(t0, t1, 6)]
    for run in A.hours(t0 - timedelta(hours=max(LEADS)), t1, 12):
        for lead in LEADS:
            if t0 <= run + timedelta(hours=lead) <= t1:
                jobs += [(m, run, lead) for m in MODELS if lead <= A.MODELS[m]['max_lead']]
    jobs = [j for j in jobs if (j[0], j[1].isoformat(), j[2]) not in done]
    print(len(jobs), 'files to read', flush=True)
    fh = out.open('a')

    def one(j):
        try:
            p = A.points(j[0], j[1], j[2], WANT, S)
        except Exception as e:  # noqa: BLE001
            print('failed', j[0], j[1], j[2], repr(e)[:120], flush=True)
            return
        fh.write(json.dumps({'m': j[0], 'run': j[1].isoformat(), 'lead': j[2], 'v': p}) + '\n')
        fh.flush()
    from concurrent.futures import ThreadPoolExecutor
    slow = [j for j in jobs if A.MODELS[j[0]].get('ecmwf')]
    fast = [j for j in jobs if not A.MODELS[j[0]].get('ecmwf')]
    with ThreadPoolExecutor(10) as f, ThreadPoolExecutor(6) as s:
        futs = [f.submit(one, j) for j in fast] + [s.submit(one, j) for j in slow]
        for x in futs:
            x.result()


def score(a):
    truth, fc = {}, []
    for line in open(a.points):
        r = json.loads(line)
        run = datetime.fromisoformat(r['run'])
        if r['m'] == 'URMA':
            truth[run] = r['v']
        else:
            fc.append((r['m'], run, r['lead'], r['v']))
    rows, series = [], defaultdict(dict)
    t1 = max(truth)
    for m, run, lead, v in fc:
        vt = run + timedelta(hours=lead)
        if vt not in truth:
            continue
        for src, var in VAR_OF.items():
            # ECMWF's gust is a three-hour maximum and URMA's is a snapshot, so
            # the pair would show a bias that belongs to the definition.
            if src == 'gust' and m == 'ECMWF_IFS':
                continue
            for sid, f in (v.get(src) or {}).items():
                o = (truth[vt].get(src) or {}).get(sid)
                if f is None or o is None:
                    continue
                rows.append((sid, var, bucket_of(lead), m, vt.date().isoformat(), f - o))
                if lead in (24, 72) and vt > t1 - timedelta(days=10):
                    series[(sid, var, lead, m)][vt.isoformat()] = f
    obs = {}
    for t, v in truth.items():
        if t > t1 - timedelta(days=10):
            for src, var in VAR_OF.items():
                for sid, o in (v.get(src) or {}).items():
                    if o is not None:
                        obs.setdefault((sid, var), {})[t.isoformat()] = o
    out = summarise(
        rows, sites(), obs, series,
        source={'kind': 'archive', 'label': 'Public NOAA and ECMWF archives',
                'truth': "NOAA's URMA analysis at each site (2.5 km grid, blends station reports)",
                'window': [min(truth).isoformat(), t1.isoformat()],
                'notes': ['Raw model forecasts. No correction, no pick and no blend from our pipeline.',
                          'NBM is tuned toward this same analysis, so it has a home advantage here.',
                          'ECMWF gusts are left out: they are three-hour maximums, not readings at the hour.']},
        models=MODELS, series_leads=[24, 72],
        max_lead={m: max(x for x in LEADS if x <= A.MODELS[m]['max_lead']) for m in MODELS})
    Path(a.out).write_text(json.dumps(out, separators=(',', ':')))
    print(len(rows), 'pairs', len(out['cells']), 'cells', Path(a.out).stat().st_size, 'bytes')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('fetch'); p.add_argument('points')
    p.add_argument('--from', dest='start', required=True); p.add_argument('--to', dest='end', required=True)
    p = sp.add_parser('score'); p.add_argument('points'); p.add_argument('out')
    a = ap.parse_args()
    {'fetch': fetch, 'score': score}[a.cmd](a)
