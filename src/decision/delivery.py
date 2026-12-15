#!/usr/bin/env python3
"""
Delivery Module - Email Delivery for Forecast Decisions

Handles delivery of operational forecast decisions to customers via:
- Email (HTML formatted via Resend API)
- SMS (future)
- API webhook (future)
"""
import sys
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Dict, Any, Optional

import resend
from loguru import logger

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.config.settings import settings
import os


class DeliveryModule:
    """
    Handles delivery of forecast decisions to customers via Resend.
    """

    def __init__(self):
        """Initialize delivery module with Resend configuration."""
        api_key = os.getenv('RESEND_API_KEY', '')
        if api_key:
            resend.api_key = api_key
        self.from_address = os.getenv('RESEND_FROM', 'forecasts@tackship.com')
        self.email_enabled = bool(api_key)

    def deliver_forecast(
        self,
        log_id: int,
        customer: Dict[str, Any],
        location: Dict[str, Any],
        operation_name: str,
        decision_result: Dict[str, Any],
        explanation: str
    ) -> bool:
        """
        Deliver forecast decision to customer.

        Args:
            log_id: Decision log ID
            customer: Customer info dict
            location: Location info dict
            operation_name: Operation name
            decision_result: Decision result from DecisionEngine
            explanation: Plain English explanation

        Returns:
            True if delivery successful
        """
        contact_email = customer.get('contact_email')
        if not contact_email:
            logger.warning(f"No contact email for customer {customer['id']}")
            return False

        # Build email
        subject = self._build_subject(operation_name, decision_result)
        html_body = self._build_html_email(
            customer=customer,
            location=location,
            operation_name=operation_name,
            decision_result=decision_result,
            explanation=explanation
        )

        # Send email
        return self._send_email(
            to_email=contact_email,
            subject=subject,
            html_body=html_body,
            customer_name=customer.get('name', '')
        )

    def _build_subject(self, operation_name: str, decision_result: Dict[str, Any]) -> str:
        """Build email subject line."""
        decision = decision_result['decision']
        lead_hours = decision_result['lead_time_hours']

        emoji = {
            'GO': '🟢',
            'CAUTION': '🟡',
            'NO-GO': '🔴',
            'UNKNOWN': '⚪',
        }.get(decision, '⚪')

        return f"{emoji} {decision}: {operation_name} - {lead_hours}hr Forecast"

    def _build_html_email(
        self,
        customer: Dict[str, Any],
        location: Dict[str, Any],
        operation_name: str,
        decision_result: Dict[str, Any],
        explanation: str
    ) -> str:
        """
        Build HTML email body with colored header and forecast details.

        Args:
            customer: Customer info
            location: Location info
            operation_name: Operation name
            decision_result: Decision result
            explanation: Plain English explanation

        Returns:
            HTML string
        """
        decision = decision_result['decision']
        confidence = decision_result['confidence']
        lead_hours = decision_result['lead_time_hours']
        valid_time_utc = datetime.fromisoformat(decision_result['valid_time'])
        # Convert to location's local timezone
        location_tz = location.get('timezone', 'America/Los_Angeles')
        try:
            local_tz = ZoneInfo(location_tz)
            valid_time = valid_time_utc.astimezone(local_tz)
            tz_abbr = valid_time.strftime('%Z')
        except Exception:
            valid_time = valid_time_utc
            tz_abbr = 'UTC'

        # Color scheme
        color_map = {
            'GO': {'bg': '#28a745', 'text': '#ffffff', 'emoji': '🟢'},
            'CAUTION': {'bg': '#ffc107', 'text': '#000000', 'emoji': '🟡'},
            'NO-GO': {'bg': '#dc3545', 'text': '#ffffff', 'emoji': '🔴'},
            'UNKNOWN': {'bg': '#6c757d', 'text': '#ffffff', 'emoji': '⚪'},
        }
        colors = color_map.get(decision, {'bg': '#6c757d', 'text': '#ffffff', 'emoji': '⚪'})

        # Build weather conditions table
        conditions_rows = ""
        for var in decision_result.get('all_variables', []):
            var_name = self._humanize_variable_name(var['variable'])
            forecast_val = var['forecast']
            units = var['units']
            # Defaulted to 'GO' here, which rendered a green badge for a
            # variable whose status was absent -- the same failure as the
            # engine's GO-from-nothing, carried into what the customer reads.
            status = var.get('status') or 'UNKNOWN'

            status_badge = {
                'GO': '<span style="background: #28a745; color: white; padding: 2px 8px; border-radius: 4px; font-size: 11px;">GO</span>',
                'CAUTION': '<span style="background: #ffc107; color: black; padding: 2px 8px; border-radius: 4px; font-size: 11px;">CAUTION</span>',
                'NO-GO': '<span style="background: #dc3545; color: white; padding: 2px 8px; border-radius: 4px; font-size: 11px;">NO-GO</span>',
                'UNKNOWN': '<span style="background: #6c757d; color: white; padding: 2px 8px; border-radius: 4px; font-size: 11px;">NOT CHECKED</span>',
            }.get(status, '<span style="background: #6c757d; color: white; padding: 2px 8px; border-radius: 4px; font-size: 11px;">NOT CHECKED</span>')

            conditions_rows += f"""
                <tr>
                    <td style="padding: 8px; border-bottom: 1px solid #dee2e6;">{var_name}</td>
                    <td style="padding: 8px; border-bottom: 1px solid #dee2e6; text-align: right;">
                        <strong>{forecast_val:.1f} {units}</strong>
                    </td>
                    <td style="padding: 8px; border-bottom: 1px solid #dee2e6; text-align: center;">{status_badge}</td>
                </tr>
            """

        html = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Operational Forecast - {operation_name}</title>
</head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; margin: 0; padding: 0; background-color: #f8f9fa;">
    <div style="max-width: 600px; margin: 20px auto; background: white; border-radius: 8px; overflow: hidden; box-shadow: 0 2px 8px rgba(0,0,0,0.1);">

        <!-- Header -->
        <div style="background: {colors['bg']}; color: {colors['text']}; padding: 30px 20px; text-align: center;">
            <div style="font-size: 64px; margin-bottom: 10px;">{colors['emoji']}</div>
            <h1 style="margin: 0; font-size: 32px; font-weight: 600;">{decision}</h1>
            <p style="margin: 10px 0 0 0; font-size: 16px; opacity: 0.9;">{confidence} Confidence</p>
        </div>

        <!-- Main Content -->
        <div style="padding: 30px 20px;">

            <!-- Operation Info -->
            <div style="background: #f8f9fa; padding: 15px; border-radius: 6px; margin-bottom: 20px;">
                <h2 style="margin: 0 0 10px 0; font-size: 18px; color: #212529;">
                    {operation_name}
                </h2>
                <p style="margin: 5px 0; color: #6c757d; font-size: 14px;">
                    📍 {location.get('name', 'Location')}<br>
                    🕐 Valid: {valid_time.strftime('%A, %B %d at %I:%M %p')} {tz_abbr}<br>
                    ⏱️ Lead time: {lead_hours} hours
                </p>
            </div>

            <!-- Explanation -->
            <div style="margin-bottom: 25px;">
                <h3 style="margin: 0 0 10px 0; font-size: 16px; color: #212529;">Weather Impact Summary</h3>
                <p style="margin: 0; line-height: 1.6; color: #495057; font-size: 15px;">
                    {explanation}
                </p>
            </div>

            <!-- Weather Conditions Table -->
            <div style="margin-bottom: 20px;">
                <h3 style="margin: 0 0 10px 0; font-size: 16px; color: #212529;">Forecast Conditions</h3>
                <table style="width: 100%; border-collapse: collapse; font-size: 14px;">
                    <thead>
                        <tr style="background: #f8f9fa;">
                            <th style="padding: 10px 8px; text-align: left; border-bottom: 2px solid #dee2e6;">Parameter</th>
                            <th style="padding: 10px 8px; text-align: right; border-bottom: 2px solid #dee2e6;">Forecast</th>
                            <th style="padding: 10px 8px; text-align: center; border-bottom: 2px solid #dee2e6;">Status</th>
                        </tr>
                    </thead>
                    <tbody>
                        {conditions_rows}
                    </tbody>
                </table>
            </div>

            <!-- Triggering Factors (if any) -->
            {self._build_triggering_factors_section(decision_result)}

        </div>

        <!-- Footer -->
        <div style="background: #f8f9fa; padding: 20px; text-align: center; color: #6c757d; font-size: 12px; border-top: 1px solid #dee2e6;">
            <p style="margin: 0 0 5px 0;">
                Weather Impact Forecast System
            </p>
            <p style="margin: 0;">
                Generated at {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}
            </p>
            <p style="margin: 10px 0 0 0; font-size: 11px; color: #adb5bd;">
                This forecast is for operational planning only. Always follow your organization's safety protocols.
            </p>
        </div>

    </div>
</body>
</html>
        """
        return html

    def _build_triggering_factors_section(self, decision_result: Dict[str, Any]) -> str:
        """Build section showing which thresholds were exceeded."""
        triggering_vars = decision_result.get('triggering_variables', [])
        if not triggering_vars:
            return ""

        rows = ""
        for var in triggering_vars:
            var_name = self._humanize_variable_name(var['variable'])
            forecast_val = var['forecast']
            units = var['units']
            detail = var.get('detail', '')

            rows += f"""
                <tr>
                    <td style="padding: 8px; border-bottom: 1px solid #dee2e6;">⚠️ {var_name}</td>
                    <td style="padding: 8px; border-bottom: 1px solid #dee2e6; text-align: right;">
                        <strong>{forecast_val:.1f} {units}</strong><br>
                        <span style="font-size: 12px; color: #6c757d;">{detail}</span>
                    </td>
                </tr>
            """

        return f"""
            <div style="margin-bottom: 20px; border: 2px solid #ffc107; border-radius: 6px; padding: 15px; background: #fff9e6;">
                <h3 style="margin: 0 0 10px 0; font-size: 16px; color: #856404;">
                    ⚠️ Threshold Alerts
                </h3>
                <table style="width: 100%; font-size: 14px;">
                    {rows}
                </table>
            </div>
        """

    def _humanize_variable_name(self, variable: str) -> str:
        """Convert technical variable name to human-readable."""
        mapping = {
            'temperature_2m': 'Temperature',
            'wind_speed_10m': 'Wind Speed',
            'wind_gust_10m': 'Wind Gusts',
            'precipitation': 'Precipitation',
            'precipitation_rate': 'Rainfall Rate',
            'visibility': 'Visibility',
            'wave_height': 'Wave Height',
            'cape': 'Lightning Risk',
            'relative_humidity': 'Humidity',
            'dewpoint_2m': 'Dewpoint',
            'surface_pressure': 'Pressure'
        }
        return mapping.get(variable, variable.replace('_', ' ').title())

    def _send_email(self, to_email: str, subject: str, html_body: str, customer_name: str = '') -> bool:
        """
        Send email via Resend API.

        Args:
            to_email: Recipient email address
            subject: Email subject
            html_body: HTML email body
            customer_name: Recipient display name (optional)

        Returns:
            True if sent successfully
        """
        if not self.email_enabled:
            logger.warning("Resend not configured - email not sent (set RESEND_API_KEY in .env)")
            logger.info(f"Would send email to {to_email}: {subject}")
            self._write_email_to_file(to_email, subject, html_body)
            return True

        try:
            to = f"{customer_name} <{to_email}>" if customer_name else to_email

            params = {
                "from": self.from_address,
                "to": [to],
                "subject": subject,
                "html": html_body,
            }

            response = resend.Emails.send(params)
            logger.info(f"Email sent via Resend to {to_email} — id: {response.get('id', 'unknown')}")
            return True

        except Exception as e:
            logger.error(f"Failed to send email via Resend: {e}")
            return False

    def _write_email_to_file(self, to_email: str, subject: str, html_body: str):
        """Write email to file for testing (when SMTP disabled)."""
        output_dir = Path('/tmp/weather-forecasts')
        output_dir.mkdir(exist_ok=True)

        timestamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')
        filename = output_dir / f"forecast_{timestamp}.html"

        with open(filename, 'w') as f:
            f.write(f"<!-- To: {to_email} -->\n")
            f.write(f"<!-- Subject: {subject} -->\n")
            f.write(html_body)

        logger.info(f"Email written to {filename}")


# Singleton instance
_delivery = None


def deliver_forecast(**kwargs) -> bool:
    """
    Module-level function for easy import.

    Usage:
        from src.decision.delivery import deliver_forecast
        deliver_forecast(log_id=123, customer=..., ...)
    """
    global _delivery
    if _delivery is None:
        _delivery = DeliveryModule()
    return _delivery.deliver_forecast(**kwargs)


def main():
    """Test the delivery module."""
    logger.info("Testing email delivery module...")

    # Mock data
    customer = {
        'id': 1,
        'name': 'Test Construction Co',
        'industry': 'construction',
        'contact_email': 'test@example.com'
    }

    location = {
        'id': 1,
        'name': 'Downtown Construction Site',
        'lat': 34.05,
        'lon': -118.25
    }

    decision_result = {
        'decision': 'CAUTION',
        'confidence': 'MEDIUM',
        'valid_time': (datetime.now(timezone.utc)).isoformat(),
        'lead_time_hours': 24,
        'recommended_model': 'HRRR',
        'triggering_variables': [
            {
                'variable': 'wind_speed_10m',
                'forecast': 28.5,
                'units': 'mph',
                'status': 'CAUTION',
                'detail': 'Approaching maximum threshold (25.0 mph)'
            }
        ],
        'all_variables': [
            {
                'variable': 'wind_speed_10m',
                'forecast': 28.5,
                'units': 'mph',
                'status': 'CAUTION'
            },
            {
                'variable': 'temperature_2m',
                'forecast': 72.3,
                'units': 'degF',
                'status': 'GO'
            },
            {
                'variable': 'precipitation_rate',
                'forecast': 0.0,
                'units': 'in/hr',
                'status': 'GO'
            }
        ]
    }

    explanation = ("Crane operations should proceed with caution over the next 24 hours. "
                  "Wind speeds are forecast to reach 28 mph, approaching the operational threshold "
                  "of 25 mph. Monitor conditions closely and be prepared to secure the crane if winds increase further.")

    delivery = DeliveryModule()
    success = delivery.deliver_forecast(
        log_id=999,
        customer=customer,
        location=location,
        operation_name="Crane Operations",
        decision_result=decision_result,
        explanation=explanation
    )

    if success:
        logger.info("✓ Test email delivery successful")
        return 0
    else:
        logger.error("✗ Test email delivery failed")
        return 1


if __name__ == '__main__':
    sys.exit(main())
