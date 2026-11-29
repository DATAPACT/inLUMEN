"""Identity of a node's configuration, used to tell whether generated code is still current.

A node's generated code package records a configuration hash. When the node's
definition, implementation plan, generator or contract version changes, the
hash changes and the package is marked stale (see
``instance.definition_data_from_properties``). The codegen context and the
backend API use these helpers.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..model_plans import resolve_implementation_plan


def implementation_plan_from_data(data: Any) -> dict[str, Any]:
    """Return the canonical model implementation plan from a node payload.

    The plan comes from ``implementation``, or else from
    ``param.model_plan`` (``param`` may also be given as ``param_json`` text),
    and is resolved with ``model_plans.resolve_implementation_plan``. Returns
    an empty dict when the node has neither.
    """
    if not isinstance(data, dict):
        return {}

    implementation = data.get("implementation")
    if isinstance(implementation, dict) and implementation:
        return resolve_implementation_plan(
            implementation,
            label=str(data.get("label") or ""),
            description=str(data.get("description") or ""),
            ports=data.get("ports"),
        )

    parameters = data.get("param")
    if not isinstance(parameters, dict):
        raw_parameters = data.get("param_json")
        try:
            parameters = (
                json.loads(raw_parameters)
                if isinstance(raw_parameters, str)
                else {}
            )
        except (TypeError, ValueError):
            parameters = {}

    if isinstance(parameters, dict):
        model_plan = parameters.get("model_plan")
        if isinstance(model_plan, dict) and model_plan:
            return resolve_implementation_plan(
                model_plan,
                label=str(data.get("label") or ""),
                description=str(data.get("description") or ""),
                ports=data.get("ports"),
            )
    return {}


def configuration_definition_id(
    data: Any,
    *,
    flow_id: str = "",
) -> str:
    """Provide a stable configuration identity for catalog and dynamic nodes.

    Returns the node's ``definition_id`` when it has one. Otherwise returns
    ``inlumen.dynamic-step.<id>``, where the id is ``flow_id`` or the payload's
    ``flow_id`` or ``id``, or ``inlumen.dynamic-step`` when there is no id.
    """
    payload = data if isinstance(data, dict) else {}
    definition_id = str(payload.get("definition_id") or "").strip()
    if definition_id:
        return definition_id

    dynamic_flow_id = str(
        flow_id
        or payload.get("flow_id")
        or payload.get("id")
        or ""
    ).strip()
    return (
        f"inlumen.dynamic-step.{dynamic_flow_id}"
        if dynamic_flow_id
        else "inlumen.dynamic-step"
    )


def configuration_hash(
    *,
    definition_id: str,
    definition_version: int,
    implementation: dict[str, Any],
    generator: str,
    generator_version: str,
    contract_version: str,
) -> str:
    """Return ``sha256:<hex>`` of the canonical JSON of these fields.

    The JSON has sorted keys and no spaces, so equal inputs always give the
    same hash.
    """
    canonical = json.dumps(
        {
            "contract_version": str(contract_version),
            "definition_id": str(definition_id),
            "definition_version": int(definition_version),
            "generator": str(generator),
            "generator_version": str(generator_version),
            "implementation": implementation,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
