#!/usr/bin/env python3
"""D-6: export input-error statistics for the Navy EO/IR track (summary statistics only).

Reads forecast-minus-observation errors from the verification lattice in weather_dev
(lattice_cases x lattice_scores; error = forecast - observed, units from lattice_variables),
groups them by variable x model x lead-time bin x site type, and writes

    exports/input_error/input_error_stats_v1.json   (stats + correlations + provenance)
    exports/input_error/input_error_stats_v1.csv    (stats table)
    exports/input_error/README.md                   (field definitions, coverage, gaps)

Site type: NDBC buoys -> coastal_buoy; land stations within COAST_KM of the Natural Earth
1:10m ocean coastline (Great Lakes shores are not ocean) -> coastal_land; others -> inland.
Raw pulls are cached on the NAS (EXPORT_CACHE), never on local disk.
Rerun: .venv-hindcast/bin/python scripts/hindcast/export_input_error.py [--refresh]
"""
import io
import json
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "exports/input_error"
NAS = Path("/mnt/nas/weather-data/hindcast")
EXPORT_CACHE = NAS / "exports/input_error_raw"
COAST_ZIP = NAS / "raw/siting/ne_10m_coastline.zip"
ENV = Path.home() / "projects/weather-model-selector/.env"
COAST_KM = 25.0
VARS = ["temperature_2m", "dewpoint_2m", "wind_speed_10m", "cloud_cover", "relative_humidity_2m",
        "visibility"]
CORR_VARS = ["temperature_2m", "dewpoint_2m", "wind_speed_10m", "cloud_cover"]
LEAD_BINS = [(0, 6), (7, 24), (25, 48), (49, 72), (73, 120), (121, 168), (169, 240), (241, 360)]
MIN_N = 200          # groups with fewer errors are reported with n but no statistics


def db_url():
    for line in ENV.read_text().splitlines():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("DATABASE_URL not found in weather-model-selector/.env")


def psql_copy(sql):
    cmd = ["psql", db_url(), "-v", "ON_ERROR_STOP=1", "-c", "set statement_timeout=0",
           "-c", f"\\copy ({sql}) to stdout with csv header"]
    r = subprocess.run(cmd, capture_output=True, text=True, check=True)
    txt = r.stdout.split("\n", 1)[1] if r.stdout.startswith("SET") else r.stdout
    return pd.read_csv(io.StringIO(txt))


def coast_points():
    import shapefile  # pyshp
    z = zipfile.ZipFile(COAST_ZIP)
    rd = shapefile.Reader(shp=io.BytesIO(z.read("ne_10m_coastline.shp")),
                          shx=io.BytesIO(z.read("ne_10m_coastline.shx")),
                          dbf=io.BytesIO(z.read("ne_10m_coastline.dbf")))
    p = np.vstack([np.array(s.points) for s in rd.shapes()])
    return p[(p[:, 0] > -135) & (p[:, 0] < -60) & (p[:, 1] > 15) & (p[:, 1] < 60)]


def site_types():
    st = psql_copy("select station_id, obs_type, lat, lon from lattice_stations")
    cp = coast_points()
    la0, lo0 = np.radians(cp[:, 1]), np.radians(cp[:, 0])
    d = []
    for _, s in st.iterrows():
        la, lo = np.radians(s.lat), np.radians(s.lon)
        h = np.sin((la0 - la) / 2) ** 2 + np.cos(la) * np.cos(la0) * np.sin((lo0 - lo) / 2) ** 2
        d.append(float((6371 * 2 * np.arcsin(np.sqrt(h))).min()))
    st["coast_km"] = np.round(d, 1)
    st["site_type"] = np.where(st.obs_type == "NDBC", "coastal_buoy",
                               np.where(st.coast_km <= COAST_KM, "coastal_land", "inland"))
    return st


def pull(var, refresh):
    f = EXPORT_CACHE / f"{var}.parquet"
    if f.exists() and not refresh:
        return pd.read_parquet(f)
    EXPORT_CACHE.mkdir(parents=True, exist_ok=True)
    df = psql_copy("select c.station_id, c.valid_time, c.lead_time_hours as lead_h, c.source, "
                   "s.model_name as model, s.error from lattice_cases c join lattice_scores s "
                   f"using (case_id) where c.canon_variable = '{var}'")
    df["valid_time"] = pd.to_datetime(df.valid_time, utc=True)
    for c in ("station_id", "source", "model"):
        df[c] = df[c].astype("category")
    df["lead_h"] = df.lead_h.astype("int16")
    df["error"] = df.error.astype("float32")
    df.to_parquet(f, index=False)
    return df


def lead_bin(h):
    out = pd.Series(pd.NA, index=h.index, dtype="object")
    for lo, hi in LEAD_BINS:
        out[(h >= lo) & (h <= hi)] = f"{lo}-{hi}h"
    return out


STAT_COLS = ["n", "bias", "std", "p05", "p50", "p95", "skew"]


def stats(e):
    e = np.asarray(e, np.float64)
    n = e.size
    if n < MIN_N:
        return dict(n=n)
    m, s = e.mean(), e.std(ddof=1)
    return dict(n=n, bias=m, std=s, p05=np.percentile(e, 5), p50=np.percentile(e, 50),
                p95=np.percentile(e, 95), skew=float(((e - m) ** 3).mean() / s ** 3))


def main():
    refresh = "--refresh" in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    st = site_types()
    stype = dict(zip(st.station_id, st.site_type))
    units = psql_copy("select canon_variable, unit from lattice_variables").set_index(
        "canon_variable").unit.to_dict()
    rows, keep, span = [], {}, {}
    for v in VARS:
        d = pull(v, refresh)
        d["site_type"] = d.station_id.astype(str).map(stype)
        d["lead_bin"] = lead_bin(d.lead_h)
        d = d.dropna(subset=["lead_bin", "site_type"])
        keys = ["source", "model", "lead_bin", "site_type"]
        g = pd.DataFrame([dict(zip(keys, k), **stats(x.to_numpy()))
                          for k, x in d.groupby(keys, observed=True).error],
                         columns=keys + STAT_COLS)
        g.insert(0, "variable", v)
        g.insert(1, "unit", units.get(v, ""))
        rows.append(g)
        if v in CORR_VARS:
            keep[v] = d[d.source == "hindcast"][["station_id", "valid_time", "lead_h", "model",
                                                  "site_type", "lead_bin", "error"]]
        for src, dd in d.groupby('source', observed=True):
            span.setdefault(str(src), {})[v] = [str(dd.valid_time.min()), str(dd.valid_time.max())]
        print(v, len(d), flush=True)
    tab = pd.concat(rows, ignore_index=True)
    order = {f"{lo}-{hi}h": i for i, (lo, hi) in enumerate(LEAD_BINS)}
    tab = tab.sort_values(["variable", "source", "model", "site_type", "lead_bin"],
                          key=lambda c: c.map(order) if c.name == "lead_bin" else c)
    tab.to_csv(OUT / "input_error_stats_v1.csv", index=False, float_format="%.5g")

    # correlations between variables' errors at the same station, valid time, lead and model
    key = ["station_id", "valid_time", "lead_h", "model", "site_type", "lead_bin"]
    w = None
    for v, d in keep.items():
        d = d.rename(columns={"error": v})
        w = d if w is None else w.merge(d, on=key, how="inner")
    corr = []
    for (m, lb, s), g in w.groupby(["model", "lead_bin", "site_type"], observed=True):
        if len(g) < MIN_N:
            continue
        c = g[CORR_VARS].corr().round(4)
        corr.append(dict(model=str(m), lead_bin=lb, site_type=s, n=int(len(g)),
                         variables=CORR_VARS, matrix=c.values.tolist()))

    meta = dict(
        version="v1", created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        script="scripts/hindcast/export_input_error.py",
        source_db="weather_dev: lattice_cases x lattice_scores (error = forecast - observed)",
        valid_time_span=span,
        lead_bins=[f"{lo}-{hi}h" for lo, hi in LEAD_BINS], min_n=MIN_N, coast_km=COAST_KM,
        sites=st[["station_id", "obs_type", "coast_km", "site_type"]].to_dict("records"),
        missing=[
            dict(variable="sea_surface_temperature",
                 reason="no HYCOM-vs-NDBC verification pairs in the lattice yet"),
            dict(variable="air_sea_temperature_difference",
                 reason="needs SST error and buoy air temperature pairs; neither in the lattice yet"),
            dict(variable="visibility", reason="live METAR cases only (from 2026-12-06); no hindcast"),
            dict(site_type="coastal_buoy", reason="NDBC cases are live only (from 2026-12-06)"),
        ])
    js = dict(meta=meta, stats=json.loads(tab.to_json(orient="records")), correlations=corr)
    (OUT / "input_error_stats_v1.json").write_text(json.dumps(js, indent=1))
    print(tab[tab.source == "hindcast"].groupby(["variable", "site_type"]).n.sum())
    print(len(corr), "correlation matrices")


if __name__ == "__main__":
    main()
