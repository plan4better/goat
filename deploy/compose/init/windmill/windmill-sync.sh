#!/bin/sh
# Registers GOAT's analysis tools and scheduled tasks in Windmill. Safe to
# re-run: both sync commands update existing scripts and schedules in place.
set -eu

TOKEN_FILE="${WINDMILL_TOKEN_FILE:-/app/data/windmill/.token}"
if [ ! -s "$TOKEN_FILE" ]; then
  echo "windmill-sync: token file $TOKEN_FILE missing or empty" >&2
  exit 1
fi
TOKEN=$(cat "$TOKEN_FILE")
export TOKEN

python -m goatlib.tools.sync_windmill --url "$WINDMILL_URL" --workspace "$WINDMILL_WORKSPACE" --token "$TOKEN"
python -m goatlib.tasks.sync_windmill --url "$WINDMILL_URL" --workspace "$WINDMILL_WORKSPACE" --token "$TOKEN"
# The catalog mirror sync needs the GOAT data catalog bucket; without one it
# would fail on every run, so its schedule follows the configuration.
if [ -n "${CATALOG_S3_BUCKET:-}" ]; then enabled=true; else enabled=false; fi
python - "$enabled" <<'PY'
import json, os, sys, urllib.request

req = urllib.request.Request(
    f"{os.environ['WINDMILL_URL']}/api/w/{os.environ['WINDMILL_WORKSPACE']}"
    "/schedules/setenabled/f/goat/schedules/sync_catalog",
    data=json.dumps({"enabled": sys.argv[1] == "true"}).encode(),
    method="POST",
    headers={"Authorization": f"Bearer {os.environ['TOKEN']}", "Content-Type": "application/json"},
)
urllib.request.urlopen(req, timeout=30).read()
print(f"windmill-sync: sync_catalog schedule enabled={sys.argv[1]}")
PY
# The tools worker's jobs run in nsjail, whose /tmp is a RAM disk of 800 MB
# unless this instance setting puts it on the worker's disk (in the job's
# directory). Workers pick the setting up while running.
python - <<'PY'
import json, os, urllib.request

req = urllib.request.Request(
    f"{os.environ['WINDMILL_URL']}/api/settings/global/nsjail_tmp_backing",
    data=json.dumps({"value": "disk"}).encode(),
    method="POST",
    headers={"Authorization": f"Bearer {os.environ['TOKEN']}", "Content-Type": "application/json"},
)
urllib.request.urlopen(req, timeout=30).read()
print("windmill-sync: nsjail_tmp_backing=disk")
PY
# Only the token in TOKEN_FILE is in use. Any other token windmill-bootstrap
# minted is revoked, among them the one earlier releases kept on the data
# volume, which the tools worker's jobs can read (data-init deletes that copy).
python - <<'PY'
import json, os, urllib.request

def call(method, path):
    req = urllib.request.Request(
        f"{os.environ['WINDMILL_URL']}/api/users/tokens/{path}",
        method=method,
        headers={"Authorization": f"Bearer {os.environ['TOKEN']}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode()

current = os.environ["TOKEN"][:10]  # Windmill keys tokens by their first 10 characters
tokens = json.loads(call("GET", "list?exclude_ephemeral=true&per_page=1000"))
stale = [t["token_prefix"] for t in tokens
         if t.get("label") == os.environ.get("WINDMILL_TOKEN_LABEL", "goatlib-bootstrap")
         and t["token_prefix"] != current]
for prefix in stale:
    call("DELETE", f"delete/{prefix}")
print(f"windmill-sync: revoked {len(stale)} earlier bootstrap token(s)")
PY
echo "windmill-sync: done"
