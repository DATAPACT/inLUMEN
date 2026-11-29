# Release candidate v1.0.0-rc.1: verification record

Checked code: branch `claude/stable-integration-2` at
`a802f3c52bd7a0ac2362c0e58c366f56adaf3f87` (draft PR
[#266](https://github.com/DATAPACT/inLUMEN/pull/266): all open pull requests of
the stable work merged together). The upgrade guide followed is
`docs/upgrade.md` of PR [#268](https://github.com/DATAPACT/inLUMEN/pull/268)
(commit `b4d7e06`). The tag `v1.0.0-rc.1` does not exist yet. This page records
what was observed on 29 November 2026; it does not state that the candidate is
released.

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

To be completed.

## Check 3: release gates

To be completed.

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
attached main.py"). The file contents stay in MinIO. Observed on the candidate
during check 1.

**D2 (medium). Bundle import does not restore the secret parameters of a
step.** `run-spec.json` of the bundle lists `secret_parameters` for the step
(`api_token`), but after the import the step has `secret_params: []`. The
stored secret is then not passed: the run of the imported design succeeded and
the step received no secret (`secret_sha256: null`), with no warning. Steps: a
Task with a node secret; run; download the tested snapshot; import it; run
again and compare what the step receives.

**D3 (low, documentation).** Backup step of `docs/upgrade.md` for a
development installation, see item 1 of check 1.
