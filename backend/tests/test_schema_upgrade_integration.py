"""Upgrade test from the Beta 6 schema, in isolated schemas of a test database.

Each test works in its own PostgreSQL schema (through ``search_path``) and
drops it at the end. It needs TEST_POSTGRES_URL, as in the CI database job.
"""
import os
import unittest
import uuid
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from sqlalchemy import create_engine, text

import schema_migrations
from schema_migrations import latest_version, migrate

FIXTURE = Path(__file__).parent / "fixtures" / "schema" / "beta6_schema.sql"
EXPECTED_TABLES = sorted([
    "app_users", "tenants", "tenant_memberships", "workspaces", "workspace_memberships",
    "application_runtime_settings", "chat_conversations", "chat_active_conversations",
    "chat_turns", "chat_messages", "chat_cancel_requests", "codegen_runs",
    "chatbot_configurations", "chat_sessions", "node_secrets", "llm_credentials",
    "application_llm_settings", "installed_plugins",
])


def beta6_statements():
    lines = [line for line in FIXTURE.read_text().splitlines() if not line.startswith("--")]
    return [part.strip() for part in "\n".join(lines).split("\n;") if part.strip()]


def schema_snapshot(engine, schema, *, exclude=("schema_version",)):
    """Tables, columns, constraints and indexes of one schema, as plain data."""
    queries = {
        "columns": """
            SELECT table_name, column_name, ordinal_position, data_type, is_nullable,
                   column_default, character_maximum_length, numeric_precision
            FROM information_schema.columns WHERE table_schema = :schema
            ORDER BY table_name, ordinal_position""",
        "constraints": """
            SELECT rel.relname, con.conname, con.contype,
                   pg_get_constraintdef(con.oid) AS definition
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            JOIN pg_namespace ns ON ns.oid = rel.relnamespace
            WHERE ns.nspname = :schema
            ORDER BY rel.relname, con.conname""",
        "indexes": """
            SELECT tablename, indexname, indexdef FROM pg_indexes
            WHERE schemaname = :schema ORDER BY tablename, indexname""",
    }
    snapshot = {}
    with engine.connect() as connection:
        for name, query in queries.items():
            rows = connection.execute(text(query), {"schema": schema}).all()
            snapshot[name] = [
                tuple(str(value).replace(schema + ".", "<schema>.") if value is not None else None for value in row)
                for row in rows
                if row[0] not in exclude
            ]
    snapshot["tables"] = sorted({row[0] for row in snapshot["columns"]})
    return snapshot


@unittest.skipUnless(os.getenv("TEST_POSTGRES_URL"), "requires disposable PostgreSQL")
class SchemaUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.base_url = os.environ["TEST_POSTGRES_URL"].replace("postgresql://", "postgresql+psycopg://", 1)
        self.root = create_engine(self.base_url)
        self.schemas = []
        self.engines = []

    def tearDown(self):
        for engine in self.engines:
            engine.dispose()
        with self.root.begin() as connection:
            for schema in self.schemas:
                connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        self.root.dispose()

    def new_schema(self):
        schema = "schema_upgrade_" + uuid.uuid4().hex
        with self.root.begin() as connection:
            connection.execute(text(f"CREATE SCHEMA {schema}"))
        self.schemas.append(schema)
        url = self.base_url + ("&" if "?" in self.base_url else "?") + urlencode({"options": "-csearch_path=" + schema})
        engine = create_engine(url)
        self.engines.append(engine)
        return schema, engine, url

    def create_beta6(self, engine):
        with engine.begin() as connection:
            for statement in beta6_statements():
                connection.execute(text(statement))

    def versions(self, engine):
        with engine.connect() as connection:
            return connection.execute(text("SELECT version, description FROM schema_version ORDER BY version")).all()

    def test_fixture_matches_the_frozen_first_step(self):
        self.assertEqual(len(beta6_statements()), len(schema_migrations.SCHEMA_1_STATEMENTS))

    def test_beta6_database_reaches_latest_version_without_changing_tables_or_data(self):
        old_schema, old, _ = self.new_schema()
        self.create_beta6(old)
        user, tenant, workspace = (str(uuid.uuid4()) for _ in range(3))
        with old.begin() as connection:
            connection.execute(text("INSERT INTO app_users (id, keycloak_issuer, keycloak_subject, display_name) VALUES (:id, 'issuer', 'subject', 'Ada')"), {"id": user})
            connection.execute(text("INSERT INTO tenants (id, name, created_by) VALUES (:id, 'Tenant', :user)"), {"id": tenant, "user": user})
            connection.execute(text("INSERT INTO workspaces (id, tenant_id, name, created_by, revision) VALUES (:id, :tenant, 'Workspace', :user, 7)"), {"id": workspace, "tenant": tenant, "user": user})
            connection.execute(text("INSERT INTO codegen_runs (workspace_id, run_id, status, record_json) VALUES (:workspace, 'run-1', 'completed', '{}')"), {"workspace": workspace})
            connection.execute(text("INSERT INTO installed_plugins (plugin_id, version, manifest_json, source, installed_by) VALUES ('p', '1.0.0', '{}', 'manual', 'admin')"))
        data_query = text("""
            SELECT (SELECT json_agg(t ORDER BY id) FROM app_users t)::text,
                   (SELECT json_agg(t ORDER BY id) FROM workspaces t)::text,
                   (SELECT json_agg(t ORDER BY run_id) FROM codegen_runs t)::text,
                   (SELECT json_agg(t ORDER BY plugin_id) FROM installed_plugins t)::text""")
        with old.connect() as connection:
            data_before = connection.execute(data_query).one()
        before = schema_snapshot(old, old_schema)

        self.assertEqual(migrate(old), list(range(1, latest_version() + 1)))

        self.assertEqual(schema_snapshot(old, old_schema), before, "the upgrade changed an existing table")
        with old.connect() as connection:
            self.assertEqual(connection.execute(data_query).one(), data_before)
        self.assertEqual([row[0] for row in self.versions(old)], list(range(1, latest_version() + 1)))

        new_schema, new, _ = self.new_schema()
        migrate(new)
        self.assertEqual(
            schema_snapshot(old, old_schema, exclude=()),
            schema_snapshot(new, new_schema, exclude=()),
            "an upgraded Beta 6 database differs from a new database",
        )

    def test_second_run_changes_nothing(self):
        schema, engine, _ = self.new_schema()
        self.assertEqual(migrate(engine), [1])
        first = schema_snapshot(engine, schema, exclude=())
        versions = self.versions(engine)
        self.assertEqual(migrate(engine), [])
        self.assertEqual(schema_snapshot(engine, schema, exclude=()), first)
        self.assertEqual(self.versions(engine), versions)

    def test_store_bootstraps_create_the_same_schema_as_the_migration(self):
        """The first-use creation in the stores must match the recorded schema."""
        import chat.conversations as conversations
        import plugins.store as plugin_store
        import workspaces.workspace_store as workspace_store
        from auth import node_secrets
        from chat import chat_state
        from llm import application_llm_store, chatbot_config_store, llm_credential_store
        from runs.codegen_runs import CodegenRunStore

        schema, engine, url = self.new_schema()
        plain_url = url.replace("postgresql+psycopg://", "postgresql://", 1)
        modules = (chatbot_config_store, chat_state, node_secrets, llm_credential_store, application_llm_store, plugin_store)
        with mock.patch.dict(os.environ, {"DATABASE_URL": plain_url, "AUTH_ENABLED": "true"}), \
                mock.patch.object(workspace_store, "_schema_ready", False):
            workspace_store.ensure_schema()
            store = conversations.ConversationStore(plain_url)
            store.engine.dispose()
            CodegenRunStore(plain_url)._engine.dispose()
            for module in modules:
                with mock.patch.object(module, "_ENGINE", None), mock.patch.object(module, "_ENGINE_URL", ""):
                    module._engine().dispose()

        migrated_schema, migrated, _ = self.new_schema()
        migrate(migrated)
        from_stores = schema_snapshot(engine, schema)
        self.assertEqual(from_stores["tables"], EXPECTED_TABLES)
        self.assertEqual(from_stores, schema_snapshot(migrated, migrated_schema))

    def test_rollback_to_older_code_leaves_a_newer_database_alone(self):
        """deploy_vm.sh rolls back by running the old migrate; it must succeed."""
        schema, engine, _ = self.new_schema()
        future = schema_migrations.STEPS + (schema_migrations.Step(
            len(schema_migrations.STEPS) + 1, "future additive step",
            lambda connection: connection.execute(text("ALTER TABLE codegen_runs ADD COLUMN IF NOT EXISTS note TEXT")),
        ),)
        self.assertEqual(migrate(engine, future), list(range(1, len(future) + 1)))
        before = schema_snapshot(engine, schema, exclude=())
        warnings = []
        self.assertEqual(migrate(engine, warn=warnings.append), [])
        self.assertEqual(len(warnings), 1)
        self.assertIn(f"schema version {len(future)}", warnings[0])
        self.assertEqual(schema_snapshot(engine, schema, exclude=()), before)

    def test_waiting_for_the_migration_lock_is_limited(self):
        _, engine, _ = self.new_schema()
        with self.root.connect() as holder:
            holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": schema_migrations.MIGRATION_LOCK_KEY})
            try:
                with self.assertRaises(schema_migrations.MigrationLockTimeout):
                    migrate(engine, lock_timeout_seconds=1)
            finally:
                holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": schema_migrations.MIGRATION_LOCK_KEY})
        self.assertEqual(migrate(engine), [1])

    def test_a_step_blocked_by_a_running_transaction_times_out_and_changes_nothing(self):
        schema, engine, _ = self.new_schema()
        migrate(engine)
        before = schema_snapshot(engine, schema, exclude=())
        blocked = schema_migrations.STEPS + (schema_migrations.Step(
            len(schema_migrations.STEPS) + 1, "needs a table lock",
            lambda connection: connection.execute(text("ALTER TABLE app_users ADD COLUMN IF NOT EXISTS note TEXT")),
        ),)
        reader = engine.connect()
        transaction = reader.begin()
        try:
            reader.execute(text("SELECT count(*) FROM app_users")).scalar_one()
            with self.assertRaises(schema_migrations.MigrationLockTimeout) as raised:
                migrate(engine, blocked, lock_timeout_seconds=1)
            self.assertIn("Nothing was changed", str(raised.exception))
        finally:
            transaction.rollback()
            reader.close()
        self.assertEqual(schema_snapshot(engine, schema, exclude=()), before)
        self.assertEqual([row[0] for row in self.versions(engine)], [1])

if __name__ == "__main__":
    unittest.main()
