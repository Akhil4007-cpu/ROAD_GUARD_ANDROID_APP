"""
Shared pytest fixtures for RoadGuard AI.

Tests run against a temporary SQLite database, never the developer's real one.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Make the ``app`` package in backend/ importable without installing it.
BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings that point at a throw-away database inside pytest's tmp directory.

    Init kwargs override environment variables and any backend/.env file.
    """
    return Settings(
        _env_file=None,
        app_env="testing",
        database_path=tmp_path / "test_roadguard.db",
        cors_origins="http://localhost:5500",
        log_level="WARNING",
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """Test client whose lifespan (including database initialisation) has run."""
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
