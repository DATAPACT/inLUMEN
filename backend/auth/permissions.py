"""One authorization policy for gateway and internal adapters.

auth.auth_middleware.require_auth and public_api call ``permits`` with the
workspace role of the current principal.
"""
import re

ROLE_PERMISSIONS = {
    "owner": {"read", "edit", "run", "admin"},
    "editor": {"read", "edit", "run"},
    "runner": {"read", "run"},
    "viewer": {"read"},
}


def required_permission(method: str, path: str) -> str:
    """Return the permission ("read", "run", "edit" or "admin") a request needs.

    Safe methods need read; clearing the workspace or all runs needs admin;
    other writes to /api/pipeline-runs or /api/pipeline-runs/<id> (one level,
    not deeper paths) need run; any other write needs edit.
    """
    if method in {"GET", "HEAD", "OPTIONS"}:
        return "read"
    if path == "/api/workspace/clear-all" or (path == "/api/pipeline-runs" and method == "DELETE"):
        return "admin"
    if re.fullmatch(r"/api/pipeline-runs(?:/[^/]+)?", path):
        return "run"
    return "edit"


def permits(role: str, method: str, path: str) -> bool:
    """True when the workspace role grants the permission the request needs; unknown roles get none."""
    return required_permission(method, path) in ROLE_PERMISSIONS.get(role, set())
