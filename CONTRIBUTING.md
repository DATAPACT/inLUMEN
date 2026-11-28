# Contributing to inLUMEN

How to set up a development copy, run the tests, and get a change merged.
Where files belong is described in the
[repository structure](docs/repository-structure.md).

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
```

It does not run everything that CI runs. Only CI runs the check of the
generated copies (`python scripts/sync_shared.py --check`, which you can run
yourself), the browser tests, the dependency audit, the job on graph
transactions and workspace isolation against a database, and the image
builds (the development image and the `Container images` workflow).

Each component runs with its own virtual environment (`backend/.venv`,
`packages/agents/.venv`, `codegen/.venv`, `runner/.venv`) when it exists, and
with the current Python otherwise.
Browser tests run with `npm run test:e2e` in `frontend/`; they answer the API
requests themselves and need no running backend.

Add a test for every change, beside the code it tests; see
[where tests live](docs/repository-structure.md#where-tests-live).

## Shared files and generated copies

Some files are copied into several services. **Edit the source, then run:**

```bash
python scripts/sync_shared.py
```

CI runs `python scripts/sync_shared.py --check` and fails when a copy differs
from its source. The list of sources and copies is in the
[repository structure](docs/repository-structure.md#copies-made-by-scriptssync_sharedpy).

## Pull requests

- Branch from `main`; never push to `main` directly.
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
  this page).

## Writing

Write code comments, commit messages and documentation in plain language:
short sentences and common words. A guide goes in `docs/` and gets a line in
the [documentation index](docs/index.md).

## Security

Report vulnerabilities privately, as described in the
[security policy](SECURITY.md), not in a public issue or pull request.
