# Compatibility statement of `v1.0.0`

What inLUMEN 1.0.0 reads and writes, what it does to a Beta 6 installation,
and what a rollback keeps. Released on 2026-11-29. The rules for 1.x are in
the [support and versioning policy](../../support-policy.md); the steps are in
the [upgrade guide](../../upgrade.md). 1.0.0 reads and writes the same format
versions and has the same database schema version as the release candidate
`v1.0.0-rc.1`; the check of the upgrade was made on the candidate and is
recorded in its [compatibility statement](../v1.0.0-rc.1/compatibility.md#result-of-the-upgrade-check).

## What 1.0.0 reads and writes

| Format | Writes | Reads | Unknown version | Change since Beta 6 |
|---|---|---|---|---|
| Project JSON | `inlumen.project@2` | `@2`, and the older canvas export without a version | Refused with "Unsupported Project JSON schema version" | None |
| Artifact contract | `inlumen.artifact-contract@4` | `@4` with bundle manifest `@3`, `@3` with `@2` | Validation error that names the expected version | None |
| Bundle manifest | `inlumen.deployment-bundle@3` | `@1` to `@3` (import and validation) | Import: refused with a message that names the supported versions. Validation: error that lists them | Bundle import is new since Beta 6; validation is unchanged |
| Run spec | `inlumen.run-spec@4` | `@1` to `@4` (validation) | Validation error | None |
| Task package | version 1 | version 1; the older `data_contract` form with `inlumen.generic-node@2` | Validation error on `version` or on an unknown field | None; the rule for changes within v1 is written down |
| Plugin manifest | — | `inlumen.plugin@1` | Validation error | None |
| Public API | `/api/v1` (OpenAPI `info.version` 1.0.0) | — | — | Errors use the documented error form also for unknown paths and wrong methods; server errors carry a fixed message |
| Pipeline run record, run result | `inlumen.pipeline-run@1`, `inlumen.run-result@1` | `@1` | Runner: HTTP 422 | None |

Details and the place in the code of each rule:
[format reference](../../reference/formats.md).

Files written by Beta 6 (designs, bundles, Task packages) carry the same
versions and are read by 1.0.0. Files written by 1.0.0 carry the versions that
Beta 6 reads, so Beta 6 can open them; this was not tested.

## What 1.x keeps

Every format version in the "Writes" column above, the public API
`/api/v1`, the declared public API of `inlumen-agents` and the in-place upgrade
from one 1.x release to a later one are kept for all of 1.x. A minor release
may add a format version as long as the version above is still read. See the
[support and versioning policy](../../support-policy.md#stable-in-1x).

## Database

| Item | 1.0.0 |
|---|---|
| Schema version | 1, recorded in the table `schema_version` (`version`, `description`, `applied_at`) |
| What the first `migrate.py` run does to a Beta 6 database | Creates `schema_version`; applies step 1 ("Schema as created by inLUMEN 1.0.0"): creates those of the 18 backend tables and their indexes that do not exist yet, and adds its row. No column and no row is changed |
| What `migrate.py` does to a `v1.0.0-rc.1` database | Nothing: step 1 is already recorded |
| Tested in CI | `backend/tests/test_schema_upgrade_integration.py`: a database built from the frozen Beta 6 schema, upgraded, equals a new database |
| Not covered by the version | The six tables of the runner and the code generation service, and the graphs in Neo4j |
| Database newer than the code (after a rollback) | `migrate.py` prints a warning, applies nothing and exits with 0 |

## Upgrade from Beta 6

An in-place upgrade from Beta 6 is the supported path. Follow the
[upgrade guide](../../upgrade.md): back up (the deploy takes no backup), review
the settings (`CORS_ALLOWED_ORIGINS` with authentication,
`INLUMEN_RUN_TOOL_NETWORK`), update and start, check the schema version and the
data.

What changes for a Beta 6 installation:

- Packages generated with Beta 6 stay current (artifact contract v4).
  Packages from Beta 5 or earlier must still be regenerated.
- Generated code that the code generator checks runs as a user without root
  rights, with a read-only root file system.
- Bundle import is new; it reads manifests `@1` to `@3` and refuses other
  versions.
- A run is refused at start when a step declares a secret parameter without a
  stored value.
- Server errors carry a fixed message and a request reference.
- The backend logs to stderr through Python logging, where it printed to
  stdout before.

## Result of the upgrade check

The upgrade from Beta 6 was checked once, on the candidate, on 29 November
2026: all data were equal after the upgrade, and a rollback to Beta 6 on the
upgraded database worked. Limits: local mode, one workspace, no Keycloak, the
development Compose file, one machine (macOS, arm64). The production Compose
file with its `migrate` service, several workspaces and Keycloak login were
not checked. The full result is in the
[candidate's compatibility statement](../v1.0.0-rc.1/compatibility.md#result-of-the-upgrade-check)
and its [verification record](../v1.0.0-rc.1/verification.md). It was not
repeated on 1.0.0.

## Rollback

- The code and the images can be set back; the data cannot. The database
  keeps schema version 1.
- An earlier 1.x release works on a newer 1.x database, because every step
  within 1.x only adds.
- Beta 6 does not read `schema_version`. In the check on the candidate, Beta 6
  ran on the upgraded database with all data equal (local mode, development
  file).
- To go back to the data before the upgrade, restore the backup taken before
  it.
