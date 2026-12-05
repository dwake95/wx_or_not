# Hindcast sites (Task D-2)

Selected **2026-12-04, before any forecast was scored**, by `scripts/hindcast/select_sites.py`.
The output is `data/hindcast/sites.csv`. The rule lives in the script docstring and is repeated here.

## Selection rule

**Topic 14 (line ratings): 4 sites per region, 20 total.**
- **Candidates:** IEM ASOS-network stations inside the region bounds (`src/config/regions.py`),
  with archive start ≤ 2024-01-01.
- **Line layer:** HIFLD Electric Power Transmission Lines (ArcGIS layer
  `services1.arcgis.com/Hp6G80Pky0om7QvQ/.../Electric_Power_Transmission_Lines`, last edited 2023-09),
  voltage ≥ 230 kV.
  - Lines with STATUS INACTIVE / UNDER CONSTRUCTION / PROPOSED are dropped.
  - "NOT AVAILABLE" (status unknown; 96% of Colorado lines and 81% of Pacific NW lines) is kept.
  - A first run that kept only "IN SERVICE" lines left Colorado with no candidates within 5 km.
    That filter was changed before any data was scored.
- **Selection:** ascending distance to the nearest line; must be ≤ 5 km; at least 75 km between
  kept sites in the same region.

**Topic 5 (wind/PV): up to 1 wind + 1 PV site per region.**
- **Plants:** EIA-860 2025 (final, released 2026-09) operable generators.
  - Technology "Onshore Wind Turbine" or "Solar Photovoltaic", summed per plant, ≥ 100 MW.
- **Selection:** plants in descending capacity order; take the first whose nearest candidate ASOS
  station is ≤ 30 km away and not already used for Topic 5 in that region.
- A region with no qualifying plant is left empty.
  - **Pacific NW has no PV site** (no ≥ 100 MW PV plant within 30 km of an ASOS station).

**Data completeness:**
- A station with < 90% of expected hourly routine reports over 2024-03-25 → 2026-11-30 is replaced
  by the next station in rank order under the same rule.
- Every replacement is logged below.

## Topic 14 sites (20)
| region | station | name | lat | lon | line_km |
|---|---|---|---|---|---|
| southern_ca | SAN | SAN DIEGO/LINDBERG | 32.7339 | -117.1845 | 0.38 |
| southern_ca | HII | Lake Havasu City | 34.5711 | -114.3583 | 0.4 |
| southern_ca | SMO | SANTA MONICA MUNI | 34.021 | -118.4471 | 0.83 |
| southern_ca | BVU | Boulder City | 35.9475 | -114.8611 | 0.93 |
| colorado | ARL | Arlington | 41.71 | -106.21 | 0.46 |
| colorado | RIL | RIFLE/GARFIELD RGNL | 39.5263 | -107.7269 | 0.59 |
| colorado | CMS | CEMETERY SEPARA | 41.5333 | -109.4667 | 0.75 |
| colorado | BRX | BORDEAUX | 41.9333 | -104.95 | 0.79 |
| great_lakes | OLG | Solon Springs | 46.3174 | -91.8159 | 0.66 |
| great_lakes | PWK | PALWAUKEE | 42.1208 | -87.9047 | 1.19 |
| great_lakes | OLZ | OELWEIN | 42.6831 | -91.976 | 1.34 |
| great_lakes | MWC | MILWAUKEE/LAWREN | 43.1104 | -88.0344 | 1.6 |
| gulf_coast | 7N0 | New Orleans Downtown | 29.9527 | -90.0827 | 0.27 |
| gulf_coast | DKR | Crocket | 31.307 | -95.4038 | 0.8 |
| gulf_coast | PQL | PASCAGOULA | 30.4636 | -88.5319 | 0.82 |
| gulf_coast | BTR | BATON ROUGE/RYAN | 30.5372 | -91.1469 | 0.99 |
| pacific_nw | SMP | Stampede Pass | 47.2767 | -121.3372 | 0.08 |
| pacific_nw | MEH | Meacham | 45.5114 | -118.4247 | 0.45 |
| pacific_nw | SFF | SPOKANE/FELTS FIELD | 47.6828 | -117.3226 | 0.67 |
| pacific_nw | TTD | Portland - Troutdale | 45.551 | -122.4098 | 0.88 |

## Topic 5 sites (9)
| topic | region | station | name | plant | plant_mw | plant_km |
|---|---|---|---|---|---|---|
| T5_wind | southern_ca | TSP | Tehachapi | Manzana Wind LLC | 189.0 | 22.3 |
| T5_pv | southern_ca | MHV | MOJAVE | Bellefield Solar and Energy Storage Farm | 500.0 | 5.9 |
| T5_wind | colorado | ARL | Arlington | Rock Creek Wind | 590.0 | 17.9 |
| T5_pv | colorado | PUB | PUEBLO MEMORIAL(AW) | Neptune Energy Center Hybrid | 325.0 | 8.6 |
| T5_wind | great_lakes | DNV | DANVILLE | Jordan Creek Wind Farm, LLC | 398.6 | 26.2 |
| T5_pv | great_lakes | VPZ | VALPARAISO | Dunns Bridge II Solar | 435.0 | 26.3 |
| T5_wind | gulf_coast | BEA | Beeville | Karankawa Wind LLC | 307.1 | 21.5 |
| T5_pv | gulf_coast | ARM | WHARTON REGIONAL ARPT | Aktina Solar | 500.0 | 18.9 |
| T5_wind | pacific_nw | 9S9 | Lexington | Horseshoe Bend Wind LLC | 290.0 | 28.8 |

Notes:
- ARL (Arlington, WY) is both a Topic 14 site and the Colorado-region wind site.
- The "Colorado" region box (37–42 °N, 110–104 °W) reaches into southern Wyoming, so three of its
  Topic 14 sites are in Wyoming.

## Replacements after the completeness check
(none yet)
