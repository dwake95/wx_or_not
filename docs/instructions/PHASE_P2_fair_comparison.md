# Phase P2: a fair comparison — one site list, every model, every run, exact times

**For:** the Claude Code session working on the Wx or Not pipeline, `~/projects/weather-model-selector` (GitHub `dwake95/wx_or_not`, branch `feature-store-and-selector`), database `weather_dev`.
**Written:** Dec 16, 2026, after P1.
**Due:** in stages. The first are due **Dec 19**; the last by **Jan 9, 2027** (dates under each task).

## Why

P1 made the measurement honest. Its main finding (`docs/SELECTOR_CLAIMS.md`) is that the data being measured is not a fair test:

- **Each collector decides its own geography, leads and variables.** There are nine separate copies of `REGIONS`, and they don't agree. For example, the Pacific NW box ends at 120°W in `gfs_collector_v2.py` and at 116°W in `src/config/regions.py`, so KGEG falls outside one of them.
- **GFS is collected badly on every axis:**
  - only inside five boxes;
  - only at leads 0, 6, 12, 24, 48 and 72 h;
  - only T2, U10, V10 and PRMSL, possibly on a thinned grid.

  It appears in 2.5% of December wind cases.
- **GFS_SEAMLESS and ICON_SEAMLESS** (among the most accurate models) are collected at 6 hard-coded stations, twice a day, without cloud, RH or gust.
- **ECMWF IFS and AIFS** appear in under 2% of cases.
- **The ten Open-Meteo models are stamped `init_time = now`** (`open_meteo_collector.py`, line 196), so their leads are wrong by up to a cycle or more, and skill is bucketed by lead.
- **Skill exists only where a model has recently been present,** so rare models are unrated and common mediocre ones win by default. In December the selector lost to always-CMC_GDPS by 1.41%.
- **The selector ranks by MAE.** `docs/verification_methodology` (project) says to choose by decision skill at the customer's threshold (POD, FAR, CSI). The decision engine applies thresholds only after the pick.

**The goal:** a forecaster looking at a scorecard sees every model, NBM and our pick, scored on the same cases, by lead (tau), in terms of the customer's threshold, with a record logged in advance.

## Design: three kinds of place

| | What | Forecasts there | Used for |
|---|---|---|---|
| **Verification sites** | Fixed points with observations (METAR, buoys) | Every model, every run, every lead, extracted at the point | The matched-case skill record |
| **Skill domains** | Areas of similar weather, defined by climate, terrain and coast, not download boxes | None of their own | Pooling evidence; borrowed skill for points with no observations |
| **Points of interest** | Anywhere a customer needs a forecast (a wind farm, a sensor or target, a ship track) | Extracted on request, or every run once registered | Serving the impact forecast |

Moving observations (ships, then fleet vehicles) and impact feedback come in **P3**. P2 only makes the schema ready for them (P2-11).

## Ground rules

- **Do not touch `S-2026-12-16`** or anything the eoir-tda N6 session reads. New work writes new tables or new rows. If an existing table's meaning changes, add a column or a version; never reinterpret old rows silently.
- **Keep live pick logging running throughout.** The stage-9 health check must stay green. A cutover that drops logged picks costs evidence that cannot be recovered.
- **Run old and new side by side before switching.** Each new point collector runs alongside the old one for at least 3 days. Compare values at shared points: the P1 two-source check, extended to every model. Only then retire the old path.
- **Write down every scorecard metric, threshold and window** in `docs/PREREG_P2.md` before its first report.
- **Bugs:** a failing test first, then the fix, then a rerun; log the before and after.
- **Check disk headroom** before any backfill, and record it in the log.
- **Git and logging:** conventional commits, a commit per task, push every session, and a log entry per task.

---

## P2-0: Read the facts first (counts only), by Dec 18

1. Count the stations in `observations` by source and network (METAR, buoy, hindcast ASOS, backfill), with first and last observation and rows per day. Say how each one got there.
2. For the last 14 days, build a **coverage matrix**: for each model × variable, the share of (site, valid hour) cases in the lattice where the model is present, split by lead band (0–24, 24–72, 72–120 h). Save `output/p2/coverage_before.csv`. This is the "before" picture.
3. For each collector, record its geography, cycles, lead hours, variables, grid thinning, and how it sets `init_time`. Put this table in `docs/P2_COLLECTOR_AUDIT.md`.

## P2-1: One site registry, by Dec 19

Create a table `sites`:
- `site_id`, `name`, `lat`, `lon`, `elevation_m`;
- `platform` (metar, buoy, asos_hindcast, poi);
- `obs_source`;
- `site_class` (open_ocean, coastal_buoy, coastal_land, inland, mountain);
- `skill_domain` (set in P2-6; nullable until then);
- `groups` (array: core, doe_hindcast, navy, n6, customer);
- `active_from`, `active_to`.

Seed it with:
- **core:** the 26 METAR stations and 14 buoys in `src/config/regions.py`;
- **doe_hindcast:** the 29 ASOS sites (20 line-rating, 9 wind/PV) from the hindcast configuration in `~/projects/wms-hindcast`;
- **navy:** KSAN, 46086 and 46254 (already core), plus any eoir-tda scenario sites;
- **n6:** the stations named in eoir-tda `docs/PREREG_N6.md` (BFI, PQL, SMO and the 8 METAR sites), so N6-like tests can be rerun live;
- **customer:** empty for now, for TotalEnergies sites when Dean provides them.

Coordinates come from NDBC and NWS station metadata, not from averaged observation positions. `src/config/sites.py` reads this table, and **every collector reads its points from it**. The nine `REGIONS` copies are removed from the collectors; the region file keeps only domain definitions (P2-6).

## P2-2: A model roster contract, by Dec 19

Create a table `model_roster`, one row per model:
- source (NOMADS, NODD/AWS, ECMWF open data, Open-Meteo);
- cycles, the lead schedule, and the variables provided;
- its coverage domain (global, or a polygon or bbox for HRRR, HRDPS and ICON-EU);
- native resolution;
- **how to get the exact init time;**
- **whether it can be fetched again from a public archive, and from where.**

From `sites` × `model_roster`, generate the **expected cases**: (site, model, variable, init, lead) wherever the site is inside the model's domain. A model outside its domain is recorded as `out_of_domain`, never as missing.

## P2-3: Point extraction for every model, at every site, every run

Store only the point values: the nearest grid cell of the same surface type for buoys and coastal sites (a land-sea mask check), or bilinear inland. Record the method and the grid-to-site distance per row.

**First, by Dec 23 (the largest gaps):**
- **GFS 0.25°:** every cycle (00, 06, 12, 18). Leads 0–120 h hourly, then 3-hourly to 240 h. Variables: T2, Td2, RH2, U10/V10 (with speed and direction derived), gust, total cloud, surface pressure and PRMSL, and accumulated precipitation. Read from NODD on AWS using the `.idx` byte ranges, so only the needed messages are fetched. NOMADS is the fallback.
- **Open-Meteo models,** all ten plus GFS_SEAMLESS and ICON_SEAMLESS at every registry site, with all variables in `HOURLY_VARIABLES`:
  - **Exact init time:** take it from each model's run metadata (Open-Meteo publishes the latest run time per model) or from its single-run or previous-runs API, and collect each new run once.
  - **Stop stamping `init_time = now`.**
  - **Existing rows:** mark every row with an approximate init time (`init_time_exact = false`) and exclude them from lead-bucketed skill. Where Open-Meteo's previous-runs API can supply the true run, re-fetch it instead.
- **Retire** the 6-station seamless path in `ai_models_collector.py` once the new path has run in parallel for 3 days.

**Then, by Dec 30:** ECMWF IFS and AIFS (open data, every published cycle and lead), GEFS mean, HRRR, RAP, NBM, and WW3 and HYCOM at the buoys. Record NAM's retirement upstream in the roster rather than leaving it as a silent gap.

**After every model is on points and the parallel runs agree:** stop writing whole regional grids to `model_forecasts`. Keep the code, because P3 needs short-lived domain grids for moving observations.

## P2-4: Completeness check, by Dec 23 (and growing with P2-3)

- Health check: for each model, the share of expected cases collected over the last 24 h. **FAIL below 95%** for models on the new path, and **WARN** for models still on the old path.
- `output/p2/coverage_after.csv`, in the same format as `coverage_before.csv`.
- A daily one-line summary per model: expected, collected, out of domain, missing.

## P2-5: Backfill so the matched record has depth, by Dec 30

For the core and doe_hindcast sites, backfill **90 days** of point forecasts from public archives: NODD for GFS, GEFS, HRRR and NBM; Open-Meteo previous runs for its models; ECMWF open data where it is retained. Tag the rows `source = 'archive_backfill'`. Never mix backfilled rows into anything labelled prospective. Check disk headroom first.

## P2-6: Skill domains and borrowed skill, by Jan 6

1. **Define about 8–12 skill domains** from climate, terrain and coast. Examples: Southern California coast, Southern California inland, the Colorado Front Range, Great Lakes shore, Great Lakes inland, Gulf coastal waters, Gulf coast land, the Pacific NW coast, the Pacific NW interior. Store each as a polygon. Assign every site a domain and a `site_class`.
2. **Pooled skill:** for (domain, site_class, model, variable, lead bucket), compute skill from matched cases across the domain's sites.
3. **Borrowed skill for any point:**

   estimate = w · local + (1 − w) · domain/site-class prior, with w = n_local / (n_local + k)

   - k is written down in `PREREG_P2.md`.
   - Local skill comes from nearby sites, weighted by distance (or the site's own record, if it is a verification site).
   - Return the basis with every estimate: local n, the domain, the distance to the nearest verification site, and w.
4. **Points with only borrowed skill get a wider band:** inflate it by a factor fitted the same way as P1-7, on sites held out as if they had no observations. Do not invent the factor.

## P2-7: Rank on matched cases, and stop penalizing absence, by Dec 30

- Rolling skill and the selector's features are computed on **matched cases**: cases where every in-domain candidate is present. A candidate with too few matched cases takes the P2-6 prior instead of being unrated.
- Record per case which candidates were expected, present, missing or out of domain.
- Re-run the P1-5 ladder on matched cases once P2-3's first wave has 14 days of data. Report the same baselines (always-GFS, always the best-covered model) and add **always-NBM** and **bias-corrected NBM**.

## P2-8: Rank by the customer's criterion, by Jan 9

- A criterion is (variable, threshold, direction, criterion class), with the class being one of safety, cost or routine, as in `verification_methodology.md`. Take it from `operational_thresholds`.
- For each criterion, score each model on bias-corrected forecasts: POD, false-alarm ratio, CSI and bias score, by site or domain and lead bucket, on matched cases.
- The selector ranks by the criterion's primary metric: POD (with CSI as a floor) for safety, CSI for cost and routine. MAE ranking stays for requests that carry no criterion.
- The pick log records the criterion with each pick, and logs the threshold outcome when the observation arrives.

## P2-9: Serve any point of interest, by Jan 6

- `/api/v1/select` accepts `lat`/`lon` as well as a site id. It returns:
  - the pick and its value;
  - the band, widened when the skill is borrowed;
  - the Go / Marginal / No-Go call for a criterion if one is given;
  - the **skill basis** (local or borrowed, n, domain, distance).
- A `poi` registry (in `sites`, with platform `poi`) holds points served every cycle, so their picks are logged prospectively like any site. Seed it with the eoir-tda N-12 sites. Add TotalEnergies sites when Dean provides them.

## P2-10: The forecaster scorecard, first report by Jan 9

Weekly, generated by `scripts/report_scorecard.py` into `output/scorecard/YYYY-WW/`, as markdown and CSV:

- **Rows:** domain → site → variable → lead bucket (tau).
- **Columns:** every in-domain model (raw and bias-corrected), NBM, the skill-weighted blend, and **our pick**.
- **Metrics:** MAE and bias. For each registered criterion: POD, false-alarm ratio and CSI. Every metric shows the matched n and a 95% bootstrap interval (resampled by day).
- **Two clearly separate sections:** prospective (logged picks only, since 2026-12-16 18:17:48 UTC) and retrospective (matched archive cases). They are never pooled.
- **Plain-language lines on top,** for example: "At KSAN, 24–48 h, wind > 25 kt: our pick CSI 0.62 [0.51, 0.71] vs NBM 0.55, n = 41."

Write the metrics and windows into `PREREG_P2.md` before the first report.

## P2-11: Make the schema ready for P3 (no collection yet), by Jan 9

- `observations`: add `platform_type` (fixed, ship, vehicle, user_report), `platform_id`, a per-record position (lat and lon on every row, already present for fixed sites), and `qc_flag`.
- A new table `impact_feedback`: pick id or POI, criterion, the reported outcome (event occurred, operation went ahead or stood down), the reporter, and a timestamp. It is scored like an observation against the call.
- A short design note, `docs/P3_MOVING_OBS.md`, covering:
  - ship reports from NDBC as the first moving source;
  - matching after the fact by pulling point values at each observation's position and time from public archives;
  - short-lived domain grids (for example 14 days) only where moving observations are dense.

## Done when

- [ ] Every collector reads `sites`; the `REGIONS` copies are gone from the collectors.
- [ ] GFS, the Open-Meteo models and the seamless blends are at every registry site, every run, every lead, with exact init times. The approximate-init rows are marked and excluded.
- [ ] The completeness check is at least 95% for every model on the new path; `coverage_after.csv` shows the change from `coverage_before.csv`.
- [ ] 90 days of archive backfill exist for the core and doe_hindcast sites.
- [ ] Skill is computed on matched cases, with priors for thin candidates; skill domains and borrowed skill exist, and the basis is returned with every estimate.
- [ ] The selector can rank by a customer criterion.
- [ ] `/api/v1/select` serves any lat/lon with its skill basis.
- [ ] The first weekly scorecard exists, with prospective and retrospective sections apart.
- [ ] The P3 schema and design note are committed.
- [ ] `PIPELINE_STATUS.md` is regenerated, and Dean has a one-message summary.
