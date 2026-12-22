# P2-2: the model roster and the expected-case set

**As of 2026-12-22.** 21 models in `model_roster`: the 19 delivering rows, plus
NAM and GEFS_SPREAD, which are recorded as `never_delivered` rather than left as
silent gaps.

## Why the roster has two halves

Every row carries both:

- **`published_*`** — what the provider says the model provides. This is the
  expected-case denominator.
- **`collected_*`** — what this system actually fetched over the last 14 days,
  read from delivery rather than from the collector constants, because the two
  disagree.

Scoring a model against its own delivery returns 100% by construction. That is
the trap P2-4 has to avoid, so the denominator is the published schedule and the
gap between the halves is visible as under-collection.

`spec_source` records where the published half came from, and
`model_denominator_trust` exposes `denominator_trusted = (spec_source =
'vendor_doc')`. **P2-4 must not publish a completeness score for an untrusted
row.** Eleven of the 21 rows are untrusted today: the ten Open-Meteo-sourced
models (their per-model run times are published only on a page that needs a
browser to render, and are due in P2-3) and WW3, whose lead schedule is assumed
from the GFS wave cycle.

## Under-collection, measured

Published lead hours against lead hours actually fetched:

| model | published leads | collected | share |
|---|---:|---:|---:|
| GFS | 209 | 6 | 2.9% |
| GEFS_MEAN | 105 | 15 | 14.3% |
| NBM | 100 | 27 | 27.0% |
| ECMWF_IFS | 85 | 8 | 9.4% |
| ECMWF_AIFS | 61 | 8 | 13.1% |
| HRRR | 19 | 10 | 52.6% |
| RAP | 22 | 14 | 63.6% |
| HYCOM | 61 | 28 | 45.9% |

These are hand-picked constants, not failures: `FORECAST_HOURS = [0, 6, 12, 24,
48, 72]` at `gfs_collector.py:113`, and `DEFAULT_FORECAST_HOURS` in each of the
HRRR, RAP, NBM and WW3 collectors. The Open-Meteo models ask the API for every
hour and get 165–168 leads per run.

**This is the fair-comparison problem, quantified.** Per run an Open-Meteo global
supplies 168 lead hours and GFS supplies 6. Any win-count pooled over leads is
weighted roughly 28:1 toward Open-Meteo before skill is considered at all.

## Lead-aware coverage, first measurement

`temperature_2m`, inits in the 24 h to 2026-12-22 00Z, delivered against expected:

| model | expected | delivered | % |
|---|---:|---:|---:|
| OM_ECMWF_AIFS | 43,824 | 26,376 | 60.2 |
| UKMO_GLOBAL | 54,780 | 26,376 | 48.2 |
| MF_ARPEGE_WORLD | 54,780 | 26,376 | 48.2 |
| CMC_GDPS / DWD_ICON_GLOBAL / JMA_GSM / OM_ECMWF_IFS | 55,440 | 26,376 | 47.6 |
| GFS_SEAMLESS / DWD_ICON_SEAMLESS | 32,670 | 13,356 | 40.9 |
| RAP | 34,848 | 10,239 | 29.4 |
| CMC_HRDPS | 41,168 | 11,932 | 29.0 |
| ECMWF_IFS | 11,220 | 976 | 8.7 |
| GEFS_MEAN | 27,720 | 2,196 | 7.9 |
| ECMWF_AIFS | 16,104 | 976 | 6.1 |
| HRRR | 30,096 | 1,656 | 5.5 |
| GFS | 55,176 | 1,464 | **2.7** |
| NBM | 158,400 | 1,336 | **0.8** |
| NAM | 13,992 | 0 | 0.0 |

Against the lead-blind denominator these models scored up to 97%. Two readings
of the same data differ by a factor of thirty, which is the whole argument for
P2-4.

**The Open-Meteo rows in this table are not completeness figures.** Their
denominator was built from observed init hours — five distinct hours across 14
days — while only about four runs fire on any given day. The ~48% is that drift
artifact (P2-0 defect 2), not missing data. This is exactly why
`denominator_trusted` gates publication.

Two joins to get right when P2-4 industrialises this:

- Deduplicate the delivered side. `site_ids` maps both `KSAN` and `SAN` to site
  `KSAN`, so a plain join counts an aliased site twice and can report over 100%.
- A correlated `EXISTS` over the ~9.8 M expected rows a day does not finish;
  a `DISTINCT` delivered CTE and a left join does, in seconds.

## Expected cases

`expected_cases(from, to)` returns `(site, model, variable, init, lead,
valid_time, case_status)`. For a single day: **9,806,664 expected** and
**357,864 `out_of_domain`**. A model outside its domain is never missing.

Domains are a bounding box plus an optional polygon, since this database has no
PostGIS — `point_in_ring()` is there for when the HRRR boundary needs to be
exact. Ocean models carry `applies_to_platforms = {buoy}`: WW3 and HYCOM are
expected at the registry's 14 buoys and `out_of_domain` at the other 52 sites.
The HRRR and NBM CONUS boxes currently exclude nothing in this registry.

## Facts worth keeping

- **ECMWF forecasts cannot be re-fetched.** ECMWF open data retains only the
  most recent 12 runs, about 2–3 days. `archive_available = false` for both
  ECMWF_IFS and ECMWF_AIFS, and a test pins it. Any rerun needing IFS must use
  rows already stored here; once pruned the forecast is gone for good. This is
  the strongest argument for keeping `forecast_station_points` indefinitely.
- Everything on NODD (GFS, GEFS, HRRR, RAP, NAM, NBM, WW3) is re-fetchable from
  its public bucket, so grid history there is reconstructible.
- ECMWF has published 0.1° output since October 2026; the collector still uses
  0.25°.
- RAP and HRRR both publish extended runs — RAP to 51 h at 03/09/15/21 UTC,
  HRRR to 48 h at 00/06/12/18 — and neither is fetched.
- NBM is a blend that already consumes GFS, HRRR and NAM. Treating it as a peer
  double-counts them, and a selector that picks NBM is partly picking its own
  inputs. P2-4 should hold it out as a benchmark, not a candidate.
- GEFS_MEAN is an ensemble mean; comparing it against deterministic members is
  not like for like.

## Defect 4 — accumulated precipitation is stamped an hour early

`total_precipitation` is timestamped at the **start** of its accumulation
window rather than the end, so it sits in a different lead bin from every other
variable of the same run. The init times are correct; the valid times are not.

| model | `temperature_2m` leads | `total_precipitation` leads |
|---|---|---|
| HRRR | 0, 1, 3, 6, 12, 18 | 0, 2, 5, 11, 17 |
| RAP | 0, 1, 3, 6, 12, 18, 21 | 0, 2, 3, 5, 9, 11, 15, 17, 18, 20 |
| NBM | 1, 3, 6, 12, 24, 48, 72, 120, 168 | 0, 2, 5, 6, 11, 12, 18, 23, 36, 42, 47, … |

Within one HRRR run at lead 3, all thirteen variables return 582 rows across the
same 26 sites; twelve of them are filed at lead 3 and `total_precipitation`
alone at lead 2. One variable in thirteen is 7.7% of rows, which is where the
"about 8%" in the first draft of this document came from — that draft attributed
it to a one-hour `init_time` shift, which is wrong. The init time is sound.

The offset tracks the accumulation interval, so it is one hour for HRRR and RAP
and varies for NBM as its interval widens from 1 h to 3 h to 6 h.

**Consequence:** any precipitation skill figure is being scored against the
wrong valid hour, and precipitation cannot be compared across models whose
accumulation intervals differ. Precipitation should be held out of published
skill until the valid time is fixed to the end of the accumulation window.

Separately, **GFS delivers no `total_precipitation` at all**, though P2-3
requires accumulated precipitation among its variables.

Not fixed here.

---

## Addendum, 2026-12-22: the denominator moved, and why that is not a regression

P2-3 resolved the Open-Meteo run metadata, and two roster figures changed as a
direct result. Both are recorded here so a later reader does not read the drop
as data loss.

### `published_cycles` now comes from the vendor's cadence

It previously came from our own delivery, because `om()` had no vendor source
for it. What delivery actually showed, for **every** Open-Meteo model, was:

```
[0, 2, 8, 14, 20]
```

Those are not any vendor's cycle hours. They are **our cron in UTC** — the
collector runs at 00:15, 06:15, 12:15 and 18:15 local (UTC−8), which is 08, 14,
20 and 02 UTC. The roster was scoring these models against our own schedule
while calling it their publication schedule.

They now read the published cadence, taken from `update_interval_seconds` and
the run phase in each model's `meta.json`:

| model | was (our cron) | now (vendor) |
|---|---|---|
| CMC_GDPS | `[0, 2, 8, 14, 20]` | `[0, 12]` |
| DWD_ICON_GLOBAL, JMA_GSM, MF_ARPEGE_WORLD, OM_ECMWF_IFS, UKMO_GLOBAL | `[0, 2, 8, 14, 20]` | `[0, 6, 12, 18]` |
| CMC_HRDPS, OM_ECMWF_AIFS | `[2, 8, 14, 20]` | `[0, 6, 12, 18]` |

So most Open-Meteo denominators fall from 5 cycles to 4, and CMC_GDPS from 5 to
2. **Expect the per-model case counts to drop accordingly.**

`spec_source` deliberately stays `observed`. The cycles are now a vendor
statement, but the **leads** still come from our delivery, and `spec_source`
gates `model_denominator_trust` for the whole `published_*` set. Promoting the
row to `vendor_doc` on the strength of the cycle list alone would switch on
completeness scoring against a lead schedule we inferred from ourselves — the
circularity this roster exists to prevent. P2-4 therefore reports every
Open-Meteo model as `UNSCORED` rather than giving it a figure.

### `native_step_hours` corrected for CMC_GDPS

Recorded as 3 h, from `cmc_gem_gdps` — a directory Open-Meteo stopped updating
on 2026-05-26. The live `cmc_gem_gdps_15km` stores hourly, so it is 1 h.

Note what `temporal_resolution_seconds` does and does not establish. A value
above one hour proves the hourly series we receive is mostly interpolation, and
bounds how much of it is model output (JMA_GSM and OM_ECMWF_AIFS: at most
16.7%). A value **of** one hour proves nothing either way — it says the dataset
is stored hourly, and most of these models switch to a coarser step at long
leads (ICON global is hourly to 78 h, 3-hourly after), which this field does not
show.

### Models that were never in this roster, and should not be

`DWD_ICON_EU`, `MF_ARPEGE_EU` and `BOM_ACCESS_G` are configured in the collector
but absent here, because the roster was seeded from observed delivery and they
have never delivered. That absence turned out to be the right record for a
reason beyond coverage: every row stored under those three names was another
model's forecast, written there by the cross-key defect in
`docs/P2_3_POINT_EXTRACTION.md`. Had they been seeded from the collector's
configuration instead, the roster would have given three fabricated series a
place in the comparison.
