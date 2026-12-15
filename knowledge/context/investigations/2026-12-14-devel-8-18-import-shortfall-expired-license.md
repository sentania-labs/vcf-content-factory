# 2026-12-14: devel_8_18 imports of super metrics, views and reports do nothing (expired evaluation license)

**Question.** Why do content-zip imports of super metrics, views and report
definitions on devel_8_18 (Aria Operations 8.18.7 build 25423534) report
success while nothing lands, and is the cause the instance, the 8.18.7
version, or what the factory sends?

**Answer.** The instance. Its only license, an Enterprise **evaluation**
license, expired on **Mon 2026-12-14 09:41:19 CST**. Since then the instance
refuses `Configure -> Super Metrics -> Create` to every administrator (local
`admin` and an AD user in the `Administrator` role), and the content importer
drops every super metric, view and report definition, including a
byte-identical re-import of the instance's own export. Dashboards,
recommendations and symptoms are not gated and still import. Same 8.18.7 build
imported all three types on 2026-11-20, and the same minimal zips import on
9.0.2. Not the version, not the factory's zips.

The factory defect is separate and real: both distribution installers and the
factory sync print `OK` / status `ok` after these envelopes (section 5).

All times America/Chicago. Probe scripts and raw envelopes were kept in
session scratch only (not committed); the envelopes below are verbatim.

## 1. History: when these imports last worked on 8.18.7

From the instance itself (exports and UI listings, read 2026-12-14):

| Type | Newest object on devel_8_18 | Source |
|---|---|---|
| Super metrics | `modificationTime` 2026-11-20 13:57:05 (16 `[VCF CF]` SMs, two batches 13:41 and 13:57) | `SUPER_METRICS` CUSTOM export |
| Views | `creationTime` 2026-11-20 14:44:18 (4 `[VCF CF]` views) | `getGroupedViewDefinitionThumbnails` |
| Reports | `creationTime` 2026-11-16 20:47 (VOA reports, a pak install) | `getReportDefinitionThumbnails` |

Repo record: `2026-11-16-builtin-view-restore-sources.md` section 3, 2026-11-12,
8.18.7, `force=true` VIEW_DEFINITIONS import: `imported 90, skipped 0,
failed 0`. No committed 8.18.7 SUPER_METRICS or REPORT_DEFINITIONS envelope
exists (the 2026-11-13 review's evidence gap still held until this note).

Services on both devel and devel_8_18 were last started 2026-12-04 ~10:26 to
10:40 (`/api/deployment/node/services/info`, all `OK`). That restart is not
the cause: the license expiry is 10 days later.

## 2. The license (measured)

`GET /api/deployment/licenses` on devel_8_18 (key omitted):

```json
{"solutionLicenses": [{
  "productName": "vRealize Operations Manager Evaluation",
  "expirationDate": 1797262879987,
  "capacity": "unlimited Virtual Machines",
  "edition": "ENTERPRISE",
  "licenseType": "EVALUATION",
  "statuses": ["License expired on Mon Dec 14 09:41:19 CST 2026"]}]}
```

`GET /api/deployment/licenses/groups`: one group, `Unlicensed Group`,
`licenseIds: []`, holding the inventory.

On 9.0.2 and 9.1.1 `/api/deployment/licenses` answers 404 (HTML "Page Not
Found"); VCF Operations 9.x licenses elsewhere. The check below is 8.x only.

## 3. Measured imports on devel_8_18 (Q1, Q2, Q3, Q6)

Every import: `POST /api/content/operations/import?force=true`, multipart
`contentFile`, one at a time, task idle before each; polled until `endTime`
advanced. POST always answered 202 with
`{"fileName":"content.zip","force":true,"id":"8f5f7d73-...","links":[...]}`.
Top-level envelope every time: `state FINISHED`, `errorCode NONE`,
`errorMessages []`. No counter or message beyond what is shown, in JSON or
XML (`Accept: application/xml` returns the same fields), and the deprecated
`/api/content/progress` carries only state and times. There is no
per-content-type detail anywhere in the Suite API (both specs checked).

| Local time | Zip | Per-type summary (verbatim counters) | Duration | On instance after |
|---|---|---|---|---|
| 19:00:13 (other agent's probe-369 install, last envelope read back) | factory report | `REPORT_DEFINITIONS total 1 imported 0 skipped 1 failed 0 state FAILED` | 0.38 s | not listed |
| 19:26:27 | minimal SM, factory shape (`configuration.json` type `ALL`) | `SUPER_METRICS total 1 imported 0 skipped 0 failed 0 state FINISHED` | 0.26 s | GET by id 404; not in `/api/supermetrics` by name |
| 19:26:40 | one SM cut from the instance's own export (type `CUSTOM`, export's JSON entry unchanged) | `SUPER_METRICS total 1 imported 0 skipped 0 failed 0 state FINISHED` | 0.06 s | `modificationTime` unchanged (1795203700142) |
| 19:26:46 | the instance's `SUPER_METRICS` export, byte-identical | `SUPER_METRICS total 16 imported 0 skipped 0 failed 0 state FINISHED` | 0.04 s | `modificationTime` unchanged |
| 19:27:00 | minimal view (one exported ViewDef, new id, title, description) | `VIEW_DEFINITIONS total 1 imported 0 skipped 1 failed 0 state FAILED` | 0.09 s | not in `getGroupedViewDefinitionThumbnails` |
| 19:27:05 | the instance's `VIEW_DEFINITIONS` export, byte-identical (11 views) | `VIEW_DEFINITIONS total 11 imported 0 skipped 11 failed 0 state FAILED` | 0.56 s | (existing views untouched) |
| 19:27:13 | minimal report (CoverPage only) | `REPORT_DEFINITIONS total 1 imported 0 skipped 1 failed 0 state FAILED` | 0.07 s | GET by id 404; not in `getReportDefinitionThumbnails` |
| 19:30:04 | minimal SM again, after a 3.5 minute pause | `SUPER_METRICS total 1 imported 0 skipped 0 failed 0 state FINISHED` | n/a | GET by id 404 |

Signatures, now known to be license-gated on 8.x:

- **SUPER_METRICS:** `imported=0 skipped=0 failed=0` with `total=N`, per-type
  `state FINISHED`. Nothing counted at all.
- **VIEW_DEFINITIONS, REPORT_DEFINITIONS:** `imported=0 skipped=N failed=0`,
  per-type `state FAILED`, `errorMessages []`.

Note the view signature is identical to the >1024-character description trap
(`known_limitations.md` section 14). On 8.x, read the license before chasing
description length.

The installer runs of 2026-12-14 (VKS bundle at ~18:30 and ~18:49, probe-369
at ~18:58 and 19:00) all fall after the expiry. Their uninstall pass,
immediately after, found none of the eight VKS super metrics, the view or the
report (`Super metric not found`, `View not found`, `Report not found`): the
shortfall was real (measured from the uninstall log). The two
storage-path-monitoring SMs from the bundle sync are on the instance but with
`modificationTime` 2026-11-20 13:41, so today's sync did not write them.

### Privilege refusal (measured)

`POST /api/supermetrics` with a valid body:

| Instance, user | Result |
|---|---|
| devel_8_18, local `admin` | `403 {"message":"User does not have the required privileges to perform this operation.","moreInformation":[{"name":"errorMessage","value":"User does not have privilege : Configure -&gt; Super Metrics -&gt; Create"}],"httpStatusCode":403,"apiErrorCode":1510}` |
| devel_8_18, AD user, role `Administrator` | same 403 |
| devel 9.0.2, local `admin` | 201 (probe created, deleted 204, GET 404) |

An empty body answers 400 (`name`, `formula` may not be empty) on both
instances, so validation runs before the privilege check. The `Administrator`
role on 8.18 still lists `content.supermetric.create` and
`content.supermetric.import` (`/api/auth/roles/Administrator/privileges`, 470
privileges): the role is intact; the license removes the capability at
enforcement time.

Inferred, not measured: the importer applies the same license gate to views
and reports (no REST create path exists for either to test directly). The
evidence is circumstantial but tight: same 8.18.7 build imported all three
before the expiry; after it, even the instance's own unchanged export fails;
the gated set (super metrics, custom views, reports) matches the features an
expired or lower edition loses, while dashboards, recommendations and symptoms
keep working. The proof would be: apply a valid license, re-run the minimal
SM zip, expect `imported=1`.

## 4. Control on 9.0.2 (`devel`, Q4, measured)

Same three minimal zips (owner id and marker file content from devel's admin):

| Local time | Zip | Summary |
|---|---|---|
| 19:27:41 | minimal SM | `SUPER_METRICS total 1 imported 1 skipped 0 failed 0 state FINISHED` |
| 19:27:43 | minimal view | `VIEW_DEFINITIONS total 1 imported 1 skipped 0 failed 0 state FINISHED` |
| 19:27:45 | minimal report | `REPORT_DEFINITIONS total 1 imported 1 skipped 0 failed 0 state FINISHED` |

All three present afterwards (SM and report GET by id 200, view listed), then
deleted.

These are also the first recorded healthy SUPER_METRICS and REPORT_DEFINITIONS
envelopes with a `total`: `total` equals the objects sent (1 of 1). With the
8.18.7 round trip (`total 16` for 16 sent), that closes the gap the 2026-11-13
review named: `total` counts objects sent for SUPER_METRICS, VIEW_DEFINITIONS
and REPORT_DEFINITIONS too. Sample is small (n=1 healthy per type).

## 5. Why the factory prints OK (Q5, read from code at `fd78a863`)

Two separate holes.

**Super metrics** (`src/vcfcf_packaging/templates/install.py`):

- Line 1566: `_SHORTFALL_SEVERITY = {"DASHBOARDS": "error"}`. A SUPER_METRICS
  shortfall is a *warning*.
- Lines 1675 to 1688 `_record_import_shortfalls` prints warnings with `_warn`
  and returns only the *error* types, so it returns `[]`.
- Lines 2424 to 2426: `if _record_import_shortfalls(ctx, result): return`
  falls through, then `_ok(f"Imported {len(sm_dict)} super metric(s)")`.
  The OK count is `len(sm_dict)`, the number sent, never the envelope's
  `imported`.
- The ghost-state retry (2416 to 2422) needs `skipped > 0`, so the 0/0/0
  envelope does not trigger it either.

**Reports** (same file):

- Lines 535 to 550 `import_content_zip`: only the *top-level* `state` can
  fail the import (`if "FAIL" in state.upper()`, 535). A per-type
  `state=FAILED` (545) only prints `WARN: content type ...` and the body is
  returned.
- `_import_count_findings` (1583 onward) flags only
  `imported + skipped + failed < total`. `0 + 1 + 0 = 1 = total`, so no finding.
- `_install_reports` (3039 to 3042): `if _record_import_shortfalls(ctx,
  result): return` falls through, then `_ok(f"Imported {n_reports} report
  definition(s)")`, where `n_reports` counts `<ReportDef ` in the XML sent.
  Nothing consults `skipped`, `imported` or the per-type `state`.

**Views** are handled correctly-ish: `_all_skipped_summaries` (1540) flags
`imported == 0 and skipped > 0`, so the view gets a WARN and no OK, but it
lands in `advisories`, which do not change the exit code, so the run still
ends `Done. No failures` and exits 0.

**install.ps1** mirrors all three: severity table line 1957
(`$script:ShortfallSeverity = @{ "DASHBOARDS" = "error" }`), SM OK at 3720 to
3723, report OK at 4039 to 4042.

**Factory sync** has the same two holes:

- `src/vcfcf_supermetrics/handler.py` 82 to 100: status `failed` only when
  `import_shortfall_errors` (error severity, DASHBOARDS only,
  `src/vcfcf_dashboards/client.py` line 60) is non-empty; otherwise `ok`.
- `src/vcfcf_reports/handler.py` 116 to 125: `elif state == "FINISHED":` uses
  the top-level state, so `ok`.

## 6. Specification for `tooling`

Applies to `install.py`, `install.ps1` (parity), and the factory sync handlers
for super metrics and reports (views go through the dashboards path).

1. **Never print OK, or item status `ok`, from the count sent.** Print the
   envelope's `imported` for the content type, and print OK only when
   `imported == total` (or `imported == sent` when `total` is absent).
2. **A per-type `state` other than `FINISHED` is an error** for that type
   (exit 2 in the installers, item status `failed` in sync), whatever the
   counters say.
3. **`imported == 0` with `total > 0` is an error** for SUPER_METRICS,
   VIEW_DEFINITIONS and REPORT_DEFINITIONS, after the SM ghost-state retry
   has had its turn. Promote these three to error severity in
   `SHORTFALL_SEVERITY` / `_SHORTFALL_SEVERITY` / `$script:ShortfallSeverity`
   (evidence: section 4). Keep the shortfall message text but drop "What total
   counts ... has not been verified" for these types.
4. **License preflight on 8.x.** Before importing, `GET
   /api/deployment/licenses`; if the response is 200 and every
   `solutionLicenses[]` entry carries a status containing `expired` (or
   `expirationDate` is in the past), print one line naming it ("the instance's
   license expired on <date>; Aria Operations does not import super metrics,
   views or reports without one") and refuse those three types, still
   importing dashboards, symptoms, alerts and recommendations, or refuse the
   run. 404 (9.x) means skip the check. Never print the license key.
5. **The closing line follows the errors.** A run with any of the above ends
   `ERROR: <type> were not imported` (the existing `_lost_import_lines`
   path), never `Done. No failures`, and never the "refresh after ~5
   minutes" note for those types.
6. **Tests:** fixtures for the three verbatim 8.18.7 envelopes in section 3
   and the three healthy 9.0.2 ones in section 4.

### 6a. As implemented (installer template 2026-12-14-2, after the framework review)

Review: `reviews/framework/packaging-installer-import-honesty-auth-source-2026-12-14.md`.
Re-import evidence: `investigations/2026-12-14-content-import-reimport-envelopes.md`.

- **Strict types** (SUPER_METRICS, VIEW_DEFINITIONS, REPORT_DEFINITIONS):
  one shape table per implementation (`vcfcf_dashboards.client.STRICT_IMPORT_SHAPES`,
  `install.py _STRICT_IMPORT_SHAPES`, `install.ps1 $script:ShortfallShapes`;
  a test pins the three equal). The type's summaries are summed; the state
  is the first that is not FINISHED (absent reads as FINISHED); `sent` is
  the number of objects the import carried (`len(sm_dict)`, `<ViewDef `
  count, `<ReportDef ` count), and the result's `total` is not used.

  | Content type | State | imported | skipped | failed | Verdict | Tail |
  |---|---|---|---|---|---|---|
  | any | FINISHED | sent | 0 | 0 | ok | |
  | SUPER_METRICS | FINISHED | 0 | 0 | 0 | error | license |
  | VIEW_DEFINITIONS | FAILED | 0 | sent | 0 | error | license |
  | REPORT_DEFINITIONS | FAILED | 0 | sent | 0 | error | license |
  | any | FINISHED | more than sent | 0 | 0 | unconfirmed | |
  | anything else | | | | | error | neutral |

  Counters that are not whole numbers are `unconfirmed` (an error when the
  state is not FINISHED). A top-level task state other than FINISHED is an
  error. A total that differs from `sent` appears only inside an error
  message. "More imported than sent" is NOT CONFIRMED, not an error: it is
  not measured and does not mean anything was dropped.
- **The license tail** names the expired 8.x license only on the three
  measured 8.18.7 signatures above, and only when the instance could be 8.x
  (the licenses request did not answer 404). Otherwise the tail is neutral.
- **Super metric ghost retry** fires on any `skipped > 0` (all three sites:
  `vcfcf_supermetrics.client`, `install.py`, `install.ps1`); the verdict is
  taken from the retry's result.
- **Dashboards** keep the shortfall rule against `total`. Dashboards
  imported while the views in the same import were not are a WARN plus an
  attention line (installers) or a `warn` item (sync), not a clean OK.
- **The installers write the true views count** into the import's
  `configuration.json` (`install.py _install_dashboards` `n_views`,
  `install.ps1 Install-Dashboard` `$nViews`), previously a hard-coded 1.
  The dashboards count stays 1 (unmeasured).
- **License preflight**: the installers refuse the whole run (exit 1)
  because views ship inside the dashboards' import; in sync, each handler
  fails its own items. Every `solutionLicenses[]` entry must be expired: by
  a status string containing `expired`, or with none, by an
  `expirationDate` before the server's `Date` header (without the header,
  such an entry is not counted). A 404, a non-200 status, a body that is
  not JSON or a transport error skips the check. A failed re-authentication
  on a 401 stops the run.
- **Override**: `--ignore-expired-license` (`install.py`),
  `-IgnoreExpiredLicense` (`install.ps1`), `VCFOPS_IGNORE_EXPIRED_LICENSE=1`
  (sync). With it the refusal becomes a WARN plus an attention line, the
  import goes ahead, and the result decides. The refusal names the
  override.
- Exit codes are unchanged: 0 success, 1 refused before import, 2 partial
  failure. An `error` verdict always goes to the ERROR list (exit 2) and the
  closing ERROR line says what was found.

## 7. For lab-admin

Nothing to read in appliance logs; the cause is visible through the API.
Action on devel_8_18 (vcf-lab-operations-devel-8): apply a valid license, or a
fresh evaluation if that is the lab's practice (Administration > Management >
Licensing). This is Scott's call: it is a license key. After it, verify with
one factory SM import (expect `imported=1`) before re-running the VKS bundle
acceptance. Failing import window for anyone who wants the logs anyway:
2026-12-14 18:28 to 19:31 CST (analytics and `view-bridge` logs on the node).

## 8. Clean-up

Probe objects: SM `0e18a7a1-0818-4c0f-9a00-000000000001`, view `...0002`,
report `...0003`, all named `[VCF CF] PROBE 8.18 import ...`, and one REST SM
`[VCF CF] PROBE 8.18 import SM REST`. On devel_8_18 none was ever created
(re-listed by id and by name: absent). On devel 9.0.2 all four were created
and deleted (SM `DELETE` 204, view `deleteView`, report
`deleteReportDefinitions`); re-listed: absent. Both import tasks idle
(`FINISHED`) at the end. The 8.18.7 round-trip re-imports of the instance's
own SM and view exports changed nothing (they did not import).

## Not determined

- Whether a valid license restores imports (cannot apply one).
- Whether views and reports are refused by the same privilege check or a
  separate edition gate inside the importer (no REST create path to test).
- Whether the dashboard path is gated by a different license condition that
  an expired evaluation does not trip (dashboards imported today).
- Report round trip of an existing report: skipped on purpose. devel_8_18 has
  no custom report to export; re-importing a stock report would write over
  built-in content.
