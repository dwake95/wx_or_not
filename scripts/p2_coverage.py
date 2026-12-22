#!/usr/bin/env python3
"""P2-4: completeness against what each model publishes, not against itself.

Three outputs:

  output/p2/coverage_after.csv    same columns as coverage_before.csv
  output/p2/coverage_summary.csv  one line per model: expected, collected,
                                  out of domain, missing
  a FAIL/WARN/PASS verdict per model, for the pipeline health check

Why the denominator is not delivery
-----------------------------------
coverage_before.csv reports 100.00 for most models in most bands, because its
denominator was the set of cases the model delivered. Scoring a model against
its own delivery returns 100 pct by construction; it cannot do anything else.

Here the denominator is expected_cases() -- the P2-2 roster's cross product of
registry site x model x variable x published cycle x published lead, with sites
outside a model's domain marked out_of_domain and excluded rather than counted
as misses. A model can no longer score well by being present at a handful of
leads.

Old path and new path
---------------------
The spec asks for FAIL below 95 pct on the new path and WARN on the old, and
the distinction is real: a model still on the grid-lift path cannot reach 95 pct
however healthy it is, because the old collectors fetch a hand-picked slice of
leads (GFS fetched 6 of 209). Failing them would be failing them for the thing
P2-3 exists to fix. A model is on the new path here if it writes rows with an
extraction_method other than grid_lift, or if its runs are recorded in
om_run_state as exactly resolved.

Open-Meteo and the init_time change
-----------------------------------
Until 2026-12-22 the Open-Meteo collectors stamped init_time with the collection
hour, so their rows carry init_times that match no published cycle and will not
join to any expected case. Their measured coverage therefore starts near zero
and climbs as the corrected collector runs. That is the fix landing, not a
regression -- which is why those models stay on the WARN side until their
ledger shows exactly-resolved runs.
"""
import argparse
import csv
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from loguru import logger

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

OUT_DIR = Path(__file__).resolve().parent.parent / 'output' / 'p2'
FAIL_BELOW = 95.0

# A run is only counted once it has had time to become available.
#
# Without this the window penalises a model for runs that do not exist yet.
# Measured on the first real pass: GFS scored 0 of 206,910 and FAILed, because
# a window ending at 23Z contains the 18Z cycle, which GFS does not publish
# until about 21:40Z and which our collector fetches at 22:30Z. A completeness
# figure that counts not-yet-published runs as missing is measuring the clock,
# not the collection -- the same class of error as stamping init_time with the
# collection hour.
#
# The per-model lag comes from model_roster.run_lag_hours, which P2-3 measured
# from each Open-Meteo model's own published metadata. Grid models have no
# measured lag yet, so they fall back to the default, which is set above the
# slowest lag on the roster (JMA GSM at 9.6 h) with margin.
DEFAULT_RUN_LAG_HOURS = 12.0

BANDS = [('00-24', 0, 24), ('24-72', 25, 72), ('72-120', 73, 120),
         ('120+', 121, 10_000)]

# Which models are on the new path.
#
# Two ways to qualify, because the two halves of P2-3 land differently: a grid
# model qualifies by writing points it extracted itself, and an API model by
# having its run time resolved from the vendor rather than stamped at
# collection. Neither test is a list of names, so a model joins the new path by
# changing what it does.
# The two halves of this test take DIFFERENT time scopes, because they answer
# different questions.
#
#   * A grid model qualifies by extracting its own points, which is a property
#     of its collector and not of any window. Scoped to the window it answered
#     "none" for a 6-hour window, because GFS runs four times a day and the run
#     it had just collected was initialised before the window opened -- so the
#     one model actually on the new path was scored as if it were not, and
#     would have been let off with a WARN.
#   * An API model qualifies by having the runs IN THIS WINDOW resolved from
#     the vendor. That must stay window-scoped. A 7-day lookback put all eight
#     Open-Meteo models on the new path on the strength of today's corrected
#     runs, while the rows actually being measured were still stamped with the
#     collection hour -- which would have turned the fix landing into eight
#     FAILs for data collected before it.
NEW_PATH_LOOKBACK_DAYS = 7

NEW_PATH_SQL = """
SELECT DISTINCT model_name FROM (
    SELECT model_name FROM forecast_station_points
     WHERE init_time >= %(to)s - make_interval(days => %(lookback)s)
       AND extraction_method <> 'grid_lift'
    UNION
    SELECT model_name FROM om_run_state
     WHERE init_time >= %(from)s AND init_time < %(to)s AND exact
) q
"""

# One pass over the expected cases, left-joined to what was delivered.
#
# The identifier map is built first, as its own small CTE, and this is the
# second time the site join has had to be rewritten for the same reason.
#
#   * A plain join through sites.aliases multiplies the delivered side by each
#     site's alias count -- KSAN and SAN both resolve to KSAN -- which produced
#     coverage figures above 100 pct in the first pass of P2-0.
#   * Fixing that with `CROSS JOIN LATERAL (... WHERE s.site_id = c.point_id OR
#     c.point_id = ANY (s.aliases) LIMIT 1)` is correct but is a nested loop:
#     every delivered row rescans the sites table and its alias arrays. On
#     ~1.5M delivered rows that is the dominant cost of the whole query.
#
# Flattening (site_id, identifier) into one row per identifier gives a tiny
# relation the planner can hash, so the join is by equality on a scalar.
# DISTINCT ON keeps one owner per identifier, with the canonical site_id
# winning over any alias that collides with it -- so the multiplication cannot
# come back.
COVERAGE_SQL = """
WITH site_map AS (
    SELECT DISTINCT ON (ident) ident, site_id
    FROM (
        SELECT s.site_id, s.site_id AS ident, 0 AS rank FROM sites s
         WHERE s.active_to IS NULL
        UNION ALL
        SELECT s.site_id, a AS ident, 1 AS rank
          FROM sites s, unnest(s.aliases) AS a
         WHERE s.active_to IS NULL
    ) q
    ORDER BY ident, rank
),
lags AS (
    SELECT model_name,
           coalesce(run_lag_hours, %(default_lag)s) AS lag_hours
    FROM model_roster
),
exp AS (
    SELECT e.site_id, e.model_name, e.variable, e.init_time, e.lead_time_hours,
           e.case_status
    FROM expected_cases(%(from)s, %(to)s) e
    JOIN lags l USING (model_name)
    WHERE e.init_time + make_interval(mins => (l.lag_hours * 60)::int) <= now()
),
del AS (
    SELECT DISTINCT m.site_id, c.model_name, c.variable, c.init_time,
           c.lead_time_hours
    FROM forecast_station_points_canon c
    JOIN site_map m ON m.ident = c.point_id
    WHERE c.init_time >= %(from)s AND c.init_time < %(to)s
)
SELECT e.model_name,
       e.variable,
       CASE WHEN e.lead_time_hours <= 24  THEN '00-24'
            WHEN e.lead_time_hours <= 72  THEN '24-72'
            WHEN e.lead_time_hours <= 120 THEN '72-120'
            ELSE '120+' END AS lead_band,
       count(*) FILTER (WHERE e.case_status = 'expected') AS cases_in_band,
       count(*) FILTER (WHERE e.case_status = 'out_of_domain') AS out_of_domain,
       count(*) FILTER (WHERE e.case_status = 'expected'
                          AND d.site_id IS NOT NULL) AS present,
       count(DISTINCT e.site_id) FILTER (WHERE e.case_status = 'expected')
           AS sites_in_band,
       count(DISTINCT d.site_id) AS model_sites
FROM exp e
LEFT JOIN del d
       ON d.site_id = e.site_id AND d.model_name = e.model_name
      AND d.variable = e.variable AND d.init_time = e.init_time
      AND d.lead_time_hours = e.lead_time_hours
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3
"""

# The summary is written to a table as well as a CSV, because the hourly
# pipeline health check must not run this query itself: one pass over the
# expected cases takes ~3 minutes on this disk, and the health check has a
# 600 s statement timeout and 77 other checks to get through. So this runs on
# its own schedule and the health check reads the result, the same arrangement
# refresh_model_coverage.py already uses. The health check then also has to
# police this table's freshness, which it does.
SUMMARY_DDL = """
CREATE TABLE IF NOT EXISTS p2_coverage_summary (
    model_name    varchar(50) PRIMARY KEY,
    path          text        NOT NULL,
    window_from   timestamptz NOT NULL,
    window_to     timestamptz NOT NULL,
    expected      bigint      NOT NULL,
    collected     bigint      NOT NULL,
    out_of_domain bigint      NOT NULL,
    missing       bigint      NOT NULL,
    pct_present   numeric(6,2) NOT NULL,
    native_step_hours real,
    denominator_trusted boolean NOT NULL,
    verdict       text        NOT NULL,
    computed_at   timestamptz NOT NULL DEFAULT now()
)
"""

SUMMARY_UPSERT = """
INSERT INTO p2_coverage_summary
    (model_name, path, window_from, window_to, expected, collected,
     out_of_domain, missing, pct_present, native_step_hours,
     denominator_trusted, verdict, computed_at)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
ON CONFLICT (model_name) DO UPDATE SET
    path = EXCLUDED.path, window_from = EXCLUDED.window_from,
    window_to = EXCLUDED.window_to, expected = EXCLUDED.expected,
    collected = EXCLUDED.collected, out_of_domain = EXCLUDED.out_of_domain,
    missing = EXCLUDED.missing, pct_present = EXCLUDED.pct_present,
    native_step_hours = EXCLUDED.native_step_hours,
    denominator_trusted = EXCLUDED.denominator_trusted,
    verdict = EXCLUDED.verdict, computed_at = now()
"""

TRUST_SQL = """
SELECT r.model_name, r.spec_source, r.status, r.native_step_hours,
       r.init_time_exact,
       (r.spec_source IN ('vendor_doc')) AS denominator_trusted
FROM model_roster r
"""


def verdict_for(pct: float, path: str, denominator_trusted: bool) -> str:
    """PASS / FAIL / WARN / UNSCORED for one model.

    Pulled out of main() so the rule is testable without a database, because
    the rule is the whole point of the check and it has three edges that are
    easy to get backwards:

    * UNSCORED comes FIRST. P2-2's rule is that a denominator the vendor never
      stated is not a denominator, so a model whose published_* came from our
      own delivery gets no verdict at all -- not a pass. Checking the
      percentage first would hand a free PASS to exactly the models whose
      figures mean the least.
    * FAIL applies only on the new path. A model still on the grid-lift path
      cannot reach the floor however healthy it is, because the old collectors
      fetch a hand-picked slice of the published leads.
    * A model above the floor passes on either path. Being on the old path is
      not itself a finding.
    """
    if not denominator_trusted:
        return 'UNSCORED'
    if pct >= FAIL_BELOW:
        return 'PASS'
    return 'FAIL' if path == 'new' else 'WARN'


def lead_band(lead_hours: int) -> str:
    """The band a lead falls in, matching coverage_before.csv's bands."""
    if lead_hours <= 24:
        return '00-24'
    if lead_hours <= 72:
        return '24-72'
    if lead_hours <= 120:
        return '72-120'
    return '120+'


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--hours', type=int, default=24,
                    help='window ending now (default 24)')
    ap.add_argument('--out-dir', default=str(OUT_DIR))
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--default-lag', type=float, default=DEFAULT_RUN_LAG_HOURS,
                    help='availability lag for models with none measured')
    ap.add_argument('--no-write-db', action='store_true',
                    help='skip the p2_coverage_summary upsert')
    args = ap.parse_args()

    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    frm, to = now - timedelta(hours=args.hours), now

    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    params = {'from': frm, 'to': to,
              'lookback': NEW_PATH_LOOKBACK_DAYS,
              'default_lag': args.default_lag}
    with conn.cursor() as cur:
        cur.execute("SET statement_timeout = '30min'")
        cur.execute("SET TIME ZONE 'UTC'")
        cur.execute(NEW_PATH_SQL, params)
        new_path = {r[0] for r in cur.fetchall()}
        cur.execute(TRUST_SQL)
        trust = {r[0]: dict(spec_source=r[1], status=r[2],
                            native_step_hours=r[3], init_time_exact=r[4],
                            denominator_trusted=r[5])
                 for r in cur.fetchall()}
        logger.info(f'window {frm:%Y-%m-%d %HZ} .. {to:%Y-%m-%d %HZ}; '
                    f'new path: {sorted(new_path) or "none"}')
        cur.execute(COVERAGE_SQL, params)
        rows = cur.fetchall()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # coverage_after.csv -- the columns of coverage_before.csv, exactly.
    after = out_dir / 'coverage_after.csv'
    with after.open('w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['source', 'variable', 'lead_band', 'model_name', 'present',
                    'cases_in_band', 'pct_present', 'model_sites',
                    'sites_in_band'])
        for (model, variable, band, cases, _ood, present,
             sites_in_band, model_sites) in rows:
            pct = (100.0 * present / cases) if cases else 0.0
            w.writerow(['live', variable, band, model, present, cases,
                        f'{pct:.2f}', model_sites, sites_in_band])
    logger.success(f'wrote {after} ({len(rows)} rows)')

    # Per-model summary and verdict.
    per_model = {}
    for model, _variable, _band, cases, ood, present, _sib, _ms in rows:
        agg = per_model.setdefault(model, {'expected': 0, 'collected': 0,
                                           'out_of_domain': 0})
        agg['expected'] += cases
        agg['collected'] += present
        agg['out_of_domain'] += ood

    summary = out_dir / 'coverage_summary.csv'
    verdicts = []
    with summary.open('w', newline='') as fh:
        w = csv.writer(fh)
        w.writerow(['model_name', 'path', 'expected', 'collected',
                    'out_of_domain', 'missing', 'pct_present',
                    'native_step_hours', 'denominator_trusted', 'verdict'])
        for model in sorted(per_model):
            a = per_model[model]
            t = trust.get(model, {})
            missing = a['expected'] - a['collected']
            pct = (100.0 * a['collected'] / a['expected']) if a['expected'] else 0.0
            path = 'new' if model in new_path else 'old'
            trusted = bool(t.get('denominator_trusted'))
            verdict = verdict_for(pct, path, trusted)
            verdicts.append((model, path, pct, verdict))
            w.writerow([model, path, a['expected'], a['collected'],
                        a['out_of_domain'], missing, f'{pct:.2f}',
                        t.get('native_step_hours') or '', trusted, verdict])
    logger.success(f'wrote {summary}')

    if not args.quiet:
        for model, path, pct, verdict in verdicts:
            a = per_model[model]
            logger.info(
                f'{verdict:<8} {model:<18} {path:<3} '
                f'expected {a["expected"]:>9,} collected {a["collected"]:>9,} '
                f'out of domain {a["out_of_domain"]:>9,} '
                f'missing {a["expected"] - a["collected"]:>9,} '
                f'({pct:5.1f}%)')

    if not args.no_write_db:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '120s'")
            cur.execute(SUMMARY_DDL)
            for model, path, pct, verdict in verdicts:
                a = per_model[model]
                t = trust.get(model, {})
                cur.execute(SUMMARY_UPSERT, (
                    model, path, frm, to, a['expected'], a['collected'],
                    a['out_of_domain'], a['expected'] - a['collected'],
                    round(pct, 2), t.get('native_step_hours'),
                    bool(t.get('denominator_trusted')), verdict))
            conn.commit()
        logger.success(f'wrote p2_coverage_summary ({len(verdicts)} models)')
    conn.close()

    failed = [m for m, _p, _pct, v in verdicts if v == 'FAIL']
    if failed:
        logger.error(f'FAIL: {failed}')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
