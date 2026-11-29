# Plan for the first stable release (1.0.0)

Written 2026-11-28 against `main` at `104c00f`; states last updated 2026-11-29 after five rounds of work and the first merges. This page defines what
"stable" means for inLUMEN as criteria that can be checked, records the gap
for each criterion with its evidence, and lists the work that closes the gaps.
On 2026-11-28 Roberto delegated the open decisions to the orchestrating agent
(Claude Fable 5.2); they are recorded under [Decisions](#decisions) and can be
changed by him at any time. The [release plan](release-plan.md), written as the plan for the next beta,
is kept as history.

Nothing on this page was merged, tagged or published by writing it. Every
merge to `main` is deployed, so each pull request below waits for Roberto.

## State on 2026-11-29, evening: everything merged, candidate tagged

- All pull requests of this plan are merged into `main` and deployed, each
  after its tests, its image build and its deployment succeeded: #236 to #270
  (without the Dependabot ones), #275, #277, #278, and #279 (deletion of steps
  and connections by right click and with the Delete key, two tour steps for
  drag and drop and deletion, asked by Roberto on the same day).
- `v1.0.0-rc.1` is tagged on `7a5f653` and published as a pre-release; the
  release images carry the tag.
- Pull request #281 sets the versions to 1.0.0; the tag `v1.0.0` follows its
  merge. Roberto decided to release without the checks on the VM.
- Decision 9 changed: the deployment takes no backup.
- Checks made from outside the VM instead of on it: after the upgrade of
  pyjwt (#242) and after every later merge, a request with an invalid token
  was answered with 401, which shows that the backend still fetches the
  signing keys; the weekly backup of 2026-11-29 03:01 UTC existed before
  #241 was merged; no network `inlumen_tools` existed before #263.
- The code-scanning API lists no open alert on `main`.

Not verified, and stated in the release notes of 1.0.0: the candidate checks ran in
local mode with one workspace; no Argo bundle on a cluster; no restore drill;
no backup copy outside the VM; no screen-reader test; no user acceptance; no
ServiceCraftBench run and no measurement of the deployment success rate; the
candidate was public for less than a day. `inlumen-agents` 1.0.0 was published
on PyPI after the release, on 2026-11-29, built from the tag `v1.0.0`.
Dependabot pull requests #271, #273, #274 and #280 were open at that time
(handled after the release, see above). The sections below describe the state before these merges
where they say "held" or "open".

## State after the release (2026-11-29, late evening)

- `v1.0.0` is tagged and published as the first stable release; its release
  images carry the tag. `inlumen-agents` 1.0.0 is on PyPI, built from the tag
  and checked by an installation in a clean environment.
- After the release: base images updated (#271); patch and minor dependency
  updates of the frontend (#284) and of the services (#286), no major
  version; two tests that failed by chance made independent of timing and of
  a missing Docker image (#283, #285); Dependabot groups limited to patch and
  minor updates, major updates one by one (#288). The test suite still takes
  about 2 minutes.
- Follow-ups are recorded as issues: #294 (misleading error when the base
  image cannot be pulled), #295 (run record saved without a version check,
  relevant with more than one runner replica), #296 (two small CI points),
  #297 (major dependency updates for 1.1).
- Still not verified: the list in the next section, without the PyPI point.
- Real-model run, done on 2026-11-29 after the release: one small pipeline
  designed and generated with `openai/gpt-oss-120b` on the code of `v1.0.0`
  passed the validation in the sandbox as user `65532:65532` and ran to the
  end (`docs/releases/v1.0.0/real-model-run.md`). One pipeline, one machine;
  not a success rate. It showed a save conflict in the editor (#299).
- Issue round, 2026-11-29, all merged and deployed: #301 closes #296 (the
  PostgreSQL job also checks the service locks, about 3 s more; backend on
  minio 7.2.20); #302 replaces Dependabot #292 and #293 and makes six of the
  major updates of #297; #303 closes #299 (the saved graph names the Main
  version from the first read, so applying a chat proposal on a new workspace
  saves without a conflict); #304 closes #294 (a failed image pull is reported
  with its real reason) and #295 (run records are saved with a revision
  check). Open: #297, with ESLint 10 (blocked by `eslint-plugin-jsx-a11y`),
  eslint-plugin-react-hooks 7 (39 findings), React 19,
  react-resizable-panels 4, TypeScript 7 and the neo4j driver 6. Not
  verified: a real failed pull from a registry, two runner replicas, and the
  fix of #299 with a real model or in a browser.

## How to read the state

| State | Meaning |
|---|---|
| Met | Checked on `main`; the evidence is named |
| PR open | A pull request closes the gap. It was reviewed by a separate agent, the findings were fixed, and its checks pass. It is not merged |
| Planned | Work is defined and not started |
| In progress | A worker has started; no pull request is ready yet |
| Decision | Cannot start, or cannot be closed, before a decision by Roberto |
| VM / Roberto | Needs the deployed instance, his account or his data |
| Known limit | Not changed for 1.0.0; to be stated in the release notes |
| Optional | Would help; 1.0.0 does not depend on it |

## Words used on this page

- **WS1 to WS10**: the workstreams, listed under [Workstreams](#workstreams).
- **VM**: the virtual machine that runs the deployed instance.
- **CORS**: the browser rule that decides which web origins may call the API.
- **JWKS**: the address where the backend fetches Keycloak's signing keys.
- **SBOM**: a list of the software inside a container image.
- **restic**: the backup tool used on the VM.
- **`ast`**: Python's syntax tree module; used to prove that a change touched only comments.
- **KPI, SUS**: the project's target figures in the README; SUS is a usability score from a questionnaire.
- **ServiceCraftBench**: the benchmark dataset of pipeline cases; nothing is tuned on it.
- **#205, #92, #194, #195**: closed issues (clean-up, tour, invalid edits, cost of small edits); what is left of each is in the [release plan](release-plan.md).

## Definition of stable

A release is called stable when the eleven criteria below hold. Each has
checks that a person or CI can run.

| # | Criterion | Checks |
|---|---|---|
| S1 | **Upgrade.** An installation of the last beta and of any 1.x can be upgraded in place and keeps its data | The database records its schema version. CI upgrades a Beta 6 schema and compares it with a fresh one. An upgrade guide exists. One upgrade of a full installation with realistic data is recorded |
| S2 | **Formats.** Files written by 1.0 are read by every 1.x | Project JSON, bundle manifest, Task package and `/api/v1` each have a version rule, a frozen example in the repository and a test that fails on an incompatible change. A file with an unknown version is refused with a clear message |
| S3 | **Library.** `inlumen-agents` has a defined public API | Public names are declared and tested, the package is typed, has a changelog and a stability statement, is tested on every declared Python version, and 1.0.0 is on PyPI |
| S4 | **Security.** Access is refused by default and dependencies are audited | A test proves that every route is protected. No unsafe default in production mode. No internal error text in responses. Python and JavaScript dependencies are audited in CI. The security policy names the supported versions |
| S5 | **Tests of the main flows.** Design, import, code generation, bundle and run are tested | Each flow has a browser test. Tests that exist run in CI. One generated pipeline is designed, run and exported on the candidate with the full stack, locally and on the deployed instance |
| S6 | **Accessibility and screen width.** The main flows work with the keyboard | Every step of the main flows can be done without a pointer. Automated accessibility checks cover the editor and the dialogs. The smallest supported width is stated and tested |
| S7 | **Error handling.** A failure is shown to the user and logged with a request id | Every API answers errors as JSON. No failed save is silent. Requests have a time limit |
| S8 | **Documentation and installation.** A new user can install and use the release from the documentation alone | Entry page, requirements, user guide for the main flows, format reference, upgrade guide, troubleshooting, changelog, support and versioning policy. No statement that contradicts the code. No "prerelease" wording. The installation was followed once by hand |
| S9 | **Deployment and backup.** A release can be deployed, rolled back and restored | A restore from the backup was carried out and recorded. A backup is taken before a migration. Images of a release can be identified by its version |
| S10 | **Code base.** The repository is organised and explained | One documented folder structure; code moved to it in small pull requests without behaviour change. Modules and public functions say what they are for. No known dead code; duplication and file size reduced as decided |
| S11 | **Release checks.** The gates of the beta releases pass on the candidate | Regression suites, deterministic quickstart, Argo bundle on a local cluster, source archive, user acceptance |

## Gap for each criterion

Evidence was read on `104c00f` by five assessment agents on 2026-11-28
(read-only; nothing was run against the deployed instance). Line numbers refer
to that commit.

### S1 Upgrade

| Gap | Evidence | State |
|---|---|---|
| The database has no schema version and no way to change an existing table. Tables are created with `CREATE TABLE IF NOT EXISTS`; no `ALTER TABLE` exists outside tests | `backend/migrate.py:17-25`, `backend/workspaces/workspace_store.py:95-135` | PR open: #241 (`schema_version` table, numbered steps, 60 s lock limit; a database newer than the code gives a warning, so a rollback can start) |
| Tables created on first use, not by the migration. The record lists six; #241 found that in production only `installed_plugins` is created on first use | `docs/releases/beta6/compatibility.md:33` | PR open: #241 (the migration creates all 18 tables) |
| The Beta 5 → Beta 6 schema check was done once by hand; no test repeats it | `docs/releases/beta6/evidence/beta6-2026-11-26/compatibility.json` | PR open: #241 |
| Stored graphs in Neo4j carry no format version; one unversioned repair step runs without a direct test | `backend/graph/neo4j_api.py:184`, `:200-215` | PR open: #241 (test only). A graph format version is proposed in that pull request, not built |
| The runner and the code generation service create six tables in the same database that the schema version does not cover | #241, `docs/migrations/README.md` | Known limit, written down in #241 |
| No release certified an in-place upgrade. Not checked: attached files, node secrets, model settings, reusable pipelines, run history, an authenticated installation with several workspaces, a full stack | `docs/releases/beta6/compatibility.md:3-6`, `:45-50` | Decision 3, then Planned (WS8) |
| No upgrade guide | no such file | PR open: #246 (`docs/upgrade.md`; it marks each step as checked or not checked) |

### S2 Formats

| Gap | Evidence | State |
|---|---|---|
| Project JSON (`inlumen.project@2`): no test validates an exported document against `contracts/v2/project.schema.json`; no saved document is frozen as a fixture. An unknown version is refused (tested) | `frontend/src/features/flow/projectIr.ts:19`, `:183-207`; `projectIr.test.ts:14,56,73` | PR open: #241 |
| The shipped example is in the older format without a version | `examples/order-summary/pipeline.json` | Known limit: reported in #241 and unchanged, because the quickstart check depends on it. To convert in WS8 |
| Bundle import accepts any manifest version that starts with `inlumen.deployment-bundle@` | `backend/export/design_from_artifact.py:36,141` | PR open: #241 |
| `/api/v1` has an OpenAPI document, but nothing fails when an operation changes | `backend/public_api.py:132`, `:1036` | PR open: #241 |
| Task package v1 rejects unknown fields; the rule for adding fields in 1.x is not written | `contracts/task-package-v1/schema.json` | PR open: #241 |
| No written statement of what 1.x keeps stable. About 119 internal routes used by the frontend are not versioned; this is acceptable only if stated | `backend/graph/neo4j_api.py:2550` (example) | Decision 2. Draft in #246 (`docs/support-policy.md`, marked as not agreed) |

### S3 Library

| Gap | Evidence | State |
|---|---|---|
| No declared public API: no `__all__`, empty package `__init__` files; no test of the public names | `packages/agents/src/inlumen/__init__.py` | PR open: #244 (`__all__` in 26 modules, 23 of them new; a test pins the names and the entry-point signatures) |
| No `py.typed`, no changelog, no stability or deprecation statement | `packages/agents/` | PR open: #244. The stability section is a proposal until Decision 2 |
| Declared for Python 3.11 and 3.12, tested on 3.11 only | `packages/agents/pyproject.toml:13-14`, `.github/workflows/test-suite.yml:93-108` | PR open: #237 (both versions block) |
| No lock file; `docker`, `httpx`, `pydantic` and `packaging` have no upper bound | `packages/agents/pyproject.toml:19-37` | PR open: #244 adds `pydantic<3`. No lock file for the library; its resolved environment is audited in #237 |
| Classifier "4 - Beta"; version 1.0.0b6; the latest version on PyPI is 1.0.0b6.dev6 | `packages/agents/pyproject.toml:4,10`; `docs/release-plan.md:16` | Roberto (publication); version change in WS8 |

### S4 Security

Checked and correct: authentication is enforced in production, workspaces are
isolated, uploads and archives are limited and never extracted to disk, stored
keys are encrypted, and generated code runs without network, with a read-only
root and without capabilities. `npm audit` reports no advisory.

| Gap | Evidence | State |
|---|---|---|
| The admin check is a fixed list of paths; a new admin route could be forgotten. No test walks all routes | `backend/auth_middleware.py:279` | PR open: #240 (prefix rule for `/api/admin/`; a test walks the routes of the four applications) |
| CORS allows every origin when `CORS_ALLOWED_ORIGINS` is unset (production sets it) | `backend/runtime_config.py:50` | PR open: #240 (with authentication on, the backend refuses to start without the setting) |
| About 63 responses return the text of an exception, some with status 500 | `backend/analytics_api.py:277,301` | PR open: #240 (61 places changed; 44 messages written for the user are kept; rejections of the code generation service keep their status and text) |
| No audit of Python dependencies in CI; `pip-audit` was not run in the assessment | `.github/workflows/test-suite.yml` | PR open: #237 (report only). It found advisories with a fix in 9 backend packages, 2 of the code generation service and 1 of the runner. PR open: #242 and #247 raise them; after both, the three locks have no known advisory and the audit can block |
| No Python lint, no workflow lint, no check of the deployment scripts | `scripts/run_tests.py`, `.github/actionlint.yaml` | PR open: #237 (actionlint and shellcheck block and are clean; ruff reports 15 findings) |
| No automatic dependency updates, no code scanning, no image scan or SBOM | `.github/` | Decision 8: #238 holds Dependabot and CodeQL. Image scan and SBOM: proposal in #237, not built |
| The sandbox container runs as the image's default user; the container that installs packages has network, capabilities and a writable root | `packages/agents` / `codegen` `sandbox.py:949-962`, `:1211-1230` | Planned (WS9), after a check that generated pipelines still run |
| The code generation service holds the Docker socket; internal traffic is plain HTTP behind the proxy | `docker-compose-prod.yml:128,144`; accepted in `docs/production-multi-user.md:192-197` | Known limit, to be stated in the support scope (Decision 2) |
| The security policy says "prototype prerelease" and names no supported version | `SECURITY.md:14-16` | Text prepared in the body of #246; applied after Decision 2 |
| Secret scanning, push protection and branch protection are repository settings | not inspected | Roberto |

### S5 Tests of the main flows

Counted in the source on `main` (`def test_` and `it(`): 550 backend, 200
library, 154 code generation, 33 runner and 270 frontend unit tests, and 35
browser tests in 14 files. The test runner reports more (645 backend, 352
library, 198 code generation), because it also counts parametrised cases. No test is skipped or
marked as expected to fail. All browser tests use a stand-in API.

| Gap | Evidence | State |
|---|---|---|
| No browser test for: design import (bundle, Argo, code ZIP), undo after import, bundle download, run outputs, resume, plugins, a 5xx answer | `frontend/e2e/`; undo at `FlowCanvas.tsx:1293` has no test | PR open: #245 |
| Six tests never run in CI because no job sets their variable (authenticated files and versions, input staging, artifact runtime, deployment validation) | `backend/tests/test_authenticated_file_workflow.py:25` and four more | PR open: #237 (three now run and pass; three stay off: the artifact runtime test and two deployment-validation tests, which need a Dagster image) |
| Coverage is not measured | no configuration | PR open: #237. Measured: backend 67%, code generation 75%, runner 88%, library 70%. The frontend needs a coverage package first |
| No automated test runs the full stack; `scripts/verify_quickstart.py` is run by hand | `docs/release-plan.md:105` | Planned (WS8): run on the candidate; a CI job is proposed after 1.0 |
| The generated-pipeline check was never done on the deployed instance | `docs/releases/beta6/verification.md:83-85` | VM / Roberto |
| The new features since Beta 6 — some were not tried in a browser against the application | `docs/release-plan.md`, "New in Beta 7" | Planned (WS8); Decision 1 |

### S6 Accessibility and screen width

| Gap | Evidence | State |
|---|---|---|
| A step can be added from the library only by dragging | `Sidebar.tsx:782-791`, `:835-845` | PR open: #239 |
| One accessibility check, on one state of the editor in the dark theme, without dialogs | `frontend/e2e/editor.spec.ts:48` | PR open: #245 |
| No accessibility lint | `frontend/eslint.config.js` | PR open: #239 |
| No layout below 768 px; the smallest supported width is not stated | `pages/Index.tsx:1430-1467` | #245 tests 1024 px and 768 px. At 390 px the editor is not usable. Decision 7 |
| Not tried with a screen reader | #92 closing comment | VM / Roberto; otherwise stated as a known limit |

### S7 Error handling

| Gap | Evidence | State |
|---|---|---|
| The four Flask applications have no handler for uncaught errors; only two blueprints have one | `backend/public_api.py:82-98` | PR open: #240 (JSON with a request id; under `/api/v1` the documented error form) |
| Failures written to the console only: saving node properties, loading model configurations, the chat configuration, deleting secrets | `frontend/src/features/nodes/nodePersistence.ts:30-32`, `pages/Index.tsx:374` | PR open: #239 |
| Requests have no time limit; the error boundary has no test | `frontend/src/lib/apiFetch.ts:25-62` | PR open: #239 (30 s for reads only; a write is never stopped by the browser, because that does not stop it on the server) |
| No error tracking or metrics | not present | Known limit; out of scope for 1.0.0 |

### S8 Documentation and installation

All relative links in the documentation resolve, and every script the
documentation names exists.

| Gap | Evidence | State |
|---|---|---|
| Statements that contradict the code: `INLUMEN_NODE_TIMEOUT_SECONDS` is documented and read nowhere; runner queue default 20 in the text, 50 in the code; `inlumen-agents` "published on PyPI" (corrected in #243); a personal path in a cron line; a malformed link | `docs/README.md:387-390`, `:213`; `docs/hardening-and-operations.md:67`; `docs/repository-structure.md:10`; `docs/production-multi-user.md:346` | PR open: #246 (eleven corrections, each checked against the code) |
| No README at the repository root | repository root | PR open: #243 |
| Missing: changelog, upgrade guide, requirements and supported platforms, user guide for the main flows, format reference, troubleshooting, contribution guide | no such files | PR open: #246 |
| Missing: support and versioning policy | `docs/releases/beta5/plan.md:62-63` | Decision 2. Draft in #246 |
| "Prototype", "prerelease", "controlled evaluation" in the entry pages | `docs/README.md:216,540`, `docs/prototype-quickstart.md:9-11`, `SECURITY.md:14` | Planned (WS8, with the release) |
| Component versions differ from the product version (`0.0.0`, `0.1.0`) | `frontend/package.json:4`, `runner/pyproject.toml:3`, `codegen/pyproject.toml:3` | Planned (WS8) |
| Every recorded check ran on ARM64; Windows was not checked | `docs/releases/beta6/verification.md:17` | Planned (WS8): one run on x86-64 Linux; Windows stated as not checked |
| The installation was not followed by hand in a browser | `docs/releases/beta6/verification.md:91` | Roberto, or WS8 on a clean machine |

### S9 Deployment and backup

Checked and correct: the deployment pulls images first, waits for healthy
containers, checks the public health address and rolls back code and images on
an error; an earlier commit can be deployed by hand.

| Gap | Evidence | State |
|---|---|---|
| A restore from the restic backup was never carried out | `docs/hardening-and-operations.md:253` | VM / Roberto |
| The backup repository is on the same disk as the data | `docs/production-multi-user.md:350` | VM / Roberto |
| No backup is taken before a migration; a rollback does not restore data | `docs/production-multi-user.md:311-314` | Decision 9, then Planned (WS9) |
| Images are tagged by commit and `main` only, not by release version | `.github/workflows/container-images.yml:91` | Decision 9, then Planned (WS9) |
| Every merge deploys without approval | `.github/workflows/deploy.yml:6` | Decision 9 (a repository setting) |

### S10 Code base

Requested by Roberto on 2026-11-28: a logical folder structure, comments that
explain the code, and clean-up of dead code, duplication and very large files.

A limit for this work: a pull request builds the container images
only when a Dockerfile or a lock file changes. A move that breaks an import
inside an image is therefore first seen by the image build on `main`, just
before the deployment. Each move pull request must build the images locally
and say so.

| Gap | Evidence | State |
|---|---|---|
| No README at the repository root; two index pages (`docs/README.md`, `docs/index.md`) | repository root | PR open: #243 |
| Release plans, release notes and verification records of the betas lie between the guides: 6 pages in `docs/`, 9 pages and 33 evidence files in `docs/operations/`, 2 in `.github/releases/` | `docs/`, `docs/operations/` | PR open: #243 (50 files moved to `docs/releases/<version>/`, history kept, no broken link) |
| Files copied by `scripts/sync_shared.py` (5 Python copies, 3 JSON files, 2 contract files) carry no note that they are copies | `scripts/sync_shared.py:13-22`, `shared/leases.py:1` | PR open: #248 (note in each source file); the list of copies is in #243 |
| `components/` and `features/` in the frontend hold the same domain names (chat, flow, plugins, runs); the rule that separates them is not written. A test lies apart from its component; one folder holds one file | `frontend/src/components/PaletteGroup.test.tsx`, `components/versions/` | PR open: #243 writes the rule and names the 9 files that break it. Moves: Planned (WS7d) |
| 60 backend test files in one flat folder | `backend/tests/` | Optional (WS7f), last |
| Public functions and classes without a docstring: backend 408 of 511, library 330 of 560, code generation service 68 of 101, runner 81 of 92. Modules without a docstring: backend 35 of 75, library 22 of 59. In the 30 largest TypeScript files 205 of 223 exports have no comment | counted with `ast`; methods and route handlers included | PR open: #248 for the runner, the code generation service and `shared/`. Backend, library and frontend: Planned (WS7c), after their open pull requests are merged |
| Comments that are wrong or out of date, for example a Dockerfile that names `requirements.txt` and copies `requirements.lock`, "# Tested" markers, TODOs for work that is done; 73 `print()` calls used as logging in two modules | `backend/Dockerfile:7,10`; `backend/storage/minio_access.py:40`; `backend/graph/neo4j_api.py:1645,1861` | Planned (WS7b) |
| Long functions without explanation, for example 543, 527 and 373 lines | `backend/export/deployment_artifacts.py:4856`, `:1361`, `:3766` | Planned (WS7c) |
| Ten top-level definitions and four imports are referenced nowhere (found with `ast` and grep, which cannot see dynamic use; five are public names of the library) | `codegen/app/deployment_validation.py:398,1313`; `backend/inlumen_api.py:648`; `packages/agents/src/inlumen/codegen/generator.py:1766,1812,1823` | Planned (WS7b), each removal checked |
| Nothing checks for unused code: no Python lint in CI, `no-unused-vars` and `noUnusedLocals` are off in the frontend | `frontend/eslint.config.js`, `scripts/run_tests.py` | PR open: #237 reports Python (15 findings, list in the pull request). Frontend: Planned (WS7d) |
| Seven files have 1,267 to 5,398 lines. Largest: `deployment_artifacts.py` 5,398, `inlumen_api.py` 3,744, `neo4j_api.py` 3,494, `FlowCanvas.tsx` 3,074 | line counts on `104c00f` | Decision 10 |
| `shared/` (156 lines in 3 files) is copied five times | `shared/`, `scripts/sync_shared.py` | Decision 10 |

#### Target structure

One structure is proposed. The top-level folders stay as they are
(`backend`, `codegen`, `runner`, `frontend`, `packages/agents`, `shared`,
`contracts`, `evals`, `examples`, `scripts`, `docs`): each is one deployable
unit or one kind of material, and the Dockerfiles, Compose files and CI paths
depend on them.

| Move | Reason | Changes with it | Risk |
|---|---|---|---|
| `docs/beta*-release-*.md` and `docs/release-plan.md`, `docs/stable-release-plan.md` → `docs/releases/` | Guides and release records are different kinds of pages | Links in `docs/index.md`, `docs/README.md`, the quickstart and between the plans. No CI path | Low |
| `docs/operations/beta*` and `docs/operations/evidence/` → `docs/releases/<version>/`; `.github/releases/*` → the same place | `docs/operations/` then holds only current procedures | Links in the documentation | Low |
| `docs/README.md` → `README.md` at the root, shortened to an entry page; the long text stays in `docs/` | The entry page is where every reader expects it. Note: reminder #59 concerns the README template and is not planned; this move does not close it | Image paths and relative links | Low to medium |
| `PaletteGroup` out of `Sidebar.tsx` into `components/sidebar/`, with its test | The test then lies beside its component | One import | Low |
| Pure helper functions out of `FlowCanvas.tsx` (lines 127-470), `PropertiesPanel.tsx` (112-250), `pages/Index.tsx` (88-228) and `Sidebar.tsx` (73-316) into modules beside them | Smaller files without a change to component logic | Imports | Low |
| `backend/tests/*` → `backend/tests/<area>/` | 60 files in one folder | Test discovery in `test-suite.yml` (lines 186-187) and the fixture path filter | Medium; optional, last |

Not advised: moving the backend helpers at the top of `backend/` into
`backend/core/` (imports in about 70 modules and the start command of the
image change, for little gain), and merging `components/` into `features/`
(more than 100 imports). The rule that separates the two folders is written
down instead.

#### Size and risk of the two items of #205

| Item | Size | Risk | Recommendation |
|---|---|---|---|
| `deployment_artifacts.py` split into its parts (templates, step extraction, Dockerfiles, Argo workflow, Dagster project, run spec), with re-exports so that all 18 importers keep their import path | About 4,500 lines moved, in two pull requests (templates first) | Medium. One test patches the module. A byte comparison of a generated bundle before and after is the check | Do before 1.0 |
| Frontend helper moves (table above) | About 1,100 lines moved | Low | Do before 1.0 |
| `neo4j_api.py`: helpers only (workspace driver, version snapshots, provenance) | About 1,000 lines | Medium; tests patch module globals | After 1.0 |
| `inlumen_api.py` into blueprints | About 2,500 lines | High: 18 test files name `inlumen_api.<name>` 106 times, mostly as patch targets that would no longer reach moved code | After 1.0 |
| `FlowCanvas.tsx`, `pages/Index.tsx`, `PropertiesPanel.tsx` into hooks and subcomponents | Not a pure move | High for `FlowCanvas.tsx` and `Index.tsx`: no unit tests, only browser tests | After 1.0, after the browser tests of WS3 are merged |
| `shared/` as an installed package | About 15 files: a new package, build contexts of three images, both Compose files, three lock files, four CI steps | Medium, to remove 156 copied lines | Not advised. Mark each source file (done in #248) and keep the `--check` step |

### S11 Release checks

The gates of [Beta 6](releases/beta6/plan.md) and the new gates listed in the
[release plan](release-plan.md) apply to the candidate. None was run for 1.0.

| Gap | Evidence | State |
|---|---|---|
| No candidate exists; the release gates were not run | `docs/release-plan.md`, "Release gates" | Planned (WS8); VM / Roberto for the deployed instance and acceptance |

## Workstreams

Each worker had its own worktree and a branch from `origin/main`, or from the
branch of the pull request it is stacked on. No two workers edited the same
file, with one exception: #242 and #244 both change `codegen/uv.lock`, on
different lines. Each pull request was
reviewed by a separate agent that received the diff and the goal; the findings
were fixed by the author and checked again.

| | Workstream | Closes | Pull request | State |
|---|---|---|---|---|
| WS1 | Backend hardening: admin rule and route test, CORS default, JSON errors, no internal error text | S4, S7 | #240 | PR open |
| WS2 | Formats and upgrade: schema version, upgrade test, format tests | S1, S2 | #241 | PR open |
| WS3 | Frontend quality. A: keyboard access, visible errors, time limit for reads, accessibility lint. B: browser tests, accessibility checks on dialogs, widths | S5, S6, S7 | #239, #245 | PR open |
| WS4 | CI checks: Python audit, workflow and shell lint, Python 3.12, tests that never ran, coverage and lint reports. Second pull request: Dependabot and CodeQL | S3, S4, S5 | #237, #238 | PR open; #238 needs Decision 8 |
| WS5 | Library API: declared names, `py.typed`, changelog, stability section | S3 | #244 | PR open |
| WS6 | Documentation: corrections, requirements, user guide, format reference, upgrade guide, troubleshooting, contribution guide, changelog, draft support policy | S8, S2 | #246 | PR open |
| WS7a | Code base: release records in `docs/releases/`, root README, repository structure page, one index | S10, S8 | #243 | PR open |
| WS7b | Code base: wrong and stale comments, dead code, `print()` to logging, lint findings. Then the defects found on the way: graph queries of the design agent with values written into the query text, bucket removal that left nested objects, a 500 answer on workspace creation, the private service address in responses, one explicit logging set-up | S10, S4, S7 | #251, #265 | PR open |
| WS7c | Code base: docstrings and comments, no behaviour change (proved by an equal syntax tree or equal compiled output) | S10 | #248 runner and code generation service; #259 backend (68 files); #257 library (47 files); #258 frontend (44 files) | PR open |
| WS7d | Code base: frontend helper moves; unused-code checks switched on; request reference shown for server errors; primary and accent colours at 4.5:1 with a test | S10, S6, S7 | #250, #253, #255 | PR open |
| WS7e | Code base: `deployment_artifacts.py` (5,398 lines) split into ten modules with every import path kept; generated bundles byte-identical (418 files) | S10 | #256, #252, #254 | PR open |
| WS7f | Code base: backend tests into folders by area | S10 | — | Optional, last |
| WS8 | Release preparation for `v1.0.0-rc.1`: versions, wording, release notes, compatibility page, decided policies. Checks on the candidate: upgrade from Beta 6, fresh installation, release gates, one real-model run | S1, S5, S8, S11 | #267, #268 for the text | Text: PR open. **Checks on the candidate: not done** (the worker was stopped before a result) |
| WS9 | Sandbox as a non-root user with the limits of deployed pipelines; no backup in the deployment (changed on 2026-11-29, see Decision 9), rollback when a deployment is cancelled; tool network; release image tags; blocking audit | S4, S9 | #261, #262, #263, #264, #260 | PR open. Not run on the VM; one real-model run still needed for #261 |
| WS10 | Locked Python dependencies with known advisories | S4 | #242, #247 | PR open |

### Order of merges

**State on 2026-11-29.** Roberto allowed the merges. Merged and deployed, each
with a passing Test suite, image build and deployment on `main`: #237, #243,
#246, #236, #248, #244, #240, #239, #245 and #238 (steps 1 to 5, 7, 9 and 10
below). Held until Roberto confirms the checks on the VM: #241 (step 6),
#242 and #247 (step 8), and with them every pull request of the later rounds,
because their branches contain the commits of #241 and #242.

Every merge is deployed. The order below keeps each deployment small and puts
the changes with the least effect first.

Note on stacks. Four pull requests build on another one: #246 on #243, #236
on #246, #247 on #242, and #245 on #239. Merge the lower one first, with
**Create a merge commit** (a squash merge breaks the pull request stacked on
it). The repository does not delete merged branches by itself, so after each
of these merges set the base of the next pull request to `main` (#246, #236
and #247 have another pull request's branch as base; #245 already has `main`).

| Step | Pull request | What it changes at run time | Before the merge |
|---|---|---|---|
| 1 | #237 CI checks | Nothing. New CI jobs; the audit and the lint report only, so nothing turns red | — |
| 2 | #243, then #246 (stacked) | Nothing. Documentation | See the note on stacks below |
| 3 | #236 this plan (stacked on #246) | Nothing | See the note on stacks below |
| 4 | #248 comments, runner and code generation service | Nothing; the syntax tree is equal. The images of the runner, the code generation service and the backend (one regenerated copy) are first built on `main` | — |
| 5 | #244 library API | Nothing at run time. `pydantic<3` in the library; one lock line, so the code generation image is rebuilt | — |
| 6 | #241 schema version and format tests | The first deployment creates the table `schema_version` (and `installed_plugins` if no plugin was ever installed). Bundle manifests newer than `@3` are refused on import. If the migration waits more than 60 s for a lock, it fails and the deployment rolls back | **Run the backup by hand first** (`scripts/backup_vm.sh`): this is the first migration with a version, and no backup is taken automatically before a migration |
| 7 | #240 backend hardening | Uncaught errors are answered as JSON with a request id. Answers with status 500 or higher carry a fixed text; the cause is in the server log. Refusals of the code generation service with status 400, 404, 409, 413, 422 or 429 keep their status and text (before: 500 or 502). Errors under `/api/v1` use the documented error form. The `/health` answers of the graph and storage applications with status 503 use `error` and `code` in place of `details`. `/api/admin/` needs the admin role by rule. With authentication on and no `CORS_ALLOWED_ORIGINS` the backend refuses to start; production is not affected, because `docker-compose-prod.yml` sets it from `INLUMEN_PUBLIC_URL` | — |
| 8 | #242 dependency upgrades, then #247 pillow 13 (stacked) | Backend image: Flask 3.1.3, Werkzeug 3.1.9, pyjwt 2.15.0, urllib3 2.8.0, certifi, opentelemetry-api, pip, setuptools, and with #247 pillow 13.0.0. Code generation image: certifi, urllib3. Runner image: certifi. After a key rotation in Keycloak the backend can answer 401 for up to 30 s. A form body of 600 kB is now accepted | **Check first:** on the backend host, `curl -sI "$KEYCLOAK_JWKS_URL"` must answer `200`. This is the address where the backend fetches Keycloak's signing keys. pyjwt 2.15.0 does not follow redirects there; with a redirect, every request that checks a token is answered with 503. Also before merging #242: update its branch from `main` (after #244) and wait for the "Code generation service" check, because #244 and #242 both edit `codegen/uv.lock` |
| 9 | #239, then #245 (#245 contains the commits of #239) | Keyboard access to the library; messages for failures that were silent; a 30 s limit for read requests; corrected names and roles for assistive technology; two heading colours in the graph change preview | — |
| 10 | #238 Dependabot and CodeQL | Dependabot opens pull requests by itself; two CodeQL checks run on every pull request | Decision 8 |

#### After step 10: the pull requests of rounds 3 and 4

These build on the thirteen above. Their base branch is `claude/stable-integration`
(or a pull request below them in a stack); after steps 1 to 10 set the base of
the first of each stack to `main`. Stacks are merged with a merge commit, lower
one first.

| Step | Pull requests, in order | What it changes at run time | Before the merge |
|---|---|---|---|
| 11 | #256, #252, #254 export split | Nothing: moved code. #256 reads a step id from a bucket name in linear time with the same result | — |
| 12 | #251, #259, #265 backend | Logs of the backend go to stderr through loggers (before: partly `print()` to stdout); per-request trace lines are no longer printed. Node deletion removes nested objects of the bucket. POST `/api/workspaces` answers 403 for a user without tenant. Four responses no longer carry the private address of the code generation service. A failed workspace reset names the step that failed | An operator who collects only stdout must collect stderr |
| 13 | #262, #263 deployment (on #259) | The deployment takes no backup (the backup step was removed before the merge). A cancelled deployment puts the previous version back. The deployment creates the network `inlumen_tools` if it is missing | **On the VM first:** the runner's user owns the restic repository folder and has the password file; a backup by hand ends within 30 minutes; no network `inlumen_tools` exists with other options |
| 14 | #257, #261 library and sandbox | Generated code runs as user 65532 (the service is root in production), with 256 processes and a 256 MB `/tmp`; the install container has no capabilities | One real-model run: done after the release on the code of `v1.0.0` (`docs/releases/v1.0.0/real-model-run.md`) |
| 15 | #250, #253, #258, and #255 after #250 | Server errors show a reference to the request; darker primary and accent colours | — |
| 16 | #260, #264 | The audit of the three locks blocks; a new advisory then also stops deployments until the lock is upgraded or the advisory is accepted for at most 90 days. A pushed tag `v*` adds the version to the images of that commit | #260 after #242 and #247 |
| 17 | #267, #268 documentation and versions | Version fields become `1.0.0rc1`; the code generation and runner images are rebuilt | After steps 13 and 16, which the pages describe |

| 18 | #275 fixes for the defects found on the candidate (before #268) | A run of a step whose declared secret has no stored value is refused at the start. An autosave to a version that is not active is refused (409). An import names referenced files that do not exist and leaves them out. "Not sensitive" is respected | — |
| 19 | #277 code scanning fixes | A workspace id that is not a plain name is refused with 400. Three messages no longer carry exception text | — |
| 20 | #269 lint blocking, sandbox user setting in Compose; #270 verification record | Nothing at run time | #269 after steps 11, 12 and 14 |

Draft #276 holds every open branch merged together on `main` for the Test
suite and the image builds; all its checks pass except CodeQL, whose findings
#277 answers. Drafts #249, #266 and #276 are never merged.

All thirteen branches were merged together in a scratch worktree without a
conflict. On ten of them (all except #247, #248 and this plan) the full suite
was run: 730 backend, 414 library (Python 3.11 and 3.12), 198 code generation,
33 runner, 348 frontend unit and 56 browser tests passed, with the database
job against disposable PostgreSQL, Neo4j and MinIO containers. One browser
test (`e2e/subpipeline.spec.ts:93`, a drag) failed once and passed in five
repeats.

After the merges of #237, #242 and #247, a small pull request makes the three
audit steps block (the lines are named in #247).

## Out of scope for 1.0.0

- New features. In particular nested reusable pipelines, running Argo
  workflows from inLUMEN, and GPU resource profiles stay unsupported.
- A phone layout.
- Translation of the interface; fixed replies of the design agent stay in English.
- Error tracking, metrics and a load benchmark.
- A separate host or a rootless runtime for code generation.
- The compliance agents and the LexAlign integration (#9) and the README
  template (#59): reminders, not planned.
- Tuning of prompts or code generation on ServiceCraftBench cases.

## Decisions

Roberto delegated these decisions on 2026-11-28. Each was taken as recommended
in the earlier version of this page. A decision does not merge, tag or publish
anything: those steps stay with Roberto.

| # | Question | Decided | Follows from it |
|---|---|---|---|
| 1 | Is Beta 7 released before 1.0.0, and under which name? | Yes, as a release candidate `v1.0.0-rc.1`, in place of `beta.7`. The upgrade check and the checks on the deployed instance are done on it | WS8 prepares the candidate. The tag and the release are made by Roberto |
| 2 | What does 1.x promise? | Stable in 1.x: Project JSON `@2`, artifact contract v4 and bundle manifest `@3`, Task package v1, `/api/v1`, the declared API of `inlumen-agents`, and an in-place upgrade from every 1.x. Not promised: the internal routes used by the frontend, generated code being identical between versions, model quality. Security fixes for the latest 1.x only | The support policy, the security policy and the stability section of the library lose their "proposal" mark (WS6b) |
| 3 | Is an in-place upgrade from Beta 6 certified? | Yes, once, on a separate local installation of Beta 6 that holds attached files, a node secret, model settings, a reusable pipeline, run history and two workspaces | WS8 |
| 4 | Which KPIs must be measured before 1.0.0? | Deployment success rate only, on `evals/pipeline-intents`, one repetition | WS8, on the candidate |
| 5 | Is a ServiceCraftBench run needed before the tag? | One run on the candidate with three pipelines and one repetition. Results are reported; nothing is tuned on them | WS8, on the candidate |
| 6 | Is a measurement on the self-hosted model needed? | No. 1.0.0 states that it was measured with `openai/gpt-oss-120b` only | Release notes |
| 7 | Smallest supported screen width | 1024 px, stated in the requirements. 768 px is tested and works with small defects | WS6b |
| 8 | Dependabot and CodeQL (#238) | Merge, last in the order | Step 10 of the merge order |
| 9 | Deployment and backup | Changed by Roberto on 2026-11-29: the deployment takes no backup, so that it stays short. Backups are weekly, and by hand (`scripts/backup_vm.sh`) before a risky migration. Images of a release carry its version. No approval step while Roberto merges every pull request himself. Restore drill and a backup copy outside the VM before 1.0.0 | WS9. The drill and the outside copy need the VM (Roberto) |
| 10 | Code base (two items of #205) | Before 1.0: `deployment_artifacts.py` is split with re-exports, and the frontend helper functions are moved. After 1.0: `inlumen_api.py`, `neo4j_api.py` and the three large components. `shared/` does not become a package | WS7d, WS7e |
| 11 | Private tool network (`inlumen_tools`) on the VM | Create it | WS9 looks at whether the deployment script can create it; otherwise Roberto, on the VM |
| 12 | May stored chat messages be read to measure the share of plain edits? | No | — |
| 13 | Does the tour ship as it is? | Yes, with its limits listed in the release notes | Release notes |
| 14 | Undo every turn that ends invalid after a flagged edit; may a user leave the canvas invalid on purpose? | Today's behaviour is kept for 1.0.0 | — |
| 15 | Milestone | One milestone `v1.0.0`; Roberto creates it | Roberto |
| 16 | Colours | The primary button colour is darkened to a contrast of 4.5:1; the 15 unused `dark:` classes are removed | WS7d |

## What remains before the 1.0.0 tag

### 1. Merges

Ten pull requests are merged (see the state under [Order of merges](#order-of-merges)).
The other 25 are open, reviewed by a separate agent and green on 2026-11-29;
they wait for the three checks on the VM.

### 2. Decisions

None is open. They were delegated and are recorded under [Decisions](#decisions).

### 3. Work that is planned and not started

| Work | Waits for |
|---|---|
| **One real-model run on the candidate**, to confirm that generated pipelines run under the non-root sandbox (#261). Done on 2026-11-29 on the code of `v1.0.0`, in a temporary second local stack: validated and run as user `65532:65532` (`docs/releases/v1.0.0/real-model-run.md`). Not done on the candidate itself | Done |
| Deployment success rate on `evals/pipeline-intents` and ServiceCraftBench on three pipelines (Decisions 4 and 5) | The same limit; Roberto, or a stack with its own model credential |
| Checks on the candidate that were not run: the Argo bundle on a cluster, the Argo and code-ZIP imports against a full stack, a plugin run on the private network, several workspaces with Keycloak, the production Compose file | A machine with room for a second cluster and a local Keycloak |
| Code scanning: 20 alerts are false positives and 1 is left (a slow pattern in the example mock tool server). The reasons are in the table of #277 | Roberto dismisses them in the repository; an agent may not |
| Coverage for the frontend; the three tests that need a Dagster image in CI | A package change in `frontend/`; a built image in CI |
| Image scan and list of image contents (SBOM); actions pinned by commit | Proposals in #237; not started |
| A format version for stored graphs | Proposal in #241; not started |
| The shipped example `examples/order-summary/pipeline.json` converted to the current Project JSON version | WS8, with the quickstart check |
| `docs/upgrade.md` names the CORS setting that #240 makes required with authentication | Merge of #240; WS8 |
| Documentation that names open pull requests (`docs/reference/formats.md`, `docs/upgrade.md`) is brought to the merged state | WS8 |
| WS8: release preparation and the checks on the candidate | Everything above |

Found by the workers outside their task and not changed; each is written in
the pull request named:

- The `reinstall` and `skip_install` options of deployment validation are
  accepted and ignored; the cancel route of the code generation service
  returns a hashed id; run summaries that cannot be published are retried
  without end (#248).
- Graph file snapshot and restore results still carry storage error text in
  list fields; the storage application has no request log (#240).
- In `backend/public_api.py` the `dockerfiles` responses list `guardrails` as
  required without defining it (#241).
- A key rotation in Keycloak can give up to 30 s of 401 answers with the new
  pyjwt (#242).

### 4. Checks that need the VM or Roberto

- The JWKS address check before #242 (step 8 above).
- Before #262 and #263 (step 13): the runner's user owns the restic repository folder and has the password file; the time of one backup; no `inlumen_tools` network with other options.
- A restore from the backup, and a copy of the backup outside the VM.
- The upgrade of one Beta 6 installation with realistic data (Decision 3).
- One generated pipeline designed, run and exported on the deployed instance;
  the tour on the deployed instance.
- The installation followed once by hand; one run on x86-64 Linux.
- A look at the interface with a screen reader, or a statement that this was
  not done.
- Repository settings: secret scanning, push protection, branch protection,
  and Dependabot security updates (off today).
- The `inlumen_tools` network on the VM (Decision 11).
- `inlumen-agents`: 1.0.0b6 is still not on PyPI. `inlumen-agents` 1.0.0 is
  on PyPI since 2026-11-29, built from the tag `v1.0.0`.
- User acceptance, the tag, the release and the milestone.

## How this page is kept

The state columns are updated when a pull request opens, is reviewed, or is
merged. When 1.0.0 is published this page becomes a historical record, like
the beta plans.
