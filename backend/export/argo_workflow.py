"""Argo workflow of a deployment bundle: build and validation.

This module builds the Argo Workflow object for the steps of a design
(`build_argo_workflow_object`, `build_argo_workflow_yaml`) and checks its
shape (`validate_argo_workflow_object`, `validate_argo_workflow_yaml`)
without network access. The bundle assembly in `export.deployment_artifacts`
calls `build_argo_workflow_object` through its own module namespace, so a
test that patches `export.deployment_artifacts.build_argo_workflow_object`
still reaches the export.
"""

import json
import re
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence

from export import argo_bundle
from inlumen.contracts.artifact_contract import ArtifactBinding
from export.artifact_templates import (
    CODEGEN_GENERATOR,
    _ARGO_PORT_RUNNER,
)
from export.bundle_common import (
    DeploymentArtifactValidationError,
    _argo_name,
    _clean_string,
    _deployment_file_content,
    _json_object,
    dump_yaml,
)
from export.pipeline_steps import (
    _declared_bindings,
    _dependency_lookup,
    _direct_parameter_environment_name,
    _is_codegen_dockerfile_payload,
    _is_current_codegen_step,
    _kubernetes_secret_key,
    _required_output_ports,
    _resolved_artifact_bindings,
    _runtime_artifact_contract,
    _runtime_secret_parameters,
    _step_runtime_parameters,
    _step_secret_parameters,
    _topological_order,
    _validate_flat_task_output_contract,
    extract_pipeline_edges,
    extract_pipeline_steps,
    select_runtime_steps,
)
from export.dockerfile_artifacts import (
    _dockerfile_lookup,
    _dockerfiles_from_payload,
    _extract_json_cmd_from_dockerfile,
    _runtime_environment_for_step,
    _select_command,
    validate_dockerfile_artifacts,
)
from export.step_requirements import (
    _model_requirements_for_dagster,
    _package_dependencies,
)

try:
    import yaml
except Exception:  # pragma: no cover - runtime image installs PyYAML.
    yaml = None


def _validate_codegen_argo_shape(
    *,
    bindings: Sequence[ArtifactBinding],
) -> None:
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for binding in bindings:
        counts[(binding.target_node, binding.target_port)] += 1
    errors = [
        f"Node {node_id} input port {port_id} has multiple producers; add distinct "
        "input ports or an explicit merge Task before Argo export."
        for (node_id, port_id), count in sorted(counts.items())
        if count > 1
    ]
    if errors:
        raise DeploymentArtifactValidationError(
            "Generated-script Argo Workflow guardrail validation failed",
            errors,
        )


def _build_codegen_argo_workflow_object(
    *,
    steps: Sequence[dict],
    ordered_ids: Sequence[str],
    dependencies: Dict[str, List[str]],
    bindings: Sequence[ArtifactBinding],
    dockerfiles_by_step: Dict[str, dict],
    dockerfiles_payload: Any,
    shared_runtime: Optional[dict] = None,
    models_baked: bool = False,
    gpu: bool = False,
) -> dict:
    """Build the workflow; `models_baked` and `gpu` pick the bundle variant."""
    _validate_codegen_argo_shape(bindings=bindings)
    steps_by_id = {step["flow_id"]: step for step in steps}
    bindings_by_target: Dict[str, list[ArtifactBinding]] = defaultdict(list)
    for binding in bindings:
        bindings_by_target[binding.target_node].append(binding)
    child_lookup: Dict[str, List[str]] = {step_id: [] for step_id in ordered_ids}
    for child, parents in dependencies.items():
        for parent in parents:
            child_lookup[parent].append(child)
    leaf_ids = [step_id for step_id in ordered_ids if not child_lookup[step_id]]
    # Steps without output ports (Destinations) publish nothing themselves, so
    # keep what reaches them under the run's output prefix instead.
    delivered_keys: Dict[tuple[str, str], str] = {}
    for binding in sorted(bindings, key=lambda item: (item.target_node, item.target_port)):
        target_outputs = (steps_by_id[binding.target_node].get("ports") or {}).get("outputs") or []
        if not target_outputs:
            delivered_keys.setdefault(
                (binding.source_node, binding.source_port),
                f"{_argo_name(binding.target_node)}/{_argo_name(binding.target_port, 'input')}",
            )

    tasks = []
    entry_template = {
        "name": "inlumen-pipeline",
        "dag": {"tasks": tasks},
    }
    workflow_outputs = []
    for leaf_id in leaf_ids:
        output_ports = (steps_by_id[leaf_id].get("ports") or {}).get("outputs") or []
        for port in output_ports:
            port_id = _clean_string(port.get("id"))
            if not port_id:
                continue
            result_name = (
                "result"
                if len(leaf_ids) == 1 and len(output_ports) == 1
                else _argo_name(f"result-{leaf_id}-{port_id}")
            )
            workflow_outputs.append(
                {
                    "name": result_name,
                    "from": (
                        f"{{{{tasks.{_argo_name(leaf_id)}.outputs.artifacts."
                        f"{_argo_name(port_id)}}}}}"
                    ),
                }
            )
    if workflow_outputs:
        entry_template["outputs"] = {
            "artifacts": workflow_outputs
        }

    templates = [entry_template]
    shared_image_parameter = "pipeline-image"
    # Grouped bundles build one image per compatible package set; each step
    # runs on its group's image.
    step_image_parameters = (shared_runtime or {}).get("image_parameter_by_step") or {}
    prefetch_image_parameter = (
        (shared_runtime or {}).get("prefetch_image_parameter") or shared_image_parameter
    )
    # Reviewed models are fetched once into a persistent volume by the first
    # task, then mounted read-only at /models by the steps that use them.
    # Baked models are already at /models in the image.
    model_store = (shared_runtime or {}).get("models") or {}
    model_flow_ids = set(model_store.get("flow_ids") or [])
    model_volume = bool(model_store) and not models_baked
    accelerator = "gpu" if gpu else "cpu"
    model_parameters = []
    if model_store:
        model_parameters.append({"name": "asr-profile", "value": "auto"})
        model_selection_env = [
            {"name": "INLUMEN_ACCELERATOR", "value": accelerator},
            {"name": "INLUMEN_ASR_DEVICE", "value": "auto"},
            {"name": "INLUMEN_ASR_PROFILE", "value": "{{workflow.parameters.asr-profile}}"},
            {"name": "INLUMEN_MODEL_ROOT", "value": argo_bundle.MODEL_ROOT},
        ]
    if model_volume:
        tasks.append({
            "name": argo_bundle.MODEL_PREFETCH_TASK,
            "template": argo_bundle.MODEL_PREFETCH_TASK,
        })
        templates.append({
            "name": argo_bundle.MODEL_PREFETCH_TASK,
            "metadata": {"annotations": {"inlumen.ai/role": "model-prefetch"}},
            "container": {
                "image": f"{{{{workflow.parameters.{prefetch_image_parameter}}}}}",
                "imagePullPolicy": "IfNotPresent",
                "command": ["python", model_store["script_path"]],
                "env": [
                    *model_selection_env,
                    {"name": "INLUMEN_MODEL_REQUIREMENTS", "value": model_store["requirements_path"]},
                    {"name": "INLUMEN_MODEL_VERIFY_ON_START", "value": "manifest"},
                    {"name": "HF_HOME", "value": f"{argo_bundle.MODEL_ROOT}/huggingface"},
                    {"name": "HF_HUB_CACHE", "value": f"{argo_bundle.MODEL_ROOT}/huggingface"},
                    {"name": "HF_HUB_ETAG_TIMEOUT", "value": "30"},
                    {"name": "HF_HUB_DOWNLOAD_TIMEOUT", "value": "600"},
                    {"name": "HF_HUB_DISABLE_XET", "value": "1"},
                    {"name": "PYTHONUNBUFFERED", "value": "1"},
                    {
                        "name": "HF_TOKEN",
                        "valueFrom": {
                            "secretKeyRef": {
                                "name": argo_bundle.RUNTIME_SECRET_NAME,
                                "key": "HF_TOKEN",
                                "optional": True,
                            },
                        },
                    },
                ],
                "volumeMounts": [
                    {"name": argo_bundle.MODEL_STORE_VOLUME, "mountPath": argo_bundle.MODEL_ROOT},
                ],
                "resources": {
                    "requests": {"cpu": "500m", "memory": "512Mi"},
                    "limits": {"cpu": "1", "memory": "2Gi"},
                },
            },
        })
    input_parameters = []
    environment_parameters = []
    seen_environment_parameters = set()
    plugin_parameters = []
    model_resource_classes: Dict[str, List[str]] = defaultdict(list)
    for model in _model_requirements_for_dagster(
        [steps_by_id[step_id] for step_id in ordered_ids],
        dockerfiles_payload,
    )["models"]:
        model_resource_classes[model["flow_id"]].append(_clean_string(model.get("resource_class")))
    image_parameters = (
        [
            {"name": group["image_parameter"], "value": group["image"]}
            for group in shared_runtime["images"]
        ]
        if (shared_runtime or {}).get("strategy") == "grouped"
        else [
            {
                "name": shared_image_parameter,
                "value": _clean_string((shared_runtime or {}).get("image"))
                or "inlumen/pipeline:latest",
            }
        ]
        if shared_runtime
        else []
    )

    # Bundles copy the root inputs into the shared image, so root steps read
    # them from there instead of downloading an input archive.
    inputs_embedded = bool((shared_runtime or {}).get("inputs_embedded"))
    for step_id in ordered_ids:
        parent_ids = dependencies.get(step_id) or []
        step = steps_by_id[step_id]
        incoming_bindings = bindings_by_target.get(step_id) or []
        is_database_source = (
            _clean_string(step.get("type")).lower() == "source"
            and _clean_string(step.get("template")).lower() == "database"
        )
        task = {
            "name": _argo_name(step_id),
            "template": _argo_name(step_id),
        }
        if incoming_bindings:
            task["arguments"] = {
                "artifacts": [
                    {
                        "name": _argo_name(binding.target_port, "input"),
                        "from": (
                            f"{{{{tasks.{_argo_name(binding.source_node)}.outputs.artifacts."
                            f"{_argo_name(binding.source_port, 'output')}}}}}"
                        ),
                    }
                    for binding in incoming_bindings
                ]
            }
        elif not is_database_source and not inputs_embedded:
            input_parameter = _argo_name(f"input-artifact-key-{step_id}")
            input_parameters.append(
                {
                    "name": input_parameter,
                    "value": f"inlumen/input/{_argo_name(step_id)}.tgz",
                }
            )
            task["arguments"] = {
                "artifacts": [{
                    "name": "run-inputs",
                    "s3": {
                        "key": f"{{{{workflow.parameters.{input_parameter}}}}}"
                    },
                }]
            }
        if parent_ids:
            task["dependencies"] = [_argo_name(parent) for parent in parent_ids]
        if model_volume and step_id in model_flow_ids:
            task["dependencies"] = [
                argo_bundle.MODEL_PREFETCH_TASK,
                *(task.get("dependencies") or []),
            ]
        tasks.append(task)

    for step_id in ordered_ids:
        step = steps_by_id[step_id]
        incoming_bindings = bindings_by_target.get(step_id) or []
        dockerfile = dockerfiles_by_step[step_id]
        image_parameter = (
            step_image_parameters.get(step_id, shared_image_parameter)
            if shared_runtime
            else _argo_name(f"image-{step_id}", "image")
        )
        if not shared_runtime:
            image_parameters.append(
                {
                    "name": image_parameter,
                    "value": dockerfile["image"],
                }
            )

        shared_node = (
            ((shared_runtime or {}).get("nodes") or {}).get(step_id) or {}
        )
        command = shared_node.get("command") or dockerfile.get("command")
        if not isinstance(command, list) or not all(isinstance(item, str) for item in command):
            command = _extract_json_cmd_from_dockerfile(_clean_string(dockerfile.get("content")))
        if not command:
            command = ["python", "/app/main.py"]

        output_artifacts = []
        output_port_ids = []
        for port in (step.get("ports") or {}).get("outputs") or []:
            port_id = _clean_string(port.get("id"))
            if not port_id:
                continue
            output_port_ids.append(port_id)
            output_artifact = {
                "name": _argo_name(port_id, "output"),
                "path": f"/inlumen/outputs/{port_id}",
                "archive": {"none": {}},
            }
            if step_id in leaf_ids:
                output_artifact["s3"] = {
                    "key": (
                        f"{{{{workflow.parameters.output-artifact-prefix}}}}/"
                        f"{_argo_name(step_id)}/{_argo_name(port_id)}"
                    )
                }
            elif (step_id, port_id) in delivered_keys:
                output_artifact["s3"] = {
                    "key": (
                        f"{{{{workflow.parameters.output-artifact-prefix}}}}/"
                        f"{delivered_keys[(step_id, port_id)]}"
                    )
                }
            output_artifacts.append(output_artifact)

        env = [
            {"name": "INLUMEN_FLOW_ID", "value": step_id},
            # The public Task ABI is intentionally just these two directories.
            {
                "name": "PIPELINE_INPUT_DIR",
                "value": (
                    _clean_string(shared_node.get("input_dir"))
                    if inputs_embedded and not incoming_bindings
                    else "/inlumen/inputs"
                ),
            },
            {"name": "PIPELINE_OUTPUT_DIR", "value": "/inlumen/outputs"},
        ]
        if step.get("label"):
            env.append({"name": "INLUMEN_STEP_LABEL", "value": step["label"]})
        if step.get("description"):
            env.append({"name": "INLUMEN_STEP_DESCRIPTION", "value": step["description"]})
        runtime_parameters = _step_runtime_parameters(step)
        if runtime_parameters:
            env.append({
                "name": "INLUMEN_PARAMS_JSON",
                "value": json.dumps(runtime_parameters, ensure_ascii=False, sort_keys=True),
            })
            env.append({
                "name": "PIPELINE_PARAMS_JSON",
                "value": json.dumps(runtime_parameters, ensure_ascii=False, sort_keys=True),
            })
        for key, value in sorted(runtime_parameters.items()):
            env_name = "INLUMEN_PARAM_" + re.sub(r"[^A-Za-z0-9]+", "_", key).upper().strip("_")
            if env_name != "INLUMEN_PARAM_":
                env.append({"name": env_name, "value": str(value)})
                env.append({
                    "name": env_name.replace("INLUMEN_", "PIPELINE_"),
                    "value": str(value),
                })
            direct_name = _direct_parameter_environment_name(key)
            if direct_name:
                env.append({"name": direct_name, "value": str(value)})
        for key in _runtime_secret_parameters(step, dockerfiles_payload):
            env_name = "INLUMEN_PARAM_" + re.sub(r"[^A-Za-z0-9]+", "_", key).upper().strip("_")
            if env_name != "INLUMEN_PARAM_":
                env.append({
                    "name": env_name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, key),
                        },
                    },
                })
                env.append({
                    "name": env_name.replace("INLUMEN_", "PIPELINE_"),
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, key),
                        },
                    },
                })
            direct_name = _direct_parameter_environment_name(key)
            if direct_name:
                env.append({
                    "name": direct_name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, key),
                        },
                    },
                })
        runtime_environment = _runtime_environment_for_step(
            dockerfiles_payload,
            step_id,
        )
        if step_id in model_flow_ids:
            env.extend(model_selection_env)
        node_manifest = _json_object(
            _deployment_file_content(dockerfiles_payload, step_id, "node-manifest.json")
        )
        capabilities = node_manifest.get("capabilities")
        declared_resources = (
            capabilities.get("resources")
            if isinstance(capabilities, dict) and isinstance(capabilities.get("resources"), dict)
            else {}
        )
        resource_profile = argo_bundle.select_resource_profile(
            model_resource_classes.get(step_id, []),
            _package_dependencies(dockerfiles_payload, step_id),
        )
        step_gpu = gpu and argo_bundle.wants_gpu(resource_profile, declared_resources)
        try:
            resources = argo_bundle.step_resources(
                resource_profile, declared_resources, gpu=step_gpu
            )
        except ValueError as exc:
            raise DeploymentArtifactValidationError(
                "Argo Workflow guardrail validation failed",
                [f"Node {step_id}: {exc}"],
            ) from exc
        if step_gpu and step_id not in model_flow_ids:
            env.append({"name": "INLUMEN_ACCELERATOR", "value": accelerator})
        # Plugin steps call the endpoint pinned in their manifest; a parameter
        # lets the deploying organisation point them at an in-cluster service.
        adapter = node_manifest.get("adapter")
        plugin_endpoint = (
            _clean_string(adapter.get("endpoint"))
            if isinstance(adapter, dict) and isinstance(adapter.get("plugin"), dict)
            else ""
        )
        if plugin_endpoint:
            plugin_parameter = _argo_name(f"plugin-url-{_argo_name(step_id)}")
            plugin_parameters.append({"name": plugin_parameter, "value": plugin_endpoint})
            env.append({
                "name": argo_bundle.PLUGIN_BASE_URL_ENV,
                "value": f"{{{{workflow.parameters.{plugin_parameter}}}}}",
            })
        existing_env_names = {item.get("name") for item in env}
        for requirement in runtime_environment:
            name = _clean_string(requirement.get("name"))
            if not name or name in existing_env_names:
                continue
            if requirement.get("secret"):
                env.append({
                    "name": name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, name),
                            "optional": not bool(requirement.get("required")),
                        },
                    },
                })
            else:
                parameter_name = _argo_name(f"env-{step_id}-{name}")
                if parameter_name not in seen_environment_parameters:
                    seen_environment_parameters.add(parameter_name)
                    environment_parameters.append({"name": parameter_name, "value": ""})
                env.append({
                    "name": name,
                    "value": f"{{{{workflow.parameters.{parameter_name}}}}}",
                })
            existing_env_names.add(name)

        annotations = {
            "inlumen.ai/flow-id": step_id,
            "inlumen.ai/type": step.get("type") or "task",
            "inlumen.ai/generator": _clean_string(dockerfile.get("generator"))
            or CODEGEN_GENERATOR,
            "inlumen.ai/dockerfile": (
                _clean_string(
                    ((shared_runtime or {}).get("dockerfile_by_step") or {}).get(step_id)
                )
                or _clean_string((shared_runtime or {}).get("dockerfile"))
                or dockerfile["dockerfile_filename"]
            ),
        }
        if dockerfile.get("configuration_hash"):
            annotations["inlumen.ai/configuration-hash"] = dockerfile["configuration_hash"]
        if step.get("label"):
            annotations["inlumen.ai/label"] = step["label"]
        if _clean_string(step.get("template")):
            # Read back by the Argo import: for a Flow step it names the behavior.
            annotations["inlumen.ai/template"] = _clean_string(step.get("template"))
        if plugin_endpoint:
            plugin = adapter["plugin"]
            annotations["inlumen.ai/plugin"] = (
                f"{_clean_string(plugin.get('id'))}@{_clean_string(plugin.get('version'))}"
            )

        template = {
                "name": _argo_name(step_id),
                "metadata": {"annotations": annotations},
                "container": {
                    "image": f"{{{{workflow.parameters.{image_parameter}}}}}",
                    "imagePullPolicy": "IfNotPresent",
                    "workingDir": _clean_string(shared_node.get("working_dir"))
                    or "/app",
                    "command": [
                        "python",
                        "-c",
                        _ARGO_PORT_RUNNER,
                        json.dumps(command),
                        json.dumps(output_port_ids),
                        json.dumps(runtime_environment),
                        json.dumps([
                            f"/inlumen/staging/{binding.target_port}"
                            for binding in incoming_bindings
                        ]),
                        json.dumps(_required_output_ports(step, bindings)),
                        json.dumps(_runtime_artifact_contract(step, dockerfiles_payload)),
                        json.dumps(_declared_bindings(step, incoming_bindings, steps_by_id, dockerfiles_payload,
                            lambda binding: f"/inlumen/staging/{binding.target_port}")),
                    ],
                    "env": env,
                },
            }
        template["container"]["resources"] = resources
        if model_volume and step_id in model_flow_ids:
            template["container"]["volumeMounts"] = [{
                "name": argo_bundle.MODEL_STORE_VOLUME,
                "mountPath": argo_bundle.MODEL_ROOT,
                "readOnly": True,
            }]
        if output_artifacts:
            template["outputs"] = {"artifacts": output_artifacts}
        if incoming_bindings:
            template["inputs"] = {
                "artifacts": [
                    {
                        "name": _argo_name(binding.target_port, "input"),
                        "path": f"/inlumen/staging/{binding.target_port}",
                    }
                    for binding in incoming_bindings
                ]
            }
        elif not inputs_embedded and not (
            _clean_string(step.get("type")).lower() == "source"
            and _clean_string(step.get("template")).lower() == "database"
        ):
            template["inputs"] = {
                "artifacts": [{"name": "run-inputs", "path": "/inlumen/inputs"}]
            }
        templates.append(template)

    workflow = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Workflow",
        "metadata": {
            "generateName": "inlumen-codegen-",
            "labels": {
                "app.kubernetes.io/name": "inlumen-codegen-workflow",
                "app.kubernetes.io/component": "deployment-artifact",
            },
        },
        "spec": {
            "entrypoint": "inlumen-pipeline",
            "artifactRepositoryRef": {
                "configMap": "inlumen-artifact-repositories",
                "key": "minio",
            },
            "arguments": {
                "parameters": [
                    *input_parameters,
                    *environment_parameters,
                    *plugin_parameters,
                    {
                        "name": "output-artifact-prefix",
                        "value": "inlumen/output",
                    },
                    *model_parameters,
                    *image_parameters,
                ],
            },
            "templates": templates,
        },
    }
    if model_volume:
        workflow["spec"]["volumes"] = [{
            "name": argo_bundle.MODEL_STORE_VOLUME,
            "persistentVolumeClaim": {"claimName": argo_bundle.MODEL_STORE_CLAIM},
        }]
    return workflow


def build_argo_workflow_object(
    pipeline_graph: Optional[dict],
    dockerfiles_payload: Any,
    files: Any = None,
    *,
    shared_runtime: Optional[dict] = None,
    models_baked: bool = False,
    gpu: bool = False,
) -> dict:
    all_steps = extract_pipeline_steps(pipeline_graph, files)
    if not all_steps:
        raise ValueError("No pipeline steps were found for Argo Workflow generation.")

    edges = extract_pipeline_edges(pipeline_graph)
    steps = select_runtime_steps(all_steps)
    _validate_flat_task_output_contract(steps)
    step_ids = [step["flow_id"] for step in steps]
    dockerfiles = _dockerfiles_from_payload(dockerfiles_payload)
    if not dockerfiles:
        raise ValueError("Dockerfile metadata is required for Argo Workflow generation.")
    validate_dockerfile_artifacts(dockerfiles, step_ids, steps)

    explicit_edges = [
        edge for edge in edges if edge.get("source") in step_ids and edge.get("target") in step_ids
    ]
    if not explicit_edges:
        ordered_ids = [step["flow_id"] for step in steps]
        explicit_edges = [
            {"source": ordered_ids[idx], "target": ordered_ids[idx + 1]}
            for idx in range(len(ordered_ids) - 1)
        ]

    ordered_ids = _topological_order(step_ids, explicit_edges)
    steps_by_id = {step["flow_id"]: step for step in steps}
    dependencies = _dependency_lookup(step_ids, explicit_edges)
    bindings = _resolved_artifact_bindings(steps_by_id, explicit_edges)
    dockerfiles_by_step = _dockerfile_lookup(dockerfiles)

    if steps and (
        all(_is_current_codegen_step(step) for step in steps)
        or _is_codegen_dockerfile_payload(step_ids, dockerfiles_by_step)
    ):
        workflow = _build_codegen_argo_workflow_object(
            steps=steps,
            ordered_ids=ordered_ids,
            dependencies=dependencies,
            bindings=bindings,
            dockerfiles_by_step=dockerfiles_by_step,
            dockerfiles_payload=dockerfiles_payload,
            shared_runtime=shared_runtime,
            models_baked=models_baked,
            gpu=gpu,
        )
        validate_argo_workflow_object(workflow, step_ids)
        return workflow

    tasks = []
    templates = [
        {
            "name": "inlumen-pipeline",
            "dag": {
                "tasks": tasks,
            },
        }
    ]

    for step_id in ordered_ids:
        task = {
            "name": _argo_name(step_id),
            "template": _argo_name(step_id),
        }
        dependency_names = [_argo_name(dep) for dep in dependencies.get(step_id, [])]
        if dependency_names:
            task["dependencies"] = dependency_names
        tasks.append(task)

    for step_id in ordered_ids:
        step = steps_by_id[step_id]
        dockerfile = dockerfiles_by_step.get(step_id, {})
        shared_node = (
            ((shared_runtime or {}).get("nodes") or {}).get(step_id) or {}
        )
        image = (
            _clean_string((shared_runtime or {}).get("image"))
            or _clean_string(dockerfile.get("image"))
            or f"inlumen/{_argo_name(step_id)}:latest"
        )
        command = shared_node.get("command") or dockerfile.get("command")
        if not isinstance(command, list) or not all(isinstance(item, str) for item in command):
            command = _extract_json_cmd_from_dockerfile(_clean_string(dockerfile.get("content")))
        if not command:
            command = _select_command(step)

        env = [
            {"name": "INLUMEN_FLOW_ID", "value": step_id},
            {"name": "INLUMEN_STEP_TYPE", "value": step.get("type") or "task"},
        ]
        if step.get("label"):
            env.append({"name": "INLUMEN_STEP_LABEL", "value": step["label"]})
        if step.get("description"):
            env.append({"name": "INLUMEN_STEP_DESCRIPTION", "value": step["description"]})
        if step.get("endpoint"):
            env.append({"name": "INLUMEN_ENDPOINT", "value": step["endpoint"]})
        if step.get("database"):
            env.append({"name": "INLUMEN_DATABASE", "value": step["database"]})
        if step.get("files"):
            env.append(
                {
                    "name": "INLUMEN_FILES",
                    "value": json.dumps([entry["filename"] for entry in step["files"]]),
                }
            )
        runtime_parameters = _step_runtime_parameters(step)
        if runtime_parameters:
            env.append({
                "name": "INLUMEN_PARAMS_JSON",
                "value": json.dumps(runtime_parameters, ensure_ascii=False, sort_keys=True),
            })
            env.append({
                "name": "PIPELINE_PARAMS_JSON",
                "value": json.dumps(runtime_parameters, ensure_ascii=False, sort_keys=True),
            })
        for key, value in sorted(runtime_parameters.items()):
            env_name = "INLUMEN_PARAM_" + re.sub(r"[^A-Za-z0-9]+", "_", key).upper().strip("_")
            if env_name != "INLUMEN_PARAM_":
                env.append({"name": env_name, "value": str(value)})
                env.append({
                    "name": env_name.replace("INLUMEN_", "PIPELINE_"),
                    "value": str(value),
                })
            direct_name = _direct_parameter_environment_name(key)
            if direct_name:
                env.append({"name": direct_name, "value": str(value)})
        for key in _step_secret_parameters(step):
            env_name = "INLUMEN_PARAM_" + re.sub(r"[^A-Za-z0-9]+", "_", key).upper().strip("_")
            if env_name != "INLUMEN_PARAM_":
                env.append({
                    "name": env_name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, key),
                        },
                    },
                })
                env.append({
                    "name": env_name.replace("INLUMEN_", "PIPELINE_"),
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, key),
                        },
                    },
                })
            direct_name = _direct_parameter_environment_name(key)
            if direct_name:
                env.append({
                    "name": direct_name,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": "inlumen-runtime-secrets",
                            "key": _kubernetes_secret_key(step_id, key),
                        },
                    },
                })

        annotations = {
            "inlumen.ai/flow-id": step_id,
            "inlumen.ai/type": step.get("type") or "task",
        }
        if step.get("label"):
            annotations["inlumen.ai/label"] = step["label"]
        if _clean_string(step.get("template")):
            annotations["inlumen.ai/template"] = _clean_string(step.get("template"))
        if dockerfile.get("dockerfile_filename"):
            annotations["inlumen.ai/dockerfile"] = dockerfile["dockerfile_filename"]

        templates.append(
            {
                "name": _argo_name(step_id),
                "metadata": {"annotations": annotations},
                "container": {
                    "image": image,
                    "imagePullPolicy": "IfNotPresent",
                    "workingDir": _clean_string(shared_node.get("working_dir"))
                    or "/app",
                    "command": command,
                    "env": env,
                },
            }
        )

    workflow = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Workflow",
        "metadata": {
            "generateName": "inlumen-pipeline-",
            "labels": {
                "app.kubernetes.io/name": "inlumen-pipeline",
                "app.kubernetes.io/component": "deployment-artifact",
            },
        },
        "spec": {
            "entrypoint": "inlumen-pipeline",
            "templates": templates,
        },
    }
    validate_argo_workflow_object(workflow, step_ids)
    return workflow


def validate_argo_workflow_object(workflow: Any, expected_step_ids: Optional[Iterable[str]] = None) -> None:
    errors: List[str] = []
    if not isinstance(workflow, dict):
        raise DeploymentArtifactValidationError(
            "Argo Workflow guardrail validation failed",
            ["workflow must be an object"],
        )

    if workflow.get("apiVersion") != "argoproj.io/v1alpha1":
        errors.append("apiVersion must be argoproj.io/v1alpha1")
    if workflow.get("kind") != "Workflow":
        errors.append("kind must be Workflow")

    metadata = workflow.get("metadata")
    if not isinstance(metadata, dict):
        errors.append("metadata must be present")
    elif not (metadata.get("name") or metadata.get("generateName")):
        errors.append("metadata.name or metadata.generateName is required")

    spec = workflow.get("spec")
    if not isinstance(spec, dict):
        errors.append("spec must be present")
        spec = {}

    entrypoint = spec.get("entrypoint")
    templates = spec.get("templates")
    if not isinstance(entrypoint, str) or not entrypoint:
        errors.append("spec.entrypoint is required")
    if not isinstance(templates, list) or not templates:
        errors.append("spec.templates must be a non-empty list")
        templates = []

    template_names = [
        template.get("name")
        for template in templates
        if isinstance(template, dict) and template.get("name")
    ]
    duplicate_templates = sorted({name for name in template_names if template_names.count(name) > 1})
    for template_name in duplicate_templates:
        errors.append(f"duplicate template name '{template_name}'")
    template_by_name = {
        template.get("name"): template
        for template in templates
        if isinstance(template, dict) and template.get("name")
    }
    if entrypoint and entrypoint not in template_by_name:
        errors.append(f"entrypoint template '{entrypoint}' is missing")

    entry_template = template_by_name.get(entrypoint, {})
    tasks = ((entry_template.get("dag") or {}).get("tasks") or []) if isinstance(entry_template, dict) else []
    if not isinstance(tasks, list) or not tasks:
        errors.append("entrypoint template must include dag.tasks")
        tasks = []

    task_templates = set()
    task_names = set()
    for task in tasks:
        if not isinstance(task, dict):
            errors.append("dag task must be an object")
            continue
        task_name = task.get("name")
        template_name = task.get("template")
        if not task_name or not template_name:
            errors.append("each dag task requires name and template")
            continue
        if task_name in task_names:
            errors.append(f"duplicate dag task name '{task_name}'")
        task_names.add(task_name)
        task_templates.add(template_name)
        if template_name not in template_by_name:
            errors.append(f"task '{task_name}' references missing template '{template_name}'")
    for task in tasks:
        if not isinstance(task, dict):
            continue
        for dependency in task.get("dependencies") or []:
            if dependency not in task_names:
                errors.append(
                    f"task '{task.get('name')}' depends on missing task '{dependency}'"
                )

    expected_template_names = {
        _argo_name(step_id)
        for step_id in (expected_step_ids or [])
        if _clean_string(step_id)
    }
    for template_name in sorted(expected_template_names - task_templates):
        errors.append(f"missing dag task for step template '{template_name}'")

    for template_name in task_templates:
        template = template_by_name.get(template_name, {})
        container = template.get("container") if isinstance(template, dict) else None
        script = template.get("script") if isinstance(template, dict) else None
        if not isinstance(container, dict) and not isinstance(script, dict):
            errors.append(f"template '{template_name}' must define container or script")
            continue
        executable = container if isinstance(container, dict) else script
        if not executable.get("image"):
            errors.append(f"template '{template_name}' is missing image")
        if not (executable.get("command") or executable.get("source")):
            errors.append(f"template '{template_name}' is missing command/source")

    if errors:
        raise DeploymentArtifactValidationError("Argo Workflow guardrail validation failed", errors)


def validate_argo_workflow_yaml(
    yaml_text: str,
    expected_step_ids: Optional[Iterable[str]] = None,
) -> None:
    errors: List[str] = []
    if not _clean_string(yaml_text):
        errors.append("YAML content is empty")
    if "```" in yaml_text:
        errors.append("YAML content contains markdown code fences")
    if errors:
        raise DeploymentArtifactValidationError("Argo Workflow guardrail validation failed", errors)

    if yaml is None:
        for required in ("apiVersion:", "kind:", "metadata:", "spec:", "templates:"):
            if required not in yaml_text:
                errors.append(f"YAML content is missing {required}")
        if errors:
            raise DeploymentArtifactValidationError("Argo Workflow guardrail validation failed", errors)
        return

    try:
        docs = list(yaml.safe_load_all(yaml_text))
    except Exception as exc:
        raise DeploymentArtifactValidationError(
            "Argo Workflow guardrail validation failed",
            [f"YAML parsing failed: {exc}"],
        ) from exc

    if len(docs) != 1:
        raise DeploymentArtifactValidationError(
            "Argo Workflow guardrail validation failed",
            ["YAML must contain exactly one document"],
        )
    validate_argo_workflow_object(docs[0], expected_step_ids)


def build_argo_workflow_yaml(
    pipeline_graph: Optional[dict],
    dockerfiles_payload: Any,
    files: Any = None,
    *,
    shared_runtime: Optional[dict] = None,
) -> str:
    steps = extract_pipeline_steps(pipeline_graph, files)
    runtime_steps = select_runtime_steps(steps)
    workflow = build_argo_workflow_object(
        pipeline_graph,
        dockerfiles_payload,
        files,
        shared_runtime=shared_runtime,
    )
    yaml_text = dump_yaml(workflow)
    validate_argo_workflow_yaml(
        yaml_text,
        [step["flow_id"] for step in runtime_steps],
    )
    return yaml_text
