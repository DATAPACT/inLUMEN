# Support and versioning policy (draft)

> **Proposal, not agreed.** The sections "Stable in 1.x", "Not promised" and
> "Security fixes" are the recommendation of Decision 2 in the plan for the
> first stable release (PR #236). The sections "Version numbers" and "Betas"
> are added by this draft. The owner of the project has not decided. Until a
> decision is made, the [security policy](../SECURITY.md) and the beta
> release notes apply, and nothing on this page is a promise.

## Version numbers

inLUMEN follows semantic versioning from 1.0.0: `MAJOR.MINOR.PATCH`. The tag of
the repository is the product version. The `inlumen-agents` library has the
same version as the release it is built from.

- A **patch** release (1.0.1) fixes defects and changes no format.
- A **minor** release (1.1.0) adds features. Files and API calls that worked
  with an earlier 1.x keep working.
- A **major** release (2.0.0) may change what is listed as stable below. Its
  release notes say what changes and how to move.

## Stable in 1.x

Files written and calls made with any 1.x release work with every later 1.x
release:

| Item | Version kept | Reference |
|---|---|---|
| Project JSON | `inlumen.project@2` | [format reference](reference/formats.md#project-json) |
| Artifact contract and bundle manifest | `inlumen.artifact-contract@4`, `inlumen.deployment-bundle@3` | [format reference](reference/formats.md#bundle-manifest-and-run-spec) |
| Task package | version 1 | [format reference](reference/formats.md#task-package) |
| Public API | `/api/v1` and its OpenAPI document | [format reference](reference/formats.md#public-api-apiv1-and-its-openapi-document) |
| `inlumen-agents` | its declared public API | [`packages/agents/README.md`](../packages/agents/README.md) |
| Installation | an in-place upgrade from every 1.x release to a later 1.x release | [upgrade guide](upgrade.md) |

A new version of a format may be added in a minor release, as long as the
version above is still read.

## Not promised

- The internal routes that the frontend uses (all routes outside `/api/v1`,
  for example `/api/graph/...` and `/simple_chat`). They may change in any
  release.
- That generated code is the same between versions, or between two runs of
  the same version.
- The quality of the results of the language models.
- Known limits of the deployment, for example that the code generation
  service holds the Docker socket and that internal traffic is plain HTTP
  behind the proxy ([production guide](production-multi-user.md)).

## Security fixes

Security fixes are made for the **latest 1.x release only**. A fix is
released as a new patch or minor version; older releases do not get
backports. Report vulnerabilities as described in the
[security policy](../SECURITY.md).

## Betas

The betas (1.0.0 Beta 1 to Beta 6) are not supported after 1.0.0. For moving
from Beta 6, see the [upgrade guide](upgrade.md).
