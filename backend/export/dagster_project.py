"""Dagster project files of a deployment bundle.

This module writes the Dagster project of a bundle
(`build_dagster_project_files`): one definition per node, the project
metadata, the Dockerfile, the compose files and the README. It also holds
the checks on root input files, which the bundle assembly runs as well.
"""

import json
from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Sequence

from storage.artifact_content import decode_artifact_content, verify_artifact_integrity
from inlumen.contracts.artifact_contract import ArtifactBinding
from inlumen.contracts.connector_catalog import connector_definition
from export.filesystem_runtime import filesystem_shell_component_source
from auth.node_secrets import runtime_secret_name
from export.artifact_templates import (
    ATTACHED_RUNTIME_GENERATOR,
    DAGSTER_LIBRARY_PINNED_VERSION,
    DAGSTER_PINNED_VERSION,
    MANAGED_ADAPTER_GENERATOR,
    UV_PINNED_VERSION,
    _dagster_definitions_source,
    _dagster_instance_yaml_content,
    _dagster_run_source,
    _dagster_workspace_content,
    _model_prefetch_source,
)
from export.bundle_common import (
    DeploymentArtifactValidationError,
    _clean_string,
    _deployment_file_content,
    _deployment_files_for_step,
    _json_object,
    _payload_input_files,
    _runtime_artifact_for_step,
    _sanitize_fragment,
    dump_yaml,
)
from export.pipeline_steps import (
    _bundle_node_dir,
    _dagster_asset_names,
    _declared_bindings,
    _dependency_lookup,
    _required_output_ports,
    _resolved_artifact_bindings,
    _runtime_artifact_contract,
    _runtime_secret_parameters,
    _safe_docker_source,
    _step_runtime_parameters,
    _topological_order,
    _validate_flat_task_output_contract,
    extract_pipeline_edges,
    extract_pipeline_steps,
    select_runtime_steps,
)
from export.dockerfile_artifacts import (
    _dockerfiles_from_payload,
    _runtime_entrypoint_filename,
    _runtime_environment_for_step,
    validate_dockerfile_artifacts,
)
from export.step_requirements import (
    _model_requirements_for_dagster,
    _package_dependencies,
    _pipeline_constraints,
    _system_requirements_for_dagster,
)


def _dagster_file(
    path: str,
    content: str,
    role: str = "dagster",
    *,
    content_type: str = "text/plain;charset=utf-8",
    content_encoding: str = "",
    size_bytes: Any = None,
    sha256: str = "",
) -> dict:
    file_payload = {
        "path": path,
        "filename": PurePosixPath(path).name,
        "flow_id": "",
        "content": content,
        "content_type": content_type,
        "role": role,
    }
    if content_encoding:
        file_payload["content_encoding"] = content_encoding
    if size_bytes is not None:
        file_payload["size_bytes"] = size_bytes
    if sha256:
        file_payload["sha256"] = sha256
    return file_payload


def _dagster_yaml(data: dict) -> str:
    return dump_yaml(data)


def _dagster_shell_command_component_source() -> str:
    # The exported component is intentionally engine-adjacent only: it stages
    # files, starts Python, and inventories produced artifacts.  Task code sees
    # only PIPELINE_INPUT_DIR and PIPELINE_OUTPUT_DIR.
    return filesystem_shell_component_source()


def _dagster_readme(
    *,
    asset_names: Sequence[str],
    has_sample_inputs: bool,
    bundle_layout: bool = False,
    has_model_requirements: bool = False,
) -> str:
    input_dir = "inputs" if bundle_layout else "storage/inputs"
    sample_note = (
        f"Run input files were copied into `{input_dir}/`."
        if has_sample_inputs
        else f"No run input files were detected; add files to `{input_dir}/` before materializing root assets."
    )
    run_commands = (
        "```bash\n"
        "docker compose up --build\n"
        "```\n\n"
        "From the exported bundle root, the compose file builds the generated Dagster image, "
        "starts the Dagster webserver, daemon, and isolated code service with PostgreSQL-backed storage, exposes "
        "the UI on port `3000`, and writes materialized task outputs to `outputs/`."
        if bundle_layout
        else "```bash\n"
        "uv run dagster dev -m inlumen_dagster_project.definitions\n"
        "```"
    )
    model_note = (
        "\n\nBefore Dagster starts, the generated `model-prefetch` service acquires "
        "each reviewed model revision into the persistent `inlumen_model_store` "
        "volume, computes a SHA-256 tree manifest, and exits successfully. The "
        "Dagster code service mounts that store read-only and runs model adapters "
        "with external model access disabled. Set `HF_TOKEN` in the launching "
        "environment for authenticated acquisition."
        if has_model_requirements
        else ""
    )
    return f"""# InLumen Dagster Deployment

This project was generated deterministically from persisted InLumen runtime artifacts.

## Assets

{chr(10).join(f"- `{name}`" for name in asset_names)}

## Run Locally

{run_commands}

The reusable component in `src/inlumen_dagster_project/components/shell_command.py` launches each node script as a local subprocess, forwards its logs to Dagster, and creates a standard workspace for every Task:

- `PIPELINE_INPUT_DIR`
- `PIPELINE_OUTPUT_DIR`

Task code reads upstream files directly from the input directory and writes
downstream artifacts directly to the output directory. Port names never create
implicit subdirectories in either public directory. Artifact-owned relative
paths are preserved, and conflicting upstream paths fail before the Task runs.
Dagster inventories and routes files internally; Task code does not read or
write an output manifest.

{sample_note}
{model_note}
"""


def _dagster_project_dependencies(install_requires: Sequence[str]) -> List[str]:
    dependencies = [
        f"dagster=={DAGSTER_PINNED_VERSION}",
        f"dagster-webserver=={DAGSTER_PINNED_VERSION}",
        f"dagster-postgres=={DAGSTER_LIBRARY_PINNED_VERSION}",
        *install_requires,
    ]
    unique_dependencies = []
    seen = set()
    for dependency in dependencies:
        cleaned = dependency.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        unique_dependencies.append(cleaned)
    return unique_dependencies


def _dagster_project_metadata_content(install_requires: Sequence[str]) -> str:
    unique_dependencies = _dagster_project_dependencies(install_requires)
    dependency_lines = ",\n".join(
        f'  "{dependency}"'
        for dependency in unique_dependencies
    )
    return f"""[project]
name = "inlumen-dagster-project"
version = "0.1.0"
description = "Dagster project generated from InLumen deployment artifacts."
requires-python = ">=3.11"
dependencies = [
{dependency_lines}
]

[tool.dagster]
module_name = "inlumen_dagster_project.definitions"
registry_modules = ["inlumen_dagster_project.components"]

[tool.dg]
directory_type = "project"

[tool.dg.project]
root_module = "inlumen_dagster_project"
defs_module = "inlumen_dagster_project.defs"
"""


def _dagster_requirements_content(install_requires: Sequence[str]) -> str:
    return "\n".join(_dagster_project_dependencies(install_requires)) + "\n"


def _dagster_dockerfile_content(
    *,
    bundle_layout: bool = False,
    system_packages: Sequence[str] = (),
) -> str:
    system_install = ""
    if system_packages:
        package_lines = " \\\n    ".join(system_packages)
        system_install = (
            "RUN apt-get update && apt-get install -y --no-install-recommends \\\n    "
            + package_lines
            + " \\\n    && rm -rf /var/lib/apt/lists/*\n"
        )
    if bundle_layout:
        return f"""# syntax=docker/dockerfile:1.7
FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:{UV_PINNED_VERSION} /uv /uvx /bin/
ENV PYTHONUNBUFFERED=1
{system_install}\
ARG INLUMEN_ACCELERATOR=cpu
ARG INLUMEN_PYTORCH_CPU_INDEX_URL=https://download.pytorch.org/whl/cpu
WORKDIR /workspace
COPY dagster/requirements.txt /tmp/inlumen-requirements.txt
COPY dagster/constraints.txt /tmp/inlumen-constraints.txt
RUN --mount=type=cache,target=/root/.cache/uv \\
    if [ "$INLUMEN_ACCELERATOR" = "cpu" ] && grep -Eiq '^torch([<>=!~].*)?$' /tmp/inlumen-requirements.txt; then \\
         TORCH_REQUIREMENT="$(grep -Ei '^torch([<>=!~].*)?$' /tmp/inlumen-requirements.txt | head -n 1)" \\
         && uv pip install --system --index-url "$INLUMEN_PYTORCH_CPU_INDEX_URL" "$TORCH_REQUIREMENT"; \\
       fi \\
    && uv pip install --system -r /tmp/inlumen-requirements.txt -c /tmp/inlumen-constraints.txt
COPY dagster /workspace/dagster
COPY inputs /workspace/inputs
COPY nodes /workspace/nodes
RUN mkdir -p /workspace/outputs /workspace/dagster/.dagster_home
WORKDIR /workspace/dagster
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --system --no-deps -e .
EXPOSE 3000
CMD ["dagster", "dev", "-m", "inlumen_dagster_project.definitions", "-h", "0.0.0.0", "-p", "3000"]
"""
    return f"""# syntax=docker/dockerfile:1.7
FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:{UV_PINNED_VERSION} /uv /uvx /bin/
ENV PYTHONUNBUFFERED=1
{system_install}\
ARG INLUMEN_ACCELERATOR=cpu
ARG INLUMEN_PYTORCH_CPU_INDEX_URL=https://download.pytorch.org/whl/cpu
WORKDIR /app
COPY requirements.txt /tmp/inlumen-requirements.txt
COPY constraints.txt /tmp/inlumen-constraints.txt
RUN --mount=type=cache,target=/root/.cache/uv \\
    if [ "$INLUMEN_ACCELERATOR" = "cpu" ] && grep -Eiq '^torch([<>=!~].*)?$' /tmp/inlumen-requirements.txt; then \\
         TORCH_REQUIREMENT="$(grep -Ei '^torch([<>=!~].*)?$' /tmp/inlumen-requirements.txt | head -n 1)" \\
         && uv pip install --system --index-url "$INLUMEN_PYTORCH_CPU_INDEX_URL" "$TORCH_REQUIREMENT"; \\
       fi \\
    && uv pip install --system -r /tmp/inlumen-requirements.txt -c /tmp/inlumen-constraints.txt
COPY . /app
RUN mkdir -p /app/.dagster_home
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --system --no-deps -e .
EXPOSE 3000
CMD ["dagster", "dev", "-m", "inlumen_dagster_project.definitions", "-h", "0.0.0.0", "-p", "3000"]
"""


def _dagster_compose_content(
    *,
    build_context: str,
    dockerfile: str,
    output_mount: str,
    input_mount: str,
    dagster_home: str,
    workspace_path: str,
    model_prefetch_script: str,
    model_requirements_path: str,
    has_model_requirements: bool,
) -> str:
    input_volume_line = f"  - {input_mount}\n" if input_mount else ""
    model_volume_line = (
        "  - inlumen_model_store:/models:ro\n"
        if has_model_requirements
        else ""
    )
    model_prefetch_service = ""
    model_prefetch_dependency = ""
    model_volume_declaration = ""
    model_download_network = ""
    if has_model_requirements:
        model_prefetch_dependency = """      model-prefetch:
        condition: service_completed_successfully
"""
        model_prefetch_service = f"""
  model-prefetch:
    build: *dagster-build
    command:
      - python
      - {model_prefetch_script}
    init: true
    restart: "no"
    environment:
      HF_HOME: /models/huggingface
      HF_HUB_CACHE: /models/huggingface
      HF_TOKEN: "${{HF_TOKEN:-}}"
      HF_HUB_ETAG_TIMEOUT: "${{HF_HUB_ETAG_TIMEOUT:-30}}"
      HF_HUB_DOWNLOAD_TIMEOUT: "${{HF_HUB_DOWNLOAD_TIMEOUT:-600}}"
      HF_HUB_DISABLE_XET: "${{HF_HUB_DISABLE_XET:-0}}"
      INLUMEN_ACCELERATOR: "${{INLUMEN_ACCELERATOR:-cpu}}"
      INLUMEN_ASR_DEVICE: "${{INLUMEN_ASR_DEVICE:-auto}}"
      INLUMEN_ASR_PROFILE: "${{INLUMEN_ASR_PROFILE:-auto}}"
      INLUMEN_MODEL_ROOT: /models
      INLUMEN_MODEL_REQUIREMENTS: {model_requirements_path}
      INLUMEN_MODEL_VERIFY_ON_START: "${{INLUMEN_MODEL_VERIFY_ON_START:-manifest}}"
      PYTHONUNBUFFERED: "1"
    volumes:
      - inlumen_model_store:/models
    networks:
      - model-download
"""
        model_volume_declaration = """  inlumen_model_store:
    name: "${INLUMEN_MODEL_STORE_VOLUME:-inlumen_model_store}"
"""
        model_download_network = """  model-download:
"""
    return f"""x-dagster-build: &dagster-build
  context: {build_context}
  dockerfile: {dockerfile}
  args:
    INLUMEN_ACCELERATOR: "${{INLUMEN_ACCELERATOR:-cpu}}"
    INLUMEN_PYTORCH_CPU_INDEX_URL: "${{INLUMEN_PYTORCH_CPU_INDEX_URL:-https://download.pytorch.org/whl/cpu}}"

x-dagster-environment: &dagster-environment
  DAGSTER_HOME: {dagster_home}
  DAGSTER_POSTGRES_HOST: dagster-postgres
  DAGSTER_POSTGRES_USER: "${{DAGSTER_POSTGRES_USER:-dagster}}"
  DAGSTER_POSTGRES_PASSWORD: "${{DAGSTER_POSTGRES_PASSWORD:-dagster}}"
  DAGSTER_POSTGRES_DB: "${{DAGSTER_POSTGRES_DB:-dagster}}"
  # Arbitrary user Tasks may acquire their own model or call external services.
  # Reviewed adapters still load their prefetched snapshots directly from
  # INLUMEN_MODEL_ROOT, but do not impose an offline-only policy on user code.
  HF_HUB_OFFLINE: "${{HF_HUB_OFFLINE:-0}}"
  HF_HOME: /runtime/huggingface
  HF_HUB_CACHE: /runtime/huggingface/hub
  HF_HUB_DISABLE_XET: "${{HF_HUB_DISABLE_XET:-0}}"
  TRANSFORMERS_OFFLINE: "${{TRANSFORMERS_OFFLINE:-0}}"
  INLUMEN_ACCELERATOR: "${{INLUMEN_ACCELERATOR:-cpu}}"
  INLUMEN_MODEL_ROOT: /models
  INLUMEN_ASR_DEVICE: "${{INLUMEN_ASR_DEVICE:-auto}}"
  INLUMEN_ASR_PROFILE: "${{INLUMEN_ASR_PROFILE:-auto}}"
  INLUMEN_ASR_CPU_THREADS: "${{INLUMEN_ASR_CPU_THREADS:-2}}"
  INLUMEN_ASR_NUM_WORKERS: "${{INLUMEN_ASR_NUM_WORKERS:-1}}"
  PYTHONUNBUFFERED: "1"

x-dagster-volumes: &dagster-volumes
  - dagster_runtime_cache:/runtime
  - {output_mount}
{input_volume_line}\
{model_volume_line}\
  - dagster_compute_logs:{dagster_home}/storage

services:
  dagster-postgres:
    image: postgres:16-alpine
    restart: unless-stopped
    environment:
      POSTGRES_USER: "${{DAGSTER_POSTGRES_USER:-dagster}}"
      POSTGRES_PASSWORD: "${{DAGSTER_POSTGRES_PASSWORD:-dagster}}"
      POSTGRES_DB: "${{DAGSTER_POSTGRES_DB:-dagster}}"
    volumes:
      - dagster_postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${{POSTGRES_USER}} -d $${{POSTGRES_DB}}"]
      interval: 5s
      timeout: 5s
      retries: 12
    networks:
      - orchestration
{model_prefetch_service}

  dagster-code:
    build: *dagster-build
    env_file:
      - path: .env
        required: false
    command:
      - dagster
      - api
      - grpc
      - -m
      - inlumen_dagster_project.definitions
      - -h
      - 0.0.0.0
      - -p
      - "4000"
    init: true
    restart: unless-stopped
    stop_grace_period: 30s
    depends_on:
      dagster-postgres:
        condition: service_healthy
{model_prefetch_dependency}\
    volumes: *dagster-volumes
    environment: *dagster-environment
    networks:
      - orchestration
      - runtime-egress
    healthcheck:
      test: ["CMD", "python", "-c", "import socket; socket.create_connection(('127.0.0.1', 4000), timeout=3).close()"]
      interval: 10s
      timeout: 5s
      retries: 18
      start_period: 30s

  dagster-webserver:
    build: *dagster-build
    command:
      - dagster-webserver
      - -w
      - {workspace_path}
      - -h
      - 0.0.0.0
      - -p
      - "3000"
    init: true
    restart: unless-stopped
    stop_grace_period: 30s
    depends_on:
      dagster-postgres:
        condition: service_healthy
      dagster-code:
        condition: service_healthy
    ports:
      - "3000:3000"
    volumes: *dagster-volumes
    environment: *dagster-environment
    networks:
      - orchestration
      - ui
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:3000', timeout=3)"]
      interval: 10s
      timeout: 5s
      retries: 12
      start_period: 30s

  dagster-daemon:
    build: *dagster-build
    command:
      - dagster-daemon
      - run
      - -w
      - {workspace_path}
    init: true
    restart: unless-stopped
    stop_grace_period: 30s
    depends_on:
      dagster-postgres:
        condition: service_healthy
      dagster-code:
        condition: service_healthy
    volumes: *dagster-volumes
    environment: *dagster-environment
    networks:
      - orchestration

volumes:
  dagster_postgres_data:
  dagster_compute_logs:
  dagster_runtime_cache:
{model_volume_declaration}\

networks:
  orchestration:
    internal: true
  ui:
  runtime-egress:
{model_download_network}\
"""


def _dagster_docker_compose_content(
    *,
    bundle_layout: bool = False,
    has_model_requirements: bool = False,
) -> str:
    if bundle_layout:
        return _dagster_compose_content(
            build_context="..",
            dockerfile="dagster/Dockerfile",
            output_mount="../outputs:/workspace/outputs",
            input_mount="../inputs:/workspace/inputs:ro",
            dagster_home="/workspace/dagster/.dagster_home",
            workspace_path="/workspace/dagster/workspace.yaml",
            model_prefetch_script="/workspace/dagster/model_prefetch.py",
            model_requirements_path="/workspace/dagster/model-requirements.json",
            has_model_requirements=has_model_requirements,
        )
    return _dagster_compose_content(
        build_context=".",
        dockerfile="Dockerfile",
        output_mount="./storage:/app/storage",
        input_mount="",
        dagster_home="/app/.dagster_home",
        workspace_path="/app/workspace.yaml",
        model_prefetch_script="/app/model_prefetch.py",
        model_requirements_path="/app/model-requirements.json",
        has_model_requirements=has_model_requirements,
    )


def _bundle_root_docker_compose_content(
    *,
    has_model_requirements: bool = False,
) -> str:
    return _dagster_compose_content(
        build_context=".",
        dockerfile="dagster/Dockerfile",
        output_mount="./outputs:/workspace/outputs",
        input_mount="./inputs:/workspace/inputs:ro",
        dagster_home="/workspace/dagster/.dagster_home",
        workspace_path="/workspace/dagster/workspace.yaml",
        model_prefetch_script="/workspace/dagster/model_prefetch.py",
        model_requirements_path="/workspace/dagster/model-requirements.json",
        has_model_requirements=has_model_requirements,
    )


def _root_input_files_for_dagster(
    steps: Sequence[dict],
    dependencies: Dict[str, List[str]],
    dockerfiles_payload: Any,
) -> List[dict]:
    if isinstance(dockerfiles_payload, dict) and "input_files" in dockerfiles_payload:
        return _payload_input_files(dockerfiles_payload)

    # Backward-compatible fallback for bundles generated before input_files
    # became a first-class payload separate from runtime artifacts.
    runtime_filenames = {
        "main.py",
        "requirements.txt",
        "node-manifest.json",
        "validation-report.json",
    }
    input_files: List[dict] = []
    for step in steps:
        flow_id = step["flow_id"]
        if dependencies.get(flow_id):
            continue
        step_files = _deployment_files_for_step(dockerfiles_payload, flow_id)
        node_manifest = _json_object(
            next(
                (
                    str(file_entry.get("content") or "")
                    for file_entry in step_files
                    if _clean_string(file_entry.get("filename"))
                    == "node-manifest.json"
                ),
                "",
            )
        )
        data_contract = (
            node_manifest.get("data_contract")
            if isinstance(node_manifest.get("data_contract"), dict)
            else {}
        )
        contract_inputs = (
            data_contract.get("inputs")
            if isinstance(data_contract.get("inputs"), list)
            else []
        )
        descriptors = {}
        for descriptor in contract_inputs:
            if not isinstance(descriptor, dict):
                continue
            descriptor_filename = _clean_string(
                descriptor.get("filename") or descriptor.get("name")
            )
            if descriptor_filename:
                descriptors[descriptor_filename] = descriptor

        for file_entry in step_files:
            filename = _clean_string(file_entry.get("filename"))
            if not filename:
                continue
            if filename in runtime_filenames or filename.startswith("Dockerfile."):
                continue
            descriptor = descriptors.get(filename, {})
            enriched = dict(file_entry)
            for field in (
                "kind",
                "format",
                "columns",
                "required_columns",
                "schema",
                "semantic_role",
                "description",
            ):
                if descriptor.get(field) not in (None, "", [], {}):
                    enriched[field] = descriptor[field]
            input_files.append(enriched)
    return input_files


def _required_root_input_errors(
    steps: Sequence[dict],
    dependencies: Dict[str, List[str]],
    dockerfiles_payload: Any,
    input_files: Sequence[dict],
) -> List[str]:
    available = {
        (
            _clean_string(item.get("flow_id")),
            _clean_string(item.get("filename")),
        )
        for item in input_files
        if _clean_string(item.get("filename"))
    }
    errors: List[str] = []
    root_ids = [step["flow_id"] for step in steps if not dependencies.get(step["flow_id"])]
    for step in steps:
        flow_id = _clean_string(step.get("flow_id"))
        if dependencies.get(flow_id):
            continue
        step_files = _deployment_files_for_step(dockerfiles_payload, flow_id)
        node_manifest = _json_object(
            next(
                (
                    str(file_entry.get("content") or "")
                    for file_entry in step_files
                    if _clean_string(file_entry.get("filename"))
                    == "node-manifest.json"
                ),
                "",
            )
        )
        adapter = node_manifest.get("adapter")
        adapter = adapter if isinstance(adapter, dict) else {}
        runtime = _runtime_artifact_for_step(dockerfiles_payload, flow_id)
        managed_source = (
            step.get("type") == "source"
            and runtime.get("generator") != ATTACHED_RUNTIME_GENERATOR
            and (
                runtime.get("generator") == MANAGED_ADAPTER_GENERATOR
                or adapter.get("kind") == "source"
            )
        )
        connector = connector_definition("source", step.get("template")) or {}
        if managed_source and connector.get("requires_attached_files"):
            owned_inputs = [
                item for item in input_files
                if _clean_string(item.get("filename"))
                and PurePosixPath(item["filename"]).name not in {
                    ".gitkeep", "input_manifest.json", "output_manifest.json"
                }
                and _root_input_owner(item, root_ids) == flow_id
            ]
            if not owned_inputs:
                errors.append(
                    f"Source {step.get('label') or flow_id!r} (node {flow_id}) has no input files. "
                    "Attach data files to this Source before running. Upload code ZIP "
                    "provides Task code; Source data must be attached separately."
                )
        contract = (
            node_manifest.get("data_contract")
            if isinstance(node_manifest.get("data_contract"), dict)
            else {}
        )
        for descriptor in contract.get("inputs") or []:
            if not isinstance(descriptor, dict):
                continue
            filename = _clean_string(
                descriptor.get("filename") or descriptor.get("name")
            )
            if filename and (flow_id, filename) not in available:
                errors.append(
                    f"Root node {flow_id} requires input {filename}, but it was "
                    "not packaged from InLumen storage."
                )
    return errors


def _validate_explicit_input_integrity(
    dockerfiles_payload: Any,
    input_files: Sequence[dict],
) -> None:
    if not (
        isinstance(dockerfiles_payload, dict)
        and "input_files" in dockerfiles_payload
    ):
        return

    errors: List[str] = []
    for file_entry in input_files:
        filename = _clean_string(file_entry.get("filename")) or "<unnamed>"
        if file_entry.get("size_bytes") is None:
            errors.append(f"Input {filename} is missing size_bytes.")
        if not _clean_string(file_entry.get("sha256")):
            errors.append(f"Input {filename} is missing sha256.")
        try:
            content = decode_artifact_content(file_entry)
            verify_artifact_integrity(file_entry, content)
        except Exception as exc:
            errors.append(f"Input {filename} failed integrity validation: {exc}")
    if errors:
        raise DeploymentArtifactValidationError(
            "Deployment input guardrail validation failed",
            errors,
        )


def _root_input_owner(
    file_entry: dict,
    root_step_ids: Sequence[str],
) -> str:
    owner = _clean_string(file_entry.get("flow_id"))
    if owner in root_step_ids:
        return owner
    if len(root_step_ids) == 1:
        return root_step_ids[0]
    filename = _clean_string(file_entry.get("filename")) or "<unnamed>"
    raise DeploymentArtifactValidationError(
        "Deployment input ownership validation failed",
        [
            f"Input {filename} must identify one root Source with flow_id; "
            f"available roots are {', '.join(root_step_ids)}."
        ],
    )


def build_dagster_project_files(
    pipeline_graph: Optional[dict],
    dockerfiles_payload: Any,
    files: Any = None,
    *,
    project_dir: str = "dagster_project",
    bundle_layout: bool = False,
) -> List[dict]:
    all_steps = extract_pipeline_steps(pipeline_graph, files)
    if not all_steps:
        raise ValueError("No pipeline steps were found for Dagster project generation.")

    edges = extract_pipeline_edges(pipeline_graph)
    steps = select_runtime_steps(all_steps)
    _validate_flat_task_output_contract(steps)
    step_ids = [step["flow_id"] for step in steps]
    dockerfiles = _dockerfiles_from_payload(dockerfiles_payload)
    if not dockerfiles:
        raise ValueError("Dockerfile metadata is required for Dagster project generation.")
    validate_dockerfile_artifacts(dockerfiles, step_ids, steps)

    explicit_edges = [
        edge for edge in edges if edge.get("source") in step_ids and edge.get("target") in step_ids
    ]
    if not explicit_edges:
        explicit_edges = [
            {"source": step_ids[idx], "target": step_ids[idx + 1]}
            for idx in range(len(step_ids) - 1)
        ]

    ordered_ids = _topological_order(step_ids, explicit_edges)
    dependencies = _dependency_lookup(step_ids, explicit_edges)

    steps_by_id = {step["flow_id"]: step for step in steps}
    bindings = _resolved_artifact_bindings(steps_by_id, explicit_edges)
    bindings_by_target: Dict[str, list[ArtifactBinding]] = defaultdict(list)
    for binding in bindings:
        bindings_by_target[binding.target_node].append(binding)
    asset_names = _dagster_asset_names([steps_by_id[step_id] for step_id in ordered_ids])
    model_requirements = _model_requirements_for_dagster(
        [steps_by_id[step_id] for step_id in ordered_ids],
        dockerfiles_payload,
    )
    has_model_requirements = bool(model_requirements["models"])
    system_requirements = _system_requirements_for_dagster(
        [steps_by_id[step_id] for step_id in ordered_ids],
        dockerfiles_payload,
    )
    output_files: List[dict] = []
    aggregate_requirements: List[str] = ["jsonschema>=4.23,<5"]
    project_dir = _sanitize_fragment(project_dir, "dagster_project")

    root_input_files = _root_input_files_for_dagster(steps, dependencies, dockerfiles_payload)
    input_errors = _required_root_input_errors(
        steps,
        dependencies,
        dockerfiles_payload,
        root_input_files,
    )
    if input_errors:
        raise DeploymentArtifactValidationError(
            "Dagster deployment input validation failed",
            input_errors,
        )
    _validate_explicit_input_integrity(dockerfiles_payload, root_input_files)
    if not bundle_layout:
        root_step_ids = [
            step_id for step_id in ordered_ids if not dependencies.get(step_id)
        ]
        for file_entry in root_input_files:
            owner = _root_input_owner(file_entry, root_step_ids)
            filename = _safe_docker_source(_clean_string(file_entry.get("filename")))
            output_files.append(
                _dagster_file(
                    f"{project_dir}/storage/inputs/{asset_names[owner]}/{filename}",
                    str(file_entry.get("content") or ""),
                    "dagster-input",
                    content_type=str(
                        file_entry.get("content_type")
                        or "application/octet-stream"
                    ),
                    content_encoding=_clean_string(
                        file_entry.get("content_encoding")
                    ),
                    size_bytes=file_entry.get("size_bytes"),
                    sha256=_clean_string(file_entry.get("sha256")),
                )
            )
    for step_id in ordered_ids:
        step = steps_by_id[step_id]
        asset_name = asset_names[step_id]
        node_dir = _bundle_node_dir(step)
        entrypoint_filename = _runtime_entrypoint_filename(
            dockerfiles_payload,
            step_id,
        )
        script_content = _deployment_file_content(
            dockerfiles_payload,
            step_id,
            entrypoint_filename,
        )
        if not script_content:
            raise DeploymentArtifactValidationError(
                "Dagster deployment guardrail validation failed",
                [
                    f"Node {step_id} is missing {entrypoint_filename} in persisted "
                    "runtime artifacts."
                ],
            )

        aggregate_requirements.extend(
            _package_dependencies(dockerfiles_payload, step_id)
        )

        node_artifact_root = f"{project_dir}/src/inlumen_dagster_project/artifacts/nodes/{_sanitize_fragment(step_id, 'step')}"
        script_root = f"{project_dir}/src/inlumen_dagster_project/scripts/{asset_name}"
        defs_root = f"{project_dir}/src/inlumen_dagster_project/defs/{asset_name}"
        if not bundle_layout:
            output_files.append(
                _dagster_file(
                    f"{script_root}/{entrypoint_filename}",
                    script_content,
                    "dagster-script",
                )
            )
            # Function-style uploads are library modules.  Mirror their Python
            # files next to the launcher so sibling imports work in the
            # non-bundle Dagster project too.
            for file_entry in _deployment_files_for_step(
                dockerfiles_payload,
                step_id,
            ):
                filename = _clean_string(file_entry.get("filename"))
                if (
                    not filename.endswith(".py")
                    or filename == entrypoint_filename
                ):
                    continue
                output_files.append(
                    _dagster_file(
                        f"{script_root}/{_safe_docker_source(filename)}",
                        str(file_entry.get("content") or ""),
                        "dagster-script",
                        content_type=str(
                            file_entry.get("content_type")
                            or "text/x-python;charset=utf-8"
                        ),
                        content_encoding=_clean_string(
                            file_entry.get("content_encoding")
                        ),
                        size_bytes=file_entry.get("size_bytes"),
                        sha256=_clean_string(file_entry.get("sha256")),
                    )
                )

            for file_entry in _deployment_files_for_step(dockerfiles_payload, step_id):
                filename = _clean_string(file_entry.get("filename"))
                if not filename:
                    continue
                output_files.append(
                    _dagster_file(
                        f"{node_artifact_root}/{_safe_docker_source(filename)}",
                        str(file_entry.get("content") or ""),
                        "dagster-node-artifact",
                        content_type=str(
                            file_entry.get("content_type")
                            or "application/octet-stream"
                        ),
                        content_encoding=_clean_string(
                            file_entry.get("content_encoding")
                        ),
                        size_bytes=file_entry.get("size_bytes"),
                        sha256=_clean_string(file_entry.get("sha256")),
                    )
                )

        parents = dependencies.get(step_id) or []
        incoming_bindings = bindings_by_target.get(step_id) or []
        input_bindings = [
            {
                "source_dir": (
                    f"../outputs/{_bundle_node_dir(steps_by_id[binding.source_node])}"
                    if bundle_layout
                    else f"storage/{asset_names[binding.source_node]}"
                ),
                "source_port": binding.source_port,
                "target_port": binding.target_port,
                "run_scoped": True,
                "required": True,
            }
            for binding in incoming_bindings
        ]
        if not input_bindings:
            input_bindings = [
                {
                    "source_dir": (
                        f"../inputs/{node_dir}"
                        if bundle_layout
                        else f"storage/inputs/{asset_name}"
                    ),
                    "source_port": "",
                    "target_port": "",
                    "run_scoped": False,
                    "required": False,
                }
            ]
        output_ports = [
            _clean_string(port.get("id"))
            for port in ((step.get("ports") or {}).get("outputs") or [])
            if _clean_string(port.get("id"))
        ]
        input_dir = (
            f"../workspaces/{node_dir}/input"
            if bundle_layout
            else f"storage/{asset_name}/input"
        )
        output_dir = (
            f"../outputs/{node_dir}"
            if bundle_layout
            else f"storage/{asset_name}"
        )
        script_path = (
            f"../nodes/{node_dir}/{entrypoint_filename}"
            if bundle_layout
            else f"src/inlumen_dagster_project/scripts/{asset_name}/{entrypoint_filename}"
        )
        secret_parameter_names = _runtime_secret_parameters(step, dockerfiles_payload)
        runtime_environment = _runtime_environment_for_step(
            dockerfiles_payload,
            step_id,
        )
        defs_yaml = _dagster_yaml(
            {
                "type": "inlumen_dagster_project.components.shell_command.ShellCommand",
                "attributes": {
                    "asset_key": asset_name,
                    "data_contract": _runtime_artifact_contract(step, dockerfiles_payload),
                    "artifact_bindings": _declared_bindings(step, incoming_bindings, steps_by_id, dockerfiles_payload,
                        lambda binding: f"../outputs/{_bundle_node_dir(steps_by_id[binding.source_node])}" if bundle_layout else f"storage/{asset_names[binding.source_node]}"),
                    "script_path": script_path,
                    "upstream_assets": [asset_names[parent] for parent in parents],
                    "input_bindings": input_bindings,
                    "input_dir": input_dir,
                    "output_dir": output_dir,
                    "output_ports": output_ports,
                    "required_output_ports": _required_output_ports(step, bindings),
                    "arguments": [],
                    "parameters": {
                        str(key): value
                        for key, value in _step_runtime_parameters(step).items()
                    },
                    "secret_environment": {
                        key: runtime_secret_name(step_id, key)
                        for key in secret_parameter_names
                    },
                    "runtime_environment": runtime_environment,
                },
            }
        )
        output_files.append(_dagster_file(f"{defs_root}/defs.yaml", defs_yaml, "dagster-defs"))

    asset_name_list = [asset_names[step_id] for step_id in ordered_ids]
    output_files.extend(
        [
            _dagster_file(
                f"{project_dir}/pyproject.toml",
                _dagster_project_metadata_content(aggregate_requirements),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/constraints.txt",
                _pipeline_constraints(dockerfiles_payload, steps),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/requirements.txt",
                _dagster_requirements_content(aggregate_requirements),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/Dockerfile",
                _dagster_dockerfile_content(
                    bundle_layout=bundle_layout,
                    system_packages=system_requirements,
                ),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/docker-compose.yml",
                _dagster_docker_compose_content(
                    bundle_layout=bundle_layout,
                    has_model_requirements=has_model_requirements,
                ),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/README.md",
                _dagster_readme(
                    asset_names=asset_name_list,
                    has_sample_inputs=bool(root_input_files),
                    bundle_layout=bundle_layout,
                    has_model_requirements=has_model_requirements,
                ),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/workspace.yaml",
                _dagster_workspace_content(),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/.dagster_home/dagster.yaml",
                _dagster_instance_yaml_content(),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/src/inlumen_dagster_project/__init__.py",
                "",
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/src/inlumen_dagster_project/definitions.py",
                _dagster_definitions_source(),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/src/inlumen_dagster_project/run.py",
                _dagster_run_source(),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/src/inlumen_dagster_project/components/__init__.py",
                "from .shell_command import ShellCommand\n",
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/src/inlumen_dagster_project/components/shell_command.py",
                _dagster_shell_command_component_source(),
                "dagster-project",
            ),
            _dagster_file(
                f"{project_dir}/deployment-manifest.json",
                json.dumps(
                    {
                        "schema_version": "inlumen.dagster-deployment@1",
                        "asset_order": asset_name_list,
                        "source": "inlumen deployment artifacts",
                        "bundle_layout": bundle_layout,
                        "model_artifact_count": len(model_requirements["models"]),
                    },
                    indent=2,
                )
                + "\n",
                "dagster-project",
            ),
        ]
    )
    if has_model_requirements:
        output_files.extend(
            [
                _dagster_file(
                    f"{project_dir}/model-requirements.json",
                    json.dumps(model_requirements, indent=2, sort_keys=True) + "\n",
                    "dagster-model-requirements",
                ),
                _dagster_file(
                    f"{project_dir}/model_prefetch.py",
                    _model_prefetch_source(),
                    "dagster-model-prefetch",
                ),
            ]
        )
    return output_files
