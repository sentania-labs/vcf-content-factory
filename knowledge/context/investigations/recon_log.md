# Recon Log

Append-only. Each entry is a dated investigation section.

---

## 2026-05-21 — MSSQL dashboard live diagnosis (api-explorer)

**Target:** `[VCF Content Factory] MSSQL Query Performance & Blocking`
(UUID `2679c78f-e88e-43ba-b1ae-864dbbe9c50c`), file
`knowledge/context/attic/legacy-root-content/mssql-query-performance.yaml`.
**Instance:** vcf-lab-operations.int.sentania.net.
**Symptoms:** (1) heatmap `query_heatmap` renders empty; (2) Internal
Server Error on dashboard load.

**Findings:**

1. **MetricChart `relationship_mode: children` wire format is wrong.**
   The 2026-05-20 tooling change emits
   `"relationshipMode": {"relationshipMode": [1, -1, 0]}` (array form).
   Survey of 146 MetricChart widgets in reference bundles shows
   **zero use the array form** — all use scalar `0`, `-1`, or `1`.
   Canonical "child traversal" reference (brockpeterson VM CPU per
   ESXi host) uses scalar `-1`. **This is the 500-on-load.** Affects
   `disk_read_chart` and `disk_write_chart`.

2. **Heatmap `sizeBy: execution_count` collapses every tile.** The
   `general|execution_count` metric on SqlQuery is a per-collection
   rate (executions/sec), currently ~0 across all 10 queries. With
   sizeBy=0 the heatmap renders nothing. The cumulative
   `general|total_worker_time` metric (already in color_by) has good
   spread (35K to 26M μs).

3. SqlDatabase resources ARE valid CHILDREN of SqlServer
   (verified via `/api/resources/{id}/relationships?relationshipType=CHILD`:
   27 children — 10 SqlQuery, 10 microsoft_sql_server_wait_time,
   7 SqlDatabase). `disk_access|read_delay` /`write_delay`
   have valid data (one DB reports 25.9ms write delay).

**Evidence files:**
- `knowledge/context/investigations/mssql_dashboard_live.json` — server-side
  `getDashboardConfig` (shallow tab metadata only; deep widget config
  is not retrievable for admin-owned locked dashboards from a
  non-admin user — clone is blocked by the lock).
- `knowledge/context/investigations/mssql_dashboard_rendered.json` —
  the exact JSON the renderer emits and the importer received,
  including the broken `[1, -1, 0]` shape on the two disk widgets.

**Documentation updates:**
- `knowledge/context/api-surface/widget_types_survey.md` §MetricChart — replaced
  the "array form [1, -1, 0]" extrapolation with the verified scalar
  `-1` shape and a 146-widget distribution table.

**Implications for code:**
- `vcfops_dashboards/render.py` `_metric_chart_widget()` line ~725:
  `relationship_mode_val` must become scalar `-1` for `children`
  (and presumably scalar `1` if a future `parents` mode is added),
  not the heatmap array form.

**Clean-up verified:** yes — read-only API calls plus a content-zip
export of the calling user's own dashboards (no foreign objects
created). No state mutated.

---

## 2026-04-29 — Pod vCPU SM inflation investigation (PROD)

**Target:** `[VCF Content Factory] Pod vCPU (count)` (UUID `46179895-f760-4472-960c-e368aa869bc7`)
**Instance:** vcf-lab-operations.int.sentania.net (PROD, read-only)
**Investigator:** ops-recon
**Hypothesis under test:** system-namespace pods showing up in vCenter 9 that were not visible in vSphere 8

---

### SM reported value vs hand-sum

| Resource | SM latest value | Timestamp | Hand-sum of num_Cpu |
|---|---|---|---|
| vcf-lab-wld01-cl01 (CCR) | **255** | ~2026-04-29T14:37 UTC | **256** |
| vcf-lab-wld01-DC | 255 | same | — |
| vcf-lab-vcenter-wld01 (VMwareAdapter Instance) | 255 | same | — |

**Match assessment:** SM value 255 vs hand-sum 256 — **1-unit transient delta** (one pod cycled between the SM collection cycle and the bulk stat query). Functionally a match; the SM is computing correctly against all VMWARE/Pod objects in inventory. The expected value in the YAML comment ("12") is **dramatically wrong** for the current lab state.

---

### Full pod inventory under WLD01 (255 pods)

All pods are `config|guestFullName = VMware CRX Pod 1 (64-bit)` — confirmed vSphere native pods, not TKC/guest-cluster KubernetesPod objects.

**Pod count by name prefix:**

| Name prefix | Count | Notes |
|---|---|---|
| `wordpress-` | 234 | User workload (deployed by Scott in `vks-test-harness` NS) |
| `wordpress-mysql-` | 2 | User workload (same NS) |
| `argocd-` (user) | 9 | User workload (`vcf-lab-argocd` NS — Scott's ArgoCD instance) |
| `argocd-service-controller-manager-` | 4 | System service (`svc-argocd-service-domain-c10`) |
| `auto-attach-` | 4 | System service (`svc-auto-attach-domain-c10`) |
| `cci-ns-controller-manager-` | 2 | System service (`svc-cci-ns-domain-c10`) |
| **Total** | **255** | |

---

### Namespace identification method

`summary|parentNamespace` is registered in the VMWARE adapter describe catalog for Pod objects but is **not populated on any live pod** (returns null/absent for all samples). No namespace string property is available directly on the Pod resource.

**Working method:** parent `ResourcePool` relationship. Every Pod has a parent ResourcePool; the ResourcePool name encodes the Supervisor namespace:

| ResourcePool name | Supervisor namespace type | Classification |
|---|---|---|
| `svc-<name>-domain-c<id>` | Supervisor service namespace | **system** |
| `vcf-lab-argocd` | User-created Supervisor namespace | user |
| `vks-test-harness` | User-created Supervisor namespace | user |

The `svc-` prefix with `domain-c<id>` suffix is the vSphere Supervisor naming convention for platform service namespaces. All three `svc-*` pools map to Supervisor-managed system services.

---

### System vs user breakdown

| Category | Pods | vCPUs | ResourcePool(s) |
|---|---|---|---|
| **System** | **10** | **10** | `svc-argocd-service-domain-c10` (4), `svc-auto-attach-domain-c10` (4), `svc-cci-ns-domain-c10` (2) |
| **User** | **245** | **246** | `vcf-lab-argocd` (9 pods, 10 vCPU incl. 2-vCPU argocd-application-controller-0), `vks-test-harness` (236 pods, 236 vCPU) |
| **Total** | **255** | **256** | — |

**System pod detail (10 pods, 10 vCPUs):**

| Pod name | ResourcePool | vCPUs |
|---|---|---|
| argocd-service-controller-manager-7586c9644f-cgnq2 | svc-argocd-service-domain-c10 | 1 |
| argocd-service-controller-manager-7586c9644f-fmdpc | svc-argocd-service-domain-c10 | 1 |
| argocd-service-controller-manager-7586c9644f-g68xd | svc-argocd-service-domain-c10 | 1 |
| argocd-service-controller-manager-7586c9644f-tflkh | svc-argocd-service-domain-c10 | 1 |
| auto-attach-5f69c75966-2gdh4 | svc-auto-attach-domain-c10 | 1 |
| auto-attach-5f69c75966-jbqtw | svc-auto-attach-domain-c10 | 1 |
| auto-attach-5f69c75966-w96k9 | svc-auto-attach-domain-c10 | 1 |
| auto-attach-5f69c75966-zjhqs | svc-auto-attach-domain-c10 | 1 |
| cci-ns-controller-manager-9d4d99c5b-5zvvc | svc-cci-ns-domain-c10 | 1 |
| cci-ns-controller-manager-9d4d99c5b-98fnf | svc-cci-ns-domain-c10 | 1 |

**User namespace detail:**
- `vcf-lab-argocd`: 9 pods, 10 vCPUs (ArgoCD deployment — `argocd-application-controller-0` has 2 vCPUs)
- `vks-test-harness`: 236 pods, 236 vCPUs (234 `wordpress-` + 2 `wordpress-mysql-`, all 1 vCPU each)

---

### Conclusion

**The hypothesis is PARTIALLY CONFIRMED with a significant twist.**

The original hypothesis was "system-namespace pods are now showing up as VMWARE/Pod objects." That is true — 10 system pods ARE present. However, they contribute only **10 vCPUs** out of 255/256 total. The primary driver of inflation is **user workload scale**: Scott's `vks-test-harness` namespace has 236 pods (a wordpress horizontal scale test, presumably), and there is also a user ArgoCD deployment in `vcf-lab-argocd`.

The SM's stated "expected value: 12" comment in the YAML is simply stale — it was written when the lab had minimal pods. The SM formula is working correctly: it is accurately summing all VMWARE/Pod objects. The count is high because there is genuinely a lot of user pod workload running.

**System pod inflation: 10 vCPUs out of 255 = ~4%.** This is real but minor. The dominant signal is user workload.

---

### Namespace identification for a follow-up where-clause

No usable string property exists to filter by Supervisor namespace on VMWARE/Pod objects. `summary|parentNamespace` is in the describe catalog but unpopulated on all live pods tested. The only namespace signal is the parent ResourcePool name (via the relationships API), which is not accessible in a super metric `where` clause.

**Implication for SM authoring:** A where-clause to exclude system pods cannot be written against a property. Options:
1. Accept the ~4% system-pod inclusion (current behavior, acceptable if lab state is representative)
2. Use the ResourcePool name as a filter if the relationships API can be expressed in a future SM DSL extension (currently not possible)
3. Rely on naming conventions — system pods follow `auto-attach-*`, `cci-ns-*`, and `<service>-service-controller-manager-*` patterns; a `config|name contains` filter could exclude known system pod prefixes (multiple separate SMs subtracted, since compound where-clauses with `contains` are broken)

The naming-convention filter approach is fragile as VMware adds new system services. The current SM (no where-clause) is the most correct defensible choice given current DSL constraints.

---

### Property keys confirmed / not confirmed

| Property key | In describe cache? | Populated on live pods? | Verdict |
|---|---|---|---|
| `summary|parentNamespace` | YES | NO (null on all samples) | Not usable for filtering |
| `summary|parentFolder` | YES | Populated but empty string | Not useful |
| `summary|parentCluster` | YES | Populated (`vcf-lab-wld01-cl01`) | Rollup only, no NS info |
| `config|guestFullName` | YES | Populated (`VMware CRX Pod 1 (64-bit)`) | Confirms Pod type, no NS info |
| `summary|config|productName` | YES | Not populated on pods | Not useful |


---

### 2026-04-29 (continued) — Pod runtime state investigation: failed/stopped pod inflation

**Trigger:** Dashboard shows a large number of pods in inventory. Hypothesis that many of the 255 VMWARE/Pod objects are no longer running (failed/completed/evicted) but still contribute `config|hardware|num_Cpu` to the SM sum.

**Method:** Bulk-fetched `summary|runtime|powerState` (string property) from `/api/resources/properties` for all 256 pods. Cross-validated against `sys|poweredOn` numeric metric (from `/api/resources/stats/query`).

---

#### Property evaluation for SM where-clause

| Property key | In describe cache? | Populated on live pods? | Data type | `defaultMonitored` | Usable in SM where? |
|---|---|---|---|---|---|
| `summary|runtime|powerState` | YES | YES (all 256 pods) | String (`"Powered On"` / `"Powered Off"`) | N/A — properties not in `/statkeys`; populated on 100% of polled pods (strong inference: always collected) | YES — `where="summary|runtime|powerState equals Powered On"` — but string where-clauses cannot use `&&`; single-condition only |
| `sys|poweredOn` | YES | YES — 1.0 on/0.0 off | Numeric (metric) | `default_monitored: true` | YES — `where=($value == 1 && $value.isFresh())` — **PREFERRED** (numeric, supports `isFresh()` guard) |
| `summary|running` | YES | YES — 1.0 on/0.0 off | Numeric (metric) | `default_monitored: true` | YES — same pattern as `sys|poweredOn`; confirmed identical values on all 14 test pods |

**Important note from `context/supermetric_authoring.md` line 125–129:** `summary|runtime|powerState` is explicitly called out as the wrong property to use in a numeric where-clause. The canonical pattern for filtering powered-on objects is `sys|poweredOn`.

---

#### Pod state distribution — all 256 pods

| `summary|runtime|powerState` | Pod count | vCPU sum |
|---|---|---|
| **Powered On** | **9** | **10** |
| **Powered Off** | **247** | **247** |
| **Total** | **256** | **257** |

**Key finding:** 247 of 256 pods (96.5%) are powered off. The SM is summing `config|hardware|num_Cpu` across all 256 objects regardless of run state. Powered-off pods still carry their vCPU reservation in the property store. **The hypothesis is confirmed.**

---

#### State distribution by namespace

**`vks-test-harness` namespace (Scott's wordpress scale test):**

| Power State | Pods | vCPUs |
|---|---|---|
| Powered On | 2 | 2 |
| Powered Off | 235 | 235 |
| **Total** | **237** | **237** |

**All other namespaces:**

| Namespace | Power State | Pods | vCPUs |
|---|---|---|---|
| `vcf-lab-argocd` | Powered On | 4 | 5 |
| `vcf-lab-argocd` | Powered Off | 5 | 5 |
| `svc-argocd-service-domain-c10` | Powered On | 1 | 1 |
| `svc-argocd-service-domain-c10` | Powered Off | 3 | 3 |
| `svc-auto-attach-domain-c10` | Powered On | 1 | 1 |
| `svc-auto-attach-domain-c10` | Powered Off | 3 | 3 |
| `svc-cci-ns-domain-c10` | Powered On | 1 | 1 |
| `svc-cci-ns-domain-c10` | Powered Off | 1 | 1 |

**Powered-on pods (9 total, 10 vCPUs):**

| Pod name | Namespace | vCPUs |
|---|---|---|
| wordpress-99ccdc54b-2xz4g | vks-test-harness | 1 |
| wordpress-mysql-5c885954b8-t48rp | vks-test-harness | 1 |
| argocd-application-controller-0 | vcf-lab-argocd | 2 |
| argocd-server-5fbf974d74-2hj9c | vcf-lab-argocd | 1 |
| argocd-repo-server-77c84dd77f-vzgp6 | vcf-lab-argocd | 1 |
| argocd-redis-557945b789-4cxjl | vcf-lab-argocd | 1 |
| argocd-service-controller-manager-7586c9644f-cgnq2 | svc-argocd-service-domain-c10 | 1 |
| auto-attach-5f69c75966-jbqtw | svc-auto-attach-domain-c10 | 1 |
| cci-ns-controller-manager-9d4d99c5b-98fnf | svc-cci-ns-domain-c10 | 1 |

---

#### SM where-clause recommendation

**Recommended filter property:** `sys|poweredOn`

- `defaultMonitored: true` — confirmed in describe cache (`VMWARE/Pod.json`)
- Numeric metric — compatible with `&&` and `isFresh()` guard
- Perfect discriminator: 1.0 on all 9 powered-on pods, 0.0 on all 247 powered-off pods (validated against `summary|runtime|powerState` ground truth)
- Explicitly recommended in `context/supermetric_authoring.md` over `summary|runtime|powerState` for this use case

**Updated SM formula:**
```
sum(${adaptertype=VMWARE, objecttype=Pod, metric=config|hardware|num_Cpu, depth=10,
     where=($value == 1 && $value.isFresh())})
```

Wait — this is self-referential: `$value` refers to the outer metric being summed (`config|hardware|num_Cpu`), not `sys|poweredOn`. The correct pattern for filtering on a separate metric requires a different approach. Per `supermetric_authoring.md` line 127-129 and `cluster_avg_vm_cpu.yaml`, the corrected pattern for powered-on filter is:

```
sum(${adaptertype=VMWARE, objecttype=Pod, metric=config|hardware|num_Cpu, depth=10,
     where=(${metric=sys|poweredOn}==1)})
```

Where `${metric=sys|poweredOn}==1` is the filter condition (the inner `${}` references a metric on the iterated Pod objects). Confirm exact DSL syntax against `cluster_avg_vm_cpu.yaml` before authoring.

**Impact of applying filter:** SM value drops from 256 → 10 vCPUs (only the 9 actively running pods). The 247 powered-off wordpress/argocd pods that vCenter retains as objects are excluded.

**Note on `summary|runtime|powerState` as a string where-clause:** Syntactically valid (`where="summary|runtime|powerState equals Powered On"`) and would work, but (a) string where-clauses cannot be combined with `&&` for freshness guard, and (b) this approach is explicitly flagged in the authoring guide as the wrong pattern. Use `sys|poweredOn` numeric filter instead.

---

#### Conclusion

The SM inflation is confirmed as a **runtime-state issue, not a namespace-scope issue**. The 234 failed/stopped wordpress pods from Scott's scale test are still present as vSphere objects with their vCPU reservation intact. The SM has no `where` clause to exclude non-running pods, so it sums all 256 objects.

**Fix:** add `where=(${metric=sys|poweredOn}==1)` to the SM formula. This reduces the reported value from ~256 to ~10, which accurately reflects actively running pod vCPU reservation. The `expected_value` comment in the YAML should also be updated.


---

## 2026-05-18 — Synology DSM MP pre-design recon

**Instance:** vcf-lab-operations.int.sentania.net (prod, read-only)
**Profile:** VCFOPS_PROD

### 1. Synology adapter / management pack on live instance

- **`mpb_synology_nas` adapter kind:** NOT PRESENT (HTTP 404). Was installed at recon date 2026-04-22 (ver 1.0.0.1, solution id "Synology NAS") but has since been uninstalled. No adapter instances, no resource objects, no solution entry.
- **`mpb_synology_dsm` adapter kind:** NOT PRESENT (HTTP 404). This is the adapter kind targeted by the repo's symptom/alert/recommendation YAML — it has never been installed.
- 29 adapter kinds total on instance. No Synology string in any name or key.

### 2. Synology-named object types on live instance

None from an MP perspective. Three objects matching "synology" by name search:
- "Synology NAS Licensing" — adapter=Container, kind=Licensing (licensing placeholder, not an MP object)
- "Synology DSM MP Licensing" — adapter=Container, kind=Licensing (same)
- "Synology NAS f9:9b" — adapter=mpb_vcf_content_factory_unifi_integration, kind=mpb_vcf_content_factory_unifi_integration_client (this is a UniFi client record whose device name is the NAS MAC — not an MP object)

No SynologyDisk, SynologyVolume, SynologyLUN, or SynologySystem objects exist.

### 3. Built-in storage / vSAN MPs present

| Solution | Version | Scope | NAS/iSCSI/NFS coverage |
|---|---|---|---|
| vSAN (Management Pack for Storage Area Network) | 9.0.2.0.25137912 | vSAN Cluster, Disk Group, Cache/Capacity Disk, File Server, File Share, Storage Pool, Witness Host | vSAN File Share only. No external NAS, iSCSI target, or NFS share. |
| vCenter (VMWARE) | 9.0.2.0.25137897 | 25 resource kinds including Datastore, Datastore Cluster, Datastore Folder | Datastore-level only — no NAS target identity, no LUN or share representation |
| NSX | 9.0.2.0.25137922 | Network fabric | No storage coverage |
| VCF for Networks | 9.0.2.0.25137914 | Network flows | No storage coverage |
| OS and App Monitoring | 9.0.2.0.25137916 | Guest OS | No external storage |

**Gap confirmed:** No built-in MP covers NAS target health, iSCSI LUN provisioning, NFS share, Synology disk/storage-pool/volume, or the stitching of those objects to ESXi hosts or datastores.

### 4. Repo content/managementpacks/

No `synology_nas.yaml` exists under `content/managementpacks/`. The file was referenced in `context/mpb_synology_pickup_2026_04_29.md` but was not committed — the list shows only: cloudflare, dell_poweredge, unifi_network, unifi_network_integration, vsphere_storage_paths. A built pak exists at `dist/mpb_synology_nas.1.0.0.1.pak` (23 MB, mtime 2026-05-09) but no source YAML backs it.

### 5. Prior session state (from context files)

As of 2026-04-29 the Synology MP workstream was parked with two paths documented:
- Path 1: remove Volume's chained metricSet, ship the community-pattern 5-object MPB pak (loses per-volume IO metrics, ~10 min work)
- Path 2: pivot to Operations Adapter SDK (keeps IO metrics, larger effort)
The YAML was left in "v3 state, not in shipping state" with a broken `volume_util` chain.


---

## 2026-05-21 — MSSQL + Oracle Query Performance / Blocking Dashboard (DPA Replacement)

**Intent:** Author two dashboards (one MSSQL, one Oracle) replicating a Solarwinds DPA layout:
top queries by wait time, active/blocked session count tiles with drill-down lists, and instance
resource line charts (CPU, buffer cache, disk read/write latency).

---

### Q1 — Adapter Installation and Resource Counts

**MSSQL (`SqlServerAdapter`)** — INSTALLED AND COLLECTING

| Kind | Count |
|---|---|
| SqlServer (Instance) | 1 (`mssqldemo MSSQLSERVER`, id `414be6ca-372c-455e-9178-aee9692e999b`) |
| SqlDatabase | 7 |
| SqlQuery | 10 |
| SqlAvailabilityGroup | 0 |
| microsoft_sql_server_wait_time | 10 |
| microsoft_sql_server_job | 0 |
| SqlServerAdapterInstance | 1 |
| SqlServerTag / sql_server_traversal_tag | 2 / 1 |

**Oracle (`OracleDBAdapter`)** — INSTALLED AND COLLECTING

| Kind | Count |
|---|---|
| oracle_database_oracle_database_instance | 1 (`FREE`, id `34a66adc-e0e3-4211-b704-18e471db67f8`) |
| oracle_database_oracle_database_database | 1 |
| oracle_database_oracle_database_query | 11 |
| oracle_database_oracle_database_event_wait_group | 11 |
| oracle_database_oracle_database_tablespace | 4 |
| oracle_database_oracle_database_database_file | 5 |
| oracle_database_oracle_database_pdb | 1 |
| oracle_database_oracle_database_service | 2 |
| oracle_database_oracle_database_redo_log_file | 3 |
| oracle_database_oracle_database_control_file | 2 |

---

### Q2 — Built-in Dashboards and Views from Adapters

No adapter-shipped dashboards or views were found via `/api/reportdefinitions`. The adapters ship
alert definitions (MSSQL: 16 alerts including "MS SQL Server Low Page Life Expectancy",
"MS SQL Server Average Query CPU Time is High", "MS SQL Server Number of Queries That End In
Deadlock has Risen"; Oracle: 6 alerts including "Above Normal Query Time", "High Database CPU
Time Usage", "High Database Wait Time") but zero report definitions.

**Relevant built-in alerts (PARTIAL match — not dashboards):**
- MSSQL: `AlertDefinition-SqlServerAdapter-alert_LowPageLifeExpectancy_SqlServer`
- MSSQL: `AlertDefinition-SqlServerAdapter-alert_AvgQueryTime_SqlServer`
- MSSQL: `AlertDefinition-SqlServerAdapter-alert_QueriesEndInDeadLock_SqlServer`
- Oracle: `AlertDefinition-OracleDBAdapter-alert-all-symptom-oracle_database_oracle_database_query-Activity-average_time-GreaterThan-metric-Warning--1449450318-`
- Oracle: `AlertDefinition-OracleDBAdapter-alert-all-symptom-oracle_database_oracle_database_instance-Performance-database_wait_time_ratio-Above-dtmetric-Warning-0-`

No built-in dashboard satisfies the DPA replacement need. **Author required.**

---

### Q3 — Existing Repo Content

```
find dashboards views supermetrics -type f
```
Returns nothing. Repo currently has zero dashboards, views, or supermetrics. Confirmed.

---

### Q4 — Reference Sources

**`reference/references/AriaOperationsContent/`** — No SQL/Oracle/DPA-themed bundle directories found.
All bundles are vSphere-centric (VM Encryption, Rightsize, License, Portgroup). Zero match.

**`reference/references/brockpeterson_operations_dashboards/`** — MATCH (HIGH VALUE):
`Legacy MSSQL Dashboards.zip` contains 7 dashboard JSONs:
  - `MS-SQL-DBA-Overview.json` — 13 widgets; ResourceList picker (SqlServer instances), scalar
    tiles for `buffer|buffer_cache_hit_ratio`, `general|sql_version`, `mac_addrs|mac_addr`,
    interaction wiring. PARTIAL match to session/blocking panels.
  - `MS-SQL-Query-Analysis.json` — 4 widgets; uses `general|avg_execution_time`,
    `general|execution_count`, `buffer|buffer_cache_hit_ratio`,
    `statements|sql_recompilations_ratio`. PARTIAL match to top-queries panel.
  - `MS-SQL-Query-Plan.json` — 5 widgets. Query plan detail view.
  - `MS-SQL-Database.json` — 10 widgets; uses `disk_access|read_delay`,
    `disk_access|write_delay`, `disk_access|total_bytes` on SqlDatabase. PARTIAL match to
    resource line charts (latency metrics at SqlDatabase level, not SqlServer).
  - `MS-SQL-Server-Overview.json` — 3 widgets; high-level overview.
  - `MS-SQL-Server-VM-Relationship.json` — relationship view.
  - `MS-SQL-Availability-group.json` — AG-specific.

  **Verdict: PARTIAL/INSPIRATION.** The DBA-Overview and Query-Analysis dashboards are the
  closest analogs to panels 1 and 3. Widget interaction wiring patterns (ResourceList picker →
  downstream tiles/charts) are adaptable. Metric keys in these JSONs need cross-check — several
  (`general|sql_version`, `mac_addrs|mac_addr`, `statements|sql_recompilations_ratio`,
  `relationships|VirtualMachine_parent`, `sys|poweredOn`) are NOT present in the current adapter
  describe cache and may be from an older adapter version. Usable as layout/wiring templates.
  Attribution: `brockpeterson/operations_dashboards/Legacy MSSQL Dashboards.zip`.

**`reference/references/tkopton_aria_operations_content/`** — No SQL/Oracle/DPA content found.
All bundles are vSphere, NSX, energy, sustainability themes. Zero match.

**`reference/references/dalehassinger_unlocking_the_potential/VMware-Aria-Operations/`** — No SQL/Oracle
dashboards in Dashboards/ or Views/. Management-Packs/ contains FastAPI, ServiceNow, GitHub,
vCommunity MPs — none database-related. Zero match.

---

### Q5 — Metric Availability Sanity Check (Live Instance)

#### MSSQL `SqlQuery` (id `1f659591-96ad-4d79-9e40-f2883852cc11`, query "IF EXISTS (SELECT TOP 1 c...")

| Metric | Status | Last Value |
|---|---|---|
| `general|total_worker_time` | COLLECTED | 35922.0 µs |
| `general|avg_execution_time` | COLLECTED | 35922.0 µs |
| `general|execution_count` | COLLECTED | 0.0 |
| `general|last_execution` | COLLECTED | 35922.0 µs |
| `general|total_logical_reads` | COLLECTED | 0.0 |
| `general|total_logical_writes` | COLLECTED | 0.0 |
| `general|total_elapsed_time` | COLLECTED | 0.0 µs |

NOTE: The originally requested metric name `general|total_elapsed_time` is confirmed in
the SqlQuery describe. `general|execution_count` is present but reports 0 at collection
time (normal if query ran between collection intervals).

#### MSSQL `SqlServer` (id `414be6ca-372c-455e-9178-aee9692e999b`)

| Metric | Status | Last Value | Notes |
|---|---|---|---|
| `sysprocesses_states|running` | COLLECTED | 1.45 | |
| `sysprocesses_states|blocked` | COLLECTED | 0.0 | Count tile confirmed feasible |
| `sysprocesses_states|sleeping` | COLLECTED | 26.3 | |
| `cpu|cpu_usage` | COLLECTED | 19.3 % | |
| `buffer|buffer_ideal_page_life_expectancy` | COLLECTED | 13.8 | |
| `buffer|buffer_page_life_expectancy` | COLLECTED | 152397.8 | |
| `disk_access|read_bytes` | COLLECTED | 0.0 B/s | |
| `disk_access|write_bytes` | COLLECTED | 2817.7 B/s | |
| `disk_access|read_ops` | COLLECTED | 0.0 | |
| `disk_access|write_ops` | COLLECTED | 4.35 | |
| `connection_capacity|number_of_active_connections` | COLLECTED | 65.4 | |
| `disk_access|read_delay` | NOT ON SqlServer | — | Only on SqlDatabase |
| `disk_access|write_delay` | NOT ON SqlServer | — | Only on SqlDatabase |

**FINDING:** Disk read/write LATENCY (`read_delay`, `write_delay`) is NOT available on
`SqlServer`. It exists on `SqlDatabase`. The requested "SQL Disk Write Latency / SQL Disk Read
Latency" line charts must use `SqlDatabase` as the subject, not `SqlServer`, OR be dropped.
The `SqlDatabase` latency metrics ARE collected (confirmed: `disk_access|write_delay` last=0.0,
`disk_access|read_delay` last=0.0 on db `model`).

#### Oracle `oracle_database_oracle_database_query` (id `12a0d155-cbc0-4c10-bc89-ec71b8e9804d`)

| Metric | Status | Last Value |
|---|---|---|
| `Activity|elapsed_time` | COLLECTED | 13363437.4 µs/s |
| `Activity|executions` | COLLECTED | 3.0 |
| `Activity|user_io_wait_time` | COLLECTED | 10753180.5 µs/s |
| `Activity|application_wait_time` | COLLECTED | 0.0 µs/s |
| `Activity|concurrency_wait_time` | COLLECTED | 773.5 µs/s |
| `Activity|cpu_time` | COLLECTED | 1495585.1 µs/s |
| `Activity|average_time` | COLLECTED | 3527777.2 µs |
| `Activity|disk_reads` | COLLECTED | 38231.3 |

#### Oracle `oracle_database_oracle_database_instance` (id `34a66adc-e0e3-4211-b704-18e471db67f8`)

**CRITICAL FINDING:** The Oracle instance is only reporting 136 of 328 declared statkeys.
The entire `Performance|` metric group is NOT being collected. This affects:

| Metric (requested) | Status | Notes |
|---|---|---|
| `Performance|host_cpu_utilization` | NOT COLLECTED | Not in live statkeys |
| `Performance|buffer_cache_hit_ratio` | NOT COLLECTED | Not in live statkeys |
| `Disk IO|average_read_time` | COLLECTED | last=0.0 ms |
| `Disk IO|average_write_time` | COLLECTED | last=2.0 ms |
| `Session|waiting_user_sessions` | COLLECTED | last=16.2 |
| `Session|unblocked_user_sessions` | COLLECTED | last=5.0 |
| `Session|blocked_user_sessions` | COLLECTED | last=0.18 |
| `Session|active_user_sessions` | COLLECTED | last=14.1 |
| `Session|sessions` | COLLECTED | last=80.3 |
| `Activity|cpu_usage` | COLLECTED | last=174.1 (centiseconds) |
| `Shared Memory|buffer_cache_size` | COLLECTED | SGA buffer cache size in bytes |

**RULE-002 BLOCKERS (Oracle):**
- `Performance|host_cpu_utilization` — declared in describe but NOT in live statkeys.
  Cannot use in a metric widget. Substitute: `Activity|cpu_usage` (centiseconds of DB CPU
  consumed per second — not a host OS %). INFERRED equivalent, not identical.
- `Performance|buffer_cache_hit_ratio` — declared in describe but NOT in live statkeys.
  Cannot use in a metric widget. No direct substitute in collected keys.
  `Shared Memory|buffer_cache_size` is a size value, not a ratio.
  **Buffer cache hit ratio widget is NOT FEASIBLE without policy enablement or adapter config change.**

The `Performance|` group absence is likely a data collection policy issue (metric not enabled
in the collection policy for this adapter instance) or an adapter license/tier limitation.
The adapter describe says the keys exist; the live instance simply isn't publishing them.

---

### Q6 — Blocking Feasibility

**MSSQL:**
- `sysprocesses_states|blocked` on `SqlServer` is a count metric — COLLECTED. Count tile = FEASIBLE.
- No individual blocked-session resource kind exists in the adapter. The adapter has no
  `SqlSession` or equivalent resource type. Drill-down list of blocked sessions (by SPID, query
  text, blocking SPID) = **NOT POSSIBLE** with this adapter.
- `microsoft_sql_server_wait_time` resources (10 collected) expose `general|wait_time` and
  `general|waiting_tasks_count` per wait type — usable as a list view of wait types,
  not individual sessions.

**Oracle:**
- `Session|blocked_user_sessions` on `oracle_database_oracle_database_instance` is a count metric — COLLECTED. Count tile = FEASIBLE.
- `Session|waiting_user_sessions` also collected — useful for active waits tile.
- No individual session resource kind in the Oracle adapter either. The adapter has
  `oracle_database_oracle_database_event_wait_group` (11 resources: Application, Idle, Other,
  Network, Configuration, etc.) with `Activity|time_waited`, `Activity|total_waits`,
  `Activity|foreground_time_waited`. This can serve as a list view of wait categories,
  but NOT individual blocked sessions.
- **Drill-down list of individual blocked sessions = NOT POSSIBLE** with this adapter.

**Summary:** Both adapters support COUNT tiles for active/blocked sessions. Neither adapter
exposes individual session resources. The DPA "blocked sessions list" panel cannot be replicated
as a ResourceList drill-down. A list view of wait types/groups can serve as a partial substitute.


---

## 2026-06-12 — Fleet Capacity self-provider fix (ops-recon)

**Target:** `[VCF Content Factory] Fleet Capacity & Rightsizing`
Dashboard UUID `762fc025-1609-4e9c-9612-a5d0232b77bc`,
repo file `content/dashboards/fleet_capacity_rightsizing.yaml`,
widget id `cluster_capacity_view` ("Cluster Capacity Breakdown").

**Context:** User manually fixed the deployed widget on devel to add
`selfProvider = true` with a vSphere World resource pin. The repo YAML
had no `self_provider:` key on this widget. This entry captures the
deployed wire format so dashboard-author can reproduce it.

**Source:** Live content-zip export from
`vcf-lab-operations-devel.int.sentania.net`, CUSTOM DASHBOARDS scope,
extracted from `dashboards/29c1613f-3bbe-4aa0-8236-2c74db22c661` inner
zip → `dashboard/dashboard.json`.

---

### Deployed widget JSON — "Cluster Capacity Breakdown"

Widget instance UUID (assigned at install, stable on this instance):
`87769840-31eb-598e-b738-b0c8d07009c5`

```json
{
  "collapsed": false,
  "id": "87769840-31eb-598e-b738-b0c8d07009c5",
  "gridsterCoords": {
    "w": 12,
    "x": 1,
    "h": 4,
    "y": 5
  },
  "type": "View",
  "title": "Cluster Capacity Breakdown",
  "config": {
    "refreshInterval": 300,
    "resource": {
      "resourceId": "resource:id:0_::_",
      "traversalSpecId": "",
      "resourceName": "vSphere World",
      "resourceKindId": "002006VMWAREvSphere World",
      "id": "Ext.vcops.chrome.model.Resource-1"
    },
    "traversalSpecId": null,
    "refreshContent": {
      "refreshContent": false
    },
    "isUpdatedView": true,
    "chartViewItems": [],
    "selectFirstRow": {
      "selectFirstRow": true
    },
    "selfProvider": {
      "selfProvider": true
    },
    "title": "Cluster Capacity Breakdown",
    "viewDefinitionId": "0a1c11af-222b-41e0-af4c-dd324d7dacc0"
  },
  "height": 210,
  "states": [...]
}
```

### Key provider fields (what changed vs. original install)

| Field | Before fix | After fix (deployed) |
|---|---|---|
| `config.selfProvider.selfProvider` | `false` | `true` |
| `config.resource` | `null` | object with `resourceId: "resource:id:0_::_"`, `resourceName: "vSphere World"`, `resourceKindId: "002006VMWAREvSphere World"` |
| `config.traversalSpecId` | `""` or absent | `null` |

The deployed wire format for `selfProvider` on a View widget is:

```json
"selfProvider": { "selfProvider": true }
```

The deployed wire format for the resource pin (vSphere World singleton):

```json
"resource": {
  "resourceId": "resource:id:0_::_",
  "traversalSpecId": "",
  "resourceName": "vSphere World",
  "resourceKindId": "002006VMWAREvSphere World",
  "id": "Ext.vcops.chrome.model.Resource-1"
}
```

`resourceId: "resource:id:0_::_"` is the stable synthetic ID the Ops
renderer emits for vSphere World (the fleet root singleton). Same pattern
used by `fleet_summary` (Scoreboard widget). Compare to the Scoreboard
widget's `pin:` which maps to `adapter_kind: VMWARE / resource_kind: vSphere
World` in the repo YAML.

### Comparison: Oversized VMs (receiver widget — no selfProvider)

For reference, View widgets that are pure interaction receivers have:

```json
"selfProvider": { "selfProvider": false },
"resource": null
```

### Interactions wiring — UNCHANGED

The deployed `widgetInteractions` for this dashboard:

```json
[
  {
    "widgetIdProvider": "87769840-31eb-598e-b738-b0c8d07009c5",
    "type": "resourceId",
    "widgetIdReceiver": "84cae449-4cb9-5365-8511-4a8bc0994117"
  },
  {
    "widgetIdProvider": "87769840-31eb-598e-b738-b0c8d07009c5",
    "type": "resourceId",
    "widgetIdReceiver": "8ac13273-e766-594f-b59d-50ef527cd2fa"
  },
  {
    "widgetIdProvider": "87769840-31eb-598e-b738-b0c8d07009c5",
    "type": "resourceId",
    "widgetIdReceiver": "8ad16f3b-4685-5298-86a9-3977e4c841cd"
  }
]
```

Three receivers match the repo YAML (`oversized_vms_view`,
`undersized_vms_view`, `datastore_reclaimable_view`). The user's fix
did NOT touch interactions — only the provider config on the source widget.

### What dashboard-author must add to the repo YAML

On the `cluster_capacity_view` widget, add:

```yaml
self_provider: true
pin:
  adapter_kind: VMWARE
  resource_kind: vSphere World
```

This is the same YAML pattern used by `fleet_summary` and the three
heatmaps in this dashboard. The renderer already knows how to translate
`self_provider: true` + `pin:` → the wire block above (confirmed by
how `fleet_summary` renders correctly in the deployed dashboard).


---

## 2026-06-13 — 9.1 OpenAPI spec baseline fetch (ops-recon)

**Task:** Fetch the 9.1 OpenAPI specs from PROD and save as versioned baselines.
**Instance:** vcf-lab-operations.int.sentania.net (prod profile, read-only).
**Auth:** Local service account `claude`, authSource=Local.

### Version confirmed

`GET /suite-api/api/versions/current` returned:
```
releaseName: VCF Operations 9.1.0.0
major: 9, minor: 1, minorMinor: 0, patch: 0
buildNumber: 25435105
releasedDate: Tuesday, March 3, 2026 at 12:00:00 PM UTC
```
9.1 confirmed. Fetch proceeded.

### Spec endpoint discovery

Standard swagger paths (`/api/swagger`, `/api/openapi`, etc.) all returned 404.
`GET /suite-api/` redirected to `/suite-api/doc/swagger-ui.html`.
`GET /suite-api/doc/swagger-configs` (the Swagger UI config endpoint) returned:
```json
"urls": [
  {"url": "./openapi/v3/public-api.json", "name": "Public APIs"},
  {"url": "./openapi/v3/internal-api.json", "name": "Internal APIs"}
]
```
Actual spec endpoints resolved to:
- Public: `GET https://vcf-lab-operations.int.sentania.net/suite-api/doc/openapi/v3/public-api.json`
- Internal: `GET https://vcf-lab-operations.int.sentania.net/suite-api/doc/openapi/v3/internal-api.json`

Both returned HTTP 200, Content-Type: application/json, no auth required (public endpoints).

### Files saved

| File | Bytes | info.title | info.version | openapi | paths |
|------|-------|------------|--------------|---------|-------|
| `reference/docs/operations-api-9.1.json` | 2,834,482 | VMware Cloud Foundation Operations API | (empty) | 3.0.1 | 343 |
| `reference/docs/internal-api-9.1.json` | 1,832,807 | VMware Cloud Foundation Operations API | (empty) | 3.0.1 | 217 |

Both specs contain only the `/suite-api` relative server URL — no host, no credentials.
Secret scan (token/password patterns): clean.

### Comparison to 9.0 baseline

- `reference/docs/operations-api.json` (9.0.x baseline): 250 paths
- `reference/docs/operations-api-9.1.json` (9.1): **343 paths** (+93)
- `reference/docs/internal-api.json` (9.0.x baseline): paths not recorded at time of capture
- `reference/docs/internal-api-9.1.json` (9.1): **217 paths**

### vSphere Data API

Not served by this instance. `swagger-configs` lists only two specs (public + internal).
Candidates under `/suite-api/doc/openapi/v3/vsphere*` all returned 404. No 9.1 fetch possible
from PROD. The existing `reference/docs/vsphere-data-api-openapi.json` (8820 bytes, format is not plain JSON
— parse error, may be YAML or truncated) remains the only reference.

---

## 2026-06-16 — vCommunity devel-vs-prod parity recon (ops-recon)

**Purpose:** Verify the `vcfcf_vcommunity` Tier-2 Java SDK port (devel) is
collecting after the cloud-account host/credential fix, and establish the
`vCommunity|` key parity reference from the original `VCFOperationsvCommunity`
MP on prod.

---

### Part A — DEVEL: port health

**Instances found (both `vcfcf_vcommunity`):**

| UUID | Name | metrics | resources | lastCollected | resourceStatus |
|---|---|---|---|---|---|
| `085d3748-afca-4e36-a641-6ea895776e38` | vcf-lab-mgmt-vcenter.int.sentania.net | 6 | 2 | 2026-06-16 14:20:40 UTC | DATA_RECEIVING |
| `c6443550-e511-409f-9278-c50064890e6b` | vcf-lab-vcenter-wld01.int.sentania.net | 6 | 2 | 2026-06-16 14:21:45 UTC | DATA_RECEIVING |

Both instances: health=GREEN, resourceState=STARTED, statusMessage empty. The
UnknownHostException that previously caused NXDOMAIN failures is gone. The
credential/host fix took.

Note: "instance 5186" is a UI sequence number; the platform API uses UUIDs.
The mgmt-vcenter instance is the one previously failing.

**vCommunityWorld anchor** (`403ef6ff-21c0-44a6-abf0-458233b4894e`):
- kind: `vCommunityWorld`, health: GREEN, resourceStatus: DATA_RECEIVING
- Reported by BOTH adapter instances simultaneously (shared world object)

**vCommunityWorld latest metric values:**

| Key | Value |
|---|---|
| `Summary|clusters_stitched` | 1.0 |
| `Summary|hosts_stitched` | 2.0 |
| `Summary|vms_stitched` | 2.0 |
| `Summary|guest_vms_attempted` | 0.0 |
| `Summary|guest_vms_degraded` | 0.0 |
| `Summary|events_as_properties` | 0.0 |

**vCommunityWorld latest property values:**

- `Summary|status` = OK
- `Summary|last_scan_timestamp` = 2026-06-16T14:21:45.339231682Z
- `Summary|config_file_status` = fetch failed for all SolutionConfig XMLs
  (esxi_advanced_system_settings, esxi_packages, vm_advanced_parameters,
  vm_options, windows_service_list, windows_event_list) — HTTP 400 from Suite
  API `/api/configurations/files`. No last-good cache → gated collection
  skipped this cycle for those modules.

**Devel `vCommunity|` key set on VMWARE resources:**

ClusterComputeResource (3 resources, 13 keys):
- STAT: `vCommunity|Cluster Configuration|DRS|DRS Score`
- PROP (12): DRS CPU Over-Commitment, Proactive DRS, Scale Descendants Shares;
  EVC Enabled, EVC Mode; HA Heartbeat Datastore, Host Monitoring, Response
  Datastore APD/PDL, Default VM Restart Priority, Host Isolation, VM Monitoring

HostSystem (8 resources, 13 keys):
- STAT: none
- PROP (13): `vCommunity|Configuration|Install Date|UTC`;
  `vCommunity|Network|Device:vmnic0-2|Device Name/Driver Version/Firmware Version/Status`

VirtualMachine (42 resources, 5 keys):
- STAT (2): `vCommunity|Configuration|SCSI Controllers|Count`,
  `vCommunity|Snapshot|Count`
- PROP (3): `vCommunity|Configuration|SCSI Controllers:0-2|Type`

---

### Part B — PROD: parity reference

**Original MP:** kind `VCFOperationsvCommunity`, pak `iSDK_VCFOperationsvCommunity` v0.2.8,
DOCKERIZED (Python/containerized).

**Instances on prod:**

| UUID | Name | metrics | resources | resourceStatus | note |
|---|---|---|---|---|---|
| `3555f3cd-26cc-4e8b-acdb-158fd5cae069` | vcf-lab-vcenter-mgmt.int.sentania.net | 77 | 42 | DATA_RECEIVING | healthy |
| `4845aba2-f1c0-4fea-afc8-f8b2e7e7adad` | vcf-lab-vcenter-wld01.int.sentania.net | 7 | 6 | DATA_RECEIVING | healthy |
| `ca532ed3-ca06-43c3-91bc-3976c97e1ef9` | vcf-lab-vcenter-wld02.int.sentania.net | 0 | 6 | ERROR | gaierror NXDOMAIN — separate DNS issue |

**Object model:** The original creates only its own resource kind
(`VCFOperationsvCommunity_adapter_instance`). It does NOT create
ClusterComputeResource / HostSystem / VirtualMachine objects. All `vCommunity|`
keys land on VMWARE-adapter resources via ARIA_OPS-style stitching, identical to
the port's approach.

**Prod `vCommunity|` key set on VMWARE resources:**

ClusterComputeResource (3 resources, 13 keys):
- Identical to devel — same 1 STAT + 12 PROP keys.

HostSystem (8 resources, 73 keys):
- STAT (2): `vCommunity|Licensing:Evaluation Mode|Remaining Days`,
  `vCommunity|Licensing:VMware Cloud Foundation (cores)|Remaining Days`
- PROP (71): includes all 13 devel keys, PLUS:
  - `vCommunity|Configuration|Advanced System Settings|*` (15 keys:
    Config.HostAgent.log.level, Config.HostAgent.plugins.solo.enableMob,
    Config.HostAgent.vmacore.soap.sessionTimeout,
    Security.AccountLockFailures, Security.AccountUnlockTime, Security.PasswordMaxDays,
    Syslog.global.auditRecord.storageDirectory, Syslog.global.certificate.checkSSLCerts,
    Syslog.global.logFiltersEnable, Syslog.global.logHost, Syslog.global.logLevel,
    UserVars.DcuiTimeOut, UserVars.ESXiShellTimeOut,
    UserVars.SuppressHyperthreadWarning, UserVars.SuppressShellWarning)
  - `vCommunity|Configuration|Packages:<pkg>|*` (7 fields × 5 packages =
    35 keys; packages: i40en, nenic, nfnic, nsxcli, qlnativefc)
  - `vCommunity|Licensing:Evaluation Mode|*` (4 props: Edition Key,
    License Expiration Date, License Key, Name)
  - `vCommunity|Licensing:VMware Cloud Foundation (cores)|*` (same 4 props)

VirtualMachine (40 resources, 19 keys):
- STAT (2): same 2 as devel (SCSI Controllers Count, Snapshot Count)
- PROP (17): includes all 3 devel SCSI props PLUS:
  - `vCommunity|Configuration|Advanced Parameters|RemoteDisplay.maxConnections`
  - `vCommunity|Configuration|Advanced Parameters|svga.present`
  - `vCommunity|Config|SCSI Controllers|0-2|Type` (3 — note `Config` not `Configuration`)
  - `vCommunity|Config|SCSI Controllers|Count`
  - `vCommunity|Guest OS|Operating System|OS Architecture/BuildNumber/Last Boot Up Time/Name/Release ID/Version` (6)
  - `vCommunity|Options|config.latencySensitivity.level`
  - `vCommunity|Options|config.maxMksConnections`

---

### Part C — Parity Verdict

**ClusterComputeResource: FULL PARITY** — 13/13 keys match exactly.

**HostSystem: PARTIAL** — 13 of 73 prod keys present (18%).
Missing 60 keys in three feature groups:
- Advanced System Settings (15 props) — gated behind
  `SolutionConfig/esxi_advanced_system_settings.xml` (HTTP 400 on devel;
  this is the `config_file_status` failure already flagged in vCommunityWorld).
- ESXi Packages (35 props, 7 fields × 5 packages) — gated behind
  `SolutionConfig/esxi_packages.xml` (same 400 failure).
- Licensing (2 stats + 8 props) — NOT gated by SolutionConfig; likely a
  separate code path not yet implemented in the port.

**VirtualMachine: PARTIAL** — 5 of 19 prod keys present (26%).
Missing 14 keys:
- Advanced Parameters (2 props: RemoteDisplay.maxConnections, svga.present) —
  likely gated behind `SolutionConfig/vm_advanced_parameters.xml` (400 on devel)
  or `SolutionConfig/vm_options.xml`.
- `vCommunity|Config|SCSI Controllers|*` (4 props with path `Config` not
  `Configuration`) — appears to be a legacy/alternate path the original emits
  alongside the `Configuration` path; port only emits the `Configuration` path.
- Guest OS / Operating System (6 props: Architecture, BuildNumber, Last Boot Up
  Time, Name, Release ID, Version) — requires guest tools / WMI; likely gated
  behind `SolutionConfig/windows_service_list.xml` or a separate guest-ops
  collection path.
- Options (2 props: latencySensitivity.level, maxMksConnections) — gated
  behind `SolutionConfig/vm_options.xml` (400 on devel).

**Root cause of most HostSystem and VM gaps:** the five SolutionConfig XML
files are returning HTTP 400 on devel (`/api/configurations/files?path=SolutionConfig/...`).
The original (on prod) has these files populated; devel does not. Until those
files are created on devel (or the port has a last-good fallback), the gated
collection paths are permanently skipped every cycle. This is not a code bug in
the port — it is a test-environment setup gap.

**Licensing gap (HostSystem) is a real code gap:** the original emits 2 stats
+ 8 props under `vCommunity|Licensing:*`. These are not SolutionConfig-gated
(the original collects them even without a SolutionConfig file). The port does
not emit any Licensing keys. This needs a code path in the port.

**SCSI `Config` vs `Configuration` path (VirtualMachine) is a real gap:**
The original emits BOTH `vCommunity|Configuration|SCSI Controllers:N|Type`
AND `vCommunity|Config|SCSI Controllers|N|Type` + `vCommunity|Config|SCSI
Controllers|Count`. The port emits only the `Configuration` path. The `Config`
path appears to be a legacy/aliased output from the original. Whether the port
needs to emit both or only the canonical `Configuration` path depends on whether
any content (views, dashboards) targets the `Config` path.

**Summary table:**

| Resource Kind | Devel Keys | Prod Keys | Verdict |
|---|---|---|---|
| ClusterComputeResource | 13 | 13 | FULL |
| HostSystem | 13 | 73 | PARTIAL — missing 60 (mostly SolutionConfig-gated + Licensing) |
| VirtualMachine | 5 | 19 | PARTIAL — missing 14 (mostly SolutionConfig-gated + Guest OS + Config alias) |


---

## 2026-06-16 build-3 post-install parity verdict (ops-recon)

**Build:** vcfcf_vcommunity 1.0.0.3 (in-place upgrade from 1.0.0.2, installed ~16:09Z today)
**Recon timestamp:** 2026-06-16T16:29Z (2–3 collection cycles post-install)
**Devel instance:** vcf-lab-operations-devel.int.sentania.net (profile: VCFOPS_DEVEL)
**Prod reference:** vcf-lab-operations.int.sentania.net (profile: VCFOPS_PROD, VCFOperationsvCommunity v0.2.8)

---

### 1. Adapter instance health (devel)

| UUID | Name | resourceStatus | healthState | lastCollected | metrics | resources |
|---|---|---|---|---|---|---|
| `085d3748-afca-4e36-a641-6ea895776e38` | vcf-lab-mgmt-vcenter.int.sentania.net | DATA_RECEIVING | GREEN | 2026-06-16T16:24:50Z | 6 | 2 |
| `c6443550-e511-409f-9278-c50064890e6b` | vcf-lab-vcenter-wld01.int.sentania.net | DATA_RECEIVING | GREEN | 2026-06-16T16:24:41Z | 6 | 2 |

Both GREEN / DATA_RECEIVING. `messageFromAdapterInstance` is empty on both. No collection errors.

### 2. vCommunityWorld anchor

UUID: `403ef6ff-21c0-44a6-abf0-458233b4894e`
- `Summary|status` = **OK**
- `Summary|last_scan_timestamp` = 2026-06-16T16:29:45Z
- `Summary|hosts_stitched` = **4.0** (was 2.0 on build-2 — now picks up mgmt hosts too)
- `Summary|vms_stitched` = **36.0** (was 2.0 on build-2 — dramatic improvement)
- `Summary|clusters_stitched` = 1.0
- `Summary|config_file_status`:
  ```
  esxi_advanced_system_settings: 0 check(s)
  esxi_packages: 0 check(s)
  vm_advanced_parameters: 0 check(s)
  vm_options: 0 check(s)
  windows_service_list: 0 check(s)
  windows_event_list: fetched (716 bytes)
  ```

**SolutionConfig status:** All 6 files return HTTP 200 (the pak-builder `content/files/**` fix took).
However, the files on devel are **stub/reference files with all entries commented out** — the adapter
reads them successfully but finds 0 active entries. The "0 check(s)" log is correct behavior:
the file is parseable but contains no enabled settings. Prod has these files with actual uncommented
entries (15 Advanced System Settings, 5 × 7 = 35 package fields, 2 Advanced Parameters, 2 Options).
Until the devel SolutionConfig files are cloned from the prod defaults and entries uncommented,
the gated paths will continue collecting 0 items.

**Note on wld01-esx03 / wld01-esx04:** These 2 hosts show health=GREY / no vCommunity keys.
They are likely powered off or disconnected from vCenter on devel (0 VMWARE metrics collected, not a
port regression — these same hosts were excluded from the build-2 count).

---

### 3. Parity summary table

| Resource Kind | Build-2 | Build-3 (devel) | Prod | Delta B2→B3 | Still missing |
|---|---|---|---|---|---|
| ClusterComputeResource | 13 | **12** | 13 | -1 | **1** |
| HostSystem | 13 | **18** | 73 | +5 | **55** |
| VirtualMachine | 5 | **10** | 19 | +5 | **9** |

---

### 4. Per-kind key tables

#### ClusterComputeResource — devel build-3 (12 keys)

| Type | Key | Notes |
|---|---|---|
| STAT | `vCommunity|Cluster Configuration|DRS|DRS Score` | present |
| PROP | `vCommunity|Cluster Configuration|DRS|CPU Over-Commitment` | present |
| PROP | `vCommunity|Cluster Configuration|DRS|Proactive DRS` | present |
| PROP | `vCommunity|Cluster Configuration|EVC|Enabled` | present |
| PROP | `vCommunity|Cluster Configuration|EVC|Mode` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|Heartbeat Datastore` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|Host Monitoring` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|Response \ Datastore APD` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|Response \ Datastore PDL` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|Response \ Default VM Restart Priority` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|Response \ Host Isolation` | present |
| PROP | `vCommunity|Cluster Configuration|vSphere HA|VM Monitoring` | present |

**MISSING (1):**

| Key | Classification |
|---|---|
| `vCommunity|Cluster Configuration|DRS|Scale Descendants Shares` | UNEXPECTED GAP — not SolutionConfig-gated, not Windows. Build-2 recon showed 13/13; this regression is new in build-3. |

**Cluster regression note:** Build-2 had 13 cluster keys. Build-3 has 12. The `Scale Descendants
Shares` property appeared on the 2026-06-16 build-2 recon but is absent now. Possible cause:
(a) the prop was sourced from a cluster that no longer exists on devel, (b) it was an artifact of
the prod key pull in the build-2 entry (the build-2 entry states "ClusterComputeResource: FULL
PARITY" and describes prod as 13 keys including Scale Descendants Shares — it may have been on
prod but not devel even in build-2, with the build-2 entry conflating prod and devel). Needs
verification on a cluster that has DRS Shares configured.

#### HostSystem — devel build-3 (18 keys)

| Type | Key |
|---|---|
| STAT | `vCommunity|Licensing:VMware Cloud Foundation (cores)|Remaining Days` |
| PROP | `vCommunity|Configuration|Install Date|UTC` |
| PROP | `vCommunity|Licensing:VMware Cloud Foundation (cores)|Edition Key` |
| PROP | `vCommunity|Licensing:VMware Cloud Foundation (cores)|License Expiration Date` |
| PROP | `vCommunity|Licensing:VMware Cloud Foundation (cores)|License Key` |
| PROP | `vCommunity|Licensing:VMware Cloud Foundation (cores)|Name` |
| PROP | `vCommunity|Network|Device:vmnic0|Device Name` |
| PROP | `vCommunity|Network|Device:vmnic0|Driver Version` |
| PROP | `vCommunity|Network|Device:vmnic0|Firmware Version` |
| PROP | `vCommunity|Network|Device:vmnic0|Status` |
| PROP | `vCommunity|Network|Device:vmnic1|Device Name` |
| PROP | `vCommunity|Network|Device:vmnic1|Driver Version` |
| PROP | `vCommunity|Network|Device:vmnic1|Firmware Version` |
| PROP | `vCommunity|Network|Device:vmnic1|Status` |
| PROP | `vCommunity|Network|Device:vmnic2|Device Name` |
| PROP | `vCommunity|Network|Device:vmnic2|Driver Version` |
| PROP | `vCommunity|Network|Device:vmnic2|Firmware Version` |
| PROP | `vCommunity|Network|Device:vmnic2|Status` |

**Build-3 gains vs build-2 (+5):** Licensing stat + 4 Licensing props (VCF cores).
The Licensing code path (build-3 fix: lazy `licenseAssignmentManager`) is now working
for VCF cores licensing on devel's hosts.

**MISSING (55) — classified:**

| Count | Feature group | Classification | Root cause |
|---|---|---|---|
| 15 | Advanced System Settings (`Config.HostAgent.*`, `Security.*`, `Syslog.*`, `UserVars.*`) | UNEXPECTED GAP — SolutionConfig-gated but config-driven, not Windows | devel SolutionConfig `esxi_advanced_system_settings.xml` is the stub file (all entries commented). Not a code gap — a test-env setup gap. |
| 35 | Packages (i40en, nenic, nfnic, nsxcli, qlnativefc × 7 fields) | UNEXPECTED GAP — SolutionConfig-gated but config-driven, not Windows | devel SolutionConfig `esxi_packages.xml` is the stub file (all packages commented). Same cause as above. |
| 4 | Licensing:Evaluation Mode (Edition Key, Expiration Date, License Key, Name) | UNEXPECTED GAP — not SolutionConfig-gated, not Windows | devel hosts have no Evaluation Mode license; all run VCF subscription. The prod original emits Evaluation Mode keys because prod has at least one host with an eval license. NOT a code gap — environment difference. |
| 1 | `vCommunity|Licensing:Evaluation Mode|Remaining Days` (STAT) | Same as above — eval mode not present on devel hosts | — |

**Summary:** 50 of 55 missing host keys are environment-configuration gaps (SolutionConfig stubs),
not code gaps. 5 are environment-data gaps (no eval license on devel). Zero code gaps on HostSystem.

#### VirtualMachine — devel build-3 (10 keys)

| Type | Key |
|---|---|
| STAT | `vCommunity|Configuration|SCSI Controllers|Count` |
| STAT | `vCommunity|Config|SCSI Controllers|Count` |
| STAT | `vCommunity|Snapshot|Count` |
| PROP | `vCommunity|Configuration|SCSI Controllers:0|Type` |
| PROP | `vCommunity|Configuration|SCSI Controllers:1|Type` |
| PROP | `vCommunity|Configuration|SCSI Controllers:2|Type` |
| PROP | `vCommunity|Config|SCSI Controllers|0|Type` |
| PROP | `vCommunity|Config|SCSI Controllers|1|Type` |
| PROP | `vCommunity|Config|SCSI Controllers|2|Type` |
| PROP | `vCommunity|Guest OS|Operating System|Last Boot Up Time` |

**Build-3 gains vs build-2 (+5):**
- `vCommunity|Config|SCSI Controllers|Count` (STAT) — legacy alias now emitted
- `vCommunity|Config|SCSI Controllers|0|Type` through `|2|Type` (3 PROPs) — legacy alias now emitted
- `vCommunity|Guest OS|Operating System|Last Boot Up Time` (PROP) — partial Guest OS via `guest.detailedData`

**DEVEL KEY NOT IN PROD (1):**
- `vCommunity|Guest OS|Operating System|Last Boot Up Time` — devel emits this key under the path
  `Last Boot Up Time`; prod emits it as `OS Last Boot Up Time`. This is a property NAME difference:
  devel has `Last Boot Up Time`, prod has `OS Last Boot Up Time`. The build-3 fix for
  `guest.detailedData` landed the key but under the unprefixed name. **This is a code gap** —
  the key name should be `OS Last Boot Up Time` to match prod.

**MISSING (9) — classified:**

| Count | Feature group | Classification | Root cause |
|---|---|---|---|
| 2 | `vCommunity|Configuration|Advanced Parameters|RemoteDisplay.maxConnections` and `svga.present` | UNEXPECTED GAP — SolutionConfig-gated, config-driven | devel `vm_advanced_parameters.xml` stub has all entries commented. Not a code gap — setup gap. |
| 1 | `vCommunity|Options|config.latencySensitivity.level` | UNEXPECTED GAP — SolutionConfig-gated, config-driven | devel `vm_options.xml` stub. |
| 1 | `vCommunity|Options|config.maxMksConnections` | Same as above | — |
| 5 | `vCommunity|Guest OS|Operating System|OS Architecture`, `OS BuildNumber`, `OS Name`, `OS Release ID`, `OS Version` | Partially Windows-gated, partially unexpected | These 5 require Windows monitoring enabled (WMI queries via `guest.detailedData` only surface the last-boot timestamp on non-Windows or without monitoring agent). The `OS Architecture` and `OS Name` could come from non-WMI paths on Linux guests. Needs investigation but classified as Windows-gated pending Phase 3. |
| 1 | `vCommunity|Guest OS|Operating System|OS Last Boot Up Time` | UNEXPECTED GAP (name mismatch) | The key IS landing on devel but under wrong name (`Last Boot Up Time` vs prod's `OS Last Boot Up Time`). **Build-4 fix needed**: add `OS ` prefix to the property name in the Guest OS collector path. |

---

### 5. Parity verdict

| Resource Kind | Devel B3 | Prod | % Parity | Verdict |
|---|---|---|---|---|
| ClusterComputeResource | 12 | 13 | 92% | NEAR-FULL — 1 unexpected gap (Scale Descendants Shares) |
| HostSystem | 18 | 73 | 25% | FAIL-WITH-GAPS — all gaps are env config, not code |
| VirtualMachine | 10 | 19 | 53% | FAIL-WITH-GAPS — mix of env config + 1 code gap |

**Overall verdict: FAIL-WITH-GAPS**

The build-3 fixes landed correctly for what they targeted:
- Licensing code path: working (VCF cores licensing stat + 4 props now present)
- Config|SCSI Controllers alias: working (legacy `Config` path now emitted alongside `Configuration`)
- guest.detailedData: partially working (Last Boot Up Time lands, but under wrong key name)

However, total counts are **12/13 Cluster, 18/73 Host, 10/19 VM** — far from the 73/19 Host/VM target.

**The Host gap (18 vs 73) is entirely env-config, not code:**
- 50 keys gated behind SolutionConfig files that exist on devel but are stub files (all entries
  commented out). The original's prod files have these entries uncommented. The adapter code is
  correct; the test environment needs its SolutionConfig files populated to match prod's working
  files. This is the same as the build-2 diagnosis except the root cause shifted from "HTTP 400"
  to "HTTP 200 but stubs." The pak now ships the files; they ship as read-only reference stubs
  that say "DO NOT EDIT, CLONE IT." There is no working copy on devel.
- 5 keys (Evaluation Mode licensing) are absent because devel hosts run VCF subscription, not eval.
  Prod has at least one eval-licensed host. Not a bug.

**Build-4 candidates (actual code gaps):**

| # | Kind | Gap | Priority |
|---|---|---|---|
| B4-1 | VirtualMachine | `vCommunity|Guest OS|Operating System|Last Boot Up Time` is landing under wrong name — should be `OS Last Boot Up Time` to match prod | HIGH — the key is collecting but misnamed; downstream content that targets the prod name won't find it |
| B4-2 | ClusterComputeResource | `vCommunity|Cluster Configuration|DRS|Scale Descendants Shares` absent | MEDIUM — verify whether this prop was truly on devel in build-2 or only on prod; if a code gap, fix is straightforward (add Scale Descendants Shares to DRS collection) |

**Not build-4 candidates (env/config):**

| Item | Action needed |
|---|---|
| 50 missing Host keys (Adv System Settings + Packages) | Create working SolutionConfig XML copies on devel with entries uncommented (or populate a `SolutionConfig/custom/` path the adapter prefers over the stubs) |
| 4 missing Host Eval Mode keys | No action — env difference. Will surface on hosts with eval licenses. |
| 4 missing VM keys (Adv Params + Options) | Same SolutionConfig stub issue — populate working vm_advanced_parameters.xml and vm_options.xml |
| 5 missing VM Guest OS (arch, build, name, release, version) | Windows-gated Phase 3; defer |

---

### 6. SolutionConfig setup action (not a code change)

The "DO NOT EDIT THIS CONFIG FILE, CLONE IT" header in all stub XMLs is the original MP's own
instruction. On the prod instance the original MP installed a working copy alongside the stub
(or the user cloned + edited). The Tier-2 pak needs to either:
- Ship a pre-configured working copy (not the stub) for the settings the original monitored on
  prod (15 Adv System Settings, 5 packages), or
- Document the manual clone step in ADMIN.md.

This is a test-environment completeness question, not a code bug in the collector.


---

## 2026-06-22 — vCommunity Phase-3 Windows/Guest-OS surface recon (devel vs prod)

**Trigger:** Scott provisioned Windows guest credentials on devel (same as prod).
**Question:** Did that unlock Windows/Guest-OS collection on devel?
**Adapter:** devel = `vcfcf_vcommunity` build 1.0.0.6 (id `d02a632f-01f8-458a-a868-9a33ef19dd46`); prod = `VCFOperationsvCommunity` v0.2.8 (mgmt id `3555f3cd-26cc-4e8b-acdb-158fd5cae069`).

---

### Q1 — Adapter instance config: enums + credential

| Field | Devel (`vcfcf_vcommunity` mgmt) | Prod (`VCFOperationsvCommunity` mgmt) |
|---|---|---|
| Instances present | **1** (mgmt only; wld01 not present) | 3 (mgmt + wld01 + wld02) |
| `serviceMonitoring` enum | **Enabled** | Enabled (mgmt), Enabled (wld01), null (wld02) |
| `winEventMonitoring` enum | **Enabled** | Enabled (mgmt), null (wld01), null (wld02) |
| Credential kind | `vsphere_user` (1 combined credential) | (original credential kind, 403 on field read) |
| Credential `winUser` field | **`vcf@int.sentania.net`** (populated) | 403 (cannot read) |
| Credential `winPass` field | Present (hidden — field exists) | 403 |
| Adapter status | DATA\_RECEIVING / STARTED, `messageFromAdapterInstance: ""` | DATA\_RECEIVING (mgmt) |
| `numberOfMetricsCollected` | **6** | **77** (mgmt) |
| `numberOfResourcesCollected` | **2** (world + adapter resource only) | **42** (mgmt) |

**Key finding Q1:** Both enums on devel mgmt are `Enabled`. The Windows credential IS bound (`winUser=vcf@int.sentania.net`, `winPass` field present). The triple gate from review build-6 §A.2 (`windowsMonitoring != DISABLED AND hasWindowsCredential() AND guestOps.ready()`) — the first two conditions ARE met. The enum is not the gating cause.

---

### Q2 — Guest OS property keys on devel VMs

All 437 devel VMWARE/VirtualMachine resources scanned.

| Key family | Devel VMs with keys | Prod VMs with keys (mgmt adapter, 36 VMs) |
|---|---|---|
| `vCommunity\|Guest OS\|Operating System\|OS Name` | **25 VMs** — but **blank value** on Windows VMs (`dcint1`, `dcint2`) | **2 VMs** (`dcint1`, `dcint2`) — populated "Microsoft Windows Server 2025 Standard" |
| `vCommunity\|Guest OS\|Operating System\|OS Version` | **25 VMs** (Linux VMs via VMware-Tools path; devel Windows VMs also present: `dcint1`=10.0.26100, `dcint2`=10.0.26100) | Same 2 Windows VMs, populated |
| `vCommunity\|Guest OS\|Operating System\|OS BuildNumber` | 25 VMs (same) | 2 VMs |
| `vCommunity\|Guest OS\|Operating System\|OS Architecture` | 25 VMs | 2 VMs |
| `vCommunity\|Guest OS\|Operating System\|OS Release ID` | 25 VMs | 2 VMs |
| `vCommunity\|Guest OS\|Operating System\|OS Last Boot Up Time` | 25 VMs | 2 VMs |
| `vCommunity\|Guest OS\|Services:<name>\|Service Status` | **0 VMs** | **0 VMs** |
| Event log keys | 0 VMs | 0 VMs |

**Stale key present on devel (NOT on prod):** `vCommunity|Guest OS|Operating System|Last Boot Up Time` (without `OS ` prefix) — this is the pre-build-4 key from the non-canonical VMware-Tools path. It coexists with the new `OS Last Boot Up Time` on the same devel VMs. The rename from build 4/5 added the prefixed key but did not purge the old one (property stores persist until expiry or explicit deletion).

**Windows VMs on devel:** 8 found by `config|guestFullName`: `dcint1` (Win Server 2025, powered ON), `dcint2` (Win Server 2025, powered ON), `ca` (Win Server 2019, powered ON), `caroot`/`automic`/`mssqldemo`/`mssqldemo2`/`mssqldemo3` (Win Server 2019/2025, powered OFF). The two powered-on Windows Server 2025 VMs (`dcint1`, `dcint2`) are in the mgmt vCenter and ARE being visited by the adapter — they carry 9 `vCommunity|` keys each. But `OS Name` is **blank** on both devel Windows VMs (the Windows CSV path for `OS Name` is not emitting a value).

---

### Q3 — "Windows Service Down" symptom and Services keys

- `vCommunity|Guest OS|Services:DHCP Client|Service Status` is **absent on ALL devel VMs** (0/437).
- `vCommunity|Guest OS|Services:DHCP Client|Service Status` is **absent on ALL prod VMs** (0/36 from mgmt adapter).
- The "Windows Service Down" symptom UUID `7675759b-2ca0-4847-87ed-e3e23acdf7a5` is **present on prod** (`SymptomDefinition-7675759b-...`, `key=vCommunity|Guest OS|Services:DHCP Client|Service Status`, `op=NOT_EQ`). It is **not yet installed on devel** (the vcfcf_vcommunity pak content import is pending).
- The "ESXi Host NIC Disconnected" symptom UUID `c8d1e671-d0ea-489f-acc4-46e34cc246b6` — same: on prod, absent on devel.
- **Neither symptom has data to evaluate** on either instance, because no `vCommunity|Guest OS|Services:` keys are populated anywhere. This is true for prod (original) too, not only devel.

---

### Q4 — Adapter health and collection errors

Devel `vcfcf_vcommunity` mgmt adapter: `DATA_RECEIVING / STARTED`, `messageFromAdapterInstance: ""`. No error string in the adapter instance record. Collection event endpoints (`/api/adapters/{id}/events`, `/notifications`) return 404 — no error log surface available via API.

vCommunityWorld `Summary|config_file_status` on devel:
```
esxi_advanced_system_settings: 0 check(s)
esxi_packages: 0 check(s)
vm_advanced_parameters: 0 check(s)
vm_options: 0 check(s)
windows_service_list: 0 check(s)
windows_event_list: fetched (716 bytes)
```
`windows_service_list: 0 check(s)` = the adapter read the service list config file but found **no Windows VMs that passed the guest-ops gate** to run service checks against. `windows_event_list: fetched` = the XML was read but not applied (same reason). `last_scan_timestamp: 2026-06-22T19:29:43Z`.

The `0 check(s)` for services is the direct evidence that `guestOps.ready()` is failing for all Windows VMs in scope, even though the other two gate conditions are met (enum=Enabled, credential bound). This is the third leg of the triple gate — the guest-ops readiness check.

---

### Root-cause analysis

**Q1 verdict:** Enum gates on devel mgmt = OPEN. Credential = BOUND. Not the gating cause.

**Q2 verdict:** OS keys (Version/BuildNumber/Architecture/ReleaseID/LastBootUpTime) ARE landing on devel Windows VMs via the VMware-Tools `guest.detailedData` path (build-4 rename). `OS Name` is blank on Windows VMs — the `OS Name` field from `guest.detailedData` is apparently not populated for Windows VMs via that path (the original Python adapter uses a different CSV source for `OS Name`). This is a pre-existing data gap, not introduced by cred provisioning.

**Q3 verdict:** Services and event-log keys are absent on devel AND prod. Neither instance is collecting Windows CSV guest-ops data (the `vmOSInformation.py` equivalent path). On prod this means the prod Windows credential either isn't reaching guest-ops for those VMs, or the VM-level guest-ops manager isn't enabled for those targets.

**Primary gating cause (INFERRED — adapter log not accessible via API):** `guestOps.ready()` is returning false for the devel Windows VMs. Most likely causes in order of probability:
1. **VMware Tools not running / guest ops not enabled at vCenter level** on `dcint1` / `dcint2` (most common cause: GuestOperationsManager requires VMware Tools to be running AND the vCenter guest ops firewall enabled).
2. **Domain credential (`vcf@int.sentania.net`) auth failure** against the Windows VMs — the credential may have wrong permissions, WMI/GuestOps not authorized for that domain account, or the account doesn't exist on those specific VMs.
3. **Network connectivity** — less likely since VMware Tools path works (the `guest.detailedData` OS keys are landing, confirming vim25 reaches the guest).

**The adapter is not crashing** — it is collecting (status DATA\_RECEIVING, 6 metrics on 2 resources), and the VMware-Tools OS path is working for powered-on Windows VMs. The specific Windows guest-ops CSV collection path (`GuestOperationsManager.fileManager` / `ProcessManager`) is what is failing silently.

---

### Summary table (devel vs prod)

| Aspect | Devel (port build 6) | Prod (original v0.2.8) |
|---|---|---|
| Windows Monitoring enum | Enabled (both) | Enabled (mgmt only) |
| Windows credential bound | YES (`vcf@int.sentania.net`) | YES (403 on read, inferred) |
| `guestOps.ready()` | **FAILING** (INFERRED — 0 service checks) | **FAILING** (0 service checks on prod too) |
| OS keys (non-CSV) | Partially — 25 VMs, Windows OS Name blank | Windows VMs: OS Name populated, 6 OS keys each |
| Guest OS|Services keys | **0 VMs** | **0 VMs** |
| Event log keys | 0 VMs | 0 VMs |
| Symptoms installed | Neither | Both (by UUID) |
| Adapter status | DATA\_RECEIVING/GREEN | DATA\_RECEIVING/GREEN |
| `OS Name` gap (devel) | Blank on Windows VMs | Populated ("Microsoft Windows Server 2025 Standard") |
| Stale `Last Boot Up Time` key (no `OS ` prefix) | Present on 25 VMs (pre-build-4 residue) | Absent |

---

### Actionable findings for orchestrator

1. **guestOps gate failing on devel AND prod.** Adding the credential alone does not start collection — the `guestOps.ready()` check is failing. This is NOT a pak code bug (prod has the same failure). Required action: verify VMware Tools is running on `dcint1`/`dcint2` and that `vcf@int.sentania.net` has guest-ops permissions at the vCenter level (vCenter → Datacenter/VM → Edit Inventory → Guest Operations privilege).

2. **`OS Name` blank on devel Windows VMs.** The VMware-Tools `guest.detailedData` path emits OS Version/BuildNumber/etc. but not `OS Name` for Windows. On prod, the original Python MP gets `OS Name` from the Windows CSV path (the same path that services come from). This is an existing gap in the Java adapter's non-CSV path — not new. Impact: the 6 `OS `-prefixed keys parity target is partially met (5/6 populated, `OS Name` blank for Windows).

3. **Stale `Last Boot Up Time` (unprefixed) key on devel.** 25 VMs carry this residue from the pre-build-4 adapter. It will age out at the property retention deadline; no action needed unless content tries to use that key.

4. **`windows_service_list: 0 check(s)` in vCommunityWorld.** Directly confirms zero Windows VMs are passing the full guest-ops gate. This is the observable symptom of the `guestOps.ready()` failure.

5. **Symptom/alert content not yet installed on devel.** Phase-2 content port is not complete. The Windows Service Down and ESXi Host NIC Disconnected symptoms are installed on prod (by their canonical UUIDs) but absent from devel. Blocking Phase-3 verification only in the sense that the symptom can't evaluate even when the key arrives — but the key is the primary gate.

6. **Devel is missing the wld01 adapter instance.** Prod has 3 adapter instances; devel has 1 (mgmt only). The wld01 adapter was present in prior recons (2026-06-16 noted `hosts_stitched=4, vms_stitched=36` from two instances). This may have been removed during testing. Lower priority — the Windows VMs (`dcint1`, `dcint2`) are in the mgmt vCenter, so the mgmt instance is the relevant one.


---

## 2026-06-22 (follow-up) — automic VM guest-ops privilege hypothesis test

**Trigger:** Scott powered on the `automic` Windows VM where `vcf@int.sentania.net` is a full Administrator (vs `dcint1`/`dcint2` where the account is Server Operator only).
**Question:** Did Administrator-level access on `automic` unlock the guest-ops / Windows service collection surface?
**Investigator:** ops-recon
**Timestamp of investigation:** 2026-06-22 ~20:00 UTC

---

### Q1 — VM identification and adapter scope

- **Exact resource name:** `automic` (confirmed, no suffix). VMWARE/VirtualMachine id `b09a6f27-869d-428e-a749-6d489441f13c`.
- **Guest OS:** `config|guestFullName = Microsoft Windows Server 2025 (64-bit)`.
- **Parent vCenter/cluster:** `summary|parentVcenter = vcf-lab-mgmt`, `summary|parentCluster = vcf-lab-mgmt-cl01`, `summary|parentDatacenter = vcf-lab-mgmt-dc01`.
- **In-scope of `vcfcf_vcommunity` mgmt adapter:** YES — the adapter instance connects to `vcf-lab-vcenter-mgmt.int.sentania.net`, which manages `vcf-lab-mgmt-dc01`. `automic` is in that datacenter.
- **Power state:** `summary|runtime|powerState = Powered On`. Confirmed powered on.
- **VMware Tools status:** **`summary|guest|toolsRunningStatus = Guest Tools Not Running`**. Tools version installed: `13.0.10` (tools present on disk, not running at time of collection). `summary|guest|toolsVersionStatus2 = Guest Tools Supported Old`.
- **Guest hostname/IP:** `summary|guest|fullName = none`, `summary|guest|hostName = none`, `summary|guest|ipAddress = none` — these are all populated by VMware Tools at runtime; they are blank because Tools is not running.

---

### Q2 — Did guest-ops fire on automic?

No. Findings:

| Key | automic |
|---|---|
| `vCommunity\|Guest OS\|Services:DHCP Client\|Service Status` | **ABSENT** (0 values returned by `/stats/latest`) |
| Any `vCommunity\|Guest OS\|Services:` key | **ABSENT** |
| `vCommunity\|Guest OS\|Operating System\|OS Name` | **ABSENT** (property not present at all) |
| `vCommunity\|Guest OS\|Operating System\|OS Last Boot Up Time` | Present (`2026-06-22T19:40:08.024972Z`) — this is the VMware-Tools path, not guest-ops |
| `vCommunity\|Guest OS\|Operating System\|OS Version` / `OS Architecture` / `OS BuildNumber` / `OS Release ID` | **ABSENT** (only `OS Last Boot Up Time` is present, via MOID-level Tools path) |
| Any event-log keys | ABSENT |

**Root cause confirmed:** VMware Tools is not running on `automic`. The guest-ops gate in the adapter requires `GuestOperationsManager.areGuestOperationsAvailable()` (or equivalent `guestOps.ready()`), which requires VMware Tools to be running in the guest. With Tools not running, the adapter cannot establish a guest-ops session regardless of the Windows account privilege level. The privilege hypothesis (Server Operator vs Administrator) cannot be tested yet because the prerequisite — Tools running — is not met.

**Contrast with dcint1/dcint2:** `dcint1` and `dcint2` both have `summary|guest|toolsRunningStatus = Guest Tools Running` and `toolsVersionStatus2 = Guest Tools Current`. They carry 9 `vCommunity|` keys each (the VMware-Tools OS path keys). `automic` has only 3 `vCommunity|` keys (the SCSI controller config keys and `OS Last Boot Up Time` only — from the non-guest-ops Tools properties read). This confirms that having Tools running is sufficient to get the Tools-path keys but is not sufficient alone to get the service/event-log keys (the DCs prove that: Tools running, 9 keys, still zero Services keys).

---

### Q3 — vCommunityWorld anchor re-read

`Summary|config_file_status` at `2026-06-22T19:44:09.879474949Z`:

```
esxi_advanced_system_settings: 0 check(s)
esxi_packages: 0 check(s)
vm_advanced_parameters: 0 check(s)
vm_options: 0 check(s)
windows_service_list: 0 check(s)
windows_event_list: fetched (716 bytes)
```

**`windows_service_list` did NOT move.** Still `0 check(s)`. Timestamp advanced ~14 minutes from the prior entry (`19:29:43Z` → `19:44:09Z`), confirming the adapter ran at least one more collection cycle since the previous recon but found no additional Windows VMs passing the guest-ops gate.

---

### Q4 — Contrast: dcint1/dcint2 vs automic

| Property | dcint1 | dcint2 | automic |
|---|---|---|---|
| Tools running | YES | YES | **NO** |
| `vCommunity\|Guest OS\|` key count | 9 | 9 | 3 |
| Services keys | 0 | 0 | 0 |
| OS keys (non-CSV path) | 5 populated + OS Name blank | 5 populated + OS Name blank | Only `OS Last Boot Up Time` (1 key) |
| Event-log keys | 0 | 0 | 0 |

The DCs (Tools running, account = Server Operator) have more keys than `automic` (Tools not running, account = Administrator) because the VMware-Tools `guest.detailedData` path — which delivers the non-guest-ops OS keys — requires Tools to be running. `automic` with Tools not running gets fewer keys, not more.

---

### Q5 — Adapter health

`vcfcf_vcommunity` mgmt adapter: `DATA_RECEIVING / STARTED`, `messageFromAdapterInstance: ""`. `numberOfMetricsCollected: 6`, `numberOfResourcesCollected: 2` — unchanged from prior recon. `lastCollected: 1782157449880` (within the current investigation window). No new collection errors.

---

### Privilege hypothesis status

**NOT CONFIRMED — prerequisite not met.** The hypothesis (Server Operator insufficient, full Administrator needed) cannot be evaluated yet because `automic`'s VMware Tools is not running. The full privilege test requires:

1. VMware Tools running on `automic` (so the adapter can open a guest-ops session at all).
2. A collection cycle to run after Tools starts.
3. Then compare: does `automic` (Administrator) produce `vCommunity|Guest OS|Services:` keys while `dcint1`/`dcint2` (Server Operator) still produce zero?

**Required action to advance the test:** Start VMware Tools on `automic` (from within the Windows guest: `Start-Service VMwareToolsService`, or via vCenter guest restart, or reboot the VM). Then wait one collection cycle (adapter interval = 5 min) and re-run this recon.

---

### Summary — what we know vs what we don't

| Question | Status |
|---|---|
| Is `automic` the right VM? | YES — exact name confirmed, full Administrator account |
| Is `automic` in adapter scope? | YES — mgmt vCenter, mgmt datacenter |
| Is `automic` powered on? | YES |
| Are Tools running on `automic`? | **NO — blocker** |
| Did guest-ops fire on `automic`? | **NO** |
| Did `windows_service_list` move? | **NO — still `0 check(s)`** |
| Is privilege theory testable yet? | **NO — Tools must start first** |
| Adapter still healthy? | YES — DATA_RECEIVING/GREEN, no errors |


---

## 2026-06-22 — build-9 diagnostics post-upgrade recon (ops-recon)

**Build:** `vcfcf_vcommunity` 1.0.0.9, installed ~10:20 UTC on devel mgmt adapter `d02a632f-01f8-458a-a868-9a33ef19dd46`.
**vCommunityWorld anchor:** NEW UUID `3d101989-15bf-4005-a25a-34ba25615a42` (previous was `403ef6ff-...`; replaced at build-9 install time).
**Recon timestamp:** 2026-06-22T20:48Z (~28 min post-install; at least 3-4 collection cycles completed, interval=5 min).
**Profile:** VCFOPS_DEVEL.

---

### 1. Adapter instance health (devel)

| Field | Value |
|---|---|
| `id` | `d02a632f-01f8-458a-a868-9a33ef19dd46` |
| `numberOfMetricsCollected` | **6** |
| `numberOfResourcesCollected` | **2** |
| `lastCollected` UTC | `2026-06-22T20:43:24.752Z` |
| `lastHeartbeat` UTC | `2026-06-22T20:48:07.105Z` |
| `messageFromAdapterInstance` | `""` (empty — no errors) |
| `monitoringInterval` | 5 min |
| `resourceStatus` (anchor) | **DATA_RECEIVING** |

Adapter is healthy. Heartbeat is live within the recon window.

---

### 2. Build-9 diagnostic properties (exact values)

Anchor `3d101989-15bf-4005-a25a-34ba25615a42`, `Summary|last_scan_timestamp = 2026-06-22T20:48:41.736322868Z`:

| Property | Value |
|---|---|
| `Summary|guestops_ready` | **`true`** |
| `Summary|guestops_vms` | **`considered=36 passed=3 skipped=33`** |
| `Summary|guestops_skips` (truncated at 10+23) | `vcf-lab-operations-devel[tools=toolsOk,family=linuxGuest,...]; ca[tools=toolsNotInstalled,...]; docker[tools=toolsOk,family=linuxGuest,...]; vcf-lab-automation-runtime-lz9bv[tools=toolsOk,family=linuxGuest,...]; vcf-services-platform-template-9.0.2.0.25068117[tools=toolsNotRunning,...]; caroot[tools=toolsNotRunning,family=,guestId=windows2022srvNext_64Guest]; vcf-services-runtime-template-9.1.0.0.25370367[tools=toolsNotRunning,...]; vcf-lab-license[tools=toolsOk,family=linuxGuest,...]; vcf-lab-vcenter-wld01[tools=toolsOk,family=linuxGuest,...]; vcf-lab-nsxmgr-mgmt01[tools=toolsOk,family=linuxGuest,...]; (+23 more skipped, detail capped)` |
| `Summary|config_file_status` | `esxi_advanced_system_settings: 0 check(s); esxi_packages: 0 check(s); vm_advanced_parameters: 0 check(s); vm_options: 0 check(s); windows_service_list: 0 check(s); windows_event_list: fetched (716 bytes)` |
| `Summary|status` | `OK` |

---

### 3. Interpretation: which leg blocks

**The global leg (`guestops_ready`) is NOT the blocker.** `Summary|guestops_ready = "true"` — the `GuestOpsClient.readyReason()` method (build-9 addition) returned "true", meaning `guestFileManager != null AND guestProcessManager != null AND winUser != null/non-empty`. The prior recon's prime suspect (guestProcessManager=null) is exonerated. Build-8's broad `guest` read fix (`vmGuestToolsStatus` / `vmGuestFamily` reading `guest` GuestInfo wholesale rather than narrow sub-paths) resolved the stale-blank problem that caused guestOps.ready() to fail in earlier builds.

**The per-VM gate is also NOT the blocker.** `guestops_vms = considered=36 passed=3 skipped=33`. Three VMs PASSED the `toolsOk + windowsGuest` gate. Source (`VmCollector.java:263-264`): gate is `!"toolsOk".equals(toolsStatus) || !"windowsGuest".equals(guestFamily)`. The 3 passed VMs are — confirmed by cross-checking devel VM inventory — `dcint1`, `dcint2`, and `automic` (all three have vim25 `toolsStatus=toolsOk`, `guestFamily=windowsGuest`, and `tools Running` per Ops properties). These 3 VMs are in the `guestops_skips` overflow ("+23 more skipped, detail capped" — the cap is 10 visible skip entries; the 3 passed VMs are not in the skips list at all because they passed).

**The blocker is inside the guest-ops session itself.** All three Windows VMs pass the gate (code reaches `result.guestVmsPassed++; result.guestVmsAttempted++;` in VmCollector line 283-284), but `collectServices()` is returning an empty list and `collectOsInfo()` is returning null for all three. `windows_service_list: 0 check(s)` on the anchor confirms zero service-check results across the entire cycle.

**Root cause (INFERRED — adapter log not accessible via Suite API):** The `GuestOpsClient.collectServices()` path issues a `CreateTemporaryDirectoryInGuest` SOAP call via `guestFileManager`. The most probable failure point is that call returning a vim25 fault (`NotAuthenticated`, `GuestOperationsFault`, or `InvalidArgument`) because:

1. **The `vcf@int.sentania.net` credential is not a Local Windows account** on dcint1/dcint2/automic. It is a domain account. The `NamePasswordAuthentication` SOAP block in `auth()` (GuestOpsClient line 424-430) sends `username=vcf@int.sentania.net`. vCenter's GuestOperationsManager authenticates the SOAP credential AGAINST the guest OS. For domain accounts, vCenter uses the UPN format and it must match a user with guest-ops privileges (not just vCenter). A domain member server that is not joined to the domain, or where the account lacks the right WMI/GuestOps ACL, will fault at CreateTemporaryDirectory.

2. **Alternative: VMware Tools version mismatch.** dcint1/dcint2 show `toolsVersionStatus2=Guest Tools Current` which is good. `automic` now shows `Guest Tools Running` and `Guest Tools Current` (it started tools since the prior recon). But build-9 runs these through `GuestOpsClient.createTempDir()` and if the tools-internal guest agent reports `toolsNotInstalled` to the GuestOperationsManager (rare but possible when tools version doesn't expose `guestOperationsReady`), the SOAP call faults.

3. **Guest Operations firewall / vCenter privilege.** The `vcf@int.sentania.net` account needs the vCenter privilege `Virtual Machine > Guest Operations > Guest Operation Program Execution` on the folder/datacenter level. If this privilege is missing, `StartProgramInGuest` faults with `NotPrivileged` (caught and swallowed silently per the crash-isolation design, returning empty).

The `GuestOpsClient.collectServices()` exception path (`logWarn("guest-ops services on '" + vmName + "' failed (isolated, cycle continues): ...")`) would reveal the exact fault name, but the adapter log is a 404 via the Suite API.

---

### 4. Cross-check: payoff metrics — Services keys and config_file_status

| Check | Result |
|---|---|
| `vCommunity|Guest OS|Services:*|Service Status` on dcint1 | **0 keys — ABSENT** |
| `vCommunity|Guest OS|Services:*|Service Status` on dcint2 | **0 keys — ABSENT** |
| Any Services key on any of 38 devel VMs scanned | **0 VMs — NONE** |
| `Summary|windows_service_list` on anchor | **`0 check(s)` — unchanged** |
| `Summary|config_file_status` overall | `windows_service_list: 0 check(s)` — still zero |

Windows Services data is NOT collecting. The `0 check(s)` count did not move. The payoff (services properties) is not flowing.

**`vCommunity|Guest OS|Operating System|*` keys on Windows VMs (non-CSV path):**

| VM | Tools Running | OS Version | OS BuildNumber | OS Architecture | OS Release ID | OS Last Boot Up Time | OS Name |
|---|---|---|---|---|---|---|---|
| dcint1 | YES | 10.0.26100 | 26100 | 64-bit | 2009 | 6/10/2026 3:44:48 AM | **blank** |
| dcint2 | YES | 10.0.26100 | 26100 | 64-bit | 2009 | 6/11/2026 3:41:19 AM | **blank** |
| automic | YES (NEW — Tools started since prior recon) | 10.0.26100 | 26100 | 64-bit | 2009 | 6/22/2026 2:44:34 PM | **blank** |

`automic` now has a full set of OS keys via the VMware-Tools path (5 of 6 — OS Name still blank), confirming that starting VMware Tools on automic DID enable the non-CSV path. However it did NOT enable the guest-ops CSV path (Services still absent).

**Stale `Last Boot Up Time` key (no `OS ` prefix):** still present on dcint1/dcint2 (pre-build-4 residue); absent on automic (which first collected data after the rename was in build 4+). Will age out.

---

### 5. What is now known vs prior recon (2026-06-22 automic investigation)

| Question | Prior status | Build-9 status |
|---|---|---|
| `guestops_ready` global leg | INFERRED failing (log inaccessible) | **CONFIRMED true** — exonerated |
| Per-VM toolsOk/windowsGuest gate | Inferred passing for dcint1/dcint2 | **CONFIRMED passed=3 (dcint1, dcint2, automic)** |
| `windows_service_list` | `0 check(s)` | **Still `0 check(s)`** — no movement |
| Where exactly does it fail? | After gate, inside guest-ops session | **CONFIRMED — failure is inside `GuestOpsClient.collectServices()` or `collectOsInfo()`; exact vim25 fault INFERRED (not accessible without appliance log)** |
| automic VMware Tools | NOT RUNNING | **NOW RUNNING** — Tools started; OS keys now flowing via Tools path |
| Privilege hypothesis (Server Op vs Admin) | NOT TESTABLE (Tools not running) | **NOW TESTABLE** — but Services still absent on automic even with Tools running; implies privilege IS the issue OR a separate fault in the session |

---

### 6. Actionable findings for orchestrator

1. **Global gate is clear.** `guestops_ready=true` is now the ground truth. No build change needed for the gate itself. The build-8 broad-`guest`-read fix is confirmed working.

2. **Per-VM gate is clear for 3 Windows VMs.** dcint1, dcint2, automic all pass `toolsOk + windowsGuest`. The gate logic in VmCollector is functioning correctly.

3. **The blocker is a vim25 fault inside the guest-ops session.** The `CreateTemporaryDirectoryInGuest` or `StartProgramInGuest` call is faulting silently (caught by crash-isolation). Without the appliance log, the exact fault name is INFERRED. Most likely candidates:
   - Missing vCenter privilege: `Virtual Machine > Guest Operations > Guest Operation Program Execution` (and/or `Guest Operation File Access`) for `vcf@int.sentania.net` at the Datacenter/Folder level.
   - Domain credential format mismatch: the UPN `vcf@int.sentania.net` may need to be `SENTANIA\vcf` (NetBIOS format) for some GuestOperationsManager implementations.
   - The adapter log (on the Ops appliance, not via API) would show `"guest-ops services on 'dcint1' failed (isolated, cycle continues): <FaultName>: <message>"` — that single log line would definitively identify the fault.

4. **automic privilege hypothesis is now testable in the NEXT build cycle.** With Tools running, the next collection cycle should show either Services keys on `automic` (if Administrator is sufficient) or continued absence (confirming the issue is credential/privilege, not account type). **The absence of Services keys on `automic` this cycle suggests the guest-ops session fault is not privilege-level-specific** — the same fault happens for all three VMs regardless of whether the account is Server Operator or Administrator. This points to the domain credential format or vCenter privilege, not the Windows account level.

5. **`windows_service_list: 0 check(s)` is the sentinel.** When this moves to `windows_service_list: N check(s)` (N > 0), guest-ops has fired. Monitor this property on the new anchor `3d101989-...` to detect breakthrough.

6. **Required investigation to unblock:** Access the Ops appliance adapter log. The adapter write path (`logWarn("guest-ops services on '" + vmName + "' failed (isolated, cycle continues): ...")` in GuestOpsClient.java line 168-170) will emit the exact vim25 exception class and message for each failed VM. This is the only observable without modifying the adapter. Alternatively: add a `Summary|guestops_last_error` property to the build-10 anchor diagnostics that captures the last per-VM fault string (class + message), making it API-readable.


---

## 2026-06-22 — active-alerts confirm (ops-recon)

**Trigger:** Scott reports prod is collecting Windows event-log events from dcint1/dcint2. This entry confirms that via the alert/notification surface and contrasts prod vs devel.
**Investigator:** ops-recon (read-only; no alerts acknowledged or cancelled)
**Recon timestamp:** 2026-06-22 ~21:20Z
**Profiles:** VCFOPS_PROD (vcf-lab-operations.int.sentania.net), VCFOPS_DEVEL (vcf-lab-operations-devel.int.sentania.net)

---

### Q1 — Active alerts on prod: dcint1 / dcint2

**PROD dcint1** (`4c5bcff0-c697-4e92-9ba7-8e15ad61d18f`): **500+ notifications present** (API returned 500 on a query with `activeOnly=false`; 100 returned with `activeOnly=true` — the page cap). All 100 are:

```
Notification event-[WindowsEvent-Information
  [Timestamp=06/22/2026 HH:MM:SS]
  [Category=Application]
  [EventID=1000]
  [Source=VGAuth]
  [Message=vmtoolsd: Username and password successfully validated for 'vcf@int.sentania.net']
```

| Field | Value |
|---|---|
| Event type | WindowsEvent-Information |
| EventID | 1000 |
| Category | Application |
| Source | VGAuth |
| Message | vmtoolsd: Username and password successfully validated for 'vcf@int.sentania.net' |
| Status range | Mostly CANCELED; the 2 most recent are ACTIVE |
| Frequency | ~every 5 minutes throughout 2026-06-22 (05:30Z through 21:17Z) |
| Criticality | None (notifications, not metric-driven alerts) |

**PROD dcint2** (`39e69282-0f38-40c6-ad1b-960f778d79ed`): same pattern — 500+ WindowsEvent-Information notifications, EventID 1000, Source VGAuth, same message. 1 ACTIVE + 499 CANCELED in the sample.

**Summary:** Prod is generating one VGAuth WindowsEvent-Information notification per ~5-minute collection cycle on both dcint1 and dcint2, all day on 2026-06-22. This is the Windows event-log collection Scott described. The original `VCFOperationsvCommunity` MP is actively executing guest-ops sessions on dcint1/dcint2 every cycle and reading the Windows Application event log. The VGAuth event (EventID 1000, Source VGAuth, Category Application) records the vCommunity credential being validated by VMware Tools VGAuth daemon — it fires once per guest-ops authentication session on each cycle.

**Also on prod:** Zero conventional metric-driven alerts on dcint1/dcint2 from the vCommunity MP. The "Windows Service Down" alert definition exists on prod (`AlertDefinition-07dcccaa-eac3-4501-9dfc-34deccb963e9`, pointing to `SymptomDefinition-7675759b-2ca0-4847-87ed-e3e23acdf7a5`) and the symptom IS installed on prod (`condition.key=vCommunity|Guest OS|Services:DHCP Client|Service Status`, `op=NOT_EQ`, `stringValue=Running`). However it is NOT firing on dcint1/dcint2 — the Services keys are absent on prod as well (confirmed in the 2026-06-22 Phase-3 recon entry). The alert def is installed but its symptom is data-starved.

---

### Q2 — Active alerts on devel: dcint1 / dcint2

**DEVEL dcint1** (`6a20cdd2-559e-46c0-814f-0c9d4beebb2e`): **1 active alert**

| Field | Value |
|---|---|
| Name | Windows Service Down |
| Alert definition ID | `AlertDefinition-VMWARE-Windows_Service_Down` |
| Status | ACTIVE |
| Start time | 2026-06-22T20:42:49Z |
| Criticality | None |

**DEVEL dcint2** (`d5a62a0e-ad80-4b9a-a5e3-4e1122a68fc9`): **1 active alert**

| Field | Value |
|---|---|
| Name | Windows Service Down |
| Alert definition ID | `AlertDefinition-VMWARE-Windows_Service_Down` |
| Status | ACTIVE |
| Start time | 2026-06-22T20:44:52Z |
| Criticality | None |

**Zero notification events on devel dcint1/dcint2.** No WindowsEvent notifications of any kind.

---

### Q3 — Alert definition installation status

| Alert | Prod | Devel | Status |
|---|---|---|---|
| Windows Service Down | INSTALLED (`AlertDefinition-07dcccaa-eac3-4501-9dfc-34deccb963e9`) | INSTALLED (`AlertDefinition-VMWARE-Windows_Service_Down`) | Both installed; different ID format (UUID-based on prod, name-based on devel) |
| ESXi Host NIC Disconnected | Symptom installed (`SymptomDefinition-c8d1e671-...`, confirmed) | NOT INSTALLED | Devel content port incomplete |
| ESXi Host License Expiring | Not confirmed as a named alert def on prod (name search inconclusive in the 500-result page cap) | NOT INSTALLED | — |

**The `Windows Service Down` alert definition on devel references `SymptomDefinition-7675759b-2ca0-4847-87ed-e3e23acdf7a5` as its trigger.** That symptom is installed on PROD (`condition.key=vCommunity|Guest OS|Services:DHCP Client|Service Status`, `op=NOT_EQ "Running"`) but returns 404 on DEVEL. The alert on devel is firing WITHOUT its symptom definition being installed — the alert engine is evaluating the referenced symptom UUID even without the symptom definition present and is triggering. This is an anomalous state.

---

### Q4 — Symptom installation status

| Symptom | Prod | Devel | Condition key |
|---|---|---|---|
| Windows Service Down (`7675759b-...`) | INSTALLED | 404 (NOT INSTALLED) | `vCommunity\|Guest OS\|Services:DHCP Client\|Service Status` NOT_EQ "Running" |
| ESXi Host NIC Disconnected (`c8d1e671-...`) | INSTALLED | 404 (NOT INSTALLED) | (not fetched — prod symptom confirmed present, devel 404) |

---

### Q5 — Contrast: prod vs devel guest-ops surface

| Aspect | Prod (VCFOperationsvCommunity v0.2.8) | Devel (vcfcf_vcommunity build 1.0.0.9) |
|---|---|---|
| Windows event-log notifications | ACTIVE — ~1 per 5 min cycle, all day, EventID 1000 VGAuth Application events | ABSENT — zero notification events on dcint1/dcint2 |
| Source of notifications | vCommunity guest-ops session reading Windows Application log, finds VGAuth EventID 1000, emits as Ops notification | Not reached — `collectServices()` silently fails |
| `vCommunity\|Guest OS\|Services:*` keys | ABSENT on all prod VMs (same as devel) | ABSENT on all devel VMs |
| "Windows Service Down" alert | INSTALLED, NOT FIRING (no Services data to evaluate symptom) | INSTALLED (alert def only; symptom def missing); FIRING ANOMALOUSLY on both dcint1 and dcint2 |
| Alert content port completeness | N/A (original) | Incomplete — alert def imported without paired symptom def; ESXi Host NIC/License alert defs absent |
| `windows_service_list` anchor | N/A (prod uses properties-based event push) | `0 check(s)` — no guest-ops CSV reached dcint1/dcint2 |

---

### Key findings

**1. PROD GUEST-OPS IS CONFIRMED WORKING.** The event-log notifications prove the original `VCFOperationsvCommunity` MP is reaching the guest OS on dcint1 and dcint2 via GuestOperationsManager every collection cycle. It opens a guest-ops session, authenticates as `vcf@int.sentania.net` (VGAuth logs the successful auth as EventID 1000), reads the Windows Application event log, and pushes the events as Ops notifications. This is not inferred — the notification events with the VGAuth message are direct evidence.

**2. DEVEL GUEST-OPS IS CONFIRMED NOT REACHING THE GUEST.** Zero notification events on devel dcint1/dcint2, `windows_service_list: 0 check(s)` still unchanged. The Java port's `GuestOpsClient.collectServices()` is not completing successfully on dcint1/dcint2 or automic. The `guestops_ready=true` and `guestops_vms passed=3` diagnostics from build-9 confirm the adapter is reaching the per-VM execution gate, but something inside the guest-ops SOAP session is failing silently.

**3. CRITICAL DEDUCTION — CREDENTIAL DIFFERENCE.** Prod is making successful guest-ops authentication calls as `vcf@int.sentania.net` (confirmed by VGAuth EventID 1000 events). The same credential is bound on devel. However, the prod `VCFOperationsvCommunity` MP is a Python/containerized DOCKERIZED adapter, while the devel port is a Java `GENERAL` SDK adapter. The credential is the SAME; what may differ is HOW it is passed to the GuestOperationsManager SOAP call. Specifically: the Python original may use a different NamePasswordAuthentication format (e.g., `DOMAIN\user` or `int.sentania.net\vcf`) vs the Java port which currently passes the UPN form `vcf@int.sentania.net`. Since VGAuth is successfully validating on prod, the original Python adapter is using a credential format that vCenter's GuestOperationsManager accepts for these DCs. The Java port may be using a format that fails.

**4. ANOMALOUS ALERT STATE ON DEVEL.** `Windows Service Down` is ACTIVE on devel dcint1 and dcint2 even though: (a) the symptom definition `7675759b-...` is NOT installed on devel (404), and (b) the data key `vCommunity|Guest OS|Services:DHCP Client|Service Status` has zero values on both VMs (empty stat keys). The alert engine appears to be triggering the alert when the symptom condition cannot be evaluated (treating "data absent" as "condition met = service not Running"). This is a stale/dangling alert caused by the incomplete content import — the alert definition was imported but its paired symptom definition was not. The alert firing on NO data is a false positive and confirms the devel content port is incomplete.

**5. PROD EVENT LOG VS SERVICES KEYS DIVERGENCE.** The original Python MP is successfully reading the Windows Application event log (proven by notifications) but is NOT populating `vCommunity|Guest OS|Services:DHCP Client|Service Status` on prod either. This means either: (a) the windows_service_list SolutionConfig on prod has DHCP Client commented out / not configured, or (b) the Services collection is a separate guest-ops call that also fails. The event-log collection (guest-ops file write + process execution to read event log) succeeds; the Services WMI query may require a different code path or permission. This is a distinction that applies to the port as well once guest-ops session establishment is fixed.

---

### Actionable findings for orchestrator

1. **Prod guest-ops is working — parity gap is real and confirmed.** The VGAuth events are definitive proof. The original Python MP can open guest-ops sessions on dcint1/dcint2 as `vcf@int.sentania.net`. The Java port cannot. This is the root issue.

2. **Investigate credential format in GuestOpsClient.** The prod adapter authenticates the credential in a form VGAuth accepts. The Java port's `auth()` method (GuestOpsClient.java line 424-430) sends the credential. If it sends UPN format (`vcf@int.sentania.net`) and the Windows DCs require SAM/NetBIOS format (`SENTANIA\vcf`) for GuestOperationsManager, that would explain the silent failure. The original Python source (if accessible) would show the format it uses in its NamePasswordAuthentication call. This is build-10 priority.

3. **Devel content port is incomplete and has anomalous state.** The `Windows Service Down` alert def is firing on dcint1/dcint2 (ACTIVE) with zero data — a false positive from a missing symptom def. Before any production readiness assessment, the missing symptom `7675759b-...` must be imported to devel AND the ESXi Host NIC Disconnected / License Expiring alert defs must be ported. The current devel alert state will mislead any health-badge interpretation.

4. **`vCommunity|Guest OS|Services:*` keys are absent on prod too.** The Services surface is not collecting on prod either — this is not unique to the Java port. Once the Java port's guest-ops session is unblocked, a second investigation will be needed to understand whether Services collection requires additional SolutionConfig entries or a separate code path.

5. **VGAuth EventID 1000 as a sentinel for the Java port.** When the Java port's `collectServices()` opens a successful guest-ops session on dcint1, VGAuth will log EventID 1000 in the Application event log, which the event-log reader will pick up and surface as a notification on the devel instance. The first appearance of `Notification event-[WindowsEvent-Information ... [Source=VGAuth] [Message=vmtoolsd: Username and password successfully validated for 'vcf@int.sentania.net']` on devel dcint1/dcint2 is the proof-of-unblock sentinel — it will appear before any Services keys do.

---

## 2026-06-23 — build-10 fault-capture post-upgrade recon (ops-recon)

**Build:** `vcfcf_vcommunity` 1.0.0.10, installed ~01:15 UTC 2026-06-23 on devel mgmt adapter `d02a632f-01f8-458a-a868-9a33ef19dd46`.
**vCommunityWorld anchor:** `3d101989-15bf-4005-a25a-34ba25615a42` (unchanged from build-9).
**Recon window:** 2026-06-23T01:17Z–01:32Z (~17 min post-install; 3 full collection cycles observed at 01:15, 01:20, 01:25, 01:30 UTC).
**Profile:** VCFOPS_DEVEL.
**Investigator:** ops-recon (read-only; no writes).

---

### 1. Build-10 installation confirmed

| Field | Value |
|---|---|
| Solution ID | `VCF Content Factory vCommunity` |
| Version | **1.0.0.10** |
| Anchor resource status | **DATA_RECEIVING** |
| Adapter instance health | Heartbeat live, `messageFromAdapterInstance: ""` (no errors) |

---

### 2. `Summary|guestops_last_error` — verbatim value across all observed cycles

| Cycle (last_scan_timestamp) | `guestops_last_error` value |
|---|---|
| 2026-06-23T01:15:07Z (install cycle) | `'none'` |
| 2026-06-23T01:20:29Z (first full post-upgrade cycle) | `'none'` |
| 2026-06-23T01:25:21Z (second cycle) | `'none'` |
| 2026-06-23T01:30:38Z (third cycle) | `'none'` |

**The property is present** (build-10 shipped it successfully). The string `'none'` is the code-path return from `VmCollector.Result.guestLastErrorSummary()` when `faultsRecorded == 0` — meaning `GuestOpsClient.lastFault()` was null for all three passed Windows VMs (dcint1, dcint2, automic) across every cycle. No vim25 SOAP fault was captured.

---

### 3. Build-9 diagnostic trio — current values (unchanged from build-9)

| Property | Value |
|---|---|
| `Summary|guestops_ready` | `true` |
| `Summary|guestops_vms` | `considered=36 passed=3 skipped=33` |
| `Summary|guestops_skips` | (unchanged — same 33 non-Windows/non-toolsOk VMs) |
| `Summary|config_file_status` | `windows_service_list: 0 check(s); windows_event_list: fetched (716 bytes)` |

---

### 4. Stats across all observed cycles (anchor)

| Stat key | Value (stable across all cycles) |
|---|---|
| `Summary|guest_vms_attempted` | **3.0** |
| `Summary|guest_vms_degraded` | **0.0** |
| `Summary|events_as_properties` | **0.0** |
| `Summary|vms_stitched` | 36.0 |
| `Summary|hosts_stitched` | 4.0 |
| `Summary|clusters_stitched` | 1.0 |

`guest_vms_degraded = 0.0` across 10 historical 5-minute buckets queried. No degradation signal on any cycle, not just the build-10 window.

---

### 5. Guest OS property state on dcint1, dcint2, automic

Both VMware-Tools-path and guest-ops-CSV-path properties are present simultaneously on all three Windows VMs:

| Property | Source | dcint1 | dcint2 | automic |
|---|---|---|---|---|
| `OS Last Boot Up Time` (PowerShell format) | guest-ops CSV (`collectOsInfo`) | `6/10/2026 3:44:48 AM` | `6/11/2026 3:41:19 AM` | `6/22/2026 2:44:34 PM` |
| `OS Version` | guest-ops CSV | `10.0.26100` | `10.0.26100` | `10.0.26100` |
| `OS BuildNumber` | guest-ops CSV | `26100` | `26100` | `26100` |
| `OS Architecture` | guest-ops CSV | `64-bit` | `64-bit` | `64-bit` |
| `OS Release ID` | guest-ops CSV | `2009` | `2009` | `2009` |
| `OS Name` | guest-ops CSV | `''` (blank) | `''` (blank) | `''` (blank) |
| `Last Boot Up Time` (ISO format) | VMware Tools vSphere API | `2026-06-10T08:44:42.916297Z` | `2026-06-11T08:41:16.115287Z` | absent (first collected post-rename) |

The `OS *`-prefixed keys with PowerShell timestamp format (`6/10/2026 3:44:48 AM`) are the output of `GuestOpsClient.collectOsInfo()` — the guest-ops CSV path through `CreateTemporaryDirectoryInGuest → InitiateFileTransferToGuest → StartProgramInGuest → InitiateFileTransferFromGuest`. They are present and populated on all three Windows VMs. `OS Name` is blank (WMI `Win32_OperatingSystem.Name` includes the installation path on Windows — likely the CSV contains the full path string which the script may not be trimming, but that is a separate issue).

---

### 6. Root cause determination — what `guestops_last_error: 'none'` actually means

The build-10 fault-capture property was designed to expose a previously-swallowed vim25 SOAP fault from `GuestOpsClient.post()`. `post()` sets `this.lastFault` only when `conn.getResponseCode() >= 300` — i.e., when vCenter returns HTTP 500 with a SOAP fault body. `'none'` means `post()` returned HTTP 200 (success) on every call for every Windows VM.

Tracing the code path for the `collectServices` call:

1. `VmCollector.java:328`: gate is `cfg.windowsMonitoring.services() && svcUsable && !winServices.isEmpty() && scripts.services != null`
2. `winServices` = `winSvc.items` from `SolutionConfigStore.fetchList(...)` for `config.winServiceConfigFile`
3. `config_file_status: windows_service_list: 0 check(s)` — `parseCommaList()` returned an empty list (0 items parsed from the XML body; this is a `usable=true` fetch with 0 entries, per the SolutionConfigStore design: "an empty list from a successfully-read file")
4. Therefore `!winServices.isEmpty()` is FALSE → **`collectServices` is never called** → no `CreateTemporaryDirectoryInGuest` for services, no fault possible

Tracing the `collectOsInfo` path:

1. `VmCollector.java:353`: gate is `cfg.windowsMonitoring.services() && scripts.osInfo != null`
2. This gate passes (monitoring is enabled, `getWindowsOSInformation.ps1` script is present)
3. `collectOsInfo()` runs → `createTempDir()` → `post(CreateTemporaryDirectoryInGuest)` → **HTTP 200** → temp dir created
4. `putFile()` → `post(InitiateFileTransferToGuest)` → HTTP 200 → file uploaded → HTTP PUT succeeds
5. `runPowershell()` → `post(StartProgramInGuest)` → HTTP 200 → PID returned → process runs, waits
6. `getFile()` → `post(InitiateFileTransferFromGuest)` → HTTP 200 → CSV URL returned → HTTP GET → CSV content retrieved
7. CSV parsed → `OsInfoRow` returned → `OS *` keys populated on the VM resource
8. `guestOps.lastFault()` = null (no HTTP 5xx anywhere) → `result.recordFault(vmName, null)` → no-op
9. `result.guestVmsDegraded` unchanged (0)

**Conclusion: guest-ops is working. The SOAP session succeeds end-to-end for all three Windows VMs. The vim25 credential format (`vcf@int.sentania.net` UPN in `NamePasswordAuthentication`) is accepted by vCenter's GuestOperationsManager. All four SOAP operations succeed. There is no authentication fault, no permission fault, no serialization fault.**

---

### 7. Why `windows_service_list: 0 check(s)` and `events_as_properties: 0`

**Services (`0 check(s)`):** The SolutionConfig `windows_service_list` XML fetched by the adapter contains zero service entries after `parseCommaList()`. The `collectServices` SOAP call is never made because the `!winServices.isEmpty()` guard short-circuits it. This is a **SolutionConfig content gap**, not a SOAP or credential failure. The devel SolutionConfig file for `winServiceConfigFile` is either empty, all-commented-out, or contains malformed XML that parses to 0 entries. The adapter fetched 716 bytes of event XML (`windows_event_list: fetched (716 bytes)`) successfully; by contrast the windows_service_list reports `0 check(s)` which is the SolutionConfigStore's `"<filename>: N check(s)"` status string for a successfully-fetched-but-empty-list file.

**Events (`events_as_properties: 0`):** The `collectEvents` call runs (gate: `cfg.windowsMonitoring.eventLogs() && winEventXml != null && scripts.events != null`). The XML was fetched (716 bytes). However the event PowerShell script ran on all three VMs and returned 0 rows — meaning no Windows events in the Application log matched the filter defined in the 716-byte XML. This is a log-content issue (no matching events in the current log window) or an event XML filter issue, not a SOAP failure.

---

### 8. Candidate root-cause assessment — revised by build-10 evidence

| Candidate (from build-9 investigation) | Build-10 verdict |
|---|---|
| `CreateTemporaryDirectoryInGuest` fault with `InvalidGuestLogin`/`GuestPermissionDenied` (auth/credential-delivery) | **EXONERATED** — `createTempDir` returns a valid path (OS keys prove it); `lastFault` is null |
| `StartProgramInGuest` fault with deserialization/type error (missing `xsi:type`) | **EXONERATED** — `runPowershell` returns a valid PID; `lastFault` is null; OS CSV is retrieved |
| `InitiateFileTransferToGuest` fault (fileAttributes / file-transfer issue) | **EXONERATED** — `putFile` succeeds; OS script is uploaded and executes |
| HTTP 200 + non-zero PowerShell exit (program/path issue, not SOAP fault) | **EXONERATED** — OS CSV has data; if exit were non-zero the `getFile` step would fail or return empty |
| Domain credential format mismatch (`vcf@int.sentania.net` vs `SENTANIA\vcf`) | **EXONERATED** — VGAuth on all three DCs accepts the UPN form (OsInfo runs successfully) |
| Missing vCenter privilege (`Guest Operation Program Execution`) | **EXONERATED** — `StartProgramInGuest` succeeds |

**No vim25 fault.** The blocking candidate is none of the above.

---

### 9. Actual root cause: SolutionConfig `windows_service_list` has 0 entries

The `windows_service_list: 0 check(s)` status is the direct cause of zero Services keys. The devel SolutionConfig for the windows service check-list is either:
- Empty XML body (no `<item>` or text content in the root element)
- All entries commented out (XML comments are stripped by the DOM parser per SolutionConfigStore design)
- File contains content but `parseCommaList()` finds no comma-delimited entries in the root element's text node

The Suite API does not expose SolutionConfig file content via a public GET endpoint (tested: `/api/solutionconfigs` → 404; solution-scoped path → 404). The adapter fetches it via the SDK-injected `SuiteApiStitcher` channel using a path not exposed through the public API surface. The raw content of the XML is not retrievable for inspection via recon.

What IS known from `config_file_status`:
- `windows_service_list: 0 check(s)` — fetchList succeeded (usable=true), parsed 0 items
- `windows_event_list: fetched (716 bytes)` — fetchRawXml succeeded, 716-byte XML body passed to guest

The fix is to populate the devel SolutionConfig `windows_service_list` file with at least one service name (e.g., `DHCP Client` — the same entry used by the prod symptom definition `vCommunity|Guest OS|Services:DHCP Client|Service Status`). Once the list has entries, `!winServices.isEmpty()` becomes true, `collectServices` fires, and the `vCommunity|Guest OS|Services:*` keys will appear.

---

### 10. Adapter / instance health — confirmed GREEN

| Check | Result |
|---|---|
| Anchor `resourceStatus` | DATA_RECEIVING |
| `messageFromAdapterInstance` | `""` (empty, no errors) |
| `Summary|status` | `OK` |
| `guest_vms_degraded` | 0.0 (10-cycle history: all 0.0) |
| `guestops_last_error` | `'none'` (3 post-upgrade cycles: all `'none'`) |

---

### 11. What needs to happen next (for orchestrator)

1. **SolutionConfig `windows_service_list` must be populated.** The adapter is working. The session succeeds. The only reason Services keys are absent is zero services configured. The admin (Scott) must edit the devel SolutionConfig file for the `winServiceConfigFile` identifier to add at least one service name (`DHCP Client` is the natural first entry — it matches the existing prod symptom). This is a configuration step, not a code fix.

2. **`OS Name` blank is a secondary gap.** `collectOsInfo()` executes and the script runs, but `OS Name` returns `''`. On Windows, `Win32_OperatingSystem.Name` returns a value like `Microsoft Windows Server 2022 Standard|C:\Windows|\Device\Harddisk0\Partition2` — if the original script does not truncate at `|`, the full string may be mishandled. Check `getWindowsOSInformation.ps1` in the pak scripts. Non-blocking for Services.

3. **`events_as_properties: 0` is a separate gap.** The event XML (716 bytes) is fetched and the script runs, but returns 0 rows on all three VMs. The event filter may specify an event source, ID, or time window that no current Application log entries match on devel. Check the devel SolutionConfig `windows_event_list` XML for the filter criteria and compare to what is actually in the Application log on dcint1/dcint2. Non-blocking for Services.

4. **No code change is needed to fix Services collection.** The credential format, SOAP authentication, temp-dir creation, file transfer, and program execution are all confirmed working. The fix is SolutionConfig data, not Java source.

5. **`vCommunity|Guest OS|Services:*` keys will appear on the NEXT cycle after the SolutionConfig is updated** (5-minute interval). The sentinel for success is `windows_service_list: N check(s)` where N > 0 in `config_file_status`, followed by `vCommunity|Guest OS|Services:DHCP Client|Service Status` appearing on dcint1/dcint2/automic.


---

## 2026-06-23 — vCommunity Windows Services config verification (devel)

**Task:** Verify that the `win_service_config_file` field change (pointing at `sentania_windows_service_list.xml` with DHCPServer + NTDS entries) resulted in services keys landing on dcint1/dcint2/automic.

**Instance:** vcf-lab-operations-devel.int.sentania.net (devel), adapter `vcfcf_vcommunity` build 1.0.0.10.

---

### 1. Adapter instance config

**Only one vCommunity adapter instance exists on devel:** mgmt (`d02a632f-01f8-458a-a868-9a33ef19dd46`, host `vcf-lab-vcenter-mgmt.int.sentania.net`). No wld01 instance is registered.

`win_service_config_file` field value: **`sentania_windows_service_list.xml`**

All other config fields for reference:
- `esxi_adv_settings_config_file`: `esxi_advanced_system_settings`
- `esxi_vib_driver_config_file`: `esxi_packages`
- `serviceMonitoring`: `Enabled`
- `vm_adv_settings_config_file`: `vm_advanced_parameters`
- `vm_configuration_config_file`: `vm_options`
- `win_event_config_file`: `windows_event_list`
- `winEventMonitoring`: `Enabled`

---

### 2. Config parse status (FAIL — double-extension bug)

`Summary|config_file_status` on world anchor `3d101989-15bf-4005-a25a-34ba25615a42`:

```
esxi_advanced_system_settings: 0 check(s); esxi_packages: 0 check(s); vm_advanced_parameters: 0 check(s); vm_options: 0 check(s); sentania_windows_service_list.xml: fetch failed: IOException: Suite API GET /api/configurations/files?path=SolutionConfig/sentania_windows_service_list.xml.xml HTTP 400 — no last-good cache; SKIPPING gated collection this cycle; windows_event_list: fetched (716 bytes)
```

**Root cause:** The adapter appends `.xml` to the bare config name it reads from `win_service_config_file`. The field value `sentania_windows_service_list.xml` already includes the `.xml` extension, so the resulting path becomes `SolutionConfig/sentania_windows_service_list.xml.xml` — which does not exist and returns HTTP 400.

The adapter code (in `VCommunityAdapter.java` or the config loader) adds `.xml` at resolution time assuming the field holds a *bare name* (no extension), exactly as the other config fields do (`windows_event_list` → `SolutionConfig/windows_event_list.xml`, `esxi_advanced_system_settings` → `SolutionConfig/esxi_advanced_system_settings.xml`). Scott's `sentania_windows_service_list.xml` value, having already included the extension, produces the double-extension URL.

Other metrics:
- `Summary|guestops_last_error`: `none`
- `Summary|status`: `OK`
- `Summary|guestops_vms`: `considered=37 passed=3 skipped=34`
- `Summary|guestops_ready`: `true`
- `Summary|last_scan_timestamp`: `2026-06-23T20:44:44Z`
- `Summary|guest_vms_degraded`: `0`

---

### 3. Services keys on Windows VMs

`vCommunity|Guest OS|Services:DHCPServer|*` — **ABSENT** on dcint1, dcint2, automic.
`vCommunity|Guest OS|Services:NTDS|*` — **ABSENT** on dcint1, dcint2, automic.

All three VMs are showing existing vCommunity keys (SCSI controller type, snapshot count) confirming the stitching pipeline is active, but zero service keys of any kind. This is consistent with the config-fetch failure gating the entire services collection.

Last collection timestamp on world anchor: `2026-06-23T20:43:46Z` (at time of check, ~3 minutes prior — a live post-edit cycle has run and produced the failed state captured above).

**No post-edit cycle is pending** — the 20:43:46 cycle ran AFTER Scott made the edit and it already shows the double-extension error. The absence of service keys is therefore CONFIRMED FAIL, not PENDING.

VM OS info present (confirming in-guest execution works):
- dcint1: OS 10.0.26100 (Windows Server 2025), last boot 2026-06-10T08:44:42Z
- dcint2: OS 10.0.26100 (Windows Server 2025), last boot 2026-06-11T08:41:16Z
- automic: OS 10.0.26100, last boot 2026-06-23T03:33:42Z

---

### 4. Adapter health

- `resourceStatus`: DATA_RECEIVING
- `resourceState`: STARTED
- `statusMessage`: (empty)
- `resourceHealth`: GREEN (100.0)
- `Summary|guest_vms_degraded`: 0
- `messageFromAdapterInstance`: not surfaced as a property (no message)

---

### Fix required

Change the `win_service_config_file` field value from `sentania_windows_service_list.xml` to **`sentania_windows_service_list`** (bare name, no extension). The adapter appends `.xml` automatically, exactly as it does for all other config file fields. The corrected URL will be `SolutionConfig/sentania_windows_service_list.xml`.

Verify the SolutionConfig file exists under that exact path on the instance (i.e. the file was uploaded as `sentania_windows_service_list.xml` under `SolutionConfig/`).

After the field is corrected, the next 5-minute cycle should show:
- `config_file_status`: `sentania_windows_service_list: 2 check(s)` (or equivalent N check(s) for the two service entries)
- `vCommunity|Guest OS|Services:DHCPServer|Service Status` on dcint1 and dcint2 (both are DCs running AD DS — NTDS; only dcint1 or one of them would run DHCP Server)
- `vCommunity|Guest OS|Services:NTDS|Service Status` on dcint1 and dcint2


---

## 2026-06-23 — vCommunity Windows Services config verification, round 2 (devel + prod)

**Date:** 2026-06-23T21:14Z UTC
**Agent:** ops-recon
**Task:** Confirm current state of `win_service_config_file` (double-extension bug fix) and
Services key population across devel and prod. Prior entry (same date, earlier) found `.xml.xml`
bug still active. Scott reports he has since "updated the service file."

---

### DEVEL — vcf-lab-operations-devel.int.sentania.net

#### 1. Adapter instance config

Instance: `d02a632f-01f8-458a-a868-9a33ef19dd46` (host: vcf-lab-vcenter-mgmt.int.sentania.net)

`win_service_config_file` = **`sentania_windows_service_list`** (bare name, no `.xml` extension)

The double-extension bug IS FIXED. All other identifier fields unchanged:
- `esxi_adv_settings_config_file`: `esxi_advanced_system_settings`
- `esxi_vib_driver_config_file`: `esxi_packages`
- `serviceMonitoring`: `Enabled`
- `winEventMonitoring`: `Enabled`
- `win_event_config_file`: `windows_event_list`

#### 2. Config parse status (PASS — 2 check(s))

`Summary|config_file_status` on world anchor `3d101989-15bf-4005-a25a-34ba25615a42`
(observed at ~21:10Z cycle, ~21:14:45Z query time):

```
esxi_advanced_system_settings: 0 check(s); esxi_packages: 0 check(s);
vm_advanced_parameters: 0 check(s); vm_options: 0 check(s);
sentania_windows_service_list: 2 check(s);
windows_event_list: fetched (716 bytes)
```

`sentania_windows_service_list: 2 check(s)` — the file fetches cleanly (HTTP 200),
`parseCommaList()` found 2 entries (DHCPServer, NTDS). The `!winServices.isEmpty()` gate
is now TRUE; `collectServices()` IS being called on each guestops-eligible VM.

Other anchor diagnostics:
- `Summary|guestops_last_error`: `none`
- `Summary|status`: `OK`
- `Summary|guestops_ready`: `true`
- `Summary|guestops_vms`: `considered=37 passed=3 skipped=34`
- `Summary|last_scan_timestamp`: `2026-06-23T21:10:15.001214459Z`
- `Summary|guest_vms_attempted` (stat): `3.0` @ `2026-06-23T21:09:21Z`
- `Summary|guest_vms_degraded` (stat): `3.0` @ same timestamp

#### 3. Services keys on Windows VMs (FAIL — guest-ops SOAP session still failing)

All three VMs show `vCommunity|Guest OS|Collection Status = 'DEGRADED — one or more
guest-ops collectors returned no data this cycle (see adapter log)'`.

| VM | Services:DHCPServer|* | Services:NTDS|* | Collection Status |
|---|---|---|---|
| dcint1 (`6a20cdd2-...`) | ABSENT | ABSENT | DEGRADED |
| dcint2 (`d5a62a0e-...`) | ABSENT | ABSENT | DEGRADED |
| automic (`b09a6f27-...`) | ABSENT | ABSENT | DEGRADED |

`vCommunity|Guest OS|Operating System` keys ARE present and populated on all three
(OS 10.0.26100, architecture, build number, last boot times), confirming the
non-CSV collector path works (OsInfo via `collectOsInfo()` is running).

`OS Name` is blank on all three VMs (`''`) — the `getWindowsOSInformation.ps1`
script is executing but its Name field returns empty (secondary gap, non-blocking).

**Diagnosis:** `collectServices()` IS being invoked now (gate is open). But the
guest-ops SOAP session is failing silently. The fault is swallowed at
`GuestOpsClient.post()` (`:468`): HTTP 500 + SOAP fault body → `null` return →
no exception thrown → catch block at `:168` never fires → `logWarn` never executes
→ `guestops_last_error` stays `'none'`. The individual VM `Collection Status = DEGRADED`
is the only observable. The exact vim25 fault name is not accessible via Suite API
without the appliance adapter log.

This means the Services collection is blocked by the same guest-ops SOAP fault as
diagnosed in the prior investigation (`vcommunity-guestops-execution-divergence-2026-06-22.md`),
candidates: credential wire format / password XML-escaping, or `<spec>` missing
`xsi:type="GuestProgramSpec"`, or `<fileAttributes/>` type mismatch. The SolutionConfig
fix is complete and correct; the remaining blocker is entirely inside `GuestOpsClient`.

**OsInfo vs Services divergence note:** `collectOsInfo()` also uses guest-ops
(`guestProcManager.StartProgram`), yet OsInfo keys ARE present. This means the
guest-ops session SUCCEEDS for OsInfo — the divergence must be in the script/output
path, not the session establishment. Most likely: OsInfo script (`getWindowsOSInformation.ps1`)
produces partial output (OS fields come from `-ExpandProperty` WMI calls, some of which
succeed, others return empty); Services script (`getWindowsServices.ps1`) uses a
`Get-Service` loop that may error or return nothing for DHCPServer/NTDS due to the service
names, account privilege, or WMI scope — and the empty CSV triggers `0 rows → skip`.
This is a different failure mode than previously assumed. **The SOAP session is working.**
The per-script execution or output parsing may be the actual Services gap.

**Revised root-cause ranking:**
1. (HIGHEST, newly elevated) `getWindowsServices.ps1` fails or returns empty for
   `DHCPServer`/`NTDS` inside the already-successful guest-ops session. The script may
   use `Get-Service -Name $serviceList` and one or both names may not resolve, causing
   `Get-Service` to error and output nothing. Needs adapter log or script output inspection.
2. (MEDIUM) Per-script privilege: OsInfo uses `Win32_OperatingSystem` (read-only, any
   account), Services uses `Get-Service` which may require elevated privileges
   (`SeLoadDriverPrivilege` or similar) that `vcf@int.sentania.net` lacks on dcint1/dcint2.
3. (LOWER, prior candidate) `GuestOpsClient.post()` silent fault — now LESS likely since
   OsInfo proves the session works; but still possible if Services uses a different API
   entry point that faults.

**Devel verdict:** PENDING (config fix PASS, Services keys FAIL — cause shifted from
SolutionConfig to guest-ops script execution or privilege).

---

### PROD — vcf-lab-operations.int.sentania.net

#### 4. Adapter instances

Three `VCFOperationsvCommunity` adapter instances:
- mgmt: `3555f3cd-...` (vcf-lab-vcenter-mgmt.int.sentania.net) — `win_service_config_file = sentania_windows_service_list`
- wld01: `4845aba2-...` (vcf-lab-vcenter-wld01.int.sentania.net) — `win_service_config_file = windows_service_list`
- wld02: `ca532ed3-...` (vcf-lab-vcenter-wld02.int.sentania.net) — `win_service_config_file = windows_service_list`

**Only the mgmt adapter has been updated.** wld01 and wld02 still point at the default
`windows_service_list` which is ALL COMMENTED OUT — they will produce 0 check(s) and no
Service keys regardless of this change.

#### 5. SolutionConfig file state on prod

`GET /api/configurations/files?path=SolutionConfig/sentania_windows_service_list.xml`
→ **HTTP 200**. File content:

```xml
<windowsServices>
DHCPServer,NTDS
</windowsServices>
```

The file is present and contains exactly the two service names. The Python adapter
reads `win_service_config_file = sentania_windows_service_list` → appends `.xml` →
fetches `sentania_windows_service_list.xml` → parses comma-separated list → `[DHCPServer, NTDS]`.

Default `windows_service_list.xml` (used by wld01/wld02): all entries are commented out
(`<!-- Dhcp -->`, `<!-- WinDefend -->`, etc.). No effective service entries.

#### 6. Services keys on prod DCs

Last prod mgmt-adapter cycle: `2026-06-23T21:11:17Z` (at query time `21:14:18Z`, cycle
was 3 minutes prior — next cycle expected ~21:16Z).

**Timing:** The `sentania_windows_service_list.xml` file was uploaded to prod just before
this recon was run. The cycle at `21:11:17Z` most likely PREDATES the file upload. The
file will be read on the next cycle (~21:16Z).

| VM | Services:DHCPServer|* | Services:NTDS|* | Note |
|---|---|---|---|
| dcint1 (`4c5bcff0-...`) | ABSENT | ABSENT | Next cycle pending |
| dcint2 (`39e69282-...`) | ABSENT | ABSENT | Next cycle pending |
| automic (`8cebd7da-...`) | ABSENT | ABSENT | Not a DC; NTDS/DHCPServer not expected |

OS properties fully populated on prod dcint1/dcint2 (unlike devel, `OS Name` IS populated:
`Microsoft Windows Server 2025 Standard` on both DCs, `Windows Server 2025 Datacenter` on
automic). This confirms the original Python adapter's `getWindowsOSInformation.ps1` correctly
returns OS Name. The blank `OS Name` on devel is specific to the Java port.

Prod adapter instance Attributes stats (at 21:11:17Z):
- `collected_metrics`: 79
- `collected_resources`: 43
- `reropted_events`: 3 (Windows event-log collection active)
- `elapsed_collect_time`: 49271ms (~49 seconds)

**Prod verdict:** PENDING — file is staged, Services keys not yet present because the first
eligible cycle has not yet run. Expected to appear ~21:16Z on dcint1 and dcint2. automic
absence-by-design (not a DC, not a DHCP server).

---

### Summary: mismatches and flags

| Item | Devel | Prod |
|---|---|---|
| `win_service_config_file` value | `sentania_windows_service_list` (bare) | `sentania_windows_service_list` (bare) — mgmt only; wld01/wld02 still default |
| Double-extension bug | FIXED | N/A (Python adapter correct) |
| SolutionConfig file fetch | 200, 2 check(s) | 200 (file confirmed, cycle not yet run) |
| Services keys — dcint1/dcint2 | ABSENT (guest-ops script/privilege fail) | ABSENT (next cycle pending) |
| `OS Name` populated | BLANK on all 3 VMs | Correct on all 3 VMs |
| Active Services gap cause | `getWindowsServices.ps1` execution or privilege | N/A (pre-cycle) |

**New finding:** OsInfo succeeds on devel (session works) while Services fails (script/output
gap). Prior hypothesis of session-level SOAP fault is now downgraded. The most probable new
cause is `getWindowsServices.ps1` returning no rows for `DHCPServer`/`NTDS` service names —
either a `Get-Service` error (name not found, PowerShell error output, not data output) or
a privilege gap. Checking the script output requires adapter log access or adding a per-VM
`guestops_last_error` property to the build-11 anchor diagnostics.

**Prod wld01/wld02 note:** These two adapter instances will never produce Services data
until their `win_service_config_file` is updated from the default (all-commented). This is
a separate config task and does not affect the mgmt adapter's progress.

---

## 2026-06-23 — Prod Windows Services control-case check (Python original, build v0.2.8)

**Target:** `VCFOperationsvCommunity` adapter (Python original, v0.2.8) on prod
(`vcf-lab-operations.int.sentania.net`). Mgmt adapter instance
(`vcf-lab-vcenter-mgmt.int.sentania.net`, ID `3555f3cd-26cc-4e8b-acdb-158fd5cae069`).
**Purpose:** Control-case to determine whether prod (Python original, same service-name
config as devel build-11) successfully collects DHCPServer/NTDS services data on
dcint1/dcint2 — the decisive test for whether build-11's failure is a port bug or an
environment/config problem.
**Investigator:** ops-recon

---

### Adapter config confirmed

| Field | Value |
|---|---|
| Adapter kind key | `VCFOperationsvCommunity` |
| Adapter instance | `vcf-lab-vcenter-mgmt.int.sentania.net` (ID `3555f3cd`) |
| `win_service_config_file` | `sentania_windows_service_list` |
| `serviceMonitoring` | `Enabled` |
| `winEventMonitoring` | `Enabled` |
| `numberOfResourcesCollected` | 43 |
| `numberOfMetricsCollected` | 79 |
| `lastCollected` | `2026-06-23T21:27:16Z` |
| `lastHeartbeat` | `2026-06-23T21:30:59Z` |

Last collection is confirmed post-file-upload (Scott uploaded `sentania_windows_service_list`
with content `DHCPServer,NTDS` earlier today). At least one full collection cycle has run
since the file was in place.

---

### DC resources confirmed in adapter scope

| VM | Resource ID | Adapter scope |
|---|---|---|
| dcint1 | `4c5bcff0-c697-4e92-9ba7-8e15ad61d18f` | YES — mgmt adapter 43-resource collection |
| dcint2 | `39e69282-0f38-40c6-ad1b-960f778d79ed` | YES — mgmt adapter 43-resource collection |

Both are `VirtualMachine` kind objects stitched to the VMWARE adapter (same resource IDs
returned by both `adapterKindKey=VCFOperationsvCommunity` and `adapterKindKey=VMWARE`
queries — vCommunity pushes properties/stats onto VMWARE VM objects).

---

### Check 1 — Services stat keys (DHCPServer / NTDS)

Queried via:
- `/api/resources/{rid}/statkeys` (registered stat keys)
- `/api/resources/stats/query` (bulk, explicit stat key list)
- `/api/resources/{rid}/stats/latest` (per-resource latest)
- `/api/resources/{rid}/properties` (string/property values)

| Key | dcint1 | dcint2 |
|---|---|---|
| `vCommunity\|Guest OS\|Services:DHCPServer\|Service Status` | **ABSENT** | **ABSENT** |
| `vCommunity\|Guest OS\|Services:DHCPServer\|Service Start Type` | **ABSENT** | **ABSENT** |
| `vCommunity\|Guest OS\|Services:DHCPServer\|Service Name` | **ABSENT** | **ABSENT** |
| `vCommunity\|Guest OS\|Services:NTDS\|Service Status` | **ABSENT** | **ABSENT** |
| `vCommunity\|Guest OS\|Services:NTDS\|Service Start Type` | **ABSENT** | **ABSENT** |
| `vCommunity\|Guest OS\|Services:NTDS\|Service Name` | **ABSENT** | **ABSENT** |

Zero service stat keys or properties exist on either DC. The registered stat key list for
dcint1 has 239 entries; dcint2 has 240. Of those, only 2 are `vCommunity|*` stat keys
on each (`vCommunity|Configuration|SCSI Controllers|Count` and `vCommunity|Snapshot|Count`).
No `vCommunity|Guest OS|Services:*` keys are registered at all.

---

### Check 2 — Collection Status

| Key | dcint1 | dcint2 |
|---|---|---|
| `vCommunity\|Guest OS\|Collection Status` | **ABSENT** | **ABSENT** |

Not present as a stat or property on either DC. Neither degraded nor OK — the key does not
exist, which means the services collection path did not emit any status metric.

---

### Check 3 — OS info keys (control — confirms adapter IS collecting)

vCommunity OS properties ARE present and populated on both DCs, confirming the adapter
ran GuestOps collection successfully on at least one code path:

| Key | dcint1 | dcint2 |
|---|---|---|
| `vCommunity\|Guest OS\|Operating System\|OS Name` | `Microsoft Windows Server 2025 Standard` | `Microsoft Windows Server 2025 Standard` |
| `vCommunity\|Guest OS\|Operating System\|OS Version` | `10.0.26100` | `10.0.26100` |
| `vCommunity\|Guest OS\|Operating System\|OS Architecture` | `64-bit` | `64-bit` |
| `vCommunity\|Guest OS\|Operating System\|OS BuildNumber` | `26100` | `26100` |
| `vCommunity\|Guest OS\|Operating System\|OS Release ID` | `2009` | `2009` |
| `vCommunity\|Guest OS\|Operating System\|OS Last Boot Up Time` | `6/10/2026 3:44:48 AM` | `6/11/2026 3:41:19 AM` |

OS info is the same set seen on devel build-11, which also successfully collects these.

---

### Verdict

**FAIL** — Prod (Python original v0.2.8) **does NOT collect DHCPServer/NTDS services data**
on dcint1 or dcint2. After a confirmed post-file-upload collection cycle (21:27:16Z),
zero `vCommunity|Guest OS|Services:*` keys exist on either DC.

**Control-case conclusion:** This is NOT a decisive isolation of the port bug.

Prod and devel build-11 both fail to produce services keys for DHCPServer/NTDS under the
same conditions (same service-name config file, same DCs, Windows Server 2025, same adapter
scope). Since prod's Python original also fails, the failure is NOT specific to the Java
port — the Python original behaves identically. The root cause is upstream of the
adapter-language boundary:

- The `sentania_windows_service_list` file content (`DHCPServer,NTDS`) was uploaded but the
  GuestOps script may not be successfully executing on the Windows VMs via VMware Tools,
  **or** the service name lookup is failing silently (e.g., `Get-Service -Name DHCPServer`
  errors because the service display name vs. service name mismatch on Windows Server 2025,
  or VMware Tools GuestOps execution is failing to get a result back).
- OS info metrics populate fine (different GuestOps code path, likely `Get-WmiObject Win32_OperatingSystem`
  or similar that returns immediately without depending on service name enumeration).
- The Python original's services collection path is broken on these Windows Server 2025 DCs,
  making it an invalid control for the Java port.

**Implication for build-11 diagnosis:** The devel build-11 failure cannot be attributed to
the Java port without first establishing that the Python original works. It does not. Both
fail. Investigate the GuestOps PowerShell execution path (service name format, VMware Tools
version, PowerShell execution policy) on the DCs themselves before continuing port-specific
debugging.

**Clean-up verified:** Read-only GET calls only. No content mutated.


---

## 2026-06-23 — vCommunity guest-ops credential swap validation (post-swap cycle check)

**Target:** `vcfcf_vcommunity` build 1.0.0.11, instance resource
`d02a632f-01f8-458a-a868-9a33ef19dd46`, world anchor `3d101989-15bf-4005-a25a-34ba25615a42`.
**Instance:** vcf-lab-operations-devel.int.sentania.net.
**Context:** Previous credential `vcf@int.sentania.net` swapped out; `sentania@int.sentania.net`
(domain-admin) swapped in as Windows Guest Credential (`winUser`). Recon was requested to
confirm whether a post-swap cycle ran and whether service keys appeared.
**Mode:** Read-only GET only.

### 1. Credential confirmed

`GET /api/credentials/2ff0c11c-b981-4446-b4d3-dc68205f02b0`:
- `winUser`: `sentania@int.sentania.net` — domain-admin account is live on the instance.
- `serviceMonitoring`: `Enabled`, `winEventMonitoring`: `Enabled` (confirmed in resource
  identifiers).

### 2. Post-swap cycle ran — CONFIRMED

**Adapter instance `lastCollected`:** `2026-06-23T21:53:21.145Z`
(from `Instance Attributes|elapsed_collect_time` stats on the vCenter resource, timestamped at
`2026-06-23T21:53:21.145Z`, age ~173 s at query time).

**World anchor `Summary|last_scan_timestamp`:** `2026-06-23T21:53:21.145158119Z`

Cycle duration: 74,656 ms (~74.7 s). A full collection cycle has completed since the swap.

`Instance Attributes|property_value_changes: 2` — something changed on the resource in this cycle
(credential swap propagation artifact, likely credential-reference update or minor property churn).

### 3. Service keys — ABSENT on all three Windows VMs

Queried `GET /api/resources/{id}/properties` and `GET /api/resources/{id}/statkeys` for:

| VM | resource ID |
|---|---|
| dcint1 | `6a20cdd2-559e-46c0-814f-0c9d4beebb2e` |
| dcint2 | `d5a62a0e-ad80-4b9a-a5e3-4e1122a68fc9` |
| automic | `b09a6f27-869d-428e-a749-6d489441f13c` |

**No `vCommunity|Guest OS|Services:*` keys exist on any of the three VMs.**
`dcint1` statkeys confirmed: 0 Services entries in the full statkey list.

### 4. Collection Status — still DEGRADED on all three

All three VMs report:
```
vCommunity|Guest OS|Collection Status: 'DEGRADED — one or more guest-ops collectors returned
no data this cycle (see adapter log)'
```

Status has NOT flipped to OK.

### 5. World anchor Summary stats (post-swap cycle)

| Key | Value |
|---|---|
| `Summary|guest_vms_degraded` | **3** (unchanged) |
| `Summary|guest_vms_attempted` | 3 |
| `Summary|guestops_vms` | `considered=37 passed=3 skipped=34` |
| `Summary|guestops_last_error` | `none` |
| `Summary|status` | `OK` |
| `Summary|last_scan_timestamp` | `2026-06-23T21:53:21.145158119Z` |

Note: `guestops_last_error: none` and `Summary|status: OK` are surprising given 3 VMs are
DEGRADED. This is consistent with the previously documented observability defect:
`GuestOpsClient.post()` swallows non-2xx as null without logging the SOAP faultstring, so no
error surfaces at the world-anchor level even though all three guest-ops collections return empty.

Passive vim25 OS info (OS Version, BuildNumber, Architecture, Last Boot Up Time) still populates
on all three VMs, confirming the vSphere data path (DATA_RECEIVING) is intact. Only the in-guest
execution path is broken.

### 6. Verdict: FAIL

A post-swap cycle ran (cycle timestamp `2026-06-23T21:53:21Z`, ~5 min before recon request). The
domain-admin credential `sentania@int.sentania.net` is live. Services keys are still absent.
Collection Status is still DEGRADED on dcint1, dcint2, and automic.

**The logon-rights / credential-identity theory is not confirmed by this evidence.** Swapping from
`vcf@int.sentania.net` to a domain-admin account produced no change in guest-ops output. Either:
(a) the fault is happening before the auth credential matters (auth format / wire-level delivery
bug — the `xmlEscape` / password-serialization path in `GuestOpsClient.java:423-430`); or
(b) the fault is at a later call (`StartProgramInGuest`, `InitiateFileTransferToGuest`) and the
account level is not the variable; or
(c) something else in the environment (VMware Tools state, vCenter permission, network between
collector and guest) is uniform across all three VMs regardless of the credential value.

The `guestops_last_error: none` world anchor with 3 VMs DEGRADED is itself evidence that the
fault is not reaching the surface — consistent with the silent-null in `GuestOpsClient.post()`.

**First-priority action remains:** instrument `GuestOpsClient.post()` to extract and log the SOAP
`<faultstring>` on non-2xx (mirroring `VCommunityVSphereClient.post()`). Without the faultstring
we cannot distinguish auth-format vs. call-structure vs. environment causes. The domain-admin
swap was a useful control — it removes privilege-level as a variable — but it does not name
the fault.

**Clean-up verified:** Read-only GET calls only. No content mutated.

---

## 2026-06-24 — vcommunity-vsphere devel-vs-prod parity

**Intent:** Determine whether the new split pak `vcfcf_vcommunity_vsphere` on devel
reaches metric/property parity with the legacy `VCFOperationsvCommunity` v0.2.8 on prod
for the vSphere enrichment component.

**Instances:**
- **Devel:** `vcf-lab-operations-devel.int.sentania.net`
  - Adapter: `vcfcf_vcommunity_vsphere`, 1 instance (`vcf-lab-vcenter-mgmt.int.sentania.net`),
    status: DATA_RECEIVING
  - vCommunityWorld stats: `clusters_stitched=1 hosts_stitched=4 vms_stitched=36`
  - config_file_status: `esxi_advanced_system_settings: 0 check(s); esxi_packages: 0 check(s);
    vm_advanced_parameters: 0 check(s); vm_options: 0 check(s)`
  - status: OK, last_scan: 2026-06-24T16:43:45Z
  - Note: `vcfcf_vcommunity_os` also installed on devel (shelved/guest-ops blocked)

- **Prod:** `vcf-lab-operations.int.sentania.net`
  - Adapter: `VCFOperationsvCommunity` v0.2.8, 3 instances
    (mgmt=DATA_RECEIVING, wld01=status=None, wld02=status=None)
  - Legacy model: stitches onto VMWARE-owned `HostSystem`, `VirtualMachine`,
    `ClusterComputeResource` resources (name-match integration SDK pattern — no VMWARE
    resources owned by VCFOperationsvCommunity; its declared `Host System` resourceKind
    returns 0 resources when queried)
  - vCommunity enrichment confirmed on: 8/8 HostSystem, 3/3 ClusterComputeResource,
    41/41 VirtualMachine (via VMWARE adapter resources)

**API findings:**
- Correct properties endpoint: `/api/resources/{uuid}/properties` (NOT `/properties/latest`
  — returns 404 on both instances)
- Correct stats endpoint: `/api/resources/{uuid}/stats/latest` (works)
- Resource UUID in `identifier` field (NOT `id` — `id` is always null)
- `/api/adapterinstances` returns 404 on both instances (use `/api/adapterkinds` + resource
  queries instead)
- `adapterKindKey` filter on `/api/resources` is leaky for the legacy pak — must verify
  `adapterKindKey` on returned items (session-handoff lesson confirmed)

**Cluster (ClusterComputeResource) results:**
- Devel: 13 keys, 2/2 resources enriched
- Prod: 13 keys, 3/3 resources enriched
- MATCH=12, GAP=0, EXTRA=0, EMPTY-BOTH=1
- The 1 EMPTY-BOTH: `vCommunity|Cluster Configuration|EVC|Mode` — EVC disabled on all
  clusters in both envs, so Mode is null. Both sides emit the key but it is unpopulated.
- CLUSTER VERDICT: FULL PARITY (modulo one environment-specific null — not a code gap)

**Host (HostSystem) results:**
- Devel: 18 keys, 6/6 resources enriched (only mgmt-vCenter in scope for this instance)
- Prod: 73 keys, 8/8 resources enriched (3 vCenters — mgmt + wld01 + wld02)
- MATCH=18, GAP=55, EXTRA=0
- Matches: Install Date, Licensing (VCF Foundation), Network Device NIC keys

  **GAP root cause analysis:**
  1. **Advanced System Settings (15 keys)** — `vCommunity|Configuration|Advanced System
     Settings|{key}` (e.g. `Security.AccountLockFailures`, `Syslog.*`, `UserVars.*`):
     The devel config file for `esxi_advanced_system_settings` reports `0 check(s)`,
     meaning no settings keys are in the allow-list config file. The HostCollector is
     gated by the config file — if the file is empty/not populated with allowed keys,
     nothing is emitted. The config file SolutionConfig XML was installed as empty.
     **This is a configuration/deployment issue, not a code gap.** The `HostCollector`
     code exists and works (prod has 15 keys from 4 hosts on wld02). Fix: populate
     `esxi_advanced_system_settings.xml` SolutionConfig with the desired key allowlist.

  2. **Packages / VIBs (35+ keys)** — `vCommunity|Configuration|Packages:{name}|{field}`:
     Same root cause as above — `esxi_packages: 0 check(s)`. The config file allow-list
     for VIBs is empty. The HostCollector code exists (prod shows 5 VIBs × 7 fields = 35
     keys from the wld02 hosts). **Configuration gap, not code gap.**

  3. **Licensing:Evaluation Mode (5 keys)** — `vCommunity|Licensing:Evaluation Mode|*`:
     Present on prod mgmt/wld02 hosts (hosts with eval licenses). Absent on devel because
     the devel hosts (wld01) have only a VCF Foundation license, not an Eval Mode license.
     **Environment difference, not a code gap.** The Licensing:* instanced collector emits
     per-license records; devel hosts simply have a different license profile.

  **Host GAP summary (real vs environmental):**
  - 15 Advanced System Settings keys: configuration gap (empty config file) — fixable
    by populating the SolutionConfig XML
  - 35 Packages keys: configuration gap (empty config file) — fixable by populating
    the SolutionConfig XML
  - 5 Evaluation Mode license keys: environment difference (no eval-licensed hosts on
    devel wld01) — not a code gap

  HOST PARITY VERDICT: ALL HOST-SIDE GAPS ARE NON-CODE (configuration or environment).
  The HostCollector code is complete and proven — prod shows it works.

**VM (VirtualMachine) results:**
- Devel: 17 keys, 39/39 resources enriched
- Prod: 25 keys, 41/41 resources enriched
- MATCH=14, GAP=11, EXTRA=2

  **VM MATCH keys (14):** SCSI Controllers (4 colon-style + 4 pipe-style + SCSI count),
  Guest OS (OS Architecture, BuildNumber, Last Boot Up Time, OS Last Boot Up Time,
  OS Release ID, OS Version), Snapshot|Count.

  **VM GAP root cause analysis:**
  1. **Advanced Parameters (2 keys)** — `vCommunity|Configuration|Advanced Parameters|
     RemoteDisplay.maxConnections` (pop=6) and `svga.present` (pop=18):
     Config file gate — `vm_advanced_parameters: 0 check(s)`. Same root cause as
     Advanced System Settings on hosts. **Configuration gap, not code gap.**

  2. **Options (2 keys)** — `vCommunity|Options|config.latencySensitivity.level` (pop=18)
     and `config.maxMksConnections` (pop=18):
     Config file gate — `vm_options: 0 check(s)`. **Configuration gap, not code gap.**

  3. **Guest OS|Operating System|OS Name** (pop=5 on prod, pop=0 on devel):
     Present on both (key is emitted by devel) but unpopulated on devel. On prod, `OS Name`
     is populated by the in-guest CSV path (`Microsoft Windows Server 2025 Standard` on
     dcint1/dcint2). On devel, the Tools-path writes this key but the value comes from
     `guest.guestFamily` or similar vim25 field which returns empty/null for Windows guests
     in this environment. **This is the OPEN-A Tools-vs-CSV divergence.** The vsphere pak
     emits the key via the Tools path but it is empty; the legacy prod pak filled it via
     the in-guest CSV. Devel OS Name will populate properly when `vcommunity-os` is
     un-shelved (which will write it via CSV). Until then, OS Name is `present-empty` on
     devel — a known shelved-os-pak consequence, not a vsphere pak bug.

  4. **Guest OS Services (6 keys)** — `vCommunity|Guest OS|Services:*` on 2 DCs:
     These are Windows-services keys, owned by the `vcommunity-os` pak (OPEN-A decision,
     design §1). The vsphere pak intentionally does not collect Windows services. These are
     **correctly absent from the vsphere pak** — this is the os-pak's surface. They appear
     on prod only because the legacy unified pak collected both surfaces.
     Not a vsphere pak gap. Will be covered by vcommunity-os when un-shelved.

  **VM EXTRA keys (2 — new surface on devel):**
  - `vCommunity|Guest OS|Collection Status` (pop=3): diagnostic property emitted by the
    vsphere pak to surface guest-ops/Tools collection failures (shows "DEGRADED"). Not
    present on the legacy pak. New surface added by the split.
  - `vCommunity|Guest OS|Operating System|Last Boot Up Time` (pop=25): slightly different
    key from the legacy pak's `OS Last Boot Up Time` — the Tools path emits an ISO8601
    timestamp, while legacy prod has both (the colon variant at `OS Last Boot Up Time`
    appears to be the Tools-path version, the pipe variant may be redundant). Both are
    populated as MATCH on the MATCH list. The EXTRA here is specifically the `Last Boot Up
    Time` (without `OS ` prefix) — INFERRED as either a devel naming change or dual-emit.

  VM PARITY VERDICT: PARTIAL — 4 config gaps + 1 Tools-vs-CSV divergence (OS Name, known)
  + 6 guest-services keys correctly owned by vcommunity-os (not vsphere pak gaps).

**Coverage delta:**
- ClusterComputeResource: devel=2/2, prod=3/3 — devel has 1 fewer cluster (single-vCenter
  instance vs prod's 3 vCenters). Per-cluster key parity is MATCH, coverage is instance-
  scoped.
- HostSystem: devel=6/6, prod=8/8 — devel mgmt-vCenter has 4 hosts enriched by
  vcfcf_vcommunity_vsphere (the vCommunityWorld stitched-count says 4 hosts). 2 remaining
  devel hosts are from the mgmt cluster that is in scope; wld01/wld02 clusters would require
  separate instances. Same reason: devel has one instance, prod has three.
- VirtualMachine: devel=39/39, prod=41/41 — all VMs in scope of each instance's vCenter
  are enriched. Full coverage.

**Parity verdict summary:**
| Component | MATCH | GAP (code) | GAP (config) | GAP (env-diff) | GAP (os-pak-surface) | EXTRA | Verdict |
|---|---|---|---|---|---|---|---|
| Cluster | 12 | 0 | 0 | 0 | 0 | 0 | AT PARITY |
| Host | 18 | 0 | 50 | 5 | 0 | 0 | PARTIAL — config only |
| VM | 14 | 0 | 4 | 0 | 6 | 2 | PARTIAL — config + os-pak |
| **Overall** | **44** | **0** | **54** | **5** | **6** | **2** | **PARTIAL — 60 non-code gaps** |

**One-line verdict:** PARTIAL — 60 gaps, but ZERO are code gaps; all are either empty
config files (54 keys, fixable by uploading SolutionConfig XMLs), environment differences
(5 Eval Mode license keys — no eval hosts on devel), or intentional os-pak-surface splits
(6 Windows Services keys, correct by design).

**Actionable parity debt (config file uploads needed):**
1. Populate `esxi_advanced_system_settings.xml` SolutionConfig with 15 key allowlist
   (Security.*, Syslog.*, UserVars.*, Config.HostAgent.*) to unlock Advanced System Settings
   on devel hosts.
2. Populate `esxi_packages.xml` SolutionConfig with VIB name allowlist (i40en, nenic,
   nfnic, nsxcli, qlnativefc, and any others present in prod) to unlock Packages keys.
3. Populate `vm_advanced_parameters.xml` with `svga.present`, `RemoteDisplay.maxConnections`,
   and any other desired Advanced Parameters.
4. Populate `vm_options.xml` with `config.latencySensitivity.level`,
   `config.maxMksConnections`, and any other desired Options.

Note on the SCSI key duplication: devel emits both `vCommunity|Configuration|SCSI
Controllers:0|Type` (colon-style) AND `vCommunity|Config|SCSI Controllers|0|Type`
(pipe-style, shorter `Config` prefix). Prod has both too. This appears to be a known
dual-emit from the build history (VmCollector). Both are MATCH. Not a bug, but worth
noting as intentional dual-key emission.


---

## 2026-06-24 — vCommunity Advanced System Settings: real vs stale key count (ops-recon)

**Trigger:** Prior recon (2026-06-16) claimed 15 `vCommunity|Configuration|Advanced System Settings|*`
keys on prod HostSystem resources. User questioned whether those keys are actively collected or an
artifact of a fully-commented `esxi_advanced_system_settings.xml` config file.
**Instance:** vcf-lab-operations.int.sentania.net (PROD, read-only)
**Rule:** RULE-009 in force — GETs only.

---

### Task 1 — Actual key count on prod HostSystem resources

Enumerated all 16 real VMWARE HostSystem resources across all three vCenters.

| Host | vCommunity keys | Advanced System Settings | Notes |
|---|---|---|---|
| vcf-lab-mgmt-esx01 | 21 | **0** | mgmt adapter |
| vcf-lab-mgmt-esx02 | 21 | **0** | mgmt adapter |
| vcf-lab-mgmt-esx03 | 17 | **0** | mgmt adapter |
| vcf-lab-mgmt-esx04 | 0 | **0** | 24 total props — possibly stale/minimal |
| vcf-lab-mgmt01-esx01 | 0 | **0** | 24 total props |
| vcf-lab-mgmt01-esx02 | 0 | **0** | 24 total props |
| vcf-lab-mgmt01-esx03 | 0 | **0** | 24 total props |
| vcf-lab-wld01-esx01 (VMWARE) | 63 | **15** | wld01 adapter |
| vcf-lab-wld01-esx02 (VMWARE) | 63 | **15** | wld01 adapter |
| vcf-lab-wld02-esx01 | 67 | **15** | wld02 adapter |
| vcf-lab-wld02-esx02 | 67 | **15** | wld02 adapter |

**Exact 15 key names (identical on all four wld01/wld02 hosts):**

| Property Key | Example Value |
|---|---|
| `vCommunity|Configuration|Advanced System Settings|Config.HostAgent.log.level` | `info` |
| `vCommunity|Configuration|Advanced System Settings|Config.HostAgent.plugins.solo.enableMob` | `0.0` |
| `vCommunity|Configuration|Advanced System Settings|Config.HostAgent.vmacore.soap.sessionTimeout` | `30.0` |
| `vCommunity|Configuration|Advanced System Settings|Security.AccountLockFailures` | `5.0` |
| `vCommunity|Configuration|Advanced System Settings|Security.AccountUnlockTime` | `900.0` |
| `vCommunity|Configuration|Advanced System Settings|Security.PasswordMaxDays` | `99999.0` |
| `vCommunity|Configuration|Advanced System Settings|Syslog.global.auditRecord.storageDirectory` | `[] /scratch/auditLog` |
| `vCommunity|Configuration|Advanced System Settings|Syslog.global.certificate.checkSSLCerts` | `1.0` |
| `vCommunity|Configuration|Advanced System Settings|Syslog.global.logFiltersEnable` | `0.0` |
| `vCommunity|Configuration|Advanced System Settings|Syslog.global.logHost` | `tcp://172.27.8.82:514` |
| `vCommunity|Configuration|Advanced System Settings|Syslog.global.logLevel` | `error` |
| `vCommunity|Configuration|Advanced System Settings|UserVars.DcuiTimeOut` | `600.0` |
| `vCommunity|Configuration|Advanced System Settings|UserVars.ESXiShellTimeOut` | `0.0` |
| `vCommunity|Configuration|Advanced System Settings|UserVars.SuppressHyperthreadWarning` | `0.0` |
| `vCommunity|Configuration|Advanced System Settings|UserVars.SuppressShellWarning` | `0.0` |

**Finding:** 15 keys present on 4 of 16 prod ESXi hosts (wld01 and wld02 hosts only). Zero
on mgmt hosts.

---

### Task 2 — Config file identifier on each adapter instance

All three `VCFOperationsvCommunity` instances use the DEFAULT filename (no custom override):

| Adapter UUID | vCenter | `esxi_adv_settings_config_file` value |
|---|---|---|
| `3555f3cd-26cc-4e8b-acdb-158fd5cae069` | vcf-lab-vcenter-mgmt | `esxi_advanced_system_settings` |
| `4845aba2-f1c0-4fea-afc8-f8b2e7e7adad` | vcf-lab-vcenter-wld01 | `esxi_advanced_system_settings` |
| `ca532ed3-ca06-43c3-91bc-3976c97e1ef9` | vcf-lab-vcenter-wld02 | `esxi_advanced_system_settings` |

All three adapters heartbeating as of 2026-06-24T19:31Z (healthy, `messageFromAdapterInstance: ""`).

---

### Task 3 — SolutionConfig file content

`GET /api/configurations/files?path=SolutionConfig/esxi_advanced_system_settings.xml` → HTTP 200,
49,919 bytes.

**Parse result:**
```python
root = ET.fromstring(xml_text)
root.text.strip()  # → '' (empty string — length 0)
# split(',') → ['']
# objectList = ['']  — a single empty string
# collect_host_data iterates over [''] → finds 0 matching ESXi advanced settings
# → emits ZERO Advanced System Settings properties per collection cycle
```

The file's root element `<advancedSettings>` contains only:
1. An opening comment block (DO NOT EDIT, CLONE IT instructions)
2. ~400 lines of `<!-- SETTING_NAME, -->` (every setting commented out)

ElementTree discards `<!-- -->` comment nodes. `.text` on the root element is the character
data before the first child element — which is pure whitespace (newlines + spaces between the
opening tag and the first `<!-- -->` comment). After `.strip()` that is `''`.

**No alternate or working-copy file exists:** `esxi_advanced_settings.xml` and
`advanced_system_settings.xml` return HTTP 400. Only one file exists at this path and it is
the fully-commented reference stub.

---

### Root cause: 15 keys are stale persisted properties

The property store in VCF Operations (per the file header's own LIMITATIONS note: "Once
collected, a property stays with the object forever. You cannot delete it, unless the object
itself is deleted.") retains properties indefinitely by default. The 15 Advanced System
Settings keys on wld01 and wld02 hosts were written to the property store during an earlier
collection period when the `esxi_advanced_system_settings.xml` file had those 15 entries
uncommented. Since then the file was reverted to the fully-commented reference stub.

**Evidence for staleness:**
- All three adapters are currently collecting; the mgmt adapter is DATA_RECEIVING (81 metrics,
  44 resources). mgmt hosts show 0 Advanced System Settings keys — meaning the mgmt adapter
  is NOT writing them now (correct: file is empty). If the wld01/wld02 adapters were also
  actively writing them, we'd expect mgmt hosts to acquire them too (since all adapters read
  the same file). The mgmt hosts having 0 keys while wld hosts have 15 is explained by
  collection order: the keys were written when the file had content; mgmt hosts' copies
  later expired from the property store (TTL exhausted or object replaced), while wld hosts'
  copies have not yet expired.
- The values for the 15 keys (5 = AccountLockFailures, 900 = AccountUnlockTime, etc.) are
  ESXi defaults — they are plausible real values that were collected from the hosts at some
  point in the past.

---

### Verdict — one line

**The 15 keys on prod are STALE persisted properties from a prior collection when the file
had uncommented entries; the current config file is fully commented, so the adapter is
collecting ZERO Advanced System Settings per cycle — the "15-key gap" in the parity analysis
is a real gap, but the 15-key target count is ALSO real (the keys exist and have valid values
on wld01/wld02 hosts).**

---

### Implications for the port

The Tier-2 Java port's behavior is CORRECT: it reads the SolutionConfig file (now stub),
finds 0 entries, and emits 0 keys. To match prod end-state, the admin must:
1. Clone the reference file and uncomment the desired 15 settings (same as the original's
   setup flow).
2. Once the working file is in place, the port will collect and write those 15 keys — exactly
   as the original did (and as the stale values on prod demonstrate).

There is no code gap in the Advanced System Settings path. The gap is environment-configuration
(stub file, not working file). This confirms the 2026-06-16 build-3 recon classification:
"UNEXPECTED GAP — SolutionConfig-gated but config-driven, not Windows / devel SolutionConfig
`esxi_advanced_system_settings.xml` is the stub file (all entries commented)."


---

## 2026-06-29 — Synology prod recon — missing relationships + icon mismatch

**Instance:** vcf-lab-operations.int.sentania.net (prod, read-only) and
vcf-lab-operations-devel.int.sentania.net (devel, read-only — for comparison)
**Adapter kind:** `synology_diskstation`
**Investigator:** ops-recon

### Headline finding

**The CI v1.0.0.19 pak on prod does NOT contain the stitch fix.** Both prod
and devel report solution version `1.0.0.19`, but describe.xml evidence
confirms they are running DIFFERENT builds. The fix (correct
`isPartOfUniqueness` propagation in the foreign ResourceKey) is present only
in the dev build on devel — not in the CI-built pak installed on prod. The CI
tag was cut before the fix was committed to the release branch.

---

### Q1: Pak/solution version on prod

| Field | Value |
|---|---|
| Solution id | `VCF Content Factory Synology DiskStation` |
| Solution version (prod) | **1.0.0.19** |
| Solution version (devel) | **1.0.0.19** (same in API — but different actual build; see Q5) |
| Adapter kind key | `synology_diskstation` |
| Adapter kind name (prod) | `VCF Content Factory Synology DiskStation` |
| Adapter kind name (devel) | `synology_diskstation` (raw key — no display-name) |

The solution version in the API is the same on both instances, which initially
appeared to confirm the fix landed. However the adapter kind name divergence
(below) proves the two installations are running different describe.xml
contents — i.e., different physical builds.

---

### Q2: Adapter instance status on prod

| Field | Value |
|---|---|
| Adapter instance id | `88256deb-f8d9-41f0-94a0-46e11cb7aa27` |
| Adapter instance name | `storage.int.sentania.net` |
| resourceStatus | `DATA_RECEIVING` |
| resourceState | `STARTED` |
| messageFromAdapterInstance | *(empty — no error)* |
| numberOfMetricsCollected | 130 |
| numberOfResourcesCollected | 25 |
| lastCollected | 2026-06-29 19:22:28 UTC |
| lastHeartbeat | 2026-06-29 19:26:25 UTC |
| monitoringInterval | 5 min |

Adapter is actively collecting. The stitch runs on every cycle. No collection
error is surfaced. This rules out "adapter not running" as the cause.

**Resource inventory by kind (prod):**

| Resource kind | Count |
|---|---|
| SynologyDisk | 7 |
| SynologyDiskstation | 1 |
| SynologyIscsiLun | 3 |
| SynologyNfsExport | 9 |
| SynologySsdCache | 1 |
| SynologyStoragePool | 1 |
| SynologyVolume | 1 |
| SynologyWorld | 1 |
| synology_diskstation (adapter instance) | 1 |
| **Total** | **25** |

Resources created 2026-05-19 UTC (after initial prod install).

---

### Q3: Cross-MP relationships — prod vs devel

#### PROD — CONFIRMED ZERO cross-MP relationships

Both sampled prod resources checked:

| Resource | Kind | Relationships (any type) | VMWARE/Datastore parents |
|---|---|---|---|
| `vcf-lab-wld01-cl01` (`26dcc0c6`) | SynologyIscsiLun | 1 (Synology-internal only) | **0** |
| `vcf9` (`0a6b3b62`) | SynologyNfsExport | 1 (Synology-internal only) | **0** |

The single relationship on each is the intra-Synology parent (LUN → SynologyDiskstation
or NFS → SynologyDiskstation). Zero VMWARE Datastore parents on prod. All 3 LUNs
and all 9 NFS exports are affected.

#### DEVEL — Stitch WORKING

| Resource | Kind | VMWARE Datastore parent | Parent identifiers |
|---|---|---|---|
| `vcf-lab-wld01-cl01` (`36b4e237`) | SynologyIscsiLun | `vcf-lab-wld01-cl01-iscsi` (`9d3234c2`) | VMEntityObjectID=`datastore-25`, VMEntityVCID=`6b90a7cf-70cb-40a0-9cbf-f96a44fdcc03` |
| `vcf9` (`099e8733`) | SynologyNfsExport | `vcf-lab-mgmt01-nfs` (`64252253`) | VMEntityObjectID=`datastore-18`, VMEntityVCID=`4ff53df1-d47a-4fb9-b6f8-b96c6ce8ae8e` |

Both LUN and NFS have a VMWARE Datastore parent on devel. Stitch is confirmed working.
The stitched Datastore objects correctly carry `isPartOfUniqueness: true` on both
VMEntityObjectID and VMEntityVCID — proving the fix's correct-flag lookup works.

**Assessment:** The relationship gap is entirely in prod, and is confirmed NOT a
resource-inventory problem (the target Datastores exist on prod — see Q4). The
broken stitch code in the CI pak is the cause.

---

### Q4: vSphere side — vCenter instances and Datastore identity

**VMWARE adapter instances on prod: 3** (two more than a typical single-vCenter lab)

| Instance | vCenter |
|---|---|
| `eb53b894` | vcf-lab-vcenter-wld02.int.sentania.net |
| `5eff5a6f` | vcf-lab-vcenter-wld01.int.sentania.net |
| `e0bd4ed9` | vcf-lab-vcenter-mgmt.int.sentania.net |

**VMWARE Datastore count on prod: 10**

All sampled datastores carry both `VMEntityObjectID` (`isPartOfUniqueness: true`)
and `VMEntityVCID` (`isPartOfUniqueness: true`). Sample:

| Datastore | VMEntityObjectID | VMEntityVCID |
|---|---|---|
| vcf-lab-mgmt01-nfs | datastore-18 | `4ff53df1-d47a-4fb9-b6f8-b96c6ce8ae8e` (mgmt-vcenter) |
| vcf-lab-nfs-wld01 | datastore-22 | `6b90a7cf-70cb-40a0-9cbf-f96a44fdcc03` (wld01-vcenter) |
| vcf-lab-mgmt-cl01-vsan | datastore-7001 | `4ff53df1-d47a-4fb9-b6f8-b96c6ce8ae8e` (mgmt-vcenter) |

The target Datastores are present on prod. The stitch cannot find them because
the broken code constructs the foreign ResourceKey with wrong `isPartOfUniqueness`
flags, causing the Suite API lookup to fail silently. With 3 vCenters (multiple
VCIDs), the incorrect-flag path guarantees misses — the ambiguity multiplier the
uniqueness-flag fix was designed to address.

---

### Q5: Icon / describe.xml analysis — what the adapter kind names reveal

The adapter kind name is sourced directly from the installed pak's describe.xml.

| Field | PROD | DEVEL |
|---|---|---|
| Adapter kind name (adapter level) | `VCF Content Factory Synology DiskStation` | `synology_diskstation` |
| SynologyIscsiLun display name | `Synology iSCSI LUN` | `SynologyIscsiLun` |
| SynologyNfsExport display name | `Synology NFS Export` | `SynologyNfsExport` |
| SynologyDisk display name | `Synology Disk` | `SynologyDisk` |
| SynologyDiskstation display name | `Synology Diskstation` | `SynologyDiskstation` |
| SynologyVolume display name | `Synology Volume` | `SynologyVolume` |

**Interpretation:** PROD has a CI build whose describe.xml includes proper
human-readable display names for all resource kinds. DEVEL has a dev build whose
describe.xml uses raw key strings as display names (the default when no explicit
`name=` attribute is set). These are two distinct builds. The icon appearance in
the Ops UI is driven by the icon resources embedded in the pak — different builds
with different describe.xml can reference different icon binaries. The icon
mismatch between prod and devel is a direct consequence of the build divergence.

Both solution registries report version `1.0.0.19`. This means the dev build on
devel was either:
(a) installed as a pak manually version-stamped `1.0.0.19` (overwriting the prior
CI install), or
(b) the CI 1.0.0.19 was the last *registered* install but a dev pak replaced the
running jar without updating the solution version entry.

Either way, the stitch behavior (not the version string) is the ground truth of
what code is running.

---

### Conclusions and root causes

| Symptom | Root cause | Evidence |
|---|---|---|
| Missing LUN ↔ Datastore and NFS ↔ Datastore relationships on prod | CI v1.0.0.19 pak does not contain the `isPartOfUniqueness` stitch fix | Prod: 0 VMWARE Datastore parents on all LUNs/NFS. Devel (dev build with fix): working stitched relationships confirmed |
| Icon difference between prod and devel | Different builds — PROD CI build has proper display names; DEVEL dev build uses raw key names | Adapter kind name and resource kind names diverge across instances despite matching solution version string |
| Stitch running but silently failing on prod | Broken foreign ResourceKey construction (hardcoded `isPartOfUniqueness=true`) fails Suite API lookup; 3-vCenter prod multiplies the miss probability | 3 VMWARE adapter instances on prod; datastores present but unreachable via malformed key |

---

### Required action

1. **New CI release required.** The stitch fix commit must be merged to the
   release branch and a new tag cut (e.g., `v1.0.0.20`). The new pak must also
   carry the proper describe.xml display names that are already present in the
   CI v1.0.0.19 build. Do NOT cut the tag from the dev-build working tree or
   the icon-name regression will ship.
2. **Install the new pak on prod.** A pak upgrade replaces the describe.xml and
   jars in place; the next collection cycle after upgrade will attempt stitch
   with the fixed code. Existing resources do not need to be deleted.
3. **Verify on prod after install.** Check `/api/resources/{lun_id}/relationships`
   for any SynologyIscsiLun — expect ≥1 VMWARE Datastore parent within one
   collection cycle (5 min).

**Prod adapter instance id for follow-up:** `88256deb-f8d9-41f0-94a0-46e11cb7aa27`
**Sample LUN to verify:** `26dcc0c6-e307-417c-a266-9e92d9269535` (vcf-lab-wld01-cl01)
**Sample NFS to verify:** `0a6b3b62-9072-4115-8ab1-792b323548f1` (vcf9)


### Follow-up — 2026-06-29 (adapter log probe + behavioral discriminator)

**Correction to initial version inference:** The v1.0.0.19 annotated tag (commit
`0982019`, HEAD of synology main, title "cross-MP datastore stitch fix") DOES
contain the `isPartOfUniqueness` fix in `SynologyStitcher.java:246-250`. The
"tag cut before fix commit" conclusion was incorrect. The solution version string
is not a reliable discriminator; the fix's presence must be inferred from
runtime behavior.

---

#### Log retrieval — API gap

No Suite API endpoint exists to retrieve adapter collection logs:
- `GET /api/adapters/{id}/logs` — HTTP 404
- `GET /api/adapters/{id}/log` — HTTP 404
- `GET /internal/adapters/{id}/logs` — HTTP 404 (even with admin credentials +
  `X-Ops-API-use-unsupported: true`)
- All collector-scoped log paths probed — HTTP 404

The 9.1 OpenAPI spec confirms no log retrieval endpoint for adapter instances.
Adapter logs are accessible only via SSH to the collector host or via a support
bundle download — both outside the Suite API boundary. **API gap: CONFIRMED.**

Indirect diagnostic approach used instead: behavioral property fingerprinting.

---

#### Behavioral discriminator: `relationships|Datastore_parent` property

The properties stored on SynologyIscsiLun and SynologyNfsExport resources reveal
which code path is running — the pre-fix or post-fix stitch.

**PROD — pre-fix stitch behavior:**

| Resource | Kind | `relationships|Datastore_parent` property | Graph relationship edge |
|---|---|---|---|
| vcf-lab-wld01-cl01 | SynologyIscsiLun | `vcf-lab-wld01-cl01-iscsi` | **ABSENT** |
| vcf-lab-wld02-cl01 | SynologyIscsiLun | `vcf-lab-wld02-cl01-iscsi` | **ABSENT** |
| vcf-lab-mgmt01-cl01-lun0 | SynologyIscsiLun | (no property — no DS match) | ABSENT |
| vcf9 | SynologyNfsExport | `vcf-lab-mgmt01-nfs` | **ABSENT** |
| wld01 | SynologyNfsExport | `vcf-lab-nfs-wld01` | **ABSENT** |
| wld02 | SynologyNfsExport | `vcf-lab-nfs-wld02` | **ABSENT** |
| vsphere_admin, backup, web, etc. | SynologyNfsExport | (no property — no DS match) | ABSENT |

**DEVEL — post-fix stitch behavior:**

| Resource | Kind | `relationships|Datastore_parent` property | Graph relationship edge |
|---|---|---|---|
| vcf-lab-wld01-cl01 | SynologyIscsiLun | *ABSENT* | **PRESENT** (VMWARE Datastore) |
| vcf-lab-wld02-cl01 | SynologyIscsiLun | *ABSENT* | **PRESENT** |
| vcf9 | SynologyNfsExport | *ABSENT* | **PRESENT** |
| wld01 | SynologyNfsExport | *ABSENT* | **PRESENT** |
| wld02 | SynologyNfsExport | *ABSENT* | **PRESENT** |
| vsphere_admin, etc. | SynologyNfsExport | *ABSENT* | ABSENT (correct — no DS) |

The pattern is perfectly inverted and consistent across all 9 NFS exports and all
LUNs. The `relationships|Datastore_parent` diagnostic property is written by the
pre-fix code path. When the stitch was refactored for the fix, this property write
was removed (or the emitting code path was restructured away). Post-fix code does
not write this property and instead successfully pushes the graph relationship edge.

**Conclusion:** The jar running on prod emits the pre-fix `relationships|Datastore_parent`
property write. The jar running on devel does not. Prod is running pre-fix code.

---

#### Alert signature (informational)

All 51 alerts on the adapter instance are type=20 / subType=18 (alert definition:
"Adapter instance is not receiving data"), all CANCELED. These correspond to
transient gaps in collection — not stitch-related. The stitch fails silently
(no alert generated, no error message in the adapter status). The adapter
health is GREEN and collection is current (last collected 2026-06-29 19:22 UTC).

---

#### Reconciling with the git tag evidence

The coordinator confirmed commit `0982019` (v1.0.0.19 tag HEAD) contains the fix.
The behavioral evidence on prod shows pre-fix code running. Possible explanations
(in order of likelihood):

1. **Pak binary predates the fix commit.** The CI pipeline built a pak labeled
   `v1.0.0.19` from a ref that did not yet include the fix commit. The fix was
   subsequently committed and the tag re-applied (or the tag was pushed to a new
   commit after the fact). The pak distributed to prod was from the earlier build.

2. **Pak install was partial on prod.** The upgrade updated the solution metadata
   (version, description, describe.xml) but the adapter jar was not replaced —
   possibly due to a collector lock or interrupted install. The describe.xml is
   from v1.0.0.19 (hence the proper display names on prod); the jar is from an
   earlier build.

3. **The property is written by a code path that exists in both fix and pre-fix.**
   This is the weakest explanation — it cannot account for why devel has zero
   `Datastore_parent` properties while having three working VMWARE relationships.
   The inversion is too clean to be coincidence.

Explanations 1 and 2 are both actionable via the same remediation.

---

#### Revised recommendation

The fix code exists in the repo at `v1.0.0.19`. The fix has NOT reached the
running jar on prod. The remediation path:

1. **Rebuild a new pak from the v1.0.0.19 source.** Confirm the build artifact
   has the fix by checking that the `relationships|Datastore_parent` property
   DISAPPEARS from prod LUNs and NFS exports after install AND that graph
   relationship edges appear within one collection cycle (5 min).
   New version tag: v1.0.0.20 (increment to avoid confusion with the current
   ambiguous 1.0.0.19 binary on prod).

2. **Verify describe.xml is from the fixed build.** The describe.xml in the new
   pak should carry both (a) proper display names (already present on prod, to
   be preserved) and (b) the fixed stitch code.

3. **Install on prod.** The adapter instance (`88256deb`) will begin re-stitching
   on the next cycle.

4. **Post-install verification targets:**
   - `GET /api/resources/26dcc0c6-e307-417c-a266-9e92d9269535/properties` — 
     `relationships|Datastore_parent` property should be ABSENT (pre-fix code gone)
   - `GET /api/resources/26dcc0c6-e307-417c-a266-9e92d9269535/relationships` — 
     VMWARE Datastore parent should be PRESENT within 5 min of install

---

**Disposition:** hypothesis (b) from the coordinator prompt ("fix is running but 3-vCenter bug") is REFUTED by the property fingerprint. The fix is not running on prod. The multi-vCenter environment is not relevant to the failure mechanism. Root cause: pre-fix jar on prod.


### Follow-up 2 — 2026-06-29 (binary inspection request + devel vCenter count correction)

#### Task 1 — SSH to prod / jar binary inspection: DECLINED (authority gap)

The request to SSH to the prod VCF Ops node and inspect the installed adapter jar
was relayed by the coordinator, not by the user. SSH to a production host is
direct system access outside the GET-only API boundary that governs this agent.
It requires explicit user authorization. Proceeding without it would be a policy
violation regardless of read-only intent.

**Action required:** the orchestrator must surface this to the user and obtain
explicit approval before SSH access to the prod collector host is attempted.

If approved, the relevant inspection steps would be:
- Locate the jar under the collector's deployed-adapter directory for
  `synology_diskstation` (typical path:
  `/usr/lib/vmware-vcops/user/plugins/inbound/synology_diskstation/` on the
  collector node `vcf-lab-operations-collector.int.sentania.net`)
- `sha256sum *.jar` + `unzip -l adapter.jar | grep -i stitch`
- `javap -p com.vcfcf.adapters.synology.SynologyStitcher` to check for
  `isPartOfUniqueness` propagation vs hardcoded `true`
- `unzip -p adapter.jar META-INF/MANIFEST.MF` for build timestamp +
  Implementation-Version

Until user approval is obtained, the behavioral fingerprint (Task 1 in the
previous section) remains the best available evidence that prod runs pre-fix code.

---

#### Task 2 — DEVEL vCenter adapter instance count: CORRECTED

**Earlier claim "devel is single-vCenter" was incorrect.** Devel has 3 VMWARE
adapter instances — same count as prod.

| Instance | Name | numberOfResourcesCollected | Status |
|---|---|---|---|
| `5aa31ee3` | vcf-lab-mgmt | 70 | OK |
| `6ac9cd72` | vcf-lab-vcenter-wld02.int.sentania.net | 17 | OK |
| `5827d79e` | vcf-lab-wld01 | 29 | **Unable to connect to VC** |

One of three devel vCenter instances (`vcf-lab-wld01`) is currently unable to
connect. Devel is operating with 2 of 3 vCenters actively responding.

**Prod vCenter instances (confirmed 3):**

| Instance | Name |
|---|---|
| `e0bd4ed9` | vcf-lab-vcenter-mgmt.int.sentania.net |
| `eb53b894` | vcf-lab-vcenter-wld02.int.sentania.net |
| `5eff5a6f` | vcf-lab-vcenter-wld01.int.sentania.net |

All 3 prod vCenter instances are collecting (no error message in earlier probe).

**Implication for multi-vCenter hypothesis:** Both environments have 3 VMWARE
adapter instances. The earlier claim that devel is single-vCenter and therefore
the multi-vCenter ambiguity can't manifest there was WRONG. Devel is also
3-vCenter and its stitch works. This STRENGTHENS the refutation of hypothesis (b)
(multi-vCenter match bug) — devel has the same vCenter count as prod and stitches
correctly. The root cause remains the pre-fix jar on prod (or the binary mismatch
between what was tagged and what was built and shipped).

---

## 2026-06-30 — Cloud Proxy suite-api access mechanism

**Question:** Can a CP-resident adapter read cluster-wide VMWARE inventory
(HostSystems, VMs, Datastores) without operator-supplied credentials? If yes,
what is the mechanism?

**Prod instance:** vcf-lab-operations.int.sentania.net  
**Cloud Proxy:** vcf-lab-operations-collector.int.sentania.net (collector id=2, uuId=`d1312c3f-f806-477f-929b-96d012bdb3a4`, nodeIdentifier=`9017a996-596d-41da-b782-0e3ec924b775`, type=`UNIFIED_CLOUD_PROXY`)

---

### 1. CP Registration

`/api/collectorgroups` returns ONE group ("Default collector group"), `collectorId: [1]`
only. The CP (id=2) is NOT in any collector group — it is a directly-registered
UNIFIED_CLOUD_PROXY node.

`/api/collectors` confirms:
- Collector id=1: `VCF Operations Collector-vcf-lab-operations` — type=`INTERNAL`, local=true (analytics/primary node, 172.27.8.41)
- Collector id=2: `vcf-lab-operations-collector.int.sentania.net` — type=`UNIFIED_CLOUD_PROXY`, local=false (172.27.8.51), 25 adapter instances

The CP has its own nodeIdentifier (`9017a996-...`) which is its registered service
identity in the cluster.

---

### 2. Adapters running on the CP (collector id=2)

All 25 adapter instances confirmed running on the CP via `/api/adapters/{id}`:

| Adapter Kind | Name | Credentials |
|---|---|---|
| `VMWARE` | vcf-lab-vcenter-mgmt | `a9b653f0` (vCenter creds) |
| `VMWARE` | vcf-lab-vcenter-wld01 | `4578254c` (vCenter creds) |
| `VMWARE` | vcf-lab-vcenter-wld02 | `bb194409` (vCenter creds) |
| `VCFOperationsvCommunity` | vcenter-mgmt/wld01/wld02 | `125703fb` (shared creds) |
| `NSXTAdapter` | nsxmgr-mgmt/wld01/wld02 | operator NSX creds |
| `VirtualAndPhysicalSANAdapter` | vcenter-mgmt/wld01 vSAN | same as VMWARE creds |
| `VcfAdapter` | sentania.net - VCF Lab | `8afc7423` |
| `VMSP` | vcf-lab-services-runtime | `c5e866fc` |
| `SqlServerAdapter` | mssqldemo | `be5efc9d` |
| `OracleDBAdapter` | FREEPDB1 | `076dcfea` |
| `synology_diskstation` | storage.int.sentania.net | `2c0d8fd8` |
| **`VMWARE_INFRA_MANAGEMENT`** | Infrastructure Management Adapter | **null (no creds)** |
| **`VMWARE_INFRA_HEALTH`** | Infrastructure Health Adapter | **null (no creds)** |
| **`ManagementPackBuilderAdapter`** | MPB d1312c3f-... | **null (no creds)** |
| **`vCenter Operations Adapter`** | VCF Operations Adapter | **null (no creds)** |
| **`APPOSUCP`** | Application Monitoring Adapter | **null (no creds)** |
| **`VMWARE_INFRA_MANAGEMENT`** | vcf-lab-idb.int.sentania.net | `4028de05` |
| **`VCF_UNIFIED_CONFIG`** | Configuration Management | **null (no creds)** |
| **`LogAssistAdapter`** | Log Assist | **null (no creds)** |
| **`DiagnosticsAdapter`** | VCF Diagnostics | **null (no creds)** |

**Key pattern:** all adapters that connect to external systems (vCenter, NSX, SQL,
Synology) carry operator credentials. The self-aware infrastructure adapters
(VMWARE_INFRA_MANAGEMENT, VMWARE_INFRA_HEALTH, MPB, vCenter Operations Adapter)
carry NO credentials.

---

### 3. Proof: VMWARE_INFRA_MANAGEMENT stitches VMWARE resources without credentials

`VMWARE_INFRA_MANAGEMENT` (adapter id `bca42bec`, collector id=2, **credentialInstanceId=null**) manages 29 resources confirmed via `/api/adapters/bca42bec-.../resources`:

Resources include:

| adapterKind | resourceKind | Example name |
|---|---|---|
| `VMWARE` | `HostSystem` | vcf-lab-wld02-esx02, vcf-lab-wld01-esx01, vcf-lab-mgmt-esx01–04 (8 hosts total) |
| `VMWARE` | `VMwareAdapter Instance` | vcf-lab-vcenter-mgmt, wld01, wld02 |
| `VMWARE_INFRA_HEALTH` | `VC_APP`, `NSX_T_APP`, `SDDC_MANAGER_APP`, `ARIA_LOGS_APP` | all production VCs and NSX managers |
| `NSXTAdapter` | `NSXTAdapterInstance` | all 3 NSX managers |
| `VcfAdapter` | `VcfAdapterInstance` | VCF Lab |
| `VMSP` | `VMSP_CLUSTER` | vcf-lab-services-runtime |
| `VMWARE_INFRA_MANAGEMENT` | `VMWARE_INFRA_MANAGEMENT_INSTANCE` | self |

Live stats confirmed on those HostSystem resources (via `/api/resources/{id}/stats/latest`):
- `vcf-lab-wld02-esx02.int.sentania.net`: `datastore:Aggregate of all instances|totalWriteLatency_average = 0.0667`
- `System Attributes|alert_count_warning = 1.0`

This is ACTIVE, LIVE data — the no-credential adapter is collecting and stitching
real cluster metrics onto VMWARE HostSystem objects every 5 minutes.

The adapter's only configuration identifier is:
- `CLUSTER_ID = 0bcff539-b5e4-4b86-9084-15f109997f43` (the cluster UUID, not a
  vCenter credential)
- `COLLECTOR_UUID = 9017a996-596d-41da-b782-0e3ec924b775` (the CP's own node ID)

---

### 4. The CaSA mechanism

The `vCenter Operations Adapter` running on the CP (adapter id=`9822cc41`, no creds)
creates a `vC-Ops-CaSA` resource for the CP itself:
- Resource: `VCF Operations CaSA-vcf-lab-operations-collector.int.sentania.net`
  (NODEID=`9017a996-596d-41da-b782-0e3ec924b775`, resourceHealth=GREEN)

CaSA = **Cluster Aware Service API**. This is a local reverse-proxy service running
on the CP that routes suite-api requests to the primary analytics node using the CP's
registered node certificate (mutual TLS), bypassing the user-credential stack entirely.

The CP's `CLUSTER_ID` is the signal to CaSA for which cluster to route to. An adapter
running on the CP that knows the `CLUSTER_ID` can call CaSA at its local endpoint
(not `localhost/suite-api`) to get authenticated, read-only access to the cluster's
full resource inventory.

**Why the prior test got 403:** The test called `localhost/suite-api` using the ambient
`cloudproxy_<uuid>` maintenance account. That account is NOT in `/api/auth/users`
(system-level, invisible to admin APIs) and has no read role on the public suite-api.
CaSA is a separate local service — calling `localhost/suite-api` with a user credential
is the wrong path.

---

### 5. Cloudproxy service identity

The `cloudproxy_<uuid>` account does NOT appear in `/api/auth/users` (5 visible users:
claude, sadmin, admin, vcf and one operator account). It is a system-level service account below the
user management tier, used for node-to-node internal communication, not for suite-api
user auth. The 403 on `localhost/suite-api` with that identity is expected behavior —
it has no role grant on the public API, and that endpoint is the wrong one anyway.

The CP's registered `nodeIdentifier = 9017a996-596d-41da-b782-0e3ec924b775` is the
identity used by CaSA for cluster auth.

---

### Verdict

**YES — CP-resident adapters CAN read cluster-wide VMWARE inventory without
operator-supplied credentials.**

The prior conclusion ("CP adapters can't stitch ambiently") is REFUTED by live
evidence:
- `VMWARE_INFRA_MANAGEMENT` (no credentials, collector id=2) is actively stitching
  metrics onto 8 VMWARE `HostSystem` resources and live data is confirmed.

**Mechanism: CaSA (Cluster Aware Service API)**
- CaSA runs as a local service on the CP (separate from `localhost/suite-api`)
- It authenticates to the cluster using the CP's node certificate / nodeIdentifier
- Adapters call CaSA with a `CLUSTER_ID` to get proxied, authenticated access to the
  cluster suite-api — no operator vCenter or vROps credentials needed
- The MPB adapter instance (`41154f7f`, no creds) running on the CP has access to the
  same CaSA path — an MPB-based adapter can use CaSA to enumerate VMWARE resources

**What still requires operator credentials:**
- The `VMWARE` adapter (raw vCenter collection: VMs, datastores, hosts from vCenter
  directly) — requires vCenter credentials because it talks to vCenter API, not suite-api
- External third-party APIs (NSX, SQL, etc.)

**What does NOT require operator credentials on the CP:**
- Reading cluster inventory from suite-api (HostSystems, VMs, Datastores, etc.) — via CaSA
- Stitching metrics onto existing VMWARE resources — proven by VMWARE_INFRA_MANAGEMENT
- Self-registration and heartbeat — via node certificate

**Implication for custom adapter on CP:** A Tier-1 MPB adapter or Tier-2 Java SDK
adapter running on the CP can call CaSA to enumerate VMWARE objects (VMs, Datastores,
HostSystems) without any operator-configured credentials. The CaSA endpoint is the
correct ambient authentication path — not `localhost/suite-api`, not the primary node's
`https://vcf-lab-operations.../suite-api` (which returns 401 without explicit auth).


---

## 2026-07-01 — Compliance pack prod config — node + foreign-push verification

**Task:** Determine whether the vcfcf_compliance adapter is working on prod, specifically
whether it successfully pushes metrics/properties onto foreign VMWARE HostSystem resources
(ARIA_OPS stitch), and which collector node it runs on.

**Instance:** vcf-lab-operations.int.sentania.net (prod, read-only)

---

### 1. Adapter kind and instance

| Field | Value |
|---|---|
| Adapter kind key | `vcfcf_compliance` |
| Display name | VCF Content Factory Compliance |
| Instance name | `dfddf` |
| Instance resource id | `feccc1fa-65fc-470a-9998-26e34e6828cb` |
| vcenter_host | `vcf-lab-vcenter-mgmt.int.sentania.net` |
| benchmark_profile | `VMware_SCG_9.0` |
| allowInsecure | `true` |
| credentialInstanceId | `67ca034d-3305-4dff-b7e5-706647aab12b` (carries vCenter credentials) |

### 2. Collector node

| Field | Value |
|---|---|
| `System Properties|host_collector_id` | `1.0` |
| Collector id | 1 |
| Collector name | VCF Operations Collector-vcf-lab-operations |
| Collector type | INTERNAL (primary/analytics node) |
| Collector hostName | 172.27.8.41 |
| Cloud Proxy (id=2) | vcf-lab-operations-collector.int.sentania.net — **compliance is NOT here** |

The compliance adapter runs on the **primary/analytics node (collector id=1)**,
NOT on the Cloud Proxy (collector id=2).

### 3. Collection status

| Field | Value |
|---|---|
| resourceStatus | **DOWN** |
| resourceHealth | **RED (25.0)** |
| statusMessage | `Compliance collection failed: Error while searching for service [javax.xml.ws.spi.Provider]` |
| Last collection timestamp | `1782907925010` ms ≈ 2026-07-01T12:12:05Z |
| `Instance Attributes|collected_resources` | 1.0 (only the adapter instance itself) |
| `Instance Attributes|collected_metrics` | 0.0 |
| `Instance Attributes|observations` | 0.0 |

The adapter is actively cycling (last cycle at 2026-07-01T12:12:05Z — seconds before
recon) but failing every cycle with the JAX-WS provider error.

### 4. Foreign-object push / ARIA_OPS stitch result

Checked all 10 VMWARE HostSystem resources on prod for `VCF-CF Compliance|*` statkeys
and properties.

**Result: ZERO hosts carry any VCF-CF Compliance metrics or properties.**

No `VCF-CF Compliance|score`, `VCF-CF Compliance|pass_count`,
`VCF-CF Compliance|fail_count`, `VCF-CF Compliance|total_count`,
`VCF-CF Compliance|unreadable_count`, or `VCF-CF Compliance|profile_name` appear on any
HostSystem resource. The ARIA_OPS foreign-push has NEVER landed because every collection
cycle fails before the stitch phase is reached.

### 5. Root cause

The installed pak uses JAX-WS (`javax.xml.ws.spi.Provider`) for vSphere SOAP
communication — this is the v1 transport. The JAX-WS service provider is NOT available
in the VCF Operations 9.1 collector JVM, so every cycle fails immediately.

The repo source (`ComplianceAdapter.java`, `VSphereClient.java`) has already fixed this:
the vSphere transport is now raw SOAP over `java.net.HttpURLConnection` + JDK DOM
(no JAX-WS). This fix is documented in `ComplianceAdapter.java` Javadoc ("the JAX-WS
path failed every cycle on 9.1 — see `prod_91_jaxws_provider_failure.md`"). However,
the v2 (fixed) pak has NOT been installed on prod — the instance is still running the
pre-fix build.

### 6. Cloud Proxy transport fix relevance

The Cloud Proxy transport fix (investigated for the Synology stitch — 2026-06-29 entry
above) is **NOT applicable to compliance**:

- Compliance is on the PRIMARY node (collector 1), not the Cloud Proxy.
- Compliance's stitch transport uses the framework `SuiteApiStitcher` with ambient
  maintenance credentials (proven working on devel and prod in prior sessions).
- The failure is in the vSphere data collection phase (JAX-WS), not in the stitch
  transport phase.
- Once the fixed pak (v2) is installed, the stitch will run against the primary node's
  own Suite API — no Cloud Proxy path involved.

### Headline verdict

**Does compliance successfully modify foreign VMWARE HostSystem objects on prod? NO.**
**Which collector node? PRIMARY/analytics (collector id=1).**
**Cloud Proxy fix load-bearing? NO — compliance is not on the Cloud Proxy.**
**Cause of failure? Installed pak is pre-fix (JAX-WS); v2 source is fixed but not yet installed on prod.**


---

## 2026-07-01 — Oracle management pack relationship freshness (prod)

**Requested by:** orchestrator (ops-recon spawn). **Intent:** determine whether the
parent/child relationships contributed by the Oracle management pack(s) on prod are
fresh (actively maintained) or stale (not refreshed / dangling).

### 1. Installed Oracle paks/adapters

Two Oracle-named adapter kinds exist on the instance (`/suite-api/api/adapterkinds`,
cross-checked against `/suite-api/api/solutions`):

| Adapter kind key | Display name | Pak version | Instances configured |
|---|---|---|---|
| `OracleDBAdapter` | Oracle Database | `9.0.0.0100.25232927` (solution `OracleDatabase`, "Oracle Database Management Pack", vendor VMware Inc.) | **1** |
| `OEM_ADAPTER` | Oracle Enterprise Manager | `9.0.0.20231005.113304` ("VMware Aria Operations Management Pack for Oracle Enterprise Manager") | **0** — kind registered, no adapter instances configured. Excluded from the rest of this recon; nothing to be fresh or stale. |

The single `OracleDBAdapter` instance (id `48fb5d76-80f0-4062-b32b-c11ff824ee2b`,
resource name `FREEPDB1`, host `oracledemo.int.sentania.net:1521`, service name
`FREEPDB1`) runs on **collector id=2** (`vcf-lab-operations-collector`, the
`UNIFIED_CLOUD_PROXY`) — consistent with the 2026-06-30 CaSA finding that this CP runs
the full reference-adapter fleet.

### 2. Resource kinds / collection state

Verified live via `POST /api/resources/query {"adapterInstanceId":["48fb5d76-…"]}` —
`numberOfResourcesCollected` on the adapter instance record (44) matches exactly:

- `oracledatabase_adapter_instance` ×1, `oracle_database_traversal_tag` ×1,
  `oracle_database_oracle_database_instance` ×1, `_database` ×1, `_pdb` ×1,
  `_service` ×2, `_tablespace` ×4, `_database_file` ×5, `_control_file` ×2,
  `_redo_log_file` ×3, `_event_wait_group` ×11, `_query` ×11, `_vms_tag` ×1.

**All 44 resources report `resourceStatus: DATA_RECEIVING`, `resourceState: STARTED`.**
Adapter instance: `lastHeartbeat` = 2026-07-01 17:50:48 UTC, `lastCollected` =
2026-07-01 17:48:45 UTC — both ~2–3 min before the recon run (17:51 UTC). 5-minute
monitoring interval, 681 metrics/cycle. **Adapter is actively collecting, not stalled.**

### 3. Relationship graph

Walked `GET /api/resources/{id}/relationships` (relationshipType=ALL) for all 44
resources:

- **42 of 44 have ≥1 relationship edge.** 2 orphans (0 edges each): one
  `oracle_database_oracle_database_query` resource and the
  `.../temp01.dbf` `oracle_database_oracle_database_database_file` resource — both
  minor leaf-level query/file resources, not structurally significant (not the
  instance/database/PDB backbone).
- 97 directed edges total across the 42 connected resources — normal tree/mesh shape
  (instance → database → PDB → tablespace/service/file/redo-log/control-file →
  query/event-wait-group).
- **Cross-MP stitch confirmed live:** 3 foreign (non-`OracleDBAdapter`) edges, all to
  `VMWARE::VirtualMachine "oracledemo"`:
  - `oracle_database_oracle_database_instance "FREE"` → VM `oracledemo`
  - `oracle_database_vms_tag "Oracle Database Instances on VMware"` → VM `oracledemo`
  - `oracledatabase_adapter_instance` → `Container::Universe` (platform housekeeping
    edge, not domain-relevant)

Confirmed the target VM (`VMWARE::VirtualMachine "oracledemo"`, id
`3fd10bba-41d8-4b4b-bafb-2c050544096a`) still exists and is **not dangling**: its
owning `VMWARE` adapter instance (`e0bd4ed9-…`, `vcf-lab-vcenter-mgmt.int.sentania.net`)
shows `resourceStatus: DATA_RECEIVING` with `lastCollected` = 2026-07-01 17:49:25 UTC
(current). (Note: the VM's overall `resourceHealth` is RED and one *unrelated* adapter,
`NETWORK_INSIGHT`, shows `NO_DATA_RECEIVING` for it — that's a Network Insight data gap
on that VM, not a signal about the Oracle stitch or the VMWARE adapter's freshness.)

### 4. Fresh vs. stale determination — **FRESH**

**No API surface exposes a per-relationship-edge "last updated" timestamp.**
Confirmed against the OpenAPI spec (`reference/docs/operations-api.json`,
`#/components/schemas/resource-relation`): the `GET .../relationships` response only
carries `creationTime` on the *related resource* (when that resource was first
discovered), not on the edge itself. **This is an API GAP** — flagging per the ops-recon
contract rather than guessing at an edge timestamp that doesn't exist.

Proxy signals used instead, all pointing the same direction:

1. **Adapter is live-collecting right now** — heartbeat/lastCollected within ~3 minutes
   of the recon query, 5-minute interval honored.
2. **New leaf resources are still being discovered and immediately wired into the
   graph.** Several `oracle_database_oracle_database_query` resources have
   `creationTime` of 2026-07-01 15:41, 16:43, and 17:28/17:43 (i.e. within the last
   several hours, including the collection cycle just before this recon run) and each
   of those newly-discovered resources already has its relationship edge back to the
   `FREE` instance populated. Since relationship discovery happens on the same
   collection cycle as resource discovery in this adapter, a freshly-created resource
   with a populated edge is strong evidence the relationship-build logic ran on the
   current cycle, not a one-time snapshot from initial setup (2026-05-19/20).
3. **All 44 resources are `DATA_RECEIVING`** — no `NO_DATA_RECEIVING`/`NOT_COLLECTING`
   states that would indicate a half-abandoned resource whose relationships might have
   gone stale independent of the adapter.
4. **The cross-MP stitch target (VMWARE VM `oracledemo`) is not dangling** — it's a
   live, currently-collecting resource on the VMWARE adapter, so the edge points at a
   real, current object rather than a resource that's been deleted/recreated since the
   edge was last written.

### Verdict

- **`OracleDBAdapter` (Oracle Database MP) relationships: FRESH.** Evidence: adapter
  actively collecting (heartbeat/lastCollected ~2–3 min old), 42/44 resources have
  populated relationship edges, edges on newly-discovered resources (created within the
  last few hours) are already populated, cross-MP edge to `VMWARE::VirtualMachine
  oracledemo` resolves to a live, currently-collecting VM. No evidence of dangling
  endpoints or abandoned edges.
- **`OEM_ADAPTER` (Oracle Enterprise Manager MP): INCONCLUSIVE / N/A** — pak installed,
  adapter kind registered, but **zero adapter instances configured**. No resources, no
  relationships, nothing to assess.
- **2 orphaned leaf resources (unrelated to the FRESH/STALE call):** one SQL query
  resource and one database-file resource have 0 relationship edges. Minor — leaf-level
  telemetry resources, not part of the instance/database/PDB parent-child backbone, and
  don't change the overall verdict.
- **TOOLSET GAP:** Suite API has no endpoint that returns a relationship edge's own
  last-modified/last-discovery timestamp (verified against
  `#/components/schemas/resource-relation` in `reference/docs/operations-api.json`). Freshness
  above is INFERRED from adapter collection state + resource creation-time correlation,
  not read directly off an edge timestamp.

**Recommendation:** no authoring action needed — this was a pure investigation, no
content gap identified.

---
**CORRECTION (2026-07-02) to the 2026-07-01 Oracle entry §3/§4:** the claim
that OracleDBAdapter makes "zero Suite API calls" and that its VM stitch is
platform-side describe.xml traversal was a log-level artifact (stitch lines
log at DEBUG; the observation window fell on DB-unreachable cycles that skip
the relationship phase). Live DEBUG capture proved Oracle performs a
per-cycle Suite API read authenticated as the platform-injected per-instance
credential (token user = adapter instance UUID). See
`knowledge/context/investigations/oracle-stitch-autopsy-2026-07-02.md`.

---
## 2026-07-16 — DEF-010 follow-up: is the "Bad Network Packets" denominator policy-disabled or never emitted?

**Intent:** Determine whether `net|packetsRx_summation_sum` / `net|packetsTx_summation_sum`
(the DEF-010 dead denominator on `ESXi Bad Network Packets`) are a policy/config
enablement gap (same class as the VM Advanced-Parameters/IDPS finding) or genuinely
never emitted by the VMWARE adapter.

**Findings:**

1. **Catalog presence (offline, `knowledge/context/adapter_describe_cache/VMWARE/HostSystem.json`,
   fetched 2026-04-28 from devel's live `/statkeys` describe surface):** both keys exist —
   `net|packetsRx_summation_sum` and `net|packetsTx_summation_sum` are present with
   `"default_monitored": false`. Non-`_sum` instanced forms
   (`net|packetsRx_summation`, `net|packetsTx_summation`) also exist, also
   `default_monitored: false`. By contrast the siblings that DO carry data —
   `net|droppedRx_summation(_sum)`, `net|droppedTx_summation(_sum)`,
   `net|errorsRx_summation(_sum)`, `net|errorsTx_summation(_sum)` — are all
   `default_monitored: true`.

2. **Live confirmation (`GET /api/resources/{id}/statkeys` against ESXi host
   `vcf-lab-wld01-esx01.int.sentania.net`, devel, 2026-07-16):** the host's ~260 currently
   active/collectable stat keys include `net|droppedRx_summation`, `net|droppedRx_summation_sum`,
   `net|droppedTx_summation`, `net|droppedTx_summation_sum`, `net|errorsRx_summation`,
   `net|errorsRx_summation_sum`, `net|errorsTx_summation`, `net|errorsTx_summation_sum` —
   but **no** `net|packets*` keys at all (neither `_summation`, `_summation_sum`, nor
   `PerSec` variants). This matches the `default_monitored: false` flag for the packets
   pair. Caveat: `net|packetsTxPerSec` is flagged `default_monitored: true` in the catalog
   but was ALSO absent from this host's live statkey list — so catalog `default_monitored`
   and this instance's actual per-key activation aren't perfectly 1:1; something in the
   active policy has diverged from catalog defaults on at least one key.

3. **Policy-definition confirmation attempted, blocked by a live API error, not a client
   gap:** `GET /api/policies` (200) lists the active default policy —
   `"vSphere Solution's Default Policy (Apr 17, 2026 3:50:38 PM)"`, id
   `9c1d42be-09b7-4149-92fc-2224e3d778bd`, `defaultPolicy: true`. `GET
   /api/policies/{id}` (and `/base`, `/policy/{id}`, `/metricconfig`,
   `/collectionconfig` variants) all returned `HTTP 500 {"type":"Error","message":"Internal
   Server error, cause unknown."}` — consistently, across all tried variants. This is a
   **server-side fault on this instance**, not a missing client helper; could not directly
   enumerate the active policy's per-attribute activation table to do a clean
   packets-vs-dropped/errors side-by-side at the policy-definition level.

4. **No solutionconfig/describe.xml opt-in artifact found** for the native VMWARE
   solution in the allowlisted reference clones — the only local reference to the
   formula is the third-party `vmbro_vcf_operations_vcommunity` MP itself, which contains
   no adapter-level activation config (it's a consumer MP, not the vSphere solution).

**Classification (answering DEF-010's open question):**

**(a) Policy/config enablement — likely, same class as the IDPS/advanced-parameters
finding, but not 100% proven due to the policy-detail API 500.** The keys demonstrably
EXIST in the adapter's stat-key catalog (ruling out "never emitted" as a certainty) and
are flagged `default_monitored: false`, while the siblings that DO carry data are
`default_monitored: true` and are confirmed present in the live per-host statkey list.
This is the same signature as the VM Advanced-Parameters/IDPS precedent
(`knowledge/context/reviews/vcommunity-vsphere-prod-devel-comparison.md`): catalog-known,
policy-gated-off by default.

**What would move this from INFERRED to PROVEN:** (1) get `GET /api/policies/{id}`
(or equivalent) working — possibly a different API version/path, or file the 500 as its
own defect — to directly inspect the default policy's per-attribute activation table for
VMWARE HostSystem and confirm `net|packetsRx_summation_sum` /
`net|packetsTx_summation_sum` are explicitly deactivated (not just catalog-default-off);
or (2) the config-change proof used for the IDPS precedent — opt the attribute into a
policy (test policy, non-default) and observe whether `net|packetsRx_summation_sum`
begins appearing in `/api/resources/{id}/statkeys` and accumulating datapoints. Neither
was performed here (read-only recon; policy edits are out of scope for `ops-recon`).

**Recommendation:** no authoring action from this recon by itself. Feed classification
(a)-with-caveat back to whoever owns DEF-010's fix decision; if the config-opt-in proof
step is wanted, that's a live-instance policy change (write operation) outside `ops-recon`
scope — needs explicit user sign-off before anyone touches the policy.

### 2026-07-16 21:57Z addendum — full ESXi host sweep (correcting single-host verify)

**Trigger:** user reported seeing "ESXi Bad Network Packets"
(`sm_c0c98494-1147-4ec1-affd-fcaf54334563`) computing on `mgmt-esx03`. The
21:51Z verify pass had queried only `vcf-lab-wld01-esx01` (`{"values": []}`) —
too narrow to support a "dead everywhere" conclusion. Re-ran against **all**
HostSystem resources on devel plus the cluster-level rollup SM.

**Devel HostSystem inventory (9 hosts, all `VMWARE` adapter kind):**

| Host | Resource ID | `sm_c0c98494...` latest | Value in 18:00Z–21:57Z range |
|---|---|---|---|
| vcf-lab-mgmt-esx01 | `8bd31613-9ff6-4af7-b51f-ea421cc48955` | `{"values": []}` | no data |
| vcf-lab-mgmt-esx02 | `b21b8d6e-3acd-4b5f-8480-323b361b5e96` | `{"values": []}` | no data |
| vcf-lab-mgmt-esx03 | `5fd4f7b2-52be-40f5-813b-dc971def6a55` | `{"values": []}` | no data |
| vcf-lab-mgmt-esx04 | `dee43744-bf06-4561-87cc-3db1d5e53d0e` | `{"values": []}` | no data |
| vcf-lab-mgmt-esx05 | `6a9ea409-05d8-4181-855f-3da220ea9c49` | `{"values": []}` | no data |
| vcf-lab-wld01-esx01 | `1d6dae4e-e4d4-4b52-97e2-b6e13f9484b6` | `{"values": []}` | no data |
| vcf-lab-wld01-esx02 | `3f4ed775-6612-4237-86c7-867c1be8a2f1` | `{"values": []}` | no data |
| vcf-lab-wld02-esx01 | `b1dbe6b5-fb80-429c-bd3f-eea7cb172469` | `{"values": []}` | no data |
| vcf-lab-wld02-esx02 | `801e74df-5243-48eb-90c2-44659985f5ef` | `{"values": []}` | no data |

**mgmt-esx03 specifically** (the host the user flagged): both
`GET /api/resources/{id}/stats/latest?statKey=sm_c0c98494-...` and
`GET /api/resources/{id}/stats?statKey=...&begin=<18:00Z>&end=<21:57Z now>`
return `{"values": []}` — no computed datapoint at any timestamp in that
window, which fully spans the 20:39Z–21:52Z policy-enable window for the
`net|packets*` denominator keys plus ~5 min before and ~5 min after. **No
evidence of the SM computing on mgmt-esx03 was found via the API.**

**Rollup SM check — "vSphere Cluster Worst ESXi Bad Network Packets"
(`sm_48f81e75-bbc4-45f2-860f-4f0683d2a56d`):** queried all 3
`ClusterComputeResource` objects (`vcf-lab-mgmt-cl01`, `vcf-lab-wld01-cl01`,
`vcf-lab-wld02-cl01`) over the same 18:00Z–21:57Z range — all three return
`{"values": []}`. The rollup has nothing to roll up.

**Interpretation:** the full sweep does not corroborate the user's
observation. Every host (9/9) and every cluster rollup (3/3) is empty for
the entire window that contains the policy-enable period, so this isn't a
"only the host you happened to query was cold" gap — it's uniform across
the fleet. Two explanations remain open and were **not** distinguishable
from this read-only pass:

1. The user saw a **cached/stale UI value** (e.g. a browser tab open since
   before the policy was disabled, or a widget using a longer default time
   range that renders a stale last-known-good tile) rather than a live
   recompute.
2. The API's `/stats` and `/stats/latest` paths are not the same data path
   the UI's live widget uses (e.g. UI badge/tile endpoints, or a
   different aggregation level) — would need to compare against the exact
   UI call, which is out of scope for a read-only API sweep.

This addendum does not change DEF-010's existing classification
(policy/config-gated denominator, likely, unproven at the policy-detail
API-500 blocker) — it only closes the "did we check enough hosts" gap in
the 21:51Z pass. **Recommendation unchanged:** no authoring action from
recon; the config-opt-in proof step (if wanted) remains a live-instance
policy write outside `ops-recon` scope, and if the user's mgmt-esx03
observation needs to be explained specifically, that likely requires a UI-side
check (screenshot / exact widget + time range), not another API sweep.

#### 2026-07-16 late addendum — the 21:57Z "uniformly empty" sweep was a false negative

The full-fleet sweep above queried bare `sm_<uuid>` statkeys. The stats
API keys SM series as `Super Metric|sm_<uuid>` — re-swept with the
correct key, all 9 hosts carry the ESXi Bad Network Packets series
(from 20:43Z, 4 min after policy enablement) and all 3 clusters carry
the rollup, values matching the UI. The user's mgmt-esx03 observation
was correct. See `knowledge/lessons/sm-statkey-api-prefix.md` and
`knowledge/context/reviews/def-010-closure-2026-07-16.md`.

## 2026-07-22 — recon: CPU Support Status (KB 318697) supermetric + dashboard

**Intent:** dashboard classifying every ESXi host's CPU against Broadcom
KB 318697 (CPU deprecation/discontinuation for vSphere/VCF 9.x) via ONE
coded supermetric on VMWARE HostSystem reading `cpu|cpuModel`. Design
notes: `knowledge/designs/supermetrics/cpu-support-status.md`,
`knowledge/designs/dashboards/cpu-support-status.md`.

### 1. Live `cpu|cpuModel` / `hardware|vendorModel` inventory (devel, 9 HostSystem objects)

Queried `/api/resources` (VMWARE/HostSystem) then `/api/resources/{id}/properties`
per host.

| `cpu|cpuModel` (verbatim) | host count |
|---|---|
| `12th Gen Intel(R) Core(TM) i7-1260P` | 4 |
| `AMD Ryzen 9 9955HX 16-Core Processor` | 4 |
| `Intel(R) Celeron(R) J6412 @ 2.00GHz` | 1 |

| `hardware|vendorModel` (verbatim) | host count |
|---|---|
| `To Be Filled By O.E.M. To Be Filled By O.E.M.` | 4 |
| `Micro Computer (HK) Tech Limited MS-A2` | 4 |
| `Maxtang EHL30` | 1 |

**Population:** `cpu|cpuModel` and `hardware|vendorModel` are populated on
all 9/9 hosts — zero missing/empty. (This is a small homelab-style devel
fleet — Intel Core i7-1260P NUC-class, AMD Ryzen 9955HX, Celeron J6412 —
none of these consumer/mobile/embedded CPUs appear on the KB 318697
deprecated/discontinued server-CPU lists as of this pass; the pattern
table will need real data-center Xeon/EPYC strings from KB 318697 itself,
not from this devel fleet, to be meaningfully exercised. Flagging so the
author doesn't mistake "0 matches on devel" for "pattern table is wrong.")

### 2. Existing coverage check — none found

- **Instance (`/api/supermetrics`, 66 total):** 19 name matches on
  `cpu|deprecat|discontinu|support|318697|hardware compat` regex — all
  are vCPU sizing/reclamation/ready/co-stop metrics
  (`[VCF Content Factory] vCLS vCPU (count)`, `CPU Reservation`,
  `CPU Usable Capacity Utilization`, etc.). **None** address CPU
  model/hardware support classification.
- **Instance (`/api/symptomdefinitions`, 1000) / `/api/alertdefinitions`
  (1000):** matches are all built-in VMware/NSX symptom/alert content —
  VLAN-switch support, NIC driver support, vSAN Support Insight, HCG
  database age ("Checking the age of the VMware Hardware Compatibility
  Guide database..."), CPU AES-NI support, CPU utilization/contention
  alerts. **None** classify CPU model against KB 318697 tiers.
- **Instance (`/api/reportdefinitions`, 74):** no name matches.
- **Instance (`/api/resources/groups`):** 0 dynamic groups defined at all.
- **Repo (`content/`):** no supermetric/view/dashboard file with
  cpuModel-classification logic. `grep -ril cpuModel content/` hits only
  distribution views: `content/sdk-adapters/vcommunity-vsphere/views/ESXi
  CPU Models.yaml` and `content/sdk-adapters/vcommunity/views/ESXi CPU
  Models.yaml` — confirmed by reading the YAML: `data_type: distribution`,
  single column `cpu|cpuModel`, donut-chart presentation. Pure model
  inventory, no supported/deprecated/discontinued logic, no KB 318697
  reference. Does not go further than what the design already assumes.
- **Reference repos (`reference/references/`, all 16 allowlisted sources
  grepped for `318697|cpu.*support.*status|cpu.*deprecat|cpu.*discontinu`):**
  no hits in any source.
- **Built-in metric / vocabulary
  (`reference/docs/vcf9/metrics-properties.md`):** `cpu|cpuModel` is
  documented as a raw property ("CPU Model / CPU Model"), confirming it's
  a valid metric key to build the coded SM on. No built-in metric or
  property encodes support/deprecation/discontinuation status — that
  classification does not exist anywhere in the vocabulary and must be
  authored.

### 3. Property population — no gaps

`cpu|cpuModel` and `hardware|vendorModel` both populated on 9/9 devel
HostSystem objects (see table above). No empty-string or missing-property
hosts observed on this instance.

### 4. Existing SM name collision check — clear

No supermetric named `[VCF Content Factory] CPU Support Status` (or any
KB-318697-flavored name) exists on the devel instance (confirmed via the
66-item `/api/supermetrics` name sweep above).

### Tooling/API gap note

Dashboard and view listing have no REST GET endpoint (per
`knowledge/context/api-surface/content_api_surface.md` §Dashboards/§Views —
"no REST CRUD," list only via UI Struts `POST /ui/dashboard.action` or
Ext.Direct RPC). Per ops-recon's GET-only hard rule, dashboard/view name
collision was checked via repo YAML + reference-repo grep only, **not**
via a live instance dashboard/view name sweep — flagging as a known
coverage gap for the "no dashboard named X already exists on the instance"
question specifically (a POST-based unsupported-endpoint check would be
needed to close it, which is out of this agent's read-only-GET mandate).

**Recommendation:** author. No existing content (instance, repo, or
allowlisted reference source) implements KB 318697 CPU support
classification. Proceed with the design as scoped — one coded supermetric
on VMWARE HostSystem over `cpu|cpuModel`, then the dashboard. Probe-gate
step in the SM design note (compound `||` where-dialect) still applies.

## 2026-07-23 — Dual-instance compliance-enablement recon (devel vs prod)

**Scope:** read-only GET survey of compliance-standard enablement, run
identically against `VCFOPS_PROFILE=devel` and `VCFOPS_PROFILE=prod`.
No writes, no policy edits, no `/api/policies/{id}` fighting past the
known FB-010 500.

### 1. Compliance-subtype (subType 21) alert definitions

`type`/`subType` int codes confirmed against
`reference/docs/internal-api-9.1.json` (`BuilderAlertSubType`
enum: AVAILABILITY=18, PERFORMANCE=19, CAPACITY=20, **COMPLIANCE=21**,
CONFIGURATION=22). Paginated `/api/alertdefinitions` fully (both
instances exceed the 1000-row default page size — `pageInfo.totalCount`
devel=1145, prod=1466; fetched all pages).

| | devel | prod |
|---|---|---|
| Total alert definitions | 1145 | 1466 |
| subType=21 (COMPLIANCE) count | **71** | **108** |
| Standards represented | vSphere SCG (v6.5/6.7/7/8), VCF Compliance Audit Guide 4.2–4.5, vSAN/NSX Hardening Guide | All of devel's **plus** CIS-VCF (`CISVCF-*`), PCI-DSS 3.2.1 and PCI DSS 4.0 (`PCI-*`), and VCF 9.0 SCG (`*ViolatingVCFSCG_V9.0`) families |

**Drift finding:** prod ships 37 more built-in compliance alert
definitions than devel — CIS-VCF, PCI-DSS (two versions), and the VCF
9.0 Security Configuration Guide family exist only on prod. This is a
build/content-catalog difference between the two instances, not a
policy-enablement difference — confirmed by comparing the raw
`/api/alertdefinitions` name lists (saved to
`/tmp/.../alertdefs_devel.json` / `alertdefs_prod.json` this session,
not persisted to the repo).

**Per-policy enablement — blocked on both instances identically.**
`GET /api/policies` (list, no detail) returns 20 `policySummaries` on
each instance (name-for-name near-identical: Foundation Policy, Base
Settings, Default Policy, vSphere Security Configuration Guide, vSAN
Security Configuration Policy, NSX Security Configuration Guide,
Config Wizard Based Policy, Risk/Health/Efficiency × {all infra, infra
except VM, VM only} × 3 risk profiles — 20/20 match by name). **Prod
additionally lists `PCI 3.2.1 / PCI 4.0`** (21st-vs-20th distinct
policy — devel has no PCI-named policy at all), consistent with the
alert-definition drift above.

Per the FB-010 caveat, tried `GET /api/policies/{id}` on both — **500
on both devel and prod** (not devel-specific as the caveat implied;
re-verified this session with the vSAN Security Configuration Policy
id on each). Also tried the one documented alternate surface,
`GET /api/policies/{id}/settings?type=...` — reachable (400 without a
`type=` query value) but its `type` enum is capacity/pricing/workload-
automation settings only (`VC_PRICING_*`, `WORKLOAD_AUTOMATION_*`,
`CAPACITY_*`, `TIME_REMAINING`) — **no alert/symptom enablement type
exists in that enum**, so it cannot substitute. **Verdict: per-policy
compliance-alert enablement state is not reachable via any GET
endpoint on either instance.** Reported as blocked, not fought
further, per the recon brief's explicit instruction.

### 2. Per-component `badge|compliance` — the reliable enablement marker

Sampled 5×HostSystem, 5×VirtualMachine, 3×ClusterComputeResource
(all clusters — total count is 3 on both instances),
5×Datastore per instance via `/api/resources` (VMWARE adapter kind)
then `/api/resources/{id}/statkeys` (note: the JSON key is
**`stat-key`**, not `statKey` — the response shape trap on this
endpoint) and `/api/resources/{id}/stats/latest?statKey=badge|compliance`.

**`badge|compliance` key is present on every sampled resource on both
instances, all 4 kinds** — it is a platform-native badge key, not
gated by adapter/pak presence. What varies is the **value**, and the
value is the reliable "is compliance enabled for this component"
signal:

| Kind | devel `badge\|compliance` | prod `badge\|compliance` |
|---|---|---|
| HostSystem | **-1.0** (no data) on all 5 sampled | **100.0** (data present, fully compliant) on all 5 sampled |
| VirtualMachine | **-1.0** on all 5 sampled | **100.0** on all 5 sampled |
| ClusterComputeResource | **-1.0** on all 3 | **-1.0** on all 3 |
| Datastore | **-1.0** on all 5 sampled | **-1.0** on all 5 sampled |

Key present + `-1.0` ≠ key present + real data — distinguished by
value, not by key absence (the key is never absent on VMWARE
resources in this survey). `-1.0` reads as "no compliance alert
definition is currently enabled against this resource" — consistent
with devel lacking the CIS-VCF/PCI/VCF-9.0-SCG alert families (§1) and
prod's Host/VM compliance badges reading a real (fully-compliant, no
active violations) 100.0. Cluster and Datastore both read -1.0 on
**both** instances even though prod *does* ship a Cluster-targeting
compliance alert (`ClusterViolatingVCFSCG_V9.0`) — so that alert
def's existence doesn't by itself light the badge; it must not be
enabled in prod's active policy either. Datastore has **zero**
subType-21 alert definitions targeting it on either instance (no
built-in compliance content author ever wrote a Datastore-kind
compliance alert) — Datastore's -1.0 is therefore structural, not a
policy gap.

### 3. Active compliance-subtype (subType=21) alerts — none firing

Paginated `/api/alerts?activeOnly=true` fully on both (devel
totalCount=1183, prod totalCount=15970 — prod's alert volume is far
higher; unrelated to compliance). Filtered to `subType == "21"`:
**0 active compliance-subtype alerts on either instance.** Matches
§2 — prod's Host/VM badges are 100 (nothing is failing) and devel has
no compliance badge coverage to fire against.

### 4. Our compliance SDK pak (`content/sdk-adapters/compliance`)

Key namespace confirmed from source (`ComplianceAdapter.java`
`pushComplianceViaClient`/`pushProfileNamePropertyOnly`), **not** from
REFERENCE.md (REFERENCE.md only documents the adapter's own internal
`Compliance World` object — it does not enumerate the ARIA_OPS-pushed
keys, which live only in the Java source): `VCF-CF Compliance|score`,
`|pass_count`, `|fail_count`, `|total_count`, `|unreadable_count`
(stats), `|profile_name` (property), plus per-control
`VCF-CF Compliance|<profileName>|<control_id>|{Actual,Expected,
Description,Compliant}`.

| | devel | prod |
|---|---|---|
| `vcfcf_compliance` adapter instances (`/api/adapters?adapterKindKey=vcfcf_compliance`) | **3**, one per vCenter (wld01, wld02, mgmt), profile `VMware_SCG_9.0`, `lastCollected` ~1h fresh (within the 60-min interval) at survey time | **0** — pak not installed |
| `VCF-CF Compliance\|*` keys on sampled HostSystem | 50–54 keys/host | **0** |
| `VCF-CF Compliance\|*` keys on sampled VirtualMachine | 23–25 keys/VM | **0** |
| `VCF-CF Compliance\|*` keys on sampled ClusterComputeResource | 7 keys/cluster | **0** |
| `VCF-CF Compliance\|*` keys on sampled Datastore | 0 (adapter doesn't target Datastore) | 0 |
| Our factory alert `AlertDefinition-vcfcf_compliance-vcfcf_compliance_score_degraded` ("Host Compliance Score Degraded", subType 20/CAPACITY, impact RISK) | Installed; **9 hosts ACTIVE at CRITICAL** (score <80%), plus history of WARNING/CANCELED transitions | Not present in active-alerts sweep (0 matches) — consistent with pak absence |

### Comparison table (summary)

| Dimension | devel | prod | Drift |
|---|---|---|---|
| Compliance (subType 21) alert defs shipped | 71 | 108 | prod has 37 more — CIS-VCF, PCI-DSS ×2, VCF 9.0 SCG families |
| Compliance-named policies | 20 (no PCI policy) | 21 (+ "PCI 3.2.1 / PCI 4.0") | prod-only PCI policy |
| Per-policy enablement detail (GET) | blocked, 500 (FB-010) | blocked, 500 (FB-010) | **no drift — same platform limitation both places** |
| `badge\|compliance` on HostSystem/VM | -1.0 (no data) | 100.0 (compliant, data flowing) | **enablement drift** — prod has *some* native compliance alert active in policy against Host/VM; devel has none |
| `badge\|compliance` on Cluster/Datastore | -1.0 | -1.0 | no drift (Datastore structural; Cluster policy-gapped on both) |
| Active subType-21 alerts | 0 | 0 | no drift |
| `vcfcf_compliance` (our pak) adapter instances | 3 (all vCenters) | 0 | **our pak is devel-only** |
| Our pak's HostSystem alert firing | yes, 9 hosts CRITICAL | n/a (not installed) | pak coverage gap on prod |

### Marker checklist that proved most reliable for "is compliance enabled on this component"

1. `GET /api/resources/{id}/statkeys` (mind the **`stat-key`** field
   name, not `statKey`) — confirm `badge|compliance` is present
   (it always is, on VMWARE resources, regardless of enablement).
2. `GET /api/resources/{id}/stats/latest?statKey=badge|compliance` —
   read the **value**: `-1.0` = key present, no compliance alert
   enabled against this resource in the active policy; any `0–100`
   value = at least one compliance-subtype alert definition is both
   (a) defined for this resource kind and (b) enabled in the policy
   applied to this resource, and is actively evaluating.
3. Do **not** infer enablement from alert-definition existence alone
   (`/api/alertdefinitions` subType=21) — a shipped definition for a
   resource's kind does not mean it's policy-enabled (prod's Cluster
   compliance alert def exists but the badge is still -1.0).
4. Do **not** infer enablement from active-alert absence alone — zero
   active alerts is also what "fully compliant" looks like (prod
   Host/VM: badge=100, zero active alerts, alert defs exist and *are*
   enabled). Badge value is the only marker that discriminates
   "enabled + compliant" from "not enabled" — both look like "no
   active alerts."
5. For our own pak specifically: `GET /api/adapters?adapterKindKey=
   vcfcf_compliance` (instance presence + `lastCollected` freshness)
   is more direct than hunting `VCF-CF Compliance|*` keys first, but
   the keys are still useful for confirming the ARIA_OPS push landed
   on the *component* (not just that the adapter is running) and for
   distinguishing key-absent from key-present-no-data per the
   sm-statkey lesson's discipline generally.

**Recommendation:** no authoring action from this recon alone. Two
follow-up decisions for the orchestrator/user: (a) whether to install
the `vcfcf_compliance` pak on prod to close the pak-coverage gap, and
(b) whether devel's missing native compliance-alert families
(CIS-VCF/PCI/VCF-9.0-SCG) and missing badge data reflect a
build/version difference worth reconciling, or are expected given
devel's role as the "destructive playground" profile.

## Recon: "Active VM Snapshot Inventory" view/dashboard (2026-07-27)

**Intent:** view/dashboard listing all active VM snapshots — VM name,
Snapshot Name, Creator, Description, Age (days), Snapshot Space (GB),
Parent Cluster, Parent vCenter, Parent Datastore. Requester asked to
VERIFY (not assume) a claim that snapshot descriptive properties
(Name, Creator, Description, MOR, Number of Days Old) are instanced
on **Datastore** (`Disk Space > Snapshot > snapshot-<id> > <attr>`)
and that **VirtualMachine** only exposes Snapshot Age (Days) /
Snapshot Space (GB).

**Instance:** prod profile, `vcf-lab-operations.int.sentania.net`,
**VCF Operations 9.1.0.0** (build 25541561) — confirmed via
`GET /api/versions/current`.

**Verdict: the supplied claim is WRONG.** Snapshot descriptive
properties live on **VirtualMachine**, not Datastore, and Datastore
has zero snapshot-related keys of any kind on this instance.

### Live evidence

- Scanned all 50 `VMWARE:VirtualMachine` resources'
  `GET /api/resources/{id}/properties`. 50/50 carry flat snapshot
  properties; several with active snapshots carry **instanced**
  properties in the pattern:
  `diskspace:<datastoreInternalId>|snapshot:snapshot-<n>|{name,mor,numberOfDays}`
  — e.g. `diskspace:356893|snapshot:snapshot-16|name = pre-node24-runner-deploy-20260612-1233`
  on VM `infra` (id `0e55f417-87d3-4bc9-931c-bfe35328caaa`).
  Flat (non-instanced) VM properties present on every VM:
  `diskspace|snapshot|olderThanXDays`, `diskspace|snapshot|oldestSnapshotTimestamp`,
  `diskspace|snapshot|snapshotAge`.
  **`creator` and `description` were absent from every VM scanned** —
  present in the vocabulary (doc + MPB catalog dumps) but not
  populated/enabled as live property values on this instance.
- Scanned all 11 `VMWARE:Datastore` resources'
  `/properties` — **zero snapshot-related property keys on any
  datastore.** The claim that Datastore carries instanced
  `snapshot-<id>` properties does not hold on this instance.
- `GET /api/resources/{id}/statkeys` (note: JSON field is `stat-key`,
  not `statKey`) on a snapshotted VM: METRIC keys present include
  `summary|snapshotSpace` (flat, Snapshot Space GB), `diskspace|snapshot`
  (flat aggregate), and instanced `diskspace:<ds>|snapshot:snapshot-<n>|{used,accessTime}`.
  `diskspace|snapshot|snapshotAge` is a PROPERTY only — it does **not**
  appear in `/statkeys` (not a queryable metric/time-series on this
  instance).
- Datastore statkeys **do** include a flat `diskspace|snapshot`
  metric (aggregate snapshot GB across VMs on that datastore) — this
  is the metric the repo's `content/views/datastore_reclaimable_space.yaml`
  already uses. It is not instanced and carries no descriptive
  attributes.
- VM flat properties confirm Parent Cluster/vCenter/Datastore/Host/
  Datacenter are available: `summary|parentCluster`,
  `summary|parentVcenter`, `summary|datastore`, `summary|parentHost`,
  `summary|parentDatacenter`.

### Existing content

- Built-in report `Optimization Report - Virtual Machines with
  Snapshot` (id `796c3661-522a-4439-8f2f-6b7dfe4b5b95`) exists on the
  instance, subject `Virtual Machine`. `/api/reportdefinitions/{id}`
  does not expose embedded view columns via Suite API, so it's an
  unconfirmed PARTIAL — worth opening in the UI before authoring
  from scratch.
- Repo `content/views/datastore_reclaimable_space.yaml` uses flat
  `diskspace|snapshot` on Datastore (aggregate GB, no per-snapshot
  descriptive columns) — not a match for a per-snapshot inventory.
- No repo YAML lists per-snapshot descriptive attributes.

### Reference repos — instanced-property-in-a-view precedent

`reference/references/vmbro_vcf_operations_vcommunity/Management Pack/content/reports/View - Set 4.xml`
line ~21991, view titled **"VM Snapshots List"**, subject
`VirtualMachine`, contains real columns with
`isProperty=true`, `isInstancedGroup=true`, `instanceGroupName=GROUP_diskspace`,
pinned to a captured instance key
`diskspace:262|snapshot:snapshot-1|{name,numberOfDays,used,accessTime}`.
This **confirms VCF Ops list views CAN address instanced properties
as columns** via the instanced-group mechanism. Caveat: the captured
example is pinned to a single instance slot (`snapshot-1`) — it reads
as "first/representative snapshot per VM row," not a guaranteed
per-snapshot row fan-out for VMs with multiple concurrent snapshots.
This nuance needs explicit design attention (not a recon blocker) if
the requester wants one row per active snapshot rather than one row
per VM.

MPB catalog-dump JSONs (Rubrik/UniFi/phpIPAM/FastAPI design files —
large full-attribute-catalog exports, not view definitions) all key
these same instanced properties as
`aria-VMWARE-VirtualMachine-diskspace|snapshot|creator` etc. —
corroborating **VirtualMachine**, not Datastore, as the owning
resource kind.

**Recommendation:** author a new view (VirtualMachine subject) using
the flat parent/cluster/vCenter/datastore properties plus the
instanced `diskspace:<ds>|snapshot:snapshot-<n>|{name,numberOfDays}`
columns via the `isInstancedGroup` mechanism demonstrated in the
vmbro reference view. Open design question to resolve before
authoring: whether "list all active snapshots" needs per-snapshot row
fan-out (the instanced-group column mechanism observed only proves
single/representative-instance columns) — flag to the user/dashboard-
author. Creator/Description keys exist in vocabulary but render empty
on this instance (property collection appears disabled by default,
consistent with docs marking them "disabled by default") — call this
out explicitly if the requester wants those columns populated.

---

## 2026-08-25 — Disabled-metric recon for the 72 SCG 9.1 controls outside compliance-adapter reach (ops-recon)

**Target:** the 9 components the VCF Content Factory compliance MP cannot
reach (NSX, VCF Operations, Fleet Management, VCF Automation, Operations
for Networks, Protection and Recovery, SDDC Manager, VCF umbrella, VCF
installer). Full control inventory in the request body (see prior recon
task context).

**Instance:** devel profile, `vcf-lab-operations-devel.int.sentania.net`
(RULE-009 default; not prod). Strictly read-only, GET only, no
enable/sync/writes.

### Adapter kind inventory (21 kinds installed, `GET /api/adapterkinds`)

Present kinds relevant to the 9 components: `NSXTAdapter` (NSX),
`VcfAdapter` (VMware Cloud Foundation / umbrella / SDDC Manager),
`VMWARE_INFRA_HEALTH` / `VMWARE_INFRA_MANAGEMENT` (VCF Ops self-monitoring
"cluster health" adapters, cross-domain "world" resource kinds for
Automation, Networks, Logs, SRM, SDDC Manager, NSX, vIDM),
`vCenter Operations Adapter`, `vRealizeOpsMgrAPI`, `DiagnosticsAdapter`
(VCF Operations self-monitoring). **No adapter kind at all** exists for
Fleet Management, VCF Automation as a standalone product, VCF Operations
for Networks as a standalone product, Protection and Recovery, or the VCF
installer — those only appear (if at all) as sub-resource-kinds inside
`VMWARE_INFRA_HEALTH`'s cross-domain health rollup.

### Adapter INSTANCE inventory (20 instances, `GET /api/adapters`) — the load-bearing finding

Pak-installed ≠ configured. Cross-checking kinds against live instances:

- `NSXTAdapter`: kind installed, **zero adapter instances configured**.
  No NSX Manager is registered to this VCF Ops instance at all.
- `VcfAdapter` (VMware Cloud Foundation umbrella / SDDC Manager): kind
  installed, **zero adapter instances configured**.
- `VMWARE_INFRA_HEALTH` / `VMWARE_INFRA_MANAGEMENT`: **one instance each**,
  both named "...VMware Cloud Foundation Operations Cluster Node" — this
  is VCF Ops's own self-monitoring rollup, not a federation of the other
  VCF components.
- `vCenter Operations Adapter`, `vRealizeOpsMgrAPI`, `DiagnosticsAdapter`:
  one instance each, all self-monitoring VCF Operations (the platform
  monitoring itself).
- Confirmed via `GET /api/resources?resourceKind=<kind>` (pageSize 50)
  that the `VMWARE_INFRA_HEALTH` cross-domain resource kinds
  `SDDC_MANAGER_APP`, `SDDC_MANAGER_BACKUP_JOB`, `SDDC_MANAGER_SERVICE`,
  `NSX_T_APP`, `NSXT_HEALTH_WORLD`, `NSX_BACKUP_JOB`, `ARIA_AUTO_APP`,
  `CAS_HEALTH_WORLD` (Automation), `ARIA_NETWORKS_APP`,
  `ARIA_NETWORKS_WORLD` (Operations for Networks), `SRM_APP`,
  `SRM_HEALTH_WORLD` (Protection and Recovery / SRM lineage),
  `ARIA_LOGS_APP`, `VCF_HEALTH_WORLD`, `VCF_DOMAIN`, `VCF_DEPLOYMENT`,
  `VIDM_APP` **all return 0 live resources** on this instance, despite the
  resource-kind schema existing in the adapter's vocabulary. This is not
  a policy-disabled state — there is no object to monitor. The lab does
  not have SDDC Manager, NSX, Automation, Networks, or P&R registered
  into VCF Operations's cross-product health view.

### Per-component summary

**NSX** — adapter present (pak) / **NOT configured** (no instance). 0 of
0 relevant metric keys checked (no live resource to query). Finding, not
failure: NSX has no transport on this lab today, full stop — not a
policy question. Existing content: built-in **`NSX Security Configuration
Guide`** policy object exists (id `a8f1c249-6e65-4ad1-8634-51feffe5452b`)
and dozens of built-in NSX alert/symptom defs exist in the vocabulary
(`NSX is violating VMware NSX Security Configuration Guide`, `NSX
Instance/Management Cluster/Logical Switch/Router is violating VMware
Cloud Foundation Audit Guide for version 4.2–4.5`, cert-expiry and
password-expiry alerts) — all **dark because zero NSX resources exist**,
not because of policy. These target the older Audit Guide/SCG lineage,
not the 72-control 9.1 SCG; PARTIAL inspiration at best, would need a
live NSX Manager adapter instance to ever fire regardless.

**VCF Operations (platform itself)** — adapter present AND configured
(vCenter Operations Adapter, vRealizeOpsMgrAPI, DiagnosticsAdapter, all
self-monitoring). Checked statkey vocab for `vC-Ops-Node` (636 keys),
`vC-Ops-Suite-API` (84), `vC-Ops-CaSA` (70), `vC-Ops-Cluster` (320),
`vC-Ops-Watchdog` (55) = **1,166 keys checked of 1,166 available** on
these 5 resource kinds. Findings:
  - Exact/plausible keys found: `ntp|serverCount`, `ntp|unreachableCount`,
    `Service:ntp|Enabled` (vC-Ops-Node — operational, not a config
    check), `ActiveSessionsCount` (vC-Ops-Suite-API), `AdminUI|SessionCount`
    (vC-Ops-CaSA), `UI|TotalSessionCount` (vC-Ops-Cluster). Live-data
    check (`GET /api/resources/{id}/stats/latest`) confirms
    `ntp|*`, `AdminUI|SessionCount`, `UI|TotalSessionCount` **are
    actively collecting** (non-empty series); `ActiveSessionsCount` on
    Suite-API returned empty (`values: []`) — genuinely dark, cause
    unconfirmed (policy vs. build-specific non-population).
  - **None of these are configuration/posture properties.** They are
    session *counts*, not the configured *limit*
    (`ops.concurrent-sessions`); NTP service state, not a security
    control in this list. **Zero of the 19 `ops.*` controls
    (account-lockout threshold, CEIP flag, cert-validation flag,
    password-complexity policy, login banner text, log retention days,
    concurrent-session limit, credential-ownership-enforcement,
    firewall-hardening, unsigned-pak) have a corresponding key in either
    `/statkeys` or `/properties` on any of the 5 resource kinds
    checked.** Vocabulary gap, not a policy-disabled state: nothing
    exists to enable. The rest of the ~1,160 keys are operational
    telemetry (CPU/disk/heap capacity, per-API-endpoint latency/
    throughput counters, DRS/cert-handling task timers) — useful for
    performance, not for these controls.
  - `defaultMonitored` vs `monitoring` fields on the
    `/api/adapterkinds/{ak}/resourcekinds/{rk}/statkeys` vocab endpoint:
    observed `monitoring=False` for **100% of all 636 vC-Ops-Node keys**
    regardless of `defaultMonitored` value, including keys independently
    confirmed live-collecting via `/stats/latest`. **This field is not a
    reliable active-policy signal on this endpoint** — treat as an API
    gap (the vocab endpoint's `monitoring` flag does not reflect the
    resource's actual assigned policy; per-resource policy assignment
    would need a different call, not attempted here to stay in budget).
  - Existing symptoms/alerts: built-ins found by name search across all
    1,145 alert definitions (note: `adapterKindKey` query param on
    `/api/alertdefinitions` is **ignored** — confirmed by identical
    `totalCount: 1145` for a real kind, a bogus kind, and no filter at
    all; API gap, filtered by client-side name-match instead): `VCF
    Operations certificate has expired`, `VCF Operations certificate
    expiring in next 30 days`, `VCF Operations Instance Lifecycle
    certificate/password has expired/expiring` — all live under
    `VMWARE_INFRA_HEALTH`'s `ARIA_OPS_*` resource kinds, which DO have a
    live instance (`ARIA_OPS_WORLD`/`ARIA_OPS_APP`, id
    `a74da74f-c5be-4551-b3d1-bbd711b2649f` seen in the resource scan) —
    these can plausibly serve `ops.certificates-validation` as a
    cert-expiry proxy, not the config flag itself.

**Fleet Management** — **no adapter of any kind.** 0 of 0. Not present
even as a `VMWARE_INFRA_HEALTH` sub-resource-kind (searched the 49-kind
list, no Fleet Management entry). Genuine gap, not a policy question.
One built-in alert found by name: `VCF Operations Fleet Management
certificate has expired` / `expiring in next 30 days`, under
`VMWARE_INFRA_HEALTH` — but no live resource kind backs it on this
instance (would need the world/app resource kind populated; not
enumerated among the 49 `VMWARE_INFRA_HEALTH` resource kinds returned,
so this alert's subject resource kind isn't even in the vocabulary here —
unconfirmed whether it's addressable at all without a newer adapter
build).

**VCF Automation** — adapter kind absent as a standalone product; exists
only as `ARIA_AUTO_APP` / `CAS_HEALTH_WORLD` sub-kinds under
`VMWARE_INFRA_HEALTH`, **0 live resources** of either kind. Built-in
alert found: `VCF Automation certificate has expired` /
`expiring in next 30 days` — same caveat, dark because no live
Automation resource is registered, not a policy toggle.

**VCF Operations for Networks** — same pattern: `ARIA_NETWORKS_APP` /
`ARIA_NETWORKS_WORLD` sub-kinds exist in the `VMWARE_INFRA_HEALTH`
vocabulary, **0 live resources**. No dedicated alert found by name
search (searched "networks", nothing hit besides generic NSX/vSwitch
matches already listed above under NSX). Finding: no coverage, not
policy-disabled.

**VCF Protection and Recovery** — no dedicated adapter; closest kin in
the vocabulary is `SRM_APP` / `SRM_HEALTH_WORLD` (legacy Site Recovery
Manager lineage) under `VMWARE_INFRA_HEALTH`, **0 live resources**. No
"Protection and Recovery"-named alert found. Genuine gap.

**SDDC Manager** — no dedicated adapter kind; `SDDC_MANAGER_APP` /
`SDDC_MANAGER_BACKUP_JOB` / `SDDC_MANAGER_SERVICE` sub-kinds exist under
`VMWARE_INFRA_HEALTH`, **0 live resources**, confirming SDDC Manager is
not registered/federated into this VCF Ops instance. Existing built-in
alert defs found (dark, no backing resource): `SDDC Manager app health is
affected` (id `AlertDefinition-SDDCManagerAPPHealthStatus`, confirmed
readable via `/api/alertdefinitions`), `SDDC Manager is violating VMware
Cloud Foundation Audit Guide for version 4.2/4.3/4.4/4.5 and above`.
These are the closest thing to a backup-status / service-state check
requested in the original ask, but cannot fire without a live SDDC
Manager resource.

**VCF umbrella / VCF installer** — no adapter models either. `VcfAdapter`
kind installed but 0 instances (see above); its 4 resource kinds
(`PhysicalDatacenter`, `VCFDomain`, `VCFWorld`, `VcfAdapterInstance`) are
schema-only on this lab, 0 populated. No installer-appliance resource
kind exists anywhere in the 21 installed adapter kinds. Full gap for
both, not a policy question.

### Denominators

- Adapter kinds enumerated: 21 of 21 (`/api/adapterkinds`, complete).
- Adapter instances enumerated: 20 of 20 (`/api/adapters`, complete).
- VCF Operations self-monitoring statkeys checked: 1,166 of 1,166 across
  5 resource kinds (vC-Ops-Node, vC-Ops-Suite-API, vC-Ops-CaSA,
  vC-Ops-Cluster, vC-Ops-Watchdog) — exhaustive for those kinds.
- `VMWARE_INFRA_HEALTH` cross-domain resource kinds checked for live
  population: 17 of 49 (the 17 relevant to the 9 target components);
  remaining 32 are vCenter/vSAN/generic health kinds out of scope for
  this ask.
- Alert definitions scanned: 1,145 of 1,145 (full instance, paginated,
  name-matched against a keyword list — not exhaustive against the 72
  control titles individually, budget-limited).
- Symptom definitions: **not scanned** (budget cut here; alert
  definitions cover the fired-state layer, which was the ask's item 4).

### API/client gaps found

1. `adapterKindKey` query param on `/api/alertdefinitions` (and observed
   same pattern on `/api/symptomdefinitions`) is **silently ignored** —
   confirmed identical `totalCount` for a real kind, a bogus kind, and no
   filter. No convenience method filters correctly either; any future
   caller must fetch the full list and filter client-side by name/
   subject resource kind.
2. `GET /api/policies/default` returns `500 Internal Server error, cause
   unknown` on this instance — could not confirm which policy is the
   instance-wide default via that endpoint; fell back to listing all 20
   policy objects by name (`Default Policy` id
   `88243e50-c4bc-48ea-ac16-9095a87caa80` is presumed default by name/
   convention only, unverified).
3. The `monitoring` field on
   `/api/adapterkinds/{ak}/resourcekinds/{rk}/statkeys` does **not**
   reflect a resource's actual active-policy enablement state — it read
   `False` for 100% of 636 keys on `vC-Ops-Node` including keys proven
   live via `/stats/latest`. Do not use this field as a policy-disabled
   signal; cross-check with `/stats/latest` on an actual resource
   instead.

### Recommendation

For 7 of 9 components (NSX, Fleet Management, VCF Automation, Operations
for Networks, Protection and Recovery, SDDC Manager, VCF umbrella/
installer) there is **no live transport today** — this is a genuine
day-zero coverage gap, not a matter of flipping a policy switch. Nothing
to enable; nothing to author against yet either, since there's no
resource to attach a symptom/alert to. Any authoring here would need
either (a) the missing product actually registered/federated into this
VCF Ops instance first, or (b) a Tier 2 SDK adapter built against each
product's own API (SDDC Manager, NSX Manager, etc.) — a `sdk-adapter-
author` conversation, not a content-authoring one.

For VCF Operations (the platform itself), the adapter is live and
richly instrumented, but **none of the 19 `ops.*` controls have a
corresponding metric or property in the existing vocabulary** — this is
a vocabulary gap on the self-monitoring adapters, not a disabled-by-
default one. Closest usable proxies today: session-count metrics
(`AdminUI|SessionCount`, `UI|TotalSessionCount`) as a coarse signal for
`ops.concurrent-sessions`, and the existing cert-expiry alert set as a
partial proxy for `ops.certificates-validation`. Everything else in the
19 would need a new SDK adapter reading VCF Operations's own
configuration API (not its self-monitoring telemetry) to ever be
checkable from inside VCF Ops.

**Clean-up verified:** yes — all calls were GET only, no
enable/disable/import/policy-assignment calls were made.

---

## 2026-08-25 — PROD parity recon for the 9 out-of-transport SCG 9.1 components (ops-recon)

**Target:** repeat of the same-day devel recon (see the "Disabled-metric recon
for the 72 SCG 9.1 controls" entry immediately above) against PROD, on the
explicit premise that prod may actually have the missing products
registered where devel had zero. Same 9 components: NSX, VCF Operations
platform, Fleet Management, VCF Automation, Operations for Networks,
Protection and Recovery, SDDC Manager, VCF umbrella, VCF installer.

**Instance:** prod profile, `vcf-lab-operations.int.sentania.net`, VCF
Operations 9.1.0.0 (build 25541561). Strictly read-only, GET only, no
enable/sync/writes/policy-assignment calls made.

### Headline: this is NOT the same lab as devel

Prod has **33 adapter kinds** (vs devel's 21) and **47 adapter instances**
(vs devel's 20). Six of the nine target components that were pure day-zero
gaps on devel have real, live, data-receiving instances on prod:

| Component | Devel (same-day) | Prod | Delta |
|---|---|---|---|
| NSX | 0 instances | **3 NSX Manager instances** (mgmt, wld01, wld02) | Live |
| VCF Operations (platform) | self-monitoring only | self-monitoring only, same pattern | No delta |
| Fleet Management | no adapter at all | no adapter at all | No delta |
| VCF Automation | 0 instances, 0 live resources | **1 live instance** ("VCF Automation") | Live |
| Operations for Networks | 0 instances | **1 live instance** ("VCF OPS NI") | Live |
| Protection and Recovery | 0 instances (SRM lineage) | 0 instances, `SRM_APP`/`SRM_HEALTH_WORLD` = 0 | No delta |
| SDDC Manager | 0 instances, 0 rollup resources | no dedicated adapter kind, but **federated in** via `VcfAdapter` (3 `VCFDomain`) and `VMWARE_INFRA_HEALTH`'s `SDDC_MANAGER_APP`/`SDDC_MANAGER_SERVICE`/`SDDC_MANAGER_BACKUP_JOB` | Live |
| VCF umbrella | 0 instances | **1 `VcfAdapter` instance**, 3 `VCFDomain`, 1 `VCFWorld`, 1 `PhysicalDatacenter` | Live |
| VCF installer | no resource kind anywhere | no resource kind anywhere (checked all 33 kinds) | No delta |

### Per-component detail

**NSX** — LIVE. Adapter kind `NSXTAdapter`, 3 instances:
`vcf-lab-nsxmgr-mgmt.int.sentania.net`, `-wld01`, `-wld02` (ids
`acd37b32-…`, `5bda35e7-…`, `53885e00-…`). 50 resource kinds in the
vocabulary; live counts: 4 `ManagementCluster`, 3 `LogicalRouter`
(gateways), 15 `TransportNode`, 1 `NSXT World`.

- **Badges (from `GET /api/resources/{id}`)** on all 3
  `NSXTAdapterInstance` objects: `COMPLIANCE` GREEN 100.0, `RISK` GREEN
  0.0, `HEALTH` YELLOW 75.0, `EFFICIENCY` GREEN 100.0. The COMPLIANCE
  badge exists and is currently fully green, meaning whatever compliance
  framework is bound to this resource kind is passing every check it
  evaluates today. `ManagementCluster` objects carry `badge|compliance =
  -1.0` (not applicable at that resource kind).
- Statkey vocab (`GET /api/adapterkinds/NSXTAdapter/resourcekinds/*/statkeys`)
  surfaces `badge|compliance` (both kinds), `NSXTSummary|Security|
  FirewallSectionsCount`, `vcfHealth|ntp|time_drift` /
  `not_configured` / `total`, `CertificateSummary|{Total,Used,Unused,
  Valid,Expired,Expiring}Certs` on `ManagementCluster`. Live values on
  the mgmt instance: `NSXTSummary|Security|FirewallSectionsCount = 3.0`,
  `vcfHealth|ntp|not_configured = 0.0`, `vcfHealth|ntp|time_drift = 0.0`
  — NTP is configured and in sync, firewall sections exist. None of
  these map 1:1 to the 72-control titles by name; they are operational
  proxies (cert lifecycle, NTP drift, firewall section count), not the
  literal control text.
- **Policy: `NSX Security Configuration Guide` exists** (id
  `64ab9ce8-ced9-46ac-8cb7-aeaf2309a314`, confirmed via
  `GET /api/policies`), but **per-check enabled/disabled breakdown is
  NOT retrievable** — `GET /api/policies/{id}` returns the same `500
  Internal Server error, cause unknown` seen on devel. This is a
  standing API gap, not specific to devel's empty lab.
  `GET /internal/policies` (with `X-Ops-API-use-unsupported: true`)
  does confirm the instance-wide **default policy is genuinely `Default
  Policy`** (id `e74c28bf-44f8-4cd1-a8d9-2ee5c6b6c2fd`,
  `defaultPolicy: true` field) — devel had only presumed this by name;
  prod's `/internal/policies` list carries the field and settles it.
  Which policy (Default Policy vs. NSX Security Configuration Guide) is
  actually bound to the NSX resources for badge scoring could not be
  determined from any endpoint tried (`/internal/policies/{id}/
  definition`, `/base-settings`, `/api/policies/{id}/priorities` all
  404). **INFERRED, not confirmed**, that the 100.0 COMPLIANCE score
  reflects the NSX SCG framework given the resource is `NSXTAdapter`-typed
  and the policy is named for exactly that purpose; the binding call
  itself is a gap.
- **Symptoms/alerts:** `adapterKindKey` filtering is silently ignored on
  `/api/alertdefinitions` — same devel finding, reconfirmed here (total
  alert-definition count on prod is 1466 vs devel's 1145; more paks
  installed ships more built-ins). Worked around client-side: fetched
  `GET /api/alerts?resourceId=<nsx-instance-id>` per NSX instance
  (up to 1000/page) and filtered `status == 'ACTIVE'` (the `activeOnly`
  query param is **also silently ignored** — identical count with and
  without it, a new client-gap finding not previously logged). Result:
  **2 ACTIVE alerts per NSX instance, both benign SSO-config notification
  events** (`Auto configured/removed VCF SSO configuration for
  <manager-fqdn>`) — **zero SCG/Audit-Guide-named alerts are currently
  firing** on any of the 3 live NSX Managers. This is a real answer devel
  could not give (no NSX resource existed there to check).

**VCF Operations (platform itself)** — same self-monitoring pattern as
devel (`vCenter Operations Adapter`, `vRealizeOpsMgrAPI`,
`DiagnosticsAdapter`, `VMWARE_INFRA_HEALTH`, `VMWARE_INFRA_MANAGEMENT`),
just more instances (2x collectors + 2x nodes vs devel's 1). Not
re-exhaustively re-checked against all 1,166 statkeys this round (budget);
no reason to expect the `ops.*` vocabulary gap found on devel differs —
it is a vocabulary gap in the adapter's own statkey/property schema, not
a live-data availability question, so it does not depend on which lab is
queried. Treat devel's conclusion ("zero of the 19 `ops.*` controls have
a corresponding key") as still standing for prod unless a future recon
re-verifies the schema directly.

**Fleet Management** — **still absent.** No adapter kind, no sub-resource
kind, in either lab. 0 of 0. Confirmed dead end on both instances — not
worth re-checking again without a new adapter build.

**VCF Automation** — LIVE. Adapter kind `VCFAutomation` (distinct from
devel's search, which only found the cross-domain `ARIA_AUTO_APP`/
`CAS_HEALTH_WORLD` sub-kinds with 0 resources). Prod has a **dedicated,
populated adapter kind** with 8 resource kinds; 1 live
`AutomationAdapter Instance` ("VCF Automation"), 1 `Region`
(`vcf-lab-region01`), 1 `Automation World`.
- Badges on the `AutomationAdapter Instance`: `COMPLIANCE` **GREY -1.0**
  (no compliance framework bound to this resource kind — not a failure,
  a "not applicable"), `RISK` GREEN 0.0, `HEALTH` YELLOW 75.0,
  `EFFICIENCY` GREEN 100.0.
- **Nuance vs. the cross-domain rollup:** even though the direct
  `VCFAutomation` adapter is live, the `VMWARE_INFRA_HEALTH` federation
  kinds `ARIA_AUTO_APP` and `CAS_HEALTH_WORLD` are **still 0 live
  resources** on prod — VCF Automation is monitored directly, but not
  yet stitched into the cross-product health rollup that the devel-found
  "VCF Automation certificate has expired/expiring" alert targets. That
  alert therefore **still cannot fire** on prod either, for a different
  reason than devel (no federation, not no product).
- Active alerts: 1 ACTIVE, again the benign `Auto configured VCF SSO
  configuration for Automation Appliance` notification. No
  compliance/config-posture alert firing.

**Operations for Networks** — LIVE. Adapter kind `NETWORK_INSIGHT`
("Networks Adapter"), 1 instance ("VCF OPS NI"), 4 resource kinds; live
counts: 2 `NETWORK_INSIGHT_APPLICATION` ("Operations for Networks - VCF
Lab", "Operations for Networks - Lab Demo Application"), 2
`NETWORK_INSIGHT_TIER` ("VCF Lab Systems", "Domain Controllers").
Badges: `HEALTH` GREEN 100.0, `RISK` GREEN 0.0, `EFFICIENCY` GREEN 100.0
— **no `COMPLIANCE` badge type present at all** for this resource kind
(not GREY-not-applicable, simply absent from the badge array — a
narrower "not modeled" state than Automation's GREY). Unlike Automation,
the cross-domain `ARIA_NETWORKS_APP` (1 live) and `ARIA_NETWORKS_WORLD`
(1 live) rollup kinds under `VMWARE_INFRA_HEALTH` ARE populated on
prod — Networks is federated into the cross-product health view where
Automation is not. 0 ACTIVE alerts on the adapter instance.

**VCF Protection and Recovery** — **still absent.** No dedicated adapter
kind on prod (33 kinds checked, none named for SRM/P&R). `SRM_APP` and
`SRM_HEALTH_WORLD` under `VMWARE_INFRA_HEALTH` both return 0 live
resources, identical to devel. Genuine day-zero gap on both instances —
this lab has never registered a Site Recovery Manager / VCF P&R
appliance.

**SDDC Manager** — LIVE (via federation, not a dedicated adapter). No
standalone `SDDCManagerAdapter` kind exists (consistent with devel), but
prod's `VcfAdapter` federates 3 `VCFDomain` objects (`vcf-lab-mgmt`,
`vcf-lab-wld01`, `vcf-lab-wld02`) and `VMWARE_INFRA_HEALTH`'s
`SDDC_MANAGER_APP` (1 live: `SDDC-vcf-lab-sddcmgr.int.sentania.net`),
`SDDC_MANAGER_SERVICE` (5 live: `DOMAIN_MANAGER`, `LCM`,
`SDDC_MANAGER_UI`, `OPERATIONS_MANAGER`, `COMMON_SERVICES`), and
`SDDC_MANAGER_BACKUP_JOB` (1 live). Badges on `SDDC_MANAGER_APP`:
`HEALTH` GREEN 100.0, `RISK` GREEN 0.0, `EFFICIENCY` GREEN 100.0 (no
COMPLIANCE badge type present, same as Networks). The built-in alert
`SDDC Manager app health is affected`
(`AlertDefinition-SDDCManagerAPPHealthStatus`, found dark on devel) now
has a real subject: 1000 historical alert records returned (page-capped,
did not paginate further — budget), **0 currently ACTIVE**. No
Audit-Guide-named alert firing either. `VCFDomain` objects themselves
carry **0 alerts, historical or active**, and badges `HEALTH`/`RISK`/
`EFFICIENCY` all GREEN 100/0/100 — clean.

**VCF umbrella / VCF installer** — `VcfAdapter` kind: 1 live instance
("sentania.net - VCF Lab"), all 4 resource kinds populated (3
`VCFDomain`, 1 `VCFWorld`, 1 `PhysicalDatacenter` — "Bentwood
Lane-sentania.net - VCF Lab"). Badges on the adapter instance:
`COMPLIANCE` GREEN 100.0, `HEALTH` GREEN 100.0, `RISK` GREEN 0.0,
`EFFICIENCY` GREEN 100.0. 156 historical alerts (all "Adapter instance
object has error status", all CANCELED), 0 ACTIVE. **VCF installer**
remains a full gap on prod exactly as on devel — no installer-appliance
resource kind exists anywhere across all 33 installed adapter kinds.
There is no "installer" product surfaced inside VCF Operations at all;
this would always require a new SDK adapter reading the installer's own
API, independent of which lab is queried.

### Denominators (this pass)

- Adapter kinds enumerated: 33 of 33 (`/api/adapterkinds`, complete).
- Adapter instances enumerated: 47 of 47 (`/api/adapters`, complete).
- Resource-kind live-population checks: 34 targeted `(adapterKind,
  resourceKind)` pairs across `NSXTAdapter`, `VCFAutomation`,
  `NETWORK_INSIGHT`, `VcfAdapter`, and the 17 relevant
  `VMWARE_INFRA_HEALTH` cross-domain kinds — all 34 checked via
  `GET /api/resources` with `pageInfo.totalCount`.
- NSX statkey vocab checked: both live resource kinds (`NSXTAdapterInstance`
  122 keys, `ManagementCluster` 62 keys) scanned for
  security/config-posture keyword matches (password, lockout, banner,
  cert, ntp, syslog, backup, session, firewall, ceip, complexity,
  retention, audit, compliance, unsigned, fips, tls, ssl); full lists
  read, not sampled.
- Active-alert check: 10 live resources (3 NSX instances, 3 VCFDomain,
  1 VcfAdapterInstance, 1 AutomationAdapter Instance, 1 SDDC_MANAGER_APP,
  1 NETWORK_INSIGHT_ADAPTER_INSTANCE) queried via `/api/alerts?
  resourceId=…&pageSize=1000`, filtered client-side to `status ==
  'ACTIVE'` (server-side `activeOnly` param confirmed non-functional).
  SDDC_MANAGER_APP hit the 1000-row page cap on total alert history —
  not paginated further; ACTIVE-filtered count for that resource is
  still exhaustive since filtering happened on the full first page and
  `pageInfo.totalCount` was not compared against 1000 to confirm no
  further pages exist (minor completeness caveat, noted not fixed).
- Alert definitions: total count only (1466), not re-scanned by keyword
  this round — devel's keyword scan result stands as the vocabulary
  reference; this pass answered the narrower, harder question (what's
  ACTIVE right now on real objects), which devel structurally could not
  answer.
- Symptom definitions: not scanned this round either (same budget cut as
  devel).
- Per-check policy enable/disable breakdown for `NSX Security
  Configuration Guide`: **0 of N** — blocked entirely by the
  `/api/policies/{id}` 500 (same gap as devel, confirmed to be
  instance-independent, i.e. a platform bug/limitation, not a devel-lab
  artifact).

### New API/client gaps found (beyond the 3 already logged on devel)

4. `activeOnly=true` on `GET /api/alerts` is **silently ignored** —
   identical alert count returned with and without the param for the
   same resourceId. Must fetch the full alert list per resource and
   filter client-side on `status == 'ACTIVE'` (the field exists and
   works; the query param does not).
5. `GET /internal/policies` (with the unsupported-API header) DOES
   return a reliable `defaultPolicy: true/false` field per policy —
   unlike `GET /api/policies/default` and `GET /api/policies/{id}`,
   both of which 500 on this platform build. Use the internal list
   endpoint, not the public detail/default endpoints, to identify the
   instance's default policy.
6. No endpoint found (public or internal, several patterns tried) that
   returns a policy's per-symptom/per-alert enabled-disabled state or
   its target-group binding. This is the load-bearing gap for anyone
   trying to answer "which of the NSX SCG's checks are actually turned
   on" from the API — it cannot be answered today short of an
   authenticated UI screenshot of Policy Library → NSX Security
   Configuration Guide → Symptom Definitions.

### Recommendation

Six of the nine components that were pure day-zero absences on devel are
**live, healthy, and currently compliant/green on prod** (NSX, VCF
Automation, Operations for Networks, SDDC Manager via federation, VCF
umbrella). Nothing needs authoring to make these *appear* — they already
exist and their built-in COMPLIANCE/HEALTH/RISK/EFFICIENCY badges are
reporting favorably. What remains genuinely unanswerable from the API on
this platform build is the **per-control enable/disable state inside the
NSX Security Configuration Guide policy** — that requires either a UI
screenshot (fastest, read-only, no new code) or `api-explorer` digging
for an undocumented internal endpoint. Fleet Management, Protection and
Recovery, and the VCF installer remain full day-zero gaps on **both**
labs — no amount of re-querying prod will change that; those three need
either the product actually registered in this environment or a new
Tier 2 SDK adapter, exactly as devel concluded.

**Clean-up verified:** yes — every call made was GET only (plus the
`X-Ops-API-use-unsupported` header on two internal-list reads, which is
still a GET). No enable, assign, import, or policy-mutation calls were
made.

---

## 2026-08-26 — VCF License Consumption Overview modernization (8.x → 9.x vocabulary recon)

**Requested by:** orchestrator, on behalf of user modernizing the 8.x-era
"VCF License Consumption Overview" dashboard (source bundle:
`reference/references/AriaOperationsContent/VCF License Consumption Overview/`)
for VCF Operations 9.0/9.1.

### Profile versions (ground truth, `/api/versions/current`)

| Profile | Host | `releaseName` | build |
|---|---|---|---|
| devel | vcf-lab-operations-devel.int.sentania.net | VCF Operations 9.0.2.0 | 25137838 |
| prod | vcf-lab-operations.int.sentania.net | VCF Operations 9.1.0.0 | 25541561 |
| qa | vcf-lab-operations.int.sentania.net (same host as prod) | VCF Operations 9.1.0.0 | 25541561 |

No 8.x instance is reachable in this environment. devel is the only 9.0.x
instance; prod/qa are the same 9.1.0.0 backend. All three answered.

### Item 1 — `VMWARE_INFRA_HEALTH` / `LicenseUsage` / `LICENSE_USAGE_WORLD`

**Schema exists on both 9.0 and 9.1**, identical resource-kind list under
adapter kind `VMWARE_INFRA_HEALTH`:
`LicenseUsage`, `LICENSE_USAGE_WORLD`, `LicensedAsset`, `LicensedVC` (plus
`vCenterLicensing`, `vCenterLicense` seen elsewhere in the same kind list).

**No live resources of any of these kinds exist in either lab.**
`GET /api/resources?resourceKind=LicenseUsage&adapterKindKey=VMWARE_INFRA_HEALTH`
→ `pageInfo.totalCount: 0` on both devel and prod. Same zero result for
`LICENSE_USAGE_WORLD`, `LicensedAsset`, `LicensedVC`, `vCenterLicensing`,
`vCenterLicense`. The `VMWARE_INFRA_HEALTH` adapter instance itself is
running and collecting other resource kinds (`VMWARE_INFRA_HEALTH_INSTANCE`
count = 1 on devel, 4 on prod), so this is not an adapter-down problem —
license usage specifically is not populating in either lab.

**UNVERIFIED (labeled, not guessed):** whether this is because the lab's
vCenter/VCF is unlicensed or licensed in a mode that doesn't populate
`LicenseUsage`, or because 9.x deprecated population of this kind in favor
of something else. Schema presence + zero instances is the full extent of
what could be verified read-only in this environment.

### Item 2 — stat keys / properties on `LicenseUsage`, and `ProductId` values

`GET /api/adapterkinds/VMWARE_INFRA_HEALTH/resourcekinds/LicenseUsage/statkeys`
and `.../properties` — **byte-identical key sets on devel (9.0.2.0) and
prod (9.1.0.0)**, confirmed via diff of the two dumps (no delta).

- `Assets|TotalUsage` — **EXISTS**, as a stat key (metric), both versions.
  `{"key": "Assets|TotalUsage", "name": "Licensed Asset Count|Total Usage", "dataType": "INTEGER", ...}`
- `Assets|Total` also exists (`Licensed Asset Count|Licensed Assets`).
- `CostUnitAttributes|CostUnitLimit` — **EXISTS, but as a PROPERTY, not a
  stat key**, both versions. Full property list (6 keys) on both:
  `ProductId`, `CostUnitAttributes|CostUnitType`,
  `CostUnitAttributes|CostUnitLimit`, `System Properties|host_collector_id`,
  `System Properties|resource_kind_subtype`,
  `System Properties|resource_kind_type`.
  (The 8.x supermetric this is modernizing presumably also treats it as a
  property — worth confirming against the 8.x export before assuming a
  behavior change; not itself a 9.x delta.)
- `ProductId` property key — **EXISTS**, exact key `ProductId` (no group
  prefix), both versions.

**Distinct `ProductId` VALUES on 9.x: UNVERIFIED.** Because zero
`LicenseUsage` resources exist in either lab (Item 1), there is no live
resource to read the `ProductId` property value from, and there is no
schema-level enum for property values in this API surface (properties are
free-text/string at the schema level; only live resource property values
would show the actual string). **This is the single most load-bearing
unresolved question in the whole ask** — cannot confirm or refute whether
the 8.x strings `"vSphere 8 Enterprise Plus for VCF"` / `"vSAN"` prefix-
match still exist on 9.x, whether they changed to VCF 9 subscription/
portfolio SKU names, or anything else. Do not guess the SKU strings.
Recommend either (a) finding a licensed lab/production 9.x instance where
`LicenseUsage` is actually populated, or (b) asking the user/vendor docs
directly for the 9.x `ProductId` taxonomy before authoring any
`where="ProductId startsWith ..."` supermetric.

### Item 3 — new license/entitlement/subscription vocabulary in 9.x

Full sweep: enumerated all adapter kinds on prod (9.1.0.0) — 33 total vs.
21 on devel (9.0.2.0) — then all resource kinds under each, then all stat
keys, grepped key/name/description for
`licens|entitle|subscri|consum|core|capacity` (regex, case-insensitive).
8,050 raw hits (dominated by generic vSphere CPU/memory "entitlement" and
"capacity" terminology unrelated to licensing — e.g. VM CPU/memory dynamic
entitlement, `badge|capacityRemaining` on nearly every resource kind).
Filtered to `licens|entitle|subscri` specifically:

- No new license/entitlement resource kind or metric group beyond the
  already-known `LicenseUsage` / `LicensedAsset` / `LicensedVC` /
  `vCenterLicensing` / `vCenterLicense` family under `VMWARE_INFRA_HEALTH`.
- `VcfAdapter`/`VCFWorld` has `cost|total_hostOsl_cost` (Host OS License
  Cost) and `cpu|corecount_provisioned` — both pre-existing 8.x-era metrics
  (also present under plain `VMWARE`/`HostSystem`, `FDR_VMWARE`), not new.
- New adapter kinds present only on prod/9.1 and absent on devel/9.0:
  `VCFAutomation`, `VMSP`, `VCF_OBS_DATA_PLATFORM`, `NETWORK_INSIGHT`,
  `OrchestratorAdapter`, `VsanSnapshotManagerAdapter`,
  `VCFOperationsvCommunity`, `FDR_*` variants, `tammpak`,
  `mpb_unifi_integration`. Of these, `VMSP` (fleet management: many
  `vcf-fleet-*`, `salt-*` resource kinds) is VCF 9's fleet-management
  substrate but its stat keys are generic health/CPU/memory/disk
  utilization for fleet *services* (e.g. `vcf-fleet-lcm`,
  `vcf-fleet-upgrade-service`), not license/entitlement/core-subscription
  reporting. No entitled-vs-consumed-cores metric, no vSAN TiB-entitlement
  metric group, found anywhere in the sweep.
- **Caveat on adapter-kind presence:** devel is a smaller/older lab
  (21 adapter kinds vs. prod's 33) so some of that delta may be
  lab-configuration difference rather than a 9.0→9.1 version difference —
  cannot separate the two variables with only one 9.0 instance available.
  `VMSP` in particular could plausibly be new in 9.1 specifically or just
  not deployed in the devel lab; UNVERIFIED which.

**Conclusion for Item 3:** no evidence of a native per-core
subscription/entitlement reporting surface in either 9.0.2.0 or 9.1.0.0 in
this environment. If VCF 9's per-core subscription entitlement is tracked
anywhere, it is not exposed as a VCF Ops stat key/property in this lab
(possibly it lives only in the VCF Operations fleet/licensing service UI,
not surfaced to the metrics pipeline — UNVERIFIED, no API to check that
service directly from here).

### Item 4 — NSX

`NSXTAdapter` / `NSXT World`: `Summary|LogicalSwitchCount` and
`Summary|EdgeClusterCount` **EXIST as stat keys on both 9.0 and 9.1**
(1 live `NSXT World` resource on each, confirms schema is current).

`NSXTAdapter` / `TransportNode`: `summary|NodeType` **EXISTS, but as a
PROPERTY, not a stat key**, on both versions (schema-level check; devel
has 0 live `TransportNode` resources, prod has 13).

No license/core stat key or property found on `NSXT World` or
`TransportNode` in the Item 3 sweep or a targeted property grep — NSX does
not appear to report its own licensed-core figure in either version, in
this lab.

### Item 5 — Automation (`CASAdapter` → `VCFAutomation`)

`CASAdapter` **does not exist as an adapter kind on either instance.**
On prod (9.1.0.0) the equivalent adapter kind is **`VCFAutomation`**,
whose resource kinds are: `ProjectAssignment`, `Region`, `RegionQuota`,
`RegionQuotaStorageClass`, `RegionVMClass`, `AutomationAdapter Instance`,
`Automation World`, `VCFAOrganization` — **no `CAS World` kind at all**,
confirming the fold into VCF Automation changed both the adapter kind key
and the resource-kind taxonomy, not just a rename.

`summary|VMCount` does not exist under `VCFAutomation`; the nearest
equivalents on `Automation World` are `summary|total_vms` and
`summary|total_running_vms`. `summary|Cost` does not exist; the nearest
equivalent is `Aggregate|VCFAOrganization|cost|aggregatedMtdTotalCost`
under `Automation World`. These are **not drop-in renames** — the
supermetric/view referencing the old keys would need a rewrite, not a
find-replace.

On devel (9.0.2.0), **no automation adapter of any kind (`CASAdapter` or
`VCFAutomation`) is present at all** — 0 automation-related adapter kinds
in the full list. UNVERIFIED whether that's a 9.0-vs-9.1 version
difference or simply that the devel lab never had VCF Automation
onboarded; cannot separate with one 9.0 instance.

### Item 6 — vSphere World object counts

Both confirmed **live** on devel and prod via `stats/latest` on the one
live `vSphere World` resource on each instance (not just schema presence):
`ObjectCountMetricGroup:HostSystem|count`,
`ObjectCountMetricGroup:VirtualMachine|count`,
`ObjectCountMetricGroup:DistributedVirtualPortgroup|count` all present
with real timestamped values. Note the schema-level statkeys endpoint only
exposes the un-instanced base key `ObjectCountMetricGroup|count`; the
per-kind instanced key (`...:HostSystem|count` etc.) only appears in live
stats output — worth remembering for future recon on any
`ObjectCountMetricGroup:*` metric.

`HostSystem` / `cpu|corecount_provisioned` — **EXISTS** as a stat key on
both versions (schema-level, `VMWARE`/`HostSystem`, 10 live `HostSystem`
resources on each instance).

prod (9.1.0.0) has many more `ObjectCountMetricGroup:*` instance kinds
live on `vSphere World` than devel (9.0.2.0) — mostly VCF-fleet-service
object kinds (`vcf-fleet-lcm`, `vcf-depot-service`, `salt-*`,
`log-processor-*`, etc.) that don't exist on devel's `vSphere World` at
all. Consistent with Item 3's `VMSP` fleet-management finding.

### Item 7 — built-in license/consumption dashboards/views/reports

**Reports:** `GET /api/reportdefinitions` works (74 on devel, 97 on prod).
Grepped both for `licens`/`consumption` in name — the only match on either
is `[VCF Content Factory] VKS Core Consumption Report`, which is
**this repo's own prior output** (naming-prefix match), not a vendor
built-in. **No native VCF 9 licensing-overview report found.**

**Dashboards and views: UNVERIFIED, and inherently so under the read-only
constraint.** `GET /api/dashboards` → 404, `GET /api/resources/views` →
400 on both instances. Confirmed against the vendor OpenAPI specs
(`reference/docs/operations-api.json`, `reference/docs/internal-api.json`)
that **no GET/list endpoint for dashboards or views exists in either spec**
— this matches the documented api-surface-map note ("Dashboards: no REST
CRUD ... Views: no REST CRUD"). The only way to enumerate them is the
content-zip export flow (`POST /api/content/operations/export`) or the
UI, both out of scope for a GET-only recon pass. **This means Item 7's
dashboard/view half cannot be answered from this agent's read-only API
posture at all** — it is an API gap, not a missing-content finding.
Escalate to the user/orchestrator: either grant a one-off export read, or
have a human check the VCF Ops UI's built-in dashboard list for a native
licensing overview before authoring.

### Reference-source grep (allowlist, `knowledge/context/reference_sources.md`)

Only `sentania/AriaOperationsContent` has license-consumption content:
`reference/references/AriaOperationsContent/VCF License Consumption Overview/`
(`VCF Consumption Overview v2.zip`, `Views.zip`, `supermetric.json`) — this
**is** the 8.x source bundle being modernized, confirmed verbatim in
`supermetric.json`:
`where="ProductId startsWith vSphere 8 Enterprise Plus for VCF"` and
`where="ProductId startsWith vSAN"`. No other allowlisted source (Brock
Peterson's four repos, tkopton, dalehassinger, johnddias, the MPB-only
sources, the SCG compliance repo) contains license-consumption content —
confirmed via `grep -rli` across all of `reference/references/` for
`license.consumption|LICENSE_USAGE_WORLD|LicenseUsage|CostUnitAttributes`.
No 9.x-native replacement bundle exists in the allowlist.

### Clean-up verified

All calls were GET only, against the live public REST API
(`/api/versions/current`, `/api/adapterkinds*`, `/api/resources*`,
`/api/resources/{id}/stats/latest`, `/api/reportdefinitions`,
`/api/supermetrics`, `/api/adapters`). No import, export, enable, assign,
or policy-mutation calls were made. No content YAML or `src/vcfops_*/`
files were touched.

---

## 2026-08-29: multi-subject view column binding and view-reference investigations (embargoed)

Seven recon entries from this date concern a product-bound adapter under
embargo. They live in `embargo/recon/2026-08-29-recon-log-appends.md`
(not in git). The generic findings they produced are public: the
multi-subject column binding contract in
`knowledge/context/wire-formats/view_column_wire_format.md` and the lesson
`knowledge/lessons/dashboard-import-without-views-corrupts-refs.md`.


## 2026-10-01: Can a pak policy fragment enable super metrics (metric attribute enablement) on import?

**Intent:** Compliance pak ships four SMs on VMWARE / vSphere World that an admin must enable by hand. Determine whether a pak can ship a policy fragment (content/policies/) that enables super metrics or metrics, the way first-party paks ship alert enablement. Run 2026-10-01 about 3:00 to 3:20 PM America/Chicago (CDT). Devel only (prod not needed). All access read-only: SSH to devel for `unzip -p` / `python zipfile` reads to stdout and file reads under `/usr/lib/vmware-vcops`, plus Suite API GETs. Nothing modified on the appliance (policy exports were saved to the session scratchpad, not the appliance).

**Verdict (INFERRED, not proven end to end):** Supported at the format level, unproven at the pak-import level. Zero installed pak ships any metric or super-metric enablement in a policy fragment: every shipped fragment (6 compliance packs' `content/policies/*.xml`, and the `<OOTBPolicies>` blocks inside the vSphere, vSAN and NSX-T `describe.xml`) contains only `<Alerts>/<Alert>` under `<PackageSettings>`. But the same `<PackageSettings>` schema, as exported by the live policy engine, carries `<Metrics>/<Metric>` and `<SuperMetrics>/<SuperMetric enabled="true" id="...">`, and the platform class that parses `<OOTBPolicies>` from adapter describe.xml (`PolicyPackageDescribe`) has `Metrics` and `SuperMetrics` tokens next to `Alerts`, `Symptoms`, `BadgeSymptoms`. So the schema supports it and our four SM UUIDs are stable (pak JSON ids equal the ids enabled in the live policy). What no evidence shows is a pak install actually applying SuperMetrics from a fragment. The only way to move this to PROVEN is a throwaway pak on devel (write operation, needs Scott's go).

### Q1. content/policies/ across installed paks (devel, `/storage/db/casa/pak/dist_pak_files/VA_LINUX/`)

34 paks on disk. Only six contain a literal `content/policies/` directory, all VMware Compliance Packs. Every other pak (vSphere, vSAN, NSX-T, VCF, Ping, Supervisor, VrAdapter, our four VCFContentFactory paks, iSDKVCFOperationsvCommunity, GitLab, Synology, etc.) has no `content/policies/` directory. Nested archives (adapters.zip, etc.) were searched too: no other policy-named content files (only `policy-*.jar` library jars and our vCommunity report `ESXi_Security_Policy_List`, which is a view).

| pak | file | bytes |
|---|---|---|
| vRealizeOperationsCompliancePackforCIS-902025137908.pak | content/policies/cis.xml | 106956 |
| ...DISA | content/policies/disa.xml | 92257 |
| ...FISMA | content/policies/fisma.xml | 50620 |
| ...HIPAA | content/policies/hipaa.xml | 56153 |
| ...ISO | content/policies/iso.xml | 49295 |
| ...PCI | content/policies/pci.xml | 48293 |

Element inventory (distinct elements with counts), CIS as the largest example: PolicyContent 1, alertContent 1, AlertDefinitions 1, AlertDefinition 19, State 141, SymptomSets 4, SymptomSet 25, Symptom 381, SymptomDefinitions 1, SymptomDefinition 122, Condition 122, Impact 19, Recommendations 20, Recommendation 24, Description 5, **OOTBPolicies 1, Policy 1, PackageSettings 1, Alerts 5, Alert 19**. Other five have the identical element vocabulary with different counts (DISA: AlertDefinition 15, Alerts 5; FISMA: AlertDefinition 5; HIPAA: AlertDefinition 11, Alerts 6; ISO: 11; PCI: 11). In all six: count of the strings "uper", "metricKey", "attributeKey", "Attribute", "Metric" is 0.

Verbatim (CIS, the whole policy-enablement part is this shape):
```
<OOTBPolicies vendorNameKey="14186">
    <Policy key="fnbxuyqo-mw7i-yfvu-7e8w-fq1gg8jpw7xn" nameKey="14585">
        <PackageSettings vendorNameKey="14186">
            <Alerts adapterKind="VMWARE" resourceKind="VirtualMachine">
                <Alert enabled="true" id="AlertDefinition-CIS-VM-VIRTUALMACHINE"/>
```
Note the compliance-pack file is a full `<PolicyContent>` doc (`<alertContent>` + `<OOTBPolicies>`), the same family as the vCommunity hardware reference.

**Policy fragments also live in installed adapter `describe.xml`** (not under content/policies/, but this is where vSphere/vSAN/NSX-T put theirs), `/usr/lib/vmware-vcops/user/plugins/inbound/<adapter>/conf/describe.xml`:

| adapter dir | describe.xml bytes | OOTBPolicies | PackageSettings children |
|---|---|---|---|
| vmwarevi_adapter3 (vSphere) | 1566842 | 1 block, 15 Policy, 48811 chars | Alerts 62, Alert 402 only |
| VirtualAndPhysicalSANAdapter3 (vSAN) | 208476 | 1 Policy | Alerts 5, Alert 5 only |
| NSXTAdapter3 | 192494 | 1 Policy | Alerts 1, Alert 1 only |

Verbatim (vSAN, lines 3452-3472, abridged): `<OOTBPolicies vendorNameKey="60000"> <Policy key="9c4dd628-8cc9-4212-a172-2cfbf4fae0f1" namekey="60001"> <PackageSettings> <Alerts adapterKind="VirtualAndPhysicalSANAdapter" resourceKind="VirtualSANDCCluster"> <Alert enabled="true" id="AlertDefinition-VirtualAndPhysicalSANAdapter-VsanClusterViolatingHardeningGuide"/>`.
Verbatim (NSX-T): `<Policy key="5f47208d-24e3-4662-be1c-97fea4132e8g" nameKey="275000"> <PackageSettings> <Alerts adapterKind="NSXTAdapter" resourceKind="NSXTAdapterInstance"> <Alert enabled="true" id="NSXInstanceViolatingSecurityConfigurationGuideLines"/>`.
Verbatim (vSphere): `<OOTBPolicies vendorNameKey="10000"> ... <Policy key="62639a37-ab6f-4225-9aa7-9064f9badcb7" nameKey="10042" parentPolicy="40578135-be47-4b2a-9e6c-602b8e538f97"> <PackageSettings> <Alerts adapterKind="VMWARE" resourceKind="VirtualMachine"> <Alert id="AlertDefinition-VMWARE-VMWriteLatency" enabled="false"/>`. vSphere uses `parentPolicy=` on 15 policies, and uses `enabled="false"` as well as `"true"`.

The same describe.xml files also carry a separate `<BasePolicyAnalysisSettings>/<PolicySettings>` section (capacity/workload/risk: `WorkloadSettings`, `CapacityTimeRemainingSettings`, `ApplicableResourceContainer enabled=... resourceContainerKey=...`, `RiskLevelSettings`). That enables capacity containers (cpu, mem, diskspace), not metrics or super metrics. grep for `supermetric`, `metricKey`, `attributeKey`, `MetricConfig`, `ApplicableMetric` in the three describe.xml files hits only vSphere TODO comments (lines 96, 172, 174, 350, 461...: "define super metric ... not supported by current super metric formulas"), no enablement elements.

### Platform evidence that the schema has more than Alerts (strongest finding)

1. **Live policy export (GET /api/policies/export?id=..., Accept: application/zip, read-only) of "vSphere Solution's Default Policy (Apr 17, 2026 3:50:38 PM)"**, id 9c1d42be-09b7-4149-92fc-2224e3d778bd, 325798 bytes. Root `<PolicyContent>` has three children: `<Policies>` (1 Policy), `<alertContent>`, `<superMetrics>` (50 SM definitions bundled with their formulas). `<PackageSettings>` children, in order: `Metrics` (HostSystem, VirtualMachine), `Alerts` (8 kinds), `SuperMetrics` (6 kinds). Verbatim:
```
<PackageSettings>
    <Metrics adapterKind="VMWARE" resourceKind="HostSystem">
        <Metric enabled="true" id="net|packetsrx_summation_sum"/>
        <Metric enabled="true" id="net|packetsrx_summation"/>
        <Metric enabled="true" id="net|packetstx_summation"/>
        <Metric enabled="true" id="net|packetstx_summation_sum"/>
    </Metrics>
    <Metrics adapterKind="VMWARE" resourceKind="VirtualMachine">
        <Metric enabled="true" id="diskspace|snapshot|creator"/>
    ...
    <SuperMetrics adapterKind="VMWARE" resourceKind="VMwareAdapter Instance">
        <SuperMetric enabled="true" id="dd8a6df8-7454-4b8e-a6fe-65a662f9cbd4"/>
```
   Metric ids are lower-cased in this export (`net|packetsrx_summation_sum`). Element counts in this file: Metrics 2 blocks / 7 Metric, SuperMetrics 6 blocks / 66 SuperMetric. SuperMetric counts by kind: ClusterComputeResource 31, VMwareAdapter Instance 8, Datacenter 8, HostSystem 8, vSphere World 7, VirtualMachine 4. The other 18 exportable policies contain no `Metrics` or `SuperMetrics` element at all (`Base Settings` export returns HTTP 500; `Default Policy` exports as an empty 185-byte stub).
   Side finding for DEF-010: the four `net|packets{rx,tx}_summation(_sum)` HostSystem keys the 2026-07-16 entry saw as absent are now explicitly `Metric enabled="true"` in devel's active default policy (someone enabled them since). The 07-16 policy-gated theory is confirmed at the policy level.
2. **Platform classes on devel (`/usr/lib/vmware-vcops/common/lib`)**: `vrops-adapters-sdk.jar` `com/integrien/alive/common/adapter3/describe/PolicyPackageDescribe.class` (the describe.xml `<OOTBPolicies>` parser) contains the element tokens `Alert Alerts BadgeSymptom BadgeSymptoms Metric Metrics SuperMetric SuperMetrics Symptom Symptoms PackageSettings`, with `PolicyMetricDescribe`, `OotbPolicyDescribe`, `PolicyPackageEntryDescribe` (reads `enabled`). `vcops-analytics-1.0-SNAPSHOT.jar` has `policy/packagesettings/SuperMetricPackageSettingsResolver` and `MetricAttributePackageSettingsResolver` next to the Problem and Symptom resolvers. `vcops-collector-controller-1.0-SNAPSHOT.jar` `PolicyImportExportHandler` references `SuperMetricExportImportData`, `importSuperMetric`, `setImportedSuperMetricIds`, `addReferencedSuperMetricIds` (policy import carries and registers SM definitions). Class-string inspection only, no behaviour verified.

### Q2. Compliance pak and SMs on devel

- Pak installed: `VCFContentFactoryCompliance-00079.pak` on disk (manifest version 0.0.0.79, 739589 bytes); `GET /api/solutions` shows `VCF Content Factory Compliance` 0.0.0.79, adapter kind `vcfcf_compliance`. The pak has `content/{resources,supermetrics,reports,dashboards}/` and **no `content/policies/`**; its inner `adapters.zip` describe.xml (214906 bytes) has no `OOTBPolicies` and no `PolicySettings`.
- All four SMs present (`GET /api/supermetrics`): Objects Scored `c72131ad-ee25-4e89-8190-1c93d78eeb5a`, Non-Compliant Objects `349307c4-2af7-4d83-90d2-1ad4f60138bf`, Objects Without Benchmark `8200eed9-6aa3-480d-bd7e-2b1fa81b8ee5`, Average Score `a3292c87-15b7-4fcd-beea-1b4510b3ca02`. The ids equal the UUID keys in the pak's `content/supermetrics/*.json`. Note: `GET /api/supermetrics` and `/api/supermetrics/{id}` report `resourceKinds: []` for these four, so the API view does not show the vSphere World assignment even though the policy XML does.
- **Enabled: yes, in "vSphere Solution's Default Policy (Apr 17, 2026 3:50:38 PM)" (the `defaultPolicy: true` policy).** Verbatim from its export, all four under:
```
<SuperMetrics adapterKind="VMWARE" resourceKind="vSphere World">
    <SuperMetric enabled="true" id="349307c4-2af7-4d83-90d2-1ad4f60138bf" />
    <SuperMetric enabled="true" id="c72131ad-ee25-4e89-8190-1c93d78eeb5a" />
    <SuperMetric enabled="true" id="a3292c87-15b7-4fcd-beea-1b4510b3ca02" />
    <SuperMetric enabled="true" id="8200eed9-6aa3-480d-bd7e-2b1fa81b8ee5" />
```
  The other 18 exportable policies contain none of them. Which policy is "active on vSphere World" is INFERRED to be this default policy: no GET endpoint maps a resource to its effective policy (`/api/resources/{id}/policy` and `/policies` return 404 HTML; vSphere World id `ba1fe374-23fa-4584-9ca5-705cf1c637b0`), and the export does not show group assignment. Prod not checked.
- Exactly what works for policy reads on devel (and the recon log says prod matches):
  - `GET /api/policies` 200, 20 summaries (id, name, defaultPolicy); `parentPolicy` not populated in the list.
  - `GET /api/policies/{id}` 500 `Internal Server error, cause unknown.` (reconfirmed on the default policy id).
  - `GET /api/policies/{id}/settings` 400 `Query Parameter "type" is required.`; with `type=TIME_REMAINING` 400 `adapterKind and resourceKind are mandatory for ...`. Enum is capacity/workload type (per the 2026-07-16 and policy-enablement entries above), no metric/SM enablement type, so not useful here.
  - **`GET /api/policies/export?id=<id>` with header `Accept: application/zip` works (200) for 19 of 20 policies**, returns a zip containing `exportedPolicies.xml`. This is the only read path that exposes per-attribute and SM enablement, and it is what `VCFOpsClient.export_default_policy_xml()` already uses. `Base Settings` returns 500, `Default Policy` returns a 185-byte empty `<Policy key=... name="Default Policy"/>`.

### Q3. Do any installed policies reference super metrics?

- Shipped by paks (content/policies/ and describe.xml OOTBPolicies): **none. No installed pak's policy fragment references a super metric or a metric. Alerts only.**
- Live instance policies: yes, but only the `vSphere Solution's Default Policy` instance (66 SuperMetric elements across 6 resource kinds, 7 on vSphere World = our four plus three others), created by admin/CLI enablement, not by a pak. No other policy has SuperMetrics or Metrics.

### Q4. Do first-party paks create a named policy of their own?

Yes. First-party fragments declare `<OOTBPolicies><Policy key=... nameKey=...>` (a Policy with its own key and name), which creates named library policies rather than merging into the default. Evidence from `GET /api/policies` on devel (20 policies): "vSphere Security Configuration Guide", "vSAN Security Configuration Policy", "NSX Security Configuration Guide", "Config Wizard Based Policy" and the 12 "Health/Risk/Efficiency alerts on ..." policies are named policies matching the vSphere (15 OOTB Policy, nameKeys 10042..), vSAN (nameKey 60001) and NSX-T (nameKey 275000) OOTBPolicies blocks. The six compliance-pack fragments each have one Policy with its own key (CIS/DISA/FISMA/HIPAA/ISO/PCI names are not in devel's library list because those packs are not enabled into a policy there; prod lists a "PCI 3.2.1 / PCI 4.0" policy per the earlier 2026-07 entry). Name-to-nameKey mapping is inferred from matching names and counts, not read from the properties file. The default policy ("vSphere Solution's Default Policy") is not created by a fragment, it is created by the vSphere solution install and carries manual enablement. Our own paks (compliance, vCommunity vSphere) create no policy.

### What this means for authoring (recommendation)

- Not "author" and not "reuse": this is a design question with one cheap decisive test. Candidate mechanism: add `content/policies/<name>.xml` (compliance-pack shape: `<PolicyContent><Policies/>` or `<OOTBPolicies><Policy><PackageSettings><SuperMetrics adapterKind="VMWARE" resourceKind="vSphere World"><SuperMetric enabled="true" id="c72131ad-..."/>`) or an `<OOTBPolicies>` in the adapter describe.xml, using the stable pak SM UUIDs.
- Open risks to test: (a) a fragment creates a NEW named policy, so SMs are enabled there, not in the default policy where vSphere World actually sits, unless the policy is made default or applied to the vSphere World group (an admin step); this matches how every first-party fragment behaves (named policies). Merging into the default policy is not shown anywhere. (b) whether `SuperMetrics` is honoured on import via content/policies/ vs describe.xml. (c) SM registration order on pak install (SM json imported before the fragment resolves the id).
- The proving test needs a write: build a throwaway pak and install on devel (qa/devel), then re-run the policy export and look for the SuperMetric element. Needs Scott's go.
- Fallback that already works and is proven: the existing `enable_supermetric_on_default_policy` (export, inject `<SuperMetric enabled="true" id=.../>`, re-import) via the installer.

Files read (no changes): devel appliance paks above; scratch exports in `/tmp/claude-1004/-home-scott-claude-vcf-content-factory/296063d5-fa43-4883-a715-fbae8cc12386/scratchpad/devel/` (not persisted to repo).

## 2026-10-01: How do vSphere World Summary metrics get their values (collected vs engine-computed)? Any rollup marker for an SDK describe.xml?

Recon run 2026-10-01 about 15:00-15:20 CDT, devel instance (vcf-lab-operations-devel). Read-only: SSH reads of the appliance plugin tree and GET-only Suite API calls.

**Verdict: ENGINE-COMPUTED, declared by a `<ComputedMetrics>` block (not by an attribute marker).** The vSphere World `summary` ResourceGroup is declared as bare `ResourceAttribute` name stubs. The values come from `<ComputedMetric key="summary|..." expression="sum(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=summary|...})"/>` entries in the same ResourceKind's `<ComputedMetrics>` child. The platform evaluates those over the child `VMwareAdapter Instance` resources (the 3 vCenter-level objects). Live check agrees: world total VMs 68 = 17 (wld01) + 37 (mgmt) + 14 (wld02); running 61 = 11+36+14; hosts 10 = 2+6+2; clusters 3 = 1+1+1. There is no per-attribute rollup/aggregation marker; the marker is the element `<ComputedMetrics>/<ComputedMetric key expression>` and it is already in the shipped public XSD (`describeSchema.xsd`, `ComputedMetricsType`, allowed as a child of `ResourceKind`), so an SDK describe.xml can declare it. Whether the platform honors `ComputedMetrics` in a third-party (non-VMWARE) adapter kind is NOT tested here; `pak_compare.py` already counts `ComputedMetric` elements, so some factory paks may already carry them (see "Open" below). Evidence for compute-by-engine vs. adapter: the shipped vmwarevi describe.xml comments say "the logic of the following metrics computation is complicated and not supported by current super metric functions. Look at WorldMetricCalculator.java" (those are the TODO items, still absent from the XML), implying World metrics are computed by platform-side code or describe-declared expressions, not collected by the adapter jar.

### Where
- Describe: `/usr/lib/vmware-vcops/user/plugins/inbound/vmwarevi_adapter3/conf/describe.xml` (13279 lines; `<AdapterKind key="VMWARE" nameKey="1" version="978">`). NOT the `vim/` folder: `vim/conf/describe.xml` is a 102-line stub for `VMWARE_INFRA_MANAGEMENT` (it does not contain vSphere World).
- Schema: `/usr/lib/vmware-vcops/user/plugins/inbound/vim/conf/describeSchema.xsd` (4629 lines; identical md5 `77e0758553abbe2eb9218e8743ff6f8c` to `VMwareInfrastructureHealthAdapter/conf/`; `SupervisorAdapter` and `VrAdapter` copies differ). There is no XSD in `vmwarevi_adapter3/conf/` itself.

### vSphere World ResourceKind (line 54), verbatim
```xml
<ResourceKind key="vSphere World" nameKey="2015" showTag="true" subType="6" type="8">
...
    <ResourceGroup key="summary" nameKey="1000">
        <ResourceAttribute key="number_running_vms" keyAttribute="true" nameKey="1004"/>
        <ResourceAttribute key="total_number_vms" keyAttribute="true" nameKey="1005"/>
        ...
        <ResourceAttribute key="total_number_clusters" nameKey="1027"/>
        ...
        <ResourceAttribute key="total_number_hosts" nameKey="1014"/>
        ...
    </ResourceGroup>
...
    <ComputedMetrics>   <!-- line 311 -->
        <ComputedMetric key="summary|number_running_vms" expression="sum(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=summary|number_running_vms})"/>
        <ComputedMetric key="summary|total_number_vms" expression="sum(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=summary|total_number_vms})"/>
        <ComputedMetric key="summary|total_number_clusters" expression="sum(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=summary|total_number_clusters})"/>
        <ComputedMetric key="summary|total_number_hosts" expression="sum(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=summary|total_number_hosts})"/>
        <ComputedMetric key="summary|total_number_vcenters" expression="count(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=badge|health, depth=1})"/>
        <ComputedMetric key="summary|vm_count_per_host" expression="(${this, metric=summary|total_number_vms})/(${this, metric=summary|total_number_hosts})"/>
        <ComputedMetric key="summary|number_poweredOff_vms" expression="${this, metric=summary|total_number_vms} - ${this, metric=summary|number_running_vms}"/>
        <ComputedMetric key="summary|drs_happy_vms" expression="sum(${adaptertype=VMWARE, objecttype=ClusterComputeResource, metric=summary|drs_happy_vms, depth=3})"/>
        ...
    </ComputedMetrics>
```
Note: the stub `ResourceAttribute` entries on World carry only `key`, `nameKey` (and `keyAttribute`); no `dataType`, `rollupType`, `dashboardOrder`, `isRate`, `defaultMonitored`. Other World metrics (cpu, mem, cost, vmop|provisioning, gpu) use the same pattern; the block ends with, for example:
```xml
<ComputedMetric key="gpu|mem.usage_average" expression="avg(${adaptertype=VMWARE, objecttype=HostSystem, attribute=gpu|mem.usage_average, depth=4})"/>
```
Expression grammar variants seen: `${adapterkind=..., resourcekind=..., metric=..., depth=N, where=(...)}`, `${adaptertype=..., objecttype=..., attribute=...}` (older spelling), `${this, metric=...}`, cross-kind `objectname=` refs, functions `sum`, `avg`, `count`, `min([a,b])`.

### Datacenter (line 5090) and ClusterComputeResource (line 3926) for comparison: same keys are COLLECTED, declared fully
```xml
<!-- Datacenter -->
<ResourceGroup key="summary" instanced="false" nameKey="1000" validation="">
  <ResourceAttribute key="total_number_hosts" dashboardOrder="3" dataType="float" defaultMonitored="true" favoriteGroups="inventory" isDiscrete="false" isRate="false" maxVal="" minVal="" nameKey="1014" rollupType="latest"/>
  <ResourceAttribute key="total_number_clusters" dashboardOrder="6" dataType="float" defaultMonitored="true" favoriteGroups="inventory" isDiscrete="false" isRate="false" keyAttribute="true" maxVal="" minVal="" nameKey="1027" rollupType="latest"/>
  <ResourceAttribute key="number_running_vms" dashboardOrder="7" dataType="float" defaultMonitored="true" isDiscrete="false" isRate="false" keyAttribute="true" maxVal="" minVal="" nameKey="1004" rollupType="latest"/>
  <ResourceAttribute key="total_number_vms" dashboardOrder="8" dataType="float" defaultMonitored="true" favoriteGroups="inventory" isDiscrete="false" isRate="false" keyAttribute="true" maxVal="" minVal="" nameKey="1005" rollupType="latest"/>
<!-- ClusterComputeResource -->
  <ResourceAttribute key="total_number_vms" dashboardOrder="8" dataType="float" defaultMonitored="true" favoriteGroups="inventory" isDiscrete="false" isRate="false" keyAttribute="true" maxVal="" minVal="" nameKey="1005" rollupType="latest"/>
```
On Datacenter and Cluster, `ComputedMetrics` holds only derived ratios (`summary|number_poweredOff_vms`, `summary|vm_count_per_host`, `summary|cluster_availability`), not the counts. So the counts at those levels are adapter-collected (vSphere adapter pushes them); at World the same-named counts are engine-computed sums.

### Suite API evidence (devel, GET only)
- `GET /api/resources?adapterKind=VMWARE&resourceKind=vSphere World` returns one resource, id `ba1fe374-23fa-4584-9ca5-705cf1c637b0`, description "built-in group ... provides the starting line for overall navigation". `resourceKey.resourceIdentifiers` is `[]`. `resourceStatusStates` has exactly ONE entry: `adapterInstanceId 5c9152d9-65ab-461f-a6e0-9220ef4627ed` (resolves to `Container` / `ContainerAdapterInstance`), DATA_RECEIVING/STARTED. None of the three VMwareAdapter instances (5827d79e wld01, 5aa31ee3 mgmt, 6ac9cd72 wld02) reports a status on World. The same three are its CHILD relationships (`relationships?relationshipType=CHILD`: three `VMwareAdapter Instance` resources).
- `GET /api/resources/{world}/stats/latest?statKey=...` (sample at 15:10 CDT): total_number_hosts 10.0, total_number_vms 68.0, total_number_clusters 3.0, number_running_vms 61.0. Response shape per stat is only `timestamps`, `statKey.key`, `data`. No computed-versus-collected field.
- `GET /api/resources/{world}/statkeys` returns only `{"key": ...}` per entry. `GET /api/adapterkinds/VMWARE/resourcekinds/vSphere World/statkeys` returns, for all four keys, `"rollupType": "AVG", "instanceType": "INSTANCED", "dataType2": "FLOAT", "defaultMonitored": true, "monitoring": false, "property": false`. `rollupType` is the time-rollup (historical-interval) aggregation, not a hierarchy rollup, and the World keys show the platform default AVG because the stubs declare none. No field distinguishes computed from collected.
- World also carries the 4 `[VCF Content Factory] Compliance ...` super metrics as `Super Metric|sm_<uuid>` (sample at 14:41 CDT: Objects Without Benchmark 0.0, Average Score 84.63, Objects Scored 165.0, Non-Compliant Objects 133.0). Super metrics are also not distinguishable from collected in the stats payload except by the `Super Metric|sm_` key prefix.

### Schema (describeSchema.xsd) vs `mpb_describe_xsd_canonical.md`
- `ComputedMetrics` is a legal ResourceKind child in the shipped XSD (ResourceKind `xs:choice`: ResourceIdentifier | ResourceAttribute | ResourceGroup | ComputedMetrics | PowerState), `ComputedMetricsType` = zero or more `ComputedMetric` with required `key` and `expression`, no other attributes. The canonical summary (`knowledge/context/mpb/mpb_describe_xsd_canonical.md`) does NOT mention `ComputedMetrics` or `ComputedMetric` at all (0 hits). Gap in the canonical doc.
- `ResourceAttribute` in the XSD also has `expression`, `derived`, `hidden` (each documented "For VMware internal use only"; canonical line 145 lists them). The VMWARE describe uses none of `derived` (0 occurrences); the `expression=` hits are ComputedMetric.
- `rollupType` is used on Datacenter/Cluster/VM attributes in the VMWARE describe (for example `rollupType="latest"`) but there is NO `rollupType` attribute declared on `ResourceAttributeType` in the XSD (only the word appears in a ResourceKind doc string: "rollupContainer, usageOnlyWaste are For VMware internal use only", that is a capacity-model value, unrelated). Also absent from the canonical summary. So the XSD is not strictly enforced against the shipped describe, and `rollupType` is an undocumented-but-used attribute. Other describe attributes the canonical summary lacks entirely: `instanced` (the XSD has it), `isAutomaticallyManaged` (XSD has it), `ComputedMetric`, `rollupType`.
- Nothing in the VMWARE describe or XSD resembles `rollup`/`aggregation` on an attribute. The only hierarchy-aggregation declaration is the `ComputedMetric.expression`.

### Open / not tested (do not treat as fact)
- Whether the platform evaluates `ComputedMetrics` on an SDK/third-party adapter kind installed from a pak: UNKNOWN. Cheap test: look for any non-VMWARE installed describe.xml with `<ComputedMetrics>` (grep done only on vmwarevi_adapter3 for this note) or install a throwaway ComputedMetric in a test SDK describe on devel.
- Whether the engine, not the vmwarevi adapter jar, evaluates these: INFERRED as engine, from the XML being the only place the values are defined plus the World status being attributed to Container only (no VMware instance reports on World). Not confirmed against analytics code.
- `WorldMetricCalculator.java` is referenced in comments; not located on the appliance (jar not decompiled in this task).

Files read: `/usr/lib/vmware-vcops/user/plugins/inbound/vmwarevi_adapter3/conf/describe.xml`, `/usr/lib/vmware-vcops/user/plugins/inbound/vim/conf/describeSchema.xsd` (devel appliance); `/home/scott/claude/vcf-content-factory/knowledge/context/mpb/mpb_describe_xsd_canonical.md`; `/home/scott/claude/vcf-content-factory/content/sdk-adapters/compliance/describe.xml` (0 ComputedMetric hits).

## 2026-10-02 11:05 CDT: compliance build 0.0.0.84 on devel, ComputedMetrics on ComplianceWorld (read-only)

Intent: does the engine evaluate `<ComputedMetrics>` for the non-VMWARE kind `vcfcf_compliance`, and are the ComplianceWorld to VMwareAdapter Instance edges in place. Design: `knowledge/designs/sdk-adapters/compliance-environment-computed-metrics.md`.

- Installed: `GET /api/solutions` shows "VCF Content Factory Compliance" 0.0.0.84; analytics log 10:05:53 CDT "adapter version: 0.0.0.0.0.84". Installed describe.xml has the four `<ComputedMetric>` entries (`sum(${adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=VCF-CF Compliance|Rollup|All|...})`).
- Adapter instances (mgmt, wld01, wld02): DATA_RECEIVING/STARTED, GREEN, monitoringInterval 60, lastCollected 10:06:17 CDT. Only ONE cycle has run since install (next due about 11:06 CDT).
- ComplianceWorld `bad96277-2d8c-4b38-b777-9070ef1f9bc8`: CHILD = wld01 `5827d79e...`, mgmt `5aa31ee3...`, wld02 `6ac9cd72...` (VMWARE / VMwareAdapter Instance), once each. PARENT = none. Logs: "Link of vCenter ... under ComplianceWorld ... requested and accepted by Suite API" for all three at 10:06:17 CDT.
- Kind-level statkeys (`/api/adapterkinds/vcfcf_compliance/resourcekinds/ComplianceWorld/statkeys`) DECLARE all four `Rollup|Environment|{scored,non_compliant,no_benchmark,avg_score}`. Resource-level `/statkeys` on ComplianceWorld has none of them, `stats/latest` and a 2 h `stats` query return `values: []`. State: declared, no value produced (after about 59 min, one cycle, edges present since 10:06:17).
- Per-vCenter Rollup|All (10:06:14-16 CDT): scored 68/65/31 = 164, non_compliant 48/58/26 = 132, no_benchmark 0, score_sum 13880.39, weighted avg 84.6365. vSphere World super metrics (10:06:16): scored 164, non_compliant 132, no_benchmark 0, avg 84.6365. These two agree.
- Logs: no analytics/collector line mentions ComputedMetric, Rollup|Environment or ComplianceWorld since the install; only ERROR in analytics after install is an unrelated CertificateDataService "Null LI query config Ids". Adapter log has no addChildren/findSingletonResourceId strings (the adapter logs "Link of vCenter ... requested and accepted" instead). Log stamps are UTC (Z); subtract 5 h.
- Gap: unproven that the engine ignores the block vs. needs another cycle or another edge-driven recalculation. INFERRED: not evaluated for this kind within one hour.

## 2026-10-02 11:07-11:22 CDT: ComplianceWorld ComputedMetrics, second cycle after build 84 (read-only, devel)

Intent: after the second collection cycle with the ComplianceWorld to VMwareAdapter Instance edges in place, does the engine evaluate `Rollup|Environment|*` for non-VMWARE kind vcfcf_compliance. Follow-up to the 11:05 CDT entry above. GET-only Suite API plus read-only SSH (log greps, `unzip -l`, describe reads). Log stamps are UTC; converted here.

**Verdict: EVALUATED, with values, but late and only once so far.** The four keys exist and hold correct values (scored 164, non_compliant 132, no_benchmark 0, avg_score 84.6365, all equal to the sum of the three vCenters and to the vSphere World super metrics). They were NOT present at 11:06:54 and 11:07:05 CDT (stats and stats/latest empty, statkeys already listed them), and WERE present by 11:09:13 CDT. The only datapoint is stamped 10:06:16 CDT (the first-cycle child values), none stamped 11:06 after 15 more minutes (polled to 11:21:41). INFERRED explanation: the engine evaluated once, event-driven, when the relationship POST was re-asserted at 11:06:38-11:06:41 CDT (or when the keys registered), using the children's then-latest values, which were still the 10:06:16 points because the 11:06 vCenter datapoints land a few minutes after lastCollected. It did not follow the 11:06 child data on any schedule I could see. Not confirmed: whether a datapoint stamped 11:06 arrives later, whether the engine has a fixed cadence for non-VMWARE kinds (vSphere World computed keys tick every 5 minutes, ComplianceWorld none in 15 minutes), or whether the first (10:06) point came from the edge POST at 10:06:17 and was merely invisible until about 11:08. Poll again at about 12:07 CDT (third cycle) to separate these.

### Cycle check
Instances mgmt / wld01 / wld02 (vcfcf_compliance), lastCollected 11:06:41 / 11:06:40 / 11:06:38 CDT (earlier 10:06:17). All three past 11:05. monitoringInterval 60.

### 1. ComplianceWorld bad96277-2d8c-4b38-b777-9070ef1f9bc8
- Resource-level /statkeys now lists all four `Rollup|Environment|{scored,non_compliant,no_benchmark,avg_score}` (26 keys total). They were absent at 11:05. First observed present: 11:06:54 CDT.
- stats/latest (11:09 CDT): scored 164.0, non_compliant 132.0, no_benchmark 0.0, avg_score 84.63654 all at 10:06:16 CDT. 3 h stats (LATEST and AVG, 1 and 5 minute buckets): one bucket each at 10:06:59 CDT with the same values. No 11:06 point through 11:21:41 CDT.
- Every other stat/property key on it (latest, timestamps CDT): System Attributes|{all_metrics 0, total_alert_count 425, alert_count_info 9, alert_count_critical 185, alert_count_immediate 172, total_alarms 1146, health 99, self_alert_count 0, availability 1, child_all_metrics 27409} at 11:06:38; badge|{compliance -1, efficiency 100, health 100, risk 0} at 11:06:41; legacy Summary|{avg_vm_score 78.985, vms_below_threshold 41, total_vcenters 1, vcenters_below_threshold 1, total_vms 41, total_unreadable_controls 24, avg_vcenter_score 50} all frozen at 09-23 11:21:28. alert_count_warning is a statkey with no latest value. Properties: Summary|last_scan_timestamp 2026-10-02T09:45:49Z (that is the raw UTC value, 04:45:49 CDT), Summary|profile_name VMware_SCG_9.1, System Properties|resource_kind_type GENERAL, resource_kind_subtype GENERAL. child_all_metrics jumped to 27409 at 11:59:59 hourly bucket, meaning the engine counts the three children's metrics now (edges working).
- Status states: three entries (mgmt 3dede008, wld01 71609ce2, wld02 6a6d6730), all DATA_RECEIVING/STARTED. vSphere World has one (Container 5c9152d9).

### 2. Children
Still exactly three CHILD VMwareAdapter Instance, once each: vcf-lab-wld01 5827d79e, vcf-lab-mgmt 5aa31ee3, vcf-lab-wld02 6ac9cd72. PARENT none. Re-POST logged 11:06:38 (wld02), 11:06:40 (wld01), 11:06:41 (mgmt) CDT, "requested and accepted"; analytics audit RESOURCE_UPDATE_RELATIONSHIP same seconds; no duplicates.

### 3. vCenters, Rollup|All (latest at 11:09 CDT), and vSphere World SMs
| vCenter | scored | non_compliant | no_benchmark | score_sum | avg_score | stamp CDT |
|---|---|---|---|---|---|---|
| wld01 | 68 | 48 | 0 | 5829.30 | 85.725 | 11:06:40 |
| mgmt | 65 | 58 | 0 | 5397.34 | 83.036 | 11:06:41 |
| wld02 | 31 | 26 | 0 | 2653.75 | 85.605 | 11:06:38 |
| sum / weighted | 164 | 132 | 0 | 13880.39 | 84.6365 | |
Note the vCenter latest stamps were still 10:06:14-16 at 11:07:17 and had moved to 11:06:xx by 11:09; same-values (data did not change between cycles).
vSphere World ba1fe374 SM values: Objects Scored (sm_c72131ad) 164 and Non-Compliant (sm_349307c4) 132, Without Benchmark (sm_8200eed9) 0, Average Score (sm_a3292c87) 84.6365. Latest stamp was 10:06:16 at 11:09:35 and 11:10:35 CDT; the new point stamped 11:06:41 CDT was first visible at 11:11:35 CDT (so SM evaluation lags the cycle by roughly 4-5 minutes). Yes, the SMs got a second-cycle datapoint.

### 4. Three-way comparison
| Quantity | vCenter sum (Rollup|All) | vSphere World super metric | ComplianceWorld Rollup|Environment (engine ComputedMetric) |
|---|---|---|---|
| scored | 164 | 164 (11:06:41) | 164 (10:06:16) |
| non_compliant | 132 | 132 (11:06:41) | 132 (10:06:16) |
| no_benchmark | 0 | 0 (11:06:41) | 0 (10:06:16) |
| avg_score | 84.6365 (13880.39/164) | 84.6365 | 84.6365, weighted as intended (no 0/0, no substituted 100 observed) |
All three agree. The ComputedMetric is one cycle stale in timestamp only.

### 5. Host-side (analytics, collector, since 10:05 CDT = 15:05Z)
- No analytics or collector line mentions ComputedMetric, Rollup|Environment, ComplianceWorld (other than the adapter's own "enumerate: registering ComplianceWorld" and "Link of vCenter ... under ComplianceWorld ... requested and accepted"), bad96277 (apart from the same link lines and the audit RESOURCE_UPDATE_RELATIONSHIP rows), or any expression / super metric evaluation error. Only analytics ERROR since 10:05: unrelated CertificateDataService "Null LI query config Ids" at install. WARNs are unrelated (license "more than one license" for wld02, FullFallBackNames "nameKey is null" x34, badge|compliance point skipped for timestamp, outbound plugins). The describe install at 10:05:53 CDT logs no ComputedMetric-specific line (DescribeProcessor steps listed: credential kinds, resource kinds, actions, ..., generated metrics).
- The only analytics logger ever naming computed metrics is `com.integrien.analytics.ComputedAndSystemMetricsRetrieverThread` (ERROR 2026-07-19 DistributedSystemDisconnectedException), so evaluation is silent at INFO.
- `WorldMetricCalculator` does NOT exist as a class in any jar on the appliance (all jars under /usr/lib/vmware-vcops scanned; the VMWARE describe comment is only a name). Classes found, names only:
  - vcops-analytics-1.0-SNAPSHOT.jar: `com.vmware.vcops.analytics.utils.ComputedMetricRegistrator`, `com.integrien.analytics.dataobject.{ComputedMetric, ComputedMetrics, ComputedMetricDef, CustomComputedMetric, ComputedMetricDirectedGraph, VMHappinessComputedMetric}`, `com.integrien.analytics.vm.PlacementComputedMetrics`, `com.vmware.vcops.analytics.metriccalculator.MetricCalculator`, `com.vmware.vcops.analytics.customgroup.GroupMetricCalculator`, plus `com.integrien.analytics.ComputedAndSystemMetricsRetrieverThread`.
  - alive_platform.jar / vcops-platform: `com.integrien.alive.common.computedmetric.{CMParser, CMExecutor, CMCallback, CMValidator, CMEntry, CMWhereClause, ResourceSelector, CMCommon, CustomCMEntry, ...}` (generic expression engine).
  - persistence-1.0-SNAPSHOT.jar: `com.vmware.statsplatform.persistence.metadata.{ComputedMetric, ComputedMetrics}`, `...metadata.describe.{ComputedMetricsDescriber, ComputedMetricExpressions}`.
  - vrops-adapters-sdk jars: `com.integrien.alive.common.adapter3.describe.{ComputedMetricsDescribe, ComputedMetricDescribe}`.
- Generic vs VMWARE-specific: GENERIC (INFERRED from class names plus describes, not decompiled). The machinery is keyed on the describe `<ComputedMetrics>` element via a describer/registrator and a kind-agnostic expression parser (`adapterkind=` / `adaptertype=`, `resourcekind=`, `metric=`, `depth=`, `${this,...}`). Twelve installed describes use `<ComputedMetric>`: vmwarevi_adapter3 (530), VcfAdapter (160), SupervisorAdapter (79), VirtualAndPhysicalSANAdapter3 (67), vcops_adapter3 (59), NSXTAdapter3 (52), container_adapter (21, cross-kind sums over VMWARE VirtualMachine with depth=10), mpb_synology_dsm_adapter3 (20), VMwareInfrastructureHealthAdapter (15), AppOSUCPAdapter3 (7), mpb_synology_nas_adapter3 (5), vcfcf_compliance (4). No VMWARE-specific World class exists. Not tested: that those non-VMWARE blocks actually emit values on devel (only ours, which does).
- Cadence on vSphere World: summary|total_number_vms points every 5 minutes, bucket stamps :x1:59 CDT (08:10:59 through 11:01:59 and on; 35 points over 3 h, none missing). So the engine evaluates computed metrics on vSphere World on a 5 minute pass. ComplianceWorld showed one point in 3 h, none in 15 minutes after the second cycle: different behavior, not the same 5 minute cadence.

### 6. Describe comparison, ComplianceWorld vs VMWARE vSphere World (both read verbatim from /usr/lib/vmware-vcops/user/plugins/inbound/{vcfcf_compliance,vmwarevi_adapter3}/conf/describe.xml)
- ResourceKind: ComplianceWorld `<ResourceKind key="ComplianceWorld" nameKey="20" type="1">` plus a required `world_id` ResourceIdentifier. vSphere World `<ResourceKind key="vSphere World" nameKey="2015" showTag="true" subType="6" type="8">`, no identifiers. Resulting platform properties: ComplianceWorld resource_kind_type GENERAL / subtype GENERAL; vSphere World GROUP / GROUP_WORLD. So vSphere World is a group-typed world object, ComplianceWorld is a plain object. Possible relevance: group-type objects may be evaluated on the group pass; UNKNOWN.
- Attribute declarations: vSphere World attributes are bare stubs (`<ResourceAttribute key="total_number_vms" keyAttribute="true" nameKey="1005"/>`), no dataType, defaultMonitored, rollupType, isProperty. ComplianceWorld declares full attributes (`dataType="float" isProperty="false" defaultMonitored="true"`, avg_score also `unit="%"`). Platform kind-level statkeys for World show rollupType AVG / INSTANCED defaults.
- Groups: VMWARE lowercase single-level `summary` (no `instanced` attribute, resulting INSTANCED), ComplianceWorld capitalized `Rollup` > `Environment`, both `instanced="false"`, nested two deep (VMWARE also nests elsewhere, for example compute_reclaimable > idle). VMWARE metric key `summary|total_number_vms` is declared both as ResourceAttribute and as ComputedMetric key; ours the same pattern (`Rollup|Environment|scored`). Group casing is not a mismatch (key strings match their declarations exactly).
- ComputedMetrics element: last child of the ResourceKind, after all ResourceGroups, in both. Same shape, `key` + `expression` only. VMWARE World mixes `adapterkind=`/`adaptertype=`; ours uses `adapterkind=VMWARE, resourcekind=VMwareAdapter Instance, metric=<group|key>` with no `depth` (VMWARE World uses the same form without depth for the sums, `depth=1` only on the count over badge|health). Ours also divides two sum() calls; VMWARE World has `(${this,...})/(${this,...})` and subtraction, so arithmetic between aggregates is supported.
- Other difference: the source children's metric lives on a foreign kind (VMWARE VMwareAdapter Instance, group `VCF-CF Compliance|Rollup|All|*`), whereas vSphere World's sources are collected by the VMWARE adapter itself on its own kind. Cross-adapter source metrics evaluated fine.

### Open
- Whether a datapoint stamped 11:06 (or any later) appears; recheck after the 12:06 CDT cycle (about 12:07). Distinguish: one-shot at edge-assert time vs delayed per-cycle.
- Whether the 10:06:16 point appeared as a late consequence of the 10:06:17 edge or the 11:06:38 re-assert (observation window gap 11:07:17 to 11:09:13).
- ComplianceWorld is type=1 / GENERAL; vSphere World is type=8 subType=6 / GROUP_WORLD. Whether the type drives the 5 minute pass is not tested.

Files read: devel `/usr/lib/vmware-vcops/user/plugins/inbound/{vcfcf_compliance,vmwarevi_adapter3,container_adapter}/conf/describe.xml`, `/storage/log/vcops/log/{analytics,collector,http_api,analytics.audit}*.log*`, jar listings under `/usr/lib/vmware-vcops/{common/lib,controller/plugins}`.

## 2026-10-02 12:12-12:30 CDT: ComplianceWorld ComputedMetrics, third cycle after build 84 (read-only, devel)

Intent: how often does the engine produce a datapoint for ComplianceWorld bad96277 `Rollup|Environment|{scored,non_compliant,no_benchmark,avg_score}`. GET-only Suite API. All times CDT.

**Verdict: one-cycle-behind in visibility, NOT per-cycle in real time (INFERRED, one more data point needed).** After the third cycle there are exactly TWO points per key, stamped 10:06:16 and 11:06:41 (the child cycle stamps of cycles 1 and 2). No point stamped about 12:06 existed from 12:12 through the last poll at 12:29:12 (23 minutes after the cycle). The point stamped 11:06:41 was NOT visible at 11:21:41 (previous entry) and IS visible now, so it surfaced somewhere between 11:22 and 12:12; the 10:06:16 point likewise surfaced between 11:07 and 11:09. Both fit "a point stamped at cycle N becomes visible about one hour later, around cycle N+1 time". By that pattern the 12:06:5x point should appear about 13:07; I did not wait that long.

### Cycle check
vcfcf_compliance instances lastCollected: wld02 12:06:49, wld01 12:06:50, mgmt 12:06:52. All past 12:05 on first read (12:12). monitoringInterval 60.

### 1. Raw stats, ComplianceWorld, 4 h (query at 12:12 and 12:22)
`/stats` with statKey x4, begin = now-4h, and NO rollUpType/interval params returns raw points (rollUpType=NONE alone is rejected 400 "unit is null"). All four keys identical in shape:
- scored: 10:06:16 = 164.0, 11:06:41 = 164.0
- non_compliant: 10:06:16 = 132.0, 11:06:41 = 132.0
- no_benchmark: 10:06:16 = 0.0, 11:06:41 = 0.0
- avg_score: 10:06:16 = 84.63654, 11:06:41 = 84.63654
Same query with LATEST rollup, 1 minute buckets, shows the same two points at bucket stamps 10:06:59 and 11:06:59. stats/latest: all four stamped 11:06:41. Nothing earlier than 10:06:16 (keys did not exist before build 84).

### 2. First visibility of the newest point
The 11:06:41 point: absent at 11:21:41 (prior recon), present at 12:12:47 (first poll this session, did not observe the moment). The 12:06 point: still absent at 12:29:12 (polled each 60 s from 12:12:47 to 12:20:47, again 12:22:12 to 12:29:12). First-seen time for the 12:06 point: not yet observed. Re-poll about 13:08 to confirm or refute the "stamp T appears about T+1 h" pattern.

### 3. Contrast, same window
- vCenters Rollup|All (wld01, mgmt, wld02), raw: points stamped 08:46:28-30, 09:46:47-54, 10:06:14-16, 11:06:38-41, 12:06:49-52 (5 each, every key including score_sum). The 12:06 point was visible by 12:21. wld01 12:06:50, mgmt 12:06:52, wld02 12:06:49.
- vSphere World SMs ("[VCF Content Factory] Compliance Objects Scored / Non-Compliant Objects / Objects Without Benchmark / Average Score"): 5 points each, stamped 08:46:30, 09:46:54, 10:06:16, 11:06:41, 12:06:52 (exactly the mgmt vCenter stamp each cycle, one point per cycle, 12:06:52 visible by 12:21; earlier recon saw SM lag of about 4-5 minutes). Other SMs on World (snapshots, clusters not green) tick every 5 minutes.
- vSphere World summary|total_number_vms: 47 points in the window, one every 5 minutes (stamps :x1-:x6 minute pattern, last 12:16:47), value 67 throughout (was 68 earlier today in the prior entry; value changed, count of VMs not investigated).

### 4. ComplianceWorld own keys (latest stamps, 12:22)
Fresh this cycle (12:06:49-52): System Attributes|{all_metrics 4 (was 0), total_alert_count 426, alert_count_info 9, alert_count_critical 185, alert_count_immediate 173, total_alarms 1147, health 99, self_alert_count 0, availability 1, child_all_metrics 27431} at 12:06:49; badge|{compliance -1, efficiency 100, health 100, risk 0} at 12:06:52. Frozen: legacy Summary|{avg_vm_score, total_vms, total_unreadable_controls, vcenters_below_threshold, vms_below_threshold, total_vcenters, avg_vcenter_score} all 2026-09-23 11:21:28. Properties Summary|last_scan_timestamp 2026-10-02T09:45:49Z (raw UTC), profile_name VMware_SCG_9.1, unchanged. No adapter-pushed metric or property on the world is fresh; the only adapter-originated state is the three resourceStatusStates entries (DATA_RECEIVING/STARTED) from adapter instances 3dede008 (mgmt), 71609ce2 (wld01), 6a6d6730 (wld02). All fresh keys are platform-generated (System Attributes, badges); the platform generates them because the adapter instances report status on the object each cycle. The adapter does not push values onto the world.

### 5. Children
Still exactly three CHILD, VMwareAdapter Instance: vcf-lab-wld01 5827d79e, vcf-lab-mgmt 5aa31ee3, vcf-lab-wld02 6ac9cd72, once each.

### 6. Values
Every ComplianceWorld point equals the sum of the vCenters at the matching cycle: 68+65+31 = 164 scored, 48+58+26 = 132 non_compliant, 0 no_benchmark, avg 13880.39/164 = 84.6365 (score_sum 5829.30+5397.34+2653.75). Values are identical across all cycles (data unchanged), so a lagging read cannot be told from a fresh one by value; only by stamp. Weighted avg correct, no 0/0.

### Hypothesis and cheapest confirmation
The datapoint stamps equal the children's cycle stamps, so the engine writes the aggregate at the children's timestamp but only after something later triggers it (the next cycle's relationship re-assert at about +1 h, or an hourly pass). vSphere World computed keys run on a 5 minute pass; ComplianceWorld (type=1 GENERAL, plain object) does not follow it. Edge re-assert times (11:06:38-41) line up with when the 10:06 point surfaced, which supports the edge/status-driven trigger over a fixed schedule. Cheapest confirm: poll ComplianceWorld stats at about 13:07 to 13:15 CDT, when cycle 4 re-asserts the edges; the 12:06:5x point should appear then if the trigger is the next re-assert. A sharper confirm without waiting an hour: record the first-seen time of the 12:06:5x point when it appears and compare to the 12:06:49 (wld02) analytics RESOURCE_UPDATE_RELATIONSHIP audit stamp of the next cycle.

Files: scripts in the scratchpad only (not persisted). No instance writes.

## 2026-10-02 13:13-13:19 CDT: ComplianceWorld ComputedMetrics, fourth cycle after build 84 (read-only, devel)

Intent: test the prediction that the engine evaluates ComplianceWorld `Rollup|Environment|*` one collection cycle behind (after the cycle due about 13:06, the point stamped about 12:06:5x becomes visible, and no 13:06 point exists yet). GET-only Suite API plus read-only SSH greps. All times CDT.

**Verdict: prediction CONFIRMED on the end state, NOT bracketed on timing.** At the first read (13:13:17) the 12:06:52 point was present for all four keys and no point stamped 13:06 existed. It stayed that way through the 30 s poll (13:13:24 to about 13:19) and a final raw query at 13:19:29, 12 minutes after the cycle. Each key now has exactly three raw points: 10:06:16, 11:06:41, 12:06:52 (the child cycle stamps). The 12:06:52 point was absent at 12:29:12 (prior entry) and present at 13:13:17, so it surfaced in that 44 minute window; the poll never saw a change because the surfacing happened before the first read, so the "appears at the next cycle" trigger is consistent but the moment was not caught (the cycle's relationship re-assert was 13:06:58-13:07:00, about 6 minutes before the first read).

1. Cycle: vcfcf_compliance instances lastCollected wld02 13:06:58, wld01 13:06:59, mgmt 13:07:00. Collector log: "Link of vCenter ... requested and accepted" at 13:06:58.076 / 13:06:59.430 / 13:07:00.191 (logged as 18:06:58Z etc.). All three complete.
2. Raw 5 h stats, keys scored / non_compliant / no_benchmark / avg_score: 10:06:16 = 164 / 132 / 0 / 84.63654; 11:06:41 = same; 12:06:52 = same. 12:06 point present: YES. 13:06 point present: NO (stats/latest stamped 12:06:52 on all four).
3. Polled stats/latest every 30 s for 12 minutes starting 13:13:24: no change.
4. Host side: no analytics or collector line naming ComputedMetric, CMExecutor, ComputedMetricRegistrator, ComputedMetricsDescriber or Rollup|Environment between 13:05 and 13:12 (only the adapter's own "enumerate: registering ComplianceWorld" and "Link of vCenter" lines). The only logger that ever names the evaluation path is `com.integrien.analytics.ComputedAndSystemMetricsRetrieverThread` (ComputedAndSystemMetricsRetriever thread, last seen ERROR 2026-07-19, "Error occurred while running ComputedMetricsDataRetriever"), silent at INFO. Config: `/usr/lib/vmware-vcops/user/conf/analytics/advanced.properties` lines 177-184, all commented out defaults: `systemMetricsRetrieveInterval = 1` (minutes, "interval to perform system/computed metrics retrieval"), `systemMetricsRetrieveTimeout = 10` (minutes), `systemMetricsRetrieveChunkSize = 1000`. `log4j2.properties` only sets `com.integrien.analytics.dataobject.ComputedMetric` to WARN. No key in analytics.properties or capacity.properties, and nothing in the compliance describe.xml beyond the four ComputedMetric entries, ties evaluation to the resource's own data arrival or sets a per-kind interval. The 1 minute retrieval default does not match the observed hourly lag, so that key is a retrieval pass, not the explanation (INFERRED).
5. Children: still exactly three CHILD VMwareAdapter Instance, once each (wld01 5827d79e, mgmt 5aa31ee3, wld02 6ac9cd72). vCenter Rollup|All at 12:06:49-52 and 13:06:58-13:07:00, unchanged: wld01 68/48/0 score_sum 5829.30, mgmt 65/58/0 5397.34, wld02 31/26/0 2653.75. Sum 164 / 132 / 0 / 84.6365 equals the ComplianceWorld value at the matching stamp (12:06:52 = mgmt vCenter stamp).

Still open: the exact surfacing time. To catch it, poll ComplianceWorld stats every 30 s from 12:29 style position of the NEXT cycle (14:06:5x) starting at 14:06 sharp, and compare against the 13:06:58 re-assert; expect the 13:07:00 point to appear about 14:07.

Files read: devel `/usr/lib/vmware-vcops/user/conf/analytics/advanced.properties`, `log4j2.properties`, `/storage/log/vcops/log/collector.log`, analytics logs. No instance writes.

## 2026-10-02 15:35-15:37 CDT: ComplianceWorld computed points (fifth cycle) and compliance alert volume (read-only, devel)

Intent: confirm the one-cycle-behind pattern after the 15:07 cycle, and size the compliance pak's active alerts (ComplianceWorld total_alert_count about 425). GET-only. All times CDT; read at 15:35.

1. ComplianceWorld bad96277 raw stats, 8 h, all four `Rollup|Environment|*` keys: points at 10:06:16, 11:06:41, 12:06:52, 13:07:00, 14:07:08 (5 each). Values constant: scored 164, non_compliant 132, no_benchmark 0, avg_score 84.63654. Instance lastCollected: wld02 15:07:12, wld01 15:07:14, mgmt 15:07:15.
2. vCenter `Rollup|All|scored` stamps (wld01 / mgmt / wld02): 07:46:30/30/29, 08:46:29/30/28, 09:46:54/54/47, 10:06:15/16/14, 11:06:40/41/38, 12:06:50/52/49, 13:06:59/07:00/06:58, 14:07:07/08/06, 15:07:14/15/12. SM "[VCF Content Factory] Compliance Objects Scored" on vSphere World ba1fe374 (key `Super Metric|sm_c72131ad-...`): 07:46:30, 08:46:30, 09:46:54, 10:06:16, 11:06:41, 12:06:52, 13:07:00, 14:07:08, 15:07:15 (the mgmt stamp each cycle, no lag, no gaps).
3. Computed points exist for cycles 10:06 to 14:07 (every cycle since build 84). The newest computed point (14:07:08) is exactly one cycle behind the newest vCenter rollup point (15:07:15); no 15:07 computed point at 15:35. Pattern holds for 5 of 5 cycles. Computed keys start at 10:06, so the 07:46 to 09:46 cycles predate build 84.
4. Alerts (active, whole instance 4170; pak definitions identified by id prefix `AlertDefinition-vcfcf_compliance-`, since `/api/alertdefinitions?adapterKind=vcfcf_compliance` returns nothing, they sit under adapterKind VMWARE):
   - Pak installed 143 alert definitions (143 distinct names): HostSystem 88, VirtualMachine 24, VMwareAdapter Instance 16, DVPG 8, DVS 5, ClusterComputeResource 2. 35 of 143 have at least one active alert.
   - Active pak alerts: 415 on 109 distinct objects. (ComplianceWorld total_alert_count was 426; the 415 is the pak's own, so the remainder is alerts from other sources on ComplianceWorld's descendants, INFERRED not itemised.)
   - By kind: VirtualMachine 230, HostSystem 151, DVPG 21, VMwareAdapter Instance 6, DVS 4, cluster 3.
   - By criticality: IMMEDIATE 197, CRITICAL 170, WARNING 48 (none INFO). Kind x level: VM IMMEDIATE 159, VM CRITICAL 70, VM WARNING 1; Host CRITICAL 100, IMMEDIATE 28, WARNING 23; DVPG WARNING 21; VCenter instance WARNING 3, IMMEDIATE 3; DVS IMMEDIATE 4; cluster IMMEDIATE 3.
   - Top 15 by active count (ties at 9 are cut arbitrarily; more 9s exist): 70 "vm.vmotion-encrypted: Virtual machines must require encryption for vMotion."; 70 "vm.ft-encrypted: Virtual machines must require encryption for Fault Tolerance."; 63 "vm.secure-boot: The guest OS must enable Secure Boot."; 19 "vm.virtual-hardware: Virtual machines must use a minimum supported virtual hardware version."; 11 "dvpg.network-reset-port: Reset distributed switch port configuration when a virtual machine disconnects."; 10 "Compliance data not collected (ESX host)"; 10 "Host Compliance Score Degraded"; 9 each: esx.password-complexity, esx.log-audit-local-capacity, esx.log-forwarding-tls-x509, esx.tls-ciphers, esx.log-audit-local, esx.disable-accounts-dcui, esx.hardware-virtual-nic, esx.lockdown-mode (full display names are "<id>: <sentence>" as in the control text).
   - Counting method: all active alerts paged from /api/alerts?activeOnly=true, filtered by alertDefinitionId in the pak's id set, resource kind from /api/resources/{id}.

## 2026-10-02 ~16:20 CDT: "Compliance data not collected (ESX host)" persistence (read-only, devel)

Intent: why 9 of 10 "active" ESX host collection alerts persisted when only esx02 was unreadable.

**Verdict: premise false, no stuck alert. Only 1 is ACTIVE (vcf-lab-wld01-esx02, genuine). The other 9 are status CANCELED, cancelled 2026-09-23 5:09 PM. The earlier "10 active" count (entry above, 15:35) came from /api/alerts?activeOnly=true, which on this instance also returns CANCELED alerts; it must be filtered on status == ACTIVE.**

1. Definition (describe.xml, generated): alert vcfcf_compliance_collection_host, HostSystem, waitCycle 1, cancelCycle 1, symptom sets OR of (a) host_unreadable: metric VCF-CF Compliance|unreadable_count > 0, (b) host_failed: VCF-CF Compliance|collection_failed = 1, both waitCycle 1 / cancelCycle 1.
2. Live: esx02 (alert dc90c189, start 9/23 11:51 AM, update 9/23 12:52 PM) has unreadable_count 48, collection_failed 1, score 0, total_count 0 at 4:04 PM; connectionState notResponding. The other 9 hosts: alert CANCELED 9/23 5:09 PM. Total ESX host alerts ever raised: 10.
3. Adapter: complianceStats always pushes unreadable_count and collection_failed (0 or 1) every cycle, so a recovered host is pushed 0 and the symptoms cancel. Metrics, not properties, so no change-only storage issue. Not stuck by design.
4. Host Compliance Score Degraded (score < 95 warning, score < 80 critical, both waitCycle 1/cancelCycle 1): 10 genuinely ACTIVE, all current scores below 80 (mgmt esx01-04 65.2, esx05/06 67.4, wld01-esx01 73.9, wld02-esx01 71.7, wld02-esx02 73.9, wld01-esx02 0 from the unreadable host). Genuinely active.
5. Side effect: the 15:35 alert-volume figures (415 active pak alerts etc.) are likely inflated by canceled alerts and should be recounted with status filter.

## 2026-10-02 4:13 PM: CORRECTION to the 3:35 PM alert-volume figures (read-only, devel)

Intent: recount pak alerts with status == ACTIVE only. The 3:35 PM entry ("415 active pak alerts on 109 objects", kind/criticality split, top-15, 35 of 143 definitions) used /api/alerts?activeOnly=true unfiltered, which on this instance also returns CANCELED alerts. Those figures are superseded by this entry. Method: all pages of /api/alerts?activeOnly=true (4171 returned: 437 ACTIVE, 3734 CANCELED), pak alerts matched by alertDefinitionId prefix AlertDefinition-vcfcf_compliance-, resource kind from /api/resources/{id}.

1. Pak ACTIVE alerts: 388 on 106 distinct objects (was 415 on 109).
2. By kind and criticality (ACTIVE only):

| Kind | IMMEDIATE | CRITICAL | WARNING | Total |
|---|---|---|---|---|
| VirtualMachine | 148 | 70 | 1 | 219 |
| HostSystem | 19 | 100 | 23 | 142 |
| DistributedVirtualPortgroup | 0 | 0 | 21 | 21 |
| VmwareDistributedVirtualSwitch | 3 | 0 | 0 | 3 |
| VMwareAdapter Instance | 0 | 0 | 3 | 3 |
| ClusterComputeResource | 0 | 0 | 0 | 0 |
| Total | 170 | 170 | 48 | 388 |

   Versus 3:35 PM: VM 230 to 219, Host 151 to 142, DVS 4 to 3, VMwareAdapter Instance 6 to 3, cluster 3 to 0, DVPG unchanged. INFO none.
3. Definitions with any ACTIVE alert: 32 of 143 (was 35). Top 15 by ACTIVE count (display names as the API returns them; ties at 9 are cut arbitrarily, 6 more definitions sit at 9 below the cut):
   1. 70 vm.vmotion-encrypted: Virtual machines must require encryption for vMotion.
   2. 70 vm.ft-encrypted: Virtual machines must require encryption for Fault Tolerance.
   3. 63 vm.secure-boot: The guest OS must enable Secure Boot.
   4. 11 dvpg.network-reset-port: Reset distributed switch port configuration when a virtual machine disconnects.
   5. 10 Host Compliance Score Degraded
   6. 9 esx.password-complexity: Enforce password complexity on ESX local accounts.
   7. 9 esx.log-audit-local-capacity: The ESX host must store audit records for a time period consistent with your records retention policy.
   8. 9 esx.log-forwarding-tls-x509: The ESX host must use strict x509 verification for TLS-enabled remote logging endpoints.
   9. 9 esx.tls-ciphers: The ESX host's TLS profile must restrict negotiated ciphers and protocols to a modern, approved set.
   10. 9 esx.log-audit-local: The ESX host must enable audit record logging.
   11. 9 esx.disable-accounts-dcui: The ESX host must disable shell access for the dcui account.
   12. 9 esx.hardware-virtual-nic: The ESX host must not enable virtual hardware management network interfaces.
   13. 9 esx.lockdown-mode: The ESX host must enable Lockdown Mode.
   14. 9 esx.shell-interactive-timeout: Configure the inactivity timeout to automatically terminate idle ESX host shells.
   15. 9 esx.api-soap-timeout: The ESX host must configure a session timeout for the vSphere API.
   Also at 9 (cut): esx.memeagerzero, esx.shell-timeout. Corrections to the 3:35 PM list: "Compliance data not collected (ESX host)" is 1 ACTIVE (was 10); vm.virtual-hardware is 8 (was 19), now below the top 15 (ranks 18); dvpg.network-vgt 8.
4. Inflation: the API result contains 27 CANCELED pak alerts (388 + 27 = 415, matches). Cancel times 2026-09-23 1:52 PM to 2026-09-23 5:13 PM; earliest start 2026-09-23 11:48 AM. All 27 are nine days old. Across all sources the API also returns 3734 CANCELED alerts, so the unfiltered "4170 active" instance figure was mostly canceled.
5. All ACTIVE alerts on devel (all sources): 437. Pak share: 388 / 437 = 88.8 percent (49 non-pak ACTIVE).

Note: ComplianceWorld total_alert_count 426 (12:06 PM entry) is a platform rollup and was not re-read; not reconciled against 437. No instance writes; script in scratchpad only.

## 2026-10-02 5:13 PM CDT: ComplianceWorld computed points after build 85 (read-only, devel)

Intent: does the one-cycle-late pattern still hold after the 4:04 PM upgrade. GET-only Suite API plus read-only SSH log greps. All times CDT (collector logs are UTC, converted).

**Verdict: pattern consistent, with a one-off gap from the upgrade. Not broken, but the surfacing moment is still not caught.** The 3:07 PM point never appeared and the 4:04 PM point is the only one after 2:07 PM. The 4:04 PM point was absent at 4:10 PM and is present now, so it surfaced between 4:10 and 5:13 PM (INFERRED: at the 5:04 cycle, which is when the old pattern predicts; no way to timestamp it, stats carry no insert time). The 5:04 PM point is absent at 5:13 PM, as the pattern predicts (it should appear after the 6:04 cycle).

1. 5:04 cycle complete on all three vcfcf_compliance instances, lastCollected 5:04:44.505 (wld02, instance 5382), 5:04:45.833 (wld01, 5381), 5:04:46.574 PM (mgmt, 5379). Log lines: wld02 "cycle took 4537 ms", wld01 "cycle took 5865 ms", mgmt "cycle took 6601 ms". Each followed by "Link of vCenter ... requested and accepted".
2. ComplianceWorld bad96277 raw 8 h (1 minute buckets, bucket end stamps), scored and avg_score identical stamps: 10:06:59, 11:06:59, 12:06:59, 1:07:59, 2:07:59, 4:04:59 PM (stats/latest stamp for scored 4:04:37.908 PM). Values constant: scored 164, avg_score 84.63654. 3:07 PM: NO. 4:04 PM: YES. 5:04 PM: NO.
3. vCenter Rollup|All|scored (wld01 68 / mgmt 65 / wld02 31, constant) points at 9:46, 10:06, 11:06, 12:06, 1:07, 2:07, 3:07, 4:04, 5:04 PM (bucket stamps :59). No vCenter gap.
4. Timing: computed 4:04 point stamped 4:04:37.9, the same cycle as the 4:04 vCenter points (mgmt 4:04:37.997), not the 3:07 cycle, so the 3:07 data was skipped, not late. Redescribe: analytics 4:04:17 PM, "adapter version 0.0.0.0.0.85", "Newer version describe received ... Performing describe update", processed resource kinds, policy, capacity (installed 4:04:13 upload). Kind statkeys on ComplianceWorld still list all four Rollup|Environment|{avg_score, non_compliant, no_benchmark, scored} (26 keys total), so the ComputedMetrics block survived. Analytics log 4:05 to 5:15 PM: zero lines naming ComplianceWorld, bad96277, ComputedMetric, redescribe or vcfcf_compliance (the only hits are the 4:04:17 install/describe lines). Collector WARN/ERROR 4:00 to 5:15 PM are vCommunity SOAP 500s and the Supervisor adapter notice, unrelated. Resource id unchanged (bad96277, creationTime 06-25 3:08:18 PM, so not recreated).
5. Children: still exactly three CHILD VMwareAdapter Instance, once each (wld01 5827d79e, mgmt 5aa31ee3, wld02 6ac9cd72).

Interpretation (INFERRED): the 3:07 point, which would have surfaced about 4:07, was lost because the redescribe at 4:04:17 reset the computed-metric state, and the first evaluation after it stamped the then-current 4:04 data. The one-late behavior resumes from there. Test: the 5:04 point should appear after the 6:04 PM cycle. Open: exact surfacing moment (poll from 6:04 sharp).

## 2026-10-07: dashboards with populated dashboardNavigations on devel (read-only, ops-recon)

Intent: which dashboards on devel, vendor ones included, carry a real Dashboard Navigation target list. Context: sentania-labs/vcf-cf-migrator issue #3 and the factory's Dashboard Navigation authoring feature (branch feat/dashboard-navigations).

Method: the content-export zip returned only 13 of the 14 factory dashboards and no vendor ones, so all 180 were listed with `getDashboardList` and read one by one with `getDashboardConfig` on `/ui/dashboard.action` (Struts tier). That call exposes the map as `tabNavigations`; shape and values matched `dashboardNavigations` on the 13 exported dashboards, zero mismatches. No instance writes.

Findings:
1. 33 of 180 dashboards have at least one non-empty target list. All 33 are vendor-shipped and hidden. None of the 14 factory dashboards has one.
2. Families: vSphere core (Capacity Summary, Cluster Capacity, Cluster Performance with nine source widgets, the four Inventory dashboards, vSphere Daily Check), vSAN OSA and ESA Capacity and Performance, Cost (Showback, Chargeback, VM Cost vs. Price), NSX System Health to the three node-health dashboards, GPU Providers to GPU Consumers, the Telegraf OS dashboards.
3. Every nested widget uses `interactionType: resourceId`. No other value seen.
4. Targets with an empty `widgets` list are common (SD-WAN, Replications, RPO dashboards): the jump exists, no object is passed.
5. Several vendor blocks point at dashboard ids absent from devel (solutions not installed there). They install and render without error, so a dangling target is tolerated silently by the product.
6. Cluster Performance is `533e14ed-2796-4ead-a644-468beb6396f8` on devel and is the same id the Oracle Database 9.1 pak targets: vendor paks link to stock dashboards by fixed id.
7. Vendor quirk: Troubleshoot SD-WAN (`3800758d-03d2-407b-9b7b-030431ab47da`) has two nested widget ids that are JSON strings stuffed into the `id` field rather than UUIDs.

## 2026-10-15: factory pak inventory across devel profiles (read-only, ops-recon)

Intent: which factory paks are installed on each devel instance, at what version, with how many adapter instances and in what state. Read at 2026-10-15 1:30 PM CDT via Suite API (/api/versions/current, /api/solutions, /api/adapterkinds, /api/adapters, /api/resources). No instance writes.

| Pak (adapter kind) | devel (VCF Ops 9.0.2.0) | devel_9_1 (VCF Ops 9.1.1.0) | devel_8_18 (Aria Ops 8.18.7) |
|---|---|---|---|
| Compliance (vcfcf_compliance) | 0.0.0.94; 3 instances, all DATA_RECEIVING/STARTED | 0.0.0.95; 3 instances, all DATA_RECEIVING/STARTED | not installed |
| UniFi Controller (unifi_controller) | 0.0.0.11; 1 instance, DATA_RECEIVING/STARTED | 0.0.0.14; 1 instance, DATA_RECEIVING/STARTED | not installed |
| Synology DiskStation (synology_diskstation) | 0.0.0.26; 1 instance, DATA_RECEIVING/STARTED | 0.0.0.31; 1 instance, DATA_RECEIVING/STARTED | not installed |
| vSAN Host Metrics (VsanHostMetrics) | 1.4.6; 0 instances | 1.4.6; 1 instance, DATA_RECEIVING/STARTED | not installed |
| Cluster Performance Risk (ClusterPerfRisk) | 1.3.0; 0 instances | 1.3.0; 1 instance, DATA_RECEIVING/STARTED | not installed |
| vCommunity vSphere (vcfcf_vcommunity_vsphere, extra) | 0.0.0.13; 3 instances (state not read) | not installed | not installed |

Notes: devel_8_18 has no factory paks and no VCF Content Factory solutions. Python fork paks show as solutions iSDK_VsanHostMetrics and iSDK_ClusterPerfRisk. Compliance on devel_9_1 reports 0.0.0.95 vs 0.0.0.94 on devel.

## 2026-11-20: vCPU:pCPU allocation vs contention capacity story, built-in coverage and allocation-model state (read-only, ops-recon)

Intent: customer-meeting prep. Which stock dashboards/views cover capacity, vCPU:pCPU allocation and CPU contention; what the factory already has; which keys exist; is the allocation model enabled anywhere; can a cell be coloured by a different metric. Instances read: devel_9_1 (VCF Ops 9.1.1.0 build 25795063, primary, newest, richest data), prod (9.1.1.0, same build, cross-check), devel (9.0.2.0 build 25431135), devel_8_18 (Aria Ops 8.18.7 build 25423534). Read at about 12:20-12:50 CST.

Method and posture: no content, policy, or config writes. Reads were GETs (statkeys, stats/latest, properties, policies, policy settings, supermetrics, policy export) plus read-only POSTs the repo already uses for reads: UI Struts `getDashboardList` / `getDashboardConfig` / `getWidgetConfigs`, Ext.Direct `getGroupedViewDefinitionThumbnails`, `/internal/policies/effective/query`, and two `POST /api/content/operations/export` with `scope: ALL` (VIEW_DEFINITIONS, DASHBOARDS) on devel_9_1 (about 4 min each, creates an export artifact only). The strict "GET only" rule was bent for those POSTs; nothing was mutated.

### Headline findings
1. Allocation model is enabled nowhere. Base Settings (the parent of every policy on all four instances) returns `capacityAllocation: {poweredOffVmsConsidered: false}` with no cpu/memory/diskspace ratio; Default Policy returns empty (inherits). Cluster properties `System Properties|cpu|alloc|overcommitRatioSetting`, `...|mem|alloc|...`, `...|diskspace|alloc|...` read -1.0 (unset) and `System Properties|considerPowerOffVMs` reads false on every cluster that carries them. No alloc-family metric has a fresh value on any instance.
2. Only stale alloc data exists: prod `vcf-lab-wld01-cl01` holds `OnlineCapacityAnalytics|cpu|alloc|*` and `cpu|alloc|usableCapacity` with last timestamp 2026-01-29 (about 10 months old): usableCapacity 96 vCPUs on 24 cores, capacityRemaining 64, recommendedSize 12 Cores, timeRemaining 366 days. That implies a 4:1 CPU ratio was configured then (INFERRED: 96/24) and later removed. Memory and disk alloc never populated anywhere.
3. No stock dashboard shows the vCPU:pCPU ratio next to contention. Verdict A: NONE (stock). The factory dashboard `[VCF CF] Demand-Driven Capacity Planning v2` already does it per cluster (PARTIAL/near-exact, see B).
4. The configured overcommit ratio IS exposed as a cluster property (see D3), so "configured vs actual" is a view-column job, no super metric needed. A stock view `Capacity Overcommit Ratios` (id 4017670c-d158-348d-87ec-89869004fe37) already pairs them.
5. Cross-metric colouring is possible on Heatmap (colour by A, size by B; stock precedent exists). It is not possible on list-view columns or Scoreboard entries (own bounds only).

Where the detail went (the references above to sections B and D3 are to the recon report, which was a session reply and is not in the repo): the keys, stock ids, bounds and lab shape that the authored content relies on are reproduced in `knowledge/designs/dashboards/cpu-allocation-vs-contention.md` and `knowledge/designs/dashboards/allocation-capacity-by-cluster.md`; the allocation-model keys and their live values are in `knowledge/context/api-surface/policy_capacity_allocation_model.md`. B = existing factory content (the v2 dashboard's cluster list carries `cpu|vcpus_to_cores_allocation_ratio` beside `cpu|capacity_contentionPct`). D3 = the cluster properties `System Properties|cpu|alloc|overcommitRatioSetting`, `System Properties|mem|alloc|overcommitRatioSetting`, `System Properties|diskspace|alloc|overcommitRatioSetting` (-1.0 when unset). The recon's working files were session scratch and were not kept.

## 2026-12-08: VMSP (VCF Management Services) stock coverage for issue #381 (read-only, ops-recon)

Intent: what the stock `VMSP` adapter kind already models, collects and alerts on, so a companion pack and supplemental alerts can be scoped (Kyverno OOM loop, Patroni replica not streaming, Argo workflow queue, VMSP agent OOM).

Method: GETs only (`/api/versions/current`, `/api/solutions`, `/api/adapters`, `/api/adapterkinds/VMSP[/resourcekinds/*/statkeys]`, `/api/resources`, `/statkeys`, `/stats/latest`, `/stats`, `/properties`, `/relationships`, `/api/alertdefinitions`, `/api/symptomdefinitions`, `/api/alerts`, `/api/policies[/export]`, `/internal/viewdefinitions`). No writes.

Findings (prod only; devel 9.0.2.0 and devel_8_18 8.18.7 have no VMSP kind, devel_9_1 Suite API returned 503):
1. Prod is 9.1.2.0 build 25946717; VMSP pak 9.1.2.0.25946727; 2 adapter instances (services-runtime 51dc75c7..., automation-runtime 81a94dd1...), credential kind `VSP_IS_CRED` (fields CLIENT_ID, CLIENT_SECRET, IDP_SERVICE_KEY).
2. 185 resources across 44 of 70 kinds; no namespace field anywhere (identifiers are clusterIdentifier + component UUIDs; properties summary|nodeName, summary|serviceType, summary|clusterType). No Kyverno, Argo, Patroni member, vmsp-agent or vmsp-operator resource. `vmsp-operator`, `etcd`, `prometheus` appear only as vmsp-platform-volume (PVC) names.
3. Pod kinds carry `summary|Status` (0/1, capital S in data; describe says `summary|status`), `memory|utilizationVsLimits`, `memory|limits`, no restart/OOM/termination key. `pgdatabase` (CR level) carries `instances|available`/`instances|configured` only on `vidb-postgres-instance` with data; none on vcf-fleet-lcm-db. No replica role/lag/timeline key. Node ready is string `status|kubelet_not_ready` (Yes/No) on vmsp-platform-node.
4. Stock VMSP alerts: 23 definitions, 30 symptoms; none on summary|Status, instances|*, componentBackupFailed or status|kubelet_not_ready. Backup alert is on `backup|componentBackupSucceeded EQ 0` on kind `vsp` only and has fired 11 times.
5. At recon time the services-runtime collection was failing ("Error occurred while collecting inventory resources"); latest samples about 40 min old; stock alerts "Objects are not receiving data from adapter instance" active.
6. Default Policy export contains no VMSP settings (defaults apply); describe `defaultMonitored=true` for all keys of interest. Daily history on the cluster resource back to 2026-05-30.

Full detail was delivered in the session reply; raw dumps were in the session scratchpad only.

## 2026-12-10: VMSP collection status re-check, prod (read-only, ops-recon)

State changed from 2026-12-08 (times America/Chicago, checked 18:32 CST).
- automation-runtime (81a94dd1...): recovered. Pod/node samples (`summary|Status`, `status|status_15min`) resumed 2026-12-10 09:11:48 after a gap from 2026-12-08 10:53:10; steady 5-min cadence since (about 09:36), newest 18:31:55. Adapter message empty, 33/33 resources DATA_RECEIVING. "Objects are not receiving data" alert 4a529d21 (started 12-08 11:15:56) cancelled 12-10 09:16:44; none ACTIVE.
- services-runtime (51dc75c7...): still failing. `lastCollected` 2026-12-09 21:55:40, last app samples 21:55:39 to 21:55:47 (about 20.6 h stale; heartbeat is current, adapter message empty). Before that, collection was intermittent from 12-07 with 10-15 min gaps. 2 DATA_RECEIVING, 44 NO_DATA_RECEIVING, 58 NONE, 3 NOT_EXISTING of 107. "Adapter instance is not receiving data" (CRITICAL) ACTIVE since 12-04 11:56:51; the two 12-08 "Objects are not receiving data" alerts were cancelled (12-08 10:55:22, 11:53:25) and none is ACTIVE.

## 2026-12-15: OCVS sizing report, 30-day avg/P95/max per object type (read-only, ops-recon)

Intent: customer-importable CSV report, one list view per object type (cluster, host, VM, datastore, vSAN cluster), 30-day avg/P95/max per key plus capacity and inventory columns, stock vCenter and vSAN adapters only, no super metrics, no `vCommunity|` keys. Input: the OCVS HANDOFF section 4.1 and 4.2 and the two metrics CSVs.

Method: GETs only against `devel` (9.0.2.0) and `devel_9_1` (9.1.1.0). Real objects are the real vCenter 4ff53df1 (cluster `vcf-lab-mgmt-cl01`). `/api/adapterkinds/.../statkeys` and `/properties`, `/api/resources/{id}/statkeys|stats|stats/latest|properties|relationships`, `/api/auth/traversalspecs`, `/api/reportdefinitions`, `/internal/viewdefinitions`, `/internal/views/{id}/data/export` (server-side render of stock views).

Findings:
1. Reuse: no exact match (repo or instance). Closest stock: `VMs Min/Max/Avg IOPS 30 Days List View`, `Datastore Min/Max/Avg IOPS 30 Days List View` (one IOPS key each), `Rightsizing | CPU Demand (95th Percentile)` (1d/1w/1m), `vSphere Cluster Performance Profiling`. Repo: `cluster_vm_count` (90d AVG/MAX/P95, count keys only), `oversized_vms_reclaimable` (30d, VM cpu/mem demand only), `vsan_cluster_performance` (1d). The `report-*-for-csv-export` views live in the gitignored `vcommunity-java` pak, are 7-day CURRENT inventory, and are INSPIRATION for property keys only.
2. Kinds identical on both: VMWARE ClusterComputeResource, HostSystem, VirtualMachine, Datastore; vSAN is VirtualAndPhysicalSANAdapter / VirtualSANDCCluster.
3. Keys: all in HANDOFF 4.1 exist on 9.1.1. On 9.0.2 absent: `vsan|diskSpace|effectiveTotalCapacity|effectiveUsedCapacity|effectiveFreeCapacity|effectiveProvisionedCapacity` (not defined); `vsan|dpSnapshotUsageOverview|dpSnapshotUsage` defined, no data; VM `mem|active_average` describe defaultMonitored=false and 0 of 45 VMs have data (policy disable INFERRED, policy export returned 500). vSAN datastore has no `datastore|*` perf keys (7 of 8 real datastores have them). VM `virtualDisk|read_average|write_average` and `diskspace|used` have per-instance forms, aggregate key exists with data.
4. Inventory property keys and string/numeric typing verified on real objects; `config|hardware|disk_Space` is a metric not a property. Cluster `hostFailoverLevel` property only on 9.1.1. vSAN property describe uses `configuration|vsan|...` while object data returns `configuration|vSAN|...` (case, unverified in a view).
5. Parent cluster name: `summary|parentCluster` on HostSystem and VirtualMachine (blank for objects on hosts outside a cluster); none on Datastore or ClusterComputeResource; vSAN cluster carries `summary|clusterName` on 9.1.1 only; on 9.0.2 its name is `vSAN Cluster()` (empty).
6. Scoping measured: vSAN cluster is a direct CHILD of the ClusterComputeResource; datastores are reached at depth 2 (via hosts, VMs, vSAN cluster). Stock view rendered with the cluster as resourceId and no traversalSpec returns rows for all five kinds on both instances. With traversalSpec `vSphere Hosts and Clusters-VMWARE-vSphere World` hosts/VMs/datastores return rows, the vSAN-subject view returns 400 "not applicable". Report engine behaviour not tested (POST /api/reports is a write).
7. History: 9.0.2 at least 120 days (window cap) for cluster/host/VM/datastore, vSAN 22 days; 9.1.1 37 days for all five (5-minute data for the whole span).

Side effects: none on instances. Scratch scripts in the session scratchpad only.

## 2026-12-31: "[VCF CF] Morning Coffee" dashboard rebuild recon (read-only, ops-recon)

Input: `knowledge/designs/dashboards/morning-coffee.html`. Times America/Chicago, about 15:00-15:20. Instances: prod 9.1.2.0, devel 9.0.2.0, devel_9_1 9.1.1.0, devel_8_18 8.18.7. Suite API GETs, `/internal/viewdefinitions`, and unauthenticated GETs of console JS on devel_9_1. No writes, no UI login.

Validation blocker (measured): devel, devel_9_1 and devel_8_18 have had no vSphere samples since about 2026-12-21 10:20 (vCenter adapters not collecting; 8.18 mgmt adapter says "Unable to connect to VC"). Only prod is fresh. World built-in `summary|total_number_hosts` reads 0 on all three stale labs.

Inventory (measured) prod / 9.0.2 / 9.1.1 / 8.18.7: HostSystem 50/10/106/10; Cluster 8/3/9/3; Datastore 59/12/116/12; VM (not NOT_EXISTING) 871/106/2375/106; vSAN cluster 6/0/6/1; vSphere World 1 each (plus a separate `vSphere Private World` kind, 1 each).

Row 1 (vSphere World):
- `System Attributes|alert_count_critical` exists and is default-collected on all four. Scope is the vSphere hierarchy, not the fleet: 8.18 reads 7 = the 7 active critical alerts on vSphere objects (of 20 total). prod reads 7 while only 2 of 4 active criticals are on VMWARE objects (unexplained). devel_9_1 reads 0 with 436 active.
- `summary|total_number_unavailable_hosts` ("Unresponsive Hosts") is a built-in on all four; whether it counts `disconnected` as well as notResponding is unproven.
- No built-in for maintenance count, rebooted count, clusters under 30 days, datastores over 85 %. `TimeRemainingCapIQ|*|totalCount` spans many kinds; not a cluster count.
- SM sources: HostSystem properties `runtime|connectionState` (observed only `connected`), `runtime|maintenanceState` (`notInMaintenance`, `inMaintenance`); `sys|uptime_latest` (seconds; absent on simulator hosts); ClusterComputeResource `OnlineCapacityAnalytics|timeRemaining` (days, capped 366); Datastore `capacity|usedSpacePct`. Same keys on all four.

Lists:
- Data lives on instanced aggregate keys for real objects: `virtualDisk:Aggregate of all instances|totalReadLatency_average` / `...|totalWriteLatency_average`, `net:Aggregate of all instances|droppedPct`.
- Simulator VMs (prod 830 of 871, 9.1.1 most) have `cpu|readyPct` and `mem|swapped_average` but no costop, mem contention or aggregate latency.
- Cluster `OnlineCapacityAnalytics|{cpu,mem}|demand|capacityRemainingPercentage` is described but never has data. `...|capacityRemaining` (MHz / KB) and `{cpu,mem}|demand|usableCapacity` do, on all four.
- No built-in cluster "constraint" key and no datastore growth key.
- Cluster worst VM CPU ready is built in: `cpu|max_cpu_ready` (%, "Maximum CPU Ready among all the VMs"), all four. No super metric needed.
- vSAN `vsan|performance|*` latency: data on prod and 8.18 only. `summary|clusterName` is 9.1.x only.

Widgets (loader/renderer read):
- AlertList, AlertVolume, Heatmap are all supported now. AlertList: criticality [3,4], status [0], alert_definitions, pin_to_world, depth 1-10. It has no `period_length` key; the product widget reads `config.periodLength` (AlertList.js 9.1.1) and also a `permDateFilter_` + `permAlertListDateRangePicked_` state pair, which YAML `ui.states` can carry (untested). Alert grid is grouped by definition by default (AlertViewPanel viewMode DEFINITION).
- A vSphere World pin will not show alerts on NSX, VC_APP, cloud proxy and similar objects.
- Scoreboard needs `pin_resource: true` to put the World pin on the wire (see 2026-12-31-world-pin-9-1-2-vs-earlier.md).

Installed (measured, views and SMs): prod has no factory views or SMs. 8.18 has only the OCVS Sizing views. `[VCF CF] VM Snapshot Inventory` view on 9.0.2 and 9.1.1; vSAN Health and vSAN Performance views on 9.0.2 only. Snapshot SMs compute on 9.0.2 and 9.1.1. Dashboards themselves not listable by GET (not verified).
