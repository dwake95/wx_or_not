"""N-23-full: NUCAPS EDR retrievals near the upper-air sites, NOAA-20 (j01) and NOAA-21 (j02).

Source: s3://noaa-nesdis-n20-pds/NUCAPS-EDR/ and s3://noaa-nesdis-n21-pds/NUCAPS-EDR/ (granules of 32 s,
~3.7 MB). The buckets are a ROLLING archive: on 2026-12-11 they held 2026-09-11 onward only (no 2025),
and the oldest day is deleted as a new one arrives. Run this early and often.

A full day is ~2,700 granules (~10 GB) per satellite, so granules are selected by orbit geometry:
for each site and pass (ascending ~13:30, descending ~01:30 local solar time) one probe granule near
the expected time gives the sub-satellite latitude phi0 and direction; with sin(phi) = sin(i) sin(u)
(i = 98.74 deg, period 101.44 min) the time the track crosses the site latitude follows, and only
granules within -2.5/+2 min of each predicted crossing are downloaded. Every field-of-regard within
500 km of a site is kept with its quality fields; screening (quality flag, clear sky) is applied at
scoring time under the pre-registered rule, not here.

Kept: /mnt/nas/weather-data/upperair/raw/nucaps/<sat>_<YYYYMMDD>.npz (+ _log.json)
Usage: python scripts/upperair/fetch_nucaps.py [--days=YYYYMMDD:YYYYMMDD]
"""
from __future__ import annotations

import json
import re
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import netCDF4
import numpy as np

OUT = Path("/mnt/nas/weather-data/upperair/raw/nucaps")
SATS = {"j01": "noaa-nesdis-n20-pds", "j02": "noaa-nesdis-n21-pds"}
CENTRES = {"box": (33.0, -118.5), "NKX": (32.85, -117.12), "OAK": (37.73, -122.22), "LIX": (30.34, -89.83),
           "MHX": (34.78, -76.88)}
RADIUS_KM = 500.0
INC = np.radians(98.74)
PERIOD_MIN = 101.44
UA = {"User-Agent": "wx-or-not-research/0.1"}
FIELDS = ["Time", "Latitude", "Longitude", "Quality_Flag", "Ascending_Descending", "Surface_Pressure", "Topography",
          "Land_Fraction", "View_Angle", "Solar_Zenith", "Cloud_Top_Fraction", "Cloud_Top_Pressure", "Temperature",
          "H2O_MR", "Pressure"]
FNAME = re.compile(r"_s(\d{14})\d_e")


def http(u: str, tries: int = 4) -> bytes:
    for k in range(tries):
        try:
            return urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=120).read()
        except Exception:
            if k == tries - 1:
                raise
    return b""


def day_keys(sat: str, d: datetime) -> list[tuple[datetime, str]]:
    b = SATS[sat]
    pre = f"NUCAPS-EDR/{d:%Y/%m/%d}/"
    keys, tok = [], None
    while True:
        u = f"https://{b}.s3.amazonaws.com/?list-type=2&prefix={pre}" + (f"&continuation-token={urllib.request.quote(tok)}" if tok else "")
        t = http(u).decode()
        keys += re.findall(r"<Key>([^<]*)</Key>", t)
        m = re.search(r"<NextContinuationToken>([^<]*)</NextContinuationToken>", t)
        if not m:
            break
        tok = m.group(1)
    out = []
    for k in keys:
        m = FNAME.search(k)
        if m:
            out.append((datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc), k))
    return sorted(out)


_NC_LOCK = threading.Lock()          # netCDF-C is not thread-safe: download in parallel, parse one at a time


def read(sat: str, key: str) -> dict:
    raw = http(f"https://{SATS[sat]}.s3.amazonaws.com/{key}")
    with _NC_LOCK, netCDF4.Dataset("mem", memory=raw) as d:
        return {f: np.array(d[f][:]) for f in FIELDS if f in d.variables}


def dist_km(la1, lo1, la2, lo2):
    p1, p2 = np.radians(la1), np.radians(la2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def nadir(g: dict) -> tuple[float, bool]:
    """Sub-satellite latitude (mean of the two central FORs of each scan) and direction."""
    la = g["Latitude"].reshape(4, 30)
    mid = la[:, 14:16].mean(axis=1)
    return float(mid.mean()), bool(mid[-1] > mid[0])


def crossings(t0: datetime, phi0: float, asc: bool, phi_c: float) -> list[datetime]:
    u0 = np.degrees(np.arcsin(np.clip(np.sin(np.radians(phi0)) / np.sin(INC), -1, 1)))
    u0 = u0 if asc else 180.0 - u0
    out = []
    for want_asc in (True, False):
        uc = np.degrees(np.arcsin(np.clip(np.sin(np.radians(phi_c)) / np.sin(INC), -1, 1)))
        uc = uc if want_asc else 180.0 - uc
        # NB: for a retrograde (i > 90 deg) orbit sin(u) still gives latitude; direction from du/dt > 0
        dt = ((uc - u0) % 360.0) / 360.0 * PERIOD_MIN
        for k in (-2, -1, 0, 1):
            out.append(t0 + timedelta(minutes=dt + k * PERIOD_MIN))
    return out


def one_day(sat: str, d: datetime) -> dict:
    f = OUT / f"{sat}_{d:%Y%m%d}.npz"
    if f.exists():
        return {"day": f"{d:%Y%m%d}", "sat": sat, "status": "cached"}
    gl = day_keys(sat, d)
    if not gl:
        return {"day": f"{d:%Y%m%d}", "sat": sat, "status": "no granules"}
    times = np.array([t.timestamp() for t, _ in gl])
    cache: dict[str, dict] = {}

    def get(i):
        k = gl[i][1]
        if k not in cache:
            cache[k] = read(sat, k)
        return cache[k]

    log = {"day": f"{d:%Y%m%d}", "sat": sat, "n_granules_day": len(gl), "passes": []}
    want: set[int] = set()
    for name, (la, lo) in CENTRES.items():
        for lst in (13.5, 1.5):                                   # ascending / descending local solar time
            tc = d + timedelta(hours=(lst - lo / 15.0) % 24)
            i0 = int(np.argmin(np.abs(times - tc.timestamp())))
            if abs(times[i0] - tc.timestamp()) > 3600:
                log["passes"].append(dict(site=name, lst=lst, status="no probe granule"))
                continue
            g = get(i0)
            phi0, asc = nadir(g)
            for tx in crossings(gl[i0][0], phi0, asc, la):
                if abs((tx - tc).total_seconds()) > 75 * 60:
                    continue
                sel = np.where((times >= tx.timestamp() - 150) & (times <= tx.timestamp() + 120))[0]
                want.update(int(s) for s in sel)
                log["passes"].append(dict(site=name, lst=lst, crossing=f"{tx:%H:%M:%S}", n=len(sel)))
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(get, sorted(want)))
    keep: dict[str, list] = {k: [] for k in FIELDS + ["site", "dist_km", "granule"]}
    for i in sorted(want):
        g = cache[gl[i][1]]
        D = np.stack([dist_km(g["Latitude"], g["Longitude"], la, lo) for la, lo in CENTRES.values()])
        near = D.min(axis=0) <= RADIUS_KM
        for j in np.where(near)[0]:
            for fld in FIELDS:
                if fld in g:
                    v = g[fld]
                    keep[fld].append(v if fld == "Pressure" and v.ndim == 1 else v[j])
            keep["site"].append(list(CENTRES)[int(np.argmin(D[:, j]))])
            keep["dist_km"].append(float(D[:, j].min()))
            keep["granule"].append(gl[i][1].rsplit("/", 1)[1])
    n = len(keep["site"])
    log.update(status="ok", n_granules_fetched=len(cache), n_fors=n)
    np.savez_compressed(f, **{k: np.array(v) for k, v in keep.items() if len(v)})
    return log


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    arg = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--days=")), None)
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if arg:
        a, b = (datetime.strptime(x, "%Y%m%d").replace(tzinfo=timezone.utc) for x in arg.split(":"))
    else:
        a, b = datetime(2026, 9, 11, tzinfo=timezone.utc), today - timedelta(days=1)
    days = [a + timedelta(days=k) for k in range((b - a).days + 1)]
    logf = OUT / "_log.json"
    logs = json.loads(logf.read_text()) if logf.exists() else []
    for d in days:                                           # oldest first: those are deleted first
        for sat in SATS:
            try:
                r = one_day(sat, d)
            except Exception as e:  # reported, not hidden
                r = {"day": f"{d:%Y%m%d}", "sat": sat, "status": f"error {e}"}
            if r.get("status") != "cached":
                logs.append(r)
                logf.write_text(json.dumps(logs))
            print(json.dumps({k: r.get(k) for k in ("day", "sat", "status", "n_granules_day", "n_granules_fetched", "n_fors")}), flush=True)


if __name__ == "__main__":
    main()
