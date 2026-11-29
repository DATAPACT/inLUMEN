"""Authoritative registry for platform-owned pipeline boundary connectors.

A connector is the template of a source or destination STEP (``file``,
``database``, ``rest api`` and so on). ``CONNECTOR_DEFINITIONS`` lists, per step
type, the parameters each built-in connector needs. A template of the form
``plugin:<id>`` is looked up in the installed plugins instead (see
:mod:`inlumen.contracts.plugins`). Graph validation, the design tools and the
backend deployment export use these functions.
"""

from __future__ import annotations

from typing import Any


CONNECTOR_DEFINITIONS: dict[str, dict[str, dict[str, Any]]] = {
    "source": {
        "custom": {"required": (), "requires_attached_files": True},
        "file": {"required": (), "requires_attached_files": True},
        "folder": {"required": (), "requires_attached_files": True},
        "user upload": {"required": (), "requires_attached_files": True},
        "database": {"required": ("connection_url", "query")},
        "object storage": {"required": ("bucket",)},
        "rest api": {"required": ("url",)},
    },
    "destination": {
        "custom": {"required": ()},
        "file": {"required": ("filename",)},
        "folder": {"required": ()},
        # Read-only compatibility aliases for existing v1 pipelines. New
        # designs use File or Folder from the palette.
        "file output": {"required": ()},
        "folder output": {"required": ()},
        "json output": {"required": ()},
        "structured json": {"required": ()},
        "structured object": {"required": ()},
        "object storage": {"required": ("bucket",)},
        "rest api": {"required": ("url",)},
    },
}


def normalize_connector_template(value: object) -> str:
    """Lower-case a template label and collapse its whitespace; empty means ``custom``."""
    return " ".join(str(value or "custom").strip().lower().split()) or "custom"


def _plugin_definition(kind: str, template: object, parameters: Any = None) -> dict[str, Any] | None:
    """Connector definition derived from an installed plugin manifest."""
    from .plugins import plugin_manifest_for_template, required_parameter_names

    manifest = plugin_manifest_for_template(template)
    if manifest is None:
        return None
    if manifest["step_type"] != kind:
        raise ValueError(
            f"Plugin {manifest['name']!r} is a {manifest['step_type']} plugin and "
            f"cannot be used as a {kind}."
        )
    values = parameters if isinstance(parameters, dict) else {}
    return {
        "required": tuple(required_parameter_names(manifest, values.get("operation"))),
        "requires_attached_files": False,
        "plugin": manifest,
    }


def connector_definition(step_type: object, template: object) -> dict[str, Any] | None:
    """Return the connector definition for a ``source`` or ``destination`` template.

    The definition holds ``required`` (parameter names) and, for some sources,
    ``requires_attached_files``. Plugin definitions also hold the ``plugin``
    manifest and list the required parameters of the plugin's default
    operation. Returns None for an unknown template, a plugin that is not
    installed, or a plugin of another step type.
    """
    kind = str(step_type or "").strip().lower()
    from .plugins import is_plugin_template

    if is_plugin_template(template):
        try:
            return _plugin_definition(kind, template)
        except ValueError:
            return None
    return CONNECTOR_DEFINITIONS.get(kind, {}).get(normalize_connector_template(template))


def require_supported_connector(step_type: object, template: object) -> None:
    """Raise ``ValueError`` when ``template`` is not a connector for ``step_type``.

    Step types other than ``source`` and ``destination`` are accepted without a
    check. For a plugin template, raises ``PluginNotInstalled`` (a
    ``ValueError``) when the plugin is not installed, and ``ValueError`` when it
    belongs to another step type. Otherwise the message lists the available
    connectors.
    """
    kind = str(step_type or "").strip().lower()
    from .plugins import is_plugin_template

    if is_plugin_template(template):
        # Raises PluginNotInstalled / ValueError with an actionable message.
        _plugin_definition(kind, template)
        return
    if kind not in CONNECTOR_DEFINITIONS:
        return
    connector = normalize_connector_template(template)
    if connector in CONNECTOR_DEFINITIONS[kind]:
        return
    available = ", ".join(
        name.title() for name in sorted(CONNECTOR_DEFINITIONS[kind])
    )
    raise ValueError(
        f"{template or 'Custom'} is not a registered managed {kind} connector. "
        f"Available connectors: {available}."
    )


def missing_connector_parameters(
    step_type: object,
    template: object,
    parameters: Any,
) -> list[str]:
    """Return the required connector parameters that are missing or blank in ``parameters``.

    For a plugin, the required names come from the operation named by
    ``parameters["operation"]`` (the default operation when absent). An unknown
    template, a plugin that is not installed, or an unknown operation gives an
    empty list; :func:`require_supported_connector` reports those cases.
    """
    from .plugins import is_plugin_template

    if is_plugin_template(template):
        try:
            definition = _plugin_definition(
                str(step_type or "").strip().lower(), template, parameters
            ) or {}
        except ValueError:
            definition = {}
    else:
        definition = connector_definition(step_type, template) or {}
    values = parameters if isinstance(parameters, dict) else {}
    return [
        name
        for name in definition.get("required", ())
        if values.get(name) is None or not str(values.get(name)).strip()
    ]
