#!/usr/bin/env python3
"""
Build the stage-6 training feature store from the comparison lattice.

This is set-based on purpose. The pipeline it replaces looped in Python and
issued roughly ten queries per training sample; against 37.8 M lattice cases
that is 380 M round trips, which is why it had only ever been run on a few
hours of data. Everything here happens inside Postgres, a month at a time.

The one feature that must not be computed casually is rolling model skill.
"How good has this model been lately" is the strongest signal available and
the easiest to leak: the decision is made at valid_time - lead_time_hours, so
the window has to end before that instant, not before valid_time. Windows are
therefore materialised per as-of date in lattice_model_rolling and joined by
equality, so a leak would have to be written deliberately.

Usage
-----
  build_feature_store.py --daily              # error aggregates by obs day
  build_feature_store.py --rolling            # point-in-time windows
  build_feature_store.py --build temperature_2m
  build_feature_store.py --build all
  build_feature_store.py --report
"""
import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from loguru import logger

from src.utils.database import get_db_connection

VARIABLES = [
    'temperature_2m',
    'dewpoint_2m',
    'relative_humidity_2m',
    'wind_speed_10m',
    'wind_gust_10m',
    'cloud_cover',
]

# Observations arrive and get matched with a lag. A rolling window that ended
# at the decision instant itself would assume verification is instantaneous, so
# every window stops at the end of the previous day instead. One day is
# comfortably more than the real METAR lag and costs almost no signal.
OBS_LAG_DAYS = 1


# The aggregation scans every score row in the lattice (~114 M). The server's
# default statement_timeout is 5 min, which is right for the collectors and
# wrong for a batch build, so this job raises it for its own session only --
# never globally, where it would let a stuck collector query pin a lock all day.
BATCH_STATEMENT_TIMEOUT = '45min'


def _batch_session(cur) -> None:
    cur.execute("SET statement_timeout = %s", (BATCH_STATEMENT_TIMEOUT,))
    # Hash aggregates over 114 M rows spill to disk at the default work_mem.
    cur.execute("SET work_mem = '256MB'")
    # The server is configured with random_page_cost = 1.1, which is an SSD
    # setting; the tablespace is a 7200 RPM disk measuring ~160 ms read waits
    # under load. At 1.1 the planner prices a scattered heap fetch at almost
    # the cost of a sequential one, and so chose an Index Scan over
    # lattice_cases_valid -- about a million random fetches per month, since
    # valid_time correlates only -0.21 with physical order -- where a Bitmap
    # Heap Scan reads the same rows in page order at 75 MB/s. 4 is the
    # documented default for spinning media and flips that choice back.
    # Session-scoped on purpose: raising it globally would re-plan every
    # collector query too, and they are not what was measured here.
    cur.execute("SET random_page_cost = 4")


def build_daily(conn) -> int:
    """Per-model error aggregates by observed day. Sums, not means: a rolling
    window is then a sum over days, which means are not.

    Done one variable at a time. Aggregating all 114 M score rows in a single
    statement is what the 5-minute timeout killed, and per-variable batches
    also mean a failure costs one variable instead of the whole build.
    """
    logger.info("Building lattice_model_daily (per-model error sums by obs day)")
    total = 0
    with conn.cursor() as cur:
        _batch_session(cur)
        cur.execute("TRUNCATE lattice_model_daily")
        cur.execute("SELECT DISTINCT canon_variable FROM lattice_cases ORDER BY 1")
        variables = [r[0] for r in cur.fetchall()]

        for variable in variables:
            cur.execute("""
                INSERT INTO lattice_model_daily
                    (canonical_model, canon_variable, lead_bucket, obs_date,
                     n, sum_abs_error, sum_sq_error, sum_error)
                SELECT
                    COALESCE(mi.canonical_model, s.model_name),
                    c.canon_variable,
                    lead_bucket(c.lead_time_hours),
                    (c.valid_time AT TIME ZONE 'UTC')::date,
                    count(*),
                    sum(s.absolute_error),
                    sum(s.squared_error),
                    sum(s.error)
                FROM lattice_cases c
                JOIN lattice_scores s USING (case_id)
                LEFT JOIN model_identity mi ON mi.model_name = s.model_name
                WHERE c.canon_variable = %s
                  AND s.absolute_error IS NOT NULL
                GROUP BY 1,2,3,4
                ON CONFLICT (canonical_model, canon_variable, lead_bucket, obs_date)
                DO NOTHING
            """, (variable,))
            logger.info(f"  {variable}: {cur.rowcount:,} day-rows")
            total += cur.rowcount
            conn.commit()
    logger.success(f"lattice_model_daily: {total:,} rows")
    return total


def build_rolling(conn) -> int:
    """Point-in-time rolling windows, one row per as-of date.

    Built on a generated date spine rather than only the days a model
    produced, so a model that went quiet still has a window on the days it was
    silent -- that silence is itself information the selector should see, and
    without the spine those days would simply vanish from the join.
    """
    logger.info("Building lattice_model_rolling (as-of-date windows)")
    with conn.cursor() as cur:
        _batch_session(cur)
        cur.execute("DROP TABLE IF EXISTS lattice_model_rolling")
        cur.execute("""
            CREATE TABLE lattice_model_rolling AS
            WITH combos AS (
                SELECT DISTINCT canonical_model, canon_variable, lead_bucket
                FROM lattice_model_daily
            ),
            span AS (
                SELECT min(obs_date) lo, max(obs_date) + 1 hi FROM lattice_model_daily
            ),
            spine AS (
                SELECT c.canonical_model, c.canon_variable, c.lead_bucket,
                       d::date AS as_of_date
                FROM combos c
                CROSS JOIN span s
                CROSS JOIN generate_series(s.lo, s.hi, INTERVAL '1 day') d
            ),
            filled AS (
                SELECT sp.canonical_model, sp.canon_variable, sp.lead_bucket,
                       sp.as_of_date,
                       COALESCE(md.n, 0)             AS n,
                       COALESCE(md.sum_abs_error, 0) AS sae,
                       COALESCE(md.sum_error, 0)     AS se
                FROM spine sp
                LEFT JOIN lattice_model_daily md
                       ON md.canonical_model = sp.canonical_model
                      AND md.canon_variable  = sp.canon_variable
                      AND md.lead_bucket     = sp.lead_bucket
                      AND md.obs_date        = sp.as_of_date
            )
            SELECT
                canonical_model, canon_variable, lead_bucket, as_of_date,
                -- Windows END one day before the as-of date: never the day
                -- itself, whose observations are not all in hand yet.
                sum(n)   OVER w7  AS n_7d,
                sum(sae) OVER w7  AS sae_7d,
                sum(se)  OVER w7  AS se_7d,
                sum(n)   OVER w30 AS n_30d,
                sum(sae) OVER w30 AS sae_30d
            FROM filled
            WINDOW
              -- The offsets must be intervals, not integers: Postgres has no
              -- RANGE in_range support for (date, integer), only (date, interval).
              w7  AS (PARTITION BY canonical_model, canon_variable, lead_bucket
                      ORDER BY as_of_date
                      RANGE BETWEEN %s::interval PRECEDING AND %s::interval PRECEDING),
              w30 AS (PARTITION BY canonical_model, canon_variable, lead_bucket
                      ORDER BY as_of_date
                      RANGE BETWEEN %s::interval PRECEDING AND %s::interval PRECEDING)
        """, (f'{7 + OBS_LAG_DAYS - 1} days', f'{OBS_LAG_DAYS} days',
              f'{30 + OBS_LAG_DAYS - 1} days', f'{OBS_LAG_DAYS} days'))
        cur.execute("""
            ALTER TABLE lattice_model_rolling
              ADD PRIMARY KEY (canonical_model, canon_variable, lead_bucket, as_of_date)
        """)
        cur.execute("SELECT count(*) FROM lattice_model_rolling")
        n = cur.fetchone()[0]
    conn.commit()
    logger.success(f"lattice_model_rolling: {n:,} rows")
    return n


def build_variables(conn, variables, since=None) -> dict:
    """Build cases and candidates for the given variables, a month at a time.

    Month-major, not variable-major. Each month's INSERT reads lattice_cases
    through a BitmapAnd of (valid_time) and (canon_variable, lead_time_hours),
    and because one variable-month's ~190 K rows are scattered across a 39 GB
    table, the bitmap heap scan ends up touching most of its pages whatever the
    variable filter says -- measured at 75 MB/s for 6+ minutes on one month of
    one variable. Doing six variables inside that one pass therefore costs
    barely more than doing one, so looping months on the outside turns 33
    months x 6 variables = 198 near-full reads of lattice_cases into 33.
    Measured 2026-12-18: ~12 min per variable-month, i.e. ~40 h variable-major
    against ~7 h month-major, on a single spindle shared with the collectors.

    since=None rebuilds the whole history, which is what the initial build
    needs. Passing `since` rebuilds only from the month containing that date,
    deleting just those months' rows. Whole months are always rebuilt, never
    partial ones, so each month stays internally consistent; the loop starts on
    a month boundary for that reason.

    A trailing window does assume observations arrive within it. Late METAR for
    an older valid_time would be missed, so a periodic full rebuild is still
    needed -- weekly or monthly, not nightly.
    """
    with conn.cursor() as cur:
        _batch_session(cur)
        # The label gate is the observation's own resolution, which differs per
        # variable, so the INSERT joins obs_resolution rather than binding one
        # constant. Any variable without a measured resolution is dropped here
        # and said so out loud: an inner join would have silently skipped it.
        cur.execute("SELECT canon_variable, obs_step FROM obs_resolution "
                    "WHERE canon_variable = ANY(%s)", (list(variables),))
        have = {v: float(s) for v, s in cur.fetchall()}
        for v in variables:
            if v not in have:
                logger.error(f"[{v}] no measured observation resolution; refusing "
                             f"to build -- the label gate would be a guess")
        targets = [v for v in variables if v in have]
        if not targets:
            return {'cases': 0, 'candidates': 0}

        logger.info("building training rows for "
                    + ", ".join(targets)
                    + (f" from {since:%Y-%m}" if since else " (full history)"))

        cur.execute("""
            SELECT date_trunc('month', min(valid_time)), date_trunc('month', max(valid_time))
            FROM lattice_cases WHERE canon_variable = ANY(%s)
        """, (targets,))
        lo, hi = cur.fetchone()
        if lo is None:
            logger.warning("no lattice cases for any requested variable")
            return {'cases': 0, 'candidates': 0}

        if since is not None:
            cur.execute("SELECT greatest(date_trunc('month', %s::timestamptz), %s)",
                        (since, lo))
            lo = cur.fetchone()[0]
            cur.execute(
                "DELETE FROM training_candidates WHERE case_id IN "
                "(SELECT case_id FROM training_cases "
                " WHERE canon_variable = ANY(%s) AND valid_time >= %s)",
                (targets, lo))
            cur.execute("DELETE FROM training_cases "
                        "WHERE canon_variable = ANY(%s) AND valid_time >= %s",
                        (targets, lo))
            logger.info(f"cleared from {lo:%Y-%m} forward ({cur.rowcount:,} cases)")
        elif sorted(targets) == sorted(VARIABLES):
            # A full rebuild of every variable empties both tables, so TRUNCATE
            # rather than DELETE: the DELETE leaves 48 GB of dead tuples to be
            # vacuumed and rewrites every page to do it, where TRUNCATE returns
            # the space at once. Safe only because this branch really is "all
            # rows", and both tables go together -- training_candidates has no
            # FK to training_cases, so nothing enforces that pairing for us.
            logger.info("full rebuild of every variable: truncating "
                        "training_cases + training_candidates")
            cur.execute("TRUNCATE training_candidates, training_cases")
        else:
            cur.execute("DELETE FROM training_candidates WHERE case_id IN "
                        "(SELECT case_id FROM training_cases "
                        " WHERE canon_variable = ANY(%s))", (targets,))
            cur.execute("DELETE FROM training_cases WHERE canon_variable = ANY(%s)",
                        (targets,))
    conn.commit()

    total_cases = total_cand = 0
    month = lo
    while month <= hi:
        with conn.cursor() as cur:
            _batch_session(cur)
            cur.execute("""
                INSERT INTO training_cases (
                    case_id, station_id, canon_variable, valid_time,
                    lead_time_hours, lead_bucket, decision_time, observed_value,
                    n_models, fcst_mean, fcst_sd, fcst_range,
                    month, doy, hour_utc, season, lat, lon, region,
                    best_model, margin, label_resolved, source)
                SELECT
                    c.case_id, c.station_id, c.canon_variable, c.valid_time,
                    c.lead_time_hours, lead_bucket(c.lead_time_hours),
                    c.valid_time - make_interval(hours => c.lead_time_hours),
                    c.observed_value, c.n_models,
                    a.fcst_mean, a.fcst_sd, a.fcst_range,
                    EXTRACT(MONTH FROM c.valid_time AT TIME ZONE 'UTC')::smallint,
                    EXTRACT(DOY   FROM c.valid_time AT TIME ZONE 'UTC')::smallint,
                    EXTRACT(HOUR  FROM c.valid_time AT TIME ZONE 'UTC')::smallint,
                    CASE EXTRACT(MONTH FROM c.valid_time AT TIME ZONE 'UTC')
                         WHEN 12 THEN 'winter' WHEN 1 THEN 'winter' WHEN 2 THEN 'winter'
                         WHEN 3 THEN 'spring'  WHEN 4 THEN 'spring' WHEN 5 THEN 'spring'
                         WHEN 6 THEN 'summer'  WHEN 7 THEN 'summer' WHEN 8 THEN 'summer'
                         ELSE 'fall' END,
                    st.lat, st.lon, st.region,
                    COALESCE(mi.canonical_model, c.best_model),
                    c.margin,
                    -- The gate: can the observation actually order the top two?
                    (c.margin IS NOT NULL AND c.margin >= o.obs_step),
                    c.source
                FROM lattice_cases c
                -- LATERAL, not a grouped subquery over the whole table.
                -- The previous form was
                --     WHERE case_id IN (<this month's case ids>) GROUP BY case_id
                -- and the planner answered it with a sequential scan of all
                -- 139 M score rows in order to aggregate the ~600 K that
                -- matched -- once per month per variable, so 198 full passes
                -- over a 30 GB table. That is what blew the 45 min statement
                -- timeout on 2026-12-18 after two months of one variable.
                -- Correlating on case_id drives lattice_scores_pkey
                -- (case_id, model_name) instead, so a month costs ~190 K index
                -- lookups rather than a table scan.
                --
                -- ON a.n_scores > 0 preserves the inner-join semantics exactly:
                -- an aggregate over an empty LATERAL still returns one row (of
                -- NULLs), where the grouped inner join dropped cases with no
                -- score rows. Testing count(*) rather than fcst_mean IS NOT
                -- NULL also keeps a case whose forecasts are all NULL, which
                -- GROUP BY likewise kept.
                JOIN LATERAL (
                    SELECT avg(s.forecast_value)         AS fcst_mean,
                           stddev_samp(s.forecast_value) AS fcst_sd,
                           max(s.forecast_value) - min(s.forecast_value) AS fcst_range,
                           count(*)                      AS n_scores
                    FROM lattice_scores s
                    WHERE s.case_id = c.case_id
                ) a ON a.n_scores > 0
                JOIN obs_resolution o ON o.canon_variable = c.canon_variable
                LEFT JOIN lattice_stations st ON st.station_id = c.station_id
                LEFT JOIN model_identity  mi ON mi.model_name  = c.best_model
                WHERE c.canon_variable = ANY(%s)
                  AND c.valid_time >= %s AND c.valid_time < %s + INTERVAL '1 month'
                  AND c.n_models >= 2
                  AND c.best_model IS NOT NULL
                ON CONFLICT (case_id) DO NOTHING
            """, (targets, month, month))
            n_cases = cur.rowcount

            cur.execute("""
                INSERT INTO training_candidates (
                    case_id, canonical_model, forecast_value, init_time,
                    dev_from_mean, z_in_case, distance_km,
                    mae_7d, mae_30d, bias_7d, n_7d, n_30d, is_best)
                SELECT
                    t.case_id,
                    COALESCE(mi.canonical_model, s.model_name),
                    s.forecast_value, s.init_time,
                    s.forecast_value - t.fcst_mean,
                    CASE WHEN t.fcst_sd > 0
                         THEN (s.forecast_value - t.fcst_mean) / t.fcst_sd END,
                    s.distance_km,
                    CASE WHEN r.n_7d  > 0 THEN r.sae_7d  / r.n_7d  END,
                    CASE WHEN r.n_30d > 0 THEN r.sae_30d / r.n_30d END,
                    CASE WHEN r.n_7d  > 0 THEN r.se_7d   / r.n_7d  END,
                    r.n_7d, r.n_30d,
                    COALESCE(mi.canonical_model, s.model_name) = t.best_model
                FROM training_cases t
                JOIN lattice_scores s USING (case_id)
                LEFT JOIN model_identity mi ON mi.model_name = s.model_name
                LEFT JOIN lattice_model_rolling r
                       ON r.canonical_model = COALESCE(mi.canonical_model, s.model_name)
                      AND r.canon_variable  = t.canon_variable
                      AND r.lead_bucket     = t.lead_bucket
                      -- The join that keeps it honest: windows are addressed by
                      -- the DECISION date, not the valid date.
                      AND r.as_of_date      = (t.decision_time AT TIME ZONE 'UTC')::date
                WHERE t.canon_variable = ANY(%s)
                  AND t.valid_time >= %s AND t.valid_time < %s + INTERVAL '1 month'
                ON CONFLICT (case_id, canonical_model) DO NOTHING
            """, (targets, month, month))
            n_cand = cur.rowcount
        conn.commit()

        total_cases += n_cases
        total_cand += n_cand
        if n_cases:
            logger.info(f"{month:%Y-%m}: {n_cases:,} cases, {n_cand:,} candidates "
                        f"(all {len(targets)} variables)")
        with conn.cursor() as cur:
            cur.execute("SELECT (%s::timestamptz + INTERVAL '1 month')", (month,))
            month = cur.fetchone()[0]

    # rank_7d is deliberately NOT materialised here. It is a within-case
    # ordering of mae_7d, so a full-table UPDATE would rewrite all 21 M rows
    # per variable -- 15+ minutes and a doubling of table size through MVCC --
    # to store something a window function derives at read time for free. The
    # trainer computes it in its loading query instead.
    logger.success(f"done: {total_cases:,} cases, {total_cand:,} candidates "
                   f"across {len(targets)} variable(s)")
    return {'cases': total_cases, 'candidates': total_cand}


def report(conn) -> None:
    with conn.cursor() as cur:
        print("\n=== feature store by variable ===")
        cur.execute("""
            SELECT canon_variable,
                   count(*) AS cases,
                   sum(label_resolved::int) AS resolved,
                   round(100.0 * sum(label_resolved::int) / count(*), 1) AS pct_resolved,
                   min(valid_time)::date AS from_day,
                   max(valid_time)::date AS to_day
            FROM training_cases GROUP BY 1 ORDER BY 2 DESC
        """)
        for r in cur.fetchall():
            print(f"  {r[0]:<22} {r[1]:>10,} cases  {r[2]:>10,} resolved ({r[3]}%)  {r[4]} .. {r[5]}")

        print("\n=== rolling-feature coverage (NULL = model had no prior record) ===")
        cur.execute("""
            SELECT c.canon_variable,
                   count(*) AS candidates,
                   round(100.0 * sum((d.mae_7d IS NOT NULL)::int) / count(*), 1) AS pct_with_mae7,
                   round(100.0 * sum((d.mae_30d IS NOT NULL)::int) / count(*), 1) AS pct_with_mae30
            FROM training_candidates d JOIN training_cases c USING (case_id)
            GROUP BY 1 ORDER BY 2 DESC
        """)
        for r in cur.fetchall():
            print(f"  {r[0]:<22} {r[1]:>11,} cand  mae_7d {r[2]}%  mae_30d {r[3]}%")

        print("\n=== label balance over resolved cases (who the selector must learn to pick) ===")
        cur.execute("""
            SELECT c.canon_variable, d.canonical_model,
                   count(*) FILTER (WHERE d.is_best) AS wins,
                   count(*) AS appearances,
                   round(100.0 * count(*) FILTER (WHERE d.is_best) / count(*), 1) AS win_pct
            FROM training_candidates d JOIN training_cases c USING (case_id)
            WHERE c.label_resolved
            GROUP BY 1,2 HAVING count(*) > 10000 ORDER BY 1, 5 DESC
        """)
        cur_var = None
        for var, model, wins, apps, pct in cur.fetchall():
            if var != cur_var:
                print(f"  {var}")
                cur_var = var
            print(f"    {model:<16} {pct:>5}% of {apps:,} appearances")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--daily', action='store_true')
    ap.add_argument('--rolling', action='store_true')
    ap.add_argument('--build', metavar='VARIABLE')
    ap.add_argument('--report', action='store_true')
    ap.add_argument('--since', metavar='YYYY-MM-DD',
                    help='rebuild only from the month containing this date, '
                         'instead of the whole history. Cheap enough for a '
                         'nightly cron; use a full rebuild periodically so late '
                         'observations for older months are not missed.')
    ap.add_argument('--catch-up', type=int, metavar='MONTHS',
                    help='shorthand for --since <MONTHS months ago>')
    args = ap.parse_args()

    if not any([args.daily, args.rolling, args.build, args.report]):
        ap.print_help()
        return 1

    with get_db_connection() as conn:
        if args.daily:
            build_daily(conn)
        if args.rolling:
            build_rolling(conn)
        if args.build:
            targets = VARIABLES if args.build == 'all' else [args.build]
            since = None
            if args.since:
                since = datetime.strptime(args.since, '%Y-%m-%d').date()
            elif args.catch_up:
                since = date.today() - timedelta(days=31 * args.catch_up)
            build_variables(conn, targets, since=since)
        if args.report:
            report(conn)
    return 0


if __name__ == '__main__':
    sys.exit(main())
