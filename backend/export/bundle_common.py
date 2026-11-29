"""Small helpers shared by all parts of the deployment export.

This module holds the error type of the export, string and JSON helpers,
the YAML writer used for Argo and Dagster files, the bundle file record,
and the functions that read the deployment payload (deployment files, input
files, runtime artifacts). Every other export module uses them, so this
module imports no other part of the export except
`export.artifact_templates`.
"""

import json
import re
from pathlib import PurePosixPath
from typing import Any, List, Sequence, Tuple

from export.artifact_templates import (
    ATTACHED_RUNTIME_GENERATOR,
)


class DeploymentArtifactValidationError(ValueError):
    """Raised when generated deployment artifacts fail the format guardrails."""

    def __init__(self, message: str, errors: Sequence[str]):
        self.errors = list(errors)
        detail = "; ".join(self.errors)
        super().__init__(f"{message}: {detail}" if detail else message)


def _clean_string(value: Any) -> str:
    return str(value or "").strip()


def _json_object(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _sanitize_fragment(value: Any, fallback: str) -> str:
    text = _clean_string(value).lower()
    text = re.sub(r"[^a-z0-9_.-]+", "-", text).strip(".-")
    return text or fallback


def _argo_name(value: Any, prefix: str = "step") -> str:
    text = _clean_string(value).lower()
    text = re.sub(r"[^a-z0-9-]+", "-", text).strip("-")
    if not text:
        text = prefix
    if not re.match(r"^[a-z]", text):
        text = f"{prefix}-{text}"
    return text[:63].rstrip("-")


def _json_array(items: Sequence[str]) -> str:
    return json.dumps(list(items))


def _step_sort_key(flow_id: Any) -> Tuple[int, Any]:
    text = _clean_string(flow_id)
    try:
        return (0, int(text))
    except Exception:
        return (1, text)


def _python_identifier(value: Any, fallback: str) -> str:
    text = _clean_string(value).lower()
    text = re.sub(r"[^a-z0-9_]+", "_", text).strip("_")
    text = re.sub(r"_+", "_", text)
    if not text:
        text = fallback
    if not re.match(r"^[a-z_]", text):
        text = f"{fallback}_{text}"
    return text[:80].rstrip("_") or fallback


def _format_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))


def _dump_dict_item(key: str, value: Any, indent: int) -> List[str]:
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return [f"{pad}{key}: {{}}"]
        return [f"{pad}{key}:"] + _dump_yaml_lines(value, indent + 2)
    if isinstance(value, list):
        if not value:
            return [f"{pad}{key}: []"]
        return [f"{pad}{key}:"] + _dump_yaml_lines(value, indent + 2)
    return [f"{pad}{key}: {_format_scalar(value)}"]


def _dump_yaml_lines(value: Any, indent: int = 0) -> List[str]:
    pad = " " * indent
    if isinstance(value, dict):
        lines: List[str] = []
        for key, item in value.items():
            lines.extend(_dump_dict_item(str(key), item, indent))
        return lines
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, dict):
                if not item:
                    lines.append(f"{pad}- {{}}")
                    continue
                first_key = True
                for key, child in item.items():
                    if first_key:
                        if isinstance(child, (dict, list)):
                            lines.append(f"{pad}- {key}:")
                            lines.extend(_dump_yaml_lines(child, indent + 4))
                        else:
                            lines.append(f"{pad}- {key}: {_format_scalar(child)}")
                        first_key = False
                    else:
                        lines.extend(_dump_dict_item(str(key), child, indent + 2))
            elif isinstance(item, list):
                lines.append(f"{pad}-")
                lines.extend(_dump_yaml_lines(item, indent + 2))
            else:
                lines.append(f"{pad}- {_format_scalar(item)}")
        return lines
    return [f"{pad}{_format_scalar(value)}"]


def dump_yaml(data: dict) -> str:
    return "\n".join(_dump_yaml_lines(data)) + "\n"


def _payload_deployment_files(dockerfiles_payload: Any) -> List[dict]:
    if not isinstance(dockerfiles_payload, dict):
        return []
    files = dockerfiles_payload.get("deployment_files")
    return [item for item in files if isinstance(item, dict)] if isinstance(files, list) else []


def _payload_input_files(dockerfiles_payload: Any) -> List[dict]:
    if not isinstance(dockerfiles_payload, dict):
        return []
    files = dockerfiles_payload.get("input_files")
    return [item for item in files if isinstance(item, dict)] if isinstance(files, list) else []


def _payload_runtime_artifacts(dockerfiles_payload: Any) -> List[dict]:
    if not isinstance(dockerfiles_payload, dict):
        return []
    artifacts = dockerfiles_payload.get("runtime_artifacts")
    return [item for item in artifacts if isinstance(item, dict)] if isinstance(artifacts, list) else []


def _runtime_artifact_for_step(dockerfiles_payload: Any, flow_id: str) -> dict:
    for artifact in _payload_runtime_artifacts(dockerfiles_payload):
        if _clean_string(artifact.get("flow_id")) == flow_id:
            return artifact
    return {}


def _uses_managed_boundary_runtime(step: dict, dockerfiles_payload: Any) -> bool:
    """Identify platform-owned connector runtimes without inspecting code."""
    if str(step.get("type") or "").strip().lower() not in {"source", "destination"}:
        return False
    artifact = _runtime_artifact_for_step(
        dockerfiles_payload,
        _clean_string(step.get("flow_id")),
    )
    generator = _clean_string(artifact.get("generator"))
    # Boundary runtimes are managed unless a Custom node explicitly carries a
    # user-owned attached runtime. AI-generated connector code is not allowed
    # to replace the platform adapter.
    return generator != ATTACHED_RUNTIME_GENERATOR


def _deployment_file_content(
    dockerfiles_payload: Any,
    flow_id: str,
    filename: str,
) -> str:
    for file_entry in _payload_deployment_files(dockerfiles_payload):
        if _clean_string(file_entry.get("flow_id")) != flow_id:
            continue
        if _clean_string(file_entry.get("filename")) == filename:
            return str(file_entry.get("content") or "")

    for artifact in _payload_runtime_artifacts(dockerfiles_payload):
        if _clean_string(artifact.get("flow_id")) != flow_id:
            continue
        for file_entry in artifact.get("files") or []:
            if isinstance(file_entry, dict) and _clean_string(file_entry.get("filename")) == filename:
                return str(file_entry.get("content") or "")
    return ""


def _deployment_files_for_step(dockerfiles_payload: Any, flow_id: str) -> List[dict]:
    files = [
        item
        for item in _payload_deployment_files(dockerfiles_payload)
        if _clean_string(item.get("flow_id")) == flow_id
        and _clean_string(item.get("role")).lower() != "dockerfile"
        and not _clean_string(item.get("filename")).startswith("Dockerfile.")
    ]
    if files:
        return files

    output = []
    for artifact in _payload_runtime_artifacts(dockerfiles_payload):
        if _clean_string(artifact.get("flow_id")) != flow_id:
            continue
        for file_entry in artifact.get("files") or []:
            if (
                isinstance(file_entry, dict)
                and not _clean_string(file_entry.get("filename")).startswith("Dockerfile.")
            ):
                output.append(
                    {
                        "filename": file_entry.get("filename"),
                        "flow_id": flow_id,
                        "content": file_entry.get("content") or "",
                        "content_type": file_entry.get("content_type") or "text/plain",
                        "role": "runtime",
                        **(
                            {"content_encoding": file_entry.get("content_encoding")}
                            if file_entry.get("content_encoding")
                            else {}
                        ),
                        **(
                            {"size_bytes": file_entry.get("size_bytes")}
                            if file_entry.get("size_bytes") is not None
                            else {}
                        ),
                        **(
                            {"sha256": file_entry.get("sha256")}
                            if file_entry.get("sha256")
                            else {}
                        ),
                    }
                )
    return output


def _bundle_file(
    path: str,
    content: str,
    *,
    role: str,
    flow_id: str = "",
    content_type: str = "text/plain;charset=utf-8",
    content_encoding: str = "",
    size_bytes: Any = None,
    sha256: str = "",
    executable: bool = False,
) -> dict:
    file_payload = {
        "path": path,
        "filename": PurePosixPath(path).name,
        "flow_id": flow_id,
        "content": content,
        "content_type": content_type,
        "role": role,
    }
    if executable:
        file_payload["executable"] = True
    if content_encoding:
        file_payload["content_encoding"] = content_encoding
    if size_bytes is not None:
        file_payload["size_bytes"] = size_bytes
    if sha256:
        file_payload["sha256"] = sha256
    return file_payload
