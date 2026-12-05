---
sidebar_position: 3
sidebar_label: External services
description: "Replace the bundled Garage and Keycloak with your own S3 storage and Keycloak, connect an SMTP server for email, and switch on optional integrations in .env."
---

# External services

Out of the box, the bundle runs everything itself. You can replace the bundled object storage and the bundled login server with your own, connect an email server, and switch on optional integrations. All of this is configured in `.env`; apply every change with:

```bash
docker compose up -d
```

The bundled components are chosen with `COMPOSE_PROFILES`:

| Profile | Component |
|---|---|
| `garage` | Bundled S3 object storage. Remove it to use your own S3. |
| `keycloak` | Bundled login server. Remove it to use your own Keycloak. |
| `backup` | Nightly backups (see [Backups](./operations.md#backups)). |

The default is `COMPOSE_PROFILES=garage,keycloak`.

## Your own S3 storage {#s3}

GOAT stores uploaded files in an S3 bucket, and avatars and images in a second, publicly readable bucket. Any S3-compatible storage works.

:::tip Decide before the first start
Set up your own storage before you start GOAT for the first time. Data already in the bundled Garage is not moved to your storage.
:::

### 1. Prepare the buckets {#s3-buckets}

- **Uploads bucket** (`S3_BUCKET_NAME`, default `goat-uploads`). Browsers upload files straight to this bucket, so its CORS rules must allow `PUT` with a `Content-Type` header from the GOAT URL. The bundled Garage uses this rule, which you can adapt:

  ```json
  [
    {
      "AllowedOrigins": ["https://goat.example.org"],
      "AllowedMethods": ["GET", "HEAD", "PUT"],
      "AllowedHeaders": ["*"],
      "ExposeHeaders": ["ETag"],
      "MaxAgeSeconds": 3600
    }
  ]
  ```

- **Assets bucket** (`ASSETS_BUCKET_NAME`, default `goat-assets`) for avatars and images. It must be readable without credentials at the address you set as `ASSETS_URL`. If your storage allows no publicly readable bucket, skip it: set `ASSETS_SERVED_BY_CORE=true` and `ASSETS_URL=<GOAT_PUBLIC_URL>/api/v2/asset/file`. GOAT then keeps the images in the uploads bucket under `assets/` and serves them itself.

Project exports and imports carry uploaded icons and images through GOAT's API: the analysis workers fetch each image from its link, so they must reach the address in `ASSETS_URL` (with `ASSETS_SERVED_BY_CORE`, also the uploads bucket's public address). processes passes core's address to these jobs as `CORE_URL`; the bundle sets it to `http://core:8000`.

Both buckets are accessed with the same access key.

### 2. Configure `.env` {#s3-env}

Remove `garage` from `COMPOSE_PROFILES`, then set:

| Setting | Meaning |
|---|---|
| `S3_ENDPOINT_URL` | The S3 endpoint as the server reaches it, e.g. `https://s3.example.org` |
| `S3_PUBLIC_ENDPOINT_URL` | The S3 endpoint as browsers reach it; upload links point here |
| `S3_REGION` | The region, e.g. `eu-central-1` |
| `S3_BUCKET_NAME` | The uploads bucket |
| `S3_FORCE_PATH_STYLE` | `true` for path-style addresses (`endpoint/bucket/key`), `false` for virtual-hosted style (`bucket.endpoint/key`) |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | Your access key. Replace the values that `setup.sh` generated for Garage. |
| `ASSETS_S3_ENDPOINT_URL` | Endpoint of the assets bucket; defaults to `S3_ENDPOINT_URL` |
| `ASSETS_BUCKET_NAME` | The assets bucket |
| `ASSETS_URL` | Public address of the assets bucket, e.g. `https://assets.example.org` |
| `ASSETS_SERVED_BY_CORE` | `true` keeps the images in the uploads bucket and lets GOAT serve them, for storage without a public bucket |

`GARAGE_RPC_SECRET` and `GARAGE_ADMIN_TOKEN` are not used without the bundled Garage.

`JOB_STORAGE_ISSUER`, `JOB_STORAGE_ADMIN_URL` and `JOB_STORAGE_ADMIN_TOKEN` name the store through which processes will create storage keys of each analysis job's own, and its admin API ([configuration reference](./configuration.md#storage)). They default to the bundled Garage, and processes does not use them yet: analysis jobs read and write your store with `S3_ACCESS_KEY_ID`. With your own store, leave them as they are.

## Your own Keycloak {#keycloak}

GOAT can use a Keycloak you already run instead of the bundled one.

### Client requirements {#keycloak-client}

Create a client for GOAT in your realm with these settings:

| Setting | Value |
|---|---|
| Client type | Confidential (client authentication on), with the standard flow enabled |
| Valid redirect URIs | `<GOAT URL>/*`, e.g. `https://goat.example.org/*` |
| Web origins | `<GOAT URL>` |
| Service account | Enabled, with the `realm-management` roles **`view-users`** and **`manage-users`** |

GOAT uses the service account to read user accounts, to keep a user's name and email in Keycloak in step with their GOAT profile, and to delete an account when its user deletes it in GOAT.

In the default mode of the AI assistant, the realm must have **Revoke Refresh Token** off (Realm settings, Tokens), so that the assistant can renew logins during long answers; see [AI assistant](#assistant).

### Configure `.env` {#keycloak-env}

Remove `keycloak` from `COMPOSE_PROFILES`, then set:

| Setting | Meaning |
|---|---|
| `KEYCLOAK_PUBLIC_URL` | Keycloak as browsers reach it, e.g. `https://login.example.org` |
| `KEYCLOAK_INTERNAL_URL` | Keycloak as the GOAT containers reach it; often the same URL |
| `REALM_NAME` | Your realm |
| `KEYCLOAK_CLIENT_ID` | The client ID |
| `KEYCLOAK_CLIENT_SECRET` | The client secret. Replace the value that `setup.sh` generated. |

Both URLs include Keycloak's relative path if yours uses one, such as `/auth`: `https://login.example.org/auth`.

:::info The first administrator and smoke.sh
With your own Keycloak, GOAT creates no user there. `smoke.sh` signs in with `GOAT_ADMIN_EMAIL` and `GOAT_ADMIN_PASSWORD` through a direct password login. To use it, set both to an existing user of your realm and enable *Direct access grants* on the client.
:::

If your Keycloak uses a certificate from a private CA, see [Company CA](./https.md#company-ca).

### A realm shared with other applications {#keycloak-shared-realm}

Every client of a realm can get a token signed with the realm's key, and by default GOAT's APIs accept such a token even when Keycloak issued it to another application. A rule that lets only some users sign in to GOAT, such as a group check on GOAT's client, then guards the login page but not the APIs.

Set `AUTH_ALLOWED_CLIENTS` to the clients whose tokens GOAT accepts, comma-separated:

```bash
AUTH_ALLOWED_CLIENTS=goat
```

GOAT then checks each token's `azp` claim, the client Keycloak issued it to, and answers a token of any other client with `401`. The list must include `KEYCLOAK_CLIENT_ID`: the web app signs users in with that client, and the print worker and GOAT's services pass those tokens on. Without it nobody could use GOAT, so the `core` container refuses to start and names both settings. Add any other client whose tokens should reach GOAT's APIs, such as one your own scripts sign in with. The check needs no change to the realm. Apply it with `docker compose up -d`.

:::warning What the check does not cover
The check is about the application a token was issued to, not about the user.

- If only some users may use GOAT, for example the members of a group, enforce that on GOAT's client for every way it issues tokens: the browser login and, if enabled, *Direct access grants* (a direct password login, which Keycloak runs through its own flow). Otherwise turn *Direct access grants* off on the client. A user outside the group could else get a token of GOAT's client through the grant your rule does not cover, and GOAT's APIs would accept it. `smoke.sh` needs *Direct access grants* (see above).
- The web app keeps users signed in with a refresh token, so a user removed from that group stays signed in until the session ends. To end it at once, sign the user out in Keycloak, including the user's offline sessions.
:::

## Email {#email}

GOAT sends invitations, and Keycloak sends password resets, through **one SMTP server**. Email is off while `SMTP_HOST` is empty.

| Setting | Meaning |
|---|---|
| `SMTP_HOST`, `SMTP_PORT` | The mail server, e.g. `smtp.example.org` and `587` |
| `SMTP_SECURITY` | `starttls` (usually port 587), `ssl` (usually port 465) or `none` (e.g. an internal relay on port 25) |
| `SMTP_USER`, `SMTP_PASSWORD` | The login. Leave both empty for a relay that accepts mail without one. |
| `SMTP_FROM` | Sender address. Defaults to `SMTP_USER`, so it is required for a relay without login. |
| `EMAILS_FROM_NAME` | Sender name, default `GOAT` |

For example, a relay inside your network:

```bash
SMTP_HOST=mail.internal.example.org
SMTP_PORT=25
SMTP_SECURITY=none
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=goat@example.org
```

After changing `SMTP_SECURITY`, run `./setup.sh` once: it derives the two flags `SMTP_STARTTLS` and `SMTP_SSL` that Keycloak needs. Then apply the change with `docker compose up -d`.

With `starttls` or `ssl`, GOAT and Keycloak check the relay's certificate against the public certificate authorities. If your relay's certificate comes from a company CA, set `GOAT_CA_BUNDLE` as described under [Company CA](./https.md#company-ca); otherwise sending fails with a certificate error.

:::info One place for the email settings
The bundled Keycloak uses the same SMTP settings: on every `docker compose up -d`, the step `keycloak-sync` copies them from `.env` into the realm. Change them in `.env` only; changes made in the Keycloak admin console under *Realm settings → Email* are replaced on the next start.
:::

### Email branding {#email-branding}

By default, the emails from GOAT and from Keycloak show the name `GOAT` and no footer links. These optional settings add your own, in both:

| Setting | Meaning |
|---|---|
| `EMAIL_BRAND_NAME` | Name shown in the emails |
| `EMAIL_LOGO_URL` | Address of a logo image, shown instead of the name |
| `EMAIL_CONTACT_URL` | Contact link in the footer. The app uses it too, for its <code>Contact us</code> links. |
| `EMAIL_PRIVACY_URL` | Privacy policy link in the footer. The login page links to it too. |
| `EMAIL_COMPANY_NAME` | Who runs your GOAT, as a footer line, e.g. your organization's name and address. Left out while empty. |
| `EMAIL_COMPANY_URL` | Website the footer line links to. |

The images in the emails come from GOAT's public URL (`<public URL>/assets`), or from `STATIC_ASSETS_URL` if you set it. Recipients' mail clients load them from there, so the address must be reachable for them.

## Support tickets {#support}

GOAT can hand problem reports and questions from its users to an Odoo Helpdesk, where they appear as tickets with replies. This is optional and **off by default**. Without it, *Report a problem* in the app shows an email address and the *Documentation* link, and the routes under `/api/v2/support` answer 404, except `/api/v2/support/summary`, which tells the app that support is off. The AI assistant's *Feedback* link opens the same address. It defaults to `support@plan4better.de`; set your own with `NEXT_PUBLIC_SUPPORT_EMAIL`, see the [configuration reference](./configuration.md#integrations).

| Setting | Meaning |
|---|---|
| `ODOO_URL` | Address of the Odoo, e.g. `https://odoo.example.org`. Shared by GOAT's Odoo integrations. |
| `ODOO_DB` | The Odoo database. Shared by GOAT's Odoo integrations. |
| `ODOO_SUPPORT_API_KEY` | API key of the support user in that Odoo. This is a secret. |
| `ODOO_SUPPORT_TEAM_ID` | Numeric ID of the Helpdesk team that receives the tickets |
| `ODOO_SUPPORT_POST_ACTION` | Optional. Name of the Odoo server action that posts a message as the ticket participant. Default `GOAT: post message as ticket participant`. |

Support tickets are on only when the first four settings are all set; with any of them empty, they stay off. The API key is issued by Plan4Better for its own Odoo. Leave all four empty on your own installation unless you have received one.

Ticket messages can carry attachments of up to 55 MiB in one request. The bundled Caddy sets no limit on request bodies. If you put your own proxy or load balancer in front, it must accept bodies of at least 56 MB on `/api/v2/support` and allow generous read timeouts there.

## Login off {#no-login}

For local tests and demos, GOAT can run without any login:

```bash
AUTH=False
```

Everybody who opens GOAT then acts as one built-in administrator.

:::warning
With `AUTH=False`, anyone who can reach the URL has full access to all data. Use it only for local or demo installations.
:::

## AI assistant {#assistant}

The assistant is part of every installation. It stays hidden until a language model is configured, in one of two ways:

- **GOAT AI for every organization.** Set the built-in connection in `.env`, for example:

  ```bash
  ASSISTANT_DEFAULT_PROVIDER=openai_compatible
  ASSISTANT_DEFAULT_MODEL=<model ID>
  ASSISTANT_DEFAULT_BASE_URL=https://llm.example.org/v1
  ASSISTANT_DEFAULT_API_KEY=<key>
  ```

  Which of `ASSISTANT_DEFAULT_API_KEY`, `ASSISTANT_DEFAULT_BASE_URL` and `ASSISTANT_DEFAULT_REGION` a provider needs is listed in the [configuration reference](./configuration.md#assistant).
- **A connection of the organization's own.** An organization admin adds it under <code>Settings</code> → <code>AI</code>. The credentials are stored encrypted with `ASSISTANT_SECRETS_KEY`, which `setup.sh` creates.

Apply changes with `docker compose up -d`. Users then find <code>Ask AI</code> in the upper bar.

**Amazon Bedrock and Google Vertex AI** without an API key use their own credentials. Put them into a file `assistant.env` next to `.env`; only the assistant reads it:

```bash
# assistant.env
AWS_ACCESS_KEY_ID=<key id>
AWS_SECRET_ACCESS_KEY=<secret>
# or, for Vertex AI, a service account file in ./certs:
# GOOGLE_APPLICATION_CREDENTIALS=/certs/vertex.json
```

These credentials apply to GOAT AI only, never to organizations' own connections. The assistant runs as the user `appuser` in its container, so a key file in `./certs` must be readable by it (for example `chmod 644`).

**Long answers and Keycloak.** An answer keeps running when the browser closes. When it outlasts the user's login, the assistant renews the login with the web app's Keycloak client, the one in `KEYCLOAK_CLIENT_ID`. Your own Keycloak's realm must therefore have **Revoke Refresh Token** off (Realm settings, Tokens); the bundled realm is set up that way.

With Keycloak 26.2 or later you can use token exchange instead (`ASSISTANT_TOKEN_EXCHANGE_ENABLED=true`). Create a confidential client for the assistant and enter it in `ASSISTANT_KEYCLOAK_CLIENT_ID` and `ASSISTANT_KEYCLOAK_CLIENT_SECRET`. Two settings are required, and without them every answer fails at its start:

- On the assistant's client, switch on **Allow refresh token in Standard Token Exchange**.
- On the web app's client, add an audience mapper that puts the assistant's client into the `aud` claim of the access token.

With token exchange, **Revoke Refresh Token** is not required, because the assistant gets a refresh token of its own. The bundled Keycloak is version 22 and does not support token exchange.

**Attached files.** PDFs and images that users attach to a conversation are read in a locked-down child process in the assistant's container, never in the service itself, which holds the credentials. Nothing is to configure. Its full protection needs Linux 6.7 or later on the server (Landlock with network rules) and Docker's default seccomp profile. On an older kernel the files are still read in a separate process with memory and time limits, and a warning in `docker compose logs assistant` names what is missing, once, when the first file is attached. With full protection there is no such warning. The assistant's memory limit of 2 GB leaves room for two such readers.

**Company CA.** The assistant trusts `GOAT_CA_BUNDLE` in addition to the public CAs, for model servers, GOAT's services and Keycloak, like the other services; see [Company CA](./https.md#company-ca). No further setting is needed.

**Model servers in your own network.** An organization's connection may not reach private or internal addresses unless `ASSISTANT_ALLOW_PRIVATE_ENDPOINTS=true`. GOAT AI is configured by you and is not restricted.

**External agents** reach GOAT's MCP endpoint at `<GOAT_PUBLIC_URL>/assistant/mcp` with a GOAT login token. The endpoint answers requests for GOAT's host name only (`GOAT_HOSTNAME`), and the catalog's former address `/catalog/mcp` is no longer served. The records of tool calls made over MCP are kept for `ASSISTANT_MCP_AUDIT_RETENTION_DAYS` days.

**Database.** The assistant connects with GOAT's database user, which owns the database. It needs that, because GOAT's permission checks run with the caller's privileges and read many tables of GOAT. To check the privileges, run:

```bash
docker compose exec assistant python -m assistant.dbcheck
```

It prints `ok` or lists every missing privilege.

**Data processing.** User questions and the data the assistant reads to answer them go to the model provider of the connection in use: anything the user can see in GOAT, sample rows and query results included. For GOAT AI that is the provider you configure; for an organization's own connection, the organization's provider. An organization whose data should not go to GOAT AI's provider switches AI off under **Settings → AI**, or uses an own connection without the fallback to GOAT AI. Tell your organizations' admins before you enable GOAT AI, and make sure your agreement with the model provider covers the data they hold.

**Upgrading from a release with data policies.** Earlier releases had a second data policy, **Restricted**, which kept rows, features, geometries, sums and averages from the model. It is gone. An organization that had chosen Restricted keeps GOAT AI switched on and from the upgrade on sends what every other organization sends. To find such organizations before you upgrade, run in GOAT's database:

```sql
SELECT organization_id FROM assistant.organization_settings WHERE data_policy = 'restricted';
```

Tell their admins, so they can switch AI off or choose an own connection if they do not want that. Run the query before the upgrade: once an organization saves its AI settings on the new release, its row says `standard`.

## Saved connections {#connections}

Users save [connections](../../data/connections.md) to WMS, WMTS, XYZ, COG and WFS services. Connections without a sign-in need no setting: the viewers' browsers load their maps straight from the service. A COG is the exception: geoapi reads the file and draws it like every raster layer. A COG whose file is on a host in your own network therefore needs that host in `RASTER_PRIVATE_HOSTS` for its tiles, and also in `CONNECTION_PRIVATE_HOSTS` for its extent (zoom to layer), which geoapi reads from the file's header through the connections gateway (see the [configuration reference](./configuration.md#integrations)). Even then, never put GOAT's own object store into `CONNECTION_PRIVATE_HOSTS`.

**Sign-ins and the key.** A connection to a WMS, WMTS, XYZ or WFS service may carry a sign-in: a user name and password, or an API key. Core encrypts it with `CONNECTION_SECRETS_KEY`, which `setup.sh` creates; geoapi decrypts it with the same value, and so does processes, only to seal the sign-in into the job that copies the service. The bundle gives the key to these three services only: no Windmill worker holds it. Without a key, users see *Sign-in needs a secrets key on this server* instead of the sign-in: no sign-in can be stored, and a service that browsers cannot load cannot be shown through GOAT. Connections the browsers load, COG layers and WFS copies without a sign-in work as before. Keep the key with your backups; [The key of saved connections](./operations.md#connection-key) shows how to replace it.

**Shown through GOAT.** A connection with a sign-in, or a service that does not let browsers load it, is shown through geoapi. The browser asks geoapi once per layer; geoapi checks access and answers with tile and legend addresses signed for 15 minutes, then fetches each tile from the service and adds the sign-in, which never reaches a browser. These addresses go only to members of the organization that owns the connection who may see the layer, and to anyone viewing a published project, provided the connection has *Can be shown in published projects* on. A WFS copy runs in a tools worker, which reads the service the same way.

**Outgoing traffic.** geoapi and the Windmill tools worker connect to the services themselves, so they need outgoing HTTP(S) to the services' hosts. They do not use a proxy from `HTTP_PROXY` or `HTTPS_PROXY`: GOAT checks the address it connects to, and a proxy would connect on its behalf. An installation that reaches the internet only through a proxy can therefore neither show connections through GOAT nor copy WFS layers; connections the browsers load directly still work.

**Company CA.** If a service's certificate comes from a private CA, set `GOAT_CA_BUNDLE` as described under [Company CA](./https.md#company-ca): geoapi and the tools worker then trust it in addition to the public CAs. Without it, GOAT cannot show or copy such a service; connections the browsers load directly still work as long as the browsers trust the CA.

**Services in your own network.** geoapi and the tools worker refuse a host that resolves to a private, loopback or link-local address, so a connection cannot make GOAT read from inside your network. List the hosts they may reach anyway, such as an intranet WMS, in `CONNECTION_PRIVATE_HOSTS`, comma-separated:

```bash
CONNECTION_PRIVATE_HOSTS=maps.intranet.example.org
```

A sign-in may then also use plain `http` to these hosts, which core checks when the sign-in is saved; every other sign-in needs `https`. The list is separate from `RASTER_PRIVATE_HOSTS`, the hosts GOAT's own raster files may come from: never list GOAT's own object store in `CONNECTION_PRIVATE_HOSTS`, since every user who can create a connection could then reach it. Without an entry, such a service still works without a sign-in when the viewers' browsers reach it: they load its maps, and they read its list of layers for GOAT.

With `OTEL_ENABLED`, geoapi exports what goes through it per organization, type of service and outcome: requests, bytes sent to browsers and the time the services took. Traffic that browsers load straight from a service never reaches GOAT and is not counted. Apply changes with `docker compose up -d`.

## Optional integrations {#integrations}

GOAT works without any of these. Each one switches on a feature that needs an outside service.

| Setting | What it enables | Without it |
|---|---|---|
| `NEXT_PUBLIC_MAPTILER_KEY` | The satellite/hybrid basemap from MapTiler | That basemap is hidden; the other basemaps work |
| `NEXT_PUBLIC_MAPBOX_TOKEN` | Place search in the map's search box (Mapbox), and the AI assistant's address search where no Pelias geocoder is set up. The assistant calls Mapbox from the server, where a token restricted to the web app's URLs is refused | The search box finds no places; without Pelias either, the AI assistant cannot look up addresses |
| `CATALOG_S3_BUCKET`, `CATALOG_S3_ENDPOINT_URL`, `CATALOG_S3_ACCESS_KEY_ID`, `CATALOG_S3_SECRET_ACCESS_KEY`, `CATALOG_S3_REGION` | The GOAT data catalog: a read-only bucket with the harmonised datasets, mirrored on a schedule. On the catalog page, signed-in users also see a dataset's own data before they add it, read from this bucket. It also holds the OpenStreetMap and Overture Maps mirror ([details](#open-data-mirror)) | The catalog stays empty, its sync is switched off, and the OpenStreetMap and Overture Maps panes find no data |
| `GEOCODING_URL`, `GEOCODING_AUTHORIZATION` | The geocoding service (Pelias) used by analysis tools and by the AI assistant's address search | Analysis steps that need geocoding cannot run; the AI assistant looks up addresses with Mapbox, if its token is set, but does not place the rows of a new layer by their address: results of Mapbox's search may be shown, not stored |
| `OTEL_ENABLED`, `OTEL_EXPORTER_OTLP_ENDPOINT` | Export of traces, metrics and logs to your OpenTelemetry collector | Nothing is exported |

The 3D view's terrain and building tiles are on by default; see [3D view sources](#map-3d).

Links shown in the app and the source of the product artwork are listed in the [configuration reference](./configuration.md#integrations). The source of the routing base data is described under [Routing base data](./operations.md#base-data).

### OpenStreetMap and Overture Maps {#open-data-mirror}

The OpenStreetMap and Overture Maps panes under *Add layer › Fetch / Connect data* copy the features of an area into a GOAT layer. They read from a mirror of both datasets, stored as GeoParquet in the catalog bucket (`CATALOG_S3_*`) under `mirror/osm` and `mirror/overture`. The mirror is not part of a GOAT installation; it is published there by a separate pipeline, next to the catalog. Two parts of GOAT read it: `processes` fills the attribute and value lists in the dialog, and the Windmill `tools` worker runs the copy. Nothing else needs setting: without a catalog bucket, the two panes find no data.

The licence is recorded on each new layer: ODbL 1.0 for OpenStreetMap, CDLA-Permissive 2.0 for Overture places and ODbL 1.0 for the other Overture types.

## 3D view sources {#map-3d}

In 3D, the map can show terrain and 3D buildings (see [3D view](../../map/map_interface.md#3d-view)). Both come from tile servers outside your installation, and viewers' browsers load them directly. Both are on by default and need no account or key.

| Setting | What it is | Default | When empty |
|---|---|---|---|
| `TERRAIN_TILES_URL` | Elevation tiles for the terrain and its shading: Terrarium-encoded tiles, 512 px, with `{z}/{x}/{y}` in the address | Mapterhorn's public server, `https://tiles.mapterhorn.com/{z}/{x}/{y}.webp` | *Terrain* is hidden and no terrain tile is requested |
| `BUILDINGS_TILES_URL` | The TileJSON of a vector source in the OpenMapTiles schema. Its `building` layer gives 3D buildings on basemaps that bring none: raster, single color and custom basemaps. The built-in vector basemaps bring their own buildings and do not use it. | OpenFreeMap, `https://tiles.openfreemap.org/planet` | *3D buildings* is hidden on those basemaps |

The bundle gives each value to the web app and to core: the browser loads the tiles, and core checks a project's 3D settings against the sources your installation has. Mapterhorn is a volunteer project without a service level agreement. If its server cannot be reached, the terrain does not load and the map stays usable.

### Privacy {#map-3d-privacy}

While a map shows terrain, every viewer's browser requests tiles from Mapterhorn's server. It runs on Cloudflare, which logs the IP address, the referrer and the user agent of each request for up to 30 days (see [Mapterhorn's privacy policy](https://mapterhorn.com/privacy-policy/)). The building tiles are requested from OpenFreeMap in the same way. Name these providers in your privacy policy, point the settings at a copy you host yourself, or set them empty to turn the features off.

### Credits {#map-3d-credits}

While terrain is on, the map's credits show "© Mapterhorn" with a link to [mapterhorn.com/attribution](https://mapterhorn.com/attribution), which lists every source of the elevation data. 3D buildings carry the credits of their source, such as OpenFreeMap, OpenMapTiles and OpenStreetMap. Printed layouts and thumbnails show no map credits; add a text element to a layout that needs them.

### Your own terrain tiles {#map-3d-own-terrain}

Mapterhorn publishes its data as PMTiles files ([Data Access](https://mapterhorn.com/data-access)). The whole world down to zoom 12 is about 330 GiB, and `pmtiles extract --bbox=...` cuts out the region you need. Serve the tiles as Terrarium WebP under `{z}/{x}/{y}`, for example with a PMTiles tile server, and set `TERRAIN_TILES_URL` to that address. The credit stays "© Mapterhorn". When you serve the data yourself, the licences of its sources apply to your installation: make the credits listed on [mapterhorn.com/attribution](https://mapterhorn.com/attribution) for the regions you serve reachable from GOAT, such as the Copernicus notice, the source notes of the German states (`dl-de/by-2-0`) and ©swisstopo.

For the buildings, any vector tiles in the OpenMapTiles schema with a TileJSON work, such as your own OpenFreeMap or OpenMapTiles server.
