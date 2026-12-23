#!/usr/bin/env python3
"""
GEFS (Global Ensemble Forecast System) Collector

GEFS Specifications:
- Resolution: 0.25 degree (pgrb2sp25)
- Members: 31 (1 control + 30 perturbations)
- Update frequency: 4x/day (00, 06, 12, 18 UTC)
- Forecast range: 0-384 hours (16 days)
- Data source: NOMADS GRIB2

Collects ensemble mean (geavg) and spread (gespr).
Spread = standard deviation across members = model uncertainty.
High spread indicates low confidence, critical for verification context.

Cron: 0 5,11,17,23 * * * (4x/day, 1hr after GFS)
"""
import sys
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Tuple
import requests
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.utils.storage import get_storage_path, check_available_space
from src.config import settings

# GEFS Configuration
GEFS_BASE_URL = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gefs_atmos_0p25s.pl"
GEFS_DATASET = "gefs_atmos_0p25s"

# Products to collect
GEFS_PRODUCTS = {
    'geavg': {
        'model_name': 'GEFS_MEAN',
        'description': 'Ensemble mean (31 members)',
    },
    'gespr': {
        'model_name': 'GEFS_SPREAD',
        'description': 'Ensemble spread (std dev across members)',
    },
}

# Regional boundaries (same as other collectors)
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


# GEFS variables
GEFS_VARIABLES = {
    'TMP': {'level': '2_m_above_ground', 'name': 'temperature_2m'},
    'UGRD': {'level': '10_m_above_ground', 'name': 'u_wind_10m'},
    'VGRD': {'level': '10_m_above_ground', 'name': 'v_wind_10m'},
    'PRMSL': {'level': 'mean_sea_level', 'name': 'mslp'},
    'APCP': {'level': 'surface', 'name': 'total_precipitation'},
    'PWAT': {'level': 'entire_atmosphere_%5C%28considered_as_a_single_layer%5C%29', 'name': 'precipitable_water'},
}

# Forecast hours to collect
DEFAULT_FORECAST_HOURS = [0, 6, 12, 24, 48, 72, 120, 168, 240]


def get_latest_gefs_cycle() -> Tuple[datetime, int]:
    """
    Get the latest available GEFS cycle.

    GEFS runs at 00, 06, 12, 18 UTC. Data available ~5 hours after.

    Returns:
        Tuple of (cycle_date, cycle_hour)
    """
    now = datetime.now(timezone.utc)
    safe_time = now - timedelta(hours=5)
    cycle_hour = (safe_time.hour // 6) * 6
    cycle_date = safe_time.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)

    logger.info(f"Latest GEFS cycle: {cycle_date.strftime('%Y%m%d')} {cycle_hour:02d}Z")
    return cycle_date, cycle_hour


def build_gefs_url(cycle_date: datetime, cycle_hour: int, forecast_hour: int,
                   product: str, region: Dict[str, float]) -> str:
    """
    Build NOMADS filter URL for GEFS ensemble data.

    Args:
        cycle_date: Model initialization date
        cycle_hour: Model initialization hour
        forecast_hour: Forecast lead time
        product: 'geavg' (mean) or 'gespr' (spread)
        region: Dictionary with lat/lon boundaries

    Returns:
        NOMADS filter URL
    """
    date_str = cycle_date.strftime('%Y%m%d')

    # GEFS file naming
    file_name = f"{product}.t{cycle_hour:02d}z.pgrb2s.0p25.f{forecast_hour:03d}"

    params = {
        'file': file_name,
        'dir': f'/gefs.{date_str}/{cycle_hour:02d}/atmos/pgrb2sp25',
        'subregion': '',
        'toplat': region['lat_max'],
        'leftlon': region['lon_min'],
        'rightlon': region['lon_max'],
        'bottomlat': region['lat_min'],
    }

    for var, config in GEFS_VARIABLES.items():
        level_key = f'lev_{config["level"]}'
        params[level_key] = 'on'
        params[f'var_{var}'] = 'on'

    query_parts = [f"{k}={v}" for k, v in params.items()]
    url = f"{GEFS_BASE_URL}?{'&'.join(query_parts)}"

    return url


def download_gefs_data(url: str, output_path: Path, max_retries: int = 3) -> bool:
    """Download GEFS GRIB2 data from NOMADS."""
    for attempt in range(max_retries):
        try:
            logger.info(f"Downloading GEFS data (attempt {attempt + 1}/{max_retries})")
            response = requests.get(url, timeout=120)
            response.raise_for_status()

            output_path.parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, 'wb') as f:
                f.write(response.content)

            file_size = output_path.stat().st_size / 1024
            logger.info(f"Downloaded {file_size:.1f} KB to {output_path.name}")
            return True

        except requests.exceptions.RequestException as e:
            logger.warning(f"Download attempt {attempt + 1} failed: {e}")
            if attempt < max_retries - 1:
                time.sleep(5 * (attempt + 1))

    logger.error(f"Failed to download after {max_retries} attempts")
    return False


def process_gefs_grib(grib_path: Path, model_name: str) -> List[Dict]:
    """
    Process GEFS GRIB2 file and extract forecast data.

    Args:
        grib_path: Path to GRIB2 file
        model_name: Database model name (GEFS_MEAN or GEFS_SPREAD)

    Returns:
        List of forecast records
    """
    try:
        import pygrib

        grbs = pygrib.open(str(grib_path))
        records = []

        var_map = {
            '2t': 'temperature_2m', 't2m': 'temperature_2m', 't': 'temperature_2m',
            '10u': 'u_wind_10m', 'u10': 'u_wind_10m',
            '10v': 'v_wind_10m', 'v10': 'v_wind_10m',
            'prmsl': 'mslp', 'msl': 'mslp',
            'tp': 'total_precipitation',
            'pwat': 'precipitable_water',
        }

        for grb in grbs:
            short_name = grb.shortName.lower()

            # Level-aware matching for temperature
            if short_name == 't' and grb.level != 2:
                continue

            if short_name not in var_map:
                continue

            var_name = var_map[short_name]

            valid_time = grb.validDate.replace(tzinfo=timezone.utc)
            analysis_time = grb.analDate.replace(tzinfo=timezone.utc)
            forecast_step_hours = int((valid_time - analysis_time).total_seconds() / 3600)

            lats, lons = grb.latlons()
            values = grb.values

            if lons.max() > 180:
                lons = np.where(lons > 180, lons - 360, lons)

            flat_lats = lats.flatten()
            flat_lons = lons.flatten()
            flat_values = values.flatten()
            valid_mask = ~np.isnan(flat_values)

            point_count = 0
            for lat, lon, val in zip(flat_lats[valid_mask], flat_lons[valid_mask], flat_values[valid_mask]):
                records.append({
                    'model_name': model_name,
                    'init_time': analysis_time,
                    'valid_time': valid_time,
                    'lead_time_hours': forecast_step_hours,
                    'location_lat': float(lat),
                    'location_lon': float(lon),
                    'variable': var_name,
                    'value': float(val),
                    'units': grb.units,
                })
                point_count += 1

            if point_count > 0:
                logger.info(f"Extracted {point_count} points for {var_name}")

        grbs.close()
        logger.info(f"Processed {len(records)} total points for {model_name}")
        return records

    except ImportError:
        logger.error("pygrib not installed")
        return []
    except Exception as e:
        logger.error(f"Error processing GEFS GRIB: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return []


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


def collect_gefs_region(region_id: str, forecast_hours: List[int] = None) -> int:
    """
    Collect GEFS mean and spread data for a specific region.

    Args:
        region_id: Region identifier
        forecast_hours: Forecast hours to collect

    Returns:
        Total number of records collected
    """
    if region_id not in REGIONS:
        logger.error(f"Unknown region: {region_id}")
        return 0

    region = REGIONS[region_id]
    forecast_hours = forecast_hours or DEFAULT_FORECAST_HOURS

    logger.info(f"Collecting GEFS data for {region['name']}")

    cycle_date, cycle_hour = get_latest_gefs_cycle()
    total_records = 0

    for product, product_config in GEFS_PRODUCTS.items():
        model_name = product_config['model_name']
        logger.info(f"Collecting {product} ({product_config['description']})")

        for fhour in forecast_hours:
            url = build_gefs_url(cycle_date, cycle_hour, fhour, product, region)

            output_file = f"gefs_{product}_{cycle_date.strftime('%Y%m%d')}_{cycle_hour:02d}z_f{fhour:03d}_{region_id}.grib2"
            storage_dir = get_storage_path('gefs', cycle_date, tier='local')
            storage_dir.mkdir(parents=True, exist_ok=True)
            output_path = storage_dir / output_file

            if download_gefs_data(url, output_path):
                records = process_gefs_grib(output_path, model_name)
                saved = save_to_database(records)
                total_records += saved
                output_path.unlink()
            else:
                logger.error(f"Failed to download {product} f{fhour:03d}")

    logger.info(f"Total GEFS records for {region['name']}: {total_records}")
    return total_records


def main():
    """Main entry point for GEFS collector."""
    parser = argparse.ArgumentParser(description='Collect GEFS ensemble mean and spread')
    parser.add_argument('--region', choices=list(REGIONS.keys()) + ['all'],
                        default='all', help='Region to collect')
    parser.add_argument('--forecast-hours', type=int, nargs='+',
                        default=DEFAULT_FORECAST_HOURS,
                        help='Forecast hours to collect')
    parser.add_argument('--product', choices=['all', 'geavg', 'gespr'],
                        default='all', help='GEFS product to collect')
    parser.add_argument('--delay-between-regions', type=int, default=30,
                        metavar='SECONDS',
                        help='Seconds to sleep between regions (default: 30)')
    parser.add_argument('--max-regions', type=int, default=0,
                        metavar='N',
                        help='Maximum regions to collect (0=all)')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("GEFS ENSEMBLE COLLECTOR")
    logger.info("=" * 70)
    logger.info("Products: Ensemble Mean + Spread (uncertainty)")
    logger.info("Members: 31 (1 control + 30 perturbations)")
    logger.info("Resolution: 0.25 degree")

    space_check = check_available_space('local')
    if 'free_space_gb' in space_check and space_check['free_space_gb'] < 10:
        logger.error(f"Insufficient disk space: {space_check['free_space_gb']:.1f} GB free")
        return 1

    # Filter products if specified
    if args.product != 'all':
        global GEFS_PRODUCTS
        GEFS_PRODUCTS = {args.product: GEFS_PRODUCTS[args.product]}

    regions_to_collect = list(REGIONS.keys()) if args.region == 'all' else [args.region]

    if args.max_regions > 0 and len(regions_to_collect) > args.max_regions:
        regions_to_collect = regions_to_collect[:args.max_regions]

    total_collected = 0
    for i, region_id in enumerate(regions_to_collect):
        collected = collect_gefs_region(region_id, args.forecast_hours)
        total_collected += collected

        if i < len(regions_to_collect) - 1 and args.delay_between_regions > 0:
            logger.info(f"Sleeping {args.delay_between_regions}s before next region...")
            time.sleep(args.delay_between_regions)

    logger.info("=" * 70)
    logger.info(f"GEFS COLLECTION COMPLETE: {total_collected} total records")
    logger.info("=" * 70)

    return 0 if total_collected > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
