-- Canonical -> customer-threshold unit conversion for the decision engine.
--
-- operational_thresholds states its limits in the units the customer works in:
-- mph for a crane's wind limit, degF for exterior work, in/hr for rain. The
-- serving path hands back canonical SI, because that is what
-- lattice_unit_norm normalises everything to and what the verified error
-- statistics are measured in.
--
-- Nothing reconciled the two. _evaluate_threshold() compared the number it was
-- given against the number in the row, and the `units` column sat unread
-- beside both. Measured on 2026-12-14 against the one configured customer:
--
--   wind_speed_10m  nogo_max 35 mph  vs  m/s   -> 35 m/s is 78 mph, so a
--                                               genuinely unsafe 20 m/s
--                                               (45 mph) lift read as GO
--   temperature_2m  nogo_max 105 degF vs K     -> every Kelvin value on Earth
--                                               exceeds 105, so this
--                                               threshold could only ever
--                                               return NO-GO
--
-- The same class of defect as the wind_speed_unit mislabel in
-- ai_models_collector: a number compared against a number, with the unit
-- carried alongside in a field nobody read.
--
-- Design rule, inherited from create_canon_units.sql: nothing is converted by
-- guess. A (variable, threshold_unit) pair with no row here does not get an
-- assumed identity conversion -- the decision engine refuses to evaluate that
-- threshold and says so, and the pair appears in unmapped_threshold_units.

BEGIN;

-- value_in_threshold_units = value_canon * scale + add_offset.
CREATE TABLE IF NOT EXISTS threshold_unit_norm (
    variable        text NOT NULL,
    canon_unit      text NOT NULL,
    threshold_unit  text NOT NULL,
    scale           double precision NOT NULL DEFAULT 1,
    add_offset      double precision NOT NULL DEFAULT 0,
    note            text,
    PRIMARY KEY (variable, threshold_unit)
);

INSERT INTO threshold_unit_norm
    (variable, canon_unit, threshold_unit, scale, add_offset, note) VALUES
    -- wind speed: canonical m s**-1
    ('wind_speed_10m', 'm s**-1', 'mph',     2.2369362920544, 0, NULL),
    ('wind_speed_10m', 'm s**-1', 'kt',      1.9438444924406, 0, NULL),
    ('wind_speed_10m', 'm s**-1', 'knots',   1.9438444924406, 0, 'spelling alias'),
    ('wind_speed_10m', 'm s**-1', 'km/h',    3.6,             0, NULL),
    ('wind_speed_10m', 'm s**-1', 'm/s',     1,               0, 'spelling alias'),
    ('wind_speed_10m', 'm s**-1', 'm s**-1', 1,               0, NULL),
    ('wind_gust_10m',  'm s**-1', 'mph',     2.2369362920544, 0, NULL),
    ('wind_gust_10m',  'm s**-1', 'kt',      1.9438444924406, 0, NULL),
    ('wind_gust_10m',  'm s**-1', 'knots',   1.9438444924406, 0, 'spelling alias'),
    ('wind_gust_10m',  'm s**-1', 'km/h',    3.6,             0, NULL),
    ('wind_gust_10m',  'm s**-1', 'm/s',     1,               0, 'spelling alias'),
    ('wind_gust_10m',  'm s**-1', 'm s**-1', 1,               0, NULL),

    -- temperature: canonical K. F = K*1.8 - 459.67.
    ('temperature_2m', 'K', 'degF',  1.8, -459.67, NULL),
    ('temperature_2m', 'K', 'F',     1.8, -459.67, 'spelling alias'),
    ('temperature_2m', 'K', 'degC',  1,   -273.15, NULL),
    ('temperature_2m', 'K', 'C',     1,   -273.15, 'spelling alias'),
    ('temperature_2m', 'K', 'K',     1,    0,      NULL),
    ('dewpoint_2m',    'K', 'degF',  1.8, -459.67, NULL),
    ('dewpoint_2m',    'K', 'degC',  1,   -273.15, NULL),
    ('dewpoint_2m',    'K', 'K',     1,    0,      NULL),

    -- fractions already in percent
    ('relative_humidity_2m', '%', '%',       1, 0, NULL),
    ('relative_humidity_2m', '%', 'percent', 1, 0, 'spelling alias'),
    ('cloud_cover',          '%', '%',       1, 0, NULL),
    ('cloud_cover',          '%', 'percent', 1, 0, 'spelling alias'),

    -- depth: canonical mm
    ('total_precipitation', 'mm', 'in', 0.0393700787401575, 0, NULL),
    ('total_precipitation', 'mm', 'mm', 1,                  0, NULL),

    -- length: canonical m
    ('visibility', 'm', 'mi', 0.000621371192237334, 0, NULL),
    ('visibility', 'm', 'km', 0.001,                0, NULL),
    ('visibility', 'm', 'm',  1,                    0, NULL),

    -- pressure: canonical Pa
    ('mslp', 'Pa', 'hPa', 0.01,       0, NULL),
    ('mslp', 'Pa', 'mb',  0.01,       0, 'spelling alias'),
    ('mslp', 'Pa', 'inHg', 0.000295299830714, 0, NULL),
    ('mslp', 'Pa', 'Pa',  1,          0, NULL),

    -- carried so a configured CAPE threshold is not silently skipped, even
    -- though nothing verifies cape and no selector serves it
    ('cape', 'J kg**-1', 'J/kg',      1, 0, 'spelling alias'),
    ('cape', 'J kg**-1', 'J kg**-1',  1, 0, NULL)
ON CONFLICT (variable, threshold_unit) DO UPDATE
   SET canon_unit = excluded.canon_unit, scale = excluded.scale,
       add_offset = excluded.add_offset, note = excluded.note;

COMMIT;

-- A configured threshold whose units cannot be reconciled with the canonical
-- unit of its variable. Every row here is an operational limit that the
-- decision engine will refuse to evaluate, so it must not be allowed to sit
-- unnoticed: a threshold that is never evaluated is indistinguishable, in the
-- delivered GO, from one that was evaluated and passed.
CREATE OR REPLACE VIEW unmapped_threshold_units AS
SELECT t.id, t.customer_id, t.location_id, t.operation_name,
       t.variable, t.units AS threshold_unit,
       CASE WHEN n.variable IS NULL AND b.variable IS NULL
                 THEN 'variable is not canonical in this system'
            WHEN n.variable IS NULL
                 THEN 'no conversion from ' || b.canon_unit || ' to ' || coalesce(t.units, '(null)')
       END AS reason
FROM operational_thresholds t
LEFT JOIN threshold_unit_norm n
       ON n.variable = t.variable AND n.threshold_unit = t.units
LEFT JOIN lattice_variable_bounds b
       ON b.variable = t.variable
WHERE n.variable IS NULL;
