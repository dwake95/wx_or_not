# P1-7 results: recalibrating the verified error band

**Run:** 2026-12-16. **Method registered:** `docs/PREREG_P1_7.md`, 2026-12-15,
before any of this was run. **Reproduce:**
`scripts/analysis/recalibrate_band.py --stability`.
**Machine-readable:** `output/p1_7_band_calibration.json`.

## Headline

The registered remedy **passes its registered criterion**. Split-conformal
inflation with `lambda = 1.2433` lifts test-window coverage from **81.26 pct to
89.58 pct**, inside the registered 88-92 pct success band, nowhere near the 3.0
ceiling.

It passes **as a multi-day average**. A day-by-day breakdown (exploratory, below)
shows the required factor drifting between 1.04 and 1.44 across four consecutive
days. Quote the band as an average over a multi-day period, never as a per-day
guarantee.

## Population

2,374 scored replay picks carrying a band, `valid_time` 2026-12-11 to 12-14.

Of 6,048 scored replay picks, **3,015 carry no band at all** (`bias_scope =
'none'`: no verified stats, so no quantiles). A further 659 fall outside the
window. The calibratable population is therefore 39 pct of the scored picks, and
**the 61 pct with no band were never in the 82 pct figure either** -- that
headline was always measured on banded picks only. Nothing here changes it; it is
recorded so the denominator is not mistaken later.

- Calibration: earliest 60 pct, 1,411 picks, ending 2026-12-13 13:00 PST
- Test: latest 40 pct, 950 picks, starting 2026-12-13 14:00 PST

The windows are disjoint in time, not merely in membership: picks tied on
`valid_time` at the boundary go wholly into test, so no hour straddles the split.

## Diagnostics H1-H4: all four negative

**H1 -- small-sample tail bias. REFUTED.** H1 predicted coverage rising
monotonically with `n_q`. It does the opposite at the small end.

| `n_q` | n | coverage |
|---|---:|---:|
| 50-99 | 57 | 85.96 pct |
| 100-199 | 185 | 83.78 pct |
| 200-499 | 791 | 79.90 pct |
| 500+ | 1,341 | 82.85 pct |

Cells with `n_q` in the tens of thousands still cover ~83 pct. The quantiles are
estimated precisely; they are precise estimates of the wrong distribution.

**H2 -- selection-conditioned band. REFUTED, and this is the informative one.**
On 370 matched cases where the baseline's band is computable, the **served**
model's band covers 84.32 pct and the **always-baseline** band -- unconditional
on having been chosen -- covers 82.43 pct. H2 predicted the baseline would sit
closer to nominal. It sits marginally further. A band built the same way for a
model nobody chose is equally miscalibrated, so the defect is in the band
construction, not in selection. (n=370 and a 1.9 pp gap is not significant; the
finding is that *both* sit near 82-84 pct, not that they differ.)

**H3 -- lead bucketing too coarse. NOT TESTABLE on this population.** 2,356 of
2,374 banded picks fall in a single lead bucket (4). Within the testable range
of lead hours 24-29 there is no trend (82.17, 83.02, 81.52, 81.07, 86.27, 79.17
pct). H3 remains open and cannot be closed until P1-3 produces picks across
leads. **This was not anticipated in the registration** and is recorded as a
deviation: the registration assumed buckets could be compared.

**H4 -- `local` scope worse than `pooled`. NOT SUPPORTED.** local 82.15 pct
(n=2,146) against pooled 80.70 pct (n=228). The difference is 1.45 pp against a
standard error of roughly 2.6 pp.

**What four negative diagnostics mean.** The miscalibration is uniform across
sample size, selection, lead and scope. A uniform defect is exactly what a single
scalar can repair -- which is why the remedy works.

## The remedy

| | value |
|---|---|
| `lambda`, pooled over the variable | 1.2433 |
| `lambda`, lead bucket 4 (fitted, n_cal=1,411) | 1.2595 |
| Lead buckets 5, 6 | inherit pooled; n_cal below the registered 200 |
| Test coverage, before | 81.26 pct |
| Test coverage, after | **89.58 pct** |
| Residual below / above | 7.79 pct / 2.63 pct |
| Hit the ceiling? | No (1.24 against a 3.0 ceiling) |

Per-bucket and pooled `lambda` agree to 1.3 pct, consistent with the uniform
defect the diagnostics found.

**The residual is asymmetric, and that was not registered.** The registration
chose a single `lambda` for both half-widths because the observed asymmetry was
2.5 pp (10.28 below / 7.82 above) and an asymmetric fit would have been fitting
noise. After inflation the residual asymmetry is **5.2 pp** (7.79 below / 2.63
above): the upper tail is now over-covered while the lower tail still
under-covers. The symmetric choice was reasonable on what was known and is
recorded as made in advance; an asymmetric `lambda` is a candidate for the next
registration, and must not be fitted post hoc on this data.

## Exploratory: is one scalar stable in time?

**Not pre-registered. Reported separately and not folded into the pass/fail.**

The registered test asks whether one factor, fitted beforehand, covers 90 pct
*across* the test window. It does not ask whether that factor holds on each day
inside it.

| day | n | coverage at 1.0 | `lambda` refit same day | coverage under registered 1.2433 |
|---|---:|---:|---:|---:|
| 2026-12-11 | 224 | 88.39 pct | 1.0351 | 92.86 pct |
| 2026-12-12 | 751 | 86.02 pct | 1.1383 | 93.21 pct |
| 2026-12-13 | 737 | 74.90 pct | 1.4444 | 85.48 pct |
| 2026-12-14 | 662 | 83.23 pct | 1.2424 | 90.03 pct |

The required factor ranges 1.04-1.44. Under the single registered factor, daily
coverage ranges 85.48-93.21 pct -- outside 90 +/- 2 on three days of four.

The method itself generalises in both directions: fitting on the **latest** 40
pct gives `lambda = 1.2759`, which lifts the earliest 60 pct from 82.51 pct to
**90.59 pct**. So a scalar is the right shape of fix; its value drifts.

**This corrects a claim in the registration.** The registration stated the
non-stationarity explanation was "ruled out", on the grounds that the replay week
had the same wind-speed spread as the quantile window (SD 3.347 against 3.373).
That compares the spread of the **weather**, not of the **error**. The day-level
variation above is evidence of error-spread non-stationarity, which was therefore
never excluded. Day 12-13 alone covers 74.90 pct at `lambda = 1.0` -- a 9 pp
excursion from the period mean that no sample-size or selection account
explains.

## What may and may not be quoted

May be quoted, with the qualifier attached:
- Band coverage of **~90 pct for `wind_speed_10m`, lead bucket 4 (24-48 h),
  averaged over a multi-day period**, after conformal inflation by 1.24-1.26,
  measured out of sample on 950 held-out picks.

Must **not** be quoted:
- Any band figure for the other five variables. They have 4 scored picks between
  them; their bands remain **uncalibrated**, as the registration requires.
- Any per-day or per-hour band or Marginal rate. Daily coverage spans 85.5-93.2
  pct under the fitted factor.
- Any band figure at leads outside 24-48 h. H3 is untested.
- Any claim that the cause is understood. Four hypotheses were registered and
  all four came back negative; the remedy is empirical.

## Next

1. **Do not deploy `lambda` blind.** It is fitted on four days bounded by
   `forecast_station_points` retention, and it drifts daily. Deploying a fixed
   1.2433 would trade a band that is too narrow for one that is wrong in a
   different direction on half the days.
2. **Re-fit on a longer span once P1-3 has run**, across leads and variables.
   That is what closes H3 and makes a deployable factor.
3. **Register the asymmetric variant** before fitting it.
4. The ranker's separate over-confidence about its own edge is untouched here.
