"""
Record picks at the moment they are served, so they can be scored later.

Everything the selector claims today is retrospective: the model is replayed
over history and compared with always-GFS on a matched subset. That is how a
selector is developed, not how one is defended -- the fit and the score come
from the same period, and nothing in it records what a consumer was told.

A row goes in here before the outcome exists, carrying the counterfactual
(what always-GFS would have said for the same station and hour) alongside the
pick. scripts/score_picks.py fills in the truth afterwards. A comparison
between two answers that were both committed to before the truth arrived is
the only form of it that is evidence.

Logging must never cost a caller its forecast. Every failure here is caught
and logged, because an audit trail that can take down serving is worse than no
audit trail: it converts a bookkeeping problem into an outage.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional

from loguru import logger

from src.utils.coverage import best_covered_model
from src.utils.database import get_db_connection

# The fixed-model comparison the training reports use. Captured per pick so the
# prospective gain is measured against the same baseline as the retrospective
# one, rather than against whatever happens to be available at report time.
BASELINE_MODEL = 'GFS'

INSERT_SQL = """
INSERT INTO selector_pick_log (
    served_by, canon_variable, station_id, valid_time, lead_time_hours,
    init_time, recommended_model, forecast_value, corrected_value,
    bias_applied, bias_scope, predicted_abs_error, sigma_verified,
    band_low, band_high, marginal, eligibility_gate, n_candidates,
    n_eligible, stats_as_of, trained_on_cases, training_holdout,
    baseline_model, baseline_value, runner_up_model, runner_up_value,
    baseline_predicted_abs_error, runner_up_predicted_abs_error,
    baseline_raw_value, recent_best_model, recent_best_value,
    recent_best_raw_value, recent_best_mae_7d, blend_value, blend_raw_value,
    blend_n_members,
    band_low_raw, band_high_raw, band_lambda, band_lambda_as_of,
    band_calibrated,
    covered_baseline_model, covered_baseline_value,
    covered_baseline_raw_value, covered_baseline_coverage,
    covered_baseline_predicted_abs_error
) VALUES (
    %(served_by)s, %(canon_variable)s, %(station_id)s, %(valid_time)s,
    %(lead_time_hours)s, %(init_time)s, %(recommended_model)s,
    %(forecast_value)s, %(corrected_value)s, %(bias_applied)s,
    %(bias_scope)s, %(predicted_abs_error)s, %(sigma_verified)s,
    %(band_low)s, %(band_high)s, %(marginal)s, %(eligibility_gate)s,
    %(n_candidates)s, %(n_eligible)s, %(stats_as_of)s,
    %(trained_on_cases)s, %(training_holdout)s, %(baseline_model)s,
    %(baseline_value)s, %(runner_up_model)s, %(runner_up_value)s,
    %(baseline_predicted_abs_error)s, %(runner_up_predicted_abs_error)s,
    %(baseline_raw_value)s, %(recent_best_model)s, %(recent_best_value)s,
    %(recent_best_raw_value)s, %(recent_best_mae_7d)s, %(blend_value)s,
    %(blend_raw_value)s, %(blend_n_members)s,
    %(band_low_raw)s, %(band_high_raw)s, %(band_lambda)s,
    %(band_lambda_as_of)s, %(band_calibrated)s,
    %(covered_baseline_model)s, %(covered_baseline_value)s,
    %(covered_baseline_raw_value)s, %(covered_baseline_coverage)s,
    %(covered_baseline_predicted_abs_error)s
)
RETURNING id
"""


def _covered_baseline(cur, result: Dict[str, Any]) -> Dict[str, Any]:
    """The best-COVERED model in this case, recorded beside always-GFS.

    GFS is kept as a baseline because every figure published so far uses it.
    It is also a bad baseline: it covers 16 pct of live station-hours, which is
    how "selector vs always-GFS" quietly became a claim measured on 2.5 pct of
    cases (docs/SELECTOR_CLAIMS.md). A baseline nobody can check against most
    of the network is not a baseline.

    The choice is restricted to models present in THIS case. Naming a model
    that did not appear would turn a matched comparison into an unmatched one
    while still looking matched.

    Its coverage share is stored on the row rather than looked up later,
    because the measurement window moves: a figure quoted next month must be
    able to state the coverage that applied when the pick was served.
    """
    out: Dict[str, Any] = {
        'covered_baseline_model': None, 'covered_baseline_value': None,
        'covered_baseline_raw_value': None, 'covered_baseline_coverage': None,
        'covered_baseline_predicted_abs_error': None,
    }
    ranking = result.get('ranking') or []
    if not ranking:
        return out
    present = [r.get('model') for r in ranking if r.get('model')]
    try:
        best = best_covered_model(cur, result.get('variable'), present)
    except Exception as exc:                                  # noqa: BLE001
        # Never fail a pick over a baseline annotation. A missing covered
        # baseline is a gap in the analysis; a dropped pick is lost
        # prospective evidence that cannot be recreated.
        logger.warning(f'covered baseline lookup failed: {exc}')
        return out
    if not best:
        return out
    for row in ranking:
        if row.get('model') == best['model']:
            out['covered_baseline_model'] = best['model']
            out['covered_baseline_value'] = row.get('corrected_value')
            out['covered_baseline_raw_value'] = row.get('forecast_value')
            out['covered_baseline_coverage'] = best['coverage_share']
            out['covered_baseline_predicted_abs_error'] = \
                row.get('predicted_abs_error')
            break
    return out


def _baseline_and_runner_up(result: Dict[str, Any]) -> Dict[str, Any]:
    """
    Pull the fixed-model baseline and the second-ranked candidate out of the
    ranking the selector already computed.

    Both are taken as corrected_value, the same treatment the pick gets, so the
    later comparison isolates the choice of model rather than mixing it with
    whether a correction was applied.
    """
    ranking = result.get('ranking') or []
    out: Dict[str, Any] = {
        'baseline_model': None, 'baseline_value': None,
        'baseline_raw_value': None, 'baseline_predicted_abs_error': None,
        'runner_up_model': None, 'runner_up_value': None,
        'runner_up_predicted_abs_error': None,
    }

    for row in ranking:
        if row.get('model') == BASELINE_MODEL:
            out['baseline_model'] = BASELINE_MODEL
            out['baseline_value'] = row.get('corrected_value')
            out['baseline_raw_value'] = row.get('forecast_value')
            # The ranker's prediction for the baseline, kept whether or not the
            # baseline won. The pick's own predicted-vs-delivered pair is
            # conditioned on having won -- a model is picked BECAUSE its
            # predicted error was low -- so it cannot distinguish a ranker that
            # chooses badly from one that is merely asked hard questions. The
            # baseline's pair carries no such condition, so the two together
            # say whether the ranking is tracking real skill.
            out['baseline_predicted_abs_error'] = row.get('predicted_abs_error')
            break
    # baseline_value stays NULL when the baseline model did not cover this
    # case. That is recorded rather than substituted: the matched population is
    # the point of the comparison, and a filled-in stand-in would destroy it.

    if len(ranking) > 1:
        out['runner_up_model'] = ranking[1].get('model')
        out['runner_up_value'] = ranking[1].get('corrected_value')
        out['runner_up_predicted_abs_error'] = ranking[1].get('predicted_abs_error')
    return out


def _usable_mae(row: Dict[str, Any]) -> Optional[float]:
    """A candidate's 7-day MAE, or None when it cannot carry a weight.

    NaN appears here routinely: a model with no recent verified history has no
    mae_7d. Such a candidate is left out of both baselines rather than given a
    substituted score, because inventing a skill number for a model with no
    record is exactly the error these baselines exist to measure.

    Zero and negatives are also excluded. A zero MAE would take infinite weight
    in an inverse-MAE blend and silently turn the blend into that one model.
    """
    mae = row.get('mae_7d')
    if mae is None:
        return None
    try:
        mae = float(mae)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(mae) or mae <= 0:
        return None
    return mae


def _recent_best_and_blend(result: Dict[str, Any]) -> Dict[str, Any]:
    """Compute the two P1-3.2 baselines from the ranking already in hand.

    Both are committed at serve time, before the outcome exists, which is the
    whole point: the DOE hindcast credited model selection with 0.3 of a 12.7
    point gain, so selector-against-corrected-blend is the comparison that
    decides whether the ranker earns its place. Reconstructed afterwards it
    would be worth little.

    Only candidates the selector could itself have chosen are used, so the
    comparison is between strategies over one population rather than between
    different populations.
    """
    out: Dict[str, Any] = {
        'recent_best_model': None, 'recent_best_value': None,
        'recent_best_raw_value': None, 'recent_best_mae_7d': None,
        'blend_value': None, 'blend_raw_value': None, 'blend_n_members': 0,
    }
    ranking = result.get('ranking') or []
    members = [r for r in ranking
               if r.get('eligible') is not False and _usable_mae(r) is not None]
    if not members:
        return out

    best = min(members, key=_usable_mae)
    out['recent_best_model'] = best.get('model')
    out['recent_best_value'] = best.get('corrected_value')
    out['recent_best_raw_value'] = best.get('forecast_value')
    out['recent_best_mae_7d'] = _usable_mae(best)

    total_w = 0.0
    acc_corrected = 0.0
    acc_raw = 0.0
    n = 0
    for row in members:
        w = 1.0 / _usable_mae(row)
        corrected = row.get('corrected_value')
        raw = row.get('forecast_value')
        if corrected is None or raw is None:
            continue
        if not (math.isfinite(float(corrected)) and math.isfinite(float(raw))):
            continue
        acc_corrected += w * float(corrected)
        acc_raw += w * float(raw)
        total_w += w
        n += 1
    if total_w > 0:
        out['blend_value'] = acc_corrected / total_w
        out['blend_raw_value'] = acc_raw / total_w
        out['blend_n_members'] = n
    return out


def log_pick(result: Dict[str, Any], served_by: str) -> Optional[int]:
    """
    Write one served pick. Returns its id, or None if it could not be written.

    `result` is the dict select() returned. A result whose status is not 'ok'
    is not logged: there was no pick to be accountable for.
    """
    if result.get('status') != 'ok':
        return None

    params = {
        'served_by': served_by,
        'canon_variable': result.get('variable'),
        'station_id': result.get('station_id'),
        'valid_time': result.get('valid_time'),
        'lead_time_hours': result.get('lead_time_hours'),
        'init_time': result.get('init_time'),
        'recommended_model': result.get('recommended_model'),
        'forecast_value': result.get('forecast_value'),
        'corrected_value': result.get('corrected_value'),
        'bias_applied': result.get('bias_applied'),
        'bias_scope': result.get('bias_scope'),
        'predicted_abs_error': result.get('predicted_abs_error'),
        'sigma_verified': result.get('sigma_verified'),
        'band_low': result.get('band_low'),
        'band_high': result.get('band_high'),
        # P1-7. band_low/band_high are the SERVED edges; these record what they
        # were before inflation and which factor produced them, so a coverage
        # figure can always be attributed to a specific fitted factor rather
        # than to "the band" in general.
        'band_low_raw': result.get('band_low_raw'),
        'band_high_raw': result.get('band_high_raw'),
        'band_lambda': result.get('band_lambda'),
        'band_lambda_as_of': result.get('band_lambda_as_of'),
        'band_calibrated': result.get('band_calibrated'),
        'marginal': result.get('marginal'),
        'eligibility_gate': result.get('eligibility_gate'),
        'n_candidates': result.get('n_candidates'),
        'n_eligible': result.get('n_eligible'),
        'stats_as_of': result.get('stats_as_of'),
        'trained_on_cases': result.get('trained_on_cases'),
        'training_holdout': result.get('training_holdout'),
    }
    params.update(_baseline_and_runner_up(result))
    params.update(_recent_best_and_blend(result))

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                # Needs a cursor (it reads model_coverage), so it runs here
                # rather than beside the other annotators above. Same
                # connection as the INSERT, so the baseline named on the row
                # and the coverage stored with it come from one read.
                params.update(_covered_baseline(cur, result))
                cur.execute(INSERT_SQL, params)
                pick_id = cur.fetchone()[0]
            conn.commit()
        return int(pick_id)
    except Exception as e:
        # Deliberately swallowed. The caller already has a valid forecast; a
        # failure to record it must not become a failure to serve it. It is
        # logged at ERROR so the gap is visible rather than silent.
        logger.error(f"pick not logged ({served_by} "
                     f"{result.get('variable')}/{result.get('station_id')}"
                     f"@{result.get('valid_time')}): {e}")
        return None
