"""
Ride session lifecycle: start, end, cancel and query the active session.

Only the existing ``ride_sessions`` table is used. GPS points are not stored.
A partial unique index guarantees at most one active session at the database
level, and the service checks it first so the caller gets a clear 409 instead
of a raw integrity error.
"""

from __future__ import annotations

import secrets
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import RideSession, utcnow

ACTIVE_STATUS = "active"
END_STATUS = "completed"
CANCEL_STATUS = "cancelled"


class RideServiceError(Exception):
    """A ride operation failed. ``message`` is safe to show to the user."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _new_identifier() -> str:
    """Return a unique, non-guessable session identifier."""
    return f"ride-{secrets.token_hex(8)}"


def get_active_session(db: Session) -> RideSession | None:
    """Return the active ride session, or None when no ride is in progress."""
    return db.scalars(
        select(RideSession)
        .where(RideSession.status == ACTIVE_STATUS)
        .order_by(RideSession.start_time.desc())
        .limit(1)
    ).first()


def start_ride(db: Session) -> RideSession:
    """Start a new ride session.

    Raises:
        RideServiceError: 409 when a ride is already active, 500 on database failure.
    """
    if get_active_session(db) is not None:
        raise RideServiceError(409, "A ride is already in progress. End it before starting another.")

    now = utcnow()
    session = RideSession(
        session_identifier=_new_identifier(),
        start_time=now,
        status=ACTIVE_STATUS,
        created_at=now,
    )
    db.add(session)
    try:
        db.commit()
    except IntegrityError:
        # Another request started a ride between the check and the insert.
        db.rollback()
        raise RideServiceError(409, "A ride is already in progress. End it before starting another.") from None
    except SQLAlchemyError:
        db.rollback()
        raise RideServiceError(500, "Could not start the ride. Please try again.") from None
    db.refresh(session)
    return session


def _close_session(db: Session, session_id: int, new_status: str) -> RideSession:
    """Move an active session to a terminal status and record its end time."""
    session = db.get(RideSession, session_id)
    if session is None:
        raise RideServiceError(404, "Ride session not found.")
    if session.status != ACTIVE_STATUS:
        raise RideServiceError(409, f"This ride is already {session.status}.")

    session.status = new_status
    session.end_time = utcnow()
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise RideServiceError(500, "Could not update the ride. Please try again.") from None
    db.refresh(session)
    return session


def end_ride(db: Session, session_id: int) -> RideSession:
    """Mark an active ride as completed."""
    return _close_session(db, session_id, END_STATUS)


def cancel_ride(db: Session, session_id: int) -> RideSession:
    """Mark an active ride as cancelled."""
    return _close_session(db, session_id, CANCEL_STATUS)


def duration_seconds(session: RideSession, now: datetime | None = None) -> int:
    """Seconds between start and end (or now, for a session still in progress)."""
    if session.start_time is None:
        return 0
    end = session.end_time or now or utcnow()
    return max(0, int((end - session.start_time).total_seconds()))
