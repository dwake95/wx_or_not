"""What may be dropped from the model_forecasts firehose, and what may not.

model_forecasts takes ~50 GB/day. The design always intended bulk grid data to
be released by dropping whole weekly partitions -- retain_station_forecasts.py
exists precisely so "the rows we must keep have already been copied somewhere no
timer touches" -- but the job that drops them was never written, so the table
reached 2.4 billion rows and the volume had 16 days of runway left.

Dropping 350 GB is unrecoverable, so the decision is a pure function and these
tests are the specification of it. Two interlocks matter more than the age rule:
a partition is never dropped while the station lift has not covered it (that
copy is the only thing standing between a drop and permanent loss), and never
while the lift itself is stale, because a broken lift looks exactly like a
current one from the age rule's point of view.
"""
from datetime import datetime, timedelta, timezone

import pytest

from scripts.prune_model_forecast_partitions import classify

NOW = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)


def part(name, lower, upper, gb=350.0, rows=10**9, is_default=False):
    return {'name': name,
            'lower': datetime(*lower, tzinfo=timezone.utc) if lower else None,
            'upper': datetime(*upper, tzinfo=timezone.utc) if upper else None,
            'bytes': int(gb * 2**30), 'rows': rows, 'is_default': is_default}


OLD = part('w202649', (2026, 11, 30), (2026, 12, 7), gb=7.0, rows=27_771_782)
CURRENT = part('w202650', (2026, 12, 7), (2026, 12, 14))
LIVE = part('w202651', (2026, 12, 14), (2026, 12, 21), gb=268.0)
FUTURE = part('w202652', (2026, 12, 21), (2026, 12, 28), gb=0.0, rows=0)
DEFAULT = part('default', None, None, gb=0.0, rows=0, is_default=True)

LIFTED = NOW - timedelta(hours=1)      # the lift ran an hour ago


def verdicts(parts, keep_days=10, lift_through=LIFTED, now=NOW):
    return {p['name']: v for p, v, _why in
            classify(parts, keep_days, now, lift_through)}


def test_only_fully_aged_partitions_are_dropped():
    v = verdicts([OLD, CURRENT, LIVE, FUTURE, DEFAULT])
    assert v['w202649'] == 'drop'      # ended 12 days ago
    assert v['w202650'] == 'keep'      # ended 5 days ago, inside the window
    assert v['w202651'] == 'keep'      # still being written
    assert v['w202652'] == 'keep'      # pre-created, nothing in it yet
    assert v['default'] == 'keep'


def test_the_default_partition_is_never_dropped():
    """It catches rows outside every range; dropping it makes inserts fail."""
    for keep in (0, 1, 10, 365):
        v = verdicts([DEFAULT], keep_days=keep)
        assert v['default'] == 'keep'


def test_a_future_partition_is_never_dropped_however_small_the_window():
    """Pre-created empty partitions are what the collectors write into next."""
    v = verdicts([FUTURE], keep_days=0)
    assert v['w202652'] == 'keep'


def test_an_unlifted_partition_is_blocked_not_dropped():
    """The interlock. If the copy never covered it, the grid rows are the only
    copy there is, and age is irrelevant."""
    v = verdicts([OLD], lift_through=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert v['w202649'] == 'blocked'


def test_a_lift_that_never_ran_blocks_everything():
    v = verdicts([OLD, CURRENT], lift_through=None)
    assert v['w202649'] == 'blocked'
    assert v['w202650'] == 'keep'


def test_lift_covering_exactly_the_upper_bound_is_enough():
    v = verdicts([OLD], lift_through=OLD['upper'])
    assert v['w202649'] == 'drop'


def test_a_lift_one_second_short_blocks():
    v = verdicts([OLD], lift_through=OLD['upper'] - timedelta(seconds=1))
    assert v['w202649'] == 'blocked'


def test_keep_days_zero_still_respects_the_lift_and_the_live_partition():
    """The paranoid case: someone passes --keep-days 0 by hand."""
    v = verdicts([OLD, CURRENT, LIVE, FUTURE, DEFAULT], keep_days=0)
    assert v['w202651'] == 'keep', 'dropped the partition being written to'
    assert v['w202652'] == 'keep'
    assert v['default'] == 'keep'


def test_reasons_are_always_given():
    for _p, verdict, why in classify([OLD, CURRENT, LIVE, FUTURE, DEFAULT],
                                     10, NOW, LIFTED):
        assert why and isinstance(why, str), f'{verdict} with no reason'


@pytest.mark.parametrize('keep_days', [1, 3, 7, 10, 14, 30])
def test_the_newest_populated_partition_is_never_dropped(keep_days):
    """Whatever the window, the week being written must survive it."""
    v = verdicts([OLD, CURRENT, LIVE], keep_days=keep_days)
    assert v['w202651'] == 'keep'
