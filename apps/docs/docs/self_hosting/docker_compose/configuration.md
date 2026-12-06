---
sidebar_position: 4
sidebar_label: Configuration reference
description: "Every setting in the bundle's .env file, grouped by release, address and TLS, authentication, storage, database, jobs, integrations, email and backups."
---

# Configuration reference

The whole configuration lives in the file `.env` in the bundle folder. `setup.sh` creates it from `.env.example`, which documents every setting with comments. This page lists the settings in the same groups.

- **Set by setup.sh** means that `setup.sh` fills the value: secrets are generated once when empty, and derived values are rewritten from the public URL and the TLS mode on every run. Do not edit derived values by hand; run `setup.sh` instead.
- A setting shown as *(commented out)* is present in `.env.example` but inactive until you remove the `#`.

Apply changes with `docker compose up -d`.

## Release {#release}

| Setting | Default | Meaning |
|---|---|---|
| `GOAT_VERSION` | the bundle's release | The GOAT version all images use. See [Upgrades](./operations.md#upgrade). |
| `GOAT_REGISTRY` | `ghcr.io/plan4better/goat` | Where the GOAT images are pulled from, e.g. an internal mirror |

## Public address and TLS {#address}

| Setting | Default | Meaning |
|---|---|---|
| `GOAT_PUBLIC_URL` | asked by setup.sh | The URL users type into the browser, without a trailing slash |
| `GOAT_TLS` | `auto` | `auto`, `custom`, `internal` or `off`; see [HTTPS and addresses](./https.md) |
| `GOAT_ACME_EMAIL` | empty | Optional contact for Let's Encrypt expiry notices (`auto` only) |
| `GOAT_TRUSTED_PROXIES` | `private_ranges` | Addresses allowed to set `X-Forwarded-*` headers (your load balancer), as CIDRs separated by spaces |
| `GOAT_ADMIN_ALLOW_CIDRS` | `0.0.0.0/0 ::/0` | Networks allowed to open the Keycloak admin console under `/keycloak/admin` |
| `GOAT_CA_BUNDLE` | empty | Path inside the containers of extra CA certificates (PEM) in `./certs`, e.g. your company CA for your load balancer, Keycloak, SMTP relay, the model server of the AI assistant, a host of raster files or the services of saved connections; set by setup.sh in `internal` mode. See [Company CA](./https.md#company-ca). |
| `GOAT_HTTP_PORT` | `80` | Port for HTTP; set by setup.sh from the URL or `--http-port` |
| `GOAT_HTTPS_PORT` | `443` | Port for HTTPS; set by setup.sh from the URL |
| `GOAT_HOSTNAME`, `GOAT_NETWORK_ALIAS`, `GOAT_SITE_ADDRESS`, `GOAT_HTTPS_PUBLISH`, `GOAT_KEYCLOAK_SSL_REQUIRED` | | Derived; set by setup.sh |

## Profiles {#profiles}

| Setting | Default | Meaning |
|---|---|---|
| `COMPOSE_PROFILES` | `garage,keycloak` | The bundled components to run: `garage` (object storage), `keycloak` (login server), `backup` (nightly backups) |

## Authentication {#authentication}

| Setting | Default | Meaning |
|---|---|---|
| `AUTH` | `True` | `True`: users log in through Keycloak. `False`: no login, everybody acts as one built-in administrator (local and demo installs only). |
| `GOAT_ADMIN_EMAIL` | asked by setup.sh | The first GOAT user, created in the bundled Keycloak on the first start |
| `GOAT_ADMIN_PASSWORD` | set by setup.sh | Password of the first user |
| `REALM_NAME` | `goat` | Keycloak realm GOAT uses |
| `KEYCLOAK_CLIENT_ID` | `goat` | Keycloak client GOAT uses |
| `KEYCLOAK_CLIENT_SECRET` | set by setup.sh | Secret of that client |
| `KEYCLOAK_ADMIN_PASSWORD` | set by setup.sh | Password of the user `admin` in the Keycloak admin console |
| `KEYCLOAK_PROVISION_INVITED_USERS` | `true` | Create the login account in Keycloak when someone is invited whose email has none yet |
| `ALLOW_ORGANIZATION_CREATION` | `true` | `true`: anyone who signs in without an organization can set one up. `false`: only accounts with the Keycloak realm role `superuser` can; everyone else waits for an invitation. See [Who sets up organizations](./operations.md#organizations). |
| `KEYCLOAK_DB_PASSWORD` | set by setup.sh | Database password of the bundled Keycloak |
| `KEYCLOAK_PUBLIC_URL`, `KEYCLOAK_INTERNAL_URL` | *(commented out)* | Your own Keycloak; see [Your own Keycloak](./external_services.md#keycloak) |
| `AUTH_ALLOWED_CLIENTS` | *(commented out)* | Keycloak clients whose tokens GOAT's APIs accept, comma-separated; empty accepts every client of the realm. A list must include `KEYCLOAK_CLIENT_ID`. See [A realm shared with other applications](./external_services.md#keycloak-shared-realm) |

## Object storage (S3) {#storage}

| Setting | Default | Meaning |
|---|---|---|
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | set by setup.sh | Access key for the bundled Garage, or your own S3 key |
| `GARAGE_RPC_SECRET`, `GARAGE_ADMIN_TOKEN` | set by setup.sh | Internal secrets of the bundled Garage |
| `JOB_STORAGE_ADMIN_TOKEN` | set by setup.sh to `GARAGE_ADMIN_TOKEN` | The token processes will create storage keys of each analysis job's own with, through the store's admin API (not issued yet: jobs use `S3_ACCESS_KEY_ID`) |
| `JOB_STORAGE_ISSUER`, `JOB_STORAGE_ADMIN_URL` | *(commented out)*: `garage`, `http://garage:3903` | The store that issues those keys and its admin API |
| `S3_ENDPOINT_URL`, `S3_PUBLIC_ENDPOINT_URL`, `S3_REGION`, `S3_BUCKET_NAME`, `S3_FORCE_PATH_STYLE` | *(commented out)* | Your own S3; see [Your own S3 storage](./external_services.md#s3) |
| `ASSETS_S3_ENDPOINT_URL`, `ASSETS_BUCKET_NAME`, `ASSETS_URL` | *(commented out)* | The publicly readable bucket for avatars and images on your own S3 |
| `ASSETS_SERVED_BY_CORE` | `false` | `true`: images in the uploads bucket, served by GOAT, for S3 without a public bucket |

## Database {#database}

The memory defaults suit a 16 GB machine. As a rule of thumb, set `POSTGRES_SHARED_BUFFERS` to about 1/4 and `POSTGRES_EFFECTIVE_CACHE_SIZE` to about 3/4 of the RAM you give PostgreSQL.

| Setting | Default | Meaning |
|---|---|---|
| `POSTGRES_PASSWORD` | set by setup.sh | Password of the GOAT database |
| `WINDMILL_DB_PASSWORD` | set by setup.sh | Password of the Windmill database |
| `JOB_ROLE_ADMIN_PASSWORD` | set by setup.sh | Password of `goat_job_admin`, the database login processes creates each analysis job's own login with; see [Jobs and their database logins](#job-logins) |
| `POSTGRES_SHARED_BUFFERS` | `1GB` | PostgreSQL `shared_buffers` |
| `POSTGRES_EFFECTIVE_CACHE_SIZE` | `3GB` | PostgreSQL `effective_cache_size` |
| `POSTGRES_MAX_CONNECTIONS` | `200` | PostgreSQL `max_connections` |
| `POSTGRES_POOL_SIZE` | `5` | Connection pool size of the Core API |
| `POSTGRES_MAX_OVERFLOW` | `10` | Extra connections the Core API may open beyond the pool |

GOAT's services name their database sessions after themselves (`goat-core`, `goat-geoapi`, `goat-processes`, `goat-tools`, …), so `pg_stat_activity` shows which one holds a connection. On the Windmill database, sessions without a `goat-` name are Windmill's own. Windmill holds at most 10 connections to its database for the server and 3 for every worker (`DATABASE_CONNECTIONS` in `compose.yaml`).

### Jobs and their database logins {#job-logins}

The analysis worker (`windmill-worker-tools`) holds no database password. processes gives every analysis job a login of its own, `goat_job_<id>`, which only reaches what analyses need and stops working after the job's limit; `goat_job_admin` creates and drops these logins. `setup.sh` creates `goat_job_admin` (on a new install the database does it on its first start). If PostgreSQL was not running then, run `./setup.sh` again once it is, then `docker compose restart processes`. Scheduled tasks run on `windmill-worker-maintenance` with GOAT's own login.

At every start processes grants the job logins their privileges and then checks what they can do. A database created before PostgreSQL 15 lets every login create objects in the `public` schema; there processes stops the grants and logs `goat_job_grants: goat_job can create objects in schema public; revoke CREATE there from PUBLIC`, and analyses fail until you run, as the database owner, `REVOKE CREATE ON SCHEMA public FROM PUBLIC;` in the GOAT database and restart processes. A database created on PostgreSQL 15 or later, such as the bundle's, needs nothing.

## Jobs (Windmill) {#jobs}

| Setting | Default | Meaning |
|---|---|---|
| `WINDMILL_ADMIN_PASSWORD` | set by setup.sh | Password of `admin@windmill.dev` in the Windmill interface |
| `GOAT_TOOLS_WORKERS` | `2` | Number of analysis jobs that run in parallel; each tools worker may use up to 4 GB of RAM |
| `NSJAIL_RLIMIT_AS`, `NSJAIL_RLIMIT_CPU`, `NSJAIL_RLIMIT_FSIZE` | empty | Limits of each analysis job in its sandbox: address space (MiB), CPU time (seconds), largest file it writes (MiB); a number or `inf`. Empty means no limit beyond the worker's memory limit and the job timeout |
| `WINDMILL_LOCAL_PORT` | `8110` | Port of the Windmill interface, bound to `127.0.0.1` only; see [Windmill](./operations.md#windmill) |
| `GOAT_BASE_DATA_URL` | `https://goat-base-data.plan4better.de/` | Source of the routing and public transport base data; see [Routing base data](./operations.md#base-data) |

## Web app secrets {#web}

| Setting | Default | Meaning |
|---|---|---|
| `NEXTAUTH_SECRET` | set by setup.sh | Signing key for the web app's login sessions |

## Optional integrations {#integrations}

| Setting | Default | Meaning |
|---|---|---|
| `NEXT_PUBLIC_MAPTILER_KEY` | empty | MapTiler key for the satellite/hybrid basemap (hidden when empty) |
| `NEXT_PUBLIC_MAPBOX_TOKEN` | empty | Mapbox token for the place search, and for the AI assistant's address search where no Pelias geocoder (`GEOCODING_URL`) is set up |
| `CATALOG_S3_BUCKET`, `CATALOG_S3_ENDPOINT_URL`, `CATALOG_S3_ACCESS_KEY_ID`, `CATALOG_S3_SECRET_ACCESS_KEY`, `CATALOG_S3_REGION` | empty | The GOAT data catalog (read-only bucket with the harmonised datasets, from which the catalog page also shows signed-in users a dataset's own data before they add it). The OpenStreetMap and Overture Maps panes under *Add layer › Fetch / Connect data* read their mirror from the same bucket; see [OpenStreetMap and Overture Maps](./external_services.md#open-data-mirror). |
| `GEOCODING_URL`, `GEOCODING_AUTHORIZATION` | empty | Geocoding service (Pelias) used by analysis tools and by the AI assistant's address search; `GEOCODING_AUTHORIZATION` is the value of its Authorization header |
| `NEXT_PUBLIC_WEBSITE_URL` | empty | A website that publishes GOAT's blog and changelog feeds. It fills the news on the Home page and provides the welcome video and the privacy link in the menu and in the AI assistant's notice; while empty, none of these are shown. |
| `NEXT_PUBLIC_STATUS_FEED_URL` | empty | Status feed shown in the app |
| `NEXT_PUBLIC_SUPPORT_EMAIL` | empty | Email address behind *Report a problem* and the AI assistant's *Feedback* link while [support tickets](./external_services.md#support) are off, and in the message shown when support is temporarily unavailable. Defaults to `support@plan4better.de`; set your own address for a white-label installation. An invalid address is ignored and the default is used. |
| `NEXT_PUBLIC_DOCS_URL` | `https://goat.plan4better.de/docs` | Documentation link in the app |
| `STATIC_ASSETS_URL` | *(commented out)* | A mirror or CDN for the product artwork (icons, default thumbnails, email images). While unset, GOAT serves the artwork itself under `/assets`. |
| `ODOO_URL`, `ODOO_DB` | *(commented out)* | Plan4Better's Odoo, shared by GOAT's Odoo integrations. Only with access issued by Plan4Better. |
| `ODOO_SUPPORT_API_KEY`, `ODOO_SUPPORT_TEAM_ID` | *(commented out)* | Optional support tickets in an Odoo Helpdesk; on only when these and `ODOO_URL`, `ODOO_DB` are set. The key is a secret issued by Plan4Better. See [Support tickets](./external_services.md#support). |
| `ODOO_SUPPORT_POST_ACTION` | `GOAT: post message as ticket participant` | Odoo server action that posts a message as the ticket participant |
| `OTEL_ENABLED` | `false` | Export traces, metrics and logs through OpenTelemetry |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Your OpenTelemetry (OTLP) endpoint |
| `RASTER_PRIVATE_HOSTS` | empty | Hosts geoapi and processes may read raster layers' COG files from although they resolve to a private, loopback or link-local address, comma-separated: an object store on your own network. Every other host must resolve to public addresses, so a layer cannot make GOAT read from inside your network. If such a host has a certificate from your company CA, set `GOAT_CA_BUNDLE` too. |
| `CONNECTION_PRIVATE_HOSTS` | empty | Hosts saved connections may reach although they resolve to a private, loopback or link-local address, comma-separated: a map server in your own network, such as an intranet WMS. A sign-in may then also use plain `http` to them; to every other host it needs `https`. Read by core, geoapi and the Windmill tools worker. A saved COG whose file is on such a host needs the host in both lists: in `RASTER_PRIVATE_HOSTS` for its tiles and here for its extent (zoom to layer). Separate from `RASTER_PRIVATE_HOSTS` on purpose: never list GOAT's own object store here, since every user who can create a connection could then reach it. See [Saved connections](./external_services.md#connections). |
| `TERRAIN_TILES_URL` | `https://tiles.mapterhorn.com/{z}/{x}/{y}.webp` | Elevation tiles of the terrain in the map's 3D view (Terrarium-encoded, 512 px), from Mapterhorn by default. Viewers' browsers load them. Empty hides *Terrain*. See [3D view sources](./external_services.md#map-3d). |
| `BUILDINGS_TILES_URL` | `https://tiles.openfreemap.org/planet` | TileJSON of a vector source in the OpenMapTiles schema for 3D buildings on basemaps without their own (raster, single color and custom basemaps), from OpenFreeMap by default. Viewers' browsers load it. Empty hides *3D buildings* on those basemaps. See [3D view sources](./external_services.md#map-3d). |
| `GOAT_GEOAPI_URL` | *(commented out)*, `http://geoapi:8000` | Where core reaches geoapi: when a raster layer is added from a COG file or its file address changes, core asks geoapi for the file's bounds and stores them as the layer's extent. Change it only if geoapi runs outside the bundle. |

If you add `OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST` to a service, never include `Authorization`: the login tokens of users and external agents would land in your traces.

## Email {#email}

See [Email](./external_services.md#email) for how these work together.

| Setting | Default | Meaning |
|---|---|---|
| `SMTP_HOST` | empty | Mail server; email is off while empty |
| `SMTP_PORT` | `587` | Port of the mail server |
| `SMTP_SECURITY` | `starttls` | `starttls`, `ssl` or `none` |
| `SMTP_USER`, `SMTP_PASSWORD` | empty | Login; leave both empty for a relay without login |
| `SMTP_FROM` | empty | Sender address; `SMTP_USER` when empty |
| `EMAILS_FROM_NAME` | `GOAT` | Sender name |
| `SMTP_STARTTLS`, `SMTP_SSL` | `true`, `false` | Derived from `SMTP_SECURITY`; set by setup.sh |
| `EMAIL_BRAND_NAME`, `EMAIL_LOGO_URL`, `EMAIL_CONTACT_URL`, `EMAIL_PRIVACY_URL`, `EMAIL_COMPANY_NAME`, `EMAIL_COMPANY_URL` | *(commented out)* | Optional branding of GOAT's and Keycloak's emails: name, logo instead of the name, footer links, who runs your GOAT. See [Email branding](./external_services.md#email-branding). |

## AI assistant {#assistant}

See [AI assistant](./external_services.md#assistant) for how these work together.

| Setting | Default | Meaning |
|---|---|---|
| `ASSISTANT_DEFAULT_PROVIDER` | `none` | Provider of "GOAT AI", the built-in model every organization may use: `anthropic`, `bedrock`, `vertex`, `azure_openai`, `openai`, `mistral`, `openai_compatible`, or `none` (no built-in model) |
| `ASSISTANT_DEFAULT_MODEL` | empty | The provider's model ID, which answers and also writes the conversation titles; required unless the provider is `none` |
| `ASSISTANT_DEFAULT_BASE_URL` | empty | Required for `openai_compatible` and `azure_openai` (the Azure v1 endpoint, ending in `/openai/v1`); an optional gateway for `anthropic`, `openai` and `mistral` |
| `ASSISTANT_DEFAULT_API_KEY` | empty | Required for `anthropic`, `openai`, `mistral` and `azure_openai`; optional for `openai_compatible`; for `bedrock` an optional Bedrock API key |
| `ASSISTANT_DEFAULT_REGION` | empty | AWS region (`bedrock`) or Google Cloud location (`vertex`) |
| `ASSISTANT_DEFAULT_HOSTED_IN` | empty | Where GOAT AI's model is hosted, a region such as `EU`. The details of GOAT AI's answers name it, and organization admins see it on the AI settings page. Saved with each answer, so a later change leaves earlier answers as they were; empty names no place. |
| `ASSISTANT_DEFAULT_REASONING_EFFORT` | empty | How much GOAT AI's model reasons before each step, on an OpenAI or OpenAI-compatible endpoint: `none`, `minimal`, `low`, `medium` or `high`. Empty keeps the model's own default; a lower effort answers sooner. |
| `ASSISTANT_ALLOW_ORG_CONNECTIONS` | `true` | Organizations may add connections of their own |
| `ASSISTANT_ALLOWED_PROVIDERS` | all seven types | Provider types organizations may use, comma-separated |
| `ASSISTANT_ALLOW_PRIVATE_ENDPOINTS` | `false` | Lets organizations' connections reach private and internal addresses and plain `http` |
| `ASSISTANT_SECRETS_KEY` | set by setup.sh | Encrypts the credentials organizations store. Keep it with your backups; see [The assistant's key](./operations.md#assistant-key). |
| `ASSISTANT_RUN_MAX_TOOL_CALLS`, `ASSISTANT_RUN_MAX_TOKENS`, `ASSISTANT_RUN_MAX_SECONDS` | *(commented out)*: `40`, `400000`, `900` | Limits per answer. Tokens read from the model provider's cache count at a tenth toward `ASSISTANT_RUN_MAX_TOKENS`. Its default leaves answers in the `Map` view of a project, where every model call carries many tool definitions, enough room even when a call misses the cache or the provider has none. Reading a finished workflow run's result may take up to 7 tool calls beyond `ASSISTANT_RUN_MAX_TOOL_CALLS`. |
| `ASSISTANT_RUN_WAIT_MAX_SECONDS` | *(commented out)*: `1800` | How long in all an answer may take that waits for a workflow run; the run itself goes on after it. Takes effect only above `ASSISTANT_RUN_MAX_SECONDS` |
| `ASSISTANT_USER_MAX_CONCURRENT_RUNS` | *(commented out)*: `3` | Answers one user may have running at once |
| `ASSISTANT_TOOL_TIMEOUT_SECONDS` | *(commented out)*: `30` | Seconds per request the assistant makes to the other services |
| `ASSISTANT_DISABLED_SURFACES` | *(commented out)* | Pages where the assistant is off, comma-separated: `catalog`, `project.map`, `project.workflows`, `project.layouts`, `project.dashboard`, `none` (all other pages) |
| `ASSISTANT_SANDBOX_NSJAIL`, `ASSISTANT_SANDBOX_LIBRARY_PATH`, `ASSISTANT_SANDBOX_PYTHON` | *(commented out)*, *(empty)*, `/usr/bin/python3` | Optional script tool of the assistant: it runs short read-only Python scripts that chain look-ups, in nsjail without network. Off while `ASSISTANT_SANDBOX_NSJAIL` (path of the nsjail binary) is empty. The standard assistant image has no nsjail and the container needs user namespaces, so this takes an image and container settings of your own. |
| `ASSISTANT_ENABLE_MCP` | *(commented out)*: `true` | The MCP endpoint for external agents at `<GOAT_PUBLIC_URL>/assistant/mcp` |
| `ASSISTANT_MCP_AUDIT_RETENTION_DAYS` | *(commented out)*: `30` | Days the records of tool calls made over MCP are kept (at least 1) |
| `ASSISTANT_TOKEN_EXCHANGE_ENABLED`, `ASSISTANT_KEYCLOAK_CLIENT_ID`, `ASSISTANT_KEYCLOAK_CLIENT_SECRET` | *(commented out)*: `false` | Keycloak token exchange for long answers instead of refreshing the login with the web client. Needs Keycloak 26.2 or later; the bundled Keycloak is version 22. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`, `AWS_PROFILE`, `AWS_BEARER_TOKEN_BEDROCK`, `GOOGLE_APPLICATION_CREDENTIALS`, `ANTHROPIC_VERTEX_PROJECT_ID`, `OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, `OPENAI_ADMIN_KEY`, `OPENAI_CUSTOM_HEADERS`, `ANTHROPIC_CUSTOM_HEADERS` | not set; in `assistant.env` | The model SDKs' own settings. They apply to GOAT AI only, never to organizations' own connections. |
| `KEYCLOAK_CLIENT_ID`, `KEYCLOAK_CLIENT_SECRET` | see [Authentication](#authentication) | The assistant renews the login of long answers with this client of the web app. Its own names, `ASSISTANT_WEB_CLIENT_ID` and `ASSISTANT_WEB_CLIENT_SECRET`, override them; the bundle needs neither. |

## Saved connections {#connections}

See [Saved connections](./external_services.md#connections) for how these work together. The hosts in your own network that connections may reach are set in `CONNECTION_PRIVATE_HOSTS`, listed under [Optional integrations](#integrations) next to `RASTER_PRIVATE_HOSTS`.

| Setting | Default | Meaning |
|---|---|---|
| `CONNECTION_SECRETS_KEY` | set by setup.sh | Encrypts the user names, passwords and API keys of saved connections to WMS, WMTS, XYZ and WFS services; geoapi also signs the tile and legend addresses of the layers it shows for them with keys derived from it. One or more Fernet keys, comma-separated, newest first. Read by core, geoapi and processes, which seals a sign-in into the job that uses it; no Windmill worker holds it. Empty: no sign-in can be stored, and a service that browsers cannot load cannot be shown through GOAT; connections the browsers load, COG layers and WFS copies without a sign-in work as before. Keep it with your backups; see [The key of saved connections](./operations.md#connection-key). |
| `CONNECTION_REFRESH_DISPATCH` | `true` | Scheduled refreshes of copies run in processes: once a minute it starts the WFS copies kept updated that are due, once across its replicas. Switch off only when two installs share one database, in all of them but one: an install switched off still clears expired job grants and logins, but starts no scheduled refresh. |
| `TZ` | empty | Time zone for schedules set without a browser time zone; empty means UTC. An IANA name such as `Europe/Berlin`, set for core, processes and the Windmill tools worker, whose refresh job computes a copy's next refresh itself. A schedule saved with the browser's time zone keeps that zone. An unknown name counts as UTC and is logged. `TZ` is also the whole local time of these services, so their log timestamps, for example, follow it. |

## Backups {#backups}

These apply when the `backup` profile is on; see [Backups](./operations.md#backups).

| Setting | Default | Meaning |
|---|---|---|
| `BACKUP_TIME` | `02:30` | Time of the nightly backup (UTC) |
| `BACKUP_RETENTION_DAYS` | `7` | Backups older than this many days are removed |
