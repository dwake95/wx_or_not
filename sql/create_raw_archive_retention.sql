-- Full-grid retention for models that cannot be re-acquired.
--
-- The point-backfill story holds for NOAA models: HRRR is on AWS Open Data
-- back to at least 2016 with .idx sidecars, so any point can be extracted
-- retroactively and there is no reason to hoard its grid. It does NOT hold for
-- ECMWF: open data is a rolling window of days with no free deep archive. Once
-- a partition carrying ECMWF rows is dropped, that grid is gone for good.
--
-- That matters because AIFS wins four of six variables on fair head-to-head
-- MAE, and because a future customer site (a sensor we do not know about yet)
-- can only be backfilled from data we still hold.
--
-- The cost is small enough that the decision is easy: ECMWF_IFS and
-- ECMWF_AIFS together are ~478k rows/day over 5,313 grid points, about
-- 33 GB/yr for the complete grid -- against HRRR's 34.9M rows/day, which is
-- fully recoverable and therefore not worth a byte of long-term storage.

BEGIN;

-- Idempotency key for the raw lift. Deliberately the natural key, not id:
-- after a partition drop a re-collected forecast would arrive with a fresh id
-- and duplicate under an id-based key.
CREATE UNIQUE INDEX IF NOT EXISTS mfa_natural_key
    ON model_forecasts_archive
       (model_name, init_time, valid_time, location_lat, location_lon, variable);

-- Read path: "what did model M predict for this spot?", which is how a new
-- customer point gets backfilled.
CREATE INDEX IF NOT EXISTS mfa_point_lookup
    ON model_forecasts_archive (location_lat, location_lon, valid_time);

-- Flag the irreplaceable models. HYCOM is already archive_raw (it is an ocean
-- analysis -- the record of what happened, not a forecast).
UPDATE model_retention_policy
   SET archive_raw = true,
       notes = trim(both ' ;' from coalesce(notes, '') ||
               '; full grid retained: ECMWF open data is a rolling window, no deep archive'),
       updated_at = now()
 WHERE model_name IN ('ECMWF_IFS', 'ECMWF_AIFS');

COMMIT;

\echo '=== models whose full grid is retained ==='
SELECT model_name, archive_raw, is_analysis, retention_days, notes
FROM model_retention_policy WHERE archive_raw ORDER BY model_name;
