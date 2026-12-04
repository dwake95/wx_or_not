-- Per-model / per-observation retention policy.
--
-- Rationale: retention is not a single global window. Each model publishes a
-- different maximum lead time (HRRR 18h vs GEFS 240h) at a different temporal
-- resolution, and raw forecast rows only need to survive long enough to be
-- verified. Measured verification processing lag (score created_at minus
-- forecast_valid_time, 45-day sample) is p50 9h21m / p95 14h56m / p99 18h58m,
-- so one day covers the lag; two more days absorb collector outages.
--
--   retention_days = ceil(max_forecast_hours / 24) + verification_lag_days
--                                                  + safety_margin_days
--
-- Forecast data is perishable and is purged once verified. Analysis data is
-- the historical record of what actually happened and is archived instead.

CREATE TABLE IF NOT EXISTS model_retention_policy (
    model_name              varchar(50)  PRIMARY KEY,
    max_forecast_hours      integer      NOT NULL,
    forecast_interval_hours numeric(5,2),
    cycles_per_day          integer,
    verification_lag_days   integer      NOT NULL DEFAULT 1,
    safety_margin_days      integer      NOT NULL DEFAULT 2,
    retention_days          integer      GENERATED ALWAYS AS (
                                ceil(max_forecast_hours / 24.0)::integer
                                + verification_lag_days
                                + safety_margin_days) STORED,
    is_analysis             boolean      NOT NULL DEFAULT false,
    archive_raw             boolean      NOT NULL DEFAULT false,
    active                  boolean      NOT NULL DEFAULT true,
    notes                   text,
    updated_at              timestamptz  DEFAULT now()
);

COMMENT ON COLUMN model_retention_policy.forecast_interval_hours IS
    'Nominal step between forecast hours; NULL when the step is irregular.';
COMMENT ON COLUMN model_retention_policy.is_analysis IS
    'Analysis/reanalysis product: historical record, archive rather than purge.';
COMMENT ON COLUMN model_retention_policy.archive_raw IS
    'Push raw GRIB/NetCDF to the NAS archive before purging from the DB.';

CREATE TABLE IF NOT EXISTS observation_source_policy (
    obs_source_type          varchar(50) PRIMARY KEY,
    nominal_interval_minutes integer,
    interpolate              boolean     NOT NULL DEFAULT false,
    max_interp_gap_minutes   integer,
    retention_days           integer     NOT NULL DEFAULT 400,
    active                   boolean     NOT NULL DEFAULT true,
    notes                    text,
    updated_at               timestamptz DEFAULT now()
);

COMMENT ON TABLE observation_source_policy IS
    'Observations are ground truth, not perishable: retained far longer than '
    'forecasts. interpolate controls whether sub-cadence gaps may be filled '
    'when matching a forecast valid_time.';
