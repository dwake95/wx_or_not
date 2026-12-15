# First closed-loop measurement of the served selector
*Measured 2026-12-14. Supersedes nothing; it is the first measurement of its kind.*

## What was measured, and what it is not

6,690 wind-speed picks were served for target hours that had already passed,
each capped to model runs issued at least 24 hours before its target, then
scored against observations. 4,388 scored; 1,147 had no observation and are
recorded as such rather than dropped.

These rows carry `served_by='replay_lead24h'`. **They are not prospective.**
The pick never sees the observation — `select()` reads only forecasts and error
statistics dated at or before the decision — but the run happened after the
outcome existed, so nothing about the timing is load-bearing. They are an
out-of-sample test in time (targets postdate the 2026-09-01 training holdout)
and a test of the machinery.

Genuinely prospective rows (`served_by` of `api` or `decision_engine`) are
accumulating from now and are kept separate in the table, because pooling the
two is how a backtest gets reported as prospective skill.

Leak checks run before trusting any of it:
- `stats_as_of` never exceeds the target date.
- `build_error_stats` sets `window_end = as_of - 1 day`, so a statistic dated
  D is built only from observations through D-1. The bias and the band never
  saw the hour they were predicting.
- The Python `LEAD_BUCKET_EDGES` and the SQL `lead_bucket()` that keys the
  statistics agree on every boundary.

## Results

| quantity | value | population |
|---|---|---|
| served, bias corrected | **1.5322** | 4,388 |
| same model uncorrected | 1.5811 | 4,388 |
| selector, matched | **1.5625** | 711 |
| always-GFS, matched | **1.6127** | 711 (16.2 pct of scored) |
| prospective gain | **+3.11 pct** | 711 matched |
| predicted MAE vs delivered | 1.4943 vs 1.5322 | 4,388 |
| truth inside the verified band | **81.9 pct** | 2,353 with a band |

## Three findings

### 1. The gain is real but roughly a third of the reported figure

`train_selector.py --rescore` reports +10.66 pct against always-GFS. Measured
out of sample at a 24-hour lead cap, it is **+3.11 pct** on the 711 cases GFS
also covered. Positive, and in the same direction, but not the same number.

The retrospective figure is not wrong on its own terms — it is a replay over
the training period's own population. The difference is what should be quoted
to a reviewer, and the smaller number is the one with a decision attached to it.

### 2. The ranker is drastically over-confident about its own edge

Selection-bias-free, because the baseline's predicted error is recorded on
every case it covered, won or lost:

    ranker expected to beat always-GFS by   0.6576
    it actually beat it by                  0.0502
    the pick won head to head               40.6 pct of the time

So the ranker is 13x over-confident about the edge it is buying, and it *loses*
head to head on 59.4 pct of matched cases while still coming out ahead on the
mean — it wins rarely and wins large, avoiding big errors rather than finding
best guesses. That is a defensible profile for an operational system and it is
NOT what "picks the best model" implies. Say the former.

The cause is specific and one-sided. Error under-prediction for the model it
picks is -0.0302, essentially calibrated. For the baseline it is **-0.6376**:
the ranker systematically believes GFS is about 0.64 m/s worse than it is. Most
of the expected 0.66 edge is that single pessimism, not a judgement about the
alternatives. Worth chasing, because it is the baseline every claim is measured
against.

### 3. The verified band is too narrow, and this one is actionable

A q05-q95 band should hold 90 pct of outcomes. It holds **81.9 pct**, on 2,353
picks — about 13 standard errors, so not sampling. It fails roughly
symmetrically: 10.3 pct of truths fall below `band_low`, 7.8 pct above
`band_high`, against 5 pct expected on each side. So it is a width problem, not
a centring one.

The obvious explanation is ruled out. The replay week was slightly windier than
the 60-day quantile window (mean 5.73 against 5.03 m/s) but had **the same
spread** (SD 3.35 against 3.37), so the error distribution should be comparable
and an unusually volatile week does not account for it.

This matters beyond calibration housekeeping. Q3 promises no more than 3 pct of
hours over limit, and the decision engine now decides CAUTION and NO-GO by
asking whether a limit falls inside this band. A band that excludes 18 pct of
outcomes when it claims to exclude 10 pct **understates operational risk**, and
it does so in the component the operational claim rests on.

There is also a residual over-forecast after correction: mean corrected 4.398
against mean observed 4.184 m/s, or +0.21 m/s, which is what tips the asymmetry
toward the low side.

## What this does not cover

Six days of December, 65 stations, one variable. always-GFS covers only 16.2
pct of scored picks because it publishes 3-hourly, so the matched subset is its
own population and the comparison is restricted to it. `forecast_station_points`
retention caps the replay window at about six days, so a longer backtest needs
either a retention change or accumulation of genuinely prospective rows.

## Reproducing

    scripts/replay_picks.py --variable wind_speed_10m --hours-back 140 \
        --max-stations 66 --lead-hours 24
    scripts/score_picks.py
    scripts/score_picks.py --diagnose --served-by replay_lead24h

Run one at a time. Two concurrent replays put exactly two rows against every
target, which leaves every mean correct and doubles every n;
`score_picks.py --report` now warns on it.
