"""The one shape the site page reads, whoever produced it.

export_dashboard_data.py (live, from weather_dev) and build_site_archive.py
(public archives) both end in this shape, so the page cannot tell them apart
except by `source.kind`, which it always prints.

Errors are forecast minus observed in the variable's stored unit (m/s, K). The
page converts. Every cell carries n, because a mean without its count is what
docs/SELECTOR_CLAIMS.md exists to stop.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone

SCHEMA = 'site_results.v1'

# lead_bucket() in sql/create_feature_store.sql.
BUCKETS = [
    {'id': 1, 'lo': 0, 'hi': 6, 'label': 'Under 6 h'},
    {'id': 2, 'lo': 6, 'hi': 12, 'label': '6 to 12 h'},
    {'id': 3, 'lo': 12, 'hi': 24, 'label': '12 to 24 h'},
    {'id': 4, 'lo': 24, 'hi': 48, 'label': '1 to 2 days'},
    {'id': 5, 'lo': 48, 'hi': 96, 'label': '2 to 4 days'},
    {'id': 6, 'lo': 96, 'hi': 168, 'label': '4 to 7 days'},
    {'id': 7, 'lo': 168, 'hi': 240, 'label': '7 to 10 days'},
    {'id': 8, 'lo': 240, 'hi': 9999, 'label': 'Over 10 days'},
]
VARIABLES = {
    'wind_speed_10m': {'label': 'Wind speed', 'unit': 'mph', 'scale': 2.2369362920544, 'offset': 0},
    'wind_gust_10m': {'label': 'Wind gust', 'unit': 'mph', 'scale': 2.2369362920544, 'offset': 0},
    'temperature_2m': {'label': 'Temperature', 'unit': '°F', 'scale': 1.8, 'offset': -459.67},
    'dewpoint_2m': {'label': 'Dew point', 'unit': '°F', 'scale': 1.8, 'offset': -459.67},
    'relative_humidity_2m': {'label': 'Humidity', 'unit': '%', 'scale': 1, 'offset': 0},
    'cloud_cover': {'label': 'Cloud cover', 'unit': '%', 'scale': 100, 'offset': 0},
}
# kind decides how the page draws an arm: ours is always the accent, NBM is a
# benchmark because it already blends GFS and HRRR (docs/P2_MODEL_ROSTER.md).
MODEL_LABELS = {
    'OUR_PICK': ('Our pick', 'ours'), 'OUR_BLEND': ('Our blend', 'ours'),
    'NBM': ('NBM (NWS blend)', 'benchmark'), 'GFS': ('GFS', 'model'),
    'GEFS_MEAN': ('GEFS mean', 'model'), 'HRRR': ('HRRR', 'model'), 'RAP': ('RAP', 'model'),
    'ECMWF_IFS': ('ECMWF IFS', 'model'), 'ECMWF_AIFS': ('ECMWF AIFS', 'model'),
    'CMC_GDPS': ('Canada GDPS', 'model'), 'CMC_HRDPS': ('Canada HRDPS', 'model'),
    'OM_ECMWF_IFS': ('ECMWF IFS (Open-Meteo)', 'model'),
    'OM_ECMWF_AIFS': ('ECMWF AIFS (Open-Meteo)', 'model'),
    'DWD_ICON_GLOBAL': ('ICON blend', 'model'), 'DWD_ICON_SEAMLESS': ('ICON seamless', 'model'),
    'GFS_SEAMLESS': ('GFS seamless', 'model'), 'JMA_GSM': ('Japan GSM', 'model'),
    'MF_ARPEGE_WORLD': ('France ARPEGE', 'model'), 'UKMO_GLOBAL': ('UK Met Office', 'model'),
}


def bucket_of(lead: float) -> int:
    for b in BUCKETS:
        if lead < b['hi']:
            return b['id']
    return 8


def cell(n, sae, se, sse):
    """n, mean absolute error, bias, and the scatter left once bias is removed."""
    bias = se / n
    return [n, round(sae / n, 3), round(bias, 3),
            round(math.sqrt(max(sse / n - bias * bias, 0.0)), 3)]


def partial(max_lead, buckets, models):
    """[model, bucket] pairs where a model stops part way through the span.

    HRRR ends at 48 h, so its "2 to 4 days" holds only the easiest hour of that
    span and would win it for that reason alone. Judged against the longest
    model present, so a span nobody finishes is not held against all of them.
    """
    top = max(max_lead.values(), default=0)
    return [[i, j] for i, m in enumerate(models) for j, b in enumerate(buckets)
            if m in max_lead and max_lead[m] < min(b['hi'] - 6, top)]


def pack(agg, daily, sites, obs, series, source, models, series_leads, max_lead=None):
    """agg: {(site, var, bucket, model): [n, sae, se, sse]}; daily: {(var, bucket, model, day): ...}."""
    vs = [v for v in VARIABLES if any(k[1] == v for k in agg)]
    bs = [b for b in BUCKETS if any(k[2] == b['id'] for k in agg)]
    ms = [m for m in models if any(k[3] == m for k in agg)]
    ids = [s['id'] for s in sites]
    sx, vx = {s: i for i, s in enumerate(ids)}, {v: i for i, v in enumerate(vs)}
    bx, mx = {b['id']: i for i, b in enumerate(bs)}, {m: i for i, m in enumerate(ms)}
    cells = [[sx[s], vx[v], bx[b], mx[m]] + cell(*x)
             for (s, v, b, m), x in sorted(agg.items()) if s in sx and m in mx]
    days = sorted({k[3] for k in daily})
    dx = {d: i for i, d in enumerate(days)}
    trend = [[vx[v], bx[b], mx[m], dx[d]] + cell(*x)[:3]
             for (v, b, m, d), x in sorted(daily.items()) if m in mx]
    times = sorted({t for x in obs.values() for t in x})
    r = lambda x: None if x is None else round(x, 1)  # noqa: E731
    return {
        'schema': SCHEMA, 'generated_at': datetime.now(timezone.utc).isoformat(), 'source': source,
        'sites': sites, 'buckets': bs,
        'variables': [dict(id=v, **VARIABLES[v]) for v in vs],
        'models': [{'id': m, 'label': MODEL_LABELS.get(m, (m, 'model'))[0],
                    'kind': MODEL_LABELS.get(m, (m, 'model'))[1]} for m in ms],
        'partial': partial(max_lead or {}, bs, ms),
        'cells': cells, 'days': days, 'trend': trend, 'times': times,
        'observed': [[sx[s], vx[v], [r(x.get(t)) for t in times]]
                     for (s, v), x in sorted(obs.items()) if s in sx and v in vx],
        'series_leads': series_leads,
        'series': [[sx[s], vx[v], lead, mx[m], [r(x.get(t)) for t in times]]
                   for (s, v, lead, m), x in sorted(series.items()) if s in sx and m in mx and v in vx],
    }


def summarise(rows, sites, obs, series, source, models, series_leads, max_lead=None):
    """rows: (site, variable, bucket, model, day, error)."""
    agg, daily = defaultdict(lambda: [0, 0.0, 0.0, 0.0]), defaultdict(lambda: [0, 0.0, 0.0, 0.0])
    for s, v, b, m, d, e in rows:
        for x in (agg[(s, v, b, m)], daily[(v, b, m, d)]):
            x[0] += 1
            x[1] += abs(e)
            x[2] += e
            x[3] += e * e
    return pack(agg, daily, sites, obs, series, source, models, series_leads, max_lead)
