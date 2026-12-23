"""Database connection utilities."""
import psycopg2
from psycopg2.extras import RealDictCursor, execute_values
from contextlib import contextmanager
from src.config import settings

try:  # loguru is the project-wide logger, but this module must import without it
    from loguru import logger as _module_logger
except ImportError:  # pragma: no cover
    _module_logger = None

@contextmanager
def get_db_connection():
    """Context manager for database connections."""
    conn = psycopg2.connect(settings.database_url)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

@contextmanager
def get_db_cursor(dict_cursor=False):
    """Context manager for database cursors."""
    with get_db_connection() as conn:
        cursor_factory = RealDictCursor if dict_cursor else None
        cur = conn.cursor(cursor_factory=cursor_factory)
        try:
            yield cur
        finally:
            cur.close()


# ---------------------------------------------------------------------------
# Bulk insert into model_forecasts
# ---------------------------------------------------------------------------

FORECAST_COLS = ('model_name', 'init_time', 'valid_time', 'lead_time_hours',
                 'location_lat', 'location_lon', 'variable', 'value', 'units')

_FORECAST_INSERT = """
    INSERT INTO model_forecasts (
        model_name, init_time, valid_time, lead_time_hours,
        location_lat, location_lon, variable, value, units
    ) VALUES %s
    ON CONFLICT (model_name, init_time, valid_time, location_lat, location_lon, variable)
    DO NOTHING
"""


def bulk_insert_forecasts(records, batch_size=10000, logger=None,
                          conn=None, label=''):
    """
    Insert forecast rows into model_forecasts in bounded, committed batches.

    Replaces cursor.executemany, which issues one server round-trip PER ROW and
    holds ONE transaction open for the whole call. At collector volumes that is
    not merely slow, it is operationally harmful:

      - HRRR writes ~607k rows per forecast hour, NBM ~788k. Measured on
        2026-12-23 those single executemany calls ran 295 s and ~700 s.
      - For that entire time the transaction pins the xmin horizon, so
        autovacuum cannot reclaim dead tuples anywhere in the database.
        model_forecasts_w202651 sat on 4.49M dead tuples for three days.
      - It also holds ACCESS SHARE on every partition for the duration, so any
        ALTER TABLE on the parent waits behind it -- the reason adding a column
        to a 17-partition parent could not get its lock.

    Committing per batch bounds both: each transaction lives for one batch, and
    the xmin horizon advances between batches.

    `records` may be dicts keyed by FORECAST_COLS, or sequences already in
    FORECAST_COLS order.

    Returns the number of rows actually inserted (conflicts excluded). On error,
    returns the count committed before the failure rather than claiming zero --
    those rows are durable and the caller's totals should reflect them. Re-running
    is safe: ON CONFLICT DO NOTHING makes a partial run idempotent.

    Pass `conn` to reuse a caller's connection; otherwise one is opened and closed.
    """
    log = logger or _module_logger
    if not records:
        if log:
            log.warning(f"No records to save{' for ' + label if label else ''}")
        return 0

    prefix = f"{label}: " if label else ""

    def _run(cur):
        inserted = 0
        total = len(records)
        try:
            for i in range(0, total, batch_size):
                chunk = records[i:i + batch_size]
                rows = [tuple(r[c] for c in FORECAST_COLS)
                        if isinstance(r, dict) else tuple(r)
                        for r in chunk]
                # page_size MUST equal the chunk size. execute_values splits the
                # chunk into pages and issues one statement per page, and
                # cur.rowcount then reports only the LAST page -- so a 50k chunk
                # at page_size 10k under-reports inserts by 5x. One page per
                # chunk keeps rowcount meaningful.
                execute_values(cur, _FORECAST_INSERT, rows, page_size=len(rows))
                cur.connection.commit()
                inserted += max(cur.rowcount, 0)
                done = min(i + batch_size, total)
                if log and ((i // batch_size) % 20 == 0 or done >= total):
                    log.info(f"  {prefix}committed {done:,}/{total:,} rows")
            return inserted
        except Exception as e:
            if log:
                log.error(f"{prefix}database error after {inserted:,} rows committed: {e}")
            return inserted

    if conn is not None:
        with conn.cursor() as cur:
            inserted = _run(cur)
    else:
        with get_db_connection() as conn_:
            with conn_.cursor() as cur:
                inserted = _run(cur)

    if log:
        log.info(f"{prefix}Saved {inserted:,} records to database")
    return inserted
