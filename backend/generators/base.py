"""Data types shared by the deterministic node generators.

A generator turns one pipeline step into runtime files (a Dockerfile and its
build context) plus a manifest. registry.py looks generators up and routes.py
and export/deployment_agents.py consume the result types defined here.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from typing import Any, Protocol


DEFAULT_IMAGE_REGISTRY = "ghcr.io"


def node_image_reference(flow_id: str, configuration_hash: str, *, prefix: str) -> str:
    """Build the container image reference for a generated node.

    The registry comes from ``INLUMEN_IMAGE_REGISTRY`` (default ``ghcr.io``);
    the tag is the first 12 hex digits of the SHA-256 configuration hash.
    Raises ValueError for a registry with a URL scheme, an empty normalized
    flow id or prefix, or a hash that is not 64 hex digits.
    """
    registry = (
        os.getenv("INLUMEN_IMAGE_REGISTRY", "").strip().rstrip("/")
        or DEFAULT_IMAGE_REGISTRY
    )
    if "://" in registry:
        raise ValueError("INLUMEN_IMAGE_REGISTRY must not include a URL scheme.")

    normalized_flow_id = re.sub(r"[^a-z0-9._-]+", "-", flow_id.lower()).strip(
        "-._"
    )
    if not normalized_flow_id:
        raise ValueError(f"{prefix} image generation requires a valid flow_id.")

    hash_value = configuration_hash.removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", hash_value):
        raise ValueError(
            f"{prefix} image generation requires a SHA-256 configuration hash."
        )
    normalized_prefix = re.sub(r"[^a-z0-9._-]+", "-", prefix.lower()).strip("-._")
    if not normalized_prefix:
        raise ValueError("Image prefix must be valid.")
    return f"{registry}/inlumen/{normalized_prefix}-{normalized_flow_id}:{hash_value[:12]}"


@dataclass(frozen=True)
class GeneratedFile:
    """One generated text file of a node's build context."""

    filename: str
    content: str
    content_type: str = "text/plain"

    def to_dict(self) -> dict[str, Any]:
        """Return the fields as a plain dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class GeneratedRuntimeArtifacts:
    """The files, image reference and manifest generated for one step."""

    flow_id: str
    definition_id: str
    definition_version: int
    generator: str
    generator_version: str
    configuration_hash: str
    image_reference: str
    entrypoint: tuple[str, ...]
    files: tuple[GeneratedFile, ...]
    manifest: dict[str, Any]

    def to_dict(self, *, include_content: bool = True) -> dict[str, Any]:
        """Return a JSON-ready dictionary; without content, files keep only name and type."""
        files = [generated_file.to_dict() for generated_file in self.files]
        if not include_content:
            files = [
                {
                    "filename": generated_file["filename"],
                    "content_type": generated_file["content_type"],
                }
                for generated_file in files
            ]
        return {
            "flow_id": self.flow_id,
            "definition_id": self.definition_id,
            "definition_version": self.definition_version,
            "generator": self.generator,
            "generator_version": self.generator_version,
            "configuration_hash": self.configuration_hash,
            "image_reference": self.image_reference,
            "entrypoint": list(self.entrypoint),
            "data_contract": self.manifest.get("data_contract", {}),
            "files": files,
            "manifest": self.manifest,
        }

    def dockerfile_artifact(self) -> dict[str, Any]:
        """Return the Dockerfile entry in the shape used by deployment export.

        Raises StopIteration when no file name starts with ``Dockerfile.`` and
        KeyError when the manifest has no ``build`` section.
        """
        dockerfile = next(
            generated_file
            for generated_file in self.files
            if generated_file.filename.startswith("Dockerfile.")
        )
        return {
            "dockerfile_filename": dockerfile.filename,
            "content": dockerfile.content,
            "flow_id": self.flow_id,
            "image": self.image_reference,
            "command": list(self.entrypoint),
            "files": self.manifest["build"]["context_files"],
            "generator": self.generator,
            "configuration_hash": self.configuration_hash,
            "build_manifest": self.manifest["build"]["manifest_filename"],
        }


class NodeGenerator(Protocol):
    """Interface of a deterministic generator for one node definition."""

    name: str
    version: str

    def generate(
        self,
        step: dict[str, Any],
        graph: dict[str, Any] | None = None,
    ) -> GeneratedRuntimeArtifacts:
        """Generate the runtime artifacts for ``step`` within ``graph``."""
        ...
