#!/bin/bash
# Optimized cron setup for weather model collection.
# Strategy:
#   - HRRR: every 2 hours, collect 2 regions per run (rotates through 5 regions)
#   - GFS:  every 6 hours (GFS only updates 4x/day)
#   - NAM:  every 6 hours (NAM only updates 4x/day)
#   - Lifecycle cleanup: daily at 03:00 UTC with --cleanup-only
#   - Lifecycle full:    weekly Sunday at 04:00 UTC (cleanup + backup)
#   - All jobs run under `nice -n 10` to stay non-intrusive

set -euo pipefail

PROJECT_DIR="/home/dwake/projects/weather-model-selector"
PYTHON="python3"
LOGDIR="${PROJECT_DIR}/logs"

echo "========================================="
echo " Weather Model Selector - Optimized Cron"
echo "========================================="
echo ""
echo "The following cron jobs will be installed:"
echo ""

# Build cron entries
HRRR_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/src/collectors/hrrr_collector.py --max-regions 2 --delay-between-regions 60 >> ${LOGDIR}/hrrr_cron.log 2>&1"
GFS_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/src/collectors/gfs_collector.py --region all --delay-between-regions 60 >> ${LOGDIR}/gfs_cron.log 2>&1"
NAM_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/src/collectors/nam_collector.py --region all --delay-between-regions 60 >> ${LOGDIR}/nam_cron.log 2>&1"
LIFECYCLE_DAILY_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/scripts/data_lifecycle_manager.py --cleanup-only >> ${LOGDIR}/lifecycle_cron.log 2>&1"
LIFECYCLE_WEEKLY_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/scripts/data_lifecycle_manager.py >> ${LOGDIR}/lifecycle_weekly_cron.log 2>&1"
HEALTH_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/scripts/db_health_check.py >> ${LOGDIR}/db_health.log 2>&1"
WW3_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/src/collectors/ww3_collector.py --region all --delay-between-regions 60 >> ${LOGDIR}/ww3_cron.log 2>&1"
HYCOM_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/src/collectors/hycom_collector.py --region all --delay-between-regions 30 >> ${LOGDIR}/hycom_cron.log 2>&1"
ARCHIVE_CMD="nice -n 10 ${PYTHON} ${PROJECT_DIR}/scripts/archive_verified_forecasts.py >> ${LOGDIR}/archive_cron.log 2>&1"

# Display proposed cron table
cat <<CRON_PREVIEW
# ----- Weather Model Selector - Optimized Cron -----

# HRRR: every 2 hours, 2 regions per run, 60s delay between regions
# (rotates: run 1 → southern_ca+colorado, run 2 → great_lakes+gulf_coast, etc.)
0 */2 * * * $HRRR_CMD

# GFS: every 6 hours (offsets +4h from cycle to ensure data availability)
0 4,10,16,22 * * * $GFS_CMD

# NAM: every 6 hours (same offsets as GFS)
30 4,10,16,22 * * * $NAM_CMD

# Lifecycle cleanup-only: daily at 03:00 UTC
0 3 * * * $LIFECYCLE_DAILY_CMD

# Lifecycle full run (cleanup + backup): Sunday at 04:00 UTC
0 4 * * 0 $LIFECYCLE_WEEKLY_CMD

# WW3 wave model: every 6 hours (30min after GFS to avoid overlap)
30 */6 * * * $WW3_CMD

# HYCOM ocean model: daily at 08:00 UTC
0 8 * * * $HYCOM_CMD

# Archive verified forecasts: weekly Sunday 3am (before lifecycle full run)
0 3 * * 0 $ARCHIVE_CMD

# DB health check: every 6 hours
0 1,7,13,19 * * * $HEALTH_CMD

CRON_PREVIEW

echo ""
echo "Current crontab:"
echo "-----------------------------------------"
crontab -l 2>/dev/null || echo "(empty)"
echo "-----------------------------------------"
echo ""
read -r -p "Install these cron jobs? (yes/no): " confirm
if [ "$confirm" != "yes" ]; then
    echo "Aborted. No changes made."
    exit 0
fi

# Ensure log directory exists
mkdir -p "${LOGDIR}"

# Backup current crontab
crontab -l > /tmp/crontab_backup_$(date +%Y%m%d_%H%M%S).txt 2>/dev/null || true
echo "Current crontab backed up to /tmp/crontab_backup_*.txt"

# Build new crontab (preserve existing entries, append new ones)
{
    # Keep existing non-weather entries
    crontab -l 2>/dev/null | grep -v "weather-model-selector" | grep -v "^# ----- Weather" || true

    # Append our new jobs
    cat <<CRON_JOBS
# ----- Weather Model Selector - Optimized Cron (installed $(date -u '+%Y-%m-%d %H:%M UTC')) -----

# HRRR: every 2 hours, 2 regions per run, 60s delay between regions
0 */2 * * * $HRRR_CMD

# GFS: every 6 hours
0 4,10,16,22 * * * $GFS_CMD

# NAM: every 6 hours (staggered 30min after GFS to avoid simultaneous DB load)
30 4,10,16,22 * * * $NAM_CMD

# Lifecycle cleanup-only: daily at 03:00 UTC
0 3 * * * $LIFECYCLE_DAILY_CMD

# Lifecycle full run (cleanup + backup): Sunday at 04:00 UTC
0 4 * * 0 $LIFECYCLE_WEEKLY_CMD

# WW3 wave model: every 6 hours (30min after GFS to avoid overlap)
30 */6 * * * $WW3_CMD

# HYCOM ocean model: daily at 08:00 UTC
0 8 * * * $HYCOM_CMD

# Archive verified forecasts: weekly Sunday 3am (before lifecycle full run)
0 3 * * 0 $ARCHIVE_CMD

# DB health check: every 6 hours
0 1,7,13,19 * * * $HEALTH_CMD

CRON_JOBS
} | crontab -

echo ""
echo "Cron jobs installed successfully!"
echo ""
echo "Verify with: crontab -l"
echo "Logs will be in: ${LOGDIR}/"
