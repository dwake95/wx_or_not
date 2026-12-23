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

## Open-Meteo run times — resolved and in use

The old comment at `open_meteo_collector.py` read "Open-Meteo doesn't expose
exact init_time", and the collector stamped `init_time = now()`. **The comment
was wrong.** Per-model run metadata is published in Open-Meteo's public bucket:

```
https://openmeteo.s3.amazonaws.com/data/<slug>/static/meta.json
```

- `last_run_initialisation_time` — the run itself
- `last_run_availability_time` — when it became fetchable
- `update_interval_seconds` — the cycle cadence
- `temporal_resolution_seconds` — the dataset's stored step

`src/collectors/om_run_meta.py` resolves it; both Open-Meteo collectors now use
it, and `om_run_state` records per run what was resolved and how.

### The slug is not the `models=` parameter, and some slugs are abandoned

Resolved against the bucket's own listing
(`?list-type=2&delimiter=/&prefix=data/`) rather than guessed, 2026-12-22:

| model | `models=` id | bucket slug | stored step | run → available | runs |
|---|---|---|---:|---:|---:|
| OM_ECMWF_IFS | `ecmwf_ifs` | `ecmwf_ifs025` | 3 h | +8.1 h | 6 h |
| OM_ECMWF_AIFS | `ecmwf_aifs025_single` | `ecmwf_aifs025_single` | 6 h | +6.1 h | 6 h |
| DWD_ICON_GLOBAL | `icon_global` | `dwd_icon_global_native` | 1 h | +5.2 h | 6 h |
| DWD_ICON_EU | `icon_eu` | `dwd_icon_eu_native` | 1 h | +3.5 h | 3 h |
| CMC_GDPS | `gem_global` | `cmc_gem_gdps_15km` | 1 h | +5.9 h | 12 h |
| CMC_HRDPS | `gem_hrdps_continental` | `cmc_gem_hrdps` | 1 h | +4.5 h | 6 h |
| MF_ARPEGE_WORLD | `arpege_world` | `meteofrance_arpege_world025` | 1 h | +4.8 h | 6 h |
| MF_ARPEGE_EU | `meteofrance_arpege_europe` | `meteofrance_arpege_europe` | 1 h | +4.5 h | 6 h |
| JMA_GSM | `jma_gsm` | `jma_gsm` | 6 h | +9.6 h | 6 h |
| UKMO_GLOBAL | `ukmo_global_deterministic_10km` | *same* | 1 h | +7.2 h | 6 h |
| BOM_ACCESS_G | `bom_access_global` | `bom_access_global` | — | *stale* | — |

**Four directories answer 200 OK and are no longer updated.** This is the trap
worth recording, because a stale file is worse than a missing one — it answers
confidently:

| slug | last run it reports | reality |
|---|---|---|
| `dwd_icon` | 2026-11-30 12Z | migrated to `dwd_icon_global_native` |
| `cmc_gem_gdps` | 2026-05-26 00Z | migrated to `cmc_gem_gdps_15km` |
| `bom_access_global` | 2025-06-26 18Z | model appears abandoned upstream |
| `ncep_nam_conus` | 2026-11-03 06Z | consistent with NAM never delivering |

An earlier pass of this work recorded `dwd_icon` and `cmc_gem_gdps` as the
sources for DWD_ICON_GLOBAL and CMC_GDPS. Both were wrong, and neither error
was visible in the fetched value. Two corrections follow from finding the live
slugs:

- **CMC_GDPS is resolved**, not unresolved as previously reported. The 15 km
  GDPS runs 00Z/12Z with a 5.9 h lag.
- **CMC_GDPS is stored hourly, not 3-hourly.** The 3-hourly figure came from the
  abandoned 25 km directory.

So every resolution is freshness-gated: a run is called *exact* only if the
file's own last run is within `interval + lag + 6 h`. Past that, the cadence is
still used — a directory can stop updating while the model keeps running on the
same clock — but the result is marked inexact. ACCESS-G is the only model now
resolving that way.

### What the fix changed

The old code's `init_time` was the collection hour, which cost three things:

1. **Leads were understated by each model's availability lag**, and by a
   different amount per model (4.5 h for HRDPS, 9.6 h for JMA GSM). A
   skill-vs-lead curve built on those rows was sheared by our cron, differently
   for every model.
2. **One real run was stored as up to four runs.** Collecting four times a day
   from a model that publishes twice a day minted four init_times, so
   `COUNT(DISTINCT init_time)` measured our schedule, not the vendor's. The
   roster's "collected cycles" for every Open-Meteo model read
   `[0, 2, 8, 14, 20]` — which is exactly our cron in UTC, not any vendor's
   cycle list. They now read the vendor's `[0, 6, 12, 18]` (or `[0, 12]` for
   GDPS).
3. **Repeat collection was invisible.** `om_run_state` now records each
   (model, run) with its exactness, resolution method, stored step, station
   count and row count; a run already taken at every station is skipped. On the
   first re-run this skipped 7 of 8 models.

`published_cycles` for these models now comes from the vendor's cadence rather
than from our delivery. **Expect the Open-Meteo denominators to move**, and note
the direction: for most models it fell from 5 observed cycles to 4 published
ones, and for CMC_GDPS from 5 to 2. `spec_source` deliberately stays `observed`
— the cycles are now a vendor statement but the *leads* still come from our own
delivery, and `spec_source` gates `model_denominator_trust` for the whole
`published_*` set.

### The forecast window had to grow with the fix

Open-Meteo's window is anchored to 00Z of the current day, not to the run. At
`forecast_days=7` a 12Z run yields leads 0–155 after the 12 pre-run hours are
dropped, where the old code *appeared* to deliver 0–168 by measuring from the
wrong origin. `FORECAST_DAYS` is now 8, giving leads 0–179 from a 12Z run, so
correcting the origin does not read as a loss of lead coverage. Same request
count; models whose range stops short return nulls, which are skipped.

## A cross-writing defect found while testing this

`parse_open_meteo_response` resolved each variable with
`hourly.get(f"{var}_{model}", hourly.get(var))`. Open-Meteo suffixes keys with
the model id **except** when exactly one model is requested, where it returns
the bare `temperature_2m`. The parser iterates its whole eleven-model map
regardless of what was requested, so on a single-model response **every** model
matched the bare key, and that one model's numbers were written eleven times
over, once under each model name.

Reproduced against the live API: a `--models jma_gsm` run wrote 4,080 rows
apiece under ten models that had not been requested, every value identical to
JMA's. Those 40,800 rows were deleted after confirming the identity.

This was not a hypothetical path. `collect_open_meteo`'s recovery from an HTTP
400 — one unsupported model id fails the whole batch — **retries the batch one
model at a time**, so every 400 in production took this route. Fixed in
`model_values()`, which accepts the bare key only for the one model actually
requested, with five regression tests. The same unguarded fallback existed in
`ai_models_collector.py` and is fixed there too.

## Three models were being requested that deliver nothing

Probed at (45.62, −122.65):

| `models=` id | result |
|---|---|
| `icon_eu` | key absent from the response entirely |
| `meteofrance_arpege_europe` | key absent from the response entirely |
| `bom_access_global` | key present, 48 of 48 hours null |

The first two are Europe-domain models, so no registry site of ours is inside
them. ACCESS-G is different: its metadata directory last recorded a run in June
2025, so it appears abandoned upstream. None has ever written a row — all three
are absent from the P2-2 roster, which was seeded from observed delivery.

They are excluded from the default request (`DEFAULT_MODELS`, 8 of 11) and kept
in `OPEN_METEO_MODELS` so historical rows still resolve by name. That is 27% of
request volume recovered. `--all-models` restores them for re-checking.

## Interpolated leads: what the metadata does and does not establish

`temporal_resolution_seconds` is the **dataset's stored step**. Where it exceeds
one hour, the hourly series we receive must be mostly interpolation, and that is
a firm upper bound on how much of it is model output:

| model | stored step | leads per run | at most this much is model output |
|---|---:|---:|---:|
| JMA_GSM | 6 h | ~168 | **16.7%** |
| OM_ECMWF_AIFS | 6 h | ~166 | **16.7%** |
| OM_ECMWF_IFS | 3 h | ~168 | 33.3% |

**Correction to the earlier version of this table.** It listed CMC_GDPS at 3 h
(from the abandoned directory; the live one is hourly) and claimed the 1-hourly
models are "100% model output". The second claim is not established by this
field: a 1 h stored step only means the *dataset* is hourly. Most of these
models switch to a coarser step at longer leads — ICON global is hourly to 78 h
and 3-hourly after — and that switch is invisible here. So the honest statement
is: a step above 1 h proves interpolation; a step of 1 h proves nothing either
way, and the long-lead share still needs checking per model.

Two consequences stand for P2-4 and P2-7:

1. A completeness or win-rate figure over stored hourly rows counts
   interpolation as forecast. `model_native_share` exposes the ratio; native and
   interpolated cases must be counted apart.
2. Interpolated values carry less variance than the model's own output, which
   **flatters error metrics** — a 6-hourly model smoothed to hourly tends to
   score better on MAE at the intervening hours than it deserves. Any claim that
   such a model beats GFS has to rest on native steps only.

## Where exactness is recorded, and why not on the row

`om_run_state` (one row per model per run), not a column on `model_forecasts`.

Exactness is a property of a **run**: every row sharing a
(model_name, init_time) was written under one resolution, so a per-row boolean
would store one fact several million times. It would also have needed
`ALTER TABLE` on a 17-partition parent — ACCESS EXCLUSIVE on every partition of
a 2-billion-row table. That was attempted first and **found no window in 25
minutes** of retrying at a 5 s `lock_timeout`, because the HRRR and NBM
collectors each hold an open transaction on `model_forecasts` for their whole
run (HRRR sleeps 60 s between regions inside it; NBM runs for hours).

> That open-transaction pattern is a separate defect and a real one: it also
> pins the xmin horizon, holding off vacuum on the largest table in the
> database. **Not fixed here.**

`init_time_trusted(model_name, init_time)` is the accessor. It reads the ledger
first and falls back to `model_roster.init_time_exact` for rows written before
the ledger existed. The fallback can under-claim — every historical Open-Meteo
row reads inexact, which is correct — but it cannot over-claim.

## Still to do in this wave

- Re-fetch true runs from the Previous Runs API where it can supply them, so the
  rows already stored under a collection-hour `init_time` can be re-filed.
- Retire the 6-station seamless path after three days running in parallel.
- Find whether the 1-hourly datasets switch to a coarser step at long leads, per
  model, so `model_native_share` is right at every lead and not just at the
  models whose stored step already exceeds an hour.

## Carried into P2-4

- The two seamless blends (`GFS_SEAMLESS`, `DWD_ICON_SEAMLESS`) can never
  resolve exactly: each splices several models by lead and the members have
  different run times. They keep `exact = false` by design. P2-7 must score them
  per lead segment or leave them out — not treat them as one run.

---

## Addendum, 2026-12-23: what the API actually serves at long lead

The last open correctness item in P2-3's first wave was whether the 1-hourly
Open-Meteo datasets switch to a coarser step at long leads, because
`model_native_share` is wrong past such a break and
`temporal_resolution_seconds` cannot express one — it is a single number for a
whole dataset, so ICON global (hourly, then 3-hourly in the vendor's own
output) looks identical to a model that never coarsens.

`scripts/probe_native_step.py` answers it from the data. If an hourly value was
filled in between two anchors of a coarser field, it *is* the linear
interpolation of those anchors, so for each candidate step the probe brackets
every non-anchor hour and asks whether the served value is what the fill would
round to. Interpolated data matches essentially always; native hourly data
matches only where the weather happens to be linear, which over a day is rare.

**Result: no model is served at a coarser step at any lead.** All eight serve
hourly to the end of their own range, then null. Measured at the 2026-12-22
12Z/18Z runs:

| model | run | window hours served | max lead (lower bound) | step |
|---|---|---:|---:|---|
| CMC_GDPS | 12Z | 0–228 | ≥ 240 h | hourly throughout |
| CMC_HRDPS | 18Z | 0–42 | ≥ 48 h | hourly throughout |
| DWD_ICON_GLOBAL | 18Z | 0–168 | ≥ 174 h | hourly throughout |
| JMA_GSM | 12Z | 0–252 | ≥ 264 h | hourly throughout |
| MF_ARPEGE_WORLD | 18Z | 0–96 | ≥ 102 h | hourly throughout |
| OM_ECMWF_AIFS | 18Z | 0–354 | ≥ 360 h | hourly throughout |
| OM_ECMWF_IFS | 18Z | 0–348 | ≥ 354 h | hourly throughout |
| UKMO_GLOBAL | 18Z | 0–156 | ≥ 162 h | hourly throughout |

Two of these are independent confirmation of thresholds already in use:
**HRDPS at 48 h and ARPEGE world at 102 h are exactly the limits**
`quarantine_cross_written_rows.py` applied, derived earlier from a different
source. They agree.

### Three things this does not establish

**A non-linear fill would not be detected.** The test is for linear
interpolation. A spline or cubic fill would pass as native, so the right
reading is "no linear fill at any lead", not "model output at every lead".

**The max lead is a lower bound, not the model's range.** The API's window
starts at 00Z of the current day, not at the run, so a window index is not a
lead; the offset is the gap from the run's init to that 00Z. And the API never
says which run a given hour came from. Whichever run it was, it was initialised
no later than the latest run, so the lead at that hour is *at least* the figure
above.

**`icon_global` is spliced and should not be cited as ICON global.** Its series
is identical to `icon_seamless` across the entire overlap (72 of 72 hours at
leads 0–71, 49 of 49 at 120–179), and it serves past where an 18Z ICON global
run can reach — DWD runs 120 h at 06/18Z against 180 h at 00/12Z, yet the 18Z
run served out to a lead of 174 h. At least the tail comes from somewhere else.
This is the same *class* of defect as the one P2-3 fixed in our own parser —
a gap filled from another model — except it happens upstream, where we cannot
fix it, only label it.

### Why this was worth the effort rather than reading a vendor page

The earlier claim in this document that the 1-hourly models are "100% model
output" rested on `temporal_resolution_seconds` alone, and that field cannot
support it. The measurement replaces an inference with an observation for the
one axis it can settle, and names precisely what is still unsettled. Both parts
matter: a weaker claim that is true is worth more here than a strong one that a
reviewer can dismantle with one request to the API.

### Addendum: `init_time_trusted` was answering the wrong question

The function added with the run ledger fell back to
`model_roster.init_time_exact` whenever the ledger held no row for a run. That
column is a claim about a *collector's capability* — "this model's run time can
be resolved exactly" — and using it as the answer for a specific run makes every
historical row inherit a property the row does not have.

Measured before the fix: **2,854,872 of 3,063,996** Open-Meteo rows in the
preceding 48 hours reported as trusted, including every row written before the
exact-run-time path existed. After the fix: **413,670**, which is exactly the
12Z and 18Z runs collected since.

The distinction that actually holds is not per model but per *source*:

* An **Open-Meteo** model's run time comes from the vendor's metadata and is
  recorded per run in `om_run_state`. No ledger row means no evidence, and no
  evidence means not trusted. After the cutover a missing ledger row is itself
  a finding — some path wrote the row without recording the run.
* A **grid** model's run time is in the file's own name (`gfs.t12z…`). There is
  nothing per-run to record and the ledger will never have a row, so the
  roster's claim is the right answer there.

`om_slug` is the discriminator: a model fetched from Open-Meteo has one.

#### What is and is not affected

`valid_time` was always read from the API response, so it was never wrong, and
verification pairs forecast to observation on `valid_time`. **Pairing is
therefore unaffected.** What is wrong for these rows is `lead_time_hours`
(= `valid_time − init_time`), and so is every number reported *by lead* — skill
curves, the lead feature the selector consumes, and the matched-case ranking.
The error is bounded by the gap between the cron hours (0, 2, 8, 14, 20) and
the real run hours (0, 6, 12, 18), so up to about six hours of lead.

#### Why live serving is not filtered on it

Filtering the candidate query on `init_time_trusted` would, today, exclude most
rows and stop picks — and keeping picks flowing is a standing constraint. The
window self-heals instead: the last pre-fix run was 2026-12-22 20Z, so a
24-hour window is clean by 2026-12-23 20Z.

What does not self-heal is history, which is what P2-5's backfill and P2-7's
matched-case ranking read. **Both must filter on `init_time_trusted`**, and that
is recorded here rather than left to be remembered. In the meantime
`check_init_time_trust` in stage 9 reports the trusted share each run, as a WARN
rather than a FAIL, so a collector going back to stamping the collection hour
shows up on the first run instead of after weeks — which is how this was missed
the first time.

### Addendum: the quarantine cleaned one table; the fabrication reached two

Reported complete and was not. `quarantine_cross_written_rows.py` operated on
`model_forecasts`, but `retain_station_forecasts.py` lifts rows into
`forecast_station_points` — the table P2-3 and P2-4 actually read. Deleting the
sources left **931,742 orphaned copies** of the same fabricated values:

| model | rows | runs | span |
|---|---:|---:|---|
| CMC_HRDPS past 48 h | 425,470 | 36 | 2026-12-09 20Z – 2026-12-22 20Z |
| MF_ARPEGE_WORLD past 102 h | 506,272 | 41 | 2026-12-08 14Z – 2026-12-22 20Z |

All `extraction_method = 'grid_lift'`, so all copies rather than fresh
collection. The three never-delivering models have none here, because nothing
of theirs ever reached a lift.

Removed under the same rule, quarantined to `point_cross_written_quarantine`
first; both models now read zero past their range. `check_point_store_lead_range`
watches this table from now on, which is the actual lesson: the original check
was written against the table the defect was *found* in rather than every table
the defect could reach.

The two limits are now confirmed twice over — from the roster, and
independently from `probe_native_step.py`, which measured CMC_HRDPS at ≥ 48 h
and MF_ARPEGE_WORLD at ≥ 102 h from the API itself.
