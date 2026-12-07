#!/usr/bin/env python3
"""NDBC buoy observation data collector for weather model verification."""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Optional
import time
import requests
from loguru import logger
import argparse

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.config import settings
from src.config.regions import get_region_stations, get_all_regions


# NDBC (National Data Buoy Center) API
NDBC_BASE_URL = "https://www.ndbc.noaa.gov/data/realtime2"


def fetch_buoy_data(buoy_id: int, hours_back: int = 24) -> List[Dict]:
    """
    Fetch buoy observations from NDBC.

    Args:
        buoy_id: Buoy station number (e.g., 46086)
        hours_back: Hours of historical data to fetch

    Returns:
        List of observation dictionaries
    """
    try:
        # NDBC provides realtime data in .txt format
        url = f"{NDBC_BASE_URL}/{buoy_id}.txt"

        logger.debug(f"Fetching buoy data for {buoy_id}: {url}")

        response = requests.get(url, timeout=30)
        response.raise_for_status()

        # Parse text response
        lines = response.text.strip().split('\n')
        if len(lines) < 3:
            logger.warning(f"No data returned for buoy {buoy_id}")
            return []

        # First line is header with variable names
        # Second line is units
        # Remaining lines are data
        header = lines[0].split()
        units_line = lines[1].split()

        observations = []
        cutoff_time = datetime.now(timezone.utc) - timedelta(hours=hours_back)

        for line in lines[2:]:
            if not line.strip() or line.startswith('#'):
                continue

            values = line.split()
            if len(values) < len(header):
                continue

            try:
                # Parse time - format: #YY  MM DD hh mm
                year = int(values[0])
                month = int(values[1])
                day = int(values[2])
                hour = int(values[3])
                minute = int(values[4])

                # Handle 2-digit year
                if year < 100:
                    year += 2000

                obs_time = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)

                # Skip if outside time range
                if obs_time < cutoff_time:
                    continue

                # Create observation dict
                obs = {'time': obs_time}
                for i, (key, value) in enumerate(zip(header[5:], values[5:]), start=5):
                    obs[key] = value

                observations.append(obs)

            except (ValueError, IndexError) as e:
                logger.debug(f"Failed to parse buoy line: {e}")
                continue

        logger.info(f"Fetched {len(observations)} observations for buoy {buoy_id}")
        return observations

    except Exception as e:
        logger.error(f"Failed to fetch buoy data for {buoy_id}: {e}")
        return []


# Official NDBC positions, from https://www.ndbc.noaa.gov/data/stations/station_table.txt
# (retrieved 2026-12-06). Used when the live station table cannot be reached, so the
# collector never falls back to a guessed coordinate.
KNOWN_BUOY_LOCATIONS = {
    42001: (25.922, -89.638),   # Mid Gulf, 180nm S of Southwest Pass
    42002: (25.950, -93.780),   # West Gulf, 207nm E of Brownsville
    42020: (26.970, -96.679),   # Corpus Christi, 60nm SSE
    45161: (43.184, -86.358),   # Muskegon, Lake Michigan
    45164: (41.748, -81.698),   # Cleveland, Lake Erie
    46029: (46.148, -124.508),  # Columbia River Bar
    46041: (47.351, -124.741),  # Cape Elizabeth, WA
    46050: (44.679, -124.535),  # Stonewall Bank, OR
    46086: (32.504, -118.029),  # San Clemente Basin, CA
    46232: (32.517, -117.425),  # Point Loma South, CA
    46254: (32.868, -117.267),  # SCRIPPS Nearshore, CA
}

NDBC_STATION_TABLE_URL = "https://www.ndbc.noaa.gov/data/stations/station_table.txt"

# Parsed station table, fetched at most once per process.
_STATION_TABLE_CACHE: Optional[Dict[int, tuple]] = None


def _load_ndbc_station_table() -> Dict[int, tuple]:
    """
    Fetch and parse NDBC's station table into {station_id: (lat, lon)}.

    The table is pipe-delimited; column 7 holds the position as
    "25.922 N 89.638 W (25\u00b055'19\" N ...)". Returns {} on any failure, in
    which case callers fall back to KNOWN_BUOY_LOCATIONS.
    """
    global _STATION_TABLE_CACHE
    if _STATION_TABLE_CACHE is not None:
        return _STATION_TABLE_CACHE

    table: Dict[int, tuple] = {}
    try:
        resp = requests.get(NDBC_STATION_TABLE_URL, timeout=30)
        resp.raise_for_status()
        for line in resp.text.splitlines():
            if not line or line.startswith('#'):
                continue
            parts = line.split('|')
            if len(parts) < 7:
                continue
            try:
                sid = int(parts[0].strip())
            except ValueError:
                continue  # named stations, not numeric buoys
            tokens = parts[6].split()
            if len(tokens) < 4:
                continue
            try:
                lat, lat_hem, lon, lon_hem = (
                    float(tokens[0]), tokens[1], float(tokens[2]), tokens[3])
            except ValueError:
                continue
            if lat_hem.upper() == 'S':
                lat = -lat
            if lon_hem.upper() == 'W':
                lon = -lon
            table[sid] = (lat, lon)
        logger.debug(f"Loaded {len(table)} station positions from NDBC")
    except Exception as e:
        logger.warning(f"Could not load NDBC station table ({e}); using built-in positions")

    _STATION_TABLE_CACHE = table
    return table


def get_buoy_location(buoy_id: int) -> Optional[tuple]:
    """
    Get a buoy's real position as (lat, lon), or None if it cannot be determined.

    Tries NDBC's published station table first, then the built-in table. Returning
    None is deliberate: a buoy whose position is unknown must not be stored at a
    placeholder coordinate, because every verification against it would be wrong.
    """
    pos = _load_ndbc_station_table().get(int(buoy_id))
    if pos:
        return pos
    pos = KNOWN_BUOY_LOCATIONS.get(int(buoy_id))
    if pos:
        logger.debug(f"Buoy {buoy_id}: using built-in position {pos}")
        return pos
    logger.error(
        f"Buoy {buoy_id}: no known position in the NDBC table or the built-in list; "
        f"skipping its observations rather than storing a placeholder coordinate")
    return None


def parse_and_store_buoy_observations(observations: List[Dict], buoy_id: int) -> int:
    """
    Parse buoy observations and store in database.

    Args:
        observations: List of observation dictionaries
        buoy_id: Buoy identifier

    Returns:
        Number of records inserted
    """
    if not observations:
        return 0

    records = []

    # A real position is mandatory. Without it the observation cannot be matched to
    # any model grid point, so it is worse than useless -- it silently corrupts
    # verification. Bail out instead of inventing a coordinate.
    position = get_buoy_location(buoy_id)
    if position is None:
        return 0
    lat, lon = position

    for obs in observations:
        try:
            obs_time = obs.get('time')
            if not obs_time:
                continue

            # Map NDBC variables to our standard names
            # See: https://www.ndbc.noaa.gov/measdes.shtml
            variable_mapping = {
                'WDIR': ('wind_direction_10m', 'degrees', 'degT'),
                'WSPD': ('wind_speed_10m', 'm/s', 'm/s'),
                'GST': ('wind_gust_10m', 'm/s', 'm/s'),
                'WVHT': ('wave_height', 'm', 'm'),
                'DPD': ('dominant_wave_period', 's', 'sec'),
                'APD': ('average_wave_period', 's', 'sec'),
                'MWD': ('mean_wave_direction', 'degrees', 'degT'),
                'PRES': ('mslp', 'Pa', 'hPa'),
                'ATMP': ('air_temperature_2m', 'K', 'degC'),
                'WTMP': ('water_temperature', 'K', 'degC'),
                'DEWP': ('dewpoint_2m', 'K', 'degC'),
                'VIS': ('visibility', 'm', 'nmi'),
            }

            for ndbc_var, (var_name, target_units, source_units) in variable_mapping.items():
                value_str = obs.get(ndbc_var, 'MM')
                if value_str == 'MM' or value_str == '' or value_str is None:
                    continue

                try:
                    value = float(value_str)

                    # Convert units
                    if source_units == 'degC' and target_units == 'K':
                        value = value + 273.15
                    elif source_units == 'hPa' and target_units == 'Pa':
                        value = value * 100
                    elif source_units == 'nmi' and target_units == 'm':
                        value = value * 1852

                    record_lat = lat
                    record_lon = lon

                    records.append((
                        f"BUOY_{buoy_id}",
                        obs_time,
                        record_lat,
                        record_lon,
                        var_name,
                        value,
                        target_units,
                        'NDBC'
                    ))

                except (ValueError, TypeError):
                    continue

        except Exception as e:
            logger.debug(f"Failed to parse buoy observation: {e}")
            continue

    # Insert into database
    if records:
        try:
            with get_db_connection() as conn:
                cur = conn.cursor()
                insert_query = """
                    INSERT INTO observations
                    (station_id, obs_time, location_lat, location_lon,
                     variable, value, units, obs_type)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                """
                cur.executemany(insert_query, records)
                inserted = cur.rowcount
                cur.close()

                logger.success(f"Inserted {inserted} observation records for buoy {buoy_id}")
                return inserted

        except Exception as e:
            logger.error(f"Failed to insert observations: {e}")
            return 0

    return 0


def collect_buoy_observations(region: str, hours_back: int = 24) -> Dict[str, int]:
    """
    Collect buoy observations for a region.

    Args:
        region: Region identifier
        hours_back: How many hours of data to collect

    Returns:
        Dictionary with collection statistics
    """
    logger.info(f"Collecting buoy observations for region: {region}")

    # Get buoys for region
    buoys = get_region_stations(region, obs_type='buoy')
    if not buoys:
        logger.warning(f"No buoys configured for region: {region}")
        return {'buoys': 0, 'observations': 0}

    logger.info(f"Found {len(buoys)} buoys")

    total_obs = 0
    successful_buoys = 0

    for buoy_id in buoys:
        logger.info(f"Processing buoy: {buoy_id}")

        # Fetch data
        observations = fetch_buoy_data(buoy_id, hours_back)

        # Store data
        if observations:
            count = parse_and_store_buoy_observations(observations, buoy_id)
            total_obs += count
            if count > 0:
                successful_buoys += 1

    logger.info(f"Collection complete: {successful_buoys}/{len(buoys)} buoys, {total_obs} observations")

    return {
        'buoys': successful_buoys,
        'total_buoys': len(buoys),
        'observations': total_obs
    }


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description='NDBC Buoy Observation Collector')
    parser.add_argument('--region', type=str, default='all',
                       choices=['all'] + get_all_regions(),
                       help='Region to collect data for')
    parser.add_argument('--hours', type=int, default=24,
                       help='Hours of historical data to collect (default: 24)')
    parser.add_argument('--delay-between-regions', type=int, default=30,
                       help='Seconds to sleep between regions (default: 30)')

    args = parser.parse_args()

    logger.info("=" * 60)
    logger.info("NDBC Buoy Observation Collector")
    logger.info("=" * 60)

    regions_to_process = get_all_regions() if args.region == 'all' else [args.region]

    total_stats = {'buoys': 0, 'observations': 0}

    for i, region in enumerate(regions_to_process):
        stats = collect_buoy_observations(region, args.hours)
        total_stats['buoys'] += stats.get('buoys', 0)
        total_stats['observations'] += stats.get('observations', 0)
        if i < len(regions_to_process) - 1 and args.delay_between_regions > 0:
            logger.info(f"Sleeping {args.delay_between_regions}s before next region...")
            time.sleep(args.delay_between_regions)

    logger.info("=" * 60)
    logger.info("COLLECTION SUMMARY")
    logger.info(f"Regions processed: {len(regions_to_process)}")
    logger.info(f"Buoys with data: {total_stats['buoys']}")
    logger.info(f"Total observations: {total_stats['observations']}")
    logger.info("=" * 60)
    logger.success("Collection completed successfully")


if __name__ == "__main__":
    main()
