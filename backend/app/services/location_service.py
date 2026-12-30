"""
Location search backed by the OpenStreetMap Nominatim geocoding API.

Usage-policy measures (https://operations.osmfoundation.org/policies/nominatim/):

- Every request carries an identifying User-Agent, and a contact e-mail when configured.
- Requests to the server are spaced at least ``nominatim_min_interval_seconds`` apart.
- Results are cached in memory, so repeated queries do not reach Nominatim again.

Upstream failures are logged on the server and turned into short, generic
messages. Internal exception text is never returned to the client.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

MIN_QUERY_LENGTH = 3
MAX_QUERY_LENGTH = 200
MAX_RESULTS = 5

_INVALID_RESPONSE_MESSAGE = "The location service returned an invalid response. Please try again later."

Clock = Callable[[], float]
Sleep = Callable[[float], None]


@dataclass(frozen=True, slots=True)
class LocationMatch:
    """One geocoding result, reduced to the fields the application uses."""

    name: str
    display_name: str
    latitude: float
    longitude: float
    place_type: str | None


class LocationServiceError(Exception):
    """A search failed. ``message`` is safe to show to the user."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def normalize_query(raw: str) -> str:
    """Collapse whitespace and validate the search text.

    Raises:
        LocationServiceError: 400 when the text is empty, too short or too long,
            or contains control characters.
    """
    cleaned = " ".join(raw.split())
    if not cleaned:
        raise LocationServiceError(400, "Enter a location to search.")
    if any(unicodedata.category(char) == "Cc" for char in cleaned):
        raise LocationServiceError(400, "Search text contains unsupported characters.")
    if len(cleaned) < MIN_QUERY_LENGTH:
        raise LocationServiceError(400, f"Enter at least {MIN_QUERY_LENGTH} characters to search.")
    if len(cleaned) > MAX_QUERY_LENGTH:
        raise LocationServiceError(400, f"Search text must be {MAX_QUERY_LENGTH} characters or fewer.")
    return cleaned


def _parse_item(item: Any) -> LocationMatch | None:
    """Convert one Nominatim ``jsonv2`` entry. Returns None for entries that cannot be used."""
    if not isinstance(item, dict):
        return None
    try:
        latitude = float(item["lat"])
        longitude = float(item["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return None
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return None

    display_name = str(item.get("display_name") or "").strip()
    if not display_name:
        return None
    name = str(item.get("name") or "").strip() or display_name.split(",")[0].strip()
    place_type = item.get("type")
    return LocationMatch(
        name=name,
        display_name=display_name,
        latitude=latitude,
        longitude=longitude,
        place_type=str(place_type) if place_type else None,
    )


class LocationSearchService:
    """Searches Nominatim with rate limiting, an in-memory cache and bounded timeouts.

    The ``transport``, ``clock`` and ``sleep`` arguments exist so tests can run
    without network access or real waiting.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Clock = time.monotonic,
        sleep: Sleep = time.sleep,
    ) -> None:
        self._search_url = f"{settings.nominatim_base_url}/search"
        self._contact_email = settings.nominatim_contact_email
        self._min_interval = settings.nominatim_min_interval_seconds
        self._cache_ttl = settings.location_cache_ttl_seconds
        self._cache_max_entries = settings.location_cache_max_entries
        # How long a request may wait for the previous upstream call to finish.
        self._lock_wait_seconds = settings.nominatim_timeout_seconds + 2.0
        self._client = httpx.Client(
            timeout=settings.nominatim_timeout_seconds,
            transport=transport,
            headers={"User-Agent": settings.nominatim_user_agent, "Accept": "application/json"},
        )
        self._cache: OrderedDict[str, tuple[float, tuple[LocationMatch, ...]]] = OrderedDict()
        self._cache_lock = threading.Lock()
        # Serialises upstream calls so the rate limit holds across request threads.
        self._request_lock = threading.Lock()
        self._last_request_at: float | None = None
        self._clock = clock
        self._sleep = sleep

    def close(self) -> None:
        """Release the HTTP connection pool."""
        self._client.close()

    def search(self, raw_query: str) -> tuple[str, list[LocationMatch]]:
        """Return the normalised query and its matches.

        Raises:
            LocationServiceError: For invalid input, timeouts, upstream failures
                and a busy service. The message is safe to show to users.
        """
        query = normalize_query(raw_query)
        key = query.casefold()

        cached = self._cache_get(key)
        if cached is not None:
            return query, list(cached)

        if not self._request_lock.acquire(timeout=self._lock_wait_seconds):
            raise LocationServiceError(503, "Location search is busy. Please try again shortly.")
        try:
            # Another thread may have fetched this query while we waited for the lock.
            cached = self._cache_get(key)
            if cached is not None:
                return query, list(cached)

            self._wait_for_rate_limit()
            matches = self._fetch(query)
            self._cache_put(key, matches)
            return query, list(matches)
        finally:
            self._request_lock.release()

    def _wait_for_rate_limit(self) -> None:
        """Sleep until ``min_interval`` has passed since the previous upstream request."""
        if self._last_request_at is not None:
            remaining = self._min_interval - (self._clock() - self._last_request_at)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request_at = self._clock()

    def _fetch(self, query: str) -> tuple[LocationMatch, ...]:
        """Call Nominatim and parse the response. Raises LocationServiceError on any failure."""
        params: dict[str, str | int] = {
            "q": query,
            "format": "jsonv2",
            "limit": MAX_RESULTS,
            "addressdetails": 0,
        }
        if self._contact_email:
            params["email"] = self._contact_email

        try:
            response = self._client.get(self._search_url, params=params)
        except httpx.TimeoutException:
            logger.warning("Nominatim request timed out")
            raise LocationServiceError(504, "Location search timed out. Please try again.") from None
        except httpx.HTTPError:
            logger.warning("Nominatim request failed", exc_info=True)
            raise LocationServiceError(
                502, "Could not reach the location service. Check your connection and try again."
            ) from None

        if response.status_code == 429:
            logger.warning("Nominatim rate limit reached (HTTP 429)")
            raise LocationServiceError(
                503, "The location service is receiving too many requests. Please wait a moment and try again."
            )
        if response.status_code >= 400:
            logger.warning("Nominatim returned HTTP %s", response.status_code)
            raise LocationServiceError(502, "The location service returned an error. Please try again later.")

        try:
            payload = response.json()
        except ValueError:
            logger.warning("Nominatim returned a body that is not JSON")
            raise LocationServiceError(502, _INVALID_RESPONSE_MESSAGE) from None
        if not isinstance(payload, list):
            logger.warning("Nominatim returned an unexpected JSON structure")
            raise LocationServiceError(502, _INVALID_RESPONSE_MESSAGE)

        matches = [match for match in (_parse_item(item) for item in payload) if match is not None]
        return tuple(matches[:MAX_RESULTS])

    def _cache_get(self, key: str) -> tuple[LocationMatch, ...] | None:
        """Return cached matches for ``key`` if they are still fresh, otherwise None."""
        if self._cache_ttl == 0:
            return None
        with self._cache_lock:
            entry = self._cache.get(key)
            if entry is None:
                return None
            stored_at, matches = entry
            if self._clock() - stored_at > self._cache_ttl:
                del self._cache[key]
                return None
            self._cache.move_to_end(key)
            return matches

    def _cache_put(self, key: str, matches: tuple[LocationMatch, ...]) -> None:
        """Store successful results, evicting the least recently used entries when full."""
        if self._cache_ttl == 0:
            return
        with self._cache_lock:
            self._cache[key] = (self._clock(), matches)
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_max_entries:
                self._cache.popitem(last=False)
