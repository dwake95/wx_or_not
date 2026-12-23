#!/usr/bin/env python3
"""
HYCOM (HYbrid Coordinate Ocean Model) Data Collector

HYCOM Specifications:
- Resolution: 0.08 degree global (~9km)
- Update frequency: Daily (12:00Z run)
- Coverage: Global ocean
- Data source: HYCOM OPeNDAP (direct query, no file download)
- Experiment: ESPC-D-V02 (FMRC, taus 0-192h)
- Note: GLBy0.08/expt_93.0 was retired Sep-04-2024; see comment below.

Variables collected:
- Sea surface temperature (water_temp at 0m depth)
- Surface salinity
- Surface currents (u/v components, combined to speed/direction)

Key advantages:
- High-resolution ocean model
- Real-time data access via OPeNDAP
- Essential for maritime operations, SST forecasting, current prediction
"""
import re
import sys
import urllib.request
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, List, Dict, Tuple, Optional
import numpy as np
from loguru import logger
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from psycopg2.extras import execute_values

from src.utils.database import get_db_connection
from src.config import settings

try:
    import xarray as xr
except ImportError:
    logger.error("xarray is required for HYCOM OPeNDAP access. Install with: pip install xarray netCDF4")
    sys.exit(1)



# ---------------------------------------------------------------------------
# HYCOM Configuration
#
# 2026-12-07: repointed from GLBy0.08/expt_93.0 to ESPC-D-V02.
#
# expt_93.0 is a RETIRED experiment: the HYCOM THREDDS catalogue labels it
# "Dec-04-2018 to Sep-04-2024" and its OPeNDAP time axis simply stops there.
# The old code asked for `now - 2 days` and used xarray's
# `.sel(time=..., method='nearest')`, which does not fail when the requested
# time is off the end of the axis -- it silently returns the LAST available
# step. So every daily run re-ingested the same 2024-09-05 ocean state while
# stamping init_time with the current wall clock. 160,122 rows of ocean state
# 2.2 years stale were written as if fresh, and nothing complained.
#
# Two defences against a repeat, below:
#   1. The run is addressed EXPLICITLY by URL (.../runs/..._RUN_<ts>Z), so a
#      missing run is a 404, not a silent substitution. No `method='nearest'`
#      on the time axis anywhere in this file.
#   2. get_latest_run() refuses to return a run older than MAX_RUN_AGE_DAYS,
#      so a frozen endpoint becomes a loud non-zero exit instead of clean
#      garbage.
#
# ESPC-D-V02 is also a genuine upgrade: expt_93.0 was analysis-only, so every
# row was lead_time_hours = 0 and could never serve as a forecast. ESPC-D-V02
# is an FMRC with taus 0..192h, which is what the comparison lattice needs.
# ---------------------------------------------------------------------------
ESPC_RUNS_CATALOG = (
    "https://tds.hycom.org/thredds/catalog/FMRC_ESPC-D-V02_{kind}/runs/catalog.xml"
)
ESPC_RUN_URL = (
    "https://tds.hycom.org/thredds/dodsC/FMRC_ESPC-D-V02_{kind}/runs/"
    "FMRC_ESPC-D-V02_{kind}_RUN_{run}"
)
# Which physical fields live in which ESPC aggregation. expt_93.0 served all
# four from one endpoint; ESPC-D-V02 splits them, so we open both and merge.
ESPC_KINDS = {
    'ts3z': ('water_temp', 'salinity'),
    'uv3z': ('water_u', 'water_v'),
}
# A frozen or lagging endpoint must fail loudly rather than ingest stale state.
MAX_RUN_AGE_DAYS = 3

MODEL_NAME = "HYCOM"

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


# Regions HYCOM can actually answer for.
#
# Measured 2026-12-07: 'colorado' and 'great_lakes' return 0 records -- every
# grid cell is NaN, because HYCOM GLBy/ESPC is an ocean model and neither
# region intersects its domain (Colorado is landlocked; the Great Lakes are
# not resolved). Each was nonetheless fetching a full 41-step regional grid
# over OPeNDAP every run, ~45s apiece, to produce nothing.
#
# REGIONS is left intact so the shared region definitions stay in step with
# the other collectors; this list is what `--region all` actually iterates.
MARITIME_REGIONS = ['southern_ca', 'gulf_coast', 'pacific_nw']

# HYCOM variables to collect
HYCOM_VARIABLES = {
    'water_temp': {
        'opendap_name': 'water_temp',
        'db_variable': 'water_temperature',
        'units': 'K',
        'convert': lambda x: x + 273.15,  # HYCOM is Celsius, store as Kelvin
    },
    'salinity': {
        'opendap_name': 'salinity',
        'db_variable': 'salinity',
        'units': 'PSU',
        'convert': lambda x: x,
    },
    'water_u': {
        'opendap_name': 'water_u',
        'db_variable': 'ocean_current_u',
        'units': 'm/s',
        'convert': lambda x: x,
    },
    'water_v': {
        'opendap_name': 'water_v',
        'db_variable': 'ocean_current_v',
        'units': 'm/s',
        'convert': lambda x: x,
    },
}


def get_latest_run(kind: str = 'ts3z') -> Optional[datetime]:
    """
    Discover the newest ESPC-D-V02 forecast run from the THREDDS runs catalogue.

    This replaces the old get_latest_hycom_time(), which GUESSED at
    `now - 2 days` and relied on nearest-neighbour time selection to land on
    something. Guessing is what let a retired endpoint go unnoticed for years:
    the guess was always satisfiable because `nearest` always returns a step.

    Here the catalogue is the authority on what exists, and a run that is too
    old is treated as a failure rather than as data.

    Returns:
        tz-aware UTC datetime of the newest run, or None if the endpoint is
        unreachable, empty, or stale beyond MAX_RUN_AGE_DAYS.
    """
    url = ESPC_RUNS_CATALOG.format(kind=kind)
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            body = resp.read().decode('utf-8', errors='replace')
    except Exception as e:
        logger.error(f"Could not read ESPC runs catalogue {url}: {e}")
        return None

    stamps = sorted(set(re.findall(r'RUN_(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})Z', body)))
    if not stamps:
        logger.error(f"No RUN_ entries found in ESPC runs catalogue {url}")
        return None

    newest = datetime.strptime(stamps[-1], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - newest

    logger.info(
        f"ESPC-D-V02 {kind}: {len(stamps)} runs available, "
        f"newest {newest:%Y-%m-%d %H:%M UTC} (age {age.total_seconds() / 3600:.1f}h)"
    )

    if age > timedelta(days=MAX_RUN_AGE_DAYS):
        logger.error(
            f"ESPC-D-V02 newest run {newest:%Y-%m-%d} is {age.days}d old, over the "
            f"{MAX_RUN_AGE_DAYS}d limit. Refusing to ingest possibly-retired data. "
            f"Check whether ESPC-D-V02 has been superseded: "
            f"https://tds.hycom.org/thredds/catalog.xml"
        )
        return None

    return newest


def lon_to_hycom(lon: float) -> float:
    """Convert longitude from -180/180 to HYCOM's 0-360 convention."""
    return lon + 360.0 if lon < 0 else lon


def query_hycom_run(region: Dict[str, float], run_time: datetime,
                    max_retries: int = 3) -> Optional[xr.Dataset]:
    """
    Open the ESPC-D-V02 forecast run for `run_time` and subset it to `region`.

    The run is addressed explicitly in the URL, so if it is absent this raises
    rather than quietly handing back a neighbouring (or ancient) run.
    """
    run = f"{run_time:%Y-%m-%dT%H:%M:%S}Z"

    for attempt in range(max_retries):
        try:
            logger.info(
                f"Querying ESPC-D-V02 run {run} "
                f"(attempt {attempt + 1}/{max_retries}); "
                f"lat [{region['lat_min']}, {region['lat_max']}], "
                f"lon [{region['lon_min']}, {region['lon_max']}]"
            )

            parts = []
            for kind in ESPC_KINDS:
                url = ESPC_RUN_URL.format(kind=kind, run=run)
                ds = xr.open_dataset(url, decode_times=True, drop_variables=['tau'])

                # Surface only. isel(depth=0) by position, matching the old
                # collector's depth_index=0; ESPC lists depth[0] == 0.0 m.
                if 'depth' in ds.dims:
                    ds = ds.isel(depth=0)

                # ESPC publishes longitude on 0-360; derive the request window
                # from the data rather than assuming, then subset.
                if float(ds.lon.max()) > 180.0:
                    lo, hi = lon_to_hycom(region['lon_min']), lon_to_hycom(region['lon_max'])
                else:
                    lo, hi = region['lon_min'], region['lon_max']

                if lo <= hi:
                    ds = ds.sel(lat=slice(region['lat_min'], region['lat_max']),
                                lon=slice(lo, hi))
                else:
                    # Region crosses the 0/360 seam
                    left = ds.sel(lat=slice(region['lat_min'], region['lat_max']),
                                  lon=slice(lo, 360))
                    right = ds.sel(lat=slice(region['lat_min'], region['lat_max']),
                                   lon=slice(0, hi))
                    ds = xr.concat([left, right], dim='lon')

                ds.load()
                parts.append(ds)

            merged = xr.merge(parts, join='exact')
            logger.info(f"ESPC-D-V02 run {run} loaded: {dict(merged.sizes)}")
            return merged

        except Exception as e:
            logger.warning(f"ESPC query attempt {attempt + 1} failed: {e}")
            if attempt < max_retries - 1:
                time.sleep(10 * (attempt + 1))

    logger.error(f"Failed to query ESPC-D-V02 run {run} after {max_retries} attempts")
    return None


def process_hycom_data(ds: xr.Dataset, region_name: str,
                       init_time: datetime,
                       max_tau: int = 192) -> List[Dict[str, Any]]:
    """
    Flatten an ESPC-D-V02 run into model_forecasts rows.

    Unlike the previous version, this iterates the forecast time axis and
    derives lead_time_hours from (valid_time - init_time). The old code
    hardcoded lead_time_hours = 0 because expt_93.0 was analysis-only; writing
    a real tau is the whole point of moving to the FMRC.

    Args:
        ds: merged ESPC dataset, surface level, already regionally subset
        region_name: human-readable region label, for logging
        init_time: the run timestamp -- taken from the catalogue/URL, never
                   from the wall clock
        max_tau: skip forecast hours beyond this (volume control)
    """
    records: List[Dict[str, Any]] = []

    lats = ds.lat.values
    lons = ds.lon.values
    lons_converted = np.where(lons > 180, lons - 360, lons)
    lon_grid, lat_grid = np.meshgrid(lons_converted, lats)
    flat_lats = lat_grid.flatten()
    flat_lons = lon_grid.flatten()

    times = np.atleast_1d(ds.time.values)
    kept_taus = 0

    for ti, t64 in enumerate(times):
        valid_time = datetime.fromtimestamp(
            t64.astype('datetime64[s]').astype('int64'), tz=timezone.utc
        )
        lead = (valid_time - init_time).total_seconds() / 3600.0

        # An FMRC run should never carry a step before its own init.
        if lead < 0:
            logger.warning(
                f"{region_name}: step {valid_time:%Y-%m-%d %H:%M} precedes init "
                f"{init_time:%Y-%m-%d %H:%M} (lead {lead:.0f}h); skipping"
            )
            continue
        if lead > max_tau:
            continue

        lead_hours = int(round(lead))
        kept_taus += 1
        step = ds.isel(time=ti) if 'time' in ds.dims else ds

        cache: Dict[str, np.ndarray] = {}
        for var_key, var_config in HYCOM_VARIABLES.items():
            name = var_config['opendap_name']
            if name not in step:
                logger.warning(f"Variable {name} not found in dataset")
                continue

            data = np.asarray(step[name].values).squeeze()
            cache[name] = data
            flat_values = var_config['convert'](data).flatten()
            valid_mask = ~np.isnan(flat_values)

            for lat, lon, val in zip(flat_lats[valid_mask],
                                     flat_lons[valid_mask],
                                     flat_values[valid_mask]):
                records.append({
                    'model_name': MODEL_NAME,
                    'init_time': init_time,
                    'valid_time': valid_time,
                    'lead_time_hours': lead_hours,
                    'location_lat': float(lat),
                    'location_lon': float(lon),
                    'variable': var_config['db_variable'],
                    'value': float(val),
                    'units': var_config['units'],
                })

        # Derived current speed/direction, per forecast step
        if 'water_u' in cache and 'water_v' in cache:
            u_data, v_data = cache['water_u'], cache['water_v']
            speed = np.sqrt(u_data ** 2 + v_data ** 2)
            # Direction the current is flowing TO
            direction = (np.degrees(np.arctan2(u_data, v_data)) + 360) % 360

            for derived_var, derived_data, units in [
                ('ocean_current_speed', speed, 'm/s'),
                ('ocean_current_direction', direction, 'degrees'),
            ]:
                flat_values = derived_data.flatten()
                valid_mask = ~np.isnan(flat_values)
                for lat, lon, val in zip(flat_lats[valid_mask],
                                         flat_lons[valid_mask],
                                         flat_values[valid_mask]):
                    records.append({
                        'model_name': MODEL_NAME,
                        'init_time': init_time,
                        'valid_time': valid_time,
                        'lead_time_hours': lead_hours,
                        'location_lat': float(lat),
                        'location_lon': float(lon),
                        'variable': derived_var,
                        'value': float(val),
                        'units': units,
                    })

    logger.info(
        f"Processed {len(records)} records for {region_name} "
        f"across {kept_taus} forecast steps (init {init_time:%Y-%m-%d %H:%M UTC})"
    )
    return records


def save_to_database(records: List[Dict], batch_size: int = 10000) -> int:
    """
    Bulk-insert forecast records.

    Uses psycopg2's execute_values rather than cursor.executemany. executemany
    issues one server round-trip PER ROW; at the ~160k rows/run the retired
    expt_93.0 endpoint produced that was merely slow, but ESPC-D-V02 yields
    ~1.9M rows for a single region (41 forecast steps instead of 1 analysis
    step), where per-row round-trips would run for hours.

    Commits in batches so a late failure does not discard the whole run and
    peak memory stays bounded.

    NOTE: the other 13 collectors in src/collectors/ still use executemany.
    That is a known, separate performance item -- not changed here.
    """
    if not records:
        logger.warning("No records to save")
        return 0

    insert_query = """
        INSERT INTO model_forecasts (
            model_name, init_time, valid_time, lead_time_hours,
            location_lat, location_lon, variable, value, units
        ) VALUES %s
        ON CONFLICT (model_name, init_time, valid_time, location_lat, location_lon, variable)
        DO NOTHING
    """

    cols = ('model_name', 'init_time', 'valid_time', 'lead_time_hours',
            'location_lat', 'location_lon', 'variable', 'value', 'units')

    inserted = 0
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                for i in range(0, len(records), batch_size):
                    chunk = records[i:i + batch_size]
                    # page_size MUST match the chunk size. execute_values splits
                    # the chunk into pages and issues one statement per page, and
                    # cur.rowcount then reports only the LAST page -- so a chunk of
                    # 50k at page_size 10k silently under-reports inserts by 5x.
                    # One page per chunk keeps rowcount meaningful.
                    execute_values(
                        cur, insert_query,
                        [tuple(r[c] for c in cols) for r in chunk],
                        page_size=len(chunk),
                    )
                    conn.commit()
                    inserted += max(cur.rowcount, 0)
                    if (i // batch_size) % 20 == 0 or i + batch_size >= len(records):
                        logger.info(
                            f"  committed {min(i + batch_size, len(records)):,}/{len(records):,} rows"
                        )
        logger.info(f"Saved {inserted:,} records to database")
        return inserted

    except Exception as e:
        logger.error(f"Database error after {inserted:,} rows: {e}")
        return inserted


def collect_hycom_region(region_id: str, run_time: datetime,
                         max_tau: int = 192, dry_run: bool = False) -> int:
    """
    Collect one region from a given ESPC-D-V02 run.

    `run_time` is passed in rather than rediscovered per region so that every
    region in a single invocation shares one init_time -- otherwise a run
    rolling over mid-collection would split the batch across two inits.
    """
    if region_id not in REGIONS:
        logger.error(f"Unknown region: {region_id}")
        return 0

    region = REGIONS[region_id]
    logger.info(f"Collecting HYCOM data for {region['name']}")

    ds = query_hycom_run(region, run_time)
    if ds is None:
        logger.error(f"Failed to retrieve HYCOM data for {region['name']}")
        return 0

    try:
        records = process_hycom_data(ds, region['name'], run_time, max_tau=max_tau)
    finally:
        ds.close()

    if dry_run:
        leads = sorted({r['lead_time_hours'] for r in records})
        variables = sorted({r['variable'] for r in records})
        logger.info(
            f"[DRY RUN] {region['name']}: {len(records)} records would be written; "
            f"{len(leads)} leads {leads[:4]}..{leads[-2:] if len(leads) > 4 else ''} "
            f"max={leads[-1] if leads else 'n/a'}h; variables={variables}"
        )
        return len(records)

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
    parser.add_argument('--max-tau', type=int, default=192, metavar='HOURS',
                       help='Skip forecast hours beyond this (default: 192, the full run)')
    parser.add_argument('--dry-run', action='store_true',
                       help='Fetch and process but write nothing to the database')

    args = parser.parse_args()

    logger.info("=" * 70)
    logger.info("HYCOM OCEAN MODEL DATA COLLECTOR")
    logger.info("=" * 70)
    logger.info(f"Model: {MODEL_NAME}")
    logger.info(f"Source: ESPC-D-V02 FMRC (global 1/12 deg, ~9km)")
    logger.info(f"Update frequency: Daily 12:00Z, taus 0-192h")
    logger.info(f"Data access: OPeNDAP (direct query)")
    if args.dry_run:
        logger.info("Mode: DRY RUN (no database writes)")

    # Resolve the run ONCE, up front. If the endpoint is stale or unreachable
    # this aborts rather than ingesting whatever happens to be served.
    run_time = get_latest_run()
    if run_time is None:
        logger.error("No usable ESPC-D-V02 run; aborting without writing anything.")
        return 2
    logger.info(f"Using run: {run_time:%Y-%m-%d %H:%M UTC}")

    regions_to_collect = list(MARITIME_REGIONS) if args.region == 'all' else [args.region]

    if args.max_regions > 0 and len(regions_to_collect) > args.max_regions:
        logger.info(
            f"--max-regions={args.max_regions}: limiting from "
            f"{len(regions_to_collect)} to {args.max_regions} regions"
        )
        regions_to_collect = regions_to_collect[:args.max_regions]

    logger.info(f"Regions to collect: {regions_to_collect}")

    total_collected = 0
    for i, region_id in enumerate(regions_to_collect):
        total_collected += collect_hycom_region(
            region_id, run_time, max_tau=args.max_tau, dry_run=args.dry_run
        )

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
