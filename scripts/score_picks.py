#!/usr/bin/env python3
"""
Score picks that selector_pick_log recorded, once their valid_time has passed.

This closes the loop the system has been missing. Every skill number quoted so
far comes from replaying history with a model fitted on that same history. The
rows this touches were committed to before the outcome existed, and carry the
always-GFS counterfactual beside them, so what comes out is a prospective
comparison rather than a retrospective one.

Observations are folded onto canonical variable names and snapped to the
nearest model hour by exactly the expression verify_live.py uses -- METAR lands
at :51-:56, so 23:53 belongs to valid hour 00:00, and where a station reports
twice in an hour the report closest to the hour wins. The snapping is copied
rather than reinvented so a prospective MAE is comparable with the retrospective
one; two different tolerances would make the two numbers quietly incommensurable.

Three errors are recorded per pick, which is what makes the result readable:

    pick_abs_error      the bias-corrected pick -- what was actually served
    raw_abs_error       the same model uncorrected -- isolates the correction
    baseline_abs_error  always-GFS, corrected the same way -- isolates the choice

A pick whose baseline did not cover the case keeps a NULL baseline_abs_error
rather than a substituted one, so the matched population stays visible.

Usage:
    score_picks.py                 # score everything unscored and past due
    score_picks.py --min-age-hours 2
    score_picks.py --report
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

# A pick is scorable once its valid_time has passed AND the observation has had
# time to land. METAR reports for hour H arrive within H+1, so an hour of grace
# avoids marking a pick unscorable when its truth is merely still in flight.
# Such a pick is left alone rather than written off, so a later run picks it up.
DEFAULT_MIN_AGE_HOURS = 1

SCORE_SQL = """
WITH due AS (
    SELECT id, canon_variable, station_id, valid_time,
           corrected_value, forecast_value, baseline_value, band_low, band_high
    FROM selector_pick_log
    WHERE scored_at IS NULL
      AND valid_time < now() - (%(min_age_hours)s * interval '1 hour')
),
obs AS (
    SELECT station_id, canon_variable, valid_time, obs_time, value
    FROM (
        SELECT o.station_id, m.canon_variable,
               date_trunc('hour', o.obs_time + interval '30 minutes') AS valid_time,
               o.obs_time, o.value,
               row_number() OVER (
                   PARTITION BY o.station_id, m.canon_variable,
                                date_trunc('hour', o.obs_time + interval '30 minutes')
                   ORDER BY abs(extract(epoch FROM o.obs_time
                            - date_trunc('hour', o.obs_time + interval '30 minutes')))
               ) AS rn
        FROM observations_canon o
        JOIN lattice_obs_map m ON m.obs_variable = o.variable
        -- Bounded by the window the due picks actually span, so this never
        -- scans the whole observation history to score a handful of rows.
        WHERE o.obs_time >= (SELECT min(valid_time) - interval '1 hour' FROM due)
          AND o.obs_time <  (SELECT max(valid_time) + interval '1 hour' FROM due)
    ) z
    WHERE rn = 1
)
UPDATE selector_pick_log p
   SET scored_at          = now(),
       obs_time           = o.obs_time,
       observed_value     = o.value,
       pick_abs_error     = abs(d.corrected_value - o.value),
       raw_abs_error      = abs(d.forecast_value  - o.value),
       baseline_abs_error = CASE WHEN d.baseline_value IS NOT NULL
                                 THEN abs(d.baseline_value - o.value) END,
       -- NULL, not false, when there was no band to land inside. "the truth
       -- missed the band" and "there was no band" are different findings.
       in_band            = CASE WHEN d.band_low IS NOT NULL
                                  AND d.band_high IS NOT NULL
                                 THEN o.value BETWEEN d.band_low AND d.band_high
                            END,
       score_status       = 'scored'
  FROM due d
  JOIN obs o
    ON o.station_id     = d.station_id
   AND o.canon_variable = d.canon_variable
   AND o.valid_time     = d.valid_time
 WHERE p.id = d.id
"""

# A pick old enough that its observation is never going to arrive. Marked so it
# stops being retried every run, with the reason kept: an unobserved target is
# a gap in the observation feed, not a bad pick, and the two must stay
# distinguishable in the table.
ABANDON_SQL = """
UPDATE selector_pick_log
   SET scored_at = now(), score_status = 'no_observation'
 WHERE scored_at IS NULL
   AND valid_time < now() - interval '%s hours'
"""

REPORT_SQL = """
SELECT canon_variable, n_scored, n_matched,
       pick_mae, pick_mae_uncorrected, pick_mae_matched, baseline_mae,
       predicted_mae, pct_inside_band, first_target, last_target
FROM selector_pick_skill ORDER BY canon_variable
"""


def score(min_age_hours: int, abandon_after_hours: int) -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM selector_pick_log WHERE scored_at IS NULL")
            pending = cur.fetchone()[0]

            cur.execute(SCORE_SQL, {'min_age_hours': min_age_hours})
            scored = cur.rowcount
            conn.commit()

            cur.execute(ABANDON_SQL % abandon_after_hours)
            abandoned = cur.rowcount
            conn.commit()

    logger.info(f"pending {pending:,} -> scored {scored:,}, "
                f"abandoned {abandoned:,} past {abandon_after_hours}h "
                f"with no observation")


def report() -> None:
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT count(*) FILTER (WHERE scored_at IS NULL),
                       count(*) FILTER (WHERE score_status = 'scored'),
                       count(*) FILTER (WHERE score_status = 'no_observation'),
                       min(served_at), max(served_at)
                FROM selector_pick_log
            """)
            pending, scored, unobs, first, last = cur.fetchone()
            logger.info(f"selector_pick_log: {scored:,} scored, {pending:,} pending, "
                        f"{unobs:,} unobserved; served {first} .. {last}")

            cur.execute(REPORT_SQL)
            rows = cur.fetchall()

    if not rows:
        logger.warning("nothing scored yet; a pick is only scorable once its "
                       "valid_time has passed and its observation has landed")
        return

    for (var, n, n_m, mae, mae_raw, mae_matched, base, pred, pct, t0, t1) in rows:
        logger.info(f"[{var}]  {n:,} scored, targets {t0} .. {t1}")
        logger.info(f"    served (bias corrected)  MAE {mae}")
        logger.info(f"    same model uncorrected   MAE {mae_raw}")
        if base is not None and n_m:
            # Both means are printed on the matched population, and the
            # population is named. Quoting a gain between an all-cases figure
            # and a matched one is how a selector gets credited with skill it
            # does not have.
            logger.info(f"    selector (matched)       MAE {mae_matched}  "
                        f"(the {n_m:,} cases always-GFS also covered)")
            logger.info(f"    always-GFS               MAE {base}  "
                        f"(matched on {n_m:,}, {100.0*n_m/n:.1f}% of scored)")
            if mae_matched and base:
                gain = float(base) - float(mae_matched)
                logger.info(f"    => prospective gain {gain:+.4f} MAE "
                            f"({100.0*gain/float(base):+.2f}%) on the matched cases")
        else:
            logger.warning(f"    always-GFS covered 0 of {n:,} scored picks; "
                           f"no baseline comparison is possible yet")
        logger.info(f"    predicted MAE {pred} vs delivered {mae} "
                    f"(calibration of the ranker itself)")
        if pct is not None:
            logger.info(f"    truth inside the verified band: {pct}% "
                        f"(a calibrated q05-q95 band should hold ~90%)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--min-age-hours', type=int, default=DEFAULT_MIN_AGE_HOURS,
                    help='grace period after valid_time before scoring '
                         f'(default {DEFAULT_MIN_AGE_HOURS})')
    ap.add_argument('--abandon-after-hours', type=int, default=72,
                    help='mark unscorable after this long with no observation')
    ap.add_argument('--report', action='store_true',
                    help='print prospective skill and exit')
    a = ap.parse_args()

    if a.report:
        report()
        return 0

    score(a.min_age_hours, a.abandon_after_hours)
    report()
    return 0


if __name__ == '__main__':
    sys.exit(main())
