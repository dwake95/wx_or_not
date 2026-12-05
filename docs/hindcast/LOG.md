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
