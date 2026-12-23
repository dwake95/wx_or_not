#!/usr/bin/env python3
"""
WaveWatch III (WW3) Wave Model Forecast Data Collector

WW3 Specifications:
- Resolution: 0.25 degree global (GFS-Wave, gfswave.global.0p25)
- Update frequency: 4x/day (00, 06, 12, 18 UTC)
- Coverage: Global ocean
- Forecast range: 0-180 hours (3-hourly)
- Data source: NOAA NOMADS GRIB2

Key advantages:
- Best operational wave model for open ocean
- Includes swell partitioning (primary + wind waves)
- Essential for maritime and coastal operations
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


# WW3 Configuration
WW3_BASE_URL = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod"
MODEL_NAME = "WW3"

# Regional boundaries (same as GFS/NAM/HRRR for consistency)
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


# WW3 variables to extract from GRIB2
WW3_VARIABLES = {
    'HTSGW': 'significant_wave_height',   # meters
    'PERPW': 'primary_wave_period',        # seconds
    'DIRPW': 'primary_wave_direction',     # degrees
    'WVHGT': 'wind_wave_height',           # meters
    'SWELL': 'swell_height',              # meters
    'SWPER': 'swell_period',              # seconds
    'SWDIR': 'swell_direction',           # degrees
}

# pygrib short name mapping (GRIB2 shortName -> our variable name)
GRIB_VAR_MAP = {
    'swh': 'significant_wave_height',
    'shww': 'wind_wave_height',
    'shts': 'swell_height',
    'mpww': 'primary_wave_period',
    'mwp': 'primary_wave_period',
    'perpw': 'primary_wave_period',
    'mdww': 'primary_wave_direction',
    'mwd': 'primary_wave_direction',
    'dirpw': 'primary_wave_direction',
    'wvhgt': 'wind_wave_height',
    'swell': 'swell_height',
    'swper': 'swell_period',
    'mps': 'swell_period',
    'swdir': 'swell_direction',
    'mds': 'swell_direction',
    'mpts': 'swell_period',
}

# Forecast hours to collect (3-hourly out to 72h, then 6-hourly)
DEFAULT_FORECAST_HOURS = [0, 3, 6, 12, 24, 48, 72]


def get_latest_ww3_cycle() -> Tuple[datetime, int]:
    """
    Get the latest available WW3 cycle.

    WW3 runs at 00, 06, 12, 18 UTC. Data is typically available 4-5 hours
    after cycle time.

    Returns:
        Tuple of (cycle_date, cycle_hour)
    """
    now = datetime.now(timezone.utc)
    # Subtract 5 hours to ensure data is available
    safe_time = now - timedelta(hours=5)

    # Round down to nearest 6-hour cycle
    cycle_hour = (safe_time.hour // 6) * 6
    cycle_date = safe_time.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)

    logger.info(f"Latest WW3 cycle: {cycle_date.strftime('%Y%m%d')} {cycle_hour:02d}Z")
    return cycle_date, cycle_hour


def build_ww3_url(cycle_date: datetime, cycle_hour: int, forecast_hour: int) -> str:
    """
    Build NOMADS URL for WW3 GRIB2 data.

    NCEP retired the standalone multi_1 (WW3 multi-grid) system in 2021.
    Global wave output now ships with GFS as GFS-Wave.

    File pattern: gfswave.tXXz.global.0p25.fYYY.grib2
    Directory: /gfs.YYYYMMDD/XX/wave/gridded/

    Args:
        cycle_date: Model initialization date
        cycle_hour: Model initialization hour (0, 6, 12, 18)
        forecast_hour: Forecast lead time in hours

    Returns:
        Full URL to WW3 GRIB2 file
    """
    date_str = cycle_date.strftime('%Y%m%d')
    file_name = f"gfswave.t{cycle_hour:02d}z.global.0p25.f{forecast_hour:03d}.grib2"
    url = f"{WW3_BASE_URL}/gfs.{date_str}/{cycle_hour:02d}/wave/gridded/{file_name}"
    return url


def download_ww3_data(url: str, output_path: Path, max_retries: int = 3) -> bool:
    """
    Download WW3 GRIB2 data from NOMADS.

    Args:
        url: NOMADS URL
        output_path: Where to save the data
        max_retries: Maximum download attempts

    Returns:
        True if download successful, False otherwise
    """
    for attempt in range(max_retries):
        try:
            logger.info(f"Downloading WW3 data (attempt {attempt + 1}/{max_retries})")
            logger.debug(f"URL: {url}")

            response = requests.get(url, timeout=180)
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
                time.sleep(5 * (attempt + 1))

    logger.error(f"Failed to download after {max_retries} attempts")
    return False


def process_ww3_grib(grib_path: Path, region: Dict[str, float]) -> List[Dict]:
    """
    Process WW3 GRIB2 file and extract wave forecast data using pygrib.

    Extracts data only within the specified regional bounding box.

    Args:
        grib_path: Path to GRIB2 file
        region: Dictionary with lat/lon boundaries

    Returns:
        List of forecast records ready for database insertion
    """
    try:
        logger.info(f"Processing GRIB file: {grib_path.name}")

        grbs = pygrib.open(str(grib_path))
        records = []

        for grb in grbs:
            short_name = grb.shortName.lower()

            # Map GRIB short name to our variable name
            var_name = GRIB_VAR_MAP.get(short_name)
            if var_name is None:
                logger.debug(f"Skipping variable {grb.shortName} ({grb.name})")
                continue

            logger.info(f"Processing {grb.name} ({grb.shortName}) -> {var_name}")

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

            # Create regional mask
            mask = (
                (lats >= region['lat_min']) & (lats <= region['lat_max']) &
                (lons >= region['lon_min']) & (lons <= region['lon_max'])
            )

            # Extract regional data
            regional_lats = lats[mask]
            regional_lons = lons[mask]
            regional_values = values[mask]

            # Remove NaN/invalid values
            valid_mask = ~np.isnan(regional_values)

            units = grb.units
            point_count = 0

            for lat, lon, val in zip(regional_lats[valid_mask],
                                     regional_lons[valid_mask],
                                     regional_values[valid_mask]):
                records.append({
                    'model_name': MODEL_NAME,
                    'init_time': analysis_time,
                    'valid_time': valid_time,
                    'lead_time_hours': forecast_step_hours,
                    'location_lat': float(lat),
                    'location_lon': float(lon),
                    'variable': var_name,
                    'value': float(val),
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


def collect_ww3_region(region_id: str, forecast_hours: List[int] = None) -> int:
    """
    Collect WW3 data for a specific region.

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

    logger.info(f"Collecting WW3 data for {region['name']}")
    logger.info(f"Forecast hours: {forecast_hours}")

    # Get latest cycle
    cycle_date, cycle_hour = get_latest_ww3_cycle()

    total_records = 0

    for fhour in forecast_hours:
        logger.info(f"Processing forecast hour {fhour}")

        # Build download URL
        url = build_ww3_url(cycle_date, cycle_hour, fhour)

        # Download data
        output_file = f"ww3_{cycle_date.strftime('%Y%m%d')}_{cycle_hour:02d}z_f{fhour:03d}_{region_id}.grib2"
        storage_dir = get_storage_path('ww3', cycle_date, tier='local')
        storage_dir.mkdir(parents=True, exist_ok=True)
        output_path = storage_dir / output_file

        if download_ww3_data(url, output_path):
            # Process GRIB2 file
            records = process_ww3_grib(output_path, region)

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
    """Main entry point for WW3 collector."""
    parser = argparse.ArgumentParser(description='Collect WW3 wave forecast data')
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
    logger.info("WW3 WAVE MODEL DATA COLLECTOR")
    logger.info("=" * 70)
    logger.info(f"Model: {MODEL_NAME}")
    logger.info(f"Resolution: 0.25 degree global (GFS-Wave global.0p25)")
    logger.info(f"Update frequency: 4x/day (00, 06, 12, 18 UTC)")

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
        collected = collect_ww3_region(region_id, args.forecast_hours)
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
