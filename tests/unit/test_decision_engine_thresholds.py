"""
Tests for threshold evaluation in the decision engine.

Two defects motivate most of these, and both produced a customer-facing GO:

  1. evaluate_forecast() initialised worst_decision = "GO" and `continue`d past
     every forecast it could not resolve, so an evaluation that checked nothing
     returned {"decision": "GO", "confidence": "HIGH", "all_variables": []}.
     Against the one configured customer it did exactly that, every time.

  2. _evaluate_threshold() compared a canonical SI value against a limit stated
     in the customer's units. 35 mph was compared against metres per second, so
     a 20 m/s (45 mph) wind passed a 35 mph crane limit.

The guard against both is that no failure may produce a GO, and no comparison
may happen without a conversion.
"""
from datetime import datetime, timezone

import pytest

from src.decision.decision_engine import DecisionEngine, UNKNOWN


@pytest.fixture
def engine():
    return DecisionEngine()


# --------------------------------------------------------------- band logic --

def test_central_estimate_past_the_limit_is_nogo_at_high_confidence(engine):
    d, c, detail = engine._evaluate_threshold(
        forecast_value=40.0, threshold={'nogo_max': 35.0, 'units': 'mph'},
        band_low=30.0, band_high=50.0)
    assert (d, c) == ("NO-GO", "HIGH")
    assert "35" in detail


def test_limit_inside_the_verified_band_is_nogo_at_medium_confidence(engine):
    """The central estimate is under the limit but the measured q95 is not."""
    d, c, detail = engine._evaluate_threshold(
        forecast_value=30.0, threshold={'nogo_max': 35.0, 'units': 'mph'},
        band_low=20.0, band_high=42.0)
    assert (d, c) == ("NO-GO", "MEDIUM")
    assert "95th-percentile" in detail


def test_band_clear_of_every_limit_is_go(engine):
    d, c, _ = engine._evaluate_threshold(
        forecast_value=4.2, threshold={'caution_max': 25.0, 'nogo_max': 35.0,
                                       'units': 'mph'},
        band_low=0.0, band_high=9.7)
    assert (d, c) == ("GO", "HIGH")


def test_nogo_is_reported_even_when_a_caution_band_is_also_crossed(engine):
    """NO-GO is the stronger claim and must not be masked by CAUTION."""
    d, _, _ = engine._evaluate_threshold(
        forecast_value=38.0,
        threshold={'caution_max': 25.0, 'nogo_max': 35.0, 'units': 'mph'},
        band_low=30.0, band_high=46.0)
    assert d == "NO-GO"


def test_missing_band_degrades_confidence_rather_than_inventing_one(engine):
    """
    A candidate with no verified error history has no band. The central
    estimate is still compared, but the confidence must say that the
    uncertainty is unmeasured rather than implying a band was checked.
    """
    d, c, detail = engine._evaluate_threshold(
        forecast_value=4.2, threshold={'nogo_max': 35.0, 'units': 'mph'},
        band_low=None, band_high=None)
    assert (d, c) == ("GO", "LOW")
    assert "no verified error band" in detail

    d, c, _ = engine._evaluate_threshold(
        forecast_value=40.0, threshold={'nogo_max': 35.0, 'units': 'mph'},
        band_low=None, band_high=None)
    assert (d, c) == ("NO-GO", "LOW")


# ------------------------------------------------- the negative-minimum bug --

@pytest.mark.parametrize("nogo_min", [-5.0, -20.0, 0.0])
def test_a_negative_minimum_limit_is_not_loosened_by_uncertainty(engine, nogo_min):
    """
    The replaced code computed adjusted_min = nogo_min * uncertainty_factor.
    With a factor above 1 and a negative limit that MOVES THE LIMIT DOWN:
    a -5 degC floor became -6 degC, so uncertainty made the engine more
    permissive exactly where it should have been more cautious. A band
    comparison has no sign behaviour, so a value above the floor stays GO and a
    value below it stays NO-GO whatever the sign.
    """
    # comfortably above the floor -> GO regardless of band width
    d, _, _ = engine._evaluate_threshold(
        forecast_value=nogo_min + 10.0, threshold={'nogo_min': nogo_min,
                                                   'units': 'degC'},
        band_low=nogo_min + 5.0, band_high=nogo_min + 15.0)
    assert d == "GO"

    # below the floor -> NO-GO regardless of sign
    d, _, _ = engine._evaluate_threshold(
        forecast_value=nogo_min - 1.0, threshold={'nogo_min': nogo_min,
                                                  'units': 'degC'},
        band_low=nogo_min - 3.0, band_high=nogo_min + 1.0)
    assert d == "NO-GO"


def test_band_crossing_a_minimum_is_caught(engine):
    d, c, detail = engine._evaluate_threshold(
        forecast_value=38.0, threshold={'nogo_min': 35.0, 'units': 'degF'},
        band_low=31.0, band_high=45.0)
    assert (d, c) == ("NO-GO", "MEDIUM")
    assert "5th-percentile" in detail


# ------------------------------------------------------- the GO-from-nothing --

def _stub(engine, monkeypatch, thresholds, select_result=None, conv=(1.0, 0.0)):
    monkeypatch.setattr(engine, '_get_location',
                        lambda _id: {'id': 1, 'lat': 32.7157, 'lon': -117.1611,
                                     'name': 'San Diego Job Site'})
    monkeypatch.setattr(engine, '_get_thresholds',
                        lambda *a, **k: thresholds)
    monkeypatch.setattr(engine, '_resolve_station', lambda loc: ('KSAN', 3.0))
    monkeypatch.setattr(engine, '_threshold_conversion', lambda v, u: conv)
    from src.ml import selector_service

    def fake_select(**kwargs):
        if select_result is None:
            raise RuntimeError("database unreachable")
        return select_result
    monkeypatch.setattr(selector_service, 'select', fake_select)


VT = datetime(2026, 12, 16, 6, tzinfo=timezone.utc)
WIND_LIMIT = [{'variable': 'wind_speed_10m', 'units': 'mph',
               'caution_max': 25.0, 'nogo_max': 35.0,
               'caution_min': None, 'nogo_min': None}]


def test_an_evaluation_that_checked_nothing_is_not_a_go(engine, monkeypatch):
    """The exact regression: every lookup fails, so nothing is evaluated."""
    _stub(engine, monkeypatch, WIND_LIMIT, select_result=None)
    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)
    assert r['decision'] == UNKNOWN
    assert r['decision'] != "GO"
    assert r['confidence'] == "NONE"
    assert r['all_variables'] == []
    assert r['unevaluated'], "the reason must be reported, not dropped"


def test_a_selector_refusal_is_not_a_go(engine, monkeypatch):
    _stub(engine, monkeypatch, WIND_LIMIT,
          select_result={'status': 'no_case'})
    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)
    assert r['decision'] == UNKNOWN
    assert r['unevaluated'][0]['reason'] == 'no_case'


def test_an_unconvertible_threshold_is_refused_not_compared(engine, monkeypatch):
    """
    A threshold whose units cannot be reconciled must not reach the comparison.
    This is the mph-against-m/s guard.
    """
    _stub(engine, monkeypatch, WIND_LIMIT, conv=None,
          select_result={'status': 'ok', 'recommended_model': 'GFS',
                         'forecast_value': 20.0, 'corrected_value': 20.0,
                         'band_low': 15.0, 'band_high': 25.0,
                         'bias_scope': 'local', 'marginal': False})
    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)
    assert r['decision'] == UNKNOWN
    assert 'no conversion' in r['unevaluated'][0]['reason']


def test_no_station_near_the_site_is_not_a_go(engine, monkeypatch):
    _stub(engine, monkeypatch, WIND_LIMIT)
    monkeypatch.setattr(engine, '_resolve_station',
                        lambda loc: (None, float('inf')))
    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)
    assert r['decision'] == UNKNOWN


def test_a_partial_evaluation_cannot_be_delivered_at_high_confidence(
        engine, monkeypatch):
    """
    One limit checked and passed, one not checked at all. GO is defensible;
    GO at HIGH is not, because an unchecked limit may be the binding one.
    """
    thresholds = WIND_LIMIT + [{'variable': 'cape', 'units': 'J/kg',
                                'caution_max': 500.0, 'nogo_max': 1500.0,
                                'caution_min': None, 'nogo_min': None}]
    _stub(engine, monkeypatch, thresholds,
          select_result={'status': 'ok', 'recommended_model': 'JMA_GSM',
                         'forecast_value': 5.6, 'corrected_value': 4.2,
                         'band_low': 0.0, 'band_high': 9.7,
                         'bias_scope': 'local', 'marginal': False,
                         'stats_as_of': '2026-12-14'})
    from src.ml import selector_service
    real = selector_service.select

    def fake(**kw):
        if kw['variable'] == 'cape':
            raise FileNotFoundError("no selector for cape")
        return real(**kw)
    monkeypatch.setattr(selector_service, 'select', fake)

    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)
    assert r['decision'] == "GO"
    assert r['confidence'] == "MEDIUM"
    assert len(r['all_variables']) == 1
    assert r['unevaluated'][0]['variable'] == 'cape'


def test_the_corrected_value_is_what_gets_compared(engine, monkeypatch):
    """
    Raw 40 mph is over a 35 mph limit; the verified correction puts it at 30.
    The decision must follow the corrected value, since the correction is the
    measured mean error of that model at that station and lead.
    """
    _stub(engine, monkeypatch, WIND_LIMIT,
          select_result={'status': 'ok', 'recommended_model': 'GFS',
                         'forecast_value': 40.0, 'corrected_value': 30.0,
                         'band_low': 26.0, 'band_high': 34.0,
                         'bias_scope': 'local', 'marginal': False})
    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)
    v = r['all_variables'][0]
    assert v['forecast'] == 30.0 and v['raw_forecast'] == 40.0
    assert r['decision'] == "CAUTION"  # 30 and its band clear 35 but pass 25


# ------------------------------------------------------- what the customer reads --

def test_a_clearance_names_the_limits_it_did_not_check(engine):
    """
    The explanation string is what the customer reads and what decision_log
    stores. "Weather conditions are within safe operating parameters" is a
    claim about every limit they configured, and it was being produced while
    two of five went unevaluated.
    """
    result = {
        'decision': 'GO', 'confidence': 'MEDIUM', 'triggering_variables': [],
        'all_variables': [{'variable': 'wind_speed_10m'},
                          {'variable': 'temperature_2m'}],
        'unevaluated': [{'variable': 'cape', 'reason': 'no trained selector'}],
    }
    text = engine._generate_basic_explanation(result, 'Crane Operations')
    assert 'cleared to proceed' in text
    assert '2 of 3 configured limits' in text
    assert 'Lightning risk' in text or 'cape' in text.lower()


def test_a_full_clearance_carries_no_caveat(engine):
    result = {
        'decision': 'GO', 'confidence': 'HIGH', 'triggering_variables': [],
        'all_variables': [{'variable': 'wind_speed_10m'}],
        'unevaluated': [],
    }
    text = engine._generate_basic_explanation(result, 'Crane Operations')
    assert 'could not be checked' not in text


def test_unknown_is_never_phrased_as_clearance(engine):
    result = {
        'decision': UNKNOWN, 'confidence': 'NONE', 'triggering_variables': [],
        'all_variables': [],
        'unevaluated': [{'variable': 'wind_speed_10m', 'reason': 'no_case'}],
    }
    text = engine._generate_basic_explanation(result, 'Crane Operations')
    assert 'cleared' not in text
    assert 'not a clearance to proceed' in text


def test_one_selection_per_variable_however_many_thresholds_use_it(
        engine, monkeypatch):
    """
    A customer can configure the same variable under several operations -- the
    San Diego site has wind_speed_10m under both Crane Operations and Exterior
    Work. The pick does not depend on which threshold is checked against it, so
    selecting per threshold both wasted a query and wrote two identical rows to
    selector_pick_log, leaving every mean right and every count wrong.
    """
    two_ops = [
        {'variable': 'wind_speed_10m', 'units': 'mph', 'caution_max': 25.0,
         'nogo_max': 35.0, 'caution_min': None, 'nogo_min': None},
        {'variable': 'wind_speed_10m', 'units': 'mph', 'caution_max': 20.0,
         'nogo_max': 30.0, 'caution_min': None, 'nogo_min': None},
    ]
    _stub(engine, monkeypatch, two_ops,
          select_result={'status': 'ok', 'recommended_model': 'JMA_GSM',
                         'forecast_value': 5.6, 'corrected_value': 4.2,
                         'band_low': 0.0, 'band_high': 9.7,
                         'bias_scope': 'local', 'marginal': False})

    from src.ml import selector_service, pick_log
    calls = {'select': 0, 'log': 0}
    inner = selector_service.select

    def counting_select(**kw):
        calls['select'] += 1
        return inner(**kw)
    monkeypatch.setattr(selector_service, 'select', counting_select)
    monkeypatch.setattr(pick_log, 'log_pick',
                        lambda *a, **k: calls.__setitem__('log', calls['log'] + 1))

    r = engine.evaluate_forecast(customer_id=1, location_id=1,
                                 valid_time=VT, lead_time_hours=24)

    # Both thresholds are still evaluated and both appear in the output...
    assert len(r['all_variables']) == 2
    # ...off ONE selection, logged ONCE.
    assert calls['select'] == 1
    assert calls['log'] == 1
