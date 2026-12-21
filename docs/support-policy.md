# Support and versioning policy

What inLUMEN 1.x keeps stable, what it does not promise, and which releases
get security fixes. This policy was decided for the first stable release
(Decision 2 of the [plan for the first stable release](stable-release-plan.md#decisions)).
The current release is 1.1.0, released on 2026-12-21
([changelog](../CHANGELOG.md),
[release notes](releases/v1.1.0/release-notes.md)); 1.0.0 was released on 2026-11-29
([release notes](releases/v1.0.0/release-notes.md)).

## Version numbers

inLUMEN follows semantic versioning from 1.0.0: `MAJOR.MINOR.PATCH`. The tag of
the repository is the product version. The `inlumen-agents` library has the
same version as the release it is built from.

- A **patch** release (1.0.1) fixes defects and changes no format. Updates of
  dependencies that change nothing a user can see also fit in a patch release.
- A **minor** release (1.1.0) adds features. Files and API calls that worked
  with an earlier 1.x keep working. A feature that a user can see in the
  application, such as a new look of the editor or a new setting, makes a
  release a minor one, also when no format and no API changes.
- A **major** release (2.0.0) may change what is listed as stable below. Its
  release notes say what changes and how to move.

A release candidate (for example `v1.0.0-rc.1`, the candidate of 1.0.0) is a
test release of the version it names. It is not a stable release and gets no fixes of its own;
defects found in it are fixed in the next candidate or in the release.

## Stable in 1.x

Files written and calls made with any 1.x release work with every later 1.x
release:

| Item | Version kept | Reference |
|---|---|---|
| Project JSON | `inlumen.project@2` | [format reference](reference/formats.md#project-json) |
| Artifact contract and bundle manifest | `inlumen.artifact-contract@4`, `inlumen.deployment-bundle@3` | [format reference](reference/formats.md#bundle-manifest-and-run-spec) |
| Task package | version 1 | [format reference](reference/formats.md#task-package) |
| Public API | `/api/v1` and its OpenAPI document | [format reference](reference/formats.md#public-api-apiv1-and-its-openapi-document) |
| `inlumen-agents` | its declared public API | [`packages/agents/README.md`](../packages/agents/README.md#stability) |
| Installation | an in-place upgrade from every 1.x release to a later 1.x release. Limit: the schema version covers the backend tables only, not the six tables of the runner and the code generation service, nor the graphs stored in Neo4j | [upgrade guide](upgrade.md), [schema rule](migrations/README.md#the-rule-for-1x) |

A new version of a format may be added in a minor release, as long as the
version above is still read. The tests that check this, for example the
frozen Project JSON files and the frozen OpenAPI document, are named in the
[format reference](reference/formats.md).

## Not promised

- The internal routes that the frontend uses (all routes outside `/api/v1`,
  for example `/api/graph/...` and `/simple_chat`). They may change in any
  release.
- That generated code is the same between versions, or between two runs of
  the same version.
- The quality of the results of the language models. The release checks used
  one model, `openai/gpt-oss-120b` ([requirements](requirements.md#language-models)).
- Known limits of the deployment:
  - the code generation service holds the Docker socket of its host, so it is
    privileged infrastructure ([hardening guide](hardening-and-operations.md#worker-deployment-and-recovery));
  - traffic between the services inside a deployment is plain HTTP on the
    private Compose network; TLS ends at the proxy in front of the frontend
    (Cloudflare in the reference deployment, see the
    [production guide](production-multi-user.md)).

## Security fixes

Security fixes are made for the **latest 1.x release only**. A fix is
released as a new patch or minor version; older releases, including the betas
and the release candidates, do not get backports. Report vulnerabilities as
described in the [security policy](../SECURITY.md).

## Betas and release candidates

The betas (1.0.0 Beta 1 to Beta 6) and the release candidates of 1.0.0 are not
supported after 1.0.0. For moving from Beta 6, see the
[upgrade guide](upgrade.md).
