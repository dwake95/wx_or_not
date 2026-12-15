# N-23-min results: GFS upper-air error against radiosondes (2025)

Script `scripts/upperair/score_upperair.py`; design pre-registered in `LOG.md`; sites chosen by the rule in `SITES.md`.
- **Data:** 73 GFS 0.25° runs × 9 leads (657 files, 0 fetch failures) at NKX, OAK, LIX and MHX; 48,117 matched values.
- **Export:** `exports/input_error/input_error_stats_upperair_v1.{json,csv}`.
- **Hold-out table:** `holdout_upperair_v1.csv`.

## What the numbers are, and are not

- **Errors are GFS minus sonde.** The sonde is not truth: it carries instrument and representativeness error.
- **Sites:** four coastal land stations; NKX is 13 km inland. They are not open-ocean profiles.
- **Vertical resolution:** GFS pressure levels are 25–50 hPa apart (about 250–500 m), so GFS cannot resolve thin inversions. Part of the inversion "error" is resolution, not forecast skill.
- **Humidity:** dew point aloft comes from GFS RH (the model's own ice/water convention) through Magnus over water. Dew-point statistics in dry upper air (above about 500 hPa) are dominated by the sonde's low-humidity limits, and should not be used for EO/IR paths.

## Error standard deviation (pooled, four sites)

| Level | T, 0–6 h | T, 73–120 h | Td, 0–6 h | Td, 73–120 h | N_opt, 0–6 h | N_opt, 73–120 h |
|---|---|---|---|---|---|---|
| surface (2 m) | 1.99 K | 2.97 K | 2.38 K | 3.07 K | 2.06 | 3.14 |
| 975 hPa | 1.33 K | 2.76 K | 2.70 K | 3.51 K | 1.14 | 2.46 |
| 925 hPa | 1.14 K | 2.28 K | 4.55 K | 6.38 K | 0.91 | 1.94 |
| 850 hPa | 0.91 K | 1.85 K | 5.79 K | 9.13 K | 0.72 | 1.48 |
| 700 hPa | 0.67 K | 1.69 K | 4.73 K | 10.69 K | 0.46 | 1.18 |
| 500 hPa | 0.53 K | 1.52 K | 5.21 K | 10.55 K | 0.30 | 0.87 |
| 300 hPa | 0.65 K | 1.67 K | 4.23 K | 7.71 K | 0.28 | 0.71 |

N_opt is optical refractivity at 10 µm, (n − 1) × 10⁶.

## Bias (GFS − sonde), 7–24 h

| Level | T | Td | N_opt |
|---|---|---|---|
| surface | +0.38 K | −1.12 K | −0.96 |
| 925 hPa | −0.45 K | +0.44 K | +0.39 |
| 850 hPa | −0.32 K | +0.82 K | +0.26 |
| 700 hPa | −0.23 K | +0.47 K | +0.17 |

- **Low levels:** GFS is cool and moist at 925–850 hPa. That is the layer just above the coastal marine boundary layer, consistent with a too-weak inversion.

## Boundary-layer inversion (lowest 3 km)

| Lead bin | Both | Sonde only | Model only | Neither | Base-height error, bias / std | Strength error, bias / std |
|---|---|---|---|---|---|---|
| 0–6 h | 145 | 89 | 10 | 43 | too few for statistics (n < 200) | — |
| 7–24 h | 345 | 171 | 7 | 53 | −109 m / 536 m | −1.12 K / 3.26 K |
| 25–48 h | 324 | 195 | 15 | 45 | −99 m / 517 m | −1.32 K / 3.46 K |
| 49–72 h | 324 | 194 | 13 | 40 | −111 m / 516 m | −1.55 K / 3.11 K |
| 73–120 h | 278 | 194 | 24 | 75 | −202 m / 630 m | −0.37 K / 2.90 K |

- **GFS misses 33–41% of the inversions the sondes show**, by lead bin (sonde-only ÷ (sonde-only + both); 38%, 33%, 38%, 38% and 41% for the five bins). Measured against all soundings, 30–34% have an inversion in the sonde that GFS lacks.
- **Where both have one, GFS's is lower and weaker.**
- This is the main upper-air finding for airborne EO/IR paths: the layer that bends and traps rays is the one the model gets least right.

## Vertical error correlation

Temperature-error correlation at 25–48 h, between 925 hPa and other levels:
- 950 hPa: 0.56
- 850 hPa: 0.23
- 700 hPa: 0.06
- surface: −0.03

Errors decorrelate within about 100 hPa. The full matrices, by variable and lead bin, are in the export (`correlations`) and are used by the Monte Carlo to draw whole-profile errors.

## Hold-out (train Jan–Sep, test Oct–Dec; pass if coverage is 80–97%)

**80 of 83 testable cells pass. This is not a broad failure.** The 3 failures are all at the surface level:
- 25–48 h T: 0.797
- 25–48 h N_opt: 0.748
- 49–72 h Td: 0.771

In each, the Oct–Dec spread is larger than the training spread. 2 inversion cells (0–6 h) have too few cases to test.

## Bug found and fixed before these numbers

IGRA marks values removed by its QC as −8888. The first parser kept exactly −8888 (it filtered `< -8888`). That produced T = −888.8 °C at two Oakland soundings and an error std of about 60 K at 1000 hPa. The filter now excludes both IGRA missing codes (−8888 and −9999), as the pre-registration intended (QC: missing codes only).
