# Phase ER: Extended-range renewable output backtest (ERCOT)

**Purpose:** Test, with public data only, whether Wx or Not's conditional
model-selection approach gives useful skill for wind and solar output 10–20 days
ahead. Results feed the DOE SBIR pitches (Topic 5 primary, Topic 14 Phase II
extension). Pitches are due **Dec 16, 2026, 2:00 PM ET**, so prioritize Tasks ER-1
to ER-6. ER-7 and ER-8 are stretch goals.

**Repo:** `~/projects/weather-model-selector`. Branch: `feature/extended-range-backtest`.
Follow `.claude/instructions.md`: GitHub Flow, conventional commits
(`feat(er): ...`), commit often, open a PR, never commit to `main`.
New code goes in `src/extended_range/`, scripts in `scripts/extended_range/`,
and the report in `docs/extended_range/`.

**Storage:** Raw and derived files go on the NAS under
`/mnt/nas/weather-data/weather-archive/extended_range/`. Skip and log a warning
if the NAS is not mounted. Never write large files to the local disk; remember
the 108 GB dump incident. Tabular results go in TimescaleDB (`weather_dev`) in a
new schema, `extended_range`.

**Honesty rules (non-negotiable)**
- Split train and test by time: train on 2020-10-01 → 2023-12-31, test on 2024-01-01 → latest.
  Tune nothing on the test period.
- The hypotheses below are pre-registered. Report every one, including failures.
- Never weaken a threshold or a test to make a result "pass".
- Every figure and number in the report must be reproducible with one script.

---

## Data sources (all public)

| Data | Source | Notes |
|---|---|---|
| Truth: hourly wind and solar generation, ERCOT | EIA-930 via API v2, `electricity/rto/fuel-type-data`, respondent `ERCO` | Free API key in env var `EIA_API_KEY`. In the Q1 2025 release EIA split wind and solar into sub-types (e.g. "with integrated storage"); sum the sub-types back into wind and solar totals. |
| Installed capacity, ERCOT wind and solar | EIA-860M monthly generator inventory | Gives a monthly capacity series and plant lat/lon. Needed for capacity factor (CF) and for weighting by plant capacity. |
| Forecast A: NOAA GEFS, 31 members, 35 days, 00Z | dynamical.org Zarr: `https://data.dynamical.org/noaa/gefs/forecast-35-day/latest.zarr` | Init 2020-10-01 → present; 0.25° to day 10, 0.5° after. CC BY 4.0, so cite "NOAA GEFS from dynamical.org". |
| Forecast B: ECMWF IFS ENS, 51 members, 15 days | dynamical.org catalog `ecmwf-ifs-ens-forecast-15-day-0-25-degree` | Init 2024-04-01 → present, so test period only. Use for the multi-model comparison in ER-6. |
| Analysis (for training the transfer function) | dynamical.org `noaa/gefs/analysis/latest.zarr` | 2000 → present, 3-hourly, 0.25°. |

Read only the needed variables over a Texas bounding box (lat 25.5–36.6,
lon −106.7 to −93.5): `wind_u_100m`, `wind_v_100m`,
downward shortwave radiation, `temperature_2m`, and 500 hPa geopotential height (for regimes).
Use xarray with zarr ≥ 3 (lazy reads). The `dynamical-catalog` package needs
Python 3.12+; use a separate venv if the main project runs an older Python.

---

## ER-1: Truth data

1. Add `src/extended_range/eia.py`. Pull hourly ERCO wind and solar from 2020-10-01
   to the latest available, with paging and retry/backoff. Cache raw JSON on the NAS.
2. Pull EIA-860M monthly ERCOT wind and solar capacity (MW) plus plant
   lat/lon. Build `capacity_monthly` and `plants` tables.
3. Compute hourly and daily capacity factor: generation ÷ that month's operating capacity.
4. **Done when:** table `extended_range.cf_daily(date, wind_cf, solar_cf, combined_cf)` is
   loaded, gaps are logged, and a QC plot of daily CF over time shows no step changes
   from capacity growth.

## ER-2: Capacity-weighted weather features

1. For each plant, use the nearest grid point. Combine plants by capacity weight:
   - Wind: mean of a generic power-curve transform of 100 m wind speed
     (cut-in 3 m/s, rated 12 m/s, cut-out 25 m/s, cubic between cut-in and rated).
   - Solar: mean daily downward shortwave radiation, plus the clear-sky index.
2. Build daily features from the GEFS analysis for 2020-10 → present.
3. **Done when:** `extended_range.features_analysis_daily` is loaded and its correlation
   with daily CF on the training period is reported. Expect wind r > 0.8 and solar r > 0.8.
   If not, investigate before going on.

## ER-3: Weather-to-output transfer function

1. Fit a daily CF model for wind and for solar on the training period:
   start with linear regression on the ER-2 features plus month-of-year
   terms, then gradient boosting. Keep the simpler model unless the boosted one
   cuts held-out MAE by more than 10%.
2. Validate on 2024 → latest using **analysis** inputs, which gives the ceiling on forecast skill.
3. **Done when:** test MAE and R² are reported. This is the "perfect forecast" bound.

## ER-4: Forecast CF ensembles

1. For every GEFS 00Z init time, extract ER-2 features for each member and each lead day 1–35
   (daily means), then apply the ER-3 model. The result is a CF ensemble with 31 members per lead day.
2. Do the same for ECMWF ENS (51 members, lead days 1–15) for test-period inits.
3. Store results in `extended_range.cf_forecast(init_date, model, member, lead_day, wind_cf, solar_cf)`.
4. Process inits incrementally and resume after interruption. Log throughput.

## ER-5: Events and weather regimes

1. **Energy-drought event:** a combined-CF daily value below the 10th percentile for its
   calendar month (from training-period climatology) on ≥ 2 consecutive days. Also
   define a weekly event: 7-day mean CF in the lowest decile.
2. **Regimes:** k-means (k = 4–6, chosen by silhouette on training data only) on
   daily 500 hPa height anomalies over North America from the GEFS analysis. Reuse
   the Phase 1 regime-classification code if it already exists. Assign a forecast
   regime to every member and lead day.
3. **Regime confidence:** the fraction of members in the modal regime for each
   forecast window.

## ER-6: Verification and pre-registered hypotheses

**Baselines:** climatology (by day-of-year, ±15-day window, training period) and
persistence (the last observed 7-day mean).

**Lead windows:** days 1–3, 4–7, 8–14, 15–21, 22–28.

**Metrics**
- Weekly-mean CF: CRPS and CRPS skill score (CRPSS) against climatology.
- Event probability: Brier skill score, reliability diagram, ROC area.
- Decision metrics at a "watch" threshold (issue a watch when p ≥ p*, with p* chosen on
  the training period only): POD, FAR (false alarm ratio), CSI, matching
  `docs/verification_methodology`.
- Confidence intervals: block bootstrap with 7-day blocks, 1,000 resamples.

**Hypotheses** (report every one, pass or fail)
- **H1:** GEFS weekly-mean wind CF has CRPSS > 0 against climatology for days 8–14, with the 95% CI
  above 0. Also report days 15–21; no claim is made in advance.
- **H2 (core Wx or Not hypothesis):** for days 10–20, the drought-event Brier skill
  score is higher when regime confidence is in the top tercile than when it is in the bottom
  tercile, with the 95% CI of the difference above 0. These are the "windows of opportunity".
- **H3:** for days 1–15 in the test period, a skill-weighted GEFS + ECMWF blend (weights
  learned by lead and regime, on data before each forecast date only) beats the best
  single model on CRPS.

**Done when:** `docs/extended_range/backtest_report.md` contains the results tables,
figures (CRPSS vs lead time, reliability diagrams, the H2 comparison) and one plain-language
paragraph per hypothesis.

## ER-7 (stretch): Case studies

For the five largest test-period combined-CF droughts, plot how the forecast
probability evolved over days −20 to 0. Report the first lead time at which a
watch would have been issued, and how many false watches came in the same season.

## ER-8 (stretch): Marine energy extension

Repeat ER-2 to ER-6 for wave power at 2–3 NDBC buoys (already ingested) using
wave power flux P ≈ 0.49·Hs²·Te (kW/m). For the forecast, use the GEFS wave ensemble if it can be
reached through public archives; if not, record that and stop.

---

## Reporting back

After each task, post in the PR description: the task ID, the key numbers, and
anything that blocked progress. Keep a running `docs/extended_range/LOG.md`.
