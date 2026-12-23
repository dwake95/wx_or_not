"""P2-3: pin the GFS point extractor's logic.

The parts that are easy to get silently wrong: which GRIB message gets picked,
what lead an accumulated field is valid at, and whether a coastal site is
interpolated across the shoreline.
"""
import importlib.util
import os
import sys

import numpy as np
import pytest

PATH = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'collectors',
                    'gfs_points_collector.py')


@pytest.fixture(scope='module')
def g():
    spec = importlib.util.spec_from_file_location('gfs_points_collector', PATH)
    m = importlib.util.module_from_spec(spec)
    sys.modules['gfs_points_collector'] = m
    spec.loader.exec_module(m)
    return m


IDX = """1:0:d=2026122206:PRMSL:mean sea level:3 hour fcst:
2:1000348:d=2026122206:CLMR:1 hybrid level:3 hour fcst:
14:6623070:d=2026122206:GUST:surface:3 hour fcst:
581:414404935:d=2026122206:TMP:2 m above ground:3 hour fcst:
583:416102218:d=2026122206:DPT:2 m above ground:3 hour fcst:
596:425175541:d=2026122206:APCP:surface:0-3 hour acc fcst:
597:425479504:d=2026122206:APCP:surface:0-3 hour acc fcst:
636:442800360:d=2026122206:TCDC:entire atmosphere:3 hour fcst:
637:443626512:d=2026122206:TCDC:entire atmosphere:0-3 hour ave fcst:
728:525856943:d=2026122206:LAND:surface:3 hour fcst:
"""


def test_parse_idx_reads_every_message(g):
    e = g.parse_idx(IDX)
    assert len(e) == 10
    assert e[0]['param'] == 'PRMSL' and e[0]['start'] == 0
    assert e[-1]['param'] == 'LAND'


# --- the accumulation window -------------------------------------------------

def test_accumulated_field_is_valid_at_the_end_of_its_window(g):
    """The defect this collector exists to avoid: stamping the start."""
    assert g.accumulation_end('0-3 hour acc fcst') == 3
    assert g.accumulation_end('6-12 hour acc fcst') == 12


def test_instantaneous_field_is_valid_at_its_own_hour(g):
    assert g.accumulation_end('3 hour fcst') == 3
    assert g.accumulation_end('120 hour fcst') == 120


def test_analysis_is_lead_zero(g):
    assert g.accumulation_end('anl') == 0


def test_unparseable_forecast_field_is_not_guessed(g):
    assert g.accumulation_end('something else') is None


# --- message selection -------------------------------------------------------

def test_selection_takes_precip_at_the_window_end_not_the_start(g):
    chosen = g.select_messages(g.parse_idx(IDX), 3)
    names = {c[3] for c in chosen}
    assert 'total_precipitation' in names


def test_precip_is_not_selected_for_the_window_start(g):
    """At lead 0 there is no accumulation, and the 0-3 h field must not be
    filed there -- that is exactly the grid path's bug."""
    chosen = g.select_messages(g.parse_idx(IDX), 0)
    assert 'total_precipitation' not in {c[3] for c in chosen}


def test_duplicate_messages_are_taken_once(g):
    """GFS publishes APCP twice with identical descriptors."""
    chosen = g.select_messages(g.parse_idx(IDX), 3)
    assert [c[3] for c in chosen].count('total_precipitation') == 1


def test_time_averaged_cloud_is_rejected_in_favour_of_instantaneous(g):
    chosen = g.select_messages(g.parse_idx(IDX), 3)
    cloud = [c for c in chosen if c[3] == 'cloud_cover']
    assert len(cloud) == 1
    assert not g.is_averaged(IDX.split('\n')[7].split(':')[5])


def test_unwanted_messages_are_not_fetched(g):
    chosen = g.select_messages(g.parse_idx(IDX), 3)
    assert 'CLMR' not in {c[2][0] for c in chosen}


def test_the_land_mask_is_selected(g):
    chosen = g.select_messages(g.parse_idx(IDX), 3)
    assert '_land_mask' in {c[3] for c in chosen}


def test_byte_ranges_end_before_the_next_message(g):
    chosen = g.select_messages(g.parse_idx(IDX), 3)
    prmsl = next(c for c in chosen if c[3] == 'mslp')
    assert prmsl[0] == 0 and prmsl[1] == 1000347


# --- byte range merging ------------------------------------------------------

def test_contiguous_ranges_merge(g):
    assert g.merge_ranges([(0, 99, None, None, None),
                           (100, 199, None, None, None)]) == [(0, 199)]


def test_separated_ranges_do_not_merge(g):
    assert g.merge_ranges([(0, 99, None, None, None),
                           (500, 599, None, None, None)]) == [(0, 99), (500, 599)]


def test_an_open_ended_range_survives(g):
    assert g.merge_ranges([(500, None, None, None, None)]) == [(500, None)]


# --- grid geometry -----------------------------------------------------------

def test_grid_weights_sum_to_one(g):
    for lat, lon in ((32.7, -117.2), (47.6, -122.3), (0.0, 0.0), (-33.9, 151.2)):
        assert np.isclose(sum(w for _, _, w in g.grid_indices(lat, lon)), 1.0)


def test_grid_index_of_the_north_pole(g):
    assert g.grid_indices(90.0, 0.0)[0][0] == 0


def test_longitude_wraps_at_the_meridian(g):
    corners = g.grid_indices(0.0, -0.125)
    assert any(ix == g.NLON - 1 for _, ix, _ in corners)


def test_cell_latlon_round_trips(g):
    lat, lon = g.cell_latlon(200, 1000)
    iy = int(round((90.0 - lat) / g.DLAT))
    assert iy == 200


# --- surface-aware extraction ------------------------------------------------

def _uniform(value):
    return np.full((g_NLAT, g_NLON), value, dtype=float)


g_NLAT, g_NLON = 721, 1440


def test_inland_site_is_interpolated(g):
    mask = np.ones((g.NLAT, g.NLON))           # all land
    values = np.full((g.NLAT, g.NLON), 280.0)
    site = dict(site_id='KDEN', lat=39.86, lon=-104.67, platform='metar')
    val, method, dist = g.extract(values, mask, site)
    assert method == 'bilinear'
    assert np.isclose(val, 280.0)


def test_buoy_in_open_water_is_interpolated(g):
    mask = np.zeros((g.NLAT, g.NLON))          # all sea
    values = np.full((g.NLAT, g.NLON), 290.0)
    site = dict(site_id='46086', lat=32.5, lon=-118.0, platform='buoy')
    val, method, dist = g.extract(values, mask, site)
    assert method == 'bilinear'


def test_a_coastal_site_is_not_interpolated_across_the_shoreline(g):
    """The reason this matters: averaging a sea cell into a land site returns a
    number that describes neither."""
    mask = np.ones((g.NLAT, g.NLON))
    values = np.full((g.NLAT, g.NLON), 280.0)
    site = dict(site_id='KSAN', lat=32.73, lon=-117.17, platform='metar')
    # Make one of the surrounding cells sea, with an absurd value.
    iy, ix, _ = g.grid_indices(site['lat'], site['lon'])[0]
    mask[iy, ix] = 0.0
    values[iy, ix] = 999.0
    val, method, dist = g.extract(values, mask, site)
    assert method == 'nearest_same_surface'
    assert val == 280.0, 'the sea cell leaked into a land site'


def test_a_buoy_beside_land_takes_the_nearest_water_cell(g):
    mask = np.zeros((g.NLAT, g.NLON))
    values = np.full((g.NLAT, g.NLON), 290.0)
    site = dict(site_id='46086', lat=32.5, lon=-118.0, platform='buoy')
    iy, ix, _ = g.grid_indices(site['lat'], site['lon'])[0]
    mask[iy, ix] = 1.0                          # a land cell in the corner
    values[iy, ix] = -999.0
    val, method, dist = g.extract(values, mask, site)
    assert method == 'nearest_same_surface'
    assert val == 290.0


def test_extraction_reports_a_distance(g):
    mask = np.ones((g.NLAT, g.NLON))
    values = np.full((g.NLAT, g.NLON), 280.0)
    site = dict(site_id='KDEN', lat=39.86, lon=-104.67, platform='metar')
    _, _, dist = g.extract(values, mask, site)
    assert 0.0 <= dist < 25.0


def test_no_matching_surface_anywhere_returns_nothing_rather_than_a_wrong_value(g):
    mask = np.ones((g.NLAT, g.NLON))            # all land
    values = np.full((g.NLAT, g.NLON), 280.0)
    site = dict(site_id='46086', lat=32.5, lon=-118.0, platform='buoy')
    val, method, dist = g.extract(values, mask, site)
    assert val is None and method is None


# --- lead schedule -----------------------------------------------------------

def test_published_lead_schedule_is_hourly_then_three_hourly(g):
    """Every lead GFS publishes: hourly to 120 h, then 3-hourly to 384 h.

    Pinned at 209 because that is the figure the P2-2 roster states for GFS,
    and P2-4 divides by it. A cap below the published schedule is not a
    harmless shortcut there -- it is counted as missing, correctly. This was
    capped at 240 h, leaving 48 published leads unfetched.
    """
    assert 0 in g.LEADS and 120 in g.LEADS and 240 in g.LEADS
    assert 384 in g.LEADS
    assert 121 not in g.LEADS and 122 not in g.LEADS
    assert 383 not in g.LEADS
    assert len(g.LEADS) == 121 + len(range(123, 385, 3)) == 209


def test_every_published_variable_is_fetched(g):
    """All 15 variables the roster lists for GFS.

    P2-4 scored GFS at 12 of 15 and the three absentees were visibility, CAPE
    and precipitable water. wind_speed_10m and wind_direction_10m are not in
    WANTED because they are derived from UGRD/VGRD, so 13 requested fields
    yield 15 stored variables.
    """
    stored = {canon for canon, _units in g.WANTED.values()}
    stored |= {'wind_speed_10m', 'wind_direction_10m'}
    assert stored == {
        'temperature_2m', 'dewpoint_2m', 'relative_humidity_2m',
        'u_wind_10m', 'v_wind_10m', 'wind_speed_10m', 'wind_direction_10m',
        'wind_gust_10m', 'surface_pressure', 'mslp', 'total_precipitation',
        'cloud_cover', 'visibility', 'cape', 'precipitable_water',
    }


def test_the_two_level_strings_that_collide_are_kept_apart(g):
    """CAPE is published at four levels and RH at two.

    GFS carries both 'RH:2 m above ground' and 'RH:entire atmosphere
    (considered as a single layer)', and CAPE at surface plus three
    above-ground layers. Keying WANTED on (param, level) rather than param is
    what stops a near-surface field being filled from a column-integrated one.
    """
    assert ('RH', '2 m above ground') in g.WANTED
    assert ('RH', 'entire atmosphere (considered as a single layer)') not in g.WANTED
    assert ('CAPE', 'surface') in g.WANTED
    assert ('CAPE', '180-0 mb above ground') not in g.WANTED


def test_lead_spec_parses_ranges_and_lists(g):
    assert g.parse_leads('0-6') == [0, 1, 2, 3, 4, 5, 6]
    assert g.parse_leads('0,3,240') == [0, 3, 240]


def test_cycle_selection_rounds_down_to_a_published_cycle(g):
    from datetime import datetime, timezone
    c = g.latest_cycle(datetime(2026, 12, 22, 18, 30, tzinfo=timezone.utc))
    assert c.hour in (0, 6, 12, 18) and c.tzinfo is timezone.utc
