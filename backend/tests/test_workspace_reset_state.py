"""A failed workspace reset says truthfully what was already cleared."""
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from sqlalchemy.exc import OperationalError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import inlumen_api  # noqa: E402
from local_api_client import LocalApiResponse  # noqa: E402


def _ok(body: bytes = b"{}") -> LocalApiResponse:
    return LocalApiResponse(content=body, status_code=200, headers={"Content-Type": "application/json"})


class _Store:
    def __init__(self, *, fail_on_enter=False, fail_on_clear=False):
        self.fail_on_enter = fail_on_enter
        self.fail_on_clear = fail_on_clear

    @contextmanager
    def clear_guard(self, workspace_id):
        if self.fail_on_enter:
            raise OperationalError("SELECT 1", {}, Exception("db-internal:5432 refused"))
        yield object()

    def clear_locked(self, connection, workspace_id):
        if self.fail_on_clear:
            raise OperationalError("DELETE", {}, Exception("db-internal:5432 refused"))
        return 0


def _reset(store, secrets_error=None):
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}), \
            patch.object(inlumen_api, "conversation_store", return_value=store), \
            patch.object(inlumen_api, "_proxy", return_value=_ok(b'{"status": "cleared"}')) as proxy, \
            patch.object(inlumen_api, "runner_request", return_value={"deleted": 0}), \
            patch.object(inlumen_api, "clear_workspace_chat_states", return_value=0), \
            patch.object(inlumen_api, "_clear_codegen_run_history", return_value={}), \
            patch.object(inlumen_api, "clear_node_secrets", return_value=0, side_effect=secrets_error):
        response = inlumen_api.app.test_client().post("/api/workspace/clear-all", json={})
    return response, proxy


def test_unavailable_store_before_the_reset_says_nothing_was_cleared():
    response, proxy = _reset(_Store(fail_on_enter=True))

    assert response.status_code == 503
    body = response.get_json()
    assert "nothing was cleared" in body["error"]
    assert body["details"]["cleared"] == []
    proxy.assert_not_called()


def test_failure_after_the_graph_was_cleared_names_what_was_cleared():
    response, proxy = _reset(_Store(fail_on_clear=True))

    assert response.status_code == 503
    body = response.get_json()
    assert "already cleared" in body["error"]
    assert body["details"]["cleared"] == ["graph", "files", "runs", "agent_state"]
    assert body["details"]["failed_step"] == "conversations"
    assert "conversations could not be cleared" in body["error"]
    assert "db-internal" not in response.get_data(as_text=True)
    assert proxy.called


def test_a_failed_secret_delete_is_named_as_the_failed_step():
    error = OperationalError("DELETE", {}, Exception("db-internal:5432 refused"))
    response, _ = _reset(_Store(), secrets_error=error)

    assert response.status_code == 503
    body = response.get_json()
    assert body["details"]["failed_step"] == "node_secrets"
    assert "node secrets could not be cleared" in body["error"]
    assert "Conversation" not in body["error"]
    assert body["details"]["cleared"] == ["graph", "files", "runs", "agent_state", "generation_history"]
