import numpy as np
import pandas as pd
import pytest

from src.verification import per_lead_blend as p

TAUS = [12, 24, 36, 48, 168]


def make(n=90, sites=3, seed=0, variable='temperature_2m'):
    rng = np.random.default_rng(seed)
    obs = rng.normal(10, 5, (n, sites, len(TAUS)))
    sd = np.array([1.0, 2.0, 1.5, 1.2, 1.1])
    bias = np.array([0.0, 3.0, -1.0, 0.5, 0.2])
    f = obs[..., None] + bias + rng.normal(0, 1, obs.shape + (5,)) * sd
    return p.Case(f, obs, pd.date_range('2026-01-01', periods=n), list('abc')[:sites],
                  TAUS, ['A', 'B', 'C'], ['E'], 'NBM', variable)


@pytest.mark.parametrize('tau,lag', [(12, 1), (24, 1), (30, 2), (48, 2), (60, 3), (168, 7)])
def test_known_by(tau, lag):
    assert p.known_by(tau) == lag


def test_trailing_window_excludes_today_and_older_than_window():
    x = np.arange(10.0)[:, None]
    s, n = p.trailing(x, lag=2, days=3)
    assert s[0, 0] == 0 and n[1, 0] == 0
    assert s[2, 0] == 0 and n[2, 0] == 1          # only init 0
    assert s[9, 0] == 5 + 6 + 7 and n[9, 0] == 3


def test_no_look_ahead():
    """Changing anything not yet verified at init i must not change arms at i."""
    c = make()
    base, _ = p.arms(c)
    i = 60
    for t, tau in enumerate(TAUS):
        c2 = make()
        valid = c2.inits + pd.Timedelta(hours=tau)
        c2.obs[valid > c2.inits[i], :, t] += 50
        c2.fcst[i + 1:, :, t] -= 40
        new, _ = p.arms(c2)
        for k in base:
            np.testing.assert_allclose(new[k][:i + 1, :, t], base[k][:i + 1, :, t],
                                       err_msg=f'{k} tau {tau}')


def test_look_ahead_test_can_fail():
    c = make()
    base, _ = p.arms(c)
    c2 = make()
    c2.obs[40, :, 0] += 50                         # verified well before init 60
    assert not np.allclose(p.arms(c2)[0]['blend_tau'][60, :, 0], base['blend_tau'][60, :, 0])


def test_bias_correction_removes_a_constant_offset_from_everyone():
    c = make(n=200)
    f = p.bias_correct(c.fcst, c.obs, c.taus, False)
    err = (f - c.obs[..., None])[60:].mean((0, 1, 2))
    assert np.abs(err).max() < 0.6                 # was up to 3.0
    assert abs(err[1]) < 0.6 and abs(err[-1]) < 0.2


def test_per_tau_pick_follows_the_tau_and_run_pick_does_not():
    c = make(n=150)
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 1, c.fcst.shape)
    sd = np.full((len(TAUS), 5), 3.0)
    sd[:2, 0] = 0.3                                # A best early
    sd[2:, 1] = 0.3                                # B best late
    c.fcst[:] = c.obs[..., None] + noise * sd
    out, chosen = p.arms(c)
    assert (chosen[80:, :, :2] == 0).all() and (chosen[80:, :, 2:] == 1).all()
    e = lambda k: np.abs(out[k] - c.obs)[80:].mean()
    assert e('pick_tau') < 0.5 * e('pick_run')


def test_a_model_that_stops_early_is_not_required_later_and_cannot_be_the_run_pick():
    c = make()
    c.fcst[:, :, 4, 0] = np.nan                    # A stops before 168 h
    assert not c.reaches()[4, 0]
    assert c.matched()[:, :, 4].all()
    out, chosen = p.arms(c)
    assert (chosen[60:, :, 4] != 0).all()
    assert np.isfinite(out['pick_run'][60:]).all() and np.isfinite(out['blend_tau'][60:]).all()


def test_matched_drops_a_case_with_one_model_missing():
    c = make()
    c.fcst[70, 1, 2, 3] = np.nan
    m = c.matched()
    assert not m[70, 1, 2] and m.sum() == m.size - 1


def test_wind_speed_never_negative():
    c = make(variable='wind_speed_10m')
    c.obs[:] = np.abs(c.obs) * 0.05
    c.fcst[:] = c.obs[..., None] + 2 * (np.arange(90) < 45)[:, None, None, None]
    assert np.nanmin(p.arms(c)[0]['blend_tau']) >= 0


def test_compare_sign_and_verdict():
    inits = pd.date_range('2026-01-01', periods=70)
    rng = np.random.default_rng(0)
    b = 2 + rng.normal(0, .1, (70, 3)); a = b - 0.5
    m = np.ones_like(b, bool)
    r = p.compare({'us': a, 'them': b}, m, inits, 'us', 'them')
    assert r['verdict'] == 'win' and 20 < r['gain_pct'] < 30
    assert p.compare({'us': b, 'them': a}, m, inits, 'us', 'them')['verdict'] == 'loss'
    assert p.compare({'us': b, 'them': b + rng.normal(0, .3, b.shape)}, m, inits,
                     'us', 'them')['verdict'] == 'tie'


def test_event_scores():
    o = np.array([10., 10, 1, 1]); f = np.array([10., 1, 10, 1])
    r = p.event_scores(f, o, np.ones(4, bool), 9)
    assert (r['pod'], r['far'], r['events']) == (.5, .5, 2) and r['csi'] == pytest.approx(1 / 3)


def test_build_case_refuses_duplicates_and_lines_up_valid_times():
    f = pd.DataFrame([(pd.Timestamp('2026-01-01'), 's', 24, m, 'temperature_2m', 1.0)
                      for m in ('A', 'E', 'NBM')],
                     columns=['init', 'site', 'tau', 'model', 'variable', 'value'])
    o = pd.DataFrame({'site': 's', 'variable': 'temperature_2m',
                      'valid': [pd.Timestamp('2026-01-02')], 'obs': [7.0]})
    c = p.build_case(f, o, 'temperature_2m', ['A'], ['E'], [12, 24], '2026-01-01',
                     '2026-01-02', ['s'])
    assert c.obs[0, 0, 1] == 7 and np.isnan(c.obs[0, 0, 0]) and c.fcst[0, 0, 1, 2] == 1
    with pytest.raises(ValueError):
        p.build_case(pd.concat([f, f]), o, 'temperature_2m', ['A'], ['E'], [24],
                     '2026-01-01', '2026-01-02', ['s'])


def test_calibrated_trigger_uses_only_verified_inits_and_matches_frequency():
    rng = np.random.default_rng(3)
    obs = rng.gamma(2, 2, (120, 40, 1))
    f = 0.5 * obs                                  # smooth forecast, never reaches 9 often
    trig = p.calibrated_trigger(f, obs, [48], 9.0)
    assert trig[0, 0] == trig[1, 0] == 9.0         # nothing verified yet
    assert trig[-1, 0] == pytest.approx(4.5, abs=0.2)
    obs2 = obs.copy(); obs2[99:] += 100            # not verified by init 100 at tau 48
    assert p.calibrated_trigger(f, obs2, [48], 9.0)[100, 0] == trig[100, 0]


def test_csi_difference_sign():
    rng = np.random.default_rng(4)
    obs = rng.gamma(2, 2, (140, 20, 1))
    m = np.ones_like(obs, bool); d = pd.date_range('2026-01-01', periods=140)
    noisy = obs + rng.normal(0, 4, obs.shape)
    assert p.csi_difference(obs, noisy, obs, m, d, 9.0)['verdict'] == 'win'
    assert p.csi_difference(noisy, obs, obs, m, d, 9.0)['csi_diff'] < 0
