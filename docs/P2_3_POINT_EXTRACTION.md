# P2-3: point extraction, first wave

**As of 2026-12-22.** GFS is on the new path. The Open-Meteo run times are
resolved and recorded; switching that collector over is the next step.

## GFS

`src/collectors/gfs_points_collector.py` fetches only the GRIB messages it needs
from NODD, using the `.idx` byte ranges, and writes one row per
(site, variable, lead).

| | old grid path | new point path |
|---|---:|---:|
| lead hours per cycle | 6 | **161** |
| variables | 4 | **12** |
| sites | 64 | **66** |
| rows per cycle | — | 127,446 |
| grid rows written | ~50 GB/day | none |

Scheduled at 16:30, 22:30, 04:30 and 10:30 local (UTC−8), which is each cycle
plus 4.5 h. GFS lands about 3 h 40 m after the cycle.

**Validated against the old path** at the same cycle and lead: temperature
median |difference| 0.37 K, MSLP 0.15 hPa, winds 0.3–0.5 m/s. Every one of the
largest disagreements is at a site where the old path's `distance_km` was
15–30 km, because its strided grid put the nearest sampled cell that far from
the station. The new path interpolates from the true neighbours.

Three correctness choices worth knowing:

- **Accumulated precipitation is filed at the end of its window.** The `.idx`
  states the window (`APCP:surface:0-3 hour acc fcst`), so it is read rather
  than assumed. This is the defect the grid path has (P2-2 defect 4). At lead 0
  no accumulation exists, so f000 yields 9 fields and every later lead 10.
- **Surface type decides the interpolation.** Where a site's four surrounding
  cells disagree on land vs sea, the nearest cell of the matching type is used
  instead of interpolating across the shoreline. No coastal-site list is needed:
  the land mask decides. Of one cycle's rows, 540 were bilinear and 120
  nearest-same-surface.
- **A verified row is never overwritten.** `ON CONFLICT` updates only where
  `verified_at IS NULL`, so a value that verification has already scored stays
  as the record of what was served.

Also noted: GFS's 0.25° cell at Leadville, Colorado (3,026 m) behaves like
~3,600 m, giving 656 hPa surface pressure. That is real terrain smoothing, not
an extraction fault, and it is a known limit on mountain sites.

## Open-Meteo run times — resolved

`open_meteo_collector.py:212` says "Open-Meteo doesn't expose exact init_time".
**That is wrong.** Per-model run metadata is published at
`https://api.open-meteo.com/data/<slug>/static/meta.json`:

- `last_run_initialisation_time` — the exact run
- `last_run_availability_time` — when it became fetchable
- `update_interval_seconds` — the cycle cadence
- `temporal_resolution_seconds` — the model's own publication step

The slug is **not** the API's `models=` parameter. Resolved on 2026-12-22:

| model | slug | native step | run → available |
|---|---|---:|---:|
| CMC_HRDPS | `cmc_gem_hrdps` | 1 h | +4.5 h |
| DWD_ICON_GLOBAL | `dwd_icon` | 1 h | +5.2 h |
| JMA_GSM | `jma_gsm` | 6 h | +9.5 h |
| MF_ARPEGE_WORLD | `meteofrance_arpege_world025` | 1 h | +4.8 h |
| OM_ECMWF_IFS | `ecmwf_ifs025` | 3 h | +7.1 h |
| OM_ECMWF_AIFS | `ecmwf_aifs025_single` | 6 h | +6.1 h |
| UKMO_GLOBAL | `ukmo_global_deterministic_10km` | 1 h | +6.9 h |
| GFS_SEAMLESS | `ncep_gfs025` | 1 h | +6.0 h |
| DWD_ICON_SEAMLESS | `dwd_icon` | 1 h | +5.2 h |
| CMC_GDPS | *unresolved* | 3 h | — |

All update every 6 h except CMC_GDPS, which is 12-hourly.

**CMC_GDPS has no live metadata.** The `cmc_gem_gdps` dataset ends 2026-05-26
(`data_end_time` 2026-06-05) while the API still serves fresh GDPS, and no other
slug resolves. Its data is genuine: checked pairwise against the other globals
at KSAN over 24 h, it agrees with OM_ECMWF_IFS on 1.8% of values and with
MF_ARPEGE_WORLD on 0.4%, which is rounding coincidence, not duplication. Its
exact run time stays underived until the live slug is found.

## The finding that matters most: interpolated leads

`temporal_resolution_seconds` shows several of these models are published 3- or
6-hourly and interpolated to hourly by Open-Meteo **before we ever see them**.

| model | native step | leads stored per run | share that is model output |
|---|---:|---:|---:|
| JMA_GSM | 6 h | 168 | **16.7%** |
| OM_ECMWF_AIFS | 6 h | 166 | **16.7%** |
| CMC_GDPS | 3 h | 168 | 33.3% |
| OM_ECMWF_IFS | 3 h | 168 | 33.3% |
| ICON, ARPEGE, UKMO, HRDPS, seamless | 1 h | 165–168 | 100% |

So JMA_GSM appears to supply 168 lead hours a run when about 28 are forecasts
and the rest are interpolation. This compounds the lead-count asymmetry already
recorded in P2-2: GFS supplied 6 real lead hours per run against an apparent
168, and now some of that 168 is not forecast at all.

Two consequences for P2-4 and P2-7:

1. A completeness or win-rate figure computed over stored hourly rows counts
   interpolation as forecast. `model_native_share` exposes the ratio; native and
   interpolated cases should be counted apart.
2. Interpolated values carry less variance than the model's own output, which
   **flatters error metrics** — a 6-hourly model smoothed to hourly will tend to
   score better on MAE at the intervening hours than it deserves. Any claim that
   such a model beats GFS needs to be made on native steps only.

## Still to do in this wave

- Switch `open_meteo_collector.py` to read `last_run_initialisation_time` and
  stop stamping `init_time = now`; collect each new run once.
- Mark existing Open-Meteo rows `init_time_exact = false` (done: the column is
  in place and defaults false, with the 2.9M cycle-derived rows corrected up).
- Re-fetch true runs from the previous-runs API where it can supply them.
- Retire the 6-station seamless path after three days running in parallel.
