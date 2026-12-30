"""
Camera-based road-damage API.

Public read endpoints expose incidents and hotspots without any file paths.
Camera control, the vehicle-position feed and verification require the admin token.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import require_admin, require_position_writer
from app.database.connection import get_db
from app.database.models import IncidentObservation, RoadIncident
from app.services import hotspot_service, incident_service
from app.services.camera_service import CameraError
from app.services.incident_service import IncidentError, VehiclePosition

router = APIRouter(prefix="/api/road-damage", tags=["road-damage"])

DbSession = Annotated[Session, Depends(get_db)]
IncidentId = Annotated[int, Path(ge=1, le=2_147_483_647, description="Incident id")]

IncidentType = Literal["POTHOLE", "CRACK", "MANHOLE"]
VerificationStatus = Literal["PENDING", "ACTIVE_UNVERIFIED", "VERIFIED", "REJECTED", "EXPIRED"]


# ----- schemas -----


class ModelStatusOut(BaseModel):
    status: Literal["disabled", "missing", "downloading", "ready", "error"]
    message: str
    model_id: str
    classes: list[str]


class CameraStatusOut(BaseModel):
    status: Literal["stopped", "starting", "running", "reconnecting", "disconnected", "error"]
    message: str
    device_index: int
    width: int
    height: int
    capture_fps: float
    frames_captured: int
    reconnect_attempts: int
    worker_running: bool
    frames_inferred: int
    inference_fps: float | None
    last_inference_ms: float | None
    observations_confirmed: int
    incidents_recorded: int
    observations_rejected: int
    inference_errors: int
    last_error: str | None


class DetectionOut(BaseModel):
    class_name: str
    class_id: int
    confidence: float
    box: list[float]
    model_id: str
    frame_sequence: int
    observed_at: str


class EventOut(BaseModel):
    class_name: str
    confidence: float
    box: list[float]
    observed_at: str
    recorded: bool
    reason: str | None
    incident_id: int | None
    evidence_filename: str | None


class VehiclePositionIn(BaseModel):
    """A GPS fix sent by the browser. Coordinates are validated; no hazard location is accepted."""

    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0, le=100_000)
    heading_deg: float | None = Field(default=None, ge=0, le=360)
    gps_time: datetime
    ride_session_id: int | None = Field(default=None, ge=1)

    @field_validator("gps_time")
    @classmethod
    def naive_utc(cls, value: datetime) -> datetime:
        """Store GPS time as naive UTC, matching the rest of the database."""
        if value.tzinfo is not None:
            from datetime import timezone

            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


class IncidentOut(BaseModel):
    id: int
    incident_type: IncidentType
    confidence: float
    latitude: float | None
    longitude: float | None
    gps_accuracy_m: float | None
    verification_status: VerificationStatus
    observation_count: int
    independent_report_count: int
    first_observed_at: datetime
    last_observed_at: datetime
    model_name: str
    localization_method: str
    estimated_hazard_latitude: float | None
    estimated_hazard_longitude: float | None


class ObservationOut(BaseModel):
    id: int
    latitude: float
    longitude: float
    gps_accuracy_m: float | None
    heading_deg: float | None
    confidence: float
    frame_hits: int
    gps_time: datetime
    observed_at: datetime
    ride_session_id: int | None
    has_evidence: bool


class IncidentDetailOut(IncidentOut):
    observations: list[ObservationOut]


class IncidentListOut(BaseModel):
    count: int
    incidents: list[IncidentOut]


class HotspotOut(BaseModel):
    hotspot_id: int
    incident_type: IncidentType
    latitude: float
    longitude: float
    incident_count: int
    observation_count: int
    independent_report_count: int
    verified_count: int
    unverified_count: int
    severity: Literal["LOW", "MEDIUM", "HIGH"]
    verification_status: Literal["ACTIVE_UNVERIFIED", "VERIFIED"]
    first_reported_at: datetime
    last_reported_at: datetime
    note: str = (
        "Severity is a count bucket of independent reports, not a probability of harm. "
        "A hotspot is verified only after an administrator verifies one of its incidents."
    )


class HotspotListOut(BaseModel):
    count: int
    hotspots: list[HotspotOut]


class VerificationIn(BaseModel):
    verification_status: VerificationStatus


class RecordingOut(BaseModel):
    message: str
    status: CameraStatusOut


# ----- helpers -----


def _service(request: Request, name: str):
    return getattr(request.app.state, name)


def _camera_status(request: Request) -> CameraStatusOut:
    cam = _service(request, "camera_service")
    worker = _service(request, "perception_worker")
    base = cam.status()
    stats = worker.snapshot_stats()
    return CameraStatusOut(
        status=base["status"],
        message=base["message"],
        device_index=base["device_index"],
        width=base["width"],
        height=base["height"],
        capture_fps=base["capture_fps"],
        frames_captured=base["frames_captured"],
        reconnect_attempts=base["reconnect_attempts"],
        worker_running=worker.is_running,
        frames_inferred=stats.frames_inferred,
        inference_fps=stats.inference_fps,
        last_inference_ms=stats.last_inference_ms,
        observations_confirmed=stats.observations_confirmed,
        incidents_recorded=stats.incidents_recorded,
        observations_rejected=stats.observations_rejected,
        inference_errors=stats.inference_errors,
        last_error=stats.last_error,
    )


def _incident_out(db: Session, inc: RoadIncident, independent_count: int | None = None) -> IncidentOut:
    count = (
        independent_count
        if independent_count is not None
        else incident_service.independent_report_count(db, inc.id)
    )
    return IncidentOut(
        id=inc.id,
        incident_type=inc.incident_type,
        confidence=inc.confidence,
        latitude=inc.latitude,
        longitude=inc.longitude,
        gps_accuracy_m=inc.gps_accuracy_m,
        verification_status=inc.verification_status,
        observation_count=inc.observation_count,
        independent_report_count=count,
        first_observed_at=inc.first_observed_at,
        last_observed_at=inc.last_observed_at,
        model_name=inc.model_name,
        localization_method=inc.localization_method,
        estimated_hazard_latitude=inc.estimated_hazard_latitude,
        estimated_hazard_longitude=inc.estimated_hazard_longitude,
    )


# ----- model and camera status (public, read-only) -----


@router.get("/model", response_model=ModelStatusOut)
def model_status(request: Request) -> ModelStatusOut:
    """Report whether the road-damage model is loaded. Does not trigger a download."""
    detector = _service(request, "road_damage_detector")
    state = detector.state
    return ModelStatusOut(
        status=state.status,
        message=state.message,
        model_id=detector.model_id,
        classes=[state.class_names[k] for k in sorted(state.class_names)],
    )


@router.get("/camera", response_model=CameraStatusOut)
def camera_status(request: Request) -> CameraStatusOut:
    return _camera_status(request)


@router.get("/detections", response_model=list[DetectionOut])
def current_detections(request: Request) -> list[DetectionOut]:
    """Detections from the most recent inferred frame."""
    worker = _service(request, "perception_worker")
    return [DetectionOut(**d) for d in worker.current_detections()]


@router.get("/events", response_model=list[EventOut])
def recent_events(request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[EventOut]:
    """Recently confirmed observations, with whether each was recorded and why not if rejected."""
    worker = _service(request, "perception_worker")
    return [
        EventOut(
            class_name=e.class_name,
            confidence=e.confidence,
            box=list(e.box),
            observed_at=e.observed_at,
            recorded=e.recorded,
            reason=e.reason,
            incident_id=e.incident_id,
            evidence_filename=e.evidence_filename,
        )
        for e in worker.recent_events(limit)
    ]


# ----- camera control (admin only) -----


@router.post(
    "/camera/start",
    response_model=RecordingOut,
    dependencies=[Depends(require_admin)],
    responses={503: {"description": "Camera could not be opened"}},
)
def start_camera(request: Request) -> RecordingOut:
    """Open the camera and start the road-damage worker. Requires the admin token."""
    cam = _service(request, "camera_service")
    worker = _service(request, "perception_worker")
    detector = _service(request, "road_damage_detector")
    if not request.app.state.settings.camera_enabled:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Camera capture is disabled. Set CAMERA_ENABLED=true in backend/.env.",
        )
    if not request.app.state.settings.road_damage_enabled:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Road-damage detection is disabled.")
    detector.load()
    if detector.state.status != "ready":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detector.state.message)
    try:
        cam.start()
    except CameraError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from None
    worker.start()
    return RecordingOut(message="Camera started.", status=_camera_status(request))


@router.post("/camera/stop", response_model=RecordingOut, dependencies=[Depends(require_admin)])
def stop_camera(request: Request) -> RecordingOut:
    """Stop the worker and release the camera. Requires the admin token."""
    _service(request, "perception_worker").stop()
    _service(request, "camera_service").stop()
    return RecordingOut(message="Camera stopped.", status=_camera_status(request))


@router.put("/vehicle-position", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_position_writer)])
def set_vehicle_position(payload: VehiclePositionIn, request: Request) -> None:
    """Latest GPS fix from the browser, used to place observations. Requires the vehicle-position token.

    The browser posts this from its live GPS watcher. The server never stores a history of fixes.
    """
    worker = _service(request, "perception_worker")
    position = VehiclePosition(
        latitude=payload.latitude,
        longitude=payload.longitude,
        accuracy_m=payload.accuracy_m,
        heading_deg=payload.heading_deg,
        gps_time=payload.gps_time,
    )
    worker.set_position(position, payload.ride_session_id)


# ----- incidents -----


@router.get("/incidents", response_model=IncidentListOut)
def list_incidents(
    db: DbSession,
    incident_type: IncidentType | None = None,
    verification_status: VerificationStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> IncidentListOut:
    stmt = select(RoadIncident).order_by(RoadIncident.last_observed_at.desc()).limit(limit)
    if incident_type is not None:
        stmt = stmt.where(RoadIncident.incident_type == incident_type)
    if verification_status is not None:
        stmt = stmt.where(RoadIncident.verification_status == verification_status)
    rows = db.scalars(stmt).all()
    counts = incident_service.independent_report_counts(db, [r.id for r in rows])
    return IncidentListOut(count=len(rows), incidents=[_incident_out(db, r, counts.get(r.id, 0)) for r in rows])


@router.get(
    "/incidents/{incident_id}",
    response_model=IncidentDetailOut,
    responses={404: {"description": "Incident not found"}},
)
def incident_detail(incident_id: IncidentId, db: DbSession) -> IncidentDetailOut:
    inc = db.get(RoadIncident, incident_id)
    if inc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found.")
    observations = db.scalars(
        select(IncidentObservation)
        .where(IncidentObservation.incident_id == incident_id)
        .order_by(IncidentObservation.observed_at.desc())
        .limit(100)
    ).all()
    base = _incident_out(db, inc)
    return IncidentDetailOut(
        **base.model_dump(),
        observations=[
            ObservationOut(
                id=o.id,
                latitude=o.latitude,
                longitude=o.longitude,
                gps_accuracy_m=o.gps_accuracy_m,
                heading_deg=o.heading_deg,
                confidence=o.confidence,
                frame_hits=o.frame_hits,
                gps_time=o.gps_time,
                observed_at=o.observed_at,
                ride_session_id=o.ride_session_id,
                has_evidence=o.evidence_filename is not None,
            )
            for o in observations
        ],
    )


@router.put(
    "/incidents/{incident_id}/verification",
    response_model=IncidentOut,
    dependencies=[Depends(require_admin)],
    responses={404: {"description": "Incident not found"}, 422: {"description": "Unknown status"}},
)
def set_verification(incident_id: IncidentId, payload: VerificationIn, request: Request, db: DbSession) -> IncidentOut:
    """Set an incident's verification status. Requires the admin token. Models never call this."""
    try:
        inc = incident_service.set_status(db, incident_id, payload.verification_status)
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Incident not found.") from None
    except IncidentError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from None
    hotspot_service.rebuild_hotspots(db, request.app.state.settings)
    db.commit()
    return _incident_out(db, inc)


# ----- hotspots -----


@router.get("/hotspots", response_model=HotspotListOut)
def list_hotspots(db: DbSession, request: Request) -> HotspotListOut:
    """Hotspots computed read-only from current incidents. Never writes to the database."""
    settings = request.app.state.settings
    summaries = hotspot_service.compute_hotspots(db, settings)
    rows = [
        HotspotOut(
            hotspot_id=h.hotspot_id,
            incident_type=h.incident_type,
            latitude=h.latitude,
            longitude=h.longitude,
            incident_count=h.incident_count,
            observation_count=h.observation_count,
            independent_report_count=h.independent_report_count,
            verified_count=h.verified_count,
            unverified_count=h.unverified_count,
            severity=h.severity,
            verification_status=h.verification_status,
            first_reported_at=h.first_reported_at,
            last_reported_at=h.last_reported_at,
        )
        for h in summaries
    ]
    rows.sort(key=lambda r: (-r.independent_report_count, r.hotspot_id))
    return HotspotListOut(count=len(rows), hotspots=rows)
