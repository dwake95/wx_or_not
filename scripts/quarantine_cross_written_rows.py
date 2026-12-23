#!/usr/bin/env python3
"""Find (and on --yes remove) rows one Open-Meteo model wrote under another's name.

The defect
----------
parse_open_meteo_response resolved each variable with

    hourly.get(f"{var}_{model}", hourly.get(var))

Open-Meteo suffixes response keys with the model id EXCEPT when exactly one
model is requested, where it returns the bare `temperature_2m`. The parser
iterates its whole eleven-model map regardless of what was requested, so on a
single-model response every model matched the bare key and that one model's
numbers were written once under each name.

Two production paths made single-model requests:

  * The batching is `models[i:i+5]`. With eleven models configured that is
    [5, 5, 1] -- the last batch is ONE model, `ecmwf_aifs025_single`, on every
    single sweep.
  * The recovery from an HTTP 400 (one unsupported model id fails the whole
    batch) retries the batch one model at a time.

What it did, measured at the 2026-12-22 20Z run on temperature_2m, where exact
float equality between two different models is essentially impossible by chance:

    model             rows   identical to AIFS
    BOM_ACCESS_G     5,476   5,476  (100%)   model delivers nothing at all
    DWD_ICON_EU      5,476   5,476  (100%)   Europe domain, nothing here
    MF_ARPEGE_EU     5,476   5,476  (100%)   Europe domain, nothing here
    CMC_HRDPS        5,476   4,877  ( 89%)   48 h model, filled to 180 h
    MF_ARPEGE_WORLD  5,476   2,055  ( 37%)   102 h model, filled to 180 h
    others           5,476   104-170 (2-3%)  the coincidence baseline

So the rule is not "three dead models". **Wherever a model returned null --
because the site is outside its domain, or the lead is past its own range --
the gap was filled with another model's forecast.** A 48-hour regional model
was handed a 180-hour forecast, and would show both full lead coverage and
another model's skill at the leads it does not actually produce. For a phase
whose point is fair comparison, that is the most damaging thing in the data.

The rules used here
-------------------
Value identity alone is too blunt. Across six of the ten models only 2-13 pct
of rows match AIFS, and most of those are genuine agreement at zero on
precipitation and cloud cover -- deleting them would remove real data to
remove very little fabrication. So two narrower rules, neither of which
depends on a value comparison for the bulk:

  Rule A -- models that deliver nothing at any registry site.
      BOM_ACCESS_G, DWD_ICON_EU, MF_ARPEGE_EU. Probed at 45.62, -122.65: the
      first two have no key in the response at all (Europe domains), the third
      returns 48 of 48 nulls and its upstream directory last recorded a run in
      June 2025. EVERY row under these three names is another model's. All of
      them go.

  Rule B -- rows past a model's own published lead range.
      CMC_HRDPS publishes 48 h and MF_ARPEGE_WORLD 102 h, while the fill
      extended both to ~180 h. A row at a lead the model does not produce is
      fabricated whatever its value, so no value comparison is needed. This is
      also why those two show the highest identity rates: 48 of 180 h real for
      HRDPS and 102 of 180 for ARPEGE, against 89 pct and 37 pct identical.

  Not touched -- the six models whose own range covers our whole window
      (CMC_GDPS, DWD_ICON_GLOBAL, JMA_GSM, OM_ECMWF_IFS, UKMO_GLOBAL, and AIFS
      itself, the source). They had few nulls to fill, so there is little
      fabrication to remove and a value rule would cost more real rows than it
      saved. Their residual contamination is bounded by their null rate, which
      is small.

The window
----------
Contamination begins 2026-12-16 20Z and not before. That is the date
`ecmwf_aifs025_single` was added as the ELEVENTH model, which is what made the
final batch of `models[i:i+5]` a single model on every sweep. Before that,
ten models batched [5, 5] and no sweep made a single-model request. The
measured first run matching the defect is exactly 2026-12-16 20Z, which is the
mechanism confirming itself.

Rows are copied to om_cross_written_quarantine before deletion, so the call is
reversible.
"""
import argparse
import os

import psycopg2
from dotenv import load_dotenv
from loguru import logger

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

# The model whose response filled the gaps. It is the last entry of
# OPEN_METEO_MODELS, which is what put it alone in the final batch.
SOURCE_MODEL = 'OM_ECMWF_AIFS'

# Rule A: these deliver nothing at any registry site, so every row is another
# model's.
DEAD_MODELS = ['BOM_ACCESS_G', 'DWD_ICON_EU', 'MF_ARPEGE_EU']

# Rule B: published lead range, hours. A row past it is fabricated whatever its
# value, because the model does not produce that lead.
LEAD_LIMIT = {
    'CMC_HRDPS': 48,
    'MF_ARPEGE_WORLD': 102,
}

# The defect begins when AIFS became the eleventh model and so the only member
# of the final batch of models[i:i+5]. Before that, ten models batched [5, 5]
# and no sweep made a single-model request.
DEFECT_START = '2026-12-16'

# Left alone: their own range covers our whole window, so they had few nulls to
# fill. Scanned and reported for completeness, never deleted.
UNTOUCHED = ['CMC_GDPS', 'DWD_ICON_GLOBAL', 'JMA_GSM', 'OM_ECMWF_IFS',
             'UKMO_GLOBAL']

QUARANTINE = """
CREATE TABLE IF NOT EXISTS om_cross_written_quarantine (
    LIKE model_forecasts INCLUDING DEFAULTS
)
"""

FIND_DEAD = """
SELECT model_name, count(*), count(DISTINCT init_time),
       min(init_time), max(init_time)
FROM model_forecasts
WHERE model_name = ANY(%(models)s) AND init_time >= %(since)s
GROUP BY 1 ORDER BY 1
"""

FIND_BEYOND_RANGE = """
SELECT model_name, count(*), count(DISTINCT init_time),
       min(init_time), max(init_time)
FROM model_forecasts
WHERE model_name = %(model)s AND init_time >= %(since)s
  AND lead_time_hours > %(limit)s
GROUP BY 1
"""

DELETE_DEAD = """
DELETE FROM model_forecasts
WHERE model_name = %(model)s AND init_time >= %(since)s
"""

COPY_DEAD = """
INSERT INTO om_cross_written_quarantine
SELECT * FROM model_forecasts
WHERE model_name = %(model)s AND init_time >= %(since)s
"""

DELETE_BEYOND = """
DELETE FROM model_forecasts
WHERE model_name = %(model)s AND init_time >= %(since)s
  AND lead_time_hours > %(limit)s
"""

COPY_BEYOND = """
INSERT INTO om_cross_written_quarantine
SELECT * FROM model_forecasts
WHERE model_name = %(model)s AND init_time >= %(since)s
  AND lead_time_hours > %(limit)s
"""

FIND = """
SELECT b.model_name,
       count(*) AS cross_written,
       count(DISTINCT b.init_time) AS runs,
       min(b.init_time) AS first_run,
       max(b.init_time) AS last_run
FROM model_forecasts b
JOIN model_forecasts a
  ON a.model_name = %(src)s
 AND a.init_time = b.init_time AND a.valid_time = b.valid_time
 AND a.location_lat = b.location_lat AND a.location_lon = b.location_lon
 AND a.variable = b.variable AND a.value = b.value
WHERE b.model_name = ANY(%(targets)s)
  AND b.init_time >= %(since)s
GROUP BY 1
ORDER BY 1
"""

COPY_OUT = """
INSERT INTO om_cross_written_quarantine
SELECT b.*
FROM model_forecasts b
JOIN model_forecasts a
  ON a.model_name = %(src)s
 AND a.init_time = b.init_time AND a.valid_time = b.valid_time
 AND a.location_lat = b.location_lat AND a.location_lon = b.location_lon
 AND a.variable = b.variable AND a.value = b.value
WHERE b.model_name = %(model)s AND b.init_time >= %(since)s
"""

DELETE = """
DELETE FROM model_forecasts b
USING model_forecasts a
WHERE a.model_name = %(src)s
  AND a.init_time = b.init_time AND a.valid_time = b.valid_time
  AND a.location_lat = b.location_lat AND a.location_lon = b.location_lon
  AND a.variable = b.variable AND a.value = b.value
  AND b.model_name = %(model)s AND b.init_time >= %(since)s
"""


# --- the point store ---------------------------------------------------------
#
# The first pass of this script cleaned model_forecasts only, and that was
# incomplete: retain_station_forecasts.py lifts rows into
# forecast_station_points, so the fabricated values were copied into the table
# that P2-3 and P2-4 actually read. Deleting the sources left 931,742 orphaned
# copies behind -- 425,470 CMC_HRDPS rows past 48 h and 506,272
# MF_ARPEGE_WORLD rows past 102 h, every one of them extraction_method
# 'grid_lift'. Coverage reads this table, so leaving them would have scored a
# model against values it never produced.
#
# Only rule B applies here. The three never-delivering models have no rows in
# the point store at all, because they never reached a lift.

POINT_QUARANTINE = """
CREATE TABLE IF NOT EXISTS point_cross_written_quarantine
    (LIKE forecast_station_points INCLUDING DEFAULTS)
"""

FIND_POINT_BEYOND = """
SELECT count(*), min(init_time), max(init_time), count(DISTINCT init_time)
FROM forecast_station_points
WHERE model_name = %(model)s AND lead_time_hours > %(limit)s
"""

COPY_POINT_BEYOND = """
INSERT INTO point_cross_written_quarantine
SELECT * FROM forecast_station_points
WHERE model_name = %(model)s AND lead_time_hours > %(limit)s
"""

DELETE_POINT_BEYOND = """
DELETE FROM forecast_station_points
WHERE model_name = %(model)s AND lead_time_hours > %(limit)s
"""


def clean_point_store(conn, dry_run):
    """Apply rule B to forecast_station_points. Returns rows removed."""
    logger.info('--- rule B in the point store ---')
    plan = []
    with conn.cursor() as cur:
        cur.execute("SET statement_timeout = '3h'")
        cur.execute("SET TIME ZONE 'UTC'")
        for model, limit in LEAD_LIMIT.items():
            cur.execute(FIND_POINT_BEYOND, {'model': model, 'limit': limit})
            n, lo, hi, runs = cur.fetchone()
            if not n:
                logger.info(f'{model:18s} clean past {limit}h')
                continue
            logger.info(f'{model:18s} {n:>9,} rows  {runs:>3} runs  '
                        f'lead > {limit}h  {lo:%Y-%m-%d %HZ} .. {hi:%Y-%m-%d %HZ}')
            plan.append((model, limit, n))

    total = sum(n for _, _, n in plan)
    logger.info(f'TO REMOVE from the point store {total:>12,} rows')
    if dry_run or not plan:
        return 0

    with conn.cursor() as cur:
        cur.execute(POINT_QUARANTINE)
    conn.commit()

    removed = 0
    for model, limit, _n in plan:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '3h'")
            params = {'model': model, 'limit': limit}
            cur.execute(COPY_POINT_BEYOND, params)
            copied = cur.rowcount
            cur.execute(DELETE_POINT_BEYOND, params)
            deleted = cur.rowcount
        conn.commit()
        removed += deleted
        logger.success(f'{model} (point store): quarantined {copied:,}, '
                       f'deleted {deleted:,}')
    return removed


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--point-store-only', action='store_true',
                    help='skip the model_forecasts pass entirely. Its scan of '
                         'the untouched models costs about eight minutes and '
                         'is wasted once that table is clean')
    ap.add_argument('--point-store', action='store_true',
                    help='also apply rule B to forecast_station_points, '
                         'where retain_station_forecasts.py copied the '
                         'same fabricated rows')
    ap.add_argument('--since', default=DEFECT_START,
                    help='earliest init_time to examine')
    ap.add_argument('--yes', action='store_true',
                    help='quarantine and delete; otherwise report only')
    args = ap.parse_args()

    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = False
    plan = []

    with conn.cursor() as cur:
        cur.execute("SET statement_timeout = '3h'")
        cur.execute("SET TIME ZONE 'UTC'")
        if args.point_store_only:
            clean_point_store(conn, dry_run=not args.yes)
            conn.close()
            return 0

        logger.info(f'scanning from {args.since}')

        logger.info('--- rule A: models that deliver nothing at any site ---')
        cur.execute(FIND_DEAD, {'models': DEAD_MODELS, 'since': args.since})
        for model, n, runs, first, last in cur.fetchall():
            logger.info(f'{model:<18} {n:>9,} rows  {runs:>3} runs  '
                        f'{first:%Y-%m-%d %HZ} .. {last:%Y-%m-%d %HZ}')
            plan.append(('dead', model, None, n))

        logger.info('--- rule B: rows past the published lead range ---')
        for model, limit in sorted(LEAD_LIMIT.items()):
            cur.execute(FIND_BEYOND_RANGE, {'model': model, 'since': args.since,
                                            'limit': limit})
            row = cur.fetchone()
            if not row:
                continue
            _m, n, runs, first, last = row
            logger.info(f'{model:<18} {n:>9,} rows  {runs:>3} runs  '
                        f'lead > {limit}h  '
                        f'{first:%Y-%m-%d %HZ} .. {last:%Y-%m-%d %HZ}')
            plan.append(('beyond', model, limit, n))

        logger.info('--- left alone: own range covers the whole window ---')
        cur.execute(FIND_DEAD, {'models': UNTOUCHED, 'since': args.since})
        for model, n, runs, _f, _l in cur.fetchall():
            logger.info(f'{model:<18} {n:>9,} rows  {runs:>3} runs  '
                        f'(kept; residual contamination bounded by its '
                        f'null rate)')

    total = sum(p[3] for p in plan)
    logger.info(f'{"TO REMOVE":<18} {total:>9,} rows')

    if not args.yes:
        if args.point_store:
            clean_point_store(conn, dry_run=True)
        logger.info('report only; re-run with --yes to quarantine and delete')
        conn.close()
        return 0

    with conn.cursor() as cur:
        cur.execute("SET statement_timeout = '3h'")
        cur.execute(QUARANTINE)
    conn.commit()

    for kind, model, limit, _n in plan:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '3h'")
            cur.execute("SET TIME ZONE 'UTC'")
            params = {'model': model, 'since': args.since, 'limit': limit}
            if kind == 'dead':
                cur.execute(COPY_DEAD, params)
                copied = cur.rowcount
                cur.execute(DELETE_DEAD, params)
            else:
                cur.execute(COPY_BEYOND, params)
                copied = cur.rowcount
                cur.execute(DELETE_BEYOND, params)
            deleted = cur.rowcount
        conn.commit()
        logger.success(f'{model} ({kind}): quarantined {copied:,}, '
                       f'deleted {deleted:,}')

    if args.point_store:
        clean_point_store(conn, dry_run=not args.yes)

    conn.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
