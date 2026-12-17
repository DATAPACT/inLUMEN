# Repository structure

What each folder holds, where tests live, which files are copies, and where a
new file goes. Each folder has one purpose; a file that does not fit the
purpose of its folder belongs somewhere else. The section
[Moves](#moves) lists the changes to this layout that were made for 1.0.0 and
those planned after it.

## Top-level folders

Each top-level folder is one deployable unit or one kind of material. The
Dockerfiles, the Compose files and the CI paths depend on these names.

| Folder | Purpose |
|---|---|
| `backend/` | The gateway API (Flask): pipeline graph, files, chat, deployment artifacts, runs, settings. The only service the browser calls. |
| `frontend/` | The web application (React, Vite, Tailwind CSS). |
| `codegen/` | The code generation service (FastAPI). It wraps `inlumen.codegen`, validates generated packages and deployment bundles, and runs generated code in Docker. |
| `runner/` | The pipeline runner service (FastAPI). It runs saved pipelines in the background with Dagster. |
| `packages/agents/` | The `inlumen-agents` Python library: the pipeline design agent (`inlumen.design`), the code generator (`inlumen.codegen`) and the shared contracts (`inlumen.contracts`). The backend and the code generation service install it. On PyPI only development builds are published (latest `1.0.0b6.dev6`); the version in `packages/agents/pyproject.toml`, `1.0.0`, is not published; install it from the tag `v1.0.0`. |
| `shared/` | Small Python modules used by more than one service. They are copied into the services; see [Copies made by `scripts/sync_shared.py`](#copies-made-by-scriptssync_sharedpy). |
| `contracts/` | Published JSON schemas and examples, one folder per contract version; see [Contract folders](#contract-folders). |
| `examples/` | Example pipelines, Task packages and plugin definitions used by the documentation, the development stack and the tests. |
| `evals/` | Evaluation material, one folder per evaluation (`design-edits`, `pipeline-intents`). See [`evals/README.md`](../evals/README.md). |
| `scripts/` | Operations and CI tooling: tests, backups, deployment, checks. See [`scripts/README.md`](../scripts/README.md). |
| `docs/` | Documentation. See the [documentation index](./index.md). Release records are in [`docs/releases/`](./releases/README.md), one folder per release. |
| `.github/` | CI workflows (`workflows/`: tests, container images, deployment, CodeQL, a manual stress test), the configuration of Dependabot (`dependabot.yml`) and of the workflow linter (`actionlint.yaml`), and the advisories that the Python dependency audit accepts until a date (`pip-audit-accepted.txt`). |

## Inside `backend/`

The entry points and the helpers that every area uses stay at the root of
`backend/`; everything else is in a package named after its area. Modules are
imported by their full path, for example `from graph.neo4j_api import ...`.

| Folder | Contents |
|---|---|
| root | `inlumen_api.py` (the gateway application and entry point), `public_api.py` (`/api/v1`), `analytics_api.py`, `migrate.py` (applies the database schema steps) and `schema_migrations.py` (the numbered steps and the table `schema_version`; see [Migrations](migrations/README.md)), `dev_runner.py`, and shared helpers (`runtime_config.py`, `flask_setup.py` with the logging set-up, the request id and the JSON error answers, `async_runtime.py`, `local_api_client.py`, `run_artifact_names.py`, which is a copy) |
| `auth/` | Authentication middleware, permissions and encrypted node secrets |
| `chat/` | Chat routes, chat state and stored conversations |
| `export/` | Deployment artifacts (Dagster bundle, run spec, Dockerfiles), the Argo bundle, runtimes, Task packages, and design from an artifact or from code; see [Inside `backend/export/`](#inside-backendexport) |
| `generators/` | The registry of per-node runtime generators and its routes |
| `graph/` | The Neo4j API, the graph client, graph documents and graph revisions |
| `llm/` | LLM configuration, stored credentials and the application-wide LLM settings |
| `node_definitions/` | The route that serves node definitions to the browser |
| `pipeline_agent/` | Wiring of the design agent of `inlumen-agents` into the backend: the agent team, its tools, the Neo4j graph store, cancellation |
| `plugins/` | Plugin store, routes, run-time adapter, and the bundled plugin definitions (`plugins/manifests/`) |
| `provenance/` | Provenance records (PROV-O) and reports |
| `runs/` | Clients of the runner and the code generation service, run outputs and their previews |
| `storage/` | MinIO access, the object API and file validation |
| `workspaces/` | Workspace records, storage scoping and queries |
| `tests/` | All backend tests, in one folder, with test data in `tests/fixtures/` |

### Inside `backend/export/`

The deployment export was one file of about 5,400 lines. For 1.0.0 it was
split into the modules below without a change of behaviour: the bundles built
for nine test designs are the same, byte for byte, before and after the split.
`deployment_artifacts.py` imports back every name it defined before, so the
old import paths still work.

| Module | Contents |
|---|---|
| `deployment_artifacts.py` | Entry module of the deployment export: assembles and zips a bundle, and re-exports the names of the modules below |
| `artifact_templates.py` | Constants and fixed text of the export, for example the artifact contract (`inlumen.artifact-contract@4`) |
| `bundle_common.py` | Helpers shared by all parts of the export: error type, YAML writer, bundle file record, payload readers |
| `pipeline_steps.py` | Steps and edges of a design, secrets, bindings, step order and the runtime contract of each step |
| `dockerfile_artifacts.py` | Dockerfiles of the steps: generation, validation and lookup |
| `step_requirements.py` | Python, model and system requirements of the steps |
| `dagster_project.py` | Dagster project files of a bundle, and the checks of the input files of the first steps |
| `argo_workflow.py` | The Argo workflow object and its YAML, and their validation |
| `argo_shared_runtime.py` | The shared Argo image, conflicts between step requirements, the Argo bundle plan and its helper files |
| `argo_bundle.py` | Helper files that make an exported Argo bundle self-contained |
| `run_spec.py` | The engine-neutral run specification (`run-spec.json`, `inlumen.run-spec@4`) |
| `deployment_agents.py` | The runtime package and Dockerfile of each step |
| `filesystem_handoff.py`, `filesystem_runtime.py`, `map_runtime.py`, `runtime_environment.py` | Code for the run time of a pipeline: hand-off of files between steps, Parallel Map, and the environment variables that a Task reads |
| `task_packages.py` | ZIP inspection and validation of Task packages (nothing is run) |
| `design_from_artifact.py` | A design built from an inLUMEN bundle or an Argo workflow, and the code files of a ZIP that the design agent reads for a design from code |

## Inside `frontend/src/`

| Folder | Contents |
|---|---|
| root | `main.tsx` (start), `App.tsx` (routes and providers), `index.css` (Tailwind theme) |
| `pages/` | The two routes: `Index.tsx` (the editor page, which holds the editor state) and `NotFound.tsx` |
| `components/` | React components that draw the interface, grouped by area (`chat/`, `flow/`, `nodes/` (step icons), `plugins/`, `properties/`, `runs/`, `settings/`, `sidebar/` (library groups), `subpipeline/`, `tutorial/` (the tour), `versions/`); top-level shell parts (`Sidebar.tsx`, `Toolbar.tsx`, `AccountMenu.tsx`, `ErrorBoundary.tsx`) and `libraryItemKeyboard.ts` (the keyboard props of a library item) |
| `components/ui/` | Generic interface elements (buttons, dialogs, menus) generated with shadcn/ui; no inLUMEN logic |
| `features/` | Logic and data without rendering, grouped by area (`chat/`, `deployment/`, `editor/` (panel layout, theme and preview preferences of the editor page), `flow/`, `nodes/`, `plugins/`, `runs/`, `tutorial/`) |
| `lib/` | Helpers used by every area: the authenticated `apiFetch` with its time limit for reads, the request reference in error messages (`errorReference.ts`), error text (`errorMessage.ts`), file downloads (`fileDownload.ts`, `useRevokeObjectUrlsOnUnmount.ts`), polling, workspace storage, session errors |
| `config/` | API base URL and authentication settings read from the build environment |
| `context/` | React contexts for the signed-in session |
| `assets/` | Static images bundled into the application |
| `test-utils/` | Helpers for unit tests only |

`themeContrast.test.ts` at the root checks the contrast of the text colours of
both themes in `index.css`.

### `components/` and `features/`

The rule, as the code follows it today:

- `features/<area>/` holds TypeScript modules that do not render: types, API
  clients (`chatbotService.ts`, `pluginApi.ts`, `pipelineRuns.ts`), state and
  hooks (`useConversationSync.ts`, `useTutorial.ts`), validation and conversion
  (`flowValidation.ts`, `projectIr.ts`), and the generated JSON copies. Its
  modules are `.ts` files. A test sits beside the module it tests; a test is
  `.test.tsx` when it renders a hook or a component to test it (for example
  `useConversationSync.test.tsx`, `viewportFit.test.tsx`).
- `components/<area>/` holds React components (`.tsx`) that draw part of the
  interface. A component gets its data from props, from a hook in `features/`
  or from a call into `features/`; it does not build API requests itself.
- The two folders use the same area names (`chat`, `flow`, `plugins`, `runs`),
  so the logic of an area and its drawing are easy to pair.

Files that break the rule today:

| File | What breaks the rule |
|---|---|
| `components/Sidebar.tsx` | Calls the API directly (Task package download, Dockerfile and bundle generation, pipeline overview) |
| `components/settings/ApplicationLLMSettings.tsx` | Calls the API directly |
| `pages/Index.tsx` | Calls the chat API directly |
| `components/versions/` | One folder for one file (`VersionsPanel.tsx`) |

The first three need an API client in `features/`; this is planned after
1.0.0 (see [Moves](#moves)).

## Inside `packages/agents/src/inlumen/`

| Folder | Contents |
|---|---|
| root | `llm_requests.py` (request settings that work across OpenAI-compatible providers) and `llm_autogen.py` (adapter for the AutoGen chat-client interface) |
| `contracts/` | The pipeline graph model: port types, Parallel Map scopes, the artifact runtime, the Task package contract, step types, node ports and definitions (`node_definitions/manifests/`), graph validation, subpipelines, plugins, Project JSON. Needs no optional extra |
| `design/` | The pipeline design agent (extra `design`) |
| `codegen/` | The code generator (extra `codegen`) |

## Where tests live

| Component | Tests | Command |
|---|---|---|
| Backend | `backend/tests/`, data in `backend/tests/fixtures/` | `python scripts/run_tests.py --component backend` |
| Agents library | `packages/agents/tests/` (tests that need only the library) | `python scripts/run_tests.py --component agents` |
| Code generation service | `codegen/tests/` | `python scripts/run_tests.py --component codegen` |
| Runner | `runner/tests/` | `python scripts/run_tests.py --component runner` |
| Frontend, unit | Beside the code: `name.test.ts` or `name.test.tsx` next to `name.ts` or `name.tsx` | `python scripts/run_tests.py --component frontend` (also runs lint, type check and build) |
| Frontend, browser | `frontend/e2e/` (Playwright; each spec answers the API requests itself, shared helpers are in `frontend/e2e/helpers/`) | `npm run test:e2e` in `frontend/` |
| Compose files | No test files; the configuration of both stacks is checked | `python scripts/run_tests.py --component compose` |
| Deployment and backup scripts | `scripts/tests/test_deploy_vm.sh` (runs `deploy_vm.sh` and `backup_vm.sh` against stand-in commands) | `python scripts/run_tests.py --component scripts` |

The load-test tool is in `frontend/loadtest/`, with its own tests in
`frontend/loadtest/tests/`. A test goes with the code it imports: a test that
needs only the library goes in `packages/agents/tests/`, not in a service.

## Copies made by `scripts/sync_shared.py`

Some files exist in more than one place because each service image is built
from its own folder. One file is the source; the others are copies. **Edit the
source, then run `python scripts/sync_shared.py`.** CI runs
`python scripts/sync_shared.py --check` and fails when a copy differs from its
source. The list is in `scripts/sync_shared.py`, lines 13-22:

| Source | Copies |
|---|---|
| `shared/run_artifact_names.py` | `backend/run_artifact_names.py`, `codegen/app/run_artifact_names.py` |
| `shared/request_diagnostics.py` | `runner/app/request_diagnostics.py`, `codegen/app/request_diagnostics.py` |
| `shared/leases.py` | `runner/app/leases.py`, `codegen/app/leases.py` |
| `packages/agents/src/inlumen/contracts/task_package_spec.json` | `frontend/src/features/flow/taskPackageGuide.generated.json` |
| `packages/agents/src/inlumen/contracts/port_types.json` | `frontend/src/features/flow/portTypes.generated.json` |
| `packages/agents/src/inlumen/contracts/node_definitions/manifests/core.json` | `frontend/src/features/nodes/registry/core.generated.json` |
| `packages/agents/src/inlumen/contracts/plugin-manifest.schema.json` | `contracts/plugin-manifest-v1/schema.json` |
| `backend/plugins/manifests/jsi-wikifier.plugin.json` | `contracts/plugin-manifest-v1/example.json` |

The same script also writes `contracts/task-package-v1/schema.json`,
`example.json` and `README.md` from `task_package_spec.json`. Do not edit any of
these copies or generated files by hand.

## Contract folders

- `contracts/v2`, `contracts/v3`, `contracts/v4`: the schemas of one version of
  the artifact contract (`inlumen.artifact-contract@N`) together with the
  formats that changed with it (run spec, deployment bundle, and others). The
  folder number is the artifact contract version. A new folder is added for a
  new version; an older folder is not changed. `contracts/v4` is the current
  one. The Project JSON schema (`project.schema.json`) is only in `contracts/v2`.
- `contracts/<name>-v<major>`: a contract with its own version line, for
  example `task-package-v1` and `plugin-manifest-v1`. These two folders are
  written by `scripts/sync_shared.py`, except
  `task-package-v1/COMPATIBILITY.md` (the rule for changes within version 1)
  and `task-package-v1/fixtures.json`.
- `contracts/openapi-v1.json`: a frozen copy of the OpenAPI document of the
  backend. `backend/tests/test_openapi_compatibility.py` fails when a route or
  field of `/api/v1` is removed or changed in an incompatible way.

## Files at the root

- `README.md`: the short entry page; `CHANGELOG.md`: the main changes of each release; `CONTRIBUTING.md`: how to set up, test and propose a change; `CLAUDE.md`: the workflow with issues, milestones, branches and releases; `SECURITY.md`: the security policy; `LICENSE`: Apache License 2.0.
- `docker-compose.yml` and `docker-compose-prod.yml`: the development and production stacks. The settings that both share are in `docker-compose.base.yml`, which each service takes with `extends`; that file is not started alone.
- `.env.example` and `.env.production.example`: templates for the two environment files.
- `requirements-test.txt`: installs the backend, the agents library and the code generation service for local test runs.
- `.editorconfig`, `.gitattributes` (line endings), `.gitignore`.

## Where a new file goes

- **A test** goes with the code it imports; see [Where tests live](#where-tests-live).
- **Frontend code**: drawing in `components/<area>/`, logic and data in `features/<area>/`, helpers for every area in `lib/`.
- **A script** that operates or checks the system goes in `scripts/`; a script that scores or runs an evaluation goes in `evals/<name>/scripts/`.
- **A guide** goes in `docs/` and gets a line in the [documentation index](./index.md); a release plan, release notes or a verification record goes in `docs/releases/<version>/`.
- **Run outputs, model files and local state** are not committed. The ignore rules cover `state/`, `outputs/`, `evals/*/results/` and `evals/*/models/`.

## Moves

The plan for the first stable release proposed the moves below. The top-level
folders stay as they are. Each move that is done was made in its own pull
request, without a change of behaviour.

| Move | Reason | State |
|---|---|---|
| Beta release plans, release notes, verification records and evidence → `docs/releases/<version>/` | Guides and release records are different kinds of pages | Done |
| `PaletteGroup` out of `Sidebar.tsx` into `components/sidebar/`, with its test | The test then lies beside its component | Done |
| Pure helper functions out of `FlowCanvas.tsx`, `PropertiesPanel.tsx`, `pages/Index.tsx` and `Sidebar.tsx` into modules in `features/` and `lib/` (for example `features/flow/graphHistory.ts`, `features/nodes/nodeParameters.ts`, `features/editor/editorPreferences.ts`, `lib/fileDownload.ts`) | Smaller files, no change to component logic | Done |
| `features/tutorial/Tutorial.tsx` → `components/tutorial/`, `features/nodes/registry/iconRegistry.tsx` → `components/nodes/` | Both draw, so they belong in `components/` | Done |
| `backend/export/deployment_artifacts.py` split along its parts, with re-exports so that importers keep their import path | The largest file (about 5,400 lines) | Done; see [Inside `backend/export/`](#inside-backendexport) |
| `docs/release-plan.md` and the plan for the stable release → `docs/releases/` | Same reason as the release records | Planned after 1.0.0 |
| API clients in `features/` for the direct API calls in `Sidebar.tsx`, `Index.tsx` and `ApplicationLLMSettings.tsx` | The rule for `components/` | Planned after 1.0.0 |
| `neo4j_api.py` helpers into their own modules, `inlumen_api.py` into blueprints, `FlowCanvas.tsx`, `pages/Index.tsx` and `PropertiesPanel.tsx` into hooks and smaller components | Large files; tests patch these modules, or only browser tests cover them | Planned after 1.0.0 |
| `backend/tests/*` → `backend/tests/<area>/` | About 80 test files in one folder | Optional, not planned |

Not advised: moving the helpers at the root of `backend/` into a `core/`
package (imports in about 70 modules and the start command of the image would
change), merging `components/` into `features/` (more than 100 imports), and
turning `shared/` into an installed package (it would change the build of
three images; each copy gets a note that it is a copy instead).
