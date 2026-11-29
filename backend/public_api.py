"""Versioned public API of the gateway (/api/v1), its OpenAPI document and Swagger UI.

inlumen_api registers the blueprint from ``create_public_api_blueprint``.
Errors have the form {"error": {"code", "message"[, "details"]}}; flask_setup
reuses ``_error_response`` for errors under /api/v1 that no blueprint handler
sees. The OpenAPI document is a hand-written dictionary (build_openapi_schema);
no docstring is read at run time. Pipelines and versions are read from and
written to the graph app in-process through graph.graph_client; signed file
URLs come from MinIO through storage.minio_gateway. Importing the module calls
``logging.basicConfig``.
"""
from __future__ import annotations

import functools
import hmac
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import Blueprint, g, jsonify, make_response, request

from auth.auth_middleware import is_auth_enabled, validate_keycloak_bearer_token
from async_runtime import run_async
from flask_setup import log_exception
from export.deployment_artifacts import (
    DeploymentArtifactValidationError,
    build_argo_workflow_yaml,
    build_deployment_bundle_files,
    deployment_bundle_zip,
    extract_pipeline_steps,
)
from graph.graph_client import (
    check_graph_health,
    fetch_pipeline_graph,
    fetch_pipeline_versions,
    update_pipeline_overview,
)
from storage.minio_gateway import get_minio_client
from storage.object_client import check_object_health
from workspaces.workspace_storage import node_bucket_name
from workspaces.workspace_store import (
    WORKSPACE_HEADER,
    WorkspaceAccessDenied,
    WorkspaceStoreError,
    local_principal,
    resolve_principal,
)


logging.basicConfig(level=logging.INFO, format="%(message)s")
LOGGER = logging.getLogger("inlumen.public_api")

API_VERSION = "1.0.0"
SIGNED_URL_EXPIRES_SECONDS = 3600
ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,160}$")


class ApiError(Exception):
    """An error that the blueprint answers with ``status_code`` and the public error body."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def create_public_api_blueprint(
    neo4j_api_base_url: str | None = None,
    object_api_base_url: str | None = None,
    *,
    check_upstreams: bool = False,
) -> Blueprint:
    """Build the blueprint with the /api/v1 routes, /health, /ready, /docs and /openapi.json.

    The base URL arguments are passed on to graph.graph_client, which ignores
    them. With ``check_upstreams`` /ready also checks the graph app (and the
    object app when ``object_api_base_url`` is set). Routes under /api/v1 and
    /openapi.json need api_auth_required; OPTIONS answers an empty 200.
    """
    public_api = Blueprint("public_api", __name__)

    @public_api.after_request
    def log_public_api_response(response):
        """Log method, path and status of every blueprint response as one JSON line."""
        _log_event(
            "public_api_request",
            method=request.method,
            path=request.path,
            status_code=response.status_code,
        )
        return response

    @public_api.errorhandler(ApiError)
    def handle_api_error(error: ApiError):
        """Answer an ApiError with its status and the public error body."""
        return _error_response(
            error.status_code,
            error.code,
            error.message,
            error.details,
        )

    @public_api.errorhandler(Exception)
    def handle_unexpected_error(error: Exception):
        """Log the exception type only and answer 500 "internal_error"."""
        _log_event(
            "public_api_unhandled_error",
            path=request.path,
            error_type=type(error).__name__,
        )
        return _error_response(500, "internal_error", "Internal server error")

    @public_api.route("/health", methods=["GET"])
    def health():
        """GET: answer 200 {"status": "ok"} without authentication."""
        return jsonify({"status": "ok"}), 200

    @public_api.route("/ready", methods=["GET"])
    def readiness():
        """GET: report the auth configuration (and upstreams if checked); 503 when not ready.

        Not authenticated. Ready means the Keycloak JWKS URL or the static
        API_AUTH_TOKEN is configured, depending on AUTH_ENABLED.
        """
        auth_checks = _auth_readiness_checks()
        checks = dict(auth_checks)
        upstream_checks: dict[str, str] = {}
        if check_upstreams:
            upstream_checks = _upstream_readiness_checks(
                neo4j_api_base_url,
                object_api_base_url,
            )
            checks.update(upstream_checks)
        if not _auth_checks_ready(auth_checks) or not _upstream_checks_ready(upstream_checks):
            return jsonify({
                "status": "not_ready",
                "checks": checks,
            }), 503
        return jsonify({
            "status": "ready",
            "checks": checks,
        }), 200

    @public_api.route("/docs", methods=["GET"])
    @public_api.route("/swagger", methods=["GET"])
    def swagger_ui():
        """GET: serve the Swagger UI page; it loads its assets from unpkg.com."""
        response = make_response(SWAGGER_UI_HTML, 200)
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        return response

    @public_api.route("/openapi.json", methods=["GET", "OPTIONS"])
    @api_auth_required
    def openapi_json():
        """GET: return the OpenAPI document (authenticated)."""
        if request.method == "OPTIONS":
            return _preflight_response()
        return jsonify(build_openapi_schema())

    @public_api.route("/api/v1/pipelines", methods=["GET", "OPTIONS"])
    @api_auth_required
    def list_pipelines():
        """GET: list the workspace pipeline; the list has at most one entry."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph = _load_pipeline_graph(neo4j_api_base_url)
        pipeline = _pipeline_summary_from_graph(graph)
        return jsonify({"pipelines": [pipeline] if pipeline else []}), 200

    @public_api.route("/api/v1/pipelines", methods=["POST", "OPTIONS"])
    @api_auth_required
    def create_pipeline():
        """POST: set the pipeline overview (name, label, description, version); answers 201.

        Writes to the graph app. Unknown fields or bad values give 422.
        """
        if request.method == "OPTIONS":
            return _preflight_response()
        payload = _validate_pipeline_create_request(_json_body())
        pipeline = _create_pipeline(neo4j_api_base_url, payload)
        return jsonify({"pipeline": pipeline}), 201

    @public_api.route("/api/v1/pipelines/<pipeline_id>", methods=["GET", "OPTIONS"])
    @api_auth_required
    def get_pipeline(pipeline_id: str):
        """GET: return the pipeline summary and its current graph; 404 if the id does not match."""
        if request.method == "OPTIONS":
            return _preflight_response()
        requested_id = _validate_id("pipeline_id", pipeline_id)
        graph = _load_pipeline_graph(neo4j_api_base_url)
        pipeline = _pipeline_summary_from_graph(graph)
        if not pipeline or not _pipeline_id_matches(pipeline, requested_id):
            raise ApiError(404, "pipeline_not_found", "Pipeline not found")
        return jsonify({"pipeline": pipeline, "graph": graph}), 200

    @public_api.route("/api/v1/pipelines/<pipeline_id>/versions", methods=["GET", "OPTIONS"])
    @api_auth_required
    def list_pipeline_versions(pipeline_id: str):
        """GET: list the saved versions, or only the active graph when none is saved."""
        if request.method == "OPTIONS":
            return _preflight_response()
        requested_id = _validate_id("pipeline_id", pipeline_id)
        graph = _load_pipeline_graph(neo4j_api_base_url)
        pipeline = _pipeline_summary_from_graph(graph)
        if not pipeline or not _pipeline_id_matches(pipeline, requested_id):
            raise ApiError(404, "pipeline_not_found", "Pipeline not found")
        versions = _load_pipeline_versions(neo4j_api_base_url, include_graph=False)
        if not versions:
            versions = [_active_graph_version(graph, pipeline)]
        return jsonify({
            "pipeline_id": pipeline["id"],
            "versions": [_public_version(version) for version in versions],
        }), 200

    @public_api.route("/api/v1/pipelines/<pipeline_id>/artifacts/dockerfiles", methods=["GET", "OPTIONS"])
    @api_auth_required
    def get_pipeline_dockerfiles(pipeline_id: str):
        """GET: return generated Dockerfiles and guardrails for the active graph; 422 on failure."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph, pipeline = _pipeline_graph_or_404(neo4j_api_base_url, pipeline_id)
        dockerfiles = _build_dockerfile_artifacts_or_error(graph)
        return jsonify({
            "pipeline_id": pipeline["id"],
            "version_id": pipeline["active_version_id"],
            "version_name": pipeline["active_version_name"],
            "dockerfiles": dockerfiles["dockerfiles"],
            "guardrails": dockerfiles["guardrails"],
        }), 200

    @public_api.route("/api/v1/pipelines/<pipeline_id>/artifacts/argo-workflow.yaml", methods=["GET", "OPTIONS"])
    @api_auth_required
    def get_pipeline_argo_workflow_yaml(pipeline_id: str):
        """GET: return Argo Workflow YAML for the active graph; 422 on failure."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph, _pipeline = _pipeline_graph_or_404(neo4j_api_base_url, pipeline_id)
        yaml_text = _build_argo_workflow_yaml_or_error(graph)
        response = make_response(yaml_text, 200)
        response.headers["Content-Type"] = "application/x-yaml; charset=utf-8"
        return response

    @public_api.route("/api/v1/pipelines/<pipeline_id>/artifacts/argo-bundle.zip", methods=["GET", "OPTIONS"])
    @api_auth_required
    def get_pipeline_argo_bundle_zip(pipeline_id: str):
        """GET: return the Argo deployment bundle of the active graph as a ZIP download."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph, pipeline = _pipeline_graph_or_404(neo4j_api_base_url, pipeline_id)
        return _argo_bundle_zip_response_or_error(graph, str(pipeline["id"]))

    @public_api.route(
        "/api/v1/pipelines/<pipeline_id>/versions/<version_id>/artifacts/dockerfiles",
        methods=["GET", "OPTIONS"],
    )
    @api_auth_required
    def get_pipeline_version_dockerfiles(pipeline_id: str, version_id: str):
        """GET: return generated Dockerfiles and guardrails for one saved version."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph, pipeline, version = _pipeline_version_graph_or_404(
            neo4j_api_base_url,
            pipeline_id,
            version_id,
        )
        dockerfiles = _build_dockerfile_artifacts_or_error(graph)
        public_version = _public_version(version)
        return jsonify({
            "pipeline_id": pipeline["id"],
            "version_id": public_version["id"],
            "version_name": public_version["version_name"],
            "dockerfiles": dockerfiles["dockerfiles"],
            "guardrails": dockerfiles["guardrails"],
        }), 200

    @public_api.route(
        "/api/v1/pipelines/<pipeline_id>/versions/<version_id>/artifacts/argo-workflow.yaml",
        methods=["GET", "OPTIONS"],
    )
    @api_auth_required
    def get_pipeline_version_argo_workflow_yaml(pipeline_id: str, version_id: str):
        """GET: return Argo Workflow YAML for one saved version."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph, _pipeline, _version = _pipeline_version_graph_or_404(
            neo4j_api_base_url,
            pipeline_id,
            version_id,
        )
        yaml_text = _build_argo_workflow_yaml_or_error(graph)
        response = make_response(yaml_text, 200)
        response.headers["Content-Type"] = "application/x-yaml; charset=utf-8"
        return response

    @public_api.route(
        "/api/v1/pipelines/<pipeline_id>/versions/<version_id>/artifacts/argo-bundle.zip",
        methods=["GET", "OPTIONS"],
    )
    @api_auth_required
    def get_pipeline_version_argo_bundle_zip(pipeline_id: str, version_id: str):
        """GET: return the Argo deployment bundle of one saved version as a ZIP download."""
        if request.method == "OPTIONS":
            return _preflight_response()
        graph, pipeline, version = _pipeline_version_graph_or_404(
            neo4j_api_base_url,
            pipeline_id,
            version_id,
        )
        public_version = _public_version(version)
        return _argo_bundle_zip_response_or_error(
            graph,
            f"{pipeline['id']}-{public_version['id']}",
        )

    @public_api.route("/api/v1/workflows", methods=["GET", "OPTIONS"])
    @api_auth_required
    def list_workflows():
        """GET: list one workflow per pipeline version.

        With ``include_download_urls=true`` each entry has signed MinIO URLs
        for the node files, valid SIGNED_URL_EXPIRES_SECONDS seconds.
        """
        if request.method == "OPTIONS":
            return _preflight_response()
        include_urls = _bool_query("include_download_urls", default=False)
        workflows = _list_workflows(neo4j_api_base_url, include_download_urls=include_urls)
        return jsonify({"workflows": workflows}), 200

    @public_api.route("/api/v1/workflows/versions", methods=["GET", "OPTIONS"])
    @api_auth_required
    def list_workflow_versions():
        """GET: list the version fields of every workflow, without download URLs."""
        if request.method == "OPTIONS":
            return _preflight_response()
        workflows = _list_workflows(neo4j_api_base_url, include_download_urls=False)
        return jsonify({
            "versions": [
                {
                    "workflow_id": workflow["id"],
                    "pipeline_id": workflow["pipeline_id"],
                    "version": workflow["version"],
                    "version_id": workflow["version_id"],
                    "version_name": workflow["version_name"],
                    "modified_at": workflow["modified_at"],
                }
                for workflow in workflows
            ]
        }), 200

    return public_api


def _configured_api_token() -> str:
    return os.getenv("API_AUTH_TOKEN", "").strip()


def _request_authorization_header() -> str | None:
    auth_header = request.headers.get("Authorization", "")
    return auth_header if auth_header else None


def _auth_readiness_checks() -> dict[str, str]:
    if is_auth_enabled():
        if os.getenv("KEYCLOAK_JWKS_URL", "").strip():
            return {"auth_mode": "keycloak", "keycloak_jwks_url": "configured"}
        return {"auth_mode": "keycloak", "keycloak_jwks_url": "missing"}
    if _configured_api_token():
        return {"auth_mode": "static_bearer", "api_auth_token": "configured"}
    return {"auth_mode": "static_bearer", "api_auth_token": "missing"}


def _auth_checks_ready(auth_checks: dict[str, str]) -> bool:
    if auth_checks["auth_mode"] == "keycloak":
        return auth_checks.get("keycloak_jwks_url") == "configured"
    return auth_checks.get("api_auth_token") == "configured"


def _upstream_readiness_checks(
    _neo4j_api_base_url: str | None,
    object_api_base_url: str | None,
) -> dict[str, str]:
    checks = {
        "graph_api": _health_status(check_graph_health),
    }
    if object_api_base_url:
        checks["object_api"] = _health_status(check_object_health)
    return checks


def _health_status(check_health) -> str:
    try:
        return "ready" if check_health() else "unavailable"
    except Exception:
        return "unavailable"


def _upstream_checks_ready(upstream_checks: dict[str, str]) -> bool:
    return all(status == "ready" for status in upstream_checks.values())


def _keycloak_public_error_code(error_name: str, status_code: int) -> str:
    if status_code == 503:
        return "auth_unavailable"
    if status_code >= 500:
        return "auth_misconfigured"
    return "unauthorized" if error_name.lower() == "unauthorized" else "forbidden"


def api_auth_required(route_handler):
    """Route decorator for the public API; OPTIONS requests pass without checks.

    With AUTH_ENABLED it validates the Keycloak token, resolves the workspace
    from the workspace header (404 if not a member, 503 with fixed text and the
    request id if the store fails; the cause is logged) and
    checks the role with auth.permissions (403). Without it the Bearer token
    must equal API_AUTH_TOKEN (401 missing, 403 wrong, 500 if unset) and the
    local principal is used. Sets ``g.inlumen_principal``.
    """
    @functools.wraps(route_handler)
    def decorated(*args, **kwargs):
        if request.method == "OPTIONS":
            return route_handler(*args, **kwargs)

        if is_auth_enabled():
            claims, error = validate_keycloak_bearer_token()
            if error is not None:
                return _error_response(
                    error.status_code,
                    _keycloak_public_error_code(error.error, error.status_code),
                    error.detail,
                    error.details,
                )
            try:
                g.inlumen_principal = resolve_principal(
                    claims or {}, request.headers.get(WORKSPACE_HEADER)
                )
            except WorkspaceAccessDenied:
                return _error_response(404, "not_found", "Workspace was not found")
            except WorkspaceStoreError as exc:
                # As in flask_setup: the exception text goes to the log only.
                request_id = log_exception(exc, 503)
                return _error_response(
                    503,
                    "workspace_unavailable",
                    "The workspace database is unavailable",
                    {"request_id": request_id},
                )
            except Exception:
                return _error_response(
                    503,
                    "workspace_unavailable",
                    "The workspace database could not be queried",
                )
            from auth.permissions import permits
            if not permits(g.inlumen_principal.workspace_role, request.method, request.path):
                return _error_response(403, "insufficient_permissions", "Your workspace role does not allow this action")
            return route_handler(*args, **kwargs)

        configured_token = _configured_api_token()
        if not configured_token:
            _log_event("api_auth_misconfigured", path=request.path)
            return _error_response(
                500,
                "api_auth_not_configured",
                "API authentication is not configured",
            )

        auth_header = request.headers.get("Authorization", "")
        scheme, separator, provided_token = auth_header.partition(" ")
        if not separator or scheme.lower() != "bearer" or not provided_token.strip():
            return _error_response(401, "unauthorized", "Missing Bearer token")

        if not hmac.compare_digest(provided_token.strip(), configured_token):
            return _error_response(403, "forbidden", "Invalid Bearer token")

        g.inlumen_principal = local_principal()
        return route_handler(*args, **kwargs)

    return decorated


def _preflight_response():
    return make_response("", 200)


def _error_response(
    status_code: int,
    code: str,
    message: str,
    details: Any | None = None,
):
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if details is not None:
        payload["error"]["details"] = details
    return jsonify(payload), status_code


def _log_event(event: str, **fields: Any) -> None:
    safe_fields = {
        key: value
        for key, value in fields.items()
        if "token" not in key.lower() and "authorization" not in key.lower()
    }
    LOGGER.info(json.dumps({"event": event, **safe_fields}, sort_keys=True, default=str))


def _json_body() -> dict[str, Any]:
    if not request.is_json:
        raise ApiError(400, "invalid_json", "Expected application/json request body")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_json", "Expected a JSON object request body")
    return payload


def _validate_pipeline_create_request(payload: dict[str, Any]) -> dict[str, str]:
    allowed_fields = {"name", "label", "description", "version"}
    unexpected_fields = sorted(set(payload) - allowed_fields)
    if unexpected_fields:
        raise ApiError(
            422,
            "validation_error",
            "Unexpected request field",
            {"fields": unexpected_fields},
        )

    name = _clean_string(payload.get("name"), "name", required=True, max_length=120)
    label = _clean_string(payload.get("label"), "label", required=False, max_length=120) or name
    description = _clean_string(
        payload.get("description"),
        "description",
        required=False,
        max_length=1000,
    )
    version = _clean_string(payload.get("version"), "version", required=False, max_length=80) or "Main"
    return {
        "name": name,
        "label": label,
        "description": description,
        "version": version,
    }


def _clean_string(
    value: Any,
    field_name: str,
    *,
    required: bool,
    max_length: int,
) -> str:
    if value is None:
        if required:
            raise ApiError(422, "validation_error", f"Missing required field: {field_name}")
        return ""
    if not isinstance(value, str):
        raise ApiError(422, "validation_error", f"Field must be a string: {field_name}")
    cleaned = value.strip()
    if required and not cleaned:
        raise ApiError(422, "validation_error", f"Field cannot be empty: {field_name}")
    if len(cleaned) > max_length:
        raise ApiError(
            422,
            "validation_error",
            f"Field is too long: {field_name}",
            {"max_length": max_length},
        )
    return cleaned


def _validate_id(field_name: str, value: str) -> str:
    cleaned = str(value or "").strip()
    if not ID_PATTERN.match(cleaned):
        raise ApiError(422, "validation_error", f"Invalid {field_name}")
    return cleaned


def _bool_query(name: str, *, default: bool) -> bool:
    raw_value = request.args.get(name)
    if raw_value is None or raw_value == "":
        return default
    normalized = raw_value.strip().lower()
    if normalized in ("1", "true", "yes"):
        return True
    if normalized in ("0", "false", "no"):
        return False
    raise ApiError(400, "invalid_query_parameter", f"Invalid boolean query parameter: {name}")


def _load_pipeline_graph(neo4j_api_base_url: str | None) -> dict[str, Any]:
    try:
        graph = run_async(
            fetch_pipeline_graph(
                neo4j_api_base_url,
                authorization=_request_authorization_header(),
            )
        )
    except Exception as error:
        _log_event("pipeline_graph_load_failed", error_type=type(error).__name__)
        raise ApiError(500, "backend_unavailable", "Pipeline backend unavailable") from error
    return graph if isinstance(graph, dict) else {}


def _load_pipeline_versions(
    neo4j_api_base_url: str | None,
    *,
    include_graph: bool,
) -> list[dict[str, Any]]:
    try:
        versions = run_async(
            fetch_pipeline_versions(
                neo4j_api_base_url,
                include_graph=include_graph,
                authorization=_request_authorization_header(),
            )
        )
    except Exception as error:
        _log_event("pipeline_versions_load_failed", error_type=type(error).__name__)
        raise ApiError(500, "backend_unavailable", "Pipeline backend unavailable") from error
    return versions if isinstance(versions, list) else []


def _create_pipeline(
    neo4j_api_base_url: str | None,
    payload: dict[str, str],
) -> dict[str, Any]:
    """Write the pipeline overview to the graph app and return the new pipeline summary.

    Graph errors give ApiError 500; a graph 4xx gives 400, 404 or 422. When the
    graph read afterwards finds no pipeline, the summary is built from the
    payload and the write response.
    """
    try:
        response = update_pipeline_overview(
            neo4j_api_base_url,
            payload,
            authorization=_request_authorization_header(),
        )
    except Exception as error:
        _log_event("pipeline_create_failed", error_type=type(error).__name__)
        raise ApiError(500, "backend_unavailable", "Pipeline backend unavailable") from error

    if response.status_code >= 500:
        raise ApiError(500, "backend_unavailable", "Pipeline backend unavailable")
    if response.status_code >= 400:
        raise ApiError(
            response.status_code if response.status_code in (400, 404, 422) else 400,
            "backend_rejected_request",
            "Pipeline backend rejected the request",
        )

    graph = _load_pipeline_graph(neo4j_api_base_url)
    pipeline = _pipeline_summary_from_graph(graph)
    if pipeline:
        return pipeline

    response_payload = _safe_response_json(response)
    return {
        "id": str(response_payload.get("pipeline_uid") or "design"),
        "name": payload["name"],
        "label": payload["label"],
        "description": payload["description"],
        "status": "design",
        "version": payload["version"],
        "active_version_id": str(response_payload.get("active_version_uid") or "main"),
        "active_version_name": payload["version"],
        "created_at": response_payload.get("created_at"),
        "updated_at": response_payload.get("updated_at"),
        "node_count": 0,
        "edge_count": 0,
        "step_count": 0,
    }


def _safe_response_json(response) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _pipeline_summary_from_graph(graph: dict[str, Any]) -> dict[str, Any] | None:
    pipeline = graph.get("pipeline") if isinstance(graph.get("pipeline"), dict) else {}
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    edges = graph.get("edges") if isinstance(graph.get("edges"), list) else []

    pipeline_id = str(pipeline.get("uid") or "").strip()
    if not pipeline_id and not nodes:
        return None

    updated_at = graph.get("updated_at") or pipeline.get("updated_at")
    name = str(pipeline.get("name") or pipeline.get("label") or "Design pipeline").strip()
    label = str(pipeline.get("label") or name).strip()
    active_version_name = str(
        pipeline.get("active_version_name")
        or pipeline.get("version")
        or "Main"
    ).strip()

    return {
        "id": pipeline_id or "design",
        "name": name,
        "label": label,
        "description": str(pipeline.get("description") or ""),
        "status": str(pipeline.get("status") or "design"),
        "version": str(pipeline.get("version") or active_version_name or "Main"),
        "active_version_id": str(pipeline.get("active_version_uid") or "main"),
        "active_version_name": active_version_name,
        "created_at": pipeline.get("created_at"),
        "updated_at": updated_at,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "step_count": int(pipeline.get("step_count") or len(nodes)),
    }


def _pipeline_id_matches(pipeline: dict[str, Any], requested_id: str) -> bool:
    aliases = {
        str(pipeline.get("id") or ""),
        str(pipeline.get("active_version_id") or ""),
    }
    aliases.discard("")
    if pipeline.get("id") == "design":
        aliases.add("design")
    return requested_id in aliases


def _pipeline_graph_or_404(
    neo4j_api_base_url: str | None,
    pipeline_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    requested_id = _validate_id("pipeline_id", pipeline_id)
    graph = _load_pipeline_graph(neo4j_api_base_url)
    pipeline = _pipeline_summary_from_graph(graph)
    if not pipeline or not _pipeline_id_matches(pipeline, requested_id):
        raise ApiError(404, "pipeline_not_found", "Pipeline not found")
    return graph, pipeline


def _pipeline_version_graph_or_404(
    neo4j_api_base_url: str | None,
    pipeline_id: str,
    version_id: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    active_graph, pipeline = _pipeline_graph_or_404(neo4j_api_base_url, pipeline_id)
    requested_version_id = _validate_id("version_id", version_id)
    versions = _load_pipeline_versions(neo4j_api_base_url, include_graph=True)
    if not versions:
        active_version = _active_graph_version(active_graph, pipeline)
        if _version_id_matches(active_version, requested_version_id):
            return active_graph, pipeline, active_version
        raise ApiError(404, "pipeline_version_not_found", "Pipeline version not found")

    for version in versions:
        if not _version_id_matches(version, requested_version_id):
            continue
        version_graph = version.get("graph") if isinstance(version.get("graph"), dict) else active_graph
        return version_graph, pipeline, version

    raise ApiError(404, "pipeline_version_not_found", "Pipeline version not found")


def _version_id_matches(version: dict[str, Any], requested_version_id: str) -> bool:
    aliases = {
        str(version.get("uid") or ""),
        str(version.get("id") or ""),
        str(version.get("name") or ""),
        str(version.get("version") or ""),
    }
    if bool(version.get("is_main")) or str(version.get("uid") or "") == "main":
        aliases.add("main")
        aliases.add("Main")
    aliases.discard("")
    return requested_version_id in aliases


def _build_dockerfile_artifacts_or_error(
    graph: dict[str, Any],
    *,
    require_attached_runtime: bool = False,
) -> dict[str, Any]:
    """Return the Dockerfiles and guardrails of every step of ``graph`` as a dict.

    ValueError and DeploymentArtifactValidationError become ApiError 422;
    other errors propagate (the blueprint answers 500).
    """
    try:
        from export.deployment_agents import generate_dockerfiles_with_agent

        steps = extract_pipeline_steps(graph)
        file_refs = [
            file_ref
            for step in steps
            for file_ref in step.get("files", [])
        ]
        filenames = [file_ref["filename"] for file_ref in file_refs]
        ids = [file_ref["step_id"] for file_ref in file_refs]
        dockerfiles = run_async(
            generate_dockerfiles_with_agent(
                filenames,
                ids,
                pipeline_graph=graph,
                file_refs=file_refs,
                require_attached_runtime=require_attached_runtime,
            )
        )
        if hasattr(dockerfiles, "model_dump"):
            return dockerfiles.model_dump()
        return dockerfiles.dict()
    except (ValueError, DeploymentArtifactValidationError) as error:
        raise ApiError(
            422,
            "artifact_generation_failed",
            str(error),
        ) from error


def _build_argo_workflow_yaml_or_error(graph: dict[str, Any]) -> str:
    dockerfiles = _build_dockerfile_artifacts_or_error(graph)
    try:
        return build_argo_workflow_yaml(graph, dockerfiles)
    except (ValueError, DeploymentArtifactValidationError) as error:
        raise ApiError(
            422,
            "artifact_generation_failed",
            str(error),
        ) from error


def _argo_bundle_zip_response_or_error(graph: dict[str, Any], name: str):
    # Same bundle as the editor's Argo export. Building it never contacts a
    # registry or cluster; that is left to whoever deploys the bundle.
    dockerfiles = _build_dockerfile_artifacts_or_error(graph, require_attached_runtime=True)
    try:
        bundle = build_deployment_bundle_files(
            graph,
            dockerfiles,
            targets={"argo": True, "dagster": False},
        )
    except (ValueError, DeploymentArtifactValidationError) as error:
        raise ApiError(
            422,
            "artifact_generation_failed",
            str(error),
        ) from error
    response = make_response(deployment_bundle_zip(bundle["files"]), 200)
    response.headers["Content-Type"] = "application/zip"
    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.") or "pipeline"
    response.headers["Content-Disposition"] = (
        f'attachment; filename="inlumen-argo-bundle-{safe_name}.zip"'
    )
    return response


def _public_version(version: dict[str, Any]) -> dict[str, Any]:
    modified_at = version.get("updated_at") or version.get("created_at")
    version_name = str(version.get("name") or version.get("version") or "Main")
    return {
        "id": str(version.get("uid") or "main"),
        "name": version_name,
        "version_name": version_name,
        "version": _version_from_modified_at(modified_at),
        "is_main": bool(version.get("is_main")),
        "created_at": version.get("created_at"),
        "modified_at": modified_at,
        "node_count": int(version.get("node_count") or 0),
        "edge_count": int(version.get("edge_count") or 0),
        "file_count": int(version.get("file_count") or 0),
    }


def _active_graph_version(
    graph: dict[str, Any],
    pipeline: dict[str, Any],
) -> dict[str, Any]:
    return {
        "uid": pipeline.get("active_version_id") or "main",
        "name": pipeline.get("active_version_name") or "Main",
        "version": pipeline.get("version") or "Main",
        "is_main": pipeline.get("active_version_id") in ("", None, "main"),
        "created_at": pipeline.get("created_at"),
        "updated_at": pipeline.get("updated_at") or graph.get("updated_at"),
        "node_count": pipeline.get("node_count") or 0,
        "edge_count": pipeline.get("edge_count") or 0,
        "file_count": len(_file_refs_from_graph(graph)),
        "graph": graph,
    }


def _list_workflows(
    neo4j_api_base_url: str | None,
    *,
    include_download_urls: bool,
) -> list[dict[str, Any]]:
    graph = _load_pipeline_graph(neo4j_api_base_url)
    pipeline = _pipeline_summary_from_graph(graph)
    if not pipeline:
        return []

    versions = _load_pipeline_versions(
        neo4j_api_base_url,
        include_graph=include_download_urls,
    )
    if not versions:
        versions = [_active_graph_version(graph, pipeline)]

    workflows = []
    for version in versions:
        version_graph = version.get("graph") if isinstance(version.get("graph"), dict) else graph
        workflows.append(
            _workflow_from_version(
                pipeline,
                version,
                version_graph,
                include_download_urls=include_download_urls,
            )
        )
    return workflows


def _workflow_from_version(
    pipeline: dict[str, Any],
    version: dict[str, Any],
    graph: dict[str, Any],
    *,
    include_download_urls: bool,
) -> dict[str, Any]:
    version_id = str(version.get("uid") or pipeline.get("active_version_id") or "main")
    modified_at = version.get("updated_at") or version.get("created_at") or pipeline.get("updated_at")
    version_name = str(version.get("name") or version.get("version") or pipeline.get("version") or "Main")
    derived_version = _version_from_modified_at(modified_at)
    workflow_id = _workflow_id(pipeline["id"], version_id, derived_version)
    access_urls = _access_urls_from_graph(graph) if include_download_urls else []

    return {
        "id": workflow_id,
        "workflow_id": workflow_id,
        "name": f"{pipeline['name']} - {version_name}",
        "pipeline_id": pipeline["id"],
        "pipeline_ids": [pipeline["id"]],
        "version_id": version_id,
        "version_name": version_name,
        "version": derived_version,
        "modified_at": modified_at,
        "node_count": int(version.get("node_count") or pipeline.get("node_count") or 0),
        "edge_count": int(version.get("edge_count") or pipeline.get("edge_count") or 0),
        "file_count": int(version.get("file_count") or len(_file_refs_from_graph(graph))),
        "download_url": access_urls[0]["url"] if access_urls else None,
        "access_urls": access_urls,
    }


def _workflow_id(pipeline_id: str, version_id: str, derived_version: str) -> str:
    raw_id = f"workflow-{pipeline_id}-{version_id}-{derived_version}"
    return re.sub(r"[^A-Za-z0-9_.:-]+", "-", raw_id).strip("-")[:180]


def _version_from_modified_at(modified_at: Any) -> str:
    parsed = _parse_datetime(modified_at)
    if parsed is None:
        return "v-unknown"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    return f"v{parsed.strftime('%Y%m%dT%H%M%SZ')}"


def _parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp; return None when it cannot be parsed.

    The fallback accepts a trailing Z, more than six fraction digits and a
    +HHMM offset, which ``datetime.fromisoformat`` refuses before Python 3.11.
    """
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None

    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        pass

    match = re.match(
        r"^(?P<base>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})"
        r"(?P<fraction>\.\d+)?(?P<tz>Z|[+-]\d{2}:?\d{2})?$",
        text,
    )
    if not match:
        return None

    fraction = match.group("fraction") or ""
    if fraction:
        fraction_digits = fraction[1:7].ljust(6, "0")
        fraction = f".{fraction_digits}"
    timezone_text = match.group("tz") or ""
    if timezone_text == "Z":
        timezone_text = "+00:00"
    elif timezone_text and ":" not in timezone_text:
        timezone_text = f"{timezone_text[:3]}:{timezone_text[3:]}"

    try:
        return datetime.fromisoformat(f"{match.group('base')}{fraction}{timezone_text}")
    except ValueError:
        return None


def _file_refs_from_graph(graph: dict[str, Any]) -> list[dict[str, str]]:
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    refs: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()

    for node in nodes:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        step_id = str(data.get("flow_id") or node.get("id") or data.get("id") or "").strip()
        if not step_id:
            continue

        default_bucket = node_bucket_name(step_id)
        raw_files = data.get("file_buckets") if isinstance(data.get("file_buckets"), list) else data.get("files")
        if not isinstance(raw_files, list):
            continue

        for item in raw_files:
            file_ref = _file_ref_from_item(item, default_bucket, step_id)
            if not file_ref:
                continue
            key = (file_ref["step_id"], file_ref["bucket"], file_ref["object_name"])
            if key in seen:
                continue
            seen.add(key)
            refs.append(file_ref)
    return refs


def _file_ref_from_item(
    item: Any,
    default_bucket: str,
    step_id: str,
) -> dict[str, str] | None:
    filename = ""
    bucket = default_bucket
    object_name = ""

    if isinstance(item, str):
        filename = item.strip()
        object_name = filename
    elif isinstance(item, dict):
        filename = str(item.get("filename") or item.get("name") or item.get("object_name") or "").strip()
        bucket = str(item.get("snapshot_bucket") or item.get("bucket") or default_bucket).strip().lower()
        object_name = str(item.get("snapshot_object") or item.get("object_name") or filename).strip()

    if not filename or not bucket or not object_name:
        return None
    return {
        "step_id": step_id,
        "filename": filename,
        "bucket": bucket,
        "object_name": object_name,
    }


def _access_urls_from_graph(graph: dict[str, Any]) -> list[dict[str, Any]]:
    access_urls: list[dict[str, Any]] = []
    for file_ref in _file_refs_from_graph(graph):
        signed_url = generate_signed_url(
            file_ref["bucket"],
            file_ref["object_name"],
            expires_seconds=SIGNED_URL_EXPIRES_SECONDS,
        )
        if not signed_url:
            continue
        access_urls.append({
            "step_id": file_ref["step_id"],
            "name": file_ref["filename"],
            "url": signed_url,
            "expires_in_seconds": SIGNED_URL_EXPIRES_SECONDS,
        })
    return access_urls


def generate_signed_url(
    bucket_name: str,
    object_name: str,
    *,
    expires_seconds: int = SIGNED_URL_EXPIRES_SECONDS,
) -> str | None:
    """Return a presigned MinIO GET URL for the object, or None on empty input or error.

    The URL stays valid ``expires_seconds`` seconds. Errors are logged with
    their type only.
    """
    bucket = str(bucket_name or "").strip()
    object_key = str(object_name or "").strip()
    if not bucket or not object_key:
        return None
    try:
        client = get_minio_client()
        return client.presigned_get_object(
            bucket,
            object_key,
            expires=timedelta(seconds=expires_seconds),
        )
    except Exception as error:
        _log_event("signed_url_generation_failed", error_type=type(error).__name__)
        return None


def build_openapi_schema() -> dict[str, Any]:
    """Return the OpenAPI 3.0.3 document served at /openapi.json.

    It covers the /api/v1 routes of this module and the UI routes of the
    gateway (added by the ``_ui_api_openapi_*`` helpers).
    """
    protected_responses = {
        "400": {"$ref": "#/components/responses/BadRequest"},
        "401": {"$ref": "#/components/responses/Unauthorized"},
        "403": {"$ref": "#/components/responses/Forbidden"},
        "422": {"$ref": "#/components/responses/ValidationError"},
        "500": {"$ref": "#/components/responses/InternalError"},
    }
    not_found_responses = {
        **protected_responses,
        "404": {"$ref": "#/components/responses/NotFound"},
    }

    schema = {
        "openapi": "3.0.3",
        "info": {
            "title": "inLUMEN Gateway API",
            "version": API_VERSION,
            "description": "Gateway API for UI-equivalent pipeline editing, workflow discovery, and deployment artifact access.",
        },
        "servers": [{"url": "/"}],
        "tags": [
            {"name": "Pipelines", "description": "Pipeline creation, lookup, listing, and versions."},
            {"name": "Artifacts", "description": "Generated Dockerfiles and Argo Workflow YAML for pipelines."},
            {"name": "Workflows", "description": "Argo Workflow metadata and version discovery."},
            {"name": "Health", "description": "Public service health and readiness checks."},
        ],
        "security": [{"bearerAuth": []}],
        "paths": {
            "/health": {
                "get": {
                    "tags": ["Health"],
                    "summary": "Health check",
                    "operationId": "health",
                    "security": [],
                    "responses": {
                        "200": {
                            "description": "The service is alive.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/HealthResponse"}
                                }
                            },
                        }
                    },
                }
            },
            "/ready": {
                "get": {
                    "tags": ["Health"],
                    "summary": "Readiness check",
                    "operationId": "readiness",
                    "security": [],
                    "responses": {
                        "200": {
                            "description": "The service is ready.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/ReadinessResponse"}
                                }
                            },
                        },
                        "503": {"description": "The service is not ready."},
                    },
                }
            },
            "/openapi.json": {
                "get": {
                    "tags": ["Health"],
                    "summary": "OpenAPI JSON schema",
                    "operationId": "openapiJson",
                    "responses": {
                        "200": {
                            "description": "OpenAPI 3 schema.",
                            "content": {
                                "application/json": {
                                    "schema": {"type": "object"}
                                }
                            },
                        },
                        "401": {"$ref": "#/components/responses/Unauthorized"},
                        "403": {"$ref": "#/components/responses/Forbidden"},
                        "500": {"$ref": "#/components/responses/InternalError"},
                    },
                }
            },
            "/api/v1/pipelines": {
                "get": {
                    "tags": ["Pipelines"],
                    "summary": "List pipelines",
                    "operationId": "listPipelines",
                    "responses": {
                        "200": {
                            "description": "Pipeline list.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/PipelineListResponse"}
                                }
                            },
                        },
                        **protected_responses,
                    },
                },
                "post": {
                    "tags": ["Pipelines"],
                    "summary": "Create the design pipeline",
                    "operationId": "createPipeline",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {"$ref": "#/components/schemas/PipelineCreateRequest"}
                            }
                        },
                    },
                    "responses": {
                        "201": {
                            "description": "Pipeline created.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/PipelineResponse"}
                                }
                            },
                        },
                        **protected_responses,
                    },
                },
            },
            "/api/v1/pipelines/{pipeline_id}": {
                "get": {
                    "tags": ["Pipelines"],
                    "summary": "Fetch a pipeline",
                    "operationId": "getPipeline",
                    "parameters": [{"$ref": "#/components/parameters/PipelineId"}],
                    "responses": {
                        "200": {
                            "description": "Pipeline and graph.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/PipelineGraphResponse"}
                                }
                            },
                        },
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/versions": {
                "get": {
                    "tags": ["Pipelines"],
                    "summary": "List pipeline versions",
                    "operationId": "listPipelineVersions",
                    "parameters": [{"$ref": "#/components/parameters/PipelineId"}],
                    "responses": {
                        "200": {
                            "description": "Pipeline versions.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/PipelineVersionListResponse"}
                                }
                            },
                        },
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/artifacts/dockerfiles": {
                "get": {
                    "tags": ["Artifacts"],
                    "summary": "Generate Dockerfiles for a pipeline",
                    "operationId": "getPipelineDockerfiles",
                    "parameters": [{"$ref": "#/components/parameters/PipelineId"}],
                    "responses": {
                        "200": {
                            "description": "Generated Dockerfiles for the active pipeline graph.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/DockerfileArtifactsResponse"}
                                }
                            },
                        },
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/artifacts/argo-workflow.yaml": {
                "get": {
                    "tags": ["Artifacts"],
                    "summary": "Generate Argo Workflow YAML for a pipeline",
                    "operationId": "getPipelineArgoWorkflowYaml",
                    "parameters": [{"$ref": "#/components/parameters/PipelineId"}],
                    "responses": {
                        "200": {
                            "description": "Generated Argo Workflow YAML for the active pipeline graph.",
                            "content": {
                                "application/x-yaml": {
                                    "schema": {"type": "string"}
                                }
                            },
                        },
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/artifacts/argo-bundle.zip": {
                "get": {
                    "tags": ["Artifacts"],
                    "summary": "Export a self-contained Argo Workflows bundle for a pipeline",
                    "description": "ZIP with the workflow, the shared image build context, step code, inputs, scripts and cluster setup templates. Building the image and running the workflow happen outside inLUMEN.",
                    "operationId": "getPipelineArgoBundleZip",
                    "parameters": [{"$ref": "#/components/parameters/PipelineId"}],
                    "responses": {
                        "200": {
                            "description": "Argo bundle ZIP for the active pipeline graph.",
                            "content": {
                                "application/zip": {
                                    "schema": {"type": "string", "format": "binary"}
                                }
                            },
                        },
                        "422": {"description": "The pipeline has no attached runtime code or cannot be exported."},
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/versions/{version_id}/artifacts/dockerfiles": {
                "get": {
                    "tags": ["Artifacts"],
                    "summary": "Generate Dockerfiles for a pipeline version",
                    "operationId": "getPipelineVersionDockerfiles",
                    "parameters": [
                        {"$ref": "#/components/parameters/PipelineId"},
                        {"$ref": "#/components/parameters/VersionId"},
                    ],
                    "responses": {
                        "200": {
                            "description": "Generated Dockerfiles for the selected pipeline version.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/DockerfileArtifactsResponse"}
                                }
                            },
                        },
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/versions/{version_id}/artifacts/argo-workflow.yaml": {
                "get": {
                    "tags": ["Artifacts"],
                    "summary": "Generate Argo Workflow YAML for a pipeline version",
                    "operationId": "getPipelineVersionArgoWorkflowYaml",
                    "parameters": [
                        {"$ref": "#/components/parameters/PipelineId"},
                        {"$ref": "#/components/parameters/VersionId"},
                    ],
                    "responses": {
                        "200": {
                            "description": "Generated Argo Workflow YAML for the selected pipeline version.",
                            "content": {
                                "application/x-yaml": {
                                    "schema": {"type": "string"}
                                }
                            },
                        },
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/pipelines/{pipeline_id}/versions/{version_id}/artifacts/argo-bundle.zip": {
                "get": {
                    "tags": ["Artifacts"],
                    "summary": "Export a self-contained Argo Workflows bundle for a pipeline version",
                    "description": "ZIP with the workflow, the shared image build context, step code, inputs, scripts and cluster setup templates. Building the image and running the workflow happen outside inLUMEN.",
                    "operationId": "getPipelineVersionArgoBundleZip",
                    "parameters": [
                        {"$ref": "#/components/parameters/PipelineId"},
                        {"$ref": "#/components/parameters/VersionId"},
                    ],
                    "responses": {
                        "200": {
                            "description": "Argo bundle ZIP for the selected pipeline version.",
                            "content": {
                                "application/zip": {
                                    "schema": {"type": "string", "format": "binary"}
                                }
                            },
                        },
                        "422": {"description": "The pipeline has no attached runtime code or cannot be exported."},
                        **not_found_responses,
                    },
                }
            },
            "/api/v1/workflows": {
                "get": {
                    "tags": ["Workflows"],
                    "summary": "List available Argo Workflows",
                    "operationId": "listWorkflows",
                    "parameters": [{"$ref": "#/components/parameters/IncludeDownloadUrls"}],
                    "responses": {
                        "200": {
                            "description": "Available workflow metadata.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/WorkflowListResponse"}
                                }
                            },
                        },
                        **protected_responses,
                    },
                }
            },
            "/api/v1/workflows/versions": {
                "get": {
                    "tags": ["Workflows"],
                    "summary": "List workflow versions derived from modification dates",
                    "operationId": "listWorkflowVersions",
                    "responses": {
                        "200": {
                            "description": "Workflow versions.",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/WorkflowVersionListResponse"}
                                }
                            },
                        },
                        **protected_responses,
                    },
                }
            },
        },
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT or opaque API token",
                    "description": "Use `Authorization: Bearer <token>`. With `AUTH_ENABLED=true`, this must be a Keycloak JWT. Otherwise, use `API_AUTH_TOKEN`.",
                }
            },
            "parameters": {
                "PipelineId": {
                    "name": "pipeline_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1, "maxLength": 160},
                },
                "VersionId": {
                    "name": "version_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1, "maxLength": 160},
                },
                "IncludeDownloadUrls": {
                    "name": "include_download_urls",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "boolean", "default": False},
                },
            },
            "responses": {
                "BadRequest": {"description": "Bad request.", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}},
                "Unauthorized": {"description": "Missing bearer token.", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}},
                "Forbidden": {"description": "Invalid bearer token.", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}},
                "NotFound": {"description": "Resource not found.", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}},
                "ValidationError": {"description": "Validation failed.", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}},
                "InternalError": {"description": "Internal server error.", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}}},
            },
            "schemas": {
                "ErrorResponse": {
                    "type": "object",
                    "required": ["error"],
                    "properties": {
                        "error": {
                            "type": "object",
                            "required": ["code", "message"],
                            "properties": {
                                "code": {"type": "string"},
                                "message": {"type": "string"},
                                "details": {"type": "object"},
                            },
                        }
                    },
                },
                "HealthResponse": {
                    "type": "object",
                    "required": ["status"],
                    "properties": {"status": {"type": "string", "example": "ok"}},
                },
                "ReadinessResponse": {
                    "type": "object",
                    "required": ["status", "checks"],
                    "properties": {
                        "status": {"type": "string"},
                        "checks": {"type": "object", "additionalProperties": {"type": "string"}},
                    },
                },
                "PipelineCreateRequest": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {
                        "name": {"type": "string", "maxLength": 120},
                        "label": {"type": "string", "maxLength": 120},
                        "description": {"type": "string", "maxLength": 1000},
                        "version": {"type": "string", "maxLength": 80, "default": "Main"},
                    },
                    "additionalProperties": False,
                },
                "Pipeline": {
                    "type": "object",
                    "required": ["id", "name", "status", "node_count", "edge_count"],
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "label": {"type": "string"},
                        "description": {"type": "string"},
                        "status": {"type": "string"},
                        "version": {"type": "string"},
                        "active_version_id": {"type": "string"},
                        "active_version_name": {"type": "string"},
                        "created_at": {"type": "string", "nullable": True},
                        "updated_at": {"type": "string", "nullable": True},
                        "node_count": {"type": "integer"},
                        "edge_count": {"type": "integer"},
                        "step_count": {"type": "integer"},
                    },
                },
                "PipelineResponse": {
                    "type": "object",
                    "required": ["pipeline"],
                    "properties": {"pipeline": {"$ref": "#/components/schemas/Pipeline"}},
                },
                "PipelineListResponse": {
                    "type": "object",
                    "required": ["pipelines"],
                    "properties": {
                        "pipelines": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Pipeline"},
                        }
                    },
                },
                "PipelineGraphResponse": {
                    "type": "object",
                    "required": ["pipeline", "graph"],
                    "properties": {
                        "pipeline": {"$ref": "#/components/schemas/Pipeline"},
                        "graph": {"type": "object"},
                    },
                },
                "PipelineVersion": {
                    "type": "object",
                    "required": ["id", "version", "modified_at"],
                    "properties": {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "version_name": {"type": "string"},
                        "version": {"type": "string", "description": "Version derived from modification date."},
                        "is_main": {"type": "boolean"},
                        "created_at": {"type": "string", "nullable": True},
                        "modified_at": {"type": "string", "nullable": True},
                        "node_count": {"type": "integer"},
                        "edge_count": {"type": "integer"},
                        "file_count": {"type": "integer"},
                    },
                },
                "PipelineVersionListResponse": {
                    "type": "object",
                    "required": ["pipeline_id", "versions"],
                    "properties": {
                        "pipeline_id": {"type": "string"},
                        "versions": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/PipelineVersion"},
                        },
                    },
                },
                "DockerfileArtifact": {
                    "type": "object",
                    "required": ["dockerfile_filename", "content", "flow_id", "image", "command", "files"],
                    "properties": {
                        "dockerfile_filename": {"type": "string"},
                        "content": {"type": "string"},
                        "flow_id": {"type": "string"},
                        "image": {"type": "string"},
                        "command": {"type": "array", "items": {"type": "string"}},
                        "files": {"type": "array", "items": {"type": "string"}},
                        "generator": {"type": "string"},
                        "configuration_hash": {"type": "string"},
                        "build_manifest": {"type": "string"},
                    },
                },
                "DockerfileArtifactsResponse": {
                    "type": "object",
                    "required": ["pipeline_id", "version_id", "version_name", "dockerfiles", "guardrails"],
                    "properties": {
                        "pipeline_id": {"type": "string"},
                        "version_id": {"type": "string"},
                        "version_name": {"type": "string"},
                        "dockerfiles": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/DockerfileArtifact"},
                        },
                        "runtime_artifacts": {
                            "type": "array",
                            "items": {"type": "object"},
                        },
                        "deployment_files": {
                            "type": "array",
                            "items": {"type": "object"},
                        },
                        "guardrails": {
                            "type": "object",
                            "properties": {
                                "valid": {"type": "boolean"},
                                "checks": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                },
                "AccessUrl": {
                    "type": "object",
                    "required": ["name", "url", "expires_in_seconds"],
                    "properties": {
                        "step_id": {"type": "string"},
                        "name": {"type": "string"},
                        "url": {"type": "string", "format": "uri"},
                        "expires_in_seconds": {"type": "integer"},
                    },
                },
                "Workflow": {
                    "type": "object",
                    "required": ["id", "pipeline_id", "pipeline_ids", "version", "modified_at"],
                    "properties": {
                        "id": {"type": "string"},
                        "workflow_id": {"type": "string"},
                        "name": {"type": "string"},
                        "pipeline_id": {"type": "string"},
                        "pipeline_ids": {"type": "array", "items": {"type": "string"}},
                        "version_id": {"type": "string"},
                        "version_name": {"type": "string"},
                        "version": {"type": "string"},
                        "modified_at": {"type": "string", "nullable": True},
                        "node_count": {"type": "integer"},
                        "edge_count": {"type": "integer"},
                        "file_count": {"type": "integer"},
                        "download_url": {"type": "string", "format": "uri", "nullable": True},
                        "access_urls": {"type": "array", "items": {"$ref": "#/components/schemas/AccessUrl"}},
                    },
                },
                "WorkflowListResponse": {
                    "type": "object",
                    "required": ["workflows"],
                    "properties": {
                        "workflows": {
                            "type": "array",
                            "items": {"$ref": "#/components/schemas/Workflow"},
                        }
                    },
                },
                "WorkflowVersionListResponse": {
                    "type": "object",
                    "required": ["versions"],
                    "properties": {
                        "versions": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "workflow_id": {"type": "string"},
                                    "pipeline_id": {"type": "string"},
                                    "version": {"type": "string"},
                                    "version_id": {"type": "string"},
                                    "version_name": {"type": "string"},
                                    "modified_at": {"type": "string", "nullable": True},
                                },
                            },
                        }
                    },
                },
            },
        },
    }

    schema["tags"].extend([
        {"name": "Canvas Graph", "description": "Node and edge operations used by the inLUMEN canvas."},
        {"name": "Pipeline State", "description": "Current graph, overview metadata, and saved design versions."},
        {"name": "Pipeline Runs", "description": "Durable background pipeline execution lifecycle."},
        {"name": "Files", "description": "Node file upload, deletion, reading, and text updates."},
        {"name": "Agentic", "description": "Agent-assisted chat and deployment artifact generation used by the UI."},
        {"name": "Settings", "description": "LLM configuration metadata used by the UI."},
    ])
    schema["paths"].update(_ui_api_openapi_paths(protected_responses, not_found_responses))
    schema["components"]["parameters"].update(_ui_api_openapi_parameters())
    schema["components"]["schemas"].update(_ui_api_openapi_schemas())
    return schema


def _json_request(schema_ref: str, *, required: bool = True) -> dict[str, Any]:
    return {
        "required": required,
        "content": {
            "application/json": {
                "schema": {"$ref": schema_ref},
            }
        },
    }


def _json_response(schema_ref: str, description: str = "Successful response.") -> dict[str, Any]:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": {"$ref": schema_ref},
            }
        },
    }


def _ui_api_openapi_paths(
    protected_responses: dict[str, Any],
    not_found_responses: dict[str, Any],
) -> dict[str, Any]:
    """Return the OpenAPI path items of the gateway routes used by the UI."""
    generic_ok = {
        "200": _json_response("#/components/schemas/AnyObject"),
        **protected_responses,
    }
    version_response = {
        "200": _json_response("#/components/schemas/PipelineVersionMutationResponse"),
        **protected_responses,
    }

    return {
        "/api/graph/nodes": {
            "post": {
                "tags": ["Canvas Graph"],
                "summary": "Create a canvas node",
                "operationId": "createCanvasNode",
                "requestBody": _json_request("#/components/schemas/NodeCreateRequest"),
                "responses": generic_ok,
            },
            "delete": {
                "tags": ["Canvas Graph"],
                "summary": "Clear all canvas nodes and associated node file buckets",
                "operationId": "clearCanvasGraph",
                "responses": generic_ok,
            },
        },
        "/api/graph/nodes/{node_id}": {
            "delete": {
                "tags": ["Canvas Graph"],
                "summary": "Delete a canvas node and its file bucket",
                "operationId": "deleteCanvasNode",
                "parameters": [{"$ref": "#/components/parameters/NodeId"}],
                "responses": not_found_responses,
            },
        },
        "/api/graph/nodes/properties": {
            "post": {
                "tags": ["Canvas Graph"],
                "summary": "Update canvas node properties",
                "operationId": "updateCanvasNodeProperties",
                "requestBody": _json_request("#/components/schemas/NodeUpdateRequest"),
                "responses": generic_ok,
            },
        },
        "/api/graph/nodes/position": {
            "post": {
                "tags": ["Canvas Graph"],
                "summary": "Update canvas node position",
                "operationId": "updateCanvasNodePosition",
                "requestBody": _json_request("#/components/schemas/NodePositionUpdateRequest"),
                "responses": generic_ok,
            },
        },
        "/api/graph/edges": {
            "post": {
                "tags": ["Canvas Graph"],
                "summary": "Create a canvas edge",
                "operationId": "createCanvasEdge",
                "requestBody": _json_request("#/components/schemas/EdgeMutationRequest"),
                "responses": generic_ok,
            },
            "delete": {
                "tags": ["Canvas Graph"],
                "summary": "Delete a canvas edge",
                "operationId": "deleteCanvasEdge",
                "requestBody": _json_request("#/components/schemas/EdgeMutationRequest"),
                "responses": generic_ok,
            },
        },
        "/api/pipeline/graph": {
            "get": {
                "tags": ["Pipeline State"],
                "summary": "Fetch the current UI graph",
                "operationId": "getCurrentPipelineGraph",
                "responses": {
                    "200": _json_response("#/components/schemas/ReactFlowGraph", "Current pipeline graph."),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline-runs/capabilities": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Inspect the configured background execution adapter",
                "operationId": "getPipelineRunCapabilities",
                "responses": {
                    "200": _json_response("#/components/schemas/RunnerCapabilities"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline-runs/workload": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Observe anonymous global execution and queue counts",
                "operationId": "getExecutionWorkload",
                "responses": {"200": _json_response("#/components/schemas/ExecutionWorkload"), **protected_responses},
            },
        },
        "/api/pipeline-runs": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "List recent background pipeline runs",
                "operationId": "listPipelineRuns",
                "parameters": [{
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
                }],
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineRunListResponse"),
                    **protected_responses,
                },
            },
            "post": {
                "tags": ["Pipeline Runs"],
                "summary": "Submit the current pipeline as a durable background run",
                "operationId": "createPipelineRun",
                "requestBody": _json_request("#/components/schemas/PipelineRunStartRequest", required=False),
                "responses": {
                    "202": _json_response("#/components/schemas/PipelineRunRecord", "Background run accepted."),
                    "429": _json_response(
                        "#/components/schemas/ErrorResponse",
                        "The bounded background-run capacity is full.",
                    ),
                    **protected_responses,
                },
            },
            "delete": {
                "tags": ["Pipeline Runs"],
                "summary": "Cancel active runs and delete all run history and outputs",
                "operationId": "clearPipelineRuns",
                "responses": {
                    "200": _json_response("#/components/schemas/AnyObject"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline-runs/{run_id}": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Fetch current background run state",
                "operationId": "getPipelineRun",
                "parameters": [{"$ref": "#/components/parameters/RunId"}],
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineRunRecord"),
                    **not_found_responses,
                },
            },
            "delete": {
                "tags": ["Pipeline Runs"],
                "summary": "Idempotently request background run cancellation",
                "operationId": "cancelPipelineRun",
                "parameters": [{"$ref": "#/components/parameters/RunId"}],
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineRunRecord"),
                    **not_found_responses,
                },
            },
        },
        "/api/pipeline-runs/{run_id}/events": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Fetch incremental background run events",
                "operationId": "getPipelineRunEvents",
                "parameters": [
                    {"$ref": "#/components/parameters/RunId"},
                    {
                        "name": "after",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "integer", "minimum": 0, "default": 0},
                    },
                ],
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineRunEventsResponse"),
                    **not_found_responses,
                },
            },
        },
        "/api/pipeline-runs/{run_id}/bundle": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Download the exact Dagster snapshot used by a run",
                "operationId": "downloadPipelineRunBundle",
                "parameters": [{"$ref": "#/components/parameters/RunId"}],
                "responses": {
                    "200": {
                        "description": "Tested Dagster bundle ZIP.",
                        "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
                    },
                    **not_found_responses,
                },
            },
        },
        "/api/pipeline-runs/{run_id}/outputs/{output_path}": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Download a produced pipeline artifact",
                "operationId": "downloadPipelineRunOutput",
                "parameters": [
                    {"$ref": "#/components/parameters/RunId"},
                    {
                        "name": "output_path",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string", "minLength": 1},
                    },
                    {
                        "name": "disposition",
                        "in": "query",
                        "required": False,
                        "description": "Use inline to display the artifact in the browser instead of saving it.",
                        "schema": {"type": "string", "enum": ["attachment", "inline"], "default": "attachment"},
                    },
                ],
                "responses": {
                    "200": {
                        "description": "Pipeline output artifact.",
                        "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
                    },
                    **not_found_responses,
                },
            },
        },
        "/api/pipeline-runs/{run_id}/preview/{output_path}": {
            "get": {
                "tags": ["Pipeline Runs"],
                "summary": "Preview a produced pipeline artifact without downloading it",
                "description": (
                    "Returns a bounded preview: table rows (CSV, TSV, JSON Lines), a parsed JSON value, "
                    "a text window, or metadata for media and binary files. Tables and text are paged by "
                    "byte offset; pass next_offset from the previous response as offset to continue."
                ),
                "operationId": "previewPipelineRunOutput",
                "parameters": [
                    {"$ref": "#/components/parameters/RunId"},
                    {
                        "name": "output_path",
                        "in": "path",
                        "required": True,
                        "schema": {"type": "string", "minLength": 1},
                    },
                    {"name": "offset", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 0}},
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1}},
                ],
                "responses": {
                    "200": {
                        "description": "Bounded preview of the artifact.",
                        "content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}},
                    },
                    **not_found_responses,
                },
            },
        },
        "/api/pipeline/updated-at": {
            "get": {
                "tags": ["Pipeline State"],
                "summary": "Fetch the current pipeline update timestamp",
                "operationId": "getPipelineUpdatedAt",
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineUpdatedAtResponse"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline/history/restore": {
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Restore an Undo or Redo snapshot and record one provenance event",
                "operationId": "restorePipelineGraphHistory",
                "requestBody": _json_request("#/components/schemas/PipelineHistoryRestoreRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/AnyObject"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline/overview": {
            "get": {
                "tags": ["Pipeline State"],
                "summary": "Fetch pipeline overview metadata",
                "operationId": "getPipelineOverview",
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineOverviewMetadata"),
                    **protected_responses,
                },
            },
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Update pipeline overview metadata",
                "operationId": "updatePipelineOverview",
                "requestBody": _json_request("#/components/schemas/PipelineOverviewUpdateRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineOverviewMetadata"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline/versions": {
            "get": {
                "tags": ["Pipeline State"],
                "summary": "List saved UI pipeline versions",
                "operationId": "listUiPipelineVersions",
                "responses": {
                    "200": _json_response("#/components/schemas/UiPipelineVersionListResponse"),
                    **protected_responses,
                },
            },
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Save a new UI pipeline version",
                "operationId": "saveUiPipelineVersion",
                "requestBody": _json_request("#/components/schemas/PipelineVersionSaveRequest"),
                "responses": version_response,
            },
            "delete": {
                "tags": ["Pipeline State"],
                "summary": "Delete a UI pipeline version",
                "operationId": "deleteUiPipelineVersion",
                "requestBody": _json_request("#/components/schemas/PipelineVersionUidRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineVersionDeleteResponse"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline/versions/main": {
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Save the Main UI pipeline version",
                "operationId": "saveMainPipelineVersion",
                "requestBody": _json_request("#/components/schemas/PipelineGraphSaveRequest"),
                "responses": version_response,
            },
        },
        "/api/pipeline/versions/active": {
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Save the active UI pipeline version",
                "operationId": "saveActivePipelineVersion",
                "requestBody": _json_request("#/components/schemas/PipelineActiveVersionSaveRequest"),
                "responses": version_response,
            },
        },
        "/api/pipeline/versions/restore": {
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Restore a saved UI pipeline version",
                "operationId": "restorePipelineVersion",
                "requestBody": _json_request("#/components/schemas/PipelineVersionUidRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineVersionRestoreResponse"),
                    **protected_responses,
                },
            },
        },
        "/api/pipeline/versions/set-main": {
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Promote a saved UI pipeline version to Main",
                "operationId": "setPipelineVersionAsMain",
                "requestBody": _json_request("#/components/schemas/PipelineVersionUidRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/PipelineVersionRestoreResponse"),
                    **protected_responses,
                },
            },
        },
        "/api/workspace/clear-all": {
            "post": {
                "tags": ["Pipeline State"],
                "summary": "Clear Main, delete non-main versions, reset the chat session, and clean provenance",
                "operationId": "clearPipelineWorkspace",
                "requestBody": _json_request("#/components/schemas/WorkspaceClearAllRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/WorkspaceClearAllResponse"),
                    **protected_responses,
                },
            },
        },
        "/api/provenance/report": {
            "get": {
                "tags": ["Pipeline State"],
                "summary": "Download a PDF provenance report for a pipeline version",
                "operationId": "downloadProvenanceReport",
                "parameters": [
                    {
                        "name": "version_uid",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "string"},
                        "description": "Pipeline version uid. Defaults to the active version.",
                    }
                ],
                "responses": {
                    "200": {
                        "description": "PDF provenance report.",
                        "content": {
                            "application/pdf": {
                                "schema": {"type": "string", "format": "binary"}
                            }
                        },
                    },
                    **protected_responses,
                },
            },
        },
        "/api/provenance/prov-o": {
            "get": {
                "tags": ["Pipeline State"],
                "summary": "Download PROV-O provenance as JSON-LD for a pipeline version or run",
                "operationId": "downloadProvOProvenance",
                "parameters": [
                    {
                        "name": "version_uid",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "string"},
                        "description": "Pipeline version uid. Defaults to the active version.",
                    },
                    {
                        "name": "run_id",
                        "in": "query",
                        "required": False,
                        "schema": {"type": "string"},
                        "description": (
                            "Pipeline run id. Returns the run's lineage instead: each step, the "
                            "artifacts it used and generated, linked by content digest."
                        ),
                    },
                ],
                "responses": {
                    "200": {
                        "description": "PROV-O JSON-LD provenance document.",
                        "content": {
                            "application/ld+json": {
                                "schema": {"type": "object", "additionalProperties": True}
                            }
                        },
                    },
                    **protected_responses,
                },
            },
        },
        "/api/files": {
            "get": {
                "tags": ["Files"],
                "summary": "List files attached to graph nodes",
                "operationId": "listNodeFiles",
                "responses": {
                    "200": {
                        "description": "Attached node files.",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "array",
                                    "items": {"$ref": "#/components/schemas/BackendFileReference"},
                                }
                            }
                        },
                    },
                    **protected_responses,
                },
            },
        },
        "/api/files/content": {
            "get": {
                "tags": ["Files"],
                "summary": "Read a node file",
                "operationId": "readNodeFile",
                "parameters": [
                    {"$ref": "#/components/parameters/ContainerId"},
                    {"$ref": "#/components/parameters/Filename"},
                ],
                "responses": {
                    "200": {
                        "description": "File content.",
                        "content": {
                            "text/plain": {"schema": {"type": "string"}},
                            "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
                        },
                    },
                    **protected_responses,
                },
            },
        },
        "/api/nodes/{node_id}/files": {
            "post": {
                "tags": ["Files"],
                "summary": "Upload a file to a node",
                "operationId": "uploadNodeFile",
                "parameters": [{"$ref": "#/components/parameters/NodeId"}],
                "requestBody": {
                    "required": True,
                    "content": {
                        "multipart/form-data": {
                            "schema": {
                                "type": "object",
                                "required": ["file"],
                                "properties": {
                                    "file": {"type": "string", "format": "binary"},
                                    "role": {"type": "string", "enum": ["code", "data"]},
                                },
                            }
                        }
                    },
                },
                "responses": generic_ok,
            },
            "delete": {
                "tags": ["Files"],
                "summary": "Remove a file from a node",
                "operationId": "deleteNodeFile",
                "parameters": [{"$ref": "#/components/parameters/NodeId"}],
                "requestBody": _json_request("#/components/schemas/FileDeleteRequest"),
                "responses": generic_ok,
            },
        },
        "/api/nodes/{node_id}/files/text": {
            "put": {
                "tags": ["Files"],
                "summary": "Update a text file attached to a node",
                "operationId": "updateNodeTextFile",
                "parameters": [{"$ref": "#/components/parameters/NodeId"}],
                "requestBody": _json_request("#/components/schemas/TextFileUpdateRequest"),
                "responses": generic_ok,
            },
        },
        "/api/admin/application-llm": {
            "get": {
                "tags": ["Settings"],
                "summary": "Read shared LLM settings (inlumen-admin realm role required)",
                "operationId": "getApplicationLLMSettings",
                "responses": {"200": _json_response("#/components/schemas/ApplicationLLMSettings"), **protected_responses},
            },
            "put": {
                "tags": ["Settings"],
                "summary": "Save and enable or disable the shared LLM (inlumen-admin realm role required)",
                "operationId": "saveApplicationLLMSettings",
                "requestBody": _json_request("#/components/schemas/ApplicationLLMUpdate"),
                "responses": {
                    "200": _json_response("#/components/schemas/ApplicationLLMSettings"),
                    "409": {"description": "Another administrator changed the settings; reload before saving."},
                    **protected_responses,
                },
            },
        },
        "/api/chatbot-configs": {
            "get": {
                "tags": ["Settings"],
                "summary": "List saved LLM configuration metadata",
                "operationId": "listChatbotConfigs",
                "responses": {
                    "200": _json_response("#/components/schemas/ChatbotConfigListResponse"),
                    **protected_responses,
                },
            },
            "post": {
                "tags": ["Settings"],
                "summary": "Create saved LLM configuration metadata",
                "operationId": "createChatbotConfig",
                "requestBody": _json_request("#/components/schemas/ChatbotConfigUpsertRequest"),
                "responses": {
                    "201": _json_response("#/components/schemas/ChatbotConfigResponse", "Configuration created."),
                    **protected_responses,
                },
            },
        },
        "/api/chatbot-configs/{config_id}": {
            "get": {
                "tags": ["Settings"],
                "summary": "Fetch saved LLM configuration metadata",
                "operationId": "getChatbotConfig",
                "parameters": [{"$ref": "#/components/parameters/ConfigId"}],
                "responses": {
                    "200": _json_response("#/components/schemas/ChatbotConfigResponse"),
                    **not_found_responses,
                },
            },
            "put": {
                "tags": ["Settings"],
                "summary": "Update saved LLM configuration metadata",
                "operationId": "updateChatbotConfig",
                "parameters": [{"$ref": "#/components/parameters/ConfigId"}],
                "requestBody": _json_request("#/components/schemas/ChatbotConfigUpsertRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/ChatbotConfigResponse"),
                    **not_found_responses,
                },
            },
            "delete": {
                "tags": ["Settings"],
                "summary": "Delete saved LLM configuration metadata",
                "operationId": "deleteChatbotConfig",
                "parameters": [{"$ref": "#/components/parameters/ConfigId"}],
                "responses": {
                    "200": _json_response("#/components/schemas/DeleteResponse"),
                    **not_found_responses,
                },
            },
        },
        "/agentic_generate_dockerfiles": {
            "post": {
                "tags": ["Agentic"],
                "summary": "Generate Dockerfiles for the current pipeline",
                "operationId": "agenticGenerateDockerfiles",
                "requestBody": _json_request("#/components/schemas/AgenticDockerfilesRequest"),
                "responses": {
                    "200": _json_response("#/components/schemas/DockerfileArtifactsResponse"),
                    **protected_responses,
                },
            },
        },
        "/agentic_generate_yaml": {
            "post": {
                "tags": ["Agentic"],
                "summary": "Generate Argo Workflow YAML from Dockerfile artifacts",
                "operationId": "agenticGenerateYaml",
                "requestBody": _json_request("#/components/schemas/AgenticYamlRequest"),
                "responses": {
                    "200": {
                        "description": "Generated Argo Workflow YAML.",
                        "content": {
                            "application/x-yaml": {"schema": {"type": "string"}},
                        },
                    },
                    **protected_responses,
                },
            },
        },
        "/agentic_generate_version_yamls": {
            "post": {
                "tags": ["Agentic"],
                "summary": "Generate Argo Workflow YAML for every saved version with LLM settings",
                "operationId": "agenticGenerateVersionYamlsWithConfig",
                "requestBody": _json_request("#/components/schemas/LLMConfigEnvelope"),
                "responses": {
                    "200": _json_response("#/components/schemas/VersionYamlListResponse"),
                    **protected_responses,
                },
            },
        },
        "/simple_chat": {
            "post": _chat_operation("sendSimpleChatMessage", "Send a message to the pipeline editing agent"),
        },
        "/simple_chat/cancel": {
            "post": _chat_cancel_operation("cancelSimpleChatMessage"),
        },
        "/agentic_pipeline_editor": {
            "post": _chat_operation("sendPipelineEditorMessage", "Send a message to the pipeline editing agent"),
        },
        "/agentic_pipeline_editor/cancel": {
            "post": _chat_cancel_operation("cancelPipelineEditorMessage"),
        },
        "/simple_chat/reset": {
            "post": _chat_reset_operation("resetSimpleChatSession"),
        },
        "/agentic_pipeline_editor/reset": {
            "post": _chat_reset_operation("resetPipelineEditorSession"),
        },
    }


def _chat_operation(operation_id: str, summary: str) -> dict[str, Any]:
    return {
        "tags": ["Agentic"],
        "summary": summary,
        "operationId": operation_id,
        "requestBody": _json_request("#/components/schemas/ChatRequest"),
        "responses": {
            "200": _json_response("#/components/schemas/ChatResponse"),
            "400": {"$ref": "#/components/responses/BadRequest"},
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "403": {"$ref": "#/components/responses/Forbidden"},
            "500": {"$ref": "#/components/responses/InternalError"},
        },
    }


def _chat_reset_operation(operation_id: str) -> dict[str, Any]:
    return {
        "tags": ["Agentic"],
        "summary": "Reset a pipeline editing chat session",
        "operationId": operation_id,
        "requestBody": _json_request("#/components/schemas/ChatResetRequest"),
        "responses": {
            "200": _json_response("#/components/schemas/OkResponse"),
            "400": {"$ref": "#/components/responses/BadRequest"},
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "403": {"$ref": "#/components/responses/Forbidden"},
            "500": {"$ref": "#/components/responses/InternalError"},
        },
    }


def _chat_cancel_operation(operation_id: str) -> dict[str, Any]:
    return {
        "tags": ["Agentic"],
        "summary": "Cancel an in-flight pipeline editing turn",
        "operationId": operation_id,
        "requestBody": _json_request("#/components/schemas/ChatCancelRequest"),
        "responses": {
            "200": _json_response("#/components/schemas/ChatCancelResponse"),
            "202": _json_response("#/components/schemas/ChatCancelResponse"),
            "400": {"$ref": "#/components/responses/BadRequest"},
            "401": {"$ref": "#/components/responses/Unauthorized"},
            "403": {"$ref": "#/components/responses/Forbidden"},
            "500": {"$ref": "#/components/responses/InternalError"},
        },
    }


def _ui_api_openapi_parameters() -> dict[str, Any]:
    """Return the reusable OpenAPI parameters referenced by the UI path items."""
    return {
        "NodeId": {
            "name": "node_id",
            "in": "path",
            "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 160},
        },
        "RunId": {
            "name": "run_id",
            "in": "path",
            "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 160},
        },
        "ContainerId": {
            "name": "container_id",
            "in": "query",
            "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 160},
            "description": "Node file bucket id without the files-step-id- prefix.",
        },
        "Filename": {
            "name": "filename",
            "in": "query",
            "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 255},
        },
        "ConfigId": {
            "name": "config_id",
            "in": "path",
            "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 160},
        },
    }


def _ui_api_openapi_schemas() -> dict[str, Any]:
    """Return the OpenAPI component schemas of the UI path items."""
    return {
        "AnyObject": {"type": "object", "additionalProperties": True},
        "PipelineRunStartRequest": {
            "type": "object",
            "properties": {
                "idempotency_key": {"type": "string", "maxLength": 200},
                "cache": {
                    "type": "string",
                    "enum": ["reuse", "refresh"],
                    "default": "reuse",
                    "description": (
                        "reuse takes earlier results of steps whose code, non-secret parameters "
                        "and input content are unchanged; refresh runs every step again."
                    ),
                },
                "rerun_from": {
                    "type": "string",
                    "description": "Step id to run again together with every step after it.",
                },
            },
            "additionalProperties": False,
        },
        "PipelineRunSnapshot": {
            "type": "object",
            "required": [
                "snapshot_id", "graph_sha256", "bundle_sha256", "node_count", "edge_count",
            ],
            "properties": {
                "snapshot_id": {"type": "string"},
                "graph_sha256": {"type": "string", "pattern": "^sha256:[a-f0-9]{64}$"},
                "bundle_sha256": {"type": "string", "pattern": "^sha256:[a-f0-9]{64}$"},
                "pipeline_id": {"type": "string", "nullable": True},
                "pipeline_version": {"type": "string", "nullable": True},
                "active_version_uid": {"type": "string", "nullable": True},
                "node_count": {"type": "integer", "minimum": 0},
                "edge_count": {"type": "integer", "minimum": 0},
            },
        },
        "PipelineRunRecord": {
            "type": "object",
            "required": [
                "schema_version", "run_id", "status", "engine", "execution_mode",
                "snapshot", "created_at", "updated_at", "event_cursor",
            ],
            "properties": {
                "schema_version": {"type": "string", "enum": ["inlumen.pipeline-run@1"]},
                "run_id": {"type": "string"},
                "status": {
                    "type": "string",
                    "enum": [
                        "queued", "preparing", "running", "cancelling",
                        "succeeded", "partial", "failed", "cancelled",
                    ],
                },
                "engine": {"type": "string"},
                "execution_mode": {"type": "string"},
                "snapshot": {"$ref": "#/components/schemas/PipelineRunSnapshot"},
                "created_at": {"type": "string", "format": "date-time"},
                "updated_at": {"type": "string", "format": "date-time"},
                "started_at": {"type": "string", "format": "date-time", "nullable": True},
                "finished_at": {"type": "string", "format": "date-time", "nullable": True},
                "cancel_requested_at": {"type": "string", "format": "date-time", "nullable": True},
                "event_cursor": {"type": "integer", "minimum": 0},
                "progress": {
                    "type": "object",
                    "nullable": True,
                    "properties": {
                        "phase": {"type": "string", "nullable": True},
                        "message": {"type": "string", "nullable": True},
                        "active_node_id": {"type": "string", "nullable": True},
                        "active_node_name": {"type": "string", "nullable": True},
                        "node_elapsed_seconds": {
                            "type": "integer", "minimum": 0, "nullable": True,
                        },
                        "heartbeat_at": {
                            "type": "string", "format": "date-time", "nullable": True,
                        },
                        "resource_profile": {"type": "string", "nullable": True},
                        "resource_cpu": {
                            "type": "integer", "minimum": 1, "nullable": True,
                        },
                        "resource_memory_bytes": {
                            "type": "integer", "minimum": 1, "nullable": True,
                        },
                        "resource_reason": {"type": "string", "nullable": True},
                        "admitted_at": {"type": "string", "format": "date-time", "nullable": True},
                        "observed_at": {"type": "string", "format": "date-time", "nullable": True},
                        "queue_position": {
                            "type": "integer", "minimum": 1, "nullable": True,
                        },
                    },
                    "additionalProperties": False,
                },
                "error": {"type": "object", "nullable": True, "additionalProperties": True},
                "result": {"type": "object", "nullable": True, "additionalProperties": True},
            },
            "additionalProperties": True,
        },
        "PipelineRunListResponse": {
            "type": "object",
            "required": ["runs"],
            "properties": {
                "runs": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/PipelineRunRecord"},
                },
            },
        },
        "PipelineRunEvent": {
            "type": "object",
            "required": ["id", "timestamp", "type"],
            "properties": {
                "id": {"type": "integer", "minimum": 1},
                "timestamp": {"type": "string", "format": "date-time"},
                "type": {"type": "string"},
                "status": {"type": "string", "nullable": True},
                "message": {"type": "string", "nullable": True},
                "node_id": {"type": "string", "nullable": True},
            },
        },
        "PipelineRunEventsResponse": {
            "type": "object",
            "required": ["run_id", "events", "next_cursor"],
            "properties": {
                "run_id": {"type": "string"},
                "events": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/PipelineRunEvent"},
                },
                "next_cursor": {"type": "integer", "minimum": 0},
            },
        },
        "ExecutionWorkload": {
            "type": "object",
            "required": ["outstanding_runs", "max_outstanding_runs", "worker_available"],
            "properties": {
                "outstanding_runs": {"type": "integer", "minimum": 0},
                "max_outstanding_runs": {"type": "integer", "minimum": 1},
                "worker_available": {"type": "boolean"},
                "active_runs": {"type": "integer", "minimum": 0},
                "queued_runs": {"type": "integer", "minimum": 0},
                "max_active_runs": {"type": "integer", "minimum": 1},
                "observed_at": {"type": "string", "format": "date-time"},
            },
        },
        "RunnerCapabilities": {
            "type": "object",
            "required": [
                "background_runs",
                "execution_available",
                "adapter",
                "execution_mode",
                "max_outstanding_runs",
                "outstanding_run_count",
                "available_run_slots",
                "summary_persistence",
            ],
            "properties": {
                "background_runs": {"type": "boolean"},
                "execution_available": {"type": "boolean"},
                "adapter": {"type": "string"},
                "execution_mode": {"type": "string"},
                "max_outstanding_runs": {"type": "integer", "minimum": 1},
                "outstanding_run_count": {"type": "integer", "minimum": 0},
                "available_run_slots": {"type": "integer", "minimum": 0},
                "summary_persistence": {"type": "boolean"},
                "message": {"type": "string", "nullable": True},
            },
        },
        "ApplicationLLMSettings": {
            "type": "object", "required": ["config", "enabled", "revision"],
            "properties": {
                "config": {"type": "object", "nullable": True, "description": "Shared configuration metadata; never includes the API key."},
                "enabled": {"type": "boolean"},
                "revision": {"type": "integer", "minimum": 0},
            },
        },
        "ApplicationLLMUpdate": {
            "type": "object", "required": ["config", "enabled", "revision"],
            "properties": {
                "config": {"$ref": "#/components/schemas/ChatbotConfigUpsertRequest"},
                "enabled": {"type": "boolean"},
                "revision": {"type": "integer", "minimum": 0, "description": "Revision returned by the last read; zero for first setup."},
            },
        },
        "LLMConfig": {
            "type": "object",
            "description": "Select application-llm by credential_id for deployment-managed settings, or supply provider settings with a workspace credential or API key.",
            "anyOf": [
                {"required": ["credential_id"], "properties": {"credential_id": {"enum": ["application-llm"]}}},
                {"required": ["config_id"], "properties": {"config_id": {"enum": ["application-llm"]}}},
                {"required": ["provider", "model", "base_url"], "anyOf": [
                    {"required": ["api_key"]}, {"required": ["apiKey"]},
                    {"required": ["credential_id"]}, {"required": ["config_id"]},
                ]},
            ],
            "additionalProperties": True,
            "properties": {
                "provider": {"type": "string"},
                "base_url": {"type": "string"},
                "baseUrl": {"type": "string"},
                "api_key": {"type": "string"},
                "apiKey": {"type": "string"},
                "credential_id": {"type": "string"},
                "config_id": {"type": "string"},
                "model": {"type": "string"},
            },
        },
        "LLMConfigEnvelope": {
            "type": "object",
            "required": ["llm_config"],
            "properties": {"llm_config": {"$ref": "#/components/schemas/LLMConfig"}},
            "additionalProperties": True,
        },
        "ChatbotConfig": {
            "type": "object",
            "required": ["id", "name", "provider", "model", "codegenModel", "baseUrl"],
            "properties": {
                "id": {"type": "string"},
                "has_api_key": {"type": "boolean"},
                "readOnly": {"type": "boolean"},
                "applicationProvided": {"type": "boolean"},
                "name": {"type": "string"},
                "provider": {"type": "string"},
                "model": {"type": "string"},
                "codegenModel": {"type": "string"},
                "codegen_model": {"type": "string"},
                "baseUrl": {"type": "string"},
                "base_url": {"type": "string"},
                "system_prompt": {"type": "string"},
                "temperature": {"type": "number"},
                "created_at": {"type": "string", "nullable": True},
                "updated_at": {"type": "string", "nullable": True},
            },
            "additionalProperties": True,
        },
        "ChatbotConfigUpsertRequest": {
            "type": "object",
            "required": ["name", "model", "codegenModel", "baseUrl"],
            "properties": {
                "name": {"type": "string"},
                "api_key": {"type": "string", "writeOnly": True, "description": "New provider key. Blank preserves an existing saved key."},
                "provider": {"type": "string"},
                "model": {"type": "string"},
                "codegenModel": {"type": "string"},
                "codegen_model": {"type": "string"},
                "baseUrl": {"type": "string"},
                "base_url": {"type": "string"},
                "system_prompt": {"type": "string"},
                "temperature": {"type": "number"},
            },
        },
        "ChatbotConfigResponse": {
            "type": "object",
            "required": ["config"],
            "properties": {"config": {"$ref": "#/components/schemas/ChatbotConfig"}},
        },
        "ChatbotConfigListResponse": {
            "type": "object",
            "required": ["configs"],
            "properties": {
                "configs": {"type": "array", "items": {"$ref": "#/components/schemas/ChatbotConfig"}},
            },
        },
        "DeleteResponse": {
            "type": "object",
            "properties": {"deleted_id": {"type": "string"}},
            "additionalProperties": True,
        },
        "PipelineNodeKind": {
            "type": "string",
            "enum": ["source", "task", "destination", "flow", "subpipeline"],
        },
        "NodePort": {
            "type": "object",
            "required": ["id", "name", "type", "required", "description"],
            "properties": {
                "id": {"type": "string"},
                "name": {"type": "string"},
                "type": {"type": "string"},
                "required": {"type": "boolean"},
                "description": {"type": "string"},
                "format": {"type": "string"},
                "schema": {"type": "object", "additionalProperties": True},
            },
            "additionalProperties": False,
        },
        "NodePorts": {
            "type": "object",
            "required": ["inputs", "outputs"],
            "properties": {
                "inputs": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/NodePort"},
                },
                "outputs": {
                    "type": "array",
                    "items": {"$ref": "#/components/schemas/NodePort"},
                },
            },
            "additionalProperties": False,
        },
        "ReactFlowNode": {
            "type": "object",
            "required": ["id"],
            "additionalProperties": True,
            "properties": {
                "id": {"type": "string"},
                "type": {"type": "string"},
                "position": {
                    "type": "object",
                    "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
                    "additionalProperties": True,
                },
                "data": {"type": "object", "additionalProperties": True},
            },
        },
        "ReactFlowEdge": {
            "type": "object",
            "required": ["source", "target"],
            "additionalProperties": True,
            "properties": {
                "id": {"type": "string"},
                "source": {"type": "string"},
                "target": {"type": "string"},
                "sourceHandle": {"type": "string", "nullable": True},
                "targetHandle": {"type": "string", "nullable": True},
            },
        },
        "ReactFlowGraph": {
            "type": "object",
            "properties": {
                "updated_at": {"type": "string", "nullable": True},
                "pipeline": {"type": "object", "additionalProperties": True},
                "nodes": {"type": "array", "items": {"$ref": "#/components/schemas/ReactFlowNode"}},
                "edges": {"type": "array", "items": {"$ref": "#/components/schemas/ReactFlowEdge"}},
                "viewport": {"type": "object", "additionalProperties": True},
            },
            "additionalProperties": True,
        },
        "NodeCreateRequest": {
            "type": "object",
            "required": ["properties"],
            "properties": {
                "properties": {
                    "type": "object",
                    "required": ["flow_id"],
                    "properties": {
                        "flow_id": {"type": "string"},
                        "label": {"type": "string"},
                        "type": {"$ref": "#/components/schemas/PipelineNodeKind"},
                        "description": {"type": "string"},
                        "template_label": {"type": "string"},
                        "template": {"type": "object", "additionalProperties": True},
                        "ports": {"$ref": "#/components/schemas/NodePorts"},
                        "param": {"type": "object", "additionalProperties": True},
                        "secret_params": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "implementation": {
                            "type": "object",
                            "additionalProperties": True,
                        },
                        "subpipeline": {"type": "object", "additionalProperties": True},
                        "x": {"type": "number"},
                        "y": {"type": "number"},
                    },
                    "additionalProperties": True,
                }
            },
        },
        "NodeUpdateRequest": {
            "type": "object",
            "required": ["flow_id", "properties"],
            "properties": {
                "flow_id": {"type": "string"},
                "properties": {"type": "object", "additionalProperties": True},
            },
        },
        "NodePositionUpdateRequest": {
            "type": "object",
            "required": ["flow_id", "x", "y"],
            "properties": {
                "flow_id": {"type": "string"},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
        },
        "EdgeMutationRequest": {
            "type": "object",
            "required": ["properties"],
            "properties": {
                "properties": {
                    "type": "object",
                    "required": ["flow_id_source", "flow_id_target"],
                    "properties": {
                        "flow_id_source": {"type": "string"},
                        "flow_id_target": {"type": "string"},
                    },
                }
            },
        },
        "PipelineUpdatedAtResponse": {
            "type": "object",
            "properties": {"updated_at": {"type": "string", "nullable": True}},
            "additionalProperties": True,
        },
        "PipelineOverviewMetadata": {
            "type": "object",
            "properties": {
                "version": {"type": "string"},
                "description": {"type": "string"},
                "active_version_uid": {"type": "string"},
                "created_at": {"type": "string", "nullable": True},
                "updated_at": {"type": "string", "nullable": True},
            },
            "additionalProperties": True,
        },
        "PipelineOverviewUpdateRequest": {
            "type": "object",
            "properties": {
                "version": {"type": "string"},
                "description": {"type": "string"},
                "active_version_uid": {"type": "string"},
            },
        },
        "PipelineHistoryRestoreRequest": {
            "type": "object",
            "required": ["graph", "direction"],
            "properties": {
                "graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "direction": {"type": "string", "enum": ["undo", "redo"]},
                "details": {"type": "object", "additionalProperties": True},
            },
            "additionalProperties": False,
        },
        "UiPipelineVersionSummary": {
            "type": "object",
            "required": ["uid", "name"],
            "properties": {
                "uid": {"type": "string"},
                "name": {"type": "string"},
                "version": {"type": "string"},
                "description": {"type": "string", "nullable": True},
                "is_main": {"type": "boolean"},
                "node_count": {"type": "integer"},
                "edge_count": {"type": "integer"},
                "file_count": {"type": "integer"},
                "created_at": {"type": "string", "nullable": True},
                "updated_at": {"type": "string", "nullable": True},
            },
            "additionalProperties": True,
        },
        "UiPipelineVersionListResponse": {
            "type": "object",
            "required": ["versions"],
            "properties": {
                "versions": {"type": "array", "items": {"$ref": "#/components/schemas/UiPipelineVersionSummary"}},
            },
        },
        "PipelineGraphSaveRequest": {
            "type": "object",
            "required": ["graph"],
            "properties": {"graph": {"$ref": "#/components/schemas/ReactFlowGraph"}},
        },
        "PipelineVersionSaveRequest": {
            "type": "object",
            "required": ["name", "graph"],
            "properties": {
                "name": {"type": "string"},
                "graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
            },
        },
        "PipelineActiveVersionSaveRequest": {
            "type": "object",
            "required": ["uid", "graph"],
            "properties": {
                "uid": {"type": "string"},
                "name": {"type": "string"},
                "graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
            },
        },
        "PipelineVersionUidRequest": {
            "type": "object",
            "required": ["uid"],
            "properties": {"uid": {"type": "string"}},
        },
        "PipelineVersionMutationResponse": {
            "type": "object",
            "required": ["version"],
            "properties": {"version": {"$ref": "#/components/schemas/UiPipelineVersionSummary"}},
            "additionalProperties": True,
        },
        "PipelineVersionRestoreResponse": {
            "type": "object",
            "required": ["version", "graph"],
            "properties": {
                "version": {"$ref": "#/components/schemas/UiPipelineVersionSummary"},
                "graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "file_restore": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            },
            "additionalProperties": True,
        },
        "PipelineVersionDeleteResponse": {
            "type": "object",
            "properties": {
                "deleted_uid": {"type": "string"},
                "remaining_count": {"type": "integer"},
                "pipeline_updated_at": {"type": "string", "nullable": True},
            },
            "additionalProperties": True,
        },
        "WorkspaceClearAllRequest": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "nullable": True},
            },
        },
        "WorkspaceClearAllResponse": {
            "type": "object",
            "required": ["version", "graph"],
            "properties": {
                "status": {"type": "string"},
                "message": {"type": "string"},
                "deleted_step_flow_ids": {"type": "array", "items": {"type": "string"}},
                "deleted_version_uids": {"type": "array", "items": {"type": "string"}},
                "deleted_version_count": {"type": "integer"},
                "deleted_provenance_event_count": {"type": "integer"},
                "provenance_cleared": {"type": "boolean"},
                "version": {"$ref": "#/components/schemas/UiPipelineVersionSummary"},
                "graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "chat_reset": {"type": "boolean"},
                "storage_cleanup": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
                "run_cleanup": {"type": "object", "additionalProperties": True},
            },
            "additionalProperties": True,
        },
        "BackendFileReference": {
            "type": "object",
            "required": ["filename", "bucket"],
            "properties": {
                "filename": {"type": "string"},
                "bucket": {"type": "string"},
                "step_id": {"type": "string"},
                "role": {"type": "string", "enum": ["code", "data"]},
            },
            "additionalProperties": True,
        },
        "FileDeleteRequest": {
            "type": "object",
            "required": ["filename"],
            "properties": {"filename": {"type": "string"}},
        },
        "TextFileUpdateRequest": {
            "type": "object",
            "required": ["filename", "content"],
            "properties": {
                "container_id": {"type": "string"},
                "filename": {"type": "string"},
                "content": {"type": "string"},
            },
        },
        "AgenticDockerfilesRequest": {
            "type": "object",
            "required": ["llm_config"],
            "properties": {
                "files": {"type": "array", "items": {"$ref": "#/components/schemas/BackendFileReference"}},
                "pipeline_graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "llm_config": {"$ref": "#/components/schemas/LLMConfig"},
            },
        },
        "AgenticYamlRequest": {
            "type": "object",
            "required": ["dockerfile_json"],
            "properties": {
                "dockerfile_json": {"type": "object", "additionalProperties": True},
                "dockerfiles_json": {"type": "object", "additionalProperties": True},
                "pipeline_graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "llm_config": {"$ref": "#/components/schemas/LLMConfig"},
            },
        },
        "VersionYamlListResponse": {
            "type": "object",
            "required": ["versions"],
            "properties": {
                "versions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "uid": {"type": "string"},
                            "name": {"type": "string"},
                            "version": {"type": "string"},
                            "yaml": {"type": "string"},
                        },
                        "additionalProperties": True,
                    },
                }
            },
        },
        "ChatRequest": {
            "type": "object",
            "required": ["user_message", "llm_config"],
            "properties": {
                "turn_id": {"type": "string"},
                "session_id": {"type": "string", "nullable": True},
                "user_message": {"type": "string"},
                "canvas_graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "active_version_uid": {"type": "string"},
                "active_version_name": {"type": "string"},
                "preview_changes": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "Run the agent against an isolated graph and return a proposal "
                        "without changing the saved pipeline."
                    ),
                },
                "model": {"type": "string"},
                "llm_config": {"$ref": "#/components/schemas/LLMConfig"},
            },
        },
        "ChatResponse": {
            "type": "object",
            "required": ["session_id", "assistant_message", "graph", "sync"],
            "properties": {
                "turn_id": {"type": "string"},
                "session_id": {"type": "string"},
                "assistant_message": {"type": "string"},
                "graph": {"$ref": "#/components/schemas/ReactFlowGraph"},
                "sync": {
                    "type": "object",
                    "properties": {
                        "guardrail_passed": {"type": "boolean"},
                        "graph_safe_to_apply": {"type": "boolean"},
                        "preview_pending": {
                            "type": "boolean",
                            "description": "True when the response graph is a validated proposal awaiting user acceptance.",
                        },
                    },
                    "additionalProperties": True,
                },
            },
        },
        "ChatResetRequest": {
            "type": "object",
            "properties": {"session_id": {"type": "string"}},
        },
        "ChatCancelRequest": {
            "type": "object",
            "required": ["turn_id"],
            "properties": {"turn_id": {"type": "string"}},
        },
        "ChatCancelResponse": {
            "type": "object",
            "required": ["turn_id", "status", "active"],
            "properties": {
                "turn_id": {"type": "string"},
                "status": {"type": "string", "enum": ["cancelled", "cancelling", "cancel_queued"]},
                "active": {"type": "boolean"},
                "completed": {"type": "boolean"},
                "rollback_applied": {"type": "boolean"},
                "detail": {"type": "string"},
            },
        },
        "OkResponse": {
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "additionalProperties": True,
        },
    }


SWAGGER_UI_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>inLUMEN Gateway API Docs</title>
  <link rel="stylesheet" href="https://unpkg.com/swagger-ui-dist@5/swagger-ui.css">
  <style>
    body { margin: 0; background: #f7f7f7; color: #1f2933; font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    .auth-panel { max-width: 520px; margin: 64px auto 24px; padding: 24px; background: #fff; border: 1px solid #d8dee4; border-radius: 8px; box-shadow: 0 8px 24px rgba(31, 41, 51, 0.08); }
    .auth-panel h1 { margin: 0 0 8px; font-size: 22px; line-height: 1.25; }
    .auth-panel p { margin: 0 0 16px; color: #52616f; line-height: 1.5; }
    .auth-row { display: flex; gap: 8px; }
    .auth-row input { flex: 1; min-width: 0; padding: 10px 12px; border: 1px solid #b7c1cc; border-radius: 6px; font: inherit; }
    .auth-row button { padding: 10px 14px; border: 0; border-radius: 6px; background: #0b5cad; color: #fff; font: inherit; cursor: pointer; }
    .auth-error { min-height: 20px; margin-top: 12px; color: #b42318; }
    #swagger-ui { background: #fff; min-height: 100vh; }
  </style>
</head>
<body>
  <section id="auth-panel" class="auth-panel">
    <h1>inLUMEN Gateway API</h1>
    <p>Enter a bearer token to load the live Swagger documentation. With Keycloak enabled, use a Keycloak access token; otherwise use API_AUTH_TOKEN.</p>
    <form id="auth-form" class="auth-row">
      <input id="auth-token" type="password" autocomplete="current-password" placeholder="Bearer token" aria-label="Bearer token">
      <button type="submit">Open docs</button>
    </form>
    <div id="auth-error" class="auth-error" role="alert"></div>
  </section>
  <div id="swagger-ui"></div>
  <script src="https://unpkg.com/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
  <script>
    (function () {
      var storageKey = "inlumen_api_auth_token";
      var authPanel = document.getElementById("auth-panel");
      var authForm = document.getElementById("auth-form");
      var tokenInput = document.getElementById("auth-token");
      var errorBox = document.getElementById("auth-error");

      function setError(message) {
        errorBox.textContent = message || "";
      }

      async function loadSwagger(token) {
        setError("");
        var response = await fetch("/openapi.json", {
          headers: { "Authorization": "Bearer " + token }
        });
        if (!response.ok) {
          sessionStorage.removeItem(storageKey);
          setError(response.status === 401 || response.status === 403 ? "Invalid API token." : "Documentation is unavailable.");
          return;
        }
        var spec = await response.json();
        sessionStorage.setItem(storageKey, token);
        authPanel.hidden = true;
        var ui = SwaggerUIBundle({
          spec: spec,
          dom_id: "#swagger-ui",
          deepLinking: true,
          persistAuthorization: true,
          tryItOutEnabled: true,
          requestInterceptor: function (request) {
            var currentToken = sessionStorage.getItem(storageKey);
            if (currentToken && !request.headers.Authorization) {
              request.headers.Authorization = "Bearer " + currentToken;
            }
            return request;
          }
        });
        window.ui = ui;
        try {
          ui.preauthorizeApiKey("bearerAuth", token);
        } catch (error) {}
      }

      authForm.addEventListener("submit", function (event) {
        event.preventDefault();
        var token = tokenInput.value.trim();
        if (!token) {
          setError("Token is required.");
          return;
        }
        loadSwagger(token);
      });

      var savedToken = sessionStorage.getItem(storageKey);
      if (savedToken) {
        tokenInput.value = savedToken;
        loadSwagger(savedToken);
      }
    })();
  </script>
</body>
</html>
"""
