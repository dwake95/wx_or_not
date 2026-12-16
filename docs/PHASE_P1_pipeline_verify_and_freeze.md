# Phase P1: verify the pipeline, freeze a snapshot, start the live record

**For:** the Claude Code session working on the Wx or Not pipeline, `~/projects/weather-model-selector` (GitHub `dwake95/wx_or_not`), database `weather_dev`.
**Written:** Dec 15, 2026.
**Why now:** everything else sits on top of this pipeline: the Navy EO/IR proposal (due Jan 6, 2027; Dean submits Jan 4), the DOE work, TotalEnergies On, and NOAA later. Three problems need fixing first:
- **Two sessions are colliding.** The eoir-tda session's N6 test reads the feature store, and on Dec 14 the store was rebuilt in the middle of its export (eoir-tda `docs/LOG.md`, Dec 14 entry).
- **The selector claims have drifted.** The Dec 7 numbers (8.5–27% over GFS, commit `87d5628`) were measured before the Open-Meteo backfill changed the test population. By the Dec 14 pipeline deck, only wind has a fixed-model baseline (10.7% against always-GFS, on 67.1% of cases, with a coverage threshold chosen after seeing the data).
- **Nothing is recorded in advance.** `decision_log` has 0 rows, so every number is retrospective.

**Due:** P1-0, P1-1 and P1-2 by **Dec 17, 23:59 PT**. The rest by **Dec 23**.

## Ground rules

- **Consumers read snapshots, never live tables.** After P1-2, no consumer (N6, the DOE hindcast, TotalEnergies analyses, proposal numbers) reads `training_cases`, `lattice_*`, the rolling-skill tables or `models/*.pkl` directly. They read a named snapshot. Rebuilds go to the live tables and the next snapshot, never into a snapshot in use.
- **Write down what you will test before you run it,** as in the hindcast and eoir-tda work. A test changed after seeing its result is labelled exploratory.
- **Report a failure as plainly as a pass.** If selection does not beat a blend or a bias-corrected single model, that is the result, and Dean needs it before Jan 4.
- **Bugs:** a failing test first, then the fix, then a rerun; log the before and after.
- **Push every session.** On Dec 15, GitHub had nothing after Dec 10 on `feature-store-and-selector`. The Dec 14 work in the deck (verified-error layer, `selector_service.py`, nightly 03:50 UTC rebuild, the HRDPS candidate) is not visible to the other sessions.
- **Git and logging:** conventional commits, a commit per task, and a log entry per task in `docs/LOG.md` (create it if the repo has none).

---

## P1-0: Push, and take an inventory (first, by Dec 16)

1. Commit and push all work, with clear branch names. Say in the log which branch is the pipeline's current truth and whether `master` is behind it.
2. Write `docs/PIPELINE_INVENTORY.md`, one table per item, read from the machine rather than from memory:
   - **Scheduled jobs:** every cron and systemd unit, its command, schedule, last success time and last failure time.
   - **Collectors:** model, source (NOMADS, NODD, Open-Meteo, ECMWF open data), sampling (station points or grid box), variables, cadence, the last init stored, and rows in the last 24 h.
   - **Observations:** station or buoy, last observation, rows in the last 24 h, and whether coordinates come from the NDBC station table.
   - **Derived tables:** for the lattice, scores, rolling skill, feature store and verified-error layer: row count, newest valid time, and the job that builds each.
   - **Models:** every file in `models/`, with sha256, train window, holdout date, variable and objective.
   - **Known open defects** (from the Dec 14 deck): the HRRR dewpoint field mapping; wind direction differenced linearly in the old score table; NAM retired upstream; HYCOM repointed; the GFS collector fixed only on Dec 6; and the roster growing from 3.20 to 5.23 members per case.

## P1-1: Pipeline health checks that fail loudly (by Dec 17)

Add `scripts/health/check_pipeline.py`, run by cron after each collection cycle and after the nightly rebuild. It writes `output/health/YYYY-MM-DD.json` and exits non-zero on any **FAIL**. Each check has a threshold fixed in the script before its first run.

| Check | FAIL when |
|---|---|
| Freshness | A collector's newest init is older than 2 of its cycles; observations older than 3 h (METAR) or 12 h (buoy) |
| Volume | Rows in the last 24 h are below 50% of that collector's 7-day median |
| Coordinates | Any stored forecast point is more than 0.5° from the box or station it was requested for. (This would have caught the eastern-China GFS requests and the buoys at 33 °N 118 °W.) |
| Units | A model's 7-day mean error against observations exceeds a physical bound: \|bias\| > 5 K for temperature or dew point, > 4 m/s for wind speed, > 10 hPa for pressure. (This would have caught the km/h wind and the 14.3 K HRRR dew point.) |
| Two-source spot check | Once a day, 5 station-hours: GFS from the NOMADS or NODD collector against the same GFS run from Open-Meteo at the same point, within 0.5 K and 1 m/s. Do the same for one ECMWF field. |
| Duplicates | Any natural-key duplicate in the forecast, observation, score or lattice tables |
| Skill history | The share of served candidates with NaN `mae_7d` is above 10% (the silent failure in commit `6fb5fad`) |
| Direction | Any score of wind direction computed without wraparound (should be min(\|d\|, 360 − \|d\|)) |
| Roster | The number of models per lattice case changed by more than 1 from the previous day (warning, not a failure) |

Add a short `make health` target, and post a one-line summary to the same Telegram channel Dean uses for the other jobs, if that is already wired. Otherwise leave it in the log.

## P1-2: Freeze a versioned snapshot for N6 (by Dec 17, 23:59 PT)

1. **Finish the rebuilds now running** (the wind feature store started on Dec 14), and stop starting new ones until the snapshot is cut.
2. **Run P1-1** and fix any failure before freezing.
3. **Create a snapshot** with id `S-2026-12-17` (or the date it is cut):
   - copies or materialized views of `training_cases`, the candidate table, the rolling-skill table and the verified-error layer, in a schema `snap_2026_12_17`;
   - the selector pickles copied to `models/snapshots/S-2026-12-17/`;
   - `releases/S-2026-12-17.json` with the git sha, creation time, the per-table row counts and newest valid times, the sha256 of each model file, each model's train and holdout window, and the P1-1 health result.
4. **Commit and push** the release file, and tell Dean. The eoir-tda N6 session reads only this snapshot, by its id. Dean's Dec 18 rule applies: if no snapshot exists by Dec 18, 23:59 PT, N6 uses the state at that moment, recorded the same way.
5. **Later rebuilds go to the live tables.** A new snapshot gets a new id. Never rewrite an existing snapshot.

## P1-3: Start the live record: log every pick, then score it (start by Dec 18)

This is the single most valuable thing for every proposal, because each day it runs adds evidence that no reviewer can call hindsight.

1. **Serve over HTTP:** point `/api/v1/recommend` at `src/ml/selector_service.py`, not the missing `models/recommender.pkl`. Add a test that calls the endpoint.
2. **Log every decision:** at each collection cycle, for every station, variable and lead bucket that has at least 2 candidates, write a `decision_log` row with:
   - decision time, station, variable, valid time, lead;
   - the selector's pick and its value, the bias-corrected value and band, and the eligibility verdict;
   - **at the same moment, the baselines:** always-GFS (raw and bias-corrected), the recent-best model, and the skill-weighted blend (weights ∝ 1 / `mae_7d`);
   - the snapshot id and model file hashes in use.

   Logging the baselines alongside the pick is what makes the comparison fair and in advance.
3. **Score the log:** a scoring pass marks each row once its observation lands (absolute error for each of pick, GFS, bias-corrected GFS, recent-best and blend), with the same unit, direction and censoring rules as the lattice.
4. **Report weekly:** `scripts/report_decision_log.py` writes delivered MAE by variable for every column, the share of rows with every baseline present, and bootstrap 95% intervals by decision day. The first report is due Dec 23, even if it is short.

## P1-4: Fix the open defects (by Dec 21)

- The HRRR dewpoint mapping: a test against a known HRRR GRIB message, then the fix, then rescoring the affected rows.
- Wind direction: wraparound differencing everywhere, with a test (350° against 10° gives 20°).
- The roster: record in each lattice case which models were eligible to be present, so "absent because not yet collected" can be told apart from "absent because the model does not run then".

## P1-5: Decompose the gain on a stable roster (by Dec 23)

The DOE hindcast found a 12.7% capacity gain of which **model selection contributed 0.3 points**. The rest came from bias correction, risk percentiles and the Marginal flag. The proposals now need the same decomposition for the live selector, on the frozen snapshot.

1. **Pre-register** in `docs/PREREG_P1_5.md` before running:
   - a test window where the roster is stable, meaning the same members present in at least 90% of cases (pick it from roster counts only, not from errors);
   - the comparisons below;
   - the bootstrap by decision day.
2. **Compare, on the same matched cases,** delivered MAE for:
   - (a) raw GFS;
   - (b) bias-corrected GFS;
   - (c) the skill-weighted blend;
   - (d) the bias-corrected blend;
   - (e) the selector pick, raw;
   - (f) the selector pick, bias-corrected (what is served).
3. **Report each step's share of the gain:** (a→b) bias correction, (b→d) blending, (d→f) selection over a corrected blend. Also report each variable's coverage, and the coverage threshold, with the date it was chosen.
4. **Write `docs/SELECTOR_CLAIMS.md`:** the numbers the proposals may quote, each with its population, coverage and interval, plus a "do not claim" list. This replaces the Dec 7 figures, which Dean is no longer quoting.

## P1-6: Hand-off notes

- `docs/PIPELINE_STATUS.md`: the nine stages, each marked running, built, half-wired or offline, with the number that shows it. Regenerate it from the health check and the inventory, not by hand.
- Tell Dean in one message: the snapshot id, the P1-1 result, the date the decision log started, and the P1-5 headline (which step carries the gain).

## Done when

- [ ] All work is on GitHub, and the inventory is committed.
- [ ] The health check runs on cron, and its first report has no FAIL (or each FAIL is logged and fixed).
- [ ] Snapshot `S-2026-12-17` (or the Dec 18 fallback) is released and announced; N6 reads only it.
- [ ] `decision_log` has been filling since at least Dec 18, with baselines, and has its first weekly report.
- [ ] The HRRR dewpoint, wind direction and roster fixes are in, with tests.
- [ ] `SELECTOR_CLAIMS.md` exists, with the decomposition from P1-5.
