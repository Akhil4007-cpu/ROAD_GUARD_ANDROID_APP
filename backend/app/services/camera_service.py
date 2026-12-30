"""
Camera input for RoadGuard AI.

The capture loop runs on its own thread. It reads frames from a ``FrameSource``
(OpenCV for a USB/UVC webcam, or a fake one in tests) and keeps only the latest
frame. A slow consumer therefore never builds up a backlog of old frames.

Camera hardware is opened only when the camera is started through the admin API
or when ``CAMERA_ENABLED`` is set. Nothing touches hardware at import time.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.config import Settings

logger = logging.getLogger(__name__)

CameraStatus = Literal["stopped", "starting", "running", "reconnecting", "disconnected", "error"]


class CameraError(RuntimeError):
    """Raised when the camera cannot be started. Messages are user-safe."""


class FrameSource(Protocol):
    """Anything that yields BGR frames. OpenCV's VideoCapture is adapted to this."""

    def open(self) -> None: ...
    def read(self) -> Any | None: ...
    def close(self) -> None: ...


class OpenCVFrameSource:
    """USB/UVC camera through OpenCV. Imports cv2 lazily so tests never need it."""

    def __init__(self, device_index: int, width: int, height: int, fps: float) -> None:
        self._device_index = device_index
        self._width = width
        self._height = height
        self._fps = fps
        self._capture: Any = None

    def open(self) -> None:
        import cv2

        capture = cv2.VideoCapture(self._device_index)
        if not capture.isOpened():
            capture.release()
            raise CameraError(f"Camera device {self._device_index} could not be opened.")
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, self._width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self._height)
        capture.set(cv2.CAP_PROP_FPS, self._fps)
        # Keep the driver buffer short so frames are fresh.
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        self._capture = capture

    def read(self) -> Any | None:
        if self._capture is None:
            return None
        ok, frame = self._capture.read()
        return frame if ok else None

    def close(self) -> None:
        if self._capture is not None:
            self._capture.release()
            self._capture = None


@dataclass(frozen=True)
class Frame:
    """The latest captured frame with its capture time and sequence number."""

    image: Any
    captured_at: float  # time.time(), UTC epoch seconds
    sequence: int


class CameraService:
    """Owns the capture thread and exposes the latest frame.

    Thread-safe. ``latest()`` returns the newest frame without copying it.
    Old frames are replaced, never queued.
    """

    def __init__(
        self,
        settings: Settings,
        source_factory: Callable[[], FrameSource] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._source_factory = source_factory or self._default_source
        self._sleep = sleep
        self._interruptible_sleep = sleep is time.sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._frame: Frame | None = None
        self._sequence = 0
        self._status: CameraStatus = "stopped"
        self._message = "Camera is stopped."
        self._reconnect_attempts = 0

    def _default_source(self) -> FrameSource:
        return OpenCVFrameSource(
            self._settings.camera_device_index,
            self._settings.camera_width,
            self._settings.camera_height,
            self._settings.camera_capture_fps,
        )

    # ----- status -----

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self._status,
                "message": self._message,
                "device_index": self._settings.camera_device_index,
                "width": self._settings.camera_width,
                "height": self._settings.camera_height,
                "capture_fps": self._settings.camera_capture_fps,
                "frames_captured": self._sequence,
                "reconnect_attempts": self._reconnect_attempts,
            }

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._status in ("running", "reconnecting", "starting")

    def latest(self) -> Frame | None:
        with self._lock:
            return self._frame

    def _set_status(self, status: CameraStatus, message: str) -> None:
        with self._lock:
            self._status = status
            self._message = message

    # ----- lifecycle -----

    def start(self) -> None:
        """Start the capture thread. Idempotent: a second call while running does nothing.

        Raises:
            CameraError: If the camera cannot be opened on the first attempt.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._status = "starting"
            self._message = "Opening the camera."

        source = self._source_factory()
        try:
            source.open()
        except CameraError:
            self._set_status("error", "The camera could not be opened. Check that it is connected.")
            raise
        except Exception as exc:
            logger.error("Camera open failed: %s", type(exc).__name__)
            self._set_status("error", "The camera could not be opened. Check that it is connected.")
            raise CameraError("The camera could not be opened. Check that it is connected.") from None

        self._set_status("running", "Camera is capturing.")
        self._thread = threading.Thread(target=self._run, args=(source,), name="camera-capture", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop capture and release the device. Safe to call when already stopped."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)
        self._thread = None
        with self._lock:
            self._frame = None
            self._status = "stopped"
            self._message = "Camera is stopped."

    def _run(self, source: FrameSource) -> None:
        """Capture loop. Reconnects with a bounded number of attempts after a failure."""
        interval = 1.0 / self._settings.camera_capture_fps
        source_ok = True
        try:
            while not self._stop.is_set():
                started = self._clock()
                frame_image = None
                try:
                    frame_image = source.read() if source_ok else None
                except Exception as exc:
                    logger.warning("Camera read failed: %s", type(exc).__name__)
                    frame_image = None

                if frame_image is not None:
                    with self._lock:
                        self._sequence += 1
                        self._frame = Frame(image=frame_image, captured_at=started, sequence=self._sequence)
                        self._reconnect_attempts = 0
                        if self._status != "running":
                            self._status = "running"
                            self._message = "Camera is capturing."
                    source_ok = True
                else:
                    source_ok = False
                    recovered = self._recover(source)
                    if recovered is None:
                        return  # Stop requested or attempts exhausted.
                    source = recovered
                    source_ok = True

                elapsed = self._clock() - started
                remaining = interval - elapsed
                if remaining > 0:
                    if self._interruptible_sleep:
                        self._stop.wait(remaining)
                    else:
                        self._sleep(remaining)
        finally:
            try:
                source.close()
            except Exception:
                logger.debug("Camera close raised", exc_info=True)

    def _recover(self, source: FrameSource) -> FrameSource | None:
        """Try to reopen the camera with bounded retries. Returns the new source, or None to give up."""
        max_attempts = self._settings.camera_reconnect_attempts
        for attempt in range(1, max_attempts + 1):
            if self._stop.is_set():
                return None
            self._set_status("reconnecting", f"Camera disconnected. Reconnecting (attempt {attempt} of {max_attempts}).")
            with self._lock:
                self._reconnect_attempts = attempt
            try:
                source.close()
            except Exception:
                pass
            if self._interruptible_sleep:
                self._stop.wait(self._settings.camera_reconnect_delay_seconds)
            else:
                self._sleep(self._settings.camera_reconnect_delay_seconds)
            if self._stop.is_set():
                return None
            fresh = self._source_factory()
            try:
                fresh.open()
            except Exception:
                logger.info("Camera reconnect attempt %d failed", attempt)
                continue
            self._set_status("running", "Camera reconnected.")
            return fresh

        self._set_status(
            "disconnected",
            "The camera is disconnected and could not be reconnected. Start it again to retry.",
        )
        return None
