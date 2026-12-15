#!/usr/bin/env python3
"""
Pipeline health watchdog.

The two outages (2026-10-03, 2026-11-26) were both disk exhaustion tripping the
10 GB pre-flight check in every GRIB collector at once. Nothing watched for it,
so the November outage ran six days before anyone noticed. This checks the
conditions that actually precede an outage and alerts once per condition per
day, so a sustained problem does not spam.

Exit code is 0 when healthy, 1 when any check is critical, so it can also be
used from a shell guard.
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
load_dotenv(_ROOT / ".env")
from src.utils.database import get_db_connection  # noqa: E402

STATE = Path("/data/weather/.pipeline_alert_state.json")

# Collectors abort below 10 GB, so warn with room to act.
DISK_CRITICAL_GB = 25.0
DISK_WARN_GB = 60.0
# Staging table should be bounded by retention; flag runaway growth.
FORECAST_ROWS_CRITICAL = 2_000_000_000
# Verification is the label generator; silence means the product stops learning.
VERIFY_STALE_HOURS = 12


def check_disk(path, label, findings, is_collector_volume=False):
    try:
        u = shutil.disk_usage(path)
    except OSError as e:
        findings.append(("critical", f"{label}: cannot stat ({e})"))
        return
    free = u.free / 1024**3
    msg = f"{label}: {free:.1f} GB free ({100*u.used/u.total:.0f}% used)"
    if free < DISK_CRITICAL_GB:
        why = (" - collectors abort below 10 GB" if is_collector_volume
               else " - low, but collectors do not write here")
        findings.append(("critical" if is_collector_volume else "warning", msg + why))
    elif free < DISK_WARN_GB:
        findings.append(("warning", msg))
    else:
        findings.append(("ok", msg))


def check_db(findings):
    try:
        with get_db_connection() as conn:
            cur = conn.cursor()
            cur.execute("SET statement_timeout = '30s'")

            # model_forecasts is partitioned, and a partitioned PARENT carries
            # reltuples = -1 until it is analyzed directly -- which autovacuum
            # does not do, because the parent holds no rows itself. Reading the
            # parent therefore returned -1 forever, and "-1 > 2_000_000_000" is
            # false, so the guard meant to catch retention failing to bound the
            # table could never fire. Sum the partitions instead.
            cur.execute("""SELECT COALESCE(sum(c.reltuples), 0)::bigint
                           FROM pg_class c
                           JOIN pg_inherits i ON i.inhrelid = c.oid
                           JOIN pg_class p ON p.oid = i.inhparent
                           WHERE p.relname = 'model_forecasts'""")
            rows = (cur.fetchone() or [0])[0] or 0
            msg = f"model_forecasts: {rows:,} rows (est)"
            findings.append(
                ("critical", f"{msg} - retention is not bounding the table")
                if rows > FORECAST_ROWS_CRITICAL else ("ok", msg))

            # lattice_cases is where verify_live.py writes each verified
            # forecast/observation pair, so its built_at is what "new labels are
            # still arriving" actually means. This check used to read
            # verification_scores, which the lattice rewrite retired on
            # 2026-12-07; it therefore reported "learning has stalled" every 30
            # minutes for the next 8 days while verification was in fact running
            # hourly. An alarm that cries wolf is worse than no alarm, because a
            # real stall now looks exactly like the noise.
            cur.execute("""SELECT extract(epoch from now() - max(built_at))/3600
                           FROM lattice_cases""")
            age = (cur.fetchone() or [None])[0]
            if age is None:
                findings.append(("critical", "verification: no scores at all"))
            elif age > VERIFY_STALE_HOURS:
                findings.append(("critical",
                    f"verification: last label {age:.1f} h ago - learning has stalled"))
            else:
                findings.append(("ok", f"verification: last label {age:.1f} h ago"))
            cur.close()
    except Exception as e:                                   # noqa: BLE001
        findings.append(("critical", f"database unreachable: {e}"))


def check_collectors(findings):
    """A collector that logged a disk abort on its latest run is down."""
    logs = Path(__file__).resolve().parent.parent / "logs"
    down = []
    for f in sorted(logs.glob("*_cron.log")):
        try:
            tail = f.read_bytes()[-20000:].decode("utf-8", "replace")
        except OSError:
            continue
        if "Insufficient disk space" in tail.rsplit("DATA COLLECTOR", 1)[-1]:
            down.append(f.name.replace("_cron.log", ""))
    if down:
        findings.append(("critical",
            f"collectors aborting on disk space: {', '.join(down)}"))
    else:
        findings.append(("ok", "no collector reported a disk abort on its last run"))


def already_sent_today(key):
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    today = datetime.now(timezone.utc).date().isoformat()
    if state.get(key) == today:
        return True
    state[key] = today
    try:
        STATE.write_text(json.dumps(state))
    except OSError:
        pass
    return False


def send_email(subject, body):
    api_key = os.getenv("RESEND_API_KEY", "")
    to = os.getenv("ALERT_EMAIL", "") or os.getenv("RESEND_TO", "")
    if not api_key or not to:
        logger.warning("No RESEND_API_KEY or ALERT_EMAIL set - alert not emailed")
        return False
    try:
        import resend
        resend.api_key = api_key
        resend.Emails.send({
            "from": os.getenv("RESEND_FROM", "forecasts@tackship.com"),
            "to": [to],
            "subject": subject,
            "html": "<pre style='font:13px ui-monospace,monospace'>"
                    + body.replace("&", "&amp;").replace("<", "&lt;") + "</pre>",
        })
        logger.success(f"Alert emailed to {to}")
        return True
    except Exception as e:                                   # noqa: BLE001
        logger.error(f"Alert email failed: {e}")
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force-send", action="store_true",
                    help="email even if an alert already went out today")
    ap.add_argument("--quiet", action="store_true", help="only print problems")
    args = ap.parse_args()

    findings = []
    check_disk("/data/weather", "/data/weather", findings, is_collector_volume=True)
    check_disk("/", "root", findings)
    check_db(findings)
    check_collectors(findings)

    crit = [m for lvl, m in findings if lvl == "critical"]
    warn = [m for lvl, m in findings if lvl == "warning"]

    for lvl, m in findings:
        if lvl == "critical":
            logger.error(m)
        elif lvl == "warning":
            logger.warning(m)
        elif not args.quiet:
            logger.info(m)

    if crit:
        body = ("WX_OR_0 PIPELINE ALERT\n" + "=" * 46 + "\n\nCRITICAL\n"
                + "\n".join(f"  - {m}" for m in crit))
        if warn:
            body += "\n\nWARNING\n" + "\n".join(f"  - {m}" for m in warn)
        body += f"\n\nchecked {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC"
        if args.force_send or not already_sent_today("critical"):
            send_email(f"wx_or_0 ALERT: {crit[0][:60]}", body)
        else:
            logger.info("Alert already sent today; not resending")
        return 1
    logger.success("All pipeline health checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
