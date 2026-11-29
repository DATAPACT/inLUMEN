# inLUMEN 1.0.0 (`v1.0.0`)

Released on 2026-11-29. The first stable version of inLUMEN.

1.0.0 follows the release candidate [`v1.0.0-rc.1`](../v1.0.0-rc.1/release-notes.md),
tagged on 2026-11-29. Compared with the candidate, 1.0.0 changes the version
numbers to 1.0.0 and the documentation to the stable status. The changes
marked "after the candidate text" below were merged before the candidate was
tagged, but after its release notes were written, so they are not in those
notes.

What 1.x keeps stable, and which releases get security fixes, is in the
[support and versioning policy](../../support-policy.md). How to upgrade from
Beta 6 is in the [upgrade guide](../../upgrade.md); what 1.0.0 reads and
writes is in the [compatibility statement](compatibility.md). Read the section
[Not verified in this release](#not-verified-in-this-release) before you
install or upgrade.

Versions: inLUMEN `v1.0.0`; Python packages `inlumen-agents`,
`inlumen-codegen-service` and `inlumen-runner-service` `1.0.0`; frontend
`1.0.0`; the backend has no version field. Formats: Project JSON
`inlumen.project@2`, artifact contract `@4`, bundle manifest `@3`, run spec
`@4`, Task package version 1, public API `/api/v1`, database schema version 1.

## What 1.0.0 contains compared with Beta 6

Compared with the tag `v1.0.0-beta.6` (2026-11-27). The full list, with the
pull requests, is in the [release notes of the candidate](../v1.0.0-rc.1/release-notes.md#new-since-beta-6);
the main points are:

### Features

- **Design from a deployment artifact.** **Import** accepts an inLUMEN bundle
  ZIP (or its manifest) and an Argo workflow of any origin. Task code, Source
  data and step parameters of a bundle are attached. No model is used, and
  nothing in the file is run (#220, #225, #228).
- **Design from code.** A ZIP of code is read by the design agent after you
  agree to the list of files that are sent; one model call. The input file of
  each Source is attached from the ZIP (#221, #226, #229).
- **Undo after an import** (#226).
- **Design agent.** An edit that is not valid alone is undone and explained
  without a repair round; a plain delete, clear or connect is one small model
  call (`INLUMEN_DESIGN_FAST_EDITS=0` turns this off); one call of the full
  agent is about 9% smaller (#217, #218, #231, #232).
- **First-use tour** of the workspace, started again from **Help** (#234).
- **Delete by right click and with the Delete key** (after the candidate
  text, #279). A right click on a step or a connection opens a menu with
  **Delete step**, **Delete N steps** for a selection of several steps, or
  **Delete connection**. The menu also opens with the context-menu key or
  Shift+F10 on a focused step. The Delete key now deletes the selection, as
  Backspace did before; neither key deletes anything while the focus is in a
  text field, a dialog or the canvas toolbar. **Undo** brings a deleted step
  back. See the [user guide](../../user-guide.md#1-design-a-pipeline-by-hand).
- **Two new tour steps** (after the candidate text, #279): **Add a step**
  (drag an item onto the canvas, or Tab to it and press Enter or Space) and
  **Delete a step**. The tour now has 10 steps. A user who has already
  finished or skipped the tour does not see it again by itself; it can be
  started from **Help**.
- **Plugins.** A pipeline run joins the Docker network named by
  `INLUMEN_RUN_TOOL_NETWORK` (default `inlumen_tools`) when it exists (#215).

### Defects found on the candidate and fixed

Fixed in pull request #275 before the candidate was tagged: D1 (an import
while a saved version was active could write into that version without its
files), D2 (bundle import did not restore the secret parameters of a step)
and D4 (a Project JSON from another installation with file references could
not be saved). A run is now refused at start when a step declares a secret
parameter without a stored value. Details are in the
[candidate's release notes](../v1.0.0-rc.1/release-notes.md#defects-found-on-the-candidate-and-fixed).

### Work for the stable release

- **Upgrade and schema version.** The database records its schema version in
  the table `schema_version`; `migrate.py` applies numbered steps. Step 1 is
  the schema of 1.0.0; on a Beta 6 database it only adds missing tables and
  changes no data (#241).
- **Formats.** Frozen Project JSON files and a frozen OpenAPI document
  (`contracts/openapi-v1.json`), with tests that fail on an incompatible
  change ([format reference](../../reference/formats.md)) (#241).
- **Library.** `inlumen-agents` declares its public API, ships `py.typed`,
  has a changelog and a stability statement, and is tested on Python 3.11 and
  3.12 ([library changelog](../../../packages/agents/CHANGELOG.md)) (#237,
  #244). Its classifier is now "Development Status :: 5 - Production/Stable".
- **Security.** Admin routes need the admin role; the backend refuses
  to start with authentication on and without `CORS_ALLOWED_ORIGINS`; server
  errors carry no exception text; dependency advisories of the Python locks
  removed; the Python dependency audit blocks in CI; the real findings of the
  first CodeQL scan fixed (#240, #242, #247, #260, #265, #277).
- **Sandbox.** During code generation, generated code runs as a user without
  root rights (65532:65532 when the service runs as root), with a read-only
  root file system, no capabilities and limits on processes and `/tmp`.
  `CODEGEN_SANDBOX_USER` in `.env` sets another user; the Compose files pass
  it to the service (#269) ([hardening guide](../../hardening-and-operations.md#sandbox-user-and-container-limits)) (#261).
- **Errors.** Every backend error is answered in JSON with a request id; the
  editor shows a reference that finds the request in the log
  ([troubleshooting](../../troubleshooting.md#find-a-failed-request-in-the-log))
  (#239, #240, #253).
- **Accessibility.** Keyboard access to the component library, axe checks of
  the editor, dialogs and tour, contrast of 4.5:1 in both themes, browser tests
  at 1024 px and 768 px (#239, #245, #255).
- **Deployment.** The deploy takes **no backup** and runs no schema check, so
  that it stays short (#262). Backups are weekly (`scripts/backup_vm.sh` from
  cron on the reference VM), and you run `scripts/backup_vm.sh` by hand before
  a risky migration, such as the upgrade from Beta 6. A rollback of the deploy
  puts back the previous images but does not undo a schema step; restoring the
  data needs a backup. `migrate.py --pending` shows by hand whether a deploy
  will apply a schema step. The deploy puts the previous version back when the
  job is cancelled, and creates the `inlumen_tools` network (#262, #263, #264).
- **Documentation and code base.** User guide, format reference, upgrade
  guide, troubleshooting, contribution guide, changelog, support policy;
  the deployment export split into modules; docstrings; dead code removed;
  the Python lint step blocks in CI (#238, #243, #246, #248, #250 to #259,
  #269).

## Upgrade path

- **From Beta 6:** an in-place upgrade with the [upgrade guide](../../upgrade.md).
  Back up first (the deploy takes no backup, and this upgrade applies schema
  step 1), review the settings, update, start, run `migrate.py` (the
  production `migrate` service does this), check `schema_version` (one row,
  version 1) and the data. The operator checklist is in the
  [candidate's release notes](../v1.0.0-rc.1/release-notes.md#what-an-operator-does-at-upgrade);
  it applies to 1.0.0 unchanged.
- **From `v1.0.0-rc.1`:** no schema step is applied (both have schema
  version 1). Update the images or the checkout to `v1.0.0`.
- **From Beta 5 or earlier:** upgrade to Beta 6 first, as its release notes
  describe, then follow the upgrade guide. Packages generated with Beta 5 or
  earlier must be regenerated.
- **Rollback:** the code and images can be set back, the data cannot. An
  earlier 1.x release works on a newer 1.x database. To go back to the data
  before the upgrade, restore the backup taken before it.

## Formats

| Format | Version written | Versions read |
|---|---|---|
| Project JSON | `inlumen.project@2` | `@2`, and the older canvas export without a version |
| Artifact contract | `inlumen.artifact-contract@4` | `@4`, `@3` |
| Bundle manifest | `inlumen.deployment-bundle@3` | `@1` to `@3` |
| Run spec | `inlumen.run-spec@4` | `@1` to `@4` |
| Task package | version 1 | version 1 |
| Public API | `/api/v1` | — |
| Database schema | version 1 | version 1; a newer version gives a warning |

The full table, with what happens to an unknown version, is in the
[compatibility statement](compatibility.md).

## The 1.x promise

From the [support and versioning policy](../../support-policy.md):

- inLUMEN follows semantic versioning from 1.0.0. A patch release fixes
  defects and changes no format; a minor release adds features, and files and
  API calls that worked with an earlier 1.x keep working; only a major release
  may change what is listed as stable.
- Stable in 1.x: Project JSON `@2`, artifact contract `@4` and bundle manifest
  `@3`, Task package version 1, the public API `/api/v1` and its OpenAPI
  document, the declared public API of `inlumen-agents`, and an in-place
  upgrade from every 1.x release to a later one (the schema version covers
  the backend tables only).
- Not promised: the internal routes outside `/api/v1`, generated code that is
  the same between versions or runs, and the quality of model results.
- Security fixes are made for the latest 1.x release only. The betas and the
  release candidate get no fixes.

## Known limits

The known limits of the candidate apply to 1.0.0 unchanged; they are listed in
the [candidate's release notes](../v1.0.0-rc.1/release-notes.md#known-limits).
The main ones: the code generation service holds the Docker socket of its
host; traffic between the services is plain HTTP on the private network; the
container that installs the requirements of a generated step has network
access; the schema version does not cover the six tables of the runner and
the code generation service, nor the graphs in Neo4j; the backup repository
on the reference VM is on the same disk as the data; every merge to `main` is
deployed without an approval step; no error tracking and no metrics; the
smallest supported screen width is 1024 px; the fixed replies of the design
agent are in English; all model measurements used one model,
`openai/gpt-oss-120b`.

Also from #279: the physical context-menu key was not tried on Windows or
Linux, and the delete menu was not tried in Firefox or Safari.

## Not verified in this release

The checks of the candidate are recorded in its
[verification record](../v1.0.0-rc.1/verification.md). 1.0.0 has no
verification record of its own: its code is the code of the candidate. The
following was **not** verified, for the candidate or for 1.0.0.

- **Real-model run: done after the release, once.** At the time of the
  release no pipeline generated with a real model had been run in the non-root
  sandbox (#261). On 29 November 2026 one small pipeline was designed and
  generated with `openai/gpt-oss-120b` on the code of `v1.0.0`; it passed the
  validation in the sandbox as user `65532:65532` and ran to the end
  ([record](real-model-run.md)). This is one pipeline on one machine, not a
  success rate. If code generation fails in your deployment, set
  `CODEGEN_SANDBOX_USER` in `.env` (the Compose files pass it to the `codegen`
  service, #269) as the
  [hardening guide](../../hardening-and-operations.md#sandbox-user-and-container-limits)
  describes, or report it as an issue.
- **The candidate checks were made in local mode with one workspace only.**
  The in-place upgrade from Beta 6 and the fresh installation passed with
  `AUTH_ENABLED=false`, one workspace and the development Compose file, on one
  machine (macOS, arm64). They were not made with Keycloak and several
  workspaces, and not with the production Compose file (its `migrate` service
  and `backup_vm.sh`).
- **No Argo bundle was run on a cluster.** The import of Argo workflows (from
  inLUMEN or of other origin) and of a ZIP of code on the canvas, a plugin run
  on the private tool network, a bundle with Task parameters and a Parallel
  Map bundle round trip were not checked either.
- **No restore drill.** A restore from the restic backup has not been carried
  out on the reference VM, and no copy of the backup is kept outside the VM.
- **No screen-reader test.** The interface was checked with axe and with the
  keyboard, not with a screen reader.
- **No user acceptance test.**
- **ServiceCraftBench and the deployment success rate were not measured,
  for the candidate or for 1.0.0** (Decisions 4 and 5 of the
  [plan for the first stable release](../../stable-release-plan.md#decisions)).
- **The candidate was public for less than a day** before 1.0.0. Both were
  tagged on 2026-11-29, so the candidate had almost no use outside the
  checks above.
- **The deployed instance** is not covered by the verification record: the
  generated-pipeline check and the tour were not checked there.
- **x86-64 hosts and Windows** were not checked; the tool network isolation
  was checked on Docker Desktop arm64 only, not on Linux.
- **`inlumen-agents` 1.0.0 was not on PyPI at the time of the release.** It
  was published there later on the same day, 2026-11-29, built from the tag
  `v1.0.0` (see the [library README](../../../packages/agents/README.md#install)).

**Code scanning:** the API lists 0 open alerts on `main`; pull request #277
fixed 29 alerts and gives the reason for each of the 20 judged false
positives.
