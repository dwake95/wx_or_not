#!/usr/bin/env python3
"""
D-3 step 2: forecast/observation pairs at decision time only (PREREG §3-4).

For every model, decision time D and site:
  * run = runs_selected.csv[D] (latest run R with R + latency <= D);
    if R has no data for that site, the next-older fetched run is used (never a newer one).
  * lead_h = valid_time - D, kept for 1 <= lead_h <= 360
  * the observation is the QC'd hourly ASOS value at valid_time (fetch_obs.py)

Storage: the instructions' long table hindcast.pairs(site, valid_time, model, model_version,
run_time, lead_h, variable, fcst, obs) is held in *wide* form (one row per
site x model x decision x valid_time, columns f_<var> / o_<var>). That's the same content,
about 10x smaller. `to_long()` produces the long form when it's needed.

Output: /mnt/nas/weather-data/hindcast/pairs/<MODEL>.parquet
        docs/hindcast/PAIRS_SUMMARY.md
"""
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
NAS = Path("/mnt/nas/weather-data/hindcast")
FC, OBS, OUT = NAS / "fcst", NAS / "obs" / "obs_hourly.parquet", NAS / "pairs"
VARS = ["t2m", "td2m", "rh", "wspd", "gust", "cloud", "swdown", "precip", "p_snow", "p_fzra", "p_ip"]
MAX_LEAD = 360


def obs_flags(wx: pd.Series) -> pd.DataFrame:
    w = wx.fillna("").astype(str)
    # falling snow / snow grains, not blowing snow (BLSN) or drifting snow (DRSN)
    snow = w.apply(lambda s: any(re.fullmatch(r"[-+]?(VC)?(SH|TS|FZ)?(RA|DZ)?(SN|SG)(RA|DZ|PL)?", t)
                                 for t in s.split()))
    fzra = w.str.contains("FZRA|FZDZ", regex=True)
    ip = w.apply(lambda s: any(re.fullmatch(r"[-+]?(SH|TS|FZ)?(RA|DZ|SN)?PL(RA|SN)?", t) for t in s.split()))
    fzfg = w.str.contains("FZFG")
    return pd.DataFrame({"o_snow": snow.astype(float), "o_fzra": fzra.astype(float),
                         "o_ip": ip.astype(float), "o_fzfg": fzfg.astype(float)})


def load_obs():
    o = pd.read_parquet(OBS)
    o["valid_time"] = pd.to_datetime(o["valid_time"], utc=True).dt.tz_localize(None)
    flags = obs_flags(o["wxcodes"])
    o = pd.concat([o.reset_index(drop=True), flags], axis=1)
    keep = {"t2m": "o_t2m", "td2m": "o_td2m", "rh": "o_rh", "wspd": "o_wspd", "gust": "o_gust",
            "cloud": "o_cloud", "vis": "o_vis"}
    o = o.rename(columns=keep)
    return o[["station", "valid_time", *keep.values(), "gust_reported", "o_snow", "o_fzra", "o_ip", "o_fzfg"]]


def build_model(model, obs):
    d = FC / model
    runs = pd.read_csv(d / "runs_selected.csv", parse_dates=["decision_time", "run_time"])
    f = pd.concat((pd.read_parquet(p) for p in sorted(d.glob("*.parquet"))), ignore_index=True)
    f["init_time"] = pd.to_datetime(f["init_time"])
    have = f.groupby(["station", "init_time"]).size().rename("n").reset_index()
    fetched = np.array(sorted(f.init_time.unique()))
    stations = f.station.unique()
    rows, fallbacks = [], 0
    have_set = set(zip(have.station, have.init_time))
    for D, R in zip(runs.decision_time, runs.run_time):
        for s in stations:
            r = R
            if (s, r) not in have_set:  # fall back to next-older fetched run
                older = fetched[fetched < np.datetime64(r)]
                older = [x for x in older[::-1][:8] if (s, pd.Timestamp(x)) in have_set]
                if not older:
                    continue
                r = pd.Timestamp(older[0])
                fallbacks += 1
            rows.append((D, s, r))
    sel = pd.DataFrame(rows, columns=["decision_time", "station", "init_time"])
    p = sel.merge(f, on=["station", "init_time"], how="inner")
    p["lead_h"] = (p["valid_time"] - p["decision_time"]) / pd.Timedelta(hours=1)
    p = p[(p.lead_h >= 1) & (p.lead_h <= MAX_LEAD)]
    assert (p.init_time <= p.decision_time).all(), "leak: run after decision time"
    p = p.rename(columns={v: f"f_{v}" for v in VARS}).rename(columns={"init_time": "run_time"})
    p = p.merge(obs, on=["station", "valid_time"], how="left")
    OUT.mkdir(parents=True, exist_ok=True)
    p.to_parquet(OUT / f"{model}.parquet", index=False)
    return dict(model=model, decisions=runs.decision_time.nunique(), rows=len(p),
                with_obs=int(p.o_t2m.notna().sum()), fallbacks=fallbacks,
                first=str(p.decision_time.min())[:16], last=str(p.decision_time.max())[:16],
                versions=", ".join(sorted(p.model_version.dropna().unique())))


def to_long(p: pd.DataFrame) -> pd.DataFrame:
    """Long form hindcast.pairs(site, valid_time, model, model_version, run_time, lead_h, variable, fcst, obs)."""
    pairs = [("t2m", "t2m"), ("td2m", "td2m"), ("rh", "rh"), ("wspd", "wspd"), ("gust", "gust"),
             ("cloud", "cloud"), ("p_snow", "snow"), ("p_fzra", "fzra"), ("p_ip", "ip")]
    key = ["station", "valid_time", "model", "model_version", "run_time", "decision_time", "lead_h"]
    out = []
    for fv, ov in pairs:
        x = p[key + [f"f_{fv}", f"o_{ov}"]].rename(columns={f"f_{fv}": "fcst", f"o_{ov}": "obs"})
        x["variable"] = fv
        out.append(x)
    return pd.concat(out, ignore_index=True).rename(columns={"station": "site"})


def main():
    models = sys.argv[1:] or sorted(x.name for x in FC.iterdir() if (x / "runs_selected.csv").exists())
    obs = load_obs()
    summ = [build_model(m, obs) for m in models]
    s = pd.DataFrame(summ)
    print(s.to_string(index=False))
    (REPO / "docs/hindcast/PAIRS_SUMMARY.md").write_text(
        "# Pair build summary (D-3)\n\nGenerated by `scripts/hindcast/build_pairs.py`.\n\n"
        "`fallbacks` = site × decision cases where the selected run was missing in the archive "
        "and the next-older run was used.\n\n" + s.to_markdown(index=False) + "\n")


if __name__ == "__main__":
    main()
