"""Reports from on-device detection. The phone runs the model and sends one photo."""

from __future__ import annotations

import base64
import binascii
import hmac
import time
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.services import incident_service, ride_service
from app.services.observation_service import ConfirmedObservation

router = APIRouter(prefix="/api/road-damage", tags=["road-damage"])

MIN_GAP_SECONDS = 3.0


class PhoneReportIn(BaseModel):
    class_name: Literal["pothole", "crack", "manhole"]
    confidence: float = Field(ge=0, le=1)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float = Field(ge=0)
    fix_age_s: float = Field(ge=0, le=3600)
    photo_base64: str = Field(max_length=600_000)


@router.post("/phone-reports", status_code=201)
def create_phone_report(payload: PhoneReportIn, request: Request, x_report_token: str = Header(default="")) -> dict:
    """Store one report as unverified. Requires REPORT_TOKEN."""
    state = request.app.state
    settings = state.settings
    if not settings.report_token:
        raise HTTPException(503, "Phone reporting is disabled: REPORT_TOKEN is not set.")
    if not hmac.compare_digest(x_report_token.encode(), settings.report_token.encode()):
        raise HTTPException(401, "A valid report token is required.")
    if time.monotonic() - getattr(state, "last_phone_report", -MIN_GAP_SECONDS) < MIN_GAP_SECONDS:
        raise HTTPException(429, "Reports are arriving too quickly.")
    try:
        photo = base64.b64decode(payload.photo_base64, validate=True)
    except (binascii.Error, ValueError):
        photo = b""
    if not photo.startswith(b"\xff\xd8\xff"):
        raise HTTPException(422, "The photo must be a JPEG.")

    now = incident_service.utcnow()
    position = incident_service.VehiclePosition(
        payload.latitude, payload.longitude, payload.accuracy_m, None, now - timedelta(seconds=payload.fix_age_s)
    )
    reason = incident_service.evaluate_position(position, settings, now)
    if reason is None and payload.confidence < settings.incident_min_confidence:
        reason = "Detection confidence is below the incident threshold."
    if reason is not None:
        raise HTTPException(422, reason)

    observation = ConfirmedObservation(
        class_name=payload.class_name,
        class_id=["pothole", "crack", "manhole"].index(payload.class_name),
        confidence=payload.confidence,
        box=(0, 0, 0, 0),
        first_seen=0,
        last_seen=0,
        frame_hits=3,
        model_id="phone-onnx",
        track_key=0,
    )
    with state.session_factory() as db:
        ride = ride_service.get_active_session(db)
        filename = state.photo_store.save_jpeg(photo)
        result = incident_service.record_observation(
            db, settings, observation, position, ride.id if ride else None, filename, now=now
        )
        db.commit()
    state.last_phone_report = time.monotonic()
    return {"incident_id": result.incident_id, "created": result.created, "status": result.status}
