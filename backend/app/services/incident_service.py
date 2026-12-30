"""
Road-damage incident recording, duplicate suppression and status updates.

Terms used in this module (kept deliberately separate):

* Detection   - one model output on one frame (not stored).
* Observation - one confirmed sighting during a ride (``IncidentObservation``).
* Incident    - one geographic hazard record (``RoadIncident``).
* Report      - an observation counted towards an incident's ``observation_count``.

Rules:

* Observations are attached to an existing incident of the same type when the
  vehicle position is within ``incident_match_radius_m`` and the last sighting
  is within ``incident_match_window_hours``. Otherwise a new incident is created.
* Two observations from the same ride session at the same incident count as one
  independent report. A single ride repeatedly passing a hazard is not
  independent confirmation. The count of distinct ride sessions is kept
  separately as ``independent_report_count``.
* Model detections are never set to VERIFIED automatically. Verification is an
  explicit administrative action.
* No hazard coordinate is invented. ``latitude``/``longitude`` are the vehicle
  position, and estimated hazard coordinates stay NULL.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import (
    INCIDENT_STATUSES,
    INCIDENT_TYPES,
    IncidentObservation,
    RideSession,
    RoadIncident,
)
from app.services.geometry_service import haversine_m
from app.services.observation_service import ConfirmedObservation

logger = logging.getLogger(__name__)

# Model class names map to incident types. Only these classes create incidents.
CLASS_TO_INCIDENT_TYPE = {"pothole": "POTHOLE", "crack": "CRACK", "manhole": "MANHOLE"}


class IncidentError(ValueError):
    """Raised when an observation cannot be recorded. Messages are user-safe."""


@dataclass(frozen=True)
class VehiclePosition:
    """The vehicle's GPS fix at the time of an observation, reported by the browser."""

    latitude: float
    longitude: float
    accuracy_m: float | None
    heading_deg: float | None
    gps_time: datetime  # naive UTC


@dataclass(frozen=True)
class RecordResult:
    incident_id: int
    created: bool
    observation_id: int | None
    independent: bool  # True if this ride had not already reported this incident
    status: str


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def evaluate_position(position: VehiclePosition | None, settings: Settings, now: datetime) -> str | None:
    """Return a rejection reason, or None if the GPS fix can support an observation."""
    if position is None:
        return "No GPS position was provided, so the observation is not recorded with a location."
    if not (-90 <= position.latitude <= 90 and -180 <= position.longitude <= 180):
        return "GPS coordinates are out of range."
    if position.accuracy_m is None:
        return "GPS accuracy is unknown, so the observation is not recorded with a location."
    if position.accuracy_m > settings.gps_max_accuracy_m:
        return (
            f"GPS accuracy ({position.accuracy_m:.0f} m) is worse than the allowed "
            f"{settings.gps_max_accuracy_m:.0f} m."
        )
    age = abs((now - position.gps_time).total_seconds())
    if age > settings.vehicle_position_max_age_seconds:
        return "The GPS fix is too old to match this camera observation."
    return None


def record_observation(
    db: Session,
    settings: Settings,
    observation: ConfirmedObservation,
    position: VehiclePosition,
    ride_session_id: int | None,
    evidence_filename: str | None,
    now: datetime | None = None,
    camera_id: str | None = None,
) -> RecordResult:
    """Record one confirmed observation, attaching it to an existing incident when appropriate.

    Caller must have checked the position with ``evaluate_position``.

    Raises:
        IncidentError: If the class is not a road-damage class, the confidence is below the
            incident threshold, or the position is invalid.
    """
    incident_type = CLASS_TO_INCIDENT_TYPE.get(observation.class_name)
    if incident_type is None or incident_type not in INCIDENT_TYPES:
        raise IncidentError("This detection class does not create road incidents.")
    if observation.confidence < settings.incident_min_confidence:
        raise IncidentError("Detection confidence is below the incident threshold.")
    observed_at = now or utcnow()
    reason = evaluate_position(position, settings, observed_at)
    if reason is not None:
        raise IncidentError(reason)

    existing = _find_nearby(db, settings, incident_type, position, observed_at)

    if existing is None:
        incident = RoadIncident(
            incident_type=incident_type,
            confidence=observation.confidence,
            latitude=position.latitude,
            longitude=position.longitude,
            gps_accuracy_m=position.accuracy_m,
            verification_status="ACTIVE_UNVERIFIED",
            observation_count=0,
            first_observed_at=observed_at,
            last_observed_at=observed_at,
            model_name=observation.model_id,
            localization_method="vehicle_position_only",
        )
        db.add(incident)
        db.flush()
        created = True
    else:
        incident = existing
        created = False
        incident.confidence = max(incident.confidence, observation.confidence)
        incident.last_observed_at = max(incident.last_observed_at, observed_at)
        if incident.verification_status == "PENDING":
            incident.verification_status = "ACTIVE_UNVERIFIED"

    independent = _is_independent(db, incident.id, ride_session_id)
    obs = IncidentObservation(
        incident_id=incident.id,
        latitude=position.latitude,
        longitude=position.longitude,
        gps_accuracy_m=position.accuracy_m,
        heading_deg=position.heading_deg,
        confidence=observation.confidence,
        frame_hits=observation.frame_hits,
        gps_time=position.gps_time,
        observed_at=observed_at,
        camera_id=camera_id or settings.camera_id,
        ride_session_id=ride_session_id,
        evidence_filename=evidence_filename,
    )
    db.add(obs)
    incident.observation_count = (incident.observation_count or 0) + 1
    incident.updated_at = observed_at
    db.flush()
    return RecordResult(
        incident_id=incident.id,
        created=created,
        observation_id=obs.id,
        independent=independent,
        status=incident.verification_status,
    )


def _find_nearby(
    db: Session,
    settings: Settings,
    incident_type: str,
    position: VehiclePosition,
    now: datetime,
) -> RoadIncident | None:
    """Closest incident of the same type within the match radius and time window, or None."""
    window_start = now - timedelta(hours=settings.incident_match_window_hours)
    # Cheap bounding-box filter in SQL, then exact haversine distance in Python.
    deg_lat = settings.incident_match_radius_m / 111_000.0
    deg_lon = deg_lat / max(0.2, abs(_cos_deg(position.latitude)))
    candidates = db.scalars(
        select(RoadIncident).where(
            RoadIncident.incident_type == incident_type,
            RoadIncident.verification_status.notin_(("REJECTED", "EXPIRED")),
            RoadIncident.last_observed_at >= window_start,
            RoadIncident.latitude.between(position.latitude - deg_lat, position.latitude + deg_lat),
            RoadIncident.longitude.between(position.longitude - deg_lon, position.longitude + deg_lon),
        )
    ).all()
    best: RoadIncident | None = None
    best_d = settings.incident_match_radius_m
    for inc in candidates:
        d = haversine_m(position.latitude, position.longitude, inc.latitude, inc.longitude)
        if d <= best_d:
            best, best_d = inc, d
    return best


def _is_independent(db: Session, incident_id: int, ride_session_id: int | None) -> bool:
    """True if this ride session has not already reported the incident.

    Observations without a ride session cannot be shown to be independent, so they
    are never counted as independent.
    """
    if ride_session_id is None:
        return False
    already = db.scalar(
        select(func.count(IncidentObservation.id)).where(
            IncidentObservation.incident_id == incident_id,
            IncidentObservation.ride_session_id == ride_session_id,
        )
    )
    return not already


def independent_report_count(db: Session, incident_id: int) -> int:
    """Number of distinct ride sessions that have reported this incident."""
    return int(
        db.scalar(
            select(func.count(func.distinct(IncidentObservation.ride_session_id))).where(
                IncidentObservation.incident_id == incident_id,
                IncidentObservation.ride_session_id.is_not(None),
            )
        )
        or 0
    )


def independent_report_counts(db: Session, incident_ids: list[int]) -> dict[int, int]:
    """Batch-fetch distinct ride-session counts for many incidents in one query."""
    if not incident_ids:
        return {}
    rows = db.execute(
        select(
            IncidentObservation.incident_id,
            func.count(func.distinct(IncidentObservation.ride_session_id)),
        )
        .where(
            IncidentObservation.incident_id.in_(incident_ids),
            IncidentObservation.ride_session_id.is_not(None),
        )
        .group_by(IncidentObservation.incident_id)
    ).all()
    return {int(inc_id): int(count) for inc_id, count in rows}


def set_status(db: Session, incident_id: int, new_status: str, now: datetime | None = None) -> RoadIncident:
    """Change an incident's verification status. Only valid, known statuses are accepted.

    Raises:
        LookupError: If the incident does not exist.
        IncidentError: If the status is unknown.
    """
    if new_status not in INCIDENT_STATUSES:
        raise IncidentError("Unknown verification status.")
    incident = db.get(RoadIncident, incident_id)
    if incident is None:
        raise LookupError("Incident not found.")
    incident.verification_status = new_status
    incident.updated_at = now or utcnow()
    db.flush()
    return incident


def active_ride_id(db: Session) -> int | None:
    """Id of the active ride session, or None. Reuses the existing ride table."""
    row = db.scalar(select(RideSession.id).where(RideSession.status == "active"))
    return row


def _cos_deg(lat: float) -> float:
    import math

    return math.cos(math.radians(lat))
