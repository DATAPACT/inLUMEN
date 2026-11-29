"""Serialize graph transactions per workspace and reject stale browser writes.

Each workspace has one WORKSPACE_REVISION node with a counter. neo4j_api's
_WorkspaceSession calls lock_revision at the start of every transaction and
finish_revision before the commit. The revision reaches the browser as the
ETag header (neo4j_api.graph_revision_headers), and the browser sends it back
in If-Match.
"""
from flask import g, has_request_context, request


class GraphRevisionConflict(ValueError):
    """The If-Match revision of a write does not match the stored revision."""

    pass


def lock_revision(tx, workspace_id: str) -> tuple[int, bool]:
    """Lock the workspace revision row in ``tx`` and check the If-Match header.

    Creates the row with revision 0 when it is missing. Returns the stored
    revision and whether the request method is a write (not GET, HEAD or
    OPTIONS). A write whose If-Match differs from the stored revision sets
    ``g.graph_revision_conflict`` and raises GraphRevisionConflict; a write
    without If-Match is not checked.
    """
    # The unique workspace constraint makes the MERGE a single lock resource.
    row = tx.run("""
        MERGE (r:WORKSPACE_REVISION {workspace_id: $workspace_id})
        ON CREATE SET r.revision = 0
        SET r.lock = coalesce(r.lock, 0) + 1
        RETURN r.revision AS revision
    """, workspace_id=workspace_id).single()
    revision = int(row["revision"])
    mutation = has_request_context() and request.method not in {"GET", "HEAD", "OPTIONS"}
    expected = request.headers.get("If-Match") if has_request_context() else None
    if mutation and expected is not None and expected != f'"{revision}"':
        g.graph_revision_conflict = revision
        raise GraphRevisionConflict("The graph changed in another session. Reload before applying this edit.")
    return revision, mutation


def finish_revision(tx, workspace_id: str, revision: int, mutation: bool) -> None:
    """Add one to the stored revision when ``mutation`` is true.

    Sets ``g.graph_revision`` to the final revision inside a request, so that
    the after-request hook can send it as the ETag.
    """
    if mutation:
        revision += 1
        tx.run("MATCH (r:WORKSPACE_REVISION {workspace_id:$workspace_id}) SET r.revision=$revision",
               workspace_id=workspace_id, revision=revision).consume()
    if has_request_context():
        g.graph_revision = revision
