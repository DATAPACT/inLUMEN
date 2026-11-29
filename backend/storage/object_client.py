"""In-process client for the object storage Flask app (storage.minio_api).

Requests are dispatched to that app through local_api_client, without a
network hop. inlumen_api and public_api use it to reach MinIO.
"""
from __future__ import annotations

from typing import Any

from local_api_client import LocalApiResponse, dispatch_flask_request


def dispatch_object_request(
    backend_path: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    data: Any = None,
    json_payload: Any = None,
    files: Any = None,
    form: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> LocalApiResponse:
    """Send one request to the storage app and return its response.

    ``backend_path`` is the route, for example ``"minio_read_file"``.
    ``headers`` become the request headers that the storage app's
    require_auth check sees.
    """
    return dispatch_flask_request(
        _minio_app(),
        backend_path,
        method=method,
        params=params,
        data=data,
        json_payload=json_payload,
        files=files,
        form=form,
        headers=headers,
    )


def _minio_app():
    from storage.minio_api import app

    return app


def check_object_health() -> bool:
    """Return True when the storage app's /health route answers 2xx (MinIO reachable)."""
    return dispatch_object_request("health").ok
