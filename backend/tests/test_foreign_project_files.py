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
    raise S3Error(
        response=None, code="NoSuchBucket", message="The specified bucket does not exist",
        resource=f"/{bucket}", request_id="request", host_id="host", bucket_name=bucket,
    )


@contextmanager
def _session():
    yield MagicMock()


def test_saving_the_active_version_with_files_of_another_installation_is_not_a_server_error():
    import graph.neo4j_api as neo4j_api

    with patch.object(neo4j_api.driver, "session", side_effect=_session), \
            patch.object(neo4j_api, "_ensure_design_pipeline", return_value="pipeline-1"), \
            patch.object(neo4j_api, "_active_version_uid", return_value="main"), \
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
        "missing": [{"node_id": "orders", "label": "Orders CSV", "filename": "orders.csv",
                     "bucket": "files-step-id-orders", "default_bucket": True}],
    }


def test_the_check_treats_a_bucket_of_another_workspace_as_missing():
    import graph.neo4j_api as neo4j_api

    graph = {"nodes": [{"id": "a", "data": {"label": "A", "files": [{"filename": "x.csv", "bucket": "other-bucket"}]}}]}
    with patch.object(neo4j_api, "object_exists", return_value=True) as exists:
        response = neo4j_api.app.test_client().post("/neo4j_check_graph_files", json={"graph": graph})

    assert response.get_json() == {"missing": [{"node_id": "a", "label": "A", "filename": "x.csv",
                                                "bucket": "other-bucket", "default_bucket": False}]}
    exists.assert_not_called()


def test_the_api_route_forwards_the_check():
    import inlumen_api

    with patch("graph.neo4j_api.object_exists", return_value=False):
        response = inlumen_api.app.test_client().post("/api/pipeline/file-check", json={"graph": _canvas_graph()})

    assert response.status_code == 200
    assert [item["filename"] for item in response.get_json()["missing"]] == ["orders.csv", "main.py"]


# ------------------------------------------- the check agrees with the save

SNAPSHOTS = "pipeline-version-file-snapshots"


def _check(graph, present):
    import graph.neo4j_api as neo4j_api

    looked_up = []

    def exists(bucket, name):
        looked_up.append((bucket, name))
        return (bucket, name) in present

    with patch.object(neo4j_api, "object_exists", side_effect=exists):
        response = neo4j_api.app.test_client().post("/neo4j_check_graph_files", json={"graph": graph})
    return response, looked_up


def test_the_check_fills_in_snapshot_pointers_as_the_save_does():
    """A file name whose generated artifact records its snapshot is read from that snapshot."""
    graph = {"nodes": [{"id": "count", "data": {"label": "Count", "files": ["main.py"], "generated_artifact": {
        "files": [{"filename": "main.py", "bucket": "files-step-id-count",
                   "snapshot_bucket": SNAPSHOTS, "snapshot_object": "count/main.py.1"}],
    }}}]}
    response, looked_up = _check(graph, {(SNAPSHOTS, "count/main.py.1")})
    assert response.get_json() == {"missing": []}
    assert looked_up == [(SNAPSHOTS, "count/main.py.1")]
    assert graph["nodes"][0]["data"]["files"] == ["main.py"]  # the request graph is not changed


def test_a_half_filled_snapshot_pointer_is_not_mixed_with_the_step_bucket():
    import graph.neo4j_api as neo4j_api

    graph = {"nodes": [{"id": "orders", "data": {"label": "Orders", "files": [
        {"filename": "a.csv", "bucket": "files-step-id-orders", "snapshot_bucket": SNAPSHOTS},
        {"filename": "b.csv", "bucket": "files-step-id-orders", "snapshot_object": "orders/b.csv.1"},
    ]}}]}
    response, looked_up = _check(graph, set())
    assert looked_up == [("files-step-id-orders", "a.csv"), ("files-step-id-orders", "b.csv")]
    # The save reads the same objects.
    with patch.object(neo4j_api, "read_object_bytes", return_value=b"x") as read, \
            patch.object(neo4j_api, "_upload_bytes_to_minio"):
        neo4j_api._snapshot_version_files("v1", graph)
    assert [call.args for call in read.call_args_list] == looked_up


def test_files_inside_a_sub_pipeline_reference_are_checked():
    graph = {"nodes": [{"id": "sub", "data": {"label": "Cleaning", "type": "subpipeline", "subpipeline": {
        "resolved_graph": {"nodes": [{"id": "inner", "data": {"label": "Rules", "files": ["rules.json"]}}], "edges": []},
    }}}]}
    response, _ = _check(graph, set())
    assert response.get_json()["missing"] == [{
        "node_id": "inner", "label": "Rules", "filename": "rules.json",
        "bucket": "files-step-id-inner", "default_bucket": True, "subpipeline": "Cleaning",
    }]


def test_a_check_of_too_many_files_is_refused():
    import graph.neo4j_api as neo4j_api

    files = [f"f{index}.csv" for index in range(neo4j_api.MAX_CHECKED_FILES + 1)]
    response, looked_up = _check({"nodes": [{"id": "a", "data": {"label": "A", "files": files}}]}, set())
    assert response.status_code == 413
    assert "at most 500" in response.get_json()["error"]
    assert looked_up == []
