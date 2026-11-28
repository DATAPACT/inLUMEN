"""Deployment bundle export: the entry module.

This module assembles a deployment bundle from a pipeline design and the
generated runtime payload (`build_deployment_bundle_files`) and packs it
(`deployment_bundle_zip`). The parts it uses live in their own modules:

- `export.artifact_templates`: constants and fixed text.
- `export.bundle_common`: shared helpers, the YAML writer, payload readers.
- `export.pipeline_steps`: steps, edges and per-step facts of a design.
- `export.dockerfile_artifacts`: Dockerfiles for steps.
- `export.step_requirements`: Python, model and system requirements.
- `export.dagster_project`: the Dagster project of a bundle.
- `export.argo_workflow`: the Argo workflow and its validation.
- `export.argo_shared_runtime`: the shared Argo image and helper files.
- `export.run_spec`: the engine-neutral run specification.

Every name that was defined here before the split is imported back below,
so existing import paths keep working.
"""

import dataclasses
import json
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Sequence

from export import argo_bundle
from inlumen.contracts.node_ports import normalize_node_ports
from auth.node_secrets import runtime_secret_name

# Names moved to the modules below are imported back so that every
# `from export.deployment_artifacts import ...` keeps working.
from export.artifact_templates import (  # noqa: F401
    ARTIFACT_CONTRACT,
    ATTACHED_RUNTIME_GENERATOR,
    CODEGEN_GENERATOR,
    CONTROL_FLOW_GENERATOR,
    DAGSTER_LIBRARY_PINNED_VERSION,
    DAGSTER_PINNED_VERSION,
    DAGSTER_RUN_JOB,
    DOCKERFILE_INSTRUCTIONS,
    DOCKERFILE_NAME_RE,
    MANAGED_ADAPTER_GENERATOR,
    STEP_ID_RE,
    UV_PINNED_VERSION,
    _ARGO_PORT_RUNNER,
    _DIRECT_PARAMETER_ENVIRONMENT_RE,
    _RESERVED_PARAMETER_ENVIRONMENT_NAMES,
    _dagster_definitions_source,
    _dagster_instance_yaml_content,
    _dagster_run_source,
    _dagster_workspace_content,
    _model_prefetch_source,
)
from export.bundle_common import (  # noqa: F401
    DeploymentArtifactValidationError,
    _argo_name,
    _bundle_file,
    _clean_string,
    _deployment_file_content,
    _deployment_files_for_step,
    _dump_dict_item,
    _dump_yaml_lines,
    _format_scalar,
    _json_array,
    _json_object,
    _payload_deployment_files,
    _payload_input_files,
    _payload_runtime_artifacts,
    _python_identifier,
    _runtime_artifact_for_step,
    _sanitize_fragment,
    _step_sort_key,
    _uses_managed_boundary_runtime,
    dump_yaml,
)
from export.pipeline_steps import (  # noqa: F401
    _bundle_node_dir,
    _capability_secret_names,
    _dagster_asset_names,
    _declared_bindings,
    _dependency_lookup,
    _direct_parameter_environment_name,
    _files_from_step_data,
    _is_codegen_dockerfile_payload,
    _is_current_codegen_step,
    _kubernetes_secret_key,
    _required_output_ports,
    _resolved_artifact_bindings,
    _runtime_artifact_contract,
    _runtime_secret_parameters,
    _safe_docker_source,
    _step_data_contract,
    _step_runtime_parameters,
    _step_secret_parameters,
    _topological_order,
    _validate_flat_task_output_contract,
    _validate_subpipeline_depth,
    extract_pipeline_edges,
    extract_pipeline_steps,
    normalize_file_refs,
    select_runtime_steps,
    step_id_from_bucket,
)
from export.dockerfile_artifacts import (  # noqa: F401
    _dockerfile_for_step,
    _dockerfile_lookup,
    _dockerfiles_from_payload,
    _extract_json_cmd_from_dockerfile,
    _first_instruction,
    _flow_id_from_dockerfile_entry,
    _instruction_set,
    _runtime_command_for_step,
    _runtime_entrypoint_filename,
    _runtime_environment_for_step,
    _select_base_image,
    _select_command,
    build_dockerfile_artifacts,
    validate_dockerfile_artifacts,
)
from export.step_requirements import (  # noqa: F401
    _model_requirements_for_dagster,
    _package_dependencies,
    _parse_requirements_for_dagster_project,
    _pipeline_constraints,
    _system_requirements_for_dagster,
)
from export.dagster_project import (  # noqa: F401
    _bundle_root_docker_compose_content,
    _dagster_compose_content,
    _dagster_docker_compose_content,
    _dagster_dockerfile_content,
    _dagster_file,
    _dagster_project_dependencies,
    _dagster_project_metadata_content,
    _dagster_readme,
    _dagster_requirements_content,
    _dagster_shell_command_component_source,
    _dagster_yaml,
    _required_root_input_errors,
    _root_input_files_for_dagster,
    _root_input_owner,
    _validate_explicit_input_integrity,
    build_dagster_project_files,
)
from export.argo_workflow import (  # noqa: F401
    _build_codegen_argo_workflow_object,
    _validate_codegen_argo_shape,
    build_argo_workflow_object,
    build_argo_workflow_yaml,
    validate_argo_workflow_object,
    validate_argo_workflow_yaml,
)
from export.argo_shared_runtime import (  # noqa: F401
    _argo_bundle_plan,
    _argo_helper_bundle_files,
    _compatible_requirement_groups,
    _requirement_conflict,
    _requirement_specifiers,
    _shared_argo_runtime,
    _specifiers_overlap,
)
from export.run_spec import (  # noqa: F401
    build_run_spec,
)


def _deployment_bundle_readme_content(
    *,
    targets: Dict[str, bool],
    has_model_requirements: bool = False,
    secret_environment_names: Sequence[str] = (),
    runtime_environment: Sequence[dict[str, Any]] = (),
    argo_plan: Optional[argo_bundle.ArgoBundlePlan] = None,
) -> str:
    dagster_section = ""
    if targets.get("dagster"):
        model_note = (
            " A generated model-prefetch service acquires reviewed model revisions "
            "before Dagster starts, verifies a SHA-256 tree manifest, and stores them "
            "in the persistent `inlumen_model_store` volume. Reviewed adapters load "
            "from that read-only local store. Custom Task code may acquire its own "
            "models at runtime; set `HF_TOKEN` before `docker compose up` for "
            "authenticated Hugging Face access."
            if has_model_requirements
            else ""
        )
        dagster_section = f"""
## Dagster

Run the exported bundle directly from this directory:

```bash
docker compose up --build
```

Then open Dagster at `http://localhost:3000` and materialize the generated assets. The generated image pins Dagster to `{DAGSTER_PINNED_VERSION}`, uses `uv`, installs one consolidated dependency set, mounts `inputs/` and `outputs/`, and executes node scripts through `run-spec.json` plus their node manifests. The Compose topology separates the webserver, daemon, and user-code execution service and uses PostgreSQL for concurrent orchestration writes. CPU-only PyTorch is the default; set `INLUMEN_ACCELERATOR=gpu` only for a GPU-capable runtime. ASR defaults to `INLUMEN_ASR_PROFILE=auto`, which selects the pinned multilingual `fastest` model on both CPU and CUDA. Set the profile explicitly to `fast`, `balanced`, or `accuracy` when transcript quality matters more than speed.{model_note}
"""

    argo_section = argo_bundle.readme_section(argo_plan) if argo_plan else ""
    argo_layout = (
        "- `argo/`: Argo workflow, shared image build, scripts and cluster setup templates\n"
        "- `ci/`: CI templates that build the pipeline image\n"
        if argo_plan
        else ""
    )

    secrets_section = ""
    if secret_environment_names:
        formatted_names = "\n".join(f"- `{name}`" for name in secret_environment_names)
        secrets_section = f"""
## Sensitive parameters

Copy `.env.example` to `.env` and provide the listed values before running the bundle. Values are never included in this bundle. For Argo, `make -C argo secrets` creates the `inlumen-runtime-secrets` Kubernetes Secret from `.env`.

{formatted_names}
"""

    runtime_environment_section = ""
    if runtime_environment:
        formatted_requirements = "\n".join(
            f"- `{item['name']}` ({'required' if item.get('required') else 'optional'})"
            for item in runtime_environment
        )
        runtime_environment_section = f"""
## Task runtime environment

Static analysis found these environment variables in Task code. Required values are checked before the Task process starts; optional values produce a warning when absent.

{formatted_requirements}
"""

    return f"""# InLumen Deployment Bundle

This bundle was generated deterministically from persisted InLumen runtime artifacts.

## Layout

- `inputs/`: files attached to Source nodes
- `nodes/`: per-node runtime source, requirements, and manifests (no node Dockerfiles)
- `outputs/`: per-node output folders used during local Dagster execution
- `run-spec.json`: engine-neutral runtime and filesystem hand-off contract
- `bundle-manifest.json`: machine-readable bundle index
{argo_layout}
The bundle is ready to commit to git: `.gitignore` keeps `.env` and run outputs out.
{dagster_section}{argo_section}{runtime_environment_section}{secrets_section}"""


def deployment_bundle_zip(files: Sequence[dict]) -> bytes:
    """Pack bundle files into a ZIP with fixed timestamps and script modes."""
    import base64
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_entry in files:
            path = PurePosixPath(_clean_string(file_entry.get("path")))
            if not path.parts or path.is_absolute() or ".." in path.parts:
                raise ValueError(f"Unsafe bundle path: {file_entry.get('path')!r}")
            content = file_entry.get("content") or ""
            data = (
                base64.b64decode(content)
                if file_entry.get("content_encoding") == "base64"
                else str(content).encode("utf-8")
            )
            info = zipfile.ZipInfo(path.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if file_entry.get("executable") else 0o644) << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def _dedupe_bundle_files(files: Sequence[dict]) -> List[dict]:
    by_path: dict[str, dict] = {}
    for file_entry in files:
        path = _clean_string(file_entry.get("path"))
        if not path:
            continue
        by_path[path] = file_entry
    return [by_path[path] for path in sorted(by_path)]


def build_deployment_bundle_files(
    pipeline_graph: Optional[dict],
    dockerfiles_payload: Any,
    *,
    targets: Optional[dict] = None,
    files: Any = None,
) -> dict:
    selected_targets = {
        "argo": bool((targets or {}).get("argo", True)),
        "dagster": bool((targets or {}).get("dagster", False)),
    }
    if not selected_targets["argo"] and not selected_targets["dagster"]:
        raise ValueError("Select at least one deployment target.")

    all_steps = extract_pipeline_steps(pipeline_graph, files)
    if not all_steps:
        raise ValueError("No pipeline steps were found for deployment bundle generation.")

    edges = extract_pipeline_edges(pipeline_graph)
    steps = select_runtime_steps(all_steps)
    _validate_flat_task_output_contract(steps)
    step_ids = [step["flow_id"] for step in steps]
    dockerfiles = _dockerfiles_from_payload(dockerfiles_payload)
    if not dockerfiles:
        raise ValueError("Dockerfile metadata is required for deployment bundle generation.")
    validate_dockerfile_artifacts(dockerfiles, step_ids, steps)

    explicit_edges = [
        edge for edge in edges if edge.get("source") in step_ids and edge.get("target") in step_ids
    ]
    if not explicit_edges:
        explicit_edges = [
            {"source": step_ids[idx], "target": step_ids[idx + 1]}
            for idx in range(len(step_ids) - 1)
        ]
    ordered_ids = _topological_order(step_ids, explicit_edges)
    dependencies = _dependency_lookup(step_ids, explicit_edges)
    steps_by_id = {step["flow_id"]: step for step in steps}
    resolved_bindings = _resolved_artifact_bindings(steps_by_id, explicit_edges)
    resolved_connections = [
        {
            "source": binding.source_node,
            "source_port": binding.source_port,
            "target": binding.target_node,
            "target_port": binding.target_port,
        }
        for binding in resolved_bindings
    ]
    secret_environment_names = sorted({
        runtime_secret_name(step["flow_id"], key)
        for step in steps
        for key in _runtime_secret_parameters(step, dockerfiles_payload)
    })
    runtime_environment_by_step = {
        step_id: _runtime_environment_for_step(dockerfiles_payload, step_id)
        for step_id in ordered_ids
    }
    runtime_environment = [
        {**requirement, "flow_id": step_id}
        for step_id in ordered_ids
        for requirement in runtime_environment_by_step[step_id]
    ]

    bundle_files: List[dict] = []
    node_entries = []
    asset_names = _dagster_asset_names([steps_by_id[step_id] for step_id in ordered_ids])
    for step_id in ordered_ids:
        step = steps_by_id[step_id]
        node_dir = _bundle_node_dir(step)
        node_entries.append(
            {
                "flow_id": step_id,
                "asset_key": asset_names[step_id],
                "label": step.get("label") or "",
                "type": step.get("type") or "task",
                "template": step.get("template") or "",
                "ports": step.get("ports") or normalize_node_ports(
                    None,
                    step.get("type") or "task",
                ),
                "implementation": step.get("implementation") or {},
                "runtime_environment": runtime_environment_by_step[step_id],
                "path": f"nodes/{node_dir}",
                "output_path": f"outputs/{node_dir}",
                "parents": dependencies.get(step_id) or [],
                "input_bindings": [
                    connection
                    for connection in resolved_connections
                    if connection["target"] == step_id
                ],
            }
        )
        for file_entry in _deployment_files_for_step(dockerfiles_payload, step_id):
            filename = _clean_string(file_entry.get("filename"))
            if not filename:
                continue
            bundle_files.append(
                _bundle_file(
                    f"nodes/{node_dir}/{_safe_docker_source(filename)}",
                    str(file_entry.get("content") or ""),
                    role=str(file_entry.get("role") or "runtime"),
                    flow_id=step_id,
                    content_type=str(file_entry.get("content_type") or "text/plain;charset=utf-8"),
                    content_encoding=_clean_string(
                        file_entry.get("content_encoding")
                    ),
                    size_bytes=file_entry.get("size_bytes"),
                    sha256=_clean_string(file_entry.get("sha256")),
                )
            )
        bundle_files.append(
            _bundle_file(
                f"outputs/{node_dir}/.gitkeep",
                "",
                role="output-placeholder",
                flow_id=step_id,
                content_type="text/plain",
            )
        )

    root_input_files = _root_input_files_for_dagster(steps, dependencies, dockerfiles_payload)
    input_errors = _required_root_input_errors(
        steps,
        dependencies,
        dockerfiles_payload,
        root_input_files,
    )
    if input_errors:
        raise DeploymentArtifactValidationError(
            "Deployment bundle input validation failed",
            input_errors,
        )
    for step in steps:
        _runtime_artifact_contract(step, dockerfiles_payload, require_current=True)
    _validate_explicit_input_integrity(dockerfiles_payload, root_input_files)
    root_step_ids = [
        step_id for step_id in ordered_ids if not dependencies.get(step_id)
    ]
    for file_entry in root_input_files:
        owner = _root_input_owner(file_entry, root_step_ids)
        filename = _safe_docker_source(_clean_string(file_entry.get("filename")))
        bundle_files.append(
            _bundle_file(
                f"inputs/{_bundle_node_dir(steps_by_id[owner])}/{filename}",
                str(file_entry.get("content") or ""),
                role="input",
                flow_id=_clean_string(file_entry.get("flow_id")),
                content_type=str(file_entry.get("content_type") or "text/plain;charset=utf-8"),
                content_encoding=_clean_string(
                    file_entry.get("content_encoding")
                ),
                size_bytes=file_entry.get("size_bytes"),
                sha256=_clean_string(file_entry.get("sha256")),
            )
        )
    if not root_input_files:
        # Runtime-backed Sources (for example Database) do not have uploaded
        # fixture files, but the bundle still needs an inputs/ mount point.
        bundle_files.append(
            _bundle_file(
                "inputs/.gitkeep",
                "",
                role="input-directory-placeholder",
                content_type="text/plain",
            )
        )
    argo_workflow_path = None
    shared_argo_runtime = None
    argo_plan = None
    if selected_targets["argo"]:
        embedded_inputs = [
            file_entry for file_entry in bundle_files if file_entry["role"] == "input"
        ]
        for step_id in root_step_ids:
            step = steps_by_id[step_id]
            node_dir = _bundle_node_dir(step)
            is_database_source = (
                _clean_string(step.get("type")).lower() == "source"
                and _clean_string(step.get("template")).lower() == "database"
            )
            if not is_database_source and not any(
                file_entry["path"].startswith(f"inputs/{node_dir}/")
                for file_entry in embedded_inputs
            ):
                # Root steps read their inputs from this directory in the image.
                bundle_files.append(
                    _bundle_file(
                        f"inputs/{node_dir}/.gitkeep",
                        "",
                        role="input-directory-placeholder",
                        flow_id=step_id,
                        content_type="text/plain",
                    )
                )
        shared_argo_runtime = _shared_argo_runtime(
            steps,
            ordered_ids,
            dockerfiles_payload,
            embedded_inputs,
        )
        argo_workflow_path = "argo/workflow.yaml"
        argo_workflow = build_argo_workflow_object(
            pipeline_graph,
            dockerfiles_payload,
            files,
            shared_runtime=shared_argo_runtime,
        )
        argo_workflow_yaml = dump_yaml(argo_workflow)
        validate_argo_workflow_yaml(argo_workflow_yaml, step_ids)
        argo_plan = _argo_bundle_plan(
            argo_workflow,
            steps_by_id,
            ordered_ids,
            dockerfiles_payload,
            shared_argo_runtime,
        )
        # The other ways to run it: GPU (when some step can use one) and
        # models baked into the image (when there are reviewed models), keyed
        # by (gpu, models_baked).
        argo_workflows = {(False, False): argo_workflow}
        gpu_workflow = build_argo_workflow_object(
            pipeline_graph,
            dockerfiles_payload,
            files,
            shared_runtime=shared_argo_runtime,
            gpu=True,
        )
        if any(
            argo_bundle.GPU_RESOURCE
            in (((template.get("container") or {}).get("resources") or {}).get("limits") or {})
            for template in gpu_workflow["spec"]["templates"]
        ):
            argo_plan = dataclasses.replace(argo_plan, gpu=True)
            argo_workflows[(True, False)] = gpu_workflow
        if argo_plan.model_store:
            for gpu_option in sorted({gpu for gpu, _ in argo_workflows}):
                argo_workflows[(gpu_option, True)] = build_argo_workflow_object(
                    pipeline_graph,
                    dockerfiles_payload,
                    files,
                    shared_runtime=shared_argo_runtime,
                    models_baked=True,
                    gpu=gpu_option,
                )
        argo_variant_files = []
        for (gpu_option, models_baked), workflow in sorted(argo_workflows.items()):
            if not (gpu_option or models_baked):
                continue
            variant_yaml = dump_yaml(workflow)
            validate_argo_workflow_yaml(variant_yaml, step_ids)
            argo_variant_files.append(
                _bundle_file(
                    argo_bundle.workflow_path(models_baked=models_baked, gpu=gpu_option),
                    variant_yaml,
                    role="argo-workflow-variant",
                    content_type="application/x-yaml;charset=utf-8",
                )
            )
        bundle_files.extend(
            [
                _bundle_file(
                    argo_workflow_path,
                    argo_workflow_yaml,
                    role="argo-workflow",
                    content_type="application/x-yaml;charset=utf-8",
                ),
                *argo_variant_files,
                *[
                    file_entry
                    for image in shared_argo_runtime["images"]
                    for file_entry in (
                        _bundle_file(
                            image["dockerfile"],
                            image["dockerfile_content"],
                            role="argo-runtime",
                            content_type="text/x-dockerfile",
                        ),
                        _bundle_file(
                            image["requirements"],
                            image["requirements_content"],
                            role="argo-runtime",
                        ),
                    )
                ],
                _bundle_file(
                    "argo/constraints.txt",
                    _pipeline_constraints(dockerfiles_payload, steps),
                    role="argo-runtime",
                ),
                *_argo_helper_bundle_files(argo_plan, shared_argo_runtime),
            ]
        )

    dagster_project_path = None
    model_requirements = _model_requirements_for_dagster(
        [steps_by_id[step_id] for step_id in ordered_ids],
        dockerfiles_payload,
    )
    has_model_requirements = bool(model_requirements["models"])
    if selected_targets["dagster"]:
        dagster_project_path = "dagster"
        bundle_files.extend(
            build_dagster_project_files(
                pipeline_graph,
                dockerfiles_payload,
                files,
                project_dir=dagster_project_path,
                bundle_layout=True,
            )
        )
        bundle_files.append(
            _bundle_file(
                "docker-compose.yml",
                _bundle_root_docker_compose_content(
                    has_model_requirements=has_model_requirements,
                ),
                role="dagster-compose",
                content_type="application/x-yaml;charset=utf-8",
            )
        )

    bundle_files.extend([
        _bundle_file(".gitignore", argo_bundle.gitignore(), role="bundle-gitignore"),
        _bundle_file(".dockerignore", argo_bundle.dockerignore(), role="bundle-dockerignore"),
    ])
    bundle_files.append(
        _bundle_file(
            "README.md",
            _deployment_bundle_readme_content(
                targets=selected_targets,
                argo_plan=argo_plan if selected_targets["argo"] else None,
                has_model_requirements=has_model_requirements,
                secret_environment_names=secret_environment_names,
                runtime_environment=runtime_environment,
            ),
            role="bundle-readme",
            content_type="text/markdown;charset=utf-8",
        )
    )

    env_example_names = sorted(
        set(secret_environment_names)
        | {item["name"] for item in runtime_environment}
        # Optional: authenticated Hugging Face access for the model prefetch.
        | ({"HF_TOKEN"} if has_model_requirements else set())
        # Optional: point plugin steps at another address (Argo only).
        | (
            {item.environment for item in argo_plan.plugin_endpoints}
            if argo_plan
            else set()
        )
    )
    if env_example_names:
        bundle_files.append(
            _bundle_file(
                ".env.example",
                "\n".join(f"{name}=" for name in env_example_names) + "\n",
                role="secret-environment-example",
                content_type="text/plain;charset=utf-8",
            )
        )

    run_spec = build_run_spec(
        steps=steps,
        ordered_ids=ordered_ids,
        connections=explicit_edges,
        dependencies=dependencies,
        dockerfiles_payload=dockerfiles_payload,
        targets=selected_targets,
        shared_argo_runtime=shared_argo_runtime,
    )
    bundle_files.append(
        _bundle_file(
            "run-spec.json",
            json.dumps(run_spec, indent=2) + "\n",
            role="run-spec",
            content_type="application/json",
        )
    )

    manifest = {
        "schema_version": "inlumen.deployment-bundle@3",
        "artifact_contract": dict(ARTIFACT_CONTRACT),
        "run_spec": "run-spec.json",
        "targets": selected_targets,
        "readme": "README.md",
        "node_order": ordered_ids,
        "nodes": node_entries,
        "connections": resolved_connections,
        "runtime_environment": runtime_environment,
        "inputs": {
            "path": "inputs",
            "file_count": len(root_input_files),
            "lifecycle": "source-owned",
            "transport": "filesystem",
        },
        "sensitive_parameters": [
            reference
            for node in run_spec["nodes"]
            for reference in node.get("secret_parameters", [])
        ],
        "outputs": {
            "path": "outputs",
            "per_node": [entry["output_path"] for entry in node_entries],
        },
        "argo": (
            {
                "workflow": argo_workflow_path,
                "dockerfile": shared_argo_runtime.get("dockerfile"),
                "requirements": shared_argo_runtime.get("requirements"),
                "image": shared_argo_runtime.get("image"),
                "image_strategy": shared_argo_runtime["strategy"],
                # One entry per image; several when step packages conflict.
                "images": [
                    {
                        "group": image["name"] or None,
                        "dockerfile": image["dockerfile"],
                        "requirements": image["requirements"],
                        "image": image["image"],
                        "image_parameter": image["image_parameter"],
                        "flow_ids": image["flow_ids"],
                        "conflicts": image["conflicts"],
                    }
                    for image in shared_argo_runtime["images"]
                ],
                "environment_hash": shared_argo_runtime["environment_hash"],
                "image_tag": argo_plan.image_tag,
                # One workflow per MODELS / ACCELERATOR choice of the Makefile.
                "workflows": [
                    {
                        "path": argo_bundle.workflow_path(models_baked=models_baked, gpu=gpu_option),
                        "accelerator": "gpu" if gpu_option else "cpu",
                        "models": (
                            ("image" if models_baked else "volume")
                            if argo_plan.model_store
                            else None
                        ),
                    }
                    for gpu_option, models_baked in sorted(argo_workflows)
                ],
                "plugin_endpoints": [
                    {
                        "flow_id": item.flow_id,
                        "plugin": item.plugin,
                        "parameter": item.parameter,
                        "environment": item.environment,
                        "default_url": item.url,
                    }
                    for item in argo_plan.plugin_endpoints
                ],
                "makefile": "argo/Makefile",
                "scripts": {
                    "submit": "argo/submit.sh",
                    **(
                        {"create_secrets": "argo/create-secrets.sh"}
                        if argo_plan.secrets
                        else {}
                    ),
                },
                "cluster_setup": [
                    "argo/k8s/rbac.yaml",
                    "argo/k8s/artifact-repositories.yaml",
                    *(["argo/k8s/model-store-pvc.yaml"] if argo_plan.model_store else []),
                    *(
                        ["argo/k8s/runtime-secrets.example.yaml"]
                        if argo_plan.secrets
                        else []
                    ),
                ],
                "ci_templates": ["ci/github-actions/build-image.yml"],
                "artifact_repository": {
                    "config_map": argo_bundle.ARTIFACT_REPOSITORY_CONFIGMAP,
                    "key": argo_bundle.ARTIFACT_REPOSITORY_KEY,
                },
                "service_account": argo_bundle.SERVICE_ACCOUNT_NAME,
                "model_store": (
                    {
                        "claim": argo_bundle.MODEL_STORE_CLAIM,
                        "mount_path": argo_bundle.MODEL_ROOT,
                        "prefetch_task": argo_bundle.MODEL_PREFETCH_TASK,
                        "requirements": "argo/model-prefetch/model-requirements.json",
                        "flow_ids": shared_argo_runtime["models"]["flow_ids"],
                    }
                    if argo_plan.model_store
                    else None
                ),
                "runtime_secret": argo_bundle.RUNTIME_SECRET_NAME,
                "inputs": {
                    "transport": "image",
                    "path": "inputs",
                    "image_path": "/workspace/inputs",
                },
                "secret_keys": [
                    {
                        "flow_id": item.flow_id,
                        "key": item.key,
                        "environment": item.environment,
                        "required": item.required,
                    }
                    for item in argo_plan.secrets
                ],
            }
            if shared_argo_runtime
            else None
        ),
        "dagster": (
            {
                "project": dagster_project_path,
                "dockerfile": "dagster/Dockerfile",
                "compose": "docker-compose.yml",
                "project_compose": "dagster/docker-compose.yml",
                "dagster_version": DAGSTER_PINNED_VERSION,
                "model_artifact_count": len(model_requirements["models"]),
            }
            if dagster_project_path
            else None
        ),
    }
    bundle_files.append(
        _bundle_file(
            "bundle-manifest.json",
            json.dumps(manifest, indent=2) + "\n",
            role="bundle-manifest",
            content_type="application/json",
        )
    )

    deduped = _dedupe_bundle_files(bundle_files)
    return {
        "files": deduped,
        "manifest": manifest,
        "guardrails": {
            "valid": True,
            "checks": [
                "canonical deployment bundle layout generated",
                "engine-neutral inlumen.run-spec@4 generated",
                "node runtime artifacts copied under nodes/<node>/",
                "root inputs and per-node output directories declared",
                "selected deployment targets generated deterministically",
                "Argo reuses one shared pipeline image when selected",
            ],
        },
    }
