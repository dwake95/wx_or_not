"""The dashboards must not say more than the data does.

These run without a database: the parts that decide what a reader is told.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts' / 'dashboard')]
import export_dashboard_data as X  # noqa: E402
from render import render  # noqa: E402
from schema import BUCKETS, bucket_of, cell, partial, summarise  # noqa: E402

NOW = datetime(2026, 12, 24, 20, tzinfo=timezone.utc)


def test_buckets_match_the_selector():
    """A second set of lead edges would file the same case in two places."""
    text = (ROOT / 'src/ml/selector_service.py').read_text()
    line = next(x for x in text.splitlines() if x.startswith('LEAD_BUCKET_EDGES'))
    edges = eval(line.split('=', 1)[1])  # noqa: S307 -- a literal from our own source
    assert [(b['hi'], b['id']) for b in BUCKETS[:-1]] == edges
    assert [bucket_of(h) for h in (0, 5, 6, 24, 47, 48, 240)] == [1, 1, 2, 4, 4, 5, 8]


def test_cell_separates_offset_from_scatter():
    n, mae, bias, sd = cell(3, 6.0, 6.0, 12.0)     # errors 2, 2, 2
    assert (n, mae, bias, sd) == (3, 2.0, 2.0, 0.0)
    assert cell(2, 4.0, 0.0, 8.0)[2:] == [0.0, 2.0]  # errors +2, -2


def test_summary_keeps_counts_and_sites_apart():
    sites = [{'id': 'A'}, {'id': 'B'}]
    r = [('A', 'wind_speed_10m', 4, 'GFS', '2026-12-20', 1.0),
         ('A', 'wind_speed_10m', 4, 'GFS', '2026-12-21', -1.0),
         ('B', 'wind_speed_10m', 4, 'GFS', '2026-12-21', 3.0)]
    out = summarise(r, sites, {}, {}, {'kind': 'live'}, ['GFS'], [36])
    assert [c[4:7] for c in out['cells']] == [[2, 1.0, 0.0], [1, 3.0, 3.0]]


def test_a_short_model_cannot_win_a_span_it_does_not_cover():
    b = BUCKETS[3:6]                                    # 24-48, 48-96, 96-168
    got = partial({'HRRR': 48, 'GFS': 144, 'NBM': 144}, b, ['HRRR', 'GFS', 'NBM', 'OUR_PICK'])
    assert got == [[0, 1], [0, 2]]


class Cur:
    """Answers each query by the first pattern it contains."""
    def __init__(self, answers):
        self.answers = answers

    def execute(self, sql, args=None):
        self.out = next((v for k, v in self.answers if k in sql), [])

    def fetchall(self):
        return self.out


def system(tmp_path, findings, checked, pick_age_h=0.5):
    (tmp_path / 'h').mkdir(exist_ok=True)
    if checked:
        (tmp_path / 'h' / '2026-12-24.json').write_text(json.dumps(
            {'generated_at': checked.isoformat(), 'findings': findings}))
    now = datetime.now(timezone.utc)
    return X.system_view(Cur([
        ('served_at FROM selector_pick_log', [(now - timedelta(hours=pick_age_h),)]),
        ('count(*)', [(10, 5)]), ('pg_inherits', [(1_800_000_000,)]),
        ('p2_coverage_summary', [('GFS', 54.2, True, now), ('CMC_GDPS', 99.0, False, now)]),
        ('retention_runs', [(now,)]), ('lattice_model_error_stats', [(now,)]),
        ('observations', [(now,)]), ('lattice_cases', [(now,)])]), tmp_path / 'h', tmp_path / 'none', '/')


OK = [{'check': c, 'status': 'OK', 'detail': 'fine', 'measured': {}} for c in
      ('collector_freshness[GFS]', 'observation_freshness[METAR]', 'point_store_lead_range[X]',
       'unit_bounds[t]', 'resolved_cases', 'feature_store_freshness[t]', 'live_picks')]


def status(d, name):
    return next(s['status'] for s in d['stages'] if s['name'].startswith(name))


def test_old_health_report_is_not_green(tmp_path):
    """The failure this project keeps finding: a dead check read as a pass."""
    fresh = system(tmp_path, OK, datetime.now(timezone.utc))
    assert status(fresh, 'Pick') == 'ok'
    old = system(tmp_path, OK, datetime.now(timezone.utc) - timedelta(hours=9))
    assert status(old, 'Pick') == 'unknown'
    assert 'out of date' in old['attention'][0]


def test_missing_health_report_is_not_green(tmp_path):
    d = system(tmp_path, [], None)
    assert status(d, 'Pick') == 'unknown' and 'No health check' in d['attention'][0]


def test_a_failing_check_turns_its_stage_red(tmp_path):
    bad = OK + [{'check': 'live_picks', 'status': 'FAIL', 'detail': 'no pick in 2 h', 'measured': {}}]
    d = system(tmp_path, bad, datetime.now(timezone.utc))
    assert status(d, 'Pick') == 'bad' and 'no pick in 2 h' in ' '.join(d['attention'])


def test_unconfirmed_denominators_are_not_drawn(tmp_path):
    d = system(tmp_path, OK, datetime.now(timezone.utc))
    assert [r['model'] for r in d['coverage']['rows']] == ['GFS']
    assert '1 models are not scored' in d['coverage']['note']


def test_every_check_belongs_to_a_stage():
    """A new check that no stage claims would fail without turning anything red."""
    text = (ROOT / 'scripts/health/check_pipeline.py').read_text()
    block = text.split('CHECKS = [')[1].split(']')[0]
    names = {x.strip().rstrip(',').removeprefix('check_') for x in block.splitlines() if 'check_' in x}
    claimed = {p for _, ps, *_ in X.STAGES for p in ps}
    assert names and names <= claimed, names - claimed


def test_render_escapes_and_refuses_an_unknown_slot(tmp_path):
    page = tmp_path / 'p.html'
    page.write_text('<script type="application/json" id="sites"></script>')
    render(page, tmp_path / 'o.html', {'sites': {'x': '</script><b>'}})
    assert '</script><b>' not in (tmp_path / 'o.html').read_text()
    with pytest.raises(SystemExit):
        render(page, tmp_path / 'o.html', {'nope': {}})


class TestResultsPageColours:
    """The results page gives every arm its own colour.

    These run the real JavaScript out of the page with node, rather than grepping it.
    Asserting that a pattern appears in the source would pass even if the function
    never ran, which is how the %6 wrap survived review in the first place.
    """

    PAGE = Path(__file__).resolve().parents[2] / 'dashboards' / 'results' / 'index.html'

    def _assign(self, arms):
        """Return [(colour, dash)] by executing the page's own colour functions."""
        node = shutil.which('node')
        if not node:
            pytest.skip('node is not installed')
        src = self.PAGE.read_text()
        m = re.search(r'(const MIX=.*?const swatch=m=>.*?;)', src, re.S)
        assert m, 'the colour block moved; this test needs updating'
        prog = (f'const A={json.dumps(arms)};\n' + m.group(1) +
                '\nconsole.log(JSON.stringify(A.map((a,m)=>[color(m),dash(m)])));')
        with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as f:
            f.write(prog)
            path = f.name
        try:
            out = subprocess.run([node, path], capture_output=True, text=True, timeout=30)
            assert out.returncode == 0, out.stderr
            return [tuple(x) for x in json.loads(out.stdout)]
        finally:
            os.unlink(path)

    LIVE = [('OUR_PICK', 'ours'), ('OUR_BLEND', 'ours'), ('NBM', 'benchmark'),
            ('ECMWF_AIFS', 'model'), ('ECMWF_IFS', 'model'), ('GEFS_MEAN', 'model'),
            ('GFS', 'model'), ('HRRR', 'model'), ('RAP', 'model')]

    def _arms(self, pairs):
        return [{'id': i, 'label': i, 'kind': k} for i, k in pairs]

    def test_no_two_arms_share_a_colour(self):
        got = self._assign(self._arms(self.LIVE))
        seen = {}
        for (ident, _), key in zip(self.LIVE, got):
            seen.setdefault(key, []).append(ident)
        clash = {k: v for k, v in seen.items() if len(v) > 1}
        assert not clash, f'arms sharing a colour and dash: {clash}'

    def test_the_benchmark_does_not_take_a_model_slot(self):
        """NBM is why RAP used to wrap onto blue."""
        got = self._assign(self._arms(self.LIVE))
        nbm = got[2]
        models = [c for c, _ in got[3:]]
        assert nbm[0] == 'var(--bench)'
        assert nbm[0] not in models
        assert len(set(models)) == 6, f'six models want six hues, got {set(models)}'

    def test_our_blend_is_told_apart_by_form_not_only_colour(self):
        got = self._assign(self._arms(self.LIVE))
        pick, blend = got[0], got[1]
        assert pick[0] == blend[0] == 'var(--accent)'
        assert pick[1] == '' and blend[1], 'the blend must be dashed'

    def test_a_seventh_model_folds_instead_of_wrapping(self):
        arms = self.LIVE + [('EXTRA_1', 'model'), ('EXTRA_2', 'model')]
        got = self._assign(self._arms(arms))
        identity = [c for c, _ in got if re.fullmatch(r'var\(--c[0-5]\)', c)]
        assert len(identity) == len(set(identity)), 'an identity hue was reused'
        assert got[-1][0] == got[-2][0] == 'var(--cx)'
