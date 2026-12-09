-- Register relative_humidity_2m, cloud_cover and wind_gust_10m for live
-- evaluation.  2026-12-08.
--
-- Why this was needed
-- -------------------
-- Three of the six trained selectors cover these variables, and all three
-- trained purely on NAS hindcast pairs, because the live path could not form a
-- single case for any of them:
--
--   * no collector requested the forecast field  (fixed in the collectors)
--   * observations held no humidity or cloud at all, because the METAR parser
--     dropped relh and skyc1..4 out of a response that already contained them
--   * lattice_model_map had no row for wind_gust_10m, so even though gust
--     observations existed (225k rows), nothing on the model side could join
--     to them
--
-- The last one is the quiet failure: gust looked collected and verified from
-- either side on its own, and produced nothing because the mapping between
-- them was missing.

BEGIN;

INSERT INTO lattice_variables (canon_variable, unit, is_circular, censor_max, notes)
VALUES
  ('relative_humidity_2m', 'percent', false, NULL,
   'Relative humidity, 0-100. METAR carries no RH field; IEM derives relh '
   'from tmpf/dwpf, which is the same computation we would do ourselves.'),
  ('cloud_cover', 'fraction', false, NULL,
   'Total cloud cover as a 0-1 fraction. Model side is GRIB/Open-Meteo percent '
   'scaled by 0.01. Observation side is the METAR sky-cover category mapped to '
   'the midpoint of its octa range, giving only five distinct truth values -- '
   'which is why this is the weakest of the six selectors. GOES ABI is the fix.')
ON CONFLICT (canon_variable) DO UPDATE
  SET unit = EXCLUDED.unit, notes = EXCLUDED.notes;

INSERT INTO lattice_obs_map (canon_variable, obs_variable) VALUES
  ('relative_humidity_2m', 'relative_humidity_2m'),
  ('cloud_cover',          'cloud_cover')
ON CONFLICT DO NOTHING;

INSERT INTO lattice_model_map (canon_variable, model_variable, derivation) VALUES
  ('relative_humidity_2m', 'relative_humidity_2m', 'direct'),
  ('cloud_cover',          'cloud_cover',          'direct'),
  -- The missing row that silently cost us every live gust case.
  ('wind_gust_10m',        'wind_gust_10m',        'direct')
ON CONFLICT DO NOTHING;

COMMIT;

SELECT canon_variable, obs_variable FROM lattice_obs_map
WHERE canon_variable IN ('relative_humidity_2m','cloud_cover','wind_gust_10m')
ORDER BY 1;

SELECT canon_variable, model_variable, derivation FROM lattice_model_map
WHERE canon_variable IN ('relative_humidity_2m','cloud_cover','wind_gust_10m')
ORDER BY 1;
