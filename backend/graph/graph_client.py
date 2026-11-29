"""In-process client of the Neo4j graph app (graph.neo4j_api).

Requests do not go over the network: dispatch_graph_request runs them through
the Flask test client of neo4j_api.app (local_api_client.dispatch_flask_request).
Callers are the gateway (inlumen_api, public_api, analytics_api,
generators.routes, chat.chat_routes) and the pipeline agent. The helpers
forward the caller's Authorization header and the workspace of the current
Flask request, so the graph app applies the same authentication and
workspace scope as for a direct call.
"""
import asyncio
import logging

from flask import has_request_context

from auth.auth_middleware import current_workspace_id
from local_api_client import LocalApiResponse, dispatch_flask_request
from workspaces.workspace_store import WORKSPACE_HEADER

LOGGER = logging.getLogger(__name__)


async def _await_uncancellable_executor(future):
    """Finish an already-started thread operation before propagating cancellation."""
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError as cancellation:
        current_task = asyncio.current_task()
        if current_task is not None and hasattr(current_task, "uncancel"):
            current_task.uncancel()
        try:
            await future
        except Exception:
            pass
        raise cancellation


def _request_workspace_id() -> str | None:
    return current_workspace_id() if has_request_context() else None


def _auth_headers(
    authorization: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    headers = {}
    if authorization:
        headers["Authorization"] = authorization
    if workspace_id:
        headers[WORKSPACE_HEADER] = workspace_id
    return headers


def _json_headers(
    authorization: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    headers = _auth_headers(authorization, workspace_id)
    headers["Content-Type"] = "application/json"
    return headers


def dispatch_graph_request(
    backend_path: str,
    *,
    method: str = "GET",
    params: dict | None = None,
    data=None,
    json_payload=None,
    files=None,
    form: dict | None = None,
    headers: dict | None = None,
    query_capability: object | None = None,
    internal_workspace_id: str | None = None,
    preview_cleanup: bool = False,
) -> LocalApiResponse:
    """Run one request against the graph app in this process and return its response.

    ``query_capability`` (workspace_queries.INTERNAL_QUERY_CAPABILITY) unlocks
    /neo4j_run_query. ``internal_workspace_id`` makes the request use that
    workspace instead of the caller's, and ``preview_cleanup`` lets
    /neo4j_clear_pipeline_workspace also delete the workspace revision row.
    These values travel in the WSGI environ, so a browser cannot set them.
    Errors are not raised; check ``ok`` or call ``raise_for_status``.
    """
    return dispatch_flask_request(
        _neo4j_app(),
        backend_path,
        method=method,
        params=params,
        data=data,
        json_payload=json_payload,
        files=files,
        form=form,
        headers=headers,
        **({"query_capability": query_capability} if query_capability is not None else {}),
        **({"internal_workspace_id": internal_workspace_id} if internal_workspace_id is not None else {}),
        **({"preview_cleanup": True} if preview_cleanup else {}),
    )


def _neo4j_app():
    from graph.neo4j_api import app

    return app


def check_graph_health() -> bool:
    """Return True when /health of the graph app answers 2xx or 3xx."""
    return dispatch_graph_request("health").ok


def update_pipeline_overview(
    _graph_backend: str | None,
    payload: dict,
    authorization: str | None = None,
) -> LocalApiResponse:
    """POST ``payload`` to /neo4j_update_pipeline_overview in the current workspace.

    ``_graph_backend`` is ignored. The response is returned without raising
    on an error status.
    """
    workspace_id = _request_workspace_id()
    return dispatch_graph_request(
        "neo4j_update_pipeline_overview",
        method="POST",
        json_payload=payload,
        headers=_json_headers(authorization, workspace_id),
    )


async def fetch_pipeline_graph(
    _graph_backend: str | None = None,
    authorization: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    """Fetch the current pipeline nodes, files and flows from Neo4j.

    ``workspace_id``, when given, replaces the caller's workspace. Raises
    RuntimeError when the request fails or answers an error status.
    """
    api_name = "in-process Neo4j adapter"
    try:
        request_workspace_id = _request_workspace_id()
        loop = asyncio.get_event_loop()
        response = await _await_uncancellable_executor(loop.run_in_executor(
            None,
            lambda: dispatch_graph_request(
                "neo4j_get_graph",
                headers=_auth_headers(authorization, request_workspace_id),
                internal_workspace_id=workspace_id,
            ),
        ))
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        raise RuntimeError(
            f"Failed to load pipeline graph from Neo4j ({api_name}): {exc}"
        ) from exc


async def fetch_pipeline_versions(
    _graph_backend: str | None = None,
    include_graph: bool = False,
    authorization: str | None = None,
) -> list[dict]:
    """Fetch available pipeline versions, optionally including each saved graph.

    Returns an empty list when the answer has no ``versions`` list. Raises
    RuntimeError when the request fails or answers an error status.
    """
    params = {"include_graph": "true"} if include_graph else None
    api_name = "in-process Neo4j adapter"
    try:
        workspace_id = _request_workspace_id()
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: dispatch_graph_request(
                "neo4j_list_pipeline_versions",
                params=params,
                headers=_auth_headers(authorization, workspace_id),
            ),
        )
        response.raise_for_status()
        payload = response.json()
        versions = payload.get("versions") if isinstance(payload, dict) else []
        return versions if isinstance(versions, list) else []
    except Exception as exc:
        raise RuntimeError(
            f"Failed to load pipeline versions from Neo4j ({api_name}): {exc}"
        ) from exc


async def sync_backend_to_canvas_graph(
    graph: dict,
    active_version_uid: str | None = None,
    active_version_name: str | None = None,
    authorization: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    """Make Neo4j match the visible canvas graph before an agent turn.

    Steps and connections not in ``graph`` are deleted (/neo4j_sync_graph).
    Raises RuntimeError when the request fails or answers an error status.
    """
    payload = {"graph": graph}
    if active_version_uid:
        payload["active_version_uid"] = active_version_uid
    if active_version_name:
        payload["version_name"] = active_version_name
    api_name = "in-process Neo4j adapter"
    try:
        request_workspace_id = _request_workspace_id()
        loop = asyncio.get_event_loop()
        response = await _await_uncancellable_executor(loop.run_in_executor(
            None,
            lambda: dispatch_graph_request(
                "neo4j_sync_graph",
                method="POST",
                json_payload=payload,
                headers=_json_headers(authorization, request_workspace_id),
                internal_workspace_id=workspace_id,
            ),
        ))
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        raise RuntimeError(
            f"Failed to sync visible canvas graph to Neo4j ({api_name}): {exc}"
        ) from exc


async def save_active_pipeline_version(
    graph: dict,
    active_version_uid: str,
    active_version_name: str,
    authorization: str | None = None,
    workspace_id: str | None = None,
) -> dict:
    """Persist the current live graph into the requested active pipeline version.

    Also copies the graph's files into version snapshots in MinIO
    (/neo4j_save_pipeline_active_version). Raises RuntimeError on failure.
    """
    payload = {
        "graph": graph,
        "uid": active_version_uid,
        "name": active_version_name,
    }
    api_name = "in-process Neo4j adapter"
    try:
        request_workspace_id = _request_workspace_id()
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: dispatch_graph_request(
                "neo4j_save_pipeline_active_version",
                method="POST",
                json_payload=payload,
                headers=_json_headers(authorization, request_workspace_id),
                internal_workspace_id=workspace_id,
            ),
        )
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        raise RuntimeError(
            f"Failed to save active pipeline version ({api_name}): {exc}"
        ) from exc


async def clear_preview_workspace(
    workspace_id: str,
    authorization: str | None = None,
) -> dict:
    """Delete an isolated agent preview graph and its temporary revision row.

    Raises RuntimeError when the request fails or answers an error status.
    """
    try:
        request_workspace_id = _request_workspace_id()
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: dispatch_graph_request(
                "neo4j_clear_pipeline_workspace",
                method="POST",
                json_payload={},
                headers=_json_headers(authorization, request_workspace_id),
                internal_workspace_id=workspace_id,
                preview_cleanup=True,
            ),
        )
        response.raise_for_status()
        return response.json()
    except Exception as exc:
        raise RuntimeError(f"Failed to clean up agent preview workspace: {exc}") from exc


def record_applied_preview_tool_calls(tool_calls: dict, authorization: str | None = None) -> None:
    """Write an accepted preview turn's tool calls to the current workspace's provenance.

    Synchronous. Raises local_api_client.LocalApiHTTPError on an error status.
    """
    from workspaces.workspace_queries import INTERNAL_QUERY_CAPABILITY
    response = dispatch_graph_request(
        "neo4j_run_query",
        method="POST",
        json_payload={"query": "RETURN 1", "query_type": "preview_tool_calls_applied", "tool_calls": tool_calls},
        headers=_json_headers(authorization, _request_workspace_id()),
        query_capability=INTERNAL_QUERY_CAPABILITY,
    )
    response.raise_for_status()


async def run_neo4j_query(
    query: str,
    query_type: str,
    authorization: str | None = None,
    provenance_context: dict | None = None,
    workspace_id: str | None = None,
    parameters: dict | None = None,
) -> str:
    """Run a Cypher query through the Neo4j API and return a string payload.

    ``parameters`` are passed to the driver as query parameters (``$name`` in
    the query); values must be JSON-serialisable. The payload is the JSON text
    of the result rows. A write ``query_type`` with ``provenance_context`` is
    also recorded as an agent provenance event (see
    neo4j_api.neo4j_run_query). Raises RuntimeError on failure.
    """
    from workspaces.workspace_queries import INTERNAL_QUERY_CAPABILITY
    try:
        LOGGER.debug("[graph_client.py] Executing Neo4J query of type: %s", query_type)
        payload = {"query": query, "query_type": query_type}
        if parameters:
            payload["parameters"] = parameters
        if provenance_context:
            payload["provenance_context"] = provenance_context
        headers = _json_headers(authorization, _request_workspace_id())
        loop = asyncio.get_event_loop()
        response = await _await_uncancellable_executor(loop.run_in_executor(
            None,
            lambda: dispatch_graph_request(
                "neo4j_run_query",
                method="POST",
                json_payload=payload,
                headers=headers,
                query_capability=INTERNAL_QUERY_CAPABILITY,
                internal_workspace_id=workspace_id,
            ),
        ))
        response.raise_for_status()
        return response.text
    except Exception as exc:
        raise RuntimeError(
            f"Neo4j graph operation {query_type!r} failed: {exc}"
        ) from exc
