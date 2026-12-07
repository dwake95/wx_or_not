-- ===========================================================================
-- Comparison lattice for Wx_or_0
--
-- The problem this solves: verification used to run one model at a time and
-- match each observation to whichever forecast point happened to be nearest
-- in space, ignoring lead time as a dimension. Because every model is on a
-- different grid, no two models landed on the same (place, time, variable,
-- lead) case, so there was almost never a winner to learn from -- 1.28 models
-- per situation across 103,834 scores.
--
-- The lattice inverts that. The cases are defined FIRST, anchored on the 37
-- observing stations, and every model is then asked to fill the same cell.
-- A cell is only kept when two or more models can fill it, so by construction
-- every row in lattice_cases is a situation with a comparable winner.
--
-- Created 2026-12-07.
-- ===========================================================================

CREATE OR REPLACE FUNCTION lattice_haversine_km(
    lat1 double precision, lon1 double precision,
    lat2 double precision, lon2 double precision)
RETURNS double precision
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT 6371.0 * 2 * asin(sqrt(
      power(sin(radians(lat2 - lat1) / 2), 2)
    + cos(radians(lat1)) * cos(radians(lat2))
    * power(sin(radians(lon2 - lon1) / 2), 2)));
$$;

-- Meteorological wind direction ("from" direction) out of u/v components.
CREATE OR REPLACE FUNCTION lattice_uv_to_direction(u double precision, v double precision)
RETURNS double precision
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT CASE WHEN u = 0 AND v = 0 THEN NULL
              ELSE mod((270.0 - degrees(atan2(v, u)))::numeric, 360.0)::double precision END;
$$;

-- Smallest angle between two bearings. Linear subtraction is wrong for
-- directions: 350 degrees and 10 degrees are 20 apart, not 340.
CREATE OR REPLACE FUNCTION lattice_angular_error(a double precision, b double precision)
RETURNS double precision
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT LEAST(abs(a - b), 360.0 - abs(a - b));
$$;

-- --------------------------------------------------------------------------
-- Configuration: which variables are comparable, and how each side spells them
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lattice_variables (
    canon_variable  varchar(50) PRIMARY KEY,
    unit            varchar(20)  NOT NULL,
    is_circular     boolean      NOT NULL DEFAULT false,
    -- Observations that saturate at a sensor limit cannot be compared above it.
    censor_max      double precision,
    notes           text
);

CREATE TABLE IF NOT EXISTS lattice_obs_map (
    canon_variable varchar(50) NOT NULL REFERENCES lattice_variables(canon_variable),
    obs_variable   varchar(50) NOT NULL,
    PRIMARY KEY (canon_variable, obs_variable)
);

-- derivation: 'direct' takes the model field as is; 'uv_speed' and
-- 'uv_direction' derive it from u_wind_10m / v_wind_10m, which is how the
-- GRIB-based models carry wind while NBM carries speed directly.
CREATE TABLE IF NOT EXISTS lattice_model_map (
    canon_variable varchar(50) NOT NULL REFERENCES lattice_variables(canon_variable),
    model_variable varchar(50) NOT NULL,
    derivation     varchar(20) NOT NULL DEFAULT 'direct',
    PRIMARY KEY (canon_variable, model_variable, derivation)
);

CREATE TABLE IF NOT EXISTS lattice_exclusions (
    model_name     varchar(50) NOT NULL,
    canon_variable varchar(50),            -- NULL excludes the model entirely
    reason         text NOT NULL,
    added_at       timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS lattice_exclusions_key
    ON lattice_exclusions (model_name, COALESCE(canon_variable, '*'));

-- --------------------------------------------------------------------------
-- The lattice itself
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lattice_stations (
    station_id varchar(50) PRIMARY KEY,
    obs_type   varchar(50) NOT NULL,
    lat        double precision NOT NULL,
    lon        double precision NOT NULL,
    region     varchar(50),
    refreshed_at timestamptz NOT NULL DEFAULT now()
);

-- One nearest grid point per model, variable and station. Precomputed because
-- grids are static: this is what turns verification from a per-observation
-- distance search into a join.
CREATE TABLE IF NOT EXISTS lattice_model_points (
    model_name  varchar(50) NOT NULL,
    variable    varchar(50) NOT NULL,
    station_id  varchar(50) NOT NULL REFERENCES lattice_stations(station_id) ON DELETE CASCADE,
    fcst_lat    double precision NOT NULL,
    fcst_lon    double precision NOT NULL,
    distance_km double precision NOT NULL,
    refreshed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (model_name, variable, station_id)
);

CREATE TABLE IF NOT EXISTS lattice_cases (
    case_id        bigserial PRIMARY KEY,
    station_id     varchar(50) NOT NULL REFERENCES lattice_stations(station_id) ON DELETE CASCADE,
    canon_variable varchar(50) NOT NULL REFERENCES lattice_variables(canon_variable),
    valid_time     timestamptz NOT NULL,
    lead_time_hours int NOT NULL,
    observed_value double precision NOT NULL,
    obs_time       timestamptz NOT NULL,
    n_models       int NOT NULL,
    best_model     varchar(50),
    margin         double precision,     -- 2nd best error minus best error
    built_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (station_id, canon_variable, valid_time, lead_time_hours)
);
CREATE INDEX IF NOT EXISTS lattice_cases_var_lead ON lattice_cases (canon_variable, lead_time_hours);
CREATE INDEX IF NOT EXISTS lattice_cases_valid    ON lattice_cases (valid_time);
CREATE INDEX IF NOT EXISTS lattice_cases_best     ON lattice_cases (best_model);

CREATE TABLE IF NOT EXISTS lattice_scores (
    case_id        bigint      NOT NULL REFERENCES lattice_cases(case_id) ON DELETE CASCADE,
    model_name     varchar(50) NOT NULL,
    forecast_value double precision NOT NULL,
    init_time      timestamptz NOT NULL,
    distance_km    double precision NOT NULL,
    error          double precision NOT NULL,
    absolute_error double precision NOT NULL,
    squared_error  double precision NOT NULL,
    rank_in_case   int NOT NULL,
    PRIMARY KEY (case_id, model_name)
);
CREATE INDEX IF NOT EXISTS lattice_scores_model ON lattice_scores (model_name);

-- Per-model skill restricted to cases the model actually competed in, which is
-- the only comparison that means anything.
CREATE OR REPLACE VIEW lattice_skill AS
SELECT s.model_name, c.canon_variable, c.lead_time_hours,
       count(*)                                   AS n_cases,
       avg(s.absolute_error)                      AS mae,
       sqrt(avg(s.squared_error))                 AS rmse,
       avg(s.error)                               AS bias,
       count(*) FILTER (WHERE s.rank_in_case = 1) AS wins,
       count(*) FILTER (WHERE s.rank_in_case = 1)::double precision / count(*) AS win_rate
FROM lattice_scores s JOIN lattice_cases c USING (case_id)
GROUP BY 1, 2, 3;
