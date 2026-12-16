-- Per-model station-hour coverage, measured and stored.
--
-- Exists because a coverage collapse is invisible to every other check. Each
-- collector reported success for weeks while GFS_SEAMLESS covered 27 pct of
-- station-hours from a hardcoded 15-station list -- and that model is the
-- second most accurate in the roster, so the selector was being denied its
-- best candidate with nothing to say so. Freshness cannot catch this: the rows
-- that do arrive are perfectly fresh.
CREATE TABLE IF NOT EXISTS model_coverage (
    canon_variable         TEXT     NOT NULL,
    model_name             TEXT     NOT NULL,
    as_of_date             DATE     NOT NULL,
    window_days            INTEGER  NOT NULL,
    station_hours_covered  BIGINT   NOT NULL,
    station_hours_possible BIGINT   NOT NULL,
    -- Denominator is LIVE-VERIFIABLE station-hours (METAR + NDBC stations x
    -- hours). A forecast at a station with no observations can never be
    -- scored, so including it would flatter the share.
    coverage_share         DOUBLE PRECISION NOT NULL,
    built_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (canon_variable, model_name, as_of_date)
);

CREATE INDEX IF NOT EXISTS model_coverage_lookup
    ON model_coverage (canon_variable, as_of_date DESC, coverage_share DESC);

-- The coverage-chosen baseline, recorded on every pick beside always-GFS.
-- GFS is kept because every figure published so far uses it; the covered
-- baseline is added because GFS covers 16 pct of live station-hours, which is
-- how "selector vs always-GFS" became a claim about 2.5 pct of cases.
ALTER TABLE selector_pick_log
    ADD COLUMN IF NOT EXISTS covered_baseline_model      TEXT,
    ADD COLUMN IF NOT EXISTS covered_baseline_value      DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS covered_baseline_raw_value  DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS covered_baseline_coverage   DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS covered_baseline_predicted_abs_error DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS covered_baseline_abs_error  DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS covered_baseline_raw_abs_error DOUBLE PRECISION;

COMMENT ON COLUMN selector_pick_log.covered_baseline_coverage IS
 'Station-hour coverage share of the baseline named in '
 'covered_baseline_model, as measured when the pick was served. Stored with '
 'the pick so a later comparison can state the coverage without re-deriving '
 'it from a window that has since moved.';
