"""Point extraction from a regular latitude/longitude grid.

GFS, GEFS and ECMWF open data all publish on a plain lat/lon grid that differs
only in spacing and extent, so the geometry below is written once against a
grid descriptor rather than once per model. HRRR, RAP and NBM are *not* here:
those are Lambert conformal, and the analytic row/column arithmetic in this
module does not describe them. They need the projection's own coordinates
(``grb.latlons()``) and a spatial index; putting them through these functions
would silently return the wrong cell rather than fail.

The surface-type rule is the reason this is not a one-line interpolation.
Averaging the four cells around a coastal site mixes sea-surface and
land-surface values into a number that describes neither, and the registry this
feeds is largely coastal sites and buoys. So a bilinear value is produced only
where all four surrounding cells share the site's surface type; otherwise the
nearest cell of the matching type is used and the row records which happened.
"""

from typing import NamedTuple

import numpy as np

EARTH_RADIUS_KM = 6371.0


class LatLonGrid(NamedTuple):
    """A regular lat/lon grid, row 0 at ``lat0`` and running south.

    ``lon`` is stored 0..360 going east from the prime meridian, which is how
    every grid here is published; callers pass ordinary -180..180 longitudes
    and the modulo in :meth:`col` does the conversion.
    """

    dlat: float
    dlon: float
    nlat: int
    nlon: int
    lat0: float = 90.0

    @property
    def shape(self):
        return (self.nlat, self.nlon)

    def row(self, lat):
        return (self.lat0 - lat) / self.dlat

    def col(self, lon):
        return (lon % 360.0) / self.dlon

    def cell_latlon(self, iy, ix):
        return (self.lat0 - iy * self.dlat,
                ((ix * self.dlon + 180.0) % 360.0) - 180.0)


# The grids in use. Shapes are the published ones, not inferred from a file:
# a GRIB whose message count disagrees with the shape here should fail loudly.
GFS_025 = LatLonGrid(0.25, 0.25, 721, 1440)
GEFS_050 = LatLonGrid(0.5, 0.5, 361, 720)
GEFS_025 = LatLonGrid(0.25, 0.25, 721, 1440)
ECMWF_025 = LatLonGrid(0.25, 0.25, 721, 1440)


def haversine_km(a_lat, a_lon, b_lat, b_lon):
    p1, p2 = np.radians(a_lat), np.radians(b_lat)
    dp, dl = p2 - p1, np.radians(b_lon - a_lon)
    h = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(h))


def grid_indices(grid, lat, lon):
    """The four surrounding cells and their bilinear weights, which sum to 1."""
    y = grid.row(lat)
    x = grid.col(lon)
    y0, x0 = int(np.floor(y)), int(np.floor(x))
    fy, fx = y - y0, x - x0
    y1, x1 = min(y0 + 1, grid.nlat - 1), (x0 + 1) % grid.nlon
    return [(y0, x0, (1 - fy) * (1 - fx)), (y0, x1, (1 - fy) * fx),
            (y1, x0, fy * (1 - fx)),       (y1, x1, fy * fx)]


def nearest_matching(grid, lat, lon, mask, want_land, radius=3):
    """Nearest cell whose surface type matches, searched outward."""
    y0 = int(round(grid.row(lat)))
    x0 = int(round(grid.col(lon)))
    best = None
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            iy, ix = y0 + dy, (x0 + dx) % grid.nlon
            if not (0 <= iy < grid.nlat):
                continue
            if (mask[iy, ix] >= 0.5) != want_land:
                continue
            clat, clon = grid.cell_latlon(iy, ix)
            d = haversine_km(lat, lon, clat, clon)
            if best is None or d < best[0]:
                best = (d, iy, ix)
    return best


def extract(grid, values, mask, site):
    """One site's value, the method it came by, and the distance it came from.

    Returns ``(None, None, None)`` when no cell of the site's own surface type
    lies within the search radius -- an island smaller than the grid spacing,
    say. A caller must treat that as missing, never as zero.
    """
    lat, lon = site['lat'], site['lon']
    want_land = site['platform'] != 'buoy'
    corners = grid_indices(grid, lat, lon)

    if all((mask[iy, ix] >= 0.5) == want_land for iy, ix, _ in corners):
        val = sum(values[iy, ix] * w for iy, ix, w in corners)
        iy, ix, _ = max(corners, key=lambda c: c[2])
        clat, clon = grid.cell_latlon(iy, ix)
        return val, 'bilinear', haversine_km(lat, lon, clat, clon)

    hit = nearest_matching(grid, lat, lon, mask, want_land)
    if hit is None:
        return None, None, None
    d, iy, ix = hit
    return values[iy, ix], 'nearest_same_surface', d
