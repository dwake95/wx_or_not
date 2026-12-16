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
from src.utils.coverage import best_covered_model  # noqa: E402
from src.utils.database import get_db_connection  # noqa: E402

LOAD_SQL = """
SELECT c.case_id, c.valid_time, c.lead_time_hours, c.lead_bucket,
       c.month, c.doy, c.hour_utc, c.lat, c.lon, c.n_models,
       c.fcst_sd, c.fcst_range, c.observed_value, c.station_id,
       d.canonical_model, d.forecast_value, d.dev_from_mean, d.z_in_case,
       d.mae_7d, d.mae_30d, d.bias_7d, d.n_7d, d.is_best,
       c.label_resolved,
       rank() OVER (PARTITION BY c.case_id ORDER BY d.mae_7d NULLS LAST) AS rank_7d
FROM {cases} c
JOIN {candidates} d USING (case_id)
WHERE c.canon_variable = %(variable)s
  AND c.valid_time >= %(holdout)s::timestamptz
  AND NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = d.canonical_model
          AND (x.canon_variable IS NULL OR x.canon_variable = c.canon_variable))
"""


def _corrected(pop: pd.DataFrame) -> pd.Series:
    """forecast - bias_7d, the same correction selector_service applies.

    error e = forecast - obs, so bias_7d is a mean of (forecast - obs) and the
    corrected value is forecast - bias. Where bias_7d is missing the raw value
    stands, which is also what the service does: no history, no correction.
    """
    return pop.forecast_value - pop.bias_7d.fillna(0.0)


def corrected_comparators(pop: pd.DataFrame, covered_model: str) -> dict:
    """The two comparisons that decide whether the RANKER earns its place.

    All three contenders are bias-corrected. Comparing a corrected baseline
    against an uncorrected pick, or the reverse, measures the correction and
    reports it as selection skill -- which is the single easiest way to make a
    ranker look good or bad by accident.

      * corrected best-COVERED single model: the honest "do nothing clever"
        option. Not GFS, which covers 16 pct of live station-hours.
      * corrected skill-weighted blend, weights proportional to 1/mae_7d:
        the option that uses every model without ranking them. If the
        selector cannot beat this, the ranking step is not earning its cost --
        a blend needs no model, no training and no holdout.
    """
    if pop.empty:
        return {}
    p = pop.copy()
    p['corrected'] = _corrected(p)
    p['abs_error_corrected'] = (p.corrected - p.observed_value).abs()

    # The pick, corrected: one row per case, chosen by the ranker.
    sel = (p.sort_values(['case_id', 'p_best'], ascending=[True, False])
            .groupby('case_id', sort=False).first())

    # The corrected best-covered single model, on the cases it covers.
    base = p[p.canonical_model == covered_model].groupby('case_id').first()
    shared = sel.index.intersection(base.index)

    # The corrected skill-weighted blend. 1/mae_7d, so a model with no
    # rolling history contributes nothing rather than contributing equally --
    # an unweighted average would hand a brand-new model the same say as one
    # with 30 days of verified skill.
    w = p[p.mae_7d.notna() & (p.mae_7d > 0)].copy()
    w['wt'] = 1.0 / w.mae_7d
    w['wv'] = w.wt * w.corrected
    agg = w.groupby('case_id').agg(wv=('wv', 'sum'), wt=('wt', 'sum'),
                                   n=('wt', 'size'),
                                   obs=('observed_value', 'first'))
    agg = agg[agg.wt > 0]
    agg['blend'] = agg.wv / agg.wt
    agg['abs_error'] = (agg.blend - agg.obs).abs()

    out = {}
    if len(shared):
        out['vs_corrected_covered_model'] = {
            'baseline': covered_model,
            'n_matched': int(len(shared)),
            'selector_mae_corrected': round(
                float(sel.loc[shared].abs_error_corrected.mean()), 4),
            'baseline_mae_corrected': round(
                float(base.loc[shared].abs_error_corrected.mean()), 4),
        }
        d = out['vs_corrected_covered_model']
        d['gain_pct'] = round(100 * (d['baseline_mae_corrected']
                                     - d['selector_mae_corrected'])
                              / d['baseline_mae_corrected'], 2)

    shared_b = sel.index.intersection(agg.index)
    if len(shared_b):
        out['vs_corrected_skill_blend'] = {
            'n_matched': int(len(shared_b)),
            'mean_members': round(float(agg.loc[shared_b].n.mean()), 1),
            'selector_mae_corrected': round(
                float(sel.loc[shared_b].abs_error_corrected.mean()), 4),
            'blend_mae_corrected': round(
                float(agg.loc[shared_b].abs_error.mean()), 4),
        }
        d = out['vs_corrected_skill_blend']
        d['gain_pct'] = round(100 * (d['blend_mae_corrected']
                                     - d['selector_mae_corrected'])
                              / d['blend_mae_corrected'], 2)
    return out


def resolve_tables(release: str | None, schema: str) -> tuple:
    """Where the feature store actually is, from the manifest when given.

    A snapshot's layout is recorded, not implied: S-2026-12-16 lives at
    public.snap_2026_12_16__training_cases rather than in a schema, because
    the role lacked CREATE on the database. Reading the manifest means an
    analysis can never silently run against the LIVE tables while reporting a
    snapshot id -- which is the mistake that would be hardest to notice and
    worst to publish.
    """
    if not release:
        return f'{schema}.training_cases', f'{schema}.training_candidates'
    path = _ROOT / 'releases' / f'{release}.json'
    if not path.exists():
        raise SystemExit(f'no manifest at {path}')
    man = json.loads(path.read_text())
    read_from = man.get('read_from') or []
    found = {}
    for q in read_from:
        for t in ('training_cases', 'training_candidates'):
            if q.endswith(t):
                found[t] = q
    missing = {'training_cases', 'training_candidates'} - set(found)
    if missing:
        raise SystemExit(f'{release} manifest does not name {sorted(missing)}; '
                         f'read_from = {read_from}')
    logger.info(f'release {release}: layout={man.get("layout")}, '
                f'cut {man.get("created_at")}, '
                f'git {str(man.get("git_sha"))[:9]} '
                f'dirty={man.get("git_dirty")}')
    if man.get('trim', {}).get('applied'):
        logger.warning(f'  TRIMMED snapshot: {man["trim"]}. Every figure below '
                       f'is computed on the retained period only.')
    return found['training_cases'], found['training_candidates']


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
    ap.add_argument('--release', default=None, metavar='SNAPSHOT_ID',
                    help='read the tables named in releases/<id>.json. Preferred '
                         'over --schema: the manifest records which LAYOUT a '
                         'snapshot used (a schema, or prefixed tables in public '
                         'when the role lacked CREATE on the database), so a '
                         'caller never has to infer table names from a naming '
                         'convention that does not always hold.')
    ap.add_argument('--schema', default='public',
                    help='fallback when --release is not given')
    ap.add_argument('--holdout', default='2026-09-01')
    ap.add_argument('--baseline', default='GFS',
                    help='the FIXED baseline for the ladder')
    ap.add_argument('--lead-cap', type=int, default=24)
    ap.add_argument('--covered-model', default=None,
                    help='baseline for the corrected comparison. Default: the '
                         'best-covered model from model_coverage, which is the '
                         'whole point -- GFS covers 16 pct of live '
                         'station-hours.')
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
            # The pick log records ONE baseline, chosen at serve time. Read its
            # name rather than assuming it matches --baseline: running the
            # ladder against CMC_GDPS while S5 silently reported GFS numbers
            # under a CMC_GDPS heading is exactly the kind of mislabel that
            # survives into a proposal.
            cur.execute("""
                SELECT count(*), avg(pick_abs_error), avg(baseline_abs_error),
                       mode() WITHIN GROUP (ORDER BY baseline_model)
                FROM selector_pick_log
                WHERE served_by LIKE %s AND canon_variable = %s
                  AND scored_at IS NOT NULL
                  AND pick_abs_error IS NOT NULL
                  AND baseline_abs_error IS NOT NULL
            """, (a.replay_served_by, a.variable))
            s5_n, s5_pick, s5_base, s5_base_model = cur.fetchone()

            # Resolved inside the cursor block. It was outside, which raised
            # "cursor already closed" -- the `with conn.cursor()` had exited
            # two statements earlier.
            best = (best_covered_model(cur, a.variable)
                    if not a.covered_model else None)

        logger.info(f'replay: {r_n:,} scored picks, '
                    f'{r_lo:%Y-%m-%d} to {r_hi:%Y-%m-%d}, '
                    f'{len(r_stations)} stations')

        if not a.covered_model:
            if not best:
                raise SystemExit('model_coverage is empty; run '
                                 'scripts/refresh_model_coverage.py first')
            a.covered_model = best['model']
            logger.info(f'best-covered model for {a.variable}: '
                        f'{a.covered_model} '
                        f'({100*best["coverage_share"]:.1f} pct of live '
                        f'station-hours, as of {best["as_of_date"]})')
            result_cov = {'model': a.covered_model,
                          'coverage_share': best['coverage_share'],
                          'as_of_date': str(best['as_of_date'])}
        else:
            result_cov = {'model': a.covered_model, 'coverage_share': None,
                          'as_of_date': None}

        cases, candidates = resolve_tables(a.release, a.schema)
        sql = LOAD_SQL.format(cases=cases, candidates=candidates)
        logger.info(f'loading {cases} ...')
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
              'variable': a.variable,
              'release': a.release, 'cases_table': cases,
              'candidates_table': candidates,
              'selector': pkl.name, 'holdout': str(holdout),
              'fixed_baseline': a.baseline,
              'covered_baseline': None,  # filled below once resolved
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
            'baseline': s5_base_model,
            'baseline_matches_ladder': (s5_base_model == a.baseline),
            'baseline_mae': round(float(s5_base), 4),
            'gain_pct': round(s5_gain, 2),
            'delta_from_previous_pp': (round(s5_gain - prev, 2)
                                       if (prev is not None
                                           and s5_base_model == a.baseline)
                                       else None),
            'note': 'Not a filter. Different machine on the same population: '
                    'selector_service.py reading live lattice_model_error_stats, '
                    'against a GBM reading training_candidates features. The '
                    'S4 -> S5 delta is the residual, not an attributable step.',
        })
        if s5_base_model != a.baseline:
            logger.warning(
                f'  S5 baseline is {s5_base_model} (what the pick log recorded '
                f'at serve time), NOT the ladder\'s {a.baseline}. The S4 -> S5 '
                f'delta is therefore NOT comparable and is suppressed.')
        logger.info(f"  {'S5  the replay itself (MECHANISM)':<46} "
                    f"n={int(s5_n):>8,}  sel {float(s5_pick):.4f} vs "
                    f"{s5_base_model} {float(s5_base):.4f}  "
                    f"gain {s5_gain:+6.2f} pct"
                    + (f'  ({s5_gain - prev:+.2f} pp residual)'
                       if (prev is not None and s5_base_model == a.baseline)
                       else ''))

    # B1 and B2: the two comparisons that decide whether the ranker earns its
    # place. Reported at the broad population (S2) and at the replay-comparable
    # one (S4), because a blend that wins on 380 k cases and loses on 67 k is a
    # different finding from one that wins on both.
    logger.success(f'CORRECTED COMPARATORS (baseline chosen by coverage: '
                   f'{a.covered_model})')
    result['covered_baseline'] = result_cov
    result['corrected_comparators'] = {}
    for label, sub in (('S2', s2), ('S4', s4)):
        comp = corrected_comparators(sub, a.covered_model)
        result['corrected_comparators'][label] = comp
        for key, d in comp.items():
            if key == 'vs_corrected_covered_model':
                logger.info(f"  {label} B1 vs corrected always-{d['baseline']:<12} "
                            f"n={d['n_matched']:>8,}  "
                            f"sel {d['selector_mae_corrected']:.4f} vs "
                            f"{d['baseline_mae_corrected']:.4f}  "
                            f"gain {d['gain_pct']:+6.2f} pct")
            else:
                logger.info(f"  {label} B2 vs corrected skill blend        "
                            f"n={d['n_matched']:>8,}  "
                            f"sel {d['selector_mae_corrected']:.4f} vs "
                            f"{d['blend_mae_corrected']:.4f}  "
                            f"gain {d['gain_pct']:+6.2f} pct "
                            f"({d['mean_members']:.1f} members)")

    out = Path(a.out or _ROOT / 'output' / f'p1_5_decomposition_{a.variable}.json')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.success(f'written to {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
