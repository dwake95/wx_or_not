#!/usr/bin/env python3
"""
D-4 / D-5: decision scoring, selectors (a)/(b)/(c), Marginal, hypotheses HD1-HD3.
Every rule here is in docs/hindcast/PREREG.md (sections and amendments cited inline).

Inputs : /mnt/nas/weather-data/hindcast/pairs/<MODEL>.parquet  (build_pairs.py)
Outputs: /mnt/nas/weather-data/hindcast/scores/*.parquet        (row-level, large)
         docs/hindcast/results/*.csv, *.png, hypotheses.json     (small, committed)
"""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from src.hindcast.line_rating import ambient_rating, dynamic_rating  # noqa: E402

NAS = Path("/mnt/nas/weather-data/hindcast")
PAIRS, SCORES = NAS / "pairs", NAS / "scores"
RES = REPO / "docs/hindcast/results"
RAW_SITING = NAS / "raw/siting"

TRAIN_END = pd.Timestamp("2026-01-01")          # PREREG §1: decisions < this are train
TEST_END = pd.Timestamp("2026-12-01")
# Debug mode: HINDCAST_DRYRUN=<dir> runs the whole pipeline on train-period data only
# (pseudo-train < 2025-07-01, pseudo-test 2025-07-01..2025-12-31; no 2026 decision is
# loaded) and writes everything to <dir>. Used to debug code without seeing test results.
if os.environ.get("HINDCAST_DRYRUN"):
    TRAIN_END, TEST_END = pd.Timestamp("2025-07-01"), pd.Timestamp("2026-01-01")
    RES = SCORES = Path(os.environ["HINDCAST_DRYRUN"])
BINS = [(1, 24, "1-24h"), (25, 48, "25-48h"), (49, 72, "49-72h"), (73, 168, "d4-7"), (169, 360, "d8-15")]
RNG_SEED, NBOOT = 20261204, 1000
MIN_N_ROLL, ROLL_DAYS = 20, 60                  # amendment 3d
ELIG_MIN = 0.90                                 # amendment 2
# Amendment 4a inputs (bias correction + 0.61 m/s wind floor) are the default.
# HINDCAST_REGISTERED=1 reproduces the originally registered Topic 14 method (HD1 as registered,
# 3e Marginal), Topic 14 only, written to <results>/registered/.
REGISTERED = os.environ.get("HINDCAST_REGISTERED") == "1"
OPT_BC = OPT_OBSFLOOR = not REGISTERED
ONLY = "t14" if REGISTERED else os.environ.get("HINDCAST_ONLY")   # e.g. "t14" to score a subset
if REGISTERED:
    RES, SCORES = RES / "registered", SCORES / "registered"
# Post-hoc sensitivity runs (not pre-registered; Topic 14 only; written to sensitivity/<tag>):
#   HINDCAST_WIND_SCALE=0.8   forecast and observed wind x factor (sheltered span), before the floor
#   HINDCAST_WIND_ANGLE=45    angle between wind and line for the dynamic ratings (default 90)
#   HINDCAST_NO_LOCAL_OBS=1   no site bias correction; risk margin from errors pooled over all sites
SENS_TAG = os.environ.get("HINDCAST_SENS_TAG")
WIND_SCALE = float(os.environ.get("HINDCAST_WIND_SCALE", "1"))
WIND_ANGLE = float(os.environ["HINDCAST_WIND_ANGLE"]) if os.environ.get("HINDCAST_WIND_ANGLE") else None
NO_LOCAL_OBS = os.environ.get("HINDCAST_NO_LOCAL_OBS") == "1"
if SENS_TAG:
    RES, SCORES = RES / "sensitivity" / SENS_TAG, SCORES / "sensitivity" / SENS_TAG
    ONLY = "t14"
    if NO_LOCAL_OBS:
        OPT_BC = False
BC_DAYS = 30
Q_DAYS, Q_MIN_N, Q_LEVELS, Q_MAIN = 60, 50, (0.90, 0.95, 0.99), 0.95   # amendment 4c
MARG_PCTL = 0.80                                                         # amendment 4d

NEEDS = {  # amendment 2: inputs per decision (forecast columns)
    "t14": ["f_t2m", "f_wspd", "f_cloud"],
    "cutout": ["f_gust"],
    "crane": ["f_wspd", "f_gust"],
    "icing": ["f_t2m", "f_rh"],
    "pvsnow": ["f_p_snow"],
}


# ----------------------------------------------------------------------------- helpers
def lead_bin(h):
    out = np.full(len(h), None, dtype=object)
    for lo, hi, lab in BINS:
        out[(h >= lo) & (h <= hi)] = lab
    return out


def sun_elevation(t_utc, lat, lon):
    """NOAA approximate solar elevation [deg]; t_utc datetime64 array."""
    t = pd.DatetimeIndex(t_utc)
    doy = t.day_of_year.values
    hr = t.hour.values + t.minute.values / 60
    g = 2 * np.pi / 365 * (doy - 1 + (hr - 12) / 24)
    decl = (0.006918 - 0.399912 * np.cos(g) + 0.070257 * np.sin(g) - 0.006758 * np.cos(2 * g)
            + 0.000907 * np.sin(2 * g) - 0.002697 * np.cos(3 * g) + 0.00148 * np.sin(3 * g))
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(g) - 0.032077 * np.sin(g)
                    - 0.014615 * np.cos(2 * g) - 0.040849 * np.sin(2 * g))
    tst = hr * 60 + eqt + 4 * np.asarray(lon)
    ha = np.radians(tst / 4 - 180)
    la = np.radians(np.asarray(lat))
    cz = np.sin(la) * np.sin(decl) + np.cos(la) * np.cos(decl) * np.cos(ha)
    return np.degrees(np.arcsin(np.clip(cz, -1, 1)))


def sites_table():
    s = pd.read_csv(REPO / "data/hindcast/sites.csv")
    elev = {}
    for f in RAW_SITING.glob("iem_*_ASOS.geojson"):
        for ft in json.loads(f.read_text())["features"]:
            elev[ft["properties"]["sid"]] = ft["properties"].get("elevation") or 0.0
    s["elev"] = s.station.map(elev).fillna(0.0)
    return s


def load_pairs(models, stations, max_lead):
    out = []
    for m in models:
        f = PAIRS / f"{m}.parquet"
        if not f.exists():
            continue
        p = pd.read_parquet(f)
        p = p[p.station.isin(stations) & (p.lead_h <= max_lead) & (p.decision_time < TEST_END)]
        out.append(p)
    p = pd.concat(out, ignore_index=True)
    p["lead_bin"] = lead_bin(p.lead_h.values)
    p["split"] = np.where(p.decision_time < TRAIN_END, "train", "test")
    return p


def eligible(p, decision):
    """Amendment 2: >= 90% of train-period runs have every needed input."""
    tr = p[p.split == "train"]
    ok = tr[NEEDS[decision]].notna().all(axis=1)
    cov = ok.groupby([tr.model, tr.run_time]).any().groupby(level=0).mean()
    return sorted(cov[cov >= ELIG_MIN].index), cov.round(3).to_dict()


def regime(df, wcol="f_wspd"):
    """Amendment 3c: median forecast wind across eligible models x day/night."""
    med = df.groupby(["station", "decision_time", "valid_key"])[wcol].transform("median")
    w = np.select([med < 3, med <= 8], ["calm", "mod"], "windy")
    return np.char.add(w.astype(str), np.where(df["is_day"].values, "_d", "_n"))


# ----------------------------------------------------------------------------- decisions
def build_t14(p, sites):
    """Row per site x model x decision x valid hour: forecast and observed ratings (§6)."""
    p = p.dropna(subset=["f_t2m", "f_wspd", "f_cloud", "o_t2m", "o_wspd", "o_cloud"]).copy()
    if WIND_SCALE != 1:  # post-hoc sensitivity: sheltered span
        p["o_wspd"] = p.o_wspd * WIND_SCALE
        p["f_wspd"] = p.f_wspd * WIND_SCALE
    if OPT_OBSFLOOR:  # ASOS reports < 3 kt as calm; IEEE 738 still-air minimum 0.61 m/s
        p["o_wspd"] = p.o_wspd.clip(lower=0.61)
        p["f_wspd"] = p.f_wspd.clip(lower=0.61)
    meta = sites.drop_duplicates("station").set_index("station")
    parts = []
    for st, g in p.groupby("station"):
        lat, lon, el = meta.loc[st, ["lat", "lon", "elev"]]
        t = g.valid_time.values
        g = g.assign(
            f_dyn=dynamic_rating(t, g.f_t2m.values, g.f_wspd.values, g.f_cloud.values, lat, lon, el,
                                 attack_deg=WIND_ANGLE),
            o_dyn=dynamic_rating(t, g.o_t2m.values, g.o_wspd.values, g.o_cloud.values, lat, lon, el,
                                 attack_deg=WIND_ANGLE),
            f_amb=ambient_rating(t, g.f_t2m.values, lat, lon, el),
            o_amb=ambient_rating(t, g.o_t2m.values, lat, lon, el),
            is_day=sun_elevation(t, lat, lon) > 0)
        parts.append(g)
    d = pd.concat(parts, ignore_index=True)
    d["valid_key"] = d.valid_time
    return d


def t14_indicators(d, kind="dyn"):
    r = d[f"f_{kind}"] / d[f"o_{kind}"] - 1
    out = {"rel_err": r, "inband": (r.abs() <= 0.05).astype(float)}
    for b in (2, 5, 10):
        out[f"miss{b}"] = (r > b / 100).astype(float)     # unsafe overrating
        out[f"fa{b}"] = (r < -b / 100).astype(float)      # lost capacity
    return pd.DataFrame(out, index=d.index)


def hourly_events(p, sites):
    """cut-out, icing, pv-snow per hour (§7)."""
    p = p.copy()
    meta = sites.drop_duplicates("station").set_index("station")
    p["is_day"] = sun_elevation(p.valid_time.values, meta.loc[p.station, "lat"].values,
                                meta.loc[p.station, "lon"].values) > 0
    p["valid_key"] = p.valid_time
    tc, otc = p.f_t2m - 273.15, p.o_t2m - 273.15
    ev = {}
    ev["cutout"] = (p.f_gust >= 25, p.o_gust >= 25, p.f_gust, p.o_gust, [25.0])
    f_ice = tc.between(-5, 1) & ((p.f_rh >= 90) | (p.f_p_fzra >= 0.5))
    o_ice = otc.between(-5, 1) & ((p.o_rh >= 90) | (p.o_fzra > 0) | (p.o_fzfg > 0))
    ev["icing"] = (f_ice, o_ice, None, None, None)
    f_pv = (p.f_p_snow >= 0.5) | (p.f_p_fzra >= 0.5) | (p.f_p_ip >= 0.5)
    o_pv = (p.o_snow > 0) | (p.o_fzra > 0) | (p.o_ip > 0)
    ev["pvsnow"] = (f_pv, o_pv, None, None, None)
    return p, ev


def _longest_run(x):
    best = cur = 0
    for v in x:
        cur = cur + 1 if v else 0
        best = max(best, cur)
    return best


def hourly_obs(stations):
    """QC'd hourly ASOS wind/gust (fetch_obs.py), independent of a model's output interval."""
    o = pd.read_parquet(NAS / "obs" / "obs_hourly.parquet", columns=["station", "valid_time", "wspd", "gust"])
    o = o[o.station.isin(stations)]
    o["valid_time"] = pd.to_datetime(o.valid_time, utc=True).dt.tz_localize(None)
    return {st: g.set_index("valid_time")[["wspd", "gust"]].sort_index() for st, g in o.groupby("station")}


def crane_days(p, sites, sig):
    """Per site x model x decision x local solar day (§7). Forecasts interpolated to hourly.
    sig: DataFrame of trailing sigmas for wind/gust (amendment 3e) keyed by
         station, lead_bin, model, ddate -> sigma_wspd, sigma_gust."""
    meta = sites.drop_duplicates("station").set_index("station")
    sig = sig.set_index(["station", "lead_bin", "model", "ddate"]) if len(sig) else None
    rows = []
    obs = hourly_obs(p.station.unique())
    for (st, m, D), g in p.groupby(["station", "model", "decision_time"]):
        lat, lon = meta.loc[st, ["lat", "lon"]]
        g = g.sort_values("valid_time").drop_duplicates("valid_time")
        idx = pd.date_range(g.valid_time.min(), g.valid_time.max(), freq="h")
        fw = g.set_index("valid_time")[["f_wspd", "f_gust"]].reindex(idx).interpolate(limit_area="inside")
        # observations from the hourly ASOS file: a 3-hourly model must not lose obs hours
        ob = obs[st].reindex(idx).rename(columns={"wspd": "o_wspd", "gust": "o_gust"}) if st in obs \
            else pd.DataFrame(np.nan, index=idx, columns=["o_wspd", "o_gust"])
        day_mask = sun_elevation(idx.values, lat, lon) > 0
        lsd = (idx + pd.to_timedelta(lon / 15, unit="h")).normalize()
        fr = pd.DataFrame({"lsd": lsd, "fw": fw.f_wspd.values, "fg": fw.f_gust.values,
                           "ow": ob.o_wspd.values, "og": ob.o_gust.values}, index=idx)[day_mask]
        for day, h in fr.groupby("lsd"):
            if len(h) < 6 or h[["fw", "fg"]].isna().any().any():
                continue  # the whole daylight period must be inside the run
            noon = h.index[len(h) // 2]
            lead = (noon - D) / pd.Timedelta(hours=1)
            if lead < 1 or h[["ow", "og"]].notna().all(axis=1).mean() < 0.8:
                continue
            f_ok = ((h.fw < 10) & (h.fg < 15)).values
            o_ok = ((h.ow < 10) & (h.og < 15)).fillna(False).values
            # Marginal (3e): best 6-h window = min over windows of max(fw/10, fg/15)
            sev = np.maximum(h.fw.values / 10, h.fg.values / 15)
            win = np.array([sev[i:i + 6].max() for i in range(len(sev) - 5)])
            i0 = int(win.argmin())
            lb = lead_bin(np.array([lead]))[0]
            sw = sg = np.nan
            if sig is not None and (st, lb, m, D.normalize()) in sig.index:
                sw, sg = sig.loc[(st, lb, m, D.normalize()), ["sigma_wspd", "sigma_gust"]]
            w = h.iloc[i0:i0 + 6]
            marg = bool(((w.fw - 10).abs() <= sw).any() or ((w.fg - 15).abs() <= sg).any())
            rows.append(dict(station=st, model=m, decision_time=D, valid_key=day, lead_h=lead,
                             f_event=_longest_run(f_ok) >= 6, o_event=_longest_run(o_ok) >= 6,
                             f_meanw=h.fw.mean(), is_day=True, marginal=float(marg)))
    d = pd.DataFrame(rows)
    d["lead_bin"] = lead_bin(d.lead_h.values)
    d["split"] = np.where(d.decision_time < TRAIN_END, "train", "test")
    return d


def csi_indicators(f_ev, o_ev):
    f, o = f_ev.astype(bool), o_ev.astype(bool)
    return pd.DataFrame({"h": (f & o).astype(float), "m": (~f & o).astype(float),
                         "fa": (f & ~o).astype(float), "cn": (~f & ~o).astype(float)}, index=f_ev.index)


# ----------------------------------------------------------------------------- selectors
def score_from(agg, kind):
    if kind == "csi":
        den = agg["h"] + agg["m"] + agg["fa"]
        if np.ndim(den) == 0:
            return agg["h"] / den if den > 0 else np.nan
        return agg["h"] / den.where(den > 0)
    return agg["inband"] / agg["n"]


def best_single(d, kind, lead_range, models_cover):
    tr = d[(d.split == "train") & d.lead_h.between(*lead_range) & d.model.isin(models_cover)]
    agg = tr.groupby("model")[["h", "m", "fa", "inband", "n"]].sum()
    s = score_from(agg, kind)
    return s.idxmax(), s.round(4).to_dict()


def best_by_bin(d, kind):
    tr = d[d.split == "train"]
    agg = tr.groupby(["lead_bin", "model"])[["h", "m", "fa", "inband", "n"]].sum()
    s = score_from(agg, kind).dropna()
    return s.groupby(level=0).idxmax().map(lambda x: x[1]).to_dict()


def rolling_choice(d, kind, fallback_b):
    """Amendment 3d: per site x lead bin x regime x decision date, trailing 60 valid-days, n>=20."""
    d = d.copy()
    d["vdate"] = pd.to_datetime(d.valid_key).dt.normalize()
    keys = ["station", "lead_bin", "regime", "model"]
    daily = d.groupby(keys + ["vdate"])[["h", "m", "fa", "inband", "n"]].sum()
    dates = pd.date_range(d.vdate.min() - pd.Timedelta(days=1), d.decision_time.max().normalize(), freq="D")
    choices = []
    for (st, lb, rg), g in daily.groupby(level=[0, 1, 2]):
        g = g.droplevel([0, 1, 2])
        cums = {}
        for m, gm in g.groupby(level=0):
            c = gm.droplevel(0).reindex(dates, fill_value=0).cumsum()
            cums[m] = c
        need = d[(d.station == st) & (d.lead_bin == lb) & (d.regime == rg)][["decision_time"]].drop_duplicates()
        ddates = need.decision_time.dt.normalize()
        for D, dd in zip(need.decision_time, ddates):
            # valid dates strictly before the decision date (conservative subset of valid <= D-1h)
            hi, lo = dd - pd.Timedelta(days=1), dd - pd.Timedelta(days=ROLL_DAYS + 1)
            best, bests = None, -1
            for m, c in cums.items():
                a = c.loc[hi] - (c.loc[lo] if lo in c.index else 0)
                if a["n"] < MIN_N_ROLL:
                    continue
                sc = score_from(a, kind)
                if pd.notna(sc) and sc > bests:
                    best, bests = m, sc
            choices.append((st, lb, rg, D, best if best is not None else fallback_b.get(lb)))
    return pd.DataFrame(choices, columns=["station", "lead_bin", "regime", "decision_time", "sel_c"])


def bias_correct(p, pairs, by=("station", "model", "lead_bin"), days=BC_DAYS):
    """Subtract each forecast's trailing mean error (fcst - obs) over the `days` valid dates
    strictly before the decision date, per station x model x lead bin; n >= MIN_N_ROLL, else
    the raw forecast is kept. pairs: [(fcol, ocol, lo, hi)] with clip bounds."""
    by = list(by)
    p = p.copy()
    p["vdate"] = p.valid_time.dt.normalize()
    p["ddate"] = p.decision_time.dt.normalize()
    end = p.decision_time.max().normalize()
    for fcol, ocol, lo, hi in pairs:
        e = (p[fcol] - p[ocol]).rename("e")
        g = pd.concat([p[by + ["vdate"]], e], axis=1).dropna().groupby(by + ["vdate"]).e.agg(["sum", "count"])
        out = []
        for key, gg in g.groupby(level=list(range(len(by)))):
            gg = gg.droplevel(list(range(len(by))))
            full = gg.reindex(pd.date_range(gg.index.min(), end, freq="D"), fill_value=0).cumsum()
            r = (full - full.shift(days).fillna(0)).shift(1)   # strictly before decision date
            b = (r["sum"] / r["count"]).where(r["count"] >= MIN_N_ROLL)
            out.append(pd.DataFrame({"ddate": b.index, "bias": b.values, **dict(zip(by, key))}))
        bias = pd.concat(out, ignore_index=True)
        p = p.merge(bias, on=by + ["ddate"], how="left")
        p[fcol] = (p[fcol] - p["bias"].fillna(0)).clip(lo, hi)
        p = p.drop(columns="bias")
    return p.drop(columns=["vdate", "ddate"])


def trailing_quantiles(d, col, by, levels=Q_LEVELS, days=Q_DAYS):
    """Amendment 4c: quantiles of `col` over valid times in the `days` before each decision date,
    per `by` + model. Returns rows (by..., model, ddate, qn, q90, q95, q99)."""
    out = []
    ddates_all = d.decision_time.dt.normalize()
    for key, g in d.dropna(subset=[col]).groupby(by + ["model"]):
        g = g.sort_values("valid_time")
        ser = g.set_index("valid_time")[col]
        roll = ser.rolling(f"{days}D")
        r = pd.DataFrame({"valid_time": ser.index.astype("datetime64[ns]"), "qn": roll.count().values,
                          **{f"q{int(round(100 * L))}": roll.quantile(L).values for L in levels}})
        r = r.groupby("valid_time").last().reset_index()   # one row per valid time (window end)
        dd = pd.DataFrame({"ddate": np.sort(ddates_all[g.index].unique()).astype("datetime64[ns]")})
        m = pd.merge_asof(dd, r, left_on="ddate", right_on="valid_time", direction="backward",
                          allow_exact_matches=False).drop(columns="valid_time")
        for k, v in zip(by + ["model"], key if isinstance(key, tuple) else (key,)):
            m[k] = v
        out.append(m)
    return pd.concat(out, ignore_index=True)


def hd1b_ratings(sel, d, rng):
    """Amendment 4c: conservative operational rating and capacity gain over AAR."""
    qs = trailing_quantiles(d, "rel_err", ["station", "lead_bin"])
    qp = trailing_quantiles(d, "rel_err", ["lead_bin"])       # pooled over sites
    qn = [f"q{int(round(100 * L))}" for L in Q_LEVELS]
    x = sel.assign(_dd=sel.ddate.astype("datetime64[ns]")).merge(
        qs.rename(columns={"ddate": "_dd"}), on=["station", "lead_bin", "model", "_dd"], how="left")
    qp = qp.rename(columns={"ddate": "_dd"})
    x = x.merge(qp.rename(columns={c: c + "_pool" for c in qn + ["qn"]}),
                on=["lead_bin", "model", "_dd"], how="left").drop(columns="_dd")
    for c in qn:
        if NO_LOCAL_OBS:   # post-hoc: no line-side observations -> pooled error margin only
            q = x[c + "_pool"].where(x.qn_pool >= Q_MIN_N)
        else:
            q = x[c].where(x.qn >= Q_MIN_N, x[c + "_pool"].where(x.qn_pool >= Q_MIN_N))
        r_cons = x.f_dyn / (1 + q.clip(lower=0))
        r_op = np.fmax(r_cons.fillna(-np.inf), x.f_amb)        # no quantile -> AAR
        x[f"rop_{c}"] = r_op
        x[f"gain_{c}"] = r_op / x.f_amb
        x[f"unsafe_{c}"] = (r_op > 1.05 * x.o_dyn).astype(float)
    x["aar_unsafe"] = (x.f_amb > 1.05 * x.o_dyn).astype(float)
    return x


def trailing_sigma(d, col, by):
    """Trailing-60-day std of error `col`, per `by` + model, known before decision date."""
    d = d.copy()
    d["vdate"] = pd.to_datetime(d.valid_key).dt.normalize()
    g = d.dropna(subset=[col]).groupby(by + ["model", "vdate"])[col].agg(["sum", "count"])
    g["sq"] = d.dropna(subset=[col]).groupby(by + ["model", "vdate"])[col].apply(lambda x: (x ** 2).sum())
    out = []
    for key, gg in g.groupby(level=list(range(len(by) + 1))):
        gg = gg.droplevel(list(range(len(by) + 1)))
        full = gg.reindex(pd.date_range(gg.index.min(), d.decision_time.max().normalize(), freq="D"),
                          fill_value=0).cumsum()
        r = full - full.shift(ROLL_DAYS).fillna(0)
        r = r.shift(1)  # strictly before the decision date
        var = r["sq"] / r["count"] - (r["sum"] / r["count"]) ** 2
        s = np.sqrt(var.clip(lower=0)).where(r["count"] >= MIN_N_ROLL)
        out.append(pd.DataFrame({"ddate": s.index, "sigma": s.values,
                                 **{k: v for k, v in zip(by + ["model"], key)}}))
    return pd.concat(out, ignore_index=True)


def apply_selectors(d, kind, models_cover_a, lead_range_a):
    a, a_scores = best_single(d, kind, lead_range_a, models_cover_a)
    b = best_by_bin(d, kind)
    rc = rolling_choice(d, kind, b)
    key = ["station", "decision_time", "valid_key"]
    base = d[d.model == a][key + ["lead_bin", "regime", "split", "lead_h"]].drop_duplicates(key)
    base = base.merge(rc, on=["station", "lead_bin", "regime", "decision_time"], how="left")
    base["sel_a"] = a
    base["sel_b"] = base.lead_bin.map(b)
    base["sel_c"] = base.sel_c.fillna(base.sel_b)
    cols = [c for c in d.columns if c not in key + ["model", "lead_bin", "regime", "split", "lead_h"]]
    out, n_fallback = {}, {}
    lut = d.set_index(key + ["model"])[cols]
    base = base.reset_index(drop=True)
    for s in ("a", "b", "c"):
        used = base[f"sel_{s}"].copy()
        idx = pd.MultiIndex.from_frame(base[key].assign(model=used))
        got = lut.reindex(idx).reset_index(drop=True)
        miss = got.isna().all(axis=1).values
        n_fallback[s] = int(miss.sum())
        if miss.any() and s != "a":  # selected model has no forecast at this key -> (b) then (a)
            for fb in ("b", "a"):
                if fb == s or not miss.any():
                    continue
                idx2 = pd.MultiIndex.from_frame(base.loc[miss, key].assign(model=base.loc[miss, f"sel_{fb}"]))
                got.iloc[np.where(miss)[0]] = lut.reindex(idx2).values
                used[miss] = base.loc[miss, f"sel_{fb}"]
                miss = got.isna().all(axis=1).values
        sel = pd.concat([base, got], axis=1)[~miss]   # no model has this key: not scorable
        sel["selector"] = s
        sel["model"] = used[~miss].values
        out[s] = sel
    return pd.concat(out.values(), ignore_index=True), dict(a=a, a_scores=a_scores, b=b, n_fallback=n_fallback)


# ----------------------------------------------------------------------------- bootstrap
def weekly(d, cols):
    d = d.copy()
    d["week"] = d.decision_time.dt.to_period("W").astype(str)
    return d.groupby(["selector", "week"])[cols].sum()


def boot(wk, stat, rng):
    """wk: selector x week sums. stat(dict selector->summed Series) -> float. Returns point, lo, hi."""
    weeks = wk.index.get_level_values(1).unique()
    per = {s: wk.xs(s).reindex(weeks, fill_value=0) for s in wk.index.get_level_values(0).unique()}
    point = stat({s: v.sum() for s, v in per.items()})
    vals = []
    for _ in range(NBOOT):
        ix = rng.integers(0, len(weeks), len(weeks))
        vals.append(stat({s: v.iloc[ix].sum() for s, v in per.items()}))
    vals = np.array(vals, float)
    return float(point), float(np.nanpercentile(vals, 2.5)), float(np.nanpercentile(vals, 97.5))


def csi(x):
    den = x["h"] + x["m"] + x["fa"]
    return x["h"] / den if den > 0 else np.nan


# ----------------------------------------------------------------------------- main
def main():
    RES.mkdir(parents=True, exist_ok=True)
    SCORES.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(RNG_SEED)
    sites = sites_table()
    models = sorted(x.stem for x in PAIRS.glob("*.parquet"))
    log, hyp = {}, {}

    # ---------------- Topic 14
    t14s = sites[sites.topic == "T14"].station.unique()
    p = load_pairs(models, t14s, 72)
    el, cov = eligible(p, "t14")
    log["t14_eligible"], log["t14_coverage"] = el, cov
    p = p[p.model.isin(el)]
    if OPT_BC:
        p = bias_correct(p, [("f_t2m", "o_t2m", None, None), ("f_wspd", "o_wspd", 0, None),
                             ("f_cloud", "o_cloud", 0, 1)])
    d = build_t14(p, sites)
    d = pd.concat([d, t14_indicators(d, "dyn")], axis=1)
    d["n"] = 1.0
    d["h"] = d["m"] = d["fa"] = 0.0
    d["regime"] = regime(d)
    d.to_parquet(SCORES / "t14_rows.parquet", index=False)
    cover48 = [m for m in el if d[d.model == m].lead_h.max() >= 48]
    sel, info = apply_selectors(d, "inband", cover48, (1, 48))
    log["t14_selectors"] = info
    # Marginal: selected model's trailing sigma of rel. error; 3e threshold 5%, 4d threshold =
    # 80th percentile of sigma over train-period selector (c) rows
    sig = trailing_sigma(d, "rel_err", ["station", "lead_bin", "regime"])
    sel["ddate"] = sel.decision_time.dt.normalize()
    sel = sel.merge(sig, on=["station", "lead_bin", "regime", "model", "ddate"], how="left")
    sel["marginal_3e"] = (sel.sigma > 0.05).astype(float)
    thr = float(sel[(sel.split == "train") & (sel.selector == "c")].sigma.quantile(MARG_PCTL))
    log["t14_marginal_sigma_threshold_4d"] = thr
    sel["marginal"] = sel["marginal_3e"] if REGISTERED else (sel.sigma > thr).astype(float)
    if not REGISTERED:
        sel = hd1b_ratings(sel, d, rng)
    sel.to_parquet(SCORES / "t14_selected.parquet", index=False)
    te = sel[(sel.split == "test") & sel.lead_h.between(1, 48)]
    cols = [f"{k}{b}" for k in ("miss", "fa") for b in (2, 5, 10)] + ["n", "marginal", "inband"]
    te = te.assign(err5=te.miss5 + te.fa5, err_marg=(te.miss5 + te.fa5) * te.marginal)
    wk = weekly(te[te.selector.isin(["a", "c"])], cols + ["err5", "err_marg"])
    red = boot(wk, lambda x: (x["a"]["miss5"] - x["c"]["miss5"]) / x["a"]["miss5"], rng)
    dfa = boot(wk, lambda x: x["c"]["fa5"] - x["a"]["fa5"], rng)
    fa_a = float(wk.xs("a")["fa5"].sum())
    hyp["HD1"] = dict(
        rel_reduction_unsafe_overrating=red, lost_capacity_diff_hours=dfa, lost_capacity_a=fa_a,
        pass_reduction=red[0] >= 0.10 and red[1] > 0,
        pass_no_increase=dfa[2] <= 0.02 * fa_a,
        counts={s: wk.xs(s)[cols].sum().to_dict() for s in ("a", "c")})
    hyp["HD1"]["pass"] = bool(hyp["HD1"]["pass_reduction"] and hyp["HD1"]["pass_no_increase"])
    for b in (2, 10):
        hyp["HD1"][f"band{b}_rel_reduction"] = boot(
            wk, lambda x, b=b: (x["a"][f"miss{b}"] - x["c"][f"miss{b}"]) / x["a"][f"miss{b}"], rng)
    hyp["marginal_rate_t14"] = float(te[te.selector == "c"].marginal.mean())
    hyp["marginal_rate_t14_rule3e"] = float(te[te.selector == "c"].marginal_3e.mean())
    if not REGISTERED:  # HD1b (amendment 4c)
        qn = [f"q{int(round(100 * L))}" for L in Q_LEVELS]
        gcols = [f"{k}_{c}" for c in qn for k in ("gain", "unsafe")] + ["aar_unsafe", "n"]
        wkb = weekly(te[te.selector.isin(["a", "c"])], gcols)
        main = f"q{int(round(100 * Q_MAIN))}"
        hb = {}
        for c in qn:
            g_c = boot(wkb, lambda x, c=c: x["c"][f"gain_{c}"] / x["c"]["n"] - 1, rng)
            g_a = boot(wkb, lambda x, c=c: x["a"][f"gain_{c}"] / x["a"]["n"] - 1, rng)
            dg = boot(wkb, lambda x, c=c: (x["c"][f"gain_{c}"] / x["c"]["n"])
                      - (x["a"][f"gain_{c}"] / x["a"]["n"]), rng)
            u_c = boot(wkb, lambda x, c=c: x["c"][f"unsafe_{c}"] / x["c"]["n"], rng)
            u_a = boot(wkb, lambda x, c=c: x["a"][f"unsafe_{c}"] / x["a"]["n"], rng)
            hb[c] = dict(gain_c=g_c, gain_a=g_a, gain_diff_c_minus_a=dg, unsafe_c=u_c, unsafe_a=u_a)
        m = hb[main]
        hyp["HD1b"] = dict(levels=hb, main_level=main,
                           aar_unsafe=boot(wkb, lambda x: x["c"]["aar_unsafe"] / x["c"]["n"], rng),
                           pass_gain=bool(m["gain_diff_c_minus_a"][1] > 0),
                           pass_unsafe_abs=bool(m["unsafe_c"][0] <= 0.05),
                           pass_unsafe_rel=bool(m["unsafe_c"][0] <= m["unsafe_a"][0] + 0.005))
        hyp["HD1b"]["pass"] = bool(hyp["HD1b"]["pass_gain"] and hyp["HD1b"]["pass_unsafe_abs"]
                                   and hyp["HD1b"]["pass_unsafe_rel"])
    wk3 = weekly(te[te.selector == "c"], ["err5", "err_marg", "marginal", "n"])
    hyp["HD3_t14"] = boot(wk3, lambda x: x["c"]["err_marg"] / max(x["c"]["err5"], 1)
                          - x["c"]["marginal"] / x["c"]["n"], rng)
    # skill vs lead for every model and selector (test)
    tl = pd.concat([d[d.split == "test"].assign(selector=d.model),
                    sel[sel.split == "test"].assign(selector="sel_" + sel.selector)])
    tl.groupby(["selector", "lead_bin"])[["miss5", "fa5", "inband", "n"]].sum().to_csv(RES / "t14_by_lead.csv")

    # ---------------- Topic 5
    t5w = sites[sites.topic == "T5_wind"].station.unique()
    t5p = sites[sites.topic == "T5_pv"].station.unique()
    for dec, stns, max_lead in (("cutout", t5w, 360), ("icing", t5w, 360), ("pvsnow", t5p, 360),
                                ("crane", t5w, 360)):
        if ONLY and dec not in ONLY.split(","):
            continue
        p = load_pairs(models, stns, max_lead)
        el, cov = eligible(p, dec)
        log[f"{dec}_eligible"], log[f"{dec}_coverage"] = el, cov
        p = p[p.model.isin(el)]
        # trailing sigmas of the deciding variables (amendment 3e), per site x lead bin x model
        pe = p.assign(valid_key=p.valid_time, e_wspd=p.f_wspd - p.o_wspd, e_gust=p.f_gust - p.o_gust,
                      e_t=p.f_t2m - p.o_t2m, e_rh=p.f_rh - p.o_rh)
        sigs = None
        for col in {"cutout": ["e_gust"], "icing": ["e_t", "e_rh"], "crane": ["e_wspd", "e_gust"],
                    "pvsnow": []}[dec]:
            sg = trailing_sigma(pe, col, ["station", "lead_bin"]).rename(
                columns={"sigma": "sigma_" + col[2:]})
            sigs = sg if sigs is None else sigs.merge(sg, on=["ddate", "station", "lead_bin", "model"], how="outer")
        if dec == "crane":
            d = crane_days(p, sites, sigs)
        else:
            pp, ev = hourly_events(p, sites)
            f_ev, o_ev = ev[dec][0], ev[dec][1]
            ok = pp[NEEDS[dec]].notna().all(axis=1) & (o_ev.notna() if hasattr(o_ev, "notna") else True)
            obs_ok = {"cutout": pp.o_gust.notna(), "icing": pp.o_t2m.notna() & pp.o_rh.notna(),
                      "pvsnow": pp.o_t2m.notna()}[dec]
            d = pp[ok & obs_ok].assign(f_event=f_ev[ok & obs_ok], o_event=o_ev[ok & obs_ok])
        d = pd.concat([d.reset_index(drop=True), csi_indicators(d.f_event.reset_index(drop=True),
                                                                d.o_event.reset_index(drop=True))], axis=1)
        d["n"], d["inband"] = 1.0, 0.0
        if dec in ("cutout", "icing"):
            d["ddate"] = d.decision_time.dt.normalize()
            d = d.merge(sigs, on=["ddate", "station", "lead_bin", "model"], how="left")
            if dec == "cutout":
                d["marginal"] = ((d.f_gust - 25).abs() <= d.sigma_gust).astype(float)
            else:
                tc = d.f_t2m - 273.15
                near_edge = ((tc + 5).abs() <= d.sigma_t) | ((tc - 1).abs() <= d.sigma_t)
                in_band = (tc >= -5 - d.sigma_t) & (tc <= 1 + d.sigma_t)
                d["marginal"] = (near_edge | (in_band & ((d.f_rh - 90).abs() <= d.sigma_rh))).astype(float)
        elif dec == "pvsnow":
            d["marginal"] = np.nan  # categorical only; not part of HD3 (amendment 3e)
        if "f_wspd" in d.columns:
            d["regime"] = regime(d)
        else:
            d["regime"] = regime(d.assign(f_wspd=d.f_meanw))
        n_train_events = int(d[(d.split == "train")].drop_duplicates(["station", "valid_key"]).o_event.sum())
        log[f"{dec}_train_obs_events"] = n_train_events
        cover72 = [m for m in el if d[d.model == m].lead_h.max() >= 72]
        sel, info = apply_selectors(d, "csi", cover72, (1, 72))
        log[f"{dec}_selectors"] = info
        sel.to_parquet(SCORES / f"{dec}_selected.parquet", index=False)
        d.to_parquet(SCORES / f"{dec}_rows.parquet", index=False)
        te = sel[sel.split == "test"]
        # POD/FAR/CSI/bias by model and selector, per lead bin
        allm = pd.concat([d[d.split == "test"].assign(selector=d.model), te.assign(selector="sel_" + te.selector)])
        g = allm.groupby(["selector", "lead_bin"])[["h", "m", "fa", "cn"]].sum()
        g["POD"] = g.h / (g.h + g.m)
        g["FAR"] = g.fa / (g.h + g.fa)
        g["CSI"] = g.h / (g.h + g.m + g.fa)
        g["bias"] = (g.h + g.fa) / (g.h + g.m)
        # bootstrap CI for CSI per selector x bin
        cis = []
        for (s, lb), _ in g.iterrows():
            sub = allm[(allm.selector == s) & (allm.lead_bin == lb)].assign(selector="x")
            w = weekly(sub, ["h", "m", "fa"])
            cis.append(boot(w, lambda x: csi(x["x"]), rng)[1:])
        g[["CSI_lo", "CSI_hi"]] = cis
        g.round(4).to_csv(RES / f"{dec}_by_lead.csv")
        if dec in ("crane", "icing"):
            t = te[te.lead_h.between(1, 72) & te.selector.isin(["a", "c"])]
            wk = weekly(t, ["h", "m", "fa"])
            r = boot(wk, lambda x: csi(x["c"]) - csi(x["a"]), rng)
            hyp[f"HD2_{dec}"] = dict(csi_diff_c_minus_a=r, pass_=bool(r[1] > 0),
                                     csi_a=csi(wk.xs("a").sum()), csi_c=csi(wk.xs("c").sum()))
        if dec in ("cutout", "icing", "crane"):
            t3 = te[(te.selector == "c")].assign(err=te.m + te.fa)
            t3 = t3.assign(err_marg=t3.err * t3.marginal)
            w3 = weekly(t3, ["err", "err_marg", "marginal", "n"])
            hyp[f"HD3_{dec}"] = boot(w3, lambda x: x["c"]["err_marg"] / max(x["c"]["err"], 1)
                                     - x["c"]["marginal"] / x["c"]["n"], rng)
            hyp[f"marginal_rate_{dec}"] = float(t3.marginal.mean())
        if dec == "cutout" and n_train_events < 30:
            hyp["cutout_note"] = f"insufficient sample: {n_train_events} train events (< 30)"
    log["options"] = dict(bias_correction=OPT_BC, obs_wind_floor=OPT_OBSFLOOR, only=ONLY, sens_tag=SENS_TAG,
                          wind_scale=WIND_SCALE, wind_angle=WIND_ANGLE, no_local_obs=NO_LOCAL_OBS)
    if ONLY:
        (RES / "hypotheses.json").write_text(json.dumps(hyp, indent=2, default=str))
        (RES / "run_log.json").write_text(json.dumps(log, indent=2, default=str))
        return
    # HD3 overall (amendment 3e): T14 pass and >= 2 of 3 T5 decisions with enough events
    t5_ok = [k for k in ("cutout", "icing", "crane")
             if not (k == "cutout" and "cutout_note" in hyp)]
    t5_pass = sum(hyp[f"HD3_{k}"][1] > 0 for k in t5_ok)
    hyp["HD3"] = dict(t14=hyp["HD3_t14"], t5_decisions_scored=t5_ok, t5_passed=int(t5_pass),
                      pass_=bool(hyp["HD3_t14"][1] > 0 and t5_pass >= 2))
    hyp["HD2"] = dict(pass_=bool(hyp["HD2_crane"]["pass_"] and hyp["HD2_icing"]["pass_"]))
    (RES / "hypotheses.json").write_text(json.dumps(hyp, indent=2, default=str))
    (RES / "run_log.json").write_text(json.dumps(log, indent=2, default=str))
    print(json.dumps(hyp, indent=2, default=str))


if __name__ == "__main__":
    main()
