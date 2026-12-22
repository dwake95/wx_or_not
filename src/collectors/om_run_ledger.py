#!/usr/bin/env python3
"""P2-3: the ledger of Open-Meteo runs already collected.

om_run_meta answers "what run has the vendor published?". This module answers
"which of those have we taken, and how fully?".

They are kept apart because they fail differently and are trusted differently.
The metadata is a remote fact that can be stale or unreachable; the ledger is
our own record and is authoritative about our own collection. Mixing them would
let a metadata outage look like a collection gap, which is exactly the
confusion P2-4 has to avoid when it decides whether a missing case is the
vendor's absence or ours.

The ledger is also where per-run exactness lives, rather than on
model_forecasts. Exactness is a property of a run: every row sharing a
(model_name, init_time) was written under one resolution, so a per-row column
would store one fact several million times, and adding it would need ACCESS
EXCLUSIVE on all 17 partitions of a 2-billion-row table. See
scripts/migrate_model_forecasts_init_exact.py.
"""
import sys
from pathlib import Path
from typing import Dict, List

from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection


def load_run_state(models: List[str]) -> Dict[tuple, Dict]:
    """What (model, run) pairs have already been collected, and how fully."""
    if not models:
        return {}
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT model_name, init_time, stations, rows_written, complete
                    FROM om_run_state
                    WHERE model_name = ANY(%s)
                      AND init_time > now() - interval '7 days'
                """, (models,))
                return {(r[0], r[1]): {'stations': r[2], 'rows': r[3],
                                       'complete': r[4]}
                        for r in cur.fetchall()}
    except Exception as exc:
        # A missing ledger must never stop collection -- it only costs us the
        # ability to skip, which is an optimisation.
        logger.warning(f"Could not read om_run_state: {exc}")
        return {}


def record_run_start(runs: Dict[str, object]) -> None:
    """Declare each run's identity BEFORE any row of it is written.

    Written first, not last, because om_run_state is what tells every reader
    whether a run's init_time is a real published run time. Rows land during
    the station sweep; if the ledger entry only appeared after the sweep, an
    interrupted sweep would leave rows whose provenance had to fall back to the
    per-model roster default -- which for Open-Meteo is `false`, so a run
    resolved exactly would read as inexact purely because the sweep was cut
    short.

    `complete` stays false until the sweep finishes, so the two facts -- what
    this run is, and how much of it we got -- are recorded separately and
    neither is inferred from the other.
    """
    rows = [(name, res.init_time, res.exact, res.method,
             res.meta.native_step_hours if res.meta else None)
            for name, res in runs.items() if res is not None and res.init_time]
    if not rows:
        return
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.executemany("""
                    INSERT INTO om_run_state
                        (model_name, init_time, exact, method, native_step_hours)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (model_name, init_time) DO UPDATE SET
                        exact             = EXCLUDED.exact,
                        method            = EXCLUDED.method,
                        native_step_hours = EXCLUDED.native_step_hours,
                        last_seen         = now()
                """, rows)
                conn.commit()
    except Exception as exc:
        logger.warning(f"Could not open om_run_state entries: {exc}")


def record_run_complete(model_name: str, resolution, stations: int,
                        rows: int, complete: bool) -> None:
    """Close out a run once the station sweep has finished."""
    if resolution is None or resolution.init_time is None:
        return
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO om_run_state
                        (model_name, init_time, exact, method,
                         stations, rows_written, complete)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (model_name, init_time) DO UPDATE SET
                        stations     = GREATEST(om_run_state.stations, EXCLUDED.stations),
                        rows_written = om_run_state.rows_written + EXCLUDED.rows_written,
                        complete     = om_run_state.complete OR EXCLUDED.complete,
                        last_seen    = now()
                """, (model_name, resolution.init_time, resolution.exact,
                      resolution.method, stations, rows, complete))
                conn.commit()
    except Exception as exc:
        logger.warning(f"Could not close om_run_state for {model_name}: {exc}")


