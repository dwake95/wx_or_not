"""
Unit tests for system health check.

These are lightweight integration tests that verify the health check
functions work correctly with the actual database and file system.
"""
import pytest
from unittest.mock import Mock, patch, MagicMock
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Import health check functions
import sys
sys.path.insert(0, str(Path(__file__).parent.parent.parent))


class TestDatabaseConnectivity:
    """Test database connection health checks."""

    @patch('scripts.system_health_check.get_db_connection')
    def test_successful_connection(self, mock_get_db):
        """Database connection succeeds."""
        from scripts.system_health_check import check_database_connectivity

        # Mock successful connection and query
        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_cursor.fetchone.return_value = (1,)
        mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
        mock_get_db.return_value.__enter__.return_value = mock_conn

        status, message = check_database_connectivity()

        assert status is True
        assert "successful" in message.lower()

    @patch('scripts.system_health_check.get_db_connection')
    def test_connection_failure(self, mock_get_db):
        """Database connection fails."""
        from scripts.system_health_check import check_database_connectivity

        # Simulate connection error
        mock_get_db.side_effect = Exception("Connection refused")

        status, message = check_database_connectivity()

        assert status is False
        assert "refused" in message.lower() or "error" in message.lower()


class TestDiskSpace:
    """Test disk space monitoring."""

    @patch('scripts.system_health_check.psutil.disk_usage')
    @patch('scripts.system_health_check.Path.exists')
    def test_adequate_space(self, mock_exists, mock_disk_usage):
        """Sufficient disk space on all mounts."""
        from scripts.system_health_check import check_disk_space

        mock_exists.return_value = True

        # Mock 150 GB free on local, 200 GB on NAS
        local_usage = Mock()
        local_usage.free = 150 * 1024**3

        nas_usage = Mock()
        nas_usage.free = 200 * 1024**3

        mock_disk_usage.side_effect = [local_usage, nas_usage]

        status, message = check_disk_space()

        assert status is True
        assert "adequate" in message.lower() or "pass" in message.lower()

    @patch('scripts.system_health_check.psutil.disk_usage')
    @patch('scripts.system_health_check.Path.exists')
    def test_low_local_space(self, mock_exists, mock_disk_usage):
        """Low disk space on local storage (< 50 GB)."""
        from scripts.system_health_check import check_disk_space

        mock_exists.return_value = True

        # Mock 30 GB free on local (below 50 GB threshold)
        local_usage = Mock()
        local_usage.free = 30 * 1024**3

        nas_usage = Mock()
        nas_usage.free = 200 * 1024**3

        mock_disk_usage.side_effect = [local_usage, nas_usage]

        status, message = check_disk_space()

        assert status is False
        assert "local" in message.lower()


class TestBasicHealthChecks:
    """Basic integration tests for health check functions."""

    def test_health_check_functions_exist(self):
        """Verify all health check functions are importable."""
        from scripts.system_health_check import (
            check_database_connectivity,
            check_data_freshness,
            check_disk_space,
            check_verification_status,
            generate_health_report,
        )

        # All functions should be callable
        assert callable(check_database_connectivity)
        assert callable(check_data_freshness)
        assert callable(check_disk_space)
        assert callable(check_verification_status)
        assert callable(generate_health_report)

    def test_health_check_returns_tuple(self):
        """Health check functions return (bool, str) tuples."""
        from scripts.system_health_check import check_database_connectivity

        result = check_database_connectivity()

        # Should return tuple of (status, message)
        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], bool)
        assert isinstance(result[1], str)


class TestHealthCheckIntegration:
    """Integration tests that run against actual system (when possible)."""

    @pytest.mark.integration
    def test_real_database_check(self):
        """Test database check against real database (if available)."""
        from scripts.system_health_check import check_database_connectivity

        try:
            status, message = check_database_connectivity()
            # Should return a boolean and a message
            assert isinstance(status, bool)
            assert len(message) > 0
        except Exception as e:
            pytest.skip(f"Database not available: {e}")

    @pytest.mark.integration
    def test_real_disk_check(self):
        """Test disk space check against real filesystem."""
        from scripts.system_health_check import check_disk_space

        try:
            status, message = check_disk_space()
            # Should return a boolean and a message
            assert isinstance(status, bool)
            assert len(message) > 0
        except Exception as e:
            pytest.skip(f"Disk check failed: {e}")


if __name__ == '__main__':
    pytest.main([__file__, '-v'])


# --- init_time trust (P2-3) --------------------------------------------------

class _TrustCursor:
    """Minimal cursor returning one (trusted, total) pair."""

    def __init__(self, trusted, total):
        self._row = (trusted, total)

    def execute(self, *a, **k):
        pass

    def fetchone(self):
        return self._row


def _check_pipeline_module():
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent.parent
    spec = importlib.util.spec_from_file_location(
        'check_pipeline_for_tests', root / 'scripts' / 'health' / 'check_pipeline.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestInitTimeTrust:
    """It must warn, never fail: filtering live serving on trust stops picks."""

    def test_a_clean_window_passes(self):
        m = _check_pipeline_module()
        res = m.check_init_time_trust(_TrustCursor(1000, 1000))
        assert len(res) == 1
        assert res[0]['status'] == 'OK'
        assert res[0]['measured']['pct'] == 100.0

    def test_a_contaminated_window_warns_and_does_not_fail(self):
        m = _check_pipeline_module()
        res = m.check_init_time_trust(_TrustCursor(273, 1000))
        assert res[0]['status'] == 'WARN'
        assert res[0]['measured']['pct'] == 27.3

    def test_it_says_pairing_is_unaffected(self):
        """The distinction that matters: valid_time came from the response."""
        m = _check_pipeline_module()
        res = m.check_init_time_trust(_TrustCursor(0, 1000))
        assert 'valid_time comes' in res[0]['detail']
        assert 'by lead' in res[0]['detail']

    def test_an_empty_window_is_not_a_zero_percent_failure(self):
        m = _check_pipeline_module()
        res = m.check_init_time_trust(_TrustCursor(0, 0))
        assert res[0]['status'] == 'OK'

    def test_the_floor_boundary_passes(self):
        m = _check_pipeline_module()
        res = m.check_init_time_trust(_TrustCursor(900, 1000))
        assert res[0]['status'] == 'OK'

    def test_the_check_is_registered(self):
        m = _check_pipeline_module()
        assert m.check_init_time_trust in m.CHECKS


class _RangeCursor:
    """Cursor returning a (count, latest_init) pair per execute, in order."""

    def __init__(self, rows):
        self._rows = list(rows)
        self._next = None

    def execute(self, *a, **k):
        self._next = self._rows.pop(0)

    def fetchone(self):
        return self._next


class TestPointStoreLeadRange:
    """The table the first quarantine missed."""

    def test_clean_point_store_passes_for_every_model(self):
        m = _check_pipeline_module()
        res = m.check_point_store_lead_range(
            _RangeCursor([(0, None)] * len(m.POINT_LEAD_LIMIT)))
        assert len(res) == len(m.POINT_LEAD_LIMIT)
        assert all(r['status'] == 'OK' for r in res)

    def test_rows_past_the_range_fail(self):
        from datetime import datetime, timezone
        m = _check_pipeline_module()
        latest = datetime(2026, 12, 22, 20, tzinfo=timezone.utc)
        rows = [(425470, latest)] + [(0, None)] * (len(m.POINT_LEAD_LIMIT) - 1)
        res = m.check_point_store_lead_range(_RangeCursor(rows))
        failed = [r for r in res if r['status'] == 'FAIL']
        assert len(failed) == 1
        assert failed[0]['measured']['rows'] == 425470

    def test_both_limits_match_the_measured_ranges(self):
        """48 h and 102 h are confirmed twice: roster and probe_native_step."""
        m = _check_pipeline_module()
        assert m.POINT_LEAD_LIMIT == {'CMC_HRDPS': 48, 'MF_ARPEGE_WORLD': 102}

    def test_the_check_is_registered(self):
        m = _check_pipeline_module()
        assert m.check_point_store_lead_range in m.CHECKS


class _CoverageCursor:
    """Cursor for check_expected_case_coverage.

    First execute() is the to_regclass probe, second returns the summary rows.
    """

    COLS = ('model_name', 'path', 'expected', 'collected', 'out_of_domain',
            'missing', 'pct_present', 'denominator_trusted', 'verdict',
            'age_hours')

    def __init__(self, rows, table_exists=True):
        self._rows = rows
        self._exists = table_exists
        self._n = 0

    def execute(self, *a, **k):
        self._n += 1

    def fetchone(self):
        return ('p2_coverage_summary' if self._exists else None,)

    def fetchall(self):
        return self._rows


def _cov_row(model, age_hours, pct=99.8, path='new', verdict='PASS'):
    return (model, path, 620730, 619726, 0, 1004, pct, True, verdict,
            age_hours)


def _finding(out, name):
    return next((f for f in out if f['check'] == name), None)


class TestCoverageFreshness:
    """The freshness check asks whether the PRODUCER stopped.

    It used to take max(age) -- the oldest row -- but p2_coverage.py upserts one
    row per model it finds in the window, so a model that stops delivering
    leaves its last row behind to age forever. On 2026-12-24 one stale HYCOM row
    (34.0 h, left from the day before while its cron was disabled) failed this
    check even though the producer had run 1.2 h earlier.
    """

    def _run(self, rows):
        m = _check_pipeline_module()
        return m.check_expected_case_coverage(_CoverageCursor(rows))

    def test_a_recent_run_is_fresh(self):
        out = self._run([_cov_row('GFS', 1.2), _cov_row('HRRR', 1.2)])
        assert _finding(out, 'expected_case_coverage[freshness]')['status'] == 'OK'

    def test_one_stale_row_does_not_fail_freshness(self):
        # The exact 2026-12-24 shape: producer ran 1.2 h ago, HYCOM left over.
        out = self._run([_cov_row('GFS', 1.2), _cov_row('HYCOM', 34.0)])
        assert _finding(out, 'expected_case_coverage[freshness]')['status'] == 'OK'

    def test_a_stale_row_is_still_reported_separately(self):
        out = self._run([_cov_row('GFS', 1.2), _cov_row('HYCOM', 34.0)])
        f = _finding(out, 'expected_case_coverage[stale_rows]')
        assert f['status'] == 'WARN'
        assert 'HYCOM' in f['detail']

    def test_a_genuinely_stopped_producer_still_fails(self):
        # Every row old: nothing refreshed anything, which IS the failure.
        out = self._run([_cov_row('GFS', 34.0), _cov_row('HRRR', 34.5)])
        assert _finding(out, 'expected_case_coverage[freshness]')['status'] == 'FAIL'

    def test_no_stale_warning_when_every_row_was_refreshed(self):
        out = self._run([_cov_row('GFS', 1.2), _cov_row('HRRR', 1.3)])
        assert _finding(out, 'expected_case_coverage[stale_rows]')['status'] == 'OK'

    def test_small_spread_within_one_run_is_not_stale(self):
        # A long producer run spreads its own rows; 2 h of slack covers it.
        out = self._run([_cov_row('GFS', 1.0), _cov_row('HRRR', 2.5)])
        assert _finding(out, 'expected_case_coverage[stale_rows]')['status'] == 'OK'

    def test_the_boundary_is_exclusive(self):
        m = _check_pipeline_module()
        assert m.P2_COVERAGE_STALE_ROW_HOURS == 2.0
        out = self._run([_cov_row('GFS', 1.0),
                         _cov_row('HRRR', 1.0 + 2.0 + 0.01)])
        assert _finding(out, 'expected_case_coverage[stale_rows]')['status'] == 'WARN'

    def test_empty_summary_still_warns(self):
        m = _check_pipeline_module()
        out = m.check_expected_case_coverage(_CoverageCursor([]))
        assert any('empty' in str(f['detail']) for f in out)
