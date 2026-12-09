"""Validation, repair and execution of generated deployment bundles.

main.py calls ``validate_deployment_bundle_files`` for
``/v1/validate/deployment-bundle``: the bundle files are written to a temporary
directory, checked (structure, Argo workflow, Dagster project), optionally
repaired, and, for a Dagster run, built and materialized in a locked-down
Docker container. Run outputs are then published by run_artifact_store and
step results are reused through step_cache. Progress and cancellation state of
executions is kept in memory in this process. ``main`` is a command-line tool.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io

from .run_artifact_store import RunArtifactStore
from .step_cache import CacheMode, StepCache, StepCachePlan, plan_step_cache
from inlumen.codegen.workspace import EXECUTION_WORKSPACE
import json
import mimetypes
import os
import logging
import re
import shutil
import subprocess
import tempfile
import uuid
import threading
import time
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

import docker
from docker.errors import DockerException, ImageNotFound
from requests.exceptions import ReadTimeout

from inlumen.codegen.resource_policy import (
    RESOURCE_ADMISSION,
    host_allocatable_resources,
    profile_allocation,
    select_resource_profile,
)

try:
    import yaml
except ImportError:  # pragma: no cover - service image installs PyYAML.
    yaml = None


SUPPORTED_BUNDLE_MANIFEST_VERSIONS = frozenset(
    {"inlumen.deployment-bundle@1", "inlumen.deployment-bundle@2", "inlumen.deployment-bundle@3"}
)
SUPPORTED_RUN_SPEC_VERSIONS = frozenset(
    {"inlumen.run-spec@1", "inlumen.run-spec@2", "inlumen.run-spec@3", "inlumen.run-spec@4"}
)

_ACTIVE_DEPLOYMENT_PROCESSES: dict[str, subprocess.Popen[str]] = {}
_CANCELLED_DEPLOYMENT_EXECUTIONS: set[str] = set()
_DEPLOYMENT_EXECUTION_PROGRESS: dict[str, dict[str, Any]] = {}
_DEPLOYMENT_PROCESS_LOCK = threading.RLock()


# Dagster instance settings for runs started from inLUMEN (not for exported
# bundles, whose Dagster UI shows captured step logs).
# By default Dagster writes a step's log lines to a file and copies them to the
# console with `tail -F`, which it stops as soon as the step ends: lines written
# in the last second or so are lost (dagster-io/dagster#23336). The runner
# builds the node.* events from those STEP_START/STEP_SUCCESS lines, so short
# steps went missing from Pipeline activity. The no-op manager leaves step
# output on the console as it is written. Telemetry is off, which also removes
# Dagster's welcome banner from the run log.
RUN_DAGSTER_INSTANCE_YAML = """compute_logs:
  module: dagster._core.storage.noop_compute_log_manager
  class: NoOpComputeLogManager
telemetry:
  enabled: false
"""


_NODE_STEP_EVENT_LINE = re.compile(
    r"-\s+node_[A-Za-z0-9_]+\s+-\s+STEP_(?:START|SUCCESS|FAILURE)\b"
)
_LOG_TAIL_CHARS = 12000
_KEPT_STEP_EVENT_LINES = 400


def _tail_keeping_step_events(logs: str, limit: int = _LOG_TAIL_CHARS) -> str:
    """Return the log tail without losing per-node STEP_* lines from the cut part.

    Verbose steps can push early STEP_SUCCESS lines out of the tail, and the
    runner builds node.completed events from those lines.
    """
    if len(logs) <= limit:
        return logs
    kept = [
        line.strip()
        for line in logs[:-limit].splitlines()
        if _NODE_STEP_EVENT_LINE.search(line)
    ][-_KEPT_STEP_EVENT_LINES:]
    if not kept:
        return logs[-limit:]
    return "\n".join(kept) + "\n" + logs[-limit:]


def observe_host_capacity() -> None:
    """Probe Docker once so the workload view shows the host's real slots."""
    if RESOURCE_ADMISSION.has_capacity():
        return
    try:
        RESOURCE_ADMISSION.observe_capacity(
            host_allocatable_resources(docker.from_env().info())
        )
    except (DockerException, OSError):
        pass


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _set_deployment_progress(
    execution_id: str | None,
    phase: str,
    message: str,
    *,
    terminal: bool = False,
    **details: Any,
) -> None:
    """Merge a progress update into the in-memory table read by ``deployment_execution_progress``.

    Extra keyword arguments become fields of the entry. When the table holds
    more than 256 executions, the 128 least recently updated ones are dropped.
    """
    if not execution_id:
        return
    now = _utc_now_iso()
    with _DEPLOYMENT_PROCESS_LOCK:
        current = _DEPLOYMENT_EXECUTION_PROGRESS.setdefault(
            execution_id,
            {"execution_id": execution_id, "created_at": now},
        )
        current.update(
            {
                "phase": phase,
                "message": message,
                "updated_at": now,
                "terminal": terminal,
                **details,
            }
        )
        if len(_DEPLOYMENT_EXECUTION_PROGRESS) > 256:
            oldest_ids = sorted(
                _DEPLOYMENT_EXECUTION_PROGRESS,
                key=lambda item: str(
                    _DEPLOYMENT_EXECUTION_PROGRESS[item].get("updated_at") or ""
                ),
            )[:128]
            for stale_id in oldest_ids:
                if stale_id != execution_id:
                    _DEPLOYMENT_EXECUTION_PROGRESS.pop(stale_id, None)


def finish_deployment_execution(
    execution_id: str | None,
    *,
    succeeded: bool,
) -> None:
    """Record the final progress state of an execution, so that observers see that it ended."""
    _set_deployment_progress(
        execution_id,
        "completed" if succeeded else "failed",
        "Dagster execution completed."
        if succeeded
        else "Dagster execution stopped with an error.",
        terminal=True,
    )


def deployment_execution_progress(execution_id: str) -> dict[str, Any]:
    """Return private live execution state and a bounded container log tail."""
    with _DEPLOYMENT_PROCESS_LOCK:
        payload = dict(
            _DEPLOYMENT_EXECUTION_PROGRESS.get(execution_id)
            or {
                "execution_id": execution_id,
                "phase": "pending",
                "message": "Execution is waiting for the isolated runtime.",
                "terminal": False,
            }
        )
    payload["observed_at"] = _utc_now_iso()
    queue = RESOURCE_ADMISSION.snapshot(execution_id)
    payload["queue_position"] = queue["queue_position"]
    if queue["queue_position"] is not None:
        payload.update(phase="waiting_for_capacity", message="Waiting for execution capacity. Your run will start automatically.")
        # Waiting jobs have no containers. Avoid inspecting Docker for every waiter.
        return payload
    client = None
    try:
        client = docker.from_env()
        containers = client.containers.list(
            all=True,
            filters={"label": f"inlumen.codegen.run_id={execution_id}"},
        )
        if containers:
            container = max(
                containers,
                key=lambda item: (
                    str(item.status) == "running",
                    str(item.attrs.get("Created") or ""),
                ),
            )
            payload["container_status"] = str(container.status)
            payload["logs"] = container.logs(
                stdout=True,
                stderr=True,
                tail=240,
            ).decode("utf-8", errors="replace")[-16000:]
    except DockerException as exc:
        payload["observation_warning"] = str(exc)
    finally:
        if client is not None:
            client.close()
    return payload


def _run_tool_network(client) -> str | None:
    """Name of the Docker network that a pipeline run joins, if there is one.

    A run starts on Docker's default network, apart from the application's own
    services. A tool that is only reachable on a private Docker network (a
    plugin deployed next to inLUMEN) joins the network named by
    INLUMEN_RUN_TOOL_NETWORK; the run then joins it too. The network is
    optional: when it is unset or does not exist, the run keeps the default.
    """
    name = os.getenv("INLUMEN_RUN_TOOL_NETWORK", "").strip()
    if not name:
        return None
    try:
        found = client.networks.list(names=[name])
    except DockerException:
        return None
    # Docker matches names as substrings; only the exact network counts.
    if any(getattr(network, "name", None) == name for network in found):
        return name
    return None


# The reviewed-model prefetch runs in this fixed image, never in the
# pipeline's own image: that image installs the Tasks' requirements, and the
# prefetch has write access to the model store that other runs read.
MODEL_PREFETCH_DOCKERFILE = """FROM python:3.11-slim
RUN pip install --no-cache-dir huggingface_hub==1.25.1 hf-xet==1.8.0
"""


def _model_store_volume() -> str:
    """Docker volume that holds the reviewed model snapshots.

    Reviewed models are pinned to a commit and verified by hash, and only the
    trusted prefetch writes to the store, so one store serves every
    workspace: a model is downloaded once per deployment. Set
    ``INLUMEN_MODEL_STORE_SCOPE=workspace`` to keep a store per workspace.
    """
    volume = os.getenv("INLUMEN_MODEL_STORE_VOLUME", "inlumen_model_store").strip()
    if os.getenv("INLUMEN_MODEL_STORE_SCOPE", "shared").strip().lower() == "workspace":
        volume += "-ws-" + hashlib.sha256(EXECUTION_WORKSPACE.get().encode()).hexdigest()[:20]
    return volume


def _model_prefetch_image(client) -> str:
    """Tag of the trusted prefetch image, built once from MODEL_PREFETCH_DOCKERFILE.

    ``INLUMEN_MODEL_PREFETCH_IMAGE`` names a prebuilt image instead, for hosts
    that cannot build one.
    """
    configured = os.getenv("INLUMEN_MODEL_PREFETCH_IMAGE", "").strip()
    if configured:
        return configured
    digest = hashlib.sha256(MODEL_PREFETCH_DOCKERFILE.encode("utf-8")).hexdigest()[:16]
    tag = f"inlumen-model-prefetch:{digest}"
    try:
        client.images.get(tag)
    except ImageNotFound:
        client.images.build(
            fileobj=io.BytesIO(MODEL_PREFETCH_DOCKERFILE.encode("utf-8")),
            tag=tag,
            rm=True,
            forcerm=True,
        )
    return tag


def _hub_token_environment() -> dict[str, str]:
    """The operator's Hugging Face token, when the service has one.

    ``HF_TOKEN`` in the codegen service environment (the deployment's .env)
    is optional. Anonymous Hub downloads are heavily rate limited, so with a
    token model downloads in pipeline runs are much faster. The token is
    visible to the Task code of every run; use a read-only token.
    """
    token = os.getenv("HF_TOKEN", "").strip()
    return {"HF_TOKEN": token} if token else {}


def _workspace_model_cache(bundle_root: Path) -> Path | None:
    """Host directory that keeps downloaded models between runs of a workspace.

    Task code downloads Hub models (and other library caches) at run time.
    A cache per job meant that every run downloaded the same models again.
    The cache is shared by the runs of one workspace only, next to the job
    directories so that the Docker host sees the same path. Set
    ``INLUMEN_RUN_MODEL_CACHE=false`` to go back to a cache per job.
    """
    if os.getenv("INLUMEN_RUN_MODEL_CACHE", "true").strip().lower() in {
        "0", "false", "no", "off",
    }:
        return None
    workspace_key = hashlib.sha256(EXECUTION_WORKSPACE.get().encode()).hexdigest()[:20]
    cache_root = bundle_root.parent / "inlumen-model-cache"
    cache = cache_root / workspace_key
    if cache_root.is_symlink() or cache.is_symlink():
        raise ValueError("Model cache directory must not be a symbolic link")
    for directory in (cache, cache / "huggingface", cache / "cache"):
        directory.mkdir(parents=True, exist_ok=True)
        # Runs use UID 65532; files they create keep that owner.
        directory.chmod(0o777)
    return cache


def _isolated_runtime_environment(
    runtime_secrets: dict[str, str] | None,
    *,
    has_models: bool,
) -> dict[str, str]:
    """Build the environment for the non-root, read-only execution container.

    The container intentionally has a read-only root filesystem.  Several
    otherwise-local ML dependencies still create a user cache while loading a
    model. Model downloads and their temporary files can exceed the small /tmp
    tmpfs, so use a job-owned disk-backed mount for writable state.
    """
    environment = {
        **_hub_token_environment(),
        **(runtime_secrets or {}),
        "DAGSTER_HOME": "/runtime/dagster-home",
        "HOME": "/runtime/home",
        "XDG_CACHE_HOME": "/runtime/cache",
        "TMPDIR": "/runtime/tmp",
        "HF_HOME": "/runtime/huggingface",
        "HF_HUB_CACHE": "/runtime/huggingface/hub",
        "HF_HUB_OFFLINE": str((runtime_secrets or {}).get("HF_HUB_OFFLINE", "0")),
        "TRANSFORMERS_OFFLINE": str((runtime_secrets or {}).get("TRANSFORMERS_OFFLINE", "0")),
        "HF_HUB_DISABLE_XET": str((runtime_secrets or {}).get("HF_HUB_DISABLE_XET", "0")),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    }
    if has_models:
        # Reviewed adapters resolve pinned snapshots directly from this read-only
        # store. Its presence does not mean every uploaded Task's model is cached.
        # Keep Hub downloads enabled and pointed at the writable job cache.
        environment["INLUMEN_MODEL_ROOT"] = "/models"
    return environment


def prepare_deployment_execution(execution_id: str) -> None:
    """Register a fresh execution id before dispatching validation work."""
    if not execution_id:
        return
    with _DEPLOYMENT_PROCESS_LOCK:
        _CANCELLED_DEPLOYMENT_EXECUTIONS.discard(execution_id)
    _set_deployment_progress(
        execution_id,
        "accepted",
        "Execution request accepted.",
    )


def cancel_deployment_execution(execution_id: str) -> None:
    """Cancel the active Dagster/install subprocess for an execution.

    The execution is marked cancelled, which the execution checks between its
    phases and while it waits for capacity. A subprocess started by ``_run`` is
    terminated, and killed after 5 seconds. Containers are not stopped here;
    main.py also calls ``cancel_sandbox_run``, which removes the containers
    labeled with the execution id.
    """
    if not execution_id:
        return
    with _DEPLOYMENT_PROCESS_LOCK:
        _CANCELLED_DEPLOYMENT_EXECUTIONS.add(execution_id)
        process = _ACTIVE_DEPLOYMENT_PROCESSES.get(execution_id)
    _set_deployment_progress(
        execution_id,
        "cancelling",
        "Cancellation was requested.",
    )
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _deployment_execution_cancelled(execution_id: str | None) -> bool:
    if not execution_id:
        return False
    with _DEPLOYMENT_PROCESS_LOCK:
        return execution_id in _CANCELLED_DEPLOYMENT_EXECUTIONS


def _dagster_project_root(path: Path) -> Path:
    candidate = path.expanduser().resolve()
    if (candidate / "pyproject.toml").is_file() and (candidate / "src").is_dir():
        return candidate
    child = candidate / "dagster_project"
    if (child / "pyproject.toml").is_file() and (child / "src").is_dir():
        return child.resolve()
    canonical_child = candidate / "dagster"
    if (canonical_child / "pyproject.toml").is_file() and (
        canonical_child / "src"
    ).is_dir():
        return canonical_child.resolve()
    raise FileNotFoundError(
        f"Could not find a generated dagster_project under {candidate}"
    )


def _bundle_root(path: Path) -> Path:
    candidate = path.expanduser().resolve()
    if (candidate / "bundle-manifest.json").is_file():
        return candidate
    if (
        candidate.name in {"dagster", "dagster_project"}
        and (candidate.parent / "bundle-manifest.json").is_file()
    ):
        return candidate.parent
    if candidate.suffix.lower() in {".yaml", ".yml"}:
        return candidate.parent
    return candidate


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def _run(
    command: list[str],
    *,
    cwd: Path,
    timeout_seconds: int,
    env: dict[str, str] | None = None,
    execution_id: str | None = None,
) -> dict[str, Any]:
    """Run a command on the host and return a step report (command, return code, output, ok).

    Output and errors are combined. A timeout kills the process. With an
    execution id, the process is registered so that
    ``cancel_deployment_execution`` can stop it, and a cancelled execution
    reports ``ok`` False with ``cancelled``. Launch errors are reported, not
    raised.
    """
    if _deployment_execution_cancelled(execution_id):
        return {
            "command": command,
            "returncode": None,
            "output": "Execution cancelled before command launch.",
            "ok": False,
            "cancelled": True,
        }
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        if execution_id:
            with _DEPLOYMENT_PROCESS_LOCK:
                if execution_id in _CANCELLED_DEPLOYMENT_EXECUTIONS:
                    process.terminate()
                _ACTIVE_DEPLOYMENT_PROCESSES[execution_id] = process
        try:
            output, _stderr = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            output, _stderr = process.communicate()
            return {
                "command": command,
                "returncode": None,
                "output": f"Command timed out after {timeout_seconds}s.\n{output}",
                "ok": False,
            }
        cancelled = _deployment_execution_cancelled(execution_id)
        return {
            "command": command,
            "returncode": process.returncode,
            "output": output,
            "ok": process.returncode == 0 and not cancelled,
            **({"cancelled": True} if cancelled else {}),
        }
    except OSError as exc:
        return {
            "command": command,
            "returncode": None,
            "output": str(exc),
            "ok": False,
        }
    finally:
        if execution_id:
            with _DEPLOYMENT_PROCESS_LOCK:
                active = _ACTIVE_DEPLOYMENT_PROCESSES.get(execution_id)
                if active is locals().get("process"):
                    _ACTIVE_DEPLOYMENT_PROCESSES.pop(execution_id, None)


def _validation_script() -> str:
    return r"""
import json
import sys

import dagster as dg
from inlumen_dagster_project.definitions import defs

definitions = defs() if callable(defs) else defs
asset_keys = sorted(str(key.to_user_string()) for key in definitions.resolve_asset_graph().get_all_asset_keys())
print(json.dumps({"asset_keys": asset_keys}, indent=2))
"""


def _materialize_script() -> str:
    return r"""
import importlib.util

import dagster as dg

if importlib.util.find_spec("inlumen_dagster_project.run") is not None:
    # Multiprocess job: independent branches run in parallel, capped by
    # INLUMEN_MAX_PARALLEL_STEPS.
    from inlumen_dagster_project.run import main
    raise SystemExit(main())

# Bundles exported before the parallel run job materialize serially.
from inlumen_dagster_project.definitions import defs

definitions = defs() if callable(defs) else defs
assets = list(definitions.assets or [])
resources = dict(definitions.resources or {})
result = dg.materialize(assets, resources=resources, raise_on_error=False)
if not result.success:
    raise SystemExit(1)
"""


def parallel_step_limit(cpu: int, *, has_models: bool) -> int:
    """Nodes that may run at once inside one execution container.

    Parallel nodes share the container's memory limit; steps that load local
    models can each need gigabytes, so those pipelines keep one node at a time.
    """
    return 1 if has_models else max(1, int(cpu))


def _prepare_worker_directories(root: Path) -> None:
    """Make only this job's writable directories accessible to UID 65532.

    Exported bundles include per-node output directories (with .gitkeep).
    Preparing just the mount root leaves those extracted directories unwritable.
    Never follow links from a bundle into another job or the control plane.
    """
    if root.is_symlink():
        raise ValueError("Worker directory must not be a symbolic link")
    root.mkdir(parents=True, exist_ok=True)
    directories = [root]
    for parent, names, files in os.walk(root, followlinks=False):
        for name in names + files:
            entry = Path(parent) / name
            if entry.is_symlink():
                raise ValueError("Worker directory must not contain symbolic links")
        directories.extend(Path(parent) / name for name in names)
    for directory in directories:
        directory.chmod(0o777)


def _isolated_dagster_execution(
    project_root: Path,
    *,
    execution_id: str,
    timeout_seconds: int,
    runtime_secrets: dict[str, str] | None,
    materialize: bool = True,
) -> dict[str, Any]:
    """Build and materialize the generated project outside the control plane.

    Steps: choose a resource profile, wait for capacity (RESOURCE_ADMISSION),
    build or reuse an image tagged with a hash of the bundle, prefetch
    reviewed models when the project declares them, then run the Dagster job
    in a container as a non-root user with a read-only root filesystem, no
    capabilities and memory and CPU limits. With ``materialize`` False only the
    asset graph is loaded. ``timeout_seconds`` is one deadline for the wait for
    capacity, the model prefetch and the pipeline container; the image build
    has no time limit. Returns a report with ``ok``, ``steps`` and ``errors``;
    Docker errors are reported, not raised. The container and the reserved
    capacity are released in every case.
    """
    bundle_root = _bundle_root(project_root)
    dockerfile = project_root / "Dockerfile"
    execution_dockerfile = project_root / "Dockerfile.inlumen-run"
    # BuildKit cache mounts only optimize the exported image build. The Docker
    # SDK can use the legacy builder, so native execution derives an equivalent
    # no-cache Dockerfile without changing dependencies or runtime source.
    execution_dockerfile.write_text(
        dockerfile.read_text(encoding="utf-8").replace(
            "RUN --mount=type=cache,target=/root/.cache/uv ", "RUN "
        ),
        encoding="utf-8",
    )
    dockerfile_relative = execution_dockerfile.relative_to(bundle_root).as_posix()
    workspace_dir = bundle_root / "workspaces"
    output_dir = bundle_root / "outputs"
    input_dir = bundle_root / "inputs"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    input_dir.mkdir(parents=True, exist_ok=True)
    _prepare_worker_directories(workspace_dir)
    _prepare_worker_directories(output_dir)
    # Lives inside this job's workspace: excluded from snapshot hashing and
    # result artifacts. Model and library caches are mounted over it from the
    # workspace's own cache (_workspace_model_cache); no cache is shared
    # across workspaces.
    runtime_dir = workspace_dir / ".runtime"
    for name in ("home", "cache", "tmp", "dagster-home", "huggingface"):
        (runtime_dir / name).mkdir(parents=True, exist_ok=True)
    (runtime_dir / "dagster-home" / "dagster.yaml").write_text(
        RUN_DAGSTER_INSTANCE_YAML, encoding="utf-8"
    )
    _prepare_worker_directories(runtime_dir)
    report: dict[str, Any] = {
        "project_root": str(project_root),
        "package_manager": "container-image",
        "execution_isolation": "docker",
        "ok": False,
        "steps": [],
    }
    client = None
    container = None
    allocation: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout_seconds
    try:
        _set_deployment_progress(
            execution_id,
            "selecting_resources",
            "Selecting an execution resource profile.",
        )
        if _deployment_execution_cancelled(execution_id):
            report["errors"] = ["Dagster execution was cancelled."]
            return report
        client = docker.from_env()
        profile, profile_reason = select_resource_profile(project_root)
        capacity = host_allocatable_resources(client.info())
        RESOURCE_ADMISSION.observe_capacity(capacity)
        requested_allocation = profile_allocation(
            profile,
            capacity,
            reason=profile_reason,
        )

        def report_capacity_wait(available: dict[str, int]) -> None:
            _set_deployment_progress(
                execution_id,
                "waiting_for_capacity",
                "Waiting for execution-worker capacity.",
                resource_profile=profile.name,
                resource_cpu=requested_allocation["cpu"],
                resource_memory_bytes=requested_allocation["memory_bytes"],
                resource_reason=profile_reason,
                queue_position=available["queue_position"],
            )

        allocation = RESOURCE_ADMISSION.acquire(
            execution_id,
            requested_allocation,
            deadline=deadline,
            cancelled=lambda: _deployment_execution_cancelled(execution_id),
            on_wait=report_capacity_wait,
        )
        if allocation is None:
            report["errors"] = [
                "Dagster execution was cancelled while waiting for capacity."
                if _deployment_execution_cancelled(execution_id)
                else "Dagster execution timed out while waiting for worker capacity."
            ]
            return report
        report["resource_profile"] = {
            key: allocation[key]
            for key in (
                "profile",
                "description",
                "reason",
                "cpu",
                "memory_bytes",
                "host_cpu",
                "host_memory_bytes",
                "reserved_cpu",
                "reserved_memory_bytes",
            )
        }
        _set_deployment_progress(
            execution_id,
            "building_runtime",
            "Building the isolated Dagster runtime.",
            resource_profile=allocation["profile"],
            resource_cpu=allocation["cpu"],
            resource_memory_bytes=allocation["memory_bytes"],
            resource_reason=allocation["reason"],
            queue_position=None,
            admitted_at=_utc_now_iso(),
        )
        snapshot_digest = hashlib.sha256()
        for snapshot_file in sorted(
            item for item in bundle_root.rglob("*") if item.is_file()
        ):
            relative = snapshot_file.relative_to(bundle_root)
            if relative.parts[0] in {"outputs", "workspaces"}:
                continue
            if snapshot_file == execution_dockerfile:
                continue
            snapshot_digest.update(relative.as_posix().encode("utf-8"))
            snapshot_digest.update(b"\0")
            snapshot_digest.update(snapshot_file.read_bytes())
            snapshot_digest.update(b"\0")
        snapshot_hash = snapshot_digest.hexdigest()[:20]
        image_tag = f"inlumen-dagster-run:{snapshot_hash}"
        image_started = time.monotonic()
        try:
            image = client.images.get(image_tag)
            if image.attrs.get("Config", {}).get("Labels", {}).get("inlumen.pipeline.snapshot") != snapshot_hash:
                image = None
        except ImageNotFound:
            image = None
        image_cache_hit = image is not None
        build_logs = []
        if image is None:
            image, build_logs = client.images.build(
                path=str(bundle_root),
                dockerfile=dockerfile_relative,
                tag=image_tag,
                rm=True,
                forcerm=True,
                container_limits={
                    "memory": int(allocation["memory_bytes"]),
                    "memswap": int(allocation["memory_bytes"]),
                    "cpusetcpus": ",".join(str(cpu) for cpu in range(int(allocation["cpu"]))),
                },
                labels={"inlumen.pipeline.snapshot": snapshot_hash},
            )
        build_output = "\n".join(
            str(item.get("stream") or item.get("error") or "").rstrip()
            for item in build_logs
            if isinstance(item, dict)
            and str(item.get("stream") or item.get("error") or "").strip()
        )
        report["steps"].append(
            {
                "name": "image_build",
                "duration_seconds": round(time.monotonic() - image_started, 3),
                "cache_hit": image_cache_hit,
                "command": ["docker", "build", "-f", dockerfile_relative, "."],
                "returncode": 0,
                "output": build_output[-12000:],
                "ok": True,
            }
        )
        if _deployment_execution_cancelled(execution_id):
            report["errors"] = ["Dagster execution was cancelled."]
            return report
        model_requirements = project_root / "model-requirements.json"
        model_prefetch = project_root / "model_prefetch.py"
        model_volume = _model_store_volume()
        has_models = model_requirements.is_file() and model_prefetch.is_file()
        if has_models:
            model_started = time.monotonic()
            _set_deployment_progress(
                execution_id,
                "prefetching_models",
                "Preparing reviewed model files for offline execution.",
            )
            prefetch_environment = {
                "HF_HOME": "/models/huggingface",
                "HF_HUB_CACHE": "/models/huggingface",
                "HF_HUB_DISABLE_XET": os.getenv("HF_HUB_DISABLE_XET", "0"),
                "HF_HUB_ETAG_TIMEOUT": os.getenv("HF_HUB_ETAG_TIMEOUT", "30"),
                "HF_HUB_DOWNLOAD_TIMEOUT": os.getenv(
                    "HF_HUB_DOWNLOAD_TIMEOUT", "600"
                ),
                "HF_HUB_OFFLINE": "0",
                "TRANSFORMERS_OFFLINE": "0",
                **_hub_token_environment(),
                "INLUMEN_MODEL_ROOT": "/models",
                "INLUMEN_MODEL_REQUIREMENTS": "/prefetch/model-requirements.json",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
            }
            # The script and the list of models are generated by inLUMEN, not
            # by a Task; they are mounted read-only into the trusted image.
            container = client.containers.run(
                _model_prefetch_image(client),
                command=["python", "/prefetch/model_prefetch.py"],
                working_dir="/prefetch",
                detach=True,
                remove=False,
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                pids_limit=256,
                mem_limit=int(allocation["memory_bytes"]),
                memswap_limit=int(allocation["memory_bytes"]),
                nano_cpus=int(allocation["cpu"]) * 1_000_000_000,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=256m"},
                environment=prefetch_environment,
                volumes={
                    model_volume: {"bind": "/models", "mode": "rw"},
                    str(model_prefetch.resolve()): {
                        "bind": "/prefetch/model_prefetch.py",
                        "mode": "ro",
                    },
                    str(model_requirements.resolve()): {
                        "bind": "/prefetch/model-requirements.json",
                        "mode": "ro",
                    },
                },
                stdout=True,
                stderr=True,
                labels={"inlumen.codegen.run_id": execution_id},
            )
            try:
                prefetch_result = container.wait(
                    timeout=max(int(deadline - time.monotonic()), 1)
                )
            except ReadTimeout:
                container.kill()
                report["errors"] = ["Reviewed model prefetch timed out."]
                return report
            prefetch_logs = container.logs(stdout=True, stderr=True).decode(
                "utf-8", errors="replace"
            )
            prefetch_status = int(prefetch_result.get("StatusCode", 1))
            report["steps"].append(
                {
                    "name": "model_prefetch",
                    "duration_seconds": round(time.monotonic() - model_started, 3),
                    "command": [
                        "python",
                        "/prefetch/model_prefetch.py",
                    ],
                    "returncode": prefetch_status,
                    "output": prefetch_logs[-12000:],
                    "ok": prefetch_status == 0,
                }
            )
            container.remove(force=True)
            container = None
            if prefetch_status != 0:
                report["errors"] = ["Reviewed model prefetch failed."]
                return report
        _set_deployment_progress(
            execution_id,
            "starting_pipeline",
            "Starting the Dagster pipeline inside the isolated runtime.",
        )
        environment = _isolated_runtime_environment(
            runtime_secrets,
            has_models=has_models,
        )
        environment.update({
            name: str(allocation["cpu"])
            for name in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS")
        })
        environment["INLUMEN_MAX_PARALLEL_STEPS"] = str(
            parallel_step_limit(int(allocation["cpu"]), has_models=has_models)
        )
        step_cache_dir = STEP_CACHE_DIRS.get(execution_id)
        if step_cache_dir is not None:
            environment["INLUMEN_STEP_CACHE_DIR"] = STEP_CACHE_MOUNT
        model_cache = _workspace_model_cache(bundle_root)
        execution_volumes = {
            **(
                {str(step_cache_dir.resolve()): {"bind": STEP_CACHE_MOUNT, "mode": "ro"}}
                if step_cache_dir is not None
                else {}
            ),
            str(runtime_dir.resolve()): {
                "bind": "/runtime",
                "mode": "rw",
            },
            # Mounted over /runtime: Hub models and library caches stay
            # for the next run of the same workspace.
            **(
                {
                    str((model_cache / "huggingface").resolve()): {
                        "bind": "/runtime/huggingface",
                        "mode": "rw",
                    },
                    str((model_cache / "cache").resolve()): {
                        "bind": "/runtime/cache",
                        "mode": "rw",
                    },
                }
                if model_cache is not None
                else {}
            ),
            str(input_dir.resolve()): {
                "bind": "/workspace/inputs",
                "mode": "ro",
            },
            str(output_dir.resolve()): {
                "bind": "/workspace/outputs",
                "mode": "rw",
            },
            str(workspace_dir.resolve()): {
                "bind": "/workspace/workspaces",
                "mode": "rw",
            },
            **(
                {model_volume: {"bind": "/models", "mode": "ro"}}
                if has_models
                else {}
            ),
        }
        tool_network = _run_tool_network(client)
        container = client.containers.run(
            image.id,
            command=["python", "-c", _materialize_script() if materialize else _validation_script()],
            working_dir="/workspace/dagster",
            user="65532:65532",
            detach=True,
            remove=False,
            read_only=True,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            pids_limit=256,
            mem_limit=int(allocation["memory_bytes"]),
            memswap_limit=int(allocation["memory_bytes"]),
            nano_cpus=int(allocation["cpu"]) * 1_000_000_000,
            tmpfs={"/tmp": "rw,noexec,nosuid,size=256m,mode=1777"},
            environment=environment,
            volumes=execution_volumes,
            stdout=True,
            stderr=True,
            labels={"inlumen.codegen.run_id": execution_id},
            **({"network": tool_network} if tool_network else {}),
        )
        _set_deployment_progress(
            execution_id,
            "running_pipeline",
            "Dagster is executing pipeline nodes.",
        )
        try:
            result = container.wait(timeout=max(int(deadline - time.monotonic()), 1))
        except ReadTimeout:
            container.kill()
            report["steps"].append(
                {
                    "name": "dagster_materialize",
                    "command": ["python", "-c", "<dagster materialize>"],
                    "returncode": None,
                    "output": f"Dagster execution timed out after {timeout_seconds}s.",
                    "ok": False,
                }
            )
            report["errors"] = ["Dagster asset materialization timed out."]
            return report
        logs = container.logs(stdout=True, stderr=True).decode(
            "utf-8", errors="replace"
        )
        status_code = int(result.get("StatusCode", 1))
        cancelled = _deployment_execution_cancelled(execution_id)
        report["steps"].append(
            {
                "name": "dagster_materialize",
                "command": ["python", "-c", "<dagster materialize>"],
                "returncode": status_code,
                "output": _tail_keeping_step_events(logs),
                "ok": status_code == 0 and not cancelled,
                **({"cancelled": True} if cancelled else {}),
            }
        )
        if cancelled:
            report["errors"] = ["Dagster execution was cancelled."]
            return report
        if status_code != 0:
            report["errors"] = ["Dagster asset materialization failed."]
            return report
        report["ok"] = True
        return report
    except (DockerException, OSError, ValueError) as exc:
        report["errors"] = [f"Isolated Dagster execution failed: {exc}"]
        return report
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except DockerException:
                pass
        if client is not None:
            client.close()
        if allocation is not None:
            RESOURCE_ADMISSION.release(execution_id)


def validate_dagster_project(
    path: Path,
    *,
    materialize: bool = True,
    reinstall: bool = False,
    skip_install: bool = False,
    timeout_seconds: int = 900,
    runtime_secrets: dict[str, str] | None = None,
    execution_id: str | None = None,
) -> dict[str, Any]:
    """Check the generated Dagster project and run it in the isolated container.

    ``reinstall`` and ``skip_install`` are accepted and ignored. Raises
    FileNotFoundError when no Dagster project is found under ``path``.
    """
    project_root = _dagster_project_root(path)
    pyproject = (project_root / "pyproject.toml").read_text(encoding="utf-8")
    dockerfile = project_root / "Dockerfile"
    if not dockerfile.is_file():
        return {"ok": False, "errors": ["Generated Dagster project requires a Dockerfile."], "steps": []}
    dockerfile_text = dockerfile.read_text(encoding="utf-8")
    if '"dagster", "dev"' in dockerfile_text and 'dagster-webserver' not in pyproject:
        return {"ok": False, "errors": ["dagster dev requires dagster-webserver."], "steps": []}
    # Validation imports arbitrary project Python too; it must use the same
    # isolation boundary as a materialized run, even for CLI/export callers.
    return _isolated_dagster_execution(
        project_root,
        execution_id=execution_id or "validation-" + uuid.uuid4().hex,
        timeout_seconds=timeout_seconds,
        runtime_secrets=runtime_secrets,
        materialize=materialize,
    )


def _load_json(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


TABLE_FORMATS = {"csv", "tsv", "parquet", "xlsx", "xls", "arrow", "feather"}
JSON_FORMATS = {"json", "jsonl", "ndjson"}
TEXT_FORMATS = {
    "txt",
    "md",
    "markdown",
    "xml",
    "yaml",
    "yml",
    "html",
    "htm",
    "rtf",
    "log",
}
IMAGE_FORMATS = {
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "bmp",
    "tif",
    "tiff",
    "svg",
}
AUDIO_FORMATS = {"aac", "flac", "m4a", "mp3", "ogg", "opus", "wav"}
VIDEO_FORMATS = {"avi", "mkv", "mov", "mp4", "mpeg", "mpg", "webm"}
DOCUMENT_FORMATS = {"doc", "docx", "odp", "odt", "pdf", "ppt", "pptx"}
CANONICAL_ARTIFACT_KINDS = {
    "table",
    "json",
    "text",
    "image",
    "audio",
    "video",
    "document",
    "model",
    "directory",
    "binary",
}


def _canonical_artifact(
    filename: str,
    *,
    kind: Any = "",
    file_format: Any = "",
) -> dict[str, str]:
    """Return the canonical ``kind`` and ``format`` of an artifact.

    The format comes from ``file_format`` or else the file extension; the kind
    is the declared kind when it is canonical, otherwise it is inferred from
    the format.
    """
    normalized_format = str(file_format or "").strip().lower().lstrip(".")
    if not normalized_format:
        normalized_format = Path(filename).suffix.lower().lstrip(".") or "binary"
    if normalized_format in TABLE_FORMATS:
        inferred_kind = "table"
    elif normalized_format in JSON_FORMATS:
        inferred_kind = "json"
    elif normalized_format in TEXT_FORMATS:
        inferred_kind = "text"
    elif normalized_format in IMAGE_FORMATS:
        inferred_kind = "image"
    elif normalized_format in AUDIO_FORMATS:
        inferred_kind = "audio"
    elif normalized_format in VIDEO_FORMATS:
        inferred_kind = "video"
    elif normalized_format in DOCUMENT_FORMATS:
        inferred_kind = "document"
    else:
        inferred_kind = "binary"
    declared_kind = str(kind or "").strip().lower()
    return {
        "kind": (
            declared_kind
            if declared_kind in CANONICAL_ARTIFACT_KINDS
            else inferred_kind
        ),
        "format": normalized_format,
    }


def _root_contract_descriptors(
    bundle_root: Path,
    bundle_manifest: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Return the input descriptors declared by root nodes (nodes without parents), by file name."""
    descriptors: dict[str, dict[str, Any]] = {}
    nodes = (
        bundle_manifest.get("nodes")
        if isinstance(bundle_manifest.get("nodes"), list)
        else []
    )
    for node in nodes:
        if not isinstance(node, dict) or node.get("parents"):
            continue
        node_path = str(node.get("path") or "").strip()
        if not node_path:
            continue
        node_manifest = _load_json(bundle_root / node_path / "node-manifest.json")
        data_contract = (
            node_manifest.get("data_contract")
            if isinstance(node_manifest.get("data_contract"), dict)
            else {}
        )
        inputs = (
            data_contract.get("inputs")
            if isinstance(data_contract.get("inputs"), list)
            else []
        )
        for descriptor in inputs:
            if not isinstance(descriptor, dict):
                continue
            filename = str(
                descriptor.get("filename") or descriptor.get("name") or ""
            ).strip()
            if filename:
                descriptors[filename] = descriptor
    return descriptors


def _input_contract_errors(
    bundle_root: Path,
    bundle_manifest: dict[str, Any],
) -> list[str]:
    """Check the bundle's input files against the root nodes' data contracts; return error messages.

    With ``inputs/input_manifest.json`` (older bundles), each entry's path,
    size, checksum, kind and format are checked as well.
    """
    manifest_path = bundle_root / "inputs" / "input_manifest.json"
    if not manifest_path.is_file():
        # Filesystem-first bundles do not expose an input manifest.  The only
        # deployment-level check is that any persisted root fixtures exist.
        descriptors = _root_contract_descriptors(bundle_root, bundle_manifest)
        available = {
            path.relative_to(bundle_root / "inputs").as_posix()
            for path in (bundle_root / "inputs").rglob("*")
            if path.is_file()
        }
        available_filenames = {Path(path).name for path in available}
        return [
            f"Root node input {filename} is missing from inputs/."
            for filename in sorted(descriptors)
            if filename not in available_filenames
        ]
    input_manifest = _load_json(manifest_path)
    raw_inputs = input_manifest.get("inputs")
    if not isinstance(raw_inputs, list):
        return ["inputs/input_manifest.json must contain an inputs array."]

    errors: list[str] = []
    entries: dict[str, dict[str, Any]] = {}
    for entry in raw_inputs:
        if not isinstance(entry, dict):
            errors.append("Input manifest entries must be JSON objects.")
            continue
        filename = str(entry.get("filename") or entry.get("name") or "").strip()
        if not filename:
            errors.append("Input manifest entry is missing filename.")
            continue
        if filename in entries:
            errors.append(f"Input manifest contains duplicate filename {filename}.")
            continue
        entries[filename] = entry
        kind = str(entry.get("kind") or "").strip().lower()
        file_format = str(entry.get("format") or "").strip().lower().lstrip(".")
        if kind not in CANONICAL_ARTIFACT_KINDS:
            errors.append(
                f"Input {filename} has non-canonical kind '{kind or '<missing>'}'."
            )
        if not file_format:
            errors.append(f"Input {filename} is missing format.")

        raw_path = str(entry.get("path") or "").strip()
        relative_path = Path(raw_path)
        if not raw_path or relative_path.is_absolute() or ".." in relative_path.parts:
            errors.append(f"Input {filename} has unsafe or missing path '{raw_path}'.")
        else:
            input_path = bundle_root / relative_path
            if not input_path.is_file():
                errors.append(
                    f"Input {filename} references missing bundle file '{raw_path}'."
                )
            else:
                expected_size = entry.get("size_bytes")
                if expected_size is None:
                    errors.append(f"Input {filename} is missing size_bytes.")
                else:
                    try:
                        parsed_size = int(expected_size)
                    except (TypeError, ValueError):
                        errors.append(
                            f"Input {filename} has invalid size_bytes {expected_size!r}."
                        )
                    else:
                        actual_size = input_path.stat().st_size
                        if parsed_size != actual_size:
                            errors.append(
                                f"Input {filename} size mismatch: expected "
                                f"{parsed_size}, got {actual_size}."
                            )

                expected_digest = str(entry.get("sha256") or "").strip()
                if not expected_digest:
                    errors.append(f"Input {filename} is missing sha256.")
                else:
                    actual_digest = _sha256_file(input_path)
                    if expected_digest != actual_digest:
                        errors.append(
                            f"Input {filename} checksum mismatch: expected "
                            f"{expected_digest}, got {actual_digest}."
                        )

    descriptors = _root_contract_descriptors(bundle_root, bundle_manifest)
    for filename, descriptor in descriptors.items():
        entry = entries.get(filename)
        if entry is None:
            errors.append(
                f"Root node contract input {filename} is missing from inputs/input_manifest.json."
            )
            continue
        expected = _canonical_artifact(
            filename,
            kind=descriptor.get("kind"),
            file_format=descriptor.get("format"),
        )
        actual_kind = str(entry.get("kind") or "").strip().lower()
        actual_format = str(entry.get("format") or "").strip().lower().lstrip(".")
        if actual_kind != expected["kind"]:
            errors.append(
                f"Input {filename} kind '{actual_kind}' does not match root node "
                f"contract kind '{expected['kind']}'."
            )
        if actual_format != expected["format"]:
            errors.append(
                f"Input {filename} format '{actual_format}' does not match root node "
                f"contract format '{expected['format']}'."
            )
    return errors


def _validate_bundle_structure(
    bundle_root: Path, targets: dict[str, Any]
) -> dict[str, Any]:
    """Check the files, manifest and run spec of a bundle for the selected targets.

    Returns a report with ``ok`` and ``errors``; nothing is executed.
    """
    required_paths = [
        "bundle-manifest.json",
        "inputs",
        "nodes",
        "outputs",
    ]
    if targets.get("argo"):
        required_paths.append("argo/workflow.yaml")
        # One shared image, or one per group of compatible steps.
        image_dirs = sorted(
            path.parent.relative_to(bundle_root).as_posix()
            for path in (bundle_root / "argo" / "images").glob("*/Dockerfile")
        ) or ["argo"]
        for image_dir in image_dirs:
            required_paths.extend(
                [f"{image_dir}/Dockerfile", f"{image_dir}/requirements.txt"]
            )
    if targets.get("dagster"):
        required_paths.extend(
            [
                "dagster/pyproject.toml",
                "dagster/Dockerfile",
                "dagster/docker-compose.yml",
                "dagster/src/inlumen_dagster_project/definitions.py",
            ]
        )

    missing = []
    for item in required_paths:
        candidate = bundle_root / item
        if not candidate.exists():
            missing.append(item)

    manifest = _load_json(bundle_root / "bundle-manifest.json")
    manifest_version = str(manifest.get("schema_version") or "").strip()
    run_spec_path = str(manifest.get("run_spec") or "").strip()
    if run_spec_path and not (bundle_root / run_spec_path).is_file():
        missing.append(run_spec_path)
    node_entries = (
        manifest.get("nodes") if isinstance(manifest.get("nodes"), list) else []
    )
    missing_node_outputs = []
    for node in node_entries:
        if not isinstance(node, dict):
            continue
        node_path = str(node.get("path") or "").strip()
        output_path = str(node.get("output_path") or "").strip()
        if node_path and not (bundle_root / node_path).is_dir():
            missing.append(node_path)
        if output_path and not (bundle_root / output_path).is_dir():
            missing_node_outputs.append(output_path)

    errors = [f"Missing required bundle path: {item}" for item in missing]
    if manifest_version not in SUPPORTED_BUNDLE_MANIFEST_VERSIONS:
        supported = ", ".join(sorted(SUPPORTED_BUNDLE_MANIFEST_VERSIONS))
        errors.append(
            "bundle-manifest.json uses unsupported schema_version "
            f"{manifest_version or '<missing>'}; supported versions: {supported}."
        )
    errors.extend(
        f"Missing node output directory: {item}" for item in missing_node_outputs
    )
    if not missing:
        errors.extend(_input_contract_errors(bundle_root, manifest))
    run_spec = _load_json(bundle_root / run_spec_path) if run_spec_path else {}
    run_spec_version = str(run_spec.get("schema_version") or "").strip()
    if run_spec_path and run_spec_version not in SUPPORTED_RUN_SPEC_VERSIONS:
        supported = ", ".join(sorted(SUPPORTED_RUN_SPEC_VERSIONS))
        errors.append(
            f"{run_spec_path} uses unsupported schema_version "
            f"{run_spec_version or '<missing>'}; supported versions: {supported}."
        )
    elif run_spec_path:
        manifest_artifact_contract = (
            manifest.get("artifact_contract")
            if isinstance(manifest.get("artifact_contract"), dict)
            else {}
        )
        run_artifact_contract = (
            run_spec.get("artifact_contract")
            if isinstance(run_spec.get("artifact_contract"), dict)
            else {}
        )
        if manifest_version in {"inlumen.deployment-bundle@2", "inlumen.deployment-bundle@3"}:
            expected_run = "inlumen.run-spec@4" if manifest_version.endswith("@3") else "inlumen.run-spec@3"
            expected_contract = "inlumen.artifact-contract@4" if manifest_version.endswith("@3") else "inlumen.artifact-contract@3"
            if run_spec_version != expected_run:
                errors.append(
                    f"{manifest_version} requires {expected_run}."
                )
            for location, contract in (
                ("bundle-manifest.json", manifest_artifact_contract),
                ("run-spec.json", run_artifact_contract),
            ):
                if contract.get("schema_version") != expected_contract:
                    errors.append(
                        f"{location} must use {expected_contract} for {manifest_version}."
                    )
                if contract.get("port_namespaced") is not False:
                    errors.append(
                        f"{location} artifact contract must set port_namespaced=false."
                    )
        run_nodes = (
            run_spec.get("nodes") if isinstance(run_spec.get("nodes"), list) else []
        )
        run_node_ids = {
            str(node.get("id") or "")
            for node in run_nodes
            if isinstance(node, dict) and str(node.get("id") or "")
        }
        manifest_node_ids = {
            str(node.get("flow_id") or "")
            for node in node_entries
            if isinstance(node, dict) and str(node.get("flow_id") or "")
        }
        if run_node_ids != manifest_node_ids:
            errors.append(
                "run-spec.json node ids do not match bundle-manifest.json nodes."
            )
        runtime = (
            run_spec.get("runtime") if isinstance(run_spec.get("runtime"), dict) else {}
        )
        if runtime.get("package_manager") != "uv":
            errors.append("run-spec.json runtime.package_manager must be uv.")
        for connection in run_spec.get("connections") or []:
            if not isinstance(connection, dict):
                errors.append("run-spec.json connections must be objects.")
                continue
            source = str(connection.get("source") or "")
            target = str(connection.get("target") or "")
            if source not in run_node_ids or target not in run_node_ids:
                errors.append(
                    f"run-spec.json connection {source}->{target} references an unknown node."
                )
    return {
        "ok": not errors,
        "bundle_root": str(bundle_root),
        "manifest_schema": manifest.get("schema_version"),
        "node_count": len(node_entries),
        "errors": errors,
    }


def _write_text_if_missing(path: Path, content: str, actions: list[str]) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    actions.append(f"created {path.name}")


def _safe_node_entries(
    manifest: dict[str, Any], bundle_root: Path
) -> list[dict[str, Any]]:
    """Return the node entries of the bundle manifest, or infer them from ``nodes/``.

    An inferred entry is made for each directory under ``nodes/``, in sorted
    order; its flow id is the second dash-separated part of the directory
    name, or its position when there is none.
    """
    raw_nodes = manifest.get("nodes") if isinstance(manifest.get("nodes"), list) else []
    nodes = [node for node in raw_nodes if isinstance(node, dict)]
    if nodes:
        return nodes

    node_root = bundle_root / "nodes"
    if not node_root.is_dir():
        return []
    inferred = []
    for index, node_dir in enumerate(
        sorted(item for item in node_root.iterdir() if item.is_dir()), start=1
    ):
        flow_id = str(index)
        name_parts = node_dir.name.split("-", 2)
        if len(name_parts) > 1 and name_parts[1]:
            flow_id = name_parts[1]
        inferred.append(
            {
                "flow_id": flow_id,
                "label": node_dir.name,
                "type": "custom",
                "path": f"nodes/{node_dir.name}",
                "output_path": f"outputs/{node_dir.name}",
                "parents": [],
            }
        )
    return inferred


def _normalize_input_manifest(bundle_root: Path, actions: list[str]) -> None:
    """Rewrite an existing input manifest so that it lists every input file with size, checksum, kind and format.

    Appends a description of each change to ``actions``.
    """
    input_dir = bundle_root / "inputs"
    input_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = input_dir / "input_manifest.json"
    # New bundles hand off the directory itself.  Preserve and normalize a
    # manifest only when repairing a legacy export; never create one.
    if not manifest_path.exists():
        return
    manifest = _load_json(manifest_path)
    raw_entries = manifest.get("inputs")
    if not isinstance(raw_entries, list):
        raw_entries = (
            manifest.get("files") if isinstance(manifest.get("files"), list) else []
        )
    bundle_manifest = _load_json(bundle_root / "bundle-manifest.json")
    descriptors = _root_contract_descriptors(bundle_root, bundle_manifest)
    inputs = []
    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        normalized = dict(entry)
        filename = str(
            normalized.get("filename") or normalized.get("name") or ""
        ).strip()
        if not filename:
            continue
        normalized["filename"] = filename
        normalized["path"] = f"inputs/{filename}"
        input_path = input_dir / filename
        if input_path.is_file():
            normalized["size_bytes"] = input_path.stat().st_size
            normalized["sha256"] = _sha256_file(input_path)
        descriptor = descriptors.get(filename, {})
        classification = _canonical_artifact(
            filename,
            kind=descriptor.get("kind") or normalized.get("kind"),
            file_format=descriptor.get("format") or normalized.get("format"),
        )
        normalized.update(classification)
        inputs.append(normalized)

    known_filenames = {entry["filename"] for entry in inputs}
    for input_file in sorted(
        item
        for item in input_dir.iterdir()
        if item.is_file() and item.name != "input_manifest.json"
    ):
        if input_file.name in known_filenames:
            continue
        descriptor = descriptors.get(input_file.name, {})
        inputs.append(
            {
                "filename": input_file.name,
                "path": f"inputs/{input_file.name}",
                "size_bytes": input_file.stat().st_size,
                "sha256": _sha256_file(input_file),
                **_canonical_artifact(
                    input_file.name,
                    kind=descriptor.get("kind"),
                    file_format=descriptor.get("format"),
                ),
                "description": "Input file supplied for this execution.",
            }
        )

    repaired = {
        "schema_version": "inlumen.input-manifest@1",
        "inputs": inputs,
    }
    before = manifest_path.read_text(encoding="utf-8") if manifest_path.exists() else ""
    after = json.dumps(repaired, indent=2) + "\n"
    if before != after:
        manifest_path.write_text(after, encoding="utf-8")
        actions.append("normalized inputs/input_manifest.json")


def _compose_root_content() -> str:
    return """services:
  dagster:
    build:
      context: .
      dockerfile: dagster/Dockerfile
    ports:
      - "3000:3000"
    volumes:
      - ./outputs:/workspace/outputs
    environment:
      DAGSTER_HOME: /workspace/dagster/.dagster_home
      PYTHONUNBUFFERED: "1"
"""


def _compose_dagster_content() -> str:
    return """services:
  dagster:
    build:
      context: ..
      dockerfile: dagster/Dockerfile
    ports:
      - "3000:3000"
    volumes:
      - ../outputs:/workspace/outputs
    environment:
      DAGSTER_HOME: /workspace/dagster/.dagster_home
      PYTHONUNBUFFERED: "1"
"""


def _repair_dagster_defs(
    bundle_root: Path, nodes: list[dict[str, Any]], actions: list[str]
) -> None:
    """Point each Dagster component definition at its node's script and directories.

    ``defs.yaml`` files are matched to nodes by their sorted position. Older
    manifest-path attributes are removed. Does nothing without PyYAML.
    """
    defs_root = bundle_root / "dagster" / "src" / "inlumen_dagster_project" / "defs"
    if yaml is None or not defs_root.is_dir() or not nodes:
        return

    node_by_flow = {str(node.get("flow_id") or ""): node for node in nodes}
    node_order = [str(node.get("flow_id") or "") for node in nodes]
    defs_files = sorted(defs_root.glob("*/defs.yaml"))
    for index, defs_file in enumerate(defs_files):
        try:
            parsed = yaml.safe_load(defs_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError):
            parsed = None
        if not isinstance(parsed, dict):
            continue
        attrs = (
            parsed.get("attributes")
            if isinstance(parsed.get("attributes"), dict)
            else {}
        )
        if not attrs:
            continue
        flow_id = node_order[index] if index < len(node_order) else ""
        node = node_by_flow.get(flow_id)
        if node is None:
            continue
        node_path = str(node.get("path") or "").strip()
        output_path = str(node.get("output_path") or "").strip()
        parents = [str(parent) for parent in node.get("parents") or []]
        input_dirs = [
            f"../{node_by_flow[parent].get('output_path')}"
            for parent in parents
            if parent in node_by_flow
        ] or ["../inputs"]
        attrs["script_path"] = f"../{node_path}/main.py"
        attrs["input_dirs"] = input_dirs
        attrs["input_dir"] = f"../workspaces/{Path(output_path).name}/input"
        attrs["output_dir"] = f"../{output_path}"
        for legacy_key in (
            "input_manifest_path",
            "output_manifest_path",
            "context_path",
        ):
            attrs.pop(legacy_key, None)
        parsed["attributes"] = attrs
        next_text = yaml.safe_dump(parsed, sort_keys=False)
        if defs_file.read_text(encoding="utf-8") != next_text:
            defs_file.write_text(next_text, encoding="utf-8")
            actions.append(f"normalized {defs_file.relative_to(bundle_root)}")


def repair_deployment_bundle(
    path: Path,
    *,
    targets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Add missing directories, files and manifest fields to a bundle, in place.

    Existing files are kept, except the bundle manifest, the input manifest
    and the Dagster component definitions, which are normalized. Returns a
    report whose ``actions`` list says what was changed.
    """
    bundle_root = _bundle_root(path)
    actions: list[str] = []
    bundle_root.mkdir(parents=True, exist_ok=True)

    manifest_path = bundle_root / "bundle-manifest.json"
    manifest = _load_json(manifest_path)
    manifest_targets = (
        manifest.get("targets") if isinstance(manifest.get("targets"), dict) else {}
    )
    selected_targets = {
        "argo": bool(
            (targets or {}).get(
                "argo", manifest_targets.get("argo", (bundle_root / "argo").exists())
            )
        ),
        "dagster": bool(
            (targets or {}).get(
                "dagster",
                manifest_targets.get(
                    "dagster",
                    (bundle_root / "dagster").exists()
                    or (bundle_root / "dagster_project").exists(),
                ),
            )
        ),
    }

    for dirname in ("inputs", "nodes", "outputs"):
        directory = bundle_root / dirname
        if not directory.exists():
            directory.mkdir(parents=True, exist_ok=True)
            actions.append(f"created {dirname}/")

    _normalize_input_manifest(bundle_root, actions)
    nodes = _safe_node_entries(manifest, bundle_root)
    repaired_nodes = []
    for node in nodes:
        repaired = dict(node)
        flow_id = str(repaired.get("flow_id") or "").strip()
        node_path = str(repaired.get("path") or "").strip()
        if not node_path:
            node_path = f"nodes/node-{flow_id or len(repaired_nodes) + 1}"
            repaired["path"] = node_path
        output_path = str(repaired.get("output_path") or "").strip()
        if not output_path:
            output_path = f"outputs/{Path(node_path).name}"
            repaired["output_path"] = output_path
        (bundle_root / node_path).mkdir(parents=True, exist_ok=True)
        output_dir = bundle_root / output_path
        output_dir.mkdir(parents=True, exist_ok=True)
        gitkeep = output_dir / ".gitkeep"
        if not gitkeep.exists():
            gitkeep.write_text("", encoding="utf-8")
            actions.append(f"created {Path(output_path) / '.gitkeep'}")
        repaired["parents"] = [str(parent) for parent in repaired.get("parents") or []]
        repaired_nodes.append(repaired)

    if not str(manifest.get("schema_version") or "").strip():
        manifest["schema_version"] = "inlumen.deployment-bundle@1"
    manifest["targets"] = selected_targets
    manifest["node_order"] = [
        str(node.get("flow_id") or "")
        for node in repaired_nodes
        if str(node.get("flow_id") or "")
    ]
    manifest["nodes"] = repaired_nodes
    manifest["inputs"] = {
        "path": "inputs",
        "file_count": sum(
            1 for path in (bundle_root / "inputs").rglob("*") if path.is_file()
        ),
        "lifecycle": "per-run",
        "transport": "filesystem",
    }
    manifest["outputs"] = {
        "path": "outputs",
        "per_node": [str(node.get("output_path") or "") for node in repaired_nodes],
    }
    if selected_targets["argo"]:
        manifest["argo"] = {"workflow": "argo/workflow.yaml"}
    if selected_targets["dagster"]:
        manifest["dagster"] = {
            "project": "dagster",
            "dockerfile": "dagster/Dockerfile",
            "compose": "docker-compose.yml",
            "project_compose": "dagster/docker-compose.yml",
        }
        _write_text_if_missing(
            bundle_root / "docker-compose.yml", _compose_root_content(), actions
        )
        _write_text_if_missing(
            bundle_root / "dagster" / "docker-compose.yml",
            _compose_dagster_content(),
            actions,
        )
        _repair_dagster_defs(bundle_root, repaired_nodes, actions)

    next_manifest = json.dumps(manifest, indent=2) + "\n"
    if (
        not manifest_path.exists()
        or manifest_path.read_text(encoding="utf-8") != next_manifest
    ):
        manifest_path.write_text(next_manifest, encoding="utf-8")
        actions.append("normalized bundle-manifest.json")

    return {
        "ok": True,
        "bundle_root": str(bundle_root),
        "actions": actions,
        "changed": bool(actions),
    }


def validate_and_repair_deployment_bundle(
    path: Path,
    *,
    targets: dict[str, Any] | None = None,
    validate_argo: bool | None = None,
    validate_dagster: bool | None = None,
    materialize: bool = True,
    reinstall: bool = False,
    skip_install: bool = False,
    argo_lint: bool = False,
    argo_dry_run: bool = False,
    timeout_seconds: int = 900,
    runtime_secrets: dict[str, str] | None = None,
    execution_id: str | None = None,
) -> dict[str, Any]:
    """Repair a bundle in place, then validate it; ``ok`` requires both to succeed."""
    repair_report = repair_deployment_bundle(path, targets=targets)
    validation_report = validate_deployment_bundle(
        path,
        targets=targets,
        validate_argo=validate_argo,
        validate_dagster=validate_dagster,
        materialize=materialize,
        reinstall=reinstall,
        skip_install=skip_install,
        argo_lint=argo_lint,
        argo_dry_run=argo_dry_run,
        timeout_seconds=timeout_seconds,
        runtime_secrets=runtime_secrets,
        execution_id=execution_id,
    )
    return {
        "ok": bool(repair_report.get("ok") and validation_report.get("ok")),
        "bundle_root": validation_report.get("bundle_root")
        or repair_report.get("bundle_root"),
        "repair_report": repair_report,
        "validation_report": validation_report,
        "errors": validation_report.get("errors") or [],
    }


def _find_argo_workflow(bundle_root: Path) -> Path | None:
    preferred = bundle_root / "argo" / "workflow.yaml"
    if preferred.is_file():
        return preferred
    argo_dir = bundle_root / "argo"
    if argo_dir.is_dir():
        for candidate in sorted([*argo_dir.glob("*.yaml"), *argo_dir.glob("*.yml")]):
            if candidate.is_file():
                return candidate
    if bundle_root.suffix.lower() in {".yaml", ".yml"} and bundle_root.is_file():
        return bundle_root
    return None


def _validate_argo_static(workflow_path: Path) -> dict[str, Any]:
    """Check an Argo workflow file without the Argo CLI: kind, entrypoint, templates and DAG references."""
    errors: list[str] = []
    if yaml is None:
        return {
            "ok": False,
            "workflow_path": str(workflow_path),
            "errors": ["PyYAML is unavailable; cannot parse Argo workflow YAML."],
        }
    try:
        docs = [
            doc
            for doc in yaml.safe_load_all(workflow_path.read_text(encoding="utf-8"))
            if doc is not None
        ]
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        return {
            "ok": False,
            "workflow_path": str(workflow_path),
            "errors": [f"YAML parsing failed: {exc}"],
        }
    if len(docs) != 1 or not isinstance(docs[0], dict):
        return {
            "ok": False,
            "workflow_path": str(workflow_path),
            "errors": ["Argo workflow YAML must contain exactly one mapping document."],
        }

    workflow = docs[0]
    if workflow.get("apiVersion") != "argoproj.io/v1alpha1":
        errors.append("apiVersion must be argoproj.io/v1alpha1")
    if workflow.get("kind") not in {
        "Workflow",
        "WorkflowTemplate",
        "ClusterWorkflowTemplate",
        "CronWorkflow",
    }:
        errors.append(
            "kind must be Workflow, WorkflowTemplate, ClusterWorkflowTemplate, or CronWorkflow"
        )
    spec = workflow.get("spec") if isinstance(workflow.get("spec"), dict) else {}
    entrypoint = spec.get("entrypoint")
    templates = spec.get("templates") if isinstance(spec.get("templates"), list) else []
    if not entrypoint:
        errors.append("spec.entrypoint is required")
    if not templates:
        errors.append("spec.templates must be a non-empty list")

    template_by_name = {
        template.get("name"): template
        for template in templates
        if isinstance(template, dict) and template.get("name")
    }
    if entrypoint and entrypoint not in template_by_name:
        errors.append(f"entrypoint template '{entrypoint}' is missing")

    for template in templates:
        if not isinstance(template, dict):
            continue
        name = str(template.get("name") or "")
        if not name:
            errors.append("template missing name")
            continue
        if "dag" in template:
            tasks = (template.get("dag") or {}).get("tasks") or []
            if not isinstance(tasks, list):
                errors.append(f"template '{name}' dag.tasks must be a list")
                continue
            task_names = {
                str(task.get("name") or "") for task in tasks if isinstance(task, dict)
            }
            for task in tasks:
                if not isinstance(task, dict):
                    errors.append(f"template '{name}' has non-object DAG task")
                    continue
                task_name = str(task.get("name") or "")
                task_template = str(task.get("template") or "")
                if not task_name or not task_template:
                    errors.append(
                        f"template '{name}' DAG task requires name and template"
                    )
                if task_template and task_template not in template_by_name:
                    errors.append(
                        f"task '{task_name}' references missing template '{task_template}'"
                    )
                for dependency in task.get("dependencies") or []:
                    if str(dependency) not in task_names:
                        errors.append(
                            f"task '{task_name}' references missing dependency '{dependency}'"
                        )
        elif not any(
            key in template
            for key in ("container", "script", "steps", "resource", "suspend", "http")
        ):
            errors.append(
                f"template '{name}' does not define an executable or control body"
            )

    return {
        "ok": not errors,
        "workflow_path": str(workflow_path),
        "kind": workflow.get("kind"),
        "template_count": len(templates),
        "errors": errors,
    }


def _find_working_argo() -> str | None:
    """Return the first ``argo`` executable on the PATH that answers ``argo version --short`` within 5 seconds, or None."""
    candidates: list[str] = []
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        candidate = Path(directory) / "argo"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            candidate_text = str(candidate)
            if candidate_text not in candidates:
                candidates.append(candidate_text)

    for candidate in candidates:
        try:
            proc = subprocess.run(
                [candidate, "version", "--short"],
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return candidate
    return None


def _run_argo_command(
    command: list[str], *, cwd: Path, timeout_seconds: int
) -> dict[str, Any]:
    executable = _find_working_argo()
    if not executable:
        return {
            "command": command,
            "ok": True,
            "skipped": True,
            "output": "argo CLI is not installed; optional CLI validation skipped.",
            "returncode": None,
        }
    return _run([executable, *command[1:]], cwd=cwd, timeout_seconds=timeout_seconds)


def validate_argo_workflow(
    path: Path,
    *,
    argo_lint: bool = False,
    argo_dry_run: bool = False,
    timeout_seconds: int = 120,
) -> dict[str, Any]:
    """Check the bundle's Argo workflow statically, then optionally with ``argo lint`` and ``argo submit --dry-run``.

    The CLI checks are skipped, and count as passed, when no working ``argo``
    executable is found on the PATH.
    """
    bundle_root = _bundle_root(path)
    workflow_path = _find_argo_workflow(bundle_root)
    if workflow_path is None:
        return {
            "ok": False,
            "bundle_root": str(bundle_root),
            "errors": ["No Argo workflow YAML found under argo/workflow.yaml."],
            "steps": [],
        }

    steps: list[dict[str, Any]] = []
    static_report = _validate_argo_static(workflow_path)
    steps.append({"name": "static", **static_report})
    if not static_report["ok"]:
        return {
            "ok": False,
            "bundle_root": str(bundle_root),
            "workflow_path": str(workflow_path),
            "steps": steps,
            "errors": static_report["errors"],
        }

    if argo_lint:
        lint_step = _run_argo_command(
            ["argo", "lint", str(workflow_path)],
            cwd=bundle_root,
            timeout_seconds=timeout_seconds,
        )
        lint_step["name"] = "argo_lint"
        steps.append(lint_step)
        if not lint_step.get("ok"):
            return {
                "ok": False,
                "bundle_root": str(bundle_root),
                "workflow_path": str(workflow_path),
                "steps": steps,
                "errors": ["argo lint failed."],
            }

    if argo_dry_run:
        dry_run_step = _run_argo_command(
            ["argo", "submit", "--dry-run", "-o", "yaml", str(workflow_path)],
            cwd=bundle_root,
            timeout_seconds=timeout_seconds,
        )
        dry_run_step["name"] = "argo_submit_dry_run"
        steps.append(dry_run_step)
        if not dry_run_step.get("ok"):
            return {
                "ok": False,
                "bundle_root": str(bundle_root),
                "workflow_path": str(workflow_path),
                "steps": steps,
                "errors": ["argo submit --dry-run failed."],
            }

    return {
        "ok": True,
        "bundle_root": str(bundle_root),
        "workflow_path": str(workflow_path),
        "steps": steps,
    }


def validate_deployment_bundle(
    path: Path,
    *,
    targets: dict[str, Any] | None = None,
    validate_argo: bool | None = None,
    validate_dagster: bool | None = None,
    materialize: bool = True,
    reinstall: bool = False,
    skip_install: bool = False,
    argo_lint: bool = False,
    argo_dry_run: bool = False,
    timeout_seconds: int = 900,
    runtime_secrets: dict[str, str] | None = None,
    execution_id: str | None = None,
) -> dict[str, Any]:
    """Validate a bundle directory: structure, then Argo and Dagster as selected.

    Targets not given are taken from the bundle manifest, or else from the
    directories present. ``validate_argo`` and ``validate_dagster`` default to
    the selected targets. The Argo checks are limited to 300 seconds. Returns a
    report whose ``errors`` collects the errors of every part.
    """
    bundle_root = _bundle_root(path)
    manifest = _load_json(bundle_root / "bundle-manifest.json")
    manifest_targets = (
        manifest.get("targets") if isinstance(manifest.get("targets"), dict) else {}
    )
    selected_targets = {
        "argo": bool(
            (targets or {}).get(
                "argo", manifest_targets.get("argo", (bundle_root / "argo").exists())
            )
        ),
        "dagster": bool(
            (targets or {}).get(
                "dagster",
                manifest_targets.get(
                    "dagster",
                    (bundle_root / "dagster").exists()
                    or (bundle_root / "dagster_project").exists(),
                ),
            )
        ),
    }
    if validate_argo is None:
        validate_argo = selected_targets["argo"]
    if validate_dagster is None:
        validate_dagster = selected_targets["dagster"]

    report: dict[str, Any] = {
        "ok": False,
        "bundle_root": str(bundle_root),
        "targets": selected_targets,
        "structure": {},
        "argo": None,
        "dagster": None,
        "errors": [],
    }

    structure_report = _validate_bundle_structure(bundle_root, selected_targets)
    report["structure"] = structure_report
    if not structure_report["ok"]:
        report["errors"].extend(structure_report["errors"])

    if validate_argo:
        argo_report = validate_argo_workflow(
            bundle_root,
            argo_lint=argo_lint,
            argo_dry_run=argo_dry_run,
            timeout_seconds=min(timeout_seconds, 300),
        )
        report["argo"] = argo_report
        if not argo_report.get("ok"):
            report["errors"].extend(
                argo_report.get("errors") or ["Argo validation failed."]
            )

    if validate_dagster:
        dagster_report = validate_dagster_project(
            bundle_root,
            materialize=materialize,
            reinstall=reinstall,
            skip_install=skip_install,
            timeout_seconds=timeout_seconds,
            runtime_secrets=runtime_secrets,
            execution_id=execution_id,
        )
        report["dagster"] = dagster_report
        if not dagster_report.get("ok"):
            report["errors"].extend(
                dagster_report.get("errors") or ["Dagster validation failed."]
            )

    report["ok"] = not report["errors"]
    return report


_BINARY_EXTENSIONS = {
    ".7z",
    ".aac",
    ".bin",
    ".bmp",
    ".flac",
    ".gif",
    ".gz",
    ".jpeg",
    ".jpg",
    ".joblib",
    ".m4a",
    ".mov",
    ".mp3",
    ".mp4",
    ".npy",
    ".npz",
    ".ogg",
    ".onnx",
    ".parquet",
    ".pdf",
    ".pickle",
    ".pkl",
    ".png",
    ".pt",
    ".pth",
    ".tar",
    ".tif",
    ".tiff",
    ".wav",
    ".webp",
    ".zip",
}


def _safe_bundle_relative_path(path: Any) -> Path:
    raw_path = str(path or "").strip()
    relative = Path(raw_path)
    if (
        not raw_path
        or raw_path in {".", ".."}
        or relative.is_absolute()
        or any(part == ".." for part in relative.parts)
    ):
        raise ValueError(f"Unsafe bundle file path: {raw_path or '<empty>'}")
    return relative


def _decode_artifact_content(file_entry: dict[str, Any]) -> bytes:
    content = file_entry.get("content")
    text = content if isinstance(content, str) else str(content or "")
    encoding = str(file_entry.get("content_encoding") or "utf-8").strip().lower()
    if encoding == "base64":
        try:
            return base64.b64decode(text, validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise ValueError(
                f"Invalid base64 content for {file_entry.get('path') or file_entry.get('filename')}"
            ) from exc
    if encoding in {"", "utf-8", "text", "plain"}:
        return text.encode("utf-8")
    raise ValueError(f"Unsupported artifact content encoding: {encoding}")


def _verify_artifact_integrity(
    file_entry: dict[str, Any],
    content: bytes,
) -> None:
    label = file_entry.get("path") or file_entry.get("filename")
    expected_size = file_entry.get("size_bytes")
    if expected_size is not None and int(expected_size) != len(content):
        raise ValueError(
            f"Artifact size mismatch for {label}: expected {expected_size}, got {len(content)}"
        )
    expected_digest = str(file_entry.get("sha256") or "").strip()
    if expected_digest:
        actual_digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
        if expected_digest != actual_digest:
            raise ValueError(f"Artifact checksum mismatch for {label}")


def _materialize_bundle_files(
    files: list[dict[str, Any]],
    bundle_root: Path,
) -> None:
    seen_paths: set[Path] = set()
    for file_entry in files:
        if not isinstance(file_entry, dict):
            raise TypeError("Deployment bundle files must be JSON objects.")
        relative_path = _safe_bundle_relative_path(file_entry.get("path"))
        if relative_path in seen_paths:
            raise ValueError(f"Duplicate bundle file path: {relative_path.as_posix()}")
        seen_paths.add(relative_path)
        content = _decode_artifact_content(file_entry)
        _verify_artifact_integrity(file_entry, content)
        destination = bundle_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)


def _content_type_for_filename(filename: str, fallback: str = "") -> str:
    if fallback:
        return fallback
    guessed, _ = mimetypes.guess_type(filename)
    return guessed or "application/octet-stream"


def _encode_artifact_bytes(
    content: bytes,
    *,
    filename: str,
    content_type: str = "",
) -> dict[str, Any]:
    """Encode file bytes for a JSON response, with content type, size and checksum.

    The bytes are sent as UTF-8 text unless the extension is a known binary
    type or the bytes are not valid UTF-8; then they are sent as base64.
    """
    resolved_content_type = _content_type_for_filename(filename, content_type)
    digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    if Path(filename).suffix.lower() not in _BINARY_EXTENSIONS:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            return {
                "content": text,
                "content_encoding": "utf-8",
                "content_type": resolved_content_type,
                "size_bytes": len(content),
                "sha256": digest,
            }
    return {
        "content": base64.b64encode(content).decode("ascii"),
        "content_encoding": "base64",
        "content_type": resolved_content_type,
        "size_bytes": len(content),
        "sha256": digest,
        "encoding": "base64",
    }


def _skip_validation_bundle_file(path: Path, bundle_root: Path) -> bool:
    try:
        relative = path.relative_to(bundle_root)
    except ValueError:
        return True
    parts = set(relative.parts)
    if parts & {".inlumen_dagster_validation_venv", ".dagster_home", "__pycache__"}:
        return True
    if path.suffix in {".pyc", ".pyo"}:
        return True
    return bool(
        relative.parts and relative.parts[0] == "outputs" and path.name != ".gitkeep"
    )


def _artifact_file_entry(
    path: Path,
    bundle_root: Path,
    *,
    role: str,
) -> dict[str, Any]:
    relative = path.relative_to(bundle_root).as_posix()
    encoded = _encode_artifact_bytes(
        path.read_bytes(),
        filename=path.name,
        content_type=(
            "application/json"
            if path.suffix == ".json"
            else "application/x-yaml;charset=utf-8"
            if path.suffix in {".yaml", ".yml"}
            else ""
        ),
    )
    return {
        "path": relative,
        "filename": path.name,
        "flow_id": "",
        **_canonical_artifact(path.name),
        **encoded,
        "role": role,
    }


def _read_repaired_bundle_files(bundle_root: Path) -> list[dict[str, Any]]:
    return [
        _artifact_file_entry(path, bundle_root, role="runtime")
        for path in sorted(item for item in bundle_root.rglob("*") if item.is_file())
        if not _skip_validation_bundle_file(path, bundle_root)
    ]


_DEFAULT_OUTPUT_PORTS = frozenset({"output", "result"})


def _run_output_nodes(bundle_root: Path) -> dict[str, dict[str, Any]]:
    """Index run-spec nodes by their output directory name."""
    try:
        run_spec = json.loads((bundle_root / "run-spec.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    nodes = [node for node in run_spec.get("nodes") or [] if isinstance(node, dict)]
    parents = {
        str(parent)
        for node in nodes
        for parent in node.get("parents") or []
    }
    indexed: dict[str, dict[str, Any]] = {}
    for node in nodes:
        output_path = PurePosixPath(str(node.get("output_path") or ""))
        flow_id = str(node.get("id") or node.get("flow_id") or "").strip()
        if len(output_path.parts) != 2 or output_path.parts[0] != "outputs" or not flow_id:
            continue
        ports = [
            str(port.get("id"))
            for port in node.get("outputs") or []
            if isinstance(port, dict) and port.get("id")
        ]
        indexed[output_path.parts[1]] = {
            "flow_id": flow_id,
            "label": str(node.get("label") or ""),
            "ports": ports,
            "final": flow_id not in parents,
        }
    return indexed


def _split_run_output_path(
    rest: tuple[str, ...],
    node: dict[str, Any] | None,
) -> tuple[str, tuple[str, ...]]:
    """Return (port, path below the port) without Dagster's run-scope folder."""
    ports = _DEFAULT_OUTPUT_PORTS | set((node or {}).get("ports") or [])
    # Dagster publishes outputs/<node>/<run-id>/<port>/<path>. A run already
    # scopes its own artifact collection, so engine-private staging
    # directories must not leak into the public artifact contract.
    if len(rest) >= 3 and rest[1] in ports:
        return rest[1], rest[2:]
    if len(rest) >= 2 and rest[0] in ports:
        return rest[0], rest[1:]
    if node is not None and len(rest) >= 2:
        return "", rest[1:]
    return "", rest


STEP_RECEIPT_FILENAME = ".inlumen-step.json"


def _run_output_metadata(path: Path, bundle_root: Path) -> dict[str, Any]:
    """Describe a run output without loading it into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    content_type = _content_type_for_filename(
        path.name,
        "application/json" if path.suffix == ".json"
        else "application/x-yaml;charset=utf-8" if path.suffix in {".yaml", ".yml"}
        else "",
    )
    return {
        "path": path.relative_to(bundle_root).as_posix(),
        "filename": path.name,
        "flow_id": "",
        **_canonical_artifact(path.name),
        "content_type": content_type,
        "size_bytes": path.stat().st_size,
        "sha256": f"sha256:{digest.hexdigest()}",
        "role": "run-output",
    }


def _collect_run_outputs(
    bundle_root: Path,
) -> tuple[list[tuple[dict[str, Any], Path]], list[dict[str, Any]]]:
    """Return (output metadata with local paths, step receipts) for a run."""
    output_root = bundle_root / "outputs"
    if not output_root.is_dir():
        return [], []
    nodes = _run_output_nodes(bundle_root)
    outputs: list[tuple[dict[str, Any], Path]] = []
    receipts: list[dict[str, Any]] = []
    for path in sorted(item for item in output_root.rglob("*") if item.is_file()):
        if path.name == ".gitkeep":
            continue
        node_dir, *rest = path.relative_to(output_root).parts
        node = nodes.get(node_dir)
        if path.name == STEP_RECEIPT_FILENAME:
            try:
                receipt = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if node is not None and isinstance(receipt, dict):
                receipts.append({
                    **receipt,
                    "flow_id": node["flow_id"],
                    "node_label": node["label"],
                    # Local only: where the step published, for the step cache.
                    "_published_root": str(path.parent),
                })
            continue
        entry = _run_output_metadata(path, bundle_root)
        port, below_port = _split_run_output_path(tuple(rest), node)
        # Keep the port in the public path only when it disambiguates files.
        keep_port = bool(port) and node is not None and len(node["ports"]) > 1
        entry["path"] = PurePosixPath(
            "outputs", node_dir, *([port] if keep_port else []), *below_port
        ).as_posix()
        if port:
            entry["port"] = port
        if node is not None:
            entry["flow_id"] = node["flow_id"]
            entry["source_node"] = node["flow_id"]
            entry["node_label"] = node["label"]
            entry["output_role"] = "final" if node["final"] else "intermediate"
        outputs.append((entry, path))
    return outputs, receipts


def _read_run_output_files(bundle_root: Path) -> list[dict[str, Any]]:
    """Run outputs with their content inline (used when no object store is configured)."""
    outputs, _receipts = _collect_run_outputs(bundle_root)
    return [
        {
            **entry,
            **_encode_artifact_bytes(
                path.read_bytes(), filename=path.name, content_type=entry["content_type"]
            ),
        }
        for entry, path in outputs
    ]


STEP_CACHE_DIRS: dict[str, Path] = {}
STEP_CACHE_MOUNT = "/workspace/step-cache"


def _prepare_step_cache(
    bundle_root: Path,
    *,
    execution_id: str | None,
    workspace_id: str | None,
    run_id: str | None,
    mode: CacheMode,
    rerun_from: str | None,
) -> StepCachePlan | None:
    """Stage reusable step results next to the bundle; return the run's cache keys."""
    store = RunArtifactStore.from_environment() if workspace_id and run_id and execution_id else None
    if store is None:
        return None
    plan = plan_step_cache(bundle_root, mode=mode, rerun_from=rerun_from)
    # Next to the bundle, so it is visible to the Docker host but never part
    # of the image build context or snapshot hash.
    cache_dir = Path(tempfile.mkdtemp(prefix="inlumen-step-cache-", dir=bundle_root.parent))
    try:
        StepCache(store.client, workspace_id).stage(plan, cache_dir)
    except Exception as exc:  # noqa: BLE001 - run without reuse rather than fail.
        logging.getLogger(__name__).warning("Step cache staging failed: %s", exc)
    for path in [cache_dir, *cache_dir.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    STEP_CACHE_DIRS[execution_id] = cache_dir
    return plan


def _release_step_cache(execution_id: str | None) -> None:
    cache_dir = STEP_CACHE_DIRS.pop(execution_id or "", None)
    if cache_dir is not None:
        shutil.rmtree(cache_dir, ignore_errors=True)


def _run_outputs_response(
    bundle_root: Path,
    *,
    workspace_id: str | None,
    run_id: str | None,
    cache_plan: StepCachePlan | None = None,
) -> dict[str, Any]:
    """Store a run's outputs by reference when possible, inline otherwise."""
    outputs, local_receipts = _collect_run_outputs(bundle_root)
    receipts = [
        {key: value for key, value in receipt.items() if not key.startswith("_")}
        for receipt in local_receipts
    ]
    store = RunArtifactStore.from_environment() if workspace_id and run_id else None
    if store is not None:
        try:
            response = {
                "run_outputs": store.publish(
                    workspace_id=workspace_id, run_id=run_id, outputs=outputs, receipts=receipts,
                ),
                "step_receipts": receipts,
            }
        except Exception as exc:  # noqa: BLE001 - keep the run's results inline instead.
            warning = f"Run outputs were kept inline because object storage failed: {exc}"
            return {
                "run_outputs": _read_run_output_files(bundle_root),
                "step_receipts": receipts,
                "artifact_storage_warning": warning,
            }
        if cache_plan is not None:
            try:
                StepCache(store.client, workspace_id).record(cache_plan, local_receipts, run_id=run_id)
            except Exception as exc:  # noqa: BLE001 - the run itself succeeded or failed already.
                response["step_cache_warning"] = f"Step results were not saved for reuse: {exc}"
        return response
    return {"run_outputs": _read_run_output_files(bundle_root), "step_receipts": receipts}


def validate_deployment_bundle_files(
    files: list[dict[str, Any]],
    *,
    targets: dict[str, Any] | None = None,
    mode: str = "validate",
    validate_argo: bool | None = None,
    validate_dagster: bool | None = None,
    materialize: bool = True,
    reinstall: bool = False,
    skip_install: bool = False,
    argo_lint: bool = False,
    argo_dry_run: bool = False,
    timeout_seconds: int = 900,
    runtime_secrets: dict[str, str] | None = None,
    execution_id: str | None = None,
    artifact_workspace_id: str | None = None,
    artifact_run_id: str | None = None,
    cache_mode: CacheMode = "reuse",
    rerun_from: str | None = None,
) -> dict[str, Any]:
    """Materialize, validate, and optionally repair an uploaded bundle.

    ``mode`` is "fast", "validate", "repair" or "validate-and-repair";
    another value raises ValueError. Unsafe paths, duplicate paths or content
    that does not match its size or checksum raise ValueError, and file
    entries that are not objects raise TypeError. In "fast" mode the step
    cache and the output collection are skipped; the Dagster project is still
    checked, and materialized when ``validate_dagster`` and ``materialize``
    are set. In the other modes, the step cache and the output collection run
    when ``targets["dagster"]`` and ``materialize`` are set. The temporary
    bundle directory is deleted before returning.

    The codegen API accepts bundle contents instead of a host filesystem path,
    so the backend and codegen service can be deployed independently without a
    shared volume or container-specific path translation.
    """
    normalized_mode = str(mode or "validate").strip().lower()
    if normalized_mode not in {"fast", "validate", "repair", "validate-and-repair"}:
        raise ValueError(f"Unsupported deployment validation mode: {normalized_mode}")

    workspace_parent = (
        os.getenv("CODEGEN_DEPLOYMENT_VALIDATION_WORKDIR", "").strip()
        or os.getenv("CODEGEN_VALIDATION_WORKDIR", "").strip()
    )
    if workspace_parent:
        Path(workspace_parent).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="inlumen-deployment-validation-",
        dir=workspace_parent or None,
    ) as temp_dir:
        bundle_root = Path(temp_dir)
        _materialize_bundle_files(files, bundle_root)
        execution_requested = (
            normalized_mode != "fast"
            and bool((targets or {}).get("dagster"))
            and materialize
        )
        cache_plan = (
            _prepare_step_cache(
                bundle_root,
                execution_id=execution_id,
                workspace_id=artifact_workspace_id,
                run_id=artifact_run_id,
                mode=cache_mode,
                rerun_from=rerun_from,
            )
            if execution_requested
            else None
        )
        try:
            return _validate_and_collect(
                bundle_root,
                normalized_mode=normalized_mode,
                execution_requested=execution_requested,
                cache_plan=cache_plan,
                artifact_workspace_id=artifact_workspace_id,
                artifact_run_id=artifact_run_id,
                targets=targets,
                validate_argo=validate_argo,
                validate_dagster=validate_dagster,
                materialize=materialize,
                reinstall=reinstall,
                skip_install=skip_install,
                argo_lint=argo_lint,
                argo_dry_run=argo_dry_run,
                timeout_seconds=timeout_seconds,
                runtime_secrets=runtime_secrets,
                execution_id=execution_id,
            )
        finally:
            _release_step_cache(execution_id)


def _validate_and_collect(
    bundle_root: Path,
    *,
    normalized_mode: str,
    execution_requested: bool,
    cache_plan: StepCachePlan | None,
    artifact_workspace_id: str | None,
    artifact_run_id: str | None,
    targets: dict[str, Any] | None,
    validate_argo: bool | None,
    validate_dagster: bool | None,
    materialize: bool,
    reinstall: bool,
    skip_install: bool,
    argo_lint: bool,
    argo_dry_run: bool,
    timeout_seconds: int,
    runtime_secrets: dict[str, str] | None,
    execution_id: str | None,
) -> dict[str, Any]:
    """Validate (and repair, by mode) a materialized bundle and build the service response.

    Repaired files are returned only when a repair ran and validation passed.
    Run outputs are collected when ``execution_requested`` is set (see
    ``validate_deployment_bundle_files``), even if ``validate_dagster`` turned
    the Dagster run off; otherwise the output lists are empty.
    """
    repair_report = None
    if normalized_mode in {"repair", "validate-and-repair"}:
        service_report = validate_and_repair_deployment_bundle(
            bundle_root,
            targets=targets,
            validate_argo=validate_argo,
            validate_dagster=validate_dagster,
            materialize=materialize,
            reinstall=reinstall,
            skip_install=skip_install,
            argo_lint=argo_lint,
            argo_dry_run=argo_dry_run,
            timeout_seconds=timeout_seconds,
            runtime_secrets=runtime_secrets,
            execution_id=execution_id,
        )
        repair_report = service_report.get("repair_report")
        validation_report = service_report.get("validation_report")
        if not isinstance(validation_report, dict):
            validation_report = service_report
    else:
        validation_report = validate_deployment_bundle(
            bundle_root,
            targets=targets,
            validate_argo=validate_argo,
            validate_dagster=validate_dagster,
            materialize=materialize,
            reinstall=reinstall,
            skip_install=skip_install,
            argo_lint=argo_lint,
            argo_dry_run=argo_dry_run,
            timeout_seconds=timeout_seconds,
            runtime_secrets=runtime_secrets,
            execution_id=execution_id,
        )

    ok = bool(validation_report.get("ok"))
    return {
        "ok": ok,
        "validation_report": validation_report,
        "repair_report": repair_report,
        "repaired_files": (
            _read_repaired_bundle_files(bundle_root)
            if ok and repair_report is not None
            else []
        ),
        # Failed runs still return what earlier steps published, so users
        # can inspect partial results and see where the pipeline stopped.
        **(
            _run_outputs_response(
                bundle_root,
                workspace_id=artifact_workspace_id,
                run_id=artifact_run_id,
                cache_plan=cache_plan,
            )
            if execution_requested
            else {"run_outputs": [], "step_receipts": []}
        ),
    }


def main() -> int:
    """Validate a bundle directory from the command line; print the report and return 0 when it is valid."""
    parser = argparse.ArgumentParser(
        description="Validate an InLumen generated deployment bundle."
    )
    parser.add_argument("bundle_path")
    parser.add_argument(
        "--target", choices=["argo", "dagster"], action="append", default=[]
    )
    parser.add_argument(
        "--dagster-only",
        action="store_true",
        help="Run the legacy Dagster project validator only.",
    )
    parser.add_argument("--no-materialize", action="store_true")
    parser.add_argument("--reinstall", action="store_true")
    parser.add_argument("--skip-install", action="store_true")
    parser.add_argument("--argo-lint", action="store_true")
    parser.add_argument("--argo-dry-run", action="store_true")
    parser.add_argument("--timeout-seconds", type=int, default=900)
    args = parser.parse_args()

    if args.dagster_only:
        report = validate_dagster_project(
            Path(args.bundle_path),
            materialize=not args.no_materialize,
            reinstall=args.reinstall,
            skip_install=args.skip_install,
            timeout_seconds=args.timeout_seconds,
        )
    else:
        targets = (
            {
                "argo": "argo" in args.target,
                "dagster": "dagster" in args.target,
            }
            if args.target
            else None
        )
        report = validate_deployment_bundle(
            Path(args.bundle_path),
            targets=targets,
            materialize=not args.no_materialize,
            reinstall=args.reinstall,
            skip_install=args.skip_install,
            argo_lint=args.argo_lint,
            argo_dry_run=args.argo_dry_run,
            timeout_seconds=args.timeout_seconds,
        )
    print(json.dumps(report, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
