"""P2-4: the completeness verdict rule.

The rule has three edges that are easy to get backwards, and all three decide
whether a figure is allowed to count as evidence. They are pinned here rather
than left inside a reporting loop.
"""
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    'p2_coverage',
    Path(__file__).resolve().parents[2] / 'scripts' / 'p2_coverage.py')
p2 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p2)


class TestVerdict:
    def test_a_full_model_on_the_new_path_passes(self):
        assert p2.verdict_for(99.0, 'new', True) == 'PASS'

    def test_a_short_model_on_the_new_path_fails(self):
        assert p2.verdict_for(80.0, 'new', True) == 'FAIL'

    def test_a_short_model_on_the_old_path_only_warns(self):
        """A grid-lift model CANNOT reach the floor however healthy it is --
        the old collectors fetch a hand-picked slice of the published leads
        (GFS fetched 6 of 209). Failing it would be failing it for the thing
        P2-3 is fixing, and a check that is red for a known reason stops being
        read."""
        assert p2.verdict_for(2.65, 'old', True) == 'WARN'

    def test_a_full_model_passes_on_either_path(self):
        """Being on the old path is not itself a finding."""
        assert p2.verdict_for(96.0, 'old', True) == 'PASS'

    def test_an_untrusted_denominator_is_never_scored(self):
        """UNSCORED is checked FIRST, and that order matters.

        P2-2's rule: a denominator the vendor never stated is not a
        denominator. Testing the percentage first would hand a free PASS to
        exactly the models whose figures mean the least -- the ones whose
        published_* was inferred from our own delivery, where high coverage is
        guaranteed by construction.
        """
        assert p2.verdict_for(100.0, 'new', False) == 'UNSCORED'
        assert p2.verdict_for(0.0, 'new', False) == 'UNSCORED'
        assert p2.verdict_for(50.0, 'old', False) == 'UNSCORED'

    def test_the_floor_is_inclusive(self):
        assert p2.verdict_for(95.0, 'new', True) == 'PASS'
        assert p2.verdict_for(94.99, 'new', True) == 'FAIL'


class TestLeadBand:
    @pytest.mark.parametrize('lead,band', [
        (0, '00-24'), (24, '00-24'),
        (25, '24-72'), (72, '24-72'),
        (73, '72-120'), (120, '72-120'),
        (121, '120+'), (384, '120+'),
    ])
    def test_bands_match_coverage_before(self, lead, band):
        assert p2.lead_band(lead) == band

    def test_the_bands_leave_no_gap(self):
        seen = {p2.lead_band(h) for h in range(0, 400)}
        assert seen == {'00-24', '24-72', '72-120', '120+'}
