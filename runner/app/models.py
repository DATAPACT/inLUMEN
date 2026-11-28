"""Request and response models of the runner HTTP API (main.py).

The classes have no docstrings on purpose: FastAPI copies a model's docstring
into the served OpenAPI document, so notes on them are kept as comments.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

RunStatus = Literal[
    "queued",
    "preparing",
    "running",
    "cancelling",
    "succeeded",
    "partial",
    "failed",
    "cancelled",
]


# The backend sends the canvas graph together with the Dagster bundle it
# generated from that graph. ``bundle_manifest["nodes"]`` maps each Dagster
# asset key to the canvas node (``flow_id``) that produced it.
class PipelineSnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    graph: dict[str, Any]
    pipeline_id: str | None = None
    pipeline_version: str | None = None
    active_version_uid: str | None = None
    bundle_files: list[dict[str, Any]]
    bundle_manifest: dict[str, Any]


class PipelineExecutionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # "reuse" takes earlier results of unchanged steps; "refresh" runs every step.
    cache: Literal["reuse", "refresh"] = "reuse"
    # Run this step and every step after it again, reusing the rest.
    rerun_from: str | None = Field(default=None, min_length=1, max_length=200)


# ``runtime_secrets`` are passed to the execution service; the runner does not
# store them, and keeps only their names in the run record.
class CreatePipelineRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot: PipelineSnapshotRequest
    execution_options: PipelineExecutionOptions = Field(default_factory=PipelineExecutionOptions)
    workspace_id: str = Field(default="local-workspace", min_length=1, max_length=160)
    requested_by: str = Field(default="local-user", min_length=1, max_length=160)
    idempotency_key: str | None = Field(default=None, max_length=200)
    runtime_secrets: dict[str, str] = Field(default_factory=dict, repr=False)


class PipelineSnapshotDescriptor(BaseModel):
    snapshot_id: str
    graph_sha256: str
    bundle_sha256: str
    pipeline_id: str | None = None
    pipeline_version: str | None = None
    active_version_uid: str | None = None
    node_count: int = Field(ge=0)
    edge_count: int = Field(ge=0)


class PipelineRunEvent(BaseModel):
    id: int = Field(ge=1)
    timestamp: str
    type: str
    status: RunStatus | None = None
    message: str | None = None
    node_id: str | None = None
    flow_id: str | None = None


class PipelineRunError(BaseModel):
    code: str
    message: str
    details: Any | None = None


class PipelineRunRecord(BaseModel):
    # Extra fields are allowed so that undeclared record fields such as
    # ``progress`` reach the client.
    model_config = ConfigDict(extra="allow")

    schema_version: Literal["inlumen.pipeline-run@1"]
    run_id: str
    workspace_id: str = "local-workspace"
    requested_by: str = "local-user"
    status: RunStatus
    engine: str
    execution_mode: str
    snapshot: PipelineSnapshotDescriptor
    created_at: str
    updated_at: str
    started_at: str | None = None
    finished_at: str | None = None
    cancel_requested_at: str | None = None
    event_cursor: int = Field(default=0, ge=0)
    error: PipelineRunError | None = None
    result: dict[str, Any] | None = None


class PipelineRunListResponse(BaseModel):
    runs: list[PipelineRunRecord]


class PipelineRunEventsResponse(BaseModel):
    run_id: str
    events: list[PipelineRunEvent]
    next_cursor: int = Field(ge=0)


class RunnerCapabilities(BaseModel):
    background_runs: bool
    execution_available: bool
    adapter: str
    execution_mode: str
    max_outstanding_runs: int = Field(ge=1)
    outstanding_run_count: int = Field(ge=0)
    available_run_slots: int = Field(ge=0)
    summary_persistence: bool
    message: str | None = None
