# Release candidate v1.0.0-rc.1: verification record

Checked code: branch `claude/stable-integration-2` at
`a802f3c52bd7a0ac2362c0e58c366f56adaf3f87` (draft PR
[#266](https://github.com/DATAPACT/inLUMEN/pull/266): all open pull requests of
the stable work merged together). The upgrade guide followed is
`docs/upgrade.md` of PR [#268](https://github.com/DATAPACT/inLUMEN/pull/268)
(commit `b4d7e06`). The tag `v1.0.0-rc.1` did not exist during these checks;
it was created later on 29 November 2026. This page records what was observed
on 29 November 2026.

## Summary

| Check | Result |
|---|---|
| 1. In-place upgrade from Beta 6 with `docs/upgrade.md` (local mode, development file) | Passed: all data equal after the upgrade, secret decrypts, run, restore and bundle import work; rollback to Beta 6 works. Four places in the guide to correct; defects D1 and D2 found in bundle import |
| 2. Fresh installation from the quickstart | Passed, with the deviations listed; `verify_quickstart.py --materialize` passed (3 orders, 49.75) |
| 3. Release gates without model, VM or owner | 8 gates passed; the Argo bundle on k3d and several import gates not run; D4 found |
| 4. One real-model run | Not done: the owner's backend container has no Docker socket and no `httpx`, so the candidate's code generation and sandbox cannot run there unchanged |

## Environment

| Item | Value |
|---|---|
| Machine | Apple silicon laptop, `arm64`, macOS 26.7.3, 18 GiB memory |
| Docker | Engine 29.8.0 (`linux/arm64`, 12 CPUs and 7.7 GiB for Docker), Compose v5.5.1 |
| Python on the host | 3.15.0 |
| Isolation | Every stack ran as the Compose project `inlumen-rc1check`, with an override file that replaces the fixed container names, image tags and network name of the repository Compose files and puts Neo4j and MinIO on named volumes; host ports 5101, 8180, 55433, 17474, 17687, 19000, 19099; its own validation folder `/tmp/inlumen-rc1check-workspaces`, model store volume and tool network name. `.env` written from `.env.example` with generated tokens, as the quickstart does. The owner's running stack was not touched. |

## Check 1: in-place upgrade from Beta 6

**What was done.** Beta 6 was built from the tag `v1.0.0-beta.6`
(`f61689b`) in a scratch git worktree (the published images were not used) and
started with the development Compose file in local mode
(`AUTH_ENABLED=false`). Several workspaces need Keycloak; the repository has no
documented way to run Keycloak locally, so the check used the single local
workspace.

State was created through the HTTP API of the Beta 6 stack only:

- a design with 5 steps and 4 connections: the order-summary example
  (Orders CSV → Summarize orders → Summary JSON) and a second branch
  (Orders CSV → Count customers → Customers JSON), both Tasks with hand-written
  `main.py` and `inlumen.task.json`;
- 5 attached files (`orders.csv` and the code of the two Tasks);
- a node secret `api_token` on Summarize orders (a generated test value); the
  step writes the SHA-256 of the secret it receives into `summary.json`, so a
  run shows whether the secret decrypts without printing it;
- a model configuration (provider openrouter, model `openai/gpt-oss-120b`) with
  the fake key `sk-test-not-a-key`;
- a saved version `Order summary example`, a reusable pipeline `Order summary`,
  and the example plugin `examples/plugins/text-anonymizer.plugin.json`
  (3 plugins listed: this one and the 2 shipped with Beta 6);
- one run, without a model: succeeded in 25 s, 3 orders, total 49.75, 3
  customers, and the expected SHA-256 of the secret.

The Project JSON of the canvas was exported with the **JSON** button of the
editor (Playwright).

Then `docs/upgrade.md` was followed as written, for "another Compose
installation" with the development file:

1. Step 1: `python scripts/backup_volumes.py backup <folder> --project inlumen-rc1check`
   and `verify` (both exit 0; 9 volumes).
2. Step 2: nothing to change in local mode.
3. Step 3: `git fetch origin`, `git checkout` of the candidate commit,
   `docker compose up -d --build`, then
   `docker compose exec backend python migrate.py`.

**Result after the upgrade.**

| Item | Result |
|---|---|
| `migrate.py --pending` before | exit 3, "steps pending: 1" |
| `migrate.py` | exit 0, "steps applied: 1", "schema is ready (this release knows version 1)"; a second run applies nothing; `--pending` then exits 0 |
| `schema_version` | one row: `1`, "Schema as created by inLUMEN 1.0.0" |
| Tables | 18 before, 25 after: `schema_version` and the 6 `chat_*` tables (local mode keeps conversations in `backend/state/conversations.sqlite3`, so these tables were not there before) |
| Design, files, secret, plugins, model configuration, versions, reusable pipeline, earlier run | all equal to the state before the upgrade (counts, canonical graph checksum, SHA-256 of each of the 5 files, reusable definition checksum, run status) |
| Project JSON exported again | identical except `project.exported_at` |
| Secret | decrypts: the run after the upgrade wrote the expected SHA-256 |
| Model configuration | listed, `has_api_key: true` |
| Version restore | HTTP 200, 5 steps, 4 connections, 5 files with the same checksums |
| Reusable pipeline | listed, definition opens (HTTP 200), same checksum |
| Run | succeeded in 20 s, same outputs as on Beta 6 |
| Bundle export and import | the tested snapshot of the Beta 6 run (`inlumen.deployment-bundle@3`) imported with the **Import** button of the candidate: 5 steps, 4 connections, code and data attached with the same checksums (plus two empty `requirements.txt`); a run of the imported design succeeded. Two defects, see D1 and D2 |
| Logs of backend, runner and codegen | no error; Neo4j `UnknownPropertyKeyWarning` notices only |

**Rollback to Beta 6.** The code was switched back to `v1.0.0-beta.6`
(`git checkout`, `docker compose up -d --build`) on the upgraded database, after
a version had been saved and a run made with the candidate. Beta 6 started; the
design, files, secret, plugins, model configuration, three versions, the
reusable pipeline and the run history were equal to the state just before the
rollback; a version restore and a run (with the secret) succeeded; the logs had
no error. The table `schema_version` stays and Beta 6 does not read it. The
guide marks this case "not checked"; it can now say what was observed here.

**Places where the guide is wrong, unclear or missing a step.**

1. *Backup of a development installation is incomplete (D3).* Step 1 sends
   other Compose installations to `scripts/backup_volumes.py`, which archives
   named volumes only. With the shipped `docker-compose.yml`, Neo4j
   (`./neo4j_data_volume`), MinIO (`./minio_data`) and `backend/state/` are
   folders in the checkout. `backend/state/node-secrets.key` is the key of the
   node secrets and model credentials when `INLUMEN_SECRET_ENCRYPTION_KEY` is not
   set, which is the case in the development file; the guide names only
   `INLUMEN_SECRET_ENCRYPTION_KEY`. `docs/hardening-and-operations.md` says that
   bind mounts are not covered, but the upgrade guide does not. This check used
   named volumes for Neo4j and MinIO, so its backup held them.
2. *No "stop" step.* Step 3 goes from `git checkout` to `up -d --build` with the
   old containers still running. This worked (Compose recreates the services),
   but the guide does not say whether to stop first.
3. *`backup_volumes.py verify` prints nothing on success*; only the exit code
   tells the result.
4. The table "What is known" and the rollback section still say "not checked"
   for attached files, node secrets, LLM settings, reusable pipelines, run
   history and the rollback to Beta 6; they were checked here in local mode on
   one machine.

Evidence: [upgrade-beta6-to-rc1.json](evidence/upgrade-beta6-to-rc1.json),
the two Project JSON exports
([Beta 6](evidence/upgrade-beta6-project.json),
[candidate](evidence/upgrade-rc1-project.json)), screenshots
[editor after the upgrade](evidence/upgrade-rc1-editor.png) and
[after the bundle import](evidence/upgrade-rc1-import-beta6-bundle.png).

## Check 4: one real-model run

**Not done.** The owner's rule allows a real-model check only with
`openai/gpt-oss-120b` through the stored configuration
`34fde174-22e2-45b1-9776-1bb553df6106`, read in place inside the local
`inlumen_backend` container, so that the key never leaves that process, and
only if the run (a) uses the candidate's code, (b) reads the credential there,
(c) writes nothing to the owner's canvas, graph, storage or conversation tables
and (d) restarts nothing. The investigation was read-only (code reading, and
`docker exec` commands that only list or import):

| Question | Finding |
|---|---|
| How is the credential resolved? | `backend/llm/llm_credential_store.py`: `get_llm_credential(config_id)` reads `llm_credentials` for the current workspace (local mode: the fixed local workspace; the owner's backend has `AUTH_ENABLED=false`) and decrypts it with `auth.node_secrets._fernet()`. `INLUMEN_SECRET_ENCRYPTION_KEY` is not set there; the key is the file `/usr/inlumen/state/node-secrets.key` (present). A one-off `docker exec` process could read it in place; condition (b) can be met. |
| Can the candidate's library run there? | Design (`inlumen.design`): its dependencies (`autogen-agentchat`/`autogen-ext` 0.7.5, `pydantic` 2.13.5) are installed. Code generation (`inlumen.codegen.run`): **no**. `inlumen/codegen/llm.py` and `sandbox.py` import `httpx`, which is not installed in the owner's backend image (`ModuleNotFoundError: No module named 'httpx'`). Installing it, or copying a third-party package into the container, changes the container. |
| Can that process reach a Docker daemon for the sandbox? | **No.** The backend service of `docker-compose.yml` mounts no Docker socket; `/var/run/docker.sock` does not exist in `inlumen_backend` and `DOCKER_HOST` is not set; `docker.from_env().ping()` fails. The process runs as root (uid 0). In the shipped topology only the codegen service has the socket. |
| Could the stored key be used through the owner's codegen service instead? | Not within the rule: the key would leave the backend process, and the generation job would be written to the owner's `pipeline_generation_jobs` table. |

Because code generation and the sandbox cannot run in that process without
changing the container, conditions (a) and the sandbox part of the run cannot be
met. No model was called, and nothing was copied into the owner's containers.

**Steps for the owner to do it by hand** (one repetition, low token cost):

1. Bring a stack to the candidate code (for example the local stack after the
   pull requests are merged, or a separate stack where you enter the key
   yourself), then `docker compose exec backend python migrate.py`.
2. In the editor, select the model configuration with `openai/gpt-oss-120b`
   (provider openrouter, `https://openrouter.ai/api/v1`) for chat and code
   generation.
3. On an empty canvas, ask the chat for a small pipeline, for example: "Read a
   CSV file of orders with the columns order_id and amount, compute the number
   of orders and the total amount, and write them to summary.json." Attach
   `examples/order-summary/orders.csv` to the Source.
4. Generate the code of all steps. While the check runs, list the sandbox
   containers and their user:
   `docker ps --format '{{.ID}} {{.Image}} {{.Command}}'` and
   `docker inspect -f '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.PidsLimit}}' <id>`.
   With the shipped Compose files the user should be `65532:65532`, with a
   read-only root file system and a limit of 256 processes
   (`docs/hardening-and-operations.md`).
5. Run the pipeline and download `summary.json` (expected: 3 orders, 49.75).
6. Record the tokens and the time of the generation (the generation record in
   the codegen service and the request records in the backend log), the model,
   the run id and status, and the sandbox user, in this file.

A sandbox run of hand-written code without a model, which shows the sandbox
user, is part of check 2.

## Check 2: fresh installation from the quickstart

**What was done.** `docs/prototype-quickstart.md` of PR #268 and the root
README were followed in a new clone:
`git clone https://github.com/DATAPACT/inLUMEN.git`, `git checkout --detach`
of the candidate SHA (`git rev-parse HEAD` printed it), the quickstart's Python
block unchanged (`.env` with mode 0600, three generated tokens), then
`docker compose build --no-cache` and `docker compose up -d --build`,
`docker compose ps` and the readiness request.

**Result.** All 7 services started (backend, codegen, Neo4j, PostgreSQL and
runner healthy), `/ready` answered `"status": "ready"`. In the browser
(Playwright, Chromium, against this stack): the editor loaded with no console
error; a Source was added with the keyboard (Tab to the library item, Enter);
**Import** of `examples/order-summary/pipeline.json` gave 3 steps and 2
connections; the guided tour opened from **Help → Start the tour** (step 1 of
8) and closed with Escape. After the files were attached and a version saved,
the run succeeded in 15 s and `summary.json` has the SHA-256 of
`expected-summary.json` (3 orders, 49.75). **Download tested snapshot** in the
Run tab gave `inlumen-dagster-run-<run id>.zip` (`inlumen.deployment-bundle@3`).

`scripts/verify_quickstart.py --materialize` (run as in the Beta 6 record, with
the backend and codegen virtualenvs built from the candidate's lock files):
bundle built, Dagster run in Docker, 3 orders, total 49.75, result SHA-256
`8448e574…0c60`, equal to the expected summary.

**Deviations from the text.**

| Step | Deviation |
|---|---|
| `INLUMEN_REF=v1.0.0-rc.1` | The tag does not exist (as the guide says); the error is `--detach does not take a path argument`, which does not say that the tag is missing. The candidate SHA was used |
| `docker compose up -d --build` | Run with the isolation override and other host ports (5101, 8180), because the owner's stack uses the fixed names of the Compose file; `INLUMEN_API_PUBLIC_URL` set to port 5101 accordingly. The guide warns about this case |
| Guided tour | It did not open by itself: the app does not open it in an automated browser (`navigator.webdriver`), on purpose. The first visit by a person was not observed |
| Attach files, save, run | Done through the HTTP endpoints that the inspector, **Save** and **Run current pipeline** call, not by clicking; reload checked by reading the saved graph |
| Step 4 "Download code ZIP" and "Save a reusable pipeline" | Not done in this check (the reusable pipeline was checked through the API in check 1) |

Evidence: [fresh-install.json](evidence/fresh-install.json),
[quickstart.json](evidence/quickstart.json), screenshots
[step added with the keyboard](evidence/quickstart-2-keyboard-step.png),
[example imported](evidence/quickstart-3-imported.png),
[tour](evidence/quickstart-4-tour.png),
[Run tab](evidence/quickstart-5-run-tab.png),
[snapshot imported on an empty canvas](evidence/quickstart-6-bundle-imported.png).

## Check 3: release gates

Gates of `docs/release-plan.md` ("Release gates", which takes over the Beta 6
gates of `docs/releases/beta6/plan.md`). Only gates that need neither a model,
the deployed instance nor the owner were run.

| Gate | Result | How or why not |
|---|---|---|
| Regression suites, type check, lint, build, shared-file check, Compose checks | **Pass** | `scripts/run_tests.py` for each component in virtualenvs built from the lock files with uv 0.11.32 and Python 3.11: agents 434 passed (4 skipped), backend 863 passed (28 skipped), codegen 198 passed (4 skipped), runner 33 passed, frontend 387 tests and lint, type check and production build passed, compose (both files) passed, scripts 10 of 10 scenarios. `sync_shared.py --check` passed |
| Database integration | **Pass** | The three PostgreSQL tests (`test_schema_upgrade_integration.py`, `test_schema_pending_integration.py`, `test_conversations_integration.py`) against a disposable PostgreSQL 17 container: 14 passed |
| Sandbox as a non-root user (#261), without a model | **Pass** | `packages/agents` `test_sandbox_containers.py -k real_docker` with `INLUMEN_SANDBOX_DOCKER_TESTS=1`: 4 passed, including the run with the service as root that hands the workspace to 65532:65532 |
| Deterministic quickstart | **Pass** | See check 2 |
| Source archive | **Pass** | `git archive` of the candidate: 792 files, SHA-256 `fe6c647d0cb1f2015a9244b45dddb84c16494c13bb612ed376e528a23a3ea063` (not a release asset). From the extracted archive: the five images built (backend, codegen, runner, frontend, frontend production), `nginx -t` passed with the `backend` host name supplied (it fails without it, as in Beta 3), the development frontend image runs Vite 8.3.5 on Node 22.23.2, both Compose configurations and the shared-file check passed. No `.env` or key file in the archive |
| Bundle round trip in the browser, order-summary | **Pass** | Snapshot downloaded in the browser, canvas emptied, bundle imported with **Import**, run started without attaching anything: succeeded, same result checksum. The Parallel Map bundle was not run |
| Undo after an import on a canvas with steps | **Pass**, with D4 | A Project JSON without file references: Undo brought back the earlier canvas and the saved graph. With a Project JSON from another installation the save fails (D4) |
| Tool network: application services do not resolve | **Pass** on Docker Desktop arm64 | From a container on the tool network none of `postgres`, `neo4j`, `minio`, `backend`, `codegen`, `runner` and their aliases resolve; from the application network all resolve. Not repeated on Linux |
| Compatibility statement, release notes | Not run here | Written in PR #268; check 1 gives the result of the upgrade for them |
| Library version 1.0.0rc1 | Not on this base | Set in PR #268; the checked base still has 1.0.0b6 |
| Argo order-summary bundle on k3d | **Not run** | Needs a second k3d cluster with Argo next to the owner's `k3d-inlumen` cluster on a laptop with 7.7 GiB for Docker; too heavy for this machine during the other checks |
| Argo workflow exported by inLUMEN imported on the canvas; Argo workflow of other origin | Not run | Not done for lack of time; need an Argo export and a third-party workflow |
| Pipeline with Task parameters exported and run as a bundle (#235) | Not run | The check 1 bundle with a secret parameter showed D2 |
| Plugin pipeline reaching `mock-tool` on the private network | Not run | Needs a hand-made plugin design with the `plugins-demo` profile |
| Chat design, ZIP of code, design edits, delete/clear/connect with preview, new design after #232 | Not run | Need a model (see check 4) |
| Same checks on the deployed instance, tour on the deployed instance | Not run | Need the VM |
| PyPI publication, user acceptance, tag and assets | Not run | Owner only |

## Clean-up

The check stacks were removed with `docker compose down -v` (and
`--rmi local`), together with the images built for the checks, the run images
they created, the disposable PostgreSQL container and the scratch worktree.
Afterwards `docker ps -a`, `docker volume ls` and `docker network ls` filtered
by `rc1check` were empty. The owner's `inlumen_*` containers kept running
throughout (up 10 hours at the end) and were not touched.

## Not verified

| Item | Why |
|---|---|
| Deployed instance (reference VM) | Not touched by this check |
| x86-64 hosts | Only an `arm64` machine was used |
| Windows | Not available |
| Screen reader | Not tested |
| User acceptance | Needs the owner |
| ServiceCraftBench | Not run, by rule |
| KPI measurement | Not part of this check |
| Several workspaces, Keycloak login | No documented local Keycloak; local mode only |
| Upgrade with the production file (`migrate` service, `backup_vm.sh`) | Only the development file was upgraded |

## Defects found

Ordered by severity.

**D1 (medium). Importing a bundle while a saved version is active overwrites
that version without its files; restoring it then removes the files from the
canvas.** Steps: create a design with attached files; save a version; restore
that version (it becomes the active version); import a bundle ZIP with
**Import**; list the versions (`GET /api/pipeline/versions`): the restored
version now has `file_count: 0` (it was 5); restore it again: the canvas has
no attached files and a run is refused ("cannot be exported until it has an
attached main.py"). The file contents stay in MinIO. Observed once on the
candidate during check 1, where the version had been saved by Beta 6 before
the upgrade. On the fresh installation of check 2 the same steps (restore a
version saved by the candidate, then import a bundle) did not repeat it: the
import made `Main` active and the version kept its 3 files. The cause is not
known; a data set from Beta 6 may be needed to repeat it.

**D2 (medium). Bundle import does not restore the secret parameters of a
step.** `run-spec.json` of the bundle lists `secret_parameters` for the step
(`api_token`), but after the import the step has `secret_params: []`. The
stored secret is then not passed: the run of the imported design succeeded and
the step received no secret (`secret_sha256: null`), with no warning. Steps: a
Task with a node secret; run; download the tested snapshot; import it; run
again and compare what the step receives.

**D4 (low). A Project JSON from another installation cannot be saved, and the
Undo of its import is not saved.** A Project JSON keeps the file references of
its steps in `sample_data` (bucket and file name). Imported into an
installation where those buckets do not exist, the save of the active version
(`POST /api/pipeline/versions/active`) fails with HTTP 500; the backend log
says "Version was not saved because a file snapshot could not be copied"
(`NoSuchBucket`, `files-step-id-count`). After **Undo** the editor shows
"Couldn't save" and the saved graph keeps the imported design. Steps: export
the Project JSON of a canvas with attached files on one installation; on a
second installation with a design on the canvas, import it, then press **Undo**
in the toast. Screenshot:
[Couldn't save after Undo](evidence/d4-couldnt-save-after-undo.png). The same
import without the file references, and its Undo, work.

**D3 (low, documentation).** Backup step of `docs/upgrade.md` for a
development installation, see item 1 of check 1.
