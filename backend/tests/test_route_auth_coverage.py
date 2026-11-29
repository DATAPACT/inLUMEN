"""Every route of the four backend Flask apps needs authentication.

A route passes when its view is wrapped by require_auth or api_auth_required,
or when it is in the short allow-list below. Every route under /api/admin/
must also refuse an authenticated user without the application admin role.
"""
import importlib
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from auth.auth_middleware import is_admin_path, require_auth  # noqa: E402
from public_api import api_auth_required  # noqa: E402
from workspaces.workspace_store import Principal  # noqa: E402

APP_MODULES = ("inlumen_api", "analytics_api", "graph.neo4j_api", "storage.minio_api")

# Routes that are open on purpose: liveness and readiness probes, the API
# documentation page and Flask's static file route.
PUBLIC_ROUTES = {"/health", "/ready", "/docs", "/swagger", "/static/<path:filename>"}

# All views wrapped by one decorator share the code object of its wrapper.
_AUTH_WRAPPER_CODES = {
    require_auth(lambda: None).__code__,
    api_auth_required(lambda: None).__code__,
}


def _is_protected(view) -> bool:
    while view is not None:
        if getattr(view, "__code__", None) in _AUTH_WRAPPER_CODES:
            return True
        view = getattr(view, "__wrapped__", None)
    return False


def _app(module_name):
    return importlib.import_module(module_name).app


def _concrete_path(rule: str) -> str:
    return re.sub(r"<(?:[^:<>]+:)?[^<>]+>", "test-id", rule)


@pytest.mark.parametrize("module_name", APP_MODULES)
def test_every_route_is_protected_or_explicitly_public(module_name):
    app = _app(module_name)
    unprotected = sorted(
        rule.rule
        for rule in app.url_map.iter_rules()
        if rule.rule not in PUBLIC_ROUTES and not _is_protected(app.view_functions[rule.endpoint])
    )
    assert unprotected == [], f"{module_name} has routes without authentication: {unprotected}"


def test_the_allow_list_only_holds_routes_that_exist():
    rules = {rule.rule for name in APP_MODULES for rule in _app(name).url_map.iter_rules()}
    assert PUBLIC_ROUTES <= rules


def _non_admin_owner():
    return Principal(
        user_id="owner", subject="owner", issuer="https://identity.test/realms/test",
        workspace_id="workspace-owner", tenant_id="tenant-owner", workspace_role="owner",
    )


@pytest.fixture
def authenticated_non_admin():
    claims = {"realm_access": {"roles": ["offline_access"]}}
    with patch.dict(os.environ, {"AUTH_ENABLED": "true", "APP_ENV": "development"}), \
            patch("auth.auth_middleware.validate_keycloak_bearer_token", return_value=(claims, None)), \
            patch("auth.auth_middleware.resolve_principal", return_value=_non_admin_owner()):
        yield


def _admin_requests():
    for module_name in APP_MODULES:
        for rule in _app(module_name).url_map.iter_rules():
            if not is_admin_path(rule.rule.split("<", 1)[0]):
                continue
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                yield module_name, method, rule.rule


ADMIN_REQUESTS = list(_admin_requests())


def test_the_known_admin_routes_are_found():
    found = {rule for _module, _method, rule in ADMIN_REQUESTS}
    assert {"/api/admin/application-llm", "/api/admin/plugins", "/api/admin/plugins/<plugin_id>"} <= found


@pytest.mark.parametrize(("module_name", "method", "rule"), ADMIN_REQUESTS)
def test_admin_routes_refuse_an_authenticated_non_admin(authenticated_non_admin, module_name, method, rule):
    client = _app(module_name).test_client()
    response = client.open(
        _concrete_path(rule), method=method, json={},
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code == 403
    assert response.get_json()["code"] == "application_admin_required"


def test_a_new_admin_route_is_covered_by_the_prefix_rule(authenticated_non_admin):
    app = Flask(__name__)

    @app.route("/api/admin/new-setting", methods=["POST"])
    @require_auth
    def new_setting():
        return {"ok": True}

    response = app.test_client().post("/api/admin/new-setting", headers={"Authorization": "Bearer t"})
    assert response.status_code == 403


def test_local_mode_keeps_admin_routes_open_outside_production_only():
    app = Flask(__name__)

    @app.route("/api/admin/new-setting")
    @require_auth
    def new_setting():
        return {"ok": True}

    client = app.test_client()
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "development"}):
        assert client.get("/api/admin/new-setting").status_code == 200
    with patch.dict(os.environ, {"AUTH_ENABLED": "false", "APP_ENV": "production"}):
        assert client.get("/api/admin/new-setting").status_code == 403


@pytest.mark.parametrize(("path", "expected"), [
    ("/api/admin", True),
    ("/api/admin/plugins", True),
    ("/api/admin/anything/else", True),
    ("/api/administrator", False),
    ("/api/plugins", False),
])
def test_admin_path_rule(path, expected):
    assert is_admin_path(path) is expected
