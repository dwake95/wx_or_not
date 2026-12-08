#!/usr/bin/env python3
"""
SUPERSEDED 2026-12-07 by scripts/build_feature_store.py. Not in cron; no
callers. Kept for reference only -- do not wire it back up without fixing the
three reasons it was replaced.

1. Its label comes from verification_scores, where models are compared
   whenever each happens to have data, so a model is credited for being
   available rather than for being accurate. The lattice compares only cases
   where every member is present.
2. Its rolling-skill features read the model_performance snapshot, which is
   computed over all history including time after the forecast was issued.
   Training on it teaches the selector to use scores it will not have.
3. It loops in Python and issues roughly ten queries per sample. Against
   37.8 M lattice cases that is ~380 M round trips, which is why it was only
   ever run over a few hours of data.

Original docstring follows.

Feature Engineering Pipeline

Builds training samples from verification scores by joining with:
- Climate indices (ENSO, PDO, MJO)
- Ensemble consensus and spread
- Weather regimes
- Rolling model performance metrics
- Physical consistency scores

Also computes and maintains rolling performance statistics in model_performance table.
"""
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Any
import json
import numpy as np
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection


# Season mapping
def get_season(month: int) -> str:
    """Map month to meteorological season."""
    if month in (12, 1, 2):
        return 'winter'
    elif month in (3, 4, 5):
        return 'spring'
    elif month in (6, 7, 8):
        return 'summer'
    else:
        return 'fall'


class FeaturePipeline:
    """Feature engineering pipeline for ML training."""

    def __init__(self):
        """Initialize feature pipeline."""
        logger.info("FeaturePipeline initialized")

    def build_training_samples(self, hours_back: int = 168) -> Dict[str, int]:
        """
        Build training samples from verification scores.

        For each verification event:
        1. Get valid_time, region, variable, lead_time_hours, model_name, error
        2. Join with climate_indices for ENSO, PDO, MJO
        3. Join with ensemble_consensus for spread values
        4. Join with weather_regimes for regime
        5. Get model_performance rolling MAEs for all models
        6. Get physical_consistency scores for all models
        7. Find best model (lowest MAE) at this valid_time/variable/region/lead_time
        8. Build training sample row, insert into training_samples

        Args:
            hours_back: Hours to look back for verification scores

        Returns:
            Statistics dictionary
        """
        logger.info(f"Building training samples from last {hours_back} hours of verification")

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(hours=hours_back)

        stats = {
            'processed': 0,
            'failed': 0,
            'skipped': 0,
        }

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all verification scores in the time window
                    cur.execute("""
                        SELECT
                            valid_time, location_lat, location_lon,
                            variable, lead_time_hours,
                            model_name, absolute_error
                        FROM verification_scores
                        WHERE valid_time BETWEEN %s AND %s
                          AND absolute_error IS NOT NULL
                        ORDER BY valid_time
                    """, (start_time, end_time))

                    verifications = cur.fetchall()

            logger.info(f"Found {len(verifications)} verification scores to process")

            # Group verifications by (valid_time, region, variable, lead_time_hours)
            grouped = {}
            for valid_time, lat, lon, variable, lead_time, model_name, error in verifications:
                # Classify region
                region = self._classify_region(lat, lon)

                key = (valid_time, region, variable, lead_time)
                if key not in grouped:
                    grouped[key] = []

                grouped[key].append({
                    'model_name': model_name,
                    'absolute_error': error,
                })

            logger.info(f"Grouped into {len(grouped)} unique forecast situations")

            # Build training sample for each group
            for (valid_time, region, variable, lead_time), model_errors in grouped.items():
                try:
                    # Skip if we don't have enough models
                    if len(model_errors) < 2:
                        stats['skipped'] += 1
                        continue

                    # Find best and second-best models
                    sorted_models = sorted(model_errors, key=lambda x: x['absolute_error'])
                    best_model = sorted_models[0]['model_name']
                    best_model_mae = sorted_models[0]['absolute_error']
                    second_best_model = sorted_models[1]['model_name']
                    second_best_mae = sorted_models[1]['absolute_error']
                    margin = second_best_mae - best_model_mae

                    # Get climate indices
                    climate_data = self._get_climate_indices(valid_time)

                    # Get ensemble consensus
                    consensus_data = self._get_ensemble_consensus(
                        valid_time, region, variable, lead_time
                    )

                    # Get weather regime
                    regime = self._get_weather_regime(valid_time, region)

                    # Get rolling performance for all models
                    model_mae_7d = {}
                    model_mae_30d = {}
                    model_rank_7d = {}

                    for model_info in model_errors:
                        model_name = model_info['model_name']
                        perf = self._get_model_performance(
                            model_name, variable, region, lead_time
                        )
                        if perf:
                            model_mae_7d[model_name] = perf.get('mae_7d', 0.0)
                            model_mae_30d[model_name] = perf.get('mae_30d', 0.0)
                            model_rank_7d[model_name] = perf.get('rank_7d', 0)

                    # Get physical consistency scores
                    physical_consistency = {}
                    for model_info in model_errors:
                        model_name = model_info['model_name']
                        score = self._get_physical_consistency_score(
                            model_name, valid_time, region
                        )
                        if score is not None:
                            physical_consistency[model_name] = score

                    # Build training sample
                    sample = {
                        'valid_time': valid_time,
                        'region': region,
                        'variable': variable,
                        'lead_time_hours': lead_time,
                        'season': get_season(valid_time.month),
                        'month': valid_time.month,
                        'enso_phase': climate_data.get('enso_phase', 0.0),
                        'pdo_phase': climate_data.get('pdo_phase', 0.0),
                        'mjo_phase': climate_data.get('mjo_phase', 0),
                        'mjo_amplitude': climate_data.get('mjo_amplitude', 0.0),
                        'weather_regime': regime,
                        'ensemble_spread': consensus_data.get('consensus_std', 0.0),
                        'inter_model_spread': consensus_data.get('consensus_std', 0.0),
                        'n_models_available': len(model_errors),
                        'gefs_spread': consensus_data.get('gefs_spread'),
                        'model_mae_7d': json.dumps(model_mae_7d) if model_mae_7d else None,
                        'model_mae_30d': json.dumps(model_mae_30d) if model_mae_30d else None,
                        'model_rank_7d': json.dumps(model_rank_7d) if model_rank_7d else None,
                        'physical_consistency': json.dumps(physical_consistency) if physical_consistency else None,
                        'best_model': best_model,
                        'best_model_mae': best_model_mae,
                        'second_best_model': second_best_model,
                        'margin': margin,
                    }

                    # Store training sample
                    self._store_training_sample(sample)
                    stats['processed'] += 1

                except Exception as e:
                    logger.error(f"Failed to build training sample: {e}")
                    stats['failed'] += 1

        except Exception as e:
            logger.error(f"Failed to build training samples: {e}")

        logger.success(
            f"Training sample generation complete: processed={stats['processed']}, "
            f"skipped={stats['skipped']}, failed={stats['failed']}"
        )

        return stats

    def compute_rolling_performance(self) -> Dict[str, int]:
        """
        Compute rolling performance metrics for all models.

        For each model/variable/region/lead_time combination:
        - Compute 7d, 30d, 90d rolling MAE, RMSE, bias
        - Compute skill score vs persistence/climatology
        - Compute rank among all models
        - Upsert into model_performance table

        Returns:
            Statistics dictionary
        """
        logger.info("Computing rolling performance metrics")

        stats = {
            'processed': 0,
            'failed': 0,
        }

        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all unique model/variable/region/lead_time combinations
                    cur.execute("""
                        SELECT DISTINCT
                            model_name, variable, lead_time_hours,
                            location_lat, location_lon
                        FROM verification_scores
                        WHERE valid_time >= NOW() - INTERVAL '90 days'
                    """)

                    combinations = cur.fetchall()

            logger.info(f"Found {len(combinations)} combinations to compute")

            for model_name, variable, lead_time, lat, lon in combinations:
                try:
                    region = self._classify_region(lat, lon)

                    # Compute metrics for different windows
                    metrics = {}

                    for window_days, suffix in [(7, '7d'), (30, '30d'), (90, '90d')]:
                        window_metrics = self._compute_window_metrics(
                            model_name, variable, region, lead_time, window_days
                        )
                        for key, value in window_metrics.items():
                            metrics[f"{key}_{suffix}"] = value

                    # Compute rank (within 7d window)
                    rank = self._compute_model_rank(
                        model_name, variable, region, lead_time, window_days=7
                    )
                    metrics['rank_7d'] = rank

                    # Store in model_performance table
                    self._store_model_performance(
                        model_name, variable, region, lead_time, metrics
                    )

                    stats['processed'] += 1

                except Exception as e:
                    logger.error(f"Failed to compute performance for {model_name}/{variable}: {e}")
                    stats['failed'] += 1

        except Exception as e:
            logger.error(f"Failed to compute rolling performance: {e}")

        logger.success(
            f"Rolling performance computation complete: processed={stats['processed']}, "
            f"failed={stats['failed']}"
        )

        return stats

    def _classify_region(self, lat: float, lon: float) -> str:
        """Classify a lat/lon point into one of the defined regions."""
        region_bounds = {
            'southern_ca': (30.0, 36.0, -122.0, -114.0),
            'colorado': (37.0, 42.0, -110.0, -104.0),
            'great_lakes': (40.0, 48.0, -92.0, -78.0),
            'gulf_coast': (26.0, 32.0, -98.0, -87.0),
            'pacific_nw': (43.0, 50.0, -128.0, -120.0),
        }
        for name, (lat_min, lat_max, lon_min, lon_max) in region_bounds.items():
            if lat_min <= lat <= lat_max and lon_min <= lon <= lon_max:
                return name
        return 'southern_ca'  # default

    def _get_climate_indices(self, valid_time: datetime) -> Dict[str, float]:
        """Get climate indices for a specific date."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT index_name, value
                        FROM climate_indices
                        WHERE year = %s AND month = %s
                    """, (valid_time.year, valid_time.month))

                    rows = cur.fetchall()
                    indices = {name: float(value) for name, value in rows}

                    return {
                        'enso_phase': indices.get('enso_nino34', 0.0),
                        'pdo_phase': indices.get('pdo', 0.0),
                        'mjo_phase': int(indices.get('mjo_phase', 0)),
                        'mjo_amplitude': indices.get('mjo_amplitude', 0.0),
                    }

        except Exception:
            return {
                'enso_phase': 0.0,
                'pdo_phase': 0.0,
                'mjo_phase': 0,
                'mjo_amplitude': 0.0,
            }

    def _get_ensemble_consensus(
        self,
        valid_time: datetime,
        region: str,
        variable: str,
        lead_time: int
    ) -> Dict[str, float]:
        """Get ensemble consensus data."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT consensus_mean, consensus_std, gefs_spread
                        FROM ensemble_consensus
                        WHERE valid_time = %s
                          AND region = %s
                          AND variable = %s
                          AND lead_time_hours = %s
                    """, (valid_time, region, variable, lead_time))

                    row = cur.fetchone()
                    if row:
                        return {
                            'consensus_mean': float(row[0]) if row[0] else 0.0,
                            'consensus_std': float(row[1]) if row[1] else 0.0,
                            'gefs_spread': float(row[2]) if row[2] else None,
                        }

            return {}

        except Exception:
            return {}

    def _get_weather_regime(self, valid_time: datetime, region: str) -> Optional[str]:
        """Get weather regime."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Allow some time tolerance
                    time_min = valid_time - timedelta(hours=3)
                    time_max = valid_time + timedelta(hours=3)

                    cur.execute("""
                        SELECT regime
                        FROM weather_regimes
                        WHERE region = %s
                          AND valid_time BETWEEN %s AND %s
                        ORDER BY ABS(EXTRACT(EPOCH FROM (valid_time - %s)))
                        LIMIT 1
                    """, (region, time_min, time_max, valid_time))

                    row = cur.fetchone()
                    if row:
                        return row[0]

            return 'quiescent'  # default

        except Exception:
            return 'quiescent'

    def _get_model_performance(
        self,
        model_name: str,
        variable: str,
        region: str,
        lead_time: int
    ) -> Optional[Dict[str, float]]:
        """Get rolling performance metrics for a model."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT mae_7d, mae_30d, rmse_7d, bias_7d, rank_7d
                        FROM model_performance
                        WHERE model_name = %s
                          AND variable = %s
                          AND region = %s
                          AND lead_time_hours = %s
                        ORDER BY computed_at DESC
                        LIMIT 1
                    """, (model_name, variable, region, lead_time))

                    row = cur.fetchone()
                    if row:
                        return {
                            'mae_7d': float(row[0]) if row[0] else 0.0,
                            'mae_30d': float(row[1]) if row[1] else 0.0,
                            'rmse_7d': float(row[2]) if row[2] else 0.0,
                            'bias_7d': float(row[3]) if row[3] else 0.0,
                            'rank_7d': int(row[4]) if row[4] else 0,
                        }

            return None

        except Exception:
            return None

    def _get_physical_consistency_score(
        self,
        model_name: str,
        valid_time: datetime,
        region: str
    ) -> Optional[float]:
        """Get physical consistency score for a model."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all checks for this model/time/region
                    time_min = valid_time - timedelta(hours=3)
                    time_max = valid_time + timedelta(hours=3)

                    cur.execute("""
                        SELECT passed, severity
                        FROM physical_consistency_checks
                        WHERE model_name = %s
                          AND region = %s
                          AND valid_time BETWEEN %s AND %s
                    """, (model_name, region, time_min, time_max))

                    rows = cur.fetchall()

                    if not rows:
                        return None

                    # Compute weighted score
                    total_weight = 0
                    passed_weight = 0

                    for passed, severity in rows:
                        if severity == 'severe':
                            weight = 3
                        elif severity == 'moderate':
                            weight = 2
                        else:
                            weight = 1

                        total_weight += weight
                        if passed:
                            passed_weight += weight

                    return passed_weight / total_weight if total_weight > 0 else 1.0

        except Exception:
            return None

    def _compute_window_metrics(
        self,
        model_name: str,
        variable: str,
        region: str,
        lead_time: int,
        window_days: int
    ) -> Dict[str, float]:
        """Compute metrics over a time window."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT
                            AVG(absolute_error) as mae,
                            SQRT(AVG(squared_error)) as rmse,
                            AVG(error) as bias,
                            COUNT(*) as sample_count
                        FROM verification_scores
                        WHERE model_name = %s
                          AND variable = %s
                          AND lead_time_hours = %s
                          AND valid_time >= NOW() - INTERVAL '%s days'
                        GROUP BY model_name
                    """, (model_name, variable, lead_time, window_days))

                    row = cur.fetchone()
                    if row:
                        return {
                            'mae': float(row[0]) if row[0] else 0.0,
                            'rmse': float(row[1]) if row[1] else 0.0,
                            'bias': float(row[2]) if row[2] else 0.0,
                            'sample_count': int(row[3]) if row[3] else 0,
                        }

            return {}

        except Exception:
            return {}

    def _compute_model_rank(
        self,
        model_name: str,
        variable: str,
        region: str,
        lead_time: int,
        window_days: int
    ) -> int:
        """Compute rank of model among all models (1 = best)."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get MAE for all models, rank by ascending MAE
                    cur.execute("""
                        SELECT model_name, AVG(absolute_error) as mae
                        FROM verification_scores
                        WHERE variable = %s
                          AND lead_time_hours = %s
                          AND valid_time >= NOW() - INTERVAL '%s days'
                        GROUP BY model_name
                        ORDER BY mae ASC
                    """, (variable, lead_time, window_days))

                    rows = cur.fetchall()
                    for rank, (name, mae) in enumerate(rows, start=1):
                        if name == model_name:
                            return rank

            return 0

        except Exception:
            return 0

    def _store_training_sample(self, sample: Dict) -> None:
        """Store training sample in database."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO training_samples
                        (valid_time, region, variable, lead_time_hours,
                         season, month, enso_phase, pdo_phase, mjo_phase, mjo_amplitude,
                         weather_regime, ensemble_spread, inter_model_spread,
                         n_models_available, gefs_spread, model_mae_7d, model_mae_30d,
                         model_rank_7d, physical_consistency, best_model, best_model_mae,
                         second_best_model, margin)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s, %s, %s, %s)
                    """, (
                        sample['valid_time'], sample['region'], sample['variable'],
                        sample['lead_time_hours'], sample['season'], sample['month'],
                        sample['enso_phase'], sample['pdo_phase'], sample['mjo_phase'],
                        sample['mjo_amplitude'], sample['weather_regime'],
                        sample['ensemble_spread'], sample['inter_model_spread'],
                        sample['n_models_available'], sample['gefs_spread'],
                        sample['model_mae_7d'], sample['model_mae_30d'],
                        sample['model_rank_7d'], sample['physical_consistency'],
                        sample['best_model'], sample['best_model_mae'],
                        sample['second_best_model'], sample['margin']
                    ))
                    conn.commit()

        except Exception as e:
            logger.error(f"Failed to store training sample: {e}")

    def _store_model_performance(
        self,
        model_name: str,
        variable: str,
        region: str,
        lead_time: int,
        metrics: Dict[str, float]
    ) -> None:
        """Store model performance metrics."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO model_performance
                        (model_name, variable, region, lead_time_hours,
                         mae_7d, mae_30d, mae_90d, rmse_7d, bias_7d, rank_7d, sample_count_7d)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (model_name, variable, region, lead_time_hours, verification_type)
                        DO UPDATE SET
                            mae_7d = EXCLUDED.mae_7d,
                            mae_30d = EXCLUDED.mae_30d,
                            mae_90d = EXCLUDED.mae_90d,
                            rmse_7d = EXCLUDED.rmse_7d,
                            bias_7d = EXCLUDED.bias_7d,
                            rank_7d = EXCLUDED.rank_7d,
                            sample_count_7d = EXCLUDED.sample_count_7d,
                            computed_at = NOW()
                    """, (
                        model_name, variable, region, lead_time,
                        metrics.get('mae_7d'), metrics.get('mae_30d'), metrics.get('mae_90d'),
                        metrics.get('rmse_7d'), metrics.get('bias_7d'),
                        metrics.get('rank_7d'), metrics.get('sample_count_7d')
                    ))
                    conn.commit()

        except Exception as e:
            logger.error(f"Failed to store model performance: {e}")


def main():
    """CLI entry point."""
    import argparse

    parser = argparse.ArgumentParser(description='Run feature engineering pipeline')
    parser.add_argument('--compute-performance', action='store_true',
                       help='Compute rolling performance metrics')
    parser.add_argument('--build-samples', action='store_true',
                       help='Build training samples')
    parser.add_argument('--hours-back', type=int, default=168,
                       help='Hours to look back for training samples (default: 168)')
    args = parser.parse_args()

    pipeline = FeaturePipeline()

    if args.compute_performance:
        stats = pipeline.compute_rolling_performance()
        logger.info(f"Performance computation complete: {stats}")

    if args.build_samples:
        stats = pipeline.build_training_samples(hours_back=args.hours_back)
        logger.info(f"Training sample generation complete: {stats}")

    if not args.compute_performance and not args.build_samples:
        # Run both by default
        logger.info("Running both performance computation and training sample generation")
        perf_stats = pipeline.compute_rolling_performance()
        logger.info(f"Performance: {perf_stats}")

        sample_stats = pipeline.build_training_samples(hours_back=args.hours_back)
        logger.info(f"Samples: {sample_stats}")

    return 0


if __name__ == '__main__':
    sys.exit(main())
