{{/*
──── Object storage (global.s3) ─────────────────────────────────────────────
The S3 store GOAT keeps uploads in, and core's assets bucket. Nothing is
rendered until `global.s3.bucket` is set (or garage.enabled, see _garage.tpl). Each service gets it as env
entries; a variable the service sets itself in `<svc>.config` or
`<svc>.extraEnv` wins and is rendered nowhere else.
*/}}
{{- define "goat.s3.enabled" -}}
{{- if (include "goat.s3.settings" . | fromYaml).bucket -}}true{{- end -}}
{{- end }}

{{/*
S3 env entries (a YAML list, indent with nindent). Params: root, values
(the service's values block), assets (true for core: its assets bucket and
the AWS_* key pair it uses for it), noKeys (optional, true leaves out the
key pairs from the Secret: core's migrate hook reads no file, and a
pre-upgrade hook must not wait for a Secret the same upgrade creates, like
Garage's generated one).
*/}}
{{- define "goat.s3.env" -}}
{{- $s3 := include "goat.s3.settings" .root | fromYaml -}}
{{- if $s3.bucket -}}
{{- $v := .values -}}
{{- $pathStyle := ternary "true" "false" (eq (toString $s3.forcePathStyle) "true") -}}
{{- $plain := list (list "S3_BUCKET_NAME" $s3.bucket) (list "S3_PROVIDER" $s3.provider) (list "S3_ENDPOINT_URL" $s3.endpointUrl) (list "S3_PUBLIC_ENDPOINT_URL" $s3.publicEndpointUrl) (list "S3_REGION" $s3.region) (list "S3_FORCE_PATH_STYLE" $pathStyle) (list "AWS_REQUEST_CHECKSUM_CALCULATION" "when_required") (list "AWS_RESPONSE_CHECKSUM_VALIDATION" "when_required") -}}
{{- $keys := $s3.existingSecretKeys | default dict -}}
{{- $idKey := $keys.accessKeyId | default "access-key-id" -}}
{{- $secretKey := $keys.secretAccessKey | default "secret-access-key" -}}
{{- $fromSecret := list (list "S3_ACCESS_KEY_ID" $idKey) (list "S3_SECRET_ACCESS_KEY" $secretKey) -}}
{{- if .assets -}}
{{- $a := $s3.assets | default dict -}}
{{- if $a.servedByCore -}}
{{- /* Assets in the data bucket, served by core: no assets bucket or keys. */ -}}
{{- $plain = concat $plain (list (list "ASSETS_SERVED_BY_CORE" "true") (list "ASSETS_URL" $a.publicUrl)) -}}
{{- else -}}
{{- $plain = concat $plain (list (list "AWS_REGION" $s3.region) (list "AWS_S3_ASSETS_BUCKET" $a.bucket) (list "ASSETS_URL" $a.publicUrl) (list "ASSETS_S3_ENDPOINT_URL" $s3.endpointUrl) (list "ASSETS_S3_FORCE_PATH_STYLE" $pathStyle)) -}}
{{- $fromSecret = concat $fromSecret (list (list "AWS_ACCESS_KEY_ID" $idKey) (list "AWS_SECRET_ACCESS_KEY" $secretKey)) -}}
{{- end -}}
{{- end -}}
{{- range $plain -}}
{{- $name := index . 0 -}}
{{- $value := toString (index . 1 | default "") -}}
{{- if and $value (not (include "goat.env.userSet" (dict "values" $v "key" $name))) }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end -}}
{{- end -}}
{{- if and $s3.existingSecret (not .noKeys) -}}
{{- range $fromSecret -}}
{{- if not (include "goat.env.userSet" (dict "values" $v "key" (index . 0))) }}
- name: {{ index . 0 }}
  valueFrom:
    secretKeyRef:
      name: {{ $s3.existingSecret }}
      key: {{ index . 1 }}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
The catalog bucket env (catalog.s3) of processes, which reads the open-data
mirror in it, and of geoapi, which reads catalog items' published tiles and
rasters for previews. Unset values render nothing. Params: root, values (the
service's values block).
*/}}
{{- define "goat.catalogS3.env" -}}
{{- $v := .values -}}
{{- $cat := .root.Values.catalog.s3 | default dict -}}
{{- if $cat.bucket -}}
{{- range list (list "CATALOG_S3_BUCKET" $cat.bucket) (list "CATALOG_S3_ENDPOINT_URL" $cat.endpointUrl) (list "CATALOG_S3_REGION" $cat.region) -}}
{{- $value := toString (index . 1 | default "") -}}
{{- if and $value (not (include "goat.env.userSet" (dict "values" $v "key" (index . 0)))) }}
- name: {{ index . 0 }}
  value: {{ $value | quote }}
{{- end -}}
{{- end -}}
{{- if $cat.existingSecret -}}
{{- range list (list "CATALOG_S3_ACCESS_KEY_ID" $cat.accessKeyIdKey) (list "CATALOG_S3_SECRET_ACCESS_KEY" $cat.secretAccessKeyKey) -}}
{{- if not (include "goat.env.userSet" (dict "values" $v "key" (index . 0))) }}
- name: {{ index . 0 }}
  valueFrom:
    secretKeyRef:
      name: {{ $cat.existingSecret }}
      key: {{ index . 1 }}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end }}

{{/*
──── Windmill workers that run GOAT's jobs (print, tools, workflows, maintenance)
Windmill runs GOAT's tools, imports, workflows, prints and scheduled tasks as
scripts inside these workers, and hands a script only the variables named in
WHITELIST_ENVS. The chart gives each of these workers what goatlib reads:
the GOAT database and DuckLake, S3 (global.s3), the catalog bucket
(catalog.s3), where materialized catalog layers and their PMTiles go
(catalog.layersDir / catalog.tilesDir, the directories geoapi, processes and
core read), the web app the print worker renders (PRINT_BASE_URL) and the
Keycloak client it logs in with (global.auth). A variable set in the
worker's `config` or `extraEnv` wins.

The tools worker holds no database password and no Keycloak client: each
tools job gets its own database login, and a stored sign-in sealed for it,
from the grant processes issues (PROCESSES_INTERNAL_URL, where the job
redeems it). It keeps the database host and user, and the object storage
key pairs, which jobs still use until processes issues storage credentials
per job. It also gets saved connections' private hosts
(CONNECTION_PRIVATE_HOSTS, comma-separated, when set) and the time zone of
schedules set without a browser time zone (TZ, from global.timeZone, when
set), since a copy's refresh job computes its next slot itself; the key that
decrypts sign-ins (CONNECTION_SECRETS_KEY) stays with core, geoapi and
processes.
*/}}

{{/*
The GOAT env entries of one worker. Params: root, values (the worker's
values block), credentials (false for the tools worker: no database
password, no Keycloak client, no print address), connections (true for the
tools worker: CONNECTION_PRIVATE_HOSTS and TZ), processes (true for the tools and
workflows workers: PROCESSES_INTERNAL_URL, the in-cluster processes service,
for grants and child jobs).
*/}}
{{- define "goat.worker.appEnv" -}}
{{- $r := .root -}}
{{- $v := .values -}}
{{- $static := ne (toString .credentials) "false" -}}
{{- $plain := list (list "POSTGRES_SERVER" (include "goat.postgresql.host" $r)) (list "POSTGRES_PORT" (include "goat.postgresql.port" $r)) (list "POSTGRES_DB" (include "goat.postgresql.database" $r)) (list "POSTGRES_TRANSACTION_POOLER" (include "goat.postgresql.transactionPooler" $r)) (list "DUCKLAKE_POSTGRES_SERVER" (include "goat.postgresql.ducklakeHost" $r)) (list "DUCKLAKE_POSTGRES_PORT" (include "goat.postgresql.ducklakePort" $r)) (list "DUCKLAKE_DATA_DIR" $r.Values.ducklakeBootstrap.dataDir) (list "DUCKLAKE_CATALOG_SCHEMA" $r.Values.ducklakeBootstrap.catalogSchema) (list "CATALOG_LAYERS_DIR" $r.Values.catalog.layersDir) (list "CATALOG_TILES_DIR" $r.Values.catalog.tilesDir) -}}
{{- if and $static $r.Values.web.enabled -}}
{{- $plain = append $plain (list "PRINT_BASE_URL" (printf "http://%s" (include "goat.serviceFullname" (dict "context" $r "component" "web")))) -}}
{{- end -}}
{{- if .processes -}}
{{- $plain = append $plain (list "PROCESSES_INTERNAL_URL" (include "goat.processes.url" $r)) -}}
{{- end -}}
{{- $cat := $r.Values.catalog.s3 | default dict -}}
{{- if $cat.bucket -}}
{{- $plain = concat $plain (list (list "CATALOG_S3_BUCKET" $cat.bucket) (list "CATALOG_S3_ENDPOINT_URL" $cat.endpointUrl) (list "CATALOG_S3_REGION" $cat.region)) -}}
{{- end -}}
{{- $conn := $r.Values.connections | default dict -}}
{{- if .connections -}}
{{- $plain = append $plain (list "CONNECTION_PRIVATE_HOSTS" (join "," ($conn.privateHosts | default list))) -}}
{{- $plain = append $plain (list "TZ" $r.Values.global.timeZone) -}}
{{- end -}}
{{- range $plain -}}
{{- $name := index . 0 -}}
{{- $value := toString (index . 1 | default "") -}}
{{- if and $value (not (include "goat.env.userSet" (dict "values" $v "key" $name))) }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end -}}
{{- end -}}
{{- $secrets := list (list "POSTGRES_USER" (include "goat.postgresql.secretName" $r) (include "goat.postgresql.userKey" $r)) -}}
{{- if $static -}}
{{- $secrets = append $secrets (list "POSTGRES_PASSWORD" (include "goat.postgresql.secretName" $r) (include "goat.postgresql.passwordKey" $r)) -}}
{{- end -}}
{{- if and $cat.bucket $cat.existingSecret -}}
{{- $secrets = concat $secrets (list (list "CATALOG_S3_ACCESS_KEY_ID" $cat.existingSecret $cat.accessKeyIdKey) (list "CATALOG_S3_SECRET_ACCESS_KEY" $cat.existingSecret $cat.secretAccessKeyKey)) -}}
{{- end -}}
{{- $auth := dict "values" (dict) "root" $r -}}
{{- if and $static (include "goat.auth.wired" $auth) -}}
{{- $kc := include "goat.auth.secretName" $auth -}}
{{- range $pair := list (list "KEYCLOAK_SERVER_URL" "serverUrl") (list "REALM_NAME" "realm") (list "KEYCLOAK_CLIENT_ID" "clientId") (list "KEYCLOAK_CLIENT_SECRET" "clientSecret") -}}
{{- $secrets = append $secrets (list (index $pair 0) $kc (include "goat.auth.secretKey" (merge (dict "key" (index $pair 1)) $auth))) -}}
{{- end -}}
{{- end -}}
{{- range $secrets -}}
{{- if not (include "goat.env.userSet" (dict "values" $v "key" (index . 0))) }}
- name: {{ index . 0 }}
  valueFrom:
    secretKeyRef:
      name: {{ index . 1 }}
      key: {{ index . 2 }}
{{- end -}}
{{- end -}}
{{- include "goat.s3.env" (dict "root" $r "values" $v "assets" false) -}}
{{- end }}

{{/*
WHITELIST_ENVS of one worker: every variable the chart hands it for GOAT
(goat.worker.appEnv, GOAT_CA_BUNDLE) plus every name in its `config` and
`extraEnv`, less Windmill's own settings. Params: root, values, appEnv (the
rendered goat.worker.appEnv).
*/}}
{{- define "goat.worker.whitelist" -}}
{{- $names := list -}}
{{- range regexFindAll "(?m)^- name: [A-Z0-9_]+" .appEnv -1 -}}
{{- $names = append $names (trimPrefix "- name: " .) -}}
{{- end -}}
{{- range $k, $_ := (.values.config | default dict) -}}
{{- $names = append $names $k -}}
{{- end -}}
{{- range (.values.extraEnv | default list) -}}
{{- if kindIs "map" . -}}{{- $names = append $names (toString .name) -}}{{- end -}}
{{- end -}}
{{- if include "goat.caBundle.enabled" .root -}}
{{- $names = append $names "GOAT_CA_BUNDLE" -}}
{{- end -}}
{{- $windmill := list "MODE" "WORKER_GROUP" "WORKER_TAGS" "WHITELIST_ENVS" "DISABLE_NSJAIL" "DISABLE_NUSER" "ADDITIONAL_PYTHON_PATHS" "NSJAIL_PATH" "NSJAIL_RW_BINDS" "NSJAIL_RLIMIT_AS" "NSJAIL_RLIMIT_CPU" "NSJAIL_RLIMIT_FSIZE" "JOB_DEFAULT_TIMEOUT" "DATABASE_URL" "DATABASE_CONNECTIONS" "_WMILL_DB_USER" "_WMILL_DB_PASSWORD" -}}
{{- $out := list -}}
{{- range ($names | uniq | sortAlpha) -}}
{{- if not (has . $windmill) -}}{{- $out = append $out . -}}{{- end -}}
{{- end -}}
{{- join "," $out -}}
{{- end }}

{{/*
The env entries a GOAT worker gets from the chart: goat.worker.appEnv and,
unless the worker sets it itself, WHITELIST_ENVS. Params: as
goat.worker.appEnv.
*/}}
{{- define "goat.worker.env" -}}
{{- $appEnv := include "goat.worker.appEnv" . -}}
{{- $appEnv -}}
{{- if not (include "goat.env.userSet" (dict "values" .values "key" "WHITELIST_ENVS")) }}
- name: WHITELIST_ENVS
  value: {{ include "goat.worker.whitelist" (dict "root" .root "values" .values "appEnv" $appEnv) | quote }}
{{- end -}}
{{- end }}


{{/*
──── The tools jail (windmill.workers.tools.sandbox) ─────────────────────────
Windmill runs each tools job in nsjail when the worker sets
DISABLE_NSJAIL=false, so a job cannot read the worker's environment, the
pod's files or an earlier job's. Building the jail needs, in the worker
container, SYS_ADMIN (namespaces, mounts), no seccomp filter (the runtime's
default refuses pivot_root and mount) and no AppArmor profile (the default
denies mount propagation changes), and no user namespace inside the jail
(DISABLE_NUSER=true: a fresh /proc cannot be mounted in one in a pod). On
SELinux nodes the container also needs a type that may mount
(sandbox.seLinuxType); the chart names none, the probe on the cluster
decides (README "The tools jail"). Off by default. A value the worker sets
in its own `securityContext` / `podSecurityContext` / `config` wins.
*/}}

{{/* DISABLE_NSJAIL of a GOAT worker's ConfigMap and, with the jail on, what
the jail needs to run GOAT's jobs: DISABLE_NUSER, ADDITIONAL_PYTHON_PATHS
(the image's /venv and /python, which Windmill binds read-only into the
jail) and NSJAIL_RW_BINDS (the data volume, which the image's NSJAIL_PATH
wrapper binds read-write). A key the worker's `config` sets wins. Params:
values (the worker's values block), sandbox (true: the jail is on),
rwBinds (the directories to bind read-write, ":"-separated; may be empty). */}}
{{- define "goat.worker.jailConfig" -}}
{{- $cfg := .values.config | default dict -}}
{{- $on := eq (toString .sandbox) "true" -}}
{{- $out := list (list "DISABLE_NSJAIL" (ternary "false" "true" $on)) -}}
{{- if $on -}}
{{- $out = concat $out (list (list "DISABLE_NUSER" "true") (list "ADDITIONAL_PYTHON_PATHS" "/venv:/python") (list "NSJAIL_RW_BINDS" (toString (.rwBinds | default "")))) -}}
{{- end -}}
{{- range $out -}}
{{- if and (index . 1) (not (hasKey $cfg (index . 0))) }}
{{ index . 0 }}: {{ index . 1 | quote }}
{{- end -}}
{{- end -}}
{{- end }}

{{/* Whether the tools jail is on: "true" or empty. Param: root. */}}
{{- define "goat.tools.sandbox.enabled" -}}
{{- if ((.Values.windmill.workers.tools.sandbox | default dict).enabled) -}}true{{- end -}}
{{- end }}

{{/* The tools worker's pod securityContext as YAML (empty for none):
`podSecurityContext`, over the jail's seLinuxOptions when it is on. */}}
{{- define "goat.tools.podSecurityContext" -}}
{{- $w := .Values.windmill.workers.tools -}}
{{- $out := dict -}}
{{- if include "goat.tools.sandbox.enabled" . -}}
{{- $se := dict "level" "s0" -}}
{{- with $w.sandbox.seLinuxType -}}{{- $_ := set $se "type" . -}}{{- end -}}
{{- $out = dict "seLinuxOptions" $se -}}
{{- end -}}
{{- $out = mergeOverwrite $out (deepCopy ($w.podSecurityContext | default dict)) -}}
{{- if $out -}}{{- toYaml $out -}}{{- end -}}
{{- end }}

{{/* The tools worker container's securityContext as YAML (empty for none):
`securityContext`, over what the jail needs when it is on. */}}
{{- define "goat.tools.securityContext" -}}
{{- $w := .Values.windmill.workers.tools -}}
{{- $out := dict -}}
{{- if include "goat.tools.sandbox.enabled" . -}}
{{- $out = dict "capabilities" (dict "add" (list "SYS_ADMIN")) "seccompProfile" (dict "type" "Unconfined") "appArmorProfile" (dict "type" "Unconfined") -}}
{{- end -}}
{{- $out = mergeOverwrite $out (deepCopy ($w.securityContext | default dict)) -}}
{{- if $out -}}{{- toYaml $out -}}{{- end -}}
{{- end }}

{{/*
Whether the maintenance worker runs: `windmill.workers.maintenance.enabled`,
or with null the tools worker's `enabled`. GOAT's scheduled tasks (syncs,
rollups, cleanups) run on its `maintenance` tag with the static login; they
park while no worker serves the tag. "true" or empty. Param: root.
*/}}
{{- define "goat.windmill.maintenance.enabled" -}}
{{- $m := .Values.windmill.workers.maintenance | default dict -}}
{{- $on := $m.enabled -}}
{{- if kindIs "invalid" $on -}}{{- $on = .Values.windmill.workers.tools.enabled -}}{{- end -}}
{{- if $on -}}true{{- end -}}
{{- end }}
