#!/usr/bin/env bash
# Tests of scripts/deploy_vm.sh and scripts/backup_vm.sh with stand-ins.
#
#   bash scripts/tests/test_deploy_vm.sh
#
# Nothing here talks to Docker, Git, restic or the network: `docker`, `git`,
# `curl` and `jq` are small scripts in a temporary PATH that log every call
# and answer as the scenario says. The real `flock` and `timeout` are used
# when they exist (Linux, as on the VM and in CI); otherwise stand-ins take
# their place and the tests that need the real ones are skipped.
#
# Scenarios: no pending schema step; pending step with a good backup; pending
# step with a failed backup; database not reachable (with a failed and with a
# good backup); a backup that does not finish in time; the weekly backup on
# its own; the network for plugin tools.
set -uo pipefail

REPO_ROOT=$(cd "$(dirname "$0")/../.." && pwd)
PREV=1111111111111111111111111111111111111111
NEXT=2222222222222222222222222222222222222222
FAILURES=0
TESTS=0
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

REAL_FLOCK=$(command -v flock || true)
REAL_TIMEOUT=$(command -v timeout || true)

fail() { echo "  FAIL: $*"; FAILURES=$((FAILURES + 1)); }
assert_log() {  # assert_log <pattern> <message>
  grep -qE -- "$1" "$CALLS" || fail "$2 (no call matches '$1')"
}
refute_log() {  # refute_log <pattern> <message>
  if grep -qE -- "$1" "$CALLS"; then fail "$2 (a call matches '$1')"; fi
}
assert_before() {  # assert_before <first pattern> <second pattern>
  local first second
  first=$(grep -nE -- "$1" "$CALLS" | head -1 | cut -d: -f1)
  second=$(grep -nE -- "$2" "$CALLS" | head -1 | cut -d: -f1)
  if [ -z "$first" ] || [ -z "$second" ] || [ "$first" -ge "$second" ]; then
    fail "'$1' must come before '$2'"
  fi
}
assert_equal() {  # assert_equal <actual> <expected> <message>
  [ "$1" = "$2" ] || fail "$3: got '$1', expected '$2'"
}

make_stubs() {  # make_stubs <bin dir>
  local bin=$1
  mkdir -p "$bin"

  cat >"$bin/git" <<'EOF'
#!/usr/bin/env bash
echo "git $*" >>"$CALLS"
args=("$@")
[ "${args[0]}" = -c ] && args=("${args[@]:2}")
case "${args[0]}" in
  rev-parse) cat "$STATE/head" ;;
  fetch|cat-file) ;;
  checkout) echo "${args[${#args[@]}-1]}" >"$STATE/head" ;;
  show)
    case "${args[1]}" in
      *:scripts/backup_vm.sh) cat "$REPO_ROOT/scripts/backup_vm.sh" ;;
      *) exit 1 ;;
    esac ;;
  *) echo "unexpected git call: $*" >&2; exit 1 ;;
esac
EOF

  cat >"$bin/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >>"$CALLS"
image_for() {  # the image .env.deploy names for a service
  local var
  case "$1" in
    backend) var=INLUMEN_BACKEND_IMAGE ;; codegen) var=INLUMEN_CODEGEN_IMAGE ;;
    runner) var=INLUMEN_RUNNER_IMAGE ;; frontend) var=INLUMEN_FRONTEND_IMAGE ;;
  esac
  sed -n "s/^$var=//p" .env.deploy 2>/dev/null
}
if [ "$1" = compose ]; then
  shift
  while [ $# -gt 0 ]; do
    case "$1" in -p|--env-file|-f) shift 2 ;; *) break ;; esac
  done
  case "$1" in
    pull|logs|start) exit 0 ;;
    up) touch "$STATE/up"; exit 0 ;;
    run)
      case " $* " in
        *'migrate.main(["--pending"])'*)
          case "${STUB_PENDING:-none}" in
            none) echo "inLUMEN database schema has no pending step (this release knows version 1)" ;;
            pending) echo "inLUMEN database schema steps pending: 1"; exit 3 ;;
            unreachable) echo "inLUMEN database schema version could not be read: refused" >&2; exit 1 ;;
            silent) exit 0 ;;
            hang) sleep 60 ;;
          esac
          exit 0 ;;
      esac
      exit 1 ;;
    ps)
      [ -f "$STATE/up" ] || exit 0
      echo "id-${*: -1}" ;;
    *) echo "unexpected docker compose call: $*" >&2; exit 1 ;;
  esac
  exit 0
fi
case "$1" in
  inspect)
    case "$3" in
      *State.ExitCode*) echo 0 ;;
      *State.Status*)
        # Cancel the deploy once, as GitHub does: SIGTERM to the deploy
        # script (the parent of the $(...) subshell that runs this stub).
        if [ "${STUB_TERM_ON_HEALTH:-}" = 1 ] && [ ! -e "$STATE/term-sent" ]; then
          touch "$STATE/term-sent"
          deploy_pid=$(cut -d' ' -f4 "/proc/$PPID/stat")
          echo "signal TERM to $deploy_pid" >>"$CALLS"
          kill -TERM "$deploy_pid"
        fi
        echo running/healthy ;;
      *Config.Image*) image_for "${4#id-}" ;;
    esac ;;
  image) exit 0 ;;
  network)
    case "$2" in
      inspect)
        [ -f "$STATE/network-${*: -1}" ] || { echo "Error: No such network" >&2; exit 1; }
        echo "${*: -1}" ;;
      create)
        [ "${STUB_NETWORK_CREATE_FAIL:-}" = 1 ] && exit 1
        touch "$STATE/network-${*: -1}"; echo "network-id" ;;
    esac ;;
  ps)
    case "$*" in
      *service=postgres*) echo pg-id ;;
      *service=neo4j*) echo neo4j-id ;;
    esac ;;
  exec)
    [ "${STUB_BACKUP_FAIL:-}" = pg_dump ] && { echo "pg_dump: connection refused" >&2; exit 1; }
    echo "-- dump" ;;
  stop|start) exit 0 ;;
  run)
    case "$*" in
      *"cp -a /src"*)
        if [ "${STUB_BACKUP_FAIL:-}" = hang ]; then sleep 30; fi ;;
      *"restic/restic"*" backup "*)
        [ "${STUB_BACKUP_FAIL:-}" = restic ] && { echo "restic: repository locked" >&2; exit 1; } ;;
    esac
    exit 0 ;;
  *) echo "unexpected docker call: $*" >&2; exit 1 ;;
esac
EOF

  cat >"$bin/curl" <<'EOF'
#!/usr/bin/env bash
echo "curl $*" >>"$CALLS"
EOF

  # Writes only the result of the deployment record.
  cat >"$bin/jq" <<'EOF'
#!/usr/bin/env bash
while [ $# -gt 0 ]; do
  [ "$1" = --arg ] && [ "$2" = result ] && { printf '{"result": "%s"}\n' "$3"; exit 0; }
  shift
done
EOF

  if [ -z "$REAL_FLOCK" ]; then
    cat >"$bin/flock" <<'EOF'
#!/usr/bin/env bash
echo "flock $*" >>"$CALLS"
EOF
  fi
  if [ -z "$REAL_TIMEOUT" ]; then
    cat >"$bin/timeout" <<'EOF'
#!/usr/bin/env bash
while [[ "$1" == -* ]]; do shift; done
shift
exec "$@"
EOF
  fi
  chmod +x "$bin"/*
}

# Sets up a fresh deployment folder and environment for one scenario.
setup() {  # setup <name>
  TESTS=$((TESTS + 1))
  echo "- $1"
  CASE="$WORK/$TESTS"
  export STATE="$CASE/state" CALLS="$CASE/calls.log" REPO_ROOT
  export HOME="$CASE/home" USER=deploy-test
  export INLUMEN_DEPLOY_DIR="$CASE/deploy"
  mkdir -p "$STATE" "$HOME/.config/inlumen-backup" "$HOME/backups/inlumen-restic" "$INLUMEN_DEPLOY_DIR"
  : >"$CALLS"
  echo "$PREV" >"$STATE/head"
  echo "test-password" >"$HOME/.config/inlumen-backup/restic-password"
  printf 'POSTGRES_USER=inlumen\n' >"$INLUMEN_DEPLOY_DIR/.env.production"
  printf 'INLUMEN_BACKEND_IMAGE=ghcr.io/datapact/inlumen-backend:%s\n' "$PREV" \
    >"$INLUMEN_DEPLOY_DIR/.env.deploy"
  make_stubs "$CASE/bin"
  export PATH="$CASE/bin:$ORIGINAL_PATH"
  export INLUMEN_HEALTH_TIMEOUT=5
  unset STUB_PENDING STUB_BACKUP_FAIL STUB_TERM_ON_HEALTH STUB_NETWORK_CREATE_FAIL INLUMEN_BACKUP_TIMEOUT \
    INLUMEN_HEALTH_URL INLUMEN_PENDING_TIMEOUT INLUMEN_DEPLOY_WITHOUT_BACKUP
}

# Runs the deploy script and stores its exit code and output.
deploy() {
  local guard=()
  # With the real flock, a backup that waited for the deploy's own lock would
  # hang for an hour; stop such a run after 120 seconds.
  [ -n "$REAL_TIMEOUT" ] && guard=(timeout 120)
  ${guard[@]+"${guard[@]}"} bash "$REPO_ROOT/scripts/deploy_vm.sh" "$NEXT" >"$CASE/out.log" 2>&1
  STATUS=$?
}

record_result() {
  local file
  file=$(find "$INLUMEN_DEPLOY_DIR/state/deployments" -name '*.json' 2>/dev/null | sort | tail -1)
  [ -n "$file" ] && sed -n 's/.*"result": "\([a-z-]*\)".*/\1/p' "$file"
}

expect_deployed() {
  assert_equal "$STATUS" 0 "exit code"
  assert_equal "$(cat "$STATE/head")" "$NEXT" "checked-out commit"
  assert_equal "$(record_result)" deployed "deployment record"
  assert_log "^docker compose .* up -d --no-build" "the new version is started"
}

expect_stopped_before_migration() {
  assert_equal "$STATUS" 1 "exit code"
  assert_equal "$(cat "$STATE/head")" "$PREV" "checked-out commit"
  assert_equal "$(record_result)" backup-failed "deployment record"
  refute_log "^docker compose .* up " "nothing is started or recreated"
  refute_log "^git .*checkout" "the checkout is not changed"
  assert_equal "$(cat "$INLUMEN_DEPLOY_DIR/.env.deploy")" \
    "INLUMEN_BACKEND_IMAGE=ghcr.io/datapact/inlumen-backend:$PREV" ".env.deploy is unchanged"
  [ -e "$INLUMEN_DEPLOY_DIR/.env.deploy.next" ] && fail ".env.deploy.next is left behind"
  assert_log "^docker compose .* start neo4j" "Neo4j is started in case the backup left it stopped"
  grep -q "Deploy stopped before the migration" "$CASE/out.log" || fail "the log says why the deploy stopped"
}

show_output_on_failure() {  # show_output_on_failure <failures before>
  if [ "$FAILURES" -gt "$1" ]; then
    echo "  --- output ---"; sed 's/^/  | /' "$CASE/out.log"
    echo "  --- calls ---"; sed 's/^/  | /' "$CALLS"
  fi
}

ORIGINAL_PATH=$PATH

before=$FAILURES
setup "no pending schema step: no backup, deploy as before"
export STUB_PENDING=none
deploy
expect_deployed
assert_log "^docker compose .*--env-file .*\.env\.deploy\.next .* run --rm --no-deps -T migrate python -c import migrate; migrate.main\(\[\"--pending\"\]\)" \
  "the check runs in the new image"
refute_log "^git show" "the backup script is not read"
refute_log "^docker exec .*pg_dump" "no backup is taken"
show_output_on_failure "$before"

before=$FAILURES
setup "pending schema step and a good backup: backup first, then deploy"
export STUB_PENDING=pending
started=$SECONDS
deploy
expect_deployed
assert_log "^git show $NEXT:scripts/backup_vm.sh" "the backup script of the new commit is used"
assert_log "^docker exec pg-id pg_dump" "Postgres is dumped"
assert_log "^docker run .*restic/restic:[0-9.]+ backup --host inlumen-vm --tag pre-migration /data" \
  "the snapshot is tagged pre-migration"
refute_log "restic/restic:[0-9.]+ forget" "retention is left to the weekly run"
assert_before "migrate.main" "^docker exec pg-id pg_dump"
assert_before "restic/restic:[0-9.]+ backup" "^git .*checkout"
assert_before "restic/restic:[0-9.]+ backup" "^docker compose .* up "
# The lock hand-over needs the real flock and Linux /dev/fd.
if [ -n "$REAL_FLOCK" ]; then
  grep -q "Running inside a deploy, which holds the lock" "$CASE/out.log" \
    || fail "the backup uses the lock of the deploy"
fi
[ $((SECONDS - started)) -lt 60 ] || fail "the deploy took $((SECONDS - started))s; the backup waited for the lock"
show_output_on_failure "$before"

before=$FAILURES
setup "pending schema step and a failed backup: stop before the migration"
export STUB_PENDING=pending STUB_BACKUP_FAIL=restic
deploy
expect_stopped_before_migration
assert_log "^docker start neo4j-id" "the backup restarted Neo4j after its copy"
show_output_on_failure "$before"

before=$FAILURES
setup "database not reachable and the backup fails: stop before the migration"
export STUB_PENDING=unreachable STUB_BACKUP_FAIL=pg_dump
deploy
expect_stopped_before_migration
grep -q "Could not read the schema version (exit 1)" "$CASE/out.log" || fail "the log names the unclear answer"
show_output_on_failure "$before"

before=$FAILURES
setup "database not reachable but the backup works: treated as pending, deploy"
export STUB_PENDING=unreachable
deploy
expect_deployed
assert_before "restic/restic:[0-9.]+ backup" "^docker compose .* up "
show_output_on_failure "$before"

if [ -n "$REAL_TIMEOUT" ]; then
  before=$FAILURES
  setup "backup does not finish in time: stopped, Neo4j started again, deploy stops"
  export STUB_PENDING=pending STUB_BACKUP_FAIL=hang INLUMEN_BACKUP_TIMEOUT=2
  started=$SECONDS
  deploy
  expect_stopped_before_migration
  grep -q "did not finish within 2s" "$CASE/out.log" || fail "the log names the time limit"
  [ $((SECONDS - started)) -lt 25 ] || fail "the stuck backup was not stopped in time"
  show_output_on_failure "$before"
else
  echo "- SKIPPED: backup time limit (no timeout command on this system)"
fi

before=$FAILURES
setup "tool network missing: created once, before anything else changes"
export STUB_PENDING=none
deploy
expect_deployed
assert_log "^docker network create --driver bridge inlumen_tools$" "the network is created"
assert_before "^docker network create" "^git fetch"
[ -f "$STATE/network-inlumen_tools" ] || fail "the network exists afterwards"
echo "$PREV" >"$STATE/head"
rm -f "$STATE/up"
: >"$CALLS"
deploy
assert_equal "$STATUS" 0 "exit code of the second deploy"
assert_log "^docker network inspect --format \{\{.Name\}\} inlumen_tools$" "the second deploy looks for the network"
refute_log "^docker network create" "an existing network is left as it is"
show_output_on_failure "$before"

before=$FAILURES
setup "tool network named in .env.production"
export STUB_PENDING=none
printf 'POSTGRES_USER=inlumen\nINLUMEN_RUN_TOOL_NETWORK=team_tools\n' >"$INLUMEN_DEPLOY_DIR/.env.production"
deploy
expect_deployed
assert_log "^docker network create --driver bridge team_tools$" "the configured name is used"
refute_log "inlumen_tools" "the default name is not used"
show_output_on_failure "$before"

before=$FAILURES
setup "tool network cannot be created: logged, deploy goes on"
export STUB_PENDING=none STUB_NETWORK_CREATE_FAIL=1
deploy
expect_deployed
grep -q "Could not create the Docker network inlumen_tools" "$CASE/out.log" || fail "the log says the network is missing"
show_output_on_failure "$before"

for line in 'INLUMEN_RUN_TOOL_NETWORK="team_tools"' "INLUMEN_RUN_TOOL_NETWORK='team_tools'" \
  'export INLUMEN_RUN_TOOL_NETWORK=team_tools' '  INLUMEN_RUN_TOOL_NETWORK = team_tools  ' \
  'INLUMEN_RUN_TOOL_NETWORK=team_tools # tools of team A'; do
  before=$FAILURES
  setup "tool network written as: $line"
  export STUB_PENDING=none
  printf 'INLUMEN_RUN_TOOL_NETWORK=first_value\n%s\n' "$line" >"$INLUMEN_DEPLOY_DIR/.env.production"
  deploy
  expect_deployed
  assert_log "^docker network create --driver bridge team_tools$" "the name is read as Compose reads it"
  show_output_on_failure "$before"
done

before=$FAILURES
setup "tool network empty in .env.production: the default name"
export STUB_PENDING=none
printf 'INLUMEN_RUN_TOOL_NETWORK=\n' >"$INLUMEN_DEPLOY_DIR/.env.production"
deploy
expect_deployed
assert_log "^docker network create --driver bridge inlumen_tools$" "an empty value means the default"
show_output_on_failure "$before"

before=$FAILURES
setup "tool network from the deploy's environment wins over .env.production"
export STUB_PENDING=none INLUMEN_RUN_TOOL_NETWORK=env_tools
printf 'INLUMEN_RUN_TOOL_NETWORK=file_tools\n' >"$INLUMEN_DEPLOY_DIR/.env.production"
deploy
expect_deployed
assert_log "^docker network create --driver bridge env_tools$" "the environment value is used"
unset INLUMEN_RUN_TOOL_NETWORK
show_output_on_failure "$before"

# shellcheck disable=SC2016  # the dollar sign is part of the sample value
for line in 'INLUMEN_RUN_TOOL_NETWORK=bad name;x' 'INLUMEN_RUN_TOOL_NETWORK=${OTHER}' 'INLUMEN_RUN_TOOL_NETWORK="a b"'; do
  before=$FAILURES
  setup "tool network setting that is not a plain name ($line): deploy stops"
  export STUB_PENDING=none
  printf '%s\n' "$line" >"$INLUMEN_DEPLOY_DIR/.env.production"
  deploy
  assert_equal "$STATUS" 1 "exit code"
  grep -q "Only a plain Docker network name" "$CASE/out.log" || fail "the log explains why"
  refute_log "^docker " "no docker command runs"
  refute_log "^git .*checkout" "the checkout is not changed"
  show_output_on_failure "$before"
done

before=$FAILURES
setup "check exits 0 without the 'no pending step' line: unclear, backup first"
export STUB_PENDING=silent
deploy
expect_deployed
assert_before "restic/restic:[0-9.]+ backup" "^docker compose .* up "
grep -q "Could not read the schema version (exit 0)" "$CASE/out.log" || fail "the log names the unclear answer"
show_output_on_failure "$before"

before=$FAILURES
setup "INLUMEN_DEPLOY_WITHOUT_BACKUP=1 with a pending step: no backup, loud warning"
export STUB_PENDING=pending STUB_BACKUP_FAIL=restic INLUMEN_DEPLOY_WITHOUT_BACKUP=1
deploy
expect_deployed
refute_log "pg_dump" "no backup is attempted"
grep -q "WARNING: DEPLOYING WITHOUT A BACKUP BEFORE THE MIGRATION" "$CASE/out.log" || fail "the warning line is logged"
grep -q "^::warning::" "$CASE/out.log" || fail "the warning is an Actions annotation"
show_output_on_failure "$before"

before=$FAILURES
setup "INLUMEN_DEPLOY_WITHOUT_BACKUP set to another value: ignored"
export STUB_PENDING=pending STUB_BACKUP_FAIL=restic INLUMEN_DEPLOY_WITHOUT_BACKUP=yes
deploy
expect_stopped_before_migration
show_output_on_failure "$before"

for value in 0 abc 1801; do
  before=$FAILURES
  setup "INLUMEN_BACKUP_TIMEOUT=$value is refused before anything is done"
  export STUB_PENDING=pending INLUMEN_BACKUP_TIMEOUT=$value
  deploy
  assert_equal "$STATUS" 2 "exit code"
  grep -q "INLUMEN_BACKUP_TIMEOUT must be a whole number from 1 to 1800" "$CASE/out.log" || fail "the log names the setting"
  refute_log "^(docker|git) " "no docker or git command runs"
  show_output_on_failure "$before"
done

if [ -n "$REAL_TIMEOUT" ]; then
  before=$FAILURES
  setup "check hangs (PostgreSQL not answering): stopped by its time limit, backup first"
  export STUB_PENDING=hang INLUMEN_PENDING_TIMEOUT=2
  started=$SECONDS
  deploy
  expect_deployed
  grep -q "Could not read the schema version (exit 124)" "$CASE/out.log" || fail "the log names the time limit"
  assert_before "restic/restic:[0-9.]+ backup" "^docker compose .* up "
  [ $((SECONDS - started)) -lt 30 ] || fail "the hanging check was not stopped in time"
  show_output_on_failure "$before"
else
  echo "- SKIPPED: time limit of the check (no timeout command on this system)"
fi

if [ -n "$REAL_TIMEOUT" ] && [ -r /proc/self/stat ]; then
  before=$FAILURES
  setup "job cancelled (SIGTERM) during the health checks: previous version back"
  export STUB_PENDING=none STUB_TERM_ON_HEALTH=1
  deploy
  assert_equal "$STATUS" 1 "exit code"
  assert_log "^signal TERM" "the stand-in sent SIGTERM"
  assert_equal "$(cat "$STATE/head")" "$PREV" "checked-out commit"
  assert_equal "$(cat "$INLUMEN_DEPLOY_DIR/.env.deploy")" \
    "INLUMEN_BACKEND_IMAGE=ghcr.io/datapact/inlumen-backend:$PREV" ".env.deploy is restored"
  assert_equal "$(record_result)" rolled-back-after-cancel "deployment record"
  assert_before "^signal TERM" "^git .*checkout --quiet --detach $PREV"
  [ "$(grep -cE "^docker compose .* up -d" "$CALLS")" = 2 ] || fail "the previous version is started again"
  grep -q "Deploy cancelled (SIGTERM)" "$CASE/out.log" || fail "the log names the signal"
  show_output_on_failure "$before"

  before=$FAILURES
  setup "SIGTERM before the point of no return: no rollback, nothing changed"
  export STUB_PENDING=hang INLUMEN_PENDING_TIMEOUT=60
  ${REAL_TIMEOUT:+timeout 120} bash "$REPO_ROOT/scripts/deploy_vm.sh" "$NEXT" >"$CASE/out.log" 2>&1 &
  pid=$!
  for _ in $(seq 1 50); do grep -q "migrate.main" "$CALLS" && break; sleep 0.2; done
  # The guard timeout is the parent; signal the deploy script itself.
  deploy_pid=$(grep -l "deploy_vm.sh" /proc/[0-9]*/cmdline 2>/dev/null | cut -d/ -f3 | while read -r candidate; do
    [ "$(cut -d' ' -f4 "/proc/$candidate/stat" 2>/dev/null)" = "$pid" ] && echo "$candidate"; done | head -1)
  kill -TERM "${deploy_pid:-$pid}"
  wait "$pid"
  status=$?
  [ "$status" != 0 ] || fail "the cancelled deploy must not report success"
  [ -n "$deploy_pid" ] || fail "the deploy process was not found"
  assert_equal "$(cat "$STATE/head")" "$PREV" "checked-out commit"
  refute_log "^git .*checkout" "the checkout is not changed"
  refute_log "^docker compose .* up " "nothing is started"
  grep -q "Deploy cancelled" "$CASE/out.log" && fail "no rollback runs before the point of no return"
  show_output_on_failure "$before"
else
  echo "- SKIPPED: cancelled job (needs timeout and /proc)"
fi

before=$FAILURES
setup "repository folder missing but password file present: backup refuses, no new repository"
rm -rf "$HOME/backups/inlumen-restic"
bash "$REPO_ROOT/scripts/backup_vm.sh" >"$CASE/out.log" 2>&1
assert_equal "$?" 1 "exit code"
grep -q "does not exist, but the password file does" "$CASE/out.log" || fail "the log explains why"
refute_log "RESTIC_REPOSITORY" "restic is not run"
[ -d "$HOME/backups/inlumen-restic" ] && fail "the repository folder was created"
show_output_on_failure "$before"

before=$FAILURES
setup "repository folder missing, deploy with a pending step: deploy stops"
rm -rf "$HOME/backups/inlumen-restic"
export STUB_PENDING=pending
deploy
expect_stopped_before_migration
show_output_on_failure "$before"

before=$FAILURES
setup "repository folder missing and --init: the first run may create it"
rm -rf "$HOME/backups/inlumen-restic"
bash "$REPO_ROOT/scripts/backup_vm.sh" --init >"$CASE/out.log" 2>&1
assert_equal "$?" 0 "exit code"
[ -d "$HOME/backups/inlumen-restic" ] || fail "the repository folder is created"
show_output_on_failure "$before"

before=$FAILURES
setup "unknown option of the backup script is refused"
bash "$REPO_ROOT/scripts/backup_vm.sh" --chek >"$CASE/out.log" 2>&1
assert_equal "$?" 2 "exit code"
show_output_on_failure "$before"

before=$FAILURES
setup "weekly backup on its own: takes the lock, tag weekly, retention per tag"
CASE_OUT="$CASE/out.log"
bash "$REPO_ROOT/scripts/backup_vm.sh" >"$CASE_OUT" 2>&1
assert_equal "$?" 0 "exit code"
assert_log "restic/restic:[0-9.]+ backup --host inlumen-vm --tag weekly /data" "the snapshot is tagged weekly"
assert_log "restic/restic:[0-9.]+ forget --host inlumen-vm --group-by host,tags --keep-last 3 --keep-weekly 8 --keep-monthly 6 --prune" \
  "retention is applied per tag"
grep -q "Running inside a deploy" "$CASE_OUT" && fail "a weekly run must take the lock itself"
show_output_on_failure "$before"

if [ -n "$REAL_FLOCK" ]; then
  before=$FAILURES
  setup "INLUMEN_BACKUP_LOCK_HELD without the lock: the backup waits for the lock"
  # Another process holds the lock; the backup must not take the flag at its word.
  exec 8>"$INLUMEN_DEPLOY_DIR/.deploy.lock"
  flock 8
  INLUMEN_BACKUP_LOCK_HELD=1 timeout 3 bash "$REPO_ROOT/scripts/backup_vm.sh" >"$CASE/out.log" 2>&1
  assert_equal "$?" 124 "exit code (still waiting for the lock after 3s)"
  refute_log "pg_dump" "nothing is backed up without the lock"
  exec 8>&-
  show_output_on_failure "$before"
else
  echo "- SKIPPED: lock checks (no flock command on this system)"
fi

echo
if [ "$FAILURES" -gt 0 ]; then
  echo "$FAILURES check(s) failed in $TESTS scenario(s)."
  exit 1
fi
echo "All $TESTS scenarios passed."
