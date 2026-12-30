"""
RoadGuard AI FastAPI application entry point.

Run from the ``backend`` directory with::

    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.health import router as health_router
from app.api.location import router as location_router
from app.api.rides import router as rides_router
from app.api.road_analysis import router as road_analysis_router
from app.api.road_damage import router as road_damage_router
from app.api.phone_reports import router as phone_reports_router
from app.api.routing import router as routing_router
from app.api.traffic import router as traffic_router
from app.config import APP_NAME, APP_VERSION, Settings, get_settings
from app.database.connection import (
    DatabaseError,
    create_db_engine,
    create_postgres_engine,
    create_session_factory,
    init_database,
)
from app.services.camera_service import CameraService
from app.services.evidence_service import EvidenceStore
from app.services.location_service import LocationSearchService
from app.services.observation_service import TemporalConfirmer
from app.services.perception_worker import PerceptionWorker
from app.services.road_damage_model import RoadDamageDetector
from app.services.road_data_service import RoadDataService
from app.services.routing_service import RoutingService
from app.services.traffic_service import TrafficService

logger = logging.getLogger("roadguard")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialise the database on start-up and release resources on shutdown."""
    settings: Settings = app.state.settings
    logger.info("Starting %s v%s (environment: %s)", APP_NAME, APP_VERSION, settings.app_env)
    try:
        init_database(app.state.engine)
    except DatabaseError:
        logger.exception("Start-up aborted: database initialisation failed")
        raise
    logger.info("Database ready at %s", "cloud Postgres" if settings.database_url else settings.database_path)
    try:
        yield
    finally:
        app.state.perception_worker.stop()
        app.state.camera_service.stop()
        app.state.photo_store.close()
        app.state.location_service.close()
        app.state.routing_service.close()
        app.state.road_data_service.close()
        app.state.traffic_service.close()
        app.state.engine.dispose()
        logger.info("Database connections and HTTP clients closed")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI application.

    Args:
        settings: Optional settings override. Defaults to the environment-based settings.
    """
    settings = settings or get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    docs_enabled = settings.app_env != "production"
    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description="Backend API for AI-based road risk prediction and safety alerts.",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    app.state.settings = settings
    app.state.engine = (
        create_postgres_engine(settings.database_url)
        if settings.database_url
        else create_db_engine(settings.database_path)
    )
    app.state.session_factory = create_session_factory(app.state.engine)
    app.state.location_service = LocationSearchService(settings)
    app.state.routing_service = RoutingService(settings)
    app.state.road_data_service = RoadDataService(settings)
    app.state.traffic_service = TrafficService(settings)
    app.state.road_damage_detector = RoadDamageDetector(settings)
    app.state.camera_service = CameraService(settings)
    app.state.photo_store = EvidenceStore(settings)
    app.state.perception_worker = PerceptionWorker(
        settings=settings,
        camera=app.state.camera_service,
        detector=app.state.road_damage_detector,
        session_factory=app.state.session_factory,
        evidence=app.state.photo_store,
        confirmer=TemporalConfirmer.from_settings(settings),
    )

    # Explicit origins only, so the frontend dev server can call the API during development.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Return a generic JSON 500 response and log the details server-side."""
        logger.error(
            "Unhandled error on %s %s", request.method, request.url.path, exc_info=exc
        )
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    @app.get("/", tags=["root"])
    def read_root() -> dict[str, str]:
        """Confirm the application is running."""
        return {"application": APP_NAME, "status": "running"}

    app.include_router(health_router)
    app.include_router(location_router)
    app.include_router(routing_router)
    app.include_router(rides_router)
    app.include_router(road_analysis_router)
    app.include_router(traffic_router)
    app.include_router(road_damage_router)
    app.include_router(phone_reports_router)
    return app


app = create_app()
