#!/usr/bin/env bash
# Deploy one commit's published GHCR images to the production Compose project.
#
#   scripts/deploy_vm.sh <40-character commit SHA>
#
# Run on the deployment host, normally by the Deploy workflow. Steps:
#   1. Pull that commit's images (nothing is stopped yet; a failed pull
#      leaves the running deployment untouched).
#   2. Check out the commit, so the Compose file matches the images.
#   3. Start the services. Compose runs `migrate` before the backend.
#   4. Wait until backend, codegen, runner and frontend are healthy and run
#      the expected images, and until the public URL answers.
#   5. On any failure in 2-4, put back the previous checkout and image
#      settings and start them again. The same happens when the job is
#      cancelled (SIGINT or SIGTERM) during 2-4, but then without waiting for
#      health checks: the runner kills the job about 10 s after the first
#      signal. The database is NOT rolled back: a schema step that ran stays.
#      To restore the data, use the last backup: the weekly one, or one taken
#      by hand with scripts/backup_vm.sh before a risky migration.
#
# The deploy takes no backup, to keep it short. Only the four application
# containers restart; the databases keep running.
#
# Settings (environment):
#   INLUMEN_DEPLOY_DIR      checkout with docker-compose-prod.yml and
#                           .env.production (required)
#   INLUMEN_IMAGE_REGISTRY  image prefix (default: ghcr.io/datapact)
#   INLUMEN_HEALTH_URL      public URL to check (optional)
#   INLUMEN_HEALTH_TIMEOUT  seconds to wait for health, 1-600 (default: 600)
#
# Time limits, so that the worst case ends inside the 60 minutes of the
# Deploy job (deploy.yml, timeout-minutes) and GitHub never cancels a deploy
# halfway: lock wait 900 s + pull 600 s (+10 s until it is killed) + health
# checks 600 s + rollback health checks 600 s = 2710 s, about 45 minutes. The
# remaining 15 minutes are for the two `compose up` runs and git.
#
# The deploy runs no schema check. To see by hand whether deploying <sha>
# will apply a schema step, ask that commit's backend image (this changes
# nothing; exit 0 none pending, 3 pending, 1 database not readable):
#   INLUMEN_BACKEND_IMAGE=ghcr.io/datapact/inlumen-backend:<sha> docker compose \
#     -p inlumen --env-file .env.production --env-file .env.deploy \
#     -f docker-compose-prod.yml run --rm --no-deps -T migrate \
#     python -c 'import migrate; migrate.main(["--pending"])'
# (main(["--pending"]) fails on an image without the option instead of
# migrating, as `migrate.py --pending` would there.)
#
# The chosen images are written to .env.deploy next to .env.production, which
# holds no secrets. Compose reads .env.production first and .env.deploy second.
set -Eeuo pipefail

COMMIT="${1:-}"
[[ "$COMMIT" =~ ^[0-9a-f]{40}$ ]] || { echo "usage: $0 <40-character commit SHA>" >&2; exit 2; }

DIR="${INLUMEN_DEPLOY_DIR:?INLUMEN_DEPLOY_DIR is required}"
REGISTRY="${INLUMEN_IMAGE_REGISTRY:-ghcr.io/datapact}"
HEALTH_TIMEOUT="${INLUMEN_HEALTH_TIMEOUT:-600}"
LOCK_WAIT=900
PULL_TIMEOUT=600
# A value outside the range would break the time budget above; 0 must not
# mean "no limit".
in_range() {  # in_range <value> <max>: a whole number from 1 to max
  [[ "$1" =~ ^[1-9][0-9]*$ ]] && [ "$1" -le "$2" ]
}
in_range "$HEALTH_TIMEOUT" 600 || { echo "INLUMEN_HEALTH_TIMEOUT must be a whole number from 1 to 600" >&2; exit 2; }
PROJECT=inlumen
SERVICES=(backend codegen runner frontend)

cd "$DIR"
[ -f .env.production ] || { echo "$DIR/.env.production is missing" >&2; exit 1; }

# One deploy at a time. The weekly backup (scripts/backup_vm.sh) takes the
# same lock, so a deploy waits for a running backup instead of colliding.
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
# The pull uses the current checkout's Compose file with the images of the
# new commit (.env.deploy.next).
log "Pulling images for $COMMIT"
timeout --kill-after=10 "$PULL_TIMEOUT" docker compose -p "$PROJECT" --env-file .env.production \
  --env-file "$NEXT_ENV" -f docker-compose-prod.yml pull --quiet migrate "${SERVICES[@]}"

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

# 2-4. Switch, start, check. From here on, a failure or a cancelled job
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
