"""Steps and edges of a pipeline design, and facts derived for each step.

This module reads steps and edges from the design graph
(`extract_pipeline_steps`, `extract_pipeline_edges`, `select_runtime_steps`),
resolves artifact bindings and secret parameters, orders the steps, and
derives the runtime contract of each step. The Dockerfile, Argo, Dagster and
run spec code all start from these results; keeping them in one module lets
each of those modules import them without importing the others.
"""

import json
import re
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from inlumen.contracts.artifact_runtime import ArtifactContractError, CONTRACT_ID, assign_output_ports, validate_connection_contract, validate_declaration
from inlumen.contracts.artifact_contract import ArtifactBinding, artifact_bindings
from inlumen.contracts.node_parameters import normalize_secret_param_keys
from inlumen.contracts.node_ports import normalize_node_ports
from inlumen.contracts.step_types import normalize_step_type
from inlumen.contracts.subpipeline_reference import reusable_pipeline_nesting_error
from workspaces.workspace_storage import node_bucket_name
from export.artifact_templates import (
    ATTACHED_RUNTIME_GENERATOR,
    CODEGEN_GENERATOR,
    CONTROL_FLOW_GENERATOR,
    MANAGED_ADAPTER_GENERATOR,
    _DIRECT_PARAMETER_ENVIRONMENT_RE,
    _RESERVED_PARAMETER_ENVIRONMENT_NAMES,
)
from export.bundle_common import (
    DeploymentArtifactValidationError,
    _clean_string,
    _deployment_file_content,
    _json_object,
    _python_identifier,
    _sanitize_fragment,
    _step_sort_key,
)


def _required_output_ports(step: dict, bindings: Sequence[ArtifactBinding]) -> list[str]:
    # Every current graph edge consumes a required artifact binding, even when
    # the producer's otherwise-unconnected output is marked optional.
    connected = {
        binding.source_port for binding in bindings
        if binding.source_node == step["flow_id"]
    }
    return [
        port["id"] for port in (step.get("ports") or {}).get("outputs") or []
        if port.get("id") and (port.get("required", True) or port["id"] in connected)
    ]


def _declared_secret_params(data: dict[str, Any]) -> Any:
    """The declared secret parameter names of a step: ``secret_params``, else ``secret_params_json``.

    An empty list is a declaration too ("none of the parameters is a secret",
    after the user marked one "Not sensitive"); only a missing value lets
    normalize_secret_param_keys guess from the parameter names.
    """
    declared = data.get("secret_params")
    return declared if declared is not None else data.get("secret_params_json")


def _step_secret_parameters(step: dict[str, Any]) -> list[str]:
    return normalize_secret_param_keys(
        step.get("secret_params"),
        step.get("param") if isinstance(step.get("param"), dict) else {},
    )


def _step_runtime_parameters(step: dict[str, Any]) -> dict[str, Any]:
    secret_names = set(_step_secret_parameters(step))
    return {
        str(key): value
        for key, value in (step.get("param") or {}).items()
        if str(key).strip()
        and str(key) not in {"model_plan", "output_artifacts"}
        and str(key) not in secret_names
    }


def _direct_parameter_environment_name(key: Any) -> str:
    """Return a safe direct environment variable name for a Task parameter."""
    name = str(key).strip()
    if (
        not _DIRECT_PARAMETER_ENVIRONMENT_RE.fullmatch(name)
        or name in _RESERVED_PARAMETER_ENVIRONMENT_NAMES
        or name.startswith(("PIPELINE_", "INLUMEN_"))
    ):
        return ""
    return name


def _capability_secret_names(manifest: dict) -> list[str]:
    capabilities = manifest.get("capabilities")
    values = capabilities.get("secrets") if isinstance(capabilities, dict) else []
    if not isinstance(values, list):
        return []
    return sorted({str(value).strip() for value in values if str(value).strip()})


def _runtime_secret_parameters(
    step: dict[str, Any],
    dockerfiles_payload: Any,
) -> list[str]:
    """Combine graph-configured and package-declared secret references."""
    flow_id = _clean_string(step.get("flow_id"))
    manifest = _json_object(
        _deployment_file_content(
            dockerfiles_payload,
            flow_id,
            "node-manifest.json",
        )
    )
    return sorted(set(_step_secret_parameters(step)) | set(_capability_secret_names(manifest)))


def _kubernetes_secret_key(step_id: Any, parameter_name: Any) -> str:
    node_fragment = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(step_id or "")).strip("-.")
    parameter_fragment = re.sub(
        r"[^A-Za-z0-9_.-]+", "-", str(parameter_name or "")
    ).strip("-.")
    return f"{node_fragment}.{parameter_fragment}"


def step_id_from_bucket(bucket: Any) -> str:
    # Same result as STEP_ID_RE.search(...).group(1), in linear time: the id
    # is the text after the first "files-step-id-" in the last path segment.
    # The regular expression took quadratic time on names that repeat the
    # marker (CodeQL py/polynomial-redos).
    last_segment = _clean_string(bucket).rsplit("/", 1)[-1]
    _, marker, step_id = last_segment.partition("files-step-id-")
    return step_id if marker else ""


def normalize_file_refs(files: Any) -> List[dict]:
    if not files:
        return []
    if not isinstance(files, list):
        raise ValueError("files must be a list of {filename, bucket} objects.")

    normalized: List[dict] = []
    for idx, entry in enumerate(files):
        if not isinstance(entry, dict):
            raise ValueError(f"files[{idx}] must be an object.")

        filename = _clean_string(entry.get("filename"))
        bucket = _clean_string(entry.get("bucket"))
        step_id = _clean_string(entry.get("step_id") or entry.get("flow_id"))
        if not step_id:
            step_id = step_id_from_bucket(bucket)
        if not filename:
            raise ValueError(f"files[{idx}] is missing filename.")
        if not step_id:
            raise ValueError(
                f"Could not extract step id from bucket '{bucket}' for file '{filename}'."
            )
        normalized.append(
            {
                "filename": filename,
                "bucket": bucket,
                "step_id": step_id,
                **(
                    {"role": _clean_string(entry.get("role")).lower()}
                    if _clean_string(entry.get("role")).lower()
                    in {"code", "data"}
                    else {}
                ),
                **(
                    {"snapshot_bucket": _clean_string(entry.get("snapshot_bucket"))}
                    if _clean_string(entry.get("snapshot_bucket"))
                    else {}
                ),
                **(
                    {"snapshot_object": _clean_string(entry.get("snapshot_object"))}
                    if _clean_string(entry.get("snapshot_object"))
                    else {}
                ),
            }
        )
    return normalized


def _safe_docker_source(filename: str) -> str:
    path = PurePosixPath(filename)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise ValueError(f"Unsafe Docker build context path '{filename}'.")
    return str(path)


def _files_from_step_data(data: dict, flow_id: str) -> List[dict]:
    file_refs: List[dict] = []
    for entry in data.get("file_buckets") or []:
        if not isinstance(entry, dict) or not entry.get("filename"):
            continue
        file_refs.append(
            {
                "filename": _clean_string(entry.get("filename")),
                "bucket": _clean_string(entry.get("bucket"))
                or node_bucket_name(flow_id),
                "step_id": flow_id,
                **(
                    {"role": _clean_string(entry.get("role")).lower()}
                    if _clean_string(entry.get("role")).lower()
                    in {"code", "data"}
                    else {}
                ),
                **(
                    {"snapshot_bucket": _clean_string(entry.get("snapshot_bucket"))}
                    if _clean_string(entry.get("snapshot_bucket"))
                    else {}
                ),
                **(
                    {"snapshot_object": _clean_string(entry.get("snapshot_object"))}
                    if _clean_string(entry.get("snapshot_object"))
                    else {}
                ),
            }
        )

    if file_refs:
        return file_refs

    for entry in data.get("files") or []:
        if isinstance(entry, str):
            filename = entry.strip()
            metadata = {}
        elif isinstance(entry, dict):
            filename = _clean_string(entry.get("filename") or entry.get("name"))
            metadata = entry
        else:
            continue
        if not filename:
            continue
        role = _clean_string(metadata.get("role")).lower()
        file_refs.append(
            {
                "filename": filename,
                "bucket": _clean_string(metadata.get("bucket"))
                or node_bucket_name(flow_id),
                "step_id": flow_id,
                **({"role": role} if role in {"code", "data"} else {}),
                **(
                    {"snapshot_bucket": _clean_string(metadata.get("snapshot_bucket"))}
                    if _clean_string(metadata.get("snapshot_bucket"))
                    else {}
                ),
                **(
                    {"snapshot_object": _clean_string(metadata.get("snapshot_object"))}
                    if _clean_string(metadata.get("snapshot_object"))
                    else {}
                ),
            }
        )
    return file_refs


def _validate_subpipeline_depth(data: dict) -> None:
    if normalize_step_type(data.get("type")) != "subpipeline":
        return
    definition = data.get("subpipeline")
    if not isinstance(definition, dict):
        definition = _json_object(data.get("subpipeline_json"))
    error = str(definition.get("resolution_error") or "").strip() or next((
        message for key in ("resolved_graph", "graph")
        if (message := reusable_pipeline_nesting_error(definition.get(key)))
    ), "")
    if error:
        raise DeploymentArtifactValidationError("Subpipeline cannot be executed", [error])


def extract_pipeline_steps(pipeline_graph: Optional[dict], files: Any = None) -> List[dict]:
    """Return normalized steps with file refs from either Neo4j graph export shape."""
    normalized_files = normalize_file_refs(files)
    files_by_step: Dict[str, List[dict]] = defaultdict(list)
    for entry in normalized_files:
        files_by_step[entry["step_id"]].append(entry)

    steps_by_id: Dict[str, dict] = {}
    graph = pipeline_graph if isinstance(pipeline_graph, dict) else {}

    for row in graph.get("step_rows") or []:
        if not isinstance(row, dict):
            continue
        step_data = row.get("step") or {}
        flow_id = _clean_string(step_data.get("flow_id"))
        if not flow_id:
            continue
        step_type = normalize_step_type(step_data.get("type"))
        _validate_subpipeline_depth(step_data)
        files_for_step = row.get("files") or []
        steps_by_id[flow_id] = {
            "flow_id": flow_id,
            "label": _clean_string(step_data.get("label")),
            "description": _clean_string(step_data.get("description")),
            "type": step_type,
            "template": _clean_string(step_data.get("template_label")),
            "ports": normalize_node_ports(
                step_data.get("ports") or step_data.get("ports_json"),
                step_type,
            ),
            "content": _clean_string(step_data.get("content")),
            "endpoint": _clean_string(step_data.get("endpoint")),
            "database": _clean_string(step_data.get("database")),
            "param": step_data.get("param") if isinstance(step_data.get("param"), dict) else {},
            "secret_params": normalize_secret_param_keys(
                _declared_secret_params(step_data),
                step_data.get("param") if isinstance(step_data.get("param"), dict) else {},
            ),
            "definition_id": _clean_string(step_data.get("definition_id")),
            "definition_version": step_data.get("definition_version"),
            "implementation": (
                step_data.get("implementation")
                if isinstance(step_data.get("implementation"), dict)
                else _json_object(step_data.get("implementation_json"))
            ),
            "configuration_status": _clean_string(step_data.get("configuration_status")),
            "generated_artifact": (
                step_data.get("generated_artifact")
                if isinstance(step_data.get("generated_artifact"), dict)
                else _json_object(step_data.get("generated_artifact_json"))
            ),
            "files": normalize_file_refs(
                [
                    {
                        "filename": f.get("filename"),
                        "bucket": f.get("bucket") or node_bucket_name(flow_id),
                        "step_id": flow_id,
                        "snapshot_bucket": f.get("snapshot_bucket"),
                        "snapshot_object": f.get("snapshot_object"),
                        "role": f.get("role"),
                    }
                    for f in files_for_step
                    if isinstance(f, dict) and f.get("filename")
                ]
            ),
        }

    for node in graph.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        flow_id = _clean_string(data.get("flow_id") or node.get("id") or data.get("id"))
        if not flow_id:
            continue
        step_type = normalize_step_type(data.get("type"))
        _validate_subpipeline_depth(data)

        param = data.get("param") if isinstance(data.get("param"), dict) else {}
        if not param and isinstance(data.get("param_json"), str):
            try:
                parsed_param = json.loads(data.get("param_json") or "{}")
                param = parsed_param if isinstance(parsed_param, dict) else {}
            except Exception:
                param = {}

        steps_by_id[flow_id] = {
            "flow_id": flow_id,
            "label": _clean_string(data.get("label")),
            "description": _clean_string(data.get("description")),
            "type": step_type,
            "template": _clean_string(data.get("template_label")),
            "ports": normalize_node_ports(
                data.get("ports") or data.get("ports_json"),
                step_type,
            ),
            "content": _clean_string(data.get("content")),
            "endpoint": _clean_string(data.get("endpoint")),
            "database": _clean_string(data.get("database")),
            "param": param,
            "secret_params": normalize_secret_param_keys(
                _declared_secret_params(data),
                param,
            ),
            "definition_id": _clean_string(data.get("definition_id")),
            "definition_version": data.get("definition_version"),
            "implementation": (
                data.get("implementation")
                if isinstance(data.get("implementation"), dict)
                else _json_object(data.get("implementation_json"))
            ),
            "configuration_status": _clean_string(data.get("configuration_status")),
            "generated_artifact": (
                data.get("generated_artifact")
                if isinstance(data.get("generated_artifact"), dict)
                else _json_object(data.get("generated_artifact_json"))
            ),
            "files": _files_from_step_data(data, flow_id),
        }

    for step_id, step_files in files_by_step.items():
        if step_id not in steps_by_id:
            steps_by_id[step_id] = {
                "flow_id": step_id,
                "label": "",
                "description": "",
                "type": "task",
                "template": "Blank Task",
                "ports": normalize_node_ports(None, "task"),
                "content": "",
                "endpoint": "",
                "database": "",
                "param": {},
                "secret_params": [],
                "definition_id": "",
                "definition_version": None,
                "implementation": {},
                "configuration_status": "",
                "generated_artifact": {},
                "files": [],
            }
        known = {(f["filename"], f.get("bucket", "")) for f in steps_by_id[step_id]["files"]}
        for file_ref in step_files:
            key = (file_ref["filename"], file_ref.get("bucket", ""))
            if key not in known:
                steps_by_id[step_id]["files"].append(file_ref)

    steps = list(steps_by_id.values())
    steps.sort(key=lambda step: _step_sort_key(step["flow_id"]))
    return steps


def extract_pipeline_edges(pipeline_graph: Optional[dict]) -> List[dict]:
    graph = pipeline_graph if isinstance(pipeline_graph, dict) else {}
    edges: List[dict] = []

    raw_edges = graph.get("edges")
    if isinstance(raw_edges, list):
        for edge in raw_edges:
            if not isinstance(edge, dict):
                continue
            source = _clean_string(edge.get("source"))
            target = _clean_string(edge.get("target"))
            if source and target and source != target:
                edges.append(
                    {
                        "source": source,
                        "target": target,
                        "source_port": _clean_string(
                            edge.get("sourceHandle") or edge.get("source_port")
                        ),
                        "target_port": _clean_string(
                            edge.get("targetHandle") or edge.get("target_port")
                        ),
                    }
                )

    raw_flows = graph.get("flows")
    if isinstance(raw_flows, list):
        for flow in raw_flows:
            if not isinstance(flow, dict):
                continue
            source = _clean_string(flow.get("source"))
            target = _clean_string(flow.get("target"))
            if source and target and source != target:
                edges.append(
                    {
                        "source": source,
                        "target": target,
                        "source_port": _clean_string(flow.get("source_port")),
                        "target_port": _clean_string(flow.get("target_port")),
                    }
                )

    seen: set[Tuple[str, str, str, str]] = set()
    deduped = []
    for edge in edges:
        key = (
            edge["source"],
            edge["target"],
            edge["source_port"],
            edge["target_port"],
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(edge)
    return deduped


def _resolved_artifact_bindings(
    steps_by_id: Dict[str, dict],
    edges: Iterable[dict[str, Any]],
) -> list[ArtifactBinding]:
    """Resolve omitted handles to each node's first declared port."""

    resolved_edges: list[dict[str, str]] = []
    for edge in edges:
        source = _clean_string(edge.get("source"))
        target = _clean_string(edge.get("target"))
        if source not in steps_by_id or target not in steps_by_id:
            continue
        source_outputs = (steps_by_id[source].get("ports") or {}).get("outputs") or []
        target_inputs = (steps_by_id[target].get("ports") or {}).get("inputs") or []
        source_port = _clean_string(edge.get("source_port"))
        target_port = _clean_string(edge.get("target_port"))
        if not source_port and source_outputs:
            source_port = _clean_string(source_outputs[0].get("id"))
        if not target_port and target_inputs:
            target_port = _clean_string(target_inputs[0].get("id"))
        resolved_edges.append(
            {
                "source": source,
                "source_port": source_port or "output",
                "target": target,
                "target_port": target_port or "input",
            }
        )
    return artifact_bindings(resolved_edges)


def select_runtime_steps(
    steps: Sequence[dict],
) -> List[dict]:
    return list(steps)


def _validate_flat_task_output_contract(steps: Sequence[dict]) -> None:
    errors: List[str] = []
    for step in steps:
        if _clean_string(step.get("type")).lower() != "task":
            continue
        output_ports = [
            _clean_string(port.get("id"))
            for port in ((step.get("ports") or {}).get("outputs") or [])
            if isinstance(port, dict) and _clean_string(port.get("id"))
        ]
        if output_ports:
            continue
        step_id = _clean_string(step.get("flow_id")) or "<unknown>"
        label = _clean_string(step.get("label"))
        description = f" ({label})" if label else ""
        errors.append(
            f"Task {step_id}{description} declares no output port; "
            "add an output port for the result it publishes."
        )
    if errors:
        raise DeploymentArtifactValidationError(
            "Flat Task workspace validation failed",
            errors,
        )


def _topological_order(step_ids: Sequence[str], edges: Sequence[dict]) -> List[str]:
    step_id_set = set(step_ids)
    incoming = {step_id: 0 for step_id in step_ids}
    outgoing: Dict[str, List[str]] = defaultdict(list)
    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        if source not in step_id_set or target not in step_id_set:
            continue
        outgoing[source].append(target)
        incoming[target] += 1

    ready = deque(sorted([step_id for step_id, count in incoming.items() if count == 0], key=_step_sort_key))
    ordered: List[str] = []
    while ready:
        step_id = ready.popleft()
        ordered.append(step_id)
        for target in sorted(outgoing.get(step_id, []), key=_step_sort_key):
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)

    if len(ordered) != len(step_ids):
        raise DeploymentArtifactValidationError(
            "Argo Workflow guardrail validation failed",
            ["pipeline graph contains a cycle and cannot be represented as an Argo DAG"],
        )
    return ordered


def _dependency_lookup(step_ids: Sequence[str], edges: Sequence[dict]) -> Dict[str, List[str]]:
    step_id_set = set(step_ids)
    dependencies: Dict[str, List[str]] = {step_id: [] for step_id in step_ids}
    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        if source in step_id_set and target in step_id_set:
            dependencies[target].append(source)
    for step_id in dependencies:
        dependencies[step_id] = sorted(set(dependencies[step_id]), key=_step_sort_key)
    return dependencies


def _is_current_codegen_step(step: dict) -> bool:
    artifact = step.get("generated_artifact")
    if not isinstance(artifact, dict):
        return False
    if _clean_string(artifact.get("generator")) not in {
        CODEGEN_GENERATOR,
        ATTACHED_RUNTIME_GENERATOR,
        MANAGED_ADAPTER_GENERATOR,
        CONTROL_FLOW_GENERATOR,
    }:
        return False
    return (_clean_string(artifact.get("status")) or "current").lower() == "current"


def _is_codegen_dockerfile_payload(
    step_ids: Sequence[str],
    dockerfiles_by_step: Dict[str, dict],
) -> bool:
    if not step_ids:
        return False
    for step_id in step_ids:
        dockerfile = dockerfiles_by_step.get(step_id)
        if not isinstance(dockerfile, dict):
            return False
        if _clean_string(dockerfile.get("generator")) not in {
            CODEGEN_GENERATOR,
            ATTACHED_RUNTIME_GENERATOR,
            MANAGED_ADAPTER_GENERATOR,
            CONTROL_FLOW_GENERATOR,
        }:
            return False
    return True


def _dagster_asset_names(steps: Sequence[dict]) -> Dict[str, str]:
    names: Dict[str, str] = {}
    used: set[str] = set()
    for step in steps:
        flow_id = _clean_string(step.get("flow_id"))
        step_fragment = re.sub(r"[^a-z0-9_]+", "_", flow_id.lower()).strip("_") or "step"
        label_fragment = re.sub(
            r"[^a-z0-9_]+",
            "_",
            _clean_string(step.get("label")).lower(),
        ).strip("_")
        base_name = f"node_{step_fragment}"
        if label_fragment:
            base_name = f"{base_name}_{label_fragment}"
        base_name = _python_identifier(base_name, "node")
        name = base_name
        suffix = 2
        while name in used:
            name = f"{base_name}_{suffix}"
            suffix += 1
        used.add(name)
        names[flow_id] = name
    return names


def _bundle_node_dir(step: dict) -> str:
    flow_fragment = _sanitize_fragment(step.get("flow_id"), "step")
    label_fragment = _sanitize_fragment(step.get("label"), "")
    if label_fragment:
        return f"node-{flow_fragment}-{label_fragment}"
    return f"node-{flow_fragment}"


def _step_data_contract(step: dict) -> dict:
    artifact = step.get("generated_artifact")
    if not isinstance(artifact, dict):
        return {}
    contract = artifact.get("data_contract")
    return contract if isinstance(contract, dict) else {}


def _runtime_artifact_contract(step: dict, payload, *, require_current=False) -> dict:
    manifest = _json_object(_deployment_file_content(payload, step["flow_id"], "node-manifest.json"))
    contract = dict(manifest.get("data_contract") or _step_data_contract(step))
    if contract.get("contract_id") != CONTRACT_ID:
        if require_current:
            raise DeploymentArtifactValidationError("Artifact contract upgrade required", [
                f"Node {step['flow_id']} ({step.get('label', '')}) has no current artifact declaration. "
                'Add inlumen.task.json with {"version":1,"output":{"type":"file","path":"YOUR_ACTUAL_OUTPUT.json"}} '
                "using the implementation's actual output path (or type directory for a bundle). "
                "Adding an explicit declaration does not require AI regeneration. Historical snapshots are unchanged."
            ])
        return contract
    if step.get("type") == "source" and not contract.get("outputs"):
        files = [item for item in (payload.get("input_files", []) if isinstance(payload, dict) else []) if str(item.get("flow_id")) == step["flow_id"]]
        if len(files) == 1:
            filename = files[0]["filename"]
            declaration = {"name": Path(filename).stem, "filename": filename, "representation": "file", "kind": "binary"}
            contract["outputs"] = [declaration]
            contract["inputs"] = [declaration]
    outputs = contract.get("outputs", [])
    if step.get("type") not in {"destination", "output"} and not outputs:
        raise DeploymentArtifactValidationError("Invalid artifact contract", [f"Node {step['flow_id']} must declare at least one output artifact."])
    if outputs:
        port_ids = [
            _clean_string(port.get("id"))
            for port in ((step.get("ports") or {}).get("outputs") or [])
            if isinstance(port, dict) and _clean_string(port.get("id"))
        ]
        try:
            outputs = assign_output_ports(outputs, port_ids)
        except ArtifactContractError as exc:
            raise DeploymentArtifactValidationError(
                "Invalid artifact contract", [f"Node {step['flow_id']}: {exc}"]
            ) from exc
    contract["outputs"] = [validate_declaration(item) for item in outputs]
    contract["inputs"] = [validate_declaration(item) for item in contract.get("inputs", [])]
    return contract


def _declared_bindings(step, incoming, steps_by_id, payload, source_root):
    result = []
    target_contract = _runtime_artifact_contract(step, payload)
    if target_contract.get("contract_id") != CONTRACT_ID:
        return result
    for binding in incoming:
        producer = steps_by_id[binding.source_node]
        contract = _runtime_artifact_contract(producer, payload, require_current=True)
        # A single declared artifact is routed to whichever port is active
        # (control-flow branches publish it on one of several ports). With
        # several declared artifacts, each producer port carries its own.
        output = (
            contract["outputs"][0]
            if len(contract["outputs"]) == 1
            else next(
                (item for item in contract["outputs"] if item.get("port") == binding.source_port),
                None,
            )
        )
        if output is None:
            raise DeploymentArtifactValidationError("Incompatible artifact connection", [
                f"Node {binding.source_node} has no declared output on port {binding.source_port!r}; "
                f"its outputs publish to {[item.get('port') for item in contract['outputs']]}."
            ])
        connection_id = f"{binding.source_node}:{binding.source_port}->{binding.target_node}:{binding.target_port}"
        expected = next((item for item in [*target_contract.get("inputs", []), *target_contract.get("input_requirements", [])]
            if (not item.get("source_node") and not item.get("connection_id") and item.get("target_port") == binding.target_port) or item.get("connection_id") == connection_id or
            (item.get("source_node") == binding.source_node and item.get("target_port", "") in {"", binding.target_port})), {})
        try:
            validate_connection_contract(output, expected, connection=connection_id)
        except ArtifactContractError as exc:
            raise DeploymentArtifactValidationError("Incompatible artifact connection", [str(exc)]) from exc
        result.append({"source_dir": source_root(binding), "source_port": binding.source_port,
            "source_node": binding.source_node, "target_port": binding.target_port,
            "connection_id": expected.get("connection_id") or connection_id,
            "filename": expected.get("filename") or output["filename"],
            "artifact": output, "run_scoped": True})
    return result
