"""P1-3.2: the recent-best and skill-weighted-blend baselines.

These are committed at serve time, before the outcome exists, which is the only
thing that makes them evidence rather than reconstruction. The DOE hindcast
credited model selection with 0.3 of a 12.7 point gain, so
selector-against-corrected-blend is the comparison that decides whether the
ranker earns its place -- which means getting the blend's arithmetic and its
exclusions right matters as much as recording it at all.
"""
import math

import pytest

from src.ml.pick_log import _recent_best_and_blend, _usable_mae


def _cand(model, mae, corrected, raw=None, eligible=True):
    return {'model': model, 'mae_7d': mae, 'corrected_value': corrected,
            'forecast_value': raw if raw is not None else corrected,
            'eligible': eligible}


class TestUsableMae:
    def test_accepts_a_positive_finite_mae(self):
        assert _usable_mae({'mae_7d': 1.5}) == 1.5

    @pytest.mark.parametrize('bad', [None, float('nan'), float('inf'), 0.0, -1.0])
    def test_rejects_what_cannot_carry_a_weight(self, bad):
        # NaN is the common one: a model with no verified history has no
        # mae_7d. Zero is the dangerous one -- in an inverse-MAE blend it
        # would take infinite weight and silently become the whole blend.
        assert _usable_mae({'mae_7d': bad}) is None

    def test_rejects_a_non_numeric_mae(self):
        assert _usable_mae({'mae_7d': 'n/a'}) is None


class TestRecentBest:
    def test_picks_the_lowest_mae_not_the_first_ranked(self):
        # The ranking is ordered by PREDICTED error, so the recent-best
        # baseline must not simply take ranking[0]: that would make it a copy
        # of the selector's own pick and measure nothing.
        ranking = [_cand('PICKED', 2.0, 10.0), _cand('STEADY', 0.5, 20.0)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['recent_best_model'] == 'STEADY'
        assert out['recent_best_value'] == 20.0
        assert out['recent_best_mae_7d'] == 0.5

    def test_records_raw_and_corrected_separately(self):
        out = _recent_best_and_blend({'ranking': [_cand('A', 1.0, 5.0, raw=4.0)]})
        assert out['recent_best_value'] == 5.0
        assert out['recent_best_raw_value'] == 4.0

    def test_ignores_candidates_with_no_skill_history(self):
        ranking = [_cand('NOHIST', float('nan'), 1.0), _cand('HAS', 3.0, 2.0)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['recent_best_model'] == 'HAS'


class TestBlend:
    def test_weights_are_inverse_mae(self):
        # weights 1/1 and 1/3 -> (1*12 + (1/3)*0) / (1 + 1/3) = 9
        ranking = [_cand('GOOD', 1.0, 12.0), _cand('POOR', 3.0, 0.0)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['blend_value'] == pytest.approx(9.0)
        assert out['blend_n_members'] == 2

    def test_blends_raw_and_corrected_on_their_own_scales(self):
        # P1-5 must separate blending from bias correction, so the two cannot
        # be mixed into one number.
        ranking = [_cand('A', 1.0, 10.0, raw=8.0), _cand('B', 1.0, 20.0, raw=4.0)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['blend_value'] == pytest.approx(15.0)
        assert out['blend_raw_value'] == pytest.approx(6.0)

    def test_a_single_member_blend_is_that_member(self):
        out = _recent_best_and_blend({'ranking': [_cand('ONLY', 2.0, 7.0)]})
        assert out['blend_value'] == pytest.approx(7.0)
        assert out['blend_n_members'] == 1

    def test_excludes_ineligible_candidates(self):
        # The blend must be over the models the selector could itself have
        # chosen, or the two strategies are compared over different
        # populations and the difference means nothing.
        ranking = [_cand('IN', 1.0, 10.0), _cand('OUT', 1.0, 100.0, eligible=False)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['blend_value'] == pytest.approx(10.0)
        assert out['blend_n_members'] == 1

    def test_a_zero_mae_member_does_not_capture_the_blend(self):
        # Guarding this is the point: 1/0 would be infinite weight.
        ranking = [_cand('ZERO', 0.0, 999.0), _cand('REAL', 2.0, 5.0)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['blend_value'] == pytest.approx(5.0)
        assert out['blend_n_members'] == 1
        assert out['recent_best_model'] == 'REAL'

    def test_no_usable_member_yields_nulls_not_zeros(self):
        # A zero here would later read as a forecast of zero, which is a real
        # value for wind speed. Absence must stay absent.
        out = _recent_best_and_blend(
            {'ranking': [_cand('X', float('nan'), 3.0)]})
        assert out['blend_value'] is None
        assert out['blend_raw_value'] is None
        assert out['recent_best_model'] is None
        assert out['blend_n_members'] == 0

    def test_empty_ranking_is_safe(self):
        out = _recent_best_and_blend({})
        assert out['blend_value'] is None
        assert out['blend_n_members'] == 0

    def test_a_member_missing_its_value_is_left_out_of_the_blend(self):
        ranking = [_cand('A', 1.0, 10.0), {'model': 'B', 'mae_7d': 1.0,
                                           'corrected_value': None,
                                           'forecast_value': None,
                                           'eligible': True}]
        out = _recent_best_and_blend({'ranking': ranking})
        assert out['blend_value'] == pytest.approx(10.0)
        assert out['blend_n_members'] == 1

    def test_blend_lies_between_its_members(self):
        ranking = [_cand('A', 1.0, 2.0), _cand('B', 5.0, 30.0), _cand('C', 2.0, 11.0)]
        out = _recent_best_and_blend({'ranking': ranking})
        assert 2.0 <= out['blend_value'] <= 30.0
        assert math.isfinite(out['blend_value'])
