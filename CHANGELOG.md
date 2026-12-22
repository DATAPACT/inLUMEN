# Changelog

The main changes of each tagged release, in short, from the release notes in
[`docs/releases/`](docs/releases/README.md). The full notes, the checks and
their limits are there. Numbers such as #170 are pull requests or issues on
GitHub.

## Unreleased

## 1.1.2 — 2026-12-22

A patch release. The library, the code generation service, the runner and
the frontend carry the version `1.1.2`. No change to the formats or the
public API listed in the [support policy](docs/support-policy.md). The
notes, with what was not verified, are in the
[release notes](docs/releases/v1.1.2/release-notes.md).

- **Server settings.** An invalid `INLUMEN_SECRET_ENCRYPTION_KEY` or MinIO
  endpoint is answered with a 500 and a fixed message. Before, some routes
  answered 422 with the text of the library error. The log names the setting
  (#356).
- **Dependencies.** Minor and patch updates of 20 frontend packages, most of
  them Radix (#351), of the frontend tools (#352), and of FastAPI, PyYAML and
  Ruff in the Python services (#350).
- **Known advisory.** Pillow 13.0.0 in the backend has the advisory
  CVE-2026-137940 (medium), without a fixed release. The dependency audit
  accepts it until 2027-01-31 (#354).

## 1.1.1 — 2026-12-21

A patch release. The library, the code generation service, the runner and
the frontend carry the version `1.1.1`. Nothing changes in the application,
the formats or the public API listed in the
[support policy](docs/support-policy.md); the changes are in how a release
is deployed and in the documentation. The notes, with what was not
verified, are in the [release notes](docs/releases/v1.1.1/release-notes.md).

- **Deployment.** A push to `main` starts one workflow, `Release`, which
  runs the tests, publishes the images and deploys the pushed commit, each
  step only after the one before it passed. Before, three workflows started
  each other; since `develop` became the default branch that chain no longer
  reached the deploy (#342, #344). A manual run of `Container images` on
  `main` publishes the images but no longer deploys; run `Deploy` with the
  commit afterwards.
- **Documentation.** The project description (`docs/README.md`) has the
  sections of the DATAPACT template again. Three sections that had been
  added at the top level are now sub-sections; no text was removed (#59).

## 1.1.0 — 2026-12-21

A minor release. The library, the code generation service, the runner and
the frontend carry the version `1.1.0`. No change to the formats or the
public API listed in the [support policy](docs/support-policy.md). The
changes marked "on `main` before this release" were merged to `main` and
deployed to the reference instance between 2026-12-04 and 2026-12-16, without
a version of their own; 1.1.0 is the first tag that contains them. The full
notes, with what was not verified, are in the
[release notes](docs/releases/v1.1.0/release-notes.md).

- **Editor look** (on `main` before this release, #323, #325). Both themes
  use one accent colour (teal). Pipeline nodes, port handles, the canvas and
  the minimap follow the theme. Node text is 11px or larger. The canvas has a
  dot grid; the dark canvas keeps its dark green. Labels are in sentence
  case, the sidebar tabs are text only, and the component list is compact.
  In the chat, Save, Export and Clear appear once there is a conversation.
- **Tour** (on `main` before this release, #329). The tour opens the Library,
  the Chat, the Inspector and the Run tab before it explains them, and puts
  the panels back when it closes.
- **Faster model downloads** (on `main` before this release, #317). The
  reviewed-model prefetch uses Xet, skips weights of frameworks the runtime
  does not load, and can use an optional `HF_TOKEN`. All workspaces share one
  reviewed-model store by default (`INLUMEN_MODEL_STORE_SCOPE=workspace`
  keeps one per workspace). The caches that Task code writes to are kept per
  workspace between runs (`INLUMEN_RUN_MODEL_CACHE=false` keeps them per
  job).
- **Pipeline activity** (on `main` before this release, #324). Short steps no
  longer go missing from Pipeline activity: runs started from inLUMEN turn
  off Dagster's log capture and its telemetry. Exported bundles are
  unchanged.
- **Frontend** (on `main` before this release, #323). `index.html` no longer
  loads the third-party script `gptengineer.js`, which nothing used.
- The frontend runs on React 19 (#332).
- The backend uses the neo4j driver 6 (#334).
- Dependency updates: 21 frontend production packages, among them the Radix
  packages (#328), 8 frontend development packages (#326), 3 Python packages
  of the code generation service and the runner (#327), and the nginx base
  image of the frontend (#331).
- The support policy says that a feature a user can see makes a release a
  minor one (#339).
- Not updated: TypeScript stays on 5.9, because `typescript-eslint` does not
  accept TypeScript 7 yet (#333).

## 1.0.2 — 2026-12-03

A patch release. The library, the code generation service, the runner and
the frontend carry the version `1.0.2`. No change to the formats or the
public API listed in the [support policy](docs/support-policy.md).

- **Artifact contracts.** JSON artifacts are checked against their schema also
  when `jsonschema` is not installed, with a built-in check of the common
  keywords.
- **Code generation.** Generated code follows the values a task states (split
  fractions, seeds, hyperparameters, counts) over the plan's defaults, uses
  standard library functions for standard operations, and writes tabular
  outputs in a deterministic row order. The classical ML plan no longer
  carries a default `test_size`, which generated code used even when the
  task stated another split.

## 1.0.1 — 2026-12-03

A patch release. The library, the code generation service, the runner and
the frontend carry the version `1.0.1`. No change to the formats or the
public API listed in the [support policy](docs/support-policy.md).

- **Code generation.** A task with several untyped output ports and no
  declared output artifacts gets one planned output per port. Before, every
  edge from the task read the same file and the sample run failed with
  "Bound artifacts collide" (#313).
- The tour builds an example pipeline on the real canvas, then lets the user
  try on a practice canvas that is not saved (#306).
- Frontend dependency updates: ESLint 10 (#309) and react-resizable-panels 4
  (#308).
- The editor no longer shows "Couldn't save" after the first chat proposal
  is applied on a new workspace. The saved graph now always names the Main
  version "Main", also before that version is stored, so writing the
  proposal's history no longer looks like an edit by another session
  (#299).
- Frontend dependency updates: next-themes 0.4, vite 8.4,
  eslint-plugin-react-refresh 0.5, lucide-react 1.x, sonner 2,
  @hookform/resolvers 7, globals 17, jsdom 31 and vitest 5. The browser tests
  start their two Vite dev servers with `--bypass-lock`, which Vite 8.4 needs
  to run them side by side. ESLint 10 and eslint-plugin-react-hooks 7 are not
  updated yet (#297).
- The backend uses the MinIO client `minio` 7.2.20 (was 7.1.17), the same
  version as the code generation service (#296).
- **Code generation.** When the sandbox base image is missing and its pull
  fails, the validation report names the image and the registry's error,
  instead of "No such image". A failed pull is tried once more (#294).
- **Runner.** Run records have a revision number. A save based on an older
  copy of a run no longer overwrites a newer one: the runner reads the run
  again and applies its change, or reports a conflict. Existing databases
  get the new column when the runner starts (#295).

## 1.0.0 — 2026-11-29

The first stable version. [Release notes](docs/releases/v1.0.0/release-notes.md),
[compatibility](docs/releases/v1.0.0/compatibility.md), and what was
[not verified](docs/releases/v1.0.0/release-notes.md#not-verified-in-this-release).
The library, the code generation service, the runner and the frontend carry
the version `1.0.0`; the backend has no version field. From this release on,
the [support and versioning policy](docs/support-policy.md) applies: semantic
versioning, the formats and the public API listed there are kept for all of
1.x, and security fixes are made for the latest 1.x release.

Changes since the release candidate:

- Version numbers set to 1.0.0; the library classifier is
  "Development Status :: 5 - Production/Stable".
- Documentation states 1.0.0 as the current release; release notes and a
  compatibility statement for 1.0.0.

The changes since Beta 6 are those of the release candidate below. They
include deletion of steps and connections by right click and with the Delete
key, and two new tour steps (#279), which were merged after the candidate's
release notes were written.

## 1.0.0 release candidate 1 (`v1.0.0-rc.1`) — 2026-11-29

The first release candidate of the stable version 1.0.0, tagged on
2026-11-29. [Release notes](docs/releases/v1.0.0-rc.1/release-notes.md),
[compatibility](docs/releases/v1.0.0-rc.1/compatibility.md). The library,
the code generation service and the runner carry the version `1.0.0rc1`, the
frontend `1.0.0-rc.1`; the backend has no version field.

Changes since Beta 6. The first part was merged to `main` and deployed to the
reference instance (from the [release plan](docs/release-plan.md)); the second
part is the work for the first stable release
([plan](docs/stable-release-plan.md)).

### Features merged since Beta 6

- **Design from a deployment artifact.** **Import** accepts an inLUMEN bundle
  ZIP (or its manifest) and an Argo workflow of any origin. Conditions,
  loops and nested templates of Argo are read. Task code, Source data and
  step parameters of a bundle are attached. No model is used (#220, #225, #228).
- **Design from code.** A ZIP of code is read by the design agent after the
  user agrees to the list of files that are sent; one model call (#221, #226).
  The input file of each Source is attached from the ZIP (#229).
- **Undo after an import.** The message after an import has an **Undo**
  button (#226).
- **Design agent.** An edit that is not valid alone is undone and explained
  without a repair round (#217, #231). Plain delete, clear and connect
  requests use one small model call; `INLUMEN_DESIGN_FAST_EDITS=0` turns this
  off (#218). The prompt of the full agent is shorter (#232).
- **First-use tour** of the workspace, started again from **Help** (#234).
- **Delete by right click.** A right click on a step or a connection opens a
  menu with **Delete**; the Delete key now works next to Backspace. The tour
  has two new steps, on adding a step by drag and drop (or Enter) and on
  deleting it (#279).
- **Plugins.** A pipeline run joins the Docker network named by
  `INLUMEN_RUN_TOOL_NETWORK` (default `inlumen_tools`) when it exists (#215).
- **Maintenance.** The code that passes files between steps in a bundle exists once (#219,
  #235); one CORS hook for the Flask applications (#233); settings shared by
  the two Compose files are in `docker-compose.base.yml` (#235).

### Work for the first stable release

- **Upgrade.** The database records its schema version in the table
  `schema_version`; `migrate.py` applies numbered steps and waits at most
  60 seconds for its locks. Step 1 is the schema of 1.0.0; on a Beta 6
  database it only adds missing tables and changes no data. CI upgrades a
  frozen Beta 6 schema and compares it with a new one. New
  [upgrade guide](docs/upgrade.md) and [rule for schema steps](docs/migrations/README.md) (#241).
- **Formats.** Frozen Project JSON files, a frozen OpenAPI document
  (`contracts/openapi-v1.json`) and tests that fail on an incompatible change.
  The new bundle import refuses a manifest version other than
  `inlumen.deployment-bundle@1` to `@3`.
  The rule for changes within Task package v1 is written down (#241).
- **Library.** `inlumen-agents` declares its public API (`__all__`, a test
  that pins names and signatures), ships `py.typed`, has a changelog, and is
  tested on Python 3.11 and 3.12 (#244, #237). See
  [its changelog](packages/agents/CHANGELOG.md).
- **Security.** Every route under `/api/admin/` needs the admin role, and a
  test checks the routes of all four applications. With authentication on, the
  backend refuses to start without `CORS_ALLOWED_ORIGINS`. Server errors no
  longer return the text of an exception. The design agent passes values to
  Neo4j as query parameters. Dependency updates for advisories in the three
  Python locks (#240, #242, #247, #265).
- **Sandbox.** Generated code checked during code generation runs as a user
  without root rights, with a read-only root file system, no capabilities and
  limits on processes and `/tmp`. `CODEGEN_SANDBOX_USER` sets the user (#261).
- **Errors.** Every error of the backend is answered in JSON with a request
  id. A failed server request shows a reference in the editor, which finds the
  request in the log. Failures that were only written to the console are
  shown. Reads stop after 30 seconds without an answer (#239, #240, #253).
- **Accessibility.** A library item can be added with the keyboard.
  Accessibility checks cover the dialogs and the tour; browser tests check the
  widths 1024 px and 768 px. The primary colour reaches a contrast of 4.5:1 in
  both themes, checked by a test (#239, #245, #255).
- **Deployment and CI.** The deploy puts the previous version back when the
  job is cancelled, has a time limit for each step, and creates the
  `inlumen_tools` network. It takes no backup, so that it stays short:
  backups stay weekly, and `scripts/backup_vm.sh` is run by hand before a
  risky migration. `migrate.py --pending` shows by hand whether a deploy
  will apply a schema step. Images of a release
  tag get the version as tag. The Python dependency audit blocks; actionlint
  and shellcheck block; ruff reports; Dependabot and CodeQL are set up
  (#237, #238, #260, #262, #263, #264).
- **Documentation.** Root README, requirements, user guide, format reference,
  upgrade guide, troubleshooting, contribution guide, this changelog, and the
  [support and versioning policy](docs/support-policy.md). Release records are
  in `docs/releases/` (#243, #246).
- **Code base.** The deployment export is split into modules; helper
  functions of the large frontend components are in their own modules;
  docstrings and comments in the backend, the library, the services and the
  frontend; dead code and `print()` calls removed; unused-code checks in the
  frontend (#248, #250, #251, #252, #253, #254, #256, #257, #258, #259).

## 1.0.0 Beta 6 — 2026-11-27

Typed data flow, run outputs and plugins.
[Notes](docs/releases/beta6/release-notes.md).

- Typed ports: a connection between different kinds of data is a validation
  error (#170).
- Parallel branches; Parallel Map closed by a Collect step (#170).
- A Source can carry several files as one directory artifact (#169).
- One artifact per output port: artifact contract v4 (#153). Packages from
  Beta 5 must be regenerated.
- Run outputs stored with the lineage of each step and shown in the
  application (#152, #154, #159); unchanged steps are reused and a failed run
  resumes from the failed step (#155).
- Argo Workflows bundle with image build, setup and submit scripts (#162, #164, #167).
- Portable Task packages: `main.py` and `inlumen.task.json` (#144).
- Plugins: third-party REST tools as Sources, Tasks or Destinations (#148,
  #156, #157, #160).
- The design agent and the code generator as the `inlumen-agents` library (#171).
- Images published to GHCR and the reference instance deployed on each merge
  (#176, #177); weekly restic backups (#180).
- An in-place upgrade from Beta 5 is not certified;
  see the [compatibility statement](docs/releases/beta6/compatibility.md).

## 1.0.0 Beta 5 — 2026-09-16

Runtime code exchange. [Notes](docs/releases/beta5/release-notes.md).

- **Download code ZIP** (**Library → Run → Runtime code**) gives the attached
  Task code as `pipeline-code.zip`, one folder per Task; the existing uploader
  reads it back.
- No change to the artifact schema.

## 1.0.0 Beta 4 — 2026-09-14

Guided configuration and generation metrics.
[Notes](docs/releases/beta4/release-notes.md).

- A detected environment variable can be added to a step's runtime parameters
  with one click in the Inspector.
- Background generation jobs keep their duration; job details show duration,
  queue time, cost and tokens.
- No change to the artifact contract.

## 1.0.0 Beta 3 — 2026-09-14

Reproducible prototype. [Notes](docs/releases/beta3/release-notes.md).

- A walkthrough with supplied code that runs without an LLM key.
- Separate workspaces for signed-in users, backed by PostgreSQL, Neo4j and MinIO.
- Reusable pipelines, one level deep, with a read-only viewer.
- Run results survive the checked restarts of the gateway and the runner.
- Fresh installation only; no upgrade from Beta 2 is certified.

## 1.0.0 Beta 2 — 2026-08-27

Native pipeline runs. [Notes](docs/releases/beta2/release-notes.md).

- Run the saved pipeline from the Run workspace with Dagster, in the
  background, and download the exact tested snapshot.
- Task code runs in one-off containers with limited resources, chosen by profile
  (`lightweight`, `standard`, `ml_cpu`).
- At most four runs waiting or running; further requests get HTTP 429.
- Formats: `inlumen.deployment-bundle@2`, `inlumen.run-spec@3`,
  `inlumen.artifact-contract@3`, `inlumen.run-result@1`.

## 1.0.0 Beta 1 — 2026-08-27

First beta. Its notes are on the
[GitHub release page](https://github.com/DATAPACT/inLUMEN/releases/tag/v1.0.0-beta.1).
