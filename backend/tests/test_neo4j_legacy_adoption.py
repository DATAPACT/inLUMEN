"""The one-time fix-up that moves pre-workspace graph data into the local workspace."""
import re

import pytest

import graph.neo4j_api as neo4j_api
from workspaces.workspace_queries import workspace_label
from workspaces.workspace_store import LOCAL_WORKSPACE_ID

LEGACY_LABELS = {"PIPELINE", "PIPELINE_VERSION", "STEP", "FILE", "PROVENANCE_EVENT"}


class FakeResult:
    def consume(self):
        return None


class FakeSession:
    def __init__(self, queries):
        self.queries = queries

    def run(self, query, *args, **kwargs):
        self.queries.append(" ".join(query.split()))
        return FakeResult()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeDriver:
    def __init__(self):
        self.queries = []

    def session(self, *args, **kwargs):
        return FakeSession(self.queries)


@pytest.fixture
def fake(monkeypatch):
    driver = FakeDriver()
    monkeypatch.setattr(neo4j_api, "_base_driver", driver)
    monkeypatch.setattr(neo4j_api, "_legacy_graph_adopted", False)
    monkeypatch.setattr(neo4j_api, "is_auth_enabled", lambda: False)
    monkeypatch.setattr(neo4j_api, "current_workspace_id", lambda: LOCAL_WORKSPACE_ID)
    return driver


def test_local_mode_labels_unscoped_legacy_nodes_once(fake):
    neo4j_api._adopt_legacy_local_graph()
    neo4j_api._adopt_legacy_local_graph()

    assert len(fake.queries) == 1, "the fix-up must run once per process"
    query = fake.queries[0]
    assert set(re.findall(r"node:(\w+)", query.split("SET")[0])) == LEGACY_LABELS
    # Nodes that already belong to a workspace keep their label.
    assert "NONE(label IN labels(node) WHERE label STARTS WITH 'INLUMEN_WS_')" in query
    assert query.endswith(f"SET node:{workspace_label(LOCAL_WORKSPACE_ID)}")
    assert workspace_label(LOCAL_WORKSPACE_ID).startswith("INLUMEN_WS_")
    assert neo4j_api._legacy_graph_adopted is True


def test_account_mode_never_touches_the_graph(fake, monkeypatch):
    monkeypatch.setattr(neo4j_api, "is_auth_enabled", lambda: True)
    neo4j_api._adopt_legacy_local_graph()
    assert fake.queries == []
    assert neo4j_api._legacy_graph_adopted is False


def test_other_workspaces_never_adopt_legacy_data(fake, monkeypatch):
    monkeypatch.setattr(neo4j_api, "current_workspace_id", lambda: "another-workspace")
    neo4j_api._adopt_legacy_local_graph()
    assert fake.queries == []
    assert neo4j_api._legacy_graph_adopted is False


def test_a_failed_fix_up_is_tried_again(fake, monkeypatch):
    class FailingSession(FakeSession):
        def run(self, query, *args, **kwargs):
            raise RuntimeError("Neo4j is unavailable")

    monkeypatch.setattr(fake, "session", lambda *a, **k: FailingSession(fake.queries))
    with pytest.raises(RuntimeError):
        neo4j_api._adopt_legacy_local_graph()
    assert neo4j_api._legacy_graph_adopted is False


def test_opening_a_workspace_session_runs_the_fix_up(fake, monkeypatch):
    monkeypatch.setattr(neo4j_api._WorkspaceDriver, "_schema_ready", True)
    calls = []
    monkeypatch.setattr(neo4j_api, "_adopt_legacy_local_graph", lambda: calls.append(True))
    monkeypatch.setattr(neo4j_api, "_WorkspaceSession", lambda session, workspace_id: (session, workspace_id))
    neo4j_api._WorkspaceDriver().session()
    assert calls == [True]
