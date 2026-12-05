#!/usr/bin/env python3
"""
D-2 observations: hourly ASOS from the Iowa Environmental Mesonet, with QC.

Per docs/hindcast/PREREG.md §4-5:
  * continuous variables (T, Td, RH, wind, gust, sky, visibility) come from the
    report (routine or special; IEM onlycomma output doesn't label which) nearest the
    top of the hour within +/-30 min, among reports that carry a temperature
  * present-weather codes are the union over ALL reports in (H-30 min, H+30 min]
  * units: K, m/s, fraction (cloud), metres (visibility)
  * QC: range checks + 6-report flatlines, every removal logged

Raw CSVs:  /mnt/nas/weather-data/hindcast/raw/obs/<station>.csv
Output:    /mnt/nas/weather-data/hindcast/obs/obs_hourly.parquet
           docs/hindcast/QC_LOG.md
"""
import io
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[2]
NAS = Path("/mnt/nas/weather-data/hindcast")
RAW = NAS / "raw" / "obs"
OUT = NAS / "obs"
START, END = "2024-03-25", "2026-12-01"          # buffer around the 2024-04-01 -> 2026-11-30 period
COMPLETE_FROM, COMPLETE_TO = "2024-04-01", "2026-12-01"
IEM = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
FIELDS = ["tmpf", "dwpf", "relh", "drct", "sknt", "gust", "vsby",
          "skyc1", "skyc2", "skyc3", "skyc4", "wxcodes"]
SKY = {"CLR": 0.0, "SKC": 0.0, "NSC": 0.0, "CAVOK": 0.0, "FEW": 0.1875, "SCT": 0.4375,
       "BKN": 0.75, "OVC": 1.0, "VV": 1.0}
KT = 0.514444


def fetch(station):
    RAW.mkdir(parents=True, exist_ok=True)
    f = RAW / f"{station}.csv"
    if f.exists() and f.stat().st_size > 1000:
        return f
    s, e = pd.Timestamp(START), pd.Timestamp(END)
    q = [("station", station)] + [("data", x) for x in FIELDS] + [
        ("year1", s.year), ("month1", s.month), ("day1", s.day),
        ("year2", e.year), ("month2", e.month), ("day2", e.day),
        ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("elev", "no"),
        ("missing", "empty"), ("trace", "empty"), ("direct", "no"),
        ("report_type", "3"), ("report_type", "4")]
    url = IEM + "?" + urllib.parse.urlencode(q)
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "wx-hindcast/0.1"})
            with urllib.request.urlopen(req, timeout=600) as r:
                data = r.read()
            f.write_bytes(data)
            return f
        except Exception as ex:  # IEM asks for polite retries
            print(f"  {station}: attempt {attempt+1} failed: {ex}", flush=True)
            time.sleep(30 * (attempt + 1))
    raise RuntimeError(f"IEM fetch failed for {station}")


def cloud_fraction(row):
    vals = [SKY.get(str(row[c]).strip()) for c in ("skyc1", "skyc2", "skyc3", "skyc4")]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else np.nan


def to_hourly(station, f):
    df = pd.read_csv(f, low_memory=False)
    if df.empty:
        return pd.DataFrame()
    df["valid"] = pd.to_datetime(df["valid"], utc=True)
    df["hour"] = df["valid"].dt.round("h")
    df["dt"] = (df["valid"] - df["hour"]).abs()
    df = df[df["dt"] <= pd.Timedelta(minutes=30)]
    # present weather: union over the window
    wx = (df.assign(wxcodes=df["wxcodes"].fillna(""))
            .groupby("hour")["wxcodes"].agg(lambda s: " ".join(x for x in s if x)))
    # continuous: nearest report that carries a temperature
    df["has_t"] = df["tmpf"].notna()
    best = (df.sort_values(["hour", "has_t", "dt"], ascending=[True, False, True])
              .drop_duplicates("hour"))
    h = pd.DataFrame({"station": station, "valid_time": pd.DatetimeIndex(best["hour"])})
    h["t2m"] = (best["tmpf"].values - 32) * 5 / 9 + 273.15
    h["td2m"] = (best["dwpf"].values - 32) * 5 / 9 + 273.15
    h["rh"] = best["relh"].values
    h["wdir"] = best["drct"].values
    h["wspd"] = best["sknt"].values * KT
    gust = best["gust"].values * KT
    h["gust_reported"] = ~np.isnan(gust)
    h["gust"] = np.where(np.isnan(gust), h["wspd"], gust)          # PREREG §5 default
    h["vis"] = best["vsby"].values * 1609.344
    h["cloud"] = best.apply(cloud_fraction, axis=1).values
    h["wxcodes"] = wx.reindex(best["hour"]).values
    return h


def qc(h, log):
    st = h["station"].iloc[0]
    n0 = len(h)

    def drop(mask, cols, reason):
        k = int(mask.sum())
        if k:
            h.loc[mask, cols] = np.nan
            log.append((st, reason, k))

    drop((h.t2m < 213.15) | (h.t2m > 328.15), ["t2m", "td2m", "rh"], "T outside -60..+55 C")
    drop(h.td2m > h.t2m + 0.5, ["td2m", "rh"], "Td > T + 0.5 C")
    drop((h.wspd < 0) | (h.wspd > 75), ["wspd", "gust", "wdir"], "wind outside 0..75 m/s")
    drop(h.gust_reported & (h.gust < h.wspd), ["gust"], "gust < sustained")
    # flatline (PREREG §5 amendment 2026-12-04): METAR T/Td are whole deg C, so short
    # runs are normal. Flag T or Td identical for >= 24 consecutive hours, or wind
    # direction identical for >= 12 h while wind > 2 m/s (stuck vane). Hour gaps break runs.
    h = h.sort_values("valid_time").reset_index(drop=True)
    gap = h["valid_time"].diff() != pd.Timedelta(hours=1)
    for col, nmin, cond in (("t2m", 24, None), ("td2m", 24, None), ("wdir", 12, h["wspd"] > 2)):
        v = h[col]
        change = gap | (v != v.shift()) | v.isna()
        run_id = change.cumsum()
        run_len = run_id.map(run_id.value_counts())
        m = (run_len >= nmin) & v.notna()
        if cond is not None:
            m &= cond
        drop(m, [col] + (["rh"] if col in ("t2m", "td2m") else []), f"flatline >= {nmin} h ({col})")
    log.append((st, "hours in", n0))
    return h


def main():
    sites = pd.read_csv(REPO / "data/hindcast/sites.csv")
    stations = list(dict.fromkeys(sites.station))
    if len(sys.argv) > 1:
        stations = sys.argv[1:]
    if not Path("/mnt/nas/weather-data").is_mount():
        sys.exit("NAS not mounted - refusing to write obs to local disk")
    OUT.mkdir(parents=True, exist_ok=True)
    frames, log, compl = [], [], []
    expected = len(pd.date_range(COMPLETE_FROM, COMPLETE_TO, freq="h", inclusive="left"))
    for s in stations:
        print(f"{s} ...", flush=True)
        f = fetch(s)
        h = to_hourly(s, f)
        if h.empty:
            compl.append((s, 0.0))
            continue
        raw_t = h.set_index("valid_time")["t2m"].copy()
        h = qc(h, log)
        inper = raw_t.reset_index()[(h.valid_time >= pd.Timestamp(COMPLETE_FROM, tz="UTC")) &
                  (h.valid_time < pd.Timestamp(COMPLETE_TO, tz="UTC"))]
        compl.append((s, inper["t2m"].notna().sum() / expected))  # before QC
        frames.append(h)
        time.sleep(3)
    obs = pd.concat(frames, ignore_index=True)
    obs.to_parquet(OUT / "obs_hourly.parquet", index=False)
    c = pd.DataFrame(compl, columns=["station", "t2m_completeness"])
    cf = REPO / "data/hindcast/obs_completeness.csv"
    if cf.exists():  # keep results for stations no longer selected (so they stay excluded)
        old = pd.read_csv(cf)
        c = pd.concat([old[~old.station.isin(c.station)], c], ignore_index=True)
    c = c.sort_values("t2m_completeness")
    c.to_csv(cf, index=False)
    c = c[c.station.isin(stations)]
    lg = pd.DataFrame(log, columns=["station", "reason", "hours"])
    piv = lg.pivot_table(index="station", columns="reason", values="hours", aggfunc="sum", fill_value=0)
    md = ["# Observation QC log (D-2)", "",
          f"Generated by `scripts/hindcast/fetch_obs.py`; period {COMPLETE_FROM} to {COMPLETE_TO} (UTC).",
          f"Expected hours per station: {expected}. Stations under 90% T completeness must be replaced (SITES.md).", "",
          "## Completeness (hours with a reported T, before QC / expected)", "",
          "| station | completeness |", "|---|---|"]
    md += [f"| {r.station} | {r.t2m_completeness:.3f}{' **< 0.90**' if r.t2m_completeness < 0.9 else ''} |"
           for r in c.itertuples()]
    md += ["", "## Hours removed by QC rule", "", piv.to_markdown()]
    (REPO / "docs/hindcast/QC_LOG.md").write_text("\n".join(md) + "\n")
    print(c.to_string(index=False))


if __name__ == "__main__":
    main()
