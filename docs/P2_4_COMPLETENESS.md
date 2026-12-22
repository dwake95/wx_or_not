# P2-4: completeness, measured against what each model publishes

**As of 2026-12-22.**

## The thing being replaced

`output/p2/coverage_before.csv` reports `100.00` for most models in most lead
bands. That is not a healthy system; it is a tautology. The denominator was the
set of cases the model delivered, and a model scored against its own delivery
returns 100% by construction — it cannot return anything else.

The lead-blind health check had the same shape in a milder form: it counts
presence at a station-hour and ignores which leads a model provides, so **RAP
(21 h horizon) and HRRR (18 h) both measured ~97%**. An hourly model with a
short horizon scores near the top against a station-hour denominator while
supplying nothing at all past its range.

## What replaces it

`scripts/p2_coverage.py`. The denominator is `expected_cases()` — the P2-2
roster's cross product of

```
registry site × model × variable × published cycle × published lead
```

with sites outside a model's domain marked `out_of_domain` and **excluded from
the denominator** rather than counted as misses. WW3 at an inland METAR station
is not a gap in WW3.

Three outputs:

| file | what it is |
|---|---|
| `output/p2/coverage_after.csv` | the nine columns of `coverage_before.csv`, exactly |
| `output/p2/coverage_summary.csv` | one line per model: expected, collected, out of domain, missing |
| `p2_coverage_summary` (table) | the same, read by the hourly health check |

## Why the health check reads a table instead of computing

One pass over ~9.8M expected cases takes minutes on this disk. The pipeline
health check runs hourly, shares a 600 s statement timeout with 77 other checks,
and **has already been taken down by exactly this**: on 2026-12-17
`check_model_coverage` hit the timeout, and because the checks then shared a
transaction, the nine checks after it all reported "current transaction is
aborted" — nine failures invented by one, and 63 checks never run.

So `p2_coverage.py` runs on its own schedule and writes `p2_coverage_summary`;
`check_expected_case_coverage` reads it. That makes the table's freshness part
of what must be checked, and it is: past 30 h the check FAILs, because a stale
table nobody polices is how a green check comes to mean nothing.

## The verdict rule

Per the spec: **FAIL below 95% on the new path, WARN on the old.** With one
addition that P2-2 requires, and it is checked *first*:

```
UNSCORED  denominator_trusted = false   (spec_source is not vendor_doc)
PASS      pct >= 95
FAIL      pct <  95 and path = new
WARN      pct <  95 and path = old
```

**UNSCORED comes first, and the order is the point.** A denominator the vendor
never stated is not a denominator. Testing the percentage first would hand a
free PASS to exactly the models whose figures mean the least — the ones whose
`published_*` was inferred from our own delivery, where high coverage is
guaranteed. Every Open-Meteo model is currently in this state: its cycles are
now vendor-derived but its *leads* still come from our delivery, so
`spec_source` stays `observed`.

**The old-path WARN is not leniency.** A grid-lift model cannot reach 95%
however healthy it is, because the old collectors fetch a hand-picked slice of
the published leads — GFS fetched 6 of 209. Failing those models would be
failing them for the very thing P2-3 is fixing, and a check that is red for a
known reason stops being read.

A model joins the new path by **changing what it does**, not by being named in
a list:

- it writes rows with an `extraction_method` other than `grid_lift` (a grid
  model extracting its own points), **or**
- `om_run_state` records its runs as exactly resolved (an API model whose run
  time comes from the vendor).

Today that is **GFS only**. Every other model in `forecast_station_points` is
still `grid_lift`.

## Two things that will move the numbers, and are not regressions

1. **Open-Meteo coverage starts near zero and climbs.** Until 2026-12-22 those
   collectors stamped `init_time` with the collection hour, so their stored rows
   carry init_times matching no published cycle and join to no expected case.
   The figure recovers as the corrected collector runs. This is the fix landing.
2. **The denominator grew when the registry did.** Coverage is measured against
   the registry (~70–80 sites), not against the 45 stations that were the old
   denominator. Shares drop when the denominator changes; that is arithmetic,
   not a loss of data.

## Carried in from P2-3 and still owed

- Native and interpolated cases must be counted apart. `model_native_share`
  exposes the ratio, and for JMA_GSM and OM_ECMWF_AIFS at most 16.7% of the
  stored hourly series is model output. A completeness figure over stored
  hourly rows counts interpolation as forecast.
- The summary does not yet split native from interpolated. That is the next
  change to this script.
