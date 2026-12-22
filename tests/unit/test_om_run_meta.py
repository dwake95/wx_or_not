"""P2-3: the Open-Meteo run-time resolver.

These tests pin the two judgements the resolver makes that a collector cannot
make for itself: whether a published meta.json is fresh enough for its run to
be called exact, and -- when it is not -- what the current cycle is.

Every case here is offline. interpret_meta() and latest_scheduled_run() take
the raw dict and a clock, so the staleness rule is testable without reaching
the network, which is the part that decides whether a figure is allowed to be
called exact.
"""
from datetime import datetime, timedelta, timezone

import pytest

from src.collectors import om_run_meta as orm


def ts(y, m, d, h):
    """Epoch seconds; h may exceed 23 so a lag can cross midnight."""
    base = datetime(y, m, d, tzinfo=timezone.utc) + timedelta(hours=h)
    return int(base.timestamp())


def utc(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


def meta(init_h, avail_h, interval=21600, step=3600, day=22):
    return {
        'last_run_initialisation_time': ts(2026, 12, day, init_h),
        'last_run_availability_time': ts(2026, 12, day, avail_h),
        'update_interval_seconds': interval,
        'temporal_resolution_seconds': step,
    }


class TestFreshness:
    def test_a_recent_run_is_fresh(self):
        m = orm.interpret_meta('x', meta(12, 18), utc(2026, 12, 22, 20))
        assert m.fresh
        assert m.init_time == utc(2026, 12, 22, 12)
        assert m.lag == timedelta(hours=6)

    def test_a_run_a_little_late_is_still_fresh(self):
        """Interval 6 h + lag 6 h + 6 h grace == 18 h of tolerance.

        A model that is merely running late must not be mistaken for an
        abandoned directory, or a single slow morning would silently demote a
        whole model to inexact.
        """
        m = orm.interpret_meta('x', meta(12, 18), utc(2026, 12, 23, 5))
        assert m.fresh

    def test_a_run_well_past_the_tolerance_is_stale(self):
        m = orm.interpret_meta('x', meta(12, 18), utc(2026, 12, 23, 7))
        assert not m.fresh

    def test_a_three_week_old_directory_is_stale(self):
        """dwd_icon's real state on 2026-12-22: last run 2026-11-30 12Z.

        This is the case that matters most. The directory answers 200 OK with a
        confidently-formatted run time, and an earlier pass recorded it as
        DWD_ICON_GLOBAL's source. A stale file is worse than a missing one.
        """
        m = orm.interpret_meta('dwd_icon', meta(12, 16, day=1),
                               utc(2026, 12, 22, 22))
        assert not m.fresh

    def test_an_empty_file_resolves_to_nothing(self):
        assert orm.interpret_meta('x', {}, utc(2026, 12, 22, 20)) is None

    def test_a_missing_availability_time_is_not_a_negative_lag(self):
        raw = {'last_run_initialisation_time': ts(2026, 12, 22, 12)}
        m = orm.interpret_meta('x', raw, utc(2026, 12, 22, 20))
        assert m.lag == timedelta(0)

    def test_an_availability_before_the_run_is_clamped(self):
        m = orm.interpret_meta('x', meta(12, 9), utc(2026, 12, 22, 20))
        assert m.lag == timedelta(0)


class TestScheduleFallback:
    def test_the_cycle_phase_survives_a_stale_file(self):
        """bom_access_global: 00/06/12/18, last updated June 2025.

        The cadence outlives the file. Six-hourly runs phased on 00Z with the
        ~7.6 h lag the stale file still records means that at 22Z the newest
        run that can be available is 12Z -- 18Z would not be out until 02Z the
        next day. This is the live answer the resolver gives for ACCESS-G.
        """
        m = orm.interpret_meta('bom', meta(18, 18 + 8, day=1), utc(2026, 12, 22, 22))
        assert not m.fresh
        assert orm.latest_scheduled_run(m, utc(2026, 12, 22, 22)) == utc(2026, 12, 22, 12)

    def test_a_run_not_yet_available_is_not_claimed(self):
        """At 15Z with a 6 h lag, the 12Z run is not out yet; 06Z is."""
        m = orm.interpret_meta('x', meta(12, 18, day=1), utc(2026, 12, 22, 15))
        assert orm.latest_scheduled_run(m, utc(2026, 12, 22, 15)) == utc(2026, 12, 22, 6)

    def test_a_twelve_hourly_model_keeps_its_twelve_hour_phase(self):
        m = orm.interpret_meta('x', meta(12, 18, interval=43200, day=1),
                               utc(2026, 12, 22, 23))
        assert orm.latest_scheduled_run(m, utc(2026, 12, 22, 23)) == utc(2026, 12, 22, 12)

    def test_an_hourly_model_falls_back_hour_by_hour(self):
        m = orm.interpret_meta('x', meta(12, 13, interval=3600, day=1),
                               utc(2026, 12, 22, 23, 40))
        assert orm.latest_scheduled_run(m, utc(2026, 12, 22, 23, 40)) == utc(2026, 12, 22, 22)

    def test_the_fallback_never_returns_a_future_run(self):
        now = utc(2026, 12, 22, 22, 30)
        for interval in (3600, 10800, 21600, 43200):
            for init_h in range(0, 24):
                m = orm.interpret_meta('x', meta(init_h, init_h, interval=interval, day=1), now)
                got = orm.latest_scheduled_run(m, now)
                assert got <= now, (interval, init_h, got)


class TestNativeStep:
    @pytest.mark.parametrize('step_s,hours', [(3600, 1.0), (10800, 3.0), (21600, 6.0)])
    def test_the_native_step_is_reported_in_hours(self, step_s, hours):
        m = orm.interpret_meta('x', meta(12, 18, step=step_s), utc(2026, 12, 22, 20))
        assert m.native_step_hours == hours

    def test_a_six_hourly_model_served_hourly_is_visible_as_such(self):
        """JMA GSM: temporal_resolution_seconds is 21600 while the API serves
        168 hourly values a run. Five of every six are interpolation, not model
        output, and P2-4 must count them apart. The only place that fact is
        exposed is this field.
        """
        m = orm.interpret_meta('jma_gsm', meta(12, 21, step=21600), utc(2026, 12, 22, 22))
        assert m.native_step_hours == 6.0
        assert m.fresh


class TestSlugRegistry:
    def test_every_delivering_open_meteo_model_has_a_slug(self):
        from src.collectors.open_meteo_collector import (
            OPEN_METEO_MODELS, NON_DELIVERING_MODELS)
        for om_model, db_name in OPEN_METEO_MODELS.items():
            assert db_name in orm.SLUGS, f'{db_name} has no metadata slug'

    def test_the_abandoned_directories_are_not_used(self):
        """dwd_icon and cmc_gem_gdps both answer 200 and both stopped updating.

        They are the two slugs an earlier guess-driven pass recorded. Guarding
        them by name is cheap and stops the guess being reintroduced.
        """
        assert 'dwd_icon' not in orm.SLUGS.values()
        assert 'cmc_gem_gdps' not in orm.SLUGS.values()
        assert orm.SLUGS['DWD_ICON_GLOBAL'] == 'dwd_icon_global_native'
        assert orm.SLUGS['CMC_GDPS'] == 'cmc_gem_gdps_15km'

    def test_the_seamless_blends_are_never_exact(self, monkeypatch):
        """A blend splices models with different run times, so no single
        init_time is right for its whole lead range. Resolving one and calling
        it exact would be a fabrication at every lead past the first member.
        """
        monkeypatch.setattr(orm, 'fetch_meta',
                            lambda slug, session=None, now=None:
                            orm.interpret_meta(slug, meta(12, 18), now or utc(2026, 12, 22, 20)))
        for name in orm.SEAMLESS_BACKING:
            res = orm.resolve(name, now=utc(2026, 12, 22, 20))
            assert res.init_time is not None
            assert res.exact is False
            assert res.method == 'schedule'

    def test_a_model_with_no_slug_resolves_to_nothing(self):
        res = orm.resolve('GFS', now=utc(2026, 12, 22, 20))
        assert res.init_time is None and res.exact is False
        assert res.method == 'unresolved'


class TestResolve:
    def test_a_fresh_model_resolves_exact(self, monkeypatch):
        monkeypatch.setattr(orm, 'fetch_meta',
                            lambda slug, session=None, now=None:
                            orm.interpret_meta(slug, meta(12, 18), now or utc(2026, 12, 22, 20)))
        res = orm.resolve('UKMO_GLOBAL', now=utc(2026, 12, 22, 20))
        assert res.exact and res.method == 'meta_json'
        assert res.init_time == utc(2026, 12, 22, 12)

    def test_a_stale_model_resolves_inexact_but_not_to_none(self, monkeypatch):
        """Degrading provenance is right; stopping collection is not."""
        monkeypatch.setattr(orm, 'fetch_meta',
                            lambda slug, session=None, now=None:
                            orm.interpret_meta(slug, meta(18, 18, day=1), now or utc(2026, 12, 22, 20)))
        res = orm.resolve('BOM_ACCESS_G', now=utc(2026, 12, 22, 20))
        assert res.init_time is not None
        assert res.exact is False and res.method == 'schedule'

    def test_an_unreachable_bucket_does_not_raise(self, monkeypatch):
        monkeypatch.setattr(orm, 'fetch_meta', lambda *a, **k: None)
        res = orm.resolve('JMA_GSM', now=utc(2026, 12, 22, 20))
        assert res == orm.Resolution(None, False, 'unresolved', None)


class TestSingleModelKeyFallback:
    """The bare, unsuffixed response key belongs to ONE model.

    Open-Meteo suffixes keys with the model id unless exactly one model was
    requested. The collector iterates its whole model map regardless of what
    was asked for, so an unguarded fallback to the bare key made every model in
    the map match -- writing one model's numbers under all eleven names. These
    tests pin the guard; the bug they cover was reproduced against the live API
    and wrote 4,080 rows apiece for ten models that had not been requested.
    """

    def test_a_suffixed_key_is_matched_to_its_own_model(self):
        from src.collectors.open_meteo_collector import model_values
        hourly = {'temperature_2m_jma_gsm': [1, 2], 'temperature_2m_icon_global': [3, 4]}
        assert model_values(hourly, 'temperature_2m', 'jma_gsm',
                            ['jma_gsm', 'icon_global']) == [1, 2]
        assert model_values(hourly, 'temperature_2m', 'icon_global',
                            ['jma_gsm', 'icon_global']) == [3, 4]

    def test_a_bare_key_goes_to_the_only_model_requested(self):
        from src.collectors.open_meteo_collector import model_values
        hourly = {'temperature_2m': [1, 2]}
        assert model_values(hourly, 'temperature_2m', 'jma_gsm', ['jma_gsm']) == [1, 2]

    def test_a_bare_key_is_refused_for_every_other_model(self):
        """The defect, stated as a test: on a one-model response the other ten
        entries of the map must come back empty, not come back with this
        model's numbers."""
        from src.collectors.open_meteo_collector import (
            model_values, OPEN_METEO_MODELS)
        hourly = {'temperature_2m': [1, 2]}
        claimed = [m for m in OPEN_METEO_MODELS
                   if model_values(hourly, 'temperature_2m', m, ['jma_gsm']) is not None]
        assert claimed == ['jma_gsm']

    def test_a_bare_key_is_refused_when_the_request_is_unknown(self):
        from src.collectors.open_meteo_collector import model_values
        hourly = {'temperature_2m': [1, 2]}
        assert model_values(hourly, 'temperature_2m', 'jma_gsm', None) is None

    def test_an_absent_model_yields_nothing(self):
        """icon_eu and meteofrance_arpege_europe come back with no key at all
        at a North American coordinate -- the response simply omits them."""
        from src.collectors.open_meteo_collector import model_values
        hourly = {'temperature_2m_jma_gsm': [1, 2]}
        assert model_values(hourly, 'temperature_2m', 'icon_eu',
                            ['jma_gsm', 'icon_eu']) is None
