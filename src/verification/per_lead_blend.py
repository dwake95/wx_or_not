"""Pick or blend at every lead time, scored without look-ahead.

Pure functions over arrays shaped (init, site, tau, model). No database and no
network, so the same code scores archive data here and stored data elsewhere.
The rules and constants are fixed in docs/PREREG_PER_LEAD_BLEND.md.

Inputs are daily: init i is one 00Z run per calendar day, with missing days
present as NaN. That is what lets "the errors known by init i" be a slice.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

BIAS_DAYS, BIAS_K = 30, 5
SKILL_DAYS, SKILL_K = 45, 30


def known_by(tau_hours: int) -> int:
    """How many daily inits back the newest verified run at this tau is.

    A run is usable once its valid time is at or before the current 00Z init:
    1 day back for tau 12 and 24, 2 for 36 and 48, 7 for 168.
    """
    return int(np.ceil(tau_hours / 24))


def trailing(x: np.ndarray, lag: int, days: int):
    """Sum and count over the `days` inits ending `lag` before each init."""
    n = x.shape[0]
    ok = np.isfinite(x)
    zeros = np.zeros((1,) + x.shape[1:])
    s = np.concatenate([zeros, np.cumsum(np.where(ok, x, 0.0), axis=0)])
    c = np.concatenate([zeros, np.cumsum(ok, axis=0)])
    hi = np.clip(np.arange(n) - lag + 1, 0, n)
    lo = np.clip(hi - days, 0, n)
    return s[hi] - s[lo], c[hi] - c[lo]


def bias_correct(fcst, obs, taus, floor_zero):
    """Subtract each model's own recent mean error at that site and tau."""
    out = np.full_like(fcst, np.nan)
    for t, tau in enumerate(taus):
        err = fcst[:, :, t] - obs[:, :, t, None]
        s, n = trailing(err, known_by(tau), BIAS_DAYS)
        out[:, :, t] = fcst[:, :, t] - s / (n + BIAS_K)
    return np.maximum(out, 0) if floor_zero else out


def skill(served, obs, taus, power):
    """Trailing mean |error|**power per (init, site, tau, model), shrunk to all sites.

    `served` is the value as it was served at each init, so nothing learned
    later leaks into an earlier error.
    """
    out = np.full_like(served, np.nan)
    for t, tau in enumerate(taus):
        e = np.abs(served[:, :, t] - obs[:, :, t, None]) ** power
        s, n = trailing(e, known_by(tau), SKILL_DAYS)
        with np.errstate(invalid='ignore', divide='ignore'):
            pooled = s.sum(1, keepdims=True) / n.sum(1, keepdims=True)
            local = np.where(n > 0, s / np.maximum(n, 1), 0.0)
        w = n / (n + SKILL_K)
        out[:, :, t] = w * local + (1 - w) * pooled
    return out


def _weighted(values, weights):
    ok = np.isfinite(values) & np.isfinite(weights)
    w = np.where(ok, weights, 0.0)
    tot = w.sum(-1)
    with np.errstate(invalid='ignore', divide='ignore'):
        return np.where(tot > 0, (np.where(ok, values, 0.0) * w).sum(-1) / tot, np.nan)


def _pick(values, score):
    ok = np.isfinite(values) & np.isfinite(score)
    s = np.where(ok, score, np.inf)
    k = s.argmin(-1)
    v = np.take_along_axis(values, k[..., None], -1)[..., 0]
    none = ~ok.any(-1)
    return np.where(none, np.nan, v), np.where(none, -1, k)


@dataclass
class Case:
    """One variable's arrays. models = singles, then ensembles, then NBM."""
    fcst: np.ndarray
    obs: np.ndarray
    inits: pd.DatetimeIndex
    sites: list
    taus: list
    singles: list
    ensembles: list
    nbm: str = 'NBM'
    variable: str = ''
    models: list = field(init=False)

    def __post_init__(self):
        self.models = self.singles + self.ensembles + [self.nbm]
        assert self.fcst.shape == (len(self.inits), len(self.sites),
                                   len(self.taus), len(self.models))
        assert (np.diff(self.inits.values) == np.timedelta64(1, 'D')).all()

    def reaches(self):
        """(tau, model): does this model normally deliver this tau?"""
        return np.isfinite(self.fcst).mean((0, 1)) > 0.5

    def matched(self):
        """Every model that reaches the tau, and the observation, are present."""
        need = self.reaches()[None, None]
        return (np.isfinite(self.fcst) | ~need).all(-1) & np.isfinite(self.obs)


def arms(case: Case, corrected=True):
    """Every arm's forecast, (init, site, tau), and the per-tau pick's choice."""
    f = (bias_correct(case.fcst, case.obs, case.taus,
                      case.variable.startswith('wind_speed'))
         if corrected else case.fcst)
    ns, ne = len(case.singles), len(case.ensembles)
    mae, mse = skill(f, case.obs, case.taus, 1), skill(f, case.obs, case.taus, 2)
    reach = case.reaches()
    out = {f'single:{m}': f[..., i] for i, m in enumerate(case.singles)}
    out |= {f'ens:{m}': f[..., ns + i] for i, m in enumerate(case.ensembles + [case.nbm])}
    s = slice(0, ns)

    # One choice for the whole run. It has to serve the whole run, so only
    # models reaching the last tau are candidates.
    full = reach[:, s].all(0)
    run_mae = np.where(full, mae[..., s].mean(2, keepdims=True), np.nan)
    out['pick_run'], _ = _pick(f[..., s], np.broadcast_to(run_mae, f[..., s].shape))
    out['pick_tau'], chosen = _pick(f[..., s], mae[..., s])
    out['blend_equal'] = _weighted(f[..., s], np.ones(ns))
    # One weight set for the whole run, from the taus every single reaches.
    common = reach[:, s].all(1)
    run_mse = mse[:, :, common][..., s].mean(2, keepdims=True)
    out['blend_run'] = _weighted(f[..., s], np.broadcast_to(1 / run_mse, f[..., s].shape))
    out['blend_tau'] = _weighted(f[..., s], 1 / mse[..., s])
    p = slice(0, ns + ne)
    out['blend_tau_plus'] = _weighted(f[..., p], 1 / mse[..., p])
    out['blend_tau_all'] = _weighted(f, 1 / mse)
    return out, chosen


def block_bootstrap(num: np.ndarray, den: np.ndarray, inits, n_boot=1000, days=7,
                    seed=20261224):
    """Resampled column sums of num / den over blocks of consecutive inits.

    num is (init, k), den (init,). Returns (n_boot, k) means and the point value.
    """
    block = ((inits - inits[0]).days // days).to_numpy()
    nb = block.max() + 1
    N = np.zeros((nb, num.shape[1])); np.add.at(N, block, num)
    D = np.zeros(nb); np.add.at(D, block, den)
    keep = D > 0
    N, D = N[keep], D[keep]
    rng = np.random.default_rng(seed)
    w = rng.multinomial(len(D), np.full(len(D), 1 / len(D)), size=n_boot)
    return (w @ N) / (w @ D)[:, None], N.sum(0) / D.sum()


def compare(errors: dict, mask, inits, ours, theirs):
    """Paired MAE difference in % of the opponent's MAE; positive favours us."""
    a, b = (np.where(mask, errors[k], 0.0) for k in (ours, theirs))
    ax = tuple(range(1, a.ndim))
    num = np.stack([a.sum(ax), b.sum(ax)], 1)
    boot, point = block_bootstrap(num, mask.sum(ax).astype(float), inits)
    pct = 100 * (boot[:, 1] - boot[:, 0]) / boot[:, 1]
    lo, hi = np.percentile(pct, [2.5, 97.5])
    return dict(n=int(mask.sum()), mae=point[0], mae_opponent=point[1],
                gain_pct=100 * (point[1] - point[0]) / point[1], lo=lo, hi=hi,
                verdict='win' if lo > 0 else 'loss' if hi < 0 else 'tie')


def event_scores(fcst, obs, mask, threshold):
    f, o = fcst[mask] >= threshold, obs[mask] >= threshold
    hit, miss, fa = (f & o).sum(), (~f & o).sum(), (f & ~o).sum()
    div = lambda x, y: x / y if y else np.nan
    return dict(events=int(o.sum()), pod=div(hit, hit + miss), far=div(fa, hit + fa),
                csi=div(hit, hit + miss + fa), freq_bias=div(hit + fa, hit + miss))


def calibrated_trigger(fcst, obs, taus, threshold, days=90, min_events=20):
    """Exploratory: the forecast value to act on, so an arm calls events as
    often as they happen.

    Averages are smooth, so "blend >= 9 m/s" is a rarer event than "wind >= 9
    m/s". Per init and tau, all sites pooled, from the last `days` verified
    inits only. Falls back to the threshold itself where events are too few.
    """
    out = np.full((fcst.shape[0], len(taus)), float(threshold))
    for t, tau in enumerate(taus):
        lag = known_by(tau)
        for i in range(fcst.shape[0]):
            hi = i - lag + 1
            if hi <= 0:
                continue
            f, o = fcst[max(0, hi - days):hi, :, t], obs[max(0, hi - days):hi, :, t]
            ok = np.isfinite(f) & np.isfinite(o)
            k = int((o[ok] >= threshold).sum())
            if k >= min_events:
                out[i, t] = np.partition(f[ok], -k)[-k]
    return out


def csi_difference(ours, theirs, obs, mask, inits, threshold, n_boot=1000):
    """CSI(ours) - CSI(theirs) with a 95% interval, resampled by 7-day block.
    ours and theirs are already shifted so that `threshold` is the trigger."""
    o = obs >= threshold
    cols = []
    for f in (ours, theirs):
        y = f >= threshold
        cols += [(y & o & mask).sum((1, 2)), ((y | o) & mask).sum((1, 2))]
    boot, _ = block_bootstrap(np.stack(cols, 1).astype(float),
                              mask.sum((1, 2)).astype(float), inits, n_boot)
    d = boot[:, 0] / boot[:, 1] - boot[:, 2] / boot[:, 3]
    tot = [c.sum() for c in cols]
    lo, hi = np.percentile(d, [2.5, 97.5])
    return dict(csi_diff=tot[0] / tot[1] - tot[2] / tot[3], lo=lo, hi=hi,
                verdict='win' if lo > 0 else 'loss' if hi < 0 else 'tie')


def build_case(fcst: pd.DataFrame, obs: pd.DataFrame, variable, singles, ensembles,
               taus, start, end, sites, nbm='NBM') -> Case:
    """Long tables to arrays. fcst: init, site, tau, model, variable, value.
    obs: site, variable, valid, obs."""
    inits = pd.date_range(start, end, freq='D')
    models = singles + ensembles + [nbm]
    f = fcst[(fcst.variable == variable) & fcst.model.isin(models)
             & fcst.tau.isin(taus) & fcst.init.between(inits[0], inits[-1])
             & fcst.site.isin(sites)]
    if f.duplicated(['init', 'site', 'tau', 'model']).any():
        raise ValueError('duplicate forecasts for one init, site, tau and model')
    A = np.full((len(inits), len(sites), len(taus), len(models)), np.nan)
    A[(f.init - inits[0]).dt.days, pd.Index(sites).get_indexer(f.site),
      pd.Index(taus).get_indexer(f.tau), pd.Index(models).get_indexer(f.model)] = f.value
    o = obs[(obs.variable == variable)].set_index(['site', 'valid']).obs
    O = np.full(A.shape[:3], np.nan)
    for s, site in enumerate(sites):
        if site not in o.index.get_level_values(0):
            continue
        one = o.loc[site]
        for t, tau in enumerate(taus):
            O[:, s, t] = one.reindex(inits + pd.Timedelta(hours=int(tau))).to_numpy()
    return Case(A, O, inits, list(sites), list(taus), list(singles), list(ensembles),
                nbm, variable)
