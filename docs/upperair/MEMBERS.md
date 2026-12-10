# N-29 ensemble members: what each provides

Pre-registration: `PREREG_N29.md`. Fetcher: `scripts/upperair/fetch_members.py`. Machine-readable summary: `exports/upperair/n29_v1/members.json`.

Every member is read from public archives by byte-range GRIB requests (`.idx` for NCEP, `.index` JSON for ECMWF). Only the nearest grid point to each sounding site is kept.

| Member | Source (public) | Grid | Pressure levels kept (1000–500 hPa) | Leads used (h) | Files available after the run, median (h)¹ | Licence |
|---|---|---|---|---|---|---|
| GFS | NOAA S3 `noaa-gfs-bdp-pds`, `pgrb2.0p25` | 0.25° | 13 | 12, 24, 48, 72 | 3.9 | NOAA, public domain |
| GEFS mean | NOAA S3 `noaa-gefs-pds`, `geavg pgrb2a.0p50` | 0.5° | 5 (1000, 925, 850, 700, 500) | 12, 24, 48, 72 | 3.9 | NOAA, public domain |
| NAM | NOAA S3 `noaa-nam-pds`, `awphys` | 12 km | 21 (every 25 hPa) | 12, 24, 48, 72 | 2.0 | NOAA, public domain |
| RAP | NOAA S3 `noaa-rap-pds`, `awp130pgrb`, 21 UTC run of the day before² | 13 km | 21 | 12, 24, 48 | 1.0 | NOAA, public domain |
| HRRR | NOAA S3 `noaa-hrrr-bdp-pds`, `wrfprs` (CONUS) | 3 km | 21 | 12, 24, 48 | 1.3 | NOAA, public domain |
| IFS | ECMWF open data (GCS mirror `ecmwf-open-data`), `ifs/0p25/oper` | 0.25° | 6 | 12, 24, 48, 72 | 8.6³ | ECMWF, CC BY 4.0 (attribution required) |
| AIFS | ECMWF open data (GCS mirror), `aifs-single/0p25/oper` | 0.25° | 6 | 12, 24, 48, 72 | 5.3³ | ECMWF, CC BY 4.0 (attribution required) |

¹ Median Last-Modified of the archived file minus the run time. This is the time a file reached the archive, not an operational latency guarantee.
² RAP runs to 51 h only at 03/09/15/21 UTC. The 21 UTC run is used with leads +3 h, so its valid times match the 00 UTC members. Its "lead" is therefore 3 h longer than the nominal one.
³ This is the time the file reached the mirror, which is later than ECMWF's own dissemination. The ECMWF AWS bucket was switched to the GCS mirror because of throttling; the change is recorded in `PREREG_N29.md`.

Variables at each level: temperature, humidity and height. NCEP members carry relative humidity and geopotential height (`TMP`, `RH`, `HGT`). ECMWF members carry specific humidity, with geopotential height (`gh`) for IFS and geopotential (`z`) for AIFS. Surface: 2 m temperature and dewpoint, and surface pressure.

ICON and GDPS were not included: the reasons are recorded in `PREREG_N29.md`.

## Adding a member (Phase II)
Each member is one adapter in `MEMBERS` in `fetch_members.py`. The adapter maps a 00 UTC run day and a nominal lead to (run time, file lead, URL). It sets:
- `kind`: `ncep` (`.idx`) or `ecmwf` (`.index` JSON);
- for ECMWF-format files, the parameter short names (`pl`, `sfc`);
- the worker count, set to the server's tolerance.

The rest — byte-range merge, eccodes decoding, nearest point and cache layout — is shared. A new member enters the weighting automatically. A member with no training data uses the training skill until it has 10 cases in the trailing window (`PREREG_N29.md`).
