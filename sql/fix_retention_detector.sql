-- Replace the two detector views with one that is actually actionable.
-- 2026-12-08.
--
-- The first attempt counted model_forecasts rows that do not join to
-- station_grid_points, which flags every gridded model: HRRR legitimately has
-- ~19.8 M recent rows at grid points nowhere near a protected point, and that
-- is the normal, healthy state. A detector that fires on healthy input is
-- noise, and noise is what let the real failure hide.
--
-- The question that matters is not "are rows unjoined" but "has this model
-- stopped reaching the station table while still producing forecasts", and
-- separately "does any protected point now have no mapping for this model".

DROP VIEW IF EXISTS unretained_forecast_models;
DROP VIEW IF EXISTS models_without_retention_mapping;

-- One row per model that is actively collecting but whose freshest retained
-- station row is older than its freshest raw forecast by more than a margin.
-- This is the shape the 2026-12-07 Open-Meteo failure had.
CREATE OR REPLACE VIEW retention_lag AS
WITH raw AS (
    SELECT model_name, max(created_at) AS last_raw
    FROM model_forecasts
    WHERE created_at > now() - interval '7 days'
    GROUP BY model_name
), kept AS (
    SELECT model_name,
           max(retained_at) AS last_kept,
           max(retained_at) FILTER (WHERE point_id LIKE 'K%')    AS last_metar,
           max(retained_at) FILTER (WHERE point_id LIKE 'BUOY%') AS last_buoy
    FROM forecast_station_points
    GROUP BY model_name
)
SELECT r.model_name,
       r.last_raw,
       k.last_kept,
       k.last_metar,
       k.last_buoy,
       r.last_raw - coalesce(k.last_kept, 'epoch'::timestamptz) AS kept_lag,
       -- The tell. A model retaining buoys but not METAR points is not having
       -- a quiet hour: it has lost the half of its coverage that carries the
       -- richest truth, which is exactly what went unnoticed for a day.
       (k.last_metar IS NULL
        OR (k.last_buoy IS NOT NULL
            AND k.last_buoy - k.last_metar > interval '6 hours')) AS metar_stalled
FROM raw r
LEFT JOIN kept k USING (model_name)
ORDER BY metar_stalled DESC, kept_lag DESC;

-- The alarm: should be empty. Anything here is collecting and not landing.
CREATE OR REPLACE VIEW retention_alarm AS
SELECT model_name, last_raw, last_kept, last_metar, last_buoy, kept_lag
FROM retention_lag
WHERE metar_stalled OR kept_lag > interval '6 hours';
