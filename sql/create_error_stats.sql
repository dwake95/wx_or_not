-- ---------------------------------------------------------------------
-- Verified-error statistics for the live serving path.
--
-- Why this exists
-- ---------------
-- The Dec 2026 blind hindcast (docs/hindcast/SCORECARD.md on branch
-- feature/hindcast-sbir) found that model *selection* contributed about
-- +0.3 percentage points of a 12.7% capacity gain. The gain came from
-- three other mechanisms, none of which existed in the live path:
--
--   1. bias correction by each model's trailing LOCAL error
--   2. a rating set at a chosen percentile of that model's verified error
--   3. a Marginal flag when the trailing error spread is unusually wide
--
-- HD1 and HD2 (selection beats the best single model) both FAILED.
-- HD1b and HD3 (risk-percentile rating, Marginal concentrates errors)
-- both PASSED. These tables are the substrate for 1-3, so the live path
-- serves the component the blind test actually credited.
--
-- Constants are the hindcast's, not re-chosen here (score_hindcast.py):
--   BC_DAYS    = 30   bias-correction window
--   ROLL_DAYS  = 60   sigma window
--   Q_DAYS     = 60   quantile window
--   MIN_N_ROLL = 20   minimum n for a bias or sigma
--   Q_MIN_N    = 50   minimum n for a quantile
--   MARG_PCTL  = 0.80 Marginal when sigma is above this percentile of its
--                     own training distribution (amendment 4d). The
--                     registered fixed-threshold rule 3e flagged 99.4% of
--                     hours and is not reproduced.
-- ---------------------------------------------------------------------

-- ---------------------------------------------------------------------
-- Station-level twin of lattice_model_daily. The existing daily table is
-- pooled over stations, so it cannot answer "what is THIS model's bias at
-- THIS site" -- which is the quantity the hindcast bias-corrected on, and
-- the one the pitch calls "verified local error".
--
-- Sums, not means: a rolling window as of any instant is a sum over
-- obs_date strictly before that instant, and sums are additive.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lattice_model_station_daily (
    canonical_model VARCHAR(50)      NOT NULL,
    canon_variable  VARCHAR(40)      NOT NULL,
    station_id      VARCHAR(20)      NOT NULL,
    lead_bucket     SMALLINT         NOT NULL,
    obs_date        DATE             NOT NULL,
    n               BIGINT           NOT NULL,
    sum_abs_error   DOUBLE PRECISION NOT NULL,
    sum_sq_error    DOUBLE PRECISION NOT NULL,
    sum_error       DOUBLE PRECISION NOT NULL,
    built_at        TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    PRIMARY KEY (canonical_model, canon_variable, station_id, lead_bucket, obs_date)
);

CREATE INDEX IF NOT EXISTS lmsd_lookup
    ON lattice_model_station_daily (canon_variable, station_id, lead_bucket, obs_date);

-- ---------------------------------------------------------------------
-- Point-in-time error statistics, one row per model/variable/site/lead
-- bucket/decision date.
--
-- station_id = '*' is the pooled-over-sites row. It is the documented
-- fallback when a site has too little history of its own, mirroring the
-- hindcast's qs/qp pair in hd1b_ratings(): prefer local, fall back to
-- pooled, and if neither clears its minimum n, correct nothing and set
-- no band. Serving must never silently treat a missing stat as zero.
--
-- Quantiles are of SIGNED error, which is a deliberate departure from the
-- hindcast's one-sided relative-error quantiles. Signed quantiles let a
-- consumer build an asymmetric band -- the cost of over-forecasting and
-- under-forecasting a threshold are not equal, and a symmetric band from
-- absolute error cannot express that. The one-sided derate the hindcast
-- used is recoverable as the upper tail alone.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lattice_model_error_stats (
    canonical_model VARCHAR(50)      NOT NULL,
    canon_variable  VARCHAR(40)      NOT NULL,
    station_id      VARCHAR(20)      NOT NULL,   -- '*' = pooled over stations
    lead_bucket     SMALLINT         NOT NULL,
    as_of_date      DATE             NOT NULL,

    -- bias: mean signed error over BC_DAYS, NULL when n < MIN_N_ROLL
    n_bias          BIGINT,
    bias            DOUBLE PRECISION,

    -- sigma: sd of signed error over ROLL_DAYS, NULL when n < MIN_N_ROLL
    n_sigma         BIGINT,
    sigma           DOUBLE PRECISION,

    -- quantiles of signed error over Q_DAYS, NULL when n < Q_MIN_N
    n_q             BIGINT,
    q05             DOUBLE PRECISION,
    q10             DOUBLE PRECISION,
    q50             DOUBLE PRECISION,
    q90             DOUBLE PRECISION,
    q95             DOUBLE PRECISION,
    q99             DOUBLE PRECISION,

    built_at        TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    PRIMARY KEY (canonical_model, canon_variable, station_id, lead_bucket, as_of_date)
);

CREATE INDEX IF NOT EXISTS lmes_lookup
    ON lattice_model_error_stats (canon_variable, station_id, lead_bucket, as_of_date);

-- ---------------------------------------------------------------------
-- The Marginal threshold, per variable and lead bucket: the MARG_PCTL
-- percentile of sigma over a reference period. Stored rather than
-- recomputed at serve time, because it must come from a fixed reference
-- window -- recomputing it against recent data would make the flag drift
-- with the weather instead of marking genuinely unusual spread.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS marginal_thresholds (
    canon_variable  VARCHAR(40)      NOT NULL,
    lead_bucket     SMALLINT         NOT NULL,
    pctl            DOUBLE PRECISION NOT NULL,
    sigma_threshold DOUBLE PRECISION NOT NULL,
    n_sigmas        BIGINT           NOT NULL,
    ref_start       DATE             NOT NULL,
    ref_end         DATE             NOT NULL,
    built_at        TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    PRIMARY KEY (canon_variable, lead_bucket)
);
