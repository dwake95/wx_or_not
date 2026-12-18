-- Correct the distinct-value estimate for lattice_scores.case_id.
--
-- ANALYZE samples 30,000 rows (default_statistics_target 100 x 300). On a
-- 139 M-row table holding ~43.6 M distinct case_ids, almost every sampled
-- case_id is seen exactly once, and the estimator has no basis to extrapolate:
-- it recorded n_distinct = 461,897, a 94x underestimate. No amount of
-- re-ANALYZEing fixes that -- it is the sampling, not staleness.
--
-- The consequence was concrete. With 139.5 M / 461,897 = 302 rows believed to
-- share each case_id, the planner priced an index lookup on
-- lattice_scores_pkey (case_id, model_name) at 302 rows instead of 3, and so
-- preferred a sequential scan of the whole table. build_feature_store.py then
-- scanned all 139 M score rows once per month per variable -- 198 passes over
-- 25 GB -- and blew its 45 min statement timeout two months into the first
-- variable on 2026-12-18.
--
-- A negative value is a fraction of the table's row count rather than an
-- absolute number, so it stays correct as the table grows:
--   43.6 M distinct / 139.5 M rows = 0.3126  ->  -0.31
--
-- The setting takes effect at the next ANALYZE, which is why one runs here.
-- Re-running this file is harmless.

ALTER TABLE lattice_scores ALTER COLUMN case_id SET (n_distinct = -0.31);

ANALYZE lattice_scores;

-- Expect: case_id | -0.31
SELECT attname, n_distinct
  FROM pg_stats
 WHERE tablename = 'lattice_scores'
   AND attname = 'case_id';
