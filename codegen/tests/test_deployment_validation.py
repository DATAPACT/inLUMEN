import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.deployment_validation import (
    _isolated_runtime_environment,
    _tail_keeping_step_events,
    _prepare_worker_directories,
    _read_run_output_files,
    repair_deployment_bundle,
    validate_dagster_project,
    validate_deployment_bundle,
)


class IsolatedRuntimeEnvironmentTest(unittest.TestCase):
    def test_vm_budget_is_applied_to_build_prefetch_and_runtime(self):
        from app.deployment_validation import _isolated_dagster_execution
        from inlumen.codegen.resource_policy import GIB, ResourceAdmissionController

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            (root / "bundle-manifest.json").write_text("{}")
            project = root / "dagster"
            project.mkdir()
            (project / "Dockerfile").write_text("FROM python:3.11-slim\n")
            (project / "requirements.txt").write_text("faster-whisper==1.2.1\n")
            (project / "model-requirements.json").write_text("{}")
            (project / "model_prefetch.py").write_text("pass\n")
            client = mock.Mock()
            client.info.return_value = {"NCPU": 8, "MemTotal": 30 * GIB}
            client.images.build.return_value = (mock.Mock(id="built-image"), [])
            container = client.containers.run.return_value
            container.wait.return_value = {"StatusCode": 0}
            container.logs.return_value = b""
            controller = ResourceAdmissionController(max_active_runs=2)
            settings = {"CODEGEN_EXECUTION_CPU_BUDGET": "4", "CODEGEN_EXECUTION_MEMORY_GIB": "8", "CODEGEN_ML_CPU_THREADS": "2"}
            with mock.patch.dict(os.environ, settings), mock.patch("app.deployment_validation.docker.from_env", return_value=client), \
                 mock.patch("app.deployment_validation.RESOURCE_ADMISSION", controller):
                report = _isolated_dagster_execution(project, execution_id="session-limits", timeout_seconds=60, runtime_secrets=None)
            self.assertTrue(report["ok"], report)
            self.assertEqual(client.images.build.call_args.kwargs["container_limits"],
                {"memory": 4 * GIB, "memswap": 4 * GIB, "cpusetcpus": "0,1"})
            self.assertEqual(client.containers.run.call_count, 2)
            for call in client.containers.run.call_args_list:
                self.assertEqual(call.kwargs["nano_cpus"], 2_000_000_000)
                self.assertEqual(call.kwargs["mem_limit"], 4 * GIB)
                self.assertEqual(call.kwargs["memswap_limit"], 4 * GIB)
            self.assertEqual(client.containers.run.call_args.kwargs["environment"]["OMP_NUM_THREADS"], "2")
            self.assertFalse(controller._active)

    def _run_with_tool_network(self, setting, existing):
        from app.deployment_validation import _isolated_dagster_execution
        from inlumen.codegen.resource_policy import GIB, ResourceAdmissionController

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            (root / "bundle-manifest.json").write_text("{}")
            project = root / "dagster"
            project.mkdir()
            (project / "Dockerfile").write_text("FROM python:3.11-slim\n")
            (project / "requirements.txt").write_text("")
            client = mock.Mock()
            client.info.return_value = {"NCPU": 8, "MemTotal": 30 * GIB}
            client.images.build.return_value = (mock.Mock(id="built-image"), [])
            networks = []
            for name in existing:
                network = mock.Mock()
                network.name = name
                networks.append(network)
            client.networks.list.return_value = networks
            container = client.containers.run.return_value
            container.wait.return_value = {"StatusCode": 0}
            container.logs.return_value = b""
            controller = ResourceAdmissionController(max_active_runs=2)
            environment = {"INLUMEN_RUN_TOOL_NETWORK": setting}
            with mock.patch.dict(os.environ, environment), \
                 mock.patch("app.deployment_validation.docker.from_env", return_value=client), \
                 mock.patch("app.deployment_validation.RESOURCE_ADMISSION", controller):
                report = _isolated_dagster_execution(
                    project, execution_id="tool-network", timeout_seconds=60, runtime_secrets=None
                )
            self.assertTrue(report["ok"], report)
            return client.containers.run.call_args.kwargs

    def test_run_joins_the_tool_network_when_it_exists(self):
        kwargs = self._run_with_tool_network("inlumen_tools", ["inlumen_tools"])
        self.assertEqual(kwargs["network"], "inlumen_tools")

    def test_run_keeps_the_default_network_without_a_tool_network(self):
        # Unset, missing, and a network whose name only contains the setting.
        self.assertNotIn("network", self._run_with_tool_network("", ["inlumen_tools"]))
        self.assertNotIn("network", self._run_with_tool_network("inlumen_tools", []))
        self.assertNotIn(
            "network", self._run_with_tool_network("inlumen_tools", ["other_inlumen_tools_2"])
        )

    def test_run_dagster_home_keeps_step_events_on_the_console(self):
        # Dagster's default log capture copies step output with `tail -F` and drops
        # the last lines of short steps, so their STEP_* lines (the runner's node
        # events) were lost. Runs get a dagster.yaml with the no-op log manager.
        from app.deployment_validation import _isolated_dagster_execution
        from inlumen.codegen.resource_policy import GIB, ResourceAdmissionController

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            (root / "bundle-manifest.json").write_text("{}")
            project = root / "dagster"
            project.mkdir()
            (project / "Dockerfile").write_text("FROM python:3.11-slim\n")
            (project / "requirements.txt").write_text("")
            client = mock.Mock()
            client.info.return_value = {"NCPU": 8, "MemTotal": 30 * GIB}
            client.images.build.return_value = (mock.Mock(id="built-image"), [])
            client.networks.list.return_value = []
            container = mock.Mock()
            container.wait.return_value = {"StatusCode": 0}
            container.logs.return_value = b""
            seen = {}

            def run(*args, **kwargs):
                for source, mount in kwargs.get("volumes", {}).items():
                    if mount["bind"] == "/runtime":
                        config = Path(source) / "dagster-home" / "dagster.yaml"
                        seen["config"] = config.read_text() if config.is_file() else None
                seen["home"] = kwargs.get("environment", {}).get("DAGSTER_HOME")
                return container

            client.containers.run.side_effect = run
            controller = ResourceAdmissionController(max_active_runs=2)
            with mock.patch("app.deployment_validation.docker.from_env", return_value=client), \
                 mock.patch("app.deployment_validation.RESOURCE_ADMISSION", controller):
                report = _isolated_dagster_execution(
                    project, execution_id="dagster-home", timeout_seconds=60, runtime_secrets=None
                )
            self.assertTrue(report["ok"], report)
            self.assertEqual("/runtime/dagster-home", seen["home"])
            self.assertIn("class: NoOpComputeLogManager", seen["config"])
            self.assertIn("module: dagster._core.storage.noop_compute_log_manager", seen["config"])

    def test_read_only_runtime_has_writable_cache_locations(self):
        environment = _isolated_runtime_environment(
            {"API_TOKEN": "secret"},
            has_models=True,
        )

        self.assertEqual("secret", environment["API_TOKEN"])
        self.assertEqual("/runtime/home", environment["HOME"])
        self.assertEqual("/runtime/cache", environment["XDG_CACHE_HOME"])
        self.assertEqual("/runtime/tmp", environment["TMPDIR"])
        self.assertEqual("/runtime/huggingface", environment["HF_HOME"])
        self.assertEqual("/runtime/huggingface/hub", environment["HF_HUB_CACHE"])
        self.assertEqual("/models", environment["INLUMEN_MODEL_ROOT"])
        self.assertEqual("0", environment["HF_HUB_OFFLINE"])
        self.assertEqual("0", environment["TRANSFORMERS_OFFLINE"])

    def test_model_free_runtime_does_not_require_model_mount(self):
        environment = _isolated_runtime_environment(None, has_models=False)

        self.assertNotIn("INLUMEN_MODEL_ROOT", environment)
        self.assertEqual("/runtime/huggingface/hub", environment["HF_HUB_CACHE"])
        self.assertEqual("0", environment["HF_HUB_OFFLINE"])
        self.assertEqual("/runtime/cache", environment["XDG_CACHE_HOME"])

    def test_explicit_offline_policy_is_preserved(self):
        environment = _isolated_runtime_environment(
            {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
            has_models=True,
        )
        self.assertEqual("1", environment["HF_HUB_OFFLINE"])
        self.assertEqual("1", environment["TRANSFORMERS_OFFLINE"])

    def test_operator_hub_token_reaches_runtime(self):
        with mock.patch.dict(os.environ, {"HF_TOKEN": "hf_operator"}):
            environment = _isolated_runtime_environment(None, has_models=False)
        self.assertEqual("hf_operator", environment["HF_TOKEN"])

    def test_runtime_has_no_hub_token_without_one(self):
        with mock.patch.dict(os.environ, {"HF_TOKEN": ""}):
            environment = _isolated_runtime_environment(None, has_models=False)
        self.assertNotIn("HF_TOKEN", environment)

    def test_node_secret_named_hf_token_wins_over_operator_token(self):
        with mock.patch.dict(os.environ, {"HF_TOKEN": "hf_operator"}):
            environment = _isolated_runtime_environment(
                {"HF_TOKEN": "hf_node"}, has_models=False
            )
        self.assertEqual("hf_node", environment["HF_TOKEN"])


class SharedModelStoreTest(unittest.TestCase):
    def _run_with_models(self, settings):
        from app.deployment_validation import _isolated_dagster_execution
        from inlumen.codegen.resource_policy import GIB, ResourceAdmissionController

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            (root / "bundle-manifest.json").write_text("{}")
            project = root / "dagster"
            project.mkdir()
            (project / "Dockerfile").write_text("FROM python:3.11-slim\n")
            (project / "requirements.txt").write_text("")
            (project / "model-requirements.json").write_text("{}")
            (project / "model_prefetch.py").write_text("pass\n")
            client = mock.Mock()
            client.info.return_value = {"NCPU": 8, "MemTotal": 30 * GIB}
            client.images.build.return_value = (mock.Mock(id="pipeline-image"), [])
            container = client.containers.run.return_value
            container.wait.return_value = {"StatusCode": 0}
            container.logs.return_value = b""
            controller = ResourceAdmissionController(max_active_runs=2)
            with mock.patch.dict(os.environ, settings), \
                 mock.patch("app.deployment_validation.docker.from_env", return_value=client), \
                 mock.patch("app.deployment_validation.RESOURCE_ADMISSION", controller):
                report = _isolated_dagster_execution(
                    project, execution_id="models", timeout_seconds=60, runtime_secrets=None
                )
            self.assertTrue(report["ok"], report)
            prefetch, run = client.containers.run.call_args_list
            return project, prefetch, run

    def test_prefetch_runs_in_trusted_image_with_shared_store(self):
        project, prefetch, run = self._run_with_models(
            {"INLUMEN_MODEL_STORE_VOLUME": "store", "INLUMEN_MODEL_STORE_SCOPE": ""}
        )
        image = prefetch.args[0]
        self.assertTrue(image.startswith("inlumen-model-prefetch:"), image)
        self.assertNotEqual("pipeline-image", image)
        volumes = prefetch.kwargs["volumes"]
        self.assertEqual({"bind": "/models", "mode": "rw"}, volumes["store"])
        self.assertEqual(
            {"bind": "/prefetch/model_prefetch.py", "mode": "ro"},
            volumes[str((project / "model_prefetch.py").resolve())],
        )
        self.assertEqual({"bind": "/models", "mode": "ro"}, run.kwargs["volumes"]["store"])

    def test_store_can_be_kept_per_workspace(self):
        _, prefetch, run = self._run_with_models(
            {"INLUMEN_MODEL_STORE_VOLUME": "store", "INLUMEN_MODEL_STORE_SCOPE": "workspace"}
        )
        names = [name for name in prefetch.kwargs["volumes"] if name.startswith("store")]
        self.assertEqual(1, len(names))
        self.assertTrue(names[0].startswith("store-ws-"), names)
        self.assertIn(names[0], run.kwargs["volumes"])

    def test_configured_prefetch_image_is_used(self):
        _, prefetch, _ = self._run_with_models(
            {"INLUMEN_MODEL_PREFETCH_IMAGE": "registry.example/prefetch:1"}
        )
        self.assertEqual("registry.example/prefetch:1", prefetch.args[0])


class WorkspaceModelCacheTest(unittest.TestCase):
    def test_cache_is_kept_per_workspace(self):
        from app.deployment_validation import _workspace_model_cache
        from inlumen.codegen.workspace import EXECUTION_WORKSPACE

        with tempfile.TemporaryDirectory() as temp_dir:
            parent = Path(temp_dir)
            token = EXECUTION_WORKSPACE.set("workspace-a")
            try:
                first = _workspace_model_cache(parent / "job-1")
                again = _workspace_model_cache(parent / "job-2")
                EXECUTION_WORKSPACE.set("workspace-b")
                other = _workspace_model_cache(parent / "job-3")
            finally:
                EXECUTION_WORKSPACE.reset(token)
            self.assertEqual(first, again)
            self.assertNotEqual(first, other)
            self.assertTrue((first / "huggingface").is_dir())
            self.assertTrue((first / "cache").is_dir())
            self.assertEqual(0o777, (first / "huggingface").stat().st_mode & 0o777)

    def test_cache_can_be_turned_off(self):
        from app.deployment_validation import _workspace_model_cache

        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.dict(
            os.environ, {"INLUMEN_RUN_MODEL_CACHE": "false"}
        ):
            self.assertIsNone(_workspace_model_cache(Path(temp_dir) / "job"))


class DagsterRuntimeDependencyValidationTest(unittest.TestCase):
    def test_dagster_dev_requires_webserver_dependency(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            (project_root / "src/inlumen_dagster_project/components").mkdir(
                parents=True
            )
            (project_root / "src/inlumen_dagster_project/definitions.py").write_text(
                "",
                encoding="utf-8",
            )
            (
                project_root / "src/inlumen_dagster_project/components/shell_command.py"
            ).write_text("", encoding="utf-8")
            (project_root / "pyproject.toml").write_text(
                '[project]\ndependencies = ["dagster==1.13.12"]\n',
                encoding="utf-8",
            )
            (project_root / "Dockerfile").write_text(
                'CMD ["dagster", "dev", "-m", "inlumen_dagster_project.definitions"]\n',
                encoding="utf-8",
            )

            report = validate_dagster_project(project_root, materialize=False)

        self.assertFalse(report["ok"])
        self.assertIn("dagster-webserver", report["errors"][0])

    def test_definition_load_without_execution_id_is_always_isolated(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project_root = Path(temp_dir)
            (project_root / "src").mkdir()
            (project_root / "pyproject.toml").write_text('[project]\nname="test"\n')
            (project_root / "Dockerfile").write_text('FROM python:3.11-slim\n')
            with mock.patch("app.deployment_validation._isolated_dagster_execution", return_value={"ok": True}) as isolated, mock.patch("app.deployment_validation._run") as host_run:
                report = validate_dagster_project(project_root, materialize=False)
            self.assertTrue(report["ok"])
            self.assertFalse(isolated.call_args.kwargs["materialize"])
            self.assertTrue(isolated.call_args.kwargs["execution_id"])
            host_run.assert_not_called()


class DeploymentInputContractValidationTest(unittest.TestCase):
    def _write_bundle(self, root: Path, *, kind: str = "file") -> None:
        input_dir = root / "inputs"
        node_dir = root / "nodes/node-1-audio-ingestion"
        output_dir = root / "outputs/node-1-audio-ingestion"
        input_dir.mkdir(parents=True)
        node_dir.mkdir(parents=True)
        output_dir.mkdir(parents=True)
        sample_bytes = b"RIFF-sample"
        (input_dir / "sample.wav").write_bytes(sample_bytes)
        (input_dir / "input_manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "inlumen.input-manifest@1",
                    "inputs": [
                        {
                            "filename": "sample.wav",
                            "path": "inputs/sample.wav",
                            "kind": kind,
                            "format": "wav",
                            "size_bytes": len(sample_bytes),
                            "sha256": (
                                "sha256:" + hashlib.sha256(sample_bytes).hexdigest()
                            ),
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        (node_dir / "node-manifest.json").write_text(
            json.dumps(
                {
                    "data_contract": {
                        "inputs": [
                            {
                                "filename": "sample.wav",
                                "kind": "binary",
                                "format": "wav",
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (root / "run-spec.json").write_text(
            json.dumps(
                {
                    "schema_version": "inlumen.run-spec@1",
                    "runtime": {"package_manager": "uv"},
                    "node_order": ["1"],
                    "nodes": [{"id": "1"}],
                    "connections": [],
                }
            ),
            encoding="utf-8",
        )
        (root / "bundle-manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": "inlumen.deployment-bundle@1",
                    "run_spec": "run-spec.json",
                    "targets": {"argo": False, "dagster": False},
                    "nodes": [
                        {
                            "flow_id": "1",
                            "path": "nodes/node-1-audio-ingestion",
                            "output_path": "outputs/node-1-audio-ingestion",
                            "parents": [],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def test_filesystem_bundle_accepts_node_owned_root_input_inventory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            node_inputs = root / "inputs/node-1-audio-ingestion"
            node_inputs.mkdir()
            (root / "inputs/sample.wav").replace(node_inputs / "sample.wav")
            (root / "inputs/input_manifest.json").unlink()

            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertTrue(report["ok"], report["errors"])

    def test_run_outputs_hide_dagster_run_scope_directories(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            staged = root / "outputs/node-1/run-uuid/output/result.txt"
            staged.parent.mkdir(parents=True)
            staged.write_text("done", encoding="utf-8")

            outputs = _read_run_output_files(root)

        self.assertEqual("outputs/node-1/result.txt", outputs[0]["path"])

    def test_run_outputs_are_tagged_with_their_producing_step(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "run-spec.json").write_text(
                json.dumps(
                    {
                        "nodes": [
                            {
                                "id": "1",
                                "label": "Clean",
                                "output_path": "outputs/node-1-clean",
                                "outputs": [{"id": "output"}],
                                "parents": [],
                            },
                            {
                                "id": "2",
                                "label": "Split",
                                "output_path": "outputs/node-2-split",
                                "outputs": [{"id": "train"}, {"id": "test"}],
                                "parents": ["1"],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            for relative in (
                "outputs/node-1-clean/run-uuid/output/clean.csv",
                "outputs/node-2-split/run-uuid/train/data.csv",
                "outputs/node-2-split/run-uuid/test/data.csv",
            ):
                staged = root / relative
                staged.parent.mkdir(parents=True, exist_ok=True)
                staged.write_text("a,b\n1,2\n", encoding="utf-8")

            outputs = {item["path"]: item for item in _read_run_output_files(root)}

        self.assertEqual(
            {
                "outputs/node-1-clean/clean.csv",
                "outputs/node-2-split/train/data.csv",
                "outputs/node-2-split/test/data.csv",
            },
            set(outputs),
        )
        clean = outputs["outputs/node-1-clean/clean.csv"]
        self.assertEqual("1", clean["source_node"])
        self.assertEqual("1", clean["flow_id"])
        self.assertEqual("Clean", clean["node_label"])
        self.assertEqual("output", clean["port"])
        self.assertEqual("intermediate", clean["output_role"])
        train = outputs["outputs/node-2-split/train/data.csv"]
        self.assertEqual("2", train["source_node"])
        self.assertEqual("train", train["port"])
        self.assertEqual("final", train["output_role"])

    def test_validation_rejects_run_spec_node_drift(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            run_spec_path = root / "run-spec.json"
            run_spec = json.loads(run_spec_path.read_text(encoding="utf-8"))
            run_spec["nodes"] = [{"id": "other"}]
            run_spec_path.write_text(json.dumps(run_spec), encoding="utf-8")
            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertTrue(
            any("node ids do not match" in error for error in report["errors"])
        )

    def test_validation_accepts_current_bundle_and_keeps_v1_v2_compatibility(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            v1_report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )
            run_spec_path = root / "run-spec.json"
            run_spec = json.loads(run_spec_path.read_text(encoding="utf-8"))
            run_spec.update({
                "schema_version": "inlumen.run-spec@2",
                "artifact_contract": {
                    "schema_version": "inlumen.artifact-contract@2",
                },
                "run_inputs": {"path": "inputs", "transport": "filesystem"},
                "outputs": {"path": "outputs", "transport": "filesystem"},
                "engines": {"dagster": None, "argo": None},
            })
            run_spec_path.write_text(json.dumps(run_spec), encoding="utf-8")
            v2_report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

            artifact_contract = {
                "schema_version": "inlumen.artifact-contract@3",
                "transport": "filesystem",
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
            run_spec.update({
                "schema_version": "inlumen.run-spec@3",
                "artifact_contract": artifact_contract,
            })
            run_spec_path.write_text(json.dumps(run_spec), encoding="utf-8")
            manifest_path = root / "bundle-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.update({
                "schema_version": "inlumen.deployment-bundle@2",
                "artifact_contract": artifact_contract,
            })
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            v3_report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertTrue(v1_report["ok"], v1_report["errors"])
        self.assertTrue(v2_report["ok"], v2_report["errors"])
        self.assertTrue(v3_report["ok"], v3_report["errors"])

    def test_current_bundle_rejects_legacy_run_spec(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            manifest_path = root / "bundle-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.update({
                "schema_version": "inlumen.deployment-bundle@2",
                "artifact_contract": {
                    "schema_version": "inlumen.artifact-contract@3",
                    "port_namespaced": False,
                },
            })
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertIn(
            "inlumen.deployment-bundle@2 requires inlumen.run-spec@3.",
            report["errors"],
        )

    def test_validation_rejects_unknown_bundle_manifest_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            manifest_path = root / "bundle-manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["schema_version"] = "inlumen.deployment-bundle@99"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertTrue(any(
            "unsupported schema_version inlumen.deployment-bundle@99" in error
            for error in report["errors"]
        ))

    def test_validation_rejects_unknown_run_spec_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root)
            run_spec_path = root / "run-spec.json"
            run_spec = json.loads(run_spec_path.read_text(encoding="utf-8"))
            run_spec["schema_version"] = "inlumen.run-spec@99"
            run_spec_path.write_text(json.dumps(run_spec), encoding="utf-8")
            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertTrue(any(
            "unsupported schema_version inlumen.run-spec@99" in error
            for error in report["errors"]
        ))

    def test_validation_rejects_exported_kind_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root)
            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertTrue(
            any("non-canonical kind 'file'" in error for error in report["errors"])
        )
        self.assertTrue(
            any(
                "does not match root node contract" in error
                for error in report["errors"]
            )
        )

    def test_repair_uses_root_node_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root)
            repair = repair_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )
            manifest = json.loads(
                (root / "inputs/input_manifest.json").read_text(encoding="utf-8")
            )
            validation = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertTrue(repair["changed"])
        self.assertEqual("binary", manifest["inputs"][0]["kind"])
        self.assertEqual("wav", manifest["inputs"][0]["format"])
        self.assertTrue(validation["ok"], validation["errors"])

    def test_validation_rejects_input_checksum_mismatch(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            manifest_path = root / "inputs/input_manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["inputs"][0]["sha256"] = "sha256:" + ("0" * 64)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertTrue(any("checksum mismatch" in error for error in report["errors"]))

    def test_validation_rejects_missing_required_root_input(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._write_bundle(root, kind="binary")
            (root / "inputs/sample.wav").unlink()
            (root / "inputs/input_manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": "inlumen.input-manifest@1",
                        "inputs": [],
                    }
                ),
                encoding="utf-8",
            )

            report = validate_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )

        self.assertFalse(report["ok"])
        self.assertTrue(
            any(
                "Root node contract input sample.wav is missing" in error
                for error in report["errors"]
            )
        )

    def test_repair_classifies_multimodal_files_without_descriptors(self):
        expected = {
            "audio.wav": "audio",
            "document.pdf": "document",
            "image.png": "image",
            "notes.txt": "text",
            "records.json": "json",
            "rows.csv": "table",
            "rows.parquet": "table",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "inputs").mkdir(parents=True)
            (root / "nodes").mkdir()
            (root / "outputs").mkdir()
            (root / "bundle-manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": "inlumen.deployment-bundle@1",
                        "targets": {"argo": False, "dagster": False},
                        "nodes": [],
                    }
                ),
                encoding="utf-8",
            )
            for filename in expected:
                (root / "inputs" / filename).write_bytes(b"sample")

            repair_deployment_bundle(
                root,
                targets={"argo": False, "dagster": False},
            )
            bundle_manifest = json.loads(
                (root / "bundle-manifest.json").read_text(encoding="utf-8")
            )

        self.assertFalse((root / "inputs/input_manifest.json").exists())
        self.assertEqual(len(expected), bundle_manifest["inputs"]["file_count"])
        self.assertEqual("filesystem", bundle_manifest["inputs"]["transport"])


if __name__ == "__main__":
    unittest.main()


class WorkerDirectoryPermissionsTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux" and os.geteuid() == 0,
                         "Requires Linux root to exercise the worker UID")
    def test_nonroot_worker_can_create_run_under_exported_node_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            root.chmod(0o755)
            for mount in ("outputs", "workspaces"):
                node = root / mount / "node-1-audio-upload"
                node.mkdir(parents=True, mode=0o755)
                (node / ".gitkeep").touch()
                script = "from pathlib import Path; import sys; p=Path(sys.argv[1]); p.mkdir(); (p/'result.txt').write_text('done')"
                command = [sys.executable, "-c", script, str(node / "run-id")]
                before = subprocess.run(command, user=65532, group=65532, capture_output=True)
                self.assertNotEqual(before.returncode, 0)
                self.assertIn(b"PermissionError", before.stderr)
                _prepare_worker_directories(root / mount)
                after = subprocess.run(command, user=65532, group=65532, capture_output=True)
                self.assertEqual(after.returncode, 0, after.stderr.decode())
                self.assertEqual((node / "run-id/result.txt").read_text(), "done")

    def test_rejects_links_without_changing_external_permissions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            outside = root / "outside"
            outside.mkdir(mode=0o700)
            outputs = root / "outputs"
            outputs.mkdir()
            (outputs / "node").symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "symbolic link"):
                _prepare_worker_directories(outputs)
            self.assertEqual(outside.stat().st_mode & 0o777, 0o700)

@unittest.skipUnless(os.getenv("RUN_DAGSTER_PERMISSION_INTEGRATION") == "1",
                     "Opt-in Docker Dagster execution test")
class DagsterPermissionIntegrationTest(unittest.TestCase):
    def test_materializes_with_preexisting_output_directories(self):
        from app.deployment_validation import _isolated_dagster_execution
        # This directory must be mounted at the same path in the control plane
        # and Docker host, just like CODEGEN_DEPLOYMENT_VALIDATION_WORKDIR.
        with tempfile.TemporaryDirectory(dir=os.environ["DAGSTER_TEST_SHARED_DIR"]) as temp_dir:
            root = Path(temp_dir)
            (root / "bundle-manifest.json").write_text('{}')
            project = root / "dagster"
            module = project / "src/inlumen_dagster_project"
            module.mkdir(parents=True)
            (module / "__init__.py").touch()
            (module / "definitions.py").write_text('''
from pathlib import Path
import os
import dagster as dg
@dg.asset
def attached_input(context):
    assert os.getuid() == 65532
    # Real writes larger than the /tmp tmpfs reproduce the model-download case.
    for directory in (os.environ['HF_HUB_CACHE'], os.environ['TMPDIR']):
        cache = Path(directory)
        cache.mkdir(parents=True, exist_ok=True)
        target = cache / 'large-download.bin'
        with target.open('wb') as handle:
            for _ in range(300):
                handle.write(b'x' * 1024 * 1024)
        assert target.stat().st_size == 300 * 1024 * 1024
        target.unlink()
    data = Path('/workspace/inputs/attached.txt').read_text()
    for mount in ('outputs', 'workspaces'):
        output = Path('/workspace') / mount / 'node-1-audio-upload' / context.run_id
        output.mkdir()
        (output / 'result.txt').write_text(data)
    return data
defs = dg.Definitions(assets=[attached_input])
''')
            (project / "Dockerfile").write_text('''FROM python:3.11-slim
RUN pip install --no-cache-dir dagster==1.13.12
COPY dagster/src /workspace/dagster/src
ENV PYTHONPATH=/workspace/dagster/src
''')
            (root / "inputs").mkdir()
            (root / "inputs/attached.txt").write_text('isolated attached input')
            for mount in ('outputs', 'workspaces'):
                node = root / mount / 'node-1-audio-upload'
                node.mkdir(parents=True, mode=0o755)
                (node / '.gitkeep').touch()
            report = _isolated_dagster_execution(project, execution_id='permission-regression', timeout_seconds=600, runtime_secrets=None)
            self.assertTrue(report['ok'], report)
            results = list((root / 'outputs').glob('*/*/result.txt'))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].read_text(), 'isolated attached input')


class ParallelExecutionTest(unittest.TestCase):
    def test_parallel_step_limit_follows_cpu_and_keeps_model_steps_serial(self):
        from app.deployment_validation import parallel_step_limit

        self.assertEqual(4, parallel_step_limit(4, has_models=False))
        self.assertEqual(1, parallel_step_limit(0, has_models=False))
        self.assertEqual(1, parallel_step_limit(8, has_models=True))

    def test_materialize_script_prefers_the_parallel_run_job(self):
        from app.deployment_validation import _materialize_script

        script = _materialize_script()
        compile(script, "materialize.py", "exec")
        self.assertLess(
            script.index("inlumen_dagster_project.run"),
            script.index("dg.materialize("),
        )


class LogTailKeepsNodeEventsTest(unittest.TestCase):
    def test_short_logs_are_returned_unchanged(self):
        self.assertEqual(_tail_keeping_step_events("a\nb", 100), "a\nb")

    def test_step_lines_cut_from_the_tail_are_kept(self):
        logs = (
            "dagster - node_1_a - STEP_START - running\n"
            + "noise line\n" * 50
            + "dagster - node_1_a - STEP_SUCCESS - done\n"
            + "more noise\n" * 50
        )
        result = _tail_keeping_step_events(logs, 100)
        self.assertIn("node_1_a - STEP_START", result)
        self.assertIn("node_1_a - STEP_SUCCESS", result)
        self.assertTrue(result.endswith(logs[-100:]))

    def test_logs_without_step_lines_are_only_tailed(self):
        logs = "noise\n" * 100
        self.assertEqual(_tail_keeping_step_events(logs, 50), logs[-50:])
