# Migrations

This folder has two kinds of notes: the PostgreSQL schema version (this page)
and the upgrade notes for exported formats
([artifact contract v2 to v3](artifact-contract-v2-to-v3.md),
[v3 to v4](artifact-contract-v3-to-v4.md)).

## PostgreSQL schema version

The backend database records its schema version in the table
`schema_version`, with one row per applied step (`version`, `description`,
`applied_at`). The current version is the highest `version`.

The steps are in `backend/schema_migrations.py`, in the tuple `STEPS`.
`backend/migrate.py` applies the missing ones. Production runs it once per
deployment as the `migrate` service, before the backend starts. A run:

1. opens one transaction and takes a PostgreSQL advisory lock, so a second
   run at the same time waits;
2. creates `schema_version` if it does not exist;
3. applies each step whose number is higher than the recorded version, and
   inserts its row;
4. commits. If a step fails, nothing of the run is kept.

A second run finds nothing to do. If the database has a higher version than
the code knows, the run stops with an error: an older release must not run
against a newer database.

Step 1 is the schema as created by inLUMEN 1.0.0 (18 tables). Its statements
are a frozen copy of the stores' bootstraps and all use `IF NOT EXISTS`. A
database created by Beta 6 or by 1.0.0 already holds these tables, so step 1
only adds the row in `schema_version` and changes no table and no data. The
stores still create their tables on first use, so the application works when
`migrate.py` did not run.

The runner and codegen services own six tables in the same database
(`pipeline_runs`, `pipeline_runs_deleted`, `pipeline_generation_jobs`,
`pipeline_generation_jobs_deleted`, `deployment_executions`,
`worker_leases`). They create them at start, and the version does not cover
them yet. A change to one of these tables needs a step here as well.

## How to add a step

1. Append a `Step(<next number>, "<what it does>", <function>)` to `STEPS`.
   Never edit, renumber or remove a step that a release has shipped.
2. The function receives the open connection. Use plain SQL with
   `sqlalchemy.text`. Write it so that it works on every database at the
   previous version, including one with data. Do not commit or roll back in
   the function.
3. Change the store's own bootstrap the same way, so that a new database
   created on first use gets the same schema. The test
   `test_store_bootstraps_create_the_same_schema_as_the_migration` compares
   the two.
4. Run the upgrade test against a disposable PostgreSQL:

   ```sh
   cd backend
   TEST_POSTGRES_URL=postgresql://postgres:<password>@localhost:<port>/postgres \
     python -m unittest tests/test_schema_upgrade_integration.py
   ```

   It builds a database from the frozen Beta 6 schema
   (`backend/tests/fixtures/schema/beta6_schema.sql`), applies all steps and
   compares the result with a new database. Do not change that fixture; add a
   fixture for a later release only if a step needs it.
5. Describe in the release notes what the step does to an existing database.
