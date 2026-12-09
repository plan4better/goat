---
sidebar_position: 3
sidebar_label: Kubernetes (Helm)
description: "Installieren Sie GOAT mit dem Helm-Chart und legen Sie fest, was es offenlässt: öffentliche URLs, S3-Speicher, Anmeldung, Analyse-Worker und RWX-Speicher."
---

# Kubernetes (Helm)

Für Kubernetes-Cluster gibt es ein Helm-Chart für GOAT, veröffentlicht unter `oci://ghcr.io/plan4better/charts/goat`. Diese Seite fasst zusammen, was das Chart enthält und was Sie bereitstellen müssen. Die [README des Charts](https://github.com/plan4better/goat/tree/main/deploy/helm/goat) ist die vollständige Referenz aller Values.

:::tip Ein Server? Nutzen Sie Docker Compose
Für einen einzelnen Server ist das [Docker-Compose-Paket](./docker_compose/installation.md) der empfohlene Weg. Es enthält den Anmeldeserver, den Objektspeicher und HTTPS, die das Helm-Chart Ihnen überlässt.
:::

## Installation {#install}

```bash
helm install goat oci://ghcr.io/plan4better/charts/goat \
  --namespace goat --create-namespace \
  --values your-values.yaml \
  --wait --timeout 25m
```

Eine erste Installation lädt mehrere große Images, daher der lange Timeout. Ein frischer Cluster benötigt nur diesen einen Befehl.

Ohne `--version` installiert Helm das neueste veröffentlichte Chart und damit das GOAT-Release, für das dieses Chart erstellt wurde. Um bei einer Chart-Version zu bleiben, ergänzen Sie `--version <Chart-Version>`: Die [Paketseite](https://github.com/plan4better/goat/pkgs/container/charts%2Fgoat) führt die veröffentlichten Versionen auf, und der Versionsverlauf in der [README des Charts](https://github.com/plan4better/goat/tree/main/deploy/helm/goat) nennt das GOAT-Release, das jede davon installiert.

## Was das Chart enthält {#included}

| Komponente | Vorgabe |
|---|---|
| core, web, geoapi, processes, catalog, assistant | an |
| Windmill-Server und der Standard-Worker | an |
| Windmill-Worker `tools`, `workflows`, `maintenance` und `print` | **aus** |
| PostgreSQL über CloudNativePG (Operator und Cluster) | an, optionales Sub-Chart |
| Redis | an, optional |
| Ein gemeinsames Daten-Volume (`data`, 200 Gi, `ReadWriteOnce`) | an |
| Caddy für eigene Domains | aus |

Das Chart enthält **nicht**:

- **Objektspeicher.** GOAT benötigt einen S3-kompatiblen Speicher: Ihren eigenen oder das Garage, das das Chart für Sie betreiben kann.
- **Keycloak.** Wenn sich Benutzer anmelden sollen, benötigen Sie ein externes Keycloak.

Statt der mitgelieferten Instanzen können Sie das Chart auch auf ein bestehendes PostgreSQL oder Redis richten; die README des Charts listet das SQL auf, das Ihr PostgreSQL benötigt. Ist `postgresql.external.host` ein Connection-Pooler im Transaktionsmodus, setzen Sie `postgresql.external.transactionPooler: true` (`POSTGRES_TRANSACTION_POOLER`), damit GOAT keine Anweisungen auf dem Server vorbereitet und keine Einstellungen sendet, die der Pooler ablehnen könnte, und setzen Sie `postgresql.external.ducklakeHost` auf die Datenbank selbst: DuckLake hält seine Katalogverbindungen offen, deshalb umgehen sie den Pooler. Lauscht der Pooler an einem anderen Port als die Datenbank (PgBouncer standardmäßig an 6432), setzen Sie zusätzlich `postgresql.external.ducklakePort` auf den Port der Datenbank.

Ein externes PostgreSQL muss Version 16 oder neuer sein und braucht eine weitere Anmeldung: `goat_job_admin`, mit der processes für jeden Analyse-Job eine eigene Datenbankanmeldung anlegt (siehe [Jobs und ihre Zugangsdaten](#job-credentials)). Legen Sie sie als Superuser an und nehmen Sie PUBLIC den Zugriff auf die übrigen Datenbanken des Servers (die von Windmill und, falls sie dort liegen, die von Keycloak oder anderen Anwendungen), damit die Anmeldung eines Jobs nur die Datenbank von GOAT erreicht:

```sql
CREATE ROLE goat_job_admin LOGIN CREATEROLE PASSWORD '<von Ihnen gewählt>';
REVOKE CONNECT ON DATABASE windmill FROM PUBLIC;
```

Legen Sie das Passwort in einem Secret ab (Schlüssel `password`) und nennen Sie es in `processes.jobCredentials.roleAdmin.existingSecret`. Solange der Worker `tools` eingeschaltet ist, verweigert das Chart Installation und Update, bis es gesetzt ist, weil sonst kein Analyse-Job eine Datenbankanmeldung erhielte.

Jeder Dienst hat standardmäßig Speicher-Requests und -Limits sowie einen CPU-Request ohne Limit. Die README des Charts listet sie auf; braucht ein Dienst mehr, etwa geoapi bei einem großen Katalog, erhöhen Sie sie unter `<service>.resources` und setzen Sie Requests und Limits gemeinsam.

Rasterlayer sind COG-Dateien, die geoapi und processes per HTTPS dort lesen, wohin ihre Adresse zeigt; beide brauchen daher ausgehendes HTTPS zu diesen Hosts. Ein Host, der auf eine private, Loopback- oder Link-Local-Adresse auflöst, wird abgelehnt, damit ein Layer GOAT nicht aus dem Cluster lesen lassen kann. Hosts, die es trotzdem dürfen, etwa ein Objektspeicher im Cluster mit COG-Dateien, tragen Sie in `global.rasterPrivateHosts` ein (`RASTER_PRIVATE_HOSTS`); stammt sein Zertifikat von einer Firmen-CA, setzen Sie auch `global.caBundle`. GDAL, das die Dateien liest, löst einen Host beim Lesen erneut auf und folgt Weiterleitungen; sperren Sie daher zusätzlich ausgehenden Verkehr von geoapi und processes in private Adressbereiche mit einer NetworkPolicy, ausgenommen die eingetragenen Hosts. Wird ein Rasterlayer aus einer COG-Datei hinzugefügt oder ändert sich die Adresse seiner Datei, fragt core geoapi nach den Grenzen der Datei und speichert sie als Ausdehnung des Layers; das Chart verweist core auf sein eigenes geoapi. Läuft geoapi außerhalb des Releases, tragen Sie seine Adresse im Cluster in `core.config.GOAT_GEOAPI_URL` ein.

[Gespeicherte Verbindungen](../data/connections.md) zu WMS-, WMTS-, XYZ- und WFS-Diensten können eine Anmeldung tragen. Core verschlüsselt sie, und geoapi sowie processes entschlüsseln sie, mit den Fernet-Schlüsseln im Secret, das `connections.secretsKey.existingSecret` nennt (Schlüssel `secrets-key` oder der in `connections.secretsKey.existingSecretKey`; `CONNECTION_SECRETS_KEY`). Das Chart erzeugt es nie, weil ein neuer Schlüssel jede gespeicherte Anmeldung unlesbar macht: Legen Sie es einmal an und bewahren Sie es mit Ihren Backups auf. Ohne es lässt sich keine Anmeldung speichern, und ein Dienst, den Browser nicht laden können, lässt sich nicht über GOAT anzeigen (Verbindungen, die die Browser laden, COG-Layer und WFS-Kopien ohne Anmeldung funktionieren wie bisher); die NOTES des Charts weisen darauf hin. Kein Windmill-Worker hält den Schlüssel: processes versiegelt eine Anmeldung in der Freigabe des einen Jobs, der sie nutzt (siehe [Jobs und ihre Zugangsdaten](#job-credentials)). geoapi und der Worker `tools` verbinden sich direkt mit den Diensten und ignorieren `HTTP_PROXY` und `HTTPS_PROXY`; sie brauchen daher ausgehendes HTTP(S) zu ihnen. Wie bei Rasterdateien wird ein Host abgelehnt, der auf eine private Adresse auflöst: Hosts, die gespeicherte Verbindungen trotzdem erreichen dürfen, etwa ein Kartenserver in Ihrem eigenen Netz, tragen Sie in `connections.privateHosts` ein (`CONNECTION_PRIVATE_HOSTS`, für core, geoapi und den Worker `tools`; die Worker `print`, `workflows` und `maintenance` erhalten keine der beiden Einstellungen); eine Anmeldung darf dann auch einfaches http zu ihnen verwenden. Diese Liste ist absichtlich getrennt von `global.rasterPrivateHosts`: Tragen Sie GOATs eigenen Objektspeicher nie darin ein, sonst könnte jeder, der eine Verbindung anlegen darf, ihn erreichen. Ein gespeicherter COG, dessen Datei auf einem Host in Ihrem eigenen Netz liegt, braucht diesen Host in beiden Listen: in `global.rasterPrivateHosts` für seine Kacheln, die die Raster-Routen von geoapi zeichnen, und in `connections.privateHosts` für seine Ausdehnung („Auf Layer zoomen“), die geoapi über das Gateway der Verbindungen aus dem Header der Datei liest. Wie Sie das Secret anlegen und den Schlüssel wechseln, zeigt die README des Charts („Saved connections“); wie Verbindungen arbeiten, beschreibt [Gespeicherte Verbindungen](./docker_compose/external_services.md#connections).

WFS-Kopien, die aktuell gehalten werden, aktualisiert processes nach ihrem Zeitplan: Einmal pro Minute startet es die fälligen Kopien, und zwar nur in einem seiner Replikate, sodass mehrere Replikate von processes keine Aktualisierung doppelt starten. Die Sperre, die es dafür nimmt, endet mit ihrer Transaktion, daher ist ein Connection-Pooler im Transaktionsmodus vor PostgreSQL kein Problem. `processes.config.CONNECTION_REFRESH_DISPATCH` ist `"true"`; setzen Sie es nur auf `"false"`, wenn sich zwei Installationen eine Datenbank teilen, und zwar in allen außer einer: Eine ausgeschaltete Installation räumt weiterhin abgelaufene Freigaben und Datenbankanmeldungen der Jobs auf, startet aber keine geplante Aktualisierung. `global.timeZone` (`TZ`, standardmäßig leer) ist die Zeitzone für Zeitpläne, die ohne Zeitzone des Browsers gesetzt wurden, ein IANA-Name wie `Europe/Berlin`; leer heißt UTC. Das Chart setzt sie für core, processes und den Worker `tools`, dessen Aktualisierungs-Job die nächste Aktualisierung einer Kopie selbst berechnet und sie auf seiner Whitelist hat; ein `config.TZ` des Dienstes selbst hat Vorrang. Ein Zeitplan, der mit der Zeitzone des Browsers gespeichert wurde, behält diese Zeitzone. `TZ` ist außerdem die gesamte Ortszeit dieser Dienste, sodass sich etwa die Zeitstempel ihrer Logs danach richten.

## Was Sie einstellen müssen {#required-values}

### Öffentliche URLs {#public-urls}

Der Browser ruft core, geoapi, processes, catalog und den Assistenten direkt auf, deshalb benötigt die Web-App deren öffentliche Adressen. Geben Sie jedem Dienst ein Ingress mit Host (`<service>.ingress.*`), dann werden die URLs daraus abgeleitet, oder setzen Sie sie ausdrücklich in `web.publicUrls.api`, `.geoapi`, `.processes`, `.catalog` und `.assistant`.

:::warning
Ohne die URLs von core, geoapi, processes und catalog zeigt die Web-App eine leere Seite. Ohne die URL des Assistenten blendet sie nur den Assistenten aus.
:::

Layer-Filter stehen in der URL der Kachel- und Objektanfragen an geoapi, wie OGC API Features es vorsieht. Ein Filter mit einem detaillierten Gebiet ergibt URLs von bis zu etwa 60.000 Zeichen. ingress-nginx nimmt standardmäßig Anfragezeilen bis 8 KB an und beantwortet längere mit 414: Erhöhen Sie das in der ConfigMap des Controllers mit `large-client-header-buffers: "4 64k"`. Jeder andere Proxy vor geoapi braucht denselben Spielraum.

### Objektspeicher {#storage}

Beschreiben Sie Ihren S3-Speicher einmal in `global.s3`: den Bucket für Uploads, Anbieter, Endpunkt, Region, ob der Speicher Pfad-URLs (path style) braucht, und ein Secret mit dem Zugangsschlüssel-Paar (`global.s3.existingSecret`). core, geoapi, processes und die Analyse-Worker (siehe unten) erhalten alle diese Einstellungen.

Hochgeladene Bilder, etwa Vorschaubilder von Projekten und Datensätzen, Profilbilder und Bilder in Dashboards, liegen in einem zweiten Bucket desselben Speichers (`global.s3.assets.bucket`). Browser laden sie direkt aus diesem Bucket; machen Sie ihn deshalb öffentlich lesbar und tragen Sie seine öffentliche URL in `global.s3.assets.publicUrl` ein. Außerhalb von AWS ist die URL Pflicht. GOATs eigene Grafiken liefert die Web-App selbst aus; sie brauchen beides nicht.

Erlaubt Ihr Speicher keinen öffentlich lesbaren Bucket, setzen Sie stattdessen `global.s3.assets.servedByCore: true` (`ASSETS_SERVED_BY_CORE`). GOAT legt die Bilder dann im Upload-Bucket unter `assets/` ab, und core liefert sie über seine API aus; Sie brauchen dann weder einen Assets-Bucket noch eine öffentliche URL. Core muss dafür GOAT v3.0.9 oder neuer ausführen, also neuer als die Vorgabe des Charts: Setzen Sie `core.image.tag`. Die Bildlinks zeigen auf die API von core unter dem Host der Web-App; hat core einen eigenen Host, setzen Sie `global.s3.assets.publicUrl` auf `<öffentliche URL von core>/api/v2/asset/file`.

Projektexporte und -importe nehmen hochgeladene Symbole und Bilder über die API von core mit, nie über den Speicher der Bilder: Der Tools-Worker lädt jedes Bild über seinen Link, er muss also core erreichen (das Chart setzt `CORE_URL` in processes auf den Service von core; läuft core woanders, `processes.config.CORE_URL` setzen) und die öffentliche Adresse der Bilder.

Ohne eigenen Speicher setzen Sie `garage.enabled: true`: Das Chart betreibt dann ein Garage mit einem Knoten, wie das Docker-Compose-Paket, legt beide Buckets und ein Schlüsselpaar an und füllt `global.s3` dafür aus. Browser erreichen es über den Host der Web-App, Uploads unter `/<bucket>` und Bilder unter `/<assets bucket>`; `garage.ingress.enabled: true` richtet beide Routen für ingress-nginx ein. Mit einem anderen Ingress-Controller richten Sie sie selbst ein (siehe README des Charts). Es ist ein einzelner Knoten ohne Replikation: Sichern Sie sein Datenvolume.

### Anmeldung {#auth}

Die Anmeldung ist standardmäßig **aus** (`global.auth.enabled: false`): Alle Dienste handeln dann als ein Standardbenutzer, stellen Sie eine solche Installation also hinter Ihre eigene Zugriffskontrolle. Um die Anmeldung einzuschalten, setzen Sie `global.auth.enabled: true` und `global.auth.existingSecret` auf ein Secret mit den Schlüsseln `server-url`, `realm`, `client-id`, `client-secret` und `nextauth-secret`. Ein Secret versorgt alle sechs Dienste.

Verwenden andere Anwendungen denselben Realm, bestehen deren Tokens ebenfalls die Signaturprüfung von GOAT. Setzen Sie `global.auth.allowedClients` auf die Clients, deren Tokens GOAT annimmt, zum Beispiel `[goat-web]`; core, geoapi, processes, catalog und der Assistent beantworten dann ein Token jedes anderen Clients mit `401`. Die Liste muss den Client von GOAT selbst enthalten (`client-id` im Secret): Die Web-App meldet Benutzer mit ihm an, und der Druck-Worker und die Dienste reichen diese Tokens weiter. Ohne ihn startet core nicht. Die Liste prüft, welcher Client ein Token ausgestellt hat, nicht, wer der Benutzer ist: Dürfen nur bestimmte Benutzer GOAT verwenden, setzen Sie das am Client von GOAT für jeden Ablauf durch, den er erlaubt, oder schalten Sie seine *Direct access grants* aus. Siehe [Ein Realm, den sich GOAT mit anderen Anwendungen teilt](./docker_compose/external_services.md#keycloak-shared-realm).

### E-Mail und Einladungen {#email}

- **`email`** legt den SMTP-Server fest, über den core Einladungen verschickt, mit dem Passwort aus einem Secret (`email.existingSecret`). Die Links in diesen E-Mails entstehen aus den öffentlichen URLs von Web-App und API.
- **Keycloak** verschickt seine eigenen E-Mails, etwa zum Zurücksetzen des Passworts, mit den SMTP-Einstellungen seines Realms. Tragen Sie dort denselben Server ein.
- **`global.auth.provisionInvitedUsers: true`** lässt eine Einladung das Keycloak-Konto anlegen, und Keycloak schickt einen Link zum Setzen des Passworts. Nutzen Sie es, wenn Ihr Realm keine Selbstregistrierung erlaubt. Der Keycloak-Client von core braucht dann die realm-management-Rollen `view-users` und `manage-users`.
- **`global.auth.allowOrganizationCreation: false`** lässt nur Konten mit der Keycloak-Realm-Rolle `superuser` Organisationen anlegen; alle anderen sehen <code>Warten auf eine Einladung</code>, bis sie eingeladen werden. So richtet niemand, der sich vor seiner Einladung anmeldet, eine eigene Organisation ein, nach der er nicht mehr eingeladen werden könnte. Richten Sie Ihre Organisation ein oder geben Sie einem Konto diese Rolle, bevor Sie es abschalten. Ein Superuser kann eine Organisation mit höchstens einem Mitglied und ohne Inhalt mit `DELETE /api/v2/organizations/{organization_id}/permanent` endgültig löschen, damit ihr Mitglied eingeladen werden kann; ist die Abrechnung über Stripe eingeschaltet, kündigen Sie den Stripe-Kunden aus `stripe_id` in der Antwort in Stripe.
- **`global.caBundle`** nennt eine ConfigMap oder ein Secret mit dem Zertifikat einer eigenen CA, für ein SMTP-Relay, ein Keycloak, die Dienste gespeicherter Verbindungen, Seiten, die der Druck-Worker öffnet, oder Hosts von Rasterdateien und S3, deren Zertifikat von einer privaten CA stammt. Das Chart bindet es in core, die Web-App, geoapi (für gespeicherte Verbindungen), den Assistenten und die Worker `print`, `tools`, `workflows` und `maintenance` ein. geoapi und processes lesen Rasterdateien mit GDAL und S3 mit boto3, die einer einzigen CA-Datei statt dem Zertifikatsspeicher des Systems vertrauen: Ein Init-Container schreibt die öffentlichen CAs und Ihre in eine Datei, und das Chart setzt `GDAL_CURL_CA_BUNDLE` und `AWS_CA_BUNDLE` darauf.

### Support-Tickets {#support}

Optional und **standardmäßig aus**. Support-Tickets reichen Problemmeldungen Ihrer Benutzer an einen Odoo-Helpdesk weiter. Der Block `odoo` enthält die Verbindung (`odoo.url`, `odoo.db`), `odoo.support` das Helpdesk-Team (`odoo.support.teamId`) und den API-Schlüssel aus einem Secret (`odoo.support.existingSecret`). Die Tickets sind nur eingeschaltet, wenn all das gesetzt ist. Den Schlüssel stellt Plan4Better für sein eigenes Odoo aus; lassen Sie den Block auf Ihrer eigenen Installation leer, es sei denn, Sie haben einen erhalten.

Ohne Tickets öffnen *Problem melden* und der Link *Feedback* des KI-Assistenten eine E-Mail an die Adresse in `web.supportEmail`; sie steht auch in der Meldung, wenn der Support vorübergehend nicht erreichbar ist. Standard ist `support@plan4better.de`; tragen Sie für eine White-Label-Installation Ihre eigene Adresse ein.

Nachrichten zu einem Ticket können Anhänge von bis zu 55 MiB in einer Anfrage enthalten. Das Ingress vor core muss für `/api/v2/support` Anfragekörper von mindestens 56 MB annehmen und großzügige Lese-Timeouts erlauben. ingress-nginx begrenzt Anfragekörper standardmäßig auf 1 MB; erhöhen Sie das mit `nginx.ingress.kubernetes.io/proxy-body-size: "56m"` und `proxy-read-timeout` in `core.ingress.annotations`.

### OpenStreetMap und Overture Maps {#open-data-mirror}

Optional. Die Bereiche OpenStreetMap und Overture Maps unter *Layer hinzufügen › Daten abrufen / verbinden* lesen aus einem Spiegel beider Datensätze, den eine eigene Pipeline im Katalog-Bucket unter `mirror/osm` und `mirror/overture` ablegt; er gehört nicht zum Chart. Das Chart gibt `catalog.s3` an processes und die Worker `tools`, `workflows`, `maintenance` und `print` weiter, mehr ist nicht einzustellen. Ohne `catalog.s3.bucket` finden die beiden Bereiche keine Daten; siehe [OpenStreetMap und Overture Maps](./docker_compose/external_services.md#open-data-mirror).

### Analyse-Worker {#workers}

Der Standard-Worker von Windmill übernimmt nur kleine Jobs. **Analyse-Werkzeuge, Datensatz-Importe und Workflows benötigen die Worker `tools` und `workflows`, der PDF-Druck benötigt den Worker `print`.** Alle drei sind standardmäßig aus. So nutzen Sie sie:

- Schalten Sie sie mit `windmill.workers.tools.enabled`, `windmill.workers.workflows.enabled` und `windmill.workers.print.enabled` ein.
- GOATs geplante Aufgaben (die Synchronisierung von Katalog, Geoip und Basisdaten, Rollups und Aufräumarbeiten) laufen auf dem Worker `maintenance`. Er kommt mit dem Worker `tools` (`windmill.workers.maintenance.enabled: null`); setzen Sie ihn nur dann auf `false`, wenn ein anderer Worker den Tag `maintenance` bedient, sonst warten die Aufgaben in der Warteschlange von Windmill.
- Die Worker `tools`, `workflows` und `maintenance` sind an Nodes mit dem Label `node.kubernetes.io/server-usage: geodata` und der Toleration `geodata=true:NoSchedule` gebunden. Bereiten Sie solche Nodes vor oder überschreiben Sie `nodeSelector` und `tolerations` für diese Worker. Andernfalls bleiben ihre Pods im Zustand `Pending`, und `helm install --wait` läuft in den Timeout.
- Das Chart gibt diesen Workern, was GOATs Jobs brauchen: die GOAT-Datenbank, den S3-Speicher, den Katalog-Bucket (mit dem Spiegel von OpenStreetMap und Overture), den Ort auf dem gemeinsamen Daten-Volume, an dem die Kopien hinzugefügter Katalog-Datensätze und ihre Kacheln liegen (`catalog.layersDir`, `catalog.tilesDir`; geoapi, processes und core lesen sie am selben Ort), die Adresse der Web-App für den Druck und, bei eingeschalteter Anmeldung, den Keycloak-Client, mit dem sich der Druck-Worker anmeldet. Der Worker `tools` erhält kein Datenbankpasswort und keinen Keycloak-Client: Jeder Job bringt seine eigene Anmeldung mit. Die Worker `tools` und `workflows` erhalten `PROCESSES_INTERNAL_URL`, den Service von processes, bei dem ein Job seine Zugangsdaten abholt und ein Workflow seine Schritte startet. Windmill reicht nur die Variablen an die Jobs weiter, die in `WHITELIST_ENVS` stehen; das Chart stellt diese Liste zusammen, einschließlich jeder Variable, die Sie in `config` oder `extraEnv` eines Workers ergänzen.
- Schalten Sie `windmill.scriptSync.enabled` ein, um GOATs Analyse-Werkzeuge und Aufgaben nach der Installation in Windmill zu registrieren. Die Einstellung ist standardmäßig aus.
- Jeder Windmill-Container hält höchstens wenige Verbindungen zu seiner Datenbank: der Server 10 und jeder Worker 3 (`windmill.server.config.DATABASE_CONNECTIONS`, `windmill.workers.databaseConnections`). Ein Update auf ein GOAT-Release mit neuerem Windmill migriert die Windmill-Datenbank beim Start, und zwar nur vorwärts: Sichern Sie sie vorher.

- Kein Worker-Pod bindet ein Service-Account-Token ein (`automountServiceAccountToken: false`): Die Worker brauchen keine Kubernetes-API.

### Jobs und ihre Zugangsdaten {#job-credentials}

Ein Analyse-Job verwendet nicht die Datenbankanmeldung des Workers. Startet processes einen Job, legt es eine Datenbankanmeldung nur für diesen Job an (Mitglied der Rolle `goat_job` mit nur dem, was Analysen brauchen, gültig bis zum Zeitlimit des Jobs) und versiegelt sie zusammen mit der Anmeldung einer gespeicherten Verbindung, die der Job braucht, in einer Freigabe. Der Job holt die Freigabe einmal unter `PROCESSES_INTERNAL_URL` ab; processes löscht abgelaufene Anmeldungen. Die Analyse-Worker behalten vorerst die S3-Schlüsselpaare.

| Value | Einstellung | Bedeutung |
|---|---|---|
| `processes.jobCredentials.roleAdmin.user` | `JOB_ROLE_ADMIN_USER` | Die Anmeldung, die die Job-Anmeldungen anlegt und löscht, standardmäßig `goat_job_admin`. Sie braucht `CREATEROLE` und sonst nichts. |
| `processes.jobCredentials.roleAdmin.existingSecret`, `.existingSecretKey` | `JOB_ROLE_ADMIN_PASSWORD` | Ihr Passwort. Mit dem mitgelieferten PostgreSQL erzeugt das Chart es (Secret `<fullname>-pg-job-admin`, `goat-pg-job-admin` für ein Release namens `goat`, bleibt bei Updates erhalten); mit einem externen ist es Pflicht. |
| `processes.jobCredentials.storageIssuer.type`, `.adminUrl`, `.existingSecret`, `.existingSecretKey` | `JOB_STORAGE_ISSUER`, `JOB_STORAGE_ADMIN_URL`, `JOB_STORAGE_ADMIN_TOKEN` | Wo processes künftig eigene Speicherschlüssel für jeden Job anlegt. Noch nicht verwendet. Mit `garage.enabled` zeigen leere Werte auf das mitgelieferte Garage. |
| (setzt das Chart) | `PROCESSES_INTERNAL_URL` | Der Service von processes, für die Worker `tools` und `workflows` |

**Mitgeliefertes PostgreSQL.** Der Cluster legt `goat_job_admin` beim ersten Start an. Ein Cluster, den eine frühere Chart-Version angelegt hat, hat ihn nicht, und Analyse-Jobs schlagen fehl, bis er existiert: Führen Sie nach dem Update einmal diese Befehle aus (`helm upgrade` gibt sie mit Ihren Namen aus; ein erneuter Lauf schadet nicht). Der Neustart ist nötig: processes legt die Rolle `goat_job` an und gibt ihr ihre Rechte nur bei einem Start, der `goat_job_admin` vorfindet.

```bash
kubectl -n goat get secret goat-pg-job-admin -o jsonpath='{.data.sql}' | base64 -d \
  | kubectl -n goat exec -i goat-pg-1 -c postgres -- psql -v ON_ERROR_STOP=1 -d postgres
kubectl -n goat rollout restart deploy/goat-processes
```

Ist dieses Secret verloren gegangen, erzeugt das Chart ein neues Passwort: Führen Sie dieselben zwei Befehle aus; das `ALTER ROLE` in seinem SQL setzt das Passwort der Rolle auf das neue. Bei einer Neuinstallation kann die Migration von core nach dem ersten Start von processes laufen, bevor die Funktion existiert, die den Job-Anmeldungen ihre Rechte gibt; der Windmill-Bootstrap startet processes danach einmal neu. Ohne diesen Bootstrap führen Sie, wenn processes `goat_job_grants() failed` gemeldet hat, einmal das `rollout restart` aus.

Deklarieren Sie `goat_job_admin` oder `goat_job` nie als verwaltete Rollen eines CloudNativePG-Clusters (`managed.roles`): Der Operator entzieht jeder verwalteten Rolle alle Mitgliedschaften, die sie nicht auflistet, und `goat_job_admin` braucht seine Mitgliedschaften in `goat_job` und in jeder Job-Anmeldung, um sie anzulegen und zu löschen. Rendert Argo CD oder `helm template` das Chart, ändert sich das erzeugte Passwort bei jedem Rendern: Setzen Sie `roleAdmin.existingSecret` auf ein eigenes Secret mit den Schlüsseln `password` und `sql`, in der Form des Secrets des Charts.

**Hat etwas anderes als processes `goat_job` angelegt**, meldet processes `goat_job_admin does not hold ADMIN on the goat_job role`; führen Sie als Superuser `GRANT goat_job TO goat_job_admin WITH ADMIN OPTION;` aus. processes muss sich als Eigentümer der Datenbank von GOAT anmelden, wie die Migrationen.

**Interne Routen.** Die Routen `/internal/` von processes sind für Windmill-Jobs im Cluster bestimmt. Das Chart lehnt einen Pfad in `processes.ingress` ab, der sie erreichen würde (`/` als Präfix, `/internal`, ein Pfad vom Typ `ImplementationSpecific`, der ein einfaches Textpräfix von `/internal/` ist, etwa `/int`, das Präfix aus `ROOT_PATH` als Ganzes), ebenso Pfade als reguläre Ausdrücke. Die Prüfung sieht nur die Pfade, keine Annotation, die vor processes ein Präfix entfernt; leiten Sie deshalb nie ein entferntes Präfix als Ganzes an processes weiter: Listen Sie die öffentlichen Routen einzeln auf, etwa `/` als `Exact` und `/processes`, `/jobs`, `/workflows`, `/pt-network`, `/conformance`, `/api`, `/docs` als `Prefix`. Ein eigenes Gateway vor processes muss `/internal/` ebenfalls sperren.

### Die Abschottung des Tools-Workers {#sandbox}

Windmill kann jeden Analyse-Job abgeschottet ausführen (nsjail), sodass ein Job weder die Einstellungen des Workers noch die Dateien des Pods oder eines früheren Jobs lesen kann. Das ist standardmäßig aus: Jeder GOAT-Worker setzt `DISABLE_NSJAIL: "true"`. `windmill.workers.tools.sandbox.enabled: true` schaltet es für den Worker `tools` ein und gibt seinem Container, was die Abschottung braucht:

| Einstellung | Warum |
|---|---|
| `capabilities.add: [SYS_ADMIN]` | um die Namespaces und Mounts der Abschottung anzulegen |
| `seccompProfile: Unconfined` | das Standardprofil verweigert die Mounts, die die Abschottung braucht |
| `appArmorProfile: Unconfined` | das Standardprofil von AppArmor verweigert sie ebenfalls; Kubernetes 1.30 oder neuer, auf Nodes ohne AppArmor wirkungslos |
| `DISABLE_NSJAIL: "false"`, `DISABLE_NUSER: "true"` | die Abschottung ohne User-Namespace, den Pods nicht einrichten können |
| `ADDITIONAL_PYTHON_PATHS: /venv:/python` | Windmill macht die Python-Pakete des Images in der Abschottung lesbar; ohne sie startet kein GOAT-Job |
| `NSJAIL_RW_BINDS: /app/data` | das gemeinsame Daten-Volume, in der Abschottung beschreibbar (nur mit `data.enabled` oder der eigenen `persistence` des Workers) |
| Pod `seLinuxOptions.level: "s0"` | verhindert, dass das gemeinsame Volume neu gelabelt wird |

Auf Nodes mit erzwungenem SELinux braucht der Worker zusätzlich einen SELinux-Typ, der mounten darf: `windmill.workers.tools.sandbox.seLinuxType`, etwa `container_engine_t` oder das nicht eingeschränkte `spc_t`. Standardmäßig ist er nicht gesetzt, weil der richtige Typ von Ihren Nodes abhängt: Führen Sie die Prüfung in [`ci/sandbox-probe-job.yaml`](https://github.com/plan4better/goat/blob/main/deploy/helm/goat/ci/sandbox-probe-job.yaml) aus und setzen Sie den engsten Typ, mit dem sie besteht. Die Prüfung führt zwei Jobs auf dem Worker `tools` aus und schlägt fehl, wenn ein Job die Einstellungen des Workers, die Dateien eines früheren Jobs oder das Service-Account-Token des Pods sehen kann. Ein abgeschotteter Job behält keine Capabilities; der Container des Workers selbst ist weniger eingeschränkt als ein Standard-Pod, das ist der Preis der Abschottung.

### Speicher für mehrere Nodes {#rwx}

Das gemeinsame Daten-Volume verwendet standardmäßig `ReadWriteOnce`, was auf einem einzelnen Node funktioniert. In einem Cluster mit mehreren Nodes setzen Sie `data.accessMode: ReadWriteMany` mit einer RWX-fähigen Storage-Class (`data.storageClassName`) oder stellen mit `data.existingClaim` Ihren eigenen Claim bereit.

Ist dieses Volume ein NFS-Volume und laufen mehrere `geoapi`-Pods, binden Sie es mit der Option `lookupcache=positive` ein (`mountOptions` an der Storage-Class oder am Persistent Volume). Sonst merkt sich NFS bis zu einer Minute lang, dass eine Datei nicht existierte: Ein Pod sieht dann eine Datei, die ein anderer gerade geschrieben hat, noch nicht, und der Explorer schlägt beim ersten Öffnen eines Datenpakets gelegentlich fehl.

geoapi, processes und die Windmill-Worker schreiben alle in dieses Volume, und ein neues RWX-Volume gehört root, deshalb laufen sie als root. Erlaubt Ihr Cluster das nicht, finden Sie die Alternative in der README des Charts („The shared data volume“).

### KI-Assistent {#assistant}

Der Assistent ist standardmäßig an und bleibt verborgen, bis ein Modell eingerichtet ist. Richten Sie GOAT AI, das eingebaute Modell, in `assistant.config` ein (`ASSISTANT_DEFAULT_PROVIDER`, `ASSISTANT_DEFAULT_MODEL` und was der Anbieter braucht), mit dem API-Schlüssel aus einem Secret (`assistant.defaultConnection.existingSecret`), oder lassen Sie Admins der Organisationen eine eigene Verbindung unter <code>Einstellungen</code> → <code>KI</code> anlegen. Dafür muss `assistant.secretsKey.existingSecret` ein Secret mit einem Schlüssel nennen, der deren Zugangsdaten verschlüsselt; das Chart erzeugt ihn nie, weil ein neuer Schlüssel gespeicherte Zugangsdaten unlesbar macht. `ASSISTANT_DEFAULT_HOSTED_IN` in `assistant.config` nennt, wo das Modell von GOAT AI gehostet wird (eine Region wie `EU`); die Details seiner Antworten und die Seite der KI-Einstellungen zeigen sie. `ASSISTANT_DEFAULT_REASONING_EFFORT` (`none`, `minimal`, `low`, `medium` oder `high`) legt fest, wie viel das Modell von GOAT AI vor jedem Schritt nachdenkt, bei einem Endpunkt von OpenAI oder einem OpenAI-kompatiblen; ohne Wert gilt die Voreinstellung des Modells, weniger Aufwand antwortet schneller. Das Lookup-Skript von GOAT AI, ein Werkzeug, das kurze lesende Python-Skripte mit mehreren Abfragen ausführt, bleibt aus, bis `ASSISTANT_SANDBOX_NSJAIL` in `assistant.config` ein nsjail-Programm nennt (bei Bedarf mit `ASSISTANT_SANDBOX_LIBRARY_PATH` und `ASSISTANT_SANDBOX_PYTHON`). Das Chart installiert kein nsjail und setzt keinen Security Context dafür: Das Image des Assistenten muss das Programm enthalten, und der Pod muss User-Namespaces erlauben (mit einem seccomp- und AppArmor-Profil, das nsjail sie anlegen lässt).

Geben Sie dem Assistenten ein Ingress (`assistant.ingress`) oder setzen Sie `web.publicUrls.assistant`. Seine Antworten kommen als Server-Sent Events, das Ingress darf Antworten deshalb nicht puffern (ingress-nginx: `proxy-buffering: "off"`, ein langes `proxy-read-timeout`) und muss GET, POST, PUT, PATCH, DELETE und OPTIONS durchlassen. PDFs und Bilder, die an eine Unterhaltung angehängt werden, kommen in einer Anfrage mit bis zu 50 MiB, das Ingress muss also Anfragen von mindestens 51 MB annehmen (ingress-nginx: `proxy-body-size: "56m"`).

**Angehängte Dateien.** PDFs und Bilder, die an eine Unterhaltung angehängt werden, liest ein abgeschotteter Kindprozess im Pod des Assistenten, nie der Dienst selbst, der die Zugangsdaten hält. Einzurichten ist nichts. Der volle Schutz braucht Linux 6.7 oder neuer auf den Nodes (Landlock mit Netzwerkregeln) und ein seccomp-Profil für den Pod, das die drei Landlock-Systemaufrufe durchlässt, wie es Dockers Standardprofil tut. Auf einem älteren Kernel werden die Dateien weiterhin in einem eigenen Prozess mit Speicher- und Zeitlimits gelesen, und eine Warnung im Log des Assistenten nennt einmal, was fehlt, sobald die erste Datei angehängt wird. Mit vollem Schutz steht dort stattdessen auf Stufe INFO `Attached files are read in a sandbox: Landlock ABI 4, seccomp`. Das Speicherlimit des Assistenten (`assistant.resources`, 2Gi) lässt Platz für zwei solche Leseprozesse mit je bis zu 768 MB; mit einem niedrigeren Limit lassen sich große Dateien nicht lesen.

**Anmeldung.** Der Assistent verwendet den Keycloak-Client der Web-App: Mit eingeschalteter Anmeldung erneuert er die Anmeldung langer Antworten mit diesem Client, weil nur der Client, der ein Refresh-Token ausgestellt hat, es erneuern kann. Er liest den Client aus `global.auth.existingSecret`; bei eingeschalteter Anmeldung ohne Secret nimmt er den Client aus derselben Quelle wie die Web-App. Hat die Web-App einen eigenen Client (`web.auth`), setzen Sie `assistant.auth` genauso. Im Realm muss **Revoke Refresh Token** in diesem Standardmodus ausgeschaltet sein. Mit Keycloak 26.2 oder neuer können Sie stattdessen Token Exchange verwenden (`ASSISTANT_TOKEN_EXCHANGE_ENABLED`), das diese Einstellung nicht voraussetzt: Schalten Sie am eigenen Client des Assistenten **Allow refresh token in Standard Token Exchange** ein und fügen Sie am Client der Web-App einen Audience-Mapper dafür hinzu.

**Browser-Origin (CORS).** Der Assistent akzeptiert Browser-Anfragen von der öffentlichen URL der Web-App. Setzen Sie bei einem Aufbau über mehrere Origins `assistant.config.ASSISTANT_CORS_ORIGINS` oder die öffentliche URL der Web-App (`web.auth.publicUrl` oder ein Ingress für `web`); sonst gilt standardmäßig localhost als Origin, und die NOTES des Charts warnen.

**MCP-Endpunkt.** Externe Agenten erreichen ihn unter `<Adresse des Assistenten>/mcp`; der Katalog bietet `/mcp` nicht mehr an. Er beantwortet nur Anfragen für bekannte Hostnamen. `assistant.config.ASSISTANT_MCP_ALLOWED_HOSTS` enthält standardmäßig die Hosts von `assistant.ingress`, jeweils ohne und mit `:*`. Ohne Ingress-Host ist der Wert `["*"]`, was die Host-Prüfung ausschaltet: Setzen Sie ihn hinter einem eigenen Gateway auf den Host dieses Gateways. `assistant.mcp.auditRetentionDays` legt fest, wie lange die Aufzeichnungen der MCP-Werkzeugaufrufe aufbewahrt werden.

**Firmen-CA.** Mit gesetztem `global.caBundle` vertraut der Assistent dieser CA zusätzlich zu den öffentlichen CAs, für Modellserver, die Dienste von GOAT und Keycloak. `SSL_CERT_FILE` ist nicht nötig. Nehmen Sie `Authorization` nie in `OTEL_INSTRUMENTATION_HTTP_CAPTURE_HEADERS_SERVER_REQUEST` auf: Sonst landen die Anmelde-Tokens in Ihren Traces.

**Datenbank.** Der Assistent verbindet sich als Datenbankbenutzer von GOAT, dem die Datenbank gehört. Eine eigene Rolle braucht die Rechte aus `apps/assistant/sql/grants.sql`, weil die Berechtigungsprüfungen von GOAT mit den Rechten des Aufrufers laufen; `python -m assistant.dbcheck` im Pod des Assistenten gibt `ok` aus oder nennt, was fehlt. Bei einer ersten Installation läuft die Prüfung beim Start des Assistenten, bevor die Datenbankmigration sein Schema angelegt hat. Die Readiness-Probe prüft nur die Datenbankverbindung und Redis, der Pod ist also bereit, aber jede Anfrage an Unterhaltungen schlägt fehl, bis die Migration gelaufen ist, und das Start-Log sowie jeder Hintergrunddurchlauf nennen das fehlende Schema. Das ist während der Installation erwartet. Prüfen Sie danach erneut mit `dbcheck`.

**Probes und Last.** Die Readiness-Probe ist `/readyz` (Datenbank und Redis sind erreichbar), die Liveness-Probe ist `/healthz`. Die Liste der Unterhaltungen prüft den Zugriff mit `customer.can` einmal pro gelisteter Zeile, bis zu 200 Zeilen pro Anfrage: Berücksichtigen Sie das in Lasttests und bei der Dimensionierung der Datenbank.

## Quellen der 3D-Ansicht {#map-3d}

Die 3D-Ansicht der Karte lädt Gelände und 3D-Gebäude von Kachelservern außerhalb Ihres Clusters: `map.terrainTilesUrl` (Höhenkacheln, standardmäßig der öffentliche Server von Mapterhorn) und `map.buildingsTilesUrl` (ein Vektor-TileJSON für Gebäude auf Grundkarten ohne eigene, standardmäßig OpenFreeMap). Das Chart gibt jeden Wert an die Web-App (`NEXT_PUBLIC_TERRAIN_TILES_URL`, `NEXT_PUBLIC_BUILDINGS_TILES_URL`) und an core (`TERRAIN_TILES_URL`, `BUILDINGS_TILES_URL`). Die Browser der Betrachter fragen die Kacheln direkt an, diese Anbieter sehen also ihre IP-Adressen. Setzen Sie einen Wert auf Ihre eigene Kopie oder auf `""`, um die Funktion auszuschalten. Was jede Quelle ist, der Datenschutzhinweis und wie Sie das Gelände selbst bereitstellen: [Quellen der 3D-Ansicht](./docker_compose/external_services.md#map-3d).

## Updates {#upgrade}

`helm upgrade` führt die Datenbankmigrationen im Migrations-Hook von core aus, bevor die neuen Pods starten; das Chart-README nennt, was jede Chart-Version ändert. Das Release, das GOAT Style einführt, die neuen Layer-Stile, wandelt in diesem Hook jeden gespeicherten Stil um (zehntausende Stile dauern etwa eine Minute) und behält die alten Stile für ein Release. Sichern Sie die Datenbank vor dem Update: Zurückgehen heißt, diese Sicherung wiederherzustellen, und Änderungen an Stilen nach dem Update gehen dabei verloren. Die Vorschaubilder der Karten werden einmal neu gezeichnet. Ein veröffentlichtes Projekt, dessen Layer nach der letzten Veröffentlichung umgestaltet wurden, führt diese Layer als unveröffentlichte Änderungen: Sie waren nie veröffentlicht, und die öffentliche Karte bleibt, wie sie ist, bis Sie erneut veröffentlichen. Ein Projekt, das während des Updates veröffentlicht wurde, zeigt auf seiner öffentlichen Seite keine Layer, bis es erneut veröffentlicht wird.

Ab diesem Release speichert GOAT die Ausdehnung eines Raster-Layers, der aus einer COG-Datei hinzugefügt wird, damit „Auf Layer zoomen“ und die Kartenvorschau ihn finden. Layer, die vorher hinzugefügt wurden, haben keine. Sobald das neue Release läuft, ergänzen Sie sie einmal (der Befehl ändert nur Layer ohne Ausdehnung, ein erneuter Lauf schadet also nicht; `--dry-run` zeigt, was er speichern würde):

```bash
kubectl -n goat exec deploy/goat-geoapi -- python -m geoapi.scripts.backfill_raster_extents
```

Dasselbe Release kachelt Punkt-Layer nach einem neuen Rezept. Führen Sie in Windmill einmal den Task `f/goat/tasks/sync_pmtiles` mit ausgeschaltetem `force` aus (er läuft auf dem `tools`-Worker): Er baut die Kacheln vorhandener Punkt-Layer neu und lässt Layer mit aktuellen Kacheln unverändert.

Bitten Sie die Nutzer, GOAT-Tabs neu zu laden, die während des Updates offen waren: Ein Tab, in dem noch die alte Version läuft, sendet Stile auf dem alten Weg, und core lehnt dieses Speichern ab (422), bis der Tab neu geladen wird. API-Skripte, die beim Ändern eines Layers, eines Projekt-Layers oder einer Layer-Gruppe noch `properties` senden, erhalten dieselbe Antwort mit einem Hinweis auf die Stil-Routen.

Das Update wandelt außerdem gespeicherte Filter mit einer Verneinung („ist nicht“, „ist keiner von“, „enthält nicht den Text“ und die verneinten Datumsbedingungen) in die Form um, die das Filter-Panel jetzt schreibt: Sie behalten die Features ohne Wert, eine Karte mit einem solchen Filter kann also mehr Features zeigen als zuvor.

Die Migration schreibt zuerst die neuen Spalten fest und wandelt danach die Stile um, während die laufende Version weiter antwortet. Hält eine lang laufende Transaktion eine der Tabellen, bricht die Migration nach wenigen Sekunden mit einem Lock-Timeout ab und ändert nichts weiter: Führen Sie das Update dann erneut aus (`helm upgrade` erneut ausführen).

Das Release, das Analyse-Jobs eigene Datenbankanmeldungen gibt, braucht PostgreSQL 16 oder neuer. Mit einem externen PostgreSQL und dem Worker `tools` verweigert das Chart das Update, bis Sie `goat_job_admin` angelegt und `processes.jobCredentials.roleAdmin.existingSecret` gesetzt haben; mit dem mitgelieferten führen Sie nach dem Update einmal die zwei Befehle unter [Jobs und ihre Zugangsdaten](#job-credentials) aus (Rolle anlegen, processes neu starten). Ein `processes.ingress` mit `/` als Präfix bricht das Update jetzt beim Rendern ab: Listen Sie vorher die öffentlichen Routen auf. Geplante Aufgaben wechseln auf den Worker `maintenance`, der mit dem Worker `tools` kommt.

Das Release, das gespeicherte Verbindungen einführt, verknüpft im Migrations-Hook von core jeden Layer, der aus einem externen Dienst gezeichnet wird, mit einer Verbindung; die Layer werden genau wie zuvor gezeichnet. Der Hook erhält die Speicheradressen von core (`global.s3` und die Adresse der Assets, ohne das Schlüsselpaar), um GOATs eigene Dateien von externen zu unterscheiden. Ein Assistent, der unter einer eigenen Datenbankrolle läuft, braucht nach diesem Update einen erneuten Lauf von `apps/assistant/sql/grants.sql`: Die Berechtigungsprüfungen von GOAT lesen jetzt auch `customer.connection`, und ohne dieses Recht schlagen sie mitten in einer Unterhaltung fehl. `python -m assistant.dbcheck` im Pod des Assistenten meldet das fehlende Recht.

## Weiterführende Informationen {#further-reading}

Die [README des Charts](https://github.com/plan4better/goat/tree/main/deploy/helm/goat) behandelt die Details: die Installation auf einem frischen Cluster, die Einrichtung eines externen PostgreSQL, die Rangfolge der Authentifizierungseinstellungen, das gemeinsame Daten-Volume, die Region, in der neue Projekte öffnen (`DEFAULT_PROJECT_VIEW_STATE`), Schema-Migrationen und die Upgrade-Hinweise zwischen den Chart-Versionen.
