"""Reports from on-device detection. The phone runs the model and sends one photo."""

from __future__ import annotations

import base64
import binascii
import hmac
import logging
import threading
import time
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.database.models import RideSession
from app.services import hotspot_service, incident_service, ride_service
from app.services.evidence_service import EvidenceError
from app.services.observation_service import ConfirmedObservation

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/road-damage", tags=["road-damage"])

MIN_GAP_SECONDS = 2.0
_rate_lock = threading.Lock()


class PhoneReportIn(BaseModel):
    class_name: Literal["pothole", "crack", "manhole"]
    confidence: float = Field(ge=0, le=1)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float = Field(ge=0)
    fix_age_s: float = Field(ge=0, le=3600)
    photo_base64: str = Field(max_length=600_000)
    ride_session_id: int | None = Field(default=None, ge=1)
    frame_hits: int = Field(default=2, ge=1, le=100)


def _validate_and_strip_jpeg(data: bytes) -> bytes | None:
    """Confirm the payload is a decodable JPEG and strip any EXIF metadata when OpenCV is available."""
    if not data.startswith(b"\xff\xd8\xff"):
        return None
    try:
        import cv2
        import numpy as np
    except Exception:
        return data
    arr = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        return None
    ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    return encoded.tobytes() if ok else data


def _check_rate_limit(state, client_key: str) -> bool:
    """Thread-safe per-client minimum gap check. Reserves the slot immediately when allowed."""
    now_mono = time.monotonic()
    with _rate_lock:
        buckets: dict[str, float] = getattr(state, "phone_report_times", None)
        if buckets is None:
            buckets = {}
            state.phone_report_times = buckets
        last = buckets.get(client_key, -MIN_GAP_SECONDS)
        if now_mono - last < MIN_GAP_SECONDS:
            return False
        buckets[client_key] = now_mono
        if len(buckets) > 256:
            cutoff = now_mono - 60.0
            for k in [k for k, v in buckets.items() if v < cutoff]:
                del buckets[k]
        return True


@router.post("/phone-reports", status_code=201)
def create_phone_report(payload: PhoneReportIn, request: Request, x_report_token: str = Header(default="")) -> dict:
    """Store one report as unverified. Requires REPORT_TOKEN."""
    state = request.app.state
    settings = state.settings
    if not settings.report_token:
        raise HTTPException(503, "Phone reporting is disabled: REPORT_TOKEN is not set.")
    if not hmac.compare_digest(x_report_token.encode(), settings.report_token.encode()):
        raise HTTPException(401, "A valid report token is required.")

    client_key = request.client.host if request.client else "unknown"
    if not _check_rate_limit(state, client_key):
        raise HTTPException(429, "Reports are arriving too quickly.")

    try:
        raw_photo = base64.b64decode(payload.photo_base64, validate=True)
    except (binascii.Error, ValueError):
        raw_photo = b""
    photo = _validate_and_strip_jpeg(raw_photo)
    if photo is None:
        raise HTTPException(422, "The photo must be a valid JPEG.")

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
        frame_hits=payload.frame_hits,
        model_id="phone-onnx",
        track_key=0,
    )

    filename: str | None = None
    try:
        with state.session_factory() as db:
            ride_id: int | None = None
            if payload.ride_session_id is not None:
                ride_row = db.get(RideSession, payload.ride_session_id)
                if ride_row is not None and ride_row.status == "active":
                    ride_id = ride_row.id
            if ride_id is None:
                ride = ride_service.get_active_session(db)
                ride_id = ride.id if ride else None

            try:
                filename = state.photo_store.save_jpeg(photo)
            except EvidenceError as exc:
                logger.warning("Phone report evidence not saved locally: %s", exc)
                filename = None

            result = incident_service.record_observation(
                db,
                settings,
                observation,
                position,
                ride_id,
                filename,
                now=now,
                camera_id="phone-onnx",
            )
            hotspot_service.rebuild_hotspots(db, settings)
            db.commit()
    except Exception:
        state.photo_store.delete_local(filename)
        raise

    return {
        "incident_id": result.incident_id,
        "observation_id": result.observation_id,
        "created": result.created,
        "status": result.status,
        "has_evidence": filename is not None,
    }
