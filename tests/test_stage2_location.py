"""
Stage 2 location search tests.

These use a fake HTTP transport and a fake clock, so no request reaches the real
Nominatim server and no test waits in real time.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.location_service import (
    LocationSearchService,
    LocationServiceError,
    normalize_query,
)

SAMPLE_ITEMS: list[dict[str, Any]] = [
    {
        "lat": "17.4401",
        "lon": "78.3489",
        "name": "Gachibowli",
        "display_name": "Gachibowli, Serilingampally Mandal, Hyderabad, Telangana, India",
        "type": "suburb",
    },
    {
        "lat": "17.4500",
        "lon": "78.3600",
        "name": "",
        "display_name": "Unnamed place, Hyderabad, India",
        "type": "road",
    },
]


class FakeClock:
    """Manually advanced clock used in place of time.monotonic."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make_settings(**overrides: Any) -> Settings:
    """Settings for tests: no .env file, no real network, short timeouts."""
    values: dict[str, Any] = {
        "_env_file": None,
        "app_env": "testing",
        "cors_origins": "http://localhost:5500",
        "log_level": "WARNING",
        "nominatim_base_url": "https://nominatim.test",
        "nominatim_user_agent": "RoadGuardAI-test/0.0 (tests)",
        "nominatim_contact_email": "dev@example.com",
        "nominatim_min_interval_seconds": 1.0,
        "location_cache_ttl_seconds": 600,
        "location_cache_max_entries": 3,
    }
    values.update(overrides)
    return Settings(**values)


def make_service(handler, settings: Settings | None = None, clock: FakeClock | None = None):
    """Create a service whose HTTP calls go to ``handler``. Returns (service, clock, requests)."""
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    clock = clock or FakeClock()
    service = LocationSearchService(
        settings or make_settings(),
        transport=httpx.MockTransport(wrapped),
        clock=clock,
        sleep=clock.sleep,
    )
    return service, clock, requests


def ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=SAMPLE_ITEMS)


# ---------- Query validation ----------


@pytest.mark.parametrize("raw", ["", "   ", "\t\n"])
def test_empty_query_is_rejected(raw: str) -> None:
    with pytest.raises(LocationServiceError) as exc:
        normalize_query(raw)
    assert exc.value.status_code == 400


def test_too_short_query_is_rejected() -> None:
    with pytest.raises(LocationServiceError) as exc:
        normalize_query("ab")
    assert exc.value.status_code == 400
    assert "at least 3" in exc.value.message


def test_too_long_query_is_rejected() -> None:
    with pytest.raises(LocationServiceError) as exc:
        normalize_query("a" * 201)
    assert exc.value.status_code == 400


def test_control_characters_are_rejected() -> None:
    with pytest.raises(LocationServiceError) as exc:
        normalize_query("Gachi\x00bowli")
    assert exc.value.status_code == 400


def test_query_whitespace_is_collapsed() -> None:
    assert normalize_query("  Gachibowli,   Hyderabad ") == "Gachibowli, Hyderabad"


# ---------- Parsing and the outgoing request ----------


def test_search_returns_parsed_results() -> None:
    service, _, _ = make_service(ok_handler)

    query, matches = service.search("Gachibowli, Hyderabad")

    assert query == "Gachibowli, Hyderabad"
    assert len(matches) == 2
    assert matches[0].name == "Gachibowli"
    assert matches[0].latitude == pytest.approx(17.4401)
    assert matches[0].longitude == pytest.approx(78.3489)
    assert matches[0].place_type == "suburb"
    # An unnamed result falls back to the first part of its display name.
    assert matches[1].name == "Unnamed place"


def test_request_identifies_the_application_and_contact() -> None:
    service, _, requests = make_service(ok_handler)

    service.search("Gachibowli")

    sent = requests[0]
    assert sent.url.host == "nominatim.test"
    assert sent.url.path == "/search"
    assert sent.headers["user-agent"] == "RoadGuardAI-test/0.0 (tests)"
    assert sent.url.params["format"] == "jsonv2"
    assert sent.url.params["email"] == "dev@example.com"
    assert sent.url.params["q"] == "Gachibowli"


def test_request_omits_email_when_not_configured() -> None:
    service, _, requests = make_service(ok_handler, settings=make_settings(nominatim_contact_email=None))

    service.search("Gachibowli")

    assert "email" not in requests[0].url.params


def test_malformed_items_are_skipped() -> None:
    payload = [
        {"lat": "not-a-number", "lon": "78.0", "display_name": "Bad"},
        {"lat": "95.0", "lon": "78.0", "display_name": "Latitude out of range"},
        {"lat": "17.0", "lon": "78.0", "display_name": ""},
        "not a dict",
        {"lat": "17.2", "lon": "78.2", "display_name": "Valid place, India"},
    ]
    service, _, _ = make_service(lambda request: httpx.Response(200, json=payload))

    _, matches = service.search("Mixed results")

    assert [m.display_name for m in matches] == ["Valid place, India"]


def test_results_are_capped_at_five() -> None:
    payload = [
        {"lat": str(10 + i), "lon": "78.0", "display_name": f"Place {i}, India"} for i in range(9)
    ]
    service, _, _ = make_service(lambda request: httpx.Response(200, json=payload))

    _, matches = service.search("Many places")

    assert len(matches) == 5


def test_empty_result_list_is_returned_as_empty() -> None:
    service, _, _ = make_service(lambda request: httpx.Response(200, json=[]))

    _, matches = service.search("zzzz nowhere")

    assert matches == []


# ---------- Upstream failures ----------


def test_timeout_maps_to_504() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    service, _, _ = make_service(handler)

    with pytest.raises(LocationServiceError) as exc:
        service.search("Gachibowli")
    assert exc.value.status_code == 504


def test_connection_error_maps_to_502_without_leaking_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret internal host details", request=request)

    service, _, _ = make_service(handler)

    with pytest.raises(LocationServiceError) as exc:
        service.search("Gachibowli")
    assert exc.value.status_code == 502
    assert "secret" not in exc.value.message


def test_rate_limit_response_maps_to_503() -> None:
    service, _, _ = make_service(lambda request: httpx.Response(429, text="Too many"))

    with pytest.raises(LocationServiceError) as exc:
        service.search("Gachibowli")
    assert exc.value.status_code == 503


def test_server_error_maps_to_502() -> None:
    service, _, _ = make_service(lambda request: httpx.Response(500, text="boom"))

    with pytest.raises(LocationServiceError) as exc:
        service.search("Gachibowli")
    assert exc.value.status_code == 502


def test_non_json_body_maps_to_502() -> None:
    service, _, _ = make_service(lambda request: httpx.Response(200, text="<html>oops</html>"))

    with pytest.raises(LocationServiceError) as exc:
        service.search("Gachibowli")
    assert exc.value.status_code == 502


def test_unexpected_json_shape_maps_to_502() -> None:
    service, _, _ = make_service(lambda request: httpx.Response(200, json={"error": "nope"}))

    with pytest.raises(LocationServiceError) as exc:
        service.search("Gachibowli")
    assert exc.value.status_code == 502


def test_failed_upstream_call_is_not_cached() -> None:
    responses = iter([httpx.Response(500), httpx.Response(200, json=SAMPLE_ITEMS)])
    service, _, requests = make_service(lambda request: next(responses))

    with pytest.raises(LocationServiceError):
        service.search("Gachibowli")
    _, matches = service.search("Gachibowli")

    assert len(matches) == 2
    assert len(requests) == 2


# ---------- Cache and rate limiting ----------


def test_repeated_query_is_served_from_cache() -> None:
    service, _, requests = make_service(ok_handler)

    service.search("Gachibowli")
    service.search("  gachibowli ")

    assert len(requests) == 1


def test_cache_entry_expires_after_ttl() -> None:
    service, clock, requests = make_service(ok_handler, settings=make_settings(location_cache_ttl_seconds=60))

    service.search("Gachibowli")
    clock.now += 61
    service.search("Gachibowli")

    assert len(requests) == 2


def test_cache_evicts_least_recently_used_entry() -> None:
    service, clock, requests = make_service(ok_handler)  # max entries = 3

    service.search("alpha place")
    clock.now += 2
    service.search("bravo place")
    clock.now += 2
    service.search("charlie place")
    clock.now += 2
    service.search("alpha place")  # refresh "alpha"
    clock.now += 2
    service.search("delta place")  # evicts "bravo", the least recently used

    before = len(requests)
    service.search("alpha place")
    service.search("bravo place")

    assert len(requests) == before + 1  # alpha still cached, bravo re-fetched


def test_requests_are_spaced_by_minimum_interval() -> None:
    service, clock, requests = make_service(ok_handler)

    service.search("first place")
    service.search("second place")

    assert len(requests) == 2
    assert clock.slept == [pytest.approx(1.0)]


def test_no_wait_when_interval_has_already_passed() -> None:
    service, clock, _ = make_service(ok_handler)

    service.search("first place")
    clock.now += 5
    service.search("second place")

    assert clock.slept == []


# ---------- HTTP endpoint ----------


@pytest.fixture
def api_client(tmp_path) -> TestClient:
    settings = make_settings(database_path=tmp_path / "location_test.db")
    app = create_app(settings)
    app.state.location_service = LocationSearchService(
        settings,
        transport=httpx.MockTransport(ok_handler),
        clock=FakeClock(),
        sleep=lambda seconds: None,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_search_endpoint_returns_structured_json(api_client: TestClient) -> None:
    response = api_client.get("/api/location/search", params={"q": "Gachibowli, Hyderabad"})

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "Gachibowli, Hyderabad"
    assert body["count"] == 2
    first = body["results"][0]
    assert set(first) == {"name", "display_name", "latitude", "longitude", "place_type"}
    assert first["name"] == "Gachibowli"


def test_search_endpoint_rejects_empty_query(api_client: TestClient) -> None:
    response = api_client.get("/api/location/search", params={"q": "   "})

    assert response.status_code == 400
    assert response.json()["detail"] == "Enter a location to search."


def test_search_endpoint_rejects_missing_query(api_client: TestClient) -> None:
    response = api_client.get("/api/location/search")

    assert response.status_code == 400


def test_search_endpoint_hides_internal_errors(tmp_path) -> None:
    settings = make_settings(database_path=tmp_path / "location_test.db")
    app = create_app(settings)

    def failing(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("internal stack detail", request=request)

    app.state.location_service = LocationSearchService(
        settings,
        transport=httpx.MockTransport(failing),
        clock=FakeClock(),
        sleep=lambda seconds: None,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/location/search", params={"q": "Gachibowli"})

    assert response.status_code == 502
    assert "internal stack detail" not in response.text


def test_search_endpoint_is_documented_in_openapi(api_client: TestClient) -> None:
    schema = api_client.get("/openapi.json").json()

    assert "/api/location/search" in schema["paths"]
    assert json.dumps(schema).count("LocationSearchResponse") >= 1


def test_stage1_endpoints_still_work(api_client: TestClient) -> None:
    assert api_client.get("/").json() == {"application": "RoadGuard AI", "status": "running"}
    assert api_client.get("/api/health").json() == {"status": "healthy", "database": "connected"}
