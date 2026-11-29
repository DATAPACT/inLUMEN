"""``pending_versions`` against PostgreSQL, in isolated schemas of a test database.

Each test works in its own PostgreSQL schema (through ``search_path``) and
drops it at the end. It needs TEST_POSTGRES_URL, as in the CI database job.
"""
import os
import unittest
import uuid
from unittest import mock
from urllib.parse import urlencode

from sqlalchemy import create_engine, text
from sqlalchemy.exc import InternalError

from schema_migrations import STEPS, Step, migrate, pending_versions


def _tables(engine, schema):
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema = :schema ORDER BY 1"),
            {"schema": schema},
        ).scalars().all()


@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"), "requires disposable PostgreSQL")
class PendingVersionsTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["TEST_POSTGRES_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
        self.root = create_engine(self.base_url)
        self.schema = "schema_pending_" + uuid.uuid4().hex
        with self.root.begin() as connection:
            connection.execute(text(f"CREATE SCHEMA {self.schema}"))
        url = self.base_url + ("&" if "?" in self.base_url else "?") + urlencode({"options": "-csearch_path=" + self.schema})
        self.engine = create_engine(url)

    def tearDown(self):
        self.engine.dispose()
        with self.root.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE"))
        self.root.dispose()

    def test_empty_database_has_every_step_pending_and_stays_empty(self):
        self.assertEqual(pending_versions(self.engine), [step.version for step in STEPS])
        self.assertEqual(_tables(self.engine, self.schema), [])

    def test_migrated_database_has_no_pending_step(self):
        migrate(self.engine)
        self.assertEqual(pending_versions(self.engine), [])

    def test_a_new_step_in_the_code_is_pending(self):
        migrate(self.engine)
        steps = (*STEPS, Step(len(STEPS) + 1, "added later", lambda connection: None))
        self.assertEqual(pending_versions(self.engine, steps), [len(STEPS) + 1])

    def test_a_newer_database_has_no_pending_step(self):
        migrate(self.engine)
        with self.engine.begin() as connection:
            connection.execute(text("INSERT INTO schema_version (version, description) VALUES (99, 'newer')"))
        self.assertEqual(pending_versions(self.engine), [])

    def test_the_check_runs_in_a_read_only_transaction(self):
        """A write inside the check fails, and nothing is left behind."""
        def write_instead(connection):
            connection.execute(text("CREATE TABLE written_by_check (a INTEGER)"))
            return 0

        with mock.patch("schema_migrations.recorded_version", write_instead):
            with self.assertRaises(InternalError) as raised:
                pending_versions(self.engine)
        self.assertIn("read-only transaction", str(raised.exception))
        self.assertEqual(_tables(self.engine, self.schema), [])
