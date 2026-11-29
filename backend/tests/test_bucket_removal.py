"""Removing a node bucket removes nested objects and reports when the bucket stays."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import storage.minio_access as minio_access  # noqa: E402


class FakeMinio:
    """Keeps objects per bucket; remove_bucket fails while the bucket holds objects, as MinIO does."""

    def __init__(self, buckets: dict[str, list[str]], *, refuse_removal: bool = False):
        self.buckets = {name: list(objects) for name, objects in buckets.items()}
        self.refuse_removal = refuse_removal

    def bucket_exists(self, name):
        return name in self.buckets

    def list_objects(self, name, prefix=None, recursive=False):
        names = self.buckets[name]
        if recursive:
            return [SimpleNamespace(object_name=item, is_dir=False) for item in names]
        top = sorted({item.split("/", 1)[0] + ("/" if "/" in item else "") for item in names})
        return [SimpleNamespace(object_name=item, is_dir=item.endswith("/")) for item in top]

    def remove_object(self, name, object_name, version_id=None):
        if object_name in self.buckets[name]:
            self.buckets[name].remove(object_name)

    def remove_bucket(self, name):
        if self.buckets[name] or self.refuse_removal:
            raise RuntimeError("The bucket you tried to delete is not empty")
        del self.buckets[name]


@pytest.fixture
def fake(monkeypatch):
    def install(client):
        monkeypatch.setattr(minio_access, "main", lambda: setattr(minio_access, "client", client))
        return client
    return install


NESTED = ["data.csv", ".generated/main.py", ".generated/run/report.json", ".packages/pkg/task.json"]


def test_nested_objects_are_removed_with_the_bucket(fake):
    client = fake(FakeMinio({"inlumen-node-1": NESTED, "other": ["keep.txt"]}))

    assert minio_access.remove_bucket("inlumen-node-1") is True

    assert "inlumen-node-1" not in client.buckets
    assert client.buckets["other"] == ["keep.txt"]


def test_a_missing_bucket_counts_as_removed(fake):
    fake(FakeMinio({}))
    assert minio_access.remove_bucket("inlumen-node-9") is True


def test_a_bucket_that_stays_is_reported(fake):
    fake(FakeMinio({"inlumen-node-1": ["a.csv"]}, refuse_removal=True))
    assert minio_access.remove_bucket("inlumen-node-1") is False


def _s3_error(code):
    from minio.error import S3Error
    return S3Error(
        response=None, code=code, message="message", resource="/inlumen-node-1",
        request_id="request", host_id="host", bucket_name="inlumen-node-1",
    )


class VanishingMinio(FakeMinio):
    """The bucket is removed by someone else after bucket_exists answered True."""

    def __init__(self, code):
        super().__init__({"inlumen-node-1": ["a.csv"]})
        self.code = code

    def remove_bucket(self, name):
        raise _s3_error(self.code)


def test_a_bucket_that_disappears_during_the_removal_counts_as_removed(fake):
    fake(VanishingMinio("NoSuchBucket"))
    assert minio_access.remove_bucket("inlumen-node-1") is True


def test_another_storage_error_during_the_removal_is_reported(fake):
    fake(VanishingMinio("AccessDenied"))
    assert minio_access.remove_bucket("inlumen-node-1") is False


@pytest.fixture
def local_mode():
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}):
        yield


def test_clear_bucket_route_answers_500_when_the_bucket_stays(fake, local_mode):
    import storage.minio_api as minio_api
    from workspaces.workspace_storage import node_bucket_name

    with minio_api.app.test_request_context():
        bucket = node_bucket_name("7")
    fake(FakeMinio({bucket: NESTED}, refuse_removal=True))
    response = minio_api.app.test_client().delete("/minio_clear_bucket", query_string={"bucket_id": "7"})

    assert response.status_code == 500
    body = response.get_json()
    assert body["error"] == "Bucket could not be removed"
    assert "not empty" not in response.get_data(as_text=True)


def test_clear_bucket_route_removes_nested_objects(fake, local_mode):
    import storage.minio_api as minio_api
    from workspaces.workspace_storage import node_bucket_name

    with minio_api.app.test_request_context():
        bucket = node_bucket_name("7")
    client = fake(FakeMinio({bucket: NESTED}))
    response = minio_api.app.test_client().delete("/minio_clear_bucket", query_string={"bucket_id": "7"})

    assert response.status_code == 200
    assert bucket not in client.buckets


def test_node_delete_reports_storage_cleanup_not_ok_when_the_bucket_stays(local_mode):
    import inlumen_api
    from local_api_client import LocalApiResponse

    def proxy(adapter, path, **kwargs):
        if path.startswith("neo4j_delete_node/"):
            return LocalApiResponse(content=b'{"deleted": true}', status_code=200,
                                    headers={"Content-Type": "application/json"})
        return LocalApiResponse(content=b'{"error": "Bucket could not be removed"}', status_code=500,
                                headers={"Content-Type": "application/json"})

    with patch.object(inlumen_api, "_proxy", side_effect=proxy), \
            patch.object(inlumen_api, "clear_node_secrets"):
        response = inlumen_api.app.test_client().delete("/api/graph/nodes/7")

    assert response.status_code == 200
    assert response.get_json()["storage_cleanup"]["ok"] is False
