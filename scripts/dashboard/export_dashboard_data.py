#!/usr/bin/env python3
"""Export the results page's data from weather_dev, and render the page.

READ ONLY. The session is opened read-only, so Postgres itself refuses a write.
Nothing is created, altered or deleted in the database.

    export_dashboard_data.py                     # 14 days, output/dashboards/
    export_dashboard_data.py --days 30 --out DIR

Writes sites.json, system.json and results.html (both files folded in, opens
from disk or over the LAN). Each is replaced whole.

What is scored
--------------
Every model comes from lattice_model_station_daily, the per-day error sums
verify_live already keeps, so nothing here re-pairs a forecast with an
observation. "Our pick" and "Our blend" come from selector_pick_log and are
prospective only (served_by = 'live'): a replayed pick is never mixed in.

What is left out, and said so on the page
-----------------------------------------
Open-Meteo models before OM_LEAD_TRUST_FROM. Their init_time was the collection
hour, so the lead they are filed under is wrong (docs/P2_3_POINT_EXTRACTION.md).
Their errors are real, but a table by lead would put them in the wrong column.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from render import render  # noqa: E402
from schema import MODEL_LABELS, VARIABLES, pack  # noqa: E402
from src.config.regions import REGIONS  # noqa: E402

OM_LEAD_TRUST_FROM = date(2026, 12, 24)   # first whole UTC day after the fix
SERIES_LEADS = {4: 36, 5: 72}             # serve_live_picks.BUCKET_LEADS
SERIES_DAYS = 10

SITES_SQL = """
SELECT site_id, name, lat, lon, skill_domain, aliases
FROM sites WHERE active_to IS NULL ORDER BY name
"""
MODEL_SQL = """
SELECT station_id, canon_variable, lead_bucket, canonical_model, obs_date,
       n, sum_abs_error, sum_error, sum_sq_error
FROM lattice_model_station_daily
WHERE canon_variable = %(var)s
  AND station_id     = ANY(%(stations)s)
  AND lead_bucket    = ANY(%(buckets)s)
  AND obs_date      >= %(start)s
"""
# How far ahead each model really reaches here: what it publishes once it is on
# the point path, and what the old collector fetched until then.
REACH_SQL = """
SELECT coalesce(mi.canonical_model, r.model_name),
       max(CASE WHEN p.path = 'new' OR r.collected_leads IS NULL
                THEN (SELECT max((x->>'to')::int) FROM jsonb_array_elements(r.published_leads) x)
                ELSE (SELECT max(l) FROM unnest(r.collected_leads) l) END)
FROM model_roster r
LEFT JOIN model_identity mi USING (model_name)
LEFT JOIN p2_coverage_summary p USING (model_name)
GROUP BY 1
"""
# One row per target and bucket: the pick is served hourly, and counting every
# serve would let a target asked about six times weigh six times.
PICK_SQL = """
SELECT DISTINCT ON (canon_variable, station_id, valid_time, bucket)
       canon_variable, station_id, valid_time, lead_bucket(lead_time_hours) AS bucket,
       corrected_value, blend_value, observed_value, band_low, band_high,
       baseline_model, baseline_abs_error, covered_baseline_model, covered_baseline_abs_error
FROM selector_pick_log
WHERE served_by = 'live' AND score_status = 'scored'
  AND observed_value IS NOT NULL AND corrected_value IS NOT NULL
  AND valid_time >= %(start)s
ORDER BY canon_variable, station_id, valid_time, bucket, served_at DESC
"""


def region_of(lat, lon):
    """Nearest of the five collection regions, until P2-6 sets skill_domain."""
    def far(r):
        b = r['bounds']
        return ((b['lat_min'] + b['lat_max']) / 2 - lat) ** 2 + ((b['lon_min'] + b['lon_max']) / 2 - lon) ** 2
    return min(REGIONS.values(), key=far)['name']


def rows(cur, sql, args=None):
    cur.execute(sql, args)
    return cur.fetchall()


def site_view(cur, days):
    start = datetime.now(timezone.utc).date() - timedelta(days=days)
    sites, canon = [], {}
    for sid, name, lat, lon, domain, aliases in rows(cur, SITES_SQL):
        sites.append({'id': sid, 'name': name, 'lat': lat, 'lon': lon,
                      'region': domain or region_of(lat, lon)})
        for a in [sid, *(aliases or [])]:
            canon[a] = sid
    sites.sort(key=lambda s: (s['region'], s['name']))
    om = {r[0] for r in rows(cur, """
        SELECT coalesce(mi.canonical_model, r.model_name) FROM model_roster r
        LEFT JOIN model_identity mi USING (model_name) WHERE r.om_slug IS NOT NULL""")}

    agg, daily = defaultdict(lambda: [0, 0.0, 0.0, 0.0]), defaultdict(lambda: [0, 0.0, 0.0, 0.0])
    left_out = 0

    def add(s, v, b, m, d, n, sae, se, sse):
        for x in (agg[(s, v, b, m)], daily[(v, b, m, d)]):
            x[0] += n
            x[1] += sae
            x[2] += se
            x[3] += sse

    for var in VARIABLES:
        for st, v, b, m, d, n, sae, se, sse in rows(cur, MODEL_SQL, {
                'var': var, 'stations': list(canon), 'buckets': list(range(1, 9)), 'start': start}):
            if m in om and d < OM_LEAD_TRUST_FROM:
                left_out += int(n)
                continue
            add(canon[st], v, int(b), m, d.isoformat(), int(n), sae, se, sse)

    obs, series, band = {}, defaultdict(dict), defaultdict(lambda: ({}, {}))
    head = defaultdict(lambda: [0, 0.0, 0.0])
    recent = datetime.now(timezone.utc) - timedelta(days=SERIES_DAYS)
    for (v, st, vt, b, pick, blend, o, lo, hi, base, base_e, cov, cov_e) in rows(
            cur, PICK_SQL, {'start': start}):
        if v not in VARIABLES or st not in canon:
            continue
        s, b, t = canon[st], int(b), vt.astimezone(timezone.utc)
        for arm, f in (('OUR_PICK', pick), ('OUR_BLEND', blend)):
            if f is not None:
                e = f - o
                add(s, v, b, arm, t.date().isoformat(), 1, abs(e), e, e * e)
        for name, err in ((base, base_e), (cov, cov_e)):
            if name and err is not None:
                h = head[(v, b, name)]
                h[0] += 1
                h[1] += abs(pick - o)
                h[2] += err
        if t >= recent:
            k = t.isoformat()
            obs.setdefault((s, v), {})[k] = o
            if b in SERIES_LEADS:
                L = SERIES_LEADS[b]
                series[(s, v, L, 'OUR_PICK')][k] = pick
                if blend is not None:
                    series[(s, v, L, 'OUR_BLEND')][k] = blend
                if lo is not None and hi is not None:
                    band[(s, v, L)][0][k], band[(s, v, L)][1][k] = lo, hi

    reach = {m: int(x) for m, x in rows(cur, REACH_SQL) if x}
    arms = ['OUR_PICK', 'OUR_BLEND', 'NBM']
    arms += sorted({k[3] for k in agg} - set(arms), key=lambda m: MODEL_LABELS.get(m, (m,))[0])
    notes = ['Our pick and our blend are the values we logged before the outcome was known, after correction. '
             'Every other row is the raw model.',
             'NBM already blends GFS and HRRR, so it is here as a benchmark.']
    if left_out:
        notes.append(f'{left_out:,} checks of Open-Meteo models before {OM_LEAD_TRUST_FROM:%b %-d, %Y} are left '
                     'out, because their lead times were wrong.')
    out = pack(agg, daily, sites, obs, series, models=arms, series_leads=sorted(SERIES_LEADS.values()),
               max_lead=reach,
               source={'kind': 'live', 'label': 'the Wx or 0 pipeline database',
                       'truth': 'the station or buoy report nearest each hour',
                       'window': [datetime.combine(start, datetime.min.time(), timezone.utc).isoformat(),
                                  datetime.now(timezone.utc).isoformat()], 'notes': notes})
    ids = {s['id']: i for i, s in enumerate(out['sites'])}
    vs = {v['id']: i for i, v in enumerate(out['variables'])}
    get = lambda x: [None if x.get(t) is None else round(x[t], 1) for t in out['times']]  # noqa: E731
    out['band'] = [[ids[s], vs[v], L, get(a), get(b)] for (s, v, L), (a, b) in sorted(band.items())]
    # Same rows for both sides, so this is the one fair comparison on the page.
    out['head_to_head'] = [{'variable': v, 'bucket': b, 'against': m, 'n': n,
                            'pick_mae': round(p / n, 3), 'other_mae': round(q / n, 3)}
                           for (v, b, m), (n, p, q) in sorted(head.items())]
    return out


# ------------------------------------------------------------------ system ---
STAGES = [
    ('Collect forecasts', ('collector_freshness', 'cross_written_models', 'expected_case_coverage', 'model_coverage'),
     'HEALTH', 'Newest model run'),
    ('Collect observations', ('observation_freshness',),
     'SELECT obs_time FROM observations ORDER BY obs_time DESC LIMIT 1', 'Newest observation'),
    ('Extract values at our sites', ('point_store_lead_range', 'coordinate_distance'),
     "SELECT max(finished_at) FROM retention_runs WHERE ok", 'Last good run'),
    ('Put units and names in one form', ('unit_bounds', 'dewpoint_depression', 'duplicates'), None, None),
    ('Check forecasts against observations', ('resolved_cases', 'time_alignment', 'init_time_trust'),
     'SELECT valid_time FROM lattice_cases ORDER BY valid_time DESC LIMIT 1', 'Newest scored hour'),
    ("Work out each model's usual error", (),
     'SELECT max(built_at) FROM lattice_model_error_stats WHERE as_of_date >= current_date - 7', 'Last built'),
    ('Build the training data', ('feature_store_freshness',), None, None),
    ('Train the pickers', (), 'MODELS', 'Newest trained'),
    ('Pick, blend and score', ('live_picks',),
     "SELECT served_at FROM selector_pick_log WHERE served_by = 'live' ORDER BY served_at DESC LIMIT 1", 'Last pick'),
]
# Jobs whose silence matters even though no health check names them.
MAX_AGE_H = {"Work out each model's usual error": 36, 'Extract values at our sites': 3}


def newest(cur, sql):
    """One timestamp, or None. A slow or missing table costs one light, not the page."""
    import psycopg2
    try:
        got = rows(cur, sql)
    except psycopg2.Error as e:
        print(f'no answer: {sql[:70]}: {str(e).splitlines()[0]}', file=sys.stderr)
        return None
    return got[0][0] if got else None


def ago(t, now):
    h = (now - t).total_seconds() / 3600
    return f'{h * 60:.0f} min ago' if h < 1.5 else f'{h:.0f} h ago' if h < 48 else f'{h / 24:.0f} days ago'


def job_times(log_dir: Path, now):
    """Last run of each job, from the first and last loguru stamps after its start.

    A run is taken as the stamps after the last gap of ten minutes or more.
    Logs are read from the tail only.
    """
    out = []
    pat = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)')
    for p in sorted(log_dir.glob('*.log')) if log_dir.is_dir() else []:
        with p.open('rb') as fh:
            fh.seek(max(0, p.stat().st_size - 400_000))
            text = fh.read().decode('utf-8', 'replace')
        ts = [datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')
              for m in map(pat.match, text.splitlines()) if m]
        if len(ts) < 2:
            continue
        i = len(ts) - 1
        while i > 0 and (ts[i] - ts[i - 1]).total_seconds() < 600:
            i -= 1
        end, secs = ts[-1].astimezone(), (ts[-1] - ts[i]).total_seconds()
        if (now - end).days < 3 and secs >= 1:
            out.append((secs, p.stem.replace('_cron', '').replace('_', ' '), end))
    return sorted(out, reverse=True)[:14]


def system_view(cur, health_dir: Path, log_dir: Path, disk: str):
    now = datetime.now(timezone.utc)
    files = sorted(health_dir.glob('*.json')) if health_dir.is_dir() else []
    health = json.loads(files[-1].read_text()) if files else None
    found, checked = (health or {}).get('findings', []), None
    if health:
        checked = datetime.fromisoformat(health['generated_at'])
    stale = checked is None or (now - checked) > timedelta(hours=3)

    stages = []
    for name, prefixes, sql, label in STAGES:
        mine = [f for f in found if f['check'].split('[')[0].removeprefix('check_') in prefixes]
        bad = [f for f in mine if f['status'] == 'FAIL']
        warn = [f for f in mine if f['status'] == 'WARN']
        t = None
        if sql == 'MODELS':
            m = [p.stat().st_mtime for p in (ROOT / 'models').glob('selector_*_error.pkl')]
            t = datetime.fromtimestamp(max(m), timezone.utc) if m else None
        elif sql == 'HEALTH':
            # model_forecasts grows about 50 GB a day. The health check has
            # already measured this, so read its answer.
            i = [f['measured']['newest_init'] for f in mine if (f.get('measured') or {}).get('newest_init')]
            t = max(map(datetime.fromisoformat, i)) if i else None
        elif sql:
            t = newest(cur, sql)
        status = 'bad' if bad else 'warn' if warn else 'ok'
        limit = MAX_AGE_H.get(name)
        if limit and (t is None or now - t > timedelta(hours=limit)):
            status = 'bad'
        # A green light needs evidence from now, not from the last time anyone looked.
        if status == 'ok' and prefixes and (stale or not mine):
            status = 'unknown'
        if sql and t is None and status == 'ok':
            status = 'unknown'
        n = len(mine)
        words = (f'{len(bad)} of {n} checks failing. {bad[0]["detail"]}' if bad else
                 f'{len(warn)} of {n} checks to look at. {warn[0]["detail"]}' if warn else
                 'Its check passes.' if n == 1 else f'All {n} checks pass.' if n else
                 'The last health check has no result for this stage.' if prefixes else
                 'No health check covers this stage. The time below is the evidence.')
        stages.append({'name': name, 'status': status, 'detail': words,
                       'as_of': f'{label}: {ago(t, now)}' if t else label and f'{label}: none found' or
                       (f'Checked {ago(checked, now)}' if checked else 'Never checked')})

    cov = rows(cur, """SELECT model_name, pct_present, denominator_trusted, computed_at
                       FROM p2_coverage_summary ORDER BY pct_present DESC""")
    fc = rows(cur, """SELECT coalesce(sum(greatest(c.reltuples, 0)), 0)::bigint
                      FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
                      WHERE i.inhparent = to_regclass('model_forecasts')""")[0][0]
    picks, scored = rows(cur, """SELECT count(*) FILTER (WHERE served_at > now() - interval '24 hours'),
                                        count(*) FILTER (WHERE score_status = 'scored')
                                 FROM selector_pick_log WHERE served_by = 'live'""")[0]
    du = shutil.disk_usage(disk)
    fails = [f for f in found if f['status'] == 'FAIL']
    c = {k: sum(s['status'] == k for s in stages) for k in ('ok', 'warn', 'bad', 'unknown')}
    head = ', '.join(f'{v} {t}' for k, t in (('bad', 'failing'), ('warn', 'to watch'), ('unknown', 'not known'),
                                             ('ok', 'running')) if (v := c[k]))
    at = checked and f'Checked {ago(checked, now)}' or 'Never checked'
    return {
        'schema': 'system_status.v1', 'generated_at': now.isoformat(), 'source': {'kind': 'live', 'label': ''},
        'headline': f'Stages: {head}. Read from the pipeline {now.astimezone():%b %-d at %-I:%M %p}',
        'numbers': [
            {'value': f'{len(found) - len(fails)} of {len(found)}', 'what': 'health checks not failing', 'as_of': at},
            {'value': f'{picks:,}', 'what': 'picks logged in the last 24 hours', 'as_of': f'{scored:,} scored so far'},
            {'value': f'{fc / 1e9:.2f} billion', 'what': 'rows in the forecast table. The alert is set at 2 billion',
             'as_of': 'Database estimate'},
            {'value': f'{du.free / 1024**3:,.0f} GB', 'what': 'free on the data disk',
             'as_of': f'{100 * du.used / du.total:.0f}% used'}],
        'stages': stages,
        'coverage': {'rows': [{'model': MODEL_LABELS.get(m, (m,))[0], 'pct': float(p)} for m, p, ok, _ in cov if ok],
                     'note': 'Share of what each model publishes for our sites that we collected. The line is the 95% '
                             f'goal. {sum(not r[2] for r in cov)} models are not scored, because the total they '
                             'publish is not confirmed.' + (f' Computed {ago(max(r[3] for r in cov), now)}.' if cov else '')},
        'attention': ([f'The health check last ran {ago(checked, now)}, so the lights above may be out of date.'
                       if checked else 'No health check report was found.'] if stale else [])
        + [f'{f["check"]}: {f["detail"]}' for f in fails][:12],
        'speed': [{'job': j, 'time': f'{s / 60:.0f} min' if s >= 120 else f'{s:.0f} seconds',
                   'did': 'Last run', 'as_of': ago(e, now)} for s, j, e in job_times(log_dir, now)]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--days', type=int, default=14)
    ap.add_argument('--out', type=Path, default=ROOT / 'output' / 'dashboards')
    ap.add_argument('--dsn', help='default: the project setting')
    ap.add_argument('--disk', default='/data' if Path('/data').is_dir() else '/')
    a = ap.parse_args()
    import psycopg2
    if not a.dsn:
        from src.config import settings
        a.dsn = settings.database_url
    conn = psycopg2.connect(a.dsn)
    conn.set_session(readonly=True, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '300s'")
            data = {'sites': site_view(cur, a.days),
                    'system': system_view(cur, ROOT / 'output' / 'health', ROOT / 'logs', a.disk)}
    finally:
        conn.close()
    a.out.mkdir(parents=True, exist_ok=True)
    for k, v in data.items():
        tmp = a.out / f'{k}.tmp'
        tmp.write_text(json.dumps(v, separators=(',', ':')))
        tmp.replace(a.out / f'{k}.json')
    render(ROOT / 'dashboards' / 'results' / 'index.html', a.out / 'results.html', data)
    print(f"{sum(c[4] for c in data['sites']['cells']):,} checks, {len(data['sites']['sites'])} sites, "
          f"{data['system']['headline']} -> {a.out}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
