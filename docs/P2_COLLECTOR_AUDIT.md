# P2-0: Collector audit and the "before" picture

**As of 2026-12-19.** Counts only, as P2-0 requires: this records what the
collectors do today, before P2-1 and P2-3 change any of it. Nothing here is a
fix. Three defects turned up while counting and each is written down where it
belongs, with the evidence.

Coverage figures in this document are **lead-blind in the denominator**. The
share below is "of the lattice cases that exist, how many does this model
fill", not "of the cases this model should have provided". The second needs the
expected-case set from `sites` x `model_roster` (P2-2), and until P2-4 lands no
figure here should be read as a completeness score. A model can look good by
being present only where it is easy.

---

## 1. Where the observations came from

| source | stations | rows | first | last | rows/day | variables |
|---|---:|---:|---|---|---:|---:|
| NDBC buoys | 11 | 1,838,858 | 2026-03-15 | 2026-12-19 | 6,591 | 11 |
| METAR | 26 | 1,743,914 | 2026-03-14 | 2026-12-19 | 6,228 | 11 |

That is the whole of `observations`: **37 stations, two networks.** How each got
there:

- **METAR (26)** — `metar_collector.py`, polling the NWS/AWC feed hourly. The
  station list is the `metar_stations` entries of `REGIONS` in
  `src/config/regions.py`.
- **NDBC buoys (11)** — `buoy_collector.py`, polling NDBC. `regions.py` lists
  **14** buoys; **42003, 42019 and 45007 have produced no observation at all**,
  so the real figure is 11. The gap has never been reported because nothing
  compares the configured list against the delivered one. P2-1's registry plus
  P2-4's completeness check is what closes this.

The other two populations in the lattice never passed through `observations`:

| lattice source | stations | cases | first | last |
|---|---:|---:|---|---|
| hindcast | 28 | 37,806,304 | 2024-03-31 | 2026-11-30 |
| om_backfill | 26 | 4,205,100 | 2026-03-15 | 2026-12-04 |
| live | 32 | 1,192,097 | 2026-12-06 | 2026-12-19 |

- **hindcast (28)** — ASOS pairs built offline and loaded from parquet on the
  NAS by `ingest_hindcast_pairs.py`. Forecast and observation arrive together
  in the same file, so no row of it is in `observations`.
- **om_backfill (26)** — `backfill_om_history.py`, Open-Meteo's historical API.
- **live (32)** — the only population built from `observations`, via
  `verify_live.py`.

**These three populations share almost no stations.** Checked: 152 shared
station x variable pairs exist, every one of them `live` <-> `om_backfill`; not
one involves hindcast. Any figure that pools them is pooling disjoint
populations, which is the substance of the warning in `SELECTOR_CLAIMS.md`
section 2a.

---

## 2. What each collector actually does

Read from the database over the last 14 days rather than from the constants in
each file, because the constants disagree with delivery and delivery is what
matters. Cycle hours are **UTC** — read in the session's local zone they come
out 8 hours off, which is how yesterday's bug got in.

| model | collector | geography | cycles (UTC) | max lead | vars | sites |
|---|---|---|---|---:|---:|---:|
| GFS | `gfs_collector_v2` | 5 region boxes, strided grid | 0,6,12,18 | **72 h** | **4** | 64 |
| GEFS_MEAN/SPREAD | `gefs_collector` | 5 region boxes | 0,6,12,18 | 240 h | 6 | 64 |
| HRRR | `hrrr_collector` | 5 region boxes | hourly (24) | 18 h | 13 | 26 |
| RAP | `rap_collector` | 5 region boxes | hourly (24) | 21 h | 9 | 64 |
| NBM | `nbm_collector` | 5 region boxes | 21 of 24 | 168 h | 5 | 53 |
| ECMWF_IFS | `ecmwf_collector` | 5 region boxes | 0,12 | 120 h | 7 | 64 |
| ECMWF_AIFS | `ecmwf_collector` | 5 region boxes | 6,12,18 | 120 h | 6 | 64 |
| WW3 | `ww3_collector` | 5 region boxes | 0,6,12,18 | 72 h | 7 | 64 |
| HYCOM | `hycom_collector` | 5 region boxes | 12 | 192 h | 6 | **6** |
| CMC_GDPS | `open_meteo_collector` | per-site API | *see defect 2* | 167 h | 9 | 46 |
| CMC_HRDPS | `open_meteo_collector` | per-site API | *see defect 2* | 165 h | 9 | 20 |
| DWD_ICON_GLOBAL | `open_meteo_collector` | per-site API | *see defect 2* | 167 h | 9 | 46 |
| JMA_GSM | `open_meteo_collector` | per-site API | *see defect 2* | 167 h | 9 | 46 |
| MF_ARPEGE_WORLD | `open_meteo_collector` | per-site API | *see defect 2* | 165 h | 9 | 46 |
| OM_ECMWF_IFS | `open_meteo_collector` | per-site API | *see defect 2* | 167 h | 9 | 46 |
| OM_ECMWF_AIFS | `open_meteo_collector` | per-site API | *see defect 2* | 165 h | 9 | 45 |
| UKMO_GLOBAL | `open_meteo_collector` | per-site API | *see defect 2* | 165 h | 9 | 46 |
| GFS_SEAMLESS | `ai_models_collector` | 6-station path | *see defect 2* | 164 h | 6 | 45 |
| DWD_ICON_SEAMLESS | `ai_models_collector` | 6-station path | *see defect 2* | 164 h | 6 | 45 |
| NAM | `nam_collector` | 5 boxes, stride 4 | — | — | — | **0** |

NAM delivered nothing in the window; P2-3 asks for its upstream retirement to be
recorded in the roster rather than left as a silent gap.

### How `init_time` is set

- **Correct, from the run:** GFS (`get_latest_gfs_cycle()`), NAM
  (`get_latest_nam_cycle()`), GEFS, ECMWF, HRRR, RAP, NBM, WW3, HYCOM — derived
  from the cycle, e.g. `init_time = cycle_date.replace(hour=cycle_hour)` at
  `gfs_collector.py:391`.
- **Wrong, stamped at collection:** `open_meteo_collector.py:245` and
  `ai_models_collector.py:391` both set `'init_time': now`. See defect 2.

### Grid thinning

Only `nam_collector.py:247-248` sets an explicit stride (`lat_step = 4`,
`lon_step = 4`). The others walk the decoded grid with a stride set in code at
the call site. Every GRIB collector inserts **one row per surviving grid cell**,
not per site: `gfs_collector_v2.py:286-299` loops
`for i in range(0, len(lats), lat_step)` and appends a row for each. The comment
above that loop reads `# Sample points`, which means grid subsampling, not
station points — this is the line that makes the collectors look as though they
already extract at sites. They do not.

**Consequence, measured:** `model_forecasts` takes 191,000,000 rows/day
(50.2 GB/day) and `forecast_station_points` keeps 2,150,000 rows/day
(0.65 GB/day). **1.1% of what is written is ever usable.** The rest exists to be
deleted, which is what `prune_model_forecast_partitions.py` now does and what
P2-3 removes the need for.

---

## 3. Defects found while counting

### Defect 1 — the `REGIONS` box in the collectors is not the one in the config

`REGIONS` is defined **eleven** times: once in `src/config/regions.py` and once
in each of ten collectors. The ten collector copies are byte-identical to each
other. The config copy is not, and the difference is not only structural:

| region | field | `src/config/regions.py` | all ten collectors |
|---|---|---:|---:|
| `pacific_nw` | `lon_max` | **-116.0** | **-120.0** |

Every other bound agrees. The collectors therefore never fetch the strip from
-120.0 to -116.0, and **KGEG (Spokane, -117.53) sits inside it.**

Verified at the station: KGEG has 67,426 observations and 438,728 forecast
rows, so it does not look missing — but every one of those forecast rows comes
from an Open-Meteo model, which queries by coordinate and so is unaffected by
the box. **No NOAA grid model reaches Spokane at all:** no GFS, GEFS, HRRR, RAP,
NBM, ECMWF or WW3. A core station has been running on Open-Meteo alone.

The station lists in `regions.py` — 26 METAR and 14 buoys — are read by the
**observation** collectors and by no **forecast** collector.
`metar_collector.py:19` and `buoy_collector.py:17` both import
`get_region_stations`; not one of the twelve forecast collectors does. So the
site list exists, and the half of the system that needs it least is the half
that uses it. This is why the forecast collectors write grids: they have never
had a site list to extract at. P2-1 replacing `REGIONS` with the `sites` table
is the fix, and it is also what makes P2-3 possible.

### Defect 2 — Open-Meteo "cycles" are collection times

Six different models report the identical cycle set `{0, 2, 8, 14, 20}` UTC, and
`DWD_ICON_SEAMLESS`/`GFS_SEAMLESS` report `{3, 15, 20}`. Real cycles differ by
model — CMC_GDPS runs 00/12Z, UKMO and JMA 00/06/12/18Z — so an identical set
across six models cannot be the runs.

They are the cron: `open_meteo_collector` fires `15 */6 * * *` and
`ai_models_collector` at `7,19:30` local, which land on exactly those UTC hours.
The code confirms it: `'init_time': now`.

Consequence: every lead time computed for these models is the age of the
*fetch*, not of the *run*, so any lead-bucketed skill figure for them is
measuring the wrong quantity. P2-3 requires the true run time from Open-Meteo's
run metadata, existing rows marked `init_time_exact = false` and excluded from
lead-bucketed skill, and re-fetching via the previous-runs API where possible.

### Defect 3 — GFS is the thinnest model we have, not the richest

GFS delivers **4 variables to a 72-hour horizon**. GEFS, from the same NOAA
family and the same collector pattern, delivers 6 variables to 240 h; the
Open-Meteo globals deliver 9 to 167 h. GFS 0.25 publishes far more of both.

This is why GFS is present in only **9.68%** of live `temperature_2m` cases at
0-24 h while six Open-Meteo models sit at 60.69% (section 4). **The always-GFS
baseline in `SELECTOR_CLAIMS.md` is therefore computed on a thin and
non-random slice of the cases**, which is the specific unfairness P2 exists to
remove. P2-3's first wave — GFS at every registry site, every cycle, leads
0-120 h hourly then 3-hourly to 240 h, with the full variable list — is the
repair.

---

## 4. The "before" picture

`output/p2/coverage_before.csv` — 327 rows, one per
(source, variable, lead band, model), with the count present, the band total,
the share, and the site counts. Last 14 days.

The worst of it, `live` / `temperature_2m` / 0-24 h, 59,678 cases at 31 sites:

| model | present | share | sites |
|---|---:|---:|---:|
| CMC_GDPS, DWD_ICON_GLOBAL, JMA_GSM, MF_ARPEGE_WORLD, OM_ECMWF_IFS, UKMO_GLOBAL | 36,219 | 60.69% | 31 |
| RAP | 26,537 | 44.47% | 30 |
| CMC_HRDPS | 13,314 | 22.31% | 12 |
| HRRR | 10,237 | 17.15% | 12 |
| DWD_ICON_SEAMLESS, GFS_SEAMLESS | 7,940 | 13.30% | 30 |
| OM_ECMWF_AIFS | 7,765 | 13.01% | 30 |
| GEFS_MEAN | 5,888 | 9.87% | 30 |
| **GFS** | **5,775** | **9.68%** | 30 |
| NBM | 4,818 | 8.07% | 24 |
| ECMWF_AIFS | 3,033 | 5.08% | 30 |
| ECMWF_IFS | 2,890 | 4.84% | 30 |

Read it as a ranking of *collection*, not of *skill*. Nothing in this table says
an Open-Meteo global is a better forecast than GFS; it says we fetch it six
times as often.

### The denominator is about to change

Coverage today is measured against 31-32 sites that happen to appear in the
lattice. Once P2-1 seeds the registry the denominator becomes the registry, of
roughly 70-80 sites, and **every share in this table will drop**. That drop is
the denominator changing, not a regression. This note is the log of it, as
required.
