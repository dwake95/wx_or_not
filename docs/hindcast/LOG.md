# Track D hindcast log

## 2026-12-04: setup, D-1 (in progress)
- Work is on branch `feature/hindcast-sbir` in a separate git worktree (`~/projects/wms-hindcast`),
  so it doesn't collide with the parallel cleanup session in the main checkout.
- **Task 0** is owned by the parallel cleanup session.
  - At 23:00 PST the following were failing on statement timeouts caused by a 1.6 TB
    `model_forecasts` table: verification (no rows since 2026-12-03 10:12), the health monitor,
    and the purge.
  - `/data/weather` was at 99%.
  - The hindcast does not depend on that table.
- **D-1:** all five primary models (GFS, HRRR, IFS ENS ctrl, AIFS, GEFS mean) are available on
  dynamical.org with overlap 2024-04-01 → present.
  - Four of them also overlap 2021-05-01 → present.
  - The done-criterion (≥3 models, ≥2 yr overlap) is met.
  - Dean's own archive list is still pending.
- **Benchmark:** 2.7–3.9 MB and about 0.08 s per run × variable × spatial chunk. Estimated full
  pull is about 1.5 TB of network reads, 9–12 h. Only point extracts are stored (Parquet on the NAS).
- **Data-source note:** `data.dynamical.org` URLs were shut down 2026-09-30. Phase ER loaders that
  use them are likely broken.
- **Blockers / failed sources:** none yet. HIFLD Open is offline; using the DataLumos archive.
- `PREREG.md` was written before any pairs were built.

## 2026-12-04 (late): D-2 done; D-3 pull running; D-4/D-5 code written
- **D-2 sites:** 20 Topic 14 + 9 Topic 5 stations (28 unique).
  - Three selection ↔ completeness iterations; 20 stations excluded for < 90% hourly data (listed in SITES.md).
  - Pacific NW has no qualifying PV site.
  - The HIFLD layer is still served from the original ArcGIS org (last edited 2023-09).
  - "NOT AVAILABLE" status is kept (unknown, not out of service).
- **D-2 observations:** IEM ASOS, 2024-03-25 → 2026-12-01, QC per PREREG amendment 1.
  - The original 6-hour flatline rule removed 23% of SAN dew points (integer-°C reporting).
    It was replaced before any scoring.
- **D-3:**
  - **Forecast pull:** about 1.5–2 TB of network reads, running in detached processes (logs in `logs/fetch_*.log`).
  - **Variables:** swdown and precipitation were dropped (not scored) to cut volume.
  - **Run availability:** `ingested_forecast_length` is NaT for back-filled history, so a missing
    run is handled in `build_pairs.py` by falling back to the next-older run.
- **Data gaps that change eligibility (amendment 2):**
  - IFS ENS has no cloud cover before 2025-11-20.
  - AIFS has no cloud or solar before about 2025-02.
  - AIFS has no gust or precipitation type.
  - Effect: Topic 14 runs on GFS, HRRR and GEFS_MEAN only.
- **D-4 line rating:** `linerate` 5.1.1 (MIT) IEEE 738 reproduces the standard's Drake worked
  example (1025 A, and qc/qr/qs within 1–2%). Tests are in `tests/hindcast/`.
- **D-5:** the existing XGBoost recommender reads the live `training_samples` table, so selector (c)
  is the pre-registered rolling rule (amendment 3).
- **Blocked / failed sources:**
  - DataLumos (HIFLD archive) needs a login; the live ArcGIS layer is used instead.
  - Dean's own archive list has not been received.
- **Resource note:** the forecast pull saturates the 1 Gbps link for several hours.

## 2026-12-05 (early): pairs built (4 of 5 models); scorer debugged on train-only data
- **D-3 pull:** HRRR, IFS_ENS_CTRL, AIFS and GEFS_MEAN are complete (33 months each).
  - GFS ran at about 50 min/month while the link was shared, about 7 min/month alone; due around 05:30.
  - Point extracts total 326 MB on the NAS.
  - `build_pairs.py` gives 1,948 decisions per model, with zero run fallbacks.
- **Scorer debug (`HINDCAST_DRYRUN`):** pseudo-train < 2025-07-01, pseudo-test 2025-07-01 → 2025-12-31.
  No 2026 decision was loaded. GFS is not included yet. Bugs fixed (commit 9f4c422):
  - Selector bookkeeping.
  - Crane obs taken from model output times: 3-hourly GEFS lost every day.
  - Scalar CSI.
- **Pseudo-test readings (train data; not results):**
  - **HD1 would fail.** Unsafe-overrating change with (c) vs (a) is −1.1% (95% CI −2.6% to +0.5%).
    Lost-capacity hours fall by 2,739 (−8.6%); the within-5% rate rises from 24.2% to 26.1%.
  - **Every model overrates.** 5% band: miss ≈ 48%, false alarm ≈ 28%, in band ≈ 24%.
    Likely cause: ASOS reports winds under 3 kt as calm (0 m/s), which pushes the observed
    rating down. Model choice cannot remove a bias shared by every model.
  - **Ranking alternatives, explored on train data only and NOT adopted.** Pre-registered ranking is
    the within-band rate. Ranking by (1 − miss5) gives an unsafe cut of +7.9% with lost capacity +3,686 h.
    Ranking by (1 − miss5 − 0.5·fa5) gives +6.9% with +2,536 h. The HD1 limit is +637 h.
    None meets HD1, so the pre-registered method is kept unchanged.
  - **Topic 14 Marginal flag is almost always on** (about 98% of hours). Trailing σ of relative error
    is about 25%, against the 5% rule in amendment 3e. So HD3-T14 "passes" by a trivial margin
    (+0.2 pp). The scorecard now prints the share of calls flagged Marginal so this cannot be missed.
  - **HD2:** icing CSI +0.076 (CI −0.021 to +0.155), crane +0.002 (CI −0.002 to +0.005).
    Cut-out has 34 train events: enough for the ≥ 30 rule, but CIs are wide.
- **Holding the real test-period run** until Dean has seen this and confirmed the "pending Dean"
  defaults. Running it first would make any later change to those defaults look like tuning on test.
- **05:00 GFS done; D-3 complete.** Pairs: GFS 10.7M, GEFS_MEAN 5.3M, IFS_ENS_CTRL 4.3M, AIFS 3.2M,
  HRRR 2.3M. Zero run fallbacks. All GFS runs are v16.3 (v17 not seen in the archive).
- **Train-only dry run, all 5 models.** Topic 14 eligible models are GEFS_MEAN, GFS and HRRR.
  Best single and best-by-bin are both GFS.
  - HD1 unsafe-overrating change: +0.4% (CI −0.4% to +1.2%). Lost capacity −3,602 h. HD1 would fail.
  - HD2: crane +0.004 (CI −0.001 to +0.009); icing −0.003 (CI −0.020 to +0.020).
  - Share of calls flagged Marginal: T14 99.4%, cut-out 1.1%, icing 17.5%, crane 7.3%.
  - The real test-period run is still on hold for Dean.

## 2026-12-06: trial of candidate method options (train-only, Topic 14)
Pseudo-test is 2025-07 → 2025-12, 1–48 h, 5% band; GFS is the best single model in every variant.
The options are env switches in `score_hindcast.py` (default off). Not pre-registered yet.

| variant | unsafe rate a → c | lost-capacity rate a → c | in-band a → c | HD1 reduction (95% CI) | HD1 |
|---|---|---|---|---|---|
| as registered | 48.4% → 48.2% | 26.4% → 25.3% | 25.2% → 26.4% | +0.4% (−0.4, +1.2) | fail |
| 0.61 m/s wind floor | 44.7% → 43.7% | 26.4% → 26.0% | 28.8% → 30.3% | +2.4% (+1.4, +3.3) | fail |
| 30-day bias correction | 39.7% → 39.2% | 34.6% → 33.4% | 25.7% → 27.5% | +1.3% (+0.2, +2.6) | fail |
| both | 34.9% → 33.4% | 34.6% → 33.7% | 30.5% → 32.9% | +4.2% (+2.8, +5.6) | fail |

- Bias correction plus the floor cuts unsafe overrating from 48% to 35% for *every* model.
  Lost capacity rises in exchange (26% → 35%).
- Model selection on top of that adds a real but small gain: 4%, significant, against the 10% target.
- Against the ambient-adjusted rating (AAR: forecast temperature, 0.61 m/s, full sun; "both"
  variant), forecast dynamic ratings average 1.37× AAR capacity. AAR is > 5% above the observed
  dynamic rating in only 0.1% of hours.

## 2026-12-06: amendment 4 implemented; train-only HD1b trial
Pseudo-test 2025-07 → 2025-12, Topic 14, 1–48 h. Amendment 4a inputs; GFS is the best single model.

- **HD1b at the 95% level:**
  - Capacity above AAR (selection): +10.5% (CI 9.6 to 11.5).
  - Best single model: +10.2%. Selection minus best single: +0.28 pp (CI 0.10 to 0.44).
  - Unsafe hours (> 5% over the true rating): selection 2.9%, best single 2.85%, AAR 0.06%.
  - All three pass criteria are met in the trial. Note: criterion (i) only asks for gain > 0, and
    the selection gain is small.
- **90% level:** gain +15.7%, unsafe 6.3%. **99% level:** gain +4.2%, unsafe 0.6%.
- **Topic 14 Marginal flag (4d):** on 22% of hours (the 3e rule gives 99%).
  HD3-T14 excess error share: +2.3 pp (CI 2.1 to 2.6).
- **HD1 (4a inputs):** +4.2%, still a fail.
- Waiting for Dean's go-ahead before the test-period run.

## 2026-12-07 00:05: test-period run (D-4/D-5), run once
- Dean gave the go-ahead after the amendment 4 trial. The real split was scored once:
  `HINDCAST_REGISTERED=1` run, then the main run, then `make_scorecard.py`.
- **HD1 as registered: FAIL.** +0.9% (CI −0.1 to 1.8).
- **HD1 on 4a inputs: FAIL.** +4.1% (CI 2.9 to 5.2).
- **HD1b: PASS.**
  - Capacity above AAR: +12.7% (CI 11.8 to 13.7) at the 95% level.
  - Selection minus best single: +0.3 pp (CI 0.2 to 0.4).
  - Unsafe hours: 3.0%; AAR 0.05%.
- **HD2: FAIL.** Icing +0.012 (CI 0.001 to 0.023) passes; crane +0.004 (CI −0.001 to 0.010) does not.
- **HD3: PASS.** T14 excess error share +2.5 pp with 21.5% of hours flagged; Topic 5 decisions 3/3.
- Plotting only changed afterwards (hour format in SCORECARD.md); no number was recomputed.

## 2026-12-07: post-hoc analyses (requested after the test run; NOT pre-registered)
`scripts/hindcast/posthoc_conditional.py` writes `docs/hindcast/POSTHOC.md`.
- **Night baseline check.** The ambient-adjusted rating already uses the sun's position: solar
  heating is zero at night, so night AAR is about 15% higher than at noon. "Full sun" in
  amendment 4c means clear sky at the actual sun angle. No change needed.
- **When the gain occurs (HD1b, 95% level, selector c):**
  - All hours: 12.7%.
  - Top-10% balancing-authority demand hours (EIA-930): 15.7%.
  - Top-10% temperature hours: 18.2%.
  - Local midday: about 25%; night: about 7%.
  - Unsafe rate: 2.5–3.8% in every subset.
- **Equipment cap.** If other equipment limits the rating to 1.1× / 1.2× / 1.3× AAR, the mean gain
  is 5.0% / 8.4% / 10.6%.
- **Sensitivity at the 95% level** (`HINDCAST_SENS_TAG` runs):
  - Sheltered wind ×0.8: 11.2%. ×0.6: 9.0%.
  - No line-side observations (no bias correction, pooled margin): 9.7%.
  - Wind 45° to the line: 8.7%. Wind 20°: 3.6%.
  - Combined (45°, ×0.8, no local obs): 5.5%.
  - In the angle cases the AAR itself exceeds the angled "truth" in 13–24% of hours. Most of the
    unsafe rate there comes from the AAR floor, not from the forecast.
- **Wholesale prices and congestion:** EIA-930 has no prices. That would need ISO LMP data
  (CAISO, MISO, PJM, ERCOT). 7 of 20 sites are in ISO/RTO balancing authorities; most western sites are in CAISO's real-time imbalance market, which also publishes prices.
