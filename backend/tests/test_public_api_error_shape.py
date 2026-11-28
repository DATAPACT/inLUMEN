"""Every error under /api/v1 has the documented ErrorResponse form, also for
unknown paths, wrong methods and uncaught exceptions that reach the shared
app-level handler of flask_setup."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask_setup import LOGGER, install_error_handlers, install_request_observability  # noqa: E402
from public_api import build_openapi_schema  # noqa: E402

SECRET_TEXT = "redis://cache-user:cache-pass@internal:6379"


@pytest.fixture(scope="module")
def error_schema():
    return build_openapi_schema()["components"]["schemas"]["ErrorResponse"]


@pytest.fixture(autouse=True)
def local_mode():
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}), \
            patch.object(LOGGER, "error") as log:
        yield log


def _assert_documented(response, error_schema, status_code, code):
    assert response.status_code == status_code
    assert response.is_json
    body = response.get_json()
    jsonschema.validate(body, error_schema)
    assert body["error"]["code"] == code
    assert response.headers["X-Request-ID"] == "req-v1"
    return body


def test_unknown_path_under_api_v1(error_schema):
    import inlumen_api

    response = inlumen_api.app.test_client().get("/api/v1/no-such-thing", headers={"X-Request-ID": "req-v1"})
    _assert_documented(response, error_schema, 404, "not_found")


def test_wrong_method_under_api_v1(error_schema):
    import inlumen_api

    response = inlumen_api.app.test_client().delete("/api/v1/pipelines", headers={"X-Request-ID": "req-v1"})
    _assert_documented(response, error_schema, 405, "method_not_allowed")
    assert "GET" in response.headers["Allow"]


def test_uncaught_exception_under_api_v1(error_schema, local_mode):
    app = Flask(__name__)
    install_request_observability(app)
    install_error_handlers(app)

    @app.route("/api/v1/boom")
    def boom():
        raise RuntimeError(SECRET_TEXT)

    response = app.test_client().get("/api/v1/boom", headers={"X-Request-ID": "req-v1"})
    body = _assert_documented(response, error_schema, 500, "internal_error")
    assert body["error"]["message"] == "Internal server error"
    assert "cache-pass" not in response.get_data(as_text=True)
    assert local_mode.called


def test_uncaught_exception_in_a_public_api_route(error_schema):
    import inlumen_api
    import public_api

    with patch.dict(os.environ, {"API_AUTH_TOKEN": "test-token"}), \
            patch.object(public_api, "fetch_pipeline_graph", side_effect=RuntimeError(SECRET_TEXT)):
        response = inlumen_api.app.test_client().get(
            "/api/v1/pipelines",
            headers={"X-Request-ID": "req-v1", "Authorization": "Bearer test-token"},
        )
    assert response.status_code >= 500
    jsonschema.validate(response.get_json(), error_schema)
    assert "cache-pass" not in response.get_data(as_text=True)


def test_other_paths_keep_the_gateway_error_form():
    import inlumen_api

    response = inlumen_api.app.test_client().get("/api/no-such-thing")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Not Found"
    assert response.get_json()["code"] == "not_found"
