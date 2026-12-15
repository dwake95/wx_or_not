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
from src.ml import pick_log, selector_service
from src.config.settings import settings

# Returned when no configured threshold could be evaluated. It is NOT "GO".
# The version this replaced returned {"decision": "GO", "confidence": "HIGH",
# "all_variables": []} whenever every lookup failed, which it always did,
# because it asked model_forecasts for a model named GFS_0.25 that the
# recommender only produced as a fallback. A crane operator cannot tell that
# GO apart from one earned by checking the wind.
UNKNOWN = "UNKNOWN"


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

        # Resolve the customer's site to the nearest verified station. The
        # selector is station-keyed because lattice_model_error_stats is
        # measured per station; the region strings the old recommender took
        # ('southern_ca' and friends) are not a key of any statistic here.
        station_id, station_km = self._resolve_station(location)
        if station_id is None:
            return {
                "decision": UNKNOWN,
                "confidence": "NONE",
                "triggering_variables": [],
                "all_variables": [],
                "unevaluated": [{"variable": t["variable"],
                                 "reason": "no verified station near this location"}
                                for t in thresholds],
                "recommended_model": None,
                "valid_time": valid_time.isoformat(),
                "lead_time_hours": lead_time_hours,
                "warning": (
                    f"No station in lattice_stations within "
                    f"{self.MAX_STATION_KM} km of "
                    f"{location['lat']:.4f},{location['lon']:.4f}"),
            }

        # Evaluate each threshold
        threshold_results = []
        all_variables = []
        unevaluated = []
        # One selection per variable per evaluation. A customer can configure
        # the same variable under several operations -- the San Diego site has
        # wind_speed_10m under both Crane Operations and Exterior Work -- and
        # the pick for a given variable, station and hour does not depend on
        # which threshold is being checked against it. Selecting per threshold
        # ran select() twice for the same answer and logged two identical rows
        # to selector_pick_log, which left every mean right and every count
        # wrong.
        picks: Dict[str, Any] = {}
        worst_decision = "GO"
        worst_confidence = "HIGH"
        recommended_models = {}

        for threshold in thresholds:
            variable = threshold['variable']
            t_units = threshold.get('units')

            # The conversion is resolved BEFORE the forecast is fetched, so a
            # threshold whose units cannot be reconciled is reported as
            # unevaluated rather than compared against a number in another
            # unit. operational_thresholds is stated in the customer's working
            # units (mph, degF, in/hr); serving returns canonical SI.
            conv = self._threshold_conversion(variable, t_units)
            if conv is None:
                unevaluated.append({
                    "variable": variable, "units": t_units,
                    "reason": f"no conversion to {t_units!r} for {variable}",
                })
                logger.warning(f"{variable}: no canonical->{t_units} conversion; "
                               f"threshold not evaluated")
                continue

            if variable in picks:
                pick = picks[variable]
            else:
                try:
                    pick = selector_service.select(
                        variable=variable, station_id=station_id,
                        valid_time=valid_time)
                    picks[variable] = pick
                    if pick.get('status') == 'ok':
                        # Logged once, here, rather than per threshold.
                        pick_log.log_pick(pick, served_by='decision_engine')
                except FileNotFoundError:
                    unevaluated.append({"variable": variable,
                                        "reason": "no trained selector"})
                    continue
                except Exception as e:
                    # A failure to select is reported, never swallowed into a GO.
                    unevaluated.append({"variable": variable,
                                        "reason": f"selection failed: {e}"})
                    logger.error(f"{variable}: selection failed: {e}")
                    continue

            if pick.get('status') != 'ok':
                unevaluated.append({"variable": variable,
                                    "reason": pick.get('status', 'no pick')})
                continue

            recommended_model = pick['recommended_model']
            recommended_models[variable] = recommended_model

            # The bias-corrected value is what gets compared, not the raw one.
            # The correction is the measured mean error of this model at this
            # station and lead, so comparing the raw value against an
            # operational limit discards the one thing the system verified.
            scale, offset = conv
            forecast_value = pick['corrected_value'] * scale + offset
            band_low = (pick['band_low'] * scale + offset
                        if pick.get('band_low') is not None else None)
            band_high = (pick['band_high'] * scale + offset
                         if pick.get('band_high') is not None else None)

            decision, confidence, status_detail = self._evaluate_threshold(
                forecast_value=forecast_value,
                threshold=threshold,
                band_low=band_low,
                band_high=band_high,
            )

            result = {
                "variable": variable,
                "forecast": round(forecast_value, 2),
                "raw_forecast": round(pick['forecast_value'] * scale + offset, 2),
                "bias_corrected": pick.get('bias_scope') in ('local', 'pooled'),
                "bias_scope": pick.get('bias_scope'),
                "band_low": None if band_low is None else round(band_low, 2),
                "band_high": None if band_high is None else round(band_high, 2),
                "threshold_caution_min": threshold.get('caution_min'),
                "threshold_caution_max": threshold.get('caution_max'),
                "threshold_nogo_min": threshold.get('nogo_min'),
                "threshold_nogo_max": threshold.get('nogo_max'),
                "units": t_units,
                "status": decision,
                "detail": status_detail,
                "model": recommended_model,
                "marginal": pick.get('marginal'),
                "station_id": station_id,
                "station_km": round(station_km, 1),
                "stats_as_of": pick.get('stats_as_of'),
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

        # A decision drawn from nothing is not a GO. This is the guard the old
        # version lacked: its loop `continue`d past every failed lookup and
        # fell through to its initialised worst_decision of "GO" at "HIGH".
        if not all_variables:
            return {
                "decision": UNKNOWN,
                "confidence": "NONE",
                "triggering_variables": [],
                "all_variables": [],
                "unevaluated": unevaluated,
                "recommended_model": None,
                "valid_time": valid_time.isoformat(),
                "lead_time_hours": lead_time_hours,
                "station_id": station_id,
                "warning": (
                    f"None of {len(thresholds)} configured thresholds could be "
                    f"evaluated; this is not a GO"),
            }

        # Pick primary model (most commonly recommended)
        primary_model = max(set(recommended_models.values()),
                           key=list(recommended_models.values()).count) if recommended_models else None

        # A partial evaluation cannot be delivered at full confidence: some
        # operational limit was not checked at all.
        if unevaluated and worst_confidence == "HIGH":
            worst_confidence = "MEDIUM"

        return {
            "decision": worst_decision,
            "confidence": worst_confidence,
            "triggering_variables": threshold_results,
            "all_variables": all_variables,
            "unevaluated": unevaluated,
            "recommended_model": primary_model,
            "valid_time": valid_time.isoformat(),
            "lead_time_hours": lead_time_hours,
            "station_id": station_id,
            "station_km": round(station_km, 1),
        }

    # Beyond this, the nearest verified station is not representative enough of
    # the customer's site to carry an operational limit.
    MAX_STATION_KM = 50.0

    def _resolve_station(self, location: Dict[str, Any]) -> Tuple[Optional[str], float]:
        """
        Nearest station that the verification path actually scores.

        ASOS_HINDCAST rows are excluded: they are the historical reanalysis
        series used to build the hindcast lattice and carry no live forecast,
        and they sit at the same coordinates as their METAR twin (SAN and KSAN
        are both 32.7339,-117.1845), so taking the nearest row without
        filtering picks one of the pair arbitrarily.
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT station_id,
                               6371.0 * acos(LEAST(1.0,
                                   cos(radians(%(lat)s)) * cos(radians(lat))
                                 * cos(radians(lon) - radians(%(lon)s))
                                 + sin(radians(%(lat)s)) * sin(radians(lat))
                               )) AS km
                        FROM lattice_stations
                        WHERE obs_type <> 'ASOS_HINDCAST'
                        ORDER BY km
                        LIMIT 1
                    """, {'lat': location['lat'], 'lon': location['lon']})
                    row = cur.fetchone()
        except Exception as e:
            logger.error(f"Station resolution failed: {e}")
            return None, float('inf')

        if not row or row[1] is None or float(row[1]) > self.MAX_STATION_KM:
            return None, float('inf') if not row else float(row[1])
        return row[0], float(row[1])

    def _threshold_conversion(self, variable: str,
                              units: Optional[str]) -> Optional[Tuple[float, float]]:
        """
        (scale, offset) carrying a canonical value into the threshold's units,
        or None when the pair is not mapped.

        None means "refuse to evaluate", never "assume identity". An assumed
        identity is what compared 35 mph against metres per second.
        """
        if units is None:
            return None
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT scale, add_offset FROM threshold_unit_norm
                        WHERE variable = %s AND threshold_unit = %s
                    """, (variable, units))
                    row = cur.fetchone()
        except Exception as e:
            logger.error(f"Threshold unit lookup failed: {e}")
            return None
        return (float(row[0]), float(row[1])) if row else None

    def _evaluate_threshold(
        self,
        forecast_value: float,
        threshold: Dict[str, Any],
        band_low: Optional[float],
        band_high: Optional[float],
    ) -> Tuple[str, str, str]:
        """
        Evaluate one threshold against the corrected forecast and its verified
        band.

        band_low/band_high are the q05/q95 of this model's measured error at
        this station and lead, taken from lattice_model_error_stats and carried
        into the threshold's units by the caller. They are a measurement, so
        the limit is compared against them directly:

            central estimate past the limit      -> that decision, HIGH
            limit falls inside the verified band -> that decision, MEDIUM
            neither                              -> GO

        What this replaces was
            uncertainty_factor = 1.0 + ensemble_spread * 0.1
            adjusted_max = nogo_max / uncertainty_factor
            adjusted_min = nogo_min * uncertainty_factor
        which had two defects beyond the arbitrary 0.1. It used ensemble
        spread, which measures how much the models disagree, in place of error,
        which measures how wrong they have actually been -- the system now
        verifies the latter. And scaling a MINIMUM multiplicatively moves it
        the wrong way whenever the limit is negative: a -5 degC no-go floor
        became -6 degC under a 1.2 factor, loosening the limit precisely when
        uncertainty said to tighten it. Comparing against a band has no sign
        behaviour to get wrong.

        Returns:
            (decision, confidence, detail_message)
        """
        nogo_min = threshold.get('nogo_min')
        nogo_max = threshold.get('nogo_max')
        caution_min = threshold.get('caution_min')
        caution_max = threshold.get('caution_max')
        units = threshold.get('units', '')

        verified = band_low is not None and band_high is not None
        # Without a verified band there is no measured uncertainty to reason
        # with, so the central estimate is all there is and the confidence says
        # so. It is not downgraded to a guess, and no band is invented.
        hi = band_high if verified else forecast_value
        lo = band_low if verified else forecast_value
        inside = "MEDIUM" if verified else "LOW"

        def _d(label, value):
            return f"{label} ({value:g}{' ' + units if units else ''})"

        # NO-GO first: it is the stronger claim and must not be masked by a
        # CAUTION band that also happens to be crossed.
        if nogo_max is not None:
            if forecast_value > nogo_max:
                return ("NO-GO", "HIGH" if verified else "LOW",
                        f"Above {_d('maximum threshold', nogo_max)}")
            if hi > nogo_max:
                return ("NO-GO", inside,
                        f"Verified 95th-percentile error reaches "
                        f"{hi:.1f}{' ' + units if units else ''}, above "
                        f"{_d('maximum threshold', nogo_max)}")

        if nogo_min is not None:
            if forecast_value < nogo_min:
                return ("NO-GO", "HIGH" if verified else "LOW",
                        f"Below {_d('minimum threshold', nogo_min)}")
            if lo < nogo_min:
                return ("NO-GO", inside,
                        f"Verified 5th-percentile error reaches "
                        f"{lo:.1f}{' ' + units if units else ''}, below "
                        f"{_d('minimum threshold', nogo_min)}")

        if caution_max is not None:
            if forecast_value > caution_max:
                return ("CAUTION", "HIGH" if verified else "LOW",
                        f"Above {_d('caution threshold', caution_max)}")
            if hi > caution_max:
                return ("CAUTION", inside,
                        f"Verified band reaches "
                        f"{hi:.1f}{' ' + units if units else ''}, above "
                        f"{_d('caution threshold', caution_max)}")

        if caution_min is not None:
            if forecast_value < caution_min:
                return ("CAUTION", "HIGH" if verified else "LOW",
                        f"Below {_d('caution threshold', caution_min)}")
            if lo < caution_min:
                return ("CAUTION", inside,
                        f"Verified band reaches "
                        f"{lo:.1f}{' ' + units if units else ''}, below "
                        f"{_d('caution threshold', caution_min)}")

        return ("GO", "HIGH" if verified else "LOW",
                "Within safe operating range" if verified else
                "Within safe operating range (no verified error band at this lead)")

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
        """
        Generate a basic explanation without LLM.

        The caveat about unchecked limits is part of the sentence rather than
        an appendix, because this string is what a customer reads and what
        decision_log stores. An unqualified "conditions are within safe
        operating parameters" is a claim about every limit they configured, and
        it was being produced while two of five went unevaluated.
        """
        decision = decision_result['decision']
        triggering_vars = decision_result.get('triggering_variables', [])
        unevaluated = decision_result.get('unevaluated') or []

        checked = len(decision_result.get('all_variables', []))
        if unevaluated:
            names = ', '.join(self._humanize_variable_name(u['variable'])
                              for u in unevaluated)
            caveat = (f" This covers {checked} of "
                      f"{checked + len(unevaluated)} configured limits; "
                      f"{names} could not be checked.")
        else:
            caveat = ""

        if decision == UNKNOWN:
            # Never phrased as clearance. Nothing was checked.
            names = ', '.join(self._humanize_variable_name(u['variable'])
                              for u in unevaluated) or 'any configured limit'
            return (f"No assessment is available for {operation_name}: "
                    f"{names} could not be checked. This is not a clearance to "
                    f"proceed.")

        if decision == "GO":
            return (f"{operation_name} is cleared to proceed. Weather "
                    f"conditions are within safe operating parameters.{caveat}")
        elif decision == "CAUTION":
            if triggering_vars:
                var = triggering_vars[0]
                var_name = self._humanize_variable_name(var['variable'])
                return (f"{operation_name} should proceed with caution. "
                        f"{var_name} is approaching threshold limits "
                        f"({var['detail']}).{caveat}")
            return (f"{operation_name} should proceed with caution due to "
                    f"marginal weather conditions.{caveat}")
        else:  # NO-GO
            if triggering_vars:
                var = triggering_vars[0]
                var_name = self._humanize_variable_name(var['variable'])
                return (f"{operation_name} should be postponed. {var_name} "
                        f"exceeds safe operating limits ({var['detail']})."
                        f"{caveat}")
            return (f"{operation_name} should be postponed due to unsafe "
                    f"weather conditions.{caveat}")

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
