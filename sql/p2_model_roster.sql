-- P2-2: the model roster, and the expected-case set built from sites x roster.
--
-- One row per model. The roster is the authority for what a model SHOULD
-- provide; delivery is measured against it. That direction matters: scoring a
-- model against its own delivery is circular and always returns 100%.
--
-- Two parallel sets of columns, deliberately:
--   published_*  what the model publishes (the fair-comparison denominator)
--   collected_*  what this system currently fetches (today's state)
-- The gap between them is under-collection, and P2-4 must show it rather than
-- hide it. Scoring against collected_* would make every model look complete.

CREATE TABLE IF NOT EXISTS model_roster (
    model_name          text PRIMARY KEY,
    family              text NOT NULL,          -- GFS, ECMWF, CMC, ... for grouping
    collector           text,                   -- module that fetches it; NULL = not fetched
    source              text NOT NULL
        CHECK (source IN ('NOMADS', 'NODD_AWS', 'ECMWF_OPEN_DATA',
                          'OPEN_METEO', 'HYCOM_NCSS', 'OTHER')),

    -- Coverage domain. No PostGIS here, so a bbox is the primary test and an
    -- optional polygon refines it. A site outside the domain is out_of_domain,
    -- never missing.
    domain_kind         text NOT NULL CHECK (domain_kind IN ('global', 'bbox', 'polygon')),
    lat_min             double precision,
    lat_max             double precision,
    lon_min             double precision,
    lon_max             double precision,
    domain_polygon      jsonb,                  -- [[lon,lat], ...] closed ring
    domain_note         text,

    native_res_km       double precision,
    native_res_deg      double precision,

    -- What the model publishes.
    published_cycles    int[],                  -- UTC hours
    published_leads     jsonb,                  -- [{"from":0,"to":120,"step":1}, ...]
    published_vars      text[],                 -- canonical variable names
    spec_source         text NOT NULL
        CHECK (spec_source IN ('vendor_doc', 'observed', 'assumed')),
    spec_checked_at     timestamptz,

    -- What we actually fetch, measured from delivery.
    collected_cycles    int[],
    collected_leads     int[],
    collected_vars      text[],
    collected_sites     int,
    collected_at        timestamptz,

    -- How to get the exact init time, and whether we trust the one on the rows.
    init_time_method    text NOT NULL,
    init_time_exact     boolean NOT NULL DEFAULT false,

    -- Can it be fetched again from a public archive, and from where.
    archive_available   boolean NOT NULL DEFAULT false,
    archive_location    text,
    archive_note        text,

    selectable          boolean NOT NULL DEFAULT true,  -- false for spread/diagnostic fields
    status              text NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'degraded', 'retired', 'never_delivered')),
    status_note         text,

    active_from         date,
    active_to           date,
    notes               text
);

COMMENT ON TABLE model_roster IS
  'P2-2. One row per model. published_* is the expected-case denominator; '
  'collected_* is today''s delivery. The difference is under-collection.';

CREATE INDEX IF NOT EXISTS model_roster_family_idx ON model_roster (family);
CREATE INDEX IF NOT EXISTS model_roster_status_idx ON model_roster (status);

-- ---------------------------------------------------------------------------
-- Domain test
-- ---------------------------------------------------------------------------

-- Ray casting on a closed ring of [lon,lat] pairs. Only called when
-- domain_kind = 'polygon', and only after the bbox test has already passed.
CREATE OR REPLACE FUNCTION point_in_ring(ring jsonb, plat double precision,
                                         plon double precision)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
    n int;
    i int;
    j int;
    xi double precision; yi double precision;
    xj double precision; yj double precision;
    inside boolean := false;
BEGIN
    IF ring IS NULL THEN RETURN true; END IF;
    n := jsonb_array_length(ring);
    IF n < 3 THEN RETURN true; END IF;
    j := n - 1;
    FOR i IN 0 .. n - 1 LOOP
        xi := (ring -> i ->> 0)::double precision;
        yi := (ring -> i ->> 1)::double precision;
        xj := (ring -> j ->> 0)::double precision;
        yj := (ring -> j ->> 1)::double precision;
        IF ((yi > plat) <> (yj > plat))
           AND (plon < (xj - xi) * (plat - yi) / NULLIF(yj - yi, 0) + xi) THEN
            inside := NOT inside;
        END IF;
        j := i;
    END LOOP;
    RETURN inside;
END;
$$;

CREATE OR REPLACE FUNCTION site_in_domain(p_model text, plat double precision,
                                         plon double precision)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT CASE
        WHEN r.domain_kind = 'global' THEN true
        WHEN plat IS NULL OR plon IS NULL THEN false
        WHEN plat < r.lat_min OR plat > r.lat_max
          OR plon < r.lon_min OR plon > r.lon_max THEN false
        WHEN r.domain_kind = 'polygon' THEN point_in_ring(r.domain_polygon, plat, plon)
        ELSE true
    END
    FROM model_roster r WHERE r.model_name = p_model;
$$;

-- ---------------------------------------------------------------------------
-- Lead schedule expansion
-- ---------------------------------------------------------------------------

-- Expand [{"from":0,"to":120,"step":1},{"from":123,"to":240,"step":3}] into
-- the lead hours themselves. Segments may overlap; DISTINCT settles it.
CREATE OR REPLACE FUNCTION expand_leads(sched jsonb)
RETURNS SETOF int LANGUAGE sql IMMUTABLE AS $$
    SELECT DISTINCT g
    FROM jsonb_array_elements(coalesce(sched, '[]'::jsonb)) AS seg,
         generate_series((seg ->> 'from')::int,
                         (seg ->> 'to')::int,
                         greatest((seg ->> 'step')::int, 1)) AS g
    ORDER BY 1;
$$;

CREATE OR REPLACE VIEW model_published_leads AS
    SELECT r.model_name, l.lead_time_hours
    FROM model_roster r,
         LATERAL expand_leads(r.published_leads) AS l(lead_time_hours);

-- ---------------------------------------------------------------------------
-- Expected cases: sites x roster
-- ---------------------------------------------------------------------------
ALTER TABLE model_roster
    ADD COLUMN IF NOT EXISTS applies_to_platforms text[];

-- A denominator is only trustworthy when it came from the vendor. Scoring a
-- model against its own delivery returns 100% by construction, so P2-4 must not
-- publish completeness for a model whose spec was merely observed. This makes
-- that condition a column rather than a convention.
CREATE OR REPLACE VIEW model_denominator_trust AS
    SELECT model_name,
           spec_source,
           (spec_source = 'vendor_doc') AS denominator_trusted,
           CASE WHEN spec_source = 'vendor_doc' THEN NULL
                ELSE 'spec is ' || spec_source
                     || '; completeness against it is circular until P2-3 pins the vendor schedule'
           END AS caveat
    FROM model_roster;

-- Rebuilt to honour applies_to_platforms. Dropped first: CREATE OR REPLACE cannot
-- add a column in the middle of a view's column list.
DROP VIEW IF EXISTS expected_case_shape;
DROP VIEW IF EXISTS expected_case_template;
CREATE VIEW expected_case_template AS
    SELECT s.site_id,
           r.model_name,
           v.variable,
           c.cycle_hour,
           l.lead_time_hours,
           CASE
             WHEN r.applies_to_platforms IS NOT NULL
                  AND NOT (s.platform = ANY (r.applies_to_platforms))
               THEN 'out_of_domain'
             WHEN NOT site_in_domain(r.model_name, s.lat, s.lon)
               THEN 'out_of_domain'
             ELSE 'expected'
           END AS case_status
    FROM sites s
    CROSS JOIN model_roster r
    CROSS JOIN LATERAL unnest(r.published_vars)   AS v(variable)
    CROSS JOIN LATERAL unnest(r.published_cycles) AS c(cycle_hour)
    CROSS JOIN LATERAL expand_leads(r.published_leads) AS l(lead_time_hours)
    WHERE s.active_to IS NULL
      AND r.status <> 'retired'
      AND r.selectable;

DROP VIEW IF EXISTS expected_case_shape;
CREATE VIEW expected_case_shape AS
    SELECT r.model_name,
           r.status,
           r.selectable,
           r.spec_source,
           (r.spec_source = 'vendor_doc') AS denominator_trusted,
           cardinality(r.published_cycles) AS cycles,
           (SELECT count(*) FROM expand_leads(r.published_leads)) AS leads,
           cardinality(r.published_vars) AS vars,
           count(*) FILTER (WHERE t.case_status = 'expected')      AS sites_expected,
           count(*) FILTER (WHERE t.case_status = 'out_of_domain') AS sites_out_of_domain,
           CASE WHEN r.selectable AND r.status <> 'retired' THEN
               cardinality(r.published_cycles)
                 * (SELECT count(*) FROM expand_leads(r.published_leads))
                 * cardinality(r.published_vars)
                 * count(*) FILTER (WHERE t.case_status = 'expected')
           ELSE 0 END AS cases_per_day
    FROM model_roster r
    CROSS JOIN LATERAL (
        SELECT CASE
                 WHEN r.applies_to_platforms IS NOT NULL
                      AND NOT (s.platform = ANY (r.applies_to_platforms))
                   THEN 'out_of_domain'
                 WHEN NOT site_in_domain(r.model_name, s.lat, s.lon)
                   THEN 'out_of_domain'
                 ELSE 'expected'
               END AS case_status
        FROM sites s WHERE s.active_to IS NULL
    ) t
    GROUP BY r.model_name, r.status, r.selectable, r.spec_source,
             r.published_cycles, r.published_leads, r.published_vars;



-- The template, without init times: one row per
-- (site, model, variable, cycle, lead), each marked expected or out_of_domain.
-- A model outside its domain is NEVER recorded as missing.
-- ever wanted for a bounded window.
CREATE OR REPLACE FUNCTION expected_cases(p_from timestamptz, p_to timestamptz)
RETURNS TABLE (site_id text, model_name text, variable text,
               init_time timestamptz, lead_time_hours int,
               valid_time timestamptz, case_status text)
LANGUAGE sql STABLE AS $$
    SELECT t.site_id, t.model_name, t.variable,
           d.day + make_interval(hours => t.cycle_hour) AS init_time,
           t.lead_time_hours,
           d.day + make_interval(hours => t.cycle_hour + t.lead_time_hours) AS valid_time,
           t.case_status
    FROM expected_case_template t
    CROSS JOIN generate_series(date_trunc('day', p_from),
                               date_trunc('day', p_to), interval '1 day') AS d(day)
    WHERE d.day + make_interval(hours => t.cycle_hour) >= p_from
      AND d.day + make_interval(hours => t.cycle_hour) <  p_to;
$$;

-- A cheap shape summary, so the denominator can be sanity-checked without
-- materialising the cross product.
-- ---------------------------------------------------------------------------
-- Additions
-- ---------------------------------------------------------------------------

-- Some models only ever apply to part of the registry: WW3 and HYCOM are ocean
-- models and a METAR site inland is not a gap in them. NULL means all platforms.
-- ---------------------------------------------------------------------------
-- P2-3 findings: upstream run metadata
-- ---------------------------------------------------------------------------
-- Open-Meteo publishes per-model run metadata at
-- /data/<slug>/static/meta.json: last_run_initialisation_time (the exact run),
-- last_run_availability_time, update_interval_seconds and
-- temporal_resolution_seconds. The collector's claim that "Open-Meteo doesn't
-- expose exact init_time" is wrong, and this is what replaces init_time = now.
--
-- native_step_hours is the finding that matters for fair comparison: several of
-- these models are published 3- or 6-hourly and Open-Meteo interpolates them to
-- hourly. Stored as hourly, JMA_GSM looks like 168 lead hours a run when only
-- about 28 are model output. Interpolated values also carry less variance than
-- the model's own, which flatters error metrics.
ALTER TABLE model_roster
    ADD COLUMN IF NOT EXISTS om_slug text,
    ADD COLUMN IF NOT EXISTS native_step_hours numeric,
    ADD COLUMN IF NOT EXISTS run_lag_hours numeric,
    ADD COLUMN IF NOT EXISTS run_meta_checked_at timestamptz;

COMMENT ON COLUMN model_roster.native_step_hours IS
  'Publication step of the model itself. Where this exceeds 1 and the rows are '
  'hourly, the intervening values are interpolated upstream, not forecast.';

-- Native cases against stored cases, per model. A completeness or win-rate
-- figure computed over stored hourly rows counts interpolation as forecast.
CREATE OR REPLACE VIEW model_native_share AS
    SELECT model_name,
           native_step_hours,
           cardinality(collected_leads) AS stored_leads,
           CASE WHEN native_step_hours IS NULL THEN NULL
                ELSE round(100.0 / native_step_hours, 1) END AS pct_native,
           run_lag_hours
    FROM model_roster
    WHERE collected_leads IS NOT NULL;

-- ---------------------------------------------------------------------------
-- P2-4 performance: evaluate domain membership once per (site, model)
-- ---------------------------------------------------------------------------
-- expected_case_template put the domain test in its target list, so
-- site_in_domain() -- a ray-casting polygon test in SQL -- was evaluated once
-- per EXPANDED row: site x model x variable x cycle x lead. For one day that
-- is ~9.8M calls where 80 sites x 21 models needs 1,680. Measured: a 6-hour
-- coverage window did not finish in 10 minutes, CPU-bound with no I/O wait.
--
-- A materialised view, not a plain one. Inlining a plain view lets the planner
-- lift the CASE back into the outer target list and re-evaluate it per output
-- row, which is the behaviour being fixed; materialising it makes "once per
-- (site, model)" a property of the storage rather than a hope about the plan.
--
-- It must be refreshed whenever sites or model_roster change.
-- scripts/seed_model_roster.py does so after it writes.
DROP MATERIALIZED VIEW IF EXISTS site_model_domain CASCADE;
CREATE MATERIALIZED VIEW site_model_domain AS
    SELECT s.site_id,
           s.platform,
           r.model_name,
           CASE
             WHEN r.applies_to_platforms IS NOT NULL
                  AND NOT (s.platform = ANY (r.applies_to_platforms))
               THEN 'out_of_domain'
             WHEN NOT site_in_domain(r.model_name, s.lat, s.lon)
               THEN 'out_of_domain'
             ELSE 'expected'
           END AS case_status
    FROM sites s
    CROSS JOIN model_roster r
    WHERE s.active_to IS NULL
      AND r.status <> 'retired'
      AND r.selectable;

CREATE UNIQUE INDEX IF NOT EXISTS site_model_domain_pk
    ON site_model_domain (model_name, site_id);

-- Rebuilt on top of the materialised membership. Same columns, same order, so
-- expected_cases() and every reader are unchanged.
DROP VIEW IF EXISTS expected_case_template CASCADE;
CREATE VIEW expected_case_template AS
    SELECT d.site_id,
           d.model_name,
           v.variable,
           c.cycle_hour,
           l.lead_time_hours,
           d.case_status
    FROM site_model_domain d
    JOIN model_roster r USING (model_name)
    CROSS JOIN LATERAL unnest(r.published_vars) AS v(variable)
    CROSS JOIN LATERAL unnest(r.published_cycles) AS c(cycle_hour)
    CROSS JOIN LATERAL expand_leads(r.published_leads) AS l(lead_time_hours);

CREATE OR REPLACE FUNCTION expected_cases(p_from timestamptz, p_to timestamptz)
RETURNS TABLE (site_id text, model_name text, variable text,
               init_time timestamptz, lead_time_hours int,
               valid_time timestamptz, case_status text)
LANGUAGE sql STABLE AS $$
    SELECT t.site_id, t.model_name, t.variable,
           d.day + make_interval(hours => t.cycle_hour) AS init_time,
           t.lead_time_hours,
           d.day + make_interval(hours => t.cycle_hour + t.lead_time_hours) AS valid_time,
           t.case_status
    FROM expected_case_template t
    CROSS JOIN generate_series(date_trunc('day', p_from),
                               date_trunc('day', p_to), interval '1 day') AS d(day)
    WHERE d.day + make_interval(hours => t.cycle_hour) >= p_from
      AND d.day + make_interval(hours => t.cycle_hour) <  p_to;
$$;
