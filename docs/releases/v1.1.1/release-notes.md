# inLUMEN 1.1.1 (`v1.1.1`)

Released on 2026-12-21. A patch release of
[1.1.0](../v1.1.0/release-notes.md), which was released on the same day.

Nothing changes in the application, the formats or the public API. The
changes are in how a release reaches the reference instance, and in the
documentation. What 1.x keeps stable is in the
[support and versioning policy](../../support-policy.md).

Versions: inLUMEN `v1.1.1`; Python packages `inlumen-agents`,
`inlumen-codegen-service` and `inlumen-runner-service` `1.1.1`; frontend
`1.1.1`; the backend has no version field. Formats, unchanged since 1.0.0:
Project JSON `inlumen.project@2`, artifact contract `@4`, bundle manifest
`@3`, run spec `@4`, Task package version 1, public API `/api/v1`, database
schema version 1.

## What 1.1.1 contains compared with 1.1.0

- **One workflow for a release** (#342, #344). A push to `main` starts the
  `Release` workflow (`.github/workflows/release.yml`). It runs the Test
  suite, publishes the four images of the pushed commit and deploys that
  commit, each step only after the one before it passed.

  Before, three workflows started each other with `workflow_run`. GitHub
  runs such workflows in the context of the default branch. When `develop`
  became the default branch, the chain stopped before the deploy: 1.1.0 was
  deployed with a manual run of `Deploy`.

  What differs for an operator:
  - The Test suite no longer starts by itself for a push to `main`; it runs
    as the first job of `Release`.
  - A manual run of `Container images` on `main` publishes the images but
    does not deploy. Run `Deploy` with the commit afterwards.
  - A manual run of `Deploy` with a commit on `main` works as before, for a
    redeploy or a rollback.

- **Project description** (#59). `docs/README.md` has the second-level
  sections of the DATAPACT template again. "Pipeline component model",
  "Development and test suite" and "Gateway API and Swagger" are now
  sub-sections of template sections. No text was removed.

## Upgrade notes

None. There is no database migration, no new setting and no changed
default. The application code is the same as in 1.1.0; only the version
numbers differ.

## Not verified in this release

- **The `Release` workflow had never run before this release.** It can only
  run for a push to `main`, so the merge of this release is its first run.
  If it does not deploy, the manual run of `Deploy` is used; the GitHub
  release text says which of the two happened.
- **Two pushes to `main` close together.** How the `concurrency` groups of
  the called workflows behave in that case was not tried.
- **The template.** The template file of the project description is not in
  the repository. The structure of the page on 2026-05-28 was taken as the
  reference; a newer DATAPACT template may differ.
- **`inlumen-agents` on PyPI.** 1.1.1 was not uploaded to PyPI when these
  notes were written. The library code is the same as in 1.0.2, which is on
  PyPI.
- What was not verified in 1.1.0 still applies; see the
  [release notes of 1.1.0](../v1.1.0/release-notes.md#not-verified-in-this-release).
