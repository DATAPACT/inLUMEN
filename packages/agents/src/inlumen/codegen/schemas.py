"""Request, response and context models of the code generator.

The codegen service (``codegen/app/main.py``) uses these pydantic models as
the bodies of its endpoints and stores them in its job records; the library
(:mod:`inlumen.codegen.run`, :mod:`inlumen.codegen.generator`) builds and
reads the same models. This module is not part of the declared public API
(see "Stability" in the package README).

A class docstring of a pydantic model is copied into the JSON schema and so
into the service's ``/openapi.json``. The models are therefore described in
``#`` comments above each class, not in docstrings.
"""
import os
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator

# Step kinds the generator accepts: the legacy names (input, action, output,
# ...) and the canonical ones (source, task, destination, ...). See
# is_input_node_kind and is_output_node_kind below.
NodeKind = Literal[
    "input",
    "action",
    "output",
    "config",
    "storage",
    "api",
    "custom",
    "source",
    "task",
    "destination",
    "flow",
    "subpipeline",
]
ArtifactKind = Literal[
    "table",
    "json",
    "text",
    "image",
    "audio",
    "video",
    "document",
    "model",
    "directory",
    "binary",
]
ValidationStatus = Literal["valid", "invalid", "not_run"]
# "static" checks the code without running it; "unit", "edge" and
# "pipeline_sample" also run it in the sandbox (generator.py).
ValidationMode = Literal["static", "unit", "edge", "pipeline_sample"]
PipelineGenerationStrategy = Literal["pipeline_first", "node_first"]
GenerationJobStatus = Literal[
    "queued", "running", "valid", "invalid", "failed", "cancelled"
]
DeploymentValidationMode = Literal["fast", "validate", "repair", "validate-and-repair"]


class LLMConfig(BaseModel):
    """Per-request code-generation model configuration.

    The API key is injected from ``X-LLM-API-Key`` and excluded from every
    serialized request/job snapshot.
    """

    provider: str
    model: str
    base_url: str
    api_key: str = Field(default="", exclude=True, repr=False)
    timeout_seconds: int = Field(default=180, ge=1, le=900)
    max_output_tokens: int = Field(
        default=16384,
        ge=256,
        le=32768,
        validation_alias=AliasChoices(
            "max_output_tokens", "max_completion_tokens", "max_tokens"
        ),
    )
    api_format: Literal["auto", "chat_completions", "responses"] = "auto"
    reasoning_effort: str | None = None
    temperature: float | None = Field(default=0.1, ge=0, le=2)
    top_p: float | None = Field(default=None, ge=0, le=1)
    openrouter_provider_only: list[str] = Field(default_factory=list)
    model_family: str = "code"
    supports_function_calling: bool = True
    supports_json_output: bool = True
    supports_structured_output: bool = True
    supports_vision: bool = False

    # Rejects, at construction, a combination that request_policy refuses
    # (for example an unknown reasoning_effort, or a model that
    # needs the Responses API with api_format="chat_completions"); pydantic
    # reports the ValueError as a validation error.
    @model_validator(mode="after")
    def validate_request_format(self):
        from inlumen.llm_requests import request_policy

        request_policy(
            self.model,
            self.base_url,
            provider=self.provider,
            api_format=self.api_format,
            reasoning_effort=self.reasoning_effort,
        )
        return self


def is_input_node_kind(value: str) -> bool:
    """Whether a kind is a source: legacy "input" or canonical "source"."""
    return value in {"input", "source"}


def is_output_node_kind(value: str) -> bool:
    """Whether a kind is a destination: legacy "output" or canonical "destination"."""
    return value in {"output", "destination"}


# What is known of a file's contents (see context.sample_from_bytes): up to
# ten rows of a CSV/TSV table or of a JSON list, or the start of a text file,
# with omitted_bytes counting what was cut off. data_uri, preview_data_uris
# and media_url carry images or audio that multimodal.py can attach to a
# prompt.
class FileSample(BaseModel):
    # The whole file for the sample run. llm.without_validation_bytes removes
    # it from every prompt, so the model sees only the excerpt.
    content_base64: str | None = Field(default=None, repr=False)
    content_sha256: str | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)
    text: str | None = None
    omitted_bytes: int = 0
    data_uri: str | None = None
    preview_data_uris: list[str] = Field(default_factory=list)
    media_url: str | None = None
    mime_type: str | None = None
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# One file a step reads: a file attached to the step, or an artifact an
# upstream step publishes (source_node, port) for a consumer port
# (target_port). representation="directory" is a folder bundle whose files
# are listed in members.
class FileDescriptor(BaseModel):
    members: list[dict[str, Any]] = Field(default_factory=list)
    # A collection of per-item results (Collect): what each item holds.
    item: dict[str, Any] = Field(default_factory=dict)
    filename: str
    source_node: str = ""
    source_port: str = ""
    # Output port of the producer that published this artifact.
    port: str = ""
    connection_id: str = ""
    target_port: str = ""
    representation: Literal["file", "directory"] = "file"
    bucket: str | None = None
    content_type: str | None = None
    kind: ArtifactKind | None = None
    format: str | None = None
    columns: list[str] = Field(default_factory=list)
    required_columns: list[str] = Field(default_factory=list)
    schema: dict[str, Any] = Field(default_factory=dict)
    semantic_role: str = ""
    size_bytes: int | None = None
    sample: FileSample | None = None


# One canvas step as the generator sees it (built by context.node_descriptor,
# which leaves the values of secret_parameters out of parameters; the
# generated code reads them from environment variables at run time).
class NodeDescriptor(BaseModel):
    flow_id: str
    label: str = ""
    description: str = ""
    type: NodeKind = "custom"
    template: str = ""
    ports: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    parameters: dict[str, Any] = Field(default_factory=dict)
    secret_parameters: list[str] = Field(default_factory=list)
    implementation: dict[str, Any] = Field(default_factory=dict)
    subpipeline: dict[str, Any] = Field(default_factory=dict)
    files: list[FileDescriptor] = Field(default_factory=list)


# A connection from an output port of step `source` to an input port of
# step `target` (flow ids).
class GraphEdge(BaseModel):
    id: str = ""
    source: str
    target: str
    source_port: str = ""
    target_port: str = ""


# The pipeline graph. upstream_nodes and downstream_nodes are filled when
# the context is about one step: the flow ids of its neighbours.
class GraphContext(BaseModel):
    nodes: list[NodeDescriptor] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    upstream_nodes: list[str] = Field(default_factory=list)
    downstream_nodes: list[str] = Field(default_factory=list)


# The environment the generated code must run in. These defaults apply only
# when a request leaves the field out; context.pipeline_context fills in
# context.default_runtime_constraints() instead (more packages, network on,
# 900 s). max_runtime_seconds is the sandbox time limit per node; a run of
# the whole pipeline gets that limit times the number of nodes.
class RuntimeConstraints(BaseModel):
    language: Literal["python"] = "python"
    python_version: str = "3.11"
    base_image: str = "python:3.11-slim"
    allowed_packages: list[str] = Field(
        default_factory=lambda: [
            "pandas",
            "numpy",
            "pillow",
            "scikit-learn",
            "requests",
        ]
    )
    allow_unlisted_model_packages: bool = False
    network_allowed: bool = False
    max_runtime_seconds: int = 60


# An artifact a step must write (an expected output) or, in a DataContract,
# one it reads. The fields match FileDescriptor; name is the artifact's
# declared name and filename, when set, the file it is written to.
class ExpectedArtifact(BaseModel):
    members: list[dict[str, Any]] = Field(default_factory=list)
    item: dict[str, Any] = Field(default_factory=dict)
    source_node: str = ""
    source_port: str = ""
    connection_id: str = ""
    target_port: str = ""
    # Output port this artifact publishes to; each port carries one artifact.
    port: str = ""
    representation: Literal["file", "directory"] = "file"
    name: str
    kind: ArtifactKind
    format: str | None = None
    description: str = ""
    filename: str | None = None
    columns: list[str] = Field(default_factory=list)
    required_columns: list[str] = Field(default_factory=list)
    schema: dict[str, Any] = Field(default_factory=dict)
    semantic_role: str = ""


# Everything the model is told when it writes the code of one step
# (target_node): its inputs, the outputs it must write, the graph around it
# and the runtime. pipeline holds pipeline-level metadata; the generator adds
# keys such as upstream_contracts, downstream_contracts and generation_mode.
class GenerationContext(BaseModel):
    schema_version: str = "inlumen.script-generation-context@1"
    target_node: NodeDescriptor
    pipeline: dict[str, Any] = Field(default_factory=dict)
    graph: GraphContext = Field(default_factory=GraphContext)
    available_inputs: list[FileDescriptor] = Field(default_factory=list)
    expected_outputs: list[ExpectedArtifact] = Field(default_factory=list)
    runtime_constraints: RuntimeConstraints = Field(default_factory=RuntimeConstraints)

    @field_validator("expected_outputs")
    @classmethod
    def _one_artifact_per_port(cls, outputs: list[ExpectedArtifact]) -> list[ExpectedArtifact]:
        if len(outputs) > 1:
            ports = [output.port for output in outputs]
            if not all(ports) or len(set(ports)) != len(ports):
                raise ValueError(
                    "Several expected outputs require a distinct output port on each; "
                    "otherwise declare one directory bundle."
                )
        return outputs


# How one generation run behaves. run.generate starts from run.APP_DEFAULTS
# instead of these defaults.
class GenerationOptions(BaseModel):
    # Neither the generator nor the codegen service reads this field;
    # run.generate sets it to False.
    persist: bool = True
    # Repairs allowed after a failed validation. In pipeline-first
    # generation only repairs that do not move the pipeline forward count.
    repair_attempts: int = Field(default=2, ge=0, le=6)
    # The run's budget (generation_budget.budgeted): model requests, USD cost
    # reported by the provider, and wall-clock seconds for the whole run,
    # repairs included.
    max_llm_requests: int = Field(default=12, ge=1, le=32)
    max_reported_cost_usd: float = Field(default=5.0, gt=0, le=100)
    max_generation_seconds: int = Field(default=1200, ge=30, le=3600)
    # The generator does not read this field; the inLUMEN backend uses a
    # flag of the same name to decide whether it puts file samples into the
    # context it sends.
    include_sample_data: bool = False
    validation_mode: ValidationMode = "static"
    # Free text from the user, passed to the model with every request.
    user_instruction: str = ""
    # Use code the generator writes without a model when no model is
    # configured, when a model request fails, or when the model's code stays
    # invalid after the repairs. Off unless the environment variable
    # CODEGEN_ALLOW_DETERMINISTIC_FALLBACK is 1, true, yes or on.
    allow_deterministic_fallback: bool = Field(
        default_factory=lambda: (
            os.getenv(
                "CODEGEN_ALLOW_DETERMINISTIC_FALLBACK",
                "false",
            )
            .strip()
            .lower()
            in {"1", "true", "yes", "on"}
        )
    )
    # "pipeline_first" asks for one module with a function per node, then
    # compiles it into one Task package per node; "node_first" generates and
    # validates each node on its own. A non-empty target_flow_ids also
    # selects the node-first path.
    generation_strategy: PipelineGenerationStrategy = "pipeline_first"
    # How the model returns code: "json" wraps it in a JSON string;
    # "code_block" asks for a ```python block next to a small ```json block.
    reply_format: Literal["json", "code_block"] = "json"
    # Node-first generation asks for the first draft of every node it has to
    # generate in one request, then validates and repairs each node on its own.
    batch_node_drafts: bool = True
    # When populated, the pipeline service regenerates only these nodes and
    # replays validated bundles for the rest of the graph.  Keeping this on the
    # generation contract (rather than only filtering persistence) preserves
    # end-to-end contract and sample execution validation.
    target_flow_ids: list[str] = Field(default_factory=list)


# Body of POST /v1/generate/node-script: generate one step. Without
# llm_config only the deterministic fallback can produce code.
class GenerateNodeScriptRequest(BaseModel):
    context: GenerationContext
    options: GenerationOptions = Field(default_factory=GenerationOptions)
    llm_config: LLMConfig | None = None


# One file of a generated Task package (main.py, requirements.txt, ...),
# with its full text.
class GeneratedFile(BaseModel):
    filename: str
    content: str
    content_type: str = "text/plain"


# The runtime contract of a generated package: the contract id and version,
# the names of the environment variables the platform sets, and the
# artifacts the step reads and writes.
class DataContract(BaseModel):
    contract_id: str = "inlumen.generic-node@2"
    version: str = "2"
    input_manifest_env: str = "INLUMEN_INPUT_MANIFEST"
    output_dir_env: str = "PIPELINE_OUTPUT_DIR"
    output_manifest_env: str = "INLUMEN_OUTPUT_MANIFEST"
    context_path_env: str = "INLUMEN_CONTEXT_PATH"
    inputs: list[ExpectedArtifact] = Field(default_factory=list)
    outputs: list[ExpectedArtifact] = Field(default_factory=list)


# The result of validating generated code: the checks that ran, and the
# errors (status "invalid") and warnings they found. Also the response of
# POST /v1/validate/node-script.
class ValidationReport(BaseModel):
    status: ValidationStatus
    checks: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # What a failed sample run observed (the failing node and the files it
    # received). It guides the next repair and is not part of the stored report.
    evidence: dict[str, Any] = Field(default_factory=dict, exclude=True)


class GenerationUsage(BaseModel):
    """Provider-reported usage accumulated across one code-generation run."""

    request_count: int = 0
    usage_reported_count: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None

    def add(self, usage: "GenerationUsage") -> None:
        """Add another usage record to this one, in place.

        A token or cost field stays ``None`` until a record that reports it is
        added, so ``None`` means "never reported", not zero.
        """
        self.request_count += usage.request_count
        self.usage_reported_count += usage.usage_reported_count
        for field_name in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = getattr(usage, field_name)
            if value is not None:
                current = getattr(self, field_name)
                setattr(self, field_name, (current or 0) + value)
        if usage.cost_usd is not None:
            self.cost_usd = (self.cost_usd or 0.0) + usage.cost_usd


# One step's generated Task package with its contract and validation report.
# The generator writes status "current"; the inLUMEN backend marks a stored
# package "stale" when it no longer matches the step (for example after a
# code upload). generation_usage is None when no usage is recorded for it.
class GeneratedArtifact(BaseModel):
    status: Literal["current", "stale"] = "current"
    generator: str = "inlumen-codegen-service"
    generator_version: str = "0.1.0"
    entrypoint: list[str] = Field(default_factory=lambda: ["python", "/app/main.py"])
    data_contract: DataContract
    files: list[GeneratedFile]
    validation_report: ValidationReport
    generation_usage: GenerationUsage | None = None


# Response of POST /v1/generate/node-script.
class GenerateNodeScriptResponse(BaseModel):
    flow_id: str
    generated_artifact: GeneratedArtifact


# Body of POST /v1/validate/node-script: check given files against the
# step's context without generating anything.
class ValidateNodeScriptRequest(BaseModel):
    context: GenerationContext
    files: list[GeneratedFile]


# The whole pipeline as input to generation (built by
# context.pipeline_context). design is passed on to the model in the
# pipeline plan.
class PipelineGenerationContext(BaseModel):
    schema_version: str = "inlumen.pipeline-script-generation-context@1"
    pipeline: dict[str, Any] = Field(default_factory=dict)
    graph: GraphContext
    design: dict[str, Any] = Field(default_factory=dict)
    runtime_constraints: RuntimeConstraints = Field(default_factory=RuntimeConstraints)


# Body of POST /v1/generate/pipeline-scripts and of .../runs (as a job);
# also what run.generate builds.
class GeneratePipelineScriptsRequest(BaseModel):
    context: PipelineGenerationContext
    options: GenerationOptions = Field(default_factory=GenerationOptions)
    llm_config: LLMConfig | None = None
    # Stored artifacts are supplied as JSON because PipelineGeneratedNode is
    # declared below this request type.  The generator validates every entry
    # before it is eligible for reuse.
    reusable_nodes: list[dict[str, Any]] = Field(default_factory=list)


# Body of POST /v1/generate/pipeline-scripts/runs/{run_id}/resume. flow_id
# is the step to restart from (default: the step that failed). The other
# fields, when set, replace those of the original request; without
# repair_attempts the service allows at least 4.
class ResumePipelineGenerationRunRequest(BaseModel):
    flow_id: str | None = None
    repair_attempts: int | None = Field(default=None, ge=0, le=6)
    user_instruction: str = ""
    llm_config: LLMConfig | None = None


# The artifacts that travel along one graph edge.
class EdgeDataContract(BaseModel):
    connection_id: str = ""
    source_port: str = ""
    target_port: str = ""
    source: str
    target: str
    outputs: list[ExpectedArtifact] = Field(default_factory=list)


# One step's package in a pipeline response.
class PipelineGeneratedNode(BaseModel):
    flow_id: str
    generated_artifact: GeneratedArtifact


# Progress of one step in a pipeline run: its stage, how many attempts it
# took, the files it received and wrote, and its validation report.
class PipelineGenerationRunStep(BaseModel):
    flow_id: str
    status: Literal["pending", "running", "valid", "invalid", "failed", "skipped"] = (
        "pending"
    )
    stage: str = "pending"
    attempts: int = 1
    inputs: list[FileDescriptor] = Field(default_factory=list)
    outputs: list[FileDescriptor] = Field(default_factory=list)
    validation_report: ValidationReport | None = None


# The live record of one pipeline generation run, which the generator passes
# to the progress callback (generator.emit_pipeline_progress). mode names the
# generation path (for example "pipeline_first_single_script");
# stage_timings_ms holds the durations of some named stages;
# progress_revision grows by one with every progress report.
class PipelineGenerationRun(BaseModel):
    run_id: str
    status: Literal["running", "valid", "invalid", "failed", "cancelled"] = "running"
    mode: str = "sequential_node_handoff"
    steps: list[PipelineGenerationRunStep] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    stage_timings_ms: dict[str, int] = Field(default_factory=dict)
    generation_usage: GenerationUsage | None = None
    current_stage: str = "pending"
    stage_started_at: str | None = None
    progress_updated_at: str | None = None
    progress_revision: int = 0


# The result of a pipeline generation: one package per step, the edge
# contracts, and the validation of the pipeline as a whole
# (integration_validation).
class GeneratePipelineScriptsResponse(BaseModel):
    nodes: list[PipelineGeneratedNode]
    edges: list[EdgeDataContract] = Field(default_factory=list)
    integration_validation: ValidationReport
    generation_run: PipelineGenerationRun | None = None


# A generation job of the codegen service as its run endpoints return it:
# status, timestamps (ISO 8601 text), durations in milliseconds, and the
# result once the job has finished. timing_interrupted is set when a
# service restart found the job queued or running and marked it failed; its
# durations are then unknown.
class PipelineGenerationJobResponse(BaseModel):
    run_id: str
    status: GenerationJobStatus
    resumed_from_run_id: str | None = None
    resume_from_flow_id: str | None = None
    generation_run: PipelineGenerationRun | None = None
    result: GeneratePipelineScriptsResponse | None = None
    error: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = Field(default=None, ge=0)
    queue_duration_ms: int | None = Field(default=None, ge=0)
    timing_interrupted: bool = False


# Body of POST /v1/validate/deployment-bundle: check, and optionally run, a
# deployment bundle (Argo and Dagster targets). files are the bundle's files;
# the service passes them and the other fields on to
# validate_deployment_bundle_files in codegen/app/deployment_validation.py
# (see there for mode and targets). runtime_secrets are kept out of repr.
class DeploymentBundleValidationRequest(BaseModel):
    execution_id: str | None = Field(default=None, min_length=1, max_length=160)
    files: list[dict[str, Any]]
    targets: dict[str, bool] = Field(default_factory=dict)
    mode: DeploymentValidationMode = "validate"
    validate_argo: bool | None = None
    validate_dagster: bool | None = None
    materialize: bool = True
    reinstall: bool = False
    skip_install: bool = False
    argo_lint: bool = False
    argo_dry_run: bool = False
    timeout_seconds: int = Field(default=900, ge=30, le=3600)
    runtime_secrets: dict[str, str] = Field(default_factory=dict, repr=False)
    # Set by the API from the caller's workspace and run id; client values are replaced.
    artifact_workspace_id: str | None = None
    artifact_run_id: str | None = None
    # Step reuse: "reuse" takes earlier results of unchanged steps, "refresh"
    # runs every step again. rerun_from forces a step and its descendants to run.
    cache_mode: Literal["reuse", "refresh"] = "reuse"
    rerun_from: str | None = Field(default=None, max_length=200)
