#!/usr/bin/env python3
"""Quick script to check variable distribution in database."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src.utils.database import get_db_connection

with get_db_connection() as conn:
    with conn.cursor() as cur:
        print("\n=== Recent Variable Collection (last 6 hours) ===")
        cur.execute("""
            SELECT model_name, variable, COUNT(*) as count
            FROM model_forecasts
            WHERE created_at > NOW() - INTERVAL '6 hours'
            GROUP BY model_name, variable
            ORDER BY model_name, variable
        """)

        results = cur.fetchall()
        for model, var, count in results:
            print(f"{model:10s} | {var:20s} | {count:,} records")

        print(f"\n=== Total: {len(results)} unique model+variable combinations ===\n")
