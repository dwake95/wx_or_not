#!/usr/bin/env python3
"""P2-1/P2-6: the site registry, read from the database.

What this replaces
------------------
`src/config/regions.py` holds a hand-written `REGIONS` dict, and **ten further
copies of it exist** -- nine collectors plus `src/ml/model_recommender.py` each
carry their own. They have drifted, and the drift is not cosmetic:

    pacific_nw.lon_max   config/regions.py   -116.0
    pacific_nw.lon_max   all ten collectors  -120.0

Spokane (KGEG) is at -117.53. It is inside the registry's Pacific Northwest and
**outside every collector's**, so no NOAA grid model reaches it -- while the
station itself reports, and the Open-Meteo collectors query it by coordinate
and do. A station that observes and that half the models cover is worse than
one that is simply absent: it enters the comparison as a site where the NOAA
models have no forecast, and reads as their failure.

A bounding box is also the wrong shape for the question. The collectors ask
"which grid cells do I download?", but what the system needs is "which sites
must this model produce a forecast for?", and that is a membership test against
a registry, which `site_in_domain()` already answers per model.

Design
------
The registry is the `sites` table. This module reads it, and caches a snapshot
to disk so that a database outage degrades to the last known registry rather
than to a stale bounding box. It deliberately does NOT fall back to
`regions.py`: falling back to the thing being replaced would hide exactly the
drift this exists to remove, and would do it silently.

`active_to IS NULL` filters retired sites, matching `expected_case_template`,
so a collector and the P2-4 denominator cannot disagree about which sites are
live.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import Mapping
from typing import Dict, Iterable, List, Optional

from loguru import logger

CACHE_PATH = Path(__file__).resolve().parent.parent.parent / 'output' / 'sites_snapshot.json'

# How stale the on-disk snapshot may be before its use is reported as a
# problem rather than a fallback. A registry that has not been refreshed in a
# week is not a cache, it is a second copy of the data -- the thing this module
# exists to abolish.
SNAPSHOT_WARN_DAYS = 7


@dataclass(frozen=True)
class Site:
    site_id: str
    name: str
    lat: float
    lon: float
    platform: str
    elevation_m: Optional[float] = None
    obs_source: Optional[str] = None
    site_class: Optional[str] = None
    skill_domain: Optional[str] = None
    groups: tuple = field(default_factory=tuple)
    aliases: tuple = field(default_factory=tuple)

    @property
    def is_marine(self) -> bool:
        return self.platform == 'buoy'


SELECT = """
    SELECT site_id, name, lat, lon, platform, elevation_m, obs_source,
           site_class, skill_domain, groups, aliases
    FROM sites
    WHERE (%(include_retired)s OR active_to IS NULL)
    ORDER BY site_id
"""


def _row_to_site(r) -> Site:
    return Site(site_id=r[0], name=r[1], lat=float(r[2]), lon=float(r[3]),
                platform=r[4],
                elevation_m=float(r[5]) if r[5] is not None else None,
                obs_source=r[6], site_class=r[7], skill_domain=r[8],
                groups=tuple(r[9] or ()), aliases=tuple(r[10] or ()))


def _write_snapshot(sites: List[Site]) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {'written_at': datetime.now(timezone.utc).isoformat(),
                   'sites': [asdict(s) for s in sites]}
        tmp = CACHE_PATH.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(payload, indent=1))
        tmp.replace(CACHE_PATH)   # atomic, so a crash cannot leave a half file
    except OSError as exc:
        logger.warning(f'could not write the site snapshot: {exc}')


def _read_snapshot() -> Optional[List[Site]]:
    if not CACHE_PATH.exists():
        return None
    try:
        payload = json.loads(CACHE_PATH.read_text())
    except (OSError, ValueError) as exc:
        logger.error(f'site snapshot unreadable: {exc}')
        return None
    written = payload.get('written_at')
    if written:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(written)
        if age.days >= SNAPSHOT_WARN_DAYS:
            logger.error(
                f'the site snapshot is {age.days} days old. It is being used '
                f'because the database could not be read, but at this age it '
                f'is no longer a cache -- registry changes since then are '
                f'invisible to whatever is running.')
        else:
            logger.warning(f'using the site snapshot, {age.days} day(s) old')
    return [Site(**{**s, 'groups': tuple(s.get('groups') or ()),
                    'aliases': tuple(s.get('aliases') or ())})
            for s in payload.get('sites', [])]


def load_sites(include_retired: bool = False,
               platform: Optional[str] = None,
               group: Optional[str] = None,
               allow_snapshot: bool = True) -> List[Site]:
    """Every registry site, from the database, with a snapshot fallback."""
    sites: Optional[List[Site]] = None
    try:
        from src.utils.database import get_db_connection
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(SELECT, {'include_retired': include_retired})
                sites = [_row_to_site(r) for r in cur.fetchall()]
        if sites:
            _write_snapshot(sites)
    except Exception as exc:  # noqa: BLE001 - any DB failure falls back
        logger.error(f'could not read the sites table: {exc}')

    if not sites:
        if not allow_snapshot:
            raise RuntimeError('the sites table could not be read and the '
                               'snapshot fallback was disabled')
        sites = _read_snapshot()
    if not sites:
        # Deliberately not a fallback to regions.py. Reverting to the
        # hand-written bounding boxes is how the Spokane gap survived for
        # months: the system kept working, so nothing reported it.
        raise RuntimeError(
            'no site registry is available: the sites table could not be read '
            'and there is no usable snapshot. Refusing to fall back to '
            'config/regions.py, whose bounding boxes are what P2-1 replaces.')

    if platform is not None:
        sites = [s for s in sites if s.platform == platform]
    if group is not None:
        sites = [s for s in sites if group in s.groups]
    return sites


def site_points(**kwargs) -> List[Dict]:
    """The registry as the shape the collectors want: id, name, lat, lon."""
    return [{'site_id': s.site_id, 'name': s.name, 'lat': s.lat,
             'lon': s.lon, 'platform': s.platform}
            for s in load_sites(**kwargs)]


def by_id(sites: Optional[Iterable[Site]] = None) -> Dict[str, Site]:
    """Index by site_id AND by every alias.

    Both, because the stored identifier is not consistent: a forecast row may
    carry `SAN` where the registry calls the site `KSAN`. Resolving through
    this map is how a reader avoids the other repair -- joining through
    `sites.aliases` with a plain join, which multiplies rows by the alias count
    and produced coverage figures above 100 pct in the first pass of P2-0.
    """
    out: Dict[str, Site] = {}
    for s in (sites if sites is not None else load_sites()):
        out[s.site_id] = s
        for a in s.aliases:
            out.setdefault(a, s)
    return out


def bounding_box(sites: Optional[Iterable[Site]] = None, pad_deg: float = 0.0):
    """The box that encloses the registry, for collectors that must fetch a grid.

    Computed from the registry rather than written down, so it cannot drift
    from it. Grid collectors still need a rectangle to download; what they must
    not do is use a rectangle as the definition of which sites exist.
    """
    sites = list(sites if sites is not None else load_sites())
    if not sites:
        raise ValueError('no sites to bound')
    return {
        'lat_min': min(s.lat for s in sites) - pad_deg,
        'lat_max': max(s.lat for s in sites) + pad_deg,
        'lon_min': min(s.lon for s in sites) - pad_deg,
        'lon_max': max(s.lon for s in sites) + pad_deg,
    }


def missing_from_legacy_regions() -> List[Site]:
    """Registry sites no collector bounding box reaches.

    The drift report. This is what turns 'the boxes have drifted' into a list
    of stations the NOAA models silently do not cover.
    """
    from src.config.regions import REGIONS
    boxes = [b for b in (_bounds(r) for r in REGIONS.values()) if len(b) == 4]
    out = []
    for s in load_sites():
        if not any(b['lat_min'] <= s.lat <= b['lat_max']
                   and b['lon_min'] <= s.lon <= b['lon_max'] for b in boxes):
            out.append(s)
    return out


# The ten modules that carry their own copy of REGIONS. Listed so the drift
# can be measured rather than asserted.
LEGACY_REGION_HOLDERS = [
    'src.config.regions',
    'src.collectors.gfs_collector_v2',
    'src.collectors.hrrr_collector',
    'src.collectors.rap_collector',
    'src.collectors.nam_collector',
    'src.collectors.nbm_collector',
    'src.collectors.gefs_collector',
    'src.collectors.ecmwf_collector',
    'src.collectors.ww3_collector',
    'src.collectors.hycom_collector',
    'src.collectors.ai_models_collector',
    'src.ml.model_recommender',
]


def _bounds(region: Dict) -> Dict:
    """One region's box, whichever shape the module writes it in.

    config/regions.py nests the edges under 'bounds'; the ten copies put them
    flat on the region. Reading only one shape made every copy look like it had
    no box at all -- a comparison that reports total disagreement is as useless
    as one that reports none.
    """
    if isinstance(region.get('bounds'), dict):
        return region['bounds']
    return {k: region[k] for k in ('lat_min', 'lat_max', 'lon_min', 'lon_max')
            if k in region}


def region_box_drift() -> Dict[str, Dict]:
    """Where any remaining copy of REGIONS disagrees with the config, box by box.

    Asserting 'they have drifted' is not actionable; this says which key in
    which module differs from the canonical config, so the fix is a list rather
    than an audit.

    Since P2-1 the ten collectors share the registry-derived mapping, so they
    report ``'registry'`` rather than a diff. That is reported explicitly rather
    than by omission: an empty result would otherwise read the same whether the
    copies agree, are gone, or were never examined.
    """
    import importlib
    canonical = importlib.import_module('src.config.regions').REGIONS
    drift: Dict[str, Dict] = {}
    for mod_name in LEGACY_REGION_HOLDERS[1:]:
        try:
            regions = getattr(importlib.import_module(mod_name), 'REGIONS', None)
        except Exception as exc:  # noqa: BLE001
            drift[mod_name] = {'error': str(exc)}
            continue
        if regions is None:
            drift[mod_name] = {'source': 'no REGIONS attribute'}
            continue
        if isinstance(regions, LazyRegions):
            drift[mod_name] = {'source': 'registry'}
            continue
        if not isinstance(regions, dict):
            drift[mod_name] = {'source': f'not a mapping: {type(regions).__name__}'}
            continue
        diffs = {}
        for key, cfg in canonical.items():
            mine = regions.get(key)
            if mine is None:
                diffs[key] = 'absent'
                continue
            cb, mb = _bounds(cfg), _bounds(mine)
            for edge in ('lat_min', 'lat_max', 'lon_min', 'lon_max'):
                if cb.get(edge) != mb.get(edge):
                    diffs[f'{key}.{edge}'] = (cb.get(edge), mb.get(edge))
        if diffs:
            drift[mod_name] = diffs
    return drift


def sites_missed_by(regions: Dict, sites: Optional[Iterable[Site]] = None) -> List[Site]:
    """Registry sites that fall inside no box of one REGIONS dict."""
    boxes = [b for b in (_bounds(r) for r in regions.values()) if len(b) == 4]
    return [s for s in (sites if sites is not None else load_sites())
            if not any(b['lat_min'] <= s.lat <= b['lat_max']
                       and b['lon_min'] <= s.lon <= b['lon_max'] for b in boxes)]


REGION_HALO_DEG = 0.5


def regions_from_registry(sites: Optional[Iterable[Site]] = None,
                          halo_deg: float = REGION_HALO_DEG) -> Dict:
    """The collectors' REGIONS dict, derived from the registry.

    A drop-in for the hand-written literal that each of the ten grid collectors
    carries its own copy of. Same shape, same keys, so nothing downstream of
    ``REGIONS`` changes -- including the region count, which matters because
    HRRR sleeps between regions and the run time is budgeted around it.

    How the boxes are built, and why not simply widened by hand:

    * The legacy boxes supply only the *names and seed centres*. Every active
      site is assigned to the nearest seed by centroid distance, so no site can
      fall outside every box the way three Gulf buoys do today -- the
      assignment is total by construction rather than by someone remembering to
      extend an edge.
    * Each box is then the tight bounding box of the sites assigned to it, plus
      ``halo_deg`` so bilinear interpolation has cells on all four sides. This
      usually *shrinks* a box rather than widening it, which matters while grid
      retention is the binding constraint.
    * ``pacific_nw.lon_max`` is fixed as a side effect, not as a special case:
      KGEG and SFF at -117.5 are assigned to that seed and the box grows to
      hold them. No edge is written down anywhere, so it cannot drift again.

    The one thing this does not do is make a grid collector correct for a site
    the model's own domain excludes. A box is about what to download; the
    roster's domain is about what the model can answer for. They are different
    questions and ``site_model_domain`` answers the second.
    """
    from src.config.regions import REGIONS as LEGACY

    sites = [s for s in (sites if sites is not None else load_sites())]
    if not sites:
        raise ValueError('no sites to build regions from')

    seeds = {}
    for name, region in LEGACY.items():
        b = _bounds(region)
        if b is None:
            continue
        seeds[name] = ((b['lat_min'] + b['lat_max']) / 2.0,
                       (b['lon_min'] + b['lon_max']) / 2.0)
    if not seeds:
        raise RuntimeError('config/regions.py defines no usable region boxes')

    members: Dict[str, List[Site]] = {name: [] for name in seeds}
    for site in sites:
        nearest = min(seeds, key=lambda n: ((site.lat - seeds[n][0]) ** 2 +
                                            (site.lon - seeds[n][1]) ** 2))
        members[nearest].append(site)

    out = {}
    for name, group in members.items():
        if not group:
            continue          # a legacy box no registry site is nearest to
        box = bounding_box(group, pad_deg=halo_deg)
        box['name'] = LEGACY[name].get('name', name)
        box['site_count'] = len(group)
        out[name] = box
    return out


class LazyRegions(Mapping):
    """``REGIONS`` as a mapping that builds itself on first use.

    The collectors read ``REGIONS[region_id]`` from inside their own module, so
    a PEP 562 module ``__getattr__`` does not help: a plain global lookup never
    reaches it and would raise NameError. A mapping does work, and keeps the
    load lazy, which matters because a collector should fail when it *runs*
    without a registry, not when something merely imports it -- import-time
    database access would break the test suite and every tool that reads a
    constant out of these modules.
    """

    __slots__ = ('_cache', '_halo')

    def __init__(self, halo_deg: float = None):
        self._cache = None
        self._halo = halo_deg

    def _load(self) -> Dict:
        if self._cache is None:
            kw = {} if self._halo is None else {'halo_deg': self._halo}
            self._cache = regions_from_registry(**kw)
        return self._cache

    def refresh(self) -> Dict:
        """Drop the cache, for a long-lived process that outlives a site edit."""
        self._cache = None
        return self._load()

    def __getitem__(self, key):
        return self._load()[key]

    def __iter__(self):
        return iter(self._load())

    def __len__(self):
        return len(self._load())

    def __repr__(self):
        if self._cache is None:
            return '<LazyRegions: not yet loaded>'
        return f'<LazyRegions: {len(self._cache)} regions from the site registry>'


# The singleton every collector imports. One instance, so the registry is read
# once per process however many collectors a script pulls in.
REGIONS = LazyRegions()


def main():  # pragma: no cover - operator convenience
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--platform', default=None)
    ap.add_argument('--drift', action='store_true',
                    help='list registry sites no legacy bounding box reaches')
    ap.add_argument('--boxes', action='store_true',
                    help='report where the ten copies of REGIONS disagree')
    args = ap.parse_args()

    sites = load_sites(platform=args.platform)
    logger.info(f'{len(sites)} registry sites')
    for s in sites:
        logger.info(f'  {s.site_id:<10} {s.platform:<8} '
                    f'{s.lat:>8.3f} {s.lon:>9.3f}  {s.name}')
    logger.info(f'enclosing box: {bounding_box(sites)}')

    if args.drift:
        gaps = missing_from_legacy_regions()
        if gaps:
            logger.error(f'{len(gaps)} site(s) no legacy bounding box reaches:')
            for s in gaps:
                logger.error(f'  {s.site_id} ({s.name}) at '
                             f'{s.lat:.3f}, {s.lon:.3f}')
        else:
            logger.success('every registry site falls inside some legacy box')

    if args.boxes:
        import importlib
        drift = region_box_drift()
        if not drift:
            logger.success('every copy of REGIONS matches config/regions.py')
        for mod_name, diffs in sorted(drift.items()):
            logger.error(f'{mod_name}:')
            for key, vals in sorted(diffs.items()):
                logger.error(f'    {key}: config {vals[0]} vs copy {vals[1]}'
                             if isinstance(vals, tuple) else f'    {key}: {vals}')
            regions = getattr(importlib.import_module(mod_name), 'REGIONS', None)
            if isinstance(regions, dict):
                missed = sites_missed_by(regions, sites)
                extra = {s.site_id for s in missed} - {s.site_id for s in
                                                       missing_from_legacy_regions()}
                if extra:
                    logger.error(f'    sites this copy misses that the '
                                 f'canonical config reaches: {sorted(extra)}')
    return 0


if __name__ == '__main__':
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
    raise SystemExit(main())
