# Troubleshooting

Known problems and what to do, collected from the guides. Each entry links to
the page with the details. When you report a problem in
[GitHub issues](https://github.com/DATAPACT/inLUMEN/issues), give the commit or
tag, the operating system and architecture, the Docker and Compose versions,
the steps, and logs with secrets removed. Report a security problem privately;
see the [security policy](../SECURITY.md).

## First checks

```sh
docker compose ps
curl --fail http://localhost:5000/ready
docker compose logs backend runner codegen
```

The backend answers on `INLUMEN_API_PORT` (default 5000), the editor on
`FRONTEND_PORT` (default 8080).

## Find a failed request in the log

When the server fails, the message in the editor ends with a reference, for
example "Could not save. (Reference: 01234567)". The reference is the first
eight characters of the request id. Only server errors (status 500 or higher)
get one; a message about your own input (for example a validation error) has
none.

The backend answers every error in JSON with `error`, `code` and
`request_id`, and sends the request id in the `X-Request-ID` header. For a
server error the message is fixed (for example "Internal server error"); the
cause is written only to the backend log, as one JSON line with
`"event": "http_error"`, the full request id, the route, the status, the
error type, the error text and the traceback. Passwords in URLs are masked in
that line. Each request also gets one `"event": "http_request"` line with
method, route, status and duration. To find the failed request:

```sh
docker compose logs backend | grep '"request_id": "01234567'
```

Use the reference from the message in place of `01234567`. In production, add
`--env-file .env.production -f docker-compose-prod.yml` after
`docker compose`. Give the reference, not the log line, when you report the
problem: the log line can hold data of your pipeline.

Under `/api/v1` the error body has the documented form
`{"error": {"code", "message"}}`, and the request id is only in the
`X-Request-ID` header.

## Installation and start

| Symptom | What to do |
|---|---|
| The editor opens but cannot reach the backend | `INLUMEN_API_PUBLIC_URL` in `.env` must be the address the browser uses for the backend, for example `http://localhost:5000`. The value in `.env.example` is a placeholder. Run `docker compose up -d frontend` after a change |
| `/ready` fails shortly after start | The first build takes several minutes and Neo4j starts slowly. Wait, then read `docker compose logs backend runner codegen` |
| The frontend fails after an image update | `docker compose build frontend`, then `docker compose run --rm --no-deps frontend npm ci`, then `docker compose up -d frontend`. Data is kept. The development image needs Node 22; Node 18 cannot start the current Vite version ([walkthrough](prototype-quickstart.md#troubleshooting-and-reset)) |
| A second installation on the same host fails | The development Compose file uses fixed container names, network names and ports. A second installation needs other names, ports and storage |
| After changing `AUTH_ENABLED` the browser still shows the old mode | Run `docker compose up -d backend frontend`. Local and account workspaces stay separate. Production applies the [auth-mode transition guard](production-multi-user.md#auth-mode-changes) |
| The backend does not start and its log says `CORS_ALLOWED_ORIGINS must be set when AUTH_ENABLED=true` | Set `CORS_ALLOWED_ORIGINS` to the browser origins of the frontend, separated by commas (for example `https://inlumen.example.com`). `docker-compose-prod.yml` sets it from `INLUMEN_PUBLIC_URL`; `docker-compose.yml` uses `*` when it is not set |
| The production backend does not start and the log of `migrate` says that a lock was not granted | `migrate.py` waits at most 60 seconds for its locks and then stops without a change; the backend waits for it. Look for an old container that still holds a database transaction, then start again ([Migrations](migrations/README.md)) |
| `migrate` prints a warning that the database is newer than this release | Expected after a rollback to an earlier 1.x release: nothing is changed and the older release starts ([Migrations](migrations/README.md)) |
| Login fails with 401 `token_not_yet_valid` | The clocks of the application host and Keycloak differ. Fix the time synchronization of the hosts; raising `KEYCLOAK_CLOCK_SKEW_SECONDS` (default 5) does not fix clocks that drift ([details](production-multi-user.md#clock-synchronization-and-authentication)) |

## Chat and code generation

| Symptom | What to do |
|---|---|
| The chat does not answer, or asks you to set up a model | Open **Settings** and enter the provider, model and API key. Code generation uses the code model set there; the design model is separate |
| Code generation stops with a storage error or "Can't load the model" | The disk behind `CODEGEN_VALIDATION_WORKDIR` may be full. Check free space on the host folder (`CODEGEN_VALIDATION_HOST_WORKDIR`) ([details](hardening-and-operations.md#worker-deployment-and-recovery)) |
| A generation job shows as interrupted after a restart | Work that was running when the code generation service stopped is marked interrupted; resume it from its panel ([details](hardening-and-operations.md#worker-deployment-and-recovery)) |
| Validation reports `Sandbox configuration error: CODEGEN_SANDBOX_USER ...` | The value must be `uid:gid` with numbers, neither of them 0. A code generation service that does not run as root accepts only its own user id. Remove the setting to use the default ([sandbox user](hardening-and-operations.md#sandbox-user-and-container-limits)) |
| During code generation, generated code fails with "Permission denied" when it writes a file | Generated code runs as a user without root rights, with a read-only root file system. It can write only in the folders that the check mounts for writing (its work and output folders, and `/runtime` for its home folder and caches) and in `/tmp` (256 MB) ([sandbox user](hardening-and-operations.md#sandbox-user-and-container-limits)) |

## Running pipelines

| Symptom | What to do |
|---|---|
| The editor says "The server did not answer within 30 seconds" | Reads that get no answer within 30 seconds are stopped in the browser (5 minutes for downloads and outputs). Writes are never stopped by the browser. Check the backend with the first checks above |
| **Run** is unavailable | Check `docker compose ps`, backend readiness and the logs of the runner and the code generation service. Runs need the service tokens in `.env` and access to Docker |
| A run is refused with HTTP 429 | The runner accepts 4 outstanding runs per workspace and 50 in total. Wait until a run ends or cancel one |
| A run waits in the queue | It waits for CPU and memory of the run budget; the Run tab shows the profile and the queue position |
| The run or the export reports that a Source has no input file | Attach the input file to the Source in the **Inspector**, with the file name the pipeline expects |
| The run or the export reports that a Task has no code | Attach `main.py` to the Task, not to a Source or Destination |
| "Artifact contract upgrade required" | Add `inlumen.task.json` beside `main.py` with the real output path, for example `{"version": 1, "output": {"type": "file", "path": "result.json"}}` ([Task packages](task-packages.md)) |
| A run stops after 30 minutes | A run from the Run tab is stopped after `RUNNER_DAGSTER_TIMEOUT_SECONDS` (default 1800). Raise it in `.env` for long pipelines |
| A plugin step passes **Check endpoint** but the run fails with "is unreachable" | The tool is reachable only on a private Docker network. Attach it to the `inlumen_tools` network ([Plugins](plugins.md#tools-on-a-private-address)) |
| A Hugging Face model is not found during a run | Runs work offline after a prefetch of the reviewed model revision. Check the model id and the pinned revision in `inlumen.task.json`; set `HF_TOKEN` for gated models when you start a downloaded bundle |

## Reusable pipelines

| Symptom | What to do |
|---|---|
| Depth-limit error when saving a reusable pipeline | A reusable pipeline cannot contain a Subpipeline step. Remove it, or save the canvas as an ordinary version |

## Reset and stop

- **Repeat an example:** import its design JSON into an empty canvas and
  attach the files again. **Clear canvas** removes the drawing; **Clear all**
  removes the workspace history and its reusable pipelines.
- **Stop:** `docker compose down` stops the services and keeps the data. Keep
  the storage and encryption settings when you start again.
- **Backup and restore:** see [hardening and operations](hardening-and-operations.md#backups-and-isolated-restore)
  and the [upgrade guide](upgrade.md).
