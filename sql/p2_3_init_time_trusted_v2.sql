-- init_time_trusted, corrected: a per-run question needs a per-run answer.
--
-- The first version fell back to model_roster.init_time_exact whenever the
-- ledger had no row for a run. That column is a claim about a *collector's
-- capability* -- "this model's run time can be resolved exactly" -- and using
-- it as the answer for a specific run makes every historical row inherit a
-- property the row does not have. Measured on 2026-12-22, it reported
-- 2,854,872 of 3,063,996 Open-Meteo rows in the preceding 48 hours as trusted,
-- including every row written before the exact-run-time path existed, whose
-- init_time is the hour the collector ran rather than the hour the model ran.
--
-- The distinction that actually holds:
--
--   * For an Open-Meteo model, the run time comes from the vendor's metadata
--     and is recorded per run in om_run_state. No ledger row means no evidence,
--     and no evidence means not trusted -- not "trusted because this model is
--     usually resolvable". After the cutover a missing ledger row is itself a
--     finding: it means some path wrote the row without recording the run.
--
--   * For a grid model, the run time is in the file's own name (gfs.t12z...)
--     and there is nothing per-run to record. The roster's claim is the right
--     answer there, and the ledger will never have a row.
--
-- So the fallback is kept, but only where it is sound, and the discriminator is
-- om_slug -- a model fetched from Open-Meteo has one and a grid model does not.

CREATE OR REPLACE FUNCTION init_time_trusted(p_model varchar, p_init timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN (SELECT r.om_slug IS NOT NULL FROM model_roster r
               WHERE r.model_name = p_model)
        -- Open-Meteo: the ledger is the only evidence, and absence is a no.
        THEN coalesce((SELECT s.exact FROM om_run_state s
                        WHERE s.model_name = p_model AND s.init_time = p_init),
                      false)
        -- Grid models: the run time is in the file name; the roster is right.
        ELSE coalesce((SELECT r.init_time_exact FROM model_roster r
                        WHERE r.model_name = p_model),
                      false)
    END
$$;

COMMENT ON FUNCTION init_time_trusted(varchar, timestamptz) IS
  'Whether this run''s init_time is the model run hour rather than the hour the '
  'collector ran. Open-Meteo models are answered from om_run_state alone -- a '
  'missing ledger row is not trusted. Grid models are answered from '
  'model_roster.init_time_exact, because their run time is in the file name '
  'and there is nothing per-run to record. See sql/p2_3_init_time_trusted_v2.sql.';
