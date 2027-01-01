# Finding what still uses a view or a custom group (2027-01-01, issue #396)

VCF Operations has no "where used" API for views or custom groups, and it
does not refuse to delete one that is in use. This file records how the
bundle installers (`install.py`, `install.ps1`, template 2027-01-01-3)
find referrers before an uninstall deletes a view or custom group, what
was measured, and what the method cannot see.

**Measured on** `devel_8_18` (Aria Operations 8.18.7), `devel` (VCF
Operations 9.0.2) and `devel_9_1` (9.1.1), 2027-01-01. **Not measured on
9.1.2:** the method needs a content export, which is a `POST`, and the only
9.1.2 instance was limited to `GET`s for this work. Nothing here is known
to differ on 9.1.2; nothing here is known to hold either.

## The instance does not protect them

- **Custom group.** A throwaway group A with a policy assigned to it and
  named by a relationship rule of a second group B: `DELETE
  /api/resources/groups/{A}` answered 200 and A was gone, on all three
  versions. No refusal, no warning.
- **View.** A view a dashboard widget shows is deleted by the UI delete
  call like any other; the dashboard keeps its widget, which then renders
  "The view does not exist." (the failure #396 reports).
- For contrast: a super metric in use answers 409, and a recommendation an
  alert uses answers 500 "is referenced by Alert Definition(s) [...]".
  Those two need no check of ours.

## Views: one scope-ALL content export

`POST /api/content/operations/export` with
`{"scope": "ALL", "contentTypes": ["DASHBOARDS", "REPORT_DEFINITIONS"]}`,
poll `GET /api/content/operations/export` until `state` is `FINISHED`,
download `GET /api/content/operations/export/zip`. It reads, it does not
change content (it does replace the instance's "last export"). 10 to 15
seconds on the labs (235 dashboards, 79 reports, 0.7 MB).

The zip:

| Member | Content |
|---|---|
| `<digits>L.v1` | the instance marker |
| `configuration.json` | `{"type": "ALL", "dashboards": N, "dashboardsByOwner": [{"owner": "<user uuid>", "count": n}], "reports": M}` |
| `dashboards/<owner user uuid>` | a zip (no extension) holding `dashboard/dashboard.json`: `{"entries": {"resource": [{internalId, name, adapterKindKey, resourceKindKey, identifiers}]}, "dashboards": [...]}` |
| `reports.zip` | a zip holding `content.xml`: `<Content><Reports><ReportDef id="..."><Title>...` |
| `usermappings.json` | owner uuid to user name |

Where a view shows up:

- **Dashboard:** the view's uuid appears in the dashboard's JSON
  (`widgets[].config.viewDefinitionId` for a View widget; other widgets
  carry it elsewhere). The installers search the whole dashboard object's
  text for the uuid, case-insensitively, rather than one field: a hit in
  any field counts, which can only keep a view that could have gone.
- **Report:** the view's uuid appears inside the `<ReportDef>` block.

### One "last export" for the whole instance

The export endpoint is a singleton: `GET /api/content/operations/export`
and `.../export/zip` describe and return the most recent export anyone
started. Two consequences, both handled in the installers' export call
(`Client.export_zip` / `Export-ContentZip`, which the materialization
check's dashboard export also goes through):

- **The zip can answer 400 just after the status says FINISHED.** Seen
  twice in a row on 9.1.1 (2027-01-01): status `FINISHED`, `errorCode
  NONE`, download 400; the same download answered 200 seconds later. The
  download is tried 5 times, 2 seconds apart.
- **Another export can replace this one between the poll and the
  download.** The bytes would then be the other export's, perhaps
  scope CUSTOM or without reports, and a referrer would be missed. After
  the download the status is read again: a different `id` or `startTime`,
  a state other than FINISHED, or a status that cannot be read, raises
  "was replaced by another content export". The reader also requires
  `configuration.json` `type` to be `ALL` (present on 8.18.7, 9.0.2 and
  9.1.1 exports).

### The export is believed only when it is whole

A "no referrer" read from a partial export would delete a view in use, so
every one of these leaves the views in place:

- `configuration.json` `type` is not `ALL`;
- the zip does not open, `configuration.json` is missing or unreadable, a
  `dashboards/<owner>` member is not a zip or lacks `dashboard.json`;
- `dashboards` is not a whole number, or differs from the dashboards the
  zip holds;
- a `dashboardsByOwner` count differs from what that owner's member holds
  (an exporter that cannot read one dashboard drops every dashboard of its
  owner, and still counts them: see
  `../investigations/2027-01-01-alertlist-breaks-dashboard-export.md`);
- `reports` is missing or not a whole number (an export that asked for
  report definitions always has the product's own, 63 to 80 on the labs,
  so no count means reports were not exported), or differs from the
  `<ReportDef>` blocks in `reports.zip`;
- a dashboard the UI lists (`getDashboardList`) is not in the export.

On the three labs the export and the UI listing agreed exactly (235 of
235 on 9.1.1).

### What the export cannot show

A dashboard that has not finished building (`importComplete: false`)
exports its widgets with **empty configs**: the views it will show are not
in the export at all. So:

- One whose `lastUpdateTime` is within 30 minutes of the server's clock
  (the `Date` header of `GET /api/versions/current`; an unknown time counts
  as recent) is still building: every view is left, and the message says
  to run the uninstall again once it has built.
- An older one never will build (it waits for a resource of an adapter
  that is not installed; each lab has a few, `devel_9_1` four). Waiting
  would block every uninstall forever, so these are named in a `NOTE` and
  the check goes on. **A view only such a dashboard uses is not detected.**
  This is the one stated hole of the view check.

## Custom groups: two lists and the same export

- **Policy.** `GET /api/resources/groups?includePolicy=true` returns each
  group with `policy: "<policy uuid>"` when one is assigned. Without the
  parameter the field is absent, and `GET /api/resources/groups/{id}` never
  carries it. The parameter is in both OpenAPI specs (8.18 and 9.x) and
  behaved the same on all three versions. `GET /api/policies`
  (`policySummaries[{id, name}]`) gives the name.
- **Another group.** Every other group's `membershipDefinition` is searched
  for the group's id and for its exact name as a rule value (a
  relationship rule names a group: `relationshipConditionRules[{relation,
  name, compareOperator}]`). A group the same run removes is not a
  referrer, and that set is computed to a fixpoint: a group that is left
  (for a policy, a dashboard, or an outside group) stops being "removed",
  so a group its rules name is then in use and is left too, and so on
  until a round leaves nothing more. **Limit:** only the exact name (same
  case) or the id inside the definition is a hit. A rule that reaches the
  group another way (`CONTAINS`, a regex, a different case) is not found.
- **Dashboard.** A built dashboard refers to a resource by an
  `internalId` token (`resource:id:N_::_`) that the owner's
  `entries.resource` table maps to `(name, adapterKindKey,
  resourceKindKey)`; an unbuilt one lists the resources it waits to bind
  under `entryKeys.resource`. The group's name with its own kind pair is
  looked up in both, so a VM that happens to share the group's name is
  not a hit. When the group's kind cannot be read, the name alone counts.

The group list is read page by page until the rows collected reach
`pageInfo.totalCount`; a list that ends before its total is refused.

A failure of either list, a list answer without its array, or an export
that is not whole leaves every custom group in place.

## What counts as "removed by this run"

Only a dashboard the run deleted and then saw gone from the UI listing.
Nothing is excused for being listed for removal:

- When several bundles are uninstalled together, every bundle's dashboards
  and reports are deleted first, and only then does any view or custom
  group step run. A later bundle's dashboard whose delete is refused (one
  another account owns: the delete answers success and removes nothing) is
  therefore still in the export and still a referrer.
- Reports are never excused. The report batch delete's answer is not a
  re-listing; a report that is really gone is not in the export taken
  afterwards, and one that is still there must count.

## Not covered

Notification rules, report schedules, super metric formulas that name a
group, alert and symptom definitions, and any other content type are not
searched. Nothing about them was measured.

The factory's own `python3 -m vcfcf_packaging sync --uninstall` does not
run this check; only the distribution installers do. Its help text says
so.

## Live record (2027-01-01)

With `[VCF CF] Morning Coffee` installed, uninstalling
`vm-snapshot-inventory-dashboard` (built from the tree) on `devel_9_1`
(9.1.1) and `devel` (9.0.2), once with each installer on each: the bundle's
dashboard and two super metrics were removed, and the view stayed with

```
KEPT  View '[VCF CF] VM Snapshot Inventory': still used by dashboard '[VCF CF] Morning Coffee', which this uninstall does not remove; use --force to delete without this check
```

exit code 3, `OK  UI session closed`, 25 to 35 seconds per run. The `NOTE`
named 4 never-built dashboards on 9.1.1 and 9 on 9.0.2. The bundle was
reinstalled each time and left installed and built. Not exercised live:
a kept custom group, a report as the referrer, the fail-closed paths, a
recently imported unbuilt dashboard (all unit-tested against both
installers in `tests/test_install_in_use_check.py`), and 8.18.7 through
the installers (its export and lists were read by the probe only).

## Probe objects

Two custom groups named `[VCF CF] PROBE 396 group A` / `B` per devel
instance, one policy assignment each; all deleted, and a re-list for
`PROBE 396` came back empty on all three.
