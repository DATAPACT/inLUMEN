"""POST /api/workspaces answers a clear 4xx when the user owns no tenant."""
import os
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _post(create_side_effect):
    import inlumen_api
    from workspaces.workspace_store import local_principal

    principal = replace(local_principal(), user_id="user-without-tenant")
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}), \
            patch.object(inlumen_api, "current_principal", return_value=principal), \
            patch.object(inlumen_api, "create_workspace", side_effect=create_side_effect):
        return inlumen_api.app.test_client().post("/api/workspaces", json={"name": "Team"})


def test_user_without_an_owned_tenant_gets_403_with_a_clear_message():
    from workspaces.workspace_store import WorkspaceAccessDenied

    response = _post(WorkspaceAccessDenied("No tenant is available for this user."))

    assert response.status_code == 403
    assert "tenant" in response.get_json()["error"]


def test_rejected_name_still_gets_400():
    response = _post(ValueError("Workspace name must contain between 1 and 120 characters."))
    assert response.status_code == 400
