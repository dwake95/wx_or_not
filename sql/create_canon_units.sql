-- Canonical units and plausibility screening for the live verification path.
--
-- The hindcast lattice was clean because the NAS pair parquets had already
-- been normalised upstream. The live store has not been, and auditing it
-- turned up three classes of defect that would each have produced a lattice
-- full of nonsense:
--
--   1. Unit disagreement between collectors for the SAME variable.
--      ai_models_collector.py stores Celsius and hectopascals raw, while
--      open_meteo_collector.py converts to K and Pa. So temperature_2m
--      arrives in K from 15 models and C from DWD_ICON_SEAMLESS and
--      GFS_SEAMLESS; surface_pressure in Pa from 7 and hPa from those same
--      two; total_precipitation in mm from 9, kg/m2 from 6 (identical) and
--      metres from ECMWF_IFS (1000x out).
--
--   2. A field that is not a forecast of the variable at all. GEFS_SPREAD
--      carries ensemble standard deviation. Its temperature_2m is labelled K
--      and ranges 0.05-3.64, which is correct for a spread and meaningless
--      as a temperature. Ranking it against GFS would score dispersion
--      against a thermometer.
--
--   3. Non-finite and physically impossible values. NaN in the WW3 wave
--      fields, negative precipitation from JMA_GSM, and METAR altimeter
--      spanning 68-202 kPa, which is not a pressure that occurs on Earth.
--
-- Fixing the collectors is necessary but not sufficient: it would not touch
-- rows already stored, and it leaves the next collector free to reintroduce
-- the problem. So normalisation is made authoritative here, at the read
-- boundary the lattice uses, and the collectors are fixed separately.
--
-- Design rule: nothing is dropped silently. A (variable, units) pair with no
-- conversion row does not quietly vanish from the lattice -- it shows up in
-- unmapped_forecast_units / unmapped_obs_units, which the builder checks and
-- refuses to proceed on.

BEGIN;

-- ------------------------------------------------------- normalisation -----
-- value_canon = value * scale + add_offset.
-- "offset" is reserved in SQL, hence add_offset.
CREATE TABLE IF NOT EXISTS lattice_unit_norm (
    variable    text NOT NULL,
    units_in    text NOT NULL,
    canon_unit  text NOT NULL,
    scale       double precision NOT NULL DEFAULT 1,
    add_offset  double precision NOT NULL DEFAULT 0,
    note        text,
    PRIMARY KEY (variable, units_in)
);

-- Physical plausibility, expressed in canonical units. A value outside these
-- is a data error, not weather, and is excluded from the lattice rather than
-- clamped: clamping would invent an observation.
CREATE TABLE IF NOT EXISTS lattice_variable_bounds (
    variable       text PRIMARY KEY,
    canon_unit     text NOT NULL,
    plausible_min  double precision NOT NULL,
    plausible_max  double precision NOT NULL,
    note           text
);

-- ------------------------------------------------------------ the maps -----
INSERT INTO lattice_unit_norm (variable, units_in, canon_unit, scale, add_offset, note) VALUES
    -- temperature: K is canonical
    ('temperature_2m',          'K',           'K', 1,      0,      NULL),
    ('temperature_2m',          'C',           'K', 1,      273.15, 'ai_models_collector stores raw Celsius'),
    ('dewpoint_2m',             'K',           'K', 1,      0,      NULL),
    ('dewpoint_2m',             'C',           'K', 1,      273.15, 'ai_models_collector stores raw Celsius'),
    ('temperature_850mb',       'K',           'K', 1,      0,      NULL),
    ('water_temperature',       'K',           'K', 1,      0,      NULL),
    -- pressure: Pa is canonical
    ('mslp',                    'Pa',          'Pa', 1,     0,      NULL),
    ('surface_pressure',        'Pa',          'Pa', 1,     0,      NULL),
    ('surface_pressure',        'hPa',         'Pa', 100,   0,      'ai_models_collector stores raw hectopascals'),
    -- precipitation: mm is canonical; kg/m2 over water is numerically identical
    ('total_precipitation',     'mm',          'mm', 1,     0,      NULL),
    ('total_precipitation',     'kg m**-2',    'mm', 1,     0,      '1 kg/m2 of water == 1 mm depth'),
    ('total_precipitation',     'm',           'mm', 1000,  0,      'ECMWF_IFS reports accumulation in metres'),
    ('precipitable_water',      'kg m**-2',    'mm', 1,     0,      NULL),
    -- wind: m s**-1 is canonical. 'm/s' is the same unit spelled differently;
    -- normalising the spelling is what lets the two group together at all.
    ('wind_speed_10m',          'm s**-1',     'm s**-1', 1, 0,     NULL),
    ('wind_speed_10m',          'm/s',         'm s**-1', 1, 0,     'spelling alias'),
    ('u_wind_10m',              'm s**-1',     'm s**-1', 1, 0,     NULL),
    ('v_wind_10m',              'm s**-1',     'm s**-1', 1, 0,     NULL),
    ('wind_gust_10m',           'm s**-1',     'm s**-1', 1, 0,     NULL),
    ('wind_gust_10m',           'm/s',         'm s**-1', 1, 0,     'spelling alias'),
    ('ocean_current_speed',     'm/s',         'm s**-1', 1, 0,     'spelling alias'),
    ('ocean_current_u',         'm/s',         'm s**-1', 1, 0,     'spelling alias'),
    ('ocean_current_v',         'm/s',         'm s**-1', 1, 0,     'spelling alias'),
    -- direction: degrees is canonical
    ('wind_direction_10m',      'degrees',     'degrees', 1, 0,     NULL),
    ('ocean_current_direction', 'degrees',     'degrees', 1, 0,     NULL),
    ('primary_wave_direction',  'Degree true', 'degrees', 1, 0,     'spelling alias'),
    ('swell_direction',         'Degree true', 'degrees', 1, 0,     'spelling alias'),
    ('mean_wave_direction',     'degrees',     'degrees', 1, 0,     NULL),
    -- lengths and periods
    ('visibility',              'm',           'm', 1,     0,      NULL),
    ('significant_wave_height', 'm',           'm', 1,     0,      NULL),
    ('wind_wave_height',        'm',           'm', 1,     0,      NULL),
    ('swell_height',            'm',           'm', 1,     0,      NULL),
    ('wave_height',             'm',           'm', 1,     0,      NULL),
    ('primary_wave_period',     's',           's', 1,     0,      NULL),
    ('swell_period',            's',           's', 1,     0,      NULL),
    ('average_wave_period',     's',           's', 1,     0,      NULL),
    ('dominant_wave_period',    's',           's', 1,     0,      NULL),
    -- observation-side names
    ('air_temperature_2m',      'K',           'K', 1,     0,      'NDBC spelling of temperature_2m'),
    ('precipitation_1hr',       'mm',          'mm', 1,    0,      NULL),
    -- carried for completeness; not verified against anything
    ('cape',                    'J kg**-1',    'J kg**-1', 1, 0,   NULL),
    ('salinity',                'PSU',         'PSU', 1,   0,      NULL),
    ('altimeter',               'Pa',          'Pa', 1,    0,      'values span 68-202 kPa: unusable, bounded out below')
ON CONFLICT (variable, units_in) DO UPDATE
   SET canon_unit = excluded.canon_unit, scale = excluded.scale,
       add_offset = excluded.add_offset, note = excluded.note;

INSERT INTO lattice_variable_bounds (variable, canon_unit, plausible_min, plausible_max, note) VALUES
    ('temperature_2m',          'K',       180,    340,    'coldest Antarctic to hottest desert surface air'),
    ('air_temperature_2m',      'K',       180,    340,    NULL),
    ('dewpoint_2m',             'K',       180,    320,    'dewpoint cannot exceed plausible air temperature'),
    ('temperature_850mb',       'K',       180,    320,    NULL),
    ('water_temperature',       'K',       271,    313,    'seawater freezes near 271 K'),
    ('mslp',                    'Pa',      87000,  109000, 'record range is 87-108.3 kPa'),
    ('surface_pressure',        'Pa',      50000,  109000, 'allows high-altitude stations'),
    ('altimeter',               'Pa',      87000,  109000, 'excludes the corrupt METAR altimeter rows'),
    ('total_precipitation',     'mm',      0,      2000,   'negative accumulation is a data error'),
    ('precipitation_1hr',       'mm',      0,      400,    NULL),
    ('precipitable_water',      'mm',      0,      100,    NULL),
    ('wind_speed_10m',          'm s**-1', 0,      120,    NULL),
    ('wind_gust_10m',           'm s**-1', 0,      150,    NULL),
    ('u_wind_10m',              'm s**-1', -120,   120,    NULL),
    ('v_wind_10m',              'm s**-1', -120,   120,    NULL),
    ('wind_direction_10m',      'degrees', 0,      360,    NULL),
    ('mean_wave_direction',     'degrees', 0,      360,    NULL),
    ('primary_wave_direction',  'degrees', 0,      360,    NULL),
    ('visibility',              'm',       0,      100000, NULL),
    ('wave_height',             'm',       0,      30,     NULL),
    ('significant_wave_height', 'm',       0,      30,     NULL),
    ('average_wave_period',     's',       0,      30,     NULL),
    ('dominant_wave_period',    's',       0,      30,     NULL),
    ('primary_wave_period',     's',       0,      30,     NULL)
ON CONFLICT (variable) DO UPDATE
   SET canon_unit = excluded.canon_unit,
       plausible_min = excluded.plausible_min,
       plausible_max = excluded.plausible_max,
       note = excluded.note;

-- ----------------------------------------------------------- exclusions ----
-- GEFS_SPREAD is dispersion, not a prediction of the variable.
INSERT INTO lattice_exclusions (model_name, canon_variable, reason)
VALUES ('GEFS_SPREAD', NULL,
        'ensemble standard deviation, not a forecast of the variable')
ON CONFLICT DO NOTHING;

COMMIT;

-- ------------------------------------------------- unmapped-unit alarms ----
-- Anything appearing here is silently absent from the lattice. The live
-- builder treats a non-empty result as fatal.
CREATE OR REPLACE VIEW unmapped_forecast_units AS
SELECT f.variable, f.units, count(DISTINCT f.model_name) AS models, count(*) AS rows
FROM forecast_station_points f
LEFT JOIN lattice_unit_norm n
       ON n.variable = f.variable AND n.units_in = f.units
WHERE n.variable IS NULL
GROUP BY 1, 2;

CREATE OR REPLACE VIEW unmapped_obs_units AS
SELECT o.variable, o.units, o.obs_type, count(*) AS rows
FROM observations o
LEFT JOIN lattice_unit_norm n
       ON n.variable = o.variable AND n.units_in = o.units
WHERE n.variable IS NULL
GROUP BY 1, 2, 3;

-- ------------------------------------------------------- canonical reads ---
CREATE OR REPLACE VIEW forecast_station_points_canon AS
SELECT f.model_name, f.point_id, f.variable, n.canon_unit AS units,
       f.init_time, f.valid_time, f.lead_time_hours, f.distance_km,
       f.value * n.scale + n.add_offset AS value
FROM forecast_station_points f
JOIN lattice_unit_norm n
  ON n.variable = f.variable AND n.units_in = f.units
LEFT JOIN lattice_variable_bounds b ON b.variable = f.variable
-- Postgres does NOT follow IEEE here: NaN = NaN is TRUE, so the usual
  -- "value = value" idiom silently passes NaN through. Compare against the
  -- NaN literal instead. Postgres also sorts NaN above every other value, so
  -- a bounds check happens to reject it too -- but only for variables that
  -- have bounds, which is why this guard has to stand on its own.
  WHERE f.value <> 'NaN'::double precision
  AND f.value <> 'Infinity'::double precision
  AND f.value <> '-Infinity'::double precision
  AND (b.variable IS NULL
       OR f.value * n.scale + n.add_offset
          BETWEEN b.plausible_min AND b.plausible_max)
  AND NOT EXISTS (SELECT 1 FROM lattice_exclusions x
                  WHERE x.model_name = f.model_name
                    AND x.canon_variable IS NULL);

CREATE OR REPLACE VIEW observations_canon AS
SELECT o.station_id, o.obs_type, o.variable, n.canon_unit AS units,
       o.obs_time, o.value * n.scale + n.add_offset AS value
FROM observations o
JOIN lattice_unit_norm n
  ON n.variable = o.variable AND n.units_in = o.units
LEFT JOIN lattice_variable_bounds b ON b.variable = o.variable
WHERE o.value <> 'NaN'::double precision          -- see note in the forecast view
  AND o.value <> 'Infinity'::double precision
  AND o.value <> '-Infinity'::double precision
  AND (b.variable IS NULL
       OR o.value * n.scale + n.add_offset
          BETWEEN b.plausible_min AND b.plausible_max);
