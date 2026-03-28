# Weather Model Survey - US Coverage
*Last updated: 2026-03-27*

## ✅ TIER 1 — Already Collecting
| Model | Org | Type | Resolution | Update | Access |
|-------|-----|------|-----------|--------|--------|
| HRRR | NOAA/NCEP | Regional atmo | 3km | Hourly | NOMADS GRIB2 |
| GFS | NOAA/NCEP | Global atmo | 0.25° | 4x/day | NOMADS GRIB2 |
| NAM | NOAA/NCEP | Regional atmo | 12km | 4x/day | NOMADS GRIB2 |
| WW3 | NOAA/NCEP | Global wave | 0.5° | 4x/day | NOMADS GRIB2 |
| HYCOM | NOAA/NCDC | Global ocean | 0.08° | Daily | OPeNDAP |

---

## 🟡 TIER 2 — High Value, Buildable Now

### NOAA/NCEP Models (all on NOMADS, free)
| Model | Type | Notes |
|-------|------|-------|
| **RAP** (Rapid Refresh) | Regional atmo | 13km, hourly updates — fills gap between HRRR and GFS |
| **GEFS** (Global Ensemble) | Ensemble global | 31 members, 0.25°, uncertainty quantification |
| **NBM** (National Blend of Models) | Multi-model blend | NWS's official blended product — already incorporates many models |
| **HWRF** (Hurricane WRF) | TC-specific | Only active during hurricane season, very high res near storms |
| **HiResW** (Hi-Res Window) | Regional | Multiple cores (ARW, NMMB), covers CONUS at ~3km |
| **RTOFS** (Real-Time Ocean) | Ocean | 1/12° global, currents + SST, daily |
| **ESTOFS/STOFS** | Storm surge | Coastal flooding model, important for maritime ops |
| **CFS** (Climate Forecast System) | Seasonal | Monthly/seasonal outlooks, ENSO prediction |
| **AIGFS** | AI global | New Dec 2025 — GraphCast-based, deterministic |
| **AIGEFS** | AI ensemble | New Dec 2025 — 31-member GraphCast ensemble |

### European Centre (ECMWF)
| Model | Type | Access | Cost |
|-------|------|--------|------|
| **IFS** (Integrated Forecast System) | Global | ecmwf.int open data | Free (limited vars) |
| **ENS** (Ensemble) | 51-member global | ecmwf.int open data | Free (limited vars) |
| **AIFS** | AI global | Open data | Free |
Note: Full ECMWF data requires paid membership but open data tier has useful subset.

### UK Met Office
| Model | Type | Access |
|-------|------|--------|
| **Unified Model** (UM) | Global | open-meteo.com API (free) |

### Canadian Meteorological Centre
| Model | Type | Access |
|-------|------|--------|
| **GDPS** (Global Det. Prediction) | Global | MSC Datamart, free |
| **RDPS** (Regional Det.) | Regional | MSC Datamart, free |
| **HRDPS** (Hi-Res Det.) | Regional 2.5km | MSC Datamart, free |

---

## 🟠 TIER 3 — Accessible with Effort / Agreements

### SDG&E / Sempra Fire Weather WRF
- **Access**: WIFIRE Commons (wifire-data.sdsc.edu) + SDSC WRF portal
- **License**: SDG&E License required — likely approvable for research
- **Models**: SDG&E GFS 001, SDG&E GFS 002 WRF (ensemble)
- **Resolution**: Very high res for San Diego county
- **Variables**: Wind, humidity, Fire Potential Index, fuel moisture
- **Contact**: SDSC / Scripps Institution of Oceanography partnership
- **Value**: Extremely high for fire weather verification in Southern CA

### FNMOC / Navy Models
| Model | Notes | Access |
|-------|-------|--------|
| **NAVGEM** | Navy global, similar to GFS | Available via NCEP/NOMADS |
| **COAMPS** | Regional coupled ocean/atmo | UCSD CORDC API (coastal) |
| **Navy ESPC** | Fully coupled atmo+ocean+ice+wave | Coming operational 2025, likely via NCEP |
| **HYCOM (Navy)** | Higher res than NOAA HYCOM | Some products public via NCEP |

### Private WRF Operators
| Entity | Notes | Access |
|--------|-------|--------|
| **The Weather Company (IBM)** | Runs WRF for commercial clients | API (paid) |
| **Tomorrow.io** | Proprietary global model | API (paid, has free tier) |
| **Meteomatics** | European, global coverage | API (paid) |
| **DTN** | Agricultural/energy focus | Commercial |
| **StormGeo** | Partners with SDG&E | Commercial |

---

## 🔴 TIER 4 — Not Publicly Available

| Source | Reason |
|--------|--------|
| Air Force 557th WW / GALWEM | Military, national security — not public |
| NRL restricted models | Research only, no public data feeds |
| Private utility WRF (Xcel, SCE, etc.) | Internal use only |
| ECMWF full resolution | Requires paid national membership |

---

---

## 🌍 Foreign Government Models — All Global, All Valuable for US Verification

| Model | Country/Org | Resolution | Update | Access | Cost | Notes |
|-------|------------|-----------|--------|--------|------|-------|
| **ECMWF IFS** | EU (34 nations) | 9km (0.25° open) | 2x/day | ecmwf-opendata Python client, AWS/Azure/GCP | **FREE as of Oct 2025** — full catalogue open | Best global model, legendary for 5-10 day accuracy |
| **ECMWF AIFS** | EU | 0.25° | 2x/day | Same as IFS | FREE | AI-based, often beats IFS at longer leads |
| **ECMWF ENS** | EU | 0.25° | 2x/day | Same | FREE | 51-member ensemble |
| **DWD ICON-Global** | Germany | ~13km | 4x/day | DWD Open Data Server (no registration) | FREE | Archive on Hugging Face (Zarr) from Mar 2023 |
| **DWD ICON-EU** | Germany | ~7km | 4x/day | DWD Open Data Server | FREE | Europe focus but useful for Atlantic systems |
| **JMA GSM** | Japan | 0.25-0.5° | 4x/day (132hr) 2x/day (264hr) | JMA WIS portal, GRIB2 | FREE (license restrictions on some) | Strong typhoon/Pacific tracking |
| **BOM ACCESS-G** | Australia | ~25km | 4x/day | open-meteo.com API | FREE via open-meteo | Pacific weather systems affecting US West Coast |
| **Météo-France ARPEGE** | France | ~5-15km | 4x/day | open-meteo.com API | FREE via open-meteo | Global, strong European model |
| **KNMI Harmonie** | Netherlands | 2.5km | 8x/day | Open data | FREE | Regional Europe, useful for Atlantic storm development |
| **CMA GFS** | China | 25km | 4x/day | WMO TIGGE | FREE via TIGGE | Useful for Pacific systems |
| **NCMRWF** | India | 12km | 2x/day | TIGGE/WMO | FREE via TIGGE | Monsoon expertise, Indian Ocean |

### Key Insight: open-meteo.com
A free API that aggregates many of the above models with a consistent interface:
- ECMWF, DWD ICON, BOM ACCESS-G, Météo-France ARPEGE, JMA GSM, plus US models
- No API key needed for basic use
- Could serve as a fallback/aggregator for models we haven't built direct collectors for

### WMO TIGGE Archive
- TIGGE = THORPEX Interactive Grand Global Ensemble
- Contains ensemble output from: ECMWF, NCEP, UKMO, BOM, CMA, JMA, KMA, Météo-France, ECCC
- Free access via ECMWF data portal
- Massive resource for ensemble verification research

### AI Models (Global, Free)
| Model | Org | Access | Notes |
|-------|-----|--------|-------|
| **GraphCast** | Google DeepMind | GitHub/HuggingFace | Open source, can run locally |
| **Pangu-Weather** | Huawei | HuggingFace | 6-hourly global, very fast |
| **FourCastNet** | NVIDIA | GitHub | High res, fast inference |
| **Aurora** | Microsoft | GitHub | State of the art as of 2024 |
| **AIFS** | ECMWF | ecmwf-opendata | Operational, free |
| **AIGFS** | NOAA | NOMADS | Operational Dec 2025 |

These AI models are disrupting traditional NWP — verifying them against observations alongside GFS/HRRR is extremely valuable and no one has done it systematically at scale yet.

---

## Reanalysis Datasets (Historical Training Data)
These don't have forecast lead times but are invaluable for training:

| Dataset | Org | Period | Resolution | Access |
|---------|-----|--------|-----------|--------|
| **ERA5** | ECMWF | 1940-present | 0.25°, hourly | Copernicus CDS (free) |
| **CFSR** | NOAA | 1979-present | 0.5° | NOMADS (free) |
| **NARR** | NOAA | 1979-2019 | 32km | NOMADS (free) |
| **MERRA-2** | NASA | 1980-present | 0.5° | NASA GES DISC (free) |

ERA5 is the gold standard — 80+ years of hourly global data. Could be used to pre-train the ML model before real-time data accumulates.

---

## Recommended Build Order

### Phase 1 (Next sprint — all free, all NOMADS)
1. RAP collector (hourly updates, fills HRRR gaps at longer lead times)
2. GEFS collector (ensemble spread = uncertainty quantification)
3. NBM collector (already blended — good baseline to beat)
4. ECMWF open data (IFS, AIFS via ecmwf.int)
5. Canadian HRDPS (free, 2.5km — useful for Pacific Northwest region)

### Phase 2 (Agreement needed)
1. SDG&E WRF via WIFIRE Commons (apply for access)
2. NAVGEM via NCEP

### Phase 3 (ERA5 for ML pre-training)
1. Download ERA5 for all 5 regions (1979-present)
2. Use as historical training set for XGBoost / feature store

### Phase 4 (Paid APIs if commercial value justifies)
1. Tomorrow.io for proprietary model comparison
2. ECMWF full membership

---

## Feature Store Design (All-Variable ML)
For each observation at station X, time T:
- Pull ALL model variables within 50km, 1hr window
- At multiple lead times: T-1h, T-3h, T-6h, T-12h, T-24h, T-48h
- Include climate indices: ENSO phase, PDO, MJO, month, season
- Include synoptic context: active storm nearby? hurricane? heat dome?
- Target: which model was closest to observed value
- Let XGBoost discover which predictors matter
