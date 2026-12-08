"""
Validation of src/hindcast/line_rating.py against the IEEE 738-2012 worked example
(Annex B): Drake 795 kcmil 26/7 ACSR, Tc = 100 C, Ta = 40 C, wind 0.61 m/s
perpendicular, sea level, latitude 30 N, east-west line, 11:00 solar time on
10 June, clear atmosphere. Published steady-state rating: 1025 A.
Heat-balance terms in the standard: qc = 81.93 W/m, qr = 39.1 W/m, qs = 22.44 W/m.
"""
import numpy as np
import pytest

from src.hindcast import line_rating as lr

# 11:00 local solar time at longitude 0 is about 11:00 UTC (equation of time on
# 10 June is ~ +1 min).
T = np.array(["2026-06-10T11:00"], dtype="datetime64[ns]")


def test_ieee738_worked_example_ampacity():
    i = lr.rating(T, 40.0, 0.61, 0.0, lat=30.0, lon=0.0, elev_m=0.0, t_max_c=100.0)
    assert i[0] == pytest.approx(1025, rel=0.01)


def test_ieee738_worked_example_heat_terms():
    span = lr._span(30.0, 0.0, 0.0, 90.0)
    w = lr.Weather(air_temperature=np.array([40.0]), wind_direction=np.array([np.pi]),
                   wind_speed=np.array([0.61]), ground_albedo=0.1)
    m = lr._IEEE738Cloudy(span, w, T, 1.0)
    assert m.compute_convective_cooling(100.0)[0] == pytest.approx(81.93, rel=0.01)
    assert m.compute_radiative_cooling(100.0)[0] == pytest.approx(39.1, rel=0.01)
    assert m.compute_solar_heating()[0] == pytest.approx(22.44, rel=0.02)


def test_monotonic_in_wind_temperature_cloud():
    # local solar noon at 100 W is ~18:40 UTC (sun up, so cloud matters)
    t = np.repeat(np.array(["2026-06-10T18:40"], dtype="datetime64[ns]"), 3)
    by_wind = lr.rating(t, 25.0, [0.5, 2.0, 5.0], 0.0, 40.0, -100.0)
    by_temp = lr.rating(t, [0.0, 20.0, 40.0], 2.0, 0.0, 40.0, -100.0)
    by_cloud = lr.rating(t, 25.0, 2.0, [0.0, 0.5, 1.0], 40.0, -100.0)
    assert np.all(np.diff(by_wind) > 0)
    assert np.all(np.diff(by_temp) < 0)
    assert np.all(np.diff(by_cloud) > 0)


def test_ambient_rating_ignores_actual_wind():
    a = lr.ambient_rating(T, 298.15, 40.0, -100.0)
    b = lr.rating(T, 25.0, 0.61, 0.0, 40.0, -100.0)
    assert a[0] == pytest.approx(b[0], rel=1e-6)
