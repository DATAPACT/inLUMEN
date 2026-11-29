"""Dockerfiles for pipeline steps: generation, validation and lookup.

This module builds one Dockerfile per step (`build_dockerfile_artifacts`),
checks generated Dockerfiles (`validate_dockerfile_artifacts`), and reads the
command, entry point and environment of each step from the Dockerfiles in a
deployment payload. The Argo export, the Dagster export and the run spec use
it.
"""

import json
import re
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence

from export.runtime_environment import discover_runtime_environment, merge_runtime_environment
from export.artifact_templates import (
    DOCKERFILE_INSTRUCTIONS,
    DOCKERFILE_NAME_RE,
    MANAGED_ADAPTER_GENERATOR,
    UV_PINNED_VERSION,
)
from export.bundle_common import (
    DeploymentArtifactValidationError,
    _argo_name,
    _clean_string,
    _deployment_file_content,
    _json_array,
    _json_object,
    _runtime_artifact_for_step,
    _sanitize_fragment,
    _step_sort_key,
)
from export.pipeline_steps import (
    _safe_docker_source,
    extract_pipeline_steps,
    select_runtime_steps,
)


def _select_base_image(files: Sequence[dict]) -> str:
    filenames = [entry["filename"].lower() for entry in files]
    if any(name.endswith((".js", ".mjs", ".cjs")) for name in filenames) or "package.json" in filenames:
        return "node:20-slim"
    return "python:3.11-slim"


def _select_command(step: dict) -> List[str]:
    files = step.get("files") or []
    filenames = [entry["filename"] for entry in files]
    preferred_names = (
        "main.py",
        "app.py",
        "run.py",
        "process.py",
        "retrieve.py",
        "notify.py",
    )

    for preferred in preferred_names:
        for filename in filenames:
            if PurePosixPath(filename).name.lower() == preferred:
                return ["python", f"/app/{filename}"]

    for filename in filenames:
        if filename.lower().endswith(".py"):
            return ["python", f"/app/{filename}"]
    for filename in filenames:
        if filename.lower().endswith(".sh"):
            return ["/bin/bash", f"/app/{filename}"]
    for filename in filenames:
        if filename.lower().endswith((".js", ".mjs", ".cjs")):
            return ["node", f"/app/{filename}"]

    label = step.get("label") or f"step {step['flow_id']}"
    return ["python", "-c", f"print('Executing inLUMEN {label}')"]


def _dockerfile_for_step(step: dict) -> dict:
    flow_id = step["flow_id"]
    filename_fragment = _sanitize_fragment(flow_id, "step")
    dockerfile_filename = f"Dockerfile.{filename_fragment}"
    files = list(step.get("files") or [])
    base_image = _select_base_image(files)
    command = _select_command(step)
    image = f"inlumen/{_argo_name(flow_id)}:latest"

    lines = [
        f"FROM {base_image}",
        "ENV PYTHONUNBUFFERED=1",
        "WORKDIR /app",
    ]

    if base_image.startswith("python:"):
        lines.insert(
            1,
            f"COPY --from=ghcr.io/astral-sh/uv:{UV_PINNED_VERSION} /uv /uvx /bin/",
        )

    if any((entry["filename"].lower().endswith(".sh")) for entry in files):
        lines.extend(
            [
                "RUN apt-get update && apt-get install -y --no-install-recommends \\",
                "    bash \\",
                "    && rm -rf /var/lib/apt/lists/*",
            ]
        )

    created_parents: set[str] = set()
    for entry in files:
        source = _safe_docker_source(entry["filename"])
        parent = str(PurePosixPath(source).parent)
        if parent not in ("", ".") and parent not in created_parents:
            created_parents.add(parent)
            lines.append(f"RUN mkdir -p {json.dumps(f'/app/{parent}')}")
        lines.append(f"COPY {_json_array([source, f'/app/{source}'])}")

    filenames = {entry["filename"].lower() for entry in files}
    if "requirements.txt" in filenames:
        lines.append(
            "RUN --mount=type=cache,target=/root/.cache/uv "
            "uv pip install --system -r requirements.txt"
        )
    if "package.json" in filenames:
        lines.append("RUN npm install --omit=dev")
    if any(entry["filename"].lower().endswith(".sh") for entry in files):
        lines.append('RUN find /app -type f -name "*.sh" -exec chmod +x {} \\;')

    lines.extend(
        [
            f'LABEL org.opencontainers.image.title="inLUMEN step {flow_id}"',
            f'LABEL inlumen.flow_id="{flow_id}"',
            f"CMD {_json_array(command)}",
        ]
    )
    return {
        "dockerfile_filename": dockerfile_filename,
        "content": "\n".join(lines) + "\n",
        "flow_id": flow_id,
        "image": image,
        "command": command,
        "files": [entry["filename"] for entry in files],
    }


def build_dockerfile_artifacts(
    pipeline_graph: Optional[dict] = None,
    files: Any = None,
) -> dict:
    """Build baseline Dockerfile artifacts for tests and non-agent guardrail fixtures.

    Deployment Dockerfiles are derived deterministically from registered runtime
    profiles and attached package metadata.
    """
    all_steps = extract_pipeline_steps(pipeline_graph, files)
    steps = select_runtime_steps(all_steps)
    if not steps:
        raise ValueError("No pipeline steps were found for Dockerfile generation.")

    from generators.registry import GeneratorRegistry

    generator_registry = GeneratorRegistry()
    runtime_artifacts = []
    dockerfiles = []
    for step in steps:
        generator = generator_registry.generator_for_step(step)
        if generator is None:
            dockerfiles.append(_dockerfile_for_step(step))
            continue
        bundle = generator.generate(step, pipeline_graph)
        runtime_artifacts.append(bundle.to_dict(include_content=True))
        dockerfiles.append(bundle.dockerfile_artifact())
    validate_dockerfile_artifacts(dockerfiles, [step["flow_id"] for step in steps], steps)
    return {
        "dockerfiles": dockerfiles,
        "runtime_artifacts": runtime_artifacts,
        "guardrails": {
            "valid": True,
            "checks": [
                "one Dockerfile per executable pipeline step",
                "registered deterministic generators bypass the generic runtime inference",
                "Dockerfile filenames match Dockerfile.<step_id>",
                "Dockerfiles include FROM, WORKDIR, build context handling, and CMD",
            ],
        },
    }


def _first_instruction(lines: Sequence[str]) -> str:
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped.split(None, 1)[0].upper()
    return ""


def _instruction_set(lines: Sequence[str]) -> set[str]:
    instructions = set()
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("&&"):
            continue
        instruction = stripped.split(None, 1)[0].upper()
        if instruction in DOCKERFILE_INSTRUCTIONS:
            instructions.add(instruction)
    return instructions


def validate_dockerfile_artifacts(
    dockerfiles: Any,
    expected_step_ids: Optional[Iterable[str]] = None,
    steps: Optional[Sequence[dict]] = None,
) -> None:
    errors: List[str] = []
    if not isinstance(dockerfiles, list) or not dockerfiles:
        raise DeploymentArtifactValidationError(
            "Dockerfile guardrail validation failed",
            ["dockerfiles must be a non-empty list"],
        )

    expected_ids = {_clean_string(step_id) for step_id in (expected_step_ids or []) if _clean_string(step_id)}
    step_files = {
        _clean_string(step.get("flow_id")): [entry["filename"] for entry in step.get("files") or []]
        for step in (steps or [])
        if isinstance(step, dict)
    }
    seen_ids: set[str] = set()

    for idx, artifact in enumerate(dockerfiles):
        if not isinstance(artifact, dict):
            errors.append(f"dockerfiles[{idx}] must be an object")
            continue

        filename = _clean_string(artifact.get("dockerfile_filename"))
        content = _clean_string(artifact.get("content"))
        flow_id = _clean_string(artifact.get("flow_id"))
        match = DOCKERFILE_NAME_RE.match(filename)
        if not match:
            errors.append(f"{filename or f'dockerfiles[{idx}]'} must be named Dockerfile.<step_id>")
        elif not flow_id:
            flow_id = match.group(1)
        elif filename != f"Dockerfile.{_sanitize_fragment(flow_id, 'step')}":
            errors.append(f"{filename} must match step id '{flow_id}'")

        if expected_ids and flow_id not in expected_ids:
            errors.append(f"{filename} references unexpected step id '{flow_id}'")
        if flow_id in seen_ids:
            errors.append(f"duplicate Dockerfile for step id '{flow_id}'")
        seen_ids.add(flow_id)

        if not content:
            errors.append(f"{filename} has empty content")
            continue
        if "```" in content:
            errors.append(f"{filename} contains markdown code fences")

        lines = content.splitlines()
        if _first_instruction(lines) != "FROM":
            errors.append(f"{filename} must start with a FROM instruction")

        instructions = _instruction_set(lines)
        for required in ("FROM", "WORKDIR"):
            if required not in instructions:
                errors.append(f"{filename} is missing required {required} instruction")
        if not ({"CMD", "ENTRYPOINT"} & instructions):
            errors.append(f"{filename} is missing CMD or ENTRYPOINT")

        files_for_step = step_files.get(flow_id, [])
        if files_for_step and not ({"COPY", "ADD"} & instructions):
            errors.append(f"{filename} must COPY or ADD the step files")
        if any(name.lower() == "requirements.txt" for name in files_for_step) and "pip install" not in content:
            errors.append(f"{filename} must install requirements.txt")
        if any(name.lower().endswith(".sh") for name in files_for_step) and "chmod" not in content:
            errors.append(f"{filename} must make shell scripts executable")

    missing = expected_ids - seen_ids
    for step_id in sorted(missing, key=_step_sort_key):
        errors.append(f"missing Dockerfile for step id '{step_id}'")

    if errors:
        raise DeploymentArtifactValidationError("Dockerfile guardrail validation failed", errors)


def _dockerfiles_from_payload(dockerfiles_payload: Any) -> List[dict]:
    if isinstance(dockerfiles_payload, dict):
        value = dockerfiles_payload.get("dockerfiles") or []
    else:
        value = dockerfiles_payload or []
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, dict)]


def _flow_id_from_dockerfile_entry(entry: dict) -> str:
    flow_id = _clean_string(entry.get("flow_id") or entry.get("step_id"))
    if flow_id:
        return flow_id
    name = _clean_string(entry.get("dockerfile_filename") or entry.get("name"))
    match = DOCKERFILE_NAME_RE.match(name)
    if match:
        return match.group(1)
    digit_match = re.search(r"(\d+)", name)
    return digit_match.group(1) if digit_match else ""


def _extract_json_cmd_from_dockerfile(content: str) -> List[str]:
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("CMD "):
            continue
        raw = stripped[4:].strip()
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
            except Exception:
                return []
            if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
                return parsed
    return []


def _dockerfile_lookup(dockerfiles_payload: Any) -> Dict[str, dict]:
    lookup: Dict[str, dict] = {}
    for entry in _dockerfiles_from_payload(dockerfiles_payload):
        flow_id = _flow_id_from_dockerfile_entry(entry)
        if not flow_id:
            continue
        lookup[flow_id] = entry
    return lookup


def _runtime_command_for_step(
    dockerfiles_payload: Any,
    flow_id: str,
) -> List[str]:
    """Return the declared command for a packaged node, when one is available."""
    dockerfile = _dockerfile_lookup(dockerfiles_payload).get(flow_id, {})
    command = dockerfile.get("command")
    if isinstance(command, list) and all(isinstance(item, str) for item in command):
        return [item for item in command if item.strip()]
    return _extract_json_cmd_from_dockerfile(_clean_string(dockerfile.get("content")))


def _runtime_entrypoint_filename(
    dockerfiles_payload: Any,
    flow_id: str,
) -> str:
    """Resolve a Python entrypoint filename without exposing container paths.

    The bundle can relocate a node from ``/app`` into ``nodes/<node>``.  We keep
    the executable filename from its declared Python command, rather than
    assuming every uploaded package is a directly executable ``main.py``.
    """
    command = _runtime_command_for_step(dockerfiles_payload, flow_id)
    if not command:
        return "main.py"
    candidate = PurePosixPath(command[-1]).name
    if candidate.endswith(".py") and candidate not in {".", ".."}:
        return candidate
    return "main.py"


def _runtime_environment_for_step(
    dockerfiles_payload: Any,
    flow_id: str,
) -> list[dict[str, Any]]:
    entrypoint = _runtime_entrypoint_filename(dockerfiles_payload, flow_id)
    source = _deployment_file_content(dockerfiles_payload, flow_id, entrypoint)
    node_manifest = _json_object(
        _deployment_file_content(
            dockerfiles_payload,
            flow_id,
            "node-manifest.json",
        )
    )
    declared = node_manifest.get("runtime_environment")
    runtime_artifact = _runtime_artifact_for_step(dockerfiles_payload, flow_id)
    generated_source = (
        []
        if _clean_string(runtime_artifact.get("generator"))
        == MANAGED_ADAPTER_GENERATOR
        else discover_runtime_environment(source)
    )
    return merge_runtime_environment(
        generated_source,
        declared,
    )
