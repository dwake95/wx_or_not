# Pipeline status, verified 2026-12-15

**Written for:** the other sessions and tracks that build on this pipeline (Navy
EO/IR N6, the DOE hindcast, TotalEnergies On), and for Dean comparing progress
across them.

**Branch of truth:** `feature-store-and-selector`, at `c333c08`, pushed to
`origin` on 2026-12-15. `origin/master` has diverged, not fallen behind: it
carries 6 commits of Navy upper-air work (PR #2, `docs/upperair/`,
`scripts/upperair/`, `exports/input_error/`) that this branch does not, and this
branch carries 25 commits that master does not. The two file sets are disjoint,
so they have not conflicted; they have also never been merged.

**How this was verified.** Every number below was read from the running machine
and the live database on 2026-12-15, not from logs claiming success and not from
memory. Where a figure is a count it was counted; where it is a forecast value
it was traced back to the row it came from. A cron log that is being written is
not evidence that the job is succeeding, and two checks in this repo were
passing on exactly that basis (see *Defects found and fixed*).

---

## The nine stages

Stage numbering is this project's working shorthand; it is not defined in any
specification. `running` = executing on schedule and producing fresh output.
`half-wired` = the code is correct and exercised, but nothing drives it.

| # | Stage | State | The number that shows it |
|---|-------|-------|--------------------------|
| 1 | Collect forecasts | running | 19 models at station points; 12 of them with inits 2.5-3.5 h old |
| 2 | Collect observations | running | METAR hourly, buoy 6-hourly; both ran today |
| 3 | Extract station points | running | hourly at :05, last run 09:05 |
| 4 | Canonicalise units & model identity | running | temperature served in K, converted to degF at the threshold; wind in m/s |
| 5 | Verify against observations | running | `lattice_cases` 42,642,521 rows, newest label 0.7 h old |
| 6 | Build error statistics | running | 29,962 rows for `as_of_date` 2026-12-15, built 03:59 |
| 7 | Build feature store | running | `lattice_model_rolling` 651,420 rows, built 09:01 |
| 8 | Train selectors | built | 6 selectors in `models/`, 2.9-5.7M cases each, trained Dec 9-10 |
| 9 | Serve and score | **half-wired** | API returns 200 with a real pick; 4 prospective picks exist in total |

Stages 1-8 run unattended. Stage 9 is the gap, and it is a specific gap: the
code is right and the loop is closed, but nothing calls it. See *Stage 9*.

## The served answer is real

The serving path was returning a hardcoded `GFS_0.25` at confidence 0.5 to every
request until 2026-12-14, so "the API returned something" is not evidence of
anything. One pick was therefore traced to source:

- Request: `wind_speed_10m`, KSEA, valid 2026-12-16 05:00Z.
- Pick: `CMC_HRDPS`, raw 2.7 m/s, init 14:00Z, lead 15 h.
- The raw row exists in `forecast_station_points_canon` at exactly that init,
  lead and value.
- The correction applied, bias `-0.8626` and sigma `1.5234`, is the stored
  statistic for `CMC_HRDPS` / `wind_speed_10m` / KSEA / lead bucket 3 at
  `as_of_date` 2026-12-15, computed from **338 verified cases**.
- The band is arithmetic on stored quantiles: `2.7 - 1.8523 = 0.8477` low,
  `2.7 - (-3.2210) = 5.9210` high, matching the values served (the stored
  quantiles are shown rounded here; the served figures carry their full
  precision).
- `RAP` appeared as a candidate at 1.5152 m/s, which is
  `sqrt(0.9557**2 + 1.1758**2)` from its own u and v components, to four
  decimals. The derivation that makes component-only models servable works on
  live data.

Ten candidates were ranked, each with its own forecast value and its own
verified history. 83 unit tests pass.

## Defects found and fixed, 2026-12-15

Both were in `scripts/pipeline_health_alert.py`, which runs every 30 minutes,
and both failed in the direction that hides a problem.

**The stall alarm watched a table nothing writes.** It read
`verification_scores`, which the lattice rewrite retired on 2026-12-07.
Verification never stopped -- `lattice_cases` took its last label 0.7 h ago --
but the alerter had printed `verification: last label ... h ago - learning has
stalled` every 30 minutes for **199 hours**. The alarm meant to announce a real
stall had become the line you scroll past.

**The retention guard could not fire.** It read `reltuples` from `pg_class` for
`model_forecasts`, which is a partitioned *parent*; a partitioned parent carries
`-1` until it is analyzed directly, and autovacuum never does that, because the
parent holds no rows of its own. `-1 > 2_000_000_000` is false for all time.
Summed across partitions the table holds **1,649,383,040 rows, 82 pct of the
critical threshold** -- close enough that the blindness mattered, given that
unbounded growth in this table is what blocked Task 0 in the first place.

Both now read the tables the pipeline actually writes and report real figures.

## Stage 9: the loop is closed but has no driver

- **No service.** No systemd unit, nothing listening on 8000, no API process.
  Serving exists only while someone starts it by hand.
- **Nothing generates picks.** `selector_pick_log` holds 4 prospective rows, all
  created by hand on 2026-12-14 while testing; `decision_log` holds 1.
  `score_picks.py` runs hourly and correctly finds nothing to do.
- The 6,690 other rows in the pick log are tagged `replay_lead24h` and are
  **retrospective by construction**. They are not evidence against hindsight.

This is what P1-3 addresses, and it is the single highest-value open item: every
day it runs adds evidence no reviewer can call hindsight, and no amount of later
work can manufacture the days not recorded.

## Measured performance, and where it disagrees with itself

Measured prospectively on 4,388 scored wind picks at a 24 h lead cap, after
leak checks on `stats_as_of`, the window end, and lead bucketing:

| Quantity | Value |
|---|---|
| Served corrected MAE vs uncorrected | 1.5322 vs 1.5811 |
| Selector vs always-GFS, 711 matched cases | 1.5625 vs 1.6127, **+3.11 pct** |
| Predicted vs delivered error | 1.4943 vs 1.5322 |
| Verified band coverage | **81.9 pct**, where q05-q95 claims 90 pct |
| Expected vs realised edge over baseline | 0.6576 vs 0.0502 |
| Head-to-head win rate against baseline | 40.6 pct |
| Error miscalibration, pick vs baseline | -0.0302 vs **-0.6376** |

Three things follow.

**The bias correction earns its place** and is the component carrying the gain.

**The ranker is about 13x over-confident about its own edge,** and loses
head-to-head 59.4 pct of the time while still winning on the mean: it wins
rarely and wins large. Most of the expected edge is not judgement about the
alternatives, it is a systematic belief that GFS is ~0.64 m/s worse than it is.

**The band is too narrow,** and this is the finding to act on. It fails
near-symmetrically (10.28 pct below, 7.82 pct above), so it is a width problem
and not a centring problem, and the obvious explanation is ruled out: the replay
week was windier than the quantile window but had the same spread (mean
5.731 / SD 3.347 against 5.026 / SD 3.373). This matters because the decision
engine resolves CAUTION and NO-GO by asking whether a limit falls inside this
band. A band that excludes 18 pct of outcomes while claiming to exclude 10 pct
**understates operational risk**, in the component the operational claim rests on.

### Consistency across independent methods

| Method | Gain over always-GFS |
|---|---|
| Retrospective `train_selector.py --rescore` | +10.66 pct |
| Prospective replay, this pipeline | +3.11 pct |
| DOE hindcast HD1, amendment-4 inputs | +4.1 pct |

The two measured out of sample agree in magnitude. The retrospective figure is
the outlier, it replays the training period's own population, and it appears
nowhere outside `docs/prospective_measurement_2026-12-14.md`, where it is
recorded as the figure under challenge. **It is not quotable.**

## Known limits that bound any claim

- **The baseline is thin.** Plain GFS publishes 4 variables at station points
  (`mslp`, `temperature_2m`, `u_wind_10m`, `v_wind_10m`) on a 6-hourly valid-time
  grid, which is why always-GFS matches on only 16.2 pct of hours.
- **Two of five customer thresholds can never be evaluated.** `cape` is not
  collected and has no selector; `precipitation_rate` has no conversion, because
  canon is `total_precipitation` in mm and the limit is in/hr -- a rate needs
  per-model de-accumulation, not a unit factor. "Crane Operations: cleared to
  proceed" therefore rests on **1 of 3** configured limits. The engine says so in
  its caveat and downgrades confidence to MEDIUM, which is correct behaviour and
  is not the same as the limits having been checked.
- **Five of six variables' training cases are stale**, ending Dec 4-6; only
  `wind_speed_10m` was rebuilt, to Dec 14.
- **Replay depth is ~6 days**, bounded by `forecast_station_points` retention.
  A longer prospective record needs either a retention change or accumulated days.
- `HYCOM` is 221 h stale (endpoint frozen 2024-09-05); `NAM` is absent entirely
  (retired upstream 2026-11-03); `GEFS_SPREAD` is present but excluded from
  candidacy via `lattice_exclusions`.
- Only 6 variables are servable. `mslp`, `visibility`, `wind_direction_10m` and
  `total_precipitation` have no selector.

## Bearing on the proposals

The DOE hindcast lives in a separate worktree, `~/projects/wms-hindcast` on
`feature/hindcast-sbir`, and its conclusions were recomputed here independently
from its own result CSVs:

| Hypothesis | Verdict | Figure |
|---|---|---|
| HD1 as registered | **FAIL** | 0.88 pct reduction in unsafe overrating, needs >= 10 pct |
| HD1 on amendment-4 inputs | **FAIL** | 4.06 pct |
| HD1b | PASS | 12.7 pct capacity gain |
| HD2 | FAIL | icing passes, crane does not |

The independent recomputation (0.88 / 4.06) matches the committed
`SCORECARD.md` (0.9 / 4.1). That track records its own failures with confidence
intervals and did not oversell itself; nothing there needs correcting.

Both halves of HD1 are worth stating precisely, because only one failed: the
selector did **not** reach the pre-registered 10 pct reduction, and it also did
not increase lost capacity -- that fell 1.65-2.62 pct. It is strictly better on
both axes, by less than was registered.

The live exposure is **Q3**, which promises no more than 3 pct of hours over
limit. The band backing that number holds 81.9 pct where it claims 90 pct.
