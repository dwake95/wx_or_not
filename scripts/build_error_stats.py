#!/usr/bin/env python3
"""
Build the verified-error statistics the live serving path needs.

Why this exists
---------------
The Dec 2026 blind hindcast (docs/hindcast/SCORECARD.md, branch
feature/hindcast-sbir) tested whether choosing a model per situation beats
the best single model. It does not: HD1 and HD2 both FAILED, and selection
contributed +0.3 pp of a 12.7% capacity gain. What passed was HD1b and HD3
-- a rating set at a percentile of each model's *verified* error, and a
Marginal flag that concentrated errors where they mattered.

The live path implements only the component that failed. This script builds
the substrate for the three that worked:

  bias     each model's trailing mean signed error, per site and lead bucket
  sigma    its trailing error spread, for the Marginal flag
  q05..q99 its trailing signed-error quantiles, for a risk-level band

Leak-freedom
------------
Every statistic for decision date D is computed from observations whose
valid time falls strictly before D, and no later than D - OBS_LAG_DAYS
(an observation is not available the instant its valid time passes). This
mirrors the hindcast's `.shift(1)` and merge_asof(allow_exact_matches=False)
rather than re-deriving the convention.

bias and sigma are read from the daily *sums*, which are additive across
days, so a window is a subtraction. Quantiles are not additive and need the
raw errors, so they take a separate scan over the window.

Usage
-----
  build_error_stats.py --station-daily [--variable temperature_2m]
  build_error_stats.py --stats --as-of 2026-12-09
  build_error_stats.py --marginal-threshold --ref-start 2024-04-01 --ref-end 2025-12-31
  build_error_stats.py --report
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from loguru import logger

from src.utils.database import get_db_connection

# The hindcast's constants (scripts/hindcast/score_hindcast.py). Not re-chosen.
BC_DAYS = 30        # bias-correction window
ROLL_DAYS = 60      # sigma window
Q_DAYS = 60         # quantile window
MIN_N_ROLL = 20     # minimum n for a bias or a sigma
Q_MIN_N = 50        # minimum n for a quantile
MARG_PCTL = 0.80    # amendment 4d

OBS_LAG_DAYS = 1    # matches build_feature_store.py

POOLED = '*'        # station_id sentinel for the pooled-over-sites row

BATCH_STATEMENT_TIMEOUT = '45min'

VARIABLES = [
    'temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
    'wind_speed_10m', 'wind_gust_10m', 'cloud_cover',
]


def _session(cur):
    cur.execute(f"SET statement_timeout = '{BATCH_STATEMENT_TIMEOUT}'")
    cur.execute("SET work_mem = '256MB'")


# ----------------------------------------------------------------- station daily

STATION_DAILY_SQL = """
INSERT INTO lattice_model_station_daily
    (canonical_model, canon_variable, station_id, lead_bucket, obs_date,
     n, sum_abs_error, sum_sq_error, sum_error)
SELECT
    COALESCE(mi.canonical_model, s.model_name),
    c.canon_variable,
    c.station_id,
    lead_bucket(c.lead_time_hours),
    (c.valid_time AT TIME ZONE 'UTC')::date,
    count(*),
    sum(s.absolute_error),
    sum(s.squared_error),
    sum(s.error)
FROM lattice_cases c
JOIN lattice_scores s USING (case_id)
LEFT JOIN model_identity mi ON mi.model_name = s.model_name
WHERE c.canon_variable = %(variable)s
  AND s.absolute_error IS NOT NULL
  AND s.error IS NOT NULL
  -- A nightly run only needs the days whose observations can still change.
  -- Passing obs_from NULL rebuilds the whole history, which is what a first
  -- build or a backfill after a collector fix wants.
  -- Expressed as a half-open range on valid_time rather than a cast of it,
  -- so the partition pruning and the index on valid_time both apply. Casting
  -- to ::date first hides the bound from the planner and forces a full scan.
  AND (%(obs_from)s::date IS NULL
       OR c.valid_time >= (%(obs_from)s::date)::timestamp AT TIME ZONE 'UTC')
GROUP BY 1,2,3,4,5
ON CONFLICT (canonical_model, canon_variable, station_id, lead_bucket, obs_date)
DO UPDATE SET n = EXCLUDED.n,
              sum_abs_error = EXCLUDED.sum_abs_error,
              sum_sq_error  = EXCLUDED.sum_sq_error,
              sum_error     = EXCLUDED.sum_error,
              built_at      = NOW()
"""


def build_station_daily(conn, variables, obs_from=None) -> int:
    """Per-model error sums by site and observed day. The station-level twin of
    lattice_model_daily, which is pooled over sites and so cannot support a
    local bias correction.

    obs_from limits the rebuild to observed days at or after that date. The
    full-history rebuild costs ~4 minutes per variable, which is wasted nightly
    when only the last few days can still gain pairs; it is still the right
    thing after a collector fix changes old values."""
    total = 0
    with conn.cursor() as cur:
        _session(cur)
        for variable in variables:
            cur.execute(STATION_DAILY_SQL, {'variable': variable,
                                            'obs_from': obs_from})
            logger.info(f"  {variable}: {cur.rowcount:,} site-day-rows")
            total += cur.rowcount
            conn.commit()
    logger.success(f"lattice_model_station_daily: {total:,} rows written")
    return total


# ----------------------------------------------------------------- bias / sigma

# bias and sigma from the additive daily sums. Grouping on a CASE over
# station_id would scan twice; instead each query runs once per scope and the
# scope's own key is projected, so local and pooled rows are built the same way.
BIAS_SIGMA_SQL = """
WITH w AS (
    SELECT canonical_model, canon_variable, {key} AS station_id, lead_bucket,
           sum(n)              FILTER (WHERE obs_date >= %(bc_start)s) AS n_bias,
           sum(sum_error)      FILTER (WHERE obs_date >= %(bc_start)s) AS se_bias,
           sum(n)              AS n_sigma,
           sum(sum_error)      AS se_sigma,
           sum(sum_sq_error)   AS sq_sigma
    FROM {table}
    WHERE obs_date >= %(roll_start)s
      AND obs_date <= %(window_end)s
      {var_filter}
    GROUP BY 1,2,3,4
)
INSERT INTO lattice_model_error_stats
    (canonical_model, canon_variable, station_id, lead_bucket, as_of_date,
     n_bias, bias, n_sigma, sigma)
SELECT canonical_model, canon_variable, station_id, lead_bucket, %(as_of)s,
       n_bias,
       CASE WHEN n_bias >= %(min_n)s THEN se_bias / n_bias END,
       n_sigma,
       CASE WHEN n_sigma >= %(min_n)s
            THEN sqrt(GREATEST(sq_sigma / n_sigma - (se_sigma / n_sigma) ^ 2, 0))
       END
FROM w
ON CONFLICT (canonical_model, canon_variable, station_id, lead_bucket, as_of_date)
DO UPDATE SET n_bias  = EXCLUDED.n_bias,  bias  = EXCLUDED.bias,
              n_sigma = EXCLUDED.n_sigma, sigma = EXCLUDED.sigma,
              built_at = NOW()
"""

# Quantiles are not additive, so they come from the raw errors over the window.
QUANTILE_SQL = """
WITH e AS (
    SELECT COALESCE(mi.canonical_model, s.model_name) AS canonical_model,
           c.canon_variable,
           {key} AS station_id,
           lead_bucket(c.lead_time_hours) AS lead_bucket,
           s.error
    FROM lattice_cases c
    JOIN lattice_scores s USING (case_id)
    LEFT JOIN model_identity mi ON mi.model_name = s.model_name
    WHERE c.valid_time >= %(q_start)s::timestamptz
      AND c.valid_time <  %(q_end)s::timestamptz
      AND s.error IS NOT NULL
      -- Same non-null test as the daily build, so a group's band and its bias
      -- describe one population. Without this the quantile pass is the looser
      -- of the two and writes groups that have a band but no bias -- survivable
      -- (a NULL bias corrects nothing) but it makes the two columns of one row
      -- answer about different sets of forecasts.
      AND s.absolute_error IS NOT NULL
      {var_filter}
)
INSERT INTO lattice_model_error_stats
    (canonical_model, canon_variable, station_id, lead_bucket, as_of_date,
     n_q, q05, q10, q50, q90, q95, q99)
SELECT canonical_model, canon_variable, station_id, lead_bucket, %(as_of)s,
       count(*),
       CASE WHEN count(*) >= %(q_min_n)s THEN percentile_cont(0.05) WITHIN GROUP (ORDER BY error) END,
       CASE WHEN count(*) >= %(q_min_n)s THEN percentile_cont(0.10) WITHIN GROUP (ORDER BY error) END,
       CASE WHEN count(*) >= %(q_min_n)s THEN percentile_cont(0.50) WITHIN GROUP (ORDER BY error) END,
       CASE WHEN count(*) >= %(q_min_n)s THEN percentile_cont(0.90) WITHIN GROUP (ORDER BY error) END,
       CASE WHEN count(*) >= %(q_min_n)s THEN percentile_cont(0.95) WITHIN GROUP (ORDER BY error) END,
       CASE WHEN count(*) >= %(q_min_n)s THEN percentile_cont(0.99) WITHIN GROUP (ORDER BY error) END
FROM e
GROUP BY 1,2,3,4
ON CONFLICT (canonical_model, canon_variable, station_id, lead_bucket, as_of_date)
DO UPDATE SET n_q = EXCLUDED.n_q,
              q05 = EXCLUDED.q05, q10 = EXCLUDED.q10, q50 = EXCLUDED.q50,
              q90 = EXCLUDED.q90, q95 = EXCLUDED.q95, q99 = EXCLUDED.q99,
              built_at = NOW()
"""


def build_stats(conn, as_of: date, variables, quantiles: bool = True) -> int:
    """Bias, sigma and signed-error quantiles as of one decision date, for both
    the local (per-site) and pooled scopes.

    quantiles=False skips the quantile passes, which is what makes a historical
    backfill practical. bias and sigma come from the daily sums, so a window is
    a subtraction and a decision date costs well under a second. Quantiles are
    not additive and need a raw scan of the whole window -- about 2.6 minutes
    per variable per date, or roughly 175 hours to cover the archive. The
    Marginal threshold needs only sigma over a reference period, so it can be
    built from a sigma-only backfill while quantiles stay a nightly job.
    """
    window_end = as_of - timedelta(days=OBS_LAG_DAYS)
    params = {
        'as_of': as_of,
        'window_end': window_end,
        'bc_start': window_end - timedelta(days=BC_DAYS - 1),
        'roll_start': window_end - timedelta(days=ROLL_DAYS - 1),
        'min_n': MIN_N_ROLL,
        'q_min_n': Q_MIN_N,
        # valid_time is strictly below q_end, so the lagged day is excluded whole
        'q_start': (window_end - timedelta(days=Q_DAYS - 1)).isoformat(),
        'q_end': (window_end + timedelta(days=1)).isoformat(),
    }
    var_filter = ''
    if variables is not None:
        var_filter = 'AND c.canon_variable = ANY(%(vars)s)'
        params['vars'] = list(variables)

    total = 0
    with conn.cursor() as cur:
        _session(cur)

        for scope, table, key in (
            ('local',  'lattice_model_station_daily', 'station_id'),
            ('pooled', 'lattice_model_daily',         f"'{POOLED}'"),
        ):
            vf = var_filter.replace('c.canon_variable', 'canon_variable')
            cur.execute(
                BIAS_SIGMA_SQL.format(table=table, key=key, var_filter=vf), params)
            logger.info(f"  bias/sigma {scope:<7} {cur.rowcount:,} rows")
            total += cur.rowcount
            conn.commit()

        if quantiles:
            for scope, key in (('local', 'c.station_id'), ('pooled', f"'{POOLED}'")):
                cur.execute(QUANTILE_SQL.format(key=key, var_filter=var_filter), params)
                logger.info(f"  quantiles  {scope:<7} {cur.rowcount:,} rows")
                total += cur.rowcount
                conn.commit()

    logger.success(f"error stats as of {as_of}: {total:,} rows written")
    return total


# ----------------------------------------------------------- marginal threshold

MARGINAL_SQL = """
INSERT INTO marginal_thresholds
    (canon_variable, lead_bucket, pctl, sigma_threshold, n_sigmas,
     ref_start, ref_end)
SELECT canon_variable, lead_bucket, %(pctl)s,
       percentile_cont(%(pctl)s) WITHIN GROUP (ORDER BY sigma),
       count(*), %(ref_start)s, %(ref_end)s
FROM lattice_model_error_stats
WHERE sigma IS NOT NULL
  AND as_of_date >= %(ref_start)s
  AND as_of_date <= %(ref_end)s
  AND station_id <> %(pooled)s
GROUP BY 1,2
HAVING count(*) >= %(min_n)s
ON CONFLICT (canon_variable, lead_bucket)
DO UPDATE SET pctl = EXCLUDED.pctl,
              sigma_threshold = EXCLUDED.sigma_threshold,
              n_sigmas = EXCLUDED.n_sigmas,
              ref_start = EXCLUDED.ref_start, ref_end = EXCLUDED.ref_end,
              built_at = NOW()
"""


def build_marginal_threshold(conn, ref_start: date, ref_end: date) -> int:
    """The Marginal cut: the MARG_PCTL percentile of sigma over a fixed
    reference window. Fixed rather than trailing on purpose -- a threshold
    recomputed against recent data drifts with the weather, and would stop
    marking genuinely unusual spread.

    The reference window must end before any period the flag is evaluated on,
    or the threshold has seen its own test data.
    """
    with conn.cursor() as cur:
        _session(cur)
        cur.execute(MARGINAL_SQL, {
            'pctl': MARG_PCTL, 'ref_start': ref_start, 'ref_end': ref_end,
            'pooled': POOLED, 'min_n': MIN_N_ROLL,
        })
        n = cur.rowcount
        conn.commit()
    logger.success(f"marginal_thresholds: {n} rows (pctl {MARG_PCTL})")
    return n


# ------------------------------------------------------------------- report

def report(conn) -> None:
    with conn.cursor() as cur:
        _session(cur)
        cur.execute("SELECT count(*) FROM lattice_model_station_daily")
        logger.info(f"station daily rows : {cur.fetchone()[0]:,}")
        cur.execute("""SELECT count(*), min(as_of_date), max(as_of_date)
                       FROM lattice_model_error_stats""")
        n, lo, hi = cur.fetchone()
        logger.info(f"error stat rows    : {n:,}  as_of {lo} .. {hi}")
        cur.execute("""SELECT canon_variable,
                              count(*) FILTER (WHERE bias IS NOT NULL)  AS with_bias,
                              count(*) FILTER (WHERE sigma IS NOT NULL) AS with_sigma,
                              count(*) FILTER (WHERE q95 IS NOT NULL)   AS with_q,
                              count(*) AS rows
                       FROM lattice_model_error_stats
                       GROUP BY 1 ORDER BY 1""")
        logger.info(f"{'variable':<24}{'bias':>9}{'sigma':>9}{'quant':>9}{'rows':>9}")
        for v, b, s, q, r in cur.fetchall():
            logger.info(f"{v:<24}{b:>9,}{s:>9,}{q:>9,}{r:>9,}")
        cur.execute("""SELECT canon_variable, lead_bucket, sigma_threshold, n_sigmas
                       FROM marginal_thresholds ORDER BY 1,2""")
        rows = cur.fetchall()
        if rows:
            logger.info("marginal thresholds:")
            for v, lb, thr, n in rows:
                logger.info(f"  {v:<24} bucket {lb}  sigma > {thr:.4f}  (n={n:,})")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--station-daily', action='store_true',
                   help='populate lattice_model_station_daily')
    p.add_argument('--stats', action='store_true',
                   help='compute error stats for one decision date')
    p.add_argument('--marginal-threshold', action='store_true')
    p.add_argument('--no-quantiles', action='store_true',
                   help='bias and sigma only; makes a historical backfill practical')
    p.add_argument('--from-date', default=None,
                   help='with --stats, build every decision date from here to --as-of')
    p.add_argument('--obs-days', type=int, default=None,
                   help='with --station-daily, only rebuild observed days in '
                        'the last N days (default: whole history)')
    p.add_argument('--report', action='store_true')
    p.add_argument('--variable', default=None,
                   help='one canon variable, or all of the six by default')
    p.add_argument('--as-of', default=None,
                   help='decision date for --stats (default: today)')
    p.add_argument('--ref-start', default='2024-04-01')
    p.add_argument('--ref-end', default='2025-12-31')
    a = p.parse_args()

    variables = [a.variable] if a.variable else VARIABLES

    with get_db_connection() as conn:
        if a.station_daily:
            obs_from = (date.today() - timedelta(days=a.obs_days)
                        if a.obs_days else None)
            logger.info(f"Building station daily for {len(variables)} "
                        f"variable(s)"
                        f"{f' from {obs_from}' if obs_from else ' (full history)'}")
            build_station_daily(conn, variables, obs_from=obs_from)
        if a.stats:
            as_of = date.fromisoformat(a.as_of) if a.as_of else date.today()
            start = date.fromisoformat(a.from_date) if a.from_date else as_of
            d, n_days = start, (as_of - start).days + 1
            if n_days < 1:
                p.error('--from-date must not be after --as-of')
            logger.info(f"Building error stats for {n_days} decision date(s) "
                        f"{start} .. {as_of}"
                        f"{' (no quantiles)' if a.no_quantiles else ''}")
            while d <= as_of:
                build_stats(conn, d, variables, quantiles=not a.no_quantiles)
                d += timedelta(days=1)
        if a.marginal_threshold:
            build_marginal_threshold(conn,
                                     date.fromisoformat(a.ref_start),
                                     date.fromisoformat(a.ref_end))
        if a.report or not any((a.station_daily, a.stats, a.marginal_threshold)):
            report(conn)


if __name__ == '__main__':
    main()
