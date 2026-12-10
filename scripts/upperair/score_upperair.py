"""N-23-min: GFS-vs-radiosonde upper-air error statistics and the hold-out test.

Design pre-registered in docs/upperair/LOG.md (2026-12-08) before this script was run.
Inputs: IGRA v2 period-of-record files (NAS raw), GFS point values cached by
fetch_gfs_upperair.py (NAS). Outputs:
  exports/input_error/input_error_stats_upperair_v1.{json,csv}, README_upperair.md
  docs/upperair/RESULTS.md, docs/upperair/holdout_upperair_v1.csv
Usage: python scripts/upperair/score_upperair.py
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
RAW = Path("/mnt/nas/weather-data/upperair/raw/igra")
CACHE = Path("/mnt/nas/weather-data/upperair/cache/gfs_points")
EXPORT = ROOT / "exports/input_error"
LEVELS = [1000, 975, 950, 925, 900, 850, 800, 750, 700, 650, 600, 550, 500, 450, 400, 350, 300]
RUNS = [datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(days=5 * k) for k in range(73)]
LEADS = [0, 12, 24, 36, 48, 60, 72, 96, 120]
BINS = {"0-6h": (0, 6), "7-24h": (7, 24), "25-48h": (25, 48), "49-72h": (49, 72),
        "73-120h": (73, 120)}
BANDS = {"surface": ["surface"], "1000-925hPa": [1000, 975, 950, 925],
         "900-700hPa": [900, 850, 800, 750, 700], "650-500hPa": [650, 600, 550, 500],
         "450-300hPa": [450, 400, 350, 300]}
HOLDOUT_FROM = datetime(2025, 10, 1, tzinfo=timezone.utc)
MIN_N = 200
BRACKET_HPA = 50.0
INV_DEPTH_M, INV_MIN_K = 3000.0, 0.5
LAM_UM = 10.0
EPS = 0.62197
UNITS = {"temperature": "K", "dewpoint": "K", "refractivity_optical": "N-units",
         "inversion_base_height": "m", "inversion_strength": "K"}


def bin_of(h):
    return next(b for b, (lo, hi) in BINS.items() if lo <= h <= hi)


# ------------------------------------------------------------------ physics
def es_hpa(Tc):
    """Saturation vapour pressure over water (Magnus form, Bolton 1980), hPa."""
    return 6.112 * np.exp(17.67 * Tc / (Tc + 243.5))


def td_from_rh(Tc, rh):
    e = es_hpa(Tc) * np.clip(rh, 0.1, 100.0) / 100.0
    a = np.log(e / 6.112)
    return 243.5 * a / (17.67 - a)


def q_from_td(Td_c, p_hpa):
    e = es_hpa(Td_c)
    return EPS * e / (p_hpa - (1 - EPS) * e)


def refractivity_optical(T_k, q, p_hpa, lam_um=LAM_UM):
    """(n - 1) * 1e6 at optical wavelength lam_um. Frederickson, Davidson, Zeisse & Bendall
    (2000), J. Appl. Meteor. 39, 1770, eq. 1-3, after Andreas (1988):
    n - 1 = 1e-6 [m1 P/T + (m2 - m1) q P / (T eps (1 + 0.6078 q))],
    m1 = 23.7134 + 6839.397/(130 - s) + 45.473/(38.9 - s),
    m2 = 64.8731 + 0.58058 s - 0.0071150 s^2 + 0.0008851 s^3,  s = lam^-2 (lam in um)."""
    s = lam_um ** -2
    m1 = 23.7134 + 6839.397 / (130.0 - s) + 45.473 / (38.9 - s)
    m2 = 64.8731 + 0.58058 * s - 0.0071150 * s ** 2 + 0.0008851 * s ** 3
    return m1 * p_hpa / T_k + (m2 - m1) * q * p_hpa / (T_k * EPS * (1 + 0.6078 * q))


def inversion(z_agl, T):
    """Lowest run of consecutive levels with T rising with height, total rise >= 0.5 K, within
    the lowest 3 km above ground. Returns (base index, strength K) or None."""
    o = np.argsort(z_agl)
    z, t = np.asarray(z_agl)[o], np.asarray(T)[o]
    keep = z <= INV_DEPTH_M
    z, t = z[keep], t[keep]
    i = 0
    while i < len(t) - 1:
        if t[i + 1] > t[i]:
            j = i + 1
            while j < len(t) - 1 and t[j + 1] > t[j]:
                j += 1
            if t[j] - t[i] >= INV_MIN_K:
                return float(z[i]), float(t[j] - t[i])
            i = j
        else:
            i += 1
    return None


# ------------------------------------------------------------------ soundings
def read_igra(sid: str, elev_m: float, years=(2025,)) -> dict:
    out = {}
    with zipfile.ZipFile(RAW / f"{sid}-data.txt.zip") as z:
        cur = None
        for line in io.TextIOWrapper(z.open(z.namelist()[0]), encoding="ascii"):
            if line[0] == "#":
                y, mo, d, hr = int(line[13:17]), int(line[18:20]), int(line[21:23]), int(line[24:26])
                cur = None
                if y in years and hr in (0, 12):
                    cur = []
                    out[datetime(y, mo, d, hr, tzinfo=timezone.utc)] = cur
                continue
            if cur is None:
                continue
            p, gph, t = int(line[9:15]), int(line[16:21]), int(line[22:27])
            rh, dpd = int(line[28:33]), int(line[34:39])
            if p <= 0 or t <= -8888:     # IGRA: -8888 removed by QC, -9999 missing
                continue
            surf = line[1] == "1"
            cur.append((p / 100.0, gph if gph > -8888 else np.nan, t / 10.0,
                        rh / 10.0 if rh >= 0 else np.nan, dpd / 10.0 if dpd >= 0 else np.nan, surf))
    snd = {}
    for t, lev in out.items():
        if len(lev) < 5:
            continue
        a = np.array(lev, float)
        p, z, T, rh, dpd, sf = a.T
        Td = np.where(np.isfinite(dpd), T - dpd, td_from_rh(T, rh))
        o = np.argsort(-p)
        snd[t] = dict(p=p[o], z=z[o], T=T[o], Td=Td[o], surf=sf[o].astype(bool), elev=elev_m)
    return snd


def interp_level(s, L, var):
    """Value of s[var] at pressure L by ln-p interpolation between bracketing observed levels
    within 50 hPa; NaN otherwise."""
    p, v = s["p"], s[var]
    ok = np.isfinite(v)
    p, v = p[ok], v[ok]
    below, above = p[p >= L], p[p <= L]
    if not len(below) or not len(above):
        return np.nan
    pb, pa = below.min(), above.max()
    if pb - L > BRACKET_HPA or L - pa > BRACKET_HPA:
        return np.nan
    if pb == pa:
        return float(v[p == pb][0])
    vb, va = v[p == pb][0], v[p == pa][0]
    w = (np.log(pb) - np.log(L)) / (np.log(pb) - np.log(pa))
    return float(vb + w * (va - vb))


# ------------------------------------------------------------------ matching
def pairs() -> pd.DataFrame:
    sel = json.loads((ROOT / "docs/upperair/SITES_selected.json").read_text())["selected"]
    st = {s["id"]: s for s in sel.values() if s}
    elev = {}
    for line in (RAW / "igra2-station-list.txt").read_text().splitlines():
        parts = line.split()
        if parts and parts[0] in st:
            elev[parts[0]] = float(parts[3])
    sondes = {sid: read_igra(sid, elev[sid]) for sid in st}
    rows = []
    for r in RUNS:
        for h in LEADS:
            f = CACHE / f"{r:%Y%m%d%H}_f{h:03d}.json"
            if not f.exists():
                continue
            g = json.loads(f.read_text())
            vt = r + timedelta(hours=h)
            for sid in st:
                s = sondes[sid].get(vt)
                if s is None:
                    continue
                m = g[sid]
                sp_m = m["sp:surface:0"] / 100.0
                orog = m.get("orog:surface:0", np.nan)
                isf = np.nonzero(s["surf"])[0]
                sp_s = s["p"][isf[0]] if len(isf) else s["p"].max()
                base = dict(station=sid, run=r, lead_h=h, valid=vt, lead_bin=bin_of(h),
                            train=r < HOLDOUT_FROM)
                # surface
                if len(isf):
                    k = isf[0]
                    Tm, Tdm = m["2t:heightAboveGround:2"] - 273.15, m["2d:heightAboveGround:2"] - 273.15
                    Ts, Tds = s["T"][k], s["Td"][k]
                    Nm = refractivity_optical(Tm + 273.15, q_from_td(Tdm, sp_m), sp_m)
                    Ns = refractivity_optical(Ts + 273.15, q_from_td(Tds, sp_s), sp_s) \
                        if np.isfinite(Tds) else np.nan
                    rows.append(dict(base, level="surface", temperature=Tm - Ts,
                                     dewpoint=Tdm - Tds, refractivity_optical=Nm - Ns))
                # pressure levels
                zm, Tmp = [orog + 2.0], [m["2t:heightAboveGround:2"] - 273.15]
                for L in LEVELS:
                    Tl = m[f"t:isobaricInhPa:{L}"] - 273.15
                    if L < sp_m:
                        zm.append(m[f"gh:isobaricInhPa:{L}"])
                        Tmp.append(Tl)
                    if L >= sp_m or L >= sp_s:
                        continue
                    Tdl = td_from_rh(Tl, m[f"r:isobaricInhPa:{L}"])
                    Ts, Tds = interp_level(s, L, "T"), interp_level(s, L, "Td")
                    if not np.isfinite(Ts):
                        continue
                    Nm = refractivity_optical(Tl + 273.15, q_from_td(Tdl, L), L)
                    Ns = refractivity_optical(Ts + 273.15, q_from_td(Tds, L), L) \
                        if np.isfinite(Tds) else np.nan
                    rows.append(dict(base, level=L, temperature=Tl - Ts, dewpoint=Tdl - Tds,
                                     refractivity_optical=Nm - Ns))
                # inversion (lowest 3 km above ground)
                im = inversion(np.array(zm) - orog, np.array(Tmp))
                okz = np.isfinite(s["z"]) & np.isfinite(s["T"])
                isn = inversion(s["z"][okz] - s["elev"], s["T"][okz])
                rows.append(dict(base, level="inversion",
                                 inv_case=("both" if im and isn else "sonde_only" if isn else
                                           "model_only" if im else "neither"),
                                 inversion_base_height=(im[0] + orog) - (isn[0] + s["elev"])
                                 if im and isn else np.nan,
                                 inversion_strength=im[1] - isn[1] if im and isn else np.nan))
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ statistics
def describe(x):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    r = dict(n=int(x.size))
    if x.size >= MIN_N:
        r.update(bias=float(x.mean()), std=float(x.std(ddof=1)), p05=float(np.percentile(x, 5)),
                 p50=float(np.median(x)), p95=float(np.percentile(x, 95)),
                 skew=float(pd.Series(x).skew()))
    else:
        r.update(bias=None, std=None, p05=None, p50=None, p95=None, skew=None)
    return r


def stats(df):
    out = []
    lev_vars = ["temperature", "dewpoint", "refractivity_optical"]
    for site_type, d in [("coastal_upperair", df), *[(s, g) for s, g in df.groupby("station")]]:
        for (b, lev), g in d.groupby(["lead_bin", "level"]):
            vars_ = (["inversion_base_height", "inversion_strength"] if lev == "inversion"
                     else lev_vars)
            for v in vars_:
                lv = lev if isinstance(lev, str) else f"{int(lev)}hPa"
                out.append(dict(variable=v, level=lv, unit=UNITS[v], source="radiosonde",
                                model="GFS", lead_bin=b, site_type=site_type, **describe(g[v])))
    return out


def correlations(df):
    out = []
    d = df[~df.level.isin(["inversion"])].copy()
    d["lv"] = d.level.map(lambda l: l if isinstance(l, str) else f"{int(l)}hPa")
    order = ["surface"] + [f"{L}hPa" for L in LEVELS]
    for b, g in d.groupby("lead_bin"):
        for v in ["temperature", "dewpoint", "refractivity_optical"]:
            w = g.pivot_table(index=["station", "valid", "lead_h"], columns="lv", values=v)
            w = w[[c for c in order if c in w]]
            n = w.notna().astype(int).T.dot(w.notna().astype(int))
            c = w.corr(min_periods=MIN_N)
            out.append(dict(model="GFS", source="radiosonde", lead_bin=b,
                            site_type="coastal_upperair", variable=v, levels=list(c.columns),
                            matrix=np.round(c.to_numpy(), 4).tolist(),
                            n=n.loc[c.columns, c.columns].to_numpy().tolist()))
    return out


def holdout(df):
    out = []
    d = df.copy()
    d["band"] = d.level.map(lambda l: next((k for k, v in BANDS.items() if l in v), "inversion"))
    for (band, b), g in d.groupby(["band", "lead_bin"]):
        vars_ = (["inversion_base_height", "inversion_strength"] if band == "inversion"
                 else ["temperature", "dewpoint", "refractivity_optical"])
        for v in vars_:
            tr, te = g[g.train][v].dropna(), g[~g.train][v].dropna()
            if len(tr) < MIN_N or len(te) < 50:
                out.append(dict(band=band, lead_bin=b, variable=v, n_train=len(tr), n_test=len(te),
                                coverage=None, result="too few"))
                continue
            lo, hi = np.percentile(tr, [5, 95])
            c = float(((te >= lo) & (te <= hi)).mean())
            out.append(dict(band=band, lead_bin=b, variable=v, n_train=len(tr), n_test=len(te),
                            coverage=round(c, 3), result="pass" if 0.80 <= c <= 0.97 else "FAIL",
                            bias_train=round(float(tr.mean()), 3), bias_test=round(float(te.mean()), 3),
                            std_train=round(float(tr.std()), 3), std_test=round(float(te.std()), 3)))
    return pd.DataFrame(out)


def main():
    df = pairs()
    fails = json.loads((CACHE / "fetch_failures.json").read_text())
    st = stats(df)
    co = correlations(df)
    ho = holdout(df)
    inv = df[df.level == "inversion"].groupby(["lead_bin", "inv_case"]).size().unstack(fill_value=0)
    EXPORT.mkdir(parents=True, exist_ok=True)
    meta = dict(version="upperair_v1", created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                script="scripts/upperair/score_upperair.py",
                source="IGRA v2 radiosondes vs NOAA GFS 0.25 deg (AWS); error = forecast - sonde",
                sites=json.loads((ROOT / "docs/upperair/SITES_selected.json").read_text())["selected"],
                runs="GFS 00 UTC every 5 days 2025-01-01..2025-12-27", leads_h=LEADS,
                lead_bins=list(BINS), levels_hpa=LEVELS, refractivity_wavelength_um=LAM_UM,
                min_n=MIN_N, fetch_failures=len(fails), n_rows=int(len(df)),
                inversion_cases=inv.to_dict(),
                holdout=dict(split=f"runs >= {HOLDOUT_FROM:%Y-%m-%d} held out",
                             n_cells=int((ho.result != "too few").sum()),
                             n_pass=int((ho.result == "pass").sum())),
                limits=["radiosondes are point profiles at coastal land sites (NKX 13 km inland)",
                        "GFS pressure levels are 25-50 hPa apart and cannot resolve thin inversions",
                        "the sonde is not truth: instrument and representativeness error remain",
                        "GFS RH above/below freezing follows the model's own convention; Td from "
                        "Magnus over water"])
    (EXPORT / "input_error_stats_upperair_v1.json").write_text(
        json.dumps(dict(meta=meta, stats=st, correlations=co), indent=1, default=str))
    pd.DataFrame(st).to_csv(EXPORT / "input_error_stats_upperair_v1.csv", index=False)
    ho.to_csv(ROOT / "docs/upperair/holdout_upperair_v1.csv", index=False)
    pooled = pd.DataFrame([r for r in st if r["site_type"] == "coastal_upperair"])
    print(f"rows {len(df)}, fetch failures {len(fails)}")
    print("hold-out:", meta["holdout"])
    print(ho.to_string())
    print(inv)
    print(pooled[pooled.variable.isin(["temperature", "dewpoint", "refractivity_optical"])]
          .pivot_table(index="level", columns=["variable", "lead_bin"], values="std").round(2)
          .to_string())
    print(pooled[pooled.level == "inversion"][["variable", "lead_bin", "n", "bias", "std"]].round(2))


if __name__ == "__main__":
    main()
