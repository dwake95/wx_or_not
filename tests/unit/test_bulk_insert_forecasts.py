"""The batched forecast insert that replaced cursor.executemany.

executemany issued one round-trip per row inside a single transaction. At
measured volumes (HRRR 607k rows/hour, NBM 788k) that transaction ran 5-12
minutes, which pinned the xmin horizon against autovacuum and held ACCESS SHARE
on every partition against DDL. The point of this helper is that each batch is
its own committed transaction, so what these tests pin down is the batching and
commit behaviour, not just that rows arrive.
"""

import importlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils import database as DB  # noqa: E402

COLS = DB.FORECAST_COLS


def _rec(i, **over):
    r = {'model_name': 'HRRR', 'init_time': f'2026-12-23T{i % 24:02d}:00Z',
         'valid_time': '2026-12-23T12:00Z', 'lead_time_hours': i,
         'location_lat': 45.6, 'location_lon': -122.6,
         'variable': 'temperature_2m', 'value': float(i), 'units': 'K'}
    r.update(over)
    return r


class FakeCursor:
    """Records every execute_values page and every commit, in order."""

    def __init__(self, rowcount_per_call=None, fail_on_call=None):
        self.calls = []            # list of row-lists, one per execute_values
        self.page_sizes = []
        self.commits = 0
        self.events = []
        self._rowcounts = rowcount_per_call
        self._fail_on = fail_on_call
        self.rowcount = 0
        self.connection = self

    # -- cursor protocol
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    # -- connection protocol (self-referential, so cur.connection.commit works)
    def cursor(self):
        return self

    def commit(self):
        self.commits += 1
        self.events.append('commit')


@pytest.fixture
def patched(monkeypatch):
    """Swap execute_values for a recorder bound to whatever cursor is passed."""
    def fake_execute_values(cur, query, rows, page_size=None):
        cur.calls.append(list(rows))
        cur.page_sizes.append(page_size)
        cur.events.append(f'exec:{len(rows)}')
        n = len(cur.calls)
        if cur._fail_on is not None and n == cur._fail_on:
            raise RuntimeError('deadlock detected')
        if cur._rowcounts is not None:
            cur.rowcount = cur._rowcounts[n - 1]
        else:
            cur.rowcount = len(rows)
    monkeypatch.setattr(DB, 'execute_values', fake_execute_values)
    return fake_execute_values


def run(records, cur, **kw):
    return DB.bulk_insert_forecasts(records, conn=cur, logger=None, **kw)


class TestEmpty:
    def test_empty_list_inserts_nothing(self, patched):
        cur = FakeCursor()
        assert DB.bulk_insert_forecasts([], conn=cur, logger=None) == 0
        assert cur.calls == []
        assert cur.commits == 0

    def test_none_is_treated_as_empty(self, patched):
        cur = FakeCursor()
        assert DB.bulk_insert_forecasts(None, conn=cur, logger=None) == 0
        assert cur.calls == []


class TestColumnOrder:
    def test_dict_records_become_tuples_in_column_order(self, patched):
        cur = FakeCursor()
        run([_rec(1)], cur)
        row = cur.calls[0][0]
        assert row == tuple(_rec(1)[c] for c in COLS)

    def test_column_order_matches_the_insert_statement(self):
        # The tuple order is only correct if it matches the column list in the
        # SQL; a reordering of one without the other silently writes lon into
        # lat. Parse the statement rather than trusting the constant.
        head = DB._FORECAST_INSERT.split('(', 1)[1].split(')', 1)[0]
        in_sql = tuple(c.strip() for c in head.split(','))
        assert in_sql == COLS

    def test_sequence_records_pass_through_unchanged(self, patched):
        cur = FakeCursor()
        tup = ('NAM', 'i', 'v', 3, 1.0, 2.0, 'temperature_2m', 9.0, 'K')
        run([tup], cur)
        assert cur.calls[0][0] == tup

    def test_mixed_dicts_and_tuples_both_land(self, patched):
        cur = FakeCursor()
        tup = ('NAM', 'i', 'v', 3, 1.0, 2.0, 'temperature_2m', 9.0, 'K')
        run([_rec(1), tup], cur)
        assert len(cur.calls[0]) == 2
        assert cur.calls[0][1] == tup


class TestBatching:
    def test_one_commit_per_batch(self, patched):
        cur = FakeCursor()
        run([_rec(i) for i in range(25)], cur, batch_size=10)
        assert [len(c) for c in cur.calls] == [10, 10, 5]
        assert cur.commits == 3

    def test_each_batch_commits_before_the_next_one_executes(self, patched):
        # This ordering IS the fix: if the commits all landed at the end the
        # transaction would still span every batch.
        cur = FakeCursor()
        run([_rec(i) for i in range(25)], cur, batch_size=10)
        assert cur.events == ['exec:10', 'commit',
                              'exec:10', 'commit',
                              'exec:5', 'commit']

    def test_page_size_always_equals_the_chunk_size(self, patched):
        # execute_values reports rowcount for only the LAST page, so a chunk
        # split into several pages under-reports inserts. One page per chunk.
        cur = FakeCursor()
        run([_rec(i) for i in range(25)], cur, batch_size=10)
        assert cur.page_sizes == [10, 10, 5]
        assert cur.page_sizes == [len(c) for c in cur.calls]

    def test_single_batch_when_smaller_than_batch_size(self, patched):
        cur = FakeCursor()
        run([_rec(i) for i in range(5)], cur, batch_size=10)
        assert len(cur.calls) == 1
        assert cur.commits == 1

    def test_exact_multiple_does_not_emit_an_empty_batch(self, patched):
        cur = FakeCursor()
        run([_rec(i) for i in range(20)], cur, batch_size=10)
        assert [len(c) for c in cur.calls] == [10, 10]
        assert cur.commits == 2

    def test_every_record_is_sent_exactly_once(self, patched):
        cur = FakeCursor()
        recs = [_rec(i) for i in range(25)]
        run(recs, cur, batch_size=10)
        sent = [r for call in cur.calls for r in call]
        assert sent == [tuple(r[c] for c in COLS) for r in recs]


class TestRowcount:
    def test_sums_rowcount_across_batches(self, patched):
        cur = FakeCursor(rowcount_per_call=[10, 10, 5])
        assert run([_rec(i) for i in range(25)], cur, batch_size=10) == 25

    def test_conflicts_reduce_the_count(self, patched):
        # ON CONFLICT DO NOTHING: fewer rows inserted than sent.
        cur = FakeCursor(rowcount_per_call=[10, 3, 0])
        assert run([_rec(i) for i in range(25)], cur, batch_size=10) == 13

    def test_negative_rowcount_counts_as_zero(self, patched):
        # psycopg2 reports -1 when a statement yields no count.
        cur = FakeCursor(rowcount_per_call=[-1, 10, 5])
        assert run([_rec(i) for i in range(25)], cur, batch_size=10) == 15


class TestPartialFailure:
    def test_returns_rows_committed_before_the_failure(self, patched):
        # The committed batches are durable; reporting 0 would make the
        # caller's totals understate what is actually in the table.
        cur = FakeCursor(rowcount_per_call=[10, 10, 5], fail_on_call=3)
        assert run([_rec(i) for i in range(25)], cur, batch_size=10) == 20

    def test_does_not_raise(self, patched):
        cur = FakeCursor(fail_on_call=1)
        assert run([_rec(i) for i in range(5)], cur, batch_size=10) == 0

    def test_failure_on_first_batch_commits_nothing(self, patched):
        cur = FakeCursor(fail_on_call=1)
        run([_rec(i) for i in range(25)], cur, batch_size=10)
        assert cur.commits == 0


class TestCollectorsUseIt:
    """The ten grid collectors must route through the helper, not executemany."""

    COLLECTORS = ['ecmwf_collector', 'gefs_collector', 'hrrr_collector',
                  'nbm_collector', 'rap_collector', 'ww3_collector',
                  'ai_models_collector', 'open_meteo_collector',
                  'nam_collector', 'gfs_collector_v2', 'gfs_collector',
                  'hycom_collector']

    @pytest.mark.parametrize('name', COLLECTORS)
    def test_no_executemany_into_model_forecasts(self, name):
        src = (Path(__file__).parent.parent.parent /
               'src' / 'collectors' / f'{name}.py').read_text()
        assert 'cur.executemany' not in src, f'{name} still uses executemany'

    @pytest.mark.parametrize('name', COLLECTORS)
    def test_calls_the_shared_helper(self, name):
        src = (Path(__file__).parent.parent.parent /
               'src' / 'collectors' / f'{name}.py').read_text()
        assert 'bulk_insert_forecasts' in src, f'{name} does not use the helper'

    @pytest.mark.parametrize('name', COLLECTORS)
    def test_the_name_actually_resolves_in_the_module(self, name):
        """Grepping for the name is not enough.

        The first cut of this change inserted the CALL into eight collectors but
        skipped their import line, because the guard that was supposed to add
        the import checked whether the name appeared anywhere in the file -- and
        the call it had just inserted made that true. Every string assertion
        above passed. RAP then died in production with NameError on its next
        cron run. Importing the module is the check that would have caught it.
        """
        mod = importlib.import_module(f'src.collectors.{name}')
        assert hasattr(mod, 'bulk_insert_forecasts'), (
            f'{name} calls bulk_insert_forecasts but never imports it')
