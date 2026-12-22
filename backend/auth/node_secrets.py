"""Encrypted storage of secret node parameters, scoped to the current workspace.

Values are encrypted with Fernet and stored in the ``node_secrets`` table of
DATABASE_URL (PostgreSQL), or of a local SQLite file when it is not set. The
key comes from INLUMEN_SECRET_ENCRYPTION_KEY or a key file that is created on
first use (mode 0600). inlumen_api sets, lists and clears secrets but never
reads their values back; only ``runtime_secret_environment`` decrypts them,
for analytics_api to pass to a pipeline run as environment variables.
The workspace comes from auth.auth_middleware.current_workspace_id.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, text

from auth.auth_middleware import current_workspace_id
from inlumen.contracts.node_parameters import normalize_secret_param_keys
from inlumen.contracts.plugin_manifest import is_plugin_template
from runtime_config import ServerSettingError


_PARAMETER_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
_ENGINE = None
_ENGINE_URL = ""
_ENGINE_LOCK = threading.Lock()


def _database_location() -> str:
    return (
        os.getenv("DATABASE_URL", "").strip()
        or os.getenv("INLUMEN_SECRET_DB_PATH", "").strip()
        or str(Path(__file__).parents[1] / "state" / "node-secrets.sqlite3")
    )


def _database_url() -> str:
    location = _database_location()
    if "://" in location:
        return location.replace("postgresql://", "postgresql+psycopg://", 1)
    path = Path(location).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+pysqlite:///{path}"


def _key_path() -> Path:
    configured = os.getenv("INLUMEN_SECRET_KEY_PATH", "").strip()
    return (
        Path(configured)
        if configured
        else Path(__file__).parents[1] / "state" / "node-secrets.key"
    )


def _cipher(key: str | bytes, setting: str) -> Fernet:
    try:
        return Fernet(key)
    except ValueError:
        # "from None": the original text can show a character of the key.
        raise ServerSettingError(
            f"{setting} does not hold a valid Fernet key (32 bytes, url-safe base64)."
        ) from None


def _fernet() -> Fernet:
    """Return the cipher; raises ServerSettingError when the key is not valid."""
    configured_key = os.getenv("INLUMEN_SECRET_ENCRYPTION_KEY", "").strip()
    if configured_key:
        return _cipher(configured_key, "INLUMEN_SECRET_ENCRYPTION_KEY")
    path = _key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        key = path.read_bytes().strip()
    except FileNotFoundError:
        key = Fernet.generate_key()
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            key = path.read_bytes().strip()
        else:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(key + b"\n")
    return _cipher(key, "The secret key file")


def _engine():
    global _ENGINE, _ENGINE_URL
    database_url = _database_url()
    with _ENGINE_LOCK:
        if _ENGINE is not None and _ENGINE_URL == database_url:
            return _ENGINE
        if _ENGINE is not None:
            _ENGINE.dispose()
        engine = create_engine(database_url, pool_pre_ping=True)
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
            CREATE TABLE IF NOT EXISTS node_secrets (
                workspace_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                parameter_name TEXT NOT NULL,
                encrypted_value BYTEA NOT NULL,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (workspace_id, node_id, parameter_name)
            )
        """.replace("BYTEA", "BLOB")
                    if engine.dialect.name == "sqlite"
                    else """
            CREATE TABLE IF NOT EXISTS node_secrets (
                workspace_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                parameter_name TEXT NOT NULL,
                encrypted_value BYTEA NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (workspace_id, node_id, parameter_name)
            )
            """
                )
            )
        _ENGINE = engine
        _ENGINE_URL = database_url
        return engine


def normalize_parameter_name(value: Any) -> str:
    """Return the stripped name; raises ValueError unless it is a letter or "_" followed by [A-Za-z0-9_.-]."""
    name = str(value or "").strip()
    if not _PARAMETER_NAME_RE.fullmatch(name):
        raise ValueError("invalid parameter name")
    return name


def runtime_secret_name(node_id: Any, parameter_name: Any) -> str:
    """Return the environment variable name ``INLUMEN_SECRET_<NODE>_<PARAM>`` for a secret.

    Characters other than letters and digits become "_". Raises ValueError
    for an empty node id or an invalid parameter name.
    """
    node_fragment = re.sub(r"[^A-Za-z0-9]+", "_", str(node_id or "")).upper().strip("_")
    parameter_fragment = (
        re.sub(r"[^A-Za-z0-9]+", "_", normalize_parameter_name(parameter_name))
        .upper()
        .strip("_")
    )
    if not node_fragment:
        raise ValueError("node id is required")
    return f"INLUMEN_SECRET_{node_fragment}_{parameter_fragment}"


def set_node_secret(node_id: Any, parameter_name: Any, value: Any) -> None:
    """Encrypt and insert or replace one secret; raises ValueError for empty or invalid input."""
    clean_node_id = str(node_id or "").strip()
    if not clean_node_id:
        raise ValueError("node id is required")
    clean_name = normalize_parameter_name(parameter_name)
    clean_value = str(value or "")
    if not clean_value:
        raise ValueError("secret value is required")
    encrypted = _fernet().encrypt(clean_value.encode("utf-8"))
    engine = _engine()
    with engine.begin() as connection:
        connection.execute(
            text("""
            INSERT INTO node_secrets (
                workspace_id, node_id, parameter_name, encrypted_value, updated_at
            ) VALUES (
                :workspace_id, :node_id, :parameter_name, :encrypted_value, CURRENT_TIMESTAMP
            )
            ON CONFLICT(workspace_id, node_id, parameter_name) DO UPDATE SET
                encrypted_value=excluded.encrypted_value,
                updated_at=CURRENT_TIMESTAMP
        """),
            {
                "workspace_id": current_workspace_id(),
                "node_id": clean_node_id,
                "parameter_name": clean_name,
                "encrypted_value": encrypted,
            },
        )


def delete_node_secret(node_id: Any, parameter_name: Any) -> bool:
    """Delete one secret; returns True when a row was removed."""
    engine = _engine()
    with engine.begin() as connection:
        result = connection.execute(
            text("""
            DELETE FROM node_secrets
            WHERE workspace_id=:workspace_id AND node_id=:node_id
              AND parameter_name=:parameter_name
        """),
            {
                "workspace_id": current_workspace_id(),
                "node_id": str(node_id or "").strip(),
                "parameter_name": normalize_parameter_name(parameter_name),
            },
        )
    return int(result.rowcount or 0) > 0


def clear_node_secrets(node_id: Any | None = None) -> int:
    """Delete the secrets of one node, or of the whole workspace when ``node_id`` is empty.

    Returns the number of rows deleted.
    """
    clean_node_id = str(node_id or "").strip()
    engine = _engine()
    parameters = {"workspace_id": current_workspace_id()}
    node_clause = ""
    if clean_node_id:
        node_clause = " AND node_id=:node_id"
        parameters["node_id"] = clean_node_id
    with engine.begin() as connection:
        count = connection.execute(
            text(
                "SELECT count(*) FROM node_secrets WHERE workspace_id=:workspace_id"
                + node_clause
            ),
            parameters,
        ).scalar_one()
        connection.execute(
            text(
                "DELETE FROM node_secrets WHERE workspace_id=:workspace_id"
                + node_clause
            ),
            parameters,
        )
    return int(count)


def configured_node_secrets(node_id: Any) -> list[str]:
    """Return the sorted names (never the values) of the secrets set for a node."""
    engine = _engine()
    with engine.connect() as connection:
        rows = connection.execute(
            text("""
            SELECT parameter_name FROM node_secrets
            WHERE workspace_id=:workspace_id AND node_id=:node_id
            ORDER BY parameter_name
        """),
            {
                "workspace_id": current_workspace_id(),
                "node_id": str(node_id or "").strip(),
            },
        ).fetchall()
    return [str(row[0]) for row in rows]


def _node_secret_value(node_id: str, parameter_name: str) -> str | None:
    engine = _engine()
    with engine.connect() as connection:
        row = connection.execute(
            text("""
            SELECT encrypted_value FROM node_secrets
            WHERE workspace_id=:workspace_id AND node_id=:node_id
              AND parameter_name=:parameter_name
        """),
            {
                "workspace_id": current_workspace_id(),
                "node_id": node_id,
                "parameter_name": parameter_name,
            },
        ).first()
    if row is None:
        return None
    try:
        return _fernet().decrypt(bytes(row[0])).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"Stored secret {parameter_name!r} for node {node_id!r} could not be decrypted."
        ) from exc


def _graph_secret_parameters(graph: Any):
    """Yield (node_id, data, secret names) for each node of a pipeline graph.

    Reads nodes from ``graph["nodes"]`` and ``graph["step_rows"][*]["step"]``;
    a node's secret parameter names come from ``secret_params`` or
    ``secret_params_json``.
    """
    if not isinstance(graph, dict):
        return
    raw_nodes = list(graph.get("nodes") or [])
    raw_nodes.extend(
        row.get("step")
        for row in (graph.get("step_rows") or [])
        if isinstance(row, dict) and isinstance(row.get("step"), dict)
    )
    for node in raw_nodes:
        if not isinstance(node, dict):
            continue
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        node_id = str(
            data.get("flow_id") or node.get("id") or data.get("id") or ""
        ).strip()
        parameters = data.get("param") if isinstance(data.get("param"), dict) else {}
        if not parameters and isinstance(data.get("param_json"), str):
            try:
                decoded = json.loads(data.get("param_json") or "{}")
                parameters = decoded if isinstance(decoded, dict) else {}
            except (TypeError, ValueError):
                parameters = {}
        # An empty list means "no secrets" (a parameter marked "Not
        # sensitive"); only a missing value lets the names be guessed.
        declared = data.get("secret_params")
        secret_names = normalize_secret_param_keys(
            declared if declared is not None else data.get("secret_params_json"), parameters
        )
        yield node_id, data, secret_names


def runtime_secret_environment(graph: Any) -> dict[str, str]:
    """Return decrypted secrets of all nodes in a pipeline graph, keyed by ``runtime_secret_name``.

    Nodes and secret names are read as in :func:`_graph_secret_parameters`.
    Secrets that were never set are left out (:func:`missing_node_secrets`
    lists them). Raises RuntimeError when a stored value cannot be decrypted
    (for example after a key change).
    """
    environment: dict[str, str] = {}
    for node_id, _data, secret_names in _graph_secret_parameters(graph):
        for name in secret_names:
            value = _node_secret_value(node_id, name)
            if value is not None:
                environment[runtime_secret_name(node_id, name)] = value
    return environment


def missing_node_secrets(graph: Any) -> list[dict[str, Any]]:
    """The declared secret parameters of a graph that have no stored value.

    Returns ``[{"node_id", "label", "names"}]`` in graph order. A step that
    declares a secret parameter needs its value to run; a step imported from
    a bundle is in this state, because a bundle never holds secret values.
    Plugin steps are left out: their adapter checks which of the plugin's
    secrets are required when the step runs. No value is decrypted.
    """
    missing = []
    for node_id, data, secret_names in _graph_secret_parameters(graph):
        if not node_id or not secret_names or is_plugin_template(data.get("template_label")):
            continue
        stored = set(configured_node_secrets(node_id))
        names = [name for name in secret_names if name not in stored]
        if names:
            missing.append({"node_id": node_id, "label": str(data.get("label") or node_id), "names": names})
    return missing
