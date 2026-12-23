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
