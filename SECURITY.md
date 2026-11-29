# Security reporting

Report suspected vulnerabilities through
[GitHub private vulnerability reporting](https://github.com/DATAPACT/inLUMEN/security/advisories/new).
This channel was enabled and verified on September 14, 2026. Reports are sent
privately to repository maintainers. Do not disclose vulnerability details,
credentials, private inputs or exploit material in public issues.

Include the affected commit/tag, deployment topology, reproduction steps,
expected impact and a minimal example with synthetic data. Redact secrets and
personal information. Do not test against someone else's deployment without
permission.

## Supported versions

| Version | Security fixes |
|---|---|
| Latest 1.x release | Yes |
| Older 1.x releases | No; upgrade to the latest 1.x release |
| 1.0.0 betas and release candidates | No |

Security fixes are made for the latest 1.x release. A fix is published as a
new patch or minor release; older releases, including the betas and the
release candidates, get no backports. **Before 1.0.0 is published, no
version gets security fixes**: there is no 1.x release yet, and Beta 6 and
the release candidates are not supported. Until then, maintainers assess
reports against `main`, and fixes go into `main` and the next release. There is no
guaranteed response time. What 1.x keeps stable is described in the
[support and versioning policy](docs/support-policy.md).

For ordinary bugs without sensitive security details, use
[GitHub issues](https://github.com/DATAPACT/inLUMEN/issues).
