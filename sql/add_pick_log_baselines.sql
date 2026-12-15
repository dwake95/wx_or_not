-- P1-3.2: record the recent-best model and the skill-weighted blend at serve
-- time, alongside the always-GFS counterfactual already captured.
--
-- Why these two and not more. The DOE hindcast found a 12.7 pct capacity gain
-- of which model SELECTION contributed 0.3 points; the rest came from bias
-- correction and risk percentiles. So the comparison that decides whether
-- selection is worth anything is not selector-vs-GFS, it is
-- selector-vs-corrected-blend. Without the blend recorded at serve time, that
-- comparison can only ever be reconstructed afterwards, which is the kind of
-- number a reviewer is right to discount.
--
-- Both are computed from the ranking the selector already produced, so they
-- cost no extra query and are committed to before the outcome exists.
--
-- recent_best: the candidate with the lowest 7-day MAE at serve time. This is
-- the "just use whatever has been working lately" strategy, which is the
-- honest cheap alternative to a trained ranker and the one a reviewer will ask
-- about.
--
-- blend: value-weighted by inverse 7-day MAE over the eligible candidates.
-- Recorded both corrected and raw, because the decomposition in P1-5 needs to
-- separate blending from bias correction rather than crediting one for the
-- other.

ALTER TABLE selector_pick_log
    ADD COLUMN IF NOT EXISTS recent_best_model      text,
    ADD COLUMN IF NOT EXISTS recent_best_value      double precision,
    ADD COLUMN IF NOT EXISTS recent_best_raw_value  double precision,
    ADD COLUMN IF NOT EXISTS recent_best_mae_7d     double precision,
    ADD COLUMN IF NOT EXISTS blend_value            double precision,
    ADD COLUMN IF NOT EXISTS blend_raw_value        double precision,
    ADD COLUMN IF NOT EXISTS blend_n_members        integer,
    -- Scored later by scripts/score_picks.py, same treatment as the others.
    ADD COLUMN IF NOT EXISTS recent_best_abs_error     double precision,
    ADD COLUMN IF NOT EXISTS recent_best_raw_abs_error double precision,
    ADD COLUMN IF NOT EXISTS blend_abs_error           double precision,
    ADD COLUMN IF NOT EXISTS blend_raw_abs_error       double precision;

COMMENT ON COLUMN selector_pick_log.recent_best_model IS
    'Candidate with the lowest mae_7d at serve time; the "use what has been working" baseline.';
COMMENT ON COLUMN selector_pick_log.blend_value IS
    'Inverse-mae_7d weighted mean of eligible candidates'' corrected values, committed at serve time.';
COMMENT ON COLUMN selector_pick_log.blend_n_members IS
    'How many candidates carried a usable mae_7d and entered the blend.';

-- Skill view: the original contract is preserved exactly -- same column names,
-- same one-row-per-variable grouping, because scripts/score_picks.py --report
-- selects those columns by name -- with the two new baselines added and the
-- population deduplicated.
--
-- Why the dedupe. A client may legitimately ask for the same station, variable
-- and hour twice, and each serve is correctly recorded: that is what an audit
-- trail is. But averaging raw rows lets a repeated serve count twice, which
-- leaves every mean right and every n wrong -- the population a figure was
-- measured on quietly stops being what it claims. Taking the latest serve per
-- target keeps every serve on the record while making re-serving harmless to
-- measurement.
DROP VIEW IF EXISTS selector_pick_skill;
CREATE VIEW selector_pick_skill AS
WITH one_per_target AS (
    SELECT DISTINCT ON (served_by, canon_variable, station_id, valid_time) *
    FROM selector_pick_log
    WHERE scored_at IS NOT NULL AND pick_abs_error IS NOT NULL
    ORDER BY served_by, canon_variable, station_id, valid_time, served_at DESC
)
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
       -- P1-3.2. Each counted separately, because a strategy that could not be
       -- computed for a case must not be read as a strategy that did well on it.
       count(*) FILTER (WHERE recent_best_abs_error IS NOT NULL) AS n_recent_best,
       round(avg(recent_best_abs_error)::numeric, 4)   AS recent_best_mae,
       count(*) FILTER (WHERE blend_abs_error IS NOT NULL)       AS n_blend,
       round(avg(blend_abs_error)::numeric, 4)         AS blend_mae,
       round(avg(blend_raw_abs_error)::numeric, 4)     AS blend_mae_uncorrected,
       min(valid_time)                                 AS first_target,
       max(valid_time)                                 AS last_target
FROM one_per_target
GROUP BY canon_variable;

-- Companion view, split by source. The view above pools every served_by, which
-- mixes retrospective replay rows with prospective API rows; since replay
-- currently outnumbers live serving by three orders of magnitude, a pooled mean
-- is a replay mean wearing a neutral name. Read this one before quoting a
-- prospective figure.
CREATE OR REPLACE VIEW selector_pick_skill_by_source AS
WITH one_per_target AS (
    SELECT DISTINCT ON (served_by, canon_variable, station_id, valid_time) *
    FROM selector_pick_log
    WHERE scored_at IS NOT NULL AND pick_abs_error IS NOT NULL
    ORDER BY served_by, canon_variable, station_id, valid_time, served_at DESC
)
SELECT served_by,
       canon_variable,
       count(*)                                        AS n_scored,
       count(*) FILTER (WHERE baseline_abs_error IS NOT NULL) AS n_matched,
       round(avg(pick_abs_error)::numeric, 4)          AS pick_mae,
       round(avg(baseline_abs_error)::numeric, 4)      AS baseline_mae,
       round(avg(recent_best_abs_error)::numeric, 4)   AS recent_best_mae,
       round(avg(blend_abs_error)::numeric, 4)         AS blend_mae,
       round((avg(in_band::int) * 100)::numeric, 1)    AS pct_inside_band,
       min(valid_time)                                 AS first_target,
       max(valid_time)                                 AS last_target
FROM one_per_target
GROUP BY 1, 2;
