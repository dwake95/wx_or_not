#!/usr/bin/env python3
"""P2-3: GFS 0.25 degree point extraction at every registry site.

Replaces the grid path for GFS. The old collector fetched regional subsets from
NOMADS, decoded them and wrote one row per surviving grid cell -- 191M rows a
day across all models, of which 1.1% was ever read. This fetches only the GRIB
messages it needs, using the `.idx` byte ranges on NODD, and writes one row per
(site, variable, lead).

Three things it gets right that the grid path does not:

1. Every published cycle and lead. The old path used a hand-picked
   FORECAST_HOURS = [0, 6, 12, 24, 48, 72]: six of GFS's 209 published lead
   hours.
2. Accumulated precipitation at the END of its accumulation window. The `.idx`
   states the window ("0-3 hour acc fcst"), so there is no need to guess. The
   grid path stamps the start, which puts precipitation an hour or more adrift
   from every other variable (P2-2 defect 4).
3. Surface type. A forecast interpolated across a coastline mixes land and sea
   cells. Where a site's surrounding cells disagree on surface type, this falls
   back to the nearest cell of the matching type instead of interpolating.

Usage:
    gfs_points_collector.py --cycle 2026-12-22T06 --leads 0-24
    gfs_points_collector.py --latest            # newest complete cycle
    gfs_points_collector.py --latest --dry-run  # fetch and extract, write nothing
"""
import argparse
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import psycopg2
import psycopg2.extras
import pygrib
import requests
from dotenv import load_dotenv
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

load_dotenv(Path(__file__).parent.parent.parent / '.env')

MODEL_NAME = 'GFS'
NODD = 'https://noaa-gfs-bdp-pds.s3.amazonaws.com'
NOMADS = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod'
UA = 'wx-model-selector/1.0 (point extraction)'
TIMEOUT = 60

# GFS 0.25 degree regular lat/lon grid: 90..-90 by 0.25, 0..359.75 by 0.25.
DLAT = DLON = 0.25
NLAT, NLON = 721, 1440

# (grib param, grib level) -> (canonical variable, units)
WANTED = {
    ('TMP', '2 m above ground'):       ('temperature_2m', 'K'),
    ('DPT', '2 m above ground'):       ('dewpoint_2m', 'K'),
    ('RH', '2 m above ground'):        ('relative_humidity_2m', '%'),
    ('UGRD', '10 m above ground'):     ('u_wind_10m', 'm/s'),
    ('VGRD', '10 m above ground'):     ('v_wind_10m', 'm/s'),
    ('GUST', 'surface'):               ('wind_gust_10m', 'm/s'),
    ('TCDC', 'entire atmosphere'):     ('cloud_cover', '%'),
    ('PRES', 'surface'):               ('surface_pressure', 'Pa'),
    ('PRMSL', 'mean sea level'):       ('mslp', 'Pa'),
    ('APCP', 'surface'):               ('total_precipitation', 'kg/m^2'),
    # Added 2026-12-22, closing the last three of the roster's 15 published
    # variables. P2-4 scored GFS at 12 of 15 and the gap was these.
    #
    # The unit strings here are the spellings lattice_unit_norm ALREADY
    # registers, not the tidier ones used above. That inconsistency is
    # deliberate: forecast_station_points_canon inner-joins the norm table on
    # (variable, units), so an unregistered pair is not flagged -- it is
    # silently dropped from the view and from every downstream reader. The four
    # pairs above were written before anyone checked, and 42,438 rows a day
    # went nowhere until aliases were added for them (sql/p2_3_unit_aliases.sql).
    # These three have no stored rows yet, so matching the registered spelling
    # costs nothing and needs no alias at all.
    #
    # Note the level strings are read from a real .idx, not guessed. CAPE is
    # published at four levels and RH at two; keying on (param, level) is what
    # keeps 'RH:2 m above ground' apart from
    # 'RH:entire atmosphere (considered as a single layer)'.
    ('VIS', 'surface'):                ('visibility', 'm'),
    ('CAPE', 'surface'):               ('cape', 'J kg**-1'),
    ('PWAT', 'entire atmosphere (considered as a single layer)'):
                                       ('precipitable_water', 'kg m**-2'),
}
MASK = ('LAND', 'surface')

# TCDC is published both instantaneously ("3 hour fcst") and time-averaged
# ("0-3 hour ave fcst"). Take the instantaneous one, so cloud cover means the
# same thing at every lead.
INSTANTANEOUS_ONLY = {('TCDC', 'entire atmosphere')}

# The full published schedule: hourly to 120 h, then 3-hourly to 384 h.
#
# Was capped at 240 h, which left 48 of the 209 published leads unfetched --
# and P2-4 counts a published lead we do not fetch as missing, correctly.
# f384 was confirmed present on NODD before extending this.
LEADS = sorted(set(range(0, 121)) | set(range(123, 385, 3)))

# GFS publishes about 3h40m after the cycle; treat a cycle as ready at +4h.
READY_AFTER = timedelta(hours=4)


def parse_idx(text):
    """One dict per GRIB message, with the byte offset it starts at."""
    out = []
    for line in text.strip().split('\n'):
        parts = line.split(':')
        if len(parts) < 6:
            continue
        out.append(dict(num=int(parts[0]), start=int(parts[1]),
                        param=parts[3], level=parts[4], fcst=parts[5]))
    return out


def accumulation_end(fcst):
    """Lead hour a message is valid AT, from the .idx forecast field.

    '3 hour fcst'       -> 3    (instantaneous)
    '0-3 hour acc fcst' -> 3    (accumulated over 0..3; valid at the END)
    'anl'               -> 0

    Returning the end is the whole point: stamping the start is what put
    precipitation in the wrong lead bin on the grid path.
    """
    fcst = fcst.strip()
    if fcst == 'anl':
        return 0
    m = re.match(r'^(\d+)-(\d+) hour', fcst)
    if m:
        return int(m.group(2))
    m = re.match(r'^(\d+) hour', fcst)
    if m:
        return int(m.group(1))
    return None


def is_averaged(fcst):
    return ' ave ' in fcst or ' avg ' in fcst


def select_messages(entries, lead):
    """Pick the messages to fetch, and say what each one is.

    Returns [(start, end_or_None, key, variable, units)], end being inclusive.
    A duplicate (param, level, fcst) is taken once: GFS publishes APCP twice
    with identical descriptors and the index cannot tell them apart, so the
    first is used and the choice is recorded here rather than left to chance.
    """
    by_start = {e['start']: e for e in entries}
    starts = sorted(by_start)
    nxt = {s: starts[i + 1] - 1 if i + 1 < len(starts) else None
           for i, s in enumerate(starts)}

    chosen, seen = [], set()
    for e in entries:
        key = (e['param'], e['level'])
        if key == MASK:
            variable, units = '_land_mask', '0-1'
        elif key in WANTED:
            variable, units = WANTED[key]
        else:
            continue
        if key in INSTANTANEOUS_ONLY and is_averaged(e['fcst']):
            continue
        if accumulation_end(e['fcst']) != lead:
            continue
        if key in seen:
            continue
        seen.add(key)
        chosen.append((e['start'], nxt[e['start']], key, variable, units))
    return chosen


def merge_ranges(chosen):
    """Coalesce adjacent byte ranges so touching messages ride one request."""
    ordered = sorted(chosen, key=lambda c: c[0])
    merged = []
    for start, end, *_ in ordered:
        if merged and end is not None and merged[-1][1] is not None \
                and start == merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def http_get(session, url, headers=None, tries=4):
    """GET with retries on transient failures.

    S3 drops a connection now and then, and one dropped request over 161 leads
    is a hole in the record that P2-4 then reports as missing data. A 404 is
    not retried: it means the cycle or lead is genuinely not published yet.
    """
    last = None
    for attempt in range(tries):
        try:
            r = session.get(url, headers=headers or {}, timeout=TIMEOUT)
            if r.status_code == 404:
                r.raise_for_status()
            if r.status_code >= 500 or r.status_code == 429:
                raise requests.HTTPError(f'{r.status_code} from {url}', response=r)
            r.raise_for_status()
            return r
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                raise
            last = exc
        except (requests.ConnectionError, requests.Timeout) as exc:
            last = exc
        if attempt < tries - 1:
            time.sleep(2 ** attempt)
    raise last


def fetch_grib(session, base, cycle, lead, chosen):
    """Ranged GETs for only the chosen messages, concatenated."""
    url = f'{base}/gfs.{cycle:%Y%m%d}/{cycle:%H}/atmos/gfs.t{cycle:%H}z.pgrb2.0p25.f{lead:03d}'
    body = b''
    for start, end in merge_ranges(chosen):
        rng = f'bytes={start}-{end}' if end is not None else f'bytes={start}-'
        body += http_get(session, url, {'Range': rng}).content
    return body


def grid_indices(lat, lon):
    """Surrounding grid indices and the bilinear weights, on the regular grid."""
    y = (90.0 - lat) / DLAT
    x = (lon % 360.0) / DLON
    y0, x0 = int(np.floor(y)), int(np.floor(x))
    fy, fx = y - y0, x - x0
    y1, x1 = min(y0 + 1, NLAT - 1), (x0 + 1) % NLON
    corners = [(y0, x0, (1 - fy) * (1 - fx)), (y0, x1, (1 - fy) * fx),
               (y1, x0, fy * (1 - fx)),       (y1, x1, fy * fx)]
    return corners


def cell_latlon(iy, ix):
    return 90.0 - iy * DLAT, ((ix * DLON + 180.0) % 360.0) - 180.0


def haversine_km(a_lat, a_lon, b_lat, b_lon):
    r = 6371.0
    p1, p2 = np.radians(a_lat), np.radians(b_lat)
    dp, dl = p2 - p1, np.radians(b_lon - a_lon)
    h = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(h))


def nearest_matching(lat, lon, mask, want_land, radius=3):
    """Nearest cell whose surface type matches, searched outward."""
    y0 = int(round((90.0 - lat) / DLAT))
    x0 = int(round((lon % 360.0) / DLON))
    best = None
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            iy, ix = y0 + dy, (x0 + dx) % NLON
            if not (0 <= iy < NLAT):
                continue
            if (mask[iy, ix] >= 0.5) != want_land:
                continue
            clat, clon = cell_latlon(iy, ix)
            d = haversine_km(lat, lon, clat, clon)
            if best is None or d < best[0]:
                best = (d, iy, ix)
    return best


def extract(values, mask, site):
    """One site's value, with the method and the distance it came from.

    Bilinear where the four surrounding cells share the site's surface type;
    otherwise the nearest cell of the matching type. Interpolating across a
    coastline averages sea-surface and land-surface values into a number that
    describes neither, which matters most at exactly the coastal and buoy sites
    this registry is full of.
    """
    lat, lon = site['lat'], site['lon']
    want_land = site['platform'] != 'buoy'
    corners = grid_indices(lat, lon)

    if all((mask[iy, ix] >= 0.5) == want_land for iy, ix, _ in corners):
        val = sum(values[iy, ix] * w for iy, ix, w in corners)
        iy, ix, _ = max(corners, key=lambda c: c[2])
        clat, clon = cell_latlon(iy, ix)
        return val, 'bilinear', haversine_km(lat, lon, clat, clon)

    hit = nearest_matching(lat, lon, mask, want_land)
    if hit is None:
        return None, None, None
    d, iy, ix = hit
    return values[iy, ix], 'nearest_same_surface', d


def load_sites(cur):
    cur.execute("""
        SELECT site_id, lat, lon, platform FROM sites
        WHERE active_to IS NULL AND lat IS NOT NULL AND lon IS NOT NULL
        ORDER BY site_id
    """)
    return [dict(site_id=r[0], lat=float(r[1]), lon=float(r[2]), platform=r[3])
            for r in cur.fetchall()]


def latest_cycle(now=None):
    now = now or datetime.now(timezone.utc)
    t = now - READY_AFTER
    return t.replace(hour=(t.hour // 6) * 6, minute=0, second=0, microsecond=0)


def collect_lead(session, base, cycle, lead, sites, mask_cache, dry_run):
    """Fetch one lead and return its rows.

    The cycle is normalised to UTC first. NODD paths carry the cycle hour, and
    formatting a timestamp that arrived in another zone silently requests a
    cycle that does not exist -- a timestamptz read back from this database
    comes out in the session's zone, which is how a 12Z cycle asks for 04Z.
    """
    cycle = cycle.astimezone(timezone.utc)
    url = (f'{base}/gfs.{cycle:%Y%m%d}/{cycle:%H}/atmos/'
           f'gfs.t{cycle:%H}z.pgrb2.0p25.f{lead:03d}.idx')
    entries = parse_idx(http_get(session, url).text)
    chosen = select_messages(entries, lead)
    if not chosen:
        logger.warning(f'f{lead:03d}: no wanted messages in the index')
        return []

    body = fetch_grib(session, base, cycle, lead, chosen)
    with tempfile.NamedTemporaryFile(suffix='.grib2', delete=False) as fh:
        fh.write(body)
        path = fh.name
    try:
        arrays = []
        grbs = pygrib.open(path)
        try:
            for grb in grbs:
                # Copied out: pygrib's arrays are only valid while the file is
                # open.
                arrays.append((grb.messagenumber, np.array(grb.values)))
        finally:
            grbs.close()

        # Pair decoded messages to what was asked for by position. The invariant
        # that makes this sound: the ranged GETs are issued in ascending byte
        # order and concatenated in that order, so message number N in the temp
        # file is the Nth wanted message by byte offset. Both sides are sorted
        # explicitly rather than relying on dict iteration order.
        arrays.sort(key=lambda a: a[0])
        ordered = sorted(chosen, key=lambda c: c[0])
        if len(arrays) != len(ordered):
            raise RuntimeError(
                f'asked for {len(ordered)} messages, decoded {len(arrays)}; '
                f'refusing to pair them by position')
        decoded = {}
        for (_num, values), (_s, _e, _key, variable, units) in zip(arrays, ordered):
            decoded[variable] = (values, units)
    finally:
        os.unlink(path)

    if '_land_mask' in decoded:
        mask_cache['mask'] = decoded.pop('_land_mask')[0]
    mask = mask_cache.get('mask')
    if mask is None:
        logger.error(f'f{lead:03d}: no land mask available; skipped')
        return []

    valid = cycle + timedelta(hours=lead)
    rows = []
    for site in sites:
        vals = {}
        for variable, (values, units) in decoded.items():
            v, method, dist = extract(values, mask, site)
            if v is None or not np.isfinite(v):
                continue
            vals[variable] = v
            rows.append((MODEL_NAME, site['site_id'], variable, cycle, valid,
                         lead, float(v), units, float(dist), True, method, 'live'))
        # Wind speed and direction are derived, not published; mark them so.
        if 'u_wind_10m' in vals and 'v_wind_10m' in vals:
            u, v = vals['u_wind_10m'], vals['v_wind_10m']
            spd = float(np.hypot(u, v))
            drc = float((np.degrees(np.arctan2(-u, -v)) + 360.0) % 360.0)
            for variable, value, units in (('wind_speed_10m', spd, 'm/s'),
                                           ('wind_direction_10m', drc, 'deg')):
                rows.append((MODEL_NAME, site['site_id'], variable, cycle, valid,
                             lead, value, units, None, True, 'derived_from_uv',
                             'live'))
    logger.info(f'f{lead:03d}: {len(decoded)} fields -> {len(rows)} rows'
                + (' (dry run)' if dry_run else ''))
    return rows


COLS = ('model_name', 'point_id', 'variable', 'init_time', 'valid_time',
        'lead_time_hours', 'value', 'units', 'distance_km', 'init_time_exact',
        'extraction_method', 'source')


def write_rows(conn, rows):
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.execute("SET lock_timeout = '10s'")
        psycopg2.extras.execute_values(
            cur,
            f"INSERT INTO forecast_station_points ({','.join(COLS)}) VALUES %s "
            f"ON CONFLICT (model_name, point_id, variable, init_time, valid_time) "
            f"DO UPDATE SET value = EXCLUDED.value, units = EXCLUDED.units, "
            f"distance_km = EXCLUDED.distance_km, "
            f"init_time_exact = EXCLUDED.init_time_exact, "
            f"extraction_method = EXCLUDED.extraction_method, "
            f"source = EXCLUDED.source, lead_time_hours = EXCLUDED.lead_time_hours "
            # Never rewrite a row verification has already scored: the stored
            # value would then disagree with the verification taken against it.
            # Unverified rows are improved in place; verified ones are left as
            # the record of what was actually served.
            f"WHERE forecast_station_points.verified_at IS NULL",
            rows, page_size=5000)
    conn.commit()
    return len(rows)


def parse_leads(spec):
    if not spec:
        return LEADS
    out = set()
    for part in spec.split(','):
        if '-' in part:
            a, b = part.split('-')
            out |= {l for l in LEADS if int(a) <= l <= int(b)}
        else:
            out.add(int(part))
    return sorted(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--cycle', help='cycle, e.g. 2026-12-22T06')
    g.add_argument('--latest', action='store_true', help='newest ready cycle')
    ap.add_argument('--leads', help='e.g. 0-24 or 0,3,6; default every published lead')
    ap.add_argument('--dry-run', action='store_true', help='extract but do not write')
    ap.add_argument('--nomads', action='store_true', help='use NOMADS instead of NODD')
    args = ap.parse_args()

    cycle = (latest_cycle() if args.latest
             else datetime.strptime(args.cycle, '%Y-%m-%dT%H')
                  .replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    leads = parse_leads(args.leads)
    base = NOMADS if args.nomads else NODD

    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = False
    with conn.cursor() as cur:
        sites = load_sites(cur)
    conn.rollback()
    logger.info(f'GFS {cycle:%Y-%m-%d %H}Z, {len(leads)} leads, {len(sites)} sites, '
                f'from {"NOMADS" if args.nomads else "NODD"}')

    session = requests.Session()
    session.headers['User-Agent'] = UA
    mask_cache, total, failed = {}, 0, []
    for lead in leads:
        try:
            rows = collect_lead(session, base, cycle, lead, sites, mask_cache,
                                args.dry_run)
            if not args.dry_run:
                total += write_rows(conn, rows)
            else:
                total += len(rows)
        except requests.HTTPError as exc:
            logger.warning(f'f{lead:03d}: {exc}')
            failed.append(lead)
        except Exception as exc:
            logger.error(f'f{lead:03d}: {type(exc).__name__}: {exc}')
            failed.append(lead)

    if failed:
        logger.warning(f'{len(failed)} lead(s) failed: {failed[:20]}')
    logger.success(f'{total:,} rows{" (dry run, nothing written)" if args.dry_run else ""}')
    return 1 if failed and not total else 0


if __name__ == '__main__':
    sys.exit(main())
