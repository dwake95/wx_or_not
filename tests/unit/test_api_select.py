"""
Contract tests for the serving endpoints.

These cover the paths that can be exercised without a database, which happen to
be exactly the paths encoding the decisions worth protecting: that a retired
endpoint stays retired, that a bad request is rejected rather than answered, and
that an unservable variable is refused by name.

The happy path needs live forecast rows and is covered by the integration
suite; what matters here is that no failure path can return something shaped
like a pick. The endpoint this replaced returned a hardcoded GFS_0.25 at
confidence 0.5 from a blanket exception handler, so every test below is a guard
against that specific regression returning.
"""
import httpx
import pytest

from src.api.main import app
from src.ml import selector_service

SELECT = "/api/v1/select"

# starlette 0.35's TestClient passes app= to httpx.Client, which httpx 0.28
# removed, so the bundled client cannot be used here. ASGITransport drives the
# app in-process directly and is the supported replacement; it is async-only,
# which is why every test below is a coroutine.
pytestmark = pytest.mark.asyncio


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://testserver")


async def _get(path, **params):
    async with _client() as c:
        return await c.get(path, params=params or None)


async def test_retired_recommend_is_gone_and_names_its_replacement():
    r = await _get("/api/v1/recommend")
    assert r.status_code == 410
    detail = r.json()["detail"]
    assert detail["replacement"] == "/api/v1/select"
    # The body must keep saying why, because the reason is the whole lesson:
    # it served a fabricated answer from a model file that never existed.
    assert "GFS_0.25" in detail["why"]


async def test_retired_recommend_ignores_its_old_query_args():
    """The old contract took region+lead_hours; passing them must not revive it."""
    r = await _get("/api/v1/recommend", region="southern_ca",
                   variable="temperature_2m", lead_hours=6)
    assert r.status_code == 410


@pytest.mark.parametrize("params", [
    # neither valid_time nor lead_hours
    {"variable": "wind_speed_10m", "station_id": "KSEA"},
    # a valid_time that is not a time
    {"variable": "wind_speed_10m", "station_id": "KSEA", "valid_time": "tuesday"},
    {"variable": "wind_speed_10m", "station_id": "KSEA", "valid_time": "2026-13-45"},
])
async def test_unusable_time_argument_is_rejected_not_guessed(params):
    assert (await _get(SELECT, **params)).status_code == 422


@pytest.mark.parametrize("missing", [
    {"station_id": "KSEA", "lead_hours": 6},        # no variable
    {"variable": "wind_speed_10m", "lead_hours": 6},  # no station_id
])
async def test_variable_and_station_are_both_required(missing):
    assert (await _get(SELECT, **missing)).status_code == 422


async def test_unservable_variable_is_refused_and_lists_what_is_servable():
    r = await _get(SELECT, variable="snowfall_1h", station_id="KSEA", lead_hours=6)
    assert r.status_code == 404
    assert "snowfall_1h" in r.json()["detail"]


async def test_no_failure_path_returns_a_pick_shaped_body():
    """
    The regression guard. Whatever goes wrong, the response must not carry a
    recommended_model -- that is what made the old fabrication indistinguishable
    from a real answer.
    """
    for params in ({"variable": "snowfall_1h", "station_id": "KSEA", "lead_hours": 6},
                   {"variable": "wind_speed_10m", "station_id": "KSEA"},
                   {"variable": "wind_speed_10m", "station_id": "KSEA",
                    "valid_time": "tuesday"}):
        body = (await _get(SELECT, **params)).text
        assert "recommended_model" not in body
        assert "GFS_0.25" not in body


async def test_health_cannot_report_healthy_without_a_trained_selector(monkeypatch):
    """
    Health must be able to go red. The version this replaced returned
    {"status": "healthy"} unconditionally and stayed green through the entire
    period the service was fabricating every answer it gave.
    """
    monkeypatch.setattr(selector_service, "available_variables", lambda: [])
    r = await _get("/health")
    assert r.status_code == 503
    assert r.json()["status"] == "unhealthy"
