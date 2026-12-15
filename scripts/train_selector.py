#!/usr/bin/env python3
"""
Stage 7: train the Wx_or_0 selector, and prove it is worth having.

Three departures from the model this replaces, each for a measured reason.

TIME-BASED HOLDOUT. The previous trainer used train_test_split with a random
seed. Observations one hour apart at the same station are near-duplicates, so a
random split puts copies of the training rows into the test set and the score
stops meaning anything. The split here is a date: train before it, test after,
with a gap so no case straddles the boundary.

PER-CANDIDATE SCORING. The previous trainer was a multiclass classifier whose
label encoder was fitted on whichever models happened to appear, so a new
member broke the model and a member with few rows was unlearnable. Here each
candidate is scored on its own and the selector takes the argmax within a case,
so the roster can change between runs.

BASELINES, REPORTED ALWAYS. A selector is only worth running if it beats the
obvious rules. Three are computed on the same held-out rows:

  climatology  -- always pick the model with the best training-set record for
                  this variable and lead bucket. No features, no inference.
  recent_best  -- pick whoever had the lowest 7-day MAE as of the decision
                  time. One column, no model, and genuinely hard to beat.
  oracle       -- pick the true best. The ceiling; the gap to it is the
                  headroom that remains.

The number that matters is not accuracy, it is the error the user actually
eats: mean absolute error of the forecast the selector chose. A selector can
pick the winner less often and still deliver lower error by losing cheaply.

Usage
-----
  train_selector.py --variable temperature_2m
  train_selector.py --variable all --holdout 2026-09-01
"""
import argparse
import pickle
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.utils.database import get_db_connection

MODEL_DIR = Path(__file__).parent.parent / 'models'
VARIABLES = ['temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
             'wind_speed_10m', 'wind_gust_10m', 'cloud_cover']

# No case may appear on both sides of the split. Cases are keyed by valid_time
# but decided at valid_time - lead, and lead reaches 360 h, so a case tested
# just after the cutoff could have been decided well before it. The gap is
# wider than the longest lead for that reason.
HOLDOUT_GAP_DAYS = 16

# Training loads scan tens of millions of rows; the server default is tuned for
# collectors. Set per-session in load(), never globally.
LOAD_STATEMENT_TIMEOUT = '45min'

# Minimum share of test cases a model must appear in to serve as the fixed-model
# baseline. The matched-subset re-scoring below already makes the comparison
# fair; this threshold is a separate guard on how REPRESENTATIVE the baseline's
# case set is, and it exists because the first version of that baseline crowned
# NBM on 7 short-lead rows.
#
# 0.90 is inherited from the hindcast, where five dense models shared a case
# grid. The live roster is sparser and has grown over time -- measured on
# 2026-12-14, the best-covered member for wind_speed_10m since the 2026-09-01
# holdout is GFS at 67.9%, so at 0.90 no baseline is computed at all. Lower it
# deliberately and the reported name carries the coverage, so the number can
# never be read as an unconditional comparison.
MIN_COVERAGE = 0.90

FEATURES = [
    'lead_time_hours', 'lead_bucket', 'month', 'hour_sin', 'hour_cos',
    'doy_sin', 'doy_cos', 'lat', 'lon', 'n_models',
    'fcst_sd', 'fcst_range', 'dev_from_mean', 'z_in_case',
    'mae_7d', 'mae_30d', 'bias_7d', 'n_7d', 'rank_7d',
]
# model_id was here and is deliberately gone -- but NOT because removing it
# scores better. Ablated with --drop-feature model_id, population gain moved:
#
#   wind_gust_10m    +23.10% -> +23.14%   (better by 0.04pp)
#   temperature_2m   +20.04% -> +19.97%   (worse  by 0.07pp)
#
# Both are noise. The feature is not load-bearing in either direction, and its
# 0.107 importance on gust was capacity spent on identity that dev_from_mean,
# z_in_case and the rolling-skill columns already carry.
#
# The reason to drop it is generalisation, paid for at ~0.07pp. The live feed
# serves 19 models and training saw 8, so an identity feature hands all 11
# unseen members the same meaningless id -- and the sparsest live feeds are
# exactly the ones training knows best (GFS 768 future rows, HRRR 400, against
# ~6,700 each for JMA_GSM, CMC_GDPS, DWD_ICON_GLOBAL and UKMO_GLOBAL). Scoring
# on conditions and recent skill alone extends to a member that did not exist
# at training time, which is the point of scoring one candidate at a time.


def load(variable: str, limit: int | None, since: str | None,
         train_on: str = 'resolved') -> pd.DataFrame:
    sql = """
        SELECT c.case_id, c.valid_time, c.lead_time_hours, c.lead_bucket,
               c.month, c.doy, c.hour_utc, c.lat, c.lon, c.n_models,
               c.fcst_sd, c.fcst_range, c.observed_value,
               d.canonical_model, d.forecast_value, d.dev_from_mean, d.z_in_case,
               d.mae_7d, d.mae_30d, d.bias_7d, d.n_7d, d.is_best,
               c.label_resolved,
               -- Derived, not stored: a within-case ordering by recent skill.
               rank() OVER (PARTITION BY c.case_id ORDER BY d.mae_7d NULLS LAST) AS rank_7d
        FROM training_cases c
        JOIN training_candidates d USING (case_id)
        WHERE c.canon_variable = %s
          {gate}
          AND NOT EXISTS (
                SELECT 1 FROM lattice_exclusions x
                WHERE x.model_name = d.canonical_model
                  AND (x.canon_variable IS NULL OR x.canon_variable = c.canon_variable))
          AND (%s::timestamptz IS NULL OR c.valid_time >= %s::timestamptz)
        -- No ORDER BY on purpose. Sorting 20M rows server-side cost minutes and
        -- bought nothing: the split filters on valid_time, and every consumer
        -- (train/test, pick_and_score, the ranker's qid) sorts explicitly.
    """
    # The resolution gate protects is_best, which only the 'rank' objective
    # consumes. Error regression trains on abs_error, where quantising the
    # observation shifts every candidate in a case by the SAME offset -- it
    # perturbs each candidate's error identically instead of swapping a winner.
    # So under train_on='all' the gate is dropped for training and reapplied to
    # the test set, keeping delivered MAE comparable to the resolved-only runs.
    sql = sql.format(gate='' if train_on == 'all' else 'AND c.label_resolved')
    if limit:
        sql += f" LIMIT {int(limit)}"
    with get_db_connection() as conn:
        # The server default statement_timeout is 5 min, right for a collector
        # and wrong for a 20M-row training load -- which is what killed the
        # first six-variable retrain. Raised for this session only.
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = %s", (LOAD_STATEMENT_TIMEOUT,))
            cur.execute("SET work_mem = '256MB'")
        df = pd.read_sql(sql, conn, params=(variable, since, since))
    logger.info(f"[{variable}] {len(df):,} candidate rows over {df.case_id.nunique():,} cases "
                f"(train_on={train_on})")
    return df


def featurise(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    # Hour and day-of-year are circular: hour 23 sits next to hour 0, and a
    # tree given the raw integer has to spend splits rediscovering that.
    df['hour_sin'] = np.sin(2 * np.pi * df.hour_utc / 24)
    df['hour_cos'] = np.cos(2 * np.pi * df.hour_utc / 24)
    df['doy_sin'] = np.sin(2 * np.pi * df.doy / 365.25)
    df['doy_cos'] = np.cos(2 * np.pi * df.doy / 365.25)
    df['abs_error'] = (df.forecast_value - df.observed_value).abs()
    return df


def split(df: pd.DataFrame, holdout: pd.Timestamp):
    gap = holdout - pd.Timedelta(days=HOLDOUT_GAP_DAYS)
    train = df[df.valid_time < gap]
    # The test side is always restricted to resolved labels, even when training
    # saw everything: hit_rate and the oracle both read is_best, and an
    # unresolved case cannot say who won. Holding the test set fixed is what
    # makes train_on='resolved' and train_on='all' comparable at all.
    test = df[(df.valid_time >= holdout) & df.label_resolved]
    logger.info(f"train < {gap:%Y-%m-%d}: {train.case_id.nunique():,} cases | "
                f"test >= {holdout:%Y-%m-%d}: {test.case_id.nunique():,} cases "
                f"(resolved labels only)")
    return train, test


def pick_and_score(test: pd.DataFrame, score_col: str, ascending: bool) -> dict:
    """Choose one candidate per case by score_col and report what it cost."""
    t = test.sort_values(['case_id', score_col], ascending=[True, ascending])
    chosen = t.groupby('case_id', sort=False).first()
    # is_best is unusable on unresolved cases, so hit_rate is NaN there and
    # only delivered MAE -- which needs no label at all -- is reported.
    hit = chosen.is_best.astype('float').mean()
    return {
        'hit_rate': float('nan') if pd.isna(hit) else float(hit * 100),
        'mae': float(chosen.abs_error.mean()),
    }



def population_report(variable: str, holdout: str, clf, model_ids: dict,
                      objective: str, feats: list | None = None,
                      min_coverage: float = MIN_COVERAGE) -> dict:
    """Re-score the fitted selector on EVERY test case, resolved or not.

    Why this exists. The headline comparison is computed on cases whose label
    the observation could resolve -- margin >= one observation step. That gate
    belongs in training (measured: dropping it cost wind_speed 0.14 MAE), but
    using it for evaluation quietly reports a conditional number: resolved
    cases are exactly the cases where the models disagree most, which is where
    a selector has the most to win. Test-period coverage runs from 27.5%
    (cloud_cover) to 91.6% (dewpoint_2m), and the reported gain tracks it
    inversely -- so the gate was inflating the claim in proportion to how much
    of the population it hid.

    Delivered MAE needs no label: it is |forecast - observation| for whichever
    candidate the selector chose. So it is well defined on the cases the gate
    excludes, and this reports it over the whole population. Hit rate and the
    oracle still require is_best and stay on the resolved subset.
    """
    pop = featurise(load(variable, None, holdout, 'all'))
    if pop.empty:
        return {}
    # A model absent from training gets -1 rather than NaN: it must still be
    # scoreable, just without a learned identity.
    pop['model_id'] = pop.canonical_model.map(model_ids).fillna(-1).astype(int)
    feats = feats or FEATURES
    pred = clf.predict(pop[feats])
    pop['p_best'] = -pred if objective == 'error' else pred

    n_cases = pop.case_id.nunique()
    sel = pick_and_score(pop, 'p_best', ascending=False)
    out = {'selector': sel, 'n_cases': n_cases}

    coverage = pop.groupby('canonical_model').case_id.nunique() / n_cases
    eligible = coverage[coverage >= min_coverage].index.tolist()
    if eligible:
        cand = pop[pop.canonical_model.isin(eligible)]
        per_model = cand.groupby('canonical_model').abs_error.mean().sort_values()
        winner = per_model.index[0]
        shared = set(pop.loc[pop.canonical_model == winner, 'case_id'])
        matched = pop[pop.case_id.isin(shared)]
        sel_m = pick_and_score(matched, 'p_best', ascending=False)
        out['fixed'] = {'name': winner, 'mae': float(per_model.iloc[0]),
                        'n': len(shared)}
        out['selector_matched'] = sel_m
        gain = per_model.iloc[0] - sel_m['mae']
        out['gain'] = float(gain)
        out['gain_pct'] = float(100 * gain / per_model.iloc[0])

    logger.success(f"[{variable}] POPULATION comparison -- all {n_cases:,} test "
                   f"cases, gate removed from evaluation")
    logger.info(f"    selector            delivered MAE {sel['mae']:.4f}  "
                f"(all {n_cases:,} cases)")
    if 'fixed' in out:
        # The gain is computed on the matched subset, so the matched selector
        # MAE is printed beside the baseline. Printing only the all-cases
        # selector MAE next to a matched baseline invites the reader to
        # subtract two numbers that were measured on different populations --
        # which gives a different gain from the one on the next line.
        logger.info(f"    selector (matched)  delivered MAE "
                    f"{out['selector_matched']['mae']:.4f}  "
                    f"(the {out['fixed']['n']:,} cases below)")
        logger.info(f"    always-{out['fixed']['name']:<12} delivered MAE "
                    f"{out['fixed']['mae']:.4f}  "
                    f"(matched on {out['fixed']['n']:,} cases, "
                    f"{100*out['fixed']['n']/n_cases:.1f}% of population)")
        logger.info(f"    => population gain {out['gain']:+.4f} MAE "
                    f"({out['gain_pct']:+.2f}%) on the matched cases")
    return out


def train_variable(variable: str, holdout: str, limit: int | None,
                   min_coverage: float = MIN_COVERAGE,
                   since: str | None = None, objective: str = 'error',
                   train_on: str = 'resolved',
                   drop: tuple[str, ...] = ()) -> dict:
    import xgboost as xgb

    if train_on == 'all' and objective == 'rank':
        logger.error("train_on=all with objective=rank would train on is_best "
                     "labels the observation cannot order; refusing")
        return {}

    df = featurise(load(variable, limit, since, train_on))
    if df.empty:
        logger.warning(f"[{variable}] nothing to train on")
        return {}

    models = sorted(df.canonical_model.unique())
    model_ids = {m: i for i, m in enumerate(models)}
    df['model_id'] = df.canonical_model.map(model_ids)

    train, test = split(df, pd.Timestamp(holdout, tz='UTC'))
    if train.empty or test.empty:
        logger.error(f"[{variable}] holdout {holdout} leaves one side empty")
        return {}

    train = train.sort_values('case_id')
    test = test.sort_values('case_id').copy()

    # Ablation support: fit on FEATURES minus whatever was dropped, so a
    # feature whose importance looks suspicious can be removed and the cost
    # measured in delivered MAE rather than argued about.
    feats = [f for f in FEATURES if f not in drop]
    if drop:
        missing = [d for d in drop if d not in FEATURES]
        if missing:
            logger.warning(f"    --drop-feature named unknown column(s): {missing}")
        logger.info(f"    ablation: dropped {sorted(set(drop) & set(FEATURES))}; "
                    f"{len(feats)} features remain")

    if objective == 'error':
        # Predict the error each candidate will deliver, then take the argmin.
        #
        # This is the objective that matches the metric. is_best is a threshold
        # on a comparison between continuous errors, so it scores "lost by
        # 0.01 K" the same as "lost by 8 K" -- a model trained on it learns to
        # win coin flips and lose blowouts, which is exactly what the ranking
        # run did: it picked the winner 53.0% of the time against the 7-day
        # heuristic's 40.8% and still delivered MORE error (2.3417 vs 2.3001).
        # Regressing abs_error keeps the magnitude, and it is immune to the
        # observation quantization that makes is_best unreliable for wind and
        # cloud cover.
        clf = xgb.XGBRegressor(
            objective='reg:absoluteerror', eval_metric='mae',
            max_depth=6, learning_rate=0.05, n_estimators=400,
            subsample=0.8, colsample_bytree=0.8,
            min_child_weight=20, random_state=42, n_jobs=-1, verbosity=0,
        )
        clf.fit(train[feats], train.abs_error,
                eval_set=[(test[feats], test.abs_error)], verbose=False)
        # Lower predicted error is better, so the pick column is negated to
        # keep one "higher is better" convention for pick_and_score.
        test['p_best'] = -clf.predict(test[feats])
    else:
        # A ranking objective, not a binary one. Scored as independent binary
        # events, P(is_best) is about 1/n_models, so a classifier spends much
        # of its capacity learning that prior -- n_models came out as 0.44 of
        # total importance on the first run -- and the prior cancels in the
        # within-case argmax anyway.
        clf = xgb.XGBRanker(
            objective='rank:pairwise', eval_metric='ndcg@1',
            max_depth=6, learning_rate=0.05, n_estimators=400,
            subsample=0.8, colsample_bytree=0.8,
            min_child_weight=20, random_state=42, n_jobs=-1, verbosity=0,
        )
        clf.fit(train[feats], train.is_best.astype(int),
                qid=train.case_id.values,
                eval_set=[(test[feats], test.is_best.astype(int))],
                eval_qid=[test.case_id.values], verbose=False)
        test['p_best'] = clf.predict(test[feats])

    # climatology: each model's win rate in TRAINING only, by lead bucket.
    clim = (train.groupby(['lead_bucket', 'canonical_model']).is_best.mean()
                 .rename('clim_rate').reset_index())
    test = test.merge(clim, on=['lead_bucket', 'canonical_model'], how='left')
    test['clim_rate'] = test.clim_rate.fillna(0.0)

    results = {
        'selector':    pick_and_score(test, 'p_best',     ascending=False),
        'climatology': pick_and_score(test, 'clim_rate',  ascending=False),
        'recent_best': pick_and_score(test, 'mae_7d',     ascending=True),
        'oracle':      pick_and_score(test, 'abs_error',  ascending=True),
    }
    # What a user gets today: commit to one model and use it always.
    #
    # This has to be scored on matched cases. The first version of this
    # baseline took the lowest mean error over each model's own rows, and
    # crowned NBM -- a model with 7 rows, all short-lead -- at an MAE the
    # selector could not touch, because it was being measured on a far easier
    # subset. That is exactly the availability bias the lattice exists to
    # remove. So: only models present in most test cases qualify, and the
    # selector is re-scored on the identical case set.
    n_test_cases = test.case_id.nunique()
    coverage = test.groupby('canonical_model').case_id.nunique() / n_test_cases
    eligible = coverage[coverage >= min_coverage].index.tolist()
    logger.info(f"    fixed-model baseline eligible "
                f"(>={min_coverage*100:.0f}% of test cases): "
                f"{eligible or 'none'}")
    for m, cov in coverage.sort_values(ascending=False).items():
        logger.info(f"      {m:<16} present in {cov*100:5.1f}% of test cases")

    if eligible:
        cand = test[test.canonical_model.isin(eligible)]
        per_model = cand.groupby('canonical_model').abs_error.mean().sort_values()
        winner = per_model.index[0]
        # Matched subset: the cases where that fixed model was available.
        shared = set(test.loc[test.canonical_model == winner, 'case_id'])
        matched = test[test.case_id.isin(shared)]
        results['best_single_model'] = {
            'name': f"{winner}, matched on {len(shared):,} cases "
                    f"({coverage[winner]*100:.1f}% of test population)",
            'mae': float(per_model.iloc[0]), 'hit_rate': float('nan')}
        results['selector_on_matched'] = {
            'name': 'same cases as above',
            **pick_and_score(matched, 'p_best', ascending=False)}
    else:
        best_cov = coverage.max() if len(coverage) else 0.0
        best_name = coverage.idxmax() if len(coverage) else 'n/a'
        logger.warning(f"    no model covers >={min_coverage*100:.0f}% of test "
                       f"cases; best is {best_name} at {best_cov*100:.1f}%. "
                       f"Re-run with --min-coverage {max(0.05, best_cov - 0.01):.2f} "
                       f"to compute a baseline on that model's matched subset.")

    logger.success(f"[{variable}] held-out comparison, objective={objective} "
                   f"({test.case_id.nunique():,} cases)")
    for name, r in results.items():
        hit = '    n/a' if np.isnan(r['hit_rate']) else f"{r['hit_rate']:6.1f}%"
        extra = f"  ({r['name']})" if 'name' in r else ''
        logger.info(f"    {name:<18} picks best {hit}   delivered MAE {r['mae']:.4f}{extra}")

    # best_single_model is only set when some member covered >=90% of the test
    # cases. That was true until the Open-Meteo backfill, which added millions
    # of cases at station-hours the NOMADS models never ran -- GFS was present
    # in 100% of cloud_cover test cases on 2026-12-07 and under 90% after.
    # Reading it unconditionally cost five fitted-and-scored models: the crash
    # landed between the comparison above and the pickle.dump below.
    if 'best_single_model' in results:
        base = results['best_single_model']['mae']
        gain = base - results['selector']['mae']
        verdict = "beats" if gain > 0 else "does NOT beat"
        logger.info(f"    => selector {verdict} the best single model by "
                    f"{gain:+.4f} ({100 * gain / base:+.2f}%)")
    else:
        logger.info(f"    => no fixed-model baseline: no member covers "
                    f">={min_coverage*100:.0f}% of the test cases, so a "
                    f"fixed-model MAE would be measured on a different "
                    f"population. Use recent_best below, or --min-coverage.")
    vs_recent = results['recent_best']['mae'] - results['selector']['mae']
    logger.info(f"    => vs 'pick whoever was best last week': "
                f"{vs_recent:+.4f} MAE")

    imp = sorted(zip(feats, clf.feature_importances_), key=lambda x: -x[1])[:8]
    logger.info("    top features: " + ", ".join(f"{k} {v:.3f}" for k, v in imp))

    # The honest headline: same model, scored on every test case.
    pop = population_report(variable, holdout, clf, model_ids, objective, feats,
                            min_coverage=min_coverage)
    if pop:
        results['population'] = pop

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    # train_on is in the filename so an A/B run cannot silently overwrite the
    # other arm's model and leave two different things under one name.
    tag = '' if train_on == 'resolved' else f'_{train_on}'
    if drop:
        tag += '_no-' + '-'.join(sorted(set(drop) & set(FEATURES)))
    out = MODEL_DIR / f'selector_{variable}_{objective}{tag}.pkl'
    with open(out, 'wb') as f:
        pickle.dump({'model': clf, 'features': feats, 'model_ids': model_ids,
                     'variable': variable, 'holdout': holdout,
                     'objective': objective, 'train_on': train_on,
                     'n_train_cases': int(train.case_id.nunique()),
                     'results': results}, f)
    logger.info(f"    saved {out}")
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--variable', default='temperature_2m')
    ap.add_argument('--holdout', default='2026-09-01',
                    help='test on cases valid on/after this date')
    ap.add_argument('--limit', type=int, default=None)
    ap.add_argument('--since', default=None,
                    help='only cases valid on/after this date (faster iteration)')
    ap.add_argument('--drop-feature', action='append', default=[],
                    metavar='COL',
                    help='ablate a feature: fit without it and report the cost '
                         'in delivered MAE. Repeatable.')
    ap.add_argument('--rescore', action='store_true',
                    help='do not train; load saved models and report delivered '
                         'MAE over every test case, not just resolved labels')
    ap.add_argument('--train-on', choices=['resolved', 'all'], default='resolved',
                    help="'resolved' trains only on cases whose winner the "
                         "observation can order; 'all' also trains on "
                         "unresolved cases (valid for objective=error, which "
                         "never reads is_best). The test set is resolved-only "
                         "either way.")
    ap.add_argument('--min-coverage', type=float, default=MIN_COVERAGE,
                    help='share of test cases a model must appear in to serve '
                         'as the fixed-model baseline (default %(default)s). '
                         'The log names the shortfall and the value to use '
                         'when no member qualifies.')
    ap.add_argument('--objective', choices=['error', 'rank'], default='error',
                    help="'error' regresses each candidate's absolute error and "
                         "takes the argmin (matches the delivered-MAE metric); "
                         "'rank' orders candidates by is_best")
    args = ap.parse_args()

    targets = VARIABLES if args.variable == 'all' else [args.variable]

    if args.rescore:
        # Re-score models already on disk against the full test population.
        # Retraining six selectors to answer an evaluation question would cost
        # hours and change nothing about the fitted models.
        summary = []
        for v in targets:
            pkl = MODEL_DIR / f'selector_{v}_{args.objective}.pkl'
            if not pkl.exists():
                logger.warning(f"[{v}] no saved model at {pkl}; skipping")
                continue
            with open(pkl, 'rb') as f:
                saved = pickle.load(f)
            pop = population_report(v, saved.get('holdout', args.holdout),
                                    saved['model'], saved['model_ids'],
                                    saved.get('objective', args.objective),
                                    saved.get('features'),
                                    min_coverage=args.min_coverage)
            cond = saved.get('results', {})
            if pop:
                summary.append((v, cond, pop))
        if summary:
            logger.success("CONDITIONAL (resolved labels only) vs POPULATION "
                           "(every test case)")
            for v, cond, pop in summary:
                c = cond.get('best_single_model', {}).get('mae')
                cs = cond.get('selector', {}).get('mae')
                cg = (100*(c-cs)/c) if (c and cs) else float('nan')
                logger.info(f"  {v:<22} conditional {cg:+6.2f}%   "
                            f"population {pop.get('gain_pct', float('nan')):+6.2f}%   "
                            f"({pop['n_cases']:,} cases)")
        return 0

    for v in targets:
        train_variable(v, args.holdout, args.limit,
                       since=args.since, objective=args.objective,
                       train_on=args.train_on,
                       drop=tuple(args.drop_feature),
                       min_coverage=args.min_coverage)
    return 0


if __name__ == '__main__':
    sys.exit(main())
