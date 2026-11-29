"""In-process calls from the gateway to the graph and object Flask apps.

``dispatch_flask_request`` sends a request through Flask's test client, so no
network socket is used. graph.graph_client and storage.object_client use it,
and inlumen_api turns the returned LocalApiResponse into a Flask response.
Internal capabilities from auth.auth_middleware (workspace override, preview
cleanup, query capability) are passed in the WSGI environ, where an outside
HTTP client cannot set them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from flask import Flask

from auth.auth_middleware import (
    INTERNAL_PREVIEW_CLEANUP_CAPABILITY,
    INTERNAL_PREVIEW_CLEANUP_ENVIRON_KEY,
    INTERNAL_WORKSPACE_ID_ENVIRON_KEY,
    internal_workspace_override,
)


class LocalApiHTTPError(RuntimeError):
    """Raised by LocalApiResponse.raise_for_status for a status of 400 or more."""

    pass


@dataclass(frozen=True)
class LocalApiResponse:
    """Status, headers and body of an in-process response, with a small requests-like API."""

    content: bytes
    status_code: int
    headers: dict[str, str]

    @property
    def ok(self) -> bool:
        """True for a status from 200 to 399."""
        return 200 <= self.status_code < 400

    @property
    def text(self) -> str:
        """The body decoded as UTF-8; invalid bytes are replaced."""
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """The body parsed as JSON; raises ValueError when it is not JSON."""
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        """Raise LocalApiHTTPError with status and body text when the status is not ok."""
        if not self.ok:
            raise LocalApiHTTPError(f"{self.status_code} - {self.text}")


def dispatch_flask_request(
    app: Flask,
    backend_path: str,
    *,
    method: str = "GET",
    params: dict[str, Any] | None = None,
    data: Any = None,
    json_payload: Any = None,
    files: dict[str, Any] | None = None,
    form: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    query_capability: object | None = None,
    internal_workspace_id: str | None = None,
    preview_cleanup: bool = False,
) -> LocalApiResponse:
    """Send one request to ``app`` through its test client and return the response.

    The body is taken from the first given of ``json_payload``, ``files`` (sent
    as multipart together with ``form``), ``form`` and ``data``. File values may
    be (filename, stream[, mimetype]) tuples; their streams are rewound first.
    ``internal_workspace_id`` and ``preview_cleanup`` set the internal
    capabilities that auth.auth_middleware checks in the target app.
    """
    request_kwargs: dict[str, Any] = {
        "path": f"/{backend_path.lstrip('/')}",
        "method": method,
        "headers": headers or {},
    }
    environ_overrides = {}
    if query_capability is not None:
        environ_overrides["inlumen.query_capability"] = query_capability
    if internal_workspace_id is not None:
        environ_overrides[INTERNAL_WORKSPACE_ID_ENVIRON_KEY] = internal_workspace_override(
            internal_workspace_id
        )
    if preview_cleanup:
        environ_overrides[INTERNAL_PREVIEW_CLEANUP_ENVIRON_KEY] = (
            INTERNAL_PREVIEW_CLEANUP_CAPABILITY
        )
    if environ_overrides:
        request_kwargs["environ_overrides"] = environ_overrides
    if params is not None:
        request_kwargs["query_string"] = params

    if json_payload is not None:
        request_kwargs["json"] = json_payload
    elif files is not None:
        multipart_data = dict(form or {})
        for field_name, file_value in files.items():
            multipart_data[field_name] = _file_tuple_for_flask(file_value)
        request_kwargs["data"] = multipart_data
    elif form is not None:
        request_kwargs["data"] = form
    elif data is not None:
        request_kwargs["data"] = data

    with app.test_client() as client:
        response = client.open(**request_kwargs)

    return LocalApiResponse(
        content=response.get_data(),
        status_code=response.status_code,
        headers=dict(response.headers.items()),
    )


def _file_tuple_for_flask(file_value: Any) -> Any:
    if not isinstance(file_value, tuple):
        return file_value

    if len(file_value) == 3:
        filename, stream, mimetype = file_value
        _rewind_if_possible(stream)
        return (stream, filename, mimetype)

    if len(file_value) == 2:
        filename, stream = file_value
        _rewind_if_possible(stream)
        return (stream, filename)

    return file_value


def _rewind_if_possible(stream: Any) -> None:
    try:
        stream.seek(0)
    except (AttributeError, OSError):
        return
