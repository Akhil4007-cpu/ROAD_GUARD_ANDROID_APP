"""Road geometry analysis API: ``POST /api/road-analysis/analyze``."""

from __future__ import annotations

import math
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from app.config import Settings
from app.services.geometry_service import (
    GeometryFeature,
    GeometryThresholds,
    analyse_route,
)
from app.services.road_data_service import RoadDataError, RoadDataService

router = APIRouter(prefix="/api/road-analysis", tags=["road-analysis"])

# Limits keep the payload small: a long motorway route can have thousands of points,
# so the route is down-sampled by the client before sending.
MAX_ROUTE_POINTS = 2000
MIN_ROUTE_POINTS = 2


class RoutePoint(BaseModel):
    """A point on the route as [latitude, longitude]."""

    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)

    @field_validator("latitude", "longitude")
    @classmethod
    def finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coordinate must be finite")
        return value


class AnalysisRequest(BaseModel):
    """Route geometry to analyse, in travel order."""

    route: list[RoutePoint] = Field(min_length=MIN_ROUTE_POINTS, max_length=MAX_ROUTE_POINTS)


class FeatureOut(BaseModel):
    feature_type: Literal["sharp_bend", "bend", "intersection", "roundabout"]
    advisory: Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"]
    latitude: float
    longitude: float
    turning_angle_deg: float | None
    road_name: str | None
    road_class: str | None
    explanation: str


class AnalysisResponse(BaseModel):
    status: Literal["ok", "partial", "no_road_data"]
    route_length_m: float
    overall_advisory: Literal["HIGH", "MEDIUM", "LOW", "UNKNOWN"]
    features: list[FeatureOut]
    notes: list[str]
    data_source: str
    disclaimer: str


DISCLAIMER = (
    "Road geometry advisory based on OpenStreetMap data and route shape. "
    "It is not a crash-risk prediction and does not reflect current road conditions."
)


def get_road_data_service(request: Request) -> RoadDataService:
    return request.app.state.road_data_service


def get_thresholds(request: Request) -> GeometryThresholds:
    settings: Settings = request.app.state.settings
    return GeometryThresholds(
        sharp_bend_deg=settings.geometry_sharp_bend_deg,
        bend_deg=settings.geometry_bend_deg,
        min_bend_span_m=settings.geometry_min_bend_span_m,
        junction_match_m=settings.geometry_junction_match_m,
    )


RoadDataDep = Annotated[RoadDataService, Depends(get_road_data_service)]
ThresholdsDep = Annotated[GeometryThresholds, Depends(get_thresholds)]


def _overall(features: list[GeometryFeature], status: str) -> str:
    """Highest advisory present.

    UNKNOWN unless the road data was complete: a LOW rating would claim the
    route is clear when junction information is missing.
    """
    if status != "ok":
        return "UNKNOWN"
    if any(f.advisory == "HIGH" for f in features):
        return "HIGH"
    if any(f.advisory == "MEDIUM" for f in features):
        return "MEDIUM"
    return "LOW"


@router.post(
    "/analyze",
    response_model=AnalysisResponse,
    responses={422: {"description": "Invalid or oversized route"}},
)
def analyze_road(
    payload: AnalysisRequest,
    road_data: RoadDataDep,
    thresholds: ThresholdsDep,
) -> AnalysisResponse:
    """Analyse bends, junctions and roundabouts along a route using OpenStreetMap data."""
    points = [(p.latitude, p.longitude) for p in payload.route]

    tags = None
    road_data_ok = False
    try:
        tags = road_data.tags_for_route(points)
        road_data_ok = True
    except RoadDataError:
        road_data_ok = False

    result = analyse_route(points, tags, thresholds, road_data_available=road_data_ok)

    return AnalysisResponse(
        status=result.status,
        route_length_m=round(result.route_length_m, 1),
        overall_advisory=_overall(result.features, result.status),
        features=[
            FeatureOut(
                feature_type=f.feature_type,
                advisory=f.advisory,
                latitude=round(f.latitude, 6),
                longitude=round(f.longitude, 6),
                turning_angle_deg=f.turning_angle_deg,
                road_name=f.road_name,
                road_class=f.road_class,
                explanation=f.explanation,
            )
            for f in result.features
        ],
        notes=result.notes,
        data_source=road_data.source,
        disclaimer=DISCLAIMER,
    )
