# A widget `resource` array takes `id`/`name`, and a broken export reports success

## The rule

1. In a dashboard widget's `config.resource`, **an array element is
   `{id, name}`; a single object is `{resourceId, resourceName}`.** Never
   copy the keys of one form into the other. Stock content on 9.0.2 and
   9.1.1 has no exception (AlertList, HealthChart, Heatmap, MetricChart,
   ParetoAnalysis, Scoreboard use the array; View, ProblemAlertsList,
   IntSummary*, TopologyGraph use the object).
2. **An export that reports success proves nothing about what is in it.**
   Judge a `DASHBOARDS` export by the zip's `dashboards/<owner>` entries and
   the ids inside them, never by `state: FINISHED`, `errorCode: NONE` or the
   counts in `configuration.json`.
3. **Check after the dashboard is built, not after the import.** The
   failure only exists once phase 2 has written the widget config; before
   that the export works and the check passes falsely. The build is a
   periodic server job, about every ten minutes; allow twelve.

Enforced in code since 2027-01-01:

- `render_dashboards_bundle_json` raises `WidgetResourceShapeError` for any
  rendered widget that mixes the forms
  (`widget_resource_shape_problems`, `src/vcfcf_core/dashboards/render.py`).
- `python3 -m vcfcf_dashboards sync --verify-export` waits for the synced
  dashboards to build, exports, and requires every synced id under
  `dashboards/<owner>`.
- A dashboard missing from an export that holds nothing for its owner
  prints `MATERIALIZATION UNCHECKED` ("the export returned no dashboards at
  all for owner ..."), not `ABSENT`, in `sync`, bundle sync, `install.py`
  and `install.ps1`.
- The loader warns when `mode`, `self_provider` or `pin:` sit beside
  `pin_to_world`, or `depth` is missing.

## The failure mode

`pin_to_world: true` on an AlertList rendered
`"resource": [{"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}]`:
the array form with the object form's keys, copied from a ProblemAlertsList
(which uses the object form) when the option was added in May 2026. The
import accepted it and the widget drew. Once the dashboard was built, the
9.1.1 exporter read `id` from the array element, threw
`JSONObject["id"] not found` (view-bridge log: `failed to export Dashboards
for user <id>`), and left **every dashboard of that owner** out of the
export, stock ones included. On a lab where `admin` owns everything, that is
every dashboard on the instance.

Nothing reported it. The export task said `FINISHED` / `errorCode: NONE`.
`configuration.json` in the zip still counted 235 dashboards for the owner
while the zip held none of them. Backups, `/extract`, content migration and
the factory's own post-import checks read that export: the post-sync
materialization check called every synced dashboard `ABSENT` on four
instances, which was false (they were installed) and pointed at the wrong
thing. The defect sat in the renderer for seven months behind a golden
fixture that encoded the wrong shape as correct.

Two more defects rode along. The renderer wrote slot 0 literally and
registered nothing in `entries.resource`, so the pin pointed at whatever
another widget had put in slot 0. And with `mode: "all"` the widget never
read `config.resource`, so the "pin" scoped nothing: the list was
instance-wide.

## Recovery

Delete the offending dashboard; the next export is whole again within
seconds. Nothing else was damaged. Re-sync it from a fixed render.

## Why the obvious checks miss it

- The import envelope is clean and the widget renders.
- An export taken right after the import works (the dashboard is not built).
- The export task state and `configuration.json` both say success.
- A golden-file test only proves the renderer still emits what it emitted.

Source: `knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md`.
Wire detail: `knowledge/context/api-surface/widget_types_survey.md` §AlertList.
Related: `dashboard-import-deferred-materialization.md`,
`pak-install-success-says-nothing-about-content.md`.
