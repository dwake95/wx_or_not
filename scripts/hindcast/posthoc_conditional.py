#!/usr/bin/env python3
"""
POST-HOC analysis (not pre-registered; requested 2026-12-07 after the test-period run).
Where does the HD1b capacity gain fall in time? Selector (c), test period, 1-48 h, 95% level.

  1. gain and unsafe rate in each site's balancing-authority top-10% demand hours (EIA-930)
  2. gain in each site's top-10% observed-temperature hours
  3. gain by local hour of day
  4. gain if other equipment caps the rating at 1.1 / 1.2 / 1.3 x the ambient-adjusted rating

Site -> balancing authority: the most common "Balancing Authority Code" among the 10 nearest
EIA-860 (2025) plants within 50 km of the station.
Wholesale prices / congestion: not in EIA-930; not analysed here.

Inputs : /mnt/nas/weather-data/hindcast/scores/t14_selected.parquet (score_hindcast.py)
         /mnt/nas/weather-data/hindcast/raw/eia930/EIA930_BALANCE_2026_*.csv (EIA grid monitor)
         /mnt/nas/weather-data/hindcast/raw/siting/eia8602025.zip
Outputs: docs/hindcast/results/posthoc/*.csv, POSTHOC.md
"""
import io
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
NAS = Path("/mnt/nas/weather-data/hindcast")
OUT = REPO / "docs/hindcast/results/posthoc"
EIA930 = NAS / "raw/eia930"
SEED, NBOOT = 20261204, 1000


def site_ba(sites):
    z = zipfile.ZipFile(NAS / "raw/siting/eia8602025.zip")
    name = next(n for n in z.namelist() if n.startswith("2___Plant"))
    pl = pd.read_excel(io.BytesIO(z.read(name)), header=1)
    for c in ("Latitude", "Longitude"):
        pl[c] = pd.to_numeric(pl[c], errors="coerce")
    pl["Balancing Authority Code"] = pl["Balancing Authority Code"].astype(str).str.strip().replace("", np.nan)
    pl = pl.dropna(subset=["Latitude", "Longitude", "Balancing Authority Code"])
    lat0, lon0 = np.radians(pl.Latitude.values.astype(float)), np.radians(pl.Longitude.values.astype(float))
    rows = []
    for _, s in sites.iterrows():
        la, lo = np.radians(s.lat), np.radians(s.lon)
        d = 6371 * 2 * np.arcsin(np.sqrt(np.sin((lat0 - la) / 2) ** 2
                                         + np.cos(la) * np.cos(lat0) * np.sin((lon0 - lo) / 2) ** 2))
        idx = np.argsort(d)[:10]
        near = pl.iloc[idx][d[idx] <= 50]
        if near.empty:
            rows.append(dict(station=s.station, ba=None, agree=np.nan, nearest_km=float(d[idx[0]])))
            continue
        vc = near["Balancing Authority Code"].value_counts()
        rows.append(dict(station=s.station, ba=vc.index[0], agree=vc.iloc[0] / len(near),
                         n_plants=len(near), nearest_km=float(d[idx[0]])))
    return pd.DataFrame(rows)


def load_demand():
    parts = []
    for f in sorted(EIA930.glob("EIA930_BALANCE_2026_*.csv")):
        d = pd.read_csv(f, usecols=["Balancing Authority", "UTC Time at End of Hour", "Demand (MW)",
                                    "Demand (MW) (Adjusted)"], thousands=",", low_memory=False)
        parts.append(d)
    d = pd.concat(parts)
    d.columns = ["ba", "hour_end_utc", "demand", "demand_adj"]
    d["hour_end_utc"] = pd.to_datetime(d.hour_end_utc, format="%m/%d/%Y %I:%M:%S %p")
    d["demand"] = d.demand_adj.fillna(d.demand)
    return d[["ba", "hour_end_utc", "demand"]].dropna()


def block_ci(x, col, rng):
    """95% CI of mean(col) with 7-day blocks (PREREG §8 style)."""
    wk = x.groupby(x.decision_time.dt.to_period("W"))[col].agg(["sum", "size"])
    s, n = wk["sum"].values, wk["size"].values
    bs = []
    for _ in range(NBOOT):
        i = rng.integers(0, len(wk), len(wk))
        bs.append(s[i].sum() / n[i].sum())
    return float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))


def summarize(x, label, rng):
    lo, hi = block_ci(x, "g", rng)
    return dict(subset=label, hours=len(x), mean_gain=x.g.mean(), gain_lo=lo, gain_hi=hi,
                median_gain=x.g.median(), share_no_gain=(x.g <= 0.001).mean(),
                unsafe_rate=x.unsafe.mean())


SENS = [("baseline (registered HD1b)", ""), ("wind 45 deg to line", "angle45"),
        ("wind 20 deg to line", "angle20"), ("sheltered span: wind x0.8", "wind08"),
        ("sheltered span: wind x0.6", "wind06"), ("no line-side observations", "nolocal"),
        ("combined: 45 deg, x0.8, no line-side obs", "combined")]


def sensitivity_table():
    """Reads score_hindcast.py sensitivity runs (HINDCAST_SENS_TAG=...)."""
    import json
    rows = []
    for name, tag in SENS:
        f = REPO / "docs/hindcast/results" / ("sensitivity/" + tag if tag else "") / "hypotheses.json"
        if not f.exists():
            continue
        b = json.loads(f.read_text())["HD1b"]
        r = dict(case=name)
        for lv in ("q99", "q95", "q90"):
            m = b["levels"][lv]
            r[f"gain {lv}"] = f"{100 * m['gain_c'][0]:.1f}% ({100 * m['gain_c'][1]:.1f}-{100 * m['gain_c'][2]:.1f})"
            r[f"unsafe {lv}"] = f"{100 * m['unsafe_c'][0]:.1f}%"
        r["AAR unsafe"] = f"{100 * b['aar_unsafe'][0]:.2f}%"
        rows.append(r)
    if not rows:
        return []
    t = pd.DataFrame(rows)
    t.to_csv(OUT / "sensitivity_hd1b.csv", index=False)
    return ["## Sensitivity of the capacity gain to line-side assumptions", "",
            "Each case reruns the Topic 14 test-period scoring with one assumption changed "
            "(`HINDCAST_SENS_TAG` runs of `score_hindcast.py`). Wind angle applies to forecast and "
            "observed ratings at every hour; the ambient-adjusted rating keeps the IEEE 0.61 m/s "
            "perpendicular convention, so its own unsafe rate rises in those cases.", "",
            t.to_markdown(index=False), ""]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)
    sites = pd.read_csv(REPO / "data/hindcast/sites.csv")
    t14 = sites[sites.topic == "T14"].drop_duplicates("station")
    ba = site_ba(t14)
    ba.to_csv(OUT / "site_balancing_authority.csv", index=False)

    s = pd.read_parquet(NAS / "scores/t14_selected.parquet",
                        columns=["selector", "split", "lead_h", "station", "decision_time", "valid_time",
                                 "o_t2m", "gain_q95", "unsafe_q95", "rop_q95", "f_amb"])
    x = s[(s.selector == "c") & (s.split == "test") & s.lead_h.between(1, 48)].copy()
    x["g"] = x.gain_q95 - 1
    x["unsafe"] = x.unsafe_q95
    x = x.merge(ba[["station", "ba"]], on="station", how="left")

    res = [summarize(x, "all test hours", rng)]
    # 1. demand: the EIA-930 hour that contains valid_time ends one hour later
    dem = load_demand()
    x["hour_end_utc"] = x.valid_time.dt.floor("h") + pd.Timedelta(hours=1)
    x = x.merge(dem, on=["ba", "hour_end_utc"], how="left")
    have = x.demand.notna()
    thr = dem[dem.hour_end_utc.between(x.valid_time.min(), x.valid_time.max() + pd.Timedelta(hours=1))] \
        .groupby("ba").demand.quantile(0.9).rename("d90")
    x = x.merge(thr, left_on="ba", right_index=True, how="left")
    res.append(summarize(x[have], "hours with BA demand data", rng))
    res.append(summarize(x[have & (x.demand >= x.d90)], "top 10% BA demand hours", rng))
    # 2. temperature (observed at the station)
    t90 = x.groupby("station").o_t2m.transform(lambda v: v.quantile(0.9))
    res.append(summarize(x[x.o_t2m >= t90], "top 10% temperature hours (per site)", rng))
    out = pd.DataFrame(res)
    out.to_csv(OUT / "gain_conditional.csv", index=False)
    # 3. local (standard) hour of day
    lon = x.station.map(t14.set_index("station").lon)
    x["local_hour"] = ((x.valid_time.dt.hour + np.round(lon / 15)) % 24).astype(int)
    hod = x.groupby("local_hour").agg(hours=("g", "size"), mean_gain=("g", "mean"),
                                      unsafe_rate=("unsafe", "mean")).reset_index()
    hod.to_csv(OUT / "gain_by_local_hour.csv", index=False)
    # 4. equipment cap on the operational rating
    caps = []
    for c in (1.1, 1.2, 1.3):
        g = np.minimum(x.rop_q95, c * x.f_amb) / x.f_amb - 1
        caps.append(dict(cap_x_aar=c, mean_gain=g.mean(), share_hours_at_cap=(g >= c - 1 - 1e-9).mean()))
    caps.append(dict(cap_x_aar=np.inf, mean_gain=x.g.mean(), share_hours_at_cap=0.0))
    pd.DataFrame(caps).to_csv(OUT / "gain_with_equipment_cap.csv", index=False)

    pct = lambda v: f"{100 * v:.1f}%"
    md = ["# Post-hoc: when does the capacity gain occur? (not pre-registered)", "",
          "Generated by `scripts/hindcast/posthoc_conditional.py`. HD1b operational rating, 95% level, "
          "selector (c), test period 2026-01..11, leads 1-48 h. Requested after the test-period run; "
          "descriptive only, no pass/fail.", "",
          "## Gain by condition", "",
          out.assign(**{c: out[c].map(pct) for c in ["mean_gain", "gain_lo", "gain_hi", "median_gain",
                                                      "share_no_gain", "unsafe_rate"]})
          .to_markdown(index=False), "",
          f"Demand: EIA-930 hourly demand of each site's balancing authority; {have.mean():.1%} of hours "
          "matched. Site to BA mapping in `site_balancing_authority.csv`.", "",
          "## Gain by local hour of day", "",
          hod.assign(mean_gain=hod.mean_gain.map(pct), unsafe_rate=hod.unsafe_rate.map(pct))
          .to_markdown(index=False), "",
          "## Gain if other equipment caps the rating", "",
          pd.DataFrame(caps).assign(mean_gain=lambda d: d.mean_gain.map(pct),
                                    share_hours_at_cap=lambda d: d.share_hours_at_cap.map(pct))
          .to_markdown(index=False), "",
          "## Site to balancing authority", "", ba.to_markdown(index=False), ""]
    md += sensitivity_table()
    (REPO / "docs/hindcast/POSTHOC.md").write_text("\n".join(md))
    print("\n".join(md))


if __name__ == "__main__":
    main()
