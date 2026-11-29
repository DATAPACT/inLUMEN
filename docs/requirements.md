# Requirements

What a computer needs to run inLUMEN, and what was checked. A value marked
"checked" was used in a recorded release check; it is not a lower limit unless
the page says so.

## Running inLUMEN with Docker Compose

| Item | Requirement |
|---|---|
| Docker | Docker Engine with the Compose plugin (`docker compose`), or Docker Desktop. Checked: Docker Engine 29.7.2 with Compose 5.5.0 (Beta 3), Docker 29.7.2 with Docker Desktop (Beta 5), Docker Engine 29.8.0 with Docker Desktop 4.92.0 (Beta 6). No lower version was tested |
| Docker access | The code generation service mounts the Docker socket (`/var/run/docker.sock`) to run generated code and pipeline runs in their own containers. The host must allow this; see the [hardening guide](hardening-and-operations.md) for what this means for security |
| Network | Internet access for the first build (base images, Python and npm packages) and for model downloads of some pipelines |
| Python on the host | Python 3 for the configuration step of the [walkthrough](prototype-quickstart.md). The services run in containers with Python 3.11 (`python:3.11-slim`) |
| Node.js on the host | Not needed: the frontend is built in a container (`node:22-alpine`) |
| LLM provider | Needed only for the chat agent and for code generation: an OpenRouter, Ollama Cloud or other OpenAI-compatible endpoint with an API key. The walkthrough runs without one |

## Architectures and operating systems

| Platform | State |
|---|---|
| macOS on ARM64 (Apple silicon) with Docker Desktop | Checked: the local release checks of Beta 3 to Beta 6 and of the 1.0.0 release candidate ran here |
| Linux | The reference deployment runs on a Linux VM; the application images are built on x86-64 Linux by CI. No local walkthrough on Linux is recorded |
| Windows | Not checked |

## Host size

No minimum was measured. Known values:

- The Beta 3 walkthrough ran on a host with 12 logical CPUs and 18 GiB of
  memory; the Docker VM had 12 CPUs and about 7.75 GiB
  ([record](releases/beta3/local-walkthrough.md)).
- The production Compose file limits the services to: backend 2 GiB, code
  generation service 2 GiB, Neo4j 2 GiB, runner 1 GiB, frontend 256 MiB
  (`*_MEM_LIMIT` settings). Pipeline runs share a separate budget of 4 CPUs
  and 8 GiB by default (`CODEGEN_EXECUTION_CPU_BUDGET`,
  `CODEGEN_EXECUTION_MEMORY_GIB`).
- The [production guide](production-multi-user.md) states that these defaults
  leave room for the services on a host with 8 vCPUs and 30 GiB.
- Disk: images, model caches and validation workspaces grow with use; watch
  free space on the folder behind `CODEGEN_VALIDATION_HOST_WORKDIR`.

## Browser

The frontend uses Tailwind CSS 4 and needs Safari 16.4, Chrome 111 or
Firefox 128, or newer. The browser tests run with Chromium (Playwright).

| Item | State |
|---|---|
| Smallest supported screen width | **1024 px.** At 768 px the editor works with small defects (for example, one label runs under a button). A phone is not supported: at 390 px the editor is not usable. The browser test `frontend/e2e/narrow-screens.spec.ts` checks that the main controls are reachable and not covered at 1024 px and 768 px |
| Keyboard | A library item is added to the canvas with Enter or Space; a step on the canvas is selected with Enter and moved with the arrow keys. Browser tests check these with the keyboard only (`frontend/e2e/editor.spec.ts`), and run automated accessibility checks (axe) on the editor, the dialogs and each step of the tour (`frontend/e2e/accessibility.spec.ts`). Keyboard use of the whole application was not checked step by step |
| Screen readers | Not checked |

## Language models

The chat agent and code generation work with an OpenAI-compatible endpoint
(see the table above). All model measurements made for 1.0.0 used one model,
`openai/gpt-oss-120b` through OpenRouter with low reasoning effort. No other
model, and no self-hosted model, was measured. The quality of model results is not promised
([support policy](support-policy.md#not-promised)).

## Development

To run the tests and the frontend outside Docker:

| Item | Version | Source |
|---|---|---|
| Python | 3.11 or newer | `requires-python` in `packages/agents/pyproject.toml`, `codegen/pyproject.toml`, `runner/pyproject.toml`. CI tests the library on 3.11 and 3.12 and the services on 3.11 |
| Node.js | 22 (CI); the quickstart names 22.12 or newer for native frontend development | `.github/workflows/test-suite.yml`, `frontend/Dockerfile` |
| uv | Used for the virtual environments of `packages/agents`, `codegen` and `runner` (each has a `uv.lock`) | |
| Docker | For the Compose check and the tests that start containers | |

See the [contribution guide](../CONTRIBUTING.md) for the commands.
