"""N-23-full: GNSS RO occultation metadata for 2025 (s3://gnss-ro-data, dynamo/v1.1/export_subsets,
one JSON per mission and day), filtered to occultations within RADIUS_KM of the testbed box centre or
the N-29 sounding sites. Kept: /mnt/nas/weather-data/upperair/raw/ro/meta/<mission>_<date>.json.
Bucket layout recorded 2026-12-10: profiles at contributed/v1.1/ucar/<mission>/atmosphericRetrieval/
(UCAR wet retrievals: T, q, p on height), linked from the metadata key 'ucar_atmosphericRetrieval'."""
from __future__ import annotations

import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np

BASE = "https://gnss-ro-data.s3.amazonaws.com/dynamo/v1.1/export_subsets"
OUT = Path("/mnt/nas/weather-data/upperair/raw/ro/meta")
MISSIONS = ["cosmic2", "spire", "planetiq", "kompsat5", "paz", "tsx", "tdx"]
CENTRES = {"box": (33.0, -118.5), "NKX": (32.85, -117.12), "OAK": (37.73, -122.22), "LIX": (30.34, -89.83),
           "MHX": (34.78, -76.88)}
RADIUS_KM = 400.0
UA = {"User-Agent": "wx-or-not-research/0.1"}


def dist_km(la1, lo1, la2, lo2):
    p1, p2 = np.radians(la1), np.radians(la2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(a))


def one(args):
    m, d = args
    f = OUT / f"{m}_{d}.json"
    if f.exists():
        return m, d, -1
    try:
        raw = json.loads(urllib.request.urlopen(urllib.request.Request(f"{BASE}/{m}_{d}.json", headers=UA), timeout=120).read())
    except Exception:
        return m, d, None
    keep = []
    for v in raw.values():
        if "ucar_atmosphericRetrieval" not in v:
            continue
        near = {k: float(dist_km(v["latitude"], v["longitude"], *c)) for k, c in CENTRES.items()}
        k = min(near, key=near.get)
        if near[k] <= RADIUS_KM:
            keep.append(dict(v, region=k, dist_km=near[k]))
    f.write_text(json.dumps(keep))
    return m, d, len(keep)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    days = [str(date(2025, 1, 1) + timedelta(days=k)) for k in range(365)]
    jobs = [(m, d) for m in MISSIONS for d in days]
    n_ok = n_keep = 0
    miss = []
    with ThreadPoolExecutor(8) as ex:
        for k, (m, d, n) in enumerate(ex.map(one, jobs)):
            if n is None:
                miss.append(f"{m}_{d}")
            elif n >= 0:
                n_ok += 1
                n_keep += n
            if k % 250 == 0:
                print(f"{k}/{len(jobs)} kept {n_keep}", flush=True)
    (OUT / "_missing.json").write_text(json.dumps(miss))
    print(f"done: {n_ok} files, {n_keep} occultations kept, {len(miss)} missing", flush=True)


if __name__ == "__main__":
    sys.exit(main())
