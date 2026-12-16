# Feature store snapshots

A snapshot is a frozen, physical copy of the feature store. Consumers read a
**named snapshot**, never the live tables.

That rule exists because of a specific incident: on 2026-12-14 the wind feature
store was rebuilt in the middle of an export. `build_feature_store.py --build`
DELETEs a variable and re-INSERTs it, so a reader spanning that window sees a
table missing rows it had a moment ago — and **a reader cannot tell that from a
table that never had them**. The live tables are rebuilt nightly at 02:25.

A snapshot in use is never rewritten. Rebuilds go to the live tables and to the
next snapshot.

---

## Current snapshot: `S-2026-12-16`

| | |
|---|---|
| Cut | 2026-12-16 18:56 UTC, after a completed 08:45 run |
| Layout | `public_prefix` — **not** a schema (see below) |
| Health at cut | 0 failures / 51 checks |
| Trim | **none** — full tables, no date restriction |
| Code | `67d2610` |

**Read these four tables:**

```
public.snap_2026_12_16__training_cases             42,590,941 rows
public.snap_2026_12_16__training_candidates       137,697,652 rows
public.snap_2026_12_16__lattice_model_rolling         652,078 rows
public.snap_2026_12_16__lattice_model_error_stats   3,533,984 rows
```

Selector pickles for this snapshot: `models/snapshots/S-2026-12-16/` (9 files,
each with a sha256 in the release manifest).

Full manifest, including per-model provenance and the health report:
`releases/S-2026-12-16.json`.

### Why a table prefix and not a schema

The intended layout is a schema (`snap_2026_12_16.training_cases`). The
application role lacks `CREATE` on the database, so the snapshot fell back to
prefixed tables in `public`. The manifest's `layout`, `table_prefix` and
`read_from` fields always state which layout was used — **trust those, not the
naming convention**. To get the schema layout for future cuts, a superuser runs:

```sql
GRANT CREATE ON DATABASE weather_dev TO weather_user;
```

### Indexes

`CREATE TABLE AS` copies rows, not indexes. The nine indexes present on the
source tables were replicated onto this snapshot after the copy and the tables
were `ANALYZE`d. If you find a query doing a sequential scan over 137 M rows,
check `pg_indexes` before assuming the snapshot is at fault — and do not add
your own, because a consumer indexing a frozen artefact has modified it.

---

## What this snapshot does and does not support

**Supports:** evaluation against the held-out period (targets after the
2026-09-01 training holdout), skill decomposition, and any figure computed over
the feature store as it stood on 2026-12-16.

**Does not support:**

- **Prospective claims.** `selector_pick_log` is *not* in the snapshot. The
  distinction between a pick committed before its valid hour and one replayed
  afterwards lives in that table, and conflating the two is the single error
  this project most guards against. Prospective evidence begins
  **2026-12-16 18:17:48 UTC**, the first row written by the stage-9 driver.
- **Band figures.** Band coverage is calibrated only for `wind_speed_10m` at
  leads 24–48 h, and only as a multi-day average. See `docs/P1_7_RESULTS.md`.
- **Anything derived from `training_cases` before 2026-12-15.** The feature
  store was stale for nine days up to 2026-12-15 (`best_model` was never
  resolved on a schedule). This snapshot is cut from the rebuilt store, but
  figures computed from an *earlier* export of these tables are not comparable
  with figures computed from this one.

## Retention

The newest **2** snapshots are kept; older ones are dropped Sundays at 23:30
(`scripts/prune_snapshots.py`). Each costs ~27 GB frozen. A pruned snapshot's
manifest is kept and marked `pruned_at` — the record of what a past figure was
computed on outlives the bytes.
