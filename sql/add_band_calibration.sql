-- P1-7 deployment: the band inflation factor, refitted on a trailing window.
--
-- Why a TABLE and not a constant. docs/P1_7_RESULTS.md measured the required
-- factor drifting 1.04-1.44 across four consecutive days. A constant 1.2433
-- would have covered 85.5-93.2 pct day to day -- trading a band that is too
-- narrow for one that is wrong in a different direction on half the days. So
-- the factor is refitted on a trailing window and STORED WITH ITS PROVENANCE,
-- and every pick records which factor it was served under.
--
-- Nothing here changes how the quantiles are built. The band stays centred on
-- the RAW forecast: the quantiles are of uncorrected error, so re-centring on
-- the bias-corrected value would subtract the bias twice.

CREATE TABLE IF NOT EXISTS band_calibration (
    canon_variable   TEXT        NOT NULL,
    lead_bucket      SMALLINT    NOT NULL,
    as_of_date       DATE        NOT NULL,
    lambda           DOUBLE PRECISION NOT NULL CHECK (lambda >= 1.0 AND lambda <= 3.0),
    n_cal            BIGINT      NOT NULL,
    cal_coverage_pct DOUBLE PRECISION,       -- coverage achieved ON the window
    window_start     TIMESTAMPTZ NOT NULL,
    window_end       TIMESTAMPTZ NOT NULL,
    window_days      INTEGER     NOT NULL,
    -- Which population it was fitted on. A factor fitted on replay rows is NOT
    -- the same evidence as one fitted on live rows, and a reader must be able
    -- to tell which without consulting a log.
    source_population TEXT       NOT NULL,
    -- TRUE when the fit wanted a factor above the 3.0 ceiling. Recorded rather
    -- than silently clamped: hitting the ceiling means the quantiles are not
    -- fixable by scaling, which is a finding and not a tuning problem.
    hit_ceiling      BOOLEAN     NOT NULL DEFAULT FALSE,
    -- TRUE when this cell inherited the variable's pooled factor for want of
    -- its own calibration picks.
    inherited        BOOLEAN     NOT NULL DEFAULT FALSE,
    built_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (canon_variable, lead_bucket, as_of_date)
);

-- The serving lookup: newest factor at or before the serving date.
CREATE INDEX IF NOT EXISTS band_calibration_lookup
    ON band_calibration (canon_variable, lead_bucket, as_of_date DESC);

-- What each pick was served under. band_low/band_high remain the SERVED band,
-- so every existing consumer keeps working; the pre-inflation band is kept
-- beside it so coverage of both can be measured later without re-deriving one
-- from the other.
ALTER TABLE selector_pick_log
    ADD COLUMN IF NOT EXISTS band_low_raw       DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS band_high_raw      DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS band_lambda        DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS band_lambda_as_of  DATE,
    ADD COLUMN IF NOT EXISTS band_calibrated    BOOLEAN,
    ADD COLUMN IF NOT EXISTS in_band_raw        BOOLEAN;

COMMENT ON COLUMN selector_pick_log.band_lambda IS
 'Inflation factor actually applied to this pick''s band. 1.0 means served '
 'uninflated. NULL means no band was served at all.';
COMMENT ON COLUMN selector_pick_log.band_calibrated IS
 'FALSE when no fitted factor existed for this (variable, lead bucket) and the '
 'band was served raw. Such a band must not be quoted.';
