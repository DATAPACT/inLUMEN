"""FastAPI app of the runner: the private HTTP API for background pipeline runs.

The backend calls these routes with the runner service key and a workspace
header (security.py). The work is done by manager.PipelineRunManager, which
this module builds at import time from environment variables. Route handlers
have comments instead of docstrings, because FastAPI would copy a docstring
into the served OpenAPI document.
"""
from __future__ import annotations

import os
import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from .request_diagnostics import RequestDiagnosticsMiddleware

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status

from .artifacts import PipelineArtifactStore
from .dagster_executor import CodegenDagsterExecutor
from .manager import (
    PipelineRunCapacityError,
    PipelineRunConflict,
    PipelineRunManager,
)
from .models import (
    CreatePipelineRunRequest,
    PipelineRunEventsResponse,
    PipelineRunListResponse,
    PipelineRunRecord,
    RunnerCapabilities,
)
from .run_summaries import Neo4jRunSummaryStore
from .security import configured_key, require_service_api_key, workspace_context
from .store import PipelineRunStore

DEFAULT_RUNNER_STATE = (
    Path(__file__).resolve().parents[1] / "state" / "pipeline-runs.sqlite3"
)
RUN_STORE = PipelineRunStore(
    os.getenv("DATABASE_URL")
    or os.getenv("RUNNER_JOB_DB_PATH", str(DEFAULT_RUNNER_STATE))
)
RUN_ARTIFACT_STORE = PipelineArtifactStore(
    os.getenv("RUNNER_ARTIFACT_ROOT", str(DEFAULT_RUNNER_STATE.parent / "artifacts"))
)
RUN_SUMMARY_STORE = Neo4jRunSummaryStore()
RUN_MANAGER = PipelineRunManager(
    RUN_STORE,
    adapter=os.getenv("RUNNER_ADAPTER", "disabled").strip().lower(),
    executor=CodegenDagsterExecutor(),
    artifact_store=RUN_ARTIFACT_STORE,
    max_outstanding_runs=int(os.getenv("RUNNER_MAX_OUTSTANDING_RUNS", "4")),
    max_global_outstanding_runs=int(
        os.getenv("RUNNER_MAX_GLOBAL_OUTSTANDING_RUNS", "50")
    ),
    summary_store=RUN_SUMMARY_STORE,
)
SERVICE_AUTH = [Depends(require_service_api_key)]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Recover runs at start-up and every 20 seconds; close clients at shutdown.

    The periodic pass picks up runs whose worker lease expired, for example
    after another runner replica stopped.
    """
    await RUN_MANAGER.reconcile_interrupted()
    async def reconcile():
        while True:
            await asyncio.sleep(20)
            await RUN_MANAGER.reconcile_interrupted()
    recovery = asyncio.create_task(reconcile())
    try:
        yield
    finally:
        recovery.cancel()
        await asyncio.gather(recovery, return_exceptions=True)
        RUN_SUMMARY_STORE.close()
        close = getattr(RUN_MANAGER.executor, "aclose", None)
        if close:
            await close()


app = FastAPI(
    title="inLUMEN Pipeline Runner",
    version="1.0.0rc1",
    description="Durable background pipeline-run lifecycle and execution adapters.",
    lifespan=lifespan,
)
app.add_middleware(RequestDiagnosticsMiddleware)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


# Ready only when the service key is set; without it every /v1 route answers 503.
@app.get("/ready")
def ready() -> dict[str, str]:
    if not configured_key():
        raise HTTPException(
            status_code=503, detail="Runner service authentication is not configured."
        )
    return {"status": "ready"}


@app.get(
    "/v1/pipeline-runs/capabilities",
    response_model=RunnerCapabilities,
    dependencies=SERVICE_AUTH,
)
def capabilities(
    workspace_id: Annotated[str, Depends(workspace_context)],
) -> dict:
    return RUN_MANAGER.capabilities(workspace_id)


# The codegen worker's counts are fetched at most every 2 seconds and shared
# by all callers of /v1/pipeline-runs/workload.
_WORKLOAD_CACHE: dict = {}
_WORKLOAD_LOCK = asyncio.Lock()


@app.get("/v1/pipeline-runs/workload", dependencies=SERVICE_AUTH)
async def workload(workspace_id: Annotated[str, Depends(workspace_context)]) -> dict:
    """Global anonymous counts; per-run endpoints remain workspace scoped."""
    outstanding = RUN_MANAGER._outstanding_run_count()
    result = {"outstanding_runs": outstanding,
              "max_outstanding_runs": RUN_MANAGER.max_global_outstanding_runs,
              "worker_available": False}
    observe = getattr(RUN_MANAGER.executor, "workload", None)
    if observe:
        try:
            async with _WORKLOAD_LOCK:
                if time.monotonic() - _WORKLOAD_CACHE.get("at", 0) >= 2:
                    try:
                        remote = await observe()
                    except Exception:
                        remote = None
                    # Cache failures too: a worker outage must not produce one
                    # serialized timeout per observing browser.
                    _WORKLOAD_CACHE.update(at=time.monotonic(), value=remote)
                remote = _WORKLOAD_CACHE["value"]
            if not isinstance(remote, dict):
                return result
            active = max(int(remote["active_runs"]), 0)
            result.update(active_runs=active,
                          queued_runs=max(int(remote["queued_runs"]), 0),
                          max_active_runs=max(int(remote["max_active_runs"]), 1),
                          observed_at=remote["observed_at"], worker_available=True)
        except Exception:
            # Loss of telemetry must not reject a user's run or invent zero activity.
            pass
    return result


# Start a run. Errors: 400 workspace mismatch, 409 idempotency key reused for
# another snapshot, 429 capacity full, 422 invalid snapshot, 503 execution not
# configured. A repeated idempotency key returns the existing run.
@app.post(
    "/v1/pipeline-runs",
    response_model=PipelineRunRecord,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=SERVICE_AUTH,
)
async def create_pipeline_run(
    request: CreatePipelineRunRequest,
    workspace_id: Annotated[str, Depends(workspace_context)],
) -> dict:
    try:
        if request.workspace_id != workspace_id:
            raise HTTPException(
                status_code=400,
                detail="Run workspace does not match the authenticated service context.",
            )
        record, _created = await RUN_MANAGER.start(request)
        return record
    except PipelineRunConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PipelineRunCapacityError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "message": str(exc),
                "code": "pipeline_run_capacity_full",
                "limit": exc.limit,
                "outstanding": exc.outstanding,
            },
            headers={"Retry-After": "5"},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get(
    "/v1/pipeline-runs",
    response_model=PipelineRunListResponse,
    dependencies=SERVICE_AUTH,
)
def list_pipeline_runs(
    workspace_id: Annotated[str, Depends(workspace_context)],
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    return {"runs": RUN_MANAGER.list(limit=limit, workspace_id=workspace_id)}


# Cancel the workspace's active runs and delete all its run records and payloads.
@app.delete(
    "/v1/pipeline-runs",
    dependencies=SERVICE_AUTH,
)
async def clear_pipeline_runs(
    workspace_id: Annotated[str, Depends(workspace_context)],
) -> dict[str, int]:
    return await RUN_MANAGER.clear_all(workspace_id)


@app.get(
    "/v1/pipeline-runs/{run_id}",
    response_model=PipelineRunRecord,
    dependencies=SERVICE_AUTH,
)
def get_pipeline_run(
    run_id: str,
    workspace_id: Annotated[str, Depends(workspace_context)],
) -> dict:
    record = RUN_MANAGER.get(run_id, workspace_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Pipeline run was not found.")
    return record


# Events with an id greater than ``after``; ``next_cursor`` is the last event id.
@app.get(
    "/v1/pipeline-runs/{run_id}/events",
    response_model=PipelineRunEventsResponse,
    dependencies=SERVICE_AUTH,
)
def get_pipeline_run_events(
    run_id: str,
    workspace_id: Annotated[str, Depends(workspace_context)],
    after: int = Query(default=0, ge=0),
) -> dict:
    payload = RUN_MANAGER.events(run_id, after=after, workspace_id=workspace_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="Pipeline run was not found.")
    return payload


# Request cancellation; a run that has already finished is returned unchanged.
@app.delete(
    "/v1/pipeline-runs/{run_id}",
    response_model=PipelineRunRecord,
    dependencies=SERVICE_AUTH,
)
async def cancel_pipeline_run(
    run_id: str,
    workspace_id: Annotated[str, Depends(workspace_context)],
) -> dict:
    record = await RUN_MANAGER.cancel(run_id, workspace_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Pipeline run was not found.")
    return record


# Bytes of an output kept by the runner, optionally a window (offset, length).
# Outputs in object storage give 404 here; the backend reads them directly.
@app.get(
    "/v1/pipeline-runs/{run_id}/outputs/{output_path:path}",
    dependencies=SERVICE_AUTH,
)
def download_pipeline_run_output(
    run_id: str,
    output_path: str,
    workspace_id: Annotated[str, Depends(workspace_context)],
    offset: Annotated[int, Query(ge=0)] = 0,
    length: Annotated[int | None, Query(ge=0)] = None,
    disposition: Annotated[str, Query(pattern="^(attachment|inline)$")] = "attachment",
) -> Response:
    payload = RUN_MANAGER.output(
        run_id, output_path, workspace_id, offset=offset, length=length
    )
    if payload is None:
        raise HTTPException(status_code=404, detail="Pipeline output was not found.")
    body, content_type, filename, size = payload
    safe_filename = filename.replace('"', "").replace("\\", "")
    return Response(
        content=body,
        media_type=content_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{safe_filename}"',
            "X-InLumen-Output-Size": str(size),
            "X-InLumen-Output-Offset": str(min(offset, size)),
        },
    )


# The executable bundle of the run as a zip; files with unsafe paths are left out.
@app.get(
    "/v1/pipeline-runs/{run_id}/bundle",
    dependencies=SERVICE_AUTH,
)
def download_pipeline_run_bundle(
    run_id: str,
    workspace_id: Annotated[str, Depends(workspace_context)],
) -> Response:
    body = RUN_MANAGER.bundle_zip(run_id, workspace_id)
    if body is None:
        raise HTTPException(status_code=404, detail="Pipeline run was not found.")
    return Response(
        content=body,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="inlumen-dagster-run-{run_id}.zip"'
            )
        },
    )
