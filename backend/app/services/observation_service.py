"""
Temporal confirmation of road-damage detections.

A single frame never becomes an observation. A detection is confirmed only when
the same class appears in enough frames inside a time window, close to the same
image position. Repeated frames of one continuous sighting therefore produce one
confirmed observation, never one per frame.

After confirmation, a cooldown for that class and image region stops the same
hazard being reported again while it stays in view.

This module works in image pixels only. It does not estimate real-world distance
and does not decide where the hazard is on the map.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from app.config import Settings
from app.services.road_damage_model import Detection

Box = tuple[float, float, float, float]


@dataclass
class _Track:
    key: int
    class_name: str
    class_id: int
    cx: float
    cy: float
    first_seen: float
    last_seen: float
    frame_hits: int = 0
    best_confidence: float = 0.0
    best_box: Box = (0.0, 0.0, 0.0, 0.0)
    confirmed: bool = False


@dataclass(frozen=True)
class ConfirmedObservation:
    """A hazard seen across enough frames to record as one observation."""

    class_name: str
    class_id: int
    confidence: float  # highest confidence among the track's frames
    box: Box  # pixel box from the highest-confidence frame
    first_seen: float  # seconds, monotonic clock supplied by the caller
    last_seen: float
    frame_hits: int
    model_id: str
    track_key: int


@dataclass
class TemporalConfirmer:
    """Tracks detections over frames and emits each hazard once when it is confirmed.

    Matching is by class name and the distance between box centres in pixels, a
    simple nearest-centre match. It separates a stationary hazard's repeated
    frames from other hazards; it is not a full multi-object tracker.

    Not thread-safe: use from one inference worker only.
    """

    model_id: str
    min_frames: int
    window_seconds: float
    match_px: float
    cooldown_seconds: float
    _tracks: list[_Track] = field(default_factory=list)
    _cooldowns: list[tuple[str, float, float, float]] = field(default_factory=list)  # class, cx, cy, until
    _next_key: int = 1

    @classmethod
    def from_settings(cls, settings: Settings) -> TemporalConfirmer:
        return cls(
            model_id="SafeVixAI/pothole-detector-yolov8n",
            min_frames=settings.observation_min_frames,
            window_seconds=settings.observation_window_seconds,
            match_px=settings.observation_match_px,
            cooldown_seconds=settings.observation_cooldown_seconds,
        )

    def update(self, detections: list[Detection], now: float) -> list[ConfirmedObservation]:
        """Feed one frame's detections at time ``now``. Returns observations confirmed now."""
        self._drop_stale(now)
        used: set[int] = set()

        for det in detections:
            cx, cy = _centre(det.box.x1, det.box.y1, det.box.x2, det.box.y2)
            if self._in_cooldown(det.class_name, cx, cy, now):
                continue
            track = self._nearest(det.class_name, cx, cy, used)
            if track is None:
                track = _Track(
                    key=self._next_key,
                    class_name=det.class_name,
                    class_id=det.class_id,
                    cx=cx,
                    cy=cy,
                    first_seen=now,
                    last_seen=now,
                )
                self._next_key += 1
                self._tracks.append(track)
            track.cx, track.cy = cx, cy
            track.last_seen = now
            track.frame_hits += 1
            used.add(track.key)
            if det.confidence > track.best_confidence:
                track.best_confidence = det.confidence
                track.best_box = (det.box.x1, det.box.y1, det.box.x2, det.box.y2)

        confirmed: list[ConfirmedObservation] = []
        for track in self._tracks:
            if track.confirmed or track.frame_hits < self.min_frames:
                continue
            if track.last_seen - track.first_seen > self.window_seconds:
                # Too spread out in time to be one steady sighting; stop tracking it.
                track.confirmed = True
                continue
            track.confirmed = True
            confirmed.append(
                ConfirmedObservation(
                    class_name=track.class_name,
                    class_id=track.class_id,
                    confidence=track.best_confidence,
                    box=track.best_box,
                    first_seen=track.first_seen,
                    last_seen=track.last_seen,
                    frame_hits=track.frame_hits,
                    model_id=self.model_id,
                    track_key=track.key,
                )
            )
            self._cooldowns.append((track.class_name, track.cx, track.cy, now + self.cooldown_seconds))
        return confirmed

    def _nearest(self, class_name: str, cx: float, cy: float, used: set[int]) -> _Track | None:
        best: _Track | None = None
        best_d = self.match_px
        for track in self._tracks:
            if track.class_name != class_name or track.key in used or track.confirmed:
                continue
            d = math.hypot(track.cx - cx, track.cy - cy)
            if d <= best_d:
                best, best_d = track, d
        return best

    def _in_cooldown(self, class_name: str, cx: float, cy: float, now: float) -> bool:
        return any(
            name == class_name and until > now and math.hypot(px - cx, py - cy) <= self.match_px
            for name, px, py, until in self._cooldowns
        )

    def _drop_stale(self, now: float) -> None:
        """Forget tracks not seen within the window, and cooldowns that have passed."""
        self._tracks = [t for t in self._tracks if now - t.last_seen <= self.window_seconds]
        self._cooldowns = [c for c in self._cooldowns if c[3] > now]


def _centre(x1: float, y1: float, x2: float, y2: float) -> tuple[float, float]:
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)
