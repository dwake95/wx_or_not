#!/usr/bin/env python3
"""Stage 9: generate prospective picks on a schedule.

This is the piece the pipeline never had. Stages 1-8 collect, verify, score and
learn; stage 9 -- actually committing a pick BEFORE its outcome exists -- only
ever ran when something called the API by hand. As of 2026-12-16 that meant
selector_pick_log held 4 genuinely prospective rows against 6,690 replayed
ones, so every skill figure in the project was retrospective by construction.

Replay cannot substitute for this. A replayed pick never sees its observation,
but the RUN happens after the outcome exists, so nothing about its timing is
load-bearing. Only a row written before the valid hour is evidence that the
system was right in advance, and no amount of later computation can manufacture
one. That is why this runs hourly and why its first row has a timestamp worth
quoting.

Rows are tagged served_by='live'. Nothing else writes that tag.

What it enumerates: every (station, variable, lead bucket) with at least two
candidate models. Below two there is nothing to select BETWEEN -- a "pick" from
one candidate measures the candidate, not the selector, and logging it would
dilute every rate computed over this table.

Baselines ride along automatically: pick_log records always-GFS, the runner-up,
the recent-best model and the skill-weighted blend on every row, so the
comparison is available without a second pass.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from src.ml import pick_log, selector_service  # noqa: E402
from src.utils.database import get_db_connection  # noqa: E402

SERVED_BY = 'live'

# One representative lead per bucket, sitting inside it rather than on an edge.
# Bucket edges are <6, <12, <24, <48, <96, <168, <240, else -- see the SQL
# lead_bucket(). A lead on a boundary would land in whichever bucket the
# rounding favoured, which is how a "per bucket" claim quietly becomes a claim
# about seven buckets and two halves of an eighth.
BUCKET_LEADS = {1: 3, 2: 9, 3: 18, 4: 36, 5: 72, 6: 132, 7: 204, 8: 288}

MIN_CANDIDATES = 2


def stations_with_forward_coverage(limit: int | None) -> list[str]:
    """Stations holding forecasts for hours that have not happened yet."""
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '180s'")
            cur.execute("""
                SELECT point_id
                FROM forecast_station_points
                WHERE valid_time > now()
                  AND valid_time < now() + interval '14 days'
                GROUP BY point_id
                ORDER BY count(*) DESC
            """)
            rows = [r[0] for r in cur.fetchall()]
    return rows[:limit] if limit else rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--variables', default=None,
                    help='comma-separated; default is every variable with a '
                         'fitted selector')
    ap.add_argument('--stations', default=None, help='comma-separated')
    ap.add_argument('--max-stations', type=int, default=None)
    ap.add_argument('--buckets', default=None,
                    help='comma-separated lead buckets; default all 8')
    ap.add_argument('--dry-run', action='store_true',
                    help='select but do not log')
    a = ap.parse_args()

    variables = ([v.strip() for v in a.variables.split(',') if v.strip()]
                 if a.variables else selector_service.available_variables())
    if not variables:
        logger.error('no variable has a fitted selector; nothing to serve')
        return 1

    stations = ([s.strip() for s in a.stations.split(',') if s.strip()]
                if a.stations else stations_with_forward_coverage(a.max_stations))
    if not stations:
        logger.error('no station has forecasts for a future hour')
        return 1

    buckets = ([int(b) for b in a.buckets.split(',')] if a.buckets
               else sorted(BUCKET_LEADS))

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    logger.info(f'{len(variables)} variables x {len(stations)} stations x '
                f'{len(buckets)} lead buckets = '
                f'{len(variables)*len(stations)*len(buckets):,} selections, '
                f'tagged served_by={SERVED_BY!r}')

    logged = 0
    reasons: Counter = Counter()
    first_ts = None
    for variable in variables:
        v_logged = 0
        for station in stations:
            for b in buckets:
                vt = now + timedelta(hours=BUCKET_LEADS[b])
                try:
                    r = selector_service.select(variable, station, vt)
                except Exception as exc:                       # noqa: BLE001
                    reasons['exception'] += 1
                    logger.debug(f'{variable} {station} b{b}: {exc}')
                    continue
                status = r.get('status')
                if status != 'ok':
                    reasons[status or 'unknown'] += 1
                    continue
                # Below two candidates there is nothing to select between.
                if (r.get('n_candidates') or 0) < MIN_CANDIDATES:
                    reasons['single_candidate'] += 1
                    continue
                if a.dry_run:
                    reasons['dry_run_ok'] += 1
                    continue
                if pick_log.log_pick(r, served_by=SERVED_BY) is not None:
                    logged += 1
                    v_logged += 1
                    if first_ts is None:
                        first_ts = datetime.now(timezone.utc)
                else:
                    reasons['log_failed'] += 1
        logger.info(f'  {variable}: {v_logged:,} logged')

    logger.success(f'logged {logged:,} prospective picks'
                   + (f' (first at {first_ts.isoformat()})' if first_ts else ''))
    if reasons:
        logger.info('not logged: '
                    + ', '.join(f'{k}={v:,}' for k, v in reasons.most_common()))
    # A run that logs nothing is a failure, not a quiet success: the health
    # check watches the table, but a non-zero exit puts it in the cron mail too.
    return 0 if (logged or a.dry_run) else 1


if __name__ == '__main__':
    sys.exit(main())
