"""Gateway Flask app of the inLUMEN backend: the API the frontend calls.

Most routes need ``auth.auth_middleware.require_auth`` and act on the
caller's workspace. Graph routes are forwarded in-process to the Neo4j app
(graph.graph_client.dispatch_graph_request) and file routes to the MinIO app
(storage.object_client.dispatch_object_request); ``_proxy`` passes the
caller's Authorization, workspace, request id and If-Match headers on.
Pipeline runs go over HTTP to the runner service
(runs.pipeline_runner_client), and code generation goes over HTTP to the
codegen service at ``INLUMEN_CODEGEN_SERVICE_URL``; the gateway keeps its own
record of codegen runs in runs.codegen_runs.CodegenRunStore. Chatbot
configurations live in a JSON file (``CHATBOT_CONFIGS_PATH``) with their API
keys in llm.llm_credential_store. The module also registers the blueprints of
public_api, node_definitions, generators, plugins and chat, and the agentic
routes of analytics_api.

Runner and codegen 5xx errors and unexpected exceptions are answered through
flask_setup.internal_error_response, which logs the exception text and sends
a fixed message with a request id.
"""
import base64
import hashlib
import json
import logging
import os
import traceback
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from flask import Flask, Response, g, jsonify, make_response, request, stream_with_context
from minio.error import S3Error

from inlumen.codegen.context import (
    DEFAULT_ALLOWED_PACKAGES,
    is_codegen_runtime_file,
    node_data,
    node_descriptor,
    node_file_entries,
    pipeline_context,
    sample_from_bytes,
)
from inlumen.contracts.artifact_runtime import ArtifactContractError
from inlumen.contracts.task_package_contract import TASK_METADATA_FILENAME, parse_task_metadata
from inlumen.contracts.task_package_contract import AUTHORING_GUIDE, EXAMPLE, TASK_SCHEMA, public_manifest, validate_package
from export.task_packages import inspect_packages, task_package_folder, MAX_ARCHIVE, PLATFORM_FILES
from export.design_from_artifact import ArtifactError, MAX_ARTIFACT_BYTES, design_from_artifact, design_from_code_zip
from llm.application_llm import (
    APPLICATION_LLM_ID,
    application_llm_request_config,
    application_llm_settings,
    validate_application_llm_config,
)
from llm.application_llm_store import ApplicationLLMConflict, save_application_llm
from analytics_api import (
    agentic_generate_deployment_bundle,
    agentic_generate_dagster,
    agentic_generate_dockerfiles,
    agentic_generate_version_yamls,
    agentic_generate_yaml,
    agentic_pipeline_editor,
    agentic_pipeline_editor_cancel,
    agentic_pipeline_editor_reset,
    prepare_dagster_execution_bundle,
)
from storage.attachment_validation import attachment_input_errors, read_attachment_probe
from auth.auth_middleware import (
    current_principal,
    current_workspace_id,
    is_application_admin,
    is_auth_enabled,
    require_auth,
    validate_auth_mode_configuration,
    validate_production_auth_configuration,
)
from chat.chat_state import clear_state_from_disk, clear_workspace_chat_states
from llm.chatbot_config_store import load_chatbot_configs, save_chatbot_configs
from runs.codegen_runs import CodegenRunStore
from export.deployment_artifacts import DeploymentArtifactValidationError
from generators.routes import create_generator_blueprint
from graph.graph_client import dispatch_graph_request
from local_api_client import LocalApiResponse
from node_definitions import create_node_definitions_blueprint
from inlumen.contracts.node_definitions.artifacts import (
    configuration_definition_id,
    configuration_hash,
    implementation_plan_from_data,
)
from auth.node_secrets import (
    clear_node_secrets,
    configured_node_secrets,
    delete_node_secret,
    missing_node_secrets,
    normalize_parameter_name,
    set_node_secret,
)
from llm.llm_credential_store import (
    delete_llm_credential,
    has_llm_credential,
    save_llm_credential,
    get_llm_credential,
)
from storage.object_client import dispatch_object_request
from runs.pipeline_runner_client import (
    PipelineRunnerError,
    runner_raw_request,
    runner_raw_response,
    runner_request,
)
from provenance.provenance_provo import build_prov_o_jsonld, build_run_prov_o_jsonld, provenance_prov_o_filename
from provenance.provenance_report import build_provenance_pdf, provenance_report_filename
from public_api import create_public_api_blueprint
from runs.run_output_preview import build_preview
from runs.run_artifact_access import (
    RunArtifactReferenceError,
    object_reference,
    read_window,
    remove_run_artifacts,
    stream_object,
)
from export.runtime_environment import discover_runtime_environment, runtime_environment_from_files
from runtime_config import get_service_port
from inlumen.contracts.step_types import normalize_step_type
from workspaces.workspace_store import (
    LOCAL_TENANT_ID,
    LOCAL_WORKSPACE_ID,
    WORKSPACE_HEADER,
    WorkspaceAccessDenied,
    create_workspace,
    list_workspaces,
)
from workspaces.workspace_storage import node_bucket_name, bucket_belongs_to_workspace


INLUMEN_API_PORT = get_service_port("INLUMEN_API_PORT", 5000)
LOGGER = logging.getLogger(__name__)

CODEGEN_SERVICE_URL = os.getenv(
    "INLUMEN_CODEGEN_SERVICE_URL",
    "http://127.0.0.1:8010",
).rstrip("/")
CODEGEN_SERVICE_API_KEY = os.getenv("INLUMEN_CODEGEN_SERVICE_API_KEY", "").strip()
CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS = int(
    os.getenv("INLUMEN_CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS", "300")
)
CODEGEN_PIPELINE_REQUEST_TIMEOUT_SECONDS = int(
    os.getenv("INLUMEN_CODEGEN_PIPELINE_REQUEST_TIMEOUT_SECONDS", "1200")
)
CODEGEN_SAMPLE_BINARY_MAX_BYTES = int(
    os.getenv("INLUMEN_CODEGEN_SAMPLE_BINARY_MAX_BYTES", str(16 * 1024 * 1024))
)
CODEGEN_RUN_STORE = CodegenRunStore(
    os.getenv("DATABASE_URL")
    or os.getenv("INLUMEN_CODEGEN_RUN_DB_PATH", "state/codegen-runs.sqlite3")
)
DEFAULT_CODEGEN_ALLOWED_PACKAGES = DEFAULT_ALLOWED_PACKAGES
USER_TASK_RUNTIME_FILENAMES = {"main.py", "requirements.txt", TASK_METADATA_FILENAME}
PIPELINE_RUNTIME_BEHAVIOR_INSTRUCTION = """Design the entire pipeline as one coherent program before writing any node.
For every edge, decide the exact output filename, format, schema or object shape, and required runtime dependencies. The producer must write that contract and the consumer must read the same contract.
Implement every capability requested by the high-level request and graph. A terminal behavior such as answering questions, alerting, or publishing results must produce that real result, not only an intermediate score, index, or status.
The user supplies input files containing real data. Never create input data, sample data, fake data, placeholder data, or fallback success artifacts.
Process every supplied input with a real parser, model, algorithm, or service implementation. Never mock, simulate, stub, fabricate, or approximate the requested transformation, and never treat a structured binary format as plain UTF-8 text.
Preserve information needed by downstream nodes. For example, retrieval pipelines must carry source chunks or records alongside vectors so the final node can return grounded content rather than only an embedding index or similarity score.
Every node must be a finite, non-interactive Python 3.11 batch program. Validate required inputs before loading large models or doing other slow setup. Invalid inputs and processing failures must raise a clear error and exit non-zero; never serialize an exception or placeholder as a successful output.
Before returning code, self-check every graph edge, filename, serialization shape, dependency, and requested terminal result end to end."""

PIPELINE_RUNTIME_ATTACHMENT_INSTRUCTION = PIPELINE_RUNTIME_BEHAVIOR_INSTRUCTION + "\n" + AUTHORING_GUIDE
EXTERNAL_AI_RUNTIME_RESPONSE_INSTRUCTION = PIPELINE_RUNTIME_ATTACHMENT_INSTRUCTION
CHATBOT_CONFIGS_PATH = Path(
    os.getenv("CHATBOT_CONFIGS_PATH", "state/chatbot_configurations.json")
)

app = Flask(__name__)
from flask_setup import configure_logging, install_cors, install_error_handlers, install_request_observability, internal_error_response, LIBRARY_VALUE_ERRORS, library_error_response, log_exception, mask_credentials, UpstreamRejected, upstream_detail
install_request_observability(app)
validate_production_auth_configuration()
validate_auth_mode_configuration()
app.register_blueprint(create_public_api_blueprint())
app.register_blueprint(create_node_definitions_blueprint())
app.register_blueprint(create_generator_blueprint())
from plugins.routes import create_plugins_blueprint
app.register_blueprint(create_plugins_blueprint())
from chat.chat_routes import create_chat_blueprint
from chat.conversations import ConversationError, conversation_store
from sqlalchemy.exc import SQLAlchemyError
app.register_blueprint(create_chat_blueprint())
app.add_url_rule(
    "/agentic_generate_dockerfiles",
    endpoint="agentic_generate_dockerfiles",
    view_func=agentic_generate_dockerfiles,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_generate_yaml",
    endpoint="agentic_generate_yaml",
    view_func=agentic_generate_yaml,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_generate_dagster",
    endpoint="agentic_generate_dagster",
    view_func=agentic_generate_dagster,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_generate_deployment_bundle",
    endpoint="agentic_generate_deployment_bundle",
    view_func=agentic_generate_deployment_bundle,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_generate_version_yamls",
    endpoint="agentic_generate_version_yamls",
    view_func=agentic_generate_version_yamls,
    methods=["GET", "POST", "OPTIONS"],
)
app.add_url_rule(
    "/simple_chat",
    endpoint="simple_chat",
    view_func=agentic_pipeline_editor,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_pipeline_editor",
    endpoint="agentic_pipeline_editor",
    view_func=agentic_pipeline_editor,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/simple_chat/reset",
    endpoint="simple_chat_reset",
    view_func=agentic_pipeline_editor_reset,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/simple_chat/cancel",
    endpoint="simple_chat_cancel",
    view_func=agentic_pipeline_editor_cancel,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_pipeline_editor/reset",
    endpoint="agentic_pipeline_editor_reset",
    view_func=agentic_pipeline_editor_reset,
    methods=["POST", "OPTIONS"],
)
app.add_url_rule(
    "/agentic_pipeline_editor/cancel",
    endpoint="agentic_pipeline_editor_cancel",
    view_func=agentic_pipeline_editor_cancel,
    methods=["POST", "OPTIONS"],
)


@app.after_request
def graph_revision_headers(response):
    """Copy the graph revision a proxied graph call returned onto the response.

    Sets ``ETag`` and ``X-InLumen-Graph-Revision`` when ``_proxy`` stored a
    revision in ``g.graph_response_etag`` during this request.
    """
    if getattr(g, "graph_response_etag", None):
        response.headers["ETag"] = g.graph_response_etag
        # Keep the graph revision when this gateway rebuilds a storage/cleanup
        # response. Unlike ETag, this header is unaffected by proxy compression.
        response.headers["X-InLumen-Graph-Revision"] = g.graph_response_etag.strip('"')
    return response


configure_logging()
install_cors(app)
install_error_handlers(app)


def _preflight_response():
    return make_response("", 200)


def _forward_headers(include_content_type: bool = True) -> dict[str, str]:
    headers: dict[str, str] = {}
    authorization = request.headers.get("Authorization")
    if authorization:
        headers["Authorization"] = authorization
    headers[WORKSPACE_HEADER] = current_principal().workspace_id
    if getattr(g, "request_id", None):
        headers["X-Request-ID"] = g.request_id
    if request.headers.get("If-Match"):
        headers["If-Match"] = request.headers["If-Match"]
    accept = request.headers.get("Accept")
    if accept:
        headers["Accept"] = accept
    if include_content_type and request.content_type:
        headers["Content-Type"] = request.content_type
    return headers


@app.route("/api/session", methods=["GET", "OPTIONS"])
@require_auth
def application_session():
    """GET: the caller's identity, active workspace, admin flag and workspaces.

    In local mode the list holds only the default local workspace.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    principal = current_principal()
    if principal.is_local:
        workspaces = [{
            "id": LOCAL_WORKSPACE_ID,
            "tenant_id": LOCAL_TENANT_ID,
            "name": "Local workspace",
            "revision": 0,
            "role": "owner",
        }]
    else:
        workspaces = list_workspaces(principal.user_id)
    return jsonify({
        "user": {
            "id": principal.user_id,
            "subject": principal.subject,
            "display_name": principal.display_name,
        },
        "active_workspace_id": principal.workspace_id,
        "is_application_admin": is_application_admin(),
        "workspaces": workspaces,
    }), 200


@app.route("/api/workspaces", methods=["GET", "POST", "OPTIONS"])
@require_auth
def application_workspaces():
    """GET lists the caller's workspaces; POST creates one from ``name``.

    POST answers 201 with the new workspace, 400 when the name is rejected,
    403 when the user owns no tenant, and 409 in local mode, which has only its
    default workspace.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    principal = current_principal()
    if principal.is_local:
        if request.method == "POST":
            return _json_error(409, "Local mode supports its default workspace only")
        return jsonify({"workspaces": [{
            "id": LOCAL_WORKSPACE_ID,
            "tenant_id": LOCAL_TENANT_ID,
            "name": "Local workspace",
            "revision": 0,
            "role": "owner",
        }]}), 200
    if request.method == "POST":
        try:
            workspace = create_workspace(
                principal.user_id, str(_request_json().get("name") or "")
            )
        except LIBRARY_VALUE_ERRORS as exc:
            return library_error_response(exc, 400)
        except ValueError as exc:
            return _json_error(400, str(exc))
        except WorkspaceAccessDenied:
            return _json_error(
                403,
                "You do not own a tenant, so you cannot create a workspace. "
                "Ask a tenant owner to create it or to add you.",
            )
        return jsonify({"workspace": workspace}), 201
    return jsonify({"workspaces": list_workspaces(principal.user_id)}), 200


def _response_from_upstream(upstream: LocalApiResponse) -> Response:
    excluded_headers = {
        "connection",
        "content-encoding",
        "content-length",
        "transfer-encoding",
    }
    headers = [
        (name, value)
        for name, value in upstream.headers.items()
        if name.lower() not in excluded_headers
    ]
    return Response(upstream.content, status=upstream.status_code, headers=headers)


def _proxy(
    adapter_request,
    backend_path: str,
    *,
    method: str | None = None,
    params: dict[str, Any] | None = None,
    data: Any = None,
    json_payload: Any = None,
    files: Any = None,
    form: dict[str, Any] | None = None,
) -> LocalApiResponse:
    """Forward the current request, or the given parts, to an in-process backend app.

    ``adapter_request`` is dispatch_graph_request or dispatch_object_request.
    Arguments left as None take the method, query and body of the current
    request. For graph calls the If-Match header is replaced by the revision of
    this request's last successful graph write, and the returned ETag is kept in
    ``g`` so that ``graph_revision_headers`` can send it back. Returns the
    upstream response without raising on error statuses.
    """
    include_content_type = files is None and form is None and json_payload is None
    body = None if json_payload is not None else data if data is not None else request.get_data()
    headers = _forward_headers(include_content_type=include_content_type)
    if adapter_request is dispatch_graph_request and ("If-Match" in headers or getattr(g, "graph_write_etag", None)):
        # One file action can attach a file, update its artifact and record an
        # event. Only our successful writes advance this request's condition;
        # a read or rejected write must not acknowledge somebody else's edit.
        headers["If-Match"] = getattr(g, "graph_write_etag", headers.get("If-Match"))
    upstream = adapter_request(
        backend_path,
        method=method or request.method,
        params=params if params is not None else request.args,
        data=body,
        json_payload=json_payload,
        files=files,
        form=form,
        headers=headers,
    )
    if adapter_request is dispatch_graph_request and upstream.headers.get("ETag"):
        # Preserve revisions when routes rebuild JSON to include cleanup results.
        g.graph_response_etag = upstream.headers["ETag"]
        if upstream.ok and (method or request.method).upper() not in {"GET", "HEAD", "OPTIONS"}:
            g.graph_write_etag = upstream.headers["ETag"]
    return upstream


def _proxy_response(adapter_request, backend_path: str) -> Response:
    if request.method == "OPTIONS":
        return _preflight_response()
    return _response_from_upstream(_proxy(adapter_request, backend_path))


def _json_error(status_code: int, message: str, details: Any = None):
    payload = {"error": message}
    if details is not None:
        payload["details"] = details
    return jsonify(payload), status_code


def _validation_status(report: Any) -> str:
    if isinstance(report, dict):
        return str(report.get("status") or "").strip().lower()
    return ""


def _invalid_codegen_nodes(
    generated_nodes: list[Any],
    expected_flow_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """List the generated node results that cannot be attached.

    A result is invalid when it is not an object, has no ``flow_id`` or
    ``generated_artifact``, did not pass validation, or has no non-empty ``.py``
    file. When ``expected_flow_ids`` is given, missing, duplicated and unknown
    flow ids are reported too. Returns ``[]`` when every result is usable.
    """
    invalid_nodes: list[dict[str, Any]] = []
    seen_flow_ids: list[str] = []
    for item in generated_nodes:
        if not isinstance(item, dict):
            invalid_nodes.append(
                {
                    "flow_id": "",
                    "errors": ["Generated node result is not an object."],
                }
            )
            continue
        flow_id = str(item.get("flow_id") or "").strip()
        if not flow_id:
            invalid_nodes.append(
                {
                    "flow_id": "",
                    "errors": ["Generated node result is missing flow_id."],
                }
            )
            continue
        seen_flow_ids.append(flow_id)
        artifact = item.get("generated_artifact")
        if not isinstance(artifact, dict):
            invalid_nodes.append(
                {
                    "flow_id": flow_id,
                    "errors": ["Generated node result is missing generated_artifact."],
                }
            )
            continue
        errors: list[str] = []
        report = artifact.get("validation_report")
        if _validation_status(report) != "valid":
            errors.append("Generated node validation did not pass.")
        files = artifact.get("files") if isinstance(artifact.get("files"), list) else []
        has_python_script = any(
            isinstance(file_item, dict)
            and str(file_item.get("filename") or "").strip().lower().endswith(".py")
            and isinstance(file_item.get("content"), str)
            and bool(str(file_item.get("content") or "").strip())
            for file_item in files
        )
        if not has_python_script:
            errors.append("Generated node does not include a non-empty Python script.")
        if errors:
            invalid_nodes.append(
                {
                    "flow_id": flow_id,
                    "errors": errors,
                    "validation_report": report if isinstance(report, dict) else {},
                    "data_contract": artifact.get("data_contract")
                    if isinstance(artifact.get("data_contract"), dict)
                    else {},
                }
            )

    expected = [str(flow_id).strip() for flow_id in (expected_flow_ids or []) if str(flow_id).strip()]
    for flow_id in expected:
        count = seen_flow_ids.count(flow_id)
        if count == 0:
            invalid_nodes.append(
                {
                    "flow_id": flow_id,
                    "errors": ["No generated files were returned for this pipeline node."],
                }
            )
        elif count > 1:
            invalid_nodes.append(
                {
                    "flow_id": flow_id,
                    "errors": ["More than one generated result was returned for this pipeline node."],
                }
            )
    expected_set = set(expected)
    unknown_flow_ids = sorted(set(seen_flow_ids) - expected_set) if expected else []
    for flow_id in unknown_flow_ids:
        invalid_nodes.append(
            {
                "flow_id": flow_id,
                "errors": ["Generated files were returned for an unknown pipeline node."],
            }
        )
    return invalid_nodes


def _upstream_json(upstream: LocalApiResponse) -> Any:
    try:
        return upstream.json()
    except ValueError:
        return {"status": upstream.status_code, "text": upstream.text}


def _request_json() -> dict[str, Any]:
    value = request.get_json(silent=True) or {}
    return value if isinstance(value, dict) else {}


def _filename_from_request() -> str:
    data = _request_json()
    return str(
        data.get("filename")
        or request.form.get("filename")
        or request.args.get("filename")
        or ""
    ).strip()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _codegen_job_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep progress metadata while avoiding duplicate generated file payloads."""
    return {
        key: deepcopy(payload[key])
        for key in (
            "run_id",
            "status",
            "resumed_from_run_id",
            "resume_from_flow_id",
            "started_at",
            "finished_at",
            "duration_ms",
            "queue_duration_ms",
            "timing_interrupted",
            "generation_run",
            "error",
            "created_at",
            "updated_at",
        )
        if key in payload
    }


def _codegen_context_fingerprint(context: dict[str, Any]) -> str:
    encoded = json.dumps(
        context,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _codegen_run_summary(local_run: dict[str, Any]) -> dict[str, Any]:
    """Build the summary of one stored codegen run for the run list.

    Merges the last remote job snapshot with the gateway's metadata and a
    ``persistence`` status: cancelled, persisted, not_persisted or pending.
    """
    metadata = (
        local_run.get("metadata")
        if isinstance(local_run.get("metadata"), dict)
        else {}
    )
    remote_job = (
        local_run.get("remote_job")
        if isinstance(local_run.get("remote_job"), dict)
        else {}
    )
    if local_run.get("cancelled"):
        persistence = {"status": "cancelled"}
    elif local_run.get("persisted_response"):
        persistence = {
            "status": "persisted"
            if local_run.get("persisted")
            else "not_persisted"
        }
    else:
        persistence = {"status": "pending"}
    return {
        **remote_job,
        "run_id": str(local_run.get("run_id") or remote_job.get("run_id") or ""),
        "status": str(
            local_run.get("status") or remote_job.get("status") or "queued"
        ),
        "mode": metadata.get("generation_mode", ""),
        "data_awareness": metadata.get("data_awareness", {}),
        "generation_scope": metadata.get("generation_scope", "all"),
        "target_flow_ids": metadata.get("target_flow_ids", []),
        "reusable_flow_ids": metadata.get("reusable_flow_ids", []),
        "preflight": metadata.get("preflight", {}),
        "model": metadata.get("model", {}),
        "persistence": persistence,
        "created_at": local_run.get("created_at"),
        "updated_at": local_run.get("updated_at"),
    }


def _codegen_run_response_metadata(
    local_run: dict[str, Any] | None,
) -> dict[str, Any]:
    metadata = (
        local_run.get("metadata")
        if isinstance(local_run, dict)
        and isinstance(local_run.get("metadata"), dict)
        else {}
    )
    return {
        "mode": metadata.get("generation_mode", ""),
        "data_awareness": metadata.get("data_awareness", {}),
        "generation_scope": metadata.get("generation_scope", "all"),
        "target_flow_ids": metadata.get("target_flow_ids", []),
        "reusable_flow_ids": metadata.get("reusable_flow_ids", []),
        "preflight": metadata.get("preflight", {}),
        "model": metadata.get("model", {}),
    }


def _node_data(node: dict[str, Any]) -> dict[str, Any]:
    return node_data(node)


def _node_file_entries(
    node: dict[str, Any],
    *,
    include_samples: bool = False,
    include_runtime_artifacts: bool = False,
) -> list[dict[str, Any]]:
    return node_file_entries(
        node,
        bucket_for=node_bucket_name,
        sample=_sample_file_descriptor if include_samples else None,
        include_runtime_artifacts=include_runtime_artifacts,
    )


def _is_codegen_runtime_file(filename: str) -> bool:
    return is_codegen_runtime_file(filename)


def _sample_file_descriptor(
    bucket: str,
    filename: str,
    descriptor: dict[str, Any],
) -> dict[str, Any]:
    try:
        response = _proxy(
            dispatch_object_request,
            "minio_read_file",
            method="GET",
            params={"bucket_name": bucket, "filename": filename},
            data=b"",
        )
        response.raise_for_status()
    except Exception:
        return {}
    return sample_from_bytes(
        response.content, descriptor, binary_max_bytes=CODEGEN_SAMPLE_BINARY_MAX_BYTES
    )


def _node_descriptor(
    node: dict[str, Any],
    *,
    include_samples: bool = False,
) -> dict[str, Any]:
    return node_descriptor(
        node,
        bucket_for=node_bucket_name,
        sample=_sample_file_descriptor if include_samples else None,
    )


def _build_codegen_context(
    graph: dict[str, Any],
    node_id: str,
    *,
    include_samples: bool = False,
) -> dict[str, Any] | None:
    """Build the codegen context for generating the script of one node.

    The context holds the target node, all node descriptors and edges, and the
    input files of the upstream nodes (or of the node itself when it has no
    upstream files). With ``include_samples`` file samples are read from MinIO.
    Returns None when ``node_id`` is not in the graph.
    """
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    edges = graph.get("edges") if isinstance(graph.get("edges"), list) else []
    target = next((node for node in nodes if str(node.get("id") or "") == node_id), None)
    if target is None:
        return None

    upstream_ids = [
        str(edge.get("source"))
        for edge in edges
        if isinstance(edge, dict) and str(edge.get("target") or "") == node_id
    ]
    downstream_ids = [
        str(edge.get("target"))
        for edge in edges
        if isinstance(edge, dict) and str(edge.get("source") or "") == node_id
    ]
    descriptors = [
        _node_descriptor(node, include_samples=include_samples)
        for node in nodes
        if isinstance(node, dict)
    ]
    node_by_id = {
        descriptor["flow_id"]: descriptor
        for descriptor in descriptors
        if descriptor.get("flow_id")
    }
    available_inputs = []
    for upstream_id in upstream_ids:
        available_inputs.extend(node_by_id.get(upstream_id, {}).get("files") or [])
    if not available_inputs:
        available_inputs = _node_file_entries(target, include_samples=include_samples)

    target_descriptor = _node_descriptor(target)
    # The output name is the node label reduced to lowercase letters, digits and "_".
    output_name = (
        "".join(
            char.lower() if char.isalnum() else "_"
            for char in (target_descriptor["label"] or node_id)
        ).strip("_")
        or "output"
    )
    return {
        "schema_version": "inlumen.script-generation-context@1",
        "target_node": target_descriptor,
        "pipeline": graph.get("pipeline") if isinstance(graph.get("pipeline"), dict) else {},
        "graph": {
            "nodes": descriptors,
            "edges": [
                {
                    "source": str(edge.get("source")),
                    "target": str(edge.get("target")),
                    "source_port": str(edge.get("sourceHandle") or edge.get("source_port") or ""),
                    "target_port": str(edge.get("targetHandle") or edge.get("target_port") or ""),
                }
                for edge in edges
                if isinstance(edge, dict) and edge.get("source") and edge.get("target")
            ],
            "upstream_nodes": upstream_ids,
            "downstream_nodes": downstream_ids,
        },
        "available_inputs": available_inputs,
        "expected_outputs": [
            {
                "name": output_name,
                "kind": "json",
                "format": "json",
                "description": "Generated node output.",
            }
        ],
        "runtime_constraints": {
            "language": "python",
            "python_version": "3.11",
            "base_image": "python:3.11-slim",
            "allowed_packages": DEFAULT_CODEGEN_ALLOWED_PACKAGES,
            "allow_unlisted_model_packages": True,
            "network_allowed": True,
            "max_runtime_seconds": 900,
        },
    }


def _codegen_route_error(exc: Exception, message: str):
    """Turn a codegen failure into an error response.

    A model provider error keeps its own status and message; any other exception
    is logged and answered with a fixed 502 message.
    """
    from inlumen.llm_requests import provider_error

    error = provider_error(exc)
    if error is None:
        return internal_error_response(exc, message, status_code=502, code="upstream_error")
    return _json_error(error.status_code, str(error), {"code": error.code, "param": error.param})


def _codegen_http_error(exc: HTTPError, http_request: Request):
    """Convert an HTTP error from the codegen service into a ProviderRequestError.

    The service's ``detail`` field (text, object or list of validation errors)
    becomes the error body; the LLM key and service key sent in the request are
    masked in the message.
    """
    from inlumen.llm_requests import ProviderRequestError

    try:
        body = json.loads(exc.read().decode("utf-8", errors="replace"))
    except (ValueError, UnicodeError):
        body = {}
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str):
        body = {"message": detail}
    elif isinstance(detail, dict):
        body = detail
    elif isinstance(detail, list):
        messages = []
        for item in detail:
            if isinstance(item, dict) and isinstance(item.get("msg"), str):
                location = ".".join(str(part) for part in item.get("loc", ()))
                messages.append(f"{location}: {item['msg']}" if location else item["msg"])
        body = {"message": "; ".join(messages), "code": "validation_error"}
    return ProviderRequestError.from_body(
        exc.code,
        body,
        secrets=(
            http_request.get_header("X-llm-api-key", ""),
            http_request.get_header("Authorization", "").removeprefix("Bearer "),
        ),
    )


def _post_codegen_request(payload: dict[str, Any]) -> dict[str, Any]:
    """POST a node-script request to the codegen service and return its JSON.

    Raises ProviderRequestError on an HTTP error, RuntimeError when the
    service cannot be reached (URLError) or answers JSON that is not an object.
    An answer that is not JSON raises json.JSONDecodeError, and a read that
    exceeds ``CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS`` raises TimeoutError; both
    are not converted.
    """
    encoded, headers = _codegen_request_parts(payload)
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/node-script",
        data=encoded,
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(http_request, timeout=CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        raise _codegen_http_error(exc, http_request) from exc
    except URLError as exc:
        raise RuntimeError(f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}") from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid response")
    return parsed


def _post_codegen_pipeline_request(payload: dict[str, Any]) -> dict[str, Any]:
    """POST a whole-pipeline request to the codegen service and wait for the result.

    Same errors as ``_post_codegen_request``; times out after
    ``CODEGEN_PIPELINE_REQUEST_TIMEOUT_SECONDS``.
    """
    encoded, headers = _codegen_request_parts(payload)
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/pipeline-scripts",
        data=encoded,
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(
            http_request,
            timeout=CODEGEN_PIPELINE_REQUEST_TIMEOUT_SECONDS,
        ) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        raise _codegen_http_error(exc, http_request) from exc
    except URLError as exc:
        raise RuntimeError(f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}") from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid response")
    return parsed


def _post_codegen_pipeline_run_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Start a background pipeline generation run in the codegen service.

    Returns the service's run record. Same errors as ``_post_codegen_request``.
    """
    encoded, headers = _codegen_request_parts(payload)
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/pipeline-scripts/runs",
        data=encoded,
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(http_request, timeout=CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        raise _codegen_http_error(exc, http_request) from exc
    except URLError as exc:
        raise RuntimeError(f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}") from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid response")
    return parsed


def _post_codegen_pipeline_run_resume_request(
    run_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Ask the codegen service to resume run ``run_id`` as a new run.

    Returns the new run record. Same errors as ``_post_codegen_request``.
    """
    encoded, headers = _codegen_request_parts(payload)
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/pipeline-scripts/runs/{run_id}/resume",
        data=encoded,
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(http_request, timeout=CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        raise _codegen_http_error(exc, http_request) from exc
    except URLError as exc:
        raise RuntimeError(f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}") from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid response")
    return parsed


def _get_codegen_pipeline_run_request(run_id: str) -> dict[str, Any]:
    """Fetch the state of codegen run ``run_id`` from the codegen service.

    Same errors as ``_post_codegen_request``.
    """
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/pipeline-scripts/runs/{run_id}",
        headers=_codegen_request_headers(include_content_type=False),
        method="GET",
    )
    try:
        with urlopen(http_request, timeout=CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        raise _codegen_http_error(exc, http_request) from exc
    except URLError as exc:
        raise RuntimeError(f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}") from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid response")
    return parsed


def _cancel_codegen_pipeline_run_request(run_id: str) -> dict[str, Any]:
    """Cancel codegen run ``run_id`` in the codegen service.

    A 4xx answer that flask_setup passes on raises UpstreamRejected with the
    service's message; other failures raise RuntimeError.
    """
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/pipeline-scripts/runs/{run_id}",
        headers=_codegen_request_headers(include_content_type=False),
        method="DELETE",
    )
    try:
        with urlopen(
            http_request,
            timeout=CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS,
        ) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        if UpstreamRejected.passes_on(exc.code):
            raise UpstreamRejected(
                exc.code, f"Codegen service rejected cancellation: {upstream_detail(detail)}"
            ) from exc
        raise RuntimeError(
            f"Codegen service rejected cancellation: {exc.code} {detail}"
        ) from exc
    except URLError as exc:
        raise RuntimeError(
            f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}"
        ) from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid cancellation response")
    return parsed


def _clear_codegen_pipeline_runs_request() -> dict[str, Any]:
    """Delete the run history of the codegen service (timeout at most 10 seconds).

    Raises RuntimeError when the service refuses or cannot be reached.
    """
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/generate/pipeline-scripts/runs",
        headers=_codegen_request_headers(include_content_type=False),
        method="DELETE",
    )
    try:
        with urlopen(
            http_request,
            timeout=min(CODEGEN_NODE_REQUEST_TIMEOUT_SECONDS, 10),
        ) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Codegen service rejected history cleanup: {exc.code} {detail}"
        ) from exc
    except URLError as exc:
        raise RuntimeError(
            f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}"
        ) from exc
    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen service returned an invalid cleanup response")
    return parsed


def _clear_codegen_run_history() -> dict[str, Any]:
    """Clear gateway history even if the private service is unavailable."""
    deleted_count = len(CODEGEN_RUN_STORE.list(limit=100))
    remote_cleanup: dict[str, Any] | None = None
    warning = ""
    try:
        remote_cleanup = _clear_codegen_pipeline_runs_request()
    except Exception as exc:
        # The exception text names the private service address; log it only.
        log_exception(exc)
        warning = "The code generation service could not clear its run history."
    CODEGEN_RUN_STORE.clear()
    return {
        "status": "cleared",
        "deleted_count": deleted_count,
        "remote_cleanup": remote_cleanup,
        **({"warning": warning} if warning else {}),
    }


def _prepare_codegen_request(
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Copy a codegen payload without its API key fields.

    The key travels in a header instead (see ``_codegen_request_headers``). When
    auth is enabled the attached input files are also embedded in the context.
    """
    request_payload = deepcopy(payload)
    raw_config = request_payload.get("llm_config")
    if isinstance(raw_config, dict):
        raw_config.pop("api_key", None)
        raw_config.pop("apiKey", None)
        raw_config.pop("credential_id", None)
        raw_config.pop("config_id", None)
    if is_auth_enabled():
        _stage_codegen_inputs(request_payload.get("context"))
    return request_payload


def _stage_codegen_inputs(context: Any) -> None:
    """Transfer authorized bytes once; durable jobs retry without user credentials.

    Context descriptors are built server-side from the current workspace graph.
    Only attached files are transported, never locations supplied by codegen.
    """
    limit = int(os.getenv("INLUMEN_CODEGEN_INPUT_MAX_BYTES", str(50 * 1024 * 1024)))
    total_limit = int(os.getenv("INLUMEN_CODEGEN_INPUT_TOTAL_MAX_BYTES", str(100 * 1024 * 1024)))
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    total = 0

    def visit(value: Any) -> None:
        """Embed the bytes of every attached file found in ``value`` (recursive).

        Raises ValueError for a bucket outside the workspace, an unreadable file,
        or when a file or the total exceeds its byte limit.
        """
        nonlocal total
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            if value.get("filename") and value.get("bucket"):
                bucket = str(value.get("snapshot_bucket") or value["bucket"])
                name = str(value.get("snapshot_object") or value["filename"])
                if not bucket_belongs_to_workspace(value["bucket"]) or not bucket_belongs_to_workspace(bucket):
                    raise ValueError("Validation inputs must remain within the current workspace")
                key = (bucket, name)
                if key not in cache:
                    response = _proxy(dispatch_object_request, "minio_read_file", method="GET",
                                      params={"bucket_name": bucket, "filename": name, "max_bytes": limit}, data=b"")
                    if not response.ok:
                        raise ValueError("Attached validation input could not be read")
                    content = response.content
                    if len(content) > limit:
                        raise ValueError("Attached validation inputs exceed the configured transport limit")
                    cache[key] = {"content_base64": base64.b64encode(content).decode("ascii"),
                                  "content_sha256": hashlib.sha256(content).hexdigest()}
                total += len(cache[key]["content_base64"])
                if total > total_limit:
                    raise ValueError("Attached validation inputs exceed the configured transport limit")
                value["sample"] = {**(value.get("sample") or {}), **cache[key]}
                return
            for item in value.values():
                visit(item)
    if not isinstance(context, dict):
        return
    # Never traverse arbitrary node parameters or user-authored metadata.
    graph = context.get("graph") or {}
    for node in graph.get("nodes", []):
        visit(node.get("files", []))
    visit((context.get("target_node") or {}).get("files", []))
    visit(context.get("available_inputs", []))


def _codegen_llm_api_key(payload: dict[str, Any] | None) -> str:
    """Return the LLM API key for a codegen payload, or "" when there is none.

    A key in ``llm_config`` wins; otherwise the key stored for its
    ``credential_id`` or ``config_id`` is read from the credential store.
    """
    if not isinstance(payload, dict):
        return ""
    config = payload.get("llm_config")
    if not isinstance(config, dict):
        return ""
    supplied = str(config.get("api_key") or config.get("apiKey") or "").strip()
    if supplied:
        return supplied
    return get_llm_credential(str(config.get("credential_id") or config.get("config_id") or "")) or ""


def _codegen_request_headers(
    *,
    include_content_type: bool = True,
    llm_api_key: str = "",
) -> dict[str, str]:
    """Headers for a codegen service call: workspace, service key and LLM key."""
    headers = {"Accept": "application/json"}
    headers[WORKSPACE_HEADER] = current_principal().workspace_id
    if include_content_type:
        headers["Content-Type"] = "application/json"

    service_api_key = (
        os.getenv("INLUMEN_CODEGEN_SERVICE_API_KEY", "").strip()
        or CODEGEN_SERVICE_API_KEY
    )
    if service_api_key:
        headers["Authorization"] = f"Bearer {service_api_key}"
    if llm_api_key:
        headers["X-LLM-API-Key"] = llm_api_key
    return headers


def _codegen_request_parts(
    payload: dict[str, Any] | None = None,
) -> tuple[bytes | None, dict[str, str]]:
    """Encode a codegen payload and build its headers.

    The ``llm_config`` is first resolved through the shared application LLM
    settings. Without a payload the body is None and no Content-Type is set.
    """
    request_payload: dict[str, Any] | None = None
    if payload is not None and isinstance(payload.get("llm_config"), dict):
        payload = {
            **payload,
            "llm_config": application_llm_request_config(payload["llm_config"], purpose="codegen"),
        }
    if payload is not None:
        request_payload = _prepare_codegen_request(payload)
    headers = _codegen_request_headers(
        include_content_type=payload is not None,
        llm_api_key=_codegen_llm_api_key(payload),
    )
    encoded = (
        json.dumps(request_payload).encode("utf-8")
        if request_payload is not None
        else None
    )
    return encoded, headers


def _codegen_configuration_hash(
    graph: dict[str, Any],
    node_id: str,
    artifact: dict[str, Any],
) -> str:
    """Hash of the node definition, implementation plan, generator and contract.

    Used as the artifact's ``configuration_hash`` when the codegen service did
    not send one.
    """
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    node = next((item for item in nodes if str(item.get("id") or "") == node_id), None)
    data = _node_data(node) if isinstance(node, dict) else {}
    definition_id = configuration_definition_id(data, flow_id=node_id)
    try:
        definition_version = int(data.get("definition_version") or 1)
    except (TypeError, ValueError):
        definition_version = 1
    implementation = implementation_plan_from_data(data)
    contract = artifact.get("data_contract")
    contract_version = (
        str(contract.get("version") or contract.get("contract_id") or "")
        if isinstance(contract, dict)
        else ""
    )
    return configuration_hash(
        definition_id=definition_id,
        definition_version=max(definition_version, 1),
        implementation=implementation,
        generator=str(artifact.get("generator") or "inlumen-codegen-service"),
        generator_version=str(artifact.get("generator_version") or ""),
        contract_version=contract_version,
    )


def _persist_codegen_artifact(
    node_id: str,
    artifact: dict[str, Any],
    graph: dict[str, Any],
    *, publish: bool = True,
) -> dict[str, Any]:
    """Store generated files in the node's MinIO bucket and return the attached artifact.

    Each file is written under ``.generated/<sha256>/<filename>``. When the files
    include ``inlumen.task.json`` the portable package is validated first (raises
    on an invalid package). With ``publish`` the artifact is also written to the
    graph through ``neo4j_replace_task_packages``. Storage and graph errors are
    raised.
    """
    files = artifact.get("files") if isinstance(artifact.get("files"), list) else []
    portable = {item["filename"]: item.get("content", "") for item in files if item.get("filename") not in PLATFORM_FILES and not item.get("filename", "").lower().startswith("dockerfile")}
    if TASK_METADATA_FILENAME in portable:
        validate_package(portable)
    runtime_environment = runtime_environment_from_files(files)
    stored_files = []
    file_hashes: dict[str, str] = {}
    bucket = node_bucket_name(node_id)
    for file_item in files:
        if not isinstance(file_item, dict):
            continue
        filename = str(file_item.get("filename") or "").strip()
        content = file_item.get("content")
        if not filename or not isinstance(content, str):
            continue
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        object_name = f".generated/{content_hash}/{filename}"
        storage_response = _proxy(
            dispatch_object_request,
            "minio_update_text_file",
            method="PUT",
            data=b"",
            json_payload={
                "bucket_id": node_id,
                "filename": object_name,
                "content": content,
            },
        )
        storage_response.raise_for_status()
        stored_files.append(
            {
                "filename": filename,
                "bucket": bucket,
                "snapshot_bucket": bucket,
                "snapshot_object": object_name,
                "content_type": str(file_item.get("content_type") or "text/plain"),
                "role": "code",
            }
        )
        file_hashes[filename] = "sha256:" + hashlib.sha256(
            content.encode("utf-8")
        ).hexdigest()

    generated_artifact = {
        **artifact,
        "status": "current",
        "configuration_hash": artifact.get("configuration_hash")
        or _codegen_configuration_hash(graph, node_id, artifact),
        "files": stored_files,
        "file_hashes": file_hashes,
        "runtime_environment": runtime_environment,
        "provenance": {
            **(
                artifact.get("provenance")
                if isinstance(artifact.get("provenance"), dict)
                else {}
            ),
            "origin": "ai_generated",
            "user_modified": False,
            "attached_at": _utc_now_iso(),
        },
    }
    if publish:
        graph_response = _proxy(dispatch_graph_request, "neo4j_replace_task_packages", method="POST", data=b"",
            json_payload={"packages": [{"node_id": node_id, "artifact": generated_artifact, "files": stored_files}]})
        graph_response.raise_for_status()
    return generated_artifact


def _mark_codegen_artifact_user_modified(
    node_id: str,
    *,
    python_source: str | None = None,
) -> dict[str, Any] | None:
    """Mark code as user-owned and refresh advisory env-var analysis."""
    try:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        nodes = graph.get("nodes") if isinstance(graph, dict) else []
        node = next(
            (
                item
                for item in nodes or []
                if isinstance(item, dict) and _node_flow_id(item) == node_id
            ),
            None,
        )
        data = _node_data(node) if isinstance(node, dict) else {}
        artifact = (
            deepcopy(data.get("generated_artifact"))
            if isinstance(data.get("generated_artifact"), dict)
            else {}
        )
        if not artifact:
            artifact = {
                "status": "current",
                "generator": "user-upload",
            }
        if isinstance(data.get("file_buckets"), list):
            artifact["files"] = [deepcopy(item) for item in data["file_buckets"] if isinstance(item, dict) and item.get("role") == "code"]
        artifact.pop("package_digest", None)
        artifact["status"] = "stale"
        if python_source is not None:
            artifact["runtime_environment"] = discover_runtime_environment(
                python_source
            )
        artifact["provenance"] = {
            **(
                artifact.get("provenance")
                if isinstance(artifact.get("provenance"), dict)
                else {}
            ),
            "user_modified": True,
            "modified_at": _utc_now_iso(),
        }
        update_response = _proxy(
            dispatch_graph_request,
            "neo4j_update_generated_artifact",
            method="POST",
            data=b"",
            json_payload={
                "flow_id": node_id,
                "generated_artifact": artifact,
            },
        )
        update_response.raise_for_status()
        return artifact
    except Exception:
        # File writes remain authoritative even if the ownership annotation
        # cannot be recorded because a dependency is temporarily unavailable.
        return None


def _persist_codegen_run_report(run_report: Any) -> dict[str, Any] | None:
    """Write a generation run report to MinIO as ``<run_id>.json``.

    Returns the report with its storage location added, or with a warning added
    when the write failed. Returns the input unchanged when it has no run id,
    and None when it is not a dict.
    """
    if not isinstance(run_report, dict):
        return None
    run_id = str(run_report.get("run_id") or "").strip()
    if not run_id:
        return run_report
    filename = f"{run_id}.json"
    bucket_id = "pipeline-codegen-runs"
    bucket = node_bucket_name(bucket_id)
    report = {
        **run_report,
        "object_storage": {
            "bucket": bucket,
            "filename": filename,
        },
    }
    try:
        storage_response = _proxy(
            dispatch_object_request,
            "minio_update_text_file",
            method="PUT",
            data=b"",
            json_payload={
                "bucket_id": bucket_id,
                "filename": filename,
                "content": json.dumps(report, indent=2, sort_keys=True) + "\n",
            },
        )
        storage_response.raise_for_status()
    except Exception as exc:
        # The exception text (storage address, library message) stays in the log.
        LOGGER.warning(
            "Could not store a generation run report:\n%s",
            mask_credentials("".join(traceback.format_exception(type(exc), exc, exc.__traceback__))),
        )
        warnings = report.get("warnings") if isinstance(report.get("warnings"), list) else []
        warnings.append("Failed to persist generation run report.")
        report["warnings"] = warnings
    return report


def _build_pipeline_codegen_context(
    graph: dict[str, Any],
    *,
    include_samples: bool,
) -> dict[str, Any]:
    """Build the codegen context of the whole pipeline (see codegen.context.pipeline_context)."""
    return pipeline_context(
        graph,
        bucket_for=node_bucket_name,
        sample=_sample_file_descriptor if include_samples else None,
    )


def _build_external_ai_runtime_prompt(
    graph: dict[str, Any],
    high_level_prompt: str = "",
) -> str:
    """Build the text prompt a user can give an external AI tool to write the Task code.

    The prompt holds the pipeline request, the runtime rules, the required Task
    folder names, the inlumen.task.json schema and the graph. No file samples
    are read.
    """
    context = _build_pipeline_codegen_context(graph, include_samples=False)
    graph_context = context.get("graph") if isinstance(context.get("graph"), dict) else {}
    pipeline_request = str(high_level_prompt or "").strip()
    if not pipeline_request:
        pipeline_request = (
            "Infer the intended pipeline behavior from the node labels, descriptions, "
            "parameters, attachments, and edges below."
        )
    task_folders = [
        {"folder": task_package_folder(node['flow_id'], node['label']) + '/', "flow_id": node['flow_id'], "label": node['label']}
        for node in graph_context.get('nodes', []) if node.get('type') == 'task'
    ]
    return (
        "Create one upload-ready code ZIP for the inLUMEN Tasks listed below. "
        "Use the exact folder paths; Sources and Destinations are managed by inLUMEN.\n\n"
        "Folder labels identify the work; the suffix is a stable node ID, not an execution order. "
        "Only graph edges define dependencies. Parallel branches remain separate Tasks, even when labels repeat.\n\n"
        "HIGH-LEVEL PIPELINE REQUEST:\n"
        f"{pipeline_request}\n\n"
        "RUNTIME AND DELIVERY CONTRACT:\n"
        f"{EXTERNAL_AI_RUNTIME_RESPONSE_INSTRUCTION}\n\n"
        "REQUIRED TASK FOLDERS (do not rename or create connector packages):\n"
        f"{json.dumps(task_folders, indent=2)}\n\n"
        "AUTHORITATIVE inlumen.task.json SCHEMA (Draft 2020-12):\n"
        f"{json.dumps(TASK_SCHEMA, indent=2)}\n\n"
        "RUNTIME CONSTRAINTS:\n"
        f"{json.dumps(context['runtime_constraints'], indent=2)}\n\n"
        "PIPELINE GRAPH:\n"
        f"{json.dumps(graph_context, indent=2, sort_keys=True)}\n"
    )


def _pipeline_sample_data_summary(graph: dict[str, Any]) -> dict[str, Any]:
    """Summarize which nodes have attached data files (names, kinds and formats only)."""
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    sample_nodes = []
    sample_count = 0
    for node in nodes:
        if not isinstance(node, dict):
            continue
        entries = _node_file_entries(node, include_runtime_artifacts=False)
        if not entries:
            continue
        data = _node_data(node)
        flow_id = str(node.get("id") or data.get("flow_id") or data.get("id") or "")
        sample_count += len(entries)
        sample_nodes.append(
            {
                "flow_id": flow_id,
                "label": str(data.get("label") or ""),
                "type": normalize_step_type(data.get("type")),
                "files": [
                    {
                        "filename": str(item.get("filename") or ""),
                        "kind": str(item.get("kind") or ""),
                        "format": str(item.get("format") or ""),
                    }
                    for item in entries
                ],
            }
        )
    return {
        "has_sample_data": sample_count > 0,
        "sample_file_count": sample_count,
        "sample_nodes": sample_nodes,
    }


PIPELINE_CODEGEN_SCOPES = {"missing_changed", "selected", "all"}


def _node_flow_id(node: dict[str, Any]) -> str:
    data = _node_data(node)
    return str(
        node.get("id") or data.get("flow_id") or data.get("id") or ""
    ).strip()


def _node_codegen_file_names(node: dict[str, Any]) -> list[str]:
    data = _node_data(node)
    raw_files = (
        data.get("file_buckets")
        if isinstance(data.get("file_buckets"), list)
        else data.get("files")
    )
    if not isinstance(raw_files, list):
        return []
    names: list[str] = []
    for item in raw_files:
        if isinstance(item, str):
            filename = item.strip()
            role = ""
        elif isinstance(item, dict):
            filename = str(item.get("filename") or item.get("name") or "").strip()
            role = str(item.get("role") or "").strip().lower()
        else:
            continue
        if filename and (role == "code" or _is_codegen_runtime_file(filename)):
            names.append(filename)
    return sorted(set(names))


def _node_codegen_preflight_item(node: dict[str, Any]) -> dict[str, Any]:
    """Classify one node's code for generation planning.

    ``runtime_status`` is modified, manual, current, stale, invalid or missing;
    ``ownership`` is user, generated or none. ``reusable`` is true only for
    current, valid, unmodified code from the inLUMEN codegen service.
    """
    data = _node_data(node)
    flow_id = _node_flow_id(node)
    artifact = (
        data.get("generated_artifact")
        if isinstance(data.get("generated_artifact"), dict)
        else {}
    )
    validation_report = (
        artifact.get("validation_report")
        if isinstance(artifact.get("validation_report"), dict)
        else {}
    )
    provenance = (
        artifact.get("provenance")
        if isinstance(artifact.get("provenance"), dict)
        else {}
    )
    generator = str(artifact.get("generator") or "").strip()
    artifact_status = str(artifact.get("status") or "").strip().lower()
    validation_status = _validation_status(validation_report)
    code_files = _node_codegen_file_names(node)
    is_inlumen_generated = generator == "inlumen-codegen-service"
    user_modified = bool(provenance.get("user_modified"))
    reusable = (
        is_inlumen_generated
        and artifact_status == "current"
        and validation_status == "valid"
        and bool(artifact.get("files"))
        and not user_modified
    )
    if user_modified:
        runtime_status = "modified"
        ownership = "user"
    elif code_files and not is_inlumen_generated:
        runtime_status = "manual"
        ownership = "user"
    elif reusable:
        runtime_status = "current"
        ownership = "generated"
    elif artifact:
        runtime_status = "stale" if artifact_status == "stale" else "invalid"
        ownership = "generated"
    else:
        runtime_status = "missing"
        ownership = "none"
    return {
        "flow_id": flow_id,
        "label": str(data.get("label") or flow_id),
        "type": normalize_step_type(data.get("type")),
        "runtime_status": runtime_status,
        "ownership": ownership,
        "reusable": reusable,
        "code_files": code_files,
        "validation_status": validation_status or "not_run",
    }


def _pipeline_codegen_preflight(
    graph: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Plan which Task nodes a pipeline generation request will (re)generate.

    ``generation_scope`` is missing_changed (default), selected or all. The plan
    lists target, reusable, replaced and user-owned (protected) nodes, and sets
    ``requires_full_generation`` when nodes outside the scope cannot be reused.
    Reads nothing outside ``graph``.
    """
    request_payload = payload if isinstance(payload, dict) else {}
    scope = str(request_payload.get("generation_scope") or "missing_changed").strip()
    if scope not in PIPELINE_CODEGEN_SCOPES:
        scope = "missing_changed"
    selected_flow_ids = {
        str(flow_id).strip()
        for flow_id in request_payload.get("selected_flow_ids") or []
        if str(flow_id).strip()
    }
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    items = [
        _node_codegen_preflight_item(node)
        for node in nodes
        if isinstance(node, dict)
        and _node_flow_id(node)
        and normalize_step_type(_node_data(node).get("type")) == "task"
    ]
    all_flow_ids = {item["flow_id"] for item in items}
    selected_flow_ids.intersection_update(all_flow_ids)
    if scope == "all":
        target_flow_ids = set(all_flow_ids)
    elif scope == "selected":
        target_flow_ids = set(selected_flow_ids)
    else:
        # missing_changed: every Task without reusable code, except manual code.
        target_flow_ids = {
            item["flow_id"]
            for item in items
            if not item["reusable"] and item["runtime_status"] != "manual"
        }
    protected_flow_ids = {
        item["flow_id"]
        for item in items
        if item["flow_id"] in target_flow_ids
        and item["ownership"] == "user"
    }
    replacement_flow_ids = {
        item["flow_id"]
        for item in items
        if item["flow_id"] in target_flow_ids
        and item["runtime_status"] != "missing"
    }
    reusable_flow_ids = {
        item["flow_id"]
        for item in items
        if item["flow_id"] not in target_flow_ids and item["reusable"]
    }
    non_reusable_outside_scope = {
        item["flow_id"]
        for item in items
        if item["flow_id"] not in target_flow_ids and not item["reusable"]
    }
    requires_full_generation = (
        bool(non_reusable_outside_scope)
        or scope == "all"
        or (bool(all_flow_ids) and target_flow_ids == all_flow_ids)
    )
    sample_data = _pipeline_sample_data_summary(graph)
    return {
        "scope": scope,
        "nodes": items,
        "node_count": len(items),
        "target_flow_ids": sorted(target_flow_ids),
        "target_count": len(target_flow_ids),
        "selected_flow_ids": sorted(selected_flow_ids),
        "reusable_flow_ids": sorted(reusable_flow_ids),
        "reused_count": len(reusable_flow_ids),
        "replacement_flow_ids": sorted(replacement_flow_ids),
        "replacement_count": len(replacement_flow_ids),
        "protected_flow_ids": sorted(protected_flow_ids),
        "protected_count": len(protected_flow_ids),
        "requires_full_generation": requires_full_generation,
        "candidate_flow_ids": sorted(
            all_flow_ids if requires_full_generation else target_flow_ids
        ),
        "candidate_count": (
            len(all_flow_ids) if requires_full_generation else len(target_flow_ids)
        ),
        "sample_data": sample_data,
    }


def _hydrate_reusable_codegen_node(
    node: dict[str, Any],
) -> dict[str, Any] | None:
    """Load the file contents of a node's current, valid generated artifact.

    Files without inline content are read from MinIO. Returns None when the
    artifact is not current and valid, has no files, or a file cannot be read.
    """
    data = _node_data(node)
    artifact = (
        deepcopy(data.get("generated_artifact"))
        if isinstance(data.get("generated_artifact"), dict)
        else {}
    )
    if (
        str(artifact.get("status") or "").lower() != "current"
        or _validation_status(artifact.get("validation_report")) != "valid"
    ):
        return None
    hydrated_files: list[dict[str, Any]] = []
    for file_item in artifact.get("files") or []:
        if not isinstance(file_item, dict):
            continue
        filename = str(file_item.get("filename") or "").strip()
        if not filename:
            continue
        content = file_item.get("content")
        if not isinstance(content, str):
            bucket = str(
                file_item.get("bucket")
                or node_bucket_name(_node_flow_id(node))
            ).strip().lower()
            try:
                response = _proxy(
                    dispatch_object_request,
                    "minio_read_file",
                    method="GET",
                    params={"bucket_name": bucket, "filename": filename},
                    data=b"",
                )
                response.raise_for_status()
                content = response.content.decode("utf-8")
            except Exception:
                return None
        hydrated_files.append(
            {
                "filename": filename,
                "content": content,
                "content_type": str(
                    file_item.get("content_type") or "text/plain"
                ),
            }
        )
    if not hydrated_files:
        return None
    artifact["files"] = hydrated_files
    return {
        "flow_id": _node_flow_id(node),
        "generated_artifact": artifact,
    }


def _normalize_codegen_repair_attempts(value: Any = None) -> int:
    # GenerationOptions and ResumePipelineGenerationRunRequest accept 0..6.
    try:
        return min(6, max(0, int(value))) if value is not None else 6
    except (TypeError, ValueError, OverflowError):
        return 6


def _build_pipeline_codegen_payload(
    graph: dict[str, Any],
    payload: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the codegen request for a pipeline and the metadata the gateway keeps.

    Returns ``(codegen_payload, metadata)``. The user instruction combines the
    fixed runtime rules, the high-level request and the extra instructions.
    When only some nodes are targeted, reusable nodes are sent with their code
    and the strategy becomes node_first; if any of them cannot be loaded, the
    whole pipeline is generated. Reads files from MinIO; writes nothing.
    """
    preflight = _pipeline_codegen_preflight(graph, payload)
    llm_config = (
        payload.get("llm_config")
        if isinstance(payload.get("llm_config"), dict)
        else {}
    )
    include_sample_data = payload.get("include_sample_data", True) is not False
    validation_mode = str(payload.get("validation_mode") or "pipeline_sample").strip()
    if validation_mode not in {"static", "unit", "edge", "pipeline_sample"}:
        validation_mode = "pipeline_sample"
    repair_attempts = _normalize_codegen_repair_attempts(payload.get("repair_attempts"))
    requested_generation_strategy = str(
        payload.get("generation_strategy") or "auto"
    ).strip()
    generation_strategy = {
        "auto": "pipeline_first",
        "single_pass": "pipeline_first",
        "per_node": "node_first",
        "pipeline_first": "pipeline_first",
        "node_first": "node_first",
    }.get(requested_generation_strategy, "pipeline_first")
    # high_level_prompt is the pipeline request from the design chat;
    # additional_instructions are the optional notes typed in the Generate dialog.
    high_level_prompt = str(payload.get("high_level_prompt") or "").strip()
    additional_instructions = str(
        payload.get("additional_instructions")
        or payload.get("user_instruction")
        or ""
    ).strip()
    if not high_level_prompt and "additional_instructions" not in payload:
        # Older clients send the pipeline request as user_instruction only.
        high_level_prompt, additional_instructions = additional_instructions, ""
    if additional_instructions == high_level_prompt:
        additional_instructions = ""
    user_instruction = PIPELINE_RUNTIME_ATTACHMENT_INSTRUCTION
    if high_level_prompt:
        user_instruction += (
            "\n\nHIGH-LEVEL PIPELINE REQUEST:\n"
            + high_level_prompt
        )
    if additional_instructions:
        user_instruction += (
            "\n\nADDITIONAL GENERATION INSTRUCTIONS (take precedence over the "
            "high-level request where they conflict):\n"
            + additional_instructions
        )
    target_flow_ids = list(preflight["target_flow_ids"])
    reusable_nodes: list[dict[str, Any]] = []
    if target_flow_ids and not preflight["requires_full_generation"]:
        nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
        reusable_ids = set(preflight["reusable_flow_ids"])
        for node in nodes:
            if not isinstance(node, dict) or _node_flow_id(node) not in reusable_ids:
                continue
            hydrated = _hydrate_reusable_codegen_node(node)
            if hydrated is None:
                reusable_nodes = []
                preflight["requires_full_generation"] = True
                preflight["candidate_flow_ids"] = [
                    item["flow_id"] for item in preflight["nodes"]
                ]
                preflight["candidate_count"] = preflight["node_count"]
                break
            reusable_nodes.append(hydrated)
    if preflight["requires_full_generation"]:
        reusable_nodes = []
    elif target_flow_ids:
        generation_strategy = "node_first"

    options = {
        "persist": False,
        "repair_attempts": repair_attempts,
        "include_sample_data": include_sample_data,
        "validation_mode": validation_mode,
        "generation_strategy": generation_strategy,
        "allow_deterministic_fallback": bool(payload.get("allow_deterministic_fallback")),
        "user_instruction": user_instruction,
        "target_flow_ids": (
            target_flow_ids if generation_strategy == "node_first" else []
        ),
    }
    metadata = {
        "generation_mode": str(payload.get("generation_mode") or "").strip(),
        "data_awareness": _pipeline_sample_data_summary(graph),
        "high_level_prompt": high_level_prompt,
        "additional_instructions": additional_instructions,
        "options": options,
        "generation_scope": preflight["scope"],
        "target_flow_ids": target_flow_ids,
        "reusable_flow_ids": preflight["reusable_flow_ids"],
        "preflight": preflight,
        "overwrite_manual_code": bool(payload.get("overwrite_manual_code")),
        "model": {
            "provider": str(llm_config.get("provider") or ""),
            "model": str(llm_config.get("model") or ""),
        },
    }
    return (
        {
            "context": _build_pipeline_codegen_context(
                graph,
                include_samples=include_sample_data,
            ),
            "options": options,
            "llm_config": payload.get("llm_config"),
            "reusable_nodes": reusable_nodes,
        },
        metadata,
    )


def _pipeline_codegen_conflict(
    metadata: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """Return ``(message, preflight)`` when generation must not start, else None.

    Generation is refused when nothing needs generating, or when user-owned code
    would be replaced without ``overwrite_manual_code``.
    """
    preflight = (
        metadata.get("preflight")
        if isinstance(metadata.get("preflight"), dict)
        else {}
    )
    target_flow_ids = preflight.get("target_flow_ids") or []
    if not target_flow_ids:
        return (
            "No runtime packages need generation for the selected scope.",
            preflight,
        )
    protected_flow_ids = preflight.get("protected_flow_ids") or []
    if protected_flow_ids and not metadata.get("overwrite_manual_code"):
        return (
            "The selected scope includes manually edited or uploaded code. "
            "Explicit replacement approval is required.",
            preflight,
        )
    return None


def _finalize_pipeline_codegen_response(
    codegen_response: dict[str, Any],
    graph: dict[str, Any],
    *,
    persist_flow_ids: set[str] | None = None,
    reused_flow_ids: set[str] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Validate a pipeline codegen result and attach the Task code it holds.

    Returns ``(False, details)`` without writing anything when integration
    validation failed or any Task result is invalid. Otherwise stores the files
    of the Task nodes in ``persist_flow_ids`` (all Tasks when None) in MinIO,
    replaces their packages in the graph in one call, and returns
    ``(True, result)``. The run report is written to MinIO in both cases.
    """
    generated_nodes = (
        codegen_response.get("nodes")
        if isinstance(codegen_response.get("nodes"), list)
        else []
    )
    integration_validation = (
        codegen_response.get("integration_validation")
        if isinstance(codegen_response.get("integration_validation"), dict)
        else {}
    )
    generation_run = _persist_codegen_run_report(codegen_response.get("generation_run"))
    graph_nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    # Boundary adapters and flow wiring are compiler-owned.  A Generate Code
    # request may use them while validating the complete graph, but it only
    # attaches implementations to Task components.
    expected_flow_ids = [
        str(
            node.get("id")
            or _node_data(node).get("flow_id")
            or _node_data(node).get("id")
            or ""
        ).strip()
        for node in graph_nodes
        if isinstance(node, dict)
        and normalize_step_type(_node_data(node).get("type")) == "task"
    ]
    expected_flow_ids = [flow_id for flow_id in expected_flow_ids if flow_id]
    task_flow_ids = set(expected_flow_ids)
    generated_task_nodes = [
        item
        for item in generated_nodes
        if isinstance(item, dict)
        and str(item.get("flow_id") or "").strip() in task_flow_ids
    ]
    invalid_nodes = _invalid_codegen_nodes(
        generated_task_nodes,
        expected_flow_ids,
    )
    if _validation_status(integration_validation) != "valid" or invalid_nodes:
        LOGGER.warning(
            "Pipeline code from the codegen service at %s failed validation; nothing was attached.",
            CODEGEN_SERVICE_URL,
        )
        return (
            False,
            {
                "nodes": generated_task_nodes,
                "edges": codegen_response.get("edges", []),
                "invalid_nodes": invalid_nodes,
                "integration_validation": integration_validation,
                "generation_run": generation_run,
            },
        )

    persisted_nodes = []
    run_id = str((generation_run or {}).get("run_id") or "").strip()
    for item in generated_nodes:
        if not isinstance(item, dict):
            continue
        flow_id = str(item.get("flow_id") or "").strip()
        artifact = item.get("generated_artifact")
        if not flow_id or not isinstance(artifact, dict):
            continue
        if flow_id not in task_flow_ids:
            continue
        if persist_flow_ids is not None and flow_id not in persist_flow_ids:
            continue
        artifact = {
            **artifact,
            **({"generation_run_id": run_id} if run_id else {}),
        }
        persisted_nodes.append(
            {
                "flow_id": flow_id,
                "generated_artifact": _persist_codegen_artifact(
                    flow_id,
                    artifact,
                    graph,
                    publish=False,
                ),
            }
        )
    if persisted_nodes:
        response = _proxy(dispatch_graph_request, "neo4j_replace_task_packages", method="POST", data=b"", json_payload={"packages": [
            {"node_id": item["flow_id"], "artifact": item["generated_artifact"], "files": item["generated_artifact"]["files"]} for item in persisted_nodes]})
        response.raise_for_status()
    return (
        True,
        {
            "nodes": persisted_nodes,
            "reused_flow_ids": sorted(reused_flow_ids or set()),
            "attached_flow_ids": [
                item["flow_id"] for item in persisted_nodes
            ],
            "edges": codegen_response.get("edges", []),
            "integration_validation": integration_validation,
            "generation_run": generation_run,
        },
    )


def _load_chatbot_configs() -> list[dict[str, Any]]:
    return load_chatbot_configs(CHATBOT_CONFIGS_PATH)


def _save_chatbot_configs(configs: list[dict[str, Any]]) -> None:
    save_chatbot_configs(CHATBOT_CONFIGS_PATH, configs)


def _chatbot_config_response(config: dict[str, Any]) -> dict[str, Any]:
    """Client view of a stored chatbot configuration.

    Never includes the API key, only ``has_api_key``. Fields are sent in both
    camelCase and snake_case.
    """
    openrouter_provider_only = _chatbot_provider_only(
        config.get("openrouterProviderOnly", config.get("openrouter_provider_only"))
    )
    codegen_openrouter_provider_only = _chatbot_provider_only(
        config.get(
            "codegenOpenrouterProviderOnly",
            config.get("codegen_openrouter_provider_only"),
        )
    )
    response = {
        "id": str(config.get("id") or ""),
        "name": str(config.get("name") or ""),
        "provider": str(config.get("provider") or "custom"),
        "model": str(config.get("model") or ""),
        "codegenModel": str(config.get("codegenModel") or config.get("codegen_model") or ""),
        "codegen_model": str(config.get("codegenModel") or config.get("codegen_model") or ""),
        "openrouterProviderOnly": openrouter_provider_only,
        "openrouter_provider_only": openrouter_provider_only,
        "codegenOpenrouterProviderOnly": codegen_openrouter_provider_only,
        "codegen_openrouter_provider_only": codegen_openrouter_provider_only,
        "baseUrl": str(config.get("baseUrl") or config.get("base_url") or ""),
        "base_url": str(config.get("baseUrl") or config.get("base_url") or ""),
        "system_prompt": str(config.get("system_prompt") or ""),
        "temperature": config.get("temperature", 0.7),
        "created_at": config.get("created_at"),
        "updated_at": config.get("updated_at"),
        "has_api_key": has_llm_credential(str(config.get("id") or "")),
    }
    if config.get("readOnly") or config.get("read_only"):
        response["readOnly"] = True
        response["read_only"] = True
    return response


def _chatbot_provider_only(value: Any) -> list[str]:
    values = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    return list(dict.fromkeys(
        str(item).strip().lower()
        for item in values
        if str(item).strip()
    ))


def _validate_chatbot_config_payload(
    payload: dict[str, Any],
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any] | tuple[Response, int]:
    """Merge a chatbot configuration payload over ``existing`` and check it.

    Returns the record to store, or a 400 error response when name, model,
    codegenModel or baseUrl is missing. The API key is not part of the record.
    """
    existing = existing or {}
    name = str(payload.get("name") or existing.get("name") or "").strip()
    provider = str(payload.get("provider") or existing.get("provider") or "custom").strip()
    model = str(payload.get("model") or existing.get("model") or "").strip()
    codegen_model = str(
        payload.get("codegenModel")
        or payload.get("codegen_model")
        or existing.get("codegenModel")
        or existing.get("codegen_model")
        or ""
    ).strip()
    openrouter_provider_only = _chatbot_provider_only(
        payload.get(
            "openrouterProviderOnly",
            payload.get(
                "openrouter_provider_only",
                existing.get("openrouterProviderOnly", existing.get("openrouter_provider_only")),
            ),
        )
    )
    codegen_openrouter_provider_only = _chatbot_provider_only(
        payload.get(
            "codegenOpenrouterProviderOnly",
            payload.get(
                "codegen_openrouter_provider_only",
                existing.get(
                    "codegenOpenrouterProviderOnly",
                    existing.get("codegen_openrouter_provider_only"),
                ),
            ),
        )
    )
    base_url = str(
        payload.get("baseUrl")
        or payload.get("base_url")
        or existing.get("baseUrl")
        or existing.get("base_url")
        or ""
    ).strip()
    if not name:
        return _json_error(400, "name is required")
    if not model:
        return _json_error(400, "model is required")
    if not codegen_model:
        return _json_error(400, "codegenModel is required")
    if not base_url:
        return _json_error(400, "baseUrl is required")
    now = _utc_now_iso()
    return {
        "id": str(existing.get("id") or payload.get("id") or uuid.uuid4()),
        "name": name,
        "provider": provider or "custom",
        "model": model,
        "codegenModel": codegen_model,
        "codegen_model": codegen_model,
        "openrouterProviderOnly": openrouter_provider_only,
        "openrouter_provider_only": openrouter_provider_only,
        "codegenOpenrouterProviderOnly": codegen_openrouter_provider_only,
        "codegen_openrouter_provider_only": codegen_openrouter_provider_only,
        "baseUrl": base_url,
        "base_url": base_url,
        "system_prompt": str(payload.get("system_prompt") or existing.get("system_prompt") or ""),
        "temperature": payload.get("temperature", existing.get("temperature", 0.7)),
        "created_at": existing.get("created_at") or now,
        "updated_at": now,
    }


@app.route("/api/graph/nodes", methods=["POST", "DELETE", "OPTIONS"])
@require_auth
def graph_nodes():
    """POST adds a node; DELETE removes the graph's active steps and their files.

    DELETE also clears the node secrets and the MinIO bucket of each deleted
    step, and adds a ``storage_cleanup`` list to the graph response.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    if request.method == "POST":
        return _response_from_upstream(_proxy(dispatch_graph_request, "neo4j_add_node"))

    graph_response = _proxy(dispatch_graph_request, "neo4j_clear_nodes")
    if not graph_response.ok:
        return _response_from_upstream(graph_response)

    graph_payload = _upstream_json(graph_response)
    deleted_ids = graph_payload.get("deleted_step_flow_ids") if isinstance(graph_payload, dict) else []
    storage_cleanup = []
    for flow_id in deleted_ids or []:
        clear_node_secrets(flow_id)
        storage_response = _proxy(
            dispatch_object_request,
            "minio_clear_bucket",
            method="DELETE",
            params={"bucket_id": flow_id},
            data=b"",
        )
        storage_cleanup.append({
            "flow_id": flow_id,
            "status": storage_response.status_code,
            "ok": storage_response.ok,
        })

    if isinstance(graph_payload, dict):
        graph_payload["storage_cleanup"] = storage_cleanup
        return jsonify(graph_payload), graph_response.status_code
    return jsonify({"graph": graph_payload, "storage_cleanup": storage_cleanup}), graph_response.status_code


@app.route("/api/admin/application-llm", methods=["GET", "PUT", "OPTIONS"])
@require_auth
def admin_application_llm():
    """GET or PUT the shared application LLM; application admin only (else 403).

    PUT needs ``enabled`` (bool), ``revision`` (the current revision) and
    ``config``; a stale revision answers 409 and an invalid config 400. The API
    key is stored, never returned.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    if not is_application_admin():
        return _json_error(403, "Application administrator role required.")
    if request.method == "GET":
        return jsonify(application_llm_settings()), 200
    payload = _request_json()
    if not isinstance(payload.get("enabled"), bool):
        return _json_error(400, "enabled must be a boolean")
    revision = payload.get("revision")
    if type(revision) is not int or revision < 0:
        return _json_error(400, "revision must be a non-negative integer")
    raw = payload.get("config")
    if not isinstance(raw, dict):
        return _json_error(400, "config is required")
    key = raw.get("api_key", raw.get("apiKey", ""))
    if not isinstance(key, str) or "\n" in key.strip() or "\r" in key.strip():
        return _json_error(400, "API key must be a single-line string")
    try:
        config = validate_application_llm_config(raw)
        save_application_llm(config, key.strip(), enabled=payload["enabled"], revision=revision, updated_by=current_principal().user_id)
    except ApplicationLLMConflict as exc:
        return _json_error(409, str(exc))
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return _json_error(400, str(exc))
    app.logger.info("Shared LLM updated by user=%s revision=%s enabled=%s", current_principal().user_id, revision + 1, payload["enabled"])
    return jsonify(application_llm_settings()), 200


@app.route("/api/chatbot-configs", methods=["GET", "POST", "OPTIONS"])
@require_auth
def chatbot_configs():
    """GET lists chatbot configurations; POST creates one.

    GET puts the shared application LLM first when it is enabled. POST stores
    the configuration in the JSON file and its API key in the credential store,
    and answers 201; the application LLM id is refused with 403.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    configs = _load_chatbot_configs()
    if request.method == "GET":
        shared = application_llm_settings()
        application_config = shared["config"] if shared["enabled"] else None
        return jsonify({
            "configs": ([application_config] if application_config else []) + [
                _chatbot_config_response(config)
                for config in configs
                if str(config.get("id")) != APPLICATION_LLM_ID
            ]
        }), 200

    payload = _request_json()
    if str(payload.get("id") or "").strip() == APPLICATION_LLM_ID:
        return _json_error(403, "Application-provided LLM is managed by the deployment administrator.")
    config = _validate_chatbot_config_payload(payload)
    if isinstance(config, tuple):
        return config
    configs.insert(0, config)
    _save_chatbot_configs(configs)
    save_llm_credential(
        str(config.get("id") or ""),
        str(payload.get("api_key") or payload.get("apiKey") or ""),
    )
    return jsonify({"config": _chatbot_config_response(config)}), 201


@app.route("/api/chatbot-configs/<config_id>", methods=["GET", "PUT", "DELETE", "OPTIONS"])
@require_auth
def chatbot_config(config_id: str):
    """GET, PUT or DELETE one chatbot configuration.

    PUT merges the payload and saves the key it carries; DELETE also deletes the
    stored key. The shared application LLM can only be read (403 otherwise).
    Unknown ids answer 404.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    if config_id == APPLICATION_LLM_ID:
        if request.method != "GET":
            return _json_error(403, "Application-provided LLM is managed by the deployment administrator.")
        shared = application_llm_settings()
        if not shared["enabled"] or shared["config"] is None:
            return _json_error(404, "chatbot config not found")
        return jsonify({"config": shared["config"]}), 200

    configs = _load_chatbot_configs()
    index = next(
        (idx for idx, config in enumerate(configs) if str(config.get("id")) == config_id),
        None,
    )
    if index is None:
        return _json_error(404, "chatbot config not found")

    if request.method == "GET":
        return jsonify({"config": _chatbot_config_response(configs[index])}), 200

    if request.method == "DELETE":
        deleted = configs.pop(index)
        _save_chatbot_configs(configs)
        delete_llm_credential(str(deleted.get("id") or config_id))
        return jsonify({"deleted_id": str(deleted.get("id") or config_id)}), 200

    payload = _request_json()
    config = _validate_chatbot_config_payload(payload, existing=configs[index])
    if isinstance(config, tuple):
        return config
    configs[index] = config
    _save_chatbot_configs(configs)
    save_llm_credential(
        str(config.get("id") or config_id),
        str(payload.get("api_key") or payload.get("apiKey") or ""),
    )
    return jsonify({"config": _chatbot_config_response(config)}), 200


@app.route("/api/graph/nodes/<node_id>", methods=["DELETE", "OPTIONS"])
@require_auth
def graph_node(node_id: str):
    """DELETE one node, then clear its secrets and its MinIO bucket.

    Answers with the graph response and the storage cleanup result; a failed
    graph delete is passed through unchanged.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    graph_response = _proxy(dispatch_graph_request, f"neo4j_delete_node/{node_id}", data=b"")
    if not graph_response.ok:
        return _response_from_upstream(graph_response)

    clear_node_secrets(node_id)

    storage_response = _proxy(
        dispatch_object_request,
        "minio_clear_bucket",
        method="DELETE",
        params={"bucket_id": node_id},
        data=b"",
    )
    status_code = graph_response.status_code
    return jsonify({
        "graph": _upstream_json(graph_response),
        "storage_cleanup": {
            "status": storage_response.status_code,
            "ok": storage_response.ok,
            "response": _upstream_json(storage_response),
        },
    }), status_code


@app.route("/api/graph/nodes/properties", methods=["POST", "OPTIONS"])
@require_auth
def graph_node_properties():
    """POST: update node properties in the graph (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_update_node")


@app.route("/api/graph/nodes/position", methods=["POST", "OPTIONS"])
@require_auth
def graph_node_position():
    """POST: update a node's canvas position (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_update_node_position")


@app.route("/api/graph/edges", methods=["POST", "DELETE", "OPTIONS"])
@require_auth
def graph_edges():
    """POST adds an edge; DELETE removes one (forwarded to Neo4j)."""
    if request.method == "POST":
        return _proxy_response(dispatch_graph_request, "neo4j_add_edge")
    return _proxy_response(dispatch_graph_request, "neo4j_delete_edge")


@app.route("/api/pipeline/graph", methods=["GET", "POST", "OPTIONS"])
@require_auth
def pipeline_graph():
    """GET reads the whole pipeline graph; POST replaces it (forwarded to Neo4j)."""
    if request.method == "POST":
        return _proxy_response(dispatch_graph_request, "neo4j_sync_graph")
    return _proxy_response(dispatch_graph_request, "neo4j_get_graph")


def _pipeline_runner_error_response(exc: PipelineRunnerError):
    # A 5xx error can carry the runner's address or its internal error text.
    """Answer a runner error: 4xx with the runner's message, 5xx with a fixed message."""
    if exc.status_code >= 500:
        unavailable = exc.status_code == 503
        return internal_error_response(
            exc,
            "The pipeline runner is unavailable." if unavailable else "The pipeline runner failed.",
            status_code=exc.status_code,
            code="runner_unavailable" if unavailable else "runner_error",
        )
    return _json_error(exc.status_code, str(exc), exc.details)


@app.route("/api/pipeline-runs/capabilities", methods=["GET", "OPTIONS"])
@require_auth
def pipeline_run_capabilities():
    """GET: what the pipeline runner can execute, as reported by the runner."""
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        return jsonify(runner_request("GET", "/v1/pipeline-runs/capabilities")), 200
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)


@app.route("/api/pipeline-runs/workload", methods=["GET", "OPTIONS"])
@require_auth
def pipeline_run_workload():
    """GET: the runner's current workload, as reported by the runner."""
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        return jsonify(runner_request("GET", "/v1/pipeline-runs/workload")), 200
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)


@app.route("/api/pipeline-runs", methods=["GET", "POST", "DELETE", "OPTIONS"])
@require_auth
def pipeline_runs():
    """GET lists runs, POST starts a run of the current graph, DELETE clears all runs.

    POST builds the executable bundle from the graph and sends it with the
    runtime secrets to the runner; it accepts ``cache`` (reuse or refresh),
    ``rerun_from`` (a node id) and ``idempotency_key`` and answers 202. Invalid
    input or bundle answers 400 or 422. DELETE also removes the workspace's run
    outputs from MinIO.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        if request.method == "DELETE":
            cleared = runner_request("DELETE", "/v1/pipeline-runs")
            try:
                cleared["removed_artifact_objects"] = remove_run_artifacts(current_workspace_id())
            except Exception as exc:  # noqa: BLE001 - runs are cleared; report leftover objects.
                cleared["artifact_cleanup_error"] = "Some run output objects could not be removed."
                cleared["request_id"] = log_exception(exc)
            return jsonify(cleared), 200
        if request.method == "GET":
            try:
                limit = min(max(int(request.args.get("limit") or 20), 1), 100)
            except (TypeError, ValueError):
                limit = 20
            return jsonify(
                runner_request("GET", "/v1/pipeline-runs", params={"limit": limit})
            ), 200

        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        graph = graph if isinstance(graph, dict) else {}
        if not list(graph.get("nodes") or []):
            return _json_error(422, "pipeline graph has no nodes")
        pipeline = graph.get("pipeline") if isinstance(graph.get("pipeline"), dict) else {}
        client_payload = _request_json()
        cache_mode = str(client_payload.get("cache") or "reuse").strip()
        if cache_mode not in {"reuse", "refresh"}:
            return _json_error(400, "cache must be 'reuse' or 'refresh'.")
        rerun_from = str(client_payload.get("rerun_from") or "").strip() or None
        node_ids = {str(node.get("id")) for node in graph.get("nodes") or [] if isinstance(node, dict)}
        if rerun_from and rerun_from not in node_ids:
            return _json_error(400, f"rerun_from names no step of this pipeline: {rerun_from}")
        # A step that declares a secret parameter does not run without its
        # value. A step imported from a bundle is in this state, since a
        # bundle never holds secret values.
        missing_secrets = missing_node_secrets(graph)
        if missing_secrets:
            steps = "; ".join(f"{item['label']} ({', '.join(item['names'])})" for item in missing_secrets)
            return _json_error(
                422,
                f"Enter the secret parameters of these steps before the run: {steps}. "
                "Select the step and enter the value in its parameters.",
                {"missing_secrets": missing_secrets},
            )
        executable = prepare_dagster_execution_bundle(graph)
        runner_payload = {
            "workspace_id": current_principal().workspace_id,
            "requested_by": current_principal().user_id,
            "snapshot": {
                "graph": graph,
                "pipeline_id": str(pipeline.get("uid") or "").strip() or None,
                "pipeline_version": str(pipeline.get("version") or "").strip() or None,
                "active_version_uid": str(
                    pipeline.get("active_version_uid") or ""
                ).strip()
                or None,
                "bundle_files": executable["files"],
                "bundle_manifest": executable["manifest"],
            },
            "idempotency_key": str(client_payload.get("idempotency_key") or "").strip()
            or None,
            "runtime_secrets": executable["runtime_secrets"],
            "execution_options": {
                "cache": cache_mode,
                **({"rerun_from": rerun_from} if rerun_from else {}),
            },
        }
        return jsonify(runner_request("POST", "/v1/pipeline-runs", payload=runner_payload)), 202
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)
    except DeploymentArtifactValidationError as exc:
        return _json_error(422, str(exc), exc.errors)
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 422)
    except ValueError as exc:
        return _json_error(422, str(exc))
    except Exception as exc:
        return internal_error_response(exc, "pipeline run submission failed", status_code=502, code="upstream_error")


@app.route("/api/pipeline-runs/<run_id>", methods=["GET", "DELETE", "OPTIONS"])
@require_auth
def pipeline_run(run_id: str):
    """GET reads one run from the runner; DELETE asks the runner to delete it."""
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        method = "DELETE" if request.method == "DELETE" else "GET"
        return jsonify(runner_request(method, f"/v1/pipeline-runs/{run_id}")), 200
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)


@app.route("/api/pipeline-runs/<run_id>/events", methods=["GET", "OPTIONS"])
@require_auth
def pipeline_run_events(run_id: str):
    """GET: the run's events after sequence number ``after`` (default 0)."""
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        try:
            after = max(int(request.args.get("after") or 0), 0)
        except (TypeError, ValueError):
            after = 0
        return jsonify(
            runner_request(
                "GET",
                f"/v1/pipeline-runs/{run_id}/events",
                params={"after": after},
            )
        ), 200
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)


@app.route("/api/pipeline-runs/<run_id>/bundle", methods=["GET", "OPTIONS"])
@require_auth
def pipeline_run_bundle(run_id: str):
    """GET: download the executable bundle that a run used, from the runner."""
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        body, content_type, disposition = runner_raw_request(
            "GET", f"/v1/pipeline-runs/{run_id}/bundle"
        )
        response = Response(body, status=200, content_type=content_type)
        if disposition:
            response.headers["Content-Disposition"] = disposition
        return response
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)


def _runner_output_path(run_id: str, output_path: str) -> str:
    return (
        f"/v1/pipeline-runs/{quote(run_id, safe='')}"
        f"/outputs/{quote(output_path, safe='/')}"
    )


def _run_output_entry(run_id: str, output_path: str) -> dict[str, Any] | None:
    """Return the run's own record of an output; only listed outputs are served."""
    run = runner_request("GET", f"/v1/pipeline-runs/{quote(run_id, safe='')}")
    outputs = ((run.get("result") or {}).get("outputs")) or []
    return next(
        (item for item in outputs if isinstance(item, dict) and item.get("path") == output_path),
        None,
    )


def _safe_attachment_name(entry: dict[str, Any], output_path: str) -> str:
    name = str(entry.get("filename") or output_path.rsplit("/", 1)[-1] or "output")
    return name.replace('"', "").replace("\\", "")


@app.route(
    "/api/pipeline-runs/<run_id>/outputs/<path:output_path>",
    methods=["GET", "OPTIONS"],
)
@require_auth
def pipeline_run_output(run_id: str, output_path: str):
    """GET: download or show one output of a run.

    Only outputs listed in the run record are served (404 otherwise). Outputs
    kept in MinIO are streamed from there; others come from the runner.
    ``disposition=inline`` adds a sandboxing Content-Security-Policy.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    disposition_mode = request.args.get("disposition", "attachment")
    if disposition_mode not in {"attachment", "inline"}:
        return _json_error(400, "disposition must be 'attachment' or 'inline'.")
    try:
        entry = _run_output_entry(run_id, output_path)
        if entry is None:
            return _json_error(404, "Pipeline output was not found.")
        reference = object_reference(entry, run_id, current_workspace_id())
        if reference is not None:
            chunks, size = stream_object(*reference)
            response = Response(
                stream_with_context(chunks),
                status=200,
                content_type=str(entry.get("content_type") or "application/octet-stream"),
            )
            response.headers["Content-Length"] = str(size)
            response.headers["Content-Disposition"] = (
                f'{disposition_mode}; filename="{_safe_attachment_name(entry, output_path)}"'
            )
        else:
            body, content_type, disposition = runner_raw_request(
                "GET",
                _runner_output_path(run_id, output_path),
                params={"disposition": disposition_mode},
            )
            response = Response(body, status=200, content_type=content_type)
            if disposition:
                response.headers["Content-Disposition"] = disposition
        if disposition_mode == "inline":
            # Previews render user-generated content; never let it run scripts.
            response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except RunArtifactReferenceError as exc:
        return _json_error(403, str(exc))
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)
    except S3Error as exc:
        return _json_error(502, "Run output storage is unavailable.", exc.code)


@app.route(
    "/api/pipeline-runs/<run_id>/preview/<path:output_path>",
    methods=["GET", "OPTIONS"],
)
@require_auth
def pipeline_run_output_preview(run_id: str, output_path: str):
    """GET: a window of one run output for preview, read from MinIO or the runner.

    ``offset`` and ``limit`` must be integers (400 otherwise); the window format
    is set by runs.run_output_preview.build_preview.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        offset = int(request.args.get("offset", 0))
        limit = int(request.args["limit"]) if request.args.get("limit") else None
    except ValueError:
        return _json_error(400, "offset and limit must be integers.")
    if offset < 0 or (limit is not None and limit < 1):
        return _json_error(400, "offset must be >= 0 and limit >= 1.")
    try:
        entry = _run_output_entry(run_id, output_path)
        if entry is None:
            return _json_error(404, "Pipeline output was not found.")
        reference = object_reference(entry, run_id, current_workspace_id())

        def read_from_runner(window_offset: int, length: int | None) -> tuple[bytes, int]:
            """Read ``length`` bytes from ``window_offset`` via the runner; return them and the full size."""
            params: dict[str, Any] = {"offset": window_offset}
            if length is not None:
                params["length"] = length
            body, headers = runner_raw_response(
                "GET", _runner_output_path(run_id, output_path), params=params
            )
            size = headers.get("X-InLumen-Output-Size")
            return body, int(size) if size and size.isdigit() else len(body)

        def read_from_storage(window_offset: int, length: int | None) -> tuple[bytes, int]:
            """Read ``length`` bytes from ``window_offset`` in MinIO; return them and the full size."""
            return read_window(*reference, window_offset, length)

        read = read_from_storage if reference is not None else read_from_runner
        return jsonify(build_preview(read, entry, offset=offset, limit=limit)), 200
    except RunArtifactReferenceError as exc:
        return _json_error(403, str(exc))
    except PipelineRunnerError as exc:
        return _pipeline_runner_error_response(exc)
    except S3Error as exc:
        return _json_error(502, "Run output storage is unavailable.", exc.code)


@app.route("/api/pipeline/updated-at", methods=["GET", "OPTIONS"])
@require_auth
def pipeline_updated_at():
    """GET: when the pipeline was last changed (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_get_pipeline_updated_at")


@app.route("/api/pipeline/file-check", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_file_check():
    """POST: the files of a graph that are not in the file storage (Neo4j API; reads only)."""
    return _proxy_response(dispatch_graph_request, "neo4j_check_graph_files")


@app.route("/api/pipeline/history/restore", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_history_restore():
    """POST: restore the graph from its edit history (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_restore_graph_history")


@app.route("/api/pipeline/overview", methods=["GET", "POST", "OPTIONS"])
@require_auth
def pipeline_overview():
    """GET reads the pipeline overview properties; POST updates them (Neo4j)."""
    if request.method == "GET":
        return _proxy_response(dispatch_graph_request, "neo4j_get_overview_properties")
    return _proxy_response(dispatch_graph_request, "neo4j_update_pipeline_overview")


@app.route("/api/pipeline/versions", methods=["GET", "POST", "DELETE", "OPTIONS"])
@require_auth
def pipeline_versions():
    """GET lists, POST saves and DELETE removes pipeline versions (Neo4j)."""
    if request.method == "GET":
        return _proxy_response(dispatch_graph_request, "neo4j_list_pipeline_versions")
    if request.method == "POST":
        return _proxy_response(dispatch_graph_request, "neo4j_save_pipeline_version")
    return _proxy_response(dispatch_graph_request, "neo4j_delete_pipeline_version")


@app.route("/api/pipeline/versions/main", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_version_main():
    """POST: save the main pipeline version (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_save_pipeline_main")


@app.route("/api/pipeline/versions/active", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_version_active():
    """POST: set the active pipeline version (Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_save_pipeline_active_version")


@app.route("/api/pipeline/versions/graph", methods=["GET", "OPTIONS"])
@require_auth
def pipeline_version_graph():
    """GET: the stored graph of one pipeline version (Neo4j; reads only)."""
    return _proxy_response(dispatch_graph_request, "neo4j_get_pipeline_version")


@app.route("/api/pipeline/versions/restore", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_version_restore():
    """POST: restore a saved pipeline version (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_restore_pipeline_version")


@app.route("/api/pipeline/versions/set-main", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_version_set_main():
    """POST: mark a saved version as the main version (Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_set_pipeline_version_as_main")


@app.route("/api/reusable-pipelines", methods=["GET", "POST", "DELETE", "OPTIONS"])
@require_auth
def reusable_pipelines():
    """GET, POST or DELETE reusable pipelines (forwarded to Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_reusable_pipelines")


@app.route("/api/reusable-pipelines/version", methods=["GET", "OPTIONS"])
@app.route("/api/reusable-pipelines/definition", methods=["GET", "OPTIONS"])
@require_auth
def reusable_pipeline_version():
    """GET: one reusable pipeline version or definition (Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_reusable_pipeline_version")


@app.route("/api/reusable-pipelines/attach", methods=["POST", "OPTIONS"])
@require_auth
def attach_reusable_pipeline_version():
    """POST: attach a reusable pipeline version to the graph (Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_attach_reusable_pipeline_version")


@app.route("/api/workspace/clear-all", methods=["POST", "OPTIONS"])
@require_auth
def workspace_clear_all():
    """POST: clear the whole workspace while holding the chat workspace lock.

    A ConversationError (409 by default, for example while a chat request is
    still pending) or an unavailable conversation store (503) raised while
    ``clear_guard`` is entered stops the reset before anything is cleared. A
    SQLAlchemyError from a later database step (agent state, conversations,
    generation history, node secrets, or the commit of the conversation delete
    when the guard exits) comes after other parts were cleared; the 503 answer
    then names the step that failed in ``details.failed_step`` and the parts
    already cleared in ``details.cleared`` (graph, files, runs, agent_state,
    generation_history, node_secrets). The order of the steps is not changed.
    See ``_clear_workspace_stores``.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    payload = _request_json()
    cleared: list[str] = []
    progress = {"step": "conversations"}
    try:
        chat_store = conversation_store()
        with chat_store.clear_guard(current_principal().workspace_id) as connection:
            response = _clear_workspace_stores(payload, chat_store, connection, cleared, progress)
            # Leaving the guard commits the conversation delete.
            progress["step"] = "conversations"
        return response
    except ConversationError as exc:
        return _json_error(exc.status, str(exc), {"cleared": cleared} if cleared else None)
    except SQLAlchemyError as exc:
        request_id = log_exception(exc, 503)
        if not cleared:
            return _json_error(
                503,
                "Conversation history is unavailable; the workspace reset was not started and nothing was cleared.",
                {"cleared": [], "request_id": request_id},
            )
        return _json_error(
            503,
            "The workspace reset stopped because the "
            + progress["step"].replace("_", " ")
            + " could not be cleared. These parts of the workspace were already cleared: "
            + ", ".join(cleared)
            + ". Run the reset again when the database is available.",
            {"cleared": cleared, "failed_step": progress["step"], "request_id": request_id},
        )


def _clear_workspace_stores(payload, chat_store, connection, cleared, progress):
    """Clear graph, files, runs, chat state, codegen history and node secrets.

    Appends the name of each part to ``cleared`` once it is cleared and sets
    ``progress["step"]`` before each database step, so that
    ``workspace_clear_all`` can say which step failed and what was cleared.

    Called by ``workspace_clear_all`` inside the conversation clear guard. A
    failed graph clear is returned as is and stops the reset. When file or run
    cleanup fails after the graph was cleared, the answer is 207 with
    ``status: partial``.
    """
    session_id = str(payload.get("session_id") or "").strip()
    graph_response = _proxy(
        dispatch_graph_request,
        "neo4j_clear_pipeline_workspace",
        method="POST",
        json_payload={},
    )
    if not graph_response.ok:
        return _response_from_upstream(graph_response)
    cleared.append("graph")

    graph_payload = _upstream_json(graph_response)
    storage_response = _proxy(
        dispatch_object_request,
        "minio_clear_workspace",
        method="DELETE",
        data=b"",
    )
    if storage_response.ok:
        cleared.append("files")
    storage_cleanup = [{
        "status": storage_response.status_code,
        "ok": storage_response.ok,
        "result": _upstream_json(storage_response),
    }]
    try:
        run_cleanup = runner_request("DELETE", "/v1/pipeline-runs")
        run_cleanup_ok = True
        cleared.append("runs")
    except PipelineRunnerError as exc:
        run_cleanup = {
            "ok": False,
            "status": exc.status_code,
            "error": str(exc),
        }
        if exc.status_code >= 500:
            # Same rule as _pipeline_runner_error_response: no runner text for 5xx.
            run_cleanup["error"] = "The pipeline runner could not clear its runs."
            run_cleanup["request_id"] = log_exception(exc, exc.status_code)
        run_cleanup_ok = False

    progress["step"] = "agent_state"
    chat_reset = clear_workspace_chat_states() > 0
    cleared.append("agent_state")
    progress["step"] = "conversations"
    # The conversation rows are deleted here but only committed when the
    # guard exits, so they are not added to ``cleared``.
    chat_reset = chat_store.clear_locked(connection, current_principal().workspace_id) > 0 or chat_reset
    if session_id:
        clear_state_from_disk(session_id)
        chat_reset = True
    progress["step"] = "generation_history"
    generation_cleanup = _clear_codegen_run_history()
    cleared.append("generation_history")
    progress["step"] = "node_secrets"
    secrets_cleared = clear_node_secrets()
    cleared.append("node_secrets")

    if isinstance(graph_payload, dict):
        graph_payload["storage_cleanup"] = storage_cleanup
        graph_payload["chat_reset"] = chat_reset
        graph_payload["generation_cleanup"] = generation_cleanup
        graph_payload["run_cleanup"] = run_cleanup
        graph_payload["secrets_cleared"] = secrets_cleared
        if not storage_response.ok or not run_cleanup_ok:
            graph_payload["status"] = "partial"
            graph_payload["error"] = (
                "The workspace graph was cleared, but one or more runtime stores "
                "could not be fully cleaned."
            )
            return jsonify(graph_payload), 207
        return jsonify(graph_payload), graph_response.status_code
    return jsonify({
        "graph": graph_payload,
        "storage_cleanup": storage_cleanup,
        "chat_reset": chat_reset,
        "generation_cleanup": generation_cleanup,
        "run_cleanup": run_cleanup,
        "secrets_cleared": secrets_cleared,
    }), graph_response.status_code


@app.route("/api/nodes/<node_id>/secrets", methods=["GET", "OPTIONS"])
@require_auth
def node_secrets(node_id: str):
    """GET: the names of the secret parameters configured for a node (never the values)."""
    if request.method == "OPTIONS":
        return _preflight_response()
    return jsonify({"configured": configured_node_secrets(node_id)}), 200


@app.route(
    "/api/nodes/<node_id>/secrets/<parameter_name>",
    methods=["PUT", "DELETE", "OPTIONS"],
)
@require_auth
def node_secret(node_id: str, parameter_name: str):
    """PUT sets one node secret from ``value``; DELETE removes it.

    Invalid parameter names or values answer 422.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        clean_name = normalize_parameter_name(parameter_name)
        if request.method == "DELETE":
            deleted = delete_node_secret(node_id, clean_name)
            return jsonify({"name": clean_name, "configured": False, "deleted": deleted}), 200
        value = _request_json().get("value")
        set_node_secret(node_id, clean_name, value)
        return jsonify({"name": clean_name, "configured": True}), 200
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 422)
    except ValueError as exc:
        return _json_error(422, str(exc))


@app.route("/api/provenance/report", methods=["GET", "OPTIONS"])
@require_auth
def provenance_report():
    """GET: the provenance events of the graph or of ``version_uid`` as a PDF download."""
    if request.method == "OPTIONS":
        return _preflight_response()

    version_uid = str(request.args.get("version_uid") or "").strip()
    params = {"version_uid": version_uid} if version_uid else {}
    graph_response = _proxy(
        dispatch_graph_request,
        "neo4j_get_provenance_events",
        method="GET",
        params=params,
        data=b"",
    )
    if not graph_response.ok:
        return _response_from_upstream(graph_response)

    payload = _upstream_json(graph_response)
    if not isinstance(payload, dict):
        payload = {"events": []}
    version = payload.get("version") if isinstance(payload.get("version"), dict) else {}
    pdf_bytes = build_provenance_pdf(payload)
    filename = provenance_report_filename(version.get("name"), version.get("uid"))
    response = Response(pdf_bytes, status=200, mimetype="application/pdf")
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/provenance/prov-o", methods=["GET", "OPTIONS"])
@require_auth
def provenance_prov_o():
    """GET: provenance as a PROV-O JSON-LD download.

    With ``run_id`` the document describes that run's lineage (read from the
    runner); otherwise the graph's provenance events, or those of ``version_uid``.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    run_id = str(request.args.get("run_id") or "").strip()
    if run_id:
        # Run lineage: which step used and generated which artifact.
        try:
            run = runner_request("GET", f"/v1/pipeline-runs/{quote(run_id, safe='')}")
        except PipelineRunnerError as exc:
            return _pipeline_runner_error_response(exc)
        response = Response(
            json.dumps(build_run_prov_o_jsonld(run), ensure_ascii=False, indent=2),
            status=200,
            mimetype="application/ld+json",
        )
        safe_run = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in run_id)
        response.headers["Content-Disposition"] = (
            f'attachment; filename="inlumen-run-lineage-{safe_run}.jsonld"'
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    version_uid = str(request.args.get("version_uid") or "").strip()
    params = {"version_uid": version_uid} if version_uid else {}
    graph_response = _proxy(
        dispatch_graph_request,
        "neo4j_get_provenance_events",
        method="GET",
        params=params,
        data=b"",
    )
    if not graph_response.ok:
        return _response_from_upstream(graph_response)

    payload = _upstream_json(graph_response)
    if not isinstance(payload, dict):
        payload = {"events": []}
    version = payload.get("version") if isinstance(payload.get("version"), dict) else {}
    document = build_prov_o_jsonld(payload)
    filename = provenance_prov_o_filename(version.get("name"), version.get("uid"))
    response = Response(
        json.dumps(document, ensure_ascii=False, indent=2),
        status=200,
        mimetype="application/ld+json",
    )
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/files", methods=["GET", "OPTIONS"])
@require_auth
def files_metadata():
    """GET: metadata of every file attached in the graph (Neo4j)."""
    return _proxy_response(dispatch_graph_request, "neo4j_get_all_files")


@app.route("/api/files/content", methods=["GET", "OPTIONS"])
@require_auth
def file_content():
    """GET: the bytes of one attached file, located through the graph and read from MinIO.

    Needs ``container_id`` and ``filename`` (400 otherwise).
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    container_id = str(request.args.get("container_id") or "").strip()
    filename = str(request.args.get("filename") or "").strip()
    if not container_id or not filename:
        return _json_error(400, "container_id and filename are required")
    resolved = _proxy(dispatch_graph_request, "neo4j_resolve_file", method="GET",
                      params={"container_id": container_id, "filename": filename}, data=b"")
    if not resolved.ok:
        return _response_from_upstream(resolved)
    location = _upstream_json(resolved)
    filename = location.get("object") or filename
    storage_response = _proxy(
        dispatch_object_request,
        "minio_read_file",
        method="GET",
        params={"bucket_id": container_id, "filename": filename, **({"bucket_name": location["bucket"]} if location.get("bucket") else {})},
        data=b"",
    )
    return _response_from_upstream(storage_response)


@app.route("/api/nodes/<node_id>/generate-script", methods=["POST", "OPTIONS"])
@require_auth
def node_generate_script(node_id: str):
    """POST: generate the script of one Task node with the codegen service.

    The code is stored and attached only when its validation passed; otherwise
    422 with the validation report. 404 for an unknown node and 422 for a node
    that is not a Task.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    payload = _request_json()
    try:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        graph = graph if isinstance(graph, dict) else {}
        context = _build_codegen_context(
            graph,
            node_id,
            include_samples=bool(payload.get("include_sample_data")),
        )
        if context is None:
            return _json_error(404, "node not found")
        target_type = normalize_step_type(
            (context.get("target_node") or {}).get("type")
        )
        if target_type != "task":
            return _json_error(
                422,
                "Generate Code only creates Task implementations. Sources and Destinations are configured when you build the bundle.",
            )

        codegen_payload = {
            "context": context,
            "llm_config": payload.get("llm_config"),
            "options": {
                "persist": False,
                "repair_attempts": _normalize_codegen_repair_attempts(),
                "include_sample_data": bool(payload.get("include_sample_data")),
                "user_instruction": str(payload.get("user_instruction") or ""),
            },
        }
        codegen_response = _post_codegen_request(codegen_payload)
        artifact = codegen_response.get("generated_artifact")
        if not isinstance(artifact, dict):
            return _json_error(502, "codegen response did not include generated_artifact")
        validation_report = (
            artifact.get("validation_report")
            if isinstance(artifact.get("validation_report"), dict)
            else {}
        )
        if _validation_status(validation_report) != "valid":
            LOGGER.warning(
                "Script of node %s from the codegen service at %s failed validation; nothing was persisted.",
                node_id, CODEGEN_SERVICE_URL,
            )
            return _json_error(
                422,
                "script generation failed validation; no artifact was persisted",
                {
                    "flow_id": node_id,
                    "generated_artifact": artifact,
                    "validation_report": validation_report,
                },
            )
        # Condition the graph write on the revision the code was generated from.
        g.graph_write_etag = request.headers.get("If-Match") or graph_response.headers.get("ETag")
        generated_artifact = _persist_codegen_artifact(node_id, artifact, graph)
        return jsonify(
            {
                "flow_id": node_id,
                "generated_artifact": generated_artifact,
                "files": generated_artifact.get("files", []),
                "validation_report": generated_artifact.get("validation_report", {}),
            }
        ), 200
    except Exception as exc:
        return _codegen_route_error(exc, "script generation failed")


@app.route("/api/pipeline/generate-scripts", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_generate_scripts():
    """POST: generate code for the pipeline's Tasks and wait for the result.

    Answers 409 when nothing needs generating or user code would be replaced
    without approval, and 422 when the result fails validation (nothing is
    attached then).
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    payload = _request_json()
    try:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        graph = graph if isinstance(graph, dict) else {}
        codegen_context = _build_pipeline_codegen_context(
            graph,
            include_samples=payload.get("include_sample_data", True) is not False,
        )
        if not codegen_context["graph"]["nodes"]:
            return _json_error(422, "pipeline graph has no nodes")

        codegen_payload, metadata = _build_pipeline_codegen_payload(graph, payload)
        conflict = _pipeline_codegen_conflict(metadata)
        if conflict:
            message, details = conflict
            return _json_error(409, message, details)
        codegen_response = _post_codegen_pipeline_request(codegen_payload)
        is_valid, response_payload = _finalize_pipeline_codegen_response(
            codegen_response,
            graph,
            persist_flow_ids=set(metadata.get("target_flow_ids") or []),
            reused_flow_ids=set(metadata.get("reusable_flow_ids") or []),
        )
        if not is_valid:
            return _json_error(
                422,
                "pipeline script generation failed validation; no artifacts were persisted",
                response_payload,
            )
        return jsonify(response_payload), 200
    except Exception as exc:
        return _codegen_route_error(exc, "pipeline script generation failed")


@app.route(
    "/api/pipeline/generation-preflight",
    methods=["POST", "OPTIONS"],
)
@require_auth
def pipeline_generation_preflight():
    """POST: the generation plan for the given scope; nothing is generated or stored."""
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        graph = graph if isinstance(graph, dict) else {}
        preflight = _pipeline_codegen_preflight(graph, _request_json())
        return jsonify(preflight), 200
    except Exception as exc:
        return _codegen_route_error(exc, "pipeline generation preflight failed")


@app.route("/api/pipeline/task-packages/<action>", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_task_packages(action):
    """POST ``validate`` checks an uploaded Task package ZIP; POST ``import`` attaches it.

    Import needs the graph revision from validation in If-Match and the
    validated ZIP ``digest`` (409 when either changed). Files are first written
    to MinIO under ``.packages/``; the graph then switches all Tasks in one
    revision-checked call. Invalid packages answer 422.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    if action not in {"validate", "import"}:
        return _json_error(404, "Unknown package operation")
    upload = request.files.get("file")
    if upload is None:
        return _json_error(400, "ZIP file is required")
    data = upload.stream.read(MAX_ARCHIVE + 1)
    try:
        mappings = json.loads(request.form.get("mappings") or "{}")
        graph_response = _proxy(dispatch_graph_request, "neo4j_get_graph", method="GET", data=b"")
        if not graph_response.ok:
            return _response_from_upstream(graph_response)
        revision = graph_response.headers.get("ETag")
        report, packages = inspect_packages(data, _upstream_json(graph_response), mappings)
        report["graph_revision"] = revision
        if action == "validate":
            return jsonify(report), 200
        if not revision or request.headers.get("If-Match") != revision:
            return _json_error(409, "Graph changed. Validate the packages again.")
        if request.form.get("digest") != report["digest"]:
            return _json_error(409, "ZIP changed. Validate the packages again.")
        if not report["valid"]:
            return jsonify(report), 422
        staged = []
        for item in report["packages"]:
            node_id = item["node_id"]
            refs = []
            for filename, body in packages[item["folder"]].items():
                package_key = hashlib.sha256(item['folder'].encode()).hexdigest()[:16]
                object_name = f".packages/{report['digest']}/{package_key}/{filename}"
                response = _proxy(dispatch_object_request, "minio_upload_file", method="POST", data=b"",
                    form={"bucket_id": node_id}, files={"file": (object_name, BytesIO(body), "application/octet-stream")})
                response.raise_for_status()
                refs.append({"filename": filename, "bucket": node_bucket_name(node_id),
                    "snapshot_bucket": node_bucket_name(node_id), "snapshot_object": object_name, "role": "code"})
            artifact = {"generator": "inlumen-attached-runtime", "status": "package_validated",
                "data_contract": item["data_contract"], "files": refs, "package_digest": report["digest"],
                "validation_report": {"status": "valid", "scope": "package", "warnings": item["warnings"]},
                "provenance": {"origin": "user_uploaded", "user_modified": True}}
            staged.append({"node_id": node_id, "files": refs, "artifact": artifact})
        # Staged blobs cannot affect active Tasks until this revision-checked transaction commits.
        response = _proxy(dispatch_graph_request, "neo4j_replace_task_packages", method="POST", data=b"", json_payload={"packages": staged})
        if response.status_code == 409:
            return _json_error(409, "Graph changed during import. Validate the packages again.")
        return _response_from_upstream(response)
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 422)
    except (ArtifactContractError, ValueError, UnicodeError) as exc:
        return _json_error(422, "Invalid Task package", str(exc))
    except Exception as exc:
        return internal_error_response(exc, "Package import failed; previous packages remain active", status_code=502, code="upstream_error")


@app.route("/api/pipeline/design-from-artifact", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_design_from_artifact():
    """Read a deployment artifact or a ZIP of code and return its design as Project JSON.

    Nothing is stored or executed: the canvas imports the returned document
    in the same way as a Project JSON file. A bundle and an Argo workflow are
    read without a model. For a ZIP of code the first answer only lists the
    files the model would read; the design is built when the request is sent
    again with ``consent=true`` and the ``llm_config`` to use.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    upload = request.files.get("file")
    if upload is None:
        return _json_error(400, "A bundle ZIP, an Argo Workflows file or a ZIP of code is required")
    data = upload.stream.read(MAX_ARTIFACT_BYTES + 1)
    filename = upload.filename or ""
    try:
        result = design_from_artifact(data, filename=filename)
        if not result.get("needs_model") or request.form.get("consent") != "true":
            return jsonify(result), 200
    except ArtifactError as exc:
        return _json_error(422, "This file cannot be turned into a design", str(exc))
    except Exception:
        return _json_error(500, "The design could not be built from this file")

    # The user agreed to send the listed files of a code ZIP to the model.
    from async_runtime import run_async
    from llm.llm_config import llm_config_from_payload, select_model_client

    llm_config = None
    try:
        raw_config = json.loads(request.form.get("llm_config") or "null")
        if not isinstance(raw_config, dict):
            return _json_error(400, "Choose a model in Settings before importing a ZIP of code")
        llm_config = llm_config_from_payload({"llm_config": raw_config})
        model_client = select_model_client(llm_config, parallel_tool_calls=False)
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return _json_error(400, "The model configuration is not valid", str(exc))
    try:
        return jsonify(run_async(design_from_code_zip(data, model=model_client, filename=filename))), 200
    except ArtifactError as exc:
        return _json_error(422, "This file cannot be turned into a design", str(exc))
    except Exception as exc:
        from inlumen.llm_requests import provider_error

        error = provider_error(exc, secrets=(getattr(llm_config, "api_key", ""),))
        if error is not None:
            return _json_error(error.status_code, str(error), {"code": error.code, "param": error.param})
        # Internal exception strings may contain provider responses or credentials.
        return _json_error(502, "The model did not return a design for this code")


@app.route("/api/pipeline/task-packages/download", methods=["GET"])
@require_auth
def download_task_packages():
    """GET: a ZIP of the portable code packages of every Task that has code attached.

    Files are read from MinIO; platform files and Dockerfiles are left out and
    an ``inlumen.task.json`` is written when missing. 422 when no Task has code
    or a package is invalid, 413 when the ZIP is larger than ``MAX_ARCHIVE``.
    """
    import zipfile
    try:
        response = _proxy(dispatch_graph_request, "neo4j_get_graph", method="GET", data=b"")
        if not response.ok:
            return _response_from_upstream(response)
        graph = _upstream_json(response)
        buffer = BytesIO()
        count = 0
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for node in graph.get("nodes", []):
                if normalize_step_type(node.get("data", {}).get("type")) != "task":
                    continue
                contents = {}
                for file in _node_file_entries(node, include_samples=False, include_runtime_artifacts=True):
                    if file.get("role") == "data":
                        continue
                    response = _proxy(dispatch_object_request, "minio_read_file", method="GET", data=b"", params={
                        "bucket_name": file.get("snapshot_bucket") or file["bucket"],
                        "filename": file.get("snapshot_object") or file["filename"]})
                    if response.status_code == 404:
                        raise ArtifactContractError(
                            f"Task {node.get('data', {}).get('label') or node['id']}: "
                            f"the stored file {file['filename']} was not found"
                        )
                    response.raise_for_status()
                    contents[file["filename"]] = response.content
                if not contents:
                    continue
                try:
                    platform_manifest = json.loads(contents.get("node-manifest.json", b"{}"))
                except ValueError as exc:
                    raise ArtifactContractError(
                        f"Task {node.get('data', {}).get('label') or node['id']}: "
                        f"node-manifest.json is not valid JSON ({exc})"
                    ) from exc
                if TASK_METADATA_FILENAME not in contents:
                    manifest = platform_manifest
                    contract = manifest.get("data_contract") or node.get("data", {}).get("generated_artifact", {}).get("data_contract") or {}
                    contents[TASK_METADATA_FILENAME] = json.dumps(public_manifest(contract), indent=2).encode()
                # Model dependencies are portable declarations, not graph identities.
                public = json.loads(contents[TASK_METADATA_FILENAME])
                if public.get("version") == 1 and not public.get("models") and platform_manifest.get("model_requirements"):
                    public["models"] = platform_manifest["model_requirements"]
                    contents[TASK_METADATA_FILENAME] = json.dumps(public, indent=2).encode()
                contents = {name: body for name, body in contents.items() if name not in PLATFORM_FILES and not name.lower().startswith('dockerfile')}
                validate_package(contents)
                for name, body in contents.items():
                    archive.writestr(f"{task_package_folder(node['id'], node.get('data', {}).get('label'))}/{name}", body)
                count += 1
        if not count:
            return _json_error(422, "No Task packages are attached")
        if len(buffer.getvalue()) > MAX_ARCHIVE:
            return _json_error(413, "Code ZIP exceeds 50 MB")
        return Response(buffer.getvalue(), mimetype="application/zip", headers={"Content-Disposition": 'attachment; filename="pipeline-code.zip"'})
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 422)
    except ValueError as exc:
        # ArtifactContractError and JSONDecodeError are ValueErrors; the text
        # names the Task and the file.
        return _json_error(422, "Could not export portable Task packages", str(exc))
    except Exception as exc:
        return internal_error_response(
            exc, "Could not export portable Task packages", status_code=422, code="task_package_export_failed",
        )


@app.route("/api/task-package-template", methods=["GET"])
@require_auth
def task_package_template():
    """GET: a ZIP with an example Task package, the authoring guide and the schema."""
    import zipfile
    from inlumen.contracts.task_package_contract import TASK_SCHEMA
    buffer = BytesIO()
    source = """import json, os
from pathlib import Path
inputs = json.loads(Path(os.environ['INLUMEN_INPUT_MANIFEST']).read_text())['inputs']
if len(inputs) != 1:
    raise ValueError('Expected one JSON file artifact')
data = json.loads(Path(inputs[0]['path']).read_text())
output = Path(os.environ['PIPELINE_OUTPUT_DIR']) / 'result.json'
output.write_text(json.dumps(data), encoding='utf-8')
"""
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Task/main.py", source)
        archive.writestr("Task/inlumen.task.json", json.dumps(EXAMPLE, indent=2))
        archive.writestr("README.txt", AUTHORING_GUIDE)
        archive.writestr("task-package.schema.json", json.dumps(TASK_SCHEMA, indent=2))
    return Response(buffer.getvalue(), mimetype="application/zip", headers={"Content-Disposition": 'attachment; filename="task-template.zip"'})


@app.route("/api/pipeline/external-runtime-prompt", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_external_runtime_prompt():
    """POST: the prompt for writing the Task code with an external AI tool.

    422 when the graph has no nodes. Nothing is stored.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    payload = _request_json()
    try:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        graph = graph if isinstance(graph, dict) else {}
        context = _build_pipeline_codegen_context(graph, include_samples=False)
        graph_nodes = context["graph"]["nodes"]
        if not graph_nodes:
            return _json_error(422, "pipeline graph has no nodes")
        high_level_prompt = str(
            payload.get("high_level_prompt")
            or payload.get("user_instruction")
            or ""
        ).strip()
        return jsonify(
            {
                "prompt": _build_external_ai_runtime_prompt(
                    graph,
                    high_level_prompt,
                ),
                "filename": "inlumen-external-ai-runtime-prompt.txt",
                "node_count": len(graph_nodes),
                "input_policy": "user_supplied",
            }
        ), 200
    except Exception as exc:
        return internal_error_response(exc, "external AI runtime prompt preparation failed", status_code=502, code="upstream_error")


@app.route(
    "/api/pipeline/generation-runs",
    methods=["GET", "POST", "DELETE", "OPTIONS"],
)
@require_auth
def pipeline_generation_runs():
    """GET lists codegen runs, POST starts one, DELETE clears the run history.

    POST starts a background run in the codegen service, keeps the graph,
    metadata, graph revision and context fingerprint in CODEGEN_RUN_STORE, and
    answers 202. Same 409 and 422 rules as ``pipeline_generate_scripts``.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    if request.method == "GET":
        try:
            limit = min(max(int(request.args.get("limit") or 20), 1), 100)
        except (TypeError, ValueError):
            limit = 20
        return jsonify(
            {
                "runs": [
                    _codegen_run_summary(record)
                    for record in CODEGEN_RUN_STORE.list(limit=limit)
                ]
            }
        ), 200
    if request.method == "DELETE":
        return jsonify(_clear_codegen_run_history()), 200
    payload = _request_json()
    try:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            data=b"",
        )
        graph_response.raise_for_status()
        graph = _upstream_json(graph_response)
        graph = graph if isinstance(graph, dict) else {}
        codegen_payload, metadata = _build_pipeline_codegen_payload(graph, payload)
        conflict = _pipeline_codegen_conflict(metadata)
        if conflict:
            message, details = conflict
            return _json_error(409, message, details)
        if not codegen_payload["context"]["graph"]["nodes"]:
            return _json_error(422, "pipeline graph has no nodes")

        codegen_run = _post_codegen_pipeline_run_request(codegen_payload)
        run_id = str(codegen_run.get("run_id") or "").strip()
        if not run_id:
            return _json_error(502, "codegen service did not return a run_id")
        now = _utc_now_iso()
        CODEGEN_RUN_STORE.put({
            "run_id": run_id,
            "status": str(codegen_run.get("status") or "queued"),
            "graph": graph,
            "metadata": metadata,
            "graph_revision": graph_response.headers.get("ETag"),
            "context_fingerprint": _codegen_context_fingerprint(
                codegen_payload["context"]
            ),
            "remote_job": _codegen_job_snapshot(codegen_run),
            "persisted": False,
            "created_at": now,
            "updated_at": now,
        })
        return jsonify(
            {
                **codegen_run,
                **_codegen_run_response_metadata({"metadata": metadata}),
                "persistence": {"status": "pending"},
            }
        ), 202
    except Exception as exc:
        return _codegen_route_error(exc, "pipeline script generation failed")


@app.route("/api/pipeline/generation-runs/<run_id>/resume", methods=["POST", "OPTIONS"])
@require_auth
def pipeline_generation_run_resume(run_id: str):
    """POST: resume a stored codegen run as a new run, with an optional repair request.

    404 when the gateway has no record of the run. The new run is stored with
    ``resumed_from_run_id`` and answers 202.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    payload = _request_json()
    try:
        local_run = CODEGEN_RUN_STORE.get(run_id)
        if local_run is None:
            return _json_error(
                404,
                "pipeline generation run cannot be resumed; backend run metadata is unavailable",
            )
        existing_options = (
            local_run.get("metadata", {}).get("options", {})
            if isinstance(local_run.get("metadata"), dict)
            else {}
        )
        original_instruction = str(
            existing_options.get("user_instruction")
            if isinstance(existing_options, dict)
            else ""
        ).strip()
        repair_instruction = str(payload.get("user_instruction") or "").strip()
        combined_instruction = original_instruction
        if repair_instruction:
            combined_instruction += (
                "\n\nREPAIR REQUEST:\n"
                + repair_instruction
            )
        resume_payload = {
            "llm_config": payload.get("llm_config"),
            "flow_id": str(payload.get("flow_id") or "").strip() or None,
            "repair_attempts": _normalize_codegen_repair_attempts(payload.get("repair_attempts")),
            "user_instruction": combined_instruction,
        }
        codegen_run = _post_codegen_pipeline_run_resume_request(
            run_id,
            resume_payload,
        )
        new_run_id = str(codegen_run.get("run_id") or "").strip()
        if not new_run_id:
            return _json_error(502, "codegen service did not return a resumed run_id")

        metadata = dict(local_run.get("metadata") or {})
        options = dict(metadata.get("options") or {})
        options["repair_attempts"] = resume_payload["repair_attempts"]
        metadata["options"] = options
        metadata["generation_mode"] = "repair"
        now = _utc_now_iso()
        CODEGEN_RUN_STORE.put({
            "run_id": new_run_id,
            "status": str(codegen_run.get("status") or "queued"),
            "graph": local_run["graph"],
            "metadata": metadata,
            "graph_revision": local_run.get("graph_revision"),
            "context_fingerprint": local_run.get("context_fingerprint", ""),
            "remote_job": _codegen_job_snapshot(codegen_run),
            "persisted": False,
            "resumed_from_run_id": run_id,
            "created_at": now,
            "updated_at": now,
        })
        return jsonify(
            {
                **codegen_run,
                **_codegen_run_response_metadata({"metadata": metadata}),
                "persistence": {"status": "pending"},
            }
        ), 202
    except Exception as exc:
        return _codegen_route_error(exc, "pipeline generation run resume failed")


@app.route(
    "/api/pipeline/generation-runs/<run_id>",
    methods=["GET", "DELETE", "OPTIONS"],
)
@require_auth
def pipeline_generation_run(run_id: str):
    """GET polls a codegen run; DELETE cancels it.

    When a polled run has finished, its result is attached once: the result is
    dropped when the graph revision or codegen context changed since the run
    started, and the outcome is kept in CODEGEN_RUN_STORE so later polls return
    it without writing again.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    try:
        if request.method == "DELETE":
            codegen_run = _cancel_codegen_pipeline_run_request(run_id)
            local_run = CODEGEN_RUN_STORE.get(run_id)
            if local_run is not None:
                local_run["status"] = "cancelled"
                local_run["updated_at"] = _utc_now_iso()
                local_run["cancelled"] = True
                local_run["remote_job"] = _codegen_job_snapshot(codegen_run)
                CODEGEN_RUN_STORE.put(local_run)
            return jsonify(
                {
                    **codegen_run,
                    **_codegen_run_response_metadata(local_run),
                    "persistence": {"status": "cancelled"},
                }
            ), 200

        codegen_run = _get_codegen_pipeline_run_request(run_id)
        local_run = CODEGEN_RUN_STORE.get(run_id)
        if local_run is not None:
            local_run["status"] = str(codegen_run.get("status") or "running")
            local_run["updated_at"] = _utc_now_iso()
            local_run["remote_job"] = _codegen_job_snapshot(codegen_run)
            CODEGEN_RUN_STORE.put(local_run)
        response_payload = {
            **codegen_run,
            **_codegen_run_response_metadata(local_run),
            "persistence": {"status": "pending"},
        }
        status = str(codegen_run.get("status") or "").strip().lower()
        result = (
            codegen_run.get("result")
            if isinstance(codegen_run.get("result"), dict)
            else None
        )
        if status == "cancelled":
            response_payload["persistence"] = {"status": "cancelled"}
            return jsonify(response_payload), 200
        if result is None or status not in {"valid", "invalid", "failed"}:
            return jsonify(response_payload), 200

        if local_run is None:
            response_payload["persistence"] = {
                "status": "not_available",
                "warning": "Backend run metadata is no longer available; artifacts were not persisted.",
            }
            return jsonify(response_payload), 200

        # An earlier poll already finalized this run: return its stored outcome.
        if local_run.get("persisted_response"):
            persistence_status = (
                "persisted" if local_run.get("persisted") else "not_persisted"
            )
            response_payload["persistence"] = {
                "status": persistence_status,
                "result": local_run["persisted_response"],
            }
            if persistence_status == "not_persisted":
                response_payload["persistence"][
                    "reason"
                ] = local_run.get("finalization_error") or (
                    "pipeline script generation failed validation"
                )
            return jsonify(response_payload), 200

        if status == "valid":
            include_samples = (
                local_run.get("metadata", {})
                .get("options", {})
                .get("include_sample_data", True)
                is not False
            )
            current_graph_response = _proxy(
                dispatch_graph_request,
                "neo4j_get_graph",
                method="GET",
                data=b"",
            )
            current_graph_response.raise_for_status()
            # Graph writes below are conditioned on the revision the run started from.
            g.graph_write_etag = local_run.get("graph_revision") or current_graph_response.headers.get("ETag")
            current_graph = _upstream_json(current_graph_response)
            current_graph = current_graph if isinstance(current_graph, dict) else {}
            current_context = _build_pipeline_codegen_context(
                current_graph,
                include_samples=include_samples,
            )
            expected_fingerprint = str(local_run.get("context_fingerprint") or "")
            # Attach only when the graph and its codegen context are unchanged.
            if (
                (local_run.get("graph_revision") and local_run["graph_revision"] != current_graph_response.headers.get("ETag"))
                or (expected_fingerprint and _codegen_context_fingerprint(current_context) != expected_fingerprint)
            ):
                reason = (
                    "The pipeline changed while code generation was running. "
                    "Generated artifacts were not attached; start a new run for "
                    "the current graph."
                )
                local_run["persisted"] = False
                local_run["finalization_error"] = reason
                local_run["persisted_response"] = {
                    "status": "not_persisted",
                    "reason": reason,
                }
                local_run["updated_at"] = _utc_now_iso()
                CODEGEN_RUN_STORE.put(local_run)
                response_payload["persistence"] = {
                    "status": "not_persisted",
                    "reason": reason,
                    "result": local_run["persisted_response"],
                }
                return jsonify(response_payload), 200

        is_valid, finalized = _finalize_pipeline_codegen_response(
            result,
            local_run["graph"],
            persist_flow_ids=(
                set(local_run.get("metadata", {}).get("target_flow_ids") or [])
                if local_run.get("metadata", {}).get("target_flow_ids") is not None
                else None
            ),
            reused_flow_ids=set(
                local_run.get("metadata", {}).get("reusable_flow_ids") or []
            ),
        )
        local_run["updated_at"] = _utc_now_iso()
        if is_valid:
            local_run["persisted"] = True
            local_run["persisted_response"] = finalized
            response_payload["persistence"] = {
                "status": "persisted",
                "result": finalized,
            }
        else:
            local_run["persisted"] = False
            local_run["persisted_response"] = finalized
            response_payload["persistence"] = {
                "status": "not_persisted",
                "reason": "pipeline script generation failed validation",
                "result": finalized,
            }
        CODEGEN_RUN_STORE.put(local_run)
        return jsonify(response_payload), 200
    except Exception as exc:
        return _codegen_route_error(exc, "pipeline generation run lookup failed")


def _file_mutation_precondition():
    """Reject an already-stale file action before touching object storage."""
    expected = request.headers.get("If-Match")
    if not expected:
        return None
    graph_response = _proxy(dispatch_graph_request, "neo4j_get_graph", method="GET", params={}, data=b"")
    if not graph_response.ok:
        return _response_from_upstream(graph_response)
    if graph_response.headers.get("ETag") != expected:
        return jsonify({"code": "graph_conflict", "error": "The saved graph has changed."}), 409
    g.file_mutation_graph = _upstream_json(graph_response)
    return None


def _file_owner_node_type(node_id: str) -> tuple[str, Any | None]:
    """Resolve the live graph type before accepting a node file mutation."""
    graph = getattr(g, "file_mutation_graph", None)
    if graph is None:
        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_get_graph",
            method="GET",
            params={},
            data=b"",
        )
        if not graph_response.ok:
            return "", graph_response
        graph = _upstream_json(graph_response)
    nodes = graph.get("nodes") if isinstance(graph, dict) else []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        if _node_flow_id(node) == node_id:
            return normalize_step_type(_node_data(node).get("type")), None
    return "", None


@app.route("/api/nodes/<node_id>/files", methods=["POST", "DELETE", "OPTIONS"])
@require_auth
def node_files(node_id: str):
    """POST uploads a file to a node; DELETE removes one (``filename``).

    Code files go only to Task nodes and data files only to Source nodes (422
    otherwise); uploaded input files are checked before storing. Each change is
    written to MinIO and then to the graph, and a change to code marks the
    node's generated artifact as user-modified. An If-Match header that no
    longer matches the graph answers 409.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    precondition_error = _file_mutation_precondition()
    if precondition_error is not None:
        return precondition_error

    if request.method == "POST":
        uploaded = request.files.get("file")
        if uploaded is None:
            return _json_error(400, "file is required")
        file_role = str(request.form.get("role") or "").strip().lower()
        if file_role not in {"code", "data"}:
            file_role = ""
        uploaded_filename = str(uploaded.filename or "").strip()
        python_source: str | None = None
        node_type, graph_error = _file_owner_node_type(node_id)
        if graph_error is not None:
            return _response_from_upstream(graph_error)
        if not node_type:
            return _json_error(404, f"node {node_id!r} was not found in the current graph")
        if file_role == "code":
            if node_type != "task":
                return _json_error(
                    422,
                    "code can only be uploaded to Task nodes",
                    "Sources and Destinations are connector adapters generated during Build Bundle.",
                )
            safe_name = Path(uploaded_filename).name
            lower_name = safe_name.lower()
            if not safe_name or safe_name != uploaded_filename or "/" in uploaded_filename or "\\" in uploaded_filename:
                return _json_error(422, "code files must use a plain filename")
            if lower_name == "main.py" and safe_name != "main.py":
                return _json_error(422, "the Python entrypoint must be named exactly main.py")
            if lower_name in {"node-manifest.json", "validation-report.json"} or lower_name.startswith("dockerfile."):
                return _json_error(
                    422,
                    "generated runtime files cannot be uploaded manually",
                )
            if lower_name == TASK_METADATA_FILENAME:
                if safe_name != TASK_METADATA_FILENAME:
                    return _json_error(422, "Task metadata must be named exactly inlumen.task.json")
                try:
                    parse_task_metadata(uploaded.stream.read())
                except ArtifactContractError as exc:
                    return _json_error(422, "Invalid uploaded artifact declaration", str(exc))
                finally:
                    uploaded.stream.seek(0)
            if lower_name == "main.py":
                python_source = uploaded.stream.read().decode("utf-8", errors="replace")
                uploaded.stream.seek(0)
        if file_role == "data" and node_type != "source":
            return _json_error(
                422,
                "input files can only be uploaded to Source nodes",
                "Tasks receive artifacts from Sources or upstream Tasks; Destinations receive pipeline outputs.",
            )
        # Input files: check content type and size before storing.
        if (
            uploaded_filename
            and file_role != "code"
            and not _is_codegen_runtime_file(uploaded_filename)
        ):
            try:
                probe, size_bytes = read_attachment_probe(uploaded.stream)
            except LIBRARY_VALUE_ERRORS as exc:
                return library_error_response(exc, 422)
            except (OSError, ValueError) as exc:
                return _json_error(
                    422,
                    "input file could not be inspected",
                    str(exc),
                )
            input_errors = attachment_input_errors(
                uploaded_filename,
                probe,
                size_bytes=size_bytes,
            )
            if input_errors:
                return _json_error(
                    422,
                    "invalid input attachment",
                    input_errors,
                )
            uploaded.stream.seek(0)
        storage_response = _proxy(
            dispatch_object_request,
            "minio_upload_file",
            method="POST",
            params={},
            data=b"",
            form={"bucket_id": node_id},
            files={
                "file": (
                    uploaded.filename,
                    uploaded.stream,
                    uploaded.mimetype or "application/octet-stream",
                )
            },
        )
        if not storage_response.ok:
            return _response_from_upstream(storage_response)

        graph_response = _proxy(
            dispatch_graph_request,
            "neo4j_add_file",
            method="POST",
            params={},
            data=b"",
            json_payload={
                "properties": {
                    "flow_id": node_id,
                    "filename": uploaded.filename,
                    **({"role": file_role} if file_role else {}),
                }
            },
        )
        if not graph_response.ok:
            return _response_from_upstream(graph_response)

        generated_artifact = None
        if file_role == "code" or _is_codegen_runtime_file(uploaded_filename):
            generated_artifact = _mark_codegen_artifact_user_modified(
                node_id,
                python_source=python_source,
            )

        return jsonify({
            "file_reference": {"filename": uploaded.filename, "bucket": node_bucket_name(node_id), **({"role": file_role} if file_role else {})},
            "file": _upstream_json(storage_response),
            "graph": _upstream_json(graph_response),
            **(
                {"generated_artifact": generated_artifact}
                if generated_artifact is not None
                else {}
            ),
        }), 200

    # DELETE: remove the file from MinIO, then its reference from the graph.
    filename = _filename_from_request()
    if not filename:
        return _json_error(400, "filename is required")
    storage_response = _proxy(
        dispatch_object_request,
        "minio_remove_file",
        method="DELETE",
        params={},
        data=b"",
        form={"bucket_id": node_id, "filename": filename},
    )
    if not storage_response.ok:
        return _response_from_upstream(storage_response)

    graph_response = _proxy(
        dispatch_graph_request,
        "neo4j_delete_file",
        method="DELETE",
        params={},
        data=b"",
        json_payload={
            "properties": {
                "flow_id": node_id,
                "filename": filename,
            }
        },
    )
    if not graph_response.ok:
        return _response_from_upstream(graph_response)

    generated_artifact = None
    if _is_codegen_runtime_file(filename):
        generated_artifact = _mark_codegen_artifact_user_modified(
            node_id,
            python_source="" if filename.lower() == "main.py" else None,
        )

    return jsonify({
        "file": _upstream_json(storage_response),
        "graph": _upstream_json(graph_response),
        **(
            {"generated_artifact": generated_artifact}
            if generated_artifact is not None
            else {}
        ),
    }), 200


@app.route("/api/nodes/<node_id>/files/text", methods=["PUT", "OPTIONS"])
@require_auth
def node_text_file(node_id: str):
    """PUT: write the text content of one node file to MinIO and record it in the graph.

    Task runtime files only on Task nodes (422); ``inlumen.task.json`` is
    validated. Also marks generated code as user-modified and records a
    provenance event. An If-Match header that no longer matches the graph
    answers 409.
    """
    if request.method == "OPTIONS":
        return _preflight_response()
    precondition_error = _file_mutation_precondition()
    if precondition_error is not None:
        return precondition_error
    data = _request_json()
    filename = str(data.get("filename") or "").strip()
    content = data.get("content")
    container_id = str(data.get("container_id") or node_id).strip()
    if container_id != node_id:
        return _json_error(400, "container_id must be the node ID, not a bucket name")
    node_type, graph_error = _file_owner_node_type(node_id)
    if graph_error is not None:
        return _response_from_upstream(graph_error)
    if not node_type:
        return _json_error(404, "Node was not found in the current graph")
    if not filename:
        return _json_error(400, "filename is required")
    if not isinstance(content, str):
        return _json_error(400, "content must be a string")
    if filename.lower() in USER_TASK_RUNTIME_FILENAMES:
        if node_type != "task":
            return _json_error(
                422,
                "Task runtime files can only be edited on Task nodes",
                "Sources and Destinations are managed connector adapters.",
            )
    if filename.lower() == TASK_METADATA_FILENAME:
        if filename != TASK_METADATA_FILENAME:
            return _json_error(422, "Task metadata must be named exactly inlumen.task.json")
        try:
            parse_task_metadata(content)
        except ArtifactContractError as exc:
            return _json_error(422, "Invalid uploaded artifact declaration", str(exc))
    storage_response = _proxy(
        dispatch_object_request,
        "minio_update_text_file",
        method="PUT",
        params={},
        data=b"",
        json_payload={
            "bucket_id": container_id,
            "filename": filename,
            "content": content,
        },
    )
    generated_artifact = None
    if storage_response.ok:
        file_update = _proxy(dispatch_graph_request, "neo4j_add_file", method="POST", data=b"",
            json_payload={"properties": {"flow_id": node_id, "filename": filename}})
        if not file_update.ok:
            return _response_from_upstream(file_update)

        if _is_codegen_runtime_file(filename):
            generated_artifact = _mark_codegen_artifact_user_modified(
                node_id,
                python_source=content if filename.lower() == "main.py" else None,
            )
        _proxy(
            dispatch_graph_request,
            "neo4j_record_provenance_event",
            method="POST",
            json_payload={
                "actor": "manual",
                "action": "file_updated",
                "summary": f"Updated text file '{filename}' for step {node_id}.",
                "details": {
                    "flow_id": node_id,
                    "filename": filename,
                    "container_id": container_id,
                },
            },
        )
    if not storage_response.ok:
        return _response_from_upstream(storage_response)
    return jsonify({
        "file_reference": {"filename": filename, "bucket": node_bucket_name(node_id)},
        "file": _upstream_json(storage_response),
        **(
            {"generated_artifact": generated_artifact}
            if generated_artifact is not None
            else {}
        ),
    }), storage_response.status_code


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=INLUMEN_API_PORT)
