"""Object-storage names for pipeline run artifacts, shared by backend and codegen.

Run outputs live in one bucket per workspace, under ``runs/<run_id>/``. The
public output path is kept as the object key suffix, so a run's outputs and
their keys map one to one. The code generation service writes run outputs and
step receipts with these names; the backend checks output references against
them, reads the outputs and deletes a run's objects.

Source file. The copies in backend/run_artifact_names.py and
codegen/app/run_artifact_names.py are written by scripts/sync_shared.py; edit
this file and run the script.
"""

import hashlib

LOCAL_WORKSPACE_ID = "local-workspace"
RUN_ARTIFACTS_PREFIX = "runs"


def run_artifacts_bucket(workspace_id):
    """Return the bucket name of a workspace.

    The local workspace has a fixed name. Other workspace ids are replaced by
    the first 20 hex characters of their SHA-256, so the name is always a valid
    bucket name and does not contain the workspace id.
    """
    workspace_id = str(workspace_id or LOCAL_WORKSPACE_ID)
    if workspace_id == LOCAL_WORKSPACE_ID:
        return "run-artifacts-local"
    digest = hashlib.sha256(workspace_id.encode("utf-8")).hexdigest()[:20]
    return f"run-artifacts-ws-{digest}"


def run_prefix(run_id):
    """Return ``runs/<run_id>/``; raises ValueError for an id that could leave the run's prefix."""
    run_id = str(run_id or "").strip()
    if not run_id or "/" in run_id or run_id in {".", ".."}:
        raise ValueError(f"Unsafe run id for object storage: {run_id!r}")
    return f"{RUN_ARTIFACTS_PREFIX}/{run_id}/"


def run_output_key(run_id, output_path):
    """Return the object key of a run output.

    Raises ValueError for an absolute path or a path with empty, ``.`` or
    ``..`` segments.
    """
    path = str(output_path or "").strip()
    parts = path.split("/")
    if not path or path.startswith("/") or any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Unsafe run output path: {output_path!r}")
    return run_prefix(run_id) + path


def step_receipt_key(run_id, flow_id):
    """Return the object key of the JSON receipt of one step (canvas node) of a run."""
    flow = str(flow_id or "").strip()
    if not flow or "/" in flow:
        raise ValueError(f"Unsafe step id: {flow_id!r}")
    return run_prefix(run_id) + f"steps/{flow}.json"
