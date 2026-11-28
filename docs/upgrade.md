# Upgrade from Beta 6

How to move an installation of 1.0.0 Beta 6 to a newer version from `main`.
Each step is marked **checked** (it was carried out and recorded) or **not
checked**.

> **An in-place upgrade has not been checked.** No release so far has recorded an
> upgrade of a full installation. The supported path is a fresh installation,
> with the pipelines exported and imported as described in
> [compatibility and data preservation](releases/beta3/compatibility.md).
> Follow the steps below only with a backup, and keep the old installation
> until the pipelines have been checked.

## What is known

| Item | State | Source |
|---|---|---|
| PostgreSQL schema of Beta 5 opened by the code at commit `f309e5f` (before the Beta 6 tag) | **Checked** once by hand: identical to a fresh schema; six tables are created on first use | [Beta 6 compatibility statement](releases/beta6/compatibility.md) |
| A pipeline and a version saved with Beta 5, opened and saved with the code at commit `f309e5f` | **Checked** with one small pipeline | same |
| Database schema and artifact contract between Beta 6 and `main` | No change found in the changed files; **not tested** | [release plan](release-plan.md) |
| Attached files, node secrets, LLM settings, reusable pipelines, run history, several workspaces, a full stack | **Not checked** | same |

PR #241 adds a schema version to the database and a test that upgrades a
Beta 6 schema in CI; see `docs/migrations/README.md` once it is merged.

## Steps

### 1. Back up (not checked as part of an upgrade)

- On the reference VM: run `scripts/backup_vm.sh` by hand before the upgrade;
  see [weekly backups](production-multi-user.md#weekly-backups). The automatic
  deployment takes no backup.
- On another Compose installation: stop writers and run
  `python scripts/backup_volumes.py backup <folder> --project <name>`, then
  `python scripts/backup_volumes.py verify <folder>`; see
  [backups and isolated restore](hardening-and-operations.md#backups-and-isolated-restore).
- Keep `.env` or `.env.production` and the value of
  `INLUMEN_SECRET_ENCRYPTION_KEY` apart from the backup. Without the key the
  stored credentials cannot be read.

A restore from these backups has not been carried out on real data.

### 2. Review the settings (read from the files, not checked in an upgrade)

Compared with the `v1.0.0-beta.6` tag, `.env.example` and
`.env.production.example` are unchanged. In the Compose files:

- New: `INLUMEN_RUN_TOOL_NETWORK` (default `inlumen_tools`). A pipeline run
  joins this Docker network when it exists, so that plugin tools on a private
  address can be reached; see [Plugins](plugins.md#tools-on-a-private-address).
- Moved: the settings shared by the two Compose files are now in
  `docker-compose.base.yml`. Names, defaults and commands are unchanged; an
  existing `.env` keeps working.
- New and read by the design agent, not set in Compose:
  `INLUMEN_DESIGN_FAST_EDITS` (default on; `0` turns off the short path for
  plain edits).

### 3. Update and start (not checked)

```sh
git fetch origin
git checkout <new tag or commit>
docker compose up -d --build                      # development file
# or, for production:
docker compose --env-file .env.production -f docker-compose-prod.yml up -d
```

In production, the `migrate` service runs `migrate.py` before the backend
starts; it creates the tables that do not exist yet and can be run more than
once. The development file has no such service. Check `docker compose ps` and the
`/ready` endpoint of the backend.

### 4. Regenerate packages (not checked)

The artifact contract is still v4, so packages generated with Beta 6 stay
current. Packages generated with Beta 5 or earlier show as stale and must be
regenerated before a new export (a step named in the Beta 6 compatibility
statement, not a check that was carried out); see
[contract v3 to v4](migrations/artifact-contract-v3-to-v4.md). Saved
snapshots and downloaded bundles are not rewritten.

### 5. Check the data (not checked)

Open each saved pipeline and version, run one pipeline, and check attached
files, secrets and the LLM settings before you remove the backup.

## What a rollback does not restore

Checking out the Beta 6 tag again, or the automatic rollback of a failed
deployment, restores the code and the images, **not the data**. If a
migration ran, the database keeps the newer schema. To go back to the old
data, restore the backup from step 1. See
[automated deploys](production-multi-user.md#automated-deploys).
