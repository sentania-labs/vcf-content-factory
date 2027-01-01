# Recommendations outside a pak: create, attach, update, delete (2026-12-14)

How a recommendation reaches an instance, and gets attached to an alert,
without a pak install. Written for issue #346 (`vcfcf_alerts sync` never
creates or attaches recommendations). Companion to
`alert_fidelity_wire_format.md` (keys, id grammar, pak path), which said the
REST and content-zip sync paths were not measured; they are now.

**Measured on** devel `devel_8_18` (Aria Operations 8.18.7, build 25423534)
and devel `devel` (VCF Operations 9.0.2, build 25431135), 2026-12-14, with
throwaway `[VCF CF] PROBE 346 ...` objects, all deleted and re-listed gone.
**Not measured on 9.1.1:** `devel_9_1` answered 503 Service Unavailable on
every call (auth and the unauthenticated node status) throughout the session,
and again at the follow-up (`/api/versions/current` and
`/api/deployment/node/status` both 503, 2026-12-14 16:26 CST).
Every behaviour below was identical on 8.18.7 and 9.0.2, including the error
texts.

**9.1.1 measured 2027-01-01** (`devel_9_1`, through the distribution
installers, issue #393; see "9.1.1 and the distribution installers" at the
end): the content-zip import, the key read-back, the attachment and its
read-back, and the unforced delete behave as on 9.0.2. The REST create and
update of section 1 and the error texts were not re-measured there. **9.1.2
is not measured** for anything in this file.

## Answer

| Question | Answer |
|---|---|
| Can REST create a recommendation under the factory's key? | **No.** `POST /api/recommendations` refuses any `id` (400 `must be null`) and assigns `Recommendation-ud-<uuid>`. `PUT` with an unknown id is a 500, not a create. |
| Can a content-zip import? | **Yes.** `recommendationdefs.xml` in a content zip creates the recommendation under exactly the key it carries (`Recommendation-df-...` or `Recommendation-ud-...`), and re-importing it updates the text in place. |
| How is a recommendation attached? | `states[].recommendationPriorityMap` on `POST` / `PUT /api/alertdefinitions`, `{ "<recommendation id>": <priority>, ... }`. Read back from `GET /api/alertdefinitions/{id}` (and the list) in the same field. A content-zip alert's `<State><Recommendations><Recommendation priority ref/>` sets the same thing. |
| Basis for `vcfcf_alerts sync` | **Hybrid:** recommendations by content zip (stable factory key, idempotent), alerts by REST as today, with `recommendationPriorityMap` added to the body. Not the content zip for alerts: it keys alerts by id and creates a second alert beside every REST-synced one of the same name. |

## 1. `POST` / `PUT /api/recommendations` (public spec)

Schema `recommendation`: `id` ("Must be null during creation (System
generated identifier)"), `description` (required), optional `action`
(`recommended-action`). There is **no name, no adapter kind, no other field**.
Nothing in `internal-api.json` mentions recommendations.

### Create

```
POST /suite-api/api/recommendations
{"description": "[VCF CF] PROBE 346 rest rec v902"}
-> 201
{"id":"Recommendation-ud-33d921df-1600-4225-9e45-b57d02754147","description":"[VCF CF] PROBE 346 rest rec v902"}
```

With any id, factory-form or bare (8.18.7 and 9.0.2):

```
POST /suite-api/api/recommendations
{"id":"Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_restid","description":"..."}
-> 400
{"type":"Error","message":"Invalid request... #1 violations found.",
 "validationFailures":[{"failureMessage":"must be null","violationPath":"id"}],
 "httpStatusCode":400,"apiErrorCode":400}
```

(The 8.18.7 body has no `"type"` key; otherwise identical.)

**Duplicates.** A second `POST` with the identical description returns 201
and a second `Recommendation-ud-<uuid>`. The server does not dedupe.

### Update

```
PUT /suite-api/api/recommendations
{"id":"Recommendation-ud-33d921df-...","description":"[VCF CF] PROBE 346 rest rec v902 v2"}
-> 200, echoes the body
```

`PUT` also updates a recommendation created by content zip under a `df` key
(measured 9.0.2). `PUT` is not a create:

```
PUT /suite-api/api/recommendations
{"id":"Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_putcreate","description":"..."}
-> 500 {"type":"Error","message":"Internal Server error, cause unknown.",...}
PUT without "id" -> 400 failureMessage "may not be empty", violationPath "id"
```

### Why REST create cannot be the sync basis

A REST-created recommendation's only handle is its server id. The
description is not an identity: it is mutable, not unique (duplicates above),
and the server rewrites it (§Description is sanitized HTML), so the stored
text never equals the YAML text. A later sync could find "its" recommendation
only by remembering the id in local state, which is per-machine and not
portable. Content-zip creation avoids that entirely.

## 2. Attaching: `recommendationPriorityMap` on the alert definition

Schema `alert-definition-state.recommendationPriorityMap`: an object keyed by
recommendation id, values int32 priorities; "lower value is higher priority",
"required to start from 1".

```
POST /suite-api/api/alertdefinitions
{"name":"[VCF CF] PROBE 346 rest alert v902","description":"probe",
 "adapterKindKey":"VMWARE","resourceKindKey":"VirtualMachine",
 "waitCycles":1,"cancelCycles":1,"type":15,"subType":19,
 "states":[{"severity":"WARNING",
   "base-symptom-set":{"type":"SYMPTOM_SET","relation":"SELF","aggregation":"ALL",
     "symptomSetOperator":"AND","symptomDefinitionIds":["SymptomDefinition-50a25b29-..."]},
   "impact":{"impactType":"BADGE","detail":"HEALTH"},
   "recommendationPriorityMap":{
     "Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_r1":1,
     "Recommendation-ud-33d921df-1600-4225-9e45-b57d02754147":2}}]}
-> 201, the response state carries the same recommendationPriorityMap
```

Read back (both identical):

```
GET /api/alertdefinitions/{id}            -> states[0].recommendationPriorityMap
GET /api/alertdefinitions?id={id}         -> alertDefinitions[0].states[0].recommendationPriorityMap
```

An alert with no recommendations has **no** `recommendationPriorityMap` key
at all (not `{}`).

Rules measured on `PUT /api/alertdefinitions` (id in body), 8.18.7 and 9.0.2:

| Body | Result |
|---|---|
| map with existing ids, priorities 1..n | 200, attachment replaced by exactly this map |
| two ids both at priority 1 | 200 (equal priorities allowed) |
| **map omitted, or `{}`** | **200 and every attached recommendation is detached** (the key is absent on read-back) |
| a priority set not starting at 1 (`{R1: 2}`) | 400 `apiErrorCode 1501`, "Invalid recommendation priority. Priority values should start from 1 and be continuous. Multiple recommendations are allowed to have same priority." |
| an id that does not exist | 500, `moreInformation[errorMessage]`: "Cannot update Alert Definition <name>: Not all recommendations included in the Alert Definition are valid. Recommendations Ids [<id>] not found. Recommendations Ids [<id>] are invalid.." |

So `PUT` is a full replace of the attachment. Consequence for today's sync:
`AlertDef.to_wire()` sends no map, so every `vcfcf_alerts sync` update
**strips** any recommendation attached to a factory alert by another route
(UI, pak). The fix must send the map on every create and update.

A `df` key created by content zip attaches through REST exactly like a `ud`
id (measured 8.18.7 and 9.0.2). Changing an attached recommendation's text
(REST `PUT` or zip re-import) keeps the attachment.

## 3. Content-zip import (`POST /api/content/operations/import`, `force=true`)

Zip layout, as a `RECOMMENDATION_DEFINITIONS` / `ALERT_DEFINITIONS` /
`SYMPTOM_DEFINITIONS` export writes it (9.0.2 CUSTOM export read
2026-12-14): the marker `<digits>L.v1` (owner uuid, copied from a throwaway
export of the target), `configuration.json`, and one XML per type. Only
the files for the types imported need be present.

`configuration.json` (counts per type present; the probe wrote real counts,
whether they are checked is not measured):

```json
{"recommendations": 2, "type": "CUSTOM"}
```

`recommendationdefs.xml` (export shape; the factory renderer's
`<Recommendations>` block is the same element):

```xml
<?xml version="1.0" encoding="UTF-8"?><alertContent>
<Recommendations>
  <Recommendation key="Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_r1"><Description>[VCF CF] PROBE 346 zip r1 v902</Description></Recommendation>
  <Recommendation key="Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_r2"><Description>[VCF CF] PROBE 346 zip r2 v902</Description></Recommendation>
</Recommendations>
</alertContent>
```

```
operationSummaries: [{"contentType":"RECOMMENDATION_DEFINITIONS","state":"FINISHED",
  "imported":2,"skipped":0,"failed":0,"total":2,"errorMessages":[]}]
GET /api/recommendations -> both present under exactly those keys
```

Measured, 8.18.7 and 9.0.2:

- **Key kept verbatim** for `Recommendation-df-...` and
  `Recommendation-ud-...` (`Recommendation-ud-VCF_CF_PROBE_346_zip_ud`
  imported on 9.0.2). The kind segment is not checked:
  `Recommendation-df-mpb_synology_dsm-...` and
  `Recommendation-df-NoSuchKind346-...` both imported on instances without
  either adapter kind.
- **Bare key fails the whole file, silently.** `key="probe346v902bare"`
  alone: `{"contentType":"RECOMMENDATION_DEFINITIONS","state":"FAILED",
  "imported":0,"skipped":0,"failed":0,"total":1,"errorMessages":[]}`, top
  level `state FINISHED`, `errorCode NONE`. With a good `df` key in the same
  file (9.0.2), neither was created, and an alert in the same zip referencing
  them also came back `state FAILED` with `failed: 0`. (The pak path accepts
  a bare key, per `alert_fidelity_wire_format.md`; content import does not.)
  **`failed: 0` is not success: read each summary's `state` and require
  `imported == total`.**
- **Re-import updates in place**, same key, new text; recommendations not in
  the zip are untouched; attachments on every alert are kept.
- **Re-import counters: `imported` counts every recommendation written, changed
  or not; `skipped` stays 0** (follow-up 2026-12-14, 8.18.7 and 9.0.2,
  identical on both). One zip with two `df` probe recommendations, then:

  | Import | Zip | `state` | `total` | `imported` | `skipped` | `failed` | top `state` / `errorCode` | messages |
  |---|---|---|---|---|---|---|---|---|
  | 1 | new, both keys absent | FINISHED | 2 | 2 | 0 | 0 | FINISHED / NONE | none |
  | 2 | byte-identical to 1 | FINISHED | 2 | 2 | 0 | 0 | FINISHED / NONE | none |
  | 3 | byte-identical to 1 | FINISHED | 2 | 2 | 0 | 0 | FINISHED / NONE | none |
  | 4 | one text changed, one unchanged | FINISHED | 2 | 2 | 0 | 0 | FINISHED / NONE | none |
  | 5 | byte-identical to 4 | FINISHED | 2 | 2 | 0 | 0 | FINISHED / NONE | none |

  The changed text was stored after import 4 (read back by `GET`). So
  `state == FINISHED and imported == total` holds on every successful sync,
  first or repeat, and is the right acceptance test; it cannot tell "changed"
  from "unchanged" (as for other content types, `vcfops-api` skill gotcha 7).
  The failing case reads `state FAILED, imported 0, failed 0` (bare key,
  above). All imports used `force=true`; `force=false` was not measured for
  recommendations.
- **A deleted key can be re-created at once** by re-import (9.0.2; no
  tombstone block like the symptom one in `alert_fidelity_wire_format.md`
  was seen, immediately after delete).

Alerts by content zip (`alertdefs.xml`, the factory renderer's shape):

```xml
<AlertDefinition adapterKind="VMWARE" description="probe 346"
    id="AlertDefinition-VMWARE-VCF_CF_PROBE_346_v902_zalert"
    name="[VCF CF] PROBE 346 zip alert v902" resourceKind="VirtualMachine" subType="19" type="15">
  <State severity="warning">
    <SymptomSet applyOn="self" operator="and" ref="SymptomDefinition-50a25b29-..."/>
    <Impact key="health" type="badge"/>
    <Recommendations>
      <Recommendation priority="1" ref="Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_r2"/>
      <Recommendation priority="2" ref="Recommendation-df-VMWARE-VCF_CF_PROBE_346_v902_r1"/>
    </Recommendations>
  </State>
</AlertDefinition>
```

Imported, created under that id, and REST read it back with
`recommendationPriorityMap {r2: 1, r1: 2}`. The symptom it references need
not be in the zip: a REST-created `SymptomDefinition-<uuid>` already on the
instance resolves. Re-importing the alert without `<Recommendations>`
detaches them (9.0.2), as REST `PUT` without the map does.

**Why not content zip for the alerts too.** Content import keys alerts by id,
not name. Importing `AlertDefinition-VMWARE-..._dupalert` named
`[VCF CF] PROBE 346 rest alert v902` while a REST-created
`AlertDefinition-<uuid>` of the same name existed gave **two alerts with that
name** (8.18.7 and 9.0.2). Every factory alert already synced to an instance
by REST has a server-assigned uuid id (the 9.0.2 CUSTOM export shows
`AlertDefinition-98b5c920-...` for "[VCF CF] Storage Path Inconsistency in
Cluster" and `AlertDefinition-bc860829-...` for "[VCF CF] VM CPU Utilization
Alert", neither with recommendations attached), so switching alerts to the zip
path would double every one of them, and the symptoms would face the same id
split. Keep alerts and symptoms on REST.

## Presence check: `GET /api/recommendations/{id}` vs the list (follow-up 2026-12-14)

The spec documents only 200 for `GET /api/recommendations/{id}`. Measured on
8.18.7 and 9.0.2 (identical, except that the 8.18.7 error body has no `"type"`
key):

| Key | `GET /api/recommendations/{key}` | `GET /api/recommendations?id={key}` |
|---|---|---|
| `df` key created by zip | 200 `{"id":"<key>","description":"..."}` | 200 `{"recommendations":[{"id":"<key>","description":"..."}]}` |
| `ud` key assigned by REST `POST` | 200, same shape | 200, the one entry |
| never existed (`Recommendation-df-VMWARE-..._never`) | 404 `{"type":"Error","message":"No such Recommendation - <key>.","httpStatusCode":404,"apiErrorCode":404}` | 200 `{"recommendations":[]}` |
| deleted (unforced `DELETE` 204) just before | 404, same message | 200 `{"recommendations":[]}` |
| bare (`probe346c902bare`) | 404, same message | 200 `{"recommendations":[]}` |

List form details:

- The parameter is **`id`** (the only id parameter in `operations-api.json`;
  type array). Repeat it for several keys:
  `?id=<present>&id=<missing>` returned only the present entry.
- A comma-joined value (`?id=<k1>,<k2>`) returned `[]` even with both present:
  it is read as one id. Do not join.
- **An unrecognised parameter name is ignored and returns every
  recommendation** (`?recommendationId=<missing>`: 200 with 811 entries on
  8.18.7, 1,120 on 9.0.2). A typo in the name makes a missing key look
  present unless the caller matches ids in the result.

**Use `GET /api/recommendations/{key}`: 200 means present, 404 means absent,
anything else is an error to report.** It has no failure mode that looks like
presence. If a batch read is wanted, `GET /api/recommendations` with repeated
`id=` parameters works, but the caller must look for each key's exact `id` in
the returned list, never test for a non-empty list.

## 4. Update and delete

| Action | Result (8.18.7 and 9.0.2) |
|---|---|
| Re-sync changed text, zip | updated in place, same key, attachments kept |
| Re-sync changed text, REST `PUT` | same |
| `DELETE /api/recommendations/{id}` while attached | **500**, `errorMessage`: "Recommendation <description> is referenced by Alert Definition(s) [ <alert name>, ... ] and cannot be deleted" |
| `DELETE ...?force=true` while attached | 204 and the recommendation is gone, **but every alert keeps the dangling id** in `recommendationPriorityMap`; the next `PUT` of that alert with the same map fails 500 "Recommendations Ids [<id>] are invalid". Re-importing the key re-creates it (measured); that this makes the alert's map valid again is inferred. Do not use `force` |
| `DELETE` an unknown id | 204 (spec: "no error will be returned") |
| `DELETE /api/alertdefinitions/{id}` | 204; **its recommendations stay**, and an unforced `DELETE` of each then succeeds immediately |

So deleting an alert never removes its recommendations; a factory delete of
an alert should delete the recommendations it owns afterwards, unforced, and
leave any still referenced by another alert (the unforced 500 says which).

## Description is sanitized HTML (both paths)

The stored description is not the text sent. Measured on 9.0.2, REST `POST`,
REST `PUT` and zip import alike:

```
sent:   "[VCF CF] PROBE 346 multi\nline two: Get-VMHost <hostname> | Set-AdvancedSetting & more\n\nPara 3 \"quoted\""
stored: "[VCF CF] PROBE 346 multi line two: Get-VMHost | Set-AdvancedSetting &amp; more Para 3 \"quoted\""
```

Newlines collapse to spaces, unknown tags such as `<hostname>` are dropped,
`&` is stored as `&amp;`. Allowed tags survive, reformatted (`<br>`, `<p>`,
`<ul><li>`, `<b>`, `<code>`; `<a href>` gains `rel="nofollow"`);
`&lt;hostname&gt;` survives as written. Stock descriptions carry `<a href>`
the same way. Consequences: never compare stored text with YAML text to
decide "changed" or "ours"; and factory recommendations written as plain
multi-line text with `<placeholder>` angle brackets
(`host_compliance_remediate_controls.yaml`: `<hostname>`, `<setting.name>`,
`<expected_value>`) lose their paragraphs and placeholders on install by any
path (inferred for the pak path, which was not re-measured here).

## Recommended approach for `vcfcf_alerts sync`

1. **Recommendations first, by content zip.** Render the referenced
   recommendations (`Recommendation.id` keys, the renderer's
   `<Recommendations>` block) into `recommendationdefs.xml` plus marker and
   `configuration.json`; import with `force=true` through
   `vcfcf_dashboards.client.import_content_zip`. (The stock-id guard runs
   there, but its baseline holds no recommendation ids, so it does not stop
   a factory key that collides with a product recommendation; see
   Implemented below.)
   Upsert key is the factory key; re-import is the update. Refuse a bare key
   before sending (content import fails the whole file on one). Check the
   `RECOMMENDATION_DEFINITIONS` summary: `state == FINISHED` and
   `imported == total`, else fail naming the file.
2. **Verify each key** with `GET /api/recommendations/{key}` (200 present,
   404 absent; §Presence check); report per recommendation. Do not compare
   the description.
3. **Alerts by REST as today**, adding to the state
   `"recommendationPriorityMap": {<key>: <priority>, ...}` on both `POST` and
   `PUT`, priorities from the YAML (must start at 1 and be continuous). An
   alert with no recommendations sends no map (and so detaches stale ones).
4. **Verify the attachment**: `GET /api/alertdefinitions/{id}`,
   `states[0].recommendationPriorityMap` equals the sent map; a missing or
   different map is an error.
5. **Delete**: delete the alert, then each recommendation it referenced,
   without `force`; a 500 "is referenced by" means another alert still uses
   it, which is not an error.

The bundle installer's `to_wire` path had the same gap; the same hybrid
applies to it, with the content-zip step done by the installer (implemented
2027-01-01, last section).

## Implemented (tooling, 2026-12-14, issue #346)

`vcfcf_alerts sync` and bundle sync (`vcfcf_packaging sync`, through the
alerts handler's `sync_loaded`) follow the approach above. Code:
`vcfcf_core/alerts/recommendation_import.py` (zip, key, import-result and
read-back checks, pure), `AlertDef.recommendation_priority_map` /
`to_wire(sym_map, recommendation_map)` in `vcfcf_core/alerts/loader.py`,
`vcfcf_alerts/sync.py` (order and reporting), helpers in
`vcfcf_alerts/client.py`. Choices the measurements left open:

- **The YAML owns the attachment.** An alert with no recommendations sends
  no map; a recommendation attached on the instance but not in the YAML is
  detached by the PUT and printed as a `detached` line, never silently.
- **Refused before sending:** a key without the `df`/`ud` prefix (whole run),
  a priority set not starting at 1 or with a gap, a reference that does not
  resolve to a factory recommendation (REST has no name lookup, so a
  built-in recommendation cannot be referenced by name), and the legacy
  inline `{description: ...}` form (per alert).
- **Import check:** top-level FINISHED, every RECOMMENDATION_DEFINITIONS
  summary FINISHED with `failed == 0` and `imported + skipped == total ==
  sent`. `skipped` was never observed (the re-import counters above), but is
  accepted as a WARN rather than an error, since 9.1.1 and `force=false` are
  unmeasured. Presence is decided by reading each key back with
  `GET /api/recommendations/{key}` (§Presence check: 200 present, 404
  absent, any other status reported as an error naming it), not by the
  counters.
- **Collision guard:** before importing, one `GET /api/alertdefinitions`
  list pass (every alert, matched by exact key in each alert's map); a key already attached to an alert the factory does not define
  (name not factory-prefixed and not among the alerts being synced) is
  refused, because a `force=true` import would rewrite that recommendation.
  This stands in for the stock-id guard, whose baseline has no
  recommendation ids (follow-up: add them).
- **Delete** (`vcfcf_alerts delete`, and bundle uninstall through the alerts
  handler): alert, then each attached key (any state) that a factory
  recommendation file (or the bundle's manifest) defines, unforced, each
  re-read by key to confirm a 404; other keys are kept and named. A non-404
  answer on that re-read is reported as an error, not taken as "gone".
  Bundle uninstall then also deletes every remaining key the manifest lists,
  attached or not and whether or not its alert was found, because bundle
  sync installs all of them; each is reported deleted, kept (a 500 "is
  referenced by", naming the alerts) or already absent (404 before the
  DELETE), and only a real failure counts as one. `vcfcf_alerts delete`
  (one alert by name) touches only the keys that alert carried: it has no
  manifest, and every other factory recommendation belongs to some other
  alert's YAML. When that alert is not on the instance, it instead removes
  the factory keys the alert's YAML (`content/alerts`) names, the same way
  (unforced, absent reported, kept when referenced): the way to remove a
  recommendation an earlier sync left attached to nothing. Exit codes for
  that case: 0 when something was deleted or kept as referenced, 1 ("not
  found: <name> (its recommendations are already absent)") when every key
  was already gone and nothing happened, or when no alert YAML has that
  name or it names no factory recommendation; a failed delete is 1 as for
  any failed event.
- **Alerts that cannot be sent orphan nothing** (fix after the first live
  run, 2026-12-14: six Synology alerts were refused for symptoms not on the
  instance, and their six recommendations were imported anyway). After the
  symptom list is read and before any import, each alert's REST body is
  built; an alert whose body cannot be built is refused, and a
  recommendation only refused alerts reference is not imported (a
  `skipped` line naming the alerts). Bundle sync still installs a manifest
  recommendation no alert references. Sync never deletes: an orphan from an
  earlier run is removed with `vcfcf_alerts delete "<alert name>"` or bundle
  uninstall.
- **Bundle uninstall** (`vcfcf_packaging sync --uninstall`, same fix and its
  framework review, `reviews/framework/packaging-uninstall-guard-2026-12-14.md`).
  Before anything is deleted, and listed before the deletes start:
  - *Sharing.* A file, or a recommendation key, that another sync-enabled
    manifest lists is kept and that manifest named. The manifests are every
    `bundles/**/*.yaml` and `third_party/*/PROJECT.yaml` of the uninstalled
    manifest's repo root (not the working directory), each loaded on its
    own; one that does not load stops the run (exit 1, the file named).
    Without `--force` the scan must exist, be non-empty, and include the
    uninstalled manifest itself, else exit 1, nothing deleted. A bundle's own
    manifest never counts (compared by resolved path; once by object
    identity, so every file "shared" with itself and uninstall deleted
    nothing). Release manifests (by path: a file in a `releases/`
    directory, `releases.is_release_manifest`, the one rule) never count:
    sync installs nothing from one. A NOTE names each release whose
    artifact is the bundle or one of its files, since content installed
    from that release's zip is the same content and is removed too.
  - *Ownership.* Super metrics, views and dashboards are deleted only as the
    instance object whose id is the YAML id (RULE-007); a same-named object
    with another id is kept, both ids named, even with `--force`. A view or
    dashboard name several objects carry is refused (none deleted, each id
    listed). Symptoms, alerts, custom groups and recommendations have no id
    the YAML fixes, so they go by name: a factory bundle deletes only
    factory-prefixed names (no override); a third-party bundle keeps a
    symptom or alert whose name is in the stock baseline
    (`stock_ids_baseline.json`: symptom and alert names), a recommendation
    whose key is in it (since 2027-01-01, #394; before that every
    recommendation was kept), and every custom group (the baseline has
    none), unless `--force`. An unloadable baseline keeps them too.
  - *Not checked.* Use outside bundles: a view or custom group used by a
    dashboard, report or policy of your own is deleted and that content
    breaks ("The view does not exist."). Only a super metric is protected,
    by the server's 409.
  - *Exit.* 0: every listed item is now absent (removed, or already
    absent). 3: nothing failed, but a listed item is still there: kept as
    shared, kept as not this bundle's, refused as in use (a super metric's
    409, a recommendation another alert references), or not deletable by
    uninstall (reports: no delete API), each named with its reason and
    counted in the summary, `NOTHING REMOVED` leading the last line when
    nothing was removed. 2: a failure. 1: fatal, nothing deleted.
- **Every state.** The alert-definition schema allows one state per
  severity, each with its own `recommendationPriorityMap`. The collision
  guard, the `detached` report and delete read the keys of all states; the
  read-back requires exactly one state (the factory writes one) and reports
  any other count as a mismatch.
- The distribution installers were unchanged by #346 (their alerts carried
  no map, and their PUT detached). They follow the same hybrid since
  template 2027-01-01-3: next section.

## 9.1.1 and the distribution installers (2027-01-01, issue #393)

`install.py` and `install.ps1` now do what `vcfcf_alerts sync` does, from
what the bundle zip carries: `content/recommendations.json` (`[{key, name,
xml}]`, `xml` being the rendered `<Recommendation key=...>` element) and a
`key` on every recommendation reference in `content/alerts.json`. The
builder refuses a bundle whose alert names a recommendation the bundle does
not carry, because the installer has no name lookup.

Order in the alerts step: build every alert's wire body (an alert the API
would refuse, such as priorities 1 and 3, is dropped here, and a
recommendation only dropped alerts use is not imported); refuse a key
without the `Recommendation-df-` / `Recommendation-ud-` prefix; collision
guard (one alert-definition list: a key attached to an alert that is
neither this bundle's nor factory-named is not imported; a list failure
imports nothing); import; verdict; `GET /api/recommendations/{key}` per
key; alert `POST` / `PUT` with the map; `GET /api/alertdefinitions/{id}` and
compare the map. An alert whose recommendation did not install is not
written. Uninstall: alerts first, then `DELETE /api/recommendations/{key}`
unforced for the recommendations the bundle owns (a factory bundle: factory
prefixed names; a third-party bundle: not under a stock key unless
`--force`), a 500 "is referenced by Alert Definition(s) [...]" is KEPT
naming the alerts (exit 3), and a re-GET must answer 404.

**Measured** with `storage-path-monitoring` built from the tree, each
installer, on `devel_9_1` (9.1.1) and `devel` (9.0.2):

| | 9.0.2 | 9.1.1 |
|---|---|---|
| Import of one recommendation, key absent (create) | FINISHED, `imported 1, skipped 0, failed 0, total 1` | same |
| Import of the identical recommendation, key present (`force=true`) | `imported 1, skipped 0, failed 0, total 1` | same |
| `GET /api/recommendations/{key}` after import | 200 | 200 |
| Alert `POST` and `PUT` with `recommendationPriorityMap` | map read back `{key: 1}` | same |
| Unforced `DELETE`, no alert using it | gone, re-GET 404 | same |
| A stock recommendation (`Recommendation-df-VMWARE-AddCPUToHost`) across install and uninstall | untouched (same description hash before and after) | same |

The full 9.1.1 import envelope for the re-import:
`{"state":"FINISHED","errorCode":"NONE","operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"contentType":"RECOMMENDATION_DEFINITIONS","state":"FINISHED", ...}]}`.
So `skipped` was again never observed: an identical re-import counts as
imported on all three versions.

**The stored description is normalized differently per version.** The same
XML text reads back from 9.0.2 with list lines as
`... majority. <br>\n  2. SSH ...` and from 9.1.1 as
`... majority.\n <br>\n 2. SSH ...`. Each version is stable (py and ps1
installs give the same stored text on one instance), so a description
cannot be compared byte for byte across versions, and a read-back check
must compare keys and the priority map, not the text.

Not proven live: a recommendation kept because another alert references it
(the 500 above is the 2026-12-14 measurement on 8.18.7 and 9.0.2; the
installers' handling of it is unit-tested only).

## Probe objects (all deleted, re-listed gone)

On each of 8.18.7 and 9.0.2: `[VCF CF] PROBE 346 ...` recommendations (REST
`ud` and zip `df`/`ud` keys), one REST symptom, REST and zip alerts. Final
re-list of alerts, symptoms and recommendations whose name, description or id
carries `PROBE 346` / `PROBE_346` / `probe346`: empty on both. Nothing created
on 9.1.1.

Follow-up (counters and presence check), on each of 8.18.7 and 9.0.2: three
zip `df` recommendations (one deleted mid-test) and one REST `ud`
recommendation; all deleted (204), same re-list empty on both.
