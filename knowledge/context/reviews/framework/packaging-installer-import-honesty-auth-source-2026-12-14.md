# Framework review: installer import honesty, expired-license preflight, non-local UI login (template 2026-12-14-2)

- Branch: `tooling/installer-import-honesty-and-auth-source`, commits `6c526a1c` (tooling) + `9c893c06` (CI list, lesson wording) on `8d1382c5` (investigation note), base `origin/main` `fd78a863`.
- Surface: `src/vcfcf_packaging/templates/install.py`, `install.ps1`, `README_framework.md`; `src/vcfcf_core/packaging/template_version.py`; `src/vcfcf_dashboards/client.py`, `handler.py`, `ui_client.py` (text); `src/vcfcf_supermetrics/handler.py`; `src/vcfcf_reports/handler.py`; tests and PS harnesses.
- Verdict: **CHANGES REQUESTED** (1 BLOCKING, 6 WARNING, 9 NIT).

## Checks re-run

| Check | Result |
|---|---|
| Full suite, `PYTHONPATH=src python3 -m pytest -q` (Python 3.14, pwsh 7 present) | 5213 passed, 15 skipped, 6 failed. Matches tooling. The 6 (`test_release_naming_phase_v2_item1.py` x5, `test_validator_phase2.py` x1) also fail on `origin/main` in a clone without the gitignored pak clones: environmental. |
| Seven validators | all exit 0; tree clean after. |
| Merge with PR #390 (`afae8c3f`) and PR #391 (`2745f248`) | `git merge-tree` clean against each; a three-way local merge in a scratch clone is clean, and the overlapping suites (import honesty, UI login both sides, bundle uninstall sharing, delete verify, reports bundle context, all-skipped, shortfall/floor, alerts recommendations, account restart) pass on the merged tree: 590 passed. |
| Windows PowerShell 5.1 | not available here. One 5.1-only break reproduced by emulation (B1). |
| Live instance | none (by mandate). |

## BLOCKING

### B1. `install.ps1:3477` Get-UiAuthSourceEntry: on Windows PowerShell 5.1 every directory-source lookup refuses as "not found; available: (none)"

Authority: RULE-018 (shipped installers must work on native Windows); the template's own note at `install.ps1:2966` ("ConvertFrom-Json on pwsh 7 enumerates a top-level array", i.e. 5.1 does not).

`$list = @(ConvertFrom-Json -InputObject $Text)`. On 5.1, ConvertFrom-Json writes a top-level JSON array as one object, so `@(...)` is a one-element array whose element is the whole list. `$sources = @($list | Where-Object { Test-JsonObject $_ })` then sees one item, an `Object[]`, which `Test-JsonObject` rejects, so `$sources` is empty.

Failing scenario, reproduced by emulation: I extracted the shipped function with the AST, as the harness does, and ran it on pwsh 7 with `ConvertFrom-Json` proxied to `-NoEnumerate`, which is the 5.1 behaviour. Input: the getAuthSources list `[{"id":"localItem","name":"Local Users"},{"id":"8d0c-ad","name":"ad","type":"AD"}]`, wanted `ad`.
- pwsh 7 native: `ENTRY id=8d0c-ad`.
- 5.1 emulated: `REFUSAL: UI login: auth source 'ad' not found on ops.example.test; available: (none). ... No credential was sent.`

Part B therefore does nothing on 5.1, and its message is false. It fails closed: no credential is sent.

Fix: `$parsed = ConvertFrom-Json -InputObject $Text; $list = @($parsed)`. Assignment keeps 5.1's single array, and `@()` of an array is the array. On pwsh 7 the enumerated output is re-wrapped. I verified both modes for one-element, two-element and empty lists. Add a one-source and a two-source lookup case to the parity test so CI's 5.1 leg exercises it.

Caught by CI? Probably. `test_install_ui_login_auth_source.py::test_install_ps1_matches_install_py` drives the real function on the 5.1 leg, so the PR would open red. It is a pre-PR gate miss either way.

## WARNING

### W1. Partial ghost-state super metrics are now a hard ERROR with a false license diagnosis, and the self-heal never runs

Locations: `install.py:2832-2843`, `install.ps1:1900` (`Get-SmGhostStateSkipCount`) and `Install-Supermetrics`, `vcfcf_supermetrics/client.py:636-643`, `vcfcf_dashboards/client.py:170` (`_strict_tail`).

Authority: `wire_formats.md` §SM ghost state ("treats it as already exists and returns skipped=1 … re-import … reports imported=N"); the spec, investigation §6 item 3 ("after the SM ghost-state retry has had its turn").

The retry triggers only on `imported == 0 and skipped > 0`. Scenario: a five-SM bundle with two SMs in ghost state gives `SUPER_METRICS total 5 imported 3 skipped 2`. There is no retry. The strict rule now ends the run on exit 2 with "…imported 3 of 5 (skipped=2)… On Aria Operations 8.18.7 the same signatures came from an instance whose license had expired". On 9.x that sends the operator to a license that is fine, for a shape that is not the measured signature (the measured ones are 0/0/0 for SMs, and per-type FAILED with skipped=N for views and reports).

Fix:
1. In all three call sites, retry once on `SUPER_METRICS skipped > 0`, not only on all-skipped.
2. Append `EXPIRED_LICENSE_HINT` only for the measured signatures: SM `imported=skipped=failed=0`, or a per-type state FAILED on views or reports. For any other strict shortfall, use a neutral tail ("check on the instance which exist; report it with the import envelope"). Change all three copies and the parity cases.

Inferred from code; I did not run it.

### W2. A healthy super metric re-install under `force=true` has never been measured, and the strict rule makes any skip exit 2

Authority: investigation §4 (healthy SUPER_METRICS n=1, a fresh import); the 2026-11-13 review's evidence-gap note; doctrine (unproven is a finding).

Views re-imports are measured: `imported=1` every time under `force=true` on 9.0.2, and `imported 90 skipped 0` on 8.18.7. Super metric re-imports of existing objects on a healthy instance are not measured anywhere in the repo. The only SM skips on record are ghost state.

If any version counts existing SMs as `skipped`, every bundle upgrade carrying SMs goes from `OK` / exit 0 to `ERROR: SUPER_METRICS were not imported` / exit 2. Sync goes to status `failed`.

Fix, before the PR: one `api-explorer` measurement on 9.0.2 and 9.1.1. Import a one-SM factory zip, then import the identical zip again, and record both envelopes verbatim in the investigation note. If the second one reports `skipped`, exclude SM `skipped` from `STRICT_IMPORT_TYPES`' imported<total rule (all three copies).

### W3. The license preflight is a hard refusal on an inferred cause, with no override and an unrecorded healthy payload

Locations: `install.py:2420` `_preflight_license`, `install.ps1:2756` `Invoke-LicensePreflight`, the three sync handlers.

Authority: investigation §3 ("Inferred, not measured"), §2 (one expired payload recorded, no valid one).

The rule is right for the one recorded payload. My answers to your question 3:
- 9.x 404: skipped.
- One expired and one valid license: not refused (tested).
- 401, 403, 500, non-JSON or transport failure: skipped.
- Perpetual license with no or zero `expirationDate`: not expired.
- Comparison: UTC on both sides (`time.time()`; `[DateTime]::UtcNow` against a UTC epoch).
- Date text: invariant culture on PowerShell.

But a valid 8.x license entry has never been read. If its `statuses` text contains the substring "expired" in any other sense, or an instance is licensed some way `solutionLicenses` does not show, the whole run exits 1 with no way through. That happens although the import-result check now reports honestly on its own.

Fix:
1. Add an explicit override, `--ignore-expired-license` / `-IgnoreExpiredLicense` / `VCFOPS_IGNORE_EXPIRED_LICENSE=1`, that downgrades the refusal to a WARN plus an attention line. Do the same in sync (a flag on bundle sync).
2. Record a valid-license 8.x `GET /api/deployment/licenses` as a test fixture once devel_8_18 is relicensed. Until then, say "unmeasured" in the README.

The refusal text itself is worded as an inference ("the license as the cause is inferred, not proven"). That part is fine.

### W4. The Windows UI login transport was rewritten and never run against VCF Operations

Location: `install.ps1:3601` `Invoke-UiHttp`, `install.ps1:3647` `Start-UISession`.

Authority: user rule "Done means seen working"; RULE-018.

The Local path's form is byte-for-byte the old one (pinned by `test_install_ps1_local_form_is_byte_for_byte_the_legacy_one`). The transport is not: `Invoke-WebRequest` is now `HttpClient` for the seed, the POST and `index.action`, on every Windows uninstall that removes a dashboard, view or report. What the tests prove:
- The stub harness proves the flow.
- The loopback test proves no-redirect and cookies over plain http on each interpreter.

What nothing proves:
- (a) TLS against a real appliance.
- (b) On 5.1, that `HttpClientHandler` honours the legacy `ServicePointManager.CertificatePolicy` set for `-SkipSslVerify`. I believe it does on .NET Framework, by inference.
- (c) That the appliance accepts a request with no `User-Agent`. HttpClient sends none; `Invoke-WebRequest` and `requests` always did.
- (d) The seed GET no longer follows a redirect in PowerShell but still does in Python, so the two templates differ there.

Fix:
1. Set `$script:UiHttp.DefaultRequestHeaders.UserAgent` to a fixed string, or the old `Invoke-WebRequest` default.
2. Have `qa-tester` run one `install.ps1 -Uninstall` of a bundle with a dashboard and a view, as Local `admin` with `-SkipSslVerify` on pwsh 7, against devel 9.0.2 and devel_8_18, before the PR.

5.1 on a real Windows host remains CI's job plus a later QA pass.

### W5. An answer that echoes the URL-encoded password is printed unredacted

Locations: `install.py:1159` `_ui_safe_answer`, `install.ps1:3554` `Get-UiSafeAnswer` (and the same `vcfcf_common.ui_login.safe_answer` in #390).

Authority: `auth_source_wire_formats.md` Client rule 3 ("Never echo an answer that could contain the form").

Only the literal password is replaced. The form is sent URL-encoded, so an echo carries the encoded form. Confirmed by running the template: password `S3cr$t!pw@1`, answer `bad request: userName=admin&password=S3cr%24t%21pw%401`, and the message printed `unexpected answer 'bad request: userName=admin&password=S3cr%24t%21pw%401'`.

A full-form echo happens to be caught first by the `forceLogin` keyword, because the form carries `forceLogin=false`. The operator then gets a wrong "another session is active" message, but no leak. A partial echo leaks.

Fix: in both templates also redact `urllib.parse.quote_plus(pw)` and `quote(pw, safe='')`. In PowerShell that is `[uri]::EscapeDataString($pw)` (the encoding it sends) and `[System.Net.WebUtility]::UrlEncode($pw)`. Better: when no marker or keyword matched, report only "an answer of N bytes" and never its text. Add the partial-echo case to `test_the_answer_never_carries_the_password` and the PowerShell parity test. Raise the same on #390.

### W6. "Measured on 8.18.7, 9.0.2 and 9.1.1" is shipped to operators without a committed record

Locations: `install.py:3527`, `install.ps1:4910` (`NOT DELETED` remedy), `README_framework.md`, `ui-delete-200-is-not-a-delete.md`, `dashboard_delete_api.md`, `prefix_migration.md`, `ui_client.py:111`.

Authority: RULE-015 (cited artifacts must be committed). `dashboard_delete_api.md` itself now says "no investigation note in the repo records those two runs yet".

Fix: commit a short investigation note for the two 2026-12-14 QA runs (instance, version, session user, listed owner, delete answer, re-list result) and cite it from the lesson and the API doc.

## NIT

- **N1.** `install.py:2846-2849`, `:2938-2941`, `:2958-2961`, `:3477-3480` and the PowerShell twins: a verdict of `error` (a top-level state that is neither FINISHED nor contains FAIL) goes to `_record_unconfirmed`, which prints `NOT CONFIRMED: …the import task finished with the state X` at exit 0. No such state is recorded, so this is not reachable today. Fix: route `error` to `ctx["warnings"]` with the `IMPORT SHORTFALL: ` prefix (exit 2), or say in the docstring that the callers treat it as unconfirmed.
- **N2.** `_lost_import_lines` / `Get-LostImportLines`: the closing reason is keyed on the type only. A per-type-state error closes on "shows fewer imported than it carried" for strict types, and on the widget-type cause for DASHBOARDS. Fix: carry the finding kind (shortfall, state or not-imported) into the closing line.
- **N3.** `install.py:4165`, `install.ps1:2803`: the attention header "(nothing failed, but these need a look)" sits over `NOT CONFIRMED` lines, where the installer does not know whether anything failed. Fix: "(no failure was reported, but these need a look)" in both, with the parity pin updated.
- **N4.** The `expirationDate` fallback compares against the client clock. A client clock far ahead can refuse a valid license with no status text. Fix: use the response `Date` header as "now" when present, in all three copies.
- **N5.** `install.py:2436` `except (Exception, SystemExit)`: a 401 whose re-auth fails prints `ERROR: …` through `_die` and the run then continues. PowerShell never re-auths, so the two differ. Fix: catch `Exception` only and read the endpoint without the re-auth wrapper.
- **N6.** Client rule 9: the installers' Suite API token login, made before any UI login, sends the typed source name. The new spelling map closes the known local display names, but a localized one (only recognisable through the lookup) still goes to the Suite API, which is unmeasured there. The code is unchanged from before. Fix: either do the anonymous getAuthSources lookup in `Authenticate` / `Client.authenticate` and send `Local` for id `localItem`, or name the limitation in the README.
- **N7.** The comments cite `vcfcf_common.ui_login.LOCAL_SPELLINGS`, which exists only after #390. No test pins the installer copies against `ui_login`. I compared them on the merged tree: only "factory" becomes "installer". Fix: after #390 lands, add that parity test.
- **N8.** Bundle sync on an expired 8.x instance: the SM, view and report handlers refuse, but `DashboardsHandler` still imports dashboards whose views were refused. The installer refuses the whole run for exactly this reason. Exit 2 is honest. Fix: run `expired_license_refusal` in `DashboardsHandler` when `views_by_name` is non-empty, or document the difference.
- **N9.** Test gaps:
  - No parity case for the ghost-state retry under the new verdict: retry heals to OK, or retry still skipped to ERROR.
  - The new `install.ps1` symptom and alert delete-status check has no harness case: a 500 on the DELETE should give the warning and exit 2. Add both.
  - `README_framework.md` "no total that matches what was sent" misstates the rule. With a total, `imported` is compared to `total`, not to what was sent.

## Answers to the brief's questions (short form)

1. **False failures.** Every recorded healthy envelope still prints OK at exit 0:
   - 9.0.2 controls, SM, view and report, each 1/1.
   - Owner-mapping A/D/E/F2 (1/1 both types).
   - Re-import B1/E1/J2 (2/2).
   - 8.18.7 views 90/90.
   - DASHBOARDS Section-floor controls.

   Owner-mapping skips (C, D2, F1, DASHBOARDS 0/1) keep their advisory at exit 0. The 8.18.7 expired envelopes and the 1025-character description now error; the description case already died on the top-level FAILED.

   Synthetic fixtures with no `total` and a partial skip now print NOT CONFIRMED (exit 0) instead of OK.

   Two risks remain (W1, W2): partial ghost-state SMs, and an unmeasured SM re-install. Re-installed views are measured healthy.

   NOT CONFIRMED at exit 0 is the right side to err on for unmeasured shapes. It is loud: an inline WARN, an attention-list entry, and the final line changes. Only the header wording overclaims (N3).
2. **False successes.** I found none. In both templates all four types print OK only from `imported == total`. SMs: shortfall or strict error returns before OK, and the ghost retry is followed by the same check. Views: a strict error lands in `short`. All-skipped with no total is an advisory, and anything else not ok is NOT CONFIRMED. Reports: as for SMs. Dashboards: verdict plus the end-of-run materialization check. Sync: SM, views and reports use `import_type_verdict`. Dashboards sync's `ok` comes from the by-id materialization check, which is stronger.
3. **License preflight.** See W3 and N4.
4. **Parity.** The parity tests pass on pwsh 7. Not compared: the ghost-retry flow, the run-level exit code, and the 5.1 JSON unwrap (B1). Number and date text is culture-invariant: PowerShell string expansion is invariant and `Format-EpochMs` uses InvariantCulture.
5. **5.1.**

   Verified by reading:
   - no `??`, `?.`, ternary or `&&`;
   - `-SkipCertificateCheck` and `DangerousAcceptAnyServerCertificateValidator` are guarded to Major 6 and up;
   - `-MaximumRedirection` and `-SkipHttpErrorCheck` are gone;
   - `System.Net.Http` exists on .NET 4.5+;
   - `Format-EpochMs` avoids `FromUnixTimeMilliseconds`;
   - the file is pure ASCII, so it needs no BOM;
   - redirect refusal is `HttpClientHandler.AllowAutoRedirect = $false`, which returns the 3xx on both editions, and the loopback test proves that per interpreter in CI.

   One 5.1-only break found (B1). Unverifiable here: TLS and certificate policy (W4).

   The CI 5.1 job runs the real `Get-UiAuthSourceEntry`, `Get-ImportTypeVerdict` and `Test-ExpiredLicense`, and the real `Invoke-UiHttp` on loopback. It stubs `Invoke-Api` (so not `Invoke-RestMethod`'s JSON on 5.1), `Import-ContentZip`, and everything with TLS.
6. **Part B security.** The password reaches no output except through W5. In PowerShell, error records keep the source text and not the values: I checked that `InvocationInfo.BoundParameters` is empty for a .NET method failure inside the function, and nothing writes to Verbose or Debug. The lookup and the POST share one session (Python `s`, PowerShell `$script:UiHttp`) and one certificate setting. Every refusal before the POST is true to "No credential was sent", and an unreadable lookup never falls back to the local login. The Local form is byte-identical in both. The old case difference was moot, because both `Resolve-AuthSource` functions already folded `local` in any case to `Local`.
7. **The admin guard.** Part B helps only an `admin` account on a directory source; before this change that login always failed with `?`. The Suite API token login is a separate path: it sends the typed name, untouched apart from the new local spellings. Rule 9 applies only partly (N6).
8. **Exit codes.** README and code agree: 0 (with the attention list), 1 (the floors, the license refusal, a UI sign-in that cannot proceed before any delete, an unreadable dashboard list), 2 (any error finding). The exception, by design, is an all-skipped view summary with no total, which stays an advisory at exit 0.
9. **Part C.** The wording is correct and pinned. The closing line is pinned in both templates (Python and PowerShell `absent` parity). The `install.ps1` delete-status change is correct by reading: success returns 200 through `Get-StatusCode`, an error envelope returns its status. It is untested (N9).
10. **Sync.** Same as answers 1 and 2. The reports handler's top-level non-FINISHED is now `failed`. Only FINISHED is ever recorded, and the shared `import_content_zip` already raises on FAILED, so it catches no healthy case. A failed item does not stop later types in bundle sync (the syncer continues, exit 2). That is right for honesty, but see N8.
11. **Merges.** No textual or test conflicts with #390, #391 or both (590 overlap tests pass on the three-way merge). Semantically, #391 adds `outcome=` to delete items and does not touch the sync verdict paths. For #390, see N7.
12. **Version.** `CURRENT_TEMPLATE_VERSION` is bumped to `2026-12-14-2` with a history entry. The remaining `2026-12-14-1` mentions are historical "since" references. `BUILDKIT_VERSION` (`1.0.30`) and the kit-vendored files are untouched. Because `templates/` changed, every distribution zip is stale: delegate a full `content-packager` rebuild of `bundles/` after merge.

## Not checked

- Windows PowerShell 5.1 on a real host (B1 is emulated). TLS on any edition.
- Live behaviour of anything: SM re-install counters (W2), a valid 8.x license payload (W3), the appliance's response to a UA-less login (W4).
- `pak-compare` and the render regression: not applicable, since no renderer or builder changed.
- Pre-existing gap outside this diff, for a follow-up issue: `install.py:4418/4435` compares `user != "admin"` exactly, while `install.ps1` uses case-insensitive `-ne`.

## If shipped as-is

Windows PowerShell 5.1 operators uninstalling as a directory-source `admin` get a false "auth source not found; available: (none)", with no credential sent. Every other operator gets honest import results. Two exceptions: a bundle with partly-ghosted super metrics, or (if W2's unmeasured shape exists) a super metric re-install, now ends on exit 2 with a misleading expired-license hint. And an 8.x instance whose licenses all read as expired cannot be installed to at all.
