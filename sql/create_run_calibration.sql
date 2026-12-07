-- ---------------------------------------------------------------------------
-- Recovering a real init_time for models fetched via Open-Meteo.
--
-- PROBLEM. open_meteo_collector wrote `init_time = now()` -- the wall clock at
-- collection, not the model's initialisation. Verified 2026-12-07: neither the
-- standard endpoint (api.open-meteo.com/v1/forecast) nor the previous-runs
-- endpoint returns an absolute run timestamp. Only `generationtime_ms`, which
-- is the API's own response latency.
--
-- Consequences measured on live rows:
--   * lead_time_hours was understated by the availability lag (1.75h..15h),
--     and lead_time_hours is a GROUPING KEY for the stage-6 training label
--     (src/ml/feature_pipeline.py:103), so the label itself was corrupted.
--   * Worse, it manufactured PHANTOM distinct forecasts. Collections at 08:00Z
--     and 14:00Z were byte-identical for CMC_GDPS and JMA_GSM (100% of
--     temperature values at 154 valid-time/point pairs) -- one real run stored
--     under two different init_times. The lattice prefers the freshest init, so
--     it would rank the 14:00Z copy as fresher and better when it is the same
--     numbers.
--
-- SIGNAL. A model run has a fixed length, and Open-Meteo truncates its hourly
-- series where the MODEL ends, not where the request ends. So
--     init = series_end - max_tau
-- with max_tau constant per model. max_tau need not be looked up in any
-- documentation: the correct value is the one that makes the derived init land
-- on a real cycle hour across EVERY observation. A single probe leaves 4
-- candidates 6h apart; probes at different times of day collapse that to one,
-- because max_tau is fixed while init advances.
--
-- WHY A PROBE TABLE. The derived init is only as good as today's calibration.
-- Storing the raw evidence (the series bounds seen at each collection) rather
-- than only the derived value means a later, better calibration can be applied
-- RETROACTIVELY to rows already written. That is the whole point: the evidence
-- is cheap, append-only, and cannot be reconstructed after the fact.
-- ---------------------------------------------------------------------------

-- Raw, append-only evidence. One row per (model, collection).
CREATE TABLE IF NOT EXISTS model_run_probe (
    probe_id      bigserial PRIMARY KEY,
    model_name    text        NOT NULL,
    api_model     text        NOT NULL,   -- Open-Meteo's own key, e.g. gem_global
    probe_time    timestamptz NOT NULL,   -- when we asked
    series_start  timestamptz NOT NULL,   -- first non-null valid_time returned
    series_end    timestamptz NOT NULL,   -- last non-null valid_time returned
    n_hours       integer     NOT NULL,
    request_end   timestamptz,            -- our forecast_days horizon; if
                                          -- series_end >= request_end the
                                          -- series was CLIPPED BY US and
                                          -- series_end carries no information
    truncated     boolean     NOT NULL DEFAULT false,
    UNIQUE (model_name, probe_time)
);
CREATE INDEX IF NOT EXISTS mrp_model_time ON model_run_probe (model_name, probe_time DESC);

-- Solved calibration, one row per model. Rewritten as evidence accumulates.
CREATE TABLE IF NOT EXISTS model_run_calibration (
    model_name     text PRIMARY KEY,
    max_tau_hours  integer,        -- NULL while still ambiguous
    cycle_hours    integer[],      -- cycle hours proven to occur, e.g. {0,12}
    n_probes       integer NOT NULL DEFAULT 0,
    n_candidates   integer,        -- 1 = resolved; >1 = still ambiguous
    candidates     integer[],      -- the surviving max_tau values
    method         text,
    resolved_at    timestamptz,
    notes          text
);

-- Provenance, as ERAS per model rather than a column on model_forecasts.
--
-- The first attempt added init_time_source to model_forecasts. That was wrong:
-- it needs ACCESS EXCLUSIVE on a 108M-row partitioned table, which conflicts
-- with every collector INSERT, so it queued behind an idle-in-transaction
-- session and would have blocked all ingest behind itself. Cancelled.
--
-- It is also the wrong shape. init_time provenance is not a property of an
-- individual row -- it is a property of HOW A MODEL WAS COLLECTED over a span
-- of time. One row per model per era answers the same question, costs nothing
-- to write, and cannot block ingest.
--
--   observed    - the source published the run time (GFS, ECMWF, HRRR, HYCOM)
--   derived     - computed as series_end - max_tau, calibration resolved
--   provisional - derived from an UNRESOLVED calibration; must not be used for
--                 lead-conditioned analysis
--   wallclock   - legacy: init_time was the collection time. Lead is wrong.
--   undefined   - no single init exists (Open-Meteo "seamless" blends stitch
--                 several models across leads, so there is no one run time)
CREATE TABLE IF NOT EXISTS model_init_provenance (
    model_name text        NOT NULL,
    valid_from timestamptz NOT NULL,
    valid_to   timestamptz,          -- NULL = still current
    source     text        NOT NULL
        CHECK (source IN ('observed','derived','provisional','wallclock','undefined')),
    note       text,
    PRIMARY KEY (model_name, valid_from)
);

-- A row's provenance is the era its init_time falls in.
CREATE OR REPLACE VIEW forecast_init_provenance AS
SELECT p.model_name, p.source, p.valid_from, p.valid_to, p.note
FROM model_init_provenance p;

-- Everything already on disk for the 9 Open-Meteo models is wall-clock.
-- Label it rather than delete it: the rows are still valid AT their valid_time
-- (the value came from a real forecast), they are only unusable for anything
-- conditioned on lead. The seamless blends get 'undefined', not 'wallclock',
-- because no correct value exists for them even in principle.
UPDATE model_retention_policy SET notes = coalesce(notes || ' ', '') ||
    '[2026-12-07] init_time was wall-clock; see model_run_calibration.'
WHERE model_name IN ('CMC_GDPS','CMC_HRDPS','DWD_ICON_GLOBAL','DWD_ICON_EU',
                     'JMA_GSM','MF_ARPEGE_WORLD','MF_ARPEGE_EU','UKMO_GLOBAL',
                     'BOM_ACCESS_G','OM_ECMWF_IFS','DWD_ICON_SEAMLESS','GFS_SEAMLESS');

INSERT INTO model_run_calibration (model_name, method, notes)
VALUES
  ('CMC_GDPS',          'series_end', 'GDPS cycles 00/12Z'),
  ('CMC_HRDPS',         'series_end', 'HRDPS cycles 00/06/12/18Z'),
  ('DWD_ICON_GLOBAL',   'series_end', 'ICON global cycles 00/06/12/18Z'),
  ('DWD_ICON_EU',       'series_end', NULL),
  ('JMA_GSM',           'series_end', 'series end seen on a :17 hour; verify'),
  ('MF_ARPEGE_WORLD',   'series_end', 'ARPEGE world cycles 00/06/12/18Z'),
  ('MF_ARPEGE_EU',      'series_end', NULL),
  ('UKMO_GLOBAL',       'series_end', 'UKMO global cycles 00/12Z'),
  ('BOM_ACCESS_G',      'series_end', NULL),
  ('OM_ECMWF_IFS',      'redundant',  'duplicates native ECMWF_IFS, which publishes a real init; prefer dropping'),
  ('DWD_ICON_SEAMLESS', 'undefined',  'Open-Meteo blend: stitches models across leads, no single init exists'),
  ('GFS_SEAMLESS',      'undefined',  'Open-Meteo blend: stitches models across leads, no single init exists')
ON CONFLICT (model_name) DO NOTHING;
