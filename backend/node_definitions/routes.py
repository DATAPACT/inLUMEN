"""Flask route that lists the node definitions known to the backend."""
from __future__ import annotations

from flask import Blueprint, jsonify, make_response, request

from auth.auth_middleware import require_auth

from inlumen.contracts.node_definitions.registry import NodeDefinitionRegistry, get_node_definition_registry


def create_node_definitions_blueprint(
    registry: NodeDefinitionRegistry | None = None,
) -> Blueprint:
    """Create the blueprint for ``GET /api/node-definitions``.

    ``registry`` replaces the process-wide registry, for tests.
    """
    node_definitions = Blueprint("node_definitions", __name__)

    @node_definitions.route("/api/node-definitions", methods=["GET", "OPTIONS"])
    @require_auth
    def list_node_definitions():
        """Return the registry payload; disabled definitions only with ``include_disabled``."""
        if request.method == "OPTIONS":
            return make_response("", 200)
        active_registry = registry or get_node_definition_registry()
        include_disabled = str(request.args.get("include_disabled") or "").lower() in {
            "1",
            "true",
            "yes",
        }
        return jsonify(
            active_registry.response_payload(include_disabled=include_disabled)
        ), 200

    return node_definitions
