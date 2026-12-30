"""Upload one tiny test image to check the Supabase Storage settings."""

import base64
import secrets

from app.config import Settings
from app.services.evidence_service import EvidenceStore

JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////"
    "////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="
)
name = f"{secrets.token_hex(12)}.jpg"
ok = EvidenceStore(Settings()).upload(name, JPEG)
print(f"Uploaded {name}" if ok else "Upload failed or cloud settings are empty")
