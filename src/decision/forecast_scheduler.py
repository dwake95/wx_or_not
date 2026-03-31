#!/usr/bin/env python3
"""
Forecast Scheduler - Automated Decision Delivery

Runs hourly to generate and deliver operational forecasts to customers.
Evaluates multiple forecast horizons and triggers delivery based on schedule
or decision changes.
"""
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Any
import json

from loguru import logger
import pytz

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection
from src.decision.decision_engine import DecisionEngine


class ForecastScheduler:
    """
    Automated forecast scheduler.

    Runs hourly to:
    1. Check which forecasts are needed for each customer location
    2. Evaluate forecasts using DecisionEngine
    3. Generate explanations
    4. Log to decision_log
    5. Trigger delivery if needed
    """

    def __init__(self):
        """Initialize scheduler."""
        self.engine = DecisionEngine()

    def run(self):
        """Run the scheduler - called every hour by cron."""
        logger.info("=" * 60)
        logger.info("FORECAST SCHEDULER - Hourly Run")
        logger.info(f"Run time: {datetime.now(timezone.utc).isoformat()}")
        logger.info("=" * 60)

        # Get all active customer locations
        locations = self._get_active_locations()
        logger.info(f"Found {len(locations)} active customer locations")

        total_forecasts = 0
        total_delivered = 0

        for location in locations:
            try:
                customer = self._get_customer(location['customer_id'])
                if not customer or not customer['active']:
                    continue

                # Process forecasts for this location
                forecasts_processed, deliveries_made = self._process_location(location, customer)
                total_forecasts += forecasts_processed
                total_delivered += deliveries_made

            except Exception as e:
                logger.error(f"Failed to process location {location['id']}: {e}")
                continue

        logger.info("=" * 60)
        logger.info(f"Scheduler run complete: {total_forecasts} forecasts processed, "
                   f"{total_delivered} deliveries triggered")
        logger.info("=" * 60)

    def _process_location(
        self,
        location: Dict[str, Any],
        customer: Dict[str, Any]
    ) -> tuple[int, int]:
        """
        Process all forecast horizons for a location.

        Returns:
            (forecasts_processed, deliveries_made)
        """
        location_id = location['id']
        customer_id = customer['id']
        location_name = location['name']

        logger.info(f"Processing location: {location_name} (ID: {location_id})")

        # Get forecast horizons for this location
        forecast_horizons = location.get('forecast_horizons', [6, 24, 48, 72])
        if isinstance(forecast_horizons, str):
            forecast_horizons = json.loads(forecast_horizons)

        # Get operations for this location
        operations = self._get_operations(customer_id, location_id)
        if not operations:
            logger.warning(f"No operations configured for location {location_id}")
            return 0, 0

        forecasts_processed = 0
        deliveries_made = 0

        # Get location timezone
        tz = pytz.timezone(location.get('timezone', 'America/Los_Angeles'))
        now = datetime.now(timezone.utc)
        local_time = now.astimezone(tz)

        # Check if this is a scheduled delivery time
        delivery_times = customer.get('delivery_times', ['06:00', '18:00'])
        if isinstance(delivery_times, str):
            delivery_times = json.loads(delivery_times)

        is_delivery_hour = self._is_delivery_hour(local_time, delivery_times)

        for operation_name in operations:
            for lead_hours in forecast_horizons:
                try:
                    valid_time = now + timedelta(hours=lead_hours)

                    # Evaluate forecast
                    decision_result = self.engine.evaluate_forecast(
                        customer_id=customer_id,
                        location_id=location_id,
                        valid_time=valid_time,
                        lead_time_hours=lead_hours,
                        operation_name=operation_name
                    )

                    forecasts_processed += 1

                    # Generate explanation
                    explanation = self.engine.generate_explanation(
                        decision_result=decision_result,
                        customer=customer,
                        operation_name=operation_name,
                        location_name=location_name
                    )

                    # Check if we should deliver
                    should_deliver = False
                    delivery_reason = None

                    # Check if decision changed from last run
                    last_decision = self._get_last_decision(
                        customer_id, location_id, operation_name, lead_hours
                    )

                    if last_decision and last_decision['decision'] != decision_result['decision']:
                        should_deliver = True
                        delivery_reason = "decision_changed"
                        logger.info(f"Decision changed for {operation_name} @ {lead_hours}h: "
                                   f"{last_decision['decision']} -> {decision_result['decision']}")

                    # Check if it's a scheduled delivery time
                    elif is_delivery_hour:
                        should_deliver = True
                        delivery_reason = "scheduled_delivery"

                    # Log the decision (always)
                    log_id = self.engine.log_decision(
                        decision_result=decision_result,
                        explanation=explanation,
                        customer_id=customer_id,
                        location_id=location_id,
                        operation_name=operation_name,
                        delivery_method=None  # Not delivered yet
                    )

                    # Trigger delivery if needed
                    if should_deliver:
                        logger.info(f"Triggering delivery for {operation_name} @ {lead_hours}h "
                                   f"(reason: {delivery_reason})")
                        self._trigger_delivery(
                            log_id=log_id,
                            customer=customer,
                            location=location,
                            operation_name=operation_name,
                            decision_result=decision_result,
                            explanation=explanation
                        )
                        deliveries_made += 1

                except Exception as e:
                    logger.error(f"Failed to process {operation_name} @ {lead_hours}h: {e}")
                    continue

        return forecasts_processed, deliveries_made

    def _is_delivery_hour(self, local_time: datetime, delivery_times: List[str]) -> bool:
        """
        Check if current hour matches a delivery time.

        Args:
            local_time: Current time in location's timezone
            delivery_times: List of delivery times like ["06:00", "18:00"]

        Returns:
            True if this is a delivery hour
        """
        current_hour_minute = local_time.strftime("%H:%M")

        for delivery_time in delivery_times:
            # Allow +/- 5 minutes tolerance
            try:
                target_hour, target_minute = map(int, delivery_time.split(':'))
                current_hour, current_minute = local_time.hour, local_time.minute

                if (current_hour == target_hour and
                    abs(current_minute - target_minute) <= 5):
                    return True
            except Exception as e:
                logger.warning(f"Invalid delivery time format '{delivery_time}': {e}")
                continue

        return False

    def _trigger_delivery(
        self,
        log_id: int,
        customer: Dict[str, Any],
        location: Dict[str, Any],
        operation_name: str,
        decision_result: Dict[str, Any],
        explanation: str
    ):
        """
        Trigger delivery of forecast decision.

        For now, this is a placeholder that would integrate with the delivery module.
        The delivery module (Task 4) will handle actual email/SMS delivery.

        Args:
            log_id: Decision log ID
            customer: Customer info
            location: Location info
            operation_name: Operation name
            decision_result: Decision result dict
            explanation: Plain English explanation
        """
        # Import delivery module (will be created in Task 4)
        try:
            from src.decision.delivery import deliver_forecast

            deliver_forecast(
                log_id=log_id,
                customer=customer,
                location=location,
                operation_name=operation_name,
                decision_result=decision_result,
                explanation=explanation
            )

            # Update decision_log with delivery timestamp
            self._mark_delivered(log_id, delivery_method='email')

        except ImportError:
            logger.warning("Delivery module not yet implemented - skipping delivery")
        except Exception as e:
            logger.error(f"Delivery failed for log_id {log_id}: {e}")

    def _mark_delivered(self, log_id: int, delivery_method: str):
        """Mark a decision log entry as delivered."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        UPDATE decision_log
                        SET delivered_at = %s, delivery_method = %s
                        WHERE id = %s
                    """, (datetime.now(timezone.utc), delivery_method, log_id))
        except Exception as e:
            logger.error(f"Failed to mark log {log_id} as delivered: {e}")

    def _get_active_locations(self) -> List[Dict[str, Any]]:
        """Get all active customer locations."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT cl.id, cl.customer_id, cl.name, cl.lat, cl.lon,
                               cl.timezone, cl.forecast_horizons
                        FROM customer_locations cl
                        JOIN customers c ON cl.customer_id = c.id
                        WHERE cl.active = true AND c.active = true
                    """)
                    rows = cur.fetchall()
                    return [
                        {
                            'id': row[0],
                            'customer_id': row[1],
                            'name': row[2],
                            'lat': row[3],
                            'lon': row[4],
                            'timezone': row[5],
                            'forecast_horizons': row[6]
                        }
                        for row in rows
                    ]
        except Exception as e:
            logger.error(f"Failed to get active locations: {e}")
        return []

    def _get_customer(self, customer_id: int) -> Optional[Dict[str, Any]]:
        """Get customer details."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT id, name, industry, contact_email, contact_phone,
                               active, delivery_times
                        FROM customers
                        WHERE id = %s
                    """, (customer_id,))
                    row = cur.fetchone()
                    if row:
                        return {
                            'id': row[0],
                            'name': row[1],
                            'industry': row[2],
                            'contact_email': row[3],
                            'contact_phone': row[4],
                            'active': row[5],
                            'delivery_times': row[6]
                        }
        except Exception as e:
            logger.error(f"Failed to get customer {customer_id}: {e}")
        return None

    def _get_operations(self, customer_id: int, location_id: int) -> List[str]:
        """Get list of unique operation names for this customer/location."""
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT DISTINCT operation_name
                        FROM operational_thresholds
                        WHERE customer_id = %s AND location_id = %s
                        ORDER BY operation_name
                    """, (customer_id, location_id))
                    rows = cur.fetchall()
                    return [row[0] for row in rows]
        except Exception as e:
            logger.error(f"Failed to get operations: {e}")
        return []

    def _get_last_decision(
        self,
        customer_id: int,
        location_id: int,
        operation_name: str,
        lead_time_hours: int
    ) -> Optional[Dict[str, Any]]:
        """
        Get the most recent decision for this operation/lead time.

        Used to detect if decision has changed since last run.
        """
        try:
            with get_db_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        SELECT decision, confidence, created_at
                        FROM decision_log
                        WHERE customer_id = %s
                          AND location_id = %s
                          AND operation_name = %s
                          AND lead_time_hours = %s
                        ORDER BY created_at DESC
                        LIMIT 1
                    """, (customer_id, location_id, operation_name, lead_time_hours))
                    row = cur.fetchone()
                    if row:
                        return {
                            'decision': row[0],
                            'confidence': row[1],
                            'created_at': row[2]
                        }
        except Exception as e:
            logger.error(f"Failed to get last decision: {e}")
        return None


def main():
    """CLI entry point - run the scheduler."""
    scheduler = ForecastScheduler()
    scheduler.run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
