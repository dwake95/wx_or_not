"""N-23-full: GFS upper-air error statistics against GNSS RO (2025) and NUCAPS (Sep-Dec 2026), and the
hold-out tests. Design pre-registered in docs/upperair/PREREG_N23full.md (2026-12-11) before this was run.

Uses the N-23-min definitions by import (score_upperair.py: levels, lead bins, refractivity, inversion,
statistics, MIN_N) so they cannot drift. The radiosonde v1 rows are carried into v2 unchanged.
Outputs: exports/input_error/input_error_stats_upperair_v2.{json,csv}, README_upperair_v2.md,
         docs/upperair/holdout_upperair_v2.csv, docs/upperair/RESULTS_N23full.md (written by hand after)
Usage: python scripts/upperair/score_upperair_full.py [--pairs-only]
"""
from __future__ import annotations

import json
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import netCDF4
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_gfs_regions as fr  # noqa: E402
import score_upperair as su  # noqa: E402

ROOT = su.ROOT
RO_META = Path("/mnt/nas/weather-data/upperair/raw/ro/meta")
RO_PROF = Path("/mnt/nas/weather-data/upperair/raw/ro/prof")
NUC = Path("/mnt/nas/weather-data/upperair/raw/nucaps")
GFSR = fr.CACHE
PAIRS = Path("/mnt/nas/weather-data/upperair/cache/n23full_pairs.parquet")
CENTRES = {"box": (33.0, -118.5), "NKX": (32.85, -117.12), "OAK": (37.73, -122.22), "LIX": (30.34, -89.83),
           "MHX": (34.78, -76.88)}
REGION = {"box": "west", "NKX": "west", "OAK": "west", "LIX": "LIX", "MHX": "MHX"}
DT_MAX_S = 1.5 * 3600
RO_RADIUS_KM, NUC_RADIUS_KM, NUC_NEAREST_KM = 400.0, 400.0, 150.0
DUCT_DNDZ = -100.0              # N/km, probable-duct screen (pre-registered)
CLEAR_MAX = 0.10                # NUCAPS total cloud fraction (pre-registered)
RO_HOLDOUT_FROM = datetime(2025, 10, 1, tzinfo=timezone.utc)
NUC_HOLDOUT_FROM = datetime(2026, 11, 11, tzinfo=timezone.utc)
UNITS = dict(su.UNITS, refractivity_radio="N-units")


# ------------------------------------------------------------------ model
@lru_cache(maxsize=64)
def gfs(run_key: str, lead: int):
    f = GFSR / f"{run_key}_f{lead:03d}.npz"
    if not f.exists():
        return None
    z = np.load(f)
    return {k: z[k] for k in z.files}


def box_of(lon: float) -> str:
    return "west" if lon < -105 else ("LIX" if lon < -84.5 else "MHX")


def bilin(g, box, key, lat, lon):
    la, lo = g[f"{box}/lat"], g[f"{box}/lon"]          # lat descending
    a = g[f"{box}/{key}"]
    i = np.clip(np.searchsorted(-la, -lat) - 1, 0, la.size - 2)
    j = np.clip(np.searchsorted(lo, lon) - 1, 0, lo.size - 2)
    wy = (lat - la[i]) / (la[i + 1] - la[i])
    wx = (lon - lo[j]) / (lo[j + 1] - lo[j])
    return float((1 - wy) * ((1 - wx) * a[i, j] + wx * a[i, j + 1]) + wy * ((1 - wx) * a[i + 1, j] + wx * a[i + 1, j + 1]))


def model_profile(run, lead, lat, lon):
    g = gfs(f"{run:%Y%m%d%H}", lead)
    if g is None:
        return None
    b = box_of(lon)
    m = {"sp": bilin(g, b, "sp:surface:0", lat, lon) / 100.0, "orog": bilin(g, b, "orog:surface:0", lat, lon)}
    for L in su.LEVELS:
        m[("t", L)] = bilin(g, b, f"t:isobaricInhPa:{L}", lat, lon)
        m[("r", L)] = bilin(g, b, f"r:isobaricInhPa:{L}", lat, lon)
        m[("gh", L)] = bilin(g, b, f"gh:isobaricInhPa:{L}", lat, lon)
    m["t2"] = bilin(g, b, "2t:heightAboveGround:2", lat, lon)
    return m


def radio_N(T_k, e_hpa, p_hpa):
    """Smith-Weintraub radio refractivity (pre-registered for the model side)."""
    return 77.6 * p_hpa / T_k + 3.73e5 * e_hpa / T_k ** 2


def td_from_e(e_hpa):
    a = np.log(np.maximum(e_hpa, 1e-6) / 6.112)
    return 243.5 * a / (17.67 - a)


def interp_lnp(p, v, L):
    s = {"p": p, "v": v}
    return su.interp_level(s, L, "v")


# ------------------------------------------------------------------ observations
def read_ro(path: Path):
    with netCDF4.Dataset(path) as d:
        z = np.ma.filled(d["altitude"][:].astype(float), np.nan)
        p = np.ma.filled(d["pressure"][:].astype(float), np.nan) / 100.0
        T = np.ma.filled(d["temperature"][:].astype(float), np.nan)
        e = np.ma.filled(d["waterVaporPressure"][:].astype(float), np.nan) / 100.0
        N = np.ma.filled(d["refractivity"][:].astype(float), np.nan)
    ok = np.isfinite(z) & np.isfinite(p) & (p > 0) & np.isfinite(T) & (T >= 150) & (T <= 350)
    e = np.where(np.isfinite(e) & (e >= 0), e, np.nan)
    o = np.argsort(z[ok])
    z, p, T, e, N = (x[ok][o] for x in (z, p, T, e, N))
    # probable-duct screen: highest step (>= 100 m) in the lowest 3 km with dN/dz < -100 N/km
    cut = -np.inf
    low = z <= 3000.0                                            # lowest 3 km (MSL)
    zz, NN = z[low], N[low]
    for k in range(zz.size):
        j = np.searchsorted(zz, zz[k] + 100.0)
        if j < zz.size and np.isfinite(NN[k]) and np.isfinite(NN[j]):
            g = (NN[j] - NN[k]) / ((zz[j] - zz[k]) / 1000.0)
            if g < DUCT_DNDZ:
                cut = max(cut, zz[j])
    return dict(z=z, p=p, T=T, e=e, N=N, duct_top=cut if np.isfinite(cut) else np.nan)


def ro_catalogue():
    rows = []
    for f in RO_META.glob("*_20*.json"):
        for o in json.loads(f.read_text()):
            fn = RO_PROF / o["mission"] / o["ucar_atmosphericRetrieval"].rsplit("/", 1)[1]
            if fn.exists() and o["dist_km"] <= RO_RADIUS_KM:
                t = datetime.fromisoformat(o["time"]).replace(tzinfo=timezone.utc)
                rows.append(dict(t=t, lat=o["latitude"], lon=o["longitude"], site=o["region"], mission=o["mission"],
                                 occ=o["occid"], path=str(fn)))
    return sorted(rows, key=lambda r: r["t"])


def nucaps_catalogue():
    """QC-passing FORs; overpass id = satellite + site + time rounded to 20 min."""
    rows = []
    for f in sorted(NUC.glob("j0*_*.npz")):
        z = np.load(f)
        if "Latitude" not in z.files:
            continue
        sat = f.name[:3]
        cf = z["Cloud_Top_Fraction"]
        cloud = np.where(cf >= 0, cf, 0.0).sum(axis=-1)
        P = z["Pressure"]
        for k in range(z["Latitude"].size):
            if z["Quality_Flag"][k] != 0 or cloud[k] > CLEAR_MAX:
                continue
            t = datetime.fromtimestamp(float(z["Time"][k]) / 1000.0, tz=timezone.utc)
            site = str(z["site"][k])
            la0, lo0 = CENTRES[site]
            d = float(su_dist(z["Latitude"][k], z["Longitude"][k], la0, lo0))
            if d > NUC_RADIUS_KM:
                continue
            rows.append(dict(t=t, lat=float(z["Latitude"][k]), lon=float(z["Longitude"][k]), site=site, sat=sat,
                             dist_km=d, overpass=f"{sat}|{site}|{t.strftime('%Y%m%d')}|{(t.hour * 60 + t.minute) // 20}",
                             p=P[k] if P.ndim == 2 else P, T=z["Temperature"][k], w=z["H2O_MR"][k],
                             psfc=float(z["Surface_Pressure"][k]), topo=float(z["Topography"][k])))
    rows.sort(key=lambda r: r["t"])
    near = {}
    for r in rows:
        if r["dist_km"] <= NUC_NEAREST_KM and (r["overpass"] not in near or r["dist_km"] < near[r["overpass"]]["dist_km"]):
            near[r["overpass"]] = r
    for r in rows:
        r["primary"] = near.get(r["overpass"]) is r
    return rows


def su_dist(la1, lo1, la2, lo2):
    p1, p2 = np.radians(la1), np.radians(la2)
    a = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def nucaps_heights(p, T, w, psfc, topo):
    """Hypsometric heights (m MSL) of the NUCAPS levels above the surface, from the surface up."""
    ok = np.isfinite(p) & (p > 0) & (p <= psfc) & np.isfinite(T) & (T > 0)
    pp, TT, ww = p[ok][::-1], T[ok][::-1], np.clip(w[ok][::-1], 0, 0.05)      # descending pressure
    Tv = TT * (1 + 0.61 * ww)
    z = np.empty(pp.size)
    zp, pp0, Tv0 = topo, psfc, Tv[0] if Tv.size else np.nan
    for k in range(pp.size):
        z[k] = zp + 287.05 * 0.5 * (Tv0 + Tv[k]) / 9.80665 * np.log(pp0 / pp[k])
        zp, pp0, Tv0 = z[k], pp[k], Tv[k]
    return pp, TT, ww, z


# ------------------------------------------------------------------ pairs
def level_rows(base, m, obs_p, obs_T, obs_e, obs_N=None):
    out = []
    for L in su.LEVELS:
        if L >= m["sp"]:
            continue
        To = interp_lnp(obs_p, obs_T, L)
        if not np.isfinite(To):
            continue
        eo = interp_lnp(obs_p, obs_e, L)
        Tm = m[("t", L)]
        Tdm = su.td_from_rh(Tm - 273.15, m[("r", L)])
        em = su.es_hpa(Tdm)
        Tdo = td_from_e(eo) if np.isfinite(eo) else np.nan
        Nm = su.refractivity_optical(Tm, su.q_from_td(Tdm, L), L)
        No = su.refractivity_optical(To, su.q_from_td(Tdo, L), L) if np.isfinite(Tdo) else np.nan
        r = dict(base, level=L, temperature=Tm - To, dewpoint=Tdm - Tdo, refractivity_optical=Nm - No)
        if obs_N is not None:
            Nro = interp_lnp(obs_p, obs_N, L)
            r["refractivity_radio"] = radio_N(Tm, em, L) - Nro
        out.append(r)
    return out


def inv_row(base, m, z_obs_agl, T_obs):
    zm = [2.0] + [m[("gh", L)] - m["orog"] for L in su.LEVELS if L < m["sp"]]
    Tm = [m["t2"]] + [m[("t", L)] for L in su.LEVELS if L < m["sp"]]
    im = su.inversion(np.array(zm), np.array(Tm))
    io = su.inversion(np.asarray(z_obs_agl), np.asarray(T_obs)) if len(T_obs) > 2 else None
    return dict(base, level="inversion",
                inv_case=("both" if im and io else "obs_only" if io else "model_only" if im else "neither"),
                inversion_base_height=im[0] - io[0] if im and io else np.nan,
                inversion_strength=im[1] - io[1] if im and io else np.nan)


def valid_times(runs, leads):
    return sorted((r + timedelta(hours=h), r, h) for r in runs for h in leads)


def match(obs, runs, leads):
    """(obs, run, lead) for every valid time within 1.5 h of the observation."""
    ts = [o["t"].timestamp() for o in obs]
    for vt, r, h in valid_times(runs, leads):
        a, b = bisect_left(ts, vt.timestamp() - DT_MAX_S), bisect_right(ts, vt.timestamp() + DT_MAX_S)
        for o in obs[a:b]:
            yield o, r, h


def ro_pairs():
    rows = []
    for o, r, h in match(ro_catalogue(), su.RUNS, su.LEADS):
        m = model_profile(r, h, o["lat"], o["lon"])
        if m is None:
            continue
        s = read_ro(Path(o["path"]))
        if s["z"].size < 3:
            continue
        base = dict(source="gnss_ro", obs_id=o["occ"], mission=o["mission"], station=o["site"], region=REGION[o["site"]],
                    run=r, lead_h=h, valid=r + timedelta(hours=h), lead_bin=su.bin_of(h), train=r < RO_HOLDOUT_FROM,
                    dt_min=(o["t"] - (r + timedelta(hours=h))).total_seconds() / 60.0)
        scr = s["z"] > s["duct_top"] if np.isfinite(s["duct_top"]) else np.ones(s["z"].size, bool)
        for variant, keep in (("primary", scr), ("no_duct_screen", np.ones(s["z"].size, bool))):
            b = dict(base, variant=variant, duct_screened=bool(np.isfinite(s["duct_top"])))
            rows += level_rows(b, m, s["p"][keep], s["T"][keep], s["e"][keep], s["N"][keep])
            zagl = s["z"][keep] - m["orog"]
            rows.append(inv_row(b, m, zagl, s["T"][keep]))
    return rows


def nucaps_pairs():
    rows = []
    for o, r, h in match(nucaps_catalogue(), fr.RUNS_NUCAPS, fr.LEADS_NUCAPS):
        m = model_profile(r, h, o["lat"], o["lon"])
        if m is None:
            continue
        pp, TT, ww, z = nucaps_heights(np.asarray(o["p"], float), np.asarray(o["T"], float), np.asarray(o["w"], float),
                                       o["psfc"], o["topo"])
        if pp.size < 3:
            continue
        e = ww * pp / (su.EPS + ww)
        base = dict(source="nucaps", obs_id=o["overpass"] + f"|{o['lat']:.2f},{o['lon']:.2f}", mission=o["sat"],
                    station=o["site"], region=REGION[o["site"]], run=r, lead_h=h, valid=r + timedelta(hours=h),
                    lead_bin=su.bin_of(h), train=r < NUC_HOLDOUT_FROM,
                    dt_min=(o["t"] - (r + timedelta(hours=h))).total_seconds() / 60.0)
        variants = ["all_fors"] + (["primary"] if o["primary"] else [])
        for variant in variants:
            b = dict(base, variant=variant, duct_screened=False)
            rows += level_rows(b, m, pp[::-1], TT[::-1], e[::-1])
            rows.append(inv_row(b, m, z - m["orog"], TT))
    return rows


# ------------------------------------------------------------------ statistics
VARS = {"gnss_ro": ["temperature", "dewpoint", "refractivity_optical", "refractivity_radio"],
        "nucaps": ["temperature", "dewpoint", "refractivity_optical"]}


def stats(df):
    out = []
    for (src, var), d in df.groupby(["source", "variant"]):
        for site_type, dd in [("coastal_upperair", d), *[(f"region_{k}", g) for k, g in d.groupby("region")]]:
            for (b, lev), g in dd.groupby(["lead_bin", "level"]):
                vs = ["inversion_base_height", "inversion_strength"] if lev == "inversion" else VARS[src]
                for v in vs:
                    lv = lev if isinstance(lev, str) else f"{int(lev)}hPa"
                    out.append(dict(variable=v, level=lv, unit=UNITS[v], source=src, variant=var, model="GFS",
                                    lead_bin=b, site_type=site_type, n_obs=int(g.obs_id.nunique()), **su.describe(g[v])))
    return out


def correlations(df):
    out = []
    order = [f"{L}hPa" for L in su.LEVELS]
    for (src, var, b), g in df[df.level != "inversion"].groupby(["source", "variant", "lead_bin"]):
        g = g.assign(lv=g.level.map(lambda l: f"{int(l)}hPa"))
        for v in VARS[src]:
            w = g.pivot_table(index=["obs_id", "run", "lead_h"], columns="lv", values=v)
            w = w[[c for c in order if c in w]]
            n = w.notna().astype(int).T.dot(w.notna().astype(int))
            c = w.corr(min_periods=su.MIN_N)
            out.append(dict(model="GFS", source=src, variant=var, lead_bin=b, site_type="coastal_upperair", variable=v,
                            levels=list(c.columns), matrix=np.round(c.to_numpy(), 4).tolist(),
                            n=n.loc[c.columns, c.columns].to_numpy().tolist()))
    return out


def holdout(df):
    out = []
    d = df.copy()
    d["band"] = d.level.map(lambda l: next((k for k, v in su.BANDS.items() if l in v), "inversion"))
    for (src, var, band, b), g in d.groupby(["source", "variant", "band", "lead_bin"]):
        vs = ["inversion_base_height", "inversion_strength"] if band == "inversion" else VARS[src]
        for v in vs:
            tr, te = g[g.train][v].dropna(), g[~g.train][v].dropna()
            row = dict(source=src, variant=var, band=band, lead_bin=b, variable=v, n_train=len(tr), n_test=len(te))
            if len(tr) < su.MIN_N or len(te) < 50:
                out.append(dict(row, coverage=None, result="too few"))
                continue
            lo, hi = np.percentile(tr, [5, 95])
            c = float(((te >= lo) & (te <= hi)).mean())
            out.append(dict(row, coverage=round(c, 3), result="pass" if 0.80 <= c <= 0.97 else "FAIL",
                            bias_train=round(float(tr.mean()), 3), bias_test=round(float(te.mean()), 3),
                            std_train=round(float(tr.std()), 3), std_test=round(float(te.std()), 3)))
    return pd.DataFrame(out)


def main():
    if PAIRS.exists() and "--rebuild" not in sys.argv:
        df = pd.read_parquet(PAIRS)
    else:
        rows = ro_pairs()
        print(f"RO pair rows {len(rows)}", flush=True)
        rows += nucaps_pairs()
        df = pd.DataFrame(rows)
        df["level"] = df.level.astype(object)
        df.assign(level=df.level.astype(str)).to_parquet(PAIRS)
    df["level"] = df.level.map(lambda l: l if l in ("inversion", "surface") or not str(l).replace(".", "").isdigit() else int(float(l)))
    print(df.groupby(["source", "variant"]).obs_id.nunique().to_string(), flush=True)
    if "--pairs-only" in sys.argv:
        return
    st = stats(df)
    co = correlations(df)
    ho = holdout(df)
    v1 = json.loads((su.EXPORT / "input_error_stats_upperair_v1.json").read_text())
    st_all = [dict(r, variant="primary", n_obs=None) for r in v1["stats"]] + st
    summary = {}
    for (src, var), g in ho.groupby(["source", "variant"]):
        ev = g[g.result != "too few"]
        frac = float((ev.result == "pass").mean()) if len(ev) else None
        summary[f"{src}|{var}"] = dict(n_cells=int(len(ev)), n_pass=int((ev.result == "pass").sum()), pass_share=frac,
                                       broad_failure=(frac is not None and frac < 0.70))
    meta = dict(version="upperair_v2", created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                script="scripts/upperair/score_upperair_full.py", prereg="docs/upperair/PREREG_N23full.md",
                sources={"radiosonde": "carried unchanged from upperair_v1",
                         "gnss_ro": "UCAR wetPf2 NRT (s3://gnss-ro-data, AWS reformat), 2025, reference point",
                         "nucaps": "NOAA NUCAPS EDR v3r2, NOAA-20 and NOAA-21, 2026-09-12..2026-12-10"},
                error="GFS forecast - observation", match_window_h=1.5, levels_hpa=su.LEVELS, lead_bins=list(su.BINS),
                min_n=su.MIN_N, holdout=summary,
                inversion_cases={f"{s}|{v}": g[g.level == "inversion"].groupby(["lead_bin", "inv_case"]).size()
                                 .unstack(fill_value=0).to_dict() for (s, v), g in df.groupby(["source", "variant"])},
                limits={"radiosonde": v1["meta"].get("limits"),
                        "gnss_ro": ["about 200-300 km horizontal averaging", "biased low in refractivity inside ducts; "
                                    "a probable-duct screen (dN/dz < -100 N/km) is applied in 'primary'",
                                    "often no data in the lowest few hundred metres",
                                    "T and q are 1D-Var products with a forecast background (plausibly GFS in NRT; "
                                    "not confirmed): T and q errors against GFS can be too small. Radio N is primary",
                                    "matched at the reference point: the tangent-point track is not in the product"],
                        "nucaps": ["coarse vertical resolution (about 1-2 km in the lower troposphere)",
                                   "weak in the marine boundary layer", "clear-sky only (cloud fraction <= 0.10): "
                                   "the sample is biased to clear conditions",
                                   "autumn 2026, not 2025: not directly comparable with the radiosonde and RO rows"]})
    out = dict(meta=meta, stats=st_all, correlations=v1["correlations"] + co)
    (su.EXPORT / "input_error_stats_upperair_v2.json").write_text(json.dumps(out, indent=1, default=str))
    pd.DataFrame(st_all).to_csv(su.EXPORT / "input_error_stats_upperair_v2.csv", index=False)
    ho.to_csv(ROOT / "docs/upperair/holdout_upperair_v2.csv", index=False)
    print(json.dumps(summary, indent=1))
    P = pd.DataFrame([r for r in st if r["site_type"] == "coastal_upperair" and r["level"] != "inversion"])
    for (src, var), g in P.groupby(["source", "variant"]):
        print(f"\n== {src} / {var}: std")
        print(g.pivot_table(index="level", columns=["variable", "lead_bin"], values="std").round(2).to_string())
        print(f"== {src} / {var}: bias")
        print(g.pivot_table(index="level", columns=["variable", "lead_bin"], values="bias").round(2).to_string())


if __name__ == "__main__":
    main()
