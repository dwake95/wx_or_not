# N-23-full results: GNSS RO and NUCAPS upper-air input-error statistics (2026-12-11)

Pre-registration: `docs/upperair/PREREG_N23full.md` (rules, expectations and the smoke-test addendum committed before the full run). Script: `scripts/upperair/score_upperair_full.py`. Export: `exports/input_error/input_error_stats_upperair_v2.{json,csv}` (radiosonde v1 rows carried unchanged; RO and NUCAPS added with a `variant` column). Hold-out cells: `docs/upperair/holdout_upperair_v2.csv`.

## Data scored

| Source | Period | Matched profiles | Notes |
|---|---|---|---|
| GNSS RO (UCAR wetPf2 1D-Var) | 2025, N-23-min runs (every 5 days), leads 0–120 h | 1,816 (of 13,129 fetched; ±1.5 h of a valid time) | COSMIC-2 missing in UCAR for Sep and 1–15 Oct 2025; 1,642 profile files returned 404 |
| NUCAPS (NOAA-20, NOAA-21) | 12 Sep – 10 Dec 2026 (rolling AWS archive; no 2025) | 1,167 primary (nearest good clear FOR per site per overpass); 43,403 all FORs within 400 km | QF = 0, cloud ≤ 0.10 |

**Caveats, as pre-registered:** RO temperature and humidity come from a 1D-Var retrieval whose background may share information with GFS, so radio refractivity is the primary RO variable. NUCAPS covers a different period from RO and the radiosondes (autumn 2026, not 2025).

## Hold-out (train early, test late; 5–95% interval must cover 80–97%)

| Source / variant | Evaluable cells | Pass | Pass share | Broad failure (< 70%) |
|---|---|---|---|---|
| RO, primary (duct screen) | 76 | 74 | 0.97 | no |
| RO, no duct screen | 80 | 77 | 0.96 | no |
| NUCAPS, primary | 48 | 48 | 1.00 | no |
| NUCAPS, all FORs | 68 | 64 | 0.94 | no |

**No broad failure.** All nine failing cells have coverage 0.72–0.80, just below 0.80:
- **RO, 1000–925 hPa, 73–120 h** (temperature and optical N; both variants), plus dew point at 0–6 h without the duct screen.
  - The test-period bias has the opposite sign to the training bias (T −0.34 → +0.94 K; optical N +0.31 → −0.94).
  - This is a seasonal shift: training is Jan–Sep, testing Oct–Dec.
- **NUCAPS all FORs, 1000–925 hPa, 0–6 h** (T and optical N).
  - The test bias is −1.1 K against −0.3 K in training: late Nov–Dec against Sep–Nov.
- **NUCAPS all FORs, 450–300 hPa optical N** (0–6 h, 49–72 h): coverage 0.797.

**Not evaluable ("too few": fewer than 50 test pairs).**
- Inversion base height and strength, for RO (both variants) and NUCAPS primary, at every lead bin. Only NUCAPS all-FORs has enough inversion cases (4 of 5 cells pass).
- NUCAPS primary at 0–6 h, at every level.
- **For the EO/IR use this is the main gap:** inversion errors from these two sources are reported but not hold-out-tested.

## Statistics (pooled sites, lead 7–24 h, n-weighted SD of GFS − observation)

| Level | T: radiosonde / RO / NUCAPS (K) | Td: radiosonde / RO / NUCAPS (K) | Radio N, RO: SD / bias (N units) |
|---|---|---|---|
| 300 hPa | 0.32 / 0.59 / 0.75 | 2.27 / 3.91 / 3.09 | 0.34 / +0.19 |
| 500 hPa | 0.36 / 0.66 / 0.70 | 3.21 / 4.89 / 4.12 | 1.33 / +0.40 |
| 700 hPa | 0.42 / 0.76 / 1.01 | 2.89 / 4.34 / 6.20 | 2.83 / +0.48 |
| 850 hPa | 0.50 / 0.64 / 1.48 | 2.87 / 2.26 / 4.74 | 3.35 / +0.94 |
| 925 hPa | 0.65 / 0.98 / 1.72 | 1.95 / 1.66 / 3.58 | 3.77 / +1.74 |

Full tables by level, lead bin and region are in the export; the run log printout is the source for the RO and NUCAPS bias tables.

## Expectations (stated in the pre-registration) against results

- **RO radio-N error SD grows downward into the boundary layer: as expected.** It rises from 0.34 N at 300 hPa to 3.8 N at 925 hPa (7–24 h), and to 7.8–12.1 N at 900–925 hPa beyond 24 h.
- **GFS − RO radio N is positive at the lowest levels: as expected** (+0.9 to +1.9 N at 850–925 hPa at 7–24 h; +0.7 to +3.5 N at 850–925 hPa across the lead bins beyond 24 h).
- **The duct screen reduces it: only slightly.** It removes about 1% of pairs, and the 925 hPa bias goes from +1.86 to +1.74 N. The screen (dN/dz < −100 N/km in the lowest 3 km) flags few levels in the matched set.
- **RO T and q errors smaller than radiosonde aloft: not as expected.**
  - The GFS − RO SD is larger than the GFS − radiosonde SD at every level: T 0.59–0.98 against 0.32–0.65 K; Td aloft 3.9–4.9 against 2.3–3.2 K.
  - Possible reasons, not tested: RO's 200–300 km horizontal footprint and 400 km site radius, and the ±1.5 h match window.
- **NUCAPS SD larger than radiosonde below 850 hPa: as expected.** At 850–925 hPa: T 1.5–1.7 against 0.5–0.65 K; Td 3.6–4.7 against 2.0–2.9 K.
- **NUCAPS hold-out passes aloft more often than near the surface: partly.**
  - All FORs: 1000–925 hPa 87%; 900–700 and 650–500 hPa 100%; 450–300 hPa 87%.
  - Primary: 100% wherever evaluable.

## Use downstream

The v2 export is copied to `eoir-tda/data/input_error/` as a file (no code shared). The radiosonde rows are unchanged from v1. RO and NUCAPS rows are **demonstrated** input-error statistics with the caveats above. They are not substitutes for radiosonde statistics near the surface.
