#!/usr/bin/env python3
"""
HYCOM (HYbrid Coordinate Ocean Model) Data Collector

HYCOM Specifications:
- Resolution: 0.08 degree global (~9km)
- Update frequency: Daily
- Coverage: Global ocean
- Data source: HYCOM OPeNDAP (direct query, no file download)
- Experiment: GLBy0.08/expt_93.0

Variables collected:
- Sea surface temperature (water_temp at 0m depth)
- Surface salinity
- Surface currents (u/v components, combined to speed/direction)

Key advantages:
- High-resolution ocean model
- Real-time data access via OPeNDAP
- Essential for maritime operations, SST forecasting, current prediction
"""
import sys
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Tuple, Optional
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.config import settings

try:
    import xarray as xr
except ImportError:
    logger.error("xarray is required for HYCOM OPeNDAP access. Install with: pip install xarray netCDF4")
    sys.exit(1)


# HYCOM Configuration
HYCOM_BASE_URL = "https://tds.hycom.org/thredds/dodsC/GLBy0.08/expt_93.0"
MODEL_NAME = "HYCOM"

# Regional boundaries (same as other collectors)
REGIONS = {
    'southern_ca': {
        'name': 'Southern California',
        'lat_min': 30.0, 'lat_max': 36.0,
        'lon_min': -122.0, 'lon_max': -114.0
    },
    'colorado': {
        'name': 'Colorado Rockies',
        'lat_min': 37.0, 'lat_max': 42.0,
        'lon_min': -110.0, 'lon_max': -104.0
    },
    'great_lakes': {
        'name': 'Great Lakes',
        'lat_min': 40.0, 'lat_max': 48.0,
        'lon_min': -92.0, 'lon_max': -78.0
    },
    'gulf_coast': {
        'name': 'Gulf Coast',
        'lat_min': 26.0, 'lat_max': 32.0,
        'lon_min': -98.0, 'lon_max': -87.0
    },
    'pacific_nw': {
        'name': 'Pacific Northwest',
        'lat_min': 43.0, 'lat_max': 50.0,
        'lon_min': -128.0, 'lon_max': -120.0
    }
}

# HYCOM variables to collect
HYCOM_VARIABLES = {
    'water_temp': {
        'opendap_name': 'water_temp',
        'db_variable': 'water_temperature',
        'units': 'K',
        'depth_index': 0,  # surface (0m)
        'convert': lambda x: x + 273.15,  # HYCOM is Celsius, store as Kelvin
    },
    'salinity': {
        'opendap_name': 'salinity',
        'db_variable': 'salinity',
        'units': 'PSU',
        'depth_index': 0,
        'convert': lambda x: x,
    },
    'water_u': {
        'opendap_name': 'water_u',
        'db_variable': 'ocean_current_u',
        'units': 'm/s',
        'depth_index': 0,
        'convert': lambda x: x,
    },
    'water_v': {
        'opendap_name': 'water_v',
        'db_variable': 'ocean_current_v',
        'units': 'm/s',
        'depth_index': 0,
        'convert': lambda x: x,
    },
}


def get_latest_hycom_time() -> datetime:
    """
    Get the latest available HYCOM analysis time.

    HYCOM updates daily. Data is typically available with a 1-2 day lag.

    Returns:
        Latest available datetime
    """
    now = datetime.now(timezone.utc)
    # Subtract 2 days to ensure data is available
    safe_time = now - timedelta(days=2)
    analysis_time = safe_time.replace(hour=0, minute=0, second=0, microsecond=0)

    logger.info(f"Latest HYCOM analysis time: {analysis_time.strftime('%Y-%m-%d %H:%M UTC')}")
    return analysis_time


def lon_to_hycom(lon: float) -> float:
    """
    Convert longitude from -180/180 to HYCOM's 0-360 convention.

    Args:
        lon: Longitude in -180 to 180 range

    Returns:
        Longitude in 0 to 360 range
    """
    return lon % 360


def query_hycom_opendap(region: Dict[str, float], analysis_time: datetime,
                        max_retries: int = 3) -> Optional[xr.Dataset]:
    """
    Query HYCOM OPeNDAP server for a regional subset.

    Uses xarray's lazy loading to only download data within the regional
    bounding box, minimizing data transfer.

    Args:
        region: Dictionary with lat/lon boundaries
        analysis_time: Target analysis time
        max_retries: Maximum query attempts

    Returns:
        xarray Dataset with HYCOM data, or None on failure
    """
    # Convert longitudes to HYCOM convention (0-360)
    lon_min = lon_to_hycom(region['lon_min'])
    lon_max = lon_to_hycom(region['lon_max'])

    for attempt in range(max_retries):
        try:
            logger.info(f"Querying HYCOM OPeNDAP (attempt {attempt + 1}/{max_retries})")
            logger.info(f"Region: lat [{region['lat_min']}, {region['lat_max']}], "
                       f"lon [{lon_min}, {lon_max}]")

            # Open OPeNDAP dataset with xarray
            ds = xr.open_dataset(
                HYCOM_BASE_URL,
                decode_times=True,
                drop_variables=['tau'],
            )

            # Select nearest time
            # HYCOM 'time' coord is naive datetime64[ns]; strip tzinfo to allow comparison
            ds = ds.sel(time=analysis_time.replace(tzinfo=None), method='nearest')

            # Select surface depth (index 0)
            if 'depth' in ds.dims:
                ds = ds.isel(depth=0)

            # Select regional subset
            # Handle longitude wrapping for regions crossing 0/360
            if lon_min <= lon_max:
                ds = ds.sel(
                    lat=slice(region['lat_min'], region['lat_max']),
                    lon=slice(lon_min, lon_max)
                )
            else:
                # Region crosses the date line
                ds_left = ds.sel(
                    lat=slice(region['lat_min'], region['lat_max']),
                    lon=slice(lon_min, 360)
                )
                ds_right = ds.sel(
                    lat=slice(region['lat_min'], region['lat_max']),
                    lon=slice(0, lon_max)
                )
                ds = xr.concat([ds_left, ds_right], dim='lon')

            # Load data into memory
            ds.load()

            logger.info(f"HYCOM data loaded: {dict(ds.dims)}")
            return ds

        except Exception as e:
            logger.warning(f"OPeNDAP query attempt {attempt + 1} failed: {e}")
            if attempt < max_retries - 1:
                time.sleep(10 * (attempt + 1))

    logger.error(f"Failed to query HYCOM after {max_retries} attempts")
    return None


def process_hycom_data(ds: xr.Dataset, region_name: str,
                       analysis_time: datetime) -> List[Dict]:
    """
    Process HYCOM xarray Dataset and extract ocean data records.

    Also computes derived variables:
    - current_speed: sqrt(u^2 + v^2)
    - current_direction: atan2(u, v) converted to meteorological convention

    Args:
        ds: xarray Dataset from HYCOM
        region_name: Name of the region
        analysis_time: Analysis time for this data

    Returns:
        List of forecast records ready for database insertion
    """
    records = []

    # Get actual time from dataset
    if 'time' in ds.coords:
        valid_time = datetime.fromtimestamp(
            ds.time.values.astype('datetime64[s]').astype('int64'),
            tz=timezone.utc
        ) if hasattr(ds.time.values, 'astype') else analysis_time
    else:
        valid_time = analysis_time

    # Get latitude and longitude arrays
    lats = ds.lat.values
    lons = ds.lon.values

    # Convert HYCOM longitudes (0-360) back to -180/180
    lons_converted = np.where(lons > 180, lons - 360, lons)

    lon_grid, lat_grid = np.meshgrid(lons_converted, lats)

    # Process each variable
    for var_key, var_config in HYCOM_VARIABLES.items():
        opendap_name = var_config['opendap_name']

        if opendap_name not in ds:
            logger.warning(f"Variable {opendap_name} not found in dataset")
            continue

        data = ds[opendap_name].values
        if data.ndim > 2:
            data = data.squeeze()

        # Apply conversion
        converted = var_config['convert'](data)

        # Flatten and filter valid points
        flat_lats = lat_grid.flatten()
        flat_lons = lon_grid.flatten()
        flat_values = converted.flatten()

        valid_mask = ~np.isnan(flat_values)

        point_count = 0
        for lat, lon, val in zip(flat_lats[valid_mask],
                                 flat_lons[valid_mask],
                                 flat_values[valid_mask]):
            records.append({
                'model_name': MODEL_NAME,
                'init_time': analysis_time,
                'valid_time': valid_time,
                'lead_time_hours': 0,  # Analysis, not forecast
                'location_lat': float(lat),
                'location_lon': float(lon),
                'variable': var_config['db_variable'],
                'value': float(val),
                'units': var_config['units']
            })
            point_count += 1

        logger.info(f"Extracted {point_count} points for {var_config['db_variable']}")

    # Compute derived current speed and direction
    if 'water_u' in ds and 'water_v' in ds:
        u_data = ds['water_u'].values.squeeze()
        v_data = ds['water_v'].values.squeeze()

        speed = np.sqrt(u_data**2 + v_data**2)
        # Meteorological convention: direction current is flowing TO
        direction = (np.degrees(np.arctan2(u_data, v_data)) + 360) % 360

        for derived_var, derived_data, units in [
            ('ocean_current_speed', speed, 'm/s'),
            ('ocean_current_direction', direction, 'degrees')
        ]:
            flat_values = derived_data.flatten()
            valid_mask = ~np.isnan(flat_values)

            point_count = 0
            for lat, lon, val in zip(flat_lats[valid_mask],
                                     flat_lons[valid_mask],
                                     flat_values[valid_mask]):
                records.append({
                    'model_name': MODEL_NAME,
                    'init_time': analysis_time,
                    'valid_time': valid_time,
                    'lead_time_hours': 0,
                    'location_lat': float(lat),
                    'location_lon': float(lon),
                    'variable': derived_var,
                    'value': float(val),
                    'units': units
                })
                point_count += 1

            logger.info(f"Extracted {point_count} points for {derived_var} (derived)")

    logger.info(f"Processed {len(records)} total records for {region_name}")
    return records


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


def collect_hycom_region(region_id: str) -> int:
    """
    Collect HYCOM data for a specific region.

    Args:
        region_id: Region identifier (e.g., 'southern_ca')

    Returns:
        Total number of records collected
    """
    if region_id not in REGIONS:
        logger.error(f"Unknown region: {region_id}")
        return 0

    region = REGIONS[region_id]
    logger.info(f"Collecting HYCOM data for {region['name']}")

    # Get latest analysis time
    analysis_time = get_latest_hycom_time()

    # Query OPeNDAP
    ds = query_hycom_opendap(region, analysis_time)
    if ds is None:
        logger.error(f"Failed to retrieve HYCOM data for {region['name']}")
        return 0

    # Process data
    records = process_hycom_data(ds, region['name'], analysis_time)

    # Close dataset
    ds.close()

    # Save to database
    saved = save_to_database(records)

    logger.info(f"Total records collected for {region['name']}: {saved}")
    return saved


def main():
    """Main entry point for HYCOM collector."""
    parser = argparse.ArgumentParser(description='Collect HYCOM ocean model data')
    parser.add_argument('--region', choices=list(REGIONS.keys()) + ['all'],
                       default='all', help='Region to collect data for')
    parser.add_argument('--delay-between-regions', type=int, default=30,
                       metavar='SECONDS',
                       help='Seconds to sleep between region collections (default: 30)')
    parser.add_argument('--max-regions', type=int, default=0,
                       metavar='N',
                       help='Maximum number of regions to collect in one run, 0=all (default: 0)')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("HYCOM OCEAN MODEL DATA COLLECTOR")
    logger.info("=" * 70)
    logger.info(f"Model: {MODEL_NAME}")
    logger.info(f"Resolution: 0.08 degree global (~9km)")
    logger.info(f"Update frequency: Daily")
    logger.info(f"Data access: OPeNDAP (direct query)")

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

    total_collected = 0
    for i, region_id in enumerate(regions_to_collect):
        collected = collect_hycom_region(region_id)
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
