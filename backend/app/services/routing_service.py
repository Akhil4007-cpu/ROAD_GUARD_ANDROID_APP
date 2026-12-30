"""
Driving-route calculation through the OSRM Route API.

OSRM expects coordinates as ``longitude,latitude``; this module accepts the
(latitude, longitude) order used everywhere else in the app and converts it
once, here. Responses are cached in memory for a short time.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from app.config import Settings

logger = logging.getLogger(__name__)

Clock = Callable[[], float]


class RouteServiceError(Exception):
    """A route request failed. ``message`` is safe to show to the user."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class Coordinate(BaseModel):
    """A WGS84 point in (latitude, longitude) order."""

    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

    @field_validator("latitude", "longitude")
    @classmethod
    def must_be_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coordinate must be a finite number")
        return value


@dataclass(frozen=True, slots=True)
class Route:
    """A calculated driving route."""

    distance_m: float
    duration_s: float
    # GeoJSON order is [longitude, latitude]; kept as the API returns it.
    geometry: tuple[tuple[float, float], ...]


class RoutingService:
    """Calls the OSRM route endpoint with a timeout and a small in-memory cache."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self._base_url = settings.osrm_base_url
        self.source = f"OSRM ({settings.osrm_base_url})"
        self._profile = settings.osrm_profile
        self._cache_ttl = settings.route_cache_ttl_seconds
        self._cache_max = settings.route_cache_max_entries
        self._clock = clock
        self._client = httpx.Client(
            timeout=settings.osrm_timeout_seconds,
            transport=transport,
            headers={
                "User-Agent": settings.nominatim_user_agent,
                "Accept": "application/json",
            },
        )
        self._cache: OrderedDict[tuple, tuple[float, Route]] = OrderedDict()
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def route(self, origin: Coordinate, destination: Coordinate) -> Route:
        """Return the driving route between two points.

        Raises:
            RouteServiceError: 400 for identical points, 502/504 for upstream
                failures, 404 when OSRM finds no route.
        """
        if origin.latitude == destination.latitude and origin.longitude == destination.longitude:
            raise RouteServiceError(400, "The start and destination are the same place.")

        key = (
            round(origin.latitude, 6), round(origin.longitude, 6),
            round(destination.latitude, 6), round(destination.longitude, 6),
        )
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        route = self._fetch(origin, destination)
        self._cache_put(key, route)
        return route

    def _fetch(self, origin: Coordinate, destination: Coordinate) -> Route:
        # OSRM path format: {lon},{lat};{lon},{lat}
        coords = (
            f"{origin.longitude:.6f},{origin.latitude:.6f};"
            f"{destination.longitude:.6f},{destination.latitude:.6f}"
        )
        url = f"{self._base_url}/route/v1/{self._profile}/{coords}"
        params = {"overview": "full", "geometries": "geojson", "steps": "false"}

        try:
            response = self._client.get(url, params=params)
        except httpx.TimeoutException:
            logger.warning("OSRM request timed out")
            raise RouteServiceError(504, "Route calculation timed out. Please try again.") from None
        except httpx.HTTPError:
            logger.warning("OSRM request failed", exc_info=True)
            raise RouteServiceError(502, "Could not reach the routing service. Please try again later.") from None

        if response.status_code >= 500 or response.status_code == 429:
            logger.warning("OSRM returned HTTP %s", response.status_code)
            raise RouteServiceError(502, "The routing service is unavailable. Please try again later.")

        try:
            payload: Any = response.json()
        except ValueError:
            logger.warning("OSRM returned a body that is not JSON")
            raise RouteServiceError(502, "The routing service returned an invalid response.") from None

        if not isinstance(payload, dict):
            raise RouteServiceError(502, "The routing service returned an invalid response.")

        code = payload.get("code")
        if code == "NoRoute" or code == "NoSegment":
            raise RouteServiceError(404, "No driving route was found between these points.")
        if code != "Ok":
            logger.warning("OSRM returned code %r (HTTP %s)", code, response.status_code)
            raise RouteServiceError(502, "The routing service could not calculate a route.")

        return _parse_route(payload)

    def _cache_get(self, key: tuple) -> Route | None:
        if self._cache_ttl == 0:
            return None
        with self._lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            stored_at, route = entry
            if self._clock() - stored_at > self._cache_ttl:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return route

    def _cache_put(self, key: tuple, route: Route) -> None:
        if self._cache_ttl == 0:
            return
        with self._lock:
            self._cache[key] = (self._clock(), route)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)


def _parse_route(payload: dict[str, Any]) -> Route:
    """Extract distance, duration and geometry from an OSRM ``Ok`` response."""
    routes = payload.get("routes")
    if not isinstance(routes, list) or not routes or not isinstance(routes[0], dict):
        raise RouteServiceError(502, "The routing service returned no route.")
    first = routes[0]

    try:
        distance = float(first["distance"])
        duration = float(first["duration"])
        raw_coords = first["geometry"]["coordinates"]
    except (KeyError, TypeError, ValueError):
        raise RouteServiceError(502, "The routing service returned an incomplete route.") from None

    if not math.isfinite(distance) or not math.isfinite(duration) or distance < 0 or duration < 0:
        raise RouteServiceError(502, "The routing service returned an invalid route.")

    geometry: list[tuple[float, float]] = []
    for point in raw_coords:
        try:
            lon, lat = float(point[0]), float(point[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(lon) and math.isfinite(lat):
            geometry.append((lon, lat))
    if len(geometry) < 2:
        raise RouteServiceError(502, "The routing service returned an incomplete route.")

    return Route(distance_m=distance, duration_s=duration, geometry=tuple(geometry))
