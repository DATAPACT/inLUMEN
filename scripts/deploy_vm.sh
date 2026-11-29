#!/usr/bin/env bash
# Deploy one commit's published GHCR images to the production Compose project.
#
#   scripts/deploy_vm.sh <40-character commit SHA>
#
# Run on the deployment host, normally by the Deploy workflow. Steps:
#   1. Pull that commit's images (nothing is stopped yet; a failed pull
#      leaves the running deployment untouched).
#   2. Ask the new backend image whether the database lacks schema steps of
#      this commit (`migrate.main(["--pending"])`, which changes nothing).
#      Only exit 0 together with the line "has no pending step" means none
#      is pending. Otherwise (steps pending, error, time limit, an image
#      without the check) run scripts/backup_vm.sh of this commit first. If
#      that backup fails, stop here: nothing has changed and the running
#      deployment keeps running. INLUMEN_DEPLOY_WITHOUT_BACKUP=1 skips this
#      backup for one urgent deploy, with a warning.
#   3. Check out the commit, so the Compose file matches the images.
#   4. Start the services. Compose runs `migrate` before the backend.
#   5. Wait until backend, codegen, runner and frontend are healthy and run
#      the expected images, and until the public URL answers.
#   6. On any failure in 3-5, put back the previous checkout and image
#      settings and start them again. The database is NOT rolled back: if a
#      migration ran, restore it from the backup of step 2. The same happens
#      when the job is cancelled (SIGINT or SIGTERM) during 3-5, but then
#      without waiting for health checks: the runner kills the job about
#      10 s after the first signal.
#
# Only the four application containers restart; the databases keep running.
# The backup of step 2 stops Neo4j for the seconds of its copy.
#
# Before step 1 the script creates the Docker network for plugin tools on a
# private address if it does not exist (INLUMEN_RUN_TOOL_NETWORK, default
# inlumen_tools; see docs/plugins.md). It is a plain bridge network, not
# --internal: runs are attached to it alone, and they need outbound access
# (packages, models, public tool APIs). No running container is attached to
# it; pipeline runs started later join it. Tool projects declare it with
# `external: true`. A failed `docker network create` is logged and does not
# stop the deploy; a value that is not a plain network name stops it before
# anything changes.
#
# Settings (environment):
#   INLUMEN_DEPLOY_DIR      checkout with docker-compose-prod.yml and
#                           .env.production (required)
#   INLUMEN_IMAGE_REGISTRY  image prefix (default: ghcr.io/datapact)
#   INLUMEN_HEALTH_URL      public URL to check (optional)
#   INLUMEN_HEALTH_TIMEOUT  seconds to wait for health, 1-600 (default: 600)
#   INLUMEN_BACKUP_TIMEOUT  seconds the backup of step 2 may take before it
#                           is stopped and the deploy fails, 1-1800
#                           (default: 1800)
#   INLUMEN_PENDING_TIMEOUT seconds for the check of step 2, 1-120 (default: 120)
#   INLUMEN_DEPLOY_WITHOUT_BACKUP  set to 1 by an operator, on purpose, for
#                           one urgent deploy when the backup cannot be
#                           taken: the deploy then migrates without one
#   The backup reads its own settings (INLUMEN_RESTIC_*, see backup_vm.sh).
#
# Time limits, so that the worst case ends inside the 90 minutes of the
# Deploy job (deploy.yml, timeout-minutes) and GitHub never cancels a deploy
# halfway: lock wait 900 s + pull 600 s + pending check 130 s + backup
# 1800 s (+60 s until it is killed) + health checks 600 s + rollback health
# checks 600 s = 4690 s, about 78 minutes. The remaining 12 minutes are for
# the two `compose up` runs and git.
#
# The chosen images are written to .env.deploy next to .env.production, which
# holds no secrets. Compose reads .env.production first and .env.deploy second.
set -Eeuo pipefail

COMMIT="${1:-}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "usage: $0 <40-character commit SHA>" >&2; exit 2; }

DIR="${INLUMEN_DEPLOY_DIR:?INLUMEN_DEPLOY_DIR is required}"
REGISTRY="${INLUMEN_IMAGE_REGISTRY:-ghcr.io/datapact}"
HEALTH_TIMEOUT="${INLUMEN_HEALTH_TIMEOUT:-600}"
BACKUP_TIMEOUT="${INLUMEN_BACKUP_TIMEOUT:-1800}"
LOCK_WAIT=900
PULL_TIMEOUT=600
PENDING_TIMEOUT="${INLUMEN_PENDING_TIMEOUT:-120}"
# A value outside the range would break the time budget above; 0 must not
# mean "no limit".
in_range() {  # in_range <value> <max>: a whole number from 1 to max
  [[ "$1" =~ ^[1-9][0-9]*$ ]] && [ "$1" -le "$2" ]
}
in_range "$HEALTH_TIMEOUT" 600 || { echo "INLUMEN_HEALTH_TIMEOUT must be a whole number from 1 to 600" >&2; exit 2; }
in_range "$PENDING_TIMEOUT" 120 || { echo "INLUMEN_PENDING_TIMEOUT must be a whole number from 1 to 120" >&2; exit 2; }
in_range "$BACKUP_TIMEOUT" 1800 || { echo "INLUMEN_BACKUP_TIMEOUT must be a whole number from 1 to 1800" >&2; exit 2; }
PROJECT=inlumen
SERVICES=(backend codegen runner frontend)

cd "$DIR"
[ -f .env.production ] || { echo "$DIR/.env.production is missing" >&2; exit 1; }

# One deploy at a time. The weekly backup (scripts/backup_vm.sh) takes the
# same lock, so a deploy waits for a running backup instead of colliding.
# The backup of step 2 runs while this lock is held and inherits it as
# descriptor 9 (INLUMEN_BACKUP_LOCK_HELD=1), so it does not wait for itself.
exec 9>"$DIR/.deploy.lock"
flock -w "$LOCK_WAIT" 9 || { echo "Another deploy or backup held the lock for ${LOCK_WAIT}s; nothing changed. Run the Deploy workflow again later." >&2; exit 1; }

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }

compose() {
  local env_files=(--env-file .env.production)
  [ -f .env.deploy ] && env_files+=(--env-file .env.deploy)
  docker compose -p "$PROJECT" "${env_files[@]}" -f docker-compose-prod.yml "$@"
}

write_env() {  # write_env <file> <sha>
  cat >"$1" <<EOF
# Written by scripts/deploy_vm.sh. Images for commit $2.
INLUMEN_BACKEND_IMAGE=$REGISTRY/inlumen-backend:$2
INLUMEN_CODEGEN_IMAGE=$REGISTRY/inlumen-codegen-service:$2
INLUMEN_RUNNER_IMAGE=$REGISTRY/inlumen-runner-service:$2
INLUMEN_FRONTEND_IMAGE=$REGISTRY/inlumen-frontend:$2
INLUMEN_APP_PULL_POLICY=missing
EOF
}

expected_image() {  # expected_image <service>
  case "$1" in
    backend) echo "$REGISTRY/inlumen-backend:$COMMIT" ;;
    codegen) echo "$REGISTRY/inlumen-codegen-service:$COMMIT" ;;
    runner) echo "$REGISTRY/inlumen-runner-service:$COMMIT" ;;
    frontend) echo "$REGISTRY/inlumen-frontend:$COMMIT" ;;
  esac
}

wait_healthy() {  # wait_healthy [check_images]
  local deadline=$((SECONDS + HEALTH_TIMEOUT)) service id state image pending
  while :; do
    pending=()
    for service in "${SERVICES[@]}"; do
      id=$(compose ps -q "$service" 2>/dev/null || true)
      if [ -z "$id" ]; then pending+=("$service:missing"); continue; fi
      state=$(docker inspect -f '{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id")
      [ "$state" = "running/healthy" ] || pending+=("$service:$state")
      if [ "${1:-}" = check_images ]; then
        image=$(docker inspect -f '{{.Config.Image}}' "$id")
        [ "$image" = "$(expected_image "$service")" ] || { log "$service runs $image, expected $(expected_image "$service")"; return 1; }
      fi
    done
    if [ ${#pending[@]} -eq 0 ]; then
      if [ -z "${INLUMEN_HEALTH_URL:-}" ] || curl -fsS -o /dev/null --max-time 10 "$INLUMEN_HEALTH_URL"; then
        return 0
      fi
      pending+=("public-url")
    fi
    if [ $SECONDS -ge $deadline ]; then log "Not healthy after ${HEALTH_TIMEOUT}s: ${pending[*]}"; return 1; fi
    sleep 5
  done
}

record() {  # record <result>
  mkdir -p state/deployments
  local file
  file="state/deployments/$(date -u +%Y%m%dT%H%M%SZ)-${COMMIT:0:12}.json"
  jq -n --arg commit "$COMMIT" --arg previous "$PREV_HEAD" --arg result "$1" \
    --arg by "${GITHUB_ACTOR:-$USER}" \
    --arg run "${GITHUB_SERVER_URL:-}/${GITHUB_REPOSITORY:-}/actions/runs/${GITHUB_RUN_ID:-}" \
    '{commit: $commit, previous_commit: $previous, result: $result, by: $by, run: $run}' >"$file"
  log "Recorded $file"
}

# Private network for plugin tools. The code generation service attaches each
# pipeline run to it when it exists (codegen/app/deployment_validation.py).
trim() {  # trim <text>: without leading and trailing white space
  local text=$1
  text="${text#"${text%%[![:space:]]*}"}"
  printf '%s' "${text%"${text##*[![:space:]]}"}"
}

# The name Compose gives the code generation service: the deploy's own
# environment wins over .env.production, as in Compose, and an empty value
# means the default. In .env.production the last line wins; `export`,
# surrounding quotes and a ` # comment` after an unquoted value are read as
# Compose reads them.
tool_network_name() {
  local line value=""
  if [ -n "${INLUMEN_RUN_TOOL_NETWORK+set}" ]; then
    value=$INLUMEN_RUN_TOOL_NETWORK
  else
    while IFS= read -r line || [ -n "$line" ]; do
      if [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?INLUMEN_RUN_TOOL_NETWORK[[:space:]]*=(.*)$ ]]; then
        value=${BASH_REMATCH[2]}
      fi
    done < .env.production
    value=$(trim "$value")
    if [[ "$value" =~ ^\"(.*)\"$ ]] || [[ "$value" =~ ^\'(.*)\'$ ]]; then
      value=${BASH_REMATCH[1]}
    else
      value=${value%%[[:space:]]#*}
    fi
  fi
  value=$(trim "$value")
  printf '%s' "${value:-inlumen_tools}"
}

ensure_tool_network() {
  local name
  name=$(tool_network_name)
  if [[ ! "$name" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]]; then
    log "INLUMEN_RUN_TOOL_NETWORK is '$name'. Only a plain Docker network name (letters, digits, _ . -) is supported. Deploy stopped; nothing changed."
    exit 1
  fi
  # inspect also matches an ID prefix, so compare the name it returns.
  if [ "$(docker network inspect --format '{{.Name}}' "$name" 2>/dev/null)" = "$name" ]; then
    return 0
  fi
  if docker network create --driver bridge "$name" >/dev/null; then
    log "Created the Docker network $name for plugin tools"
  else
    log "Could not create the Docker network $name; pipeline runs keep Docker's default network"
  fi
}
ensure_tool_network

PREV_HEAD=$(git rev-parse HEAD)
PREV_ENV=$(mktemp)
if [ -f .env.deploy ]; then cp .env.deploy "$PREV_ENV"; else rm -f "$PREV_ENV"; fi

if [ "$PREV_HEAD" = "$COMMIT" ] && [ -f .env.deploy ] && grep -q ":$COMMIT\$" .env.deploy \
  && HEALTH_TIMEOUT=0 wait_healthy check_images; then
  log "Commit $COMMIT is already deployed and healthy; nothing to do."
  exit 0
fi

# 1. Pull first, while the current deployment keeps running.
git fetch --quiet origin
git cat-file -e "$COMMIT^{commit}"
NEXT_ENV="$DIR/.env.deploy.next"
write_env "$NEXT_ENV" "$COMMIT"
# The pull and the check below use the current checkout's Compose file with
# the images of the new commit (.env.deploy.next).
log "Pulling images for $COMMIT"
timeout --kill-after=10 "$PULL_TIMEOUT" docker compose -p "$PROJECT" --env-file .env.production \
  --env-file "$NEXT_ENV" -f docker-compose-prod.yml pull --quiet migrate "${SERVICES[@]}"

# 2. Back up before a schema change. The check exits 0 when nothing is
# pending, 3 when steps are pending (also when the table schema_version does
# not exist yet), 1 when the database cannot be read.
backup_before_migration() {
  local script status=0
  if [ "${INLUMEN_DEPLOY_WITHOUT_BACKUP:-}" = 1 ]; then
    log "WARNING: DEPLOYING WITHOUT A BACKUP BEFORE THE MIGRATION (INLUMEN_DEPLOY_WITHOUT_BACKUP=1). Unset it after this deploy."
    echo "::warning::Deployed $COMMIT without a backup before the migration (INLUMEN_DEPLOY_WITHOUT_BACKUP=1)"
    return 0
  fi
  script=$(mktemp)
  # The backup script of the commit being deployed, as for this script.
  git show "$COMMIT:scripts/backup_vm.sh" >"$script"
  log "Backing up before the migration (at most ${BACKUP_TIMEOUT}s)"
  INLUMEN_DEPLOY_DIR="$DIR" INLUMEN_BACKUP_LOCK_HELD=1 INLUMEN_BACKUP_TAG=pre-migration \
    timeout --kill-after=60 "$BACKUP_TIMEOUT" bash "$script" || status=$?
  rm -f "$script"
  [ "$status" = 0 ] && return 0
  [ "$status" = 124 ] && log "The backup did not finish within ${BACKUP_TIMEOUT}s and was stopped"
  log "Backup failed (exit $status). Deploy stopped before the migration; the running version is unchanged."
  # The backup restarts Neo4j itself when it stops; this covers a backup that
  # was killed during its copy of the Neo4j data.
  compose start neo4j >/dev/null 2>&1 || log "Could not start Neo4j; check: docker compose -p $PROJECT ps"
  rm -f "$NEXT_ENV" "${PREV_ENV:-}"
  record backup-failed
  exit 1
}

log "Checking for pending schema steps"
# The check calls migrate.main(["--pending"]) instead of `migrate.py
# --pending`: an image whose migrate.py has no such option would ignore the
# option and migrate, while its main() takes no argument, so this call fails
# there with a TypeError and changes nothing.
pending_status=0
pending_output=$(timeout --kill-after=10 "$PENDING_TIMEOUT" docker compose -p "$PROJECT" \
  --env-file .env.production --env-file "$NEXT_ENV" -f docker-compose-prod.yml \
  run --rm --no-deps -T migrate python -c 'import migrate; migrate.main(["--pending"])' 2>&1) \
  || pending_status=$?
printf '%s\n' "$pending_output"
if [ "$pending_status" = 0 ] && grep -q "has no pending step" <<<"$pending_output"; then
  log "No pending schema step; no backup needed"
elif [ "$pending_status" = 3 ]; then
  backup_before_migration
else
  log "Could not read the schema version (exit $pending_status); treating steps as pending"
  backup_before_migration
fi

rollback() {  # rollback [signal]
  trap - ERR
  # Keep going if the job is cancelled now; the runner kills it later anyway.
  trap '' INT TERM
  if [ -n "${1:-}" ]; then log "Deploy cancelled ($1); restoring $PREV_HEAD"; else log "Deploy failed; restoring $PREV_HEAD"; fi
  git -c advice.detachedHead=false checkout --quiet --detach "$PREV_HEAD"
  if [ -f "$PREV_ENV" ]; then cp "$PREV_ENV" .env.deploy; else rm -f .env.deploy; fi
  if [ -n "${1:-}" ]; then
    # No time to wait for health checks before the runner kills the job.
    compose up -d --remove-orphans || true
    log "Previous version started again; health not checked. Check: docker compose -p $PROJECT ps"
    record rolled-back-after-cancel
    exit 1
  fi
  # Without .env.deploy the services use local images, which Compose builds.
  if compose up -d --remove-orphans && wait_healthy; then
    log "Previous version is running again."
    record rolled-back
  else
    log "Previous version is NOT healthy. Check: docker compose -p $PROJECT ps"
    record rollback-failed
  fi
  exit 1
}

# 3-5. Switch, start, check. From here on, a failure or a cancelled job
# (SIGINT, SIGTERM) puts the previous version back.
trap rollback ERR
trap 'rollback SIGINT' INT
trap 'rollback SIGTERM' TERM
git -c advice.detachedHead=false checkout --quiet --detach "$COMMIT"
mv "$NEXT_ENV" .env.deploy
log "Starting services"
compose up -d --no-build --remove-orphans
migrate_id=$(compose ps -a -q migrate)
[ "$(docker inspect -f '{{.State.ExitCode}}' "$migrate_id")" = 0 ] || { log "Migration failed"; compose logs --tail 50 migrate; false; }
log "Waiting for health checks"
wait_healthy check_images
trap - ERR INT TERM

record deployed
rm -f "$PREV_ENV"

# Keep the images of this deploy and the previous one; remove older ones.
keep="$COMMIT"
[ "$PREV_HEAD" != "$COMMIT" ] && keep="$keep|$PREV_HEAD"
docker image ls --format '{{.Repository}}:{{.Tag}}' \
  | grep -E "^$REGISTRY/inlumen-[a-z-]+:[0-9a-f]{40}\$" \
  | grep -vE ":($keep)\$" \
  | xargs -r docker image rm >/dev/null || true
docker image prune -f >/dev/null || true
log "Deployed $COMMIT"
