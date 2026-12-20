#!/usr/bin/env python3
"""
P2-1: seed the `sites` registry from the three populations we already have.

Coordinates are authoritative -- NWS station metadata for METAR and ASOS, the
NDBC station table for buoys -- never averaged from observation positions. An
averaged position drifts with whichever reports arrived, and because every model
resolves a site to its nearest grid cell, a site that moves silently re-points
every forecast ever attributed to it. This script fetches the authority, then
*compares* it against the observed average and reports every disagreement over
--flag-km, which is the one-time check P2-1 asks for.

Sources, and what each contributes:
  core          src/config/regions.py -- 26 METAR and 14 buoys
  doe_hindcast  ~/projects/wms-hindcast/data/hindcast/sites.csv -- 28 ASOS
  navy          KSAN and buoys 46086, 46254
  n6            the stations Dean named, for rerunning N6-like tests live
  customer      empty until TotalEnergies sites arrive

eoir-tda is deliberately not read. Its site ids were provided directly.

    scripts/seed_sites.py              # dry run, changes nothing
    scripts/seed_sites.py --yes
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
from pathlib import Path

import requests
from loguru import logger

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from src.config.regions import REGIONS                        # noqa: E402
from src.utils.database import get_db_connection              # noqa: E402

HINDCAST_SITES = Path.home() / 'projects/wms-hindcast/data/hindcast/sites.csv'
CACHE = Path('/tmp/claude-1000/s/109289929253/scratchpad/site_meta_cache.json')
UA = 'wx-model-selector/1.0 (site registry build)'
NDBC_TABLE = 'https://www.ndbc.noaa.gov/data/stations/station_table.txt'
NWS_STATION = 'https://api.weather.gov/stations/{}'

# Dean's list, given directly rather than read from eoir-tda.
N6_SITES = ['KSAN', 'BFI', 'PQL', 'SMO', 'KLAX', 'KSBA', 'KBUR',
            'KSEA', 'KBLI', 'KHOU', 'KMOB', 'KMSY']
NAVY_SITES = ['KSAN', '46086', '46254']

# NDBC names carry their own offshore distance, e.g. "27NM SE Of San Clemente".
# Beyond this it is open ocean rather than a coastal buoy. Taken from NDBC's
# metadata, not guessed from the coordinate.
OPEN_OCEAN_NM = 20.0
# A land site this high is mountain terrain whatever else it is.
MOUNTAIN_M = 1500.0


def haversine_km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0088
    p1, p2 = math.radians(a_lat), math.radians(b_lat)
    dp = p2 - p1
    dl = math.radians(b_lon - a_lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def load_cache():
    try:
        return json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}


def save_cache(c):
    try:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(c, indent=1, sort_keys=True))
    except OSError as e:                                      # noqa: BLE001
        logger.warning(f'could not write metadata cache ({e})')


def fetch_ndbc(cache):
    """The whole NDBC station table, once. Parsed into id -> metadata."""
    if 'ndbc' in cache:
        return cache['ndbc']
    logger.info('fetching the NDBC station table')
    r = requests.get(NDBC_TABLE, headers={'User-Agent': UA}, timeout=60)
    r.raise_for_status()
    out = {}
    for line in r.text.splitlines():
        if line.startswith('#') or '|' not in line:
            continue
        f = line.split('|')
        if len(f) < 7:
            continue
        m = re.match(r'\s*([\d.]+)\s*([NS])\s+([\d.]+)\s*([EW])', f[6])
        if not m:
            continue
        lat = float(m.group(1)) * (1 if m.group(2) == 'N' else -1)
        lon = float(m.group(3)) * (1 if m.group(4) == 'E' else -1)
        nm = re.search(r'(\d+(?:\.\d+)?)\s*NM', f[4], re.I)
        out[f[0].strip().lower()] = {
            'name': f[4].strip() or f[0], 'lat': lat, 'lon': lon,
            'offshore_nm': float(nm.group(1)) if nm else None,
            'source': 'ndbc_station_table'}
    cache['ndbc'] = out
    logger.success(f'NDBC table: {len(out)} stations')
    return out


def fetch_nws(station, cache):
    """NWS metadata for one land station. Cached; None when unknown."""
    key = f'nws:{station}'
    if key in cache:
        return cache[key]
    try:
        r = requests.get(NWS_STATION.format(station),
                         headers={'User-Agent': UA}, timeout=30)
        if r.status_code == 404:
            cache[key] = None
            return None
        r.raise_for_status()
        d = r.json()
        g, p = d.get('geometry') or {}, d.get('properties') or {}
        coords = g.get('coordinates') or []
        if len(coords) < 2:
            cache[key] = None
            return None
        cache[key] = {'name': p.get('name') or station,
                      'lat': float(coords[1]), 'lon': float(coords[0]),
                      'elevation_m': (p.get('elevation') or {}).get('value'),
                      'source': 'nws_api'}
    except Exception as e:                                    # noqa: BLE001
        logger.warning(f'{station}: NWS lookup failed ({e})')
        cache[key] = None
    time.sleep(0.2)                       # courtesy to a free public API
    return cache[key]


def build_candidates():
    """Every site we know of, merged, with aliases resolved.

    The merge is the point: the DOE hindcast calls San Diego 'SAN' and the core
    METAR list calls it 'KSAN'. Registering both would claim two sites where
    there is one airport and would leave every join between the two populations
    silently empty.
    """
    sites: dict[str, dict] = {}

    def add(site_id, platform, group, name=None, lat=None, lon=None,
            obs_source=None, alias=None):
        s = sites.setdefault(site_id, {
            'site_id': site_id, 'platform': platform, 'groups': set(),
            'aliases': set(), 'name': name, 'seed_lat': lat, 'seed_lon': lon,
            'obs_source': obs_source})
        s['groups'].add(group)
        if alias:
            s['aliases'].add(alias)
        # A later source must not overwrite a platform or a name with None.
        s['name'] = s['name'] or name
        s['obs_source'] = s['obs_source'] or obs_source
        if s['seed_lat'] is None:
            s['seed_lat'], s['seed_lon'] = lat, lon
        return s

    for r in REGIONS.values():
        for st in r.get('metar_stations', []):
            add(st, 'metar', 'core', obs_source='metar_collector')
        for b in r.get('buoys', []):
            bid = str(b)
            add(bid, 'buoy', 'core', obs_source='buoy_collector',
                alias=f'BUOY_{bid}')

    if HINDCAST_SITES.exists():
        for row in csv.DictReader(HINDCAST_SITES.open()):
            asos = row['station'].strip()
            icao = 'K' + asos
            # Same airport under two ids: keep the ICAO as canonical, because
            # that is what the live path and the collectors already use.
            if icao in sites:
                s = add(icao, 'metar', 'doe_hindcast')
                s['aliases'].add(asos)
            else:
                add(asos, 'asos_hindcast', 'doe_hindcast',
                    name=row.get('name'), lat=float(row['lat']),
                    lon=float(row['lon']), obs_source='hindcast_parquet')
    else:
        logger.warning(f'{HINDCAST_SITES} not found; doe_hindcast not seeded')

    for st in NAVY_SITES:
        add(st, 'buoy' if st.isdigit() else 'metar', 'navy',
            obs_source='buoy_collector' if st.isdigit() else 'metar_collector',
            alias=f'BUOY_{st}' if st.isdigit() else None)
    for st in N6_SITES:
        if st in sites:
            add(st, sites[st]['platform'], 'n6')
        elif 'K' + st in sites:
            add('K' + st, sites['K' + st]['platform'], 'n6')
        else:
            add(st, 'asos_hindcast' if len(st) == 3 else 'metar', 'n6',
                obs_source='metar_collector')
    return sites


def observed_positions(cur, ids):
    """Where the observations say each site is, for the one-time comparison."""
    cur.execute("""
        SELECT station_id, avg(location_lat), avg(location_lon), count(*)
        FROM observations
        WHERE station_id = ANY(%s)
        GROUP BY station_id
    """, (ids,))
    return {r[0]: (float(r[1]), float(r[2]), int(r[3])) for r in cur.fetchall()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--yes', action='store_true', help='write to the database')
    ap.add_argument('--flag-km', type=float, default=1.0,
                    help='report authority-vs-observed gaps beyond this')
    a = ap.parse_args()

    cache = load_cache()
    sites = build_candidates()
    logger.info(f'{len(sites)} distinct sites before coordinate lookup')

    ndbc = fetch_ndbc(cache)
    resolved, unresolved = [], []
    for sid, s in sorted(sites.items()):
        meta = None
        if s['platform'] == 'buoy':
            meta = ndbc.get(sid.lower())
            if meta and meta.get('offshore_nm') is not None:
                s['site_class'] = ('open_ocean'
                                   if meta['offshore_nm'] > OPEN_OCEAN_NM
                                   else 'coastal_buoy')
        else:
            # NWS keys land stations by 4-letter ICAO; the DOE hindcast list is
            # 3-letter ASOS. Try the ICAO form too, or 26 of 66 sites fall back
            # to a weaker provenance for no reason.
            meta = fetch_nws(sid, cache)
            if meta is None and len(sid) == 3:
                meta = fetch_nws('K' + sid, cache)
                if meta:
                    s['aliases'].add(sid)
        if meta:
            s.update(lat=meta['lat'], lon=meta['lon'],
                     name=meta.get('name') or s['name'] or sid,
                     elevation_m=meta.get('elevation_m'),
                     coord_source=meta['source'])
            resolved.append(sid)
        elif s['seed_lat'] is not None:
            # The hindcast CSV is itself a fixed, published site list, so it is
            # a real provenance -- just a weaker one than the station authority.
            s.update(lat=s['seed_lat'], lon=s['seed_lon'],
                     name=s['name'] or sid,
                     coord_source='hindcast_sites_csv')
            unresolved.append(sid)
        else:
            logger.error(f'{sid}: no authoritative coordinate and no seed; '
                         f'skipping rather than inventing one')
            s['skip'] = True
        if (s.get('elevation_m') or 0) >= MOUNTAIN_M:
            s['site_class'] = 'mountain'
    save_cache(cache)

    keep = [s for s in sites.values() if not s.get('skip')]
    logger.success(f'{len(resolved)} sites on station authority, '
                   f'{len(unresolved)} on the published hindcast list, '
                   f'{len(sites) - len(keep)} skipped')

    # The one-time comparison P2-1 asks for.
    with get_db_connection() as conn:
        cur = conn.cursor()
        lookup = [s['site_id'] for s in keep] + \
                 [al for s in keep for al in s['aliases']]
        obs = observed_positions(cur, lookup)
        flagged = 0
        for s in keep:
            for ident in [s['site_id']] + sorted(s['aliases']):
                if ident not in obs:
                    continue
                olat, olon, n = obs[ident]
                d = haversine_km(s['lat'], s['lon'], olat, olon)
                if d > a.flag_km:
                    flagged += 1
                    logger.warning(
                        f'{s["site_id"]}: authority {s["lat"]:.4f},'
                        f'{s["lon"]:.4f} ({s["coord_source"]}) is {d:.2f} km '
                        f'from the observed average {olat:.4f},{olon:.4f} '
                        f'over {n:,} obs as {ident}')
                break
        logger.info(f'{flagged} site(s) differ from the observed average by '
                    f'more than {a.flag_km} km')

        if not a.yes:
            logger.info('dry run: pass --yes to write')
            for s in sorted(keep, key=lambda x: x['site_id'])[:8]:
                logger.info(f'  {s["site_id"]:8s} {s["platform"]:14s} '
                            f'{sorted(s["groups"])} {s["coord_source"]}')
            return 0

        rows = [(s['site_id'], s['name'], s['lat'], s['lon'],
                 s.get('elevation_m'), s['platform'], s.get('obs_source'),
                 s.get('site_class'), sorted(s['groups']), sorted(s['aliases']),
                 s['coord_source']) for s in keep]
        cur.executemany("""
            INSERT INTO sites (site_id, name, lat, lon, elevation_m, platform,
                               obs_source, site_class, groups, aliases,
                               coord_source, coord_checked_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
            ON CONFLICT (site_id) DO UPDATE SET
                name = EXCLUDED.name, lat = EXCLUDED.lat, lon = EXCLUDED.lon,
                elevation_m = EXCLUDED.elevation_m,
                obs_source = COALESCE(EXCLUDED.obs_source, sites.obs_source),
                site_class = COALESCE(EXCLUDED.site_class, sites.site_class),
                groups = EXCLUDED.groups, aliases = EXCLUDED.aliases,
                coord_source = EXCLUDED.coord_source,
                coord_checked_at = now()
        """, rows)
        conn.commit()
        logger.success(f'wrote {len(rows)} sites')
        cur.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
