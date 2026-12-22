#!/usr/bin/env python3
"""
Open-Meteo Multi-Model Collector

Collects forecasts from 10+ global models via the free Open-Meteo API.
No API key required. Rate limit: 1 request/second.

Models collected:
- ECMWF IFS (ecmwf_ifs) - European Centre
- DWD ICON Global (icon_global) - Germany
- DWD ICON EU (icon_eu) - Germany regional
- Canadian GDPS (gem_global) - CMC
- Canadian HRDPS (gem_hrdps_continental) - CMC 2.5km
- Australian ACCESS-G (access_global) - BOM
- Meteo-France ARPEGE World (arpege_world)
- JMA GSM (jma_gsm) - Japan Met Agency
- Meteo-France ARPEGE Europe (meteofrance_arpege_europe)
- UK Met Office Global (ukmo_global)

Cron: 15 */6 * * * (every 6 hours, offset from others)
"""
import sys
import argparse
from pathlib import Path
from datetime import datetime, timezone
from typing import List, Dict, Optional
import requests
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.config import settings
from src.collectors import om_run_meta, om_run_ledger

# Open-Meteo base URL
OPEN_METEO_BASE_URL = "https://api.open-meteo.com/v1/forecast"

# Models to collect with their database names
OPEN_METEO_MODELS = {
    'ecmwf_ifs': 'OM_ECMWF_IFS',
    'icon_global': 'DWD_ICON_GLOBAL',
    'icon_eu': 'DWD_ICON_EU',
    'gem_global': 'CMC_GDPS',
    'gem_hrdps_continental': 'CMC_HRDPS',
    'bom_access_global': 'BOM_ACCESS_G',
    'arpege_world': 'MF_ARPEGE_WORLD',
    'jma_gsm': 'JMA_GSM',
    'meteofrance_arpege_europe': 'MF_ARPEGE_EU',
    'ukmo_global_deterministic_10km': 'UKMO_GLOBAL',
    # Added 2026-12-16. ECMWF's AIFS, hourly, from Open-Meteo.
    #
    # Named OM_ECMWF_AIFS, parallel to OM_ECMWF_IFS, and deliberately NOT
    # 'ECMWF_AIFS': that name belongs to ecmwf_collector.py, which pulls the
    # same model from ECMWF open data at only 8 lead steps
    # ([0,6,12,24,48,72,96,120]). Sharing a name would collide those two
    # sources on the (model, point, init, valid, variable) key and silently
    # interleave a coarse feed with an hourly one.
    #
    # Why this rather than densifying ecmwf_collector: ECMWF open data
    # publishes AIFS 6-hourly, so that feed CANNOT exceed ~25 pct of an hourly
    # station-hour grid however often it runs. The limit is the publication
    # cadence, not our scheduling. Open-Meteo serves the same model
    # interpolated to hourly -- verified 72 non-null of 72 hours on probe --
    # which is what makes 80 pct reachable at all.
    'ecmwf_aifs025_single': 'OM_ECMWF_AIFS',
}

# Models left out of the default request, 2026-12-22.
#
# All three were probed at a North American site (45.62, -122.65) and returned
# nothing usable:
#   icon_eu                    -- key absent from the response entirely
#   meteofrance_arpege_europe  -- key absent from the response entirely
#   bom_access_global          -- key present, 48 of 48 hours null
#
# The first two are Europe-domain models, so no registry site of ours is inside
# them; asking for them at a US coordinate is a request that can only ever come
# back empty. ACCESS-G is different and worse: Open-Meteo's own metadata
# directory for it (bom_access_global) last recorded a run on 2025-06-26, so the
# model appears to have been abandoned upstream rather than merely missing here.
#
# None of the three has ever written a row -- they are absent from the P2-2
# roster, which was seeded from observed delivery and logs an error for any
# model that delivers without a roster row. They are kept in
# OPEN_METEO_MODELS so the name mapping still resolves for any historical row,
# and excluded from what we ask for: three of eleven models is 27 pct of the
# request volume spent on guaranteed-empty responses.
#
# --all-models restores them for re-checking whether a domain or an upstream
# outage has changed.
NON_DELIVERING_MODELS = {
    'icon_eu',
    'meteofrance_arpege_europe',
    'bom_access_global',
}

DEFAULT_MODELS = [m for m in OPEN_METEO_MODELS if m not in NON_DELIVERING_MODELS]

# Variables to request from Open-Meteo
HOURLY_VARIABLES = [
    'temperature_2m',
    'wind_speed_10m',
    'wind_direction_10m',
    'surface_pressure',
    'precipitation',
    'dew_point_2m',
    # Added 2026-12-08. Three of the six trained selectors cover these, and
    # none of them could be served because this list never asked for them --
    # the data was always in the response Open-Meteo would have returned.
    # Every model in OPEN_METEO_MODELS carries all three; only jma_gsm has no
    # gust diagnostic, and it returns nulls there rather than failing.
    'relative_humidity_2m',
    'cloud_cover',
    'wind_gusts_10m',
]

# Variable name mapping: open-meteo -> our standard names
# Canonical internal units follow the observation side (metar_collector):
# Kelvin, m/s, Pa, metres, degrees. Open-Meteo serves Celsius and hPa, so
# convert on ingest -- storing Celsius against Kelvin observations made every
# Open-Meteo model read as ~273 K in error and lose every model comparison.
VARIABLE_MAP = {
    'temperature_2m': {'variable': 'temperature_2m', 'units': 'K',
                       'convert': lambda v: v + 273.15},
    'dew_point_2m': {'variable': 'dewpoint_2m', 'units': 'K',
                     'convert': lambda v: v + 273.15},
    'wind_speed_10m': {'variable': 'wind_speed_10m', 'units': 'm/s',
                       'convert': None},   # requested as m/s from the API
    'wind_direction_10m': {'variable': 'wind_direction_10m', 'units': 'degrees',
                           'convert': None},
    'surface_pressure': {'variable': 'surface_pressure', 'units': 'Pa',
                         'convert': lambda v: v * 100.0},
    'precipitation': {'variable': 'total_precipitation', 'units': 'mm',
                      'convert': None},    # kg/m2 == mm, matches GRIB
    'relative_humidity_2m': {'variable': 'relative_humidity_2m',
                             'units': 'percent', 'convert': None},
    # Open-Meteo serves cloud cover as a percentage; lattice_variables
    # registers cloud_cover as a 0-1 fraction, which is also what the METAR
    # sky-cover mapping produces. Convert here or every case is 100x off.
    'cloud_cover': {'variable': 'cloud_cover', 'units': 'fraction',
                    'convert': lambda v: v / 100.0},
    # Gusts honour wind_speed_unit='ms' with the rest of the wind fields, so
    # this arrives in m/s already. Note the name differs on each side:
    # Open-Meteo pluralises it, our canon does not.
    'wind_gusts_10m': {'variable': 'wind_gust_10m', 'units': 'm/s',
                       'convert': None},
}

# Rate limiting
REQUEST_DELAY_SECONDS = 1.1  # slightly over 1s to be safe

# Observation station locations (from our 5 regions' key points)
OBSERVATION_STATIONS = {
    'KSAN': {'name': 'San Diego', 'lat': 32.73, 'lon': -117.17},
    'KLAX': {'name': 'Los Angeles', 'lat': 34.05, 'lon': -118.24},
    'KSBA': {'name': 'Santa Barbara', 'lat': 34.43, 'lon': -119.84},
    'KDEN': {'name': 'Denver', 'lat': 39.86, 'lon': -104.67},
    'KCOS': {'name': 'Colorado Springs', 'lat': 38.81, 'lon': -104.70},
    'KGJT': {'name': 'Grand Junction', 'lat': 39.12, 'lon': -108.53},
    'KORD': {'name': 'Chicago', 'lat': 41.98, 'lon': -87.90},
    'KCLE': {'name': 'Cleveland', 'lat': 41.41, 'lon': -81.85},
    'KDTW': {'name': 'Detroit', 'lat': 42.22, 'lon': -83.35},
    'KMKE': {'name': 'Milwaukee', 'lat': 42.95, 'lon': -87.90},
    'KIAH': {'name': 'Houston', 'lat': 29.98, 'lon': -95.34},
    'KMSY': {'name': 'New Orleans', 'lat': 29.99, 'lon': -90.26},
    'KMOB': {'name': 'Mobile', 'lat': 30.69, 'lon': -88.24},
    'KSEA': {'name': 'Seattle', 'lat': 47.45, 'lon': -122.31},
    'KPDX': {'name': 'Portland', 'lat': 45.59, 'lon': -122.60},
    'KGEG': {'name': 'Spokane', 'lat': 47.62, 'lon': -117.53},
}


# Open-Meteo's forecast window is anchored to 00Z of the current day, not to
# the run. Asking for 7 days therefore returns 168 hours starting at today 00Z,
# and from a 12Z run the first 12 of those are BEFORE the run -- they are the
# previous run's output, not this run's forecast, so they are dropped. That
# left 156 usable lead hours where the old clock-stamped code appeared to
# deliver 168, purely because it measured leads from the wrong origin.
#
# Eight days restores the range without changing the request count: from a 12Z
# run it yields leads 0-179, so correcting the origin does not read as a drop
# in lead coverage. Models whose own range stops short return nulls past it,
# which are skipped, so the extra day costs response bytes and nothing else.
FORECAST_DAYS = 8


def model_values(hourly: Dict, om_var: str, om_model: str,
                 requested: Optional[List[str]] = None):
    """The series for one (variable, model), or None if this model is absent.

    Open-Meteo suffixes every key with the model id -- temperature_2m_jma_gsm --
    EXCEPT when exactly one model was asked for, where it returns the bare
    `temperature_2m`. The old code handled that with
    `hourly.get(key, hourly.get(om_var))`, a fallback that is only correct for
    the model actually requested.

    It was not harmless. The parser iterates every entry of OPEN_METEO_MODELS
    regardless of what was requested, so on a single-model response all eleven
    models matched the bare key and that one model's numbers were written
    eleven times over, once under each name. Verified by causing it: a
    one-model run produced 4,080 rows apiece for ten other models, every single
    value identical to the requested model's.

    This is not a hypothetical path. fetch_open_meteo's recovery from a 400 --
    one unsupported model id fails the whole batch -- retries the batch ONE
    MODEL AT A TIME, so every 400 in production took this route.

    `requested` is the model id list the response was asked for. When it names
    exactly one model, the bare key belongs to that model and to nothing else.
    """
    suffixed = hourly.get(f"{om_var}_{om_model}")
    if suffixed is not None:
        return suffixed
    if requested is not None and len(requested) == 1 and requested[0] == om_model:
        return hourly.get(om_var)
    if requested is None:
        # No request context: accept the bare key only if the response carries
        # no suffixed keys at all for this variable, which means it was a
        # single-model response -- and then only if this is the sole model
        # whose data it could be. Without knowing which, claim nothing.
        return None
    return None


def fetch_open_meteo(lat: float, lon: float, models: List[str],
                     forecast_days: int = FORECAST_DAYS) -> Optional[Dict]:
    """
    Fetch forecast data from Open-Meteo API for a single location.

    Args:
        lat: Latitude
        lon: Longitude
        models: List of Open-Meteo model identifiers
        forecast_days: Number of forecast days (max 16)

    Returns:
        JSON response dict, or None on failure
    """
    params = {
        'latitude': lat,
        'longitude': lon,
        'hourly': ','.join(HOURLY_VARIABLES),
        'models': ','.join(models),
        'forecast_days': forecast_days,
        'timezone': 'UTC',
        'wind_speed_unit': 'ms',      # default is km/h
        'temperature_unit': 'celsius',  # no Kelvin option; converted on ingest
    }

    try:
        response = requests.get(OPEN_METEO_BASE_URL, params=params, timeout=60)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        logger.error(f"Open-Meteo API error for ({lat}, {lon}): {e}")
        return None


def parse_open_meteo_response(data: Dict, station_id: str,
                              station_lat: float, station_lon: float,
                              runs: Optional[Dict] = None,
                              requested: Optional[List[str]] = None) -> List[Dict]:
    """
    Parse Open-Meteo API response into database records.

    Open-Meteo returns data keyed by model. Each model has its own hourly block
    with time arrays and variable arrays.

    Args:
        data: Open-Meteo JSON response
        station_id: Station identifier
        station_lat: Station latitude
        station_lon: Station longitude

    Returns:
        List of forecast records
    """
    records = []

    # The response has per-model hourly data when multiple models are requested
    # Format: data['hourly'] contains the time array and variable arrays
    # When models are specified, variables are suffixed with the model name
    # e.g., temperature_2m_ecmwf_ifs, temperature_2m_icon_global

    hourly = data.get('hourly', {})
    if not hourly:
        logger.warning(f"No hourly data in response for station {station_id}")
        return records

    times = hourly.get('time', [])
    if not times:
        return records

    # The init_time comes from each model's published run metadata, not from
    # the clock.
    #
    # This used to be `now = datetime.now(utc)` under a comment reading
    # "Open-Meteo doesn't expose exact init_time". That was simply untrue --
    # see src/collectors/om_run_meta.py -- and it cost two things. Every lead
    # was understated by the model's availability lag, which differs per model
    # (4.5 h for HRDPS, 9.6 h for JMA GSM), so a skill-vs-lead curve built on
    # these rows was sheared by our cron and sheared differently for each
    # model. And collecting four times a day from a model that publishes twice
    # a day minted four init_times for one real run, so COUNT(DISTINCT
    # init_time) measured our schedule rather than the vendor's.
    #
    # `runs` is resolved once per collector invocation and passed in. A model
    # missing from it falls back to the old clock-stamped behaviour so a
    # metadata outage degrades the provenance rather than stopping collection;
    # such rows are recorded in om_run_state with exact = false.
    fallback = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    runs = runs or {}

    for om_model, db_model_name in OPEN_METEO_MODELS.items():
        resolution = runs.get(db_model_name)
        if resolution is not None and resolution.init_time is not None:
            init_time, init_exact = resolution.init_time, resolution.exact
        else:
            init_time, init_exact = fallback, False

        for om_var, var_info in VARIABLE_MAP.items():
            values = model_values(hourly, om_var, om_model, requested)
            if values is None:
                continue

            for i, time_str in enumerate(times):
                if i >= len(values) or values[i] is None:
                    continue

                try:
                    valid_time = datetime.fromisoformat(time_str).replace(tzinfo=timezone.utc)
                except (ValueError, TypeError):
                    continue

                lead_hours = int((valid_time - init_time).total_seconds() / 3600)
                if lead_hours < 0:
                    # Open-Meteo serves hours before the run as well; those are
                    # the previous run's output or an analysis, not this run's
                    # forecast, so they are not this model's rows to claim.
                    continue

                value = float(values[i])
                conv = var_info.get('convert')
                if conv is not None:
                    value = conv(value)

                records.append({
                    'model_name': db_model_name,
                    'init_time': init_time,
                    'valid_time': valid_time,
                    'lead_time_hours': lead_hours,
                    'location_lat': station_lat,
                    'location_lon': station_lon,
                    'variable': var_info['variable'],
                    'value': value,
                    'units': var_info['units'],
                })

    return records


def save_to_database(records: List[Dict]) -> int:
    """Save forecast records to database."""
    if not records:
        return 0

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                insert_query = """
                    INSERT INTO model_forecasts (
                        model_name, init_time, valid_time, lead_time_hours,
                        location_lat, location_lon, variable, value, units
                    ) VALUES (
                        %(model_name)s, %(init_time)s, %(valid_time)s, %(lead_time_hours)s,
                        %(location_lat)s, %(location_lon)s, %(variable)s, %(value)s, %(units)s
                    )
                    ON CONFLICT (model_name, init_time, valid_time, location_lat, location_lon, variable)
                    DO NOTHING
                """
                cur.executemany(insert_query, records)
                conn.commit()
                inserted = cur.rowcount
                logger.info(f"Saved {inserted} records to database")
                return inserted

    except Exception as e:
        logger.error(f"Database error: {e}")
        return 0


def get_stations_from_db() -> Dict[str, Dict]:
    """
    Try to load observation station locations from database.
    Falls back to hardcoded OBSERVATION_STATIONS if DB query fails.

    Returns:
        Dict of station_id -> {name, lat, lon}
    """
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT DISTINCT station_id,
                           AVG(location_lat) as lat,
                           AVG(location_lon) as lon
                    FROM observations
                    GROUP BY station_id
                    HAVING COUNT(*) > 10
                """)
                rows = cur.fetchall()
                if rows and len(rows) >= 5:
                    stations = {}
                    for row in rows:
                        stations[row[0]] = {
                            'name': row[0],
                            'lat': float(row[1]),
                            'lon': float(row[2]),
                        }
                    logger.info(f"Loaded {len(stations)} stations from database")
                    return stations
    except Exception as e:
        logger.warning(f"Could not load stations from DB: {e}")

    logger.info(f"Using {len(OBSERVATION_STATIONS)} hardcoded observation stations")
    return OBSERVATION_STATIONS


def collect_open_meteo(models: List[str] = None,
                       max_stations: int = 0) -> tuple:
    """
    Collect forecasts from Open-Meteo for all stations and models.

    Args:
        models: List of Open-Meteo model IDs to collect (default: all)
        max_stations: Maximum stations to query (0 = all)

    Returns:
        (records saved, models skipped because their current run was already
        collected). The second figure matters for the exit status: a sweep that
        saved nothing because every run was already stored is a success, and
        must not be reported to cron as a failure.
    """
    if models is None:
        models = list(DEFAULT_MODELS)

    stations = get_stations_from_db()
    station_list = list(stations.items())

    if max_stations > 0:
        station_list = station_list[:max_stations]

    # Resolve each model's current run ONCE, before any station is queried.
    #
    # Once per invocation, not once per station: the run does not change
    # between stations, and resolving per station would both re-fetch the
    # metadata 66 times and -- far worse -- let a run roll over mid-sweep, so
    # the same run would be stored under two init_times for different halves of
    # the station list.
    db_names = [OPEN_METEO_MODELS[m] for m in models if m in OPEN_METEO_MODELS]
    runs = om_run_meta.resolve_all(db_names)
    for db_name, res in sorted(runs.items()):
        if res.init_time is None:
            logger.warning(f"{db_name}: no run metadata; falling back to the "
                           f"collection hour (init_time_exact = false)")
        else:
            logger.info(f"{db_name}: run {res.init_time:%Y-%m-%d %HZ} "
                        f"exact={res.exact} via {res.method}")

    om_run_ledger.record_run_start(runs)

    # Skip runs already taken in full.
    #
    # With a real init_time a repeat collection is a no-op at the database --
    # ON CONFLICT DO NOTHING on (model, init, valid, lat, lon, variable) -- but
    # it still spends the API calls. This collector runs every 6 h while most
    # of these models publish every 6-12 h, so without this check roughly half
    # of every sweep re-fetched a run already stored.
    state = om_run_ledger.load_run_state(db_names)
    wanted = len(station_list)
    done = {m for m in db_names
            if runs.get(m) is not None and runs[m].init_time is not None
            and state.get((m, runs[m].init_time), {}).get('complete')
            and state[(m, runs[m].init_time)].get('stations', 0) >= wanted}
    if done:
        logger.info(f"Already collected at all {wanted} stations, skipping: "
                    f"{sorted(done)}")
    pending_api = [m for m in models
                   if OPEN_METEO_MODELS.get(m) not in done]
    skipped_models = len(models) - len(pending_api)
    if not pending_api:
        logger.info("Every requested model's current run is already collected")
        return 0, skipped_models

    total_records = 0
    per_model_rows = {m: 0 for m in db_names}

    # Batch models into groups of 5 to reduce API calls
    model_batches = [pending_api[i:i + 5] for i in range(0, len(pending_api), 5)]

    for station_id, station_info in station_list:
        lat = station_info['lat']
        lon = station_info['lon']
        logger.info(f"Querying station {station_id} ({station_info['name']}) at ({lat}, {lon})")

        for batch in model_batches:
            data = fetch_open_meteo(lat, lon, batch)
            if data is None:
                # A single unsupported model id 400s the whole batch; retry
                # one model at a time so the rest of the batch still lands.
                sub_batches = [[m] for m in batch] if len(batch) > 1 else []
            else:
                sub_batches = [None]

            for sub in sub_batches:
                if sub is not None:
                    data = fetch_open_meteo(lat, lon, sub)
                    if data is None:
                        logger.warning(f"Station {station_id}: model {sub[0]} unavailable, skipping")
                        continue
                records = parse_open_meteo_response(data, station_id, lat, lon,
                                                    runs=runs,
                                                    requested=(sub or batch))
                saved = save_to_database(records)
                total_records += saved
                for rec in records:
                    per_model_rows[rec['model_name']] = \
                        per_model_rows.get(rec['model_name'], 0) + 1
                logger.info(f"Station {station_id}, models {sub or batch}: {saved} records")

            # Rate limiting
            time.sleep(REQUEST_DELAY_SECONDS)

    # Close the ledger only after the whole station sweep, so a run interrupted
    # part-way is not recorded as complete and is retried next invocation.
    for om_model in pending_api:
        db_name = OPEN_METEO_MODELS.get(om_model)
        if db_name and per_model_rows.get(db_name):
            om_run_ledger.record_run_complete(
                db_name, runs.get(db_name), len(station_list),
                per_model_rows[db_name], complete=True)

    logger.info(f"Runs skipped as already collected: {skipped_models}")
    return total_records, skipped_models


def main():
    """Main entry point for Open-Meteo collector."""
    parser = argparse.ArgumentParser(description='Collect multi-model forecasts from Open-Meteo')
    parser.add_argument('--models', nargs='+', choices=list(OPEN_METEO_MODELS.keys()),
                        default=None, help='Specific models to collect (default: all)')
    parser.add_argument('--max-stations', type=int, default=0,
                        help='Maximum stations to query (0 = all)')
    parser.add_argument('--all-models', action='store_true',
                        help='Include the models that currently deliver nothing '
                             '(icon_eu, meteofrance_arpege_europe, '
                             'bom_access_global) to re-check them')

    args = parser.parse_args()

    models = args.models
    if models is None:
        models = list(OPEN_METEO_MODELS) if args.all_models else list(DEFAULT_MODELS)

    logger.info("=" * 70)
    logger.info("OPEN-METEO MULTI-MODEL COLLECTOR")
    logger.info("=" * 70)
    logger.info(f"Models: {len(models)} of {len(OPEN_METEO_MODELS)} configured")
    logger.info(f"Source: Open-Meteo API (free, no API key)")

    total_collected, skipped = collect_open_meteo(
        models=models, max_stations=args.max_stations)

    logger.info("=" * 70)
    logger.info(f"OPEN-METEO COLLECTION COMPLETE: {total_collected} total records, "
                f"{skipped} model(s) skipped as already collected")
    logger.info("=" * 70)

    # Nothing saved is only a failure if there was nothing to skip. Since P2-3
    # each run is collected once, so a sweep landing on an already-stored run
    # legitimately saves zero rows; returning 1 there would have cron report a
    # failure every other invocation.
    return 0 if (total_collected > 0 or skipped > 0) else 1


if __name__ == '__main__':
    sys.exit(main())
