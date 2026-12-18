#!/bin/bash
# Step 4 of the hindcast time fix: rebuild every table derived from
# lattice_cases / lattice_scores, after the timestamps were corrected in place
# by scripts/fix_hindcast_time_shift.py.
#
# The seven derived tables, and who builds them:
#   build_error_stats.py   -> lattice_model_station_daily
#                             lattice_model_error_stats
#                             marginal_thresholds
#   build_feature_store.py -> lattice_model_daily
#                             lattice_model_rolling
#                             training_candidates
#                             training_cases
#
# Full rebuilds, not --obs-days/--catch-up increments: the shift reached the
# whole 2024-04-01 .. 2026-12-01 hindcast span, so every month is suspect.
#
# Each stage takes the same flock the nightly cron takes, so a cron run that
# overlaps is skipped rather than interleaved. Stages run in order; the script
# stops at the first failure so a half-built table is never handed to the next
# stage.
#
# Usage: rebuild_after_time_fix.sh [first-stage]
# Stages are numbered 1..5 and the argument skips the ones already done, so a
# failure in stage 3 does not cost the four hours stages 1 and 2 took. Skipping
# is only safe because the stages are strictly ordered: stage 3 reads what
# stage 2 wrote and nothing earlier is rewritten by anything later.
set -euo pipefail

REPO=/home/dwake/projects/weather-model-selector
PY=$REPO/venv/bin/python3
LOG=$REPO/logs/rebuild_after_time_fix.log

cd "$REPO"

FIRST_STAGE=${1:-1}
STAGE=0

run() {
    local name=$1 lock=$2; shift 2
    STAGE=$((STAGE + 1))
    if [ "$STAGE" -lt "$FIRST_STAGE" ]; then
        echo "=== [$(date -u +%FT%TZ)] skipped (stage $STAGE, starting at $FIRST_STAGE): $name ===" >>"$LOG"
        return 0
    fi
    echo "=== [$(date -u +%FT%TZ)] stage $STAGE: $name ===" >>"$LOG"
    if ! flock -w 3600 "$lock" nice -n 10 "$@" >>"$LOG" 2>&1; then
        echo "=== [$(date -u +%FT%TZ)] FAILED: stage $STAGE: $name ===" >>"$LOG"
        echo "=== resume with: scripts/rebuild_after_time_fix.sh $STAGE ===" >>"$LOG"
        exit 1
    fi
    echo "=== [$(date -u +%FT%TZ)] ok: stage $STAGE: $name ===" >>"$LOG"
}

echo "=== [$(date -u +%FT%TZ)] rebuild starting at stage ${FIRST_STAGE} ===" >>"$LOG"

run "error stats (station daily + bias/sigma + marginal thresholds)" \
    /tmp/wx-build_error_stats.lock \
    "$PY" scripts/build_error_stats.py --station-daily --stats --marginal-threshold

run "feature store: lattice_model_daily + lattice_model_rolling" \
    /tmp/wx-feature_store.lock \
    "$PY" scripts/build_feature_store.py --daily --rolling

run "feature store: training_cases + training_candidates (all variables)" \
    /tmp/wx-feature_store.lock \
    "$PY" scripts/build_feature_store.py --build all

run "report: error stats" /tmp/wx-build_error_stats.lock \
    "$PY" scripts/build_error_stats.py --report
run "report: feature store" /tmp/wx-feature_store.lock \
    "$PY" scripts/build_feature_store.py --report

echo "=== [$(date -u +%FT%TZ)] rebuild done ===" >>"$LOG"
