"""The native-step detector, against series whose true step is known.

The detector went through two wrong versions and both failures are pinned here
as tests, because both would read as plausible output:

  * second differences with a tolerance, defeated by the API's 0.1 C rounding
    (a rounded straight line has second differences of +/-0.1);
  * treating an all-null window as "native hourly", which concluded ICON global
    was hourly to 384 h when it stops at 168 and the API nulls the rest.
"""

import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location(
    'probe_native_step', ROOT / 'scripts' / 'probe_native_step.py')
probe_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe_mod)


def interpolated(anchors, step, round_to=0.1):
    """An hourly series built by linear fill between anchors, then rounded."""
    out = []
    for i in range(len(anchors) - 1):
        a, b = anchors[i], anchors[i + 1]
        for k in range(step):
            v = a + (b - a) * k / step
            out.append(round(v / round_to) * round_to)
    out.append(anchors[-1])
    return out


class TestLerpMatchRate:
    def test_a_three_hourly_fill_matches_almost_everywhere(self):
        vals = interpolated([5.0, 8.3, 6.1, 9.7, 4.2, 7.8, 11.0, 3.3], step=3)
        rate, offset, n = probe_mod.lerp_match_rate(vals, 0, len(vals), 3)
        assert n >= 10
        assert rate >= 0.95

    def test_rounding_does_not_defeat_it(self):
        """The failure that killed the second-difference version."""
        vals = interpolated([0.0, 1.7, 3.1, 0.4, 2.2], step=3, round_to=0.1)
        rate, _, _ = probe_mod.lerp_match_rate(vals, 0, len(vals), 3)
        assert rate >= 0.95

    def test_a_three_hourly_fill_does_not_look_two_hourly(self):
        vals = interpolated([5.0, 8.3, 6.1, 9.7, 4.2, 7.8, 11.0, 3.3], step=3)
        rate2, _, _ = probe_mod.lerp_match_rate(vals, 0, len(vals), 2)
        assert rate2 < probe_mod.LERP_CONFIRM

    def test_native_looking_data_does_not_match_a_fill(self):
        """A curved series must not read as interpolated at any step."""
        import math
        vals = [round(10 + 6 * math.sin(i / 3.0) + 2 * math.sin(i / 1.3), 1)
                for i in range(48)]
        for step in probe_mod.CANDIDATE_STEPS:
            rate, _, _ = probe_mod.lerp_match_rate(vals, 0, len(vals), step)
            assert rate < probe_mod.LERP_CONFIRM, step

    def test_nones_are_skipped_not_counted_as_matches(self):
        vals = [1.0, None, 3.0, None, 5.0, None, 7.0]
        rate, _, n = probe_mod.lerp_match_rate(vals, 0, len(vals), 2)
        assert n == 0
        assert rate == 0.0


class TestWindowStep:
    def test_an_all_null_window_is_not_hourly(self):
        """The bug that made ICON global look hourly to 384 h."""
        step, rate, n = probe_mod.window_step([None] * 24, 0, 24)
        assert step is None
        assert n == 0

    def test_a_mostly_null_window_is_not_judged(self):
        vals = [1.0, 2.0, 3.0] + [None] * 21
        step, _, _ = probe_mod.window_step(vals, 0, 24)
        assert step is None

    def test_a_curved_window_is_native_hourly(self):
        import math
        vals = [round(10 + 6 * math.sin(i / 3.0), 1) for i in range(24)]
        step, rate, n = probe_mod.window_step(vals, 0, 24)
        assert step == 1
        assert rate is None

    def test_a_three_hourly_window_is_detected(self):
        vals = interpolated([5.0, 8.3, 6.1, 9.7, 4.2, 7.8, 11.0, 3.3, 6.6], step=3)
        step, rate, n = probe_mod.window_step(vals, 0, 24)
        assert step == 3
        assert rate >= probe_mod.LERP_CONFIRM

    def test_a_small_sample_cannot_declare_a_step(self):
        """Why MIN_TESTED exists: smooth weather matches a 2-hourly fill by luck."""
        vals = interpolated([5.0, 5.2, 5.4], step=2)        # 5 hours, 2 tested
        step, _, n = probe_mod.window_step(vals, 0, len(vals))
        assert step == 1
        assert n < probe_mod.MIN_TESTED


class TestProbeConversions:
    def test_window_offset_is_measured_from_the_window_start_not_the_run_hour(
            self, monkeypatch):
        """An evening run gives a positive offset; the run's hour alone does not.

        A 2026-12-22 18Z run against a window starting 2026-12-23 00Z is 6 h,
        not 18. The first version used the hour and overstated every max lead.
        """
        times = [f'2026-12-23T{h:02d}:00' for h in range(24)]
        vals = [10.0 + h * 0.3 for h in range(24)]
        monkeypatch.setattr(probe_mod, 'fetch_series',
                            lambda s, m, d: (times, vals))
        init = datetime(2026, 12, 22, 18, tzinfo=timezone.utc)
        res = probe_mod.probe('X', 'x', 1, None, init_time=init)
        assert res['window_offset_hours'] == 6
        assert res['max_lead_lower_bound_h'] == 23 + 6

    def test_a_same_day_run_gives_a_negative_offset(self, monkeypatch):
        times = [f'2026-12-23T{h:02d}:00' for h in range(24)]
        vals = [10.0] * 24
        monkeypatch.setattr(probe_mod, 'fetch_series',
                            lambda s, m, d: (times, vals))
        init = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
        res = probe_mod.probe('X', 'x', 1, None, init_time=init)
        assert res['window_offset_hours'] == -12

    def test_no_run_time_means_no_lead_claim(self, monkeypatch):
        times = [f'2026-12-23T{h:02d}:00' for h in range(24)]
        monkeypatch.setattr(probe_mod, 'fetch_series',
                            lambda s, m, d: (times, [10.0] * 24))
        res = probe_mod.probe('X', 'x', 1, None, init_time=None)
        assert res['max_lead_lower_bound_h'] is None
        assert res['run_init'] is None

    def test_trailing_nulls_do_not_extend_the_served_range(self, monkeypatch):
        times = [f'2026-12-23T{h:02d}:00' for h in range(48)]
        vals = [10.0] * 24 + [None] * 24
        monkeypatch.setattr(probe_mod, 'fetch_series',
                            lambda s, m, d: (times, vals))
        init = datetime(2026, 12, 23, 0, tzinfo=timezone.utc)
        res = probe_mod.probe('X', 'x', 2, None, init_time=init)
        assert res['last_lead_served'] == 23
        assert res['nulls'] == 24
        assert res['max_lead_lower_bound_h'] == 23
