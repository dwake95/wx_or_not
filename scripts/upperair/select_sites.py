"""N-23-min: apply the pre-registered site rule in docs/upperair/SITES.md.
Downloads IGRA v2 period-of-record files for candidates to the NAS (raw), counts qualifying
2025 soundings, and writes docs/upperair/SITES_selected.json.
"""
from __future__ import annotations

import io
import json
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import shapefile

NAS = Path("/mnt/nas/weather-data/upperair/raw/igra")
COAST_ZIP = Path("/mnt/nas/weather-data/hindcast/raw/siting/ne_10m_coastline.zip")  # read only
ROOT = Path(__file__).resolve().parents[2]
URL = "https://www.ncei.noaa.gov/data/integrated-global-radiosonde-archive/access/data-por/{}-data.txt.zip"


def coast_km_fn():
    with zipfile.ZipFile(COAST_ZIP) as z:
        rd = shapefile.Reader(shp=io.BytesIO(z.read("ne_10m_coastline.shp")),
                              shx=io.BytesIO(z.read("ne_10m_coastline.shx")),
                              dbf=io.BytesIO(z.read("ne_10m_coastline.dbf")))
        pts = np.radians(np.array([p for s in rd.shapes() for p in s.points]))

    def f(lat, lon):
        p1, l1 = np.radians(lat), np.radians(lon)
        a = (np.sin((pts[:, 1] - p1) / 2) ** 2
             + np.cos(p1) * np.cos(pts[:, 1]) * np.sin((pts[:, 0] - l1) / 2) ** 2)
        return float(6371.0 * 2 * np.arcsin(np.sqrt(a.min())))
    return f


def stations():
    out = []
    for line in (NAS / "igra2-station-list.txt").read_text().splitlines():
        parts = line.split()
        try:
            sid, lat, lon, last = parts[0], float(parts[1]), float(parts[2]), int(parts[-2])
        except (ValueError, IndexError):
            continue                      # malformed or blank coordinates in the list
        if sid.startswith("USM") and 24 <= lat <= 49 and -125 <= lon <= -66 and last >= 2026:
            out.append(dict(id=sid, lat=lat, lon=lon, name=line[41:71].strip()))
    return out


def region(lon, lat):
    if lon < -115:
        return "pacific"
    if -98 < lon < -81.5 and lat < 31:
        return "gulf"
    return "atlantic" if lon >= -81.5 else None


def count_2025(sid: str) -> int:
    f = NAS / f"{sid}-data.txt.zip"
    if not f.exists():
        urllib.request.urlretrieve(URL.format(sid), f)
    n, cur_ok, nlev = 0, False, 0
    with zipfile.ZipFile(f) as z:
        for line in io.TextIOWrapper(z.open(z.namelist()[0]), encoding="ascii"):
            if line[0] == "#":
                if cur_ok and nlev >= 5:
                    n += 1
                y, hr = int(line[13:17]), int(line[24:26])
                rt = line[27:31].strip()
                cur_ok = y == 2025 and hr in (0, 12, 23, 11, 1, 13)
                nlev = 0
                continue
            if cur_ok:
                p, t = int(line[9:15]), int(line[22:27])
                if p >= 30000 and t > -8888:
                    nlev += 1
    if cur_ok and nlev >= 5:
        n += 1
    return n


def main():
    ck = coast_km_fn()
    cands = []
    for s in stations():
        s["coast_km"] = round(ck(s["lat"], s["lon"]), 1)
        s["region"] = "nkx" if s["id"] == "USM00072293" else region(s["lon"], s["lat"])
        if s["coast_km"] <= 25 and s["region"]:
            cands.append(s)
    for s in cands:
        s["n2025"] = count_2025(s["id"])
        print(s, flush=True)
    sel = {"nkx": next(s for s in cands if s["id"] == "USM00072293")}
    for reg in ("pacific", "gulf", "atlantic"):
        ok = [s for s in cands if s["region"] == reg and s["n2025"] >= 500]
        sel[reg] = sorted(ok, key=lambda s: (-s["n2025"], s["coast_km"]))[0] if ok else None
    (ROOT / "docs/upperair/SITES_selected.json").write_text(
        json.dumps(dict(candidates=cands, selected=sel), indent=1))
    print(json.dumps(sel, indent=1))


if __name__ == "__main__":
    main()
