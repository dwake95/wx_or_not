"""
The hindcast loader must store UTC instants, whatever the session's zone.

scripts/ingest_hindcast_pairs.py converts pairs parquet to CSV and COPYs it
into a timestamptz column. The parquet's valid_time is timestamp[ns] -- naive,
and semantically UTC -- and pyarrow renders it without a zone marker:

    2024-04-01 01:00:00.000000000

COPY then resolves that naive text in the SESSION's TimeZone. This server runs
America/Los_Angeles, so every hindcast row landed 7 or 8 hours late depending
on daylight saving. These tests fail on the unfixed loader and on the
uncorrected rows; that is the point of them.
"""
import importlib.util
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PAIRS = Path('/mnt/nas/weather-data/hindcast/pairs')


def _dsn():
    for line in (REPO / '.env').read_text().splitlines():
        if line.startswith('DATABASE_URL='):
            return line.split('=', 1)[1].strip().strip('"').strip("'")
    pytest.skip('DATABASE_URL not in .env')


def _loader():
    """Import the loader without executing its __main__ path."""
    spec = importlib.util.spec_from_file_location(
        'ingest_hindcast_pairs', REPO / 'scripts' / 'ingest_hindcast_pairs.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def conn():
    psycopg2 = pytest.importorskip('psycopg2')
    c = psycopg2.connect(_dsn())
    yield c
    c.rollback()
    c.close()


def test_known_pair_stored_as_utc(conn):
    """A known pair's stored valid_time equals the source instant in UTC.

    Step 3's regression test: the source parquet says SAN at 2024-04-01
    01:00:00 UTC with lead 1 h, so lattice_cases must hold that instant and
    not 08:00.
    """
    pq = pytest.importorskip('pyarrow.parquet')
    if not (PAIRS / 'GFS.parquet').exists():
        pytest.skip('NAS pairs not mounted')

    t = pq.read_table(PAIRS / 'GFS.parquet',
                      columns=['station', 'valid_time', 'lead_h']).slice(0, 1)
    row = t.to_pylist()[0]
    # Naive in the file, UTC by construction upstream in build_pairs.py.
    source_utc = row['valid_time'].replace(tzinfo=timezone.utc)

    with conn.cursor() as cur:
        cur.execute("SET statement_timeout='120s'")
        cur.execute("""
            SELECT valid_time
            FROM lattice_cases
            WHERE source = 'hindcast'
              AND station_id = %s
              AND lead_time_hours = %s
              AND canon_variable = 'wind_speed_10m'
              AND valid_time BETWEEN %s::timestamptz - interval '12 hours'
                                 AND %s::timestamptz + interval '12 hours'
            ORDER BY valid_time
            LIMIT 1
        """, (row['station'], int(row['lead_h']), source_utc, source_utc))
        got = cur.fetchone()

    assert got is not None, 'known pair missing from lattice_cases'
    assert got[0] == source_utc, (
        f'stored {got[0].astimezone(timezone.utc)} != source {source_utc}; '
        'hindcast rows are shifted by the session zone'
    )


def test_loader_copy_preserves_utc_under_a_nonutc_session(conn, tmp_path,
                                                          monkeypatch):
    """to_csv + COPY must round-trip a UTC instant from a non-UTC session.

    Step 2's regression test. The session is deliberately set to
    America/Los_Angeles: a correct loader is immune to it, because the CSV
    carries an explicit zone. This is the check the original code could not
    pass.
    """
    pa = pytest.importorskip('pyarrow')
    pq = pytest.importorskip('pyarrow.parquet')
    mod = _loader()

    instant = datetime(2024, 4, 1, 1, 0, 0, tzinfo=timezone.utc)
    naive = instant.replace(tzinfo=None)

    cols = {
        'station': pa.array(['SAN'], pa.string()),
        'valid_time': pa.array([naive], pa.timestamp('ns')),
        'lead_h': pa.array([1.0], pa.float64()),
    }
    for v in mod.PAIR_VARIABLES.values():
        cols[v[0]] = pa.array([1.0], pa.float64())
        cols[v[1]] = pa.array([1.0], pa.float64())
    table = pa.table(cols)

    src = tmp_path / 'pairs'
    src.mkdir()
    work = tmp_path / 'work'
    work.mkdir()  # to_csv writes here; stage() is what normally creates it
    pq.write_table(table, src / 'TESTMODEL.parquet')
    monkeypatch.setattr(mod, 'PAIRS_DIR', src)
    monkeypatch.setattr(mod, 'WORK_DIR', work)

    path, n = mod.to_csv('TESTMODEL')
    assert n == 1

    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'America/Los_Angeles'")
        cur.execute('CREATE TEMP TABLE t_stage (station varchar(10), '
                    'valid_time timestamptz, lead_h double precision, '
                    'model varchar(30))')
        with open(path) as fh:
            cur.copy_expert(
                'COPY t_stage (station, valid_time, lead_h, model) '
                'FROM STDIN WITH CSV',
                # Only the first four columns matter here.
                _FirstColumns(fh, 4))
        cur.execute('SELECT valid_time FROM t_stage')
        stored = cur.fetchone()[0]

    assert stored == instant, (
        f'COPY stored {stored.astimezone(timezone.utc)} for a source instant '
        f'of {instant}: the CSV carries no zone marker, so the session zone '
        'silently moved it'
    )


class _FirstColumns:
    """Feed COPY only the leading columns of each CSV line."""

    def __init__(self, fh, n):
        self._fh = fh
        self._n = n

    def read(self, size=-1):
        return ''.join(self._trim(line) for line in self._fh)

    def readline(self, size=-1):
        line = self._fh.readline()
        return self._trim(line) if line else ''

    def _trim(self, line):
        return ','.join(line.rstrip('\n').split(',')[:self._n]) + '\n'
