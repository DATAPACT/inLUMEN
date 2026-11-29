"""D4: a Project JSON exported on another installation names files that are not here.

Its steps keep their file references in ``sample_data``. Saved into this
installation, the save of the active version failed with HTTP 500, because
the file snapshot could not be copied. The canvas now asks which files are
missing before an import changes anything (/neo4j_check_graph_files), and a
version save that meets a missing file answers 422 with the file's name.
"""
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from minio.error import S3Error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIXTURE = Path(__file__).parent / "fixtures" / "project-json" / "from-other-installation.json"


@pytest.fixture(autouse=True)
def local_mode():
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}):
        yield


def _canvas_graph():
    """The graph the canvas saves after importing the fixture (sample_data becomes files)."""
    document = json.loads(FIXTURE.read_text(encoding="utf-8"))
    nodes = []
    for node in document["pipeline"]["nodes"]:
        data = {"type": node["kind"], "label": node["label"], "param": node["parameters"]}
        if node.get("sample_data"):
            data["files"] = node["sample_data"]
        nodes.append({"id": node["id"], "type": "custom", "position": node["position"], "data": data})
    return {"nodes": nodes, "edges": []}


def _no_such_bucket(bucket, *_args, **_kwargs):
    raise S3Error("NoSuchBucket", "The specified bucket does not exist", f"/{bucket}", "request", "host", None, bucket_name=bucket)


@contextmanager
def _session():
    yield MagicMock()


def test_saving_the_active_version_with_files_of_another_installation_is_not_a_server_error():
    import graph.neo4j_api as neo4j_api

    with patch.object(neo4j_api.driver, "session", side_effect=_session), \
            patch.object(neo4j_api, "_ensure_design_pipeline", return_value="pipeline-1"), \
            patch.object(neo4j_api, "read_object_bytes", side_effect=_no_such_bucket), \
            patch.object(neo4j_api, "_upload_bytes_to_minio") as upload:
        response = neo4j_api.app.test_client().post(
            "/neo4j_save_pipeline_active_version", json={"graph": _canvas_graph(), "uid": "main"},
        )

    assert response.status_code == 422
    message = response.get_json()["error"]
    assert "orders.csv" in message and "Orders CSV" in message
    upload.assert_not_called()


def test_the_check_names_the_files_that_are_not_in_this_installation():
    import graph.neo4j_api as neo4j_api

    present = {("files-step-id-count", "main.py")}
    with patch.object(neo4j_api, "object_exists", side_effect=lambda bucket, name: (bucket, name) in present):
        response = neo4j_api.app.test_client().post("/neo4j_check_graph_files", json={"graph": _canvas_graph()})

    assert response.status_code == 200
    assert response.get_json() == {
        "missing": [{"node_id": "orders", "label": "Orders CSV", "filename": "orders.csv"}],
    }


def test_the_check_treats_a_bucket_of_another_workspace_as_missing():
    import graph.neo4j_api as neo4j_api

    graph = {"nodes": [{"id": "a", "data": {"label": "A", "files": [{"filename": "x.csv", "bucket": "other-bucket"}]}}]}
    with patch.object(neo4j_api, "object_exists", return_value=True) as exists:
        response = neo4j_api.app.test_client().post("/neo4j_check_graph_files", json={"graph": graph})

    assert response.get_json() == {"missing": [{"node_id": "a", "label": "A", "filename": "x.csv"}]}
    exists.assert_not_called()


def test_the_api_route_forwards_the_check():
    import inlumen_api

    with patch("graph.neo4j_api.object_exists", return_value=False):
        response = inlumen_api.app.test_client().post("/api/pipeline/file-check", json={"graph": _canvas_graph()})

    assert response.status_code == 200
    assert [item["filename"] for item in response.get_json()["missing"]] == ["orders.csv", "main.py"]
