#!/usr/bin/env python3
"""P2-2: seed `model_roster`, one row per model.

Two halves to every row:

  published_*   what the model's provider says it provides. This is the
                expected-case denominator. Where it came from is recorded in
                spec_source, and only 'vendor_doc' rows may be scored for
                completeness -- scoring a model against its own delivery is
                circular and returns 100% by construction.
  collected_*   what this system actually fetched over the last 14 days, read
                from the database rather than from the collector constants,
                because the constants and delivery disagree.

Run with no arguments for a dry run; --commit to write.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv
from loguru import logger

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from src.collectors import om_run_meta

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

# Lead schedules as segment lists: {"from": h, "to": h, "step": h}.
HOURLY_120_3H_384 = [{"from": 0, "to": 120, "step": 1}, {"from": 123, "to": 384, "step": 3}]
GEFS_SCHED = [{"from": 0, "to": 240, "step": 3}, {"from": 246, "to": 384, "step": 6}]
HRRR_SCHED = [{"from": 0, "to": 18, "step": 1}]
RAP_SCHED = [{"from": 0, "to": 21, "step": 1}]
NAM_SCHED = [{"from": 0, "to": 36, "step": 1}, {"from": 39, "to": 84, "step": 3}]
NBM_SCHED = [{"from": 1, "to": 36, "step": 1}, {"from": 39, "to": 192, "step": 3},
             {"from": 198, "to": 264, "step": 6}]
IFS_SCHED = [{"from": 0, "to": 144, "step": 3}, {"from": 150, "to": 360, "step": 6}]
AIFS_SCHED = [{"from": 0, "to": 360, "step": 6}]

# Canonical variable names, as they appear in forecast_station_points_canon.
SURFACE = ['temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
           'u_wind_10m', 'v_wind_10m', 'wind_speed_10m', 'wind_direction_10m',
           'wind_gust_10m', 'surface_pressure', 'mslp', 'total_precipitation',
           'cloud_cover', 'visibility']
WAVE = ['significant_wave_height', 'primary_wave_period', 'primary_wave_direction',
        'swell_height', 'swell_period', 'swell_direction', 'wind_wave_height']
OCEAN = ['water_temperature', 'salinity', 'ocean_current_speed',
         'ocean_current_direction', 'ocean_current_u', 'ocean_current_v']

# Domains. No PostGIS, so bbox is the test; the polygon column refines it later.
CONUS = dict(domain_kind='bbox', lat_min=21.1, lat_max=52.7,
             lon_min=-134.2, lon_max=-60.9,
             domain_note='HRRR CONUS grid, approximated by its lat/lon bounding box. '
                         'Overstates the corners; adequate for a registry that is '
                         'CONUS plus coastal buoys, and flagged so it can be '
                         'replaced by the true Lambert boundary as a polygon.')
NOAM = dict(domain_kind='bbox', lat_min=16.0, lat_max=58.0,
            lon_min=-139.0, lon_max=-57.0,
            domain_note='RAP/NAM North American domain, bounding box.')
CANADA_N_US = dict(domain_kind='bbox', lat_min=27.0, lat_max=70.0,
                   lon_min=-152.0, lon_max=-40.0,
                   domain_note='HRDPS continental domain, bounding box. '
                               'Covers Canada and the northern United States.')
GLOBAL = dict(domain_kind='global', lat_min=None, lat_max=None,
              lon_min=None, lon_max=None, domain_note=None)

NODD = 'https://registry.opendata.aws/'

OM_INIT_METHOD = (
    "The forecast API does not return the model run time, which is why "
    "init_time is stamped at collection (P2-0 defect 2). The Previous Runs API "
    "and the Single Runs API do expose it; P2-3 switches to one of those."
)
# The Open-Meteo run metadata is resolved LIVE, not transcribed.
#
# An earlier pass hardcoded a slug table here, and two of its entries were
# wrong in a way a static table cannot catch: `dwd_icon` and `cmc_gem_gdps`
# both answer 200 OK with a well-formed run time, and both are directories
# Open-Meteo stopped updating when it migrated the model (to
# dwd_icon_global_native and cmc_gem_gdps_15km respectively). A transcribed
# figure from an abandoned directory reads exactly like a current one.
#
# src/collectors/om_run_meta.py holds the slug registry the collectors
# themselves use, and freshness-gates every answer. Seeding from the same
# module means the roster cannot drift from what the collectors actually
# stamp -- the drift being the thing that makes a denominator unfalsifiable.
OM_RUN_META_MODELS = sorted(list(om_run_meta.SLUGS) + list(om_run_meta.SEAMLESS_BACKING))


def om_cycles_from_interval(meta):
    """The vendor's run hours, from the interval and phase it publishes.

    update_interval_seconds plus the phase of the last run is a vendor
    statement about cadence, which is a stronger basis for published_cycles
    than our own delivery: delivery can only ever show the cycles our cron
    happened to be awake for. ICON-EU publishes 3-hourly (8 cycles) and we see
    4 of them; scoring it against 4 would credit it for the runs we slept
    through.
    """
    interval_h = max(int(meta.interval.total_seconds() // 3600), 1)
    phase = meta.init_time.hour % interval_h
    return sorted(range(phase, 24, interval_h))


# Availability lag for the NOAA/ECMWF grid models, hours after the cycle.
#
# Read from Open-Meteo's mirror of each model (ncep_gfs025, ncep_hrrr_conus,
# ncep_nbm_conus, ncep_gefs025, ecmwf_ifs025, ecmwf_aifs025_single,
# ncep_gfswave025) rather than from a vendor page, because that is a measured
# number from a party that ingests the model operationally. Each is therefore
# an UPPER bound on the true NOMADS lag -- Open-Meteo has to fetch and convert
# before it records availability -- which is the safe direction for the purpose
# these serve.
#
# They exist for P2-4's availability gate, which refuses to count a run as
# missing before it could have been published. Without them every grid model
# fell back to a flat 12 h, which on the first real pass excluded the 12Z GFS
# cycle from its own denominator -- conservative, but crude enough to make the
# figure hard to read.
GRID_RUN_LAG_HOURS = {
    'GFS':        6.1,
    'HRRR':       1.5,
    'RAP':        1.5,
    'NBM':        1.0,
    'GEFS_MEAN':  5.7,
    'GEFS_SPREAD': 5.7,
    'NAM':        2.7,
    'ECMWF_IFS':  8.1,
    'ECMWF_AIFS': 6.1,
    'WW3':        5.3,
    'HYCOM':     12.0,   # not mirrored by Open-Meteo; left at the default
}

OM_ARCHIVE = (
    "Open-Meteo Historical Forecast API, plus the Previous Runs API. "
    "Open-Meteo keeps at most one run per model per 3 hours, so a specific "
    "run is not always recoverable."
)


def om(name, max_lead, n_sites_note=None, domain=None, variables=None):
    """An Open-Meteo-sourced model.

    published_* is set from observed delivery, not from a vendor document: the
    per-model run times are published only on a page that needs a browser to
    render, and inventing them would put a fabricated denominator under every
    coverage figure. spec_source records that, and model_denominator_trust
    blocks completeness scoring until P2-3 pins the real schedule.
    """
    return dict(
        model_name=name, family=name.split('_')[0], collector='open_meteo_collector',
        source='OPEN_METEO',
        **(domain or GLOBAL),
        native_res_km=None, native_res_deg=None,
        published_cycles=None,            # filled from delivery below
        published_leads=[{"from": 0, "to": max_lead, "step": 1}],
        published_vars=variables or SURFACE,
        spec_source='observed',
        init_time_method=OM_INIT_METHOD, init_time_exact=False,
        archive_available=True, archive_location='https://open-meteo.com/en/docs/historical-forecast-api',
        archive_note=OM_ARCHIVE,
        selectable=True, status='active',
        status_note=n_sites_note,
        applies_to_platforms=None,
        notes='Queried per site by coordinate, so the regions.py bounding boxes '
              'do not apply to it (P2-0 defect 1).',
    )


ROSTER = [
    dict(model_name='GFS', family='GFS', collector='gfs_collector_v2', source='NODD_AWS',
         **GLOBAL, native_res_km=25.0, native_res_deg=0.25,
         published_cycles=[0, 6, 12, 18], published_leads=HOURLY_120_3H_384,
         published_vars=SURFACE + ['cape', 'precipitable_water'],
         spec_source='vendor_doc',
         init_time_method="Cycle directory gfs.YYYYMMDD/HH on NODD; the GRIB2 "
                          "reference time carries the same value.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-gfs-bdp-pds',
         archive_note='NODD public bucket, multi-year retention.',
         selectable=True, status='degraded',
         status_note='Fetched at 6 of 73 lead hours to 72 h '
                     '(FORECAST_HOURS at gfs_collector.py:113) against a published '
                     '384 h. The always-GFS baseline rests on this slice. '
                     'Delivers NO total_precipitation at all, though P2-3 requires '
                     'accumulated precipitation.',
         applies_to_platforms=None, notes=None),

    dict(model_name='GEFS_MEAN', family='GEFS', collector='gefs_collector', source='NODD_AWS',
         **GLOBAL, native_res_km=50.0, native_res_deg=0.5,
         published_cycles=[0, 6, 12, 18], published_leads=GEFS_SCHED,
         published_vars=SURFACE, spec_source='vendor_doc',
         init_time_method="Cycle directory gefs.YYYYMMDD/HH on NODD.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-gefs-pds',
         archive_note='NODD public bucket.',
         selectable=True, status='active', status_note=None,
         applies_to_platforms=None,
         notes='Ensemble mean. Comparing a mean against deterministic members is '
               'not like for like; P2-4 should band it separately.'),

    dict(model_name='GEFS_SPREAD', family='GEFS', collector='gefs_collector', source='NODD_AWS',
         **GLOBAL, native_res_km=50.0, native_res_deg=0.5,
         published_cycles=[0, 6, 12, 18], published_leads=GEFS_SCHED,
         published_vars=SURFACE, spec_source='vendor_doc',
         init_time_method="Cycle directory gefs.YYYYMMDD/HH on NODD.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-gefs-pds',
         archive_note='NODD public bucket.',
         selectable=False, status='never_delivered',
         status_note='Configured but no row in the last 14 days. An uncertainty '
                     'field, not a forecast, so selectable = false regardless.',
         applies_to_platforms=None, notes=None),

    dict(model_name='HRRR', family='HRRR', collector='hrrr_collector', source='NODD_AWS',
         **CONUS, native_res_km=3.0, native_res_deg=None,
         published_cycles=list(range(24)), published_leads=HRRR_SCHED,
         published_vars=SURFACE + ['cape'], spec_source='vendor_doc',
         init_time_method="Cycle directory hrrr.YYYYMMDD/conus/hrrr.tHHz on NODD.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-hrrr-bdp-pds',
         archive_note='NODD public bucket. Not available through NOMADS.',
         selectable=True, status='degraded',
         status_note='total_precipitation is stamped at the START of its '
                     'accumulation window, so it sits one hour earlier than every '
                     'other variable of the same run (leads 2, 5, 11, 17 against '
                     '3, 6, 12, 18) and is scored against the wrong valid hour. '
                     'The init time itself is correct. Extended 48 h runs at '
                     '00/06/12/18 are not fetched.',
         applies_to_platforms=None, notes=None),

    dict(model_name='RAP', family='RAP', collector='rap_collector', source='NODD_AWS',
         **NOAM, native_res_km=13.0, native_res_deg=None,
         published_cycles=list(range(24)), published_leads=RAP_SCHED,
         published_vars=SURFACE + ['cape'], spec_source='vendor_doc',
         init_time_method="Cycle directory rap.YYYYMMDD/rap.tHHz on NODD.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-rap-pds',
         archive_note='NODD public bucket; also NOMADS.',
         selectable=True, status='degraded',
         status_note='Same accumulation-window defect as HRRR: '
                     'total_precipitation lands at leads 0, 2, 5, 9, 11, 15, 17, '
                     '20 against temperature at 0, 1, 3, 6, 12, 18, 21. Extended '
                     '51 h runs at 03/09/15/21 UTC are not fetched.',
         applies_to_platforms=None, notes=None),

    dict(model_name='NAM', family='NAM', collector='nam_collector', source='NODD_AWS',
         **NOAM, native_res_km=12.0, native_res_deg=None,
         published_cycles=[0, 6, 12, 18], published_leads=NAM_SCHED,
         published_vars=SURFACE + ['cape'], spec_source='vendor_doc',
         init_time_method="Cycle directory nam.YYYYMMDD/nam.tHHz on NODD.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-nam-pds',
         archive_note='NODD public bucket.',
         selectable=True, status='never_delivered',
         status_note='Not one row in the last 14 days, though the collector and '
                     'its cron entry exist. Recorded here rather than left as a '
                     'silent gap, per P2-3.',
         applies_to_platforms=None, notes=None),

    dict(model_name='NBM', family='NBM', collector='nbm_collector', source='NODD_AWS',
         **CONUS, native_res_km=2.5, native_res_deg=None,
         published_cycles=list(range(24)), published_leads=NBM_SCHED,
         published_vars=['temperature_2m', 'dewpoint_2m', 'wind_speed_10m',
                         'wind_direction_10m', 'wind_gust_10m',
                         'total_precipitation', 'cloud_cover', 'visibility'],
         spec_source='vendor_doc',
         init_time_method="Cycle directory blend.YYYYMMDD/HH on NODD.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-nbm-pds',
         archive_note='NODD public bucket.',
         selectable=True, status='active',
         status_note='Delivered at 21 of 24 cycles in the window, so three cycles '
                     'are being missed. total_precipitation carries the same '
                     'accumulation-window defect as HRRR and RAP, with an offset '
                     'that varies by interval length (1 h, 3 h, then 6 h).',
         applies_to_platforms=None,
         notes='A blend, not a model: it already consumes GFS, HRRR, NAM and '
               'others. Treating it as a peer double-counts them, and a selector '
               'that picks NBM is partly picking its inputs. P2-4 should hold it '
               'out as a benchmark rather than a candidate.'),

    dict(model_name='ECMWF_IFS', family='ECMWF', collector='ecmwf_collector',
         source='ECMWF_OPEN_DATA',
         **GLOBAL, native_res_km=25.0, native_res_deg=0.25,
         published_cycles=[0, 12], published_leads=IFS_SCHED,
         published_vars=SURFACE, spec_source='vendor_doc',
         init_time_method="Path date and cycle on data.ecmwf.int, "
                          "e.g. /forecasts/YYYYMMDD/HHz/ifs/0p25/oper.",
         init_time_exact=True,
         archive_available=False,
         archive_location='https://data.ecmwf.int/forecasts/',
         archive_note='NOT RE-FETCHABLE. ECMWF open data keeps only the most '
                      'recent 12 runs, about 2-3 days. Any rerun or backfill that '
                      'needs IFS must use rows already stored here; once they are '
                      'pruned the forecast is gone. This is the strongest argument '
                      'for keeping forecast_station_points indefinitely.',
         selectable=True, status='active',
         status_note='The 06 and 18 UTC runs (3-hourly to 90 h) are a separate '
                     'stream and are not fetched. 0.1 degree output has been '
                     'available since October 2026 and is not used.',
         applies_to_platforms=None, notes=None),

    dict(model_name='ECMWF_AIFS', family='ECMWF', collector='ecmwf_collector',
         source='ECMWF_OPEN_DATA',
         **GLOBAL, native_res_km=25.0, native_res_deg=0.25,
         published_cycles=[0, 6, 12, 18], published_leads=AIFS_SCHED,
         published_vars=SURFACE, spec_source='vendor_doc',
         init_time_method="Path date and cycle on data.ecmwf.int, "
                          "e.g. /forecasts/YYYYMMDD/HHz/aifs-single/0p25/oper.",
         init_time_exact=True,
         archive_available=False,
         archive_location='https://data.ecmwf.int/forecasts/',
         archive_note='NOT RE-FETCHABLE; same 12-run retention as IFS.',
         selectable=True, status='active',
         status_note='Delivered at 06/12/18 only in the window; the 00 UTC run is '
                     'being missed. Published to 360 h, fetched to 120 h.',
         applies_to_platforms=None,
         notes='Machine-learning model. Published at 0.25 degrees only.'),

    dict(model_name='WW3', family='WW3', collector='ww3_collector', source='NODD_AWS',
         **GLOBAL, native_res_km=None, native_res_deg=0.25,
         published_cycles=[0, 6, 12, 18],
         published_leads=[{"from": 0, "to": 120, "step": 1},
                          {"from": 123, "to": 384, "step": 3}],
         published_vars=WAVE, spec_source='assumed',
         init_time_method="Cycle directory gfs.YYYYMMDD/HH, wave subdirectory.",
         init_time_exact=True,
         archive_available=True, archive_location='s3://noaa-gfs-bdp-pds',
         archive_note='Wave output ships beside GFS on NODD.',
         selectable=True, status='active',
         status_note='Lead schedule assumed from the GFS wave cycle, not read from '
                     'a vendor document; spec_source says so and completeness is '
                     'withheld until it is checked.',
         applies_to_platforms=['buoy'],
         notes='Ocean model: expected at buoys only. A METAR site inland is '
               'out_of_domain for it, not a gap.'),

    dict(model_name='HYCOM', family='HYCOM', collector='hycom_collector', source='HYCOM_NCSS',
         **GLOBAL, native_res_km=9.0, native_res_deg=0.08,
         published_cycles=[12], published_leads=[{"from": 0, "to": 180, "step": 3}],
         published_vars=OCEAN, spec_source='assumed',
         init_time_method="NCSS request time parameter; the service does not "
                          "expose a cycle directory.",
         init_time_exact=False,
         archive_available=True, archive_location='https://ncss.hycom.org/thredds/',
         archive_note='THREDDS/NCSS. Awkward to re-request and rate limited.',
         selectable=True, status='degraded',
         status_note='Delivers only leads 111-192 h -- nothing short-range at all, '
                     'though it publishes from 0 h. Reaches 6 sites.',
         applies_to_platforms=['buoy'],
         notes='Ocean model: expected at buoys only.'),

    om('CMC_GDPS', 167,
       n_sites_note='No live run metadata: the cmc_gem_gdps dataset on '
                    'Open-Meteo ends 2026-05-26 while the API still serves '
                    'fresh GDPS, and no other slug resolves. Its exact run time '
                    'is therefore still underived, unlike the other nine. '
                    'Values are genuine and distinct from the other models -- '
                    'checked pairwise, 1.8% identical to OM_ECMWF_IFS, which is '
                    'rounding coincidence rather than duplication.'),
    om('CMC_HRDPS', 165, domain=CANADA_N_US,
       n_sites_note='Reaches 20 sites; the rest of the registry is outside its '
                    'continental domain and is out_of_domain, not missing.'),
    om('DWD_ICON_GLOBAL', 167),
    om('JMA_GSM', 167),
    om('MF_ARPEGE_WORLD', 165),
    om('OM_ECMWF_IFS', 167),
    om('OM_ECMWF_AIFS', 165),
    om('UKMO_GLOBAL', 165),
]

# The two seamless products, kept separate because they are not models.
for _name, _lead in (('GFS_SEAMLESS', 164), ('DWD_ICON_SEAMLESS', 164)):
    _r = om(_name, _lead)
    _r['collector'] = 'ai_models_collector'
    _r['published_vars'] = ['temperature_2m', 'dewpoint_2m', 'wind_speed_10m',
                            'wind_direction_10m', 'total_precipitation', 'cloud_cover']
    _r['notes'] = ('A seamless blend stitched across lead time from more than one '
                   'model, so its init_time is not a single run and it is not a '
                   'peer of the models it is built from. P2-3 retires this path '
                   'after three days running in parallel.')
    _r['status'] = 'degraded'
    _r['status_note'] = ('Reports only three cycles {3,15,20}, which are the cron '
                         'hours and not model runs (P2-0 defect 2).')
    ROSTER.append(_r)


def observed(cur):
    """Read collected_* straight from delivery, in UTC."""
    cur.execute("SET TIME ZONE 'UTC'")
    cur.execute("""
        SELECT model_name,
               array_agg(DISTINCT extract(hour from init_time)::int) AS cycles,
               array_agg(DISTINCT lead_time_hours) AS leads,
               array_agg(DISTINCT variable) AS vars,
               count(DISTINCT point_id) AS sites
        FROM forecast_station_points_canon
        WHERE valid_time > now() - interval '14 days'
        GROUP BY 1
    """)
    return {r[0]: dict(cycles=sorted(r[1]), leads=sorted(r[2]),
                       vars=sorted(r[3]), sites=r[4]) for r in cur.fetchall()}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--commit', action='store_true',
                    help='write the roster; without it this is a dry run')
    args = ap.parse_args()

    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = False
    cur = conn.cursor()

    obs = observed(cur)
    logger.info(f'delivery seen for {len(obs)} models over the last 14 days')

    now = datetime.now(timezone.utc)
    rows = []
    run_meta = om_run_meta.resolve_all(OM_RUN_META_MODELS)
    for name, res in sorted(run_meta.items()):
        logger.info(f"run metadata {name:<18} slug="
                    f"{(res.meta.slug if res.meta else '-'):<32} "
                    f"exact={res.exact} via {res.method}")

    for r in ROSTER:
        r = dict(r)
        o = obs.get(r['model_name'])
        r['collected_cycles'] = o['cycles'] if o else None
        r['collected_leads'] = o['leads'] if o else None
        r['collected_vars'] = o['vars'] if o else None
        r['collected_sites'] = o['sites'] if o else 0
        r['collected_at'] = now
        r['spec_checked_at'] = now
        # Open-Meteo rows take their published cycles from delivery, by design:
        # see om(). Everything else states its cycles from the vendor.
        if r['published_cycles'] is None:
            if not o:
                logger.warning(f"{r['model_name']}: no delivery and no vendor "
                               f"cycles; skipped")
                continue
            r['published_cycles'] = o['cycles']
        res = run_meta.get(r['model_name'])
        meta = res.meta if res else None
        r['om_slug'] = meta.slug if meta else None
        r['native_step_hours'] = meta.native_step_hours if meta else None
        r['run_lag_hours'] = (round(meta.lag_hours, 1) if meta
                              else GRID_RUN_LAG_HOURS.get(r['model_name']))
        r['run_meta_checked_at'] = now if meta else None
        if res is not None:
            # P2-3 resolved these: the run time is read from the vendor's own
            # metadata, not stamped at collection. A blend keeps exact=False --
            # its members have different run times, so no single init_time is
            # right for its whole lead range.
            r['init_time_exact'] = bool(res.exact)
            r['init_time_method'] = (
                f"Open-Meteo {meta.slug}/static/meta.json, "
                f"last_run_initialisation_time; availability lag "
                f"{meta.lag_hours:.1f} h, runs every "
                f"{meta.interval.total_seconds() / 3600:.0f} h."
                if res.exact and meta else
                f"Cadence derived from {meta.slug}/static/meta.json, whose own "
                f"last run is stale or which backs a lead-spliced blend; the "
                f"run time is inferred, not published."
                if meta else r['init_time_method'])
            if meta is not None and res.exact:
                vendor_cycles = om_cycles_from_interval(meta)
                if vendor_cycles != sorted(r['published_cycles'] or []):
                    logger.info(
                        f"{r['model_name']}: published_cycles "
                        f"{sorted(r['published_cycles'] or [])} -> {vendor_cycles} "
                        f"(vendor cadence, was delivery-derived)")
                r['published_cycles'] = vendor_cycles
                # spec_source deliberately stays 'observed'.
                #
                # The CYCLES are now a vendor statement, but the LEADS still
                # come from our own delivery, and spec_source governs the whole
                # published_* set -- it is what model_denominator_trust reads
                # to decide whether completeness may be scored at all.
                # Promoting the row to vendor_doc on the strength of the cycle
                # list alone would switch on completeness scoring against a
                # lead schedule we inferred from ourselves, which is the
                # circularity P2-2 exists to prevent.
        r['published_leads'] = json.dumps(r['published_leads'])
        r['domain_polygon'] = None
        rows.append(r)

    missing = sorted(set(obs) - {r['model_name'] for r in rows})
    if missing:
        logger.error(f'delivering but absent from the roster: {missing}')

    for r in rows:
        n_leads = sum(len(range(s['from'], s['to'] + 1, max(s['step'], 1)))
                      for s in json.loads(r['published_leads']))
        logger.info(
            f"{r['model_name']:<18} {r['status']:<16} {r['spec_source']:<10} "
            f"cycles {len(r['published_cycles']):>2} leads {n_leads:>4} "
            f"vars {len(r['published_vars']):>2} | collected: "
            f"cycles {len(r['collected_cycles'] or []):>2} "
            f"leads {len(r['collected_leads'] or []):>4} "
            f"vars {len(r['collected_vars'] or []):>2} "
            f"sites {r['collected_sites']:>2}")

    if not args.commit:
        logger.info(f'dry run: {len(rows)} rows not written; pass --commit')
        return 0

    cols = list(rows[0].keys())
    psycopg2.extras.execute_values(
        cur,
        f"INSERT INTO model_roster ({','.join(cols)}) VALUES %s "
        f"ON CONFLICT (model_name) DO UPDATE SET "
        + ','.join(f'{c}=EXCLUDED.{c}' for c in cols if c != 'model_name'),
        [tuple(r[c] for c in cols) for r in rows])
    conn.commit()
    logger.success(f'wrote {len(rows)} roster rows')

    # site_model_domain caches the per-(site, model) domain test and is built
    # from this table. Leaving it stale after a roster write would silently
    # score models against the previous roster's domains -- a denominator that
    # disagrees with the registry it claims to come from.
    with conn.cursor() as cur:
        cur.execute('REFRESH MATERIALIZED VIEW site_model_domain')
    conn.commit()
    logger.success('refreshed site_model_domain')
    return 0


if __name__ == '__main__':
    sys.exit(main())
