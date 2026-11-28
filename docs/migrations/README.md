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

1. opens one transaction, sets `lock_timeout` to 60 seconds and takes a
   PostgreSQL advisory lock, so a second run at the same time waits;
2. creates `schema_version` if it does not exist;
3. applies each step whose number is higher than the recorded version, and
   inserts its row;
4. commits. If a step fails, nothing of the run is kept.

A second run finds nothing to do.

If a lock is not granted within 60 seconds (the advisory lock, or a table
lock that a step needs while an old container still has a transaction open),
the run stops, changes nothing and exits with code 1. The backend does not
start, and `scripts/deploy_vm.sh` rolls back to the previous release.

If the database has a higher version than the code knows, the run prints a
warning, applies nothing and exits with code 0. This happens when
`scripts/deploy_vm.sh` rolls back after a failed health check: it starts the
previous images again, including their `migrate`, and the backend waits for
`migrate` to succeed. The older release works on the newer database because
of the rule below.

## The rule for 1.x

Within 1.x, every step only adds, so code of an earlier 1.x release keeps
working on the newer schema:

- allowed: a new table, a new index, a new column that is nullable or has a
  default, a new constraint that existing data and older code both satisfy;
- not allowed: dropping or renaming a table or column, changing a column type,
  making a column `NOT NULL` without a default, a constraint that older code
  can violate, or rewriting data that older code reads.

A step that is not additive needs a major version (2.0) and a different
procedure: announced downtime, a backup before the step, and no automatic
rollback to images of the previous major version.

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
   Every step must be idempotent (`CREATE TABLE IF NOT EXISTS`,
   `ADD COLUMN IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`): the store's
   first-use creation (step 3) may already have made the change before
   `migrate.py` runs, for example when the backend started without it.
   Every step must also follow the rule for 1.x above.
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
