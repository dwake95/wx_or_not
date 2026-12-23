#!/usr/bin/env python3
"""
SUPERSEDED 2026-12-07 by scripts/train_selector.py for training. The inference
path (recommend()) is still the only one there is, but it is reading a model
trained three ways that do not survive contact with held-out time:

1. train_test_split(random_state=42, stratify=...) splits randomly. Rows an
   hour apart at one station are near-duplicates, so the test set contains
   copies of the training set and the reported accuracy is inflated by
   construction. The replacement splits on a date, with a gap wider than the
   longest forecast lead.
2. The feature matrix never includes model_mae_7d, model_mae_30d or rank_7d --
   the upstream pipeline computes them into JSONB and this trainer drops them.
   So the model has no per-model skill input at all and can only learn a static
   "in winter at lead 24, pick HRRR" lookup. It cannot react to a member
   degrading, which is the one thing a selector is for.
3. The target encoder is fitted on whichever models appear in the training
   window, so the roster is frozen at training time: a new member cannot be
   scored and a member that goes quiet cannot be dropped without a retrain.

Original docstring follows.

XGBoost Model Recommendation Engine with SHAP Explanations

Trains an XGBoost classifier on historical verification scores to recommend
the best weather model for a given region, variable, lead time, and climate state.

Features:
- Queries verification_scores for last 90 days, joined with climate_indices
- Trains XGBoost classifier with target = best_model (lowest MAE)
- Uses SHAP for human-readable explanations
- Auto-retrains if model file is >7 days old
- Returns structured recommendation with confidence and reasons
"""
import sys
import os
import pickle
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Any

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.preprocessing import LabelEncoder
from sklearn.model_selection import train_test_split
import shap
from loguru import logger

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection

MODEL_DIR = Path(__file__).parent.parent.parent / "models"
MODEL_PATH = MODEL_DIR / "recommender.pkl"
MAX_MODEL_AGE_DAYS = 7

# Regions and seasons for encoding
def known_regions():
    """The region names the encoder must be able to represent.

    Read from the site registry rather than written down here. A hard-coded
    list is the quiet failure mode for a label encoder: add a region and every
    row in it becomes an unseen category at predict time, which surfaces as a
    transform error or, worse, as a silently wrong encoding -- not as "the
    recommender does not know this region yet". See P2-1.
    """
    from src.config.sites import REGIONS as REGISTRY_REGIONS
    return sorted(REGISTRY_REGIONS)
SEASONS = ['winter', 'spring', 'summer', 'fall']
ENSO_PHASES = ['el_nino', 'la_nina', 'neutral']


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


def get_enso_phase(nino34_value: float) -> str:
    """Classify ENSO phase from Nino 3.4 anomaly."""
    if nino34_value >= 0.5:
        return 'el_nino'
    elif nino34_value <= -0.5:
        return 'la_nina'
    else:
        return 'neutral'


def _classify_region(lat: float, lon: float) -> str:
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


def build_training_data(lookback_days: int = 90) -> pd.DataFrame:
    """
    Query training_samples table to build training data.

    Uses the pre-computed training samples from the feature pipeline,
    which includes climate indices, ensemble consensus, weather regimes,
    and rolling model performance.
    """
    logger.info(f"Building training data from last {lookback_days} days...")

    try:
        with get_db_connection() as conn:
            # Get training samples from feature store
            query = """
                SELECT
                    region, variable, lead_time_hours,
                    season, month,
                    enso_phase, pdo_phase, mjo_phase, mjo_amplitude,
                    weather_regime,
                    ensemble_spread, inter_model_spread, gefs_spread,
                    n_models_available,
                    model_mae_7d, model_mae_30d, model_rank_7d,
                    physical_consistency,
                    best_model
                FROM training_samples
                WHERE valid_time >= NOW() - INTERVAL '%s days'
                  AND best_model IS NOT NULL
                ORDER BY valid_time DESC
            """
            training_df = pd.read_sql_query(query, conn, params=(lookback_days,))

    except Exception as e:
        logger.error(f"Failed to query training data: {e}")
        return pd.DataFrame()

    if training_df.empty:
        logger.warning("No training samples found - run feature pipeline first")
        return pd.DataFrame()

    logger.info(f"Loaded {len(training_df)} training samples from feature store")
    if not training_df.empty:
        logger.info(f"Best model distribution: {training_df['best_model'].value_counts().to_dict()}")

    return training_df


def train_model(training_df: pd.DataFrame) -> Dict[str, Any]:
    """
    Train XGBoost classifier to predict best weather model.

    Uses rich feature set from training_samples table including:
    - Climate indices (ENSO, PDO, MJO)
    - Weather regime
    - Ensemble spread and consensus
    - Rolling model performance (MAE, rank)
    - Physical consistency scores

    Returns:
        Dictionary with model, encoders, feature names, and metrics
    """
    if training_df.empty or len(training_df) < 10:
        logger.warning("Insufficient training data")
        return {}

    # Encode categorical features
    region_encoder = LabelEncoder()
    variable_encoder = LabelEncoder()
    season_encoder = LabelEncoder()
    regime_encoder = LabelEncoder()
    target_encoder = LabelEncoder()

    # Define all possible regimes
    REGIMES = ['convective', 'frontal', 'marine_layer', 'heat_dome', 'tropical', 'quiescent']

    # Fit encoders with all possible values to handle unseen categories
    region_encoder.fit(known_regions() + list(training_df['region'].unique()))
    season_encoder.fit(SEASONS + list(training_df['season'].unique()))
    regime_encoder.fit(REGIMES + list(training_df['weather_regime'].unique()))
    variable_encoder.fit(list(training_df['variable'].unique()))
    target_encoder.fit(list(training_df['best_model'].unique()))

    # Create feature matrix
    features = pd.DataFrame({
        'region': region_encoder.transform(training_df['region']),
        'variable': variable_encoder.transform(training_df['variable']),
        'lead_time_hours': training_df['lead_time_hours'].values,
        'season': season_encoder.transform(training_df['season']),
        'month': training_df['month'].fillna(1).values,
        'enso_phase': training_df['enso_phase'].fillna(0.0).values,
        'pdo_phase': training_df['pdo_phase'].fillna(0.0).values,
        'mjo_phase': training_df['mjo_phase'].fillna(0).values,
        'mjo_amplitude': training_df['mjo_amplitude'].fillna(0.0).values,
        'weather_regime': regime_encoder.transform(training_df['weather_regime'].fillna('quiescent')),
        'ensemble_spread': training_df['ensemble_spread'].fillna(0.0).values,
        'inter_model_spread': training_df['inter_model_spread'].fillna(0.0).values,
        'gefs_spread': training_df['gefs_spread'].fillna(0.0).values,
        'n_models_available': training_df['n_models_available'].fillna(1).values,
    })

    target = target_encoder.transform(training_df['best_model'])
    feature_names = list(features.columns)

    # Train/test split
    X_train, X_test, y_train, y_test = train_test_split(
        features, target, test_size=0.2, random_state=42, stratify=target
        if len(np.unique(target)) > 1 else None
    )

    # Train XGBoost
    n_classes = len(target_encoder.classes_)
    xgb_params = {
        'objective': 'multi:softprob' if n_classes > 2 else 'binary:logistic',
        'num_class': n_classes if n_classes > 2 else None,
        'max_depth': 6,
        'learning_rate': 0.1,
        'n_estimators': 100,
        'eval_metric': 'mlogloss' if n_classes > 2 else 'logloss',
        'random_state': 42,
        'verbosity': 0,
    }
    # Remove None values
    xgb_params = {k: v for k, v in xgb_params.items() if v is not None}

    clf = xgb.XGBClassifier(**xgb_params)
    clf.fit(X_train, y_train, eval_set=[(X_test, y_test)], verbose=False)

    # Evaluate
    accuracy = clf.score(X_test, y_test)
    logger.info(f"Model accuracy: {accuracy:.3f}")

    # Build model bundle
    bundle = {
        'model': clf,
        'region_encoder': region_encoder,
        'variable_encoder': variable_encoder,
        'season_encoder': season_encoder,
        'regime_encoder': regime_encoder,
        'target_encoder': target_encoder,
        'feature_names': feature_names,
        'accuracy': accuracy,
        'trained_at': datetime.now(timezone.utc).isoformat(),
        'n_samples': len(training_df),
        'model_classes': list(target_encoder.classes_),
    }

    # Save model
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    with open(MODEL_PATH, 'wb') as f:
        pickle.dump(bundle, f)
    logger.info(f"Model saved to {MODEL_PATH}")

    return bundle


def load_model() -> Optional[Dict[str, Any]]:
    """Load the trained model bundle, retraining if stale."""
    if MODEL_PATH.exists():
        model_age_days = (time.time() - MODEL_PATH.stat().st_mtime) / 86400
        if model_age_days <= MAX_MODEL_AGE_DAYS:
            try:
                with open(MODEL_PATH, 'rb') as f:
                    bundle = pickle.load(f)
                logger.info(f"Loaded model (age: {model_age_days:.1f} days)")
                return bundle
            except Exception as e:
                logger.warning(f"Failed to load model: {e}")
        else:
            logger.info(f"Model is {model_age_days:.1f} days old, retraining...")

    # Train new model
    training_df = build_training_data()
    if training_df.empty:
        logger.warning("No training data available")
        return None

    return train_model(training_df)


def _safe_encode(encoder: LabelEncoder, value: str) -> int:
    """Safely encode a value, using 0 if unseen."""
    try:
        return encoder.transform([value])[0]
    except ValueError:
        return 0


def _get_recent_mae(model_name: str, variable: str, region: str, days: int) -> float:
    """Get the recent MAE for a specific model/variable/region."""
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT AVG(absolute_error)
                    FROM verification_scores
                    WHERE model_name = %s
                      AND variable = %s
                      AND valid_time >= NOW() - INTERVAL '%s days'
                      AND absolute_error IS NOT NULL
                """, (model_name, variable, days))
                result = cur.fetchone()
                return float(result[0]) if result and result[0] is not None else 0.0
    except Exception:
        return 0.0


def _get_current_regime(region: str) -> str:
    """Get the most recent weather regime for a region."""
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT regime
                    FROM weather_regimes
                    WHERE region = %s
                    ORDER BY valid_time DESC
                    LIMIT 1
                """, (region,))
                result = cur.fetchone()
                return result[0] if result else 'quiescent'
    except Exception:
        return 'quiescent'


def _get_latest_ensemble_consensus(region: str, variable: str, lead_hours: int) -> Dict[str, float]:
    """Get the most recent ensemble consensus data."""
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT consensus_std, gefs_spread
                    FROM ensemble_consensus
                    WHERE region = %s
                      AND variable = %s
                      AND lead_time_hours = %s
                    ORDER BY valid_time DESC
                    LIMIT 1
                """, (region, variable, lead_hours))
                result = cur.fetchone()
                if result:
                    return {
                        'ensemble_spread': float(result[0]) if result[0] else 0.0,
                        'inter_model_spread': float(result[0]) if result[0] else 0.0,
                        'gefs_spread': float(result[1]) if result[1] else 0.0,
                    }
    except Exception:
        pass
    return {
        'ensemble_spread': 0.0,
        'inter_model_spread': 0.0,
        'gefs_spread': 0.0,
    }


def recommend(
    region: str = 'southern_ca',
    variable: str = 'temperature_2m',
    lead_hours: int = 6,
) -> Dict[str, Any]:
    """
    Get a model recommendation with SHAP explanation.

    Uses rich feature set from feature store including:
    - Climate indices (ENSO, PDO, MJO)
    - Weather regime
    - Ensemble spread and consensus
    - Rolling model performance

    Args:
        region: Region identifier
        variable: Weather variable name
        lead_hours: Forecast lead time in hours

    Returns:
        Dictionary with recommended_model, confidence, and reasons
    """
    bundle = load_model()
    if bundle is None:
        return {
            'recommended_model': 'GFS_0.25',
            'confidence': 0.5,
            'reasons': ['Insufficient training data - defaulting to GFS'],
            'status': 'fallback',
        }

    clf = bundle['model']
    model_classes = bundle['model_classes']

    # Get current atmospheric context
    now = datetime.now(timezone.utc)
    season = get_season(now.month)

    # Get climate indices
    try:
        from src.collectors.climate_indices_collector import get_current_indices
        indices = get_current_indices()
        enso_phase = indices.get('enso_nino34', {}).get('value', 0.0) if isinstance(indices.get('enso_nino34'), dict) else 0.0
        pdo_phase = indices.get('pdo', {}).get('value', 0.0) if isinstance(indices.get('pdo'), dict) else 0.0
        mjo_phase = indices.get('mjo_phase', {}).get('value', 0) if isinstance(indices.get('mjo_phase'), dict) else 0
        mjo_amplitude = indices.get('mjo_amplitude', {}).get('value', 0.0) if isinstance(indices.get('mjo_amplitude'), dict) else 0.0
    except Exception:
        enso_phase = 0.0
        pdo_phase = 0.0
        mjo_phase = 0
        mjo_amplitude = 0.0

    # Get weather regime (from most recent regime detection)
    weather_regime = _get_current_regime(region)

    # Get ensemble consensus (if available for recent forecast)
    ensemble_data = _get_latest_ensemble_consensus(region, variable, lead_hours)
    ensemble_spread = ensemble_data.get('ensemble_spread', 0.0)
    inter_model_spread = ensemble_data.get('inter_model_spread', 0.0)
    gefs_spread = ensemble_data.get('gefs_spread', 0.0)

    # Get number of models available (approximate from recent data)
    n_models_available = len(model_classes)

    # Build feature vector
    features = pd.DataFrame([{
        'region': _safe_encode(bundle['region_encoder'], region),
        'variable': _safe_encode(bundle['variable_encoder'], variable),
        'lead_time_hours': lead_hours,
        'season': _safe_encode(bundle['season_encoder'], season),
        'month': now.month,
        'enso_phase': enso_phase,
        'pdo_phase': pdo_phase,
        'mjo_phase': mjo_phase,
        'mjo_amplitude': mjo_amplitude,
        'weather_regime': _safe_encode(bundle['regime_encoder'], weather_regime),
        'ensemble_spread': ensemble_spread,
        'inter_model_spread': inter_model_spread,
        'gefs_spread': gefs_spread,
        'n_models_available': n_models_available,
    }])

    # Predict
    proba = clf.predict_proba(features)[0]
    predicted_idx = int(np.argmax(proba))
    confidence = float(proba[predicted_idx])
    recommended_model = model_classes[predicted_idx]

    # SHAP explanation
    reasons = _generate_shap_reasons(
        clf, features, bundle, recommended_model, confidence,
        region, variable, lead_hours, season, weather_regime,
        enso_phase, pdo_phase, ensemble_spread
    )

    return {
        'recommended_model': recommended_model,
        'confidence': round(confidence, 2),
        'reasons': reasons,
        'status': 'ok',
        'meta': {
            'region': region,
            'variable': variable,
            'lead_hours': lead_hours,
            'season': season,
            'enso_phase': enso_phase,
            'model_trained_at': bundle.get('trained_at', 'unknown'),
            'training_accuracy': round(bundle.get('accuracy', 0), 3),
        }
    }


def _generate_shap_reasons(
    clf, features, bundle, recommended_model, confidence,
    region, variable, lead_hours, season, weather_regime,
    enso_phase, pdo_phase, ensemble_spread
) -> list:
    """Generate human-readable SHAP-based explanations."""
    reasons = []

    try:
        explainer = shap.TreeExplainer(clf)
        shap_values = explainer.shap_values(features)

        # Get SHAP values for predicted class
        if isinstance(shap_values, list):
            predicted_idx = list(bundle['target_encoder'].classes_).index(recommended_model)
            sv = shap_values[predicted_idx][0]
        else:
            if shap_values.ndim == 3:
                predicted_idx = list(bundle['target_encoder'].classes_).index(recommended_model)
                sv = shap_values[0, :, predicted_idx]
            else:
                sv = shap_values[0]

        feature_names = bundle['feature_names']

        # Sort features by absolute SHAP value
        feature_importance = sorted(
            zip(feature_names, sv), key=lambda x: abs(x[1]), reverse=True
        )

        # Generate human-readable reasons from top features
        for feat_name, shap_val in feature_importance[:3]:
            if abs(shap_val) < 0.01:
                continue
            reason = _feature_to_reason(
                feat_name, shap_val, recommended_model,
                region, variable, lead_hours, season, weather_regime,
                enso_phase, pdo_phase, ensemble_spread
            )
            if reason:
                reasons.append(reason)

    except Exception as e:
        logger.warning(f"SHAP explanation failed: {e}")

    # Add weather regime context
    if weather_regime != 'quiescent':
        reasons.append(
            f"{weather_regime.replace('_', ' ').title()} regime favors {recommended_model} "
            f"in {region.replace('_', ' ').title()}"
        )

    # Add ensemble spread warning if high
    if ensemble_spread > 1.0:
        reasons.append(f"High model disagreement (spread={ensemble_spread:.2f}) - use with caution")

    # Add ENSO context if significant
    if abs(enso_phase) > 0.5:
        phase_name = "El Niño" if enso_phase > 0 else "La Niña"
        reasons.append(f"{phase_name} phase may influence {recommended_model} performance")

    # Add season/confidence
    reasons.append(f"{season.title()} {recommended_model} confidence: {confidence:.2f}")

    # Deduplicate and limit
    seen = set()
    unique_reasons = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            unique_reasons.append(r)
    return unique_reasons[:5]


def _feature_to_reason(
    feat_name, shap_val, model, region, variable, lead_hours,
    season, weather_regime, enso_phase, pdo_phase, ensemble_spread
) -> Optional[str]:
    """Convert a SHAP feature importance to a human-readable reason."""
    direction = "favors" if shap_val > 0 else "slightly disfavors"

    if feat_name == 'lead_time_hours':
        return f"{lead_hours}h lead time {direction} {model}"
    elif feat_name == 'season':
        return f"{season.title()} season {direction} {model}"
    elif feat_name == 'region':
        return f"{region.replace('_', ' ').title()} region {direction} {model}"
    elif feat_name == 'weather_regime':
        return f"{weather_regime.replace('_', ' ').title()} regime {direction} {model}"
    elif feat_name == 'enso_phase':
        phase_name = "El Niño" if enso_phase > 0.5 else "La Niña" if enso_phase < -0.5 else "Neutral"
        return f"{phase_name} phase {direction} {model}"
    elif feat_name == 'pdo_phase':
        return f"PDO pattern {direction} {model}"
    elif feat_name == 'ensemble_spread':
        return f"Model agreement pattern {direction} {model}"
    elif feat_name == 'inter_model_spread':
        return f"Inter-model consistency {direction} {model}"
    elif feat_name == 'variable':
        return f"{variable} forecasts {direction} {model}"
    elif feat_name == 'month':
        return f"Current month pattern {direction} {model}"
    elif feat_name == 'mjo_phase':
        return f"MJO phase {direction} {model}"

    return None


def main():
    """CLI entry point: train model and show sample recommendation."""
    logger.info("=" * 60)
    logger.info("WEATHER MODEL RECOMMENDER - Training")
    logger.info("=" * 60)

    training_df = build_training_data()
    if training_df.empty:
        logger.warning("No training data available. Collect and verify forecasts first.")
        return 1

    bundle = train_model(training_df)
    if not bundle:
        return 1

    logger.info(f"Training accuracy: {bundle['accuracy']:.3f}")
    logger.info(f"Model classes: {bundle['model_classes']}")

    # Sample recommendation
    result = recommend(region='southern_ca', variable='temperature_2m', lead_hours=6)
    logger.info(f"Sample recommendation: {result}")

    return 0


if __name__ == '__main__':
    sys.exit(main())
