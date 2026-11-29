"""The public API answers an unavailable workspace store with fixed text and a request id."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flask_setup import LOGGER  # noqa: E402

SECRET_TEXT = "connection to db-internal:5432 failed for user workspace_admin"


def test_workspace_store_error_text_stays_in_the_log():
    import inlumen_api
    import public_api
    from workspaces.workspace_store import WorkspaceStoreError

    with patch.dict(os.environ, {"AUTH_ENABLED": "true", "APP_ENV": "development"}), \
            patch.object(public_api, "validate_keycloak_bearer_token", return_value=({"sub": "u"}, None)), \
            patch.object(public_api, "resolve_principal", side_effect=WorkspaceStoreError(SECRET_TEXT)), \
            patch.object(LOGGER, "error") as log:
        response = inlumen_api.app.test_client().get(
            "/api/v1/pipelines", headers={"X-Request-ID": "req-ws-1", "Authorization": "Bearer t"},
        )

    assert response.status_code == 503
    body = response.get_json()
    jsonschema.validate(body, public_api.build_openapi_schema()["components"]["schemas"]["ErrorResponse"])
    assert body["error"]["code"] == "workspace_unavailable"
    assert body["error"]["message"] == "The workspace database is unavailable"
    assert body["error"]["details"]["request_id"] == "req-ws-1"
    assert SECRET_TEXT not in response.get_data(as_text=True)
    assert SECRET_TEXT in str(log.call_args)
