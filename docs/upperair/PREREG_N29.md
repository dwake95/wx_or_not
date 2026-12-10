# N-29 pre-registration: skill-weighted multi-model atmosphere, column-only at sounding points

Written 2026-12-09, before any member data were fetched or scored. Spec: `eoir-tda`
`docs/instructions/PHASE_N4_3d_inputs_performance_surfaces.md` (N-29) and
`PROPOSAL_PRIORITY_instructions.md` (Tier 2 item 3: score on the airborne outcome from N-21 as well
as the surface one). Any change after this point is logged below with its reason, and none may
loosen the pass criterion.

## Expectation, stated now

In the DOE hindcast, picking the best model added +0.3 points and bias correction did most of the
work. The prior here is that the weighted set (b) may **not** beat the best single member (a) on a
transmittance outcome that is dominated by the water-vapour column. This is a test, not a promise.

## Members

Every public model with pressure-level fields over the four N-23 sites that has an archive with
real run and lead structure for Jul–Dec 2025:

| Member | Source | Run used | Leads (h) |
|---|---|---|---|
| GFS 0.25° | NOAA AWS `noaa-gfs-bdp-pds` | 00 UTC | 12, 24, 48, 72 |
| GEFS mean 0.5° | NOAA AWS `noaa-gefs-pds` (`geavg`) | 00 UTC | 12, 24, 48, 72 |
| ECMWF IFS 0.25° | ECMWF open data (Google Cloud mirror `ecmwf-open-data`) | 00 UTC | 12, 24, 48, 72 |
| ECMWF AIFS single 0.25° | ECMWF open data (Google Cloud mirror `ecmwf-open-data`) | 00 UTC | 12, 24, 48, 72 |
| NAM 12 km | NOAA AWS `noaa-nam-pds` (`awphys`) | 00 UTC | 12, 24, 48, 72 |
| RAP 13 km | NOAA AWS `noaa-rap-pds` (`awp130pgrb`) | 21 UTC the day before (the latest extended run) | 15, 27, 51 (valid as 12, 24, 48) |
| HRRR 3 km | NOAA AWS `noaa-hrrr-bdp-pds` (`wrfprs`) | 00 UTC | 12, 24, 48 |

- **Not reachable, skipped:** DWD ICON and Environment Canada GDPS. Their public servers keep only the last day or so, and no public archive with run and lead structure covers 2025.
- **Fields:** temperature, humidity (RH for NCEP, q for ECMWF) and geopotential height on every level from 1000 to 500 hPa; 2 m temperature and humidity; surface pressure.
- **Point:** the nearest grid point to each station.
- **Levels:** IFS and AIFS open data have only 1000, 925, 850, 700, 600 and 500 hPa between 1000 and 500; GEFS has 1000, 925, 850, 700 and 500. Coarse levels are part of what is scored.

## Cases

- **Sites:** the four N-23 stations: NKX, OAK, LIX (Slidell) and MHX (Newport). IGRA2 soundings at 00 and 12 UTC.
- **Runs:** every second day from 2025-07-01 to 2025-12-31 (92 runs).
- **Training:** runs on 2025-07-01 to 2025-09-30. Used for bias correction and for choosing the best member.
- **Hold-out:** runs on 2025-10-01 to 2025-12-31.
- **Matching:** each member's value is matched to the sounding at its valid time. Sounding values on pressure levels use the N-23 rule (ln-p interpolation between levels at most 50 hPa apart).

## Skill variables (what matters to EO/IR)

1. Optical refractivity gradient (10 µm), surface to 925 hPa (N-units per km).
2. Inversion strength (K) in the lowest 3 km, by the N-23 rule; 0 when there is none.
3. Inversion base height (m above ground), only when both the member and the sounding have one.
4. Precipitable water, surface to 500 hPa (mm).
5. Temperature and 6. dew point at 925 hPa.
7. Temperature and 8. dew point at 850 hPa.

## Bias correction

- **Bias:** per member, per lead and per pressure level (plus 2 m), for T and Td: the mean of member − sounding over the **training** runs, pooled over the four sites.
- **Correction:** subtract the bias from the member's T and Td. Heights are not changed. Humidity is rebuilt from the corrected Td.

## Weights

- **Trailing window:** 30 days, fixed now. For a hold-out run issued on day D, use every case whose **valid time** is before D and within 30 days of D, pooled over the four sites, per lead, on bias-corrected errors.
- **Score:** S_m = mean over the 8 variables of MSE_mk / median_m(MSE_mk), the median taken over the members available at that lead.
- **Weight:** w_m ∝ 1 / S_m, normalised over the members available at that lead.
- **Too few cases:** if a member has fewer than 10 cases in the window, use its training-period S_m.
- **Not used:** regime and region weighting. Each site has only about 15 cases in a 30-day window, so the sites are pooled. That is stated as a limitation.

## Methods compared (hold-out)

- **(a)** The single best member per lead: lowest training-period S_m, bias-corrected.
- **(b)** The weighted, bias-corrected member set.
- **(c)** The equal-weight, bias-corrected member set.

The sets are point masses at the members' atmospheres, with no added residual noise. This simplification is stated now. It makes the sets narrower than intended, which can only hurt (b) and (c) on CRPS.

## Scores

**On sounding variables:**
- For each of the 8 variables: CRPS for (b) and (c), using the weighted-ensemble CRPS, Σ w_i |x_i − y| − ½ ΣΣ w_i w_j |x_i − x_j|. Absolute error for (a).
- Report the means, and the difference (b) − (a) with its 95% bootstrap interval.

**On the propagation outcome** (computed in `eoir-tda` from the exported member and sounding profiles; no code is copied):
- **Columns:** each profile becomes a land column (`column.build`, levels from the profile above the surface, the station elevation as orography). The same construction is used for the sounding and for every member. The surface wind is fixed at 3 m/s for all of them; it is shared, so it does not favour any method.
- **O1, primary:** LWIR (8–12 µm) gas slant transmittance from 1,500 m to the surface at 20 km slant range (libRadtran REPTRAN fine, as N-21).
- **O2:** the refractive surface-coverage horizon from 1,500 m at 10 µm (km), as N-21.
- **O3:** surface horizontal LWIR transmittance over 10 km, from the 2 m T and humidity (horizontal lookup table v3).
- **O4:** detection range (km) from 1,500 m in LWIR of an 8 m target with 0.5 K inherent contrast (**illustrative**). The sensor is the N-21 LWIR sensor, with τ on the N-25 slant nodes 2–40 km and no turbulence MTF.
  - Why this target: at N-25's 4–7 K CUBI contrast, the A1 ranges are sampling-limited and would tie.
- **Score:** CRPS for (b) and (c), absolute error for (a); "truth" is the sounding's outcome.

## Pass criterion (one, fixed now)

**(b) beats (a) on the O1 CRPS:** the mean over hold-out cases of CRPS_b − AE_a is below 0, and its 95% bootstrap interval excludes 0. The bootstrap uses 2,000 resamples of hold-out run dates; all four leads are pooled.

- Every other score is reported, per lead as well, with no pass or fail attached.
- The result is reported in `PROPOSAL_EVIDENCE.md` whichever way it goes.

## Changes after this point

- **2026-12-09, before the fetch (only one test file per member had been fetched; nothing scored):** IFS and AIFS are read from ECMWF's Google Cloud mirror of the same open-data files, because the AWS copy throttled to 1–4 minutes per file. The data are identical, and nothing else changed.
- **2026-12-09, before the outcome run (found in a two-case smoke test):** the O2 horizon search ran only to 60 km, so every profile returned the search limit. The search now runs to 300 km (geometric horizon from 1,500 m is about 160 km). O1, O3, O4 and the pass criterion are unchanged. The full record is in the eoir-tda `docs/LOG.md`.
