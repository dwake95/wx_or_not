#!/bin/bash
# Fresh database setup script
# Architecture:
#   sda2 (234GB) - OS, temp processing, openclaw
#   sdb2 (1.8TB) - Postgres data dir + weather data + AI training sets
#   NAS           - GRIB archives, pg_dumps, cold storage
#
# Postgres moves from /var/lib/postgresql/16/main → /data/weather/postgresql/16/main

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB_NAME="weather_dev"
BROKEN_TABLESPACE_OID="65567"
BROKEN_TABLESPACE_LINK="/var/lib/postgresql/16/main/pg_tblspc/${BROKEN_TABLESPACE_OID}"

OLD_PG_DATA="/var/lib/postgresql/16/main"
NEW_MOUNT="/data/weather"
NEW_PG_DATA="${NEW_MOUNT}/postgresql/16/main"
SDB2_UUID="4a7400d7-6ba4-4a52-9f03-0dcb7adf558d"
SDB2_CURRENT_MOUNT="/media/dwake/${SDB2_UUID}"

echo "========================================="
echo " Weather Model Selector - Fresh DB Setup"
echo "========================================="
echo ""
echo "This script will:"
echo "  1. Add sdb2 (1.8TB) to /etc/fstab at /data/weather"
echo "  2. Stop PostgreSQL"
echo "  3. Move postgres data dir to /data/weather/postgresql/16/main"
echo "  4. Remove the broken tablespace symlink"
echo "  5. Update postgresql.conf with new data_directory"
echo "  6. Drop + recreate the weather_dev database"
echo "  7. Recreate schema via init_db.py"
echo ""
echo "WARNING: All existing data in '${DB_NAME}' will be lost!"
echo "The postgres data directory will move to ${NEW_PG_DATA}"
echo ""
read -r -p "Type 'yes' to continue, anything else to abort: " confirm
if [ "$confirm" != "yes" ]; then
    echo "Aborted."
    exit 1
fi

# ── Step 1: fstab ──────────────────────────────────────────────────────────
echo ""
echo ">>> Step 1: Adding sdb2 to /etc/fstab..."
if grep -q "${SDB2_UUID}" /etc/fstab; then
    echo "    Already in fstab, skipping."
else
    sudo mkdir -p "${NEW_MOUNT}"
    echo "UUID=${SDB2_UUID} ${NEW_MOUNT} ext4 defaults,nofail 0 2" | sudo tee -a /etc/fstab
    echo "    Added to fstab."
fi

# Remount at new path if not already there
if ! mountpoint -q "${NEW_MOUNT}"; then
    echo "    Mounting at ${NEW_MOUNT}..."
    sudo mount -a
fi
echo "    sdb2 mounted at ${NEW_MOUNT} ✓"

# ── Step 2: Stop postgres ──────────────────────────────────────────────────
echo ""
echo ">>> Step 2: Stopping PostgreSQL..."
sudo systemctl stop postgresql@16-main
echo "    Stopped."

# ── Step 3: Move postgres data directory ──────────────────────────────────
echo ""
echo ">>> Step 3: Moving postgres data directory to ${NEW_PG_DATA}..."
if [ -d "${NEW_PG_DATA}" ]; then
    echo "    Target already exists — skipping move (will wipe and reinit instead)."
    sudo rm -rf "${NEW_PG_DATA}"
fi

sudo mkdir -p "$(dirname ${NEW_PG_DATA})"
sudo chown postgres:postgres "$(dirname ${NEW_PG_DATA})"
sudo chown postgres:postgres "${NEW_MOUNT}"

# Copy existing data dir to new location
echo "    Copying data (this may take a few minutes)..."
sudo rsync -a --info=progress2 "${OLD_PG_DATA}/" "${NEW_PG_DATA}/"
sudo chown -R postgres:postgres "${NEW_PG_DATA}"
echo "    Copy complete."

# ── Step 4: Remove broken tablespace symlink ───────────────────────────────
echo ""
echo ">>> Step 4: Removing broken tablespace symlink..."
LINK_IN_NEW="${NEW_PG_DATA}/pg_tblspc/${BROKEN_TABLESPACE_OID}"
if [ -e "${LINK_IN_NEW}" ] || [ -L "${LINK_IN_NEW}" ]; then
    sudo rm -f "${LINK_IN_NEW}"
    echo "    Removed: ${LINK_IN_NEW}"
else
    echo "    Not found (already clean)."
fi

# ── Step 5: Update postgresql.conf ────────────────────────────────────────
echo ""
echo ">>> Step 5: Updating postgresql.conf data_directory..."
PG_CONF="/etc/postgresql/16/main/postgresql.conf"
sudo sed -i "s|data_directory = '${OLD_PG_DATA}'|data_directory = '${NEW_PG_DATA}'|" "${PG_CONF}"
echo "    Updated: data_directory = '${NEW_PG_DATA}'"

# ── Step 6: Start postgres + rebuild DB ───────────────────────────────────
echo ""
echo ">>> Step 6: Starting PostgreSQL with new data directory..."
sudo systemctl start postgresql@16-main
sleep 3

# Check it started
if ! pg_lsclusters | grep -q "online"; then
    echo "    ERROR: PostgreSQL failed to start. Check: sudo journalctl -u postgresql@16-main -n 20"
    exit 1
fi
echo "    PostgreSQL online ✓"

echo ""
echo ">>> Dropping stale tablespace from catalog (if any)..."
sudo -u postgres psql -c "DROP TABLESPACE IF EXISTS weather_storage;" 2>/dev/null || true

echo ""
echo ">>> Dropping and recreating database '${DB_NAME}'..."
sudo -u postgres dropdb --if-exists "${DB_NAME}"
sudo -u postgres createdb -O "$(whoami)" "${DB_NAME}"
echo "    Database '${DB_NAME}' created (owner: $(whoami)) ✓"

# ── Step 7: Recreate schema ───────────────────────────────────────────────
echo ""
echo ">>> Step 7: Recreating schema via init_db.py..."
cd "${PROJECT_DIR}"
source venv/bin/activate
python3 scripts/init_db.py
echo "    Schema created ✓"

# ── Create data directories on sdb2 ──────────────────────────────────────
echo ""
echo ">>> Creating weather data directories on ${NEW_MOUNT}..."
mkdir -p "${NEW_MOUNT}/raw/hrrr"
mkdir -p "${NEW_MOUNT}/raw/gfs"
mkdir -p "${NEW_MOUNT}/raw/nam"
mkdir -p "${NEW_MOUNT}/observations"
mkdir -p "${NEW_MOUNT}/training_data"
mkdir -p "${NEW_MOUNT}/backups/database"
echo "    Directories created ✓"

echo ""
echo "========================================="
echo " Setup complete!"
echo "========================================="
echo ""
echo "Storage layout:"
echo "  sda2 (234GB) → / (OS, openclaw, temp)"
echo "  sdb2 (1.8TB) → /data/weather"
echo "    ├── postgresql/   (active DB)"
echo "    ├── raw/          (GRIB files, 7-day retention)"
echo "    ├── observations/ (METAR/buoy data)"
echo "    ├── training_data/(AI training sets)"
echo "    └── backups/      (pg_dumps)"
echo "  NAS (8TB)   → /mnt/nas/weather-data (cold archive)"
echo ""
echo "Next steps:"
echo "  1. Update src/config/settings.py to point storage paths to /data/weather/"
echo "  2. Run: python3 scripts/setup_cron_optimized.sh"
echo "  3. Run a test collection: python3 src/collectors/hrrr_collector.py --region southern_ca"
echo "  4. Check DB health: python3 scripts/db_health_check.py"
echo ""
