#!/usr/bin/env bash
# Deploy one commit's published GHCR images to the production Compose project.
#
#   scripts/deploy_vm.sh <40-character commit SHA>
#
# Run on the deployment host, normally by the Deploy workflow. Steps:
#   1. Pull that commit's images (nothing is stopped yet; a failed pull
#      leaves the running deployment untouched).
#   2. Ask the new backend image whether the database lacks schema steps of
#      this commit (`python migrate.py --pending`, which changes nothing). If
#      steps are pending, or the answer is unclear, run scripts/backup_vm.sh
#      of this commit first. If that backup fails, stop here: nothing has
#      changed and the running deployment keeps running. With no pending
#      step, no backup is taken.
#   3. Check out the commit, so the Compose file matches the images.
#   4. Start the services. Compose runs `migrate` before the backend.
#   5. Wait until backend, codegen, runner and frontend are healthy and run
#      the expected images, and until the public URL answers.
#   6. On any failure in 3-5, put back the previous checkout and image
#      settings and start them again. The database is NOT rolled back: if a
#      migration ran, restore it from the backup of step 2.
#
# Only the four application containers restart; the databases keep running.
# The backup of step 2 stops Neo4j for the seconds of its copy.
#
# Before step 1 the script creates the Docker network for plugin tools on a
# private address if it does not exist (INLUMEN_RUN_TOOL_NETWORK in
# .env.production, default inlumen_tools; see docs/plugins.md). No running
# container is attached to it; pipeline runs started later join it. A failure
# here is logged and does not stop the deploy.
#
# Settings (environment):
#   INLUMEN_DEPLOY_DIR      checkout with docker-compose-prod.yml and
#                           .env.production (required)
#   INLUMEN_IMAGE_REGISTRY  image prefix (default: ghcr.io/datapact)
#   INLUMEN_HEALTH_URL      public URL to check (optional)
#   INLUMEN_HEALTH_TIMEOUT  seconds to wait for health (default: 600)
#   INLUMEN_BACKUP_TIMEOUT  seconds the backup of step 2 may take before it
#                           is stopped and the deploy fails (default: 1800)
#   The backup reads its own settings (INLUMEN_RESTIC_*, see backup_vm.sh).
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
PROJECT=inlumen
SERVICES=(backend codegen runner frontend)

cd "$DIR"
[ -f .env.production ] || { echo "$DIR/.env.production is missing" >&2; exit 1; }

# One deploy at a time. The weekly backup (scripts/backup_vm.sh) takes the
# same lock, so a deploy waits for a running backup instead of colliding.
# The backup of step 2 runs while this lock is held and inherits it as
# descriptor 9 (INLUMEN_BACKUP_LOCK_HELD=1), so it does not wait for itself.
exec 9>"$DIR/.deploy.lock"
flock -w 3600 9 || { echo "Another deploy or backup held the lock for an hour" >&2; exit 1; }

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
ensure_tool_network() {
  local name
  name=$(sed -n 's/^INLUMEN_RUN_TOOL_NETWORK=//p' .env.production | tail -1)
  name="${name:-inlumen_tools}"
  if [[ ! "$name" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]]; then
    log "INLUMEN_RUN_TOOL_NETWORK '$name' is not a network name; not created"
    return 0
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
# Compose with the current checkout and the images of the new commit.
compose_next() {
  docker compose -p "$PROJECT" --env-file .env.production --env-file "$NEXT_ENV" \
    -f docker-compose-prod.yml "$@"
}
log "Pulling images for $COMMIT"
compose_next pull --quiet migrate "${SERVICES[@]}"

# 2. Back up before a schema change. Exit codes of `migrate.py --pending`:
# 0 nothing pending, 3 steps pending (also when the table schema_version does
# not exist yet), anything else: unknown, which is treated as pending.
backup_before_migration() {
  local script status=0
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
pending_status=0
compose_next run --rm --no-deps -T migrate python migrate.py --pending || pending_status=$?
case "$pending_status" in
  0) log "No pending schema step; no backup needed" ;;
  3) backup_before_migration ;;
  *) log "Could not read the schema version (exit $pending_status); treating steps as pending"
     backup_before_migration ;;
esac

rollback() {
  trap - ERR
  log "Deploy failed; restoring $PREV_HEAD"
  git -c advice.detachedHead=false checkout --quiet --detach "$PREV_HEAD"
  if [ -f "$PREV_ENV" ]; then cp "$PREV_ENV" .env.deploy; else rm -f .env.deploy; fi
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

# 3-5. Switch, start, check.
trap rollback ERR
git -c advice.detachedHead=false checkout --quiet --detach "$COMMIT"
mv "$NEXT_ENV" .env.deploy
log "Starting services"
compose up -d --no-build --remove-orphans
migrate_id=$(compose ps -a -q migrate)
[ "$(docker inspect -f '{{.State.ExitCode}}' "$migrate_id")" = 0 ] || { log "Migration failed"; compose logs --tail 50 migrate; false; }
log "Waiting for health checks"
wait_healthy check_images
trap - ERR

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
