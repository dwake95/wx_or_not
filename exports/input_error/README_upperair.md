# Upper-air input-error statistics, `upperair_v1` (N-23-min)

Written by `scripts/upperair/score_upperair.py`; methods and limits are in `docs/upperair/RESULTS.md`. These are summary statistics of public data only (IGRA v2 radiosondes and NOAA GFS), safe to copy into `eoir-tda`.

## Files
- `input_error_stats_upperair_v1.csv`: the stats rows.
- `input_error_stats_upperair_v1.json`: `meta` (sites, runs, leads, limits, hold-out summary, inversion case counts), `stats` and `correlations`.

## Stats rows

| Field | Meaning |
|---|---|
| variable | `temperature` (K), `dewpoint` (K), `refractivity_optical` (N-units at 10 µm), `inversion_base_height` (m, MSL), `inversion_strength` (K) |
| level | `surface` (GFS 2 m vs the sonde surface level), `<p>hPa` (1000–300 hPa, 17 levels), or `inversion` |
| source | `radiosonde` |
| model | `GFS` |
| lead_bin | 0-6h, 7-24h, 25-48h, 49-72h, 73-120h |
| site_type | `coastal_upperair` (all four sites pooled), or an IGRA station id for one site |
| n, bias, std, p05, p50, p95, skew | Error = GFS − sonde. Statistics only where n ≥ 200, otherwise null. |

## Correlations
One entry per variable (T, Td, N_opt) × lead bin, pooled:
- `levels`: surface plus the pressure levels;
- `matrix`: Pearson correlation of errors between levels, using pairs from the same sounding; null where fewer than 200 pairs;
- `n`: pair counts.

## v2 (2026-12-11, N-23-full)
`input_error_stats_upperair_v2.{json,csv}`: the v1 radiosonde rows unchanged, plus GNSS RO (2025; primary = duct-screened, and no_duct_screen) and NUCAPS (Sep 12 – Dec 10 2026; primary = nearest FOR per overpass, and all_fors). A `variant` column distinguishes them. Results and caveats: `docs/upperair/RESULTS_N23full.md`.
