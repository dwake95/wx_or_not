#!/usr/bin/env python3
"""
Decision Engine - Operational Impact Forecast System

Evaluates weather forecasts against customer operational thresholds to produce
GO / CAUTION / NO-GO decisions with plain English explanations.

Customers never see weather parameters - they only see operational impact.
"""
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Any, Tuple
import json

from loguru import logger
import anthropic

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.ml.model_recommender import recommend
from src.config.settings import settings


class DecisionEngine:
    """
    Evaluates weather forecasts against operational thresholds.

    Produces customer-facing GO/CAUTION/NO-GO decisions with confidence
    levels and plain English explanations.
    """

    def __init__(self):
        """Initialize decision engine."""
        self.anthropic_client = None
        if settings.anthropic_api_key:
            self.anthropic_client = anthropic.Anthropic(api_key=settings.anthropic_api_key)

    def evaluate_forecast(
        self,
        customer_id: int,
        location_id: int,
        valid_time: datetime,
        lead_time_hours: int,
        operation_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Evaluate forecast against customer thresholds.

        Args:
            customer_id: Customer ID
            location_id: Customer location ID
            valid_time: Valid time for forecast (when conditions will occur)
            lead_time_hours: Lead time in hours from now
            operation_name: Optional specific operation to evaluate

        Returns:
            Dictionary with decision, confidence, triggering variables, etc.
        """
        logger.info(f"Evaluating forecast for customer {customer_id}, location {location_id}, "
                   f"valid_time {valid_time}, lead_time {lead_time_hours}h")

        # Get location details
        location = self._get_location(location_id)
        if not location:
            raise ValueError(f"Location {location_id} not found")

        # Get operational thresholds for this customer/location
        thresholds = self._get_thresholds(customer_id, location_id, operation_name)
        if not thresholds:
            logger.warning(f"No thresholds found for customer {customer_id}, location {location_id}")
            return {
                "decision": "GO",
                "confidence": "LOW",
                "triggering_variables": [],
                "all_variables": [],
                "recommended_model": "N/A",
                "valid_time": valid_time.isoformat(),
                "lead_time_hours": lead_time_hours,
                "warning": "No operational thresholds configured"
            }

        # Get region from lat/lon
        region = self._classify_region(location['lat'], location['lon'])

        # Evaluate each threshold
        threshold_results = []
        all_variables = []
        worst_decision = "GO"
        worst_confidence = "HIGH"
        recommended_models = {}

        for threshold in thresholds:
            variable = threshold['variable']

            # Get model recommendation for this variable
            recommendation = recommend(
                region=region,
                variable=variable,
                lead_hours=lead_time_hours
            )
            recommended_model = recommendation.get('recommended_model', 'GFS_0.25')
            model_confidence = recommendation.get('confidence', 0.5)
            recommended_models[variable] = recommended_model

            # Get forecast value from database
            forecast_value = self._get_forecast_value(
                model_name=recommended_model,
                variable=variable,
                location=location,
                valid_time=valid_time,
                lead_time_hours=lead_time_hours
            )

            if forecast_value is None:
                logger.warning(f"No forecast value for {variable} from {recommended_model}")
                continue

            # Get ensemble spread for uncertainty
            ensemble_spread = self._get_ensemble_spread(
                variable=variable,
                location=location,
                valid_time=valid_time,
                lead_time_hours=lead_time_hours
            )

            # Evaluate threshold
            decision, confidence, status_detail = self._evaluate_threshold(
                forecast_value=forecast_value,
                threshold=threshold,
                ensemble_spread=ensemble_spread,
                model_confidence=model_confidence
            )

            result = {
                "variable": variable,
                "forecast": forecast_value,
                "threshold_caution_min": threshold.get('caution_min'),
                "threshold_caution_max": threshold.get('caution_max'),
                "threshold_nogo_min": threshold.get('nogo_min'),
                "threshold_nogo_max": threshold.get('nogo_max'),
                "units": threshold.get('units', ''),
                "status": decision,
                "detail": status_detail,
                "ensemble_spread": ensemble_spread,
                "model": recommended_model
            }

            all_variables.append(result)

            # Track worst decision
            if decision == "NO-GO":
                worst_decision = "NO-GO"
                worst_confidence = confidence
                threshold_results.append(result)
            elif decision == "CAUTION" and worst_decision != "NO-GO":
                worst_decision = "CAUTION"
                worst_confidence = confidence
                threshold_results.append(result)

        # Pick primary model (most commonly recommended)
        primary_model = max(set(recommended_models.values()),
                           key=list(recommended_models.values()).count) if recommended_models else "GFS_0.25"

        return {
            "decision": worst_decision,
            "confidence": worst_confidence,
            "triggering_variables": threshold_results,
            "all_variables": all_variables,
            "recommended_model": primary_model,
            "valid_time": valid_time.isoformat(),
            "lead_time_hours": lead_time_hours
        }

    def _evaluate_threshold(
        self,
        forecast_value: float,
        threshold: Dict[str, Any],
        ensemble_spread: Optional[float],
        model_confidence: float
    ) -> Tuple[str, str, str]:
        """
        Evaluate a single threshold.

        Returns:
            (decision, confidence, detail_message)
        """
        nogo_min = threshold.get('nogo_min')
        nogo_max = threshold.get('nogo_max')
        caution_min = threshold.get('caution_min')
        caution_max = threshold.get('caution_max')

        # Account for uncertainty - widen the uncertainty band if ensemble spread is high
        uncertainty_factor = 1.0
        if ensemble_spread is not None and ensemble_spread > 0:
            # If spread is high, be more conservative
            uncertainty_factor = 1.0 + (ensemble_spread * 0.1)

        # Account for model confidence
        if model_confidence < 0.6:
            uncertainty_factor *= 1.2

        # Check NO-GO thresholds first
        if nogo_min is not None:
            # Apply uncertainty - lower the threshold slightly
            adjusted_min = nogo_min * uncertainty_factor
            if forecast_value < adjusted_min:
                confidence = "HIGH" if uncertainty_factor < 1.1 else "MEDIUM"
                return "NO-GO", confidence, f"Below minimum threshold ({nogo_min:.1f})"

        if nogo_max is not None:
            # Apply uncertainty - lower the threshold slightly
            adjusted_max = nogo_max / uncertainty_factor
            if forecast_value > adjusted_max:
                confidence = "HIGH" if uncertainty_factor < 1.1 else "MEDIUM"
                return "NO-GO", confidence, f"Above maximum threshold ({nogo_max:.1f})"

        # Check CAUTION thresholds
        if caution_min is not None:
            adjusted_min = caution_min * uncertainty_factor
            if forecast_value < adjusted_min:
                confidence = "MEDIUM" if uncertainty_factor < 1.1 else "LOW"
                return "CAUTION", confidence, f"Approaching minimum threshold ({caution_min:.1f})"

        if caution_max is not None:
            adjusted_max = caution_max / uncertainty_factor
            if forecast_value > adjusted_max:
                confidence = "MEDIUM" if uncertainty_factor < 1.1 else "LOW"
                return "CAUTION", confidence, f"Approaching maximum threshold ({caution_max:.1f})"

        # All clear
        return "GO", "HIGH", "Within safe operating range"

    def generate_explanation(
        self,
        decision_result: Dict[str, Any],
        customer: Dict[str, Any],
        operation_name: str,
        location_name: str
    ) -> str:
        """
        Generate plain English explanation using Claude API.

        Args:
            decision_result: Result from evaluate_forecast()
            customer: Customer info dict
            operation_name: Name of the operation
            location_name: Name of the location

        Returns:
            Plain English explanation (2-3 sentences)
        """
        if not self.anthropic_client:
            logger.warning("No Anthropic API key configured, generating basic explanation")
            return self._generate_basic_explanation(decision_result, operation_name)

        # Build human-readable weather factors
        triggering_vars = decision_result.get('triggering_variables', [])
        weather_factors = []
        for var in triggering_vars:
            var_name = self._humanize_variable_name(var['variable'])
            forecast = var['forecast']
            units = var['units']
            weather_factors.append(f"{var_name}: {forecast:.1f} {units} ({var['detail']})")

        if not weather_factors:
            # All clear
            all_vars = decision_result.get('all_variables', [])
            for var in all_vars[:3]:  # Show top 3
                var_name = self._humanize_variable_name(var['variable'])
                forecast = var['forecast']
                units = var['units']
                weather_factors.append(f"{var_name}: {forecast:.1f} {units}")

        weather_factors_text = "; ".join(weather_factors) if weather_factors else "All conditions within safe range"

        # Calculate hours until valid time
        valid_time = datetime.fromisoformat(decision_result['valid_time'])
        now = datetime.now(timezone.utc)
        hours_ahead = int((valid_time - now).total_seconds() / 3600)

        prompt = f"""You are a weather advisor for {customer.get('industry', 'commercial')} operations. Write a 2-3 sentence plain English explanation for an operations manager (not a meteorologist).

Operation: {operation_name}
Decision: {decision_result['decision']} ({decision_result['confidence']} confidence)
Weather factors: {weather_factors_text}
Lead time: {hours_ahead} hours from now
Location: {location_name}

Rules:
- Never mention model names (HRRR, GFS, etc.), ENSO, MJO, or technical meteorological terms
- Use mph for wind, °F for temperature, inches for precipitation, miles for visibility
- Be specific about timing if possible
- Be direct and actionable
- Focus on the operational impact, not the weather itself
- If decision is GO, be reassuring but not overconfident
- If CAUTION or NO-GO, be clear about the specific risk"""

        try:
            response = self.anthropic_client.messages.create(
                model="claude-haiku-4-5",
                max_tokens=300,
                messages=[{"role": "user", "content": prompt}]
            )

            explanation = response.content[0].text.strip()
            logger.info(f"Generated explanation: {explanation}")
            return explanation

        except Exception as e:
            logger.error(f"Failed to generate explanation with Claude: {e}")
            return self._generate_basic_explanation(decision_result, operation_name)

    def _generate_basic_explanation(self, decision_result: Dict[str, Any], operation_name: str) -> str:
        """Generate a basic explanation without LLM."""
        decision = decision_result['decision']
        confidence = decision_result['confidence']
        triggering_vars = decision_result.get('triggering_variables', [])

        if decision == "GO":
            return f"{operation_name} is cleared to proceed. Weather conditions are within safe operating parameters."
        elif decision == "CAUTION":
            if triggering_vars:
                var = triggering_vars[0]
                var_name = self._humanize_variable_name(var['variable'])
                return f"{operation_name} should proceed with caution. {var_name} is approaching threshold limits ({var['detail']})."
            return f"{operation_name} should proceed with caution due to marginal weather conditions."
        else:  # NO-GO
            if triggering_vars:
                var = triggering_vars[0]
                var_name = self._humanize_variable_name(var['variable'])
                return f"{operation_name} should be postponed. {var_name} exceeds safe operating limits ({var['detail']})."
            return f"{operation_name} should be postponed due to unsafe weather conditions."

    def _humanize_variable_name(self, variable: str) -> str:
        """Convert technical variable name to human-readable."""
        mapping = {
            'temperature_2m': 'Temperature',
            'wind_speed_10m': 'Wind speed',
            'wind_gust_10m': 'Wind gusts',
            'precipitation': 'Precipitation',
            'precipitation_rate': 'Rainfall rate',
            'visibility': 'Visibility',
            'wave_height': 'Wave height',
            'cape': 'Lightning risk',
            'relative_humidity': 'Humidity',
            'dewpoint_2m': 'Dewpoint',
            'surface_pressure': 'Barometric pressure'
        }
        return mapping.get(variable, variable.replace('_', ' ').title())

    def log_decision(
        self,
        decision_result: Dict[str, Any],
        explanation: str,
        customer_id: int,
        location_id: int,
        operation_name: str,
        delivery_method: Optional[str] = None
    ) -> int:
        """
        Log decision to decision_log table.

        Args:
            decision_result: Result from evaluate_forecast()
            explanation: Plain English explanation
            customer_id: Customer ID
            location_id: Location ID
            operation_name: Operation name
            delivery_method: How it was delivered (email, sms, api)

        Returns:
            Decision log ID
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO decision_log (
                            customer_id, location_id, valid_time, lead_time_hours,
                            operation_name, decision, confidence, triggering_variables,
                            recommended_model, forecast_values, explanation,
                            delivery_method, delivered_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        ) RETURNING id
                    """, (
                        customer_id,
                        location_id,
                        decision_result['valid_time'],
                        decision_result['lead_time_hours'],
                        operation_name,
                        decision_result['decision'],
                        decision_result['confidence'],
                        json.dumps(decision_result.get('triggering_variables', [])),
                        decision_result['recommended_model'],
                        json.dumps(decision_result.get('all_variables', [])),
                        explanation,
                        delivery_method,
                        datetime.now(timezone.utc) if delivery_method else None
                    ))
                    log_id = cur.fetchone()[0]
                    logger.info(f"Logged decision {log_id} for customer {customer_id}")
                    return log_id
        except Exception as e:
            logger.error(f"Failed to log decision: {e}")
            raise

    def _get_location(self, location_id: int) -> Optional[Dict[str, Any]]:
        """Get customer location details."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT id, customer_id, name, lat, lon, timezone
                        FROM customer_locations
                        WHERE id = %s AND active = true
                    """, (location_id,))
                    row = cur.fetchone()
                    if row:
                        return {
                            'id': row[0],
                            'customer_id': row[1],
                            'name': row[2],
                            'lat': row[3],
                            'lon': row[4],
                            'timezone': row[5]
                        }
        except Exception as e:
            logger.error(f"Failed to get location: {e}")
        return None

    def _get_thresholds(
        self,
        customer_id: int,
        location_id: int,
        operation_name: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Get operational thresholds for customer/location."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    if operation_name:
                        cur.execute("""
                            SELECT operation_name, variable, caution_min, caution_max,
                                   nogo_min, nogo_max, units, priority
                            FROM operational_thresholds
                            WHERE customer_id = %s AND location_id = %s
                              AND operation_name = %s
                            ORDER BY priority DESC
                        """, (customer_id, location_id, operation_name))
                    else:
                        cur.execute("""
                            SELECT operation_name, variable, caution_min, caution_max,
                                   nogo_min, nogo_max, units, priority
                            FROM operational_thresholds
                            WHERE customer_id = %s AND location_id = %s
                            ORDER BY priority DESC
                        """, (customer_id, location_id))

                    rows = cur.fetchall()
                    return [
                        {
                            'operation_name': row[0],
                            'variable': row[1],
                            'caution_min': row[2],
                            'caution_max': row[3],
                            'nogo_min': row[4],
                            'nogo_max': row[5],
                            'units': row[6],
                            'priority': row[7]
                        }
                        for row in rows
                    ]
        except Exception as e:
            logger.error(f"Failed to get thresholds: {e}")
        return []

    def _get_forecast_value(
        self,
        model_name: str,
        variable: str,
        location: Dict[str, Any],
        valid_time: datetime,
        lead_time_hours: int
    ) -> Optional[float]:
        """Get forecast value from model_forecasts table."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Find closest grid point and time
                    cur.execute("""
                        SELECT forecast_value
                        FROM model_forecasts
                        WHERE model_name = %s
                          AND variable = %s
                          AND valid_time BETWEEN %s - INTERVAL '30 minutes'
                                             AND %s + INTERVAL '30 minutes'
                          AND ABS(location_lat - %s) < 0.5
                          AND ABS(location_lon - %s) < 0.5
                        ORDER BY ABS(EXTRACT(EPOCH FROM (valid_time - %s))),
                                 (POW(location_lat - %s, 2) + POW(location_lon - %s, 2))
                        LIMIT 1
                    """, (
                        model_name, variable, valid_time, valid_time,
                        location['lat'], location['lon'],
                        valid_time, location['lat'], location['lon']
                    ))
                    row = cur.fetchone()
                    return float(row[0]) if row else None
        except Exception as e:
            logger.error(f"Failed to get forecast value: {e}")
        return None

    def _get_ensemble_spread(
        self,
        variable: str,
        location: Dict[str, Any],
        valid_time: datetime,
        lead_time_hours: int
    ) -> Optional[float]:
        """Get ensemble spread (standard deviation across models)."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    # Get all model forecasts for this variable/time/location
                    cur.execute("""
                        SELECT STDDEV(forecast_value)
                        FROM model_forecasts
                        WHERE variable = %s
                          AND valid_time BETWEEN %s - INTERVAL '30 minutes'
                                             AND %s + INTERVAL '30 minutes'
                          AND ABS(location_lat - %s) < 0.5
                          AND ABS(location_lon - %s) < 0.5
                        GROUP BY valid_time
                        ORDER BY ABS(EXTRACT(EPOCH FROM (valid_time - %s)))
                        LIMIT 1
                    """, (
                        variable, valid_time, valid_time,
                        location['lat'], location['lon'],
                        valid_time
                    ))
                    row = cur.fetchone()
                    return float(row[0]) if row and row[0] else None
        except Exception as e:
            logger.error(f"Failed to get ensemble spread: {e}")
        return None

    def _classify_region(self, lat: float, lon: float) -> str:
        """Classify a lat/lon point into a region."""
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


def main():
    """CLI test entry point."""
    logger.info("=" * 60)
    logger.info("DECISION ENGINE - Test Run")
    logger.info("=" * 60)

    engine = DecisionEngine()

    # Example: Evaluate a forecast
    # You would need to have customer/location/thresholds set up in DB
    customer_id = 1
    location_id = 1
    valid_time = datetime.now(timezone.utc) + timedelta(hours=24)
    lead_time_hours = 24

    try:
        result = engine.evaluate_forecast(
            customer_id=customer_id,
            location_id=location_id,
            valid_time=valid_time,
            lead_time_hours=lead_time_hours
        )
        logger.info(f"Decision result: {json.dumps(result, indent=2)}")

        # Generate explanation
        customer = {'industry': 'construction', 'name': 'Test Construction Co'}
        explanation = engine.generate_explanation(
            decision_result=result,
            customer=customer,
            operation_name="Crane Operations",
            location_name="Site A"
        )
        logger.info(f"Explanation: {explanation}")

    except Exception as e:
        logger.error(f"Test failed: {e}")
        return 1

    return 0


if __name__ == '__main__':
    sys.exit(main())
