"""
Stage 1 foundation tests.

Covers application start-up, the root and health endpoints, SQLite initialisation,
database connectivity and the ride_sessions schema.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.config import APP_NAME, Settings
from app.database.connection import (
    check_database_connection,
    create_db_engine,
    create_session_factory,
    init_database,
)
from app.main import create_app


def test_backend_starts_successfully(client: TestClient) -> None:
    """The application starts, and the lifespan creates the database file."""
    assert client.app.title == APP_NAME
    assert client.app.state.settings.database_path.exists()


def test_root_endpoint_responds_correctly(client: TestClient) -> None:
    """GET / returns the application name and running status."""
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {"application": "RoadGuard AI", "status": "running"}


def test_health_endpoint_responds_correctly(client: TestClient) -> None:
    """GET /api/health reports healthy with a connected database."""
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "database": "connected"}


def test_health_endpoint_reports_disconnected_database(settings: Settings, tmp_path: Path) -> None:
    """When the database cannot be queried, health returns 503 and disconnected.

    A directory used as the database path makes SQLite fail to open it, so the
    health check's real query fails.
    """
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        broken_path = tmp_path / "broken_database_is_a_directory"
        broken_path.mkdir()
        broken_engine = create_db_engine(broken_path)
        app.state.session_factory = create_session_factory(broken_engine)

        response = client.get("/api/health")
        broken_engine.dispose()

    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "database": "disconnected"}


def test_unknown_route_returns_404(client: TestClient) -> None:
    """Unknown routes keep FastAPI's standard 404 response."""
    response = client.get("/api/does-not-exist")

    assert response.status_code == 404


def test_sqlite_database_initialises(settings: Settings) -> None:
    """init_database creates the file, the tables and the default metadata rows."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)

        assert settings.database_path.exists()
        tables = set(inspect(engine).get_table_names())
        assert {"app_metadata", "ride_sessions"} <= tables

        with create_session_factory(engine)() as session:
            rows = dict(session.execute(text("SELECT key, value FROM app_metadata")).all())
        assert rows["application"] == "RoadGuard AI"
        assert rows["schema_version"] == "1"
    finally:
        engine.dispose()


def test_database_initialisation_is_idempotent(settings: Settings) -> None:
    """Running init_database twice keeps one copy of each metadata key."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)
        init_database(engine)

        with create_session_factory(engine)() as session:
            count = session.execute(text("SELECT COUNT(*) FROM app_metadata")).scalar_one()
        assert count == 2
    finally:
        engine.dispose()


def test_database_connection_works(settings: Settings) -> None:
    """A session can run a query through the connection check."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)
        with create_session_factory(engine)() as session:
            assert check_database_connection(session) is True
    finally:
        engine.dispose()


def test_ride_sessions_table_exists(settings: Settings) -> None:
    """ride_sessions exists with every required column and the expected constraints."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)
        inspector = inspect(engine)

        columns = {column["name"] for column in inspector.get_columns("ride_sessions")}
        assert columns == {
            "id",
            "session_identifier",
            "start_time",
            "end_time",
            "status",
            "created_at",
        }

        indexed = {
            tuple(index["column_names"]) for index in inspector.get_indexes("ride_sessions")
        }
        assert ("session_identifier",) in indexed
    finally:
        engine.dispose()


def test_ride_sessions_rejects_invalid_status(settings: Settings) -> None:
    """The CHECK constraint blocks statuses outside the allowed set."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)
        with create_session_factory(engine)() as session:
            session.execute(
                text(
                    "INSERT INTO ride_sessions (session_identifier, status) "
                    "VALUES ('ride-1', 'pending')"
                )
            )
            session.commit()

            try:
                session.execute(
                    text(
                        "INSERT INTO ride_sessions (session_identifier, status) "
                        "VALUES ('ride-2', 'bogus')"
                    )
                )
                session.commit()
            except IntegrityError:
                session.rollback()
                rejected = True
            else:
                rejected = False
        assert rejected
    finally:
        engine.dispose()


def test_ride_sessions_identifier_is_unique(settings: Settings) -> None:
    """session_identifier is unique at the database level."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)
        with create_session_factory(engine)() as session:
            session.execute(
                text("INSERT INTO ride_sessions (session_identifier) VALUES ('dup')")
            )
            session.commit()
            try:
                session.execute(
                    text("INSERT INTO ride_sessions (session_identifier) VALUES ('dup')")
                )
                session.commit()
            except IntegrityError:
                session.rollback()
                rejected = True
            else:
                rejected = False
        assert rejected
    finally:
        engine.dispose()


def test_database_file_is_plain_sqlite(settings: Settings) -> None:
    """The file on disk is a valid SQLite database that the standard library can open."""
    engine = create_db_engine(settings.database_path)
    try:
        init_database(engine)
    finally:
        engine.dispose()

    with sqlite3.connect(settings.database_path) as connection:
        names = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "ride_sessions" in names
