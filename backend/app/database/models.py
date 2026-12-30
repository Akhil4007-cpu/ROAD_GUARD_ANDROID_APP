"""
SQLAlchemy ORM models for RoadGuard AI.

Timestamps are stored as naive UTC datetimes because SQLite has no native
timezone support.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Return the current UTC time as a naive datetime."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    """Declarative base class for all ORM models."""


class AppMetadata(Base):
    """Key/value store for application-level metadata, such as the schema version."""

    __tablename__ = "app_metadata"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(String(500), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.current_timestamp()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.current_timestamp(),
    )


class RideSession(Base):
    """A driving session. Stage 3 adds start/end/cancel handling; no GPS points are stored.

    ``start_time`` is nullable so a session can be registered before tracking
    starts, and ``end_time`` stays NULL while a ride is in progress.
    """

    __tablename__ = "ride_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'active', 'completed', 'cancelled')",
            name="ck_ride_sessions_status",
        ),
        CheckConstraint(
            "end_time IS NULL OR start_time IS NULL OR end_time >= start_time",
            name="ck_ride_sessions_time_order",
        ),
        # At most one active ride at a time (partial unique index, SQLite-compatible).
        Index(
            "uq_ride_sessions_single_active",
            "status",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_identifier: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    start_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    end_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="pending", index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.current_timestamp()
    )


INCIDENT_STATUSES = ("PENDING", "ACTIVE_UNVERIFIED", "VERIFIED", "REJECTED", "EXPIRED")
INCIDENT_TYPES = ("POTHOLE", "CRACK", "MANHOLE")
LOCALIZATION_METHODS = ("vehicle_position_only",)


class RoadIncident(Base):
    """A road-damage hazard record: one place where a type of damage was observed.

    ``latitude``/``longitude`` are the vehicle position at the time of the sighting,
    not the hazard. Estimated hazard coordinates stay NULL until a defensible
    localisation method exists (see ``localization_method``).
    """

    __tablename__ = "road_incidents"
    __table_args__ = (
        CheckConstraint(
            "incident_type IN ('POTHOLE', 'CRACK', 'MANHOLE')",
            name="ck_road_incidents_type",
        ),
        CheckConstraint(
            "verification_status IN ('PENDING', 'ACTIVE_UNVERIFIED', 'VERIFIED', 'REJECTED', 'EXPIRED')",
            name="ck_road_incidents_status",
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_road_incidents_confidence"),
        CheckConstraint("observation_count >= 0", name="ck_road_incidents_count"),
        CheckConstraint(
            "(latitude IS NULL AND longitude IS NULL) OR "
            "(latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180)",
            name="ck_road_incidents_coords",
        ),
        Index("ix_road_incidents_geo", "latitude", "longitude"),
        Index("ix_road_incidents_type_time", "incident_type", "last_observed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_type: Mapped[str] = mapped_column(String(20), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    gps_accuracy_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    verification_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PENDING", server_default="PENDING", index=True
    )
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    first_observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    estimated_hazard_latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_hazard_longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    localization_method: Mapped[str] = mapped_column(
        String(40), nullable=False, default="vehicle_position_only", server_default="vehicle_position_only"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.current_timestamp()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow, server_default=func.current_timestamp()
    )


class IncidentObservation(Base):
    """One confirmed sighting of an incident during a ride. Frames are never stored here."""

    __tablename__ = "incident_observations"
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_incident_observations_confidence"),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name="ck_incident_observations_coords",
        ),
        Index("ix_incident_observations_incident", "incident_id"),
        Index("ix_incident_observations_session", "ride_session_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("road_incidents.id", ondelete="CASCADE"), nullable=False
    )
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    gps_accuracy_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    heading_deg: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    frame_hits: Mapped[int] = mapped_column(Integer, nullable=False)
    gps_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    camera_id: Mapped[str] = mapped_column(String(64), nullable=False)
    ride_session_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("ride_sessions.id", ondelete="SET NULL"), nullable=True
    )
    evidence_filename: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, server_default=func.current_timestamp()
    )


class RoadHotspot(Base):
    """A geographic grouping of road-damage incidents, kept separate from any other data source."""

    __tablename__ = "road_hotspots"
    __table_args__ = (
        CheckConstraint(
            "incident_type IN ('POTHOLE', 'CRACK', 'MANHOLE')",
            name="ck_road_hotspots_type",
        ),
        CheckConstraint("report_count >= 0", name="ck_road_hotspots_count"),
        Index("ix_road_hotspots_geo", "latitude", "longitude"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_type: Mapped[str] = mapped_column(String(20), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    incident_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    report_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    verified_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="LOW", server_default="LOW")
    verification_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ACTIVE_UNVERIFIED", server_default="ACTIVE_UNVERIFIED"
    )
    first_reported_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_reported_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=utcnow, onupdate=utcnow, server_default=func.current_timestamp()
    )
