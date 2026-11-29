"""Lookup of deterministic node generators by node definition.

A step's ``definition_id`` is resolved through the node-definition registry
to the generator name in its runtime section. The module-level registry is
created with no generators.
"""
from __future__ import annotations

from typing import Any

from node_definitions import get_node_definition_registry

from .base import GeneratedRuntimeArtifacts, NodeGenerator


class GeneratorRegistry:
    """Resolve deterministic node generators from node-definition manifests."""

    def __init__(self, generators: dict[str, NodeGenerator] | None = None):
        self._generators: dict[str, NodeGenerator] = generators or {}

    def get(self, generator_name: str) -> NodeGenerator | None:
        """Return the generator with this name, or None."""
        return self._generators.get(str(generator_name or "").strip())

    def generator_for_step(self, step: dict[str, Any]) -> NodeGenerator | None:
        """Return the generator for the step's node definition, or None if there is none."""
        definition_id = str(step.get("definition_id") or "").strip()
        if not definition_id:
            return None
        definition = get_node_definition_registry().get(definition_id)
        if definition is None:
            return None
        return self.get(definition.runtime.generator)

    def generate(
        self,
        step: dict[str, Any],
        graph: dict[str, Any] | None = None,
    ) -> GeneratedRuntimeArtifacts:
        """Generate artifacts for ``step``; raises ValueError when no generator matches."""
        generator = self.generator_for_step(step)
        if generator is None:
            definition_id = str(step.get("definition_id") or "").strip()
            raise ValueError(
                f"No deterministic generator is registered for {definition_id!r}."
            )
        return generator.generate(step, graph)


_registry = GeneratorRegistry()


def generate_runtime_artifacts(
    step: dict[str, Any],
    graph: dict[str, Any] | None = None,
) -> GeneratedRuntimeArtifacts:
    """Generate artifacts with the module-level registry (see GeneratorRegistry.generate)."""
    return _registry.generate(step, graph)
