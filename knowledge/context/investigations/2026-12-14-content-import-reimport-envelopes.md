# 2026-12-14: what a healthy re-import reports (SUPER_METRICS, VIEW_DEFINITIONS, REPORT_DEFINITIONS)

**Question.** When the factory re-imports super metrics, views or report
definitions that already exist (every upgrade and re-install), does the
content-zip import (`force=true`) ever report `skipped > 0` or
`imported < total`?

**Answer.** No, on 9.0.2 and 9.1.1, for all three types. Identical
re-import, re-import with a changed description, and a mixed zip (one existing
object, one new) all reported `imported == objects sent`, `skipped 0`,
`failed 0`, per-type `state FINISHED`, top-level `state FINISHED`,
`errorCode NONE`, no messages. The changed description landed every time. A
super metric deleted and then re-imported under the same id came back with
`imported 1` on the first attempt: no ghost state.

**One trap, measured: for VIEW_DEFINITIONS, `total` is the `views` count the
zip's `configuration.json` declares, not the number of views in the zip.**
Both distribution installers write `"views": 1` whatever the bundle carries
(`install.py` `_install_dashboards` `n_views = 1 if views_xml else 0`;
`install.ps1` `$nViews = if ($viewsXml) { 1 } else { 0 }`). A two-view
installer zip reported `total 1, imported 2`. The same two views in the sync
path's zip (`vcfcf_core.dashboards.packager.build_import_zip`, which writes
`len(views)`) reported `total 2, imported 2`. So in an installer view import,
`total` is not a count of anything sent, and a partial drop (say 1 of 3 views)
reports `imported 1 of total 1`, which looks healthy.

Whether SUPER_METRICS and REPORT_DEFINITIONS take `total` from
`configuration.json` too was not tested: every factory builder writes the true
count for those two (`len(supermetrics_dict)`, `reports_xml.count("<ReportDef ")`),
so `total` equals objects sent either way.

All times America/Chicago.

## Method

- Instances: `devel` (VCF Operations 9.0.2.0) and `devel_9_1` (VCF Operations
  9.1.1.0), local `admin`. Not `devel_8_18`: its license expired today and it
  drops these three types (`2026-12-14-devel-8-18-import-shortfall-expired-license.md`,
  on branch `knowledge/8-18-import-shortfall` at the time of writing).
- Probe content: throwaway YAML outside the repo (`[VCF CF] PROBE reimport SM
  A|B`, `... View A|B`, `... Report A|B`, fixed ids
  `0e1a7a1e-5e1d-4c0f-9a00-0000000000{a,b}{1,2,3}`), loaded and rendered by
  `vcfcf_core` (`supermetrics.loader.load_file` and
  `packaging.assembly._render_supermetrics_dict`, `dashboards.loader.load_view`
  and `render_views_xml`, `reports.loader.load_file` and `render_report_xml`):
  the same renderers that produce a distribution zip's payloads.
- Zips: built by the distribution installer template itself
  (`src/vcfcf_packaging/templates/install.py` at `fd78a863`, loaded as a
  module): `_build_sm_zip`, `_build_dashboard_zip(views_xml, "", ...)` with
  the installer's `n_views=1`, `_build_reports_zip`. Marker file name from
  `Client.discover_marker_filename`, marker content and owner the session
  user's id. Views were sent without a dashboard (`dashboard_json=""`), which
  the installer never does (its views always ride with the bundle's dashboard);
  the VIEW_DEFINITIONS summary is per type, so this isolates it.
- Import: the installer's own `Client.import_content_zip` (`force=true`,
  multipart `contentFile`, polls until `endTime` passes the pre-POST value).
  Import task read idle (`FINISHED`) before and after every import. One attempt
  per case.
- Cases: (a) first import of A; (b) the same zip again, immediately; (c) A
  with `description` changed `rev1` to `rev2`; (d) a zip with A (rev2,
  existing) and B (new); (e) super metrics only: `DELETE /api/supermetrics/{A}`
  (204, then GET 404), then re-import the rev2 zip of A; a retry only if the
  first answer was all-skipped.
- Reads after (c) and (d): super metric `GET /api/supermetrics/{id}` and
  `GET /api/supermetrics?id=`; views `viewServiceController.getGroupedViewDefinitionThumbnails`
  (id field `viewDefinitionKey`); reports `GET /api/reportdefinitions/{id}` and
  `reportServiceController.getReportDefinitionThumbnails`.

## Results

Counters are `total / imported / skipped / failed`, then per-type `state`.
Top-level `state FINISHED`, `errorCode NONE`, `errorMessages []` in every row,
and every per-type `infoMessages` and `errorMessages` was `[]`.

| Type | Case | 9.0.2 (`devel`) | 9.1.1 (`devel_9_1`) | Read back |
|---|---|---|---|---|
| SUPER_METRICS | a first import | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | |
| SUPER_METRICS | b identical re-import | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | |
| SUPER_METRICS | c description changed | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | GET by id: `rev2`; listed by id (both) |
| SUPER_METRICS | d one existing + one new | 2/2/0/0 FINISHED | 2/2/0/0 FINISHED | both present (9.1.1 listed by name; 9.0.2 by id at clean-up, DELETE 204 for both) |
| SUPER_METRICS | e deleted, re-imported same id | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | GET by id 200 `rev2`, listed by id (both); no retry sent |
| VIEW_DEFINITIONS | a first import | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | |
| VIEW_DEFINITIONS | b identical re-import | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | |
| VIEW_DEFINITIONS | c description changed | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | listing description `rev2` (both) |
| VIEW_DEFINITIONS | d one existing + one new (installer zip, `"views": 1`) | **1/2/0/0** FINISHED | **1/2/0/0** FINISHED | both listed, A `rev2`, B `rev1`, no suffixed duplicate |
| VIEW_DEFINITIONS | control: same two views, both new, sync zip (`"views": 2`), 9.0.2 only | 2/2/0/0 FINISHED | not run | both listed |
| REPORT_DEFINITIONS | a first import | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | |
| REPORT_DEFINITIONS | b identical re-import | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | |
| REPORT_DEFINITIONS | c description changed | 1/1/0/0 FINISHED | 1/1/0/0 FINISHED | GET by id: `rev2` (both) |
| REPORT_DEFINITIONS | d one existing + one new | 2/2/0/0 FINISHED | 2/2/0/0 FINISHED | both listed, A `rev2`, B `rev1` |

Each import took 0.03 to 0.24 s server-side (`endTime - startTime`).

### Super metric ghost state (case e): not produced

The wire docs (`../wire-formats/wire_formats.md` "SM ghost state", the
`vcfops-api` skill's `references/wire-formats.md`) describe the trigger as an
SM left in the object store but not in the internal catalog by an earlier
**partial** import. Delete-then-re-import is not that: the REST delete
removes the object (GET 404, absent from the list), and the next import
created it cleanly (`imported 1`, GET 200, listed) on both instances. One
attempt per instance; per the brief, stopped there. The ghost-state signature
(`imported 0, skipped > 0` under `force=true` for SUPER_METRICS) has still
never been reproduced on demand in this repo.

### Side observation: the envelope `id`

Every import envelope on an instance carried the same `id`, and it equals the
importing user's id (`29c1613f-...` on 9.0.2 is local `admin`'s id, the
`ownerId` the view listing shows; `33ebfccb-...` on 9.1.1 is the owner id the
installer printed for `admin` in the QA logs). It is not a per-operation id;
do not use it to tell one import from the next. `endTime` is the reliable
discriminator (what the factory already uses).

## What this means for the installer change

For SUPER_METRICS and REPORT_DEFINITIONS, `imported < total` is a safe error
rule: a healthy first import, identical re-import, edited re-import and mixed
zip all reported `imported == total` and `skipped 0`.

For VIEW_DEFINITIONS from the distribution installers, `imported < total`
will not false-fail a healthy re-install (healthy multi-view zips report
`imported > total`), but it also cannot catch a partial drop, because `total`
is the hard-coded 1. Two ways to make the rule mean something:

1. Have the installers write the real count, `views_xml.count("<ViewDef ")`,
   into `configuration.json` (and the real dashboard count; `n_dashboards=1`
   is hard-coded the same way, not measured here), so `total` is the number
   sent. Then `imported == total` is the healthy shape.
2. Or compare `imported` to the count the installer sent, never to `total`.

The rule to give the installer, for these three types, per content type,
after the SM ghost-state retry has had its turn:

- **Healthy:** per-type `state == "FINISHED"`, `failed == 0`, `skipped == 0`,
  and `imported == sent`, where `sent` is the number of objects of that type
  in the zip (`len(sm_dict)`, `<ViewDef ` count, `<ReportDef ` count).
  Re-import of existing objects is included: nothing in these 26 envelopes
  counted an existing or unchanged object as skipped.
- **Dropped (error):** anything else, in particular `imported < sent`, any
  `skipped > 0`, any `failed > 0`, or a per-type state other than `FINISHED`.
- Use `total` only as a cross-check where the zip's `configuration.json`
  count is known to be right; for installer-built view zips today it is not.

Untested here and so not covered by the rule's evidence: `force=false`
(never sent by the factory), a non-admin importer, objects owned by another
user, pak-supplied (solution) content, and 8.18.7 with a valid license.

## Verbatim envelopes

One line per import: the zip's `configuration.json`, then the final
`GET /api/content/operations/import` body exactly as returned (compacted,
key order kept). POST answered 202 every time (the installer's
`import_content_zip` returns only on 200/202).

```
# devel sm_a_first POST 2026-12-14T20:30:28-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301828486,"endTime":1797301828615,"errorCode":"NONE"}
# devel sm_b_identical POST 2026-12-14T20:30:30-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301830605,"endTime":1797301830705,"errorCode":"NONE"}
# devel sm_c_desc_changed POST 2026-12-14T20:30:32-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301832727,"endTime":1797301832830,"errorCode":"NONE"}
# devel sm_d_one_existing_one_new POST 2026-12-14T20:30:34-0600 configuration.json={"superMetrics":2,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301834863,"endTime":1797301834945,"errorCode":"NONE"}
# devel sm_e_reimport_after_delete POST 2026-12-14T20:30:36-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301837038,"endTime":1797301837139,"errorCode":"NONE"}
# devel view_a_first POST 2026-12-14T20:30:39-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301839371,"endTime":1797301839564,"errorCode":"NONE"}
# devel view_b_identical POST 2026-12-14T20:30:41-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301841459,"endTime":1797301841640,"errorCode":"NONE"}
# devel view_c_desc_changed POST 2026-12-14T20:30:43-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301843565,"endTime":1797301843755,"errorCode":"NONE"}
# devel view_d_one_existing_one_new POST 2026-12-14T20:30:47-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301847617,"endTime":1797301847825,"errorCode":"NONE"}
# devel report_a_first POST 2026-12-14T20:30:50-0600 configuration.json={"reports":1,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301851637,"endTime":1797301851782,"errorCode":"NONE"}
# devel report_b_identical POST 2026-12-14T20:30:52-0600 configuration.json={"reports":1,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301853671,"endTime":1797301853895,"errorCode":"NONE"}
# devel report_c_desc_changed POST 2026-12-14T20:30:54-0600 configuration.json={"reports":1,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301855852,"endTime":1797301855961,"errorCode":"NONE"}
# devel report_d_one_existing_one_new POST 2026-12-14T20:30:57-0600 configuration.json={"reports":2,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301857913,"endTime":1797301858036,"errorCode":"NONE"}
# devel_9_1 sm_a_first POST 2026-12-14T20:32:51-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301971248,"endTime":1797301971385,"errorCode":"NONE"}
# devel_9_1 sm_b_identical POST 2026-12-14T20:32:53-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301973345,"endTime":1797301973374,"errorCode":"NONE"}
# devel_9_1 sm_c_desc_changed POST 2026-12-14T20:32:55-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301975444,"endTime":1797301975544,"errorCode":"NONE"}
# devel_9_1 sm_d_one_existing_one_new POST 2026-12-14T20:32:57-0600 configuration.json={"superMetrics":2,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301977581,"endTime":1797301977617,"errorCode":"NONE"}
# devel_9_1 sm_e_reimport_after_delete POST 2026-12-14T20:32:59-0600 configuration.json={"superMetrics":1,"type":"ALL"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301979784,"endTime":1797301979846,"errorCode":"NONE"}
# devel_9_1 view_a_first POST 2026-12-14T20:33:01-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301981900,"endTime":1797301982141,"errorCode":"NONE"}
# devel_9_1 view_b_identical POST 2026-12-14T20:33:03-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301984061,"endTime":1797301984244,"errorCode":"NONE"}
# devel_9_1 view_c_desc_changed POST 2026-12-14T20:33:05-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301986221,"endTime":1797301986373,"errorCode":"NONE"}
# devel_9_1 view_d_one_existing_one_new POST 2026-12-14T20:33:10-0600 configuration.json={"type":"CUSTOM","views":1}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301991020,"endTime":1797301991189,"errorCode":"NONE"}
# devel_9_1 report_a_first POST 2026-12-14T20:33:14-0600 configuration.json={"reports":1,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301995152,"endTime":1797301995320,"errorCode":"NONE"}
# devel_9_1 report_b_identical POST 2026-12-14T20:33:16-0600 configuration.json={"reports":1,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301997292,"endTime":1797301997454,"errorCode":"NONE"}
# devel_9_1 report_c_desc_changed POST 2026-12-14T20:33:18-0600 configuration.json={"reports":1,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301999321,"endTime":1797301999463,"errorCode":"NONE"}
# devel_9_1 report_d_one_existing_one_new POST 2026-12-14T20:33:20-0600 configuration.json={"reports":2,"type":"CUSTOM"}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797302001377,"endTime":1797302001560,"errorCode":"NONE"}
# devel view_ctl_sync_shape_two_new POST 2026-12-14T20:34:13-0600 configuration.json={"type":"CUSTOM","views":2}
{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797302053990,"endTime":1797302054154,"errorCode":"NONE"}
```

## Clean-up

On both instances: super metrics A and B `DELETE` 204, then GET by id 404 and
absent by name; views A and B deleted with `deleteView`, absent from
`getGroupedViewDefinitionThumbnails`; reports A and B deleted with
`deleteReportDefinitions`, GET by id 404 and absent from
`getReportDefinitionThumbnails`. Import task `FINISHED` (idle) at the end.
Suite API tokens released (`POST /api/auth/token/release`), UI sessions
logged out. On 9.0.2 the first clean-up pass called `deleteView` with no id
(the harness read the wrong key) and the two probe views survived it; a
second pass with the `viewDefinitionKey` deleted both, confirmed by
re-listing. Nothing else on either instance was touched.

## Not determined

- Whether SUPER_METRICS and REPORT_DEFINITIONS `total` also come from
  `configuration.json` (would need a zip whose declared count differs from its
  content; no factory builder produces one).
- Whether DASHBOARDS `total` follows `configuration.json` `dashboards` (the
  installers hard-code 1 there too). Not in this brief.
- A reproduction of SM ghost state.
- 8.18.7 behaviour with a valid license.

## Follow-ups (tooling, 2026-12-14)

- Both installers now write the true views count into `configuration.json`
  (`install.py _install_dashboards` `n_views`, `install.ps1
  Install-Dashboard` `$nViews`), and the verdict for SUPER_METRICS,
  VIEW_DEFINITIONS and REPORT_DEFINITIONS compares `imported` with the count
  sent, not with `total` (installers and the factory sync handlers).
- The dashboards count is still hard-coded to 1 in both installers,
  deliberately unchanged: whether DASHBOARDS `total` follows it is not
  measured (above).
