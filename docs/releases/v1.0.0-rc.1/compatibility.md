# Compatibility statement of `v1.0.0-rc.1`

> Prepared for the release candidate `v1.0.0-rc.1`, tagged on 2026-11-29.
> The [result of the upgrade check](#result-of-the-upgrade-check)
> comes from the verification record of this release. The statement for
> 1.0.0 is [here](../v1.0.0/compatibility.md).

What the release candidate reads and writes, what it does to a Beta 6
installation, and what a rollback keeps. Read from the code of the
integration branch of the stable work on 2026-11-29. The rules for 1.x are in
the [support and versioning policy](../../support-policy.md); the steps are in
the [upgrade guide](../../upgrade.md).

## What the candidate reads and writes

| Format | Writes | Reads | Unknown version | Change since Beta 6 |
|---|---|---|---|---|
| Project JSON | `inlumen.project@2` | `@2`, and the older canvas export without a version | Refused with "Unsupported Project JSON schema version" | None |
| Artifact contract | `inlumen.artifact-contract@4` | `@4` with bundle manifest `@3`, `@3` with `@2` | Validation error that names the expected version | None |
| Bundle manifest | `inlumen.deployment-bundle@3` | `@1` to `@3` (import and validation) | Import: refused with a message that names the supported versions. Validation: error that lists them | Bundle import is new since Beta 6 (Beta 6 had no import of bundles); validation is unchanged |
| Run spec | `inlumen.run-spec@4` | `@1` to `@4` (validation) | Validation error | None |
| Task package | version 1 | version 1; the older `data_contract` form with `inlumen.generic-node@2` | Validation error on `version` or on an unknown field | None; the rule for changes within v1 is now written down |
| Plugin manifest | — | `inlumen.plugin@1` | Validation error | None |
| Public API | `/api/v1` (OpenAPI `info.version` 1.0.0) | — | — | Errors use the documented error form also for unknown paths and wrong methods; server errors carry a fixed message |
| Pipeline run record, run result | `inlumen.pipeline-run@1`, `inlumen.run-result@1` | `@1` | Runner: HTTP 422 | None |

Details and the place in the code of each rule:
[format reference](../../reference/formats.md).

Files written by Beta 6 (designs, bundles, Task packages) carry the same
versions and are read by the candidate. Files written by the candidate carry
the versions that Beta 6 reads, so Beta 6 can open them; this was not tested.

## Database

| Item | Candidate |
|---|---|
| Schema version | 1, recorded in the table `schema_version` (`version`, `description`, `applied_at`) |
| What the first `migrate.py` run does to a Beta 6 database | Creates `schema_version`; applies step 1 ("Schema as created by inLUMEN 1.0.0"): creates the tables of the 18 and their indexes that do not exist yet, with `CREATE TABLE IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS`, and adds its row. No column and no row is changed |
| Tested in CI | `backend/tests/test_schema_upgrade_integration.py`: a database built from the frozen Beta 6 schema, upgraded, equals a new database |
| Not covered by the version | The six tables of the runner and the code generation service, and the graphs in Neo4j |
| Database newer than the code (after a rollback) | `migrate.py` prints a warning, applies nothing and exits with 0 |

## Upgrade from Beta 6

An in-place upgrade from Beta 6 is the supported path for this candidate
(Decision 3 of the [stable plan](../../stable-release-plan.md#decisions-for-roberto));
the check below was made once, with the limits it states. Follow the
[upgrade guide](../../upgrade.md): back up, review the settings
(`CORS_ALLOWED_ORIGINS` with authentication, `INLUMEN_RUN_TOOL_NETWORK`),
update and start, check the schema version and the data.

What changes for a Beta 6 installation:

- Packages generated with Beta 6 stay current (artifact contract v4).
  Packages from Beta 5 or earlier must still be regenerated.
- Generated code that the code generator checks runs as a user without root
  rights, with a read-only root file system.
- Bundle import is new; it reads manifests `@1` to `@3` and refuses other versions.
- Server errors carry a fixed message and a request reference.
- The backend logs to stderr through Python logging, where it printed to
  stdout before.

## Result of the upgrade check

Observed on 29 November 2026 and recorded in the verification record of this
release (`verification.md` in this folder, check 1). The code checked was the
integration branch at `a802f3c`, and the guide followed was the
[upgrade guide](../../upgrade.md) of this release.

**Scope and limits.** One Beta 6 installation, built from the tag
`v1.0.0-beta.6`, on one machine (macOS, arm64, Docker Engine 29.8.0). Local
mode (`AUTH_ENABLED=false`): one workspace, no Keycloak. The development
Compose file, with Neo4j and MinIO on named volumes. Not checked: several
workspaces, Keycloak login, the production file with its `migrate` service
and `backup_vm.sh`, x86-64 hosts, the deployed instance.

| Item | Result |
|---|---|
| State before the upgrade | Created through the HTTP API of Beta 6: a design with 5 steps and 4 connections, 5 attached files, a node secret, a model configuration with a fake key, a saved version, a reusable pipeline, an installed example plugin, and one run without a model |
| `migrate.py --pending` before, then `migrate.py` | Exit 3 ("steps pending: 1"), then exit 0 with "steps applied: 1"; a second run applied nothing |
| `schema_version` after the upgrade | One row: `1`, "Schema as created by inLUMEN 1.0.0" |
| Designs, versions, reusable pipeline, plugins, run history | Equal to the state before the upgrade (counts and checksums) |
| Attached files and node secrets | The 5 files have the same SHA-256; the secret decrypts (a run wrote the expected hash) |
| Model configuration listed | Yes, with `has_api_key: true` |
| Project JSON exported again | Identical except `project.exported_at` |
| A run after the upgrade | Succeeded, same outputs as on Beta 6 |
| Bundle export and import of an old design | The tested snapshot of the Beta 6 run (`inlumen.deployment-bundle@3`) imported, with code and data attached, and its run succeeded. Two defects were seen in this import (D1, D2); both are fixed in pull request #275, see the [release notes](release-notes.md#defects-found-on-the-candidate-and-fixed) |
| Logs of backend, runner and codegen | No error |
| Rollback to Beta 6 on the upgraded database | Beta 6 started; all data were equal; a version restore and a run with the secret worked; `schema_version` stays and Beta 6 does not read it |
| Deviations from the upgrade guide | The backup step did not name the bind mounts of the development Compose file and `backend/state/node-secrets.key`; no stop step; `verify` prints nothing; the guide still marked these rows as not checked. The guide is corrected |

## Rollback

- The code and the images can be set back; the data cannot. The database
  keeps schema version 1.
- An earlier 1.x release works on a newer 1.x database, because every step
  within 1.x only adds.
- Beta 6 does not read `schema_version`. In the check above, Beta 6 ran on
  the upgraded database with all data equal (local mode, development file).
- To go back to the data before the upgrade, restore the backup taken before
  it.
