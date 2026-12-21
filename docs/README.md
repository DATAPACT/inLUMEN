<!--
This page follows the DATAPACT tool description template. Keep these
second-level sections, with these names and in this order:
General Description, Related Compliance aspects, Main Goal/Functionalities,
Architecture, Component Definition, Screenshots, Commercial Information,
Expected KPIs, Related Project Links, How To Install, How To Use,
Other Information, OpenAPI Specification, Additional Links.
Do not add, remove or rename a second-level section. Put new content in a
third-level section (###) under the section it belongs to (issue #59).
-->
<div class="tool-header">
  <h1>inLUMEN: AI-assisted Pipeline Design Editor Tool</h1>
  <a href="https://www.sintef.no/">
    <img src="./images/download.png" alt="SintefLOGO">
  </a>
</div>


This page is the long project description. The short entry page, with a
screenshot of the editor and the three ways to start, is the
[README at the repository root](../README.md).

## **General Description**
**inLUMEN** is a DATAPACT tool for designing AI, machine learning and data pipelines together with AI agents. The user starts from an intent and a context.

In DATAPACT, the **intent** translates to the pipeline goal: both in terms of structure, use and compliance goals. The **context** is the input data, code snippets, artifacts, constraints/rules/requirements, and resources.

The user stays in control of the design; agents help turn the intent into a pipeline. inLUMEN draws the pipeline steps as a directed graph and suggests design choices that help compliance.

Additionally, it generates deployment artifacts such as containers and workflow blueprints for external execution targets. Saved pipelines can be tested through durable background Dagster execution directly from the Run workspace, and the exact tested snapshot remains available as a downloadable Dagster bundle. Provenance is given via tracking reports on decisions taken by the user and agents during design and execution.

## **Related Compliance aspects**
- Compliance by design
- Traceable decisions (provenance)​​

## **Main Goal/Functionalities**
- Pipeline design editor with a chat window, where the user and the agents design together
- Deployment Artifact Generation (Dockerfiles, YAML)
- Durable background pipeline testing through Dagster
- Agents in the backend that suggest design changes that help compliance

## **Architecture**
The picture below shows the component in the DATAPACT architecture.

![Component Diagram](./images/component-image.png)


The current deployment uses a gateway architecture. Frontend and CLI/API clients call only the backend gateway API. The backend owns access to Neo4j and MinIO, brokers code generation and deployment validation through one private codegen service, and submits durable background lifecycle jobs to a private runner service. Configured OpenRouter, Ollama Cloud, or custom OpenAI-compatible LLM providers remain external services reached through the backend/codegen boundary.


![Current inLUMEN Architecture](./images/current-architecture.png)

## **Component Definition**
inLUMEN's core functions are provided by agents that use language models to help with pipeline design, translating high-level business-level intents to pure AI/data pipeline design choices. inLUMEN agents reason on user intents and context, draw pipeline steps, and give recommendations according to compliance information provided by the user or via tool integrations. They can also help generate deployment artifacts, making pipelines deployable. The chat dialog window enables human-machine interactions to co-design pipelines. inLUMEN integrates with external DATAPACT tools through public workflow and artifact APIs.

![inLUMEN Architecture](./images/conceptual_diagram_datapact_lumen.png)

### Pipeline component model

The graph has exactly five structural node kinds. This small set is intended to
remain stable:

| Kind | Purpose |
| --- | --- |
| `source` | Adapt an external system into logical pipeline data. |
| `task` | Process, transform, validate, or analyze data. |
| `destination` | Write or publish results outside the pipeline. |
| `flow` | Model conditions and parallel maps. |
| `subpipeline` | Reuse another pipeline as one composable component. |

The initial Flow template catalog contains Condition and Parallel Map. Wait,
Retry, and Human Approval remain planned templates and do not require new graph
kinds when introduced.

#### Using Flow components

A Flow component changes routing or scheduling; it does not transform the value.
New Flow components start as a Condition rather than as an ambiguous generic
node.

```text
Validate records -> Condition -> when_true  -> Train model
                              -> when_false -> Quarantine report
```

A Condition receives one `value`, evaluates its `expression`, and forwards the
value through exactly one named output. Expressions use `value` or a field path
and a literal comparison, for example `value.score >= 0.8` or
`value.status == "valid"`. The `when_true` branch is required; `when_false` is
optional when false values can be discarded.

```text
List documents -> Parallel Map (items -> item) -> Process one document
```

A Parallel Map receives an array through `items`. The branch connected to
`item` is scheduled once for each element. `max_concurrency` limits simultaneous
item runs, while `failure_policy` chooses whether one failed item stops the
remaining work or allows the other items to continue.

Definitions such as File, PostgreSQL, Data Cleaning, OCR, Speech-to-Text,
Embeddings, LLM, Report, or Kafka are templates built on these kinds; they are
not new graph types. The hierarchy is:

```text
Pipeline component -> Template -> Implementation
```

A task template can be implemented by Python (the default), SQL, a container,
an existing Git repository, REST API, shell, or a future runtime without changing
the graph. Generated code is another supported implementation source. Source and
destination templates are adapters: downstream tasks consume
logical values such as `Table`, `Stream<Message>`, or `Collection<Document>`
rather than depending on the external technology.

Every node stores explicit input and output ports. Compact canvas mode keeps port
contracts out of the way; Advanced mode shows their names and logical data types.
Static parameters belong in the node inspector and are never represented as
configuration nodes. Configuration is graph data only when another node produces
it dynamically through a port. Credential-like parameters such as API keys,
tokens, client secrets, and passwords are masked by default in the inspector;
each field can be marked secret and revealed locally with its eye control.

Legacy `input`, `action`, `sink`, `output`, `config`, `storage`, `api`, and `custom`
values are normalized at the persistence boundary into the five structural kinds
so existing saved graphs remain loadable.

The canonical Pipeline IR is JSON: nodes contain their structural kind, template,
implementation metadata, parameters, explicit ports, and project-file references;
edges identify both endpoint nodes and port IDs. This JSON contract drives version
storage, project import/export, agent context, and deployment generation. Executable
bundles add an engine-neutral `inlumen.run-spec@4`; the Dagster project (including
Docker Compose) and optional Argo Workflow are adapters derived from that contract.
YAML is not an internal representation and the canvas deliberately accepts
JSON project imports only; generated YAML remains export-only.

The schemas of the current artifact contract, run spec and deployment bundle
are published in [`contracts/v4`](../contracts/v4/README.md); earlier versions
remain available in [`contracts/v3`](../contracts/v3/README.md) and
[`contracts/v2`](../contracts/v2/README.md). The Project JSON schema
(`inlumen.project@2`) is only in `contracts/v2`. The
[format reference](./reference/formats.md) lists every format and its version. The architecture, format choices,
compatibility rules, and current-surface inventory are recorded in [ADR
0001](./adr/0001-export-output-contracts.md).

#### Plugins (third-party tools)

A Source, Task or Destination can be backed by a **plugin**: a JSON definition
of a third-party tool that is already deployed behind a REST API (for example the
JSI Wikifier). The inLUMEN team writes the definition from what the tool owner
tells us about the API and adds it to `backend/plugins/manifests`; administrators
can also add one in the UI. Users drag plugins from the
**Plugins** palette group and configure parameters and encrypted secrets in the
inspector. At run time a platform-owned adapter calls the tool's endpoint. The
Pipeline Designer can use installed plugins when they match a request. See
[plugins.md](./plugins.md) for the manifest format, catalog API contract and a
local demo.

## **Screenshots**

![The inLUMEN pipeline editor](./images/inlumen-editor.jpg)

## **Commercial Information**

| Organisation (s) | License Nature | License |
|------------------|----------------|---------|
| SINTEF | Open Source | [Apache License 2.0](../LICENSE) |

## **Expected KPIs**

|What (types)|How(Process)|Values|
|------------|------------|------|
|Accuracy|	Benchmark on (partly synthetic) datasets by comparing agent-generated pipelines (Argo Workflows YAML format) to existing pipelines (Argo Workflows YAML format).| Cosine similarity >= 0.8|
|Usability| User Evaluation via Questionnaire about Usability/Ease of Use involving partners| Mean SUS score of at least 80 across representative participants from relevant use cases.|
|Deployment Success Rate|	Record response from deployment tools after providing deployment files. | >90% of generated pipeline designs executable|
|*Ability to perform compliance-by-design |*Modify non-compliant (mutated) pipelines so that they become compliant by providing legal analysis from LexAlign tool. Results validation done by human experts.|Expert-confirmed successful refinement for >90% of mutations.| 

(*combined with LexAlign mutation testing) 

## **Related Project Links**
| Project Links |
| ------------- | 	
| Software GitHub Repository --> MADT4BC/LUMEN software <https://github.com/SINTEF-9012/madt-neodash> |
| Software GitHub Repository --> inSwitch software <https://github.com/INTEND-Project/inSwitch> |

## **How To Install**
Tool is provided as a service.

### Detailed steps

Software requirements:
1. Docker with Docker Compose, for example [Docker Desktop](https://www.docker.com/products/docker-desktop/).
2. Node.js and npm are needed only to run the frontend tests or the frontend
   outside Docker; the Compose stack builds the frontend in a container.

The full list, with the versions that were checked, is in
[requirements](./requirements.md).

To install inLUMEN on one computer, follow the steps below. For a first run with a supplied example and no LLM key, the [deterministic walkthrough](prototype-quickstart.md) gives the same steps as commands to copy.

Step 1: Clone this repository on your computer. 

Step 2: Navigate to the cloned project directory.

Step 3: For local development, copy `.env.example` to `.env` and replace the service token placeholders. Also set `INLUMEN_API_PUBLIC_URL=http://localhost:5000`: the value in `.env.example` (`https://api.inlumen.example.com`) is a placeholder, and the browser cannot reach the backend with it. `AUTH_ENABLED=false` gives the browser one shared local workspace. For production, use `.env.production.example` and the separate [multi-user deployment guide](production-multi-user.md); production requires Keycloak and PostgreSQL.

The Docker setup derives frontend API URLs, Neo4J URI, and MinIO endpoint from the Compose service names, ports, and credential values, so you do not need separate `NEO4J_URI`, `MINIO_ENDPOINT`, or `VITE_*_API_URL` entries for normal local use. The development Compose file allows every browser origin (`CORS_ALLOWED_ORIGINS` defaults to `*`). With `AUTH_ENABLED=true` the backend refuses to start when `CORS_ALLOWED_ORIGINS` is empty; the production Compose file sets it to `INLUMEN_PUBLIC_URL`.

The sample contains the public backend URL and API tokens, with Keycloak configuration ready as a commented optional block. Shared frontend/backend ports and development-only inspection ports are also included as commented overrides. Compose provides their defaults together with memory, Neo4J and MinIO credentials, internal service URLs, storage paths, timeouts, and development watchers.

The browser uses `INLUMEN_API_PUBLIC_URL`. The backend reaches codegen privately as `http://codegen:8010` and the runner as `http://runner:8020`, including when the Compose project runs on a VM behind Cloudflare; the frontend never calls either private service directly.

Set `AUTH_ENABLED=false` only for a local shared workspace; set it `true` for Keycloak.
This is the only auth-mode setting needed in the root `.env`: Compose derives
the browser setting automatically. After changing it, run
`docker compose up -d backend frontend` to recreate both services. Development allows switching modes with existing databases; local and account
workspaces remain separate. Production still requires authentication and applies
the [auth-mode transition guard](production-multi-user.md#auth-mode-changes). Advanced deployments can still override any Compose variable directly; for example, a separately hosted codegen service can set `INLUMEN_CODEGEN_SERVICE_URL`.

Step 4: Run the following command to build the docker containers:
```
docker compose up --build
```

The default `docker-compose.yml` is optimized for local development and exposes Neo4J and MinIO inspection ports. Neo4J is available at `localhost:7474` and `localhost:7687`; MinIO is available at `localhost:9000` with console access at `localhost:9099`. You can override those inspection ports with `NEO4J_HTTP_PORT`, `NEO4J_BOLT_PORT`, `MINIO_S3_PORT`, and `MINIO_CONSOLE_PORT`.

For production, use the production Compose file and its dedicated environment file. It publishes no host ports; Cloudflare Tunnel reaches the frontend over a private network:

```
docker compose --env-file .env.production -f docker-compose-prod.yml up -d --build
```

For a deployment where the browser frontend calls a separately deployed backend URL, configure the root `.env` before building:

```
INLUMEN_API_PUBLIC_URL=https://api.inlumen.example.com
```

`INLUMEN_API_PUBLIC_URL` is passed to the Vite frontend as `VITE_INLUMEN_API_URL`, so browser requests go to the deployed backend instead of guessing from the frontend hostname. Use a full URL such as `https://api.inlumen.example.com`; for local testing, shorthand values such as `localhost:5001` are normalized with the current browser protocol.

You can verify the backend CORS preflight before opening the frontend:

```
curl -i -X OPTIONS "$INLUMEN_API_PUBLIC_URL/health" \
  -H "Origin: https://inlumen.example.com" \
  -H "Access-Control-Request-Method: GET"
```

With the development defaults the response includes `Access-Control-Allow-Origin: *`; with a list of origins it repeats the request origin when that origin is in the list.

Step 5: Wait for the stack to finish starting. The root compose file now:
- starts Neo4J, MinIO, codegen, the background runner, the backend gateway, and the frontend together
- builds the `backend` service from the Python source under `backend/`
- mounts the frontend and backend source folders for development
- keeps graph and object storage logic inside the backend gateway instead of exposing adapter services
- connects the LLM agents to the OpenAI-compatible endpoint selected in the UI
- was checked on macOS ARM64 with Docker Desktop for Beta 3 to Beta 6 and for the release candidate of 1.0.0 (see the release records); Linux is used by the reference deployment; Windows was not checked

Step 6: Configure an LLM provider in **Settings** if you use the chat or code generation: the design model is used by the chat, the code model by code generation. Exporting a bundle from code that is already attached uses no model. In production an administrator can provide a shared model instead.

### Code generation service

Code generation is included in this repository under `codegen/` and starts as
a private service with the root Compose stack. The browser never calls it
directly: inLUMEN creates a background job through the backend, and the backend
authenticates to `http://codegen:8010` over the internal Compose network.

Production generation jobs and artifact-finalization metadata use PostgreSQL.
Local development and tests retain the SQLite fallback. A run therefore continues when its progress
panel is closed, can be rediscovered after a browser reload, and remains
inspectable after an application restart. Work that was executing during a
codegen-process restart is marked as interrupted and can be resumed from its
durable request snapshot.

Generation uses the dedicated code model selected in Settings. The design/chat
model remains independent. inLUMEN sends non-secret provider/model metadata in
the request and forwards the provider credential to codegen in an ephemeral
header; the credential is excluded from durable job snapshots. Generated code
is checked against reviewed task profiles, trusted adapters, package policy,
data contracts, and sandbox validation before it is persisted. The same private
service validates and optionally repairs generated Dagster and Argo deployment
bundles, so deployment validation requires no additional container or public
port.

Codegen remains independently deployable without frontend changes. Set:

```text
INLUMEN_CODEGEN_SERVICE_URL=https://codegen.example.com
INLUMEN_CODEGEN_SERVICE_API_KEY=<deployed service token>
```

Use HTTPS for any non-local endpoint. The service token authenticates inLUMEN
to codegen; the separately forwarded provider credential authenticates codegen
to the configured model endpoint.

Generation workers use database leases, heartbeats and per-workspace/global
admission limits. Expired work becomes resumable; the service never silently
replays an interrupted execution. Shared PostgreSQL is required across replicas.
Generated imports and materialization always run in Docker. See the
[hardening and operations guide](hardening-and-operations.md) for worker isolation,
recovery, backups, and the boundaries of the current implementation.

For OpenRouter, use your OpenRouter API key after adding the provider key in OpenRouter settings. The model fields provide live autocomplete, per-million input/output token pricing, and Cerebras availability. Selecting a Cerebras-hosted model pins that specific chat or code-generation request to the `cerebras` OpenRouter provider; a Cerebras BYOK key configured as prioritized in OpenRouter is then attempted before shared capacity. Short model aliases such as `gpt-oss-120b` are accepted by inLUMEN and normalized before the request is sent. OpenRouter response usage is accumulated across generation and repair calls, then shown as USD cost and token usage in the generation run dialog. Chat and code-generation requests are automatically attributed to inLUMEN using the project repository URL and `inLUMEN` title.

You can also use Ollama Cloud with base URL `https://ollama.com/v1` and an Ollama Cloud model such as `gpt-oss:120b`. For a custom on-prem service, select Custom / On premise and enter the OpenAI-compatible base URL, API key, and model name exposed by that service.

For the best macOS/Windows experience:
- use Docker Desktop with `docker compose`
- keep the repository on a local filesystem, not a network drive
- keep Git line endings as checked in; the repo now enforces LF for container-executed files

Note: building the containers may take around 5 minutes, please wait until Neo4J is fully started.  

Note: Once the installation is complete in dev mode, the local endpoints are localhost:8080 (frontend), localhost:5000 (inLUMEN backend gateway API), localhost:7474/7687 (Neo4J), and localhost:9000/9099 (MinIO). The production Compose file publishes no host port: the frontend and the backend gateway are reachable only on the Compose network (through Cloudflare Tunnel), and Neo4J and MinIO stay private.

Note: To log into MinIO, use the configured root credentials from `.env`. For security reasons, change these values before using the stack outside local development.

### Development and test suite

The frontend uses Tailwind CSS 4 through `@tailwindcss/postcss`, with theme
configuration in `frontend/src/index.css`. It requires Safari 16.4+, Chrome
111+, or Firefox 128+; use an up-to-date browser.

The consolidated regression suite covers backend units and gateway APIs,
deployment bundle validation, frontend graph and configuration behavior,
runner lifecycle and artifact handling, frontend lint/type/build checks, and both
Docker Compose configurations.

Install the test dependencies from the repository root:

```bash
# Python 3.11 or newer
python -m pip install -r requirements-test.txt
npm ci --prefix frontend
```

Run every check with one command:

```bash
python scripts/run_tests.py
```

During development, run a smaller part of the suite by selecting a component:

```bash
python scripts/run_tests.py --component backend
python scripts/run_tests.py --component codegen
python scripts/run_tests.py --component runner
python scripts/run_tests.py --component frontend
python scripts/run_tests.py --component compose
```

The same component checks run automatically for pull requests and for pushes
to `develop` and `main` through GitHub Actions.

## **How To Use**

For a supplied-code example that needs no LLM key, follow the
[deterministic walkthrough](prototype-quickstart.md).

To open the editor, go to `http://localhost:8080` by default, or the custom value you configured in `FRONTEND_PORT`. This will open the dashboard.

The frontend talks only to the inLUMEN backend gateway API on `INLUMEN_API_PORT`. That gateway owns graph and file orchestration through internal backend modules and keeps Neo4J and MinIO implementation details out of the browser and CLI contract. The frontend and CLI should use only `INLUMEN_API_PORT`.
LLM configuration metadata is saved through the gateway by default (`VITE_ENABLE_REMOTE_CHATBOT_CONFIG_SYNC=true`). Provider API keys are encrypted separately by the gateway and are never returned to the browser; only an indicator that a key exists is returned.

LLM agents use OpenAI-compatible Chat Completions endpoints. Configure OpenRouter, Ollama Cloud, or a custom on-prem endpoint in the Settings dialog. The backend rejects LLM requests that do not include a browser-supplied LLM configuration.

### Run Python pipelines and bring your own task scripts

Source and Destination components are boundary adapters managed by inLUMEN. A
File Source, for example, publishes the selected run input into the pipeline;
a Notification Destination captures or delivers the final result. They do not
ask the user for `main.py` and never require an LLM during export.

Only Task components have a **Runtime Package** section. The simple Python rule
is:

1. Attach `main.py`.
2. Attach `requirements.txt` only when the script needs third-party packages
   (`requirements.py` is not a Python dependency format).
3. Attach small repeatable data only as **Test Fixtures**.
4. Supply actual input files from the **Run** tab. Run inputs are ephemeral and
   replace fixtures for that execution; their filenames must match the root node
   contract.

inLUMEN runs every Task in a standard, flat workspace. Upstream files are
staged directly in `PIPELINE_INPUT_DIR`, and Task code writes downstream
artifacts directly to `PIPELINE_OUTPUT_DIR`. Port names are orchestration
metadata and never create implicit subdirectories. Artifact-owned relative
paths are preserved, and path collisions fail before execution. Source and
Destination implementations are platform-owned adapters.
The runtime inventories files after each process exits and moves them to the
next workspace internally, so the same Task package works locally, in Docker,
and in future distributed runners. Users upload only `main.py` and, when it is
needed, `requirements.txt`.

The **Generate Runtime Scripts** action reuses the high-level prompt that created
the pipeline. Users can either select **Generate and attach**, or select
**Copy prompt** and paste the ready-made request into any external AI. Both paths
produce the same simple node files. The external AI is asked to return code only;
input data always comes from the user. Its response includes a Run Input Map with
the exact filename and root consumer for each input. Bundle generation rejects
inputs that do not match the declared root contract.
Clearly malformed or placeholder inputs
(for example a text placeholder renamed to `.wav`) are rejected before a bundle
is generated.

Node scripts must be finite, non-interactive batch programs. The generated
Dagster runtime sets no time limit per node. A run started from the Run tab is
stopped when the whole run takes longer than `RUNNER_DAGSTER_TIMEOUT_SECONDS`
(default 1800 seconds, set in `.env`). A downloaded bundle started with
`docker compose up` has no time limit.

For registry-reviewed heavyweight models, exported Dagster bundles generate a
separate model-prefetch service. It acquires the pinned revision before the code
service starts, records a SHA-256 manifest in a persistent Docker volume, and
mounts that volume read-only for node execution. The isolated Dagster code
service then runs with Hugging Face and Transformers offline modes enabled, so a
pipeline run cannot stall on a model-hub download. Set `HF_TOKEN` in the shell
that launches `docker compose up`; it is used only by model prefetch.

In-app Dagster runs also prefetch missing reviewed Hugging Face model revisions
before local inference. The snapshots go into one persistent volume,
`<INLUMEN_MODEL_STORE_VOLUME>`, shared by all workspaces, so a pinned model is
downloaded once per deployment. The prefetch runs in a fixed image
(`inlumen-model-prefetch`, built on first use, or `INLUMEN_MODEL_PREFETCH_IMAGE`)
rather than in the pipeline image, so no Task dependency can write to the shared
store; pipeline runs mount it read-only. `INLUMEN_MODEL_STORE_SCOPE=workspace`
keeps a store per workspace instead (`<INLUMEN_MODEL_STORE_VOLUME>-ws-<workspace digest>`). The main codegen service does not need a model-volume
mount. The unsuffixed `inlumen_model_store` volume belongs to standalone exported
bundles; deleting it causes those bundles to download their models again.

The Run tab uses the durable background execution control plane described in
[ADR 0002](adr/0002-native-background-execution.md). Each run freezes the saved
graph, reviewed uploaded or AI-generated node packages, Source inputs, connector
runtimes, and Run Spec, then materializes that exact snapshot through Dagster in
a constrained one-off container. The tested snapshot and produced output files
remain downloadable from the run. A generated Dagster bundle runs with
`docker compose up --build` and exposes Dagster at
`http://localhost:3000`. Runs return `inlumen.run-result@1`, and materialized
output files are included under `outputs/` in the downloaded bundle. Argo is an
optional Kubernetes export. Its bundle builds
one content-addressed shared pipeline image from `argo/Dockerfile`; it does not
require an image per step unless incompatible dependency environments are split
explicitly in a future export.

Native runs use platform-managed resource profiles instead of user-facing CPU
or memory settings. Bundle metadata and implementation dependencies select a
`lightweight`, `standard`, or `ml_cpu` profile. The effective allocation is
bounded by host capacity, reserves room for inLUMEN and the operating system,
and is admitted through a FIFO queue. The Run tab displays the selected profile,
CPU, memory, and queue position while waiting, so a capacity wait is distinct
from a stalled pipeline.

The runner accepts four outstanding runs per workspace (`RUNNER_MAX_OUTSTANDING_RUNS`) and 50 in total (`RUNNER_MAX_GLOBAL_OUTSTANDING_RUNS`). Further submissions receive a
structured `429 Too Many Requests` response until a run reaches a terminal
state; retrying the same idempotency key still returns the original run. This
bounds durable queue growth independently from the CPU/memory scheduler.

Terminal outcomes are persisted in Neo4j as concise, idempotent
`PIPELINE_RUN_SUMMARY` records linked to the captured pipeline and version. The
current pipeline also exposes its latest run status, duration, output count, and
snapshot digest. Full logs, events, secrets, bundles, and outputs remain in the
runner lifecycle and artifact stores.

The runner uses PostgreSQL in production and SQLite locally. Bundle and output
bytes live in a separate artifact directory; multiple replicas need the same
artifact filesystem. Execution receipts let a restarted runner retrieve outcomes
without resubmitting side effects. Generated code executes in the private codegen
worker, outside the gateway process.

API key handling:
- Authenticated provider API keys are submitted once to the gateway, encrypted at rest with `INLUMEN_SECRET_ENCRYPTION_KEY`, and scoped to the selected workspace/configuration. The API returns only a `has_api_key` flag; it never returns the plaintext to the browser or stores it in configuration JSON.
- Local-only/offline configurations retain the browser-local BYOK fallback. Treat that as a local-development convenience, not a shared-machine security boundary.
- Use TLS outside local development. Keep the encryption key in a platform secret store or Docker/Kubernetes secret, not in version control; rotate it with a planned decrypt-and-re-encrypt migration.
- Backend logs intentionally report provider, model, and base URL but not the provider API key.

### Gateway API and Swagger

The gateway API is served by the inLUMEN backend API on `INLUMEN_API_PORT`, which is `5000` by default.

Required gateway API environment variable when `AUTH_ENABLED=false`:

```
API_AUTH_TOKEN=change-me-local-token
```

Local URLs:

- Swagger UI: `http://localhost:5000/docs`
- OpenAPI JSON schema: `http://localhost:5000/openapi.json`
- Health check: `http://localhost:5000/health`
- Readiness check: `http://localhost:5000/ready`

Swagger UI is enabled by default. Open `http://localhost:5000/docs`, enter a bearer token, then use the Swagger `Authorize` button or the pre-filled bearer auth to run live requests. The live schema documents both the integration-oriented `/api/v1/*` endpoints and the UI-equivalent gateway endpoints for canvas graph editing, file operations, pipeline version management, chat, and deployment artifact generation.

With `AUTH_ENABLED=false`, the public integration API (`/api/v1/*`, OpenAPI and
Swagger) uses a static bearer token. Browser gateway endpoints use the shared
local identity without authentication:

```
Authorization: Bearer <API_AUTH_TOKEN>
```

When `AUTH_ENABLED=true`, authentication uses Keycloak access tokens:

```
Authorization: Bearer <KEYCLOAK_JWT>
```

The API validates Keycloak JWTs with `KEYCLOAK_JWKS_URL`, checks `KEYCLOAK_ISSUER` when configured, and accepts `KEYCLOAK_AUDIENCE` matches from the token `aud`, `azp`, or `client_id` claims. `/health` and `/ready` are public. The OpenAPI JSON and all `/api/v1/*` endpoints require the bearer token in static-token mode; UI-equivalent gateway endpoints require a valid Keycloak bearer token when `AUTH_ENABLED=true` and are unauthenticated in local mode. Invalid or missing tokens return `401` or `403`; validation errors return `400` or `422`; missing resources return `404`. Every error is answered in JSON: under `/api/v1` as `{"error": {"code", "message"}}` with the request id in the `X-Request-ID` header, elsewhere as `{"error", "code", "request_id"}`. An answer with status 500 or higher carries a fixed message; the cause is only in the server log (see [Troubleshooting](./troubleshooting.md#find-a-failed-request-in-the-log)).

Example requests:

```
curl http://localhost:5000/health

curl -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  http://localhost:5000/openapi.json

curl -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  http://localhost:5000/api/v1/pipelines

curl -X POST http://localhost:5000/api/v1/pipelines \
  -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  -H "Content-Type: application/json" \
  -d '{"name":"Remote patient monitoring","description":"Integration-ready pipeline"}'

curl -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  "http://localhost:5000/api/v1/workflows?include_download_urls=true"

curl -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  http://localhost:5000/api/v1/pipelines/pipeline-123/artifacts/dockerfiles

curl -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  http://localhost:5000/api/v1/pipelines/pipeline-123/artifacts/argo-workflow.yaml

curl -X POST http://localhost:5000/api/graph/nodes \
  -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  -H "Content-Type: application/json" \
  -d '{"properties":{"flow_id":"retrieve","label":"Retrieve","type":"source","x":100,"y":120}}'

curl -X POST http://localhost:5000/simple_chat \
  -H "Authorization: Bearer $API_AUTH_TOKEN_OR_KEYCLOAK_JWT" \
  -H "Content-Type: application/json" \
  -d '{"user_message":"Add a retrieval step and connect it to processing","canvas_graph":{"nodes":[],"edges":[]}}'
```

Available gateway endpoint groups:

- `Pipelines`: create, list, fetch, and list versions for the current design pipeline
- `Artifacts`: generate the engine-neutral Run Spec, a runnable Dagster Docker Compose bundle, and an optional shared-image Argo Workflow export
- `Workflows`: list available workflow metadata, associated pipeline IDs, version metadata, and temporary MinIO signed access URLs when files are available
- `Canvas Graph`: replicate UI node and edge creation, deletion, property updates, and position changes through the gateway API
- `Pipeline State`: fetch the current graph, overview metadata, and saved UI pipeline versions
- `Pipeline Runs`: submit, list, inspect, cancel, and read incremental events for durable background runs
- `Files`: upload, remove, read, and update node-attached files without exposing MinIO credentials
- `Agentic`: call the same chat and artifact-generation operations available in the UI
- `Settings`: save and manage LLM configurations; provider API keys are encrypted per workspace and resolved by the gateway
- `Health`: public liveness and readiness checks

The gateway API does not expose MinIO credentials. When file access is available through MinIO, responses contain temporary signed URLs only.

## **Other Information**

The current release is 1.1.1, released on 2026-12-21 ([changelog](../CHANGELOG.md), [release notes](./releases/v1.1.1/release-notes.md)), a patch release of 1.1.0 ([release notes](./releases/v1.1.0/release-notes.md)), the minor release after 1.0.0, the first stable version, released on 2026-11-29 ([release notes](./releases/v1.0.0/release-notes.md)). The DataPACT end-of-year 2 release notes are the [2nd Year Technical Release](./2nd%20Year%20Technical%20Release.md) and the [2nd Year Release Summary](./2nd%20Year%20Release%20Summary.md); the user documentation is listed in [User documentation](./User%20documentation.md). What 1.x keeps stable and which releases get security fixes is in the [support and versioning policy](./support-policy.md); known limits are in the [release notes of the release candidate](./releases/v1.0.0-rc.1/release-notes.md#known-limits), and what was not verified is in the [release notes of 1.0.0](./releases/v1.0.0/release-notes.md#not-verified-in-this-release).

## **OpenAPI Specification**

The live OpenAPI 3 schema is available at `http://localhost:5000/openapi.json` with bearer authentication. The schema is the source used by Swagger UI at `http://localhost:5000/docs`.

## **Additional Links**

- [Documentation index](./index.md): all pages in `docs/`, by topic
- [Repository structure](./repository-structure.md): what each folder holds and where a new file goes
- [Release records](./releases/README.md): release notes and verification records of each release
- [User documentation](./User%20documentation.md), [2nd Year Technical Release](./2nd%20Year%20Technical%20Release.md) and [2nd Year Release Summary](./2nd%20Year%20Release%20Summary.md): the DataPACT end-of-year 2 release
