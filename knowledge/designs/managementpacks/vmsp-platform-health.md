# VCF Content Factory Services Runtime Health (companion to stock VMSP)

- **Type:** managementpack (plus a supplemental alert bundle on the stock `VMSP` kind)
- **Slug:** vmsp-platform-health
- **Authored YAML:** none yet. Tier 2 pak repo proposed: `sentania-labs/vcf-content-factory-sdk-vmsp-health` (clone target `content/sdk-adapters/vmsp-health/`). Group A content would land under `content/supermetrics/`, `content/symptoms/`, `content/alerts/`, `content/recommendations/`.
- **Date:** 2026-12-10
- **Status:** drafted
- **Issue:** sentania-labs/vcf-content-factory#381
- **Inputs:** `knowledge/context/api-maps/vmsp-services-runtime-api-map.md` (2026-12-08, no authenticated pass), `knowledge/context/investigations/recon_log.md` entries 2026-12-08 and 2026-12-10, stock pak 9.1.1.0100 static read (mapping file, describe.xml, alertdefs) on 2026-12-10.

Tag legend used below, same as the API map: `[recon]` verified on prod by ops-recon
2026-12-08/10; `[stock 9.1.1]` read from the 9.1.1.0100 pak files (prod runs 9.1.2,
re-check); `[issue]` claimed by the issue, unverified; `[inferred]` reasoning, unverified;
`[UNVERIFIED]` a name or label this design depends on that nobody has seen. Nothing here
is verified unless tagged `[recon]` or `[stock 9.1.1]`.

## Initial prompt

Issue #381 body, verbatim (`gh-axi issue view 381 --full`, read 2026-12-10):

> The stock VCF Management Services pack (adapter kind `VMSP`, 9.1.2) missed every failure that has blocked a lifecycle upgrade on our services runtime this fall. We want a small companion pack that covers them.
>
> What bit us, and what the stock pack sees:
>
> - Kyverno background controller in an out-of-memory loop, so task secrets were never copied and prechecks failed with no message. Stock pack: nothing, its queries exclude `vmsp-policies`, `vmsp-platform` and `kube-system`.
> - Fleet LCM Postgres replica broken for days (Patroni, not streaming, wrong timeline). Stock pack: a pod ready flag with no alert on it, no replica state.
> - Argo workflows queued for days behind a lock held by a dead workflow. Stock pack: only the side effect, backups stop.
> - VMSP agent killed for memory during a precheck. Stock pack: nothing.
>
> How to get the data: the same way the stock adapter does. It logs in at `POST /api/v1/identity/token` on the services runtime API host and posts PromQL to `POST /api/v1/system/metrics` (body `{"enrich": false, "requests": [{"resourceType": "component", "queries": ["..."]}]}`). The endpoint takes arbitrary queries. These all returned data in our lab:
>
> - `kube_pod_container_status_last_terminated_reason{reason='OOMKilled'}`
> - `kube_pod_status_ready{condition='false'}` for the platform namespaces
> - `patroni_postgres_streaming`, `patroni_replica`, `patroni_postgres_timeline`, `pg_replication_lag_seconds`
> - `argo_workflows_gauge` by phase (Pending and Running counts)
> - `flux_resource_info{ready!='True'}`, `check_status_up`
>
> Wanted from the pack:
>
> - Objects for platform pods (Kyverno, Argo, VMSP agent and friends), Postgres clusters with their members, and the workflow queue.
> - Alerts: container OOM-killed, platform pod not ready past a wait period, replica not streaming or lagging, timeline mismatch between members, workflows pending for hours.
> - Only a services runtime API login, no vCenter credential. The install doc has to tell the user how to get that credential.
>
> Known limits to design around: restart counts are not in the cluster's Prometheus, Kyverno is not scraped (no queue depth), retention there is one day, and evicted leftover pods sit not-ready forever so the pod alert needs to ignore them.
>
> Separate from the pack, a handful of supplemental alerts on metrics the stock pack already collects (instance ready flag, available vs configured instances, per-component backup failed, node not ready) would cover the database and backup cases today. Could ship in the same bundle.

User, this step (verbatim, relayed by the orchestrator 2026-12-10):

> i will get a plan and reciepie for getting new collection access.  in the meantime let's design alerts and the structure of the MP.
>
> Alternative path: can we RE engineer the VMSP pack and add our stuff and I can show it to engineering as a "take this and make it a product?"

## Vision

- Catch the four failure classes that blocked lifecycle upgrades this fall (platform
  component OOM, Patroni replica broken, Argo queue stuck, agent OOM) hours or days
  earlier than today, where today the stock pack shows nothing or only a side effect.
- Two deliverables share one source of truth: a **query catalog** and an **alert
  catalog** (this document, then a machine-readable copy in the pak repo). The same
  catalog feeds (1) a factory companion pack and (2) a proposal the user can hand to the
  vendor's engineering team as "add this to the stock pack".
- Ship value before the pack exists: Group A alerts on keys the stock pack already
  collects on prod.
- The pack must never let stale or unreadable data look healthy.
- Prod is the main test bed and pak remove is forbidden there (RULE-009), so every key
  installed on prod is permanent. Names are chosen once, deliberately, and dev builds
  never touch prod.
- Out of scope for v1: dashboards (would need the RULE-011 wireframe gate), Kyverno queue
  depth (not scraped), restart counts (not in the source), any write action on the runtime.

## Interview answers (defaults chosen in the user's absence)

No live interview this pass. Each row is the default I recommend; every row is repeated
with alternatives under "Open questions for the user".

| Question | Default chosen |
|---|---|
| Tier | Tier 2 (Java SDK), see Deliverable 1 §Tier decision |
| Runtimes covered | Both prod runtimes, one adapter instance per runtime host, same as stock |
| Platform namespace scope | `vmsp-platform|vmsp-policies|kube-system|istio-ingress` (the namespaces stock excludes, minus the three kube housekeeping ones that run no pods we care about), as an editable instance setting |
| Pod object granularity | Workload-level objects (Deployment / StatefulSet / DaemonSet) with pod rollups; no per-pod objects |
| Link to stock objects | Standalone in v1; optional parent edge from stock `VMSP_CLUSTER` behind an instance setting, default off |
| Flux and `check_status_up` | Metric groups on the runtime object, no per-item resource kinds until labels are verified |
| Collection interval | 5 minutes (matches stock and the 5-minute PromQL windows) |
| Credential | One credential kind that takes either an OAuth client (`client_credentials`) or a user login (`password` grant) |
| Group A delivery | Factory content bundle on adapter kind `VMSP`, installed by REST sync, separate from the pak |
| Group A pod-not-ready | Service-level shortfall alert enabled; pod-level alert only for kinds with no leftover pods at install time |
| Additions beyond the issue | Proposed and marked: node memory pressure, kernel deadlock, pod memory near limit, Postgres member not reporting, Postgres primary count, Flux not ready |

---

# Deliverable 1: pack structure

## Tier decision

### Tier check (RULE-004)

- Lessons index: no lesson covers this target or the Prometheus-proxy API shape. The
  closest are the generic Tier 2 lessons (unreadable-is-not-compliant, cross-MP stitch
  mechanics, two-sample alerts).
- API pattern catalog: no entry matches. This is a new shape ("PromQL proxy behind an
  OAuth token endpoint"); a catalog entry is proposed at the end of this document.

### Trigger evaluation

| # | Trigger | Fires? | Evidence |
|---|---|---|---|
| 4 | Advanced auth | Borderline | Token endpoint wants `application/x-www-form-urlencoded` body plus `Authorization: Basic base64(client_id:client_secret)`, returns `access_token` + `expires_in`, no refresh token, rate limited at 200 `[observed in map]`. MPB's `SessionTokenBuilderAuth` can in principle run a login request authenticated with Basic and extract a body field (`knowledge/context/mpb/mpb_builderfile_schema.md` §SessionTokenBuilderAuth). The factory's MPB grammar today cannot express it: the only login-flow preset, `cookie_session`, requires a `logout` block (`src/vcfcf_managementpacks/loader.py` `_validate_auth_cookie_session`) and this API has none; nothing shows MPB re-logging in when the token expires mid-life. The password-grant variant needs both the Basic client header and user credentials in the form body. |
| 10 | Nested-array iteration | Likely | Series live at `metrics[*].enrichedMetrics[*]`, labels under `metric.{...}` `[observed in map]`. With one query per request a Tier 1 path needs MPB to iterate `metrics.0.enrichedMetrics`. The framework doc records MPB grammar as dot-path plus a single `data.*` (Pass 25); a numeric index segment has never been shown to work. |
| 9 | Custom response transforms | Minor | `value` is a string scalar and can be `"NaN"` `[observed in map]`. Everything else (counts, joins, spreads) is pushed into PromQL. |
| — | Requirements beyond the triggers | Yes | (a) Collection health that distinguishes "query failed" from "value is 0" per query and surfaces a non-empty error (lesson `unreadable-is-not-compliant.md`); MPB can only fail a request, and the user's complaint is exactly an instance that went 20 h stale with an empty message `[recon 2026-12-10]`. (b) Optional parent edge from a foreign `VMSP_CLUSTER`; the factory's proven mechanism is the Tier 2 stitch layer. (c) A credential that accepts either grant. (d) The vendor-proposal path: the stock adapter is Java and data-driven; a Java companion built the same way is closer to something engineering can absorb. |

### Recommendation: Tier 2

Tier 2 Java SDK adapter in its own repo, `sentania-labs/vcf-content-factory-sdk-vmsp-health`,
instantiated from `vcf-content-factory-sdk-template`, registered in
`knowledge/context/managed_paks.md` with target `content/sdk-adapters/vmsp-health/`,
official `.pak` built by that repo's CI on a `v*` tag.

**What would flip it to Tier 1.** All three, not any one:

1. An MPB UI Verify run (the cheap loop) shows a session-token login that posts the form
   body with a Basic header, extracts `access_token` from the body, injects it as
   `Authorization: Bearer`, and logs in again after `expires_in` (needs a `tooling`
   change so a login preset can omit `logout`).
2. The same run shows a list path `metrics.0.enrichedMetrics` iterating series, labels
   readable at `metric.<label>`, a static JSON POST body per request, and `"NaN"` values
   handled without killing the object.
3. The user accepts the Tier 1 losses: failures reported only as "request failed" with no
   per-query health or explicit unreadable state, no stock link, one grant type per pack.

If 1 and 2 pass and the user accepts 3, Tier 1 is viable for the object model below,
since every aggregation is already in PromQL.

### RULE-019 (supported platforms)

The services runtime and the stock `VMSP` kind exist only alongside VCF 9.1 (devel 9.0.2
and devel_8_18 have no `VMSP` kind `[recon]`). The adapter itself only talks HTTPS to the
runtime host, so it does not depend on the Ops version: it compiles against all three SDK
jars with `--release 11` like every factory Tier 2 pak, and an 8.18 or 9.0 Ops can
collect from the prod runtime host if its collector can reach it. That also gives the
three-line install record RULE-019 asks for, and it is the dev-safety plan below. The
optional stock link is a no-op where the `VMSP` kind is absent.

## Names that become permanent on prod

Prod forbids pak remove (RULE-009) and a deleted symptom id can never be recreated on an
instance (lesson `pak-install-success-says-nothing-about-content.md`). So these are
chosen once:

| Thing | Value | Notes |
|---|---|---|
| Adapter kind key | `vcfcf_vmsp_health` | Factory convention `vcfcf_<name>`; also the adapter-instance resource kind key (template pattern) |
| Display name | `VCF Content Factory Services Runtime Health` | RULE-006 prose prefix |
| Credential kind | `vcfcf_vmsp_health_runtime_login` | |
| Resource kinds | `World`, `ServicesRuntime`, `PlatformWorkload`, `PostgresCluster`, `PostgresMember`, `WorkflowQueue` | PascalCase as in the template. Reserved, **not declared in v1**: `FluxResource`, `HealthCheck` (adding a kind later is additive and safe; removing one is not) |
| Metric keys | as listed per kind below | Adding keys later is safe; renaming is not (old key stays orphaned in history) |
| Symptom / alert ids | minted once at authoring, kept through every build (RULE-007) | Never reuse an id that was ever dropped or uninstalled anywhere |
| Content names | `[VCF CF] VMSP Health ...` inside the pak, `[VCF CF] VMSP ...` for Group A | RULE-006 |

**How dev builds avoid burning the final names**

1. All iteration happens on devel, devel_8_18 and devel_9_1, each with an adapter
   instance pointed at the **prod runtime host** (read-only PromQL, the runtime does not
   care which Ops asks). Those instances allow pak remove. Needs: collector reachability
   to `vcf-lab-services-runtime.int.sentania.net:443` from each devel collector, and the
   runtime credential usable from there `[UNVERIFIED]`. Token endpoint rate limit is 200
   `[observed in map]`; three dev instances at one token per hour each is nowhere near it.
2. On devel, upgrade in place; do not uninstall a build that carries symptoms (an
   uninstall burns those ids on that instance too).
3. Prod receives its first install only when the resource kind keys, metric keys and
   symptom/alert ids are frozen (a `0.x` hand build per RULE-014 is fine; the freeze is
   about keys, not version). After that, prod only ever gets additive upgrades.
4. Escape hatch, discouraged: if a prod soak is unavoidable before freeze, build with
   adapter kind `vcfcf_vmsp_health_dev` and display name suffix `(DEV)`, knowing that
   kind stays registered on prod forever.
5. Group A (content on the stock `VMSP` kind) cannot be tested anywhere but prod (no
   other instance has the kind). Install one pilot symptom + alert first, edit in place by
   name (REST sync updates keep the server-assigned id), never delete and recreate.

## Object model

```
World  (vcfcf_vmsp_health World)                      navigation root (lesson traversal-spec-root-must-be-reachable)
 └─ ServicesRuntime  (one per runtime host)           [optional foreign parent: VMSP::VMSP_CLUSTER, same host]
     ├─ PlatformWorkload  (namespace / kind / name)   Kyverno, Argo controller, Flux controllers, VMSP agent, ...
     ├─ PostgresCluster   (namespace / scope)
     │    └─ PostgresMember (namespace / scope / member)
     └─ WorkflowQueue     (Argo controller namespace)

Adapter instance (vcfcf_vmsp_health)                  carries collection health only
```

### Relationships

1. World → ServicesRuntime (one per adapter instance).
2. ServicesRuntime → PlatformWorkload.
3. ServicesRuntime → PostgresCluster.
4. PostgresCluster → PostgresMember, joined on `namespace` + `scope` labels.
5. ServicesRuntime → WorkflowQueue.
6. Optional, default off: VMSP `VMSP_CLUSTER` (foreign) → ServicesRuntime, see
   §Relationship to stock objects.

Three levels under World, no dual parents.

### Shared query building blocks

The adapter substitutes these macros before sending. They are written once here and
reused by every query, and the vendor proposal expands them inline (the stock mapping
file holds literal queries).

- `{{NS}}` = the instance's namespace scope regex. Default
  `vmsp-platform|vmsp-policies|kube-system|istio-ingress`.
- `{{LIVE}}` = `unless on(namespace, pod) (kube_pod_status_phase{phase=~'Failed|Succeeded'} == 1)`.
  This is the evicted-pod exclusion: an evicted pod is phase `Failed` in Kubernetes, so
  it drops out, as do completed Job/Workflow pods. `kube_pod_status_phase` `[UNVERIFIED]`
  (stock never uses it). Fallback if absent:
  `unless on(namespace, pod) (kube_pod_status_reason{reason='Evicted'} == 1)` `[UNVERIFIED]`.
- `{{POD_WL}}` = pod-to-workload map (one series per live pod, labels `namespace, pod, workload_kind, workload`):

  ```
  max by (namespace, pod, workload_kind, workload) (
      label_replace(label_replace(
        kube_pod_owner{owner_kind=~'StatefulSet|DaemonSet', namespace=~'{{NS}}'},
        'workload', '$1', 'owner_name', '(.+)'), 'workload_kind', '$1', 'owner_kind', '(.+)')
    or
      label_replace(label_replace(
        label_replace(kube_pod_owner{owner_kind='ReplicaSet', namespace=~'{{NS}}'},
                      'replicaset', '$1', 'owner_name', '(.+)')
        * on(namespace, replicaset) group_left(rs_owner)
        label_replace(kube_replicaset_owner{owner_kind='Deployment'}, 'rs_owner', '$1', 'owner_name', '(.+)'),
        'workload', '$1', 'rs_owner', '(.+)'), 'workload_kind', 'Deployment', '', '')
  )
  ```
  `kube_pod_owner` with `owner_kind` is used by 802 stock queries `[stock 9.1.1]`;
  `owner_name` and `kube_replicaset_owner` are `[UNVERIFIED]`. Fallback if
  `kube_replicaset_owner` is absent: strip the ReplicaSet hash with
  `label_replace(..., 'workload', '$1', 'owner_name', '(.+)-[a-z0-9]+')`, which is safe
  for Kubernetes-generated hashes but must be eyeballed against real names.
  Standalone pods (`owner_kind='<none>'`) are ignored in v1.

**Absent is not zero.** The adapter never writes 0 for a series that did not come back.
A count is 0 only when the query that produces it succeeded and the object's inputs were
present (for example, a workload discovered by Q-W1 with no live not-ready pods in a
successful Q-W2). A failed query leaves that cycle's values unwritten and is counted in
collection health. No value is ever carried over from a previous cycle.

**Churn.** Deployment pod names change on every restart, so per-pod objects would
create and orphan an object per restart. Workload identity (`namespace` + kind + name)
survives restarts and rollouts. Pod names appear only in string properties (the
not-ready and OOM lists) so alert text still names the pod.

### Query catalog

Single shared source for the companion pack and the vendor proposal. `enrich: false` on
every request (we bind on raw labels, not inventory ids). Every label listed is
`[UNVERIFIED]` unless tagged otherwise.

| ID | PromQL | Feeds | Labels depended on |
|---|---|---|---|
| Q-W1 | `label_replace(label_replace(kube_deployment_spec_replicas{namespace=~'{{NS}}'}, 'workload','$1','deployment','(.+)'), 'workload_kind','Deployment','','') or label_replace(label_replace(kube_statefulset_replicas{namespace=~'{{NS}}'}, 'workload','$1','statefulset','(.+)'), 'workload_kind','StatefulSet','','') or label_replace(label_replace(kube_daemonset_status_desired_number_scheduled{namespace=~'{{NS}}'}, 'workload','$1','daemonset','(.+)'), 'workload_kind','DaemonSet','','')` | PlatformWorkload discovery + `pods|desired` | namespace, deployment, statefulset, daemonset (all three metric names appear in stock queries `[stock 9.1.1]`; label names unverified) |
| Q-W2 | `(kube_pod_status_ready{condition='true', namespace=~'{{NS}}'} {{LIVE}}) * on(namespace, pod) group_left(workload_kind, workload) {{POD_WL}}` | `pods|ready`, `pods|not_ready`, `summary|not_ready_pods` (adapter groups per workload: sum, count of 0, list of pod names) | namespace, pod, condition (stock uses `condition='true'` `[stock 9.1.1]`) |
| Q-W3 | `(kube_pod_status_phase{phase='Failed', namespace=~'{{NS}}'} == 1) * on(namespace, pod) group_left(workload_kind, workload) {{POD_WL}}` | `pods|failed_leftover` (count; cleanup hint only) | namespace, pod, phase |
| Q-W4 | `(kube_pod_container_status_last_terminated_reason{reason='OOMKilled', namespace=~'{{NS}}'} == 1) * on(namespace, pod) group_left(workload_kind, workload) {{POD_WL}}` | `oom|containers_last_terminated_oom` (sticky: stays 1 until that container terminates for another reason) | namespace, pod, container, reason `[issue]` |
| Q-W5 | `((kube_pod_container_status_last_terminated_reason{reason='OOMKilled', namespace=~'{{NS}}'} == 1) unless (kube_pod_container_status_last_terminated_reason{reason='OOMKilled', namespace=~'{{NS}}'} offset 1h == 1)) * on(namespace, pod) group_left(workload_kind, workload) {{POD_WL}}` | `oom|new_oom_last_hour`, `summary|recent_oom_containers` | as Q-W4. Preferred replacement if `kube_pod_container_status_last_terminated_timestamp` exists: `(time() - kube_pod_container_status_last_terminated_timestamp) < 3600 and on(namespace, pod, container) (kube_pod_container_status_last_terminated_reason{reason='OOMKilled'} == 1)` |
| Q-W6 | `((kube_pod_container_status_last_terminated_reason{reason='OOMKilled', namespace=~'{{NS}}'} == 1) and on(namespace, pod) (kube_pod_status_ready{condition='true'} == 0)) * on(namespace, pod) group_left(workload_kind, workload) {{POD_WL}}` | `oom|oom_and_not_ready` (the OOM-loop signal; Q-W5 goes quiet after the first hour of a loop because the series never clears) | as Q-W4 |
| Q-W7 | `(max by (namespace, pod, container) (container_memory_working_set_bytes{container!='', pod!='', namespace=~'{{NS}}'}) / on(namespace, pod, container) max by (namespace, pod, container) (kube_pod_container_resource_limits{resource='memory', namespace=~'{{NS}}'}) * 100) * on(namespace, pod) group_left(workload_kind, workload) {{POD_WL}}` | `memory|max_pct_of_limit` (adapter takes max per workload) | both metric names used by stock `[stock 9.1.1]`; container label unverified |
| Q-R1 | `(kube_pod_container_status_last_terminated_reason{reason='OOMKilled'} == 1) unless (kube_pod_container_status_last_terminated_reason{reason='OOMKilled'} offset 1h == 1)` | ServicesRuntime `oom|new_oom_last_hour_all_namespaces`, `summary|recent_oom_containers` (all namespaces, so product pods and the VMSP agent are covered wherever they run) | namespace, pod, container |
| Q-R2 | `flux_resource_info` | ServicesRuntime `flux|resources_total`, `flux|resources_not_ready` (`ready!='True'`), `flux|resources_suspended`, `flux|not_ready_list` | customresource_kind, name, exported_namespace, ready, suspended `[inferred from Flux convention]` |
| Q-R3 | `check_status_up` | ServicesRuntime `checks|total`, `checks|failing` (value 0), `checks|failing_list` | unknown; meaning of this metric is unknown |
| Q-R4 | `up` | Adapter instance `collection|scrape_targets`, `collection|scrape_targets_down`, `collection|targets_down_list`; empty result means the source itself is stale | job, instance |
| Q-P1 | `patroni_postgres_timeline` | PostgresMember discovery + `replication|timeline`; PostgresCluster discovery | namespace, scope, name, pod |
| Q-P2 | `patroni_replica` | `role|is_replica`, `summary|role` | as Q-P1 |
| Q-P3 | `patroni_postgres_streaming` | `replication|streaming` | as Q-P1 |
| Q-P4 | `pg_replication_lag_seconds` | `replication|lag_seconds` (adapter maps to member by namespace + pod) | namespace, pod; exporter and labels unknown |
| Q-P5 | `max by (namespace, scope) (patroni_postgres_timeline) - min by (namespace, scope) (patroni_postgres_timeline)` | PostgresCluster `replication|timeline_spread` (server-side) | namespace, scope |
| Q-P6 | `sum by (namespace, scope) ((patroni_replica == 1) unless on(namespace, scope, name) (patroni_postgres_streaming == 1))` | PostgresCluster `members|replicas_not_streaming` (empty result = 0 only when Q-P2 returned replicas for that cluster) | namespace, scope, name |
| Q-P7 | `count by (namespace, scope) (max_over_time(patroni_postgres_timeline[1h])) - count by (namespace, scope) (patroni_postgres_timeline)` and, per member, `max_over_time(patroni_postgres_timeline[1h]) unless patroni_postgres_timeline` | PostgresCluster `members|not_reporting`; PostgresMember `summary|reporting` = 0 for members seen in the last hour but silent now | namespace, scope, name |
| Q-Q1 | `sum by (namespace, phase) (argo_workflows_gauge)` | WorkflowQueue discovery, `workflows|pending`, `workflows|running`, `workflows|failed`, `workflows|error` | namespace, phase `[issue: "by phase"]`; may be `status` instead of `phase` on some Argo versions |
| Q-Q2 | `(time() - max_over_time(timestamp((sum by (namespace) (argo_workflows_gauge{phase='Pending'}) or on(namespace) (count by (namespace) (argo_workflows_gauge) * 0)) == 0)[23h:5m])) / 60` | WorkflowQueue `workflows|minutes_since_queue_empty`. Empty result means the queue was never empty in the 23 h window: adapter writes 1380 and sets `summary|queue_empty_window_exceeded` = `true` | namespace, phase |
| Q-Q3 | `min_over_time(sum by (namespace) (argo_workflows_gauge{phase='Pending'})[2h:5m])` | WorkflowQueue `workflows|pending_min_2h` (cross-check for Q-Q2) | namespace, phase |
| — | `GET /api/v1/status` (unauthenticated) | Adapter instance `collection|api_ready`, `collection|cluster_healthy` `[observed in map: {"apiReady":true,"clusterHealthy":true}]` | none |

About 18 queries per cycle. If the endpoint accepts several `queries[]` in one request
`[UNVERIFIED]`, the adapter batches them into 3 or 4 POSTs; otherwise one POST each.
Range windows stay under the stated one-day retention `[issue]` (largest is 23 h).

"Pending for hours" without an age metric: Q-Q2 measures minutes since the Pending count
was last zero, computed server-side from the gauge's own history. It is an upper bound on
the oldest pending workflow's age (a queue with steady turnover never hits zero), which
is why the alert thresholds are in hours. Q-Q3 is the simpler cross-check.

## Object type details

### Adapter instance `vcfcf_vmsp_health` (type 7)

- Identifiers: `runtime_host` (identifying; FQDN of the runtime API host, same value as
  the stock instance's `VMSP_API_HOST`), `port` (non-identifying, default `443`),
  `namespace_scope` (non-identifying, default above), `link_stock_cluster`
  (non-identifying, `false`).
- Credential kind `vcfcf_vmsp_health_runtime_login`, fields:
  `grant_type` (enum `client_credentials` | `password`, required), `client_id`
  (required), `client_secret` (password field, required for `client_credentials`,
  optional for `password` in case the runtime accepts a public client `[UNVERIFIED]`),
  `username`, `password` (password field) both optional, required when
  `grant_type=password`. Login is `POST /api/v1/identity/token`, form body
  `grant_type=client_credentials` or `grant_type=password&username=..&password=..`,
  `Authorization: Basic base64(client_id:client_secret)` (`client_secret_basic` is the
  only advertised method `[observed in map]`). Token cached until 5 minutes before
  `expires_in`, one re-login on 401, no logout call (none exists). Respect
  `x-ratelimit-*` headers. The stock `IDP_SERVICE_KEY` field is not used `[inferred;
  verify that no audience or service key is required]`.
- Test connection: `GET /api/v1/status`, then a token, then the query `count(up)`. Each
  step fails with its own message.
- Icon hint: `adapter_instance`.

| Key | Label | Type | Data type | Source |
|---|---|---|---|---|
| `collection|failed` | Collection Failed | METRIC | 0/1 | adapter: 1 when token, status or every query failed |
| `collection|status` | Collection Status | PROPERTY | string | adapter: `OK`, `AUTH_FAILED`, `UNREACHABLE`, `RATE_LIMITED`, `PARTIAL`, `SOURCE_STALE` |
| `collection|message` | Last Collection Error | PROPERTY | string | adapter: last error text, never empty when status is not `OK` |
| `collection|queries_total` | Queries Sent | METRIC | count | adapter |
| `collection|queries_failed` | Queries Failed | METRIC | count | adapter (HTTP error, PromQL error, unparseable body) |
| `collection|families_missing` | Metric Families Missing | PROPERTY | string | adapter: list of catalog families (patroni, argo, flux, oom) that returned zero series this cycle but had series in the last 24 h (checked with `count(max_over_time(<metric>[24h]))` once per hour) |
| `collection|scrape_targets` | Scrape Targets | METRIC | count | Q-R4 |
| `collection|scrape_targets_down` | Scrape Targets Down | METRIC | count | Q-R4 (`up == 0`) |
| `collection|targets_down_list` | Scrape Targets Down (list) | PROPERTY | string | Q-R4 |
| `collection|source_stale` | Source Stale | METRIC | 0/1 | 1 when Q-R4 succeeds but returns no series |
| `collection|api_ready` | API Ready | METRIC | 0/1 | `/api/v1/status` |
| `collection|cluster_healthy` | Runtime Reports Healthy | METRIC | 0/1 | `/api/v1/status` |
| `collection|duration_seconds` | Collection Duration | METRIC | seconds | adapter |

Failure behaviour (lesson `unreadable-is-not-compliant.md`): a total failure (no token,
host unreachable, every query failed) must reach Ops as an instance error **with** the
message text, so the instance never shows the stock pack's "empty message, 20 h stale"
state `[recon 2026-12-10]`. The adapter posts `collection|*` on the instance in the same
cycle when the framework allows both; `sdk-adapter-author` confirms the framework's
behaviour and, if it cannot do both, the error path wins. Partial failure: affected
objects get no values that cycle, unaffected objects collect normally, status `PARTIAL`.

### ServicesRuntime

- Identifier: `runtime_host`. Name: the host's short name (for example
  `vcf-lab-services-runtime`).
- Source: Q-R1, Q-R2, Q-R3, adapter instance config.
- Icon hint: `network` (three connected nodes reads as a cluster).

| Key | Label | Type | Data type | Source |
|---|---|---|---|---|
| `summary|runtime_host` | Runtime Host | PROPERTY | string | config |
| `summary|namespace_scope` | Platform Namespaces Watched | PROPERTY | string | config |
| `oom|new_oom_last_hour_all_namespaces` | Containers OOM-Killed (last hour, all namespaces) | METRIC | count | Q-R1 |
| `summary|recent_oom_containers` | Recently OOM-Killed Containers | PROPERTY | string | Q-R1, `namespace/pod/container`, comma-joined, capped at 20 |
| `flux|resources_total` | Flux Objects | METRIC | count | Q-R2 |
| `flux|resources_not_ready` | Flux Objects Not Ready | METRIC | count | Q-R2 `ready!='True'` |
| `flux|resources_suspended` | Flux Objects Suspended | METRIC | count | Q-R2 `suspended='true'` |
| `flux|not_ready_list` | Flux Objects Not Ready (list) | PROPERTY | string | Q-R2 `kind/namespace/name` |
| `checks|total` | Health Checks | METRIC | count | Q-R3 |
| `checks|failing` | Health Checks Failing | METRIC | count | Q-R3 value 0 |
| `checks|failing_list` | Failing Health Checks (list) | PROPERTY | string | Q-R3 labels; which label names the check is unknown |

### PlatformWorkload

- Identifiers: `namespace`, `workload_kind`, `workload_name` (all three part of
  uniqueness; parent runtime scopes them per host).
- Name expression: `namespace/workload_name` (for example `vmsp-policies/kyverno-background-controller`,
  name `[UNVERIFIED]`).
- Source: Q-W1 (discovery, so a workload with zero pods still exists and reads
  `pods|ready = 0`), Q-W2 to Q-W7.
- Icon hint: TOOLSET GAP, need new hint `container`: a shipping-container box with
  three vertical ribs.

| Key | Label | Type | Data type | Source |
|---|---|---|---|---|
| `summary|namespace` | Namespace | PROPERTY | string | label |
| `summary|workload_kind` | Workload Kind | PROPERTY | string | label |
| `pods|desired` | Desired Pods | METRIC | count | Q-W1 |
| `pods|ready` | Ready Pods | METRIC | count | Q-W2 sum |
| `pods|not_ready` | Not Ready Pods | METRIC | count | Q-W2 count of value 0 (evicted and completed pods already excluded) |
| `pods|missing` | Pods Missing | METRIC | count | adapter: `desired - ready`, floor 0, written only when both inputs present |
| `summary|not_ready_pods` | Not Ready Pods (list) | PROPERTY | string | Q-W2 pod names |
| `pods|failed_leftover` | Failed/Evicted Leftover Pods | METRIC | count | Q-W3 |
| `oom|containers_last_terminated_oom` | Containers Last Terminated by OOM | METRIC | count | Q-W4 |
| `oom|new_oom_last_hour` | Containers OOM-Killed (last hour) | METRIC | count | Q-W5 |
| `oom|oom_and_not_ready` | OOM-Killed and Not Ready | METRIC | count | Q-W6 |
| `summary|recent_oom_containers` | Recently OOM-Killed Containers | PROPERTY | string | Q-W5 `pod/container` |
| `memory|max_pct_of_limit` | Max Container Memory % of Limit | METRIC | percent | Q-W7 |

### PostgresCluster

- Identifiers: `namespace`, `scope` (Patroni cluster name) `[UNVERIFIED]`. If Patroni
  series carry no `scope`, fall back to the `cluster_name` label that stock uses on
  `kube_pod_status_ready` for vidb pods `[stock 9.1.1: sum by (namespace, cluster_name)]`.
- Name expression: `namespace/scope`.
- Source: Q-P1 (discovery), Q-P5, Q-P6, Q-P7; client-side counts from Q-P1/Q-P2/Q-P4.
- Icon hint: TOOLSET GAP, need new hint `database`: a classic database cylinder with
  two horizontal bands. (`datastore` is storage platters with a capacity bar and reads as
  a volume, not a database.)

| Key | Label | Type | Data type | Source |
|---|---|---|---|---|
| `summary|namespace` | Namespace | PROPERTY | string | label |
| `summary|primary_member` | Primary Member | PROPERTY | string | adapter: member with `patroni_replica = 0`; `none` or comma list if not exactly one |
| `members|reporting` | Members Reporting | METRIC | count | Q-P1 count |
| `members|not_reporting` | Members Not Reporting (seen in last hour) | METRIC | count | Q-P7 |
| `members|replicas` | Replicas | METRIC | count | Q-P2 sum |
| `members|primaries` | Primaries | METRIC | count | adapter: reporting members with `patroni_replica = 0` |
| `members|replicas_not_streaming` | Replicas Not Streaming | METRIC | count | Q-P6 |
| `replication|timeline_spread` | Timeline Spread (max - min) | METRIC | count | Q-P5 |
| `replication|max_lag_seconds` | Max Replica Lag | METRIC | seconds | adapter: max of member `replication|lag_seconds` |

### PostgresMember

- Identifiers: `namespace`, `scope`, `member` (Patroni `name` label, normally the pod name;
  StatefulSet pod names are stable, so no churn) `[UNVERIFIED]`.
- Name expression: `member`.
- Source: Q-P1 to Q-P4, Q-P7 (per-member part).
- Icon hint: TOOLSET GAP, same `database` hint as the cluster.

| Key | Label | Type | Data type | Source |
|---|---|---|---|---|
| `summary|role` | Role | PROPERTY | string | Q-P2: `replica` when 1, `primary` when 0 |
| `role|is_replica` | Is Replica | METRIC | 0/1 | Q-P2 |
| `replication|streaming` | Streaming | METRIC | 0/1 | Q-P3 |
| `replication|timeline` | Timeline | METRIC | count | Q-P1 |
| `replication|lag_seconds` | Replication Lag | METRIC | seconds | Q-P4 |
| `summary|reporting` | Reporting | METRIC | 0/1 | 1 when Q-P1 has the member now; 0 when Q-P7 shows it seen in the last hour but silent now |

Candidate Patroni series worth looking for in the authenticated pass, **not designed on**
(RULE-002; named from general Patroni knowledge, nobody has seen them here):
`patroni_primary`, `patroni_postgres_running`, `patroni_xlog_received_location`,
`patroni_xlog_replayed_location`. If they exist, an xlog byte-lag metric would replace
`pg_replication_lag_seconds` as the lag signal (it does not grow on an idle primary).

### WorkflowQueue

- Identifier: `namespace` of the Argo controller series `[UNVERIFIED]` (expected one
  per runtime).
- Name expression: `Argo workflow queue (namespace)`.
- Source: Q-Q1, Q-Q2, Q-Q3.
- Icon hint: TOOLSET GAP, need new hint `queue`: three stacked horizontal bars with a
  right-pointing arrow.

| Key | Label | Type | Data type | Source |
|---|---|---|---|---|
| `workflows|pending` | Pending Workflows | METRIC | count | Q-Q1 |
| `workflows|running` | Running Workflows | METRIC | count | Q-Q1 |
| `workflows|failed` | Failed Workflows (retained) | METRIC | count | Q-Q1 |
| `workflows|error` | Errored Workflows (retained) | METRIC | count | Q-Q1 |
| `workflows|minutes_since_queue_empty` | Minutes Since Queue Was Empty | METRIC | minutes | Q-Q2 (cap 1380) |
| `workflows|pending_min_2h` | Min Pending Over 2h | METRIC | count | Q-Q3 |
| `summary|queue_empty_window_exceeded` | Never Empty In 23h | PROPERTY | string | Q-Q2 empty result |

Known gap: a dead workflow holding a semaphore or mutex is not visible in any metric the
issue lists; Q-Q2 sees only the consequence (nothing drains).

### Totals

7 resource kinds (World, adapter instance, 5 data kinds), 5 parent-child relationships
plus 1 optional foreign edge, 42 metrics, 17 properties.

## Request mapping

| # | Request | API | Objects fed | Notes |
|---|---|---|---|---|
| 1 | Token | `POST /api/v1/identity/token` | none | cached per `expires_in` |
| 2 | Status | `GET /api/v1/status` | adapter instance | unauthenticated |
| 3 | Workload queries Q-W1..Q-W7 | `POST /api/v1/system/metrics` | PlatformWorkload | one request per query unless batching works |
| 4 | Runtime queries Q-R1..Q-R4 | same | ServicesRuntime, adapter instance | |
| 5 | Postgres queries Q-P1..Q-P7 | same | PostgresCluster, PostgresMember | |
| 6 | Queue queries Q-Q1..Q-Q3 | same | WorkflowQueue | |
| 7 | Family presence (hourly) | same | adapter instance | `count(max_over_time(<family metric>[24h]))` per family |

## Relationship to stock objects

**Default: standalone.** Everything lives under the pack's own World and
ServicesRuntime. No dependency on the stock pack being installed or healthy, which
matters because the stock services-runtime instance has been failing since 12-04
`[recon 2026-12-10]`.

**Optional edge, instance setting `link_stock_cluster`, default off in v1:**
`VMSP::VMSP_CLUSTER` → `ServicesRuntime` for the same host. Cost:

- The stock instance's only uniqueness identifier is `VMSP_API_HOST`; `CLUSTER_TYPE`,
  `VCF_UUID`, `VC_UUID` and `SERVICE_KEY` are `identType="2"` (not part of uniqueness)
  `[stock 9.1.1 describe.xml]`. Per lesson `cross-mp-foreign-key-uniqueness-flags.md`
  the adapter must not build that key by hand: it looks the resource up through the
  Suite API under the collector-injected instance credential, takes the real
  `resourceKey` with each identifier's `isPartOfUniqueness` flag, and pushes the edge
  additively (`parentForeign`), per `cross-mp-stitch-cp-identity-and-edge-mechanics.md`.
  The factory framework already has this layer (`AmbientCredential`,
  `SuiteApiStitchClient`, `RelationshipBuilder`).
- Matching risk: our configured host must equal `VMSP_API_HOST` exactly (FQDN case, no
  IP). A mismatch drops the edge silently. The adapter logs match / no-match at INFO
  every hour.
- Where the `VMSP` kind does not exist (8.18, 9.0) the lookup returns nothing and the
  feature is a no-op.
- Not offered in v1: PostgresCluster ↔ stock `pgdatabase` and workload ↔ stock pod
  kinds. Stock identifiers there are inventory UUIDs (`componentUUID`,
  `componentServiceUUID`, `componentServiceInstanceUUID`) `[stock 9.1.1]`, which PromQL
  labels do not carry with `enrich: false`. Linking would need the inventory API
  (`GET /api/v1/components/{id}/inventory`) and name matching, or `enrich: true` labels
  whose shape is unverified. Revisit after the authenticated pass.

---

# Deliverable 2: alert design

Wait and cancel cycles are 5-minute collection cycles. Every new metric key (Group B,
and the Group A super metric) only fires from its second sample, so "no alerts yet" is
not a finding until two collections plus about 5 minutes have passed (lesson
`new-metric-alerts-need-two-samples.md`).

## Group A: supplemental alerts on stock VMSP keys (can ship now)

Content on adapter kind `VMSP`, 9.1 only. Uses only keys recon verified with data on
prod. Installed by REST sync (Ops assigns symptom ids, later edits update by name, ids
are never deleted and recreated).

**TOOLSET GAP (blocks A4, A5, A6).** The node status keys are string-valued metrics:
describe declares `status|*` on `vmsp-platform-node` as `dataType="String"`, non-property
`[stock 9.1.1]`, recon saw `status|kubelet_not_ready` as `Yes`/`No` `[recon]`, and the
stock disk-pressure symptom uses `type="metric" valueType="string" value="Yes"`
`[stock 9.1.1 alertdefs.xml]`. The factory symptom loader's `metric_static` always emits
`valueType: NUMERIC` and `property` emits a property condition
(`src/vcfcf_core/symptoms/loader.py`). Needed: a string-valued metric condition (wire:
`CONDITION_HT` with `valueType: STRING`, and the content-XML equivalent
`type="metric" valueType="string"`). Spawn `tooling` before authoring A4 to A6.

**Key case.** Recon saw pod readiness data under `summary|Status` (capital S) while
describe declares `summary|status` `[recon]`. Symptoms use the key that carries data,
`summary|Status`; confirm on prod before authoring (checklist item S1).

**Leftover pods.** 14 pod objects read `summary|Status = 0.0` today, believed evicted
or stale leftovers `[recon, per brief]`. With stock keys alone a leftover cannot be told
from a real outage. The design therefore leans on the service-level shortfall (A1),
which leftovers do not affect (configured counts StatefulSet/Deployment replicas and
available counts ready pods), and scopes the pod-level alert (A2) to kinds with no
leftovers at install time.

| ID | Alert | Target kind(s) | Symptom (key, condition) | Wait / cancel | Criticality | Badge | False-positive risk |
|---|---|---|---|---|---|---|---|
| A1 | `[VCF CF] VMSP Service Running Fewer Instances Than Configured` | the 6 service kinds that carry `instances|*` data `[recon]` (exact list re-pulled at authoring) | needs super metric `[VCF CF] VMSP Instances Missing` = `${this, metric=instances|configured} - ${this, metric=instances|available}`, assigned to those 6 kinds and enabled in the policy. Symptom per kind: SM key `GT 0` | 3 / 2 | Symptom-based: SM symptom is WARNING; a second per-kind symptom `instances|available EQ 0` (CRITICAL) marks a fully down service | Health | Rolling restarts and upgrades (15-minute wait covers normal rollouts). For `pgdatabase`, available counts only `vidb-postgres-instance.*` pods `[stock 9.1.1]`, so the Fleet LCM DB has no data and A1 does not cover it. |
| A2 | `[VCF CF] VMSP Pod Not Ready` | pod kinds among the 16 with `summary|Status` data, **minus** kinds that have a pod reading 0 for more than 24 h at install time | `summary|Status EQ 0` | 6 / 2 | WARNING | Health | Leftovers, which is why kinds carrying them are held back until cleaned up. Crash-looping pods flap; the 30-minute wait and cancel 2 dampen it. |
| A3 | `[VCF CF] VMSP Component Backup Failed` | `VMSP_CLUSTER` (one alert) | symptom set ANY: SELF `backup|componentBackupFailed GT 0` on `VMSP_CLUSTER`; DESCENDANT `backup|componentBackupFailed GT 0` on each of the 9 component kinds `[recon]` (so the alert lists the component) | 1 / 1 | WARNING | Health | The key is a 24 h `increase` `[stock 9.1.1]`: one failed attempt keeps the alert up for 24 h even after a successful retry. It clears 24 h after the last failure even if backups never succeed again, so it complements, not replaces, the stock "missing recent successful backup" alert on `vsp`. |
| A4 | `[VCF CF] VMSP Node Not Ready` | `vmsp-platform-node` | `status|kubelet_not_ready EQ "Yes"` (string metric, TOOLSET GAP) | 3 / 2 | CRITICAL | Health | Low. Blind spot: the query is `Ready status='false'` `[stock 9.1.1]`, so a node whose Ready condition is `Unknown` (kubelet unreachable, node down) reads `No`. Candidate second symptom on `status|status_15min`, which has data `[recon 12-10]` but whose string values are unknown (checklist S3). |
| A5 *(addition)* | `[VCF CF] VMSP Node Memory Pressure` | `vmsp-platform-node` | `status|memory_pressure EQ "Yes"` (string metric, TOOLSET GAP; value spelling inferred from the stock disk-pressure symptom) | 3 / 2 | WARNING | Health | Low; kubelet starts evicting under memory pressure, which is how leftover pods are born. |
| A6 *(addition)* | `[VCF CF] VMSP Node Kernel Deadlock` | `vmsp-platform-node` | `status|kernel_deadlock EQ "Yes"` (string metric, TOOLSET GAP) | 1 / 2 | CRITICAL | Health | Low; condition is set by a node problem detector. |
| A7 *(addition)* | `[VCF CF] VMSP Pod Memory Near Limit` | the 16 pod kinds | `memory|utilizationVsLimits GT 90` `[recon: key on pods]` | 3 / 3 | WARNING | Risk | Pods with no memory limit produce no value (no alert, not a false positive). Workloads that run hot by design will sit near 90; tune per kind after a week. |

Recommendations (one per alert, `[VCF CF] VMSP ...`), short form:

- A1: "A service on the services runtime is running fewer ready instances than
  configured. Open the service's child pods to find the one not ready. If a Postgres
  service is short, check replica health before any lifecycle operation."
- A2: "A pod has been not ready for 30 minutes. If the pod is an evicted leftover (no CPU
  or memory data since it went not ready), it can be cleaned up and the alert cancelled;
  otherwise check the service and node."
- A3: "A component backup failed in the last 24 hours. Check the component's backup
  history in the services runtime; repeated failures will leave the stock 'missing
  recent successful backup' alert raised."
- A4 to A6: node condition text in the style of the stock disk-pressure recommendation.
- A7: "A pod is above 90% of its memory limit and will be OOM-killed if it grows."

Count: 1 super metric, up to 51 symptoms (A1 12, A2 up to 16, A3 10, A4 to A6 3, A7 16),
up to 42 alerts, 7 recommendations. A7 and A2 are the bulk; trimming A7 to opt-in is an
open question.

## Group B: alerts on the companion pack's objects

All content ships inside the pak with ids minted once. Names `[VCF CF] VMSP Health ...`.

| ID | Alert | Target kind | Symptom(s) | Wait / cancel | Criticality | Badge | False-positive risk |
|---|---|---|---|---|---|---|---|
| B1 | Container OOM-Killed | PlatformWorkload | `oom|new_oom_last_hour GT 0` | 1 / 1 | WARNING | Health | Low. Misses a second OOM in the same container within an hour of an older one (the `offset 1h` series still exists); B2 covers the loop. Disappears when the timestamp query (Q-W5 alternative) is available. |
| B1r | Container OOM-Killed (any namespace) | ServicesRuntime | `oom|new_oom_last_hour_all_namespaces GT 0` | 1 / 1 | WARNING | Health | Duplicates B1 for in-scope workloads (accepted; B1r exists for product and agent pods outside the scope). |
| B2 | Container OOM Loop | PlatformWorkload | `oom|oom_and_not_ready GT 0` | 2 / 2 | CRITICAL | Health | Low. Sticky last-terminated reason plus a pod that is not ready is the loop signature. |
| B3 | Platform Workload Pods Missing | PlatformWorkload | `pods|missing GT 0` | 3 / 2 | WARNING | Health | Rollouts longer than 15 min; DaemonSets during node replacement. Evicted leftovers are excluded server-side by `{{LIVE}}`. |
| B3c | Platform Workload Down | PlatformWorkload | ALL: `pods|ready EQ 0`, `pods|desired GT 0` | 2 / 2 | CRITICAL | Health | Workloads intentionally scaled to zero have `desired = 0` and do not fire. |
| B4 | Postgres Replica Not Streaming | PostgresMember | ALL: `role|is_replica EQ 1`, `replication|streaming EQ 0` | 3 / 2 | IMMEDIATE | Health | A replica re-initialising after failover for under 15 minutes. |
| B5 | Postgres Replica Lagging | PostgresMember | ALL: `role|is_replica EQ 1`, `replication|lag_seconds GT 300`; CRITICAL state at `GT 1800` | 3 / 2 | WARNING / CRITICAL | Health | High until verified: postgres_exporter style lag is "time since last replayed transaction" and grows on an idle primary. Mitigation: switch to xlog byte lag if those series exist; otherwise thresholds only after a week of baseline. |
| B6 | Postgres Timeline Mismatch | PostgresCluster | `replication|timeline_spread GT 0` | 3 / 2 | IMMEDIATE | Health | A failover moves members to a new timeline within seconds to minutes; the 15-minute wait absorbs it. |
| B7 | Workflows Pending For Hours | WorkflowQueue | `workflows|minutes_since_queue_empty GT_EQ 120` WARNING; `GT_EQ 360` CRITICAL | 1 / 1 | WARNING / CRITICAL | Health | A queue with steady turnover that never drains reads as "pending for hours". Workflow volume on a services runtime is low (lifecycle and backup), so a 2-hour non-empty queue is abnormal, but the first week must be watched. |
| B8 | Pack Collection Failed | adapter instance | `collection|failed EQ 1` CRITICAL; `collection|queries_failed GT 0` WARNING; `collection|source_stale EQ 1` CRITICAL; `collection|scrape_targets_down GT 0` WARNING | 2 / 1 (targets down 3 / 2) | per symptom | Health | Token rate limiting surfaces as `RATE_LIMITED` and counts as failed. A scrape target that is legitimately absent (scaled-down exporter) holds the warning; the list property names it. |
| B9 *(addition)* | Postgres Member Not Reporting | PostgresCluster | `members|not_reporting GT 0` | 3 / 2 | WARNING | Health | A member deleted on purpose reads "not reporting" for up to an hour, then drops out of the 1 h window. |
| B10 *(addition)* | Postgres Primary Count Abnormal | PostgresCluster | `members|primaries NOT_EQ 1` | 3 / 2 | CRITICAL | Health | Single-member clusters are fine (one primary). Fires during a failover window shorter than 15 min only if it persists. |
| B11 *(addition)* | Flux Objects Not Ready | ServicesRuntime | `flux|resources_not_ready GT 0` | 6 / 2 | WARNING | Health | Reconciles during upgrades; 30-minute wait. Labels unverified. |

No alert on `check_status_up` until we know what it measures.

The Ops-generic "Adapter instance is not receiving data" / "Objects are not receiving
data" alerts seen on the stock instance are not in the VMSP pak's own alertdefs
`[stock 9.1.1: absent from alertdefs.xml]`, so they are probably platform-provided and
should also cover this pack's instance `[inferred; checklist S6]`. B8 does not rely on
them.

### Incident coverage

| Incident (issue #381) | Group A today | Group B (companion pack) | How early |
|---|---|---|---|
| Kyverno background controller OOM loop, task secrets never copied, prechecks failed silently | Nothing (namespace excluded by stock, no Kyverno object) | B2 OOM loop (CRITICAL), B3/B3c pods missing; Q-W7 shows memory climbing toward the limit beforehand | B2 about 10 minutes after the loop starts (2 cycles) instead of at the next failed precheck. Requires `vmsp-policies` in scope (default) and kube-state-metrics exporting those pods `[issue]`. |
| Fleet LCM Postgres replica broken for days (not streaming, wrong timeline) | A2 only if that replica pod read not ready and its kind has no leftovers; A1 does not cover the Fleet LCM DB (no instances data) | B4 not streaming (IMMEDIATE), B6 timeline mismatch (IMMEDIATE), B5 lag | About 15 to 20 minutes instead of days. Requires Patroni metrics for the Fleet LCM cluster `[issue]`. |
| Argo workflows queued for days behind a lock held by a dead workflow | Nothing new (the stock "missing recent successful backup" alert on `vsp` is the existing side-effect signal, fired 11 times `[recon]`) | B7 WARNING at 2 h, CRITICAL at 6 h | Hours instead of days, and on the cause (queue) rather than the side effect (backups). Cannot name the dead lock holder. |
| VMSP agent OOM-killed during a precheck | Nothing (no agent resource in stock `[recon]`) | B1r any-namespace OOM (and B1 if the agent's namespace is in scope) | Next collection after the kill, under 5 minutes plus one cycle for a new key. |

---

# Deliverable 3: the stock-patch alternative (assessment only)

Nothing here is built, and no stock pak is modified or installed. Shipping a modified
Broadcom pak anywhere, or sending one outside sentania-labs, waits for the user.

### What the stock files show `[stock 9.1.1]`

- `VMSP/conf/resource-mapping-definitions.xml`: 67 nested `ResourceDefinition`
  (`resourceKind`, `vmspComponentType` = `component` | `componentService` |
  `componentServiceInstance` | `platformNode` | `servicesPlatformVolume`) → 206
  `MetricGroup` (`groupKey`, `isInstanced`, always `false`) → 1026 `Metric`
  (`metricKey`, `metricUnit`, `isProperty`, `vmspMetricKey` = the PromQL). No
  definition exists for `VMSP_CLUSTER`; its metrics (backup totals, availability counts)
  come from adapter code.
- The adapter keys every resource on inventory ids and binds series to resources from
  labels the server adds when `enrich=true` (map §What `enrich` does). Generic per-pod
  queries end in `sum by(namespace, pod, node)`; component queries are bound by a
  `component_type` label, and stock forces one in with
  `or on() label_replace(vector(0), 'component_type', 'vsp', ...)` on the `vsp` backup
  query; the `pgdatabase` `available` query injects a `statefulset` label with
  `label_replace(vector(1), 'statefulset', 'vidb-postgres-instance', '', '')`. So the
  server-side binder accepts series carrying the right grouping label even when no
  inventory id is in the PromQL output `[inferred from these two patterns]`.
- `describe.xml` declares each kind's attributes; a new mapping metric needs a matching
  `ResourceAttribute` (and a `resources.properties` name key).
- The stock alerts are generated: `alertdefs/generate_alertdefs_from_functional_spec.py`
  turns a "functional spec" CSV into `content/alertdefs/alertdefs.xml` plus resource
  strings, validating each row's resource kind and metric key against describe.xml. CSV
  columns begin `Violation Name, Ops Resource Name..., Ops Resource Kind Key..., Violation
  Criticality, Metric Display Name..., Metric Key Used in Ops, Condition Operator,
  Threshold Value, Wait Cycle, Cancel Cycle, Recommendation, ...` followed by the
  alert-level columns. The existing platform alerts (node disk pressure, volume usage,
  backup missing) came out of this pipeline.

### Additions mapped onto the stock files

| Addition | Where it would go | Config-only or code | Confidence |
|---|---|---|---|
| All Group A alerts | Rows in the functional-spec CSV, regenerated `alertdefs.xml` | Content only | High (same pipeline produced the stock string-metric disk-pressure symptom) |
| Fleet LCM DB `instances|available` / `configured` | `pgdatabase` `MetricGroup instances`: widen the `vidb-postgres-instance.*` pod regex and `vidb-postgres.*` statefulset regex, or add a Fleet LCM definition; 9.1.2 already has a `vcf-fleet-lcm-db` resource `[recon]` that 9.1.1's file does not map | Config-only | Medium (needs the 9.1.2 mapping file and the Fleet DB pod and statefulset names) |
| Patroni member metrics (role, streaming, timeline, lag) on Postgres pods | New `MetricGroup replication` on `pgdatabase-resource` (and the Fleet LCM DB pod kind in 9.1.2), queries Q-P1..Q-P4 shaped `... by (namespace, pod)` so the binder maps them like other per-pod series; matching `ResourceAttribute`s | Config-only | Medium (depends on Patroni series carrying `namespace` and `pod`) |
| Cluster-level timeline spread, replicas not streaming, members not reporting | New metrics on `pgdatabase` (componentService) shaped like the existing `available` query (`sum by (namespace, cluster_name)` plus the `statefulset` label injection) | Config-only | Medium |
| OOM signals on existing product pods | New metrics in each pod kind's `summary` group: Q-W5/Q-W6 restricted to that kind's pods with the stock namespace filter and `sum by(namespace, pod, node)` | Config-only | Medium-high (same shape as the existing `summary|status` query) |
| Pod memory near limit | Already collected (`memory|utilizationVsLimits`); alert only | Content only | High |
| Node Ready=Unknown | New `platformNode` metric `kube_node_status_condition{condition='Ready', status='unknown'}` | Config-only | High |
| Workflow queue (pending, minutes since empty) | New `MetricGroup workflows` on `vsp` (the platform component in `vmsp-platform`), queries Q-Q1..Q-Q3 with `label_replace(..., 'component_type', 'vsp', ...)` to bind | Config-only | Low-medium (binding by injected `component_type` is inferred from one stock query) |
| Runtime-wide OOM count, Flux, `check_status_up` | No mapping slot for `VMSP_CLUSTER`; either hang them on `vsp` the same way, or add cluster aggregation in code | Config-only on `vsp`, code on `VMSP_CLUSTER` | Low-medium / High |
| Platform workloads (Kyverno, Argo controller, Flux controllers, VMSP agent) as objects | Not expressible: the adapter creates resources only from the inventory API (`/api/v1/components`), and those namespaces are probably not in it (map gap 5). Needs either a server-side inventory change on the runtime or adapter code that discovers resources from PromQL labels | Code (adapter or runtime) | High that code is needed |
| Relaxing the generic namespace filter | Edit the `namespace!~'vmsp-platform|kube-system|vmsp-policies|...'` regex in 491 queries | Config-only, but ineffective unless the inventory knows those pods (unmatched series are probably dropped, map gap 2) | Low that it helps on its own |
| Collection health (explicit error text, per-query failure counts, absent is not zero) | `MetricCollector` / adapter status reporting | Code | High |
| User-supplied credential (OAuth client or password grant) | `VSP_IS_CRED` is system managed; adding a user-facing grant is describe plus code, and arguably out of scope for the vendor pack | Code | High |
| Stock defect: node `cpu|cpu_usage` uses `mode!='ideal'` | One-word fix in the `platformNode` `cpu` group | Config-only | High |

### Verdict

About two thirds of the additions are expressible as mapping-file, describe.xml and
alert-CSV changes alone: everything Postgres, OOM on product pods, node conditions, and
all alerts. The parts that need code are the platform-workload objects (the most
important for the Kyverno and agent incidents), cluster-level aggregation on
`VMSP_CLUSTER`, and collection health. The workflow-queue placement on `vsp` is plausible
but rests on one inferred binding pattern.

### Proposal outline for the vendor

1. Problem: the four incidents and what the stock pack saw (issue #381 text).
2. Config-only patch set: mapping-file `MetricGroup` fragments and describe
   `ResourceAttribute`s generated from the query catalog above, plus functional-spec CSV
   rows generated from the alert catalog.
3. Code asks: platform-namespace resources (from PromQL labels or a runtime inventory
   change), cluster aggregation, explicit collection errors.
4. Evidence: the companion pack running on our prod showing the same signals.

### One source, two outputs

The pak repo carries `catalog/queries.yaml` (the Q-* table: id, PromQL, macros, target
kind, metric key, unit, labels depended on) and `catalog/alerts.yaml` (the A-*/B-* table).
The companion adapter loads `queries.yaml` from its `conf/` at runtime, the same
data-driven pattern as the stock mapping file. A small renderer (a later `tooling` task,
not part of v1) emits the vendor fragments: mapping-file XML per target kind and CSV rows
in the functional-spec column order. Group A content YAML and Group B pak content are
authored from `alerts.yaml`, so the alert text, thresholds and cycles are written once.

---

# Must verify in the authenticated pass

Runtime queries, each sent as `POST /api/v1/system/metrics` with
`{"enrich": false, "requests": [{"resourceType": "component", "queries": ["<q>"]}]}`
unless noted. Record label sets, series counts, sample values.

| # | What | Exact query or call |
|---|---|---|
| V1 | Token shape, lifetime, claims, password grant | `POST /api/v1/identity/token` with each grant; record `expires_in`, `token_type`, JWT `aud`/`acct`/`authorization_details`; whether `password` needs `client_secret` |
| V2 | Response envelope, `enrich:false` vs `true` labels, NaN form | `count(up)` with `enrich:false`, then `enrich:true` |
| V3 | Several queries per request | one request with `queries: ["count(up)", "count(kube_pod_owner)"]`; then two `requests[]` entries |
| V4 | Invalid PromQL error shape, any limits | `count(up` (broken) and a large query `kube_pod_owner` (series cap, timeout) |
| V5 | Evicted-pod filter exists | `count by (phase) (kube_pod_status_phase == 1)` and `count by (reason) (kube_pod_status_reason == 1)` |
| V6 | Owner labels and Deployment mapping | `kube_pod_owner{namespace=~'vmsp-platform|vmsp-policies|kube-system|istio-ingress'}` (expect `owner_kind`, `owner_name`), `count(kube_replicaset_owner)` |
| V7 | Workload discovery labels | `kube_deployment_spec_replicas{namespace=~'vmsp-policies|kube-system'}`, `kube_statefulset_replicas{namespace='vmsp-platform'}`, `kube_daemonset_status_desired_number_scheduled` |
| V8 | Which namespaces exist and hold the issue's components | `count by (namespace) (kube_pod_info)` and `kube_pod_info{pod=~'.*(kyverno|argo|flux|agent).*'}` (finds the VMSP agent's namespace) |
| V9 | OOM series labels and stickiness | `kube_pod_container_status_last_terminated_reason{reason='OOMKilled'}`; also `count(kube_pod_container_status_last_terminated_timestamp)` |
| V10 | Not-ready platform pods, leftover share | `kube_pod_status_ready{condition='false', namespace=~'vmsp-platform|vmsp-policies|kube-system'} == 1`, then the same `{{LIVE}}`-filtered |
| V11 | Patroni labels and coverage (Fleet LCM, vidb, others) | `patroni_postgres_timeline`, `patroni_replica`, `patroni_postgres_streaming` (expect `scope`, `name`, `namespace`, `pod`); `count by (__name__) ({__name__=~'patroni_.*'})` |
| V12 | Lag metric source and labels | `pg_replication_lag_seconds`; `count by (__name__) ({__name__=~'pg_replication.*|pg_stat_replication.*'})` |
| V13 | Timeline spread works | Q-P5 as written |
| V14 | Argo gauge labels | `argo_workflows_gauge` (expect `phase`, maybe `status`, `namespace`); `count by (__name__) ({__name__=~'argo_workflows_.*'})` |
| V15 | Queue-empty query | Q-Q2 and Q-Q3 as written |
| V16 | Flux labels | `flux_resource_info` |
| V17 | What `check_status_up` is | `check_status_up`; `count by (__name__, job) ({__name__=~'check_.*'})` |
| V18 | Scrape health and retention | `up`; `count_over_time(up[25h])` on one series (retention one day `[issue]`) |
| V19 | Restart counts and Kyverno absent | `count(kube_pod_container_status_restarts_total)`, `count({__name__=~'kyverno_.*'})` |
| V20 | Inventory covers platform namespaces? | `GET /api/v1/components` |
| V21 | Automation runtime has the same families | V11, V14, V16 against `vcf-lab-automation-runtime` |
| V22 | 9.1.2 stock pak deltas | read the prod 9.1.2 mapping file (namespace filter, `enrich`, Fleet LCM DB definition) |

Suite API checks on prod (read-only, ops-recon), needed for Group A:

| # | What | How |
|---|---|---|
| S1 | Pod readiness key case | `GET /api/resources/{pod id}/statkeys` on one pod per kind: does `summary|status` (lower case) exist next to `summary|Status`? |
| S2 | Exact list of the 16 pod kinds, the 6 service kinds and the 9 component kinds with data | `/api/resources?adapterKind=VMSP` + `/stats/latest` per kind |
| S3 | String values of node status keys | `/stats/latest` for `status|memory_pressure`, `status|kernel_deadlock`, `status|status`, `status|status_15min` on each node |
| S4 | The 14 zero-ready pods: kinds, how long at 0, whether they still get CPU/memory samples | `/stats` history for `summary|Status`, `memory|utilizationVsLimits` |
| S5 | `VMSP_CLUSTER` is an ancestor of component kinds (A3 DESCENDANT set) | `/api/resources/{cluster id}/relationships` |
| S6 | Whether the platform "not receiving data" alerts apply to any adapter kind | `/api/alertdefinitions?adapterKind=...` for those names |
| S7 | Collector reachability to the runtime host from each devel collector | test connection from a devel adapter instance |

---

# Open questions for the user

1. **Tier.** Default Tier 2 Java SDK. Alternative: run the two MPB checks first (cheap
   loop, needs a `tooling` change for a logout-less login) and go Tier 1 if they pass and
   you accept adapter-level-only failure reporting and no stock link.
2. **Credential.** Default one credential kind taking either an OAuth client or a
   password grant. Alternatives: OAuth client only (cleanest, if your recipe produces a
   dedicated client), or password grant only with `admin@vsp.local` (breaks on every
   Fleet Management rotation).
3. **Runtimes.** Default both, one instance each. Alternative: services runtime only.
4. **Namespace scope.** Default `vmsp-platform|vmsp-policies|kube-system|istio-ingress`.
   Alternatives: all namespaces (about 100+ workloads, duplicates stock pods for
   product components), or a smaller list once V8 shows where Kyverno, Argo, Flux and
   the agent live.
5. **Pod granularity.** Default workload objects with pod lists. Alternative: per-pod
   objects for StatefulSet pods only (stable names) in addition.
6. **Stock link.** Default off in v1. Alternative: on by default where the `VMSP` kind
   exists.
7. **Group A pod-not-ready and leftovers.** Default: A1 service shortfall enabled; A2
   only for kinds with no leftovers at install. Alternatives: ship A2 on all 16 kinds
   after the 14 leftovers are cleaned up on the runtime, or skip A2 and rely on A1 plus
   Group B.
8. **Group A size.** Default includes A7 (pod memory near limit) on 16 kinds. Alternative:
   drop A7 or ship it on the Postgres and platform-adjacent kinds only.
9. **Group A additions.** A5 node memory pressure, A6 kernel deadlock, A7 memory near
   limit are beyond the issue. Keep all, some, or none?
10. **Group B additions.** B9 member not reporting, B10 primary count, B11 Flux not ready
    are beyond the issue. Keep all, some, or none?
11. **Group A delivery.** Default standalone factory content bundle (REST sync, Ops
    assigns ids). Alternative: carry Group A inside the companion pak (one install, but
    pak content with fixed ids on a foreign kind, and it duplicates names if the bundle
    was installed first).
12. **Thresholds.** B5 lag 300 s / 1800 s, B7 120 / 360 minutes, A7 90%. Change any?
13. **Dev path.** Default: iterate on devel, devel_8_18 and devel_9_1 against the prod
    runtime host, prod gets only a frozen build. Needs the runtime credential usable from
    those collectors. Acceptable, or do you need a prod soak (which means a permanent
    `vcfcf_vmsp_health_dev` kind on prod)?
14. **Vendor proposal.** Want the catalog-to-vendor renderer (mapping-file fragments plus
    functional-spec CSV rows) in scope now, or after the pack works?
15. **Dashboards.** None in v1. Want one later (goes through the RULE-011 wireframe gate)?

---

## Notes

### TOOLSET GAPs raised

1. String-valued metric symptom condition (`CONDITION_HT` with `valueType: STRING`;
   content XML `type="metric" valueType="string"`). Blocks A4 to A6. Owner: `tooling`.
2. Icon hints `container` (PlatformWorkload), `database` (PostgresCluster,
   PostgresMember), `queue` (WorkflowQueue). Owner: `tooling`.
3. Only if Tier 1 is chosen: a login preset without a mandatory `logout` block,
   form-encoded login body with a Basic header. Owner: `tooling`.

### Proposed API pattern catalog entry (for the orchestrator)

- **Name:** PromQL proxy behind an OAuth token endpoint (VCF services runtime).
- **Signature:** `POST /api/v1/identity/token` (form, `client_secret_basic`), then
  `POST <metrics path>` with PromQL strings in a JSON body; response a list of
  `{metric: {labels}, value: "<scalar>"}`; instant queries, no timestamps.
- **Default model:** objects defined by label tuples, aggregation in PromQL, discovery
  queries separate from value queries, absent is not zero.
- **Real ambiguities:** grant type and who issues the client; namespace scope; workload
  vs pod granularity; stitch to the stock pack.
- **Framework gaps hit:** nested arrays (MPB), logout-less session login (factory MPB
  grammar), string-metric symptoms.

### Evidence handling

The stock pak was extracted to a fresh `/tmp` directory for reading only; nothing from it
was executed and nothing was copied into the repo beyond the short fragments quoted
above (the `label_replace` patterns, the namespace filter, the CSV column names).
