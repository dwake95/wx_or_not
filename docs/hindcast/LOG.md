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
