#!/usr/bin/env bash
# Runs jobs on the bundle's tools worker and checks that each one is sandboxed:
# it cannot read what an earlier job left behind, nor the worker's process,
# gets only the whitelisted variables, and sees only the runtime of the image.
#
#   bash deploy/compose/tests/sandbox-check.sh [--keep]
#
# Starts the Windmill part of the bundle (Postgres, DuckLake init, the server,
# the default and one tools worker) from a fresh copy made with setup.sh, under
# its own compose project, and removes it again unless --keep is given. The
# tools worker runs SANDBOX_TOOLS_IMAGE; unset, the image is built from this
# checkout. Needs docker, curl and jq.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
repo=$(cd "$here/../.." && pwd)
keep=0
[ "${1:-}" = "--keep" ] && keep=1
fail() { echo "FAIL: $*" >&2; exit 1; }

image=${SANDBOX_TOOLS_IMAGE:-}
if [ -z "$image" ]; then
  image=goat-sandbox-check/windmill-worker-tools:local
  docker build -q -f "$repo/apps/processes/workers/Dockerfile" --target worker-tools -t "$image" "$repo" >/dev/null
fi

dir=$(mktemp -d)
cp -r "$here/compose.yaml" "$here/.env.example" "$here/setup.sh" "$here/init" "$dir/"
mkdir -p "$dir/certs"
(cd "$dir" && SETUP_SKIP_DOCKER_CHECK=1 ./setup.sh --non-interactive --admin-email admin@example.org \
  --public-url http://localhost --tls off >/dev/null)
# One tools worker, so the two probes run in the same container one after the
# other; the Windmill API on a free port next to any other bundle.
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
printf 'GOAT_TOOLS_WORKERS=1\nWINDMILL_LOCAL_PORT=%s\n' "$port" >> "$dir/.env"
project="goat-sandbox-$(basename "$dir" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
# The bundle names its network "goat"; this copy gets one of its own, apart
# from any bundle already running on the machine.
cat > "$dir/sandbox.yaml" <<EOF
networks:
  goat:
    name: $project
services:
  windmill-worker-tools:
    image: $image
  windmill-bootstrap:
    image: $image
EOF
compose() { (cd "$dir" && docker compose -p "$project" --env-file .env -f compose.yaml -f sandbox.yaml "$@"); }

cleanup() {
  local status=$?
  if [ "$status" -ne 0 ]; then
    compose logs --tail 60 windmill-worker-tools >&2 2>&1 || true
  fi
  if [ "$keep" = 1 ]; then
    echo "kept: compose project $project in $dir, Windmill on http://127.0.0.1:$port"
  else
    compose down -v --remove-orphans >/dev/null 2>&1 || true
    rm -rf "$dir"
  fi
}
trap cleanup EXIT

compose up -d --quiet-pull windmill-worker-tools windmill-worker-default >/dev/null
compose run --rm --quiet-pull windmill-bootstrap >/dev/null

api="http://127.0.0.1:$port/api"
password=$(grep -E '^WINDMILL_ADMIN_PASSWORD=' "$dir/.env" | tail -n1 | cut -d= -f2-)
token=$(curl -fsS "$api/auth/login" -H 'Content-Type: application/json' \
  -d "$(jq -n --arg p "$password" '{email: "admin@windmill.dev", password: $p}')")
call() { curl -fsS -H "Authorization: Bearer $token" -H 'Content-Type: application/json' "$@"; }
w="$api/w/goat"

# Deploy the probe on the tools tag and wait for Windmill's dependency job.
path=f/goat/sandbox_probe
call "$w/scripts/create" -d "$(jq -n --rawfile c "$here/tests/sandbox/probe.py" --arg p "$path" \
  '{path: $p, content: $c, language: "python3", tag: "tools", summary: "Sandbox probe", description: ""}')" >/dev/null
for _ in $(seq 1 60); do
  script=$(call "$w/scripts/get/p/$path")
  jq -e '.lock_error_logs // "" | length > 0' <<<"$script" >/dev/null && fail "probe dependency job: $(jq -r .lock_error_logs <<<"$script")"
  jq -e '.lock != null' <<<"$script" >/dev/null && break
  sleep 2
done
jq -e '.lock != null' <<<"$script" >/dev/null || fail "probe never got its lock"

run() {
  # run PATH ARGS_JSON -> the job's result; fails on a failed job
  local id job
  id=$(call "$w/jobs/run/p/$1" -d "$2" | tr -d '"')
  for _ in $(seq 1 150); do
    job=$(call "$w/jobs_u/completed/get/$id" 2>/dev/null) && break
    sleep 2
  done
  [ -n "${job:-}" ] || fail "job $1 did not finish"
  jq -e '.success' <<<"$job" >/dev/null || fail "job $1 failed: $(jq -c .result <<<"$job")"
  jq -c .result <<<"$job"
}

a=$(run "$path" '{}')
b=$(run "$path" "$(jq -n --arg d "$(jq -r .tmp <<<"$a")" '{peer_dir: $d}')")
echo "probe: $b"

# An earlier job's files are gone with its sandbox.
jq -e '.can_read_peer == false' <<<"$b" >/dev/null || fail "a job reads the files an earlier job left in $(jq -r .tmp <<<"$a")"
# The worker's process, and so its environment, is out of sight.
jq -e '.can_read_worker_proc == false' <<<"$b" >/dev/null || fail "a job reads the worker's environment (pid 1: $(jq -r .pid1_cmdline <<<"$b"))"
# Only whitelisted variables and Windmill's own reach a job.
whitelist=$(compose config --format json | jq -c '.services["windmill-worker-tools"].environment.WHITELIST_ENVS | split(",")')
extra=$(jq -r --argjson wl "$whitelist" \
  '.env_names - $wl | map(select(test("^(WM_.*|PATH|HOME|TZ|LANG|LC_.*|BASE_URL|BASE_INTERNAL_URL|PYTHONPATH|LD_LIBRARY_PATH)$") | not)) | join(" ")' <<<"$b")
[ -z "$extra" ] || fail "variables outside the whitelist reach a job: $extra"
# The root holds the image's runtime and the job's own /tmp, nothing else: no
# data directory, no /root, /home or /opt of the worker.
outside=$(jq -r '.can_list_root_outside - ["bin", "dev", "etc", "lib", "lib64", "proc", "python", "tmp", "usr", "venv"] | join(" ")' <<<"$b")
[ -z "$outside" ] || fail "a job sees more of the worker than its runtime: $outside"

echo "sandbox-check: PASS"
