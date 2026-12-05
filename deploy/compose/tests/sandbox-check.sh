#!/usr/bin/env bash
# Runs jobs on the bundle's tools worker and checks that each one is sandboxed:
# it cannot read what an earlier job left behind, nor the worker's process or
# the Windmill token, gets only the whitelisted variables (none of the
# database password, the connection key or the web client's secret), and sees
# only the runtime of the image and the data directory. Then runs real tools
# through processes, each with its grant (layer_create, buffer, a workflow of
# two steps, and a layer_import of a WFS behind a sign-in), checks that a
# grant serves only its own job and only once, that Caddy closes processes'
# internal routes and the Keycloak admin pages, lets processes' dispatcher
# refresh the WFS copy on its schedule (and end a refresh whose grant expired
# in the queue without counting it), and runs a scheduled task on the
# maintenance worker.
#
#   bash deploy/compose/tests/sandbox-check.sh [--keep]
#
# Starts the Windmill part of the bundle (Postgres, GOAT's and DuckLake's
# schemas, the server, the default, one tools, the workflows and the
# maintenance worker, the tool scripts), core, processes, Caddy and a protected WFS test double
# (tests/sandbox/wfs_double.py), from a fresh copy made with setup.sh (TLS
# internal: jobs trust Caddy's own root through GOAT_CA_BUNDLE), with
# AUTH=False for its default user, under its own compose project, and removes
# it again unless --keep is given. The Windmill images run
# SANDBOX_TOOLS_IMAGE, core and core-migrate SANDBOX_CORE_IMAGE, processes
# SANDBOX_PROCESSES_IMAGE; each one unset is built from this checkout. Needs
# docker, curl and jq.
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
repo=$(cd "$here/../.." && pwd)
keep=0
[ "${1:-}" = "--keep" ] && keep=1
fail() { echo "FAIL: $*" >&2; exit 1; }

# The images to check: the grants need core's migrations and processes'
# routes from this checkout, not the released ones. Built side by side.
image=${SANDBOX_TOOLS_IMAGE:-}
core_image=${SANDBOX_CORE_IMAGE:-}
processes_image=${SANDBOX_PROCESSES_IMAGE:-}
builds=()
if [ -z "$image" ]; then
  image=goat-sandbox-check/windmill-worker-tools:local
  docker build -q -f "$repo/apps/processes/workers/Dockerfile" --target worker-tools -t "$image" "$repo" >/dev/null &
  builds+=($!)
fi
if [ -z "$core_image" ]; then
  core_image=goat-sandbox-check/core:local
  docker build -q -f "$repo/apps/core/Dockerfile" -t "$core_image" "$repo" >/dev/null &
  builds+=($!)
fi
if [ -z "$processes_image" ]; then
  processes_image=goat-sandbox-check/processes:local
  docker build -q -f "$repo/apps/processes/Dockerfile" -t "$processes_image" "$repo" >/dev/null &
  builds+=($!)
fi
for pid in "${builds[@]}"; do wait "$pid" || fail "an image did not build"; done

dir=$(mktemp -d)
cp -r "$here/compose.yaml" "$here/.env.example" "$here/setup.sh" "$here/init" "$dir/"
mkdir -p "$dir/certs"
(cd "$dir" && SETUP_SKIP_DOCKER_CHECK=1 ./setup.sh --non-interactive --admin-email admin@example.org \
  --public-url https://goat.example.org --tls internal >/dev/null)
# One tools worker, so the two probes run in the same container one after the
# other; the Windmill API on a free port next to any other bundle.
port=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
# The WFS double is a host in the compose network, which connections may
# reach once listed; the Keycloak admin pages are allowed from a range the
# checks never come from.
printf 'GOAT_TOOLS_WORKERS=1\nWINDMILL_LOCAL_PORT=%s\nAUTH=False\nCONNECTION_PRIVATE_HOSTS=wfs-double\nGOAT_ADMIN_ALLOW_CIDRS=192.0.2.0/24\n' "$port" >> "$dir/.env"
wfs_password="pw$(openssl rand -hex 12)"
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
  windmill-worker-maintenance:
    image: $image
  windmill-worker-workflows:
    image: $image
  windmill-bootstrap:
    image: $image
  windmill-sync:
    image: $image
  # The checkout's goatlib, which stores the parquet options at init
  ducklake-init:
    image: $image
  core:
    image: $core_image
  core-migrate:
    image: $core_image
  processes:
    image: $processes_image
  wfs-double:
    image: $image
    entrypoint: ["python", "/double/wfs_double.py"]
    environment:
      WFS_USER: sandbox-reader
      WFS_PASSWORD: $wfs_password
    volumes:
      - $here/tests/sandbox:/double:ro
    networks: [goat]
EOF
compose() { (cd "$dir" && docker compose -p "$project" --env-file .env -f compose.yaml -f sandbox.yaml "$@"); }

cleanup() {
  local status=$?
  if [ "$status" -ne 0 ]; then
    compose logs --tail 60 windmill-worker-tools windmill-worker-maintenance processes >&2 2>&1 || true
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
compose up -d windmill-worker-tools windmill-worker-maintenance windmill-worker-workflows >/dev/null
# core and processes (whose startup creates the goat_job group as
# goat_job_admin and grants it its privileges), and the WFS double
compose up -d --no-deps core processes wfs-double >/dev/null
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

# Deploy the probe on the tools tag, and a copy on the maintenance tag.
path=f/goat/sandbox_probe
maintenance_path=f/goat/sandbox_probe_maintenance
for p in "$path:tools" "$maintenance_path:maintenance"; do
  call "$w/scripts/create" -d "$(jq -n --rawfile c "$here/tests/sandbox/probe.py" --arg p "${p%%:*}" --arg t "${p##*:}" \
    '{path: $p, content: $c, language: "python3", tag: $t, summary: "Sandbox probe", description: ""}')" >/dev/null
  deployed "${p%%:*}"
done

start() {
  # start PATH ARGS_JSON -> the id of the job started at Windmill directly
  call "$w/jobs/run/p/$1" -d "$2" | tr -d '"'
}
finished() {
  # finished JOB_ID -> the completed job; fails on a failed job
  local job
  for _ in $(seq 1 150); do
    job=$(call "$w/jobs_u/completed/get/$1" 2>/dev/null) && break
    sleep 2
  done
  [ -n "${job:-}" ] || fail "job $1 did not finish"
  jq -e '.success' <<<"$job" >/dev/null || fail "job $1 ($(jq -r .script_path <<<"$job")) failed: $(jq -c .result <<<"$job")"
  echo "$job"
}
run() {
  # run PATH ARGS_JSON -> the job's result
  finished "$(start "$1" "$2")" | jq -c .result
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
# A tools job gets its database login and a connection's sign-in from its
# grant, never from the worker.
held=$(jq -r '.env_names - (.env_names - ["POSTGRES_PASSWORD", "POSTGRES_DATABASE_URI", "CONNECTION_SECRETS_KEY", "KEYCLOAK_CLIENT_SECRET"]) | join(" ")' <<<"$b")
[ -z "$held" ] || fail "a tools job holds $held"
jq -e '.env_names | index("PROCESSES_INTERNAL_URL")' <<<"$b" >/dev/null || fail "a tools job lacks PROCESSES_INTERNAL_URL"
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

# --- The bundle's database, as its init left it ------------------------------
psql() { compose exec -T postgres psql -U goat -d goat -tA -F ' ' "$@"; }
# goat_job_admin exists (init/postgres/20-goat-job.sh), and no login may
# connect to Windmill's or Keycloak's database through PUBLIC.
[ "$(psql -c "SELECT rolcanlogin AND rolcreaterole AND NOT rolsuper FROM pg_roles WHERE rolname = 'goat_job_admin'")" = t ] \
  || fail "goat_job_admin is missing or not LOGIN CREATEROLE"
[ "$(psql -c "SELECT bool_or(has_database_privilege('public', datname, 'CONNECT')) FROM pg_database WHERE datname IN ('windmill', 'keycloak')")" = f ] \
  || fail "PUBLIC may still connect to Windmill's or Keycloak's database"
# ducklake-init stored the parquet options, which a job's own login cannot.
options=$(psql -c "SELECT count(*) FROM ducklake.ducklake_metadata WHERE key IN ('parquet_compression', 'parquet_version', 'parquet_row_group_size')")
[ "$options" = 3 ] || fail "ducklake-init stored $options of the 3 parquet options"

# --- The edge -----------------------------------------------------------------
# From inside the network, through Caddy's public address: processes'
# internal routes and the Keycloak admin pages (GOAT_ADMIN_ALLOW_CIDRS is a
# range the caller is not in) answer 403 before any upstream.
edge_status() {
  compose exec -T processes python - "https://$hostname$1" <<'PY'
import ssl
import sys
import urllib.error
import urllib.request

context = ssl.create_default_context()
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE
try:
    print(urllib.request.urlopen(sys.argv[1], timeout=20, context=context).status)
except urllib.error.HTTPError as e:
    print(e.code)
PY
}
for _ in $(seq 1 60); do [ "$(edge_status /processes/healthz 2>/dev/null)" = 200 ] && break; sleep 2; done
[ "$(edge_status /processes/healthz)" = 200 ] || fail "processes is not up behind Caddy"
code=$(edge_status /processes/internal/grants/x/redeem)
[ "$code" = 403 ] || fail "/processes/internal/ answers $code through Caddy"
code=$(edge_status /keycloak/admin/master/console/)
[ "$code" = 403 ] || fail "the Keycloak admin console answers $code outside GOAT_ADMIN_ALLOW_CIDRS"

# --- Tools through processes, each job with its grant ---------------------------
api() {
  # api METHOD URL [JSON] -> the body; fails on an HTTP error
  compose exec -T processes python - "$@" <<'PY' || fail "$1 $2 failed"
import sys
import urllib.error
import urllib.request

method, url = sys.argv[1:3]
body = sys.argv[3].encode() if len(sys.argv) > 3 else None
request = urllib.request.Request(url, data=body, method=method, headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(request, timeout=60) as response:
        sys.stdout.write(response.read().decode())
except urllib.error.HTTPError as e:
    sys.stderr.write(f"HTTP {e.code}: {e.read().decode()[:800]}\n")
    sys.exit(1)
PY
}
core=http://core:8000/api/v2
# processes serves its API under its root path; jobs call its internal routes
# without it.
processes=http://processes:8000/processes
internal=http://processes:8000/internal
execute() {
  # execute TOOL INPUTS_JSON -> the job id processes started
  api POST "$processes/processes/$1/execution" "$(jq -n --argjson i "$2" '{inputs: $i}')" | jq -r '.jobID // .id // empty'
}
succeeded() {
  # succeeded JOB_ID -> the job as processes reports it, once successful
  local job status
  for _ in $(seq 1 150); do
    job=$(api GET "$processes/jobs/$1")
    status=$(jq -r '.status // empty' <<<"$job")
    case "$status" in
      successful) echo "$job"; return ;;
      failed|dismissed) fail "job $1 $status: $(head -c 800 <<<"$job")" ;;
    esac
    sleep 2
  done
  fail "job $1 still $status"
}
granted() {
  # granted JOB_ID: Windmill holds the job's grant arguments and nothing else
  # of its credentials
  local args
  args=$(call "$w/jobs_u/get/$1" | jq -c '.args')
  jq -e '(._grant_id // "" | length > 0) and (._grant_key // "" | length > 0)' <<<"$args" >/dev/null \
    || fail "job $1 was started without a grant: $args"
}
for _ in $(seq 1 60); do api GET "$processes/healthz" >/dev/null 2>&1 && break; sleep 2; done
# processes created the job group as goat_job_admin, which holds ADMIN on it.
[ "$(psql -c "SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles a ON a.oid = m.member WHERE g.rolname = 'goat_job' AND a.rolname = 'goat_job_admin' AND m.admin_option")" -ge 1 ] \
  || fail "goat_job_admin holds no ADMIN on goat_job (processes did not create the group)"

# The default user (AUTH=False) and its home folder
folder_id=$(api GET "$core/folder" | jq -r '(map(select(.name == "home")) + .)[0].id // empty')
[ -n "$folder_id" ] || fail "no home folder of the default user"
# An empty point layer, one point added outside the sandbox (by the
# maintenance worker's image, which has GOAT's login), then a buffer around it.
job=$(execute layer_create "$(jq -n --arg f "$folder_id" '{folder_id: $f, name: "sandbox points", geometry_type: "point", fields: []}')")
[ -n "$job" ] || fail "layer_create was not started"
granted "$job"
layer_id=$(succeeded "$job" | jq -r '.result.layer_id // empty')
[ -n "$layer_id" ] || fail "layer_create returned no layer_id"
compose run --rm --no-deps -T --entrypoint python windmill-worker-maintenance - "$layer_id" >/dev/null <<'PY'
import sys

from goatlib.tools.buffer import BufferToolRunner

runner = BufferToolRunner()
runner.init_from_env()
table = runner.resolve_layer_table_path(sys.argv[1])
runner.duckdb_con.execute(f"INSERT INTO {table} (geometry) VALUES (ST_Point(11.575, 48.137))")
PY
job=$(execute buffer "$(jq -n --arg f "$folder_id" --arg l "$layer_id" \
  '{folder_id: $f, input_layer_id: $l, distances: [500], result_layer_name: "sandbox buffer"}')")
[ -n "$job" ] || fail "buffer was not started"
granted "$job"
buffered=$(succeeded "$job" | jq -c '.result')
echo "buffer: $buffered"
jq -e '(.feature_count // 1) == 1 and (.layer_id // "" | length > 0)' <<<"$buffered" >/dev/null || fail "buffer did not write its layer"

# Two buffers in a row on the points layer, run by the workflow runner, whose
# steps it starts through processes (each step a tools job with its grant).
project_id=$(api POST "$core/project" "$(jq -n --arg f "$folder_id" '{folder_id: $f, name: "sandbox workflow"}')" | jq -r '.id // empty')
[ -n "$project_id" ] || fail "no project for the workflow"
api POST "$core/project/$project_id/layer?layer_ids=$layer_id" >/dev/null
workflow_id=$(cat /proc/sys/kernel/random/uuid)
nodes=$(jq -n --arg l "$layer_id" '[
  {id: "points", type: "dataset", data: {type: "dataset", label: "Points", layerId: $l}},
  {id: "near", type: "tool", data: {type: "tool", processId: "buffer", config: {distances: [100]}}},
  {id: "far", type: "tool", data: {type: "tool", processId: "buffer", config: {distances: [200]}}}]')
edges='[{"id": "e1", "source": "points", "target": "near", "targetHandle": "input_layer_id"},
  {"id": "e2", "source": "near", "target": "far", "targetHandle": "input_layer_id"}]'
run_job=$(api POST "$processes/workflows/$workflow_id/execute" "$(jq -n --arg p "$project_id" --arg f "$folder_id" \
  --argjson n "$nodes" --argjson e "$edges" '{project_id: $p, folder_id: $f, nodes: $n, edges: $e}')" | jq -r '.job_id // empty')
[ -n "$run_job" ] || fail "the workflow was not started"
ran=$(succeeded "$run_job" | jq -c '.result')
jq -e '.status == "success" and (.node_jobs | keys) == ["far", "near"]' <<<"$ran" >/dev/null \
  || fail "the workflow did not run both steps: $(head -c 800 <<<"$ran")"
for step in $(jq -r '.node_jobs[]' <<<"$ran"); do granted "$step"; done

# --- A WFS behind a sign-in, copied by layer_import ----------------------------
space_id=$(api GET "$core/space" | jq -r 'map(select(.kind == "personal"))[0].id // empty')
[ -n "$space_id" ] || fail "no personal space of the default user"
connection_id=$(api POST "$core/connection" "$(jq -n --arg s "$space_id" --arg pw "$wfs_password" '{
  name: "sandbox wfs", kind: "wfs", url: "http://wfs-double:8080/wfs", space_id: $s, delivery: "server",
  auth_kind: "basic", secret: {username: "sandbox-reader", password: $pw},
  config: {version: "2.0.0", title: "Sandbox WFS", layer_count: 1}}')" | jq -r '.id // empty')
[ -n "$connection_id" ] || fail "the connection was not saved"
# The one tools worker runs a probe that waits, so the import stays queued
# while its grant is replayed from another job.
sleeper=$(start "$path" '{"sleep_seconds": 45}')
import_job=$(execute layer_import "$(jq -n --arg c "$connection_id" --arg f "$folder_id" \
  '{connection_id: $c, type_name: "sb:points", folder_id: $f, name: "sandbox wfs copy"}')")
[ -n "$import_job" ] || fail "layer_import was not started"
granted "$import_job"
held=$(call "$w/jobs_u/get/$import_job")
grant_id=$(jq -r '.args._grant_id' <<<"$held")
! grep -qF "$wfs_password" <<<"$held" || fail "Windmill holds the connection's password in the import job"
! api GET "$processes/jobs/$import_job" | grep -qE "_grant_key|$wfs_password" || fail "processes shows the import's grant key or password"
redeem_url="$internal/grants/$grant_id/redeem"
replay=$(run "$maintenance_path" "$(jq -n --arg u "$redeem_url" '{redeem_url: $u}')" | jq -r '.redeem_status')
[ "$replay" = 403 ] || fail "another job's token redeems the import's grant (HTTP $replay)"
finished "$sleeper" >/dev/null
imported=$(succeeded "$import_job" | jq -c '.result')
echo "import: $imported"
# The double's two points, nothing less
jq -e '(.layer_id // "" | length > 0) and .feature_count == 2 and .geometry_type == "POINT"' <<<"$imported" >/dev/null \
  || fail "layer_import did not copy the double's two points: $imported"
replay=$(run "$maintenance_path" "$(jq -n --arg u "$redeem_url" '{redeem_url: $u}')" | jq -r '.redeem_status')
[ "$replay" = 404 ] || fail "the import's grant is still there after the import (HTTP $replay)"
counts=$(compose exec -T processes python -c "import urllib.request; print(urllib.request.urlopen('http://wfs-double:8080/counts', timeout=10).read().decode())")
jq -e '.answered >= 2' <<<"$counts" >/dev/null || fail "the WFS double answered no signed-in request: $counts"

# --- The copy kept updated, refreshed by processes' dispatcher ----------------
# The dispatcher (CONNECTION_REFRESH_DISPATCH, on in the bundle) claims the due
# copies every minute and submits each refresh as the layer's owner, with a
# grant for the copy's connection, to the same tools worker whose jobs hold no
# secret (the probe above). The import stored its read's fingerprint and the
# double answers the same two points, so the copy forgets it: the refresh then
# replaces the copy (ok) instead of ending unchanged.
tick=60
copy_id=$(jq -r .layer_id <<<"$imported")
copy_row="customer.connection_layer WHERE layer_id = '$copy_id'"
[ "$(psql -c "SELECT connection_id FROM $copy_row")" = "$connection_id" ] || fail "the WFS copy is not linked to its connection"
answered=$(compose exec -T processes python -c "import urllib.request; print(urllib.request.urlopen('http://wfs-double:8080/counts', timeout=10).read().decode())" | jq .answered)
since=$(psql -c "SELECT now()")
psql -c "UPDATE customer.connection_layer SET schedule_freq = 'daily', next_refresh_at = now(), source_version = NULL WHERE layer_id = '$copy_id'" >/dev/null
scheduled_run() {
  # scheduled_run SECONDS -> "outcome reason job_id" of the copy's first
  # scheduled run since $since, once it ended; fails after SECONDS
  local row deadline=$((SECONDS + $1))
  while [ "$SECONDS" -lt "$deadline" ]; do
    row=$(psql -c "SELECT outcome, coalesce(reason, '-'), coalesce(job_id, '-') FROM customer.connection_refresh_run WHERE layer_id = '$copy_id' AND trigger = 'schedule' AND started_at >= '$since' ORDER BY started_at LIMIT 1")
    case "$row" in ''|running\ *) sleep 2 ;; *) echo "$row"; return ;; esac
  done
  fail "the copy's scheduled run did not end within $1 s (last: ${row:-no run})"
}
# Within two ticks: the first one after the copy fell due claims it.
ran=$(scheduled_run $((2 * tick)))
read -r outcome reason refresh_job <<<"$ran"
[ "$outcome $reason" = "ok -" ] || fail "the scheduled refresh ended $outcome ($reason), not ok"
[ "$refresh_job" != - ] || fail "the scheduled refresh has no job"
granted "$refresh_job"
done_job=$(finished "$refresh_job")
jq -e '.tag == "tools"' <<<"$done_job" >/dev/null || fail "the scheduled refresh ran on $(jq -r .tag <<<"$done_job")"
jq -e '.args | keys == ["_grant_id", "_grant_key", "layer_id", "run_id", "user_id"]' <<<"$done_job" >/dev/null \
  || fail "the refresh job's arguments are not the copy, its run, its owner and the grant: $(jq -c '.args | keys' <<<"$done_job")"
! grep -qF "$wfs_password" <<<"$done_job" || fail "Windmill holds the connection's password in the refresh job"
[ "$(psql -c "SELECT refresh_status, failure_count, next_refresh_at > now(), source_version IS NOT NULL FROM $copy_row")" = "updated 0 t t" ] \
  || fail "the refreshed copy is not updated with its next slot: $(psql -c "SELECT refresh_status, failure_count, next_refresh_at, source_version FROM $copy_row")"
counts=$(compose exec -T processes python -c "import urllib.request; print(urllib.request.urlopen('http://wfs-double:8080/counts', timeout=10).read().decode())")
jq -e --argjson a "$answered" '.answered > $a' <<<"$counts" >/dev/null || fail "the refresh read nothing signed in from the WFS double: $counts"

# A refresh job that starts after its grant expired: the probe holds the one
# tools worker, so the job waits in the queue while its grant expires (here
# set to now; an hour in production). Its redeem answers 410 and ends the run
# skipped (queue_wait), or the next tick's housekeeping does when the grant
# goes first; either way the copy's failure count stays as it was.
sleeper=$(start "$path" "$(jq -n --argjson s $((2 * tick + 30)) '{sleep_seconds: $s}')")
for _ in $(seq 1 60); do call "$w/jobs_u/get/$sleeper" | jq -e '.running == true' >/dev/null && break; sleep 1; done
since=$(psql -c "SELECT now()")
psql -c "UPDATE customer.connection_layer SET failure_count = 1, next_refresh_at = now() WHERE layer_id = '$copy_id'" >/dev/null
queued_job=
for _ in $(seq 1 $((tick + 30))); do
  queued_job=$(psql -c "SELECT job_id FROM customer.connection_refresh_run WHERE layer_id = '$copy_id' AND outcome = 'running' AND job_id IS NOT NULL AND started_at >= '$since'")
  [ -n "$queued_job" ] && break
  sleep 1
done
[ -n "$queued_job" ] || fail "the dispatcher did not submit the copy's second refresh"
expired=0
for _ in $(seq 1 10); do
  expired=$(psql -c "WITH e AS (UPDATE customer.connection_job_grant SET expires_at = now() WHERE job_id = '$queued_job' RETURNING id) SELECT count(*) FROM e")
  [ "$expired" = 1 ] && break
  sleep 1
done
[ "$expired" = 1 ] || fail "no grant of the queued refresh job $queued_job"
finished "$sleeper" >/dev/null
ran=$(scheduled_run $((2 * tick + 60)))
read -r outcome reason _ <<<"$ran"
[ "$outcome $reason" = "skipped queue_wait" ] || fail "the refresh whose grant expired ended $outcome ($reason), not skipped (queue_wait)"
[ "$(psql -c "SELECT failure_count FROM $copy_row")" = 1 ] || fail "the expired grant changed the copy's failure count to $(psql -c "SELECT failure_count FROM $copy_row")"
[ "$(psql -c "SELECT count(*) FROM customer.connection_job_grant WHERE job_id = '$queued_job'")" = 0 ] || fail "the expired grant of $queued_job is still there"

# --- A scheduled task on the maintenance worker --------------------------------
rollup=$(finished "$(start f/goat/tasks/compute_rollup '{}')")
jq -e '.tag == "maintenance"' <<<"$rollup" >/dev/null || fail "compute_rollup ran on $(jq -r .tag <<<"$rollup")"

echo "sandbox-check: PASS"
