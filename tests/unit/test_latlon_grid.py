"""The shared lat/lon geometry, exercised on more than one grid.

test_gfs_points.py already covers the 0.25 degree case through the collector.
What matters here is that the arithmetic actually reads the descriptor, so a
second grid with different spacing and extent is the point of most of these.
"""

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from src.collectors.latlon_grid import (  # noqa: E402
    ECMWF_025, GEFS_025, GEFS_050, GFS_025, LatLonGrid, extract, grid_indices,
    haversine_km, nearest_matching)

GRIDS = [GFS_025, GEFS_050, GEFS_025, ECMWF_025]


@pytest.mark.parametrize('grid', GRIDS)
def test_shape_matches_spacing_and_extent(grid):
    """A row per degree step from pole to pole, and no duplicated meridian."""
    assert grid.nlat == round(180.0 / grid.dlat) + 1
    assert grid.nlon == round(360.0 / grid.dlon)


@pytest.mark.parametrize('grid', GRIDS)
def test_weights_sum_to_one(grid):
    for lat, lon in [(45.62, -122.65), (0.0, 0.0), (-33.9, 151.2), (25.92, -89.67)]:
        w = sum(w for _, _, w in grid_indices(grid, lat, lon))
        assert np.isclose(w, 1.0)


@pytest.mark.parametrize('grid', GRIDS)
def test_indices_stay_in_range(grid):
    for lat, lon in [(90.0, 0.0), (-90.0, 0.0), (0.0, -0.001), (0.0, 359.999)]:
        for iy, ix, _ in grid_indices(grid, lat, lon):
            assert 0 <= iy < grid.nlat
            assert 0 <= ix < grid.nlon


@pytest.mark.parametrize('grid', GRIDS)
def test_cell_latlon_round_trips(grid):
    lat, lon = grid.cell_latlon(100, 200)
    corners = grid_indices(grid, lat, lon)
    hit = max(corners, key=lambda c: c[2])
    assert (hit[0], hit[1]) == (100, 200)
    assert np.isclose(hit[2], 1.0)


def test_coarse_grid_picks_a_different_cell_than_the_fine_one():
    """The whole reason for the descriptor: 0.5 and 0.25 must not agree."""
    lat, lon = 45.62, -122.65
    coarse = max(grid_indices(GEFS_050, lat, lon), key=lambda c: c[2])[:2]
    fine = max(grid_indices(GFS_025, lat, lon), key=lambda c: c[2])[:2]
    assert coarse != fine
    assert np.isclose(GEFS_050.cell_latlon(*coarse)[0], 45.5)
    assert np.isclose(GFS_025.cell_latlon(*fine)[0], 45.5)
    # same latitude, different row index -- which is exactly the bug that
    # reusing GFS's constants for a half-degree model would have introduced.
    assert coarse[0] != fine[0]


def test_haversine_is_zero_at_the_same_point_and_symmetric():
    assert np.isclose(haversine_km(45.0, -122.0, 45.0, -122.0), 0.0)
    a = haversine_km(45.0, -122.0, 46.0, -121.0)
    b = haversine_km(46.0, -121.0, 45.0, -122.0)
    assert np.isclose(a, b)
    assert 100 < a < 150


def _uniform(grid, land_value):
    mask = np.full(grid.shape, land_value, dtype=float)
    values = np.full(grid.shape, 280.0, dtype=float)
    return values, mask


@pytest.mark.parametrize('grid', [GFS_025, GEFS_050])
def test_bilinear_when_all_four_corners_share_the_surface(grid):
    values, mask = _uniform(grid, 1.0)
    site = {'lat': 45.62, 'lon': -122.65, 'platform': 'airport'}
    val, method, dist = extract(grid, values, mask, site)
    assert method == 'bilinear'
    assert np.isclose(val, 280.0)
    assert dist is not None and dist >= 0


@pytest.mark.parametrize('grid', [GFS_025, GEFS_050])
def test_buoy_on_an_all_land_grid_finds_nothing(grid):
    values, mask = _uniform(grid, 1.0)
    site = {'lat': 45.62, 'lon': -122.65, 'platform': 'buoy'}
    assert extract(grid, values, mask, site) == (None, None, None)


def test_nearest_matching_crosses_the_prime_meridian():
    """ix wraps, so a site just east of 0 can take a cell just west of it."""
    grid = GFS_025
    mask = np.zeros(grid.shape, dtype=float)
    values = np.zeros(grid.shape, dtype=float)
    iy = int(round(grid.row(10.0)))
    mask[iy, grid.nlon - 1] = 1.0      # 359.75E, i.e. 0.25W
    values[iy, grid.nlon - 1] = 291.0
    hit = nearest_matching(grid, 10.0, 0.1, mask, want_land=True)
    assert hit is not None
    d, hy, hx = hit
    assert (hy, hx) == (iy, grid.nlon - 1)
    assert values[hy, hx] == 291.0
    assert d < 50


def test_a_custom_grid_with_a_lower_first_row():
    """lat0 is a parameter, not an assumption, for any regional subset."""
    grid = LatLonGrid(0.1, 0.1, 401, 3600, lat0=50.0)
    lat, lon = 45.0, -122.0
    corners = grid_indices(grid, lat, lon)
    hit = max(corners, key=lambda c: c[2])
    assert np.isclose(grid.cell_latlon(hit[0], hit[1])[0], 45.0)
    assert hit[0] == 50
