# Input-error statistics v1 (D-6)

These are summary statistics of forecast-minus-observation errors (public NWP against public observations), written by `scripts/hindcast/export_input_error.py` from the verification lattice in `weather_dev` (`lattice_cases` × `lattice_scores`). The file holds no raw data and no code, so it is safe to copy into `eoir-tda`.

## Files
- `input_error_stats_v1.csv`: one row per variable × source × model × lead bin × site type.
- `input_error_stats_v1.json`:
  - `meta`: provenance, lead bins, sites with distance to the coast, and the coverage gaps.
  - `stats`: the same rows as the CSV.
  - `correlations`: correlation matrices.

## Fields
| Field | Meaning |
|---|---|
| variable | `temperature_2m`, `dewpoint_2m`, `wind_speed_10m`, `cloud_cover`, `relative_humidity_2m`, `visibility` |
| unit | Units of the error (K, K, m s⁻¹, fraction 0–1, percent, m), from `lattice_variables` |
| source | `hindcast`: archived forecasts (dynamical.org) vs ASOS, 2024-04 to 2026-12. `live`: the operational collectors from 2026-12-06 |
| model | GFS, GEFS_MEAN, IFS_ENS_CTRL, AIFS, HRRR (hindcast). Live adds other models with small n |
| lead_bin | Forecast lead range in hours: 0-6, 7-24, 25-48, 49-72, 73-120, 121-168, 169-240, 241-360 |
| site_type | `coastal_buoy` (NDBC), `coastal_land` (land station ≤ 25 km from the Natural Earth 1:10m ocean coastline), `inland`. Great Lakes shores count as inland |
| n | Number of errors in the group |
| bias | Mean error, forecast − observed |
| std | Sample standard deviation of the error |
| p05, p50, p95 | 5th, 50th and 95th percentiles of the error |
| skew | Sample skewness, third standardized moment |
| correlations[] | For each model × lead bin × site type (hindcast, n ≥ 200): the Pearson correlation matrix of errors in T, Td, wind and cloud. Errors are paired at the same station, valid time, lead and model |

Groups with n < 200 carry `n` only, with no statistics.

## Coverage gaps (v1)
- **Sea-surface temperature and air–sea temperature difference:** no HYCOM-vs-NDBC pairs in the lattice yet.
- **Visibility:** live METAR cases only (from 2026-12-06); no hindcast.
- **coastal_buoy:** live cases only (from 2026-12-06), so n is small.
- **Coastal land sample:** 4 of the 28 hindcast sites are coastal (BFI, PQL, SAN, SMO).
