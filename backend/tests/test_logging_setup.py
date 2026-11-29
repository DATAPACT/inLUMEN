"""The log level and handler come from flask_setup.configure_logging, which every backend app calls.

Each check runs in a fresh interpreter, because pytest installs its own
logging handlers.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
APPS = ["inlumen_api", "analytics_api", "graph.neo4j_api", "storage.minio_api"]


def _run(code: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "AUTH_ENABLED": "false", "APP_ENV": "development"}
    return subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120,
    )


@pytest.mark.parametrize("module", APPS)
def test_each_app_shows_info_lines_in_the_plain_format(module):
    result = _run(
        "import logging, sys\n"
        f"import {module}\n"
        "logging.getLogger('inlumen.check').info('info line 1')\n"
        "logging.getLogger('inlumen.check').debug('debug line 2')\n"
    )
    assert result.returncode == 0, result.stderr
    lines = result.stderr.splitlines()
    assert "info line 1" in lines  # the message alone, as before
    assert "debug line 2" not in result.stderr
    assert "info line 1" not in result.stdout


def test_importing_public_api_alone_configures_nothing():
    result = _run(
        "import logging\n"
        "import public_api\n"
        "print(len(logging.getLogger().handlers), logging.getLogger().level)\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["0", str(30)]  # no handler, WARNING: Python's defaults


def test_configure_logging_is_idempotent():
    result = _run(
        "import logging, flask_setup\n"
        "flask_setup.configure_logging(); flask_setup.configure_logging()\n"
        "root = logging.getLogger()\n"
        "print(len(root.handlers), root.level, root.handlers[0].formatter._fmt)\n"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["1", str(20), "%(message)s"]
