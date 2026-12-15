"""Tests for the N6 export helpers that need no database (pandas 3 behaviour)."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import blend  # noqa: E402
from n6_error_stats import km  # noqa: E402


def test_blend_weights_and_value():
    df = pd.DataFrame(dict(case_id=[1, 1, 1, 2, 2], canonical_model=['A', 'B', 'C', 'A', 'B'],
                           forecast_value=[10.0, 20.0, 99.0, 1.0, 3.0], mae_7d=[1.0, 2.0, np.nan, 1.0, 1.0],
                           station_id='X', source='s', valid_time=pd.Timestamp('2026-10-01', tz='UTC'),
                           lead_time_hours=24, decision_time=pd.Timestamp('2026-09-30', tz='UTC'), observed_value=0.0))
    b = blend(df).set_index('case_id')
    assert np.isclose(b.loc[1, 'forecast_value'], (10 / 1 + 20 / 2) / (1 + 0.5))
    assert b.loc[1, 'n_used'] == 2 and b.loc[2, 'n_used'] == 2
    assert b.loc[1, 'weights'] == {'A': 0.6667, 'B': 0.3333}
    assert np.isclose(b.loc[2, 'forecast_value'], 2.0)


def test_km_on_labelled_series():
    a = pd.Series({'lat': 32.7336, 'lon': -117.1831})   # KSAN
    b = pd.Series({'lat': 33.9425, 'lon': -118.4081})   # KLAX
    assert 170 < km(a, b) < 180


def test_blend_with_no_usable_mae_returns_empty():
    df = pd.DataFrame(dict(case_id=[1, 1], canonical_model=['A', 'B'], forecast_value=[1.0, 2.0],
                           mae_7d=[np.nan, np.nan], station_id='X', source='s',
                           valid_time=pd.Timestamp('2026-10-01', tz='UTC'), lead_time_hours=24,
                           decision_time=pd.Timestamp('2026-09-30', tz='UTC'), observed_value=0.0))
    b = blend(df)
    assert len(b) == 0 and {'case_id', 'forecast_value', 'n_used', 'weights'} <= set(b.columns)
