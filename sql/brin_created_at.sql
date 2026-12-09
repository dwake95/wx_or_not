-- BRIN index on model_forecasts.created_at.  2026-12-08.
--
-- retain_station_forecasts.py windows on created_at, and nothing indexed it.
-- EXPLAIN on a 90-minute window showed a parallel seq scan of
-- model_forecasts_w202650 -- 74 GB, 274.6 M rows -- discarding 31.7 M rows per
-- worker to find ~3,500. The hourly cron has been paying that scan every hour,
-- and it is what killed the 40-hour catch-up run after the coordinate drift:
-- seven windows, a full scan each, against a 5-minute statement timeout.
--
-- BRIN rather than btree. created_at is written in physical order by the
-- collectors, so the correlation is near perfect, which is the case BRIN is
-- built for: a few MB of per-block ranges instead of several GB of tuple
-- pointers, and negligible write amplification on a table taking ~78.7 M
-- rows/day. A btree here would cost more to maintain than the scan it saves.
--
-- CONCURRENTLY because the collectors write to the live partition continuously
-- and a plain CREATE INDEX takes a lock that would stall them. It cannot run
-- inside a transaction block, so this file must not be wrapped in BEGIN/COMMIT.
--
-- statement_timeout = 0 is required, not a convenience. A CREATE INDEX
-- CONCURRENTLY that hits the timeout does not roll back: it leaves an INVALID
-- index behind that occupies space and that the planner silently ignores, so
-- the build appears to have produced an index while changing no plan at all.
-- That is exactly what happened on the first attempt here -- 2 MB of dead
-- weight on w202650 with indisvalid = f -- which is why the DROP below is not
-- defensive boilerplate.
SET statement_timeout = 0;

DROP INDEX IF EXISTS mf_w202650_created_brin;

CREATE INDEX CONCURRENTLY IF NOT EXISTS mf_w202650_created_brin
    ON model_forecasts_w202650 USING brin (created_at) WITH (pages_per_range = 64);

CREATE INDEX CONCURRENTLY IF NOT EXISTS mf_w202649_created_brin
    ON model_forecasts_w202649 USING brin (created_at) WITH (pages_per_range = 64);
