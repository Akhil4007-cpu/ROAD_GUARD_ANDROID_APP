"""
Road-damage model management and inference for the SafeVixAI YOLOv8n checkpoint.

Responsibilities are kept apart:

* ``RoadDamageModelManager`` decides where the checkpoint lives, downloads it
  once when it is missing, and verifies the file. It never downloads on
  start-up.
* ``RoadDamageDetector`` loads the checkpoint once, checks its class names
  against the expected mapping, runs inference and returns plain results.

The detector never assigns a class name it cannot verify: if ``model.names``
does not match the expected mapping, the model is marked unavailable.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.config import Settings

logger = logging.getLogger(__name__)

# Class mapping for the SafeVixAI checkpoint, from its model card (nc: 3).
# Verified against model.names when the checkpoint loads.
EXPECTED_CLASS_NAMES: dict[int, str] = {0: "pothole", 1: "crack", 2: "manhole"}
MODEL_IDENTIFIER = "SafeVixAI/pothole-detector-yolov8n"

ModelStatus = Literal["disabled", "missing", "downloading", "ready", "error"]

MIN_WEIGHTS_BYTES = 1_000_000  # The real checkpoint is about 6 MB; anything smaller is suspect.


class ModelError(RuntimeError):
    """Raised when the road-damage model cannot be obtained or used. Messages are user-safe."""


@dataclass(frozen=True)
class Box:
    """Bounding box in pixel coordinates of the input frame."""

    x1: float
    y1: float
    x2: float
    y2: float


@dataclass(frozen=True)
class Detection:
    """One road-damage detection from one frame."""

    class_name: str
    class_id: int
    confidence: float
    box: Box
    model_id: str = MODEL_IDENTIFIER


@dataclass
class ModelState:
    status: ModelStatus
    message: str
    class_names: dict[int, str] = field(default_factory=dict)


class RoadDamageModelManager:
    """Locate, download and verify the checkpoint file."""

    def __init__(self, settings: Settings, downloader: Any | None = None) -> None:
        self._settings = settings
        # Injected in tests so no network is contacted.
        self._downloader = downloader or _default_downloader
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._settings.road_damage_model_path

    def ensure_weights(self) -> Path:
        """Return a verified local checkpoint path, downloading it only if it is missing.

        Raises:
            ModelError: If the file is missing and cannot be downloaded, or the result is invalid.
        """
        with self._lock:
            if _is_valid_file(self.path):
                return self.path
            if self.path.exists():
                logger.warning("Road-damage weights at %s are empty or too small; re-downloading", self.path)
                self.path.unlink(missing_ok=True)

            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                downloaded = Path(
                    self._downloader(
                        self._settings.road_damage_repo,
                        self._settings.road_damage_filename,
                        self.path.parent,
                    )
                )
            except Exception as exc:  # network, auth or storage failure
                logger.error("Could not download road-damage weights: %s", type(exc).__name__)
                raise ModelError(
                    "The road-damage model could not be downloaded. Check the network connection "
                    "or place the checkpoint at the configured model path."
                ) from None

            if downloaded.resolve() != self.path.resolve():
                # Copy the cached file into the configured location.
                self.path.write_bytes(downloaded.read_bytes())
            if not _is_valid_file(self.path):
                raise ModelError("The downloaded road-damage model file is empty or incomplete.")
            logger.info("Road-damage weights stored at %s", self.path)
            return self.path


def _default_downloader(repo_id: str, filename: str, local_dir: Path) -> str:
    """Download one file with huggingface_hub, the only network call in this module."""
    from huggingface_hub import hf_hub_download

    return hf_hub_download(repo_id=repo_id, filename=filename, local_dir=str(local_dir))


def _is_valid_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size >= MIN_WEIGHTS_BYTES
    except OSError:
        return False


class RoadDamageDetector:
    """Loads the checkpoint once and runs inference on single frames."""

    def __init__(self, settings: Settings, manager: RoadDamageModelManager | None = None) -> None:
        self._settings = settings
        self._manager = manager or RoadDamageModelManager(settings)
        self._model: Any = None
        self._device: str = "cpu"
        self._state = ModelState(
            status="disabled" if not settings.road_damage_enabled else "missing",
            message="Road-damage detection is disabled." if not settings.road_damage_enabled
            else "The road-damage model has not been loaded yet.",
        )
        self._load_lock = threading.Lock()

    @property
    def state(self) -> ModelState:
        return self._state

    @property
    def model_id(self) -> str:
        return MODEL_IDENTIFIER

    def load(self) -> ModelState:
        """Download if needed, then load the checkpoint once. Never raises; reports status instead."""
        if not self._settings.road_damage_enabled:
            return self._state
        with self._load_lock:
            if self._model is not None:
                return self._state
            try:
                weights = self._manager.ensure_weights()
            except ModelError as exc:
                self._state = ModelState(status="error", message=str(exc))
                return self._state
            try:
                model = _load_yolo(weights)
            except Exception as exc:
                logger.error("Road-damage model failed to load: %s", type(exc).__name__)
                self._state = ModelState(
                    status="error",
                    message="The road-damage model file could not be loaded.",
                )
                return self._state

            names = _normalise_names(getattr(model, "names", None))
            if names != EXPECTED_CLASS_NAMES:
                logger.error("Road-damage model classes do not match the expected mapping: %s", names)
                self._state = ModelState(
                    status="error",
                    message="The road-damage model classes do not match the expected pothole, crack and manhole mapping.",
                    class_names=names,
                )
                return self._state

            self._device = resolve_device(self._settings.road_damage_device)
            self._model = model
            self._state = ModelState(
                status="ready",
                message=f"Road-damage model loaded on {self._device}.",
                class_names=names,
            )
            logger.info("Road-damage model ready on %s", self._device)
            return self._state

    def detect(self, frame: Any) -> list[Detection]:
        """Run inference on one BGR frame and return detections above the configured threshold.

        Raises:
            ModelError: If the model is not loaded or inference fails.
        """
        if self._model is None:
            raise ModelError("The road-damage model is not loaded.")
        try:
            results = self._model.predict(
                frame,
                imgsz=self._settings.road_damage_image_size,
                conf=self._settings.road_damage_confidence,
                device=self._device,
                verbose=False,
            )
        except Exception as exc:
            logger.error("Road-damage inference failed: %s", type(exc).__name__)
            raise ModelError("Road-damage inference failed for this frame.") from None
        return parse_detections(results, self._state.class_names, self._settings.road_damage_confidence)


def resolve_device(requested: str) -> str:
    """Pick the inference device. ``auto`` uses CUDA only when torch reports it; otherwise CPU."""
    if requested != "auto":
        return requested
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda:0"
    except Exception:  # torch missing or broken: CPU is always available
        pass
    return "cpu"


def _load_yolo(weights: Path) -> Any:
    from ultralytics import YOLO

    return YOLO(str(weights))


def _normalise_names(raw: Any) -> dict[int, str]:
    """Convert model.names (dict or list) to ``{int: str}``."""
    if isinstance(raw, dict):
        return {int(k): str(v) for k, v in raw.items()}
    if isinstance(raw, (list, tuple)):
        return {i: str(v) for i, v in enumerate(raw)}
    return {}


def parse_detections(results: Any, class_names: dict[int, str], min_confidence: float) -> list[Detection]:
    """Turn Ultralytics results into ``Detection`` objects.

    Boxes with an unknown class ID, a non-finite confidence or coordinates, or a
    confidence below ``min_confidence`` are dropped. Nothing is guessed.
    """
    detections: list[Detection] = []
    for result in results or []:
        boxes = getattr(result, "boxes", None)
        if boxes is None:
            continue
        for cls_t, conf_t, xyxy_t in zip(boxes.cls.tolist(), boxes.conf.tolist(), boxes.xyxy.tolist()):
            class_id = int(cls_t)
            name = class_names.get(class_id)
            if name is None:
                continue
            if not math.isfinite(conf_t) or conf_t < min_confidence:
                continue
            x1, y1, x2, y2 = (float(v) for v in xyxy_t)
            if not all(math.isfinite(v) for v in (x1, y1, x2, y2)) or x2 <= x1 or y2 <= y1:
                continue
            detections.append(
                Detection(
                    class_name=name,
                    class_id=class_id,
                    confidence=float(conf_t),
                    box=Box(x1, y1, x2, y2),
                )
            )
    return detections
