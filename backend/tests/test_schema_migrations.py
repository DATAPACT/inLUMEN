"""Ordering and idempotence of the schema steps, without a database."""
import re

import pytest
from sqlalchemy import create_engine

import migrate as migrate_script
import schema_migrations
from schema_migrations import SchemaVersionError, Step, apply_pending, pending_steps, validate_steps


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalar_one(self):
        return self.value


class FakeConnection:
    """Keeps schema_version rows in memory and records every statement."""

    def __init__(self, versions=()):
        self.versions = list(versions)
        self.statements = []

    def execute(self, statement, parameters=None):
        sql = " ".join(str(statement).split())
        self.statements.append(sql)
        if sql.startswith("SELECT COALESCE(MAX(version), 0) FROM schema_version"):
            return _Result(max(self.versions, default=0))
        if sql.startswith("INSERT INTO schema_version"):
            self.versions.append(parameters["version"])
        return _Result()


def _steps(count, log):
    return tuple(
        Step(number, f"step {number}", lambda connection, number=number: log.append(number))
        for number in range(1, count + 1)
    )


def test_steps_must_be_numbered_in_order_without_gaps():
    noop = lambda connection: None  # noqa: E731
    validate_steps([Step(1, "a", noop), Step(2, "b", noop)])
    for broken in ([Step(2, "a", noop)], [Step(1, "a", noop), Step(3, "b", noop)], [Step(1, "a", noop), Step(1, "b", noop)]):
        with pytest.raises(SchemaVersionError):
            validate_steps(broken)
    with pytest.raises(SchemaVersionError):
        validate_steps([Step(1, " ", noop)])


def test_shipped_steps_are_valid():
    validate_steps(schema_migrations.STEPS)
    assert schema_migrations.STEPS[0].version == 1


def test_pending_steps_follow_the_recorded_version():
    steps = _steps(3, [])
    assert [step.version for step in pending_steps(steps, 0)] == [1, 2, 3]
    assert [step.version for step in pending_steps(steps, 2)] == [3]
    assert pending_steps(steps, 3) == []
    assert pending_steps(steps, 4) == []
    with pytest.raises(SchemaVersionError):
        pending_steps(steps, -1)


def test_apply_pending_locks_first_and_records_each_step_once():
    log = []
    steps = _steps(3, log)
    connection = FakeConnection()
    assert apply_pending(connection, steps) == [1, 2, 3]
    assert log == [1, 2, 3]
    assert connection.versions == [1, 2, 3]
    assert connection.statements[0] == "SET LOCAL lock_timeout = '60s'"
    assert connection.statements[1].startswith("SELECT pg_advisory_xact_lock")
    assert connection.statements[2].startswith("CREATE TABLE IF NOT EXISTS schema_version")

    assert apply_pending(connection, steps) == []
    assert log == [1, 2, 3]
    assert connection.versions == [1, 2, 3]


def test_apply_pending_runs_only_new_steps():
    log = []
    connection = FakeConnection(versions=[1])
    assert apply_pending(connection, _steps(2, log)) == [2]
    assert log == [2]


def test_a_newer_database_is_left_alone_with_a_warning():
    """After a rollback the older release must start, not fail (1.x steps only add)."""
    log, warnings = [], []
    connection = FakeConnection(versions=[1, 2, 3])
    assert apply_pending(connection, _steps(2, log), warn=warnings.append) == []
    assert log == [] and connection.versions == [1, 2, 3]
    assert len(warnings) == 1 and "schema version 3" in warnings[0] and "up to 2" in warnings[0]


def test_the_lock_timeout_can_be_chosen():
    connection = FakeConnection()
    apply_pending(connection, _steps(1, []), lock_timeout_seconds=5)
    assert connection.statements[0] == "SET LOCAL lock_timeout = '5s'"


def test_migrate_script_exits_with_an_error_when_the_migration_cannot_run(monkeypatch, capsys):
    def fail(engine):
        raise schema_migrations.MigrationLockTimeout("waited too long")

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:password@localhost:1/db")
    monkeypatch.setattr(migrate_script, "migrate", fail)
    with pytest.raises(SystemExit) as raised:
        migrate_script.main()
    assert raised.value.code == 1
    assert "waited too long" in capsys.readouterr().err


def test_first_step_changes_nothing_that_exists():
    """Step 1 must leave a deployed database (Beta 6 or 1.0.0) unchanged."""
    for statement in schema_migrations.SCHEMA_1_STATEMENTS:
        assert re.match(r"CREATE (TABLE|INDEX) IF NOT EXISTS ", statement), statement


def test_migrate_needs_postgresql():
    with pytest.raises(SchemaVersionError):
        schema_migrations.migrate(create_engine("sqlite://"))


def test_migrate_script_reports_the_version(monkeypatch, capsys):
    seen = {}

    def fake_migrate(engine):
        seen["dialect"] = engine.dialect.name
        return [1]

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:password@localhost:1/db")
    monkeypatch.setattr(migrate_script, "migrate", fake_migrate)
    migrate_script.main()
    assert seen == {"dialect": "postgresql"}
    assert "version 1" in capsys.readouterr().out
