"""A wrong server setting is a server error (500, fixed message), not a mistake
in the request. The log names the setting and holds no part of the key."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from auth import node_secrets  # noqa: E402
from flask_setup import LOGGER  # noqa: E402
from runtime_config import ServerSettingError  # noqa: E402
from storage import minio_gateway  # noqa: E402


@pytest.fixture(autouse=True)
def log(tmp_path):
    environment = {
        "AUTH_ENABLED": "false", "APP_ENV": "development", "DATABASE_URL": "",
        "INLUMEN_SECRET_ENCRYPTION_KEY": "",
        "INLUMEN_SECRET_DB_PATH": str(tmp_path / "secrets.sqlite3"),
        "INLUMEN_SECRET_KEY_PATH": str(tmp_path / "secrets.key"),
    }
    with patch.dict(os.environ, environment), patch.object(LOGGER, "error") as error, \
            patch.object(minio_gateway, "MINIO_CLIENT", None):
        yield error


def _put_secret(value="v"):
    import inlumen_api

    return inlumen_api.app.test_client().put("/api/nodes/n1/secrets/token", json={"value": value})


def _assert_fixed_500(response, message):
    assert response.status_code == 500
    body = response.get_json()
    assert body["error"] == message
    assert body["code"] == "internal_error"
    assert set(body) == {"error", "code", "request_id"}


@pytest.mark.parametrize("key", ["PRIVATEKEYTEXT", "PRIVATEKEYTEXT\u00e5"])
def test_invalid_encryption_key_is_a_server_error(log, monkeypatch, key):
    monkeypatch.setenv("INLUMEN_SECRET_ENCRYPTION_KEY", key)

    _assert_fixed_500(_put_secret(), "Internal server error")

    logged = log.call_args.args[0]
    assert "INLUMEN_SECRET_ENCRYPTION_KEY" in logged
    assert "PRIVATEKEYTEXT" not in logged
    assert "\u00e5" not in logged and "xe5" not in logged and "u00e5" not in logged


def test_invalid_key_file_is_a_server_error(log, tmp_path):
    (tmp_path / "secrets.key").write_bytes(b"PRIVATEKEYTEXT\n")

    _assert_fixed_500(_put_secret(), "Internal server error")

    assert "secret key file" in log.call_args.args[0]
    assert "PRIVATEKEYTEXT" not in log.call_args.args[0]


def test_valid_key_and_user_validation_are_unchanged(monkeypatch):
    monkeypatch.setenv("INLUMEN_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())

    assert _put_secret().status_code == 200
    rejected = _put_secret(value="")
    assert rejected.status_code == 422
    assert rejected.get_json() == {"error": "secret value is required"}


@pytest.mark.parametrize("endpoint", ["http://internal-minio:9000", "internal-minio:abc"])
def test_invalid_minio_endpoint_is_a_server_error(log, endpoint):
    from generators import routes

    app = Flask(__name__)
    app.register_blueprint(routes.create_generator_blueprint(
        graph_loader=lambda: {"nodes": [], "edges": []}))
    with patch.object(minio_gateway, "get_minio_settings", return_value=(endpoint, "a", "s", False)):
        with pytest.raises(ServerSettingError, match="MinIO endpoint") as raised:
            minio_gateway.get_minio_client()
        assert not isinstance(raised.value, ValueError)
        with patch.object(routes, "extract_pipeline_steps", return_value=[{"flow_id": "n1"}]), \
                patch.object(routes, "generate_runtime_artifacts",
                             return_value=SimpleNamespace(flow_id="n1", files=[], to_dict=lambda **_: {})):
            response = app.test_client().post("/api/nodes/n1/generate", json={})
    _assert_fixed_500(response, "Artifact generation failed")
    assert "MinIO endpoint" in log.call_args.args[0]


def test_cipher_error_hides_its_cause():
    with pytest.raises(ServerSettingError) as raised:
        node_secrets._cipher("PRIVATEKEYTEXT", "SETTING")
    assert raised.value.__suppress_context__
