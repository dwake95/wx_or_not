# Input-error statistics, `v1` (Task D-6)

Written by `scripts/export_input_error_stats.py`. Every number here can be
rebuilt by rerunning that script; nothing is hand-edited.

These are **summary statistics of public data only** — NOAA and ECMWF model
output verified against METAR, ASOS and NDBC observations — so the files are
safe to copy into `eoir-tda`. No code crosses between the repos.

The consumer is `eotda/input_error.py` (Task N-1).

## Files

- `input_error_stats_v1.csv` — the stats rows, one per cell.
- `input_error_stats_v1.json` — `meta`, `stats` and `correlations`.
- `README_upperair.md` — the separate upper-air export (`upperair_v1`), which
  covers pressure levels and inversions. Different table, different script.

## Error convention

`error = forecast − observation`, in the canonical unit of the variable. A
positive `bias` means the model reads **high**: too warm, too windy, too moist.

## Stats rows

| Field | Meaning |
|---|---|
| `variable` | `temperature_2m` (K), `dewpoint_2m` (K), `relative_humidity_2m` (percent), `wind_speed_10m` (m s⁻¹), `wind_gust_10m` (m s⁻¹), `cloud_cover` (fraction 0–1), `visibility` (m), `mslp` (Pa) |
| `model` | the model, or `POOLED` |
| `site_type` | `coastal_buoy`, `open_ocean`, `coastal_land`, `inland` |
| `lead_bin` | `0-6h`, `7-24h`, `25-48h`, `49-72h`, `73-120h`, `121-192h`, `193-360h` |
| `n` | paired forecast/observation cases in the cell |
| `bias` | mean error |
| `std` | sample standard deviation of the error |
| `p05`, `p50`, `p95` | 5th, 50th and 95th percentile of the error |
| `mae` | mean absolute error |
| `rmse` | root mean squared error |

A cell is omitted entirely when `n` is below `meta.min_n` (default 200) rather
than reported with a wide, meaningless interval.

### `POOLED` rows

`eotda/input_error.py` is called as `(variable, lead_time, site_type)` — it
takes **no model argument** — so each variable × lead_bin × site_type also
carries a `model = POOLED` row. The TPOC's guidance that "Navy NWP will
suffice, use public models as stand-ins now" is what makes a pooled public-model
row the right stand-in.

`POOLED` is computed from the underlying errors in one pass
(SQL `GROUPING SETS`), **not** by averaging the per-model summaries. Averaging
would be wrong for `p05`, `p50` and `p95`: a quantile of a mixture is not the
mean of the quantiles.

Because the per-model `n` values differ by three orders of magnitude here
(GFS has millions of cases, RAP and the ECMWF pair have thousands), `POOLED` is
dominated by whichever models have the longest record. It is a
"representative public NWP" distribution, not a model-neutral one.

## Correlations

One block per `site_type` × `lead_bin`, over
`temperature_2m`, `dewpoint_2m`, `wind_speed_10m`, `cloud_cover`:

- `matrix` — Pearson correlation of the **errors** between each variable pair,
  using only cases at the same station, valid time, model and lead;
- `n_joint_times` — how many such joint cases the block rests on;
- diagonal entries are 1.0; a pair with too few joint cases is `null`.

N-1 samples a correlated Gaussian, so it needs the off-diagonal terms. Without
them a sampled "cold and dry" case would be as likely as "cold and moist",
which the physics does not support.

## What this table does not cover — read before using it

### Sea-surface temperature and air–sea temperature difference are missing

This is the important one. `meta.coverage_gaps` records it in the file itself.

N-2 drives the marine surface layer from the **air–sea temperature
difference**, and N-5 expects that difference to dominate the output variance.
Its input error is therefore the single most consequential entry in this
table — and it is **absent**.

The gap is entirely on the forecast side:

- **Observations exist.** NDBC `water_temperature` has ~181,000 rows through
  2026-12-23, alongside `air_temperature_2m` at the same buoys, so the observed
  difference is computable today.
- **Forecasts do not.** HYCOM is the only SST source. Its cron was disabled on
  2026-12-07 when the `GLBy0.08/expt_93.0` endpoint was found frozen at
  2024-09-05. The collector was repointed to `ESPC-D-V02` the same day but the
  cron was never switched back on, so only 246 forecast rows exist, last init
  2026-12-06. Zero verification cases ever formed.

Until HYCOM collects again, an EO/IR run that needs air–sea difference error
has no measured distribution to draw from. Do not substitute a guessed one.

### Open-Meteo models are excluded

Ten of the eighteen models in the verification lattice are listed in
`meta.models_excluded`. Until the 2026-12-23 fix they carried the **collection
hour** as `init_time`, so their `lead_time_hours` is wrong by the gap between
collection and the real run — and lead is the axis this entire table is indexed
on. They are excluded rather than silently averaged in. `--include-open-meteo`
overrides this; the lead bins will be smeared if you do.

`IFS_ENS_CTRL` is excluded for a different reason, recorded in
`meta.models_not_in_roster`: it is absent from `model_roster`, so its
`init_time` provenance cannot be established. It holds ~4.1M cases over 2.7
years and is worth reinstating once its source is confirmed.

### Other limits

- **`wind_direction_10m` is deliberately absent.** Its error is angular — 350°
  and 10° are 20° apart, not 340° — and this table carries linear statistics
  only.
- **`visibility` is censored at 16,093 m** (10 statute miles) on both sides, so
  its upper tail understates true forecast spread.
- **`cloud_cover` observations take five distinct values**, the METAR sky-cover
  categories mapped to octa midpoints. Treat its error distribution as coarse.
- **HRRR `dewpoint_2m` is excluded** by `lattice_exclusions`: a 14.3 K cold bias
  and 0.138 correlation with observations indicate a wrong GRIB field or level,
  not a real error distribution.
- **`coastal_buoy` rests on two stations** and `open_ocean` on nine. Treat the
  marine rows as thin.
- **Site classification** uses distance to the Natural Earth 1:10 m coastline,
  threshold 25 km — the same rule as `docs/upperair/SITES.md`. Each station's
  `coast_km` is in `meta.sites` so any reclassification is auditable.
- The period runs from 2024-03-31, but **only GFS, GEFS_MEAN and HRRR span it**.
  RAP, NBM and the ECMWF pair begin 2026-12-06. Check `n` per cell before
  comparing models to each other.
