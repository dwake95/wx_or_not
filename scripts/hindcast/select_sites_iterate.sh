#!/usr/bin/env bash
# D-2: alternate site selection and observation completeness until the site list is stable.
set -euo pipefail
cd "$(dirname "$0")/../.."
PY=${PY:-.venv-hindcast/bin/python}
for i in 1 2 3 4 5 6; do
  before=$(md5sum data/hindcast/sites.csv 2>/dev/null | cut -d' ' -f1 || true)
  $PY scripts/hindcast/select_sites.py > /dev/null
  $PY scripts/hindcast/fetch_obs.py
  after_sel=$($PY scripts/hindcast/select_sites.py > /dev/null; md5sum data/hindcast/sites.csv | cut -d' ' -f1)
  echo "iteration $i: sites $before -> $after_sel"
  [ "$before" = "$after_sel" ] && { echo "stable"; exit 0; }
done
echo "not stable after 6 iterations" >&2; exit 1
