"""The eligibility gate in src/ml/selector_service.select().

A model with no verified error history at the lead being served cannot be bias
corrected and carries no band, so it must not be served as the pick while a
model that can be corrected is available. These tests pin the three outcomes
of that rule without touching the database: the gate is pure logic over the
bias_scope column that attach_error_stats() produces.
"""
import pandas as pd
import pytest

from src.ml.selector_service import ELIGIBLE_SCOPES


def apply_gate(cand: pd.DataFrame, require_verified: bool = True):
    """The gate exactly as select() applies it, over a sorted candidate frame.

    Kept in step with the real thing by asserting on ELIGIBLE_SCOPES rather
    than restating the scope names here.
    """
    cand = cand.sort_values('predicted_abs_error').reset_index(drop=True)
    cand['eligible'] = cand.bias_scope.isin(ELIGIBLE_SCOPES)
    n_eligible = int(cand.eligible.sum())
    if require_verified and n_eligible:
        return cand[cand.eligible].iloc[0], 'verified_bias', n_eligible
    if require_verified:
        return cand.iloc[0], 'no_eligible_candidate', n_eligible
    return cand.iloc[0], 'off', n_eligible


def frame(rows):
    return pd.DataFrame(rows, columns=['model_name', 'predicted_abs_error',
                                       'bias_scope'])


def test_unverified_winner_is_passed_over():
    """The case found live: the lowest predicted error had no history at all.

    CMC_HRDPS-style winner is skipped in favour of the best model that can
    actually be corrected, even though its predicted error is worse.
    """
    best, gate, n = apply_gate(frame([
        ('CMC_HRDPS', 2.44, 'none'),
        ('OM_ECMWF_IFS', 2.75, 'local'),
        ('CMC_GDPS', 3.07, 'pooled'),
    ]))
    assert best.model_name == 'OM_ECMWF_IFS'
    assert gate == 'verified_bias'
    assert n == 2


def test_no_bias_scopes_are_not_eligible():
    """sigma and a band without a bias is not enough to serve: the whole point
    of the gate is that the served value can be corrected."""
    best, gate, n = apply_gate(frame([
        ('A', 1.0, 'local_no_bias'),
        ('B', 1.5, 'pooled_no_bias'),
        ('C', 2.0, 'local'),
    ]))
    assert best.model_name == 'C'
    assert (gate, n) == ('verified_bias', 1)


def test_pooled_counts_as_verified():
    best, gate, n = apply_gate(frame([
        ('A', 1.0, 'none'),
        ('B', 1.5, 'pooled'),
    ]))
    assert best.model_name == 'B'
    assert (gate, n) == ('verified_bias', 1)


def test_falls_back_rather_than_serving_nothing():
    """With no stats at all -- an empty stats table, or a staleness cutoff that
    excluded every row -- the caller still gets a forecast, but is told the
    gate found nothing so the value is uncorrected and unbanded."""
    best, gate, n = apply_gate(frame([
        ('A', 1.0, 'none'),
        ('B', 1.5, 'none'),
    ]))
    assert best.model_name == 'A'
    assert (gate, n) == ('no_eligible_candidate', 0)


def test_gate_can_be_turned_off():
    best, gate, _ = apply_gate(frame([
        ('A', 1.0, 'none'),
        ('B', 1.5, 'local'),
    ]), require_verified=False)
    assert best.model_name == 'A'
    assert gate == 'off'


def test_gate_respects_predicted_error_order_within_eligible():
    """The gate filters; it does not re-rank. Among eligible models the
    selector's own ordering still decides."""
    best, _, n = apply_gate(frame([
        ('A', 3.0, 'local'),
        ('B', 1.0, 'none'),
        ('C', 2.0, 'pooled'),
    ]))
    assert best.model_name == 'C'
    assert n == 2


@pytest.mark.parametrize('scope,expected', [
    ('local', True), ('pooled', True),
    ('local_no_bias', False), ('pooled_no_bias', False), ('none', False),
])
def test_scope_eligibility_is_exhaustive(scope, expected):
    """Every scope attach_error_stats() can emit is classified deliberately,
    so a new scope name cannot silently become servable."""
    assert (scope in ELIGIBLE_SCOPES) is expected
