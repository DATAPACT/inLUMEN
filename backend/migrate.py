"""Bring the PostgreSQL schema to the latest recorded version.

Production runs this once per deployment (the ``migrate`` service). The
numbered steps and the ``schema_version`` table are in ``schema_migrations.py``;
``docs/migrations/README.md`` explains how to add a step.

Exit code 0: the schema is ready, or the database is newer than this release
(a warning is printed; this happens after a rollback). Exit code 1: the
migration could not run, for example a lock was not granted in time.

``python migrate.py --pending`` changes nothing. It only reports whether this
release has steps that the database does not have yet: exit code 0 when none
is pending, 3 when at least one is pending (a database without the table
``schema_version`` counts as pending), 1 when the database cannot be read.
``scripts/deploy_vm.sh`` logs its answer before a deploy; it takes no backup.
"""

from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from schema_migrations import SchemaVersionError, latest_version, migrate, pending_versions

EXIT_PENDING = 3


def _engine():
    """Return an engine for ``DATABASE_URL`` with the psycopg driver.

    Raises KeyError when ``DATABASE_URL`` is not set.
    """
    database_url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    return create_engine(database_url)


def report_pending() -> None:
    """Print the pending schema steps and exit with 0, 3 or 1; change nothing.

    Exit code 0 (returns normally) when no step is pending, 3 when steps are
    pending, 1 when the database cannot be read. ``scripts/deploy_vm.sh``
    logs "No pending schema step" only after exit 0 with the line "has no
    pending step".
    """
    engine = _engine()
    try:
        pending = pending_versions(engine)
    except (SchemaVersionError, SQLAlchemyError) as exc:
        # First line of the driver message, without the SQL that SQLAlchemy adds.
        reason = (str(getattr(exc, "orig", None) or exc).strip().splitlines() or [type(exc).__name__])[0]
        print(f"inLUMEN database schema version could not be read: {reason}", file=sys.stderr, flush=True)
        sys.exit(1)
    finally:
        engine.dispose()
    if pending:
        print(f"inLUMEN database schema steps pending: {', '.join(map(str, pending))}", flush=True)
        sys.exit(EXIT_PENDING)
    print(f"inLUMEN database schema has no pending step (this release knows version {latest_version()})", flush=True)


def main(argv: list[str] | None = None) -> None:
    """Apply the missing schema steps to ``DATABASE_URL``, or only report them.

    ``argv`` excludes the program name; ``None`` means no options. With
    ``--pending`` see :func:`report_pending`. Otherwise: raises KeyError when
    ``DATABASE_URL`` is not set, exits with code 1 on SchemaVersionError;
    other exceptions propagate.
    """
    parser = argparse.ArgumentParser(description="Bring the PostgreSQL schema to the latest version.")
    parser.add_argument(
        "--pending",
        action="store_true",
        help="change nothing; exit 3 if steps are pending, 0 if none is pending",
    )
    if parser.parse_args(argv or []).pending:
        report_pending()
        return
    engine = _engine()
    try:
        applied = migrate(engine)
    except SchemaVersionError as exc:
        print(f"inLUMEN database schema migration failed: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
    finally:
        engine.dispose()
    if applied:
        print(f"inLUMEN database schema steps applied: {', '.join(map(str, applied))}", flush=True)
    print(f"inLUMEN database schema is ready (this release knows version {latest_version()})", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
