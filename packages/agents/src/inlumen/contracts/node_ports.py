"""Input and output ports of pipeline nodes: defaults and normalization.

A node's ports are ``{"inputs": [...], "outputs": [...]}``; each port has an
``id``, ``name``, ``type``, ``required`` and ``description``, and optionally a
``format`` and a ``schema``. Each step kind has default ports
(``DEFAULT_NODE_PORTS``); Flow templates (``FLOW_TEMPLATE_PORTS``) and
installed plugins can declare their own. STEPs store the ports as JSON text in
``ports_json``. The graph records, graph validation, reusable pipelines, the
design tools and the backend use these functions.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .step_types import normalize_step_type

# The public names of this module, see the Stability section of the README.
__all__ = [
    "normalize_node_ports",
    "ports_for_template",
    "ports_json",
]


DEFAULT_NODE_PORTS = {
    "source": {"inputs": [], "outputs": [{"id": "data", "name": "data", "type": "any", "required": True, "description": "Source data."}]},
    "task": {
        "inputs": [{"id": "input", "name": "input", "type": "any", "required": True, "description": "Task input."}],
        "outputs": [{"id": "output", "name": "output", "type": "any", "required": True, "description": "Task output."}],
    },
    "destination": {"inputs": [{"id": "data", "name": "data", "type": "any", "required": True, "description": "Data to deliver."}], "outputs": []},
    "flow": {
        "inputs": [{"id": "input", "name": "input", "type": "any", "required": True, "description": "Flow input."}],
        "outputs": [{"id": "output", "name": "output", "type": "any", "required": True, "description": "Flow output."}],
    },
    "subpipeline": {
        "inputs": [{"id": "input", "name": "input", "type": "any", "required": True, "description": "Nested pipeline input."}],
        "outputs": [{"id": "output", "name": "output", "type": "any", "required": True, "description": "Nested pipeline output."}],
    },
}


FLOW_TEMPLATE_PORTS = {
    "condition": {
        "inputs": [
            {
                "id": "value",
                "name": "value",
                "type": "any",
                "required": True,
                "description": "Value evaluated by the condition.",
            }
        ],
        "outputs": [
            {
                "id": "when_true",
                "name": "when_true",
                "type": "any",
                "required": True,
                "description": "Value routed when the condition is true.",
            },
            {
                "id": "when_false",
                "name": "when_false",
                "type": "any",
                "required": False,
                "description": "Value routed when the condition is false.",
            },
        ],
    },
    "collect": {
        "inputs": [
            {
                "id": "item",
                "name": "item",
                "type": "any",
                "required": True,
                "description": "One per-item result of the Parallel Map this Collect closes.",
            }
        ],
        "outputs": [
            {
                "id": "items",
                "name": "items",
                "type": "any[]",
                "required": True,
                "description": "Every per-item result, gathered into one collection.",
            }
        ],
    },
    "parallel map": {
        "inputs": [
            {
                "id": "items",
                "name": "items",
                "type": "any[]",
                "required": True,
                "description": "Items to process concurrently.",
            }
        ],
        "outputs": [
            {
                "id": "item",
                "name": "item",
                "type": "any",
                "required": True,
                "description": "One item supplied to the mapped branch.",
            }
        ],
    },
}


def _copy_ports(ports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(port) for port in ports]


def _port_id(value: Any, fallback: str) -> str:
    normalized = re.sub(r"[^a-z0-9_.-]+", "-", str(value or "").strip().lower())
    return normalized.strip("-") or fallback


def _normalize_port_list(value: Any, fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # A non-list value gives a copy of the fallback ports. Ids are made path
    # safe and unique ("-2", "-3", ... on repeats); non-dict entries are skipped.
    if not isinstance(value, list):
        return _copy_ports(fallback)
    normalized: list[dict[str, Any]] = []
    used: set[str] = set()
    for index, entry in enumerate(value, start=1):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("label") or entry.get("id") or "").strip()
        base_id = _port_id(entry.get("id") or name, f"port-{index}")
        port_id = base_id
        suffix = 2
        while port_id in used:
            port_id = f"{base_id}-{suffix}"
            suffix += 1
        used.add(port_id)
        port = {
            "id": port_id,
            "name": name or port_id,
            "type": str(entry.get("type") or entry.get("data_type") or "any").strip() or "any",
            "required": entry.get("required") if isinstance(entry.get("required"), bool) else True,
            "description": str(entry.get("description") or "").strip(),
        }
        port_format = str(entry.get("format") or "").strip()
        if port_format:
            port["format"] = port_format
        if isinstance(entry.get("schema"), dict):
            port["schema"] = dict(entry["schema"])
        normalized.append(port)
    return normalized


def normalize_node_ports(value: Any, step_type: object) -> dict[str, list[dict[str, Any]]]:
    """Return a node's ports in the canonical shape.

    ``value`` is a ports dict or its JSON text. A direction whose value is not
    a list gets the default ports of the step kind. Port ids are lower-cased,
    made path safe and unique; ``type`` defaults to ``any`` and ``required``
    to True. A source never has inputs and a destination never has outputs.
    The result holds new dicts; ``value`` is not changed.
    """
    kind = normalize_step_type(step_type)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = {}
    candidate = value if isinstance(value, dict) else {}
    defaults = DEFAULT_NODE_PORTS[kind]
    return {
        "inputs": []
        if kind == "source"
        else _normalize_port_list(candidate.get("inputs"), defaults["inputs"]),
        "outputs": []
        if kind == "destination"
        else _normalize_port_list(candidate.get("outputs"), defaults["outputs"]),
    }


def ports_json(value: Any, step_type: object) -> str:
    """Return :func:`normalize_node_ports` as JSON text with sorted keys, for ``ports_json``."""
    return json.dumps(
        normalize_node_ports(value, step_type),
        ensure_ascii=False,
        sort_keys=True,
    )


def ports_for_template(
    value: Any,
    step_type: object,
    template_label: object = "",
) -> dict[str, list[dict[str, Any]]]:
    """Like :func:`normalize_node_ports`, with template-specific defaults when ``value`` is None.

    A Flow node with a known template (``condition``, ``collect``,
    ``parallel map``) gets that template's ports. A ``plugin:<id>`` template
    gets the ports of the installed plugin when it is of the same step kind.
    Other cases fall back to the defaults of the step kind.
    """
    kind = normalize_step_type(step_type)
    template_key = str(template_label or "").strip().lower()
    if value is None and kind == "flow" and template_key in FLOW_TEMPLATE_PORTS:
        value = FLOW_TEMPLATE_PORTS[template_key]
    if value is None and template_key.startswith("plugin:"):
        value = _plugin_template_ports(template_label, kind)
    return normalize_node_ports(value, kind)


def _plugin_template_ports(template_label: object, kind: str) -> dict[str, Any] | None:
    """Default ports declared by an installed plugin; None falls back to defaults."""
    try:
        from .plugins import plugin_manifest_for_template, plugin_ports

        manifest = plugin_manifest_for_template(template_label, required=False)
    except Exception:
        return None
    if not manifest or manifest.get("step_type") != kind:
        return None
    return plugin_ports(manifest)


def ports_json_for_template(value: Any, step_type: object, template_label: object = "") -> str:
    """Return :func:`ports_for_template` as JSON text with sorted keys."""
    return json.dumps(
        ports_for_template(value, step_type, template_label),
        ensure_ascii=False,
        sort_keys=True,
    )


def default_input_port_id(step_type: object, template_label: object = "") -> str:
    """Id of the first default input port for this kind and template, or ``""`` when there is none."""
    inputs = ports_for_template(None, step_type, template_label)["inputs"]
    return inputs[0]["id"] if inputs else ""


def default_output_port_id(step_type: object, template_label: object = "") -> str:
    """Id of the first default output port for this kind and template, or ``""`` when there is none."""
    outputs = ports_for_template(None, step_type, template_label)["outputs"]
    return outputs[0]["id"] if outputs else ""
