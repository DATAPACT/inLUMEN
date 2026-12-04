### inLUMEN 1.0.2

- Release date: 2026-12-03
- Repository: https://github.com/DATAPACT/inLUMEN
- Release/tag: https://github.com/DATAPACT/inLUMEN/releases/tag/v1.0.2 (first stable release: [v1.0.0](https://github.com/DATAPACT/inLUMEN/releases/tag/v1.0.0), 2026-11-29)
- Release owner/contact: Roberto Avogadro and Adela Nedisan Videsjorden, SINTEF ([issues](https://github.com/DATAPACT/inLUMEN/issues))
- Previous version: Year-1 prototype (no tag); first tagged pre-release [v1.0.0-beta.1](https://github.com/DATAPACT/inLUMEN/releases/tag/v1.0.0-beta.1) (2026-08-27)
- Status: stable

### Summary

inLUMEN is a web editor for AI, machine learning and data pipelines. A user draws the pipeline as a graph, by hand or with a chat agent that edits the graph from a description of the goal. inLUMEN then generates the code of each step, runs the pipeline in the background with Dagster, and exports it as a Dagster project or an Argo Workflow. It records the decisions of the user and of the agents as provenance, to support compliance by design.

inLUMEN is a new tool developed in DataPACT. The Year-1 version was a prototype; this release is the first stable version, 1.0, with its first two patch releases. From 1.0.0 on, inLUMEN follows semantic versioning, and its file formats, its public API `/api/v1` and the public API of the `inlumen-agents` library stay stable for all of 1.x ([support policy](./support-policy.md)).

The release is for data scientists, pipeline designers and DataPACT pilot partners who design AI and data pipelines and must show how compliance requirements were taken into account, and for operators who deploy the editor for a team.

### Tool update

The full list is in the [changelog](../CHANGELOG.md) and the [release records](./releases/README.md); the GitHub releases link the pull requests.

**Beta 1 and Beta 2 (2026-08-27)**
- A versioned deployment boundary: the same saved pipeline is exported to Dagster or to Argo Workflows.
- Pipelines combine user-supplied task code with AI-generated task packages; environment variables in task code are detected, and sensitive ones flagged.
- Saved pipelines can be run from inLUMEN as durable background Dagster jobs; the exact tested snapshot can be downloaded.

**Beta 3 to Beta 5 (2026-09-14 to 2026-09-16)**
- A reproducible example that needs no LLM key ([deterministic walkthrough](./prototype-quickstart.md)).
- Separate workspaces per authenticated user, backed by PostgreSQL, Neo4j and MinIO; reusable, immutable pipelines.
- Guided configuration of runtime parameters; duration, cost and token metrics of code generation jobs.
- Download and upload of the code of a pipeline as a ZIP.

**Beta 6 (2026-11-27)**
- Typed ports, parallel branches, Parallel Map, multi-file sources, one artifact per output port.
- Run outputs in the editor; self-contained Argo bundles and portable task packages.
- Plugins: third-party tools that a pipeline can call during a run.

**1.0.0 (2026-11-29), first stable release**
- Design from a deployment artifact (an inLUMEN bundle or any Argo workflow) and from a ZIP of code.
- Faster design agent for small edits; undo after an import; delete by right click and with the Delete key; a first-use tour.
- Database schema versioning with `migrate.py`; frozen file formats and OpenAPI document, with tests that fail on an incompatible change.
- `inlumen-agents` Python library with a declared public API, tested on Python 3.11 and 3.12, published on [PyPI](https://pypi.org/project/inlumen-agents/).
- Security: admin routes need the admin role; generated code runs as a non-root user in a read-only, capability-free sandbox; server errors carry no exception text; dependency audit and CodeQL in CI.
- Accessibility: keyboard access, axe checks and 4.5:1 contrast in both themes.
- User guide, format reference, upgrade guide, troubleshooting, support policy.

**1.0.1 and 1.0.2 (2026-12-03), patch releases**
- Code generation: one planned output per untyped output port (fixes "Bound artifacts collide"); generated code follows the values a task states (split fractions, seeds, hyperparameters) over the plan's defaults; clearer error when the sandbox image cannot be pulled.
- Runner: run records have a revision number, so an older copy no longer overwrites a newer one.
- Editor: no false "Couldn't save" after the first chat proposal on a new workspace; the tour builds an example on the real canvas.
- JSON artifacts are checked against their schema also without `jsonschema`.
- Dependency updates (ESLint 10, Vite 8.4, MinIO client 7.2.20 and others).

### Requirements and compatibility

- Supported platforms/runtimes:
  - Docker with Docker Compose. Release checks ran on macOS ARM64 with Docker Desktop; the reference deployment runs on a Linux VM; Windows was not checked.
  - A browser: Safari 16.4, Chrome 111 or Firefox 128, or newer; screen width 1024 px or more.
  - Python 3.11 or 3.12 for the `inlumen-agents` library; Python 3 on the host for the configuration step of the walkthrough.
- Dependencies/integrations:
  - Neo4j (graphs), MinIO (files), PostgreSQL (production) or SQLite (development), Dagster (runs), all started by Docker Compose.
  - Keycloak for login in multi-user production deployments.
  - An OpenAI-compatible LLM provider for the chat and code generation: OpenRouter, Ollama Cloud or a custom/on-premise endpoint. Not needed for the deterministic walkthrough.
  - Exports for Dagster and Argo Workflows. Full list with versions: [requirements](./requirements.md).
- Compatibility with previous versions: formats are listed in the [compatibility statement](./releases/v1.0.0/compatibility.md). 1.0.2 reads Project JSON `@2` and older unversioned canvas exports, bundle manifests `@1` to `@3` and run specs `@1` to `@4`. 1.0.1 and 1.0.2 change no format or public API.
- Known limitations: listed in the [release notes of the candidate](./releases/v1.0.0-rc.1/release-notes.md#known-limits) and in [Not verified in this release](./releases/v1.0.0/release-notes.md#not-verified-in-this-release). The main ones: the code generation service holds the host's Docker socket; traffic between services is plain HTTP on the private network; the schema version does not cover the runner and codegen tables nor the Neo4j graphs; no error tracking or metrics; model measurements used one model (`openai/gpt-oss-120b`).

### Upgrade and migration

- From 1.0.0 or 1.0.1: no schema step; update the checkout or images to `v1.0.2` and restart.
- From Beta 6: in-place upgrade with the [upgrade guide](./upgrade.md). Back up first (`scripts/backup_vm.sh`), because this upgrade applies schema step 1; then update, start, run `migrate.py` (the production `migrate` service does this) and check `schema_version`.
- From Beta 5 or earlier, or the Year-1 prototype: upgrade to Beta 6 first as its release notes describe; regenerate packages generated with Beta 5 or earlier.
- Rollback: code and images can be set back; the data cannot. Restore the backup taken before the upgrade to return to the earlier data.

### Installation and deployment

Software requirements: Docker with Docker Compose (for example Docker Desktop). Node.js and npm only to run the frontend tests outside Docker. Full list: [requirements](./requirements.md).

**Local installation (one computer)**

1. Clone the repository and check out the release:
   ```bash
   git clone https://github.com/DATAPACT/inLUMEN.git
   cd inLUMEN
   git checkout v1.0.2
   ```
2. Copy `.env.example` to `.env`, replace the service-token placeholders, and set `INLUMEN_API_PUBLIC_URL=http://localhost:5000`. `AUTH_ENABLED=false` gives one shared local workspace.
3. Build and start the stack (Neo4j, MinIO, codegen, runner, backend gateway, frontend):
   ```bash
   docker compose up --build
   ```
   The first build takes about 5 minutes.
4. Open the editor at `http://localhost:8080`. The backend gateway API is at `http://localhost:5000` (Swagger UI at `/docs`).
5. To use the chat or code generation, configure an LLM provider in **Settings**.

For a first run without an LLM key, follow the [deterministic walkthrough](./prototype-quickstart.md).

**Production, multi-user**

```bash
docker compose --env-file .env.production -f docker-compose-prod.yml up -d --build
```

Production requires Keycloak and PostgreSQL and publishes no host port; follow the [production multi-user deployment guide](./production-multi-user.md) and the [hardening and operations guide](./hardening-and-operations.md).

**Python library**

```bash
pip install "inlumen-agents[design,codegen]==1.0.2"
```

See the [library README](../packages/agents/README.md).

### Security, privacy, and data handling

- Data is stored where the operator deploys inLUMEN: graphs in Neo4j, uploaded and generated files in MinIO, jobs and accounts in PostgreSQL (production). With authentication on, each user has a separate workspace.
- Pipeline descriptions, chat messages and, when the user agrees, task code are sent to the LLM provider configured in Settings. Use an on-premise OpenAI-compatible endpoint for confidential designs. The deterministic walkthrough and exports of attached code use no model.
- Provider keys are forwarded to the code generation service in a short-lived header and are not stored in job snapshots.
- Generated code runs in Docker as a non-root user with a read-only root file system and no capabilities. The code generation service holds the host's Docker socket: treat it as privileged infrastructure.
- Production: authentication through Keycloak is required; `CORS_ALLOWED_ORIGINS` must be set; no host port is published. The operator is responsible for backups (weekly `scripts/backup_vm.sh` on the reference VM), retention, and changing the default MinIO and Neo4j credentials. See the [security policy](../SECURITY.md).

### Documentation

- Tool description: https://github.com/DATAPACT/inLUMEN/blob/main/docs/README.md
- User guide: https://github.com/DATAPACT/inLUMEN/blob/main/docs/user-guide.md (all guides: [User documentation](./User%20documentation.md))
- API/technical reference: OpenAPI document [`contracts/openapi-v1.json`](../contracts/openapi-v1.json), served at `http://localhost:5000/docs`; [format reference](./reference/formats.md)
- Change log: https://github.com/DATAPACT/inLUMEN/blob/main/CHANGELOG.md

### Demo and media

- Live demo: https://inlumen-ui.zooverse.dev/
- Demo video: N/A

## Acknowledgements

The development and integration of this tool was funded by the DataPACT project, EC Horizon Europe Grant Agreement No. 101189771 (https://cordis.europa.eu/project/id/101189771)
