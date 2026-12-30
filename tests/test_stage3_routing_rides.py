"""
Stage 3 tests: OSRM route parsing and caching, and ride-session lifecycle.

Uses a mock HTTP transport and an in-memory database file in tmp_path.
Nothing contacts the public OSRM server.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.routing_service import Coordinate, RouteServiceError, RoutingService

OSRM_OK = {
    "code": "Ok",
    "routes": [
        {
            "distance": 5230.4,
            "duration": 612.7,
            "geometry": {
                "type": "LineString",
                "coordinates": [[78.3489, 17.4401], [78.3550, 17.4450], [78.3700, 17.4500]],
            },
        }
    ],
}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "app_env": "testing",
        "database_path": tmp_path / "stage3.db",
        "cors_origins": "http://localhost:5500",
        "log_level": "WARNING",
        "osrm_base_url": "https://osrm.test",
        "nominatim_user_agent": "RoadGuardAI-test/0.0",
        "route_cache_ttl_seconds": 300,
        "route_cache_max_entries": 3,
    }
    values.update(overrides)
    return Settings(**values)


def routing(settings: Settings, handler, clock: FakeClock | None = None) -> tuple[RoutingService, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    service = RoutingService(settings, transport=httpx.MockTransport(wrapped), clock=clock or FakeClock())
    return service, requests


A = Coordinate(latitude=17.4401, longitude=78.3489)
B = Coordinate(latitude=17.4500, longitude=78.3700)


# ---------- OSRM client ----------


def test_osrm_request_uses_longitude_latitude_order(tmp_path: Path) -> None:
    service, requests = routing(make_settings(tmp_path), lambda r: httpx.Response(200, json=OSRM_OK))

    service.route(A, B)

    path = requests[0].url.path
    assert path == "/route/v1/driving/78.348900,17.440100;78.370000,17.450000"
    assert requests[0].url.params["geometries"] == "geojson"
    assert requests[0].url.params["overview"] == "full"


def test_osrm_response_is_parsed(tmp_path: Path) -> None:
    service, _ = routing(make_settings(tmp_path), lambda r: httpx.Response(200, json=OSRM_OK))

    route = service.route(A, B)

    assert route.distance_m == pytest.approx(5230.4)
    assert route.duration_s == pytest.approx(612.7)
    assert route.geometry[0] == (78.3489, 17.4401)
    assert len(route.geometry) == 3


def test_identical_points_are_rejected_without_calling_osrm(tmp_path: Path) -> None:
    service, requests = routing(make_settings(tmp_path), lambda r: httpx.Response(200, json=OSRM_OK))

    with pytest.raises(RouteServiceError) as exc:
        service.route(A, A)

    assert exc.value.status_code == 400
    assert requests == []


def test_no_route_maps_to_404(tmp_path: Path) -> None:
    service, _ = routing(make_settings(tmp_path), lambda r: httpx.Response(200, json={"code": "NoRoute"}))

    with pytest.raises(RouteServiceError) as exc:
        service.route(A, B)
    assert exc.value.status_code == 404


def test_timeout_maps_to_504(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    service, _ = routing(make_settings(tmp_path), handler)
    with pytest.raises(RouteServiceError) as exc:
        service.route(A, B)
    assert exc.value.status_code == 504


def test_upstream_error_maps_to_502_without_details(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("internal host detail", request=request)

    service, _ = routing(make_settings(tmp_path), handler)
    with pytest.raises(RouteServiceError) as exc:
        service.route(A, B)
    assert exc.value.status_code == 502
    assert "internal" not in exc.value.message


@pytest.mark.parametrize("payload", [
    {"code": "Ok", "routes": []},
    {"code": "Ok", "routes": [{"distance": "x", "duration": 1, "geometry": {"coordinates": []}}]},
    {"code": "InvalidInput"},
    ["not", "a", "dict"],
])
def test_malformed_osrm_payloads_map_to_502(tmp_path: Path, payload) -> None:
    service, _ = routing(make_settings(tmp_path), lambda r: httpx.Response(200, json=payload))
    with pytest.raises(RouteServiceError) as exc:
        service.route(A, B)
    assert exc.value.status_code in (502, 404)


def test_route_is_cached_for_identical_points(tmp_path: Path) -> None:
    service, requests = routing(make_settings(tmp_path), lambda r: httpx.Response(200, json=OSRM_OK))

    service.route(A, B)
    service.route(A, B)

    assert len(requests) == 1


def test_route_cache_expires(tmp_path: Path) -> None:
    clock = FakeClock()
    service, requests = routing(
        make_settings(tmp_path, route_cache_ttl_seconds=60),
        lambda r: httpx.Response(200, json=OSRM_OK),
        clock,
    )
    service.route(A, B)
    clock.now = 61
    service.route(A, B)
    assert len(requests) == 2


# ---------- Route endpoint ----------


@pytest.fixture
def client(tmp_path: Path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.routing_service = RoutingService(
        settings, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=OSRM_OK))
    )
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_route_endpoint_returns_geometry_and_source(client: TestClient) -> None:
    response = client.post(
        "/api/route/calculate",
        json={"origin": {"latitude": 17.4401, "longitude": 78.3489},
              "destination": {"latitude": 17.45, "longitude": 78.37}},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["distance_m"] == pytest.approx(5230.4)
    assert body["duration_s"] == pytest.approx(612.7)
    assert body["geometry"][0] == [78.3489, 17.4401]
    assert body["source"].startswith("OSRM (")


@pytest.mark.parametrize("bad", [
    {"origin": {"latitude": 95, "longitude": 0}, "destination": {"latitude": 1, "longitude": 1}},
    {"origin": {"latitude": 1, "longitude": 200}, "destination": {"latitude": 1, "longitude": 1}},
    {"origin": {"latitude": 1}, "destination": {"latitude": 1, "longitude": 1}},
])
def test_route_endpoint_rejects_invalid_coordinates(client: TestClient, bad) -> None:
    assert client.post("/api/route/calculate", json=bad).status_code == 422


# ---------- Ride sessions ----------


def test_start_ride_creates_active_session(client: TestClient) -> None:
    response = client.post("/api/rides/start")
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "active"
    assert body["start_time"] is not None
    assert body["end_time"] is None
    assert body["session_identifier"].startswith("ride-")


def test_second_start_is_rejected_while_active(client: TestClient) -> None:
    client.post("/api/rides/start")
    response = client.post("/api/rides/start")
    assert response.status_code == 409


def test_active_endpoint_reports_current_ride(client: TestClient) -> None:
    assert client.get("/api/rides/active").json() is None
    started = client.post("/api/rides/start").json()
    active = client.get("/api/rides/active").json()
    assert active["id"] == started["id"]


def test_end_ride_completes_session(client: TestClient) -> None:
    started = client.post("/api/rides/start").json()
    response = client.post(f"/api/rides/{started['id']}/end")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "completed"
    assert body["end_time"] is not None
    assert client.get("/api/rides/active").json() is None


def test_cancel_ride_marks_session_cancelled(client: TestClient) -> None:
    started = client.post("/api/rides/start").json()
    body = client.post(f"/api/rides/{started['id']}/cancel").json()
    assert body["status"] == "cancelled"
    assert body["end_time"] is not None


def test_ending_an_ended_ride_is_rejected(client: TestClient) -> None:
    started = client.post("/api/rides/start").json()
    client.post(f"/api/rides/{started['id']}/end")
    assert client.post(f"/api/rides/{started['id']}/end").status_code == 409
    assert client.post(f"/api/rides/{started['id']}/cancel").status_code == 409


def test_ending_unknown_ride_returns_404(client: TestClient) -> None:
    assert client.post("/api/rides/9999/end").status_code == 404


def test_ride_id_must_be_positive(client: TestClient) -> None:
    assert client.post("/api/rides/0/end").status_code == 422


def test_new_ride_can_start_after_previous_ends(client: TestClient) -> None:
    first = client.post("/api/rides/start").json()
    client.post(f"/api/rides/{first['id']}/end")
    second = client.post("/api/rides/start")
    assert second.status_code == 201


def test_database_rejects_second_active_ride_directly(tmp_path: Path) -> None:
    """The partial unique index blocks a second active row even if the service check is bypassed."""
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy import text
    from app.database.connection import create_db_engine, create_session_factory, init_database

    engine = create_db_engine(tmp_path / "index.db")
    init_database(engine)
    try:
        with create_session_factory(engine)() as session:
            session.execute(text(
                "INSERT INTO ride_sessions (session_identifier, status, start_time) "
                "VALUES ('r1', 'active', '2026-01-01 00:00:00')"
            ))
            session.commit()
            with pytest.raises(IntegrityError):
                session.execute(text(
                    "INSERT INTO ride_sessions (session_identifier, status, start_time) "
                    "VALUES ('r2', 'active', '2026-01-01 00:01:00')"
                ))
                session.commit()
            session.rollback()
    finally:
        engine.dispose()
