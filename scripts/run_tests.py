#!/usr/bin/env python3
"""Run the inLUMEN regression suite from one cross-platform entry point."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
# Files left out of coverage numbers: the tests themselves and local
# virtualenvs inside a component folder.
COVERAGE_OMIT = "tests/*,*/tests/*,.venv/*,*/.venv/*"


# Stand-in values for the settings that docker-compose-prod.yml requires.
PRODUCTION_COMPOSE_ENVIRONMENT = {
    "INLUMEN_CODEGEN_SERVICE_API_KEY": "compose-validation-token",
    "INLUMEN_RUNNER_SERVICE_API_KEY": "runner-validation-token",
    "POSTGRES_PASSWORD": "compose-postgres-password",
    "NEO4J_AUTH": "neo4j/compose-password",
    "MINIO_ROOT_USER": "compose-minio",
    "MINIO_ROOT_PASSWORD": "compose-minio-password",
    "KEYCLOAK_JWKS_URL": "https://identity.example/realms/inlumen/certs",
    "KEYCLOAK_ISSUER": "https://identity.example/realms/inlumen",
    "KEYCLOAK_AUDIENCE": "inlumen-frontend",
    "VITE_KEYCLOAK_URL": "https://identity.example",
    "INLUMEN_PUBLIC_URL": "https://inlumen.example",
    "INLUMEN_SECRET_ENCRYPTION_KEY": "test-only-compose-value",
}

# Checks that CODEGEN_SANDBOX_USER reaches the codegen service: empty when it
# is unset (the service then picks the user) and passed unchanged when it is
# set. Run with the docker executable and the Compose file arguments.
COMPOSE_SANDBOX_USER_CHECK = """
import json, os, subprocess, sys, tempfile
docker, *files = sys.argv[1:]
with tempfile.NamedTemporaryFile("w", suffix=".env") as empty_env_file:
    for value, expected in ((None, ""), ("1008:1008", "1008:1008")):
        environment = os.environ.copy()
        environment.pop("CODEGEN_SANDBOX_USER", None)
        if value is not None:
            environment["CODEGEN_SANDBOX_USER"] = value
        rendered = subprocess.run(
            (docker, "compose", "--env-file", empty_env_file.name, *files,
             "config", "--format", "json", "codegen"),
            check=True, capture_output=True, text=True, env=environment,
        ).stdout
        found = json.loads(rendered)["services"]["codegen"]["environment"].get(
            "CODEGEN_SANDBOX_USER"
        )
        if found != expected:
            sys.exit(f"CODEGEN_SANDBOX_USER={value!r} gave {found!r}, expected {expected!r}")
print("CODEGEN_SANDBOX_USER reaches the codegen service")
"""


@dataclass(frozen=True)
class Check:
    name: str
    command: tuple[str, ...]
    cwd: Path
    environment: dict[str, str] | None = None
    # True for pytest checks, which can measure line coverage with pytest-cov.
    coverage: bool = False


def executable(name: str) -> str:
    candidate = f"{name}.cmd" if os.name == "nt" else name
    return shutil.which(candidate) or candidate


def project_python(project: Path) -> str:
    """Prefer a component's managed virtualenv when it is available locally."""
    relative = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
    candidate = project / ".venv" / relative
    return str(candidate) if candidate.is_file() else sys.executable


def checks_for(component: str) -> list[Check]:
    if component == "backend":
        return [
            Check(
                "backend unit and API tests",
                (
                    project_python(ROOT / "backend"),
                    "-m",
                    "pytest",
                    "tests",
                    "-q",
                ),
                ROOT / "backend",
                coverage=True,
            )
        ]
    if component == "frontend":
        npm = executable("npm")
        return [
            Check("frontend unit tests", (npm, "run", "test:run"), ROOT / "frontend"),
            Check("frontend lint", (npm, "run", "lint"), ROOT / "frontend"),
            Check("frontend type check", (npm, "run", "typecheck"), ROOT / "frontend"),
            Check("frontend production build", (npm, "run", "build"), ROOT / "frontend"),
        ]
    if component == "agents":
        agents_root = ROOT / "packages" / "agents"
        return [
            Check(
                "agents library tests",
                (project_python(agents_root), "-m", "pytest", "tests", "-q"),
                agents_root,
                coverage=True,
            )
        ]
    if component == "codegen":
        codegen_root = ROOT / "codegen"
        return [
            Check(
                "code generation service tests",
                (project_python(codegen_root), "-m", "pytest", "tests"),
                codegen_root,
                coverage=True,
            )
        ]
    if component == "runner":
        runner_root = ROOT / "runner"
        return [
            Check(
                "pipeline runner service tests",
                (project_python(runner_root), "-m", "pytest", "tests"),
                runner_root,
                coverage=True,
            )
        ]
    if component == "scripts":
        # Linux runs every scenario; without flock and timeout (macOS) some
        # are skipped. The test prints which.
        return [
            Check(
                "deploy and backup script tests",
                (executable("bash"), "scripts/tests/test_deploy_vm.sh"),
                ROOT,
            )
        ]
    if component == "compose":
        docker = executable("docker")
        return [
            Check(
                "development Compose configuration",
                (docker, "compose", "config", "--quiet"),
                ROOT,
            ),
            Check(
                "production Compose configuration",
                (
                    docker,
                    "compose",
                    "-f",
                    "docker-compose-prod.yml",
                    "config",
                    "--quiet",
                ),
                ROOT,
                environment=PRODUCTION_COMPOSE_ENVIRONMENT,
            ),
            Check(
                "development Compose sandbox user",
                (sys.executable, "-c", COMPOSE_SANDBOX_USER_CHECK, docker),
                ROOT,
            ),
            Check(
                "production Compose sandbox user",
                (
                    sys.executable,
                    "-c",
                    COMPOSE_SANDBOX_USER_CHECK,
                    docker,
                    "-f",
                    "docker-compose-prod.yml",
                ),
                ROOT,
                environment=PRODUCTION_COMPOSE_ENVIRONMENT,
            ),
        ]
    raise ValueError(f"Unknown test component: {component}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--component",
        action="append",
        choices=("agents", "backend", "codegen", "runner", "frontend", "compose", "scripts"),
        help="Run only this component. Repeat the option to select more than one.",
    )
    parser.add_argument(
        "--sequential",
        action="store_true",
        help="Run one check at a time and show its output as it is produced.",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help=(
            "Measure line coverage of the pytest checks and print a summary table. "
            "Needs pytest-cov in the component's environment. No threshold is applied."
        ),
    )
    return parser.parse_args()


def with_coverage(check: Check, data_dir: Path) -> Check:
    """Return the check with pytest-cov enabled and its data in its own file."""
    if not check.coverage:
        return check
    data_file = data_dir / (".coverage-" + check.name.replace(" ", "-"))
    return replace(
        check,
        command=(*check.command, "--cov=.", "--cov-report="),
        environment={**(check.environment or {}), "COVERAGE_FILE": str(data_file)},
    )


def coverage_report(check: Check) -> str:
    """Return the coverage summary of a finished check as a Markdown table."""
    environment = check.environment or {}
    data_file = environment.get("COVERAGE_FILE", "")
    if not data_file or not Path(data_file).is_file():
        return f"No coverage data was written for {check.name}.\n"
    result = subprocess.run(
        (
            check.command[0],
            "-m",
            "coverage",
            "report",
            f"--data-file={data_file}",
            f"--omit={COVERAGE_OMIT}",
            "--format=markdown",
            # Some tests run files they generate and delete again; their
            # source is gone when the report is made.
            "--ignore-errors",
            "--skip-covered",
            "--sort=cover",
        ),
        cwd=check.cwd,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    return result.stdout


def publish_coverage(checks: list[Check]) -> None:
    """Print each coverage table and add it to the GitHub job summary if there is one."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    for check in checks:
        if not check.coverage:
            continue
        table = coverage_report(check)
        total = next(
            (
                line.rsplit("|", 2)[-2].strip(" *")
                for line in table.splitlines()
                if line.startswith("| **TOTAL**")
            ),
            "unknown",
        )
        block = (
            f"\n### Coverage of {check.name}: {total}\n\n"
            f"<details><summary>Files below full coverage</summary>\n\n{table}\n</details>\n"
        )
        print(block, flush=True)
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write(block)


def run_check(check: Check, *, capture: bool) -> tuple[bool, str, float]:
    """Run one check; returns whether it passed, its captured output and its seconds."""
    started = time.monotonic()
    environment = os.environ.copy()
    environment.update(check.environment or {})
    try:
        result = subprocess.run(
            check.command,
            cwd=check.cwd,
            check=False,
            env=environment,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.STDOUT if capture else None,
            text=True,
            errors="replace",
        )
    except FileNotFoundError as error:
        return False, f"Unable to start {check.command[0]}: {error}\n", time.monotonic() - started
    return result.returncode == 0, result.stdout or "", time.monotonic() - started


def main() -> int:
    args = parse_args()
    components = args.component or [
        "agents",
        "backend",
        "codegen",
        "runner",
        "frontend",
        "compose",
        "scripts",
    ]
    checks = [check for component in components for check in checks_for(component)]
    failures: list[str] = []
    coverage_dir: tempfile.TemporaryDirectory[str] | None = None
    if args.coverage:
        coverage_dir = tempfile.TemporaryDirectory(prefix="inlumen-coverage-")
        checks = [with_coverage(check, Path(coverage_dir.name)) for check in checks]

    if args.sequential or len(checks) == 1:
        for check in checks:
            print(f"\n=== {check.name} ===", flush=True)
            passed, output, _seconds = run_check(check, capture=False)
            print(output, end="", file=sys.stderr)
            if not passed:
                failures.append(check.name)
    else:
        # The checks are independent, so they run side by side; each one's
        # output is printed as a block when it finishes.
        with ThreadPoolExecutor(max_workers=min(len(checks), os.cpu_count() or 2)) as pool:
            running = {pool.submit(run_check, check, capture=True): check for check in checks}
            for future in as_completed(running):
                check = running[future]
                passed, output, seconds = future.result()
                status = "passed" if passed else "FAILED"
                print(f"\n=== {check.name}: {status} in {seconds:.0f}s ===\n{output}", end="", flush=True)
                if not passed:
                    failures.append(check.name)

    if coverage_dir is not None:
        publish_coverage(checks)
        coverage_dir.cleanup()

    if failures:
        print("\nFailed checks:", file=sys.stderr)
        for failure in failures:
            print(f"- {failure}", file=sys.stderr)
        return 1

    print("\nAll selected checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
