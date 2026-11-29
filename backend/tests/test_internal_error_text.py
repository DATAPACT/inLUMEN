"""Responses with status 500 or higher carry a fixed message and the request
id; the exception text only goes to the server log."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask_setup import LOGGER  # noqa: E402

SECRET_TEXT = "connection to internal-host:7687 failed for user db-admin"
HEADERS = {"X-Request-ID": "req-text-1"}


@pytest.fixture(autouse=True)
def local_mode():
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}), \
            patch.object(LOGGER, "error") as log:
        yield log


def _assert_hidden(response, status_code, message):
    assert response.status_code == status_code
    body = response.get_json()
    assert body["error"] == message
    assert body["request_id"] == "req-text-1"
    assert SECRET_TEXT not in response.get_data(as_text=True)
    return body


def test_analytics_route_hides_the_exception_text(local_mode):
    import analytics_api

    with patch.object(analytics_api, "_pipeline_graph_from_payload_or_backend", side_effect=RuntimeError(SECRET_TEXT)):
        response = analytics_api.app.test_client().post("/agentic_generate_dockerfiles", json={}, headers=HEADERS)

    body = _assert_hidden(response, 500, "Internal server error")
    assert body["code"] == "internal_error"
    assert SECRET_TEXT in local_mode.call_args.args[0]


def test_analytics_validation_message_is_kept():
    import analytics_api

    with patch.object(analytics_api, "_pipeline_graph_from_payload_or_backend", side_effect=ValueError("graph is required")):
        response = analytics_api.app.test_client().post("/agentic_generate_dockerfiles", json={}, headers=HEADERS)

    assert response.status_code == 400
    assert response.get_json() == {"error": "graph is required"}


def _pydantic_error(text):
    import pydantic

    try:
        pydantic.TypeAdapter(int).validate_python(text)
    except pydantic.ValidationError as exc:
        return exc
    raise AssertionError("no validation error")


@pytest.mark.parametrize("make_error", [
    lambda: __import__("requests").exceptions.MissingSchema(f"Invalid URL '{SECRET_TEXT}': No scheme supplied"),
    lambda: __import__("requests").exceptions.InvalidURL(f"Failed to parse: http://{SECRET_TEXT}"),
    lambda: _pydantic_error(SECRET_TEXT),
])
def test_analytics_library_value_error_gets_a_fixed_400(local_mode, make_error):
    # These library classes are ValueErrors; their text is not written for the user.
    import analytics_api

    error = make_error()
    assert isinstance(error, ValueError)
    with patch.object(analytics_api, "_pipeline_graph_from_payload_or_backend", side_effect=error):
        response = analytics_api.app.test_client().post("/agentic_generate_dockerfiles", json={}, headers=HEADERS)

    body = _assert_hidden(response, 400, "The request could not be processed.")
    assert body["code"] == "invalid_request"
    assert "db-admin" in local_mode.call_args.args[0]  # pydantic shortens long input values


def test_graph_route_hides_the_exception_text():
    import graph.neo4j_api as neo4j_api

    with patch.object(neo4j_api.driver, "session", side_effect=RuntimeError(SECRET_TEXT)):
        response = neo4j_api.app.test_client().get("/neo4j_get_all_files", headers=HEADERS)

    _assert_hidden(response, 500, "Internal server error")


def test_graph_health_hides_the_exception_text():
    import graph.neo4j_api as neo4j_api

    with patch.object(neo4j_api.driver, "verify_connectivity", side_effect=RuntimeError(SECRET_TEXT)):
        response = neo4j_api.app.test_client().get("/health", headers=HEADERS)

    body = _assert_hidden(response, 503, "Graph database unavailable")
    assert body["status"] == "unavailable"


def test_storage_route_hides_the_exception_text():
    import storage.minio_api as minio_api

    with patch.object(minio_api, "read_object_bytes", side_effect=RuntimeError(SECRET_TEXT)):
        response = minio_api.app.test_client().get(
            "/minio_read_file", query_string={"bucket_id": "node-1", "filename": "a.txt"}, headers=HEADERS,
        )

    body = _assert_hidden(response, 500, "Failed to read file from MinIO")
    assert body["status"] == 500
    assert response.headers["X-Request-ID"] == "req-text-1"


def test_runner_errors_of_5xx_hide_the_runner_text():
    import inlumen_api
    from runs.pipeline_runner_client import PipelineRunnerError

    error = PipelineRunnerError(503, "Pipeline runner is unavailable at http://runner:8020.", SECRET_TEXT)
    with inlumen_api.app.test_request_context("/api/pipeline-runs", headers=HEADERS):
        inlumen_api.app.preprocess_request()
        response = inlumen_api._pipeline_runner_error_response(error)

    body = _assert_hidden(response, 503, "The pipeline runner is unavailable.")
    assert body["code"] == "runner_unavailable"
    assert "runner:8020" not in response.get_data(as_text=True)


def test_runner_errors_of_4xx_keep_the_runner_message():
    import inlumen_api
    from runs.pipeline_runner_client import PipelineRunnerError

    error = PipelineRunnerError(404, "Pipeline run was not found.", {"run_id": "r1"})
    with inlumen_api.app.test_request_context("/api/pipeline-runs/r1"):
        response, status = inlumen_api._pipeline_runner_error_response(error)

    assert status == 404
    assert response.get_json() == {"error": "Pipeline run was not found.", "details": {"run_id": "r1"}}


def test_codegen_upstream_failure_hides_the_exception_text():
    import inlumen_api

    with inlumen_api.app.test_request_context("/api/pipeline/generate-scripts", headers=HEADERS):
        inlumen_api.app.preprocess_request()
        response = inlumen_api._codegen_route_error(RuntimeError(SECRET_TEXT), "code generation failed")

    body = _assert_hidden(response, 502, "code generation failed")
    assert body["code"] == "upstream_error"


def _http_error(status, body):
    import io
    from urllib.error import HTTPError

    return HTTPError("http://codegen:8010/v1/x", status, "error", {}, io.BytesIO(body.encode()))


def test_codegen_deployment_rejection_keeps_its_status_and_detail():
    import analytics_api

    rejection = _http_error(422, '{"detail": "Argo lint failed: step main has no image"}')
    with patch.object(analytics_api, "urlopen", side_effect=rejection), \
            analytics_api.app.test_request_context("/agentic_generate_deployment_bundle", headers=HEADERS):
        analytics_api.app.preprocess_request()
        with pytest.raises(Exception) as caught:
            analytics_api._post_deployment_validation_request(files=[], targets={}, options={})
        response = analytics_api.internal_error_response(caught.value)

    assert response.status_code == 422
    assert response.get_json() == {
        "error": "Codegen deployment validation rejected the request: Argo lint failed: step main has no image",
        "code": "upstream_rejected", "request_id": "req-text-1",
    }


def test_codegen_auth_failure_stays_a_hidden_server_error():
    import analytics_api

    with patch.object(analytics_api, "urlopen", side_effect=_http_error(401, SECRET_TEXT)), \
            analytics_api.app.test_request_context("/agentic_generate_deployment_bundle", headers=HEADERS):
        analytics_api.app.preprocess_request()
        with pytest.raises(RuntimeError) as caught:
            analytics_api._post_deployment_validation_request(files=[], targets={}, options={})
        response = analytics_api.internal_error_response(caught.value)

    _assert_hidden(response, 500, "Internal server error")


def test_codegen_cancellation_rejection_reaches_the_user():
    import inlumen_api

    rejection = _http_error(409, '{"detail": "Run already finished"}')
    with patch.object(inlumen_api, "urlopen", side_effect=rejection):
        response = inlumen_api.app.test_client().delete("/api/pipeline/generation-runs/run-1", headers=HEADERS)

    assert response.status_code == 409
    assert response.get_json()["error"] == "Codegen service rejected cancellation: Run already finished"


def test_logged_exception_text_and_traceback_mask_url_credentials(local_mode):
    import json

    from flask_setup import log_exception, mask_credentials

    assert mask_credentials("bolt://neo4j:s3cret@db:7687 and https://host/x") == "bolt://***:***@db:7687 and https://host/x"
    try:
        raise RuntimeError("connect to postgresql://inlumen:pg-pass@postgres:5432/db failed")
    except RuntimeError as exc:
        log_exception(exc)
    logged = json.loads(local_mode.call_args.args[0])
    assert "pg-pass" not in logged["error"] and "pg-pass" not in logged["traceback"]
    assert "postgresql://***:***@postgres:5432/db" in logged["error"]
    assert "RuntimeError" in logged["traceback"]


def test_codegen_cleanup_warning_hides_the_service_address(local_mode):
    import inlumen_api

    with patch.object(inlumen_api, "_clear_codegen_pipeline_runs_request", side_effect=RuntimeError(SECRET_TEXT)), \
            patch.object(inlumen_api.CODEGEN_RUN_STORE, "list", return_value=[]), \
            patch.object(inlumen_api.CODEGEN_RUN_STORE, "clear"):
        result = inlumen_api._clear_codegen_run_history()

    assert result["warning"] == "The code generation service could not clear its run history."
    assert SECRET_TEXT not in str(result)
    assert SECRET_TEXT in local_mode.call_args.args[0]


def test_file_restore_result_hides_the_exception_text():
    # CodeQL py/stack-trace-exposure: the restore result is part of a 200 answer.
    import graph.neo4j_api as neo4j_api

    graph = {"nodes": [{"id": "n1", "data": {"files": [{
        "filename": "a.csv", "bucket": "b1",
        "snapshot_bucket": "snap", "snapshot_object": "v1/a.csv",
    }]}}]}
    with patch.object(neo4j_api, "_copy_minio_object", side_effect=RuntimeError(SECRET_TEXT)), \
            patch.object(neo4j_api.LOGGER, "warning") as warning:
        restored = neo4j_api._restore_version_file_snapshots(graph)

    assert restored == [{
        "filename": "a.csv", "bucket": "b1",
        "snapshot_bucket": "snap", "snapshot_object": "v1/a.csv",
        "status": "missing", "error": "The file snapshot could not be copied back.",
    }]
    assert SECRET_TEXT in str(warning.call_args)


def test_generation_run_report_warning_hides_the_exception_text():
    # CodeQL py/stack-trace-exposure: the warning reaches code generation answers.
    import inlumen_api

    with patch.object(inlumen_api, "_proxy", side_effect=RuntimeError(SECRET_TEXT)), \
            patch.object(inlumen_api.LOGGER, "warning") as warning:
        report = inlumen_api._persist_codegen_run_report({"run_id": "run-1", "warnings": ["w0"]})

    assert report["warnings"] == ["w0", "Failed to persist generation run report."]
    assert SECRET_TEXT not in str(report)
    logged = warning.call_args.args[1]
    assert SECRET_TEXT in logged
    assert "RuntimeError" in logged and "Traceback" in logged
