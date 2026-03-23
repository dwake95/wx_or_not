#!/usr/bin/env python3
"""
Climate Indices Collector

Downloads climate teleconnection indices for use as ML features:
- ENSO Nino 3.4 index (from NOAA CPC)
- PDO (Pacific Decadal Oscillation) index (from NCEI)
- MJO phase (from CPC, gracefully skipped if unavailable)

These indices influence large-scale weather patterns and can improve
model selection recommendations.
"""
import sys
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, List, Optional
import requests
from loguru import logger

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.utils.database import get_db_connection

# Data source URLs
ENSO_URL = "https://www.cpc.ncep.noaa.gov/data/indices/sstoi.indices"
PDO_URL = "https://www.ncei.noaa.gov/pub/data/cmb/ersst/v5/index/ersst.v5.pdo.dat"
MJO_URL = "https://www.cpc.ncep.noaa.gov/products/precip/CWlink/daily_mjo_index/pentad.mjo.indices.txt"


def ensure_climate_indices_table():
    """Create the climate_indices table if it doesn't exist."""
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS climate_indices (
                        id SERIAL PRIMARY KEY,
                        index_name VARCHAR(50) NOT NULL,
                        year INTEGER NOT NULL,
                        month INTEGER NOT NULL,
                        value FLOAT NOT NULL,
                        source_url TEXT,
                        collected_at TIMESTAMPTZ DEFAULT NOW(),
                        UNIQUE(index_name, year, month)
                    );
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_climate_indices_name_date
                    ON climate_indices(index_name, year, month);
                """)
                conn.commit()
                logger.info("climate_indices table ready")
    except Exception as e:
        logger.error(f"Failed to create climate_indices table: {e}")
        raise


def download_text(url: str, timeout: int = 60) -> Optional[str]:
    """Download text content from a URL."""
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        return response.text
    except requests.exceptions.RequestException as e:
        logger.warning(f"Failed to download {url}: {e}")
        return None


def parse_enso_nino34(text: str) -> List[Dict]:
    """
    Parse NOAA CPC ENSO SST indices file.

    The file has columns: YEAR MON NINO1+2_APTS NINO3_APTS NINO4_APTS NINO3.4_APTS
    We extract the Nino 3.4 index (last column pair: value and anomaly).
    """
    records = []
    for line in text.strip().split('\n'):
        line = line.strip()
        if not line or line.startswith('YEAR') or line.startswith('APTS'):
            continue
        parts = line.split()
        if len(parts) < 4:
            continue
        try:
            year = int(parts[0])
            month = int(parts[1])
            # Nino 3.4 anomaly is typically in columns 8-9 (0-indexed)
            # Format: YEAR MON NINO1+2 ANOM NINO3 ANOM NINO4 ANOM NINO3.4 ANOM
            # Use the Nino 3.4 anomaly value
            if len(parts) >= 10:
                nino34_anom = float(parts[9])  # Nino 3.4 anomaly
            elif len(parts) >= 8:
                nino34_anom = float(parts[7])
            else:
                continue
            records.append({
                'index_name': 'enso_nino34',
                'year': year,
                'month': month,
                'value': nino34_anom,
                'source_url': ENSO_URL,
            })
        except (ValueError, IndexError):
            continue
    logger.info(f"Parsed {len(records)} ENSO Nino 3.4 records")
    return records


def parse_pdo(text: str) -> List[Dict]:
    """
    Parse NCEI PDO index file.

    Format: Year Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec
    """
    records = []
    month_names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                   'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    header_seen = False

    for line in text.strip().split('\n'):
        line = line.strip()
        if not line:
            continue
        # Skip header lines
        if 'Year' in line or 'PDO' in line or line.startswith('#'):
            header_seen = True
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            year = int(parts[0])
            if year < 1900 or year > 2100:
                continue
            for month_idx, val_str in enumerate(parts[1:13], 1):
                try:
                    value = float(val_str)
                    # Skip missing values (often 99.99 or 99.9)
                    if abs(value) > 90:
                        continue
                    records.append({
                        'index_name': 'pdo',
                        'year': year,
                        'month': month_idx,
                        'value': value,
                        'source_url': PDO_URL,
                    })
                except ValueError:
                    continue
        except ValueError:
            continue

    logger.info(f"Parsed {len(records)} PDO records")
    return records


def parse_mjo(text: str) -> List[Dict]:
    """
    Parse CPC MJO index file.

    Extract the MJO phase (1-8) and amplitude.
    """
    records = []
    for line in text.strip().split('\n'):
        line = line.strip()
        if not line or line.startswith('#') or not line[0].isdigit():
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        try:
            year = int(parts[0])
            month = int(parts[1])
            # MJO phase is typically in the data
            if len(parts) >= 6:
                phase = float(parts[4])
                amplitude = float(parts[5]) if len(parts) > 5 else 0.0
                records.append({
                    'index_name': 'mjo_phase',
                    'year': year,
                    'month': month,
                    'value': phase,
                    'source_url': MJO_URL,
                })
        except (ValueError, IndexError):
            continue

    logger.info(f"Parsed {len(records)} MJO records")
    return records


def store_records(records: List[Dict]) -> int:
    """Store climate index records in database with upsert."""
    if not records:
        return 0

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                insert_query = """
                    INSERT INTO climate_indices (index_name, year, month, value, source_url)
                    VALUES (%(index_name)s, %(year)s, %(month)s, %(value)s, %(source_url)s)
                    ON CONFLICT (index_name, year, month)
                    DO UPDATE SET value = EXCLUDED.value,
                                  collected_at = NOW()
                """
                cur.executemany(insert_query, records)
                conn.commit()
                inserted = cur.rowcount
                logger.info(f"Stored {inserted} climate index records")
                return inserted
    except Exception as e:
        logger.error(f"Failed to store climate indices: {e}")
        return 0


def collect_enso() -> int:
    """Download and store ENSO Nino 3.4 index."""
    logger.info("Collecting ENSO Nino 3.4 index...")
    text = download_text(ENSO_URL)
    if text is None:
        return 0
    records = parse_enso_nino34(text)
    return store_records(records)


def collect_pdo() -> int:
    """Download and store PDO index."""
    logger.info("Collecting PDO index...")
    text = download_text(PDO_URL)
    if text is None:
        return 0
    records = parse_pdo(text)
    return store_records(records)


def collect_mjo() -> int:
    """Download and store MJO phase (gracefully skip if unavailable)."""
    logger.info("Attempting to collect MJO phase...")
    text = download_text(MJO_URL, timeout=30)
    if text is None:
        logger.warning("MJO data unavailable - skipping (this is expected)")
        return 0
    records = parse_mjo(text)
    return store_records(records)


def collect_all_indices() -> Dict[str, int]:
    """Collect all climate indices."""
    ensure_climate_indices_table()

    results = {}
    results['enso'] = collect_enso()
    results['pdo'] = collect_pdo()
    results['mjo'] = collect_mjo()

    total = sum(results.values())
    logger.info(f"Climate indices collection complete: {total} total records")
    return results


def get_current_indices() -> Dict[str, float]:
    """
    Get the most recent climate index values.

    Returns:
        Dictionary with index names and their latest values
    """
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT DISTINCT ON (index_name)
                        index_name, value, year, month
                    FROM climate_indices
                    ORDER BY index_name, year DESC, month DESC
                """)
                rows = cur.fetchall()
                return {
                    row[0]: {'value': row[1], 'year': row[2], 'month': row[3]}
                    for row in rows
                }
    except Exception as e:
        logger.error(f"Failed to get current indices: {e}")
        return {}


def get_enso_phase(nino34_value: float) -> str:
    """Classify ENSO phase from Nino 3.4 anomaly."""
    if nino34_value >= 0.5:
        return 'el_nino'
    elif nino34_value <= -0.5:
        return 'la_nina'
    else:
        return 'neutral'


def main():
    """Main entry point for climate indices collector."""
    logger.info("=" * 60)
    logger.info("CLIMATE INDICES COLLECTOR")
    logger.info("=" * 60)

    results = collect_all_indices()

    logger.info("=" * 60)
    logger.info("Collection Summary:")
    for index_name, count in results.items():
        logger.info(f"  {index_name}: {count} records")
    logger.info("=" * 60)

    # Show current values
    current = get_current_indices()
    if current:
        logger.info("Current index values:")
        for name, info in current.items():
            logger.info(f"  {name}: {info['value']:.3f} ({info['year']}-{info['month']:02d})")
            if name == 'enso_nino34':
                phase = get_enso_phase(info['value'])
                logger.info(f"    ENSO phase: {phase}")

    return 0


if __name__ == '__main__':
    sys.exit(main())
