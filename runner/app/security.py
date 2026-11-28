"""Service authentication and workspace scoping for the runner API.

main.py adds ``require_service_api_key`` to every ``/v1`` route and reads the
workspace of each request with ``workspace_context``. The caller is the
backend, which holds the same ``RUNNER_SERVICE_API_KEY``.
"""
from __future__ import annotations

import hmac
import os
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer = HTTPBearer(auto_error=False, scheme_name="RunnerServiceAPIKey")


def configured_key() -> str:
    """Return ``RUNNER_SERVICE_API_KEY``; an empty value means that the service refuses all requests."""
    return os.getenv("RUNNER_SERVICE_API_KEY", "").strip()


async def require_service_api_key(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    """Reject the request unless it carries the configured key as a bearer token.

    Raises HTTP 503 when no key is configured and HTTP 401 when the token is
    missing or wrong. The comparison takes constant time.
    """
    expected = configured_key()
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Runner service authentication is not configured.",
        )
    supplied = credentials.credentials if credentials is not None else ""
    valid = (
        credentials is not None
        and credentials.scheme.lower() == "bearer"
        and hmac.compare_digest(supplied.encode(), expected.encode())
    )
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing service credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def workspace_context(
    workspace_id: Annotated[str | None, Header(alias="X-InLumen-Workspace-Id")] = None,
) -> str:
    """Return the workspace id from the ``X-InLumen-Workspace-Id`` header.

    Without the header, production (``APP_ENV=production``) rejects the
    request with HTTP 400, and other environments use the local workspace.
    """
    resolved = str(workspace_id or "").strip()
    if resolved:
        return resolved
    if os.getenv("APP_ENV", "development").strip().lower() == "production":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-InLumen-Workspace-Id is required.",
        )
    return "local-workspace"
