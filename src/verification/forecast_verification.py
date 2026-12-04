"""
Forecast Verification System

Matches forecasts to observations and calculates BOTH:
1. Statistical metrics (MAE, RMSE, Bias) - for model diagnosis
2. Decision metrics (CSI, Hit Rate, FAR) - for operational value

Key Principle: A forecast's value is measured by the decisions it enables,
not just its statistical accuracy.
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple, Any
from math import radians, sin, cos, sqrt, atan2
import pandas as pd
import numpy as np
from loguru import logger

# Add parent directory for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.config import settings


# Operational thresholds for decision metrics
TEMPERATURE_THRESHOLDS = {
    'temperature_2m': [0.0, -5.0, 10.0, 35.0],  # Celsius: freezing, severe frost, comfort, heat
}

WIND_THRESHOLDS = {
    'wind_speed_10m': [12.86, 17.49, 24.69, 32.92],  # m/s: small craft, gale, storm, hurricane
}

PRESSURE_THRESHOLDS = {
    'mslp': [100000.0, 102000.0],  # Pa: low pressure indicators
}

# Variable mapping and conversion
VARIABLE_MAPPINGS = {
    'temperature_2m': {
        'obs_names': ['temperature_2m', 'air_temperature', 'air_temperature_2m'],
        'model_units': 'K',
        'target_units': 'K',
        'conversion': lambda x: x,  # Both in Kelvin already
        'default_thresholds': [273.15, 268.15, 283.15, 308.15],  # Kelvin
    },
    'dewpoint_2m': {
        'obs_names': ['dewpoint_2m', 'dewpoint'],
        'model_units': 'K',
        'target_units': 'K',
        'conversion': lambda x: x,
        'default_thresholds': [273.15],
    },
    'wind_speed_10m': {
        'obs_names': ['wind_speed_10m', 'wind_speed'],
        'model_units': 'm/s',
        'target_units': 'm/s',
        'conversion': lambda x: x,
        'default_thresholds': [12.86, 17.49, 24.69],  # m/s
    },
    'mslp': {
        'obs_names': ['mslp', 'pressure', 'sea_level_pressure'],
        'model_units': 'Pa',
        'target_units': 'Pa',
        'conversion': lambda x: x,
        'default_thresholds': [100000.0],  # Pa
    },
    'visibility': {
        'obs_names': ['visibility'],
        'model_units': 'm',
        'target_units': 'm',
        'conversion': lambda x: x,
        'default_thresholds': [1600, 4800, 9600],  # ~1mi, ~3mi, ~6mi in meters
    },
    'precipitation_1hr': {
        'obs_names': ['precipitation_1hr', 'precip_1hr'],
        'model_units': 'm',
        'target_units': 'm',
        'conversion': lambda x: x,
        'default_thresholds': [0.001, 0.01, 0.025],  # trace, moderate, heavy
    },
    'wind_gust_10m': {
        'obs_names': ['wind_gust_10m', 'wind_gust'],
        'model_units': 'm/s',
        'target_units': 'm/s',
        'conversion': lambda x: x,
        'default_thresholds': [10.0, 15.0, 20.0],  # m/s
    },
    'significant_wave_height': {
        'obs_names': ['wave_height', 'significant_wave_height'],
        'model_units': 'm',
        'target_units': 'm',
        'conversion': lambda x: x,
        'default_thresholds': [0.5, 1.0, 2.0, 4.0],  # meters
    },
    'water_temperature': {
        'obs_names': ['water_temperature', 'sst'],
        'model_units': 'K',
        'target_units': 'K',
        'conversion': lambda x: x,
        'default_thresholds': [277.15, 290.15, 300.15],  # Kelvin (~4C, ~17C, ~27C)
    },
}

# Reasonable ranges for QC
REASONABLE_RANGES = {
    'temperature_2m': (213.15, 333.15),  # -60°C to 60°C in Kelvin
    'wind_speed_10m': (0, 77.2),  # 0 to 150 knots in m/s
    'mslp': (90000, 110000),  # 900-1100 hPa in Pa
    'visibility': (0, 100000),  # 0 to 100km in meters
    'precipitation_1hr': (0, 0.3),  # 0 to 300mm/hr in meters
    'wind_gust_10m': (0, 113.0),  # 0 to ~220 knots in m/s
    'significant_wave_height': (0, 25.0),  # 0 to 25m
    'water_temperature': (263.15, 313.15),  # -10°C to 40°C in Kelvin
}

# Cross-parameter verification: CAPE threshold for convective flagging
CAPE_CONVECTIVE_THRESHOLD = 500.0  # J/kg


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate great circle distance between two points in kilometers.

    Args:
        lat1, lon1: First point coordinates
        lat2, lon2: Second point coordinates

    Returns:
        Distance in kilometers
    """
    R = 6371  # Earth radius in km

    lat1, lon1, lat2, lon2 = map(radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = sin(dlat/2)**2 + cos(lat1) * cos(lat2) * sin(dlon/2)**2
    c = 2 * atan2(sqrt(a), sqrt(1-a))

    return R * c


def quality_check_observation(obs_value: float, variable: str) -> bool:
    """
    Basic QC checks for observations.

    Args:
        obs_value: Observed value
        variable: Variable name

    Returns:
        True if observation passes QC, False otherwise
    """
    # Check for missing value indicators
    if obs_value is None or np.isnan(obs_value) or obs_value == 999.9 or obs_value == -999.9:
        return False

    # Check physically reasonable range
    if variable in REASONABLE_RANGES:
        min_val, max_val = REASONABLE_RANGES[variable]
        if not (min_val <= obs_value <= max_val):
            logger.warning(f"Value {obs_value} for {variable} outside reasonable range {REASONABLE_RANGES[variable]}")
            return False

    return True


# Variables measured on a compass, where 359 deg and 1 deg are 2 deg apart.
# A linear difference across the 0/360 wrap produces errors up to 359 deg and
# made wind_direction MAE read ~91 deg, i.e. near-random, for every model.
CIRCULAR_VARIABLES = {
    'wind_direction_10m',
    'wind_direction',
    'primary_wave_direction',
    'swell_direction',
}


def calculate_statistical_metrics(forecast_value: float, observed_value: float,
                                  variable: str = None) -> Dict[str, float]:
    """
    Calculate traditional statistical verification metrics.

    Directional variables are differenced on the circle, so the error is the
    shortest signed angular distance and lands in [-180, 180).

    Returns:
        Dictionary with error, absolute_error, squared_error
    """
    error = forecast_value - observed_value
    if variable in CIRCULAR_VARIABLES:
        error = (error + 180.0) % 360.0 - 180.0
    return {
        'error': error,
        'absolute_error': abs(error),
        'squared_error': error ** 2,
    }


def calculate_threshold_metrics(forecast_value: float, observed_value: float,
                                thresholds: List[float], operator: str = '>') -> Dict[float, Dict]:
    """
    Calculate decision-relevant metrics for operational thresholds.

    Args:
        forecast_value: Model forecast
        observed_value: Observed value
        thresholds: List of decision thresholds
        operator: Comparison operator ('>', '<', '>=', '<=')

    Returns:
        Dictionary keyed by threshold with contingency table results
    """
    results = {}

    for threshold in thresholds:
        if operator == '>':
            forecast_exceeds = forecast_value > threshold
            observed_exceeds = observed_value > threshold
        elif operator == '>=':
            forecast_exceeds = forecast_value >= threshold
            observed_exceeds = observed_value >= threshold
        elif operator == '<':
            forecast_exceeds = forecast_value < threshold
            observed_exceeds = observed_value < threshold
        else:  # '<='
            forecast_exceeds = forecast_value <= threshold
            observed_exceeds = observed_value <= threshold

        # Determine outcome
        if forecast_exceeds and observed_exceeds:
            outcome = 'hit'
        elif not forecast_exceeds and observed_exceeds:
            outcome = 'miss'  # WORST - didn't warn when should have
        elif forecast_exceeds and not observed_exceeds:
            outcome = 'false_alarm'  # COSTLY - unnecessary action
        else:
            outcome = 'correct_negative'

        results[threshold] = {
            'outcome': outcome,
            'forecast_exceeds': forecast_exceeds,
            'observed_exceeds': observed_exceeds,
            'operator': operator
        }

    return results


def calculate_decision_scores(contingency_counts: Dict[str, int]) -> Dict[str, float]:
    """
    Calculate aggregate decision quality metrics from contingency table.

    Args:
        contingency_counts: {'hits': int, 'misses': int, 'false_alarms': int, 'correct_negatives': int}

    Returns:
        Dictionary with decision metrics (hit_rate, FAR, CSI, etc.)
    """
    hits = contingency_counts.get('hits', 0)
    misses = contingency_counts.get('misses', 0)
    false_alarms = contingency_counts.get('false_alarms', 0)
    correct_negatives = contingency_counts.get('correct_negatives', 0)
    total = hits + misses + false_alarms + correct_negatives

    # Avoid division by zero
    hit_rate = hits / (hits + misses) if (hits + misses) > 0 else 0.0
    false_alarm_rate = false_alarms / (false_alarms + correct_negatives) if (false_alarms + correct_negatives) > 0 else 0.0
    false_alarm_ratio = false_alarms / (false_alarms + hits) if (false_alarms + hits) > 0 else 0.0
    accuracy = (hits + correct_negatives) / total if total > 0 else 0.0
    csi = hits / (hits + misses + false_alarms) if (hits + misses + false_alarms) > 0 else 0.0
    bias_score = (hits + false_alarms) / (hits + misses) if (hits + misses) > 0 else 0.0

    return {
        'hit_rate': hit_rate,  # POD - Probability of Detection
        'false_alarm_rate': false_alarm_rate,
        'false_alarm_ratio': false_alarm_ratio,
        'accuracy': accuracy,
        'csi': csi,  # Critical Success Index - KEY METRIC
        'bias_score': bias_score,
        'hits': hits,
        'misses': misses,
        'false_alarms': false_alarms,
        'correct_negatives': correct_negatives,
        'total': total
    }


class ForecastVerifier:
    """
    Main verification engine that matches forecasts to observations
    and calculates both statistical and decision-relevant metrics.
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
        logger.info(f"ForecastVerifier initialized: spatial={spatial_threshold_km}km, temporal={temporal_threshold_hours}h")

    def find_nearest_forecast(self, obs_lat: float, obs_lon: float, obs_time: datetime,
                             variable: str, model_name: str) -> Optional[Dict]:
        """
        Find nearest forecast point to observation location and time.
        Used for single-observation lookups (e.g. analysis verification).
        For bulk verification, use verify_forecasts which batches queries.
        """
        try:
            time_min = obs_time - timedelta(hours=self.temporal_threshold_hours)
            time_max = obs_time + timedelta(hours=self.temporal_threshold_hours)

            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    query = """
                        SELECT
                            id, value, location_lat, location_lon,
                            valid_time, init_time, lead_time_hours
                        FROM model_forecasts
                        WHERE model_name = %s
                          AND variable = %s
                          AND valid_time BETWEEN %s AND %s
                        ORDER BY valid_time
                    """

                    cur.execute(query, (model_name, variable, time_min, time_max))
                    forecasts = cur.fetchall()

                    if not forecasts:
                        return None

                    best_match = None
                    best_distance = float('inf')

                    for fc_id, value, fc_lat, fc_lon, valid_time, init_time, lead_time in forecasts:
                        distance = haversine_distance(obs_lat, obs_lon, fc_lat, fc_lon)

                        if distance <= self.spatial_threshold_km and distance < best_distance:
                            time_diff = abs((obs_time - valid_time).total_seconds() / 3600.0)
                            best_distance = distance
                            best_match = {
                                'id': fc_id,
                                'value': value,
                                'lat': fc_lat,
                                'lon': fc_lon,
                                'obs_lat': obs_lat,
                                'obs_lon': obs_lon,
                                'valid_time': valid_time,
                                'init_time': init_time,
                                'lead_time_hours': lead_time,
                                'distance_km': distance,
                                'time_diff_hours': time_diff
                            }

                    return best_match

        except Exception as e:
            logger.error(f"Error finding nearest forecast: {e}")
            return None

    def _match_obs_to_forecasts(self, obs_lat, obs_lon, obs_time, forecasts_for_var):
        """Match a single observation to the nearest forecast from a pre-fetched list."""
        best_match = None
        best_distance = float('inf')

        for fc in forecasts_for_var:
            fc_id, value, fc_lat, fc_lon, valid_time, init_time, lead_time = fc
            time_diff = abs((obs_time - valid_time).total_seconds() / 3600.0)
            if time_diff > self.temporal_threshold_hours:
                continue
            distance = haversine_distance(obs_lat, obs_lon, fc_lat, fc_lon)
            if distance <= self.spatial_threshold_km and distance < best_distance:
                best_distance = distance
                best_match = {
                    'id': fc_id,
                    'value': value,
                    'lat': fc_lat,
                    'lon': fc_lon,
                    'obs_lat': obs_lat,
                    'obs_lon': obs_lon,
                    'valid_time': valid_time,
                    'init_time': init_time,
                    'lead_time_hours': lead_time,
                    'distance_km': distance,
                    'time_diff_hours': time_diff
                }
        return best_match

    def verify_forecasts(self, model_name: str, start_time: datetime, end_time: datetime,
                        variable: Optional[str] = None, dry_run: bool = False) -> Dict[str, Any]:
        """
        Verify all forecasts for a model within a time range.
        Uses batched queries and bulk inserts for performance.
        """
        logger.info(f"Starting verification for {model_name}: {start_time} to {end_time}")

        # Use a single connection for the entire verification run
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                # 1. Fetch all observations for the window
                obs_query = """
                    SELECT id, station_id, obs_time, location_lat, location_lon,
                           variable, value, units, obs_type
                    FROM observations
                    WHERE obs_time BETWEEN %s AND %s
                """
                obs_params = [start_time, end_time]
                if variable:
                    obs_query += " AND variable = %s"
                    obs_params.append(variable)
                obs_query += " ORDER BY obs_time"

                cur.execute(obs_query, obs_params)
                observations = cur.fetchall()

        logger.info(f"Found {len(observations)} observations to verify")

        if not observations:
            return {'pairs_verified': 0, 'statistical_summary': {}, 'decision_summary': {}}

        # 2. Group observations by variable to batch forecast queries
        from collections import defaultdict
        obs_by_variable = defaultdict(list)
        for obs in observations:
            obs_id, station_id, obs_time, obs_lat, obs_lon, obs_var, obs_value, obs_units, obs_type = obs
            if quality_check_observation(obs_value, obs_var):
                obs_by_variable[obs_var].append(obs)

        pairs_verified = 0
        stats_by_variable = {}
        threshold_stats = {}
        # Batch insert buffers
        verification_batch = []
        threshold_batch = []
        BATCH_SIZE = 1000

        # Expand the time window by temporal threshold to capture edge forecasts
        fetch_start = start_time - timedelta(hours=self.temporal_threshold_hours)
        fetch_end = end_time + timedelta(hours=self.temporal_threshold_hours)

        with get_db_connection() as conn:
            with conn.cursor() as cur:
                for obs_var, obs_list in obs_by_variable.items():
                    logger.info(f"Processing {len(obs_list)} {obs_var} observations...")

                    # 3. Fetch ALL forecasts for this model+variable+time window in one query
                    fc_query = """
                        SELECT id, value, location_lat, location_lon,
                               valid_time, init_time, lead_time_hours
                        FROM model_forecasts
                        WHERE model_name = %s
                          AND variable = %s
                          AND valid_time BETWEEN %s AND %s
                        ORDER BY valid_time
                    """
                    cur.execute(fc_query, (model_name, obs_var, fetch_start, fetch_end))
                    all_forecasts = cur.fetchall()

                    if not all_forecasts:
                        logger.info(f"No {model_name} forecasts found for {obs_var}, skipping")
                        continue

                    logger.info(f"Loaded {len(all_forecasts)} {obs_var} forecasts for matching")

                    # Build a time-bucketed index for faster lookup
                    # Bucket forecasts by rounded hour for O(1) time-window lookup
                    fc_by_hour = defaultdict(list)
                    for fc in all_forecasts:
                        # fc[4] is valid_time
                        hour_key = fc[4].replace(minute=0, second=0, microsecond=0)
                        fc_by_hour[hour_key].append(fc)

                    # 4. Match each observation to nearest forecast in memory
                    for obs in obs_list:
                        obs_id, station_id, obs_time, obs_lat, obs_lon, obs_var, obs_value, obs_units, obs_type = obs

                        # Collect forecasts from relevant time buckets
                        obs_hour = obs_time.replace(minute=0, second=0, microsecond=0)
                        candidate_forecasts = []
                        for delta_h in range(-int(self.temporal_threshold_hours) - 1,
                                             int(self.temporal_threshold_hours) + 2):
                            bucket = obs_hour + timedelta(hours=delta_h)
                            candidate_forecasts.extend(fc_by_hour.get(bucket, []))

                        if not candidate_forecasts:
                            continue

                        forecast = self._match_obs_to_forecasts(obs_lat, obs_lon, obs_time, candidate_forecasts)
                        if not forecast:
                            continue

                        # Calculate metrics
                        stat_metrics = calculate_statistical_metrics(forecast['value'], obs_value,
                                                                     obs_var)
                        var_config = VARIABLE_MAPPINGS.get(obs_var, {})
                        thresholds = var_config.get('default_thresholds', [])
                        threshold_results = calculate_threshold_metrics(
                            forecast['value'], obs_value, thresholds
                        ) if thresholds else {}

                        # Buffer for batch insert
                        if not dry_run:
                            verification_batch.append((
                                model_name, obs_var,
                                forecast['valid_time'], forecast['lead_time_hours'],
                                forecast['obs_lat'], forecast['obs_lon'],
                                forecast['value'], obs_value,
                                forecast['lat'], forecast['lon'],
                                forecast['distance_km'], forecast['time_diff_hours'],
                                stat_metrics['error'], stat_metrics['absolute_error'],
                                stat_metrics['squared_error'],
                                forecast['init_time'], forecast['valid_time'],
                                'station_obs', station_id,
                                # Stash threshold_results for batch threshold insert
                            ))
                            # Store threshold data keyed by batch position
                            threshold_batch.append(threshold_results)

                            # Flush batch when full
                            if len(verification_batch) >= BATCH_SIZE:
                                self._flush_batch(cur, verification_batch, threshold_batch)
                                conn.commit()
                                verification_batch = []
                                threshold_batch = []

                        # Aggregate stats
                        if obs_var not in stats_by_variable:
                            stats_by_variable[obs_var] = {
                                'errors': [], 'absolute_errors': [],
                                'squared_errors': [], 'pairs': 0
                            }
                        stats_by_variable[obs_var]['errors'].append(stat_metrics['error'])
                        stats_by_variable[obs_var]['absolute_errors'].append(stat_metrics['absolute_error'])
                        stats_by_variable[obs_var]['squared_errors'].append(stat_metrics['squared_error'])
                        stats_by_variable[obs_var]['pairs'] += 1

                        for threshold, result in threshold_results.items():
                            key = (obs_var, threshold)
                            if key not in threshold_stats:
                                threshold_stats[key] = {'hits': 0, 'misses': 0, 'false_alarms': 0, 'correct_negatives': 0}
                            threshold_stats[key][result['outcome'] + 's'] = threshold_stats[key].get(result['outcome'] + 's', 0) + 1

                        pairs_verified += 1

                # Flush remaining batch
                if verification_batch and not dry_run:
                    self._flush_batch(cur, verification_batch, threshold_batch)
                    conn.commit()

        summary = self._calculate_summary(stats_by_variable, threshold_stats)
        summary['pairs_verified'] = pairs_verified
        logger.success(f"Verified {pairs_verified} forecast-observation pairs for {model_name}")
        return summary

    def _flush_batch(self, cur, verification_batch, threshold_batch):
        """Batch insert verification scores and threshold results."""
        from psycopg2.extras import execute_values

        # Batch insert verification_scores and get back IDs
        insert_query = """
            INSERT INTO verification_scores
            (model_name, variable, valid_time, lead_time_hours,
             location_lat, location_lon,
             forecast_value, observed_value,
             forecast_lat, forecast_lon, distance_km, time_diff_hours,
             error, absolute_error, squared_error,
             forecast_init_time, forecast_valid_time,
             verification_type, obs_source)
            VALUES %s
            ON CONFLICT (model_name, variable, forecast_init_time, valid_time,
                         obs_source, location_lat, location_lon)
            DO UPDATE SET
                forecast_value  = EXCLUDED.forecast_value,
                observed_value  = EXCLUDED.observed_value,
                error           = EXCLUDED.error,
                absolute_error  = EXCLUDED.absolute_error,
                squared_error   = EXCLUDED.squared_error,
                distance_km     = EXCLUDED.distance_km,
                time_diff_hours = EXCLUDED.time_diff_hours
            RETURNING id
        """
        result = execute_values(cur, insert_query, verification_batch, fetch=True)
        verification_ids = [r[0] for r in result]

        # Batch insert threshold_verification
        threshold_rows = []
        for vid, thresh_results in zip(verification_ids, threshold_batch):
            for threshold, result in thresh_results.items():
                threshold_rows.append((
                    vid, threshold, result['operator'],
                    result['forecast_exceeds'], result['observed_exceeds'],
                    result['outcome']
                ))

        if threshold_rows:
            thresh_query = """
                INSERT INTO threshold_verification
                (verification_score_id, threshold_value, threshold_operator,
                 forecast_exceeds, observed_exceeds, outcome)
                VALUES %s
                ON CONFLICT (verification_score_id, threshold_value) DO NOTHING
            """
            execute_values(cur, thresh_query, threshold_rows)

    def _store_verification_result(self, model_name: str, variable: str, forecast: Dict,
                                   obs_value: float, stat_metrics: Dict,
                                   threshold_results: Dict, verification_type: str = 'station_obs',
                                   obs_source: Optional[str] = None) -> int:
        """Store verification result in database."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Insert verification_scores
                    insert_query = """
                        INSERT INTO verification_scores
                        (model_name, variable, valid_time, lead_time_hours,
                         location_lat, location_lon,
                         forecast_value, observed_value,
                         forecast_lat, forecast_lon, distance_km, time_diff_hours,
                         error, absolute_error, squared_error,
                         forecast_init_time, forecast_valid_time,
                         verification_type, obs_source)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (model_name, variable, forecast_init_time, valid_time,
                                 obs_source, location_lat, location_lon)
                    DO UPDATE SET
                        forecast_value  = EXCLUDED.forecast_value,
                        observed_value  = EXCLUDED.observed_value,
                        error           = EXCLUDED.error,
                        absolute_error  = EXCLUDED.absolute_error,
                        squared_error   = EXCLUDED.squared_error,
                        distance_km     = EXCLUDED.distance_km,
                        time_diff_hours = EXCLUDED.time_diff_hours
                        RETURNING id
                    """

                    cur.execute(insert_query, (
                        model_name, variable,
                        forecast['valid_time'], forecast['lead_time_hours'],
                        forecast['obs_lat'], forecast['obs_lon'],
                        forecast['value'], obs_value,
                        forecast['lat'], forecast['lon'],
                        forecast['distance_km'], forecast['time_diff_hours'],
                        stat_metrics['error'], stat_metrics['absolute_error'], stat_metrics['squared_error'],
                        forecast['init_time'], forecast['valid_time'],
                        verification_type, obs_source
                    ))

                    verification_id = cur.fetchone()[0]

                    # Insert threshold_verification results
                    if threshold_results:
                        threshold_insert = """
                            INSERT INTO threshold_verification
                            (verification_score_id, threshold_value, threshold_operator,
                             forecast_exceeds, observed_exceeds, outcome)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (verification_score_id, threshold_value) DO NOTHING
                        """

                        threshold_data = [
                            (verification_id, threshold, result['operator'],
                             result['forecast_exceeds'], result['observed_exceeds'], result['outcome'])
                            for threshold, result in threshold_results.items()
                        ]

                        cur.executemany(threshold_insert, threshold_data)

                    conn.commit()
                    return verification_id

        except Exception as e:
            logger.error(f"Failed to store verification result: {e}")
            return -1

    def _calculate_summary(self, stats_by_variable: Dict, threshold_stats: Dict) -> Dict:
        """Calculate summary statistics."""
        summary = {
            'statistical_summary': {},
            'decision_summary': {}
        }

        # Statistical summary
        for var, stats in stats_by_variable.items():
            summary['statistical_summary'][var] = {
                'mae': np.mean(stats['absolute_errors']),
                'rmse': np.sqrt(np.mean(stats['squared_errors'])),
                'bias': np.mean(stats['errors']),
                'pairs': stats['pairs']
            }

        # Decision summary
        for (var, threshold), counts in threshold_stats.items():
            key = f"{var}_threshold_{threshold}"
            summary['decision_summary'][key] = calculate_decision_scores(counts)

        return summary

    def verify_against_analysis(self, model_name: str, analysis_model: str,
                                hours_back: int = 24, lead_time_hours: Optional[int] = None,
                                variable: Optional[str] = None, dry_run: bool = False) -> Dict[str, Any]:
        """
        Verify model forecasts against analysis fields from another model.

        This enables verification in data-sparse regions (oceans, mountains, tropics)
        and for upper-air variables where obs are limited.

        Args:
            model_name: Model to verify (the forecast model)
            analysis_model: Model to use as "truth" (must have lead_time_hours=0)
            hours_back: Hours to look back for verification
            lead_time_hours: Specific lead time to verify (None = all lead times > 0)
            variable: Specific variable (None = all)
            dry_run: If True, don't store results

        Returns:
            Verification statistics
        """
        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(hours=hours_back)

        logger.info(f"Starting analysis verification: {model_name} vs {analysis_model} analysis")
        logger.info(f"Period: {start_time} to {end_time}")

        pairs_verified = 0
        stats_by_variable = {}
        threshold_stats = {}

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Query forecasts from model_name (lead_time > 0)
                    query = """
                        SELECT
                            id, variable, value, location_lat, location_lon,
                            valid_time, init_time, lead_time_hours
                        FROM model_forecasts
                        WHERE model_name = %s
                          AND lead_time_hours > 0
                          AND valid_time BETWEEN %s AND %s
                    """
                    params = [model_name, start_time, end_time]

                    if lead_time_hours is not None:
                        query += " AND lead_time_hours = %s"
                        params.append(lead_time_hours)

                    if variable:
                        query += " AND variable = %s"
                        params.append(variable)

                    query += " ORDER BY valid_time, variable"

                    cur.execute(query, params)
                    forecasts = cur.fetchall()

                    logger.info(f"Found {len(forecasts)} forecast points to verify")

                    for fc_id, fc_var, fc_value, fc_lat, fc_lon, valid_time, init_time, lead_time in forecasts:
                        # Find matching analysis (lead_time_hours = 0)
                        # Allow 1 hour time tolerance and 50km spatial tolerance
                        time_min = valid_time - timedelta(hours=1)
                        time_max = valid_time + timedelta(hours=1)

                        # Use earth_distance for spatial matching (50km = 50000m)
                        analysis_query = """
                            SELECT value, location_lat, location_lon, valid_time
                            FROM model_forecasts
                            WHERE model_name = %s
                              AND lead_time_hours = 0
                              AND variable = %s
                              AND valid_time BETWEEN %s AND %s
                              AND earth_distance(
                                  ll_to_earth(location_lat, location_lon),
                                  ll_to_earth(%s, %s)
                              ) <= 50000
                            ORDER BY
                                ABS(EXTRACT(EPOCH FROM (valid_time - %s))),
                                earth_distance(
                                    ll_to_earth(location_lat, location_lon),
                                    ll_to_earth(%s, %s)
                                )
                            LIMIT 1
                        """

                        cur.execute(analysis_query, (
                            analysis_model, fc_var, time_min, time_max,
                            fc_lat, fc_lon, valid_time, fc_lat, fc_lon
                        ))

                        analysis_row = cur.fetchone()

                        if not analysis_row:
                            continue

                        analysis_value, analysis_lat, analysis_lon, analysis_time = analysis_row

                        # QC check on analysis value
                        if not quality_check_observation(analysis_value, fc_var):
                            continue

                        # Calculate distance and time difference
                        distance = haversine_distance(fc_lat, fc_lon, analysis_lat, analysis_lon)
                        time_diff = abs((valid_time - analysis_time).total_seconds() / 3600.0)

                        # Calculate statistical metrics
                        stat_metrics = calculate_statistical_metrics(fc_value, analysis_value,
                                                                     variable)

                        # Get thresholds for this variable
                        var_config = VARIABLE_MAPPINGS.get(fc_var, {})
                        thresholds = var_config.get('default_thresholds', [])

                        # Calculate threshold metrics
                        threshold_results = calculate_threshold_metrics(
                            fc_value, analysis_value, thresholds
                        ) if thresholds else {}

                        # Build forecast dict for storage
                        forecast = {
                            'id': fc_id,
                            'value': fc_value,
                            'lat': fc_lat,
                            'lon': fc_lon,
                            'obs_lat': analysis_lat,
                            'obs_lon': analysis_lon,
                            'valid_time': valid_time,
                            'init_time': init_time,
                            'lead_time_hours': lead_time,
                            'distance_km': distance,
                            'time_diff_hours': time_diff
                        }

                        # Store results
                        if not dry_run:
                            verification_id = self._store_verification_result(
                                model_name, fc_var, forecast, analysis_value,
                                stat_metrics, threshold_results,
                                verification_type='model_analysis',
                                obs_source=analysis_model
                            )

                        # Aggregate stats
                        if fc_var not in stats_by_variable:
                            stats_by_variable[fc_var] = {
                                'errors': [],
                                'absolute_errors': [],
                                'squared_errors': [],
                                'pairs': 0
                            }

                        stats_by_variable[fc_var]['errors'].append(stat_metrics['error'])
                        stats_by_variable[fc_var]['absolute_errors'].append(stat_metrics['absolute_error'])
                        stats_by_variable[fc_var]['squared_errors'].append(stat_metrics['squared_error'])
                        stats_by_variable[fc_var]['pairs'] += 1

                        # Aggregate threshold stats
                        for threshold, result in threshold_results.items():
                            key = (fc_var, threshold)
                            if key not in threshold_stats:
                                threshold_stats[key] = {'hits': 0, 'misses': 0, 'false_alarms': 0, 'correct_negatives': 0}
                            threshold_stats[key][result['outcome'] + 's'] = threshold_stats[key].get(result['outcome'] + 's', 0) + 1

                        pairs_verified += 1

        except Exception as e:
            logger.error(f"Analysis verification failed: {e}")
            raise

        # Calculate summary statistics
        summary = self._calculate_summary(stats_by_variable, threshold_stats)
        summary['pairs_verified'] = pairs_verified
        summary['analysis_model'] = analysis_model

        logger.success(f"Verified {pairs_verified} forecast-analysis pairs: {model_name} vs {analysis_model}")

        return summary

    def run_cross_parameter_verification(self, model_name: str,
                                         start_time: datetime,
                                         end_time: datetime) -> Dict[str, Any]:
        """
        Cross-parameter verification: when CAPE > 500 J/kg in model forecast,
        check if precipitation actually occurred in nearby observations.

        Stores results in cross_parameter_verification table.

        Args:
            model_name: Model to verify
            start_time: Start of verification period
            end_time: End of verification period

        Returns:
            Dictionary with cross-parameter verification statistics
        """
        logger.info(f"Running cross-parameter verification for {model_name}")

        stats = {
            'cape_events_found': 0,
            'precip_confirmed': 0,
            'precip_missed': 0,
            'no_obs_available': 0,
        }

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Ensure cross_parameter_verification table exists
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS cross_parameter_verification (
                            id SERIAL PRIMARY KEY,
                            model_name VARCHAR(50) NOT NULL,
                            valid_time TIMESTAMPTZ NOT NULL,
                            location_lat FLOAT NOT NULL,
                            location_lon FLOAT NOT NULL,
                            trigger_variable VARCHAR(50) NOT NULL,
                            trigger_value FLOAT NOT NULL,
                            trigger_threshold FLOAT NOT NULL,
                            check_variable VARCHAR(50) NOT NULL,
                            check_observed BOOLEAN,
                            obs_value FLOAT,
                            outcome VARCHAR(20) NOT NULL,
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        )
                    """)
                    conn.commit()

                    # Find all CAPE forecasts > threshold in the time range
                    cur.execute("""
                        SELECT DISTINCT valid_time, location_lat, location_lon, value
                        FROM model_forecasts
                        WHERE model_name = %s
                          AND variable = 'cape'
                          AND value > %s
                          AND valid_time BETWEEN %s AND %s
                        ORDER BY valid_time
                    """, (model_name, CAPE_CONVECTIVE_THRESHOLD, start_time, end_time))

                    cape_events = cur.fetchall()
                    stats['cape_events_found'] = len(cape_events)
                    logger.info(f"Found {len(cape_events)} CAPE events > {CAPE_CONVECTIVE_THRESHOLD} J/kg")

                    for valid_time, fc_lat, fc_lon, cape_value in cape_events:
                        # Look for precipitation observations within spatial/temporal window
                        time_min = valid_time - timedelta(hours=self.temporal_threshold_hours)
                        time_max = valid_time + timedelta(hours=self.temporal_threshold_hours)

                        precip_obs_names = VARIABLE_MAPPINGS.get('precipitation_1hr', {}).get(
                            'obs_names', ['precipitation_1hr', 'precip_1hr', 'total_precipitation']
                        )
                        placeholders = ','.join(['%s'] * len(precip_obs_names))

                        cur.execute(f"""
                            SELECT value, location_lat, location_lon
                            FROM observations
                            WHERE variable IN ({placeholders})
                              AND obs_time BETWEEN %s AND %s
                            ORDER BY obs_time
                            LIMIT 100
                        """, (*precip_obs_names, time_min, time_max))

                        obs_rows = cur.fetchall()

                        if not obs_rows:
                            stats['no_obs_available'] += 1
                            outcome = 'no_obs'
                            obs_value = None
                            check_observed = None
                        else:
                            # Find nearest observation
                            best_obs = None
                            best_dist = float('inf')
                            for obs_val, obs_lat, obs_lon in obs_rows:
                                dist = haversine_distance(fc_lat, fc_lon, obs_lat, obs_lon)
                                if dist < self.spatial_threshold_km and dist < best_dist:
                                    best_dist = dist
                                    best_obs = obs_val

                            if best_obs is None:
                                stats['no_obs_available'] += 1
                                outcome = 'no_obs'
                                obs_value = None
                                check_observed = None
                            elif best_obs > 0.0001:  # trace precipitation threshold
                                stats['precip_confirmed'] += 1
                                outcome = 'confirmed'
                                obs_value = best_obs
                                check_observed = True
                            else:
                                stats['precip_missed'] += 1
                                outcome = 'not_confirmed'
                                obs_value = best_obs
                                check_observed = False

                        # Store result
                        cur.execute("""
                            INSERT INTO cross_parameter_verification (
                                model_name, valid_time, location_lat, location_lon,
                                trigger_variable, trigger_value, trigger_threshold,
                                check_variable, check_observed, obs_value, outcome
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """, (
                            model_name, valid_time, fc_lat, fc_lon,
                            'cape', cape_value, CAPE_CONVECTIVE_THRESHOLD,
                            'precipitation', check_observed, obs_value, outcome
                        ))

                    conn.commit()

        except Exception as e:
            logger.error(f"Cross-parameter verification failed: {e}")

        # Log summary
        total_with_obs = stats['precip_confirmed'] + stats['precip_missed']
        if total_with_obs > 0:
            confirmation_rate = stats['precip_confirmed'] / total_with_obs
            logger.info(f"CAPE→Precip confirmation rate: {confirmation_rate:.1%} "
                       f"({stats['precip_confirmed']}/{total_with_obs})")

        return stats

    def aggregate_skill_metrics(self, model_name: str, lookback_days: int = 30,
                                by_threshold: bool = True) -> pd.DataFrame:
        """
        Aggregate verification scores into conditional skill metrics.

        Args:
            model_name: Model to aggregate
            lookback_days: Days to look back
            by_threshold: Include threshold breakdowns

        Returns:
            DataFrame with aggregated metrics
        """
        try:
            with get_db_connection() as conn:
                # Refresh materialized view
                with conn.cursor() as cur:
                    cur.execute("REFRESH MATERIALIZED VIEW skill_metrics_summary")
                    conn.commit()

                # Query aggregated metrics
                query = """
                    SELECT * FROM skill_metrics_summary
                    WHERE model_name = %s
                      AND verification_date >= NOW() - INTERVAL '%s days'
                    ORDER BY verification_date DESC, variable, lead_time_hours
                """

                df = pd.read_sql_query(query, conn, params=(model_name, lookback_days))
                return df

        except Exception as e:
            logger.error(f"Failed to aggregate skill metrics: {e}")
            return pd.DataFrame()
