"""Suppression is per condition, not per severity.

The watchdog's docstring has always promised an alert "once per condition per
day". The implementation asked already_sent_today("critical") -- one key for
every critical there is -- so the first critical of a day silenced every
*different* critical until midnight. On 2026-12-18 that swallowed "database
unreachable" and then "model_forecasts: 2,241,331,200 rows - retention is not
bounding the table", both composed and both dropped. The state file held exactly
{"critical": "2026-12-19"}: one bit, for an unbounded set of conditions.

The dedupe therefore has to key on the identity of the condition, which cannot
be the message text: every message carries a live number (free GB, row counts,
hours since the last label), so hashing the text would make each run look novel
and turn a sustained problem back into spam. Each finding carries an explicit
stable key instead, and these tests pin both halves -- a new condition gets
through, a familiar one with fresh numbers does not.
"""
import pytest

from scripts.pipeline_health_alert import condition_keys, prune_state, unsent

TODAY = '2026-12-19'
YESTERDAY = '2026-12-18'

DISK = ('critical', 'disk:/data/weather', '/data/weather: 12.0 GB free')
ROWS = ('critical', 'forecast_rows', 'model_forecasts: 2,408,076,288 rows (est)')
ROWS_LATER = ('critical', 'forecast_rows', 'model_forecasts: 2,511,000,000 rows')
DB = ('critical', 'db_unreachable', 'database unreachable: timeout')
OK = ('ok', 'disk:root', 'root: 90.0 GB free')


def test_a_different_condition_is_not_suppressed():
    """The bug, stated as a test.

    Disk went critical and was emailed. model_forecasts then went critical too.
    Under the old single "critical" key the second was silently dropped.
    """
    state = {'disk:/data/weather': TODAY}
    assert unsent(state, condition_keys([DISK, ROWS]), TODAY) == ['forecast_rows']


def test_the_same_condition_is_suppressed():
    state = {'forecast_rows': TODAY}
    assert unsent(state, condition_keys([ROWS]), TODAY) == []


def test_fresh_numbers_do_not_defeat_suppression():
    """A row count that climbs every half hour must not re-alert every time."""
    state = {'forecast_rows': TODAY}
    assert condition_keys([ROWS]) == condition_keys([ROWS_LATER])
    assert unsent(state, condition_keys([ROWS_LATER]), TODAY) == []


def test_yesterdays_alert_does_not_suppress_today():
    state = {'forecast_rows': YESTERDAY}
    assert unsent(state, condition_keys([ROWS]), TODAY) == ['forecast_rows']


def test_empty_state_sends_everything():
    """A missing or corrupt state file must fail open, never swallow an alert."""
    keys = condition_keys([DISK, ROWS, DB])
    assert unsent({}, keys, TODAY) == keys


def test_only_criticals_are_keyed():
    assert condition_keys([OK, ROWS]) == ['forecast_rows']


def test_a_new_collector_going_down_re_alerts():
    """The down-set is part of the key: 'gfs' silenced is not 'gfs, hrrr'."""
    one = ('critical', 'collectors:gfs', 'collectors aborting on disk space: gfs')
    two = ('critical', 'collectors:gfs,hrrr',
           'collectors aborting on disk space: gfs, hrrr')
    state = {'collectors:gfs': TODAY}
    assert unsent(state, condition_keys([two]), TODAY) == ['collectors:gfs,hrrr']
    assert unsent(state, condition_keys([one]), TODAY) == []


def test_state_does_not_grow_without_bound():
    """Keys carry the down-set and the volume, so the space is open-ended."""
    state = {'forecast_rows': TODAY, 'disk:/data/weather': YESTERDAY,
             'collectors:gfs,hrrr': '2026-01-02', 'db_unreachable': '2025-11-30'}
    kept = prune_state(state, TODAY)
    assert set(kept) == {'forecast_rows', 'disk:/data/weather'}, \
        'yesterday is kept so a condition straddling midnight is not re-sent twice'
