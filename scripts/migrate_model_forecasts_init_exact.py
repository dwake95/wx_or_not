#!/usr/bin/env python3
"""P2-3: a ledger recording which model_forecasts runs are real run times.

Creates:
  om_run_state                 one row per (model, run) the collector has taken
  init_time_trusted(model,init) is this run's init_time a published run time?
  om_run_coverage              per-run completeness, for P2-4's daily summary

Why a ledger and not a column on model_forecasts
------------------------------------------------
Exactness is a property of a RUN, not of a row. Every row sharing a
(model_name, init_time) was written by the same resolution, so storing a
boolean on each of the ~2 billion rows would store one fact several million
times over.

It would also have cost an ALTER TABLE on a 17-partition parent, which needs
ACCESS EXCLUSIVE on every partition. Measured on this database: the HRRR and
NBM collectors each hold an open transaction on model_forecasts for the whole
length of their run -- HRRR sleeps 60 s between regions inside it, NBM runs for
hours -- so the ALTER found no window in 25 minutes of retrying at a 5 s
lock_timeout. (That open-transaction pattern is a separate defect, and a real
one: it also pins the xmin horizon and so holds off vacuum on the largest table
in the database. It is not fixed here.)

The ledger has neither problem. It is a small table, it is written once per
model per run, and it carries completeness (how many stations the run reached)
as well as exactness, which P2-4 needs anyway and could otherwise only get by
aggregating the 2 billion-row table.

Rows written before the ledger existed fall back to
model_roster.init_time_exact for their model -- the per-model truth from P2-2.
The fallback can under-claim (every historical Open-Meteo row reads inexact,
which is correct) but it cannot over-claim, which is the direction that matters.
"""
import argparse
import os

import psycopg2
from dotenv import load_dotenv
from loguru import logger

load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

STATEMENTS = [
    ("om_run_state", """
     CREATE TABLE IF NOT EXISTS om_run_state (
         model_name   varchar(50)  NOT NULL,
         init_time    timestamptz  NOT NULL,
         exact        boolean      NOT NULL,
         method       text         NOT NULL,
         native_step_hours real,
         stations     int          NOT NULL DEFAULT 0,
         rows_written bigint       NOT NULL DEFAULT 0,
         complete     boolean      NOT NULL DEFAULT false,
         first_seen   timestamptz  NOT NULL DEFAULT now(),
         last_seen    timestamptz  NOT NULL DEFAULT now(),
         PRIMARY KEY (model_name, init_time)
     )"""),

    ("om_run_state_recent_idx",
     "CREATE INDEX IF NOT EXISTS om_run_state_recent_idx "
     "ON om_run_state (init_time DESC)"),

    ("init_time_trusted", """
     CREATE OR REPLACE FUNCTION init_time_trusted(p_model varchar, p_init timestamptz)
     RETURNS boolean LANGUAGE sql STABLE AS $$
         SELECT coalesce(
             (SELECT s.exact FROM om_run_state s
              WHERE s.model_name = p_model AND s.init_time = p_init),
             (SELECT r.init_time_exact FROM model_roster r
              WHERE r.model_name = p_model),
             false)
     $$"""),

    ("om_run_coverage", """
     CREATE OR REPLACE VIEW om_run_coverage AS
     SELECT s.model_name,
            s.init_time,
            s.exact,
            s.method,
            s.native_step_hours,
            s.stations,
            s.rows_written,
            s.complete,
            s.first_seen,
            s.last_seen,
            r.status,
            r.spec_source
     FROM om_run_state s
     LEFT JOIN model_roster r USING (model_name)
     """),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--yes', action='store_true', help='apply; otherwise report only')
    args = ap.parse_args()

    if not args.yes:
        for label, _ in STATEMENTS:
            logger.info(f'would create: {label}')
        logger.info('re-run with --yes to apply')
        return 0

    conn = psycopg2.connect(os.environ['DATABASE_URL'])
    conn.autocommit = False
    try:
        for label, sql in STATEMENTS:
            with conn.cursor() as cur:
                # No lock on model_forecasts is taken anywhere here, so no
                # retry loop is needed and the continuous ingest is untouched.
                cur.execute("SET lock_timeout = '10s'")
                cur.execute(sql)
            conn.commit()
            logger.success(f'{label}: done')

        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM om_run_state")
            logger.info(f'om_run_state rows: {cur.fetchone()[0]}')
            cur.execute("SELECT init_time_trusted('GFS', now())")
            logger.info(f"init_time_trusted('GFS', now()) -> {cur.fetchone()[0]}"
                        " (roster fallback, no ledger row)")
            cur.execute("SELECT init_time_trusted('JMA_GSM', now())")
            logger.info(f"init_time_trusted('JMA_GSM', now()) -> {cur.fetchone()[0]}"
                        " (roster fallback, no ledger row)")
    except psycopg2.Error as exc:
        conn.rollback()
        logger.error(f'failed: {exc}')
        return 1
    finally:
        conn.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
