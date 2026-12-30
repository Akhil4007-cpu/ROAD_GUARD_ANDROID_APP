"""
Administrator authentication for camera control and incident verification.

The app has no user accounts. Administrative actions use a single shared token
from ``ADMIN_API_TOKEN``, sent as ``Authorization: Bearer <token>``.

Rules:

* If ``ADMIN_API_TOKEN`` is not set, every administrative request is refused.
  Camera control is never open by default.
* The token is compared in constant time.
* The token is never echoed in responses or logs.
"""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings

_bearer = HTTPBearer(auto_error=False)


def require_admin(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """Raise 503 if no admin token is configured, or 401 unless the request carries it.

    Raises:
        HTTPException: 503 when no admin token is configured, 401 when the token is missing or wrong.
    """
    settings: Settings = request.app.state.settings
    configured = settings.admin_api_token
    if configured is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Administrative actions are disabled: ADMIN_API_TOKEN is not set.",
        )
    supplied = credentials.credentials if credentials is not None else ""
    if not hmac.compare_digest(supplied.encode("utf-8"), configured.get_secret_value().encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid administrator token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )



def require_position_writer(request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> None:
    """Allow only the vehicle-position token. The admin token is not accepted here.

    This keeps the browser's GPS feed from being able to start the camera or change incidents.

    Raises:
        HTTPException: 503 when no position token is configured, 401 when missing or wrong.
    """
    settings: Settings = request.app.state.settings
    configured = settings.vehicle_position_token
    if configured is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vehicle position reporting is disabled: VEHICLE_POSITION_TOKEN is not set.",
        )
    supplied = credentials.credentials if credentials is not None else ""
    if not hmac.compare_digest(supplied.encode("utf-8"), configured.get_secret_value().encode("utf-8")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid vehicle-position token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
