"""The registry of node definitions, loaded from the JSON manifests in ``manifests/``.

The backend serves the registry at ``/api/node-definitions``
(``backend/node_definitions``).
"""

from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Iterable

from .schema import NodeDefinition, NodeDefinitionValidationError


DEFAULT_MANIFEST_DIR = Path(__file__).resolve().parent / "manifests"


class NodeDefinitionRegistry:
    """Loads and validates versioned node definitions from JSON manifests.

    Every ``*.json`` file in ``manifest_dir`` must hold a ``definitions``
    array. The constructor reads them all and raises
    :class:`NodeDefinitionValidationError` when the directory is missing or
    has no manifest, a file is not valid JSON, a definition is invalid, or an
    id repeats. The files are not read again later.
    """

    def __init__(self, manifest_dir: Path | str = DEFAULT_MANIFEST_DIR):
        self.manifest_dir = Path(manifest_dir)
        self._definitions = self._load()

    def _load(self) -> dict[str, NodeDefinition]:
        if not self.manifest_dir.is_dir():
            raise NodeDefinitionValidationError(
                f"node definition manifest directory not found: {self.manifest_dir}"
            )

        definitions: dict[str, NodeDefinition] = {}
        manifest_paths = sorted(self.manifest_dir.glob("*.json"))
        if not manifest_paths:
            raise NodeDefinitionValidationError(
                f"no node definition manifests found in {self.manifest_dir}"
            )

        for manifest_path in manifest_paths:
            try:
                payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise NodeDefinitionValidationError(
                    f"invalid JSON in {manifest_path.name}: {exc}"
                ) from exc

            raw_definitions = (
                payload.get("definitions")
                if isinstance(payload, dict)
                else None
            )
            if not isinstance(raw_definitions, list):
                raise NodeDefinitionValidationError(
                    f"{manifest_path.name} must contain a definitions array"
                )

            for raw_definition in raw_definitions:
                try:
                    definition = NodeDefinition.from_dict(raw_definition)
                except NodeDefinitionValidationError as exc:
                    raise NodeDefinitionValidationError(
                        f"{manifest_path.name}: {exc}"
                    ) from exc
                if definition.id in definitions:
                    raise NodeDefinitionValidationError(
                        f"duplicate node definition id: {definition.id}"
                    )
                definitions[definition.id] = definition

        return definitions

    def get(self, definition_id: str) -> NodeDefinition | None:
        """The definition with this id (surrounding spaces ignored), or None."""
        return self._definitions.get(str(definition_id or "").strip())

    def list(self, *, include_disabled: bool = False) -> list[NodeDefinition]:
        """The enabled definitions (all with ``include_disabled``) in palette order.

        Sorted by palette order, then family, then palette label (case
        ignored).
        """
        definitions: Iterable[NodeDefinition] = self._definitions.values()
        if not include_disabled:
            definitions = (definition for definition in definitions if definition.enabled)
        return sorted(
            definitions,
            key=lambda definition: (
                definition.palette.order,
                definition.family,
                definition.palette.label.lower(),
            ),
        )

    def response_payload(self, *, include_disabled: bool = False) -> dict:
        """The API response: ``schema_version`` 1 and the definitions of :meth:`list` as dicts."""
        return {
            "schema_version": 1,
            "definitions": [
                definition.to_dict()
                for definition in self.list(include_disabled=include_disabled)
            ],
        }


_registry: NodeDefinitionRegistry | None = None
_registry_lock = Lock()


def get_node_definition_registry() -> NodeDefinitionRegistry:
    """Return the process-wide registry of the bundled manifests, loading it on first use.

    Loading is guarded by a lock, so concurrent first calls load once.
    """
    global _registry
    if _registry is None:
        with _registry_lock:
            if _registry is None:
                _registry = NodeDefinitionRegistry()
    return _registry
