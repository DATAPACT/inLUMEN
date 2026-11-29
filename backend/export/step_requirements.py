"""Python, model and system requirements of pipeline steps.

This module reads the Python requirements of each step from its deployment
files and collects the model and system package requirements that a bundle
must install. Some function names contain "dagster", but the Argo export
and the run spec use the same functions, so they are kept apart from
`export.dagster_project`.
"""

from typing import Any, List, Sequence, Tuple

from inlumen.contracts.artifact_runtime import ArtifactContractError
from export.bundle_common import (
    DeploymentArtifactValidationError,
    _clean_string,
    _deployment_file_content,
    _deployment_files_for_step,
    _json_object,
)


def _parse_requirements_for_dagster_project(content: str, package_files=None) -> List[str]:
    from inlumen.contracts.task_package_contract import resolve_requirements
    try:
        return resolve_requirements({**(package_files or {}), "requirements.txt": content})
    except ArtifactContractError as exc:
        raise DeploymentArtifactValidationError("Invalid Task dependencies", [str(exc)]) from exc


def _package_dependencies(payload, flow_id):
    from storage.artifact_content import decode_artifact_content
    files = {item["filename"]: decode_artifact_content(item) for item in _deployment_files_for_step(payload, flow_id)}
    return _parse_requirements_for_dagster_project(files.get("requirements.txt", b""), files)


def _pipeline_constraints(payload, steps):
    from storage.artifact_content import decode_artifact_content
    from inlumen.contracts.task_package_contract import resolve_requirements
    constraints = []
    for step in steps:
        files = {item["filename"]: decode_artifact_content(item) for item in _deployment_files_for_step(payload, step["flow_id"])}
        constraints.extend(resolve_requirements(files, with_constraints=True)[1])
    return "\n".join(dict.fromkeys(constraints)) + "\n"


def _model_requirements_for_dagster(
    steps: Sequence[dict],
    dockerfiles_payload: Any,
) -> dict:
    models: List[dict] = []
    seen: set[Tuple[str, str, str]] = set()

    def append_model(
        *,
        flow_id: str,
        adapter_id: str,
        model_id: str,
        model_revision: str,
        resource_class: str = "",
        model_variants: dict | None = None,
        runtime_selection: dict | None = None,
        artifact_policy: dict | None = None,
    ) -> None:
        key = (adapter_id, model_id, model_revision)
        if key in seen:
            return
        seen.add(key)
        variants = model_variants or {}
        models.append(
            {
                "flow_id": flow_id,
                "adapter_id": adapter_id,
                "model_id": model_id,
                "model_revision": model_revision,
                "resource_class": resource_class or "heavy_cpu_or_gpu",
                "model_variants": variants,
                "runtime_selection": runtime_selection or {},
                "profile_env": (
                    "INLUMEN_ASR_PROFILE"
                    if adapter_id == "faster-whisper" and variants
                    else ""
                ),
                "device_env": (
                    "INLUMEN_ASR_DEVICE"
                    if adapter_id == "faster-whisper" and variants
                    else ""
                ),
                "artifact_policy": artifact_policy or {},
            }
        )

    for step in steps:
        flow_id = _clean_string(step.get("flow_id"))
        manifest_content = _deployment_file_content(
            dockerfiles_payload,
            flow_id,
            "node-manifest.json",
        )
        manifest = _json_object(manifest_content)
        declared_models = manifest.get("model_requirements")
        if isinstance(declared_models, list):
            for declared in declared_models:
                if not isinstance(declared, dict) or declared.get("runtime") != "local":
                    continue
                model_id = _clean_string(declared.get("model_id"))
                model_revision = _clean_string(declared.get("model_revision"))
                if model_id and model_revision:
                    append_model(
                        flow_id=flow_id,
                        adapter_id=_clean_string(declared.get("adapter_id")) or "user-declared-model",
                        model_id=model_id,
                        model_revision=model_revision,
                        resource_class=(
                            _clean_string(declared.get("resource_class"))
                            or "heavy_cpu_or_gpu"
                        ),
                        model_variants=(
                            declared.get("model_variants")
                            if isinstance(declared.get("model_variants"), dict)
                            else {}
                        ),
                        runtime_selection=(
                            declared.get("runtime_selection")
                            if isinstance(declared.get("runtime_selection"), dict)
                            else {}
                        ),
                    )
        plan = (
            manifest.get("implementation_plan")
            if isinstance(manifest.get("implementation_plan"), dict)
            else {}
        )
        artifact_policy = (
            plan.get("artifact_policy")
            if isinstance(plan.get("artifact_policy"), dict)
            else {}
        )
        resolution = (
            plan.get("resolution")
            if isinstance(plan.get("resolution"), dict)
            else {}
        )
        model_id = _clean_string(plan.get("model_id"))
        model_revision = _clean_string(plan.get("model_revision"))
        if not (
            model_id
            and model_revision
            and plan.get("execution_profile") == "trusted_heavy_model"
            and resolution.get("status") == "resolved"
            and artifact_policy.get("schema_version")
            == "inlumen.model-artifact-policy@1"
            and artifact_policy.get("acquisition") == "deployment-preflight"
            and artifact_policy.get("runtime_access") == "verified-local-only"
        ):
            continue
        adapter_id = _clean_string(plan.get("adapter_id"))
        variants = (
            plan.get("model_variants")
            if isinstance(plan.get("model_variants"), dict)
            else {}
        )
        runtime_selection = (
            plan.get("runtime_selection")
            if isinstance(plan.get("runtime_selection"), dict)
            else {}
        )
        append_model(
            flow_id=flow_id,
            adapter_id=adapter_id,
            model_id=model_id,
            model_revision=model_revision,
            resource_class=(
                _clean_string(plan.get("resource_class"))
                or "heavy_cpu_or_gpu"
            ),
            model_variants=variants,
            runtime_selection=runtime_selection,
            artifact_policy=artifact_policy,
        )
    return {
        "schema_version": "inlumen.model-requirements@1",
        "models": models,
    }


def _system_requirements_for_dagster(
    steps: Sequence[dict],
    dockerfiles_payload: Any,
) -> list[str]:
    """Collect reviewed OS packages declared by canonical node manifests."""
    allowed = {"ffmpeg"}
    packages: list[str] = []
    for step in steps:
        flow_id = _clean_string(step.get("flow_id"))
        manifest = _json_object(
            _deployment_file_content(
                dockerfiles_payload,
                flow_id,
                "node-manifest.json",
            )
        )
        capabilities = (
            manifest.get("capabilities")
            if isinstance(manifest.get("capabilities"), dict)
            else {}
        )
        dependencies = (
            capabilities.get("dependencies")
            if isinstance(capabilities.get("dependencies"), dict)
            else {}
        )
        for package in dependencies.get("system") or []:
            normalized = _clean_string(package).lower()
            if normalized and normalized not in allowed:
                raise DeploymentArtifactValidationError(
                    "Dagster deployment dependency validation failed",
                    [
                        f"Node {flow_id} requests unsupported system package "
                        f"{normalized!r}."
                    ],
                )
            if normalized and normalized not in packages:
                packages.append(normalized)
    return packages
