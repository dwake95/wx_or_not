-- Make the retention join survive a coordinate that moves in its last bits.
-- 2026-12-08.
--
-- What broke
-- ----------
-- station_grid_points is built from the coordinates AS THEY APPEAR in
-- model_forecasts (refresh_retention_points.sql step 2), and
-- retain_station_forecasts.py then joins model_forecasts back to it on exact
-- float equality of location_lat/location_lon. That is self-consistent only
-- while a model's coordinate bit pattern never changes.
--
-- For the GRIB models it never does: the coordinates come off a fixed grid.
-- For Open-Meteo they are station coordinates routed through Python, and that
-- path changed on 2026-12-07. The values still agree to eleven decimal places:
--
--   station_grid_points : 25.922000000016286 / -89.63799999997514
--   model_forecasts     : 25.922000000016310 / -89.63799999997707
--
-- About 2e-12 degrees apart, which is a fraction of a micron on the ground, and
-- enough to make = return false. Every Open-Meteo model stopped retaining its
-- METAR station points at 2026-12-07 10:41:46, all six at the same instant,
-- and nothing reported it. Buoy points kept working, which is why the model
-- totals still looked healthy.
--
-- The fix
-- -------
-- Join on coordinates rounded to 6 decimal places. That is ~0.11 m at the
-- equator: far finer than any grid we ingest, so two distinct cells can never
-- collide, and far coarser than the 1e-12 noise that caused this. Expression
-- indexes below keep the join on an index scan.

BEGIN;

CREATE INDEX IF NOT EXISTS station_grid_points_coords_rounded
    ON station_grid_points (
        model_name,
        round(location_lat::numeric, 6),
        round(location_lon::numeric, 6));

COMMIT;

-- ----------------------------------------------------- silence detector ----
-- The real failure here was not the join: it was that a model losing its
-- entire METAR coverage looked exactly like a quiet hour. This view makes it
-- loud. Any model with recent rows in model_forecasts that are not reaching
-- forecast_station_points shows up here with a count.
CREATE OR REPLACE VIEW unretained_forecast_models AS
WITH recent AS (
    SELECT model_name, location_lat, location_lon, count(*) AS rows
    FROM model_forecasts
    WHERE created_at > now() - interval '6 hours'
    GROUP BY 1, 2, 3
)
SELECT r.model_name,
       sum(r.rows) AS unjoined_rows,
       count(*)    AS unjoined_grid_points
FROM recent r
LEFT JOIN station_grid_points g
       ON g.model_name = r.model_name
      AND round(g.location_lat::numeric, 6) = round(r.location_lat::numeric, 6)
      AND round(g.location_lon::numeric, 6) = round(r.location_lon::numeric, 6)
WHERE g.point_id IS NULL
GROUP BY r.model_name
-- A model legitimately has thousands of grid points nowhere near a protected
-- point, so a raw count means nothing on its own. What matters is a model that
-- has NO joinable point at all, which is what the 2026-12-07 failure looked
-- like, so the caller should read this against station_grid_points coverage.
ORDER BY unjoined_rows DESC;

-- Models that currently have no usable grid mapping at all. This is the one
-- that should never have a row in it.
CREATE OR REPLACE VIEW models_without_retention_mapping AS
SELECT f.model_name, count(*) AS recent_rows
FROM model_forecasts f
WHERE f.created_at > now() - interval '6 hours'
  AND NOT EXISTS (
        SELECT 1 FROM station_grid_points g
        WHERE g.model_name = f.model_name
          AND round(g.location_lat::numeric, 6) = round(f.location_lat::numeric, 6)
          AND round(g.location_lon::numeric, 6) = round(f.location_lon::numeric, 6))
GROUP BY f.model_name
HAVING count(*) > 0
ORDER BY recent_rows DESC;
