"""D1 server guard: an autosave may only write into the pipeline's active version.

After an import the backend makes Main active. A client that still names the
saved version it had open must get 409, and the saved version stays as it was.
"""
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def local_mode():
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}):
        yield


def _session_with_active(active_uid):
    session = MagicMock()

    def run(query, *args, **kwargs):
        result = MagicMock()
        if "RETURN p.active_version_uid" in query:
            result.single.return_value = {"active_version_uid": active_uid}
        elif "RETURN v.name AS name" in query:
            result.single.return_value = {"name": "Order summary example"}
        else:
            result.single.return_value = None
        return result

    session.run.side_effect = run

    @contextmanager
    def opened():
        yield session

    return opened


def _post(active_uid, uid):
    import graph.neo4j_api as neo4j_api

    with patch.object(neo4j_api.driver, "session", side_effect=_session_with_active(active_uid)), \
            patch.object(neo4j_api, "_ensure_design_pipeline", return_value="pipeline-1"), \
            patch.object(neo4j_api, "_upsert_pipeline_version_snapshot", return_value={"uid": uid}) as saved, \
            patch.object(neo4j_api, "_upsert_main_pipeline_version", return_value={"uid": "main"}) as main:
        response = neo4j_api.app.test_client().post(
            "/neo4j_save_pipeline_active_version",
            json={"uid": uid, "name": "Order summary example", "graph": {"nodes": [], "edges": []}},
        )
    return response, saved, main


def test_a_save_into_a_version_that_is_not_active_is_refused():
    response, saved, main = _post("main", "saved-1")
    assert response.status_code == 409
    assert response.get_json()["code"] == "inactive_version"
    assert response.get_json()["active_version_uid"] == "main"
    saved.assert_not_called()
    main.assert_not_called()


def test_a_save_into_the_active_version_is_stored():
    response, saved, _ = _post("saved-1", "saved-1")
    assert response.status_code == 200
    saved.assert_called_once()

    response, _, main = _post(None, "main")  # no active version stored: Main
    assert response.status_code == 200
    main.assert_called_once()


def test_a_version_graph_can_be_read_without_changing_anything():
    """Undo of an import puts Main's earlier graph back; the canvas reads it first."""
    import json

    import graph.neo4j_api as neo4j_api

    session = MagicMock()
    stored = {"uid": "main", "name": "Main", "graph_json": json.dumps({"nodes": [{"id": "a"}], "edges": []})}
    session.run.return_value.single.side_effect = [stored, None]

    @contextmanager
    def opened():
        yield session

    with patch.object(neo4j_api.driver, "session", side_effect=opened):
        client = neo4j_api.app.test_client()
        found = client.get("/neo4j_get_pipeline_version", query_string={"uid": "main"})
        missing = client.get("/neo4j_get_pipeline_version", query_string={"uid": "gone"})
        no_uid = client.get("/neo4j_get_pipeline_version")
    assert found.status_code == 200
    assert found.get_json() == {"version": {"uid": "main", "name": "Main"}, "graph": {"nodes": [{"id": "a"}], "edges": []}}
    assert missing.status_code == 404 and no_uid.status_code == 400
    assert all("SET" not in call.args[0] and "MERGE" not in call.args[0] for call in session.run.call_args_list)
