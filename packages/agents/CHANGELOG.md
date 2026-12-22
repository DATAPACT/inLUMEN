# Changelog of inlumen-agents

The package is versioned with inLUMEN releases: `v1.0.0-beta.6` is 1.0.0b6,
`v1.0.0-rc.1` is 1.0.0rc1, `v1.0.0` is 1.0.0 (ADR 0005). Each entry lists the changes a user of the library can see. The
public API is defined in the Stability section of the [README](README.md); a
change to it is always listed here.

## Unreleased

## 1.1.2 (22 December 2026)

With inLUMEN `v1.1.2`. No change to the library; only the version number.

## 1.1.1 (21 December 2026)

With inLUMEN `v1.1.1`. No change to the library; only the version number.

## 1.1.0 (21 December 2026)

With inLUMEN `v1.1.0`. No change to the library; only the version number.

## 1.0.2 (3 December 2026)

With inLUMEN `v1.0.2`. No change to the public API.

### Fixed

- Artifact contracts: `validate_artifact` checks a JSON artifact against its
  schema also when `jsonschema` is not installed (for example in a sandbox
  image without it). A built-in check covers type, enum, const, required,
  properties, additionalProperties, items, minItems/maxItems and
  minimum/maximum; with `jsonschema` installed it is used as before.
- Code generation follows the values a task states. The node and pipeline
  system prompts ask for the stated split fractions, seeds, hyperparameters,
  thresholds and counts, for standard library functions instead of
  hand-written equivalents (for example scikit-learn's `train_test_split`
  with `stratify` for a stratified split), and for a deterministic row order
  in tabular outputs (the stated order, otherwise sorted by the identifier or
  grouping keys).
- Classical ML plan: `inference_parameters` no longer carries a default
  `test_size` and `random_state`. The model took the default 0.2 for the
  requirement even when the task stated a 75/25 split. The fallback (hold out
  20%, seed 42) is now a sentence in the plan's `parameter_precedence`, used
  only when the task states no split. A proposal's own `random_state` and
  `test_size` are kept.

## 1.0.1 (3 December 2026)

With inLUMEN `v1.0.1`. No change to the public API.

### Fixed

- Docker sandbox: when the base image is missing and its pull fails, the
  validation report states that the image could not be pulled, with the
  image name and the registry's error, instead of "No such image". A failed
  pull is tried once more. An image that is already present is used without
  a pull, as before (#294).
- Code generation: a task with several output ports that declares no
  `implementation.output_artifacts` now gets one planned output artifact per
  output port, each with its own path, also when the ports have no type.
  Before, only typed ports were split; untyped ports got one output bound to
  the first port, so every edge from the task read the same file and the
  sample run failed with "Bound artifacts collide". An untyped port plans a
  file when its name has an extension and a directory otherwise. Tasks with
  declared output artifacts are unchanged.

## 1.0.0 (29 November 2026)

The first stable version, with inLUMEN `v1.0.0`. It is tagged `v1.0.0` and
published on PyPI (see the [README](README.md#install)).
The classifier is now "Development Status :: 5 - Production/Stable". The
public API declared in the Stability section of the README is kept for all of
1.x. No change to the code since 1.0.0rc1.

## 1.0.0rc1 (29 November 2026)

Release candidate, with inLUMEN `v1.0.0-rc.1`, tagged on 29 November 2026.
It is not on PyPI. The classifier stayed "Development Status :: 4 - Beta"
for the candidate. Changes since `v1.0.0-beta.6` (27 November 2026).

### Added

- A declared public API: `__all__` in the public modules, listed in the new
  Stability section of the README. `tests/test_public_api.py` pins the public
  names and the signatures of the documented entry points. No name was renamed,
  moved or removed, and every import path of 1.0.0b6 still works.
- `py.typed`: type checkers now read the type hints of the package (PEP 561).
- This changelog.
- `inlumen.design.from_code.design_from_code`: infers a pipeline design from a
  ZIP of existing code, in one model call (#221, #226). Attached input files of
  the code ZIP become Sources of the design (#229). This module is not part of
  the declared public API yet.
- A plain delete, clear or connect request is carried out with one small model
  call instead of the full design agent (`inlumen.design.fast_edit`) (#218).

### Changed

- `DockerSandbox`: generated code no longer runs as root. The containers that
  run it use the user and group of the calling process, or 65532:65532 when
  that process is root (then it hands the workspace to that user first);
  `CODEGEN_SANDBOX_USER=uid:gid` sets another user (neither id may be 0). A
  bad value gives an invalid validation report. Both containers that run
  generated code (one step, or a whole pipeline) now have a read-only root,
  no capabilities, `no-new-privileges`, at most 256 processes and a 256 MB
  `/tmp`, as the deployment execution container has. `HOME`,
  `XDG_CACHE_HOME`, `TMPDIR`, `HF_HOME` and `HF_HUB_CACHE` point into a
  disk-backed folder of the run's workspace mounted at `/runtime`. A step
  runs in its work folder `/inlumen/runtime`. The single-step container had
  none of these limits before; the pipeline container had 128 processes and
  a 128 MB `/tmp`. The container that installs requirements keeps its
  network and now drops all capabilities.
- The design agent answers an edit that is not valid on its own without a
  repair round, and undoes a turn whose changes were all flagged as not valid
  alone (#217, #231). The tool results of such an edit end with a note, which
  `inlumen.design.store_contract` takes into account.
- The system prompt of the full design agent is shorter, and the canvas is sent
  to the model once per turn (#232).
- The `codegen` extra requires `pydantic<3`, because the code generator uses
  the pydantic 2 API.

## 1.0.0b6 (27 November 2026)

First release, with inLUMEN 1.0.0 Beta 6 (#171). It is built from the release
commit and tagged `v1.0.0-beta.6`; it is not on PyPI. Pre-releases
1.0.0b6.dev0 to 1.0.0b6.dev6 were published to PyPI between 5 and 20 November
2026 from `main`.

### Added

- `inlumen.contracts` (no extra): the pipeline graph model shared by the agents
  and the inLUMEN services. Port types and connection rules
  (`port_types.json`, version 1), Parallel Map and Collect scopes, the artifact
  runtime (contract `inlumen.generic-node@2`), Task package v1
  (`task_package_spec.json`), step types, node ports and parameters, node
  definitions, graph validation, subpipeline references, the connector catalog,
  plugin manifests (`inlumen.plugin@1`), implementation plans and Project JSON
  (`inlumen.project@2`). It replaced the Python copies of `shared/`.
- `inlumen.design` (extra `design`): the pipeline design agent.
  `inlumen.design.run.design()` runs it on an in-memory graph
  (`InMemoryGraphStore`) and returns a `DesignResult` with the graph, Project
  JSON, the model requests and the catalog fingerprint. `GraphStore` defines the
  graph operations; `store_contract` holds scenarios that every store must pass.
  The catalog of components, plugins and reusable pipelines is passed in as a
  `Catalog` snapshot.
- `inlumen.codegen` (extra `codegen`): the code generator.
  `inlumen.codegen.run.generate()` turns a canvas graph into one Task package
  per step and runs the same planning, generation, repair and validation as the
  codegen service. The model (`ModelClient`, `http_model()`) and the sandbox
  (`DockerSandbox`, `NoSandbox`) are chosen per run.
- Model requests are reported per request (tokens, latency, outcome) to an
  optional event sink and in the result.
- OpenAI request handling shared by chat and code generation: Chat Completions
  or Responses chosen per model, reasoning effort, and provider errors that keep
  their status and message with credentials removed.
- Declared outputs decide a step's contract and whether it trains a model.
- Numeric thread pools in the code sandboxes are limited to the CPUs of the
  sandbox.
