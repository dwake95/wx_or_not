-- P2-1: one site registry.
--
-- Replaces the eleven copies of REGIONS. The ten copies in the forecast
-- collectors carry only bounding boxes and disagree with src/config/regions.py
-- on pacific_nw.lon_max (-120.0 against -116.0), which is why no NOAA grid model
-- has ever reached KGEG. See docs/P2_COLLECTOR_AUDIT.md defect 1.
--
-- Coordinates are authoritative, from NWS and NDBC station metadata, never
-- averaged from observation positions: an averaged position drifts with
-- whichever reports arrived, and a site that moves 2 km silently re-points
-- every model's nearest-cell lookup.
--
-- Two deliberate departures from PHASE_P2_fair_comparison.md, both at Dean's
-- instruction: points of interest live in their own table (poi_sites) rather
-- than as platform='poi' in this one, and are excluded from snapshots by
-- default; and `aliases` is added, which the spec does not list.
--
-- Why aliases are not optional: the same airport is registered twice across our
-- populations. The DOE hindcast calls San Diego 'SAN' and Pueblo 'PUB' while the
-- core METAR list calls them 'KSAN' and 'KPUB'. Nothing ever joined them, so no
-- published figure mixed the two -- but without an alias column the registry
-- would hold each of those airports twice and claim 80 sites where it has 78.

BEGIN;

CREATE TABLE IF NOT EXISTS sites (
    site_id          text PRIMARY KEY,
    name             text NOT NULL,
    lat              double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lon              double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
    elevation_m      double precision,
    platform         text NOT NULL
                     CHECK (platform IN ('metar', 'buoy', 'asos_hindcast')),
    obs_source       text,
    site_class       text
                     CHECK (site_class IN ('open_ocean', 'coastal_buoy',
                                           'coastal_land', 'inland', 'mountain')),
    -- Set in P2-6; nullable until then, and deliberately not defaulted, so an
    -- unset domain cannot be mistaken for a decided one.
    skill_domain     text,
    groups           text[] NOT NULL DEFAULT '{}',
    aliases          text[] NOT NULL DEFAULT '{}',
    -- Provenance of lat/lon, so a coordinate can never be silently downgraded
    -- from authoritative to guessed.
    coord_source     text NOT NULL
                     CHECK (coord_source IN ('nws_api', 'ndbc_station_table',
                                             'hindcast_sites_csv', 'config')),
    coord_checked_at timestamptz,
    active_from      date NOT NULL DEFAULT CURRENT_DATE,
    active_to        date,
    CHECK (active_to IS NULL OR active_to >= active_from)
);

COMMENT ON COLUMN sites.aliases IS
    'Other ids the same physical site is known by, e.g. KSAN <-> SAN. Joins '
    'against lattice_cases.station_id must resolve through this.';
COMMENT ON COLUMN sites.coord_source IS
    'config means the coordinate is not authoritative yet and the site is '
    'pending an NWS/NDBC lookup.';

CREATE INDEX IF NOT EXISTS sites_groups   ON sites USING gin (groups);
CREATE INDEX IF NOT EXISTS sites_aliases  ON sites USING gin (aliases);
CREATE INDEX IF NOT EXISTS sites_platform ON sites (platform);

-- Points of interest: places we want a forecast for that observe nothing.
-- Separate because every completeness and skill figure must be computed over
-- verifiable sites only -- a POI in `sites` would enter the expected-case set
-- of P2-2 and be counted as permanently missing.
CREATE TABLE IF NOT EXISTS poi_sites (
    poi_id           text PRIMARY KEY,
    name             text NOT NULL,
    lat              double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lon              double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
    elevation_m      double precision,
    purpose          text,
    groups           text[] NOT NULL DEFAULT '{}',
    active_from      date NOT NULL DEFAULT CURRENT_DATE,
    active_to        date
);

COMMENT ON TABLE poi_sites IS
    'Forecast-only points, no observations. Excluded from snapshots by default '
    'and from every completeness and skill denominator.';

-- One row per (site, alias) for joining against the station ids actually
-- present in observations and lattice_cases, which use several spellings:
-- 'KSAN', 'SAN', 'BUOY_46086' and '46086' all occur.
CREATE OR REPLACE VIEW site_ids AS
    SELECT site_id, site_id AS station_id, true AS is_canonical FROM sites
    UNION ALL
    SELECT site_id, unnest(aliases), false FROM sites;

COMMIT;
