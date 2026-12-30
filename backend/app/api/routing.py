"""Route API: ``POST /api/route/calculate``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ValidationError

from app.services.routing_service import Coordinate, RouteServiceError, RoutingService

router = APIRouter(prefix="/api/route", tags=["route"])


class RouteRequest(BaseModel):
    """Start and destination of a route, as latitude/longitude pairs."""

    origin: Coordinate
    destination: Coordinate


class RouteResponse(BaseModel):
    """A driving route. ``geometry`` is GeoJSON-ordered ``[longitude, latitude]`` pairs."""

    distance_m: float
    duration_s: float
    geometry: list[list[float]]
    source: str


def get_routing_service(request: Request) -> RoutingService:
    return request.app.state.routing_service


RoutingServiceDep = Annotated[RoutingService, Depends(get_routing_service)]


@router.post(
    "/calculate",
    response_model=RouteResponse,
    responses={
        400: {"description": "Invalid coordinates or identical start and destination"},
        404: {"description": "No driving route between the points"},
        502: {"description": "Routing service unavailable or returned an error"},
        504: {"description": "Routing service timed out"},
    },
)
def calculate_route(payload: RouteRequest, service: RoutingServiceDep) -> RouteResponse:
    """Calculate a driving route with OSRM between two points."""
    try:
        route = service.route(payload.origin, payload.destination)
    except RouteServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None
    return RouteResponse(
        distance_m=route.distance_m,
        duration_s=route.duration_s,
        geometry=[[lon, lat] for lon, lat in route.geometry],
        source=service.source,
    )
