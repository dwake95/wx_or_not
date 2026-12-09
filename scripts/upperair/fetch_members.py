"""N-29: fetch member forecasts (pressure levels 1000-500 hPa, 2 m T and humidity, surface pressure)
at the four N-23 sounding sites, for the runs in docs/upperair/PREREG_N29.md.

Only the needed GRIB2 messages are downloaded (HTTP byte ranges from the NCEP .idx or the ECMWF
.index file); the nearest grid point to each site is kept as small JSON on the NAS:
  /mnt/nas/weather-data/upperair/cache/members/<member>/<run YYYYMMDDHH>_f<lead>.json
The GRIB data itself is not stored. Also records each file's Last-Modified time (for latency).
Usage: python scripts/upperair/fetch_members.py [member ...]
"""
from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_gfs_upperair import UA, extract, get  # noqa: E402

import urllib.request  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CACHE = Path("/mnt/nas/weather-data/upperair/cache/members")
RUN_DAYS = [datetime(2025, 7, 1, tzinfo=timezone.utc) + timedelta(days=2 * k) for k in range(92)]
LEADS = [12, 24, 48, 72]
PLEV = [1000, 975, 950, 925, 900, 875, 850, 825, 800, 775, 750, 725, 700, 675, 650, 625, 600, 575,
        550, 525, 500]
_lev = "|".join(str(v) for v in PLEV)
NCEP_PAT = [re.compile(rf":(TMP|RH|HGT):({_lev}) mb:"),
            re.compile(r":(TMP|RH|DPT):2 m above ground:\d+ hour fcst"),
            re.compile(r":PRES:surface:")]
ECMWF = "https://storage.googleapis.com/ecmwf-open-data"   # Google Cloud mirror (the AWS copy throttles)


def ncep_ranges(idx: str):
    lines = idx.strip().splitlines()
    offs = [int(l.split(":")[1]) for l in lines]
    out = []
    for i, l in enumerate(lines):
        if any(p.search(l) for p in NCEP_PAT):
            nxt = next((o for o in offs[i + 1:] if o > offs[i]), None)
            out.append((offs[i], "" if nxt is None else str(nxt - 1)))
    return _merge(out)


def ecmwf_ranges(index: str, pl_params, sfc_params):
    out = []
    for l in index.strip().splitlines():
        x = json.loads(l)
        if (x.get("levtype") == "pl" and x["param"] in pl_params and int(x["levelist"]) in PLEV) or \
                (x.get("levtype") == "sfc" and x["param"] in sfc_params):
            out.append((x["_offset"], str(x["_offset"] + x["_length"] - 1)))
    return _merge(sorted(out))


def _merge(rg):
    merged = []
    for s, e in rg:
        if merged and merged[-1][1] and int(merged[-1][1]) + 1 == s:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return merged


# member -> (run time for a 00 UTC run day, file lead for the nominal lead, url, kind)
def _gfs(d, L):
    return d, L, f"https://noaa-gfs-bdp-pds.s3.amazonaws.com/gfs.{d:%Y%m%d}/00/atmos/gfs.t00z.pgrb2.0p25.f{L:03d}"


def _gefs(d, L):
    return d, L, f"https://noaa-gefs-pds.s3.amazonaws.com/gefs.{d:%Y%m%d}/00/atmos/pgrb2ap5/geavg.t00z.pgrb2a.0p50.f{L:03d}"


def _nam(d, L):
    return d, L, f"https://noaa-nam-pds.s3.amazonaws.com/nam.{d:%Y%m%d}/nam.t00z.awphys{L:02d}.tm00.grib2"


def _rap(d, L):
    r = d - timedelta(hours=3)                    # 21 UTC the day before, extended run
    return r, L + 3, f"https://noaa-rap-pds.s3.amazonaws.com/rap.{r:%Y%m%d}/rap.t21z.awp130pgrbf{L + 3:02d}.grib2"


def _hrrr(d, L):
    return d, L, f"https://noaa-hrrr-bdp-pds.s3.amazonaws.com/hrrr.{d:%Y%m%d}/conus/hrrr.t00z.wrfprsf{L:02d}.grib2"


def _ifs(d, L):
    return d, L, f"{ECMWF}/{d:%Y%m%d}/00z/ifs/0p25/oper/{d:%Y%m%d}000000-{L}h-oper-fc.grib2"


def _aifs(d, L):
    return d, L, f"{ECMWF}/{d:%Y%m%d}/00z/aifs-single/0p25/oper/{d:%Y%m%d}000000-{L}h-oper-fc.grib2"


MEMBERS = {
    "gfs": dict(fn=_gfs, leads=LEADS, kind="ncep", workers=6),
    "gefs_mean": dict(fn=_gefs, leads=LEADS, kind="ncep", workers=6),
    "nam": dict(fn=_nam, leads=LEADS, kind="ncep", workers=6),
    "rap": dict(fn=_rap, leads=[12, 24, 48], kind="ncep", workers=6),
    "hrrr": dict(fn=_hrrr, leads=[12, 24, 48], kind="ncep", workers=4),
    "ifs": dict(fn=_ifs, leads=LEADS, kind="ecmwf", pl=("t", "q", "gh"), sfc=("2t", "2d", "sp"), workers=2),
    "aifs": dict(fn=_aifs, leads=LEADS, kind="ecmwf", pl=("t", "q", "z"), sfc=("2t", "2d", "sp"), workers=2),
}


def last_modified(u: str):
    try:
        r = urllib.request.urlopen(urllib.request.Request(u, method="HEAD", headers=UA), timeout=60)
        return parsedate_to_datetime(r.headers["Last-Modified"]).isoformat()
    except Exception:
        return None


def fetch_one(name, m, sites, d, L):
    run, fl, u = m["fn"](d, L)
    f = CACHE / name / f"{d:%Y%m%d%H}_f{L:03d}.json"
    if f.exists():
        return None
    for attempt in range(6):
        try:
            if m["kind"] == "ncep":
                rg = ncep_ranges(get(u + ".idx").decode())
            else:
                rg = ecmwf_ranges(get(u.replace(".grib2", ".index")).decode(), m["pl"], m["sfc"])
            with ThreadPoolExecutor(4) as ex:
                grib = b"".join(ex.map(lambda r_: get(u, f"{r_[0]}-{r_[1]}"), rg))
            vals = extract(grib, sites)
            break
        except Exception as e:
            if attempt == 5:
                return f"FAIL {name} {d:%Y%m%d} f{L:03d}: {str(e)[:120]}"
            time.sleep(10 * (attempt + 1))      # ECMWF's bucket throttles with 503
    vals["_meta"] = dict(member=name, run=run.isoformat(), file_lead_h=fl, nominal_lead_h=L, url=u,
                         last_modified=last_modified(u), n_ranges=len(rg), bytes=len(grib))
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(vals))
    return None


def main():
    sel = json.loads((ROOT / "docs/upperair/SITES_selected.json").read_text())["selected"]
    sites = {s["id"]: s for s in sel.values() if s}
    names = sys.argv[1:] or list(MEMBERS)
    fails = []
    for name in names:
        m = MEMBERS[name]
        jobs = [(d, L) for d in RUN_DAYS for L in m["leads"]]
        t0 = time.time()
        print(f"{name}: {len(jobs)} files", flush=True)
        with ThreadPoolExecutor(m["workers"]) as ex:
            for k, msg in enumerate(ex.map(lambda j: fetch_one(name, m, sites, *j), jobs)):
                if msg:
                    fails.append(msg)
                    print(msg, flush=True)
                if k % 50 == 0:
                    print(f"  {name} {k}/{len(jobs)} {time.time() - t0:.0f}s", flush=True)
        print(f"{name} done {time.time() - t0:.0f}s", flush=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    (CACHE / f"fetch_failures_{'_'.join(names)}.json").write_text(json.dumps(fails, indent=1))
    print(f"done, {len(fails)} failures", flush=True)


if __name__ == "__main__":
    main()
