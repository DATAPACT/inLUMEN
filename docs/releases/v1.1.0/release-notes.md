# inLUMEN 1.1.0 (`v1.1.0`)

Released on 2026-12-21. A minor release after 1.0.2 (2026-12-03).

1.1.0 has two parts:

- **Changes that were already on `main`.** Between 2026-12-04 and 2026-12-16,
  five pull requests were merged to `main` and deployed to the reference
  instance without a version of their own. 1.1.0 is the first tag that
  contains them. From this release on, `main` only receives releases and
  hotfixes, and each one gets a tag (see [`CLAUDE.md`](../../../CLAUDE.md)).
- **Changes from `develop`.** React 19, the neo4j driver 6 and dependency
  updates.

It is a minor release, not a patch release, because the editor looks
different and there are new settings. No format and no public API changes.
What 1.x keeps stable is in the
[support and versioning policy](../../support-policy.md). Read the section
[Not verified in this release](#not-verified-in-this-release) before you
install or upgrade.

Versions: inLUMEN `v1.1.0`; Python packages `inlumen-agents`,
`inlumen-codegen-service` and `inlumen-runner-service` `1.1.0`; frontend
`1.1.0`; the backend has no version field. Formats, unchanged since 1.0.0:
Project JSON `inlumen.project@2`, artifact contract `@4`, bundle manifest
`@3`, run spec `@4`, Task package version 1, public API `/api/v1`, database
schema version 1.

## What 1.1.0 contains compared with 1.0.2

### Already on `main` before this release

- **Editor look** (#323, #325).
  - Both themes use one accent colour (teal); the dark theme used violet
    before.
  - Pipeline nodes, port handles, the canvas and the minimap follow the
    theme. Node text is 11px or larger (was 8 to 9px).
  - The canvas has a dot grid instead of a line grid. The dark canvas keeps
    its dark green.
  - Labels are in sentence case. The sidebar tabs are text only. The
    component list shows one-line descriptions, with the full text as a
    tooltip.
  - "Clear all" is an icon button at the end of the header.
  - Chat: Save, Export and Clear appear once there is a conversation; the
    keyboard hint is in the composer.
- **Tour** (#329). The tour opens the Library, the Chat, the Inspector and
  the Run tab before it explains them. The Inspector step runs on the
  practice canvas. The panels go back to how they were when the tour closes.
- **Faster model downloads** (#317).
  - Xet is on by default (`HF_HUB_DISABLE_XET=0`) in runs, the prefetch,
    exported Compose and Argo. Measured once on the reference VM: 7.1 MB/s
    instead of 1.4 MB/s for one model.
  - The prefetch skips weights of frameworks the runtime does not load
    (TensorFlow, Flax, Rust, TFLite, Core ML, `onnx/`, `openvino/`).
    `INLUMEN_MODEL_PREFETCH_ALL_FILES=1` downloads every file.
  - An optional `HF_TOKEN` is passed from the code generation service to the
    prefetch and to runs.
  - The prefetch runs in a fixed image, `inlumen-model-prefetch`.
  - The Hub and library caches that Task code writes to are kept per
    workspace between runs. `INLUMEN_RUN_MODEL_CACHE=false` keeps them per
    job.
- **Pipeline activity** (#324). Runs started from inLUMEN get a
  `dagster.yaml` that turns off Dagster's log capture and its telemetry.
  Before, events of short steps (Sources, Destinations, reused steps) were
  often lost. Exported bundles are unchanged.
- **Removed third-party script** (#323). `index.html` loaded
  `https://cdn.gpteng.co/gptengineer.js`, a leftover of the project template.
  Nothing used it.
- **Documentation.** The DataPACT end-of-year 2 documents were added to
  `docs/`.

### From `develop`

- **React 19** (#332, pull request #335). `react`, `react-dom` and their
  types are on 19.x. No code uses an API that React 19 removed.
- **neo4j driver 6** (#334, pull request #336). The backend uses `neo4j`
  6.4.1 (was 5.25.0). No code change was needed. Neo4j lists the 6.x drivers
  for a 5.26 server; the Neo4j server itself is not changed.
- **Dependency updates.** 21 frontend production packages, among them the
  Radix packages (#328); 8 frontend development packages (#326); 3 Python
  packages of the code generation service and the runner (#327); the nginx
  base image of the frontend (#331).
- **Browser tests** (#337). One accessibility test clicked a button by a
  name that two buttons have; it now looks inside the notifications region.
- **Support policy** (#339). A feature that a user can see makes a release a
  minor one, also when no format and no API changes.

### Not in this release

- TypeScript 7 (#333). `typescript-eslint` 8.76.0 does not accept it yet.
  TypeScript stays on 5.9.

## Upgrade notes

Follow the [upgrade guide](../../upgrade.md). There is no database migration
in this release. Two defaults differ from 1.0.2:

- **One reviewed-model store for all workspaces.** In 1.0.2 each workspace
  had its own store. Set `INLUMEN_MODEL_STORE_SCOPE=workspace` to keep one
  per workspace. Models that were fetched into a per-workspace store are
  fetched again into the shared store when they are next needed.
- **Xet is on** for model downloads. Set `HF_HUB_DISABLE_XET=1` to turn it
  off.

The new settings are described in `.env.example` and
`.env.production.example`.

## Not verified in this release

- **No release candidate and no verification record.** There is no
  `verification.md` and no compatibility statement for 1.1.0. The checks are
  the Test suite in CI on `develop` and on the release pull request.
- **Manual use.** Nobody used the running application with React 19, the
  updated Radix packages and the neo4j driver 6 before the release. The
  browser tests ran in Chromium only.
- **Upgrade from 1.0.2 with data.** Not tested as a separate step. The
  reference instance already ran the `main` changes listed above; it gets the
  `develop` changes with this release.
- **neo4j driver 6.** Checked by the backend tests and by the CI job "Graph
  transactions and workspace isolation" against `neo4j:5-community`. Not
  checked under load or with a long-running backend process.
- **Download speed.** The Xet figures are one measurement on the reference
  VM, not a benchmark.
- **`inlumen-agents` on PyPI.** 1.1.0 was not uploaded to PyPI when these
  notes were written. The library code is the same as in 1.0.2, which is on
  PyPI.
- What was not verified in 1.0.0 still applies; see the
  [release notes of 1.0.0](../v1.0.0/release-notes.md#not-verified-in-this-release).
