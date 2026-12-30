"""
Evidence images for confirmed road-damage observations.

Only a single JPEG per confirmed observation is saved. Continuous video is never
stored. Files are named with a random token, so names never collide and no file
is overwritten. Clients receive only the evidence filename, never the full
filesystem path, and the evidence folder is not served by any public route.

Retention: when the folder holds more than ``evidence_max_files`` images, the
oldest are deleted first. This keeps storage bounded.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

_FILENAME_RE = re.compile(r"^[a-f0-9]{24}\.jpg$")


class EvidenceError(RuntimeError):
    """Raised when an evidence image cannot be saved. Messages are user-safe."""


class EvidenceStore:
    def __init__(self, settings: Settings) -> None:
        self._dir = settings.evidence_dir
        self._max_files = settings.evidence_max_files
        self._quality = settings.evidence_jpeg_quality
        self._url = settings.supabase_url.rstrip("/")
        self._key = settings.supabase_secret_key
        self._bucket = settings.supabase_bucket
        self._client = httpx.Client(timeout=20) if (self._url and self._key) else None
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="evidence-upload")

    def close(self) -> None:
        """Wait for queued uploads briefly and release the HTTP client."""
        self._executor.shutdown(wait=False, cancel_futures=False)
        if self._client is not None:
            self._client.close()

    def upload(self, filename: str, data: bytes) -> bool:
        """Copy one image to the private Supabase bucket. Returns False if off or failed."""
        if not (self._url and self._key):
            return False
        headers = {
            "apikey": self._key,
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "image/jpeg",
        }
        url = f"{self._url}/storage/v1/object/{self._bucket}/{filename}"
        try:
            client = self._client
            if client is None:
                response = httpx.post(url, headers=headers, content=data, timeout=20)
            else:
                response = client.post(url, headers=headers, content=data)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Cloud photo upload failed (%s); the local copy is kept", type(exc).__name__)
            return False
        return True

    @property
    def directory(self) -> Path:
        return self._dir

    def save(self, image: Any) -> str:
        """Write one BGR frame as a JPEG and return its filename.

        Raises:
            EvidenceError: If encoding or writing fails.
        """
        import cv2

        ok, buffer = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality])
        if not ok:
            raise EvidenceError("The evidence image could not be encoded.")
        return self.save_jpeg(buffer.tobytes())

    def save_jpeg(self, data: bytes) -> str:
        """Write already-encoded JPEG bytes and return the new filename."""
        self._dir.mkdir(parents=True, exist_ok=True)
        filename = f"{secrets.token_hex(12)}.jpg"
        path = self._dir / filename
        try:
            with open(path, "xb") as handle:  # 'x' refuses to overwrite an existing file
                handle.write(data)
        except OSError:
            logger.error("Could not write evidence image")
            raise EvidenceError("The evidence image could not be saved.") from None
        self.enforce_retention()
        # Upload in the bounded background pool so a slow network never stalls detection.
        if self._url and self._key:
            try:
                self._executor.submit(self.upload, filename, data)
            except RuntimeError:
                logger.warning("Cloud upload skipped during shutdown")
        return filename

    def delete_local(self, filename: str | None) -> None:
        """Best-effort removal of a local evidence file (e.g. after a DB rollback)."""
        if not filename or not _FILENAME_RE.match(filename):
            return
        try:
            (self._dir / filename).unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not delete rolled-back evidence file")

    def resolve(self, filename: str) -> Path | None:
        """Return the full path for a known evidence filename, or None.

        Only names matching the generated pattern are accepted, so this cannot be used to
        read arbitrary files.
        """
        if not _FILENAME_RE.match(filename or ""):
            return None
        path = self._dir / filename
        return path if path.is_file() else None

    def enforce_retention(self) -> int:
        """Delete the oldest images beyond the configured limit. Returns how many were removed."""
        if not self._dir.is_dir():
            return 0
        files = [p for p in self._dir.iterdir() if p.is_file() and _FILENAME_RE.match(p.name)]
        excess = len(files) - self._max_files
        if excess <= 0:
            return 0
        files.sort(key=lambda p: p.stat().st_mtime)
        removed = 0
        for path in files[:excess]:
            try:
                os.remove(path)
                removed += 1
            except OSError:
                logger.warning("Could not remove old evidence file")
        return removed
