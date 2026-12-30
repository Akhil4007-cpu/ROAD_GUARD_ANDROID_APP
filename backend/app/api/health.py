"""Health-check API route. Reports whether the API can reach its database."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database.connection import check_database_connection, get_db

router = APIRouter(prefix="/api", tags=["health"])

DbSession = Annotated[Session, Depends(get_db)]


class HealthResponse(BaseModel):
    """Response body of ``GET /api/health``."""

    status: Literal["healthy", "unhealthy"]
    database: Literal["connected", "disconnected"]


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse, "description": "Database is unreachable"}},
)
def health_check(response: Response, db: DbSession) -> HealthResponse:
    """Return ``healthy`` only when a real query against the database succeeds."""
    if check_database_connection(db):
        return HealthResponse(status="healthy", database="connected")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(status="unhealthy", database="disconnected")
