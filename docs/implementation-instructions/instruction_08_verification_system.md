# Task 8: Verification System

Create `src/verification/forecast_verification.py` that matches forecasts to observations and calculates skill metrics.

## 1. Core Verification Engine

```python
class ForecastVerifier:
    """
    Main verification engine that matches forecasts to observations
    and calculates verification metrics.
    """
    
    def __init__(self, spatial_threshold_km: float = 50.0, 
                 temporal_threshold_hours: float = 1.0):
        """
        Args:
            spatial_threshold_km: Maximum distance for forecast-obs matching
            temporal_threshold_hours: Maximum time difference for matching
        """
        self.spatial_threshold_km = spatial_threshold_km
        self.temporal_threshold_hours = temporal_threshold_hours
```

## 2. Spatial Matching

```python
def find_nearest_forecast(obs_lat: float, obs_lon: float, 
                         obs_time: datetime, variable: str,
                         model_name: str) -> Optional[Dict]:
    """
    Find nearest forecast point to observation location and time.
    
    Uses haversine distance for spatial matching.
    
    Returns:
        Dictionary with forecast value, distance_km, time_diff_hours
        or None if no match within thresholds
    """
```

## 3. Verification Metrics

```python
def calculate_metrics(forecast_value: float, 
                     observed_value: float) -> Dict[str, float]:
    """
    Calculate verification metrics for a single forecast-observation pair.
    
    Returns:
        {
            'error': forecast - observed,
            'absolute_error': abs(forecast - observed),
            'squared_error': (forecast - observed) ** 2,
            'bias': forecast - observed  # same as error, kept for clarity
        }
    """
```

## 4. Bulk Verification

```python
def verify_forecasts(model_name: str, 
                    start_time: datetime,
                    end_time: datetime,
                    variable: Optional[str] = None) -> int:
    """
    Verify all forecasts for a model within a time range.
    
    Process:
    1. Query all observations in time range
    2. For each observation, find matching forecast
    3. Calculate metrics
    4. Store in verification_scores table
    
    Args:
        model_name: Model to verify (e.g., 'GFS', 'NAM')
        start_time: Start of verification period
        end_time: End of verification period
        variable: Specific variable to verify (None = all variables)
    
    Returns:
        Number of forecast-observation pairs verified
    """
```

## 5. Variable Conversion

Handle unit conversions and variable name mappings:

```python
VARIABLE_MAPPINGS = {
    'temperature_2m': {
        'model_units': 'K',
        'obs_units': 'C',
        'conversion': lambda k: k - 273.15,  # Kelvin to Celsius
        'obs_names': ['temperature', 'temp', 'air_temperature']
    },
    'wind_speed': {
        'model_units': 'm/s',
        'obs_units': 'kt',
        'conversion': lambda ms: ms * 1.94384,  # m/s to knots
        'obs_names': ['wind_speed', 'wspd']
    },
    'mslp': {
        'model_units': 'Pa',
        'obs_units': 'hPa',
        'conversion': lambda pa: pa / 100.0,  # Pa to hPa
        'obs_names': ['pressure', 'mslp', 'sea_level_pressure']
    }
}

def convert_units(value: float, variable: str, 
                 from_units: str, to_units: str) -> float:
    """Convert between units for a variable."""
```

## 6. Conditional Skill Aggregation

```python
def aggregate_skill_metrics(model_name: str,
                           lookback_days: int = 30) -> pd.DataFrame:
    """
    Aggregate verification scores into conditional skill metrics.
    
    Groups by:
    - model_name
    - variable
    - lead_time_hours
    - region (based on location)
    - time_of_day (morning/afternoon/evening/night)
    
    Calculates:
    - MAE (Mean Absolute Error)
    - RMSE (Root Mean Squared Error)
    - Bias (Mean Error)
    - Sample size
    
    Returns:
        DataFrame with aggregated metrics
    """
```

## 7. Database Operations

```python
def store_verification_result(forecast_data: Dict, 
                             obs_data: Dict,
                             metrics: Dict) -> bool:
    """
    Store verification result in database.
    
    Inserts into verification_scores table with:
    - model_name, valid_time, lead_time_hours
    - location_lat, location_lon
    - variable
    - forecast_value, observed_value
    - error, absolute_error, squared_error
    """

def get_unverified_forecasts(model_name: str,
                            hours_back: int = 24) -> List[Dict]:
    """
    Find forecasts that haven't been verified yet.
    
    Looks for forecasts where:
    - valid_time has passed
    - No matching entry in verification_scores
    """
```

## 8. Quality Control

```python
def quality_check_observation(obs_value: float, 
                             variable: str,
                             station_id: str) -> bool:
    """
    Basic QC checks for observations.
    
    Checks:
    - Value within physically reasonable range
    - Not a missing value indicator (e.g., 999.9)
    - Not a statistical outlier (if historical data exists)
    
    Returns:
        True if observation passes QC, False otherwise
    """

REASONABLE_RANGES = {
    'temperature': (-60, 60),  # Celsius
    'wind_speed': (0, 150),     # knots
    'mslp': (900, 1100),        # hPa
}
```

## 9. Haversine Distance Function

```python
def haversine_distance(lat1: float, lon1: float,
                      lat2: float, lon2: float) -> float:
    """
    Calculate great circle distance between two points in kilometers.
    
    Args:
        lat1, lon1: First point coordinates
        lat2, lon2: Second point coordinates
    
    Returns:
        Distance in kilometers
    """
    from math import radians, sin, cos, sqrt, atan2
    
    R = 6371  # Earth radius in km
    
    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    
    a = sin(dlat/2)**2 + cos(lat1) * cos(lat2) * sin(dlon/2)**2
    c = 2 * atan2(sqrt(a), sqrt(1-a))
    
    return R * c
```

## 10. Command-Line Interface

Create `scripts/run_verification.py`:

```python
#!/usr/bin/env python3
"""Run forecast verification for specified models and time range."""
import argparse
from datetime import datetime, timedelta
from src.verification.forecast_verification import ForecastVerifier

def main():
    parser = argparse.ArgumentParser(description='Forecast Verification')
    parser.add_argument('--model', required=True,
                       help='Model name (GFS, NAM, etc.)')
    parser.add_argument('--hours-back', type=int, default=24,
                       help='Hours to look back for verification')
    parser.add_argument('--variable',
                       help='Specific variable to verify (default: all)')
    parser.add_argument('--spatial-threshold', type=float, default=50.0,
                       help='Max distance for matching (km)')
    parser.add_argument('--dry-run', action='store_true',
                       help='Show what would be verified without storing results')
    
    args = parser.parse_args()
    
    # Calculate time range
    end_time = datetime.utcnow()
    start_time = end_time - timedelta(hours=args.hours_back)
    
    # Run verification
    verifier = ForecastVerifier(
        spatial_threshold_km=args.spatial_threshold
    )
    
    pairs_verified = verifier.verify_forecasts(
        model_name=args.model,
        start_time=start_time,
        end_time=end_time,
        variable=args.variable
    )
    
    print(f"Verified {pairs_verified} forecast-observation pairs")
    
    # Generate skill metrics
    skill_df = verifier.aggregate_skill_metrics(
        model_name=args.model,
        lookback_days=7
    )
    
    print("\nSkill Metrics (Last 7 Days):")
    print(skill_df.to_string())

if __name__ == '__main__':
    main()
```

## 11. Automated Verification Cron Job

Add to crontab (runs hourly):
```bash
# Run verification hourly
0 * * * * cd ~/projects/weather-model-selector && venv/bin/python scripts/run_verification.py --model GFS --hours-back 6 >> logs/verification.log 2>&1
5 * * * * cd ~/projects/weather-model-selector && venv/bin/python scripts/run_verification.py --model NAM --hours-back 6 >> logs/verification.log 2>&1
```

## 12. Performance Optimization

For large datasets:
- Batch database queries (100-1000 records at a time)
- Use spatial indexing (PostGIS if available)
- Cache recent forecasts in memory
- Process by region to limit search space
- Use pandas for vectorized operations

## 13. Example Usage

```python
from src.verification.forecast_verification import ForecastVerifier
from datetime import datetime, timedelta

# Create verifier
verifier = ForecastVerifier(spatial_threshold_km=50.0)

# Verify last 24 hours of GFS forecasts
end_time = datetime.utcnow()
start_time = end_time - timedelta(hours=24)

pairs = verifier.verify_forecasts(
    model_name='GFS',
    start_time=start_time,
    end_time=end_time
)

print(f"Verified {pairs} pairs")

# Get skill metrics
skill = verifier.aggregate_skill_metrics('GFS', lookback_days=7)
print(skill)
```

## 14. Testing

Create `tests/test_verification.py`:

```python
import pytest
from src.verification.forecast_verification import (
    haversine_distance,
    calculate_metrics,
    quality_check_observation
)

def test_haversine_distance():
    # San Diego to Los Angeles (~180 km)
    dist = haversine_distance(32.73, -117.17, 34.05, -118.24)
    assert 170 < dist < 190

def test_calculate_metrics():
    metrics = calculate_metrics(forecast_value=20.0, observed_value=18.0)
    assert metrics['error'] == 2.0
    assert metrics['absolute_error'] == 2.0
    assert metrics['squared_error'] == 4.0

def test_quality_check():
    # Valid temperature
    assert quality_check_observation(25.0, 'temperature', 'KSAN') == True
    
    # Invalid temperature
    assert quality_check_observation(999.9, 'temperature', 'KSAN') == False
    assert quality_check_observation(-100.0, 'temperature', 'KSAN') == False
```

## Requirements

- Use PostgreSQL for all database operations
- Use pandas for data aggregation
- Include comprehensive logging with loguru
- Handle missing data gracefully
- Support both real-time and retrospective verification
- Make spatial threshold configurable
- Use proper datetime handling (UTC everywhere)

## Success Criteria

- Successfully matches 80%+ of observations to forecasts
- Completes verification of 24 hours of data in < 5 minutes
- Correctly handles unit conversions
- Generates skill metrics grouped by lead time
- Stores all results in verification_scores table

## File Locations

Create:
- `src/verification/forecast_verification.py` (main verification engine)
- `src/verification/__init__.py` (package init)
- `scripts/run_verification.py` (CLI tool)
- `tests/test_verification.py` (unit tests)

## Next Steps After Implementation

1. Run verification on historical data to build baseline
2. Set up automated hourly verification
3. Create dashboard visualization of skill metrics
4. Implement conditional skill database (Phase 1)
5. Add more sophisticated verification metrics (spread-skill, reliability)
