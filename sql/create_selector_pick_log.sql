-- Accountability for picks the system actually served.
--
-- Everything measured so far is retrospective: train_selector.py --rescore
-- replays history and reports a gain over always-GFS on a matched subset. That
-- is the right way to develop a selector and the wrong way to defend one,
-- because the model was fitted on data from the same period it is scored on,
-- and because nothing in it records what a consumer was actually told.
--
-- This table records each pick at the moment it is served, before the outcome
-- exists, and a scorer fills in the outcome once valid_time has passed. The
-- counterfactual is captured at serve time too -- what always-GFS would have
-- said for the same station and hour -- so the comparison is between two
-- answers that were both available before the truth was, which is the only
-- form of it that is evidence.
--
-- Why not decision_log: that table is the customer-facing GO/NO-GO audit
-- (customer_id, operation_name, decision) and has no column for a predicted
-- error, a band, or an observed outcome. The two are different records of
-- different things and both are wanted.

BEGIN;

CREATE TABLE IF NOT EXISTS selector_pick_log (
    id                  bigserial PRIMARY KEY,
    served_at           timestamptz NOT NULL DEFAULT now(),
    served_by           text        NOT NULL,   -- 'api' | 'decision_engine' | 'cli'

    canon_variable      text        NOT NULL,
    station_id          text        NOT NULL,
    valid_time          timestamptz NOT NULL,
    lead_time_hours     integer,
    init_time           timestamptz,

    -- what was served
    recommended_model   text        NOT NULL,
    forecast_value      double precision,
    corrected_value     double precision,
    bias_applied        double precision,
    bias_scope          text,
    predicted_abs_error double precision,
    sigma_verified      double precision,
    band_low            double precision,
    band_high           double precision,
    marginal            boolean,

    -- the state the pick was made in, so a later regression can be attributed
    eligibility_gate    text,
    n_candidates        integer,
    n_eligible          integer,
    stats_as_of         date,
    trained_on_cases    bigint,
    training_holdout    text,

    -- counterfactuals captured BEFORE the outcome existed
    baseline_model      text,
    baseline_value      double precision,   -- corrected, same treatment as the pick
    runner_up_model     text,
    runner_up_value     double precision,

    -- filled by scripts/score_picks.py once valid_time has passed
    scored_at           timestamptz,
    obs_time            timestamptz,
    observed_value      double precision,
    pick_abs_error      double precision,
    baseline_abs_error  double precision,
    raw_abs_error       double precision,   -- the pick WITHOUT bias correction
    in_band             boolean,            -- did the truth land inside q05..q95
    score_status        text                -- NULL until scored, else 'scored'
                                            -- or why it could not be
);

-- The scorer's working set: unscored rows whose valid_time has passed.
CREATE INDEX IF NOT EXISTS spl_unscored
    ON selector_pick_log (valid_time)
    WHERE scored_at IS NULL;

CREATE INDEX IF NOT EXISTS spl_lookup
    ON selector_pick_log (canon_variable, station_id, valid_time);

CREATE INDEX IF NOT EXISTS spl_served_at
    ON selector_pick_log (served_at);

-- Every serve is kept rather than upserted onto a natural key. The pick for a
-- given valid_time legitimately changes as the lead shortens and newer model
-- runs arrive, and whether it improves as it shortens is one of the questions
-- this table exists to answer. Reports that must not double-count a target
-- therefore dedupe explicitly -- see the view below, which keeps the LAST pick
-- served for each target, i.e. the advice that stood closest to the event.
CREATE OR REPLACE VIEW selector_pick_latest AS
SELECT DISTINCT ON (canon_variable, station_id, valid_time) *
FROM selector_pick_log
ORDER BY canon_variable, station_id, valid_time, served_at DESC;

COMMIT;

-- Prospective skill, pick against baseline, on picks that were both served
-- before the outcome existed and scored after it. Deliberately reports the
-- matched count alongside every mean, because a gain quoted without the
-- population it was measured on is the thing this whole table exists to avoid.
CREATE OR REPLACE VIEW selector_pick_skill AS
SELECT canon_variable,
       count(*)                                        AS n_scored,
       count(*) FILTER (WHERE baseline_abs_error IS NOT NULL) AS n_matched,
       round(avg(pick_abs_error)::numeric, 4)          AS pick_mae,
       round(avg(baseline_abs_error)::numeric, 4)      AS baseline_mae,
       round(avg(raw_abs_error)::numeric, 4)           AS pick_mae_uncorrected,
       round(avg(pick_abs_error) FILTER (WHERE baseline_abs_error IS NOT NULL)::numeric, 4)
                                                       AS pick_mae_matched,
       round(avg(predicted_abs_error)::numeric, 4)     AS predicted_mae,
       round((avg(in_band::int) * 100)::numeric, 1)    AS pct_inside_band,
       min(valid_time)                                 AS first_target,
       max(valid_time)                                 AS last_target
FROM selector_pick_log
WHERE scored_at IS NOT NULL AND pick_abs_error IS NOT NULL
GROUP BY canon_variable;
