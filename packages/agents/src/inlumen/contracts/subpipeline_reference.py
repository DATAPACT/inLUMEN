"""Reusable pipelines used as Subpipeline components.

A reusable pipeline is a saved graph that another pipeline embeds through a
Subpipeline node. That node stores only a reference (pipeline uid and
optional version); the referenced graph is loaded when the graph is read.
This module normalizes such graphs to the canvas shape, derives their public
interface from their source and destination components, checks that they do
not nest another Subpipeline, and plans how existing connections follow when
the interface changes. ``graph_records``, graph validation, the design tools
and stores, the backend Neo4j API and the deployment export use it.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .node_ports import ports_for_template
from .step_types import normalize_step_type

# The public names of this module, see the Stability section of the README.
__all__ = [
    "derive_subpipeline_interface",
    "hydrate_reusable_file_references",
    "normalize_reusable_pipeline_graph",
    "plan_subpipeline_port_migration",
    "public_ports_for_interface",
    "reusable_pipeline_nesting_error",
]

_GENERIC_PORT_TYPES = {
    "",
    "*",
    "any",
    "any[]",
    "artifact",
    "artifact[]",
    "file",
    "file[]",
    "unknown",
}
_RUNTIME_PACKAGE_FILENAMES = {
    "main.py",
    "node-manifest.json",
    "requirements.txt",
    "validation-report.json",
}
_FORMAT_TYPES = {
    "aac": "Audio",
    "csv": "Table",
    "doc": "Document",
    "docx": "Document",
    "flac": "Audio",
    "gif": "Image",
    "jpeg": "Image",
    "jpg": "Image",
    "json": "JSON",
    "jsonl": "JSON",
    "m4a": "Audio",
    "md": "Text",
    "mov": "Video",
    "mp3": "Audio",
    "mp4": "Video",
    "ndjson": "JSON",
    "ogg": "Audio",
    "parquet": "Table",
    "pdf": "Document",
    "png": "Image",
    "ppt": "Document",
    "pptx": "Document",
    "tsv": "Table",
    "txt": "Text",
    "wav": "Audio",
    "webm": "Video",
    "webp": "Image",
    "xls": "Table",
    "xlsx": "Table",
}
_KIND_TYPES = {
    "audio": "Audio",
    "binary": "Binary",
    "directory": "Directory",
    "document": "Document",
    "image": "Image",
    "json": "JSON",
    "model": "Model",
    "table": "Table",
    "text": "Text",
    "video": "Video",
}


def _node_data(node: Any) -> dict[str, Any]:
    if not isinstance(node, dict):
        return {}
    data = node.get("data")
    return data if isinstance(data, dict) else node


def _node_id(node: Any) -> str:
    if not isinstance(node, dict):
        return ""
    return str(node.get("id") or _node_data(node).get("flow_id") or "").strip()


def _public_id(value: Any, fallback: str) -> str:
    normalized = re.sub(r"[^a-z0-9_.-]+", "-", str(value or "").strip().lower())
    return normalized.strip("-") or fallback


def missing_explicit_port_contracts(graph: Any) -> list[str]:
    """Return component ids whose reusable-pipeline contract was left implicit.

    A node is listed when its ports (``ports`` or ``ports_json``) lack an
    ``inputs`` or ``outputs`` list, or when a port has no id or a wildcard type
    (empty, ``any``, ``unknown`` or ``*``). A node without an id is listed as
    ``component-<position>``, counted from 1.
    """
    nodes = graph.get("nodes") if isinstance(graph, dict) and isinstance(graph.get("nodes"), list) else []
    missing: list[str] = []
    for index, node in enumerate(nodes, start=1):
        data = _node_data(node)
        ports = data.get("ports") or data.get("ports_json")
        if isinstance(ports, str):
            try:
                ports = json.loads(ports)
            except (TypeError, ValueError):
                ports = None
        valid = isinstance(ports, dict) and all(
            isinstance(ports.get(direction), list)
            for direction in ("inputs", "outputs")
        )
        if valid:
            declared = [
                port
                for direction in ("inputs", "outputs")
                for port in ports[direction]
            ]
            valid = all(
                isinstance(port, dict)
                and str(port.get("id") or "").strip()
                and str(port.get("type") or "").strip().lower() not in {"", "any", "unknown", "*"}
                for port in declared
            )
        if not valid:
            missing.append(_node_id(node) or f"component-{index}")
    return missing


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _descriptor_type(descriptor: Any) -> str:
    if not isinstance(descriptor, dict):
        return ""
    kind = str(descriptor.get("kind") or "").strip().lower()
    if kind in _KIND_TYPES:
        return _KIND_TYPES[kind]
    file_format = str(descriptor.get("format") or "").strip().lower().lstrip(".")
    if file_format in _FORMAT_TYPES:
        return _FORMAT_TYPES[file_format]
    filename = str(descriptor.get("filename") or descriptor.get("name") or "")
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    return _FORMAT_TYPES.get(extension, "")


def _generated_contract_descriptors(
    data: dict[str, Any],
    direction: str,
) -> list[dict[str, Any]]:
    artifact = _json_object(
        data.get("generated_artifact") or data.get("generated_artifact_json")
    )
    contract = _json_object(artifact.get("data_contract"))
    descriptors = contract.get(direction)
    return [item for item in descriptors if isinstance(item, dict)] if isinstance(descriptors, list) else []


def _sample_file_type(data: dict[str, Any]) -> str:
    files = data.get("files")
    if not isinstance(files, list):
        return ""
    inferred: list[str] = []
    for entry in files:
        descriptor = entry if isinstance(entry, dict) else {"filename": entry}
        filename = str(descriptor.get("filename") or descriptor.get("name") or "")
        if filename.rsplit("/", 1)[-1].lower() in _RUNTIME_PACKAGE_FILENAMES:
            continue
        resolved = _descriptor_type(descriptor)
        if resolved:
            inferred.append(resolved)
    unique = list(dict.fromkeys(inferred))
    return unique[0] if len(unique) == 1 else "Artifact" if unique else ""


def _semantic_port_type(
    data: dict[str, Any],
    direction: str,
    kind: str,
) -> str:
    text = " ".join(
        str(data.get(key) or "")
        for key in ("label", "description", "template_label")
    ).lower()
    is_input = direction == "inputs"
    if kind == "task" and "sentiment" in text:
        return "Text" if is_input else "JSON"
    if kind == "task" and any(
        term in text for term in ("speech-to-text", "speech to text", "transcrib")
    ):
        return "Audio" if is_input else "Text"
    keyword_types = (
        (("json", "object"), "JSON"),
        (("audio", "speech", "recording"), "Audio"),
        (("image", "photo", "vision"), "Image"),
        (("video",), "Video"),
        (("csv", "spreadsheet", "table", "tabular"), "Table"),
        (("pdf", "document"), "Document"),
        (("text", "summary", "translation"), "Text"),
    )
    for keywords, resolved_type in keyword_types:
        if any(keyword in text for keyword in keywords):
            return resolved_type
    return ""


def _resolved_port_type(
    port: dict[str, Any],
    descriptors: list[dict[str, Any]],
    fallback: str,
) -> tuple[str, dict[str, Any] | None]:
    """Return a concrete type for a port and the artifact descriptor it was taken from.

    A port that already has a specific type keeps it. A generic port takes the
    type of the one descriptor whose name or semantic role matches the port id
    or name (or of the only descriptor). Otherwise: the single type all
    descriptors share, ``Artifact`` when they disagree, then ``fallback``, then
    ``Artifact`` (``Artifact[]`` for a list port). The descriptor is None when
    none was matched.
    """
    current = str(port.get("type") or "").strip()
    if current.lower() not in _GENERIC_PORT_TYPES:
        return current, None
    port_names = {
        str(port.get("id") or "").strip().lower(),
        str(port.get("name") or "").strip().lower(),
    }
    matching = [
        descriptor
        for descriptor in descriptors
        if port_names
        & {
            str(descriptor.get("name") or "").strip().lower(),
            str(descriptor.get("semantic_role") or "").strip().lower(),
        }
    ]
    descriptor = matching[0] if len(matching) == 1 else descriptors[0] if len(descriptors) == 1 else None
    inferred_types = list(
        dict.fromkeys(
            resolved
            for resolved in (_descriptor_type(item) for item in descriptors)
            if resolved
        )
    )
    inferred = _descriptor_type(descriptor) if descriptor else ""
    if not inferred and len(inferred_types) == 1:
        inferred = inferred_types[0]
    if not inferred and len(inferred_types) > 1:
        inferred = "Artifact"
    if not inferred:
        inferred = fallback or ("Artifact[]" if current.lower().endswith("[]") else "Artifact")
    return inferred, descriptor


def _infer_normalized_port_contracts(graph: dict[str, Any]) -> dict[str, Any]:
    """Replace generic port types with inferred ones, in place, and return the graph.

    Types come from each node's generated data contract, the sample files of a
    source, or words in the node's label and description. A port that keeps
    the generic ``Artifact`` type then takes the type of the port it is
    connected to; this pass over the edges is repeated until nothing changes,
    at most as many times as there are nodes. The declared ``format`` and ``schema`` of a matched descriptor are
    copied onto the port when the port has none.
    """
    nodes = graph.get("nodes") if isinstance(graph.get("nodes"), list) else []
    ports_by_node: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id = _node_id(node)
        data = _node_data(node)
        ports = data.get("ports") if isinstance(data.get("ports"), dict) else {}
        kind = normalize_step_type(data.get("type"), default="task")
        for direction in ("inputs", "outputs"):
            port_list = ports.get(direction)
            if not isinstance(port_list, list):
                continue
            descriptors = _generated_contract_descriptors(data, direction)
            fallback = _semantic_port_type(data, direction, kind)
            if kind == "source" and direction == "outputs":
                fallback = _sample_file_type(data) or fallback
            for port in port_list:
                if not isinstance(port, dict):
                    continue
                resolved_type, descriptor = _resolved_port_type(
                    port,
                    descriptors,
                    fallback,
                )
                port["type"] = resolved_type
                if descriptor:
                    file_format = str(descriptor.get("format") or "").strip()
                    if file_format and not str(port.get("format") or "").strip():
                        port["format"] = file_format
                    if isinstance(descriptor.get("schema"), dict) and not isinstance(port.get("schema"), dict):
                        port["schema"] = dict(descriptor["schema"])
        ports_by_node[node_id] = ports

    def port_for(node_id: str, direction: str, port_id: str) -> dict[str, Any] | None:
        ports = ports_by_node.get(node_id, {}).get(direction, [])
        return next(
            (port for port in ports if str(port.get("id") or "") == port_id),
            ports[0] if len(ports) == 1 else None,
        )

    edges = graph.get("edges") if isinstance(graph.get("edges"), list) else []
    for _ in range(max(1, len(nodes))):
        changed = False
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            source = str(edge.get("source") or "")
            target = str(edge.get("target") or "")
            source_port = port_for(
                source,
                "outputs",
                str(edge.get("sourceHandle") or edge.get("source_port") or ""),
            )
            target_port = port_for(
                target,
                "inputs",
                str(edge.get("targetHandle") or edge.get("target_port") or ""),
            )
            if source_port is None or target_port is None:
                continue
            source_type = str(source_port.get("type") or "Artifact")
            target_type = str(target_port.get("type") or "Artifact")
            source_generic = source_type.lower() in {"artifact", "artifact[]"}
            target_generic = target_type.lower() in {"artifact", "artifact[]"}
            if source_generic and not target_generic:
                source_port["type"] = target_type
                changed = True
            elif target_generic and not source_generic:
                target_port["type"] = source_type
                changed = True
        if not changed:
            break
    return graph


def normalize_reusable_pipeline_graph(graph: Any) -> dict[str, Any]:
    """Normalize React Flow graphs and compact agent snapshots to one UI shape.

    Nodes without an id are dropped; every node gets ``type``, ``label``,
    ``description`` and normalized ``ports`` in ``data``, and a position
    (default: 280 px apart on one row). Edges to unknown nodes, self-loops and
    duplicates are dropped; a missing or legacy ``output``/``input`` handle is
    replaced by the node's first port. ``updated_at`` and ``settings`` are
    kept. Generic port types are then inferred, see
    :func:`_infer_normalized_port_contracts`. Returns a new graph; the input is
    not changed.
    """
    candidate = graph if isinstance(graph, dict) else {}
    raw_nodes = candidate.get("nodes") if isinstance(candidate.get("nodes"), list) else []
    nodes: list[dict[str, Any]] = []
    ports_by_node: dict[str, dict[str, list[dict[str, Any]]]] = {}

    for index, raw in enumerate(raw_nodes):
        if not isinstance(raw, dict):
            continue
        node_id = _node_id(raw)
        if not node_id:
            continue
        has_nested_data = isinstance(raw.get("data"), dict)
        data = dict(_node_data(raw))
        kind = normalize_step_type(data.get("type"), default="task")
        template_label = str(
            data.get("template_label")
            or (data.get("template") if isinstance(data.get("template"), str) else "")
            or ""
        ).strip()
        ports = ports_for_template(
            data.get("ports") or data.get("ports_json"),
            kind,
            template_label,
        )
        position = raw.get("position") if isinstance(raw.get("position"), dict) else {}
        try:
            x = float(position.get("x", index * 280))
        except (TypeError, ValueError):
            x = float(index * 280)
        try:
            y = float(position.get("y", 120))
        except (TypeError, ValueError):
            y = 120.0
        node_data = {
            **data,
            "type": kind,
            "label": str(data.get("label") or ""),
            "description": str(data.get("description") or ""),
            "ports": ports,
        }
        node_data.pop("id", None)
        node_data.pop("position", None)
        node_data.pop("template", None)
        if template_label:
            node_data["template_label"] = template_label
        nodes.append({
            "id": node_id,
            "type": str(raw.get("type") or "custom") if has_nested_data else "custom",
            "position": {"x": x, "y": y},
            "data": node_data,
        })
        ports_by_node[node_id] = ports

    node_ids = set(ports_by_node)
    raw_edges = candidate.get("edges") if isinstance(candidate.get("edges"), list) else []
    edges: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for raw in raw_edges:
        if not isinstance(raw, dict):
            continue
        source = str(raw.get("source") or "").strip()
        target = str(raw.get("target") or "").strip()
        if not source or not target or source == target or source not in node_ids or target not in node_ids:
            continue
        source_outputs = ports_by_node[source]["outputs"]
        target_inputs = ports_by_node[target]["inputs"]
        source_handle = str(raw.get("sourceHandle") or raw.get("source_port") or "").strip()
        target_handle = str(raw.get("targetHandle") or raw.get("target_port") or "").strip()
        if source_handle == "output" and not any(port["id"] == source_handle for port in source_outputs):
            source_handle = ""
        if target_handle == "input" and not any(port["id"] == target_handle for port in target_inputs):
            target_handle = ""
        source_handle = source_handle or (str(source_outputs[0]["id"]) if source_outputs else "")
        target_handle = target_handle or (str(target_inputs[0]["id"]) if target_inputs else "")
        edge_key = (source, source_handle, target, target_handle)
        if edge_key in seen:
            continue
        seen.add(edge_key)
        edges.append({
            **raw,
            "id": str(raw.get("id") or f"e-{source}-{source_handle or 'default'}-{target}-{target_handle or 'default'}"),
            "source": source,
            "target": target,
            "sourceHandle": source_handle or None,
            "targetHandle": target_handle or None,
        })

    normalized = {
        "nodes": nodes,
        "edges": edges,
    }
    if "updated_at" in candidate:
        normalized["updated_at"] = candidate.get("updated_at")
    if isinstance(candidate.get("settings"), dict):
        normalized["settings"] = candidate["settings"]
    return _infer_normalized_port_contracts(normalized)


SUBPIPELINE_DEPTH_ERROR = (
    "Only one subpipeline level is supported. A reusable pipeline cannot contain a Subpipeline component."
)


def hydrate_reusable_file_references(graph: dict) -> dict:
    """Recover snapshot pointers lost by the old filename-only agent export.

    For each node whose generated artifact is current (a missing status counts
    as current) and not edited by the user, an entry of ``files`` or
    ``file_buckets`` is replaced when it is a file name string, or a dict
    without ``snapshot_object``, and the artifact has a file record with the
    same filename. The new entry is a dict: the old entry's keys, overwritten
    by the keys of the file record. A string entry thus becomes a copy of the
    record. Other entries are kept. The node data gets new lists, so the graph
    is changed in place, and it is returned.
    """
    for node in graph.get("nodes", []):
        data = _node_data(node)
        artifact = data.get("generated_artifact")
        artifact = artifact if isinstance(artifact, dict) else {}
        files = artifact.get("files")
        generated = {item.get("filename"): item for item in files if isinstance(item, dict)} if isinstance(files, list) else {}
        provenance = _json_object(artifact.get("provenance"))
        current = artifact.get("status", "current") == "current" and not provenance.get("user_modified")
        for key in ("files", "file_buckets"):
            if isinstance(data.get(key), list):
                recovered = []
                for item in data[key]:
                    filename = item if isinstance(item, str) else item.get('filename') if isinstance(item, dict) else None
                    missing_pointer = isinstance(item, str) or isinstance(item, dict) and not item.get('snapshot_object')
                    if current and missing_pointer and filename in generated:
                        item = {**(item if isinstance(item, dict) else {}), **generated[filename]}
                    recovered.append(item)
                data[key] = recovered
    return graph


def reusable_pipeline_nesting_error(graph: Any) -> str:
    """Check the reusable body without following references or recursive graphs.

    Returns ``SUBPIPELINE_DEPTH_ERROR`` when any node of ``graph`` is a
    Subpipeline, and an empty string otherwise.
    """
    nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    return SUBPIPELINE_DEPTH_ERROR if isinstance(nodes, list) and any(
        normalize_step_type(_node_data(node).get("type"), default="task") == "subpipeline"
        for node in nodes
    ) else ""


def derive_subpipeline_interface(graph: Any) -> dict[str, list[dict[str, Any]]]:
    """Derive a reusable pipeline's public contract from boundary components.

    Each output port of a source component becomes a public input, and each
    input port of a destination component a public output. A public port keeps
    the internal port id, prefixed with the component label when several
    boundary ports share that id, and records the internal node and port under
    ``internal``.
    """
    nodes = graph.get("nodes") if isinstance(graph, dict) and isinstance(graph.get("nodes"), list) else []

    def bindings(
        boundary_kind: str,
        boundary_port_direction: str,
    ) -> list[dict[str, Any]]:
        entries: list[tuple[str, str, dict[str, Any]]] = []
        for node in nodes:
            data = _node_data(node)
            kind = normalize_step_type(data.get("type"), default="task")
            if kind != boundary_kind:
                continue
            node_id = _node_id(node)
            ports = ports_for_template(
                data.get("ports") or data.get("ports_json"),
                kind,
                data.get("template_label"),
            )
            for port in ports[boundary_port_direction]:
                entries.append((node_id, str(data.get("label") or node_id), port))

        counts: dict[str, int] = {}
        for _node, _label, port in entries:
            port_id = str(port.get("id") or "")
            counts[port_id] = counts.get(port_id, 0) + 1

        result: list[dict[str, Any]] = []
        for index, (node_id, node_label, port) in enumerate(entries, start=1):
            internal_port_id = str(port.get("id") or f"port-{index}")
            public_id = internal_port_id
            if counts.get(internal_port_id, 0) > 1:
                public_id = f"{_public_id(node_label, node_id)}.{internal_port_id}"
            result.append({
                **dict(port),
                "id": public_id,
                "internal": {"node": node_id, "port": internal_port_id},
            })
        return result

    return {
        "inputs": bindings("source", "outputs"),
        "outputs": bindings("destination", "inputs"),
    }


def public_ports_for_interface(interface: Any) -> dict[str, list[dict[str, Any]]]:
    """Return the interface's ports without their ``internal`` binding, for the outer graph."""
    candidate = interface if isinstance(interface, dict) else {}

    def ports(direction: str) -> list[dict[str, Any]]:
        raw = candidate.get(direction)
        if not isinstance(raw, list):
            return []
        return [
            {key: value for key, value in item.items() if key != "internal"}
            for item in raw
            if isinstance(item, dict)
        ]

    return {"inputs": ports("inputs"), "outputs": ports("outputs")}


def plan_subpipeline_port_migration(
    previous_ports: Any,
    next_ports: Any,
    connected_inputs: list[str],
    connected_outputs: list[str],
    *,
    requested_inputs: Any = None,
    requested_outputs: Any = None,
) -> dict[str, Any]:
    """Plan a safe contract migration using ids first, then unambiguous semantics.

    ``previous_ports`` and ``next_ports`` are public port sets
    (``{"inputs": [...], "outputs": [...]}``) before and after a change of the
    reusable pipeline. ``connected_inputs`` and ``connected_outputs`` are the
    old port ids that the outer graph connects. ``requested_inputs`` and
    ``requested_outputs`` optionally map an old id to the new id the user
    chose. A connected port with a requested id maps to it when that new port
    exists and has a compatible type; otherwise it is a conflict, and no
    other rule is tried. A connected port without a requested id maps, in
    order, to the new port with the same id, the one new port with the same
    name, or the one compatible new port when only one port is connected.
    Each rule requires a compatible type: equal, or either one a wildcard
    (empty, ``any``, ``unknown``, ``*``). Ports that cannot be mapped become
    conflicts. Returns
    ``compatible`` (no conflicts), ``input_mapping``, ``output_mapping`` and
    ``conflicts``.
    """
    previous = previous_ports if isinstance(previous_ports, dict) else {}
    following = next_ports if isinstance(next_ports, dict) else {}

    def compatible(left: Any, right: Any) -> bool:
        left_type = str(left or "").strip().lower()
        right_type = str(right or "").strip().lower()
        wildcard = {"", "any", "unknown", "*"}
        return left_type in wildcard or right_type in wildcard or left_type == right_type

    def direction_plan(
        direction: str,
        connected: list[str],
        requested: Any,
    ) -> tuple[dict[str, str], list[dict[str, Any]]]:
        old_ports = [port for port in previous.get(direction, []) if isinstance(port, dict)]
        new_ports = [port for port in following.get(direction, []) if isinstance(port, dict)]
        old_by_id = {str(port.get("id") or ""): port for port in old_ports}
        new_by_id = {str(port.get("id") or ""): port for port in new_ports}
        requested_map = requested if isinstance(requested, dict) else {}
        mapping: dict[str, str] = {}
        conflicts: list[dict[str, Any]] = []

        for old_id in dict.fromkeys(str(value or "").strip() for value in connected):
            if not old_id:
                continue
            old_port = old_by_id.get(old_id, {"id": old_id, "name": old_id, "type": "any"})
            requested_id = str(requested_map.get(old_id) or "").strip()
            if requested_id:
                target = new_by_id.get(requested_id)
                if target and compatible(old_port.get("type"), target.get("type")):
                    mapping[old_id] = requested_id
                    continue
                conflicts.append({
                    "direction": direction,
                    "port": old_id,
                    "reason": "The requested target port is missing or type-incompatible.",
                    "candidates": list(new_by_id),
                })
                continue

            same_id = new_by_id.get(old_id)
            if same_id and compatible(old_port.get("type"), same_id.get("type")):
                mapping[old_id] = old_id
                continue

            old_name = str(old_port.get("name") or old_id).strip().lower()
            semantic_matches = [
                port for port in new_ports
                if str(port.get("name") or port.get("id") or "").strip().lower() == old_name
                and compatible(old_port.get("type"), port.get("type"))
            ]
            if len(semantic_matches) == 1:
                mapping[old_id] = str(semantic_matches[0].get("id") or "")
                continue

            compatible_targets = [
                port for port in new_ports
                if compatible(old_port.get("type"), port.get("type"))
            ]
            if len(compatible_targets) == 1 and len(set(connected)) == 1:
                mapping[old_id] = str(compatible_targets[0].get("id") or "")
                continue

            conflicts.append({
                "direction": direction,
                "port": old_id,
                "reason": "No unambiguous compatible target port exists.",
                "candidates": [
                    {
                        "id": str(port.get("id") or ""),
                        "name": str(port.get("name") or port.get("id") or ""),
                        "type": str(port.get("type") or "any"),
                    }
                    for port in compatible_targets
                ],
            })
        return mapping, conflicts

    input_mapping, input_conflicts = direction_plan("inputs", connected_inputs, requested_inputs)
    output_mapping, output_conflicts = direction_plan("outputs", connected_outputs, requested_outputs)
    conflicts = input_conflicts + output_conflicts
    return {
        "compatible": not conflicts,
        "input_mapping": input_mapping,
        "output_mapping": output_mapping,
        "conflicts": conflicts,
    }


def subpipeline_reference(value: Any) -> dict[str, str]:
    """Return the stripped reference fields of a subpipeline definition (empty strings when absent)."""
    candidate = value if isinstance(value, dict) else {}
    reference = candidate.get("reference")
    reference = reference if isinstance(reference, dict) else {}
    return {
        "pipeline_uid": str(reference.get("pipeline_uid") or "").strip(),
        "pipeline_name": str(reference.get("pipeline_name") or "").strip(),
        "version_uid": str(reference.get("version_uid") or "").strip(),
        "version_name": str(reference.get("version_name") or "").strip(),
    }


def persisted_subpipeline_definition(value: Any) -> dict[str, Any]:
    """Persist only a reference for v2 nodes while keeping v1 graphs migratable.

    Returns a copy without ``resolved_graph``. With a ``pipeline_uid`` the
    embedded ``graph`` is dropped and ``version`` is 2; without one an embedded
    graph is kept with ``version`` 1; otherwise ``version`` is 2.
    """
    candidate = dict(value) if isinstance(value, dict) else {}
    candidate.pop("resolved_graph", None)
    reference = subpipeline_reference(candidate)
    if reference["pipeline_uid"]:
        candidate.pop("graph", None)
        candidate["version"] = 2
    elif isinstance(candidate.get("graph"), dict):
        # A legacy embedded graph is retained only so the inspector can convert it
        # into a separately saved reusable pipeline without losing user work.
        candidate["version"] = 1
    else:
        candidate["version"] = 2
    return candidate
