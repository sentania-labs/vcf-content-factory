# API Map: VCF Services Runtime API (VMSP host), for a platform-health companion pack

Issue: sentania-labs/vcf-content-factory#381. Discovery only, no design.

## Provenance

- **Authored by:** api-cartographer
- **Target instance:** `vcf-lab-services-runtime.int.sentania.net:443` (172.27.8.102), the
  services runtime API host behind the prod Ops adapter instance `VMSP` /
  `vcf-lab-services-runtime.int.sentania.net`. Probed unauthenticated only.
  Static analysis of the stock pak `VMSP-911010025795113.pak` (9.1.1.0100).
- **Last updated:** 2026-12-08
- **Update history:**
  - 2026-12-08 — initial mapping: static analysis of the stock VMSP pak
    (describe.xml, resource-mapping-definitions.xml, adapter jar constants and
    Retrofit annotations), one Suite API GET of the VMSP adapter instances on
    prod, unauthenticated probing of the runtime host, account guidance from the
    VCF 9.1 platform account guide. No authenticated runtime calls: no runtime
    credential was available.
- **Evidence basis:** vendor pak (static), live unauthenticated HTTP probes,
  one live Suite API GET, vendor security guide in `reference/references/`.
- **Notes:**
  - The pak analyzed is **9.1.1.0100 build 25795113**, copied on 2026-11-16 from
    devel_9_1's `/storage/db/casa/pak/dist_pak_files/` to
    `/mnt/holding/vcf-content-factory/evidence/builtin-view-sources/9.1.1-25795063/`
    (sha256 `5309da36…37bffa`, matches `sha256sums.txt`). The issue says the
    stock pack in use is **9.1.2**. The prod node refused SSH on port 22 this
    session, so the prod pak was not compared. Treat every stock-pak fact as
    "true of 9.1.1.0100, re-check on 9.1.2".
  - Jar analysis used `javap` (signatures, constant pool, and `-c` on a few
    methods to read literal constants and which flag value is passed). Nothing
    from the pak was executed. No full decompile.
  - The pak is Broadcom material and stays off the repo. The 1026-row query
    dump is reproducible: parse `VMSP/conf/resource-mapping-definitions.xml`
    inside `VMSP.zip`, walk `ResourceDefinition` (nested) → `MetricGroup` →
    `Metric@vmspMetricKey`.

Tag legend: `[observed 2026-12-08, <how>]`, `[inferred from …]`,
`[claimed by issue, unverified]`, `[unverified]`.

## Connection

- **Host:** `vcf-lab-services-runtime.int.sentania.net`, resolves to
  172.27.8.102 `[observed 2026-12-08, getent]`. It is the `VMSP_API_HOST`
  identifier of the prod adapter instance (id `51dc75c7-8b29-480d-a0c9-b2d5141a4da1`,
  collector 4, interval 5 min, `CLUSTER_TYPE` empty) `[observed 2026-12-08, Suite API GET /api/adapters?adapterKindKey=VMSP]`.
- **A second VMSP instance exists on prod:** `vcf-lab-automation-runtime.int.sentania.net`
  with `CLUSTER_TYPE=Consumption` (the VCF Automation runtime). Both share
  `VCF_UUID ae2bb5c8-…` `[observed 2026-12-08, same GET]`. A companion pack has
  to decide whether it targets one runtime or both.
- **Base URL:** `https://<host>:443` `[observed 2026-12-08]`. The jar's code
  default port is `5480` but `VMSP/conf/vmsp.properties` overrides it to
  `VMSP_HOST_PORT=443` `[observed 2026-12-08, javap constants + properties file]`.
  Port 5480 answers too, with a different API
  (`{"messages":[{"level":"ERROR","id":"com.vmware.vcfms.api.Unauthorized",…}]}`
  on `GET /`) `[observed 2026-12-08, curl]`. Not used by the adapter.
- **Ports:** 443 open, 80 open (301 to https), 5480 open; 6443, 8443, 9090
  closed or filtered from this workstation `[observed 2026-12-08, TCP connect]`.
  The Kubernetes API and Prometheus are not directly reachable, so the
  metrics proxy is the only path.
- **Edge:** responses look like an Envoy/JWT-filter front end: protected paths
  return `401 text/plain` body `Jwt is missing` with
  `www-authenticate: Bearer realm="https://<host><path>"` `[observed 2026-12-08]`;
  unknown paths return `404` with empty body `[observed 2026-12-08]`. Envoy is
  `[inferred from pattern]`.
- **TLS:** TLS 1.3. Leaf `CN=vcf-lab-services-runtime.int.sentania.net`, SAN DNS
  + IP 172.27.8.102, issued by the lab CA `sentania Lab Issuing 2` (root
  `sentania Lab Root 2`), valid 2026-07-08 to 2028-07-08, sha256
  `7F:E6:37:…:79:2F` `[observed 2026-12-08, openssl s_client]`. This is a
  customer-replaced cert in this lab; a default deployment may present a
  VCF-internal CA. The stock adapter builds its own `X509TrustManager` /
  `HostnameVerifier` from the Ops adapter trust (fields in `TokenManager`,
  `VMSPRestClient`) `[observed 2026-12-08, javap]`; a companion pack needs the
  usual Ops certificate-acceptance flow.
- **Cert renewal URL:** the adapter reports
  `https://%s/certificate-management/certificate-bundle` to Ops
  (`getCertificateRenewalUrls`) `[observed 2026-12-08, javap]`. Unauthenticated
  GET returns `200 {"jwt_token": "<RS512 JWT>"}` whose payload holds
  `certificate_chain`, `sub`, `iat`, `exp` `[observed 2026-12-08, curl; values not recorded]`.

### Auth

- **Type:** OAuth2 token endpoint, bearer JWT on every other call.
- **Discovery document:** `GET /api/v1/identity/.well-known/openid-configuration`
  is unauthenticated and returns `[observed 2026-12-08, curl]`:
  - `issuer` = `https://<host>`, `token_endpoint` = `https://<host>/api/v1/identity/token`
  - `jwks_uri` = `https://<host>/api/v1/identity/keys` (returns one Ed25519
    `OKP` key, `alg EdDSA`) `[observed 2026-12-08]`
  - `grant_types_supported`: **`client_credentials`, `password`**
  - `token_endpoint_auth_methods_supported`: `client_secret_basic`
  - `claims_supported`: `jti iss sub aud iat exp acct authorization_details`
  - The root `/.well-known/openid-configuration` is 404.
- **Stock adapter login request** `[observed 2026-12-08, javap: AuthEndpoint annotations, AuthClient, TokenManager, VMSPAdapterConstants]`:
  ```
  POST /api/v1/identity/token
  Content-Type: application/x-www-form-urlencoded      (@FormUrlEncoded)
  Authorization: Basic base64(CLIENT_ID:CLIENT_SECRET) (okhttp3.Credentials.basic)
  body: grant_type=client_credentials
  ```
- **Login response** (Gson model `AuthResponse`, no `@SerializedName`, so field
  names are JSON names) `[observed 2026-12-08, javap]`:
  `{"access_token": string, "token_type": string, "expires_in": long seconds}`.
  Actual lifetime not observed (needs a credential).
- **Token handling** `[observed 2026-12-08, javap -c constants]`:
  `expiryTimeMillis = now + expires_in*1000`; `isExpiringSoon()` compares
  against `now + 300000` (refresh 5 minutes early); "refresh" is a fresh
  `client_credentials` login, there is **no refresh_token**. An okhttp
  `AuthInterceptor` adds `Authorization: Bearer <token>`; a
  `TokenAuthenticator` re-logs in on 401 and gives up after 3 responses.
  Bad credentials surface as "Supplied Credentials are not valid".
- **Unauthenticated error shapes** `[observed 2026-12-08, curl]`:
  - Token, form body `grant_type=client_credentials`, no Authorization:
    `400 application/json {"error":"invalid_request","error_description":"Missing credentials"}`,
    headers `x-ratelimit-limit: 200`, `x-ratelimit-remaining: 199`,
    `x-ratelimit-reset: 0`. The token endpoint is rate limited.
  - Token, no body / wrong content type: `415 {"error":"invalid content type","error_description":"Unsupported Content-Type. Use application/x-www-form-urlencoded"}`.
  - `GET /api/v1/identity/token`: `404 text/plain "404 page not found"`.
  - Metrics, no bearer: `401 text/plain "Jwt is missing"`, `www-authenticate: Bearer realm=…/api/v1/system/metrics`.
- **Logout:** none in the stock client `[observed 2026-12-08, javap: no logout endpoint]`.
- **Credential kind in stock describe.xml** `[observed 2026-12-08, describe.xml]`:
  `VSP_IS_CRED` ("VSP API Credentials") with `CLIENT_ID` (string, required),
  `CLIENT_SECRET` (password, required), `IDP_SERVICE_KEY` (string, required).
  Adapter instance identifiers on `VMSP_CLUSTER`: `VMSP_API_HOST` (required,
  identifying), `CLUSTER_TYPE`, `VCF_UUID`, `VC_UUID`, `SERVICE_KEY` (required,
  non-identifying). Resource string 7 is "System Managed": the stock instance
  and its OAuth client are created by the platform, not typed by a user
  `[inferred from resources.properties + instance naming]`.

## Endpoints

All paths are from Retrofit annotations in the stock jar `[observed 2026-12-08, javap]`.
Only `/api/v1/status` was exercised (unauthenticated).

| Method | Path | Auth | Stock use | Response model |
|---|---|---|---|---|
| POST | `/api/v1/identity/token` | Basic client creds | login | `{access_token, token_type, expires_in}` |
| GET | `/api/v1/status` | **none** | test connection / cluster health | `{"apiReady":true,"clusterHealthy":true}` `[observed 2026-12-08, curl]` |
| GET | `/api/v1/components` | bearer | inventory | `{components:[{id,type,version,name,labels{}}]}` |
| GET | `/api/v1/components/{componentId}/inventory` | bearer | inventory | `{id,type,version,name,labels, services:[{id,name,labels,instances:[{id,name,labels,node:{id,name,type,vm:{moRef,vcId,hostMoRef},status:{addresses[],conditions[]},labels}}]}], volumes:[{id,name,capacity,capacityKey,used,serviceInstance:{id},datastore:{moRef,vcId},labels}]}` |
| GET | `/api/v1/components/{componentId}/inventory/volume-groups` | bearer | inventory | `{volumeGroups:[{groupName,displayName,volumes:[…]}]}` |
| POST | `/api/v1/system/metrics` | bearer | all metrics | see below |
| GET | `/api/v1/tasks/{taskId}` | bearer | NMP auth task | `{id,status}` |
| POST | `/api/v1/components/{componentId}?action=…` | bearer | **mutating**, NMP task configures log authorization on the `vsp` component | out of scope, never call |

Response models are field lists from the Gson classes, so names are exact but
optionality and value formats are `[unverified]`. No OpenAPI/Swagger document
was found at `/openapi.json`, `/swagger.json`, `/api/openapi.json`,
`/api/v1/openapi.json`, `/swagger-ui/`, `/api/docs`, `/docs`; no version
endpoint at `/api/version`, `/api/v1/version`, `/version` (all 404)
`[observed 2026-12-08, curl]`. API version is only the `/api/v1` path prefix.

### POST /api/v1/system/metrics (the one that matters)

- **Request** (Gson `EnrichMetricsRequest`) `[observed 2026-12-08, javap]`:
  ```json
  {"enrich": true,
   "requests": [{"resourceType": "<alias>", "queries": ["<PromQL>", "..."]}]}
  ```
  `Content-Type: application/json`. The stock adapter sends **`enrich: true`**
  (`iconst_1` into `setEnrich`) `[observed 2026-12-08, javap -c MetricCollector]`,
  not `false` as the issue's example shows. One `MetricRequest` per POST.
  The log template "Error occurred while obtaining metric for componentType : X
  for resource kind : Y metricGroupName : Z" suggests one POST per
  (resource kind, metric group) `[inferred from log string]`, which would be on
  the order of 200 POSTs per cycle against 206 metric groups.
- **`resourceType` values** used by stock, from `VMSPAdapterConstants` /
  `VMSPResourceType` and the XML `vmspComponentType` attribute
  `[observed 2026-12-08]`: `component`, `componentService`,
  `componentServiceInstance`, `platformNode`, `servicesPlatformVolume`. The enum
  also defines `platformService`, `servicesPlatformInstance`,
  `platformCluster`, unused by the 9.1.1 mapping file.
- **Response** (Gson `EnrichMetricsResponse`, field names = JSON names)
  `[observed 2026-12-08, javap]`:
  ```json
  {"metrics": [
     {"resourceType": "component",
      "query": "<echo of PromQL>",
      "enrichedMetrics": [
         {"metric": {"__name__": "...", "<label>": "<value>", "...": "..."},
          "value": "<scalar>"}
      ]}
  ]}
  ```
  `value` is a Java `String` parsed with `Double.parseDouble`, with `"NaN"`
  special-cased, so it is a scalar (string or number), **not** the Prometheus
  `[ts, "v"]` pair; there is no timestamp. This is an instant query evaluated
  at request time `[inferred from model shape]`. `metric` is the label map, as
  in Prometheus `/api/v1/query` vector results.
- **What `enrich` does** `[inferred from code + query shapes, unverified live]`:
  the stock collector binds each returned series to a resource by reading
  labels `nodeId`, `volumeId`, `componentId` (fallback `component_id`),
  `componentServiceId`, `componentServiceInstanceId` from `metric`
  (`obtainResourceKeyPair`). Those labels are not produced by the queries
  (most end in `sum by(namespace, pod, node)`), so the server must add them
  by mapping namespace/pod/instance onto its component inventory when
  `enrich=true`. With `enrich=false` the series presumably carry only the raw
  PromQL labels. An authenticated pass must confirm both shapes.
- **Arbitrary queries accepted** `[claimed by issue, unverified]`. Nothing in
  the client restricts the query text; server-side limits (allow-list, max
  series, timeout) are unknown.
- **Range functions in the stock queries** (`avg_over_time(...[15m])`,
  `increase(...[24h])`, subqueries `[6h:]`, `[15m:]`) imply the backend is a
  PromQL engine with at least 24 h of data `[inferred from query text]`.
  Issue claims retention is one day `[claimed by issue, unverified]`;
  consistent with the 24 h windows.
- No pagination mechanism exists on this endpoint `[observed 2026-12-08, model has no paging fields]`.

## Stock adapter coverage (static, 9.1.1.0100)

- **Mapping file:** 67 `ResourceDefinition`s, 206 metric groups, 1026 metrics
  (912 metrics, 114 properties), all PromQL `[observed 2026-12-08, XML parse]`.
  Series per resourceType: component 212, componentService 53,
  componentServiceInstance 726, platformNode 32, servicesPlatformVolume 3.
- **Hierarchy:** adapter instance `VMSP_CLUSTER` → component (`ops-logs`,
  `vidb`, `vsp`, `salt`, `salt-raas`, `telemetry-acceptor`,
  `vcf-obs-data-platform`, `vcf-fleet-lcm`, `vcf-sddc-lcm`, `vcf-fleet-depot`,
  `vcf-distribution`) → componentService → componentServiceInstance (pod);
  plus `vmsp-platform-node` and `vmsp-platform-volume`. Identifiers:
  `clusterIdentifier`, `componentUUID`, `componentServiceUUID`,
  `componentServiceInstanceUUID`, `nodeUUID`, `volumeUUID` (ids from the
  inventory API). Node→VM and Volume→Datastore relationships come from the
  vSphere adapter via the internal Suite API client, skipped for Consumption
  clusters `[observed 2026-12-08, describe.xml + javap strings]`.
- **Namespace filter (issue claim checked).** The claim is **confirmed for
  the generic pod queries and refuted as a blanket statement**
  `[observed 2026-12-08, XML parse]`:
  - 491 queries carry
    `namespace!~'vmsp-platform|kube-system|vmsp-policies|istio-ingress|kube-public|kube-node-lease'`
    (every per-pod cpu/memory/disk/network/`summary|status` query on
    componentServiceInstances). They also drop pods whose
    `kube_pod_owner{owner_kind=~'Logging|Job|CronJob|Workflow'}`.
  - 124 queries **positively select `namespace='vmsp-platform'`**, but only
    for specific pods: `zot-*` (registry), `seaweedfs-*` (object storage),
    `vmsp-gateway.*`, `ops-logs-gateway.*`, `ops-logs.*` (the `vsp`
    component's registry/objectstorage/envoygatewayproxy services).
  - **No query positively selects `kube-system` or `vmsp-policies`.** Kyverno,
    Argo controller, Flux and the VMSP agent are therefore not covered,
    matching the issue's experience.
- **Metric families absent from stock** `[observed 2026-12-08, grep of all 1026 queries]`:
  `patroni_*`, `pg_replication_lag_seconds`,
  `kube_pod_container_status_last_terminated_reason`, `flux_*`,
  `check_status_up`, `argo_workflows_gauge`, anything `kyverno`,
  `kube_pod_container_status_restarts_total`. Stock Argo use is limited to
  `argo_workflows_{component,incremental}_{backup,restore}_workflows_total`
  and `_duration_seconds` with `status` and `component_type` labels.
- **Postgres in stock:** only `vidb` → `pgdatabase`
  (`vidb-postgres-instance.*` pods): `instances|available` =
  ready pods `sum by (namespace, cluster_name)`, `instances|configured` =
  `kube_statefulset_replicas{statefulset=~'vidb-postgres.*'}`. No Fleet LCM
  Postgres object, no replica state `[observed 2026-12-08]`. Label
  `cluster_name` exists on `kube_pod_status_ready` for those pods
  `[inferred from query text]`.
- **Already-collected stock metrics the issue's supplemental alerts could use**
  `[observed 2026-12-08]`: `summary|status` on every componentServiceInstance
  (`kube_pod_status_ready{condition='true'}`), `instances|available` vs
  `instances|configured` on services, `backup|componentBackupFailed` /
  `incrementalBackupFailed` / `componentBackupRestoreFailed` on every
  component (24 h `increase`), `status|status`, `status|kubelet_not_ready`,
  `disk_pressure`, `memory_pressure` on platform nodes.
- **Stock query defect noticed in passing:** platform node `cpu|cpu_usage` uses
  `mode!='ideal'` (typo for `idle`), so it sums idle time too
  `[observed 2026-12-08, XML]`. `cpu_usage_percent` uses `idle` correctly.
- Stock queries use labels `ops_vmsp_vmware_com_type` and
  `component.vmsp.vmware.com/type` / `ops.vmsp.vmware.com/type` as
  component-kind keys `[observed 2026-12-08]`; these are platform pod labels
  that kube-state-metrics exports, usable as grouping keys in a companion pack
  `[inferred from pattern]`.

## Issue queries: status

None were run (no credential). All are `[claimed by issue, unverified]`.

| Query | Expected label keys (Prometheus/kube-state-metrics convention, `[inferred from pattern]`) | Object it feeds |
|---|---|---|
| `kube_pod_container_status_last_terminated_reason{reason='OOMKilled'}` | namespace, pod, container, reason, uid | platform pod (container OOM) |
| `kube_pod_status_ready{condition='false'}` (platform namespaces) | namespace, pod, condition, uid | platform pod readiness |
| `patroni_postgres_streaming`, `patroni_replica`, `patroni_postgres_timeline` | depends on the Patroni exporter and scrape config: likely `scope` (Patroni cluster), `name` (member), plus namespace/pod from the scrape | Postgres cluster / member |
| `pg_replication_lag_seconds` | postgres_exporter style: namespace, pod, possibly `application_name` / `cluster_name` | Postgres member |
| `argo_workflows_gauge` | `phase`, possibly `status`; Argo controller metric | workflow queue (counts by phase) |
| `flux_resource_info{ready!='True'}` | `customresource_kind`, `name`, `exported_namespace`, `ready`, `suspended` | Flux object health |
| `check_status_up` | unknown, not a standard exporter name | unknown |

## Object Model Candidates (for mp-designer, all `[unverified]` until a live pass)

### Platform pod
- Source: `kube_pod_status_ready`, `kube_pod_container_status_last_terminated_reason`, `kube_pod_owner`.
- Identifier candidate: `namespace` + `pod`. Pod names of StatefulSet members
  are stable; Deployment pods are not (hash suffix), so a per-pod object churns
  on every restart. Alternative: identify by `namespace` + owning workload
  (`kube_pod_owner.owner_name`, normalized to Deployment/StatefulSet) and roll
  pods up client-side.
- Metrics: ready (0/1), OOM-killed last termination (0/1), possibly age from
  `kube_pod_created` if scraped.
- Evicted leftover pods: the issue says they stay not-ready forever. Candidate
  filter `kube_pod_status_phase{phase=~'Failed'}` / `kube_pod_status_reason{reason='Evicted'}`
  `[unverified that either is scraped]`.

### Postgres cluster / member
- Source: patroni_* and pg_replication_lag_seconds.
- Identifier candidates: Patroni `scope` for the cluster, `scope` + member
  `name` (or pod) for members `[unverified]`. Relationship member→cluster by
  shared `scope`.
- Timeline mismatch is a cross-series comparison (max vs min timeline per
  cluster); doable in PromQL (`max by (scope) - min by (scope)`) so the server
  computes it.

### Workflow queue
- Source: `argo_workflows_gauge` by `phase`. One object per runtime (or per
  Argo controller namespace). "Pending for hours" needs either a duration
  metric or `max_over_time` over the Pending count; Argo's gauge has no age
  `[inferred from pattern]`.

### Relationships
- Adapter instance (runtime) → namespace → pod; runtime → Postgres cluster →
  member; runtime → workflow queue. Optional link to stock VMSP objects by the
  inventory ids, only if `enrich=true` labels are used (then a companion pack
  could key on `componentServiceInstanceId`) `[unverified]`.

## Cross-Request Join Keys

- `/api/v1/components[].id` = `componentId` label on enriched series = stock
  `componentUUID` identifier `[inferred from code]`.
- `services[].instances[].id` = `componentServiceInstanceId` label =
  stock `componentServiceInstanceUUID` `[inferred from code]`.
- Within PromQL, joins are server-side (`* on(pod, namespace) group_left(...)`)
  so a single query can return pre-joined series; the stock adapter relies on
  this heavily `[observed 2026-12-08]`.

## Tier routing evidence (RULE-004, tier_decision_framework.md)

Evidence only, not a decision.

| # | Trigger | Fires? | Evidence |
|---|---|---|---|
| 1 | Non-HTTP transport | No | HTTPS JSON only. |
| 2 | Client-side joins, no common key | Mostly no | Joins can be pushed into PromQL server-side. The inventory API ↔ metrics join uses ids, but only if `enrich=true`. Grouping series into Postgres clusters/members needs a label key (`scope`), not a client join. |
| 3 | Stateful collection | No | Request/response. |
| 4 | Advanced auth | **Borderline** | OAuth2 `client_credentials` with HTTP Basic client auth, form body, bearer JWT, `expires_in`, no refresh token: re-login on expiry. MPB Custom/Token auth may express "POST form with Basic header, extract `access_token`, send as Bearer" if MPB session auth accepts a form-encoded login body and a Basic header on the login call; that is the thing to check, not a refresh state machine. Token endpoint is rate limited (200). |
| 5 | Programmatic actions | No | Read-only pack. |
| 6 | Dynamic time parameters | No | Instant queries, ranges live inside PromQL text. |
| 7, 8 | Cursor / Link pagination | No | No pagination. |
| 9 | Custom response transforms | Possibly | `value` arrives as a string scalar (may need number coercion); `"NaN"` values occur. Counting or relabelling can be pushed into PromQL. |
| 10 | Nested-array iteration | **Likely yes** | Series live at `metrics[*].enrichedMetrics[*]` with labels under `metric.{…}`: two array levels. One query per request makes `metrics` length 1, so a Tier 1 path would need MPB to address `metrics.0.enrichedMetrics.*` (fixed index then wildcard); whether MPB's grammar accepts that is the open check. |
| 11 | Per-instance long-lived state | No | Token cache only. |
| — | POST with query in JSON body | Not a listed trigger | Every metric request is a POST with PromQL in the body. Tier 1 needs MPB to send a static JSON body per request; one request per object family. |
| — | Client-side grouping of series into objects | Not a listed trigger, design pressure | Objects are defined by label values (`namespace`/`pod`, `scope`/member, `phase`). In MPB terms each series is a list element whose identifier is a label, which fits `data.*` iteration if #10 resolves. |

## Install doc input: obtaining a services runtime login

What is known `[observed 2026-12-08 unless tagged]`:

- The runtime's token endpoint accepts `client_credentials` and `password`
  grants with `client_secret_basic`. The stock pack uses an OAuth client
  (`CLIENT_ID` / `CLIENT_SECRET`, plus `IDP_SERVICE_KEY`) that is marked
  "System Managed" and is provisioned by VCF when the services runtime is
  paired with Ops; the user never sees it `[inferred from describe.xml strings and instance identifiers]`.
  Ops stores it as a credential instance on the adapter instance; Suite API
  does not return credential secrets, and reusing it was out of bounds this
  session.
- `vcf91-platform-account-and-secrets-management-guide.md` §Out-of-the-Box
  integration matrix lists **VCF Management Services** accounts
  **`admin@vsp.local`** and `vmware-system-user` as fleet-password-managed,
  "No Customer Action Required" (line 142). The CSV row `VCF-AUTO-OS-001`
  describes `admin@vsp.local` as an appliance OS admin "used by VCF Operations
  Fleet Management for appliance-level lifecycle", rotated via the Fleet
  Management password API, CyberArk-capable. `VMSP-OS-001`
  (`vmware-system-user`) is "internal VMSP platform operations only, not
  exposed externally".
- The guide documents querying accounts (`POST /suite-api/api/fleet-management/password-management/accounts/query`)
  and setting a new password (`PATCH …/accounts/{key}/password`, async, poll
  `/suite-api/api/workflows/requests/{id}`). It documents **no** endpoint to
  read a current password back, and nothing about creating an OAuth client on
  the services runtime.
- `VMSP-INV-003` / `VMSP-SEC-001`: tokens are issued by
  `vmsp-identity-auth-service` (JWT signing key in a K8s Secret, "external
  OAuth providers runtime-configured").

So the install doc needs an answer to one of these, none verified:

1. Can a user create a dedicated, least-privilege OAuth client (client id +
   secret) on the services runtime, and where (runtime UI, API, Ops Fleet
   Management)? Preferred: survives rotation, no human password.
2. Failing that, does `grant_type=password` with `admin@vsp.local` (set or
   rotated by the user through Ops Fleet Management password management)
   yield a token accepted by `/api/v1/system/metrics`? `client_secret_basic`
   is the only listed client auth method, so a password grant may still need a
   client id `[unverified]`. Using an admin account that Fleet Management
   rotates means the pack breaks on every rotation unless the user updates
   the Ops credential.
3. What authorization the metrics endpoint requires (the token carries
   `authorization_details` and `acct` claims), so the doc can name a minimum
   role.

## Gaps / Questions (an authenticated pass must answer)

Blocked on credential: a services runtime OAuth client id + secret (preferred)
or a `password`-grant login, supplied via env vars (e.g. `TARGET_CLIENT_ID` /
`TARGET_CLIENT_SECRET`, or `TARGET_USER` / `TARGET_PASSWORD`) for
`vcf-lab-services-runtime.int.sentania.net`. Not attempted with any other
credential.

1. Token: real `expires_in`, `token_type`, JWT claims (`aud`, `acct`,
   `authorization_details`), whether password grant works and with which client.
2. Metrics endpoint: confirm the response schema above; difference between
   `enrich:false` and `enrich:true` (which labels are added); whether a
   query with no inventory match is dropped when `enrich:true`; whether
   multiple `requests[]` / multiple `queries[]` in one POST work; any
   series cap, timeout, or allow-list; error shape for invalid PromQL.
3. Run each issue query and record label sets, cardinality, and stable
   identifiers: OOMKilled (which namespaces actually return), `kube_pod_status_ready{condition='false'}`
   for `vmsp-policies`, `vmsp-platform`, `kube-system`; Patroni and
   `pg_replication_lag_seconds` labels (`scope`, member name, role, which
   namespaces: Fleet LCM, vidb, others); `argo_workflows_gauge` phases and
   namespace; `flux_resource_info` labels; what `check_status_up` is.
4. Stated limits: confirm `kube_pod_container_status_restarts_total` absent;
   no `kyverno_*` series; retention one day (`count_over_time(up[25h])` or
   `min_over_time(timestamp(up)[2d:1h])`); evicted pods visible as
   not-ready, and whether `kube_pod_status_reason{reason='Evicted'}` or
   `kube_pod_status_phase` exists to filter them.
5. Whether `/api/v1/components` lists the platform namespaces at all (likely
   not; stock objects only cover product components).
6. 9.1.2 pak: re-check namespace exclusions, `enrich` value and endpoint set
   against the 9.1.1.0100 findings here (prod SSH was refused; pak not read).
7. The Automation runtime (`CLUSTER_TYPE=Consumption`) is a second VMSP host
   on prod; whether the companion pack should cover it, and whether the same
   metric families exist there.
