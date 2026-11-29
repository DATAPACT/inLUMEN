"""Run generated code in Docker containers and check what it produced.

The code generator (``inlumen.codegen.generator``) calls this module to try a
generated step, or a whole compiled pipeline, on sample inputs before it
accepts the code. The module

- prepares a temporary workspace with the generated files, sample inputs and
  an input manifest (``write_sample_inputs``);
- builds or reuses a Docker image with the step's Python requirements
  installed (``_cached_dependency_image``);
- runs the code in a container as a non-root user (``sandbox_user``), with a
  read-only root, no capabilities and no network access (a whole pipeline may
  get network access when the plan allows it);
- checks the output files against the declared outputs
  (``validate_output_manifest``, ``validate_output_shape``).

Docker is used only when ``docker_validation_enabled()`` is true: through
``use_sandbox(DockerSandbox())`` or the environment variable
``CODEGEN_DOCKER_VALIDATION_ENABLED``. Otherwise every check returns a report
with status ``not_run``. The codegen service (``codegen/app/main.py``) calls
``cancel_sandbox_run`` to stop the containers of a cancelled run.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import tarfile
import tempfile
import threading
import wave
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import docker
import httpx
from docker.errors import DockerException, ImageNotFound
from docker.utils import parse_repository_tag
from packaging.requirements import InvalidRequirement, Requirement
from requests.exceptions import ReadTimeout

from inlumen.contracts.artifact_runtime import ArtifactContractError, CONTRACT_ID, atomic_json, validate_artifact, validate_result
from .resource_policy import RESOURCE_PROFILES
from .schemas import (
    ExpectedArtifact,
    FileDescriptor,
    FileSample,
    GeneratedArtifact,
    ValidationReport,
)

# The public names of this module, see the Stability section of the README.
__all__ = [
    "DockerSandbox",
    "NoSandbox",
    "Sandbox",
    "cancel_sandbox_run",
]

DOCKER_VALIDATION_ENV = "CODEGEN_DOCKER_VALIDATION_ENABLED"
VALIDATION_WORKDIR_ENV = "CODEGEN_VALIDATION_WORKDIR"
DEFAULT_VALIDATION_WORKDIR = "/tmp/inlumen-codegen-workspaces"
INPUT_FILE_BASE_URL_ENV = "CODEGEN_INPUT_FILE_BASE_URL"
INPUT_FILE_MAX_BYTES_ENV = "CODEGEN_INPUT_FILE_MAX_BYTES"
INPUT_FILE_ALLOW_HTTP_ENV = "CODEGEN_INPUT_FILE_ALLOW_INSECURE_HTTP"
DEPENDENCY_INSTALL_TIMEOUT_ENV = "CODEGEN_DEPENDENCY_INSTALL_TIMEOUT_SECONDS"
DEFAULT_DEPENDENCY_INSTALL_TIMEOUT_SECONDS = 600
SANDBOX_RUN_LABEL = "inlumen.codegen.run_id"
_ACTIVE_SANDBOX_CONTAINERS: dict[str, set[str]] = {}
_CANCELLED_SANDBOX_RUNS: set[str] = set()
_SANDBOX_LOCK = threading.RLock()
_STANDARD_SANDBOX_PROFILE = RESOURCE_PROFILES["standard"]
SANDBOX_USER_ENV = "CODEGEN_SANDBOX_USER"
# The user of the containers that run generated code when the service runs as
# root. It is the user of the deployment validation containers
# (codegen/app/deployment_validation.py).
FALLBACK_SANDBOX_USER = (65532, 65532)

# Limits and writable locations of the containers that run generated code.
# They must match the execution container of a deployment run in
# codegen/app/deployment_validation.py (_isolated_dagster_execution and
# _isolated_runtime_environment), so that validation is not stricter than
# execution. Change both places together.
SANDBOX_PIDS_LIMIT = 256
SANDBOX_TMPFS = {"/tmp": "rw,noexec,nosuid,size=256m,mode=1777"}
# A disk-backed writable folder of the run's workspace, mounted at this path.
# The root is read-only and the user may have no home directory in the image,
# so the home directory, caches and temporary files live here, not in the
# memory-backed /tmp.
SANDBOX_RUNTIME_MOUNT = "/runtime"
SANDBOX_RUNTIME_DIRECTORIES = ("home", "cache", "tmp", "huggingface")
SANDBOX_HOME_ENVIRONMENT = {
    "HOME": "/runtime/home",
    "XDG_CACHE_HOME": "/runtime/cache",
    "TMPDIR": "/runtime/tmp",
    "HF_HOME": "/runtime/huggingface",
    "HF_HUB_CACHE": "/runtime/huggingface/hub",
}
# Host folder, inside the run's workspace, that is mounted at SANDBOX_RUNTIME_MOUNT.
_SANDBOX_RUNTIME_DIRNAME = ".sandbox-runtime"


def log_tail(logs: bytes, limit: int) -> str:
    """The last ``limit`` characters of a container log.

    A failed run ends with the traceback and the exception, so the end of the
    log is the part a repair needs.
    """
    text = logs.decode("utf-8", errors="replace")
    if len(text) <= limit:
        return text
    return "[earlier output omitted] " + text[-limit:]


def thread_limit_environment(cpus: float) -> dict[str, str]:
    """Caps the thread pools of numeric libraries at the sandbox's CPU count.

    OpenBLAS, OpenMP, MKL and numexpr size their pools from the host's CPUs, not the
    container's CPU quota. On a large host (72 CPUs) numpy then starts 64 threads per
    process, which exceeds the sandbox's process limit and kills the pipeline before
    its code runs ("pthread_create failed")."""
    threads = str(max(1, int(cpus)))
    return {
        name: threads
        for name in (
            "OPENBLAS_NUM_THREADS",
            "OMP_NUM_THREADS",
            "MKL_NUM_THREADS",
            "NUMEXPR_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS",
        )
    }


def sandbox_user() -> tuple[int, int]:
    """The numeric user and group id that run generated code in containers.

    A service that is not root runs the containers as its own user and group,
    so it owns the files they write in the bind-mounted workspace: it can read
    them back and remove the workspace afterwards. If that group is 0, the
    user id is used as group id instead. A service that runs as root uses
    ``FALLBACK_SANDBOX_USER`` (65532:65532) and hands the workspace to that
    user before each run (``_hand_workspace_to``).

    ``$CODEGEN_SANDBOX_USER`` (``uid:gid``, numbers, neither 0) sets the
    user. A service that is not root accepts only its own uid there, because
    it could not remove files owned by another user. Raises
    ``SandboxUnavailable`` for any other value; the callers turn this into an
    invalid validation report before any container starts.
    """
    service_uid = os.geteuid() if hasattr(os, "geteuid") else None
    raw = os.getenv(SANDBOX_USER_ENV, "").strip()
    if raw:
        match = re.fullmatch(r"(\d+):(\d+)", raw)
        if match is None or int(match.group(1)) == 0 or int(match.group(2)) == 0:
            raise SandboxUnavailable(
                f"{SANDBOX_USER_ENV} must be 'uid:gid' with numeric ids, neither "
                f"of them 0; got {raw!r}."
            )
        uid, gid = int(match.group(1)), int(match.group(2))
        if service_uid not in (None, 0, uid):
            raise SandboxUnavailable(
                f"{SANDBOX_USER_ENV}={raw} differs from the service user "
                f"{service_uid}; the service could not remove the files the "
                "sandbox writes. Leave it unset, or run the service as root."
            )
        return uid, gid
    if service_uid:
        return service_uid, os.getegid() or service_uid
    # Root, or a platform without user ids (Windows).
    return FALLBACK_SANDBOX_USER


def _sandbox_user_or_report(checks: list[str]) -> tuple[tuple[int, int] | None, ValidationReport | None]:
    """``sandbox_user()``, or an invalid report that names the bad setting."""
    try:
        return sandbox_user(), None
    except SandboxUnavailable as exc:
        return None, ValidationReport(
            status="invalid",
            checks=checks,
            errors=[f"Sandbox configuration error: {exc}"],
        )


def _prepare_sandbox_runtime(workspace: Path) -> Path:
    """Create the folders mounted at ``SANDBOX_RUNTIME_MOUNT`` and return their root."""
    root = workspace / _SANDBOX_RUNTIME_DIRNAME
    for name in SANDBOX_RUNTIME_DIRECTORIES:
        (root / name).mkdir(parents=True, exist_ok=True)
    return root


def _hand_workspace_to(workspace: Path, user: tuple[int, int]) -> None:
    """Make ``user`` the owner of every entry of ``workspace``, if the service is root.

    The container user must read the mounted inputs and write the mounted
    output folders. A service that is not root runs containers as itself
    (``sandbox_user``) and owns the workspace already, so nothing changes.
    Links are not followed.
    """
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    uid, gid = user
    os.chown(workspace, uid, gid, follow_symlinks=False)
    for parent, directories, files in os.walk(workspace, followlinks=False):
        for name in directories + files:
            os.chown(os.path.join(parent, name), uid, gid, follow_symlinks=False)


def _execution_container_options(user: tuple[int, int]) -> dict[str, Any]:
    """Docker options shared by the containers that run generated code.

    Network, memory and CPU limits differ between a single step and a whole
    pipeline and are set by the callers, as are the mounts.
    """
    return {
        "user": f"{user[0]}:{user[1]}",
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "pids_limit": SANDBOX_PIDS_LIMIT,
        "tmpfs": dict(SANDBOX_TMPFS),
    }


class SandboxUnavailable(RuntimeError):
    """Docker could not prepare the sandbox, for example a dependency install failed."""

    pass


class SandboxImagePullError(DockerException):
    """The sandbox base image is missing and could not be pulled.

    The message names the image and the error reported by the registry. It is
    a ``DockerException``, so the validation report states it as the reason
    the validation failed.
    """

    pass


# Pulls of a missing base image: the first and one retry.
BASE_IMAGE_PULL_ATTEMPTS = 2


def _pull_stream_errors(client, image: str) -> list[str]:
    """Pull ``image`` with the low-level API; return the errors in the pull stream.

    docker-py's ``images.pull`` reads the stream without looking at it and
    then looks the image up, so a failed pull is reported as "No such image".
    Reading the stream here keeps the registry's own message.
    """
    repository, image_tag = parse_repository_tag(image)
    tag = image_tag or "latest"
    errors: list[str] = []
    try:
        for event in client.api.pull(repository, tag=tag, stream=True, decode=True):
            if isinstance(event, dict) and event.get("error"):
                detail = event.get("errorDetail") or {}
                errors.append(str(detail.get("message") or event["error"]))
    except DockerException as exc:
        errors.append(str(exc))
    return errors


def _ensure_base_image(client, image: str):
    """Return ``image``, pulling it when it is not present.

    An image that is present is returned without a pull. A failed pull is
    tried once more; when it still fails, ``SandboxImagePullError`` is raised
    with the image name and the pull errors.
    """
    try:
        return client.images.get(image)
    except ImageNotFound:
        pass
    problems: list[str] = []
    for attempt in range(1, BASE_IMAGE_PULL_ATTEMPTS + 1):
        errors = _pull_stream_errors(client, image)
        if not errors:
            try:
                return client.images.get(image)
            except ImageNotFound:
                errors = ["the pull ended without an error, but the image is not there"]
        problems.extend(f"attempt {attempt}: {error}" for error in errors)
    raise SandboxImagePullError(
        f"Could not pull the sandbox base image {image}: " + "; ".join(problems)
    )


class SandboxCancelled(RuntimeError):
    """The run was cancelled with ``cancel_sandbox_run`` while sandbox work was pending."""

    pass


@dataclass
class SandboxNodeRunResult:
    """Result of running one step in Docker for the next step.

    ``outputs`` describe copies of the published files in the hand-off folder;
    it is empty unless the run was valid.
    """

    flow_id: str
    validation_report: ValidationReport
    inputs: list[FileDescriptor]
    outputs: list[FileDescriptor]


@dataclass(frozen=True)
class DockerSandbox:
    """Run validation in Docker containers on the local Docker daemon.

    ``workdir`` holds the per-run workspaces (default: $CODEGEN_VALIDATION_WORKDIR
    or /tmp/inlumen-codegen-workspaces); it must be visible to the daemon.
    Generated code runs as the user given by ``sandbox_user()``: the user of
    this process when it is not root.
    """

    workdir: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class NoSandbox:
    """Skip execution checks: generated code is compiled and checked statically only."""

    workdir: str | None = None
    enabled: bool = False


Sandbox = DockerSandbox | NoSandbox

CURRENT_SANDBOX: ContextVar[Sandbox | None] = ContextVar("codegen_sandbox", default=None)


@contextmanager
def use_sandbox(sandbox: Sandbox | None) -> Iterator[None]:
    """Choose where this context's generated code runs (default: the environment)."""
    token = CURRENT_SANDBOX.set(sandbox)
    try:
        yield
    finally:
        CURRENT_SANDBOX.reset(token)


def docker_validation_enabled() -> bool:
    """Whether generated code is run in Docker in this context.

    A sandbox chosen with ``use_sandbox`` decides. Without one, the environment
    variable ``CODEGEN_DOCKER_VALIDATION_ENABLED`` must be 1, true, yes or on.
    """
    sandbox = CURRENT_SANDBOX.get()
    if sandbox is not None:
        return sandbox.enabled
    return os.getenv(DOCKER_VALIDATION_ENV, "").lower() in {"1", "true", "yes", "on"}


def cancel_sandbox_run(run_id: str) -> None:
    """Mark a run cancelled and terminate every registered Docker container."""
    if not run_id:
        return
    with _SANDBOX_LOCK:
        _CANCELLED_SANDBOX_RUNS.add(run_id)
        container_ids = list(_ACTIVE_SANDBOX_CONTAINERS.get(run_id, set()))
    client = None
    try:
        client = docker.from_env()
        containers = {
            container.id: container
            for container in client.containers.list(
                all=True,
                filters={"label": f"{SANDBOX_RUN_LABEL}={run_id}"},
            )
        }
        for container_id in container_ids:
            try:
                containers.setdefault(
                    container_id,
                    client.containers.get(container_id),
                )
            except DockerException:
                pass
        for container in containers.values():
            try:
                container.remove(force=True)
            except DockerException:
                pass
    finally:
        if client is not None:
            client.close()


def _raise_if_sandbox_cancelled(run_id: str | None) -> None:
    if not run_id:
        return
    with _SANDBOX_LOCK:
        if run_id in _CANCELLED_SANDBOX_RUNS:
            raise SandboxCancelled(f"Sandbox work for run {run_id} was cancelled.")


def _register_sandbox_container(run_id: str | None, container) -> None:
    if not run_id:
        return
    with _SANDBOX_LOCK:
        if run_id in _CANCELLED_SANDBOX_RUNS:
            try:
                container.remove(force=True)
            except DockerException:
                pass
            raise SandboxCancelled(f"Sandbox work for run {run_id} was cancelled.")
        _ACTIVE_SANDBOX_CONTAINERS.setdefault(run_id, set()).add(container.id)


def _unregister_sandbox_container(run_id: str | None, container) -> None:
    if not run_id or container is None:
        return
    with _SANDBOX_LOCK:
        containers = _ACTIVE_SANDBOX_CONTAINERS.get(run_id)
        if containers is None:
            return
        containers.discard(container.id)
        if not containers:
            _ACTIVE_SANDBOX_CONTAINERS.pop(run_id, None)


def validate_node_with_docker(
    *,
    flow_id: str,
    artifact: GeneratedArtifact,
    input_files: list[FileDescriptor],
    parameters: dict[str, object] | None = None,
    timeout_seconds: int,
    run_id: str | None = None,
    stage_callback: Callable[[str], None] | None = None,
) -> ValidationReport:
    """Run one generated step on sample inputs in Docker and check its outputs.

    The workspace is temporary and removed afterwards. When the run is invalid,
    ``evidence`` lists the files the step received, for the repair prompt.
    Returns status ``not_run`` when Docker validation is disabled.
    """
    checks = [
        "docker_validation_enabled",
        "docker_build",
        "sample_input_manifest",
        "container_sample_run",
        "output_manifest_contract",
        "output_file_shape",
    ]
    if not docker_validation_enabled():
        return ValidationReport(
            status="not_run",
            checks=checks,
            warnings=[
                f"Docker execution validation skipped; set {DOCKER_VALIDATION_ENV}=true."
            ],
        )

    with validation_workspace(flow_id) as tmp:
        workspace = Path(tmp)
        inputs_dir = workspace / "inputs"
        outputs_dir = workspace / "outputs"
        context_path = workspace / "context.json"
        inputs_dir.mkdir()
        outputs_dir.mkdir()
        context_path.write_text("{}\n", encoding="utf-8")
        write_generated_files(workspace, artifact)
        manifest_path = inputs_dir / "input_manifest.json"
        write_sample_inputs(manifest_path, inputs_dir, input_files)

        report = run_docker_validation(
            flow_id=flow_id,
            workspace=workspace,
            inputs_dir=inputs_dir,
            outputs_dir=outputs_dir,
            input_manifest_path=manifest_path,
            output_manifest_path=workspace / "runtime" / "outputs.json",
            context_path=context_path,
            expected_outputs=artifact.data_contract.outputs,
            timeout_seconds=timeout_seconds,
            checks=checks,
            parameters=parameters,
            run_id=run_id,
            stage_callback=stage_callback,
        )
        if report.status == "invalid":
            report.evidence = {
                "failed_node": flow_id,
                "received_files": describe_received_files(inputs_dir),
            }
        return report


def execute_node_with_docker_handoff(
    *,
    flow_id: str,
    artifact: GeneratedArtifact,
    input_files: list[FileDescriptor],
    handoff_dir: Path,
    timeout_seconds: int,
    run_id: str | None = None,
    stage_callback: Callable[[str], None] | None = None,
) -> SandboxNodeRunResult:
    """Run one generated step in Docker and keep its outputs for the next step.

    Like ``validate_node_with_docker``, but a valid run's output files are
    copied to ``handoff_dir``, which outlives the temporary workspace. When
    Docker validation is disabled, the declared outputs are returned unchanged
    with a ``not_run`` report.
    """
    checks = [
        "docker_validation_enabled",
        "docker_build",
        "sample_input_manifest",
        "container_sample_run",
        "output_manifest_contract",
        "output_file_shape",
        "edge_output_handoff",
    ]
    if not docker_validation_enabled():
        report = ValidationReport(
            status="not_run",
            checks=checks,
            warnings=[
                f"Docker execution validation skipped; set {DOCKER_VALIDATION_ENV}=true."
            ],
        )
        return SandboxNodeRunResult(
            flow_id=flow_id,
            validation_report=report,
            inputs=input_files,
            outputs=artifact.data_contract.outputs,
        )

    with validation_workspace(flow_id) as tmp:
        workspace = Path(tmp)
        inputs_dir = workspace / "inputs"
        outputs_dir = workspace / "outputs"
        context_path = workspace / "context.json"
        inputs_dir.mkdir()
        outputs_dir.mkdir()
        context_path.write_text("{}\n", encoding="utf-8")
        write_generated_files(workspace, artifact)
        manifest_path = inputs_dir / "input_manifest.json"
        write_sample_inputs(manifest_path, inputs_dir, input_files)

        report = run_docker_validation(
            flow_id=flow_id,
            workspace=workspace,
            inputs_dir=inputs_dir,
            outputs_dir=outputs_dir,
            input_manifest_path=manifest_path,
            output_manifest_path=workspace / "runtime" / "outputs.json",
            context_path=context_path,
            expected_outputs=artifact.data_contract.outputs,
            timeout_seconds=timeout_seconds,
            checks=checks,
            run_id=run_id,
            stage_callback=stage_callback,
        )
        if report.status == "invalid":
            report.evidence = {
                "failed_node": flow_id,
                "received_files": describe_received_files(inputs_dir),
            }
        outputs: list[FileDescriptor] = []
        if report.status == "valid":
            outputs = persist_descriptors_for_handoff(
                output_descriptors_from_manifest(
                    workspace / "runtime" / "outputs.json",
                    outputs_dir,
                    artifact.data_contract.outputs,
                ),
                handoff_dir,
            )
        return SandboxNodeRunResult(
            flow_id=flow_id,
            validation_report=report,
            inputs=input_files,
            outputs=outputs,
        )


def validate_pipeline_with_docker(
    *,
    ordered_flow_ids: list[str],
    artifacts_by_node: dict[str, GeneratedArtifact],
    root_inputs_by_node: dict[str, list[FileDescriptor]],
    timeout_seconds: int,
) -> ValidationReport:
    """Run the generated steps one after another in Docker, passing files along.

    Steps run in the order of ``ordered_flow_ids``; ids without an artifact are
    skipped. Each step reads the root inputs given for it and the published
    files of its upstream steps. The loop stops at the first error: once a
    step has failed or an upstream file is missing, no later step runs.
    """
    checks = [
        "docker_validation_enabled",
        "docker_build",
        "sample_input_manifest",
        "container_sample_run",
        "output_manifest_contract",
        "output_file_shape",
        "edge_output_handoff",
    ]
    if not docker_validation_enabled():
        return ValidationReport(
            status="not_run",
            checks=checks,
            warnings=[
                f"Docker execution validation skipped; set {DOCKER_VALIDATION_ENV}=true."
            ],
        )

    errors: list[str] = []
    warnings: list[str] = []
    produced_outputs: dict[str, list[FileDescriptor]] = {}

    with validation_workspace("pipeline-handoff") as handoff_tmp:
        handoff_root = Path(handoff_tmp)
        for flow_id in ordered_flow_ids:
            artifact = artifacts_by_node.get(flow_id)
            if artifact is None:
                continue
            with validation_workspace(flow_id) as tmp:
                workspace = Path(tmp)
                inputs_dir = workspace / "inputs"
                outputs_dir = workspace / "outputs"
                context_path = workspace / "context.json"
                inputs_dir.mkdir()
                outputs_dir.mkdir()
                context_path.write_text("{}\n", encoding="utf-8")
                write_generated_files(workspace, artifact)

                inherited_inputs: list[FileDescriptor] = []
                for expected in artifact.data_contract.inputs:
                    if not expected.source_node:
                        continue
                    upstream = produced_outputs.get(expected.source_node, [])
                    if len(upstream) > 1:
                        # Several outputs: the connection reads its producer port's artifact.
                        upstream = [item for item in upstream if item.port and item.port == expected.source_port]
                    if len(upstream) != 1:
                        errors.append(f"Node {flow_id}, connection {expected.connection_id}: expected one published artifact from {expected.source_node}")
                        break
                    inherited_inputs.append(FileDescriptor(
                        **{key: value for key, value in expected.model_dump(mode="json").items()
                           if key in FileDescriptor.model_fields}, sample=upstream[0].sample))
                if errors:
                    break

                manifest_path = inputs_dir / "input_manifest.json"
                write_sample_inputs(
                    manifest_path,
                    inputs_dir,
                    [*root_inputs_by_node.get(flow_id, []), *inherited_inputs],
                )
                report = run_docker_validation(
                    flow_id=flow_id,
                    workspace=workspace,
                    inputs_dir=inputs_dir,
                    outputs_dir=outputs_dir,
                    input_manifest_path=manifest_path,
                    output_manifest_path=workspace / "runtime" / "outputs.json",
                    context_path=context_path,
                    expected_outputs=artifact.data_contract.outputs,
                    timeout_seconds=timeout_seconds,
                    checks=checks,
                )
                errors.extend([f"Node {flow_id}: {error}" for error in report.errors])
                warnings.extend(
                    [f"Node {flow_id}: {warning}" for warning in report.warnings]
                )
                if report.status == "valid":
                    produced_outputs[flow_id] = persist_descriptors_for_handoff(
                        output_descriptors_from_manifest(
                            workspace / "runtime" / "outputs.json",
                            outputs_dir,
                            artifact.data_contract.outputs,
                        ),
                        handoff_root / flow_id,
                    )

    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
        warnings=warnings,
    )


RECEIVED_FILES_LIMIT = 12
RECEIVED_VALUE_CHARS = 60
_FAILED_NODE = re.compile(r"Node (\S+): the step's program exited with status")


def describe_received_files(directory: Path) -> list[dict[str, Any]]:
    """What a step found in its input folder: names, columns, sizes, two rows.

    A repair needs the real shape of the data the failing step read, which
    can differ from what the earlier steps declared.
    """
    described: list[dict[str, Any]] = []
    if not directory.is_dir():
        return described
    files = sorted(
        path for path in directory.rglob("*")
        if path.is_file() and path.name != "input_manifest.json"
    )
    for path in files[:RECEIVED_FILES_LIMIT]:
        entry: dict[str, Any] = {
            "filename": path.relative_to(directory).as_posix(),
            "size_bytes": path.stat().st_size,
        }
        suffix = path.suffix.lower()
        try:
            if suffix in {".csv", ".tsv"}:
                with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                    reader = csv.reader(handle, delimiter="\t" if suffix == ".tsv" else ",")
                    entry["columns"] = next(reader, [])
                    rows = [row for _, row in zip(range(2), reader)]
                    entry["first_rows"] = [
                        [value[:RECEIVED_VALUE_CHARS] for value in row] for row in rows
                    ]
                    entry["row_count"] = len(rows) + sum(1 for _ in reader)
            elif suffix == ".json" and entry["size_bytes"] <= 1024 * 1024:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    entry["keys"] = sorted(map(str, payload))[:30]
                elif isinstance(payload, list):
                    entry["items"] = len(payload)
                    if payload and isinstance(payload[0], dict):
                        entry["keys"] = sorted(map(str, payload[0]))[:30]
        except (OSError, ValueError, csv.Error):
            entry["unreadable"] = True
        described.append(entry)
    return described


def persist_descriptors_for_handoff(
    descriptors: list[FileDescriptor],
    handoff_dir: Path,
) -> list[FileDescriptor]:
    """Copy published files out of a workspace that is about to be removed.

    Descriptors whose sample does not name an existing file or folder are
    dropped. The returned descriptors point at the copies in ``handoff_dir``
    and carry up to three sample rows of CSV/TSV tables and JSON files.
    """
    persisted: list[FileDescriptor] = []
    for descriptor in descriptors:
        source_path = existing_sample_file(descriptor.sample)
        if source_path is None:
            continue
        handoff_dir.mkdir(parents=True, exist_ok=True)
        target_path = handoff_dir / source_path.name
        if source_path.is_dir():
            shutil.copytree(source_path, target_path)
        else:
            shutil.copy2(source_path, target_path)
        persisted.append(
            FileDescriptor(
                filename=descriptor.filename,
                source_node=descriptor.source_node,
                connection_id=descriptor.connection_id,
                target_port=descriptor.target_port,
                representation=descriptor.representation,
                members=descriptor.members,
                kind=descriptor.kind,
                format=descriptor.format,
                columns=descriptor.columns,
                required_columns=descriptor.required_columns,
                schema=descriptor.schema,
                semantic_role=descriptor.semantic_role,
                sample=FileSample(
                    rows=sample_rows_for_descriptor(target_path, descriptor),
                    text=str(target_path),
                ),
            )
        )
    return persisted


def sample_rows_for_descriptor(
    path: Path,
    descriptor: FileDescriptor,
    *,
    limit: int = 3,
) -> list[dict[str, object]]:
    """The first ``limit`` rows of a CSV/TSV table or JSON file, as dictionaries.

    A JSON object counts as one row. Other kinds and unreadable files give an
    empty list.
    """
    if descriptor.kind == "table" and descriptor.format in {"csv", "tsv"}:
        delimiter = "\t" if descriptor.format == "tsv" else ","
        try:
            with path.open("r", encoding="utf-8", newline="") as handle:
                return [
                    dict(row)
                    for _, row in zip(
                        range(limit), csv.DictReader(handle, delimiter=delimiter)
                    )
                ]
        except OSError:
            return []
    if descriptor.kind == "json":
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if isinstance(payload, list):
            return [item for item in payload[:limit] if isinstance(item, dict)]
        if isinstance(payload, dict):
            return [payload]
    return []


def write_generated_files(workspace: Path, artifact: GeneratedArtifact) -> None:
    """Write the generated files into ``workspace``, except the validation report."""
    for file_item in artifact.files:
        if file_item.filename == "validation-report.json":
            continue
        path = workspace / file_item.filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(file_item.content, encoding="utf-8")


def validation_workspace(flow_id: str):
    """A temporary directory for one run, removed when its ``with`` block ends.

    It is created under the sandbox's ``workdir``, else under
    ``$CODEGEN_VALIDATION_WORKDIR``, else under /tmp/inlumen-codegen-workspaces.
    The Docker daemon bind-mounts folders from it, so the path must be the same
    for this process and for the daemon.
    """
    sandbox = CURRENT_SANDBOX.get()
    root = Path(
        (sandbox.workdir if sandbox is not None else None)
        or os.getenv(VALIDATION_WORKDIR_ENV, DEFAULT_VALIDATION_WORKDIR)
    )
    root.mkdir(parents=True, exist_ok=True)
    # A step id can hold characters that are not valid in a file name (e.g. "/").
    prefix = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(flow_id)).strip(".-") or "step"
    try:
        return tempfile.TemporaryDirectory(
            prefix=f"inlumen-codegen-{prefix}-",
            dir=str(root),
        )
    except FileNotFoundError as exc:
        # The directory is listed but nothing can be created in it: the host
        # folder behind this bind mount was deleted (e.g. a /tmp cleanup).
        raise RuntimeError(
            f"Validation workspace {root} is a stale bind mount; its host folder "
            "was removed. Recreate the codegen container "
            "(docker compose up -d --force-recreate codegen)."
        ) from exc


def existing_sample_file(sample: FileSample | None) -> Path | None:
    """Return a real sample file without mistaking inline sample text for a path."""
    raw_path = str(sample.text or "").strip() if sample else ""
    if not raw_path:
        return None
    try:
        candidate = Path(raw_path)
        return candidate if candidate.is_file() or candidate.is_dir() else None
    except (OSError, ValueError):
        # JSON/text descriptors store literal content in ``sample.text``. Long or
        # multi-line values are valid samples but are not valid filesystem paths.
        return None


def write_sample_inputs(
    manifest_path: Path,
    inputs_dir: Path,
    input_files: list[FileDescriptor],
) -> None:
    """Put one file per input descriptor in ``inputs_dir`` and write the manifest.

    A file that already exists is kept. Otherwise its bytes come, in this
    order, from embedded base64 content, from a sample file path, from a data
    URI, from the configured input URL (``fetch_configured_input``), or from a
    small synthetic file (``write_sample_file``). Manifest paths are the paths
    inside the container (/inlumen/inputs/...).
    """
    entries = []
    for file_item in input_files:
        relative = Path(file_item.filename)
        path = inputs_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            sample_path = existing_sample_file(file_item.sample)
            if file_item.sample and file_item.sample.content_base64 is not None:
                write_embedded_media(path, file_item)
            elif sample_path is not None:
                if sample_path.is_dir():
                    shutil.copytree(sample_path, path)
                else:
                    shutil.copy2(sample_path, path)
            elif write_embedded_media(path, file_item) or fetch_configured_input(path, file_item):
                pass
            else:
                write_sample_file(path, file_item)
        entries.append(
            {
                "name": Path(file_item.filename).stem,
                "source_node": file_item.source_node,
                "connection_id": file_item.connection_id,
                "target_port": file_item.target_port,
                "representation": file_item.representation,
                "members": file_item.members,
                "filename": file_item.filename,
                "path": f"/inlumen/inputs/{file_item.filename}",
                "kind": file_item.kind or "binary",
                "format": file_item.format,
                "columns": file_item.columns,
                "required_columns": file_item.required_columns,
                "schema": file_item.schema,
                "semantic_role": file_item.semantic_role,
            }
        )
    manifest = {
        "schema_version": "inlumen.input-manifest@1",
        "inputs": entries,
        "files": entries,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def write_embedded_media(path: Path, file_item: FileDescriptor) -> bool:
    """Write a sample's base64 content or data URI to ``path``.

    Returns False when the sample has neither. Raises ``RuntimeError`` for
    invalid base64, for content larger than ``$CODEGEN_INPUT_FILE_MAX_BYTES``
    (default 50 MiB), or when ``content_sha256`` does not match.
    """
    sample = file_item.sample
    encoded = sample.content_base64 if sample else None
    if encoded is None:
        data_uri = sample.data_uri if sample else None
        if not data_uri or not data_uri.startswith("data:") or "," not in data_uri:
            return False
        _, encoded = data_uri.split(",", 1)
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise RuntimeError(f"Invalid embedded sample for {file_item.filename}") from exc
    max_bytes = int(os.getenv(INPUT_FILE_MAX_BYTES_ENV) or 50 * 1024 * 1024)
    if len(content) > max_bytes:
        raise RuntimeError(
            f"Embedded sample {file_item.filename} exceeds {max_bytes} bytes"
        )
    if sample and sample.content_sha256:
        import hashlib
        if hashlib.sha256(content).hexdigest() != sample.content_sha256:
            raise RuntimeError("Validation input integrity check failed")
    path.write_bytes(content)
    return True


def fetch_configured_input(path: Path, file_item: FileDescriptor) -> bool:
    """Download a real input file from ``$CODEGEN_INPUT_FILE_BASE_URL`` to ``path``.

    Returns False when no URL is configured or the file has no bucket. In an
    authenticated workspace a file with a bucket must already have been
    staged, so this raises instead of downloading. The URL must be HTTPS
    (HTTP only with ``CODEGEN_INPUT_FILE_ALLOW_INSECURE_HTTP``) and must not
    hold credentials; redirects are not followed. Raises ``RuntimeError`` when
    the download fails or exceeds the size limit. After a network or file
    error the partial file is removed; after the size error it is not.
    """
    from .workspace import EXECUTION_WORKSPACE
    # Authenticated workspaces must receive bytes authorized by the backend.
    # Never substitute a preview or try a shared credential on the user API.
    if EXECUTION_WORKSPACE.get() != "local-workspace" and file_item.bucket:
        raise RuntimeError("Authenticated validation input was not staged; start a new generation run")
    base_url = os.getenv(INPUT_FILE_BASE_URL_ENV, "").strip()
    if not base_url or not file_item.bucket:
        return False
    parsed = urlsplit(base_url)
    allow_http = os.getenv(INPUT_FILE_ALLOW_HTTP_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if (
        parsed.scheme not in ({"https", "http"} if allow_http else {"https"})
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise RuntimeError(
            f"{INPUT_FILE_BASE_URL_ENV} must be a configured HTTPS URL "
            "without embedded credentials"
        )
    bucket_id = str(file_item.bucket).removeprefix("files-step-id-")
    max_bytes = int(os.getenv(INPUT_FILE_MAX_BYTES_ENV) or 50 * 1024 * 1024)
    headers = {}
    api_key = os.getenv("CODEGEN_INPUT_FILE_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with httpx.stream(
            "GET",
            base_url,
            params={
                "container_id": bucket_id,
                "filename": file_item.filename,
            },
            headers=headers,
            timeout=30,
            follow_redirects=False,
        ) as response:
            response.raise_for_status()
            content_length = int(response.headers.get("content-length") or 0)
            if content_length > max_bytes:
                raise RuntimeError(
                    f"Input {file_item.filename} exceeds {max_bytes} bytes"
                )
            written = 0
            with path.open("wb") as handle:
                for chunk in response.iter_bytes():
                    written += len(chunk)
                    if written > max_bytes:
                        raise RuntimeError(
                            f"Input {file_item.filename} exceeds {max_bytes} bytes"
                        )
                    handle.write(chunk)
    except (httpx.HTTPError, OSError) as exc:
        path.unlink(missing_ok=True)
        raise RuntimeError(
            f"Could not fetch real validation input {file_item.filename}: {exc}"
        ) from exc
    return True


def write_sample_file(path: Path, file_item: FileDescriptor) -> None:
    """Write a small synthetic input when no real sample is available.

    Tables get a header and the sample rows (or one empty row), JSON and text
    files get the sample, WAV files one second of a 220 Hz tone, PNG and PDF
    files a small valid image or page. Anything else gets the sample text.
    """
    sample = file_item.sample
    rows = sample.rows if sample else []
    text = sample.text if sample else None
    if file_item.kind == "table" and file_item.format in {"csv", "tsv"}:
        delimiter = "\t" if file_item.format == "tsv" else ","
        columns = file_item.columns or sorted({key for row in rows for key in row})
        if not columns:
            columns = ["value"]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns, delimiter=delimiter)
            writer.writeheader()
            writer.writerows(rows or [{column: "" for column in columns}])
        return
    if file_item.kind == "json":
        payload = rows if rows else json.loads(text) if text else []
        path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return
    if file_item.kind == "text":
        path.write_text(text or "", encoding="utf-8")
        return
    file_format = str(file_item.format or path.suffix.lstrip(".")).lower()
    if file_format in {"wav", "wave"}:
        sample_rate = 16000
        frames = [
            int(12000 * math.sin(2 * math.pi * 220 * index / sample_rate))
            for index in range(sample_rate)
        ]
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(sample_rate)
            handle.writeframes(struct.pack(f"<{len(frames)}h", *frames))
        return
    if file_format == "png":
        path.write_bytes(_validation_png_bytes())
        return
    if file_format == "pdf":
        path.write_bytes(_validation_pdf_bytes())
        return
    path.write_bytes((text or "").encode("utf-8"))


def _validation_png_bytes(width: int = 64, height: int = 64) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            rows.extend(
                (
                    (x * 255) // max(1, width - 1),
                    (y * 255) // max(1, height - 1),
                    ((x + y) * 255) // max(1, width + height - 2),
                )
            )
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )


def _validation_pdf_bytes() -> bytes:
    text = "InLumen multimodal pipeline validation document."
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    payload = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(payload))
        payload.extend(f"{index} 0 obj\n".encode("ascii"))
        payload.extend(body)
        payload.extend(b"\nendobj\n")
    xref_offset = len(payload)
    payload.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    payload.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        payload.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    payload.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(payload)


def validate_pipeline_program_with_docker(
    *,
    pipeline_source: str,
    plan: dict,
    requirements: list[str],
    input_files: list[FileDescriptor],
    base_image: str,
    timeout_seconds: int,
    network_allowed: bool,
    run_id: str | None = None,
    stage_callback: Callable[[str], None] | None = None,
) -> ValidationReport:
    """Execute one complete pipeline using a dependency image cached by hash."""
    checks = [
        "docker_validation_enabled",
        "pipeline_dependency_image_cache",
        "pipeline_sample_input_manifest",
        "whole_pipeline_sample_run",
        "compiled_packages_artifact_handoff",
        "per_node_output_manifest_contract",
        "per_node_output_file_shape",
    ]
    if not docker_validation_enabled():
        return ValidationReport(
            status="not_run",
            checks=checks,
            warnings=[
                f"Docker execution validation skipped; set {DOCKER_VALIDATION_ENV}=true."
            ],
        )
    user, refused = _sandbox_user_or_report(checks)
    if refused is not None:
        return refused

    errors: list[str] = []
    warnings: list[str] = []
    with validation_workspace("pipeline-first") as tmp:
        workspace = Path(tmp)
        inputs_dir = workspace / "inputs"
        outputs_dir = workspace / "outputs"
        context_path = workspace / "context.json"
        pipeline_path = workspace / "pipeline.py"
        inputs_dir.mkdir()
        outputs_dir.mkdir()
        context_path.write_text(
            json.dumps(
                {
                    "pipeline": plan.get("pipeline") or {},
                    "validation": "pipeline_sample",
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        pipeline_path.write_text(pipeline_source, encoding="utf-8")
        input_manifest = inputs_dir / "input_manifest.json"
        write_sample_inputs(input_manifest, inputs_dir, input_files)

        client = None
        container = None
        try:
            client = docker.from_env()
            image = _cached_dependency_image(
                client,
                workspace=workspace,
                requirements=requirements,
                base_image=base_image,
                run_id=run_id,
                stage_callback=stage_callback,
            )
            if stage_callback is not None:
                stage_callback("sandbox_execution")
            _raise_if_sandbox_cancelled(run_id)
            runtime_dir = _prepare_sandbox_runtime(workspace)
            _hand_workspace_to(workspace, user)
            run_options = {
                "command": ["python", "/inlumen/pipeline.py"],
                "detach": True,
                "remove": False,
                "network_disabled": not network_allowed,
                **_execution_container_options(user),
                "mem_limit": _STANDARD_SANDBOX_PROFILE.memory_bytes,
                "nano_cpus": int(
                    _STANDARD_SANDBOX_PROFILE.cpu * 1_000_000_000
                ),
                "environment": {
                    **SANDBOX_HOME_ENVIRONMENT,
                    "INLUMEN_FLOW_ID": "pipeline",
                    "INLUMEN_INPUT_MANIFEST": ("/inlumen/inputs/input_manifest.json"),
                    "INLUMEN_OUTPUT_DIR": "/inlumen/outputs",
                    "INLUMEN_OUTPUT_MANIFEST": (
                        "/inlumen/outputs/output_manifest.json"
                    ),
                    "INLUMEN_CONTEXT_PATH": "/inlumen/context.json",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    **thread_limit_environment(_STANDARD_SANDBOX_PROFILE.cpu),
                },
                "volumes": {
                    str(pipeline_path): {
                        "bind": "/inlumen/pipeline.py",
                        "mode": "ro",
                    },
                    str(inputs_dir): {
                        "bind": "/inlumen/inputs",
                        "mode": "ro",
                    },
                    str(outputs_dir): {
                        "bind": "/inlumen/outputs",
                        "mode": "rw",
                    },
                    str(context_path): {
                        "bind": "/inlumen/context.json",
                        "mode": "ro",
                    },
                    str(runtime_dir): {
                        "bind": SANDBOX_RUNTIME_MOUNT,
                        "mode": "rw",
                    },
                },
                "stdout": True,
                "stderr": True,
                "labels": {SANDBOX_RUN_LABEL: run_id} if run_id else {},
            }
            container = client.containers.run(image.id, **run_options)
            _register_sandbox_container(run_id, container)
            try:
                result = container.wait(timeout=timeout_seconds)
            except ReadTimeout:
                container.kill()
                return ValidationReport(
                    status="invalid",
                    checks=checks,
                    errors=[
                        f"Whole-pipeline sample run timed out after {timeout_seconds}s."
                    ],
                )
            logs = container.logs(stdout=True, stderr=True)
            status_code = int(result.get("StatusCode", 1))
            if status_code != 0:
                return ValidationReport(
                    status="invalid",
                    checks=checks,
                    errors=[
                        (
                            f"Whole-pipeline sample run failed with exit code {status_code}: "
                            f"{log_tail(logs, 4000)}"
                        )
                    ],
                    evidence=pipeline_failure_evidence(logs, plan, outputs_dir),
                )
            if logs:
                warnings.append(
                    f"Pipeline output: {logs.decode('utf-8', errors='replace')[:1000]}"
                )
        except DockerException as exc:
            return ValidationReport(
                status="invalid",
                checks=checks,
                errors=[f"Docker pipeline validation failed: {exc}"],
            )
        finally:
            _unregister_sandbox_container(run_id, container)
            if container is not None:
                try:
                    container.remove(force=True)
                except DockerException:
                    # Cleanup is best effort after the validation result is known.
                    pass
            if client is not None:
                try:
                    client.close()
                except DockerException:
                    # Cleanup is best effort after the validation result is known.
                    pass

        for node in plan.get("nodes") or []:
            flow_id = str(node.get("flow_id") or "")
            node_dir = outputs_dir / "nodes" / flow_id
            expected = [
                ExpectedArtifact.model_validate(item)
                for item in node.get("outputs") or []
            ]
            node_errors = validate_output_manifest(
                output_manifest_path=(outputs_dir / ".runtime" / (flow_id + ".json") if plan.get("schema_version") == "inlumen.pipeline-plan@2" else node_dir / "output_manifest.json"),
                outputs_dir=node_dir,
                expected_outputs=expected,
            )
            errors.extend(f"Node {flow_id}: {error}" for error in node_errors)

    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
        warnings=warnings,
    )


def pipeline_failure_evidence(logs: bytes, plan: dict, outputs_dir: Path) -> dict[str, Any]:
    """The step a failed pipeline run stopped at and the files it had received."""
    flow_ids = [str(node.get("flow_id") or "") for node in plan.get("nodes") or []]
    failed = [
        flow_id
        for flow_id in _FAILED_NODE.findall(logs.decode("utf-8", errors="replace"))
        if flow_id in flow_ids
    ]
    if not failed:
        return {}
    return {
        "failed_node": failed[-1],
        "completed_nodes": [
            flow_id for flow_id in flow_ids
            if (outputs_dir / ".runtime" / (flow_id + ".json")).is_file()
        ],
        "received_files": describe_received_files(outputs_dir / ".inputs" / failed[-1]),
    }


def validate_pipeline_dependencies_with_docker(
    *,
    requirements: list[str],
    base_image: str,
) -> ValidationReport:
    """Validate reviewed declarations without materializing a multi-gigabyte image."""
    checks = [
        "docker_validation_enabled",
        "docker_runtime_available",
        "reviewed_model_dependency_declarations",
        "model_runtime_execution_deferred",
    ]
    if not docker_validation_enabled():
        return ValidationReport(
            status="not_run",
            checks=checks,
            warnings=[
                f"Docker dependency validation skipped; set {DOCKER_VALIDATION_ENV}=true."
            ],
        )
    errors: list[str] = []
    seen: set[str] = set()
    for raw in requirements:
        try:
            parsed = Requirement(raw)
        except InvalidRequirement as exc:
            errors.append(f"Invalid reviewed dependency {raw!r}: {exc}")
            continue
        normalized = parsed.name.lower().replace("_", "-")
        if parsed.url:
            errors.append(
                f"Reviewed dependency {parsed.name} must not use a direct URL."
            )
        if normalized in seen:
            errors.append(f"Duplicate reviewed dependency: {parsed.name}")
        seen.add(normalized)
    client = None
    try:
        client = docker.from_env()
        client.ping()
        _ensure_base_image(client, base_image)
    except DockerException as exc:
        errors.append(f"Docker runtime validation failed: {exc}")
    finally:
        if client is not None:
            try:
                client.close()
            except DockerException:
                # Cleanup is best effort after the validation result is known.
                pass
    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
        warnings=[
            (
                "External model download and inference are deferred during codegen "
                "validation. The service validated dependency declarations, model "
                "identity, source semantics, contracts, security, and compilation; "
                "package installation and real model inference remain deployment "
                "preflight/runtime validations."
            )
        ],
    )


def _cached_dependency_image(
    client,
    *,
    workspace: Path,
    requirements: list[str],
    base_image: str,
    run_id: str | None = None,
    stage_callback: Callable[[str], None] | None = None,
):
    """Return an image with ``requirements`` installed on ``base_image``.

    Without requirements this is the base image itself (pulled if missing).
    Otherwise the image is tagged with a hash of the base image and the sorted
    requirements, and built only when no image with that tag exists: a
    container runs ``pip install`` and is committed as the new image. Raises
    ``SandboxUnavailable`` when the install fails or exceeds
    ``$CODEGEN_DEPENDENCY_INSTALL_TIMEOUT_SECONDS`` (default 600).
    """
    _raise_if_sandbox_cancelled(run_id)
    if not requirements:
        return _ensure_base_image(client, base_image)

    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "base_image": base_image,
                "requirements": sorted(requirements),
                "python": "3.11",
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:24]
    image_tag = f"inlumen-codegen-validation:deps-{fingerprint}"
    try:
        return client.images.get(image_tag)
    except ImageNotFound:
        pass

    requirements_text = "\n".join(requirements)
    if requirements_text:
        requirements_text += "\n"
    if stage_callback is not None:
        stage_callback("dependency_installation")

    install_timeout = max(
        1,
        int(
            os.getenv(DEPENDENCY_INSTALL_TIMEOUT_ENV)
            or DEFAULT_DEPENDENCY_INSTALL_TIMEOUT_SECONDS
        ),
    )
    container = None
    try:
        _ensure_base_image(client, base_image)
        labels = {SANDBOX_RUN_LABEL: run_id} if run_id else {}
        container = client.containers.create(
            base_image,
            command=[
                "python",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "-r",
                "/tmp/inlumen-requirements.txt",
            ],
            labels=labels,
            mem_limit=_STANDARD_SANDBOX_PROFILE.memory_bytes,
            nano_cpus=int(
                _STANDARD_SANDBOX_PROFILE.cpu * 1_000_000_000
            ),
            pids_limit=256,
            # pip needs the network, and it writes into the image's root
            # filesystem as root: the container is committed as the new image,
            # and a commit keeps only changes to that filesystem, so the root
            # cannot be read-only. No capabilities are needed for this.
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
        )
        _register_sandbox_container(run_id, container)
        archive_buffer = io.BytesIO()
        with tarfile.open(fileobj=archive_buffer, mode="w") as archive:
            content = requirements_text.encode("utf-8")
            info = tarfile.TarInfo(name="inlumen-requirements.txt")
            info.size = len(content)
            info.mode = 0o444
            archive.addfile(info, io.BytesIO(content))
        archive_buffer.seek(0)
        if not container.put_archive("/tmp", archive_buffer.read()):
            raise SandboxUnavailable(
                "Could not copy requirements into dependency installer."
            )
        _raise_if_sandbox_cancelled(run_id)
        container.start()
        try:
            result = container.wait(timeout=install_timeout)
        except ReadTimeout as exc:
            container.kill()
            raise SandboxUnavailable(
                "Dependency installation exceeded the "
                f"{install_timeout}s wall-clock deadline."
            ) from exc
        _raise_if_sandbox_cancelled(run_id)
        status_code = int(result.get("StatusCode", 1))
        if status_code != 0:
            try:
                logs = container.logs(stdout=True, stderr=True)
            except DockerException:
                logs = b""
            raise SandboxUnavailable(
                "Dependency installation failed with exit code "
                f"{status_code}: {log_tail(logs, 4000)}"
            )
        repository, tag = image_tag.split(":", 1)
        return container.commit(repository=repository, tag=tag)
    finally:
        _unregister_sandbox_container(run_id, container)
        if container is not None:
            try:
                container.remove(force=True)
            except DockerException:
                pass


def run_docker_validation(
    *,
    flow_id: str,
    workspace: Path,
    inputs_dir: Path,
    outputs_dir: Path,
    input_manifest_path: Path,
    output_manifest_path: Path,
    context_path: Path,
    expected_outputs: list[ExpectedArtifact],
    timeout_seconds: int,
    checks: list[str],
    parameters: dict[str, object] | None = None,
    run_id: str | None = None,
    stage_callback: Callable[[str], None] | None = None,
) -> ValidationReport:
    """Run ``/app/main.py`` of a prepared workspace in Docker and check the outputs.

    The base image is ``python:3.11-slim`` unless ``node-manifest.json`` names
    another. Requirements from ``requirements.txt`` are installed into a cached
    image first. When the manifest declares the current contract id
    (``CONTRACT_ID``), the inputs are checked before the run. After the run,
    the outputs are checked with ``validate_result``, which rewrites the
    output manifest, when the manifest declares that contract id and the
    ``expected_outputs`` argument is not empty; in every other case
    ``validate_output_manifest`` checks them against ``expected_outputs``.
    ``checks`` is extended in place.
    """
    user, refused = _sandbox_user_or_report(checks)
    if refused is not None:
        return refused
    errors: list[str] = []
    warnings: list[str] = []
    base_image = "python:3.11-slim"
    manifest_path = workspace / "node-manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            manifest = {}
        runtime = manifest.get("runtime") if isinstance(manifest, dict) else None
        if isinstance(runtime, dict) and str(runtime.get("base_image") or "").strip():
            base_image = str(runtime["base_image"]).strip()
    contract = manifest.get("data_contract", {}) if manifest_path.is_file() else {}
    strict = contract.get("contract_id") == CONTRACT_ID
    work_dir = workspace / "runtime"
    work_dir.mkdir(exist_ok=True)
    if strict:
        context_path.write_text(json.dumps({"data_contract": contract, "parameters": parameters or {}}))
        try:
            for item in contract.get("inputs", []):
                validate_artifact(inputs_dir, item)
        except ArtifactContractError as exc:
            return ValidationReport(status="invalid", checks=checks, errors=[str(exc)])
    requirements_path = workspace / "requirements.txt"
    requirements = (
        [
            line.strip()
            for line in requirements_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        if requirements_path.is_file()
        else []
    )
    if "dependency_image_cache" not in checks:
        checks.append("dependency_image_cache")
    client = None
    container = None
    try:
        client = docker.from_env()
        image = _cached_dependency_image(
            client,
            workspace=workspace,
            requirements=requirements,
            base_image=base_image,
            run_id=run_id,
            stage_callback=stage_callback,
        )
        if stage_callback is not None:
            stage_callback("sandbox_execution")
        _raise_if_sandbox_cancelled(run_id)
        runtime_parameters = {
            str(key): value
            for key, value in (parameters or {}).items()
            if str(key).strip() and str(key) != "model_plan"
        }
        runtime_environment = {
            **SANDBOX_HOME_ENVIRONMENT,
            "PIPELINE_INPUT_DIR": "/inlumen/inputs",
            "PIPELINE_OUTPUT_DIR": "/inlumen/outputs",
            "INLUMEN_FLOW_ID": flow_id,
            "INLUMEN_INPUT_MANIFEST": "/inlumen/inputs/input_manifest.json",
            "INLUMEN_OUTPUT_DIR": "/inlumen/outputs",
            "INLUMEN_OUTPUT_MANIFEST": "/inlumen/runtime/outputs.json",
            "PIPELINE_WORK_DIR": "/inlumen/runtime",
            "INLUMEN_CONTEXT_PATH": "/inlumen/context.json",
            **thread_limit_environment(1),
        }
        if runtime_parameters:
            runtime_environment["PIPELINE_PARAMS_JSON"] = json.dumps(
                runtime_parameters,
                ensure_ascii=False,
                sort_keys=True,
            )
            runtime_environment["INLUMEN_PARAMS_JSON"] = json.dumps(
                runtime_parameters,
                ensure_ascii=False,
                sort_keys=True,
            )
        for key, value in sorted(runtime_parameters.items()):
            env_name = "INLUMEN_PARAM_" + re.sub(
                r"[^A-Za-z0-9]+", "_", key
            ).upper().strip("_")
            if env_name != "INLUMEN_PARAM_":
                runtime_environment[env_name] = str(value)
                runtime_environment[env_name.replace("INLUMEN_", "PIPELINE_")] = str(value)
            if (
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
                and not key.startswith(("PIPELINE_", "INLUMEN_"))
            ):
                runtime_environment[key] = str(value)
        runtime_dir = _prepare_sandbox_runtime(workspace)
        _hand_workspace_to(workspace, user)
        container = client.containers.run(
            image.id,
            command=["python", "/app/main.py"],
            # A relative path written by the step lands in its writable work
            # folder, as in a pipeline run, which changes into its work folder.
            working_dir="/inlumen/runtime",
            detach=True,
            remove=False,
            network_disabled=True,
            **_execution_container_options(user),
            mem_limit="512m",
            nano_cpus=1_000_000_000,
            environment=runtime_environment,
            volumes={
                str(workspace): {"bind": "/app", "mode": "ro"},
                str(inputs_dir): {"bind": "/inlumen/inputs", "mode": "ro"},
                str(outputs_dir): {"bind": "/inlumen/outputs", "mode": "rw"},
                str(context_path): {"bind": "/inlumen/context.json", "mode": "ro"},
                str(work_dir): {"bind": "/inlumen/runtime", "mode": "rw"},
                str(runtime_dir): {"bind": SANDBOX_RUNTIME_MOUNT, "mode": "rw"},
            },
            stdout=True,
            stderr=True,
            labels={SANDBOX_RUN_LABEL: run_id} if run_id else {},
        )
        _register_sandbox_container(run_id, container)
        try:
            result = container.wait(timeout=timeout_seconds)
        except ReadTimeout:
            container.kill()
            return ValidationReport(
                status="invalid",
                checks=checks,
                errors=[f"Container sample run timed out after {timeout_seconds}s."],
            )
        logs = container.logs(stdout=True, stderr=True)
        status_code = int(result.get("StatusCode", 1))
        if status_code != 0:
            return ValidationReport(
                status="invalid",
                checks=checks,
                errors=[
                    (
                        f"Container sample run failed with exit code {status_code}: "
                        f"{log_tail(logs, 2000)}"
                    )
                ],
            )
        if logs:
            warnings.append(
                f"Container output: {logs.decode('utf-8', errors='replace')[:1000]}"
            )
    except (DockerException, SandboxUnavailable) as exc:
        return ValidationReport(
            status="invalid",
            checks=checks,
            errors=[f"Docker validation failed: {exc}"],
        )
    finally:
        _unregister_sandbox_container(run_id, container)
        if container is not None:
            try:
                container.remove(force=True)
            except DockerException:
                # Cleanup is best effort after the validation result is known.
                pass
        if client is not None:
            try:
                client.close()
            except DockerException:
                pass

    if strict and expected_outputs:
        try:
            actual = json.loads(output_manifest_path.read_text()).get("outputs") if output_manifest_path.is_file() else None
            if isinstance(actual, list):
                actual = [dict(item) if isinstance(item, dict) else item for item in actual]
                for item in actual:
                    if isinstance(item, dict) and str(item.get("path", "")).startswith("/inlumen/outputs/"):
                        item["path"] = str(outputs_dir / Path(item["path"]).relative_to("/inlumen/outputs"))
            checked = validate_result(outputs_dir, [item.model_dump(mode="json") for item in expected_outputs], actual, producer=flow_id)
            atomic_json(output_manifest_path, {"outputs": checked})
            return ValidationReport(status="valid", checks=[*checks, "shared_artifact_boundary"], warnings=warnings)
        except (ArtifactContractError, ValueError) as exc:
            return ValidationReport(status="invalid", checks=checks, errors=[str(exc)], warnings=warnings)

    errors.extend(
        validate_output_manifest(
            output_manifest_path=output_manifest_path,
            outputs_dir=outputs_dir,
            expected_outputs=expected_outputs,
        )
    )
    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
        warnings=warnings,
    )


def validate_output_manifest(
    *,
    output_manifest_path: Path,
    outputs_dir: Path,
    expected_outputs: list[ExpectedArtifact],
) -> list[str]:
    """Check that every declared output exists and has the declared shape.

    Outputs are matched by name, then by file name. Without a manifest, the
    files found in ``outputs_dir`` are used. Returns error messages; an empty
    list means the outputs are valid.
    """
    if not output_manifest_path.exists():
        # The filesystem runtime discovers outputs after the process exits. A
        # manifest is accepted only as a compatibility path for older code.
        outputs = [
            {
                "name": path.stem,
                "filename": path.relative_to(outputs_dir).as_posix(),
                "path": str(path),
            }
            for path in sorted(outputs_dir.rglob("*"))
            if path.is_file()
        ]
        if not outputs:
            return ["Generated script did not produce files in PIPELINE_OUTPUT_DIR."]
    else:
        try:
            manifest = json.loads(output_manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            return [f"Output manifest is invalid JSON: {exc}"]
        outputs = manifest.get("outputs") or manifest.get("files") or []
        if not isinstance(outputs, list):
            return ["Output manifest must contain an outputs list."]
    by_name = {
        str(item.get("name") or Path(str(item.get("filename") or "")).stem): item
        for item in outputs
        if isinstance(item, dict)
    }
    errors: list[str] = []
    for expected in expected_outputs:
        actual = by_name.get(expected.name)
        if actual is None:
            actual = next(
                (
                    item for item in outputs
                    if isinstance(item, dict)
                    and Path(str(item.get("filename") or "")).name == expected.filename
                ),
                None,
            )
        if actual is None:
            errors.append(
                f"Missing declared output in output manifest: {expected.name}"
            )
            continue
        if actual.get("kind") and actual.get("kind") != expected.kind:
            errors.append(
                f"Output {expected.name} kind mismatch: expected {expected.kind}, "
                f"got {actual.get('kind')}"
            )
        if (
            expected.format
            and actual.get("format")
            and actual.get("format") != expected.format
        ):
            errors.append(
                f"Output {expected.name} format mismatch: expected {expected.format}, "
                f"got {actual.get('format')}"
            )
        output_path = output_path_from_manifest_item(actual, outputs_dir)
        if output_path is None or not output_path.exists():
            errors.append(f"Output file does not exist for {expected.name}.")
            continue
        errors.extend(validate_output_shape(output_path, expected))
    return errors


def output_path_from_manifest_item(item: dict, outputs_dir: Path) -> Path | None:
    """Map a manifest entry to a host path under ``outputs_dir``.

    An absolute path (a path inside the container) keeps only its file name.
    """
    raw_path = item.get("path") or item.get("filename")
    if not raw_path:
        return None
    path = Path(str(raw_path))
    if path.is_absolute():
        return outputs_dir / path.name
    return outputs_dir / path


def validate_output_shape(path: Path, expected: ExpectedArtifact) -> list[str]:
    """Check one output file against its declaration.

    Tables need a header, at least one row and the required columns; JSON must
    parse and match the declared schema subset; models and media must not be
    empty, and PNG, WAV and PDF files must start like such files. Returns error
    messages.
    """
    if expected.kind == "table" and expected.format in {"csv", "tsv"}:
        delimiter = "\t" if expected.format == "tsv" else ","
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle, delimiter=delimiter)
            rows = list(reader)
            if not reader.fieldnames:
                return [f"Table output {expected.name} has no header columns."]
            if not rows:
                return [f"Table output {expected.name} has no sample rows."]
            missing_required = [
                column
                for column in expected.required_columns
                if column not in reader.fieldnames
            ]
            if missing_required:
                return [
                    f"Table output {expected.name} is missing required columns: "
                    + ", ".join(missing_required)
                    + f". Found columns: {', '.join(reader.fieldnames)}"
                ]
    elif expected.kind == "json":
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            return [f"JSON output {expected.name} is invalid: {exc}"]
        schema_errors = validate_json_payload_shape(payload, expected)
        if schema_errors:
            return schema_errors
    elif expected.kind == "model" and path.stat().st_size == 0:
        return [f"Model output {expected.name} is empty."]
    elif expected.kind in {"image", "audio", "video", "document", "binary"}:
        if path.stat().st_size == 0:
            return [f"Binary output {expected.name} is empty."]
        header = path.read_bytes()[:16]
        if expected.format == "png" and not header.startswith(b"\x89PNG\r\n\x1a\n"):
            return [f"Image output {expected.name} is not a valid PNG file."]
        if expected.format in {"wav", "wave"}:
            try:
                with wave.open(str(path), "rb") as handle:
                    if handle.getnframes() <= 0:
                        return [f"Audio output {expected.name} has no frames."]
            except (wave.Error, EOFError):
                return [f"Audio output {expected.name} is not a valid WAV file."]
        if expected.format == "pdf" and not header.startswith(b"%PDF-"):
            return [f"Document output {expected.name} is not a valid PDF file."]
    return []


def validate_json_payload_shape(
    payload: object, expected: ExpectedArtifact
) -> list[str]:
    """Check a JSON output against a small subset of JSON Schema.

    Only ``type``, ``required``, ``properties`` (with ``enum`` and ``items``
    below them) are checked, plus fixed keys for the semantic roles
    ``model_metrics`` and ``alerts``. Returns error messages.
    """
    schema = expected.schema or {}
    errors: list[str] = []
    schema_type = schema.get("type")
    if schema_type == "object" and not isinstance(payload, dict):
        return [f"JSON output {expected.name} must be an object."]
    if schema_type == "array" and not isinstance(payload, list):
        return [f"JSON output {expected.name} must be an array."]
    if isinstance(payload, dict):
        missing = [
            str(key)
            for key in schema.get("required", [])
            if isinstance(key, str) and key not in payload
        ]
        if missing:
            errors.append(
                f"JSON output {expected.name} is missing required keys: "
                + ", ".join(missing)
            )
        properties = (
            schema.get("properties")
            if isinstance(schema.get("properties"), dict)
            else {}
        )
        for key, property_schema in properties.items():
            if key not in payload or not isinstance(property_schema, dict):
                continue
            property_errors = validate_json_property_shape(
                output_name=expected.name,
                key=str(key),
                value=payload[key],
                schema=property_schema,
            )
            errors.extend(property_errors)
        if expected.semantic_role == "model_metrics":
            if not isinstance(payload.get("metrics"), dict):
                errors.append(f"JSON output {expected.name} metrics must be an object.")
            if not str(payload.get("target_column") or "").strip():
                errors.append(f"JSON output {expected.name} target_column must be set.")
        if expected.semantic_role == "alerts" and not isinstance(
            payload.get("alerts"), list
        ):
            errors.append(f"JSON output {expected.name} alerts must be an array.")
    return errors


def validate_json_property_shape(
    *,
    output_name: str,
    key: str,
    value: object,
    schema: dict,
) -> list[str]:
    """Check one JSON value, and its children, against a property schema.

    ``key`` is the dotted path used in the messages. Returns error messages.
    """
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type and not json_type_matches(value, str(expected_type)):
        errors.append(
            f"JSON output {output_name} key {key} must be "
            f"{expected_type}, got {type(value).__name__}."
        )
    enum = schema.get("enum")
    if isinstance(enum, list) and enum and value not in enum:
        errors.append(
            f"JSON output {output_name} key {key} must be one of: "
            + ", ".join(str(item) for item in enum)
        )
    if isinstance(value, dict):
        required = {
            str(item)
            for item in schema.get("required", [])
            if isinstance(item, str)
        }
        missing = sorted(required - value.keys())
        if missing:
            errors.append(
                f"JSON output {output_name} key {key} is missing required keys: "
                + ", ".join(missing)
            )
        properties = (
            schema.get("properties")
            if isinstance(schema.get("properties"), dict)
            else {}
        )
        for child_key, child_schema in properties.items():
            if child_key not in value or not isinstance(child_schema, dict):
                continue
            errors.extend(
                validate_json_property_shape(
                    output_name=output_name,
                    key=f"{key}.{child_key}",
                    value=value[child_key],
                    schema=child_schema,
                )
            )
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        item_schema = schema["items"]
        for index, item in enumerate(value):
            errors.extend(
                validate_json_property_shape(
                    output_name=output_name,
                    key=f"{key}[{index}]",
                    value=item,
                    schema=item_schema,
                )
            )
    return errors


def json_type_matches(value: object, expected_type: str) -> bool:
    """Whether ``value`` has the JSON Schema type ``expected_type``.

    Booleans are not numbers. Unknown type names match everything.
    """
    if expected_type == "object":
        return isinstance(value, dict)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "null":
        return value is None
    return True


def output_descriptors_from_manifest(
    output_manifest_path: Path,
    outputs_dir: Path,
    expected_outputs: list[ExpectedArtifact] | None = None,
) -> list[FileDescriptor]:
    """Describe what a node published, for the node that consumes it.

    A script does not have to write an output manifest: the declared files
    are then looked up in ``outputs_dir``. A node without declared outputs,
    such as a destination, hands nothing on.
    """
    if output_manifest_path.is_file():
        manifest = json.loads(output_manifest_path.read_text(encoding="utf-8"))
        outputs = manifest.get("outputs") or manifest.get("files") or []
    else:
        outputs = [
            item.model_dump(mode="json")
            for item in expected_outputs or []
            if item.filename and (outputs_dir / item.filename).exists()
        ]
    descriptors = []
    for item in outputs:
        if not isinstance(item, dict):
            continue
        raw_path = item.get("path") or item.get("filename")
        if not raw_path:
            continue
        path = Path(str(raw_path))
        filename = item.get("filename") or path.name
        host_path = outputs_dir / filename
        columns = item.get("columns") if isinstance(item.get("columns"), list) else []
        if not columns and (
            item.get("kind") == "table" and item.get("format") in {"csv", "tsv"}
        ):
            columns = table_columns(host_path, str(item.get("format") or "csv"))
        descriptors.append(
            FileDescriptor(
                filename=filename,
                representation=item.get("representation", "file"),
                members=item.get("members") or [],
                source_node=str(item.get("source_node", "")),
                connection_id=str(item.get("connection_id", "")),
                target_port=str(item.get("target_port", "")),
                kind=item.get("kind") or "binary",
                format=item.get("format"),
                columns=columns,
                required_columns=(
                    item.get("required_columns")
                    if isinstance(item.get("required_columns"), list)
                    else []
                ),
                schema=item.get("schema")
                if isinstance(item.get("schema"), dict)
                else {},
                semantic_role=str(item.get("semantic_role") or ""),
                sample=FileSample(text=str(host_path)),
            )
        )
    return descriptors


def table_columns(path: Path, file_format: str) -> list[str]:
    """The header row of a CSV or TSV file; empty when the file is missing."""
    if not path.exists():
        return []
    delimiter = "\t" if file_format == "tsv" else ","
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            return [str(column) for column in next(reader, [])]
    except OSError:
        return []


def safe_image_tag_fragment(value: str) -> str:
    """Turn ``value`` into text usable in a Docker image tag ("node" when empty).

    Characters other than letters, digits, ``_``, ``.`` and ``-`` become ``-``.
    """
    text = "".join(char if char.isalnum() or char in "_.-" else "-" for char in value)
    return text.strip(".-") or "node"
