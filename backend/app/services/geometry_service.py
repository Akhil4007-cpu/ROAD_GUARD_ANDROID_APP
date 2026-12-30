"""
Road geometry analysis for a driving route.

This module is an advisory aid, not a crash-risk model. It works only on the
route geometry and on OpenStreetMap tags returned by the road-data service:

- Bends: turning angles measured along the route polyline. A bend must exceed
  a configurable angle and be measured over a minimum distance, so small GPS
  or map-coordinate jitter is not reported.
- Junctions and roundabouts: OSM nodes tagged as junctions or on a roundabout
  that lie close to the route.
- Road classification: OSM ``highway`` values are reported as context only and
  never used to label a road as dangerous.

Advisory categories (HIGH / MEDIUM / LOW / UNKNOWN) and their rules are
documented in README.md and set in ``GeometryThresholds``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

Advisory = Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"]
FeatureType = Literal["sharp_bend", "bend", "intersection", "roundabout"]

EARTH_RADIUS_M = 6_371_000.0


@dataclass(frozen=True, slots=True)
class GeometryThresholds:
    """Tunable rules. Defaults are documented in README.md.

    Attributes:
        sharp_bend_deg: Turning angle at or above which a bend is HIGH.
        bend_deg: Turning angle at or above which a bend is MEDIUM.
        min_bend_span_m: Each bend is measured over at least this many metres of
            route, so jitter over a few metres is ignored.
        junction_match_m: A junction counts as "on the route" within this distance.
        max_features: Upper bound on features returned, to keep the map readable.
    """

    sharp_bend_deg: float = 60.0
    bend_deg: float = 30.0
    min_bend_span_m: float = 25.0
    junction_match_m: float = 30.0
    max_features: int = 60


@dataclass(frozen=True, slots=True)
class RoadTag:
    """A road-related element from the data service."""

    kind: Literal["way", "node"]
    osm_id: int
    lat: float
    lon: float
    highway: str | None = None
    name: str | None = None
    junction: str | None = None


@dataclass(slots=True)
class GeometryFeature:
    """One finding on the route, ready to serialise."""

    feature_type: FeatureType
    advisory: Advisory
    latitude: float
    longitude: float
    explanation: str
    turning_angle_deg: float | None = None
    road_name: str | None = None
    road_class: str | None = None
    coordinates: list[tuple[float, float]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    status: Literal["ok", "no_road_data", "partial"]
    features: list[GeometryFeature]
    route_length_m: float
    notes: list[str]


# ---------- Geometry primitives ----------


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing from point 1 to point 2, in degrees clockwise from north (0 to 360)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    x = math.sin(dlambda) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def turning_angle_deg(bearing_in: float, bearing_out: float) -> float:
    """Absolute change of direction between two bearings, in degrees (0 to 180)."""
    diff = abs(bearing_out - bearing_in) % 360.0
    return 360.0 - diff if diff > 180.0 else diff


def _cumulative_distances(points: list[tuple[float, float]]) -> list[float]:
    """Distance along the polyline at each vertex (metres from the first point)."""
    distances = [0.0]
    for (lat1, lon1), (lat2, lon2) in zip(points, points[1:]):
        distances.append(distances[-1] + haversine_m(lat1, lon1, lat2, lon2))
    return distances


def _point_at(points: list[tuple[float, float]], cumulative: list[float], target: float) -> tuple[float, float]:
    """Interpolate the lat/lon at ``target`` metres along the polyline."""
    if target <= 0:
        return points[0]
    if target >= cumulative[-1]:
        return points[-1]
    # Binary search for the segment that contains target.
    lo, hi = 0, len(cumulative) - 1
    while lo < hi - 1:
        mid = (lo + hi) // 2
        if cumulative[mid] <= target:
            lo = mid
        else:
            hi = mid
    seg_len = cumulative[hi] - cumulative[lo]
    t = 0.0 if seg_len == 0 else (target - cumulative[lo]) / seg_len
    (lat1, lon1), (lat2, lon2) = points[lo], points[hi]
    return lat1 + (lat2 - lat1) * t, lon1 + (lon2 - lon1) * t


# ---------- Bend detection ----------


def detect_bends(
    points: list[tuple[float, float]],
    thresholds: GeometryThresholds,
) -> list[GeometryFeature]:
    """Find points where the route turns sharply.

    Turns are measured at the route's own vertices, because real corners sit
    on vertices, and coarse resampling would smear a sharp corner into two
    smaller turns. For each vertex, the incoming bearing is taken from a point
    at least ``min_bend_span_m`` behind it and the outgoing bearing from a point
    at least that far ahead. Requiring that span keeps jitter from a few metres
    of coordinate noise from being reported. Adjacent vertices over the
    threshold are merged into one bend, reported at its sharpest vertex.
    """
    if len(points) < 3:
        return []

    cumulative = _cumulative_distances(points)
    total = cumulative[-1]
    span = thresholds.min_bend_span_m
    if total < 2 * span:
        return []

    def behind(index: int) -> tuple[float, float] | None:
        """Last point at least ``span`` metres before ``index``, or None."""
        for j in range(index - 1, -1, -1):
            if cumulative[index] - cumulative[j] >= span:
                return points[j]
        return None

    def ahead(index: int) -> tuple[float, float] | None:
        """First point at least ``span`` metres after ``index``, or None."""
        for j in range(index + 1, len(points)):
            if cumulative[j] - cumulative[index] >= span:
                return points[j]
        return None

    turns: list[tuple[float, int]] = []
    for i in range(1, len(points) - 1):
        before = behind(i)
        after = ahead(i)
        if before is None or after is None:
            continue
        (la0, lo0), (la1, lo1), (la2, lo2) = before, points[i], after
        turn = turning_angle_deg(bearing_deg(la0, lo0, la1, lo1), bearing_deg(la1, lo1, la2, lo2))
        turns.append((turn, i))

    features: list[GeometryFeature] = []
    group: list[tuple[float, int]] = []

    def flush() -> None:
        if not group:
            return
        peak_turn, peak_index = max(group, key=lambda item: item[0])
        if peak_turn >= thresholds.sharp_bend_deg:
            feature_type: FeatureType = "sharp_bend"
            advisory: Advisory = "HIGH"
            text = f"Sharp bend ahead ({peak_turn:.0f}° turn) – reduce speed and proceed carefully."
        elif peak_turn >= thresholds.bend_deg:
            feature_type = "bend"
            advisory = "MEDIUM"
            text = f"Bend ahead ({peak_turn:.0f}° turn) – keep to your lane and check your speed."
        else:
            return
        lat, lon = points[peak_index]
        features.append(
            GeometryFeature(
                feature_type=feature_type,
                advisory=advisory,
                latitude=lat,
                longitude=lon,
                explanation=text,
                turning_angle_deg=round(peak_turn, 1),
            )
        )

    for turn, index in turns:
        # Vertices within a few metres of each other belong to the same bend.
        if group and cumulative[index] - cumulative[group[-1][1]] > span:
            flush()
            group = []
        if turn >= thresholds.bend_deg:
            group.append((turn, index))
    flush()
    return features


# ---------- Junctions and roundabouts ----------


def _nearest_route_distance(
    lat: float,
    lon: float,
    points: list[tuple[float, float]],
) -> float:
    """Approximate distance from a point to the closest route vertex, in metres."""
    return min(haversine_m(lat, lon, plat, plon) for plat, plon in points)


def detect_junctions(
    points: list[tuple[float, float]],
    tags: list[RoadTag],
    thresholds: GeometryThresholds,
) -> list[GeometryFeature]:
    """Report junction and roundabout nodes within ``junction_match_m`` of the route.

    Uses OSM tags only. A node tagged ``junction=roundabout`` (or a way with that
    tag, reduced to its node) is a roundabout. A node tagged with any other
    ``junction`` value, or a way that is a roundabout, is reported as a junction.
    """
    if not points:
        return []
    features: list[GeometryFeature] = []
    seen: set[tuple[float, float]] = set()

    for tag in tags:
        # Only elements carrying a junction tag are considered. A plain road node
        # is not an intersection by itself.
        if tag.junction is None:
            continue
        is_roundabout = tag.junction == "roundabout"

        key = (round(tag.lat, 5), round(tag.lon, 5))
        if key in seen:
            continue
        if _nearest_route_distance(tag.lat, tag.lon, points) > thresholds.junction_match_m:
            continue
        seen.add(key)

        if is_roundabout:
            features.append(
                GeometryFeature(
                    feature_type="roundabout",
                    advisory="MEDIUM",
                    latitude=tag.lat,
                    longitude=tag.lon,
                    explanation="Roundabout ahead – approach carefully and give way to traffic already in it.",
                    road_name=tag.name,
                    road_class=tag.highway,
                )
            )
        else:
            features.append(
                GeometryFeature(
                    feature_type="intersection",
                    advisory="MEDIUM",
                    latitude=tag.lat,
                    longitude=tag.lon,
                    explanation="Intersection ahead – watch for crossing traffic.",
                    road_name=tag.name,
                    road_class=tag.highway,
                )
            )
    return features


# ---------- Orchestration ----------


def analyse_route(
    points: list[tuple[float, float]],
    tags: list[RoadTag] | None,
    thresholds: GeometryThresholds,
    *,
    road_data_available: bool,
) -> AnalysisResult:
    """Combine bend and junction findings for one route.

    Args:
        points: Route polyline as (latitude, longitude) pairs.
        tags: Road tags near the route, or None if the data service failed.
        road_data_available: False when the road-data request failed. Junction
            findings are then unavailable and the status is reported as partial.
    """
    notes: list[str] = []
    route_length = _cumulative_distances(points)[-1] if len(points) > 1 else 0.0

    if len(points) < 2:
        return AnalysisResult("no_road_data", [], 0.0, ["The route has too few points to analyse."])

    bends = detect_bends(points, thresholds)
    if tags is None or not road_data_available:
        notes.append("Road information for junctions and roundabouts is unavailable right now.")
        status: Literal["ok", "no_road_data", "partial"] = "partial"
        junctions: list[GeometryFeature] = []
    else:
        junctions = detect_junctions(points, tags, thresholds)
        status = "ok"
        if not tags:
            notes.append("No junction or roundabout data was found along this route.")

    features = sorted(bends + junctions, key=lambda f: _route_order_key(points, f))
    if len(features) > thresholds.max_features:
        notes.append(f"Showing the first {thresholds.max_features} of {len(features)} features.")
        features = features[: thresholds.max_features]

    if not features and status == "ok":
        notes.append("No significant bends or junctions were identified on this route.")

    return AnalysisResult(status, features, route_length, notes)


def _route_order_key(points: list[tuple[float, float]], feature: GeometryFeature) -> float:
    """Approximate position of a feature along the route, used to sort findings."""
    best_index = min(
        range(len(points)),
        key=lambda i: haversine_m(feature.latitude, feature.longitude, points[i][0], points[i][1]),
    )
    cumulative = _cumulative_distances(points)
    return cumulative[best_index]
