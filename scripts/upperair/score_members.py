"""N-29: bias correction, skill weights and the sounding-variable test for the multi-model member set
(design fixed in docs/upperair/PREREG_N29.md before scoring).

Reads the member point values cached by fetch_members.py and the IGRA2 soundings; writes
  exports/upperair/n29_v1/bias.csv            member x lead x level x variable bias (training)
  exports/upperair/n29_v1/weights.csv         hold-out run x lead x member weight (30-day trailing)
  exports/upperair/n29_v1/best_member.csv     method (a): best member per lead (training)
  exports/upperair/n29_v1/scores_sounding.csv per-case CRPS / absolute error on the 8 variables
  exports/upperair/n29_v1/holdout_cases.jsonl sounding and bias-corrected member profiles for the
                                              hold-out cases (read by eoir-tda for the outcome test)
  exports/upperair/n29_v1/members.json        levels, grid, latency per member (for MEMBERS.md)
Usage: python scripts/upperair/score_members.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_members import CACHE, LEADS, MEMBERS, PLEV, RUN_DAYS  # noqa: E402
from score_upperair import (EPS, RAW, es_hpa, inversion, q_from_td, read_igra,  # noqa: E402
                            refractivity_optical, td_from_rh)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "exports/upperair/n29_v1"
HOLDOUT_FROM = datetime(2025, 10, 1, tzinfo=timezone.utc)
WINDOW = timedelta(days=30)
MIN_CASES = 10
VARS = ["N_grad_sfc_925", "inv_strength", "inv_base", "pwat", "T925", "Td925", "T850", "Td850"]
BRACKET_HPA = 50.0
G0 = 9.80665
N_BOOT, SEED = 2000, 20261209


# ------------------------------------------------------------------ profiles
def td_from_q(q, p):
    e = q * p / (EPS + (1 - EPS) * q)
    a = np.log(np.maximum(e, 1e-6) / 6.112)
    return 243.5 * a / (17.67 - a)


def member_profile(m: dict, elev: float) -> dict | None:
    """Common profile: surface (p, T, Td in C, z = station elevation) and levels above ground."""
    try:
        ps = m["sp:surface:0"] / 100.0
        Ts = m["2t:heightAboveGround:2"] - 273.15
        Tds = (m["2d:heightAboveGround:2"] - 273.15) if "2d:heightAboveGround:2" in m \
            else float(td_from_rh(Ts, m["2r:heightAboveGround:2"]))
    except KeyError:
        return None
    P, Z, T, TD = [], [], [], []
    for L in PLEV:
        kt = f"t:isobaricInhPa:{L}"
        if kt not in m or L >= ps:
            continue
        Tl = m[kt] - 273.15
        if f"r:isobaricInhPa:{L}" in m:
            Tdl = float(td_from_rh(Tl, m[f"r:isobaricInhPa:{L}"]))
        elif f"q:isobaricInhPa:{L}" in m:
            Tdl = float(td_from_q(m[f"q:isobaricInhPa:{L}"], L))
        else:
            continue
        z = m.get(f"gh:isobaricInhPa:{L}", m.get(f"z:isobaricInhPa:{L}", np.nan) / G0)
        P.append(L); Z.append(z); T.append(Tl); TD.append(min(Tdl, Tl))
    if len(P) < 3:
        return None
    return dict(ps=ps, Ts=Ts, Tds=min(Tds, Ts), elev=elev, p=np.array(P, float), z=np.array(Z, float),
                T=np.array(T, float), Td=np.array(TD, float))


def sonde_profile(s: dict) -> dict | None:
    isf = np.nonzero(s["surf"])[0]
    if not len(isf) or not np.isfinite(s["Td"][isf[0]]):
        return None
    k = isf[0]
    above = (s["p"] < s["p"][k]) & (s["p"] >= 300)
    z = s["z"].copy()
    return dict(ps=float(s["p"][k]), Ts=float(s["T"][k]), Tds=float(s["Td"][k]), elev=s["elev"],
                p=s["p"][above], z=z[above], T=s["T"][above], Td=s["Td"][above])


def at(prof, L, var):
    """ln-p interpolation of a level variable between bracketing levels at most 50 hPa apart,
    with the surface as the lowest level (the N-23 rule)."""
    sv = {"T": prof["Ts"], "Td": prof["Tds"], "z": prof["elev"]}[var]
    p = np.r_[prof["ps"], prof["p"]]
    v = np.r_[sv, prof[var]]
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


def variables(prof) -> dict:
    Ns = refractivity_optical(prof["Ts"] + 273.15, q_from_td(prof["Tds"], prof["ps"]), prof["ps"])
    T9, Td9, z9 = at(prof, 925, "T"), at(prof, 925, "Td"), at(prof, 925, "z")
    N9 = refractivity_optical(T9 + 273.15, q_from_td(Td9, 925.0), 925.0)
    grad = (N9 - Ns) / ((z9 - prof["elev"]) / 1000.0)
    okz = np.isfinite(prof["z"]) & np.isfinite(prof["T"])
    inv = inversion(np.r_[2.0, prof["z"][okz] - prof["elev"]], np.r_[prof["Ts"], prof["T"][okz]])
    okq = np.isfinite(prof["Td"]) & (prof["p"] >= 500)
    pp = np.r_[prof["ps"], prof["p"][okq]]
    qq = q_from_td(np.r_[prof["Tds"], prof["Td"][okq]], pp)
    if pp.min() > 520:          # humidity must reach near 500 hPa
        pw = np.nan
    else:
        pw = float(np.trapezoid(qq[::-1], pp[::-1] * 100.0) / G0)
    return dict(N_grad_sfc_925=grad, inv_strength=inv[1] if inv else 0.0, inv_base=inv[0] if inv else np.nan,
                pwat=pw, T925=T9, Td925=Td9, T850=at(prof, 850, "T"), Td850=at(prof, 850, "Td"))


def corrected(prof, bias: dict):
    """Subtract the member's training bias (by level and lead) from T and Td."""
    out = {k: (v.copy() if isinstance(v, np.ndarray) else v) for k, v in prof.items()}
    bT, bD = bias.get(("2m", "T"), 0.0), bias.get(("2m", "Td"), 0.0)
    out["Ts"] = prof["Ts"] - bT
    out["Tds"] = min(prof["Tds"] - bD, out["Ts"])
    for i, L in enumerate(prof["p"]):
        out["T"][i] = prof["T"][i] - bias.get((int(L), "T"), 0.0)
        out["Td"][i] = min(prof["Td"][i] - bias.get((int(L), "Td"), 0.0), out["T"][i])
    return out


# ------------------------------------------------------------------ scoring helpers
def crps_weighted(x, w, y):
    x, w = np.asarray(x, float), np.asarray(w, float)
    ok = np.isfinite(x)
    if not ok.any() or not np.isfinite(y):
        return np.nan
    x, w = x[ok], w[ok] / w[ok].sum()
    return float(np.sum(w * np.abs(x - y)) - 0.5 * np.sum(w[:, None] * w[None, :] * np.abs(x[:, None] - x[None, :])))


def skill_S(err: pd.DataFrame) -> pd.Series:
    """S_m = mean over variables of MSE_mk / median_m MSE_mk (err: rows member, columns VARS)."""
    mse = err.groupby("member")[VARS].apply(lambda d: (d ** 2).mean())
    rel = mse / mse.median(axis=0)
    return rel.mean(axis=1, skipna=True)


def boot_ci(df, col, by="run"):
    rng = np.random.default_rng(SEED)
    g = df.groupby(by)[col].agg(["sum", "count"])
    runs = g.index.to_numpy()
    vals = []
    for _ in range(N_BOOT):
        pick = g.loc[rng.choice(runs, runs.size)]
        vals.append(pick["sum"].sum() / pick["count"].sum())
    return float(df[col].mean()), float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


# ------------------------------------------------------------------ main
def load():
    sel = json.loads((ROOT / "docs/upperair/SITES_selected.json").read_text())["selected"]
    st = {s["id"]: s for s in sel.values() if s}
    elev = {}
    for line in (RAW / "igra2-station-list.txt").read_text().splitlines():
        parts = line.split()
        if parts and parts[0] in st:
            elev[parts[0]] = float(parts[3])
    sondes = {sid: read_igra(sid, elev[sid], years=(2025, 2026)) for sid in st}
    cases = []          # one row per (site, run day, lead, member) with raw profiles
    meta = {}
    for name, m in MEMBERS.items():
        lat = []
        for d in RUN_DAYS:
            for L in m["leads"]:
                f = CACHE / name / f"{d:%Y%m%d%H}_f{L:03d}.json"
                if not f.exists():
                    continue
                g = json.loads(f.read_text())
                mm = g.get("_meta", {})
                if mm.get("last_modified") and L == 24:   # hours from run time to the +24 h file
                    lat.append((datetime.fromisoformat(mm["last_modified"])
                                - datetime.fromisoformat(mm["run"])).total_seconds() / 3600)
                vt = d + timedelta(hours=L)
                for sid in st:
                    s = sondes[sid].get(vt)
                    if s is None or sid not in g:
                        continue
                    prof = member_profile(g[sid], elev[sid])
                    if prof is None:
                        continue
                    cases.append(dict(site=sid, run=d, lead=L, valid=vt, member=name, prof=prof,
                                      grid=g[sid].get("_grid")))
        meta[name] = dict(levels=sorted({int(x) for c in cases if c["member"] == name for x in c["prof"]["p"]},
                                        reverse=True),
                          files_available_h_after_run_median=float(np.median(lat)) if lat else None)
    snd = {}
    for c in cases:
        k = (c["site"], c["valid"])
        if k not in snd:
            sp = sonde_profile(sondes[c["site"]][c["valid"]])
            snd[k] = sp
    cases = [c for c in cases if snd[(c["site"], c["valid"])] is not None]
    return cases, snd, meta


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cases, snd, meta = load()
    print(f"{len(cases)} member-cases, {sum(v is not None for v in snd.values())} soundings", flush=True)
    # ---- bias (training runs only), by member, lead, level, variable
    rows = []
    for c in cases:
        if c["run"] >= HOLDOUT_FROM:
            continue
        s, p = snd[(c["site"], c["valid"])], c["prof"]
        rows.append(dict(member=c["member"], lead=c["lead"], level="2m", var="T", err=p["Ts"] - s["Ts"]))
        rows.append(dict(member=c["member"], lead=c["lead"], level="2m", var="Td", err=p["Tds"] - s["Tds"]))
        for i, L in enumerate(p["p"]):
            for v, arr in (("T", p["T"]), ("Td", p["Td"])):
                o = at(s, L, v)
                if np.isfinite(o):
                    rows.append(dict(member=c["member"], lead=c["lead"], level=str(int(L)), var=v, err=arr[i] - o))
    B = pd.DataFrame(rows).groupby(["member", "lead", "level", "var"])["err"].agg(["mean", "std", "count"]).reset_index()
    B.to_csv(OUT / "bias.csv", index=False)
    bias = {(r.member, r.lead): {} for r in B.itertuples()}
    for r in B.itertuples():
        if r.count >= MIN_CASES:
            bias[(r.member, r.lead)][(r.level if r.level == "2m" else int(r.level), r.var)] = r.mean
    # ---- corrected profiles and variable errors per case
    sv = {k: variables(v) for k, v in snd.items() if v is not None}
    E = []
    for c in cases:
        c["corr"] = corrected(c["prof"], bias.get((c["member"], c["lead"]), {}))
        c["vars"] = variables(c["corr"])
        o = sv[(c["site"], c["valid"])]
        E.append(dict(site=c["site"], run=c["run"], lead=c["lead"], valid=c["valid"], member=c["member"],
                      **{k: c["vars"][k] - o[k] for k in VARS}))
    E = pd.DataFrame(E)
    E.to_csv(OUT / "errors_corrected.csv", index=False)
    # ---- method (a): best member per lead on the training period
    train = E[E.run < HOLDOUT_FROM]
    S_train = {L: skill_S(train[train.lead == L]) for L in LEADS}
    best = {L: S_train[L].idxmin() for L in LEADS}
    pd.DataFrame([dict(lead=L, best=best[L], **{f"S_{m}": v for m, v in S_train[L].items()}) for L in LEADS]
                 ).to_csv(OUT / "best_member.csv", index=False)
    print("best member per lead:", best, flush=True)
    # ---- weights per hold-out run and lead (trailing 30 days by valid time)
    W = []
    hold_days = [d for d in RUN_DAYS if d >= HOLDOUT_FROM]
    for d in hold_days:
        for L in LEADS:
            win = E[(E.lead == L) & (E.valid < d) & (E.valid >= d - WINDOW)]
            S = skill_S(win) if len(win) else pd.Series(dtype=float)
            n = win.groupby("member").size()
            avail = sorted({c for c in E[(E.run == d) & (E.lead == L)].member})
            ws = {}
            for m in avail:
                Sm = S.get(m, np.nan) if n.get(m, 0) >= MIN_CASES else np.nan
                if not np.isfinite(Sm):
                    Sm = S_train[L].get(m, np.nan)
                ws[m] = 1.0 / Sm if np.isfinite(Sm) and Sm > 0 else 0.0
            tot = sum(ws.values())
            for m in avail:
                W.append(dict(run=d, lead=L, member=m, weight=ws[m] / tot if tot else 1.0 / len(avail),
                              n_window=int(n.get(m, 0))))
    W = pd.DataFrame(W)
    W.to_csv(OUT / "weights.csv", index=False)
    # ---- sounding-variable scores on the hold-out
    wk = {(r.run, r.lead, r.member): r.weight for r in W.itertuples()}
    by_case = {}
    for c in cases:
        if c["run"] >= HOLDOUT_FROM:
            by_case.setdefault((c["site"], c["run"], c["lead"]), []).append(c)
    R = []
    lines = []
    for (site, d, L), cs in sorted(by_case.items(), key=lambda kv: (kv[0][1], kv[0][2], kv[0][0])):
        o = sv[(site, cs[0]["valid"])]
        names = [c["member"] for c in cs]
        wb = np.array([wk.get((d, L, n), 0.0) for n in names])
        we = np.ones(len(cs)) / len(cs)
        a = next((c for c in cs if c["member"] == best[L]), None)
        for k in VARS:
            x = np.array([c["vars"][k] for c in cs])
            R.append(dict(site=site, run=d, lead=L, var=k, n_members=len(cs), best_available=a is not None,
                          ae_a=abs(a["vars"][k] - o[k]) if a is not None else np.nan,
                          crps_b=crps_weighted(x, wb, o[k]), crps_c=crps_weighted(x, we, o[k])))
        sp = snd[(site, cs[0]["valid"])]
        enc = lambda p: dict(ps=p["ps"], Ts=p["Ts"], Tds=p["Tds"], elev=p["elev"], p=p["p"].tolist(),
                             z=p["z"].tolist(), T=p["T"].tolist(), Td=p["Td"].tolist())
        lines.append(json.dumps(dict(site=site, run=d.isoformat(), lead=L, valid=cs[0]["valid"].isoformat(),
                                     best=best[L], sonde=enc(sp),
                                     members={c["member"]: dict(weight=float(wk.get((d, L, c["member"]), 0.0)),
                                                                profile=enc(c["corr"])) for c in cs}),
                                default=lambda v: None if (isinstance(v, float) and not np.isfinite(v)) else float(v)))
    R = pd.DataFrame(R)
    R.to_csv(OUT / "scores_sounding.csv", index=False)
    (OUT / "holdout_cases.jsonl").write_text("\n".join(lines) + "\n")
    summ = []
    for k in VARS:
        d = R[(R["var"] == k) & R.best_available].dropna(subset=["ae_a", "crps_b", "crps_c"]).copy()
        d["b_minus_a"] = d.crps_b - d.ae_a
        d["b_minus_c"] = d.crps_b - d.crps_c
        mba, lo, hi = boot_ci(d, "b_minus_a")
        mbc, lo2, hi2 = boot_ci(d, "b_minus_c")
        summ.append(dict(var=k, n=len(d), ae_a=d.ae_a.mean(), crps_b=d.crps_b.mean(), crps_c=d.crps_c.mean(),
                         b_minus_a=mba, b_minus_a_lo=lo, b_minus_a_hi=hi, b_minus_c=mbc, b_minus_c_lo=lo2,
                         b_minus_c_hi=hi2))
    S = pd.DataFrame(summ)
    S.to_csv(OUT / "summary_sounding.csv", index=False)
    print(S.to_string(index=False), flush=True)
    for m, v in meta.items():
        v["grid_points"] = sorted({tuple(c["grid"]) for c in cases if c["member"] == m and c["grid"]})
    (OUT / "members.json").write_text(json.dumps(dict(members=meta, best=best,
                                                      n_holdout_cases=len(by_case)), indent=1, default=str))


if __name__ == "__main__":
    main()
