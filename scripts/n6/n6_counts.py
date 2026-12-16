#!/usr/bin/env python3
"""
N6-0 (eoir-tda Phase N6): data availability for the better-forecast test. COUNTS ONLY.

For the 19 N-12 GFS runs (00 UTC inits, read from the eoir-tda N-12 output file names), leads 0-120 h
every 6 h, at the N-12 sites, count the feature-store cases that have >= 3 candidate models per
selector variable (after lattice_exclusions, as train_selector.load does), and how many of those
candidates carry a point-in-time mae_7d (needed by the blend arm). No forecast or observed value is
read: the SQL selects counts only.

Usage: python scripts/n6/n6_counts.py --n12-dir ~/projects/eoir-tda/output/n12/surface --out <json>
"""
import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import Release, exclusion_clause, get_db_connection  # noqa: E402

VARIABLES = ['temperature_2m', 'dewpoint_2m', 'wind_speed_10m', 'cloud_cover']
STATIONS = {'littoral': ['KSAN', 'SAN'], 'maritime': ['BUOY_46086']}
LEADS = list(range(0, 121, 6))

def counts_sql(rel):
    return f"""
    SELECT c.station_id, c.canon_variable, c.valid_time, c.lead_time_hours,
           count(d.canonical_model)                                   AS n_cand,
           count(d.mae_7d)                                            AS n_mae7,
           bool_or(d.canonical_model = 'GFS')                         AS has_gfs,
           string_agg(d.canonical_model, ',' ORDER BY d.canonical_model) AS roster
    FROM {rel.table('training_cases')} c
    JOIN {rel.table('training_candidates')} d USING (case_id)
    WHERE c.station_id = ANY(%s)
      AND c.canon_variable = ANY(%s)
      AND c.valid_time = ANY(%s)
      AND {exclusion_clause()}
    GROUP BY c.case_id, 1, 2, 3, 4
    """


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--n12-dir', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--release', required=True)
    a = ap.parse_args()
    rel = Release(a.release)
    inits = sorted({p.name.split('_')[0] for p in Path(a.n12_dir).expanduser().glob('*_littoral.csv')})
    inits = [datetime.strptime(s, '%Y%m%d').replace(tzinfo=timezone.utc) for s in inits]
    valid = sorted({i + timedelta(hours=L) for i in inits for L in LEADS})
    want = {(i + timedelta(hours=L), L) for i in inits for L in LEADS}
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET statement_timeout = '30min'")
            cur.execute(counts_sql(rel), ([s for v in STATIONS.values() for s in v], VARIABLES, valid))
            rows = cur.fetchall()
    # keep only (valid, lead) pairs that belong to an N-12 run
    rows = [r for r in rows if (r[2], r[3]) in want]
    out = {'snapshot_id': rel.id, 'inits': [i.strftime('%Y-%m-%d') for i in inits], 'leads': LEADS, 'n_run_leads': len(want),
           'by_station': {}, 'note': 'N6-0 counts only; no forecast or observed values were read.'}
    for site, sts in STATIONS.items():
        for st in sts:
            R = [r for r in rows if r[0] == st]
            per = {}
            for v in VARIABLES:
                rv = [r for r in R if r[1] == v]
                per[v] = {'cases': len(rv), 'ge3': sum(r[4] >= 3 for r in rv),
                          'ge3_mae7_ge3': sum(r[4] >= 3 and r[5] >= 3 for r in rv),
                          'rosters': dict(Counter(r[7] for r in rv)), 'duplicate_cases': len(rv) - len({(r[2], r[3]) for r in rv}),
                          'with_gfs': sum(bool(r[6]) for r in rv),
                          'by_lead_ge3': {L: sum(r[4] >= 3 and r[3] == L for r in rv) for L in LEADS}}
            # run-leads where every variable has >= 3 candidates
            ok = {}
            for r in R:
                if r[4] >= 3:
                    ok.setdefault((r[2], r[3]), set()).add(r[1])
            per['all_vars_ge3'] = sum(len(s) == len(VARIABLES) for s in ok.values())
            per['all_vars_ge3_by_lead'] = {L: sum(len(s) == len(VARIABLES) and k[1] == L for k, s in ok.items())
                                           for L in LEADS}
            per['all_vars_ge3_keys'] = sorted(f"{k[0].astimezone(timezone.utc):%Y-%m-%dT%H}|{k[1]}" for k, s in ok.items()
                                              if len(s) == len(VARIABLES))
            out['by_station'][st] = {'site': site, **per}
    Path(a.out).write_text(json.dumps(out, indent=1, default=str))
    for st, d in out['by_station'].items():
        print(st, d['site'], 'all four vars >=3 candidates:', d['all_vars_ge3'], 'of', len(want),
              {v: (d[v]['cases'], d[v]['ge3'], d[v]['ge3_mae7_ge3'], d[v]['with_gfs']) for v in VARIABLES})
    return 0


if __name__ == '__main__':
    sys.exit(main())
