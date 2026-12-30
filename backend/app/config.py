"""
Application configuration for RoadGuard AI.

Settings are read from environment variables. ``backend/.env`` is used as an
optional local override file. Secrets must never be hardcoded in this module;
see ``backend/.env.example`` for the supported variables.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"

# Fixed identity of the application. These are not environment-specific.
APP_NAME = "RoadGuard AI"
APP_VERSION = "0.6.0"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or ``backend/.env``."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "testing", "production"] = "development"
    database_path: Path = PROJECT_ROOT / "data" / "roadguard.db"
    # Cloud Postgres connection string (e.g. Supabase). Empty means local SQLite.
    database_url: str = Field(default="", repr=False)
    # Cloud photo copies (Supabase Storage). Leave empty to keep photos local only.
    supabase_url: str = ""
    supabase_secret_key: str = Field(default="", repr=False)
    supabase_bucket: str = "evidence"
    # Lets a phone send detection reports. Empty disables the endpoint.
    report_token: str = Field(default="", repr=False)
    cors_origins: str = "http://localhost:5500,http://127.0.0.1:5500,https://localhost,capacitor://localhost"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Location search (OpenStreetMap Nominatim).
    # The public server is shared: keep the minimum interval at 1 second and
    # identify the application through the User-Agent and, ideally, a contact e-mail.
    nominatim_base_url: str = "https://nominatim.openstreetmap.org"
    nominatim_user_agent: str = "RoadGuardAI/0.2.0 (final-year project)"
    nominatim_contact_email: str | None = None
    nominatim_timeout_seconds: float = Field(default=8.0, gt=0, le=30)
    nominatim_min_interval_seconds: float = Field(default=1.0, ge=0, le=60)
    location_cache_ttl_seconds: int = Field(default=600, ge=0, le=86_400)
    location_cache_max_entries: int = Field(default=128, ge=1, le=10_000)

    # Driving routes (OSRM). Coordinates are sent as longitude,latitude.
    osrm_base_url: str = "https://router.project-osrm.org"
    osrm_profile: str = Field(default="driving", pattern=r"^[a-z]+$")
    osrm_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    route_cache_ttl_seconds: int = Field(default=300, ge=0, le=86_400)
    route_cache_max_entries: int = Field(default=64, ge=1, le=10_000)

    # Live traffic (TomTom). Optional: when no key is set the feature reports
    # "not configured" and the rest of the app works unchanged.
    tomtom_api_key: SecretStr | None = None
    tomtom_base_url: str = "https://api.tomtom.com"
    tomtom_timeout_seconds: float = Field(default=8.0, gt=0, le=30)
    traffic_cache_ttl_seconds: int = Field(default=120, ge=0, le=3600)
    traffic_cache_max_entries: int = Field(default=64, ge=1, le=10_000)
    traffic_sample_count: int = Field(default=12, ge=1, le=40)

    # Road data (OpenStreetMap via Overpass) and geometry rules.
    overpass_url: str = "https://overpass-api.de/api/interpreter"
    overpass_timeout_seconds: float = Field(default=20.0, gt=0, le=60)
    road_cache_ttl_seconds: int = Field(default=600, ge=0, le=86_400)
    road_cache_max_entries: int = Field(default=32, ge=1, le=10_000)
    geometry_sharp_bend_deg: float = Field(default=60.0, gt=0, le=180)
    geometry_bend_deg: float = Field(default=30.0, gt=0, le=180)
    geometry_min_bend_span_m: float = Field(default=25.0, gt=0, le=1000)
    geometry_junction_match_m: float = Field(default=30.0, gt=0, le=500)

    # Road-damage detection (SafeVixAI YOLOv8n pothole model). Optional.
    road_damage_enabled: bool = True
    road_damage_repo: str = "SafeVixAI/pothole-detector-yolov8n"
    road_damage_filename: str = "pothole.pt"
    road_damage_model_path: Path = PROJECT_ROOT / "models" / "road_damage" / "pothole.pt"
    road_damage_confidence: float = Field(default=0.35, ge=0.01, le=0.99)
    road_damage_image_size: int = Field(default=640, ge=320, le=1280)
    road_damage_device: str = Field(default="auto", pattern=r"^(auto|cpu|cuda:[0-9]+)$")

    # Camera input (USB/UVC webcam on the machine running the backend).
    camera_enabled: bool = False
    camera_device_index: int = Field(default=0, ge=0, le=16)
    camera_width: int = Field(default=640, ge=160, le=1920)
    camera_height: int = Field(default=480, ge=120, le=1080)
    camera_capture_fps: float = Field(default=10.0, gt=0, le=30)
    camera_inference_every_n: int = Field(default=3, ge=1, le=60)
    camera_reconnect_attempts: int = Field(default=5, ge=0, le=50)
    camera_reconnect_delay_seconds: float = Field(default=2.0, gt=0, le=60)
    camera_id: str = Field(default="front-camera", pattern=r"^[A-Za-z0-9_-]{1,64}$")

    # Temporal confirmation and incident rules.
    observation_min_frames: int = Field(default=3, ge=1, le=100)
    observation_window_seconds: float = Field(default=3.0, gt=0, le=60)
    observation_match_px: float = Field(default=80.0, gt=0, le=1000)
    observation_cooldown_seconds: float = Field(default=30.0, ge=0, le=3600)
    incident_match_radius_m: float = Field(default=25.0, gt=0, le=500)
    incident_match_window_hours: float = Field(default=72.0, gt=0, le=24 * 365)
    incident_min_confidence: float = Field(default=0.35, ge=0.01, le=0.99)
    incident_expiry_days: int = Field(default=90, ge=1, le=3650)
    hotspot_radius_m: float = Field(default=100.0, gt=0, le=2000)
    hotspot_min_reports: int = Field(default=2, ge=1, le=1000)
    gps_max_accuracy_m: float = Field(default=50.0, gt=0, le=1000)
    vehicle_position_max_age_seconds: float = Field(default=10.0, gt=0, le=120)

    # Evidence images (never raw video).
    evidence_dir: Path = PROJECT_ROOT / "data" / "evidence"
    evidence_max_files: int = Field(default=500, ge=1, le=100_000)
    evidence_jpeg_quality: int = Field(default=80, ge=30, le=95)

    # Administrative endpoints (camera control and incident verification).
    # Left empty, these endpoints refuse every request.
    admin_api_token: SecretStr | None = None

    # Narrow token for the browser's GPS feed. It allows only posting the vehicle's
    # own position: it cannot start the camera or verify incidents.
    vehicle_position_token: SecretStr | None = None

    @field_validator("database_path")
    @classmethod
    def resolve_database_path(cls, value: Path) -> Path:
        """Resolve a relative database path against the project root.

        This keeps the database location independent of the directory the
        server was started from.
        """
        if not value.is_absolute():
            value = PROJECT_ROOT / value
        return value

    @field_validator("nominatim_base_url")
    @classmethod
    def validate_nominatim_base_url(cls, value: str) -> str:
        """Require an http(s) URL and drop any trailing slash."""
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("NOMINATIM_BASE_URL must start with http:// or https://")
        return cleaned

    @field_validator("tomtom_base_url")
    @classmethod
    def validate_tomtom_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith("https://"):
            raise ValueError("TOMTOM_BASE_URL must start with https://")
        return cleaned

    @field_validator("tomtom_api_key", mode="before")
    @classmethod
    def blank_key_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("osrm_base_url", "overpass_url")
    @classmethod
    def validate_service_url(cls, value: str) -> str:
        """Require an http(s) URL and drop any trailing slash."""
        cleaned = value.strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("service URLs must start with http:// or https://")
        return cleaned

    @field_validator("geometry_bend_deg")
    @classmethod
    def bend_below_sharp(cls, value: float, info) -> float:
        """A MEDIUM bend threshold must not exceed the HIGH (sharp) one."""
        sharp = info.data.get("geometry_sharp_bend_deg", 60.0)
        if value > sharp:
            raise ValueError("GEOMETRY_BEND_DEG must not exceed GEOMETRY_SHARP_BEND_DEG")
        return value

    @field_validator("nominatim_user_agent")
    @classmethod
    def validate_nominatim_user_agent(cls, value: str) -> str:
        """Reject an empty User-Agent, which Nominatim's usage policy does not allow."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("NOMINATIM_USER_AGENT must not be empty")
        return cleaned

    @field_validator("admin_api_token", mode="before")
    @classmethod
    def blank_admin_token_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("vehicle_position_token", mode="before")
    @classmethod
    def blank_position_token_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("road_damage_model_path", "evidence_dir")
    @classmethod
    def resolve_relative_to_root(cls, value: Path) -> Path:
        """Resolve relative paths against the project root, not the working directory."""
        return value if value.is_absolute() else PROJECT_ROOT / value

    @field_validator("nominatim_contact_email", mode="before")
    @classmethod
    def empty_contact_email_is_none(cls, value: object) -> object:
        """Treat a blank NOMINATIM_CONTACT_EMAIL as not set."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        """Allowed CORS origins parsed from the comma-separated setting."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    """Return the cached application settings."""
    return Settings()
