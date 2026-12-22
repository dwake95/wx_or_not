#!/usr/bin/env python3
"""Exact run (initialisation) times for the Open-Meteo-sourced models.

Why this module exists
----------------------
Both open_meteo_collector and ai_models_collector used to stamp every record
with ``init_time = datetime.now(timezone.utc)`` truncated to the hour, under a
comment claiming "Open-Meteo doesn't expose exact init_time".  That comment is
wrong.  Open-Meteo publishes per-model run metadata as a small JSON file in its
public S3 bucket:

    https://openmeteo.s3.amazonaws.com/data/<slug>/static/meta.json

    {"last_run_initialisation_time": 1766404800,
     "last_run_availability_time":   1766426000,
     "update_interval_seconds":      21600,
     "temporal_resolution_seconds":  10800, ...}

The cost of the old behaviour was not cosmetic:

* A 12Z run collected at 19:15 was stored as a 19Z run, so every lead was
  understated by seven hours.  A "lead 1" row was really a lead-8 forecast.
  Any skill-vs-lead curve built on these rows is sheared by the collection
  schedule, and the shear differs per model because each model's availability
  lag differs (4.5 h for HRDPS, 9.6 h for JMA GSM).
* Running the collector four times a day against a model that publishes twice a
  day created four distinct init_times per real run, so the same forecast was
  stored up to four times under four different identities.  ``COUNT(DISTINCT
  init_time)`` therefore measured our cron, not the vendor.

The slug is NOT the ``models=`` parameter of the forecast API
------------------------------------------------------------
``models=gem_global`` is served from the ``cmc_gem_gdps_15km`` directory;
``models=icon_global`` from ``dwd_icon_global_native``.  Every slug below was
confirmed against the bucket's own listing
(``?list-type=2&delimiter=/&prefix=data/``) and then fetched, rather than
guessed -- an earlier guess-driven pass recorded ``dwd_icon`` and
``cmc_gem_gdps``, both of which are 200-OK but abandoned directories.

Stale metadata is normal and must be detected
---------------------------------------------
Several directories still serve a meta.json that Open-Meteo stopped updating
when it migrated the model to another slug or dropped it:

    dwd_icon            last run 2026-11-30 12Z   (migrated to _global_native)
    cmc_gem_gdps        last run 2026-05-26 00Z   (migrated to _15km)
    bom_access_global   last run 2025-06-26 18Z   (model appears abandoned)
    ncep_nam_conus      last run 2026-11-03 06Z

A stale file is worse than a missing one, because it answers confidently.  So
every resolution is freshness-gated: a run is only called *exact* when the
file's own last run is recent enough to be plausible given the interval and lag
it declares.  When it is not, we fall back to deriving the current cycle from
the schedule the stale file still records (the cadence outlives the file), and
mark the result inexact so P2-4 can refuse to score completeness on it.
"""
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, NamedTuple, Optional

import requests

META_BASE = "https://openmeteo.s3.amazonaws.com/data"
USER_AGENT = "wx-model-selector/1.0 (run metadata)"

# Grace beyond (interval + lag) before a meta.json is judged stale. A run that
# is merely late must not be mistaken for an abandoned directory.
STALE_GRACE = timedelta(hours=6)

# How long a fetched meta.json is reused within one process.
CACHE_TTL_SECONDS = 600

# db model_name -> bucket slug. Verified live 2026-12-22; see module docstring
# for why these differ from the API's models= ids.
SLUGS: Dict[str, str] = {
    'OM_ECMWF_IFS':      'ecmwf_ifs025',
    'OM_ECMWF_AIFS':     'ecmwf_aifs025_single',
    'DWD_ICON_GLOBAL':   'dwd_icon_global_native',
    'DWD_ICON_EU':       'dwd_icon_eu_native',
    'CMC_GDPS':          'cmc_gem_gdps_15km',
    'CMC_HRDPS':         'cmc_gem_hrdps',
    'BOM_ACCESS_G':      'bom_access_global',
    'MF_ARPEGE_WORLD':   'meteofrance_arpege_world025',
    'MF_ARPEGE_EU':      'meteofrance_arpege_europe',
    'JMA_GSM':           'jma_gsm',
    'UKMO_GLOBAL':       'ukmo_global_deterministic_10km',
}

# The seamless blends are deliberately absent from SLUGS.
#
# gfs_seamless and icon_seamless are not models; each is a lead-indexed splice
# of several models (ICON-D2 to ~48 h, then ICON-EU, then ICON global), and the
# members have DIFFERENT run times. There is therefore no single exact
# init_time to resolve, and quoting the finest member's run would be a
# fabrication for every lead past that member's range. They resolve to the
# coarsest member -- the one that covers the whole lead range -- and are always
# marked inexact.
SEAMLESS_BACKING = {
    'GFS_SEAMLESS':      'ncep_gfs025',
    'DWD_ICON_SEAMLESS': 'dwd_icon_global_native',
}


class RunMeta(NamedTuple):
    """One model's published run metadata."""
    slug: str
    init_time: datetime            # last run the file claims
    availability_time: Optional[datetime]
    lag: timedelta                 # availability - initialisation
    interval: timedelta            # between consecutive runs
    step: timedelta                # native output spacing
    fresh: bool                    # is the claimed run recent enough to trust?

    @property
    def native_step_hours(self) -> float:
        return self.step.total_seconds() / 3600.0

    @property
    def lag_hours(self) -> float:
        return self.lag.total_seconds() / 3600.0


class Resolution(NamedTuple):
    """The init_time a collector should stamp, and how much to trust it."""
    init_time: Optional[datetime]
    exact: bool
    method: str                    # meta_json | schedule | unresolved
    meta: Optional[RunMeta]


_cache: Dict[str, tuple] = {}


def _get(url: str, session: Optional[requests.Session], timeout: int = 20):
    getter = session.get if session is not None else requests.get
    return getter(url, headers={'User-Agent': USER_AGENT}, timeout=timeout)


def fetch_meta(slug: str, session: Optional[requests.Session] = None,
               now: Optional[datetime] = None) -> Optional[RunMeta]:
    """Fetch and interpret one model's meta.json. None if unavailable."""
    now = now or datetime.now(timezone.utc)
    hit = _cache.get(slug)
    if hit is not None and time.monotonic() - hit[0] < CACHE_TTL_SECONDS:
        raw = hit[1]
    else:
        try:
            resp = _get(f"{META_BASE}/{slug}/static/meta.json", session)
            if resp.status_code != 200:
                return None
            raw = resp.json()
        except (requests.exceptions.RequestException, ValueError):
            return None
        _cache[slug] = (time.monotonic(), raw)

    return interpret_meta(slug, raw, now)


def interpret_meta(slug: str, raw: dict, now: datetime) -> Optional[RunMeta]:
    """Turn a raw meta.json into a RunMeta, including the freshness verdict.

    Split out from fetch_meta so the staleness rule is testable without a
    network call -- the rule is the part that decides whether a figure is
    allowed to be called exact.
    """
    init_epoch = raw.get('last_run_initialisation_time')
    if not init_epoch:
        return None
    avail_epoch = raw.get('last_run_availability_time')

    init_time = datetime.fromtimestamp(int(init_epoch), timezone.utc)
    avail_time = (datetime.fromtimestamp(int(avail_epoch), timezone.utc)
                  if avail_epoch else None)

    interval = timedelta(seconds=int(raw.get('update_interval_seconds') or 21600))
    step = timedelta(seconds=int(raw.get('temporal_resolution_seconds') or 3600))
    lag = (avail_time - init_time) if avail_time else timedelta(0)
    if lag < timedelta(0):
        lag = timedelta(0)

    fresh = (now - init_time) <= (interval + lag + STALE_GRACE)

    return RunMeta(slug=slug, init_time=init_time, availability_time=avail_time,
                   lag=lag, interval=interval, step=step, fresh=fresh)


def latest_scheduled_run(meta: RunMeta, now: datetime) -> datetime:
    """The most recent cycle that should be published by `now`.

    Derived from the cadence the file records -- the run-hour phase and the
    interval -- not from its (possibly stale) last run. A directory can stop
    being updated while the upstream model keeps running on the same clock, so
    the cadence is the durable part.
    """
    interval_h = max(int(meta.interval.total_seconds() // 3600), 1)
    phase = meta.init_time.hour % interval_h

    cycle = now.replace(minute=0, second=0, microsecond=0)
    cycle -= timedelta(hours=(cycle.hour - phase) % interval_h)
    # Step back until the run has had time to become available.
    while cycle + meta.lag > now:
        cycle -= timedelta(hours=interval_h)
    return cycle


def resolve(model_name: str, session: Optional[requests.Session] = None,
            now: Optional[datetime] = None) -> Resolution:
    """Resolve the run a collector should stamp for one db model_name."""
    now = now or datetime.now(timezone.utc)

    slug = SLUGS.get(model_name)
    seamless = slug is None and model_name in SEAMLESS_BACKING
    if seamless:
        slug = SEAMLESS_BACKING[model_name]
    if slug is None:
        return Resolution(None, False, 'unresolved', None)

    meta = fetch_meta(slug, session=session, now=now)
    if meta is None:
        return Resolution(None, False, 'unresolved', None)

    if meta.fresh and not seamless:
        return Resolution(meta.init_time, True, 'meta_json', meta)

    # Stale directory, or a blend with no single run: keep the cadence, drop
    # the claim of exactness.
    return Resolution(latest_scheduled_run(meta, now), False, 'schedule', meta)


def resolve_all(model_names, session: Optional[requests.Session] = None,
                now: Optional[datetime] = None) -> Dict[str, Resolution]:
    """Resolve several models, reusing one HTTP session and the cache."""
    now = now or datetime.now(timezone.utc)
    close = False
    if session is None:
        session = requests.Session()
        close = True
    try:
        return {m: resolve(m, session=session, now=now) for m in model_names}
    finally:
        if close:
            session.close()


def main():  # pragma: no cover - operator convenience
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--models', nargs='*', default=None)
    args = parser.parse_args()

    names = args.models or sorted(list(SLUGS) + list(SEAMLESS_BACKING))
    now = datetime.now(timezone.utc)
    print(f"{'model':<20} {'slug':<32} {'resolved run':<16} {'exact':<6} "
          f"{'method':<9} {'step':>5} {'lag':>6}")
    for name, res in resolve_all(names, now=now).items():
        m = res.meta
        print(f"{name:<20} {(m.slug if m else '-'):<32} "
              f"{(res.init_time.strftime('%Y-%m-%d %HZ') if res.init_time else '-'):<16} "
              f"{str(res.exact):<6} {res.method:<9} "
              f"{(f'{m.native_step_hours:g}h' if m else '-'):>5} "
              f"{(f'{m.lag_hours:.1f}h' if m else '-'):>6}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
