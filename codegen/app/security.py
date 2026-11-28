"""Service authentication, workspace scoping and response headers for the codegen API.

main.py adds ``require_service_api_key`` to the protected routes, reads the
workspace of a request with ``workspace_context`` and installs
``SecurityHeadersMiddleware``. The callers, the backend and the runner, hold the
codegen service key.
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from inlumen.codegen.workspace import EXECUTION_WORKSPACE

SERVICE_API_KEY_ENV = "CODEGEN_SERVICE_API_KEY"
SERVICE_API_KEY_FILE_ENV = "CODEGEN_SERVICE_API_KEY_FILE"
AUTH_DISABLED_ENV = "CODEGEN_AUTH_DISABLED"

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="CodegenServiceAPIKey",
    description="API key used to authorize requests to the code generation service.",
)


def env_flag(name: str, default: bool = False) -> bool:
    """Read a boolean environment variable; "1", "true", "yes" and "on" count as true."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def read_secret(env_name: str, file_env_name: str) -> str:
    """Read a secret directly or from a Docker/Kubernetes mounted secret file.

    The file named by ``file_env_name`` wins over ``env_name``. Raises
    RuntimeError when that file cannot be read.
    """
    secret_file = os.getenv(file_env_name, "").strip()
    if secret_file:
        try:
            return Path(secret_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(
                f"Unable to read secret file configured by {file_env_name}"
            ) from exc
    return os.getenv(env_name, "").strip()


def service_auth_configuration_error() -> str | None:
    """Return a safe readiness error when service authentication cannot work."""
    if env_flag(AUTH_DISABLED_ENV):
        return "Authentication cannot be disabled in production" if os.getenv("APP_ENV") == "production" else None
    try:
        expected = read_secret(SERVICE_API_KEY_ENV, SERVICE_API_KEY_FILE_ENV)
    except RuntimeError:
        return "Service authentication secret file is unavailable"
    if not expected:
        return "Service authentication is not configured"
    return None


async def require_service_api_key(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> None:
    """Authenticate internal callers using only the codegen service credential.

    With ``CODEGEN_AUTH_DISABLED`` outside production every request passes.
    Raises HTTP 503 when authentication is not configured and HTTP 401 when
    the bearer token is missing or wrong; the comparison takes constant time.
    """
    if env_flag(AUTH_DISABLED_ENV) and os.getenv("APP_ENV") != "production":
        return

    configuration_error = service_auth_configuration_error()
    if configuration_error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=configuration_error,
        )
    expected = read_secret(SERVICE_API_KEY_ENV, SERVICE_API_KEY_FILE_ENV)
    supplied = credentials.credentials if credentials is not None else ""
    valid = (
        credentials is not None
        and credentials.scheme.lower() == "bearer"
        and hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
    )
    if not valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing service credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def workspace_context(
    workspace_id: Annotated[str | None, Header(alias="X-InLumen-Workspace-Id")] = None,
) -> str:
    """Return the workspace id from the ``X-InLumen-Workspace-Id`` header.

    Without the header, production (``APP_ENV=production``) rejects the
    request with HTTP 400 and other environments use the local workspace. The
    result is also set in the ``EXECUTION_WORKSPACE`` context variable, which
    the sandbox and deployment_validation read.
    """
    resolved = str(workspace_id or "").strip()
    if resolved:
        EXECUTION_WORKSPACE.set(resolved)
        return resolved
    if os.getenv("APP_ENV", "development").strip().lower() == "production":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-InLumen-Workspace-Id is required.",
        )
    EXECUTION_WORKSPACE.set("local-workspace")
    return "local-workspace"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add no-store, nosniff, frame-deny and no-referrer headers to every response."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
