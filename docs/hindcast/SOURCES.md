# Hindcast data sources (Task D-1)

Status: **draft, 2026-12-04**. Dean's list of warehoused forecast archives has not
been received yet. Sources found by Dean will be added here as they arrive. Every
source below was opened or read from its documentation on 2026-12-04 unless it is
marked *unverified*.

## Summary: models with a long overlapping period

Done-criterion for D-1: three or more models with two or more overlapping years.
All five primary models below overlap from **2024-04-01 to present (32+ months)**.
GFS, HRRR, ECMWF IFS ENS and GEFS overlap from **2021-05-01 to present (5.5 years)**.

| Model (hindcast ID) | Source | Inits available | Runs/day | Leads | Grid | Gust? | Dew pt / RH | Precip type |
|---|---|---|---|---|---|---|---|---|
| GFS | dynamical.org `noaa-gfs-forecast` | 2021-05-01 → present | 4 | 0–120 h hourly, 123–384 h 3-hourly | 0.25° | only in `-virtual` store | RH (Td derived) | categorical rain/snow/FZRA/IP |
| HRRR | dynamical.org `noaa-hrrr-forecast-48-hour` | 2018-07-13 12Z → present | 4 (00/06/12/18Z) | 0–48 h hourly (0–36 h before 2020-12-02 12Z) | 3 km CONUS | yes | both | categorical |
| ECMWF IFS ENS (control member 0; ensemble mean also derivable) | dynamical.org `ecmwf-ifs-ens-forecast-15-day-0-25-degree` | 2020-10-15 → present | 1 (00Z only) | 0–144 h 3-hourly, 150–360 h 6-hourly | 0.25° | yes, but NaN for inits 2024-04-01 → 2024-11-12 | Td | categorical, NaN same window |
| ECMWF AIFS Single | dynamical.org `ecmwf-aifs-single-forecast` | 2024-04-01 → present | 4 | 0–360 h 6-hourly | 0.25° | no | Td | no |
| GEFS (ensemble mean of 31 members) | dynamical.org `noaa-gefs-forecast-35-day` | 2020-10-01 → present | 1 (00Z) | 0–840 h (3-hourly to 240 h) | 0.25° to 240 h | yes | RH | categorical |

Checked on 2026-12-04 by opening each store with `dynamical-catalog` 1.1.1:
- GFS: 8,177 inits, last 2026-12-05 00Z.
- HRRR: 12,267 inits.
- IFS ENS: 2,242 inits.
- AIFS: 3,913 inits.
- GEFS: 2,257 inits.

Cost check on 2026-12-04, from this machine: one variable at one point for one run takes 2.7–3.9 MB of network reads and about 0.08 s. The cost is per spatial chunk, not per site, so all sites inside one chunk come at no extra cost.

### Data-quality caveats from the providers
- **IFS ENS:** total cloud cover is NaN for inits 2024-04-01 → 2025-11-20.
- **HRRR:** the 10 m / 80 m wind components are grid-relative (x/y), not east/north. They must be rotated before computing direction. Speed is unaffected.
- **HRRR:** the visible-beam solar flux spikes near sunrise. Mask values above 1361 W m⁻².
- **GFS:** mask `geopotential_height_cloud_ceiling` above 19,000 m, and `percent_frozen_precipitation_surface` below −0.1.
- **All dynamical.org stores:** `data.dynamical.org` URLs stopped working on **2026-09-30**. Use `dynamical_catalog.open()`, which reads Icechunk via STAC.
  - Phase ER code that used `https://data.dynamical.org/...zarr` needs the same migration.

## Source details

### 1. dynamical.org (primary)
- **URL:** https://dynamical.org/catalog/ ; STAC: https://stac.dynamical.org/catalog.json
- **Access:** `pip install dynamical-catalog`, then `dynamical_catalog.open("<id>")`.
  - Anonymous, lazy reads of the Icechunk/Zarr v3 stores.
- **Models:** see the table above.
  - Also available, not used in the primary set: HRRR analysis (2014→), RTMA/URMA (2017→), GFS analysis (2021-05→), ECMWF AIFS ENS, RRFS, ECCC HRDPS, Google WeatherNext 2/3.
- **License:**
  - **CC BY 4.0** for NOAA data. Attribution: "NOAA GFS from dynamical.org" and similar for each model.
  - **CC BY 4.0 + ECMWF Terms of Use** for ECMWF data. ECMWF open data is CC BY 4.0, and commercial use is allowed with attribution.
- **Commercial use:** allowed under these terms, with attribution.

### 2. NOAA Open Data Dissemination on AWS (fallback and gap-fill)
- GFS: `s3://noaa-gfs-bdp-pds/` (GRIB2, 0.25°). The dynamical.org GFS virtual store reads from this bucket.
- HRRR: `s3://noaa-hrrr-bdp-pds/` (GRIB2, 3 km, from 2014-07).
- GEFS: `s3://noaa-gefs-pds/`.
- **Access:** anonymous S3, byte-range reads through the `.idx` files.
- **License:** NOAA open data, no restrictions on use.
- **Use:** only if a dynamical.org store has gaps, or for variables it lacks (for example, GFS gust if the virtual store is too slow).
- *Period start dates are from memory; verify before relying on them.*

### 3. NCEI model archives (not planned)
- NCEI holds GFS / NAM / RAP archives through its THREDDS / HAS ordering.
- Slower to access than AWS and not needed for the overlap requirement. Recorded only for completeness. *Not checked this session.*

### 4. Open-Meteo Historical Forecast and Previous Runs APIs (research only)
- **URLs:**
  - https://open-meteo.com/en/docs/historical-forecast-api
  - https://open-meteo.com/en/docs/previous-runs-api
- **Historical Forecast API:** the first hours of each run are stitched into one series. It has **no lead-time dimension**, so it is unsuitable for skill vs. lead time.
- **Previous Runs API:** fixed leads of 1–7 days.
  - Data starts 2024-01 for most models, GFS 2021-03, JMA 2018.
- **Models (Historical Forecast):** many, including GFS 2021-03-23, HRRR 2018-01-01, ECMWF IFS 0.25° 2024-02-03, AIFS 2025-02-20, ICON 2022-11-24, UKMO 2022-03-01, GEM 2022-11-23, JMA 2016-01-01.
- **License:** the page offers Non-Commercial / Commercial / Self-Hosted options, and **commercial use requires a paid plan**.
  - SBIR work is commercial in intent, so **not used for any reported number** unless Dean decides otherwise.
  - Could be used to add models (ICON, UKMO, GEM) if a commercial key is bought.

### 5. Observations
- **ASOS / METAR:**
  - Iowa Environmental Mesonet ASOS download service (https://mesonet.agron.iastate.edu/request/download.phtml): hourly and special reports, free and public.
  - Alternatives: dynamical.org "Global Airport Observations" GeoParquet; NCEI ISD / Global Hourly.
- **Transmission lines (site selection):**
  - HIFLD Open was taken offline **2025-08-26**.
  - Archived copy: ICPSR / DataLumos project 240591, DOI 10.3886/E240591V1 (shapefile / GeoJSON). Covers lines of 69–765 kV, current to about Jan 2025.
  - Public-domain US-government data.
- **Wind and PV plant locations:** EIA-860, 2025 early release (released 2026-06-09), plant file `2___Plant_Y2025.xlsx` (lat/lon), plus generator files for technology and capacity. Public domain.

## Model versions during the candidate period (each pair row carries one)

| Model | Version | Effective | Source |
|---|---|---|---|
| GFS | v16.2 | 2021-05-01 (start of store) | GFS v16.0 went in 2021-03-22 12Z (EMC implementations page) |
| GFS | v16.3.0 | **2022-11-29 12Z** | NWS SCN 22-104 |
| GFS | v17 | planned Oct 2026, then postponed; **date not confirmed** (PNS 26-29). Check the NCO changes page before final scoring. Until confirmed, treat all 2022-11-29 → present runs as v16.3. | NWS PNS 26-29 |
| HRRR | v3 | before 2020-12-02 12Z | |
| HRRR | v4 | **2020-12-02 12Z** (also when the 48 h forecasts begin) | dynamical.org notes; NWS |
| ECMWF IFS | 48r1 | 2023-06-27 *(from memory, unverified)* | |
| ECMWF IFS | 49r1 | **2024-11-12 06Z** | ECMWF Confluence |
| ECMWF IFS | 50r1 | **2026-05-12 06Z** | ECMWF news, 2026-05-12 |
| ECMWF AIFS Single | pre-operational (experimental) | 2024-04-01 → 2025-02-25 | |
| ECMWF AIFS Single | v1 | **2025-02-25 06Z** (v1.1 tried 2025-07-31, reverted 2025-08-01) | ECMWF Confluence |
| ECMWF AIFS Single | v2 | **2026-05-12 06Z** | ECMWF news |
| GEFS | v12.x | whole period; v13 date not confirmed | NWS SCNs |
| NAM | retired | **2026-11-03** (replaced by RRFS v1). Not used in the hindcast. | NWS SCN 26-47 / 26-48 |

## References
- https://dynamical.org/catalog/
- https://www.emc.ncep.noaa.gov/emc/pages/numerical_forecast_systems/gfs/implementations.php
- https://www.weather.gov/media/notification/pdf2/scn22-104_gfs.v16.3.0_aaa.pdf
- https://www.weather.gov/media/notification/pdf_2026/pns26-29_Updated_Science_for_GFSv17_aaa.pdf
- https://confluence.ecmwf.int/display/FCST/Implementation+of+IFS+Cycle+49r1
- https://www.ecmwf.int/en/about/media-centre/news/2026/ifs-cycle-50r1-aifsv2-live
- https://confluence.ecmwf.int/display/FCST/Implementation%20of%20AIFS%20Single%20v1
- https://www.weather.gov/media/notification/pdf_2026/scn26-048_Updated_RRFS_and_REFS_Implementation_aae.pdf
- https://www.datalumos.org/datalumos/project/240591/version/V1/view
- https://www.eia.gov/electricity/data/eia860/
- https://open-meteo.com/en/docs/historical-forecast-api
