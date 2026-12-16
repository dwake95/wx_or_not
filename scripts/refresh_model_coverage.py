#!/usr/bin/env python3
"""Measure each model's station-hour coverage and store it.

Serving reads the stored table to name the best-covered baseline on every
pick. The health check measures coverage live from the same SQL, so the alarm
and the claim can never disagree about what coverage means.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

from src.utils.coverage import measure_coverage, store_coverage  # noqa: E402
from src.utils.database import get_db_connection  # noqa: E402

VARIABLES = ['temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
             'wind_speed_10m', 'wind_gust_10m', 'cloud_cover']


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=3)
    ap.add_argument('--variables', default=None)
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    variables = ([v.strip() for v in a.variables.split(',')] if a.variables
                 else VARIABLES)
    with get_db_connection() as conn:
        cur = conn.cursor()
        for variable in variables:
            cov = measure_coverage(cur, variable, a.days)
            if not cov:
                logger.warning(f'{variable}: no coverage measured')
                continue
            ranked = sorted(cov.items(), key=lambda kv: -kv[1]['share'])
            top = ranked[0]
            logger.info(f'{variable}: best covered = {top[0]} '
                        f'({100*top[1]["share"]:.1f} pct of '
                        f'{top[1]["possible"]:,} live station-hours); '
                        f'{len(ranked)} models measured')
            for m, s in ranked:
                logger.debug(f'    {m:<20} {100*s["share"]:5.1f} pct')
            if not a.dry_run:
                store_coverage(cur, cov, variable, a.days)
        if a.dry_run:
            conn.rollback()
            logger.info('dry run: nothing written')
        else:
            conn.commit()
            logger.success('coverage stored')
        cur.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
