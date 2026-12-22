# Release records

The plans, release notes and verification records of each release.
These pages describe a release at the time it was made; they are not kept up
to date. The guides for the current version are listed in the
[documentation index](../index.md).

## Layout

One folder per release, named after the version (`beta2` to `beta6`, then
the tag from `v1.0.0-rc.1` on: `v1.0.0-rc.1`, `v1.0.0`). A
folder holds only the pages that exist for that release:

| File | Content |
|---|---|
| `plan.md` | The release plan: scope, gates and their state |
| `release-notes.md` | The text published with the GitHub release |
| `verification.md` | The checks run on the release candidate and their results |
| `compatibility.md` | What was checked about data from the previous release |
| other `*.md` | Further verification records of that release |
| `evidence/<version>-<topic-or-date>/` | Machine-readable output of the checks, linked from the records |

The evidence folders keep the names they had before they were moved here
(for example `evidence/beta6-2026-11-26/`), so that the paths written in the
records and in the evidence files stay easy to find.

The plan for the release after Beta 6, [release-plan.md](../release-plan.md),
is still in `docs/`, together with the
[plan for the first stable release](../stable-release-plan.md). Both may move
here later.

## Releases

| Release | Records |
|---|---|
| 1.1.2 (`v1.1.2`, 2026-12-22), the current release | [Release notes](v1.1.2/release-notes.md) |
| 1.1.1 (`v1.1.1`, 2026-12-21) | [Release notes](v1.1.1/release-notes.md) |
| 1.1.0 (`v1.1.0`, 2026-12-21) | [Release notes](v1.1.0/release-notes.md); 1.0.1 and 1.0.2 have no folder here, their notes are in the [changelog](../../CHANGELOG.md) |
| 1.0.0 (`v1.0.0`, 2026-11-29) | [Release notes](v1.0.0/release-notes.md), [compatibility statement](v1.0.0/compatibility.md); the checks were made on the release candidate, see its verification record |
| 1.0.0 release candidate 1 (`v1.0.0-rc.1`, tagged on 2026-11-29) | [Release notes](v1.0.0-rc.1/release-notes.md), [compatibility statement](v1.0.0-rc.1/compatibility.md), [verification](v1.0.0-rc.1/verification.md) |
| 1.0.0 Beta 6 | [Plan](beta6/plan.md), [release notes](beta6/release-notes.md), [verification](beta6/verification.md), [compatibility statement](beta6/compatibility.md) |
| 1.0.0 Beta 5 | [Plan](beta5/plan.md), [release notes](beta5/release-notes.md), [verification](beta5/verification.md) |
| 1.0.0 Beta 4 | [Release notes](beta4/release-notes.md), [verification](beta4/verification.md) |
| 1.0.0 Beta 3 | [Plan and issue review](beta3/plan.md), [release notes](beta3/release-notes.md), [compatibility and data preservation](beta3/compatibility.md), [identity isolation and recovery](beta3/auth-recovery.md), [generation and execution lifecycle](beta3/generation-lifecycle.md), [local installation walkthrough](beta3/local-walkthrough.md), [source package](beta3/source-package.md) |
| 1.0.0 Beta 2 | [Release notes](beta2/release-notes.md) |

Beta 1 has no record in the repository; its notes are on the
[GitHub release page](https://github.com/DATAPACT/inLUMEN/releases/tag/v1.0.0-beta.1).
