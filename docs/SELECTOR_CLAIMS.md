# What the selector can and cannot be claimed to do

**As of 2026-12-18.** Every figure here is reproducible from snapshot
`S-2026-12-18` (`releases/S-2026-12-18.json`) with
`scripts/analysis/decompose_gain.py --release S-2026-12-18`.

> **Reissued after the hindcast time correction.** The figures published on
> 2026-12-16 were computed on `S-2026-12-16`, whose hindcast rows are stamped
> 7-8 h late. They have all been recomputed on corrected data and the selector
> retrained on the same holdout; what moved, and what did not, is section 2a.
> `S-2026-12-16` is retained, not deleted: the eoir-tda N6 result was computed
> on it and that session has measured the shift's effect on its own figures as
> negligible.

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
| S0 as trained (resolved labels only) | 289,576 | 1.5769 | 2.1026 | **+25.00%** | — |
| S1 + resolution gate removed | 625,605 | 1.5329 | 1.7183 | **+10.78%** | **−14.22 pp** |
| S2 + lead ≥ 24 h | 507,821 | 1.5955 | 1.7909 | +10.91% | +0.13 pp |
| S3 + the replay date window | 2,040 | 1.5929 | 1.6561 | **+3.81%** | **−7.10 pp** |
| S4 + the replay station set | 2,040 | 1.5929 | 1.6561 | +3.81% | 0.00 pp |
| S5 the replay itself *(see 2a)* | 711 | 1.5625 | 1.6127 | +3.12% | −0.69 pp |

### Against always-CMC_GDPS — a baseline that actually covers the period

| step | matched n | selector | CMC_GDPS | gain | Δ |
|---|---:|---:|---:|---:|---:|
| S0 as trained (resolved labels only) | 117,678 | 1.5076 | 2.2112 | **+31.82%** | — |
| S1 + resolution gate removed | 444,948 | 1.4977 | 1.5288 | **+2.03%** | **−29.79 pp** |
| S2 + lead ≥ 24 h | 413,568 | 1.4959 | 1.5385 | +2.77% | +0.74 pp |
| S3 + the replay date window | **67,339** | 1.7092 | 1.6920 | **−1.02%** | −3.79 pp |
| S4 + the replay station set | 67,339 | 1.7092 | 1.6920 | **−1.02%** | 0.00 pp |

### What the ladder shows

**The resolution gate is the single largest inflator** — −14.22 pp against GFS,
−29.79 pp against CMC_GDPS. Resolved cases are exactly the cases where models
disagree most, which is where a selector has the most to win. Evaluating on them
reports a conditional number as though it were a population number.

**The 24-hour lead cap costs almost nothing** (+0.13 pp / +0.74 pp). This was
widely assumed to be the reason the prospective figure is smaller than the
retrospective one. It is not.

**The period is the second largest term**, and against a well-covered baseline
it turns the result negative.

**The S4 -> S5 step can no longer be read as a mechanism residual, and the
earlier claim drawn from it is withdrawn.** It previously showed live serving
(`selector_service.py` on verified error statistics) beating the trained GBM by
1.52 pp, which was taken as evidence that bias correction and rolling skill do
work the offline model does not reproduce. That reading is not available now:
S5 reads the frozen pick log, whose picks were served by the **pre-correction**
selector, while S4 uses the **retrained** one. The −0.69 pp is therefore a
comparison between two different models as much as between two mechanisms, and
it cannot separate them. Re-establishing the residual needs a replay served by
the current selector; until one exists, neither direction should be claimed.

---

## 2a. What the hindcast time correction changed

The hindcast rows in `S-2026-12-16` are stamped 7-8 hours late: valid times were
written to CSV without a time-zone marker and `COPY` into a `timestamptz` column
resolved them in the loading session's local zone. Corrected 2026-12-18, the
derived tables rebuilt, and `selector_wind_speed_10m_error.pkl` retrained on the
same `2026-09-01` holdout.

Measured as a 2x2 -- old and retrained model, each on the corrected snapshot, so
the populations are identical (the matched `n` agree exactly):

| step (vs GFS) | n | published 12-16 | old model, corrected | retrained |
|---|---:|---:|---:|---:|
| S0 | 289,576 | +24.80% | +20.61% | **+25.00%** |
| S1 | 625,605 | +10.56% | +7.04% | **+10.78%** |
| S2 | 507,821 | +10.67% | +6.84% | **+10.91%** |
| S3 / S4 | 2,040 | +1.60% | +1.58% | **+3.81%** |
| S5 *(frozen replay)* | 711 | +3.12% | +3.12% | +3.12% |

**The shift had cost 3.5-4.2 pp, and retraining recovered it.** The middle
column is the published model evaluated on corrected data; it is the size of the
damage. The right column is after retraining, and it lands marginally above what
was published -- so no claim in this document was inflated by the shift, but
every one of them was being carried by a model whose features were misaligned.

**The direction of the evidence is what identifies the cause.** The baselines'
own MAEs barely moved (GFS 2.1036 -> 2.1026 at S0, 1.7195 -> 1.7183 at S1) while
the selector's rose. Had the two days of data added between snapshots simply
been stormy, the baseline would have risen too. For the new data to account for
S1 on its own, those 4.4% of cases would need a selector MAE of 2.89 against a
1.54 baseline.

**S3, S4 and S5 are structurally immune**, which is why they move least: the
replay window (2026-12-09 to 12-14) begins after the last hindcast row
(2026-12-01) and ends before the data added since, so neither effect can reach
it. S5 additionally reads the frozen pick log. Their near-stability is a control
on the method, not evidence that the shift was harmless.

### Why the two baselines disagreed about the size of the effect

The GFS ladder moved 3.5-4.2 pp and the CMC_GDPS ladder moved 0.09-0.54 pp,
because **in the holdout period they measure disjoint populations**:

| baseline | matched holdout cases | hindcast | live | om_backfill |
|---|---:|---:|---:|---:|
| GFS | 625,605 | **618,267 (98.8%)** | 7,338 | 0 |
| CMC_GDPS | 444,948 | **0** | 151,643 | 293,305 |

GFS is the model the hindcast pairs were built from, so it appears as a
candidate in every hindcast case and in only 7,338 live ones; CMC_GDPS appears
in no hindcast case at all. A correction to hindcast timestamps therefore had to
move the GFS ladder and could not move the CMC_GDPS one.

This sharpens the caveat in section 1. It is not only that GFS is nearly absent
from the replay window (2.5% of cases); it is that **the always-GFS ladder is,
over the holdout, very nearly a hindcast-only measurement**. The two ladders in
section 2 have never been two views of one population. Quoting a step from one
beside a step from the other compares different data, not different baselines.

---

## 2b. The cross-written rows, 2026-12-16 to 2026-12-22

**What happened.** `parse_open_meteo_response` resolved each variable with
`hourly.get(f"{var}_{model}", hourly.get(var))`. Open-Meteo suffixes response
keys with the model id **except** when exactly one model is requested, where it
returns the bare `temperature_2m`. The parser iterates its whole eleven-model
map regardless of what was requested, so on any single-model response every
model matched the bare key, and that one model's numbers were written once
under each name.

Two production paths made single-model requests. The batching is
`models[i:i+5]`; when `ecmwf_aifs025_single` was added as the **eleventh**
model on 2026-12-16 that became `[5, 5, 1]`, so the final batch was one model
on every sweep. The recovery from an HTTP 400 also retries a batch one model at
a time. The measured first contaminated run is 2026-12-16 02Z, which is the
mechanism confirming itself.

**What it did.** Wherever a model returned null — because the site is outside
its domain, or the lead is past its own range — the gap was filled with
`OM_ECMWF_AIFS`'s forecast. Measured on `temperature_2m` at the 2026-12-22 20Z
run, where exact float equality between two different models is essentially
impossible by chance:

| model | rows | identical to AIFS | why |
|---|---:|---:|---|
| BOM_ACCESS_G | 5,476 | 5,476 (100%) | delivers nothing at all |
| DWD_ICON_EU | 5,476 | 5,476 (100%) | Europe domain |
| MF_ARPEGE_EU | 5,476 | 5,476 (100%) | Europe domain |
| CMC_HRDPS | 5,476 | 4,877 (89%) | publishes 48 h, filled to ~180 h |
| MF_ARPEGE_WORLD | 5,476 | 2,055 (37%) | publishes 102 h, filled to ~180 h |
| six others | 5,476 | 104–170 (2–3%) | genuine agreement at zero |

**Why it matters for the claims.** CMC_HRDPS and MF_ARPEGE_WORLD are both in
the selector roster, and CMC_GDPS — the baseline section 2 leans on — is a
sibling of theirs. A 48-hour regional model handed a 180-hour forecast shows
both apparent full lead coverage *and* another model's skill at leads it never
produces. Any MAE or win rate computed over 2026-12-16 to 2026-12-22 that
includes those two is not a measurement of them.

**What was done.** 4,680,601 rows removed on 2026-12-22, copied to
`om_cross_written_quarantine` first so the removal is reversible: all rows under
the three models that deliver nothing, and rows past the published lead range
for the other two. The six models whose own range covers the whole window were
left alone — their nulls were few, so there was little fabrication to remove,
and a value-identity rule would have cost more real rows than it saved. Their
residual contamination is bounded by their null rate.

**Not yet done.** No retraining or re-scoring has been run on the cleaned data.
That is deliberate: it should run once, on clean data, rather than twice. Until
it does, the figures in section 2 stand as measured — none of them covers this
window, since the ladder predates it — but no NEW per-model figure may be drawn
from 2026-12-16 onward without saying which models it includes.

**The guard.** `check_cross_written_models` in the pipeline health check fails
if any row appears under the three models that cannot deliver one. It is an
indexed lookup on three names rather than a self-join over two billion rows, so
it catches a recurrence on the first run rather than after fourteen days and
six million rows.

---

## 3. The finding that matters most

On **67,339 cases** in 2026-12-09 to 12-14 at lead ≥ 24 h, the selector's MAE is
**1.7092** against **1.6920** for simply always using CMC_GDPS. **The selector is
1.02% worse than a single fixed model** on the largest honest comparison
available in the current period. Retraining on corrected data narrowed this from
1.41% but did not close it, and the sign is what matters, not the margin.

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
| **+10.7%** (retrospective `--rescore`) | A replay over the training period's own population. Superseded by the ladder: it is S1-equivalent against GFS (+10.78%), and the same step against a well-covered baseline is +2.03%. |
| **+25.0% / +31.8%** (conditional) | Measured on resolved labels only — the subpopulation where models disagree most. The most inflated figures available and the least defensible. |
| Any gain **without its baseline and matched n** | The same system measures +25.0%, +10.8%, +3.8%, −1.0% and +3.1% depending on those two choices alone. |
| Any **band** figure outside `wind_speed_10m` at 24–48 h | Only that cell is calibrated, and only as a multi-day average. See `docs/P1_7_RESULTS.md`. |
| Any **per-day** band or Marginal rate | Daily coverage spans 85.5–93.2% under the fitted factor. |
| Any **prospective** claim from before 2026-12-16 18:17:48 UTC | Stage 9 had no driver before then. 4 prospective rows existed against 6,690 replayed ones. |
| Any figure in this document **against a model trained before 2026-12-18** | Those features were computed on hindcast timestamps 7-8 h out. See section 2a: the damage was 3.5-4.2 pp against GFS. |
| Any per-model figure for **CMC_HRDPS** or **MF_ARPEGE_WORLD** from 2026-12-16 02Z to 2026-12-22 20Z | Both were carrying another model's forecast past their own lead range — see section 2b. Removed 2026-12-22, but any skill computed over that window before the removal includes it. |
| Any figure involving **BOM_ACCESS_G**, **DWD_ICON_EU** or **MF_ARPEGE_EU** | These three return nothing at any registry site. Every row ever stored under their names was another model's. They are not in the P2-2 roster and never should be. |
| Ranker **confidence** in its own edge | It expected to beat always-GFS by 0.6576 and beat it by 0.0502 — over-confident by roughly 13×. Separate finding, separate cause, not addressed here. |

---

## 5. What is defensible today

- **The machinery works end to end.** Nine stages run on a schedule; 76 health
  checks pass; picks are traceable from source rows to served value.
- **The apparatus caught a silent data fault and measured its own exposure to
  it.** A 7-8 h shift in the hindcast timestamps was invisible to every
  freshness, range and row-count check; it was found by comparing each source's
  diurnal cycle against the sun, and section 2a quantifies what it cost. That is
  a stronger statement about the pipeline than any gain figure in this document.
  *(Previously this slot claimed bias correction and rolling skill add +1.52 pp
  over the offline model. That claim is withdrawn — see section 2a: the step it
  rested on no longer isolates mechanism from model.)*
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
   Choose a baseline by coverage, state the coverage, and keep it fixed. Note
   also that over the holdout the always-GFS ladder is 98.8% hindcast rows
   (section 2a), so it is close to a hindcast-only measurement and not
   comparable with the CMC_GDPS ladder at all.
4. **Re-run the replay with the current selector.** S4 -> S5 stopped being a
   mechanism residual the moment the model was retrained, and will stay
   uninterpretable until a replay is served by the model now in `models/`.

### 2c. Temporal resolution at long lead (added 2026-12-23)

**May claim:** that no Open-Meteo model in the roster is served at a coarser
temporal step at long lead. Measured, not assumed: `probe_native_step.py` tests
each served hour against the linear fill its candidate step would produce, at
every lead, for all eight models. All serve hourly to the end of their range
and then null.

**May claim:** that CMC_HRDPS reaches at least 48 h and MF_ARPEGE_WORLD at
least 102 h, confirmed independently of the source those thresholds came from.

| Do not claim | Why |
|---|---|
| That every stored value past the vendor's documented horizon is model output | The probe detects a *linear* fill. A spline or cubic fill passes as native. The claim supported is "no linear fill detected", which is weaker. |
| A model's maximum lead as a measured figure | The API does not say which run a served hour came from, so each figure is a lower bound on some run's maximum lead, not the model's range. |
| `OM`-sourced ICON global results as ICON global | `icon_global` is identical to `icon_seamless` across the whole overlap and serves past where an 18Z ICON global run (120 h) reaches. It is a spliced product; at minimum its tail is not ICON. Report it as the Open-Meteo ICON *blend*. |
