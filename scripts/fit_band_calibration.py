#!/usr/bin/env python3
"""Refit the band inflation factor on a trailing window, and store it.

Deploys the P1-7 remedy (docs/PREREG_P1_7.md, docs/P1_7_RESULTS.md) in the one
form the measurement supports: refitted, not constant.

The measurement that decides the design: the required factor drifted 1.04-1.44
across four consecutive days, and a single fixed 1.2433 delivered 85.5-93.2 pct
day to day. So a constant would trade a band that is too narrow for one that is
wrong in a different direction on half the days. The factor is therefore
refitted each day on a trailing window of SCORED picks, stored with its
provenance, and recorded on every pick it serves.

What this does NOT do: it does not claim the band is calibrated per day. The
honest claim remains a multi-day average, for the leads actually tested. A cell
with too few scored picks gets NO factor rather than a guessed one, and
selector_service serves such a band raw and flags it uncalibrated.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

from scripts.analysis.recalibrate_band import (  # noqa: E402
    LAMBDA_CEILING, LAMBDA_FLOOR, TARGET_COVERAGE, coverage, fit_lambda,
)
from src.utils.database import get_db_connection  # noqa: E402

WINDOW_DAYS = 7
MIN_CAL_PICKS = 200       # per cell, as registered
MIN_VARIABLE_PICKS = 200  # below this the variable gets no factor at all

SCORED_SQL = """
SELECT canon_variable, lead_bucket(lead_time_hours) AS lead_bucket,
       forecast_value, band_low_raw, band_high_raw, observed_value, valid_time,
       served_by
FROM selector_pick_log
WHERE scored_at IS NOT NULL
  AND observed_value IS NOT NULL
  AND forecast_value IS NOT NULL
  AND band_low_raw IS NOT NULL AND band_high_raw IS NOT NULL
  AND valid_time >= %(start)s AND valid_time < %(end)s
  AND (%(population)s = 'any' OR served_by LIKE %(like)s)
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--as-of', default=None, help='default today')
    ap.add_argument('--window-days', type=int, default=WINDOW_DAYS)
    ap.add_argument('--population', default='any',
                    choices=['any', 'live', 'replay'],
                    help="which picks to fit on. 'live' is the honest default "
                         "once enough live picks are scored; until then only "
                         "replay rows exist, and the release records which.")
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    as_of = date.fromisoformat(a.as_of) if a.as_of else date.today()
    end = as_of                      # exclusive; a factor dated D uses < D
    start = end - timedelta(days=a.window_days)
    like = {'any': '%', 'live': 'live%', 'replay': 'replay%'}[a.population]

    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute(SCORED_SQL, {'start': start, 'end': end,
                                 'population': a.population, 'like': like})
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]

        if not rows:
            logger.warning(f'no scored picks with a raw band in '
                           f'[{start}, {end}); nothing to fit. Bands will be '
                           f'served UNCALIBRATED until some are scored.')
            return 0

        logger.info(f'{len(rows):,} scored picks in [{start}, {end})')
        pops = sorted({r['served_by'].split('_')[0] for r in rows})

        # The fitter works on band_low/band_high; feed it the RAW band.
        for r in rows:
            r['band_low'], r['band_high'] = r['band_low_raw'], r['band_high_raw']

        by_var: dict = {}
        for r in rows:
            by_var.setdefault(r['canon_variable'], []).append(r)

        written = 0
        for var, vrows in sorted(by_var.items()):
            if len(vrows) < MIN_VARIABLE_PICKS:
                logger.warning(f'{var}: {len(vrows)} picks < {MIN_VARIABLE_PICKS}; '
                               f'NO factor written, band stays uncalibrated')
                continue
            pooled, pooled_ok = fit_lambda(vrows)
            _, pooled_cov, _, _ = coverage(vrows, pooled)
            logger.info(f'{var}: pooled lambda={pooled} '
                        f'(n={len(vrows):,}, window coverage {pooled_cov:.2f} pct)'
                        + ('  [HIT CEILING]' if not pooled_ok else ''))

            by_lb: dict = {}
            for r in vrows:
                by_lb.setdefault(r['lead_bucket'], []).append(r)

            for lb, lrows in sorted(by_lb.items()):
                if len(lrows) < MIN_CAL_PICKS:
                    lam, inherited, hit = pooled, True, (not pooled_ok)
                else:
                    lam, ok = fit_lambda(lrows)
                    inherited, hit = False, (not ok)
                _, cov, _, _ = coverage(lrows, lam)
                logger.info(f'    lead bucket {lb}: n={len(lrows):,} '
                            f'lambda={lam}'
                            + (' (inherited)' if inherited else '')
                            + f' window coverage {cov:.2f} pct'
                            + ('  [HIT CEILING]' if hit else ''))
                if a.dry_run:
                    continue
                cur.execute("""
                    INSERT INTO band_calibration
                      (canon_variable, lead_bucket, as_of_date, lambda, n_cal,
                       cal_coverage_pct, window_start, window_end, window_days,
                       source_population, hit_ceiling, inherited)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (canon_variable, lead_bucket, as_of_date)
                    DO UPDATE SET lambda = EXCLUDED.lambda,
                                  n_cal = EXCLUDED.n_cal,
                                  cal_coverage_pct = EXCLUDED.cal_coverage_pct,
                                  window_start = EXCLUDED.window_start,
                                  window_end = EXCLUDED.window_end,
                                  window_days = EXCLUDED.window_days,
                                  source_population = EXCLUDED.source_population,
                                  hit_ceiling = EXCLUDED.hit_ceiling,
                                  inherited = EXCLUDED.inherited,
                                  built_at = now()
                """, (var, lb, as_of, lam, len(lrows), round(cov, 3),
                      start, end, a.window_days, '+'.join(pops), hit, inherited))
                written += 1

        if a.dry_run:
            conn.rollback()
            logger.info('dry run: nothing written')
        else:
            conn.commit()
            logger.success(f'{written} (variable, lead bucket) factors written '
                           f'as_of {as_of}')
        cur.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
