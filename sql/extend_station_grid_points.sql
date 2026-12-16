-- Open the second gate on coverage.
--
-- retain_station_forecasts.py lifts model_forecasts -> forecast_station_points
-- only where (model_name, lat, lon) matches a station_grid_points row within
-- 1e-6. So a collector fetching more stations changes nothing until the grid
-- points exist. That is why GFS_SEAMLESS sat at 27 pct of station-hours with
-- only 17 grid points against GFS's 64.
--
-- Every model here is fetched by the Open-Meteo family of collectors, which
-- request a POINT forecast at the station coordinate and store that requested
-- coordinate. So the correct grid points are exactly the ones OM_ECMWF_IFS
-- already has -- same collector, same coordinate source, same stations.
-- Copying them guarantees coordinate agreement, which is the thing that
-- actually breaks: the coordinates differ between sources by up to 0.34
-- degrees, and a 1e-6 join does not forgive that.
INSERT INTO station_grid_points
    (model_name, point_id, location_lat, location_lon, distance_km, refreshed_at)
SELECT t.model_name, g.point_id, g.location_lat, g.location_lon,
       g.distance_km, now()
FROM station_grid_points g
CROSS JOIN (VALUES ('GFS_SEAMLESS'), ('DWD_ICON_SEAMLESS'), ('OM_ECMWF_AIFS'))
     AS t(model_name)
WHERE g.model_name = 'OM_ECMWF_IFS'
ON CONFLICT (model_name, point_id) DO NOTHING;

-- The INSERT above used ON CONFLICT DO NOTHING, which KEPT the stale
-- coordinates on the 17 point_ids GFS_SEAMLESS and DWD_ICON_SEAMLESS already
-- had. Those came from the old hardcoded station dict and disagree with what
-- the collector now requests -- by up to 0.34 degrees, and some were simply
-- wrong (KHOU carried KIAH's latitude, 38 km away, which is why 4 of the 17
-- were already being dropped by the 25 km distance filter).
--
-- Align them to OM_ECMWF_IFS, the same collector and coordinate source. Older
-- model_forecasts rows at the stale coordinates will no longer lift; they were
-- lifted when they were current, and silently dropping 17 stations going
-- forward is the worse failure.
UPDATE station_grid_points a
   SET location_lat = b.location_lat,
       location_lon = b.location_lon,
       distance_km  = b.distance_km,
       refreshed_at = now()
  FROM station_grid_points b
 WHERE b.model_name = 'OM_ECMWF_IFS'
   AND b.point_id = a.point_id
   AND a.model_name IN ('GFS_SEAMLESS','DWD_ICON_SEAMLESS','OM_ECMWF_AIFS')
   AND (abs(a.location_lat - b.location_lat) > 1e-6
     OR abs(a.location_lon - b.location_lon) > 1e-6);
