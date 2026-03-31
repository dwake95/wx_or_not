-- Customer-Facing Decision Layer Schema
-- Creates tables for customer accounts, locations, thresholds, and decision logging

-- Customer accounts
CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    name VARCHAR(200) NOT NULL,
    industry VARCHAR(50),  -- construction, maritime, trucking, events, agriculture, energy
    contact_email VARCHAR(200),
    contact_phone VARCHAR(20),
    api_key VARCHAR(64) UNIQUE,
    active BOOLEAN DEFAULT true,
    delivery_times JSONB DEFAULT '["06:00", "18:00"]',  -- local time delivery schedule
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Customer locations
CREATE TABLE IF NOT EXISTS customer_locations (
    id SERIAL PRIMARY KEY,
    customer_id INT REFERENCES customers(id),
    name VARCHAR(200),
    lat FLOAT NOT NULL,
    lon FLOAT NOT NULL,
    timezone VARCHAR(50) DEFAULT 'America/Los_Angeles',
    forecast_horizons JSONB DEFAULT '[6, 24, 48, 72]',  -- hours ahead to forecast
    active BOOLEAN DEFAULT true
);

-- Operational thresholds (what matters to this customer)
CREATE TABLE IF NOT EXISTS operational_thresholds (
    id SERIAL PRIMARY KEY,
    customer_id INT REFERENCES customers(id),
    location_id INT REFERENCES customer_locations(id),
    operation_name VARCHAR(200),  -- "Crane Operations", "Concrete Pour", "Delivery Route"
    variable VARCHAR(50),         -- temperature_2m, wind_speed_10m, precipitation, visibility
    caution_min FLOAT,            -- below this = caution
    caution_max FLOAT,            -- above this = caution
    nogo_min FLOAT,               -- below this = no-go
    nogo_max FLOAT,               -- above this = no-go
    units VARCHAR(20),            -- mph, degF, inches, miles
    priority INT DEFAULT 1        -- higher = more important threshold
);

-- Decision log (audit trail)
CREATE TABLE IF NOT EXISTS decision_log (
    id BIGSERIAL PRIMARY KEY,
    customer_id INT REFERENCES customers(id),
    location_id INT REFERENCES customer_locations(id),
    valid_time TIMESTAMPTZ,
    lead_time_hours INT,
    operation_name VARCHAR(200),
    decision VARCHAR(10),         -- GO, CAUTION, NO-GO
    confidence VARCHAR(10),       -- HIGH, MEDIUM, LOW
    triggering_variables JSONB,   -- which thresholds were hit
    recommended_model VARCHAR(50),
    forecast_values JSONB,        -- actual parameter values used
    explanation TEXT,             -- LLM-generated plain English
    delivered_at TIMESTAMPTZ,
    delivery_method VARCHAR(20),  -- email, sms, api
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Industry threshold templates
CREATE TABLE IF NOT EXISTS threshold_templates (
    id SERIAL PRIMARY KEY,
    industry VARCHAR(50),
    operation_name VARCHAR(200),
    variable VARCHAR(50),
    caution_min FLOAT,
    caution_max FLOAT,
    nogo_min FLOAT,
    nogo_max FLOAT,
    units VARCHAR(20),
    source VARCHAR(100)  -- "OSHA", "ASCE", "custom"
);

-- Populate threshold templates with industry standards

-- Construction Industry
INSERT INTO threshold_templates (industry, operation_name, variable, caution_min, caution_max, nogo_min, nogo_max, units, source) VALUES
('construction', 'Crane Operations', 'wind_speed_10m', NULL, 25.0, NULL, 35.0, 'mph', 'OSHA'),
('construction', 'Concrete Pour', 'temperature_2m', 35.0, 90.0, NULL, 95.0, 'degF', 'ASCE'),
('construction', 'Concrete Pour', 'temperature_2m', 45.0, NULL, 35.0, NULL, 'degF', 'ASCE'),
('construction', 'Concrete Pour', 'precipitation_rate', NULL, 0.1, NULL, 0.25, 'in/hr', 'ASCE'),
('construction', 'Lightning Risk', 'cape', NULL, 500.0, NULL, 1500.0, 'J/kg', 'NFPA'),
('construction', 'Exterior Work', 'wind_speed_10m', NULL, 20.0, NULL, 30.0, 'mph', 'OSHA');

-- Maritime Industry
INSERT INTO threshold_templates (industry, operation_name, variable, caution_min, caution_max, nogo_min, nogo_max, units, source) VALUES
('maritime', 'Small Craft Operations', 'wind_speed_10m', NULL, 15.0, NULL, 25.0, 'kts', 'NOAA'),
('maritime', 'Large Vessel Operations', 'wave_height', NULL, 6.0, NULL, 12.0, 'ft', 'USCG'),
('maritime', 'Navigation', 'visibility', 3.0, NULL, 1.0, NULL, 'mi', 'USCG'),
('maritime', 'Fog Operations', 'visibility', 0.5, NULL, 0.25, NULL, 'mi', 'USCG');

-- Trucking Industry
INSERT INTO threshold_templates (industry, operation_name, variable, caution_min, caution_max, nogo_min, nogo_max, units, source) VALUES
('trucking', 'High-Profile Vehicles', 'wind_speed_10m', NULL, 35.0, NULL, 50.0, 'mph', 'FMCSA'),
('trucking', 'Winter Driving', 'visibility', 0.25, NULL, 0.1, NULL, 'mi', 'FMCSA'),
('trucking', 'Ice/Snow Conditions', 'temperature_2m', 32.0, NULL, 28.0, NULL, 'degF', 'custom');

-- Events/Outdoor Industry
INSERT INTO threshold_templates (industry, operation_name, variable, caution_min, caution_max, nogo_min, nogo_max, units, source) VALUES
('events', 'Outdoor Events', 'cape', NULL, 500.0, NULL, 1500.0, 'J/kg', 'custom'),
('events', 'Outdoor Events', 'precipitation_rate', NULL, 0.1, NULL, 0.25, 'in/hr', 'custom'),
('events', 'Outdoor Events', 'wind_speed_10m', NULL, 20.0, NULL, 35.0, 'mph', 'custom'),
('events', 'Heat Safety', 'temperature_2m', NULL, 95.0, NULL, 105.0, 'degF', 'OSHA');

-- Agriculture Industry
INSERT INTO threshold_templates (industry, operation_name, variable, caution_min, caution_max, nogo_min, nogo_max, units, source) VALUES
('agriculture', 'Frost Protection', 'temperature_2m', 36.0, NULL, 32.0, NULL, 'degF', 'custom'),
('agriculture', 'Spray Operations', 'wind_speed_10m', NULL, 10.0, NULL, 15.0, 'mph', 'EPA'),
('agriculture', 'Harvest Operations', 'relative_humidity', NULL, 85.0, NULL, 95.0, '%', 'custom');

-- Create indices for performance
CREATE INDEX IF NOT EXISTS idx_customer_locations_customer ON customer_locations(customer_id);
CREATE INDEX IF NOT EXISTS idx_operational_thresholds_customer ON operational_thresholds(customer_id);
CREATE INDEX IF NOT EXISTS idx_operational_thresholds_location ON operational_thresholds(location_id);
CREATE INDEX IF NOT EXISTS idx_decision_log_customer ON decision_log(customer_id);
CREATE INDEX IF NOT EXISTS idx_decision_log_location ON decision_log(location_id);
CREATE INDEX IF NOT EXISTS idx_decision_log_valid_time ON decision_log(valid_time);
CREATE INDEX IF NOT EXISTS idx_threshold_templates_industry ON threshold_templates(industry);
