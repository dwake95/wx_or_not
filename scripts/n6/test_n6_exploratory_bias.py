"""Exploratory bias-corrected GFS: the bias must be point-in-time and the time fix exact."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/n6'))
from n6_exploratory_bias import trailing_bias, true_utc  # noqa: E402


def frame(err):
    dec = pd.date_range('2026-08-01', periods=len(err), freq='1D', tz='UTC')
    return pd.DataFrame(dict(station_id='X', variable='temperature_2m', cycle=0, hour=0, block=2, decision=dec,
                             valid=dec + pd.Timedelta('48h'), err=err))


def test_bias_ignores_everything_valid_at_or_after_the_decision():
    e = np.random.default_rng(0).normal(size=60)
    d = frame(e)
    b, n = trailing_bias(d)
    i = 45                       # decision day 45: valid days 15..44 are runs 13..42
    assert n[i] == 30 and np.isclose(b[i], e[13:43].mean())
    e2 = e.copy()
    e2[43:] += 1000.0            # runs 43 and later verify at or after the decision
    assert np.isclose(trailing_bias(frame(e2))[0][i], b[i])
    assert n[0] == 0 and np.isnan(b[0])


def test_constant_bias_is_recovered():
    b, n = trailing_bias(frame(np.full(60, 2.5)))
    assert np.allclose(b[n >= 10], 2.5)


def test_true_utc_undoes_the_pacific_ingest_across_the_clock_change():
    t = pd.Series(pd.date_range('2026-10-30', '2026-11-03', freq='1h'))
    stored = t.dt.tz_localize('America/Los_Angeles', ambiguous=np.zeros(len(t), bool)).dt.tz_convert('UTC')
    assert (true_utc(stored) == t.dt.tz_localize('UTC')).all()
