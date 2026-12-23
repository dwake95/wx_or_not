-- Corrections to model_roster.status_note, which seed_model_roster.py does not
-- rewrite: the notes are hand-written findings from the P2-0 and P2-2 audits,
-- and overwriting them on every reseed would lose them. That also means a note
-- can outlive the finding it records, which is what these three fix.
--
-- A stale note is not cosmetic. The roster is what P2-4 scores against and what
-- SELECTOR_CLAIMS cites, so a note claiming a model's run time is underived
-- when it has since been resolved understates what the comparison can support.

BEGIN;

-- CMC_GDPS: the note was written when only the abandoned `cmc_gem_gdps`
-- directory was known, whose last run is 2026-05-26. The live slug is
-- `cmc_gem_gdps_15km`; its run time is now published and exact, and the
-- dataset is stored hourly rather than 3-hourly as the earlier note implied.
UPDATE model_roster SET status_note =
  'Run time resolved from the live slug cmc_gem_gdps_15km (the cmc_gem_gdps '
  'directory is abandoned, last run 2026-05-26, and answers 200 OK with a '
  'frozen time). Runs every 12 h at 00/12 UTC, available +5.9 h, stored '
  'hourly. Values are genuine and distinct from the other models -- checked '
  'pairwise, 1.8% identical to OM_ECMWF_IFS, which is rounding coincidence.'
WHERE model_name = 'CMC_GDPS';

-- GEFS_SPREAD: it does deliver, via the grid-lift path into
-- forecast_station_points (217,088 rows since 2026-12-07, six variables). The
-- earlier "never delivered" reading came from forecast_station_points_canon,
-- which INNER JOINs lattice_unit_norm and silently dropped every row whose
-- (variable, units) pair was unregistered. sql/p2_3_unit_aliases.sql fixed
-- that. selectable stays false for the reason that has not changed: a spread
-- is an uncertainty field, not a forecast, and cannot be ranked against one.
UPDATE model_roster SET status = 'active', status_note =
  'An uncertainty field, not a forecast, so selectable = false regardless of '
  'delivery -- it belongs in the feature set, never in the candidate set. '
  'Delivers via grid lift into forecast_station_points. The earlier '
  '"never delivered" reading was an artefact of the canon view dropping '
  'unregistered (variable, units) pairs, fixed in p2_3_unit_aliases.sql.'
WHERE model_name = 'GEFS_SPREAD';

-- GFS: the grid path is still the 6-lead slice the note describes, but the new
-- point path is not, and the note read as though the whole model were.
UPDATE model_roster SET status_note =
  'Two paths with different coverage. The point path '
  '(gfs_points_collector.py) fetches all 209 published leads to 384 h and 15 '
  'variables including total_precipitation. The grid path '
  '(gfs_collector.py:113, FORECAST_HOURS) still fetches 6 lead hours to 72 h '
  'and no total_precipitation; the always-GFS baseline rests on that slice '
  'until the backfill moves it onto the point path.'
WHERE model_name = 'GFS';

COMMIT;
