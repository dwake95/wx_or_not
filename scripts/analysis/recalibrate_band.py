#!/usr/bin/env python3
"""P1-7: recalibrate the verified error band by split-conformal inflation.

Method fixed in advance -- docs/PREREG_P1_7.md, written 2026-12-15 before any
of this was run. Read that file before changing anything here: the value of the
reported coverage rests on the parameters not having been chosen after seeing
the coverage they produce.

Deviations from the registration are printed as DEVIATION lines and must be
written up. They are not silently absorbed.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

from src.utils.database import get_db_connection  # noqa: E402

# --- registered parameters, do not tune -------------------------------------
CAL_FRACTION = 0.60          # earliest 60 pct by valid_time
TARGET_COVERAGE = 0.90
LAMBDA_FLOOR = 1.0
LAMBDA_CEILING = 3.0
MIN_CAL_PICKS = 200          # per cell, else inherit the variable's pooled factor
SUCCESS_BAND = (0.88, 0.92)  # test-window coverage counted as success
# ----------------------------------------------------------------------------

PICKS_SQL = """
SELECT p.id, p.canon_variable, p.station_id, p.valid_time,
       p.lead_time_hours, lead_bucket(p.lead_time_hours) AS lead_bucket,
       p.recommended_model, p.bias_scope, p.stats_as_of,
       p.forecast_value, p.band_low, p.band_high, p.observed_value
FROM selector_pick_log p
WHERE p.served_by LIKE %s
  AND p.scored_at IS NOT NULL
  AND p.band_low IS NOT NULL AND p.band_high IS NOT NULL
  AND p.observed_value IS NOT NULL
  AND p.forecast_value IS NOT NULL
ORDER BY p.valid_time, p.id
"""


def covered(obs, lo, hi) -> bool:
    return lo <= obs <= hi


def inflate(f, lo, hi, lam):
    """Scale both half-widths by lam, keeping the band centred on the RAW
    forecast. The quantiles are of uncorrected error, so re-centring on the
    bias-corrected value would subtract the bias twice -- see the prereg."""
    half_low = f - lo
    half_high = hi - f
    return f - lam * half_low, f + lam * half_high


def coverage(rows, lam=1.0) -> tuple:
    if not rows:
        return 0, 0.0, 0.0, 0.0
    n = len(rows)
    inside = below = above = 0
    for r in rows:
        lo, hi = inflate(r['forecast_value'], r['band_low'], r['band_high'], lam)
        o = r['observed_value']
        if o < lo:
            below += 1
        elif o > hi:
            above += 1
        else:
            inside += 1
    return n, 100.0 * inside / n, 100.0 * below / n, 100.0 * above / n


def fit_lambda(cal_rows) -> tuple:
    """Smallest lambda in [floor, ceiling] whose inflated band covers >= 90 pct
    of the calibration rows. Bisection on a monotone function: coverage is
    non-decreasing in lambda because every band only grows.
    """
    if coverage(cal_rows, LAMBDA_FLOOR)[1] >= TARGET_COVERAGE * 100:
        return LAMBDA_FLOOR, True
    if coverage(cal_rows, LAMBDA_CEILING)[1] < TARGET_COVERAGE * 100:
        # Hitting the ceiling is itself the finding: the quantiles are not
        # fixable by scaling. Registered as such.
        return LAMBDA_CEILING, False
    lo, hi = LAMBDA_FLOOR, LAMBDA_CEILING
    for _ in range(40):
        mid = (lo + hi) / 2
        if coverage(cal_rows, mid)[1] >= TARGET_COVERAGE * 100:
            hi = mid
        else:
            lo = mid
    return round(hi, 4), True


def stability_report(rows, result) -> None:
    """EXPLORATORY. Not in the pre-registration; reported separately and never
    folded into the registered pass/fail.

    Asks the question the registered test cannot: the registered split checks
    that ONE lambda, fitted before the test window, covers 90 pct ACROSS that
    window. It does not check that the same lambda holds on each day inside it.
    If the required lambda drifts, the band is a multi-day average guarantee
    and not a per-day one, and a proposal must say which it is quoting.
    """
    from collections import defaultdict
    logger.warning('EXPLORATORY (not registered in PREREG_P1_7.md):')
    by_day: dict = defaultdict(list)
    for r in rows:
        by_day[r['valid_time'].date()].append(r)

    per_day = {}
    for d in sorted(by_day):
        rs = by_day[d]
        n, c0, _, _ = coverage(rs, 1.0)
        entry = {'n': n, 'coverage_at_1': round(c0, 2)}
        if n >= MIN_CAL_PICKS:
            lam, _ = fit_lambda(rs)
            entry['lambda_refit_same_day'] = lam
        per_day[str(d)] = entry
        logger.warning(f'  {d}: n={n:,} coverage@1.0={c0:.2f} '
                       + (f"lambda_refit={entry.get('lambda_refit_same_day')}"
                          if 'lambda_refit_same_day' in entry else '(n<200)'))

    # Apply each variable's registered lambda day by day.
    for var, vout in result['variables'].items():
        lam = vout.get('pooled_lambda')
        if lam is None:
            continue
        for d in sorted(by_day):
            rs = [r for r in by_day[d] if r['canon_variable'] == var]
            if not rs:
                continue
            n, c, b, ab = coverage(rs, lam)
            per_day[str(d)].setdefault('registered_lambda_applied', {})[var] = {
                'n': n, 'coverage': round(c, 2),
                'below': round(b, 2), 'above': round(ab, 2)}
            logger.warning(f'  lambda={lam} on {d}: {c:.2f} pct '
                           f'(below {b:.2f}, above {ab:.2f})')

    # Reversed split: fit on the LATEST 40 pct, test on the earliest 60 pct.
    ordered = sorted(rows, key=lambda r: (r['valid_time'], r['id']))
    cut = int(len(ordered) * CAL_FRACTION)
    rev_lam, _ = fit_lambda(ordered[cut:])
    _, rev_before, _, _ = coverage(ordered[:cut], 1.0)
    _, rev_after, _, _ = coverage(ordered[:cut], rev_lam)
    logger.warning(f'  reversed split: lambda={rev_lam} fitted on latest 40 pct '
                   f'-> earliest 60 pct covers {rev_after:.2f} pct '
                   f'(was {rev_before:.2f})')

    result['exploratory_stability'] = {
        'note': 'NOT pre-registered. Reported separately; never folded into the '
                'registered pass/fail.',
        'per_day': per_day,
        'reversed_split': {'lambda': rev_lam,
                           'coverage_before': round(rev_before, 2),
                           'coverage_after': round(rev_after, 2)},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--served-by', default='replay%',
                    help='LIKE pattern for the pick population')
    ap.add_argument('--out', default=str(_ROOT / 'output' / 'p1_7_band_calibration.json'))
    ap.add_argument('--stability', action='store_true',
                    help='EXPLORATORY, not registered: refit lambda per day and '
                         'per reversed split, to show whether one scalar is '
                         'stable in time. Printed under an EXPLORATORY heading '
                         'and kept out of the registered result.')
    a = ap.parse_args()

    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute(PICKS_SQL, (a.served_by,))
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        cur.close()

    if not rows:
        logger.error('no scored picks with a band; nothing to calibrate')
        return 1
    logger.info(f'{len(rows):,} scored picks with a band, '
                f'{rows[0]["valid_time"]:%Y-%m-%d} to {rows[-1]["valid_time"]:%Y-%m-%d}')

    result = {'generated_at': datetime.now(timezone.utc).isoformat(),
              'prereg': 'docs/PREREG_P1_7.md',
              'population': {'served_by_like': a.served_by, 'n': len(rows)},
              'parameters': {'cal_fraction': CAL_FRACTION,
                             'target_coverage': TARGET_COVERAGE,
                             'lambda_floor': LAMBDA_FLOOR,
                             'lambda_ceiling': LAMBDA_CEILING,
                             'min_cal_picks': MIN_CAL_PICKS,
                             'success_band': SUCCESS_BAND},
              'variables': {}, 'deviations': []}

    by_var: dict = {}
    for r in rows:
        by_var.setdefault(r['canon_variable'], []).append(r)

    for var, vrows in sorted(by_var.items()):
        # Split by time, not at random: a random split leaks the test period's
        # own weather into the calibration window.
        vrows.sort(key=lambda r: (r['valid_time'], r['id']))
        cut = int(len(vrows) * CAL_FRACTION)
        cal, test = vrows[:cut], vrows[cut:]
        boundary = test[0]['valid_time'] if test else None
        # No pick may appear in both. Ties on valid_time at the boundary are
        # pushed wholly into test, so the windows stay disjoint in TIME too --
        # otherwise two picks for the same hour straddle the split.
        if boundary is not None:
            cal = [r for r in cal if r['valid_time'] < boundary]

        vout = {'n': len(vrows), 'n_cal': len(cal), 'n_test': len(test),
                'cal_end': str(cal[-1]['valid_time']) if cal else None,
                'test_start': str(boundary), 'cells': {}}

        if len(cal) < MIN_CAL_PICKS:
            vout['status'] = 'uncalibrated'
            vout['note'] = (f'{len(cal)} calibration picks is below the registered '
                            f'minimum of {MIN_CAL_PICKS}; no inflation applied. '
                            f'This band must not be quoted.')
            result['variables'][var] = vout
            logger.warning(f'{var}: UNCALIBRATED ({len(cal)} cal picks)')
            continue

        pooled_lambda, pooled_ok = fit_lambda(cal)
        vout['pooled_lambda'] = pooled_lambda
        vout['pooled_hit_ceiling'] = not pooled_ok

        n0, c0, b0, a0 = coverage(test, 1.0)
        n1, c1, b1, a1 = coverage(test, pooled_lambda)
        vout['test_pooled'] = {'n': n1, 'coverage_before': round(c0, 2),
                               'coverage_after': round(c1, 2),
                               'below_after': round(b1, 2), 'above_after': round(a1, 2)}

        # Per (variable, lead bucket), with the registered fallback.
        cal_by_lb: dict = {}
        test_by_lb: dict = {}
        for r in cal:
            cal_by_lb.setdefault(r['lead_bucket'], []).append(r)
        for r in test:
            test_by_lb.setdefault(r['lead_bucket'], []).append(r)

        for lb in sorted(set(cal_by_lb) | set(test_by_lb)):
            c_rows = cal_by_lb.get(lb, [])
            t_rows = test_by_lb.get(lb, [])
            if len(c_rows) < MIN_CAL_PICKS:
                lam, src, hit = pooled_lambda, 'inherited_variable_pooled', False
            else:
                lam, ok = fit_lambda(c_rows)
                src, hit = 'fitted', (not ok)
            tn, tc, tb, ta = coverage(t_rows, lam)
            _, tc0, _, _ = coverage(t_rows, 1.0)
            vout['cells'][str(lb)] = {
                'n_cal': len(c_rows), 'n_test': tn, 'lambda': lam,
                'lambda_source': src, 'hit_ceiling': hit,
                'test_coverage_before': round(tc0, 2),
                'test_coverage_after': round(tc, 2),
                'test_below_after': round(tb, 2), 'test_above_after': round(ta, 2),
                'success': bool(tn and SUCCESS_BAND[0] <= tc / 100 <= SUCCESS_BAND[1]),
            }

        ok = SUCCESS_BAND[0] <= c1 / 100 <= SUCCESS_BAND[1]
        vout['status'] = 'calibrated' if ok else 'calibration_failed'
        result['variables'][var] = vout

        logger.info(f'{var}: lambda={pooled_lambda} '
                    f'(cal n={len(cal)}, test n={n1}) '
                    f'test coverage {c0:.2f} -> {c1:.2f} pct '
                    f'[{"PASS" if ok else "FAIL"}]')
        for lb, c in vout['cells'].items():
            logger.info(f'    lead bucket {lb}: n_test={c["n_test"]:,} '
                        f'lambda={c["lambda"]} ({c["lambda_source"]}) '
                        f'{c["test_coverage_before"]:.2f} -> '
                        f'{c["test_coverage_after"]:.2f} pct')

    if a.stability:
        stability_report(rows, result)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.success(f'written to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
