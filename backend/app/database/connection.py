"""
SQLite connection management for RoadGuard AI.

Provides the SQLAlchemy engine and session factory, the FastAPI ``get_db``
dependency, database initialisation and a connectivity check.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from fastapi import Request
from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import APP_NAME
from app.database.models import AppMetadata, Base

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "1"


class DatabaseError(RuntimeError):
    """Raised when the database cannot be initialised."""


def create_db_engine(database_path: Path) -> Engine:
    """Create a SQLite engine for ``database_path``, creating its folder if needed."""
    database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{database_path.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
        # SQLite leaves foreign key enforcement off unless it is requested per connection.
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine


def create_postgres_engine(url: str) -> Engine:
    """Create an engine for a cloud Postgres database such as Supabase."""
    scheme, _, rest = url.partition("://")
    if scheme in ("postgres", "postgresql"):
        url = f"postgresql+psycopg://{rest}"
    # prepare_threshold=None keeps connection poolers working.
    return create_engine(url, pool_pre_ping=True, connect_args={"prepare_threshold": None})


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a session factory bound to ``engine``."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db(request: Request) -> Iterator[Session]:
    """FastAPI dependency that yields a database session and always closes it."""
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def init_database(engine: Engine) -> None:
    """Create missing tables and seed default metadata.

    Safe to call on every start-up: existing tables and metadata are left unchanged.

    Raises:
        DatabaseError: If the schema or metadata cannot be written.
    """
    defaults = {"application": APP_NAME, "schema_version": SCHEMA_VERSION}
    try:
        Base.metadata.create_all(engine)
        with create_session_factory(engine)() as session:
            existing_keys = set(session.scalars(select(AppMetadata.key)))
            for key, value in defaults.items():
                if key not in existing_keys:
                    session.add(AppMetadata(key=key, value=value))
            session.commit()
    except SQLAlchemyError as exc:
        raise DatabaseError(f"Could not initialise the database: {exc}") from exc


def check_database_connection(session: Session) -> bool:
    """Run a trivial query to confirm the database answers. Returns False on failure."""
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Database connectivity check failed")
        return False
    return True
