#!/usr/bin/env python3
"""
Weather Regime Detector

Automatically classifies current atmospheric regime from model analysis fields.
Model skill varies dramatically by regime - this is one of the most powerful
features for situational model recommendation.

Regimes:
- convective: High CAPE, unstable atmosphere
- frontal: Strong pressure gradients, baroclinic
- marine_layer: Marine stratus, SoCal specific
- heat_dome: High pressure ridge, temperature anomaly
- tropical: Tropical cyclone influence
- quiescent: Calm, stable conditions
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, List
import numpy as np
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection


# Regime detection thresholds
CAPE_CONVECTIVE_THRESHOLD = 1500.0  # J/kg
CAPE_MINIMAL_THRESHOLD = 500.0
WIND_SPEED_THRESHOLD = 5.0  # m/s
MSLP_GRADIENT_FRONTAL_THRESHOLD = 2.0  # hPa/degree
PWAT_FRONTAL_THRESHOLD = 20.0  # mm
TEMP_ANOMALY_HEAT_DOME = 8.0  # °C above climatology
MSLP_GRADIENT_CALM = 0.5  # hPa/degree
WIND_SPEED_CALM = 8.0  # m/s
TROPICAL_CYCLONE_DISTANCE_KM = 1000.0


class RegimeDetector:
    """Detect current weather regime from model analysis."""

    def __init__(self):
        """Initialize regime detector."""
        logger.info("RegimeDetector initialized")

    def detect_regime(
        self,
        region: str,
        valid_time: datetime
    ) -> Optional[Dict]:
        """
        Detect weather regime for a region at a specific time.

        Args:
            region: Region identifier
            valid_time: Time to detect regime for

        Returns:
            Dictionary with regime, confidence, and metadata
        """
        # Get consensus values or best available model analysis
        analysis_data = self._get_analysis_data(region, valid_time)

        if not analysis_data:
            logger.warning(f"No analysis data available for {region} @ {valid_time}")
            return None

        # Extract key variables with defaults
        cape = analysis_data.get('cape', 0.0)
        wind_speed = analysis_data.get('wind_speed_10m', 0.0)
        mslp_gradient = analysis_data.get('mslp_gradient', 0.0)
        pwat = analysis_data.get('precipitable_water', 0.0)
        temp_2m = analysis_data.get('temperature_2m', 273.15)
        precip = analysis_data.get('total_precipitation', 0.0)

        # Calculate temperature anomaly (rough approximation using recent 30-day avg)
        temp_anomaly = self._calculate_temp_anomaly(region, valid_time, temp_2m)

        # Detect tropical cyclone proximity
        tropical_cyclone_nearby = self._check_tropical_cyclone_proximity(region, valid_time)

        # Apply regime detection rules
        regime, confidence = self._classify_regime(
            region=region,
            cape=cape,
            wind_speed=wind_speed,
            mslp_gradient=mslp_gradient,
            pwat=pwat,
            temp_anomaly=temp_anomaly,
            tropical_cyclone_nearby=tropical_cyclone_nearby
        )

        result = {
            'valid_time': valid_time,
            'region': region,
            'regime': regime,
            'confidence': confidence,
            'cape': cape,
            'temp_anomaly': temp_anomaly,
            'mslp_gradient': mslp_gradient,
        }

        # Store result
        self._store_regime(result)

        logger.debug(f"Regime detected: {region} @ {valid_time}: {regime} (confidence={confidence:.2f})")

        return result

    def _get_analysis_data(
        self,
        region: str,
        valid_time: datetime
    ) -> Dict[str, float]:
        """
        Get analysis data for regime detection.

        Prefer HRRR for CONUS regions, GFS for others.
        Use lead_time_hours = 0 (analysis) or recent forecast if no analysis.
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Determine preferred model
                    if region in ['southern_ca', 'colorado']:
                        preferred_models = ['HRRR', 'GFS_0.25', 'NAM']
                    else:
                        preferred_models = ['GFS_0.25', 'HRRR', 'NAM']

                    # Try each model in order
                    for model_name in preferred_models:
                        # Get all available variables for this model/time
                        # Allow some time tolerance (±1 hour)
                        time_min = valid_time - timedelta(hours=1)
                        time_max = valid_time + timedelta(hours=1)

                        cur.execute("""
                            SELECT variable, AVG(value) as avg_value
                            FROM model_forecasts
                            WHERE model_name = %s
                              AND valid_time BETWEEN %s AND %s
                              AND lead_time_hours <= 3
                            GROUP BY variable
                        """, (model_name, time_min, time_max))

                        rows = cur.fetchall()

                        if rows:
                            data = {var: float(val) for var, val in rows if val is not None}
                            if data:
                                logger.debug(f"Using {model_name} analysis for {region}")
                                return data

            # No data found
            return {}

        except Exception as e:
            logger.error(f"Failed to get analysis data: {e}")
            return {}

    def _calculate_temp_anomaly(
        self,
        region: str,
        valid_time: datetime,
        current_temp: float
    ) -> float:
        """
        Calculate temperature anomaly vs climatology.

        For now, use simple 30-day rolling average as "climatology".
        In production, use proper climatological normals.
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get 30-day average temperature for this region
                    start_time = valid_time - timedelta(days=30)

                    cur.execute("""
                        SELECT AVG(value)
                        FROM model_forecasts
                        WHERE variable = 'temperature_2m'
                          AND valid_time BETWEEN %s AND %s
                          AND lead_time_hours = 0
                    """, (start_time, valid_time))

                    row = cur.fetchone()
                    if row and row[0]:
                        climatology = float(row[0])
                        # Convert Kelvin to Celsius for anomaly
                        return (current_temp - climatology)

            return 0.0

        except Exception:
            return 0.0

    def _check_tropical_cyclone_proximity(
        self,
        region: str,
        valid_time: datetime
    ) -> bool:
        """
        Check if a tropical cyclone is within 1000km of the region.

        For now, return False (requires tropical cyclone tracking database).
        TODO: Integrate with NHC/JTWC tropical cyclone database.
        """
        # Placeholder - would query tropical cyclone positions
        return False

    def _classify_regime(
        self,
        region: str,
        cape: float,
        wind_speed: float,
        mslp_gradient: float,
        pwat: float,
        temp_anomaly: float,
        tropical_cyclone_nearby: bool
    ) -> tuple:
        """
        Classify weather regime based on atmospheric conditions.

        Returns:
            (regime, confidence)
        """
        # Rule-based classification
        # Order matters - more specific regimes first

        # Tropical regime (highest priority)
        if tropical_cyclone_nearby and cape > CAPE_MINIMAL_THRESHOLD:
            return ('tropical', 0.95)

        # Convective regime
        if cape > CAPE_CONVECTIVE_THRESHOLD and wind_speed > WIND_SPEED_THRESHOLD:
            return ('convective', 0.90)

        # Frontal regime
        if mslp_gradient > MSLP_GRADIENT_FRONTAL_THRESHOLD and pwat > PWAT_FRONTAL_THRESHOLD:
            return ('frontal', 0.85)

        # Heat dome
        if temp_anomaly > TEMP_ANOMALY_HEAT_DOME and mslp_gradient < MSLP_GRADIENT_CALM:
            return ('heat_dome', 0.80)

        # Marine layer (Southern California specific)
        if region == 'southern_ca' and wind_speed < WIND_SPEED_CALM and temp_anomaly < 0:
            return ('marine_layer', 0.75)

        # Quiescent (default)
        return ('quiescent', 0.70)

    def _store_regime(self, regime_data: Dict) -> None:
        """Store regime detection result in database."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO weather_regimes
                        (valid_time, region, regime, confidence,
                         cape, temp_anomaly, mslp_gradient)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (valid_time, region)
                        DO UPDATE SET
                            regime = EXCLUDED.regime,
                            confidence = EXCLUDED.confidence,
                            cape = EXCLUDED.cape,
                            temp_anomaly = EXCLUDED.temp_anomaly,
                            mslp_gradient = EXCLUDED.mslp_gradient,
                            created_at = NOW()
                    """, (
                        regime_data['valid_time'],
                        regime_data['region'],
                        regime_data['regime'],
                        regime_data['confidence'],
                        regime_data['cape'],
                        regime_data['temp_anomaly'],
                        regime_data['mslp_gradient'],
                    ))
                    conn.commit()

        except Exception as e:
            logger.error(f"Failed to store regime: {e}")

    def run_for_all(self, hours_back: int = 6) -> Dict[str, int]:
        """
        Run regime detection for all recent time periods and regions.

        Args:
            hours_back: How many hours back to process

        Returns:
            Dictionary with processing statistics
        """
        logger.info(f"Running regime detection for last {hours_back} hours")

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(hours=hours_back)

        stats = {
            'processed': 0,
            'failed': 0,
            'no_data': 0,
        }

        # Define regions
        regions = ['southern_ca', 'colorado', 'great_lakes', 'gulf_coast', 'pacific_nw']

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get unique valid times from recent forecasts
                    cur.execute("""
                        SELECT DISTINCT valid_time
                        FROM model_forecasts
                        WHERE valid_time BETWEEN %s AND %s
                          AND lead_time_hours <= 3
                        ORDER BY valid_time DESC
                    """, (start_time, end_time))

                    valid_times = [row[0] for row in cur.fetchall()]

            logger.info(f"Found {len(valid_times)} time periods to process")

            # Process each region/time combination
            for valid_time in valid_times:
                for region in regions:
                    try:
                        result = self.detect_regime(region, valid_time)

                        if result is None:
                            stats['no_data'] += 1
                        else:
                            stats['processed'] += 1

                    except Exception as e:
                        logger.error(f"Failed to detect regime for {region} @ {valid_time}: {e}")
                        stats['failed'] += 1

        except Exception as e:
            logger.error(f"Failed to run regime detection: {e}")

        logger.success(
            f"Regime detection complete: processed={stats['processed']}, "
            f"no_data={stats['no_data']}, failed={stats['failed']}"
        )

        return stats


def main():
    """CLI entry point."""
    import argparse

    parser = argparse.ArgumentParser(description='Detect weather regimes')
    parser.add_argument('--hours-back', type=int, default=6,
                       help='Hours to look back (default: 6)')
    args = parser.parse_args()

    detector = RegimeDetector()
    stats = detector.run_for_all(hours_back=args.hours_back)

    logger.info(f"Complete: {stats}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
