---
sidebar_position: 3
sidebar_label: Kubernetes (Helm)
description: "Install GOAT with the Helm chart and set what it leaves to you: public URLs, S3 storage, Keycloak login, the analysis workers and multi-node storage."
---

# Kubernetes (Helm)

GOAT has a Helm chart for Kubernetes clusters, published at `oci://ghcr.io/plan4better/charts/goat`. This page summarises what the chart includes and what you have to provide. The [chart README](https://github.com/plan4better/goat/tree/main/deploy/helm/goat) is the full reference for all values.

:::tip One server? Use Docker Compose
For a single server, the [Docker Compose bundle](./docker_compose/installation.md) is the recommended path. It includes the login server, object storage and HTTPS, which the Helm chart leaves to you.
:::

## Install {#install}

```bash
helm install goat oci://ghcr.io/plan4better/charts/goat \
  --namespace goat --create-namespace \
  --values your-values.yaml \
  --wait --timeout 25m
```

A first install pulls several large images, which is why the timeout is long. A fresh cluster needs this one command only.

Without `--version`, Helm installs the newest published chart, and with it the GOAT release that chart was made for. To stay on one chart version, add `--version <chart version>`: the [package page](https://github.com/plan4better/goat/pkgs/container/charts%2Fgoat) lists the published versions, and the version history in the [chart README](https://github.com/plan4better/goat/tree/main/deploy/helm/goat) names the GOAT release each one installs.

## What the chart includes {#included}

| Component | Default |
|---|---|
| core, web, geoapi, processes, catalog, assistant | on |
| Windmill server and the default worker | on |
| Windmill workers `tools`, `workflows`, `maintenance` and `print` | **off** |
| PostgreSQL through CloudNativePG (operator and cluster) | on, optional sub-chart |
| Redis | on, optional |
| A shared data volume (`data`, 200 Gi, `ReadWriteOnce`) | on |
| Caddy for custom domains | off |

The chart does **not** include:

- **Object storage.** GOAT needs an S3-compatible store: your own, or the Garage the chart can run for you.
- **Keycloak.** If users should log in, you need an external Keycloak.

You can also point the chart at an existing PostgreSQL or Redis instead of the bundled ones; the chart README lists the SQL your PostgreSQL needs. If `postgresql.external.host` is a connection pooler in transaction mode, set `postgresql.external.transactionPooler: true` (`POSTGRES_TRANSACTION_POOLER`), so GOAT prepares no statements on the server and sends no settings the pooler might refuse, and set `postgresql.external.ducklakeHost` to the database itself: DuckLake keeps its catalog connections open, so they bypass the pooler. If the pooler listens on another port than the database (PgBouncer's default is 6432), also set `postgresql.external.ducklakePort` to the database's port.

An external PostgreSQL must be version 16 or newer, and it needs one more login: `goat_job_admin`, which processes uses to create each analysis job's own database login (see [Jobs and their credentials](#job-credentials)). Create it as a superuser and take PUBLIC's access to the other databases on the server back (Windmill's, and Keycloak's or any other application's if they share it), so that a job's login reaches GOAT's database only:

```sql
CREATE ROLE goat_job_admin LOGIN CREATEROLE PASSWORD '<picked by you>';
REVOKE CONNECT ON DATABASE windmill FROM PUBLIC;
```

Put the password into a Secret (key `password`) and name it in `processes.jobCredentials.roleAdmin.existingSecret`. While the `tools` worker is on, the chart refuses to install or upgrade until it is set, because every analysis job would get no database login.

Every service has memory requests and limits by default, and a CPU request without a limit. The chart README lists them; raise them under `<service>.resources` if a service needs more, for example geoapi on a large catalog, and set requests and limits together.

Raster layers are COG files that geoapi and processes read over HTTPS where their address points, so both need outbound HTTPS to those hosts. A host that resolves to a private, loopback or link-local address is refused, so a layer cannot make GOAT read from inside the cluster. List the hosts that may anyway, such as an object store in the cluster that holds COGs, in `global.rasterPrivateHosts` (`RASTER_PRIVATE_HOSTS`); if its certificate comes from a company CA, set `global.caBundle` too. GDAL, which reads the files, resolves a host again when it reads and follows redirects, so also block outgoing traffic from geoapi and processes to private address ranges with a NetworkPolicy, except for the hosts you listed. When a raster layer is added from a COG file or its file address changes, core asks geoapi for the file's bounds and stores them as the layer's extent; the chart points core at its own geoapi. If geoapi runs outside the release, set `core.config.GOAT_GEOAPI_URL` to its in-cluster address.

[Saved connections](../data/connections.md) to WMS, WMTS, XYZ and WFS services may carry a sign-in. Core encrypts it, and geoapi and processes decrypt it, with the Fernet keys in the Secret named by `connections.secretsKey.existingSecret` (key `secrets-key`, or the one in `connections.secretsKey.existingSecretKey`; `CONNECTION_SECRETS_KEY`). The chart never generates it, because a new key makes every stored sign-in unreadable: create it once and keep it with your backups. Without it, no sign-in can be stored and a service that browsers cannot load cannot be shown through GOAT (connections the browsers load, COG layers and WFS copies without a sign-in work as before), and the chart's NOTES say so. No Windmill worker holds the key: processes seals a sign-in into the grant of the one job that uses it (see [Jobs and their credentials](#job-credentials)). geoapi and the `tools` worker connect to the services directly, ignoring `HTTP_PROXY` and `HTTPS_PROXY`, so they need outbound HTTP(S) to them. As for raster files, a host that resolves to a private address is refused: list the hosts saved connections may reach anyway, such as a map server in your own network, in `connections.privateHosts` (`CONNECTION_PRIVATE_HOSTS`, for core, geoapi and the `tools` worker; the `print`, `workflows` and `maintenance` workers get neither setting); a sign-in may then also use plain http to them. This list is separate from `global.rasterPrivateHosts` on purpose: never list GOAT's own object store in it, since every user who can create a connection could then reach it. A saved COG whose file is on a host in your own network needs that host in both lists: in `global.rasterPrivateHosts` for its tiles, which geoapi's raster routes draw, and in `connections.privateHosts` for its extent (zoom to layer), which geoapi reads from the file's header through the connections gateway. The chart README ("Saved connections") shows how to create the Secret and rotate the key; [Saved connections](./docker_compose/external_services.md#connections) describes how they work.

WFS copies kept updated are refreshed on their schedule by processes: once a minute it starts the copies that are due, once across its replicas, so scaling processes never runs a refresh twice. The lock it takes ends with its transaction, so a connection pooler in transaction mode in front of PostgreSQL is fine. `processes.config.CONNECTION_REFRESH_DISPATCH` is `"true"`; set it to `"false"` only when two installs share one database, in all of them but one: an install switched off still clears expired job grants and logins, but starts no scheduled refresh. `global.timeZone` (`TZ`, empty by default) is the time zone of schedules set without a browser time zone, an IANA name such as `Europe/Berlin`; empty means UTC. The chart sets it for core, processes and the `tools` worker, whose refresh job computes a copy's next refresh itself and gets it on its whitelist; a service's own `config.TZ` wins. A schedule saved with the browser's time zone keeps that zone. `TZ` is also the whole local time of these services, so their log timestamps, for example, follow it.

## What you have to set {#required-values}

### Public URLs {#public-urls}

The browser calls core, geoapi, processes, catalog and the assistant directly, so the web app needs their public addresses. Give each service an Ingress with a host (`<service>.ingress.*`), and the URLs are derived from it, or set them explicitly in `web.publicUrls.api`, `.geoapi`, `.processes`, `.catalog` and `.assistant`.

:::warning
Without the URLs of core, geoapi, processes and catalog, the web app shows a blank page. Without the assistant's URL it only hides the assistant.
:::

Layer filters travel in the URL of geoapi's tile and feature requests, as OGC API Features defines it. A filter with a detailed area makes URLs of up to about 60,000 characters. ingress-nginx takes request lines of up to 8 KB by default and answers longer ones with 414: raise it in the controller's ConfigMap with `large-client-header-buffers: "4 64k"`. Any other proxy in front of geoapi needs the same room.

### Object storage {#storage}

Describe your S3 store once in `global.s3`: the bucket for uploads, the provider, endpoint, region and whether it needs path-style URLs, and a Secret with the access key pair (`global.s3.existingSecret`). Core, geoapi, processes and the analysis workers (below) all get these settings.

Uploaded images, such as project and dataset thumbnails, avatars and dashboard images, go to a second bucket in the same store (`global.s3.assets.bucket`). Browsers load them straight from that bucket, so make it publicly readable and set its public URL in `global.s3.assets.publicUrl`. Outside AWS the URL is required. GOAT's own artwork ships in the web app and needs neither.

If your store allows no publicly readable bucket, set `global.s3.assets.servedByCore: true` instead (`ASSETS_SERVED_BY_CORE`). GOAT then keeps the images in the uploads bucket under `assets/`, and core serves them through its API, so you need no assets bucket and no public URL. Core must run GOAT v3.0.9 or later, newer than the chart's default: set `core.image.tag`. The image links point to core's API on the web app's host; if core has a host of its own, set `global.s3.assets.publicUrl` to `<core's public URL>/api/v2/asset/file`.

Project exports and imports carry uploaded icons and images through core's API, never through the images' store: the tools worker fetches each image from its link, so it must reach core (the chart sets `CORE_URL` in processes to core's Service; set `processes.config.CORE_URL` when core runs elsewhere) and the images' public address.

Without a store of your own, set `garage.enabled: true`: the chart runs a single-node Garage, as the Docker Compose bundle does, creates both buckets and a key pair, and fills `global.s3` for it. Browsers reach it on the web app's host, uploads at `/<bucket>` and images at `/<assets bucket>`; `garage.ingress.enabled: true` sets up both routes for ingress-nginx. With another ingress controller, route them yourself (see the chart's README). It is one node without replication: back up its data volume.

### Login {#auth}

Login is **off** by default (`global.auth.enabled: false`): every service then acts as one default user, so put such an installation behind your own access control. To switch login on, set `global.auth.enabled: true` and `global.auth.existingSecret` to a Secret with the keys `server-url`, `realm`, `client-id`, `client-secret` and `nextauth-secret`. One Secret serves all six services.

If other applications use the same realm, their tokens also pass GOAT's signature check. Set `global.auth.allowedClients` to the clients whose tokens GOAT accepts, for example `[goat-web]`, and core, geoapi, processes, catalog and the assistant answer a token of any other client with `401`. The list must include GOAT's own client (`client-id` in the Secret): the web app signs users in with it, and the print worker and the services pass those tokens on. Without it core refuses to start. The list checks which client issued a token, not who the user is: if only some users may use GOAT, enforce that on GOAT's client for every flow it allows, or turn its *Direct access grants* off. See [A realm shared with other applications](./docker_compose/external_services.md#keycloak-shared-realm).

### Email and invitations {#email}

- **`email`** sets the SMTP server core sends invitations through, with the password from a Secret (`email.existingSecret`). The links in these emails are built from the public web and API URLs.
- **Keycloak** sends its own emails, such as password resets, with the SMTP settings of its realm. Configure the same server there.
- **`global.auth.provisionInvitedUsers: true`** lets an invitation create the Keycloak account, and Keycloak emails a link to set the password. Use it when your realm has self-registration off. Core's Keycloak client then needs the realm-management roles `view-users` and `manage-users`.
- **`global.auth.allowOrganizationCreation: false`** lets only accounts with the Keycloak realm role `superuser` create organizations; everyone else sees <code>Waiting for an invitation</code> until they are invited. This keeps people who sign in before their invitation from setting up an organization of their own, after which they could no longer be invited. Set up your organization, or give an account that role, before switching it off. A superuser can delete an organization that has at most one member and nothing in it with `DELETE /api/v2/organizations/{organization_id}/permanent`, so that its member can be invited; with Stripe billing on, cancel the Stripe customer named in the answer's `stripe_id` in Stripe.
- **`global.caBundle`** names a ConfigMap or Secret with a company CA certificate, for an SMTP relay, a Keycloak, the services of saved connections, pages the print worker opens or hosts of raster files and S3 that use a certificate from a private CA. The chart mounts it into core, web, geoapi (for saved connections), the assistant and the `print`, `tools`, `workflows` and `maintenance` workers. geoapi and processes read raster files with GDAL and S3 with boto3, which trust one CA file instead of the system store: an init container writes the public CAs plus yours into one file and the chart sets `GDAL_CURL_CA_BUNDLE` and `AWS_CA_BUNDLE` to it.

### Support tickets {#support}

Optional and **off by default**. Support tickets hand problem reports from your users to an Odoo Helpdesk. The block `odoo` holds the connection (`odoo.url`, `odoo.db`), `odoo.support` the Helpdesk team (`odoo.support.teamId`) and the API key from a Secret (`odoo.support.existingSecret`). Tickets are on only when all of these are set. The key is issued by Plan4Better for its own Odoo, so leave the block empty on your own installation unless you have received one.

Without tickets, *Report a problem* and the AI assistant's *Feedback* link open an email to the address in `web.supportEmail`, which is also named in the message shown when support is temporarily unavailable. It defaults to `support@plan4better.de`; set your own address for a white-label installation.

Ticket messages can carry attachments of up to 55 MiB in one request. The Ingress in front of core must accept bodies of at least 56 MB on `/api/v2/support` and allow generous read timeouts. ingress-nginx limits bodies to 1 MB by default; raise it with `nginx.ingress.kubernetes.io/proxy-body-size: "56m"` and `proxy-read-timeout` in `core.ingress.annotations`.

### OpenStreetMap and Overture Maps {#open-data-mirror}

Optional. The OpenStreetMap and Overture Maps panes under *Add layer › Fetch / Connect data* read from a mirror of both datasets that a separate pipeline publishes in the catalog bucket, under `mirror/osm` and `mirror/overture`; it is not part of the chart. The chart hands `catalog.s3` to processes and the `tools`, `workflows`, `maintenance` and `print` workers, so nothing else needs setting. Without `catalog.s3.bucket`, the two panes find no data; see [OpenStreetMap and Overture Maps](./docker_compose/external_services.md#open-data-mirror).

### Analysis workers {#workers}

The default Windmill worker only handles small jobs. **Analysis tools, dataset imports and workflows need the `tools` and `workflows` workers, and PDF printing needs the `print` worker.** All three are off by default. To use them:

- Enable them with `windmill.workers.tools.enabled`, `windmill.workers.workflows.enabled` and `windmill.workers.print.enabled`.
- GOAT's scheduled tasks (the catalog, geoip and base data syncs, rollups and cleanups) run on the `maintenance` worker. It comes with the `tools` worker (`windmill.workers.maintenance.enabled: null`); set it to `false` only if another worker serves the `maintenance` tag, or the tasks wait in Windmill's queue.
- The `tools`, `workflows` and `maintenance` workers are pinned to nodes labelled `node.kubernetes.io/server-usage: geodata` with the toleration `geodata=true:NoSchedule`. Prepare such nodes, or override `nodeSelector` and `tolerations` for these workers. Otherwise their pods stay `Pending` and `helm install --wait` times out.
- The chart gives these workers what GOAT's jobs need: the GOAT database, the S3 store, the catalog bucket (which also holds the OpenStreetMap and Overture mirror), where the copies of added catalog datasets and their tiles are stored on the shared data volume (`catalog.layersDir`, `catalog.tilesDir`; geoapi, processes and core read them from the same place), the address of the web app for printing and, with login on, the Keycloak client the print worker signs in with. The `tools` worker gets no database password and no Keycloak client: each job brings its own login. The `tools` and `workflows` workers get `PROCESSES_INTERNAL_URL`, the processes Service, where a job collects its credentials and a workflow starts its steps. Windmill passes only the variables listed in `WHITELIST_ENVS` on to the jobs; the chart builds that list, including every variable you add to a worker's `config` or `extraEnv`.
- Enable `windmill.scriptSync.enabled` to register GOAT's analysis tools and tasks in Windmill after the install. It is off by default.
- Each Windmill container holds at most a few connections to its database: the server 10 and every worker 3 (`windmill.server.config.DATABASE_CONNECTIONS`, `windmill.workers.databaseConnections`). Upgrading to a GOAT release with a newer Windmill migrates the Windmill database on start, one way: back it up first.

- No worker pod mounts a service account token (`automountServiceAccountToken: false`): the workers need no Kubernetes API.

### Jobs and their credentials {#job-credentials}

An analysis job does not use the worker's database login. When processes starts a job, it creates a database login for that job alone (a member of the role `goat_job` with only what analyses need, valid until the job's time limit) and seals it, together with a saved connection's sign-in the job needs, into a grant. The job collects the grant once at `PROCESSES_INTERNAL_URL`; processes drops expired logins. The analysis workers keep the S3 key pairs for now.

| Value | Setting | Meaning |
|---|---|---|
| `processes.jobCredentials.roleAdmin.user` | `JOB_ROLE_ADMIN_USER` | The login that creates and drops the job logins, `goat_job_admin` by default. It needs `CREATEROLE` and nothing else. |
| `processes.jobCredentials.roleAdmin.existingSecret`, `.existingSecretKey` | `JOB_ROLE_ADMIN_PASSWORD` | Its password. With the bundled PostgreSQL the chart generates it (Secret `<fullname>-pg-job-admin`, `goat-pg-job-admin` for a release named `goat`, kept on upgrades); with an external one, required. |
| `processes.jobCredentials.storageIssuer.type`, `.adminUrl`, `.existingSecret`, `.existingSecretKey` | `JOB_STORAGE_ISSUER`, `JOB_STORAGE_ADMIN_URL`, `JOB_STORAGE_ADMIN_TOKEN` | Where processes will create each job's own storage keys. Not used yet. With `garage.enabled`, empty values point at the bundled Garage. |
| (set by the chart) | `PROCESSES_INTERNAL_URL` | The processes Service, for the `tools` and `workflows` workers |

**Bundled PostgreSQL.** The cluster creates `goat_job_admin` when it starts for the first time. A cluster that an earlier chart version created does not have it, and analysis jobs fail until it does: run these once after the upgrade (`helm upgrade` prints them with your names; both are safe to repeat). The restart matters: processes creates the role `goat_job` and grants it its privileges only at a start that finds `goat_job_admin`.

```bash
kubectl -n goat get secret goat-pg-job-admin -o jsonpath='{.data.sql}' | base64 -d \
  | kubectl -n goat exec -i goat-pg-1 -c postgres -- psql -v ON_ERROR_STOP=1 -d postgres
kubectl -n goat rollout restart deploy/goat-processes
```

If that Secret was lost, the chart generates a new password: run the same two commands, and the `ALTER ROLE` in its SQL sets the role's password to the new one. On a fresh install, core's migration can run after processes' first start, before the function that grants the job logins their privileges exists; the Windmill bootstrap restarts processes once afterwards. Without that bootstrap, if processes logged `goat_job_grants() failed`, run the `rollout restart` once.

Never declare `goat_job_admin` or `goat_job` as managed roles of a CloudNativePG cluster (`managed.roles`): the operator revokes every membership a managed role does not list, and `goat_job_admin` needs its memberships of `goat_job` and of each job login to create and drop them. If Argo CD or `helm template` renders the chart, the generated password changes on every render: set `roleAdmin.existingSecret` to a Secret of your own with the keys `password` and `sql`, in the form of the chart's.

**If `goat_job` was created by anything other than processes**, processes logs `goat_job_admin does not hold ADMIN on the goat_job role`; run `GRANT goat_job TO goat_job_admin WITH ADMIN OPTION;` as a superuser. processes must log in as the owner of GOAT's database, as the migrations do.

**Internal routes.** processes' `/internal/` routes are for Windmill jobs inside the cluster. The chart refuses a `processes.ingress` path that would route them (`/` as a prefix, `/internal`, an `ImplementationSpecific` path that is a plain string prefix of `/internal/` such as `/int`, the `ROOT_PATH` prefix as a whole) and paths written as regular expressions. The check sees only the paths, not an annotation that strips a prefix before processes, so never route a stripped prefix to processes as a whole: list the public routes one by one, for example `/` as `Exact` and `/processes`, `/jobs`, `/workflows`, `/pt-network`, `/conformance`, `/api`, `/docs` as `Prefix`. A gateway of your own in front of processes must block `/internal/` too.

### The tools jail {#sandbox}

Windmill can run each analysis job in a jail (nsjail), so a job cannot read the worker's settings, the pod's files or an earlier job's files. It is off by default: every GOAT worker sets `DISABLE_NSJAIL: "true"`. `windmill.workers.tools.sandbox.enabled: true` switches it on for the `tools` worker and gives its container what the jail needs:

| Setting | Why |
|---|---|
| `capabilities.add: [SYS_ADMIN]` | to create the jail's namespaces and mounts |
| `seccompProfile: Unconfined` | the default profile refuses the mounts the jail makes |
| `appArmorProfile: Unconfined` | the default AppArmor profile refuses them too; Kubernetes 1.30 or later, harmless on nodes without AppArmor |
| `DISABLE_NSJAIL: "false"`, `DISABLE_NUSER: "true"` | the jail without a user namespace, which pods cannot set up |
| `ADDITIONAL_PYTHON_PATHS: /venv:/python` | Windmill makes the image's Python packages readable in the jail; without them no GOAT job starts |
| `NSJAIL_RW_BINDS: /app/data` | the shared data volume, writable in the jail (only with `data.enabled` or the worker's own `persistence`) |
| pod `seLinuxOptions.level: "s0"` | keeps the shared volume from being relabelled |

On nodes with SELinux enforcing, the worker also needs an SELinux type that may mount: `windmill.workers.tools.sandbox.seLinuxType`, for example `container_engine_t` or the unconfined `spc_t`. It is unset by default, because the right type depends on your nodes: run the probe in [`ci/sandbox-probe-job.yaml`](https://github.com/plan4better/goat/blob/main/deploy/helm/goat/ci/sandbox-probe-job.yaml) and set the narrowest type that passes. The probe runs two jobs on the `tools` worker and fails when a job can see the worker's settings, an earlier job's files or the pod's service account token. A job in the jail keeps no capabilities; the worker container itself is less confined than a default pod, which is the price of the jail.

### Storage for several nodes {#rwx}

The shared data volume defaults to `ReadWriteOnce`, which works on a single node. On a cluster with several nodes, set `data.accessMode: ReadWriteMany` with an RWX-capable storage class (`data.storageClassName`), or supply your own claim with `data.existingClaim`.

If that volume is NFS and you run more than one `geoapi` pod, mount it with the option `lookupcache=positive` (`mountOptions` on the storage class or the persistent volume). NFS otherwise remembers for up to a minute that a file did not exist, so one pod can miss a file another has just written, and the Explorer fails now and then when a bundle is first opened.

geoapi, processes and the Windmill workers all write to this volume, and a fresh RWX volume belongs to root, so they run as root. If your cluster does not allow that, see the chart README ("The shared data volume").

### AI assistant {#assistant}

The assistant is on by default and stays hidden until a model is configured. Set GOAT AI, the built-in model, in `assistant.config` (`ASSISTANT_DEFAULT_PROVIDER`, `ASSISTANT_DEFAULT_MODEL` and what the provider needs) with its API key from a Secret (`assistant.defaultConnection.existingSecret`), or let organization admins add their own connection under <code>Settings</code> → <code>AI</code>. For that, `assistant.secretsKey.existingSecret` must name a Secret with a key that encrypts their credentials; the chart never generates it, because a new key makes stored credentials unreadable. `ASSISTANT_DEFAULT_HOSTED_IN` in `assistant.config` names where GOAT AI's model is hosted (a region such as `EU`); the details of its answers and the AI settings page show it. `ASSISTANT_DEFAULT_REASONING_EFFORT` (`none`, `minimal`, `low`, `medium` or `high`) sets how much GOAT AI's model reasons before each step on an OpenAI or OpenAI-compatible endpoint; unset keeps the model's default, and a lower effort answers sooner. GOAT AI's lookup script, a tool that runs short read-only Python scripts chaining look-ups, is off until `ASSISTANT_SANDBOX_NSJAIL` in `assistant.config` names an nsjail binary (with `ASSISTANT_SANDBOX_LIBRARY_PATH` and `ASSISTANT_SANDBOX_PYTHON` if needed). The chart installs no nsjail and sets no security context for it: the assistant image must carry the binary, and the pod must allow user namespaces (with a seccomp and AppArmor profile that lets nsjail create them).

Give the assistant an Ingress (`assistant.ingress`) or set `web.publicUrls.assistant`. Its answers stream as server-sent events, so the Ingress must not buffer responses (ingress-nginx: `proxy-buffering: "off"`, a long `proxy-read-timeout`) and must pass GET, POST, PUT, PATCH, DELETE and OPTIONS. PDFs and images attached to a conversation are uploaded in one request of up to 50 MiB, so the Ingress must accept bodies of at least 51 MB (ingress-nginx: `proxy-body-size: "56m"`).

**Attached files.** PDFs and images that users attach to a conversation are read in a locked-down child process in the assistant's pod, never in the service itself, which holds the credentials. Nothing is to configure. Its full protection needs Linux 6.7 or later on the nodes (Landlock with network rules) and a seccomp profile for the pod that lets the three Landlock system calls through, as Docker's default profile does. On an older kernel the files are still read in a separate process with memory and time limits, and a warning in the assistant's log names what is missing, once, when the first file is attached. With full protection it logs `Attached files are read in a sandbox: Landlock ABI 4, seccomp` at level INFO instead. The assistant's memory limit (`assistant.resources`, 2Gi) leaves room for two such readers of up to 768 MB each; with a lower limit, large files fail to be read.

**Login.** The assistant uses the web app's Keycloak client: with login on, it renews the login of long answers with that client, because only the client that issued a refresh token can refresh it. It reads the client from `global.auth.existingSecret`; with login on and no Secret, it takes the client from the same source as the web app. When the web app has a client of its own (`web.auth`), set `assistant.auth` the same way. In the realm, **Revoke Refresh Token** must be off in this default mode. With Keycloak 26.2 or later you can use token exchange instead (`ASSISTANT_TOKEN_EXCHANGE_ENABLED`), which does not require that setting: switch on **Allow refresh token in Standard Token Exchange** on the assistant's own client, and add an audience mapper for it on the web client.

**Browser origin (CORS).** The assistant accepts browser requests from the web app's public URL. In a cross-origin setup, set `assistant.config.ASSISTANT_CORS_ORIGINS` or the web app's public URL (`web.auth.publicUrl`, or an ingress for `web`); otherwise the origin defaults to localhost and the chart's NOTES warn.

**MCP endpoint.** External agents reach it at `<assistant URL>/mcp`; the catalog no longer serves `/mcp`. It only answers requests for known host names. `assistant.config.ASSISTANT_MCP_ALLOWED_HOSTS` defaults to the hosts of `assistant.ingress`, each listed bare and with `:*`. Without an ingress host it is `["*"]`, which switches the host check off: behind a gateway of your own, set it to that gateway's host. `assistant.mcp.auditRetentionDays` sets how long the records of MCP tool calls are kept.

**Company CA.** With `global.caBundle` set, the assistant trusts that CA in addition to the public CAs, for model servers, GOAT's services and Keycloak. No `SSL_CERT_FILE` is needed. Never add `Authorization` to `OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST`: the login tokens would land in your traces.

**Database.** The assistant connects as GOAT's database user, which owns the database. A role of its own needs the grants in `apps/assistant/sql/grants.sql`, because GOAT's permission checks run with the caller's privileges; `python -m assistant.dbcheck` in the assistant's pod prints `ok` or lists what is missing. On a first install the assistant's start-up check runs before the database migration has created its schema. Readiness checks only the database connection and Redis, so the pod is Ready, but every conversation request fails until the migration has run, and the start-up log and each background sweep name the missing schema. This is expected during the install. Check again with `dbcheck` afterwards.

**Probes and load.** Readiness is `/readyz` (the database and Redis are reachable), liveness is `/healthz`. The conversation history list checks access with `customer.can` once per listed row, up to 200 rows per request: include it in load tests and when you size the database.

## 3D view sources {#map-3d}

The map's 3D view loads terrain and 3D buildings from tile servers outside your cluster: `map.terrainTilesUrl` (elevation tiles, Mapterhorn's public server by default) and `map.buildingsTilesUrl` (a vector TileJSON for buildings on basemaps without their own, OpenFreeMap by default). The chart gives each value to the web app (`NEXT_PUBLIC_TERRAIN_TILES_URL`, `NEXT_PUBLIC_BUILDINGS_TILES_URL`) and to core (`TERRAIN_TILES_URL`, `BUILDINGS_TILES_URL`). Viewers' browsers request the tiles directly, so these providers see their IP addresses. Set a value to your own copy, or to `""` to turn the feature off. What each source is, the privacy note and how to host the terrain yourself: [3D view sources](./docker_compose/external_services.md#map-3d).

## Upgrades {#upgrade}

`helm upgrade` runs the database migrations in core's migrate hook before the new pods start; the chart README says what each chart version changes. The release that introduces GOAT Style, the new layer styles, converts every stored style in that hook (tens of thousands of styles take about a minute) and keeps the old styles for one release. Back up the database before you upgrade: going back means restoring that backup, and style changes made after the upgrade are lost. Map thumbnails are drawn again once. A published project whose layers were restyled after its last publish lists those layers as unpublished changes: they never were published, and the public map stays as it is until you publish again. A project published while the upgrade ran shows no layers on its public page until it is published again.

From that release on, GOAT stores the extent of a raster layer added from a COG file, so zoom to layer and map previews find it. Layers added before have none. Once the new release runs, fill them in once (it changes only layers without an extent, so running it again does no harm; `--dry-run` lists what it would store):

```bash
kubectl -n goat exec deploy/goat-geoapi -- python -m geoapi.scripts.backfill_raster_extents
```

The same release tiles point layers with a new recipe. In Windmill, run the task `f/goat/tasks/sync_pmtiles` once with `force` off (it runs on the `tools` worker): it rebuilds the tiles of existing point layers and leaves the layers whose tiles are current.

Ask users to reload GOAT tabs that were open during the upgrade: a tab that still runs the old version sends styles the old way, and core refuses those saves (422) until the tab is reloaded. API scripts that still send `properties` when they update a layer, a project layer or a layer group get the same answer, with a message that names the style routes.

The upgrade also converts saved filters with a negation ("is not", "is none of", "does not contain the text" and the negated date conditions) into the form the filter panel writes now: they keep the features without a value, so a map with such a filter can show more features than before.

The migration commits the new columns first and then converts the styles while the running release keeps serving. If a long-running transaction holds one of the tables, the migration stops after a few seconds with a lock timeout error and changes nothing more: run the upgrade again (run `helm upgrade` again).

The release that gives analysis jobs their own database logins needs PostgreSQL 16 or newer. With an external PostgreSQL and the `tools` worker, the chart refuses to upgrade until you have created `goat_job_admin` and set `processes.jobCredentials.roleAdmin.existingSecret`; with the bundled one, run the two commands under [Jobs and their credentials](#job-credentials) (create the role, restart processes) once after the upgrade. A `processes.ingress` with `/` as a prefix now stops the upgrade at render time: list the public routes first. Scheduled tasks move to the `maintenance` worker, which comes with the `tools` worker.

The release that introduces saved connections links every layer drawn from an external service to a connection in core's migrate hook; the layers draw exactly as before. The hook gets core's storage addresses (`global.s3` and the assets URL, without the key pair) to tell GOAT's own files from external ones. An assistant that runs under a database role of its own needs `apps/assistant/sql/grants.sql` run again after this upgrade: GOAT's permission checks now also read `customer.connection`, and without that grant they fail partway through a conversation. `python -m assistant.dbcheck` in the assistant's pod reports the missing grant.

## Further reading {#further-reading}

The [chart README](https://github.com/plan4better/goat/tree/main/deploy/helm/goat) covers the details: bootstrapping a fresh cluster, the external PostgreSQL setup, authentication precedence, the shared data volume, the region new projects open in (`DEFAULT_PROJECT_VIEW_STATE`), schema migrations and the upgrade notes between chart versions.
