"""An empty secret_params list is a declaration: "no parameter of this step is a secret".

A user who marks ``token_limit`` or ``auth_token`` "Not sensitive" stores
``secret_params: []``. Only a missing value may fall back to guessing from
the parameter names; otherwise such a step is refused at run start for a
"missing secret" that the user cannot enter.
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from auth.node_secrets import missing_node_secrets  # noqa: E402
from export.pipeline_steps import extract_pipeline_steps  # noqa: E402


def _graph(secret_params):
    data = {"type": "task", "label": "Count", "param": {"auth_token": "kept", "token_limit": 5}}
    if secret_params is not None:
        data["secret_params"] = secret_params
    return {"nodes": [{"id": "count", "data": data}], "edges": []}


def test_a_step_marked_not_sensitive_needs_no_secret_to_run():
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
        "INLUMEN_SECRET_DB_PATH": str(Path(folder) / "secrets.sqlite3"),
        "INLUMEN_SECRET_KEY_PATH": str(Path(folder) / "secrets.key"),
    }):
        assert missing_node_secrets(_graph([])) == []
        # Without a declaration the names are still guessed.
        guessed = missing_node_secrets(_graph(None))
        assert [item["node_id"] for item in guessed] == ["count"]
        assert sorted(guessed[0]["names"]) == ["auth_token", "token_limit"]


def test_the_export_keeps_an_empty_declaration():
    steps = {step["flow_id"]: step for step in extract_pipeline_steps(_graph([]))}
    assert steps["count"]["secret_params"] == []

    rows = {"step_rows": [{"step": {"flow_id": "count", "type": "task", "param": {"auth_token": "kept"},
                                    "secret_params": [], "secret_params_json": None}, "files": []}]}
    steps = {step["flow_id"]: step for step in extract_pipeline_steps(rows)}
    assert steps["count"]["secret_params"] == []

    guessed = {step["flow_id"]: step for step in extract_pipeline_steps(_graph(None))}
    assert sorted(guessed["count"]["secret_params"]) == ["auth_token", "token_limit"]
