# inLUMEN 1.0.0 release candidate 1 (`v1.0.0-rc.1`)

> **Not released.** This is the text prepared for the release candidate
> `v1.0.0-rc.1`. No tag, release or package exists for it yet. Written on
> 2026-11-29 from the code of the integration branch of the stable work.

`v1.0.0-rc.1` is the first release candidate of the first stable version of
inLUMEN, 1.0.0. It is a pre-release: it is published so that the upgrade from
Beta 6, the full stack and the deployed instance can be checked on one fixed
version before 1.0.0. It replaces the planned `v1.0.0-beta.7` (Decision 1 of
the [plan for the first stable release](../../stable-release-plan.md#decisions-for-roberto)).

What 1.x keeps stable, and which releases get security fixes, is in the
[support and versioning policy](../../support-policy.md). How to upgrade from
Beta 6 is in the [upgrade guide](../../upgrade.md); what the candidate reads
and writes is in the [compatibility statement](compatibility.md).

Versions: inLUMEN `v1.0.0-rc.1`; Python packages `inlumen-agents`,
`inlumen-codegen-service` and `inlumen-runner-service` `1.0.0rc1` (PEP 440);
frontend `1.0.0-rc.1`. Formats: Project JSON `inlumen.project@2`, artifact
contract `@4`, bundle manifest `@3`, run spec `@4`, Task package version 1,
public API `/api/v1`, database schema version 1.

## New since Beta 6

### Features merged to `main` after Beta 6

These were merged and deployed to the reference instance between 2026-11-27
and 2026-11-28 ([release plan](../../release-plan.md#scope-merged-since-beta-6)).

- **Design from a deployment artifact.** **Import** accepts an inLUMEN bundle
  ZIP (or its manifest) and an Argo workflow of any origin. Argo conditions
  become Condition steps, loops become Parallel Map → task → Collect, and a
  nested template is expanded one level deep. Task code, Source data and step
  parameters of a bundle are attached. No model is used, and nothing in the
  file is run (#220, #225, #228).
- **Design from code.** A ZIP of code is read by the design agent after you
  agree to the list of files that are sent; one model call. The input file of
  each Source is attached from the ZIP (#221, #226, #229).
- **Undo after an import.** The message after an import has an **Undo**
  button (#226).
- **Design agent.** An edit that is not valid alone is undone and explained
  without a repair round (#217, #231). A plain delete, clear or connect is one
  small model call; `INLUMEN_DESIGN_FAST_EDITS=0` turns this off (#218). One
  call of the full agent is about 9% smaller (#232).
- **First-use tour** of the workspace, started again from **Help** (#234).
- **Plugins.** A pipeline run joins the Docker network named by
  `INLUMEN_RUN_TOOL_NETWORK` (default `inlumen_tools`) when it exists, so that
  a tool on a private address is reachable from a run (#215).
- **Maintenance.** The file hand-off code shipped in bundles exists once; one
  CORS hook for the Flask applications; settings shared by the two Compose
  files are in `docker-compose.base.yml` (#219, #233, #235).

### Defects found on the candidate and fixed

The checks of 29 November 2026 (verification record, "Defects found") found
three defects in imports. They are fixed in pull request #275
(`claude/stable-candidate-fixes`).

- **D1.** Importing a design while a saved version was active could write the
  imported design, without its files, into that version. After an import,
  Main is now the active version, and the saved version keeps its graph and
  files. The **Undo** of such an import gives Main back its earlier content
  and opens the saved version again.
- **D2.** Importing a bundle did not restore the secret parameters of a step,
  so a run went on without the secret. The imported step now declares its
  secret parameters without values, and the import message names them.
- **D4.** A Project JSON from another installation, with references to files,
  could not be saved (HTTP 500), and the **Undo** of its import was not saved.
  The import now names the referenced files that do not exist in this
  installation and leaves them out ("These files are not in this installation
  and were left out: ..."); the design and its **Undo** are saved.

What changes for a user:

- A run is now refused at start when a step declares a secret parameter that
  has no stored value, including runs that would reuse a cached result of
  that step and runs started from a later step with `rerun_from`. Enter the
  value in the step's parameters, or mark the parameter **Not sensitive**.
  This holds for every Task step, not only imported ones; before, such a run
  went on without the value. Plugin steps keep their own check.
- A parameter marked **Not sensitive** is respected: it is no longer taken
  for a secret because of its name (for example `token_limit`).
- An autosave into a version that is not the active one is refused (HTTP 409);
  the editor then reads which version is active and does not write.
- A version save that meets a file missing from the storage answers 422 with
  the step and file name, instead of 500.

### Work for the first stable release

- **Upgrade and schema version.** The database records its schema version in
  the table `schema_version`. `migrate.py` applies numbered steps in one
  transaction and waits at most 60 seconds for its locks; a database newer
  than the release gives a warning, so an older 1.x can start after a
  rollback. Step 1 is the schema of 1.0.0; on a Beta 6 database it only adds
  the tables that are missing and changes no data. Within 1.x every step only
  adds. CI upgrades a frozen Beta 6 schema and compares it with a new one
  ([Migrations](../../migrations/README.md)) (#241).
- **Formats.** Frozen Project JSON files and a frozen OpenAPI document
  (`contracts/openapi-v1.json`), with tests that fail on an incompatible
  change. The new bundle import refuses a manifest version other than
  `inlumen.deployment-bundle@1` to `@3` with a message that names the
  supported versions. The rule for changes within Task package v1 is written down
  ([format reference](../../reference/formats.md)) (#241).
- **Library API.** `inlumen-agents` declares its public API (`__all__`; a test
  pins the names and the signatures of the entry points), ships `py.typed`,
  has a changelog and a stability statement, and is tested on Python 3.11 and
  3.12 ([library changelog](../../../packages/agents/CHANGELOG.md)) (#244, #237).
- **Security hardening.** Every route under `/api/admin/` needs the admin
  role by rule, and a test walks the routes of the four Flask applications.
  With authentication on, the backend refuses to start without
  `CORS_ALLOWED_ORIGINS`. Answers with status 500 or higher no longer carry
  the text of an exception. Values in the Neo4j queries of the design agent
  are query parameters. Dependency upgrades remove the known advisories of the
  three Python locks, and the Python dependency audit now blocks in CI
  (#240, #242, #247, #260, #265).
- **Sandbox.** During code generation, generated code runs as a user without
  root rights (65532:65532 when the service runs as root, as in the shipped
  Compose files), with a read-only root file system, no capabilities,
  `no-new-privileges`, at most 256 processes and a 256 MB `/tmp`.
  `CODEGEN_SANDBOX_USER` sets another user
  ([hardening guide](../../hardening-and-operations.md#sandbox-user-and-container-limits)) (#261).
- **Errors and request reference.** Every error of the backend is answered in
  JSON with a request id. A failed server request shows a reference in the
  editor, for example "(Reference: 01234567)", which finds the request in the
  backend log ([troubleshooting](../../troubleshooting.md#find-a-failed-request-in-the-log)).
  Failures that were only written to the browser console are shown. Reads stop
  after 30 seconds without an answer (5 minutes for downloads); writes are not
  stopped (#239, #240, #253).
- **Accessibility.** A library item can be added to the canvas with the
  keyboard. Accessibility checks (axe) cover the editor, the dialogs and each
  step of the tour, and an accessibility lint runs on the frontend. The
  primary colour and the text colours reach a contrast of 4.5:1 in both
  themes, checked by a test. Browser tests check the widths 1024 px and
  768 px (#239, #245, #255).
- **Deployment.** The deploy takes a backup before a migration with pending
  steps, and stops if that backup fails. It creates the `inlumen_tools`
  network when it is missing. Pushing a tag `v<version>` adds the tag
  `<version>` to the published images of that commit (#262, #263, #264).
- **Documentation.** Root README, requirements, user guide, format reference,
  upgrade guide, troubleshooting, contribution guide, changelog, and the
  support and versioning policy. Release records are in `docs/releases/`
  (#243, #246, and this release's documentation pull requests).
- **Code base.** The deployment export (about 5,400 lines) is split into
  modules with re-exports; the bundles built for nine test designs are the
  same, byte for byte. Helper functions of the large frontend components are
  in their own modules. Modules and public functions have docstrings in the
  backend, the library, the services and the frontend; dead code and
  `print()` calls were removed; CI checks for unused code in the frontend and
  reports it for Python. Dependabot and CodeQL are set up
  ([repository structure](../../repository-structure.md)) (#238, #248, #250 to #259).

## What an operator does at upgrade

In this order. The [upgrade guide](../../upgrade.md) has the details and says
which steps were checked.

1. [ ] Read the [upgrade guide](../../upgrade.md) and the
   [compatibility statement](compatibility.md).
2. [ ] Back up. On the reference VM the deploy backs up by itself before the
   migration (snapshot tag `pre-migration`): make sure that the user of the
   GitHub runner owns the restic repository folder (in practice it is the
   user of the weekly backup, because `backup_vm.sh` runs `chmod 700` on that
   folder), reads the password file (`~/.config/inlumen-backup/restic-password`
   or `INLUMEN_RESTIC_PASSWORD_FILE`) and may run `docker`. The repository
   must exist (created once with `scripts/backup_vm.sh --init`). Otherwise
   the deploy stops before the migration. If you set `INLUMEN_BACKUP_TIMEOUT`,
   keep it from 1 to 1800; another value stops the deploy. Do not set
   `INLUMEN_DEPLOY_WITHOUT_BACKUP` in the environment of the runner. On another installation,
   run `scripts/backup_volumes.py backup` and `verify`. Keep
   `INLUMEN_SECRET_ENCRYPTION_KEY` apart from the backup.
3. [ ] With authentication on: check that the backend host reaches the
   Keycloak signing keys without a redirect,
   `curl -sI "$KEYCLOAK_JWKS_URL"` must answer `200`. The upgraded pyjwt
   (2.15.0) does not follow redirects there; with a redirect, every request
   that checks a token is answered with 503 (from step 8 of the
   [merge order](../../stable-release-plan.md#order-of-merges)).
4. [ ] With authentication on and a backend that is not started by the shipped
   Compose files: set `CORS_ALLOWED_ORIGINS` to the browser origins of the
   frontend. `docker-compose-prod.yml` sets it from `INLUMEN_PUBLIC_URL`.
5. [ ] Keep `docker-compose.base.yml` next to `docker-compose-prod.yml`; the
   production file needs it.
6. [ ] If plugin tools run on a private Docker network: make sure that the
   network named by `INLUMEN_RUN_TOOL_NETWORK` (default `inlumen_tools`)
   exists. The deploy script on the VM creates it.
7. [ ] Update and start. In production the `migrate` service creates
   `schema_version` and applies step 1; its log ends with
   `inLUMEN database schema is ready (this release knows version 1)`. In
   development, run `docker compose exec backend python migrate.py` once to
   record the version.
8. [ ] Check `docker compose ps`, the `/ready` endpoint and the table
   `schema_version` (one row, version 1).
9. [ ] Open each saved pipeline and version, check attached files, secrets and
   LLM settings, and run one pipeline before you remove the backup.
10. [ ] Collect stderr of the backend as well as stdout: the backend now
    logs through Python logging to stderr, where it printed to stdout before.
11. [ ] Tell users that server errors now end with a reference, and find
    reported references in the backend log
    (`docker compose logs backend | grep '"request_id": "<reference>'`).

## Known limits

From the [plan for the first stable release](../../stable-release-plan.md)
and the [release plan](../../release-plan.md#risks-and-unverified-points).

**Deployment and security**

- The code generation service holds the Docker socket of its host; treat it
  as privileged infrastructure. Traffic between the services is plain HTTP on
  the private network; TLS ends at the proxy in front of the frontend.
- The container that installs the requirements of a generated step has
  network access and a writable root file system.
- `CODEGEN_SANDBOX_USER` is not passed by the Compose files; to use it, add it
  to the environment of the `codegen` service.
- The schema version covers the backend tables only. The runner and the code
  generation service create six tables of their own in the same database;
  stored graphs in Neo4j carry no format version.
- A restore from the restic backup has not been carried out on the reference
  VM, and the backup repository is on the same disk as the data.
- Every merge to `main` is deployed without an approval step.
- After a key rotation in Keycloak, the backend can answer 401 for up to
  30 seconds.
- No error tracking, no metrics and no load benchmark.

**Interface**

- The smallest supported screen width is 1024 px. At 768 px the editor works
  with small defects; a phone is not supported.
- The interface was not tried with a screen reader.
- The tour opens once per browser, not once per user. Versions, Settings and
  the provenance button are not in the tour. With the Chat panel open, the
  pop-up of the canvas step lies partly over that panel; Inspector and Chat
  share one slot, so one of their two steps points at the header button; a
  dialog opened by code during the tour would lie under the dimmed layer. The
  tour was not tried on narrow screens by a person.
- The fixed replies of the design agent are in English, whatever the language
  of the request. The interface is not translated.

**Design agent and imports**

- All model measurements used one model, `openai/gpt-oss-120b`, with low
  reasoning effort. Model quality is not promised.
- A request that the router wrongly takes for a plain delete is applied as a
  delete. Keep **Preview graph changes** on as a safeguard.
- The undo of a turn with only flagged edits cannot tell "the agent declined"
  from "the agent stopped half-way".
- A design from code is the model's reading of the code; two runs can give
  different designs. Text hidden in a code ZIP can influence the design. The
  first line of a table is sent to the model. Task code is never attached
  from a code ZIP; one file per Source; nothing over 50 MiB.
- Bundle import: no rollback if attaching fails part-way; input files in
  subfolders are not attached.
- Argo import: Source and Destination are guessed from position.
- **Check endpoint** of a plugin tests from the backend, not from a run; it
  can pass for a tool that a run cannot reach.

**File references of imported designs**

- A file entry of an imported design that holds only a file name, without a
  bucket, is looked up in this installation's storage for the same step id.
  A Project JSON from another installation can therefore match an unrelated
  file that exists here under the same step id and name.
- Secrets are stored by step id: an imported step with the same id and
  parameter name as a step whose secret is still stored uses that value.

**Not in 1.0.0**

Nested reusable pipelines, running Argo workflows from inLUMEN, GPU resource
profiles, a separate host or a rootless runtime for code generation, and the
compliance agents (#9).

## What was checked, and what is not verified yet

The checks on this candidate were made on 29 November 2026 on one machine
(macOS, arm64, Docker Engine 29.8.0) and are recorded in the verification
record of this release (`verification.md` in this folder). In short:

- **In-place upgrade from Beta 6** with the [upgrade guide](../../upgrade.md):
  all data equal after the upgrade (design, files, node secret, model
  configuration, versions, reusable pipeline, plugin, run history), the
  secret decrypts, run, version restore and bundle import work. Rollback to
  Beta 6 on the upgraded database worked. Limits: local mode, one workspace,
  no Keycloak, the development Compose file. See the
  [compatibility statement](compatibility.md#result-of-the-upgrade-check).
- **Fresh installation** from the [walkthrough](../../prototype-quickstart.md):
  all services started, the example ran (3 orders, 49.75), and
  `scripts/verify_quickstart.py --materialize` passed. Files were attached and
  the run started through the HTTP endpoints of the editor, not by clicking.
- **Release gates without a model, the VM or the owner:** the regression
  suites of all components, the PostgreSQL integration tests, the sandbox as
  a non-root user with real Docker, the deterministic quickstart, the source
  archive, the bundle round trip in the browser, undo after an import, and the
  isolation of the tool network passed.

Not checked on this candidate:

- one run with a real model (design, code generation and the sandbox with
  generated code); the steps for the owner are in the verification record;
- the Argo bundle on a local Kubernetes cluster, the import of Argo
  workflows and of a ZIP of code on the canvas, a plugin run on the private
  network, and a Parallel Map bundle round trip;
- the deployed instance, including the generated-pipeline check and the tour
  there;
- several workspaces and Keycloak login; an upgrade with the production file;
- x86-64 hosts and Windows; a screen reader;
- a restore drill and a copy of the backup outside the VM;
- user acceptance;
- one ServiceCraftBench run and the deployment success rate on
  `evals/pipeline-intents` (Decisions 4 and 5);
- `inlumen-agents` 1.0.0rc1 is not on PyPI (only development builds up to
  1.0.0b6.dev6 are).
