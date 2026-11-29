"""Bring the PostgreSQL schema to the latest recorded version.

Production runs this once per deployment (the ``migrate`` service). The
numbered steps and the ``schema_version`` table are in ``schema_migrations.py``;
``docs/migrations/README.md`` explains how to add a step.

Exit code 0: the schema is ready, or the database is newer than this release
(a warning is printed; this happens after a rollback). Exit code 1: the
migration could not run, for example a lock was not granted in time.
"""

from __future__ import annotations

import os
import sys

from sqlalchemy import create_engine

from schema_migrations import SchemaVersionError, latest_version, migrate


def main() -> None:
    """Apply the missing schema steps to ``DATABASE_URL`` and print the result.

    Raises KeyError when ``DATABASE_URL`` is not set. Exits with code 1 on
    SchemaVersionError; other exceptions propagate.
    """
    database_url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(database_url)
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
    main()
