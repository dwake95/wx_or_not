# Fresh Database Setup Instructions

## TASK 1: Fix fstab for External Drive Auto-Mount

The external drive (UUID=4a7400d7-6ba4-4a52-9f03-0dcb7adf558d) must auto-mount before
PostgreSQL starts. Run this command once as root:

```bash
echo 'UUID=4a7400d7-6ba4-4a52-9f03-0dcb7adf558d /media/dwake/weather-storage ext4 defaults,nofail,x-systemd.requires=network.target 0 2' | sudo tee -a /etc/fstab
```

Then verify the entry was added:

```bash
tail -3 /etc/fstab
```

And test the mount without rebooting:

```bash
sudo mount -a
```

Verify the drive is mounted:

```bash
df -h /media/dwake/weather-storage
```

## TASK 2: Recreate the Database

Run the fresh DB setup script (it will prompt before destructive actions):

```bash
cd /home/dwake/projects/weather-model-selector
bash scripts/setup_fresh_db.sh
```

## Notes

- The `nofail` mount option ensures the system boots even if the external drive is absent.
- `x-systemd.requires=network.target` ensures network is up before mount (relevant for NFS/iSCSI, harmless for local drives).
- PostgreSQL on internal `/dev/sda` (2TB) — no external tablespace needed.
