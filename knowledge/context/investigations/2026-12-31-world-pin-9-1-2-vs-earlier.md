# vSphere World pins on dashboard widgets: 9.1.2 against 9.1.1 and earlier

- Date: 2026-12-31 (api-explorer), about 13:30 to 14:30 America/Chicago.
- Question: what behaves differently for a vSphere World pin on a dashboard
  widget on VCF Operations 9.1.2 compared with 9.1.1 and earlier? The session
  that first saw a difference left no record, so the symptom had to be
  rediscovered.
- Short answer: **the symptom was not reproduced.** Everything that can be read
  without writing to the 9.1.2 instance is the same on 9.1.2 as on 9.1.1. The
  one apparent exception turned out to be inventory, not version (section 6).
  The factory dashboards are
  not installed on the only 9.1.2 instance, and the UI session reads on that
  instance were blocked, so two comparisons could not be made (section 8).
  Two leads are worth Scott's eye: section 5 (the factory Scoreboard and
  Heatmap "pins" are not emitted) and section 6 (a world-pinned View over a
  kind with no objects says "not applicable", which prod hits and the devel
  labs do not).

> **UNSUPPORTED ENDPOINTS.** `GET /suite-api/internal/views/{id}/data/export`
> needs the header `X-Ops-API-use-unsupported: true` and may change without
> notice. `POST /ui/dashboard.action` (`getDashboardList`, `getWidgetConfigs`),
> `POST /ui/utility.action` (`getTopImportantMetrics`) and
> `POST /ui/widgetScoreboard.action` (`getMetricValues`) are the web console's
> private Struts layer, not an API contract. All were used here only to read.

## Instances

| Profile | Version (measured, `GET /api/versions/current`) | Posture | State today |
|---|---|---|---|
| `prod` | 9.1.2.0 build 25946717 | read-only: GETs and content exports only | Suite API fine; UI session not obtained (section 8) |
| `devel_9_1` | 9.1.1.0 build 25795063 | destructible | node status `OFFLINE` (503) at first read, `ONLINE` a few minutes later; used after that. Restored from a backup today, so its content may predate recent installs |
| `devel` | 9.0.2.0 build 25431135 | destructible | fine |
| `devel_8_18` | 8.18.7 build 25423534 | destructible | fine |

Nothing was created, imported, edited or deleted on any instance. Calls made:
`GET /api/...`, `POST /api/content/operations/export` (scope `ALL` and
`CUSTOM`, types `DASHBOARDS` and `VIEW_DEFINITIONS`; an export creates no
content), the internal view render, UI logins and UI reads on the three
non-prod instances, and unauthenticated GETs of the consoles' static
JavaScript. One side effect on prod is recorded in section 8.

## 1. Presence of the candidate dashboards

Measured from the `ALL`-scope `DASHBOARDS` export on each instance and, on the
three non-prod instances, `getDashboardList`.

| Dashboard (id) | prod 9.1.2 | devel_9_1 9.1.1 | devel 9.0.2 | devel_8_18 8.18.7 |
|---|---|---|---|---|
| `[VCF CF] CPU Allocation vs Contention` (`4eef8953-278f-4f81-9d57-81264406d155`) | absent | present, `importComplete: true`, `isLoading: false` | present, same | absent |
| `[VCF CF] Allocation Capacity by Cluster` (`eb613c84-cee6-498b-9e19-fd0f68e4cf2a`) | absent | present, same | present, same | absent |
| `[VCF CF] Fleet Capacity & Rightsizing` (`762fc025-1609-4e9c-9612-a5d0232b77bc`) | absent | absent (restore point may be older; not evidence of a failed import) | present, same | absent |

Prod holds 163 dashboards, all owned by `admin`, and no factory dashboard of
any name. Its only two non-stock dashboards are `License Server Health` and
`vRealize Operations/VCF Operations Health`. The factory views are absent on
prod too: the internal render answers 400 "No appropriate view definition is
found" for `2e9f8b41-...`, `8d945b7c-...` and `0a1c11af-...`.

Consequence: **no factory dashboard exists on 9.1.2 to compare.** Whatever was
seen during authoring was either seen on a 9.1.2 install that has since been
removed, or was seen somewhere other than a factory dashboard on prod.

## 2. The vSphere World resource (measured, `GET /api/resources`)

| | prod 9.1.2 | devel_9_1 9.1.1 | devel 9.0.2 | devel_8_18 8.18.7 |
|---|---|---|---|---|
| Resources of `VMWARE / vSphere World` | 1 | 1 | 1 | 1 |
| Identifier | `5c125f74-f779-4d3b-8e2f-5c12819c5df4` | `6d336ef2-f3a9-4777-a9c2-e7a373ab4e61` | `ba1fe374-23fa-4584-9ca5-705cf1c637b0` | `77497da5-2a29-41e5-9510-682f38a7897a` |
| Display name | `vSphere World` | same | same | same |
| `resourceIdentifiers` | `[]` | `[]` | `[]` | `[]` |
| Resources named exactly `vSphere World` | 1 | 1 | 1 | 1 |
| Children (`relationships?relationshipType=CHILD`) | 3 `VMwareAdapter Instance` | 4 | 3 | 3 |
| Parents | none | none | none | none |
| Traversal specs rooted at `VMWARE / vSphere World` | `vSphere Hosts and Clusters`, `vSphere Storage`, `vSphere Networking` | same three | same three | same three |

There is one world on every version, with the same kind key, the same display
name and the same shape of hierarchy. A second kind, `VMWARE / vSphere Private
World` (one resource, display name `vSphere Private World`), exists on all four
versions; it is not new in 9.1.2 and its name does not collide with the pin
name. Other "world" objects on prod (`VCF World`, `vSAN World`, `NSX World`,
`Supervisor World`, `VRMS World`, `vSAN Snapshots and Replication World`, and
the `Container / Environment` groups `VCF Management World`, `VCF Workload
World`, `Operating System World`) all have different names and kinds. The
multiple-world hypothesis is ruled out on this lab.

## 3. Stored pin format: stock dashboards as the control

Measured from the `ALL`-scope `DASHBOARDS` export. Every widget whose config
references the `vSphere World` entry of `entries.resource[]` was compared by
dashboard id and widget id, after normalising the per-export index in
`resource:id:N_::_`, `resourceKind:id:N_::_` and `Ext...Resource-N`.

| Pair | Widgets present on both | Byte-identical after normalising |
|---|---|---|
| prod 9.1.2 vs devel_9_1 9.1.1 | 225 | 225 |
| devel_9_1 9.1.1 vs devel 9.0.2 | 272 | 272 |
| prod 9.1.2 vs devel 9.0.2 | 216 | 216 |
| prod 9.1.2 vs devel_8_18 8.18.7 | 208 | 205 (the 3 differences are a renamed metric label, a retitled view and one rebuilt ResourceList; none touches a pin key) |

The pin shapes the product ships are the same on all four versions:

```
View (pinned)        "selfProvider": {"selfProvider": true},
                     "resource": {"resourceId": "resource:id:N_::_",
                                  "resourceName": "vSphere World",
                                  "resourceKindId": "002006VMWAREvSphere World",
                                  "traversalSpecId": "<see below>",
                                  "id": "Ext.vcops.chrome.model.Resource-N"},
                     "traversalSpecId": null
HealthChart          "selfProvider": {"selfProvider": true}, "mode": "resource",
                     "resource": [{"id": "resource:id:N_::_", "name": "vSphere World"}]
Scoreboard (pinned)  "selfProvider": {"selfProvider": true},
                     "resource": [{"id": "resource:id:N_::_", "name": "vSphere World"}],
                     metric.mode "resourceKind"
Scoreboard (by row)  "selfProvider": {"selfProvider": true}, "resource": [],
                     metric.mode "resource", each row carrying "resourceId": "resource:id:N_::_"
IntSummary*          "resource": {"resourceId": "resource:id:N_::_", "resourceName": "vSphere World"}
entries.resource[]   {"resourceKindKey": "vSphere World", "adapterKindKey": "VMWARE",
                      "identifiers": [], "name": "vSphere World", "internalId": "resource:id:N_::_"}
```

Nested `config.resource.traversalSpecId` on stock world-pinned View widgets,
prod 9.1.2: `vSphere Hosts and Clusters-VMWARE-vSphere World` 121, empty
string 44, `vSphere Networking-VMWARE-vSphere World` 13,
`vSphere Storage-VMWARE-vSphere World` 10. The same four values, in almost the
same proportions, on 8.18.7 (121 / 45 / 13 / 6). No new key and no missing key
on 9.1.2.

Verdict (measured): **9.1.2 did not change the export wire format of a world
pin.** The factory's output (`resource:id:0_::_`, `resourceName: "vSphere
World"`, `resourceKindId: "002006VMWAREvSphere World"`, nested
`traversalSpecId: ""`) is one of the shapes 9.1.2 itself ships (44 stock View
widgets).

An aside that is not 9.1.2-specific: `entries.resource[]` on prod has two
entries, and on devel_9_1 one, that carry only `identifiers` and `internalId`
(no name, no kinds). They belong to the stock `VCF Management Services`
dashboard, whose View widgets say `resourceName: "Universe"`. Present on 9.1.1
as well, so not a 9.1.2 change.

## 4. Materialized pins on the factory dashboards (9.1.1 and 9.0.2 only)

Measured with `getWidgetConfigs` on devel_9_1 and devel. Both dashboards that
exist on both instances are identical apart from the world's own UUID:

```
View "Cluster CPU Allocation vs Contention" / "Cluster Allocation: Planned vs Actual"
  "selfProvider": {"selfProvider": true},
  "resource": {"resourceId": "<that instance's vSphere World UUID>", "traversalSpecId": "",
               "resourceName": "vSphere World", "resourceKindId": "002006VMWAREvSphere World",
               "id": "Ext.vcops.chrome.model.Resource-1"},
  "traversalSpecId": null
Scoreboard "Fleet Allocation"
  "selfProvider": {"selfProvider": true}, "resource": [],
  metric.mode "resourceKind", resourceKindId "002006VMWAREvSphere World"
Heatmap (all)
  "selfProvider": {"selfProvider": true}, "resource": [], "mode": "all", "depth": 10
```

The placeholder `resource:id:0_::_` resolved to the real UUID on both. The same
read on prod was not possible (no dashboard, no UI session).

## 5. The factory Scoreboard and Heatmap carry no pin at all

This is not a version difference; it is what makes those widgets the likeliest
place for one to show.

Measured, devel and devel_9_1, and by reading
`src/vcfcf_core/dashboards/render.py` `_scoreboard_widget`: a Scoreboard
authored with `self_provider: true` and `pin: {VMWARE, vSphere World}` renders
`"selfProvider": true, "resource": []`. The pin is emitted only when the YAML
also sets `pin_resource: true`, which none of the three candidate dashboards
does (`knowledge/context/wire-formats/dashboard_fidelity_wire_format.md`
records this as "off by default because repo Scoreboards carry a pin the
renderer has never emitted"). Heatmaps always render `"resource": []` with
`mode: "all"`.

So the Scoreboard works by a fallback, not by a pin. From the console's own
`/ui/js/widgets/Scoreboard.js` (identical on 9.1.1 and 9.1.2): a self-provider
Scoreboard in `resourceKind` mode takes `config.resource`, and because an empty
array is truthy it calls `utility.action getTopImportantMetrics` with
`resources=[]`. The server then decides what an empty resource list means.

Replayed on three versions (measured), `summary|total_number_clusters` on
`002006VMWAREvSphere World`, `relationshipMode 0`, `depth 1`:

| `resources` sent | devel_9_1 9.1.1 | devel 9.0.2 | devel_8_18 8.18.7 | prod 9.1.2 |
|---|---|---|---|---|
| `[]` (what the factory Scoreboard sends) | 1 row, the world | 1 row, the world | 1 row, the world | not measured |
| `[{id: <world>, name: "vSphere World"}]` (the stock pinned shape) | 1 row, the world | same | same | not measured |
| omitted | 1 row, the world | same | same | not measured |

On 9.1.1 and earlier, an empty list means "every object of the metric's kind",
and since there is one vSphere World the tile shows the right number. **If
9.1.2's server treats an empty list differently, the factory Scoreboard would
be empty while every stock world Scoreboard still worked**, because stock
Scoreboards send the world. That is an inference: it is the one place where the
factory depends on behaviour no stock dashboard exercises, and it could not be
measured on 9.1.2.

Heatmap `mode: "all"` is different: it is the stock shape for "all objects of
this kind" (65 of 70 live Heatmaps), and `Heatmap.js` is byte-identical on
9.1.1 and 9.1.2. No exposure there.

## 6. Behaviour: rendering world-pinned views

Measured with `GET /internal/views/{id}/data/export?resourceId=<world>`, with
and without `traversalSpec=<the widget's nested spec string>`.

Factory views, pinned as the factory pins them (no spec) and with the Hosts and
Clusters spec:

| View | devel_9_1 9.1.1 (9 clusters) | devel 9.0.2 (3 clusters) | prod 9.1.2 |
|---|---|---|---|
| `[VCF CF] Cluster CPU Allocation vs Contention` (`2e9f8b41-...`) | 200, 9 rows, both ways | 200, 3 rows, both ways | view not installed |
| `[VCF CF] Cluster Allocation Planned vs Actual` (`8d945b7c-...`) | 200, 9 rows, both ways | 200, 3 rows, both ways | view not installed |
| `[VCF CF] Cluster Capacity Breakdown` (`0a1c11af-...`) | view not installed | 200, 3 rows, both ways | view not installed |
| stock `vSphere Cluster Performance List` (`d8a3767e-...`) | 200, 9 rows, both ways | 200, 3 rows, both ways | 200, 8 rows (8 clusters), both ways |

Stock views, all 164 distinct (view, spec) pairs that the stock dashboards pin
to vSphere World on prod, devel and devel_8_18: every one answered with the
same status class on all three, except those below. Row counts differ only
where the view filters on inventory state (powered-off hosts, small clusters,
GPU clusters), which is data, not format. An empty nested spec and a named spec
gave the same result for the same view on every version.

**One apparent difference, traced to inventory and not to the version
(measured):**

| Stock view, pinned to vSphere World by stock dashboard `Configuration/Overview/Workload Management Configuration` | prod 9.1.2 | devel_9_1 9.1.1 | devel 9.0.2 | devel_8_18 8.18.7 |
|---|---|---|---|---|
| `Namespace Config Status` (`ba7393a2-ee83-4acd-b765-138051a56557`) | **400** "The specified view is not applicable to the specified resource(s)" | 200 | 200 | 200 |
| `Namespace Configuration Summary` (`ae322ab0-20fc-4538-bae6-eaacbf7118a9`) | **400**, same message | 200 | 200 | 200 |

The dashboard's stored pin is identical on all four versions, and so is the
view definition: the `ALL`-scope `VIEW_DEFINITIONS` export shows subject
`VMWARE / NamespaceV2` for both views on 9.1.2 and on 9.1.1. What differs is
the inventory: prod has 0 `NamespaceV2` resources, devel_9_1 and devel have 13.

Tested as a rule on both 9.1.x instances, using stock views with a single
VMWARE subject kind rendered against the world:

| Subject kind has | prod 9.1.2 | devel_9_1 9.1.1 |
|---|---|---|
| at least one resource | 200 for 25 of 25 views | 200 for 25 of 25 |
| zero resources | 400 "not applicable" for 22 of 25; 200 with no rows for 3 (subject `Pod`) | 400 "not applicable" for 10 of 10 |

Zero-resource VMWARE kinds on prod: `CustomDatacenter`, `NamespaceV2`, `Pod`,
`StoragePod`, `SupervisorCluster`, `VRMS Site`. On devel_9_1:
`CustomDatacenter`, `StoragePod`, `VRMS Site`.

So **a world-pinned View whose subject kind has no objects on the instance
answers "view is not applicable" instead of an empty list, on 9.1.1 as well as
9.1.2.** It looks like a version difference when the two instances being
compared hold different inventory, and prod is the instance with the thinner
Supervisor inventory. This is the best candidate found for what was noticed:
the same pinned widget working on a 9.1.1 or 9.0.2 lab and showing "not
applicable" on prod, for a reason that is the lab and not the release. It
would not affect the three candidate dashboards' own cluster views, since
every instance has clusters. Why three `Pod` views answer 200 was not chased.

## 7. Client code: what changed between 9.1.1 and 9.1.2

The console serves its widget JavaScript without a session, so the code that
reads a pin could be compared directly (measured, md5 and module-level diff).

- Byte-identical on 9.1.1 and 9.1.2: `/ui/js/widgets/View.js`, `Scoreboard.js`,
  `Heatmap.js`, `HealthChart.js`, `ProblemAlertsList.js`, `ResourceList.js`,
  `ResourceRelationshipAdvanced.js`, `IntSummaryAlertVolume.js`,
  `MetricChart.js`, `ParetoAnalysis.js`, `PropertyList.js`, `TextDisplay.js`.
- `/ui/js/widgets/AlertList.js` differs by one guard: on a home dashboard it no
  longer calls `updateQueryParams()`. Not pin related.
- `/ui/dist/js/app.part0..6.min.js`: 128 of 2,217 modules differ. None of the
  differences touches pin, self-provider or resource resolution. The ones in
  dashboard code:
  - `dashboard/Dashboard.js`: `getWidgetConfigs` and `saveTabConfig` now send
    `isTemplate: this.isTemplate` where 9.1.1 sent `isTemplate: this.singleView`;
    `saveTabConfig` returns early for `wrapperMode`, `singleView` or a home
    dashboard; a disabled navigation target shows a message; a pasted widget is
    placed below the lowest existing widget instead of at row 1.
  - `components/Scoreboard.js`: the tile link is HTML-encoded and opened only
    for `http:`, `https:` or `mailto:`.
  - `components/Dashboard.js`, `HeatMapConfigPanel.js`, `GridsterPanel.js`,
    `DashboardViewer.js`, `ManageDashboardUtil.js`, `ExpressDashboard.js`:
    layout, encoding and listener fixes.

The `isTemplate` change is worth remembering for Summary-tab dashboards
(`knowledge/context/api-surface/summary_dashboard_pak_binding.md`): on 9.1.1 a
single-view dashboard was always read as a template, on 9.1.2 only a real
template is. It does not affect a normal dashboard's world pin.

Verdict (measured for the client, inferred for the whole): any 9.1.2
difference in world-pin behaviour is server-side, in the import's phase-2
resolution or in a data action, not in how the browser reads the pin.

## 8. What could not be determined, and why

1. **How a factory world-pinned dashboard imports and materializes on 9.1.2.**
   No factory dashboard is on prod and an import is a write. To settle it,
   one of these is needed, and the choice is Scott's:
   - import one throwaway dashboard on prod (one self-provider View pinned to
     vSphere World on a stock view, one Scoreboard with `resource: []`, one
     Scoreboard with the stock pinned shape), read `getWidgetConfigs` until
     `isLoading: false`, then delete it; or
   - upgrade `devel_9_1` to 9.1.2 (it was restored today, so a way back
     exists) and run the same probe there with no prod write at all. This is
     the better option.
2. **What `getTopImportantMetrics` returns for `resources=[]` on 9.1.2**
   (section 5). It is a read, but it needs a UI session on prod.
3. **The materialized (real-UUID) form of stock world pins on 9.1.2**, for the
   same reason.
4. **Why the UI session on prod was not obtained.** The first factory UI login
   on prod (`VCFOpsUIClient.login()`) got `ok` from the login POST and then
   failed with "Failed to decode the OPS_SESSION cookie ... UnicodeDecodeError".
   Because `login()` raises before it returns the session, that session was
   never logged out. Every later attempt (three, spread over about 35 minutes)
   answered `concurrentSessionDetected`. The factory never forces a login and
   this investigation did not either, since forcing would end whichever admin
   session holds the slot. So it is not known whether the cookie failure is a
   9.1.2 change in `OPS_SESSION` (the same code logs in to 9.1.1, 9.0.2 and
   8.18.7 today) or a one-off. **If it is a 9.1.2 change, every factory path
   that uses the UI session is broken on 9.1.2**: dashboard and view delete,
   dashboard listing, summary binding, and the materialization reads.
   `components/SessionProvider.js` is byte-identical on 9.1.1 and 9.1.2, which
   argues against a format change, but does not settle it.
   Side effect to know about: an `admin` UI session on prod was left open by
   that first attempt and will expire on the console's inactivity timeout. No
   content was touched.
5. **Whether the original observation was in a browser.** A rendering
   difference that the server reads do not show (for example a pinned View
   that shows "Select the widget source" until first refresh) needs a
   Playwright pass on 9.1.2 against an installed dashboard.

## 9. Is `render.py` the cause?

Not on the evidence available. For View widgets the factory emits a shape that
9.1.2 ships itself and that renders rows on every version tested. The exposure
is the Scoreboard, where the YAML says "pinned to vSphere World" and the wire
says `resource: []`: the author's intent is not on the wire, and the widget
relies on an empty-list fallback that stock content never uses.

## 10. Recommendations

1. **Renderer (tooling, small):** emit the pin for a self-provider
   `resourceKind`-mode Scoreboard whenever the YAML carries `pin:`, that is,
   make `pin_resource` the default instead of an opt-in. The result,
   `"resource": [{"name": "vSphere World", "id": "resource:id:N_::_"}]` plus
   the `entries.resource` row, is the stock shape on all four versions
   (section 3) and returns the same row as the fallback on 9.1.1, 9.0.2 and
   8.18.7 (section 5), so it removes the dependency without changing what the
   tile shows. It changes rendered bytes for every repo Scoreboard that has a
   `pin:`, so distribution zips go stale and need the rebuild.
2. **Authoring guidance:** until then, a Scoreboard meant to show world totals
   should set `pin_resource: true`. A `pin:` on a Heatmap is decorative
   (`mode: all` ignores it); say so in the dashboard-author prompt so a design
   table that says "pinned to vSphere World" is not read as scoping the
   Heatmap.
3. **Recon guidance:** before calling a world-pinned View broken on one
   instance, count the objects of the view's subject kind there
   (`GET /api/resources?adapterKind=..&resourceKind=..&pageSize=1`). Zero
   objects gives "view is not applicable", not an empty list (section 6).
4. **Do not add a traversal spec to factory View pins.** Empty and named specs
   rendered identically for cluster-subject views on every version, 9.1.2
   included.
5. **Check the UI login on 9.1.2 first** (item 4 of section 8) the next time
   prod's admin session is free: it is cheap, read-only, and if it reproduces
   it is a bigger problem than the pin.
6. **Settle section 8 item 1 on an upgraded `devel_9_1`** rather than on prod.

## Proposed edits to existing docs (not made here)

- `knowledge/context/wire-formats/dashboard_view_pin_resolution.md`: its header
  says the 2026-08-26 probe ran on "devel (VCF Operations 9.1.1.0, profile
  `devel`)". The `devel` profile is 9.0.2.0 today; say which instance and
  version the probe really ran on, or mark the version as unverified. Add: one
  `vSphere World` per instance on 8.18.7, 9.0.2, 9.1.1 and 9.1.2, display name
  equal to the kind key on all four; `vSphere Private World` exists on all four
  and is a different kind.
- `knowledge/context/api-surface/dashboard_selfprovider_pin_wire_format.md`:
  add the four-version stock tally of nested `traversalSpecId` values and the
  statement that the pin export format is unchanged through 9.1.2. Correct
  "Passing `traversalSpec=<name>` to this internal render endpoint returns
  400": the full string `<spec name>-<adapter kind>-<root kind>` is accepted
  on all four versions; only the bare name is refused.
- `knowledge/context/wire-formats/dashboard_fidelity_wire_format.md`
  §Scoreboard: add that without `pin_resource` the widget sends `resources=[]`
  and relies on the server returning every object of the kind (measured on
  8.18.7, 9.0.2, 9.1.1; unmeasured on 9.1.2).
- `knowledge/context/api-surface/summary_dashboard_pak_binding.md`: note the
  9.1.2 client change from `isTemplate: singleView` to `isTemplate: isTemplate`
  on `getWidgetConfigs` and `saveTabConfig`.
- `knowledge/context/api-surface/dashboard_delete_api.md` (or
  `auth_source_wire_formats.md`): `VCFOpsUIClient.login()` leaks the session
  when it fails after the POST succeeded, and the leaked session then blocks
  the account with `concurrentSessionDetected` until it times out. That is a
  `tooling` fix (log out on any failure after `ok`), plus the open question of
  the cookie on 9.1.2.

## What was compared, so the original sighting can be placed

Stored pin format of 200-plus stock world-referencing widgets across four
versions; materialized pins of two factory dashboards on 9.1.1 and 9.0.2; the
world resource, its relationships and traversal specs on four versions; 164
stock world-pinned views rendered against the world on 9.1.2, 9.0.2 and 8.18.7
with and without their spec; three factory cluster views on 9.1.1 and 9.0.2;
the Scoreboard's own data read on 9.1.1, 9.0.2 and 8.18.7; the console's
widget and dashboard JavaScript on 9.1.1 against 9.1.2. If what Scott saw is
none of these, the likeliest remaining places are a browser-only rendering
difference on an installed dashboard, or the import and materialization of a
pin on 9.1.2, neither of which could be reached read-only.

## Result of the Morning Coffee rebuild (2027-01-01)

The dashboard was rebuilt from the 12-18 brainstorm mock and installed on
9.1.2, 9.1.1, 9.0.2 and 8.18.7 to give the pin a real test case.

Observed:

- A Scoreboard with `self_provider: true` and an empty `resource` list
  (the renderer default) and the same Scoreboard with the World written
  explicitly (`pin_resource: true`) rendered identical tiles and values on
  9.1.2, 9.1.1 and 9.0.2. The empty list falls back to the single World on
  9.1.2 as it does on earlier versions.
- View, AlertVolume and AlertList pins resolved to each instance's own World
  id and rendered on 9.1.2, 9.1.1 and 9.0.2. On 8.18.7 the stored pins were
  the same; nothing was seen rendered there because the UI sat on the
  first-run wizard.
- No pin behaviour differed by version in this build.

Not reproduced: the 9.1.2 difference reported around 12-20. The brainstorm
had two things this build dropped, lists fed by a click on the heatmap and
alerts on objects outside vSphere World; those remain the untested suspects.

Found instead: the pinned AlertList rendered a resource shape that broke the
product's dashboard export for the owner once the dashboard was built. That
is written up in `2027-01-01-alertlist-breaks-dashboard-export.md` and fixed
in the renderer (core 0.1.1). With the fix, the dashboard is installed on all
four instances and each instance's export holds it after two build cycles.
