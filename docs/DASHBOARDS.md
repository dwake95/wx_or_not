# Dashboards

| Page | For | Data |
|---|---|---|
| `dashboards/results/` | Dean. Sites view (what to tune) and System view (the nine stages) | `export_dashboard_data.py`, read only, from weather_dev |
| `dashboards/storm/` | E Source. One storm, public forecasts only, nothing internal | `build_storm_archive.py`, from public NOAA and ECMWF archives |

They are separate pages on purpose. The storm page's data file holds no internal number, so sharing it
cannot expose one.

## Status

**Nothing here is installed.** Until the export runs, the results page is filled by
`build_site_archive.py` (public forecasts against NOAA's URMA analysis) and
`dashboards/results/system_notes.json` (figures from this repo's docs, each with its date). The page
says so in a bar at the top, which goes away only when `source.kind` is `live`.

## Turning on live data (needs Dean's yes)

On the ThinkStation, from the project folder, with these files checked out:

1. Try it once by hand. It opens the database read only and writes three files to `output/dashboards/`.
   `nice -n 15 ionice -c3 venv/bin/python3 scripts/dashboard/export_dashboard_data.py`
2. Hourly refresh at :25, clear of the other jobs. Back up the crontab first.
   `crontab -l > ~/crontab.before-dashboards && (crontab -l; cat cron/dashboards.cron) | crontab -`

   Not :50. Two hourly jobs already run then, one of them `serve_live_picks.py`, and the export
   spends about four minutes waiting on the database (4 min wall, 5 s of CPU). :25 sits between
   `score_picks.py` at :20, which finishes in seconds, and `verify_live.py` at :35.
3. Serve the folder to the local network on port 8053. No password: anyone on that network can read it.
   `mkdir -p ~/.config/systemd/user && cp cron/wx-dashboards.service ~/.config/systemd/user/ && systemctl --user enable --now wx-dashboards && loginctl enable-linger`

Then open `http://<thinkstation>:8053/results.html` from any computer on the network.

To undo: `crontab ~/crontab.before-dashboards` and `systemctl --user disable --now wx-dashboards`.

No package is needed. The export uses only psycopg2 and the project's own settings.

## Rules the pages keep

- Every average shows its count, or has it on hover.
- A forecast that stops part way through a span (HRRR past 48 h) is starred and never called best.
- Our pick and our blend are prospective only: `served_by = 'live'`, one row per target and lead bucket.
- "Our pick against fixed choices" uses the same cases on both sides. Quote that table, not a
  difference between two rows of the table above it. `docs/SELECTOR_CLAIMS.md` section 4 still applies.
- Open-Meteo models before Dec 24, 2026 are left out by lead, because their lead times were wrong.
- A stage is green only if a health check under 3 hours old says so. An old report reads "Not known".

## Adding an arm (per-lead picks, a new blend)

Give it an id in `MODEL_LABELS` in `scripts/dashboard/schema.py` with kind `ours`, and add its errors in
`site_view()`. It then gets a row in every table and a line in every chart.

## Another storm

Copy a file in `dashboards/storms/`, change the window, box, runs, sites and reports, then:

    pip install eccodes
    python3 scripts/dashboard/build_storm_archive.py dashboards/storms/NEW.json storm.json
    python3 scripts/dashboard/render.py dashboards/storm/index.html storm.html data=storm.json

It takes about ten seconds. The page's headline and the "What a planner could use" text were written
for December 20 and need rewriting for each storm.

The March Dash app (`src/dashboard/verification_dashboard.py`) reads `verification_scores`, which the
lattice replaced on Dec 7, 2026. It is left as it was.
