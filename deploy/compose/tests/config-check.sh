#!/usr/bin/env bash
# Renders compose.yaml for each deployment variant and checks invariants, then
# validates the Caddyfile in every TLS mode. Needs docker (no containers run
# except `caddy validate`).
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
fail() { echo "FAIL [$variant]: $*" >&2; exit 1; }

render() {
  # render DIR -> compose config as JSON for the profiles in its .env
  (cd "$1" && docker compose --env-file .env -f compose.yaml config --format json)
}

make_variant() {
  local dir
  dir=$(mktemp -d)
  cp -r "$here/compose.yaml" "$here/.env.example" "$here/setup.sh" "$here/init" "$dir/"
  mkdir -p "$dir/certs"
  (cd "$dir" && SETUP_SKIP_DOCKER_CHECK=1 ./setup.sh --non-interactive --admin-email admin@example.org "$@" >/dev/null)
  echo "$dir"
}

check_common() {
  local json="$1"
  # Only Caddy publishes ports beyond loopback.
  local exposed
  exposed=$(jq -r '.services | to_entries[] | select(.value.ports) | .key as $k | .value.ports[] | select((.host_ip // "") != "127.0.0.1") | $k' <<<"$json" | sort -u | tr '\n' ' ')
  [ "$exposed" = "caddy " ] || fail "services publishing ports: $exposed"
  # Every Windmill worker running goatlib jobs has a whitelist.
  for w in windmill-worker-tools windmill-worker-workflows windmill-worker-print windmill-worker-maintenance; do
    jq -e --arg w "$w" '.services[$w].environment.WHITELIST_ENVS | length > 100' <<<"$json" >/dev/null || fail "$w lacks WHITELIST_ENVS"
  done
  # Windmill passes every whitelisted name to jobs, as "" when unset, so each
  # one must be defined on the worker.
  for w in windmill-worker-tools windmill-worker-workflows windmill-worker-print windmill-worker-maintenance; do
    missing=$(jq -r --arg w "$w" '.services[$w].environment as $e | $e.WHITELIST_ENVS | split(",") | map(select(. as $n | $e | has($n) | not)) | join(" ")' <<<"$json")
    [ -z "$missing" ] || fail "$w whitelists unset names: $missing"
  done
  # No service is pointed at Plan4Better's dev infrastructure.
  if jq -r '.. | strings' <<<"$json" | grep -q "dev.plan4better.de"; then fail "dev.plan4better.de referenced"; fi
  # Every service logs with rotation.
  jq -e '[.services[] | .logging.options["max-size"]] | all' <<<"$json" >/dev/null || fail "service without log rotation"
  # Public URL never ends with a slash.
  jq -e '.services.web.environment.NEXTAUTH_URL | endswith("/") | not' <<<"$json" >/dev/null || fail "trailing slash in public url"
  # The assistant: its route prefix, the web app's URL for it, the shutdown
  # budget (uvicorn drains streams for 20 s, see apps/assistant/Dockerfile),
  # GOAT's database role and the web client for refreshing logins.
  jq -e '.services.assistant.environment.ROOT_PATH == "/assistant"' <<<"$json" >/dev/null || fail "assistant root path"
  jq -e '.services.assistant.stop_grace_period == "30s"' <<<"$json" >/dev/null || fail "assistant stop_grace_period"
  jq -e '.services.web.environment.NEXT_PUBLIC_ASSISTANT_URL == (.services.web.environment.NEXT_PUBLIC_APP_URL + "/assistant")' <<<"$json" >/dev/null || fail "web assistant url"
  # GOAT's own database role, the one core migrates with: it owns the database,
  # so customer.can (plain SQL, run with the caller's privileges) can read
  # every table it needs (apps/assistant/sql/grants.sql lists them).
  jq -e '.services as $s | $s.assistant.environment | .POSTGRES_USER == $s.core.environment.POSTGRES_USER and .POSTGRES_USER == $s["core-migrate"].environment.POSTGRES_USER and .POSTGRES_DB == $s.core.environment.POSTGRES_DB' <<<"$json" >/dev/null || fail "assistant must use GOAT's database role"
  jq -e '.services.assistant.environment.REDIS_URL == "redis://redis:6379/0"' <<<"$json" >/dev/null || fail "assistant redis"
  # The project archive jobs reach core on the compose network, as processes tells them.
  jq -e '.services.processes.environment.CORE_URL == "http://core:8000"' <<<"$json" >/dev/null || fail "processes has no CORE_URL for the jobs"
  jq -e '.services.assistant.environment | .ASSISTANT_CORE_URL == "http://core:8000" and .ASSISTANT_GEOAPI_URL == "http://geoapi:8000" and .ASSISTANT_CATALOG_URL == "http://catalog:8400" and .GOAT_PROCESSES_URL == "http://processes:8000"' <<<"$json" >/dev/null || fail "assistant service urls"
  jq -e '.services as $s | $s.assistant.environment.KEYCLOAK_CLIENT_ID == $s.web.environment.KEYCLOAK_CLIENT_ID and $s.assistant.environment.KEYCLOAK_CLIENT_SECRET == $s.web.environment.KEYCLOAK_CLIENT_SECRET' <<<"$json" >/dev/null || fail "assistant must refresh logins with the web client"
  jq -e '.services.assistant.environment.ASSISTANT_TOKEN_EXCHANGE_ENABLED == "false"' <<<"$json" >/dev/null || fail "token exchange needs Keycloak 26.2"
  jq -e '.services.assistant.environment.ASSISTANT_SECRETS_KEY | test("^[A-Za-z0-9_-]{43}=$")' <<<"$json" >/dev/null || fail "assistant secrets key"
  jq -e '.services.assistant.environment.ASSISTANT_DEFAULT_PROVIDER == "none"' <<<"$json" >/dev/null || fail "GOAT AI must be off by default"
  # GOAT AI's hosting place reaches the assistant, empty until it is set.
  jq -e '.services.assistant.environment.ASSISTANT_DEFAULT_HOSTED_IN == ""' <<<"$json" >/dev/null || fail "GOAT AI hosting place"
  jq -e '.services.assistant.environment.ASSISTANT_DEFAULT_REASONING_EFFORT == ""' <<<"$json" >/dev/null || fail "GOAT AI reasoning effort left to the model"
  jq -e '.services.assistant.environment.ASSISTANT_ALLOWED_PROVIDERS | split(",") | length == 7' <<<"$json" >/dev/null || fail "allowed providers"
  # The lookup script's sandbox is off until nsjail is set up.
  jq -e '.services.assistant.environment | .ASSISTANT_SANDBOX_NSJAIL == "" and .ASSISTANT_SANDBOX_LIBRARY_PATH == "" and .ASSISTANT_SANDBOX_PYTHON == "/usr/bin/python3"' <<<"$json" >/dev/null || fail "lookup script sandbox off by default"
  # The MCP endpoint moved to the assistant; nothing configures the catalog's.
  jq -e '[.services.catalog.environment | keys[] | select(test("MCP"))] | length == 0' <<<"$json" >/dev/null || fail "catalog still has MCP settings"
  jq -e '.services.caddy.environment.GOAT_HOSTNAME as $h | (.services.assistant.environment.ASSISTANT_MCP_ALLOWED_HOSTS | fromjson) == [$h, ($h + ":*")]' <<<"$json" >/dev/null || fail "mcp allowed hosts"
  jq -e '.services.assistant.environment.ASSISTANT_MCP_AUDIT_RETENTION_DAYS == "30"' <<<"$json" >/dev/null || fail "mcp audit retention"
  # Same origin as the web app: CORS defaults to NEXT_PUBLIC_APP_URL, so the
  # bundle sets no origins of its own.
  jq -e '.services as $s | $s.assistant.environment | .NEXT_PUBLIC_APP_URL == $s.web.environment.NEXT_PUBLIC_APP_URL and (has("ASSISTANT_CORS_ORIGINS") or has("CORS_ORIGINS") | not)' <<<"$json" >/dev/null || fail "assistant cors origin"
  # Bearer and MCP tokens must never land in traces.
  jq -e '.services.assistant.environment.OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST // "" | ascii_downcase | contains("authorization") | not' <<<"$json" >/dev/null || fail "assistant traces capture the Authorization header"
  # No cloud credentials unless assistant.env names them.
  jq -e '.services.assistant.environment | (has("AWS_BEARER_TOKEN_BEDROCK") or has("GOOGLE_APPLICATION_CREDENTIALS")) | not' <<<"$json" >/dev/null || fail "cloud credentials without assistant.env"
  # The company CA reaches the assistant as it reaches core: the same
  # GOAT_CA_BUNDLE and the same folders it may point into.
  jq -e '.services as $s | $s.assistant.environment | has("GOAT_CA_BUNDLE") and .GOAT_CA_BUNDLE == $s.core.environment.GOAT_CA_BUNDLE' <<<"$json" >/dev/null || fail "assistant GOAT_CA_BUNDLE differs from core"
  jq -e '.services as $s | [$s.assistant.volumes[] | select(.target == "/certs" or .target == "/caddy-data") | [.source, .target, .read_only]] as $a | [$s.core.volumes[] | select(.target == "/certs" or .target == "/caddy-data") | [.source, .target, .read_only]] as $c | ($a | length) == 2 and $a == $c' <<<"$json" >/dev/null || fail "assistant mounts the CA folders unlike core"
  # processes serves the public transport network's coverage mask from next
  # to the timetable the workers route on, read from the same volume.
  jq -e '.services as $s | $s.processes.environment.PT_NETWORK_BASE_PATH == $s["windmill-worker-tools"].environment.PT_NETWORK_BASE_PATH and ($s.processes.volumes | any(.source == "goat-data" and .target == "/app/data"))' <<<"$json" >/dev/null || fail "processes reads another public transport network than the workers"
  # geoapi and processes (raster files over HTTPS, S3) get the same CA and
  # folders, and start through init/ca/ca-bundle.sh, which builds the file
  # GDAL and boto3 trust; the command is each image's own CMD.
  for svc in geoapi processes; do
    jq -e --arg s "$svc" '.services as $all | $all[$s].environment | has("GOAT_CA_BUNDLE") and .GOAT_CA_BUNDLE == $all.core.environment.GOAT_CA_BUNDLE' <<<"$json" >/dev/null || fail "$svc GOAT_CA_BUNDLE differs from core"
    jq -e --arg s "$svc" '.services as $all | [$all[$s].volumes[] | select(.target == "/certs" or .target == "/caddy-data") | [.source, .target, .read_only]] as $a | [$all.core.volumes[] | select(.target == "/certs" or .target == "/caddy-data") | [.source, .target, .read_only]] as $c | ($a | length) == 2 and $a == $c' <<<"$json" >/dev/null || fail "$svc mounts the CA folders unlike core"
    jq -e --arg s "$svc" '.services[$s] | .entrypoint == ["sh", "/init/ca-bundle.sh"] and .command == ["fastapi", "run", "apps/\($s)/src/\($s)/main.py"]' <<<"$json" >/dev/null || fail "$svc does not start through the CA wrapper with its image's command"
    jq -e --arg s "$svc" '[.services[$s].volumes[] | select(.target == "/init/ca-bundle.sh" and .read_only == true and (.source | endswith("/init/ca/ca-bundle.sh")))] | length == 1' <<<"$json" >/dev/null || fail "$svc lacks the CA wrapper mount"
    jq -e --arg s "$svc" '.services[$s].environment | (has("GDAL_CURL_CA_BUNDLE") or has("AWS_CA_BUNDLE")) | not' <<<"$json" >/dev/null || fail "$svc sets GDAL_CURL_CA_BUNDLE or AWS_CA_BUNDLE itself (only the wrapper sets them, and never empty)"
  done
  # The tools worker (WFS copies of saved connections; geoapi, their gateway,
  # is checked above) trusts it the same way, with the same folders mounted:
  # without them a GOAT_CA_BUNDLE inside /certs or /caddy-data would be a
  # missing file, which the client logs and leaves out, so the CA would not
  # be trusted.
  for name in windmill-worker-tools; do
    jq -e --arg n "$name" '.services as $s | $s[$n].environment | has("GOAT_CA_BUNDLE") and .GOAT_CA_BUNDLE == $s.core.environment.GOAT_CA_BUNDLE' <<<"$json" >/dev/null || fail "$name GOAT_CA_BUNDLE differs from core"
    jq -e --arg n "$name" '.services as $s | [$s[$n].volumes[] | select(.target == "/certs" or .target == "/caddy-data") | [.source, .target, .read_only]] as $a | [$s.core.volumes[] | select(.target == "/certs" or .target == "/caddy-data") | [.source, .target, .read_only]] as $c | ($a | length) == 2 and $a == $c' <<<"$json" >/dev/null || fail "$name mounts the CA folders unlike core"
  done
  # Saved connections: core encrypts their sign-ins, geoapi decrypts them for
  # the services it shows, and processes decrypts one only to seal it into the
  # grant of the job that uses it. All three get the same Fernet key; no
  # Windmill worker holds it, so no job finds it in its environment.
  jq -e '[.services | (.core, .geoapi, .processes) | .environment.CONNECTION_SECRETS_KEY] | all((. // "") | test("^[A-Za-z0-9_-]{43}=$")) and (unique | length == 1)' <<<"$json" >/dev/null || fail "connection secrets key missing, not a Fernet key or not the same in core, geoapi and processes"
  jq -e '[.services | to_entries[] | select(.value.environment | has("CONNECTION_SECRETS_KEY")) | .key] | sort == ["core","geoapi","processes"]' <<<"$json" >/dev/null || fail "CONNECTION_SECRETS_KEY held by other services than core, geoapi and processes"
  # The private hosts: core and geoapi check addresses against them, and the
  # tools jobs that copy a service (layer_import, layer_update) fetch from them.
  jq -e '[.services | to_entries[] | select(.value.environment | has("CONNECTION_PRIVATE_HOSTS")) | .key] | sort == ["core","geoapi","windmill-worker-tools"]' <<<"$json" >/dev/null || fail "CONNECTION_PRIVATE_HOSTS held by other services than core, geoapi and the tools worker"
  # Scheduled refreshes of copies: processes alone dispatches them, and the
  # deployment's time zone (schedules set without a browser time zone) reaches
  # core, processes and the tools worker, whose refresh job computes the next
  # slot itself, so its jobs get it too.
  jq -e '[.services | to_entries[] | select(.value.environment | has("CONNECTION_REFRESH_DISPATCH")) | .key] == ["processes"]' <<<"$json" >/dev/null || fail "CONNECTION_REFRESH_DISPATCH held by other services than processes"
  jq -e '[.services | to_entries[] | select(.value.environment | has("TZ")) | .key] | sort == ["core","processes","windmill-worker-tools"]' <<<"$json" >/dev/null || fail "TZ held by other services than core, processes and the tools worker"
  jq -e '.services["windmill-worker-tools"].environment.WHITELIST_ENVS | split(",") | index("TZ")' <<<"$json" >/dev/null || fail "windmill-worker-tools does not whitelist TZ"
  # A tools job gets its database login (and the connection's sign-in) from
  # processes through its grant: neither the tools worker nor its jobs hold the
  # database password, a URI with it, the connection key or the web client's
  # secret.
  for name in CONNECTION_SECRETS_KEY POSTGRES_PASSWORD POSTGRES_DATABASE_URI KEYCLOAK_CLIENT_SECRET; do
    jq -e --arg n "$name" '.services["windmill-worker-tools"].environment | (has($n) or (.WHITELIST_ENVS | split(",") | index($n))) | not' <<<"$json" >/dev/null || fail "windmill-worker-tools holds or whitelists $name"
  done
  # Storage keys stay on the tools worker until processes issues storage keys
  # per job (Task 7b): its jobs read uploads and the catalog bucket with them
  # today. 7b turns this into an absence check.
  for name in S3_ACCESS_KEY_ID S3_SECRET_ACCESS_KEY CATALOG_S3_ACCESS_KEY_ID CATALOG_S3_SECRET_ACCESS_KEY; do
    jq -e --arg n "$name" '.services["windmill-worker-tools"].environment | has($n) and (.WHITELIST_ENVS | split(",") | index($n))' <<<"$json" >/dev/null || fail "windmill-worker-tools lacks $name (environment and whitelist) while jobs get no storage keys of their own"
  done
  # The jobs redeem their grants at processes on the compose network; the
  # workflow runner starts its steps there too.
  for w in windmill-worker-tools windmill-worker-workflows; do
    jq -e --arg w "$w" '.services[$w].environment | .PROCESSES_INTERNAL_URL == "http://processes:8000" and (.WHITELIST_ENVS | split(",") | index("PROCESSES_INTERNAL_URL"))' <<<"$json" >/dev/null || fail "$w lacks PROCESSES_INTERNAL_URL (environment and whitelist)"
  done
  # The maintenance worker runs the scheduled tasks, which keep the static
  # login (they work across organizations).
  jq -e '.services["windmill-worker-maintenance"].environment | (.POSTGRES_PASSWORD // "" | length > 0) and .WORKER_TAGS == "maintenance" and .WORKER_GROUP == "maintenance"' <<<"$json" >/dev/null || fail "windmill-worker-maintenance lacks its tag or the database password"
  # processes creates each tools job's login as goat_job_admin.
  jq -e '.services.processes.environment | .JOB_ROLE_ADMIN_USER == "goat_job_admin" and (.JOB_ROLE_ADMIN_PASSWORD | length >= 32) and .JOB_ROLE_ADMIN_PASSWORD == $all.services.postgres.environment.JOB_ROLE_ADMIN_PASSWORD' --argjson all "$json" <<<"$json" >/dev/null || fail "processes and postgres do not share JOB_ROLE_ADMIN_PASSWORD, or the admin is not goat_job_admin"
  jq -e '.services.processes.environment | .JOB_STORAGE_ISSUER == "garage" and .JOB_STORAGE_ADMIN_URL == "http://garage:3903" and has("JOB_STORAGE_ADMIN_TOKEN")' <<<"$json" >/dev/null || fail "processes lacks the job storage settings"
  # The whitelists: maintenance and print take the workflows worker's list as
  # it is; the tools worker's is that list without the secrets above and the
  # names only print and maintenance jobs read, plus the private hosts and the
  # time zone.
  jq -e '.services as $s | ["windmill-worker-maintenance", "windmill-worker-print"] | all(. as $w | ($s[$w].environment.WHITELIST_ENVS | split(",")) == ($s["windmill-worker-workflows"].environment.WHITELIST_ENVS | split(",")))' <<<"$json" >/dev/null || fail "maintenance or print whitelist differs from the workflows worker's"
  jq -e '.services as $s | ($s["windmill-worker-workflows"].environment.WHITELIST_ENVS | split(",") - ["POSTGRES_PASSWORD", "POSTGRES_DATABASE_URI", "KEYCLOAK_CLIENT_SECRET", "KEYCLOAK_SERVER_URL", "REALM_NAME", "KEYCLOAK_CLIENT_ID", "ATLAS_BATCH_SIZE", "PRINT_BASE_URL", "GOAT_BASE_DATA_URL"]) + ["CONNECTION_PRIVATE_HOSTS", "TZ"] == ($s["windmill-worker-tools"].environment.WHITELIST_ENVS | split(","))' <<<"$json" >/dev/null || fail "tools worker whitelist is not the workflows worker's without the secrets and the print and maintenance names, plus CONNECTION_PRIVATE_HOSTS and TZ"
  # CI's e2e and workflow-chains jobs read the first folded WHITELIST_ENVS list
  # of compose.yaml with sed: it must be the workflows worker's.
  first=$(sed -n '/WHITELIST_ENVS: >-/{n;s/^ *//;p;q}' "$here/compose.yaml")
  jq -e --arg f "$first" '.services["windmill-worker-workflows"].environment.WHITELIST_ENVS == $f' <<<"$json" >/dev/null || fail "the first WHITELIST_ENVS list in compose.yaml is not the workflows worker's (CI reads it)"
  # core-migrate runs the migration that links existing layers to connections.
  # It tells GOAT's own files from external services by the addresses core
  # serves them from, so it gets core's values of them.
  jq -e '.services as $s | ["S3_PUBLIC_ENDPOINT_URL", "ASSETS_URL", "STATIC_ASSETS_URL"] | all(. as $k | $s["core-migrate"].environment | has($k) and .[$k] == $s.core.environment[$k])' <<<"$json" >/dev/null || fail "core-migrate lacks core's storage addresses"
  # DuckDB spills to disk only at its own budget, so geoapi's and processes'
  # budgets stay under 3/4 of their memory limits: geoapi's pool shares one
  # connection budgeted POOL_SIZE x MEMORY_LIMIT, plus its read and write
  # connections; processes keeps three connections. Unset values are the
  # services' code defaults.
  jq -e '
    def bytes: tostring | capture("^(?<n>[0-9.]+) *(?<u>[A-Za-z]*)$")
      | (.n | tonumber) * ({"": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "KiB": 1024, "MiB": 1048576, "GiB": 1073741824}[.u]);
    .services as $s
    | ($s.geoapi.environment) as $g
    | ($s.processes.environment) as $p
    | (($g.GEOAPI_DUCKDB_MEMORY_LIMIT // "1GB" | bytes) * (($g.GEOAPI_DUCKLAKE_POOL_SIZE // "4" | tonumber) + 2)
        < ($s.geoapi.deploy.resources.limits.memory | bytes) * 0.75)
    and (($p.PROCESSES_DUCKDB_MEMORY_LIMIT // "1.2GB" | bytes) * 3
        < ($s.processes.deploy.resources.limits.memory | bytes) * 0.75)
  ' <<<"$json" >/dev/null || fail "geoapi or processes DuckDB budgets exceed 3/4 of their memory limits"
  # The assistant reads attached PDFs and images in up to two child processes
  # of 768 MB each (assistant/documents/sandbox.py: MEMORY_MB, CONCURRENCY),
  # next to the service itself: its limit has to hold all three.
  jq -e '.services.assistant.deploy.resources.limits.memory | tonumber >= 2 * 1024 * 1024 * 1024' <<<"$json" >/dev/null || fail "assistant memory limit below 2 GB: no room for two readers of attached files"
  # Windmill holds a bounded pool per container: unset, the server's grows to
  # 50; workers below 3 stop at start on Windmill 1.607.
  jq -e '.services["windmill-server"].environment.DATABASE_CONNECTIONS | tonumber | . >= 1 and . <= 20' <<<"$json" >/dev/null || fail "windmill-server without a bounded DATABASE_CONNECTIONS"
  for w in windmill-worker-default windmill-worker-tools windmill-worker-workflows windmill-worker-print windmill-worker-maintenance; do
    jq -e --arg w "$w" '.services[$w].environment.DATABASE_CONNECTIONS | tonumber | . >= 3' <<<"$json" >/dev/null || fail "$w DATABASE_CONNECTIONS below 3 or unset"
  done
  # The tools worker runs each job in an nsjail sandbox (tests/sandbox-check.sh
  # runs it); the other workers do not.
  jq -e '.services["windmill-worker-tools"].environment.DISABLE_NSJAIL == "false"' <<<"$json" >/dev/null || fail "windmill-worker-tools runs jobs outside the sandbox"
  for w in windmill-worker-default windmill-worker-workflows windmill-worker-print windmill-worker-maintenance; do
    jq -e --arg w "$w" '.services[$w].environment.DISABLE_NSJAIL == "true"' <<<"$json" >/dev/null || fail "$w DISABLE_NSJAIL not true"
  done
  # Its jobs get the data directory read-write, and only that.
  jq -e '[.services | to_entries[] | select(.value.environment.NSJAIL_RW_BINDS) | [.key, .value.environment.NSJAIL_RW_BINDS]] == [["windmill-worker-tools", "/app/data"]]' <<<"$json" >/dev/null || fail "NSJAIL_RW_BINDS is not /app/data on the tools worker alone"
  # The Windmill token is on its own volume, mounted only where it is written
  # and read, so no job of the tools worker finds it on the data volume.
  jq -e '[.services | to_entries[] | select(any(.value.volumes[]?; .source == "windmill-token")) | .key] | sort == ["processes", "windmill-bootstrap", "windmill-sync"]' <<<"$json" >/dev/null || fail "windmill-token mounted by other services than windmill-bootstrap, windmill-sync and processes"
  jq -e '.services | [.["windmill-bootstrap"], .["windmill-sync"], .processes] | all(.environment.WINDMILL_TOKEN_FILE == "/app/data/windmill/.token" and any(.volumes[]; .source == "windmill-token" and .target == "/app/data/windmill"))' <<<"$json" >/dev/null || fail "WINDMILL_TOKEN_FILE not on the windmill-token volume"
}

variant=auto
d=$(make_variant --public-url https://goat.example.org --tls auto --acme-email ops@plan4better.de)
# Rendered without the host's TZ (compose prefers a shell variable over
# .env), so the default TZ checked below is the bundle's own on any host. An
# unset in the subshell, since render is a function and env -u cannot run it.
j=$(unset TZ; render "$d"); check_common "$j"
jq -e '.services.web.environment.NEXT_PUBLIC_GEOAPI_URL == "https://goat.example.org/geoapi"' <<<"$j" >/dev/null || fail "geoapi url"
jq -e '.services.web.environment.NEXT_PUBLIC_KEYCLOAK_ISSUER == "https://goat.example.org/keycloak/realms/goat"' <<<"$j" >/dev/null || fail "issuer"
jq -e '.services.core.environment.KEYCLOAK_SERVER_URL == "http://keycloak:8080/keycloak"' <<<"$j" >/dev/null || fail "core keycloak url"
jq -e '.services.caddy.environment.GOAT_TLS_EMAIL_LINE == "tls ops@plan4better.de"' <<<"$j" >/dev/null || fail "acme email line"
jq -e '.services | has("garage") and has("keycloak")' <<<"$j" >/dev/null || fail "bundled profiles missing"
# Email off by default; Keycloak gets an empty server and no login.
jq -e '.services.core.environment.SMTP_HOST == "" and .services.keycloak.environment.GOAT_SMTP_HOST == ""' <<<"$j" >/dev/null || fail "smtp host not empty by default"
jq -e '.services.keycloak.environment.GOAT_SMTP_AUTH == ""' <<<"$j" >/dev/null || fail "keycloak smtp auth on without a user"
# Anyone may create an organization unless the setting says otherwise.
jq -e '.services.core.environment.ALLOW_ORGANIZATION_CREATION == "true"' <<<"$j" >/dev/null || fail "organization creation not open by default"

# Odoo connection and support tickets off by default: all four settings empty, default post action.
jq -e '.services.core.environment | .ODOO_URL == "" and .ODOO_DB == "" and .ODOO_SUPPORT_API_KEY == "" and .ODOO_SUPPORT_TEAM_ID == ""' <<<"$j" >/dev/null || fail "odoo settings not empty by default"
jq -e '.services.core.environment.ODOO_SUPPORT_POST_ACTION == "GOAT: post message as ticket participant"' <<<"$j" >/dev/null || fail "support post action default"
# The secret goes to core only, never to Windmill workers.
jq -e '[.services[] | select(.environment | has("ODOO_SUPPORT_API_KEY"))] | length == 1' <<<"$j" >/dev/null || fail "support api key outside core"
# Token client allow-list off by default: empty for every service that verifies tokens.
jq -e '[.services | (.core, .geoapi, .processes, .catalog) | .environment.AUTH_ALLOWED_CLIENTS] | all(. == "")' <<<"$j" >/dev/null || fail "allowed clients not empty by default"
# Raster files are read only from public hosts by default: the private-host list is empty for both readers.
jq -e '[.services | (.geoapi, .processes) | .environment.RASTER_PRIVATE_HOSTS] | all(. == "")' <<<"$j" >/dev/null || fail "raster private hosts not empty by default"
# Saved connections reach only public hosts by default: their private-host list is empty for core, geoapi and the tools worker.
jq -e '[.services | (.core, .geoapi, .["windmill-worker-tools"]) | .environment.CONNECTION_PRIVATE_HOSTS] | all(. == "")' <<<"$j" >/dev/null || fail "connection private hosts not empty by default"
# processes dispatches scheduled refreshes, and schedules without a browser
# time zone run in UTC (an empty TZ is unset).
jq -e '.services.processes.environment.CONNECTION_REFRESH_DISPATCH == "true"' <<<"$j" >/dev/null || fail "refresh dispatch not on by default"
jq -e '[.services | (.core, .processes, .["windmill-worker-tools"]) | .environment.TZ] | all(. == "")' <<<"$j" >/dev/null || fail "TZ not empty by default"
# core asks geoapi for a COG layer's bounds on geoapi's in-network port.
jq -e '.services.core.environment.GOAT_GEOAPI_URL == "http://geoapi:8000"' <<<"$j" >/dev/null || fail "core lacks the geoapi URL"

# 3D sources: one value per source reaches the web (browser) and core (scene checks), the public defaults while unset.
jq -e '.services.web.environment.NEXT_PUBLIC_TERRAIN_TILES_URL == "https://tiles.mapterhorn.com/{z}/{x}/{y}.webp" and .services.core.environment.TERRAIN_TILES_URL == .services.web.environment.NEXT_PUBLIC_TERRAIN_TILES_URL' <<<"$j" >/dev/null || fail "terrain tiles url default or twins differ"
jq -e '.services.web.environment.NEXT_PUBLIC_BUILDINGS_TILES_URL == "https://tiles.openfreemap.org/planet" and .services.core.environment.BUILDINGS_TILES_URL == .services.web.environment.NEXT_PUBLIC_BUILDINGS_TILES_URL' <<<"$j" >/dev/null || fail "buildings tiles url default or twins differ"

variant=no-3d-sources
# An empty value turns a source off and stays empty (no default fills it in), for both twins.
d3=$(make_variant --public-url https://goat.example.org --tls off)
sed -i '/^TERRAIN_TILES_URL=/d; /^BUILDINGS_TILES_URL=/d' "$d3/.env"
printf 'TERRAIN_TILES_URL=\nBUILDINGS_TILES_URL=\n' >> "$d3/.env"
j3=$(render "$d3"); check_common "$j3"
jq -e '.services.web.environment.NEXT_PUBLIC_TERRAIN_TILES_URL == "" and .services.core.environment.TERRAIN_TILES_URL == ""' <<<"$j3" >/dev/null || fail "empty terrain tiles url not kept empty"
jq -e '.services.web.environment.NEXT_PUBLIC_BUILDINGS_TILES_URL == "" and .services.core.environment.BUILDINGS_TILES_URL == ""' <<<"$j3" >/dev/null || fail "empty buildings tiles url not kept empty"

variant=support
d2=$(make_variant --public-url https://goat.example.org --tls auto --acme-email ops@plan4better.de)
cat >> "$d2/.env" <<'VARS'
ODOO_URL=https://odoo.example.org
ODOO_DB=odoo-db
ODOO_SUPPORT_API_KEY=bridge-key
ODOO_SUPPORT_TEAM_ID=7
VARS
j2=$(render "$d2"); check_common "$j2"
jq -e '.services.core.environment | .ODOO_URL == "https://odoo.example.org" and .ODOO_DB == "odoo-db" and .ODOO_SUPPORT_API_KEY == "bridge-key" and .ODOO_SUPPORT_TEAM_ID == "7"' <<<"$j2" >/dev/null || fail "odoo settings not passed to core"
# processes reads the open-data mirror from the catalog bucket.
jq -e '.services.processes.environment | has("CATALOG_S3_BUCKET")' <<<"$j" >/dev/null || fail "catalog bucket not passed to processes"
# geoapi reads catalog items' tiles and rasters from it for the catalog page's previews.
jq -e '.services.geoapi.environment | has("CATALOG_S3_BUCKET") and has("CATALOG_S3_SECRET_ACCESS_KEY")' <<<"$j" >/dev/null || fail "catalog bucket not passed to geoapi"
# The edge proxy must not cap request bodies (support uploads take up to 55 MiB).
! grep -q "^[[:space:]]*request_body" "$here/init/caddy/Caddyfile" || fail "Caddyfile caps the request body"

variant=smtp
cat >> "$d/.env" <<'VARS'
SMTP_HOST=mail.example.org
SMTP_USER=mailer@example.org
SMTP_PASSWORD=secret
VARS
j=$(render "$d"); check_common "$j"
# core and Keycloak send through the same server as the same sender.
jq -e '.services.core.environment.SMTP_HOST == "mail.example.org" and .services.keycloak.environment.GOAT_SMTP_HOST == .services.core.environment.SMTP_HOST' <<<"$j" >/dev/null || fail "core and keycloak smtp host differ"
jq -e '.services.keycloak.environment.GOAT_SMTP_PORT == .services.core.environment.SMTP_PORT' <<<"$j" >/dev/null || fail "core and keycloak smtp port differ"
jq -e '.services.keycloak.environment | .GOAT_SMTP_AUTH == "true" and .GOAT_SMTP_FROM == "mailer@example.org"' <<<"$j" >/dev/null || fail "keycloak smtp login or sender"

variant=support-email
# NEXT_PUBLIC_SUPPORT_EMAIL reaches the web container, and is empty (the app uses its default) while unset.
d=$(make_variant --public-url https://goat.example.org --tls off)
j=$(render "$d")
jq -e '.services.web.environment.NEXT_PUBLIC_SUPPORT_EMAIL == ""' <<<"$j" >/dev/null || fail "support email not empty by default"
echo "NEXT_PUBLIC_SUPPORT_EMAIL=help@example.org" >> "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '.services.web.environment.NEXT_PUBLIC_SUPPORT_EMAIL == "help@example.org"' <<<"$j" >/dev/null || fail "support email not passed to web"

variant=organization-creation
d=$(make_variant --public-url https://goat.example.org --tls off)
echo "ALLOW_ORGANIZATION_CREATION=false" >> "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '.services.core.environment.ALLOW_ORGANIZATION_CREATION == "false"' <<<"$j" >/dev/null || fail "organization creation setting not passed to core"

variant=goat-ai-hosted-in
d=$(make_variant --public-url https://goat.example.org --tls off)
sed -i 's/^ASSISTANT_DEFAULT_HOSTED_IN=.*/ASSISTANT_DEFAULT_HOSTED_IN=EU/' "$d/.env"
j=$(render "$d")
jq -e '.services.assistant.environment.ASSISTANT_DEFAULT_HOSTED_IN == "EU"' <<<"$j" >/dev/null || fail "GOAT AI hosting place not passed to the assistant"

variant=off-ip-port
d=$(make_variant --public-url http://10.0.0.5:8080 --tls off)
j=$(render "$d"); check_common "$j"
jq -e '.services.caddy.ports | map(.published) | index("8080") != null' <<<"$j" >/dev/null || fail "port 8080 not published"
jq -e '.services.keycloak.environment.GOAT_SSL_REQUIRED == "none"' <<<"$j" >/dev/null || fail "ssl required"

variant=lb
d=$(make_variant --public-url https://goat.example.org --tls off --http-port 8081)
j=$(render "$d"); check_common "$j"
jq -e '.services.caddy.networks.goat.aliases == ["goat-edge.internal"]' <<<"$j" >/dev/null || fail "alias must not be the public host"
jq -e '[.services.caddy.ports[] | select(.target == 443)] | all(.host_ip == "127.0.0.1")' <<<"$j" >/dev/null || fail "443 published beyond loopback with TLS off"

variant=external
d=$(make_variant --public-url https://goat.example.org --tls auto)
sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=/' "$d/.env"
cat >> "$d/.env" <<'VARS'
S3_ENDPOINT_URL=https://s3.example.org
S3_REGION=eu-central-1
KEYCLOAK_PUBLIC_URL=https://login.example.org
KEYCLOAK_INTERNAL_URL=https://login.example.org
VARS
j=$(render "$d"); check_common "$j"
jq -e '.services | (has("garage") or has("keycloak") or has("garage-init")) | not' <<<"$j" >/dev/null || fail "bundled services still active"
jq -e '.services.core.environment.S3_ENDPOINT_URL == "https://s3.example.org"' <<<"$j" >/dev/null || fail "external s3"
jq -e '.services.web.environment.NEXT_PUBLIC_KEYCLOAK_ISSUER == "https://login.example.org/realms/goat"' <<<"$j" >/dev/null || fail "external issuer"
# A realm shared with other applications: the allow-list reaches every service that verifies tokens.
echo "AUTH_ALLOWED_CLIENTS=goat,goat-scripts" >> "$d/.env"
echo "RASTER_PRIVATE_HOSTS=garage,files.internal" >> "$d/.env"
echo "GOAT_GEOAPI_URL=http://geoapi.internal:8100" >> "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '[.services | (.core, .geoapi, .processes, .catalog) | .environment.AUTH_ALLOWED_CLIENTS] | all(. == "goat,goat-scripts")' <<<"$j" >/dev/null || fail "allowed clients not passed to the APIs"
jq -e '[.services | (.geoapi, .processes) | .environment.RASTER_PRIVATE_HOSTS] | all(. == "garage,files.internal")' <<<"$j" >/dev/null || fail "raster private hosts not passed to geoapi and processes"
jq -e '.services.core.environment.GOAT_GEOAPI_URL == "http://geoapi.internal:8100"' <<<"$j" >/dev/null || fail "geoapi URL not passed to core"

variant=nsjail-limits
# The tools jobs' sandbox limits: empty by default (the wrapper's defaults),
# an operator's value from .env reaches the tools worker.
d=$(make_variant --public-url https://goat.example.org --tls off)
j=$(render "$d"); check_common "$j"
jq -e '.services["windmill-worker-tools"].environment | [.NSJAIL_RLIMIT_AS, .NSJAIL_RLIMIT_CPU, .NSJAIL_RLIMIT_FSIZE] == ["", "", ""]' <<<"$j" >/dev/null || fail "sandbox limits not empty by default"
printf 'NSJAIL_RLIMIT_AS=65536\nNSJAIL_RLIMIT_CPU=inf\nNSJAIL_RLIMIT_FSIZE=20000\n' >> "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '.services["windmill-worker-tools"].environment | [.NSJAIL_RLIMIT_AS, .NSJAIL_RLIMIT_CPU, .NSJAIL_RLIMIT_FSIZE] == ["65536", "inf", "20000"]' <<<"$j" >/dev/null || fail "sandbox limits not passed to the tools worker"

variant=connection-private-hosts
# A list of its own: GOAT's object store in RASTER_PRIVATE_HOSTS never becomes
# reachable for saved connections, which every user who can create one could use.
d=$(make_variant --public-url https://goat.example.org --tls off)
sed -i '/^CONNECTION_PRIVATE_HOSTS=/d' "$d/.env"
echo "RASTER_PRIVATE_HOSTS=garage" >> "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '.services.geoapi.environment.RASTER_PRIVATE_HOSTS == "garage"' <<<"$j" >/dev/null || fail "raster private hosts not passed to geoapi"
jq -e '[.services[] | .environment.CONNECTION_PRIVATE_HOSTS // "" | split(",")[]] | all(. != "garage")' <<<"$j" >/dev/null || fail "raster private hosts leaked into CONNECTION_PRIVATE_HOSTS"
jq -e '[.services | (.core, .geoapi, .["windmill-worker-tools"]) | .environment.CONNECTION_PRIVATE_HOSTS] | all(. == "")' <<<"$j" >/dev/null || fail "connection private hosts not empty while unset"
echo "CONNECTION_PRIVATE_HOSTS=wms.example.org,maps.example.com" >> "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '[.services | (.core, .geoapi, .["windmill-worker-tools"]) | .environment.CONNECTION_PRIVATE_HOSTS] | all(. == "wms.example.org,maps.example.com")' <<<"$j" >/dev/null || fail "connection private hosts not passed to core, geoapi and the tools worker"
jq -e '[.services | (.geoapi, .processes) | .environment.RASTER_PRIVATE_HOSTS] | all(. == "garage")' <<<"$j" >/dev/null || fail "connection private hosts changed the raster list"

variant=refresh-schedules
# Two installs sharing one database: one switches its dispatch off. The time
# zone set in .env reaches core, processes and the tools worker unchanged.
d=$(make_variant --public-url https://goat.example.org --tls off)
sed -i '/^TZ=/d; /^CONNECTION_REFRESH_DISPATCH=/d' "$d/.env"
printf 'TZ=Europe/Berlin\nCONNECTION_REFRESH_DISPATCH=false\n' >> "$d/.env"
# A TZ in the host shell would win over .env in compose interpolation.
j=$(unset TZ; render "$d"); check_common "$j"
jq -e '.services.processes.environment.CONNECTION_REFRESH_DISPATCH == "false"' <<<"$j" >/dev/null || fail "refresh dispatch switch not passed to processes"
jq -e '[.services | (.core, .processes, .["windmill-worker-tools"]) | .environment.TZ] | all(. == "Europe/Berlin")' <<<"$j" >/dev/null || fail "TZ not passed to core, processes and the tools worker"

variant=migrate-storage-hosts
# core-migrate gets the storage addresses set in .env, not only the defaults.
d=$(make_variant --public-url https://goat.example.org --tls off)
cat >> "$d/.env" <<'VARS'
S3_PUBLIC_ENDPOINT_URL=https://s3.example.org
ASSETS_URL=https://assets.example.org
STATIC_ASSETS_URL=https://cdn.example.org/goat
VARS
j=$(render "$d"); check_common "$j"
jq -e '.services["core-migrate"].environment | .S3_PUBLIC_ENDPOINT_URL == "https://s3.example.org" and .ASSETS_URL == "https://assets.example.org" and .STATIC_ASSETS_URL == "https://cdn.example.org/goat"' <<<"$j" >/dev/null || fail "core-migrate lacks the storage addresses set in .env"

variant=auth-false
d=$(make_variant --public-url http://localhost --tls off)
sed -i 's/^AUTH=.*/AUTH=False/; s/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=garage/' "$d/.env"
j=$(render "$d"); check_common "$j"
jq -e '.services.web.environment.NEXT_PUBLIC_AUTH == "False" and .services.geoapi.environment.AUTH == "False"' <<<"$j" >/dev/null || fail "auth flag"

variant=assistant-env
d=$(make_variant --public-url https://goat.example.org --tls auto)
printf 'AWS_BEARER_TOKEN_BEDROCK=bedrock-key\n' > "$d/assistant.env"
j=$(render "$d")
jq -e '.services.assistant.environment.AWS_BEARER_TOKEN_BEDROCK == "bedrock-key"' <<<"$j" >/dev/null || fail "assistant.env not read"
jq -e '.services.core.environment | has("AWS_BEARER_TOKEN_BEDROCK") | not' <<<"$j" >/dev/null || fail "assistant.env leaked into core"

variant=internal-ca
d=$(make_variant --public-url https://10.0.0.5:8443 --tls internal)
j=$(render "$d"); check_common "$j"
jq -e '.services.assistant.environment.GOAT_CA_BUNDLE == "/caddy-data/caddy/pki/authorities/local/root.crt"' <<<"$j" >/dev/null || fail "assistant must trust Caddy's root"
jq -e '[.services | (.geoapi, .processes) | .environment.GOAT_CA_BUNDLE] | all(. == "/caddy-data/caddy/pki/authorities/local/root.crt")' <<<"$j" >/dev/null || fail "geoapi and processes must trust Caddy's root"
jq -e '.services["windmill-worker-tools"].environment.GOAT_CA_BUNDLE == "/caddy-data/caddy/pki/authorities/local/root.crt"' <<<"$j" >/dev/null || fail "windmill-worker-tools must trust Caddy's root"

# init/ca/ca-bundle.sh: without GOAT_CA_BUNDLE the command starts unchanged;
# with it, GDAL_CURL_CA_BUNDLE and AWS_CA_BUNDLE name one file holding
# certifi's CAs (here a stand-in) and then the company CA.
variant=ca-bundle-script
wrapper="$here/init/ca/ca-bundle.sh"
t=$(mktemp -d)
mkdir "$t/bin"
printf -- '-----BEGIN CERTIFICATE-----\npublic\n-----END CERTIFICATE-----' > "$t/certifi.pem"
printf '#!/bin/sh\necho %s\n' "$t/certifi.pem" > "$t/bin/python"
chmod +x "$t/bin/python"
printf -- '-----BEGIN CERTIFICATE-----\ncompany\n-----END CERTIFICATE-----\n' > "$t/ca.pem"
run_wrapper() { env -u GDAL_CURL_CA_BUNDLE -u AWS_CA_BUNDLE PATH="$t/bin:$PATH" TMPDIR="$t" "$@"; }
out=$(run_wrapper GOAT_CA_BUNDLE= sh "$wrapper" env) || fail "wrapper fails without a CA"
! grep -q '^GDAL_CURL_CA_BUNDLE=\|^AWS_CA_BUNDLE=' <<<"$out" || fail "wrapper sets a CA file without GOAT_CA_BUNDLE"
out=$(run_wrapper GOAT_CA_BUNDLE="$t/ca.pem" sh "$wrapper" env) || fail "wrapper fails with a CA"
bundle=$(sed -n 's/^GDAL_CURL_CA_BUNDLE=//p' <<<"$out")
[ -n "$bundle" ] && grep -qx "AWS_CA_BUNDLE=$bundle" <<<"$out" || fail "GDAL_CURL_CA_BUNDLE and AWS_CA_BUNDLE must name the built file"
[ "$(cat "$bundle")" = "$(cat "$t/certifi.pem"; echo; cat "$t/ca.pem")" ] || fail "built file is not certifi's CAs followed by the company CA"
out=$(run_wrapper GOAT_CA_BUNDLE="$t/ca.pem" GDAL_CURL_CA_BUNDLE=/own.pem sh "$wrapper" env) || fail "wrapper fails with an own GDAL_CURL_CA_BUNDLE"
grep -qx 'GDAL_CURL_CA_BUNDLE=/own.pem' <<<"$out" || fail "an own GDAL_CURL_CA_BUNDLE must win"
if run_wrapper GOAT_CA_BUNDLE="$t/missing.pem" sh "$wrapper" true 2>/dev/null; then fail "wrapper starts with an unreadable GOAT_CA_BUNDLE"; fi
printf 'no certificate\n' > "$t/empty.pem"
if run_wrapper GOAT_CA_BUNDLE="$t/empty.pem" sh "$wrapper" true 2>/dev/null; then fail "wrapper starts without a certificate in GOAT_CA_BUNDLE"; fi
rm -rf "$t"

# The SSE route: flushed at once, and not inside the compressed web block.
variant=caddy-assistant
caddyfile="$here/init/caddy/Caddyfile"
awk '/handle \/assistant\/\* \{/,/^\t\}/' "$caddyfile" | grep -q 'flush_interval -1' || fail "assistant route buffers"
first_assistant=$(grep -n 'handle /assistant/\*' "$caddyfile" | cut -d: -f1)
web_block=$(grep -nP '^\thandle \{' "$caddyfile" | cut -d: -f1)
[ -n "$first_assistant" ] && [ "$first_assistant" -lt "$web_block" ] || fail "assistant route missing or inside the web block"

# The realm keeps refresh tokens valid when they are used, which the
# assistant's refresh and the browser's session both need.
variant=keycloak-realm
jq -e '.revokeRefreshToken == false' "$here/init/keycloak/realm-goat.json" >/dev/null || fail "realm must not revoke refresh tokens"
grep -q 'revokeRefreshToken=false' "$here/init/keycloak/sync.sh" || fail "keycloak-sync must enforce revokeRefreshToken=false"

# Caddyfile in every TLS mode
variant=caddy
for mode in auto custom internal off; do
  case $mode in
    auto) site=goat.example.org ;; custom|internal) site=https://goat.example.org ;; off) site=:80 ;;
  esac
  certs=$(mktemp -d)
  if [ "$mode" = custom ]; then
    openssl req -x509 -newkey rsa:2048 -nodes -keyout "$certs/key.pem" -out "$certs/cert.pem" -days 1 -subj "/CN=goat.example.org" >/dev/null 2>&1
  fi
  docker run --rm -v "$here/init/caddy:/etc/caddy:ro" -v "$certs:/certs:ro" \
    -e GOAT_SITE_ADDRESS="$site" -e GOAT_HOSTNAME=goat.example.org -e GOAT_TLS="$mode" -e GOAT_TLS_EMAIL_LINE="tls ops@plan4better.de" \
    -e GOAT_HTTP_PORT=80 -e GOAT_HTTPS_PORT=443 -e GOAT_TRUSTED_PROXIES=private_ranges \
    -e GOAT_ADMIN_ALLOW_CIDRS="0.0.0.0/0 ::/0" \
    caddy:2.10-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>"$certs/err" \
    || { cat "$certs/err" >&2; fail "caddyfile invalid in mode $mode"; }
done
# auto without an email: the line is empty
docker run --rm -v "$here/init/caddy:/etc/caddy:ro" -e GOAT_SITE_ADDRESS=goat.example.org -e GOAT_HOSTNAME=goat.example.org -e GOAT_TLS=auto \
  -e GOAT_TLS_EMAIL_LINE= -e GOAT_HTTP_PORT=80 -e GOAT_HTTPS_PORT=443 -e GOAT_TRUSTED_PROXIES=private_ranges \
  -e GOAT_ADMIN_ALLOW_CIDRS="0.0.0.0/0 ::/0" caddy:2.10-alpine caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 \
  || fail "caddyfile invalid without acme email"

# The edge answers 403 to processes' internal routes (grant redemption and
# child jobs are for Windmill jobs on the compose network only) and to the
# Keycloak admin pages from outside GOAT_ADMIN_ALLOW_CIDRS. Both are `handle`
# blocks: Caddy runs `handle` before a top-level `respond`, so a `respond`
# beside them never fires for a path one of them handles. The upstreams do
# not exist here: a request that gets past the edge's rule answers 502.
variant=caddy-closed-routes
cname="goat-config-check-caddy-$$"
docker run -d --rm --name "$cname" -v "$here/init/caddy:/etc/caddy:ro" \
  -e GOAT_SITE_ADDRESS=:80 -e GOAT_HOSTNAME=goat.example.org -e GOAT_TLS=off -e GOAT_TLS_EMAIL_LINE= \
  -e GOAT_HTTP_PORT=80 -e GOAT_HTTPS_PORT=443 -e GOAT_TRUSTED_PROXIES=private_ranges \
  -e GOAT_ADMIN_ALLOW_CIDRS="192.0.2.0/24" caddy:2.10-alpine >/dev/null
trap 'docker rm -f "$cname" >/dev/null 2>&1 || true' EXIT
status() {
  # status PATH -> the HTTP status Caddy answers for PATH
  docker exec "$cname" sh -c "wget -S -O /dev/null 'http://127.0.0.1:80$1' 2>&1 | sed -n 's/^ *HTTP\/[0-9.]* \([0-9]*\).*/\1/p' | tail -n1"
}
for _ in $(seq 1 30); do [ -n "$(status /processes/)" ] && break; sleep 1; done
[ "$(status /processes/internal/grants/x/redeem)" = 403 ] || fail "/processes/internal/ is reachable through the edge ($(status /processes/internal/grants/x/redeem))"
[ "$(status /processes/internal/jobs/child)" = 403 ] || fail "/processes/internal/jobs/child is reachable through the edge"
[ "$(status /processes/jobs)" = 502 ] || fail "/processes/ is not proxied ($(status /processes/jobs))"
[ "$(status /keycloak/admin/master/console/)" = 403 ] || fail "Keycloak's admin console answers outside GOAT_ADMIN_ALLOW_CIDRS ($(status /keycloak/admin/master/console/))"
[ "$(status /keycloak/realms/goat)" = 502 ] || fail "/keycloak/ is not proxied ($(status /keycloak/realms/goat))"
docker rm -f "$cname" >/dev/null

echo "config-check: PASS"