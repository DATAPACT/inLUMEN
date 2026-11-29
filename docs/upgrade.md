# Upgrade from Beta 6

How to move an installation of 1.0.0 Beta 6 to the release candidate
`v1.0.0-rc.1`, and later to 1.0.0, in place, keeping its data. Each step is marked **checked** (it was carried out and
recorded) or **not checked**. Between 1.x releases the same steps apply; the
[support policy](support-policy.md#stable-in-1x) says what 1.x keeps.

> **What was checked.** On 29 November 2026 one Beta 6 installation was
> upgraded in place to the release candidate with this guide and checked
> (`docs/releases/v1.0.0-rc.1/verification.md`): local mode
> (`AUTH_ENABLED=false`), one workspace, no Keycloak, the development Compose
> file, one machine (macOS, arm64). An upgrade with the production file (the
> `migrate` service and `backup_vm.sh`), several workspaces and Keycloak was
> not checked. Follow the steps only with a backup, and keep the backup until
> the pipelines have been checked. A fresh installation, with the pipelines
> exported and imported, is the other way
> ([compatibility and data preservation](releases/beta3/compatibility.md)).

## What is known

| Item | State | Source |
|---|---|---|
| The PostgreSQL schema of Beta 6 is brought to the current schema version, and the result equals a new database | **Checked in CI** on every change to Python code: `backend/tests/test_schema_upgrade_integration.py` builds a database from the frozen Beta 6 schema, applies all steps and compares | [Migrations](migrations/README.md) |
| PostgreSQL schema of Beta 5 opened by the code at commit `f309e5f` (before the Beta 6 tag) | **Checked** once by hand: identical to a fresh schema | [Beta 6 compatibility statement](releases/beta6/compatibility.md) |
| A pipeline and a version saved with Beta 5, opened and saved with the code at commit `f309e5f` | **Checked** with one small pipeline | same |
| Artifact contract, bundle manifest, Project JSON and Task package between Beta 6 and the current version | Unchanged versions (`@4`, `@3`, `@2`, version 1); frozen files are read by tests | [format reference](reference/formats.md) |
| A design with attached files, a node secret, an LLM configuration, a saved version, a reusable pipeline, an installed plugin and run history, upgraded in place with the full development stack | **Checked** once on the release candidate, local mode, one workspace: all equal after the upgrade (checksums), the secret decrypts in a run, version restore, run and bundle import work, no error in the logs | `docs/releases/v1.0.0-rc.1/verification.md`, check 1 |
| Several workspaces, Keycloak login, the production file with its `migrate` service and `backup_vm.sh` | **Not checked** | same |

## What the upgrade changes in the database

The database gets a schema version. The first run of `migrate.py`:

- creates the table `schema_version` (columns `version`, `description`,
  `applied_at`; one row per applied step);
- applies step 1, "Schema as created by inLUMEN 1.0.0". On a database of
  Beta 6 it only creates the tables of the 18 and their indexes that do not
  exist yet (for example `installed_plugins` when no plugin was ever
  installed), with `CREATE ... IF NOT EXISTS`, and adds its row. It changes no
  column and no data.

`migrate.py` waits at most 60 seconds for its locks; if it does not get them,
it stops without a change and exits with code 1. Details and the rule for
later steps: [Migrations](migrations/README.md).

## Steps

### 1. Back up

- On the reference VM: the automated deploy runs `scripts/backup_vm.sh` by
  itself before a deploy that has pending schema steps, with the snapshot tag
  `pre-migration`; the upgrade from Beta 6 is such a deploy. If the backup
  fails, the deploy stops before the migration. The user of the GitHub runner
  must own the restic repository folder (in practice it is the user of the
  weekly backup), read its password file and be allowed to run `docker`; the
  repository must exist (created once with `scripts/backup_vm.sh --init`)
  ([automated deploys](production-multi-user.md#automated-deploys)). For a
  manual upgrade, run `scripts/backup_vm.sh` by hand first
  ([weekly backups](production-multi-user.md#weekly-backups)).
- On another Compose installation: run
  `python scripts/backup_volumes.py backup <folder> --project <name>`, then
  `python scripts/backup_volumes.py verify <folder>`; see
  [backups and isolated restore](hardening-and-operations.md#backups-and-isolated-restore).
  The script stops the containers of the project during the copy and starts
  them again. `verify` prints nothing when the archive is correct; check its
  exit code (0). The script archives **named volumes only**.
- With the development file `docker-compose.yml`, three kinds of data are
  folders of the checkout, not volumes, and the script does not copy them:
  Neo4j (`neo4j_data_volume/`, also `neo4j_logs_volume/`,
  `neo4j_import_volume/`, `neo4j_plugins_volume/`), MinIO (`minio_data/`) and
  `backend/state/`. Stop the stack (`docker compose stop`) and copy these
  folders as well, as a user that can read them (the containers write them
  as other users). PostgreSQL and the state of the runner and the code
  generation service are named volumes and are in the archive.
- Keep `.env` or `.env.production` apart from the backup, with the key of the
  stored secrets: `INLUMEN_SECRET_ENCRYPTION_KEY` (the production file
  requires it) or, when it is not set, the file `backend/state/node-secrets.key`
  (the development file does not set the variable, so this file is the key).
  Without the key, node secrets and stored model credentials cannot be read.

On 29 November 2026 the `backup_volumes.py` step was carried out on an
installation whose Neo4j and MinIO data were on named volumes; a restore from
these backups has not been carried out on real data.

### 2. Review the settings (read from the files, not checked in an upgrade)

Before the start, with authentication on: check that the backend host reaches
the Keycloak signing keys without a redirect. `curl -sI "$KEYCLOAK_JWKS_URL"`
must answer `200`. The backend now uses pyjwt 2.15, which does not follow a
redirect there; with a redirect, every request that checks a token is
answered with 503 ("The identity provider could not be reached").

Compared with the `v1.0.0-beta.6` tag:

| Setting | Change | What to do |
|---|---|---|
| `CORS_ALLOWED_ORIGINS` | With `AUTH_ENABLED=true` the backend now refuses to start when it is not set. Without it and with authentication off, every origin is allowed, as before | Nothing with the shipped Compose files: `docker-compose-prod.yml` sets it from `INLUMEN_PUBLIC_URL`, and `docker-compose.yml` uses `*` when it is not set. Set it yourself (browser origins of the frontend, separated by commas) when you start the backend another way |
| `INLUMEN_RUN_TOOL_NETWORK` | New, default `inlumen_tools`. A pipeline run joins this Docker network when it exists, so that plugin tools on a private address can be reached | Nothing, unless you use such tools. The automated deploy creates the network, and the development Compose file creates it with its `plugins-demo` profile; on another production host create it with `docker network create inlumen_tools` ([Plugins](plugins.md#tools-on-a-private-address)) |
| `CODEGEN_SANDBOX_USER` | New, optional, not set in the Compose files. Sets the user (`uid:gid`, neither 0) that runs generated code during code generation | Nothing; see [step 6](#6-what-you-see-differently) |
| `INLUMEN_DESIGN_FAST_EDITS` | New, read by the design agent, not set in Compose. Default on; `0` turns off the short path for plain edits | Nothing |
| `INLUMEN_BACKUP_TIMEOUT`, `INLUMEN_PENDING_TIMEOUT`, `INLUMEN_BACKUP_TAG` | New settings of the deploy and backup scripts (defaults 1800 seconds, 120 seconds and `weekly`) | Nothing. If you set them: `INLUMEN_BACKUP_TIMEOUT` accepts 1 to 1800 and `INLUMEN_PENDING_TIMEOUT` 1 to 120; another value stops the deploy at once with exit code 2 |
| `INLUMEN_DEPLOY_WITHOUT_BACKUP` | New. `1` skips the backup before a migration for one urgent deploy, with a warning | Never set it in the environment of the runner ([automated deploys](production-multi-user.md#automated-deploys)) |
| Settings shared by the two Compose files | Moved to `docker-compose.base.yml`; names, defaults and commands are unchanged | Keep `docker-compose.base.yml` next to `docker-compose-prod.yml`: a copy of the production file alone no longer works. An existing `.env` keeps working |

`.env.example` and `.env.production.example` changed only in their comments.

### 3. Update and start

```sh
git fetch origin
git checkout <new tag or commit>
docker compose up -d --build                      # development file
# or, for production:
docker compose --env-file .env.production -f docker-compose-prod.yml up -d
```

A separate stop is not needed: `up -d --build` recreates the services whose
image or configuration changed (observed on the release candidate with the
development file). Do not run `docker compose down -v`, which removes the
volumes. The production commands were not checked in an upgrade.

On the reference VM the automated deploy does this for a merge to `main`
([automated deploys](production-multi-user.md#automated-deploys)).

In production, the `migrate` service runs `migrate.py` before the backend
starts. Its log ends with
`inLUMEN database schema is ready (this release knows version 1)`; on the
first run it also prints `inLUMEN database schema steps applied: 1`.

The development file has no `migrate` service; the services create their
tables on first use, and the application works without a schema version. To
record the version there as well, run once:

```sh
docker compose exec backend python migrate.py
```

Check `docker compose ps` and the `/ready` endpoint of the backend. To see the
recorded version (add `--env-file .env.production -f docker-compose-prod.yml`
in production, and use your `POSTGRES_USER` and `POSTGRES_DB` if they are not
`inlumen`):

```sh
docker compose exec postgres psql -U inlumen -d inlumen \
  -c 'SELECT version, description, applied_at FROM schema_version'
```

`python migrate.py --pending` changes nothing. It exits with 0 when no step is
pending, with 3 when one is (also when the table `schema_version` does not
exist yet), and with 1 when the database cannot be read.

### 4. Regenerate packages (not checked)

The artifact contract is still v4, so packages generated with Beta 6 stay
current. Packages generated with Beta 5 or earlier show as stale and must be
regenerated before a new export (a step named in the Beta 6 compatibility
statement, not a check that was carried out); see
[contract v3 to v4](migrations/artifact-contract-v3-to-v4.md). Saved
snapshots and downloaded bundles are not rewritten.

### 5. Check the data

Open each saved pipeline and version, run one pipeline, and check attached
files, secrets and the LLM settings before you remove the backup. On the
release candidate these checks found all data equal; a later bundle import
showed two defects, which are fixed in pull request #275 (see the release
notes of the candidate, `docs/releases/v1.0.0-rc.1/release-notes.md`).

### 6. What you see differently

- **Error messages.** A server error now shows a fixed message that ends with
  a reference, for example "(Reference: 01234567)". The cause is in the
  backend log, in a JSON line with `"event": "http_error"` and the full
  request id ([find a failed request](troubleshooting.md#find-a-failed-request-in-the-log)).
  Before, some answers carried the text of the exception.
- **Logs.** The backend writes its messages through Python logging to
  **stderr** (level INFO and higher, the message text alone), where it used
  `print()` to stdout before; the text of some messages changed. If you
  collect only the stdout of the backend container, collect stderr as well
  (`docker compose logs` shows both). The log of `migrate` names the schema
  version. The deploy log on the VM has new lines, for example
  `Checking for pending schema steps`,
  `No pending schema step; no backup needed`,
  `Backing up before the migration (at most 1800s)` and
  `Created the Docker network inlumen_tools for plugin tools`.
- **Generated code during code generation** runs as a user without root
  rights (65532:65532 with the shipped Compose files, where the code
  generation service runs as root), with a read-only root file system, at
  most 256 processes and a 256 MB `/tmp`. Code that wrote outside its work
  folders, or needed root, fails the check now, like any other failed check. `CODEGEN_SANDBOX_USER` sets another user
  ([sandbox user](hardening-and-operations.md#sandbox-user-and-container-limits)).
- **Import of a bundle** is new since Beta 6. It reads bundle manifests
  `inlumen.deployment-bundle@1` to `@3` and refuses any other version with a
  message that names the supported versions.
- **The editor** stops a read that gets no answer within 30 seconds (5 minutes
  for downloads and outputs) and says so. Writes are not stopped.

## Rollback

Checking out an earlier release again, or the automatic rollback of a failed
deployment, restores the code and the images, **not the data**. The database
keeps the newer schema:

- **To an earlier 1.x release:** within 1.x every schema step only adds, so
  the older release works on the newer database. Its `migrate` prints a
  warning that the database is newer than the release, applies nothing and
  succeeds ([Migrations](migrations/README.md)).
- **To Beta 6**: Beta 6 does not know the table `schema_version` and does
  not read it. On the release candidate (local mode, development file) the
  code was switched back to `v1.0.0-beta.6` on the upgraded database after a
  version had been saved and a run made with the candidate: Beta 6 started,
  all data were equal, and a version restore and a run with the secret
  worked.

To go back to the old data, restore the backup from step 1. On the reference
VM that is the `pre-migration` snapshot of the deploy
([weekly backups](production-multi-user.md#weekly-backups)).
