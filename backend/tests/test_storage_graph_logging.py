"""Backend modules log through the logging module, not print().

Only real print() calls count: print inside the source text of generated
code is a string, not a call. Exceptions are the two command-line scripts
in PRINT_ALLOWED, which write to their own terminal.
"""
import ast
import logging
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import storage.minio_access as minio_access  # noqa: E402


def _print_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
    ]


# Command-line scripts, not application modules:
# dev_runner.py supervises the development server process and reports restarts;
# migrate.py is the one-shot schema migration command of the production stack.
PRINT_ALLOWED = {"dev_runner.py", "migrate.py"}
_SKIPPED_DIRS = {"tests", ".venv", "__pycache__", "state", "downloads"}


def _backend_modules() -> list[Path]:
    return sorted(
        path for path in BACKEND.rglob("*.py")
        if not _SKIPPED_DIRS.intersection(path.relative_to(BACKEND).parts[:-1])
        and not any(part.startswith(".") for part in path.relative_to(BACKEND).parts)
        and str(path.relative_to(BACKEND)) not in PRINT_ALLOWED
    )


@pytest.mark.parametrize("path", _backend_modules(), ids=lambda path: str(path.relative_to(BACKEND)))
def test_module_has_no_print_call(path):
    assert _print_calls(path) == []


def test_the_module_list_covers_storage_graph_and_the_apps():
    names = {str(path.relative_to(BACKEND)) for path in _backend_modules()}
    assert {"storage/minio_api.py", "graph/neo4j_api.py", "analytics_api.py", "inlumen_api.py"} <= names
    assert not PRINT_ALLOWED & names


class _FakeClient:
    def __init__(self, fail_with=None):
        self.fail_with = fail_with
        self.removed = []

    def bucket_exists(self, bucket_name):
        return True

    def list_objects(self, bucket_name, prefix=None, recursive=False):
        if self.fail_with:
            raise self.fail_with
        return []

    def remove_object(self, bucket_name, object_name, version_id=None):
        self.removed.append((bucket_name, object_name, version_id))

    def remove_bucket(self, bucket_name):
        pass


@pytest.fixture
def fake_client(monkeypatch):
    def install(client):
        def fake_main():
            minio_access.client = client

        monkeypatch.setattr(minio_access, "main", fake_main)
        return client

    return install


def test_remove_object_logs_at_info_and_prints_nothing(fake_client, caplog, capsys):
    client = fake_client(_FakeClient())

    with caplog.at_level(logging.INFO, logger="storage.minio_access"):
        minio_access.remove_object("bucket-a", "data.csv", prefix="in/")

    assert client.removed == [("bucket-a", "in/data.csv", None)]
    assert capsys.readouterr().out == ""
    records = [record for record in caplog.records if record.name == "storage.minio_access"]
    assert [record.levelno for record in records] == [logging.INFO]
    assert "in/data.csv" in records[0].getMessage()


def test_swallowed_error_is_logged_with_credentials_masked(fake_client, caplog):
    fake_client(_FakeClient(fail_with=RuntimeError("GET http://user:secret@minio:9000/x failed")))

    with caplog.at_level(logging.INFO, logger="storage.minio_access"):
        minio_access.remove_bucket("bucket-a")

    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert "failed" in message
    assert "secret" not in message


def test_deployment_routes_do_not_write_request_content(caplog, capsys, monkeypatch):
    import analytics_api

    marker = "request-content-marker-6731"
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setattr(analytics_api, "_pipeline_graph_from_payload_or_backend",
                        lambda data: {"nodes": [], "edges": []})
    monkeypatch.setattr(analytics_api, "build_argo_workflow_yaml", lambda graph, dockerfiles: "kind: Workflow\n")
    with caplog.at_level(logging.DEBUG):
        response = analytics_api.app.test_client().post(
            "/agentic_generate_yaml", json={"dockerfile_json": {"dockerfiles": [{"content": marker}]}},
        )

    assert response.status_code == 200
    assert marker not in capsys.readouterr().out
    assert marker not in caplog.text
