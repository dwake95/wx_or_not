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

from typing import Any, Dict, Optional

from loguru import logger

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
    baseline_raw_value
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
    %(baseline_raw_value)s
)
RETURNING id
"""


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
        'marginal': result.get('marginal'),
        'eligibility_gate': result.get('eligibility_gate'),
        'n_candidates': result.get('n_candidates'),
        'n_eligible': result.get('n_eligible'),
        'stats_as_of': result.get('stats_as_of'),
        'trained_on_cases': result.get('trained_on_cases'),
        'training_holdout': result.get('training_holdout'),
    }
    params.update(_baseline_and_runner_up(result))

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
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
