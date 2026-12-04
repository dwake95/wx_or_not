#!/usr/bin/env python3
"""
Partition maintenance for model_forecasts: create ahead, drop behind.

Retention on a multi-billion-row staging table cannot be done with DELETE --
a single model-day delete did not finish in 10 minutes on this hardware,
because every removed row must be unlinked from six indexes. Dropping a
partition is a catalogue operation and returns the space immediately.

Weekly partitions. The longest verification window in the system is 14 days
(GEFS publishes to 240 h, plus p99 processing lag and margin), so a partition
whose newest possible row is older than KEEP_DAYS has certainly been verified
or will never be. Rows that cannot be re-acquired from a public archive live
in model_forecasts_archive and are untouched by this.

Default is a dry run; pass --execute to actually create and drop.
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

PARENT = "model_forecasts"
KEEP_DAYS = 21          # 14-day verification window rounded up to whole weeks
WEEKS_AHEAD = 8


def week_start(d: date) -> date:
    return d - timedelta(days=d.isoweekday() - 1)


def existing(cur):
    cur.execute(
        """
        SELECT c.relname,
               pg_get_expr(c.relpartbound, c.oid) AS bound
        FROM pg_class c
        JOIN pg_inherits i ON i.inhrelid = c.oid
        WHERE i.inhparent = %s::regclass
        ORDER BY c.relname
        """,
        (PARENT,),
    )
    return cur.fetchall()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--keep-days", type=int, default=KEEP_DAYS)
    args = ap.parse_args()
    mode = "EXECUTE" if args.execute else "DRY RUN"

    logger.info("=" * 64)
    logger.info(f"PARTITION MAINTENANCE [{mode}] keep={args.keep_days}d")
    logger.info("=" * 64)

    created = dropped = 0
    cutoff = week_start(date.today() - timedelta(days=args.keep_days))

    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '600s'")

        # --- create ahead so an insert never lands in DEFAULT ---
        wk = week_start(date.today())
        for _ in range(WEEKS_AHEAD):
            name = f"model_forecasts_w{wk.strftime('%G%V')}"
            cur.execute("SELECT to_regclass(%s)", (name,))
            if cur.fetchone()[0] is None:
                sql = (f'CREATE TABLE {name} PARTITION OF {PARENT} '
                       f"FOR VALUES FROM ('{wk}') TO ('{wk + timedelta(days=7)}')")
                if args.execute:
                    cur.execute(sql); conn.commit()
                    logger.success(f"created {name} [{wk} .. {wk + timedelta(days=7)})")
                else:
                    logger.info(f"would create {name}")
                created += 1
            wk += timedelta(days=7)

        # --- drop behind ---
        for name, bound in existing(cur):
            if bound is None or "DEFAULT" in (bound or ""):
                continue
            # bound looks like: FOR VALUES FROM ('2026-11-17...') TO ('2026-11-24...')
            try:
                upper = bound.split("TO (")[1].split("'")[1][:10]
                upper_d = date.fromisoformat(upper)
            except (IndexError, ValueError):
                logger.warning(f"{name}: cannot parse bound {bound!r}, skipping")
                continue
            if upper_d <= cutoff:
                if args.execute:
                    cur.execute(f"DROP TABLE {name}"); conn.commit()
                    logger.success(f"dropped {name} (ended {upper_d})")
                else:
                    logger.info(f"would drop {name} (ended {upper_d})")
                dropped += 1

        # --- the DEFAULT partition should stay empty; warn if not ---
        cur.execute("SELECT count(*) FROM model_forecasts_default")
        n = cur.fetchone()[0]
        if n:
            logger.warning(f"DEFAULT partition holds {n:,} rows - a weekly "
                           f"partition was missing when those arrived")
        cur.close()

    logger.info("=" * 64)
    logger.info(f"created={created} dropped={dropped} cutoff={cutoff}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
