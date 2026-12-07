#!/usr/bin/env python3
"""
Database health check for weather model selector.

Checks:
  - Row count per model
  - Oldest and newest data per model
  - Long-running queries (>5 minutes)
  - Table bloat / vacuum status

Outputs a plain-text health summary and logs to logs/db_health.log.
Can be run from cron.
"""
import sys
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).parent.parent))

from loguru import logger
from src.utils.database import get_db_connection

LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)

logger.add(
    LOG_DIR / "db_health.log",
    rotation="10 MB",
    retention="30 days",
    level="INFO",
    format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}"
)


def check_row_counts(cur) -> list[dict]:
    """
    Approximate row count per model, from planner statistics.

    An exact COUNT(*) ... GROUP BY model_name is a full scan of a
    multi-billion-row table and does not complete -- the same fault that
    disabled the dashboard and blocked verification discovery. ANALYZE already
    records the frequency of each model_name, so frequency x reltuples gives a
    per-model estimate instantly and accurately enough for a health check.
    """
    cur.execute("""
        SELECT v AS model_name,
               (f * (SELECT reltuples FROM pg_class
                      WHERE oid = 'model_forecasts'::regclass))::bigint AS est_rows
        FROM (
          SELECT unnest(most_common_vals::text::text[]) AS v,
                 unnest(most_common_freqs)              AS f
          FROM pg_stats
          WHERE tablename = 'model_forecasts' AND attname = 'model_name'
        ) x
        ORDER BY est_rows DESC
    """)
    return [{"model": r[0], "rows": int(r[1] or 0)} for r in cur.fetchall()]


def check_data_age(cur) -> list[dict]:
    """Return oldest and newest init_time per model."""
    cur.execute("""
        -- Per-model min/max rides idx_forecasts_unique (model_name, init_time)
        -- as an ordered index probe. A GROUP BY over the whole table does not.
        SELECT m.model_name,
               (SELECT min(init_time) FROM model_forecasts f
                  WHERE f.model_name = m.model_name) AS oldest,
               (SELECT max(init_time) FROM model_forecasts f
                  WHERE f.model_name = m.model_name) AS newest,
               (SELECT max(init_time) - min(init_time) FROM model_forecasts f
                  WHERE f.model_name = m.model_name) AS span
        FROM model_retention_policy m
        WHERE m.active
        ORDER BY m.model_name
    """)
    rows = []
    for row in cur.fetchall():
        rows.append({
            "model": row[0],
            "oldest": row[1],
            "newest": row[2],
            "span": row[3],
        })
    return rows


def check_long_running_queries(cur) -> list[dict]:
    """Return queries running longer than 5 minutes."""
    cur.execute("""
        SELECT
            pid,
            now() - pg_stat_activity.query_start AS duration,
            query,
            state
        FROM pg_stat_activity
        WHERE (now() - pg_stat_activity.query_start) > interval '5 minutes'
          AND state != 'idle'
        ORDER BY duration DESC
    """)
    rows = []
    for row in cur.fetchall():
        rows.append({
            "pid": row[0],
            "duration": row[1],
            "query": (row[2] or "")[:120],
            "state": row[3],
        })
    return rows


def check_table_bloat(cur) -> list[dict]:
    """
    Check pg_stat_user_tables for tables that may need VACUUM/ANALYZE.
    Reports tables with >10k dead tuples or last_autovacuum older than 7 days.
    """
    cur.execute("""
        SELECT
            relname AS table_name,
            n_live_tup,
            n_dead_tup,
            last_autovacuum,
            last_autoanalyze,
            CASE
                WHEN n_live_tup > 0
                THEN ROUND(100.0 * n_dead_tup / NULLIF(n_live_tup + n_dead_tup, 0), 1)
                ELSE 0
            END AS dead_pct
        FROM pg_stat_user_tables
        WHERE n_dead_tup > 10000
           OR last_autovacuum < now() - interval '7 days'
           OR last_autovacuum IS NULL
        ORDER BY n_dead_tup DESC
    """)
    rows = []
    for row in cur.fetchall():
        rows.append({
            "table": row[0],
            "live_rows": row[1],
            "dead_rows": row[2],
            "last_autovacuum": row[3],
            "last_autoanalyze": row[4],
            "dead_pct": row[5],
        })
    return rows


def format_report(
    row_counts: list[dict],
    data_age: list[dict],
    long_queries: list[dict],
    bloat: list[dict],
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "=" * 60,
        f"DATABASE HEALTH CHECK  {now}",
        "=" * 60,
        "",
    ]

    # Row counts
    lines.append("ROW COUNTS BY MODEL:")
    lines.append("-" * 40)
    if row_counts:
        for item in row_counts:
            lines.append(f"  {item['model']:<20} {item['rows']:>12,} rows")
    else:
        lines.append("  (no data in model_forecasts)")
    lines.append("")

    # Data age
    lines.append("DATA AGE BY MODEL:")
    lines.append("-" * 40)
    if data_age:
        for item in data_age:
            oldest = item["oldest"].strftime("%Y-%m-%d %H:%M") if item["oldest"] else "n/a"
            newest = item["newest"].strftime("%Y-%m-%d %H:%M") if item["newest"] else "n/a"
            span = str(item["span"]).split(".")[0] if item["span"] else "n/a"
            lines.append(f"  {item['model']:<20} oldest={oldest}  newest={newest}  span={span}")
    else:
        lines.append("  (no data)")
    lines.append("")

    # Long-running queries
    lines.append("LONG-RUNNING QUERIES (>5 min):")
    lines.append("-" * 40)
    if long_queries:
        for q in long_queries:
            lines.append(f"  PID {q['pid']}  duration={q['duration']}  state={q['state']}")
            lines.append(f"    {q['query']}")
        lines.append(f"  WARNING: {len(long_queries)} long-running query(s) found!")
    else:
        lines.append("  None — OK")
    lines.append("")

    # Bloat
    lines.append("TABLE BLOAT / VACUUM STATUS:")
    lines.append("-" * 40)
    if bloat:
        for b in bloat:
            last_vac = b["last_autovacuum"].strftime("%Y-%m-%d") if b["last_autovacuum"] else "never"
            lines.append(
                f"  {b['table']:<25} live={b['live_rows']:>10,}  "
                f"dead={b['dead_rows']:>8,} ({b['dead_pct']}%)  "
                f"last_autovacuum={last_vac}"
            )
        lines.append(f"  NOTICE: {len(bloat)} table(s) may need VACUUM")
    else:
        lines.append("  All tables look healthy — OK")
    lines.append("")

    # Overall status
    issues = []
    if long_queries:
        issues.append(f"{len(long_queries)} long-running query(s)")
    if any(b["dead_pct"] and float(b["dead_pct"]) > 20 for b in bloat):
        issues.append("high table bloat (>20% dead tuples)")

    lines.append("OVERALL STATUS:")
    lines.append("-" * 40)
    if issues:
        lines.append(f"  WARNING: {'; '.join(issues)}")
    else:
        lines.append("  HEALTHY")
    lines.append("")
    lines.append("=" * 60)

    return "\n".join(lines)


def main() -> int:
    logger.info("Starting DB health check")
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                row_counts = check_row_counts(cur)
                data_age = check_data_age(cur)
                long_queries = check_long_running_queries(cur)
                bloat = check_table_bloat(cur)

        report = format_report(row_counts, data_age, long_queries, bloat)

        # Print to stdout (visible in cron mail / direct runs)
        print(report)

        # Log each line so it lands in db_health.log
        for line in report.splitlines():
            logger.info(line)

        # Exit non-zero if serious issues found
        if long_queries or any(
            b["dead_pct"] and float(b["dead_pct"]) > 30 for b in bloat
        ):
            return 1
        return 0

    except Exception as e:
        logger.error(f"Health check failed: {e}")
        print(f"ERROR: DB health check failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
