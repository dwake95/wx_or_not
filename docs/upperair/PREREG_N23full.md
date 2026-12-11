# N-23-full pre-registration: GNSS RO and NUCAPS added to the upper-air error statistics

Written 2026-12-11, **before any RO or NUCAPS profile is matched to GFS or scored.** At this point the raw data
has been downloaded and inspected only for file structure and QC fields. That is what the facts in §1 come from.
Spec: N-23 in `eoir-tda/docs/instructions/PHASE_N4_3d_inputs_performance_surfaces.md`; order: Tier 2 item 7
in `PROPOSAL_PRIORITY_instructions.md`.

N-23-min (radiosondes, `score_upperair.py`, export `upperair_v1`) is **not re-run or changed**. The new
sources use its definitions unless this file says otherwise:
- error = GFS forecast − observation;
- the 17 pressure levels 1000–300 hPa and the level bands;
- lead bins 0-6 / 7-24 / 25-48 / 49-72 / 73-120 h;
- statistics (bias, SD, p05/p50/p95, skew; MIN_N = 200);
- vertical error correlation by lead bin;
- the optical refractivity formula (λ = 10 µm), and the inversion definition (lowest 3 km, rise ≥ 0.5 K).

## 1. Data facts found while fetching (not results)

**GNSS RO** (`s3://gnss-ro-data`):
- **Product:** UCAR **wetPf2 NRT** level-2 retrievals (1D-Var), as reformatted by AWS: `contributed/v1.1/ucar/<mission>/atmosphericRetrieval/YYYY/MM/DD/`.
- **Locations:** the metadata catalogue `dynamo/v1.1/export_subsets/<mission>_<date>.json` lists each occultation with its reference location.
- **2025 profiles within 400 km of the five centres:**
  - centres: box 33.0/−118.5, NKX, OAK, LIX, MHX;
  - 14,772 listed, 12,247 present: COSMIC-2 7,339, PlanetiQ 4,195, Spire 487, PAZ 170, KOMPSAT-5 56;
  - the rest return 404. **UCAR archive gaps:** COSMIC-2 has no September 2025 and no 1–15 October 2025.
- **Not usable:** the per-level `quality` flag and `superRefractionAltitude` are fill values in every file checked. The file gives a single reference point, not the tangent-point track.
- **Lowest valid level:** median 750 m (10th percentile 100 m, 90th 2,250 m). RO often stops above the marine boundary layer.

**NUCAPS** (`s3://noaa-nesdis-n20-pds`, `-n21-pds`, `NUCAPS-EDR/`, v3r2):
- **Rolling archive:** on 2026-12-11 the buckets held 2026-09-11 onward only, so **no 2025 NUCAPS can be had from this source** (NOAA CLASS holds the long archive, by order).
- **What we have:** 2026-09-12 to 2026-12-10, NOAA-20 and NOAA-21. Sep 11 was already partly deleted. Granules were selected by orbit-predicted overpass, and every field of regard (FOR) within 500 km of a centre was kept.
- **Fields:** Quality_Flag (0 / 1 / 9 seen); Cloud_Top_Fraction (2 valid layers per FOR); 100-level Temperature and H2O_MR (kg/kg) on fixed pressures; Surface_Pressure.

## 2. Matching

**Model:** GFS 0.25° on regional boxes (`fetch_gfs_regions.py`: the same messages as N-23-min), bilinear in latitude and longitude. **No time interpolation:** an observation is matched to a (run, lead) only if |t_obs − valid time| ≤ 1.5 h. If more than one lead qualifies, each pair is kept, as N-23-min does for soundings.

**RO:**
- **Runs and leads:** the N-23-min runs (2025, 00 UTC every 5 days) and leads (0, 12, 24, 36, 48, 60, 72, 96, 120 h).
- **Location:** the profile's reference point. **Deviation from the N4 spec:** the tangent-point track is not in this product.
- **Levels:** pressure levels by ln-p interpolation between bracketing RO levels within 50 hPa (as N-23-min); only levels where the RO profile has valid T and p.

**NUCAPS:**
- **Runs and leads:** 00 UTC every 3 days from 2026-09-12. Leads valid at 06, 09, 18 and 21 UTC, to 117 h.
- **Location:** the FOR centre.
- **Levels:** ln-p interpolation from the 100 NUCAPS levels; levels with p > Surface_Pressure are dropped.

## 3. QC rules (fixed now)

**RO:**
- Drop values outside physical bounds: T outside 150–350 K, e < 0, p ≤ 0.
- **Probable-duct screen:** compute dN/dz from the file's radio refractivity over ≥ 100 m steps in the lowest 3 km. If any step has dN/dz < −100 N/km (about 0.64 × the critical −157 N/km), drop all levels at or below the top of the highest such step. The product's super-refraction field is empty, so this screen stands in for it. RO is biased low in N inside ducts.
- Also report the unscreened result as a **sensitivity** (not the primary).

**NUCAPS:**
- Quality_Flag = 0.
- **Clear sky:** total cloud fraction (sum of the valid Cloud_Top_Fraction layers) ≤ 0.10. On the one test day this kept ~40% of FORs.
- **Thinning:** primary, one FOR per site per overpass, namely the QC-passing FOR nearest the site centre, within 150 km. FORs in one overpass share retrieval errors, so keeping all would overstate the sample size. **Sensitivity:** all QC-passing FORs within 400 km.

## 4. Variables

**All sources:** temperature, dew point (RO from water-vapour pressure; NUCAPS from H2O_MR and p), optical refractivity (the N-23-min formula), inversion base height and strength (the N-23-min definition, on the observation's own levels).

**RO-only extra:** **radio refractivity N**. The model value uses Smith–Weintraub, N = 77.6 p/T + 3.73×10⁵ e/T² (p and e in hPa). It is the RO observable itself; the RO T and q are 1D-Var products.

**Limits, written beside the numbers:**
- **RO:** about 200–300 km horizontal averaging; biased low inside ducts; often no data in the lowest few hundred metres.
  - **T and q are not independent of a model.** The wetPf2 NRT 1D-Var uses a forecast background, and in NRT processing this is plausibly a GFS short-range forecast. This is *not confirmed from the files* and should be checked in the UCAR wetPf2 documentation. RO-vs-GFS T and q errors can therefore be too small.
  - Radio N is the primary RO result.
- **NUCAPS:** coarse vertical resolution (~1–2 km in the lower troposphere); weak in the marine boundary layer; clear-sky only, so the sample is biased to clear conditions; a different period (autumn 2026) from the radiosondes and RO (2025).
- **No source is "truth."** Each is reported separately.

## 5. Statistics and export

**Statistics:** as N-23-min, by source × level × lead bin. Pooled over sites (`coastal_upperair`) and per region (west, LIX, MHX). Vertical error correlation by source and lead bin.

**Export:** `input_error_stats_upperair_v2`, in CSV and JSON with a schema README. It holds the v1 radiosonde rows unchanged plus RO and NUCAPS rows with `source` = `gnss_ro` or `nucaps`, and the sensitivity variants flagged. Copied as files into `eoir-tda/data/input_error/`.

## 6. Hold-out tests (pass criteria fixed now)

**Rule as N-23-min:** the training 5–95% interval must cover 80–97% of hold-out errors in each band × lead bin × variable. Cells need ≥ 200 training and ≥ 50 test pairs, otherwise "too few". Every cell is reported.
- **RO:** train January–September 2025, test October–December 2025 (as N-23-min). COSMIC-2 has no September or early October, so the test set is mostly 16 October – December.
- **NUCAPS:** train 2026-09-12 to 2026-11-10, test 2026-11-11 to 2026-12-10. This is a deviation forced by the archive: no 2025 data.
- **Summary per source:** the share of evaluable cells that pass. A source with fewer than 70% of evaluable cells passing is reported as a **broad hold-out failure**, and Dean is told at once (standing instruction).

## 7. Expectations (stated now)

- **RO:** radio-N error SD grows downward into the boundary layer. RO reads low in ducts, so the radio-N error (GFS − RO) is positive at the lowest levels where ducting is frequent (west region). The duct screen reduces it. T and q errors are smaller than the radiosonde ones aloft (shared background, or simply good mid-tropospheric RO).
- **NUCAPS:** larger SDs than radiosondes below 850 hPa; the hold-out passes aloft more often than near the surface.

Whatever the outcome, it is reported. No QC rule, threshold or pass criterion changes after the results.

## Addendum 2026-12-11 (data count only; no rule changes)
The RO download finished after §1 was written. 13,129 profiles are present, 1,642 returned 404 (archive gaps) and 1 failed with a network error. The 12,247 in §1 was a mid-download count.
Smoke test of the code path (2026-12-11, 07:3x PST): RO only, the first 4 runs (148 matched profiles), level means and SDs printed to check the pipeline runs. **No QC rule, threshold, variable or pass criterion was changed after it.** Those 4 runs are part of the full training set.
