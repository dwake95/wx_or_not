#!/usr/bin/env python3
"""
Physical Consistency Checker

Validates that model forecasts obey basic physical laws and realistic constraints.
Models that frequently violate physical consistency should have lower trust scores.

Checks implemented:
1. temp_dewpoint_spread: Td must be <= T (always)
2. wind_pressure_gradient: Wind should correlate with pressure gradient
3. cape_cin_balance: CAPE and CIN should be physically plausible
4. precip_temperature: Precipitation only in reasonable temperature ranges
5. wave_wind_consistency: Wave height should match wind speed
6. visibility_humidity: Low visibility requires high humidity
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple
import numpy as np
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection


# Physical constants and thresholds
KELVIN_TO_CELSIUS = 273.15
MIN_DEWPOINT_DEPRESSION = 0.0  # Td cannot exceed T
MAX_DEWPOINT_DEPRESSION = 40.0  # Extremely dry air (Celsius)
MIN_CAPE = 0.0
EXTREME_CAPE = 5000.0  # J/kg - extremely high, flag for review
HIGH_CAPE_THRESHOLD = 2000.0
HIGH_CIN_THRESHOLD = 200.0  # J/kg
MIN_TEMP_FOR_PRECIP = 233.15  # -40°C in Kelvin
MAX_TEMP_FOR_PRECIP = 323.15  # 50°C in Kelvin
MIN_VISIBILITY = 1000.0  # meters
LOW_VISIBILITY_RH_THRESHOLD = 90.0  # % relative humidity
WIND_WAVE_RATIO = 3.0  # Wave height shouldn't exceed 3x wind-wave equilibrium


class PhysicalConsistencyChecker:
    """Check model forecasts for physical plausibility."""

    def __init__(self):
        """Initialize physical consistency checker."""
        logger.info("PhysicalConsistencyChecker initialized")

    def check_temp_dewpoint_spread(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        temp_k: float,
        dewpoint_k: float
    ) -> Tuple[bool, str, float]:
        """
        Check that dewpoint <= temperature.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            temp_k: Temperature in Kelvin
            dewpoint_k: Dewpoint in Kelvin

        Returns:
            (passed, severity, actual_value)
        """
        # Convert to Celsius for readability
        temp_c = temp_k - KELVIN_TO_CELSIUS
        dewpoint_c = dewpoint_k - KELVIN_TO_CELSIUS
        depression = temp_c - dewpoint_c

        if dewpoint_c > temp_c:
            # Physical impossibility
            return (False, 'severe', depression)
        elif depression > MAX_DEWPOINT_DEPRESSION:
            # Extremely dry, unusual but possible
            return (False, 'minor', depression)
        else:
            return (True, 'none', depression)

    def check_wind_pressure_gradient(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        wind_speed: float,
        mslp_gradient: Optional[float] = None
    ) -> Tuple[bool, str, float]:
        """
        Check that wind speed is proportional to pressure gradient.

        For simplicity, if wind > 30 m/s but no strong pressure gradient,
        flag as inconsistent.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            wind_speed: Wind speed in m/s
            mslp_gradient: Pressure gradient in hPa/100km (if available)

        Returns:
            (passed, severity, actual_value)
        """
        # If we don't have gradient data, skip this check
        if mslp_gradient is None:
            return (True, 'none', 0.0)

        # High wind without pressure gradient is suspicious
        if wind_speed > 30.0 and mslp_gradient < 0.5:
            return (False, 'moderate', wind_speed)
        else:
            return (True, 'none', wind_speed)

    def check_cape_cin_balance(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        cape: float,
        cin: Optional[float] = None
    ) -> Tuple[bool, str, float]:
        """
        Check CAPE and CIN for physical plausibility.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            cape: CAPE in J/kg
            cin: CIN in J/kg (optional)

        Returns:
            (passed, severity, actual_value)
        """
        # Extremely high CAPE is rare and should be flagged
        if cape > EXTREME_CAPE:
            return (False, 'severe', cape)

        # High CAPE with very high CIN is possible but unusual
        if cin is not None and cape > HIGH_CAPE_THRESHOLD and cin > HIGH_CIN_THRESHOLD:
            return (False, 'minor', cape)

        return (True, 'none', cape)

    def check_precip_temperature(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        temp_k: float,
        precip: float
    ) -> Tuple[bool, str, float]:
        """
        Check that precipitation only occurs at reasonable temperatures.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            temp_k: Temperature in Kelvin
            precip: Precipitation rate in m/hr

        Returns:
            (passed, severity, actual_value)
        """
        # If no precip, check passes
        if precip < 0.0001:
            return (True, 'none', 0.0)

        # Precipitation at extreme temperatures is physically implausible
        if temp_k < MIN_TEMP_FOR_PRECIP or temp_k > MAX_TEMP_FOR_PRECIP:
            return (False, 'severe', temp_k)

        return (True, 'none', temp_k)

    def check_wave_wind_consistency(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        wave_height: float,
        wind_speed: float
    ) -> Tuple[bool, str, float]:
        """
        Check that wave height is consistent with wind speed.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            wave_height: Significant wave height in meters
            wind_speed: Wind speed in m/s

        Returns:
            (passed, severity, actual_value)
        """
        # Simple equilibrium: wave height ~= 0.2 * wind_speed (rough approximation)
        # Waves > 3x this are suspicious
        equilibrium_wave_height = 0.2 * wind_speed
        ratio = wave_height / max(equilibrium_wave_height, 0.1)

        if ratio > WIND_WAVE_RATIO:
            return (False, 'moderate', ratio)
        else:
            return (True, 'none', ratio)

    def check_visibility_humidity(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        visibility: float,
        relative_humidity: Optional[float] = None
    ) -> Tuple[bool, str, float]:
        """
        Check that low visibility correlates with high humidity.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            visibility: Visibility in meters
            relative_humidity: Relative humidity in %

        Returns:
            (passed, severity, actual_value)
        """
        # If no RH data, skip check
        if relative_humidity is None:
            return (True, 'none', 0.0)

        # Low visibility with low humidity is suspicious
        if visibility < MIN_VISIBILITY and relative_humidity < LOW_VISIBILITY_RH_THRESHOLD:
            return (False, 'moderate', visibility)
        else:
            return (True, 'none', visibility)

    def run_all_checks(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        forecast_data: Dict[str, float]
    ) -> List[Dict]:
        """
        Run all physical consistency checks on a forecast.

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier
            forecast_data: Dictionary of variable: value pairs

        Returns:
            List of check results
        """
        results = []

        # Check 1: Temperature-Dewpoint spread
        if 'temperature_2m' in forecast_data and 'dewpoint_2m' in forecast_data:
            passed, severity, value = self.check_temp_dewpoint_spread(
                model_name, valid_time, region,
                forecast_data['temperature_2m'],
                forecast_data['dewpoint_2m']
            )
            results.append({
                'check_name': 'temp_dewpoint_spread',
                'passed': passed,
                'severity': severity,
                'actual_value': value,
                'expected_range_min': MIN_DEWPOINT_DEPRESSION,
                'expected_range_max': MAX_DEWPOINT_DEPRESSION,
            })

        # Check 2: Wind-Pressure gradient (if we have gradient)
        if 'wind_speed_10m' in forecast_data:
            mslp_grad = forecast_data.get('mslp_gradient')
            passed, severity, value = self.check_wind_pressure_gradient(
                model_name, valid_time, region,
                forecast_data['wind_speed_10m'],
                mslp_grad
            )
            if mslp_grad is not None:
                results.append({
                    'check_name': 'wind_pressure_gradient',
                    'passed': passed,
                    'severity': severity,
                    'actual_value': value,
                    'expected_range_min': 0.0,
                    'expected_range_max': 30.0,
                })

        # Check 3: CAPE-CIN balance
        if 'cape' in forecast_data:
            cin = forecast_data.get('cin')
            passed, severity, value = self.check_cape_cin_balance(
                model_name, valid_time, region,
                forecast_data['cape'],
                cin
            )
            results.append({
                'check_name': 'cape_cin_balance',
                'passed': passed,
                'severity': severity,
                'actual_value': value,
                'expected_range_min': MIN_CAPE,
                'expected_range_max': EXTREME_CAPE,
            })

        # Check 4: Precipitation-Temperature
        if 'temperature_2m' in forecast_data and 'precipitation_1hr' in forecast_data:
            passed, severity, value = self.check_precip_temperature(
                model_name, valid_time, region,
                forecast_data['temperature_2m'],
                forecast_data['precipitation_1hr']
            )
            results.append({
                'check_name': 'precip_temperature',
                'passed': passed,
                'severity': severity,
                'actual_value': value,
                'expected_range_min': MIN_TEMP_FOR_PRECIP,
                'expected_range_max': MAX_TEMP_FOR_PRECIP,
            })

        # Check 5: Wave-Wind consistency
        if 'significant_wave_height' in forecast_data and 'wind_speed_10m' in forecast_data:
            passed, severity, value = self.check_wave_wind_consistency(
                model_name, valid_time, region,
                forecast_data['significant_wave_height'],
                forecast_data['wind_speed_10m']
            )
            results.append({
                'check_name': 'wave_wind_consistency',
                'passed': passed,
                'severity': severity,
                'actual_value': value,
                'expected_range_min': 0.0,
                'expected_range_max': WIND_WAVE_RATIO,
            })

        # Check 6: Visibility-Humidity
        if 'visibility' in forecast_data:
            rh = forecast_data.get('relative_humidity')
            passed, severity, value = self.check_visibility_humidity(
                model_name, valid_time, region,
                forecast_data['visibility'],
                rh
            )
            if rh is not None:
                results.append({
                    'check_name': 'visibility_humidity',
                    'passed': passed,
                    'severity': severity,
                    'actual_value': value,
                    'expected_range_min': MIN_VISIBILITY,
                    'expected_range_max': 100000.0,
                })

        return results

    def compute_consistency_score(
        self,
        model_name: str,
        valid_time: datetime,
        region: str
    ) -> float:
        """
        Compute overall physical consistency score for a model forecast.

        Score = weighted fraction of checks passed.
        Weights: severe=3, moderate=2, minor=1

        Args:
            model_name: Model identifier
            valid_time: Valid time of forecast
            region: Region identifier

        Returns:
            Consistency score (0-1, higher is better)
        """
        # Query all forecast variables for this model/time/region
        forecast_data = self._get_forecast_data(model_name, valid_time, region)

        if not forecast_data:
            return 1.0  # No data to check, assume OK

        # Run all checks
        check_results = self.run_all_checks(model_name, valid_time, region, forecast_data)

        if not check_results:
            return 1.0

        # Store individual check results
        for check in check_results:
            self._store_check_result(model_name, valid_time, region, check)

        # Compute weighted score
        total_weight = 0
        passed_weight = 0

        for check in check_results:
            if check['severity'] == 'severe':
                weight = 3
            elif check['severity'] == 'moderate':
                weight = 2
            elif check['severity'] == 'minor':
                weight = 1
            else:
                weight = 1

            total_weight += weight
            if check['passed']:
                passed_weight += weight

        score = passed_weight / total_weight if total_weight > 0 else 1.0
        return score

    def _get_forecast_data(
        self,
        model_name: str,
        valid_time: datetime,
        region: str
    ) -> Dict[str, float]:
        """Get all forecast variables for a model at a specific time/region."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all variables for this model/time
                    # Note: We're simplifying region matching for now
                    cur.execute("""
                        SELECT variable, AVG(value) as avg_value
                        FROM model_forecasts
                        WHERE model_name = %s
                          AND valid_time = %s
                          AND lead_time_hours > 0
                        GROUP BY variable
                    """, (model_name, valid_time))

                    rows = cur.fetchall()
                    return {var: float(val) for var, val in rows if val is not None}

        except Exception as e:
            logger.error(f"Failed to get forecast data: {e}")
            return {}

    def _store_check_result(
        self,
        model_name: str,
        valid_time: datetime,
        region: str,
        check: Dict
    ) -> None:
        """Store a physical consistency check result."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO physical_consistency_checks
                        (model_name, valid_time, region, check_name, passed,
                         expected_range_min, expected_range_max, actual_value, severity)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        model_name, valid_time, region,
                        check['check_name'], check['passed'],
                        check['expected_range_min'], check['expected_range_max'],
                        check['actual_value'], check['severity']
                    ))
                    conn.commit()

        except Exception as e:
            logger.error(f"Failed to store check result: {e}")

    def run_for_all(self, hours_back: int = 6) -> Dict[str, int]:
        """
        Run physical consistency checks for all recent forecasts.

        Args:
            hours_back: How many hours back to process

        Returns:
            Dictionary with processing statistics
        """
        logger.info(f"Running physical consistency checks for last {hours_back} hours")

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(hours=hours_back)

        stats = {
            'processed': 0,
            'failed': 0,
            'total_checks': 0,
            'checks_passed': 0,
        }

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all unique model/valid_time combinations
                    cur.execute("""
                        SELECT DISTINCT model_name, valid_time
                        FROM model_forecasts
                        WHERE valid_time BETWEEN %s AND %s
                          AND lead_time_hours > 0
                        ORDER BY valid_time DESC
                    """, (start_time, end_time))

                    combinations = cur.fetchall()

            logger.info(f"Found {len(combinations)} model/time combinations to check")

            # Process each combination
            regions = ['southern_ca', 'colorado', 'great_lakes', 'gulf_coast', 'pacific_nw']

            for model_name, valid_time in combinations:
                for region in regions:
                    try:
                        score = self.compute_consistency_score(model_name, valid_time, region)
                        stats['processed'] += 1

                        logger.debug(
                            f"Consistency score: {model_name} @ {valid_time} in {region}: {score:.2f}"
                        )

                    except Exception as e:
                        logger.error(f"Failed to check {model_name} @ {valid_time}: {e}")
                        stats['failed'] += 1

        except Exception as e:
            logger.error(f"Failed to run consistency checks: {e}")

        logger.success(
            f"Physical consistency checks complete: processed={stats['processed']}, "
            f"failed={stats['failed']}"
        )

        return stats


def main():
    """CLI entry point."""
    import argparse

    parser = argparse.ArgumentParser(description='Run physical consistency checks')
    parser.add_argument('--hours-back', type=int, default=6,
                       help='Hours to look back (default: 6)')
    args = parser.parse_args()

    checker = PhysicalConsistencyChecker()
    stats = checker.run_for_all(hours_back=args.hours_back)

    logger.info(f"Complete: {stats}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
