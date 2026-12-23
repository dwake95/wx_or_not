#!/usr/bin/env python3
"""
ECMWF Open Data Collector (IFS + AIFS)

ECMWF went fully open October 2025. Uses the official ecmwf-opendata Python client.

Models collected:
- IFS (Integrated Forecast System) - best global deterministic model
- AIFS (AI-based Forecast System) - ECMWF's AI model

Specifications:
- Resolution: 0.25 degree (IFS), 0.25 degree (AIFS)
- Update frequency: 2x/day (00Z, 12Z)
- Data availability: ~7 hours after cycle time
- Coverage: Global
- Data source: ECMWF Open Data via ecmwf-opendata client

Cron: 0 7,19 * * *
"""
import sys
import argparse
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Tuple, Optional
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.utils.storage import get_storage_path, check_available_space
from src.config import settings

# ECMWF model configurations
ECMWF_MODELS = {
    'ifs': {
        'model_name': 'ECMWF_IFS',
        'description': 'ECMWF Integrated Forecast System',
        'params': ['2t', '10u', '10v', 'msl', 'tp', '2d', 'tcwv', 'swh'],
    },
    'aifs-single': {
        'model_name': 'ECMWF_AIFS',
        'description': 'ECMWF AI Forecast System',
        # AIFS may not support all params (e.g., swh); we try and skip failures
        'params': ['2t', '10u', '10v', 'msl', 'tp', '2d', 'tcwv'],
    },
}

# Parameter to standard variable name mapping
PARAM_MAP = {
    '2t': {'variable': 'temperature_2m', 'units': 'K'},
    '10u': {'variable': 'u_wind_10m', 'units': 'm/s'},
    '10v': {'variable': 'v_wind_10m', 'units': 'm/s'},
    'msl': {'variable': 'mslp', 'units': 'Pa'},
    'tp': {'variable': 'total_precipitation', 'units': 'kg/m^2'},
    '2d': {'variable': 'dewpoint_2m', 'units': 'K'},
    'tcwv': {'variable': 'precipitable_water', 'units': 'kg/m^2'},
    'swh': {'variable': 'significant_wave_height', 'units': 'm'},
}

# Forecast steps to collect
FORECAST_STEPS = [0, 6, 12, 24, 48, 72, 96, 120]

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



def get_latest_ecmwf_cycle() -> Tuple[datetime, int]:
    """
    Get the latest available ECMWF cycle.

    ECMWF runs at 00Z and 12Z. Data is available ~7 hours after cycle time.

    Returns:
        Tuple of (cycle_date, cycle_hour)
    """
    now = datetime.now(timezone.utc)
    safe_time = now - timedelta(hours=7)

    # Round down to nearest 12-hour cycle
    cycle_hour = (safe_time.hour // 12) * 12
    cycle_date = safe_time.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)

    logger.info(f"Latest ECMWF cycle: {cycle_date.strftime('%Y%m%d')} {cycle_hour:02d}Z")
    return cycle_date, cycle_hour


def download_ecmwf_data(model_id: str, cycle_date: datetime, cycle_hour: int,
                        target_path: Path, params: List[str]) -> bool:
    """
    Download ECMWF open data using the official client.

    Args:
        model_id: ECMWF model identifier ('ifs' or 'aifs-single')
        cycle_date: Model initialization date
        cycle_hour: Model initialization hour (0 or 12)
        target_path: Where to save the GRIB2 file
        params: List of ECMWF parameter short names

    Returns:
        True if download successful
    """
    try:
        from ecmwf.opendata import Client

        client = Client("ecmwf")

        logger.info(f"Downloading ECMWF {model_id} data for {cycle_date.strftime('%Y%m%d')} {cycle_hour:02d}Z")

        target_path.parent.mkdir(parents=True, exist_ok=True)

        client.retrieve(
            model=model_id,
            resol="0p25",
            stream="oper",
            type="fc",
            step=FORECAST_STEPS,
            param=params,
            target=str(target_path),
        )

        file_size = target_path.stat().st_size / (1024 * 1024)
        logger.info(f"Downloaded {file_size:.1f} MB to {target_path.name}")
        return True

    except ImportError:
        logger.error("ecmwf-opendata package not installed. Run: pip install ecmwf-opendata")
        return False
    except Exception as e:
        logger.error(f"Failed to download ECMWF {model_id}: {e}")
        return False


def process_ecmwf_grib(grib_path: Path, model_name: str, region: Dict) -> List[Dict]:
    """
    Process ECMWF GRIB2 file and extract forecast data for a region.

    Args:
        grib_path: Path to GRIB2 file
        model_name: Model name for database storage
        region: Dictionary with lat/lon boundaries

    Returns:
        List of forecast records ready for database insertion
    """
    try:
        import pygrib

        logger.info(f"Processing ECMWF GRIB file: {grib_path.name} for region")

        grbs = pygrib.open(str(grib_path))
        records = []

        # ECMWF GRIB short name to our variable mapping
        var_map = {
            '2t': 'temperature_2m',
            't2m': 'temperature_2m',
            '10u': 'u_wind_10m',
            'u10': 'u_wind_10m',
            '10v': 'v_wind_10m',
            'v10': 'v_wind_10m',
            'msl': 'mslp',
            'tp': 'total_precipitation',
            '2d': 'dewpoint_2m',
            'd2m': 'dewpoint_2m',
            'tcwv': 'precipitable_water',
            'swh': 'significant_wave_height',
        }

        for grb in grbs:
            short_name = grb.shortName
            if short_name not in var_map:
                continue

            var_name = var_map[short_name]

            valid_time = grb.validDate.replace(tzinfo=timezone.utc)
            analysis_time = grb.analDate.replace(tzinfo=timezone.utc)
            forecast_step_hours = int((valid_time - analysis_time).total_seconds() / 3600)

            lats, lons = grb.latlons()
            values = grb.values

            # Convert longitudes from 0-360 to -180-180 if needed
            if lons.max() > 180:
                lons = np.where(lons > 180, lons - 360, lons)

            # Apply regional mask
            mask = (
                (lats >= region['lat_min']) & (lats <= region['lat_max']) &
                (lons >= region['lon_min']) & (lons <= region['lon_max'])
            )

            flat_lats = lats[mask].flatten()
            flat_lons = lons[mask].flatten()
            flat_values = values[mask].flatten()

            valid_mask = ~np.isnan(flat_values)
            units = grb.units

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
                    'units': units,
                })
                point_count += 1

            if point_count > 0:
                logger.info(f"Extracted {point_count} points for {var_name} (step {forecast_step_hours}h)")

        grbs.close()
        logger.info(f"Processed {len(records)} total records for {model_name}")
        return records

    except ImportError:
        logger.error("pygrib not installed. Run: pip install pygrib")
        return []
    except Exception as e:
        logger.error(f"Error processing ECMWF GRIB: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return []


def save_to_database(records: List[Dict]) -> int:
    """Save forecast records to database."""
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


def collect_ecmwf_model(model_id: str, model_config: Dict,
                        cycle_date: datetime = None, cycle_hour: int = None) -> int:
    """
    Collect ECMWF data for a single model across all regions.

    Args:
        model_id: ECMWF model identifier
        model_config: Model configuration dict
        cycle_date: Optional override for cycle date
        cycle_hour: Optional override for cycle hour

    Returns:
        Total number of records collected
    """
    if cycle_date is None or cycle_hour is None:
        cycle_date, cycle_hour = get_latest_ecmwf_cycle()

    model_name = model_config['model_name']
    logger.info(f"Collecting {model_name} ({model_config['description']})")

    total_records = 0

    with tempfile.TemporaryDirectory() as temp_dir:
        grib_path = Path(temp_dir) / f"ecmwf_{model_id}_{cycle_date.strftime('%Y%m%d')}_{cycle_hour:02d}z.grib2"

        if not download_ecmwf_data(model_id, cycle_date, cycle_hour, grib_path, model_config['params']):
            logger.error(f"Failed to download {model_name}")
            return 0

        for region_id, region in REGIONS.items():
            logger.info(f"Processing region: {region['name']}")
            records = process_ecmwf_grib(grib_path, model_name, region)
            saved = save_to_database(records)
            total_records += saved
            logger.info(f"{region['name']}: {saved} records saved")

    return total_records


def main():
    """Main entry point for ECMWF collector."""
    parser = argparse.ArgumentParser(description='Collect ECMWF Open Data forecasts (IFS + AIFS)')
    parser.add_argument('--model', choices=list(ECMWF_MODELS.keys()) + ['all'],
                        default='all', help='ECMWF model to collect')
    parser.add_argument('--delay-between-models', type=int, default=30,
                        metavar='SECONDS',
                        help='Seconds to sleep between model collections (default: 30)')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("ECMWF OPEN DATA COLLECTOR")
    logger.info("=" * 70)
    logger.info("Models: IFS (deterministic) + AIFS (AI-based)")
    logger.info("Resolution: 0.25 degree")
    logger.info("Update frequency: 2x/day (00Z, 12Z)")

    # Check disk space
    space_check = check_available_space('local')
    if 'free_space_gb' in space_check and space_check['free_space_gb'] < 10:
        logger.error(f"Insufficient disk space: {space_check['free_space_gb']:.1f} GB free")
        return 1

    # Determine models to collect
    if args.model == 'all':
        models_to_collect = list(ECMWF_MODELS.items())
    else:
        models_to_collect = [(args.model, ECMWF_MODELS[args.model])]

    total_collected = 0
    for i, (model_id, model_config) in enumerate(models_to_collect):
        collected = collect_ecmwf_model(model_id, model_config)
        total_collected += collected

        if i < len(models_to_collect) - 1 and args.delay_between_models > 0:
            logger.info(f"Sleeping {args.delay_between_models}s before next model...")
            time.sleep(args.delay_between_models)

    logger.info("=" * 70)
    logger.info(f"ECMWF COLLECTION COMPLETE: {total_collected} total records")
    logger.info("=" * 70)

    return 0 if total_collected > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
