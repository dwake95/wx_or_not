#!/bin/bash
# Run HRRR verification one day at a time to avoid overwhelming the DB.
# Designed to run nightly via cron — processes one day per invocation,
# picks up where it left off, then exits so the next night gets the next day.

PYTHON=/home/dwake/projects/weather-model-selector/venv/bin/python3
SCRIPT=/home/dwake/projects/weather-model-selector/scripts/run_verification.py
LOG=/home/dwake/projects/weather-model-selector/logs/verification_backfill.log
STATE=/home/dwake/projects/weather-model-selector/logs/hrrr_backfill_state.txt

# Don't run if already running
if pgrep -f "run_verification.*HRRR" > /dev/null; then
    echo "$(date): HRRR verification already running, skipping" >> $LOG
    exit 0
fi

# Determine the next day to process
if [ -f "$STATE" ]; then
    NEXT_DATE=$(cat $STATE)
else
    # Start from the earliest HRRR forecast date
    NEXT_DATE=$(PGPASSWORD='weather_dev_2024!' psql -U weather_user -d weather_dev -h localhost -t -c \
        "SELECT MIN(valid_time)::date FROM model_forecasts WHERE model_name='HRRR'" 2>/dev/null | tr -d ' ')
    if [ -z "$NEXT_DATE" ] || [ "$NEXT_DATE" = "" ]; then
        echo "$(date): No HRRR forecasts found in database" >> $LOG
        exit 0
    fi
fi

# Calculate end date (next day)
END_DATE=$(date -d "$NEXT_DATE + 1 day" +%Y-%m-%d)

# Check if we've caught up to today (nothing left to backfill)
TODAY=$(date -u +%Y-%m-%d)
if [[ "$NEXT_DATE" > "$TODAY" ]] || [[ "$NEXT_DATE" == "$TODAY" ]]; then
    echo "$(date): HRRR backfill complete — caught up to today ($TODAY)" >> $LOG
    rm -f $STATE
    exit 0
fi

echo "$(date): Processing HRRR verification for $NEXT_DATE" >> $LOG
$PYTHON $SCRIPT --model HRRR --start-date "$NEXT_DATE" --end-date "$END_DATE" >> $LOG 2>&1
EXIT_CODE=$?

if [ $EXIT_CODE -eq 0 ]; then
    # Save next day to process
    echo "$END_DATE" > $STATE
    echo "$(date): Completed $NEXT_DATE, next: $END_DATE" >> $LOG
else
    echo "$(date): FAILED processing $NEXT_DATE (exit code $EXIT_CODE), will retry" >> $LOG
fi
