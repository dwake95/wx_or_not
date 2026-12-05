# Phase SBIR: dual-track instructions (DOE pitch + Navy EO/IR TDA)

**For:** Claude Code on the Ubuntu ThinkStation.
**Written:** Dec 4, 2026.

**Two deadlines drive this file:**

| Track | Deliverable | Due | Repo |
|---|---|---|---|
| **D: DOE SBIR/STTR pitch** (Topic 14 grid line ratings, Topic 5 wind/PV) | A hindcast scorecard with real numbers for pitch question Q3 | **Dec 16, 2026, 2:00 PM ET** (aim for results by **Dec 13**) | `~/projects/weather-model-selector` (GitHub `wx_or_not`) |
| **N: Navy SBIR DON27BZ02-NV013** (EO/IR Tactical Decision Aid) | Prototype upgrades that back the technical volume | **Jan 6, 2027, 12:00 PM ET** (aim for results by **Dec 31**) | `~/projects/eoir-tda` (separate, private) |

**Order of work:** finish Task 0. Then Track D (D-1 to D-5) before anything in Track N. After Dec 13, switch to Track N. If Track D finishes early, start Track N.

---

## Ground rules (both tracks)

- **Git:** follow `.claude/instructions.md`. Use GitHub Flow and conventional commits (`feat(hindcast): ...`, `feat(eotda): ...`). Commit after each task, open a PR, and never commit to `main`/`master`. Push at the end of every session.
- **Honesty:**
  - Split train and test by time.
  - Pre-register thresholds and hypotheses before looking at test results.
  - Report every result, including failures.
  - Never weaken a threshold, tolerance or test to make something pass.
  - Never fabricate data. If a data source can't be reached, stop that task and report it.
- **Reproducibility:** every number in a report comes from one script that can be rerun.
- **Storage:** large files go on the NAS (`/mnt/nas/weather-data/...`), never the local disk. If the NAS isn't mounted, log a warning and skip. Do not repeat the 108 GB dump incident.
- **Track N repo isolation:** the Navy topic is export-controlled.
  - Use public data and public physics only.
  - Never copy code between the two repos.
  - `eoir-tda` may only *read* files that `weather-model-selector` exports (Task D-6).

---

## Task 0: Confirm the platform is healthy (blocking)

The Dec 3 commit (`3026500`) restored collection, verification and retention after an outage from about Oct 1 to Dec 3.

1. Finish the cleanup in progress. Then run `scripts/db_health_check.py` and save the output to `docs/status/health_2026-12.md`.
2. Report:
   - which collectors are writing data, and the first and last timestamps for each model
   - the count of verification rows after de-duplication
   - the size of the TimescaleDB forecast archive
   - whether NAS backups and retention now run
3. Confirm that the verification service has run hourly without errors for at least 48 hours.

**Done when:** the health report is committed and every model in the retention policy is either collecting or marked "disabled, with reason".

---

# Track D: DOE hindcast (due Dec 13)

**Goal:** show, with past data, that choosing among models by **decision skill at thresholds** beats the best single model. One shared engine, two threshold sets: transmission line ratings (Topic 14) and wind/PV operations (Topic 5).

**Code layout:**
- code: `src/hindcast/`
- scripts: `scripts/hindcast/`
- reports: `docs/hindcast/`
- database: schema `hindcast` in `weather_dev`
- branch: `feature/hindcast-sbir`

## D-1: Inventory the archived-forecast sources

Dean has found warehoused historical forecasts at a few sites. Ask him which ones if they aren't recorded in `docs/hindcast/SOURCES.md`.

1. For each source, record in `docs/hindcast/SOURCES.md`:
   - URL
   - models and variables available
   - period covered
   - forecast-run times and lead times
   - spatial resolution
   - access method
   - license or terms, especially commercial use
2. Candidates to check if they aren't on Dean's list:
   - NOAA GFS/HRRR archives on AWS Open Data
   - NCEI model archives
   - the Open-Meteo historical-forecast API
   - dynamical.org Zarr archives (already used in Phase ER)
3. **Record model upgrades.** Note any major version change during the period (for example, GFS and HRRR upgrades). Every forecast row must carry its model version.

**Done when:** `SOURCES.md` lists every source, and at least three models have a period of **two or more years** that overlap.

## D-2: Sites and observations

1. **Topic 14 sites:** about 20 ASOS stations near high-voltage transmission corridors in the regions already collected. Choose them by proximity to transmission lines, using a public transmission-line layer such as HIFLD if it is available. Record the station list and selection rule in `docs/hindcast/SITES.md` before scoring anything.
2. **Topic 5 sites:** about 10 ASOS stations nearest to large operating wind farms and utility PV plants. Use plant locations from EIA-860.
3. **Observations:** hourly temperature, dew point, wind speed and direction, gusts, sky cover and precipitation type from METAR or ISD archives for the full hindcast period.
4. Apply QC to observations: range checks and flatline detection. Log what is removed.

## D-3: Forecasts matched to observations, decision-time only

1. Pull the archived forecasts for every site, model, run and lead time from 1 to 72 hours. Also pull days 4–15 where available.
2. **Use only the run you would have had at the time.** For each decision time and lead time, use the latest run whose data would have been available. Use realistic latency, for example GFS about 4 hours after run time and HRRR about 1 hour. A later run must never leak in.
3. Store the result in `hindcast.pairs(site, valid_time, model, model_version, run_time, lead_h, variable, fcst, obs)`.

## D-4: Thresholds and decision scoring

### Topic 14: line ratings

1. Compute a steady-state conductor rating from the forecast weather and from the observed weather at each site and hour.
   - Use a reference conductor: ACSR "Drake" 795 kcmil, maximum operating temperature 75 °C.
   - Use the open-source `linerate` package (IEEE 738 / CIGRE 601) if it installs cleanly. Otherwise implement the IEEE 738 steady-state heat balance yourself and test it against the standard's published worked example.
   - Assume wind perpendicular to the line for the **dynamic** rating. Compute the **ambient-adjusted** rating from temperature only, with fixed assumed wind and sun.
2. Score each hour against the rating from observed weather:
   - **Unsafe overrating (miss):** forecast rating exceeds the observed rating by more than 5%.
   - **Lost capacity (false alarm):** forecast rating is below the observed rating by more than 5%.
   - Also report results at 2% and 10% bands.

### Topic 5: wind and PV operations (pre-registered)

| Decision | Event definition from observations |
|---|---|
| Crane-lift / climb window | 10 m sustained wind < 10 m/s **and** gust < 15 m/s for 6 or more consecutive daylight hours |
| High-wind cut-out risk | gust ≥ 25 m/s |
| Blade icing risk | temperature between −5 °C and +1 °C, with relative humidity ≥ 90% or freezing precipitation reported |
| PV snow / ice event | snow or freezing precipitation reported at a PV site |

1. Score POD, FAR (false alarm ratio), CSI and frequency bias for each decision, model and lead-time bin (1–24, 25–48, 49–72 hours, days 4–7 and days 8–15).
2. Use 7-day-block bootstrap confidence intervals with 1,000 resamples.

## D-5: Selection vs. best single model (core result)

1. **Time split:** train on the first two-thirds of the hindcast period and test on the last third. Record the split before running anything.
2. **Selectors.** Each must use only data before the decision time:
   - **(a) Best single model overall:** the baseline.
   - **(b) Best model by lead time.**
   - **(c) Wx or Not conditional selection:** best by site × lead time × weather regime × threshold. Use the existing XGBoost recommender and regime detector if they work on the hindcast pairs. Otherwise use a transparent rolling-skill rule (highest trailing 60-day CSI for that site, lead time and regime).
3. **Marginal calls.** Where the selected forecast is within that model's error band of the threshold (± its trailing error spread for that site and lead time), issue **Marginal**. Report Go/No-Go skill with Marginal hours counted separately, and how often Marginal is issued.
4. **Pre-registered hypotheses.** Report each one, pass or fail.
   - **HD1:** at lead times of 1–48 hours, selector (c) reduces unsafe overrating hours by at least 10% relative to (a) at the 5% band, without increasing lost-capacity hours. The 95% confidence interval of the difference must exclude 0.
   - **HD2:** selector (c) has a higher CSI than (a) for the crane-lift window and icing decisions at 1–72 hours.
   - **HD3:** Marginal calls hold a larger share of the errors than their share of hours. In other words, uncertainty is flagged where it matters.
5. **Deliverable:** `docs/hindcast/SCORECARD.md`, a one-page summary Dean can quote. It must state:
   - number of sites, models and hours
   - the period
   - the result for each hypothesis, with confidence intervals
   - three sentences in plain language

   Also include figures: skill vs. lead time, and selected vs. best single model.

**Done when:** the scorecard is committed and its numbers can be rebuilt with `scripts/hindcast/run_all.sh`.

## D-6: Export input-error tables for the Navy track

From the same verification data, plus live verification since Dec 3, export error statistics for each variable × model × lead-time bin × site type (coastal buoy, coastal land, inland):
- bias
- standard deviation
- 5th and 95th percentiles
- correlations between variables

Variables: 2 m temperature, 2 m dew point, 10 m wind, cloud cover, visibility, and, from HYCOM vs. NDBC buoys, sea-surface temperature and air–sea temperature difference.

Write them to `exports/input_error/input_error_stats_v1.json` and `.csv`, with a README that defines every field. The file contains summary statistics of public data only, so it is safe to copy into `eoir-tda`.

---

# Track N: Navy EO/IR TDA (due Dec 31)

**Context:** guidance from the topic's technical point of contact (TPOC), summarized in project doc `eoir-tda/TPOC_answers_and_implications.md`:
- The TDA runs on **both** analyses and **forecasts to the longest available lead time**, with accuracy falling with lead time.
- **Navy NWP will suffice.** Use public models as stand-ins now.
- Weather inputs are **not** verified as a deliverable, but their **error must be propagated** through the models.
- **EO, IR and laser are in scope; RF is not.**
- **Maritime is primary;** littoral and overland are required.
- They asked us to explain how a **near-surface treatment** helps an EO/IR TDA, and whether to propose one. We are proposing a **marine surface layer**. Do not call it an "evaporation duct" anywhere; that is an RF term.

**Still pending from the earlier instructions** (`eoir-tda/claude_code_instructions.md`): Tasks 2–5 (convergence study, libRadtran, NWP driver, CUBI). **Priority now:** N-1 to N-5 below, then old Task 4 (NWP driver), then old Tasks 2, 3 and 5 if time allows.

**Repo:** `~/projects/eoir-tda`, branch `feature/tpoc-alignment`. Keep the five existing V1–V5 verification tests passing.

## N-1: Read the input-error tables

1. Copy `input_error_stats_v1.json` from Task D-6 into `eoir-tda/data/input_error/`. Do not import code from the other repo.
2. Add `eotda/input_error.py`. Given a variable, lead time and site type, return a sampling distribution. Use a correlated Gaussian on the reported bias and standard deviation. If the 5th and 95th percentiles show strong skew, use an empirical-quantile fallback.
3. Test: sampled bias and standard deviation match the table within 2% at N = 100,000.

## N-2: Marine surface-layer module

1. Add `eotda/surface_layer.py`, a Monin–Obukhov bulk surface-layer model.
   - **Inputs:** sea-surface temperature, air temperature, humidity, wind at a reference height, pressure.
   - **Outputs:** vertical profiles from 0.5 m to 50 m of temperature, specific humidity and **optical** refractive index (dominated by temperature at visible and IR wavelengths), plus the turbulence strength Cn²(z).
   - Compute the bulk fluxes with NOAA's public COARE 3.6 algorithm (NOAA-PSL COARE-algorithm repo, Python version). Call it as a dependency; do not copy it. Record its license.
   - Use published Monin–Obukhov similarity formulas for the profiles and Cn². Cite every formula's source in the docstring and the README.
2. Classify the regime from the air–sea temperature difference: unstable, near-neutral or stable. **Near-neutral (|difference| below a threshold set from the literature) is the "marginal" zone,** where refraction can flip.
3. **V&V:**
   - analytic test: in the neutral limit, the wind profile is logarithmic
   - monotonicity: Cn² rises with the magnitude of the temperature difference
   - compare against published example profiles where available; document the comparisons

## N-3: Near-surface refraction

1. Add `eotda/refraction.py`: 2-D ray tracing through the optical refractive-index profile from N-2, over a curved Earth.
2. **Outputs for a sensor height and target height:**
   - apparent horizon range
   - whether the target is geometrically visible
   - mirage / looming flags
   - maximum line-of-sight range for low-altitude targets
3. **V&V:**
   - a constant refractive-index gradient gives circular rays; compare against the analytic solution
   - a zero gradient gives the geometric horizon

## N-4: Turbulence and marine aerosol

1. **Turbulence:** integrate Cn² along the path. Compute the Fried parameter r0 and the turbulence modulation transfer function (MTF), and multiply it into the sensor's existing MTF/MRTD chain in `optics.py`.
2. **Aerosol:** implement a published marine aerosol extinction model, for example the Navy Aerosol Model (Gathman, 1983) or its successors, driven by wind speed, recent wind history, relative humidity and an air-mass parameter. Give extinction at 0.55 µm, 1.06 µm, 1.57 µm, 3–5 µm and 8–12 µm. Cite equations and parameter sources. If the published equations can't be reproduced exactly, say so and use the closest documented form.
3. **Tests:**
   - extinction rises with wind speed and with relative humidity
   - r0 shrinks as Cn² grows, with the published exponent

## N-5: Error propagation and the probabilistic answer

1. Add `eotda/propagate.py`. Monte Carlo (start with N = 500, check convergence) over input errors from N-1 at a given **lead time**. Run the full chain for each sample:
   met → surface layer → refraction, turbulence and aerosol → thermal contrast → sensor range.
2. **Output:**
   - distribution of detection, recognition and identification ranges
   - P(meets required range)
   - a **Go / Marginal / No-Go** call. Marginal when P falls between pre-set bounds, for example 0.3–0.7.
3. Show how uncertainty grows with lead time: one figure of the range distribution at analysis time, 24 h, 72 h and the longest lead available.
4. Show which inputs drive the spread most (variance-based sensitivity, for example Sobol indices on a smaller run). Expect the air–sea temperature difference to matter most in maritime cases. Report whatever the result actually is.

## N-6: Active laser case (in scope per TPOC)

1. Add `eotda/laser.py`: a generic laser range-finder link budget at 1.064 µm and 1.57 µm, for a diffuse target. Include:
   - two-way atmospheric transmission from the N-4 aerosol model plus molecular absorption (or the placeholder until libRadtran is in)
   - turbulence scintillation and beam-wander loss
   - a receiver threshold in signal-to-noise ratio
2. Output maximum range and P(range ≥ required), run through N-5.
3. Use generic, publicly documented system parameters only, and label them "illustrative".

## N-7: Three demonstration environments

Run the full chain with N-5 uncertainty for:

| Environment | Site | Data |
|---|---|---|
| **Maritime** (primary) | A San Diego offshore buoy | NDBC/CDIP buoy (sea-surface temperature, air temperature, wind, waves), HYCOM, WaveWatch III; NKX radiosonde for comparison |
| **Littoral** | A coastal ASOS site near San Diego | METAR, nearest buoy |
| **Overland** | An inland ASOS site | METAR; the CUBI-style thermal case |

Use public forecast models as stand-ins for Navy NWP. Write `docs/DEMO_RESULTS.md` with:
- the figures
- the Go/Marginal/No-Go timelines over a 3–5-day case for each environment
- a plain statement of what is validated and what is only demonstrated

## N-8: Dataset inventory for the proposal

The TPOC asked us to list the prior and public datasets we will use. Write `docs/DATASETS.md`. For each dataset give:
- name and source URL
- variables and period
- how it will be used (driving the model, V&V, or input-error statistics)
- license or terms

Candidates: NDBC/CDIP buoys, ASOS/ISD, IGRA radiosondes, AERONET coastal sites, HYCOM, WaveWatch III, published CUBI measurements, and published maritime EO propagation field campaigns. Mark any dataset whose availability is **unconfirmed** as such. Do not list one you could not find.

**Done when (Track N):**
- V1–V5 and all new tests pass
- `DEMO_RESULTS.md` and `DATASETS.md` are committed
- the README's verification table and limitations list are up to date

---

## Reporting back

- After each task, update `docs/hindcast/LOG.md` (Track D) or `eoir-tda/docs/LOG.md` (Track N) with:
  - task ID and date
  - key numbers
  - anything that blocked progress
  - any data source that failed
- **Tell Dean as soon as possible if:**
  - Task 0 shows data gaps that make the hindcast period shorter than two years
  - HD1 fails; the pitch wording will need to change
  - any Track N module can't be verified against an analytic or published reference
