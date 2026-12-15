# Upper-air sites for N-23-min (rule fixed before any scoring)

**Written:** 2026-12-08, before any GFS-vs-sounding error was computed.

## Rule
1. **Candidates:** IGRA v2 stations (`igra2-station-list.txt`, NCEI) that meet all of:
   - in the contiguous US (24–49° N, 125–66° W)
   - still reporting (last year ≥ 2026)
   - within 25 km of the Natural Earth 1:10m **ocean** coastline (the same coastal rule as D-6)
2. **Completeness:** count 2025 soundings at 00 and 12 UTC (±1 h of nominal) that have at least 5 valid levels between the surface and 300 hPa. A candidate needs ≥ 500 of the 730 possible.
3. **Selection:** NKX (USM00072293, San Diego) always, plus one station per region, choosing the one with the most qualifying 2025 soundings (ties broken by distance to the coast):
   - **Pacific:** longitude < −115°, other than NKX
   - **Gulf of Mexico:** −98° < longitude < −81.5° and latitude < 31°
   - **Atlantic:** all others, east of −81.5°
4. If a region has no qualifying station, it is left out and reported. The rule is not relaxed.

Results, filled in by `scripts/upperair/select_sites.py`: see `SITES_selected.json` and the table below.

## Selected (2026-12-08)

| Region | IGRA id | Station | Lat, lon | Ocean coast (km) | 2025 soundings |
|---|---|---|---|---|---|
| NKX | USM00072293 | San Diego / Miramar | 32.83, −117.12 | 13.0 | 711 |
| Pacific | USM00072493 | Oakland | 37.74, −122.22 | 1.0 | 714 |
| Gulf | USM00072233 | Slidell, LA | 30.34, −89.83 | 9.5 | 728 |
| Atlantic | USM00072305 | Newport, NC | 34.78, −76.88 | 4.5 | 730 |

The full candidate list with counts is in `SITES_selected.json`.
