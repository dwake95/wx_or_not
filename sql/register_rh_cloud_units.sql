-- Unit normalisation and plausibility bounds for the two newly collected
-- variables.  2026-12-08.
--
-- lattice_unit_norm is joined with an INNER JOIN in
-- forecast_station_points_canon and observations_canon, so a (variable,
-- units_in) pair that is absent here is not rejected loudly -- it simply never
-- appears in the canonical views, and the lattice builds zero cases for it.
-- The unmapped_forecast_units / unmapped_obs_units views exist to catch
-- exactly this, and the live builder treats them as fatal, so these rows have
-- to land in the same change as the collectors that start producing the units.
--
-- Both unit spellings are registered for each variable because the two code
-- paths disagree: Open-Meteo is parsed into our own strings ('percent'), while
-- pygrib reports the GRIB table's own ('%'). Neither is wrong, and normalising
-- here is cheaper than forcing one spelling through both collectors.

BEGIN;

INSERT INTO lattice_unit_norm (variable, units_in, canon_unit, scale, add_offset, note) VALUES
  ('relative_humidity_2m', 'percent', 'percent', 1,    0, NULL),
  ('relative_humidity_2m', '%',       'percent', 1,    0, 'pygrib reports the GRIB table spelling'),
  ('cloud_cover',          'fraction', 'fraction', 1,   0, NULL),
  -- Defence in depth. Both collectors scale percent to fraction on ingest, so
  -- these two rows should never match anything. If one ever does, it means a
  -- collector dropped its scale factor, and normalising here keeps a 100x
  -- error out of the lattice instead of letting the bounds check silently bin
  -- every row.
  ('cloud_cover',          'percent', 'fraction', 0.01, 0, 'only if a collector forgot to scale'),
  ('cloud_cover',          '%',       'fraction', 0.01, 0, 'only if a collector forgot to scale')
ON CONFLICT (variable, units_in) DO UPDATE
  SET canon_unit = EXCLUDED.canon_unit, scale = EXCLUDED.scale,
      add_offset = EXCLUDED.add_offset, note = EXCLUDED.note;

INSERT INTO lattice_variable_bounds (variable, canon_unit, plausible_min, plausible_max, note) VALUES
  -- 105, not 100: models carry supersaturation and IEM's derived relh lands on
  -- 100.0 in fog. A strict 100 ceiling would discard physically real rows at
  -- exactly the saturated conditions a humidity forecast is judged on.
  ('relative_humidity_2m', 'percent',  0, 105, 'allows model supersaturation just above saturation'),
  ('cloud_cover',          'fraction', 0,   1, 'fraction, not percent -- a percent row here means a collector lost its scale')
ON CONFLICT (variable) DO UPDATE
  SET canon_unit = EXCLUDED.canon_unit, plausible_min = EXCLUDED.plausible_min,
      plausible_max = EXCLUDED.plausible_max, note = EXCLUDED.note;

COMMIT;

-- Must both be empty, or the lattice is silently dropping data.
SELECT 'unmapped_forecast' AS check, * FROM unmapped_forecast_units;
SELECT 'unmapped_obs' AS check, * FROM unmapped_obs_units;
