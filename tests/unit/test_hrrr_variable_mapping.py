"""P1-4: HRRR GRIB message -> canonical variable.

The inventory below is not invented. It is every message returned by
hrrr.t16z.wrfsfcf01.grib2 for the pacific_nw subregion on 2026-12-15, read with
pygrib from a download built by this collector's own build_hrrr_url(). The
NOMADS filter takes the cross product of the var_ and lev_ selections, so this
is what the collector really has to sort, not what it was meant to ask for.
"""
import pytest

from src.collectors.hrrr_collector import (
    STRICT_LEVEL_MAP,
    VAR_MAP,
    resolve_variable,
)

# (shortName, typeOfLevel, level, GRIB name)
REAL_MESSAGES = [
    ('10u', 'heightAboveGround', 10, '10 metre U wind component'),
    ('10v', 'heightAboveGround', 10, '10 metre V wind component'),
    ('2d', 'heightAboveGround', 2, '2 metre dewpoint temperature'),
    ('2r', 'heightAboveGround', 2, '2 metre relative humidity'),
    ('2t', 'heightAboveGround', 2, '2 metre temperature'),
    ('cape', 'surface', 0, 'Convective available potential energy'),
    ('dpt', 'isobaricInhPa', 850, 'Dew point temperature'),
    ('gust', 'surface', 0, 'Wind speed (gust)'),
    ('mslma', 'meanSea', 0, 'MSLP (MAPS System Reduction)'),
    ('pwat', 'atmosphereSingleLayer', 0, 'Precipitable water'),
    ('t', 'isobaricInhPa', 850, 'Temperature'),
    ('t', 'surface', 0, 'Temperature'),
    ('tcc', 'atmosphere', 0, 'Total Cloud Cover'),
    ('tp', 'surface', 0, 'Total Precipitation'),
    ('u', 'isobaricInhPa', 850, 'U component of wind'),
    ('v', 'isobaricInhPa', 850, 'V component of wind'),
    ('vis', 'surface', 0, 'Visibility'),
]


class TestTheDewpointBug:
    """The defect this file was written for."""

    def test_850mb_dewpoint_is_not_stored_as_a_2m_value(self):
        # The regression. Every download carries this message, because
        # lev_850_mb is requested for the pressure variables. Mapped by
        # shortName alone it became dewpoint_2m, which in the stored series
        # produced a 19.30 K mean dewpoint depression against HRRR's own 2 m
        # temperature and 551 rows where dewpoint exceeded temperature.
        assert resolve_variable('dpt', 'isobaricInhPa', 850) is None

    def test_the_real_2m_dewpoint_is_still_stored(self):
        # Dropping the 850 mb message must not drop the one that was wanted.
        assert resolve_variable('2d', 'heightAboveGround', 2) == 'dewpoint_2m'

    def test_dpt_at_2m_is_accepted(self):
        # Some eccodes versions name the 2 m field 'dpt' rather than '2d'.
        assert resolve_variable('dpt', 'heightAboveGround', 2) == 'dewpoint_2m'

    def test_exactly_one_message_in_a_real_download_maps_to_dewpoint(self):
        hits = [m for m in REAL_MESSAGES
                if resolve_variable(m[0], m[1], m[2]) == 'dewpoint_2m']
        assert len(hits) == 1, f'expected one 2 m dewpoint, got {hits}'
        assert hits[0][0] == '2d'

    def test_no_shortname_maps_to_dewpoint_without_a_level_check(self):
        # Guards the shape of the fix, not just its effect: if dewpoint ever
        # returns to VAR_MAP, the level guard is gone again.
        assert 'dpt' not in VAR_MAP
        assert '2d' not in VAR_MAP


class TestTheRealInventory:
    @pytest.mark.parametrize('short_name,tol,level,expected', [
        ('2t', 'heightAboveGround', 2, 'temperature_2m'),
        ('10u', 'heightAboveGround', 10, 'u_wind_10m'),
        ('10v', 'heightAboveGround', 10, 'v_wind_10m'),
        ('2r', 'heightAboveGround', 2, 'relative_humidity_2m'),
        ('gust', 'surface', 0, 'wind_gust_10m'),
        ('tcc', 'atmosphere', 0, 'cloud_cover'),
        ('mslma', 'meanSea', 0, 'mslp'),
        ('vis', 'surface', 0, 'visibility'),
        ('cape', 'surface', 0, 'cape'),
        ('tp', 'surface', 0, 'total_precipitation'),
        ('pwat', 'atmosphereSingleLayer', 0, 'precipitable_water'),
        ('t', 'isobaricInhPa', 850, 'temperature_850mb'),
    ])
    def test_each_wanted_message_resolves(self, short_name, tol, level, expected):
        assert resolve_variable(short_name, tol, level) == expected

    @pytest.mark.parametrize('short_name,tol,level', [
        ('dpt', 'isobaricInhPa', 850),   # the bug
        ('t', 'surface', 0),             # skin temperature, not 2 m air
        ('u', 'isobaricInhPa', 850),
        ('v', 'isobaricInhPa', 850),
    ])
    def test_each_unwanted_message_is_dropped(self, short_name, tol, level):
        assert resolve_variable(short_name, tol, level) is None

    def test_every_real_message_is_either_mapped_or_dropped(self):
        # No message may raise, whatever comes back.
        for sn, tol, lvl, _name in REAL_MESSAGES:
            assert resolve_variable(sn, tol, lvl) is None or isinstance(
                resolve_variable(sn, tol, lvl), str)

    def test_no_two_messages_claim_the_same_2m_variable(self):
        # The general form of the dewpoint bug: two altitudes of one field both
        # resolving to the same canonical name, so whichever is written last
        # wins and the series silently mixes them.
        seen = {}
        for sn, tol, lvl, _ in REAL_MESSAGES:
            var = resolve_variable(sn, tol, lvl)
            if var is None:
                continue
            assert var not in seen, (
                f'{var} claimed by both {seen[var]} and {(sn, tol, lvl)}')
            seen[var] = (sn, tol, lvl)


class TestStrictMapShape:
    def test_a_strict_shortname_is_dropped_at_any_other_level(self):
        for (sn, tol, lvl) in STRICT_LEVEL_MAP:
            assert resolve_variable(sn, tol, lvl) is not None
            # Same name, deliberately wrong level.
            assert resolve_variable(sn, 'isobaricInhPa', 500) is None

    def test_an_unknown_shortname_is_dropped_not_guessed(self):
        assert resolve_variable('refd', 'heightAboveGround', 1000) is None
