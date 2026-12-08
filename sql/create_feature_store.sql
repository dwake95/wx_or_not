-- =====================================================================
-- Stage 6: the training feature store
--
-- The selector's job is: given a forecast situation, say which member
-- model to trust. Three things in this schema exist because the naive
-- version of that is wrong.
--
-- 1. POINT-IN-TIME FEATURES. "How good has GFS been lately" is the most
--    predictive feature available, and the easiest one to leak. The
--    decision is made at valid_time - lead_time_hours, so a rolling
--    skill feature may only read verifications whose own valid_time is
--    before that instant. model_performance holds a CURRENT snapshot
--    computed over all history, so reading it while training teaches the
--    model to use next week's scores -- it looks excellent offline and
--    collapses in production. lattice_model_daily exists so a rolling
--    window can be summed as-of any past date instead.
--
-- 2. ONE ROW PER CANDIDATE, not one row per case. The member set is not
--    fixed: the lattice shows 2 competing models at some lead times and
--    5 at others, and members join and leave as collectors change. A
--    fixed-width multiclass head cannot represent that -- it would have
--    to be retrained from scratch the first time UKMO starts producing.
--    Scoring each candidate separately and taking the argmax handles a
--    changing roster natively, and a new member costs nothing.
--
-- 3. A LABEL RESOLUTION GATE. best_model is decided by comparing model
--    errors against an observation that is itself quantized: METAR wind
--    arrives in whole knots (0.514 m/s), cloud cover in 5 sky
--    categories (0.25 fraction). When two models' errors differ by less
--    than one quantization step, the observation cannot order them --
--    rounding the same truth differently can swap the winner. Measured
--    on this lattice, that is 9% of temperature cases but 52% of wind
--    speed and 69% of cloud cover. Those labels are coin flips, so they
--    are marked, not silently trained on.
-- =====================================================================

-- ---------------------------------------------------------------------
-- Model identity. The hindcast archive and the live collectors named the
-- same model differently, which splits one continuous series into two
-- short ones and starves the rolling features at the join.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS model_identity (
    model_name       VARCHAR(50) PRIMARY KEY,
    canonical_model  VARCHAR(50) NOT NULL,
    product          VARCHAR(80),
    note             TEXT
);

INSERT INTO model_identity (model_name, canonical_model, product, note) VALUES
  ('GFS',               'GFS',          'NCEP GFS deterministic',   'hindcast and live collector agree on the name'),
  ('HRRR',              'HRRR',         'NCEP HRRR deterministic',  'hindcast and live collector agree on the name'),
  ('GEFS_MEAN',         'GEFS_MEAN',    'NCEP GEFS ensemble mean',  'hindcast and live collector agree on the name'),
  ('RAP',               'RAP',          'NCEP RAP deterministic',   NULL),
  ('NBM',               'NBM',          'NWS National Blend',       'a blend of models; a competitor only by courtesy'),
  -- The one real alias. aifs-single is the only AIFS product, so the
  -- 2.5-year hindcast series and the live collector are one model.
  ('AIFS',              'ECMWF_AIFS',   'ECMWF AIFS (aifs-single)', 'hindcast name for the same product the live collector calls ECMWF_AIFS'),
  ('ECMWF_AIFS',        'ECMWF_AIFS',   'ECMWF AIFS (aifs-single)', 'live collector name'),
  -- Deliberately NOT aliased. IFS_ENS_CTRL is the ensemble control
  -- member; ECMWF_IFS is the HRES deterministic. Different resolution,
  -- different product. Merging them would fabricate 2.5 years of HRES
  -- history that we do not have.
  ('IFS_ENS_CTRL',      'IFS_ENS_CTRL', 'ECMWF ENS control member', 'hindcast only; NOT the same product as ECMWF_IFS (HRES)'),
  ('ECMWF_IFS',         'ECMWF_IFS',    'ECMWF HRES deterministic', 'live only, from 2026-12-06; has no hindcast history'),
  ('CMC_GDPS',          'CMC_GDPS',     'ECCC GDPS',                NULL),
  ('CMC_HRDPS',         'CMC_HRDPS',    'ECCC HRDPS regional',      NULL),
  ('DWD_ICON_GLOBAL',   'DWD_ICON_GLOBAL', 'DWD ICON global',       NULL),
  ('JMA_GSM',           'JMA_GSM',      'JMA GSM',                  NULL),
  ('MF_ARPEGE_WORLD',   'MF_ARPEGE_WORLD', 'Meteo-France ARPEGE',   NULL),
  ('UKMO_GLOBAL',       'UKMO_GLOBAL',  'UKMO global 10 km',        NULL),
  ('OM_ECMWF_IFS',      'OM_ECMWF_IFS', 'ECMWF IFS via Open-Meteo', 'duplicates ECMWF_IFS through a second path; keep separate until resolved'),
  ('DWD_ICON_SEAMLESS', 'DWD_ICON_SEAMLESS', 'Open-Meteo ICON blend', 'stitched across lead ranges; has no single init time'),
  ('GFS_SEAMLESS',      'GFS_SEAMLESS', 'Open-Meteo GFS blend',     'stitched across lead ranges; has no single init time')
ON CONFLICT (model_name) DO UPDATE
  SET canonical_model = EXCLUDED.canonical_model,
      product         = EXCLUDED.product,
      note            = EXCLUDED.note;

-- ---------------------------------------------------------------------
-- Observation resolution. Measured from the distinct observed values in
-- lattice_cases, not taken from documentation: the smallest nonzero gap
-- between adjacent distinct values of the truth.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS obs_resolution (
    canon_variable VARCHAR(40) PRIMARY KEY,
    obs_step       DOUBLE PRECISION NOT NULL,
    unit           VARCHAR(16) NOT NULL,
    measured_on    DATE NOT NULL DEFAULT CURRENT_DATE,
    note           TEXT
);

INSERT INTO obs_resolution (canon_variable, obs_step, unit, note) VALUES
  ('temperature_2m',       0.1111,  'K',     'median adjacent gap 0.1111 K = 0.2 F; 567 distinct values over a 76 K range'),
  ('dewpoint_2m',          0.1111,  'K',     'same encoding as temperature'),
  ('relative_humidity_2m', 1.0,     'percent','stored to 0.01% but derived from T and Td, each resolved to ~0.11 K; 1% is the honest floor'),
  ('wind_speed_10m',       0.51444, 'm s**-1','exactly 1 knot: 59 distinct values, median gap 0.51444'),
  ('wind_gust_10m',        0.51444, 'm s**-1','exactly 1 knot: 64 distinct values, uniform gap 0.51444'),
  ('cloud_cover',          0.25,    'fraction','only 5 distinct observed values: METAR sky categories, step 0.25'),
  ('mslp',                 10.0,    'Pa',    'reported to 0.1 hPa'),
  ('wind_direction_10m',   10.0,    'degrees','reported to the nearest 10 degrees'),
  ('visibility',           402.335, 'm',     'reported in statute mile fractions; 7 distinct values observed')
ON CONFLICT (canon_variable) DO UPDATE
  SET obs_step = EXCLUDED.obs_step, unit = EXCLUDED.unit, note = EXCLUDED.note,
      measured_on = CURRENT_DATE;

-- ---------------------------------------------------------------------
-- Lead buckets. Rolling skill is pooled over a bucket because per-hour
-- skill at lead 287 is too thin to estimate, and skill varies smoothly
-- with lead anyway. Bucket edges follow forecast regimes, not round
-- numbers: the first day is where the convective-scale models matter.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION lead_bucket(lead_hours INTEGER)
RETURNS SMALLINT LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT CASE
    WHEN lead_hours <   6 THEN 1
    WHEN lead_hours <  12 THEN 2
    WHEN lead_hours <  24 THEN 3
    WHEN lead_hours <  48 THEN 4
    WHEN lead_hours <  96 THEN 5
    WHEN lead_hours < 168 THEN 6
    WHEN lead_hours < 240 THEN 7
    ELSE 8
  END::SMALLINT
$$;

-- ---------------------------------------------------------------------
-- The point-in-time substrate. One row per model/variable/lead
-- bucket/day of OBSERVED time. A rolling window as of any instant is a
-- sum over obs_date strictly before that instant's date -- which is why
-- sums are stored rather than means: they are additive across days.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lattice_model_daily (
    canonical_model VARCHAR(50)      NOT NULL,
    canon_variable  VARCHAR(40)      NOT NULL,
    lead_bucket     SMALLINT         NOT NULL,
    obs_date        DATE             NOT NULL,
    n               BIGINT           NOT NULL,
    sum_abs_error   DOUBLE PRECISION NOT NULL,
    sum_sq_error    DOUBLE PRECISION NOT NULL,
    sum_error       DOUBLE PRECISION NOT NULL,
    built_at        TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    PRIMARY KEY (canonical_model, canon_variable, lead_bucket, obs_date)
);

CREATE INDEX IF NOT EXISTS lmd_lookup
    ON lattice_model_daily (canon_variable, lead_bucket, obs_date);

-- ---------------------------------------------------------------------
-- One row per forecast situation. Carries the label and every feature
-- that belongs to the situation rather than to a candidate.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS training_cases (
    case_id         BIGINT PRIMARY KEY,
    station_id      VARCHAR(20)      NOT NULL,
    canon_variable  VARCHAR(40)      NOT NULL,
    valid_time      TIMESTAMPTZ      NOT NULL,
    lead_time_hours INTEGER          NOT NULL,
    lead_bucket     SMALLINT         NOT NULL,
    -- When the decision has to be made. Every feature must be knowable
    -- at this instant; nothing downstream may read past it.
    decision_time   TIMESTAMPTZ      NOT NULL,
    observed_value  DOUBLE PRECISION,
    n_models        INTEGER          NOT NULL,

    -- Situation features, all available at decision_time.
    fcst_mean       DOUBLE PRECISION,
    fcst_sd         DOUBLE PRECISION,   -- inter-model spread: the headline
    fcst_range      DOUBLE PRECISION,   -- disagreement, outlier-sensitive
    month           SMALLINT         NOT NULL,
    doy             SMALLINT         NOT NULL,
    hour_utc        SMALLINT         NOT NULL,
    season          VARCHAR(8)       NOT NULL,
    lat             DOUBLE PRECISION,
    lon             DOUBLE PRECISION,
    region          VARCHAR(20),

    -- Label.
    best_model      VARCHAR(50)      NOT NULL,
    margin          DOUBLE PRECISION,
    -- FALSE when margin < obs_step: the observation cannot order the top
    -- two models, so the label is a coin flip. Kept, not deleted, so the
    -- cost of the gate stays measurable.
    label_resolved  BOOLEAN          NOT NULL,
    source          VARCHAR(16)      NOT NULL,
    built_at        TIMESTAMPTZ      NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS tc_var_time   ON training_cases (canon_variable, valid_time);
CREATE INDEX IF NOT EXISTS tc_resolved   ON training_cases (canon_variable, label_resolved, valid_time);
CREATE INDEX IF NOT EXISTS tc_lead       ON training_cases (canon_variable, lead_bucket);

-- ---------------------------------------------------------------------
-- One row per candidate model per case. is_best is the target; the
-- learner scores candidates and the selector takes the argmax, so the
-- member roster can change without retraining from scratch.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS training_candidates (
    case_id         BIGINT           NOT NULL,
    canonical_model VARCHAR(50)      NOT NULL,
    forecast_value  DOUBLE PRECISION NOT NULL,
    init_time       TIMESTAMPTZ,
    -- This candidate against the consensus of its peers.
    dev_from_mean   DOUBLE PRECISION,
    z_in_case       DOUBLE PRECISION,
    distance_km     DOUBLE PRECISION,

    -- Point-in-time rolling skill: computed from lattice_model_daily over
    -- obs_date < date(decision_time), same variable and lead bucket.
    mae_7d          DOUBLE PRECISION,
    mae_30d         DOUBLE PRECISION,
    bias_7d         DOUBLE PRECISION,
    n_7d            BIGINT,
    n_30d           BIGINT,
    -- rank_7d is not stored: it is a within-case ordering of mae_7d, which a
    -- window function derives at read time. Materialising it cost a 21 M-row
    -- UPDATE per variable and bought nothing.

    is_best         BOOLEAN          NOT NULL,
    PRIMARY KEY (case_id, canonical_model)
);

CREATE INDEX IF NOT EXISTS tcand_model ON training_candidates (canonical_model);

-- ---------------------------------------------------------------------
-- What a trainer should actually read. Honours the exclusion list and
-- the resolution gate in one place so no caller has to remember either.
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW training_set AS
SELECT c.*, d.canonical_model, d.forecast_value, d.dev_from_mean, d.z_in_case,
       d.mae_7d, d.mae_30d, d.bias_7d, d.n_7d, d.n_30d, d.is_best,
       rank() OVER (PARTITION BY c.case_id ORDER BY d.mae_7d NULLS LAST) AS rank_7d
FROM training_cases c
JOIN training_candidates d USING (case_id)
WHERE c.label_resolved
  AND NOT EXISTS (
        SELECT 1 FROM lattice_exclusions x
        WHERE x.model_name = d.canonical_model
          AND (x.canon_variable IS NULL OR x.canon_variable = c.canon_variable)
  );

COMMENT ON VIEW training_set IS
  'Leakage-free training rows: resolved labels only, exclusions applied. '
  'Hold out by valid_time, never at random -- rows from one case share a label.';
