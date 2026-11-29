"""Durable store of pipeline run records for the runner.

Each run is one JSON document in ``pipeline_runs``, keyed by workspace and run
id; manager.PipelineRunManager is its only user. Large payloads are kept by
artifacts.PipelineArtifactStore. Writes go through ``leases.durable_write`` so
that deletion markers and saves of other runner replicas do not interleave.

Each row has a ``revision`` counter. ``get`` puts it on the record as
``_revision``, and ``save`` writes only when the stored revision is still the
one the record was read with; otherwise it raises ``RunRecordConflict``, so a
save based on an old copy cannot overwrite a newer one.
"""
from __future__ import annotations

import json
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import StaticPool

from .leases import durable_write

LOCAL_WORKSPACE_ID = "local-workspace"
REVISION_KEY = "_revision"
# Longest wait for the table lock when the revision column is added on
# PostgreSQL (see PipelineRunStore._add_revision_column).
REVISION_MIGRATION_LOCK_TIMEOUT = "5s"


class RunRecordConflict(RuntimeError):
    """A save was based on an older revision of the run record than the stored one.

    Another writer (for example a second runner replica) saved the run after
    this copy was read. Read the run again, apply the change, and save again.
    """


def _database_url(value: str) -> str:
    raw = str(value or "").strip()
    if raw == ":memory:":
        return "sqlite+pysqlite:///:memory:"
    if "://" in raw:
        return raw.replace("postgresql://", "postgresql+psycopg://", 1)
    path = Path(raw).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+pysqlite:///{path}"


class PipelineRunStore:
    """PostgreSQL-backed run storage with SQLite retained for unit tests.

    SQLite is also used by a single local process when ``DATABASE_URL`` is not
    set. ``pipeline_runs_deleted`` holds deletion markers: ``save`` ignores
    runs listed there, so a worker that is still running cannot bring a run
    back after ``clear`` deleted it.
    """

    def __init__(self, database_path: str):
        """Connect and create the tables and indexes when they are missing.

        ``database_path`` is a database URL (``postgresql://`` uses the
        psycopg driver), a SQLite file path, or ``:memory:`` for one in-memory
        SQLite database shared by all threads.
        """
        self.database_path = database_path
        self._lock = threading.RLock()
        url = _database_url(database_path)
        options = (
            {"poolclass": StaticPool, "connect_args": {"check_same_thread": False}}
            if database_path == ":memory:"
            else {"pool_pre_ping": True}
        )
        self._engine = create_engine(url, **options)
        with self._engine.begin() as connection:
            if connection.dialect.name == "postgresql":
                # Replicas that start together set up the tables one at a
                # time; CREATE TABLE IF NOT EXISTS and ALTER TABLE can fail
                # when two run at once.
                connection.execute(text("SELECT pg_advisory_xact_lock(1749926003)"))
            connection.execute(text('CREATE TABLE IF NOT EXISTS pipeline_runs_deleted (workspace_id TEXT NOT NULL, run_id TEXT NOT NULL, PRIMARY KEY(workspace_id,run_id))'))
            connection.execute(
                text("""
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    workspace_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    idempotency_key TEXT,
                    snapshot_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    record_json TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (workspace_id, run_id),
                    UNIQUE (workspace_id, idempotency_key)
                )
            """)
            )
            self._add_revision_column(connection)
            connection.execute(
                text("""
                CREATE INDEX IF NOT EXISTS pipeline_runs_updated_idx
                ON pipeline_runs(workspace_id, updated_at DESC)
            """)
            )
            connection.execute(
                text("""
                CREATE INDEX IF NOT EXISTS pipeline_runs_status_idx
                ON pipeline_runs(workspace_id, status)
            """)
            )

    @staticmethod
    def _workspace(record: dict[str, Any] | None = None) -> str:
        return str((record or {}).get("workspace_id") or LOCAL_WORKSPACE_ID)

    @staticmethod
    def _add_revision_column(connection: Any) -> None:
        """Add ``revision`` to a ``pipeline_runs`` table made before it existed.

        Rows that were there before get revision 0, the same value that a
        record without ``_revision`` counts as in ``save``. The ALTER runs
        only when the column is missing: PostgreSQL takes an exclusive lock
        on the table for any ALTER TABLE, even with IF NOT EXISTS, so running
        it at every start would wait for, and then hold up, all other users
        of the table. On PostgreSQL the ALTER waits at most
        ``REVISION_MIGRATION_LOCK_TIMEOUT`` for that lock; after that the
        start fails with a clear error instead of stalling the table.
        """
        postgresql = connection.dialect.name == "postgresql"
        if postgresql:
            present = connection.execute(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_schema = current_schema() "
                    "AND table_name = 'pipeline_runs' AND column_name = 'revision'"
                )
            ).first() is not None
        else:
            present = "revision" in {
                column["name"]
                for column in inspect(connection).get_columns("pipeline_runs")
            }
        if present:
            return
        if not postgresql:
            connection.execute(
                text(
                    "ALTER TABLE pipeline_runs ADD COLUMN "
                    "revision INTEGER NOT NULL DEFAULT 0"
                )
            )
            return
        connection.execute(
            text(f"SET LOCAL lock_timeout = '{REVISION_MIGRATION_LOCK_TIMEOUT}'")
        )
        try:
            connection.execute(
                text(
                    "ALTER TABLE pipeline_runs ADD COLUMN IF NOT EXISTS "
                    "revision INTEGER NOT NULL DEFAULT 0"
                )
            )
        except OperationalError as exc:
            raise RuntimeError(
                "Could not add the revision column to pipeline_runs: the table "
                f"stayed locked by another session for {REVISION_MIGRATION_LOCK_TIMEOUT}. "
                "End the long transaction on pipeline_runs and start the runner again."
            ) from exc
        connection.execute(text("SET LOCAL lock_timeout = DEFAULT"))

    def save(self, record: dict[str, Any]) -> None:
        """Insert or update a run record; does nothing for a run that ``clear`` deleted.

        An existing run is updated only when its stored revision equals the
        record's ``_revision`` (a record without it counts as revision 0).
        On success the new revision is set on the given dict, so the same
        dict can be saved again. When another writer saved the run after this
        copy was read, nothing is written and ``RunRecordConflict`` is raised.
        ``workspace_id`` is filled in on the given dict when it is missing.
        """
        workspace_id = self._workspace(record)
        record["workspace_id"] = workspace_id
        expected = int(record.get(REVISION_KEY) or 0)
        stored = {key: value for key, value in record.items() if key != REVISION_KEY}
        encoded = json.dumps(stored, ensure_ascii=False, separators=(",", ":"))
        values = {
            "workspace_id": workspace_id,
            "run_id": record["run_id"],
            "idempotency_key": record.get("_idempotency_key"),
            "snapshot_sha256": record["snapshot"]["graph_sha256"],
            "status": record["status"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "record_json": encoded,
        }
        with self._lock, durable_write(self._engine) as connection:
            if connection.execute(text('SELECT 1 FROM pipeline_runs_deleted WHERE workspace_id=:workspace AND run_id=:run'),
                                  {'workspace': workspace_id, 'run': record['run_id']}).first():
                return
            current = connection.execute(
                text(
                    "SELECT revision FROM pipeline_runs "
                    "WHERE workspace_id = :workspace_id AND run_id = :run_id"
                ),
                {"workspace_id": workspace_id, "run_id": record["run_id"]},
            ).first()
            if current is None:
                connection.execute(
                    text("""
                    INSERT INTO pipeline_runs (
                        workspace_id, run_id, idempotency_key, snapshot_sha256,
                        status, created_at, updated_at, record_json, revision
                    ) VALUES (
                        :workspace_id, :run_id, :idempotency_key, :snapshot_sha256,
                        :status, :created_at, :updated_at, :record_json, 1
                    )
                """),
                    values,
                )
                record[REVISION_KEY] = 1
                return
            # durable_write lets one writer at a time in, so the revision read
            # above cannot change before this update; the condition on
            # revision keeps the check in the statement itself as well.
            updated = connection.execute(
                text("""
                UPDATE pipeline_runs SET
                    idempotency_key = :idempotency_key,
                    snapshot_sha256 = :snapshot_sha256,
                    status = :status,
                    created_at = :created_at,
                    updated_at = :updated_at,
                    record_json = :record_json,
                    revision = revision + 1
                WHERE workspace_id = :workspace_id AND run_id = :run_id
                    AND revision = :expected
            """),
                {**values, "expected": expected},
            )
            if updated.rowcount != 1:
                raise RunRecordConflict(
                    f"Run {record['run_id']} was saved by another writer "
                    f"(stored revision {int(current[0])}, this copy has {expected})."
                )
            record[REVISION_KEY] = expected + 1

    def get(
        self, run_id: str, workspace_id: str | None = None
    ) -> dict[str, Any] | None:
        """Return a run record, or None.

        Without ``workspace_id`` a run of any workspace matches; the runner's
        own background tasks look up runs this way. The record is a new copy
        each time, with the stored revision as ``_revision``; changes reach
        the database only through ``save``.
        """
        where = "run_id = :run_id"
        parameters: dict[str, Any] = {"run_id": run_id}
        if workspace_id is not None:
            where += " AND workspace_id = :workspace_id"
            parameters["workspace_id"] = workspace_id
        with self._lock, self._engine.connect() as connection:
            row = connection.execute(
                text(f"SELECT record_json, revision FROM pipeline_runs WHERE {where}"), parameters
            ).first()
        return self._decode(row)

    def get_by_idempotency_key(
        self, key: str, workspace_id: str = LOCAL_WORKSPACE_ID
    ) -> dict[str, Any] | None:
        with self._lock, self._engine.connect() as connection:
            row = connection.execute(
                text("""
                SELECT record_json, revision FROM pipeline_runs
                WHERE workspace_id = :workspace_id AND idempotency_key = :key
            """),
                {"workspace_id": workspace_id, "key": key},
            ).first()
        return self._decode(row)

    def count_statuses(
        self, statuses: set[str], workspace_id: str | None = None
    ) -> int:
        """Count runs with one of the given statuses, in one workspace or, with None, in all."""
        if not statuses:
            return 0
        ordered = sorted(statuses)
        parameters: dict[str, Any] = {
            f"status_{index}": value for index, value in enumerate(ordered)
        }
        placeholders = ",".join(f":status_{index}" for index in range(len(ordered)))
        workspace_clause = ""
        if workspace_id is not None:
            workspace_clause = "workspace_id = :workspace_id AND "
            parameters["workspace_id"] = workspace_id
        with self._lock, self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT count(*) FROM pipeline_runs WHERE "
                    f"{workspace_clause}status IN ({placeholders})"
                ),
                parameters,
            ).first()
        return int(row[0] if row is not None else 0)

    def list(
        self,
        *,
        limit: int | None = 20,
        workspace_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return run records, most recently updated first.

        ``limit`` is clamped to 1..100; None returns all records.
        """
        parameters: dict[str, Any] = {}
        where = ""
        if workspace_id is not None:
            where = "WHERE workspace_id = :workspace_id"
            parameters["workspace_id"] = workspace_id
        limit_clause = ""
        if limit is not None:
            limit_clause = "LIMIT :limit"
            parameters["limit"] = min(max(int(limit), 1), 100)
        with self._lock, self._engine.connect() as connection:
            rows = connection.execute(
                text(f"""
                SELECT record_json, revision FROM pipeline_runs
                {where}
                ORDER BY updated_at DESC, created_at DESC
                {limit_clause}
            """),
                parameters,
            ).fetchall()
        return [record for row in rows if (record := self._decode(row)) is not None]

    def clear(self, workspace_id: str | None = None, *, protect_inflight: bool = True) -> int:
        """Delete the runs of one workspace, or of all, and return how many were deleted.

        With ``protect_inflight`` a deletion marker is written for each deleted
        run, so later saves of that run are ignored.
        """
        parameters: dict[str, Any] = {}
        where = ""
        if workspace_id is not None:
            where = "WHERE workspace_id = :workspace_id"
            parameters["workspace_id"] = workspace_id
        with self._lock, durable_write(self._engine) as connection:
            row = connection.execute(
                text(f"SELECT count(*) FROM pipeline_runs {where}"), parameters
            ).first()
            if protect_inflight:
                connection.execute(text(f"INSERT INTO pipeline_runs_deleted (workspace_id, run_id) SELECT workspace_id,run_id FROM pipeline_runs {where or 'WHERE 1=1'} ON CONFLICT DO NOTHING"), parameters)
            connection.execute(text(f"DELETE FROM pipeline_runs {where}"), parameters)
        return int(row[0] if row is not None else 0)

    @staticmethod
    def _decode(row: Any | None) -> dict[str, Any] | None:
        if row is None:
            return None
        payload = json.loads(str(row[0]))
        if not isinstance(payload, dict):
            return None
        record = deepcopy(payload)
        record[REVISION_KEY] = int(row[1] or 0)
        return record
