#!/usr/bin/env python3
"""
D-3 step 1: extract archived forecasts at the hindcast sites from dynamical.org.

Only the runs that PREREG §3 can ever select are pulled. For each decision time D
(00Z/12Z), that is the latest run R with R + latency <= D. If R turns out to be empty
in the store, build_pairs.py falls back to the next-older fetched run, as an operator
would have had to.

Output is one wide Parquet per model and month (resumable):
  /mnt/nas/weather-data/hindcast/fcst/<MODEL>/<YYYY-MM>.parquet
  columns: station, model, model_version, init_time, lead_h, valid_time,
           t2m[K], td2m[K], rh[%], wspd[m/s], gust[m/s], cloud[0-1],
           p_snow, p_fzra, p_ip
  (p_* are 0/1 for deterministic models and member fractions for ensemble means)
Plus fcst/<MODEL>/runs_selected.csv recording, for every decision time, the run used.

Usage: fetch_forecasts.py [MODEL ...]   (default: all models)
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import dynamical_catalog as dc
import numpy as np
import pandas as pd
import xarray as xr

REPO = Path(__file__).resolve().parents[2]
NAS = Path("/mnt/nas/weather-data")
OUT = NAS / "hindcast" / "fcst"
PERIOD = ("2024-04-01", "2026-12-01")     # decision times [start, end)
DECISION_HOURS = (0, 12)
MAX_LEAD_H = 384

MODELS = {
    # name: store id, latency h, extra selection, ensemble handling
    "HRRR": dict(store="noaa-hrrr-forecast-48-hour", latency=1.5, cycles=(0, 6, 12, 18)),
    "GFS": dict(store="noaa-gfs-forecast", latency=4.5, cycles=(0, 6, 12, 18),
                gust_store="noaa-gfs-forecast-virtual"),
    "GEFS_MEAN": dict(store="noaa-gefs-forecast-35-day", latency=6.0, cycles=(0,), ens="mean"),
    "IFS_ENS_CTRL": dict(store="ecmwf-ifs-ens-forecast-15-day-0-25-degree", latency=8.0,
                         cycles=(0,), ens="ctrl"),
    "AIFS": dict(store="ecmwf-aifs-single-forecast", latency=7.0, cycles=(0, 6, 12, 18)),
}

# canonical name -> per-store variable
VARS = {
    "t2m": "temperature_2m",
    "td2m": "dew_point_temperature_2m",
    "rh": "relative_humidity_2m",
    "u10": "wind_u_10m",
    "v10": "wind_v_10m",
    "gust": ("wind_gust_surface", "wind_gust_10m"),
    "cloud": "total_cloud_cover_atmosphere",
    # swdown / precip are not used by any scored decision; dropped 2026-12-04 to cut
    # download volume (~25%) after measuring ~2 TB for the full pull.
    "c_snow": "categorical_snow_surface",
    "c_fzra": "categorical_freezing_rain_surface",
    "c_ip": "categorical_ice_pellets_surface",
    "ptype": "categorical_precipitation_type_surface",     # ECMWF code table
}

# Model versions (docs/hindcast/SOURCES.md). (effective_from, label), ascending.
VERSIONS = {
    "HRRR": [("2018-01-01", "HRRRv3"), ("2020-12-02T12", "HRRRv4")],
    "GFS": [("2021-03-22T12", "GFSv16.0-16.2"), ("2022-11-29T12", "GFSv16.3")],
    "GEFS_MEAN": [("2020-09-23", "GEFSv12")],
    "IFS_ENS_CTRL": [("2023-06-27", "IFS48r1"), ("2024-11-12T06", "IFS49r1"),
                     ("2026-05-12T06", "IFS50r1")],
    "AIFS": [("2024-01-01", "AIFS-experimental"), ("2025-02-25T06", "AIFSv1"),
             ("2026-05-12T06", "AIFSv2")],
}


def version(model, t):
    lab = None
    for eff, name in VERSIONS[model]:
        if t >= pd.Timestamp(eff):
            lab = name
    return lab


def decision_times():
    d = pd.date_range(PERIOD[0], PERIOD[1], freq="12h", inclusive="left")
    return d[d.hour.isin(DECISION_HOURS)]


def available_inits(ds, cycles):
    it = pd.DatetimeIndex(ds.init_time.values)
    ok = np.ones(len(it), bool)
    # `ingested_forecast_length` is NaT for back-filled history (checked 2026-12-04),
    # so NaT means "unknown", not "missing". Only an explicit zero length excludes a run.
    # Runs that turn out empty are handled in build_pairs.py, which falls back to the
    # next-older fetched run (never a newer one).
    if "ingested_forecast_length" in ds.coords:
        ing = ds["ingested_forecast_length"].values
        if ing.ndim > 1:  # GEFS: per ensemble member -> longest member
            ing = pd.DataFrame(ing.reshape(ing.shape[0], -1)).max(axis=1).values
        ok &= ~(~pd.isna(ing) & (ing <= np.timedelta64(0, "h")))
    ok &= np.isin(it.hour, cycles)
    return it[ok]


def select_runs(model, ds):
    cfg = MODELS[model]
    avail = available_inits(ds, cfg["cycles"])
    lat = pd.Timedelta(hours=cfg["latency"])
    rows = []
    for D in decision_times():
        cand = avail[avail <= D - lat]
        if len(cand) == 0:
            continue
        R = cand.max()
        # PREREG §3: no-leak rule
        assert R + lat <= D
        rows.append((D, R, (D - R) / pd.Timedelta(hours=1)))
    return pd.DataFrame(rows, columns=["decision_time", "run_time", "run_age_h"])


def site_index(ds, sites):
    """Nearest grid point per site -> dict of dim -> DataArray indexer (dim 'site')."""
    if "x" in ds.dims:  # HRRR projected grid
        la, lo = ds.latitude.values, ds.longitude.values
        iy, ix = [], []
        for a, o in zip(sites.lat, sites.lon):
            d = (la - a) ** 2 + ((lo - o) * np.cos(np.radians(a))) ** 2
            y, x = np.unravel_index(int(np.nanargmin(d)), d.shape)
            iy.append(y)
            ix.append(x)
        return {"y": xr.DataArray(iy, dims="site"), "x": xr.DataArray(ix, dims="site")}
    lats, lons = ds.latitude.values, ds.longitude.values
    iy = [int(np.abs(lats - a).argmin()) for a in sites.lat]
    ix = [int(np.abs(((lons - o + 180) % 360) - 180).argmin()) for o in sites.lon]
    return {"latitude": xr.DataArray(iy, dims="site"), "longitude": xr.DataArray(ix, dims="site")}


def read_var(ds, var, init_idx, lead_idx, pts, ens):
    a = ds[var]
    sel = dict(init_time=init_idx, lead_time=lead_idx)
    if "ensemble_member" in a.dims:
        if ens == "ctrl":
            sel["ensemble_member"] = 0
    a = a.isel(**sel).isel(**pts)
    v = a.values  # triggers the reads
    if "ensemble_member" in a.dims:
        ax = a.dims.index("ensemble_member")
        v = np.nanmean(v, axis=ax)
        dims = [d for d in a.dims if d != "ensemble_member"]
    else:
        dims = list(a.dims)
    # -> (init, lead, site)
    order = [dims.index(d) for d in ("init_time", "lead_time", "site")]
    return np.transpose(v, order)


def extract_month(model, ds, gds, runs, sites, pts, gpts, lead_idx, leads_h):
    cfg = MODELS[model]
    ens = cfg.get("ens")
    it = pd.DatetimeIndex(ds.init_time.values)
    init_idx = np.searchsorted(it, pd.DatetimeIndex(runs))
    names = {}
    for canon, v in VARS.items():
        cands = v if isinstance(v, tuple) else (v,)
        for c in cands:
            if c in ds.data_vars:
                names[canon] = c
                break
    if "rh" in names and "td2m" in names:  # derive Td from RH; skip the extra download
        del names["td2m"]
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {k: ex.submit(read_var, ds, v, init_idx, lead_idx, pts, ens) for k, v in names.items()}
        if gds is not None and "gust" not in names:
            git = pd.DatetimeIndex(gds.init_time.values)
            gidx = np.searchsorted(git, pd.DatetimeIndex(runs))
            glead = np.searchsorted(gds.lead_time.values, ds.lead_time.values[lead_idx])
            futs["gust"] = ex.submit(read_var, gds, "wind_gust_surface", gidx, glead, gpts, None)
        arr = {k: f.result() for k, f in futs.items()}
    n_i, n_l, n_s = len(runs), len(lead_idx), len(sites)
    I, L, S = np.meshgrid(np.arange(n_i), np.arange(n_l), np.arange(n_s), indexing="ij")
    df = pd.DataFrame({
        "station": sites.station.values[S.ravel()],
        "init_time": pd.DatetimeIndex(runs)[I.ravel()],
        "lead_h": np.asarray(leads_h)[L.ravel()],
    })
    g = lambda k: arr[k].ravel() if k in arr else np.full(len(df), np.nan)  # noqa: E731
    df["t2m"] = g("t2m") + 273.15
    if "td2m" in arr:
        df["td2m"] = g("td2m") + 273.15
    else:  # from RH (Magnus, over water; Alduchov & Eskridge 1996)
        tc, rh = g("t2m"), np.clip(g("rh"), 1, 100)
        gm = np.log(rh / 100) + 17.625 * tc / (243.04 + tc)
        df["td2m"] = 243.04 * gm / (17.625 - gm) + 273.15
    if "rh" in arr:
        df["rh"] = g("rh")
    else:
        tc, tdc = df.t2m - 273.15, df.td2m - 273.15
        df["rh"] = 100 * np.exp(17.625 * tdc / (243.04 + tdc) - 17.625 * tc / (243.04 + tc))
    df["wspd"] = np.hypot(g("u10"), g("v10"))
    df["gust"] = g("gust")
    df["cloud"] = g("cloud") / 100.0
    if "ptype" in arr:  # ECMWF: 3 FZRA, 12 FZDZ, 5 snow, 6 wet snow, 7 mix, 8 ice pellets
        p = g("ptype")
        df["p_fzra"] = np.where(np.isnan(p), np.nan, np.isin(p, (3, 12)).astype(float))
        df["p_snow"] = np.where(np.isnan(p), np.nan, np.isin(p, (5, 6, 7)).astype(float))
        df["p_ip"] = np.where(np.isnan(p), np.nan, (p == 8).astype(float))
    else:
        df["p_snow"], df["p_fzra"], df["p_ip"] = g("c_snow"), g("c_fzra"), g("c_ip")
    df["valid_time"] = df.init_time + pd.to_timedelta(df.lead_h, unit="h")
    df.insert(1, "model", model)
    df.insert(2, "model_version", [version(model, t) for t in df.init_time])
    # drop lead steps the run doesn't have (e.g. HRRR v3 36-48 h)
    return df.dropna(subset=["t2m"])


def run_model(model, sites):
    cfg = MODELS[model]
    out = OUT / model
    out.mkdir(parents=True, exist_ok=True)
    ds = dc.open(cfg["store"])
    gds = dc.open(cfg["gust_store"], chunks=None) if cfg.get("gust_store") else None
    runs = select_runs(model, ds)
    runs.to_csv(out / "runs_selected.csv", index=False)
    lt_h = ds.lead_time.values / np.timedelta64(1, "h")
    lead_idx = np.where(lt_h <= MAX_LEAD_H)[0]
    leads_h = lt_h[lead_idx]
    pts = site_index(ds, sites)
    gpts = site_index(gds, sites) if gds is not None else None
    uniq = pd.DatetimeIndex(sorted(set(runs.run_time)))
    for month, grp in pd.Series(uniq, index=uniq).groupby(uniq.to_period("M")):
        f = out / f"{month}.parquet"
        if f.exists():
            continue
        t0 = time.time()
        df = extract_month(model, ds, gds, grp.values, sites, pts, gpts, lead_idx, leads_h)
        tmp = f.with_suffix(".tmp")
        df.to_parquet(tmp, index=False)
        tmp.rename(f)
        print(f"{model} {month}: {len(grp)} runs, {len(df):,} rows, {time.time()-t0:.0f}s", flush=True)


def main():
    if not NAS.is_mount():
        sys.exit("NAS not mounted - refusing to write forecasts to local disk")
    sites = (pd.read_csv(REPO / "data/hindcast/sites.csv")
             .drop_duplicates("station")[["station", "lat", "lon"]].reset_index(drop=True))
    models = sys.argv[1:] or list(MODELS)
    for m in models:
        run_model(m, sites)


if __name__ == "__main__":
    main()
