#!/usr/bin/env bash
# Rebuild every number in docs/hindcast/SCORECARD.md from public sources.
# Steps are resumable: raw downloads and monthly forecast extracts are skipped if present.
set -euo pipefail
cd "$(dirname "$0")/../.."
PY=${PY:-.venv-hindcast/bin/python}
mountpoint -q /mnt/nas/weather-data || { echo "WARNING: NAS not mounted; refusing to write large files locally" >&2; exit 1; }
$PY -m pytest -q tests/hindcast                           # line-rating V&V (IEEE 738 example) + parsers
scripts/hindcast/select_sites_iterate.sh                  # D-2 sites + observations (+QC)
for m in HRRR GFS GEFS_MEAN IFS_ENS_CTRL AIFS; do         # D-3 forecast extracts
  $PY scripts/hindcast/fetch_forecasts.py "$m"
done
$PY scripts/hindcast/build_pairs.py                       # D-3 decision-time pairs
HINDCAST_REGISTERED=1 $PY scripts/hindcast/score_hindcast.py  # HD1 on the originally registered inputs
$PY scripts/hindcast/score_hindcast.py                    # D-4 / D-5 scores and hypotheses (amendment 4)
$PY scripts/hindcast/make_scorecard.py                    # D-5 SCORECARD.md + figures
