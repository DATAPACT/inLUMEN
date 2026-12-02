"""Plan, generate, validate and repair the code of a pipeline's nodes.

The input is a pipeline graph (``GeneratePipelineScriptsRequest``); the
result is one generated bundle per node (``main.py``, ``requirements.txt``,
``node-manifest.json``, ``validation-report.json`` and, for Task-like nodes,
``inlumen.task.json``), plus edge contracts and a generation run record.

There are two strategies. Pipeline-first (the default) asks the model for one
Python module that holds a function per node, validates and repairs that
module as a whole, and then compiles it into independent node bundles.
Node-first generates, validates and repairs each node on its own, in
topological order, and can resume from a node or regenerate only some nodes.
Both share the planning step (:func:`build_pipeline_generation_plan`), which
fixes each node's inputs and planned outputs before any code is written.

Docker execution happens only in the validation modes ``unit``, ``edge`` and
``pipeline_sample`` and only when the sandbox allows it (see
:mod:`inlumen.codegen.sandbox`). Without a model configuration, or after
failed generation, a deterministic fallback is used when the request options
allow it.

Callers: the codegen service (``codegen/app/main.py``) calls
:func:`generate_pipeline_script_bundles` and :func:`generate_node_script_bundle`;
:func:`inlumen.codegen.run.generate` calls :func:`generate_pipeline_script_bundles`.
The module is not part of the declared public API of the package.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args

from inlumen.contracts.artifact_runtime import ArtifactContractError, assign_output_ports, validate_declaration
from inlumen.contracts.declared_outputs import typed_output_ports
from inlumen.contracts.map_scope import is_collect, is_map
from inlumen.contracts.port_types import (
    FILES_AS_SEPARATE,
    file_port_ids,
    files_as,
    kind_for_filename,
    parse_port_type,
)
from inlumen.contracts.task_package_contract import public_manifest
from .generation_budget import budgeted, generation_budget_spent
from .llm import (
    LLMGenerationError,
    attempt_record,
    generate_node_payload,
    generate_node_payloads,
    generate_pipeline_payload,
    repair_node_payload,
    repair_pipeline_nodes_payload,
    repair_pipeline_payload,
)
from .pipeline_compiler import (
    PipelineCompilerError,
    compile_pipeline_nodes,
    compose_pipeline_program,
    deterministic_pipeline_source,
    function_name_for_flow_id,
    isolate_pipeline_nodes,
    replace_node_functions,
    split_node_functions,
    validate_compiled_equivalence,
    validate_pipeline_source,
)
from .sandbox import (
    execute_node_with_docker_handoff,
    validate_node_with_docker,
    validate_pipeline_dependencies_with_docker,
    validate_pipeline_program_with_docker,
    validate_pipeline_with_docker,
    validation_workspace,
)
from .schemas import (
    ArtifactKind,
    DataContract,
    EdgeDataContract,
    ExpectedArtifact,
    FileDescriptor,
    GeneratedArtifact,
    GeneratedFile,
    GenerateNodeScriptRequest,
    GenerateNodeScriptResponse,
    GeneratePipelineScriptsRequest,
    GeneratePipelineScriptsResponse,
    GenerationContext,
    GenerationUsage,
    GraphContext,
    PipelineGeneratedNode,
    PipelineGenerationRun,
    PipelineGenerationRunStep,
    ValidationReport,
    is_input_node_kind,
    is_output_node_kind,
)
from .task_profiles import (
    classify_node_task,
    implementation_plan_for_node,
    required_packages_for_node,
    source_semantic_errors,
    task_profile_payload,
)
from .trusted_adapters import apply_trusted_adapters
from .validation import (
    imported_roots_from_python,
    package_name,
    requirement_name_for_import,
    validate_generated_files,
)

GENERATOR_VERSION = "0.1.0"

PipelineProgressCallback = Callable[[PipelineGenerationRun], Awaitable[None] | None]
GenerationUsageCallback = Callable[[GenerationUsage], Awaitable[None] | None]


async def emit_pipeline_progress(
    callback: PipelineProgressCallback | None,
    run: PipelineGenerationRun,
) -> None:
    """Stamp the run with a new progress revision, then report it to ``callback``.

    Updates ``run`` in place: ``current_stage`` follows the stage of the last
    running step, ``progress_updated_at`` is set to now (UTC, ``Z`` suffix)
    and ``progress_revision`` grows by one. The run is updated even when
    ``callback`` is None. The callback may be a plain function or a
    coroutine function; its result is awaited when it is awaitable.
    """
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    running_step = next(
        (step for step in reversed(run.steps) if step.status == "running"),
        None,
    )
    if running_step is not None and run.current_stage != running_step.stage:
        run.current_stage = running_step.stage
        run.stage_started_at = now
    if run.stage_started_at is None:
        run.stage_started_at = now
    run.progress_updated_at = now
    run.progress_revision += 1
    if callback is None:
        return
    result = callback(run)
    if inspect.isawaitable(result):
        await result


async def set_running_pipeline_stage(
    run: PipelineGenerationRun,
    stage: str,
    callback: PipelineProgressCallback | None,
) -> None:
    """Set the run's current stage and the stage of every running step, then report progress."""
    if run.current_stage != stage:
        run.current_stage = stage
        run.stage_started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    for step in run.steps:
        if step.status == "running":
            step.stage = stage
    await emit_pipeline_progress(callback, run)


def threadsafe_stage_callback(
    loop: asyncio.AbstractEventLoop,
    update_stage: Callable[[str], Awaitable[None]],
) -> Callable[[str], None]:
    """Wrap an async stage update so that code in a worker thread can call it.

    The sandbox functions run in a thread (``asyncio.to_thread``) and report
    stages through a plain callback. The returned callback schedules
    ``update_stage(stage)`` on ``loop`` and blocks the calling thread until it
    has finished, for at most 10 seconds; a timeout or an exception raised by
    ``update_stage`` is raised in the calling thread.
    """
    def callback(stage: str) -> None:
        future = asyncio.run_coroutine_threadsafe(update_stage(stage), loop)
        future.result(timeout=10)

    return callback


@budgeted
async def generate_node_script_bundle(
    request: GenerateNodeScriptRequest,
    *,
    usage_callback: GenerationUsageCallback | None = None,
    draft_payload: dict[str, Any] | None = None,
) -> GenerateNodeScriptResponse:
    """Generate, validate and repair one node.

    ``draft_payload`` is a first draft that was already generated (in a batch
    with other nodes); the node's own generation request is then skipped.

    Without ``request.llm_config`` the deterministic fallback is used when
    ``options.allow_deterministic_fallback`` is set; otherwise
    ``LLMGenerationError`` is raised. An invalid result is repaired by the
    model up to ``options.repair_attempts`` times; if it is still invalid and
    the fallback is allowed, the fallback replaces it. Invalid code does not
    raise: the errors are in the returned validation report, which is also
    added to the files as ``validation-report.json``. ``usage_callback``
    receives the token and cost usage of every model request.
    """
    # Freeze the same declaration used by whole-pipeline generation before any
    # implementation or repair request. Older callers may omit concrete paths.
    if not request.context.expected_outputs:
        request.context.expected_outputs = expected_outputs_for_node(
            request.context.target_node,
            [edge.target for edge in request.context.graph.edges
             if edge.source == request.context.target_node.flow_id],
            request.context.available_inputs,
        )
    request.context.expected_outputs = [
        item if item.filename else item.model_copy(update={
            "filename": artifact_filename(request.context.target_node.flow_id, item)
        }) for item in request.context.expected_outputs
    ]
    used_fallback = False
    generation_usage = GenerationUsage()

    async def record_usage(usage: GenerationUsage) -> None:
        generation_usage.add(usage)
        if usage_callback is not None:
            callback_result = usage_callback(usage)
            if inspect.isawaitable(callback_result):
                await callback_result

    if request.llm_config is None:
        if not request.options.allow_deterministic_fallback:
            raise LLMGenerationError("Code-generation model configuration is required.")
        payload = fallback_script_payload(request)
        used_fallback = True
    elif draft_payload is not None:
        payload = draft_payload
    else:
        try:
            payload = await generate_node_payload(
                request.llm_config,
                request,
                record_usage,
            )
        except LLMGenerationError:
            if not request.options.allow_deterministic_fallback:
                raise
            payload = fallback_script_payload(request)
            used_fallback = True

    files, data_contract, validation = await build_and_validate_node(request, payload)
    attempts = 1
    earlier_attempts: list[dict[str, Any]] = []
    while (
        validation.status == "invalid"
        and request.llm_config is not None
        and attempts <= request.options.repair_attempts
    ):
        try:
            payload = await repair_node_payload(
                request.llm_config,
                request,
                payload,
                validation,
                record_usage,
                earlier_attempts,
            )
        except LLMGenerationError:
            if not request.options.allow_deterministic_fallback:
                raise
            payload = fallback_script_payload(request)
            used_fallback = True
        earlier_attempts.append(attempt_record(attempts, validation))
        attempts += 1
        files, data_contract, validation = await build_and_validate_node(
            request,
            payload,
        )

    if validation.status == "invalid" and request.options.allow_deterministic_fallback:
        payload = fallback_script_payload(request)
        used_fallback = True
        files, data_contract, validation = await build_and_validate_node(request, payload)

    if used_fallback:
        validation.warnings.append(
            "The explicitly enabled deterministic fallback was used after AI generation was unavailable or invalid."
        )
    else:
        validation.warnings.append(
            f"Generated by the configured coding model {request.llm_config.model} in {attempts} attempt(s)."
        )
    files.append(
        GeneratedFile(
            filename="validation-report.json",
            content=validation.model_dump_json(indent=2) + "\n",
            content_type="application/json",
        )
    )

    artifact = GeneratedArtifact(
        generator="inlumen-codegen-service",
        generator_version=GENERATOR_VERSION,
        data_contract=data_contract,
        files=files,
        validation_report=validation,
        generation_usage=(
            generation_usage if generation_usage.request_count > 0 else None
        ),
    )
    return GenerateNodeScriptResponse(
        flow_id=request.context.target_node.flow_id,
        generated_artifact=artifact,
    )


async def build_and_validate_node(
    request: GenerateNodeScriptRequest,
    payload: dict[str, Any],
) -> tuple[list[GeneratedFile], DataContract, ValidationReport]:
    """Turn one node payload from the model into files and check them.

    The checks are: the static file checks, that a non-destination node
    declares an output, that the outputs match the planned contract, and that
    ``main.py`` agrees with the node's reviewed implementation plan. In the
    validation modes ``unit``, ``edge`` and ``pipeline_sample`` the node is
    also run in Docker on sample inputs (reported as not run when the sandbox
    is disabled). Problems are recorded in the returned report, not raised.
    """
    files = files_from_payload(request, payload)
    data_contract = data_contract_from_payload(request, payload)
    validation = validate_generated_files(
        files=files,
        runtime_constraints=request.context.runtime_constraints,
    )
    if not is_output_node_kind(request.context.target_node.type) and not data_contract.outputs:
        validation.errors.append("Producing nodes must declare at least one output artifact.")
        validation.status = "invalid"
    if not request.context.expected_outputs:
        declaration_errors = declared_outputs(payload)[1]
        if declaration_errors:
            validation.errors.extend(declaration_errors)
            validation.status = "invalid"
    merge_validation_report(
        validation,
        validate_contract_alignment(
            expected_outputs=request.context.expected_outputs,
            actual=data_contract,
        ),
    )
    main_source = next(
        (item.content for item in files if item.filename == "main.py"),
        "",
    )
    semantic_errors = source_semantic_errors(
        request.context.target_node,
        request.context.available_inputs,
        main_source,
    )
    merge_validation_report(
        validation,
        ValidationReport(
            status="invalid" if semantic_errors else "valid",
            checks=["reviewed_implementation_plan_alignment"],
            errors=semantic_errors,
        ),
    )
    if request.options.validation_mode in {"unit", "edge", "pipeline_sample"}:
        execution_report = await asyncio.to_thread(
            validate_node_with_docker,
            flow_id=request.context.target_node.flow_id,
            artifact=GeneratedArtifact(
                generator="inlumen-codegen-service",
                generator_version=GENERATOR_VERSION,
                data_contract=data_contract,
                files=files,
                validation_report=validation,
            ),
            input_files=request.context.available_inputs,
            parameters=request.context.target_node.parameters,
            timeout_seconds=request.context.runtime_constraints.max_runtime_seconds,
        )
        merge_validation_report(validation, execution_report)
    return files, data_contract, validation


@budgeted
async def generate_pipeline_script_bundles(
    request: GeneratePipelineScriptsRequest,
    *,
    run_id: str | None = None,
    progress_callback: PipelineProgressCallback | None = None,
    start_from_flow_id: str | None = None,
    seed_nodes: list[PipelineGeneratedNode] | None = None,
) -> GeneratePipelineScriptsResponse:
    """Generate code for every node of a pipeline graph; the main entry point.

    Uses the node-first strategy when ``options.generation_strategy`` is
    ``"node_first"`` or ``options.target_flow_ids`` names nodes; otherwise the
    pipeline-first strategy (one module for the whole pipeline, compiled into
    node bundles). ``start_from_flow_id`` and ``seed_nodes`` (previously
    generated nodes, merged with ``request.reusable_nodes``) are used only by
    the node-first strategy, to reuse the nodes that are not regenerated.
    ``progress_callback`` receives the run record after every change.

    The ``budgeted`` decorator bounds the call by ``options.max_llm_requests``,
    ``options.max_reported_cost_usd`` and ``options.max_generation_seconds``
    (``TimeoutError`` when the time runs out), unless an outer call already
    set a budget.
    """
    target_flow_ids = {
        str(flow_id).strip()
        for flow_id in request.options.target_flow_ids
        if str(flow_id).strip()
    }
    request_reusable_nodes = [
        PipelineGeneratedNode.model_validate(item)
        for item in request.reusable_nodes
        if isinstance(item, dict)
    ]
    reusable_by_flow_id = {
        item.flow_id: item for item in request_reusable_nodes
    }
    reusable_by_flow_id.update({
        item.flow_id: item for item in seed_nodes or []
    })
    if request.options.generation_strategy == "node_first" or target_flow_ids:
        return await generate_pipeline_script_bundles_node_first(
            request,
            run_id=run_id,
            progress_callback=progress_callback,
            start_from_flow_id=start_from_flow_id,
            seed_nodes=list(reusable_by_flow_id.values()),
            target_flow_ids=target_flow_ids or None,
        )
    return await generate_pipeline_script_bundles_pipeline_first(
        request,
        run_id=run_id,
        progress_callback=progress_callback,
    )


async def generate_pipeline_script_bundles_pipeline_first(
    request: GeneratePipelineScriptsRequest,
    *,
    run_id: str | None = None,
    progress_callback: PipelineProgressCallback | None = None,
) -> GeneratePipelineScriptsResponse:
    """Generate the whole pipeline as one module, validate and repair it, then split it.

    The model writes one Python module with one function per planned node.
    The module is validated as a whole (:func:`evaluate_pipeline_draft`) and
    repaired until it is valid, until ``options.repair_attempts`` repairs
    (counted over the whole run) did not move the first failing node further
    down the pipeline, or until the generation budget is spent. When the result is still invalid and
    ``options.allow_deterministic_fallback`` is set, the deterministic
    pipeline is tried once. Each node function is then compiled into its own
    bundle. ``LLMGenerationError`` is raised when there is no model
    configuration, or a model request fails, and the fallback is not allowed.
    """
    plan, contexts_by_node = build_pipeline_generation_plan(request)
    run = PipelineGenerationRun(
        run_id=run_id or uuid.uuid4().hex,
        mode="pipeline_first_single_script",
        steps=[
            PipelineGenerationRunStep(
                flow_id=node["flow_id"],
                status="running",
                stage="pipeline_planning",
                inputs=contexts_by_node[node["flow_id"]].available_inputs,
            )
            for node in plan["nodes"]
        ],
        generation_usage=GenerationUsage(),
    )

    async def record_usage(usage: GenerationUsage) -> None:
        if run.generation_usage is None:
            run.generation_usage = GenerationUsage()
        run.generation_usage.add(usage)
        await emit_pipeline_progress(progress_callback, run)

    await emit_pipeline_progress(progress_callback, run)

    await set_running_pipeline_stage(run, "pipeline_generation", progress_callback)
    generation_started = time.perf_counter()
    used_fallback = False
    if request.llm_config is None:
        if not request.options.allow_deterministic_fallback:
            raise LLMGenerationError("Code-generation model configuration is required.")
        payload = deterministic_pipeline_payload(plan)
        used_fallback = True
    else:
        try:
            payload = await generate_pipeline_payload(
                request.llm_config,
                plan,
                request.options.user_instruction,
                record_usage,
                request.options.reply_format,
            )
        except LLMGenerationError:
            if not request.options.allow_deterministic_fallback:
                raise
            payload = deterministic_pipeline_payload(plan)
            used_fallback = True
    run.stage_timings_ms["pipeline_generation"] = round(
        (time.perf_counter() - generation_started) * 1000
    )
    payload = normalize_pipeline_payload(payload, plan)

    await set_running_pipeline_stage(run, "pipeline_validation", progress_callback)
    validation_started = time.perf_counter()
    attempt = 1
    # repair_attempts counts repairs that do not move the pipeline forward: a
    # repair after which a later step is the first to fail does not use one
    # up. The request and cost budget bound the run as a whole.
    stalled_repairs = 0
    furthest_front = -1
    tried_scopes: set[frozenset[str]] = set()
    earlier_attempts: list[dict[str, Any]] = []
    while True:
        for step in run.steps:
            step.attempts = attempt
        (
            _requirements,
            compiled_by_node,
            integration_validation,
        ) = await evaluate_pipeline_draft(
            request,
            plan,
            payload,
            run=run,
            progress_callback=progress_callback,
        )
        if integration_validation.status == "valid":
            break
        front = repair_front(integration_validation, plan)
        if attempt > 1 and front <= furthest_front:
            stalled_repairs += 1
        furthest_front = max(furthest_front, front)
        if (
            request.llm_config is None
            or stalled_repairs >= request.options.repair_attempts
            or generation_budget_spent()
        ):
            break
        await set_running_pipeline_stage(run, "pipeline_repair", progress_callback)
        try:
            payload = await repair_pipeline_draft(
                request.llm_config,
                plan,
                payload,
                integration_validation,
                request.options.user_instruction,
                record_usage,
                tried_scopes,
                request.options.reply_format,
                earlier_attempts,
            )
        except LLMGenerationError:
            if not request.options.allow_deterministic_fallback:
                raise
            payload = deterministic_pipeline_payload(plan)
            used_fallback = True
        payload = normalize_pipeline_payload(payload, plan)
        earlier_attempts.append(attempt_record(attempt, integration_validation))
        attempt += 1
        await set_running_pipeline_stage(run, "pipeline_validation", progress_callback)

    if (
        integration_validation.status == "invalid"
        and request.options.allow_deterministic_fallback
        and not used_fallback
    ):
        payload = normalize_pipeline_payload(deterministic_pipeline_payload(plan), plan)
        used_fallback = True
        attempt += 1
        for step in run.steps:
            step.attempts = attempt
        (
            _requirements,
            compiled_by_node,
            integration_validation,
        ) = await evaluate_pipeline_draft(
            request,
            plan,
            payload,
            run=run,
            progress_callback=progress_callback,
        )
    run.stage_timings_ms["pipeline_validation"] = round(
        (time.perf_counter() - validation_started) * 1000
    )
    if used_fallback:
        integration_validation.warnings.append(
            "The explicitly enabled deterministic fallback was used after AI generation was unavailable or invalid."
        )
    else:
        integration_validation.warnings.append(
            f"Generated by the configured coding model {request.llm_config.model} in {attempt} attempt(s)."
        )

    generated_nodes: list[PipelineGeneratedNode] = []
    notes = payload.get("notes") if isinstance(payload.get("notes"), list) else []
    await set_running_pipeline_stage(run, "node_compilation", progress_callback)
    compilation_started = time.perf_counter()
    for step, node_plan in zip(run.steps, plan["nodes"]):
        flow_id = node_plan["flow_id"]
        context = contexts_by_node[flow_id]
        source = compiled_by_node.get(flow_id)
        if not source:
            source = compile_failure_node_source(flow_id)
        node_requirements = requirements_for_compiled_source(
            payload.get("requirements"),
            context.runtime_constraints.allowed_packages,
            source=source,
            required_packages=required_packages_for_node(
                context.target_node,
                context.available_inputs,
            ),
        )
        node_payload = {
            "main_py": source,
            "requirements": node_requirements,
            "implementation_plan": node_plan.get("implementation_plan") or {},
            "outputs": node_plan["outputs"],
            "notes": [
                *notes,
                "Compiled from one validated canonical pipeline program.",
            ],
        }
        files = files_from_payload(
            GenerateNodeScriptRequest(
                context=context,
                options=request.options.model_copy(
                    update={"validation_mode": "static"}
                ),
            ),
            node_payload,
        )
        contract = data_contract_from_payload(
            GenerateNodeScriptRequest(context=context),
            node_payload,
        )
        validation = validate_generated_files(
            files=files,
            runtime_constraints=context.runtime_constraints,
        )
        merge_validation_report(
            validation,
            validate_contract_alignment(
                expected_outputs=context.expected_outputs,
                actual=contract,
            ),
        )
        if integration_validation.status == "invalid":
            merge_validation_report(
                validation,
                ValidationReport(
                    status="invalid",
                    checks=["canonical_pipeline_validation"],
                    errors=list(integration_validation.errors),
                    warnings=list(integration_validation.warnings),
                ),
            )
        else:
            validation.checks.extend(
                check
                for check in (
                    "canonical_pipeline_validation",
                    "compiled_node_independence",
                )
                if check not in validation.checks
            )
        files.append(
            GeneratedFile(
                filename="validation-report.json",
                content=validation.model_dump_json(indent=2) + "\n",
                content_type="application/json",
            )
        )
        artifact = GeneratedArtifact(
            generator="inlumen-codegen-service",
            generator_version=GENERATOR_VERSION,
            data_contract=contract,
            files=files,
            validation_report=validation,
        )
        generated_nodes.append(
            PipelineGeneratedNode(
                flow_id=flow_id,
                generated_artifact=artifact,
            )
        )
        step.validation_report = validation
        step.status = "valid" if validation.status == "valid" else "invalid"
        step.stage = (
            "compiled_independent_bundle"
            if step.status == "valid"
            else "pipeline_validation_failed"
        )
        await emit_pipeline_progress(progress_callback, run)
    run.stage_timings_ms["node_compilation"] = round(
        (time.perf_counter() - compilation_started) * 1000
    )

    invalid_nodes = [
        item.flow_id
        for item in generated_nodes
        if item.generated_artifact.validation_report.status != "valid"
    ]
    if invalid_nodes and integration_validation.status != "invalid":
        integration_validation.status = "invalid"
        integration_validation.errors.extend(
            f"Compiled node {flow_id} is invalid." for flow_id in invalid_nodes
        )
    run.status = "invalid" if integration_validation.status == "invalid" else "valid"
    run.current_stage = "complete"
    run.stage_started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    run.errors = list(integration_validation.errors)
    run.warnings = list(integration_validation.warnings)
    await emit_pipeline_progress(progress_callback, run)
    return GeneratePipelineScriptsResponse(
        nodes=generated_nodes,
        edges=build_edge_contracts(request.context.graph, generated_nodes),
        integration_validation=integration_validation,
        generation_run=run,
    )


def build_pipeline_generation_plan(
    request: GeneratePipelineScriptsRequest,
) -> tuple[dict[str, Any], dict[str, GenerationContext]]:
    """Fix every node's inputs and planned outputs before any code is written.

    Returns the plan (a JSON-ready dict, ``schema_version``
    ``"inlumen.pipeline-plan@2"``, that is sent to the model) and one
    ``GenerationContext`` per node, keyed by flow id. Nodes are in
    topological order and config nodes are left out. A node's inputs are its
    own attached files plus the planned outputs of its parents that reach it
    through an edge; its outputs come from :func:`expected_outputs_for_node`
    and are assigned to its output ports. The allowed packages of every
    context are widened by the packages the planned tasks need.

    Raises ``ValueError`` (``ArtifactContractError`` is a subclass) when the
    graph has a cycle, a non-destination node has no output, or the outputs
    cannot be assigned to the node's ports or are not valid declarations.
    """
    graph = request.context.graph
    ordered_ids = topological_order(graph)
    nodes_by_id = {node.flow_id: node for node in graph.nodes}
    outputs_by_node: dict[str, list[ExpectedArtifact]] = {}
    contexts: dict[str, GenerationContext] = {}
    plan_nodes: list[dict[str, Any]] = []
    for flow_id in ordered_ids:
        node = nodes_by_id[flow_id]
        if node.type == "config":
            continue
        parent_ids = [
            edge.source
            for edge in graph.edges
            if edge.target == flow_id and edge.source in outputs_by_node
        ]
        child_ids = [edge.target for edge in graph.edges if edge.source == flow_id]
        incoming_edges = [edge for edge in graph.edges if edge.target == flow_id and edge.source in outputs_by_node]
        inherited_inputs = [
            FileDescriptor(
                filename=artifact_filename(edge.source, output),
                source_node=edge.source,
                source_port=edge.source_port,
                connection_id=edge.id or f"{edge.source}:{edge.source_port}->{edge.target}:{edge.target_port}",
                target_port=edge.target_port,
                representation=output.representation,
                members=output.members,
                item=output.item,
                kind=output.kind,
                format=output.format,
                columns=output.columns,
                required_columns=output.required_columns,
                schema=output.schema,
                semantic_role=output.semantic_role,
            )
            for edge in incoming_edges
            for output in outputs_for_port(outputs_by_node[edge.source], edge.source_port)
        ]
        available_inputs = [*node.files, *inherited_inputs]
        expected_outputs = expected_outputs_for_node(
            node,
            child_ids,
            available_inputs,
        )
        if not is_output_node_kind(node.type) and not expected_outputs:
            raise ValueError(f"Node {flow_id} must declare at least one output artifact")
        if expected_outputs:
            try:
                assigned = assign_output_ports(
                    [item.model_dump(mode="json") for item in expected_outputs],
                    [str(port.get("id")) for port in (node.ports or {}).get("outputs") or [] if port.get("id")],
                )
            except ArtifactContractError as exc:
                raise ValueError(f"Node {flow_id}: {exc}") from exc
            expected_outputs = [ExpectedArtifact.model_validate(item) for item in assigned]
        for declaration in expected_outputs:
            validate_declaration(declaration.model_dump(mode="json"))
        outputs_by_node[flow_id] = expected_outputs
        context = GenerationContext(
            target_node=node,
            pipeline={
                **request.context.pipeline,
                "generation_mode": "pipeline_first",
                "upstream_contracts": [
                    {
                        "source_node_id": parent_id,
                        "outputs": [
                            output.model_dump(mode="json")
                            for output in outputs_by_node[parent_id]
                        ],
                    }
                    for parent_id in parent_ids
                ],
            },
            graph=GraphContext(
                nodes=graph.nodes,
                edges=graph.edges,
                upstream_nodes=parent_ids,
                downstream_nodes=child_ids,
            ),
            available_inputs=available_inputs,
            expected_outputs=expected_outputs,
            runtime_constraints=request.context.runtime_constraints,
        )
        contexts[flow_id] = context
        plan_nodes.append(
            {
                "flow_id": flow_id,
                "function_name": function_name_for_flow_id(flow_id),
                "parents": parent_ids,
                "children": child_ids,
                "input_filenames": [descriptor.filename for descriptor in node.files],
                "inputs": [
                    descriptor.model_dump(mode="json")
                    for descriptor in available_inputs
                ],
                "outputs": [
                    output.model_dump(mode="json") for output in expected_outputs
                ],
                "descriptor": node.model_dump(mode="json", exclude={"files"}),
                "task_profile": task_profile_payload(node, available_inputs),
                "implementation_plan": implementation_plan_for_node(
                    node, available_inputs
                ),
            }
        )
    for node_plan in plan_nodes:
        node_plan["downstream_contracts"] = [
            {"target_node": child["flow_id"], "input": item}
            for child in plan_nodes for item in child["inputs"]
            if item.get("source_node") == node_plan["flow_id"]
        ]
    required_packages = merge_requirements(
        ["jsonschema>=4.23,<5"],
        *[
            required_packages_for_node(
                context.target_node,
                context.available_inputs,
            )
            for context in contexts.values()
        ]
    )
    allowed_packages = merge_requirements(
        request.context.runtime_constraints.allowed_packages,
        required_packages,
    )
    for context in contexts.values():
        context.runtime_constraints = context.runtime_constraints.model_copy(
            update={"allowed_packages": allowed_packages}
        )
    return (
        {
            "schema_version": "inlumen.pipeline-plan@2",
            "pipeline": request.context.pipeline,
            "design": request.context.design,
            "edges": [edge.model_dump(mode="json") for edge in graph.edges],
            "nodes": plan_nodes,
            "required_packages": required_packages,
        },
        contexts,
    )


async def evaluate_pipeline_draft(
    request: GeneratePipelineScriptsRequest,
    plan: dict[str, Any],
    payload: dict[str, Any],
    *,
    run: PipelineGenerationRun | None = None,
    progress_callback: PipelineProgressCallback | None = None,
) -> tuple[list[str], dict[str, str], ValidationReport]:
    """Validate one whole-pipeline draft from the model.

    Returns the pipeline's requirements, the compiled ``main.py`` source of
    each node by flow id (empty when the module fails the source checks or
    cannot be compiled), and the validation report. The static checks cover the payload
    shape, the package allowlist and declared requirements, the module
    structure, the compilation into node functions and the agreement of each
    node with its implementation plan.

    Only when the static checks pass and the validation mode is ``unit``,
    ``edge`` or ``pipeline_sample`` is the pipeline run in Docker on the
    attached input files, with a time limit of ``max_runtime_seconds`` per
    node. When a node uses an external model (its plan names a ``model_id``),
    only the dependency installation is checked for the whole pipeline, and
    only the nodes that do not depend on such a model are run, without
    network. When ``run`` is given, the sandbox stages are reported on it.
    """
    checks = [
        "single_pipeline_generation",
        "pipeline_payload_shape",
        "canonical_pipeline_static_validation",
        "canonical_pipeline_compilation",
    ]
    validation = ValidationReport(status="valid", checks=checks)
    payload_error = pipeline_payload_shape_error(payload, plan)
    if payload_error:
        validation.errors.append(payload_error)

    source = str(payload.get("pipeline_py") or "").strip()
    required_packages = [
        str(item) for item in plan.get("required_packages") or [] if str(item).strip()
    ]
    allowed_packages = merge_requirements(
        request.context.runtime_constraints.allowed_packages,
        required_packages,
    )
    requirements = normalize_requirements(
        payload.get("requirements"),
        allowed_packages,
        main_py=source,
        required_packages=required_packages,
    )
    allowed_requirements = {
        package_name(item) for item in allowed_packages if package_name(item)
    }
    declared_requirements = {
        package_name(item) for item in requirements if package_name(item)
    }
    validation.checks.append("pipeline_dependency_allowlist")
    for requirement in sorted(declared_requirements):
        if allowed_requirements and requirement not in allowed_requirements:
            validation.errors.append(
                "Pipeline requirement is not in the allowed package list: "
                f"{requirement}"
            )
    for import_root in sorted(imported_roots_from_python(source)):
        requirement = requirement_name_for_import(import_root)
        if (
            requirement
            and allowed_requirements
            and requirement not in allowed_requirements
        ):
            validation.errors.append(
                "Pipeline imports a package that is not allowed: "
                f"{import_root} ({requirement})"
            )
        elif requirement and requirement not in declared_requirements:
            validation.errors.append(
                "Pipeline imports third-party package "
                f"{import_root} but requirements are missing {requirement}"
            )
    node_functions = {
        str(node["flow_id"]): str(node["function_name"]) for node in plan["nodes"]
    }
    source_validation = validate_pipeline_source(source, node_functions)
    merge_validation_report(validation, source_validation)
    compiled_by_node: dict[str, str] = {}
    pipeline_program = ""
    if source_validation.status == "valid":
        try:
            compiled_nodes = compile_pipeline_nodes(source, node_functions)
            compiled_by_node = {item.flow_id: item.source for item in compiled_nodes}
            merge_validation_report(
                validation,
                validate_compiled_equivalence(
                    source,
                    compiled_nodes,
                    node_functions,
                ),
            )
            validation.checks.append("reviewed_implementation_plan_alignment")
            nodes_by_id = {node.flow_id: node for node in request.context.graph.nodes}
            for node_plan in plan["nodes"]:
                flow_id = str(node_plan["flow_id"])
                node = nodes_by_id[flow_id]
                inputs = [
                    FileDescriptor.model_validate(item)
                    for item in node_plan.get("inputs") or []
                ]
                validation.errors.extend(
                    source_semantic_errors(
                        node,
                        inputs,
                        compiled_by_node[flow_id],
                        expected_outputs=[
                            ExpectedArtifact.model_validate(item)
                            for item in node_plan.get("outputs") or []
                        ],
                        function_name=str(node_plan["function_name"]),
                    )
                )
            pipeline_program = compose_pipeline_program(source, plan)
        except PipelineCompilerError as exc:
            validation.errors.append(f"Pipeline compilation failed: {exc}")

    if validation.errors:
        validation.status = "invalid"
    elif request.options.validation_mode in {
        "unit",
        "edge",
        "pipeline_sample",
    }:
        defer_external_models = any(
            str((node.get("implementation_plan") or {}).get("model_id") or "").strip()
            for node in plan["nodes"]
        )
        input_files = deduplicated_pipeline_inputs(request)
        stage_callback = None
        if run is not None:
            loop = asyncio.get_running_loop()

            async def update_stage(stage: str) -> None:
                await set_running_pipeline_stage(
                    run,
                    stage,
                    progress_callback,
                )

            stage_callback = threadsafe_stage_callback(loop, update_stage)

        if defer_external_models:
            # Install the full requirements once, then run only the nodes
            # whose whole upstream closure is free of external models.
            if run is not None:
                await set_running_pipeline_stage(
                    run,
                    "dependency_validation",
                    progress_callback,
                )
            dependency_validation = await asyncio.to_thread(
                validate_pipeline_dependencies_with_docker,
                requirements=requirements,
                base_image=request.context.runtime_constraints.base_image,
            )
            merge_validation_report(validation, dependency_validation)

            executable_plan = model_free_executable_subplan(plan)
            if executable_plan["nodes"]:
                selected_flow_ids = {
                    str(node["flow_id"]) for node in executable_plan["nodes"]
                }
                isolated_source = isolate_pipeline_nodes(
                    source,
                    node_functions,
                    selected_flow_ids,
                )
                executable_program = compose_pipeline_program(
                    isolated_source,
                    executable_plan,
                )
                executable_requirements = requirements_for_model_free_subplan(
                    request,
                    executable_plan,
                    requirements,
                    isolated_source,
                    allowed_packages,
                )
                execution = await asyncio.to_thread(
                    validate_pipeline_program_with_docker,
                    pipeline_source=executable_program,
                    plan=executable_plan,
                    requirements=executable_requirements,
                    input_files=input_files,
                    base_image=request.context.runtime_constraints.base_image,
                    timeout_seconds=(
                        request.context.runtime_constraints.max_runtime_seconds
                        * max(1, len(executable_plan["nodes"]))
                    ),
                    network_allowed=False,
                    run_id=run.run_id if run is not None else None,
                    stage_callback=stage_callback,
                )
                if "model_free_subpipeline_sample_run" not in execution.checks:
                    execution.checks.append("model_free_subpipeline_sample_run")
                execution.warnings.append(
                    "Executed the model-free portion of the pipeline against "
                    "attached Source input files; external model nodes remain deferred."
                )
                merge_validation_report(validation, execution)
        else:
            execution = await asyncio.to_thread(
                validate_pipeline_program_with_docker,
                pipeline_source=pipeline_program,
                plan=plan,
                requirements=requirements,
                input_files=input_files,
                base_image=request.context.runtime_constraints.base_image,
                timeout_seconds=(
                    request.context.runtime_constraints.max_runtime_seconds
                    * max(1, len(plan["nodes"]))
                ),
                network_allowed=request.context.runtime_constraints.network_allowed,
                run_id=run.run_id if run is not None else None,
                stage_callback=stage_callback,
            )
            merge_validation_report(validation, execution)
    return requirements, compiled_by_node, validation


def failing_flow_ids(
    errors: list[str],
    node_functions: dict[str, str],
) -> set[str] | None:
    """The nodes that the validation errors name, when every error names one.

    Returns None when an error cannot be traced to a node function or when
    every node failed, so the whole module has to be repaired.
    """
    failing: set[str] = set()
    for error in errors:
        named = {
            flow_id
            for flow_id in [
                *re.findall(r"\bNode\s+([^:,\s]+)", error),
                *re.findall(r"\.runtime/([^/\s'\"]+)/main\.py", error),
            ]
            if flow_id in node_functions
        }
        named.update(
            flow_id
            for flow_id, function_name in node_functions.items()
            if error.startswith(function_name + " ")
        )
        if not named:
            return None
        failing.update(named)
    if not failing or len(failing) >= len(node_functions):
        return None
    return failing


def apply_node_repair(
    payload: dict[str, Any],
    patch: dict[str, Any],
    function_names: list[str],
    optional_names: list[str] | None = None,
) -> dict[str, Any]:
    """Put the repaired node functions into the previous pipeline payload.

    Every name in ``function_names`` must come back; a name in
    ``optional_names`` is replaced only when the reply holds it.
    """
    optional_names = optional_names or []
    patch = patch if isinstance(patch, dict) else {}
    helpers_py = str(patch.get("helpers_py") or "")
    functions = patch.get("functions")
    if str(patch.get("functions_py") or "").strip():
        # A code-block reply: the new definitions and helpers in one source.
        functions, helpers_py = split_node_functions(
            str(patch["functions_py"]), [*function_names, *optional_names]
        )
    if not isinstance(functions, dict):
        raise PipelineCompilerError("Node repair payload is missing functions.")
    missing = [name for name in function_names if not str(functions.get(name) or "").strip()]
    if missing:
        raise PipelineCompilerError(
            "Node repair payload is missing functions: " + ", ".join(missing)
        )
    repaired = dict(payload)
    repaired["pipeline_py"] = replace_node_functions(
        str(payload.get("pipeline_py") or ""),
        {
            name: str(functions[name])
            for name in [*function_names, *optional_names]
            if str(functions.get(name) or "").strip()
        },
        helpers_py,
    )
    if isinstance(patch.get("requirements"), list):
        repaired["requirements"] = patch["requirements"]
    if isinstance(patch.get("notes"), list):
        repaired["notes"] = patch["notes"]
    return repaired


def model_written_parents(plan: dict[str, Any], flow_ids: set[str]) -> set[str]:
    """The nodes that feed ``flow_ids`` and whose code the model writes."""
    nodes = {str(node["flow_id"]): node for node in plan["nodes"]}
    parents = {
        str(parent)
        for flow_id in flow_ids
        for parent in nodes[flow_id].get("parents") or []
    } - flow_ids
    return {
        parent for parent in parents
        if parent in nodes
        and not is_input_node_kind(str((nodes[parent].get("descriptor") or {}).get("type") or ""))
    }


def repair_front(validation: ValidationReport, plan: dict[str, Any]) -> int:
    """How far the pipeline got: the position of the first failing node.

    -1 when the errors are not tied to a node (nothing ran).
    """
    order = [str(node["flow_id"]) for node in plan["nodes"]]
    named = failing_flow_ids(
        validation.errors,
        {str(node["flow_id"]): str(node["function_name"]) for node in plan["nodes"]},
    ) or set()
    failed = str(validation.evidence.get("failed_node") or "")
    if failed in order:
        named = {*named, failed}
    return min((order.index(flow_id) for flow_id in named), default=-1)


async def repair_pipeline_draft(
    llm_config,
    plan: dict[str, Any],
    payload: dict[str, Any],
    validation: ValidationReport,
    user_instruction: str,
    record_usage,
    tried_scopes: set[frozenset[str]],
    reply_format: str = "json",
    earlier_attempts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Repair only the failing node functions when the errors name them.

    The whole module is regenerated when the errors are not tied to nodes,
    when the same nodes already had a scoped repair in this run (the cause
    may be in another step), or when the scoped reply cannot be applied.
    """
    node_functions = {
        str(node["flow_id"]): str(node["function_name"]) for node in plan["nodes"]
    }
    scope = failing_flow_ids(validation.errors, node_functions)
    if scope and frozenset(scope) not in tried_scopes:
        tried_scopes.add(frozenset(scope))
        repair_functions = {flow_id: node_functions[flow_id] for flow_id in scope}
        feeders = model_written_parents(plan, scope)
        may_also_change = {flow_id: node_functions[flow_id] for flow_id in feeders}
        try:
            patch = await repair_pipeline_nodes_payload(
                llm_config,
                plan,
                payload,
                repair_functions,
                validation,
                user_instruction,
                record_usage,
                reply_format,
                earlier_attempts,
                may_also_change,
            )
            return apply_node_repair(
                payload,
                patch,
                sorted(repair_functions.values()),
                sorted(may_also_change.values()),
            )
        except (LLMGenerationError, PipelineCompilerError):
            # Fall back to regenerating the whole module below.
            pass
    return await repair_pipeline_payload(
        llm_config,
        plan,
        payload,
        validation,
        user_instruction,
        record_usage,
        reply_format,
        earlier_attempts,
    )


def model_free_executable_subplan(plan: dict[str, Any]) -> dict[str, Any]:
    """Select nodes whose complete dependency closure has no external model."""
    selected: set[str] = set()
    selected_nodes: list[dict[str, Any]] = []
    for node in plan.get("nodes") or []:
        flow_id = str(node.get("flow_id") or "")
        parents = {str(parent) for parent in node.get("parents") or []}
        model_id = str(
            (node.get("implementation_plan") or {}).get("model_id") or ""
        ).strip()
        if model_id or not parents.issubset(selected):
            continue
        selected.add(flow_id)
        selected_nodes.append(node)

    subset = dict(plan)
    subset["nodes"] = selected_nodes
    subset["edges"] = [
        edge
        for edge in plan.get("edges") or []
        if str(edge.get("source") or "") in selected
        and str(edge.get("target") or "") in selected
    ]
    return subset


def requirements_for_model_free_subplan(
    request: GeneratePipelineScriptsRequest,
    plan: dict[str, Any],
    requirements: list[str],
    source: str,
    allowed_packages: list[str],
) -> list[str]:
    """The requirements for running only the nodes of a sub-plan.

    Keeps the entries of ``requirements`` whose package ``source`` imports or
    a selected node's task needs, and adds the packages those tasks need
    (and ``jsonschema``), so that packages used only by the left-out nodes
    are not installed.
    """
    nodes_by_id = {node.flow_id: node for node in request.context.graph.nodes}
    required: list[list[str]] = []
    for node_plan in plan.get("nodes") or []:
        flow_id = str(node_plan["flow_id"])
        inputs = [
            FileDescriptor.model_validate(item)
            for item in node_plan.get("inputs") or []
        ]
        required.append(
            required_packages_for_node(nodes_by_id[flow_id], inputs)
        )
    return requirements_for_compiled_source(
        requirements,
        allowed_packages,
        source=source,
        required_packages=merge_requirements(["jsonschema>=4.23,<5"], *required),
    )


def deterministic_pipeline_payload(plan: dict[str, Any]) -> dict[str, Any]:
    """A whole-pipeline payload written without a model, in the shape of a model reply.

    The module comes from ``deterministic_pipeline_source(plan)``. It is the
    fallback used when ``options.allow_deterministic_fallback`` is set.
    """
    return {
        "pipeline_py": deterministic_pipeline_source(plan),
        "requirements": [],
        "nodes": [
            {
                "flow_id": node["flow_id"],
                "function_name": node["function_name"],
            }
            for node in plan["nodes"]
        ],
        "notes": ["Deterministic pipeline-level fallback implementation."],
    }


def pipeline_payload_shape_error(
    payload: dict[str, Any],
    plan: dict[str, Any],
) -> str | None:
    """An error message when the payload is not a dict or has no ``pipeline_py``, else None.

    ``plan`` is not used.
    """
    if not isinstance(payload, dict):
        return "Pipeline generation payload must be an object."
    if not str(payload.get("pipeline_py") or "").strip():
        return "Pipeline generation payload is missing non-empty pipeline_py."
    return None


def normalize_pipeline_payload(
    payload: dict[str, Any],
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Return a copy of the payload with the fields the compiler owns reset.

    Missing or non-list ``requirements`` and ``notes`` become empty lists,
    ``nodes`` is rebuilt from the plan (the model cannot change it), and in
    ``pipeline_py`` the functions of nodes that have a trusted adapter are
    replaced by the compiler-owned adapter code (``apply_trusted_adapters``).
    """
    normalized = dict(payload) if isinstance(payload, dict) else {}
    if not isinstance(normalized.get("requirements"), list):
        normalized["requirements"] = []
    if not isinstance(normalized.get("notes"), list):
        normalized["notes"] = []
    source = str(normalized.get("pipeline_py") or "")
    if source.strip():
        normalized["pipeline_py"] = apply_trusted_adapters(source, plan)
    normalized["nodes"] = [
        {
            "flow_id": node["flow_id"],
            "function_name": node["function_name"],
        }
        for node in plan["nodes"]
    ]
    return normalized


def deduplicated_pipeline_inputs(
    request: GeneratePipelineScriptsRequest,
) -> list[FileDescriptor]:
    """The files attached to the graph's nodes, each (node, filename) pair once, in graph order."""
    files: list[FileDescriptor] = []
    seen: set[tuple[str, str]] = set()
    for node in request.context.graph.nodes:
        for descriptor in node.files:
            key = (node.flow_id, descriptor.filename)
            if key not in seen:
                files.append(descriptor)
                seen.add(key)
    return files


def compile_failure_node_source(flow_id: str) -> str:
    """A ``main.py`` for a node whose function could not be compiled; it raises RuntimeError when run."""
    return "\n".join(
        [
            "def main():",
            (
                "    raise RuntimeError("
                f"{f'Canonical pipeline compilation failed for {flow_id!r}'!r})"
            ),
            "",
            'if __name__ == "__main__":',
            "    main()",
            "",
        ]
    )


async def generate_pipeline_script_bundles_node_first(
    request: GeneratePipelineScriptsRequest,
    *,
    run_id: str | None = None,
    progress_callback: PipelineProgressCallback | None = None,
    start_from_flow_id: str | None = None,
    seed_nodes: list[PipelineGeneratedNode] | None = None,
    target_flow_ids: set[str] | None = None,
) -> GeneratePipelineScriptsResponse:
    """Generate, validate and repair each node on its own, in topological order.

    First drafts of the nodes to generate may come from one batched model
    request; source and destination nodes get the compiler-owned adapters as
    their draft. Each node then goes through :func:`generate_node_script_bundle`,
    whose ``LLMGenerationError`` is not caught here. In the
    validation modes ``unit``, ``edge`` and ``pipeline_sample`` a valid node
    is run in Docker, and its real outputs become the input samples of the
    nodes after it.

    Nodes before ``start_from_flow_id``, and nodes outside ``target_flow_ids``
    when it is given, are not regenerated: their artifact is taken from
    ``seed_nodes`` (it must have a valid validation report) and, in the modes
    above, run again to produce the outputs for later nodes. The run stops at
    the first invalid node; every later non-config node in topological order
    (not only its descendants) is recorded as skipped.

    Raises ``ValueError`` when ``start_from_flow_id`` or a target is unknown
    or a config node, when a node to reuse has no valid artifact in
    ``seed_nodes``, or when planning fails (see
    :func:`build_pipeline_generation_plan`).
    """
    complete_plan, planned_contexts = build_pipeline_generation_plan(request)
    planned_nodes = {node["flow_id"]: node for node in complete_plan["nodes"]}
    ordered_ids = topological_order(request.context.graph)
    nodes_by_id = {node.flow_id: node for node in request.context.graph.nodes}
    if start_from_flow_id:
        if start_from_flow_id not in nodes_by_id:
            raise ValueError(
                f"Cannot resume pipeline generation: node {start_from_flow_id} not found"
            )
        if nodes_by_id[start_from_flow_id].type == "config":
            raise ValueError("Cannot resume pipeline generation from a config node")
    if target_flow_ids:
        unknown_targets = sorted(target_flow_ids.difference(nodes_by_id))
        if unknown_targets:
            raise ValueError(
                "Cannot target pipeline generation for unknown nodes: "
                + ", ".join(unknown_targets)
            )
        config_targets = sorted(
            flow_id
            for flow_id in target_flow_ids
            if nodes_by_id[flow_id].type == "config"
        )
        if config_targets:
            raise ValueError(
                "Config nodes cannot receive runtime bundles: "
                + ", ".join(config_targets)
            )
    run = PipelineGenerationRun(
        run_id=run_id or uuid.uuid4().hex,
        current_stage="preparing_nodes",
    )

    async def record_usage(usage: GenerationUsage) -> None:
        if run.generation_usage is None:
            run.generation_usage = GenerationUsage()
        run.generation_usage.add(usage)
        await emit_pipeline_progress(progress_callback, run)

    edge_contracts: list[EdgeDataContract] = []
    outputs_by_node: dict[str, list[ExpectedArtifact]] = {}
    handoff_outputs_by_node: dict[str, list[FileDescriptor]] = {}
    generated_nodes: list[PipelineGeneratedNode] = []
    reusable_artifacts = {
        item.flow_id: item.generated_artifact
        for item in seed_nodes or []
        if item.generated_artifact.validation_report.status == "valid"
    }
    resume_started = start_from_flow_id is None

    await emit_pipeline_progress(progress_callback, run)

    to_generate = nodes_to_generate(
        ordered_ids, nodes_by_id, start_from_flow_id, target_flow_ids
    )
    boundary_drafts = boundary_node_payloads(complete_plan, to_generate)
    drafts = await draft_nodes_in_one_request(
        request,
        [flow_id for flow_id in to_generate if flow_id not in boundary_drafts],
        planned_contexts,
        planned_nodes,
        run.run_id,
        record_usage,
    )
    drafts.update(boundary_drafts)

    with validation_workspace(f"pipeline-run-{run.run_id}") as handoff_tmp:
        handoff_root = Path(handoff_tmp)
        for flow_id in ordered_ids:
            node = nodes_by_id[flow_id]
            if node.type == "config":
                continue
            is_before_resume_target = (
                not resume_started and flow_id != start_from_flow_id
            )
            is_outside_target_scope = bool(
                target_flow_ids and flow_id not in target_flow_ids
            )
            if flow_id == start_from_flow_id:
                resume_started = True

            parent_ids = [
                edge.source
                for edge in request.context.graph.edges
                if edge.target == flow_id and edge.source in outputs_by_node
            ]
            child_ids = [
                edge.target
                for edge in request.context.graph.edges
                if edge.source == flow_id
            ]
            upstream_contracts = [
                {
                    "source_node_id": parent_id,
                    "outputs": [
                        output.model_dump(mode="json")
                        for output in outputs_by_node.get(parent_id, [])
                    ],
                }
                for parent_id in parent_ids
            ]
            # The planned inputs; when the parent ran in Docker and exactly one
            # of its produced files matches, that file's sample is used.
            inherited_inputs: list[FileDescriptor] = []
            for edge in request.context.graph.edges:
                if edge.target != flow_id or edge.source not in outputs_by_node:
                    continue
                planned = [item for item in planned_contexts[flow_id].available_inputs
                           if item.connection_id == (edge.id or f"{edge.source}:{edge.source_port}->{edge.target}:{edge.target_port}")]
                materialized = handoff_outputs_by_node.get(edge.source, [])
                for descriptor in planned:
                    produced = [
                        item for item in materialized
                        if len(materialized) == 1
                        or Path(str(item.filename or "")).name == Path(descriptor.filename).name
                    ]
                    sample = produced[0].sample if len(produced) == 1 else descriptor.sample
                    inherited_inputs.append(descriptor.model_copy(update={"sample": sample}))
            available_inputs = [*node.files, *inherited_inputs]
            node_required_packages = required_packages_for_node(
                node,
                available_inputs,
            )
            node_runtime_constraints = request.context.runtime_constraints.model_copy(
                update={
                    "allowed_packages": merge_requirements(
                        request.context.runtime_constraints.allowed_packages,
                        node_required_packages,
                    )
                }
            )
            context = GenerationContext(
                target_node=node,
                pipeline={
                    **request.context.pipeline,
                    "upstream_contracts": upstream_contracts,
                    "downstream_contracts": planned_nodes[flow_id]["downstream_contracts"],
                    "generation_mode": "pipeline",
                    "generation_run_id": run.run_id,
                },
                graph=GraphContext(
                    nodes=request.context.graph.nodes,
                    edges=request.context.graph.edges,
                    upstream_nodes=parent_ids,
                    downstream_nodes=child_ids,
                ),
                available_inputs=available_inputs,
                expected_outputs=planned_contexts[flow_id].expected_outputs,
                runtime_constraints=node_runtime_constraints,
            )

            if is_before_resume_target or is_outside_target_scope:
                # Replay: reuse the earlier artifact instead of generating.
                artifact = reusable_artifacts.get(flow_id)
                if artifact is None:
                    raise ValueError(
                        "Cannot reuse node "
                        f"{flow_id}: a complete valid runtime artifact is required"
                    )
                artifact = artifact.model_copy(deep=True)
                step = PipelineGenerationRunStep(
                    flow_id=flow_id,
                    status="running",
                    stage="replaying",
                    attempts=0,
                    inputs=available_inputs,
                    validation_report=artifact.validation_report,
                )
                run.steps.append(step)
                await emit_pipeline_progress(progress_callback, run)
                if request.options.validation_mode in {
                    "unit",
                    "edge",
                    "pipeline_sample",
                }:
                    loop = asyncio.get_running_loop()

                    async def update_replay_stage(
                        stage: str,
                        current_step: PipelineGenerationRunStep = step,
                    ) -> None:
                        current_step.stage = stage
                        await emit_pipeline_progress(progress_callback, run)

                    execution = await asyncio.to_thread(
                        execute_node_with_docker_handoff,
                        flow_id=flow_id,
                        artifact=artifact,
                        input_files=available_inputs,
                        handoff_dir=handoff_root / flow_id,
                        timeout_seconds=request.context.runtime_constraints.max_runtime_seconds,
                        run_id=run.run_id,
                        stage_callback=threadsafe_stage_callback(
                            loop,
                            update_replay_stage,
                        ),
                    )
                    merge_validation_report(
                        artifact.validation_report,
                        execution.validation_report,
                    )
                    artifact.files = files_with_validation_report(
                        artifact.files,
                        artifact.validation_report,
                    )
                    step.validation_report = artifact.validation_report
                    step.outputs = execution.outputs
                step.status = (
                    "valid"
                    if artifact.validation_report.status == "valid"
                    else "invalid"
                )
                step.stage = (
                    "reused_validated_bundle"
                    if step.status == "valid"
                    else "failed"
                )
                generated_nodes.append(
                    PipelineGeneratedNode(
                        flow_id=flow_id,
                        generated_artifact=artifact,
                    )
                )
                outputs_by_node[flow_id] = artifact.data_contract.outputs
                if step.outputs:
                    handoff_outputs_by_node[flow_id] = step.outputs
                await emit_pipeline_progress(progress_callback, run)
                if step.status == "invalid":
                    append_skipped_steps(run, ordered_ids, nodes_by_id, flow_id)
                    await emit_pipeline_progress(progress_callback, run)
                    break
                continue

            step = PipelineGenerationRunStep(
                flow_id=flow_id,
                status="running",
                stage="generating",
                inputs=available_inputs,
            )
            run.steps.append(step)
            await emit_pipeline_progress(progress_callback, run)
            node_response = await generate_node_script_bundle(
                GenerateNodeScriptRequest(
                    context=context,
                    # Preserve the requested validation level here so runtime
                    # failures participate in the node generator's repair loop.
                    # The following handoff execution still materializes the
                    # validated artifact for downstream nodes.
                    options=request.options,
                    llm_config=request.llm_config,
                ),
                usage_callback=record_usage,
                draft_payload=drafts.get(flow_id),
            )
            artifact = node_response.generated_artifact
            step.stage = "static_validation"
            step.validation_report = artifact.validation_report
            await emit_pipeline_progress(progress_callback, run)

            if (
                artifact.validation_report.status == "valid"
                and request.options.validation_mode
                in {
                    "unit",
                    "edge",
                    "pipeline_sample",
                }
            ):
                step.stage = "dependency_validation"
                await emit_pipeline_progress(progress_callback, run)
                loop = asyncio.get_running_loop()

                async def update_node_stage(
                    stage: str,
                    current_step: PipelineGenerationRunStep = step,
                ) -> None:
                    current_step.stage = stage
                    await emit_pipeline_progress(progress_callback, run)

                execution = await asyncio.to_thread(
                    execute_node_with_docker_handoff,
                    flow_id=flow_id,
                    artifact=artifact,
                    input_files=available_inputs,
                    handoff_dir=handoff_root / flow_id,
                    timeout_seconds=request.context.runtime_constraints.max_runtime_seconds,
                    run_id=run.run_id,
                    stage_callback=threadsafe_stage_callback(
                        loop,
                        update_node_stage,
                    ),
                )
                merge_validation_report(
                    artifact.validation_report,
                    execution.validation_report,
                )
                artifact.files = files_with_validation_report(
                    artifact.files,
                    artifact.validation_report,
                )
                step.validation_report = artifact.validation_report
                step.outputs = execution.outputs
                await emit_pipeline_progress(progress_callback, run)

            step.status = (
                "valid" if artifact.validation_report.status == "valid" else "invalid"
            )
            step.stage = "complete" if step.status == "valid" else "failed"
            generated_nodes.append(
                PipelineGeneratedNode(
                    flow_id=flow_id,
                    generated_artifact=artifact,
                )
            )
            outputs_by_node[flow_id] = artifact.data_contract.outputs
            if step.outputs:
                handoff_outputs_by_node[flow_id] = step.outputs
            await emit_pipeline_progress(progress_callback, run)

            if step.status == "invalid":
                append_skipped_steps(run, ordered_ids, nodes_by_id, flow_id)
                await emit_pipeline_progress(progress_callback, run)
                break

    integration_validation = pipeline_contract_validation(
        generated_nodes,
        request.options.validation_mode,
    )
    for step in run.steps:
        if step.validation_report is not None:
            merge_validation_report(integration_validation, step.validation_report)
    run.status = "invalid" if integration_validation.status == "invalid" else "valid"
    run.current_stage = "complete"
    run.stage_started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    run.errors = list(integration_validation.errors)
    run.warnings = list(integration_validation.warnings)
    await emit_pipeline_progress(progress_callback, run)
    edge_contracts = build_edge_contracts(request.context.graph, generated_nodes)
    return GeneratePipelineScriptsResponse(
        nodes=generated_nodes,
        edges=edge_contracts,
        integration_validation=integration_validation,
        generation_run=run,
    )


def boundary_node_payloads(
    plan: dict[str, Any],
    flow_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Compiler-owned programs for the source and destination nodes.

    Whole-pipeline generation never asks the model for these nodes: it
    replaces them with trusted adapters. Node-first uses the same code, so a
    source or destination behaves the same whichever way it was generated.
    """
    boundary = [
        node for node in plan["nodes"]
        if node["flow_id"] in flow_ids
        and (
            is_input_node_kind(str((node.get("descriptor") or {}).get("type") or ""))
            or is_output_node_kind(str((node.get("descriptor") or {}).get("type") or ""))
        )
    ]
    if not boundary:
        return {}
    node_functions = {
        str(node["flow_id"]): str(node["function_name"]) for node in plan["nodes"]
    }
    try:
        source = apply_trusted_adapters(deterministic_pipeline_source(plan), plan)
        compiled = {
            item.flow_id: item.source
            for item in compile_pipeline_nodes(source, node_functions)
        }
    except PipelineCompilerError:
        return {}
    return {
        node["flow_id"]: {
            "main_py": compiled[node["flow_id"]],
            "requirements": [],
            "implementation_plan": node.get("implementation_plan") or {},
            "outputs": node["outputs"],
            "notes": ["Compiler-owned boundary adapter."],
        }
        for node in boundary
        if compiled.get(node["flow_id"])
    }


def nodes_to_generate(
    ordered_ids: list[str],
    nodes_by_id: dict[str, Any],
    start_from_flow_id: str | None,
    target_flow_ids: set[str] | None,
) -> list[str]:
    """The nodes a node-first run generates; the others are replayed."""
    selected: list[str] = []
    started = start_from_flow_id is None
    for flow_id in ordered_ids:
        if nodes_by_id[flow_id].type == "config":
            continue
        if flow_id == start_from_flow_id:
            started = True
        if started and not (target_flow_ids and flow_id not in target_flow_ids):
            selected.append(flow_id)
    return selected


async def draft_nodes_in_one_request(
    request: GeneratePipelineScriptsRequest,
    flow_ids: list[str],
    planned_contexts: dict[str, GenerationContext],
    planned_nodes: dict[str, dict[str, Any]],
    run_id: str,
    record_usage,
) -> dict[str, dict[str, Any]]:
    """First drafts for every node to generate, from one model request.

    One request per node resends the whole graph each time. The batch is
    written from the planned contracts, before any upstream node has run, so
    a draft does not see samples of real upstream output; each node is still
    validated and repaired on its own, and a repair does see them. A node
    missing from the reply, or a failed batch, is generated on its own.
    """
    if (
        len(flow_ids) < 2
        or request.llm_config is None
        or not request.options.batch_node_drafts
    ):
        return {}
    requests = []
    for flow_id in flow_ids:
        planned = planned_contexts[flow_id]
        requests.append(
            GenerateNodeScriptRequest(
                context=planned.model_copy(
                    update={
                        "pipeline": {
                            **planned.pipeline,
                            "downstream_contracts": planned_nodes[flow_id][
                                "downstream_contracts"
                            ],
                            "generation_mode": "pipeline",
                            "generation_run_id": run_id,
                        },
                        "expected_outputs": [
                            item if item.filename else item.model_copy(
                                update={"filename": artifact_filename(flow_id, item)}
                            )
                            for item in planned.expected_outputs
                        ],
                    }
                ),
                options=request.options,
                llm_config=request.llm_config,
            )
        )
    try:
        return await generate_node_payloads(
            request.llm_config, requests, record_usage
        )
    except LLMGenerationError:
        return {}


async def run_pipeline_docker_validation(
    pipeline_flow_ids: list[str],
    artifacts_by_node: dict[str, GeneratedArtifact],
    contexts_by_node: dict[str, GenerationContext],
    timeout_seconds: int,
) -> ValidationReport:
    """Run already generated node bundles one after another in Docker and check the handoffs.

    The nodes run in the order of ``pipeline_flow_ids`` (a flow id without an
    artifact is skipped); the outputs of a node that ran successfully become
    the inputs of the nodes connected to it, and a node's own attached files
    (``contexts_by_node[flow_id].target_node.files``) are its root inputs.
    ``timeout_seconds`` is the time limit per node container. The work runs
    in a worker thread. The report has status ``not_run`` when Docker
    validation is disabled.
    """
    return await asyncio.to_thread(
        validate_pipeline_with_docker,
        ordered_flow_ids=pipeline_flow_ids,
        artifacts_by_node=artifacts_by_node,
        root_inputs_by_node={
            flow_id: context.target_node.files
            for flow_id, context in contexts_by_node.items()
        },
        timeout_seconds=timeout_seconds,
    )


def pipeline_contract_validation(
    generated_nodes: list[PipelineGeneratedNode],
    validation_mode: str,
) -> ValidationReport:
    """The integration report of a node-first run, built from the node reports.

    Invalid with one error per node whose validation report is not valid.
    A warning that pipeline-level execution was not checked is added unless
    ``validation_mode`` is ``edge`` or ``pipeline_sample``.
    """
    invalid_nodes = [
        item.flow_id
        for item in generated_nodes
        if item.generated_artifact.validation_report.status != "valid"
    ]
    return ValidationReport(
        status="invalid" if invalid_nodes else "valid",
        checks=[
            "graph_topological_order",
            "node_contract_generation",
            "edge_contract_propagation",
        ],
        errors=[
            f"Node {flow_id} did not produce a valid generated artifact."
            for flow_id in invalid_nodes
        ],
        warnings=(
            []
            if validation_mode in {"edge", "pipeline_sample"}
            else ["Pipeline-level execution validation is not enabled."]
        ),
    )


def first_failed_flow_id(errors: list[str]) -> str | None:
    """The flow id named by the first error of the form ``Node <id>: ...`` or ``Node <id> did not produce ...``.

    Errors are read in list order; None when no error has either form.
    """
    for error in errors:
        match = re.search(r"\bNode\s+([^:\s]+):", error)
        if match:
            return match.group(1)
        match = re.search(r"\bNode\s+([^:\s]+)\s+did not produce", error)
        if match:
            return match.group(1)
    return None


def replace_generated_node(
    generated_nodes: list[PipelineGeneratedNode],
    flow_id: str,
    artifact: GeneratedArtifact,
) -> None:
    """Replace, in place, the first entry for ``flow_id`` with one that holds ``artifact``.

    Does nothing when no entry has that flow id.
    """
    for index, item in enumerate(generated_nodes):
        if item.flow_id == flow_id:
            generated_nodes[index] = PipelineGeneratedNode(
                flow_id=flow_id,
                generated_artifact=artifact,
            )
            return


def files_with_validation_report(
    files: list[GeneratedFile],
    validation: ValidationReport,
) -> list[GeneratedFile]:
    """A copy of ``files`` whose ``validation-report.json`` (last in the list) is written from ``validation``."""
    return [
        *[item for item in files if item.filename != "validation-report.json"],
        GeneratedFile(
            filename="validation-report.json",
            content=validation.model_dump_json(indent=2) + "\n",
            content_type="application/json",
        ),
    ]


def append_skipped_steps(
    run: PipelineGenerationRun,
    ordered_ids: list[str],
    nodes_by_id: dict[str, Any],
    failed_flow_id: str,
) -> None:
    """Add a ``skipped`` step for every non-config node after ``failed_flow_id`` in ``ordered_ids``.

    The steps get the stage ``blocked_by_<failed_flow_id>``. Every later node
    is added, not only the descendants of the failed node. Nothing is added
    when ``failed_flow_id`` is not in ``ordered_ids``.
    """
    try:
        start_index = ordered_ids.index(failed_flow_id) + 1
    except ValueError:
        return
    for flow_id in ordered_ids[start_index:]:
        node = nodes_by_id.get(flow_id)
        if node is None or node.type == "config":
            continue
        run.steps.append(
            PipelineGenerationRunStep(
                flow_id=flow_id,
                status="skipped",
                stage=f"blocked_by_{failed_flow_id}",
            )
        )


def build_edge_contracts(
    graph: GraphContext,
    generated_nodes: list[PipelineGeneratedNode],
) -> list[EdgeDataContract]:
    """One contract per graph edge whose source node was generated, with the artifacts the edge carries.

    The artifacts are the source's declared outputs bound to the edge's
    source port (see :func:`outputs_for_port`). Edges from nodes that were
    not generated, for example after a failed node, are left out.
    """
    outputs_by_node = {
        item.flow_id: item.generated_artifact.data_contract.outputs
        for item in generated_nodes
    }
    return [
        EdgeDataContract(
            source=edge.source,
            target=edge.target,
            connection_id=edge.id or f"{edge.source}:{edge.source_port}->{edge.target}:{edge.target_port}",
            source_port=edge.source_port,
            target_port=edge.target_port,
            outputs=outputs_for_port(outputs_by_node.get(edge.source, []), edge.source_port),
        )
        for edge in graph.edges
        if edge.source in outputs_by_node
    ]


def files_from_payload(
    request: GenerateNodeScriptRequest,
    payload: dict[str, Any],
) -> list[GeneratedFile]:
    """Build a node's files from a node payload (a model reply or a fallback).

    The files are ``main.py``, ``requirements.txt`` and
    ``node-manifest.json``, and for ``task``, ``action`` and ``custom`` nodes
    also ``inlumen.task.json`` (left out when its contract is not valid; the
    validation then reports the problem). An empty ``main_py`` is replaced by
    the deterministic fallback script. The requirements always include
    ``jsonschema``. Writes nothing to disk.
    """
    main_py = str(payload.get("main_py") or "").strip()
    if not main_py:
        main_py = fallback_script_payload(request)["main_py"]

    requirements = normalize_requirements(
        payload.get("requirements"),
        merge_requirements(
            request.context.runtime_constraints.allowed_packages,
            required_packages_for_node(
                request.context.target_node,
                request.context.available_inputs,
            ),
        ),
        main_py=main_py,
        required_packages=required_packages_for_node(
            request.context.target_node,
            request.context.available_inputs,
        ),
    )
    requirements = merge_requirements(requirements, ["jsonschema>=4.23,<5"])
    requirements_txt = "\n".join(requirements)
    if requirements_txt:
        requirements_txt += "\n"

    manifest = node_manifest(request, payload, requirements)
    files = [
        GeneratedFile(
            filename="main.py", content=main_py + "\n", content_type="text/x-python"
        ),
        GeneratedFile(filename="requirements.txt", content=requirements_txt),
        GeneratedFile(
            filename="node-manifest.json",
            content=json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            content_type="application/json",
        ),
    ]

    if request.context.target_node.type in {"task", "action", "custom"}:
        try:
            files.append(GeneratedFile(filename="inlumen.task.json", content=json.dumps(public_manifest(manifest["data_contract"], models=manifest.get("model_requirements")), indent=2) + "\n", content_type="application/json"))
        except ArtifactContractError:
            pass  # The shared validator reports this for the normal repair loop.
    return files


def normalize_requirements(
    raw: Any,
    allowed_packages: list[str],
    *,
    main_py: str = "",
    required_packages: list[str] | None = None,
) -> list[str]:
    """The requirement lines for a node or pipeline, without dropping any declaration.

    ``raw`` is the model's ``requirements`` value (None, one entry or a list).
    The result holds ``required_packages`` first, then every ``raw`` entry as
    written; when ``allowed_packages`` lists the same package with another
    specifier, that allowlist entry is added after it. Then the allowlist
    entries of third-party packages that ``main_py`` imports and nothing
    declares are added. Exact duplicates are removed and the order is kept.
    Entries that are not allowed stay in the list, so that validation reports
    them.
    """
    raw = [] if raw is None else raw if isinstance(raw, list) else [raw]
    allowed_by_name = {package_name(item): str(item).strip() for item in allowed_packages if package_name(item)}
    requirements = []
    for item in [*(required_packages or []), *raw]:
        # Preserve each declaration. Invalid/unlisted entries are reported by
        # package validation and the repair loop, never silently discarded.
        text = str(item).strip()
        requirements.append(text)
        allowed = allowed_by_name.get(package_name(text))
        if allowed and allowed != text:
            requirements.append(allowed)
    declared = {package_name(item) for item in requirements}
    for inferred in infer_requirements_from_imports(main_py, allowed_by_name):
        if package_name(inferred) not in declared:
            requirements.append(inferred)
    return list(dict.fromkeys(requirements))


def merge_requirements(*groups: list[str]) -> list[str]:
    """Join requirement lists: entries stripped, empty ones and exact duplicates dropped, first order kept."""
    return list(dict.fromkeys(str(item).strip() for group in groups for item in group if str(item).strip()))


def requirements_for_compiled_source(
    raw: Any,
    allowed_packages: list[str],
    *,
    source: str,
    required_packages: list[str],
) -> list[str]:
    """The requirements of one piece of compiled source, taken from a wider list.

    Used to give each compiled node, or a sub-pipeline, only the part of the
    whole pipeline's requirements it needs: an entry of ``raw`` is kept only
    when ``source`` imports its package or it is in ``required_packages``.
    The rest is as in :func:`normalize_requirements`. A ``raw`` that is not a
    list is ignored.
    """
    imported = {
        requirement_name_for_import(root) for root in imported_roots_from_python(source)
    }
    required_names = {
        package_name(item) for item in required_packages if package_name(item)
    }
    raw_items = raw if isinstance(raw, list) else []
    relevant_raw = [
        str(item)
        for item in raw_items
        if package_name(str(item)) in imported | required_names
    ]
    return normalize_requirements(
        relevant_raw,
        allowed_packages,
        main_py=source,
        required_packages=required_packages,
    )


def infer_requirements_from_imports(
    main_py: str,
    allowed_by_name: dict[str, str],
) -> list[str]:
    """The allowlist entries of the third-party packages that ``main_py`` imports.

    ``allowed_by_name`` maps a package name to its allowlist entry (with its
    version specifier). Imported packages that are not in the allowlist are
    left out. The result is ordered by import name.
    """
    if not main_py or not allowed_by_name:
        return []
    requirements: list[str] = []
    for import_root in sorted(imported_roots_from_python(main_py)):
        name = requirement_name_for_import(import_root)
        if name and name in allowed_by_name:
            requirements.append(allowed_by_name[name])
    return requirements


def declared_outputs(payload: dict[str, Any]) -> tuple[list[ExpectedArtifact], list[str]]:
    """The outputs a model reply declares, and an error for each unusable one.

    A reply is model text: a declaration without a name or a kind is reported
    for the repair loop instead of ending the run.
    """
    outputs: list[ExpectedArtifact] = []
    errors: list[str] = []
    items = payload.get("outputs")
    for index, item in enumerate(items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            continue
        try:
            outputs.append(ExpectedArtifact.model_validate(item))
        except ValueError as exc:
            fields = sorted(
                {".".join(str(part) for part in error["loc"]) for error in exc.errors()}
            ) if hasattr(exc, "errors") else []
            errors.append(
                f"outputs[{index}] is not a valid artifact declaration"
                + (f" (missing or invalid: {', '.join(fields)})" if fields else "")
                + ". Each output needs a name and a kind."
            )
    return outputs, errors


def data_contract_from_payload(
    request: GenerateNodeScriptRequest,
    payload: dict[str, Any],
) -> DataContract:
    """The node's data contract: its available inputs and its outputs.

    The outputs are the planned ``context.expected_outputs`` when there are
    any; otherwise the outputs the payload declares, where unusable
    declarations are dropped without an error (:func:`build_and_validate_node`
    reports them). An input without a kind is declared as ``binary``.
    """
    if request.context.expected_outputs:
        outputs = request.context.expected_outputs
    else:
        outputs = declared_outputs(payload)[0]
    return DataContract(
        inputs=[
            ExpectedArtifact(
                source_node=file.source_node,
                connection_id=file.connection_id,
                target_port=file.target_port,
                representation=file.representation,
                members=file.members,
                name=Path(file.filename).stem
                if "/" in file.filename
                else file.filename,
                kind=file.kind or "binary",
                format=file.format,
                filename=file.filename,
                columns=file.columns,
                required_columns=file.required_columns,
                schema=file.schema,
                semantic_role=file.semantic_role,
                description="Available input file",
            )
            for file in request.context.available_inputs
        ],
        outputs=outputs,
    )


def node_manifest(
    request: GenerateNodeScriptRequest,
    payload: dict[str, Any],
    requirements: list[str],
) -> dict[str, Any]:
    """The content of ``node-manifest.json`` for a generated node.

    It records the generator, entry point, I/O contract, runtime limits,
    dependencies, data contract and implementation plan. The plan comes from
    the node's reviewed task profile, or from the payload when the profile
    has none. ``model_requirements`` lists the plan's model only when the
    plan names both ``model_id`` and ``model_revision``.
    """
    flow_id = request.context.target_node.flow_id
    implementation_plan = (
        implementation_plan_for_node(
            request.context.target_node,
            request.context.available_inputs,
        )
        or (
            dict(payload["implementation_plan"])
            if isinstance(payload.get("implementation_plan"), dict)
            else {}
        )
    )
    model_requirements = (
        [
            {
                "model_id": implementation_plan["model_id"],
                "model_revision": implementation_plan["model_revision"],
                "runtime": "local",
                "adapter_id": implementation_plan.get("adapter_id") or "generated-model",
                "model_variants": implementation_plan.get("model_variants") or {},
                "runtime_selection": implementation_plan.get("runtime_selection") or {},
            }
        ]
        if implementation_plan.get("model_id") and implementation_plan.get("model_revision")
        else []
    )
    capabilities = {
        "schema_version": "inlumen.task-capability@1",
        "mode": "batch",
        "execution": {"adapter": "manifest"},
        "input": {"delivery": "manifest"},
        "output": {"discovery": "manifest", "target": "directory"},
        "dependencies": {"python": requirements, "system": []},
        "models": model_requirements,
        "resources": {},
        "secrets": [],
        "side_effects": [],
    }
    return {
        "schema_version": 1,
        "node_type": request.context.target_node.type,
        "flow_id": flow_id,
        "generator": "inlumen-codegen-service",
        "generator_version": GENERATOR_VERSION,
        "entrypoint": ["python", "/app/main.py"],
        # Generated scripts already implement the portable manifest ABI.  Keep
        # that fact beside the uploaded-task contracts so deployment targets
        # treat generated and user-supplied Task implementations identically.
        "io_contract": {
            "schema_version": "inlumen.task-io@1",
            "execution": {"adapter": "manifest"},
            "input": {"delivery": "manifest"},
            "output": {"discovery": "manifest", "target": "directory"},
        },
        "capabilities": capabilities,
        "model_requirements": model_requirements,
        "runtime": {
            "language": "python",
            "python_version": request.context.runtime_constraints.python_version,
            "base_image": request.context.runtime_constraints.base_image,
            "network_allowed": request.context.runtime_constraints.network_allowed,
            "max_runtime_seconds": request.context.runtime_constraints.max_runtime_seconds,
        },
        "dependencies": requirements,
        "implementation_plan": implementation_plan,
        "data_contract": data_contract_from_payload(request, payload).model_dump(
            mode="json"
        ),
        "notes": payload.get("notes") if isinstance(payload.get("notes"), list) else [],
    }


def sanitize_fragment(value: str) -> str:
    """Make a value safe as a file name part: other characters than ``A-Za-z0-9_.-`` become ``-``.

    Leading and trailing dots and dashes are removed; ``"node"`` is returned
    when nothing is left.
    """
    text = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "")).strip(".-")
    return text or "node"


def outputs_for_port(outputs: list[ExpectedArtifact], port: str) -> list[ExpectedArtifact]:
    """Return the artifact a connection from ``port`` carries.

    A single declared artifact is routed to whichever port is active
    (control-flow branches); several artifacts are bound by their port.
    """
    if len(outputs) <= 1:
        return outputs
    return [output for output in outputs if output.port == port]


def _declared_output_artifacts(node) -> list[ExpectedArtifact] | None:
    for source in (node.implementation or {}, node.parameters or {}):
        plural = source.get("output_artifacts")
        if isinstance(plural, list) and plural:
            return [ExpectedArtifact.model_validate(item) for item in plural if isinstance(item, dict)]
        single = source.get("output_artifact")
        if isinstance(single, dict):
            return [ExpectedArtifact.model_validate(single)]
    return None


# Default file extension for an output port of a given type, when its name has none.
PORT_TYPE_EXTENSIONS = {"table": "csv", "json": "json", "text": "txt", "model": "pickle",
                        "image": "png", "audio": "wav", "video": "mp4", "document": "pdf"}


def _output_ports(node) -> list[dict[str, Any]]:
    """The node's output ports that have an id, typed or not."""
    outputs = (node.ports or {}).get("outputs") if isinstance(node.ports, dict) else None
    return [port for port in outputs or [] if isinstance(port, dict) and port.get("id")]


def _port_artifact(port: dict[str, Any]) -> ExpectedArtifact:
    """The artifact an output port carries when the node declares none.

    A typed port gives its kind; an untyped port gives the kind of the file
    extension in its name, or, with no extension, a directory the task fills
    with whatever the port carries.
    """
    port_type = parse_port_type(port.get("type"))
    port_id = str(port["id"])
    name = str(port.get("name") or port_id)
    common = {"port": port_id, "description": str(port.get("description") or "")}
    suffix = Path(name).suffix.lstrip(".")
    if port_type.many or (port_type.is_wildcard and not suffix):
        # A collection, or an untyped port with no extension: one directory.
        return ExpectedArtifact(
            name=sanitize_fragment(port_id).replace("-", "_").lower(), kind="directory",
            representation="directory", filename=port_id, **common)
    kind = port_type.kind if not port_type.is_wildcard else kind_for_filename(name)
    kind = kind if kind in get_args(ArtifactKind) else "binary"
    fmt = str(port.get("format") or suffix or PORT_TYPE_EXTENSIONS.get(kind, "bin"))
    filename = name if suffix else f"{port_id}.{fmt}"
    return ExpectedArtifact(
        name=sanitize_fragment(Path(filename).stem).replace("-", "_").lower() or port_id,
        kind=kind, format=fmt, filename=filename, schema=port.get("schema") or {}, **common)


def _port_output_artifacts(node) -> list[ExpectedArtifact]:
    """One artifact per typed output port, for a node with several typed ports and
    no declared artifacts: each port carries its own artifact, never one bundle."""
    ports = typed_output_ports(node.ports)
    if len(ports) < 2:
        return []
    return [_port_artifact(port) for port in ports]


def _one_output_per_port(node, outputs: list[ExpectedArtifact]) -> list[ExpectedArtifact]:
    """Give each output port of a node with several ports its own artifact.

    Used for nodes that declare no output artifacts. The planned outputs keep
    the ports they name; outputs without a known port go, in order, to the
    ports still free, and a port left without an output gets
    :func:`_port_artifact`. Planned outputs beyond the free ports are dropped:
    each port carries exactly one artifact. Names and paths are made distinct.
    """
    ports = _output_ports(node)
    port_ids = [str(port["id"]) for port in ports]
    if len(port_ids) < 2:
        return outputs
    by_port = {output.port: output for output in outputs if output.port in port_ids}
    if all(port_id in by_port for port_id in port_ids):
        return outputs
    loose = [output for output in outputs if output.port not in by_port or by_port[output.port] is not output]
    result: list[ExpectedArtifact] = []
    for port in ports:
        port_id = str(port["id"])
        if port_id in by_port:
            result.append(by_port[port_id])
        elif loose:
            result.append(loose.pop(0).model_copy(update={"port": port_id}))
        else:
            result.append(_port_artifact(port))
    names: set[str] = set()
    paths: set[str] = set()
    for index, output in enumerate(result):
        update: dict[str, Any] = {}
        tag = sanitize_fragment(output.port).replace("-", "_").lower()
        if output.name in names:
            update["name"] = f"{output.name}_{tag}"
        if _path_overlaps(output.filename, paths):
            stem, suffix = Path(output.filename).stem, Path(output.filename).suffix
            update["filename"] = f"{stem}_{tag}{suffix}"
        if update:
            result[index] = output = output.model_copy(update=update)
        names.add(output.name)
        paths.add(output.filename)
    return result


def _path_overlaps(filename: str, taken: set[str]) -> bool:
    path = filename.strip("/")
    return any(path == other.strip("/") or path.startswith(other.strip("/") + "/")
               or other.strip("/").startswith(path + "/") for other in taken)


def expected_outputs_for_node(
    node,
    child_ids: list[str],
    available_inputs: list[FileDescriptor] | None = None,
) -> list[ExpectedArtifact]:
    """The planned output artifacts of a node, before any code is written.

    See :func:`_planned_outputs_for_node` for the rules. A task with several
    output ports that declares no output artifacts then gets one artifact per
    port (:func:`_one_output_per_port`), so each edge reads the artifact of its
    own source port.
    """
    outputs = _planned_outputs_for_node(node, child_ids, available_inputs)
    if (is_output_node_kind(node.type) or is_input_node_kind(node.type) or node.type == "flow"
            or _declared_output_artifacts(node)):
        return outputs
    return _one_output_per_port(node, outputs)


def _planned_outputs_for_node(
    node,
    child_ids: list[str],
    available_inputs: list[FileDescriptor] | None = None,
) -> list[ExpectedArtifact]:
    """The planned output artifacts of a node, before any code is written.

    The first rule that applies decides: a destination plans no output; a
    Parallel Map plans one item and a Collect one directory of items; a
    source plans its declared artifacts or a copy of its attached files (one
    per port, one bundle, or the single file; a source with neither goes on
    to the rules below). Other nodes use, in order:
    artifacts declared in the node's ``implementation`` or ``parameters``,
    one artifact per typed output port (two or more ports), a single output
    port typed ``table``, a fixed shape for a recognized task class
    (:func:`classify_node_task`), keywords in the label and description, the
    input tables passed forward when the node has children, and last one JSON
    file. ``child_ids`` are the node's downstream flow ids; they decide the
    passthrough and appear in descriptions.
    """
    # Destinations are compiler-owned boundary adapters. Their upstream task must
    # produce the business payload; the destination itself only emits a delivery
    # receipt at runtime. Do not turn words such as "report" or "sentiment" in a
    # destination label into a second generated transformation contract.
    if is_output_node_kind(node.type):
        return []
    if node.type == "flow" and is_map(node.template):
        return [map_item_artifact(available_inputs or [])]
    if node.type == "flow" and is_collect(node.template):
        return [collected_artifact(node, available_inputs or [])]
    label = node.label or node.flow_id
    name = sanitize_fragment(label).replace("-", "_").lower() or "output"
    inputs = available_inputs or []
    label_text = f"{node.label} {node.description}".lower()
    table_input = first_table_input(inputs)
    task = classify_node_task(node, inputs)
    task_name = f"final_{name}" if is_output_node_kind(node.type) else name
    if is_input_node_kind(node.type):
        declared = _declared_output_artifacts(node)
        if declared:
            return declared
        if len(inputs) > 1 and files_as(node.parameters) == FILES_AS_SEPARATE:
            # Files with different roles: one output port per file, so each
            # branch receives only its own file (port ids match the canvas).
            return [ExpectedArtifact(name=Path(item.filename).stem, filename=item.filename,
                kind=item.kind or "binary", representation=item.representation,
                format=item.format, schema=item.schema, columns=item.columns,
                required_columns=item.required_columns,
                semantic_role=item.semantic_role, port=port)
                for item, port in zip(inputs, file_port_ids(item.filename for item in inputs))]
        if len(inputs) > 1:
            # Files of one kind form a collection: one output port carries one
            # artifact, a directory bundle with one member per file.
            members = [
                ExpectedArtifact(name=Path(item.filename).stem, filename=item.filename,
                    kind=item.kind or "binary", representation=item.representation,
                    format=item.format, schema=item.schema, columns=item.columns,
                    required_columns=item.required_columns,
                    semantic_role=item.semantic_role).model_dump(mode="json")
                for item in inputs
            ]
            return [ExpectedArtifact(name=name, kind="directory", representation="directory",
                filename=f"{name}_files", semantic_role="source_files",
                description=f"All files supplied to {label}, one member per file.",
                members=members)]
        if len(inputs) == 1:
            item = inputs[0]
            return [ExpectedArtifact(name=Path(item.filename).stem, filename=item.filename,
                kind=item.kind or "binary", representation=item.representation,
                format=item.format, schema=item.schema, columns=item.columns,
                required_columns=item.required_columns, semantic_role=item.semantic_role)]
    declared = _declared_output_artifacts(node)
    if declared:
        return declared
    by_port = _port_output_artifacts(node)
    if by_port:
        return by_port
    typed = typed_table_outputs(node, name, label, inputs)
    if typed:
        return typed
    if task == "speech_to_text":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": ["transcript", "segments", "processing_metadata"],
                    "properties": {
                        "transcript": {"type": "string"},
                        "segments": {"type": "array"},
                        "processing_metadata": {"type": "object"},
                    },
                },
                semantic_role="transcription",
                description=f"Speech transcription produced by {label}.",
            )
        ]
    if task == "sentiment":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": [
                        "transcript",
                        "sentiment_label",
                        "confidence",
                        "sentiment_scores",
                        "processing_metadata",
                    ],
                    "properties": {
                        "transcript": {"type": "string"},
                        "sentiment_label": {
                            "type": "string",
                            "enum": ["positive", "neutral", "negative"],
                        },
                        "confidence": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 1,
                        },
                        "sentiment_scores": {"type": "object"},
                        "processing_metadata": {"type": "object"},
                    },
                },
                semantic_role="sentiment",
                description=f"Sentiment result produced by {label}.",
            )
        ]
    if task == "audio_preprocessing":
        audio_input = next(
            (
                item
                for item in inputs
                if str(item.format or "").lower()
                in {"wav", "wave", "mp3", "m4a", "aac", "flac", "ogg"}
            ),
            None,
        )
        output_format = (
            "wav"
            if "16-bit pcm wav" in label_text or "16 khz" in label_text
            else str(audio_input.format or "wav")
            if audio_input
            else "wav"
        )
        return [
            ExpectedArtifact(
                name=task_name,
                kind="binary",
                format=output_format,
                filename=f"{task_name}.{output_format}",
                semantic_role="prepared_audio",
                description=f"Processed audio produced by {label}.",
            )
        ]
    if task == "report":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": [
                        "transcription",
                        "sentiment_label",
                        "confidence_score",
                        "processing_metadata",
                    ],
                    "properties": {
                        "transcription": {"type": "string"},
                        "sentiment_label": {"type": "string"},
                        "confidence_score": {"type": "number"},
                        "processing_metadata": {"type": "object"},
                    },
                },
                semantic_role="report",
                description=f"Processing report produced by {label}.",
            )
        ]
    if task == "pdf_extraction":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": ["text", "pages"],
                    "properties": {
                        "text": {"type": "string"},
                        "pages": {"type": "array"},
                    },
                },
                semantic_role="extracted_document",
                description=f"Structured PDF content produced by {label}.",
            )
        ]
    if task == "document_chunking":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": ["chunks"],
                    "properties": {
                        "chunks": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["id", "text", "page", "source"],
                                "properties": {
                                    "id": {"type": "string"},
                                    "text": {"type": "string"},
                                    "page": {"type": "integer"},
                                    "source": {"type": "string"},
                                },
                            },
                        },
                    },
                },
                semantic_role="document_chunks",
                description=(
                    f"Overlapping document chunks with stable source and page metadata produced by {label}."
                ),
            )
        ]
    if task == "document_indexing":
        role = "embedding_records" if "embedding" in label_text else "vector_index"
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": ["records"],
                    "properties": {
                        "records": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["id", "text", "page", "source", "vector"],
                                "properties": {
                                    "id": {"type": "string"},
                                    "text": {"type": "string"},
                                    "page": {"type": "integer"},
                                    "source": {"type": "string"},
                                    "vector": {"type": "array"},
                                },
                            },
                        },
                        "method": {"type": "string"},
                    },
                },
                semantic_role=role,
                description=f"Local searchable document representation produced by {label}.",
            )
        ]
    if task == "question_answering":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": ["answers"],
                    "properties": {
                        "answers": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "required": ["question", "answer", "citations"],
                                "properties": {
                                    "question": {"type": "string"},
                                    "answer": {"type": "string"},
                                    "citations": {
                                        "type": "array",
                                        "items": {
                                            "type": "object",
                                            "required": ["source", "page"],
                                            "properties": {
                                                "source": {"type": "string"},
                                                "page": {"type": "integer"},
                                            },
                                        },
                                    },
                                },
                            },
                        },
                    },
                },
                semantic_role="grounded_answer",
                description=f"Retrieved answer with source and page citations produced by {label}.",
            )
        ]
    if task == "alerting":
        return [
            ExpectedArtifact(
                name=task_name,
                kind="json",
                format="json",
                filename=f"{task_name}.json",
                schema={
                    "type": "object",
                    "required": ["alerts"],
                    "properties": {
                        "alerts": {"type": "array"},
                    },
                },
                semantic_role="alerts",
                description=f"Explicit patient alerts produced by {label}.",
            )
        ]
    if is_input_node_kind(node.type):
        data_file = next((file for file in node.files if file.kind), None)
        if data_file is not None:
            output_format = data_file.format or extension_for_kind(
                data_file.kind or "binary"
            )
            return [
                ExpectedArtifact(
                    name=f"raw_{name}",
                    kind=data_file.kind or "binary",
                    format=output_format,
                    filename=f"raw_{name}.{output_format}",
                    columns=data_file.columns,
                    required_columns=required_columns_for_data_file(data_file),
                    schema=data_file.schema,
                    semantic_role=(
                        data_file.semantic_role or semantic_role_for_input(data_file)
                    ),
                    description=(
                        f"Raw data from {label}"
                        + (f" for {', '.join(child_ids)}." if child_ids else ".")
                    ),
                )
            ]
        name = f"raw_{name}"
    elif is_output_node_kind(node.type):
        name = f"final_{name}"
    elif any(
        keyword in label_text
        for keyword in ("image", "resize", "crop", "vision", "photo")
    ):
        image_input = next(
            (
                file
                for file in inputs
                if file.kind == "image"
                or file.format in {"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"}
            ),
            None,
        )
        if image_input is not None:
            image_format = image_input.format or "png"
            return [
                ExpectedArtifact(
                    name=name,
                    kind="image",
                    format=image_format,
                    filename=f"{name}.{image_format}",
                    semantic_role="processed_image",
                    description=f"Image produced by {label}.",
                )
            ]
    elif any(
        keyword in label_text
        for keyword in ("audio", "resample", "denoise", "normalize sound")
    ):
        audio_input = next(
            (
                file
                for file in inputs
                if file.format in {"wav", "wave", "mp3", "m4a", "aac", "flac", "ogg"}
            ),
            None,
        )
        if audio_input is not None:
            audio_format = audio_input.format or "wav"
            return [
                ExpectedArtifact(
                    name=name,
                    kind="binary",
                    format=audio_format,
                    filename=f"{name}.{audio_format}",
                    semantic_role="processed_audio",
                    description=f"Audio produced by {label}.",
                )
            ]
    elif any(file.format == "pdf" for file in inputs) and any(
        keyword in label_text for keyword in ("extract", "parse", "document", "pdf")
    ):
        return [
            ExpectedArtifact(
                name=name,
                kind="json",
                format="json",
                filename=f"{name}.json",
                schema={
                    "type": "object",
                    "required": ["text", "pages"],
                    "properties": {
                        "text": {"type": "string"},
                        "pages": {"type": "array"},
                    },
                },
                semantic_role="extracted_document",
                description=f"Structured PDF content produced by {label}.",
            )
        ]
    elif task != "model_training" and any(
        keyword in label_text
        for keyword in ("preprocess", "clean", "normalize", "transform")
    ):
        passthrough = data_passthrough_outputs(name, label, inputs)
        if len(table_inputs(inputs)) > 1 and passthrough:
            return passthrough
        if table_input is not None:
            return [
                ExpectedArtifact(
                    name=name,
                    kind="table",
                    format=table_input.format or "csv",
                    filename=f"{name}.{table_input.format or 'csv'}",
                    columns=table_input.columns,
                    required_columns=required_columns_for_data_file(table_input),
                    schema=table_input.schema,
                    semantic_role="prepared_dataset",
                    description=f"Cleaned tabular data produced by {label}.",
                )
            ]
    elif "train" in label_text or "model" in label_text:
        target_columns = target_like_columns(table_input.columns if table_input else [])
        model_outputs = [
            ExpectedArtifact(
                name=f"{name}_model",
                kind="model",
                format="pickle",
                filename=f"{name}_model.pickle",
                semantic_role="trained_model",
                description=f"Model artifact produced by {label}.",
            ),
            ExpectedArtifact(
                name=f"{name}_metrics",
                kind="json",
                format="json",
                filename=f"{name}_metrics.json",
                schema={
                    "type": "object",
                    "required": ["metrics", "target_column"],
                    "properties": {
                        "metrics": {"type": "object"},
                        "target_column": {
                            "type": "string",
                            "enum": target_columns,
                        }
                        if target_columns
                        else {"type": "string"},
                    },
                },
                semantic_role="model_metrics",
                description=f"Training metrics produced by {label}.",
            ),
        ]
        if table_input is not None:
            prediction_columns = list(
                dict.fromkeys(
                    [
                        *table_input.columns,
                        "prediction",
                        "prediction_score",
                    ]
                )
            )
            model_outputs.append(
                ExpectedArtifact(
                    name=f"{name}_predictions",
                    kind="table",
                    format=table_input.format or "csv",
                    filename=f"{name}_predictions.{table_input.format or 'csv'}",
                    columns=prediction_columns,
                    required_columns=prediction_columns,
                    semantic_role="model_predictions",
                    description=(
                        f"Row-level predictions and scores produced by {label}; "
                        "source identity columns are preserved for downstream actions."
                    ),
                )
            )
        return [ExpectedArtifact(name=name, kind="directory", representation="directory",
            filename=name + "_bundle", semantic_role="trained_model_bundle",
            description="Model, metrics, and predictions published as one training bundle.",
            members=[item.model_dump(mode="json") for item in model_outputs])]
    elif any(keyword in label_text for keyword in ("alert", "notify", "warning")):
        return [
            ExpectedArtifact(
                name=name,
                kind="json",
                format="json",
                filename=f"{name}.json",
                schema={
                    "type": "object",
                    "required": ["alerts"],
                    "properties": {
                        "alerts": {"type": "array"},
                    },
                },
                semantic_role="alerts",
                description=f"Alerts generated by {label}.",
            )
        ]
    if child_ids and task != "report":
        # A Task feeding other steps must hand its data forward; a summary JSON
        # alone would leave downstream steps nothing real to work on.
        passthrough = data_passthrough_outputs(
            name, label, inputs,
            with_report=any(keyword in label_text for keyword in SUMMARY_KEYWORDS),
        )
        if passthrough:
            return passthrough
    return [
        ExpectedArtifact(
            name=name,
            kind="json",
            format="json",
            filename=f"{name}.json",
            description=(
                f"Output from {label}"
                + (f" for {', '.join(child_ids)}." if child_ids else ".")
            ),
        )
    ]


ITEM_FIELDS = ("kind", "format", "representation", "columns", "required_columns", "schema", "members")


def _item_declaration(source: dict[str, Any], name: str) -> dict[str, Any]:
    item = {key: source[key] for key in ITEM_FIELDS if source.get(key) not in (None, [], {})}
    return {**item, "name": name, "filename": Path(str(source.get("filename") or name)).name}


def map_item_artifact(inputs: list[FileDescriptor]) -> ExpectedArtifact:
    """What one item of a Parallel Map holds; the steps after the map get one item.

    Items of a directory bundle are its members, items of a Collect output are
    its per-item results, and a single file is a collection of one.
    """
    if not inputs:
        return ExpectedArtifact(name="item", kind="binary", filename="item",
            semantic_role="map_item", port="item",
            description="One item of the collection the Parallel Map receives.")
    source = inputs[0]
    if source.item:
        sample = dict(source.item)
    elif source.members:
        sample = dict(source.members[0])
    else:
        sample = source.model_dump(mode="json", exclude={"members", "item"})
    declaration = _item_declaration(sample, "item")
    declaration.setdefault("kind", "binary")
    return ExpectedArtifact.model_validate({
        **declaration,
        "semantic_role": "map_item",
        "port": "item",
        "description": "One item of the collection; the steps up to the Collect run once per item.",
    })


def collected_artifact(node, inputs: list[FileDescriptor]) -> ExpectedArtifact:
    """A Collect's output: one directory with a subfolder per item."""
    name = sanitize_fragment(node.label or node.flow_id).replace("-", "_").lower() or "collected"
    item = (
        _item_declaration(inputs[0].model_dump(mode="json"), Path(inputs[0].filename).stem)
        if inputs else {"name": "item", "filename": "item"}
    )
    return ExpectedArtifact(
        name=name,
        kind="directory",
        representation="directory",
        filename=f"{name}_items",
        item=item,
        semantic_role="collection",
        port="items",
        description=(
            f"One subfolder per item (named by its item key), each holding {item['filename']}; "
            "_items.json lists the item keys and their status."
        ),
    )


SUMMARY_KEYWORDS = ("profil", "summar", "statistic", "exploratory", "eda", "inspect", "quality")


def table_inputs(inputs: list[FileDescriptor]) -> list[FileDescriptor]:
    """Every CSV/TSV table among the inputs, including directory bundle members."""
    found = []
    for file in inputs:
        for candidate in [file, *(
            # A bundle member comes from the step that published the bundle.
            FileDescriptor.model_validate({"source_node": file.source_node, **member})
            for member in file.members
            if isinstance(member, dict) and member.get("filename")
        )]:
            if candidate.kind == "table" and (candidate.format in {"csv", "tsv"} or not candidate.format):
                found.append(candidate)
    return found


def typed_table_outputs(
    node, name: str, label: str, inputs: list[FileDescriptor]
) -> list[ExpectedArtifact]:
    """Honour a Task whose single output port is typed ``table`` or ``table[]``.

    A typed port is the author's contract, so it decides the output shape
    instead of label keywords; untyped (``any``) ports keep the heuristics.
    """
    outputs = (node.ports or {}).get("outputs") or []
    if len(outputs) != 1 or not isinstance(outputs[0], dict):
        return []
    port_type = parse_port_type(outputs[0].get("type"))
    if port_type.kind != "table":
        return []
    return data_passthrough_outputs(name, label, inputs, collection=port_type.many)


def unique_member_filenames(tables: list[FileDescriptor]) -> list[str]:
    """One distinct file name per table for a bundle; repeats get their source step's prefix."""
    used: set[str] = set()
    names = []
    for table in tables:
        path = Path(table.filename)
        candidate = path.name
        if candidate in used:
            prefix = sanitize_fragment(table.source_node).replace("-", "_").lower()
            candidate = f"{prefix}_{path.name}" if table.source_node else candidate
        stem, suffix, number = Path(candidate).stem, Path(candidate).suffix, 2
        while candidate in used:
            candidate, number = f"{stem}_{number}{suffix}", number + 1
        used.add(candidate)
        names.append(candidate)
    return names


def data_passthrough_outputs(
    name: str,
    label: str,
    inputs: list[FileDescriptor],
    *,
    with_report: bool = False,
    collection: bool | None = None,
) -> list[ExpectedArtifact]:
    """Publish the step's tables in the shape they arrived: one table or a bundle.

    ``collection`` forces the shape a typed output port asks for: True always
    publishes a bundle, False one table (the widest, as the primary dataset).
    """
    tables = table_inputs(inputs)
    if not tables:
        return []
    if collection is False:
        tables = [max(tables, key=lambda table: len(table.columns))]
    filenames = unique_member_filenames(tables)
    members = [
        ExpectedArtifact(
            name=Path(filename).stem,
            kind="table",
            format=table.format or "csv",
            filename=filename,
            columns=table.columns,
            semantic_role="prepared_dataset",
            description=f"{Path(table.filename).name} as processed by {label}.",
        )
        for table, filename in zip(tables, filenames)
    ]
    if len(members) == 1 and not with_report and not collection:
        member = members[0]
        return [member.model_copy(update={
            "name": name,
            "filename": f"{name}.{member.format}",
            "required_columns": required_columns_for_data_file(tables[0]),
            "description": f"Tabular data produced by {label}.",
        })]
    if with_report:
        members.append(ExpectedArtifact(
            name=f"{name}_report",
            kind="json",
            format="json",
            filename=f"{name}_report.json",
            semantic_role="data_profile",
            description=f"Profile or summary computed by {label}.",
        ))
    return [ExpectedArtifact(
        name=name,
        kind="directory",
        representation="directory",
        filename=f"{name}_data",
        semantic_role="prepared_dataset_bundle",
        description=(
            f"Data published by {label}: every input table, processed, "
            + ("plus a JSON report." if with_report else "one member per table.")
        ),
        members=[member.model_dump(mode="json") for member in members],
    )]


def extension_for_kind(kind: str) -> str:
    """The default file extension for an artifact kind; ``"bin"`` for an unknown kind."""
    return {
        "table": "csv",
        "json": "json",
        "text": "txt",
        "image": "png",
        "model": "pickle",
        "directory": "dir",
        "binary": "bin",
    }.get(kind, "bin")


def semantic_role_for_input(file: FileDescriptor) -> str:
    """The semantic role of a source file, from its kind and format (image, audio, PDF, table, other)."""
    if file.kind == "image":
        return "source_image"
    if file.format in {"wav", "wave", "mp3", "m4a", "aac", "flac", "ogg"}:
        return "source_audio"
    if file.format == "pdf":
        return "source_document"
    if file.kind == "table":
        return "raw_dataset"
    return "source_artifact"


def validate_contract_alignment(
    *,
    expected_outputs: list[ExpectedArtifact],
    actual: DataContract,
) -> ValidationReport:
    """Check that a node's declared outputs match the planned ones.

    Reports an error when the numbers differ, when a planned output name is
    missing, and when a matching output differs in filename, representation,
    schema, members, required columns or kind, or in format when the plan
    sets one. An extra output is reported only through the count.
    """
    checks = ["planned_output_contract_alignment"]
    errors: list[str] = []
    if len(actual.outputs) != len(expected_outputs):
        detail = (
            f": the node declares {len(actual.outputs)} output(s), the contract "
            f"has {len(expected_outputs)}."
        )
        if not expected_outputs:
            detail += " A node without an agreed output must return an empty outputs array."
        errors.append("Output cardinality differs from the agreed artifact contract" + detail)
    actual_by_name = {item.name: item for item in actual.outputs}
    for expected in expected_outputs:
        actual_output = actual_by_name.get(expected.name)
        if actual_output is None:
            errors.append(f"Missing planned output contract: {expected.name}")
            continue
        for field in ("filename", "representation", "schema", "members", "required_columns"):
            if getattr(actual_output, field) != getattr(expected, field):
                errors.append(f"Output {expected.name} {field} differs from the agreed contract")
        if actual_output.kind != expected.kind:
            errors.append(
                f"Output {expected.name} kind mismatch: "
                f"expected {expected.kind}, got {actual_output.kind}"
            )
        if expected.format and actual_output.format != expected.format:
            errors.append(
                f"Output {expected.name} format mismatch: "
                f"expected {expected.format}, got {actual_output.format}"
            )
    return ValidationReport(
        status="invalid" if errors else "valid",
        checks=checks,
        errors=errors,
    )


def first_table_input(inputs: list[FileDescriptor]) -> FileDescriptor | None:
    """The primary input table: the CSV/TSV table with the most columns, or None.

    Looks inside directory bundles too, for example a Source that publishes
    several files.
    """
    tables = table_inputs(inputs)
    return max(tables, key=lambda table: len(table.columns)) if tables else None


def required_columns_for_data_file(file: FileDescriptor) -> list[str]:
    """The file's required columns plus its target-like columns (see :func:`target_like_columns`)."""
    required = list(file.required_columns)
    for column in target_like_columns(file.columns):
        if column not in required:
            required.append(column)
    return required


def target_like_columns(columns: list[str]) -> list[str]:
    """The columns whose name contains a word that suggests a prediction target.

    The match is a case-insensitive substring test against the tokens below,
    so ``"subclass"`` or ``"status_code"`` also match.
    """
    target_tokens = (
        "target",
        "label",
        "class",
        "outcome",
        "condition",
        "diagnosis",
        "status",
        "alert",
    )
    return [
        column
        for column in columns
        if any(token in column.lower() for token in target_tokens)
    ]


def merge_validation_report(target: ValidationReport, extra: ValidationReport) -> None:
    """Merge ``extra`` into ``target`` in place.

    Checks are added once, errors and warnings are appended, and
    ``target.evidence`` is replaced when ``extra`` has evidence. ``target``
    becomes invalid when it has any error; it never becomes valid again. When
    ``extra`` was not run and ``target`` is valid, a warning is added.
    """
    target.checks.extend(check for check in extra.checks if check not in target.checks)
    target.errors.extend(extra.errors)
    target.warnings.extend(extra.warnings)
    if extra.evidence:
        target.evidence = extra.evidence
    if target.errors:
        target.status = "invalid"
    elif extra.status == "not_run" and target.status == "valid":
        target.warnings.append("Requested validation step was not run.")


def artifact_filename(flow_id: str, artifact: ExpectedArtifact) -> str:
    """The relative path ``<flow_id>/<name>.<extension>`` of a node's output.

    The parts are sanitized, the name is lower case with ``_`` for ``-``,
    and the extension is the artifact's format, or its kind when it has none.
    """
    extension = sanitize_fragment(artifact.format or artifact.kind)
    name = sanitize_fragment(artifact.name).replace("-", "_").lower()
    return f"{sanitize_fragment(flow_id)}/{name}.{extension}"


def topological_order(graph: GraphContext) -> list[str]:
    """The flow ids of the graph so that every node comes after its parents.

    The order is deterministic: ties are broken by sorted flow id. Nodes
    without a flow id, and edges to or from unknown nodes, are ignored.
    Raises ``ValueError`` when the graph has a cycle.
    """
    ids = [node.flow_id for node in graph.nodes if node.flow_id]
    id_set = set(ids)
    incoming = {flow_id: 0 for flow_id in ids}
    outgoing: dict[str, list[str]] = {flow_id: [] for flow_id in ids}
    for edge in graph.edges:
        if edge.source not in id_set or edge.target not in id_set:
            continue
        outgoing[edge.source].append(edge.target)
        incoming[edge.target] += 1
    ready = sorted([flow_id for flow_id, count in incoming.items() if count == 0])
    ordered: list[str] = []
    while ready:
        flow_id = ready.pop(0)
        ordered.append(flow_id)
        for target in sorted(outgoing.get(flow_id, [])):
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)
    if len(ordered) != len(ids):
        raise ValueError("Pipeline graph contains a cycle.")
    return ordered


def fallback_script_payload(request: GenerateNodeScriptRequest) -> dict[str, Any]:
    """A node payload written without a model, in the shape of a model reply.

    The generated ``main.py`` writes one file per planned output (one JSON
    file named ``output`` when nothing is planned): a copy of a matching
    input of the same kind and format when there is one, otherwise
    placeholder content (a pickle for the ``pickle``/``pkl`` formats, JSON
    for all others). Used when
    ``options.allow_deterministic_fallback`` is set, and to fill an empty
    ``main_py`` in :func:`files_from_payload`.
    """
    expected_outputs = request.context.expected_outputs or [
        ExpectedArtifact(name="output", kind="json", format="json")
    ]
    output_specs = [
        {
            "name": item.name,
            "kind": item.kind,
            "format": item.format or "json",
            "description": item.description,
            "filename": item.filename,
            "columns": item.columns,
            "required_columns": item.required_columns,
            "schema": item.schema,
            "semantic_role": item.semantic_role,
        }
        for item in expected_outputs
    ]
    output_specs_json = json.dumps(output_specs, indent=4)
    main_py = f'''"""Generated InLumen node script.

This deterministic runtime implements the reviewed inLumen task profile and
the generic pipeline handoff contract without an LLM dependency.
"""

from __future__ import annotations

import json
import os
import pickle
import shutil
import csv
from pathlib import Path


def load_json(path: str) -> dict:
    if not path:
        return {{}}
    candidate = Path(path)
    if not candidate.exists():
        return {{}}
    with candidate.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return payload if isinstance(payload, dict) else {{}}


def manifest_entries(manifest: dict) -> list[dict]:
    entries = manifest.get("inputs") or manifest.get("files") or []
    return entries if isinstance(entries, list) else []


def source_path_for(entry: dict, manifest_path: str) -> Path:
    raw_path = entry.get("path") or entry.get("filename") or ""
    path = Path(str(raw_path))
    if path.is_absolute() and path.exists():
        return path
    return Path(manifest_path).parent / str(entry.get("filename") or raw_path)


def default_json_value(schema: dict | None):
    if not isinstance(schema, dict):
        return None
    schema_type = schema.get("type")
    if schema_type == "array":
        return []
    if schema_type == "object":
        return {{}}
    if schema_type in {{"integer", "number"}}:
        return 0
    if schema_type == "boolean":
        return False
    return ""


def target_column_for_spec(spec: dict, input_entries: list[dict]) -> str:
    schema = spec.get("schema") if isinstance(spec.get("schema"), dict) else {{}}
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {{}}
    target_schema = (
        properties.get("target_column")
        if isinstance(properties.get("target_column"), dict)
        else {{}}
    )
    enum = target_schema.get("enum") if isinstance(target_schema.get("enum"), list) else []
    if enum:
        return str(enum[0])
    for entry in input_entries:
        for column in entry.get("required_columns") or []:
            if column:
                return str(column)
    for entry in input_entries:
        for column in entry.get("columns") or []:
            text = str(column)
            if any(token in text.lower() for token in ("target", "label", "condition", "status")):
                return text
    return ""


def sample_row_count(input_entries: list[dict]) -> int:
    for entry in input_entries:
        row_count = entry.get("row_count")
        if isinstance(row_count, int):
            return row_count
    return 0


def json_payload_for_spec(spec: dict, fallback_payload: dict, input_entries: list[dict]):
    schema = spec.get("schema") if isinstance(spec.get("schema"), dict) else {{}}
    required = [str(item) for item in schema.get("required", []) if str(item)]
    properties = schema.get("properties") if isinstance(schema.get("properties"), dict) else {{}}
    semantic_role = str(spec.get("semantic_role") or "")

    if semantic_role == "model_metrics" or "metrics" in required:
        return {{
            "metrics": {{
                "status": "fallback",
                "row_count": sample_row_count(input_entries),
            }},
            "target_column": target_column_for_spec(spec, input_entries),
        }}
    if semantic_role == "alerts" or "alerts" in required:
        return {{
            "alerts": [],
            "status": "fallback",
        }}
    if schema.get("type") == "array":
        return []
    if schema.get("type") == "object":
        result = {{
            "message": "Generated fallback output",
            "input_manifest": fallback_payload.get("input_manifest", {{}}),
            "context": fallback_payload.get("context", {{}}),
        }}
        for key in required:
            if key not in result:
                property_schema = (
                    properties.get(key)
                    if isinstance(properties.get(key), dict)
                    else {{}}
                )
                result[key] = default_json_value(property_schema)
        return result
    return fallback_payload


def main() -> None:
    legacy_input_manifest_path = os.getenv("INLUMEN_INPUT_MANIFEST", "")
    input_dir = Path(
        os.getenv("PIPELINE_INPUT_DIR")
        or (Path(legacy_input_manifest_path).parent if legacy_input_manifest_path else "/workspace/input")
    )
    output_dir = Path(
        os.getenv("PIPELINE_OUTPUT_DIR")
        or os.getenv("INLUMEN_OUTPUT_DIR", "/workspace/output")
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    input_manifest_path = legacy_input_manifest_path
    input_manifest = load_json(input_manifest_path) if input_manifest_path else {{
        "inputs": [
            {{"filename": path.relative_to(input_dir).as_posix(), "path": str(path)}}
            for path in sorted(input_dir.rglob("*"))
            if path.is_file()
        ]
    }}
    context = {{}}

    output_specs = {output_specs_json}
    manifest_outputs = []
    payload = {{
        "message": "Generated fallback output",
        "input_manifest": input_manifest,
        "context": context,
    }}
    input_entries = manifest_entries(input_manifest)
    for spec in output_specs:
        name = spec.get("name") or "output"
        file_format = spec.get("format") or "json"
        output_path = output_dir / (spec.get("filename") or f"{{name}}.{{file_format}}")
        matching_input = next(
            (
                entry
                for entry in input_entries
                if entry.get("kind") == spec.get("kind")
                and (not spec.get("format") or entry.get("format") == spec.get("format"))
            ),
            None,
        )
        if matching_input and spec.get("kind") == "table" and file_format in {{"csv", "tsv"}}:
            delimiter = "\\t" if file_format == "tsv" else ","
            source_path = source_path_for(matching_input, input_manifest_path)
            with source_path.open("r", encoding="utf-8", newline="") as source_handle:
                reader = csv.DictReader(source_handle, delimiter=delimiter)
                rows = list(reader)
                columns = spec.get("columns") or reader.fieldnames or []
            if not columns:
                columns = ["value"]
            with output_path.open("w", encoding="utf-8", newline="") as output_handle:
                writer = csv.DictWriter(
                    output_handle,
                    fieldnames=columns,
                    delimiter=delimiter,
                    extrasaction="ignore",
                )
                writer.writeheader()
                for row in rows or [{{column: "" for column in columns}}]:
                    writer.writerow({{column: row.get(column, "") for column in columns}})
        elif matching_input and spec.get("kind") in {{
            "table", "text", "image", "audio", "video", "document", "binary"
        }}:
            shutil.copy2(source_path_for(matching_input, input_manifest_path), output_path)
        elif file_format in {{"pickle", "pkl"}}:
            with output_path.open("wb") as handle:
                pickle.dump(payload, handle)
        else:
            with output_path.open("w", encoding="utf-8") as handle:
                json.dump(
                    json_payload_for_spec(spec, payload, input_entries),
                    handle,
                    indent=2,
                    sort_keys=True,
                )
                handle.write("\\n")
        manifest_outputs.append(
            {{
                "name": name,
                "kind": spec.get("kind") or "json",
                "format": file_format,
                "filename": output_path.name,
                "path": str(output_path),
                "columns": spec.get("columns") or [],
                "required_columns": spec.get("required_columns") or [],
                "schema": spec.get("schema") or {{}},
                "semantic_role": spec.get("semantic_role") or "",
            }}
        )

    # Kept solely for older direct invocations. The public runtime does not set
    # this variable and instead inventories PIPELINE_OUTPUT_DIR after exit.
    legacy_output_manifest_path = os.getenv("INLUMEN_OUTPUT_MANIFEST", "")
    if legacy_output_manifest_path:
        Path(legacy_output_manifest_path).write_text(
            json.dumps({{
                "schema_version": "inlumen.output-manifest@1",
                "outputs": manifest_outputs,
            }}, indent=2, sort_keys=True) + "\\n",
            encoding="utf-8",
        )

if __name__ == "__main__":
    main()
'''
    return {
        "main_py": main_py,
        "requirements": [],
        "outputs": output_specs,
        "notes": ["Deterministic fallback used for endpoint smoke testing."],
    }
