-- Extend the canonical variable maps so the live path can verify more than
-- the 52 cases it currently produces.
--
-- The live lattice was nearly empty for two reasons, neither of which was the
-- builder: lattice_model_points covered only the 5 hindcast models, and
-- lattice_model_map covered only 6 canonical variables. The retention work
-- fixed the first (station_grid_points now covers all 19 models). This fixes
-- the second.
--
-- Two mappings that look obvious are deliberately NOT made, because each
-- would manufacture exactly the kind of defect we purged 41,504 scores for:
--
--   total_precipitation  <->  METAR precipitation_1hr
--     Model precipitation is an accumulation whose window depends on the
--     model and the lead (since init, or since the previous output step).
--     METAR precipitation_1hr is a fixed one-hour total. Differencing them
--     directly compares a running total to an hourly rate and the error grows
--     with lead by construction. Needs per-model de-accumulation first.
--
--   surface_pressure  <->  METAR altimeter
--     Altimeter setting is reduced to sea level through the standard
--     atmosphere; station pressure is not. They differ by station elevation.
--     The METAR altimeter column is also corrupt, spanning 68-202 kPa. mslp
--     is already mapped and is the correct pressure comparison.

BEGIN;

-- ------------------------------------------------- new canonical variables --
INSERT INTO lattice_variables (canon_variable, unit, is_circular, censor_max) VALUES
    ('water_temperature', 'K', false, NULL),
    ('wave_period',       's', false, NULL)
ON CONFLICT (canon_variable) DO NOTHING;

-- ------------------------------------------------------ forecast side ------
INSERT INTO lattice_model_map (canon_variable, model_variable, derivation) VALUES
    -- 9 models carry direction as a field. Previously it could only be
    -- derived from u/v, which just 7 models provide, so two models were
    -- silently absent from every direction case.
    ('wind_direction_10m',      'wind_direction_10m',      'direct'),
    -- WW3's name for the same quantity NDBC reports as wave_height.
    ('wave_height',             'significant_wave_height', 'direct'),
    ('water_temperature',       'water_temperature',       'direct'),
    -- "primary" (WW3) and "dominant" (NDBC) both mean the period of the
    -- spectral peak. "average" period is a different statistic and is not
    -- mapped.
    ('wave_period',             'primary_wave_period',     'direct')
ON CONFLICT (canon_variable, model_variable, derivation) DO NOTHING;

-- ---------------------------------------------------- observation side -----
INSERT INTO lattice_obs_map (canon_variable, obs_variable) VALUES
    -- 224k gust observations existed with nowhere to go. No collector fetches
    -- a gust forecast yet, so this yields no cases today -- it means the
    -- lattice starts working the moment one does, instead of needing a
    -- schema change then.
    ('wind_gust_10m',     'wind_gust_10m'),
    ('water_temperature', 'water_temperature'),
    ('wave_period',       'dominant_wave_period')
ON CONFLICT (canon_variable, obs_variable) DO NOTHING;

COMMIT;

\echo '=== canonical variables now reachable on the live path ==='
SELECT v.canon_variable, v.unit, v.is_circular,
       (SELECT count(DISTINCT f.model_name)
          FROM lattice_model_map mm
          JOIN forecast_station_points_canon f ON f.variable = mm.model_variable
         WHERE mm.canon_variable = v.canon_variable) AS models_available,
       (SELECT count(*) FROM lattice_obs_map om
         WHERE om.canon_variable = v.canon_variable) AS obs_sources
FROM lattice_variables v
ORDER BY 4 DESC, 1;
