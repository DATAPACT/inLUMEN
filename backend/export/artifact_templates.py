"""Constants and fixed text for the deployment bundle export.

This module holds the constants of the export (pinned tool versions,
generator names, the artifact contract) and the fixed source text that the
export writes into bundles: the Argo port runner script, the model prefetch
script and the Dagster files that do not depend on the design. None of it
reads the design. It is kept apart from `export.deployment_artifacts` so
that the generator code is shorter and the embedded text can be read on its
own. `export.deployment_artifacts` imports every name back, so existing
import paths keep working.
"""

import re

from inlumen.contracts import artifact_runtime_source


DOCKERFILE_INSTRUCTIONS = {
    "ADD",
    "ARG",
    "CMD",
    "COPY",
    "ENTRYPOINT",
    "ENV",
    "EXPOSE",
    "FROM",
    "HEALTHCHECK",
    "LABEL",
    "ONBUILD",
    "RUN",
    "SHELL",
    "STOPSIGNAL",
    "USER",
    "VOLUME",
    "WORKDIR",
}
DOCKERFILE_NAME_RE = re.compile(r"^Dockerfile\.([A-Za-z0-9][A-Za-z0-9_.-]*)$")
STEP_ID_RE = re.compile(r"files-step-id-([^/]+)$")
CODEGEN_GENERATOR = "inlumen-codegen-service"
ATTACHED_RUNTIME_GENERATOR = "inlumen-attached-runtime"
MANAGED_ADAPTER_GENERATOR = "inlumen-managed-adapter"
CONTROL_FLOW_GENERATOR = "inlumen-control-flow"
DAGSTER_PINNED_VERSION = "1.13.12"
DAGSTER_LIBRARY_PINNED_VERSION = "0.29.12"
UV_PINNED_VERSION = "0.11.32"
ARTIFACT_CONTRACT = {
    "schema_version": "inlumen.artifact-contract@4",
    "transport": "filesystem",
    "artifacts_per_connection": 1,
    "input_environment": "PIPELINE_INPUT_DIR",
    "output_environment": "PIPELINE_OUTPUT_DIR",
    "recursive": True,
    "input_layout": "<artifact-relative-path>",
    "output_layout": "<artifact-relative-path>",
    "port_namespaced": False,
    "run_isolation": "<run_id>",
    "source_agnostic": True,
    "connector_agnostic": True,
}
_DIRECT_PARAMETER_ENVIRONMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_PARAMETER_ENVIRONMENT_NAMES = {
    "PIPELINE_INPUT_DIR",
    "PIPELINE_OUTPUT_DIR",
    "PIPELINE_PARAMS_JSON",
}

_ARGO_PORT_RUNNER = artifact_runtime_source() + '\n' + r'''import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

def same_file_contents(first, second):
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as first_handle, second.open("rb") as second_handle:
        while True:
            first_chunk = first_handle.read(1024 * 1024)
            second_chunk = second_handle.read(1024 * 1024)
            if first_chunk != second_chunk:
                return False
            if not first_chunk:
                return True


def remove_path(path):
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.exists():
        shutil.rmtree(path)


def publish_staged_directory(staging, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    previous = None
    if destination.exists() or destination.is_symlink():
        previous = Path(tempfile.mkdtemp(
            prefix=f".{destination.name}.previous-",
            dir=destination.parent,
        ))
        previous.rmdir()
        os.replace(destination, previous)
    try:
        os.replace(staging, destination)
    except Exception:
        if previous is not None and (previous.exists() or previous.is_symlink()):
            os.replace(previous, destination)
        raise
    else:
        if previous is not None:
            remove_path(previous)


command = json.loads(sys.argv[1])
ports = [str(value).strip() for value in json.loads(sys.argv[2]) if str(value).strip()]
requirements = json.loads(sys.argv[3])
staging_roots = [Path(value) for value in json.loads(sys.argv[4])]
missing = [
    item["name"] for item in requirements
    if item.get("required") and not os.getenv(str(item.get("name") or ""))
]
if missing:
    raise RuntimeError(
        "Missing required runtime environment variable(s): " + ", ".join(sorted(missing))
    )
contract = json.loads(sys.argv[6]) if len(sys.argv) > 6 else {}
if contract.get("contract_id") == CONTRACT_ID:
    bindings = json.loads(sys.argv[7]) if len(sys.argv) > 7 else []
    input_dir = Path(os.environ["PIPELINE_INPUT_DIR"])
    published = Path(os.environ["PIPELINE_OUTPUT_DIR"])
    if published.exists():
        shutil.rmtree(published)
    work = published.parent / "runtime"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    output = work / "publish"
    inputs = stage_bound_artifacts(bindings, input_dir) if bindings else [validate_artifact(input_dir, item) for item in contract.get("inputs", [])]
    env = {**os.environ, **prepare_node_environment(input_dir, output, work, inputs, contract,
        json.loads(os.environ.get("PIPELINE_PARAMS_JSON", "{}")))}
    result = subprocess.run(command, env=env)
    if result.returncode:
        raise SystemExit(result.returncode)
    receipt = work / "outputs.json"
    actual = json.loads(receipt.read_text()).get("outputs") if receipt.is_file() else None
    validated = (
        validate_result(output, contract.get("outputs", []), actual, producer=os.environ.get("INLUMEN_FLOW_ID", "producer"))
        if contract.get("outputs") or ports
        else []
    )
    published.mkdir(parents=True, exist_ok=True)
    publish_port_artifacts(output, validated, published, ports[0] if ports else "result")
    raise SystemExit(0)
if staging_roots:
    input_dir = Path(os.environ["PIPELINE_INPUT_DIR"])
    input_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(
        prefix=f".{input_dir.name}.staging-",
        dir=input_dir.parent,
    ))
    owners = {}
    try:
        for source_root in staging_roots:
            if not source_root.is_dir():
                raise RuntimeError(f"Required upstream artifact is missing: {source_root}")
            for source in sorted(source_root.rglob("*")):
                if not source.is_file():
                    continue
                relative = source.relative_to(source_root)
                destination = staging_dir / relative
                existing = owners.get(relative)
                if existing is not None:
                    if same_file_contents(source, existing):
                        continue
                    raise RuntimeError(
                        f"Upstream artifacts collide at {relative.as_posix()!r}; "
                        "add a Task that merges or renames them."
                    )
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                owners[relative] = source
        publish_staged_directory(staging_dir, input_dir)
    except Exception:
        remove_path(staging_dir)
        raise
result = subprocess.run(command)
if result.returncode:
    raise SystemExit(result.returncode)
output_dir = Path(os.environ["PIPELINE_OUTPUT_DIR"])
output_dir.mkdir(parents=True, exist_ok=True)
declared = set(ports)
root_entries = [
    path for path in sorted(output_dir.iterdir())
    if path.name not in declared and path.name != ".gitkeep"
]
if root_entries:
    if len(ports) != 1:
        names = ", ".join(path.name for path in root_entries)
        raise RuntimeError(
            "Task wrote artifacts outside declared output-port directories: " + names
        )
    port_dir = output_dir / ports[0]
    port_dir.mkdir(parents=True, exist_ok=True)
    for source in root_entries:
        destination = port_dir / source.name
        if destination.exists():
            raise RuntimeError(f"Output collision at {destination}")
        shutil.move(str(source), str(destination))
required_ports = json.loads(sys.argv[5]) if len(sys.argv) > 5 else ports
for port in required_ports:
    if not any(
        path.is_file() and path.name not in {
            ".gitkeep", "input_manifest.json", "output_manifest.json"
        }
        for path in (output_dir / port).rglob("*")
    ):
        raise RuntimeError(
            f"Required output port {port!r} contains no artifacts. "
            "The node must write output files to PIPELINE_OUTPUT_DIR before completing."
        )
for port in ports:
    (output_dir / port).mkdir(parents=True, exist_ok=True)
'''


def _model_prefetch_source() -> str:
    return '''from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

MODEL_MANIFEST_SCHEMA = "inlumen.model-artifact@1"
# Weights for other frameworks that the Python runtime never loads. A
# repository often ships the same model as PyTorch, TensorFlow and Flax files,
# which more than doubles the download. Root-level ONNX, GGUF and CTranslate2
# files are kept: some models are published only in those formats.
# INLUMEN_MODEL_PREFETCH_ALL_FILES=1 downloads every file of the repository.
SKIPPED_MODEL_FILES = [
    "*.h5",
    "*.msgpack",
    "*.ot",
    "*.tflite",
    "*.mlmodel",
    "*.mlpackage/*",
    "coreml/*",
    "onnx/*",
    "openvino/*",
]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_integrity(snapshot: Path) -> tuple[list[dict], str]:
    files = []
    tree = hashlib.sha256()
    for path in sorted(snapshot.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file():
            continue
        relative = path.relative_to(snapshot).as_posix()
        size = path.stat().st_size
        sha256 = _sha256_file(path)
        files.append({"path": relative, "size_bytes": size, "sha256": sha256})
        tree.update(f"{sha256} {size} {relative}\\n".encode("utf-8"))
    if not files:
        raise RuntimeError(f"Downloaded model snapshot is empty: {snapshot}")
    return files, tree.hexdigest()


def _safe_snapshot(model_root: Path, relative_path: str) -> Path:
    candidate = Path(relative_path)
    if not relative_path or candidate.is_absolute():
        raise RuntimeError("Model manifest contains an unsafe snapshot path.")
    snapshot = (model_root / candidate).resolve()
    try:
        snapshot.relative_to(model_root)
    except ValueError as exc:
        raise RuntimeError("Model snapshot escapes the configured model root.") from exc
    if not snapshot.is_dir():
        raise RuntimeError(f"Model snapshot is missing: {snapshot}")
    return snapshot


def _register_default_revision(model_root: Path, model_id: str, revision: str) -> None:
    """Make a pinned snapshot discoverable by libraries requesting ``main``.

    Some model SDKs accept a friendly model alias and internally request the
    repository's default revision.  The build has already reviewed and pinned
    the exact commit, so this local cache ref maps that alias to the verified
    snapshot without enabling outbound network access.
    """
    repository_cache = (
        model_root
        / "huggingface"
        / ("models--" + model_id.replace("/", "--"))
    )
    refs_dir = repository_cache / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    # Unique temporary names: runs of several workspaces can prefetch the
    # same model into a shared store at the same time.
    temporary_ref = refs_dir / f"main.{os.urandom(8).hex()}.tmp"
    # huggingface_hub reads this file verbatim when resolving an alias such as
    # ``main``. Unlike our JSON manifests, the ref must not be newline
    # terminated: the newline becomes part of the revision and prevents the
    # otherwise-present snapshot from being found in offline mode.
    temporary_ref.write_text(revision, encoding="utf-8")
    temporary_ref.replace(refs_dir / "main")


def _existing_verified_artifact(
    model_root: Path,
    model_id: str,
    revision: str,
    spec_sha256: str,
) -> Path | None:
    artifact_dir = model_root / "artifacts" / spec_sha256
    manifest_path = artifact_dir / "inlumen-model-manifest.json"
    verified_path = artifact_dir / "VERIFIED"
    if not manifest_path.is_file() or not verified_path.is_file():
        return None
    manifest_bytes = manifest_path.read_bytes()
    if verified_path.read_text(encoding="utf-8").strip() != hashlib.sha256(
        manifest_bytes
    ).hexdigest():
        return None
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    if (
        manifest.get("schema_version") != MODEL_MANIFEST_SCHEMA
        or manifest.get("model_id") != model_id
        or manifest.get("model_revision") != revision
        or manifest.get("spec_sha256") != spec_sha256
    ):
        return None
    snapshot = _safe_snapshot(model_root, str(manifest.get("snapshot_path") or ""))
    if str(os.getenv("INLUMEN_MODEL_VERIFY_ON_START") or "manifest").lower() == "full":
        _, tree_sha256 = _snapshot_integrity(snapshot)
        if tree_sha256 != manifest.get("tree_sha256"):
            return None
    return snapshot


def _selected_specs(requirements: dict) -> list[dict]:
    selected = {}
    accelerator = str(os.getenv("INLUMEN_ACCELERATOR") or "cpu").lower()
    for requirement in requirements.get("models") or []:
        if not isinstance(requirement, dict):
            continue
        model_id = str(requirement.get("model_id") or "").strip()
        revision = str(requirement.get("model_revision") or "").strip()
        variants = requirement.get("model_variants") or {}
        if isinstance(variants, dict) and variants:
            profile_env = str(requirement.get("profile_env") or "")
            requested_profile = str(
                (os.getenv(profile_env) or "") if profile_env else ""
            ).strip().lower()
            runtime_selection = requirement.get("runtime_selection") or {}
            if not requested_profile:
                requested_profile = str(
                    runtime_selection.get("default_profile") or "auto"
                ).lower()
            if requested_profile == "auto":
                device_env = str(requirement.get("device_env") or "")
                device = str(
                    (os.getenv(device_env) or "") if device_env else ""
                ).lower()
                if not device or device == "auto":
                    device = "cuda" if accelerator == "gpu" else "cpu"
                requested_profile = str(
                    (runtime_selection.get("auto_profile_by_device") or {}).get(
                        device,
                        "accuracy",
                    )
                ).lower()
            if requested_profile not in variants:
                raise RuntimeError(
                    f"Unsupported model profile {requested_profile!r} for "
                    f"{requirement.get('adapter_id') or model_id}."
                )
            selected_variant = variants[requested_profile]
            model_id = str(selected_variant.get("model_id") or "").strip()
            revision = str(selected_variant.get("model_revision") or "").strip()
        if not model_id or not revision:
            raise RuntimeError("Reviewed model requirement is missing id or revision.")
        selected[f"{model_id}@{revision}"] = {
            "model_id": model_id,
            "model_revision": revision,
        }
    return [selected[key] for key in sorted(selected)]


def _acquire(model_root: Path, model_id: str, revision: str) -> Path:
    spec_sha256 = hashlib.sha256(f"{model_id}@{revision}".encode("utf-8")).hexdigest()
    existing = _existing_verified_artifact(
        model_root,
        model_id,
        revision,
        spec_sha256,
    )
    if existing is not None:
        _register_default_revision(model_root, model_id, revision)
        print(f"[inlumen:model-prefetch] verified cache hit {model_id}@{revision}", flush=True)
        return existing

    from huggingface_hub import snapshot_download

    print(f"[inlumen:model-prefetch] downloading {model_id}@{revision}", flush=True)
    snapshot = Path(
        snapshot_download(
            repo_id=model_id,
            revision=revision,
            cache_dir=str(model_root / "huggingface"),
            token=os.getenv("HF_TOKEN") or None,
            ignore_patterns=(
                None
                if os.getenv("INLUMEN_MODEL_PREFETCH_ALL_FILES") == "1"
                else SKIPPED_MODEL_FILES
            ),
        )
    ).resolve()
    _register_default_revision(model_root, model_id, revision)
    try:
        relative_snapshot = snapshot.relative_to(model_root).as_posix()
    except ValueError as exc:
        raise RuntimeError("Downloaded model snapshot is outside the model root.") from exc
    files, tree_sha256 = _snapshot_integrity(snapshot)
    manifest = {
        "schema_version": MODEL_MANIFEST_SCHEMA,
        "model_id": model_id,
        "model_revision": revision,
        "spec_sha256": spec_sha256,
        "snapshot_path": relative_snapshot,
        "tree_sha256": tree_sha256,
        "files": files,
    }
    artifact_dir = model_root / "artifacts" / spec_sha256
    artifact_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = artifact_dir / "inlumen-model-manifest.json"
    temporary_manifest = (
        artifact_dir / f"inlumen-model-manifest.json.{os.urandom(8).hex()}.tmp"
    )
    manifest_bytes = (
        json.dumps(manifest, indent=2, sort_keys=True) + "\\n"
    ).encode("utf-8")
    temporary_manifest.write_bytes(manifest_bytes)
    temporary_manifest.replace(manifest_path)
    temporary_verified = artifact_dir / f"VERIFIED.{os.urandom(8).hex()}.tmp"
    temporary_verified.write_text(
        hashlib.sha256(manifest_bytes).hexdigest() + "\\n",
        encoding="utf-8",
    )
    temporary_verified.replace(artifact_dir / "VERIFIED")
    print(
        f"[inlumen:model-prefetch] verified {model_id}@{revision} "
        f"tree_sha256={tree_sha256}",
        flush=True,
    )
    return snapshot


def main() -> None:
    model_root = Path(os.getenv("INLUMEN_MODEL_ROOT") or "/models").resolve()
    model_root.mkdir(parents=True, exist_ok=True)
    requirements_path = Path(os.environ["INLUMEN_MODEL_REQUIREMENTS"])
    requirements = json.loads(requirements_path.read_text(encoding="utf-8"))
    if requirements.get("schema_version") != "inlumen.model-requirements@1":
        raise RuntimeError("Unsupported InLUMEN model requirements schema.")
    specs = _selected_specs(requirements)
    for spec in specs:
        _acquire(model_root, spec["model_id"], spec["model_revision"])
    print(
        f"[inlumen:model-prefetch] ready ({len(specs)} model artifact(s))",
        flush=True,
    )


if __name__ == "__main__":
    main()
'''


def _dagster_workspace_content() -> str:
    return """load_from:
  - grpc_server:
      host: dagster-code
      port: 4000
      location_name: inlumen_dagster_project.definitions
"""


def _dagster_instance_yaml_content() -> str:
    return """telemetry:
  enabled: false

run_storage:
  module: dagster_postgres.run_storage
  class: PostgresRunStorage
  config:
    postgres_db:
      hostname:
        env: DAGSTER_POSTGRES_HOST
      username:
        env: DAGSTER_POSTGRES_USER
      password:
        env: DAGSTER_POSTGRES_PASSWORD
      db_name:
        env: DAGSTER_POSTGRES_DB
      port: 5432

event_log_storage:
  module: dagster_postgres.event_log
  class: PostgresEventLogStorage
  config:
    postgres_db:
      hostname:
        env: DAGSTER_POSTGRES_HOST
      username:
        env: DAGSTER_POSTGRES_USER
      password:
        env: DAGSTER_POSTGRES_PASSWORD
      db_name:
        env: DAGSTER_POSTGRES_DB
      port: 5432

schedule_storage:
  module: dagster_postgres.schedule_storage
  class: PostgresScheduleStorage
  config:
    postgres_db:
      hostname:
        env: DAGSTER_POSTGRES_HOST
      username:
        env: DAGSTER_POSTGRES_USER
      password:
        env: DAGSTER_POSTGRES_PASSWORD
      db_name:
        env: DAGSTER_POSTGRES_DB
      port: 5432
"""


DAGSTER_RUN_JOB = "inlumen_run"


def _dagster_definitions_source() -> str:
    return f"""from pathlib import Path

import dagster as dg

RUN_JOB = "{DAGSTER_RUN_JOB}"


@dg.definitions
def defs():
    loaded = dg.load_from_defs_folder(project_root=Path(__file__).resolve().parents[2])
    # Every node as one job on the multiprocess executor: independent branches
    # run at the same time, a node starts once its upstream assets exist.
    run_job = dg.define_asset_job(
        RUN_JOB,
        selection=dg.AssetSelection.all(),
        executor_def=dg.multiprocess_executor,
    )
    return dg.Definitions.merge(loaded, dg.Definitions(jobs=[run_job]))
"""


def _dagster_run_source() -> str:
    return """\"\"\"Run every pipeline node, independent branches in parallel.

    python -m inlumen_dagster_project.run

INLUMEN_MAX_PARALLEL_STEPS caps how many nodes run at once (default: CPU count).
The multiprocess executor needs a Dagster instance on disk: DAGSTER_HOME when
set (as in this bundle's compose file), otherwise a temporary one for this run.
\"\"\"
import os
import tempfile

import dagster as dg

from inlumen_dagster_project.definitions import RUN_JOB, defs


def run_job_definition():
    definitions = defs() if callable(defs) else defs
    return definitions.resolve_job_def(RUN_JOB)


def main() -> int:
    limit = max(1, int(os.environ.get("INLUMEN_MAX_PARALLEL_STEPS") or os.cpu_count() or 1))
    if not os.environ.get("DAGSTER_HOME"):
        os.environ["DAGSTER_HOME"] = tempfile.mkdtemp(prefix="inlumen-dagster-home-")
    with dg.DagsterInstance.get() as instance:
        result = dg.execute_job(
            dg.reconstructable(run_job_definition),
            instance=instance,
            run_config={"execution": {"config": {"max_concurrent": limit}}},
            raise_on_error=False,
        )
    return 0 if result.success else 1


if __name__ == "__main__":
    raise SystemExit(main())
"""
