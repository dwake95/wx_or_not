#!/usr/bin/env python3
"""
Calibrate real model init times for Open-Meteo-sourced models.

WHY THIS EXISTS
---------------
Open-Meteo does not publish a model run time. Confirmed 2026-12-07 against
both api.open-meteo.com/v1/forecast and previous-runs-api.open-meteo.com:
the only time-like field is `generationtime_ms`, the API's own response
latency. The collector therefore wrote `init_time = now()`, which is the
collection wall clock.

THE SIGNAL
----------
Open-Meteo truncates a model's hourly series where the MODEL run ends, not
where the request ends. A run has a fixed length, so

    init = series_end - max_tau        (max_tau constant per model)

max_tau is not looked up in documentation -- documentation disagrees with
itself and models change. It is SOLVED: the correct max_tau is the one that
puts the derived init on a real cycle hour for EVERY probe ever recorded,
with a plausible availability lag. One probe leaves 4 candidates 6h apart;
probes at different times of day collapse that to one, because max_tau is
fixed while init advances.

TWO TRAPS, BOTH HANDLED
-----------------------
1. CLIPPING. If series_end reaches our own forecast_days horizon, the series
   was cut by US and carries no information about the run. gfs_global
   (384h ~ 16 days) hits this at the API's 16-day maximum. Such probes are
   recorded with truncated=true and excluded from solving.
2. BLENDS. Open-Meteo "seamless" products stitch several models across lead
   ranges. They have no single init time, so there is nothing to calibrate --
   they are marked 'undefined' rather than given a wrong answer.

Raw probes are stored append-only in model_run_probe so that a later, better
calibration can be applied RETROACTIVELY to rows already written.
"""
import argparse
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from src.utils.database import get_db_connection

API = "https://api.open-meteo.com/v1/forecast"
FORECAST_DAYS = 16          # the API maximum

# Open-Meteo key -> (our model_name, probe lat, probe lon).
#
# The probe point must lie INSIDE the model's own domain. The first version of
# this script probed everything at one site in Southern California and
# concluded CMC_HRDPS was "not returned by the API" -- in fact HRDPS is a
# Canadian regional model and 34N/-118E is simply outside it. A regional model
# cannot be calibrated from a point it does not cover.
#
# Blends excluded deliberately (no single init exists); see the docstring.
#
# DROPPED, and also worth removing from open_meteo_collector.OPEN_METEO_MODELS:
#   icon_eu / DWD_ICON_EU        - Europe-only
#   meteofrance_arpege_europe    - Europe-only
#   bom_access_global            - returns all-null at every site tried
# All three have produced 0 rows in their entire history (verified against
# forecast_station_points, 2026-12-07) because every station we collect is in
# the United States. They cost an API slot on every collection cycle.
PROBE_MODELS = {
    'gem_global':                     ('CMC_GDPS',        34.0, -118.0),
    'gem_hrdps_continental':          ('CMC_HRDPS',       47.6, -122.3),  # Seattle: inside HRDPS
    'icon_global':                    ('DWD_ICON_GLOBAL', 34.0, -118.0),
    'jma_gsm':                        ('JMA_GSM',         34.0, -118.0),
    'arpege_world':                   ('MF_ARPEGE_WORLD', 34.0, -118.0),
    'ukmo_global_deterministic_10km': ('UKMO_GLOBAL',     34.0, -118.0),
    'ecmwf_ifs':                      ('OM_ECMWF_IFS',    34.0, -118.0),
}

CYCLE_STEP = 6        # candidate init hours must be a multiple of this
MAX_LAG_HOURS = 30    # a run older than this is not what the API is serving
TAU_RANGE = range(6, 409)


def probe() -> List[Dict]:
    """
    Record each model's series bounds, grouping models that share a probe point
    into one API call. One call per distinct coordinate, not one per model.
    """
    probe_time = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    by_site: Dict[tuple, List[str]] = {}
    for api_model, (_, lat, lon) in PROBE_MODELS.items():
        by_site.setdefault((lat, lon), []).append(api_model)

    rows: List[Dict] = []
    for (lat, lon), api_models in by_site.items():
        q = urllib.parse.urlencode({
            'latitude': lat, 'longitude': lon,
            'hourly': 'temperature_2m', 'models': ','.join(api_models),
            'forecast_days': FORECAST_DAYS, 'past_days': 0, 'timezone': 'UTC',
        })
        try:
            with urllib.request.urlopen(f"{API}?{q}", timeout=120) as r:
                data = json.load(r)
        except Exception as e:
            logger.error(f"probe at {lat},{lon} failed: {e}")
            continue

        hourly = data.get('hourly') or {}
        times = hourly.get('time') or []
        if not times:
            logger.error(f"no hourly time axis for probe at {lat},{lon}")
            continue
        request_end = datetime.fromisoformat(times[-1]).replace(tzinfo=timezone.utc)
        rows.extend(_read_site(hourly, times, api_models, probe_time, request_end))
    return rows


def _read_site(hourly, times, api_models, probe_time, request_end) -> List[Dict]:
    rows = []
    for api_model in api_models:
        model_name = PROBE_MODELS[api_model][0]
        # With several models requested, keys are suffixed; with one, they are not.
        values = hourly.get(f'temperature_2m_{api_model}') or (
            hourly.get('temperature_2m') if len(api_models) == 1 else None
        )
        if values is None:
            logger.warning(f"{model_name}: not returned by the API")
            continue

        idx = [i for i, v in enumerate(values) if v is not None]
        if not idx:
            logger.warning(f"{model_name}: all values null")
            continue

        start = datetime.fromisoformat(times[idx[0]]).replace(tzinfo=timezone.utc)
        end = datetime.fromisoformat(times[idx[-1]]).replace(tzinfo=timezone.utc)
        # If the series reaches our own horizon we cut it, not the model.
        truncated = end >= request_end

        rows.append({
            'model_name': model_name, 'api_model': api_model,
            'probe_time': probe_time, 'series_start': start, 'series_end': end,
            'n_hours': len(idx), 'request_end': request_end,
            'truncated': truncated,
        })
        logger.info(
            f"{model_name:<18} end {end:%m-%d %H:%M}Z  "
            f"{len(idx):>3}h{'  [TRUNCATED BY REQUEST - no signal]' if truncated else ''}"
        )
    return rows


def store_probes(cur, rows: List[Dict]) -> int:
    n = 0
    for r in rows:
        cur.execute("""
            INSERT INTO model_run_probe
              (model_name, api_model, probe_time, series_start, series_end,
               n_hours, request_end, truncated)
            VALUES (%(model_name)s, %(api_model)s, %(probe_time)s, %(series_start)s,
                    %(series_end)s, %(n_hours)s, %(request_end)s, %(truncated)s)
            ON CONFLICT (model_name, probe_time) DO NOTHING
        """, r)
        n += cur.rowcount
    return n


def solve(cur, model_name: str) -> Dict:
    """
    Intersect the max_tau candidate sets implied by every usable probe.

    Each probe independently constrains max_tau: only those values that put the
    derived init on a cycle hour, at a plausible lag, survive. Because max_tau
    is a constant of the model, the true value is in EVERY probe's set, so the
    intersection shrinks as probes accumulate at different times of day.
    """
    cur.execute("""
        SELECT probe_time, series_end FROM model_run_probe
        WHERE model_name = %s AND NOT truncated
        ORDER BY probe_time
    """, (model_name,))
    probes = cur.fetchall()
    if not probes:
        return {'n_probes': 0, 'candidates': [], 'cycles': []}

    surviving: Optional[set] = None
    for probe_time, series_end in probes:
        ok = set()
        for tau in TAU_RANGE:
            init = series_end - timedelta(hours=tau)
            if init.astimezone(timezone.utc).hour % CYCLE_STEP != 0:
                continue
            lag = (probe_time - init).total_seconds() / 3600.0
            if not (0 <= lag <= MAX_LAG_HOURS):
                continue
            ok.add(tau)
        surviving = ok if surviving is None else (surviving & ok)

    cands = sorted(surviving or [])
    cycles = sorted({
        (se - timedelta(hours=cands[0])).astimezone(timezone.utc).hour
        for _, se in probes
    }) if len(cands) == 1 else []

    return {'n_probes': len(probes), 'candidates': cands, 'cycles': cycles}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--no-probe', action='store_true',
                    help='solve from stored probes only, do not call the API')
    args = ap.parse_args()

    with get_db_connection() as conn:
        with conn.cursor() as cur:
            if not args.no_probe:
                rows = probe()
                if rows:
                    stored = store_probes(cur, rows)
                    conn.commit()
                    logger.info(f"stored {stored} new probe(s)")

            logger.info("-" * 78)
            resolved = 0
            for model_name in sorted(m[0] for m in PROBE_MODELS.values()):
                r = solve(cur, model_name)
                n = len(r['candidates'])
                tau = r['candidates'][0] if n == 1 else None
                cur.execute("""
                    UPDATE model_run_calibration
                       SET max_tau_hours = %s, cycle_hours = %s, n_probes = %s,
                           n_candidates = %s, candidates = %s,
                           resolved_at = CASE WHEN %s THEN now() ELSE resolved_at END
                     WHERE model_name = %s
                """, (tau, r['cycles'] or None, r['n_probes'], n,
                      r['candidates'], tau is not None, model_name))
                if tau is not None:
                    resolved += 1
                    logger.info(
                        f"{model_name:<18} RESOLVED max_tau={tau}h  "
                        f"cycles={r['cycles']}  ({r['n_probes']} probes)"
                    )
                else:
                    logger.info(
                        f"{model_name:<18} ambiguous: {n} candidates "
                        f"{r['candidates'][:6]}  ({r['n_probes']} probes)"
                    )
            conn.commit()
            logger.info("-" * 78)
            logger.info(f"{resolved}/{len(PROBE_MODELS)} models resolved")
    return 0


if __name__ == '__main__':
    sys.exit(main())
