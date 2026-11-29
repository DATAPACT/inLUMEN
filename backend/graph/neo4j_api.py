"""Flask app that stores the pipeline graph of each workspace in Neo4j.

The gateway does not call it over HTTP: graph_client.dispatch_graph_request
runs its routes in process. Every route except /health uses require_auth.
Routes query Neo4j through ``driver``, which adds the workspace label to the
platform labels (workspace_queries.scope_cypher) and runs each session as one
transaction under the workspace revision lock (graph_revision). Only schema
setup, legacy data adoption and the preview revision cleanup use the
unscoped ``_base_driver``.

Stored per workspace: the design PIPELINE with its STEP, FILE and FLOWS_TO
records, saved PIPELINE_VERSION snapshots, reusable pipelines (PIPELINE with
status 'reusable') and PROVENANCE_EVENT nodes. File contents live in MinIO
(storage.minio_access); saved versions keep copies in the version snapshot
bucket. Most routes that change the graph also record a provenance event.
"""
import copy
import logging

from flask import Flask, request, jsonify, g
from neo4j import GraphDatabase
from auth.auth_middleware import (
    INTERNAL_PREVIEW_CLEANUP_CAPABILITY,
    INTERNAL_PREVIEW_CLEANUP_ENVIRON_KEY,
    current_workspace_id,
    is_auth_enabled,
    require_auth,
)
import uuid
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote
from runtime_config import get_neo4j_settings
from inlumen.contracts.step_types import normalize_step_type
from inlumen.contracts.node_ports import (
    normalize_node_ports,
    ports_json,
)
from inlumen.contracts.node_parameters import (
    secret_params_json,
    without_secret_param_values,
)
from storage.minio_access import MISSING_OBJECT_CODES, create_bucket, list_objects, object_exists, read_object_bytes, remove_object, upload_object
from inlumen.contracts.node_definitions.instance import normalize_definition_properties
from inlumen.contracts.graph_records import flow_edges, flows_from_edges, reusable_graph, step_node, step_properties
from inlumen.contracts.pipeline_graph_validation import validate_pipeline_graph
from plugins import with_plugin_secret_keys
from inlumen.contracts.subpipeline_reference import (
    derive_subpipeline_interface,
    normalize_reusable_pipeline_graph,
    plan_subpipeline_port_migration,
    public_ports_for_interface,
    reusable_pipeline_nesting_error,
    hydrate_reusable_file_references,
)
from workspaces.workspace_storage import node_bucket_name, version_snapshot_bucket, bucket_belongs_to_workspace
from graph.graph_document import validate_graph_document
from workspaces.workspace_store import LOCAL_WORKSPACE_ID

LOGGER = logging.getLogger(__name__)

NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD = get_neo4j_settings()

# Not read by this module or by any other backend module.
graph_data = []

app = Flask(__name__)
from flask_setup import UpstreamRejected, configure_logging, install_cors, install_error_handlers, install_request_observability, internal_error_response, LIBRARY_VALUE_ERRORS, library_error_response, mask_credentials
install_request_observability(app)
# Registered before graph_revision_headers, so that it runs after that hook
# (Flask runs after_request hooks in reverse order). The 409 response that
# graph_revision_headers builds on a graph conflict thus gets the CORS headers.
configure_logging()
install_cors(app)
install_error_handlers(app)

_base_driver = GraphDatabase.driver(
    NEO4J_URI, auth=(NEO4J_USERNAME, NEO4J_PASSWORD)
)

_WORKSPACE_OWNED_LABELS = (
    "PROVENANCE_EVENT",
    "PIPELINE_VERSION",
    "PIPELINE",
    "STEP",
    "FILE",
)


from workspaces.workspace_queries import (
    AGENT_WRITE_QUERY_TYPES, INTERNAL_QUERY_CAPABILITY, parameterize_literals,
    scope_cypher as _scope_cypher, workspace_label as _workspace_label,
)


def _validate_workspace_cypher(query: str) -> None:
    """Reject raw Cypher that can address nodes outside an owned label.

    The only caller is neo4j_run_query, which accepts Cypher text only from
    in-process callers that pass INTERNAL_QUERY_CAPABILITY (graph_client, for
    the pipeline agent's fixed queries); other requests get 403. Variables may be reused without a label after they were bound to
    a workspace-owned label, but every independently introduced node must use
    one of the platform labels that `_scope_cypher` namespaces.
    """
    from workspaces.workspace_queries import TOKENS
    code = "".join(TOKENS.split(query)[::2])
    if re.search(r"\b(?:LOAD\s+CSV|CALL\s+[A-Za-z_]\w*|SHOW|DROP|GRANT|DENY|REVOKE)\b", code, re.I):
        raise ValueError("Procedures and administrative Cypher are not allowed.")
    owned = "|".join(re.escape(label) for label in _WORKSPACE_OWNED_LABELS)
    declared = {
        value.lower()
        for value in re.findall(
            rf"\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*:[^)]*\b(?:{owned})\b",
            query,
            flags=re.IGNORECASE,
        )
    }
    for match in re.finditer(r"\(([^)]*)\)", query):
        opening_index = match.start()
        prefix = query[:opening_index].rstrip()
        previous = prefix[-1:] if prefix else ""
        previous_word = re.search(r"([A-Za-z_][A-Za-z0-9_]*)$", prefix)
        introduced_by_keyword = bool(
            previous_word
            and previous_word.group(1).upper() in {"MATCH", "MERGE", "CREATE"}
        )
        introduced_by_path = not prefix or previous in {",", "-", ">", "<", "="}
        if not introduced_by_keyword and not introduced_by_path:
            # Function calls and parenthesized expressions are not graph nodes.
            continue
        pattern = match.group(1).strip()
        if not pattern:
            raise ValueError("Anonymous node patterns are not workspace-safe.")
        variable_match = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", pattern)
        variable = variable_match.group(1) if variable_match else ""
        labels = {
            value.upper()
            for value in re.findall(r":\s*([A-Za-z_][A-Za-z0-9_]*)", pattern)
        }
        if labels.intersection(_WORKSPACE_OWNED_LABELS) or variable.lower() in declared:
            continue
        raise ValueError(
            "Every Cypher node must be bound through a workspace-owned label."
        )


class _WorkspaceQueryRunner:
    """Wrap a session or transaction so that every query gets the workspace label."""
    def __init__(self, runner, workspace_id: str):
        self._runner = runner
        self._workspace_id = workspace_id

    def run(self, query, *args, **kwargs):
        """Run ``query`` after adding the workspace label to every platform label."""
        return self._runner.run(
            _scope_cypher(str(query), self._workspace_id), *args, **kwargs
        )

    def __getattr__(self, name):
        return getattr(self._runner, name)


class _WorkspaceSession(_WorkspaceQueryRunner):
    """Session that runs all its queries in one transaction under the revision lock.

    On a clean exit the revision goes up when any query changed the graph and
    the transaction commits; on an exception it rolls back. execute_read and
    execute_write run their work in that same transaction.
    """
    def __enter__(self):
        from graph.graph_revision import lock_revision
        self._session = self._runner
        self._session.__enter__()
        self._transaction = self._session.begin_transaction()
        self._results = []
        self._runner = self._transaction
        try:
            self._revision, self._mutation = lock_revision(self._transaction, self._workspace_id)
        except BaseException:
            self._transaction.rollback()
            self._session.close()
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        from graph.graph_revision import finish_revision
        try:
            if exc_type is None:
                # Internal read queries use POST too. Only graph writes advance the revision.
                changed = any([result.consume().counters.contains_updates for result in self._results])
                finish_revision(self._transaction, self._workspace_id, self._revision, changed)
                self._transaction.commit()
            else:
                self._transaction.rollback()
        finally:
            self._session.close()

    def run(self, query, *args, **kwargs):
        """Run a scoped query in the session's transaction and keep its result for __exit__."""
        result = super().run(query, *args, **kwargs)
        self._results.append(result)
        return result

    def execute_write(self, work, *args, **kwargs):
        """Call ``work(self)`` in the open transaction; there is no retry."""
        return work(self, *args, **kwargs)

    def execute_read(self, work, *args, **kwargs):
        """Call ``work(self)`` in the open transaction; there is no retry."""
        return work(self, *args, **kwargs)


class _WorkspaceDriver:
    """Driver whose sessions are workspace-scoped _WorkspaceSession objects.

    The first session creates the WORKSPACE_REVISION uniqueness constraint.
    """
    _schema_ready = False

    def session(self, *args, **kwargs):
        """Open a _WorkspaceSession for the workspace of the current request.

        Also attaches unlabelled local development data to the local
        workspace once (_adopt_legacy_local_graph).
        """
        if not self._schema_ready:
            with _base_driver.session() as schema_session:
                schema_session.run("CREATE CONSTRAINT workspace_revision_id IF NOT EXISTS FOR (r:WORKSPACE_REVISION) REQUIRE r.workspace_id IS UNIQUE").consume()
            self._schema_ready = True
        _adopt_legacy_local_graph()
        return _WorkspaceSession(
            _base_driver.session(*args, **kwargs), current_workspace_id()
        )

    def __getattr__(self, name):
        return getattr(_base_driver, name)


driver = _WorkspaceDriver()

_legacy_graph_adopted = False


def _adopt_legacy_local_graph() -> None:
    """Attach pre-workspace development data to the fixed local workspace."""
    global _legacy_graph_adopted
    if _legacy_graph_adopted or is_auth_enabled() or current_workspace_id() != LOCAL_WORKSPACE_ID:
        return
    scope_label = _workspace_label(LOCAL_WORKSPACE_ID)
    query = f"""
    MATCH (node)
    WHERE (node:PIPELINE OR node:PIPELINE_VERSION OR node:STEP OR
           node:FILE OR node:PROVENANCE_EVENT)
      AND NONE(label IN labels(node) WHERE label STARTS WITH 'INLUMEN_WS_')
    SET node:{scope_label}
    """
    with _base_driver.session() as session:
        session.run(query).consume()
    _legacy_graph_adopted = True

MAIN_VERSION_UID = "main"
MAIN_VERSION_NAME = "Main"
@app.after_request
def graph_revision_headers(response):
    """Add the graph revision headers and turn a revision conflict into a 409.

    When lock_revision rejected a stale If-Match, the route's own response is
    replaced by {"error", "code": "graph_conflict", "revision"}. ETag and
    X-InLumen-Graph-Revision carry the revision whenever a graph session ran.
    """
    conflict = getattr(g, "graph_revision_conflict", None)
    if conflict is not None:
        response = jsonify({"error": "Graph changed in another session. Reload before editing.", "code": "graph_conflict", "revision": conflict})
        response.status_code = 409
    revision = getattr(g, "graph_revision", conflict)
    if revision is not None:
        response.headers["ETag"] = f'"{revision}"'
        response.headers["X-InLumen-Graph-Revision"] = str(revision)
    return response


@app.route('/health', methods=['GET'])
def health():
    """GET: check the Neo4j connection; 200 {"status": "ok"}, or 503 with code "unavailable".

    No authentication.
    """
    try:
        driver.verify_connectivity()
    except Exception as exc:
        return internal_error_response(exc, "Graph database unavailable", status_code=503, code="unavailable", status="unavailable")
    return jsonify({'status': 'ok'}), 200


def _label_exists(session, label_name: str) -> bool:
    result = session.run("CALL db.labels() YIELD label RETURN collect(label) AS labels").single()
    labels = result["labels"] if result and result["labels"] else []
    if label_name not in labels:
        return False
    # Scoped reads require both label tokens. A platform label may exist only
    # in another workspace; querying an unseen workspace token emits warnings
    # on every poll even though an empty result is expected.
    if label_name in _WORKSPACE_OWNED_LABELS:
        workspace_id = (
            session._workspace_id
            if isinstance(session, _WorkspaceQueryRunner)
            else current_workspace_id()
        )
        return _workspace_label(workspace_id) in labels
    return True


def _default_pipeline_version_name(session) -> str:
    if not _label_exists(session, "PIPELINE_VERSION"):
        return "Version 1"
    record = session.run("""
    MATCH (v:PIPELINE_VERSION)
    WHERE coalesce(v.is_main, false) = false
    RETURN count(v) AS version_count
    """).single()
    version_count = record["version_count"] if record else 0
    return f"Version {int(version_count) + 1}"


def _ensure_design_pipeline(session) -> str:
    """Return the uid of the workspace's design PIPELINE, creating it when missing.

    With several design pipelines, the one with the most steps, then the most
    recently updated, is used. A missing version or active version becomes Main.
    """
    record = session.run("""
    OPTIONAL MATCH (candidate:PIPELINE {status:'design'})
    OPTIONAL MATCH (candidate)-[:HAS_STEP]->(candidateStep:STEP)
    WITH candidate, count(candidateStep) AS step_count
    ORDER BY step_count DESC, candidate.updated_at DESC
    WITH collect(candidate)[0] AS candidate
    CALL {
      WITH candidate
      WITH candidate WHERE candidate IS NULL
      CREATE (p:PIPELINE {
          uid: randomUUID(),
          name: '',
          label: '',
          description: '',
          version: 'Main',
          active_version_uid: 'main',
          created_at: datetime(),
          updated_at: datetime(),
          status: 'design'
      })
      RETURN p

      UNION

      WITH candidate
      WITH candidate WHERE candidate IS NOT NULL
      SET candidate.version = CASE
            WHEN candidate.active_version_uid IS NULL THEN 'Main'
            ELSE coalesce(candidate.version, 'Main')
          END,
          candidate.active_version_uid = coalesce(candidate.active_version_uid, 'main'),
          candidate.updated_at = coalesce(candidate.updated_at, datetime())
      RETURN candidate AS p
    }
    RETURN p.uid AS pipeline_uid
    """).single()
    return record["pipeline_uid"]


def _file_refs_from_graph_node(flow_id: str, data: dict) -> list[dict]:
    """Return the unique file references of one canvas node.

    Reads ``file_buckets``, else ``files``; entries are file names or objects.
    The bucket defaults to the step's bucket, a role other than code or data is
    dropped, and snapshot fields are kept only when both are set.
    """
    raw_files = data.get("file_buckets") if isinstance(data.get("file_buckets"), list) else data.get("files")
    if not isinstance(raw_files, list):
        return []

    refs = []
    seen = set()
    default_bucket = node_bucket_name(flow_id)
    for item in raw_files:
        filename = ""
        bucket = default_bucket
        snapshot_bucket = ""
        snapshot_object = ""
        role = ""
        if isinstance(item, str):
            filename = item.strip()
        elif isinstance(item, dict):
            filename = str(item.get("filename") or item.get("name") or "").strip()
            bucket = str(item.get("bucket") or default_bucket).strip().lower()
            snapshot_bucket = str(item.get("snapshot_bucket") or "").strip().lower()
            snapshot_object = str(item.get("snapshot_object") or "").strip()
            candidate_role = str(item.get("role") or "").strip().lower()
            role = candidate_role if candidate_role in {"code", "data"} else ""
        if not filename:
            continue
        key = (filename, bucket)
        if key in seen:
            continue
        seen.add(key)
        file_ref = {"filename": filename, "bucket": bucket}
        if role:
            file_ref["role"] = role
        if snapshot_bucket and snapshot_object:
            file_ref["snapshot_bucket"] = snapshot_bucket
            file_ref["snapshot_object"] = snapshot_object
        refs.append(file_ref)
    return refs


def _parse_visible_graph(graph: dict) -> tuple[list[dict], list[dict]]:
    raw_nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    raw_edges = graph.get("edges") if isinstance(graph.get("edges"), list) else []

    nodes = []
    seen_node_ids = set()
    for raw_node in raw_nodes:
        if not isinstance(raw_node, dict):
            continue
        data = raw_node.get("data") if isinstance(raw_node.get("data"), dict) else raw_node
        flow_id = str(raw_node.get("id") or data.get("id") or "").strip()
        if not flow_id or flow_id in seen_node_ids:
            continue
        seen_node_ids.add(flow_id)

        files = _file_refs_from_graph_node(flow_id, data)
        props = step_properties(flow_id, raw_node, data, files)
        nodes.append({"props": props, "files": files})

    visible_ids = {node["props"]["flow_id"] for node in nodes}
    edges = flows_from_edges(raw_edges, visible_ids)
    return nodes, edges


def _clear_active_steps(session) -> list[str]:
    record = session.run("""
    MATCH (s:STEP)
    WHERE s.flow_id IS NOT NULL
    RETURN collect(toString(s.flow_id)) AS flow_ids
    """).single()
    flow_ids = record["flow_ids"] if record and record["flow_ids"] else []
    session.run("""
    MATCH (s:STEP)
    WHERE s.flow_id IS NOT NULL
    OPTIONAL MATCH (s)-[:HAS_FILE]->(f:FILE)
    WITH collect(DISTINCT s) AS steps, collect(DISTINCT f) AS files
    CALL {
      WITH files
      UNWIND files AS file
      WITH file WHERE file IS NOT NULL
      DETACH DELETE file
    }
    WITH steps
    UNWIND steps AS step
    DETACH DELETE step
    """)
    return flow_ids


def _deep_clear_workspace(session) -> dict[str, Any]:
    """Delete every persisted graph entity and return cleanup targets.

    Clear all is intentionally stronger than clearing the active canvas. In
    particular it must not leave the design PIPELINE node, its Main version,
    reusable pipelines, FILE nodes, or provenance entities behind.
    """
    step_record = session.run("""
    MATCH (step:STEP)
    WHERE step.flow_id IS NOT NULL
    RETURN collect(DISTINCT toString(step.flow_id)) AS flow_ids
    """).single()
    version_record = session.run("""
    MATCH (version:PIPELINE_VERSION)
    WHERE version.uid IS NOT NULL
    RETURN collect(DISTINCT toString(version.uid)) AS version_uids
    """).single()
    count_record = session.run("""
    MATCH (entity)
    RETURN count(entity) AS entity_count
    """).single()
    provenance_record = session.run("""
    MATCH (event:PROVENANCE_EVENT)
    RETURN count(event) AS provenance_event_count
    """).single()

    flow_ids = step_record["flow_ids"] if step_record and step_record["flow_ids"] else []
    version_uids = (
        version_record["version_uids"]
        if version_record and version_record["version_uids"]
        else []
    )
    entity_count = int(
        count_record["entity_count"]
        if count_record and count_record["entity_count"] is not None
        else 0
    )
    provenance_event_count = int(
        provenance_record["provenance_event_count"]
        if provenance_record and provenance_record["provenance_event_count"] is not None
        else 0
    )

    for version_uid in version_uids:
        _delete_version_file_snapshots(version_uid)

    session.run("""
    MATCH (entity)
    DETACH DELETE entity
    """).consume()
    return {
        "flow_ids": flow_ids,
        "version_uids": version_uids,
        "entity_count": entity_count,
        "provenance_event_count": provenance_event_count,
    }


def _sync_graph_to_session(
    session,
    graph: dict,
    version_name: str | None = None,
    active_version_uid: str | None = None,
    touch_pipeline_updated_at: bool = True,
) -> dict:
    """Make the STEP, FILE and FLOWS_TO records of the design pipeline match ``graph``.

    Steps not in ``graph`` are deleted with their files. Each visible step is
    merged on flow_id and its FILE nodes are created again; all connections are
    rebuilt. Also stores the graph settings and, when given, the version name
    and active version. Records no provenance event and touches no MinIO object.
    Returns counts, the pipeline uid and its updated_at.
    """
    nodes, edges = _parse_visible_graph(graph)
    pipeline_uid = _ensure_design_pipeline(session)
    settings = graph.get("settings") if isinstance(graph.get("settings"), dict) else {}
    settings_json = json.dumps(settings, ensure_ascii=False)

    if not nodes:
        # Empty canvas: delete every step and only update the pipeline node.
        deleted_ids = _clear_active_steps(session)
        record = session.run("""
        MATCH (p:PIPELINE {uid: $pipeline_uid})
        OPTIONAL MATCH (p)-[:HAS_VERSION]->(activeVersion:PIPELINE_VERSION {uid: $active_version_uid})
        SET p.updated_at = CASE
            WHEN $touch_pipeline_updated_at THEN datetime()
            ELSE p.updated_at
          END
        SET p.version = CASE WHEN $version_name IS NULL THEN p.version ELSE $version_name END
        SET p.active_version_uid = CASE
            WHEN $active_version_uid IS NULL THEN p.active_version_uid
            ELSE $active_version_uid
          END
        SET p.settings_json = $settings_json
        SET p.description = CASE
            WHEN $active_version_uid IS NULL THEN p.description
            ELSE coalesce(activeVersion.description, p.description, '')
          END
        RETURN toString(p.updated_at) AS updated_at
        """, pipeline_uid=pipeline_uid,
             version_name=version_name,
             active_version_uid=active_version_uid,
             touch_pipeline_updated_at=touch_pipeline_updated_at,
             settings_json=settings_json).single()
        return {
            "ok": True,
            "pipeline_uid": pipeline_uid,
            "updated_at": record["updated_at"] if record else None,
            "node_count": 0,
            "edge_count": 0,
            "deleted_step_flow_ids": deleted_ids,
        }

    visible_ids = {node["props"]["flow_id"] for node in nodes}
    # Steps that left the canvas are deleted with their FILE nodes.
    session.run("""
    MATCH (s:STEP)
    WHERE s.flow_id IS NOT NULL AND NOT toString(s.flow_id) IN $visible_ids
    OPTIONAL MATCH (s)-[:HAS_FILE]->(f:FILE)
    WITH collect(DISTINCT s) AS steps, collect(DISTINCT f) AS files
    CALL {
      WITH files
      UNWIND files AS file
      WITH file WHERE file IS NOT NULL
      DETACH DELETE file
    }
    WITH steps
    UNWIND steps AS step
    DETACH DELETE step
    """, visible_ids=list(visible_ids))

    for node in nodes:
        props = node["props"]
        files = node["files"]
        session.run("""
        MATCH (p:PIPELINE {uid: $pipeline_uid})
        MERGE (s:STEP {flow_id: $flow_id})
        ON CREATE SET s.uid = randomUUID()
        SET s += $props
        REMOVE s.source_config, s.source_config_json
        MERGE (p)-[:HAS_STEP]->(s)
        SET p.updated_at = CASE
            WHEN $touch_pipeline_updated_at THEN datetime()
            ELSE p.updated_at
          END
        RETURN s.flow_id AS flow_id
        """, pipeline_uid=pipeline_uid,
             flow_id=props["flow_id"],
             props=props,
             touch_pipeline_updated_at=touch_pipeline_updated_at)

        # The step's FILE nodes are deleted and created again from the canvas list.
        session.run("""
        MATCH (s:STEP {flow_id: $flow_id})
        OPTIONAL MATCH (s)-[:HAS_FILE]->(f:FILE)
        WITH collect(DISTINCT f) AS files
        CALL {
          WITH files
          UNWIND files AS file
          WITH file WHERE file IS NOT NULL
          DETACH DELETE file
        }
        """, flow_id=props["flow_id"])
        for file_ref in files:
            session.run("""
            MATCH (s:STEP {flow_id: $flow_id})
            MERGE (f:FILE {filename: $filename, bucket: $bucket})
            ON CREATE SET f.uid = randomUUID(), f.added_at = datetime()
            SET f.role = CASE WHEN $role = '' THEN f.role ELSE $role END,
                f.snapshot_bucket = $snapshot_bucket, f.snapshot_object = $snapshot_object
            MERGE (s)-[:HAS_FILE]->(f)
            """, flow_id=props["flow_id"], filename=file_ref["filename"], bucket=file_ref["bucket"], role=file_ref.get("role", ""), snapshot_bucket=file_ref.get("snapshot_bucket"), snapshot_object=file_ref.get("snapshot_object"))

    # All connections of the workspace are deleted and rebuilt from the canvas.
    session.run("""
    MATCH (:STEP)-[r:FLOWS_TO]->(:STEP)
    DELETE r
    """)

    for edge in edges:
        session.run("""
        MATCH (source:STEP {flow_id: $source})
        MATCH (target:STEP {flow_id: $target})
        MERGE (source)-[r:FLOWS_TO {
          source_port: $source_port,
          target_port: $target_port
        }]->(target)
        """, source=edge["source"], target=edge["target"],
             source_port=edge["source_port"], target_port=edge["target_port"])

    record = session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})
    OPTIONAL MATCH (p)-[:HAS_VERSION]->(activeVersion:PIPELINE_VERSION {uid: $active_version_uid})
    SET p.updated_at = CASE
        WHEN $touch_pipeline_updated_at THEN datetime()
        ELSE p.updated_at
      END
    SET p.version = CASE WHEN $version_name IS NULL THEN p.version ELSE $version_name END
    SET p.active_version_uid = CASE
        WHEN $active_version_uid IS NULL THEN p.active_version_uid
        ELSE $active_version_uid
      END
    SET p.settings_json = $settings_json
    SET p.description = CASE
        WHEN $active_version_uid IS NULL THEN p.description
        ELSE coalesce(activeVersion.description, p.description, '')
      END
    RETURN toString(p.updated_at) AS updated_at
    """, pipeline_uid=pipeline_uid,
         version_name=version_name,
         active_version_uid=active_version_uid,
         touch_pipeline_updated_at=touch_pipeline_updated_at,
         settings_json=settings_json).single()

    return {
        "ok": True,
        "pipeline_uid": pipeline_uid,
        "updated_at": record["updated_at"] if record else None,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "deleted_step_flow_ids": [],
    }


def _graph_with_metadata(graph: dict, updated_at: str | None = None) -> dict:
    graph_with_metadata = dict(graph) if isinstance(graph, dict) else {}
    if updated_at is not None:
        graph_with_metadata["updated_at"] = updated_at
    return graph_with_metadata


def _sync_version_graph_json_updated_at(
    session,
    version_uid: str,
    updated_at: str | None,
    graph: dict | None = None,
) -> None:
    if not updated_at:
        return

    if graph is None:
        record = session.run("""
        MATCH (v:PIPELINE_VERSION {uid: $version_uid})
        RETURN v.graph_json AS graph_json
        """, version_uid=version_uid).single()
        try:
            graph = json.loads((record["graph_json"] if record else None) or "{}")
        except Exception:
            graph = {}

    graph_with_metadata = _graph_with_metadata(graph if isinstance(graph, dict) else {}, updated_at)
    session.run("""
    MATCH (v:PIPELINE_VERSION {uid: $version_uid})
    SET v.graph_json = $graph_json
    """, version_uid=version_uid, graph_json=json.dumps(graph_with_metadata, ensure_ascii=False))


def _snapshot_object_name(version_uid: str, bucket: str, filename: str) -> str:
    return "/".join([
        quote(str(version_uid), safe=""),
        quote(str(bucket).lower(), safe=""),
        quote(str(filename), safe=""),
    ])


def _upload_bytes_to_minio(bucket: str, object_name: str, content: bytes) -> None:
    create_bucket(bucket_name=bucket)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("wb", delete=False) as temp_file:
            temp_file.write(content)
            temp_path = temp_file.name
        upload_object(bucket, object_name, temp_path)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)


def _copy_minio_object(source_bucket: str, source_name: str, target_bucket: str, target_name: str) -> None:
    if not bucket_belongs_to_workspace(source_bucket) or not bucket_belongs_to_workspace(target_bucket):
        raise PermissionError("File snapshots must remain within the current workspace")
    content = read_object_bytes(source_bucket, source_name)
    _upload_bytes_to_minio(target_bucket, target_name, content)


def _delete_version_file_snapshots(version_uid: str) -> None:
    prefix = f"{quote(str(version_uid), safe='')}/"
    try:
        objects = list_objects(
            bucket_name=version_snapshot_bucket(),
            prefix=prefix,
            recursive=True,
        )
        for obj in list(objects or []):
            object_name = getattr(obj, "object_name", None)
            if object_name:
                remove_object(version_snapshot_bucket(), object_name)
    except Exception as exc:
        LOGGER.warning("[neo4j_api.py] Could not clear version file snapshots: %s", mask_credentials(str(exc)))


def _iter_graph_file_entries(graph: dict):
    """Yield (file_list, index, item, file_ref) for every named file of every canvas node.

    ``file_list`` and ``index`` let the caller replace the entry in place.
    ``file_ref`` has filename, bucket, snapshot_bucket, snapshot_object and role
    (empty strings when unset).
    """
    raw_nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    for raw_node in raw_nodes:
        if not isinstance(raw_node, dict):
            continue
        data = raw_node.get("data") if isinstance(raw_node.get("data"), dict) else raw_node
        flow_id = str(raw_node.get("id") or data.get("id") or "").strip()
        if not flow_id:
            continue

        file_list = None
        if isinstance(data.get("file_buckets"), list):
            file_list = data["file_buckets"]
        elif isinstance(data.get("files"), list):
            file_list = data["files"]
        if file_list is None:
            continue

        default_bucket = node_bucket_name(flow_id)
        for index, item in enumerate(file_list):
            filename = ""
            bucket = default_bucket
            snapshot_bucket = ""
            snapshot_object = ""
            role = ""
            if isinstance(item, str):
                filename = item.strip()
            elif isinstance(item, dict):
                filename = str(item.get("filename") or item.get("name") or "").strip()
                bucket = str(item.get("bucket") or default_bucket).strip().lower()
                snapshot_bucket = str(item.get("snapshot_bucket") or "").strip().lower()
                snapshot_object = str(item.get("snapshot_object") or "").strip()
                candidate_role = str(item.get("role") or "").strip().lower()
                role = candidate_role if candidate_role in {"code", "data"} else ""
            if not filename:
                continue
            yield file_list, index, item, {
                "filename": filename,
                "bucket": bucket,
                "snapshot_bucket": snapshot_bucket,
                "snapshot_object": snapshot_object,
                "role": role,
            }


def _graph_file_references(graph: dict):
    """Yield (flow_id, step label, file_ref) for every named file of every canvas node."""
    raw_nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    for raw_node in raw_nodes:
        if not isinstance(raw_node, dict):
            continue
        data = raw_node.get("data") if isinstance(raw_node.get("data"), dict) else raw_node
        flow_id = str(raw_node.get("id") or data.get("id") or "").strip()
        label = str(data.get("label") or flow_id)
        for _, _, _, file_ref in _iter_graph_file_entries({"nodes": [raw_node]}):
            yield flow_id, label, file_ref


def _is_missing_object_error(exc: BaseException) -> bool:
    """True when a copy failed because the source object or bucket is not in this workspace."""
    if isinstance(exc, PermissionError):  # a bucket of another workspace
        return True
    return getattr(exc, "code", None) in MISSING_OBJECT_CODES


MAX_CHECKED_FILES = 500


class TooManyFilesToCheck(ValueError):
    """The graph names more files than one check reads."""


def _file_source(file_ref: dict) -> tuple[str, str]:
    """(bucket, object) that a version save copies a file from.

    The snapshot is used only when both its bucket and its object name are
    known; a half-filled snapshot pointer is not mixed with the step bucket.
    """
    if file_ref.get("snapshot_bucket") and file_ref.get("snapshot_object"):
        return file_ref["snapshot_bucket"], file_ref["snapshot_object"]
    return file_ref["bucket"], file_ref["filename"]


def _files_to_check(graph: dict):
    """Yield (flow_id, label, sub-pipeline label or "", file_ref) as a version save sees them.

    Works on a copy: snapshot pointers are filled in from each step's
    generated artifact (hydrate_reusable_file_references), as before a save.
    The files of the steps inside a resolved sub-pipeline reference are
    included, with the label of the sub-pipeline step.
    """
    graph = hydrate_reusable_file_references(copy.deepcopy(graph) if isinstance(graph, dict) else {})
    for flow_id, label, file_ref in _graph_file_references(graph):
        yield flow_id, label, "", file_ref
    for raw_node in graph.get("nodes") if isinstance(graph.get("nodes"), list) else []:
        data = raw_node.get("data") if isinstance(raw_node, dict) and isinstance(raw_node.get("data"), dict) else {}
        subpipeline = data.get("subpipeline") if isinstance(data.get("subpipeline"), dict) else {}
        resolved = subpipeline.get("resolved_graph")
        if not isinstance(resolved, dict):
            continue
        outer = str(data.get("label") or raw_node.get("id") or "")
        for flow_id, label, file_ref in _graph_file_references(hydrate_reusable_file_references(resolved)):
            yield flow_id, label, outer, file_ref


def _missing_graph_files(graph: dict) -> list[dict]:
    """The files of ``graph`` that are not in this workspace's file storage.

    Each file is looked up where a version save reads it (_file_source,
    after the same filling-in of snapshot pointers). Returns
    ``[{"node_id", "label", "filename", "bucket", "default_bucket"}]`` in graph
    order, plus ``"subpipeline"`` for a file inside a sub-pipeline reference;
    ``default_bucket`` is true when the bucket is the step's own bucket, which
    is what a reference without a bucket resolves to. Raises
    TooManyFilesToCheck above MAX_CHECKED_FILES files; other storage errors
    are raised.
    """
    entries = list(_files_to_check(graph))
    if len(entries) > MAX_CHECKED_FILES:
        raise TooManyFilesToCheck(
            f"The design names {len(entries)} files; at most {MAX_CHECKED_FILES} can be checked at once."
        )
    missing = []
    for flow_id, label, outer, file_ref in entries:
        bucket, name = _file_source(file_ref)
        if not bucket_belongs_to_workspace(bucket) or not object_exists(bucket, name):
            item = {
                "node_id": flow_id,
                "label": label,
                "filename": file_ref["filename"],
                "bucket": file_ref["bucket"],
                "default_bucket": file_ref["bucket"] == node_bucket_name(flow_id),
            }
            if outer:
                item["subpipeline"] = outer
            missing.append(item)
    return missing


def _count_graph_files(graph: dict) -> int:
    return sum(1 for _ in _iter_graph_file_entries(graph))


def _count_graph_files_from_json(graph_json: str | None) -> int:
    if not graph_json:
        return 0
    try:
        graph = json.loads(graph_json)
    except Exception:
        return 0
    return _count_graph_files(graph) if isinstance(graph, dict) else 0


def _set_file_entry_snapshot(file_list: list, index: int, item, file_ref: dict, snapshot_object: str) -> None:
    snapshot_fields = {
        "filename": file_ref["filename"],
        "bucket": file_ref["bucket"],
        "snapshot_bucket": version_snapshot_bucket(),
        "snapshot_object": snapshot_object,
    }
    if isinstance(item, dict):
        item.update(snapshot_fields)
        return
    file_list[index] = snapshot_fields


def _snapshot_version_files(version_uid: str, graph: dict) -> list[dict]:
    """Copy every file of ``graph`` to a new object in the version snapshot bucket.

    Rewrites the file entries of ``graph`` in place to point at the copies. Each
    call uses a new object name suffix, so earlier snapshots stay unchanged.
    Raises RuntimeError at the first failed copy; copies made before it remain.
    """
    hydrate_reusable_file_references(graph)
    snapshots = []
    # Publish new immutable snapshots before replacing the version metadata.
    snapshot_generation = uuid.uuid4().hex
    for file_list, index, item, file_ref in _iter_graph_file_entries(graph):
        snapshot_object = _snapshot_object_name(version_uid, file_ref["bucket"], file_ref["filename"]) + "." + snapshot_generation
        snapshot = {
            "filename": file_ref["filename"],
            "bucket": file_ref["bucket"],
            "snapshot_bucket": version_snapshot_bucket(),
            "snapshot_object": snapshot_object,
        }
        try:
            _copy_minio_object(
                *_file_source(file_ref),
                version_snapshot_bucket(),
                snapshot_object,
            )
            _set_file_entry_snapshot(file_list, index, item, file_ref, snapshot_object)
            snapshot["status"] = "ok"
        except Exception as exc:
            LOGGER.warning("[neo4j_api.py] Could not snapshot file object %s in bucket %s: %s", file_ref.get("filename"), file_ref.get("bucket"), mask_credentials(str(exc)))
            snapshot["status"] = "missing"
            snapshot["error"] = str(exc)
            if _is_missing_object_error(exc):
                # The file is not in this workspace's storage, for example a
                # reference from a Project JSON of another installation. That
                # is a fault of the data, not of the server.
                step = next(
                    (label for _, label, ref in _graph_file_references(graph)
                     if (ref["filename"], ref["bucket"]) == (file_ref["filename"], file_ref["bucket"])),
                    file_ref["bucket"],
                )
                raise UpstreamRejected(
                    422,
                    f"Version was not saved: the file {file_ref['filename']} of step {step} is not in the file "
                    "storage of this installation. Remove the file from the step, or upload it again.",
                ) from exc
            raise RuntimeError("Version was not saved because a file snapshot could not be copied") from exc
        snapshots.append(snapshot)
    return snapshots


def _restore_version_file_snapshots(graph: dict) -> list[dict]:
    """Copy each file snapshot of ``graph`` back to its step bucket.

    A failed copy is logged and reported with status "missing"; nothing is raised.
    """
    restored = []
    for _, _, _, file_ref in _iter_graph_file_entries(graph):
        snapshot_bucket = file_ref.get("snapshot_bucket")
        snapshot_object = file_ref.get("snapshot_object")
        if not snapshot_bucket or not snapshot_object:
            continue
        result = {
            "filename": file_ref["filename"],
            "bucket": file_ref["bucket"],
            "snapshot_bucket": snapshot_bucket,
            "snapshot_object": snapshot_object,
        }
        try:
            _copy_minio_object(
                snapshot_bucket,
                snapshot_object,
                file_ref["bucket"],
                file_ref["filename"],
            )
            result["status"] = "ok"
        except Exception as exc:
            LOGGER.warning("[neo4j_api.py] Could not restore file snapshot %s in bucket %s: %s", file_ref.get("filename"), file_ref.get("bucket"), mask_credentials(str(exc)))
            result["status"] = "missing"
            # The exception text (storage address, library message) stays in the log.
            result["error"] = "The file snapshot could not be copied back."
        restored.append(result)
    return restored


def _upsert_main_pipeline_version(
    session,
    pipeline_uid: str,
    graph: dict,
    updated_at: str | None = None,
    description: str | None = None,
) -> dict | None:
    """Store ``graph`` as the Main version and make Main the active version.

    Copies the files to new MinIO snapshots first (RuntimeError when one copy
    fails). ``description`` None keeps Main's description. Returns the version
    fields, or None when the pipeline does not exist.
    """
    graph_with_metadata = _graph_with_metadata(graph, updated_at)
    snapshots = _snapshot_version_files(MAIN_VERSION_UID, graph_with_metadata)
    nodes = graph_with_metadata.get("nodes") if isinstance(graph_with_metadata.get("nodes"), list) else []
    edges = graph_with_metadata.get("edges") if isinstance(graph_with_metadata.get("edges"), list) else []
    file_count = _count_graph_files(graph_with_metadata)
    graph_json = json.dumps(graph_with_metadata, ensure_ascii=False)
    file_snapshots_json = json.dumps(snapshots, ensure_ascii=False)
    record = session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})
    MERGE (v:PIPELINE_VERSION {uid: $main_uid})
    ON CREATE SET v.created_at = datetime()
    SET v.name = $main_name,
        v.version = $main_name,
        v.version_index = 0,
        v.is_main = true,
        v.node_count = $node_count,
        v.edge_count = $edge_count,
        v.file_count = $file_count,
        v.description = CASE
          WHEN $description IS NULL THEN coalesce(v.description, '')
          ELSE $description
        END,
        v.graph_json = $graph_json,
        v.file_snapshots_json = $file_snapshots_json,
        v.updated_at = datetime()
    MERGE (p)-[:HAS_VERSION]->(v)
    SET p.version = $main_name,
        p.description = v.description,
        p.active_version_uid = $main_uid,
        p.updated_at = datetime()
    RETURN
      v.uid AS uid,
      v.name AS name,
      v.version AS version,
      v.version_index AS version_index,
      v.is_main AS is_main,
      v.node_count AS node_count,
      v.edge_count AS edge_count,
      v.file_count AS file_count,
      v.description AS description,
      toString(v.created_at) AS created_at,
      toString(v.updated_at) AS updated_at,
      toString(p.updated_at) AS pipeline_updated_at
    """, pipeline_uid=pipeline_uid,
         main_uid=MAIN_VERSION_UID,
         main_name=MAIN_VERSION_NAME,
         node_count=len(nodes),
         edge_count=len(edges),
         file_count=file_count,
         description=description,
         graph_json=graph_json,
         file_snapshots_json=file_snapshots_json).single()
    if record:
        _sync_version_graph_json_updated_at(
            session,
            MAIN_VERSION_UID,
            record["updated_at"],
            graph_with_metadata,
        )
    return record.data() if record else None


def _upsert_pipeline_version_snapshot(
    session,
    pipeline_uid: str,
    version_uid: str,
    version_name: str,
    graph: dict,
    updated_at: str | None = None,
) -> dict | None:
    """Store ``graph`` in an existing saved version and make it the active version.

    Main is passed to _upsert_main_pipeline_version. Copies the files to new
    MinIO snapshots first. Returns None when the version does not belong to the
    design pipeline.
    """
    if version_uid == MAIN_VERSION_UID:
        return _upsert_main_pipeline_version(session, pipeline_uid, graph, updated_at)

    graph_with_metadata = _graph_with_metadata(graph, updated_at)
    snapshots = _snapshot_version_files(version_uid, graph_with_metadata)
    nodes = graph_with_metadata.get("nodes") if isinstance(graph_with_metadata.get("nodes"), list) else []
    edges = graph_with_metadata.get("edges") if isinstance(graph_with_metadata.get("edges"), list) else []
    file_count = _count_graph_files(graph_with_metadata)
    graph_json = json.dumps(graph_with_metadata, ensure_ascii=False)
    file_snapshots_json = json.dumps(snapshots, ensure_ascii=False)

    record = session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid, status: 'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
    SET v.name = $version_name,
        v.version = $version_name,
        v.is_main = false,
        v.node_count = $node_count,
        v.edge_count = $edge_count,
        v.file_count = $file_count,
        v.graph_json = $graph_json,
        v.file_snapshots_json = $file_snapshots_json,
        v.updated_at = datetime()
    MERGE (p)-[:HAS_VERSION]->(v)
    SET p.version = $version_name,
        p.description = coalesce(v.description, p.description, ''),
        p.active_version_uid = $version_uid,
        p.updated_at = datetime()
    RETURN
      v.uid AS uid,
      v.name AS name,
      v.version AS version,
      v.version_index AS version_index,
      v.is_main AS is_main,
      v.node_count AS node_count,
      v.edge_count AS edge_count,
      v.file_count AS file_count,
      v.description AS description,
      toString(v.created_at) AS created_at,
      toString(v.updated_at) AS updated_at,
      toString(p.updated_at) AS pipeline_updated_at
    """, pipeline_uid=pipeline_uid,
         version_uid=version_uid,
         version_name=version_name,
         node_count=len(nodes),
         edge_count=len(edges),
         file_count=file_count,
         graph_json=graph_json,
         file_snapshots_json=file_snapshots_json).single()
    if record:
        _sync_version_graph_json_updated_at(
            session,
            version_uid,
            record["updated_at"],
            graph_with_metadata,
        )
    return record.data() if record else None


def _empty_pipeline_graph(updated_at: str | None = None) -> dict:
    graph = {
        "nodes": [],
        "edges": [],
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    }
    if updated_at is not None:
        graph["updated_at"] = updated_at
    return graph


def _json_details(details: Any) -> str:
    try:
        return json.dumps(details or {}, ensure_ascii=False, default=str)
    except Exception:
        return json.dumps({"details": str(details)}, ensure_ascii=False)


def _short_text(value: Any, limit: int = 4000) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _provenance_graph_snapshot(session, pipeline_uid: str) -> dict:
    """Return a short summary of the live steps and connections for a provenance event.

    Keeps at most 60 nodes and 120 edges, with labels cut to 80 characters;
    ``truncated`` says whether some were left out.
    """
    node_records = list(session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})-[:HAS_STEP]->(step:STEP)
    RETURN
      toString(step.flow_id) AS id,
      coalesce(step.label, '') AS label,
      coalesce(step.type, 'task') AS type,
      coalesce(step.x, 0.0) AS x,
      coalesce(step.y, 0.0) AS y
    ORDER BY
      CASE WHEN toString(step.flow_id) =~ '^[0-9]+$' THEN toInteger(step.flow_id) ELSE 2147483647 END,
      toString(step.flow_id)
    """, pipeline_uid=pipeline_uid))
    edge_records = list(session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})-[:HAS_STEP]->(source:STEP)-[r:FLOWS_TO]->(target:STEP)
    WHERE (p)-[:HAS_STEP]->(target)
    RETURN toString(source.flow_id) AS source,
           toString(target.flow_id) AS target,
           coalesce(r.source_port, '') AS source_port,
           coalesce(r.target_port, '') AS target_port
    ORDER BY source, target, source_port, target_port
    """, pipeline_uid=pipeline_uid))

    node_limit = 60
    edge_limit = 120
    return {
        "node_count": len(node_records),
        "edge_count": len(edge_records),
        "nodes": [
            {
                "id": record["id"],
                "label": _short_text(record["label"], 80),
                "type": normalize_step_type(record["type"]),
                "x": float(record["x"] or 0.0),
                "y": float(record["y"] or 0.0),
            }
            for record in node_records[:node_limit]
        ],
        "edges": [
            {
                "source": record["source"],
                "target": record["target"],
                "source_port": record["source_port"],
                "target_port": record["target_port"],
            }
            for record in edge_records[:edge_limit]
        ],
        "truncated": len(node_records) > node_limit or len(edge_records) > edge_limit,
    }


def _provenance_graph_snapshot_from_graph(graph: dict) -> dict:
    """Build the summary of _provenance_graph_snapshot from a canvas graph document."""
    nodes, edges = _parse_visible_graph(graph)
    node_limit = 60
    edge_limit = 120
    return {
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": [
            {
                "id": node["props"]["flow_id"],
                "label": _short_text(node["props"].get("label"), 80),
                "type": node["props"].get("type", "task"),
                "x": float(node["props"].get("x") or 0.0),
                "y": float(node["props"].get("y") or 0.0),
            }
            for node in nodes[:node_limit]
        ],
        "edges": [
            {
                "source": edge["source"],
                "target": edge["target"],
                "source_port": edge["source_port"],
                "target_port": edge["target_port"],
            }
            for edge in edges[:edge_limit]
        ],
        "truncated": len(nodes) > node_limit or len(edges) > edge_limit,
    }


def _active_pipeline_version(session, version_uid: str | None = None, version_name: str | None = None) -> dict:
    """Return the design pipeline's uid and names with the version to attach events to.

    ``version_uid`` and ``version_name`` override the active version. Creates the
    design pipeline when it is missing.
    """
    pipeline_uid = _ensure_design_pipeline(session)
    record = session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})
    OPTIONAL MATCH (p)-[:HAS_VERSION]->(activeVersion:PIPELINE_VERSION {uid: coalesce(p.active_version_uid, $main_uid)})
    RETURN
      p.uid AS pipeline_uid,
      coalesce(p.name, p.label, '') AS pipeline_name,
      coalesce(p.label, p.name, '') AS pipeline_label,
      coalesce(p.active_version_uid, $main_uid) AS active_version_uid,
      CASE
        WHEN coalesce(p.active_version_uid, $main_uid) = $main_uid THEN $main_name
        ELSE coalesce(activeVersion.name, p.version, $main_name)
      END AS active_version_name
    """, pipeline_uid=pipeline_uid,
         main_uid=MAIN_VERSION_UID,
         main_name=MAIN_VERSION_NAME).single()
    resolved_uid = (version_uid or (record["active_version_uid"] if record else MAIN_VERSION_UID) or MAIN_VERSION_UID)
    resolved_name = version_name or (
        MAIN_VERSION_NAME
        if resolved_uid == MAIN_VERSION_UID
        else (record["active_version_name"] if record else MAIN_VERSION_NAME)
    )
    return {
        "pipeline_uid": pipeline_uid,
        "pipeline_name": record["pipeline_name"] if record else "",
        "pipeline_label": record["pipeline_label"] if record else "",
        "version_uid": str(resolved_uid),
        "version_name": str(resolved_name or MAIN_VERSION_NAME),
    }


def _record_provenance_event(
    session,
    action: str,
    actor: str,
    summary: str,
    details: Any = None,
    *,
    version_uid: str | None = None,
    version_name: str | None = None,
    tool_call_id: str | None = None,
) -> None:
    """Create a PROVENANCE_EVENT linked to the design pipeline and to a version.

    The version is ``version_uid`` or the active one, and is created when
    missing. A summary of the live graph is added to the details as
    ``graph_snapshot``.
    """
    context = _active_pipeline_version(session, version_uid, version_name)
    if isinstance(details, dict):
        event_details = dict(details)
    elif details is None:
        event_details = {}
    else:
        event_details = {"details": details}
    event_details["graph_snapshot"] = _provenance_graph_snapshot(
        session,
        context["pipeline_uid"],
    )
    details_json = _json_details(event_details)
    session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})
    MERGE (v:PIPELINE_VERSION {uid: $version_uid})
    ON CREATE SET v.created_at = datetime(),
                  v.version_index = CASE WHEN $version_uid = $main_uid THEN 0 ELSE null END,
                  v.is_main = CASE WHEN $version_uid = $main_uid THEN true ELSE false END
    SET v.name = CASE
          WHEN $version_uid = $main_uid THEN $main_name
          ELSE coalesce(v.name, $version_name)
        END,
        v.version = CASE
          WHEN $version_uid = $main_uid THEN $main_name
          ELSE coalesce(v.version, $version_name)
        END,
        v.updated_at = coalesce(v.updated_at, datetime())
    MERGE (p)-[:HAS_VERSION]->(v)
    CREATE (event:PROVENANCE_EVENT {
      uid: randomUUID(),
      pipeline_uid: $pipeline_uid,
      version_uid: $version_uid,
      version_name: $version_name,
      actor: $actor,
      action: $action,
      summary: $summary,
      details_json: $details_json,
      tool_call_id: $tool_call_id,
      created_at: datetime()
    })
    MERGE (p)-[:HAS_PROVENANCE]->(event)
    MERGE (v)-[:HAS_PROVENANCE]->(event)
    """, pipeline_uid=context["pipeline_uid"],
         tool_call_id=tool_call_id or None,
         version_uid=context["version_uid"],
         version_name=context["version_name"],
         main_uid=MAIN_VERSION_UID,
         main_name=MAIN_VERSION_NAME,
         actor=str(actor or "system"),
         action=str(action or "change"),
         summary=str(summary or "Pipeline graph was modified."),
         details_json=details_json)


_CALL_FIELDS = {"tool", "tool_call_id", "status", "error", "arguments"}


def _tool_call_summary(tool: str, operations: dict, details: dict | None = None) -> str:
    """One sentence per fact: what the call wrote, whether it was undone, whether it failed."""
    details = details or {}
    parts = ", ".join(f"{count} {name}" for name, count in operations.items())
    summary = f"Agent called tool '{tool}' once; " + (
        f"it performed {parts}." if parts else "it made no graph write."
    )
    if details.get("rolled_back"):
        summary += " The call was rejected and the graph was put back as it was."
    if details.get("status") == "failed":
        summary += f" The call failed: {_short_text(details.get('error'), 300)}"
    return summary


def _record_agent_tool_call(session, query_type: str, context: dict, results: Any) -> None:
    """Record an agent graph write as part of the tool call that made it.

    A tool call that performs several writes (create_steps, a connect_steps
    list) is ONE provenance event: the first write creates it and every later
    write of the same call is counted on it.
    """
    tool = context.get("tool") or str(query_type)
    tool_call_id = context.get("tool_call_id") or ""
    if tool_call_id and not results:
        return  # the write matched nothing, so the tool call did not perform it
    shared = {key: value for key, value in context.items() if key not in _CALL_FIELDS}
    existing = None
    if tool_call_id:
        existing = session.run("""
        MATCH (event:PROVENANCE_EVENT {tool_call_id: $tool_call_id})
        RETURN event.uid AS uid, event.pipeline_uid AS pipeline_uid, event.details_json AS details_json
        LIMIT 1
        """, tool_call_id=tool_call_id).single()
    if existing is None:
        operations = {str(query_type): 1}
        details = {**shared, "result": _short_text(results, 2000)}
        if tool_call_id:
            details = {"tool": tool, "tool_calls": 1, "operations": operations, **details}
        else:
            details = {"query_type": query_type, **details}
        _record_provenance_event(
            session,
            tool,
            "agent",
            _tool_call_summary(tool, operations) if tool_call_id
            else f"Agent executed pipeline operation '{query_type}'.",
            details,
            tool_call_id=tool_call_id,
        )
        return
    try:
        details = json.loads(existing["details_json"] or "{}")
    except (TypeError, ValueError):
        details = {}
    operations = details.get("operations") if isinstance(details.get("operations"), dict) else {}
    operations[str(query_type)] = int(operations.get(str(query_type)) or 0) + 1
    details["operations"] = operations
    details["result"] = _short_text(f"{details.get('result') or ''}\n{results}", 4000)
    details["graph_snapshot"] = _provenance_graph_snapshot(session, existing["pipeline_uid"])
    session.run("""
    MATCH (event:PROVENANCE_EVENT {uid: $uid})
    SET event.summary = $summary, event.details_json = $details_json
    """, uid=existing["uid"], summary=_tool_call_summary(tool, operations, details),
         details_json=_json_details(details))


def _mark_agent_tool_call_rolled_back(session, context: dict) -> None:
    """Say on a tool call's event that the graph was put back afterwards."""
    tool_call_id = context.get("tool_call_id") or ""
    existing = session.run("""
    MATCH (event:PROVENANCE_EVENT {tool_call_id: $tool_call_id})
    RETURN event.uid AS uid, event.pipeline_uid AS pipeline_uid, event.details_json AS details_json
    LIMIT 1
    """, tool_call_id=tool_call_id).single() if tool_call_id else None
    if existing is None:
        return
    try:
        details = json.loads(existing["details_json"] or "{}")
    except (TypeError, ValueError):
        details = {}
    operations = details.get("operations") if isinstance(details.get("operations"), dict) else {}
    details["rolled_back"] = True
    details["graph_snapshot"] = _provenance_graph_snapshot(session, existing["pipeline_uid"])
    session.run("""
    MATCH (event:PROVENANCE_EVENT {uid: $uid})
    SET event.summary = $summary, event.details_json = $details_json
    """, uid=existing["uid"],
         summary=_tool_call_summary(context.get("tool") or "tool", operations, details),
         details_json=_json_details(details))


def _record_applied_preview_tool_calls(session, recorded: Any) -> None:
    """Add the tool calls of an accepted preview turn to the pipeline's history.

    A preview turn runs on a temporary copy of the graph that is deleted when
    the turn ends, so its calls are kept with the proposal and written here,
    in order, once the user applies it. A discarded proposal leaves no trace.
    """
    if not isinstance(recorded, dict) or not isinstance(recorded.get("calls"), list):
        return
    shared = {
        "user_query": _short_text(recorded.get("user_query"), 2000),
        "session_id": _short_text(recorded.get("session_id"), 120),
    }
    for call in recorded["calls"][:60]:
        if not isinstance(call, dict):
            continue
        tool = _short_text(call.get("tool"), 80) or "tool"
        operations = {
            _short_text(name, 80): int(count)
            for name, count in (call.get("operations") or {}).items()
            if isinstance(count, int)
        } if isinstance(call.get("operations"), dict) else {}
        details = {
            "tool": tool, "tool_calls": 1, "operations": operations,
            "status": "failed" if call.get("status") == "failed" else "completed",
            "arguments": _short_text(call.get("arguments"), 2000),
            "from_preview": True,
            **shared,
        }
        if call.get("error"):
            details["error"] = _short_text(call.get("error"), 600)
        if call.get("rolled_back"):
            details["rolled_back"] = True
        _record_provenance_event(
            session, tool, "agent",
            _tool_call_summary(tool, operations, details) + " Made in a preview that the user applied.",
            details,
        )


def _finish_agent_tool_call(session, context: dict) -> None:
    """Record the outcome of one agent tool call.

    Every call the agent makes is one provenance event, also a call that only
    read the graph, a call that failed, and a repeat of an earlier call. A call
    that wrote to the graph already has its event; any other gets one here.
    """
    tool = context.get("tool") or "tool"
    tool_call_id = context.get("tool_call_id") or ""
    if not tool_call_id:
        return
    outcome = {
        "status": context.get("status") or "completed",
        "arguments": context.get("arguments") or "",
    }
    if context.get("error"):
        outcome["error"] = context["error"]
    existing = session.run("""
    MATCH (event:PROVENANCE_EVENT {tool_call_id: $tool_call_id})
    RETURN event.uid AS uid, event.pipeline_uid AS pipeline_uid, event.details_json AS details_json
    LIMIT 1
    """, tool_call_id=tool_call_id).single()
    if existing is None:
        shared = {key: value for key, value in context.items() if key not in _CALL_FIELDS}
        details = {"tool": tool, "tool_calls": 1, "operations": {}, **outcome, **shared}
        _record_provenance_event(
            session, tool, "agent", _tool_call_summary(tool, {}, details), details,
            tool_call_id=tool_call_id,
        )
        return
    try:
        details = json.loads(existing["details_json"] or "{}")
    except (TypeError, ValueError):
        details = {}
    details.update(outcome)
    operations = details.get("operations") if isinstance(details.get("operations"), dict) else {}
    session.run("""
    MATCH (event:PROVENANCE_EVENT {uid: $uid})
    SET event.summary = $summary, event.details_json = $details_json
    """, uid=existing["uid"], summary=_tool_call_summary(tool, operations, details),
         details_json=_json_details(details))


def _copy_provenance_to_version(session, source_version_uid: str, target_version_uid: str) -> None:
    if not source_version_uid or not target_version_uid or source_version_uid == target_version_uid:
        return
    session.run("""
    MATCH (source:PIPELINE_VERSION {uid: $source_version_uid})
    MATCH (target:PIPELINE_VERSION {uid: $target_version_uid})
    OPTIONAL MATCH (source)-[:HAS_PROVENANCE]->(event:PROVENANCE_EVENT)
    WITH target, collect(event) AS events
    FOREACH (event IN events |
      MERGE (target)-[:HAS_PROVENANCE]->(event)
    )
    """, source_version_uid=source_version_uid, target_version_uid=target_version_uid)


def _event_details(record) -> dict:
    raw = record["details_json"] if record and record["details_json"] else "{}"
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {"details": value}
    except Exception:
        return {"details": raw}


def _mutation_query_type(query_type: str | None) -> bool:
    return str(query_type or "") in AGENT_WRITE_QUERY_TYPES


def _provenance_context_from_payload(data: dict) -> dict:
    context = data.get("provenance_context")
    if not isinstance(context, dict):
        return {}
    return {
        "user_query": _short_text(context.get("user_query"), 2000),
        "session_id": _short_text(context.get("session_id"), 120),
        "tool": _short_text(context.get("tool"), 80),
        "tool_call_id": _short_text(context.get("tool_call_id"), 80),
        "status": _short_text(context.get("status"), 20),
        "error": _short_text(context.get("error"), 600),
        "arguments": _short_text(context.get("arguments"), 2000),
    }


@app.route('/neo4j_add_node', methods=['POST'])
@require_auth
def neo4j_add_node():
    """POST: create a STEP in the design pipeline from the body's ``properties``.

    Creates the design PIPELINE when none exists. Secret parameter values are
    removed before the step is stored. Records a "node_created" provenance event
    and returns the stored step properties; errors give 500 in the error JSON.
    """
    LOGGER.debug("[neo4j_api.py] Received query to add STEP node in Neo4j.")
    data = request.json or {}
    properties = data.get("properties", {}) or {}
    step_type = normalize_step_type(properties.get("type"))
    # Set default properties:
    properties["type"] = step_type
    properties.setdefault("label", properties.get("label", ""))
    properties.setdefault("description", properties.get("description", ""))
    properties.setdefault("flow_id", properties.get("flow_id"))
    # Accept x and y, or position: {x, y}.
    if "position" in properties and isinstance(properties["position"], dict):
        properties.setdefault("x", properties["position"].get("x", 0))
        properties.setdefault("y", properties["position"].get("y", 0))
        properties.pop("position", None)
    properties.setdefault("x", 0)
    properties.setdefault("y", 0)
    properties["ports_json"] = ports_json(properties.pop("ports", None), step_type)
    param_obj = properties.pop("param", {})
    secret_param_keys = with_plugin_secret_keys(
        properties.pop("secret_params", None), properties.get("template_label"), param_obj
    )
    param_obj = without_secret_param_values(param_obj, secret_param_keys)
    properties["param_json"] = json.dumps(
        param_obj,
        ensure_ascii=False,
        sort_keys=True,
    )
    properties["secret_params_json"] = secret_params_json(
        secret_param_keys,
        param_obj,
    )
    normalize_definition_properties(properties)
    # Normalize to floats (Neo4j-friendly)
    try:
        properties["x"] = float(properties.get("x", 0) or 0)
    except Exception:
        properties["x"] = 0.0
    try:
        properties["y"] = float(properties.get("y", 0) or 0)
    except Exception:
        properties["y"] = 0.0
    if step_type == "destination":
        properties.setdefault("content", "")
    properties.setdefault("has_files", "no")
    query = """
    WITH $props AS props
    OPTIONAL MATCH (candidate:PIPELINE {status:'design'})
    OPTIONAL MATCH (candidate)-[:HAS_STEP]->(candidateStep:STEP)
    WITH props, candidate, count(candidateStep) AS step_count
    ORDER BY step_count DESC, candidate.updated_at DESC
    WITH props, collect(candidate)[0] AS candidate
    CALL {
      WITH props, candidate
      WITH props, candidate
      WHERE candidate IS NULL
      CREATE (p:PIPELINE {
          uid:        randomUUID(),
          name:       '',
          label:       '',
          description: '',
          version:    'Main',
          active_version_uid: 'main',
          created_at: datetime(),
          updated_at: datetime(),
          status:     'design'
      })
      RETURN p

      UNION

      WITH props, candidate
      WITH props, candidate
      WHERE candidate IS NOT NULL
      SET candidate.updated_at = datetime()
      RETURN candidate AS p
    }

    WITH props, p
    CREATE (n:STEP)
    SET n += props
    SET n.uid = randomUUID()
    MERGE (p)-[:HAS_STEP]->(n)
    SET p.updated_at = datetime()
    RETURN n, p
    """
    try:
        with driver.session() as session:
            result = session.run(query, {"props": properties})
            record = result.single()
            if record:
                step = record["n"]._properties
                _record_provenance_event(
                    session,
                    "node_created",
                    "manual",
                    f"Created {step.get('type', 'task')} step '{step.get('label', '')}'.",
                    {
                        "flow_id": step.get("flow_id"),
                        "label": step.get("label"),
                        "type": step.get("type"),
                        "description": step.get("description"),
                    },
                )
            return jsonify(record["n"]._properties), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.get('/neo4j_resolve_file')
@require_auth
def neo4j_resolve_file():
    """GET: return the MinIO bucket and object that hold a step file.

    Query args ``container_id`` (a step flow_id or a bucket name of this
    workspace) and ``filename``. Returns the FILE node's snapshot location when
    it has one, else the bucket and the file name. 404 for a bucket of another
    workspace.
    """
    container = str(request.args.get("container_id") or "")
    filename = str(request.args.get("filename") or "")
    bucket = node_bucket_name(container)
    if container.startswith(("files-", "pipeline-snapshots-", "pipeline-version-file-snapshots")):
        if not bucket_belongs_to_workspace(container):
            return jsonify({"error": "File was not found"}), 404
        bucket = container
    with driver.session() as session:
        record = session.run("""
            MATCH (f:FILE {filename:$filename})
            WHERE f.bucket=$bucket OR f.bucket=$container
            RETURN f.snapshot_bucket AS bucket, f.snapshot_object AS object LIMIT 1
        """, filename=filename, bucket=bucket, container=container).single()
    return jsonify({"bucket": (record["bucket"] if record else None) or bucket, "object": (record["object"] if record else None) or filename})


@app.route('/neo4j_add_file', methods=['POST'])
@require_auth
def neo4j_add_file():
    """POST: link a FILE node to the step ``flow_id`` of the body's ``properties``.

    The FILE is merged on ``filename`` and the step's bucket, its snapshot
    location is cleared, and ``role`` (code or data) is set when given. Updates
    the pipeline's updated_at, records a "file_added" event and returns the step
    properties. The MinIO object is not touched.
    """
    LOGGER.debug("[neo4j_api.py] Received query to add/update FILE node in Neo4j.")
    data = request.json or {}
    properties = data.get("properties", {}) or {}
    # TODO: Match the STEP node by uid instead of flow_id (the canvas sends flow_id).
    flow_id = str(properties.get("flow_id") or "")
    filename = str(properties.get("filename") or "")
    role = str(properties.get("role") or "").strip().lower()
    if role not in {"code", "data"}:
        role = ""
    bucket = node_bucket_name(flow_id)
    query = """
    MATCH (n:STEP {flow_id: $flow_id})
    OPTIONAL MATCH (p:PIPELINE)-[:HAS_STEP]->(n)
    SET p.updated_at = datetime()
    MERGE (f:FILE {
      filename: $filename,
      bucket: $bucket
    })
    SET f.added_at = datetime(), f.snapshot_bucket = null, f.snapshot_object = null
    SET f.uid = randomUUID()
    SET f.role = CASE WHEN $role = '' THEN f.role ELSE $role END
    MERGE (n)-[:HAS_FILE]->(f)
    RETURN n
    """
    try:
        with driver.session() as session:
            result = session.run(query, {"flow_id": flow_id, "filename": filename, "role": role, "bucket": bucket})
            record = result.single()
            if record:
                _record_provenance_event(
                    session,
                    "file_added",
                    "manual",
                    f"Added file '{filename}' to step {flow_id}.",
                    {"flow_id": flow_id, "filename": filename},
                )
            return jsonify(record["n"]._properties), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_delete_file', methods=['DELETE', 'OPTIONS'])
@require_auth
def neo4j_delete_file():
    """DELETE: remove the newest FILE node with ``filename`` from the step ``flow_id``.

    Only the graph node goes; the MinIO object stays. Updates the pipeline's
    updated_at, records a "file_removed" event and returns the step properties.
    OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    LOGGER.debug("[neo4j_api.py] Received query to remove FILE node in Neo4j.")
    data = request.json
    properties = data.get("properties", {})
    # TODO: Match the STEP node by uid instead of flow_id (the canvas sends flow_id).
    flow_id = str(properties.get("flow_id"))
    filename = str(properties.get("filename"))
    bucket = node_bucket_name(flow_id)
    query = """
    MATCH (n:STEP {flow_id: $flow_id})
    MATCH (n)-[:HAS_FILE]->(f:FILE {filename: $filename})
    WHERE f.bucket = $bucket
    WITH n, f
    ORDER BY f.added_at DESC
    LIMIT 1
    OPTIONAL MATCH (p:PIPELINE)-[:HAS_STEP]->(n)
    SET p.updated_at = datetime()
    DETACH DELETE f
    RETURN n
    """
    try:
        with driver.session() as session:
            result = session.run(query, {"flow_id": flow_id, "filename": filename, "bucket": bucket})
            record = result.single()
            if record:
                _record_provenance_event(
                    session,
                    "file_removed",
                    "manual",
                    f"Removed file '{filename}' from step {flow_id}.",
                    {"flow_id": flow_id, "filename": filename},
                )
            return jsonify(record["n"]._properties), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_update_node', methods=['POST'])
@require_auth
def neo4j_update_node():
    """POST: overwrite properties of the step ``flow_id`` (body or ``properties``).

    Ports, parameters and definition fields are normalized as in neo4j_add_node,
    and secret parameter values are not stored. Records a "node_updated" event
    and returns the step properties; 404 when no step has that flow_id.
    """
    LOGGER.debug("[neo4j_api.py] Received query to update STEP node in Neo4j.")
    data = request.json
    properties = data.get("properties", {}) 
    flow_id = data.get("flow_id") or properties.get("flow_id")
    properties["flow_id"] = flow_id  # Cannot change
    step_type = normalize_step_type(properties.get("type"))
    properties["type"] = step_type  # Normalized; the request may change the type.
    properties["label"] = properties.get("label", "")
    properties["description"] = properties.get("description", "")
    properties["ports_json"] = ports_json(properties.pop("ports", None), step_type)
    param_obj = properties.pop("param", {})
    secret_param_keys = with_plugin_secret_keys(
        properties.pop("secret_params", None), properties.get("template_label"), param_obj
    )
    param_obj = without_secret_param_values(param_obj, secret_param_keys)
    properties["param_json"] = json.dumps(
        param_obj,
        ensure_ascii=False,
        sort_keys=True,
    )
    properties["secret_params_json"] = secret_params_json(
        secret_param_keys,
        param_obj,
    )
    normalize_definition_properties(properties)
    if step_type == "destination":
        properties["content"] =  properties.get("content", "")
    properties["has_files"] = str(properties.get("has_files") or "no").lower().strip()
    # Ensure we never attempt to store maps / File objects
    properties.pop("files", None)
    query = """
    MATCH (n:STEP {flow_id: $flow_id})
    OPTIONAL MATCH (p:PIPELINE)-[:HAS_STEP]->(n)
    SET n += $props
    REMOVE n.source_config, n.source_config_json
    SET p.updated_at = datetime()
    RETURN n
    """
    # TODO: Match the STEP node by uid instead of flow_id (the canvas sends flow_id).
    try:
        with driver.session() as session:
            result = session.run(query, {"flow_id": flow_id, "props": properties})
            record = result.single()
            if not record:
                return jsonify({"error": f"[neo4j_api.py] No STEP node found with flow_id={flow_id}"}), 404
            step = record["n"]._properties
            _record_provenance_event(
                session,
                "node_updated",
                "manual",
                f"Updated step {flow_id} '{step.get('label', '')}'.",
                {
                    "flow_id": flow_id,
                    "label": step.get("label"),
                    "type": step.get("type"),
                    "updated_properties": sorted(properties.keys()),
                },
            )
            return jsonify(record["n"]._properties), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_replace_task_packages', methods=['POST'])
@require_auth
def neo4j_replace_task_packages():
    """POST: replace the code files of Task steps with immutable package files.

    Body ``packages``: a list of {node_id, files, artifact}; an If-Match header is
    required. Each target must be an existing Task step and each file a
    ``.packages/`` or ``.generated/`` object in that step's bucket. Data files
    stay. Sets generated_artifact_json and records one "task_packages_imported"
    event. Any failure gives 422 and the transaction is rolled back.
    """
    packages = (request.get_json(silent=True) or {}).get("packages", [])
    if not packages or not request.headers.get("If-Match"):
        return jsonify({"error": "Packages and graph revision are required"}), 422
    try:
        with driver.session() as session:
            for item in packages:
                row = session.run("MATCH (n:STEP {flow_id:$id}) RETURN n.type AS type", id=item["node_id"]).single()
                if not row or str(row["type"]).lower() != "task":
                    raise ValueError("Package target must be an existing Task")
            for item in packages:
                node_id = item["node_id"]
                session.run("""
                    MATCH (n:STEP {flow_id:$id})-[:HAS_FILE]->(f:FILE)
                    WHERE coalesce(f.role,'code') <> 'data'
                    DETACH DELETE f
                """, id=node_id).consume()
                for file in item["files"]:
                    if file["bucket"] != node_bucket_name(node_id) or not file["snapshot_object"].startswith((".packages/", ".generated/")):
                        raise ValueError("Invalid immutable package reference")
                    session.run("""
                        MATCH (n:STEP {flow_id:$id})
                        CREATE (f:FILE {uid:randomUUID(), filename:$filename, bucket:$bucket,
                            snapshot_bucket:$bucket, snapshot_object:$object, role:'code', added_at:datetime()})
                        CREATE (n)-[:HAS_FILE]->(f)
                    """, id=node_id, filename=file["filename"], bucket=file["bucket"], object=file["snapshot_object"]).consume()
                session.run("""
                    MATCH (n:STEP {flow_id:$id})
                    SET n.generated_artifact_json=$artifact, n.has_files='yes'
                    WITH n MATCH (p:PIPELINE)-[:HAS_STEP]->(n) SET p.updated_at=datetime()
                """, id=node_id, artifact=json.dumps(item["artifact"])).consume()
            _record_provenance_event(session, "task_packages_imported", "manual", "Imported validated Task packages.", {"node_ids": [p["node_id"] for p in packages]})
        return jsonify({"imported": len(packages), "packages": packages}), 200
    except LIBRARY_VALUE_ERRORS as exc:
        return library_error_response(exc, 422)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    except Exception as exc:
        return internal_error_response(exc, "Task packages could not be stored", status_code=422, code="task_package_store_failed")


@app.route('/neo4j_update_generated_artifact', methods=['POST'])
@require_auth
def neo4j_update_generated_artifact():
    """POST: store ``generated_artifact`` on the step ``flow_id``.

    When ``publish_files`` is a list of {filename, snapshot_object}, code FILE
    nodes not in it are deleted and the listed ones are linked to their snapshot
    object. No provenance event. 400 when flow_id is missing or the artifact is
    not an object, 404 when the step does not exist.
    """
    data = request.get_json(silent=True) or {}
    flow_id = str(data.get("flow_id") or "").strip()
    generated_artifact = data.get("generated_artifact")
    if not flow_id:
        return jsonify({"error": "flow_id is required"}), 400
    if not isinstance(generated_artifact, dict):
        return jsonify({"error": "generated_artifact must be an object"}), 400

    query = """
    MATCH (n:STEP {flow_id: $flow_id})
    OPTIONAL MATCH (p:PIPELINE)-[:HAS_STEP]->(n)
    SET n.generated_artifact_json = $generated_artifact_json
    SET p.updated_at = datetime()
    RETURN n
    """
    try:
        with driver.session() as session:
            record = session.run(
                query,
                {
                    "flow_id": flow_id,
                    "generated_artifact_json": json.dumps(
                        generated_artifact,
                        ensure_ascii=False,
                        sort_keys=True,
                    ),
                },
            ).single()
            if not record:
                return jsonify(
                    {"error": f"No STEP node found with flow_id={flow_id}"}
                ), 404
            publish_files = data.get("publish_files")
            if isinstance(publish_files, list):
                session.run("""
                    MATCH (n:STEP {flow_id:$flow_id})-[:HAS_FILE]->(old:FILE {role:'code'})
                    WHERE NOT old.filename IN $filenames
                    DETACH DELETE old
                """, flow_id=flow_id, filenames=[item["filename"] for item in publish_files]).consume()
                for item in publish_files:
                    session.run("""
                        MATCH (n:STEP {flow_id:$flow_id})
                        MERGE (f:FILE {filename:$filename, bucket:$bucket})
                        SET f.uid=coalesce(f.uid,randomUUID()), f.role='code', f.added_at=datetime(),
                            f.snapshot_bucket=$bucket, f.snapshot_object=$object
                        MERGE (n)-[:HAS_FILE]->(f)
                        SET n.has_files='yes'
                    """, flow_id=flow_id, filename=item["filename"], bucket=node_bucket_name(flow_id),
                        object=item["snapshot_object"]).consume()
            return jsonify(record["n"]._properties), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error storing generated artifact: %s", mask_credentials(str(e)))
        return internal_error_response(e)
    
@app.route('/neo4j_clear_nodes', methods=['DELETE', 'OPTIONS'])
@require_auth
def neo4j_clear_nodes():
    """DELETE: delete every STEP of the workspace with its FILE nodes and connections.

    Pipelines, versions and provenance events stay. Records a "graph_cleared"
    event and returns the deleted flow ids. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    LOGGER.info("[neo4j_api.py] Clearing all nodes from Neo4j")
    try:
        with driver.session() as session:
            flow_ids = _clear_active_steps(session)
            if _label_exists(session, "PIPELINE"):
                session.run("""
                MATCH (p:PIPELINE {status:'design'})
                SET p.updated_at = datetime()
                """)
            _record_provenance_event(
                session,
                "graph_cleared",
                "manual",
                f"Cleared {len(flow_ids)} step(s) from the canvas.",
                {"deleted_step_flow_ids": flow_ids},
            )
        return jsonify({
            "status": "ok",
            "message": "All nodes deleted",
            "deleted_step_flow_ids": flow_ids
        }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error clearing Neo4j: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_clear_pipeline_workspace', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_clear_pipeline_workspace():
    """POST: delete every graph entity of the workspace (see _deep_clear_workspace).

    Also removes the MinIO snapshots of all versions. With the preview cleanup
    capability (graph_client.clear_preview_workspace) the WORKSPACE_REVISION row
    goes too. Returns the counts and an empty Main graph without creating a
    node. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    LOGGER.info("[neo4j_api.py] Deep-clearing the pipeline workspace.")
    try:
        with driver.session() as session:
            cleanup = _deep_clear_workspace(session)

        # A preview workspace is disposable. Its revision lock row lives
        # outside workspace-owned graph labels, so remove that row only when
        # the in-process adapter presents the private cleanup capability.
        if request.environ.get(INTERNAL_PREVIEW_CLEANUP_ENVIRON_KEY) is INTERNAL_PREVIEW_CLEANUP_CAPABILITY:
            with _base_driver.session() as raw_session:
                raw_session.run(
                    "MATCH (revision:WORKSPACE_REVISION {workspace_id: $workspace_id}) DELETE revision",
                    workspace_id=current_workspace_id(),
                ).consume()

        cleared_at = datetime.now(timezone.utc).isoformat()
        graph = _empty_pipeline_graph(cleared_at)
        # Give the client a fresh local Main state without recreating a Neo4j
        # node. The first later edit lazily creates a new design pipeline.
        main_version = {
            "uid": MAIN_VERSION_UID,
            "name": MAIN_VERSION_NAME,
            "version": MAIN_VERSION_NAME,
            "version_index": 0,
            "is_main": True,
            "node_count": 0,
            "edge_count": 0,
            "file_count": 0,
            "description": "",
            "created_at": cleared_at,
            "updated_at": cleared_at,
            "pipeline_updated_at": cleared_at,
        }

        return jsonify({
            "status": "ok",
            "message": "Pipeline workspace cleared",
            "deleted_step_flow_ids": cleanup["flow_ids"],
            "deleted_version_uids": cleanup["version_uids"],
            "deleted_version_count": len(cleanup["version_uids"]),
            "deleted_entity_count": cleanup["entity_count"],
            "deleted_provenance_event_count": cleanup["provenance_event_count"],
            "provenance_cleared": True,
            "version": main_version,
            "graph": graph,
        }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error clearing pipeline workspace: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_delete_node/<flow_id>', methods=['DELETE', 'OPTIONS'])
@require_auth
def neo4j_delete_node(flow_id):
    """DELETE: delete the step ``flow_id`` with its FILE nodes and connections.

    When the step has at most one predecessor and exactly one successor, every
    downstream step moves 300 canvas units to the left to close the gap.
    Records a "node_deleted" event, also when no step matched. OPTIONS answers
    200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    LOGGER.info("[neo4j_api.py] Delete STEP node %s.", flow_id)
    # TODO: Match the STEP node by uid instead of flow_id (the canvas sends flow_id).
    try:
        with driver.session() as session:
            session.run("""
                MATCH (s:STEP {flow_id: $flow_id})
                OPTIONAL MATCH (prev:STEP)-[:FLOWS_TO]->(s)
                WITH s, collect(DISTINCT prev) AS predecessors
                OPTIONAL MATCH (s)-[:FLOWS_TO]->(next:STEP)
                WITH s, predecessors, collect(DISTINCT next) AS successors
                OPTIONAL MATCH (s)-[:FLOWS_TO*1..]->(downstream:STEP)
                WITH s, predecessors, successors, collect(DISTINCT downstream) AS downstream_steps
                FOREACH (node IN CASE
                    WHEN size(predecessors) <= 1 AND size(successors) = 1 THEN downstream_steps
                    ELSE []
                END |
                    SET node.x = coalesce(node.x, 0.0) - 300.0
                )
                WITH s
                OPTIONAL MATCH (s)-[:HAS_FILE]->(f:FILE)
                WITH s, collect(DISTINCT f) AS files
                CALL {
                  WITH files
                  UNWIND files AS file
                  WITH file WHERE file IS NOT NULL
                  DETACH DELETE file
                }
                DETACH DELETE s
                """, flow_id=flow_id)
            session.run("""
                MATCH (p:PIPELINE {status:'design'})
                SET p.updated_at = datetime()
                """)
            _record_provenance_event(
                session,
                "node_deleted",
                "manual",
                f"Deleted step {flow_id}.",
                {"flow_id": flow_id},
            )
        return jsonify({"status": "ok", "deleted": flow_id}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Delete error: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_add_edge', methods=['POST'])
@require_auth
def neo4j_add_edge():
    """POST: connect two steps with a FLOWS_TO between the given ports.

    Body ``properties``: flow_id_source, flow_id_target, source_port and
    target_port. 400 when a field is missing or both ids are equal, 404 when a
    step is missing. An existing identical connection is kept (MERGE). Records an
    "edge_created" event.
    """
    LOGGER.debug("[neo4j_api.py] Received request to add relation FLOWS_TO.")
    data = request.json
    properties = data.get("properties", {})
    from_flow_id = properties.get("flow_id_source")
    to_flow_id = properties.get("flow_id_target")
    source_port = str(properties.get("source_port") or "").strip()
    target_port = str(properties.get("target_port") or "").strip()
    if not from_flow_id or not to_flow_id:
        return jsonify({"error": "Missing from_flow_id or to_flow_id"}), 400
    if not source_port or not target_port:
        return jsonify({"error": "source_port and target_port are required"}), 400
    if str(from_flow_id) == str(to_flow_id):
        return jsonify({"error": "Cannot relate a node to itself"}), 400
    query = """
    MATCH (prev:STEP {flow_id: $from_flow_id})
    MATCH (next:STEP {flow_id: $to_flow_id})
    MERGE (prev)-[r:FLOWS_TO {
      source_port: $source_port,
      target_port: $target_port
    }]->(next)
    WITH prev, next
    OPTIONAL MATCH (p:PIPELINE)-[:HAS_STEP]->(prev)
    SET p.updated_at = datetime()
    RETURN prev.flow_id AS from_flow_id, next.flow_id AS to_flow_id
    """
    try:
        with driver.session() as session:
            record = session.run(query, {
                "from_flow_id": str(from_flow_id),
                "to_flow_id": str(to_flow_id),
                "source_port": source_port,
                "target_port": target_port,
            }).single()
            if not record:
                return jsonify({"error": "STEP node(s) not found for given flow_id(s)"}), 404
            _record_provenance_event(
                session,
                "edge_created",
                "manual",
                f"Connected step {from_flow_id} to step {to_flow_id}.",
                {
                    "from_flow_id": from_flow_id,
                    "to_flow_id": to_flow_id,
                    "source_port": source_port,
                    "target_port": target_port,
                },
            )
            return jsonify({
                "from_flow_id": record["from_flow_id"],
                "to_flow_id": record["to_flow_id"],
                "source_port": source_port or None,
                "target_port": target_port or None,
                "rel_type": "FLOWS_TO"
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j relation query: %s", mask_credentials(str(e)))
        return internal_error_response(e)
    
@app.route('/neo4j_delete_edge', methods=['DELETE', 'OPTIONS'])
@require_auth
def neo4j_delete_edge():
    """DELETE: remove FLOWS_TO connections between two steps.

    Without ports every connection between the two steps goes; with ports, the
    connection on those ports and any connection without ports. Returns
    ``deleted_count``. 400 on missing ids, 404 when a step is missing. Records an
    "edge_deleted" event, also when nothing was deleted. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    LOGGER.debug("[neo4j_api.py] Received request to remove relation FLOWS_TO.")
    data = request.json
    properties = data.get("properties", {})
    from_flow_id = properties.get("flow_id_source")
    to_flow_id = properties.get("flow_id_target")
    source_port = str(properties.get("source_port") or "").strip()
    target_port = str(properties.get("target_port") or "").strip()
    if not from_flow_id or not to_flow_id:
        return jsonify({"error": "Missing from_flow_id or to_flow_id"}), 400
    query = """
    MATCH (prev:STEP {flow_id: $from_flow_id})
    MATCH (next:STEP {flow_id: $to_flow_id})
    OPTIONAL MATCH (prev)-[r:FLOWS_TO]->(next)
    WHERE ($source_port = '' AND $target_port = '')
       OR (coalesce(r.source_port, '') = $source_port
           AND coalesce(r.target_port, '') = $target_port)
       OR (coalesce(r.source_port, '') = ''
           AND coalesce(r.target_port, '') = '')
    WITH prev, next, collect(r) AS relationships, count(r) AS deleted_count
    FOREACH (relationship IN relationships | DELETE relationship)
    WITH prev, next, deleted_count
    OPTIONAL MATCH (p:PIPELINE)-[:HAS_STEP]->(prev)
    SET p.updated_at = datetime()
    RETURN prev.flow_id AS from_flow_id,
           next.flow_id AS to_flow_id,
           deleted_count AS deleted_count
    """
    try:
        with driver.session() as session:
            record = session.run(query, {
                "from_flow_id": str(from_flow_id),
                "to_flow_id": str(to_flow_id),
                "source_port": source_port,
                "target_port": target_port,
            }).single()
            if not record:
                return jsonify({"error": "STEP node(s) not found for given flow_id(s)"}), 404
            _record_provenance_event(
                session,
                "edge_deleted",
                "manual",
                f"Removed connection from step {from_flow_id} to step {to_flow_id}.",
                {
                    "from_flow_id": from_flow_id,
                    "to_flow_id": to_flow_id,
                    "source_port": source_port,
                    "target_port": target_port,
                },
            )
            return jsonify({
                "from_flow_id": record["from_flow_id"],
                "to_flow_id": record["to_flow_id"],
                "deleted_count": record["deleted_count"],
                "rel_type": "FLOWS_TO"
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j relation query: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_get_all_files', methods=['GET'])
@require_auth
def neo4j_get_all_files():
    """GET: list filename, bucket and role (only code or data) of every FILE linked to a step."""
    LOGGER.debug("[neo4j_api.py] Received request to get all filenames and buckets.")
    query = """
    MATCH (n:STEP)-[:HAS_FILE]->(f:FILE)
    RETURN f.filename AS filename, f.bucket AS bucket, f.role AS role
    """
    try:
        with driver.session() as session:
            result = session.run(query)
            files = [
                {
                    "filename": record["filename"],
                    "bucket": record["bucket"],
                    **({"role": record["role"]} if record["role"] in {"code", "data"} else {}),
                }
                for record in result
            ]
            return jsonify(files), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)
    
@app.route('/neo4j_get_overview_properties', methods=['GET'])
@require_auth
def neo4j_get_overview_properties():
    """GET: return version name, description, active version uid and timestamps of the design pipeline.

    All fields are null when the workspace has no pipeline. Timestamps come from
    the active version, else from the pipeline.
    """
    LOGGER.debug("[neo4j_api.py] Received request to get pipeline overview properties.")
    query = """
    MATCH (candidate:PIPELINE {status:'design'})
    OPTIONAL MATCH (candidate)-[:HAS_STEP]->(candidateStep:STEP)
    WITH candidate, count(candidateStep) AS step_count
    ORDER BY step_count DESC, candidate.updated_at DESC
    WITH collect(candidate)[0] AS p
    OPTIONAL MATCH (p)-[:HAS_VERSION]->(activeVersion:PIPELINE_VERSION {uid: coalesce(p.active_version_uid, 'main')})
    RETURN 
      CASE
        WHEN coalesce(p.active_version_uid, 'main') = 'main' THEN 'Main'
        ELSE coalesce(activeVersion.name, p.version, 'Main')
      END AS version,
      CASE
        WHEN coalesce(p.active_version_uid, 'main') = 'main' THEN coalesce(activeVersion.description, '')
        ELSE coalesce(activeVersion.description, '')
      END AS description,
      coalesce(p.active_version_uid, 'main') AS active_version_uid,
      toString(coalesce(activeVersion.updated_at, p.updated_at)) AS updated_at,
      toString(coalesce(activeVersion.created_at, p.created_at)) AS created_at
    """
    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE"):
                return jsonify({
                    "version": None,
                    "description": None,
                    "active_version_uid": None,
                    "created_at": None,
                    "updated_at": None
                }), 200
            result = session.run(query)
            record = result.single()
            if record is None:
                return jsonify({
                    "version": None,
                    "description": None,
                    "active_version_uid": None,
                    "created_at": None,
                    "updated_at": None
                }), 200
            return jsonify({
                "version": record["version"],
                "description": record["description"],
                "active_version_uid": record["active_version_uid"],
                "created_at": record["created_at"],
                "updated_at": record["updated_at"]
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_update_pipeline_overview', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_update_pipeline_overview():
    """POST: set name, label, version name and description of the design pipeline.

    The version name and description are also written to the active version, or
    to ``active_version_uid`` from the body, which is created when missing and
    becomes active. Records an "overview_updated" event. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200

    payload = request.get_json(force=True) or {}
    name = str(payload.get("name") or "").strip()
    label = str(payload.get("label") or name).strip()
    version_name = str(payload.get("version") or payload.get("version_name") or "").strip()
    description = str(payload.get("description") or "")
    version_uid = str(payload.get("active_version_uid") or payload.get("version_uid") or "").strip()

    try:
        with driver.session() as session:
            pipeline_uid = _ensure_design_pipeline(session)
            active_record = session.run("""
            MATCH (p:PIPELINE {uid: $pipeline_uid})
            RETURN coalesce(p.active_version_uid, 'main') AS active_version_uid,
                   coalesce(p.version, 'Main') AS pipeline_version
            """, pipeline_uid=pipeline_uid).single()
            active_version_uid = version_uid or (active_record["active_version_uid"] if active_record else MAIN_VERSION_UID)
            fallback_name = active_record["pipeline_version"] if active_record else MAIN_VERSION_NAME
            # Main always keeps the name "Main".
            version_name = MAIN_VERSION_NAME if active_version_uid == MAIN_VERSION_UID else (version_name or fallback_name or MAIN_VERSION_NAME)

            record = session.run("""
            MATCH (p:PIPELINE {uid: $pipeline_uid})
            SET p.version = $version_name,
                p.name = CASE
                  WHEN $name = '' THEN p.name
                  ELSE $name
                END,
                p.label = CASE
                  WHEN $label = '' THEN p.label
                  ELSE $label
                END,
                p.description = $description,
                p.active_version_uid = $active_version_uid,
                p.updated_at = datetime()
            MERGE (v:PIPELINE_VERSION {uid: $active_version_uid})
            ON CREATE SET v.created_at = datetime(),
                          v.version_index = CASE WHEN $active_version_uid = $main_uid THEN 0 ELSE null END,
                          v.is_main = CASE WHEN $active_version_uid = $main_uid THEN true ELSE false END
            SET v.name = $version_name,
                v.version = $version_name,
                v.description = $description,
                v.updated_at = datetime()
            MERGE (p)-[:HAS_VERSION]->(v)
            RETURN
              p.uid AS pipeline_uid,
              coalesce(p.name, '') AS name,
              coalesce(p.label, '') AS label,
              coalesce(v.name, p.version, 'Main') AS version,
              coalesce(v.description, '') AS description,
              v.uid AS active_version_uid,
              toString(v.created_at) AS created_at,
              toString(v.updated_at) AS updated_at
            """, pipeline_uid=pipeline_uid,
                 name=name,
                 label=label,
                 version_name=version_name,
                 description=description,
                 active_version_uid=active_version_uid,
                 main_uid=MAIN_VERSION_UID).single()

            if record:
                _sync_version_graph_json_updated_at(
                    session,
                    active_version_uid,
                    record["updated_at"],
                )
                _record_provenance_event(
                    session,
                    "overview_updated",
                    "manual",
                    f"Updated pipeline overview for version '{record['version']}'.",
                    {
                        "version": record["version"],
                        "description": record["description"],
                    },
                    version_uid=record["active_version_uid"],
                    version_name=record["version"],
                )

            return jsonify(record.data() if record else {
                "version": version_name,
                "description": description,
                "active_version_uid": active_version_uid,
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error updating pipeline overview: %s", mask_credentials(str(e)))
        return internal_error_response(e)
    
@app.route('/neo4j_get_pipeline_updated_at', methods=['GET'])
@require_auth
def neo4j_get_pipeline_updated_at():
    """GET: return {"updated_at"} of the design pipeline, null when there is none."""
    LOGGER.debug("[neo4j_api.py] Received request to get PIPELINE.updated_at")
    query = """
    MATCH (candidate:PIPELINE {status:'design'})
    OPTIONAL MATCH (candidate)-[:HAS_STEP]->(candidateStep:STEP)
    WITH candidate, count(candidateStep) AS step_count
    ORDER BY step_count DESC, candidate.updated_at DESC
    RETURN toString(candidate.updated_at) AS updated_at
    LIMIT 1
    """
    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE"):
                return jsonify({"updated_at": None}), 200
            record = session.run(query).single()
            updated_at = record["updated_at"] if record else None
            return jsonify({"updated_at": updated_at}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error getting PIPELINE.updated_at: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_list_pipeline_versions', methods=['GET'])
@require_auth
def neo4j_list_pipeline_versions():
    """GET: list the versions of the design pipeline, Main first, then newest first.

    Query arg ``include_graph`` (1, true or yes) adds each version's graph.
    ``file_count`` is computed from the stored graph when the version lacks it.
    """
    LOGGER.debug("[neo4j_api.py] Received request to list pipeline versions.")
    include_graph = str(request.args.get("include_graph") or "").strip().lower() in ("1", "true", "yes")
    query = """
    MATCH (p:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION)
    RETURN
      v.uid AS uid,
      CASE WHEN coalesce(v.is_main, false) OR v.uid = $main_uid THEN 'Main' ELSE v.name END AS name,
      CASE WHEN coalesce(v.is_main, false) OR v.uid = $main_uid THEN 'Main' ELSE v.version END AS version,
      v.description AS description,
      v.version_index AS version_index,
      coalesce(v.is_main, false) AS is_main,
      v.node_count AS node_count,
      v.edge_count AS edge_count,
      v.file_count AS file_count,
      v.graph_json AS graph_json,
      toString(v.created_at) AS created_at,
      toString(v.updated_at) AS updated_at
    ORDER BY coalesce(v.is_main, false) DESC, v.created_at DESC
    """
    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE_VERSION"):
                return jsonify({"versions": []}), 200
            result = session.run(query, main_uid=MAIN_VERSION_UID)
            versions = []
            for record in result:
                version = record.data()
                graph_json = version.pop("graph_json", None)
                if version.get("file_count") is None:
                    version["file_count"] = _count_graph_files_from_json(graph_json)
                if include_graph:
                    try:
                        graph = json.loads(graph_json or "{}")
                    except Exception:
                        graph = {}
                    version["graph"] = graph if isinstance(graph, dict) else {}
                versions.append(version)
            return jsonify({"versions": versions}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error listing pipeline versions: %s", mask_credentials(str(e)))
        return internal_error_response(e)


def _reusable_pipeline_records(session, pipeline_uid=None, legacy_version_uid=None):
    # Preserve old pinned references; new reusable pipelines have one definition.
    return [record.data() for record in session.run("""
        MATCH (p:PIPELINE {status:'reusable'})
        WHERE $pipeline_uid IS NULL OR p.uid = $pipeline_uid
        OPTIONAL MATCH (p)-[:HAS_VERSION]->(v:PIPELINE_VERSION)
        WHERE $legacy_version_uid IS NULL OR v.uid = $legacy_version_uid
        WITH p, v ORDER BY CASE WHEN v.uid = p.active_version_uid THEN 0 ELSE 1 END, v.created_at DESC
        WITH p, head(collect(v)) AS legacy
        WHERE p.graph_json IS NOT NULL OR legacy IS NOT NULL
        RETURN p.uid AS pipeline_uid, p.name AS pipeline_name,
               coalesce(p.description, '') AS description,
               coalesce(p.graph_json, legacy.graph_json, '{}') AS graph_json,
               toString(p.created_at) AS created_at, toString(p.updated_at) AS updated_at
        ORDER BY pipeline_name
    """, pipeline_uid=pipeline_uid, legacy_version_uid=legacy_version_uid)]


def _reusable_graph(record):
    return reusable_graph(record)


def _reusable_response(record, graph):
    return {
        "reference": {"pipeline_uid": record['pipeline_uid'], "pipeline_name": record['pipeline_name'] or ''},
        "description": record.get('description') or '', "graph": graph,
        "interface": derive_subpipeline_interface(graph),
        "created_at": record.get('created_at'), "updated_at": record.get('updated_at'),
    }


@app.route('/neo4j_reusable_pipelines', methods=['GET', 'POST', 'DELETE', 'OPTIONS'])
@require_auth
def neo4j_reusable_pipelines():
    """Create, list, and delete immutable reusable pipelines.

    GET lists them with interface and counts. POST creates one from ``graph``
    and ``name``: 409 for a ``pipeline_uid`` (no edits) or a duplicate name,
    422 for an invalid graph, too deep nesting, missing Source or Destination,
    or a file that cannot be copied to a snapshot. DELETE takes
    ``pipeline_uid``: 409 while referenced, 404 when not found. OPTIONS
    answers 200 {}. No provenance events.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    if request.method == 'DELETE':
        payload = request.get_json(force=True) or {}
        pipeline_uid = str(payload.get("pipeline_uid") or "").strip()
        if not pipeline_uid:
            return jsonify({"error": "pipeline_uid is required"}), 400
        try:
            with driver.session() as session:
                # Refuse while a step or a reusable pipeline version names this uid.
                referenced = session.run("""
                CALL {
                  MATCH (step:STEP)
                  WHERE coalesce(step.subpipeline_json, '') CONTAINS $pipeline_uid
                  RETURN count(step) AS parent_reference_count
                }
                CALL {
                  MATCH (:PIPELINE {status:'reusable'})-[:HAS_VERSION]->(version:PIPELINE_VERSION)
                  WHERE coalesce(version.graph_json, '') CONTAINS $pipeline_uid
                  RETURN count(version) AS reusable_reference_count
                }
                RETURN parent_reference_count, reusable_reference_count
                """, pipeline_uid=pipeline_uid).single()
                parent_references = int(referenced["parent_reference_count"] or 0) if referenced else 0
                reusable_references = int(referenced["reusable_reference_count"] or 0) if referenced else 0
                if parent_references or reusable_references:
                    return jsonify({
                        "error": "Reusable pipeline is still referenced and cannot be deleted",
                        "parent_reference_count": parent_references,
                        "reusable_reference_count": reusable_references,
                    }), 409
                record = session.run("""
                MATCH (p:PIPELINE {uid:$pipeline_uid, status:'reusable'})
                OPTIONAL MATCH (p)-[:HAS_VERSION]->(v:PIPELINE_VERSION)
                WITH p, collect(v) AS versions
                DETACH DELETE p
                FOREACH (version IN versions | DETACH DELETE version)
                RETURN size(versions) AS deleted_version_count
                """, pipeline_uid=pipeline_uid).single()
                if not record:
                    return jsonify({"error": "Reusable pipeline not found"}), 404
                return jsonify({
                    "deleted_pipeline_uid": pipeline_uid,
                    "deleted_version_count": record["deleted_version_count"] or 0,
                }), 200
        except Exception as e:
            LOGGER.error("[neo4j_api.py] Error deleting reusable pipeline: %s", mask_credentials(str(e)))
            return internal_error_response(e)
    if request.method == 'GET':
        try:
            with driver.session() as session:
                pipelines = []
                for record in _reusable_pipeline_records(session):
                    graph = _reusable_graph(record)
                    pipelines.append({
                        "uid": record['pipeline_uid'], "name": record['pipeline_name'] or '',
                        "description": record['description'], "interface": derive_subpipeline_interface(graph),
                        "node_count": len(graph['nodes']), "edge_count": len(graph['edges']),
                        "unavailable_reason": reusable_pipeline_nesting_error(graph),
                        "updated_at": record['updated_at'], "created_at": record['created_at'],
                    })
                return jsonify({"pipelines": pipelines}), 200
        except Exception as exc:
            return internal_error_response(exc)

    # POST: create a new reusable pipeline.
    payload = request.get_json(force=True) or {}
    graph = hydrate_reusable_file_references(normalize_reusable_pipeline_graph(payload.get('graph')))
    name = str(payload.get('name') or '').strip()
    description = str(payload.get('description') or '').strip()
    pipeline_uid = str(payload.get('pipeline_uid') or '').strip()
    if pipeline_uid:
        return jsonify({"error": "Reusable pipelines cannot be edited. Save a new reusable pipeline with a different name.", "code": "immutable-reusable-pipeline"}), 409
    if not name:
        return jsonify({"error": "Reusable pipeline name is required"}), 400
    nesting_error = reusable_pipeline_nesting_error(graph)
    if nesting_error:
        return jsonify({"error": nesting_error, "code": "subpipeline-depth-exceeded"}), 422
    report = validate_pipeline_graph(graph, _nested_depth=1)
    if not report['valid']:
        return jsonify({"error": "Reusable pipeline graph is invalid", "validation": report}), 422
    interface = derive_subpipeline_interface(graph)
    if not interface['inputs'] or not interface['outputs']:
        return jsonify({"error": "Reusable pipeline requires Source and Destination boundaries"}), 422
    try:
        with driver.session() as session:
            duplicate = session.run("""
                MATCH (p:PIPELINE {status:'reusable'})
                WHERE toLower(trim(p.name)) = toLower($name) AND p.uid <> $pipeline_uid
                RETURN p.uid AS uid LIMIT 1
            """, name=name, pipeline_uid=pipeline_uid).single()
            if duplicate:
                return jsonify({"error": "A reusable pipeline with this name already exists. Choose a different name."}), 409
            pipeline_uid = pipeline_uid or str(uuid.uuid4())
            graph = _graph_with_metadata(graph, graph.get('updated_at'))
            # Copy the attached files to snapshot objects under the new pipeline uid.
            try:
                _snapshot_version_files(pipeline_uid, graph)
            except Exception as exc:
                # Keep this route's own message, also for a missing file, which
                # _snapshot_version_files reports with a version-save message.
                cause = exc.__cause__ if isinstance(exc, UpstreamRejected) and exc.__cause__ else exc
                return internal_error_response(
                    cause, "Reusable pipeline was not saved because an attachment is unavailable",
                    status_code=422, code="attachment_unavailable",
                )
            record = session.run("""
                MERGE (p:PIPELINE {uid:$pipeline_uid})
                ON CREATE SET p.created_at = datetime()
                SET p.status = 'reusable', p.name = $name, p.label = $name,
                    p.description = $description, p.graph_json = $graph_json,
                    p.interface_json = $interface_json, p.public_ports_json = $public_ports_json,
                    p.node_count = $node_count, p.edge_count = $edge_count,
                    p.updated_at = datetime()
                RETURN p.uid AS pipeline_uid, p.name AS pipeline_name, p.description AS description,
                       toString(p.created_at) AS created_at, toString(p.updated_at) AS updated_at
            """, pipeline_uid=pipeline_uid, name=name, description=description,
                graph_json=json.dumps(graph, ensure_ascii=False), interface_json=json.dumps(interface),
                public_ports_json=json.dumps(public_ports_for_interface(interface)),
                node_count=len(graph["nodes"]), edge_count=len(graph["edges"])).single().data()
            return jsonify(_reusable_response(record, graph)), 200
    except Exception as exc:
        return internal_error_response(exc)


@app.route('/neo4j_reusable_pipeline', methods=['GET'])
@app.route('/neo4j_reusable_pipeline_version', methods=['GET'])
@require_auth
def neo4j_reusable_pipeline_version():
    """GET (two URLs): return one reusable pipeline with its graph and interface.

    Query args ``pipeline_uid`` (required, else 400) and ``version_uid`` for old
    references pinned to a PIPELINE_VERSION. 404 when not found.
    """
    pipeline_uid = str(request.args.get('pipeline_uid') or '').strip()
    if not pipeline_uid:
        return jsonify({"error": "pipeline_uid is required"}), 400
    try:
        with driver.session() as session:
            records = _reusable_pipeline_records(session, pipeline_uid, request.args.get("version_uid") or None)
            if not records:
                return jsonify({"error": "Reusable pipeline not found"}), 404
            graph = _reusable_graph(records[0])
            return jsonify(_reusable_response(records[0], graph)), 200
    except Exception as exc:
        return internal_error_response(exc)


@app.route('/neo4j_attach_reusable_pipeline_version', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_attach_reusable_pipeline_version():
    """Preview or atomically attach one parent Subpipeline to a reusable pipeline.

    With ``dry_run`` only the port compatibility plan is returned. Otherwise
    the step gets the reference and the public ports, and connected ports are
    renamed by the mapping. 409 when ports need an explicit ``input_mapping``
    or ``output_mapping``, 404 when the step or the pipeline is missing, 422
    when nesting is too deep. No provenance event.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    flow_id = str(payload.get("flow_id") or "").strip()
    pipeline_uid = str(payload.get("pipeline_uid") or "").strip()
    dry_run = bool(payload.get("dry_run"))
    if not flow_id or not pipeline_uid:
        return jsonify({"error": "flow_id and pipeline_uid are required"}), 400

    try:
        with driver.session() as session:
            record = session.run("""
            MATCH (parent:PIPELINE {status:'design'})-[:HAS_STEP]->(step:STEP {flow_id:$flow_id})
            WHERE step.type = 'subpipeline'
            OPTIONAL MATCH (:STEP)-[incoming:FLOWS_TO]->(step)
            OPTIONAL MATCH (step)-[outgoing:FLOWS_TO]->(:STEP)
            RETURN step.ports_json AS current_ports_json,
                   collect(DISTINCT incoming.target_port) AS connected_inputs,
                   collect(DISTINCT outgoing.source_port) AS connected_outputs
            """,
                flow_id=flow_id,
            ).single()
            definitions = _reusable_pipeline_records(session, pipeline_uid)
            if not record or not definitions:
                return jsonify({"error": "Parent Subpipeline or reusable pipeline was not found"}), 404
            definition = definitions[0]
            graph = _reusable_graph(definition)
            nesting_error = reusable_pipeline_nesting_error(graph)
            if nesting_error:
                return jsonify({"error": nesting_error, "code": "subpipeline-depth-exceeded"}), 422
            interface = derive_subpipeline_interface(graph)
            public_ports = public_ports_for_interface(interface)
            current_ports = normalize_node_ports(record["current_ports_json"], "subpipeline")
            connected_inputs = [str(value or "") for value in (record["connected_inputs"] or []) if value]
            connected_outputs = [str(value or "") for value in (record["connected_outputs"] or []) if value]
            compatibility = plan_subpipeline_port_migration(
                current_ports,
                public_ports,
                connected_inputs,
                connected_outputs,
                requested_inputs=payload.get("input_mapping"),
                requested_outputs=payload.get("output_mapping"),
            )
            reference = {"pipeline_uid": pipeline_uid, "pipeline_name": definition['pipeline_name'] or ''}
            response_payload = {
                "reference": reference,
                "interface": interface,
                "graph": graph,
                "ports": public_ports,
                "compatibility": compatibility,
            }
            if dry_run:
                return jsonify(response_payload), 200
            if not compatibility["compatible"]:
                return jsonify({
                    **response_payload,
                    "error": "The selected pipeline requires an explicit connection mapping",
                }), 409

            definition_json = json.dumps({
                "version": 2,
                "reference": reference,
                "interface": interface,
                "expanded": False,
            }, ensure_ascii=False, sort_keys=True)
            ports_value = ports_json(public_ports, "subpipeline")

            def attach(tx):
                updated = tx.run("""
                MATCH (parent:PIPELINE {status:'design'})-[:HAS_STEP]->(step:STEP {flow_id:$flow_id})
                WHERE step.type = 'subpipeline'
                SET step.subpipeline_json = $definition_json,
                    step.ports_json = $ports_json,
                    parent.updated_at = datetime()
                RETURN count(step) AS updated_count
                """,
                    flow_id=flow_id,
                    definition_json=definition_json,
                    ports_json=ports_value,
                ).single()
                if not updated or int(updated["updated_count"] or 0) != 1:
                    raise ValueError("Parent Subpipeline disappeared while attaching the pipeline")
                for old_port, new_port in compatibility["input_mapping"].items():
                    tx.run("""
                    MATCH (:STEP)-[connection:FLOWS_TO]->(step:STEP {flow_id:$flow_id})
                    WHERE step.type = 'subpipeline' AND connection.target_port = $old_port
                    SET connection.target_port = $new_port
                    """, flow_id=flow_id, old_port=old_port, new_port=new_port).consume()
                for old_port, new_port in compatibility["output_mapping"].items():
                    tx.run("""
                    MATCH (step:STEP {flow_id:$flow_id})-[connection:FLOWS_TO]->(:STEP)
                    WHERE step.type = 'subpipeline' AND connection.source_port = $old_port
                    SET connection.source_port = $new_port
                    """, flow_id=flow_id, old_port=old_port, new_port=new_port).consume()

            session.execute_write(attach)
            return jsonify({**response_payload, "attached": True}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error attaching reusable pipeline: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_save_pipeline_version', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_save_pipeline_version():
    """POST: save ``graph`` as a new named version of the design pipeline.

    Copies the graph's files to new MinIO snapshots first; a failed copy aborts
    the save with 500. The new version gets the provenance events of the active
    version and a "version_saved" event; it does not become active. The name
    defaults to "Version N". OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    graph = payload.get("graph") if isinstance(payload.get("graph"), dict) else {}

    try:
        with driver.session() as session:
            version_name = str(payload.get("name") or "").strip() or _default_pipeline_version_name(session)
            version_uid = str(uuid.uuid4())
            pipeline_uid = _ensure_design_pipeline(session)
            active_record = session.run("""
            MATCH (p:PIPELINE {uid: $pipeline_uid})
            RETURN coalesce(p.active_version_uid, $main_uid) AS active_version_uid
            """, pipeline_uid=pipeline_uid, main_uid=MAIN_VERSION_UID).single()
            source_version_uid = active_record["active_version_uid"] if active_record else MAIN_VERSION_UID
            graph_with_metadata = _graph_with_metadata(graph, graph.get("updated_at"))
            nodes = graph_with_metadata.get("nodes") if isinstance(graph_with_metadata.get("nodes"), list) else []
            edges = graph_with_metadata.get("edges") if isinstance(graph_with_metadata.get("edges"), list) else []
            # Files are copied before the version node exists; a failed copy aborts the save.
            file_snapshots = _snapshot_version_files(version_uid, graph_with_metadata)
            file_count = _count_graph_files(graph_with_metadata)
            graph_json = json.dumps(graph_with_metadata, ensure_ascii=False)
            record = session.run("""
            MATCH (p:PIPELINE {uid: $pipeline_uid})
            OPTIONAL MATCH (p)-[:HAS_VERSION]->(existing:PIPELINE_VERSION)
            WITH p, count(CASE WHEN coalesce(existing.is_main, false) = false THEN existing END) + 1 AS version_index
            CREATE (v:PIPELINE_VERSION {
                uid: $version_uid,
                name: $version_name,
                version: $version_name,
                version_index: version_index,
                is_main: false,
                node_count: $node_count,
                edge_count: $edge_count,
                file_count: $file_count,
                description: coalesce(p.description, ''),
                graph_json: $graph_json,
                file_snapshots_json: $file_snapshots_json,
                created_at: datetime(),
                updated_at: datetime()
            })
            MERGE (p)-[:HAS_VERSION]->(v)
            RETURN
              v.uid AS uid,
              v.name AS name,
              v.version AS version,
              v.version_index AS version_index,
              v.is_main AS is_main,
              v.node_count AS node_count,
              v.edge_count AS edge_count,
              v.file_count AS file_count,
              v.description AS description,
              toString(v.created_at) AS created_at,
              toString(v.updated_at) AS updated_at,
              toString(p.updated_at) AS pipeline_updated_at
            """, pipeline_uid=pipeline_uid,
                 version_uid=version_uid,
                 version_name=version_name,
                 node_count=len(nodes),
                 edge_count=len(edges),
                 file_count=file_count,
                 graph_json=graph_json,
                 file_snapshots_json=json.dumps(file_snapshots, ensure_ascii=False)).single()
            if record:
                _sync_version_graph_json_updated_at(
                    session,
                    version_uid,
                    record["updated_at"],
                    graph_with_metadata,
                )
                _copy_provenance_to_version(session, source_version_uid, version_uid)
                _record_provenance_event(
                    session,
                    "version_saved",
                    "manual",
                    f"Saved pipeline snapshot as version '{version_name}'.",
                    {
                        "source_version_uid": source_version_uid,
                        "new_version_uid": version_uid,
                        "node_count": len(nodes),
                        "edge_count": len(edges),
                        "file_count": file_count,
                    },
                    version_uid=version_uid,
                    version_name=version_name,
                )
            return jsonify({"version": record.data() if record else None}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error saving pipeline version: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_save_pipeline_main', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_save_pipeline_main():
    """POST: make the live steps match ``graph`` and store it as the Main version.

    Copies the files to Main's new MinIO snapshots and makes Main active. No
    provenance event. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    graph = payload.get("graph") if isinstance(payload.get("graph"), dict) else {}

    try:
        with driver.session() as session:
            sync_result = _sync_graph_to_session(
                session,
                graph,
                version_name=MAIN_VERSION_NAME,
                active_version_uid=MAIN_VERSION_UID,
            )
            version = _upsert_main_pipeline_version(
                session,
                sync_result["pipeline_uid"],
                graph,
                sync_result.get("updated_at"),
            )
            return jsonify({"version": version}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error saving main pipeline version: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_get_pipeline_version', methods=['GET'])
@require_auth
def neo4j_get_pipeline_version():
    """GET: the stored graph of version ``uid`` of the design pipeline; reads only.

    The canvas keeps Main's graph before an import that replaces Main while
    another version is open, so that Undo can put it back. 400 without uid,
    404 when not found.
    """
    version_uid = str(request.args.get("uid") or "").strip()
    if not version_uid:
        return jsonify({"error": "Missing version uid"}), 400
    try:
        with driver.session() as session:
            record = session.run("""
            MATCH (:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
            RETURN v.uid AS uid, v.name AS name, v.graph_json AS graph_json
            """, version_uid=version_uid).single()
        if not record:
            return jsonify({"error": f"Pipeline version not found: {version_uid}"}), 404
        try:
            graph = json.loads(record["graph_json"] or "{}")
        except ValueError:
            graph = {}
        graph = graph if isinstance(graph, dict) else {}
        graph.setdefault("nodes", [])
        graph.setdefault("edges", [])
        return jsonify({"version": {"uid": record["uid"], "name": record["name"]}, "graph": graph}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error reading pipeline version: %s", mask_credentials(str(e)))
        return internal_error_response(e)


def _active_version_uid(session, pipeline_uid: str) -> str:
    """The pipeline's active version uid; Main when none is stored."""
    record = session.run("""
    MATCH (p:PIPELINE {uid: $pipeline_uid})
    RETURN p.active_version_uid AS active_version_uid
    """, pipeline_uid=pipeline_uid).single()
    return str((record["active_version_uid"] if record else None) or MAIN_VERSION_UID)


@app.route('/neo4j_save_pipeline_active_version', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_save_pipeline_active_version():
    """POST: store ``graph`` in version ``uid`` (default Main), which must be the active version.

    The live steps are not changed. Copies the files to new MinIO snapshots.
    404 when a non-Main version does not exist; 409 (code inactive_version,
    with ``active_version_uid``) when ``uid`` is not the pipeline's active
    version. No provenance event. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    graph = payload.get("graph") if isinstance(payload.get("graph"), dict) else {}
    version_uid = str(payload.get("uid") or payload.get("version_uid") or MAIN_VERSION_UID).strip()
    version_name = str(payload.get("name") or payload.get("version_name") or "").strip()

    try:
        with driver.session() as session:
            pipeline_uid = _ensure_design_pipeline(session)
            if version_uid != MAIN_VERSION_UID:
                record = session.run("""
                MATCH (:PIPELINE {uid: $pipeline_uid})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
                RETURN v.name AS name
                """, pipeline_uid=pipeline_uid, version_uid=version_uid).single()
                if not record:
                    return jsonify({"error": f"Pipeline version not found: {version_uid}"}), 404
                version_name = version_name or record["name"] or ""

            # Only the active version follows the canvas. A client that still
            # names another version (for example after an import made Main
            # active) must read the overview again, not overwrite that version.
            active_uid = _active_version_uid(session, pipeline_uid)
            if version_uid != active_uid:
                return jsonify({
                    "error": "This version is no longer the active version, so it was not changed. Reload to see the active version.",
                    "code": "inactive_version",
                    "active_version_uid": active_uid,
                }), 409

            if version_uid == MAIN_VERSION_UID:
                version = _upsert_main_pipeline_version(session, pipeline_uid, graph, graph.get("updated_at"))
            else:
                version = _upsert_pipeline_version_snapshot(
                    session,
                    pipeline_uid,
                    version_uid,
                    version_name or MAIN_VERSION_NAME,
                    graph,
                    graph.get("updated_at"),
                )

            return jsonify({"version": version}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error saving active pipeline version: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_restore_pipeline_version', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_restore_pipeline_version():
    """POST: load version ``uid`` onto the canvas and make it the active version.

    Copies its file snapshots back to the step buckets (a failed copy is listed
    in ``file_restore``, not an error), replaces the live steps with its graph
    and records a "version_restored" event. 400 without uid, 404 when not found.
    OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    version_uid = str(payload.get("uid") or payload.get("version_uid") or "").strip()
    if not version_uid:
        return jsonify({"error": "Missing version uid"}), 400

    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE_VERSION"):
                return jsonify({"error": "No pipeline versions exist"}), 404
            record = session.run("""
            MATCH (:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
            RETURN
              v.uid AS uid,
              v.name AS name,
              v.version AS version,
              v.version_index AS version_index,
              coalesce(v.is_main, false) AS is_main,
              v.node_count AS node_count,
              v.edge_count AS edge_count,
              v.file_count AS file_count,
              v.description AS description,
              v.graph_json AS graph_json,
              toString(v.created_at) AS created_at,
              toString(v.updated_at) AS updated_at
            """, version_uid=version_uid).single()
            if not record:
                return jsonify({"error": f"Pipeline version not found: {version_uid}"}), 404
            graph_json = record["graph_json"] or "{}"
            try:
                graph = json.loads(graph_json)
            except Exception:
                graph = {}
            if not isinstance(graph, dict):
                graph = {}
            _sync_version_graph_json_updated_at(
                session,
                record["uid"],
                record["updated_at"],
                graph,
            )
            file_restore = _restore_version_file_snapshots(graph)
            sync_result = _sync_graph_to_session(
                session,
                graph,
                version_name=record["name"],
                active_version_uid=record["uid"],
                touch_pipeline_updated_at=False,
            )
            graph["updated_at"] = record["updated_at"]
            version = {
                "uid": record["uid"],
                "name": record["name"],
                "version": record["version"],
                "version_index": record["version_index"],
                "is_main": record["is_main"],
                "node_count": record["node_count"],
                "edge_count": record["edge_count"],
                "file_count": record["file_count"] if record["file_count"] is not None else _count_graph_files(graph),
                "description": record["description"],
                "created_at": record["created_at"],
                "updated_at": record["updated_at"],
                "pipeline_updated_at": sync_result.get("updated_at"),
            }
            _record_provenance_event(
                session,
                "version_restored",
                "manual",
                f"Restored version '{record['name']}' to the canvas.",
                {"version_uid": record["uid"], "version_name": record["name"]},
                version_uid=record["uid"],
                version_name=record["name"],
            )
            return jsonify({"version": version, "graph": graph, "file_restore": file_restore}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error restoring pipeline version: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_set_pipeline_version_as_main', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_set_pipeline_version_as_main():
    """POST: make version ``uid`` the new Main.

    Restores its file snapshots, replaces the live steps with its graph, saves
    that graph as Main with the source version's description, copies the
    source's provenance events to Main and records "main_version_updated". The
    source version stays. 400 without uid, 404 when not found.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    version_uid = str(payload.get("uid") or payload.get("version_uid") or "").strip()
    if not version_uid:
        return jsonify({"error": "Missing version uid"}), 400

    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE_VERSION"):
                return jsonify({"error": "No pipeline versions exist"}), 404
            record = session.run("""
            MATCH (:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
            RETURN
              v.uid AS uid,
              v.name AS name,
              v.version AS version,
              v.version_index AS version_index,
              coalesce(v.is_main, false) AS is_main,
              v.node_count AS node_count,
              v.edge_count AS edge_count,
              v.file_count AS file_count,
              v.description AS description,
              v.graph_json AS graph_json,
              toString(v.created_at) AS created_at,
              toString(v.updated_at) AS updated_at
            """, version_uid=version_uid).single()
            if not record:
                return jsonify({"error": f"Pipeline version not found: {version_uid}"}), 404

            try:
                graph = json.loads(record["graph_json"] or "{}")
            except Exception:
                graph = {}
            if not isinstance(graph, dict):
                graph = {}
            _sync_version_graph_json_updated_at(
                session,
                record["uid"],
                record["updated_at"],
                graph,
            )

            file_restore = _restore_version_file_snapshots(graph)
            sync_result = _sync_graph_to_session(
                session,
                graph,
                version_name=MAIN_VERSION_NAME,
                active_version_uid=MAIN_VERSION_UID,
            )
            graph["updated_at"] = sync_result.get("updated_at")
            main_version = _upsert_main_pipeline_version(
                session,
                sync_result["pipeline_uid"],
                graph,
                sync_result.get("updated_at"),
                description=record["description"] or "",
            )
            source_version = {
                "uid": record["uid"],
                "name": record["name"],
                "version": record["version"],
                "version_index": record["version_index"],
                "is_main": record["is_main"],
                "node_count": record["node_count"],
                "edge_count": record["edge_count"],
                "file_count": record["file_count"] if record["file_count"] is not None else _count_graph_files(graph),
                "description": record["description"],
                "created_at": record["created_at"],
                "updated_at": record["updated_at"],
            }
            _copy_provenance_to_version(session, record["uid"], MAIN_VERSION_UID)
            _record_provenance_event(
                session,
                "main_version_updated",
                "manual",
                f"Promoted version '{record['name']}' to Main.",
                {"source_version_uid": record["uid"], "source_version_name": record["name"]},
                version_uid=MAIN_VERSION_UID,
                version_name=MAIN_VERSION_NAME,
            )
            return jsonify({
                "version": main_version,
                "source_version": source_version,
                "graph": graph,
                "file_restore": file_restore,
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error setting pipeline version as Main: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_delete_pipeline_version', methods=['DELETE', 'OPTIONS'])
@require_auth
def neo4j_delete_pipeline_version():
    """DELETE: delete a saved version (``uid`` in the body or the query string).

    Main cannot be deleted (400). Removes the version's MinIO snapshots, then
    the node; when it was active, Main becomes active. Records a
    "version_deleted" event. 404 when not found. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(silent=True) or {}
    version_uid = str(
        payload.get("uid")
        or payload.get("version_uid")
        or request.args.get("uid")
        or request.args.get("version_uid")
        or ""
    ).strip()
    if not version_uid:
        return jsonify({"error": "Missing version uid"}), 400

    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE_VERSION"):
                return jsonify({"error": "No pipeline versions exist"}), 404
            candidate = session.run("""
            MATCH (:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
            RETURN coalesce(v.is_main, false) AS is_main
            """, version_uid=version_uid).single()
            if not candidate:
                return jsonify({"error": f"Pipeline version not found: {version_uid}"}), 404
            if candidate["is_main"]:
                return jsonify({"error": "Main pipeline version cannot be deleted"}), 400
            _delete_version_file_snapshots(version_uid)
            # Point the pipeline back to Main when it pointed to the deleted version.
            record = session.run("""
            MATCH (p:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
            WITH p, v, v.name AS deleted_name, p.active_version_uid = $version_uid AS deleted_was_active
            DETACH DELETE v
            WITH p, deleted_name, deleted_was_active
            CALL {
              WITH p, deleted_name
              OPTIONAL MATCH (p)-[:HAS_VERSION]->(remaining:PIPELINE_VERSION)
              RETURN
                count(remaining) AS remaining_count,
                sum(CASE WHEN remaining.name = deleted_name THEN 1 ELSE 0 END) AS same_name_remaining
            }
            OPTIONAL MATCH (p)-[:HAS_VERSION]->(mainVersion:PIPELINE_VERSION {uid: $main_uid})
            SET p.version = CASE
                WHEN p.version <> deleted_name THEN p.version
                WHEN same_name_remaining > 0 THEN p.version
                ELSE 'Main'
              END,
              p.active_version_uid = CASE
                WHEN p.active_version_uid <> $version_uid THEN p.active_version_uid
                ELSE 'main'
              END,
              p.description = CASE
                WHEN deleted_was_active THEN coalesce(mainVersion.description, '')
                ELSE p.description
              END,
              p.updated_at = datetime()
            RETURN
              deleted_name,
              remaining_count,
              p.version AS pipeline_version,
              toString(p.updated_at) AS pipeline_updated_at
            """, version_uid=version_uid, main_uid=MAIN_VERSION_UID).single()
            if not record:
                return jsonify({"error": f"Pipeline version not found: {version_uid}"}), 404
            _record_provenance_event(
                session,
                "version_deleted",
                "manual",
                f"Deleted saved version '{record['deleted_name']}'.",
                {
                    "deleted_uid": version_uid,
                    "deleted_name": record["deleted_name"],
                    "remaining_count": record["remaining_count"],
                },
            )
            return jsonify({
                "deleted_uid": version_uid,
                "deleted_name": record["deleted_name"],
                "remaining_count": record["remaining_count"],
                "pipeline_version": record["pipeline_version"],
                "pipeline_updated_at": record["pipeline_updated_at"],
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error deleting pipeline version: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_get_provenance_events', methods=['GET'])
@require_auth
def neo4j_get_provenance_events():
    """GET: return the provenance events of a version, oldest first.

    Query arg ``version_uid``, default the active version. Also returns the
    pipeline, the version and ``current_graph_snapshot``. Answers empty data
    when the workspace has no pipeline.
    """
    requested_version_uid = str(request.args.get("version_uid") or "").strip()
    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE"):
                return jsonify({
                    "pipeline": None,
                    "version": {"uid": requested_version_uid or MAIN_VERSION_UID, "name": MAIN_VERSION_NAME},
                    "events": [],
                }), 200

            pipeline_record = session.run("""
            MATCH (candidate:PIPELINE {status:'design'})
            OPTIONAL MATCH (candidate)-[:HAS_STEP]->(candidateStep:STEP)
            WITH candidate, count(candidateStep) AS step_count
            ORDER BY step_count DESC, candidate.updated_at DESC
            WITH collect(candidate)[0] AS p
            RETURN
              p.uid AS uid,
              coalesce(p.name, '') AS name,
              coalesce(p.label, '') AS label,
              coalesce(p.active_version_uid, $main_uid) AS active_version_uid,
              toString(p.created_at) AS created_at,
              toString(p.updated_at) AS updated_at
            """, main_uid=MAIN_VERSION_UID).single()
            if not pipeline_record:
                return jsonify({
                    "pipeline": None,
                    "version": {"uid": requested_version_uid or MAIN_VERSION_UID, "name": MAIN_VERSION_NAME},
                    "events": [],
                }), 200

            version_uid = requested_version_uid or pipeline_record["active_version_uid"] or MAIN_VERSION_UID
            version_record = session.run("""
            MATCH (p:PIPELINE {uid: $pipeline_uid})
            OPTIONAL MATCH (p)-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
            RETURN
              coalesce(v.uid, $version_uid) AS uid,
              CASE WHEN coalesce(v.uid, $version_uid) = $main_uid THEN $main_name ELSE coalesce(v.name, $main_name) END AS name,
              coalesce(v.description, '') AS description,
              toString(v.created_at) AS created_at,
              toString(v.updated_at) AS updated_at,
              v.graph_json AS graph_json
            """, pipeline_uid=pipeline_record["uid"],
                 version_uid=version_uid,
                 main_uid=MAIN_VERSION_UID,
                 main_name=MAIN_VERSION_NAME).single()

            version_payload = version_record.data() if version_record else {
                "uid": version_uid,
                "name": MAIN_VERSION_NAME if version_uid == MAIN_VERSION_UID else version_uid,
            }
            graph_json = version_payload.pop("graph_json", None)
            try:
                version_graph = json.loads(graph_json or "{}")
            except (TypeError, ValueError):
                version_graph = {}
            # The version's stored graph comes first; the live steps are used
            # only for the active version when it has no stored graph.
            if isinstance(version_graph, dict) and (
                isinstance(version_graph.get("nodes"), list)
                or isinstance(version_graph.get("edges"), list)
            ):
                current_graph_snapshot = _provenance_graph_snapshot_from_graph(version_graph)
            elif version_uid == pipeline_record["active_version_uid"]:
                current_graph_snapshot = _provenance_graph_snapshot(session, pipeline_record["uid"])
            else:
                current_graph_snapshot = _provenance_graph_snapshot_from_graph({})

            events = []
            if _label_exists(session, "PROVENANCE_EVENT"):
                result = session.run("""
                MATCH (:PIPELINE_VERSION {uid: $version_uid})-[:HAS_PROVENANCE]->(event:PROVENANCE_EVENT)
                RETURN
                  event.uid AS uid,
                  event.actor AS actor,
                  event.action AS action,
                  event.summary AS summary,
                  event.details_json AS details_json,
                  event.version_uid AS version_uid,
                  event.version_name AS version_name,
                  toString(event.created_at) AS created_at
                ORDER BY event.created_at ASC, event.uid ASC
                """, version_uid=version_uid)
                for record in result:
                    events.append({
                        "uid": record["uid"],
                        "actor": record["actor"],
                        "action": record["action"],
                        "summary": record["summary"],
                        "details": _event_details(record),
                        "version_uid": record["version_uid"],
                        "version_name": record["version_name"],
                        "created_at": record["created_at"],
                    })

            return jsonify({
                "pipeline": {
                    "uid": pipeline_record["uid"],
                    "name": pipeline_record["name"],
                    "label": pipeline_record["label"],
                    "active_version_uid": pipeline_record["active_version_uid"],
                    "created_at": pipeline_record["created_at"],
                    "updated_at": pipeline_record["updated_at"],
                },
                "version": version_payload,
                "events": events,
                "current_graph_snapshot": current_graph_snapshot,
            }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error loading provenance events: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_record_provenance_event', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_record_provenance_event():
    """POST: record one provenance event from ``action``, ``actor``, ``summary`` and ``details``.

    The event goes to ``version_uid`` or to the active version. OPTIONS answers
    200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    try:
        with driver.session() as session:
            _record_provenance_event(
                session,
                str(payload.get("action") or "change"),
                str(payload.get("actor") or "system"),
                str(payload.get("summary") or "Pipeline graph was modified."),
                payload.get("details") if isinstance(payload.get("details"), dict) else {},
                version_uid=str(payload.get("version_uid") or "").strip() or None,
                version_name=str(payload.get("version_name") or "").strip() or None,
            )
        return jsonify({"ok": True}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error recording provenance event: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_run_query', methods=['POST'])
@require_auth
def neo4j_run_query():
    """POST: run pipeline agent Cypher in the caller's workspace.

    Only in-process callers that pass INTERNAL_QUERY_CAPABILITY (graph_client)
    may use it; others get 403. Cypher that can reach nodes outside the
    workspace labels gets 400. The query types tool_call_rolled_back,
    preview_tool_calls_applied and tool_call_finished only update provenance. A
    write query type (AGENT_WRITE_QUERY_TYPES) is recorded as part of the
    agent's tool call event. ``parameters`` (an object) are passed to the
    driver as query parameters; names starting with ``inlumen_literal_`` are
    reserved for the literals that parameterize_literals lifts, and any other
    form gets 400. Returns the result rows as a JSON list; other errors reach
    the app's 500 handler.
    """
    if request.environ.get("inlumen.query_capability") is not INTERNAL_QUERY_CAPABILITY:
        return jsonify({"error": "Raw query submission is not available."}), 403
    data = request.json
    query = data['query']
    query_type = data.get("query_type")
    try:
        _validate_workspace_cypher(str(query))
        given_parameters = _query_parameters(data.get("parameters"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    with driver.session() as session:
        if query_type == "tool_call_rolled_back":
            # Not a graph query: the agent's tool put the graph back after a failed batch.
            _mark_agent_tool_call_rolled_back(session, _provenance_context_from_payload(data))
            return jsonify([])
        if query_type == "preview_tool_calls_applied":
            # The user accepted a preview: its tool calls now belong to this pipeline's history.
            _record_applied_preview_tool_calls(session, data.get("tool_calls"))
            return jsonify([])
        if query_type == "tool_call_finished":
            # Not a graph query either: one agent tool call ended; record how.
            _finish_agent_tool_call(session, _provenance_context_from_payload(data))
            return jsonify([])
        query, parameters = parameterize_literals(query)
        session_result = session.run(query, parameters={**given_parameters, **parameters})
        # We are assuming that the query returns something to jsonify
        results = [record.data() for record in session_result]
        if _mutation_query_type(query_type):
            _record_agent_tool_call(
                session,
                str(query_type),
                _provenance_context_from_payload(data),
                results,
            )
        return jsonify(results)

def _query_parameters(value: Any) -> dict[str, Any]:
    """Check the ``parameters`` object of an agent query; raise ValueError when it is not usable."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Query parameters must be an object.")
    for name in value:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError("Query parameter names must be identifiers.")
        if name.startswith("inlumen_literal_"):
            raise ValueError("Query parameter names starting with inlumen_literal_ are reserved.")
    return value


@app.route("/neo4j_update_node_position", methods=["POST"])
@require_auth
def neo4j_update_node_position():
    """POST: set ``x`` and ``y`` of the step ``flow_id`` and record a "node_moved" event.

    The values are stored as given. 400 without flow_id. The event is recorded
    also when no step matched.
    """
    payload = request.get_json(force=True) or {}
    flow_id = str(payload.get("flow_id") or "")
    x = payload.get("x")
    y = payload.get("y")
    if not flow_id:
        return jsonify({"error": "Missing flow_id"}), 400
    query = """
    MATCH (s:STEP {flow_id: $flow_id})
    SET s.x = $x,
        s.y = $y
    WITH s
    MATCH (p:PIPELINE)-[:HAS_STEP]->(s)
    SET p.updated_at = datetime()
    RETURN s.flow_id AS flow_id
    """
    try:
        with driver.session() as session:
            session.run(query, flow_id=flow_id, x=x, y=y)
            _record_provenance_event(
                session,
                "node_moved",
                "manual",
                f"Moved step {flow_id} on the canvas.",
                {"flow_id": flow_id, "x": x, "y": y},
            )
        return jsonify({"ok": True}), 200
    except Exception as e:
        return internal_error_response(e)


@app.route('/neo4j_sync_graph', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_sync_graph():
    """POST: make the stored steps, files and connections match ``graph``.

    422 when the document is malformed (graph_document). Steps not in ``graph``
    are deleted. ``active_version_uid`` (default Main) becomes the active
    version; 404 when that non-Main version does not exist. No provenance event.
    OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200

    payload = request.get_json(force=True) or {}
    graph = payload.get("graph")
    try:
        validate_graph_document(graph)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    active_version_uid = str(payload.get("active_version_uid") or payload.get("version_uid") or MAIN_VERSION_UID).strip() or MAIN_VERSION_UID
    version_name = str(payload.get("version_name") or payload.get("active_version_name") or "").strip()

    try:
        with driver.session() as session:
            pipeline_uid = _ensure_design_pipeline(session)
            if active_version_uid == MAIN_VERSION_UID:
                version_name = MAIN_VERSION_NAME
            elif not version_name:
                record = session.run("""
                MATCH (:PIPELINE {uid: $pipeline_uid})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $version_uid})
                RETURN v.name AS name
                """, pipeline_uid=pipeline_uid, version_uid=active_version_uid).single()
                if not record:
                    return jsonify({"error": f"Pipeline version not found: {active_version_uid}"}), 404
                version_name = record["name"] or MAIN_VERSION_NAME

            result = session.execute_write(
                lambda tx: _sync_graph_to_session(
                    tx,
                    graph,
                    version_name=version_name,
                    active_version_uid=active_version_uid,
                )
            )
        return jsonify(result), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error syncing visible graph: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_check_graph_files', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_check_graph_files():
    """POST: list the files of ``graph`` that are not in this workspace's file storage.

    Reads only; nothing is stored. The canvas calls it before an import, so
    that file references of another installation are found before anything
    changes. Answers {"missing": [{"node_id", "label", "filename"}]}; 503 when
    the file storage cannot be read. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    payload = request.get_json(force=True) or {}
    graph = payload.get("graph") if isinstance(payload.get("graph"), dict) else {}
    try:
        return jsonify({"missing": _missing_graph_files(graph)}), 200
    except TooManyFilesToCheck as e:
        return jsonify({"error": f"{e} Import a design with fewer attached files."}), 413
    except Exception as e:
        return internal_error_response(e, "The file storage could not be read to check the files.", status_code=503, code="storage_unavailable")


@app.route('/neo4j_restore_graph_history', methods=['POST', 'OPTIONS'])
@require_auth
def neo4j_restore_graph_history():
    """POST: replace the stored graph with an undo or redo snapshot from the browser.

    Body: ``graph``, ``direction`` (undo or redo, else 400) and optional
    ``details``; 422 for a malformed graph. Records an "undo_applied" or
    "redo_applied" event in the same transaction. OPTIONS answers 200 {}.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200

    payload = request.get_json(force=True) or {}
    graph = payload.get("graph")
    try:
        validate_graph_document(graph)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    direction = str(payload.get("direction") or "").strip().lower()
    if direction not in {"undo", "redo"}:
        return jsonify({"error": "direction must be 'undo' or 'redo'"}), 400
    details = payload.get("details") if isinstance(payload.get("details"), dict) else {}

    try:
        with driver.session() as session:
            def restore_history(tx):
                result = _sync_graph_to_session(tx, graph)
                action = f"{direction}_applied"
                summary = (
                    "Restored the previous graph snapshot with Undo."
                    if direction == "undo"
                    else "Restored the next graph snapshot with Redo."
                )
                _record_provenance_event(
                    tx,
                    action,
                    "manual",
                    summary,
                    {
                        **details,
                        "direction": direction,
                        "restored_node_count": result.get("node_count", 0),
                        "restored_edge_count": result.get("edge_count", 0),
                    },
                )
                return result, action

            result, action = session.execute_write(restore_history)
        return jsonify({
            **result,
            "provenance_action": action,
        }), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error restoring graph history: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_get_graph', methods=['GET'])
@require_auth
def neo4j_get_graph():
    """GET: return the design pipeline as a canvas graph (nodes, edges, settings, pipeline).

    With several design pipelines, the one with the most steps, then the newest,
    is used. Subpipeline steps get the graph of the reusable pipeline they
    reference. Returns an empty graph when the workspace has no pipeline.
    """
    LOGGER.debug("[neo4j_api.py] Received request to get graph (ReactFlow export-like).")
    query = """
    MATCH (candidate:PIPELINE {status:'design'})
    OPTIONAL MATCH (candidate)-[:HAS_STEP]->(candidateStep:STEP)
    WITH candidate, count(candidateStep) AS step_count
    ORDER BY step_count DESC, candidate.updated_at DESC
    WITH collect({pipeline: candidate, step_count: step_count}) AS ranked,
         count(candidate) AS design_pipeline_count
    WITH ranked[0].pipeline AS p,
         ranked[0].step_count AS pipeline_step_count,
         design_pipeline_count
    OPTIONAL MATCH (p)-[:HAS_STEP]->(s:STEP)
    OPTIONAL MATCH (s)-[r:FLOWS_TO]->(t:STEP)
    OPTIONAL MATCH (s)-[:HAS_FILE]->(f:FILE)
    WITH
      p,
      design_pipeline_count,
      pipeline_step_count,
      s,
      t,
      r,
      collect(DISTINCT f { .filename, .bucket, .role, .snapshot_bucket, .snapshot_object, added_at: toString(f.added_at) }) AS files_for_step
    RETURN
      toString(p.updated_at) AS updated_at,
      p {
        .uid,
        .name,
        .label,
        .description,
        .version,
        .active_version_uid,
        .settings_json,
        .status,
        .last_run_id,
        .last_run_status,
        .last_run_engine,
        .last_run_snapshot_sha256,
        last_run_started_at: toString(p.last_run_started_at),
        last_run_finished_at: toString(p.last_run_finished_at),
        .last_run_duration_ms,
        .last_run_output_count,
        .last_run_error,
        created_at: toString(p.created_at),
        updated_at: toString(p.updated_at)
      } AS pipeline,
      design_pipeline_count,
      pipeline_step_count,
      collect(DISTINCT {
        step: s,
        files: files_for_step
      }) AS step_rows,
      collect(DISTINCT {
        source: s.flow_id,
        target: t.flow_id,
        source_port: r.source_port,
        target_port: r.target_port
      }) AS flows
    """

    try:
        with driver.session() as session:
            if not _label_exists(session, "PIPELINE"):
                return jsonify({
                    "updated_at": None,
                    "nodes": [],
                    "edges": [],
                    "viewport": {"x": 0, "y": 0, "zoom": 1}
                }), 200
            record = session.run(query).single()
            if not record:
                return jsonify({
                    "updated_at": None,
                    "nodes": [],
                    "edges": [],
                    "viewport": {"x": 0, "y": 0, "zoom": 1}
                }), 200

            updated_at = record["updated_at"]
            pipeline = record["pipeline"] or {}
            settings = {}
            if isinstance(pipeline, dict):
                settings_json = pipeline.get("settings_json")
                if isinstance(settings_json, str) and settings_json.strip():
                    try:
                        parsed_settings = json.loads(settings_json)
                        settings = parsed_settings if isinstance(parsed_settings, dict) else {}
                    except Exception:
                        settings = {}
                pipeline["design_pipeline_count"] = record["design_pipeline_count"]
                pipeline["step_count"] = record["pipeline_step_count"]
                if pipeline.get("last_run_id"):
                    pipeline["last_run"] = {
                        "run_id": pipeline.get("last_run_id"),
                        "status": pipeline.get("last_run_status"),
                        "engine": pipeline.get("last_run_engine"),
                        "snapshot_sha256": pipeline.get(
                            "last_run_snapshot_sha256"
                        ),
                        "started_at": pipeline.get("last_run_started_at"),
                        "finished_at": pipeline.get("last_run_finished_at"),
                        "duration_ms": pipeline.get("last_run_duration_ms"),
                        "output_count": pipeline.get("last_run_output_count"),
                        "error": pipeline.get("last_run_error"),
                    }
                active_version_uid = pipeline.get("active_version_uid")
                if isinstance(active_version_uid, str) and active_version_uid.strip() == MAIN_VERSION_UID:
                    # Main is always called "Main", also before its version
                    # node exists (a new workspace). Reading the name from the
                    # node made the graph change from None to "Main" when a
                    # later write created that node, which the editor took for
                    # an edit by another session (issue #299).
                    pipeline["active_version_name"] = MAIN_VERSION_NAME
                elif isinstance(active_version_uid, str) and active_version_uid.strip():
                    active_version_record = session.run("""
                    MATCH (:PIPELINE {status:'design'})-[:HAS_VERSION]->(v:PIPELINE_VERSION {uid: $active_version_uid})
                    RETURN v.name AS name
                    """, active_version_uid=active_version_uid.strip()).single()
                    pipeline["active_version_name"] = active_version_record["name"] if active_version_record else None
            step_rows = record["step_rows"] or []
            flows = record["flows"] or []

            # step_node calls this to load a referenced reusable pipeline.
            def resolve_reusable(pipeline_uid, legacy_version_uid):
                records = _reusable_pipeline_records(session, pipeline_uid, legacy_version_uid)
                return records[0] if records else None

            nodes = []
            for row in step_rows:
                s = row.get("step") if row else None
                if s is None:
                    continue
                node = step_node(
                    dict(s.items()),
                    row.get("files") or [],
                    resolve_reusable=resolve_reusable,
                )
                if node is not None:
                    nodes.append(node)

            edges = flow_edges(flows, nodes)

            return jsonify({
                "updated_at": updated_at,
                "pipeline": pipeline,
                "settings": settings,
                "nodes": nodes,
                "edges": edges,
                "viewport": {"x": 0, "y": 0, "zoom": 1}
            }), 200

    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing neo4j_get_graph: %s", mask_credentials(str(e)))
        return internal_error_response(e)

@app.route('/neo4j_delete_node/<uid>', methods=['DELETE', 'OPTIONS'])
@require_auth
def delete_node(uid):
    """DELETE: delete the STEP with ``uid`` and its connections.

    Not reachable: /neo4j_delete_node/<flow_id> has the same URL rule and is
    registered first.
    """
    if request.method == 'OPTIONS':
        return jsonify({}), 200
    query = """
        MATCH (n:STEP { uid: $uid })
        DETACH DELETE n
    """
    LOGGER.info("[neo4j_api.py] Deleting node with uid=%s", uid)
    try:
        with driver.session() as session:
            session.run(query, {"uid": uid})
        return jsonify({"status": f"Node with uid={uid} deleted"}), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error deleting node: %s", mask_credentials(str(e)))
        return internal_error_response(e)


@app.route('/neo4j_update_name', methods=['POST'])
@require_auth
def neo4j_update_name():
    """POST: set ``name`` on the STEP with ``uid`` and return the matched steps as a list.

    No provenance event; the pipeline's updated_at stays.
    """
    data = request.json
    name = data.get("name", "")
    uid = data.get("uid", "")
   
    query = """
        MATCH (d:STEP { uid: $uid })
        SET d.name = $name
        RETURN d
    """
    LOGGER.debug("[neo4j_api.py] Received query to execute in Neo4j:\n%s", query)
    try:
        with driver.session() as session:
            session_result = session.run(query, {"uid": uid, "name": name})
            results = [record["d"] for record in session_result] 
            return jsonify([dict(r) for r in results]), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)
    

@app.route('/neo4j_update_description', methods=['POST'])
@require_auth
def neo4j_update_description():
    """POST: set ``description`` on the STEP with ``uid`` and return the matched steps as a list.

    No provenance event; the pipeline's updated_at stays.
    """
    data = request.json
    description = data.get("description", "")
    uid = data.get("uid", "")
   
    query = """
        MATCH (d:STEP { uid: $uid })
        SET d.description = $description
        RETURN d
    """
    LOGGER.debug("[neo4j_api.py] Received query to execute in Neo4j:\n%s", query)
    try:
        with driver.session() as session:
            session_result = session.run(query, {"uid": uid, "description": description})
            results = [record["d"] for record in session_result] 
            return jsonify([dict(r) for r in results]), 200
    except Exception as e:
        LOGGER.error("[neo4j_api.py] Error executing Neo4j query: %s", mask_credentials(str(e)))
        return internal_error_response(e)
