"""Shared Argo runtime image and helper files of a deployment bundle.

This module checks which steps can share one image (their Python
requirements must not conflict), builds the shared Argo runtime (image
Dockerfiles, model prefetch), plans the Argo bundle options, and writes the
Argo helper files (Makefile, scripts, cluster setup, CI template). The
workflow itself is built in `export.argo_workflow`.
"""

import hashlib
import json
import re
from typing import Any, Dict, List, Sequence

from packaging.requirements import InvalidRequirement, Requirement

from export import argo_bundle
from auth.node_secrets import runtime_secret_name
from export.artifact_templates import (
    UV_PINNED_VERSION,
    _model_prefetch_source,
)
from export.bundle_common import (
    DeploymentArtifactValidationError,
    _bundle_file,
    _clean_string,
    _deployment_files_for_step,
)
from export.pipeline_steps import (
    _bundle_node_dir,
    _kubernetes_secret_key,
    _runtime_secret_parameters,
)
from export.dockerfile_artifacts import (
    _runtime_entrypoint_filename,
    _runtime_environment_for_step,
)
from export.step_requirements import (
    _model_requirements_for_dagster,
    _package_dependencies,
)


def _requirement_specifiers(requirements: Sequence[str]) -> Dict[str, Any]:
    """Combine each package's version specifiers; skip options and URLs."""
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name

    combined: Dict[str, Any] = {}
    for line in requirements:
        text = line.split("#", 1)[0].strip()
        if not text or text.startswith("-"):
            continue
        try:
            requirement = Requirement(text)
        except InvalidRequirement:
            continue
        if requirement.url:
            continue
        name = canonicalize_name(requirement.name)
        combined[name] = combined.get(name, SpecifierSet()) & requirement.specifier
    return combined


def _specifiers_overlap(first: Any, second: Any) -> bool:
    """Whether some version satisfies both sets, judged from their bounds.

    Offline and approximate: candidates are the versions named in the
    specifiers, versions just above them (``.1``, ``.post1``) and ``0``. A
    missed overlap only splits the image unnecessarily; it never merges
    incompatible steps.
    """
    from packaging.version import InvalidVersion, Version

    combined = first & second
    if not str(combined):
        return True
    candidates = {"0"}
    for specifier in combined:
        version = specifier.version.rstrip(".*")
        candidates.update({version, f"{version}.0", f"{version}.1", f"{version}.post1"})
    for candidate in candidates:
        try:
            if combined.contains(Version(candidate), prereleases=True):
                return True
        except InvalidVersion:
            continue
    return False


def _requirement_conflict(first: Sequence[str], second: Sequence[str]) -> str:
    """Name a package the two requirement lists cannot both satisfy, or ''."""
    first_specifiers = _requirement_specifiers(first)
    second_specifiers = _requirement_specifiers(second)
    for name in sorted(set(first_specifiers) & set(second_specifiers)):
        if not _specifiers_overlap(first_specifiers[name], second_specifiers[name]):
            return name
    return ""


def _compatible_requirement_groups(
    ordered_ids: Sequence[str],
    step_requirements: Dict[str, List[str]],
) -> List[dict]:
    """Place steps, in order, into the first group they are compatible with."""
    groups: List[dict] = []
    for step_id in ordered_ids:
        requirements = step_requirements.get(step_id) or []
        conflicts = []
        for group in groups:
            package = _requirement_conflict(group["requirements"], requirements)
            if not package:
                group["flow_ids"].append(step_id)
                group["requirements"].extend(requirements)
                break
            conflicts.append({"flow_ids": list(group["flow_ids"]), "package": package})
        else:
            groups.append({
                "flow_ids": [step_id],
                "requirements": list(requirements),
                "conflicts": conflicts,
            })
    return groups


def _shared_argo_runtime(
    steps: Sequence[dict],
    ordered_ids: Sequence[str],
    dockerfiles_payload: Any,
    input_files: Sequence[dict] = (),
) -> dict:
    """Describe the Python image(s) that hold every node and the root inputs.

    Usually one shared image. When steps pin packages that cannot be installed
    together, they are split into the fewest compatible groups, one image each.
    """
    steps_by_id = {step["flow_id"]: step for step in steps}
    step_requirements: Dict[str, List[str]] = {}
    digest_entries: List[dict] = []
    nodes: dict[str, dict] = {}

    for step_id in ordered_ids:
        step = steps_by_id[step_id]
        node_dir = _bundle_node_dir(step)
        step_files = _deployment_files_for_step(dockerfiles_payload, step_id)
        filenames = {
            _clean_string(file_entry.get("filename"))
            for file_entry in step_files
        }
        missing_runtime_files = [
            filename
            for filename in ("main.py", "node-manifest.json")
            if filename not in filenames
        ]
        if missing_runtime_files:
            raise DeploymentArtifactValidationError(
                "Shared Argo runtime validation failed",
                [
                    f"Node {step_id} is missing {', '.join(missing_runtime_files)}; "
                    "the shared runtime requires one deterministic entrypoint and "
                    "manifest per node."
                ],
            )
        step_requirements[step_id] = _package_dependencies(dockerfiles_payload, step_id)
        for file_entry in step_files:
            content = str(file_entry.get("content") or "")
            digest_entries.append(
                {
                    "flow_id": step_id,
                    "filename": _clean_string(file_entry.get("filename")),
                    "sha256": _clean_string(file_entry.get("sha256"))
                    or hashlib.sha256(content.encode("utf-8")).hexdigest(),
                }
            )
        working_dir = f"/workspace/nodes/{node_dir}"
        entrypoint_filename = _runtime_entrypoint_filename(
            dockerfiles_payload,
            step_id,
        )
        nodes[step_id] = {
            "working_dir": working_dir,
            "command": ["python", f"{working_dir}/{entrypoint_filename}"],
            "context_path": f"{working_dir}/node-manifest.json",
            "input_dir": f"/workspace/inputs/{node_dir}",
        }
    for file_entry in input_files:
        content = str(file_entry.get("content") or "")
        digest_entries.append(
            {
                "flow_id": "inputs",
                "filename": _clean_string(file_entry.get("path")),
                "sha256": _clean_string(file_entry.get("sha256"))
                or hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
        )

    model_requirements = _model_requirements_for_dagster(
        [steps_by_id[step_id] for step_id in ordered_ids],
        dockerfiles_payload,
    )
    models = None
    if model_requirements["models"]:
        models = {
            "flow_ids": sorted({model["flow_id"] for model in model_requirements["models"]}),
            "requirements_path": "/workspace/model-prefetch/model-requirements.json",
            "script_path": "/workspace/model-prefetch/model_prefetch.py",
            "requirements_content": json.dumps(model_requirements, indent=2, sort_keys=True) + "\n",
            "script_content": _model_prefetch_source(),
        }
        for filename, content in (
            ("model-requirements.json", models["requirements_content"]),
            ("model_prefetch.py", models["script_content"]),
        ):
            digest_entries.append({
                "flow_id": "model-prefetch",
                "filename": filename,
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            })

    groups = _compatible_requirement_groups(ordered_ids, step_requirements)
    grouped = len(groups) > 1
    prefetch_group = (
        next(
            index for index, group in enumerate(groups)
            if set(group["flow_ids"]) & set(models["flow_ids"])
        )
        if models
        else None
    )
    sorted_digests = sorted(digest_entries, key=lambda item: (item["flow_id"], item["filename"]))
    images = []
    for index, group in enumerate(groups):
        requirements = list(group["requirements"])
        if index == prefetch_group and not any(
            re.match(r"huggingface[-_]hub\b", requirement.strip(), re.IGNORECASE)
            for requirement in requirements
        ):
            # The prefetch step downloads reviewed snapshots with huggingface_hub.
            requirements.append("huggingface-hub")
        requirements.append("jsonschema>=4.23,<5")
        unique_requirements: List[str] = []
        seen_requirements: set[str] = set()
        for requirement in requirements:
            cleaned = requirement.strip()
            key = cleaned.lower()
            if not cleaned or key in seen_requirements:
                continue
            seen_requirements.add(key)
            unique_requirements.append(cleaned)
        name = f"env-{index + 1}" if grouped else ""
        hashed = {
            "python": "3.11",
            "requirements": unique_requirements,
            "files": sorted_digests,
        }
        if grouped:
            hashed["group"] = name
        environment_hash = hashlib.sha256(
            json.dumps(hashed, sort_keys=True).encode("utf-8")
        ).hexdigest()
        requirements_content = "\n".join(unique_requirements)
        if requirements_content:
            requirements_content += "\n"
        images.append({
            "name": name,
            "flow_ids": list(group["flow_ids"]),
            "conflicts": group["conflicts"],
            "directory": f"argo/images/{name}" if grouped else "argo",
            "environment_hash": environment_hash,
            "requirements_content": requirements_content,
            "image": (
                f"{argo_bundle.IMAGE_NAME}-{name}:{environment_hash[:12]}"
                if grouped
                else f"inlumen/pipeline:{environment_hash[:12]}"
            ),
            "image_parameter": f"pipeline-image-{name}" if grouped else "pipeline-image",
        })

    model_prefetch_copy = (
        f"""# The model-prefetch task fills the model store before the model steps run.
COPY argo/model-prefetch /workspace/model-prefetch
# `make -C argo image MODELS=bake` runs the same prefetch here instead, into
# {argo_bundle.MODEL_ROOT} in the image, for clusters without shared storage or
# internet access. HF_TOKEN comes in as a BuildKit secret, never as a layer.
ARG INLUMEN_MODELS=volume
ARG INLUMEN_ASR_PROFILE=auto
RUN --mount=type=secret,id=hf_token \\
    if [ "$INLUMEN_MODELS" = "bake" ]; then \\
      HF_TOKEN="$(cat /run/secrets/hf_token 2>/dev/null || true)" \\
      INLUMEN_MODEL_ROOT={argo_bundle.MODEL_ROOT} \\
      INLUMEN_MODEL_REQUIREMENTS={models["requirements_path"]} \\
      INLUMEN_ACCELERATOR="$INLUMEN_ACCELERATOR" \\
      INLUMEN_ASR_DEVICE=auto \\
      INLUMEN_ASR_PROFILE="$INLUMEN_ASR_PROFILE" \\
      HF_HUB_DISABLE_XET=1 HF_HUB_ETAG_TIMEOUT=30 HF_HUB_DOWNLOAD_TIMEOUT=600 \\
      python {models["script_path"]}; \\
    elif [ "$INLUMEN_MODELS" != "volume" ]; then \\
      echo "INLUMEN_MODELS must be volume or bake" >&2; exit 1; \\
    fi
"""
        if models
        else ""
    )
    def dockerfile_for(image: dict) -> str:
        directory = image["directory"]
        environment_hash = image["environment_hash"]
        return f"""# syntax=docker/dockerfile:1.7
FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:{UV_PINNED_VERSION} /uv /uvx /bin/
ENV PYTHONUNBUFFERED=1
# CPU-only PyTorch by default; build with --build-arg INLUMEN_ACCELERATOR=gpu for CUDA.
ARG INLUMEN_ACCELERATOR=cpu
ARG INLUMEN_PYTORCH_CPU_INDEX_URL=https://download.pytorch.org/whl/cpu
WORKDIR /workspace
# requirements.lock is optional: `make -C argo lock` creates it.
COPY {directory}/requirements.txt argo/constraints.txt {directory}/requirements.lock* /tmp/inlumen/
RUN --mount=type=cache,target=/root/.cache/uv \\
    if [ "$INLUMEN_ACCELERATOR" = "cpu" ] && grep -Eiq '^torch([<>=!~].*)?$' /tmp/inlumen/requirements.txt; then \\
      TORCH_REQUIREMENT="$(grep -Ei '^torch([<>=!~].*)?$' /tmp/inlumen/requirements.txt | head -n 1)" \\
      && uv pip install --system --index-url "$INLUMEN_PYTORCH_CPU_INDEX_URL" "$TORCH_REQUIREMENT"; \\
    fi \\
    && if [ -s /tmp/inlumen/requirements.lock ]; then \\
      uv pip install --system -r /tmp/inlumen/requirements.lock; \\
    elif [ -s /tmp/inlumen/requirements.txt ]; then \\
      uv pip install --system -r /tmp/inlumen/requirements.txt -c /tmp/inlumen/constraints.txt; \\
    fi
{model_prefetch_copy}COPY nodes /workspace/nodes
# Root inputs travel inside the image: keep it in a private registry.
COPY inputs /workspace/inputs
LABEL inlumen.runtime.environment-hash="{environment_hash}"
"""

    for image in images:
        image["dockerfile"] = f"{image['directory']}/Dockerfile"
        image["requirements"] = f"{image['directory']}/requirements.txt"
        image["dockerfile_content"] = dockerfile_for(image)
    runtime = {
        "inputs_embedded": True,
        "models": models,
        "nodes": nodes,
        "images": images,
    }
    if not grouped:
        image = images[0]
        return {
            **runtime,
            "strategy": "shared",
            "image": image["image"],
            "environment_hash": image["environment_hash"],
            "dockerfile": image["dockerfile"],
            "requirements": image["requirements"],
            "dockerfile_content": image["dockerfile_content"],
            "requirements_content": image["requirements_content"],
        }
    return {
        **runtime,
        "strategy": "grouped",
        # Identifies the whole set of images (bundle manifest, README).
        "environment_hash": hashlib.sha256(
            "".join(image["environment_hash"] for image in images).encode("utf-8")
        ).hexdigest(),
        "image_parameter_by_step": {
            step_id: image["image_parameter"]
            for image in images
            for step_id in image["flow_ids"]
        },
        "dockerfile_by_step": {
            step_id: image["dockerfile"]
            for image in images
            for step_id in image["flow_ids"]
        },
        "prefetch_image_parameter": (
            images[prefetch_group]["image_parameter"] if prefetch_group is not None else ""
        ),
    }


def _argo_bundle_plan(
    workflow: dict,
    steps_by_id: Dict[str, dict],
    ordered_ids: Sequence[str],
    dockerfiles_payload: Any,
    shared_runtime: dict,
) -> argo_bundle.ArgoBundlePlan:
    """Read the settings and secrets the generated workflow expects."""
    spec = workflow.get("spec") or {}
    # The .env variable behind each Secret key the workflow references.
    secret_environment: Dict[str, str] = {}
    for step_id in ordered_ids:
        for key in _runtime_secret_parameters(steps_by_id[step_id], dockerfiles_payload):
            secret_environment[_kubernetes_secret_key(step_id, key)] = runtime_secret_name(
                step_id, key
            )
        for requirement in _runtime_environment_for_step(dockerfiles_payload, step_id):
            name = _clean_string(requirement.get("name"))
            if name and requirement.get("secret"):
                secret_environment[_kubernetes_secret_key(step_id, name)] = name

    environment_parameters = []
    plugin_endpoints = []
    secrets: Dict[str, argo_bundle.ArgoSecretKey] = {}
    seen_parameters = set()
    parameter_defaults = {
        item.get("name"): item.get("value")
        for item in (spec.get("arguments") or {}).get("parameters") or []
    }
    for template in spec.get("templates") or []:
        flow_id = _clean_string(
            ((template.get("metadata") or {}).get("annotations") or {}).get(
                "inlumen.ai/flow-id"
            )
        )
        plugin = (
            ((template.get("metadata") or {}).get("annotations") or {}).get("inlumen.ai/plugin")
            or ""
        )
        for item in (template.get("container") or {}).get("env") or []:
            value = item.get("value")
            match = re.fullmatch(r"\{\{workflow\.parameters\.([^}]+)\}\}", str(value or ""))
            if match and item["name"] == argo_bundle.PLUGIN_BASE_URL_ENV:
                parameter = match.group(1)
                plugin_endpoints.append(
                    argo_bundle.ArgoPluginEndpoint(
                        flow_id=flow_id,
                        plugin=plugin,
                        parameter=parameter,
                        environment="INLUMEN_PLUGIN_URL_"
                        + re.sub(r"[^A-Za-z0-9]+", "_", parameter.removeprefix("plugin-url-")).upper(),
                        url=str(parameter_defaults.get(parameter) or ""),
                    )
                )
                continue
            if match and match.group(1) not in seen_parameters:
                seen_parameters.add(match.group(1))
                environment_parameters.append(
                    argo_bundle.ArgoEnvironmentParameter(
                        flow_id=flow_id,
                        parameter=match.group(1),
                        environment=item["name"],
                    )
                )
            reference = (item.get("valueFrom") or {}).get("secretKeyRef") or {}
            key = reference.get("key")
            if reference.get("name") != argo_bundle.RUNTIME_SECRET_NAME or not key:
                continue
            required = not reference.get("optional", False)
            previous = secrets.get(key)
            secrets[key] = argo_bundle.ArgoSecretKey(
                flow_id=flow_id,
                key=key,
                environment=secret_environment.get(key) or item["name"],
                required=required or bool(previous and previous.required),
            )

    return argo_bundle.ArgoBundlePlan(
        image_tag=shared_runtime["environment_hash"][:12],
        image_groups=tuple(
            argo_bundle.ArgoImageGroup(
                name=image["name"],
                image_tag=image["environment_hash"][:12],
                flow_ids=tuple(image["flow_ids"]),
                labels=tuple(
                    _clean_string(steps_by_id[step_id].get("label")) or step_id
                    for step_id in image["flow_ids"]
                ),
                conflicts=tuple(conflict["package"] for conflict in image["conflicts"]),
            )
            for image in shared_runtime["images"]
        )
        if shared_runtime.get("strategy") == "grouped"
        else (),
        model_store=bool(shared_runtime.get("models")),
        environment_parameters=tuple(environment_parameters),
        secrets=tuple(secrets[key] for key in sorted(secrets)),
        plugin_endpoints=tuple(plugin_endpoints),
    )


def _argo_helper_bundle_files(
    plan: argo_bundle.ArgoBundlePlan,
    shared_runtime: dict,
) -> List[dict]:
    files = [
        _bundle_file("argo/Makefile", argo_bundle.makefile(plan, uv_version=UV_PINNED_VERSION),
                     role="argo-tooling", content_type="text/x-makefile"),
        _bundle_file("argo/submit.sh", argo_bundle.submit_script(plan),
                     role="argo-tooling", content_type="text/x-shellscript", executable=True),
        _bundle_file("argo/k8s/rbac.yaml", argo_bundle.rbac_manifest(),
                     role="argo-cluster-setup", content_type="application/x-yaml;charset=utf-8"),
        _bundle_file("argo/k8s/artifact-repositories.yaml", argo_bundle.artifact_repositories_manifest(),
                     role="argo-cluster-setup", content_type="application/x-yaml;charset=utf-8"),
        _bundle_file("ci/github-actions/build-image.yml", argo_bundle.github_actions_template(plan),
                     role="ci-template", content_type="application/x-yaml;charset=utf-8"),
    ]
    models = shared_runtime.get("models")
    if models:
        files.extend([
            _bundle_file("argo/model-prefetch/model-requirements.json", models["requirements_content"],
                         role="argo-model-prefetch", content_type="application/json"),
            _bundle_file("argo/model-prefetch/model_prefetch.py", models["script_content"],
                         role="argo-model-prefetch", content_type="text/x-python"),
            _bundle_file("argo/k8s/model-store-pvc.yaml", argo_bundle.model_store_pvc_manifest(),
                         role="argo-cluster-setup", content_type="application/x-yaml;charset=utf-8"),
        ])
    if plan.secrets:
        files.extend([
            _bundle_file("argo/create-secrets.sh", argo_bundle.create_secrets_script(plan),
                         role="argo-tooling", content_type="text/x-shellscript", executable=True),
            _bundle_file("argo/k8s/runtime-secrets.example.yaml", argo_bundle.runtime_secrets_example(plan),
                         role="argo-cluster-setup", content_type="application/x-yaml;charset=utf-8"),
        ])
    return files
