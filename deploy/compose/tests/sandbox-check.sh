#!/usr/bin/env bash
# Runs jobs on the bundle's tools worker and checks that each one is sandboxed:
# it cannot read what an earlier job left behind, nor the worker's process or
# the Windmill token, gets only the whitelisted variables, and sees only the
# runtime of the image and the data directory. Then runs real tools in the
# sandbox (layer_create, buffer) against that data directory.
#
#   bash deploy/compose/tests/sandbox-check.sh [--keep]
#
# Starts the Windmill part of the bundle (Postgres, GOAT's and DuckLake's
# schemas, the server, the default and one tools worker, the tool scripts) and
# Caddy, from a fresh copy made with setup.sh (TLS internal: jobs trust Caddy's
# own root through GOAT_CA_BUNDLE), with AUTH=False for its default user,
# under its own compose project, and removes it again unless --keep is given.
# The tools worker runs SANDBOX_TOOLS_IMAGE; unset, the image is built from
# this checkout. Needs docker, curl and jq.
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
  --public-url https://goat.example.org --tls internal >/dev/null)
# One tools worker, so the two probes run in the same container one after the
# other; the Windmill API on a free port next to any other bundle.
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
printf 'GOAT_TOOLS_WORKERS=1\nWINDMILL_LOCAL_PORT=%s\nAUTH=False\n' "$port" >> "$dir/.env"
project="goat-sandbox-$(basename "$dir" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9')"
# The bundle names its network "goat"; this copy gets one of its own, apart
# from any bundle already running on the machine.
cat > "$dir/sandbox.yaml" <<EOF
networks:
  goat:
    name: $project
services:
  caddy:
    ports: !reset []
  windmill-worker-tools:
    image: $image
  windmill-bootstrap:
    image: $image
  windmill-sync:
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

compose up -d --quiet-pull windmill-worker-default ducklake-init >/dev/null
compose run --rm --quiet-pull core-migrate >/dev/null
compose run --rm --quiet-pull windmill-bootstrap >/dev/null

api="http://127.0.0.1:$port/api"
password=$(grep -E '^WINDMILL_ADMIN_PASSWORD=' "$dir/.env" | tail -n1 | cut -d= -f2-)
token=$(curl -fsS "$api/auth/login" -H 'Content-Type: application/json' \
  -d "$(jq -n --arg p "$password" '{email: "admin@windmill.dev", password: $p}')")
call() { curl -fsS -H "Authorization: Bearer $token" -H 'Content-Type: application/json' "$@"; }
w="$api/w/goat"

# An install from an earlier release: a second bootstrap token, with a copy
# on the data volume. data-init deletes the copy, windmill-sync revokes it.
legacy=$(call "$api/users/tokens/create" -d '{"label": "goatlib-bootstrap", "expiration": null}' | tr -d '"')
compose run --rm --no-deps -T --entrypoint sh windmill-worker-tools \
  -c "mkdir -p /app/data/windmill && echo $legacy > /app/data/windmill/.token" >/dev/null
compose run --rm data-init >/dev/null
# The tool scripts and the instance settings, without its storage
# dependencies. Before the tools worker starts, so that it starts with them.
compose run --rm --no-deps windmill-sync >/dev/null
# Caddy (unpublished) makes its own CA, the one GOAT_CA_BUNDLE names.
compose up -d --no-deps caddy >/dev/null
for _ in $(seq 1 60); do
  compose exec -T caddy test -s /data/caddy/pki/authorities/local/root.crt && break
  sleep 1
done
compose up -d windmill-worker-tools >/dev/null
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $legacy" "$api/users/whoami")
[ "$code" = 401 ] || fail "the earlier bootstrap token still works (HTTP $code)"
compose run --rm --no-deps -T --entrypoint sh windmill-worker-tools -c '! test -e /app/data/windmill/.token' >/dev/null \
  || fail "the earlier token's copy is still on the data volume"

deployed() {
  # deployed PATH: waits for the script's dependency job
  local script
  for _ in $(seq 1 150); do
    script=$(call "$w/scripts/get/p/$1")
    jq -e '.lock_error_logs // "" | length > 0' <<<"$script" >/dev/null && fail "$1 dependency job: $(jq -r .lock_error_logs <<<"$script")"
    jq -e '.lock != null' <<<"$script" >/dev/null && return
    sleep 2
  done
  fail "$1 never got its lock"
}

# Deploy the probe on the tools tag.
path=f/goat/sandbox_probe
call "$w/scripts/create" -d "$(jq -n --rawfile c "$here/tests/sandbox/probe.py" --arg p "$path" \
  '{path: $p, content: $c, language: "python3", tag: "tools", summary: "Sandbox probe", description: ""}')" >/dev/null
deployed "$path"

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
jq -e '.tmp | startswith("/tmp/goat-probe-")' <<<"$a" >/dev/null || fail "the first probe left no marker: $a"
config=$(compose config --format json)
ca_bundle=$(jq -r '.services["windmill-worker-tools"].environment.GOAT_CA_BUNDLE // ""' <<<"$config")
hostname=$(jq -r '.services.caddy.environment.GOAT_HOSTNAME' <<<"$config")
b=$(run "$path" "$(jq -n --arg d "$(jq -r .tmp <<<"$a")" --arg u "https://$hostname/" '{peer_dir: $d, ca_url: $u}')")
echo "probe: $b"

# An earlier job's files are gone with its sandbox.
jq -e '.can_read_peer == false' <<<"$b" >/dev/null || fail "a job reads the files an earlier job left in $(jq -r .tmp <<<"$a")"
# The worker's process, and so its environment, is out of sight.
jq -e '.can_read_worker_proc == false' <<<"$b" >/dev/null || fail "a job reads the worker's environment (pid 1: $(jq -r .pid1_cmdline <<<"$b"))"
jq -e '.pid1_cmdline | test("windmill") | not' <<<"$b" >/dev/null || fail "a job shares the worker's processes (pid 1: $(jq -r .pid1_cmdline <<<"$b"))"
# Only whitelisted variables and Windmill's own reach a job.
whitelist=$(jq -c '.services["windmill-worker-tools"].environment.WHITELIST_ENVS | split(",")' <<<"$config")
extra=$(jq -r --argjson wl "$whitelist" \
  '.env_names - $wl | map(select(test("^(WM_.*|PATH|HOME|TZ|LANG|LC_.*|BASE_URL|BASE_INTERNAL_URL|PYTHONPATH|LD_LIBRARY_PATH)$") | not)) | join(" ")' <<<"$b")
[ -z "$extra" ] || fail "variables outside the whitelist reach a job: $extra"
# The root holds the image's runtime, the job's own /tmp, the data directory
# (NSJAIL_RW_BINDS) and the folder of the CA bundle, nothing else: no /root,
# /home or /opt of the worker, and of /app only its data.
[ -n "$ca_bundle" ] || fail "the check expects GOAT_CA_BUNDLE to be set (TLS internal)"
ca_top=$(cut -d/ -f2 <<<"$ca_bundle")
outside=$(jq -r --arg ca "$ca_top" '.can_list_root_outside - ["app", "bin", "dev", "etc", "lib", "lib64", "proc", "python", "tmp", "usr", "venv", $ca] | join(" ")' <<<"$b")
[ -z "$outside" ] || fail "a job sees more of the worker than its runtime: $outside"
# The CA bundle alone, not Caddy's keys next to it, and a fetch from a service
# behind that CA (Caddy itself) passes its certificate check.
jq -e '.can_read_ca_bundle' <<<"$b" >/dev/null || fail "a job cannot read GOAT_CA_BUNDLE ($ca_bundle)"
jq -e --arg f "$(basename "$ca_bundle")" '.ca_dir_entries == [$f]' <<<"$b" >/dev/null || fail "a job sees more next to the CA bundle: $(jq -c .ca_dir_entries <<<"$b")"
jq -e '.ca_fetch == "ok"' <<<"$b" >/dev/null || fail "a fetch behind the CA fails in a job: $(jq -r .ca_fetch <<<"$b")"
jq -e '.app_entries == ["data"]' <<<"$b" >/dev/null || fail "a job sees more of /app than its data: $(jq -c .app_entries <<<"$b")"
# The Windmill API token stays off the data volume the jobs share.
jq -e '.can_read_windmill_token == false' <<<"$b" >/dev/null || fail "a job reads the Windmill token"
# The jail's /tmp is on disk (windmill-sync sets nsjail_tmp_backing), not RAM.
jq -e '.tmp_fstype != "tmpfs" and .tmp_fstype != ""' <<<"$b" >/dev/null || fail "a job's /tmp is $(jq -r .tmp_fstype <<<"$b")"
# Windmill's limits of 4 GiB, 1000 s and 1000 MB are lifted (nsjail-goat.sh).
jq -e '.rlimits | [.as, .cpu, .fsize] | flatten | all(. == -1)' <<<"$b" >/dev/null || fail "a job runs under limits: $(jq -c .rlimits <<<"$b")"

# Real tools in the sandbox, writing to the data directory: an empty point
# layer, one point added outside the sandbox, then a buffer around it.
# The default user (AUTH=False) and its home folder
read -r user_id folder_id < <(compose exec -T postgres psql -U goat -d goat -tA -F ' ' \
  -c "SELECT user_id, id FROM customer.folder WHERE name = 'home' LIMIT 1")
[ -n "${folder_id:-}" ] || fail "no home folder of the default user"
deployed f/goat/tools/layer_create
deployed f/goat/tools/buffer
created=$(run f/goat/tools/layer_create "$(jq -n --arg u "$user_id" --arg f "$folder_id" \
  '{user_id: $u, folder_id: $f, name: "sandbox points", geometry_type: "point", fields: []}')")
layer_id=$(jq -r '.layer_id // empty' <<<"$created")
[ -n "$layer_id" ] || fail "layer_create returned no layer_id: $created"
compose run --rm --no-deps -T --entrypoint python windmill-worker-tools - "$layer_id" >/dev/null <<'PY'
import sys

from goatlib.tools.buffer import BufferToolRunner

runner = BufferToolRunner()
runner.init_from_env()
table = runner.resolve_layer_table_path(sys.argv[1])
runner.duckdb_con.execute(f"INSERT INTO {table} (geometry) VALUES (ST_Point(11.575, 48.137))")
PY
buffered=$(run f/goat/tools/buffer "$(jq -n --arg u "$user_id" --arg f "$folder_id" --arg l "$layer_id" \
  '{user_id: $u, folder_id: $f, input_layer_id: $l, distances: [500], result_layer_name: "sandbox buffer"}')")
echo "buffer: $buffered"
jq -e '.feature_count == 1 and (.layer_id // "" | length > 0)' <<<"$buffered" >/dev/null || fail "buffer did not write its layer"

echo "sandbox-check: PASS"
