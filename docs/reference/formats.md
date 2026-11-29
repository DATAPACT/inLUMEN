# File formats and API versions

The formats that inLUMEN writes and reads, where each schema is, which field
holds the version, and what a reader does with a version it does not know.
What 1.x keeps stable is listed in the
[support and versioning policy](../support-policy.md). The rule for the
database schema is in [Migrations](../migrations/README.md); the rule for
changes within Task package v1 is in
[`contracts/task-package-v1/COMPATIBILITY.md`](../../contracts/task-package-v1/COMPATIBILITY.md).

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
- **Compatibility test:** two frozen files,
  `frontend/src/features/flow/__fixtures__/project-v2.json` and
  `project-legacy.json` (the older form), are read by
  `projectIr.compatibility.test.ts`; `packages/agents/tests/test_project_json_compatibility.py`
  validates the `@2` file against the schema. Do not regenerate these files to
  make a test pass.

## Artifact contract

- **Written by** the backend when it builds a bundle (`inlumen.artifact-contract@4`,
  defined in `backend/export/artifact_templates.py`).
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
  snapshot (the manifest in `backend/export/deployment_artifacts.py`, the run
  spec in `backend/export/run_spec.py`).
- **Read by**
  - the code generation service, which validates bundles: it accepts
    `inlumen.deployment-bundle@1` to `@3` and `inlumen.run-spec@1` to `@4`
    and reports any other version as an error that lists the supported ones
    (`SUPPORTED_BUNDLE_MANIFEST_VERSIONS`, `SUPPORTED_RUN_SPEC_VERSIONS`);
  - **Import** of an inLUMEN bundle (`backend/export/design_from_artifact.py`).
- **Unknown version on import:** a manifest with a version other than
  `inlumen.deployment-bundle@1` to `@3` is refused with the message "The
  bundle manifest has version …, which this inLUMEN release cannot read",
  followed by the supported versions (`SUPPORTED_BUNDLE_VERSIONS` in
  `backend/export/design_from_artifact.py`).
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
- **Changes within version 1:** a later 1.x release may only add optional
  fields. Because the schema rejects unknown fields, an older 1.x refuses a
  package that uses a field added later
  ([`COMPATIBILITY.md`](../../contracts/task-package-v1/COMPATIBILITY.md)).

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
- **Compatibility test:** `contracts/openapi-v1.json` is a frozen copy of the
  OpenAPI document. `backend/tests/test_openapi_compatibility.py` compares the
  public part (`/api/v1/*`, `/health`, `/ready`, `/openapi.json`) with it and
  fails when a path, a method, a required parameter, a response code or a
  field disappears or changes type, or when a request gains a required
  parameter or field. Additions pass.
- **Errors:** an error under `/api/v1` has the documented form
  `{"error": {"code", "message"}}`; the request id is in the `X-Request-ID`
  header. A server error (status 500 or higher) carries a fixed message; the
  cause is only in the server log ([Troubleshooting](../troubleshooting.md#find-a-failed-request-in-the-log)).

## Pipeline run record and run result

- `inlumen.pipeline-run@1` is the request the backend sends to the runner. The
  runner declares the field as a fixed value (`runner/app/models.py`), so a
  request with another version is refused with HTTP 422.
- `inlumen.run-result@1` is written by the runner and by the backend into run
  results and downloaded bundles.
