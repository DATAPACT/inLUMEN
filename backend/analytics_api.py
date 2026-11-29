"""Agentic chat and deployment-artifact routes used by the inLUMEN UI.

inlumen_api imports the view functions and ``prepare_dagster_execution_bundle``
and registers them on the gateway app; the Flask ``app`` built here (with the
chat blueprint) serves the same routes in tests. All routes need
``auth.auth_middleware.require_auth`` and act on the caller's workspace.

The pipeline graph comes from the request or, through graph.graph_client, from
the graph app in-process. Dockerfiles and runtime packages come from
export.deployment_agents, bundles from export.deployment_artifacts. Bundle
validation goes over HTTP to the codegen service at
``INLUMEN_CODEGEN_SERVICE_URL``. Chat turns are recorded in
chat.conversations and run by pipeline_agent.service.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from flask import Flask, jsonify, has_request_context, make_response, request

from async_runtime import run_async
from flask_setup import mask_credentials
from auth.auth_middleware import current_workspace_id, current_principal, require_auth
from chat.conversations import ConversationError, chat_scope, conversation_store, registry_turn_id
from chat.chat_routes import create_chat_blueprint
from sqlalchemy.exc import SQLAlchemyError
from chat.chat_state import clear_state_from_disk
from export.deployment_artifacts import (
    DeploymentArtifactValidationError,
    build_argo_workflow_yaml,
    build_dagster_project_files,
    build_deployment_bundle_files,
)
from export.deployment_agents import (
    generate_argo_yaml_from_graph,
    generate_dockerfiles_with_agent,
)
from graph.graph_client import (
    fetch_pipeline_graph,
    fetch_pipeline_versions,
)
from llm.llm_config import llm_config_from_payload, log_llm_selection
from auth.node_secrets import runtime_secret_environment
from inlumen.design.context import _clean_client_graph
from pipeline_agent.cancellation import (
    request_pipeline_turn_cancel,
    run_cancellable_pipeline_turn,
)
from pipeline_agent.service import PipelineEditorTurnCancelled, run_pipeline_editor_turn
from workspaces.workspace_storage import node_bucket_name
from workspaces.workspace_store import WORKSPACE_HEADER

app = Flask(__name__)
LOGGER = logging.getLogger(__name__)

app.register_blueprint(create_chat_blueprint())
from flask_setup import configure_logging, install_cors, install_error_handlers, install_request_observability, internal_error_response, LIBRARY_VALUE_ERRORS, library_error_response, UpstreamRejected, upstream_detail
install_request_observability(app)

CODEGEN_SERVICE_URL = os.getenv(
    "INLUMEN_CODEGEN_SERVICE_URL",
    "http://127.0.0.1:8010",
).rstrip("/")
DEPLOYMENT_VALIDATION_TIMEOUT_SECONDS = int(
    os.getenv("INLUMEN_CODEGEN_DEPLOYMENT_TIMEOUT_SECONDS", "1800")
)


configure_logging()
install_cors(app)
install_error_handlers(app)


def _preflight_response():
    return make_response("", 200)


def _post_deployment_validation_request(
    *,
    files: list[dict],
    targets: dict,
    options: dict,
    runtime_secrets: dict[str, str] | None = None,
) -> dict:
    """POST a bundle to the codegen service's deployment validation and return its report.

    Sends the caller's workspace header and INLUMEN_CODEGEN_SERVICE_API_KEY as
    Bearer token. A codegen 4xx that flask_setup passes on raises
    UpstreamRejected; any other HTTP error, a connection error or a non-object
    answer raises RuntimeError. Timeout: DEPLOYMENT_VALIDATION_TIMEOUT_SECONDS.
    """
    mode = str(options.get("mode") or "").strip().lower()
    payload = {
        "files": files,
        "targets": targets,
        "mode": mode or "validate",
        "materialize": bool(options.get("materialize", targets.get("dagster"))),
        "reinstall": bool(options.get("reinstall", False)),
        "skip_install": bool(options.get("skip_install", False)),
        "validate_argo": bool(options.get("validate_argo", targets.get("argo"))),
        "validate_dagster": bool(options.get("validate_dagster", targets.get("dagster"))),
        "argo_lint": bool(options.get("argo_lint", False)),
        "argo_dry_run": bool(options.get("argo_dry_run", False)),
        "timeout_seconds": int(
            options.get("timeout_seconds")
            or DEPLOYMENT_VALIDATION_TIMEOUT_SECONDS
        ),
        "runtime_secrets": runtime_secrets or {},
    }
    encoded = json.dumps(payload).encode("utf-8")
    service_api_key = os.getenv("INLUMEN_CODEGEN_SERVICE_API_KEY", "").strip()
    headers = {"Content-Type": "application/json"}
    headers[WORKSPACE_HEADER] = current_workspace_id()
    if service_api_key:
        headers["Authorization"] = f"Bearer {service_api_key}"
    http_request = Request(
        f"{CODEGEN_SERVICE_URL}/v1/validate/deployment-bundle",
        data=encoded,
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(http_request, timeout=DEPLOYMENT_VALIDATION_TIMEOUT_SECONDS) as response:
            response_payload = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        if UpstreamRejected.passes_on(exc.code):
            raise UpstreamRejected(
                exc.code, f"Codegen deployment validation rejected the request: {upstream_detail(detail)}"
            ) from exc
        raise RuntimeError(
            f"Codegen deployment validation rejected request: {exc.code} {detail}"
        ) from exc
    except URLError as exc:
        raise RuntimeError(
            f"Codegen service unavailable at {CODEGEN_SERVICE_URL}: {exc}"
        ) from exc

    parsed = json.loads(response_payload)
    if not isinstance(parsed, dict):
        raise RuntimeError("Codegen deployment validation returned an invalid response")
    return parsed


def _dockerfile_inputs(files: list[dict]) -> tuple[list[str], list[str], list[str]]:
    filenames = [file["filename"] for file in files]
    buckets = [file["bucket"] for file in files]
    ids = []
    for file, bucket in zip(files, buckets):
        match = re.search(r"files-step-id-(\d+)", bucket)
        step_id = str(file.get("step_id") or "").strip()
        if match:
            ids.append(match.group(1))
        elif step_id:
            ids.append(step_id)
        else:
            raise ValueError(f"Could not extract step id from bucket '{bucket}'.")
    return filenames, buckets, ids


def _file_refs_from_version_graph(graph: dict) -> list[dict]:
    """Return one {step_id, filename, bucket[, snapshot_*]} entry per distinct node file.

    Files come from each node's ``file_buckets`` (or ``files``) list; a plain
    string entry uses the node's default bucket.
    """
    if not isinstance(graph, dict):
        return []

    refs: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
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
            filename = ""
            bucket = default_bucket
            snapshot_bucket = ""
            snapshot_object = ""
            if isinstance(item, str):
                filename = item.strip()
            elif isinstance(item, dict):
                filename = str(item.get("filename") or item.get("name") or "").strip()
                bucket = str(item.get("bucket") or default_bucket).strip().lower()
                snapshot_bucket = str(item.get("snapshot_bucket") or "").strip().lower()
                snapshot_object = str(item.get("snapshot_object") or "").strip()
            if not filename:
                continue
            key = (step_id, filename, bucket, snapshot_object)
            if key in seen:
                continue
            seen.add(key)
            ref = {
                "step_id": step_id,
                "filename": filename,
                "bucket": bucket,
            }
            if snapshot_bucket and snapshot_object:
                ref["snapshot_bucket"] = snapshot_bucket
                ref["snapshot_object"] = snapshot_object
            refs.append(ref)
    return refs


def _request_authorization_header() -> str | None:
    if not has_request_context():
        return None
    auth_header = request.headers.get("Authorization", "")
    return auth_header if auth_header else None


def _pipeline_graph_from_payload_or_backend(data: dict) -> dict:
    payload_graph = data.get("pipeline_graph")
    if isinstance(payload_graph, dict):
        return payload_graph
    return run_async(
        fetch_pipeline_graph(
            authorization=_request_authorization_header(),
        )
    )


_RUN_BUNDLE_PREPARATION = threading.BoundedSemaphore(1)


def prepare_dagster_execution_bundle(pipeline_graph: dict) -> dict:
    """Freeze the reviewed runtime packages and inputs for an actual Dagster run.

    Returns {"files", "manifest", "runtime_secrets"} for a Dagster-only bundle.
    Every step must have an attached runtime package. Called by inlumen_api
    when it starts a pipeline run; errors of the callees propagate.
    """
    # Input bytes are staged/encoded before the runner accepts a job. Bound that
    # memory-heavy work too: one preparation per Gunicorn process (two in prod).
    with _RUN_BUNDLE_PREPARATION:
        return _prepare_dagster_execution_bundle(pipeline_graph)


def _prepare_dagster_execution_bundle(pipeline_graph: dict) -> dict:
    files = _file_refs_from_version_graph(pipeline_graph)
    filenames, _buckets, ids = _dockerfile_inputs(files)
    runtime = run_async(
        generate_dockerfiles_with_agent(
            filenames,
            ids,
            pipeline_graph=pipeline_graph,
            file_refs=files,
            require_attached_runtime=True,
        )
    )
    runtime_payload = (
        runtime.model_dump() if hasattr(runtime, "model_dump") else runtime.dict()
    )
    bundle = build_deployment_bundle_files(
        pipeline_graph,
        runtime_payload,
        targets={"argo": False, "dagster": True},
    )
    return {
        "files": bundle["files"],
        "manifest": bundle["manifest"],
        "runtime_secrets": runtime_secret_environment(pipeline_graph),
    }




@app.route("/agentic_generate_dockerfiles", methods=["POST", "OPTIONS"])
@require_auth
def agentic_generate_dockerfiles():
    """POST: return the Dockerfiles and guardrails of every step of the pipeline graph.

    The graph is ``pipeline_graph`` from the body or the stored graph.
    ValueError gives 400 {"error"}; other errors go to internal_error_response.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    data = request.get_json() or {}

    try:
        pipeline_graph = _pipeline_graph_from_payload_or_backend(data)
        files = _file_refs_from_version_graph(pipeline_graph)
        filenames, buckets, ids = _dockerfile_inputs(files)
        LOGGER.debug(
            "[analytics_api.py] Deriving deployment files for %d input files from deterministic runtime packages.",
            len(filenames),
        )
        parsed = run_async(
            generate_dockerfiles_with_agent(
                filenames,
                ids,
                pipeline_graph=pipeline_graph,
                file_refs=files,
                require_attached_runtime=bool(data.get("require_attached_runtime")),
            )
        )
        response_payload = parsed.model_dump() if hasattr(parsed, "model_dump") else parsed.dict()
        return jsonify(response_payload), 200
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        LOGGER.error("[analytics_api.py] Error generating dockerfiles: %s", mask_credentials(str(exc)))
        return internal_error_response(exc)


@app.route("/agentic_generate_yaml", methods=["POST", "OPTIONS"])
@require_auth
def agentic_generate_yaml():
    """POST: return Argo Workflow YAML built from the graph and ``dockerfile_json``.

    Answers ``application/x-yaml``. ValueError gives 400 {"error"}; other
    errors go to internal_error_response.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    data = request.get_json() or {}
    dockerfile_json = data.get("dockerfile_json") or data.get("dockerfiles_json")

    try:
        LOGGER.debug("[analytics_api.py] Generating Argo YAML with deterministic artifact builder.")
        pipeline_graph = _pipeline_graph_from_payload_or_backend(data)
        yaml_text = build_argo_workflow_yaml(pipeline_graph, dockerfile_json)
        resp = make_response(yaml_text, 200)
        resp.headers["Content-Type"] = "application/x-yaml; charset=utf-8"
        return resp
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        LOGGER.error("[analytics_api.py] Error generating YAML: %s", mask_credentials(str(exc)))
        return internal_error_response(exc)


@app.route("/agentic_generate_dagster", methods=["POST", "OPTIONS"])
@require_auth
def agentic_generate_dagster():
    """POST: return the files of a Dagster project built from the graph and ``dockerfile_json``.

    ValueError gives 400 {"error"}; other errors go to internal_error_response.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    data = request.get_json() or {}
    dockerfile_json = data.get("dockerfile_json") or data.get("dockerfiles_json")

    try:
        LOGGER.debug("[analytics_api.py] Generating Dagster project with deterministic artifact builder.")
        pipeline_graph = _pipeline_graph_from_payload_or_backend(data)
        files = build_dagster_project_files(pipeline_graph, dockerfile_json)
        return jsonify(
            {
                "files": files,
                "guardrails": {
                    "valid": True,
                    "checks": [
                        "Dagster project generated from persisted runtime artifacts",
                        "one defs.yaml component instance per executable pipeline step",
                        "graph edges mapped to Dagster asset dependencies",
                    ],
                },
            }
        ), 200
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        LOGGER.error("[analytics_api.py] Error generating Dagster project: %s", mask_credentials(str(exc)))
        return internal_error_response(exc)


@app.route("/agentic_generate_deployment_bundle", methods=["POST", "OPTIONS"])
@require_auth
def agentic_generate_deployment_bundle():
    """POST: build a deployment bundle, validate it in the codegen service and return it.

    ``targets`` selects Argo and/or Dagster; ``validation.mode`` "fast" skips
    target loading and materialization. Codegen may replace files with
    repaired ones and may run Dagster, whose outputs and a run-result.json are
    added. Failed validation gives 422 with the reports; ValueError gives 400;
    other errors go to internal_error_response.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    data = request.get_json() or {}
    dockerfile_json = data.get("dockerfile_json") or data.get("dockerfiles_json")
    targets = data.get("targets") if isinstance(data.get("targets"), dict) else {}
    validation_options = data.get("validation") if isinstance(data.get("validation"), dict) else {}
    validation_mode = str(
        validation_options.get("mode")
        or data.get("validation_mode")
        or data.get("deploymentValidationMode")
        or "validate"
    ).strip().lower()
    # Structural and input-contract validation is mandatory for every bundle.
    # Fast mode skips heavyweight target loading/materialization only.
    validate_bundle = True
    fast_validation = validation_mode == "fast"

    try:
        LOGGER.debug("[analytics_api.py] Generating canonical deployment bundle.")
        pipeline_graph = _pipeline_graph_from_payload_or_backend(data)
        bundle = build_deployment_bundle_files(
            pipeline_graph,
            dockerfile_json,
            targets=targets,
        )

        validation_report = None
        repair_report = None
        run_record = None
        if validate_bundle:
            # Fast mode keeps the caller's other options but forces the three
            # expensive checks off.
            service_report = _post_deployment_validation_request(
                files=bundle["files"],
                targets=bundle["manifest"]["targets"],
                options={
                    **validation_options,
                    "mode": validation_mode,
                    **(
                        {
                            "materialize": False,
                            "validate_argo": False,
                            "validate_dagster": False,
                        }
                        if fast_validation
                        else {}
                    ),
                },
                runtime_secrets=runtime_secret_environment(pipeline_graph),
            )
            repair_report = service_report.get("repair_report")
            validation_report = service_report.get("validation_report")
            if not isinstance(validation_report, dict):
                raise RuntimeError(
                    "Codegen deployment validation omitted its validation report"
                )
            # Repaired files replace the generated ones only when codegen
            # reports success.
            repaired_files = service_report.get("repaired_files")
            if (
                service_report.get("ok")
                and isinstance(repaired_files, list)
                and repaired_files
            ):
                bundle["files"] = repaired_files

            if not validation_report.get("ok"):
                return jsonify(
                    {
                        "error": "Deployment bundle validation failed",
                        "validation_report": validation_report,
                        "repair_report": repair_report,
                    }
                ), 422

            # The reports become files of the bundle.
            bundle["files"].append(
                {
                    "path": "validation/deployment-validation-report.json",
                    "filename": "deployment-validation-report.json",
                    "flow_id": "",
                    "content": json.dumps(validation_report, indent=2) + "\n",
                    "content_type": "application/json",
                    "role": "deployment-validation-report",
                }
            )
            if repair_report is not None:
                bundle["files"].append(
                    {
                        "path": "validation/deployment-repair-report.json",
                        "filename": "deployment-repair-report.json",
                        "flow_id": "",
                        "content": json.dumps(repair_report, indent=2) + "\n",
                        "content_type": "application/json",
                        "role": "deployment-repair-report",
                    }
                )

            execution_requested = (
                not fast_validation
                and bool(bundle["manifest"]["targets"].get("dagster"))
                and bool(validation_options.get("materialize", True))
            )
            # Dagster materialization ran in codegen: add its outputs and a
            # run record; the run id is new and not stored anywhere else.
            if execution_requested:
                run_outputs = service_report.get("run_outputs")
                if not isinstance(run_outputs, list):
                    run_outputs = []
                bundle["files"].extend(run_outputs)
                run_record = {
                    "schema_version": "inlumen.run-result@1",
                    "run_id": uuid.uuid4().hex,
                    "status": "succeeded",
                    "engine": "dagster",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "run_spec": "run-spec.json",
                    "package_manager": (
                        ((validation_report.get("dagster") or {}).get("package_manager"))
                        if isinstance(validation_report, dict)
                        else None
                    ) or "uv",
                    "outputs": [
                        {
                            "path": output["path"],
                            "filename": output["filename"],
                            "kind": output.get("kind"),
                            "format": output.get("format"),
                            "content_type": output.get("content_type"),
                            "size_bytes": output.get("size_bytes"),
                            "sha256": output.get("sha256"),
                        }
                        for output in run_outputs
                    ],
                }
                bundle["files"].append(
                    {
                        "path": f"runs/{run_record['run_id']}/run-result.json",
                        "filename": "run-result.json",
                        "flow_id": "",
                        "content": json.dumps(run_record, indent=2) + "\n",
                        "content_type": "application/json",
                        "role": "run-result",
                    }
                )

        return jsonify(
            {
                **bundle,
                "validation_report": validation_report,
                "repair_report": repair_report,
                "run": run_record,
            }
        ), 200
    except DeploymentArtifactValidationError as exc:
        return jsonify(
            {
                "error": "Deployment bundle validation failed",
                "validation_report": {
                    "ok": False,
                    "errors": exc.errors,
                },
            }
        ), 422
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        LOGGER.error("[analytics_api.py] Error generating deployment bundle: %s", mask_credentials(str(exc)))
        return internal_error_response(exc)


@app.route("/agentic_generate_version_yamls", methods=["POST", "OPTIONS"])
@require_auth
def agentic_generate_version_yamls():
    """POST: return Argo YAML for every saved version of the pipeline.

    Answers {"versions": [...]} with the version metadata and ``yaml``.
    ValueError gives 400 {"error"}; other errors go to internal_error_response.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    try:
        versions = run_async(fetch_pipeline_versions(
            include_graph=True,
            authorization=_request_authorization_header(),
        ))
        generated_versions = []

        for version in versions:
            graph = version.get("graph") if isinstance(version.get("graph"), dict) else {}
            file_refs = _file_refs_from_version_graph(graph)
            filenames, _buckets, ids = _dockerfile_inputs(file_refs) if file_refs else ([], [], [])
            dockerfiles = run_async(
                generate_dockerfiles_with_agent(
                    filenames,
                    ids,
                    pipeline_graph=graph,
                    file_refs=file_refs,
                )
            )
            dockerfiles_json = dockerfiles.model_dump() if hasattr(dockerfiles, "model_dump") else dockerfiles.dict()

            yaml_text = generate_argo_yaml_from_graph(
                pipeline_graph=graph,
                file_refs=file_refs,
                dockerfiles=dockerfiles_json,
            )
            generated_versions.append({
                "uid": str(version.get("uid") or ""),
                "name": str(version.get("name") or ""),
                "version": version.get("version"),
                "description": version.get("description"),
                "created_at": version.get("created_at"),
                "updated_at": version.get("updated_at"),
                "file_count": version.get("file_count"),
                "node_count": version.get("node_count"),
                "edge_count": version.get("edge_count"),
                "yaml": yaml_text,
            })

        return jsonify({"versions": generated_versions}), 200
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        LOGGER.error("[analytics_api.py] Error generating version YAMLs: %s", mask_credentials(str(exc)))
        return internal_error_response(exc)


@app.route("/simple_chat", methods=["POST", "OPTIONS"])
@app.route("/agentic_pipeline_editor", methods=["POST", "OPTIONS"])
@require_auth
def agentic_pipeline_editor():
    """POST: run one pipeline-editor chat turn and return the assistant message and graph.

    Only workspace owners and editors may call it (403 otherwise). The turn is
    recorded in the conversation store under ``turn_id``; a repeated request
    with the same turn_id and content gets the stored answer. A cancelled
    turn gives 409, an LLM provider error its own status, other failures 500
    with a fixed message; 503 when the conversation store is unavailable.
    With ``preview_changes`` the graph is proposed, not saved.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    payload = request.get_json(force=True) or {}
    user_message = payload.get("user_message")
    if not isinstance(user_message, str) or not user_message.strip() or len(user_message) > 20000:
        return jsonify({"error": "Missing user_message"}), 400
    user_message = user_message.strip()
    if current_principal().workspace_role not in {"owner", "editor"}:
        return jsonify({"error": "Pipeline editing permission is required."}), 403
    canvas_graph = _clean_client_graph(payload.get("canvas_graph"))
    active_version_uid = str(payload.get("active_version_uid") or payload.get("version_uid") or "main").strip() or "main"
    active_version_name = str(payload.get("active_version_name") or payload.get("version_name") or "").strip()
    if active_version_uid == "main":
        active_version_name = "Main"

    turn_id = str(payload.get("turn_id") or uuid.uuid4()).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", turn_id):
        return jsonify({"error": "Invalid turn_id"}), 400
    try:
        llm_config = llm_config_from_payload(payload)
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 400)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    log_llm_selection("User message sent to pipeline editor", llm_config)
    authorization = _request_authorization_header()
    preview_changes = payload.get("preview_changes") is True

    # Fingerprint of the request; a reused turn_id must carry the same one.
    # It holds no API key; only the hash is stored.
    operation = {"user_message": user_message, "canvas_graph": canvas_graph,
                 "active_version_uid": active_version_uid, "active_version_name": active_version_name,
                 "preview_changes": preview_changes, "model": llm_config.model, "provider": llm_config.provider}
    fingerprint = hashlib.sha256(json.dumps(operation, sort_keys=True).encode()).hexdigest()
    scope = chat_scope()
    try:
        store = conversation_store()
        session_id, replay, replay_status = store.start(scope, turn_id=turn_id,
            request_sha256=fingerprint, user_message=user_message, conversation_id=payload.get("conversation_id"))
        if replay is not None:
            return jsonify(replay), replay_status
    except ConversationError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), exc.status
    except SQLAlchemyError:
        return jsonify({"error": "Conversation history is unavailable; the request was not started."}), 503

    # Every answer after start() is also saved as the result of the turn.
    def respond(response, http_status=200, status="completed"):
        try:
            store.finish(scope, turn_id, response, http_status, status)
        except SQLAlchemyError:
            return jsonify({"error": "The result could not be saved to conversation history. Refresh before retrying."}), 503
        return jsonify(response), http_status

    try:
        turn = run_cancellable_pipeline_turn(
            registry_turn_id(scope, turn_id),
            _run_persistent_pipeline_turn(store, scope, turn_id, dict(
                user_message=user_message,
                canvas_graph=canvas_graph,
                active_version_uid=active_version_uid,
                active_version_name=active_version_name,
                session_id=session_id,
                llm_config=llm_config,
                authorization=authorization,
                preview_changes=preview_changes,
            )),
        )
        assistant_message, graph, sync = (
            turn.assistant_message,
            turn.graph,
            turn.sync,
        )
        return respond({
            "session_id": session_id,
            "turn_id": turn_id,
            "assistant_message": assistant_message,
            "graph": graph,
            "sync": sync,
        })
    except PipelineEditorTurnCancelled as exc:
        if preview_changes:
            cancellation_message = (
                "Stopped. The graph proposal was discarded; your saved pipeline is unchanged."
            )
        elif exc.rollback_applied:
            cancellation_message = "Stopped. The pipeline from before this request was restored."
        else:
            cancellation_message = "Stopped, but the previous pipeline could not be restored automatically."
        return respond({
            "session_id": session_id,
            "turn_id": turn_id,
            "status": "cancelled",
            "rollback_applied": exc.rollback_applied,
            "assistant_message": cancellation_message,
        }, 409, "cancelled")
    except asyncio.CancelledError:
        return respond({
            "session_id": session_id,
            "turn_id": turn_id,
            "status": "cancelled",
            "rollback_applied": True,
            "assistant_message": "Stopped before the agent turn started.",
        }, 409, "cancelled")
    except Exception as exc:
        from inlumen.llm_requests import provider_error
        error = provider_error(exc, secrets=(getattr(llm_config, "api_key", ""),))
        if error is not None:
            return respond({"session_id": session_id, "turn_id": turn_id,
                            "error": str(error), "code": error.code,
                            "param": error.param, "upstream_status": error.status_code},
                           error.status_code, "failed")
        # Internal exception strings may contain provider responses or credentials.
        return respond({"session_id": session_id, "turn_id": turn_id,
                        "error": "The pipeline request failed. Check the saved pipeline before trying again."}, 500, "failed")


async def _run_persistent_pipeline_turn(store, scope, turn_id, kwargs):
    """Run the editor turn and cancel it when the stored turn is cancelled or ends.

    Writes a heartbeat to the conversation store first and then every 5 s; a
    failed heartbeat also cancels the turn.
    """
    if await asyncio.to_thread(store.heartbeat, scope, turn_id):
        raise asyncio.CancelledError
    task = asyncio.create_task(run_pipeline_editor_turn(**kwargs))

    async def monitor():
        while not task.done():
            await asyncio.sleep(5)
            try:
                cancelled = await asyncio.to_thread(store.heartbeat, scope, turn_id)
            except Exception:
                cancelled = True
            if cancelled:
                task.cancel()
                return

    watcher = asyncio.create_task(monitor())
    try:
        return await task
    finally:
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)


@app.route("/simple_chat/cancel", methods=["POST", "OPTIONS"])
@app.route("/agentic_pipeline_editor/cancel", methods=["POST", "OPTIONS"])
@require_auth
def agentic_pipeline_editor_cancel():
    """POST: ask to stop the running turn ``turn_id`` and answer 202 without waiting.

    Records the request in the conversation store (503 if that fails) and
    cancels the turn in this process's registry.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    payload = request.get_json(force=True) or {}
    turn_id = str(payload.get("turn_id") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", turn_id):
        return jsonify({"error": "A valid turn_id is required"}), 400
    scope = chat_scope()
    try:
        conversation_store().cancel(scope, turn_id)
    except SQLAlchemyError:
        return jsonify({"error": "Cancellation could not be saved. Try stopping the request again."}), 503
    result = request_pipeline_turn_cancel(registry_turn_id(scope, turn_id))
    return jsonify({
        **result,
        "turn_id": turn_id,
        "completed": False,
        "session_cleared": False,
    }), 202


@app.route("/simple_chat/reset", methods=["POST", "OPTIONS"])
@app.route("/agentic_pipeline_editor/reset", methods=["POST", "OPTIONS"])
@require_auth
def agentic_pipeline_editor_reset():
    """POST: clear the caller's active conversation and its saved chat state.

    Fails with the ConversationError status (for example while a turn is
    running) or 503 when the store is unavailable.
    """
    if request.method == "OPTIONS":
        return _preflight_response()

    payload = request.get_json(force=True) or {}
    try:
        session_id = conversation_store().reset(chat_scope(), payload.get("conversation_id"))
    except ConversationError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), exc.status
    except SQLAlchemyError:
        return jsonify({"error": "Conversation history could not be cleared."}), 503
    if session_id:
        clear_state_from_disk(session_id)
    return jsonify({"ok": True}), 200
