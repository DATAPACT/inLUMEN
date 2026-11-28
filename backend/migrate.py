"""Bring the PostgreSQL schema to the latest recorded version.

Production runs this once per deployment (the ``migrate`` service). The
numbered steps and the ``schema_version`` table are in ``schema_migrations.py``;
``docs/migrations/README.md`` explains how to add a step.
"""

from __future__ import annotations

import os

from sqlalchemy import create_engine

from schema_migrations import latest_version, migrate


def main() -> None:
    database_url = os.environ["DATABASE_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(database_url)
    try:
        applied = migrate(engine)
    finally:
        engine.dispose()
    if applied:
        print(f"inLUMEN database schema steps applied: {', '.join(map(str, applied))}", flush=True)
    print(f"inLUMEN database schema is ready (version {latest_version()})", flush=True)


if __name__ == "__main__":
    main()
