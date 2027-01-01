# A world-pinned AlertList breaks the dashboard export for its whole owner

- Date: 2027-01-01 02:53 to 03:45 UTC (2026-12-31 20:53 to 21:45 America/Chicago), api-explorer.
- Instance: `devel_9_1`, VCF Operations 9.1.1.0 (all writes). `devel` 9.0.2 was read once (one `DASHBOARDS` export). `prod` was not touched.
- Question: which part of the factory's rendered AlertList config makes the `DASHBOARDS` content export return no dashboards, and what must the renderer emit instead?

> **UNSUPPORTED ENDPOINTS.** `POST /ui/dashboard.action` (`getDashboardList`,
> `getWidgetConfigs`), `POST /ui/supportLogs.action` and
> `POST /ui/problemalerts.action` are the web console's private Struts layer,
> not an API contract, and the `X-Ops-API-use-unsupported` header does not
> apply to them. Everything else used here is the supported `/api/*` surface
> (`/api/content/operations/import|export`, `/api/auth/users`). No
> `/internal/*` endpoint was used. Both OpenAPI specs were grepped; neither
> describes widget config.

## Answer

The culprit is the **key names inside the `resource` array**, nothing else.

`_alert_list_widget` in `src/vcfcf_core/dashboards/render.py` emits, for
`pin_to_world: true`:

```json
"resource": [{"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}]
```

That is a hybrid no product dashboard uses: the **array** form with the
**object** form's key names. The exporter walks an AlertList's `resource`
array and reads `id` from each element. There is none, so it throws, and the
export of every dashboard of that owner is dropped:

```
2027-01-01T03:01:56.556Z ERROR view-bridge ... [com.vmware.vcops.bridge.plugin.server.BackupRestoreManager.backupData]
 - BackupRestoreManager.backupContentData failed to export Dashboards for user 33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348. Error: JSONObject["id"] not found.
```

The same line appears in `view-bridge-<node>.log` at every failed export of
the previous day's bisection (02:01:38Z, 02:01:42Z, 02:01:53Z, 02:30:37Z,
02:31:14Z, 02:41:49Z, 02:41:55Z, 02:51:39Z). The export task still reports
`state: FINISHED`, `errorCode: NONE`, `errorMessages: []`.

Depth, criticality, status, `selfProvider: false` and the World pin as such
are not involved (section 3).

## 1. The shapes the product uses (measured)

Tally of `config.resource` in the `ALL`-scope `DASHBOARDS` export of
`devel_9_1` (234 dashboards) and `devel` (234 dashboards). Counts are
`devel_9_1` / `devel`.

| Widget type | Form | Keys | Count |
|---|---|---|---|
| AlertList | array | `id`, `name` | 1 / 0 |
| HealthChart | array | `id`, `name` | 43 / 44 |
| Heatmap | array | `id`, `name` | 6 / 7 |
| MetricChart | array | `id`, `name` | 3 / 3 |
| ParetoAnalysis | array | `id`, `name` | 20 / 20 |
| Scoreboard | array | `id`, `name` | 8 / 7 |
| View | object | `resourceId`, `resourceName` (+ `id` on most) | 318 / 317 |
| ProblemAlertsList | object | `resourceId`, `resourceName` | 15 / 15 |
| IntSummary* | object | `resourceId`, `resourceName` | 8 / 8 |
| TopologyGraph | object | `resourceId`, `resourceName` or `resourceName` only | 4 / 4 |

**Rule: an array element is `{id, name}`; an object is
`{resourceId, resourceName}`.** No stock widget mixes them. The factory
AlertList render is the only place in `render.py` that writes `resourceId`
inside an array (line 2334); the other four `"resourceId": f"resource:id:..."`
sites (lines 1618, 1853, 2396, 2451) write objects.

The 31 AlertList widgets on `devel_9_1`: 25 with `selfProvider: false` and
`resource: []`, 2 with `selfProvider: true` and `resource: []`, 3 with no
config keys at all, and one pinned, which is the product's own ground truth:

```json
Protection and Recovery/vSAN Snapshots and Replication, "Alert List (for Selected Protection Group)"
"resource": [{"id": "resource:id:21_::_", "name": "vSAN Snapshots and Replication World"}],
"selfProvider": {"selfProvider": false}, "mode": "all", "depth": 1,
"relationshipMode": {"relationshipMode": 0}, "refreshContent": {"refreshContent": true}
```

The console's own code agrees (9.1.1, fetched from the instance):

- `/ui/js/widgets/AlertList.js` `loadData`: for an array it reads
  `resources_[i].id`; for an object it reads `resources_.resourceId`.
- Editor class `Ext.vcops.dashboard.widget.editor.AlertList`
  (`/ui/dist/js/app.part6.min.js`): `widgetConfigLoaded` converts an object to
  `[{id: i.resourceId, name: i.resourceName}]`; `getWidgetConfig` saves
  `mode = "resource"` when "selected objects" is chosen, else `"all"`, and
  `resource = resourceGrid.getValue()` (an array of `{id, name}`). "Selected
  objects" is only available when the widget is a self provider.

**The product UI was not driven.** This agent has no browser tool, so no
AlertList was authored in the editor. The ground truth above is the stock
pinned AlertList that ships on 9.1.1, the editor's source, and the imports in
section 3 that reproduce the editor's output.

## 2. The failing config (measured)

As rendered from `content/dashboards/morning_coffee.yaml`, widget
`active_alerts`:

```json
{
  "refreshInterval": 300,
  "resource": [{"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}],
  "refreshContent": {"refreshContent": false},
  "relationshipMode": {"relationshipMode": [-1, 0]},
  "selfProvider": {"selfProvider": false},
  "title": "Active Critical and Immediate Alerts",
  "mode": "all",
  "filterMode": "tagPicker",
  "tagFilter": null,
  "depth": 10,
  "customFilter": {"filter": [], "excludedResources": null, "includedResources": null},
  "criticalityLevel": [3, 4],
  "type": [],
  "status": [0],
  "state": [],
  "alertImpact": [],
  "alertAction": [],
  "alertDefinitions": []
}
```

Once built, `getWidgetConfigs` returns it with the placeholder replaced by the
World's UUID and the wrong key kept:

```json
"resource": [{"resourceId": "6d336ef2-f3a9-4777-a9c2-e7a373ab4e61", "resourceName": "vSphere World"}]
```

The import replaces the placeholder string wherever it finds it, so the
import succeeds and the widget draws. Only the export cares about the key.

## 3. Experiments (measured, devel_9_1)

Each row is a throwaway dashboard with one AlertList, imported through
`POST /api/content/operations/import` with an `entries.resource[0]` row for
`VMWARE / vSphere World`, left until `getDashboardList` said
`isLoading: false`, then exported (`scope: ALL`, `contentTypes: [DASHBOARDS]`).
Baseline before and after every row: 234 dashboards.

| # | `resource` | `selfProvider` | `mode` | Other | Export after build |
|---|---|---|---|---|---|
| control | `[{"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}]` | false | all | depth 10, crit [3,4], status [0] | **broken** (0 dashboards), recovered on delete |
| A | `[{"id": "resource:id:0_::_", "name": "vSphere World"}]` | false | all | identical to control | works, 235 |
| B | `[{"id": "resource:id:0_::_", "name": "vSphere World"}]` | true | resource | identical to control | works |
| C | `{"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}` (object, not array) | false | all | identical to control | works |
| D | as control | false | all | the `compliance-overview.yaml` render: depth 5, crit [2,3,4], type ["15_21"], status [] | **broken**, recovered on delete |

A differs from the control in the two key names only, so the key names are
the cause. D differs from the control in depth, criticality, type and status
and still breaks, so those are not. B, C and D were installed together (B was also run alone, with the same
result); the export was broken, deleting D alone restored it with B and C still installed
and built.

Round trip of the working forms: the built config carries the World UUID
under the same key it was imported with (`id` for A and B, `resourceId` for
C), and the export writes it back as `resource:id:0_::_` with a matching
`entries.resource` row. So A, B and C all survive export and re-import.

## 4. Timing caveat (measured)

A dashboard import lands deferred: the export taken right after it shows the
new dashboard with `importComplete: false` and `config: {}` on its widgets
(`entryKeys` holds what it waits for). In that state the export works, so
**a check made before the dashboard is built passes falsely.**

The build is a periodic server job, not a fixed delay after the import. Build
or first-failure times seen over two days: 02:01:38, 02:30:37, 02:41:49,
02:51:39, 03:01:5x, 03:12:0x, 03:41:5x UTC, that is about every ten minutes at
minute `x1:40` to `x2:10`. Waits from import to `isLoading: false` in this
session: 390 s, 246 s, about 570 s, 290 s. Calling `getDashboardConfig` and
`getWidgetConfigs` on the dashboard every 45 s did not bring the build
forward. The export broke on the first export after `isLoading: false` in
both failing runs, and recovered on the first export after the delete.

So: wait for `isLoading: false` (allow 12 minutes), then export.

## 5. Scope of the breakage (measured)

**Owner-wide, not instance-wide.** With the control installed and the export
broken, a temporary local user (`Administrator` role) was created and one
dashboard imported under it. The export then contained
`dashboards/<temp user id>` with that one dashboard and no
`dashboards/<admin id>` entry at all. The log line names the user
("failed to export Dashboards for user ..."). The admin's
`dashboardsharings/<admin id>` entry was still written.

A trap in that state: the zip's `configuration.json` said

```json
{"dashboardsByOwner": [{"owner": "<admin id>", "count": 235}, {"owner": "<temp user id>", "count": 1}], "type": "ALL", "dashboards": 236}
```

while the zip held one dashboard. **`configuration.json` counts what should
be exported, not what is in the zip.** With a single owner and a broken
export it shrinks to `{"type": "ALL"}`.

Every dashboard the owner has is lost from the export, stock ones included.
On a lab where everything is owned by `admin`, that is every dashboard on the
instance.

## 6. Who is affected

`pin_to_world: true` is the only path that produces the bad shape. Users of it
in this repo and the managed paks (`grep -R pin_to_world`):

| File | State |
|---|---|
| `content/dashboards/morning_coffee.yaml` | affected (the reported case) |
| `content/dashboards/morning_coffee_pin_probe.yaml` | affected |
| `content/sdk-adapters/compliance/dashboards/compliance-overview.yaml` ("Compliance Fleet Overview", widget "Fleet Compliance Alerts") | affected when installed (row D). It is **not bundled**: the compliance pak dropped it from `bundled_content` at build 57, and it is on neither `devel_9_1` nor `devel`. An instance that still carries the dashboard from a build 56 or earlier pak would have the broken export. Not checked on any other instance. |
| `tests/fixtures/dashboards/alertlist_corpus.yaml` | fixture; encodes the wrong shape as expected |

Not affected (measured, both instances): every AlertList currently installed
on `devel_9_1` and `devel` has `resource: []`, `resource: null`, or the stock
`{id, name}` array, and both instances export 234 dashboards. That covers the
five bundled compliance dashboards with an AlertList (Environment Overview,
ESX Hosts, vCenter & Networking, VMs, World Summary: all `selfProvider: false`,
`resource: []`) and the two vCommunity dashboards (VM Performance 2.0, vSphere
Cluster Performance 2.0: `resource: []`).

Not measured: whether 8.18.7 and 9.0.2 exporters throw the same way (`devel`
was read-only and has no such widget), and 9.1.2.

## 7. What the renderer must emit

Minimum change, proven by row A. Same widget, two key names changed:

```json
"resource": [{"id": "resource:id:N_::_", "name": "vSphere World"}]
```

Full working config (row A, exports and round-trips):

```json
{
  "refreshInterval": 300,
  "resource": [{"id": "resource:id:0_::_", "name": "vSphere World"}],
  "refreshContent": {"refreshContent": false},
  "relationshipMode": {"relationshipMode": [-1, 0]},
  "selfProvider": {"selfProvider": false},
  "title": "Active Critical and Immediate Alerts",
  "mode": "all",
  "filterMode": "tagPicker",
  "tagFilter": null,
  "depth": 10,
  "customFilter": {"filter": [], "excludedResources": null, "includedResources": null},
  "criticalityLevel": [3, 4],
  "type": [],
  "status": [0],
  "state": [],
  "alertImpact": [],
  "alertAction": [],
  "alertDefinitions": []
}
```

with, in the bundle's `entries`:

```json
"resource": [{"resourceKindKey": "vSphere World", "internalId": "resource:id:0_::_",
              "adapterKindKey": "VMWARE", "identifiers": [], "name": "vSphere World"}]
```

Two more things `tooling` needs to know before touching it.

**7a. The index is hard-coded and the entry is not registered (read from
`render.py`, not exercised live).** `_alert_list_widget` writes
`resource:id:0_::_` literally and takes no `resource_index`. The
`resource_index` loop in `render_dashboards_bundle_json` does not register
anything for an AlertList (its comment says AlertList uses `resource: []`).
So the pin points at whatever another widget in the same bundle put in slot 0.
In yesterday's AlertList-only copy the World row existed only because a
sibling dashboard in the same import pinned a View to the World. A bundle
whose only pin is the AlertList has no `entries.resource` at all, and a bundle
whose slot 0 is another resource (for example a resource-mode Scoreboard)
pins the AlertList to that resource. What the importer does with a
placeholder that has no entry was not tested. The fix should register
`("VMWARE", "vSphere World", "vSphere World")` in `resource_index` when
`pin_to_world` is set and render the real slot, as the View and
ProblemAlertsList paths do.

**7b. In `mode: "all"` the pin does not scope the list (inferred from the
client code, plus a measured server replay).** `AlertList.js` `loadData` reads
`config.resource` only when `config.mode === "resource"`; otherwise it sends
no `resourceIds`. Replaying the widget's own query
(`POST /ui/problemalerts.action`, `mainAction=getAlertsGroups`,
`groupBy=problemDefinitionId`, `contentFilter` with `criticality: [3,4]`,
`alertStatus: [0]`, `isWidget: true`) on `devel_9_1`:

| `resourceIds` | depth | `relationshipMode` | Alert groups returned |
|---|---|---|---|
| none (what `mode: all` sends) | 10 | [-1, 0] | 32 |
| [vSphere World] | 10 | [-1, 0] | 25 |
| [vSphere World] | 5 | [-1, 0] | 25 |
| [vSphere World] | 1 | [-1, 0] | 1 |

So today's `pin_to_world` widget lists every matching alert on the instance
(32 groups here), not only those under vSphere World (25): objects outside
the vSphere tree are included. The browser request itself was not observed
(no browser), which is why this is marked inferred.

That makes the fix a choice for the orchestrator, both options proven to
export:

- **Keep today's behaviour** (instance-wide list, draws without an
  interaction): row A. Two key names. `resource: []` with the same
  `selfProvider: false` would send the same query by the client code, but the
  original reason for the pin (`selfProvider: true` + `resource: []` never
  queried, `knowledge/lessons/heatmap-empty-groupby-crashes-renderer.md`) was
  not re-tested here, so row A is the one with evidence.
- **Make the pin real** (only alerts under vSphere World to `depth`): row B,
  the shape the editor saves for "selected objects":
  `"selfProvider": {"selfProvider": true}`, `"mode": "resource"`,
  `"resource": [{"id": "resource:id:N_::_", "name": "vSphere World"}]`. This
  changes what the widget shows (25 groups instead of 32 here) and whether it
  renders alerts in the browser was not observed.

Also update: the `pin_to_world` comment in
`src/vcfcf_core/dashboards/loader.py` (`AlertListConfig`), the
`_alert_list_widget` docstring, `tests/fixtures/dashboards/alertlist_corpus.yaml`
and any test asserting the old shape. The claim in those comments that the
shape "mirrors the sdwan ProblemAlertsList corpus pattern" is the origin of
the bug: ProblemAlertsList uses the object form, and its keys were copied into
an array.

## 8. Checks that would have caught it

1. **Static, at validate or render time (cheapest).** For every rendered
   widget: if `config.resource` is an array, every element must have `id` and
   `name` and must not have `resourceId`; if it is an object, it must have
   `resourceId`. This is the rule in section 1 and needs no instance.
2. **Post-install, on the instance.** After the import, wait until every
   imported dashboard lists with `isLoading: false` (allow 12 minutes; an
   earlier check passes falsely), run a `DASHBOARDS` export, and assert that
   the zip contains a `dashboards/<owner id>` entry whose `dashboard.json`
   lists every dashboard id just installed. Count dashboards in the zip; do
   not trust `state: FINISHED`, `errorCode: NONE` or the counts in
   `configuration.json` (section 5).
3. **Cheaper proxy for the same thing.** Compare the owner's dashboard count
   in the export before the install and after the build; a drop to zero, or
   a missing owner entry, is this failure.
4. **Log signature**, when the Support Logs browser is reachable:
   `failed to export Dashboards for user` in the `VIEW_BRIDGE` log
   (`POST /ui/supportLogs.action`, `mainAction=searchLogFileContents`,
   `logType=VIEW_BRIDGE`, search token `ERROR`, filter client-side).

## 9. Recovery on an instance that has it

Delete the offending dashboard. The next export is whole again (measured
three times, within seconds). Nothing else needs repair: the other
dashboards were never damaged, only left out of the export. Anything that
depends on an export (backup, `/extract`, the installer's import-honesty
checks, content migration) silently saw no dashboards while it was installed.

## 10. Not determined

- The Java stack behind the log line (the log prints the message only).
- Behaviour on 8.18.7, 9.0.2 and 9.1.2.
- What a `pin_to_world` AlertList does when the bundle has no
  `entries.resource` row for slot 0 (section 7a).
- Whether `alertDefinitions` as `[{"id": ...}]` objects (what the renderer
  writes) behaves like the bare strings stock dashboards carry
  (`"alertDefinitions": ["AlertDefinition-..."]` on License Server Health).
  Not part of this defect; seen while reading.
- A browser view of rows A and B.

## Clean-up

Created and removed on `devel_9_1`: six throwaway dashboards
(`[VCF CF] zz alertlist ...`), one more under a temporary owner, and the temporary local user `zz-alertlist-probe` (deleted, `GET`
answers 404). Final `DASHBOARDS` export: 234 dashboards, the same id set as
the baseline taken before the first write. No view, super metric or policy
was touched. `devel`: one export, nothing written. `prod`: not contacted.

## Resolution (tooling, 2027-01-01)

Section 7's second option was taken: `pin_to_world` renders row B
(`selfProvider: true`, `mode: "resource"`, `resource: [{id, name}]`), with
vSphere World registered in `resource_index` so the slot is real and
`entries.resource` carries the row (7a). The renderer now refuses any
widget `resource` that mixes the two forms (check 1 of section 8), and
`vcfcf_dashboards sync --verify-export` is check 2. Current description:
`knowledge/context/api-surface/widget_types_survey.md` §AlertList and
`knowledge/context/api-surface/dashboard_import_two_phase_materialization.md`.
Row B was then confirmed against a widget authored in the 9.1.1 editor
(same `selfProvider`, `mode` and element; the element's key order there is
`name`, `id`, which the renderer follows). The exported config is recorded
in the survey section.
