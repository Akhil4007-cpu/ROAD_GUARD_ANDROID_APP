"""Ride session API routes."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.database.connection import get_db
from app.database.models import RideSession
from app.services import ride_service
from app.services.ride_service import RideServiceError

router = APIRouter(prefix="/api/rides", tags=["rides"])

DbSession = Annotated[Session, Depends(get_db)]
SessionId = Annotated[int, Path(ge=1, description="Ride session id")]


class RideResponse(BaseModel):
    """A ride session as returned by the API."""

    id: int
    session_identifier: str
    status: Literal["pending", "active", "completed", "cancelled"]
    start_time: datetime | None
    end_time: datetime | None
    duration_seconds: int
    created_at: datetime


def _to_response(session: RideSession) -> RideResponse:
    return RideResponse(
        id=session.id,
        session_identifier=session.session_identifier,
        status=session.status,  # type: ignore[arg-type]
        start_time=session.start_time,
        end_time=session.end_time,
        duration_seconds=ride_service.duration_seconds(session),
        created_at=session.created_at,
    )


def _raise(exc: RideServiceError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.message) from None


@router.post(
    "/start",
    response_model=RideResponse,
    status_code=201,
    responses={409: {"description": "A ride is already in progress"}},
)
def start_ride(db: DbSession) -> RideResponse:
    """Start a ride session. Only one session may be active at a time."""
    try:
        return _to_response(ride_service.start_ride(db))
    except RideServiceError as exc:
        _raise(exc)


@router.get("/active", response_model=RideResponse | None)
def get_active_ride(db: DbSession) -> RideResponse | None:
    """Return the active ride session, or ``null`` when none is in progress."""
    session = ride_service.get_active_session(db)
    return _to_response(session) if session else None


@router.post(
    "/{session_id}/end",
    response_model=RideResponse,
    responses={404: {"description": "Ride not found"}, 409: {"description": "Ride is not active"}},
)
def end_ride(session_id: SessionId, db: DbSession) -> RideResponse:
    """Complete an active ride and record its end time."""
    try:
        return _to_response(ride_service.end_ride(db, session_id))
    except RideServiceError as exc:
        _raise(exc)


@router.post(
    "/{session_id}/cancel",
    response_model=RideResponse,
    responses={404: {"description": "Ride not found"}, 409: {"description": "Ride is not active"}},
)
def cancel_ride(session_id: SessionId, db: DbSession) -> RideResponse:
    """Cancel an active ride and record its end time."""
    try:
        return _to_response(ride_service.cancel_ride(db, session_id))
    except RideServiceError as exc:
        _raise(exc)
