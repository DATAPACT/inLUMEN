# Production multi-user deployment

This deployment runs one inLUMEN installation on a VM and gives every Keycloak
identity a private personal workspace. The browser sends its Keycloak access
token; the backend validates issuer, signature, expiry, and audience, then maps
the immutable `(issuer, subject)` pair to an internal user and workspace.

The workspace ID is selected by the authenticated backend. A browser may send
`X-InLumen-Workspace-Id` to select another workspace it belongs to, but it
cannot use that header to gain membership. Requests for unknown or unauthorized
workspaces return 404.

## Isolation boundaries

- PostgreSQL rows use `workspace_id` in their primary keys and filters. This
  includes code-generation jobs, pipeline runs, node secrets, chat state, and
  chatbot configurations.
- Neo4j nodes receive a server-derived workspace label. All graph sessions add
  that label. HTTP callers cannot submit raw Cypher; server-owned agent tools
  carry an in-process capability and parameterize literal values.
- MinIO bucket names contain a non-reversible workspace digest. Generic bucket
  endpoints reject buckets outside the current workspace.
- Runner artifacts are stored below a workspace-specific directory. The runner
  and codegen APIs require the backend's private service token and trusted
  workspace header in production.
- With `AUTH_ENABLED=false`, the application uses the fixed `local-workspace`
  identity and retains the prior single-user behavior.

## Keycloak setup

Create or reuse a realm and a public client such as `inlumen-frontend`:

1. Enable the authorization-code flow and PKCE S256. Do not create a browser
   client secret.
2. Add `https://inlumen.example.com/*` as a valid redirect URI and
   `https://inlumen.example.com` as a web origin.
3. Ensure the access token contains either the configured audience, `azp`, or
   `client_id`. Set `KEYCLOAK_AUDIENCE` to that value.
4. Use the realm's exact HTTPS issuer and JWKS URLs in the production env file.

The application does not trust email or username as an identifier. Renaming a
Keycloak user therefore does not move or duplicate their data.

## VM and Cloudflare setup

1. Install Docker Engine and the Compose plugin. Keep Docker, PostgreSQL,
   Neo4j, MinIO, backend, runner, and codegen ports closed to the Internet.
2. Copy `.env.production.example` to `.env.production`, replace every sample
   secret, and pin infrastructure image versions or digests tested in staging.
3. Start the shared Cloudflare connector in its own stack. Set
   `INLUMEN_TUNNEL_NETWORK` to its existing Docker network and route the public
   inLUMEN hostname to `http://inlumen-frontend:8080`. Keep the tunnel token only
   in the shared connector stack.
4. Start the stack:

   ```sh
   docker compose --env-file .env.production -f docker-compose-prod.yml up -d
   ```

5. Check startup and the one-shot database migration:

   ```sh
   docker compose --env-file .env.production -f docker-compose-prod.yml ps
   docker compose --env-file .env.production -f docker-compose-prod.yml logs migrate backend
   ```

The production Compose file fails closed: it always sets `AUTH_ENABLED=true`,
requires Keycloak and database settings, serves a compiled frontend through
Nginx, runs the backend with Gunicorn, publishes no origin ports, and exposes
only the frontend to Cloudflare Tunnel over the private Compose network. It
sets `CORS_ALLOWED_ORIGINS` of the backend to `INLUMEN_PUBLIC_URL`, so only
the public address of the frontend may call the API from a browser.

The `migrate` service records the schema version of the database in the
table `schema_version` and applies the missing steps; see
[Migrations](migrations/README.md). Its log ends with
`inLUMEN database schema is ready (this release knows version N)`.

## Application-provided LLM

Manage shared LLM access from an administrator account. No LLM environment
variables or container restarts are needed.

1. In your existing Keycloak realm, create a realm role named `inlumen-admin`.
2. Assign that role only to the account(s) that should administer this application.
   Do not make it a default role. Ensure the frontend client's role scope includes
   it and the access token carries it in `realm_access.roles`. Sign out and back
   in after assigning it. See [Keycloak role mappings](https://www.keycloak.org/docs/latest/server_admin/index.html#_role_mappings).
3. Open inLUMEN **Settings → Manage shared LLM**.
4. Choose the provider, chat model, coding model, and API key. Turn on
   **Enable for all users**, then **Save Configuration**.

The configuration appears as **Application-provided LLM** for authenticated users
in every authorized workspace. Users without an existing selection use it by
default. Personal configurations and workspace data remain separate.

Admins can edit the settings, replace the API key, or turn sharing off from the
same form. Leave the key field blank to retain its saved value. Changing the
provider URL requires entering a new key. Turning sharing off retains the saved
configuration so it can be enabled again later. Changes apply to new LLM requests;
a request already executing may finish with the settings it previously resolved.

The API checks the signed Keycloak realm role on every admin request. Workspace
ownership, username, email, and browser flags never confer this permission.
Role removal takes effect when existing access tokens expire or are replaced.
In unauthenticated local development only, the local user can administer shared
LLM settings; production requires Keycloak authentication.

Settings are persisted once in `application_llm_settings`. The key is encrypted
with the existing `INLUMEN_SECRET_ENCRYPTION_KEY` and is never returned to the
browser, including the admin form. Keep that existing infrastructure key stable
and backed up alongside PostgreSQL. The migration creates the settings table;
no new infrastructure secrets are required. Concurrent admin edits are protected
by a revision check; reopen the form if another admin saved first.

Clients reference `application-llm` as the credential ID. The gateway controls
the provider URL, models, routing, and the fixed 8192-token output cap for chat
and code generation. Client overrides cannot redirect the shared key. The
private codegen request carries the key in a header, excluded from stored job
snapshots. Disabled settings disappear from users' configuration lists when
refreshed, and stale requests are rejected.

Shared billing still requires provider capacity and spending limits for a paid
20-user stress test. Existing codegen/runner queue limits apply; per-user LLM
quotas and a global chat concurrency limit are separate features.

## Operations

### Auth-mode changes

`AUTH_ENABLED=false` is deliberately a single shared local identity, not a
multi-user mode. The gateway records the selected mode in PostgreSQL and
allows changes automatically only when `APP_ENV=development` (the default).
Other environments refuse to start if a deployment's setting changes without
an explicit migration override. Production always requires authentication. This prevents a browser or
operator from accidentally treating local data as account data (or vice versa).

Use a distinct Compose project and distinct PostgreSQL, Neo4j, MinIO, and
runner volumes for unauthenticated local testing. If a one-time transition is
unavoidable, make verified backups, set
`INLUMEN_ALLOW_AUTH_MODE_SWITCH=true` only for that deployment startup, and
run an explicit data migration that assigns the local workspace to one named
account. The override does not infer ownership or transfer browser-local
drafts, secrets, or provider keys.

### Browser state and account switching

Authenticated browser drafts, chat history/session IDs, generation-run IDs,
model configuration metadata, and selections
are namespaced by the server-resolved user ID and workspace ID. Logout invalidates
in-flight storage handles; account/workspace changes remount private UI and its
query cache. Do not use two tabs in one browser profile as independent Keycloak
login sessions; use separate profiles for simultaneous two-user testing.

Legacy, unscoped browser entries are left intact but are **not imported into an
authenticated account**, because their owner is unknown. Users may need to
re-enter their LLM API key once so it can be encrypted in their account's
workspace. Existing server-owned workspace data is not
deleted. Auth-disabled local mode continues to use the legacy keys. Browser
namespacing prevents accidental application-level mixing; it is not encryption
or protection against someone with access to the browser profile/DevTools.

For the graph regression/integration test (no LLM calls), run:

```sh
docker compose exec -T -e RUN_NEO4J_INTEGRATION=1 backend python -m unittest discover -s tests -p test_agent_workspace_queries.py
```

This executes the actual agent-generated queries and workspace validator against
Neo4j in two synthetic workspaces, then rolls back the entire transaction.

### Clock synchronization and authentication

Keep the application VM and Keycloak host synchronized using the host's NTP
service (for example, chrony or systemd-timesyncd). Containers inherit their
host/kernel clock; do not run an NTP daemon inside each application container.
On Linux, check `timedatectl status` and, when using chrony, `chronyc tracking`.
Monitor clock offset and synchronization failures on both hosts. Docker Desktop
also depends on its Linux VM clock; check it after the machine resumes from sleep.

`KEYCLOAK_CLOCK_SKEW_SECONDS` defaults to 5 and accepts integers from 0 through
60. Invalid values fail startup. This small PyJWT leeway applies to `iat`,
`nbf`, and `exp` (including at most that many extra seconds after expiry);
signature, issuer, and audience validation remain enabled. It is not a remedy
for sustained clock drift. Keep the default unless measured operational needs
justify a different bounded value; fix host time synchronization first.

A 401 with code `token_not_yet_valid` indicates token timing outside this
tolerance. The frontend reports this separately from Keycloak login failures.
Never log bearer tokens or paste them into third-party JWT debugging sites.
See the [PyJWT leeway documentation](https://pyjwt.readthedocs.io/en/stable/usage.html#expiration-time-claim-exp).

Back up the PostgreSQL, Neo4j, MinIO, runner-artifact, and model-store volumes.
Test restores regularly. Rotate the two internal service keys and the MinIO,
Neo4j, PostgreSQL, and node-secret encryption credentials under a planned
maintenance window. Losing `INLUMEN_SECRET_ENCRYPTION_KEY` makes stored node
secrets unreadable.

Generated-code validation currently needs the Docker socket. On a single VM,
treat the codegen container as privileged infrastructure: restrict VM access,
never expose the service, and enforce resource limits. For a higher assurance
deployment, move codegen and pipeline execution to a dedicated worker VM with
a rootless container runtime; the workspace protocol and PostgreSQL schema stay
the same.

Before upgrades, run the full regression suite, browser checks, and `npm audit`.
The frontend now uses React Router 7 and Vite 8 with a locked dependency tree.
Use Node 22.12+ (the pinned production Node image meets this requirement).

See [hardening and operations](hardening-and-operations.md) for the role policy,
revision conflicts, job recovery, image pins, evaluation suite, and backup/restore commands.

## Candidate deployment and concurrent-user testing

See [the VM load-test guide](vm-load-test.md) for deploying an exact candidate
commit or release tag, creating dedicated Keycloak test users, and running
automated concurrent pipeline-design scenarios.

## Shared Cloudflare connector (single application Compose file)

Cloudflare runs as separate shared infrastructure. Start that stack before
inLUMEN so its Docker network exists, then set the actual network name in
`.env.production`:

```dotenv
INLUMEN_TUNNEL_NETWORK=cloudflare_default
```

Route the hostname to `http://inlumen-frontend:8080`. The inLUMEN stack contains
no connector and needs no tunnel token, profile, or external-network toggle.
Remove obsolete `COMPOSE_PROFILES=standalone-tunnel`,
`CLOUDFLARE_TUNNEL_TOKEN`, `CLOUDFLARED_IMAGE`, and
`INLUMEN_TUNNEL_NETWORK_EXTERNAL` entries from inLUMEN's environment file when
upgrading. Keep the tunnel token in the shared Cloudflare stack's environment.

Only the frontend joins the external tunnel network; application services use
the private network. `INLUMEN_PRIVATE_NETWORK` can preserve its existing name.
Always use `docker compose --env-file .env.production -f docker-compose-prod.yml`.
No Compose override is required. No application host ports are published.


### Application image builds

Production Compose builds the backend, migration, runner, codegen, and frontend
images from this checkout by default. Plain `up` therefore does not try to pull
the local application image names from Docker Hub. Build layers remain cached.
Infrastructure images continue to use their configured registry images.

For deployment from prebuilt registry images, configure the `INLUMEN_*_IMAGE`
overrides and set `INLUMEN_APP_PULL_POLICY=always`.

The `Container images` workflow (`.github/workflows/container-images.yml`)
publishes these images to GHCR after the Test suite passes for a push to
`main`. Each image is tagged with the full commit SHA and with `main`. When a
release tag `v<version>` is pushed (for example `v1.0.0`), the job
**Release tags** adds the tag `<version>` (`1.0.0`) to the four images that
were already published for the tagged commit, with the same digest. It
builds nothing; if one of the four images of that commit is missing, it tags
none of them. A version tag is never moved: if it already names other images,
the job fails, and a new version must be released instead.

| Compose setting | Image |
|---|---|
| `INLUMEN_BACKEND_IMAGE` (also used by `migrate`) | `ghcr.io/datapact/inlumen-backend` |
| `INLUMEN_CODEGEN_IMAGE` | `ghcr.io/datapact/inlumen-codegen-service` |
| `INLUMEN_RUNNER_IMAGE` | `ghcr.io/datapact/inlumen-runner-service` |
| `INLUMEN_FRONTEND_IMAGE` | `ghcr.io/datapact/inlumen-frontend` |

Deploy a specific commit or release tag rather than `main`, so that a
restart cannot silently change versions and a rollback is a change of tag.
The automated deploy below uses the commit tags. On pull requests
that change Dockerfiles or dependency locks, the workflow only checks that the
images build.

The frontend bundle contains its public URL and Keycloak settings, fixed at
build time. The workflow reads them from the repository variables
`INLUMEN_PUBLIC_URL`, `VITE_KEYCLOAK_URL`, `VITE_KEYCLOAK_REALM`,
`VITE_KEYCLOAK_CLIENT_ID` and `VITE_REVIEW_AI_CHANGES_DEFAULT`, and refuses to
publish without the first two. The published frontend image therefore serves
one deployment; another deployment with different values must build its own
frontend image. These values are not secrets, since every browser receives
them.

New GHCR packages may start as private. A host can pull private images only
after `docker login ghcr.io` with a token that has `read:packages`; making the
packages public removes that step.

Application containers have configurable memory/PID limits and bounded logs
(three 20 MB files per service). The frontend health check verifies Nginx's
`/healthz` endpoint; backend readiness remains a separate check. These limits
apply to the API/services, while isolated Dagster workers retain their own
resource allocation limits. Set `INLUMEN_BACKEND_MEM_LIMIT`,
`INLUMEN_RUNNER_MEM_LIMIT`, `INLUMEN_CODEGEN_MEM_LIMIT`, and
`INLUMEN_FRONTEND_MEM_LIMIT` in `.env.production` when workload measurements
justify different budgets.

Production isolated execution defaults to **two active
jobs sharing 4 CPUs and 8 GiB**, with each ML worker limited to 2 CPUs/4 GiB.
The runner accepts up to 50 outstanding jobs globally (4 per workspace); later
jobs wait for execution capacity. Configure this with
`CODEGEN_EXECUTION_MAX_ACTIVE_RUNS`, `CODEGEN_EXECUTION_CPU_BUDGET`,
`CODEGEN_EXECUTION_MEMORY_GIB`, and `CODEGEN_ML_CPU_THREADS`. Image builds and
model preparation occupy the same slots. Keep one codegen replica/process:
its execution admission controller is process-local. These limits protect the
execution budget; measure chat/provider capacity separately. For an 8-vCPU/30-GiB
host these defaults leave capacity for application services; adjust the budgets
for other hosts and workloads. See [the VM load-test guide](vm-load-test.md).

### Automated deploys

The `Deploy` workflow (`.github/workflows/deploy.yml`) starts automatically
after `Container images` publishes a commit from `main`; there is no approval
step. The `production` GitHub environment only accepts `main`. The job runs
`scripts/deploy_vm.sh` on a self-hosted runner on the VM (label `inlumen-vm`).
The script:

1. Creates the Docker network for plugin tools on a private address if it
   does not exist (`INLUMEN_RUN_TOOL_NETWORK` in `.env.production`, default
   `inlumen_tools`, a plain bridge network; see
   [Plugins](plugins.md#tools-on-a-private-address)). A failed
   `docker network create` is only logged; a value that is not a plain network
   name stops the deploy before anything changes.
2. Pulls the commit's images while the current version keeps running.
3. Asks the new backend image whether the database lacks schema steps of this
   commit. This check only reads. If steps are pending, or the answer is
   unclear (database not reachable, no answer within 2 minutes, an image
   without the check), it first runs `scripts/backup_vm.sh` of that commit,
   with the snapshot tag `pre-migration`. If the backup fails or takes longer
   than 30 minutes (`INLUMEN_BACKUP_TIMEOUT`, in seconds, 1 to 1800, default
   1800; another value stops the deploy at once with exit code 2), the
   deploy stops here: nothing has changed, and the running version keeps
   running. With no pending step, no backup is taken.
4. Checks out the commit and starts it. Compose runs `migrate` first. Only the
   application containers restart; Postgres, Neo4j and MinIO keep running.
5. Waits until backend, codegen, runner and frontend are healthy, run the
   expected images, and the public `/healthz` answers.
6. If any of this fails, checks out the previous commit with its previous
   images and starts it again.

The rollback restores code and images, not data. If a migration ran before
the failure, the older release keeps working on the newer schema (every 1.x
step only adds; see [Migrations](migrations/README.md#the-rule-for-1x)). To
go back to the data before the migration, restore the `pre-migration`
snapshot (see [Weekly backups](#weekly-backups)). The backup stops Neo4j for
the seconds of its copy.

The backup before a migration runs as the user of the GitHub runner on the
VM. `scripts/backup_vm.sh` runs `chmod 700` on the restic repository folder
and stops if that fails, so that user must **own** the repository folder: in
practice, the runner runs as the user of the weekly backup. It also needs the
password file (`~/.config/inlumen-backup/restic-password`, or
`INLUMEN_RESTIC_PASSWORD_FILE`) and must be allowed to run `docker`. A
repository of its own (`INLUMEN_RESTIC_REPO`) would split the backups and
needs `--init`. Without this, every deploy with a schema step stops before
the migration.

**Urgent deploy without a backup.** If the backup cannot be taken and a deploy
cannot wait, an operator can skip the backup for one deploy. Run the deploy
script of that commit by hand on the VM with `INLUMEN_DEPLOY_WITHOUT_BACKUP=1`:

```sh
cd /path/to/inLUMEN && git fetch origin
git show <sha>:scripts/deploy_vm.sh > /tmp/deploy_vm.sh
INLUMEN_DEPLOY_DIR=$PWD INLUMEN_DEPLOY_WITHOUT_BACKUP=1 bash /tmp/deploy_vm.sh <sha>
```

The log then shows `WARNING: DEPLOYING WITHOUT A BACKUP BEFORE THE MIGRATION`.
Do not put this setting in the environment of the runner, or every later
migration also runs without a backup.

Each step of the deploy has a time limit, so that the deploy ends within the
90 minutes of the Deploy job: waiting for the lock 15 minutes, pulling
10 minutes, the check 2 minutes, the backup 30 minutes, health checks
10 minutes. If the deploy waited 15 minutes for a running backup or deploy,
it stops without changes; run the Deploy workflow again. If the job is
cancelled after the new version was started, the previous version is put back
without waiting for its health checks; check it with
`docker compose -p inlumen ps`.

The chosen images are written to `.env.deploy` beside `.env.production`;
Compose must read both, in that order, for manual commands to use the same
images. Each deploy is recorded in `state/deployments/`.

To redeploy or roll back to an earlier commit, run the `Deploy` workflow
manually with that commit's full SHA; its images must already be published.

The workflow needs the repository variables `INLUMEN_VM_CHECKOUT` (the VM
checkout path) and `INLUMEN_PUBLIC_URL`. Because the repository is public,
only workflows that cannot be started from forks may use the `inlumen-vm`
runner, and pull requests from outside contributors must require approval
before their workflows run.

### Weekly backups

`scripts/backup_vm.sh` makes an incremental, encrypted [restic](https://restic.net)
snapshot of the Postgres database (`pg_dump`, no downtime), the Neo4j data
(Neo4j is stopped for the few seconds of the copy), MinIO, the runner
artifacts and `.env.production`. restic stores only data it has not stored
before, so weekly runs are small, and every snapshot restores in full. Each
snapshot carries a tag: `weekly` for the cron job, `pre-migration` for the
backup that a deploy takes before a schema step (`INLUMEN_BACKUP_TAG`). For
each tag it keeps the last 3 snapshots, 8 weekly and 6 monthly
(`INLUMEN_BACKUP_KEEP_WEEKLY`, `INLUMEN_BACKUP_KEEP_MONTHLY`); a
`pre-migration` run skips this clean-up, and the next weekly run applies it.
Deploys and backups share a lock, so they never run at the same time.

Setup on the VM, once:

```sh
mkdir -p ~/.config/inlumen-backup
openssl rand -base64 32 > ~/.config/inlumen-backup/restic-password
chmod 600 ~/.config/inlumen-backup/restic-password
# Every Sunday at 03:00 (VM time)
( crontab -l 2>/dev/null; echo '0 3 * * 0 /path/to/inLUMEN/scripts/backup_vm.sh >> $HOME/backups/inlumen-backup.log 2>&1' ) | crontab -
```

Replace `/path/to/inLUMEN` with the folder of the checkout on the VM. Cron
expands `$HOME` when the job runs. Run the script once by hand with `--init`
after this setup: only a run with `--init` creates the repository.

```sh
/path/to/inLUMEN/scripts/backup_vm.sh --init   # first run creates the repository
```

If the password file exists but the repository folder does not, the script
stops with "Repository ... does not exist, but the password file does". It
does not create a second, empty repository: this usually means another user,
another `$HOME` or a wrong `INLUMEN_RESTIC_REPO`. Every deploy with a schema
step stops until this is fixed. The deploy runs the same script before a
migration, so the user of the GitHub runner must own the same repository
folder and read the same password file (see [Automated deploys](#automated-deploys)).

Store a copy of the password outside the VM. Without it the backups cannot be
read. The repository (`~/backups/inlumen-restic`) is on the same disk as the
data, so it protects against mistakes and bad migrations, not against losing
the VM; copy it elsewhere for that (restic also supports S3 and SFTP).

A restore from these backups has not been carried out on the reference VM
yet. To restore, list the snapshots and restore one into a new directory
(`$R snapshots --tag pre-migration` lists only the backups taken before a
migration):

```sh
R="docker run --rm -i -e RESTIC_REPOSITORY=/repo -e RESTIC_PASSWORD_FILE=/pw \
  -v $HOME/backups/inlumen-restic:/repo -v $HOME/.config/inlumen-backup/restic-password:/pw:ro \
  -v $HOME/restore:/restore restic/restic:0.19.1"
$R snapshots
$R restore latest --target /restore
```

`/restore/data/staging/postgres.sql` loads with `psql` into an empty database;
the other directories are copies of the volumes.

### Routing more applications through the shared connector

In the VM's separate `cloudflare/docker-compose.yml`, the connector's `default`
network is `cloudflare_default`. Its additional `keycloak` network is a local
Compose key referring to the external `keycloak_default` network. This allows
it to reach Keycloak directly; it does not restrict which apps the tunnel serves.

For another app on the shared ingress network:

1. Attach only its frontend/reverse proxy to external `cloudflare_default`,
   alongside that app's private network. Keep databases off the ingress network.
2. Give the frontend a unique network alias, such as `reports-frontend`.
3. Add a public hostname route in the existing Cloudflare tunnel, for example
   `reports.example.com` to `http://reports-frontend:8080` (use its actual port).
4. Start the app's own Compose stack. No new tunnel token, host port mapping,
   or connector service is required.

Applications sharing ingress can communicate with one another on that network.
For stronger separation, give each app a dedicated ingress network and attach
the shared connector to each. For Keycloak, a dedicated ingress network shared
only by Keycloak and the connector would also remove the connector's network
access to `keycloak-postgres`. Configure that as a separate infrastructure change
so existing authentication routes remain available.
