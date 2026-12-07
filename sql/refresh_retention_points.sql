-- Refresh the protected-point registry and its per-model grid mapping.
-- Re-runnable: adding a station or a customer site and re-running is the
-- supported way to extend retention coverage.
BEGIN;

-- ------------------------------------------------- 1. protected points -----
INSERT INTO retention_points (point_id, kind, station_id, lat, lon, label)
SELECT s.station_id, 'station', s.station_id, s.lat, s.lon,
       coalesce(s.obs_type, '') || coalesce(' / ' || s.region, '')
FROM lattice_stations s
ON CONFLICT (point_id) DO UPDATE
   SET lat = excluded.lat, lon = excluded.lon, label = excluded.label;

INSERT INTO retention_points (point_id, kind, station_id, lat, lon, label)
SELECT 'CUST_' || c.id, 'customer', NULL, c.lat, c.lon, c.name
FROM customer_locations c
WHERE c.active
ON CONFLICT (point_id) DO UPDATE
   SET lat = excluded.lat, lon = excluded.lon, label = excluded.label;

-- --------------------------------------- 2. distinct model grid points -----
-- Materialised because the cross join below hits it once per protected point.
CREATE TEMP TABLE grid_pts ON COMMIT DROP AS
SELECT DISTINCT model_name, location_lat, location_lon
FROM model_forecasts;

CREATE INDEX ON grid_pts (location_lat, location_lon);
ANALYZE grid_pts;

-- ------------------------------- 3. nearest grid point per (model, pt) -----
-- Equirectangular distance is accurate well under a degree, which is all the
-- 0.5 deg prefilter admits.
INSERT INTO station_grid_points
      (model_name, point_id, location_lat, location_lon, distance_km)
SELECT DISTINCT ON (g.model_name, p.point_id)
       g.model_name, p.point_id, g.location_lat, g.location_lon,
       111.195 * sqrt(
           power(g.location_lat - p.lat, 2) +
           power((g.location_lon - p.lon) * cos(radians(p.lat)), 2)
       ) AS distance_km
FROM retention_points p
JOIN grid_pts g
  ON abs(g.location_lat - p.lat) < 0.5
 AND abs(g.location_lon - p.lon) < 0.5
WHERE p.active
ORDER BY g.model_name, p.point_id,
         111.195 * sqrt(
             power(g.location_lat - p.lat, 2) +
             power((g.location_lon - p.lon) * cos(radians(p.lat)), 2)
         )
ON CONFLICT (model_name, point_id) DO UPDATE
   SET location_lat = excluded.location_lat,
       location_lon = excluded.location_lon,
       distance_km  = excluded.distance_km,
       refreshed_at = now();

COMMIT;

\echo '=== protected points ==='
SELECT kind, count(*) FROM retention_points WHERE active GROUP BY 1 ORDER BY 1;
\echo '=== grid mapping coverage per model ==='
SELECT model_name, count(*) points,
       round(min(distance_km)::numeric, 2) min_km,
       round(avg(distance_km)::numeric, 2) avg_km,
       round(max(distance_km)::numeric, 2) max_km
FROM station_grid_points GROUP BY 1 ORDER BY 1;
