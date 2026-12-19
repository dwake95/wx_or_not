#!/usr/bin/env python3
"""
Pipeline health watchdog.

The two outages (2026-10-03, 2026-11-26) were both disk exhaustion tripping the
10 GB pre-flight check in every GRIB collector at once. Nothing watched for it,
so the November outage ran six days before anyone noticed. This checks the
conditions that actually precede an outage and alerts once per condition per
day, so a sustained problem does not spam.

"Per condition" is load-bearing and was not what the code did: suppression was
keyed on the single string "critical", so the first critical of a day silenced
every *different* critical until midnight. Each finding now carries a stable
condition key, and a key is what gets suppressed. The key cannot be the message
text, because every message carries a live number -- free GB, row counts, hours
since the last label -- and keying on that would make every run look novel.

Exit code is 0 when healthy, 1 when any check is critical, so it can also be
used from a shell guard.
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timedelta, timezone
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
        findings.append(("critical", f"disk_stat:{label}",
                         f"{label}: cannot stat ({e})"))
        return
    free = u.free / 1024**3
    msg = f"{label}: {free:.1f} GB free ({100*u.used/u.total:.0f}% used)"
    if free < DISK_CRITICAL_GB:
        why = (" - collectors abort below 10 GB" if is_collector_volume
               else " - low, but collectors do not write here")
        findings.append(("critical" if is_collector_volume else "warning",
                         f"disk:{label}", msg + why))
    elif free < DISK_WARN_GB:
        findings.append(("warning", f"disk:{label}", msg))
    else:
        findings.append(("ok", f"disk:{label}", msg))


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
                ("critical", "forecast_rows",
                 f"{msg} - retention is not bounding the table")
                if rows > FORECAST_ROWS_CRITICAL else ("ok", "forecast_rows", msg))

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
                findings.append(("critical", "verify_none",
                                 "verification: no scores at all"))
            elif age > VERIFY_STALE_HOURS:
                findings.append(("critical", "verify_stale",
                    f"verification: last label {age:.1f} h ago - learning has stalled"))
            else:
                findings.append(("ok", "verify_stale",
                                 f"verification: last label {age:.1f} h ago"))
            cur.close()
    except Exception as e:                                   # noqa: BLE001
        findings.append(("critical", "db_unreachable",
                         f"database unreachable: {e}"))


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
        findings.append(("critical", "collectors:" + ",".join(sorted(down)),
            f"collectors aborting on disk space: {', '.join(down)}"))
    else:
        findings.append(("ok", "collectors",
                         "no collector reported a disk abort on its last run"))


def condition_keys(findings):
    """The stable key of every critical finding, in order, deduplicated."""
    out = []
    for lvl, key, _msg in findings:
        if lvl == "critical" and key not in out:
            out.append(key)
    return out


def unsent(state, keys, today):
    """Which of these conditions has not already been emailed today.

    Pure: the send decision is the part worth testing, and it should not need a
    state file on disk to exercise. An unreadable state file arrives here as {},
    which marks everything unsent -- an alert lost to a corrupt state file is
    the one failure this watchdog must not have.
    """
    return [k for k in keys if state.get(k) != today]


def prune_state(state, today):
    """Keep today and yesterday; drop the rest.

    Keys carry the collector down-set and the volume name, so the key space is
    open-ended and the file would otherwise accumulate forever. Yesterday is
    kept so a condition that straddles midnight is not emailed twice within a
    few minutes.
    """
    keep = {today, (datetime.fromisoformat(today).date()
                    - timedelta(days=1)).isoformat()}
    return {k: v for k, v in state.items() if v in keep}


def load_state():
    try:
        s = json.loads(STATE.read_text())
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state, today):
    try:
        STATE.write_text(json.dumps(prune_state(state, today), indent=1,
                                    sort_keys=True))
    except OSError as e:                                     # noqa: BLE001
        # Non-fatal, but it means suppression stops working: say so rather than
        # failing quietly into a loop that re-emails every 30 minutes.
        logger.warning(f"could not write alert state ({e}); "
                       f"suppression will not hold until this is fixed")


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

    crit = [m for lvl, _k, m in findings if lvl == "critical"]
    warn = [m for lvl, _k, m in findings if lvl == "warning"]

    for lvl, _k, m in findings:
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

        today = datetime.now(timezone.utc).date().isoformat()
        state = load_state()
        keys = condition_keys(findings)
        new = unsent(state, keys, today)
        if args.force_send or new:
            if new and len(new) < len(keys):
                # Name what is actually new in the subject. The alert body still
                # lists every critical, so an operator sees the whole picture.
                body = (f"NEW SINCE THE LAST ALERT TODAY: {', '.join(new)}\n\n"
                        + body)
            lead = next((m for lvl, k, m in findings
                         if lvl == "critical" and k in new), crit[0])
            send_email(f"wx_or_0 ALERT: {lead[:60]}", body)
            for k in keys:
                state[k] = today
            save_state(state, today)
        else:
            logger.info(f"all {len(keys)} critical condition(s) already alerted "
                        f"today ({', '.join(keys)}); not resending")
        return 1
    logger.success("All pipeline health checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
