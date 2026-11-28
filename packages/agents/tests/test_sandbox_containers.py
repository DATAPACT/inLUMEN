"""The Docker options of the sandbox containers, checked with a fake Docker client.

The last two tests use a real Docker daemon and download one small package from
PyPI. They run in CI (CI=true, as on GitHub Actions, where the daemon runs on
Linux) or when INLUMEN_SANDBOX_DOCKER_TESTS=1, and are skipped otherwise or when
no daemon answers.
"""

import json
import os
from pathlib import Path

import pytest
from docker.errors import ImageNotFound

from inlumen.codegen import sandbox
from inlumen.codegen.sandbox import (
    DockerSandbox,
    SandboxUnavailable,
    run_docker_validation,
    sandbox_user,
    use_sandbox,
    validate_pipeline_program_with_docker,
)
from inlumen.codegen.schemas import ExpectedArtifact


class FakeImage:
    id = "sha256:fake"


class FakeContainer:
    id = "fake-container"

    def __init__(self, calls):
        self.calls = calls

    def put_archive(self, path, data):
        return True

    def start(self):
        pass

    def wait(self, timeout=None):
        return {"StatusCode": 0}

    def logs(self, stdout=True, stderr=True):
        return b""

    def kill(self):
        pass

    def remove(self, force=False):
        pass

    def commit(self, repository, tag):
        self.calls["commit"] = (repository, tag)
        return FakeImage()


class FakeImages:
    def __init__(self, missing):
        self.missing = missing

    def get(self, name):
        if name in self.missing or any(name.startswith(prefix) for prefix in self.missing):
            raise ImageNotFound(name)
        return FakeImage()

    def pull(self, name):
        return FakeImage()


class FakeContainers:
    def __init__(self, calls):
        self.calls = calls

    def run(self, image, **options):
        self.calls["run"] = options
        return FakeContainer(self.calls)

    def create(self, image, **options):
        self.calls["create"] = options
        return FakeContainer(self.calls)


class FakeClient:
    def __init__(self, missing=()):
        self.calls = {}
        self.images = FakeImages(missing)
        self.containers = FakeContainers(self.calls)

    def close(self):
        pass


@pytest.fixture
def fake_docker(monkeypatch):
    client = FakeClient(missing=("inlumen-codegen-validation:deps-",))
    monkeypatch.setattr(sandbox.docker, "from_env", lambda: client)
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    return client


def _non_root(monkeypatch, uid=1008, gid=1008):
    monkeypatch.setattr(sandbox.os, "geteuid", lambda: uid, raising=False)
    monkeypatch.setattr(sandbox.os, "getegid", lambda: gid, raising=False)


def test_sandbox_user_is_the_service_user_when_it_is_not_root(monkeypatch):
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    _non_root(monkeypatch, 1008, 999)
    assert sandbox_user() == (1008, 999)


def test_sandbox_user_is_a_fixed_non_root_user_when_the_service_is_root(monkeypatch):
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    _non_root(monkeypatch, 0, 0)
    assert sandbox_user() == (65532, 65532)


def test_sandbox_user_setting(monkeypatch):
    _non_root(monkeypatch, 0, 0)
    monkeypatch.setenv(sandbox.SANDBOX_USER_ENV, "2000:3000")
    assert sandbox_user() == (2000, 3000)
    _non_root(monkeypatch, 2000, 2000)
    assert sandbox_user() == (2000, 3000)


@pytest.mark.parametrize("value", ["0:0", "root", "1000", "1000:", "-1:5", "1000:abc"])
def test_sandbox_user_setting_rejects_root_and_names(monkeypatch, value):
    _non_root(monkeypatch, 0, 0)
    monkeypatch.setenv(sandbox.SANDBOX_USER_ENV, value)
    with pytest.raises(SandboxUnavailable):
        sandbox_user()


def test_sandbox_user_setting_must_match_a_non_root_service(monkeypatch):
    # The service could not read back or remove files owned by another user.
    _non_root(monkeypatch, 1008, 1008)
    monkeypatch.setenv(sandbox.SANDBOX_USER_ENV, "2000:2000")
    with pytest.raises(SandboxUnavailable, match="1008"):
        sandbox_user()


def _assert_execution_options(options, uid, gid):
    assert options["user"] == f"{uid}:{gid}"
    assert options["read_only"] is True
    assert options["cap_drop"] == ["ALL"]
    assert options["security_opt"] == ["no-new-privileges"]
    assert options["pids_limit"] == 128
    assert options["tmpfs"] == {"/tmp": "rw,noexec,nosuid,size=128m,mode=1777"}
    environment = options["environment"]
    assert environment["HOME"] == "/tmp"
    assert environment["XDG_CACHE_HOME"] == "/tmp/.cache"
    assert environment["XDG_CONFIG_HOME"] == "/tmp/.config"


def test_pipeline_container_runs_as_the_sandbox_user(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch, 1008, 1008)
    with use_sandbox(DockerSandbox(workdir=str(tmp_path))):
        report = validate_pipeline_program_with_docker(
            pipeline_source="print('ok')\n",
            plan={"nodes": []},
            requirements=[],
            input_files=[],
            base_image="python:3.11-slim",
            timeout_seconds=30,
            network_allowed=False,
        )
    assert report.status == "valid", report.errors
    options = fake_docker.calls["run"]
    _assert_execution_options(options, 1008, 1008)
    assert options["network_disabled"] is True
    profile = sandbox.RESOURCE_PROFILES["standard"]
    assert options["mem_limit"] == profile.memory_bytes
    assert options["nano_cpus"] == int(profile.cpu * 1_000_000_000)
    assert options["volumes"][next(k for k in options["volumes"] if k.endswith("outputs"))]["mode"] == "rw"


def test_pipeline_container_keeps_network_when_the_plan_allows_it(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch)
    with use_sandbox(DockerSandbox(workdir=str(tmp_path))):
        validate_pipeline_program_with_docker(
            pipeline_source="print('ok')\n", plan={"nodes": []}, requirements=[],
            input_files=[], base_image="python:3.11-slim", timeout_seconds=30,
            network_allowed=True,
        )
    assert fake_docker.calls["run"]["network_disabled"] is False


def _node_workspace(root: Path):
    workspace = root / "node"
    for name in ("inputs", "outputs"):
        (workspace / name).mkdir(parents=True)
    (workspace / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (workspace / "context.json").write_text("{}\n", encoding="utf-8")
    (workspace / "inputs" / "input_manifest.json").write_text("{}\n", encoding="utf-8")
    return workspace


def _run_node(workspace: Path, **extra):
    return run_docker_validation(
        flow_id="step",
        workspace=workspace,
        inputs_dir=workspace / "inputs",
        outputs_dir=workspace / "outputs",
        input_manifest_path=workspace / "inputs" / "input_manifest.json",
        output_manifest_path=workspace / "runtime" / "outputs.json",
        context_path=workspace / "context.json",
        timeout_seconds=30,
        checks=[],
        **extra,
    )


def test_node_container_runs_as_the_sandbox_user(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch, 1008, 1008)
    _run_node(_node_workspace(tmp_path), expected_outputs=[], parameters={"threshold": 3})
    options = fake_docker.calls["run"]
    _assert_execution_options(options, 1008, 1008)
    # The limits that existed before are kept.
    assert options["network_disabled"] is True
    assert options["mem_limit"] == "512m"
    assert options["nano_cpus"] == 1_000_000_000
    assert options["environment"]["INLUMEN_PARAM_THRESHOLD"] == "3"


def test_install_container_keeps_network_but_has_no_capabilities(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch)
    workspace = _node_workspace(tmp_path)
    (workspace / "requirements.txt").write_text("six==1.16.0\n", encoding="utf-8")
    _run_node(workspace, expected_outputs=[])
    options = fake_docker.calls["create"]
    assert options["command"][:4] == ["python", "-m", "pip", "install"]
    assert options["cap_drop"] == ["ALL"]
    assert options["security_opt"] == ["no-new-privileges"]
    assert options["pids_limit"] == 256
    profile = sandbox.RESOURCE_PROFILES["standard"]
    assert options["mem_limit"] == profile.memory_bytes
    assert options["nano_cpus"] == int(profile.cpu * 1_000_000_000)
    # pip needs the network and writes into the image, which is then committed.
    assert "network_disabled" not in options and "network_mode" not in options
    assert "read_only" not in options
    assert "user" not in options
    assert fake_docker.calls["commit"][0] == "inlumen-codegen-validation"


def test_root_service_hands_the_workspace_to_the_sandbox_user(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch, 0, 0)
    owners = {}
    monkeypatch.setattr(
        sandbox.os, "chown",
        lambda path, uid, gid, follow_symlinks=True: owners.__setitem__(str(path), (uid, gid)),
    )
    workspace = _node_workspace(tmp_path)
    _run_node(workspace, expected_outputs=[])
    assert fake_docker.calls["run"]["user"] == "65532:65532"
    for path in (workspace, workspace / "outputs", workspace / "runtime", workspace / "main.py",
                 workspace / "inputs" / "input_manifest.json"):
        assert owners[str(path)] == (65532, 65532)


def test_non_root_service_does_not_change_owners(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch)
    calls = []
    monkeypatch.setattr(sandbox.os, "chown", lambda *args, **kwargs: calls.append(args))
    _run_node(_node_workspace(tmp_path), expected_outputs=[])
    assert calls == []


def test_invalid_user_setting_makes_the_node_run_invalid(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch, 1008, 1008)
    monkeypatch.setenv(sandbox.SANDBOX_USER_ENV, "0:0")
    report = _run_node(_node_workspace(tmp_path), expected_outputs=[])
    assert report.status == "invalid"
    assert sandbox.SANDBOX_USER_ENV in report.errors[0]
    assert "run" not in fake_docker.calls


# --- Real Docker daemon -------------------------------------------------------

docker_only = pytest.mark.skipif(
    os.getenv("INLUMEN_SANDBOX_DOCKER_TESTS") != "1" and os.getenv("CI") != "true",
    reason="needs a Docker daemon and PyPI access; set INLUMEN_SANDBOX_DOCKER_TESTS=1",
)

PROGRAM = """\
import json, os, pathlib
import six

numbers = pathlib.Path("/inlumen/inputs/numbers.txt").read_text().split()
pathlib.Path(os.path.expanduser("~/probe.txt")).write_text("home is writable")
result = {
    "uid": os.getuid(),
    "gid": os.getgid(),
    "home": os.environ["HOME"],
    "total": sum(int(value) for value in numbers),
    "six": six.__version__,
}
pathlib.Path("/inlumen/outputs/result.json").write_text(json.dumps(result))
"""


@pytest.fixture
def docker_workdir(monkeypatch):
    docker = pytest.importorskip("docker")
    # A folder the Docker daemon can bind-mount (Docker Desktop shares /tmp on macOS).
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="inlumen-sandbox-test-",
                                 dir=os.getenv("INLUMEN_SANDBOX_DOCKER_WORKDIR") or "/tmp"))
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    try:
        client = docker.from_env()
        client.ping()
    except docker.errors.DockerException as exc:
        pytest.skip(f"no Docker daemon: {exc}")
    before = {tag for image in client.images.list("inlumen-codegen-validation") for tag in image.tags}
    yield root
    # Remove only the dependency image this test built.
    for image in client.images.list("inlumen-codegen-validation"):
        for tag in image.tags:
            if tag not in before:
                client.images.remove(tag, force=True)
    client.close()
    import shutil
    shutil.rmtree(root, ignore_errors=True)


@docker_only
def test_real_docker_node_run_as_non_root_reads_input_and_writes_output(docker_workdir):
    workspace = _node_workspace(docker_workdir)
    (workspace / "main.py").write_text(PROGRAM, encoding="utf-8")
    (workspace / "requirements.txt").write_text("six==1.16.0\n", encoding="utf-8")
    (workspace / "inputs" / "numbers.txt").write_text("1 2 3 4\n", encoding="utf-8")
    report = _run_node(
        workspace,
        expected_outputs=[ExpectedArtifact(name="result", filename="result.json", kind="json", format="json")],
    )
    assert report.status == "valid", report.errors
    result = json.loads((workspace / "outputs" / "result.json").read_text(encoding="utf-8"))
    uid, gid = sandbox_user()
    assert result["uid"] == uid != 0
    assert result["gid"] == gid
    assert result["home"] == "/tmp"
    assert result["total"] == 10
    assert result["six"] == "1.16.0"
    # The service can read and remove what the container wrote.
    (workspace / "outputs" / "result.json").unlink()


@docker_only
def test_real_docker_pipeline_run_as_non_root(docker_workdir):
    source = (
        "import os, pathlib, sys\n"
        "if os.getuid() == 0:\n"
        "    sys.exit('ran as root')\n"
        "pathlib.Path(os.path.expanduser('~/probe.txt')).write_text('x')\n"
        "out = pathlib.Path(os.environ['INLUMEN_OUTPUT_DIR']) / 'nodes' / 'step'\n"
        "out.mkdir(parents=True)\n"
        "(out / 'done.txt').write_text('done')\n"
    )
    with use_sandbox(DockerSandbox(workdir=str(docker_workdir))):
        report = validate_pipeline_program_with_docker(
            pipeline_source=source, plan={"nodes": []}, requirements=[],
            input_files=[], base_image="python:3.11-slim", timeout_seconds=120,
            network_allowed=False,
        )
    assert report.status == "valid", report.errors
    # The temporary workspace, with the container's files in it, was removed.
    assert list(docker_workdir.iterdir()) == []
