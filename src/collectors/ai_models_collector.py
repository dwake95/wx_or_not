#!/usr/bin/env python3
"""
AI Weather Model Collector

Collects AI-based weather model forecasts from multiple sources:
- ECMWF AIFS via ecmwf-opendata (covered by ecmwf_collector.py, but also here for dedicated runs)
- Open-Meteo seamless blends (icon_seamless, gfs_seamless)
- NOAA AIGFS from NOMADS (GraphCast-based, launched Dec 2025)

AI models are increasingly competitive with traditional NWP and provide
independent forecast perspectives valuable for verification.

Cron: 30 7,19 * * * (after ECMWF collector)
"""
import sys
import argparse
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Tuple, Optional
import requests
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.collectors.open_meteo_collector import get_stations_from_db  # noqa: E402
from src.utils.database import get_db_connection
from src.collectors import om_run_meta, om_run_ledger
from src.utils.storage import get_storage_path, check_available_space
from src.config import settings

# NOMADS base for AIGFS
AIGFS_BASE_URL = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/aigfs/prod"

# Open-Meteo seamless blend models
OPEN_METEO_SEAMLESS_MODELS = {
    'icon_seamless': 'DWD_ICON_SEAMLESS',
    'gfs_seamless': 'GFS_SEAMLESS',
}

# Open-Meteo hourly variables
HOURLY_VARIABLES = [
    'temperature_2m',
    'wind_speed_10m',
    'wind_direction_10m',
    'surface_pressure',
    'precipitation',
    'dew_point_2m',
]

VARIABLE_MAP = {
    'temperature_2m': {'variable': 'temperature_2m', 'units': 'C'},
    'wind_speed_10m': {'variable': 'wind_speed_10m', 'units': 'm/s'},
    'wind_direction_10m': {'variable': 'wind_direction_10m', 'units': 'degrees'},
    'surface_pressure': {'variable': 'surface_pressure', 'units': 'hPa'},
    'precipitation': {'variable': 'total_precipitation', 'units': 'mm'},
    'dew_point_2m': {'variable': 'dewpoint_2m', 'units': 'C'},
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


# Key observation stations for Open-Meteo queries
OBSERVATION_STATIONS = {
    'KSAN': {'name': 'San Diego', 'lat': 32.73, 'lon': -117.17},
    'KLAX': {'name': 'Los Angeles', 'lat': 34.05, 'lon': -118.24},
    'KDEN': {'name': 'Denver', 'lat': 39.86, 'lon': -104.67},
    'KORD': {'name': 'Chicago', 'lat': 41.98, 'lon': -87.90},
    'KIAH': {'name': 'Houston', 'lat': 29.98, 'lon': -95.34},
    'KSEA': {'name': 'Seattle', 'lat': 47.45, 'lon': -122.31},
}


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


# --- NOAA AIGFS Collection ---

def get_latest_aigfs_cycle() -> Tuple[datetime, int]:
    """
    Get the latest available AIGFS cycle.

    AIGFS runs at 00Z, 06Z, 12Z, 18Z. Data typically available ~5 hours after.

    Returns:
        Tuple of (cycle_date, cycle_hour)
    """
    now = datetime.now(timezone.utc)
    safe_time = now - timedelta(hours=5)
    cycle_hour = (safe_time.hour // 6) * 6
    cycle_date = safe_time.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)
    logger.info(f"Latest AIGFS cycle: {cycle_date.strftime('%Y%m%d')} {cycle_hour:02d}Z")
    return cycle_date, cycle_hour


def check_aigfs_available(cycle_date: datetime, cycle_hour: int) -> bool:
    """Check if AIGFS data is available on NOMADS."""
    date_str = cycle_date.strftime('%Y%m%d')
    url = f"{AIGFS_BASE_URL}/aigfs.{date_str}/{cycle_hour:02d}/"
    try:
        response = requests.head(url, timeout=15)
        return response.status_code == 200
    except requests.exceptions.RequestException:
        return False


def download_aigfs_grib(cycle_date: datetime, cycle_hour: int,
                        forecast_hour: int, output_path: Path) -> bool:
    """
    Download AIGFS GRIB2 file from NOMADS.

    Args:
        cycle_date: Cycle date
        cycle_hour: Cycle hour
        forecast_hour: Forecast lead time
        output_path: Where to save the file

    Returns:
        True if successful
    """
    date_str = cycle_date.strftime('%Y%m%d')
    # AIGFS file pattern (may vary; try common patterns)
    file_name = f"aigfs.t{cycle_hour:02d}z.pgrb2.0p25.f{forecast_hour:03d}"
    url = f"{AIGFS_BASE_URL}/aigfs.{date_str}/{cycle_hour:02d}/atmos/{file_name}"

    try:
        logger.info(f"Downloading AIGFS f{forecast_hour:03d}")
        response = requests.get(url, timeout=120)
        response.raise_for_status()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'wb') as f:
            f.write(response.content)

        file_size = output_path.stat().st_size / 1024
        logger.info(f"Downloaded AIGFS {file_size:.1f} KB")
        return True

    except requests.exceptions.RequestException as e:
        logger.warning(f"AIGFS download failed: {e}")
        return False


def process_aigfs_grib(grib_path: Path, region: Dict) -> List[Dict]:
    """
    Process AIGFS GRIB2 file (same format as GFS).

    Args:
        grib_path: Path to GRIB2 file
        region: Dictionary with lat/lon boundaries

    Returns:
        List of forecast records
    """
    try:
        import pygrib

        grbs = pygrib.open(str(grib_path))
        records = []

        var_map = {
            '2t': 'temperature_2m', 't2m': 'temperature_2m',
            '10u': 'u_wind_10m', 'u10': 'u_wind_10m',
            '10v': 'v_wind_10m', 'v10': 'v_wind_10m',
            'msl': 'mslp', 'prmsl': 'mslp',
            'tp': 'total_precipitation',
            'pwat': 'precipitable_water',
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

            if lons.max() > 180:
                lons = np.where(lons > 180, lons - 360, lons)

            mask = (
                (lats >= region['lat_min']) & (lats <= region['lat_max']) &
                (lons >= region['lon_min']) & (lons <= region['lon_max'])
            )

            flat_lats = lats[mask].flatten()
            flat_lons = lons[mask].flatten()
            flat_values = values[mask].flatten()
            valid_mask = ~np.isnan(flat_values)

            for lat, lon, val in zip(flat_lats[valid_mask], flat_lons[valid_mask], flat_values[valid_mask]):
                records.append({
                    'model_name': 'NOAA_AIGFS',
                    'init_time': analysis_time,
                    'valid_time': valid_time,
                    'lead_time_hours': forecast_step_hours,
                    'location_lat': float(lat),
                    'location_lon': float(lon),
                    'variable': var_name,
                    'value': float(val),
                    'units': grb.units,
                })

        grbs.close()
        return records

    except ImportError:
        logger.error("pygrib not installed")
        return []
    except Exception as e:
        logger.error(f"Error processing AIGFS GRIB: {e}")
        return []


def collect_aigfs() -> int:
    """Collect NOAA AIGFS data from NOMADS."""
    cycle_date, cycle_hour = get_latest_aigfs_cycle()

    if not check_aigfs_available(cycle_date, cycle_hour):
        logger.warning("AIGFS data not yet available on NOMADS")
        return 0

    total_records = 0
    forecast_hours = [0, 6, 12, 24, 48, 72, 96, 120]

    with tempfile.TemporaryDirectory() as temp_dir:
        for fhour in forecast_hours:
            grib_path = Path(temp_dir) / f"aigfs_f{fhour:03d}.grib2"

            if not download_aigfs_grib(cycle_date, cycle_hour, fhour, grib_path):
                continue

            for region_id, region in REGIONS.items():
                records = process_aigfs_grib(grib_path, region)
                saved = save_to_database(records)
                total_records += saved

            grib_path.unlink(missing_ok=True)

    logger.info(f"AIGFS: {total_records} total records collected")
    return total_records


# --- Open-Meteo Seamless Blends ---

def collect_seamless_blends() -> int:
    """Collect seamless blend models from Open-Meteo."""
    total_records = 0
    models = list(OPEN_METEO_SEAMLESS_MODELS.keys())

    # The run times, resolved once per invocation from Open-Meteo's published
    # metadata rather than stamped from the clock. See om_run_meta.
    #
    # Both of these stay init_time_exact = false, and that is not a
    # shortcoming of the lookup. gfs_seamless and icon_seamless are not models;
    # each splices several models by lead (ICON-D2 out to ~48 h, then ICON-EU,
    # then ICON global), and those members have different run times. There is
    # no single init_time that is correct for the whole lead range, so the
    # resolver returns the cadence of the member that spans it and refuses to
    # call the result exact. P2-7 must either score these per lead segment or
    # leave them out; it must not treat them as one run.
    runs = om_run_meta.resolve_all(list(OPEN_METEO_SEAMLESS_MODELS.values()))
    for db_name, res in sorted(runs.items()):
        logger.info(f"{db_name}: run "
                    f"{res.init_time:%Y-%m-%d %HZ} exact={res.exact} "
                    f"via {res.method}" if res.init_time else
                    f"{db_name}: no run metadata; using the collection hour")

    om_run_ledger.record_run_start(runs)
    seamless_rows: Dict[str, int] = {}

    fallback = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)

    # The SAME station source as open_meteo_collector, deliberately.
    #
    # The hardcoded OBSERVATION_STATIONS below held 15 stations, 10 of them
    # live-verifiable, which is why GFS_SEAMLESS and DWD_ICON_SEAMLESS covered
    # 27 pct of station-hours while the Open-Meteo globals covered 98.9 pct --
    # and those two are the most accurate members of the roster (MAE 1.4267 and
    # 1.5629 against CMC_GDPS's 1.6878), so the list was suppressing the best
    # candidates the selector had.
    #
    # It must be get_stations_from_db() and NOT lattice_stations, even though
    # lattice_stations is the registry. The coordinate stored here is the
    # REQUESTED one, and retain_station_forecasts.py lifts a row into
    # forecast_station_points only by joining that coordinate to
    # station_grid_points within 1e-6. Those grid points carry the
    # observation-averaged coordinates this function returns. Switching to the
    # registry moves coordinates by up to 0.34 degrees (KHOU: 29.98 against
    # 29.6375, ~38 km), which matches NO grid point -- so it would have taken
    # these two models from 27 pct coverage to ZERO while looking like a fix.
    stations = get_stations_from_db()
    for station_id, station_info in stations.items():
        lat, lon = station_info['lat'], station_info['lon']
        logger.info(f"Querying seamless blends for {station_id}")

        # Every unit is stated explicitly, because VARIABLE_MAP labels each
        # stored value with a fixed unit string and the downstream canonical
        # conversion trusts that label. Open-Meteo's default wind unit is km/h,
        # so omitting wind_speed_unit stored km/h tagged 'm/s' -- a mislabel the
        # units column cannot reveal, which reached the served forecast as a
        # ~3.6x over-forecast and a +12 m/s measured bias at KSEA. Temperature
        # and precipitation already matched their labels by luck of the default;
        # they are pinned here so a default change cannot repeat this.
        params = {
            'latitude': lat,
            'longitude': lon,
            'hourly': ','.join(HOURLY_VARIABLES),
            'models': ','.join(models),
            'forecast_days': 7,
            'timezone': 'UTC',
            'wind_speed_unit': 'ms',       # default is km/h
            'temperature_unit': 'celsius',
            'precipitation_unit': 'mm',
        }

        try:
            response = requests.get("https://api.open-meteo.com/v1/forecast",
                                    params=params, timeout=60)
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException as e:
            logger.error(f"Open-Meteo error for {station_id}: {e}")
            time.sleep(1.1)
            continue

        hourly = data.get('hourly', {})
        times = hourly.get('time', [])

        records = []
        for om_model, db_model_name in OPEN_METEO_SEAMLESS_MODELS.items():
            res = runs.get(db_model_name)
            init_time = res.init_time if (res and res.init_time) else fallback
            init_exact = bool(res.exact) if res else False

            for om_var, var_info in VARIABLE_MAP.items():
                # Same guard as open_meteo_collector.model_values: the bare,
                # unsuffixed key belongs only to the model actually requested.
                # Accepting it for every entry of the map writes one model's
                # numbers under every name.
                values = hourly.get(f"{om_var}_{om_model}")
                if values is None and len(models) == 1 and models[0] == om_model:
                    values = hourly.get(om_var)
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
                        continue

                    records.append({
                        'model_name': db_model_name,
                        'init_time': init_time,
                            'valid_time': valid_time,
                        'lead_time_hours': lead_hours,
                        'location_lat': lat,
                        'location_lon': lon,
                        'variable': var_info['variable'],
                        'value': float(values[i]),
                        'units': var_info['units'],
                    })

        saved = save_to_database(records)
        total_records += saved
        for rec in records:
            seamless_rows[rec['model_name']] = seamless_rows.get(rec['model_name'], 0) + 1
        time.sleep(1.1)

    for db_name, res in runs.items():
        om_run_ledger.record_run_complete(db_name, res, len(stations),
                                          seamless_rows.get(db_name, 0),
                                          complete=True)

    logger.info(f"Seamless blends: {total_records} total records")
    return total_records


# --- ECMWF AIFS via ecmwf-opendata ---

def collect_ecmwf_aifs() -> int:
    """Collect ECMWF AIFS via ecmwf-opendata client."""
    try:
        from ecmwf.opendata import Client
    except ImportError:
        logger.warning("ecmwf-opendata not installed, skipping AIFS collection")
        return 0

    now = datetime.now(timezone.utc)
    safe_time = now - timedelta(hours=7)
    cycle_hour = (safe_time.hour // 12) * 12
    cycle_date = safe_time.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)

    total_records = 0

    with tempfile.TemporaryDirectory() as temp_dir:
        grib_path = Path(temp_dir) / f"aifs_{cycle_date.strftime('%Y%m%d')}_{cycle_hour:02d}z.grib2"

        try:
            client = Client("ecmwf")
            client.retrieve(
                model="aifs-single",
                resol="0p25",
                stream="oper",
                type="fc",
                step=[0, 6, 12, 24, 48, 72, 96, 120],
                param=['2t', '10u', '10v', 'msl', 'tp', '2d', 'tcwv'],
                target=str(grib_path),
            )
        except Exception as e:
            logger.error(f"ECMWF AIFS download failed: {e}")
            return 0

        try:
            import pygrib
            grbs = pygrib.open(str(grib_path))

            var_map = {
                '2t': 'temperature_2m', 't2m': 'temperature_2m',
                '10u': 'u_wind_10m', '10v': 'v_wind_10m',
                'msl': 'mslp', 'tp': 'total_precipitation',
                '2d': 'dewpoint_2m', 'tcwv': 'precipitable_water',
            }

            for grb in grbs:
                if grb.shortName not in var_map:
                    continue

                var_name = var_map[grb.shortName]
                valid_time = grb.validDate.replace(tzinfo=timezone.utc)
                analysis_time = grb.analDate.replace(tzinfo=timezone.utc)
                lead_hours = int((valid_time - analysis_time).total_seconds() / 3600)

                lats, lons = grb.latlons()
                values = grb.values
                if lons.max() > 180:
                    lons = np.where(lons > 180, lons - 360, lons)

                for region_id, region in REGIONS.items():
                    mask = (
                        (lats >= region['lat_min']) & (lats <= region['lat_max']) &
                        (lons >= region['lon_min']) & (lons <= region['lon_max'])
                    )
                    flat_lats = lats[mask].flatten()
                    flat_lons = lons[mask].flatten()
                    flat_values = values[mask].flatten()
                    valid_mask = ~np.isnan(flat_values)

                    records = []
                    for lat, lon, val in zip(flat_lats[valid_mask], flat_lons[valid_mask], flat_values[valid_mask]):
                        records.append({
                            'model_name': 'ECMWF_AIFS',
                            'init_time': analysis_time,
                            'valid_time': valid_time,
                            'lead_time_hours': lead_hours,
                            'location_lat': float(lat),
                            'location_lon': float(lon),
                            'variable': var_name,
                            'value': float(val),
                            'units': grb.units,
                        })

                    saved = save_to_database(records)
                    total_records += saved

            grbs.close()
        except ImportError:
            logger.error("pygrib not installed")
        except Exception as e:
            logger.error(f"Error processing AIFS GRIB: {e}")

    logger.info(f"ECMWF AIFS: {total_records} total records")
    return total_records


def main():
    """Main entry point for AI models collector."""
    parser = argparse.ArgumentParser(description='Collect AI weather model forecasts')
    parser.add_argument('--source', choices=['all', 'aigfs', 'seamless', 'aifs'],
                        default='all', help='Which AI model source to collect')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("AI WEATHER MODEL COLLECTOR")
    logger.info("=" * 70)
    logger.info("Sources: NOAA AIGFS, Open-Meteo seamless blends, ECMWF AIFS")

    space_check = check_available_space('local')
    if 'free_space_gb' in space_check and space_check['free_space_gb'] < 10:
        logger.error(f"Insufficient disk space: {space_check['free_space_gb']:.1f} GB free")
        return 1

    total = 0

    if args.source in ('all', 'aigfs'):
        logger.info("--- Collecting NOAA AIGFS ---")
        total += collect_aigfs()

    if args.source in ('all', 'seamless'):
        logger.info("--- Collecting Open-Meteo seamless blends ---")
        total += collect_seamless_blends()

    if args.source in ('all', 'aifs'):
        logger.info("--- Collecting ECMWF AIFS ---")
        total += collect_ecmwf_aifs()

    logger.info("=" * 70)
    logger.info(f"AI MODELS COLLECTION COMPLETE: {total} total records")
    logger.info("=" * 70)

    return 0 if total > 0 else 1


if __name__ == '__main__':
    sys.exit(main())
