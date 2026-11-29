"""Engine-neutral run specification of a deployment bundle.

This module builds `run-spec.json` (`build_run_spec`): the steps, their
commands, environment, artifact bindings and secrets, independent of Argo or
Dagster. It is separate because it reads the same per-step facts as the two
engines but writes neither of their files.
"""

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence

from inlumen.contracts.node_ports import normalize_node_ports
from auth.node_secrets import runtime_secret_name
from export.artifact_templates import (
    ARTIFACT_CONTRACT,
)
from export.bundle_common import (
    _deployment_file_content,
    _json_object,
    _uses_managed_boundary_runtime,
)
from export.pipeline_steps import (
    _bundle_node_dir,
    _kubernetes_secret_key,
    _resolved_artifact_bindings,
    _runtime_artifact_contract,
    _runtime_secret_parameters,
    _step_runtime_parameters,
)
from export.dockerfile_artifacts import (
    _runtime_entrypoint_filename,
    _runtime_environment_for_step,
)
from export.step_requirements import (
    _package_dependencies,
)


def build_run_spec(
    *,
    steps: Sequence[dict],
    ordered_ids: Sequence[str],
    connections: Sequence[dict],
    dependencies: Dict[str, List[str]],
    dockerfiles_payload: Any,
    targets: dict,
    shared_argo_runtime: Optional[dict] = None,
) -> dict:
    """Build the engine-neutral execution contract consumed by every adapter."""
    steps_by_id = {step["flow_id"]: step for step in steps}
    resolved_connections = [
        {
            "source": binding.source_node,
            "source_port": binding.source_port,
            "target": binding.target_node,
            "target_port": binding.target_port,
            "connection_id": f"{binding.source_node}:{binding.source_port}->{binding.target_node}:{binding.target_port}",
            "artifact_name": next(iter(_runtime_artifact_contract(steps_by_id[binding.source_node], dockerfiles_payload).get("outputs", [])), {}).get("name", ""),
        }
        for binding in _resolved_artifact_bindings(steps_by_id, connections)
    ]
    nodes = []
    for step_id in ordered_ids:
        step = steps_by_id[step_id]
        node_dir = _bundle_node_dir(step)
        entrypoint_filename = _runtime_entrypoint_filename(
            dockerfiles_payload,
            step_id,
        )
        requirements = _package_dependencies(dockerfiles_payload, step_id)
        dependency_hash = hashlib.sha256(
            json.dumps(
                {"python": "3.11", "requirements": requirements},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        ports = step.get("ports") or normalize_node_ports(
            None,
            step.get("type") or "task",
        )
        node_kind = step.get("type") or "task"
        managed_boundary = _uses_managed_boundary_runtime(step, dockerfiles_payload)
        executable_as_package = node_kind == "task" or not managed_boundary
        node_manifest = (
            _json_object(
                _deployment_file_content(
                    dockerfiles_payload,
                    step_id,
                    "node-manifest.json",
                )
            )
            if executable_as_package
            else {}
        )
        secret_parameter_names = _runtime_secret_parameters(step, dockerfiles_payload)
        runtime_environment = _runtime_environment_for_step(
            dockerfiles_payload,
            step_id,
        )
        node_entry = {
            "id": step_id,
            "label": step.get("label") or "",
            "kind": node_kind,
            "template": step.get("template") or "",
            "execution": (
                {
                    "kind": "python-package",
                    "ownership": "user",
                }
                if executable_as_package
                else {
                    "kind": "managed-adapter",
                    "ownership": "inlumen",
                    "adapter": node_kind,
                }
            ),
            "inputs": ports.get("inputs") or [],
            "outputs": ports.get("outputs") or [],
            "data_contract": _runtime_artifact_contract(step, dockerfiles_payload),
            "parents": dependencies.get(step_id) or [],
            "output_path": f"outputs/{node_dir}",
            "parameters": _step_runtime_parameters(step),
            "secret_parameters": [
                {
                    "name": key,
                    "environment": runtime_secret_name(step_id, key),
                    "argo_secret_key": _kubernetes_secret_key(step_id, key),
                }
                for key in secret_parameter_names
            ],
            "runtime_environment": runtime_environment,
        }
        if executable_as_package:
            node_entry["package"] = {
                "path": f"nodes/{node_dir}",
                "entrypoint": f"nodes/{node_dir}/{entrypoint_filename}",
                "manifest": f"nodes/{node_dir}/node-manifest.json",
                "requirements": f"nodes/{node_dir}/requirements.txt",
                "command": ["python", f"nodes/{node_dir}/{entrypoint_filename}"],
                "package_manager": "uv",
                "python": "3.11",
                "environment_hash": dependency_hash,
            }
            if isinstance(node_manifest.get("io_contract"), dict):
                node_entry["io_contract"] = node_manifest["io_contract"]
            if isinstance(node_manifest.get("capabilities"), dict):
                node_entry["capabilities"] = node_manifest["capabilities"]
        else:
            node_entry["adapter"] = {
                "template": step.get("template") or "",
                "parameters": _step_runtime_parameters(step),
                "settings": {
                    key: value
                    for key, value in {
                        "endpoint": step.get("endpoint") or "",
                        "database": step.get("database") or "",
                        "advanced": step.get("content") or "",
                    }.items()
                    if value
                },
                "runtime": f"nodes/{node_dir}",
            }
        nodes.append(node_entry)

    engines = {
        "dagster": (
            {
                "mode": "local-primary",
                "compose": "docker-compose.yml",
                "project": "dagster",
            }
            if targets.get("dagster")
            else None
        ),
        "argo": (
            {
                "mode": "kubernetes-export",
                "workflow": "argo/workflow.yaml",
                "image_strategy": (shared_argo_runtime or {}).get("strategy", "shared"),
                "image": (shared_argo_runtime or {}).get("image"),
                "dockerfile": (shared_argo_runtime or {}).get("dockerfile"),
                "environment_hash": (shared_argo_runtime or {}).get(
                    "environment_hash"
                ),
            }
            if targets.get("argo")
            else None
        ),
    }
    return {
        "schema_version": "inlumen.run-spec@4",
        "artifact_contract": dict(ARTIFACT_CONTRACT),
        "runtime": {
            "default_engine": "dagster" if targets.get("dagster") else "argo",
            "package_manager": "uv",
            "python": "3.11",
        },
        "node_order": list(ordered_ids),
        "nodes": nodes,
        "connections": resolved_connections,
        "run_inputs": {
            "path": "inputs",
            "layout": "inputs/<source-node>/...",
            "lifecycle": "source-owned",
            "transport": "filesystem",
            "fixture_policy": "files are attached to Source nodes",
        },
        "outputs": {
            "path": "outputs",
            "layout": "outputs/<node>/<run-id>/<output-port>/...",
            "transport": "filesystem",
        },
        "engines": engines,
    }
