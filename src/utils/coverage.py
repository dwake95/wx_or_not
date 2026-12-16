"""One definition of "how much of the network does this model cover".

Used by three consumers that must never disagree: the health check, the
serving path (which records the best-covered model as a baseline on every
pick), and the offline ladder. Three copies of this query would drift, and a
coverage figure that differs between the alarm and the claim is worse than no
figure.

The denominator is LIVE-VERIFIABLE station-hours: stations whose observations
arrive (METAR, NDBC) times hours in the window. A forecast at a station with no
observations can never be scored and can never support a claim, so counting it
would flatter the figure in exactly the direction nobody would check.
"""
from __future__ import annotations

from typing import Dict, Optional

# Coverage shares this close to the top count as tied; the tie is then broken
# by recent skill. Without it the baseline flips between near-identical models
# on measurement noise, and the published comparison moves with it.
COVERAGE_TIE_EPS = 0.02

COVERAGE_SQL = """
WITH live AS (
    SELECT station_id FROM lattice_stations
    WHERE obs_type IN ('METAR','NDBC')
),
hours AS (
    SELECT generate_series(
        date_trunc('hour', now() - make_interval(days => %(days)s::int)),
        date_trunc('hour', now() - interval '1 hour'),
        interval '1 hour') AS vt
),
denom AS (
    SELECT (SELECT count(*) FROM live) * (SELECT count(*) FROM hours) AS n
)
SELECT f.model_name,
       count(DISTINCT (f.point_id, f.valid_time))::bigint AS covered,
       (SELECT n FROM denom)::bigint                     AS possible
FROM forecast_station_points f
JOIN live ON live.station_id = f.point_id
WHERE f.variable IN (%(variable)s, 'u_wind_10m')
  AND f.valid_time >= date_trunc('hour',
                          now() - make_interval(days => %(days)s::int))
  AND f.valid_time <  date_trunc('hour', now())
GROUP BY 1
"""


def measure_coverage(cur, variable: str = 'wind_speed_10m',
                     days: int = 3) -> Dict[str, dict]:
    """model_name -> {covered, possible, share}."""
    cur.execute(COVERAGE_SQL, {'variable': variable, 'days': days})
    out = {}
    for model, covered, possible in cur.fetchall():
        out[model] = {'covered': int(covered), 'possible': int(possible),
                      'share': (covered / possible) if possible else 0.0}
    return out


def store_coverage(cur, coverage: Dict[str, dict], variable: str,
                   days: int) -> int:
    """Persist, so serving can read a baseline choice without recomputing."""
    n = 0
    for model, m in coverage.items():
        cur.execute("""
            INSERT INTO model_coverage
              (canon_variable, model_name, as_of_date, window_days,
               station_hours_covered, station_hours_possible, coverage_share)
            VALUES (%s,%s,current_date,%s,%s,%s,%s)
            ON CONFLICT (canon_variable, model_name, as_of_date)
            DO UPDATE SET window_days = EXCLUDED.window_days,
                          station_hours_covered = EXCLUDED.station_hours_covered,
                          station_hours_possible = EXCLUDED.station_hours_possible,
                          coverage_share = EXCLUDED.coverage_share,
                          built_at = now()
        """, (variable, model, days, m['covered'], m['possible'], m['share']))
        n += 1
    return n


def best_covered_model(cur, variable: str,
                       candidates: Optional[list] = None) -> Optional[dict]:
    """The best-covered model, optionally restricted to a candidate list.

    Reads the newest stored measurement at or before today -- never a future
    one, for the same reason the error statistics use window_end = as_of - 1
    day: a baseline chosen using information from after the decision is not a
    baseline, it is a leak.

    `candidates` restricts the choice to models present in THIS case. Without
    it the baseline could name a model that never appeared, and the matched
    comparison would silently become an unmatched one.
    """
    cur.execute("""
        SELECT DISTINCT ON (model_name)
               model_name, coverage_share, as_of_date
        FROM model_coverage
        WHERE canon_variable = %s AND as_of_date <= current_date
        ORDER BY model_name, as_of_date DESC
    """, (variable,))
    rows = cur.fetchall()
    if not rows:
        return None
    if candidates is not None:
        allowed = set(candidates)
        rows = [r for r in rows if r[0] in allowed]
    if not rows:
        return None

    # Tie-break by recent skill, not by name.
    #
    # Five models sit at exactly 97.4 pct coverage for wind_speed_10m, so
    # "the best-covered model" is a five-way tie and the ordering decides every
    # number published against it. The first version broke that tie
    # alphabetically and landed on UKMO_GLOBAL -- the WEAKEST of the five on
    # recent error -- which would have flattered every selector gain measured
    # against it.
    #
    # Among models within COVERAGE_TIE_EPS of the top share, take the one with
    # the LOWEST recent MAE: the strongest honest "do nothing clever" option.
    # A baseline should be the hardest thing to beat that a user could trivially
    # have chosen, so that a reported gain is a lower bound rather than an
    # artefact of a weak opponent.
    top = max(r[1] for r in rows)
    contenders = [r for r in rows if r[1] >= top - COVERAGE_TIE_EPS]

    mae = {}
    if len(contenders) > 1:
        cur.execute("""
            SELECT canonical_model,
                   sum(sae_7d) / NULLIF(sum(n_7d), 0) AS mae_7d
            FROM lattice_model_rolling
            WHERE canon_variable = %s
              AND as_of_date = (SELECT max(as_of_date) FROM lattice_model_rolling
                                WHERE canon_variable = %s)
              AND canonical_model = ANY(%s)
            GROUP BY 1
        """, (variable, variable, [r[0] for r in contenders]))
        mae = {m: float(v) for m, v in cur.fetchall() if v is not None}

    def rank(r):
        # Missing skill sorts last: a model with no recent history is not a
        # defensible baseline even when it is well covered.
        return (mae.get(r[0], float('inf')), r[0])

    model, share, as_of = min(contenders, key=rank)
    return {'model': model, 'coverage_share': float(share),
            'as_of_date': as_of, 'tie_broken_among': len(contenders),
            'tie_break_mae_7d': mae.get(model)}
