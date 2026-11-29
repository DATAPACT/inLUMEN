"""Numbered PostgreSQL schema steps and the recorded schema version.

``migrate.py`` applies the steps in order. Each run holds one transaction and
an advisory lock, so two runs at the same time do not apply a step twice. The
table ``schema_version`` holds one row per applied step. See
``docs/migrations/README.md`` for how to add a step.

Within 1.x every step only adds (tables, nullable or defaulted columns,
indexes) and is idempotent. So an older release keeps working on a newer
database: after a rollback, ``migrate.py`` prints a warning and succeeds.

Step 1 is the schema as created by inLUMEN 1.0.0. Its statements are a frozen
copy of the PostgreSQL bootstraps of the stores. They all use ``IF NOT EXISTS``,
so a database that already holds these tables reaches version 1 without any
change to its tables or data. The stores keep their own bootstraps, so the
application still works if ``migrate.py`` did not run.

The runner and codegen services create their own tables (``pipeline_runs``,
``pipeline_runs_deleted``, ``pipeline_generation_jobs``,
``pipeline_generation_jobs_deleted``, ``deployment_executions`` and
``worker_leases``) when they start. These tables are not part of this version.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Sequence

from sqlalchemy import text
from sqlalchemy.exc import OperationalError

LOGGER = logging.getLogger(__name__)


# Fixed key for pg_advisory_xact_lock; other locks in inLUMEN use other keys.
MIGRATION_LOCK_KEY = 1749926101
# Longest wait for any lock (the advisory lock or a table lock of a step).
# On timeout the run fails and changes nothing, and the deployment rolls back.
LOCK_TIMEOUT_SECONDS = 60
LOCK_NOT_AVAILABLE = "55P03"  # PostgreSQL SQLSTATE lock_not_available

SCHEMA_VERSION_DDL = """CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
)"""


class SchemaVersionError(RuntimeError):
    """The steps are inconsistent, or the migration cannot run."""


class MigrationLockTimeout(SchemaVersionError):
    """A lock was not granted within LOCK_TIMEOUT_SECONDS."""


@dataclass(frozen=True)
class Step:
    """One numbered schema step; ``apply`` runs its statements on a connection."""

    version: int
    description: str
    apply: Callable[[object], None]


# Frozen copy of the 1.0.0 bootstraps (PostgreSQL forms). Do not edit: a
# change of the schema is a new step. The order respects the foreign keys.
SCHEMA_1_STATEMENTS: tuple[str, ...] = (
    # backend/workspaces/workspace_store.py
    """CREATE TABLE IF NOT EXISTS app_users (
        id UUID PRIMARY KEY,
        keycloak_issuer TEXT NOT NULL,
        keycloak_subject TEXT NOT NULL,
        display_name TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        UNIQUE (keycloak_issuer, keycloak_subject)
    )""",
    """CREATE TABLE IF NOT EXISTS tenants (
        id UUID PRIMARY KEY,
        name TEXT NOT NULL,
        created_by UUID NOT NULL REFERENCES app_users(id),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS tenant_memberships (
        tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('owner','editor','runner','viewer')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (tenant_id, user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS workspaces (
        id UUID PRIMARY KEY,
        tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        created_by UUID NOT NULL REFERENCES app_users(id),
        revision BIGINT NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS workspace_memberships (
        workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('owner','editor','runner','viewer')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (workspace_id, user_id)
    )""",
    """CREATE INDEX IF NOT EXISTS workspace_memberships_user_idx
        ON workspace_memberships(user_id, workspace_id)""",
    """CREATE TABLE IF NOT EXISTS application_runtime_settings (
        setting_key TEXT PRIMARY KEY,
        setting_value TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""",
    # backend/chat/conversations.py (PostgreSQL form)
    """CREATE TABLE IF NOT EXISTS chat_conversations (
        id TEXT PRIMARY KEY, workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE, revision BIGINT NOT NULL DEFAULT 0,
        reset_revision BIGINT NOT NULL DEFAULT 0, sequence BIGINT NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        UNIQUE(id,workspace_id,user_id))""",
    """CREATE TABLE IF NOT EXISTS chat_active_conversations (
        workspace_id UUID NOT NULL, user_id UUID NOT NULL, conversation_id TEXT NOT NULL,
        PRIMARY KEY(workspace_id,user_id),
        FOREIGN KEY(conversation_id,workspace_id,user_id)
            REFERENCES chat_conversations(id,workspace_id,user_id) ON DELETE CASCADE)""",
    """CREATE TABLE IF NOT EXISTS chat_turns (
        workspace_id UUID NOT NULL, user_id UUID NOT NULL, turn_id TEXT NOT NULL,
        conversation_id TEXT NOT NULL, request_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','completed','failed','cancelled')),
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        response_json TEXT, response_status INTEGER, heartbeat_at TEXT NOT NULL,
        PRIMARY KEY(workspace_id,user_id,turn_id),
        FOREIGN KEY(conversation_id,workspace_id,user_id)
            REFERENCES chat_conversations(id,workspace_id,user_id) ON DELETE CASCADE)""",
    """CREATE INDEX IF NOT EXISTS chat_turns_pending_idx ON chat_turns(workspace_id,status,heartbeat_at)""",
    """CREATE TABLE IF NOT EXISTS chat_messages (
        id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES chat_conversations(id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant')),
        content TEXT NOT NULL, status TEXT NOT NULL,
        proposal_status TEXT, sequence BIGINT NOT NULL, revision BIGINT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(conversation_id,sequence), UNIQUE(conversation_id,turn_id,role))""",
    """CREATE INDEX IF NOT EXISTS chat_messages_revision_idx ON chat_messages(conversation_id,revision)""",
    """CREATE TABLE IF NOT EXISTS chat_cancel_requests (
        workspace_id UUID NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
        user_id UUID NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
        turn_id TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(workspace_id,user_id,turn_id))""",
    # backend/runs/codegen_runs.py
    """CREATE TABLE IF NOT EXISTS codegen_runs (
        workspace_id TEXT NOT NULL,
        run_id TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at TEXT,
        updated_at TEXT,
        record_json TEXT NOT NULL,
        PRIMARY KEY (workspace_id, run_id)
    )""",
    """CREATE INDEX IF NOT EXISTS codegen_runs_updated_idx
        ON codegen_runs(workspace_id, updated_at DESC)""",
    # backend/llm/chatbot_config_store.py
    """CREATE TABLE IF NOT EXISTS chatbot_configurations (
        workspace_id TEXT NOT NULL,
        config_id TEXT NOT NULL,
        config_json TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (workspace_id, config_id)
    )""",
    # backend/chat/chat_state.py
    """CREATE TABLE IF NOT EXISTS chat_sessions (
        workspace_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        state_json TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (workspace_id, session_id)
    )""",
    # backend/auth/node_secrets.py (PostgreSQL form)
    """CREATE TABLE IF NOT EXISTS node_secrets (
        workspace_id TEXT NOT NULL,
        node_id TEXT NOT NULL,
        parameter_name TEXT NOT NULL,
        encrypted_value BYTEA NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (workspace_id, node_id, parameter_name)
    )""",
    # backend/llm/llm_credential_store.py (PostgreSQL form)
    """CREATE TABLE IF NOT EXISTS llm_credentials (
        workspace_id TEXT NOT NULL,
        config_id TEXT NOT NULL,
        encrypted_value BYTEA NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (workspace_id, config_id)
    )""",
    # backend/llm/application_llm_store.py
    """CREATE TABLE IF NOT EXISTS application_llm_settings (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        config_json TEXT NOT NULL,
        encrypted_key BYTEA NOT NULL,
        enabled BOOLEAN NOT NULL DEFAULT FALSE,
        revision INTEGER NOT NULL,
        updated_by TEXT NOT NULL,
        updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    # backend/plugins/store.py (PostgreSQL form)
    """CREATE TABLE IF NOT EXISTS installed_plugins (
        plugin_id TEXT PRIMARY KEY,
        version TEXT NOT NULL,
        manifest_json TEXT NOT NULL,
        source TEXT NOT NULL,
        installed_by TEXT NOT NULL,
        installed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
)


def _apply_schema_1(connection) -> None:
    for statement in SCHEMA_1_STATEMENTS:
        connection.execute(text(statement))


# Append new steps at the end with the next number. Never edit or remove a
# step that a release has shipped.
STEPS: tuple[Step, ...] = (
    Step(1, "Schema as created by inLUMEN 1.0.0", _apply_schema_1),
)


def validate_steps(steps: Sequence[Step]) -> None:
    """Raise SchemaVersionError unless steps are numbered 1, 2, 3, ... in order.

    Each step also needs a non-empty description.
    """
    for position, step in enumerate(steps, start=1):
        if step.version != position:
            raise SchemaVersionError(
                f"Schema step number {step.version} is at position {position}; "
                "steps must be numbered 1, 2, 3, ... in order."
            )
        if not step.description.strip():
            raise SchemaVersionError(f"Schema step {step.version} needs a description.")


def latest_version(steps: Sequence[Step] = STEPS) -> int:
    """Return the highest step number after checking the steps."""
    validate_steps(steps)
    return len(steps)


def pending_steps(steps: Sequence[Step], current_version: int) -> list[Step]:
    """Return the steps after ``current_version``, in order.

    A database newer than ``steps`` has no pending steps (see
    :func:`apply_pending`).
    """
    validate_steps(steps)
    if current_version < 0:
        raise SchemaVersionError(f"Invalid recorded schema version {current_version}.")
    return list(steps[current_version:])


def newer_database_warning(database_version: int, code_version: int) -> str:
    """Return the text printed when the database is newer than this release."""
    return (
        f"WARNING: the database has schema version {database_version}, but this "
        f"inLUMEN release knows only versions up to {code_version}. This happens "
        "after a rollback to an older release. Within 1.x, steps only add tables, "
        "columns and indexes, so this release keeps working; no step was applied."
    )


def current_version(connection) -> int:
    """Return the highest recorded version, or 0 when ``schema_version`` is empty.

    The table must exist; apply_pending creates it first.
    """
    value = connection.execute(text("SELECT COALESCE(MAX(version), 0) FROM schema_version")).scalar_one()
    return int(value)


def recorded_version(connection) -> int:
    """Return the recorded version, or 0 when ``schema_version`` does not exist.

    Unlike :func:`apply_pending`, this does not create the table.
    """
    if connection.execute(text("SELECT to_regclass('schema_version')")).scalar_one() is None:
        return 0
    return current_version(connection)


def pending_versions(
    engine,
    steps: Sequence[Step] = STEPS,
    *,
    lock_timeout_seconds: int = LOCK_TIMEOUT_SECONDS,
) -> list[int]:
    """Return the numbers of the steps that the database does not have yet.

    Reads only: the transaction is read-only and is rolled back. A database
    without ``schema_version`` (before the first migration) has every step
    pending. ``scripts/deploy_vm.sh`` uses this to decide whether to take a
    backup before the migration.
    """
    if engine.dialect.name != "postgresql":
        raise SchemaVersionError("Schema migrations need PostgreSQL (DATABASE_URL).")
    validate_steps(steps)
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(text(f"SET LOCAL lock_timeout = '{int(lock_timeout_seconds)}s'"))
            database_version = recorded_version(connection)
        finally:
            transaction.rollback()
    return [step.version for step in pending_steps(steps, database_version)]


def apply_pending(
    connection,
    steps: Sequence[Step] = STEPS,
    *,
    lock_timeout_seconds: int = LOCK_TIMEOUT_SECONDS,
    warn: Callable[[str], None] | None = None,
) -> list[int]:
    """Apply the missing steps on an open transaction; return their numbers.

    The caller owns the transaction. The advisory lock is released when the
    transaction ends, so a second run waits and then finds nothing to do.
    ``lock_timeout`` is set first, so neither the advisory lock nor a step
    waits without limit behind another transaction.
    """
    validate_steps(steps)
    connection.execute(text(f"SET LOCAL lock_timeout = '{int(lock_timeout_seconds)}s'"))
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY})
    connection.execute(text(SCHEMA_VERSION_DDL))
    database_version, code_version = current_version(connection), len(steps)
    if database_version > code_version:
        (warn or _print_warning)(newer_database_warning(database_version, code_version))
        return []
    applied: list[int] = []
    for step in pending_steps(steps, database_version):
        step.apply(connection)
        connection.execute(
            text("INSERT INTO schema_version (version, description) VALUES (:version, :description)"),
            {"version": step.version, "description": step.description},
        )
        applied.append(step.version)
    return applied


def _print_warning(message: str) -> None:
    LOGGER.warning(message)


def migrate(
    engine,
    steps: Sequence[Step] = STEPS,
    *,
    lock_timeout_seconds: int = LOCK_TIMEOUT_SECONDS,
    warn: Callable[[str], None] | None = None,
) -> list[int]:
    """Bring a PostgreSQL database to the latest version in one transaction.

    Returns the numbers of the applied steps. Raises SchemaVersionError for a
    database that is not PostgreSQL and MigrationLockTimeout when a lock wait
    exceeds ``lock_timeout_seconds``; other database errors propagate.
    """
    if engine.dialect.name != "postgresql":
        raise SchemaVersionError("Schema migrations need PostgreSQL (DATABASE_URL).")
    try:
        with engine.begin() as connection:
            return apply_pending(connection, steps, lock_timeout_seconds=lock_timeout_seconds, warn=warn)
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == LOCK_NOT_AVAILABLE:
            raise MigrationLockTimeout(
                f"The schema migration waited more than {int(lock_timeout_seconds)} s for a "
                "database lock held by another transaction (for example a running "
                "application container) and stopped. Nothing was changed. Run it again "
                "when the other transaction has ended."
            ) from exc
        raise
