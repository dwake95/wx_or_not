#!/usr/bin/env python3
"""
Serve picks for target hours that have already passed, so the scoring loop can
be exercised and measured now rather than after weeks of accumulation.

WHAT THIS IS NOT. These rows are not prospective evidence and must never be
reported as such. The pick itself never sees the observation -- select() reads
only forecasts and error statistics dated at or before the decision -- but the
run happens after the outcome exists, so nothing about the timing is
load-bearing. They are an out-of-sample test in time (targets here postdate the
2026-09-01 training holdout) and a test of the machinery; they are not a record
of advice anyone acted on.

That distinction is kept in the data, not just in this docstring: rows are
written with served_by='replay', so every report can separate them from the
'api' and 'decision_engine' rows that genuinely were committed before their
outcomes. Mixing the two would quietly convert a retrospective number into a
claim of prospective skill, which is the exact error selector_pick_log exists
to prevent.

Usage:
    replay_picks.py --variable wind_speed_10m --hours-back 72
    replay_picks.py --variable wind_speed_10m --hours-back 72 --stations KSEA,KORD
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from src.ml import pick_log, selector_service  # noqa: E402
from src.utils.database import get_db_connection  # noqa: E402

# Each run tags its rows with its own lead cap, so two replays at different
# leads never pool into one aggregate. Any value starting 'replay' is excluded
# from prospective reporting; the lead is part of the label because a replay's
# lead cap is the single thing that decides which question it answered.
def served_by_tag(lead_hours: int) -> str:
    return f'replay_lead{lead_hours}h' if lead_hours else 'replay_uncapped'


def stations_with_coverage(variable: str, hours_back: int, limit: int) -> list[str]:
    """
    Stations that actually have forecasts for the window, busiest first.

    Picking stations by forecast coverage rather than at random keeps the
    replay from spending its time on stations where select() can only refuse.
    """
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SET LOCAL statement_timeout = '180s';
            """)
            cur.execute("""
                SELECT point_id
                FROM forecast_station_points
                WHERE variable IN (%(variable)s, 'u_wind_10m')
                  AND valid_time >= now() - (%(hours)s * interval '1 hour')
                  AND valid_time <  now()
                GROUP BY point_id
                ORDER BY count(*) DESC
                LIMIT %(limit)s
            """, {'variable': variable, 'hours': hours_back, 'limit': limit})
            return [r[0] for r in cur.fetchall()]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--variable', default='wind_speed_10m')
    ap.add_argument('--hours-back', type=int, default=72,
                    help='how far back to replay target hours')
    ap.add_argument('--min-age-hours', type=int, default=2,
                    help='skip targets newer than this; their observation may '
                         'not have landed yet')
    ap.add_argument('--stations', default=None,
                    help='comma-separated; default is the best-covered ones')
    ap.add_argument('--max-stations', type=int, default=12)
    ap.add_argument('--lead-hours', type=int, default=24,
                    help='cap each decision to model runs issued at least this '
                         'long before the target, so the replay measures the '
                         'lead it is asked about. Without it a past target '
                         'takes the freshest init, which sits almost on top of '
                         'it -- the first run of this script averaged a 2.7 '
                         'hour lead and said nothing about the 6-240 hour '
                         'range the system is claimed over. 0 disables.')
    a = ap.parse_args()

    if a.stations:
        stations = [s.strip() for s in a.stations.split(',') if s.strip()]
    else:
        stations = stations_with_coverage(a.variable, a.hours_back, a.max_stations)
    if not stations:
        logger.error("no station has coverage in that window")
        return 1

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    targets = [now - timedelta(hours=h)
               for h in range(a.min_age_hours, a.hours_back + 1)]

    logger.info(f"replaying {a.variable} over {len(stations)} stations "
                f"x {len(targets)} target hours = "
                f"{len(stations) * len(targets):,} selections "
                f"at a {a.lead_hours}h lead cap"
                if a.lead_hours else
                f"replaying {a.variable} with NO lead cap")
    logger.info(f"stations: {', '.join(stations)}")

    tag = served_by_tag(a.lead_hours)
    logger.info(f"rows will be tagged served_by='{tag}'")
    logged = refused = failed = 0
    for station in stations:
        s_logged = 0
        for vt in targets:
            as_of = (vt - timedelta(hours=a.lead_hours)
                     if a.lead_hours else None)
            try:
                r = selector_service.select(a.variable, station, vt,
                                            as_of_time=as_of)
            except Exception as e:
                failed += 1
                logger.warning(f"{station}@{vt}: {e}")
                continue
            if r.get('status') != 'ok':
                refused += 1
                continue
            if pick_log.log_pick(r, served_by=tag) is not None:
                logged += 1
                s_logged += 1
            else:
                failed += 1
        logger.info(f"  {station}: {s_logged:,} logged")

    logger.success(f"logged {logged:,}, refused {refused:,}, failed {failed:,}")
    logger.info(f"these rows are served_by='{tag}' and are NOT prospective; "
                f"run score_picks.py to score them")
    return 0


if __name__ == '__main__':
    sys.exit(main())
