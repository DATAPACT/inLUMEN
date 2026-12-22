# inLUMEN 1.1.2 (`v1.1.2`)

Released on 2026-12-22. A patch release of
[1.1.0](../v1.1.0/release-notes.md), after
[1.1.1](../v1.1.1/release-notes.md).

It updates dependencies and corrects how two wrong server settings are
reported. What 1.x keeps stable is in the
[support and versioning policy](../../support-policy.md).

Versions: inLUMEN `v1.1.2`; Python packages `inlumen-agents`,
`inlumen-codegen-service` and `inlumen-runner-service` `1.1.2`; frontend
`1.1.2`; the backend has no version field. Formats, unchanged since 1.0.0:
Project JSON `inlumen.project@2`, artifact contract `@4`, bundle manifest
`@3`, run spec `@4`, Task package version 1, public API `/api/v1`, database
schema version 1.

## What 1.1.2 contains compared with 1.1.1

- **Wrong server settings** (#356). An invalid
  `INLUMEN_SECRET_ENCRYPTION_KEY` or secret key file, and a MinIO endpoint
  that the MinIO client refuses, are answered with a 500 and a fixed message.
  Before, some routes answered 422 with the text of the library error, as if
  the request was wrong. For a key with a non-ASCII character, that text
  showed the character. The log names the setting and holds no part of the
  key.
- **Frontend packages** (#351). Minor and patch updates of 20 packages: 15
  Radix packages, `@hookform/resolvers`, `@tanstack/react-query`,
  `lucide-react`, `react-resizable-panels` and `react-router-dom`.
- **Frontend tools** (#352). Playwright, `typescript-eslint` and Vite.
- **Python services** (#350). FastAPI 0.168.3, PyYAML 6.0.5 and Ruff 0.17.8 in
  the code generation service and the runner.

## Known advisory

Pillow 13.0.0, installed in the backend for `autogen-core`, `matplotlib` and
`reportlab`, has the advisory CVE-2026-137940 (medium): a crafted image can
crash a process that uses `ImageMath` integer division or modulo. There was
no fixed release on 2026-12-22. inLUMEN does not use `ImageMath`, and the
Python files of the three packages do not name it. The dependency audit
accepts the advisory until 2027-01-31 (#354); after that day it fails again.

## Upgrade notes

None. There is no database migration, no new setting and no changed default.

## Not verified in this release

- **Manual use.** Nobody used the running application with the updated
  packages before the release. The browser tests ran in Chromium. The editor
  and the settings dialog were compared before and after #351 with
  screenshots and test data, in both themes; no visible change was found.
- **Wrong settings on a running server.** The new errors are covered by tests,
  not tried on a server with a real MinIO. The settings are not checked when
  the server starts; the error shows at first use.
- **Pillow in Task code.** Code that users generate or upload can use Pillow
  itself. This was not checked.
- **`inlumen-agents` on PyPI.** 1.1.2 was not uploaded to PyPI when these
  notes were written. The library code is the same as in 1.0.2, which is on
  PyPI.
- What was not verified in 1.1.0 still applies; see the
  [release notes of 1.1.0](../v1.1.0/release-notes.md#not-verified-in-this-release).
