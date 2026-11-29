"""Responses of the gateway do not name the private address of the code generation service."""
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import inlumen_api  # noqa: E402

ADDRESS = "http://codegen-private.internal:8010"


def _generate(artifact, persisted=None):
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}), \
            patch.object(inlumen_api, "CODEGEN_SERVICE_URL", ADDRESS), \
            patch.object(inlumen_api, "_proxy", return_value=MagicMock(headers={})), \
            patch.object(inlumen_api, "_upstream_json", return_value={}), \
            patch.object(inlumen_api, "_build_codegen_context", return_value={"target_node": {"type": "task"}}), \
            patch.object(inlumen_api, "_post_codegen_request", return_value={"generated_artifact": artifact}), \
            patch.object(inlumen_api, "_persist_codegen_artifact", return_value=persisted or artifact):
        return inlumen_api.app.test_client().post("/api/nodes/1/generate-script", json={})


def test_failed_validation_answer_does_not_name_the_service():
    response = _generate({"validation_report": {"status": "invalid"}})

    assert response.status_code == 422
    assert ADDRESS not in response.get_data(as_text=True)
    assert "codegen_service_url" not in response.get_json()


def test_successful_answer_does_not_name_the_service():
    artifact = {"validation_report": {"status": "valid"}, "files": []}
    response = _generate(artifact)

    assert response.status_code == 200
    assert ADDRESS not in response.get_data(as_text=True)
    assert "codegen_service_url" not in response.get_json()


def test_no_response_field_carries_the_address():
    source = Path(inlumen_api.__file__).read_text(encoding="utf-8")
    assert '"codegen_service_url"' not in source
