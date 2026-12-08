#!/usr/bin/env python3
"""
D-2 site selection for the DOE hindcast. Reproducible; the rule is documented in
docs/hindcast/SITES.md and was fixed before any forecast was scored.

Topic 14 (line ratings), per region (5 regions from src/config/regions.py):
  candidates = IEM ASOS stations inside the region bounds, archive begun by 2024-01-01
  key        = distance to the nearest HIFLD transmission line >= 230 kV whose STATUS is
               not INACTIVE / UNDER CONSTRUCTION / PROPOSED ("NOT AVAILABLE" = unknown, kept)
  keep       = the 4 closest stations with distance <= 5 km, greedily enforcing
               >= 75 km between kept stations in the region  -> 20 sites

Topic 5 (wind/PV), per region:
  plants = EIA-860 2025 operable generators, technology "Onshore Wind Turbine" or
           "Solar Photovoltaic", summed to plant level, plant >= 100 MW
  for wind and for PV separately: take plants by descending capacity; the first
  whose nearest ASOS station is <= 30 km and not already a Topic 5 site is kept
  -> up to 2 sites per region (10 total). A region/technology with no qualifying
  plant is recorded as such, not filled from elsewhere.

Station completeness is checked later (fetch_obs.py); a station with < 90% of
hourly reports in the hindcast period is replaced by the next-ranked candidate,
and the replacement is logged.

Outputs: data/hindcast/sites.csv (committed, small) and docs/hindcast/SITES.md table.
Raw downloads go to /mnt/nas/weather-data/hindcast/raw/siting/.
"""
import json
import math
import sys
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("regions", REPO / "src/config/regions.py")
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
REGIONS = _mod.REGIONS  # load the file directly; avoids importing app settings

RAW = Path("/mnt/nas/weather-data/hindcast/raw/siting")
HIFLD = ("https://services1.arcgis.com/Hp6G80Pky0om7QvQ/arcgis/rest/services/"
         "Electric_Power_Transmission_Lines/FeatureServer/0/query")
EIA_ZIP = "https://www.eia.gov/electricity/data/eia860/xls/eia8602025.zip"
IEM_NET = "https://mesonet.agron.iastate.edu/geojson/network/{}_ASOS.geojson"
STATES = {
    "southern_ca": ["CA", "AZ", "NV"],
    "colorado": ["CO", "UT", "WY", "NE", "KS", "NM"],
    "great_lakes": ["IL", "IN", "MI", "OH", "WI", "MN", "IA", "PA", "NY"],
    "gulf_coast": ["TX", "LA", "MS", "AL", "FL"],
    "pacific_nw": ["WA", "OR", "ID"],
}
MIN_KV = 230
T14_PER_REGION, T14_MAX_KM, T14_SPACING_KM = 4, 5.0, 75.0
T5_MIN_MW, T5_MAX_KM = 100.0, 30.0
R_EARTH = 6371.0


def get(url, dest=None, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": "wx-hindcast/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if dest:
        Path(dest).write_bytes(data)
    return data


def in_bounds(lat, lon, b):
    return (lat >= b["lat_min"]) & (lat <= b["lat_max"]) & (lon >= b["lon_min"]) & (lon <= b["lon_max"])


def stations():
    rows = []
    for region, sts in STATES.items():
        for st in sts:
            f = RAW / f"iem_{st}_ASOS.geojson"
            if not f.exists():
                get(IEM_NET.format(st), f)
            for feat in json.loads(f.read_text())["features"]:
                p = feat["properties"]
                lon, lat = feat["geometry"]["coordinates"][:2]
                rows.append(dict(station=p["sid"], name=p.get("sname"), state=st,
                                 lat=lat, lon=lon, online=p.get("online", True),
                                 archive_begin=p.get("archive_begin")))
    df = pd.DataFrame(rows).drop_duplicates("station")
    # must have archive covering the hindcast period
    df["archive_begin"] = pd.to_datetime(df["archive_begin"], errors="coerce")
    return df[df["archive_begin"] <= "2024-01-01"]


def lines_for_region(region, b):
    """Return list of (N,2) lat/lon arrays for >=230 kV in-service lines in bbox (+0.2 deg)."""
    f = RAW / f"hifld_lines_{region}.json"
    if not f.exists():
        feats, offset = [], 0
        env = f"{b['lon_min']-0.2},{b['lat_min']-0.2},{b['lon_max']+0.2},{b['lat_max']+0.2}"
        while True:
            q = (f"{HIFLD}?where=VOLTAGE%3E%3D{MIN_KV}&geometry={env}"
                 "&geometryType=esriGeometryEnvelope&inSR=4326&spatialRel=esriSpatialRelIntersects"
                 "&outFields=ID,VOLTAGE,STATUS,OWNER&outSR=4326&geometryPrecision=5"
                 f"&resultOffset={offset}&resultRecordCount=2000&f=json")
            d = json.loads(get(q))
            feats += d.get("features", [])
            if not d.get("exceededTransferLimit"):
                break
            offset += 2000
        f.write_text(json.dumps(feats))
    feats = json.loads(f.read_text())
    segs = []
    for ft in feats:
        # HIFLD STATUS "NOT AVAILABLE" means unknown (most lines in CO / PNW); keep it.
        # Drop only lines explicitly not energised.
        if str(ft["attributes"].get("STATUS", "")).upper() in ("INACTIVE", "UNDER CONSTRUCTION", "PROPOSED"):
            continue
        for path in ft.get("geometry", {}).get("paths", []):
            a = np.asarray(path)[:, ::-1]  # -> lat, lon
            if len(a) >= 2:
                segs.append(a)
    return segs, len(feats)


def dist_to_lines_km(lat, lon, segs):
    """Min distance from point to polylines, local equirectangular projection."""
    best = np.inf
    k = math.cos(math.radians(lat))
    for s in segs:
        y = (s[:, 0] - lat) * math.pi / 180 * R_EARTH
        x = (s[:, 1] - lon) * math.pi / 180 * R_EARTH * k
        x0, y0, x1, y1 = x[:-1], y[:-1], x[1:], y[1:]
        dx, dy = x1 - x0, y1 - y0
        L2 = dx * dx + dy * dy
        t = np.clip(-(x0 * dx + y0 * dy) / np.where(L2 == 0, 1, L2), 0, 1)
        d = np.hypot(x0 + t * dx, y0 + t * dy)
        best = min(best, float(d.min()))
    return best


def gc_km(lat1, lon1, lat2, lon2):
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dl = np.radians(lon2 - lon1)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * R_EARTH * np.arcsin(np.sqrt(a))


def eia_plants():
    z = RAW / "eia8602025.zip"
    if not z.exists():
        get(EIA_ZIP, z, timeout=300)
    with zipfile.ZipFile(z) as zf:
        plant = pd.read_excel(zf.open("2___Plant_Y2025.xlsx"), skiprows=1)
        gen = pd.read_excel(zf.open("3_1_Generator_Y2025.xlsx"), sheet_name="Operable", skiprows=1)
    gen = gen[gen["Technology"].isin(["Onshore Wind Turbine", "Solar Photovoltaic"])]
    gen = gen.assign(tech=np.where(gen["Technology"] == "Solar Photovoltaic", "pv", "wind"))
    cap = (gen.groupby(["Plant Code", "tech"])["Nameplate Capacity (MW)"].sum()
           .reset_index().rename(columns={"Nameplate Capacity (MW)": "mw"}))
    p = plant[["Plant Code", "Plant Name", "State", "Latitude", "Longitude"]]
    out = cap.merge(p, on="Plant Code")
    return out[out["mw"] >= T5_MIN_MW]


def failed_stations():
    """Stations that failed the 90% completeness test in fetch_obs.py (if it has run)."""
    f = REPO / "data/hindcast/obs_completeness.csv"
    if not f.exists():
        return {}
    c = pd.read_csv(f)
    c = c[c.t2m_completeness < 0.90]
    return dict(zip(c.station, c.t2m_completeness))


def main():
    RAW.mkdir(parents=True, exist_ok=True)
    st = stations()
    failed = failed_stations()
    st = st[~st.station.isin(failed)]
    plants = eia_plants()
    rows, notes = [], []
    for region, cfg in REGIONS.items():
        b = cfg["bounds"]
        cand = st[in_bounds(st.lat, st.lon, b)].copy()
        segs, nfeat = lines_for_region(region, b)
        cand["line_km"] = [dist_to_lines_km(a, o, segs) for a, o in zip(cand.lat, cand.lon)]
        cand = cand.sort_values("line_km")
        kept = []
        for _, c in cand.iterrows():
            if c.line_km > T14_MAX_KM or len(kept) == T14_PER_REGION:
                break
            if all(gc_km(c.lat, c.lon, k.lat, k.lon) >= T14_SPACING_KM for k in kept):
                kept.append(c)
        for rank, c in enumerate(kept, 1):
            rows.append(dict(topic="T14", region=region, station=c.station, name=c["name"],
                             lat=c.lat, lon=c.lon, rank=rank, line_km=round(c.line_km, 2),
                             plant=None, plant_mw=None, plant_km=None))
        notes.append(f"{region}: {len(cand)} ASOS candidates, {nfeat} line features >= {MIN_KV} kV, "
                     f"{len(kept)} T14 sites kept")
        # Topic 5
        pr = plants[in_bounds(plants.Latitude, plants.Longitude, b)]
        t5_used = set()
        for tech in ("wind", "pv"):
            got = False
            for _, p in pr[pr.tech == tech].sort_values("mw", ascending=False).iterrows():
                d = gc_km(p.Latitude, p.Longitude, cand.lat.values, cand.lon.values)
                order = np.argsort(d)
                for i in order:
                    if d[i] > T5_MAX_KM:
                        break
                    s = cand.iloc[i]
                    if s.station in t5_used:
                        continue
                    t5_used.add(s.station)
                    rows.append(dict(topic=f"T5_{tech}", region=region, station=s.station,
                                     name=s["name"], lat=s.lat, lon=s.lon, rank=1,
                                     line_km=round(s.line_km, 2), plant=p["Plant Name"],
                                     plant_mw=round(p.mw, 1), plant_km=round(float(d[i]), 1)))
                    got = True
                    break
                if got:
                    break
            if not got:
                notes.append(f"{region}: no {tech} plant >= {T5_MIN_MW:.0f} MW with ASOS <= {T5_MAX_KM:.0f} km")
    out = pd.DataFrame(rows)
    dest = REPO / "data" / "hindcast"
    dest.mkdir(parents=True, exist_ok=True)
    out.to_csv(dest / "sites.csv", index=False)
    write_md(out, notes, failed)
    print("\n".join(notes))
    print(out.to_string(index=False))


def write_md(d, notes, failed):
    def tbl(x, cols):
        h = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
        return h + "".join("| " + " | ".join("" if pd.isna(r[c]) else str(r[c]) for c in cols) + " |\n"
                           for _, r in x.iterrows())
    t14, t5 = d[d.topic == "T14"], d[d.topic != "T14"]
    fl = "\n".join(f"- {k}: {v:.3f} of expected hourly reports with a temperature" for k, v in sorted(failed.items())) or "(none)"
    md = f"""# Hindcast sites (Task D-2)

Selected **2026-12-04, before any forecast was scored**, by `scripts/hindcast/select_sites.py`
(generated file; edit the script, not this page). Output: `data/hindcast/sites.csv`.

## Selection rule

**Topic 14 (line ratings): 4 sites per region, 20 total.**
- **Candidates:** IEM ASOS-network stations inside the region bounds (`src/config/regions.py`),
  with archive start ≤ 2024-01-01, that pass the completeness test below.
- **Line layer:** HIFLD Electric Power Transmission Lines (ArcGIS layer
  `services1.arcgis.com/Hp6G80Pky0om7QvQ/.../Electric_Power_Transmission_Lines`, last edited 2023-09),
  voltage ≥ {MIN_KV} kV.
  - Lines with STATUS INACTIVE / UNDER CONSTRUCTION / PROPOSED are dropped.
  - "NOT AVAILABLE" (unknown; 96% of Colorado lines, 81% of Pacific NW lines) is kept.
  - A first run that kept only "IN SERVICE" lines left Colorado with no candidates within 5 km.
    That filter was changed before any data was scored.
- **Selection:** ascending distance to the nearest line; must be ≤ {T14_MAX_KM:.0f} km;
  at least {T14_SPACING_KM:.0f} km between kept sites in the same region.

**Topic 5 (wind/PV): up to 1 wind + 1 PV site per region.**
- **Plants:** EIA-860 2025 (final, released 2026-09) operable generators.
  - Technology "Onshore Wind Turbine" or "Solar Photovoltaic", summed per plant, ≥ {T5_MIN_MW:.0f} MW.
- **Selection:** plants in descending capacity order; take the first whose nearest passing ASOS
  station is ≤ {T5_MAX_KM:.0f} km away and not already used for Topic 5 in that region.
- A region with no qualifying plant is left empty.

**Completeness:**
- A station with < 90% of expected hourly reports carrying a temperature
  (2024-04-01 → 2026-11-30, counted before QC, `scripts/hindcast/fetch_obs.py`) is excluded.
- The rule is then re-applied, which promotes the next-ranked station.
- This repeats until every selected station passes.

## Topic 14 sites ({len(t14)})
{tbl(t14, ["region", "station", "name", "lat", "lon", "line_km"])}
## Topic 5 sites ({len(t5)})
{tbl(t5, ["topic", "region", "station", "name", "plant", "plant_mw", "plant_km"])}
## Selection notes
{chr(10).join("- " + n for n in notes)}

## Stations excluded by the completeness test (replaced by re-applying the rule)
{fl}
"""
    (REPO / "docs/hindcast/SITES.md").write_text(md)


if __name__ == "__main__":
    main()
