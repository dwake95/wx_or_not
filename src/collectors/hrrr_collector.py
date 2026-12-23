#!/usr/bin/env python3
"""
HRRR (High-Resolution Rapid Refresh) Forecast Data Collector

HRRR Specifications:
- Resolution: 3km (highest resolution operational model)
- Update frequency: Hourly
- Coverage: Continental United States (CONUS)
- Forecast range: 0-18 hours
- Data source: NOMADS GRIB2

Key advantages:
- Best for local-scale forecasts
- Excellent for convective weather (thunderstorms)
- Great for aviation and energy applications
"""
import sys
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Tuple, Optional
import requests
import pygrib
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.utils.storage import get_storage_path, check_available_space
from src.config import settings


# HRRR Configuration
HRRR_BASE_URL = "https://nomads.ncep.noaa.gov/cgi-bin/filter_hrrr_2d.pl"
MODEL_NAME = "HRRR"

# Regional boundaries (same as GFS/NAM for consistency)
# P2-1: the region boxes come from the site registry, not from a literal here.
#
# Ten modules each carried a copy of the same dict and they had already drifted:
# pacific_nw.lon_max disagreed with config/regions.py, which cost KGEG and SFF
# every NOAA model, and three Gulf buoys at 25.4N sat outside every box in every
# copy. Each box is now the tight bound of the registry sites nearest to it plus
# a half-degree halo, so it cannot drift from the registry again -- the five
# region names are unchanged, total grid area falls about 20%, and all 66 active
# sites are inside a box instead of 63. See src.config.sites.regions_from_registry.
#
# REGIONS is a lazy mapping, not a dict: it reads the registry on first
# subscript, so importing this module still costs nothing and needs no database.
from src.config.sites import REGIONS  # noqa: F401,E402


# HRRR variables to download
HRRR_VARIABLES = {
    'TMP': {'level': '2_m_above_ground', 'name': 'temperature_2m'},
    'UGRD': {'level': '10_m_above_ground', 'name': 'u_wind_10m'},
    'VGRD': {'level': '10_m_above_ground', 'name': 'v_wind_10m'},
    'MSLMA': {'level': 'mean_sea_level', 'name': 'mslp'},  # HRRR uses MSLMA instead of PRMSL
    # Tier 2 variables
    'PWAT': {'level': 'entire_atmosphere_%5C%28considered_as_a_single_layer%5C%29', 'name': 'precipitable_water'},
    'CAPE': {'level': 'surface', 'name': 'cape'},
    'DPT': {'level': '2_m_above_ground', 'name': 'dewpoint_2m'},
    'APCP': {'level': 'surface', 'name': 'total_precipitation'},
    'VIS': {'level': 'surface', 'name': 'visibility'},
    # Added 2026-12-08. Level strings verified against a live .idx, and the
    # resulting download probed with pygrib: exactly three messages come back
    # (gust/surface, 2r/heightAboveGround:2, tcc/atmosphere) with no
    # cross-product pollution from the shared lev_ selections.
    'GUST': {'level': 'surface', 'name': 'wind_gust_10m'},
    'RH': {'level': '2_m_above_ground', 'name': 'relative_humidity_2m'},
    'TCDC': {'level': 'entire_atmosphere', 'name': 'cloud_cover'},
}

# 850mb variables (separate because they use a different level)
HRRR_PRESSURE_VARIABLES = {
    'TMP': {'level': '850_mb', 'name': 'temperature_850mb'},
}

# HRRR forecast hours (0-18, hourly)
DEFAULT_FORECAST_HOURS = [0, 1, 3, 6, 12, 18]


def get_latest_hrrr_cycle() -> Tuple[datetime, int]:
    """
    Get the latest available HRRR cycle.

    HRRR runs hourly. Data is typically available 45-60 minutes after cycle time.

    Returns:
        Tuple of (cycle_date, cycle_hour)
    """
    now = datetime.now(timezone.utc)
    # Subtract 1.5 hours to ensure data is available
    safe_time = now - timedelta(hours=1, minutes=30)

    cycle_date = safe_time.replace(minute=0, second=0, microsecond=0)
    cycle_hour = cycle_date.hour

    logger.info(f"Latest HRRR cycle: {cycle_date.strftime('%Y%m%d')} {cycle_hour:02d}Z")
    return cycle_date, cycle_hour


# --------------------------------------------------------------------------
# GRIB message -> canonical variable
#
# The NOMADS filter takes the CROSS PRODUCT of the var_ and lev_ selections, so
# a download carries every requested variable at every requested level, not
# just the pairing that was intended. Any mapping done by shortName alone will
# therefore pick up the wrong altitude sooner or later.
#
# This is not hypothetical. DPT was mapped by shortName, and because lev_850_mb
# is requested for the pressure variables, every download returned BOTH
# ('2d', heightAboveGround, 2), the 2 m dewpoint that was wanted, AND
# ('dpt', isobaricInhPa, 850), the 850 mb dew point. Both were stored as
# dewpoint_2m. Verified against hrrr.t16z.wrfsfcf01 on 2026-12-15: 17 messages
# returned, those two among them. In the stored series that left a mean
# dewpoint depression of 19.30 K against HRRR's own 2 m temperature, 3,156 rows
# (20.5 pct) with a depression over 30 K, and 551 rows where the dewpoint
# exceeded the temperature, which is impossible. RAP, on the same NCEP
# pathway but without the 850 mb request, sits at 6.50 K.

# Variables that must match an exact (shortName, typeOfLevel, level). Anything
# whose shortName appears here but at another level is DROPPED, never stored.
STRICT_LEVEL_MAP = {
    ('gust', 'surface', 0): 'wind_gust_10m',
    ('2r', 'heightAboveGround', 2): 'relative_humidity_2m',
    ('r', 'heightAboveGround', 2): 'relative_humidity_2m',
    ('tcc', 'atmosphere', 0): 'cloud_cover',
    # Dewpoint joined this map on 2026-12-15, for the reason above.
    ('2d', 'heightAboveGround', 2): 'dewpoint_2m',
    ('dpt', 'heightAboveGround', 2): 'dewpoint_2m',
}

# The shortNames owned by STRICT_LEVEL_MAP.
STRICT_NAMES = {k[0] for k in STRICT_LEVEL_MAP}

# Pressure-level variables, keyed by (shortName, level).
PRESSURE_VAR_MAP = {
    ('t', 850): 'temperature_850mb',
}

# Everything else, keyed by shortName alone. A name belongs here only when it
# is unambiguous across every level this collector requests.
VAR_MAP = {
    '2t': 'temperature_2m',
    't2m': 'temperature_2m',
    '10u': 'u_wind_10m',
    'u10': 'u_wind_10m',
    '10v': 'v_wind_10m',
    'v10': 'v_wind_10m',
    'mslma': 'mslp',
    'prmsl': 'mslp',
    'msl': 'mslp',
    'pwat': 'precipitable_water',
    'cape': 'cape',
    'tp': 'total_precipitation',
    'apcpsfc': 'total_precipitation',
    'vis': 'visibility',
}


def resolve_variable(short_name: str, type_of_level: str,
                     level: int) -> Optional[str]:
    """The canonical variable for one GRIB message, or None to drop it.

    Order matters: the exact-level map is consulted first, and a shortName it
    owns at any other level is dropped rather than falling through to the
    by-name map. That fall-through is what stored 850 mb dew point as a 2 m
    value.
    """
    strict = STRICT_LEVEL_MAP.get((short_name, type_of_level, level))
    if strict is not None:
        return strict
    if short_name in STRICT_NAMES:
        # Right variable, wrong level. Storing it would corrupt the canonical
        # series silently, which is worse than having no value at all.
        return None
    pressure = PRESSURE_VAR_MAP.get((short_name, level))
    if pressure is not None:
        return pressure
    return VAR_MAP.get(short_name)


def build_hrrr_url(cycle_date: datetime, cycle_hour: int, forecast_hour: int,
                   region: Dict[str, float]) -> str:
    """
    Build NOMADS filter URL for HRRR data.

    Args:
        cycle_date: Model initialization date
        cycle_hour: Model initialization hour (0-23)
        forecast_hour: Forecast lead time in hours
        region: Dictionary with lat/lon boundaries

    Returns:
        NOMADS filter URL for HRRR GRIB2 data
    """
    date_str = cycle_date.strftime('%Y%m%d')

    # HRRR file naming: hrrr.t{HH}z.wrfsfcf{FF}.grib2
    file_name = f"hrrr.t{cycle_hour:02d}z.wrfsfcf{forecast_hour:02d}.grib2"

    # Build filter URL with regional subsetting
    params = {
        'file': file_name,
        'dir': f'/hrrr.{date_str}/conus',
        'subregion': '',
        'toplat': region['lat_max'],
        'leftlon': region['lon_min'],
        'rightlon': region['lon_max'],
        'bottomlat': region['lat_min'],
    }

    # Add variable selections
    all_variables = {**HRRR_VARIABLES, **HRRR_PRESSURE_VARIABLES}
    for var, config in all_variables.items():
        level_key = f'lev_{config["level"]}'
        params[level_key] = 'on'
        params[f'var_{var}'] = 'on'

    # Build query string
    query_parts = [f"{k}={v}" for k, v in params.items()]
    url = f"{HRRR_BASE_URL}?{'&'.join(query_parts)}"

    return url


def download_hrrr_data(url: str, output_path: Path, max_retries: int = 3) -> bool:
    """
    Download HRRR GRIB2 data from NOMADS.

    Args:
        url: NOMADS filter URL
        output_path: Where to save the data
        max_retries: Maximum download attempts

    Returns:
        True if download successful, False otherwise
    """
    for attempt in range(max_retries):
        try:
            logger.info(f"Downloading HRRR data (attempt {attempt + 1}/{max_retries})")
            logger.debug(f"URL: {url[:100]}...")

            response = requests.get(url, timeout=120)
            response.raise_for_status()

            # Save GRIB2 data
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, 'wb') as f:
                f.write(response.content)

            file_size = output_path.stat().st_size / 1024  # KB
            logger.info(f"Downloaded {file_size:.1f} KB to {output_path.name}")
            return True

        except requests.exceptions.RequestException as e:
            logger.warning(f"Download attempt {attempt + 1} failed: {e}")
            if attempt < max_retries - 1:
                time.sleep(5 * (attempt + 1))  # Exponential backoff

    logger.error(f"Failed to download after {max_retries} attempts")
    return False


def process_hrrr_grib(grib_path: Path, region_name: str) -> List[Dict]:
    """
    Process HRRR GRIB2 file and extract forecast data using pygrib.

    pygrib can handle multi-level GRIB files properly, extracting all variables
    including temperature (2m), wind (10m), and pressure (MSL).

    Args:
        grib_path: Path to GRIB2 file
        region_name: Name of the region

    Returns:
        List of forecast records ready for database insertion
    """
    try:
        logger.info(f"Processing GRIB file: {grib_path.name}")

        # Open GRIB2 file with pygrib
        grbs = pygrib.open(str(grib_path))

        records = []

        SCALE = {'cloud_cover': 0.01}

        # Process each GRIB message (variable)
        for grb in grbs:
            short_name = grb.shortName

            var_name = resolve_variable(short_name, grb.typeOfLevel, grb.level)
            if var_name is None:
                logger.debug(
                    f"Skipping {short_name} ({grb.name}) at "
                    f"{grb.typeOfLevel}:{grb.level}")
                continue

            logger.info(f"Processing {grb.name} ({short_name}) at {grb.level} {grb.typeOfLevel}")

            # Extract time information
            valid_time = grb.validDate.replace(tzinfo=timezone.utc)
            analysis_time = grb.analDate.replace(tzinfo=timezone.utc)
            forecast_step_hours = int((valid_time - analysis_time).total_seconds() / 3600)

            # Extract lat/lon and values
            lats, lons = grb.latlons()
            values = grb.values

            # Convert longitudes from 0-360 to -180-180 if needed
            if lons.max() > 180:
                lons = np.where(lons > 180, lons - 360, lons)

            # Flatten arrays for database storage
            flat_lats = lats.flatten()
            flat_lons = lons.flatten()
            flat_values = values.flatten()

            # Remove NaN/invalid values
            valid_mask = ~np.isnan(flat_values)

            # Get units
            units = grb.units
            scale = SCALE.get(var_name, 1.0)
            if scale != 1.0:
                units = 'fraction'

            # Create records
            point_count = 0
            for lat, lon, val in zip(flat_lats[valid_mask],
                                     flat_lons[valid_mask],
                                     flat_values[valid_mask]):
                records.append({
                    'model_name': MODEL_NAME,
                    'init_time': analysis_time,
                    'valid_time': valid_time,
                    'lead_time_hours': forecast_step_hours,
                    'location_lat': float(lat),
                    'location_lon': float(lon),
                    'variable': var_name,
                    'value': float(val) * scale,
                    'units': units
                })
                point_count += 1

            logger.info(f"Extracted {point_count} points for {var_name}")

        grbs.close()
        logger.info(f"Processed {len(records)} total forecast points")
        return records

    except Exception as e:
        logger.error(f"Error processing GRIB file: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return []


def save_to_database(records: List[Dict]) -> int:
    """
    Save forecast records to database.

    Args:
        records: List of forecast dictionaries

    Returns:
        Number of records saved
    """
    if not records:
        logger.warning("No records to save")
        return 0

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                # Prepare batch insert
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


def collect_hrrr_region(region_id: str, forecast_hours: List[int] = None) -> int:
    """
    Collect HRRR data for a specific region.

    Args:
        region_id: Region identifier (e.g., 'southern_ca')
        forecast_hours: List of forecast hours to collect

    Returns:
        Total number of records collected
    """
    if region_id not in REGIONS:
        logger.error(f"Unknown region: {region_id}")
        return 0

    region = REGIONS[region_id]
    forecast_hours = forecast_hours or DEFAULT_FORECAST_HOURS

    logger.info(f"Collecting HRRR data for {region['name']}")
    logger.info(f"Forecast hours: {forecast_hours}")

    # Get latest cycle
    cycle_date, cycle_hour = get_latest_hrrr_cycle()

    total_records = 0

    for fhour in forecast_hours:
        if fhour > 18:
            logger.warning(f"HRRR only forecasts to 18 hours, skipping {fhour}")
            continue

        logger.info(f"Processing forecast hour {fhour}")

        # Build download URL
        url = build_hrrr_url(cycle_date, cycle_hour, fhour, region)

        # Download data
        output_file = f"hrrr_{cycle_date.strftime('%Y%m%d')}_{cycle_hour:02d}z_f{fhour:02d}_{region_id}.grib2"
        storage_dir = get_storage_path('hrrr', cycle_date, tier='local')
        storage_dir.mkdir(parents=True, exist_ok=True)
        output_path = storage_dir / output_file

        if download_hrrr_data(url, output_path):
            # Process GRIB2 file
            records = process_hrrr_grib(output_path, region_id)

            # Save to database
            saved = save_to_database(records)
            total_records += saved

            # Clean up GRIB file to save space
            output_path.unlink()
            logger.info(f"Cleaned up {output_path.name}")
        else:
            logger.error(f"Failed to download forecast hour {fhour}")

    logger.info(f"Total records collected for {region['name']}: {total_records}")
    return total_records


def main():
    """Main entry point for HRRR collector."""
    parser = argparse.ArgumentParser(description='Collect HRRR forecast data')
    parser.add_argument('--region', choices=list(REGIONS.keys()) + ['all'],
                       default='all', help='Region to collect data for')
    parser.add_argument('--forecast-hours', type=int, nargs='+',
                       default=DEFAULT_FORECAST_HOURS,
                       help='Forecast hours to collect')
    parser.add_argument('--delay-between-regions', type=int, default=60,
                       metavar='SECONDS',
                       help='Seconds to sleep between region collections (default: 60)')
    parser.add_argument('--max-regions', type=int, default=0,
                       metavar='N',
                       help='Maximum number of regions to collect in one run, 0=all (default: 0)')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("HRRR DATA COLLECTOR")
    logger.info("=" * 70)
    logger.info(f"Model: {MODEL_NAME}")
    logger.info(f"Resolution: 3km (highest operational model)")
    logger.info(f"Update frequency: Hourly")

    # Check disk space
    space_check = check_available_space('local')
    if 'free_space_gb' in space_check and space_check['free_space_gb'] < 10:
        logger.error(f"Insufficient disk space: {space_check['free_space_gb']:.1f} GB free")
        return 1

    # Determine regions to collect
    regions_to_collect = list(REGIONS.keys()) if args.region == 'all' else [args.region]

    # Apply max-regions cap
    if args.max_regions > 0 and len(regions_to_collect) > args.max_regions:
        logger.info(
            f"--max-regions={args.max_regions}: limiting from "
            f"{len(regions_to_collect)} to {args.max_regions} regions"
        )
        regions_to_collect = regions_to_collect[:args.max_regions]

    logger.info(f"Regions to collect: {regions_to_collect}")
    if args.delay_between_regions > 0 and len(regions_to_collect) > 1:
        logger.info(f"Delay between regions: {args.delay_between_regions}s")

    total_collected = 0
    for i, region_id in enumerate(regions_to_collect):
        collected = collect_hrrr_region(region_id, args.forecast_hours)
        total_collected += collected

        # Sleep between regions (not after the last one)
        if i < len(regions_to_collect) - 1 and args.delay_between_regions > 0:
            logger.info(
                f"Sleeping {args.delay_between_regions}s before next region "
                f"({i + 2}/{len(regions_to_collect)}: "
                f"{regions_to_collect[i + 1]})..."
            )
            time.sleep(args.delay_between_regions)

    logger.info("=" * 70)
    logger.info(f"COLLECTION COMPLETE: {total_collected} total records")
    logger.info("=" * 70)

    return 0 if total_collected > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
