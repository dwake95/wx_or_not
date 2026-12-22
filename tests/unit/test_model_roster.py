"""P2-2: guard the roster literal.

The roster is the denominator for every coverage figure in P2, so a wrong row
here silently distorts every number downstream. These tests pin the properties
that would be expensive to notice later.
"""
import json
import importlib.util
import os
import sys

import pytest

SPEC = os.path.join(os.path.dirname(__file__), '..', '..', 'scripts',
                    'seed_model_roster.py')


@pytest.fixture(scope='module')
def mod():
    spec = importlib.util.spec_from_file_location('seed_model_roster', SPEC)
    m = importlib.util.module_from_spec(spec)
    sys.modules['seed_model_roster'] = m
    spec.loader.exec_module(m)
    return m


def leads_of(row):
    sched = row['published_leads']
    if isinstance(sched, str):
        sched = json.loads(sched)
    out = set()
    for s in sched:
        out.update(range(s['from'], s['to'] + 1, max(s['step'], 1)))
    return out


def test_model_names_are_unique(mod):
    names = [r['model_name'] for r in mod.ROSTER]
    assert len(names) == len(set(names))


def test_every_row_says_how_to_get_the_init_time(mod):
    for r in mod.ROSTER:
        assert r['init_time_method'].strip(), r['model_name']


def test_spec_source_is_declared_and_valid(mod):
    for r in mod.ROSTER:
        assert r['spec_source'] in ('vendor_doc', 'observed', 'assumed'), r['model_name']


def test_status_is_valid(mod):
    for r in mod.ROSTER:
        assert r['status'] in ('active', 'degraded', 'retired', 'never_delivered')


def test_source_is_valid(mod):
    for r in mod.ROSTER:
        assert r['source'] in ('NOMADS', 'NODD_AWS', 'ECMWF_OPEN_DATA',
                               'OPEN_METEO', 'HYCOM_NCSS', 'OTHER')


def test_ecmwf_is_marked_not_refetchable(mod):
    """ECMWF open data keeps ~12 runs. If this ever flips to True, a backfill
    will be planned against an archive that does not exist."""
    for r in mod.ROSTER:
        if r['source'] == 'ECMWF_OPEN_DATA':
            assert r['archive_available'] is False, r['model_name']
            assert 'NOT RE-FETCHABLE' in r['archive_note'], r['model_name']


def test_an_available_archive_names_a_location(mod):
    for r in mod.ROSTER:
        if r['archive_available']:
            assert r['archive_location'], r['model_name']


def test_ocean_models_are_restricted_to_buoys(mod):
    """An inland METAR site is out_of_domain for a wave model, never missing."""
    for name in ('WW3', 'HYCOM'):
        row = next(r for r in mod.ROSTER if r['model_name'] == name)
        assert row['applies_to_platforms'] == ['buoy'], name


def test_non_ocean_models_are_not_platform_restricted(mod):
    for r in mod.ROSTER:
        if r['model_name'] not in ('WW3', 'HYCOM'):
            assert r['applies_to_platforms'] is None, r['model_name']


def test_bbox_models_have_a_complete_box(mod):
    for r in mod.ROSTER:
        if r['domain_kind'] == 'bbox':
            for k in ('lat_min', 'lat_max', 'lon_min', 'lon_max'):
                assert r[k] is not None, (r['model_name'], k)
            assert r['lat_min'] < r['lat_max'], r['model_name']
            assert r['lon_min'] < r['lon_max'], r['model_name']


def test_global_models_have_no_box(mod):
    for r in mod.ROSTER:
        if r['domain_kind'] == 'global':
            assert r['lat_min'] is None and r['lon_min'] is None, r['model_name']


def test_lead_schedules_are_non_empty_and_start_at_or_after_zero(mod):
    for r in mod.ROSTER:
        leads = leads_of(r)
        assert leads, r['model_name']
        assert min(leads) >= 0, r['model_name']


def test_gfs_publishes_far_more_leads_than_it_collects(mod):
    """The whole point of keeping published_* and collected_* apart. If these
    ever match, someone has quietly reset the denominator to delivery."""
    gfs = next(r for r in mod.ROSTER if r['model_name'] == 'GFS')
    assert len(leads_of(gfs)) > 200
    assert gfs['status'] == 'degraded'


def test_hourly_to_120_then_3hourly_expands_correctly(mod):
    leads = leads_of({'published_leads': mod.HOURLY_120_3H_384})
    assert 0 in leads and 120 in leads and 384 in leads
    assert 121 not in leads and 122 not in leads   # 3-hourly past 120
    assert len(leads) == 121 + len(range(123, 385, 3))


def test_rap_covers_every_hour_to_21(mod):
    rap = next(r for r in mod.ROSTER if r['model_name'] == 'RAP')
    assert leads_of(rap) == set(range(22))


def test_unselectable_models_are_explained(mod):
    for r in mod.ROSTER:
        if not r['selectable']:
            assert r['status_note'], r['model_name']


def test_never_delivered_models_are_recorded_not_dropped(mod):
    """P2-3 asks for NAM's absence to be in the roster rather than a silent gap."""
    nam = next(r for r in mod.ROSTER if r['model_name'] == 'NAM')
    assert nam['status'] == 'never_delivered'
    assert nam['status_note']


def test_blends_and_seamless_products_are_flagged_as_not_peers(mod):
    for name in ('NBM', 'GFS_SEAMLESS', 'DWD_ICON_SEAMLESS'):
        row = next(r for r in mod.ROSTER if r['model_name'] == name)
        assert row['notes'] and 'peer' in row['notes'], name


def test_open_meteo_rows_do_not_claim_a_vendor_spec(mod):
    """Their run times are not published anywhere machine-readable yet, so a
    vendor_doc claim here would put a fabricated denominator under P2-4."""
    for r in mod.ROSTER:
        if r['source'] == 'OPEN_METEO':
            assert r['spec_source'] == 'observed', r['model_name']
            assert r['init_time_exact'] is False, r['model_name']
