"""
Road-data retrieval from OpenStreetMap through the Overpass API.

Only the bounding box of the analysed route (plus a small margin) is queried,
never a whole region. The query asks for junction nodes and roundabout ways
with the tags used by the geometry rules. Results are cached in memory by a
rounded bounding box, so the same route does not query Overpass again.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from app.config import Settings
from app.services.geometry_service import RoadTag

logger = logging.getLogger(__name__)

Clock = Callable[[], float]
# Padding around the route so junctions at the edges are not missed (degrees, ~110 m).
BBOX_PADDING_DEG = 0.001
MAX_BBOX_DEGREES = 0.5  # Refuse to query areas larger than ~55 km per side.


class RoadDataError(Exception):
    """Road data could not be fetched. The caller degrades gracefully."""


@dataclass(frozen=True, slots=True)
class BoundingBox:
    south: float
    west: float
    north: float
    east: float

    def as_overpass(self) -> str:
        return f"{self.south:.6f},{self.west:.6f},{self.north:.6f},{self.east:.6f}"


def bounding_box(points: list[tuple[float, float]]) -> BoundingBox:
    """Smallest padded box around the route. Raises ValueError for an oversized route."""
    lats = [lat for lat, _ in points]
    lons = [lon for _, lon in points]
    box = BoundingBox(
        south=min(lats) - BBOX_PADDING_DEG,
        west=min(lons) - BBOX_PADDING_DEG,
        north=max(lats) + BBOX_PADDING_DEG,
        east=max(lons) + BBOX_PADDING_DEG,
    )
    if (box.north - box.south) > MAX_BBOX_DEGREES or (box.east - box.west) > MAX_BBOX_DEGREES:
        raise ValueError("route bounding box is too large to analyse")
    return box


def build_query(box: BoundingBox) -> str:
    """Overpass QL for junctions, roundabouts and highway-tagged junction nodes in the box."""
    bbox = box.as_overpass()
    return (
        "[out:json][timeout:20];"
        "("
        f'node["junction"]({bbox});'
        f'way["junction"="roundabout"]({bbox});'
        ");"
        "out tags center;"
    )


def _parse_elements(payload: dict) -> list[RoadTag]:
    """Convert Overpass elements into RoadTags, skipping any without usable coordinates."""
    tags: list[RoadTag] = []
    elements = payload.get("elements")
    if not isinstance(elements, list):
        return tags
    for element in elements:
        if not isinstance(element, dict):
            continue
        kind = element.get("type")
        if kind == "node":
            lat, lon = element.get("lat"), element.get("lon")
        elif kind == "way" and isinstance(element.get("center"), dict):
            lat, lon = element["center"].get("lat"), element["center"].get("lon")
        else:
            continue
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        if not (math.isfinite(lat) and math.isfinite(lon)):
            continue
        element_tags = element.get("tags") or {}
        if not isinstance(element_tags, dict):
            element_tags = {}
        osm_id = element.get("id")
        tags.append(
            RoadTag(
                kind="node" if kind == "node" else "way",
                osm_id=int(osm_id) if isinstance(osm_id, int) else 0,
                lat=float(lat),
                lon=float(lon),
                highway=_as_str(element_tags.get("highway")),
                name=_as_str(element_tags.get("name")),
                junction=_as_str(element_tags.get("junction")),
            )
        )
    return tags


def _as_str(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


class RoadDataService:
    """Queries Overpass for junction data near a route, with timeout and caching."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._url = settings.overpass_url
        self._cache_ttl = settings.road_cache_ttl_seconds
        self._cache_max = settings.road_cache_max_entries
        self._clock = clock
        self.source = f"OpenStreetMap via Overpass ({settings.overpass_url})"
        self._client = httpx.Client(
            timeout=settings.overpass_timeout_seconds,
            transport=transport,
            headers={
                "User-Agent": settings.nominatim_user_agent,
                "Accept": "application/json",
            },
        )
        self._cache: OrderedDict[tuple, tuple[float, list[RoadTag]]] = OrderedDict()
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def tags_for_route(self, points: list[tuple[float, float]]) -> list[RoadTag]:
        """Return road tags inside the route's padded bounding box.

        Raises:
            RoadDataError: When the data service is unreachable, returns an error,
                or the route is too large. Callers should report partial results.
        """
        try:
            box = bounding_box(points)
        except ValueError as exc:
            raise RoadDataError(str(exc)) from None

        # Round the cache key so nearly identical routes share one entry.
        key = (round(box.south, 3), round(box.west, 3), round(box.north, 3), round(box.east, 3))
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        tags = self._fetch(box)
        self._cache_put(key, tags)
        return tags

    def _fetch(self, box: BoundingBox) -> list[RoadTag]:
        query = build_query(box)
        try:
            response = self._client.post(self._url, data={"data": query})
        except httpx.TimeoutException:
            logger.warning("Overpass request timed out")
            raise RoadDataError("road data request timed out") from None
        except httpx.HTTPError:
            logger.warning("Overpass request failed", exc_info=True)
            raise RoadDataError("road data service unreachable") from None

        if response.status_code == 429 or response.status_code >= 500:
            logger.warning("Overpass returned HTTP %s", response.status_code)
            raise RoadDataError("road data service unavailable")
        if response.status_code >= 400:
            logger.warning("Overpass rejected the query (HTTP %s)", response.status_code)
            raise RoadDataError("road data service rejected the request")

        try:
            payload = response.json()
        except ValueError:
            raise RoadDataError("road data service returned invalid data") from None
        if not isinstance(payload, dict):
            raise RoadDataError("road data service returned invalid data")
        return _parse_elements(payload)

    def _cache_get(self, key: tuple) -> list[RoadTag] | None:
        if self._cache_ttl == 0:
            return None
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            stored_at, tags = entry
            if self._clock() - stored_at > self._cache_ttl:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return tags

    def _cache_put(self, key: tuple, tags: list[RoadTag]) -> None:
        if self._cache_ttl == 0:
            return
        with self._lock:
            self._cache[key] = (self._clock(), tags)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)
