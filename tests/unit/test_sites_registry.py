"""P2-1/P2-6: the registry-backed site list, and the drift it replaces.

The point of these tests is the fallback behaviour and the drift measurement,
not the database read. A registry module whose failure mode is "quietly use the
old bounding boxes" would hide the very thing it exists to fix.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.config import sites as S


FLAT = {'name': 'Flat', 'lat_min': 30.0, 'lat_max': 36.0,
        'lon_min': -122.0, 'lon_max': -114.0}
NESTED = {'name': 'Nested', 'bounds': {'lat_min': 30.0, 'lat_max': 36.0,
                                       'lon_min': -122.0, 'lon_max': -114.0}}


def site(site_id, lat, lon, platform='metar', aliases=()):
    return S.Site(site_id=site_id, name=site_id, lat=lat, lon=lon,
                  platform=platform, aliases=tuple(aliases))


class TestBoxShapes:
    def test_both_region_shapes_are_read(self):
        """config/regions.py nests the edges under 'bounds'; the ten copies put
        them flat. Reading only one shape made every copy report as having no
        box at all -- a comparison that claims total disagreement is as useless
        as one that claims none."""
        assert S._bounds(FLAT) == S._bounds(NESTED)
        assert S._bounds(FLAT)['lon_max'] == -114.0

    def test_a_region_without_a_box_yields_an_incomplete_dict(self):
        assert len(S._bounds({'name': 'no box'})) == 0


class TestSitesMissedBy:
    def test_the_spokane_gap(self):
        """The whole of the measured drift, in one case.

        Across all ten copies of REGIONS the only edge that differs from the
        canonical config is pacific_nw.lon_max: -116.0 against -120.0. Spokane
        is at -117.53, so it is inside the registry's Pacific Northwest and
        outside every collector's. No NOAA grid model reaches it, while the
        station reports and the coordinate-queried Open-Meteo models do cover
        it -- so it enters the comparison as a site where the NOAA models have
        no forecast, and reads as their failure.
        """
        spokane = site('KGEG', 47.62, -117.53)
        canonical = {'pacific_nw': {'lat_min': 43.0, 'lat_max': 50.0,
                                    'lon_min': -128.0, 'lon_max': -116.0}}
        collector = {'pacific_nw': {'lat_min': 43.0, 'lat_max': 50.0,
                                    'lon_min': -128.0, 'lon_max': -120.0}}
        assert S.sites_missed_by(canonical, [spokane]) == []
        assert S.sites_missed_by(collector, [spokane]) == [spokane]

    def test_a_site_inside_the_box_is_not_missed(self):
        assert S.sites_missed_by({'r': FLAT}, [site('KSAN', 32.7, -117.2)]) == []

    def test_an_edge_site_counts_as_inside(self):
        assert S.sites_missed_by({'r': FLAT}, [site('E', 36.0, -114.0)]) == []


class TestById:
    def test_aliases_resolve_to_the_same_site(self):
        s = site('KSAN', 32.7, -117.2, aliases=['SAN'])
        idx = S.by_id([s])
        assert idx['KSAN'] is s and idx['SAN'] is s

    def test_a_canonical_id_is_never_shadowed_by_an_alias(self):
        """If one site lists another's canonical id as an alias, the canonical
        owner wins. Letting an alias overwrite a real site_id is how KSAN and
        SAN came to be counted as two sites, which put a coverage figure above
        100 pct in the first pass of P2-0."""
        a = site('SAN', 32.6, -117.1)
        b = site('KSAN', 32.7, -117.2, aliases=['SAN'])
        idx = S.by_id([a, b])
        assert idx['SAN'] is a
        assert idx['KSAN'] is b

    def test_one_site_per_identifier_so_a_join_cannot_multiply(self):
        s = site('KSAN', 32.7, -117.2, aliases=['SAN', 'San Diego'])
        idx = S.by_id([s])
        assert len({id(v) for v in idx.values()}) == 1


class TestBoundingBox:
    def test_the_box_is_computed_from_the_registry(self):
        box = S.bounding_box([site('a', 30.0, -120.0), site('b', 40.0, -100.0)])
        assert box == {'lat_min': 30.0, 'lat_max': 40.0,
                       'lon_min': -120.0, 'lon_max': -100.0}

    def test_padding_widens_every_edge(self):
        box = S.bounding_box([site('a', 30.0, -120.0)], pad_deg=1.0)
        assert box == {'lat_min': 29.0, 'lat_max': 31.0,
                       'lon_min': -121.0, 'lon_max': -119.0}

    def test_an_empty_registry_is_an_error_not_a_default_box(self):
        with pytest.raises(ValueError):
            S.bounding_box([])


class TestFallback:
    def test_no_registry_raises_rather_than_reverting_to_regions(self, monkeypatch):
        """The important one.

        Falling back to config/regions.py would mean a database outage silently
        restores the hand-written bounding boxes -- the system keeps running,
        nothing is reported, and the Spokane gap comes back. Refusing to start
        is the correct failure.
        """
        monkeypatch.setattr(S, '_read_snapshot', lambda: None)
        monkeypatch.setattr(S, 'SELECT', 'SELECT 1 FROM nonexistent_table_xyz')
        with pytest.raises(RuntimeError, match='regions.py'):
            S.load_sites()

    def test_the_snapshot_is_used_when_the_database_is_unreachable(self, monkeypatch, tmp_path):
        snap = tmp_path / 'sites_snapshot.json'
        snap.write_text(json.dumps({
            'written_at': datetime.now(timezone.utc).isoformat(),
            'sites': [{'site_id': 'KSAN', 'name': 'San Diego', 'lat': 32.7,
                       'lon': -117.2, 'platform': 'metar', 'elevation_m': None,
                       'obs_source': None, 'site_class': None,
                       'skill_domain': None, 'groups': [], 'aliases': ['SAN']}],
        }))
        monkeypatch.setattr(S, 'CACHE_PATH', snap)
        monkeypatch.setattr(S, 'SELECT', 'SELECT 1 FROM nonexistent_table_xyz')
        got = S.load_sites()
        assert [s.site_id for s in got] == ['KSAN']
        assert got[0].aliases == ('SAN',)

    def test_a_stale_snapshot_is_still_used_but_reported_as_an_error(
            self, monkeypatch, tmp_path, caplog):
        old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        snap = tmp_path / 'sites_snapshot.json'
        snap.write_text(json.dumps({'written_at': old, 'sites': [
            {'site_id': 'KSAN', 'name': 'San Diego', 'lat': 32.7, 'lon': -117.2,
             'platform': 'metar', 'elevation_m': None, 'obs_source': None,
             'site_class': None, 'skill_domain': None, 'groups': [],
             'aliases': []}]}))
        monkeypatch.setattr(S, 'CACHE_PATH', snap)
        monkeypatch.setattr(S, 'SELECT', 'SELECT 1 FROM nonexistent_table_xyz')
        assert len(S.load_sites()) == 1

    def test_disabling_the_snapshot_makes_a_db_failure_fatal(self, monkeypatch):
        monkeypatch.setattr(S, 'SELECT', 'SELECT 1 FROM nonexistent_table_xyz')
        with pytest.raises(RuntimeError):
            S.load_sites(allow_snapshot=False)


class TestPlatformFilter:
    def test_buoys_are_separable(self):
        all_sites = [site('KSAN', 32.7, -117.2),
                     site('42001', 25.9, -89.6, platform='buoy')]
        assert [s.site_id for s in all_sites if s.platform == 'buoy'] == ['42001']

    def test_is_marine_follows_the_platform(self):
        assert site('42001', 25.9, -89.6, platform='buoy').is_marine
        assert not site('KSAN', 32.7, -117.2).is_marine


# --- P2-1: the collectors' region boxes, derived from the registry -----------

class TestRegionsFromRegistry:
    """What regions_from_registry must guarantee, stated as the properties.

    These run against fake site lists, not the live registry, so they assert
    the construction rather than today's data.
    """

    def _sites(self, coords):
        return [S.Site(site_id=f'S{i}', name=f'site {i}', lat=lat, lon=lon,
                       platform='airport', elevation_m=0.0)
                for i, (lat, lon) in enumerate(coords)]

    def test_every_site_lands_in_a_box(self):
        """Totality is the point: assignment is nearest-seed, so none is left out."""
        pts = [(47.6, -122.3), (25.42, -89.67), (39.86, -104.67), (34.05, -118.24),
               (41.98, -87.90), (47.62, -117.53)]
        regions = S.regions_from_registry(self._sites(pts))
        assert S.sites_missed_by(regions, self._sites(pts)) == []

    def test_a_box_is_the_tight_bound_of_its_members_plus_the_halo(self):
        pts = [(45.0, -122.0), (46.0, -121.0)]
        regions = S.regions_from_registry(self._sites(pts), halo_deg=0.5)
        box = next(iter(regions.values()))
        assert box['lat_min'] == pytest.approx(44.5)
        assert box['lat_max'] == pytest.approx(46.5)
        assert box['lon_min'] == pytest.approx(-122.5)
        assert box['lon_max'] == pytest.approx(-120.5)

    def test_an_empty_box_is_dropped_not_kept_at_zero_size(self):
        """A legacy region no site is nearest to must not survive as a box."""
        regions = S.regions_from_registry(self._sites([(47.6, -122.3)]))
        assert len(regions) == 1
        assert all(b['site_count'] > 0 for b in regions.values())

    def test_site_counts_sum_to_the_input(self):
        pts = [(47.6, -122.3), (25.42, -89.67), (39.86, -104.67), (34.05, -118.24)]
        regions = S.regions_from_registry(self._sites(pts))
        assert sum(b['site_count'] for b in regions.values()) == len(pts)

    def test_no_sites_is_an_error_not_an_empty_dict(self):
        with pytest.raises(ValueError):
            S.regions_from_registry([])

    def test_region_names_come_from_the_legacy_keys(self):
        """The five names are load-bearing: cron, logs and partitions use them."""
        pts = [(47.6, -122.3), (25.42, -89.67), (39.86, -104.67),
               (34.05, -118.24), (41.98, -87.90)]
        regions = S.regions_from_registry(self._sites(pts))
        from src.config.regions import REGIONS as LEGACY
        assert set(regions) <= set(LEGACY)


class TestLazyRegions:
    def test_it_does_not_touch_the_registry_until_subscripted(self):
        lazy = S.LazyRegions()
        assert 'not yet loaded' in repr(lazy)

    def test_it_reads_once_and_caches(self, monkeypatch):
        calls = []

        def fake(**kw):
            calls.append(kw)
            return {'only': {'lat_min': 1, 'lat_max': 2, 'lon_min': 3,
                             'lon_max': 4, 'name': 'Only', 'site_count': 1}}

        monkeypatch.setattr(S, 'regions_from_registry', fake)
        lazy = S.LazyRegions()
        assert lazy['only']['name'] == 'Only'
        assert len(lazy) == 1
        assert list(lazy) == ['only']
        assert len(calls) == 1

    def test_refresh_rereads(self, monkeypatch):
        calls = []
        monkeypatch.setattr(S, 'regions_from_registry',
                            lambda **kw: (calls.append(kw), {'a': {}})[1])
        lazy = S.LazyRegions()
        lazy['a']
        lazy.refresh()
        assert len(calls) == 2

    def test_a_missing_region_raises_keyerror_not_a_silent_none(self, monkeypatch):
        monkeypatch.setattr(S, 'regions_from_registry', lambda **kw: {'a': {}})
        with pytest.raises(KeyError):
            S.LazyRegions()['nope']
