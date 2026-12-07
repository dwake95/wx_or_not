-- Variable canon. Every entry is a variable where a model forecast and a station
-- observation can be put on the same scale. Anything not listed here is not
-- comparable and is deliberately left out of the lattice.
INSERT INTO lattice_variables (canon_variable, unit, is_circular, censor_max, notes) VALUES
 ('temperature_2m',  'K',       false, NULL,
  'METAR calls it temperature_2m, NDBC calls it air_temperature_2m. The alias is why buoy temperature never matched a model before.'),
 ('dewpoint_2m',     'K',       false, NULL,
  'Same name on both sides.'),
 ('mslp',            'Pa',      false, NULL,
  'Mean sea level pressure. METAR altimeter is NOT used: its stored range is 68 to 202 kPa, which is not physical.'),
 ('visibility',      'm',       false, 16093.0,
  'METAR saturates at 16093 m (10 statute miles). Both sides are censored there, so a model forecasting 40 km is scored as correct when the sensor is pinned.'),
 ('wind_speed_10m',  'm s**-1', false, NULL,
  'NBM carries speed directly; the GRIB models carry u and v, so speed is derived as sqrt(u^2+v^2).'),
 ('wind_direction_10m','degrees', true, NULL,
  'Derived from u/v. Error is angular, not linear: 350 and 10 degrees are 20 apart.'),
 ('wave_height',     'm',       false, NULL,
  'Buoys only. Needs WW3 or HYCOM to be collecting before any case can form.')
ON CONFLICT (canon_variable) DO UPDATE
  SET unit = EXCLUDED.unit, is_circular = EXCLUDED.is_circular,
      censor_max = EXCLUDED.censor_max, notes = EXCLUDED.notes;

INSERT INTO lattice_obs_map (canon_variable, obs_variable) VALUES
 ('temperature_2m',     'temperature_2m'),
 ('temperature_2m',     'air_temperature_2m'),
 ('dewpoint_2m',        'dewpoint_2m'),
 ('mslp',               'mslp'),
 ('visibility',         'visibility'),
 ('wind_speed_10m',     'wind_speed_10m'),
 ('wind_direction_10m', 'wind_direction_10m'),
 ('wave_height',        'wave_height')
ON CONFLICT DO NOTHING;

INSERT INTO lattice_model_map (canon_variable, model_variable, derivation) VALUES
 ('temperature_2m',     'temperature_2m', 'direct'),
 ('dewpoint_2m',        'dewpoint_2m',    'direct'),
 ('mslp',               'mslp',           'direct'),
 ('visibility',         'visibility',     'direct'),
 ('wave_height',        'wave_height',    'direct'),
 ('wind_speed_10m',     'wind_speed_10m', 'direct'),
 ('wind_speed_10m',     'u_wind_10m',     'uv_speed'),
 ('wind_direction_10m', 'u_wind_10m',     'uv_direction')
ON CONFLICT DO NOTHING;

-- Known-bad series. These are kept out at build time rather than filtered later,
-- so the lattice never contains a case a defect could win.
INSERT INTO lattice_exclusions (model_name, canon_variable, reason) VALUES
 ('GEFS_SPREAD', NULL,
  'Ensemble spread is a standard deviation, not a prediction. It is a feature for the selector, never a competitor.'),
 ('HRRR', 'dewpoint_2m',
  'Wrong GRIB field or level: 14.3 K cold bias and 0.138 correlation with observations. Excluded until the field mapping is fixed.')
ON CONFLICT (model_name, COALESCE(canon_variable, '*')) DO UPDATE SET reason = EXCLUDED.reason;
