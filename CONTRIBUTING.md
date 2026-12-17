# Contributing to inLUMEN

How to set up a development copy, run the tests, and get a change merged.
Where files belong is described in the
[repository structure](docs/repository-structure.md).

## Branches: work goes to `develop`, releases go to `main`

Pull requests go into `develop`, the default branch. `main` holds the
released code and only receives release merges from `develop` and hotfixes.
Issues, milestones, branch names and the release steps are described in
[CLAUDE.md](CLAUDE.md).

## Important: every merge to `main` is deployed

A merge to `main` builds the container images and deploys them to the
reference instance without a further approval step
([automated deploys](docs/production-multi-user.md#automated-deploys)). The
deployment rolls back the code if the new version does not become healthy,
but it does not roll back database changes. Treat a merge as a release to
users.

## Development setup

Requirements: see [requirements](docs/requirements.md#development) (Python 3.11
or newer, Node.js 22, Docker; `uv` for the library and the two services).

```bash
git clone https://github.com/DATAPACT/inLUMEN.git
cd inLUMEN
python -m pip install -r requirements-test.txt   # backend, library and code generation service
npm ci --prefix frontend
```

To run the whole application, follow the
[walkthrough](docs/prototype-quickstart.md): copy `.env.example` to `.env`,
set the three service tokens and `INLUMEN_API_PUBLIC_URL=http://localhost:5000`,
then `docker compose up --build`. The development Compose file mounts the
backend and frontend source folders, so most changes are picked up without a
rebuild.

## Tests

`scripts/run_tests.py` runs the tests and checks of each component:

```bash
python scripts/run_tests.py                        # everything
python scripts/run_tests.py --component backend    # backend unit and API tests
python scripts/run_tests.py --component agents     # inlumen-agents library
python scripts/run_tests.py --component codegen    # code generation service
python scripts/run_tests.py --component runner     # pipeline runner
python scripts/run_tests.py --component frontend   # unit tests, lint, type check, build
python scripts/run_tests.py --component compose    # both Compose configurations
python scripts/run_tests.py --component scripts    # deploy and backup scripts (bash)
```

It does not run everything that CI runs. Only CI runs the check of the
generated copies (`python scripts/sync_shared.py --check`, which you can run
yourself), the browser tests, the dependency audits, the Python, workflow and
shell lint, CodeQL, the job on graph transactions and workspace isolation
against a database, and the image builds (the development image and the
`Container images` workflow). The checks of CI are listed in
[dependency audit and lint](docs/hardening-and-operations.md#dependency-audit-and-lint).

Each component runs with its own virtual environment (`backend/.venv`,
`packages/agents/.venv`, `codegen/.venv`, `runner/.venv`) when it exists, and
with the current Python otherwise.
Browser tests run with `npm run test:e2e` in `frontend/`; they answer the API
requests themselves and need no running backend.

Add a test for every change, beside the code it tests; see
[where tests live](docs/repository-structure.md#where-tests-live).

## Checks that a change must pass

- **No unused code.** The frontend lint (`npm run lint`) fails on an unused
  variable or import; a name that starts with `_` may stay unused on purpose.
  The type check (`npm run typecheck`) fails on an unused local or parameter.
  For Python, CI reports the findings of
  `ruff check --isolated --select F,E9` (unused or undefined names, syntax
  errors) on `backend`, `codegen`, `runner`, `packages/agents/src`, `scripts`
  and `shared`; run it yourself before a pull request.
- **No `print()` in backend modules.** Backend code logs with the `logging`
  module (`logging.getLogger(__name__)`). The test
  `backend/tests/test_storage_graph_logging.py` fails on a `print()` call in
  any backend module, except the two command-line scripts `dev_runner.py` and
  `migrate.py`.
- **Accessibility.** The frontend lint includes the rules of
  `eslint-plugin-jsx-a11y`. The browser tests run axe on the editor, the
  dialogs and the tour (`frontend/e2e/accessibility.spec.ts`).
- **Colour contrast.** `frontend/src/themeContrast.test.ts` reads the colour
  tokens of both themes from `frontend/src/index.css` and fails when a text
  colour has a contrast below 4.5:1 with its background. A new pairing of
  text and background colours gets a line in that test.
- **Dependencies.** A new Python dependency goes into the lock file of its
  component; CI fails on a known advisory in `backend/requirements.lock`,
  `codegen/uv.lock` or `runner/uv.lock`, and on an advisory in a production
  dependency of the frontend.

## Comments and docstrings

- Every module starts with a docstring that says what it is for. Every public
  function, class and method has a docstring that says what it does, what it
  returns and what it raises, when that is not clear from its name and type
  hints. TypeScript exports get a `/** ... */` comment on the same terms.
- A comment says why the code does something, not what the next line does.
  Remove a comment that no longer matches the code.
- Three files keep their text as it is, because the text is copied into
  generated pipelines and bundles: `backend/plugins/adapter_runtime.py`, the
  shipped part of `backend/export/filesystem_handoff.py`, and
  `packages/agents/src/inlumen/contracts/artifact_runtime.py`. The pydantic
  models of `packages/agents/src/inlumen/codegen/schemas.py` use `#` comments,
  because a docstring would enter the OpenAPI document.
- A pull request that changes only comments or docstrings changes no code.
  Show this by comparing the syntax tree of each changed Python file, without
  docstrings, before and after (`ast.dump`).

## Shared files and generated copies

Some files are copied into several services. **Edit the source, then run:**

```bash
python scripts/sync_shared.py
```

CI runs `python scripts/sync_shared.py --check` and fails when a copy differs
from its source. The list of sources and copies is in the
[repository structure](docs/repository-structure.md#copies-made-by-scriptssync_sharedpy).

## Pull requests

- Open an issue first, with labels and a milestone (see [CLAUDE.md](CLAUDE.md)).
- Branch from `develop` and open the pull request into `develop`; never push
  to `develop` or `main` directly. Only release and hotfix pull requests go
  into `main`.
- Write `Closes #<issue>` in the description.
- Keep a pull request to one subject. A pull request that moves files changes
  no behaviour.
- Say in the description what changed, how it was checked, and what was not
  checked.
- All checks of the Test suite must pass. For a change to documentation only,
  most jobs are skipped.
- A pull request that changes a Dockerfile, a `.dockerignore`, a lock file or
  a `pyproject.toml` of an image also builds the images (`Container images`
  workflow). Any other change that could break an image (for example a moved
  module) is first seen by the image build after the merge, so build the
  images locally and say so.
- A change to a published format (`contracts/`, Project JSON, Task package,
  `/api/v1`) needs a new version or must stay compatible; see the
  [format reference](docs/reference/formats.md).
- The project owner reviews pull requests and decides which ones are merged.
  Every merge to `main` is deployed to the reference instance (see the top of
  this page), so `main` only changes with a release.

## Writing

Write code comments, commit messages and documentation in plain language:
short sentences and common words. A guide goes in `docs/` and gets a line in
the [documentation index](docs/index.md).

## Security

Report vulnerabilities privately, as described in the
[security policy](SECURITY.md), not in a public issue or pull request.
