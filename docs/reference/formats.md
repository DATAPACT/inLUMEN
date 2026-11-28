# File formats and API versions

The formats that inLUMEN writes and reads, where each schema is, which field
holds the version, and what a reader does with a version it does not know.
Read from the code on `main` at `104c00f`. The rules for changing a format and
the compatibility tests are proposed in PR #241, which adds
`docs/migrations/README.md` and `contracts/task-package-v1/COMPATIBILITY.md`;
the rows below say where that pull request changes the behaviour.

## Summary

| Format | Current version | Version field | Schema |
|---|---|---|---|
| Project JSON (design file, **JSON** button and **Import**) | `inlumen.project@2` | `schema_version` | [`contracts/v2/project.schema.json`](../../contracts/v2/project.schema.json) |
| Artifact contract (how a step hands files to the next) | `inlumen.artifact-contract@4` | `artifact_contract.schema_version` in the bundle manifest and the run spec | [`contracts/v4/artifact-contract.schema.json`](../../contracts/v4/artifact-contract.schema.json) |
| Bundle manifest (`bundle-manifest.json` in a Dagster or Argo bundle) | `inlumen.deployment-bundle@3` | `schema_version` | [`contracts/v4/deployment-bundle.schema.json`](../../contracts/v4/deployment-bundle.schema.json) |
| Run spec (`run-spec.json` in a bundle) | `inlumen.run-spec@4` | `schema_version` | [`contracts/v4/run-spec.schema.json`](../../contracts/v4/run-spec.schema.json) |
| Task package (`inlumen.task.json` beside `main.py`) | version 1 | `version` (the number `1`) | [`contracts/task-package-v1/schema.json`](../../contracts/task-package-v1/schema.json) |
| Plugin manifest | `inlumen.plugin@1` | `schema_version` | [`contracts/plugin-manifest-v1/schema.json`](../../contracts/plugin-manifest-v1/schema.json) |
| Public API | `/api/v1` | the path prefix; the OpenAPI document has `info.version` `1.0.0` | served at `/openapi.json` |
| Pipeline run record (runner API) | `inlumen.pipeline-run@1` | `schema_version` | [`contracts/v3/pipeline-run.schema.json`](../../contracts/v3/pipeline-run.schema.json) |
| Run result | `inlumen.run-result@1` | `schema_version` | [`contracts/v2/run-result.schema.json`](../../contracts/v2/run-result.schema.json) |

The folders `contracts/v2`, `v3` and `v4` are named after the artifact contract
version; see [Repository structure](../repository-structure.md#contract-folders).
Older folders are kept unchanged.

## Project JSON

- **Written by** the **JSON** button of the canvas (`frontend/src/features/flow/projectIr.ts`)
  and by the library (`inlumen.contracts.project_ir`, used by the design agent).
- **Read by** **Import** on the canvas (`projectDocumentToGraph` in
  `frontend/src/features/flow/projectIr.ts`).
- **Unknown version:** a file with `schema_version` other than
  `inlumen.project@2` is refused with the message "Unsupported Project JSON
  schema version: …". A file without `schema_version` is read as an older
  canvas export (a graph with `nodes` and `edges`); if it has neither, it is
  refused as "not an inLUMEN Project JSON document".
- A Project JSON file holds the design only: no attached files, no secret values.
- PR #241 adds frozen example files and a test that reads them.

## Artifact contract

- **Written by** the backend when it builds a bundle
  (`backend/export/deployment_artifacts.py`, `inlumen.artifact-contract@4`).
  Each step's own declaration uses `inlumen.generic-node@2`
  (`inlumen.contracts.artifact_runtime`).
- **Read by** the code generation service when it validates a bundle
  (`codegen/app/deployment_validation.py`).
- **Unknown version:** for bundle manifest `@3` the artifact contract must be
  `@4`, and for `@2` it must be `@3`; any other value is a validation error
  that names the expected version. A step whose package has no current
  declaration stops the export with "Artifact contract upgrade required" and
  asks for an `inlumen.task.json`. Earlier versions are described in
  [v2 to v3](../migrations/artifact-contract-v2-to-v3.md) and
  [v3 to v4](../migrations/artifact-contract-v3-to-v4.md).

## Bundle manifest and run spec

- **Written by** the backend for each Dagster bundle, Argo bundle and tested
  snapshot (`backend/export/deployment_artifacts.py`).
- **Read by**
  - the code generation service, which validates bundles: it accepts
    `inlumen.deployment-bundle@1` to `@3` and `inlumen.run-spec@1` to `@4`
    and reports any other version as an error that lists the supported ones
    (`SUPPORTED_BUNDLE_MANIFEST_VERSIONS`, `SUPPORTED_RUN_SPEC_VERSIONS`);
  - **Import** of an inLUMEN bundle (`backend/export/design_from_artifact.py`).
- **Unknown version on import:** on `main`, any `schema_version` that starts
  with `inlumen.deployment-bundle@` is read with the same rules, also a version
  newer than `@3`. PR #241 changes this: versions other than `@1` to `@3` are
  refused with a message that names the supported versions.
- An exported bundle runs outside inLUMEN; it does not check its own version
  when it starts.

## Task package

- **Written by** the code generator (the public manifest of each Task folder)
  and by users who write a package by hand ([Portable Task packages](../task-packages.md)).
- **Read by** the backend when a package is uploaded and when a bundle is
  built (`inlumen.contracts.task_package_contract`).
- **Unknown version:** the manifest is validated against the schema, where
  `version` must be the constant `1`; any other value is a validation error
  on the field `version`. A manifest with the older internal `data_contract`
  form is still accepted when it declares `inlumen.generic-node@2`, version 2.
- PR #241 adds `contracts/task-package-v1/COMPATIBILITY.md` with the rules for
  changes to version 1.

## Plugin manifest

- **Read by** the backend when a plugin is installed (`inlumen.contracts.plugin_manifest`).
- The schema fixes `schema_version` to `inlumen.plugin@1`. See [Plugins](../plugins.md).

## Public API (`/api/v1`) and its OpenAPI document

- **Routes:** twelve `GET`/`POST` routes under `/api/v1` for pipelines, versions,
  generated artifacts (of the current pipeline and of a saved version) and
  workflows (`backend/public_api.py`).
- **OpenAPI:** generated by the backend and served at `/openapi.json`, which
  needs the bearer token. The Swagger page at `/docs` (also `/swagger`) is
  served without a check; it asks for the token to load the document. `info.version` is `1.0.0`
  (`API_VERSION` in `backend/public_api.py`).
- **Versioning:** the version is the path. A new incompatible version would get
  a new prefix; there is no version header. The other routes that the frontend
  uses (for example `/api/graph/...`, `/simple_chat`) are internal and have no
  version.
- PR #241 adds a frozen copy of the OpenAPI document (`contracts/openapi-v1.json`)
  and a test that fails when a `/api/v1` route or field is removed.

## Pipeline run record and run result

- `inlumen.pipeline-run@1` is the request the backend sends to the runner. The
  runner declares the field as a fixed value (`runner/app/models.py`), so a
  request with another version is refused with HTTP 422.
- `inlumen.run-result@1` is written by the runner and by the backend into run
  results and downloaded bundles.
