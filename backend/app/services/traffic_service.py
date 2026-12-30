"""
Live traffic from the TomTom Traffic APIs (optional).

Two read-only calls are made, both from the backend so the API key never reaches
the browser:

- Flow Segment Data (v4): current speed, free-flow speed and congestion at sample
  points along the route.
- Traffic Incidents (v5, Orbis): incidents such as closures, jams and roadworks
  inside the route's bounding box.

Behaviour:
- If no key is configured the service reports ``not_configured`` and makes no call.
- Results are cached briefly, so repeated requests for the same route do not spend
  API quota.
- The key is never written to logs or returned to clients. httpx's request logger
  is silenced because it prints full URLs, query string included.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)
# httpx logs every request URL at INFO, which would write the key into the log.
logging.getLogger("httpx").setLevel(logging.WARNING)

Clock = Callable[[], float]
CongestionLevel = Literal["free", "slow", "congested", "blocked", "unknown"]

INCIDENT_BBOX_PADDING_DEG = 0.005
MAX_BBOX_DEGREES = 0.5


class TrafficError(Exception):
    """A traffic request failed. ``message`` is safe to show to users."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True, slots=True)
class FlowSample:
    latitude: float
    longitude: float
    current_speed_kmh: float | None
    free_flow_speed_kmh: float | None
    confidence: float | None
    congestion: CongestionLevel
    road_closed: bool


@dataclass(frozen=True, slots=True)
class TrafficIncident:
    incident_id: str
    category: str
    description: str
    magnitude: str
    delay_seconds: int | None
    road_name: str | None
    latitude: float
    longitude: float


@dataclass(slots=True)
class TrafficReport:
    status: Literal["ok", "not_configured", "unavailable"]
    flow: list[FlowSample] = field(default_factory=list)
    incidents: list[TrafficIncident] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    source: str = "TomTom Traffic APIs"


# Incident category codes from the TomTom v5 icon-category list.
_INCIDENT_CATEGORIES = {
    0: "Unknown", 1: "Accident", 2: "Fog", 3: "Dangerous conditions", 4: "Rain", 5: "Ice",
    6: "Jam", 7: "Lane closed", 8: "Road closed", 9: "Road works", 10: "Wind", 11: "Flooding",
    12: "Detour", 13: "Cluster", 14: "Broken-down vehicle",
}


def _congestion(current: float | None, free: float | None, closed: bool) -> CongestionLevel:
    """Classify congestion from the speed ratio. Documented in README: Traffic rules."""
    if closed:
        return "blocked"
    if current is None or free is None or free <= 0:
        return "unknown"
    ratio = current / free
    if ratio >= 0.8:
        return "free"
    if ratio >= 0.5:
        return "slow"
    return "congested"


def sample_points(points: list[tuple[float, float]], count: int) -> list[tuple[float, float]]:
    """Evenly spaced points along a route, always including the first and last point."""
    if count <= 0 or not points:
        return []
    if len(points) <= count:
        return list(points)
    step = (len(points) - 1) / (count - 1) if count > 1 else 0
    return [points[round(i * step)] for i in range(count)]


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _scrub(text: str, key: str | None) -> str:
    """Remove the API key from any text before it is logged."""
    return text.replace(key, "[redacted]") if key else text


class TrafficService:
    """Fetches flow and incident data from TomTom, with caching and timeouts."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._key = settings.tomtom_api_key.get_secret_value() if settings.tomtom_api_key else None
        self._base = settings.tomtom_base_url
        self._sample_count = settings.traffic_sample_count
        self._ttl = settings.traffic_cache_ttl_seconds
        self._max = settings.traffic_cache_max_entries
        self._clock = clock
        self._client = httpx.Client(
            timeout=settings.tomtom_timeout_seconds,
            transport=transport,
            headers={"User-Agent": settings.nominatim_user_agent, "Accept": "application/json"},
        )
        self._cache: OrderedDict[tuple, tuple[float, TrafficReport]] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._key)

    def close(self) -> None:
        self._client.close()

    def report(self, route: list[tuple[float, float]]) -> TrafficReport:
        """Traffic along a route, as lat/lon pairs in travel order."""
        if not self._key:
            return TrafficReport(
                status="not_configured",
                notes=["Live traffic is not configured. Set TOMTOM_API_KEY in backend/.env to enable it."],
            )
        if len(route) < 2:
            raise TrafficError(422, "A route with at least two points is needed for traffic.")

        key = tuple(
            (round(lat, 4), round(lon, 4))
            for lat, lon in sample_points(route, min(len(route), max(self._sample_count, 6)))
        )
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        flow, flow_failed = self._flow_for(route)
        incidents, incidents_failed, bbox_too_large = self._incidents_for(route)

        notes: list[str] = []
        if flow_failed:
            notes.append("Speed data could not be retrieved right now.")
        if incidents_failed:
            notes.append("Incident data could not be retrieved right now.")
        if bbox_too_large:
            notes.append("Route is too long for a single incident lookup; showing speed samples only.")
        status: Literal["ok", "unavailable"] = "unavailable" if flow_failed and incidents_failed else "ok"
        if not flow and not incidents and not notes:
            notes.append("No traffic data was returned for this route.")

        result = TrafficReport(status=status, flow=flow, incidents=incidents, notes=notes)
        if status == "ok":
            self._cache_put(key, result)
        return result

    # ---------- Flow Segment Data ----------

    def _flow_for(self, route: list[tuple[float, float]]) -> tuple[list[FlowSample], bool]:
        points = sample_points(route, self._sample_count)
        if not points:
            return [], False

        def fetch(coord: tuple[float, float]) -> FlowSample | None:
            try:
                return self._flow_point(coord[0], coord[1])
            except TrafficError:
                return None

        # Fetch sample points in parallel (bounded pool) to avoid sequential latency.
        workers = min(4, len(points))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(fetch, points))
        samples = [sample for sample in results if sample is not None]
        # The flow lookup counts as failed only when every sample failed.
        return samples, not samples

    def _flow_point(self, lat: float, lon: float) -> FlowSample:
        url = f"{self._base}/traffic/services/4/flowSegmentData/absolute/10/json"
        payload = self._get(url, {"point": f"{lat:.6f},{lon:.6f}", "unit": "KMPH", "thickness": 10})
        data = payload.get("flowSegmentData")
        if not isinstance(data, dict):
            raise TrafficError(502, "Unexpected traffic response.")
        current = _to_float(data.get("currentSpeed"))
        free = _to_float(data.get("freeFlowSpeed"))
        closed = data.get("roadClosure") is True
        return FlowSample(
            latitude=lat,
            longitude=lon,
            current_speed_kmh=current,
            free_flow_speed_kmh=free,
            confidence=_to_float(data.get("confidence")),
            congestion=_congestion(current, free, closed),
            road_closed=closed,
        )

    # ---------- Incidents ----------

    def _incidents_for(self, route: list[tuple[float, float]]) -> tuple[list[TrafficIncident], bool, bool]:
        lats = [p[0] for p in route]
        lons = [p[1] for p in route]
        south = min(lats) - INCIDENT_BBOX_PADDING_DEG
        west = min(lons) - INCIDENT_BBOX_PADDING_DEG
        north = max(lats) + INCIDENT_BBOX_PADDING_DEG
        east = max(lons) + INCIDENT_BBOX_PADDING_DEG
        if north - south > MAX_BBOX_DEGREES or east - west > MAX_BBOX_DEGREES:
            return [], False, True  # Too large to query: skip rather than fetch an entire region.

        bbox = f"{west:.6f},{south:.6f},{east:.6f},{north:.6f}"
        url = f"{self._base}/traffic/services/5/incidentDetails"  # TomTom Traffic Incidents v5
        params = {
            "bbox": bbox,
            "fields": "{incidents{type,geometry{type,coordinates},properties{id,iconCategory,magnitudeOfDelay,events{description,code,iconCategory},from,to,roadNumbers,delay}}}",
            "language": "en-GB",
            "timeValidityFilter": "present",
        }
        try:
            payload = self._get(url, params)
        except TrafficError:
            return [], True, False
        return self._parse_incidents(payload), False, False

    def _parse_incidents(self, payload: dict[str, Any]) -> list[TrafficIncident]:
        incidents: list[TrafficIncident] = []
        items = payload.get("incidents")
        if not isinstance(items, list):
            return incidents
        for item in items[:100]:
            if not isinstance(item, dict):
                continue
            props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
            geometry = item.get("geometry") if isinstance(item.get("geometry"), dict) else {}
            coords = geometry.get("coordinates")
            point = self._first_point(coords)
            if point is None:
                continue
            events = props.get("events") if isinstance(props.get("events"), list) else []
            first = events[0] if events and isinstance(events[0], dict) else {}
            category_code = props.get("iconCategory")
            category = _INCIDENT_CATEGORIES.get(category_code, "Incident") if isinstance(category_code, int) else "Incident"
            description = str(first.get("description") or category)[:120]
            roads = props.get("roadNumbers") if isinstance(props.get("roadNumbers"), list) else []
            road_name = str(props.get("from") or (roads[0] if roads else "") or "").strip() or None
            delay = props.get("delay")
            incidents.append(
                TrafficIncident(
                    incident_id=str(props.get("id") or "")[:64],
                    category=category,
                    description=description,
                    magnitude=str(props.get("magnitudeOfDelay") or "unknown"),
                    delay_seconds=int(delay) if isinstance(delay, int) else None,
                    road_name=road_name[:120] if road_name else None,
                    latitude=point[0],
                    longitude=point[1],
                )
            )
        return incidents

    @staticmethod
    def _first_point(coords: Any) -> tuple[float, float] | None:
        """(lat, lon) of the first usable coordinate. GeoJSON order is [lon, lat]."""
        if isinstance(coords, list) and len(coords) >= 2 and all(isinstance(v, (int, float)) for v in coords[:2]):
            lon, lat = float(coords[0]), float(coords[1])
        elif isinstance(coords, list) and coords and isinstance(coords[0], list):
            return TrafficService._first_point(coords[0])
        else:
            return None
        if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        return lat, lon

    # ---------- HTTP ----------

    def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """GET with the key attached. Raises TrafficError with a key-free message."""
        query = dict(params)
        query["key"] = self._key
        try:
            response = self._client.get(url, params=query)
        except httpx.TimeoutException:
            logger.warning("TomTom request timed out")
            raise TrafficError(504, "Traffic service timed out.") from None
        except httpx.HTTPError as exc:
            logger.warning("TomTom request failed: %s", _scrub(type(exc).__name__, self._key))
            raise TrafficError(502, "Could not reach the traffic service.") from None

        if response.status_code in (401, 403):
            logger.error("TomTom rejected the API key (HTTP %s)", response.status_code)
            raise TrafficError(502, "The traffic service rejected the configured key.")
        if response.status_code == 429:
            logger.warning("TomTom rate limit reached")
            raise TrafficError(503, "Traffic service is busy. Try again shortly.")
        if response.status_code >= 400:
            logger.warning("TomTom returned HTTP %s", response.status_code)
            raise TrafficError(502, "The traffic service returned an error.")
        try:
            payload = response.json()
        except ValueError:
            raise TrafficError(502, "The traffic service returned an invalid response.") from None
        if not isinstance(payload, dict):
            raise TrafficError(502, "The traffic service returned an invalid response.")
        return payload

    # ---------- Cache ----------

    def _cache_get(self, key: tuple) -> TrafficReport | None:
        if self._ttl == 0:
            return None
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            stored_at, report = entry
            if self._clock() - stored_at > self._ttl:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return report

    def _cache_put(self, key: tuple, report: TrafficReport) -> None:
        if self._ttl == 0:
            return
        with self._lock:
            self._cache[key] = (self._clock(), report)
            self._cache.move_to_end(key)
            while len(self._cache) > self._max:
                self._cache.popitem(last=False)
