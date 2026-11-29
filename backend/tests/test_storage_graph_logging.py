"""The storage and graph modules log through the logging module, not print()."""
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


@pytest.mark.parametrize(
    "path",
    sorted((BACKEND / "storage").glob("*.py")) + sorted((BACKEND / "graph").glob("*.py")),
    ids=lambda path: f"{path.parent.name}/{path.name}",
)
def test_module_has_no_print_call(path):
    assert _print_calls(path) == []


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
