# Hindcast sites (Task D-2)

Selected **2026-12-04, before any forecast was scored**, by `scripts/hindcast/select_sites.py`
(generated file; edit the script, not this page). Output: `data/hindcast/sites.csv`.

## Selection rule

**Topic 14 (line ratings): 4 sites per region, 20 total.**
- **Candidates:** IEM ASOS-network stations inside the region bounds (`src/config/regions.py`),
  with archive start ≤ 2024-01-01, that pass the completeness test below.
- **Line layer:** HIFLD Electric Power Transmission Lines (ArcGIS layer
  `services1.arcgis.com/Hp6G80Pky0om7QvQ/.../Electric_Power_Transmission_Lines`, last edited 2023-09),
  voltage ≥ 230 kV.
  - Lines with STATUS INACTIVE / UNDER CONSTRUCTION / PROPOSED are dropped.
  - "NOT AVAILABLE" (unknown; 96% of Colorado lines, 81% of Pacific NW lines) is kept.
  - A first run that kept only "IN SERVICE" lines left Colorado with no candidates within 5 km.
    That filter was changed before any data was scored.
- **Selection:** ascending distance to the nearest line; must be ≤ 5 km;
  at least 75 km between kept sites in the same region.

**Topic 5 (wind/PV): up to 1 wind + 1 PV site per region.**
- **Plants:** EIA-860 2025 (final, released 2026-09) operable generators.
  - Technology "Onshore Wind Turbine" or "Solar Photovoltaic", summed per plant, ≥ 100 MW.
- **Selection:** plants in descending capacity order; take the first whose nearest passing ASOS
  station is ≤ 30 km away and not already used for Topic 5 in that region.
- A region with no qualifying plant is left empty.

**Completeness:**
- A station with < 90% of expected hourly reports carrying a temperature
  (2024-04-01 → 2026-11-30, counted before QC, `scripts/hindcast/fetch_obs.py`) is excluded.
- The rule is then re-applied, which promotes the next-ranked station.
- This repeats until every selected station passes.

## Topic 14 sites (20)
| region | station | name | lat | lon | line_km |
|---|---|---|---|---|---|
| southern_ca | SAN | SAN DIEGO/LINDBERG | 32.7339 | -117.1845 | 0.38 |
| southern_ca | HII | Lake Havasu City | 34.5711 | -114.3583 | 0.4 |
| southern_ca | SMO | SANTA MONICA MUNI | 34.021 | -118.4471 | 0.83 |
| southern_ca | BVU | Boulder City | 35.9475 | -114.8611 | 0.93 |
| colorado | RIL | RIFLE/GARFIELD RGNL | 39.5263 | -107.7269 | 0.59 |
| colorado | MNH | MONUMENT/ELBERT (CDOT) | 39.2231 | -104.6422 | 1.14 |
| colorado | LXV | LEADVILLE/LAKE CO. | 39.2281 | -106.3161 | 1.34 |
| colorado | FEW | Cheyenne FEW | 41.1333 | -104.8672 | 1.48 |
| great_lakes | PWK | PALWAUKEE | 42.1208 | -87.9047 | 1.19 |
| great_lakes | OLZ | OELWEIN | 42.6831 | -91.976 | 1.34 |
| great_lakes | MWC | MILWAUKEE/LAWREN | 43.1104 | -88.0344 | 1.6 |
| great_lakes | CMI | Champaign - Willard | 40.0324 | -88.2755 | 1.66 |
| gulf_coast | PQL | PASCAGOULA | 30.4636 | -88.5319 | 0.82 |
| gulf_coast | BTR | BATON ROUGE/RYAN | 30.5372 | -91.1469 | 0.99 |
| gulf_coast | GZH | EVERGREEN | 31.4158 | -87.0441 | 1.11 |
| gulf_coast | EDC | Austin | 30.3926 | -97.5621 | 1.44 |
| pacific_nw | SMP | Stampede Pass | 47.2767 | -121.3372 | 0.08 |
| pacific_nw | SFF | SPOKANE/FELTS FIELD | 47.6828 | -117.3226 | 0.67 |
| pacific_nw | TTD | Portland - Troutdale | 45.551 | -122.4098 | 0.88 |
| pacific_nw | BFI | SEATTLE/BOEING FLD | 47.53 | -122.3 | 1.17 |

## Topic 5 sites (9)
| topic | region | station | name | plant | plant_mw | plant_km |
|---|---|---|---|---|---|---|
| T5_wind | southern_ca | TSP | Tehachapi | Manzana Wind LLC | 189.0 | 22.3 |
| T5_pv | southern_ca | EDW | EDWARDS AFB | Bellefield Solar and Energy Storage Farm | 500.0 | 25.5 |
| T5_wind | colorado | FEW | Cheyenne FEW | Roundhouse Wind Energy Project | 226.0 | 20.6 |
| T5_pv | colorado | PUB | PUEBLO MEMORIAL(AW) | Neptune Energy Center Hybrid | 325.0 | 8.6 |
| T5_wind | great_lakes | MOP | MOUNT PLEASANT | Isabella Wind Park | 383.5 | 8.1 |
| T5_pv | great_lakes | VPZ | VALPARAISO | Dunns Bridge II Solar | 435.0 | 26.3 |
| T5_wind | gulf_coast | LXY | Mexia Limestone | Limestone Wind Project | 299.2 | 25.8 |
| T5_pv | gulf_coast | TME | Houston Exec | Parliament Solar | 480.0 | 19.8 |
| T5_wind | pacific_nw | ELN | ELLENSBURG/BOWERS | Wild Horse | 272.6 | 24.6 |

## Selection notes
- southern_ca: 87 ASOS candidates, 460 line features >= 230 kV, 4 T14 sites kept
- colorado: 80 ASOS candidates, 386 line features >= 230 kV, 4 T14 sites kept
- great_lakes: 288 ASOS candidates, 956 line features >= 230 kV, 4 T14 sites kept
- gulf_coast: 206 ASOS candidates, 705 line features >= 230 kV, 4 T14 sites kept
- pacific_nw: 93 ASOS candidates, 731 line features >= 230 kV, 4 T14 sites kept
- pacific_nw: no pv plant >= 100 MW with ASOS <= 30 km

## Stations excluded by the completeness test (replaced by re-applying the rule)
- 7N0: 0.000 of expected hourly reports with a temperature
- 9L2: 0.821 of expected hourly reports with a temperature
- 9S9: 0.881 of expected hourly reports with a temperature
- ABH: 0.502 of expected hourly reports with a temperature
- ARL: 0.002 of expected hourly reports with a temperature
- ARM: 0.874 of expected hourly reports with a temperature
- AUD: 0.000 of expected hourly reports with a temperature
- BEA: 0.879 of expected hourly reports with a temperature
- BIT: 0.000 of expected hourly reports with a temperature
- BRX: 0.002 of expected hourly reports with a temperature
- CMS: 0.000 of expected hourly reports with a temperature
- CNW: 0.671 of expected hourly reports with a temperature
- DKR: 0.784 of expected hourly reports with a temperature
- DNV: 0.842 of expected hourly reports with a temperature
- EHY: 0.559 of expected hourly reports with a temperature
- GUN: 0.000 of expected hourly reports with a temperature
- MEH: 0.637 of expected hourly reports with a temperature
- MHV: 0.880 of expected hourly reports with a temperature
- OLG: 0.887 of expected hourly reports with a temperature
- PUM: 0.000 of expected hourly reports with a temperature
