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


def fetch_open_meteo(lat: float, lon: float, models: List[str],
                     forecast_days: int = 7) -> Optional[Dict]:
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
                              station_lat: float, station_lon: float) -> List[Dict]:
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

    # Current time as approximate init_time (Open-Meteo doesn't expose exact init_time)
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)

    for om_model, db_model_name in OPEN_METEO_MODELS.items():
        for om_var, var_info in VARIABLE_MAP.items():
            # Open-Meteo uses suffix for multi-model: variable_model
            key = f"{om_var}_{om_model}"
            # Sometimes the key is just the variable name if only one model
            values = hourly.get(key, hourly.get(om_var))

            if values is None:
                continue

            for i, time_str in enumerate(times):
                if i >= len(values) or values[i] is None:
                    continue

                try:
                    valid_time = datetime.fromisoformat(time_str).replace(tzinfo=timezone.utc)
                except (ValueError, TypeError):
                    continue

                lead_hours = int((valid_time - now).total_seconds() / 3600)
                if lead_hours < 0:
                    continue

                value = float(values[i])
                conv = var_info.get('convert')
                if conv is not None:
                    value = conv(value)

                records.append({
                    'model_name': db_model_name,
                    'init_time': now,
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


def collect_open_meteo(models: List[str] = None, max_stations: int = 0) -> int:
    """
    Collect forecasts from Open-Meteo for all stations and models.

    Args:
        models: List of Open-Meteo model IDs to collect (default: all)
        max_stations: Maximum stations to query (0 = all)

    Returns:
        Total number of records saved
    """
    if models is None:
        models = list(OPEN_METEO_MODELS.keys())

    stations = get_stations_from_db()
    station_list = list(stations.items())

    if max_stations > 0:
        station_list = station_list[:max_stations]

    total_records = 0

    # Batch models into groups of 5 to reduce API calls
    model_batches = [models[i:i + 5] for i in range(0, len(models), 5)]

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
                records = parse_open_meteo_response(data, station_id, lat, lon)
                saved = save_to_database(records)
                total_records += saved
                logger.info(f"Station {station_id}, models {sub or batch}: {saved} records")

            # Rate limiting
            time.sleep(REQUEST_DELAY_SECONDS)

    return total_records


def main():
    """Main entry point for Open-Meteo collector."""
    parser = argparse.ArgumentParser(description='Collect multi-model forecasts from Open-Meteo')
    parser.add_argument('--models', nargs='+', choices=list(OPEN_METEO_MODELS.keys()),
                        default=None, help='Specific models to collect (default: all)')
    parser.add_argument('--max-stations', type=int, default=0,
                        help='Maximum stations to query (0 = all)')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("OPEN-METEO MULTI-MODEL COLLECTOR")
    logger.info("=" * 70)
    logger.info(f"Models: {len(OPEN_METEO_MODELS)} global models")
    logger.info(f"Source: Open-Meteo API (free, no API key)")

    total_collected = collect_open_meteo(models=args.models, max_stations=args.max_stations)

    logger.info("=" * 70)
    logger.info(f"OPEN-METEO COLLECTION COMPLETE: {total_collected} total records")
    logger.info("=" * 70)

    return 0 if total_collected > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
