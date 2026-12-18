#!/usr/bin/env python3
"""
Step 3's spot-check: 10 hindcast rows read from the source parquet on the NAS,
compared row by row with what the database now holds.

The parquet is the authority. Its valid_time is timestamp[ns] with no zone,
naive by storage but UTC by construction (the hindcast fetchers wrote UTC), so
a stored row is correct only if its valid_time equals the parquet instant read
as UTC. Rows are taken from across the span and from more than one model, so a
correction that worked for PST but not PDT cannot pass.
"""
import sys
from pathlib import Path

import pyarrow.parquet as pq
from loguru import logger

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from src.utils.database import get_db_connection  # noqa: E402

PAIRS_DIR = Path('/mnt/nas/weather-data/hindcast/pairs')
N_PER_MODEL = 5
MODELS = ['GFS', 'HRRR']


def sample(model):
    """Rows from the head and the tail of the file: a PDT date and a PST one."""
    t = pq.read_table(PAIRS_DIR / f'{model}.parquet',
                      columns=['station', 'valid_time', 'lead_h'])
    n = t.num_rows
    idx = [0, 1, n // 3, 2 * n // 3, n - 1][:N_PER_MODEL]
    out = []
    for i in idx:
        row = t.slice(i, 1).to_pylist()[0]
        out.append((row['station'], row['valid_time'], int(row['lead_h'])))
    return out


def main():
    bad = 0
    checked = 0
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
            for model in MODELS:
                for station, vt, lead in sample(model):
                    # vt is a naive datetime standing for a UTC instant.
                    # Nearest row rather than an exact match, so a row that
                    # is still shifted reports its offset instead of just
                    # going missing.
                    cur.execute("""
                        SELECT valid_time,
                               extract(epoch FROM
                                   valid_time - (%s AT TIME ZONE 'UTC')) / 3600.0
                          FROM lattice_cases
                         WHERE source = 'hindcast'
                           AND station_id = %s
                           AND lead_time_hours = %s
                           AND valid_time BETWEEN (%s AT TIME ZONE 'UTC') - interval '12 hours'
                                              AND (%s AT TIME ZONE 'UTC') + interval '12 hours'
                         ORDER BY abs(extract(epoch FROM
                                   valid_time - (%s AT TIME ZONE 'UTC')))
                         LIMIT 1
                    """, (vt, station, lead, vt, vt, vt))
                    got = cur.fetchone()
                    checked += 1
                    if got is None:
                        bad += 1
                        logger.error(
                            f"{model} {station} lead {lead}: no row within 12 h "
                            f"of {vt} UTC -- this pair never loaded, or it is "
                            "shifted further than the search window")
                    elif abs(got[1]) > 1e-6:
                        bad += 1
                        logger.error(
                            f"{model} {station:>6} lead {lead:>3}: stored "
                            f"{got[0]:%Y-%m-%d %H:%M}Z is {got[1]:+.2f} h from "
                            f"parquet {vt:%Y-%m-%d %H:%M}Z")
                    else:
                        logger.success(
                            f"{model} {station:>6} lead {lead:>3}: "
                            f"{got[0]:%Y-%m-%d %H:%M}Z matches parquet "
                            f"{vt:%Y-%m-%d %H:%M}Z")
    logger.info(f"{checked - bad}/{checked} rows match the source parquet")
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
