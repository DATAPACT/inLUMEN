"""The Docker options of the sandbox containers, checked with a fake Docker client.

The last four tests use a real Docker daemon, pull python:3.11-slim and
download one small package from PyPI; see the comment above them for when they
run.
"""

import json
import os
import time
from pathlib import Path

import pytest
from docker.errors import APIError, DockerException, ImageNotFound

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
    # Group 0 of a non-root service is not passed on.
    _non_root(monkeypatch, 1008, 0)
    assert sandbox_user() == (1008, 1008)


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


@pytest.mark.parametrize("value", ["0:0", "0:1000", "1000:0", "root", "1000", "1000:", "-1:5", "1000:abc"])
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
    # The same values as the deployment execution container
    # (codegen/app/deployment_validation.py).
    assert options["pids_limit"] == 256
    assert options["tmpfs"] == {"/tmp": "rw,noexec,nosuid,size=256m,mode=1777"}
    environment = options["environment"]
    assert environment["HOME"] == "/runtime/home"
    assert environment["XDG_CACHE_HOME"] == "/runtime/cache"
    assert environment["TMPDIR"] == "/runtime/tmp"
    assert environment["HF_HOME"] == "/runtime/huggingface"
    assert environment["HF_HUB_CACHE"] == "/runtime/huggingface/hub"
    runtime = [(host, mount) for host, mount in options["volumes"].items() if mount["bind"] == "/runtime"]
    assert len(runtime) == 1 and runtime[0][1]["mode"] == "rw"
    for name in ("home", "cache", "tmp", "huggingface"):
        assert (Path(runtime[0][0]) / name).is_dir() or not Path(runtime[0][0]).exists()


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
    # Relative paths land in the writable work folder.
    assert options["working_dir"] == "/inlumen/runtime"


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
    assert "run" not in fake_docker.calls and "create" not in fake_docker.calls


def test_invalid_user_setting_makes_the_pipeline_run_invalid(tmp_path, monkeypatch, fake_docker):
    _non_root(monkeypatch, 1008, 1008)
    monkeypatch.setenv(sandbox.SANDBOX_USER_ENV, "1000:abc")
    with use_sandbox(DockerSandbox(workdir=str(tmp_path))):
        report = validate_pipeline_program_with_docker(
            pipeline_source="print('ok')\n", plan={"nodes": []}, requirements=[],
            input_files=[], base_image="python:3.11-slim", timeout_seconds=30,
            network_allowed=False,
        )
    assert report.status == "invalid"
    assert report.errors[0].startswith("Sandbox configuration error:")
    assert sandbox.SANDBOX_USER_ENV in report.errors[0]
    assert "run" not in fake_docker.calls and "create" not in fake_docker.calls


# --- Pull of a missing base image (issue #294) --------------------------------

RATE_LIMIT_EVENTS = [
    {"status": "Pulling from library/python"},
    {"error": "toomanyrequests", "errorDetail": {"message": "toomanyrequests: rate limit"}},
]


class ScriptedPullApi:
    """Low-level API whose pulls return the given event lists, one per pull."""

    def __init__(self, images, outcomes):
        self.images = images
        self.outcomes = list(outcomes)
        self.pulls = []

    def pull(self, repository, tag=None, stream=False, decode=False):
        assert stream and decode
        self.pulls.append((repository, tag))
        events = self.outcomes.pop(0)
        if not any("error" in event for event in events):
            self.images.missing = ()
        return iter(events)


class PullClient(FakeClient):
    def __init__(self, outcomes, missing=("python:3.11-slim",)):
        super().__init__(missing=missing)
        self.api = ScriptedPullApi(self.images, outcomes)
        self.images.pull = self._high_level_pull

    def _high_level_pull(self, name):
        raise AssertionError("images.pull hides pull errors and must not be used")


def test_present_base_image_is_not_pulled():
    client = PullClient(outcomes=[], missing=())
    assert isinstance(sandbox._ensure_base_image(client, "python:3.11-slim"), FakeImage)
    assert client.api.pulls == []


def test_missing_base_image_is_pulled_once():
    client = PullClient(outcomes=[[{"status": "Downloaded newer image"}]])
    assert isinstance(sandbox._ensure_base_image(client, "python:3.11-slim"), FakeImage)
    assert client.api.pulls == [("python", "3.11-slim")]


def test_failed_pull_is_tried_again():
    client = PullClient(outcomes=[RATE_LIMIT_EVENTS, [{"status": "Downloaded newer image"}]])
    assert isinstance(sandbox._ensure_base_image(client, "python:3.11-slim"), FakeImage)
    assert len(client.api.pulls) == 2


def test_failed_pull_names_the_image_and_the_registry_error():
    client = PullClient(outcomes=[RATE_LIMIT_EVENTS, RATE_LIMIT_EVENTS])
    with pytest.raises(sandbox.SandboxImagePullError) as raised:
        sandbox._ensure_base_image(client, "python:3.11-slim")
    message = str(raised.value)
    assert "python:3.11-slim" in message
    assert "attempt 1: toomanyrequests: rate limit" in message
    assert "attempt 2: toomanyrequests: rate limit" in message
    assert "No such image" not in message


def test_api_error_of_the_pull_is_reported():
    client = PullClient(outcomes=[], missing=("registry.example:5000/python",))

    def refuse(repository, tag=None, stream=False, decode=False):
        raise APIError("500 Server Error: registry unreachable")

    client.api.pull = refuse
    with pytest.raises(sandbox.SandboxImagePullError, match="registry unreachable"):
        sandbox._ensure_base_image(client, "registry.example:5000/python")


def test_pull_without_error_but_without_image_is_reported():
    client = PullClient(outcomes=[[{"status": "done"}], [{"status": "done"}]])
    client.api.pull = lambda repository, tag=None, stream=False, decode=False: iter([{"status": "done"}])
    with pytest.raises(sandbox.SandboxImagePullError, match="image is not there"):
        sandbox._ensure_base_image(client, "python:3.11-slim")


def test_pipeline_report_states_the_failed_pull(tmp_path, monkeypatch):
    _non_root(monkeypatch)
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    client = PullClient(outcomes=[RATE_LIMIT_EVENTS, RATE_LIMIT_EVENTS])
    monkeypatch.setattr(sandbox.docker, "from_env", lambda: client)
    with use_sandbox(DockerSandbox(workdir=str(tmp_path))):
        report = validate_pipeline_program_with_docker(
            pipeline_source="print('ok')\n", plan={"nodes": []}, requirements=[],
            input_files=[], base_image="python:3.11-slim", timeout_seconds=30,
            network_allowed=False,
        )
    assert report.status == "invalid"
    assert "Could not pull the sandbox base image python:3.11-slim" in report.errors[0]
    assert "toomanyrequests: rate limit" in report.errors[0]
    assert "run" not in client.calls


def test_node_report_states_the_failed_pull_before_installing(tmp_path, monkeypatch):
    _non_root(monkeypatch)
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    client = PullClient(
        outcomes=[RATE_LIMIT_EVENTS, RATE_LIMIT_EVENTS],
        missing=("python:3.11-slim", "inlumen-codegen-validation:deps-"),
    )
    monkeypatch.setattr(sandbox.docker, "from_env", lambda: client)
    workspace = _node_workspace(tmp_path)
    (workspace / "requirements.txt").write_text("six==1.16.0\n", encoding="utf-8")
    report = _run_node(workspace, expected_outputs=[])
    assert report.status == "invalid"
    assert "Could not pull the sandbox base image python:3.11-slim" in report.errors[0]
    assert "create" not in client.calls


def test_dependency_check_states_the_failed_pull(monkeypatch):
    monkeypatch.setenv(sandbox.DOCKER_VALIDATION_ENV, "true")
    client = PullClient(outcomes=[RATE_LIMIT_EVENTS, RATE_LIMIT_EVENTS])
    client.ping = lambda: True
    monkeypatch.setattr(sandbox.docker, "from_env", lambda: client)
    report = sandbox.validate_pipeline_dependencies_with_docker(
        requirements=["six==1.16.0"], base_image="python:3.11-slim"
    )
    assert report.status == "invalid"
    assert "Could not pull the sandbox base image python:3.11-slim" in report.errors[0]
    assert "toomanyrequests: rate limit" in report.errors[0]


# --- Real Docker daemon -------------------------------------------------------
#
# These tests run in CI (CI=true, as on GitHub Actions, where the daemon runs on
# Linux and the tests run as a non-root user) and when
# INLUMEN_SANDBOX_DOCKER_TESTS=1. In CI a missing daemon is a failure, not a
# skip. Elsewhere they are skipped.

IN_CI = os.getenv("CI") == "true"
docker_only = pytest.mark.skipif(
    os.getenv("INLUMEN_SANDBOX_DOCKER_TESTS") != "1" and not IN_CI,
    reason="needs a Docker daemon and PyPI access; set INLUMEN_SANDBOX_DOCKER_TESTS=1",
)

PROGRAM = """\
import json, os, pathlib
import six

numbers = pathlib.Path("/inlumen/inputs/numbers.txt").read_text().split()
pathlib.Path(os.path.expanduser("~/probe.txt")).write_text("home is writable")
pathlib.Path("relative.txt").write_text("written with a relative path")
result = {
    "uid": os.getuid(),
    "gid": os.getgid(),
    "home": os.environ["HOME"],
    "cwd": os.getcwd(),
    "total": sum(int(value) for value in numbers),
    "six": six.__version__,
}
pathlib.Path("/inlumen/outputs/result.json").write_text(json.dumps(result))
"""

# A 150 MB temporary file and 150 threads at once must work in a step run,
# because they work in a deployment run (256 processes, disk-backed TMPDIR).
RESOURCE_PROGRAM = """\
import json, pathlib, tempfile, threading

with tempfile.TemporaryFile() as handle:
    chunk = b"x" * (1024 * 1024)
    for _ in range(150):
        handle.write(chunk)
    handle.flush()
    size = handle.tell()
    location = tempfile.gettempdir()

barrier = threading.Barrier(151)
threads = [threading.Thread(target=barrier.wait) for _ in range(150)]
for thread in threads:
    thread.start()
barrier.wait()
for thread in threads:
    thread.join()
pathlib.Path("/inlumen/outputs/result.json").write_text(
    json.dumps({"size": size, "tmpdir": location, "threads": len(threads)}))
"""


# The base image of every real-Docker test below. It is not on the CI runner,
# so the first test that needs it would pull it through the sandbox code.
# docker-py's ``images.pull`` reads the pull progress stream and ignores any
# error in it, then looks the image up, so a failed pull (a registry or
# network error) would reach the test as "404 ... No such image". The sandbox
# code now reads the stream itself (``_ensure_base_image``, issue #294). The
# fixture ``docker_base_image`` still pulls the image once per session, with
# pauses between attempts, and turns a registry problem into a clear failure
# or skip instead of a failed test result.
BASE_IMAGE = "python:3.11-slim"
BASE_IMAGE_PULL_ATTEMPTS = 3


def _pull_errors(api, image):
    """Pull ``image`` with the low-level API; return the errors in the pull stream."""
    repository, _, tag = image.rpartition(":")
    errors = []
    try:
        for event in api.pull(repository, tag=tag, stream=True, decode=True):
            if "error" in event:
                detail = event.get("errorDetail") or {}
                errors.append(str(detail.get("message") or event["error"]))
    except APIError as exc:
        errors.append(str(exc))
    return errors


def ensure_image(client, image, attempts=BASE_IMAGE_PULL_ATTEMPTS, pause_seconds=5):
    """Make sure ``image`` is present; return the pull problems if it is not."""
    problems = []
    for attempt in range(1, attempts + 1):
        try:
            client.images.get(image)
            return []
        except ImageNotFound:
            pass
        errors = _pull_errors(client.api, image) or ["the pull reported no error"]
        problems.extend(f"attempt {attempt}: {error}" for error in errors)
        if attempt < attempts:
            time.sleep(pause_seconds * attempt)
    try:
        client.images.get(image)
        return []
    except ImageNotFound:
        return problems


@pytest.fixture(scope="session")
def docker_base_image():
    docker = pytest.importorskip("docker")
    try:
        client = docker.from_env()
        client.ping()
    except DockerException as exc:
        if IN_CI:
            pytest.fail(f"CI must run the real-Docker sandbox tests, but no daemon answers: {exc}")
        pytest.skip(f"no Docker daemon: {exc}")
    try:
        problems = ensure_image(client, BASE_IMAGE)
    finally:
        client.close()
    if problems:
        message = (
            f"Could not pull the base image {BASE_IMAGE} for the real-Docker sandbox "
            f"tests. This is a registry or network problem, not a test result: "
            + "; ".join(problems)
        )
        if IN_CI:
            pytest.fail(message)
        pytest.skip(message)
    return BASE_IMAGE


class FakePullApi:
    def __init__(self, events):
        self.events = events
        self.pulls = []

    def pull(self, repository, tag=None, stream=False, decode=False):
        assert stream and decode
        self.pulls.append(f"{repository}:{tag}")
        return iter(self.events)


class FakePullClient:
    def __init__(self, events, present_after_pull):
        self.api = FakePullApi(events)
        self.images = self
        self.present_after_pull = present_after_pull

    def get(self, name):
        if self.present_after_pull and self.api.pulls:
            return FakeImage()
        raise ImageNotFound(f"No such image: {name}")


def test_ensure_image_reports_the_error_in_the_pull_stream():
    events = [
        {"status": "Pulling from library/python"},
        {"error": "toomanyrequests", "errorDetail": {"message": "toomanyrequests: rate limit"}},
    ]
    client = FakePullClient(events, present_after_pull=False)
    problems = ensure_image(client, "python:3.11-slim", attempts=2, pause_seconds=0)
    assert client.api.pulls == ["python:3.11-slim", "python:3.11-slim"]
    assert problems == [
        "attempt 1: toomanyrequests: rate limit",
        "attempt 2: toomanyrequests: rate limit",
    ]


def test_ensure_image_pulls_a_missing_image_once():
    client = FakePullClient([{"status": "Downloaded newer image"}], present_after_pull=True)
    assert ensure_image(client, "python:3.11-slim", pause_seconds=0) == []
    assert client.api.pulls == ["python:3.11-slim"]


@pytest.fixture
def docker_client():
    docker = pytest.importorskip("docker")
    try:
        client = docker.from_env()
        client.ping()
    except docker.errors.DockerException as exc:
        if IN_CI:
            pytest.fail(f"CI must run the real-Docker sandbox tests, but no daemon answers: {exc}")
        pytest.skip(f"no Docker daemon: {exc}")
    yield client
    client.close()


@pytest.fixture
def docker_workdir(monkeypatch, docker_client, docker_base_image):
    import shutil
    import tempfile

    # A folder the Docker daemon can bind-mount (Docker Desktop shares /tmp on macOS).
    root = Path(tempfile.mkdtemp(prefix="inlumen-sandbox-test-",
                                 dir=os.getenv("INLUMEN_SANDBOX_DOCKER_WORKDIR") or "/tmp"))
    monkeypatch.delenv(sandbox.SANDBOX_USER_ENV, raising=False)
    before = {tag for image in docker_client.images.list("inlumen-codegen-validation") for tag in image.tags}
    yield root
    # Remove only the dependency image this test built.
    for image in docker_client.images.list("inlumen-codegen-validation"):
        for tag in image.tags:
            if tag not in before:
                docker_client.images.remove(tag, force=True)
    shutil.rmtree(root, ignore_errors=True)


def _json_output(name="result"):
    return [ExpectedArtifact(name=name, filename=f"{name}.json", kind="json", format="json")]


@docker_only
def test_real_docker_node_run_as_non_root_reads_input_and_writes_output(docker_workdir):
    workspace = _node_workspace(docker_workdir)
    (workspace / "main.py").write_text(PROGRAM, encoding="utf-8")
    (workspace / "requirements.txt").write_text("six==1.16.0\n", encoding="utf-8")
    (workspace / "inputs" / "numbers.txt").write_text("1 2 3 4\n", encoding="utf-8")
    report = _run_node(workspace, expected_outputs=_json_output())
    assert report.status == "valid", report.errors
    result = json.loads((workspace / "outputs" / "result.json").read_text(encoding="utf-8"))
    uid, gid = sandbox_user()
    assert result["uid"] == uid != 0
    assert result["gid"] == gid
    assert result["home"] == "/runtime/home"
    assert result["cwd"] == "/inlumen/runtime"
    assert result["total"] == 10
    assert result["six"] == "1.16.0"
    # The relative path landed in the step's work folder.
    assert (workspace / "runtime" / "relative.txt").is_file()
    # The service can read and remove what the container wrote.
    (workspace / "outputs" / "result.json").unlink()
    (workspace / "runtime" / "relative.txt").unlink()


@docker_only
def test_real_docker_node_run_allows_a_large_temporary_file_and_many_threads(docker_workdir):
    workspace = _node_workspace(docker_workdir)
    (workspace / "main.py").write_text(RESOURCE_PROGRAM, encoding="utf-8")
    report = _run_node(workspace, expected_outputs=_json_output())
    assert report.status == "valid", report.errors
    result = json.loads((workspace / "outputs" / "result.json").read_text(encoding="utf-8"))
    assert result == {"size": 150 * 1024 * 1024, "tmpdir": "/runtime/tmp", "threads": 150}


@docker_only
def test_real_docker_pipeline_run_as_non_root(docker_workdir):
    source = (
        "import os, pathlib, sys, tempfile\n"
        "if os.getuid() == 0:\n"
        "    sys.exit('ran as root')\n"
        "if tempfile.gettempdir() != '/runtime/tmp':\n"
        "    sys.exit('TMPDIR is ' + tempfile.gettempdir())\n"
        "pathlib.Path(os.path.expanduser('~/probe.txt')).write_text('x')\n"
        "out = pathlib.Path(os.environ['INLUMEN_OUTPUT_DIR']) / 'nodes' / 'step'\n"
        "out.mkdir(parents=True)\n"
        "(out / 'done.txt').write_text('done')\n"
    )
    with use_sandbox(DockerSandbox(workdir=str(docker_workdir))):
        report = validate_pipeline_program_with_docker(
            pipeline_source=source, plan={"nodes": []}, requirements=[],
            input_files=[], base_image=BASE_IMAGE, timeout_seconds=120,
            network_allowed=False,
        )
    assert report.status == "valid", report.errors
    # The temporary workspace, with the container's files in it, was removed.
    assert list(docker_workdir.iterdir()) == []


@docker_only
def test_real_docker_tests_pass_with_the_service_running_as_root(docker_client, docker_workdir):
    """Run the tests above inside a root container that holds the Docker socket.

    This is the production setup: the codegen image has no USER, so the service
    is root, hands each workspace to 65532:65532 and runs the containers as that
    user. The workspace folder is bind-mounted at the same path, as in
    production, so that the daemon finds it.
    """
    if os.getenv("INLUMEN_SANDBOX_INNER_RUN") == "1":
        pytest.skip("already inside the root container")
    package = Path(__file__).resolve().parents[1]
    volumes = {
        "/var/run/docker.sock": {"bind": "/var/run/docker.sock", "mode": "rw"},
        str(docker_workdir): {"bind": str(docker_workdir), "mode": "rw"},
    }
    for name in ("src", "tests", "pyproject.toml", "README.md", "LICENSE"):
        volumes[str(package / name)] = {"bind": f"/src/agents/{name}", "mode": "ro"}
    script = (
        "set -e; mkdir /tmp/agents; "
        "cp -r /src/agents/src /src/agents/tests /src/agents/pyproject.toml "
        "/src/agents/README.md /src/agents/LICENSE /tmp/agents/; "
        "pip install -q --disable-pip-version-check --root-user-action=ignore "
        "'/tmp/agents[codegen]' pytest; cd /tmp/agents; id -u; "
        "python -m pytest -q -p no:cacheprovider tests/test_sandbox_containers.py -k real_docker"
    )
    container = docker_client.containers.run(
        BASE_IMAGE,
        command=["sh", "-c", script],
        user="0:0",
        detach=True,
        volumes=volumes,
        environment={
            "INLUMEN_SANDBOX_DOCKER_TESTS": "1",
            "INLUMEN_SANDBOX_INNER_RUN": "1",
            "INLUMEN_SANDBOX_DOCKER_WORKDIR": str(docker_workdir),
        },
    )
    try:
        result = container.wait(timeout=900)
        logs = container.logs().decode("utf-8", errors="replace")
    finally:
        container.remove(force=True)
    assert result["StatusCode"] == 0, logs[-4000:]
    lines = logs.splitlines()
    assert "0" in lines, logs[-4000:]
    assert any(line.startswith("3 passed") and "failed" not in line for line in lines), logs[-4000:]
