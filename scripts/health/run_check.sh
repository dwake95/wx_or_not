#!/usr/bin/env bash
# Wrapper for the stage-9 health check.
#
# Two problems this exists to fix, both found on 2026-12-22 when a run died at
# its timeout and reported nothing at all:
#
#   * loguru buffers when stdout is not a tty, so a run killed by `timeout`
#     flushed NOTHING. An empty log reads exactly like a healthy quiet run,
#     which is the worst possible failure mode for a health check.
#     PYTHONUNBUFFERED fixes the buffering.
#
#   * `timeout 900 python ... >> log` recorded no exit status, so a timeout was
#     indistinguishable from a clean pass. The exit code is now logged, and 124
#     (timeout's own code) is called out by name.
#
# The timeout is 1500s rather than 900s because a legitimate full run on a
# loaded database has been observed past 900s. The point of a timeout here is
# to stop a wedged run from overlapping the next hour, not to cap a slow one.

set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export PYTHONUNBUFFERED=1

start=$(date +%s)
timeout 1500 "$ROOT/venv/bin/python3" "$ROOT/scripts/health/check_pipeline.py"
rc=$?
elapsed=$(( $(date +%s) - start ))

if [ "$rc" -eq 124 ]; then
    echo "HEALTH CHECK TIMED OUT after ${elapsed}s -- no verdict was produced." \
         "This is not a pass. Partial output above is all there is."
elif [ "$rc" -ne 0 ]; then
    echo "health check exited $rc after ${elapsed}s"
else
    echo "health check ok after ${elapsed}s"
fi
exit "$rc"
