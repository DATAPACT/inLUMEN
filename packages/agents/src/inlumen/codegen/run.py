"""Generate Task packages for a pipeline: the entry point for other programs.

    from inlumen.codegen.run import generate, http_model
    from inlumen.codegen.sandbox import DockerSandbox

    result = await generate(
        design_result.graph,                      # a canvas graph
        model=http_model("openai/gpt-5.2-codex", base_url="https://openrouter.ai/api/v1",
                         api_key=key, provider="openrouter"),
        sandbox=DockerSandbox(),                  # default NoSandbox(): static checks only
        files="data/",                            # attached files, for samples and validation
    )
    result.accepted          # the integration validation passed
    result.packages          # {flow_id: {filename: content}}: one Task package per step
    result.requests          # one record per model request (tokens, cost, latency)

It runs the same planning, generation, repair and validation as the inLUMEN
codegen service. The service adds jobs, storage and authentication around it.
"""
from __future__ import annotations

import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from inlumen.contracts import package_version

from .context import Sampler, directory_sampler, pipeline_context
from .generator import generate_pipeline_script_bundles
from .llm import HttpModelClient
from .model import EventSink, ModelClient, use_events, use_model
from .sandbox import DockerSandbox, NoSandbox, Sandbox, use_sandbox
from .schemas import (
    GeneratePipelineScriptsRequest,
    GeneratePipelineScriptsResponse,
    GenerationOptions,
    LLMConfig,
    PipelineGenerationRun,
)

__all__ = [
    "CodegenResult",
    "DockerSandbox",
    "ModelClient",
    "NoSandbox",
    "generate",
    "http_model",
]


# What the inLUMEN app asks for (backend `_build_pipeline_codegen_payload`): run the
# whole pipeline on sample inputs when a sandbox is available. The deterministic
# fallback stays off, so a result measures the model.
APP_DEFAULTS: dict[str, Any] = {
    "allow_deterministic_fallback": False,
    "validation_mode": "pipeline_sample",
    "include_sample_data": True,
}


def unparse_is_portable() -> bool:
    """Whether this interpreter's ``ast.unparse`` writes code Python 3.11 can parse.

    The compiler rebuilds generated code with ``ast.unparse``. Some Python 3.12
    releases render nested quotes in f-strings with the PEP 701 syntax, which
    the 3.11 runtime the code targets rejects.
    """
    import ast

    return ast.unparse(ast.parse("f\"{d['k']}\"")) == "f\"{d['k']}\""


def http_model(
    model: str,
    *,
    base_url: str,
    api_key: str,
    provider: str = "openai",
    **config: Any,
) -> HttpModelClient:
    """A model behind an OpenAI-compatible endpoint (chat completions or Responses API).

    ``provider="openrouter"`` adds OpenRouter's headers and records its
    reported cost. Other ``LLMConfig`` fields (``timeout_seconds``,
    ``max_output_tokens``, ``api_format``, ``openrouter_provider_only``, …)
    pass through. Raises ``pydantic.ValidationError`` for a configuration
    that ``LLMConfig`` rejects. No request is made until generation starts.
    """
    return HttpModelClient(LLMConfig(
        provider=provider, model=model, base_url=base_url, api_key=api_key, **config,
    ))


@dataclass
class CodegenResult:
    """The outcome of one generation run.

    ``requests`` holds one ``model_request`` event per model request, in
    order; ``package_version`` is the version of ``inlumen-agents`` that
    produced the result.
    """

    response: GeneratePipelineScriptsResponse  # everything the service returns
    requests: list[dict[str, Any]] = field(default_factory=list)
    package_version: str = ""

    @property
    def accepted(self) -> bool:
        """The generated pipeline passed integration validation."""
        return self.response.integration_validation.status == "valid"

    @property
    def validation(self) -> dict[str, Any]:
        """The integration validation report as JSON: status, checks, errors, warnings."""
        return self.response.integration_validation.model_dump(mode="json")

    @property
    def packages(self) -> dict[str, dict[str, str]]:
        """One Task package per step: ``{flow_id: {filename: content}}``."""
        return {
            node.flow_id: {item.filename: item.content for item in node.generated_artifact.files}
            for node in self.response.nodes
        }

    @property
    def usage(self) -> dict[str, Any]:
        """Totals over ``requests``: count, prompt and completion tokens, cost in USD.

        A value a provider did not report counts as 0.
        """
        return {
            "requests": len(self.requests),
            "prompt_tokens": sum(r.get("prompt_tokens") or 0 for r in self.requests),
            "completion_tokens": sum(r.get("completion_tokens") or 0 for r in self.requests),
            "cost_usd": sum(r.get("cost_usd") or 0 for r in self.requests),
        }

    def write_packages(self, directory: str | Path) -> list[Path]:
        """Write each step's package to ``directory/<flow_id>/``; returns the files written.

        Creates folders as needed and overwrites existing files. Raises
        ``ValueError`` when a filename would land outside ``directory``.
        """
        root = Path(directory)
        written = []
        for flow_id, files in self.packages.items():
            for filename, content in files.items():
                path = (root / flow_id / filename).resolve()
                if root.resolve() not in path.parents:
                    raise ValueError(f"Generated filename escapes the package folder: {filename}")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                written.append(path)
        return written


async def generate(
    graph: Mapping[str, Any],
    *,
    model: ModelClient | LLMConfig,
    sandbox: Sandbox | None = None,
    files: str | Path | Sampler | None = None,
    instruction: str = "",
    runtime: Mapping[str, Any] | None = None,
    options: GenerationOptions | Mapping[str, Any] | None = None,
    events: EventSink | None = None,
    progress: Callable[[PipelineGenerationRun], Awaitable[None] | None] | None = None,
) -> CodegenResult:
    """Generate and validate Task packages for a canvas ``graph``.

    ``model`` is a :class:`ModelClient` (see :func:`http_model`) or an
    ``LLMConfig``. ``sandbox`` defaults to :class:`NoSandbox`; pass
    :class:`DockerSandbox` to execute the pipeline on sample inputs.
    ``files`` is a folder holding attached files (``<folder>/<flow_id>/<name>``
    or ``<folder>/<name>``) or a sampler. ``runtime`` overrides the runtime
    constraints, e.g. ``{"allowed_packages": [...], "network_allowed": False}``
    for a fixed target environment.

    ``options`` default to what the inLUMEN app sends (:data:`APP_DEFAULTS`:
    sample-run validation, no deterministic fallback, so results measure the
    model); fields set in ``options`` take precedence. A non-empty
    ``instruction`` replaces ``options.user_instruction``.

    ``events`` receives each model request event as it happens (the same
    events end up in :attr:`CodegenResult.requests`); ``progress`` receives
    the run record as it changes. Raises ``RuntimeError`` on a Python whose
    ``ast.unparse`` writes f-strings Python 3.11 cannot parse (see
    :func:`unparse_is_portable`).
    """
    if not unparse_is_portable():
        raise RuntimeError(
            f"Python {sys.version.split()[0]} writes f-strings that the generated code's "
            "Python 3.11 runtime cannot parse; use Python 3.11 or a newer 3.12 (3.12.12 works)."
        )
    sampler = directory_sampler(files) if isinstance(files, (str, Path)) else files
    context = pipeline_context(dict(graph), sample=sampler)
    context["runtime_constraints"].update(runtime or {})
    # Fields a caller set explicitly win over the app's defaults, whether
    # `options` is a dict or a GenerationOptions.
    explicit = (options.model_dump(exclude_unset=True) if isinstance(options, GenerationOptions)
                else dict(options or {}))
    resolved_options = GenerationOptions(**{**APP_DEFAULTS, **explicit})
    if instruction:
        resolved_options.user_instruction = instruction
    resolved_options.persist = False

    # A client that is not an HttpModelClient has no LLMConfig; a placeholder
    # config carries its name, and the client installed with use_model below
    # receives the requests.
    if isinstance(model, LLMConfig):
        client: ModelClient = HttpModelClient(model)
        llm_config = model
    else:
        client = model
        llm_config = model.config if isinstance(model, HttpModelClient) else LLMConfig(
            provider="custom", model=str(getattr(model, "name", "") or "custom"), base_url="",
        )

    request = GeneratePipelineScriptsRequest(
        context=context, options=resolved_options, llm_config=llm_config,
    )
    requests: list[dict[str, Any]] = []

    # Keep every request event for the result and pass it on to `events`.
    def record(event: dict[str, Any]) -> None:
        requests.append(event)
        if events is not None:
            events(event)

    with use_model(client), use_events(record), use_sandbox(sandbox or NoSandbox()):
        response = await generate_pipeline_script_bundles(request, progress_callback=progress)
    return CodegenResult(response=response, requests=requests, package_version=package_version())
