"""N-23-full: GFS 0.25 deg pressure-level and surface fields on regional boxes around the upper-air
sites, for matching to GNSS RO (tangent-point track) and NUCAPS footprints.

Same byte-range method, messages and levels as fetch_gfs_upperair.py (N-23-min); the difference is that a
box of +/-5 deg lat, +/-6 deg lon around each site is kept instead of the nearest grid point.
  RO set:     the N-23-min runs (2025, 00 UTC every 5 days) and leads 0-120 h.
  NUCAPS set: 2026-09-12 to 2026-12-10, 00 UTC every 3 days; leads valid at 06, 09, 18 and 21 UTC to
              117 h (NUCAPS overpasses fall at ~06-10 and ~18-22 UTC at these sites).
Kept: /mnt/nas/weather-data/upperair/cache/gfs_regions/<YYYYMMDDHH>_f<LLL>.npz
Usage: python scripts/upperair/fetch_gfs_regions.py [--set=ro|nucaps|all]
"""
from __future__ import annotations

import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_gfs_upperair as g  # noqa: E402  (url, get, ranges, PATTERNS, LEVELS, RUNS, LEADS)

CACHE = Path("/mnt/nas/weather-data/upperair/cache/gfs_regions")
BOXES = {"west": (28.0, 42.75, -128.0, -112.0),       # box, NKX, OAK (+/-5 deg around each, merged)
         "LIX": (25.25, 35.5, -96.0, -83.75),
         "MHX": (29.75, 39.75, -83.0, -70.75)}
RUNS_NUCAPS = [datetime(2026, 9, 12, tzinfo=timezone.utc) + timedelta(days=3 * k) for k in range(30)]
LEADS_NUCAPS = sorted(h + 24 * k for k in range(5) for h in (6, 9, 18, 21))


def jobs(which: str):
    out = []
    if which in ("ro", "all"):
        out += [(r, h) for r in g.RUNS for h in g.LEADS]
    if which in ("nucaps", "all"):
        out += [(r, h) for r in RUNS_NUCAPS for h in LEADS_NUCAPS]
    return [(r, h) for r, h in out if not (CACHE / f"{r:%Y%m%d%H}_f{h:03d}.npz").exists()]


def extract(grib: bytes) -> dict:
    import eccodes
    res, sl = {}, None
    with tempfile.TemporaryFile() as fh:
        fh.write(grib)
        fh.seek(0)
        while (h := eccodes.codes_grib_new_from_file(fh)) is not None:
            if sl is None:
                ni, nj = eccodes.codes_get(h, "Ni"), eccodes.codes_get(h, "Nj")
                lat = eccodes.codes_get_array(h, "latitudes").reshape(nj, ni)[:, 0]
                lon = ((eccodes.codes_get_array(h, "longitudes").reshape(nj, ni)[0] + 180) % 360) - 180
                sl = {}
                for b, (la0, la1, lo0, lo1) in BOXES.items():
                    ii = np.where((lat >= la0) & (lat <= la1))[0]
                    jj = np.where((lon >= lo0) & (lon <= lo1))[0]
                    sl[b] = (ii, jj)
                    res[f"{b}/lat"] = lat[ii].astype(np.float32)
                    res[f"{b}/lon"] = lon[jj].astype(np.float32)
            key = f"{eccodes.codes_get(h, 'shortName')}:{eccodes.codes_get(h, 'typeOfLevel')}:{eccodes.codes_get(h, 'level')}"
            v = eccodes.codes_get_values(h).reshape(nj, ni)
            for b, (ii, jj) in sl.items():
                res[f"{b}/{key}"] = v[np.ix_(ii, jj)].astype(np.float32)
            eccodes.codes_release(h)
    return res


def one(job):
    r, h = job
    u = g.url(r, h)
    try:
        rg = g.ranges(g.get(u + ".idx").decode())
        with ThreadPoolExecutor(6) as ex2:
            grib = b"".join(ex2.map(lambda r_: g.get(u, f"{r_[0]}-{r_[1]}"), rg))
        res = extract(grib)
    except Exception as e:  # reported, not hidden
        return f"FAIL {r:%Y%m%d%H} f{h:03d}: {e}"
    np.savez_compressed(CACHE / f"{r:%Y%m%d%H}_f{h:03d}.npz", **res)
    return None


def main():
    which = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--set=")), "all")
    CACHE.mkdir(parents=True, exist_ok=True)
    todo = jobs(which)
    print(f"{len(todo)} to fetch", flush=True)
    fails = []
    # eccodes decoding runs in the worker threads; GRIB decoding through separate handles is safe, but the
    # pool is kept small so the NAS and the other session's collectors are not swamped.
    with ThreadPoolExecutor(4) as ex:
        for k, msg in enumerate(ex.map(one, todo)):
            if msg:
                fails.append(msg)
                print(msg, flush=True)
            if k % 25 == 0:
                print(f"{k}/{len(todo)}", flush=True)
    (CACHE / f"fetch_failures_{which}.txt").write_text("\n".join(fails))
    print(f"done, {len(fails)} failures", flush=True)


if __name__ == "__main__":
    main()
