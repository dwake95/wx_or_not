#!/usr/bin/env python3
"""
Archive Verified Forecasts to Compressed Parquet Files

Archives model_forecasts records that:
1. Have been verified (exist in verification_scores) and are older than 30 days
2. Are unverified but older than 90 days (marked as unverified in manifest)

Exports to: /data/weather/archive/YYYY/MM/MODEL_NAME/variable_YYYYMMDD.parquet.gz
Falls back to: ~/projects/weather-model-selector/archive/ if NAS not mounted.

Maintains a manifest at archive_root/manifest.json tracking all archived data.

Cron: 0 3 * * 0 (weekly Sunday 3am, after HRRR backfill chunk)
"""
import sys
import json
import argparse
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Any, Optional
import time

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from loguru import logger
import pandas as pd

from src.utils.database import get_db_connection
from src.config import settings


# Configure logging
LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)


# Archive configuration
VERIFIED_AGE_DAYS = 30
UNVERIFIED_AGE_DAYS = 90
BATCH_SIZE = 50000  # Records per batch for export/delete
NAS_ARCHIVE_PATH = Path("/data/weather/archive")
FALLBACK_ARCHIVE_PATH = Path.home() / "projects" / "weather-model-selector" / "archive"


def get_archive_root() -> Path:
    """
    Determine archive root path.

    Checks if /data/weather is mounted (NAS/sdb2), falls back to local path.

    Returns:
        Path to archive root directory
    """
    if NAS_ARCHIVE_PATH.parent.is_mount() or NAS_ARCHIVE_PATH.parent.exists():
        # Check we can actually write there
        try:
            NAS_ARCHIVE_PATH.mkdir(parents=True, exist_ok=True)
            test_file = NAS_ARCHIVE_PATH / ".write_test"
            test_file.touch()
            test_file.unlink()
            logger.info(f"Using NAS archive path: {NAS_ARCHIVE_PATH}")
            return NAS_ARCHIVE_PATH
        except (PermissionError, OSError) as e:
            logger.warning(f"Cannot write to NAS path: {e}")

    logger.info(f"Falling back to local archive path: {FALLBACK_ARCHIVE_PATH}")
    FALLBACK_ARCHIVE_PATH.mkdir(parents=True, exist_ok=True)
    return FALLBACK_ARCHIVE_PATH


def load_manifest(archive_root: Path) -> Dict[str, Any]:
    """
    Load or create the archive manifest.

    Args:
        archive_root: Archive root directory

    Returns:
        Manifest dictionary
    """
    manifest_path = archive_root / "manifest.json"
    if manifest_path.exists():
        with open(manifest_path, 'r') as f:
            return json.load(f)

    return {
        'created_at': datetime.now(timezone.utc).isoformat(),
        'last_updated': None,
        'archive_root': str(archive_root),
        'total_records_archived': 0,
        'total_files': 0,
        'entries': []
    }


def save_manifest(archive_root: Path, manifest: Dict[str, Any]):
    """
    Save the archive manifest.

    Args:
        archive_root: Archive root directory
        manifest: Manifest dictionary
    """
    manifest['last_updated'] = datetime.now(timezone.utc).isoformat()
    manifest_path = archive_root / "manifest.json"

    # Write atomically via temp file
    tmp_path = manifest_path.with_suffix('.json.tmp')
    with open(tmp_path, 'w') as f:
        json.dump(manifest, f, indent=2, default=str)
    tmp_path.rename(manifest_path)

    logger.info(f"Manifest saved: {manifest['total_files']} files, "
               f"{manifest['total_records_archived']} records")


def get_verified_forecast_ids(cutoff_time: datetime) -> List[int]:
    """
    Find model_forecasts IDs that have been verified and are older than cutoff.

    Args:
        cutoff_time: Records with valid_time before this are eligible

    Returns:
        List of forecast IDs
    """
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT DISTINCT mf.id
                    FROM model_forecasts mf
                    INNER JOIN verification_scores vs
                        ON mf.model_name = vs.model_name
                        AND mf.valid_time = vs.valid_time
                        AND mf.variable = vs.variable
                    WHERE mf.valid_time < %s
                    ORDER BY mf.id
                """, (cutoff_time,))
                return [row[0] for row in cur.fetchall()]
    except Exception as e:
        logger.error(f"Error querying verified forecasts: {e}")
        return []


def get_unverified_forecast_ids(cutoff_time: datetime) -> List[int]:
    """
    Find model_forecasts IDs that are unverified and older than cutoff.

    Args:
        cutoff_time: Records with valid_time before this are eligible

    Returns:
        List of forecast IDs
    """
    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT mf.id
                    FROM model_forecasts mf
                    LEFT JOIN verification_scores vs
                        ON mf.model_name = vs.model_name
                        AND mf.valid_time = vs.valid_time
                        AND mf.variable = vs.variable
                    WHERE mf.valid_time < %s
                      AND vs.id IS NULL
                    ORDER BY mf.id
                """, (cutoff_time,))
                return [row[0] for row in cur.fetchall()]
    except Exception as e:
        logger.error(f"Error querying unverified forecasts: {e}")
        return []


def export_records_to_parquet(record_ids: List[int], archive_root: Path,
                              verified: bool) -> List[Dict[str, Any]]:
    """
    Export forecast records to compressed parquet files.

    Organizes files as: YYYY/MM/MODEL_NAME/variable_YYYYMMDD.parquet.gz

    Args:
        record_ids: List of model_forecasts IDs to export
        archive_root: Root archive directory
        verified: Whether these records are verified

    Returns:
        List of manifest entries for exported files
    """
    if not record_ids:
        return []

    manifest_entries = []

    try:
        # Process in batches to avoid memory issues
        for batch_start in range(0, len(record_ids), BATCH_SIZE):
            batch_ids = record_ids[batch_start:batch_start + BATCH_SIZE]

            with get_db_connection() as conn:
                # Read batch into DataFrame
                placeholders = ','.join(['%s'] * len(batch_ids))
                query = f"""
                    SELECT id, model_name, init_time, valid_time, lead_time_hours,
                           location_lat, location_lon, variable, value, units, created_at
                    FROM model_forecasts
                    WHERE id IN ({placeholders})
                    ORDER BY model_name, variable, valid_time
                """
                df = pd.read_sql_query(query, conn, params=batch_ids)

            if df.empty:
                continue

            # Group by model_name, variable, and date for file organization
            df['valid_date'] = pd.to_datetime(df['valid_time']).dt.date

            for (model_name, variable, valid_date), group_df in df.groupby(
                ['model_name', 'variable', 'valid_date']
            ):
                year = valid_date.strftime('%Y')
                month = valid_date.strftime('%m')
                date_str = valid_date.strftime('%Y%m%d')

                # Build output path
                output_dir = archive_root / year / month / model_name
                output_dir.mkdir(parents=True, exist_ok=True)
                output_file = output_dir / f"{variable}_{date_str}.parquet.gz"

                # If file already exists, append (read existing + concat)
                if output_file.exists():
                    existing_df = pd.read_parquet(output_file)
                    group_df = pd.concat([existing_df, group_df], ignore_index=True)
                    group_df = group_df.drop_duplicates(subset=['id'])

                # Drop the helper column before saving
                save_df = group_df.drop(columns=['valid_date'], errors='ignore')

                # Write compressed parquet
                save_df.to_parquet(
                    output_file,
                    compression='gzip',
                    index=False
                )

                file_size = output_file.stat().st_size

                manifest_entries.append({
                    'file': str(output_file.relative_to(archive_root)),
                    'model_name': model_name,
                    'variable': variable,
                    'date': date_str,
                    'records': len(save_df),
                    'size_bytes': file_size,
                    'verified': verified,
                    'archived_at': datetime.now(timezone.utc).isoformat(),
                })

                logger.info(f"Exported {len(save_df)} records to {output_file.name} "
                           f"({file_size / 1024:.1f} KB)")

    except Exception as e:
        logger.error(f"Error exporting records to parquet: {e}")
        import traceback
        logger.error(traceback.format_exc())

    return manifest_entries


def delete_archived_records(record_ids: List[int], dry_run: bool = False) -> int:
    """
    Delete archived records from model_forecasts table.

    Deletes in batches to avoid long locks.

    Args:
        record_ids: List of IDs to delete
        dry_run: If True, don't actually delete

    Returns:
        Number of records deleted
    """
    if not record_ids:
        return 0

    if dry_run:
        logger.info(f"[DRY RUN] Would delete {len(record_ids)} records")
        return len(record_ids)

    total_deleted = 0

    try:
        with get_db_connection() as conn:
            with conn.cursor() as cur:
                for batch_start in range(0, len(record_ids), BATCH_SIZE):
                    batch_ids = record_ids[batch_start:batch_start + BATCH_SIZE]
                    placeholders = ','.join(['%s'] * len(batch_ids))

                    cur.execute(
                        f"DELETE FROM model_forecasts WHERE id IN ({placeholders})",
                        batch_ids
                    )
                    deleted = cur.rowcount
                    conn.commit()
                    total_deleted += deleted

                    logger.info(f"Deleted batch: {deleted} records "
                               f"(total: {total_deleted}/{len(record_ids)})")

                    # Brief pause between batches
                    time.sleep(0.5)

    except Exception as e:
        logger.error(f"Error deleting archived records: {e}")

    return total_deleted


def run_archive(dry_run: bool = False) -> Dict[str, Any]:
    """
    Main archive workflow.

    1. Find verified forecasts older than 30 days
    2. Find unverified forecasts older than 90 days
    3. Export to compressed parquet
    4. Delete from database
    5. Update manifest

    Args:
        dry_run: If True, don't modify database or write files

    Returns:
        Archive statistics
    """
    stats = {
        'verified_found': 0,
        'unverified_found': 0,
        'files_written': 0,
        'records_exported': 0,
        'records_deleted': 0,
        'success': True
    }

    archive_root = get_archive_root()
    manifest = load_manifest(archive_root)

    now = datetime.now(timezone.utc)
    verified_cutoff = now - timedelta(days=VERIFIED_AGE_DAYS)
    unverified_cutoff = now - timedelta(days=UNVERIFIED_AGE_DAYS)

    logger.info(f"Verified cutoff: {verified_cutoff.strftime('%Y-%m-%d')} ({VERIFIED_AGE_DAYS} days)")
    logger.info(f"Unverified cutoff: {unverified_cutoff.strftime('%Y-%m-%d')} ({UNVERIFIED_AGE_DAYS} days)")

    # Step 1: Find verified forecasts to archive
    logger.info("Finding verified forecasts to archive...")
    verified_ids = get_verified_forecast_ids(verified_cutoff)
    stats['verified_found'] = len(verified_ids)
    logger.info(f"Found {len(verified_ids)} verified forecast records to archive")

    # Step 2: Find unverified forecasts to archive
    logger.info("Finding unverified forecasts to archive...")
    unverified_ids = get_unverified_forecast_ids(unverified_cutoff)
    stats['unverified_found'] = len(unverified_ids)
    logger.info(f"Found {len(unverified_ids)} unverified forecast records to archive")

    if not verified_ids and not unverified_ids:
        logger.info("No records to archive")
        return stats

    if dry_run:
        logger.info(f"[DRY RUN] Would archive {len(verified_ids)} verified + "
                    f"{len(unverified_ids)} unverified records")
        return stats

    # Step 3: Export verified records
    if verified_ids:
        logger.info("Exporting verified forecasts...")
        verified_entries = export_records_to_parquet(verified_ids, archive_root, verified=True)
        manifest['entries'].extend(verified_entries)
        stats['files_written'] += len(verified_entries)
        stats['records_exported'] += sum(e['records'] for e in verified_entries)

        # Delete exported records from DB
        logger.info("Deleting exported verified records from database...")
        deleted = delete_archived_records(verified_ids)
        stats['records_deleted'] += deleted

    # Step 4: Export unverified records
    if unverified_ids:
        logger.info("Exporting unverified forecasts (>90 days)...")
        unverified_entries = export_records_to_parquet(unverified_ids, archive_root, verified=False)
        manifest['entries'].extend(unverified_entries)
        stats['files_written'] += len(unverified_entries)
        stats['records_exported'] += sum(e['records'] for e in unverified_entries)

        # Delete exported records from DB
        logger.info("Deleting exported unverified records from database...")
        deleted = delete_archived_records(unverified_ids)
        stats['records_deleted'] += deleted

    # Step 5: Update manifest
    manifest['total_records_archived'] += stats['records_exported']
    manifest['total_files'] = len(set(e['file'] for e in manifest['entries']))
    save_manifest(archive_root, manifest)

    return stats


def main():
    """Main entry point for archive script."""
    parser = argparse.ArgumentParser(description='Archive verified forecast data to parquet')
    parser.add_argument('--dry-run', action='store_true',
                       help='Run without making changes')
    parser.add_argument('--verified-age', type=int, default=VERIFIED_AGE_DAYS,
                       help=f'Days before verified forecasts are archived (default: {VERIFIED_AGE_DAYS})')
    parser.add_argument('--unverified-age', type=int, default=UNVERIFIED_AGE_DAYS,
                       help=f'Days before unverified forecasts are archived (default: {UNVERIFIED_AGE_DAYS})')

    args = parser.parse_args()

    # Apply age overrides
    global VERIFIED_AGE_DAYS, UNVERIFIED_AGE_DAYS
    VERIFIED_AGE_DAYS = args.verified_age
    UNVERIFIED_AGE_DAYS = args.unverified_age

    logger.add(
        LOG_DIR / "archive.log",
        rotation="10 MB",
        retention="30 days",
        level="INFO",
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}"
    )

    logger.info("=" * 70)
    logger.info("FORECAST ARCHIVE MANAGER")
    logger.info("=" * 70)
    logger.info(f"Mode: {'DRY RUN' if args.dry_run else 'LIVE'}")
    logger.info(f"Verified archive age: {VERIFIED_AGE_DAYS} days")
    logger.info(f"Unverified archive age: {UNVERIFIED_AGE_DAYS} days")

    stats = run_archive(dry_run=args.dry_run)

    logger.info("=" * 70)
    logger.info("ARCHIVE SUMMARY")
    logger.info(f"  Verified records found: {stats['verified_found']}")
    logger.info(f"  Unverified records found: {stats['unverified_found']}")
    logger.info(f"  Files written: {stats['files_written']}")
    logger.info(f"  Records exported: {stats['records_exported']}")
    logger.info(f"  Records deleted from DB: {stats['records_deleted']}")
    logger.info("=" * 70)

    return 0 if stats['success'] else 1


if __name__ == "__main__":
    sys.exit(main())
