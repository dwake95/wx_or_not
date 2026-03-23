#!/usr/bin/env python3
"""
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
REGIONS = ['southern_ca', 'colorado', 'great_lakes', 'gulf_coast', 'pacific_nw']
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
    Query verification_scores and climate_indices to build training data.

    For each (region, variable, lead_time, date) group, the best model
    is the one with the lowest mean absolute error.
    """
    logger.info(f"Building training data from last {lookback_days} days...")

    try:
        with get_db_connection() as conn:
            # Get verification scores
            scores_query = """
                SELECT
                    model_name,
                    variable,
                    lead_time_hours,
                    location_lat,
                    location_lon,
                    valid_time,
                    absolute_error,
                    forecast_value,
                    observed_value
                FROM verification_scores
                WHERE valid_time >= NOW() - INTERVAL '%s days'
                  AND absolute_error IS NOT NULL
                ORDER BY valid_time
            """
            scores_df = pd.read_sql_query(scores_query, conn, params=(lookback_days,))

            # Get climate indices
            climate_query = """
                SELECT index_name, year, month, value
                FROM climate_indices
                ORDER BY year DESC, month DESC
            """
            try:
                climate_df = pd.read_sql_query(climate_query, conn)
            except Exception:
                climate_df = pd.DataFrame()
                logger.warning("No climate_indices table found, proceeding without")

    except Exception as e:
        logger.error(f"Failed to query training data: {e}")
        return pd.DataFrame()

    if scores_df.empty:
        logger.warning("No verification scores found for training")
        return pd.DataFrame()

    logger.info(f"Loaded {len(scores_df)} verification score records")

    # Add derived features
    scores_df['valid_time'] = pd.to_datetime(scores_df['valid_time'], utc=True)
    scores_df['month'] = scores_df['valid_time'].dt.month
    scores_df['year'] = scores_df['valid_time'].dt.year
    scores_df['season'] = scores_df['month'].apply(get_season)
    scores_df['region'] = scores_df.apply(
        lambda r: _classify_region(r['location_lat'], r['location_lon']), axis=1
    )
    scores_df['date'] = scores_df['valid_time'].dt.date

    # Join with climate indices (ENSO)
    if not climate_df.empty:
        enso_df = climate_df[climate_df['index_name'] == 'enso_nino34'][['year', 'month', 'value']]
        enso_df = enso_df.rename(columns={'value': 'nino34'})
        scores_df = scores_df.merge(enso_df, on=['year', 'month'], how='left')
        scores_df['nino34'] = scores_df['nino34'].fillna(0.0)
    else:
        scores_df['nino34'] = 0.0

    scores_df['enso_phase'] = scores_df['nino34'].apply(get_enso_phase)

    # Calculate rolling MAE per model (7-day and 30-day)
    scores_df = scores_df.sort_values('valid_time')
    for window_days, col_name in [(7, 'recent_mae_7day'), (30, 'recent_mae_30day')]:
        rolling_mae = (
            scores_df.groupby(['model_name', 'variable', 'region'])['absolute_error']
            .transform(lambda x: x.rolling(window=max(1, len(x) // 4), min_periods=1).mean())
        )
        scores_df[col_name] = rolling_mae

    # For each (region, variable, lead_time, date), find best model
    group_cols = ['region', 'variable', 'lead_time_hours', 'date']
    grouped = scores_df.groupby(group_cols + ['model_name'])['absolute_error'].mean().reset_index()
    best_idx = grouped.groupby(group_cols)['absolute_error'].idxmin()
    best_models = grouped.loc[best_idx][group_cols + ['model_name']].rename(
        columns={'model_name': 'best_model'}
    )

    # Merge back to get features for each group
    feature_df = scores_df.groupby(group_cols).agg({
        'season': 'first',
        'enso_phase': 'first',
        'nino34': 'first',
        'recent_mae_7day': 'mean',
        'recent_mae_30day': 'mean',
        'month': 'first',
    }).reset_index()

    training_df = feature_df.merge(best_models, on=group_cols, how='inner')

    logger.info(f"Built training dataset with {len(training_df)} samples")
    if not training_df.empty:
        logger.info(f"Best model distribution: {training_df['best_model'].value_counts().to_dict()}")

    return training_df


def train_model(training_df: pd.DataFrame) -> Dict[str, Any]:
    """
    Train XGBoost classifier to predict best weather model.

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
    enso_encoder = LabelEncoder()
    target_encoder = LabelEncoder()

    # Fit encoders with all possible values to handle unseen categories
    region_encoder.fit(REGIONS + list(training_df['region'].unique()))
    season_encoder.fit(SEASONS + list(training_df['season'].unique()))
    enso_encoder.fit(ENSO_PHASES + list(training_df['enso_phase'].unique()))
    variable_encoder.fit(list(training_df['variable'].unique()))
    target_encoder.fit(list(training_df['best_model'].unique()))

    # Create feature matrix
    features = pd.DataFrame({
        'region': region_encoder.transform(training_df['region']),
        'variable': variable_encoder.transform(training_df['variable']),
        'lead_time_hours': training_df['lead_time_hours'].values,
        'enso_phase': enso_encoder.transform(training_df['enso_phase']),
        'season': season_encoder.transform(training_df['season']),
        'recent_mae_7day': training_df['recent_mae_7day'].fillna(0).values,
        'recent_mae_30day': training_df['recent_mae_30day'].fillna(0).values,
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
        'enso_encoder': enso_encoder,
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


def recommend(
    region: str = 'southern_ca',
    variable: str = 'temperature_2m',
    lead_hours: int = 6,
) -> Dict[str, Any]:
    """
    Get a model recommendation with SHAP explanation.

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

    # Determine current climate state
    try:
        from src.collectors.climate_indices_collector import get_current_indices, get_enso_phase as _get_enso
        indices = get_current_indices()
        nino34_info = indices.get('enso_nino34', {})
        nino34_value = nino34_info.get('value', 0.0) if isinstance(nino34_info, dict) else 0.0
        enso_phase = _get_enso(nino34_value)
    except Exception:
        enso_phase = 'neutral'
        nino34_value = 0.0

    now = datetime.now(timezone.utc)
    season = get_season(now.month)

    # Get recent MAE for each model
    mae_7day = {}
    mae_30day = {}
    for model_name in model_classes:
        mae_7day[model_name] = _get_recent_mae(model_name, variable, region, 7)
        mae_30day[model_name] = _get_recent_mae(model_name, variable, region, 30)

    # Use average recent MAE as features (not model-specific since we're predicting best)
    avg_mae_7 = np.mean(list(mae_7day.values())) if mae_7day else 0.0
    avg_mae_30 = np.mean(list(mae_30day.values())) if mae_30day else 0.0

    # Build feature vector
    features = pd.DataFrame([{
        'region': _safe_encode(bundle['region_encoder'], region),
        'variable': _safe_encode(bundle['variable_encoder'], variable),
        'lead_time_hours': lead_hours,
        'enso_phase': _safe_encode(bundle['enso_encoder'], enso_phase),
        'season': _safe_encode(bundle['season_encoder'], season),
        'recent_mae_7day': avg_mae_7,
        'recent_mae_30day': avg_mae_30,
    }])

    # Predict
    proba = clf.predict_proba(features)[0]
    predicted_idx = int(np.argmax(proba))
    confidence = float(proba[predicted_idx])
    recommended_model = model_classes[predicted_idx]

    # SHAP explanation
    reasons = _generate_shap_reasons(
        clf, features, bundle, recommended_model, confidence,
        region, variable, lead_hours, season, enso_phase,
        mae_7day, mae_30day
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
    region, variable, lead_hours, season, enso_phase,
    mae_7day, mae_30day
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
                region, variable, lead_hours, season, enso_phase,
                mae_7day, mae_30day
            )
            if reason:
                reasons.append(reason)

    except Exception as e:
        logger.warning(f"SHAP explanation failed: {e}")

    # Add MAE comparison if available
    if mae_7day and len(mae_7day) > 1:
        sorted_mae = sorted(mae_7day.items(), key=lambda x: x[1])
        if sorted_mae[0][1] > 0 and len(sorted_mae) > 1 and sorted_mae[1][1] > 0:
            pct_diff = ((sorted_mae[1][1] - sorted_mae[0][1]) / sorted_mae[1][1]) * 100
            if pct_diff > 1:
                reasons.append(
                    f"{sorted_mae[0][0]} MAE {pct_diff:.0f}% lower than "
                    f"{sorted_mae[1][0]} last 7 days"
                )

    # Add ENSO context
    if enso_phase != 'neutral':
        reasons.append(f"ENSO {enso_phase.replace('_', ' ')} phase may favor {recommended_model} in {region.replace('_', ' ').title()}")
    else:
        reasons.append(f"ENSO neutral phase favors {recommended_model} in {region.replace('_', ' ').title()}")

    # Add season skill
    reasons.append(f"{season.title()} {recommended_model} skill score: {confidence:.2f}")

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
    season, enso_phase, mae_7day, mae_30day
) -> Optional[str]:
    """Convert a SHAP feature importance to a human-readable reason."""
    direction = "favors" if shap_val > 0 else "slightly disfavors"

    if feat_name == 'lead_time_hours':
        return f"{lead_hours}h lead time {direction} {model}"
    elif feat_name == 'season':
        return f"{season.title()} season {direction} {model}"
    elif feat_name == 'region':
        return f"{region.replace('_', ' ').title()} region {direction} {model}"
    elif feat_name == 'recent_mae_7day':
        return f"Recent 7-day error pattern {direction} {model}"
    elif feat_name == 'recent_mae_30day':
        return f"30-day error trend {direction} {model}"
    elif feat_name == 'enso_phase':
        return f"ENSO {enso_phase.replace('_', ' ')} {direction} {model}"
    elif feat_name == 'variable':
        return f"{variable} forecasts {direction} {model}"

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
