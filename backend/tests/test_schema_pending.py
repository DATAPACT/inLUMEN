"""``migrate.py --pending``: report pending schema steps without a change.

These tests need no database. test_schema_pending_integration.py runs the
same check against PostgreSQL.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

import migrate as migrate_script
import schema_migrations
from schema_migrations import SchemaVersionError, Step, recorded_version


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalar_one(self):
        return self.value


class FakeConnection:
    """Answers the two queries of recorded_version and records every statement."""

    def __init__(self, table_exists, versions=()):
        self.table_exists = table_exists
        self.versions = list(versions)
        self.statements = []

    def execute(self, statement, parameters=None):
        sql = " ".join(str(statement).split())
        self.statements.append(sql)
        if sql.startswith("SELECT to_regclass('schema_version')"):
            return _Result("schema_version" if self.table_exists else None)
        if sql.startswith("SELECT COALESCE(MAX(version), 0) FROM schema_version"):
            return _Result(max(self.versions, default=0))
        raise AssertionError(f"unexpected statement: {sql}")


def test_recorded_version_without_the_table_is_zero_and_creates_nothing():
    connection = FakeConnection(table_exists=False)
    assert recorded_version(connection) == 0
    assert connection.statements == ["SELECT to_regclass('schema_version')"]


def test_recorded_version_reads_the_table_when_it_exists():
    assert recorded_version(FakeConnection(table_exists=True, versions=[1, 2])) == 2
    assert recorded_version(FakeConnection(table_exists=True)) == 0


def test_pending_versions_needs_postgresql():
    with pytest.raises(SchemaVersionError):
        schema_migrations.pending_versions(create_engine("sqlite://"))


def test_pending_versions_validates_the_steps_first():
    noop = lambda connection: None  # noqa: E731
    engine = create_engine("postgresql+psycopg://user:password@localhost:1/db")
    with pytest.raises(SchemaVersionError):
        schema_migrations.pending_versions(engine, [Step(2, "gap", noop)])


def _run_pending(monkeypatch, result):
    def fake_pending_versions(engine):
        assert engine.dialect.name == "postgresql"
        if isinstance(result, Exception):
            raise result
        return result

    def no_migration(engine):
        raise AssertionError("--pending must not migrate")

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:password@localhost:1/db")
    monkeypatch.setattr(migrate_script, "pending_versions", fake_pending_versions)
    monkeypatch.setattr(migrate_script, "migrate", no_migration)
    with pytest.raises(SystemExit) as raised:
        migrate_script.main(["--pending"])
        raise SystemExit(0)
    return raised.value.code


def test_pending_flag_exits_0_when_nothing_is_pending(monkeypatch, capsys):
    assert _run_pending(monkeypatch, []) == 0
    # The operator reads this line; exit 0 alone could also come from an old image.
    assert "has no pending step" in capsys.readouterr().out


def test_pending_flag_exits_3_and_lists_the_pending_steps(monkeypatch, capsys):
    assert _run_pending(monkeypatch, [2, 3]) == migrate_script.EXIT_PENDING == 3
    assert "pending: 2, 3" in capsys.readouterr().out


def test_pending_flag_exits_1_when_the_database_cannot_be_read(monkeypatch, capsys):
    error = OperationalError("SELECT 1", {}, Exception("connection refused\nmore detail"))
    assert _run_pending(monkeypatch, error) == 1
    err = capsys.readouterr().err
    assert "could not be read: connection refused" in err
    assert "password" not in err and "more detail" not in err


def test_pending_flag_against_an_unreachable_database_exits_1(monkeypatch, capsys):
    """No stand-in: port 1 on localhost refuses the connection."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:password@127.0.0.1:1/db?connect_timeout=2")
    with pytest.raises(SystemExit) as raised:
        migrate_script.main(["--pending"])
    assert raised.value.code == 1
    assert "could not be read" in capsys.readouterr().err


def test_without_the_flag_the_script_still_migrates(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:password@localhost:1/db")
    monkeypatch.setattr(migrate_script, "migrate", lambda engine: [])
    monkeypatch.setattr(migrate_script, "pending_versions", lambda engine: pytest.fail("not a check"))
    migrate_script.main([])
    assert "schema is ready" in capsys.readouterr().out
