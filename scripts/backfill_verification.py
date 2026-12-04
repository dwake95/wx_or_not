#!/usr/bin/env python3
"""
Backfill verification labels over a historical window, day by day, per model.

Verification was blocked from 2026-10-01 to 2026-12-02 by a model-discovery
query that full-scanned model_forecasts. Forecasts were still collected from
2026-11-06 to 2026-11-26, so those runs exist but were never scored. This walks
that window and generates the missing labels before the forecasts are purged.

Day-at-a-time keeps each unit of work bounded on a slow disk, and the run is
restartable: completed (model, day) pairs are recorded in a state file and
skipped. Verification inserts are upserts, so re-running is safe.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from loguru import logger

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src.utils.database import get_db_connection  # noqa: E402

STATE = ROOT / "logs" / "backfill_verification_state.json"
PYTHON = ROOT / "venv" / "bin" / "python3"
RUNNER = ROOT / "scripts" / "run_verification.py"


def load_state():
    try:
        return set(json.loads(STATE.read_text()))
    except (OSError, ValueError):
        return set()


def save_state(done):
    try:
        STATE.write_text(json.dumps(sorted(done)))
    except OSError as e:
        logger.warning(f"Could not persist state: {e}")


def active_models():
    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '30s'")
        cur.execute("""SELECT model_name FROM model_retention_policy
                       WHERE active ORDER BY model_name""")
        models = [r[0] for r in cur.fetchall()]
        cur.close()
    return models


def label_count():
    with get_db_connection() as conn:
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '60s'")
        cur.execute("SELECT count(*) FROM verification_scores")
        n = cur.fetchone()[0]
        cur.close()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="YYYY-MM-DD inclusive")
    ap.add_argument("--end", required=True, help="YYYY-MM-DD exclusive")
    ap.add_argument("--per-day-timeout", type=int, default=900,
                    help="seconds per (model, day) before moving on")
    ap.add_argument("--models", nargs="+", help="limit to these models")
    args = ap.parse_args()

    d0 = datetime.strptime(args.start, "%Y-%m-%d").date()
    d1 = datetime.strptime(args.end, "%Y-%m-%d").date()
    models = args.models or active_models()
    done = load_state()

    days = [d0 + timedelta(days=i) for i in range((d1 - d0).days)]
    total = len(models) * len(days)
    logger.info("=" * 70)
    logger.info(f"BACKFILL {args.start} -> {args.end} | {len(models)} models "
                f"x {len(days)} days = {total} units")
    logger.info(f"already done: {len(done)}")
    logger.info("=" * 70)

    start_labels = label_count()
    processed = skipped = failed = 0

    for day in days:
        nxt = day + timedelta(days=1)
        for m in models:
            key = f"{m}|{day.isoformat()}"
            if key in done:
                skipped += 1
                continue
            cmd = ["nice", "-n", "15", str(PYTHON), str(RUNNER), "--model", m,
                   "--start-date", day.isoformat(), "--end-date", nxt.isoformat()]
            # weather_user carries statement_timeout=300s to stop runaway
            # dashboard queries; historical scans legitimately exceed that, so
            # lift it for this job only rather than weakening the global guard.
            env = {**os.environ, "PGOPTIONS": "-c statement_timeout=0"}
            try:
                r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                                   text=True, timeout=args.per_day_timeout, env=env)
                if r.returncode == 0:
                    done.add(key); processed += 1
                else:
                    failed += 1
                    logger.warning(f"{m} {day}: exit {r.returncode} "
                                   f"{(r.stderr or '').strip()[-120:]}")
            except subprocess.TimeoutExpired:
                failed += 1
                logger.warning(f"{m} {day}: timed out after {args.per_day_timeout}s")
            if (processed + failed) % 10 == 0:
                save_state(done)
                logger.info(f"  progress: {processed} done, {failed} failed, "
                            f"{skipped} skipped of {total}")
        save_state(done)
        logger.info(f"-- finished day {day} --")

    save_state(done)
    end_labels = label_count()
    logger.info("=" * 70)
    logger.success(f"BACKFILL COMPLETE: {processed} units processed, "
                   f"{failed} failed, {skipped} skipped")
    logger.success(f"labels: {start_labels:,} -> {end_labels:,} "
                   f"(+{end_labels - start_labels:,})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
