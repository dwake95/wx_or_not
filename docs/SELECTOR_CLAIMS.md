# What the selector can and cannot be claimed to do

**As of 2026-12-16.** Every figure here is reproducible from snapshot
`S-2026-12-16` (`releases/S-2026-12-16.json`) with
`scripts/analysis/decompose_gain.py --release S-2026-12-16`.

This document exists because three different gain figures for `wind_speed_10m`
have been in circulation — +24.8%, +10.7% and +3.11% — and all three are
arithmetically correct. They differ in **which baseline** and **which
population** they were measured on. A reviewer who is handed the largest one
and later finds the smallest has been misled, whatever the arithmetic.

---

## 1. The out-of-sample figure

> **+3.11%** against always-GFS, measured out of sample at a 24-hour lead cap:
> selector MAE **1.5625** against GFS **1.6127** on **711 matched cases**,
> targets 2026-12-09 to 12-14.

This is the headline figure and the smallest of the three. It is the one with a
decision attached to it.

**It carries a limitation that must travel with it.** Those 711 cases are the
cases GFS covered. In that window, at lead ≥ 24 h, there are **80,400 cases**,
and **GFS appears in 2,040 of them — 2.5%**. So +3.11% is a comparison against a
baseline that is nearly absent from the period it is quoted over.

That is not a reason to discard it. It is a reason never to quote it without the
denominator.

---

## 2. Where the figures diverge: the decomposition

Each row **adds** one restriction to the row above. The baseline is held fixed
across the ladder — recomputing "best single model" per step would change the
opponent mid-comparison.

### Against always-GFS

| step | matched n | selector | GFS | gain | Δ |
|---|---:|---:|---:|---:|---:|
| S0 as trained (resolved labels only) | 290,383 | 1.5819 | 2.1036 | **+24.80%** | — |
| S1 + resolution gate removed | 626,939 | 1.5379 | 1.7195 | **+10.56%** | **−14.24 pp** |
| S2 + lead ≥ 24 h | 509,396 | 1.6007 | 1.7919 | +10.67% | +0.11 pp |
| S3 + the replay date window | 2,040 | 1.6296 | 1.6561 | **+1.60%** | **−9.07 pp** |
| S4 + the replay station set | 2,040 | 1.6296 | 1.6561 | +1.60% | 0.00 pp |
| S5 the replay itself *(mechanism)* | 711 | 1.5625 | 1.6127 | +3.12% | +1.52 pp |

### Against always-CMC_GDPS — a baseline that actually covers the period

| step | matched n | selector | CMC_GDPS | gain | Δ |
|---|---:|---:|---:|---:|---:|
| S0 as trained (resolved labels only) | 108,295 | 1.5125 | 2.1842 | **+30.75%** | — |
| S1 + resolution gate removed | 409,942 | 1.4954 | 1.5176 | **+1.46%** | **−29.29 pp** |
| S2 + lead ≥ 24 h | 383,902 | 1.4914 | 1.5243 | +2.16% | +0.70 pp |
| S3 + the replay date window | **67,339** | 1.7159 | 1.6920 | **−1.41%** | −3.57 pp |
| S4 + the replay station set | 67,339 | 1.7159 | 1.6920 | **−1.41%** | 0.00 pp |

### What the ladder shows

**The resolution gate is the single largest inflator** — −14.24 pp against GFS,
−29.29 pp against CMC_GDPS. Resolved cases are exactly the cases where models
disagree most, which is where a selector has the most to win. Evaluating on them
reports a conditional number as though it were a population number.

**The 24-hour lead cap costs almost nothing** (+0.11 pp / +0.70 pp). This was
widely assumed to be the reason the prospective figure is smaller than the
retrospective one. It is not.

**The period is the second largest term**, and against a well-covered baseline
it turns the result negative.

**The change of mechanism is not a penalty.** Live serving
(`selector_service.py` on verified error statistics) beat the trained GBM on the
same period by 1.52 pp. Bias correction and rolling skill are doing real work
that the offline model does not reproduce.

---

## 3. The finding that matters most

On **67,339 cases** in 2026-12-09 to 12-14 at lead ≥ 24 h, the selector's MAE is
**1.7159** against **1.6920** for simply always using CMC_GDPS. **The selector is
1.41% worse than a single fixed model** on the largest honest comparison
available in the current period.

The reason is visible in the candidate roster. Per-model MAE in that window:

> **Every coverage figure in this document is lead-blind.** It counts the share of
> station-hours at which a model appears, with no regard to which leads it provides.
> A model that runs hourly but forecasts only a short horizon therefore scores high:
> RAP (21 h) and HRRR (18 h) both measure ~97% while providing nothing at the leads
> these claims are about. Coverage becomes lead-aware in P2-4, where expected cases
> come from the roster as site x model x variable x run x lead; until then, read
> these shares as presence, not as availability at a given lead.

| model | coverage | MAE |
|---|---:|---:|
| CMC_HRDPS | 6.2% | **1.3740** |
| GFS_SEAMLESS | 10.8% | 1.4267 |
| ECMWF_AIFS | 1.6% | 1.5046 |
| DWD_ICON_SEAMLESS | 10.8% | 1.5629 |
| ECMWF_IFS | 1.6% | 1.6017 |
| GFS | 2.7% | 1.6499 |
| CMC_GDPS | 85.9% | 1.6878 |
| GEFS_MEAN | 3.3% | 1.6974 |
| MF_ARPEGE_WORLD | 59.3% | 1.7164 |
| OM_ECMWF_IFS | 85.9% | 1.7191 |
| UKMO_GLOBAL | 84.7% | 1.7413 |
| DWD_ICON_GLOBAL | 85.9% | 1.8148 |
| JMA_GSM | 85.9% | 1.9101 |

The five models covering ~86% of cases are the five *worst* performers except
MF_ARPEGE. The genuinely accurate models — CMC_HRDPS at 1.3740, GFS_SEAMLESS at
1.4267 — are present in 6% and 11% of cases respectively.

**A selector cannot pick what is not there.** The limiting factor in this period
is not the ranker; it is that the well-covered candidates are mediocre and the
good candidates are rare. That is a collection problem, and it is more tractable
than a modelling problem.

---

## 4. Do not claim

| figure | why not |
|---|---|
| **+10.7%** (retrospective `--rescore`) | A replay over the training period's own population. Superseded by the ladder: it is S1-equivalent against GFS (+10.56%), and the same step against a well-covered baseline is +1.46%. |
| **+24.8% / +30.75%** (conditional) | Measured on resolved labels only — the subpopulation where models disagree most. The most inflated figures available and the least defensible. |
| Any gain **without its baseline and matched n** | The same system measures +24.8%, +10.6%, +1.5%, −1.4% and +3.1% depending on those two choices alone. |
| Any **band** figure outside `wind_speed_10m` at 24–48 h | Only that cell is calibrated, and only as a multi-day average. See `docs/P1_7_RESULTS.md`. |
| Any **per-day** band or Marginal rate | Daily coverage spans 85.5–93.2% under the fitted factor. |
| Any **prospective** claim from before 2026-12-16 18:17:48 UTC | Stage 9 had no driver before then. 4 prospective rows existed against 6,690 replayed ones. |
| Ranker **confidence** in its own edge | It expected to beat always-GFS by 0.6576 and beat it by 0.0502 — over-confident by roughly 13×. Separate finding, separate cause, not addressed here. |

---

## 5. What is defensible today

- **The machinery works end to end.** Nine stages run on a schedule; 52 health
  checks pass; picks are traceable from source rows to served value.
- **Bias correction and rolling skill add real value** — the +1.52 pp the live
  mechanism gains over the offline model on the same period.
- **The band is now calibrated and honest about where it is not** — ~90% coverage
  for wind at 24–48 h as a multi-day average, and every pick records the factor
  it was served under plus whether that factor was fitted at all.
- **Prospective evidence is now accumulating**, from a stated timestamp, with
  baselines recorded on every row.
- **The measurement apparatus is itself the asset.** This document exists because
  the pipeline can tell a conditional figure from a population one and a replay
  from a prospective pick. Most of what is reported here was found by that
  apparatus, not in spite of it.

## 6. What to do about section 3

1. **Collect the good models more widely.** CMC_HRDPS and GFS_SEAMLESS are the
   two most accurate members and cover 6% and 11% of cases. Raising their
   coverage is the highest-value change available and needs no modelling work.
2. **Re-measure once coverage is up.** The current roster makes the selector's
   job close to impossible.
3. **Do not quote a gain against always-GFS** while GFS covers 2.5% of cases.
   Choose a baseline by coverage, state the coverage, and keep it fixed.
