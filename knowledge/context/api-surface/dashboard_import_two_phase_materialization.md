# Dashboard import is a two-phase replace: `importComplete`, `entryKeys`, and why widget `config` comes back empty

Investigated 2026-09-15 on `devel` (VCF Operations **9.0.2**,
`vcf-lab-operations-devel`, marker `6844548499441080431L.v1`).
**Posture: read-only.** GETs plus one `POST /api/content/operations/export`
(an export creates no content and mutates nothing). No import, no delete,
no enable, no edit. The deliberately-broken dashboard and the
imported-from-another-lab content were read and left untouched.

> **UNSUPPORTED ENDPOINTS.** The per-widget config store is read through
> `POST /ui/dashboard.action` (`mainAction=getWidgetConfigs`,
> `getDashboardList`). That is the Struts UI layer, not the Suite API. It
> carries the same no-back-compat warning as every `/ui/*.action` and
> `/internal/*` call (the latter also needs
> `X-Ops-API-use-unsupported: true`). Do not build a product behaviour on
> it without a fallback.

## The one-line answer

Importing a dashboard that already exists is a **uuid-keyed replace that
lands in a deferred state**, and the "hollow" read is that deferred state,
not damage. Phase 1 (synchronous, inside the import operation) writes the
record, widgets, layout and `states`, sets `importComplete: false`, and
parks the bundle's portability table in `entryKeys`. Phase 2
(asynchronous, minutes to hours later) resolves those tokens to this
instance's internal ids, writes each widget's `config`, clears
`entryKeys`, and flips `importComplete: true`. **Both dashboards in the
report have since completed phase 2 on their own and are fully bound
right now.** Nothing was broken and nothing needs repairing.

The real failure mode is different and is also present on this instance:
phase 2 **stalls permanently** when a referenced adapter kind is not
installed on the target.

---

## Q1. What does the import do to an existing dashboard?

**A uuid-keyed replace of the whole record, not a merge and not a
field-level upsert.** Two pieces of evidence.

**The spec.** `POST /api/content/operations/import`
(`operations-api.json`, `operationId: importContent`) documents a `force`
query parameter, `"True to force solution content overwrite"`, and the
operation description says *"If the force option is set to true, content
will be overwritten. By default the flag is true."* The factory's
`import_content_zip` (`src/vcfcf_dashboards/client.py`) hard-codes
`params={"force": "true"}`, so every factory import is in overwrite mode.

**The timestamps.** On the replaced dashboards, `creationTime` was reset
to the import time and now equals `lastUpdateTime`:

```
66ec0811 (vSAN Cluster Health)  created=2026-09-15 00:41:59  updated=2026-09-15 00:41:59
f5a14e9c (Cluster Cost Details) created=2026-09-15 00:35:27  updated=2026-09-15 00:35:27
b6796122 (CPU Support Status)   created=2026-07-29 13:57:22  updated=2026-07-29 13:57:22   <- untouched sibling
```

A merge or an in-place field update would have preserved the original
`creationTime`. It did not survive, so the record is **destroyed and
recreated under the same uuid**. That is the mechanical reason the
resolved widget config disappears: there is nothing left to merge it into.

**What the operation summary does and does not tell you.** The
`import-operation-summary` schema defines `imported` as *"The number of
objects in content"*. It is a count of objects **processed**, not objects
**changed**. `state: FINISHED`, `errorCode: NONE`, `imported: 1`,
`errorMessages: []` is therefore a truthful report that phase 1 succeeded,
and it is **structurally incapable** of reporting on phase 2, which has
not run yet when the operation finishes. The product is not lying. It is
answering a narrower question than the one being asked of it.

## Q3. Where widget `config` lives, and why `states` survived

This is the load-bearing finding, and it explains the `states`-vs-`config`
asymmetry exactly.

Export **externalizes** every instance-local identifier in a widget config
into a portable token, and records the mapping in a top-level `entries`
table in `dashboard/dashboard.json`. The same field, same widget
(`66ec0811`, the vSAN cluster picker), read from the two surfaces:

```
in the export zip     "tagFilter": {"path": ["/source/kind/kind:resourceKind:id:6_::_"]}
live, getWidgetConfigs "tagFilter": {"path": ["/source/kind/kind:002028VirtualAndPhysicalSANAdapterVirtualSANDCCluster"]}
```

with the export's `entries` table carrying the translation:

```json
{"resourceKindKey": "VirtualSANDCCluster",
 "internalId": "resourceKind:id:6_::_",
 "adapterKindKey": "VirtualAndPhysicalSANAdapter"}
```

So the config in the bundle is **not directly installable**. It is a
template that must be re-resolved against the target's own internal ids
before it can be written. That resolution is phase 2. The importer
deliberately does not copy `config` through verbatim, because on a
different instance the verbatim bytes would be wrong.

`states` needs none of this. It is an opaque URL-encoded UI blob (column
widths, sort order, hidden columns) containing no instance-local
identifier, so phase 1 carries it through untouched. That is why it
survived every import while `config` did not. The asymmetry is the design,
not a symptom.

Confirmed on an un-materialized widget, where the two fields sit side by
side in the same object:

```
2679c78f (MSSQL) widget[0]  config: {}   states: [{"value": "o%3Acolumns%3Da%253A..."}]   <- full
```

## Q4. `importComplete: false` is a real state, and it has a partner field

`importComplete` and `importAttempts` are dashboard-level fields in the
export document. **Neither appears anywhere in `operations-api.json` or
`internal-api.json`** (grepped both, plus the 9.1 copies): they are
undocumented, observable only in an export or the pak/vendor JSON.

The undocumented partner field is the one that makes the state legible:
**`entryKeys`**. It is non-null on exactly the dashboards with
`importComplete: false`, and `null` on every completed one. Across all 13
dashboards in the owner's export, with no exceptions:

```
id        importComplete  entryKeys
46f75705  true            null
b6796122  true            null
be78532e  true            null
762fc025  true            null
2679c78f  false           {"resourceKind": [...7 entries...], "resource": [...], "uuid": ...}
a426553b  false           {"resourceKind": [...], ...}
4050cc4a  true            null
62652554  true            null
9c6a3e0a  true            null
66ec0811  true            null
f5a14e9c  true            null
2311a526  true            null
3c1e8aae  false           {"resourceKind": [...mpb_rubrik...], ...}
```

`entryKeys` is the **pending resolution work list**, retained from the
import bundle until phase 2 clears it. So:

| Signal | Meaning |
|---|---|
| `importComplete: false` + `entryKeys` non-null | Phase 2 has not completed. Widget `config` is `{}` for every widget whose config referenced an unresolved token. |
| `importComplete: true` + `entryKeys` null | Phase 2 done. Configs written and resolved. |
| `getDashboardList.isLoading` | The same flag on the UI surface: `true` == `importComplete: false`. |

`importAttempts` was **0 on all 13**, including the three that have been
incomplete for months. On this build it is not a retry counter that gets
exhausted, and it is not a useful triage signal.

## Q2. The precondition being violated: none, for the two reported dashboards

There is no documented or discoverable precondition requiring a delete
first, a particular owner, an unlocked dashboard, or a policy. Both
reported dashboards are `locked: false`, `owner: admin`, owned by the
importing account, and both completed on their own.

**Both are fully bound right now**, read live from `getWidgetConfigs` and
independently from a fresh export:

```
66ec0811  vSAN Cluster Health     importComplete=true  3 widgets  0 empty config
    widget_825e58dd  View  viewDefinitionId = 2e58f142-5a21-44c6-899f-a66f09fd3ad3
    widget_f85f59d7  View  viewDefinitionId = <bound>
    widget_e702ec1a  ResourceList  tagFilter resolved to 002028VirtualAndPhysicalSANAdapterVirtualSANDCCluster

f5a14e9c  Cluster Cost Details    importComplete=true  5 widgets  0 empty config
    all five View widgets carry a viewDefinitionId; "Cluster Costs" additionally
    carries a resolved self-provider pin to vSphere World (ba1fe374-...)
```

The last write to `66ec0811` was 00:41:59; it was read bound at 05:36.
Phase 2 completed somewhere inside that window without any intervention.
`f5a14e9c`, the 8.18.7-sourced dashboard that "never bound on any of three
imports", is likewise complete. **The 8.x-to-9.x path is not implicated**;
it was the same deferred window observed three times.

The observation sequence is fully consistent with this. Step 1's read
happened outside the window (or before the record had been replaced);
steps 2 through 5 were rapid-fire, and each import restarted the clock, so
every read after them landed inside it.

**API versus UI import: not tested**, because testing it requires an
import. The UI's single-dashboard import is a different code path and may
run phase 2 inline. Treat as an open question, not as a known difference.

## The genuine failure mode: phase 2 stalls on a missing adapter kind

Three dashboards on devel have been `importComplete: false` for months
(`2679c78f` MSSQL and `a426553b` Oracle since 2026-05-28, `3c1e8aae`
Rubrik Overview since 2026-06-12). This is the real defect class, and it
is distinguishable from the transient case by age alone.

Their pending `entryKeys` name the reason:

```
2679c78f (MSSQL)  pending resourceKind:
    vcfcf_compliance / ComplianceWorld
    VMWARE          / HostSystem
    SqlServerAdapter / SqlServer, SqlQuery, SqlDatabase
    OracleDBAdapter  / oracle_database_oracle_database_instance, ..._query
3c1e8aae (Rubrik) pending resourceKind:
    mpb_rubrik / rubrik_event, rubrik_cluster, rubrik_job, rubrik_vm, rubrik_sla_domain
```

`GET /api/adapterkinds` on devel returns 21 kinds. **`SqlServerAdapter`,
`OracleDBAdapter` and `mpb_rubrik` are not among them.** Phase 2 cannot
resolve a resource kind belonging to an adapter that is not installed, so
it never completes, and those widgets' configs are never written.

The per-widget pattern matches precisely. Widgets that bind a **view uuid**
or an **alert query** resolve fine; widgets that bind a **resource kind or
a metric** do not:

```
2679c78f MSSQL            3c1e8aae Rubrik Overview
  ResourceList  EMPTY       Skittles             EMPTY
  Heatmap       EMPTY       MetricPicker         EMPTY
  View          full        MetricChart          full
  Scoreboard    EMPTY       ResourceRelationship EMPTY
  Scoreboard    EMPTY       AlertList            full
  View          full
  MetricChart   EMPTY  x4
```

This closes the DEF-014 Round 2 follow-up question, "why did MSSQL and
Oracle never materialize". The answer is that the adapters they monitor
were never installed on devel.

## Q5. Repairing a hollow dashboard

| Case | Route |
|---|---|
| Deferred, references resolvable | **Do nothing.** It completes on its own in every devel case observed, though not always (see "Implemented (issue #167)" below for an 8.18.7 dashboard incomplete 19 days with every adapter installed). Opening it once in the UI is the fastest observed trigger (~3 min per `ui_deep_links.md`) versus up to hours for the background pass. |
| Stalled, adapter kind absent | **Install the missing adapter or management pack.** Nothing else fixes it. Delete-and-reimport re-enters the identical stall, which is why the DEF-014 "remediation" appeared to reproduce the symptom. |

There is **no callable API that forces phase 2**. DEF-014 Round 2 tried
`openTab`, `loadTab`, `selectTab`, `getTab`, `getDashboard`,
`refreshWidget`, `materializeTab`, `saveTab`, `saveDashboardConfig`,
`getDashboardConfig`, `getWidgetConfigs` and `cloneDashboard`; all leave
the flag set, and cloning a skeleton yields a skeleton clone. Re-confirmed
by this pass's reads. The materializer lives in the modern SPA path and a
timed background worker.

---

## Are we using the import API in a way it was never meant to support?

**No.** Overwrite is the documented default and the spec says so plainly.
The factory passes `force=true`, which is correct. Replacing an existing
dashboard is supported, intended, and works.

What we got wrong is **what "finished" means**. We treated the import
operation's `FINISHED` as the end of the installation, when it is only the
end of phase 1. The product does not expose a phase-2 completion signal on
the Suite API at all: the only readable one, `importComplete` / `entryKeys`,
lives in an export document and in an undocumented UI action. That is a
genuine gap in the product's supported surface, and the correct response is
to stop reading success from the import envelope alone.

## What a tool ought to do about it

1. **Never verify a dashboard immediately after import.** The verification
   must poll for `importComplete: true` (or `getDashboardList.isLoading ==
   false`) before it looks at widget config or takes a screenshot. This is
   already `knowledge/lessons/dashboard-import-deferred-materialization.md`
   rule 1; this investigation supplies the mechanism and the second,
   cheaper signal (`entryKeys`).
2. **Distinguish the two states in the output.** `importComplete: false`
   with a `lastUpdateTime` minutes old is normal and should be reported as
   "settling". The same flag on a record hours or days old is a real
   failure and should be reported with its pending `entryKeys`, which name
   the missing adapter directly. That turns an opaque hang into an
   actionable "install the X adapter".
3. **Do not warn admins that import over existing content is unsafe.** On
   this evidence it is safe; the scary observation was a read inside the
   settling window. A warning here would be wrong, and would be a
   permanent cost paid for a transient state.
4. **Do not add a delete-before-import step.** It does not help the
   resolvable case (which needs no help) and does not help the stalled case
   (which re-stalls). DEF-014 already paid for this lesson once.
5. **Prefer opening the dashboard once** after a sync if the caller wants a
   fast settle, rather than waiting on the background pass.

### Implemented (issue #167)

After a FINISHED import, `vcfcf_dashboards sync` and the bundle-sync
dashboards handler run one `DASHBOARDS` export and, only when a just-imported
dashboard is incomplete, one `GET /api/adapterkinds` (response
`{"adapter-kind": [{"key": ...}]}`). Classifier:
`src/vcfcf_core/dashboards/materialization.py`. `entryKeys.resourceKind[]`
and `entryKeys.resource[]` each carry `adapterKindKey` (confirmed against the
devel 2026-09-14 export in the migrator corpus).

**Incomplete with every adapter installed does not always finish.** The
8.18.7 corpus export (`content/migrator/corpus/scott-8.18.7-2026-09-14.zip`)
has `[VCF Content Factory] VCF License Consumption Overview` still
`importComplete: false` 19 days after its last write (2026-08-26 4:10 PM),
pending `CASAdapter`, `NSXTAdapter`, `VMWARE`, `VMWARE_INFRA_HEALTH`, all four
installed on that instance per `2026-08-26-vcf-license-consumption-recon-818.md`.
Its `entryKeys.resource` names `License Usage`, `NSX World` and
`Automation World`. A missing named resource is a plausible cause, not
proven (it would need a live read). So the Q5 row "It completes on its own"
holds for the observed devel cases, not in general.

So the check re-reads once. If the first export finds a dashboard
incomplete with every pending adapter kind installed, it waits and exports
once more. The wait is 180 s by default (the ~3 min open-triggered cadence
in `ui_deep_links.md`; the ~20 min background pass is too long to hold a
sync), set by `--materialization-wait SECONDS` or
`VCFCF_MATERIALIZATION_WAIT_S`, capped at 900 s; 0 skips the re-check. The
check does not run when the import changed no dashboard (all skipped), in
either path.

Every CLI line starts `MATERIALIZATION <STATE>:`.

| State | Rule | CLI | Bundle sync item |
|---|---|---|---|
| complete | `entryKeys` null and `importComplete` not false | `MATERIALIZATION OK:` count | ok |
| (wait) | some incomplete with every pending kind installed after the first read | `MATERIALIZATION WAIT:` | `WAIT` line |
| incomplete | still incomplete after the re-check, every pending kind installed (or kinds unreadable) | WARNING `MATERIALIZATION INCOMPLETE:` naming pending kinds and resources | warn |
| stalled | incomplete, a pending adapter kind not installed | WARNING `MATERIALIZATION STALLED:`, rc 1 | failed |
| absent | in the import, not in the export, and the export holds other dashboards of the importing owner | WARNING `MATERIALIZATION ABSENT:` | warn |
| unchecked | the check itself failed (one line), or the export holds no dashboards at all for the importing owner (one line per dashboard; see below) | WARNING `MATERIALIZATION UNCHECKED:` | warn |

`--skip-materialization-check` turns it off. Not yet exercised against a
live instance (fixtures only).

### UNCHECKED against a broken export, and `sync --verify-export` (2027-01-01)

The check reads an export, so it inherits the export's failures. A built
dashboard whose widget config the exporter cannot read (measured: a
`resource` array keyed `resourceId`) makes the exporter drop **every
dashboard of that owner** while the task reports `FINISHED` and
`configuration.json` still counts them
(`knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md`).
Every synced dashboard then read as `MATERIALIZATION ABSENT` on four
instances while all of them were installed.

- **A dashboard missing from an export that holds nothing for its owner is
  `MATERIALIZATION UNCHECKED`, not ABSENT.** When the export holds no
  dashboards at all for the importing owner (no `dashboards/<owner>` entry,
  or an empty one; with no owner id at hand, no dashboards in the whole
  export) each missing dashboard prints "could not be checked: the
  DASHBOARDS export returned no dashboards at all for owner ...", names the
  broken export as the probable cause and sends the operator to the UI.
  ABSENT ("was in the import but is not on the instance afterwards") is
  kept for a dashboard missing from an owner entry that holds others. The
  state is `UNCHECKED` in `vcfcf_core.dashboards.materialization`; it is a
  warning, never a failure. All four callers pass the owner and print the
  same sentence: `vcfcf_dashboards sync`, the bundle-sync handler,
  `install.py` and `install.ps1` (template `2027-01-01-1`).
- **`sync --verify-export`** (opt-in, `--verify-export-timeout`, default
  720 s) proves the owner's export is still whole. It polls a `DASHBOARDS`
  export every 30 s until every synced dashboard is in the
  `dashboards/<owner>` entry **and built** (`importComplete` not false,
  `entryKeys` null, the export's side of `isLoading: false`), then stops.
  The wait matters: the export works until the dashboard is built, so an
  earlier check passes falsely; the build is a periodic server job, seen
  about every ten minutes. Verdict and built state come from the same zip.
  It exists only on `vcfcf_dashboards sync`: the bundle-sync handler and the
  shipped installers have no equivalent.
- **The timeout is a wall-clock deadline** (monotonic clock) over exports
  and sleeps together. The first export always runs with its full 180 s
  budget; each later one gets only the time left, rounded up and never
  under 30 s. No read starts with less than 30 s left
  (`EXPORT_VERIFY_MIN_READ_S`; an export took 14 to 18 s on 9.1.1): the last
  sleep is shortened so a final read starts with that much, and the run ends
  up to 30 s before the deadline. A timeout under 30 s,
  `--verify-export-timeout 0` included, reads once. The one read allowed
  past that is the confirming read below.
- **Attribution of a missing owner entry rests on the run's earliest read
  after the import**, not on verify's own first read, which comes after the
  materialization wait and the dependency walker. The materialization check
  reads the export right after the import and again after its wait; `sync`
  hands the owner-entry presence at those reads to verify
  (`check_dashboard_materialization(owner_reads=...)` to
  `verify_dashboard_export(owner_reads_before=...)`). Three cases:
  - **Seen, then gone** (at any earlier read of the run, the check's or
    verify's): fails early, once two reads in a row lack the entry. One
    missing read is not enough, because the export download is "the last
    export" with no operation id and another user's export can be what
    comes back. The check's own trailing missing reads count, so present
    after the import, gone after the check's wait and gone at verify's
    first read fails there. Otherwise the confirming read runs at the next
    poll, or at once when the deadline leaves no room for one; an entry
    that is back at that read is not a failure. "The entry was there earlier in this run,
    after the import, and is gone now, so the export broke during this run:
    one of this sync's dashboards is the probable cause ...".
  - **Missing from the post-import read on**: polled to the deadline (a
    re-sync of a fixed dashboard over its broken installed version repairs
    the export when the rebuild lands, and then passes). If it never
    appears: "The entry was already missing at the first read after the
    import, before the wait for the build, and at every read since, so the
    export was most likely broken before this sync's dashboards were built:
    a dashboard of this owner installed earlier may be the cause, as well as
    one of this sync's ...".
  - **No earlier read** (`--skip-materialization-check`, the check failed,
    or the import changed no dashboards): polled to the deadline, then only
    what is known. "The entry was missing at every read this verification
    made, and this run has no earlier read to compare with, so this cannot
    tell a dashboard of this owner installed earlier from one of this
    sync's ...: either may be the cause."

  Measured on devel 9.1.1, 2027-01-01: the build of a freshly synced broken
  dashboard landed inside the 180 s materialization wait, so every read
  verify made found the entry gone. Judged from verify's reads alone that
  run was wrongly reported as "already broken before this sync".
- **Scope.** Verify and the materialization check both read
  `export_content_zip(client, ["DASHBOARDS"])`, which posts `scope: CUSTOM`,
  `contentTypes: ["DASHBOARDS"]`. That is the export in which every synced
  dashboard went missing on the four instances. The investigation's own
  measurements used `scope: ALL`; the owner-entry drop in a `CUSTOM` export
  is inferred from the false ABSENT lines, not separately measured.

| Line | Rule | rc |
|---|---|---|
| `EXPORT VERIFY SKIPPED:` | `--verify-export` on a sync that carried no dashboards | 0 |
| `EXPORT VERIFY WAIT: N synced dashboard(s) not yet built in the export after X s; polling (up to T s)` | the owner entry is there, some synced dashboards still building | |
| `EXPORT VERIFY WAIT: the DASHBOARDS export could not be read at X s, so nothing was learned about the N synced dashboard(s) on that read; retrying (up to T s)` | the read just made failed | |
| `EXPORT VERIFY WAIT: owner entry dashboards/<owner> missing from the export after X s, so none of the N synced dashboard(s) can be checked; still polling in case it is a transient read or a repair not yet rebuilt (up to T s)` | the latest read held no entry for the owner | |
| `EXPORT VERIFY OK:` | every synced id is in `dashboards/<owner>`, built. Ends "at the first read, with no wait for the build" when the one read found them built, "after waiting X s for the build" when it polled. When the same run printed `MATERIALIZATION INCOMPLETE` for a synced dashboard, the line then says "This resolves the MATERIALIZATION INCOMPLETE warning above for '<name>': it has finished building since" | 0 |
| `ERROR: EXPORT VERIFY FAILED:` (owner) | the zip has no `dashboards/<owner>` entry, or an empty one: the owner's export is broken. Names the probable cause and the log signature, and says whether the entry was there earlier in the run (see above) | 1 |
| `ERROR: EXPORT VERIFY FAILED:` (ids) | the owner's entry is there but lacks a synced id | 1 |
| `ERROR: EXPORT VERIFY UNVERIFIED:` | still building at the deadline, or no export could be read: nothing concluded, and not a pass | 1 |

When reads after the last good one failed, the verdict is the earlier
reading and the line says so, with the last error that was the export's own
("The export could not be read after that, so this is the last reading, not
the current one: ..."). A deadline-limited read that used up its whole
budget is the deadline cutting it off, not a finding about the export: it is
never that error and does not displace an earlier one (good read, 503,
cut-off reports the 503). When the cut-off is all there is, the line states
the age instead: "The last read was still running when the time ran out, so
this reading is N s old." (The first live run ended every failure with
"... timed out; state=RUNNING" from a poll started 5 s before the deadline.)

It judges by the zip's entries only, never by the export task's
`state: FINISHED` / `errorCode: NONE` or by `configuration.json`, which both
report success in the failing state. Code: `verify_dashboard_export` in
`src/vcfcf_dashboards/client.py`, `judge_dashboard_export` in
`src/vcfcf_core/dashboards/materialization.py`. Run live on devel 9.1.1
(2027-01-01): verdict and exit code right in the good case and two
broken-control runs. The attribution, wait-line and deadline changes above
came out of those runs and are covered by fixtures only.

### The shipped installers (issue #244)

- **`install.py`** (distribution zips, template `2026-10-24-1`): the same
  check, re-stated inside the standalone script (it ships with no factory
  import; `tests/test_install_materialization.py` pins parity with the core
  classifier, sentence for sentence). Same lines, same 180 s single
  re-check, same `--skip-materialization-check`, `--materialization-wait`
  and `VCFCF_MATERIALIZATION_WAIT_S`. STALLED joins the warnings (exit 2);
  INCOMPLETE, ABSENT and UNCHECKED print in their own end-of-run attention
  list and never change the exit code. Only dashboards the import changed
  are checked. `install.ps1` does not run the check yet.
- **Pak installer** (`vcfcf_managementpacks install`): **a `CUSTOM`
  `DASHBOARDS` export does not carry pak-installed dashboards.** Read on
  devel 9.0.2 on 2026-10-24 (about 12:15 AM): the export listed 13
  dashboards, all owned by `admin`, and none of the five compliance pak
  dashboards, which `getDashboardList` showed as `owner: admin` too. So the
  pak path reads `getDashboardList` by the pak's own dashboard ids (the
  importer keeps them) and maps `isLoading: true` to `importComplete:
  false`, with the pak JSON's `entries` table standing in for the pending
  `entryKeys` (that table is what the server parks there). The records go
  through the same core classifier and print the same lines.
  `getDashboardList` entries on 9.0.2 carry `autoswitchDelay`,
  `autoswitchEnabled`, `autoswitchTabId`, `description`, `disabled`,
  `edit`, `editable`, `groupIds`, `id`, `isLoading`, `locked`, `name`,
  `owner`, `reportUsageCount`, `shared`, `sharedPublicly`; an entry with no
  `isLoading` key is reported UNCHECKED, never complete. A pak dashboard the
  list lacks is ABSENT, which catches the silent whole-dashboard drop of
  `../../lessons/unknown-widget-type-aborts-pak-dashboard-import.md`. A
  STALLED dashboard exits `install` with 3 (installed, post-install check
  failed), distinct from 1 (the install failed). Not run with `--no-wait`.
  After it (2026-11-14) the pak `install` also counts the pak's views,
  report templates, symptoms and alerts by id and checks each alert still
  names its symptoms and inline conditions (`CONTENT MISSING:` /
  `CONTENT INCOMPLETE:`, exit 3; `--skip-content-check`):
  `../investigations/2026-11-14-pak-content-silent-drops.md`.

The same STALLED state therefore exits differently per tool, each following
its own existing convention: `vcfcf_dashboards sync` exits 1, the shipped
`install.py` exits 2 (its "partial failure" code), and the pak `install`
exits 3 (installed, post-install check failed; 1 there means the install
itself failed).

## Method log (reproducible, read-only)

- Auth: `VCFOpsClient.from_env(profile="devel")` and
  `VCFOpsUIClient.from_env(profile="devel")`. No credential reached the
  transcript, argv or shell history.
- `POST /ui/dashboard.action mainAction=getDashboardList` (177 dashboards;
  `isLoading` per entry).
- `POST /ui/dashboard.action mainAction=getWidgetConfigs&tabId=<uuid>` for
  `66ec0811`, `f5a14e9c`, `2679c78f`.
- `POST /api/content/operations/export {scope: CUSTOM, contentTypes:
  [DASHBOARDS]}` then `GET /api/content/operations/export/zip`. Outer zip
  has 7 members; `dashboards/<ownerId>` is itself a **nested zip**
  containing `dashboard/dashboard.json` and
  `dashboard/resources/resources.properties`. 13 dashboards for owner
  `29c1613f-...`.
- `GET /api/adapterkinds` (21 kinds).
- Spec reads: `operations-api.json`, `internal-api.json`, and both 9.1
  copies, for `importContent`, `import-operation-summary`,
  `operation-details`, and grep for `importComplete` / `importAttempts` /
  `force*` / `overwrite`.

## Clean-up verified: yes

Nothing was created on the instance. The export operation writes no
content; it leaves a "last export operation" status record, which the
factory's own `discover_marker_filename` already churns routinely. The
deliberately-broken dashboard and the other lab's imported content were
read only and are byte-identical to before. Local scratch files under
`/tmp` (export zip and probe scripts) were deleted.

## Cross-references

- `knowledge/lessons/dashboard-import-deferred-materialization.md` — the
  rule this investigation supplies the mechanism for.
- `knowledge/context/investigations/def014-view-binding-loss-2026-07-22.md`
  — Round 2 mapped the deferred state and left two follow-ups (does an
  overwrite de-materialize a completed dashboard; why do MSSQL/Oracle never
  materialize). **Both are answered here: yes, and missing adapter kinds.**
- `knowledge/context/api-surface/content_import_skip_semantics.md` — the
  other half of the import envelope's semantics (`force=false`,
  `imported=0/skipped=N`).
- `knowledge/context/api-surface/ui_deep_links.md` — materialization timing
  datapoints (~3 min after open, up to ~20 min background).
- `knowledge/designs/content-migrator-v1.md` §"The overwrite problem" — the
  observation that prompted this pass.
