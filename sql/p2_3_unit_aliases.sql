-- P2-3: register the unit spellings the GFS point collector writes.
--
-- forecast_station_points_canon INNER JOINs lattice_unit_norm on
-- (variable, units_in). A (variable, units) pair with no row there is not
-- flagged -- it is silently dropped from the view, and therefore from every
-- downstream reader, the feature store and P2-4's coverage alike.
--
-- The new GFS point extractor writes GRIB's own unit strings, and four of its
-- pairs had no row. Found by P2-4 reporting GFS at 0.7 pct coverage while
-- forecast_station_points held ~108,000 GFS rows for the same window:
--
--     u_wind_10m          m/s       10,626 rows/day   dropped
--     v_wind_10m          m/s       10,626 rows/day   dropped
--     wind_direction_10m  deg       10,626 rows/day   dropped
--     total_precipitation kg/m^2    10,560 rows/day   dropped
--
-- 42,438 rows a day, invisible. Note how narrow the miss was: u_wind_10m with
-- units 'm s**-1' -- pygrib's spelling, written by the OLD grid path -- is
-- registered, and wind_speed_10m already carries an 'm/s' alias. So the new
-- collector's tidier spelling was the one with no row, for three wind fields
-- and for precipitation.
--
-- The precipitation one matters most. P2-2 recorded that GFS delivers NO
-- total_precipitation at all, which was true of the grid path. The point path
-- does deliver it -- correctly stamped at the END of its accumulation window,
-- which is the defect P2-2 found in HRRR/RAP/NBM -- and all of it was being
-- discarded here.
--
-- Aliases rather than a change to the collector, because aliases also recover
-- the rows already written. The collector's spellings are correct GRIB; it is
-- the table that was incomplete.
INSERT INTO lattice_unit_norm (variable, units_in, canon_unit, scale, add_offset, note)
VALUES
    ('u_wind_10m',          'm/s',    'm s**-1', 1,    0, 'spelling alias; GFS point extractor'),
    ('v_wind_10m',          'm/s',    'm s**-1', 1,    0, 'spelling alias; GFS point extractor'),
    ('wind_direction_10m',  'deg',    'degrees', 1,    0, 'spelling alias; GFS point extractor'),
    ('wind_gust_10m',       'm/s',    'm s**-1', 1,    0, 'spelling alias; GFS point extractor'),
    ('total_precipitation', 'kg/m^2', 'mm',      1,    0, '1 kg/m2 of water == 1 mm depth; GFS point extractor')
ON CONFLICT (variable, units_in) DO NOTHING;
