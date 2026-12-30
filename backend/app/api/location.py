"""Location search API route: ``GET /api/location/search``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.services.location_service import LocationSearchService, LocationServiceError

router = APIRouter(prefix="/api/location", tags=["location"])


class LocationResult(BaseModel):
    """One location returned by the search."""

    name: str
    display_name: str
    latitude: float
    longitude: float
    place_type: str | None = None


class LocationSearchResponse(BaseModel):
    """Response body of ``GET /api/location/search``."""

    query: str
    count: int
    results: list[LocationResult]


def get_location_service(request: Request) -> LocationSearchService:
    """Return the location service created at application start-up."""
    return request.app.state.location_service


LocationServiceDep = Annotated[LocationSearchService, Depends(get_location_service)]


@router.get(
    "/search",
    response_model=LocationSearchResponse,
    responses={
        400: {"description": "The search text is empty, too short, too long or invalid"},
        502: {"description": "The location service is unreachable or returned an error"},
        503: {"description": "The location service is busy or rate-limiting requests"},
        504: {"description": "The location service did not respond in time"},
    },
)
def search_location(
    service: LocationServiceDep,
    q: str = Query(default="", description="Place name or address to search for."),
) -> LocationSearchResponse:
    """Search OpenStreetMap locations through Nominatim and return up to five matches."""
    try:
        query, matches = service.search(q)
    except LocationServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    return LocationSearchResponse(
        query=query,
        count=len(matches),
        results=[
            LocationResult(
                name=match.name,
                display_name=match.display_name,
                latitude=match.latitude,
                longitude=match.longitude,
                place_type=match.place_type,
            )
            for match in matches
        ],
    )
