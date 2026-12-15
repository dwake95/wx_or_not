# Pre-registration: P1-7, recalibrating the verified error band

**Written:** 2026-12-15, before any of the analyses below were run.
**Author:** Claude Code session on `feature-store-and-selector`.
**Scope:** the `band_low` / `band_high` pair returned by
`src/ml/selector_service.py` and recorded in `selector_pick_log`.

**Why this is pre-registered.** The remedy here is a free parameter (how much to
widen a band), and a free parameter chosen after seeing the coverage it
produces is not a measurement of anything. The rule this project already
applies -- a test changed after seeing its result is labelled exploratory --
is what makes the reported coverage worth quoting.

## What is already known, and is therefore not a prediction

Measured on 4,409 scored wind picks at a 24 h lead cap, replayed Dec 9-14:

- Coverage of the nominal q05-q95 band is **82.0 pct**, against 90 pct nominal.
  On ~4.4k samples that is roughly 13 standard errors from nominal.
- It fails near-symmetrically: **10.28 pct below** the band, **7.82 pct above**.
  So this is a width problem and not a centring problem.
- The obvious non-stationarity explanation is **ruled out**: the replay week was
  windier than the quantile window but had the same spread (mean 5.731 / SD
  3.347 against 5.026 / SD 3.373).

These facts are the motivation, not the finding. Nothing below may be reported
as having "confirmed" them.

## How the band is built today

In `scripts/build_error_stats.py`, per (model, variable, station, lead bucket,
as_of_date), over a trailing window:

- `Q_DAYS = 60` days of verified cases, ending `as_of - 1 day`.
- `Q_MIN_N = 50` minimum cases before any quantile is emitted.
- `q05`, `q95` are `percentile_cont` of the **signed, uncorrected** error
  (`forecast - observation`).
- A `local` (per-station) estimate, falling back to `pooled` when local is thin.

In `selector_service.py`, for the chosen model:

    band_low  = clip(forecast_value - q95)
    band_high = clip(forecast_value - q05)

The band is centred on the **raw** forecast, which is correct: the quantiles are
of uncorrected error, so centring on the bias-corrected value would subtract the
bias twice. Any widening below must preserve that centring.

## Hypotheses, in the order they will be tested

**H1 -- tail quantiles from small samples are biased inward.** An empirical
5th/95th percentile from n near `Q_MIN_N = 50` rests on about 2.5 points in each
tail. Sample extreme quantiles are biased toward the centre, so the band would
be too narrow by construction, worst where n is smallest.
*Test:* coverage bucketed by `n_q` (50-99, 100-199, 200-499, 500+). H1 predicts
coverage rising monotonically with `n_q`.

**H2 -- the band inherits the selection that picked the model.** A model is
chosen because its predicted error is low. If models are also chosen when their
recent quantiles happen to be narrow, the served band is optimistic for the same
reason the ranker is 13x over-confident about its edge.
*Test:* compare coverage of the band of the **served** model against the band of
the **always-GFS baseline** on the matched cases, where the baseline's band is
unconditional on having been chosen. H2 predicts the baseline's band covers
closer to nominal than the pick's.

**H3 -- lead bucketing is too coarse.** Quantiles are per lead bucket; a bucket
spanning leads whose error spreads differ will be too narrow at its long end.
*Test:* coverage by lead bucket and, within a bucket, by lead hour.

**H4 -- `local` scope is thinner than `pooled` and worse calibrated.**
*Test:* coverage split by `bias_scope`.

These are diagnostic. H1-H4 are not mutually exclusive and no outcome among
them blocks the remedy below.

## The remedy, fixed before it is fitted

**Split-conformal inflation of the half-widths.** A single multiplicative factor
per (variable, lead bucket), fitted on a calibration window that ends strictly
before the test window begins.

For a pick with raw forecast `f`:

    half_low   = f - band_low        (i.e. q95)
    half_high  = band_high - f       (i.e. -q05)
    band_low'  = clip(f - lambda * half_low)
    band_high' = clip(f + lambda * half_high)

`lambda` is the smallest factor for which the inflated band covers **>= 90 pct**
of the calibration window. The two half-widths are scaled by the same `lambda`,
because the measured failure is near-symmetric; an asymmetric fit would be
fitting noise in a difference of 2.5 percentage points.

Fixed now, before fitting:

- **Calibration window:** the earliest 60 pct of scored picks by `valid_time`.
  **Test window:** the latest 40 pct. No pick appears in both. The split is by
  time, not at random, because a random split would leak the test period's own
  weather into the calibration.
- **Granularity:** one `lambda` per (variable, lead bucket). Finer -- per
  station, per model -- is not fitted, because with ~4.4k picks across 65
  stations a per-station factor is noise.
- **Floor and ceiling:** `lambda` is constrained to [1.0, 3.0]. Below 1.0 would
  narrow a band that is already too narrow. Above 3.0 the band is wide enough to
  be operationally useless, and hitting the ceiling is itself the finding --
  it would mean the quantiles are not fixable by scaling.
- **Fallback:** where a (variable, lead bucket) cell has fewer than 200
  calibration picks, no `lambda` is fitted and the cell inherits the variable's
  pooled factor. Where the variable itself has fewer than 200, no inflation is
  applied and the band is reported as uncalibrated. An uncalibrated band must
  not be quoted.
- **Success criterion:** on the **test** window, coverage within 90 +/- 2 pct
  per variable. Reported per variable and per lead bucket regardless of outcome.
- **Failure is reportable.** If conformal inflation does not reach 88-92 pct on
  the test window, that is the result and it will be written up as such. The
  likely reason would be H3 -- a scalar cannot repair a band whose width is
  wrong in a lead-dependent way -- and the follow-up would be re-bucketing, not
  a larger `lambda`.

## What this does not address

- Only `wind_speed_10m` has enough scored prospective picks to calibrate today.
  The other five variables have 4 picks between them, so their bands stay
  uncalibrated until the pick-generation driver (P1-3) has run for some days.
  **Their bands must not be quoted in the meantime.**
- The replay population spans 6 days, bounded by `forecast_station_points`
  retention. A `lambda` fitted on 6 days may not hold across seasons; the test
  window here is days, not months, and the write-up must say so.
- This changes the band only. It does not touch the ranker's 13x
  over-confidence about its own edge, which is a separate finding with a
  separate cause.

## Why this matters operationally

`src/decision/decision_engine.py` resolves CAUTION and NO-GO by asking whether a
configured limit falls inside this band. A band that excludes 18 pct of outcomes
while claiming to exclude 10 pct understates operational risk, and DOE pitch
question Q3 promises no more than 3 pct of hours over limit. Until this is
closed, **no proposal may quote a band figure or a Marginal rate.**
