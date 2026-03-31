#!/usr/bin/env python3
"""
Ensemble Consensus Calculator

Computes inter-model spread, identifies outliers, and calculates ensemble
consensus for each valid_time/variable/region/lead_time combination.

High inter-model spread indicates forecast uncertainty and should lower
confidence in any single model recommendation.
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any
import numpy as np
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection


class EnsembleConsensus:
    """Calculate ensemble consensus and inter-model spread."""

    def __init__(self):
        """Initialize ensemble consensus calculator."""
        logger.info("EnsembleConsensus initialized")

    def compute_consensus(
        self,
        variable: str,
        region: str,
        valid_time: datetime,
        lead_time_hours: int
    ) -> Optional[Dict[str, Any]]:
        """
        Compute consensus statistics for all models at this forecast situation.

        Args:
            variable: Weather variable name
            region: Region identifier
            valid_time: Valid time of forecast
            lead_time_hours: Forecast lead time in hours

        Returns:
            Dictionary with consensus statistics or None if insufficient data
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Query all model forecasts for this situation
                    # Allow some spatial tolerance within region
                    query = """
                        SELECT model_name, value
                        FROM model_forecasts
                        WHERE variable = %s
                          AND valid_time = %s
                          AND lead_time_hours = %s
                          AND value IS NOT NULL
                    """
                    cur.execute(query, (variable, valid_time, lead_time_hours))
                    rows = cur.fetchall()

            if len(rows) < 2:
                return None

            # Extract model values
            model_values = {model: value for model, value in rows}
            values = np.array(list(model_values.values()))

            # Compute consensus statistics
            consensus_mean = float(np.mean(values))
            consensus_std = float(np.std(values))
            n_models = len(values)

            # Identify outliers (> 2 sigma from mean)
            outlier_models = []
            if consensus_std > 0:
                for model, value in model_values.items():
                    z_score = abs(value - consensus_mean) / consensus_std
                    if z_score > 2.0:
                        outlier_models.append({
                            'model': model,
                            'value': float(value),
                            'z_score': float(z_score)
                        })

            # Get GEFS internal ensemble spread if available
            gefs_spread = self._get_gefs_spread(variable, valid_time, lead_time_hours)

            # Store result
            consensus_data = {
                'valid_time': valid_time,
                'region': region,
                'variable': variable,
                'lead_time_hours': lead_time_hours,
                'consensus_mean': consensus_mean,
                'consensus_std': consensus_std,
                'n_models': n_models,
                'outlier_models': outlier_models,
                'gefs_spread': gefs_spread,
                'physical_consistency_score': None,  # Will be filled by PhysicalConsistencyChecker
            }

            self._store_consensus(consensus_data)

            logger.debug(
                f"Consensus computed: {variable} @ {valid_time} +{lead_time_hours}h: "
                f"mean={consensus_mean:.2f}, std={consensus_std:.2f}, n={n_models}"
            )

            return consensus_data

        except Exception as e:
            logger.error(f"Failed to compute consensus: {e}")
            return None

    def _get_gefs_spread(
        self,
        variable: str,
        valid_time: datetime,
        lead_time_hours: int
    ) -> Optional[float]:
        """
        Get GEFS internal ensemble spread if available.

        GEFS provides ensemble spread as a separate variable.
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Look for GEFS spread variable
                    spread_var = f"{variable}_spread"
                    cur.execute("""
                        SELECT value
                        FROM model_forecasts
                        WHERE model_name = 'GEFS'
                          AND variable = %s
                          AND valid_time = %s
                          AND lead_time_hours = %s
                        LIMIT 1
                    """, (spread_var, valid_time, lead_time_hours))

                    row = cur.fetchone()
                    if row:
                        return float(row[0])

            return None

        except Exception:
            return None

    def _store_consensus(self, consensus_data: Dict[str, Any]) -> None:
        """Store consensus data in database."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Convert outlier_models to JSONB
                    import json
                    outlier_json = json.dumps(consensus_data['outlier_models'])

                    # Upsert consensus
                    cur.execute("""
                        INSERT INTO ensemble_consensus
                        (valid_time, region, variable, lead_time_hours,
                         consensus_mean, consensus_std, n_models,
                         outlier_models, gefs_spread, physical_consistency_score)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (valid_time, region, variable, lead_time_hours)
                        DO UPDATE SET
                            consensus_mean = EXCLUDED.consensus_mean,
                            consensus_std = EXCLUDED.consensus_std,
                            n_models = EXCLUDED.n_models,
                            outlier_models = EXCLUDED.outlier_models,
                            gefs_spread = EXCLUDED.gefs_spread,
                            physical_consistency_score = EXCLUDED.physical_consistency_score,
                            computed_at = NOW()
                    """, (
                        consensus_data['valid_time'],
                        consensus_data['region'],
                        consensus_data['variable'],
                        consensus_data['lead_time_hours'],
                        consensus_data['consensus_mean'],
                        consensus_data['consensus_std'],
                        consensus_data['n_models'],
                        outlier_json,
                        consensus_data['gefs_spread'],
                        consensus_data['physical_consistency_score'],
                    ))
                    conn.commit()

        except Exception as e:
            logger.error(f"Failed to store consensus: {e}")

    def run_for_all(self, hours_back: int = 6) -> Dict[str, int]:
        """
        Run consensus calculation for all recent forecasts.

        Args:
            hours_back: How many hours back to process

        Returns:
            Dictionary with processing statistics
        """
        logger.info(f"Running ensemble consensus for last {hours_back} hours")

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(hours=hours_back)

        stats = {
            'processed': 0,
            'failed': 0,
            'no_data': 0,
        }

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all unique valid_time/variable/lead_time combinations
                    cur.execute("""
                        SELECT DISTINCT valid_time, variable, lead_time_hours
                        FROM model_forecasts
                        WHERE valid_time BETWEEN %s AND %s
                          AND lead_time_hours > 0
                        ORDER BY valid_time DESC
                    """, (start_time, end_time))

                    combinations = cur.fetchall()

            logger.info(f"Found {len(combinations)} forecast combinations to process")

            # Process each combination
            # For now, use a simple region classification (we'll improve this)
            regions = ['southern_ca', 'colorado', 'great_lakes', 'gulf_coast', 'pacific_nw']

            for valid_time, variable, lead_time_hours in combinations:
                for region in regions:
                    result = self.compute_consensus(
                        variable=variable,
                        region=region,
                        valid_time=valid_time,
                        lead_time_hours=lead_time_hours
                    )

                    if result is None:
                        stats['no_data'] += 1
                    else:
                        stats['processed'] += 1

        except Exception as e:
            logger.error(f"Failed to run consensus for all: {e}")
            stats['failed'] += 1

        logger.success(
            f"Ensemble consensus complete: processed={stats['processed']}, "
            f"no_data={stats['no_data']}, failed={stats['failed']}"
        )

        return stats


def main():
    """CLI entry point."""
    import argparse

    parser = argparse.ArgumentParser(description='Compute ensemble consensus')
    parser.add_argument('--hours-back', type=int, default=6,
                       help='Hours to look back (default: 6)')
    args = parser.parse_args()

    calculator = EnsembleConsensus()
    stats = calculator.run_for_all(hours_back=args.hours_back)

    logger.info(f"Complete: {stats}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
