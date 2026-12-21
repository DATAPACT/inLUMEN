# CLAUDE.md

How to work on inLUMEN: planning with issues and milestones, branches, pull
requests and releases. Setup, tests and code rules are in
[CONTRIBUTING.md](CONTRIBUTING.md); where files belong is in
[docs/repository-structure.md](docs/repository-structure.md). Read both before a
first change. This file adds the workflow on top of them; where they differ,
this file wins.

## The short version

1. Every change starts from an issue. Every issue has a milestone (or sits in
   **Backlog**).
2. Branch from `develop`, open the pull request into `develop`.
3. `main` only receives release merges from `develop` (and hotfixes). A merge
   to `main` deploys to the reference instance.
4. A release is a milestone that is done: merge `develop` into `main`, tag
   `vX.Y.Z`, write the release notes.

## Branches

| Branch | Purpose | Who merges into it |
|---|---|---|
| `main` | The released, deployed code. Every commit on `main` is a release or a hotfix. | Release PRs from `develop`, hotfix PRs |
| `develop` | Integration branch. Holds the work for the next release. Must always pass CI. | Feature, fix and docs PRs |
| `feat/<issue>-<slug>` | New behaviour, e.g. `feat/341-export-argo-retries` | — |
| `fix/<issue>-<slug>` | Bug fix for the next release | — |
| `docs/<issue>-<slug>`, `chore/<issue>-<slug>`, `refactor/<issue>-<slug>` | Docs, tooling, dependency or structure changes | — |
| `hotfix/<version>-<slug>` | Urgent fix of the released version, branched from `main` | — |
| `release/<version>` | Optional: version bump and release notes before the release PR | — |

Branches made by Claude Code sessions may keep the `claude/` prefix, but still
target `develop` and still reference an issue.

Rules:

- Never push to `main` or `develop` directly. Everything goes through a pull
  request.
- Never merge `main` into a feature branch to "catch up"; rebase on or merge
  from `develop`.
- Delete the branch after the merge.
- Dependabot PRs target `develop` (`target-branch: develop` in
  `.github/dependabot.yml`).
- `develop` is the default branch on GitHub. The ruleset `main-protection`
  blocks deleting or force-pushing `main` and `develop`.

## Issues

Open an issue before writing code, also for small changes. A typo fix in the
docs is the only exception.

### Writing an issue

Title: short and specific, in the imperative or as a problem statement
("Export fails when a task has no output port", "Add retry settings to the
Argo export").

Body:

```markdown
## Problem
What is wrong or missing, and who is affected. Steps to reproduce for a bug.

## Proposal
What should change. Keep it to one subject; split larger work into several issues.

## Acceptance criteria
- [ ] Concrete, checkable outcomes. A reviewer can tick each one.
- [ ] Tests that must exist or pass.

## Out of scope
What this issue does not cover (link the follow-up issue if there is one).
```

If the acceptance criteria are not clear yet, add the label `needs-spec` and
do not start the work until they are.

### Labels

Each issue gets:

- **one type label:** `bug`, `enhancement`, `documentation`, `performance`, or
  `dependencies`;
- **one or more area labels:** `area:pipeline-design`, `area:ui`,
  `area:codegen`, `area:deployment`, `area:integrations`,
  `area:subpipelines`, `area:agents`;
- **status labels when they apply:** `needs-spec`, `help wanted`,
  `good first issue`.

Close an issue that will not be done with `wontfix`, `duplicate` or `invalid`
and a one-line reason. Do not create new labels without a reason; propose them
in an issue first.

### Size

An issue should fit in one pull request of a few days of work at most. When it
does not, turn it into a parent issue with a task list of child issues
(`- [ ] #123`), all in the same milestone.

## Milestones

A milestone is a planned release. It groups the issues that must be closed
before that release is made.

- **Name:** `vX.Y.Z — <theme>`, e.g. `v1.1.0 — Argo export and dependency updates`.
  Follow the earlier milestones (`v1.0.0-beta.6 — Typed data flow, run outputs and plugins`).
- **Description:** two or three sentences on the goal of the release and what
  is out of scope.
- **Due date:** set one when there is a project deadline (deliverable, review,
  demo); leave it empty otherwise.
- **Version number** follows the [support policy](docs/support-policy.md):
  - `PATCH` (1.0.3): bug fixes only, no change to formats or the public API;
  - `MINOR` (1.1.0): new features, formats stay compatible or get a new version
    next to the old one;
  - `MAJOR` (2.0.0): a breaking change to a format or the public API.
- **Backlog:** a milestone without a version for accepted issues that are not
  planned yet. New issues go there after triage. An issue with no milestone at
  all is untriaged.
- **Reminder issues** (#9 and #59) stay outside release milestones.

### Planning a release

1. Pick issues from Backlog into the next version milestone. Keep milestones
   small: a release every few weeks is better than one large release.
2. Every issue in the milestone has acceptance criteria and labels.
3. Check the milestone often: `gh issue list --milestone "v1.1.0 — …"`.
4. An issue that will not make it moves to the next milestone or back to
   Backlog, with a comment saying why. Do not let a milestone stay open
   because of one late issue.
5. The milestone is done when all its issues are closed and `develop` passes
   CI. Close the milestone when the release is tagged.

## Pull requests

- Base branch: `develop` (`main` only for releases and hotfixes).
- Title: what changes, in plain words. Keep it to one subject.
- Body:

  ```markdown
  Closes #123

  ## What changed
  ## How it was checked
  ## What was not checked
  ```

- Set the same milestone and labels as the issue.
- All checks of the Test suite must pass (see
  [CONTRIBUTING.md](CONTRIBUTING.md#checks-that-a-change-must-pass)).
- Run the tests of the components you touched before opening the PR:
  `python scripts/run_tests.py --component <name>`. Run
  `python scripts/sync_shared.py --check` when you changed a shared file.
- Merge feature PRs into `develop` with **squash merge**, so each issue is
  one commit on `develop`.
- Add a line under `## Unreleased` in [CHANGELOG.md](CHANGELOG.md) for any
  change a user would notice.
- `Closes #N` closes the issue automatically only when the PR is merged into
  the default branch. With `develop` as the default branch on GitHub this
  works; otherwise close the issue by hand after the merge.

## Releases

A release moves `develop` to `main`. The merge to `main` starts the `Release`
workflow, which runs the tests, publishes the images and deploys, one job
after the other, so only merge when the milestone is done.

1. On a `release/<version>` branch from `develop` (or directly in the release
   PR):
   - set the version in `frontend/package.json`, `packages/agents/pyproject.toml`,
     `codegen/pyproject.toml` and `runner/pyproject.toml`;
   - move the `## Unreleased` entries of the changelog under
     `## X.Y.Z — YYYY-MM-DD`;
   - write the release notes in `docs/releases/vX.Y.Z/` (see
     [docs/releases/README.md](docs/releases/README.md)), including what was
     not verified.
2. Open the release PR `develop` → `main`, titled `Release vX.Y.Z`, linking
   the milestone. Merge it with a **merge commit** (not squash), so `main` and
   `develop` share history.
3. Wait for the deploy to finish and the instance to be healthy.
4. Tag the merge commit on `main` and push the tag:

   ```bash
   git tag -a vX.Y.Z -m "inLUMEN X.Y.Z" && git push origin vX.Y.Z
   ```

   The `Release tags` job adds the version tag to the published images. A
   version tag is never moved; if something is wrong, release a new patch.
5. Create the GitHub release from the tag, with the changelog section as the
   text.
6. Close the milestone. Create the next one if it does not exist.

Pre-releases (`vX.Y.Z-rc.1`) follow the same steps; they are tags for testing
and get no fixes of their own.

### Hotfixes

For a bug in the released version that cannot wait for the next release:

1. Open an issue with the label `bug`, milestone `vX.Y.(Z+1)`.
2. Branch `hotfix/<version>-<slug>` from `main`, bump the patch version, add
   the changelog entry.
3. PR into `main`, merge, wait for the deploy, tag.
4. Merge `main` back into `develop` right away (PR `main` → `develop`), so the
   fix is not lost in the next release.

## Things that must not happen

- No direct push to `main` or `develop`; no force push to either.
- No merge to `main` outside a release or hotfix. Every merge to `main` is
  deployed to users.
- No `.env` or other secret in a commit or in a deploy copy (rsync with
  `--exclude .env`).
- No git submodules or vendored datasets; use the configured local data paths.
- No database change without a migration that follows
  [docs/migrations/README.md](docs/migrations/README.md).
- No change to a published format (`contracts/`, Project JSON, Task package,
  `/api/v1`) without a new version or a compatibility check
  ([format reference](docs/reference/formats.md)).

## Writing

Issues, PRs, commit messages, comments and docs use plain language: short
sentences, common words. Avoid words such as "chiefly", "markedly",
"leverage", "robust". Say what was checked and what was not, without
overstating.
