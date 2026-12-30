"""Live traffic API: ``POST /api/traffic/route``."""

from __future__ import annotations

import math
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from app.services.traffic_service import TrafficError, TrafficService

router = APIRouter(prefix="/api/traffic", tags=["traffic"])

MAX_ROUTE_POINTS = 2000


class TrafficPoint(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

    @field_validator("latitude", "longitude")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coordinate must be finite")
        return value


class TrafficRequest(BaseModel):
    route: list[TrafficPoint] = Field(min_length=2, max_length=MAX_ROUTE_POINTS)


class FlowOut(BaseModel):
    latitude: float
    longitude: float
    current_speed_kmh: float | None
    free_flow_speed_kmh: float | None
    confidence: float | None
    congestion: Literal["free", "slow", "congested", "blocked", "unknown"]
    road_closed: bool


class IncidentOut(BaseModel):
    incident_id: str
    category: str
    description: str
    magnitude: str
    delay_seconds: int | None
    road_name: str | None
    latitude: float
    longitude: float


class TrafficResponse(BaseModel):
    status: Literal["ok", "not_configured", "unavailable"]
    flow: list[FlowOut]
    incidents: list[IncidentOut]
    notes: list[str]
    source: str


def get_traffic_service(request: Request) -> TrafficService:
    return request.app.state.traffic_service


TrafficServiceDep = Annotated[TrafficService, Depends(get_traffic_service)]


@router.post(
    "/route",
    response_model=TrafficResponse,
    responses={
        422: {"description": "Invalid or oversized route"},
        502: {"description": "Traffic service unavailable or rejected the key"},
        504: {"description": "Traffic service timed out"},
    },
)
def route_traffic(payload: TrafficRequest, service: TrafficServiceDep) -> TrafficResponse:
    """Live speed and incident data along a route. Returns ``not_configured`` without a key."""
    route = [(p.latitude, p.longitude) for p in payload.route]
    try:
        report = service.report(route)
    except TrafficError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from None

    return TrafficResponse(
        status=report.status,
        flow=[
            FlowOut(
                latitude=round(f.latitude, 6),
                longitude=round(f.longitude, 6),
                current_speed_kmh=f.current_speed_kmh,
                free_flow_speed_kmh=f.free_flow_speed_kmh,
                confidence=f.confidence,
                congestion=f.congestion,
                road_closed=f.road_closed,
            )
            for f in report.flow
        ],
        incidents=[
            IncidentOut(
                incident_id=i.incident_id,
                category=i.category,
                description=i.description,
                magnitude=i.magnitude,
                delay_seconds=i.delay_seconds,
                road_name=i.road_name,
                latitude=round(i.latitude, 6),
                longitude=round(i.longitude, 6),
            )
            for i in report.incidents
        ],
        notes=report.notes,
        source=report.source,
    )
