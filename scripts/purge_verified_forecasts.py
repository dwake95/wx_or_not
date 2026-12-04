#!/usr/bin/env python3
"""
Purge raw forecast rows that have outlived their verification window.

Retention is per model, read from model_retention_policy, because models
publish different maximum lead times (HRRR 18h vs GEFS 240h) at different
temporal resolutions. A row is purgeable once it is older than

    ceil(max_forecast_hours / 24) + verification_lag_days + safety_margin_days

Forecast data is perishable: it exists to be verified, and the metrics in
verification_scores are the durable asset. Analysis products (is_analysis)
are the historical record of what happened and are never purged here.

Safety: if verification has stalled for a model, its forecasts are NOT
purged -- otherwise an outage in the verifier would silently destroy data
that never got its metrics computed.

Default is a dry run. Pass --execute to actually delete.
"""
import argparse
import sys
import time
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

BATCH_SIZE = 10_000
SLEEP_BETWEEN_BATCHES = 0.2


def load_policies(cur, only_model=None):
    sql = """
        SELECT model_name, retention_days, is_analysis, archive_raw,
               verification_lag_days, safety_margin_days
        FROM model_retention_policy
        WHERE active AND NOT is_analysis
    """
    params = []
    if only_model:
        sql += " AND model_name = %s"
        params.append(only_model)
    sql += " ORDER BY retention_days, model_name"
    cur.execute(sql, params)
    return cur.fetchall()


def verification_is_current(cur, model_name, grace_days):
    """True if the verifier has produced scores recently enough to trust."""
    cur.execute(
        """
        SELECT max(created_at) FROM verification_scores WHERE model_name = %s
        """,
        (model_name,),
    )
    row = cur.fetchone()
    last = row[0] if row else None
    if last is None:
        return False, None
    cur.execute("SELECT now() - %s", (last,))
    age = cur.fetchone()[0]
    return age.days <= grace_days, last


def purge_model(cur, conn, model_name, retention_days, execute, max_batches):
    """Delete oldest-first in bounded batches. Returns rows deleted."""
    deleted = 0
    for _ in range(max_batches):
        # ORDER BY init_time lets this ride idx_forecasts_unique
        # (model_name, init_time, ...) as a prefix+range scan.
        cur.execute(
            """
            SELECT id FROM model_forecasts
            WHERE model_name = %s
              AND init_time < now() - (%s || ' days')::interval
            ORDER BY init_time
            LIMIT %s
            """,
            (model_name, retention_days, BATCH_SIZE),
        )
        ids = [r[0] for r in cur.fetchall()]
        if not ids:
            break
        if not execute:
            return len(ids), True  # sample only; caller reports "would delete >= N"
        cur.execute("DELETE FROM model_forecasts WHERE id = ANY(%s)", (ids,))
        deleted += cur.rowcount
        conn.commit()
        if len(ids) < BATCH_SIZE:
            break
        time.sleep(SLEEP_BETWEEN_BATCHES)
    return deleted, False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true",
                    help="actually delete (default is a dry run)")
    ap.add_argument("--model", help="limit to a single model_name")
    ap.add_argument("--max-batches", type=int, default=200,
                    help="max 10k-row batches per model per run (default 200)")
    args = ap.parse_args()

    mode = "EXECUTE" if args.execute else "DRY RUN"
    logger.info("=" * 70)
    logger.info(f"PURGE VERIFIED FORECASTS [{mode}]")
    logger.info("=" * 70)

    total = 0
    with get_db_connection() as conn:
        cur = conn.cursor()
        policies = load_policies(cur, args.model)
        if not policies:
            logger.warning("No active forecast models in model_retention_policy")
            return 0

        for (name, keep_days, _is_analysis, _archive,
             lag_days, margin_days) in policies:
            grace = lag_days + margin_days
            ok, last = verification_is_current(cur, name, grace)
            if not ok:
                logger.warning(
                    f"{name}: SKIPPED - verification stale "
                    f"(last score: {last or 'never'}, grace {grace}d). "
                    f"Not purging unverified data."
                )
                continue

            n, sampled = purge_model(cur, conn, name, keep_days,
                                     args.execute, args.max_batches)
            if sampled:
                logger.info(f"{name}: would purge >={n:,} rows older than {keep_days}d")
            elif n:
                logger.success(f"{name}: purged {n:,} rows older than {keep_days}d")
                total += n
            else:
                logger.info(f"{name}: nothing older than {keep_days}d")
        cur.close()

    logger.info("=" * 70)
    logger.info(f"TOTAL PURGED: {total:,} rows" if args.execute
                else "DRY RUN complete - no rows deleted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
