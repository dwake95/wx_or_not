# Upper-air error log (N-23)

## 2026-12-08 PRE-REGISTRATION: N-23-min (proposal priority, Tier 1 item 5)
Fixed before any GFS-vs-sounding error was computed.
- **Sites:** the four in `SITES.md` (rule written first).
- **Forecasts:** GFS 0.25° (AWS `noaa-gfs-bdp-pds`), 00 UTC runs every 5 days from 2025-01-01 (73 runs).
  - Leads 0, 12, 24, 36, 48, 60, 72, 96 and 120 h, all valid at 00 or 12 UTC.
  - Lead bins as in D-6: 0–6 (0 h), 7–24 (12, 24), 25–48 (36, 48), 49–72 (60, 72), 73–120 (96, 120).
  - Each lead comes from the run that issued it, so no later data leaks in.
  - Point: the nearest grid point to each station.
  - Fields: TMP, RH and HGT on the 17 levels 1000–300 hPa; 2 m T and dew point; surface pressure and height.
- **Soundings:** IGRA v2, the nominal 00 or 12 UTC sounding.
  - Sonde T and Td (from dew-point depression, else RH) are interpolated in ln p to each GFS level.
  - A level is used only if the sonde has observations within 50 hPa above and below it, and only above both the model and the sonde surface pressure.
  - Surface level: GFS 2 m vs the sonde surface level.
- **Variables:** errors are forecast − sonde.
  - T and Td (K).
  - Optical refractivity N = (n − 1)·10⁶ at 10 µm, from T, q and p with the Frederickson et al. (2000) / Andreas (1988) formula. It is implemented here independently, the same physics as `eoir-tda`'s surface layer.
  - Inversion base height (m MSL) and strength (K) in the lowest 3 km above ground. Definition: the lowest run of consecutive levels in which T rises with height by ≥ 0.5 K in total; base = bottom of the run, strength = T(top) − T(base). Model: its pressure levels plus 2 m. Sonde: all its levels. Errors are computed only when both have an inversion; a hit/miss table (both / sonde only / model only / neither) is also reported.
- **Statistics:** by variable × level (or band) × lead bin, for the four sites pooled (site type `coastal_upperair`) and per station.
  - Fields: n, bias, std, p05, p50, p95, skew.
  - Vertical error correlation between pressure levels for T, Td and N, by lead bin (pooled; pairs with n ≥ 200).
  - MIN_N = 200, as in D-6.
- **Hold-out:** train on runs initialised Jan–Sep 2025, test on Oct–Dec 2025.
  - Pass if the training [p05, p95] interval covers 80–97% of hold-out errors.
  - Reported for every cell, by level band (surface; 1000–925; 900–700; 650–500; 450–300 hPa) × lead bin × variable.
  - "Fails broadly" means fewer than half the cells pass. In that case tell Dean.
- **Limits stated beside the numbers:** radiosondes are point profiles over land near the coast (NKX is 13 km inland); GFS levels are about 25–50 hPa apart, so it cannot resolve thin inversions; the sonde is not "truth" (instrument and representativeness error).
- **Export:** `exports/input_error/input_error_stats_upperair_v1.{json,csv}` and a README, copied to `eoir-tda/data/input_error/`.

## 2026-12-08 N-23-min result
- Fetch: 657 GFS files, 0 failures. Matched values: 48,117.
- Parser bug fixed before reporting: IGRA's −8888 (removed by QC) code was let through by `< -8888`. Now `<= -8888`.
- **Hold-out: 80/83 cells pass.** The 3 failures are all at the surface level (T 25–48 h 0.797, N 25–48 h 0.748, Td 49–72 h 0.771). Not broad.
- **Inversions:** GFS misses 31–37% of sonde inversions. When both have one, the base is 99–202 m low (std 516–630 m) and the strength 0.4–1.6 K weak.
- Details in `RESULTS.md`.

## 2026-12-08 Correction: inversion-miss percentage
- The result entry above and `RESULTS.md` said "GFS misses 31–37% of sonde inversions". That range matches neither denominator.
- **Correct values, from `meta.inversion_cases` in the export** (no data or code changed):
  - share of sonde-detected inversions that GFS misses, sonde-only ÷ (sonde-only + both): **33–41%** by lead bin;
  - share of all soundings with a sonde-only inversion: 30–34%.
- `RESULTS.md` is corrected.

## 2026-12-09 N-29 sounding-level results (hold-out Oct–Dec 2025)
- **Fetch:** 7 members × 92 run days, 0 failures. GFS, GEFS mean, IFS, AIFS and NAM have 368 files each; RAP and HRRR (no 72 h) have 276 each. In total 9,464 member-cases against 1,096 soundings.
- **Best single member** on training (method a): IFS at 12 and 24 h, AIFS at 48 and 72 h.
- **(b) weighted minus (a) best member:** the CRPS is lower for all 8 variables, with every 95% bootstrap CI (by run date) below 0. For example: N gradient sfc–925 −0.89 [−0.97, −0.80]; inversion base −33 m [−44, −21]; Td850 −0.91 K [−1.10, −0.74].
- **(b) weighted minus (c) equal weights:** smaller differences.
  - Better on 5 variables (N gradient, pwat, T925, Td925, T850).
  - Not distinguishable on inversion base and Td850 (the CI includes 0).
  - **Worse on inversion strength:** +0.023 K [+0.014, +0.032].
- **Caveat on (b) vs (a):** a point-mass set scored by CRPS can beat a single forecast scored by absolute error just by spreading. So (b − c) is the fairer test of the weighting itself; it is reported alongside.
- **The pre-registered pass criterion** is on the outcome O1 (slant τ), not on these variables. It is computed next in eoir-tda (`run_n29_outcomes.py`).
- Member details: `MEMBERS.md`. Exports: `exports/upperair/n29_v1/`.
