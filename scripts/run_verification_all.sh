#!/bin/bash
# Run verification for ALL models in the database
# Skips any model already running verification to avoid conflicts

PYTHON=/home/dwake/projects/weather-model-selector/venv/bin/python3
SCRIPT=/home/dwake/projects/weather-model-selector/scripts/run_verification.py
LOG=/home/dwake/projects/weather-model-selector/logs/verification_cron.log
HOURS_BACK=${1:-12}

# Don't run if another verification is already running
if pgrep -f "run_verification.py" > /dev/null; then
    echo "$(date): Verification already running, skipping" >> $LOG
    exit 0
fi

echo "$(date): Starting verification for all models (${HOURS_BACK}hrs)" >> $LOG

# Get model names from the registry, not from model_forecasts.
# SELECT DISTINCT model_name over model_forecasts is a full scan of a
# multi-billion-row table; it stopped completing around 2026-08-20 and has
# silently blocked all verification since. model_retention_policy is the
# authoritative registry and answers instantly.
MODELS=$($PYTHON -c "
import sys
sys.path.insert(0, '/home/dwake/projects/weather-model-selector')
from src.utils.database import get_db_connection
with get_db_connection() as conn:
    cur = conn.cursor()
    cur.execute('SELECT model_name FROM model_retention_policy '
                'WHERE active ORDER BY model_name')
    print(' '.join(r[0] for r in cur.fetchall()))
" 2>/dev/null)

if [ -z "$MODELS" ]; then
    echo "$(date): No models found in DB" >> $LOG
    exit 1
fi

echo "$(date): Models to verify: $MODELS" >> $LOG

# PART 1: Station observation verification for all models
echo "$(date): ===== STATION OBSERVATION VERIFICATION =====" >> $LOG

for MODEL in $MODELS; do
    # Skip ocean/wave models that don't have matching obs variables yet
    if [[ "$MODEL" == "HYCOM" || "$MODEL" == "WW3" ]]; then
        echo "$(date): Skipping $MODEL (wave/ocean - limited obs matching)" >> $LOG
        continue
    fi

    echo "$(date): Verifying $MODEL against station obs..." >> $LOG
    $PYTHON $SCRIPT --model $MODEL --hours-back $HOURS_BACK >> $LOG 2>&1
    echo "$(date): $MODEL station obs verification done" >> $LOG

    # Brief pause between models to avoid DB hammering
    sleep 5
done

# PART 2: Cross-model analysis verification
echo "$(date): ===== MODEL-ANALYSIS VERIFICATION =====" >> $LOG

# GFS forecast vs HRRR analysis (HRRR = high-res truth for CONUS)
if echo "$MODELS" | grep -q "GFS" && echo "$MODELS" | grep -q "HRRR"; then
    echo "$(date): Verifying GFS vs HRRR analysis..." >> $LOG
    $PYTHON $SCRIPT --model GFS --analysis-model HRRR --hours-back $HOURS_BACK >> $LOG 2>&1
    sleep 5
fi

# GFS forecast vs ECMWF_IFS analysis (independent global model)
if echo "$MODELS" | grep -q "GFS" && echo "$MODELS" | grep -q "ECMWF_IFS"; then
    echo "$(date): Verifying GFS vs ECMWF_IFS analysis..." >> $LOG
    $PYTHON $SCRIPT --model GFS --analysis-model ECMWF_IFS --hours-back $HOURS_BACK >> $LOG 2>&1
    sleep 5
fi

# NAM forecast vs HRRR analysis
if echo "$MODELS" | grep -q "NAM" && echo "$MODELS" | grep -q "HRRR"; then
    echo "$(date): Verifying NAM vs HRRR analysis..." >> $LOG
    $PYTHON $SCRIPT --model NAM --analysis-model HRRR --hours-back $HOURS_BACK >> $LOG 2>&1
    sleep 5
fi

# ECMWF_IFS forecast vs GFS analysis
if echo "$MODELS" | grep -q "ECMWF_IFS" && echo "$MODELS" | grep -q "GFS"; then
    echo "$(date): Verifying ECMWF_IFS vs GFS analysis..." >> $LOG
    $PYTHON $SCRIPT --model ECMWF_IFS --analysis-model GFS --hours-back $HOURS_BACK >> $LOG 2>&1
    sleep 5
fi

# All AI models vs GFS analysis
for AI_MODEL in GraphCast Pangu FourCastNet; do
    if echo "$MODELS" | grep -q "$AI_MODEL" && echo "$MODELS" | grep -q "GFS"; then
        echo "$(date): Verifying $AI_MODEL vs GFS analysis..." >> $LOG
        $PYTHON $SCRIPT --model $AI_MODEL --analysis-model GFS --hours-back $HOURS_BACK >> $LOG 2>&1
        sleep 5
    fi
done

# All AI models vs HRRR analysis (for CONUS coverage)
for AI_MODEL in GraphCast Pangu FourCastNet; do
    if echo "$MODELS" | grep -q "$AI_MODEL" && echo "$MODELS" | grep -q "HRRR"; then
        echo "$(date): Verifying $AI_MODEL vs HRRR analysis..." >> $LOG
        $PYTHON $SCRIPT --model $AI_MODEL --analysis-model HRRR --hours-back $HOURS_BACK >> $LOG 2>&1
        sleep 5
    fi
done

echo "$(date): All model verification complete (station obs + analysis)" >> $LOG
