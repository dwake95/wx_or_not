#!/bin/bash
# Helper script to set up cron jobs for automated data collection
# GFS and NAM models run at 00Z, 06Z, 12Z, 18Z
# We should collect data ~4 hours after each cycle to ensure availability

PROJECT_DIR="/home/dwake/projects/weather-model-selector"

echo "========================================="
echo "Weather Data Collection - Cron Setup"
echo "========================================="
echo ""
echo "GFS and NAM models run at 00Z, 06Z, 12Z, and 18Z UTC."
echo "Data is typically available 3-4 hours after cycle time."
echo ""
echo "Recommended cron schedule (runs at 04, 10, 16, 22 UTC):"
echo ""
echo "# Weather data collection - GFS and NAM (every 6 hours)"
echo "0 4,10,16,22 * * * $PROJECT_DIR/scripts/automated_collection.sh"
echo ""
echo "========================================="
echo "Climate indices collection (monthly)"
echo "========================================="
echo ""
echo "# Climate indices (ENSO, PDO, MJO) - 1st of each month at 06:00 UTC"
echo "0 6 1 * * cd $PROJECT_DIR && $PROJECT_DIR/venv/bin/python -m src.collectors.climate_indices_collector"
echo ""
echo "========================================="
echo "Optional: Data lifecycle management"
echo "========================================="
echo ""
echo "# Daily cleanup and backup (runs at 02:00 UTC)"
echo "0 2 * * * $PROJECT_DIR/scripts/data_lifecycle_manager.py --cleanup-only"
echo ""
echo "# Weekly backup to cloud (runs Sunday at 03:00 UTC)"
echo "0 3 * * 0 $PROJECT_DIR/scripts/data_lifecycle_manager.py --backup-only"
echo ""
echo "========================================="
echo "To add these to your crontab:"
echo "========================================="
echo ""
echo "1. Edit your crontab:"
echo "   crontab -e"
echo ""
echo "2. Add the lines above"
echo ""
echo "3. Save and exit"
echo ""
echo "4. Verify with:"
echo "   crontab -l"
echo ""
echo "========================================="
echo "Current crontab:"
echo "========================================="
crontab -l 2>/dev/null || echo "No crontab currently set"
echo ""
echo "========================================="
echo "Would you like to add the collection job now? (y/n)"
read -r response

if [ "$response" = "y" ]; then
    # Backup current crontab
    crontab -l > /tmp/crontab.backup 2>/dev/null || touch /tmp/crontab.backup

    # Add new entry
    (crontab -l 2>/dev/null; echo "# Weather data collection - GFS and NAM (every 6 hours)"; echo "0 4,10,16,22 * * * $PROJECT_DIR/scripts/automated_collection.sh") | crontab -

    echo "✓ Cron job added successfully!"
    echo ""
    echo "New crontab:"
    crontab -l
else
    echo "Skipped. You can manually add the cron entries later."
fi
