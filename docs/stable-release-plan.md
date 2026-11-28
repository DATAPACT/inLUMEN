# Plan for the first stable release (1.0.0)

Written 2026-11-28 against `main` at `104c00f`. This page defines what
"stable" means for inLUMEN as criteria that can be checked, records the gap
for each criterion with its evidence, and lists the work that closes the gaps.
It is a **proposal**: the decisions in [Decisions for Roberto](#decisions-for-roberto)
are open. The plan for the next beta is in the [release plan](release-plan.md).

Nothing on this page was merged, tagged or published by writing it. Every
merge to `main` is deployed, so each pull request below waits for Roberto.

## How to read the state

| State | Meaning |
|---|---|
| Met | Checked on `main`; the evidence is named |
| PR open | A reviewed pull request with passing checks closes the gap; it is not merged |
| In work | A worker is on it; no pull request yet |
| Planned | Work is defined and not started |
| Decision | Cannot start, or cannot be closed, before a decision by Roberto |
| VM / Roberto | Needs the deployed instance, his account or his data |

## Definition of stable

A release is called stable when the eleven criteria below hold. Each has
checks that a person or CI can run.

| # | Criterion | Checks |
|---|---|---|
| S1 | **Upgrade.** An installation of the last beta and of any 1.x can be upgraded in place and keeps its data | The database records its schema version. CI upgrades a Beta 6 schema and compares it with a fresh one. An upgrade guide exists. One upgrade of a full installation with real kinds of data is recorded |
| S2 | **Formats.** Files written by 1.0 are read by every 1.x | Project JSON, bundle manifest, Task package and `/api/v1` each have a version rule, a frozen example in the repository and a test that fails on an incompatible change. A file with an unknown version is refused with a clear message |
| S3 | **Library.** `inlumen-agents` has a defined public API | Public names are declared and tested, the package is typed, has a changelog and a stability statement, is tested on every declared Python version, and 1.0.0 is on PyPI |
| S4 | **Security.** Access is refused by default and dependencies are audited | A test proves that every route is protected. No unsafe default in production mode. No internal error text in responses. Python and JavaScript dependencies are audited in CI. The security policy names the supported versions |
| S5 | **Tests of the main flows.** Design, import, code generation, bundle and run are tested | Each flow has a browser test. Tests that exist run in CI. One generated pipeline is designed, run and exported on the candidate with the full stack, locally and on the deployed instance |
| S6 | **Accessibility and screen width.** The main flows work with the keyboard | Every step of the main flows can be done without a pointer. Automated accessibility checks cover the editor and the dialogs. The smallest supported width is stated and tested |
| S7 | **Error handling.** A failure is shown to the user and logged with a request id | Every API answers errors as JSON. No failed save is silent. Requests have a time limit |
| S8 | **Documentation and installation.** A new user can install and use the release from the documentation alone | Entry page, requirements, user guide for the main flows, format reference, upgrade guide, troubleshooting, changelog, support and versioning policy. No statement that contradicts the code. No "prerelease" wording. The installation was followed once by hand |
| S9 | **Deployment and backup.** A release can be deployed, rolled back and restored | A restore from the backup was carried out and recorded. A backup is taken before a migration. Images of a release can be identified by its version |
| S10 | **Code base.** The repository is organised and explained | One documented folder structure; code moved to it in small pull requests without behaviour change. Modules and public functions say what they are for. No known dead code; duplication and file size reduced as far as decided |
| S11 | **Release checks.** The gates of the beta releases pass on the candidate | Regression suites, deterministic quickstart, Argo bundle on a local cluster, source archive, user acceptance |

## Gap for each criterion

Evidence was read on `104c00f` by five assessment agents on 2026-11-28
(read-only; nothing was run against the deployed instance). Line numbers refer
to that commit.

### S1 Upgrade

| Gap | Evidence | State |
|---|---|---|
| The database has no schema version and no way to change an existing table. Tables are created with `CREATE TABLE IF NOT EXISTS`; no `ALTER TABLE` exists outside tests | `backend/migrate.py:17-25`, `backend/workspaces/workspace_store.py:95-135` | In work (WS2) |
| Six tables are created on first use, not by the migration | `docs/operations/beta6-compatibility.md:33` | In work (WS2) |
| The Beta 5 → Beta 6 schema check was done once by hand; no test repeats it | `docs/operations/evidence/beta6-2026-11-26/compatibility.json` | In work (WS2) |
| Stored graphs in Neo4j carry no format version; one unversioned fix-up runs without a direct test | `backend/graph/neo4j_api.py:184`, `:200-215` | In work (WS2: test only). A graph format version is proposed, not built |
| No release certified an in-place upgrade. Not checked: attached files, node secrets, model settings, reusable pipelines, run history, an authenticated installation with several workspaces, a full stack | `docs/operations/beta6-compatibility.md:3-6`, `:45-50` | Decision 3, then Planned (WS8) |
| No upgrade guide | no such file | Planned (WS6) |

### S2 Formats

| Gap | Evidence | State |
|---|---|---|
| Project JSON (`inlumen.project@2`): no test validates an exported document against `contracts/v2/project.schema.json`; no saved document is frozen as a fixture. An unknown version is refused (tested) | `frontend/src/features/flow/projectIr.ts:19`, `:183-207`; `projectIr.test.ts:14,56,73` | In work (WS2) |
| The shipped example is in the older format without a version | `examples/order-summary/pipeline.json` | Reported; unchanged, because the quickstart check depends on it |
| Bundle import accepts any manifest version that starts with `inlumen.deployment-bundle@` | `backend/export/design_from_artifact.py:36,141` | In work (WS2) |
| `/api/v1` has an OpenAPI document, but nothing fails when an operation changes | `backend/public_api.py:132`, `:1036` | In work (WS2) |
| Task package v1 rejects unknown fields; the rule for adding fields in 1.x is not written | `contracts/task-package-v1/schema.json` | In work (WS2) |
| No written statement of what 1.x keeps stable. About 119 internal routes used by the frontend are not versioned; this is acceptable only if stated | `backend/graph/neo4j_api.py:2550` (example) | Decision 2, then Planned (WS6) |

### S3 Library

| Gap | Evidence | State |
|---|---|---|
| No declared public API: no `__all__`, empty package `__init__` files; no test of the public names | `packages/agents/src/inlumen/__init__.py` | Planned (WS5) |
| No `py.typed`, no changelog, no stability or deprecation statement | `packages/agents/` | Planned (WS5) |
| Declared for Python 3.11 and 3.12, tested on 3.11 only | `packages/agents/pyproject.toml:13-14`, `.github/workflows/test-suite.yml:93-108` | In work (WS4) |
| No lock file; `docker`, `httpx`, `pydantic` and `packaging` have no upper bound | `packages/agents/pyproject.toml:19-37` | Planned (WS5) |
| Classifier "4 - Beta"; version 1.0.0b6; the latest version on PyPI is 1.0.0b6.dev6 | `packages/agents/pyproject.toml:4,10`; `docs/release-plan.md:16` | Roberto (publication); version change in WS8 |

### S4 Security

Found in order: authentication is enforced in production, workspaces are
isolated, uploads and archives are limited and never extracted to disk, stored
keys are encrypted, and generated code runs without network, with a read-only
root and without capabilities. `npm audit` reports no advisory.

| Gap | Evidence | State |
|---|---|---|
| The admin check is a fixed list of paths; a new admin route could be forgotten. No test walks all routes | `backend/auth_middleware.py:279` | In work (WS1) |
| CORS allows every origin when `CORS_ALLOWED_ORIGINS` is unset (production sets it) | `backend/runtime_config.py:50` | In work (WS1) |
| About 63 responses return the text of an exception, some with status 500 | `backend/analytics_api.py:277,301` | In work (WS1) |
| No audit of Python dependencies in CI; `pip-audit` was not run in the assessment | `.github/workflows/test-suite.yml` | In work (WS4) |
| No Python lint, no workflow lint, no check of the deployment scripts | `scripts/run_tests.py`, `.github/actionlint.yaml` | In work (WS4) |
| No automatic dependency updates, no code scanning, no image scan or SBOM | `.github/` | Decision 8 (a pull request is prepared in WS4) |
| The sandbox container runs as the image's default user; the container that installs packages has network, capabilities and a writable root | `packages/agents` / `codegen` `sandbox.py:949-962`, `:1211-1230` | Planned (WS9), after a check that generated pipelines still run |
| The code generation service holds the Docker socket; internal traffic is plain HTTP behind the proxy | `docker-compose-prod.yml:128,144`; accepted in `docs/production-multi-user.md:192-197` | Known limit, to be stated in the support scope (Decision 2) |
| The security policy says "prototype prerelease" and names no supported version | `SECURITY.md:14-16` | Planned (WS6), wording after Decision 2 |
| Secret scanning, push protection and branch protection are repository settings | not inspected | Roberto |

### S5 Tests of the main flows

Counted: 550 backend, 200 library, 154 code generation, 33 runner and 270
frontend unit tests, and 35 browser tests in 14 files. No test is skipped or
marked as expected to fail. All browser tests use a stand-in API.

| Gap | Evidence | State |
|---|---|---|
| No browser test for: design import (bundle, Argo, code ZIP), undo after import, bundle download, run outputs, resume, plugins, a 5xx answer | `frontend/e2e/`; undo at `FlowCanvas.tsx:1293` has no test | In work (WS3, pull request B) |
| Five tests never run in CI because no job sets their variable (authenticated files and versions, artifact runtime, Dagster permissions) | `backend/tests/test_authenticated_file_workflow.py:25` and four more | In work (WS4) |
| Coverage is not measured | no configuration | In work (WS4, report only) |
| No automated test runs the full stack; `scripts/verify_quickstart.py` is run by hand | `docs/release-plan.md:105` | Planned (WS8): run on the candidate; a CI job is proposed after 1.0 |
| The generated-pipeline check was never done on the deployed instance | `docs/operations/beta6-verification.md:83-85` | VM / Roberto |
| The new features since Beta 6 were not all tried in a browser against the application | `docs/release-plan.md`, "New in Beta 7" | Planned (WS8); Decision 1 |

### S6 Accessibility and screen width

| Gap | Evidence | State |
|---|---|---|
| A step can be added from the library only by dragging | `Sidebar.tsx:782-791`, `:835-845` | In work (WS3, pull request A) |
| One accessibility check, on one state of the editor in the dark theme, without dialogs | `frontend/e2e/editor.spec.ts:48` | In work (WS3, pull request B) |
| No accessibility lint | `frontend/eslint.config.js` | In work (WS3, pull request A) |
| No layout below 768 px; the smallest supported width is not stated | `pages/Index.tsx:1430-1467` | In work (WS3 measures); Decision 7 |
| Not tried with a screen reader | #92 closing comment | Roberto, or a known limit |

### S7 Error handling

| Gap | Evidence | State |
|---|---|---|
| The four Flask applications have no handler for uncaught errors; only two blueprints have one | `backend/public_api.py:82-98` | In work (WS1) |
| Failures written to the console only: saving node properties, loading model configurations, the chat configuration, deleting secrets | `frontend/src/features/nodes/nodePersistence.ts:30-32`, `pages/Index.tsx:374` | In work (WS3, pull request A) |
| Requests have no time limit; the error boundary has no test | `frontend/src/lib/apiFetch.ts:25-62` | In work (WS3, pull request A) |
| No error tracking or metrics | not present | Out of scope for 1.0 |

### S8 Documentation and installation

All relative links in the documentation resolve, and every script the
documentation names exists.

| Gap | Evidence | State |
|---|---|---|
| Statements that contradict the code: `INLUMEN_NODE_TIMEOUT_SECONDS` is documented and read nowhere; runner queue default 20 in the text, 50 in the code; `inlumen-agents` "published on PyPI"; a personal path in a cron line; a malformed link | `docs/README.md:387-390`, `:213`; `docs/hardening-and-operations.md:67`; `docs/repository-structure.md:10`; `docs/production-multi-user.md:346` | Planned (WS6) |
| No README at the repository root | repository root | Planned (WS6) |
| Missing: changelog, upgrade guide, requirements and supported platforms, user guide for the main flows, format reference, troubleshooting, contribution guide | no such files | Planned (WS6) |
| Missing: support and versioning policy | `docs/beta5-release-plan.md:62-63` | Decision 2, then WS6 |
| "Prototype", "prerelease", "controlled evaluation" in the entry pages | `docs/README.md:216,540`, `docs/prototype-quickstart.md:9-11`, `SECURITY.md:14` | Planned (WS8, with the release) |
| Component versions differ from the product version (`0.0.0`, `0.1.0`) | `frontend/package.json:4`, `runner/pyproject.toml:3`, `codegen/pyproject.toml:3` | Planned (WS8) |
| Every recorded check ran on ARM64; Windows was not checked | `docs/operations/beta6-verification.md:17` | Planned (WS8): one run on x86-64 Linux; Windows stated as not checked |
| The installation was not followed by hand in a browser | `docs/operations/beta6-verification.md:91` | Roberto, or WS8 on a clean machine |

### S9 Deployment and backup

Found in order: the deployment pulls images first, waits for healthy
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

An important limit for this work: a pull request builds the container images
only when a Dockerfile or a lock file changes. A move that breaks an import
inside an image is therefore first seen by the image build on `main`, just
before the deployment. Each move pull request must build the images locally
and say so.

| Gap | Evidence | State |
|---|---|---|
| No README at the repository root; two index pages (`docs/README.md`, `docs/index.md`) | repository root | Planned (WS6) |
| Release plans, release notes and verification records of the betas lie between the guides: 7 pages in `docs/`, 9 pages and 33 evidence files in `docs/operations/`, 2 in `.github/releases/` | `docs/`, `docs/operations/` | Planned (WS7a) |
| Files copied by `scripts/sync_shared.py` (5 Python copies, 3 JSON files, 2 contract files) carry no note that they are copies | `scripts/sync_shared.py:12-21`, `shared/leases.py:1` | Planned (WS7b) |
| `components/` and `features/` in the frontend hold the same domain names (chat, flow, plugins, runs); the rule that separates them is not written. A test lies apart from its component; one folder holds one file | `frontend/src/components/PaletteGroup.test.tsx`, `components/versions/` | Planned (WS7a documents the rule; WS7d moves) |
| 60 backend test files in one flat folder | `backend/tests/` | Optional (WS7f), last |
| Public functions and classes without a docstring: backend 408 of 511, library 330 of 560, code generation service 68 of 101, runner 81 of 92. Modules without a docstring: backend 35 of 75, library 22 of 59. In the 30 largest TypeScript files 205 of 223 exports have no comment | counted with `ast`; methods and route handlers included | Planned (WS7c) |
| Comments that are wrong or out of date, for example a Dockerfile that names `requirements.txt` and copies `requirements.lock`, "# Tested" markers, TODOs for work that is done; 73 `print()` calls used as logging in two modules | `backend/Dockerfile:7,10`; `backend/storage/minio_access.py:40`; `backend/graph/neo4j_api.py:1645,1861` | Planned (WS7b) |
| Long functions without explanation, for example 543, 527 and 373 lines | `backend/export/deployment_artifacts.py:4856`, `:1361`, `:3766` | Planned (WS7c) |
| Ten top-level definitions and four imports are referenced nowhere (found with `ast` and grep, which cannot see dynamic use; five are public names of the library) | `codegen/app/deployment_validation.py:398,1313`; `backend/inlumen_api.py:648`; `packages/agents/src/inlumen/codegen/generator.py:1766,1812,1823` | Planned (WS7b), each removal checked |
| Nothing checks for unused code: no Python lint in CI, `no-unused-vars` and `noUnusedLocals` are off in the frontend | `frontend/eslint.config.js`, `scripts/run_tests.py` | In work (WS4 reports Python); frontend Planned (WS7d) |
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
| `deployment_artifacts.py` split along its seams (templates, step extraction, Dockerfiles, Argo workflow, Dagster project, run spec), with re-exports so that all 18 importers keep their import path | About 4,500 lines moved, in two pull requests (templates first) | Medium. One test patches the module. A byte comparison of a generated bundle before and after is the check | Do before 1.0 |
| Frontend helper moves (table above) | About 1,100 lines moved | Low | Do before 1.0 |
| `neo4j_api.py`: helpers only (workspace driver, version snapshots, provenance) | About 1,000 lines | Medium; tests patch module globals | After 1.0 |
| `inlumen_api.py` into blueprints | About 2,500 lines | High: 18 test files name `inlumen_api.<name>` 106 times, mostly as patch targets that would no longer reach moved code | After 1.0 |
| `FlowCanvas.tsx`, `pages/Index.tsx`, `PropertiesPanel.tsx` into hooks and subcomponents | Not a pure move | High for `FlowCanvas.tsx` and `Index.tsx`: no unit tests, only browser tests | After 1.0, after the browser tests of WS3 are merged |
| `shared/` as an installed package | About 15 files: a new package, build contexts of three images, both Compose files, three lock files, four CI steps | Medium, to remove 156 copied lines | Do not do. Mark each copy as a copy and keep the `--check` step |

### S11 Release checks

The gates of [Beta 6](beta6-release-plan.md) and the new gates listed in the
[release plan](release-plan.md) apply to the candidate. None was run for 1.0.

## Workstreams

Workers run on Opus 5.5, each in its own worktree on a branch from
`origin/main`. Two workers never edit the same files.

| | Workstream | Closes | Files | Depends on | State |
|---|---|---|---|---|---|
| WS1 | Backend hardening: admin rule and route test, CORS default, JSON errors, no internal error text | S4, S7 | `backend/auth_middleware.py`, `runtime_config.py`, `flask_setup.py`, the Flask applications, `backend/tests/` | — | In work |
| WS2 | Formats and upgrade: schema version, upgrade test, format tests | S1, S2 | `backend/migrate.py`, `backend/export/design_from_artifact.py`, `contracts/`, tests, `docs/migrations/README.md` | — | In work |
| WS3 | Frontend quality. A: keyboard access, visible errors, time limit, accessibility lint. B: browser tests, accessibility checks on dialogs, widths | S5, S6, S7 | `frontend/` | — | In work |
| WS4 | CI checks: Python audit, workflow and shell lint, Python 3.12, tests that never run, coverage and lint reports. Second pull request, for decision: Dependabot and CodeQL | S3, S4, S5 | `.github/`, `scripts/run_tests.py` | — | In work |
| WS5 | Library API: public names, `py.typed`, changelog, stability statement, bounds, lock file | S3 | `packages/agents/` | WS4 for the 3.12 job | Planned, round 2 |
| WS6 | Documentation: defects, root README, changelog, upgrade guide, requirements, user guide, format reference, troubleshooting, contribution guide; support policy as a draft | S8, S2 | `docs/`, `SECURITY.md`, root | Decision 2 for the final wording | Planned, round 2 |
| WS7a | Code base: structure page (`docs/repository-structure.md` with the target structure and the rule for `components/` and `features/`), release records moved to `docs/releases/` | S10 | `docs/` | With WS6 (same worker, so that links are changed once) | Planned, round 2 |
| WS7b | Code base: wrong and stale comments, copy markers, dead code, `print()` to logging | S10 | `backend/storage/`, `backend/graph/`, `shared/`, Dockerfile comments, the ten definitions | After WS1 and WS2 are merged (same files) | Planned |
| WS7c | Code base: module and function docstrings, one area per pull request (backend, library, code generation service, runner, frontend); no behaviour change | S10 | by area | After the other pull requests of that area are merged | Planned |
| WS7d | Code base: frontend helper moves; unused-code checks switched on | S10 | `frontend/src/components/`, `pages/` | After WS3 is merged | Planned |
| WS7e | Code base: `deployment_artifacts.py` split with re-exports, two pull requests | S10 | `backend/export/` | Decision 10; after WS2 is merged | Decision |
| WS7f | Code base: backend tests into folders by area | S10 | `backend/tests/`, `test-suite.yml` | Last; optional | Planned |
| WS8 | Release preparation: versions, wording, release notes, verification record, compatibility statement, the checks on the candidate | S1, S5, S8, S11 | `docs/`, version files | All others merged; Decisions 1 to 6 | Planned, last |
| WS9 | Sandbox user and options; backup before migration; release image tags | S4, S9 | `codegen/`, `packages/agents/src/inlumen/codegen/`, `scripts/deploy_vm.sh`, `.github/workflows/container-images.yml` | Decision 9; a real-model run to confirm generated pipelines still run | Planned |

### Order

1. Round 1 (running): WS1, WS2, WS3, WS4. They do not share files.
2. Round 2: WS5 (library), and WS6 with WS7a (documentation and the structure
   page, one worker). They touch no file of round 1.
3. After the round 1 and 2 pull requests are merged: WS7b, WS7c, WS7d and
   WS7e, one area at a time, each on the then current `main`. A move or a
   comment pass collides with every open pull request in its area, so it does
   not run beside other work there. Each of these pull requests changes no
   behaviour, builds the images locally, and passes the full suite.
4. WS9 after Decision 9.
5. WS8 last, on the commit that is to become the candidate.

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

## Decisions for Roberto

Each has a recommendation. Work that does not depend on a decision has started.

| # | Question | Recommendation |
|---|---|---|
| 1 | Is Beta 7 released before 1.0.0, and under which name? | Yes, as a release candidate: publish what is on `main` after the round 1 and 2 pull requests as `v1.0.0-rc.1` instead of `beta.7`. It carries the features merged since Beta 6, whose browser checks are still open, and gives one release on which the upgrade and the deployed-instance checks are done before 1.0.0 |
| 2 | What does 1.x promise? | Stable in 1.x: Project JSON `@2`, artifact contract v4 and bundle manifest `@3`, Task package v1, `/api/v1`, the declared API of `inlumen-agents`, and an in-place upgrade from every 1.x. Not promised: the internal routes used by the frontend, generated code being identical between versions, model quality. Security fixes for the latest 1.x only |
| 3 | Is an in-place upgrade from Beta 6 certified? | Yes, once: with WS2 merged, upgrade one Beta 6 installation that holds attached files, a node secret, model settings, a reusable pipeline, run history and two workspaces, and record it. Without this, 1.0.0 states that only a fresh installation is supported, which is weak for a stable release |
| 4 | Which KPIs of the README must be measured before 1.0.0, and on what data? | Deployment success rate only (share of generated designs that run), on `evals/pipeline-intents`, one repetition. Accuracy needs ServiceCraftBench (Decision 5); the SUS score needs users; compliance depends on #9 |
| 5 | Is a ServiceCraftBench run needed before the tag? | One run on the candidate, one repetition, results reported and nothing tuned on it. It is the only check of new designs after #232 |
| 6 | Is a measurement on the self-hosted model needed? | Only if the self-hosted model is named as supported in 1.0.0. Otherwise state that 1.0.0 was measured with `openai/gpt-oss-120b` only |
| 7 | Smallest supported screen width | 1024 px, stated in the requirements; 768 px works without guarantee. WS3 reports what happens at 390 px |
| 8 | Dependabot and CodeQL (pull request prepared by WS4) | Merge both. Dependabot opens grouped pull requests weekly; each still needs a merge by Roberto |
| 9 | Deployment: an approval step before production, a backup before each migration, images tagged with the release version, a backup copy outside the VM, a restore drill | Restore drill and outside copy before 1.0.0 (they need the VM). Backup before a migration only when the schema version changes. Release image tags with the tag workflow. Approval step: not needed while Roberto merges every pull request himself |
| 10 | Code base (reopens two items of #205): split the seven largest files, and make `shared/` an installed package | Before 1.0: split `deployment_artifacts.py` with re-exports (about 4,500 lines moved, medium risk) and move the frontend helper functions (about 1,100 lines, low risk). After 1.0: `inlumen_api.py`, `neo4j_api.py` and the three large components (high risk; tests patch these modules or do not exist). `shared/` as a package: no. Sizes and risks are in the table under S10. No worker starts on the splits before this decision |
| 11 | Private tool network (`inlumen_tools`) on the VM | Create it; without it plugin tools on a private address are unreachable from a run on the deployed instance |
| 12 | May stored chat messages be read to measure the share of plain edits? | No. Not needed for 1.0.0; they may hold personal data |
| 13 | Does the tour ship as it is? | Yes, with its limits listed in the release notes |
| 14 | Undo every turn that ends invalid after a flagged edit; may a user leave the canvas invalid on purpose? | Keep today's behaviour for 1.0.0; both change what the design agent does and need their own measurement |
| 15 | Milestone | One milestone `v1.0.0`; Roberto creates it. The closed issues stay where they are |

## What remains before the 1.0.0 tag

This list is kept current. Today:

1. The pull requests of WS1 to WS4 are in work; none is open yet.
2. WS5 to WS9 are not started. WS7b to WS7f wait for the merges of round 1.
3. Decisions 1 to 15 are open.
4. Needs the VM or Roberto: the restore drill, the copy of the backup outside
   the VM, the generated-pipeline check and the tour on the deployed instance,
   the publication of `inlumen-agents` (1.0.0b6 is still not on PyPI), user
   acceptance, the tag, the release and the milestone.

## How this page is kept

The state columns are updated when a pull request opens, is reviewed, or is
merged. When 1.0.0 is published this page becomes a historical record, like
the beta plans.
