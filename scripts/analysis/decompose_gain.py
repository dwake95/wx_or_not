#!/usr/bin/env python3
"""P1-5: decompose the gap between the retrospective and out-of-sample gain.

The two numbers in circulation for wind_speed_10m:

    train_selector.py --rescore, conditional   +10.66 pct
    replay at a 24 h lead cap, matched          +3.11 pct

Both are computed correctly. They are not the same measurement, and the
difference is not error -- it is the accumulated effect of four population
choices plus a change of mechanism. This walks from one to the other, one
restriction at a time, so each step's contribution is attributable.

The ladder (each step ADDS a restriction to the one above):

    S0  as-trained: test period, resolved labels only
    S1  + resolution gate removed      (the evaluation gate)
    S2  + lead_time_hours >= 24        (the replay's lead cap)
    S3  + the replay's date window     (the period)
    S4  + the replay's station set     (the geography)
    S5  the replay itself              (change of MECHANISM)

S4 -> S5 is the residual: the same population scored by a different machine.
S0-S4 use the trained GBM on training_candidates features; S5 uses
selector_service.py on live lattice_model_error_stats. No filter can bridge
that, which is why it is reported as a residual and not as a step.

THE BASELINE IS HELD FIXED at always-GFS for every step. Recomputing "best
single model" per step would change the comparator mid-ladder and confound the
thing being measured. The auto-selected baseline is reported alongside, for
comparison with the published headline, but never used in the ladder.

Reads a SCHEMA, defaulting to public. Point it at a frozen snapshot when one
exists: training_cases is rebuilt in place, so a decomposition run against the
live tables during a rebuild reads a table that is missing rows it had a moment
ago.
"""
from __future__ import annotations

import argparse
import json
import pickle
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_ROOT))

from loguru import logger  # noqa: E402

from scripts.train_selector import FEATURES, featurise  # noqa: E402
from src.utils.database import get_db_connection  # noqa: E402

LOAD_SQL = """
SELECT c.case_id, c.valid_time, c.lead_time_hours, c.lead_bucket,
       c.month, c.doy, c.hour_utc, c.lat, c.lon, c.n_models,
       c.fcst_sd, c.fcst_range, c.observed_value, c.station_id,
       d.canonical_model, d.forecast_value, d.dev_from_mean, d.z_in_case,
       d.mae_7d, d.mae_30d, d.bias_7d, d.n_7d, d.is_best,
       c.label_resolved,
       rank() OVER (PARTITION BY c.case_id ORDER BY d.mae_7d NULLS LAST) AS rank_7d
FROM {schema}.training_cases c
JOIN {schema}.training_candidates d USING (case_id)
WHERE c.canon_variable = %(variable)s
  AND c.valid_time >= %(holdout)s::timestamptz
  AND NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = d.canonical_model
          AND (x.canon_variable IS NULL OR x.canon_variable = c.canon_variable))
"""


def gain_vs_fixed(pop: pd.DataFrame, baseline: str) -> dict:
    """Selector against a FIXED baseline model, on the cases that model covered.

    Matching is not optional. The baseline does not appear in every case, and
    comparing a selector measured on all cases against a baseline measured on
    its own subset is how a gain gets manufactured out of coverage.
    """
    if pop.empty:
        return {'n_cases': 0}
    shared = set(pop.loc[pop.canonical_model == baseline, 'case_id'])
    if not shared:
        return {'n_cases': int(pop.case_id.nunique()), 'n_matched': 0,
                'note': f'{baseline} covers none of these cases'}
    m = pop[pop.case_id.isin(shared)]
    sel = (m.sort_values(['case_id', 'p_best'], ascending=[True, False])
            .groupby('case_id', sort=False).first())
    base = m[m.canonical_model == baseline].groupby('case_id').abs_error.mean()
    sel_mae = float(sel.abs_error.mean())
    base_mae = float(base.mean())
    return {
        'n_cases': int(pop.case_id.nunique()),
        'n_matched': int(len(shared)),
        'matched_pct': round(100.0 * len(shared) / pop.case_id.nunique(), 1),
        'selector_mae': round(sel_mae, 4),
        'baseline': baseline,
        'baseline_mae': round(base_mae, 4),
        'gain_pct': round(100.0 * (base_mae - sel_mae) / base_mae, 2),
    }


def auto_baseline(pop: pd.DataFrame, min_coverage: float) -> dict:
    """What the published headline does: crown the best-covered single model.

    Reported for comparison only. It is NOT used in the ladder, because the
    crowned model can change from step to step.
    """
    if pop.empty:
        return {}
    n_cases = pop.case_id.nunique()
    cov = pop.groupby('canonical_model').case_id.nunique() / n_cases
    eligible = cov[cov >= min_coverage].index.tolist()
    if not eligible:
        return {'note': f'no model reaches {min_coverage:.0%} coverage; '
                        f'best is {cov.max():.1%} ({cov.idxmax()})'}
    cand = pop[pop.canonical_model.isin(eligible)]
    per_model = cand.groupby('canonical_model').abs_error.mean().sort_values()
    return {**gain_vs_fixed(pop, per_model.index[0]),
            'coverage_of_baseline': round(float(cov[per_model.index[0]]), 3)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--variable', default='wind_speed_10m')
    ap.add_argument('--schema', default='public',
                    help='read from this schema; point at a frozen snapshot')
    ap.add_argument('--holdout', default='2026-09-01')
    ap.add_argument('--baseline', default='GFS',
                    help='the FIXED baseline for the ladder')
    ap.add_argument('--lead-cap', type=int, default=24)
    ap.add_argument('--min-coverage', type=float, default=0.90)
    ap.add_argument('--replay-served-by', default='replay%')
    ap.add_argument('--out', default=None)
    a = ap.parse_args()

    pkl = _ROOT / 'models' / f'selector_{a.variable}_error.pkl'
    if not pkl.exists():
        logger.error(f'no saved selector at {pkl}')
        return 1
    saved = pickle.load(pkl.open('rb'))
    feats = saved.get('features') or FEATURES
    holdout = saved.get('holdout', a.holdout)
    logger.info(f'selector {pkl.name}, holdout {holdout}, '
                f'trained on {saved.get("n_train_cases")} cases')

    # --- the replay's own bounds, read from the pick log -------------------
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '45min'")
            cur.execute("SET work_mem = '256MB'")
            cur.execute("""
                SELECT min(valid_time), max(valid_time),
                       array_agg(DISTINCT station_id), count(*),
                       avg(pick_abs_error), avg(baseline_abs_error)
                FROM selector_pick_log
                WHERE served_by LIKE %s AND canon_variable = %s
                  AND scored_at IS NOT NULL
            """, (a.replay_served_by, a.variable))
            r_lo, r_hi, r_stations, r_n, r_pick_mae, r_base_mae = cur.fetchone()
            # S5: the replay's own matched gain, on cases the baseline covered.
            cur.execute("""
                SELECT count(*), avg(pick_abs_error), avg(baseline_abs_error)
                FROM selector_pick_log
                WHERE served_by LIKE %s AND canon_variable = %s
                  AND scored_at IS NOT NULL
                  AND pick_abs_error IS NOT NULL
                  AND baseline_abs_error IS NOT NULL
            """, (a.replay_served_by, a.variable))
            s5_n, s5_pick, s5_base = cur.fetchone()

        logger.info(f'replay: {r_n:,} scored picks, '
                    f'{r_lo:%Y-%m-%d} to {r_hi:%Y-%m-%d}, '
                    f'{len(r_stations)} stations')

        sql = LOAD_SQL.format(schema=a.schema)
        logger.info(f'loading {a.schema}.training_cases ...')
        df = pd.read_sql(sql, conn, params={'variable': a.variable,
                                            'holdout': holdout})
    logger.info(f'{len(df):,} candidate rows over {df.case_id.nunique():,} cases')

    pop = featurise(df)
    pop['model_id'] = pop.canonical_model.map(saved['model_ids']).fillna(-1).astype(int)
    pred = saved['model'].predict(pop[feats])
    pop['p_best'] = -pred if saved.get('objective', 'error') == 'error' else pred

    steps = []

    s0 = pop[pop.label_resolved]
    steps.append(('S0  as trained: test period, resolved labels only', s0))

    s1 = pop
    steps.append(('S1  + resolution gate removed', s1))

    s2 = s1[s1.lead_time_hours >= a.lead_cap]
    steps.append((f'S2  + lead >= {a.lead_cap} h', s2))

    s3 = s2[(s2.valid_time >= r_lo) & (s2.valid_time <= r_hi)]
    steps.append(('S3  + the replay date window', s3))

    s4 = s3[s3.station_id.isin(set(r_stations))]
    steps.append(('S4  + the replay station set', s4))

    result = {'generated_at': datetime.now(timezone.utc).isoformat(),
              'variable': a.variable, 'schema': a.schema,
              'selector': pkl.name, 'holdout': str(holdout),
              'fixed_baseline': a.baseline,
              'replay': {'n_scored': int(r_n),
                         'valid_time_from': str(r_lo), 'valid_time_to': str(r_hi),
                         'n_stations': len(r_stations)},
              'ladder': []}

    prev = None
    logger.success(f'LADDER -- gain against a FIXED always-{a.baseline} baseline')
    for label, sub in steps:
        g = gain_vs_fixed(sub, a.baseline)
        auto = auto_baseline(sub, a.min_coverage)
        delta = (None if prev is None or 'gain_pct' not in g or prev is None
                 else round(g['gain_pct'] - prev, 2))
        entry = {'step': label, **g, 'delta_from_previous_pp': delta,
                 'auto_baseline': auto}
        result['ladder'].append(entry)
        if 'gain_pct' in g:
            logger.info(f"  {label:<46} n={g['n_matched']:>8,}  "
                        f"sel {g['selector_mae']:.4f} vs {a.baseline} "
                        f"{g['baseline_mae']:.4f}  "
                        f"gain {g['gain_pct']:+6.2f} pct"
                        + (f'  ({delta:+.2f} pp)' if delta is not None else ''))
            prev = g['gain_pct']
        else:
            logger.warning(f"  {label:<46} {g}")

    if s5_n and s5_base:
        s5_gain = 100.0 * (float(s5_base) - float(s5_pick)) / float(s5_base)
        result['ladder'].append({
            'step': 'S5  the replay itself (CHANGE OF MECHANISM)',
            'n_matched': int(s5_n),
            'selector_mae': round(float(s5_pick), 4),
            'baseline': a.baseline,
            'baseline_mae': round(float(s5_base), 4),
            'gain_pct': round(s5_gain, 2),
            'delta_from_previous_pp': (round(s5_gain - prev, 2)
                                       if prev is not None else None),
            'note': 'Not a filter. Different machine on the same population: '
                    'selector_service.py reading live lattice_model_error_stats, '
                    'against a GBM reading training_candidates features. The '
                    'S4 -> S5 delta is the residual, not an attributable step.',
        })
        logger.info(f"  {'S5  the replay itself (MECHANISM)':<46} "
                    f"n={int(s5_n):>8,}  sel {float(s5_pick):.4f} vs "
                    f"{a.baseline} {float(s5_base):.4f}  "
                    f"gain {s5_gain:+6.2f} pct"
                    + (f'  ({s5_gain - prev:+.2f} pp residual)'
                       if prev is not None else ''))

    out = Path(a.out or _ROOT / 'output' / f'p1_5_decomposition_{a.variable}.json')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.success(f'written to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
