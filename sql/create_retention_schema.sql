-- Station-scoped forecast retention.
--
-- Problem this solves: model_forecasts ingests ~78.7M rows/day across ~655k
-- grid points, but only ~0.6% of those rows sit at a point where an
-- observation exists. Only that 0.6% can ever be verified, and only verified
-- data trains the selector. The old purge deleted on an age timer alone
-- (init_time < now() - retention_days), so it destroyed on-station rows that
-- had never been verified while retaining off-station rows that never could be.
--
-- New shape:
--   * bulk grid data lives in model_forecasts weekly partitions and is released
--     by DROPPING partitions (instant, no vacuum debt) -- see
--     scripts/maintain_partitions.py
--   * rows at protected points are LIFTED OUT first, into
--     forecast_station_points, which no timer touches. They are released only
--     once verification has consumed them.
--
-- Sizing: ~490k rows/day at the current 66 protected points, about 35 GB/yr.

BEGIN;

-- ---------------------------------------------------------------- points ----
-- Every location whose forecasts we must not lose: observing stations today,
-- customer sites as contracts land. Populated by
-- scripts/map_station_grid_points.py from lattice_stations + customer_locations.
CREATE TABLE IF NOT EXISTS retention_points (
    point_id      text PRIMARY KEY,
    kind          text        NOT NULL CHECK (kind IN ('station', 'customer')),
    station_id    text,
    lat           double precision NOT NULL,
    lon           double precision NOT NULL,
    label         text,
    active        boolean     NOT NULL DEFAULT true,
    added_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT retention_points_lat_ck CHECK (lat BETWEEN -90 AND 90),
    CONSTRAINT retention_points_lon_ck CHECK (lon BETWEEN -180 AND 180)
);

-- Which model grid point stands in for each protected point. One row per
-- (model, point): the nearest grid cell the collector actually stores.
-- distance_km is kept so verification can weight or reject a bad match.
CREATE TABLE IF NOT EXISTS station_grid_points (
    model_name    text        NOT NULL,
    point_id      text        NOT NULL REFERENCES retention_points(point_id),
    location_lat  double precision NOT NULL,
    location_lon  double precision NOT NULL,
    distance_km   double precision NOT NULL,
    refreshed_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (model_name, point_id)
);

-- Reverse lookup used by the lift: (model, lat, lon) -> point. A single grid
-- cell can serve more than one protected point, so this is not unique on coords.
CREATE INDEX IF NOT EXISTS station_grid_points_coords
    ON station_grid_points (model_name, location_lat, location_lon);

-- ------------------------------------------------------------- retained ----
-- The durable forecast record at protected points. No age-based job deletes
-- from this table. verified_at is stamped once a lattice case covers the row;
-- only then is it a candidate for release.
CREATE TABLE IF NOT EXISTS forecast_station_points (
    model_name      text        NOT NULL,
    point_id        text        NOT NULL,
    variable        text        NOT NULL,
    init_time       timestamptz NOT NULL,
    valid_time      timestamptz NOT NULL,
    lead_time_hours integer     NOT NULL,
    value           double precision NOT NULL,
    units           text,
    distance_km     double precision,
    retained_at     timestamptz NOT NULL DEFAULT now(),
    verified_at     timestamptz,
    PRIMARY KEY (model_name, point_id, variable, init_time, valid_time)
);

-- The lattice build reads by (point, variable, valid_time); verification
-- release sweeps by verified_at IS NULL. Both get an index.
CREATE INDEX IF NOT EXISTS fsp_case_lookup
    ON forecast_station_points (point_id, variable, valid_time, lead_time_hours);
CREATE INDEX IF NOT EXISTS fsp_unverified
    ON forecast_station_points (valid_time)
    WHERE verified_at IS NULL;
CREATE INDEX IF NOT EXISTS fsp_model_init
    ON forecast_station_points (model_name, init_time);

-- --------------------------------------------------------------- audit -----
-- One row per lift run, so a gap in retention is visible after the fact
-- rather than inferred from missing data.
CREATE TABLE IF NOT EXISTS retention_runs (
    id            bigserial PRIMARY KEY,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    window_from   timestamptz,
    window_to     timestamptz,
    rows_examined bigint,
    rows_retained bigint,
    models        text[],
    ok            boolean,
    note          text
);

COMMIT;
