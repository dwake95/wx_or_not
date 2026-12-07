# Hindcast pre-registration (Tasks D-3 to D-5)

Written **2026-12-04, before any forecast/observation pair was built or scored.**
Any later change to this file must be a new dated section with a reason. Existing
text is never edited. The git history is the record.

Several items are defaults set by Claude while Dean was offline. They are marked
**[default, pending Dean]**. If Dean changes one, the change goes in as a dated
amendment made *before* test-period results are looked at.

## 1. Period and split
- **Hindcast period:** valid times 2024-04-01 00Z → 2026-11-30 23Z (32 months).
  - This is the period where all five models in SOURCES.md overlap.
- **Train:** decision times 2024-04-01 → 2025-12-31 (21 months, ≈ the first two-thirds).
- **Test:** decision times 2026-01-01 → 2026-11-30 (11 months, ≈ the last third).
  - The test period includes the 2026-05-12 ECMWF IFS 50r1 / AIFS v2 change, so it is
    reported by model version as well as pooled.
- **Embargo:** pairs whose valid time is in test but whose decision time is in train are dropped,
  and vice versa, so lead times can't straddle the split.
- **Secondary, longer run (if time allows):** GFS + HRRR + IFS-ENS-control + GEFS-mean,
  2021-05-01 → 2026-11-30, same 2/3 : 1/3 split. Reported as a robustness check, not as the headline.

## 2. Models
GFS (0.25°), HRRR (3 km), ECMWF IFS ENS control member, ECMWF AIFS Single, GEFS ensemble mean.
All are read from dynamical.org. Every pair row carries `model_version` from the SOURCES.md table.

## 3. Decision times and latency (no-leak rule)
- **Decision times:** 00Z and 12Z daily.
- **Assumed availability latency** (run time → usable):

  | Model | Latency |
  |---|---|
  | HRRR | 1.5 h |
  | GFS | 4.5 h |
  | GEFS | 6 h |
  | ECMWF IFS ENS | 8 h |
  | AIFS | 7 h |

  These are conservative versions of the instruction values (GFS ≈ 4 h, HRRR ≈ 1 h).
- **Run used:** for decision time D, the latest run R with R + latency ≤ D, from that model's
  available init times. Only HRRR's 00/06/12/18Z runs have 48 h leads.
- `lead_h` = valid_time − D, in whole hours.
  - Scored bins: 1–24, 25–48, 49–72, days 4–7 (73–168 h), days 8–15 (169–360 h).
  - A model contributes to a bin only where its run reaches that lead.
- An automated test asserts R + latency ≤ D for every row.

## 4. Matching forecasts to observations
- **Forecast at a site:** nearest grid point for gridded models (HRRR: nearest in projected x/y).
  No interpolation.
- **Observation:** the ASOS report (routine or special; IEM's CSV doesn't say which) nearest the
  top of the hour, within ±30 min, among reports that carry a temperature.
  - Present-weather codes (snow, FZRA, etc.) are the **union over all reports** in (H−30 min, H+30 min],
    because these events are often reported only in special observations.
  - This clarification was added 2026-12-04, before any data was pulled.
- **Forecast time steps:** where a model's steps are coarser than hourly (3-/6-hourly), pairs exist
  only at that model's native valid times. No temporal interpolation of forecasts.
- **Units:** K, m/s, Pa, fraction (cloud), matching the project convention.

## 5. Observation QC (D-2)
- **Range checks:**
  - T: −60 to +55 °C
  - Td ≤ T + 0.5 °C
  - wind: 0–75 m/s
  - gust ≥ sustained wind
- **Flatline:** the same value for 6 or more consecutive hourly reports for T, Td or wind direction
  while wind > 0 removes those hours.
- Every removal is logged with its reason to `docs/hindcast/QC_LOG.md`.
- **Missing gust [default, pending Dean]:** ASOS reports a gust only when it is gusty, so a missing
  gust in an otherwise valid report is set to the sustained wind.
- **Sky cover → cloud fraction:** CLR/SKC 0, FEW 0.1875, SCT 0.4375, BKN 0.75, OVC 1.0.
  Use the maximum layer. VV counts as 1.0.

## 6. Thresholds: Topic 14 (line ratings)
As in the instructions:
- **Conductor:** ACSR Drake 795 kcmil, 75 °C maximum operating temperature, IEEE 738 steady state.
- **Dynamic rating:** wind perpendicular to the line.
- **Ambient-adjusted rating:** temperature only, with assumed wind 0.61 m/s (2 ft/s) perpendicular
  and full clear-sky sun.
- **Solar in the dynamic rating [default, pending Dean]:** clear-sky IEEE 738 solar heating
  × (1 − 0.75 × cloud fraction). The same formula is applied to forecast cloud and to observed sky
  cover, so neither side gets an advantage.
- **Bands:** miss (unsafe overrating) if forecast rating > 1.05 × observed rating; false alarm
  (lost capacity) if < 0.95 × observed rating. Also report at 2% and 10%.

## 7. Thresholds: Topic 5 (wind/PV)
As in the instructions, plus these operational definitions:
- **Crane-lift window [default, pending Dean]:** scored **per site-day** (local day; daylight =
  sun elevation > 0°).
  - Event = at least one run of 6 or more consecutive daylight hours with sustained wind < 10 m/s
    and gust < 15 m/s.
  - The forecast says "yes" if its hourly series has such a run. For 3-/6-hourly models, the
    native steps are linearly interpolated to hourly *for this decision only*, noted as an
    exception to §4.
- **Cut-out risk:** per hour, gust ≥ 25 m/s.
  - **Fallback [default, pending Dean]:** if the train period has fewer than 30 observed events
    across all sites, report it, mark the decision "insufficient sample", and **do not** substitute
    a lower threshold into a hypothesis test.
- **Icing:** per hour; −5 °C ≤ T ≤ +1 °C and (RH ≥ 90% or FZRA/FZDZ/FG-with-freezing reported).
  - For forecasts: RH from T and Td; freezing precipitation from the categorical FZRA flag where
    the model has one.
  - AIFS has no precipitation type, so it uses the RH criterion only. This is noted as a limitation.
- **PV snow/ice:** per hour, snow (SN, SG, PL) or freezing precipitation reported.
  - For forecasts: categorical snow / FZRA / IP flags.

## 8. Scores and uncertainty
- **Scores:** POD, FAR (false alarm ratio), CSI, frequency bias, per decision × model ×
  lead-time bin.
- **Confidence intervals:** 7-day block bootstrap, 1,000 resamples, percentile 95% CIs.
  - Blocks are calendar weeks, resampled jointly across sites, so spatial correlation is kept.
  - RNG seed 20261204.

## 9. Selectors (D-5)
Selectors may use only pairs whose valid time is ≤ the decision time. They are fitted on train
and frozen for test, except the rolling rule, which by design uses trailing data.

- **(a) Best single model:** the model with the best train-period score for that decision and
  threshold, across all leads.
- **(b) Best by lead bin:** the best train-period model in each lead bin.
- **(c) Conditional selection:**
  - the existing XGBoost recommender + regime detector, *if* they run on hindcast pairs without
    code changes beyond I/O;
  - otherwise the rolling rule: highest trailing-60-day CSI for site × lead bin × regime, with
    ties going to selector (b)'s choice.
  - Which one was used is logged.
- **Marginal:** issued when the selected forecast is within ±1 trailing-60-day error standard
  deviation (site × lead bin × model) of the threshold.

## 10. Hypotheses (scored on test only)
- **HD1:** at leads of 1–48 h and the 5% band, (c) reduces unsafe-overrating hours by at least 10%
  relative to (a). The 95% bootstrap CI of the relative reduction must exclude 0.
  - **"Without increasing lost-capacity hours" [default, pending Dean]:** the upper bound of the
    95% CI of (lost-capacity_c − lost-capacity_a) must be ≤ 0 + 2% of baseline lost-capacity
    hours. In other words, an increase above 2% can be ruled out.
  - Both conditions are needed to pass.
- **HD2:** CSI(c) > CSI(a) for the crane-lift window and for icing, at 1–72 h.
  - **[default, pending Dean]** Each decision passes only if the 95% CI of the CSI difference
    excludes 0. Results are reported for each decision separately.
- **HD3:** among decided hours, the share of errors (misses + false alarms) that fall in Marginal
  hours is greater than Marginal's share of hours. One-sided, 95% bootstrap CI of
  (error share − hour share) > 0.

Every hypothesis is reported pass or fail with its CI, including failures.

## Amendment 1 (2026-12-04, before any forecast was pulled or scored)
**§5 flatline rule changed.**
- **Reason:** METAR temperature and dew point are reported in whole °C, so a 6-hour run of
  identical values is ordinary weather, not a stuck sensor. On a test run, the 6-hour rule removed
  5,386 of 23,530 dew-point hours (23%) at SAN.
- **New rule:**
  - T or Td identical for ≥ 24 consecutive hourly reports → removed;
  - wind direction identical for ≥ 12 h while wind > 2 m/s → removed.
- **Completeness:** the §5 / SITES.md 90% completeness test now counts hours with a reported
  temperature **before** QC, so a QC rule can't force a site replacement.

## Amendment 2 (2026-12-04, after test extractions of 3 days of forecasts, before any pairing or scoring)
**Model eligibility per decision.** The test extractions (2025-01-01 → 01-03) found:
- ECMWF IFS ENS: total cloud cover is NaN for inits before 2025-11-20, matching the provider's notes.
- AIFS Single: cloud cover and shortwave radiation are NaN before about 2025-02-25 (its pre-operational period).
- AIFS has no gust and no precipitation type.
- HRRR reaches only 48 h.

**Rule.**
- A model is *eligible* for a decision if it supplies every input that decision needs for ≥ 90%
  of train-period runs.

  | Decision | Inputs needed |
  |---|---|
  | Line rating (dynamic) | T, wind, cloud |
  | Line rating (ambient) | T |
  | Crane-lift | wind, gust |
  | Cut-out | gust |
  | Icing | T, RH |
  | PV snow | precipitation type |

- Ineligible models are excluded from that decision entirely: from every selector and from the
  "best single model".
- Expected eligibility, to be confirmed by `build_pairs.py` and logged:
  - **Line rating (dynamic):** GFS, HRRR, GEFS_MEAN. IFS (no cloud in train) and AIFS (cloud only
    from 2025-02) are excluded.
  - **Crane-lift, cut-out:** GFS, HRRR, GEFS_MEAN, and IFS_ENS_CTRL only if its gust (NaN until
    2024-11-12) covers ≥ 90% of train runs (it will not: about 66%) → excluded.
  - **Icing:** all five models.
  - **PV snow:** GFS, HRRR, GEFS_MEAN, IFS_ENS_CTRL.

**Lead coverage.**
- Selector (a) "best single model" must cover every lead in the range being scored.
  - For a range that goes past 48 h (for example HD2's 1–72 h), HRRR can't be (a).
- Selectors (b) and (c) may use HRRR wherever it has a forecast for that lead.

**Ensemble categorical flags.**
- GEFS_MEAN precipitation-type values are the fraction of members with the flag set.
- "Yes" means ≥ 0.5.

## Amendment 3 (2026-12-04, before any pair was built or scored)
These definitions were left open by the instructions and are fixed here.

**3a. Selector (c) implementation.**
- The existing XGBoost recommender (`src/ml/model_recommender.py`) trains from the live database's
  `training_samples` table and can't run on hindcast pairs without more than I/O changes.
- Per §9, selector (c) is therefore the transparent rolling rule.

**3b. Score used to rank models (for selectors a, b and c).**
- **Topic 5 decisions:** CSI.
- **Topic 14:** within-band rate at the 5% band, i.e. the share of hours with
  |forecast rating / observed rating − 1| ≤ 0.05.
  - This is neutral between misses and false alarms, so the selectors are not tuned toward either.
  - HD1 is then tested on misses and false alarms separately.

**3c. Regime (for selector c).** Two-way classification, known at decision time:
- **Wind class:** from the median forecast 10 m wind of all eligible models at that site and
  valid time: < 3, 3–8, > 8 m/s.
- **Day or night** at the valid time: sun elevation > 0°.
- 6 regimes in total.

**3d. Rolling rule.**
- Uses pairs with valid_time ≤ D − 1 h (already verified at decision time) and valid time within
  the 60 days before D.
- Scope: same site, lead bin and regime.
- If a model has fewer than 20 such pairs, or for ties, selector (b)'s choice is used.

**3e. Marginal.**
- **Topic 5:** the selected forecast of the deciding variable is within ±1σ of the threshold, where
  σ = standard deviation of that model's forecast-minus-observed error for that variable, site and
  lead bin over the trailing 60 days. Deciding variables:
  - cut-out: gust vs 25 m/s;
  - icing: T vs −5 °C and +1 °C, and RH vs 90%;
  - crane: hourly wind vs 10 m/s and gust vs 15 m/s; a day is Marginal if any daylight hour in the
    best 6-hour window is Marginal.
- **Topic 14:** the selected model's trailing-60-day σ of relative rating error (f/o − 1), for
  that site, lead bin and regime, exceeds the 5% band.
- **HD3** is scored per decision. Overall pass requires pass on Topic 14 (5% band) and at least
  2 of 3 Topic 5 decisions with enough events (cut-out may be "insufficient sample").

**3f. Line-rating inputs.**
- Station elevation is from the IEM station metadata.
- Line azimuth is 90° for every site.
- Rating hours need valid T, wind and cloud on both the forecast and the observed side.

## Amendment 4 (2026-12-06, approved by Dean; written before any test-period decision was scored)
**Basis:** the train-only trial in LOG.md (2026-12-05/06). Only decisions before 2026-01-01 had been
scored. Pseudo-split: train < 2025-07-01, pseudo-test 2025-07 → 2025-12.

**4a. Topic 14 inputs (all models, all selectors).**
- **Wind floor:** forecast and observed 10 m wind are floored at 0.61 m/s, the IEEE 738 still-air
  value. ASOS reports winds under 3 kt as calm (0 m/s).
- **Bias correction:** for T, wind and cloud fraction, subtract the model's mean forecast-minus-
  observed error at that site and lead bin.
  - The mean is over valid dates in the 30 days before the decision date.
  - Requires ≥ 20 pairs; otherwise the raw forecast is used.
  - Corrected wind is clipped ≥ 0 and cloud to [0, 1].
- Topic 5 inputs are unchanged.

**4b. HD1 is kept exactly as registered.**
- It is scored twice: on the original inputs (the registered result, reported first) and on the
  4a inputs (reported alongside).
- Neither the threshold nor the pass rule changes.

**4c. New hypothesis HD1b (capacity at fixed risk), Topic 14, 1–48 h, 4a inputs.**
- **Conservative rating** for the selected model:
  - R_cons = f_dyn / (1 + max(q, 0)).
  - q is the 95th percentile of that model's relative rating error r = f_dyn / o_dyn − 1, at
    that site and lead bin, over valid dates in the 60 days before the decision date (n ≥ 50).
  - If n < 50, q is pooled over all Topic 14 sites for that model and lead bin.
  - If there are still fewer than 50, the hour uses AAR.
- **Operational rating:** R_op = max(R_cons, AAR_f).
  - AAR_f is the ambient-adjusted rating from forecast temperature, 0.61 m/s wind and full sun.
- **Unsafe hour:** R_op > 1.05 × o_dyn, the same 5% tolerance as HD1.
- **Capacity gain:** G = mean(R_op / AAR_f) − 1.
- **HD1b passes if all of the following hold:**
  - (i) G(c) − G(a) > 0, with the 95% block-bootstrap CI lower bound > 0;
  - (ii) unsafe rate(c) ≤ 5%;
  - (iii) unsafe rate(c) ≤ unsafe rate(a) + 0.5 percentage points.
- **Also reported:** G(c) with CI (capacity unlocked above AAR), the unsafe rate of AAR itself,
  and the 90th and 99th percentile variants (information only).

**4d. Topic 14 Marginal (replaces the Topic 14 rule in 3e).**
- Marginal if the selected model's trailing σ (as in 3e) exceeds the 80th percentile of σ over
  all train-period selector (c) rows.
- The 3e rule flagged 98–99% of hours in the trial, so it carries no information.
- The 3e result is still reported for information.
