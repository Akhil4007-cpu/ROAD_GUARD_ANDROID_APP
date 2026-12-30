"""
Stage 4 tests: road geometry analysis.

Covers the geometry primitives, bend detection (including jitter rejection),
junction matching, advisory rules and the analysis endpoint with a mocked
Overpass service. No external service is contacted.
"""

from __future__ import annotations

import math
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.geometry_service import (
    GeometryThresholds,
    RoadTag,
    analyse_route,
    bearing_deg,
    detect_bends,
    detect_junctions,
    haversine_m,
    turning_angle_deg,
)
from app.services.road_data_service import RoadDataService, bounding_box, build_query, _parse_elements

THRESH = GeometryThresholds()
# Near Gachibowli, Hyderabad. 0.0001 deg latitude ~ 11 m.
LAT0, LON0 = 17.44, 78.35


def offset(lat: float, lon: float, north_m: float, east_m: float) -> tuple[float, float]:
    """Point displaced by metres north and east (flat-earth approximation, fine at this scale)."""
    dlat = north_m / 111_320.0
    dlon = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def straight_route(length_m: float = 600.0, step_m: float = 20.0) -> list[tuple[float, float]]:
    """A straight northbound route from the origin."""
    n = int(length_m // step_m)
    return [offset(LAT0, LON0, i * step_m, 0.0) for i in range(n + 1)]


def right_angle_route(leg_m: float = 300.0, step_m: float = 10.0) -> list[tuple[float, float]]:
    """North for leg_m, then east for leg_m: one 90-degree turn."""
    points = [offset(LAT0, LON0, i * step_m, 0.0) for i in range(int(leg_m // step_m) + 1)]
    corner_n = leg_m
    points += [offset(LAT0, LON0, corner_n, j * step_m) for j in range(1, int(leg_m // step_m) + 1)]
    return points


# ---------- Geometry primitives ----------


def test_haversine_known_distance() -> None:
    # One degree of latitude is about 111.2 km.
    assert haversine_m(0, 0, 1, 0) == pytest.approx(111_195, rel=1e-3)


def test_bearing_cardinal_directions() -> None:
    assert bearing_deg(LAT0, LON0, LAT0 + 0.001, LON0) == pytest.approx(0.0, abs=0.01)
    assert bearing_deg(LAT0, LON0, LAT0, LON0 + 0.001) == pytest.approx(90.0, abs=0.5)
    assert bearing_deg(LAT0, LON0, LAT0 - 0.001, LON0) == pytest.approx(180.0, abs=0.01)


@pytest.mark.parametrize("a, b, expected", [
    (0, 0, 0), (10, 350, 20), (350, 10, 20), (0, 180, 180), (90, 270, 180), (45, 100, 55),
])
def test_turning_angle_is_symmetric_and_wraps(a, b, expected) -> None:
    assert turning_angle_deg(a, b) == pytest.approx(expected)
    assert turning_angle_deg(b, a) == pytest.approx(expected)


# ---------- Bend detection ----------


def test_straight_route_has_no_bends() -> None:
    assert detect_bends(straight_route(), THRESH) == []


def test_right_angle_is_a_sharp_bend() -> None:
    features = detect_bends(right_angle_route(), THRESH)

    assert len(features) == 1
    bend = features[0]
    assert bend.feature_type == "sharp_bend"
    assert bend.advisory == "HIGH"
    assert bend.turning_angle_deg == pytest.approx(90, abs=5)
    assert "Sharp bend ahead" in bend.explanation


def test_gentle_bend_is_medium_not_high() -> None:
    """A 40-degree change of heading (not a reversal) is MEDIUM, not HIGH.

    The second leg is built from the corner point, so the only turn is the
    intended 40 degrees.
    """
    leg = 300.0
    step = 10.0
    points = [offset(LAT0, LON0, i * step, 0.0) for i in range(int(leg // step) + 1)]
    heading = math.radians(40)  # 40 degrees east of north
    for i in range(1, int(leg // step) + 1):
        d = i * step
        north = leg + d * math.cos(heading)
        east = d * math.sin(heading)
        points.append(offset(LAT0, LON0, north, east))
    features = detect_bends(points, THRESH)

    assert features, "expected a medium bend"
    assert all(f.advisory == "MEDIUM" for f in features)
    assert all(f.feature_type == "bend" for f in features)


def test_gps_jitter_is_not_reported_as_a_bend() -> None:
    """Sub-metre zig-zag noise along a straight road must not produce bends."""
    points = []
    for i in range(0, 60):
        jitter_e = 0.8 if i % 2 == 0 else -0.8  # ~0.8 m lateral wobble
        points.append(offset(LAT0, LON0, i * 10, jitter_e))
    assert detect_bends(points, THRESH) == []


def test_short_route_returns_no_bends() -> None:
    assert detect_bends([(LAT0, LON0), (LAT0 + 0.0001, LON0)], THRESH) == []


def test_bend_threshold_is_configurable() -> None:
    """A 90-degree corner is MEDIUM when the sharp threshold is raised above it."""
    strict = GeometryThresholds(sharp_bend_deg=120.0, bend_deg=80.0)
    features = detect_bends(right_angle_route(), strict)
    assert [f.advisory for f in features] == ["MEDIUM"]
    # Raising the MEDIUM threshold above the corner removes it entirely.
    none = GeometryThresholds(sharp_bend_deg=170.0, bend_deg=120.0)
    assert detect_bends(right_angle_route(), none) == []


# ---------- Junctions and roundabouts ----------


def test_junction_near_route_is_reported() -> None:
    route = straight_route()
    lat, lon = offset(LAT0, LON0, 200, 5)  # 5 m from the route
    tags = [RoadTag(kind="node", osm_id=1, lat=lat, lon=lon, junction=None, highway="crossing")]
    assert detect_junctions(route, tags, THRESH) == []  # plain node: not a junction

    tags = [RoadTag(kind="node", osm_id=2, lat=lat, lon=lon, junction="yes")]
    features = detect_junctions(route, tags, THRESH)
    assert len(features) == 1
    assert features[0].feature_type == "intersection"
    assert features[0].advisory == "MEDIUM"
    assert "Intersection ahead" in features[0].explanation


def test_roundabout_is_reported_with_its_own_text() -> None:
    route = straight_route()
    lat, lon = offset(LAT0, LON0, 100, 0)
    tags = [RoadTag(kind="way", osm_id=3, lat=lat, lon=lon, junction="roundabout", highway="primary")]
    features = detect_junctions(route, tags, THRESH)

    assert features[0].feature_type == "roundabout"
    assert "Roundabout ahead" in features[0].explanation
    assert features[0].road_class == "primary"


def test_junction_far_from_route_is_ignored() -> None:
    route = straight_route()
    lat, lon = offset(LAT0, LON0, 100, 500)  # 500 m away
    tags = [RoadTag(kind="node", osm_id=4, lat=lat, lon=lon, junction="yes")]
    assert detect_junctions(route, tags, THRESH) == []


def test_duplicate_junction_nodes_are_reported_once() -> None:
    route = straight_route()
    lat, lon = offset(LAT0, LON0, 100, 0)
    tags = [
        RoadTag(kind="node", osm_id=5, lat=lat, lon=lon, junction="yes"),
        RoadTag(kind="way", osm_id=6, lat=lat, lon=lon, junction="yes"),
    ]
    assert len(detect_junctions(route, tags, THRESH)) == 1


# ---------- Orchestration and advisory status ----------


def test_missing_road_data_is_partial_not_low_risk() -> None:
    result = analyse_route(straight_route(), None, THRESH, road_data_available=False)

    assert result.status == "partial"
    assert any("unavailable" in note for note in result.notes)


def test_complete_road_data_with_no_features_reports_ok() -> None:
    result = analyse_route(straight_route(), [], THRESH, road_data_available=True)

    assert result.status == "ok"
    assert result.features == []
    assert any("No junction or roundabout data" in note for note in result.notes)


def test_route_length_is_computed() -> None:
    result = analyse_route(straight_route(600), [], THRESH, road_data_available=True)
    assert result.route_length_m == pytest.approx(600, rel=0.01)


def test_feature_list_is_capped() -> None:
    capped = GeometryThresholds(max_features=1)
    route = straight_route()
    tags = [
        RoadTag(kind="node", osm_id=i, lat=offset(LAT0, LON0, 50 * i, 0)[0],
                lon=offset(LAT0, LON0, 50 * i, 0)[1], junction="yes")
        for i in range(1, 4)
    ]
    result = analyse_route(route, tags, capped, road_data_available=True)
    assert len(result.features) == 1
    assert any("Showing the first 1" in note for note in result.notes)


# ---------- Overpass query and parsing ----------


def test_bounding_box_is_padded_around_route() -> None:
    box = bounding_box([(17.0, 78.0), (17.1, 78.2)])
    assert box.south < 17.0 and box.north > 17.1
    assert box.west < 78.0 and box.east > 78.2


def test_oversized_route_is_refused() -> None:
    with pytest.raises(ValueError):
        bounding_box([(10.0, 70.0), (12.0, 75.0)])


def test_query_contains_only_junction_filters() -> None:
    query = build_query(bounding_box([(17.0, 78.0), (17.1, 78.1)]))
    assert '["junction"]' in query
    assert '["junction"="roundabout"]' in query
    assert "out tags center" in query
    assert "highway" not in query.split("out")[0]  # no whole-network highway query


def test_parse_elements_skips_unusable_entries() -> None:
    payload = {
        "elements": [
            {"type": "node", "id": 1, "lat": 17.1, "lon": 78.1, "tags": {"junction": "yes"}},
            {"type": "way", "id": 2, "center": {"lat": 17.2, "lon": 78.2}, "tags": {"junction": "roundabout", "name": " Circle "}},
            {"type": "node", "id": 3, "lat": "bad", "lon": 78.1},
            {"type": "relation", "id": 4},
            "garbage",
        ]
    }
    tags = _parse_elements(payload)

    assert [t.osm_id for t in tags] == [1, 2]
    assert tags[1].name == "Circle"
    assert tags[1].junction == "roundabout"


def test_road_data_service_degrades_on_failure(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, app_env="testing", database_path=tmp_path / "x.db",
                        overpass_url="https://overpass.test/api/interpreter", log_level="WARNING")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="busy")

    service = RoadDataService(settings, transport=httpx.MockTransport(handler))
    from app.services.road_data_service import RoadDataError
    with pytest.raises(RoadDataError):
        service.tags_for_route([(17.0, 78.0), (17.01, 78.01)])


# ---------- Analysis endpoint ----------


class _StubRoadData:
    source = "OpenStreetMap via Overpass (test)"

    def __init__(self, tags=None, fail=False):
        self._tags = tags or []
        self._fail = fail

    def tags_for_route(self, points):
        from app.services.road_data_service import RoadDataError
        if self._fail:
            raise RoadDataError("down")
        return self._tags

    def close(self):
        pass


def _client(tmp_path: Path, stub) -> TestClient:
    settings = Settings(_env_file=None, app_env="testing", database_path=tmp_path / "a.db", log_level="WARNING")
    app = create_app(settings)
    app.state.road_data_service = stub
    return TestClient(app, raise_server_exceptions=False)


def _payload(points):
    return {"route": [{"latitude": la, "longitude": lo} for la, lo in points]}


def test_analysis_endpoint_reports_sharp_bend(tmp_path: Path) -> None:
    with _client(tmp_path, _StubRoadData()) as client:
        response = client.post("/api/road-analysis/analyze", json=_payload(right_angle_route()))

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["overall_advisory"] == "HIGH"
    assert body["features"][0]["feature_type"] == "sharp_bend"
    assert body["data_source"].startswith("OpenStreetMap")
    assert "not a crash-risk prediction" in body["disclaimer"]


def test_analysis_endpoint_degrades_to_unknown_when_road_data_fails(tmp_path: Path) -> None:
    with _client(tmp_path, _StubRoadData(fail=True)) as client:
        response = client.post("/api/road-analysis/analyze", json=_payload(right_angle_route()))

    body = response.json()
    assert body["status"] == "partial"
    assert body["overall_advisory"] == "UNKNOWN"


def test_analysis_endpoint_rejects_short_route(tmp_path: Path) -> None:
    with _client(tmp_path, _StubRoadData()) as client:
        response = client.post("/api/road-analysis/analyze", json=_payload([(17.0, 78.0)]))
    assert response.status_code == 422


def test_analysis_endpoint_rejects_oversized_route(tmp_path: Path) -> None:
    # 2001 points: one more than MAX_ROUTE_POINTS.
    too_many = [offset(LAT0, LON0, i * 0.5, 0.0) for i in range(2001)]
    assert len(too_many) > 2000
    with _client(tmp_path, _StubRoadData()) as client:
        response = client.post("/api/road-analysis/analyze", json=_payload(too_many))
    assert response.status_code == 422


def test_analysis_endpoint_rejects_invalid_coordinates(tmp_path: Path) -> None:
    with _client(tmp_path, _StubRoadData()) as client:
        response = client.post(
            "/api/road-analysis/analyze",
            json={"route": [{"latitude": 99, "longitude": 0}, {"latitude": 1, "longitude": 1}]},
        )
    assert response.status_code == 422
