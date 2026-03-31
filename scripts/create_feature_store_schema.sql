-- Feature Store Database Schema
-- Rolling verification performance, ensemble consensus, physical consistency, and ML training samples

-- Rolling verification performance per model/variable/region
CREATE TABLE IF NOT EXISTS model_performance (
    id BIGSERIAL PRIMARY KEY,
    model_name VARCHAR(50) NOT NULL,
    variable VARCHAR(50) NOT NULL,
    region VARCHAR(50) NOT NULL,
    lead_time_hours INT NOT NULL,
    verification_type VARCHAR(20) DEFAULT 'station_obs',
    mae_7d FLOAT,
    mae_30d FLOAT,
    mae_90d FLOAT,
    rmse_7d FLOAT,
    bias_7d FLOAT,
    skill_score_7d FLOAT,
    rank_7d INT,
    sample_count_7d INT,
    computed_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(model_name, variable, region, lead_time_hours, verification_type)
);

CREATE INDEX IF NOT EXISTS idx_model_performance_lookup
    ON model_performance(model_name, variable, region, lead_time_hours);

-- Ensemble consensus per variable/region/valid_time
CREATE TABLE IF NOT EXISTS ensemble_consensus (
    id BIGSERIAL PRIMARY KEY,
    valid_time TIMESTAMPTZ NOT NULL,
    region VARCHAR(50) NOT NULL,
    variable VARCHAR(50) NOT NULL,
    lead_time_hours INT NOT NULL,
    consensus_mean FLOAT,
    consensus_std FLOAT,        -- inter-model spread
    n_models INT,               -- how many models contributed
    outlier_models JSONB,       -- models > 2sigma from mean
    gefs_spread FLOAT,          -- GEFS internal ensemble spread if available
    physical_consistency_score FLOAT,  -- 0-1, higher=more physically consistent
    computed_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(valid_time, region, variable, lead_time_hours)
);

CREATE INDEX IF NOT EXISTS idx_ensemble_consensus_lookup
    ON ensemble_consensus(valid_time, region, variable, lead_time_hours);

-- Physical consistency flags
CREATE TABLE IF NOT EXISTS physical_consistency_checks (
    id BIGSERIAL PRIMARY KEY,
    model_name VARCHAR(50) NOT NULL,
    valid_time TIMESTAMPTZ NOT NULL,
    region VARCHAR(50) NOT NULL,
    check_name VARCHAR(100),    -- "temp_dewpoint_spread", "wind_pressure_gradient", "cape_cin_balance"
    passed BOOLEAN,
    expected_range_min FLOAT,
    expected_range_max FLOAT,
    actual_value FLOAT,
    severity VARCHAR(10),       -- "minor", "moderate", "severe"
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_physical_consistency_model_time
    ON physical_consistency_checks(model_name, valid_time, region);

-- Training samples for ML (one row per forecast verification event)
CREATE TABLE IF NOT EXISTS training_samples (
    id BIGSERIAL PRIMARY KEY,
    valid_time TIMESTAMPTZ NOT NULL,
    region VARCHAR(50) NOT NULL,
    variable VARCHAR(50) NOT NULL,
    lead_time_hours INT NOT NULL,
    season VARCHAR(10),
    month INT,
    enso_phase FLOAT,
    pdo_phase FLOAT,
    mjo_phase INT,
    mjo_amplitude FLOAT,
    weather_regime VARCHAR(30),
    ensemble_spread FLOAT,
    inter_model_spread FLOAT,
    n_models_available INT,
    gefs_spread FLOAT,
    -- Per-model recent performance features (dynamic columns via JSONB)
    model_mae_7d JSONB,         -- {"GFS": 1.2, "HRRR": 0.8, "ECMWF_IFS": 0.9}
    model_mae_30d JSONB,
    model_rank_7d JSONB,        -- {"GFS": 3, "HRRR": 1, "ECMWF_IFS": 2}
    physical_consistency JSONB, -- {"GFS": 0.95, "HRRR": 0.98}
    best_model VARCHAR(50),     -- TARGET: which model won
    best_model_mae FLOAT,
    second_best_model VARCHAR(50),
    margin FLOAT,               -- how much better was best vs second
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_training_samples_time
    ON training_samples(valid_time DESC);
CREATE INDEX IF NOT EXISTS idx_training_samples_region_var
    ON training_samples(region, variable, lead_time_hours);

-- Weather regimes table
CREATE TABLE IF NOT EXISTS weather_regimes (
    id BIGSERIAL PRIMARY KEY,
    valid_time TIMESTAMPTZ NOT NULL,
    region VARCHAR(50) NOT NULL,
    regime VARCHAR(30) NOT NULL,  -- "convective", "frontal", "marine_layer", "heat_dome", "tropical", "quiescent"
    confidence FLOAT DEFAULT 1.0,
    cape FLOAT,
    temp_anomaly FLOAT,
    mslp_gradient FLOAT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(valid_time, region)
);

CREATE INDEX IF NOT EXISTS idx_weather_regimes_lookup
    ON weather_regimes(valid_time, region);
