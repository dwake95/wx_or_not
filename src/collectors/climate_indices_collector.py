#!/usr/bin/env python3
"""
Climate / teleconnection index collector.

These indices describe *where we are* in the slow modes of the climate system.
They move on monthly-to-seasonal timescales (MJO on 30-60 days), so this runs
infrequently rather than with the forecast collectors.

Every source below was verified live on 2026-11-09. Sources that used to be
referenced here and are now gone:
  - pentad.mjo.indices.txt            404 (CPC removed it)
  - BoM rmm.74toRealtime.txt          403 from this network
  - psl.noaa.gov/mjo/mjoindex/omi.1x  200 but stale since 2026-06-24

There is no working CPC/climate.gov RSS feed; the substitute for "tell me when
the state changes" is the monthly ENSO Diagnostic Discussion, which carries the
formal advisory wording and is captured here as status_text.
"""
import argparse
import re
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List

import requests
from loguru import logger
from psycopg2.extras import execute_batch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from src.utils.database import get_db_connection  # noqa: E402

TIMEOUT = 45

ONI_URL = "https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt"
SSTOI_URL = "https://www.cpc.ncep.noaa.gov/data/indices/sstoi.indices"
PDO_URL = "https://www.ncei.noaa.gov/pub/data/cmb/ersst/v5/index/ersst.v5.pdo.dat"
AO_URL = ("https://www.cpc.ncep.noaa.gov/products/precip/CWlink/"
          "daily_ao_index/monthly.ao.index.b50.current.ascii")
NAO_URL = ("https://www.cpc.ncep.noaa.gov/products/precip/CWlink/pna/"
           "norm.nao.monthly.b5001.current.ascii")
PNA_URL = ("https://www.cpc.ncep.noaa.gov/products/precip/CWlink/pna/"
           "norm.pna.monthly.b5001.current.ascii")
MJO_URL = ("https://www.cpc.ncep.noaa.gov/products/precip/CWlink/"
           "daily_mjo_index/proj_norm_order.ascii")
ENSO_DISC_URL = ("https://www.cpc.ncep.noaa.gov/products/analysis_monitoring/"
                 "enso_advisory/ensodisc.shtml")

# ONI rows are 3-month seasons; attribute each to its centre month.
SEASON_CENTRE = {
    'DJF': 1, 'JFM': 2, 'FMA': 3, 'MAM': 4, 'AMJ': 5, 'MJJ': 6,
    'JJA': 7, 'JAS': 8, 'ASO': 9, 'SON': 10, 'OND': 11, 'NDJ': 12,
}
MISSING = {'-99.99', '-9999', '99.99', '*****', '-999.0', 'NA'}


def _get(url: str) -> str:
    r = requests.get(url, timeout=TIMEOUT)
    r.raise_for_status()
    return r.text


def _rec(name, d: date, value, url, cadence, status=None) -> Dict:
    return {'index_name': name, 'valid_date': d, 'value': float(value),
            'source_url': url, 'cadence': cadence, 'status_text': status}


def parse_oni(text: str) -> List[Dict]:
    """CPC ONI: 'SEAS YR TOTAL ANOM'. ANOM is the index."""
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) != 4 or p[0] not in SEASON_CENTRE:
            continue
        try:
            yr, anom = int(p[1]), p[3]
        except ValueError:
            continue
        if anom in MISSING:
            continue
        out.append(_rec('enso_oni', date(yr, SEASON_CENTRE[p[0]], 1),
                        anom, ONI_URL, 'seasonal'))
    return out


def parse_sstoi(text: str) -> List[Dict]:
    """'YR MON NINO1+2 ANOM NINO3 ANOM NINO4 ANOM NINO3.4 ANOM'."""
    cols = {'enso_nino12': 3, 'enso_nino3': 5, 'enso_nino4': 7, 'enso_nino34': 9}
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 10 or not p[0].isdigit():
            continue
        yr, mon = int(p[0]), int(p[1])
        for name, idx in cols.items():
            if p[idx] not in MISSING:
                out.append(_rec(name, date(yr, mon, 1), p[idx],
                                SSTOI_URL, 'monthly'))
    return out


def parse_year_by_month(text: str, name: str, url: str) -> List[Dict]:
    """'YEAR v1 .. v12' grid (ERSSTv5 PDO)."""
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) < 13 or not p[0].isdigit():
            continue
        yr = int(p[0])
        for mon, raw in enumerate(p[1:13], start=1):
            if raw in MISSING:
                continue
            out.append(_rec(name, date(yr, mon, 1), raw, url, 'monthly'))
    return out


def parse_year_month_value(text: str, name: str, url: str) -> List[Dict]:
    """'YEAR MONTH VALUE' (CPC AO / NAO / PNA)."""
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) != 3 or not p[0].isdigit():
            continue
        if p[2] in MISSING:
            continue
        try:
            out.append(_rec(name, date(int(p[0]), int(p[1]), 1), p[2],
                            url, 'monthly'))
        except ValueError:
            continue
    return out


def parse_mjo(text: str) -> List[Dict]:
    """
    CPC MJO: pentad rows 'YYYYMMDD' + 10 longitude-band projections,
    column order INDEX_9, INDEX_10, INDEX_1 .. INDEX_8 (per the header).
    Stored one series per band so the band pattern is recoverable.
    '*****' marks future/missing pentads.
    """
    band_order = [9, 10, 1, 2, 3, 4, 5, 6, 7, 8]
    out = []
    for line in text.splitlines():
        p = line.split()
        if len(p) != 11 or not re.fullmatch(r'\d{8}', p[0]):
            continue
        vals = p[1:]
        if any(v in MISSING for v in vals):
            continue
        d = date(int(p[0][:4]), int(p[0][4:6]), int(p[0][6:8]))
        for band, raw in zip(band_order, vals):
            out.append(_rec(f'mjo_index_{band}', d, raw, MJO_URL, 'pentad'))
    return out


def parse_enso_status(html: str) -> List[Dict]:
    """Pull the advisory wording out of the ENSO Diagnostic Discussion."""
    txt = re.sub(r'<[^>]+>', ' ', html)
    txt = (txt.replace('&ntilde;', 'n').replace('&Ntilde;', 'N')
              .replace('&deg;', 'deg').replace('&#37;', '%'))
    txt = re.sub(r'\s+', ' ', txt)
    m = re.search(r'(El Nino|La Nina|ENSO-neutral)\s+(Advisory|Watch|Final Advisory)', txt)
    if not m:
        logger.warning("Could not locate ENSO advisory wording")
        return []
    advisory = m.group(0)
    summary = ''
    s = re.search(r'In summary,([^.]*\.(?:[^.]*\.)?)', txt)
    if s:
        summary = s.group(1).strip()
    # numeric coding so it can be used as an ML feature
    code = {'El Nino': 1.0, 'ENSO-neutral': 0.0, 'La Nina': -1.0}[m.group(1)]
    logger.info(f"ENSO status: {advisory}")
    if summary:
        logger.info(f"  {summary[:160]}")
    return [_rec('enso_advisory', date.today().replace(day=1), code,
                 ENSO_DISC_URL, 'monthly',
                 status=f"{advisory}. {summary}".strip())]


SOURCES = [
    ('ENSO ONI',      ONI_URL,       lambda t: parse_oni(t)),
    ('ENSO regions',  SSTOI_URL,     lambda t: parse_sstoi(t)),
    ('PDO',           PDO_URL,       lambda t: parse_year_by_month(t, 'pdo', PDO_URL)),
    ('AO',            AO_URL,        lambda t: parse_year_month_value(t, 'ao', AO_URL)),
    ('NAO',           NAO_URL,       lambda t: parse_year_month_value(t, 'nao', NAO_URL)),
    ('PNA',           PNA_URL,       lambda t: parse_year_month_value(t, 'pna', PNA_URL)),
    ('MJO bands',     MJO_URL,       lambda t: parse_mjo(t)),
    ('ENSO advisory', ENSO_DISC_URL, lambda t: parse_enso_status(t)),
]


def store(records: List[Dict]) -> int:
    if not records:
        return 0
    with get_db_connection() as conn:
        cur = conn.cursor()
        execute_batch(
            cur,
            """
            INSERT INTO climate_indices
                (index_name, year, month, valid_date, value,
                 source_url, cadence, status_text)
            VALUES (%(index_name)s,
                    EXTRACT(YEAR FROM %(valid_date)s)::int,
                    EXTRACT(MONTH FROM %(valid_date)s)::int,
                    %(valid_date)s, %(value)s,
                    %(source_url)s, %(cadence)s, %(status_text)s)
            ON CONFLICT (index_name, valid_date) DO UPDATE
               SET value = EXCLUDED.value,
                   status_text = EXCLUDED.status_text,
                   collected_at = now()
            """,
            records,
            page_size=1000,
        )
        conn.commit()
        cur.close()
    return len(records)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    logger.info("=" * 70)
    logger.info("CLIMATE / TELECONNECTION INDEX COLLECTOR")
    logger.info("=" * 70)

    total = 0
    for label, url, parser in SOURCES:
        try:
            recs = parser(_get(url))
        except Exception as e:                      # noqa: BLE001
            logger.error(f"{label}: failed ({e})")
            continue
        if not recs:
            logger.warning(f"{label}: parsed 0 records")
            continue
        if args.dry_run:
            logger.info(f"{label}: would store {len(recs):,} records "
                        f"(latest {max(r['valid_date'] for r in recs)})")
            continue
        n = store(recs)
        total += n
        logger.success(f"{label}: stored {n:,} records "
                       f"(latest {max(r['valid_date'] for r in recs)})")

    logger.info("=" * 70)
    logger.info(f"TOTAL: {total:,} records" if not args.dry_run else "DRY RUN complete")
    return 0


if __name__ == '__main__':
    sys.exit(main())
