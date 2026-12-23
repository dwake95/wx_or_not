# P2-1: the site registry, and the end of the ten bounding boxes

Status: the registry is the source of site identity and of the collectors'
region boxes as of 2026-12-22. Written against commit `a1c089e` plus the
P2-1 change described here.

## What was wrong

Ten modules each carried a literal copy of the same `REGIONS` dict:

```
src/config/regions.py          src/collectors/nbm_collector.py
src/collectors/gfs_collector_v2.py   src/collectors/gefs_collector.py
src/collectors/hrrr_collector.py     src/collectors/ecmwf_collector.py
src/collectors/rap_collector.py      src/collectors/ww3_collector.py
src/collectors/nam_collector.py      src/collectors/hycom_collector.py
                                     src/collectors/ai_models_collector.py
```

Plus `src/ml/model_recommender.py`, which held the region *names* as a literal
list used to fit a label encoder.

Two concrete costs, both found by comparing the copies rather than by reading
any one of them:

1. **`pacific_nw.lon_max` had drifted.** `config/regions.py` said `-116.0`; all
   ten collector copies said `-120.0`. Spokane sits at `-117.5`, so **KGEG and
   SFF received no NOAA model data at all** — not a gap that showed up as an
   error, because nothing was asking whether a site was inside a box.
2. **Three Gulf buoys sat outside every box in every copy.** 42001, 42002 and
   42003 are at about 25.9 N; the southern edge of `gulf_coast` was 28.0 N in
   all eleven files. They were never collected for and never reported missing.

The second is the more important one, because it is not a drift at all. Every
copy agreed. A box written by hand is a claim about which sites exist, and
nothing checked it against the sites that do.

## What replaced it

`src/config/sites.py` already read the `sites` table (the registry) for site
identity. P2-1 adds `regions_from_registry()`, which derives the boxes:

* The legacy boxes supply only **names and seed centres**. Every active site is
  assigned to the nearest seed by centroid distance, so the assignment is total
  by construction — a site cannot fall outside every box the way the Gulf buoys
  did, because there is no "outside".
* Each box is then the **tight bounding box of its members plus a 0.5 degree
  halo**, so bilinear interpolation has cells on all four sides.
* `pacific_nw.lon_max` is fixed as a side effect, not as a special case. No
  edge is written down anywhere, so none can drift again.

The five region names are unchanged, which matters: cron passes `--region all`,
the collectors log by region name, and HRRR sleeps 60 s between regions, so the
region *count* is in the run-time budget.

### What the boxes became

| region | sites | old area (deg²) | new area (deg²) | change |
|---|---:|---:|---:|---:|
| colorado | 9 | 30.0 | 19.3 | −36% |
| great_lakes | 14 | 112.0 | 65.3 | −42% |
| gulf_coast | 16 | 66.0 | 87.0 | **+32%** |
| pacific_nw | 13 | 56.0 | 47.7 | −15% |
| southern_ca | 14 | 48.0 | 28.8 | −40% |
| **total** | **66** | **312.0** | **248.2** | **−20%** |

Coverage went from 63 of 66 active sites to **66 of 66**, while total grid area
*fell* 20%. `gulf_coast` is the one box that grew, and it grew for a reason the
table makes legible: it had to reach down to the three buoys. The other four
shrank because a hand-drawn box is generous where no site is.

That direction matters while grid retention is the binding constraint. Widening
every edge by hand until Spokane was inside would have cost storage; deriving
each edge from the sites it has to hold does not.

## How it is wired

`REGIONS` is no longer a dict in each module. Each one now does:

```python
from src.config.sites import REGIONS  # noqa: F401,E402
```

`REGIONS` is a `LazyRegions` mapping — it reads the registry on first subscript,
not at import. The laziness is not an optimisation. A collector should fail
when it *runs* without a registry, not when something merely imports it:
import-time database access would break the test suite and every tool that
reads a constant out of these modules.

A module-level `__getattr__` (PEP 562) does **not** work here and was tried
first. The collectors read `REGIONS[region_id]` from inside their own module,
and a plain global lookup never reaches `__getattr__` — it raises `NameError`.
A mapping assigned to the name does work.

`src/config/sites.py` deliberately **refuses to fall back to `regions.py`** when
the table cannot be read and no snapshot is usable:

> no site registry is available: the sites table could not be read and there is
> no usable snapshot. Refusing to fall back to config/regions.py, whose bounding
> boxes are what P2-1 replaces.

A snapshot at `output/sites_snapshot.json` (gitignored) covers a brief database
outage and warns after 7 days. Falling back to the hand-drawn boxes would
reintroduce exactly the defect, silently, at the worst moment.

## What this does not fix

**A box is about what to download; a domain is about what a model can answer
for.** They are different questions. `gulf_coast` now reaches the three Gulf
buoys, but HRRR still cannot forecast at a point its own grid excludes; that is
what `site_model_domain` and the roster's domain columns decide, and P2-4 counts
such a case as `out_of_domain` rather than missing. Enlarging a box never turns
an out-of-domain site into a covered one.

**`missing_from_legacy_regions()` still reports the three buoys.** It reads
`config/regions.py`, which remains as the seed source and as the "before"
picture for P2-0. The buoys *are* inside the live boxes now; that function
answers a question about the legacy literal, not about today's coverage.
`region_box_drift()` now reports `{'source': 'registry'}` for each of the ten
rather than an empty result, so the report distinguishes "the copies agree"
from "the copies are gone".

**`model_recommender.known_regions()` replaces the literal list** but the
encoder is still fit per training run. A region added between a fit and a
predict is still an unseen category; it now fails against the registry rather
than against a list someone forgot to edit.
