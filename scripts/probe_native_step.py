#!/usr/bin/env python3
"""Find, per model, the lead at which Open-Meteo stops holding native output.

Why this exists
---------------
``temporal_resolution_seconds`` in a model's ``meta.json`` is the dataset's
*stored* step, and it is one number for the whole dataset. A value above one
hour proves interpolation and bounds how much of what we store is model output.
A value of one hour proves nothing: ICON global is hourly to 78 h and
3-hourly after it, and JMA GSM, ARPEGE and the IFS all coarsen at some lead.
The field cannot express that, so a model that coarsens looks identical to one
that does not, and ``model_native_share`` is silently wrong past the break.

So ask the data instead. If the API serves hourly values that were
interpolated from a 3-hourly field, the hours between two anchors lie on a
straight line *exactly*, so the second difference across them is zero to within
float noise. Native hourly output does not do that: weather is not linear at
hourly resolution, and the second difference stays well clear of zero.

The detector
------------
For each lead hour i with neighbours, compute |v[i-1] - 2*v[i] + v[i+1]|. A
"flat" hour is one where that is below ``FLAT_EPS``. Native stretches have a
flat rate near zero; interpolated stretches have a flat rate near (step-1)/step
-- 1/2 for a 2-hourly field, 2/3 for 3-hourly, 5/6 for 6-hourly. Reading the
flat rate in a sliding window therefore gives both *where* the break is and
*what step* it changes to, instead of just "something changed".

Temperature is the probe variable: it is continuous, it is published by every
model here, and it is the one variable none of them derive from another.

Caveats this does NOT paper over
--------------------------------
* A genuinely linear hour -- a long clear-sky night, say -- also reads flat.
  That is why the verdict is a rate over a window, never a single hour.
* A model whose native step is 3-hourly throughout reads as interpolated from
  lead 0, which is correct and is what ``native_step_hours`` already records.
* This says what the API *serves*, which is the only thing that matters for
  what we store. It is not a claim about the vendor's own archive.
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.collectors import om_run_meta  # noqa: E402
from src.collectors.om_run_meta import SLUGS  # noqa: E402

API = 'https://api.open-meteo.com/v1/forecast'
UA = 'wx-model-selector/1.0 (native step probe)'
TIMEOUT = 90

# One mid-latitude land point with real weather. A single point is enough:
# interpolation is applied to the time axis, not the space axis, so every point
# in the same dataset breaks at the same lead.
PROBE_LAT, PROBE_LON = 45.62, -122.65

# The API serves temperature to 0.1 C, so an exact equality test is wrong:
# a rounded straight line lands within half a step of the true line. 0.051 is
# that half step, which admits a rounded fill and excludes real curvature.
WINDOW = 24          # hours per verdict window

# The API's model= parameter, which is not the S3 slug.
API_MODELS = {
    'OM_ECMWF_IFS': 'ecmwf_ifs025',
    'OM_ECMWF_AIFS': 'ecmwf_aifs025_single',
    'DWD_ICON_GLOBAL': 'icon_global',
    'CMC_GDPS': 'gem_global',
    'CMC_HRDPS': 'gem_hrdps_continental',
    'MF_ARPEGE_WORLD': 'meteofrance_arpege_world025',
    'JMA_GSM': 'jma_gsm',
    'UKMO_GLOBAL': 'ukmo_global_deterministic_10km',
}


def fetch_series(session, api_model, days):
    r = session.get(API, params={
        'latitude': PROBE_LAT, 'longitude': PROBE_LON,
        'hourly': 'temperature_2m', 'models': api_model,
        'forecast_days': days, 'timezone': 'UTC',
    }, headers={'User-Agent': UA}, timeout=TIMEOUT)
    r.raise_for_status()
    hourly = r.json().get('hourly', {})
    # a single-model request returns the bare key, not a suffixed one
    vals = hourly.get(f'temperature_2m_{api_model}')
    if vals is None:
        vals = hourly.get('temperature_2m')
    return hourly.get('time', []), vals


def lerp_match_rate(vals, lo, hi, step):
    """Share of the in-between hours that ARE the linear fill for this step.

    Second differences were the first attempt and they do not survive the
    API's 0.1 C rounding: a rounded straight line has second differences of
    0 or +/-0.1, so the detector ended up measuring whether the slope happened
    to be a multiple of 0.1 rather than whether the line was straight.

    This instead takes each candidate step, brackets every non-anchor hour
    between its two anchors, and asks whether the served value is what linear
    interpolation between them would round to. Interpolated data matches
    essentially always; native hourly data matches only where the weather
    happens to be linear, which over a day is not often. The phase is unknown,
    so every offset is tried and the best is returned with it.
    """
    best = (0.0, None, 0)
    for offset in range(step):
        match = total = 0
        i = lo + offset
        while i + step <= min(hi, len(vals) - 1):
            a, b = vals[i], vals[i + step]
            if a is None or b is None:
                i += step
                continue
            for k in range(1, step):
                v = vals[i + k]
                if v is None:
                    continue
                total += 1
                lerp = a + (b - a) * k / step
                if abs(v - lerp) <= 0.051:
                    match += 1
            i += step
        if total and match / total > best[0]:
            best = (match / total, offset, total)
    return best


# A step is called interpolated only when nearly every in-between hour is the
# fill. Allowing 0.85 rather than 1.0 covers a stray value the API has clamped
# (negative precipitation, a humidity ceiling) without admitting native data,
# which does not get anywhere near this even over a calm day.
LERP_CONFIRM = 0.85
CANDIDATE_STEPS = (2, 3, 6, 12)


# A verdict of "interpolated" needs enough in-between hours to mean something.
# A 24 h window holds only 12 of them for step 2 and 4 for step 6, and smooth
# weather matches a 2-hourly fill by luck often enough that the first version
# of this called JMA GSM 2-hourly in two scattered windows and hourly either
# side -- which is not a step pattern any model has.
MIN_TESTED = 16


def window_step(vals, lo, hi):
    """The stored step this window is consistent with.

    Returns ``(step, match_rate, hours_tested)``. ``step`` is 1 for native
    hourly, ``None`` when the window holds no usable data at all -- that
    distinction is the point: an all-null window past a model's own range is
    not 'hourly', and reporting it as such is how the first version of this
    script concluded ICON global was hourly to 384 h when it in fact stops at
    168 h and the API nulls the rest.
    """
    present = sum(1 for v in vals[lo:min(hi, len(vals))] if v is not None)
    if present == 0:
        return None, None, 0
    if present < (hi - lo) // 2:
        return None, None, present
    for step in CANDIDATE_STEPS:
        rate, offset, n = lerp_match_rate(vals, lo, hi, step)
        if n >= MIN_TESTED and rate >= LERP_CONFIRM:
            return step, round(rate, 3), n
    return 1, None, present


def probe(model, api_model, days, session, init_time=None):
    times, vals = fetch_series(session, api_model, days)
    if not vals:
        return {'model': model, 'error': 'no series returned'}

    windows = []
    for lo in range(0, len(vals), WINDOW):
        hi = min(lo + WINDOW, len(vals))
        if hi - lo < WINDOW // 2:
            continue
        step, rate, n = window_step(vals, lo, hi)
        windows.append({'lead_from': lo, 'lead_to': hi - 1, 'step_hours': step,
                        'lerp_match': rate, 'hours_tested': n})
    served = [w for w in windows if w['step_hours'] is not None]

    # the first window that stops looking like native hourly output
    break_at = None
    for w in served:
        if w['step_hours'] > 1:
            break_at = w['lead_from']
            break

    tail_steps = sorted({w['step_hours'] for w in served
                         if break_at is not None and w['lead_from'] >= break_at
                         and w['step_hours'] > 1})

    non_null = [i for i, v in enumerate(vals) if v is not None]
    last_lead = non_null[-1] if non_null else None

    offset = None
    if init_time is not None and times:
        window_start = datetime.fromisoformat(times[0]).replace(tzinfo=timezone.utc)
        offset = int((window_start - init_time).total_seconds() // 3600)
    return {
        'model': model, 'api_model': api_model, 'slug': SLUGS.get(model),
        'leads_requested': len(vals), 'last_lead_served': last_lead,
        'nulls': len(vals) - len(non_null),
        'last_time': times[last_lead] if times and last_lead is not None else None,
        # The API's window starts at 00Z of the current day, not at the run, so
        # a window index is not a lead. The offset is the gap from the run's
        # init to that 00Z, which for an evening run is positive and for a run
        # later the same day is negative. Using the run's hour-of-day instead
        # was the first attempt and it is wrong in both sign and magnitude.
        #
        # The result is a LOWER BOUND on some run's maximum lead, not the
        # model's maximum lead. The API does not say which run each hour came
        # from, and at least one dataset here is spliced: `icon_global` returns
        # values identical to `icon_seamless` across the whole overlap, and
        # serves past where an 18Z ICON global run (120 h) can reach. Whichever
        # run a served hour came from, it was initialised no later than the
        # latest run, so the lead at that hour is at least this figure.
        'run_init': init_time.isoformat() if init_time is not None else None,
        'window_offset_hours': offset,
        'max_lead_lower_bound_h': (last_lead + offset
                                   if last_lead is not None and offset is not None
                                   else None),
        'native_hourly_to': break_at - 1 if break_at else last_lead,
        'coarsens_at_lead': break_at,
        'tail_step_hours': tail_steps,
        'windows': windows,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--days', type=int, default=16,
                    help='forecast_days to request; 16 reaches most long ranges')
    ap.add_argument('--models', nargs='*', help='subset of roster names')
    ap.add_argument('--json', help='write the full result here')
    ap.add_argument('--verbose', action='store_true', help='print every window')
    args = ap.parse_args()

    wanted = args.models or sorted(API_MODELS)

    # The run's hour of day, so an index into the API window can be turned into
    # a lead. Resolved from each model's published metadata, not assumed.
    run_inits = {}
    for model, res in om_run_meta.resolve_all(wanted).items():
        if res is not None and res.init_time is not None:
            run_inits[model] = res.init_time

    session = requests.Session()
    results = []
    for model in wanted:
        api_model = API_MODELS.get(model)
        if not api_model:
            print(f'{model:18s} no API model name known -- skipped')
            continue
        try:
            res = probe(model, api_model, args.days, session,
                        init_time=run_inits.get(model))
        except Exception as exc:  # noqa: BLE001
            res = {'model': model, 'error': str(exc)}
        results.append(res)

        if 'error' in res:
            print(f"{model:18s} ERROR {res['error']}")
        elif res['coarsens_at_lead'] is None:
            mx = res['max_lead_lower_bound_h']
            if mx is None:
                print(f"{model:18s} hourly to window hour "
                      f"{res['last_lead_served']}, run time unresolved")
            else:
                print(f"{model:18s} hourly throughout; max lead >= {mx}h "
                      f"(run {res['run_init'][:13]}Z, window hour "
                      f"{res['last_lead_served']} + {res['window_offset_hours']}h, "
                      f"{res['nulls']} nulls after)")
        else:
            steps = '/'.join(str(s) for s in res['tail_step_hours']) or '?'
            print(f"{model:18s} hourly to lead {res['native_hourly_to']}h, then "
                  f"{steps}-hourly to {res['last_lead_served']}h, "
                  f"then {res['nulls']} nulls")
        if args.verbose and 'windows' in res:
            for w in res['windows']:
                if w['step_hours'] is None:
                    print(f"    {w['lead_from']:4d}-{w['lead_to']:4d}h  "
                          f"no data ({w['hours_tested']} hours served)")
                    continue
                m = f"{w['lerp_match']:.2f}" if w['lerp_match'] is not None else '  -- '
                print(f"    {w['lead_from']:4d}-{w['lead_to']:4d}h  "
                      f"step {w['step_hours']}h  lerp match {m}  "
                      f"n={w['hours_tested']}")
        time.sleep(1.5)

    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2))
        print(f'\nwrote {args.json}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
