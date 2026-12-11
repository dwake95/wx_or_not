"""N-23-full: download the UCAR atmosphericRetrieval profiles for every occultation kept by
fetch_ro_meta.py (s3://gnss-ro-data, contributed/v1.1/ucar/<mission>/atmosphericRetrieval/).
Files are small (~35 KB). Missing files are recorded, not hidden: the UCAR archive has gaps that the
metadata does not show (COSMIC-2: no September 2025 and no 1-15 October 2025, found 2026-12-11).
Kept: /mnt/nas/weather-data/upperair/raw/ro/prof/<mission>/<file>.nc"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

META = Path("/mnt/nas/weather-data/upperair/raw/ro/meta")
OUT = Path("/mnt/nas/weather-data/upperair/raw/ro/prof")
BASE = "https://gnss-ro-data.s3.amazonaws.com/"
UA = {"User-Agent": "wx-or-not-research/0.1"}


def one(key: str):
    m = key.split("/")[3]
    f = OUT / m / key.rsplit("/", 1)[1]
    if f.exists():
        return key, "cached"
    try:
        b = urllib.request.urlopen(urllib.request.Request(BASE + key, headers=UA), timeout=60).read()
    except urllib.error.HTTPError as e:
        return key, f"http {e.code}"
    except Exception as e:  # reported, not hidden
        return key, f"error {e}"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b)
    return key, "ok"


def main():
    keys = sorted({o["ucar_atmosphericRetrieval"] for f in META.glob("*_20*.json") for o in json.loads(f.read_text())})
    print(f"{len(keys)} profiles", flush=True)
    status = {}
    with ThreadPoolExecutor(16) as ex:
        for k, (key, s) in enumerate(ex.map(one, keys)):
            status[key] = s
            if k % 1000 == 0:
                print(k, flush=True)
    counts = {}
    for s in status.values():
        counts[s.split()[0] if s.startswith(("http", "error")) else s] = counts.get(s.split()[0] if s.startswith(("http", "error")) else s, 0) + 1
    (OUT / "_status.json").write_text(json.dumps(status))
    print("done", counts, flush=True)


if __name__ == "__main__":
    main()
