# inLUMEN

inLUMEN is a web editor for AI, machine learning and data pipelines, developed
by SINTEF in the DATAPACT project. A user draws the pipeline as a graph, by hand
or with a chat agent that edits the graph from a description of the goal. inLUMEN
then generates the code of each step, runs the pipeline in the background with
Dagster, and exports it as a Dagster project or an Argo Workflow. It records the
decisions of the user and of the agents as provenance.

![The inLUMEN pipeline editor](docs/images/inlumen-editor.jpg)

## Where to start

| Goal | Page |
|---|---|
| Try inLUMEN on one computer, without an LLM key | [Deterministic walkthrough](docs/prototype-quickstart.md) |
| Install it for several users, with Keycloak and PostgreSQL | [Production multi-user deployment](docs/production-multi-user.md) |
| Use the design agent and the code generator from Python | [The `inlumen-agents` library](packages/agents/README.md) |

## Requirements

- Docker with Docker Compose. The recorded release checks ran on macOS ARM64 with Docker Desktop; the reference deployment runs on a Linux VM; Windows was not checked.
- Python 3 on the host for the configuration step of the walkthrough.
- A current browser: Safari 16.4, Chrome 111 or Firefox 128, or newer.

Details: [requirements](docs/requirements.md).

## More

- [Documentation index](docs/index.md): all guides, the reference and the architecture decisions
- [User guide](docs/user-guide.md) and [troubleshooting](docs/troubleshooting.md)
- [Changelog](CHANGELOG.md)
- [Project description](docs/README.md): the editor, its architecture, installation details and the API
- [Release records](docs/releases/README.md): release notes and verification records of each release
- [Contribution guide](CONTRIBUTING.md)
- [Security policy](SECURITY.md)
- [License: Apache License 2.0](LICENSE)

Status: the current release is 1.1.1, a patch release of 1.1.0, released on
2026-12-21 ([changelog](CHANGELOG.md),
[release notes](docs/releases/v1.1.1/release-notes.md)). 1.1.0 was released
on the same day ([release notes](docs/releases/v1.1.0/release-notes.md),
[what was not verified](docs/releases/v1.1.0/release-notes.md#not-verified-in-this-release)).
1.0.0, the first stable version, was released on 2026-11-29
([release notes](docs/releases/v1.0.0/release-notes.md),
[support policy](docs/support-policy.md)).
