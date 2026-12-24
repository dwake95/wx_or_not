#!/usr/bin/env python3
"""Run the two pre-registered tests and write every result, win or lose.

    python scripts/per_lead/score.py long
    python scripts/per_lead/score.py full
    python scripts/per_lead/score.py full --nbm-hour 13     # check S1
    python scripts/per_lead/score.py long --core-only       # check S2
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from common import OUT, TAUS, VARIABLES, sites  # noqa: E402
from src.verification import per_lead_blend as plb  # noqa: E402

BASE = ['GFS', 'ECMWF_IFS', 'ECMWF_AIFS', 'HRRR']
MORE = ['CMC_GDPS', 'DWD_ICON_GLOBAL', 'UKMO_GLOBAL', 'JMA_GSM', 'MF_ARPEGE_WORLD']
ENS = ['GEFS_MEAN', 'ECMWF_ENS_MEAN', 'AIFS_ENS_MEAN']
TESTS = {
    'long': dict(singles=BASE, start='2025-07-15', score='2025-09-15', end='2026-12-20'),
    'full': dict(singles=BASE + MORE, start='2026-09-22', score='2026-11-01',
                 end='2026-12-20'),
}
OURS = ['pick_run', 'pick_tau', 'blend_equal', 'blend_run', 'blend_tau',
        'blend_tau_plus', 'blend_tau_all']
OPP = ['ens:NBM', 'ens:ECMWF_ENS_MEAN', 'ens:AIFS_ENS_MEAN', 'ens:GEFS_MEAN']
PAIRS = ([('pick_tau', 'pick_run'), ('blend_tau', 'pick_tau'), ('blend_tau', 'pick_run'),
          ('blend_tau', 'blend_run'), ('blend_tau', 'blend_equal')]
         + [(a, o) for a in ('pick_tau', 'blend_tau', 'blend_tau_plus') for o in OPP]
         + [('blend_tau_all', 'ens:NBM')]
         + [(a, 'ens:NBM as issued') for a in ('pick_tau', 'blend_tau', 'blend_tau_plus')])
BANDS = {'12-24 h': (12, 24), '30-48 h': (30, 48), '60-96 h': (60, 96),
         '108-168 h': (108, 168), 'all': (12, 168)}
WIND_EVENT = 9.0


def load(singles, nbm_hour):
    dirs = [OUT / 'dynamical' / k for k in ('gfs', 'aifs', 'hrrr', 'gefs', 'ifs_ens',
                                            'aifs_ens')] + [OUT / f'nbm{nbm_hour:02d}']
    dirs += [OUT / 'open_meteo' / m for m in singles if m in MORE]
    f = pd.concat([pd.read_parquet(d) for d in dirs], ignore_index=True)
    return f, pd.read_parquet(OUT / 'obs.parquet')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('test', choices=TESTS)
    ap.add_argument('--nbm-hour', type=int, default=7)
    ap.add_argument('--core-only', action='store_true')
    ap.add_argument('--out', default=str(OUT / 'results'))
    a = ap.parse_args()
    cfg = TESTS[a.test]
    st = sites()
    if a.core_only:
        st = st[st.core]
    tag = a.test + (f'_nbm{a.nbm_hour}' if a.nbm_hour != 7 else '') + (
        '_core' if a.core_only else '')
    taus = [t for t in TAUS if a.nbm_hour == 7 or t >= 24]
    fcst, obs = load(cfg['singles'], a.nbm_hour)
    mae_rows, pair_rows, event_rows, pick_rows, meta = [], [], [], [], {}
    for var in VARIABLES:
        case = plb.build_case(fcst, obs, var, cfg['singles'], ENS, taus,
                              cfg['start'], cfg['end'], st.site.tolist())
        fixed, chosen = plb.arms(case, corrected=True)
        raw, _ = plb.arms(case, corrected=False)
        scored = case.matched() & (case.inits >= cfg['score'])[:, None, None]
        present = np.isfinite(case.obs) & (case.inits >= cfg['score'])[:, None, None]
        meta[var] = dict(
            cases=int(scored.sum()), with_obs=int(present.sum()),
            inits=int(scored.any((1, 2)).sum()), sites=int(scored.any((0, 2)).sum()),
            reaches={m: int(max([t for t, r in zip(taus, case.reaches()[:, i]) if r] or [0]))
                     for i, m in enumerate(case.models)})
        err = {k: np.abs(v - case.obs) for k, v in fixed.items()}
        # NBM arrives already corrected; a second correction hurts it at long
        # range, so our blend is also held against NBM as issued. (Exploratory.)
        err['ens:NBM as issued'] = np.abs(raw['ens:NBM'] - case.obs)
        # Every arm that exists at a tau must have a value on every scored case.
        for k, e in err.items():
            miss = ~np.isfinite(e) & scored
            t_missing = miss.any((0, 1))
            covered = np.isfinite(np.where(scored, e, np.nan)).any((0, 1))
            if (t_missing & covered).any():
                raise RuntimeError(f'{var} {k}: gaps inside scored cases')
        if var == 'wind_speed_10m':
            # Exploratory: every arm, opponents included, gets its own trigger.
            shifted = {k: fixed[k] - (plb.calibrated_trigger(
                fixed[k], case.obs, taus, WIND_EVENT)[:, None] - WIND_EVENT)
                for k in OURS + OPP}
        winter = np.isin(case.inits.month, [12, 1, 2, 3])
        for season, keep in (('all', slice(None)), ('dec-mar', winter)):
            m0 = np.zeros_like(scored)
            m0[keep] = scored[keep]
            for t, tau in enumerate(taus):
                m = m0[:, :, t]
                if not m.any():
                    continue
                for k in fixed:
                    if not np.isfinite(fixed[k][:, :, t][m]).all():
                        continue
                    mae_rows.append(dict(
                        variable=var, season=season, tau=tau, arm=k, n=int(m.sum()),
                        mae=err[k][:, :, t][m].mean(),
                        bias=(fixed[k] - case.obs)[:, :, t][m].mean(),
                        mae_uncorrected=np.abs(raw[k] - case.obs)[:, :, t][m].mean()))
            for ours, theirs in PAIRS:
                for t, tau in enumerate(taus):
                    if m0[:, :, t].any():
                        pair_rows.append(dict(
                            variable=var, season=season, scope=str(tau), ours=ours,
                            opponent=theirs, **plb.compare(
                                {ours: err[ours][:, :, t], theirs: err[theirs][:, :, t]},
                                m0[:, :, t], case.inits, ours, theirs)))
                for band, (lo, hi) in BANDS.items():
                    m = m0.copy()
                    m[:, :, [not lo <= t <= hi for t in taus]] = False
                    pair_rows.append(dict(variable=var, season=season, scope=band,
                                          ours=ours, opponent=theirs,
                                          **plb.compare(err, m, case.inits, ours, theirs)))
            if var == 'wind_speed_10m':
                for band, (lo, hi) in BANDS.items():
                    m = m0.copy()
                    m[:, :, [not lo <= t <= hi for t in taus]] = False
                    for how, fc in (('as forecast', fixed), ('calibrated', shifted)):
                        for k in OURS + OPP:
                            event_rows.append(dict(
                                trigger=how, season=season, scope=band, arm=k,
                                **plb.event_scores(fc[k], case.obs, m, WIND_EVENT),
                                **plb.csi_difference(fc[k], fc['ens:NBM'], case.obs, m,
                                                     case.inits, WIND_EVENT)))
        for t, tau in enumerate(taus):
            c = chosen[:, :, t][scored[:, :, t]]
            pick_rows += [dict(variable=var, tau=tau, model=mm,
                               share=float((c == i).mean()) if c.size else np.nan)
                          for i, mm in enumerate(case.singles)]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in (('mae', mae_rows), ('pairs', pair_rows), ('events', event_rows),
                       ('pick_share', pick_rows)):
        pd.DataFrame(rows).round(4).to_csv(out / f'{tag}_{name}.csv', index=False)
    (out / f'{tag}_meta.json').write_text(json.dumps(dict(test=a.test, **cfg, **meta), indent=1))
    print(tag, json.dumps(meta))


if __name__ == '__main__':
    main()
