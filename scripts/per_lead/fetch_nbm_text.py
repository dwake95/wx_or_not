#!/usr/bin/env python3
"""NBM point forecasts from the NBS and NBE station bulletins.

Taus are counted from 00Z of the issue date, whatever the issue hour, so they
line up with the 00Z runs of the models. Temperatures are whole degrees F and
winds whole knots in the bulletins; both are converted.
"""
import argparse
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from common import OUT, TAUS, sites

BASE = 'https://noaa-nbm-grib2-pds.s3.amazonaws.com'
HEAD = re.compile(r'^ (\S+)\s+NBM\s+(?:V\S+\s+)?(NBS|NBE) GUIDANCE\s+'
                  r'(\d+)/(\d+)/(\d{4})\s+(\d{4}) UTC')


def parse(lines, wanted):
    """Yield (station, issue time, forecast hour, tmp_f, wsp_kt) per column.

    Columns are fixed width: values sit in 3-character fields right-aligned
    under FHR, so negative and three-digit numbers that touch their neighbour
    are still read correctly.
    """
    block, issue = None, None
    for ln in lines + [' END']:
        m = HEAD.match(ln) if ' GUIDANCE ' in ln else None
        if block is None and m is None:
            continue
        if m or not ln.strip() or ln == ' END':
            if block and {'FHR', 'TMP', 'WSP'} <= block.keys():
                for end in [x.end() for x in re.finditer(r'\d+', block['FHR'])]:
                    get = lambda k: block[k][max(0, end - 3):end].replace('|', ' ').strip()
                    t, w = get('TMP'), get('WSP')
                    if t and w and t != '-99' and w != '-99':
                        yield block['id'], issue, int(get('FHR')), int(t), int(w)
            block = None
        if m:
            if m[1] in wanted:
                block = {'id': m[1]}
                issue = pd.Timestamp(int(m[5]), int(m[3]), int(m[4]), int(m[6][:2]))
        elif block is not None:
            # FHR in NBE can run together with '|' separators; same width.
            block[ln[1:4]] = '     ' + ln[5:].rstrip('\n')
    return


def fetch(day, hour, wanted):
    path = OUT / f'nbm{hour:02d}' / f'{day:%Y%m%d}.parquet'
    if path.exists():
        return 'cached'
    got = {}
    for kind in ('nbs', 'nbe'):
        url = f'{BASE}/blend.{day:%Y%m%d}/{hour:02d}/text/blend_{kind}tx.t{hour:02d}z'
        text = urllib.request.urlopen(url, timeout=120).read().decode('latin-1')
        for sid, issue, fhr, t, w in parse(text.splitlines(), wanted):
            tau = hour + fhr
            if issue != day + pd.Timedelta(hours=hour):
                raise ValueError(f'{url}: header says {issue}')
            # NBS wins where the two overlap: it is the short-range product.
            if tau in TAUS:
                got.setdefault((sid, tau), (t, w))
    rows = [(day, s, tau, 'NBM', v, x) for (s, tau), (t, w) in got.items()
            for v, x in (('temperature_2m', (t - 32) / 1.8),
                         ('wind_speed_10m', w * 0.514444))]
    out = pd.DataFrame(rows, columns=['init', 'site', 'tau', 'model', 'variable', 'value'])
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(path, index=False)
    return 'ok'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--hour', type=int, default=7)
    ap.add_argument('--start', default='2025-07-15')
    ap.add_argument('--end', default='2026-12-20')
    ap.add_argument('--workers', type=int, default=6)
    a = ap.parse_args()
    wanted = set(sites().site)

    def one(d):
        for _ in range(3):
            try:
                return d, fetch(d, a.hour, wanted)
            except Exception as exc:  # noqa: BLE001
                err = f'FAILED {exc!r}'[:160]
        return d, err

    tally = {}
    with ThreadPoolExecutor(a.workers) as ex:
        for d, r in ex.map(one, pd.date_range(a.start, a.end)):
            tally[r] = tally.get(r, 0) + 1
            if r not in ('ok', 'cached'):
                print('nbm', d.date(), r, flush=True)
    print(f'nbm{a.hour:02d} done', tally, flush=True)


if __name__ == '__main__':
    main()
