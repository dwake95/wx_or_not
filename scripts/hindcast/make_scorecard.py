#!/usr/bin/env python3
"""
D-5 deliverable: docs/hindcast/SCORECARD.md and figures, built only from
docs/hindcast/results/* (written by score_hindcast.py). No number is typed by hand.
The three plain-language sentences are generated from the pass/fail results.
"""
import json
from pathlib import Path

import matplotlib
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "docs/hindcast/results"
NAS = Path("/mnt/nas/weather-data/hindcast")
BIN_ORDER = ["1-24h", "25-48h", "49-72h", "d4-7", "d8-15"]


def fmt_ci(t, pct=False, integer=False):
    p, lo, hi = t
    f = (lambda x: f"{100 * x:.1f}%") if pct else (lambda x: f"{x:,.0f}") if integer else (lambda x: f"{x:.3f}")
    return f"{f(p)} (95% CI {f(lo)} to {f(hi)})"


def pf(b):
    return "**PASS**" if b else "**FAIL**"


def fig_skill_vs_lead(dec, metric, fname, title):
    f = RES / f"{dec}_by_lead.csv"
    if not f.exists():
        return None
    d = pd.read_csv(f)
    if dec == "t14":
        d[metric] = d["miss5"] / d["n"] if metric == "unsafe_rate" else d["inband"] / d["n"]
    fig, ax = plt.subplots(figsize=(7, 4))
    for s, g in d.groupby("selector"):
        g = g.set_index("lead_bin").reindex([b for b in BIN_ORDER if b in set(g.lead_bin)])
        style = dict(lw=2.5) if s.startswith("sel_") else dict(lw=1, alpha=0.7, ls="--")
        ax.plot(g.index, g[metric], marker="o", label=s.replace("sel_", "selector "), **style)
    ax.set_title(title)
    ax.set_xlabel("lead time from decision")
    ax.set_ylabel(metric)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8, ncol=2)
    fig.tight_layout()
    fig.savefig(RES / fname, dpi=120)
    plt.close(fig)
    return fname


def gain_distribution():
    """HD1b capacity gain (95% level, selector c, test, 1-48 h) per hour and per month."""
    f = NAS / "scores" / "t14_selected.parquet"
    if not f.exists():
        return ""
    s = pd.read_parquet(f, columns=["selector", "split", "lead_h", "valid_time", "gain_q95"])
    x = s[(s.selector == "c") & (s.split == "test") & s.lead_h.between(1, 48)]
    g = x.gain_q95 - 1
    dist = pd.DataFrame({"statistic": ["mean", "median", "share of hours with no gain (AAR kept)",
                                       "share of hours gain >= 10%", "share of hours gain >= 25%",
                                       "10th pct", "90th pct"],
                         "value": [g.mean(), g.median(), (g <= 0.001).mean(), (g >= 0.10).mean(),
                                   (g >= 0.25).mean(), g.quantile(0.1), g.quantile(0.9)]})
    mon = g.groupby(x.valid_time.dt.to_period("M").astype(str)).agg(["mean", "size"]).reset_index()
    mon.columns = ["month", "mean_gain", "hours"]
    dist.round(4).to_csv(RES / "t14_gain_distribution.csv", index=False)
    mon.round(4).to_csv(RES / "t14_gain_by_month.csv", index=False)
    return ("\n## Capacity gain over time (HD1b, 95% level, selection, test)\n\n"
            + dist.assign(value=dist.value.map(lambda v: f"{100 * v:.1f}%")).to_markdown(index=False)
            + "\n\n" + mon.assign(mean_gain=mon.mean_gain.map(lambda v: f"{100 * v:.1f}%")).to_markdown(index=False) + "\n")


def main():
    h = json.loads((RES / "hypotheses.json").read_text())
    log = json.loads((RES / "run_log.json").read_text())
    sites = pd.read_csv(REPO / "data/hindcast/sites.csv")
    pairs = [pd.read_parquet(p, columns=["model", "valid_time"]) for p in (NAS / "pairs").glob("*.parquet")]
    allp = pd.concat(pairs)
    n_hours = allp.valid_time.dt.floor("h").nunique()
    figs = [
        fig_skill_vs_lead("t14", "unsafe_rate", "fig_t14_unsafe_vs_lead.png",
                          "Topic 14: unsafe overrating rate (5% band), test period"),
        fig_skill_vs_lead("crane", "CSI", "fig_crane_csi_vs_lead.png", "Crane-lift window CSI, test period"),
        fig_skill_vs_lead("icing", "CSI", "fig_icing_csi_vs_lead.png", "Blade-icing CSI, test period"),
    ]
    hd1, hd2c, hd2i, hd3 = h["HD1"], h["HD2_crane"], h["HD2_icing"], h["HD3"]
    reg_f = RES / "registered" / "hypotheses.json"
    hd1r = json.loads(reg_f.read_text())["HD1"] if reg_f.exists() else None
    b1 = h["HD1b"]
    m1 = b1["levels"][b1["main_level"]]
    s0 = (f"At a fixed risk level, forecast-based line ratings released "
          f"{100 * m1['gain_c'][0]:.1f}% more capacity than today's ambient-adjusted rating, with "
          f"{100 * m1['unsafe_c'][0]:.1f}% of hours more than 5% above the true limit "
          f"(ambient-adjusted rating: {100 * b1['aar_unsafe'][0]:.2f}%); model selection added "
          f"{100 * m1['gain_diff_c_minus_a'][0]:+.2f} percentage points over the best single model.")
    s1 = (f"Choosing a forecast model by site, lead time and weather regime "
          f"{'cut' if hd1['rel_reduction_unsafe_overrating'][0] > 0 else 'did not cut'} unsafe line-rating "
          f"overestimates by {100 * hd1['rel_reduction_unsafe_overrating'][0]:.0f}% compared with always using "
          f"the best single model ({log['t14_selectors']['a']}), over 1–48 hours, on data the method had not seen.")
    s2 = (f"For wind-farm crane-lift windows and blade icing, selection changed the critical success index by "
          f"{hd2c['csi_diff_c_minus_a'][0]:+.3f} and {hd2i['csi_diff_c_minus_a'][0]:+.3f}.")
    s3 = ("When the system flagged a call as Marginal, those hours held a larger share of the errors than of all "
          "hours, so the uncertainty flag pointed where it mattered." if hd3["pass_"] else
          "The Marginal flag did not reliably concentrate errors, so it needs more work before it is claimed.")
    md = f"""# Wx or Not hindcast scorecard (DOE Topic 14 / Topic 5)

*Generated by `scripts/hindcast/make_scorecard.py` from `docs/hindcast/results/`.
Rebuild with `scripts/hindcast/run_all.sh`. Pre-registration: `docs/hindcast/PREREG.md`.*

**In plain language.** {s0} {s1} {s2} {s3}

| | |
|---|---|
| Period | decisions 2024-04-01 → 2026-11-30; train → 2025-12-31, **test 2026-01-01 → 2026-11-30** |
| Sites | {sites[sites.topic == 'T14'].station.nunique()} line-rating (Topic 14), {sites[sites.topic != 'T14'].station.nunique()} wind/PV (Topic 5) ASOS stations |
| Models | {', '.join(sorted(allp.model.unique()))} (dynamical.org archives; versions in SOURCES.md) |
| Forecast–observation pairs | {len(allp):,} over {n_hours:,} distinct valid hours |

## Hypotheses (test period only)

| | Result | Numbers |
|---|---|---|
| **HD1 as registered** (original inputs): selection cuts unsafe overrating ≥ 10% vs best single model (1–48 h, 5% band) without more lost capacity | {pf(hd1r['pass']) if hd1r else 'not run'} | {('reduction ' + fmt_ci(hd1r['rel_reduction_unsafe_overrating'], True) + f"; lost-capacity change " + fmt_ci(hd1r['lost_capacity_diff_hours'], integer=True) + f" hours (limit +{0.02 * hd1r['lost_capacity_a']:.0f})") if hd1r else ''} |
| **HD1** on amendment-4 inputs (bias-corrected, 0.61 m/s floor) | {pf(hd1['pass'])} | reduction {fmt_ci(hd1['rel_reduction_unsafe_overrating'], True)}; lost-capacity change {fmt_ci(hd1['lost_capacity_diff_hours'], integer=True)} hours (limit +{0.02 * hd1['lost_capacity_a']:.0f}) |
| **HD1b** (amendment 4c): capacity above ambient-adjusted rating at 95% risk level; selection > best single, unsafe ≤ 5% and ≤ best single + 0.5 pp | {pf(b1['pass'])} | capacity gain (selection) {fmt_ci(m1['gain_c'], True)}; vs best single {fmt_ci(m1['gain_diff_c_minus_a'], True)}; unsafe hours {fmt_ci(m1['unsafe_c'], True)} (best single {fmt_ci(m1['unsafe_a'], True)}; ambient-adjusted rating {fmt_ci(b1['aar_unsafe'], True)}) |
| HD1b at 90% / 99% levels | (info) | gain {fmt_ci(b1['levels']['q90']['gain_c'], True)}, unsafe {fmt_ci(b1['levels']['q90']['unsafe_c'], True)} / gain {fmt_ci(b1['levels']['q99']['gain_c'], True)}, unsafe {fmt_ci(b1['levels']['q99']['unsafe_c'], True)} |
| HD1 at 2% / 10% bands | (info) | {fmt_ci(hd1['band2_rel_reduction'], True)} / {fmt_ci(hd1['band10_rel_reduction'], True)} |
| **HD2**: CSI(selection) > CSI(best single), 1–72 h | {pf(h['HD2']['pass_'])} | crane: {fmt_ci(hd2c['csi_diff_c_minus_a'])}; icing: {fmt_ci(hd2i['csi_diff_c_minus_a'])} |
| **HD3**: Marginal calls hold more than their share of errors | {pf(hd3['pass_'])} | Topic 14 excess error share {fmt_ci(hd3['t14'], True)}; Topic 5 decisions passed {hd3['t5_passed']}/{len(hd3['t5_decisions_scored'])} |
| Share of calls flagged Marginal (selector c, test) | (info) | {'; '.join(f"{k.replace('marginal_rate_', '')} {100 * v:.1f}%" for k, v in h.items() if k.startswith('marginal_rate_'))} |

{('Note: ' + h['cutout_note']) if 'cutout_note' in h else ''}

## Figures
{chr(10).join(f'![{f}](results/{f})' for f in figs if f)}

{gain_distribution()}
## Eligible models per decision (amendment 2)
{chr(10).join(f'- {k.replace("_eligible", "")}: {", ".join(v)}' for k, v in log.items() if k.endswith('_eligible'))}
"""
    (REPO / "docs/hindcast/SCORECARD.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
