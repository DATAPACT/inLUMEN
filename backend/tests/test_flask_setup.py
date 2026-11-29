"""The CORS and request diagnostics hooks that the backend Flask apps share."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Flask, abort, g
from werkzeug.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask_setup import (  # noqa: E402
    LOGGER,
    install_cors,
    install_error_handlers,
    install_request_observability,
    internal_error_response,
)


def _after_request_names(app):
    return [hook.__name__ for hook in app.after_request_funcs.get(None, [])]


def test_install_cors_adds_the_cors_headers(monkeypatch):
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    app = Flask(__name__)
    install_request_observability(app)
    install_cors(app)
    app.add_url_rule("/ping", view_func=lambda: "ok")

    response = app.test_client().get("/ping", headers={"X-Request-ID": "abc-1"})

    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert "X-Request-ID" in response.headers["Access-Control-Allow-Headers"]
    assert response.headers["X-Request-ID"] == "abc-1"
    assert response.headers["Cache-Control"] == "no-store"


def test_the_storage_app_installs_cors_only():
    from storage.minio_api import app

    assert _after_request_names(app) == ["apply_cors"]


def test_the_graph_app_registers_cors_before_the_revision_hook():
    # Flask runs these hooks in reverse order, so graph_revision_headers runs
    # first and apply_cors then sees the response that hook may replace.
    from graph.neo4j_api import app

    assert _after_request_names(app) == ["finish", "apply_cors", "graph_revision_headers"]


def test_the_graph_conflict_response_carries_cors_headers(monkeypatch):
    from graph.neo4j_api import app

    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with app.test_request_context("/neo4j_sync_graph", method="POST", headers={"Origin": "http://localhost:8080"}):
        app.preprocess_request()
        g.graph_revision_conflict = 7
        response = app.process_response(app.make_response(("{}", 200)))

    assert response.status_code == 409
    assert response.get_json()["code"] == "graph_conflict"
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert response.headers["X-InLumen-Graph-Revision"] == "7"
    assert response.headers["X-Request-ID"]


SECRET_TEXT = "bolt://db-user:db-password@internal-host:7687"


def _app_with_error_handlers(observability=True):
    app = Flask(__name__)
    if observability:
        install_request_observability(app)
    install_cors(app)
    install_error_handlers(app)

    @app.route("/boom")
    def boom():
        raise RuntimeError(SECRET_TEXT)

    @app.route("/only-get", methods=["GET"])
    def only_get():
        return "ok"

    @app.route("/teapot")
    def teapot():
        abort(418, "Short and stout")

    return app


@pytest.mark.parametrize("observability", [True, False])
def test_an_uncaught_exception_becomes_a_json_500_without_its_text(monkeypatch, observability):
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    app = _app_with_error_handlers(observability)
    with patch.object(LOGGER, "error") as log:
        response = app.test_client().get("/boom", headers={"X-Request-ID": "req-500"})

    assert response.status_code == 500
    assert response.is_json
    assert response.get_json() == {"error": "Internal server error", "code": "internal_error", "request_id": "req-500"}
    assert SECRET_TEXT not in response.get_data(as_text=True)
    assert response.headers["X-Request-ID"] == "req-500"
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    logged = json.loads(log.call_args.args[0])
    assert logged["request_id"] == "req-500"
    # The log keeps the text, with the credentials in the URL masked.
    assert logged["error"] == "bolt://***:***@internal-host:7687"
    assert logged["status"] == 500


def test_http_errors_keep_status_and_headers_in_json(monkeypatch):
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setenv("AUTH_ENABLED", "false")
    client = _app_with_error_handlers().test_client()

    missing = client.get("/no-such-route")
    assert missing.status_code == 404
    assert missing.get_json()["error"] == "Not Found"
    assert missing.get_json()["code"] == "not_found"
    assert missing.get_json()["request_id"] == missing.headers["X-Request-ID"]
    assert missing.headers["Access-Control-Allow-Origin"] == "*"

    wrong_method = client.post("/only-get")
    assert wrong_method.status_code == 405
    assert "GET" in wrong_method.headers["Allow"]
    assert wrong_method.get_json()["code"] == "method_not_allowed"

    teapot = client.get("/teapot")
    assert teapot.status_code == 418
    assert teapot.get_json()["detail"] == "Short and stout"


def test_internal_error_response_keeps_extra_fields_and_status():
    app = Flask(__name__)
    with app.test_request_context("/x"), patch.object(LOGGER, "error"):
        response = internal_error_response(
            ValueError(SECRET_TEXT), "Failed to read file", status_code=503, code="unavailable", status="unavailable",
        )
    assert response.status_code == 503
    body = response.get_json()
    assert body["status"] == "unavailable"
    assert body["error"] == "Failed to read file"
    assert body["code"] == "unavailable"
    assert body["request_id"]
    assert SECRET_TEXT not in response.get_data(as_text=True)


@pytest.mark.parametrize("module_name", ["inlumen_api", "analytics_api", "graph.neo4j_api", "storage.minio_api"])
def test_the_four_apps_install_the_json_error_handlers(module_name):
    import importlib

    app = importlib.import_module(module_name).app
    handlers = app.error_handler_spec[None][None]
    assert handlers[Exception].__name__ == "unexpected_error"
    assert handlers[HTTPException].__name__ == "http_error"
