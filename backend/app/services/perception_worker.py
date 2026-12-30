"""
Road-damage perception worker.

A single background thread turns camera frames into recorded incidents:

    CameraService.latest()  ->  frame selection (every Nth frame)
        -> RoadDamageDetector.detect()  ->  TemporalConfirmer.update()
        -> GPS check against the latest vehicle position
        -> EvidenceStore.save() (only for recorded observations)
        -> incident_service.record_observation()  (its own DB session)

Design points:

* The worker runs on its own thread. FastAPI handlers never call the model.
* Frames are taken only as the newest frame, so a slow model never builds a
  backlog. A frame that is older than the last one processed is skipped.
* Only every ``camera_inference_every_n``-th frame goes through the model.
* Inference errors are caught and reported in the status. They never stop the
  application.
* The vehicle position is the latest one the browser sent. Positions older than
  the configured age are rejected inside ``incident_service``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.services import hotspot_service, incident_service
from app.services.camera_service import CameraService
from app.database.models import RideSession
from app.services.evidence_service import EvidenceError, EvidenceStore
from app.services.incident_service import IncidentError, VehiclePosition
from app.services.observation_service import ConfirmedObservation, TemporalConfirmer
from app.services.road_damage_model import ModelError, RoadDamageDetector

logger = logging.getLogger(__name__)

RECENT_EVENTS = 50


@dataclass
class WorkerStats:
    frames_seen: int = 0
    frames_inferred: int = 0
    detections_last_frame: int = 0
    observations_confirmed: int = 0
    incidents_recorded: int = 0
    observations_rejected: int = 0
    inference_errors: int = 0
    last_inference_ms: float | None = None
    inference_fps: float | None = None
    last_error: str | None = None


@dataclass(frozen=True)
class PerceptionEvent:
    """A recent road-damage event, shown in the API and frontend. Holds no file paths."""

    class_name: str
    confidence: float
    box: tuple[float, float, float, float]
    observed_at: str  # ISO 8601, UTC
    recorded: bool
    reason: str | None
    incident_id: int | None
    evidence_filename: str | None


@dataclass
class PerceptionWorker:
    settings: Settings
    camera: CameraService
    detector: RoadDamageDetector
    session_factory: sessionmaker[Session]
    evidence: EvidenceStore
    confirmer: TemporalConfirmer
    clock: Callable[[], float] = time.monotonic
    _position: VehiclePosition | None = None
    _ride_session_id: int | None = None
    _position_lock: threading.Lock = field(default_factory=threading.Lock)
    _stats_lock: threading.Lock = field(default_factory=threading.Lock)
    _events: deque = field(default_factory=lambda: deque(maxlen=RECENT_EVENTS))
    _detections: list = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None
    stats: WorkerStats = field(default_factory=WorkerStats)

    # ----- vehicle position (provided by the browser's GPS) -----

    def set_position(self, position: VehiclePosition | None, ride_session_id: int | None) -> None:
        with self._position_lock:
            self._position = position
            self._ride_session_id = ride_session_id

    def _current_position(self) -> tuple[VehiclePosition | None, int | None]:
        with self._position_lock:
            return self._position, self._ride_session_id

    # ----- lifecycle -----

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="road-damage-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
        self._thread = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ----- results for the API -----

    def recent_events(self, limit: int = 20) -> list[PerceptionEvent]:
        with self._stats_lock:
            return list(self._events)[-limit:][::-1]

    def current_detections(self) -> list[dict[str, Any]]:
        with self._stats_lock:
            return list(self._detections)

    def snapshot_stats(self) -> WorkerStats:
        with self._stats_lock:
            return WorkerStats(**self.stats.__dict__)

    # ----- processing -----

    def _run(self) -> None:
        last_sequence = -1
        processed_times: deque[float] = deque(maxlen=30)
        frame_index = 0
        while not self._stop.is_set():
            frame = self.camera.latest()
            if frame is None or frame.sequence == last_sequence:
                self._stop.wait(0.02)
                continue
            last_sequence = frame.sequence
            frame_index += 1
            with self._stats_lock:
                self.stats.frames_seen += 1

            if frame_index % self.settings.camera_inference_every_n != 0:
                continue

            try:
                started = self.clock()
                detections = self.detector.detect(frame.image)
                elapsed = self.clock() - started
            except ModelError as exc:
                with self._stats_lock:
                    self.stats.inference_errors += 1
                    self.stats.last_error = str(exc)
                self._stop.wait(0.5)
                continue
            except Exception:
                logger.exception("Unexpected road-damage inference error")
                with self._stats_lock:
                    self.stats.inference_errors += 1
                    self.stats.last_error = "Inference failed for a frame."
                self._stop.wait(0.5)
                continue

            processed_times.append(self.clock())
            fps = None
            if len(processed_times) >= 2:
                span = processed_times[-1] - processed_times[0]
                fps = round((len(processed_times) - 1) / span, 2) if span > 0 else None

            with self._stats_lock:
                self.stats.frames_inferred += 1
                self.stats.detections_last_frame = len(detections)
                self.stats.last_inference_ms = round(elapsed * 1000, 1)
                self.stats.inference_fps = fps
                self._detections = [
                    {
                        "class_name": d.class_name,
                        "class_id": d.class_id,
                        "confidence": round(d.confidence, 3),
                        "box": [round(d.box.x1, 1), round(d.box.y1, 1), round(d.box.x2, 1), round(d.box.y2, 1)],
                        "model_id": d.model_id,
                        "frame_sequence": frame.sequence,
                        "observed_at": _iso(frame.captured_at),
                    }
                    for d in detections
                ]

            confirmed = self.confirmer.update(detections, now=self.clock())
            for obs in confirmed:
                self._handle_observation(obs, frame.image, frame.captured_at)

    def _handle_observation(self, obs: ConfirmedObservation, image: Any, captured_at: float) -> None:
        with self._stats_lock:
            self.stats.observations_confirmed += 1
        observed = datetime.fromtimestamp(captured_at, tz=timezone.utc).replace(tzinfo=None)
        position, ride_id = self._current_position()

        reason = incident_service.evaluate_position(position, self.settings, observed)
        if reason is not None:
            self._record_event(obs, recorded=False, reason=reason, incident_id=None, evidence=None, when=observed)
            with self._stats_lock:
                self.stats.observations_rejected += 1
            return

        evidence_name: str | None = None
        try:
            evidence_name = self.evidence.save(image)
        except EvidenceError as exc:
            # Evidence is optional: record the observation without an image rather than lose it.
            logger.warning("Evidence not saved: %s", exc)

        db = self.session_factory()
        try:
            resolved_ride_id = ride_id
            if resolved_ride_id is not None and db.get(RideSession, resolved_ride_id) is None:
                resolved_ride_id = incident_service.active_ride_id(db)
            result = incident_service.record_observation(
                db,
                self.settings,
                obs,
                position,
                resolved_ride_id,
                evidence_name,
                now=observed,
            )
            hotspot_service.rebuild_hotspots(db, self.settings)
            db.commit()
        except IncidentError as exc:
            db.rollback()
            self.evidence.delete_local(evidence_name)
            self._record_event(obs, recorded=False, reason=str(exc), incident_id=None, evidence=None, when=observed)
            with self._stats_lock:
                self.stats.observations_rejected += 1
            return
        except Exception:
            db.rollback()
            self.evidence.delete_local(evidence_name)
            logger.exception("Could not record road incident")
            with self._stats_lock:
                self.stats.last_error = "An observation could not be saved."
            return
        finally:
            db.close()

        with self._stats_lock:
            self.stats.incidents_recorded += 1
        self._record_event(
            obs, recorded=True, reason=None, incident_id=result.incident_id, evidence=evidence_name, when=observed
        )

    def _record_event(
        self,
        obs: ConfirmedObservation,
        recorded: bool,
        reason: str | None,
        incident_id: int | None,
        evidence: str | None,
        when: datetime,
    ) -> None:
        event = PerceptionEvent(
            class_name=obs.class_name,
            confidence=round(obs.confidence, 3),
            box=tuple(round(v, 1) for v in obs.box),  # type: ignore[arg-type]
            observed_at=when.replace(tzinfo=timezone.utc).isoformat(),
            recorded=recorded,
            reason=reason,
            incident_id=incident_id,
            evidence_filename=evidence,
        )
        with self._stats_lock:
            self._events.append(event)


def _iso(epoch_seconds: float) -> str:
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).isoformat()
