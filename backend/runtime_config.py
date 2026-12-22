"""Settings read from environment variables, with ``.ini`` files as fallback.

An environment variable that is set and not empty wins over the matching
option in ``neo4j_config.ini`` or ``minio_config.ini`` (next to this module).
Also holds the CORS policy of the gateway. Used by flask_setup, inlumen_api,
auth.auth_middleware, graph.neo4j_api and the storage modules.
"""
from __future__ import annotations

import configparser
import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


class ServerSettingError(RuntimeError):
    """A setting of the server is missing or wrong.

    Not a ValueError on purpose: routes answer a ValueError with a 4xx and
    its text, as a mistake in the request. This one becomes a 500 with a fixed
    message. The text goes to the log: name the setting, never its value.
    """


def load_config(filename: str) -> configparser.ConfigParser:
    """Read ``filename`` next to this module; a missing file gives an empty parser."""
    config = configparser.ConfigParser(allow_no_value=True)
    config.read(BASE_DIR / filename)
    return config


def env_or_config(
    env_name: str,
    config: configparser.ConfigParser,
    section: str,
    option: str,
    default: str,
) -> str:
    """Return the stripped env value if not empty, else the config option, else ``default``."""
    env_value = os.getenv(env_name, "").strip()
    if env_value:
        return env_value
    if config.has_section(section):
        return config.get(section, option, fallback=default).strip()
    return default


def env_bool_or_config(
    env_name: str,
    config: configparser.ConfigParser,
    section: str,
    option: str,
    default: bool,
) -> bool:
    """Like env_or_config for a boolean; only the env value "true" (any case) is True."""
    env_value = os.getenv(env_name, "").strip().lower()
    if env_value:
        return env_value == "true"
    if config.has_section(section):
        return config.getboolean(section, option, fallback=default)
    return default


def configured_cors_origins() -> set[str]:
    """The browser origins that may call the API, from CORS_ALLOWED_ORIGINS.

    When the variable is unset or empty, local mode (AUTH_ENABLED=false)
    allows every origin, as the development stack expects. With
    authentication enabled it allows no cross-origin request; the gateway
    also refuses to start in that case (see validate_cors_configuration).
    """
    origins = {
        item.strip()
        for item in os.getenv("CORS_ALLOWED_ORIGINS", "").split(",")
        if item.strip()
    }
    if origins:
        return origins
    auth_enabled = os.getenv("AUTH_ENABLED", "false").strip().lower() == "true"
    return set() if auth_enabled else {"*"}


def validate_cors_configuration() -> None:
    """Refuse to start with authentication but no list of allowed origins."""
    auth_enabled = os.getenv("AUTH_ENABLED", "false").strip().lower() == "true"
    if auth_enabled and not os.getenv("CORS_ALLOWED_ORIGINS", "").strip():
        raise RuntimeError(
            "CORS_ALLOWED_ORIGINS must be set when AUTH_ENABLED=true: "
            "give the browser origins of the frontend, separated by commas "
            "(for example CORS_ALLOWED_ORIGINS=https://inlumen.example.com)."
        )


def add_cors_headers(response, request_origin: str | None = None):
    """Add the CORS headers to ``response`` and return it.

    Allow-Origin is ``*`` when every origin is allowed, the request origin when
    it is in the list, and absent otherwise. The other headers are always set.
    """
    configured_origins = configured_cors_origins()
    if "*" in configured_origins:
        response.headers["Access-Control-Allow-Origin"] = "*"
    elif request_origin and request_origin in configured_origins:
        response.headers["Access-Control-Allow-Origin"] = request_origin
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = (
        "Content-Type, Authorization, X-InLumen-Workspace-Id, If-Match, X-Request-ID"
    )
    response.headers["Access-Control-Expose-Headers"] = "ETag, X-InLumen-Graph-Revision, X-Request-ID, Retry-After"
    response.headers.add("Vary", "Origin")
    return response


def get_service_port(env_name: str, default: int) -> int:
    """Return the port from ``env_name``, or ``default`` when it is not an integer."""
    raw_value = os.getenv(env_name, str(default)).strip()
    try:
        return int(raw_value)
    except ValueError:
        return default


def _parse_neo4j_auth() -> tuple[str, str]:
    raw_auth = os.getenv("NEO4J_AUTH", "").strip()
    if "/" not in raw_auth:
        return "", ""
    username, password = raw_auth.split("/", 1)
    return username.strip(), password.strip()


def get_neo4j_settings() -> tuple[str, str, str]:
    """Return (uri, username, password) for Neo4j.

    Credentials come from NEO4J_USERNAME/NEO4J_PASSWORD, then NEO4J_AUTH
    ("user/password"), then ``neo4j_config.ini``, then neo4j/password.
    """
    config = load_config("neo4j_config.ini")
    auth_username, auth_password = _parse_neo4j_auth()
    config_username = (
        config.get("neo4j", "username", fallback="neo4j").strip()
        if config.has_section("neo4j")
        else "neo4j"
    )
    config_password = (
        config.get("neo4j", "password", fallback="password").strip()
        if config.has_section("neo4j")
        else "password"
    )
    uri = env_or_config(
        "NEO4J_URI",
        config,
        "neo4j",
        "uri",
        "bolt://datapact-neo4j-db:7687",
    )
    username = os.getenv("NEO4J_USERNAME", "").strip() or auth_username or config_username
    password = os.getenv("NEO4J_PASSWORD", "").strip() or auth_password or config_password
    return uri, username, password


def get_minio_settings() -> tuple[str, str, str, bool]:
    """Return (endpoint, access key, secret key, secure) for MinIO.

    Keys come from MINIO_ACCESS_KEY/MINIO_SECRET_KEY, then MINIO_ROOT_USER/
    MINIO_ROOT_PASSWORD, then ``minio_config.ini``, then minio-datapact.
    """
    config = load_config("minio_config.ini")
    config_access_key = (
        config.get("minio", "access_key", fallback="minio-datapact").strip()
        if config.has_section("minio")
        else "minio-datapact"
    )
    config_secret_key = (
        config.get("minio", "secret_key", fallback="minio-datapact").strip()
        if config.has_section("minio")
        else "minio-datapact"
    )
    endpoint = env_or_config(
        "MINIO_ENDPOINT",
        config,
        "minio",
        "endpoint",
        "datapact-minio-db:9000",
    )
    access_key = (
        os.getenv("MINIO_ACCESS_KEY", "").strip()
        or os.getenv("MINIO_ROOT_USER", "").strip()
        or config_access_key
    )
    secret_key = (
        os.getenv("MINIO_SECRET_KEY", "").strip()
        or os.getenv("MINIO_ROOT_PASSWORD", "").strip()
        or config_secret_key
    )
    secure = env_bool_or_config("MINIO_SECURE", config, "minio", "secure", False)
    return endpoint, access_key, secret_key, secure
