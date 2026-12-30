"""
Live traffic (TomTom) tests.

All HTTP goes through a mock transport. These tests check parsing, congestion
rules, caching, failure handling and, most importantly, that the API key never
appears in responses or logs.
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.traffic_service import (
    TrafficService,
    _congestion,
    sample_points,
)

TEST_KEY = "TEST-KEY-do-not-leak-123"
ROUTE = [(17.4401, 78.3489), (17.4450, 78.3550), (17.4500, 78.3700)]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make_settings(tmp_path: Path, key: str | None = TEST_KEY, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "app_env": "testing",
        "database_path": tmp_path / "traffic.db",
        "log_level": "WARNING",
        "tomtom_api_key": key,
        "traffic_sample_count": 3,
        "traffic_cache_ttl_seconds": 120,
        "traffic_cache_max_entries": 4,
    }
    values.update(overrides)
    return Settings(**values)


def flow_payload(current: float, free: float, closed: bool = False) -> dict:
    return {
        "flowSegmentData": {
            "currentSpeed": current,
            "freeFlowSpeed": free,
            "confidence": 0.9,
            "roadClosure": closed,
        }
    }


INCIDENT_PAYLOAD = {
    "incidents": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [78.36, 17.447]},
            "properties": {
                "id": "inc-1",
                "iconCategory": 6,
                "magnitudeOfDelay": 3,
                "events": [{"description": "Traffic jam", "code": 1, "iconCategory": 6}],
                "from": "Gachibowli Junction",
                "roadNumbers": ["NH44"],
                "delay": 240,
            },
        },
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": ["bad"]}, "properties": {}},
    ]
}


def handler_for(flow_current=30.0, flow_free=60.0, incidents=INCIDENT_PAYLOAD, fail_flow=False, status=200):
    def handler(request: httpx.Request) -> httpx.Response:
        if "flowSegmentData" in request.url.path:
            if fail_flow:
                return httpx.Response(500, text="boom")
            return httpx.Response(200, json=flow_payload(flow_current, flow_free))
        if "incidentDetails" in request.url.path:
            return httpx.Response(status, json=incidents if status == 200 else {"error": "x"})
        return httpx.Response(404)
    return handler


def make_service(tmp_path: Path, handler, key: str | None = TEST_KEY, clock=None):
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    settings = make_settings(tmp_path, key=key)
    service = TrafficService(settings, transport=httpx.MockTransport(wrapped), clock=clock or FakeClock())
    return service, requests


# ---------- Configuration ----------


def test_without_key_no_request_is_made(tmp_path: Path) -> None:
    service, requests = make_service(tmp_path, handler_for(), key=None)

    report = service.report(ROUTE)

    assert report.status == "not_configured"
    assert requests == []
    assert "TOMTOM_API_KEY" in report.notes[0]


def test_blank_key_is_treated_as_not_configured(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, app_env="testing", database_path=tmp_path / "x.db",
                        log_level="WARNING", tomtom_api_key="   ")
    assert settings.tomtom_api_key is None


def test_base_url_must_be_https(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, database_path=tmp_path / "x.db", tomtom_base_url="http://insecure.test")


# ---------- Parsing and rules ----------


def test_flow_is_sampled_and_classified(tmp_path: Path) -> None:
    service, requests = make_service(tmp_path, handler_for(flow_current=30, flow_free=60))

    report = service.report(ROUTE)

    flow_calls = [r for r in requests if "flowSegmentData" in r.url.path]
    assert len(flow_calls) == 3  # traffic_sample_count
    assert flow_calls[0].url.params["point"] == "17.440100,78.348900"
    assert report.flow[0].congestion == "slow"  # 30 / 60 = 0.5, which is the slow boundary (>= 0.5)
    assert report.status == "ok"


def test_incidents_are_parsed_and_bad_items_skipped(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path, handler_for())

    report = service.report(ROUTE)

    assert len(report.incidents) == 1
    incident = report.incidents[0]
    assert incident.category == "Jam"
    assert incident.description == "Traffic jam"
    assert incident.delay_seconds == 240
    assert incident.road_name == "Gachibowli Junction"
    # GeoJSON [lon, lat] is converted to (lat, lon).
    assert (incident.latitude, incident.longitude) == (17.447, 78.36)


def test_incident_request_uses_bbox_and_documented_parameters(tmp_path: Path) -> None:
    service, requests = make_service(tmp_path, handler_for())

    service.report(ROUTE)

    incident_call = next(r for r in requests if "incidentDetails" in r.url.path)
    assert incident_call.url.params["timeValidityFilter"] == "present"
    west, south, east, north = map(float, incident_call.url.params["bbox"].split(","))
    # The padded box must contain every route point.
    assert south < min(lat for lat, _ in ROUTE) and north > max(lat for lat, _ in ROUTE)
    assert west < min(lon for _, lon in ROUTE) and east > max(lon for _, lon in ROUTE)


@pytest.mark.parametrize("current, free, closed, expected", [
    (60, 60, False, "free"),
    (50, 60, False, "free"),      # ratio 0.83
    (40, 60, False, "slow"),      # 0.67
    (20, 60, False, "congested"), # 0.33
    (60, 60, True, "blocked"),
    (None, 60, False, "unknown"),
    (30, 0, False, "unknown"),
])
def test_congestion_rules(current, free, closed, expected) -> None:
    assert _congestion(current, free, closed) == expected


def test_sample_points_keep_endpoints() -> None:
    points = [(float(i), 0.0) for i in range(100)]
    sampled = sample_points(points, 5)
    assert sampled[0] == points[0] and sampled[-1] == points[-1]
    assert len(sampled) == 5


def test_short_route_is_rejected_by_service(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path, handler_for())
    from app.services.traffic_service import TrafficError
    with pytest.raises(TrafficError) as exc:
        service.report([(17.0, 78.0)])
    assert exc.value.status_code == 422


# ---------- Failures ----------


def test_partial_flow_failure_still_returns_incidents(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "flowSegmentData" in request.url.path:
            return httpx.Response(500)
        return httpx.Response(200, json=INCIDENT_PAYLOAD)

    service, _ = make_service(tmp_path, handler)
    report = service.report(ROUTE)

    assert report.flow == []
    assert len(report.incidents) == 1
    assert any("Speed data" in n for n in report.notes)


def test_both_services_failing_is_unavailable(tmp_path: Path) -> None:
    service, _ = make_service(tmp_path, lambda r: httpx.Response(500))
    report = service.report(ROUTE)
    assert report.status == "unavailable"


def test_rejected_key_gives_clear_message_without_key(tmp_path: Path) -> None:
    from app.services.traffic_service import TrafficError

    service, _ = make_service(tmp_path, lambda r: httpx.Response(403))
    with pytest.raises(TrafficError) as exc:
        service._get("https://api.tomtom.test/x", {})
    assert exc.value.status_code == 502
    assert TEST_KEY not in exc.value.message
    assert "rejected" in exc.value.message


def test_timeout_is_reported_without_key(tmp_path: Path) -> None:
    from app.services.traffic_service import TrafficError

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timed out for {request.url}", request=request)

    service, _ = make_service(tmp_path, handler)
    with pytest.raises(TrafficError) as exc:
        service._get("https://api.tomtom.test/x", {})
    assert exc.value.status_code == 504
    assert TEST_KEY not in exc.value.message


# ---------- Caching ----------


def test_repeated_route_is_served_from_cache(tmp_path: Path) -> None:
    service, requests = make_service(tmp_path, handler_for())
    service.report(ROUTE)
    first_count = len(requests)
    service.report(ROUTE)
    assert len(requests) == first_count


def test_failed_result_is_not_cached(tmp_path: Path) -> None:
    service, requests = make_service(tmp_path, lambda r: httpx.Response(500))
    service.report(ROUTE)
    first_count = len(requests)
    service.report(ROUTE)
    assert len(requests) > first_count  # retried, not served from cache


# ---------- Key secrecy (the important part) ----------


def test_key_is_not_in_the_api_response(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.traffic_service = TrafficService(settings, transport=httpx.MockTransport(handler_for()))
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/traffic/route",
            json={"route": [{"latitude": 17.44, "longitude": 78.34}, {"latitude": 17.45, "longitude": 78.37}]},
        )
    assert response.status_code == 200
    assert TEST_KEY not in response.text
    assert "key" not in response.text.lower() or "key=" not in response.text


def test_key_is_not_in_logs_even_when_httpx_logs(tmp_path: Path, caplog) -> None:
    """httpx logs full URLs at INFO. The service silences that logger, so the key must not appear."""
    caplog.set_level(logging.DEBUG)
    service, _ = make_service(tmp_path, handler_for())
    service.report(ROUTE)
    assert TEST_KEY not in caplog.text


def test_key_is_not_in_error_logs_on_failure(tmp_path: Path, caplog) -> None:
    caplog.set_level(logging.DEBUG)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed for {request.url}", request=request)

    service, _ = make_service(tmp_path, handler)
    service.report(ROUTE)
    assert TEST_KEY not in caplog.text


def test_route_endpoint_rejects_oversized_route(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.traffic_service = TrafficService(settings, transport=httpx.MockTransport(handler_for()))
    too_many = [{"latitude": 17.0 + i * 1e-5, "longitude": 78.0} for i in range(2001)]
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/traffic/route", json={"route": too_many})
    assert response.status_code == 422


def test_endpoint_reports_not_configured_without_key(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, key=None)
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/traffic/route",
            json={"route": [{"latitude": 17.44, "longitude": 78.34}, {"latitude": 17.45, "longitude": 78.37}]},
        )
    body = response.json()
    assert body["status"] == "not_configured"
    assert body["flow"] == [] and body["incidents"] == []
