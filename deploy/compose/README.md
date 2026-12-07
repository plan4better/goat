# GOAT on a single server

Everything GOAT needs, on one Linux machine, with Docker Compose: the web app and
its APIs, a login server (Keycloak), object storage (Garage), the database
(PostgreSQL with PostGIS), the job engine (Windmill) and a proxy (Caddy) that
handles HTTPS.

This file is the short version. The full guide is in the GOAT documentation:
[Installation](https://goat.plan4better.de/docs/self_hosting/docker_compose/installation) ·
[HTTPS and addresses](https://goat.plan4better.de/docs/self_hosting/docker_compose/https) ·
[External services](https://goat.plan4better.de/docs/self_hosting/docker_compose/external_services) ·
[Operations](https://goat.plan4better.de/docs/self_hosting/docker_compose/operations) ·
[Configuration reference](https://goat.plan4better.de/docs/self_hosting/docker_compose/configuration)

## Requirements

| | Minimum (trial) | Recommended |
|---|---|---|
| CPU / RAM | 4 vCPU / 8 GB | 8 vCPU / 16 GB |
| Disk | 50 GB | 200 GB+ (grows with your data) |
| OS | any Linux with Docker Engine 24+ and Docker Compose 2.24+ | Ubuntu 24.04 LTS |

- Open ports: **443**, plus 80 for the redirect from `http://` (or the one port you
  choose for plain HTTP). Nothing else needs to be reachable.
- For automatic HTTPS: a DNS name pointing at the server.
- Outgoing internet access for the base data download, the basemaps, the raster
  layers' files (geoapi and processes read each COG where its address points) and
  the optional integrations.
- `openssl` for `setup.sh`, `curl` and `jq` for `smoke.sh`.
- The tools worker runs each analysis in its own sandbox (nsjail). Setting one up
  takes the `SYS_ADMIN` capability and no AppArmor or seccomp profile for that
  container, which `compose.yaml` grants it; a Docker host that forbids them
  (rootless Docker, a hardened policy) cannot run it.

The bundle does not install or upgrade Docker: install it from
[Docker's own packages](https://docs.docker.com/engine/install/) (the
distribution's `docker.io` package is often too old). `setup.sh` checks the
versions and stops if one is missing or too old.

## Install

```bash
tar xzf goat-compose-<version>.tar.gz && cd goat-compose
./setup.sh             # asks for the address, TLS mode and admin email; writes .env
docker compose up -d   # first start takes a few minutes
./smoke.sh             # checks the whole installation
```

`setup.sh` prints the first administrator's login. Open the public URL and sign in.

## Address and HTTPS

Set with `./setup.sh --public-url <url> --tls <mode>` (or interactively).

| Mode | Use when | What happens |
|---|---|---|
| `auto` | the server has a public DNS name | Caddy gets and renews a Let's Encrypt certificate |
| `custom` | you have your own certificate | put `cert.pem` (full chain) and `key.pem` into `./certs` |
| `internal` | intranet test installs | Caddy issues its own certificate; browsers warn until its root CA is trusted (`docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .`) |
| `off` | local installs over plain HTTP, e.g. `http://10.0.0.5` | no TLS |
| `off` behind your load balancer | TLS ends at your LB | `./setup.sh --public-url https://goat.example.org --tls off --http-port 8080`; point the LB at port 8080 and list its addresses in `GOAT_TRUSTED_PROXIES` |

The public URL must be a bare origin (no path). All services live under it:
`/` web app, `/api` core, `/geoapi`, `/processes`, `/catalog`, `/assistant`, `/keycloak`.

**Company CA.** If your servers use a certificate from a private CA, put the CA
certificate into `./certs` and set `GOAT_CA_BUNDLE=/certs/<file>.pem` in `.env`.
This also covers an SMTP relay whose certificate comes from that CA: GOAT and
Keycloak verify the relay's certificate against the public CAs and this file.
The assistant trusts `GOAT_CA_BUNDLE` like the other services, and so do geoapi
(the map servers of saved connections shown through GOAT) and the Windmill tools
worker (their WFS copies). geoapi and processes trust it for raster files and S3
too: they start through `init/ca/ca-bundle.sh`, which writes the public CAs plus
this file into one file and points `GDAL_CURL_CA_BUNDLE` and `AWS_CA_BUNDLE` at
it.

More in the docs: [HTTPS and addresses](https://goat.plan4better.de/docs/self_hosting/docker_compose/https)

## Using your own S3 or Keycloak

- **S3:** remove `garage` from `COMPOSE_PROFILES` and set `S3_*` and `ASSETS_*` in
  `.env` (see the comments there). Your bucket's CORS rules must allow `PUT` with a
  `Content-Type` header from the GOAT URL; the assets bucket must be publicly
  readable at `ASSETS_URL`.
- **Keycloak:** remove `keycloak` from `COMPOSE_PROFILES`, set `KEYCLOAK_PUBLIC_URL`,
  `KEYCLOAK_INTERNAL_URL`, `REALM_NAME`, `KEYCLOAK_CLIENT_ID` and
  `KEYCLOAK_CLIENT_SECRET`. The client must be confidential, with redirect URI
  `<GOAT URL>/*`, and its service account needs the realm-management roles
  `view-users` and `manage-users`.
- **A realm shared with other applications:** every client of the realm can get
  a token that GOAT's APIs would accept. Set `AUTH_ALLOWED_CLIENTS` to the
  clients GOAT should accept tokens from, comma-separated. It must include
  `KEYCLOAK_CLIENT_ID`; core refuses to start otherwise. A token issued to any
  other client then gets a `401`. The list checks the client, not the user: a
  group restriction on GOAT's client must cover every flow the client allows
  (or turn its direct access grants off).
- **No login at all** (local demos only): `AUTH=False`. Everybody acts as one
  built-in administrator.
- **Raster files on your own network:** geoapi and processes refuse a raster
  layer whose address resolves to a private, loopback or link-local address, so a
  layer cannot make GOAT read from inside your network. List the hosts that may
  anyway (an object store holding COGs) in `RASTER_PRIVATE_HOSTS`, comma-separated.
  core asks the bundle's geoapi for a COG's bounds when a raster layer is added
  or its file address changes (`GOAT_GEOAPI_URL`, `http://geoapi:8000`; change it
  only if geoapi runs elsewhere).
  Saved connections have a list of their own, `CONNECTION_PRIVATE_HOSTS` (see
  **Saved connections** below): never put GOAT's own object store there, since
  every user who can create a connection could then reach it.

More in the docs: [External services](https://goat.plan4better.de/docs/self_hosting/docker_compose/external_services)

## Optional integrations

In `.env`: `NEXT_PUBLIC_MAPTILER_KEY` (satellite basemap), `NEXT_PUBLIC_MAPBOX_TOKEN`
(place search, and the AI assistant's address search where no Pelias is set up), `SMTP_*` (email, below), `CATALOG_S3_*` (GOAT data catalog with its previews for signed-in users, and the OpenStreetMap and Overture mirror for Add layer › Connect service),
`GEOCODING_URL` / `GEOCODING_AUTHORIZATION` (Pelias, for the geocoding step of workflows and the AI assistant's address search), `ODOO_*` (Odoo connection and support tickets, below),
`NEXT_PUBLIC_SUPPORT_EMAIL` (address of "Report a problem" and the AI assistant's "Feedback" link without tickets, default `support@plan4better.de`),
`OTEL_*` (telemetry export).
Apply changes with `docker compose up -d`.

**AI assistant.** It runs from the start and stays hidden until a model is
configured. Either set the built-in "GOAT AI" connection for every organization
(`ASSISTANT_DEFAULT_PROVIDER`, `ASSISTANT_DEFAULT_MODEL` and, depending on the
provider, `ASSISTANT_DEFAULT_API_KEY`, `ASSISTANT_DEFAULT_BASE_URL` or
`ASSISTANT_DEFAULT_REGION`), or let organization admins add their own
connection under **Settings** → **AI**. `ASSISTANT_DEFAULT_HOSTED_IN` names
where GOAT AI's model is hosted (a region such as `EU`); its answers and the
AI settings page show it. `ASSISTANT_DEFAULT_REASONING_EFFORT` (`none` to `high`) sets how much its model reasons before each step; a lower effort answers sooner. `setup.sh` creates
`ASSISTANT_SECRETS_KEY`, which encrypts the credentials organizations store:
keep it with your backups. Credentials for Amazon Bedrock or Google Vertex AI
go into `./assistant.env` (see `.env.example`). External agents reach the MCP
endpoint at `<GOAT_PUBLIC_URL>/assistant/mcp`.

PDFs and images attached to a conversation are read in a locked-down child
process in the assistant's container, never in the service itself. Nothing is
to configure. Its full protection needs Linux 6.7 or later on the server
(Landlock with network rules) and Docker's default seccomp profile; on an
older kernel the files are still read in a separate process with memory and
time limits, and a warning in the assistant's log names what is missing, once,
when the first file is attached. The assistant's memory limit of 2 GB leaves
room for two such readers.

The assistant's lookup script (short read-only Python scripts that chain
look-ups, run without network) is off: it needs the nsjail binary in the
assistant's container and a container allowed to create user namespaces.
`ASSISTANT_SANDBOX_NSJAIL` (path of the binary), `ASSISTANT_SANDBOX_LIBRARY_PATH`
and `ASSISTANT_SANDBOX_PYTHON` turn it on (see `.env.example`).

More in the docs: [External services → AI assistant](https://goat.plan4better.de/docs/self_hosting/docker_compose/external_services#assistant)

**Saved connections.** Connections to WMS, WMTS, XYZ and WFS services may carry
a sign-in. `setup.sh` creates `CONNECTION_SECRETS_KEY`, which encrypts
their user names, passwords and API keys; core, geoapi and processes get it,
the only services that read sign-ins. No Windmill worker holds it: a job that
copies a service gets that one sign-in from processes (see "Jobs and their
credentials" below). Keep it with your backups: without it, saved sign-ins cannot be read.
To rotate it, put a new key (`openssl rand -base64 32 | tr '+/' '-_'`) in front
of the old one, comma separated, run `docker compose up -d`, then
`docker compose exec core python -m core.scripts.rotate_connection_secrets`;
once that succeeds, remove the old key and run `docker compose up -d` again.
`CONNECTION_PRIVATE_HOSTS` lists the hosts in your own network that connections
may reach (a WMS on your intranet), comma separated; a sign-in may then also use
plain http to them. `core-migrate` gets the S3 and assets addresses as well: the
upgrade that links existing layers to connections needs them to tell GOAT's own
files from external ones.
WFS copies kept updated are refreshed by processes on their schedule: once a
minute it starts the copies that are due, once across its replicas.
`CONNECTION_REFRESH_DISPATCH=false` switches that off; do so only when two
installs share one database, in all of them but one (the install switched off
still clears expired job grants and logins). `TZ` is the time zone of
schedules set without a browser time zone, an IANA name such as
`Europe/Berlin`, for core, processes and the tools worker; empty means UTC.
`TZ` is also the whole local time of these services, so their log timestamps,
for example, follow it.

**Jobs and their credentials.** Analyses run as Windmill jobs on the tools
worker, which holds neither the database password nor the connection key.
processes starts each job with a grant: the job's own database login (created
by `goat_job_admin` and dropped after the job's limit) and, when the job copies
a saved connection, its sign-in, sealed and redeemed once by the job at
processes' internal routes. Caddy answers 403 to `/processes/internal/`, so
only the jobs on the compose network reach them. `setup.sh` sets
`JOB_ROLE_ADMIN_PASSWORD` and creates `goat_job_admin` (on a new install the
database does it on its first start); if Postgres was not running then, run
`./setup.sh` again once it is and restart processes. The scheduled tasks
(sync, cleanup, rollups) run on their own worker, `windmill-worker-maintenance`,
with GOAT's own login: they work across organizations. `JOB_STORAGE_ADMIN_TOKEN`
(Garage's admin token, set by `setup.sh`) is for storage keys per job, which
processes does not issue yet.

**3D sources.** `TERRAIN_TILES_URL` (Terrarium elevation tiles, default Mapterhorn's public
server) and `BUILDINGS_TILES_URL` (an OpenMapTiles TileJSON for 3D buildings on basemaps without
their own, default OpenFreeMap) go to both the web app and core. Viewers' browsers load them while a
map is in 3D, so those hosts see the viewers' IP addresses (Mapterhorn runs on Cloudflare, which
keeps logs up to 30 days). Point a URL at your own copy, or set it empty to turn the feature off.

**Email.** GOAT sends invitations and Keycloak sends password resets through one
SMTP server. Email is off while `SMTP_HOST` is empty.

| Setting | Meaning |
|---|---|
| `SMTP_HOST`, `SMTP_PORT` | the mail server, e.g. `smtp.example.org` and `587` |
| `SMTP_SECURITY` | `starttls` (usually port 587), `ssl` (usually 465) or `none` (e.g. an internal relay on 25) |
| `SMTP_USER`, `SMTP_PASSWORD` | login; leave both empty for a relay that accepts mail without one |
| `SMTP_FROM` | sender address (defaults to `SMTP_USER`; required for a relay) |
| `EMAILS_FROM_NAME` | sender name, default `GOAT` |

Run `./setup.sh` after changing `SMTP_SECURITY`: it sets `SMTP_STARTTLS` and
`SMTP_SSL`, which Keycloak needs. Keycloak gets the same settings: on every
`docker compose up -d` the `keycloak-sync` step copies them, the public URL and
the client secret from `.env` into the realm. GOAT's emails show the name `GOAT` and no
links by default; `EMAIL_BRAND_NAME`, `EMAIL_LOGO_URL`, `EMAIL_CONTACT_URL`,
`EMAIL_PRIVACY_URL`, `EMAIL_COMPANY_NAME` and `EMAIL_COMPANY_URL` add your own
name, logo, footer links and a footer line naming who runs your GOAT.

**Support tickets.** Optional and off by default. GOAT can hand problem reports to an
Odoo Helpdesk; without it the app shows "Report a problem" as an email address plus the
documentation. Set all four of `ODOO_URL`, `ODOO_DB` (Plan4Better's Odoo, shared by
GOAT's Odoo integrations), `ODOO_SUPPORT_API_KEY` and `ODOO_SUPPORT_TEAM_ID` to turn it on; with any of them
empty the `/api/v2/support` routes answer 404, except `/api/v2/support/summary`, which tells the app that support is off. The API key is a secret that Plan4Better
issues for its own Odoo, so leave all four empty on your own installation unless you have
received one. `ODOO_SUPPORT_POST_ACTION` names the Odoo server action used to post a
message as the ticket participant (default `GOAT: post message as ticket participant`).
Ticket messages can carry up to 55 MiB of attachments in one request: the bundled Caddy
sets no request body limit, so keep it that way for `/api/v2/support` if you put another
proxy in front. The same goes for the assistant's `/conversations/{id}/documents`, where a
file attached to a conversation arrives in one request of up to 50 MiB.
A layer the AI assistant creates is uploaded like a user's file, through the storage URL
core signs, so the assistant container must reach `S3_PUBLIC_ENDPOINT_URL` (by default
`GOAT_PUBLIC_URL`) as browsers do: on an install served only on `localhost`, it cannot.

More in the docs: [External services → Optional integrations](https://goat.plan4better.de/docs/self_hosting/docker_compose/external_services#integrations)

## Routing base data

Catchment areas, heatmaps and the public-transport tools need the street
network and public-transport data. They are not downloaded automatically: the
full set is tens of GB, so choose the region you work in.

```bash
./base-data.sh --dry-run --bbox 11.3,48.0,11.8,48.3   # what would be fetched, and how much
./base-data.sh --bbox 11.3,48.0,11.8,48.3             # download (min_lon,min_lat,max_lon,max_lat)
./base-data.sh --bbox 11.3,48.0,11.8,48.3 --weekly on # same, and repeat it every week
```

The public-transport data also holds the network as tables, which the
"Public transport network" source in Add layer cuts to an area; until they are
installed, that source asks for a base data update.

The data comes from `GOAT_BASE_DATA_URL` (Plan4Better's public base-data
server by default; point it at an internal mirror if needed).

More in the docs: [Operations → Routing base data](https://goat.plan4better.de/docs/self_hosting/docker_compose/operations#base-data)

## Administration

- **Users** are added by inviting them in GOAT. For an email without a login
  account, GOAT creates one and Keycloak emails a link to set the password (with
  SMTP configured; without it, set the password in the admin console). Accounts
  live in Keycloak at
  `<GOAT URL>/keycloak/admin` (user `admin`, password `KEYCLOAK_ADMIN_PASSWORD` in
  `.env`). Restrict that page with `GOAT_ADMIN_ALLOW_CIDRS`.
- **Organizations** are set up by whoever signs in without one. With
  `ALLOW_ORGANIZATION_CREATION=false` only accounts with the Keycloak realm role
  `superuser` may, and everyone else waits for an invitation.
- **Job engine (Windmill)** is reachable only from the server itself:
  `ssh -L 8110:127.0.0.1:8110 <server>` and open http://localhost:8110
  (user `admin@windmill.dev`, password `WINDMILL_ADMIN_PASSWORD`).
- **Parallel analyses:** `GOAT_TOOLS_WORKERS` (each worker may use up to 4 GB).
- **Memory per service:** each service's limit is in `compose.yaml`; geoapi's and
  processes' DuckDB budgets are set next to it to fit under it. Raise a limit and
  its budgets together, in a `compose.override.yaml`.
- **Logs:** `docker compose logs -f <service>`; they rotate automatically.

More in the docs: [Operations](https://goat.plan4better.de/docs/self_hosting/docker_compose/operations)

## Backups

Add `backup` to `COMPOSE_PROFILES` and run `docker compose up -d`. Every night at
`BACKUP_TIME` (UTC) the databases and data volumes are written to
`./backups/<timestamp>`; backups older than `BACKUP_RETENTION_DAYS` are removed.
Copy `./backups` off the server with your usual tooling (e.g. `rclone`, `restic`).

- Backup now: `docker compose run --rm backup --now`
- Restore: `./restore.sh backups/<timestamp>` (replaces all current data)

Keep a copy of `.env` with your backups: the restored databases and storage
expect the passwords and keys it holds.

More in the docs: [Operations → Backups](https://goat.plan4better.de/docs/self_hosting/docker_compose/operations#backups)

## Upgrade

```bash
# in the directory of your installation: unpack the new release over it.
# .env, certs/ and backups/ are not part of the archive and stay as they are.
tar xzf goat-compose-<new-version>.tar.gz --strip-components=1
./setup.sh             # switches GOAT_VERSION to the new release, adds new settings, keeps the rest
docker compose pull
docker compose up -d   # database migrations run automatically
./smoke.sh --quick
```

The release that introduces GOAT Style, the new layer styles, converts every
stored style while the database migrates (tens of thousands of styles take about
a minute) and keeps the old styles for one release. Back up before upgrading:
going back means restoring that backup, and style changes made after the upgrade
are lost. Map thumbnails are drawn again once. A published project whose layers
were restyled after its last publish lists those layers as unpublished changes:
they never were published, and the public map stays as it is until you publish
again.

From that release on, GOAT stores the extent of a raster layer added from a COG
file. Fill it in once for layers added before (idempotent, `--dry-run` lists what
it would store):

```bash
docker compose run --rm --no-deps geoapi python -m geoapi.scripts.backfill_raster_extents
```

That release also tiles point layers with a new recipe. Run the Windmill task
`f/goat/tasks/sync_pmtiles` once, with `force` off, so existing point layers get
the new tiles (see "Windmill" in the docs for how to reach it).

Ask users to reload GOAT tabs that were open during the upgrade: a tab that
still runs the old version sends styles the old way, and core refuses those
saves (422) until the tab is reloaded. API scripts that still send `properties`
when they update a layer, a project layer or a layer group get the same answer,
with a message that names the style routes.

The upgrade also converts saved filters with a negation ("is not", "is none of",
"does not contain the text" and the negated date conditions) into the form the
filter panel writes now: they keep the features without a value, so a map with
such a filter can show more features than before.

The migration commits the new columns first and then converts the styles while
the running release keeps serving. If a long-running transaction holds one of
the tables, the migration stops after a few seconds with a lock timeout error
and changes nothing more: run the upgrade again.

The release that gives analysis jobs their own database logins adds
`JOB_ROLE_ADMIN_PASSWORD` to the `postgres` container, so the first
`docker compose up -d` after it recreates that container: a short restart, the
data stays.

More in the docs: [Operations → Upgrades](https://goat.plan4better.de/docs/self_hosting/docker_compose/operations#upgrade)

## Troubleshooting

- `./smoke.sh` names the failing step and prints the logs of the service involved.
- `docker compose ps -a`: every `*-init`, `*-migrate`, `*-bootstrap` and `*-sync`
  service should show `Exited (0)`; everything else `healthy` or `running`.
- Let's Encrypt fails: check that port 443 reaches the server and the DNS name
  resolves to it; `docker compose logs caddy`.

More in the docs: [Operations → Troubleshooting](https://goat.plan4better.de/docs/self_hosting/docker_compose/operations#troubleshooting)
