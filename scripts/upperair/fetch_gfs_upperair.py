"""N-23-min: fetch GFS 0.25 deg pressure-level and surface values at the upper-air sites.

Downloads only the needed GRIB2 messages (HTTP byte ranges from the .idx file) from NOAA's
AWS Open Data bucket, extracts the nearest grid point for each site, and caches small JSON
files on the NAS. The GRIB data itself is not stored.
Usage: python scripts/upperair/fetch_gfs_upperair.py
"""
from __future__ import annotations

import json
import re
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
CACHE = Path("/mnt/nas/weather-data/upperair/cache/gfs_points")
BUCKET = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
LEVELS = [1000, 975, 950, 925, 900, 850, 800, 750, 700, 650, 600, 550, 500, 450, 400, 350, 300]
RUNS = [datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(days=5 * k) for k in range(73)]
LEADS = [0, 12, 24, 36, 48, 60, 72, 96, 120]
_lev = "|".join(str(v) for v in LEVELS)
PATTERNS = [re.compile(rf":(TMP|RH|HGT):({_lev}) mb:"),
            re.compile(r":(TMP|DPT):2 m above ground:"),
            re.compile(r":(PRES|HGT):surface:")]
UA = {"User-Agent": "wx-or-not-research/0.1"}


def url(run: datetime, lead: int) -> str:
    return f"{BUCKET}/gfs.{run:%Y%m%d}/{run:%H}/atmos/gfs.t{run:%H}z.pgrb2.0p25.f{lead:03d}"


def get(u: str, rng: str | None = None, tries: int = 5) -> bytes:
    for k in range(tries):
        try:
            h = dict(UA, **({"Range": f"bytes={rng}"} if rng else {}))
            return urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=120).read()
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(2 * (k + 1))


def ranges(idx: str) -> list[tuple[int, str]]:
    lines = idx.strip().splitlines()
    offs = [int(l.split(":")[1]) for l in lines]
    out = []
    for i, l in enumerate(lines):
        if any(p.search(l) for p in PATTERNS):
            nxt = next((o for o in offs[i + 1:] if o > offs[i]), None)
            r = (offs[i], "" if nxt is None else str(nxt - 1))
            if not out or out[-1][0] != r[0]:
                out.append(r)
    merged = []
    for s, e in out:
        if merged and merged[-1][1] and int(merged[-1][1]) + 1 == s:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged


def nearest_indices(h, sites) -> dict:
    import eccodes
    lat = eccodes.codes_get_array(h, "latitudes")
    lon = ((eccodes.codes_get_array(h, "longitudes") + 180) % 360) - 180
    out = {}
    for sid, s in sites.items():
        d2 = (lat - s["lat"]) ** 2 + ((lon - s["lon"]) * np.cos(np.radians(s["lat"]))) ** 2
        i = int(np.argmin(d2))
        out[sid] = (i, float(lat[i]), float(lon[i]))
    return out


def extract(grib: bytes, sites: dict) -> dict:
    import eccodes
    res = {sid: {} for sid in sites}
    with tempfile.TemporaryFile() as fh:
        fh.write(grib)
        fh.seek(0)
        idx = None
        while (h := eccodes.codes_grib_new_from_file(fh)) is not None:
            if idx is None:
                idx = nearest_indices(h, sites)
                for sid, (_, la, lo) in idx.items():
                    res[sid]["_grid"] = [la, lo]
            sn = eccodes.codes_get(h, "shortName")
            tl = eccodes.codes_get(h, "typeOfLevel")
            lv = eccodes.codes_get(h, "level")
            v = eccodes.codes_get_values(h)
            key = f"{sn}:{tl}:{lv}"
            for sid, (i, _, _) in idx.items():
                res[sid][key] = float(v[i])
            eccodes.codes_release(h)
    return res


def main():
    sel = json.loads((ROOT / "docs/upperair/SITES_selected.json").read_text())["selected"]
    sites = {s["id"]: s for s in sel.values() if s}
    CACHE.mkdir(parents=True, exist_ok=True)
    jobs = [(r, h) for r in RUNS for h in LEADS
            if not (CACHE / f"{r:%Y%m%d%H}_f{h:03d}.json").exists()]
    print(f"{len(RUNS) * len(LEADS) - len(jobs)} cached, {len(jobs)} to fetch", flush=True)

    def one(job):
        r, h = job
        u = url(r, h)
        try:
            rg = ranges(get(u + ".idx").decode())
            with ThreadPoolExecutor(6) as ex2:       # byte ranges in parallel
                grib = b"".join(ex2.map(lambda r_: get(u, f"{r_[0]}-{r_[1]}"), rg))
            vals = extract(grib, sites)
        except Exception as e:  # reported, not hidden
            return f"FAIL {r:%Y%m%d%H} f{h:03d}: {e}"
        (CACHE / f"{r:%Y%m%d%H}_f{h:03d}.json").write_text(json.dumps(vals))
        return None

    fails = []
    with ThreadPoolExecutor(8) as ex:
        for k, msg in enumerate(ex.map(one, jobs)):
            if msg:
                fails.append(msg)
                print(msg, flush=True)
            if k % 25 == 0:
                print(f"{k}/{len(jobs)}", flush=True)
    (CACHE / "fetch_failures.json").write_text(json.dumps(fails, indent=1))
    print(f"done fetch, {len(fails)} failures", flush=True)


if __name__ == "__main__":
    main()
