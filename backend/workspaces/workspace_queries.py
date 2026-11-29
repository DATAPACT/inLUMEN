"""Server-owned Cypher boundary. HTTP callers cannot supply executable queries.

graph.neo4j_api scopes every query to a workspace with ``scope_cypher``;
graph.graph_client passes ``INTERNAL_QUERY_CAPABILITY`` to show that a query
comes from server code. pipeline_agent.neo4j_store reads
``AGENT_WRITE_QUERY_TYPES``.
"""
from __future__ import annotations

import ast
import hashlib
import re

INTERNAL_QUERY_CAPABILITY = object()

# Agent query types that write to the design graph; each is counted on its tool call.
AGENT_WRITE_QUERY_TYPES = frozenset({
    "create_pipeline",
    "create_step",
    "create_reusable_pipeline",
    "configure_flow_step",
    "configure_subpipeline_step",
    "connect_steps",
    "disconnect_steps",
    "insert_initial_step",
    "insert_between_steps",
    "delete_step",
    "delete_all_steps",
})
OWNED_LABELS = ("PROVENANCE_EVENT", "PIPELINE_VERSION", "PIPELINE", "STEP", "FILE")
# Preserve literals, identifiers and comments rather than rewriting their contents.
TOKENS = re.compile(r"('(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:``|[^`])*`|//[^\n]*|/\*[\s\S]*?\*/)")


def workspace_label(workspace_id: str) -> str:
    """Return the Neo4j label that marks nodes of one workspace."""
    return "INLUMEN_WS_" + hashlib.sha256(workspace_id.encode()).hexdigest()[:24]


def scope_cypher(query: str, workspace_id: str) -> str:
    """Add the workspace label to every owned label and to ``MATCH (entity)``.

    String literals, quoted identifiers and comments are left unchanged.
    A label that already carries the workspace label is not labelled twice.
    """
    label = workspace_label(workspace_id)
    pieces = TOKENS.split(str(query))
    for index in range(0, len(pieces), 2):
        code = pieces[index]
        for owned in OWNED_LABELS:
            code = re.sub(rf":\s*{owned}\b(?!\s*:{label}\b)", f":{owned}:{label}", code)
        code = re.sub(r"\bMATCH\s*\(entity\)", f"MATCH (entity:{label})", code, flags=re.I)
        pieces[index] = code
    return "".join(pieces)


def parameterize_literals(query: str) -> tuple[str, dict]:
    """Lift the fixed string literals of a server-owned query into driver parameters.

    This is not an input sanitizer. The query text must hold only fixed code
    written by the server; values from requests or agent tool arguments are
    passed as query parameters (``parameters`` of
    graph.graph_client.run_neo4j_query) and are never put into the text.
    """
    pieces = TOKENS.split(query)
    parameters = {}
    for index in range(1, len(pieces), 2):
        token = pieces[index]
        if token.startswith(("'", '"')):
            key = f"inlumen_literal_{len(parameters)}"
            parameters[key] = ast.literal_eval(token)
            pieces[index] = "$" + key
    return "".join(pieces), parameters


def escape_literal_content(value: object) -> str:
    """Escape a value for use inside a single-quoted Cypher string literal.

    No server query uses it: values go to Neo4j as query parameters. Only the
    literal round-trip test in tests/test_security_boundaries.py calls it.
    """
    return str(value or "").replace("\\", "\\\\").replace("'", "\\'").replace("\r", "\\r").replace("\n", "\\n")
