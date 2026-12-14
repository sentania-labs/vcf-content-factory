# Framework review: installer templates, verified dashboard delete (#378) and report feature floors (#369)

- Branch: `tooling/installer-template-delete-verify-fontcolor` (`8a1e8ba8`, `08cb5033` on `a8a126d1`)
- Area: `src/vcfcf_packaging/templates/install.py`, `install.ps1`, `README_framework.md`;
  `src/vcfcf_core/packaging/assembly.py`, `template_version.py`
- Date: 2026-12-14
- Verdict: **CHANGES REQUESTED** (1 BLOCKING / 3 WARNING / 3 NIT)

## Checks re-run

| Check | Result |
|---|---|
| Seven-package validate chain | all exit 0 |
| `vcfcf_packaging validate` (not in the chain) | exit 1, same on `origin/main` src: the Synology release needs a gitignored pak clone |
| New tests (`test_install_dashboard_delete_verify.py`, `test_install_report_feature_floors.py`) under pwsh 7.5.1 | 88 passed, 0 skipped |
| Full suite (Python 3.14.4, `PYTHONPATH=src`) | 5034 passed / 15 skipped / 7 failed. Six of the failures need the gitignored Synology clone. The seventh is the recursion test, which also fails on `origin/main` src (confirmed). |
| `bundle.json` for every `bundles/*.yaml`, built with `origin/main` src and with branch src | byte-identical (3 bundles; `vks-core-consumption-bundle` is the one with reports). No report in `content/` or `third_party/` sets `font_color`. Only SDK-adapter reports do, and they go into paks, not bundles. |
| Template bytes | `install.ps1` is still pure ASCII. LF line endings and no BOM on all three templates, file modes unchanged, no non-ASCII added. |
| Hand-written parity probes (pwsh 7.5.1 + Python), not part of the suite | the delete call failing over HTTP, the after-listing failing over HTTP, and a non-list `dashboards` answer (see W2) |

Tooling's numbers reproduce exactly.

## BLOCKING

### B1. CI never runs the new PowerShell code on Windows PowerShell 5.1

`.github/workflows/ci.yml:222`. Authority: RULE-018 (`knowledge/rules/posix-only.md`, the carve-out for shipped installers).

The `installer-ps` job is the only CI job with PowerShell. Its matrix is 5.1, pwsh 7 on Windows, and pwsh 7 on Linux. It runs a fixed list of three test files: `test_install_ps1_materialization.py`, `test_install_ps1_tls_and_advisories.py` and `test_install_alert_subtype.py`. Neither new test file is on that list. The `test` job runs on the lab pool, which has no PowerShell, so it skips them. As a result, `Get-ReportFeaturePlan`, `Remove-RfElement`, `Test-RfRefusedOn`, `Get-RfFirstThree`, `Format-PyRepr` and the parity cases for the verified delete never run on 5.1 or on Windows at all. The only place they have ever run is pwsh 7.5 on this Linux box.

The advisory harness does load `Uninstall-Dashboards` under 5.1. But its only dashboard-uninstall case asserts "does not throw", with one queued response, so it does not check the new outcomes.

A static scan of the added PowerShell found no PS7-only syntax (`??`, `?.`, ternary, `-AsHashtable`, three-argument `Join-Path`). That is not the same as running it.

- Failing scenario: any 5.1-specific difference in the new code would ship in every zip without CI going red. Candidates are ConvertFrom-Json shapes, `Sort-Object -CaseSensitive` over pscustomobjects, and HashSet enumeration.
- Fix: add `tests/test_install_dashboard_delete_verify.py tests/test_install_report_feature_floors.py` to the pytest command at `ci.yml:222`. Before merging, confirm all three `installer-ps` legs are green. This is a `.github/` edit, which is outside `tooling`'s write scope, so the orchestrator makes it in this PR.
- How established: confirmed by reading the workflow and `tests/ps_runner.py`.

## WARNING

### W1. Two remedies tell the user to do something the installer itself refuses

- Locations:
  - NOT DELETED remedy: `install.py:3210`, `install.ps1:4470`, `README_framework.md:182-183`.
  - Duplicate-name remedy: `install.py:3188-3190`, `install.ps1:4446-4448`.
- Authority: lesson `ui-delete-200-is-not-a-delete.md` (report the cause and the remedy).

**(a) NOT DELETED.** The message says "Run the uninstall signed in as '<owner>'", and the README says "Sign in as that owner and run the uninstall again". But both installers refuse any user other than `admin` once dashboards, views or reports are in scope (`install.py:3947`, `install.ps1:4850` and `:4990`, "requires the 'admin' account", exit 1).

- Failing scenario: a dashboard owned by `ops-team` survives, and the uninstall prints the remedy. The user runs `--uninstall --user ops-team` and is stopped at the admin guard with exit 1. Nothing the installer says works for them.
- Fix: in both templates and the README, change the remedy to: "delete it in the VCF Operations UI (Manage Dashboards) signed in as '<owner>', then run the uninstall again".

**(b) Duplicate name.** The message says "Delete them by id in the VCF Operations UI (Manage Dashboards), signed in as each one's owner". Manage Dashboards does not show ids, and the message does not name the owners, although the listing has them.

- Fix: print each copy as `<id> (owner=<owner>)`, then say: "In Manage Dashboards, delete the copies (they show under this name), each signed in as its owner, then run the uninstall again".
- Update the strings pinned by the tests on both sides.

How established: confirmed by reading the code. Not run against a live instance.

### W2. On a non-list `dashboards` answer, `install.ps1` reports "already absent" and exits 0, where `install.py` stops

`install.ps1:3297-3313` (`Get-AllDashboards`). Authority: the branch's own contract ("an unreadable list is never treated as empty") and the earlier review of the same envelope class (issue #116).

`install.py` `_dashboards_from_list_answer` rejects a `dashboards` value that is not a list. For the listing taken before the delete, that means `_die`, exit 1. `Get-AllDashboards` only rejects a missing or null member. A string, object or number goes through `@($dashboards | Where-Object { $_ })` as one junk entry.

- Failing scenario, confirmed with a pwsh probe: `{"dashboards":"oops"}`, `{"dashboards":{"x":1}}` and `{"dashboards":7}` all end with `Dashboard not found: [VCF CF] A`, so the summary says "already absent" and the exit code is 0. Python dies with exit 1 on the same answers.
- After the delete, both sides fail safe (NOT VERIFIED), but for different reasons.
- Fix: after the member probe in `Get-AllDashboards`, add `if ($null -ne $dashboards -and $dashboards -isnot [System.Array])`. Use the reason `getDashboardList 'dashboards' is not a list`: throw it under `-Strict`, otherwise `Write-Fail` it. An empty JSON array still arrives as `Object[]` on both 5.1 and 7, so the `[]` case is safe. Add a case with `"after": "not-a-list"` and one for the before-listing to the delete harness.

### W3. The shipped README does not describe the new behaviour, and its exit-code line is now wrong

`README_framework.md:100`. Authority: dimension 8, a loud downgrade has to actually be loud where the user reads.

The README says "Exit 0 on full success, 2 on partial failure". The new report-feature refusal exits 1 before anything is imported. So did the earlier widget-floor refusal, which is the same gap and was already there. The README also never mentions:

- `NOTE  FEATURE OMITTED`, which ends up in the attention trailer;
- the duplicate-name refusal on uninstall;
- that the drag-drop `Reports.zip` still carries `<FontColor>` and loses that template on 8.18.7. The wire doc says so, but the user-facing README does not.

Fix: change the exit-code line to "0 on success, 1 when the installer refuses before importing anything (instance version below a measured floor, unreadable dashboard list), 2 on partial failure". Then add one short paragraph each for the omission note, the duplicate-name refusal, and the drag-drop `Reports.zip` limit.

## NIT

### N1. No test covers a delete call that fails, or a target that was not listed before

`tests/test_install_dashboard_delete_verify.py`, `PS_CASES`.

My probe confirmed that both sides give the same outcome when `deleteTab` fails over HTTP: `Dashboard batch delete failed: ...`, which counts as a real failure and exits 2. The same holds when the after-listing fails over HTTP. Neither case is pinned.

Fix: add a `"delete": "raise"` case to both `FakeUI` and the harness's `Invoke-DashboardAction` stub. Assert the warning prefix, and assert exit 2 through `_run_uninstall`.

### N2. `_session_user_name` says it never exits, but it can

`install.py:3101`. The function promises "never raises, never exits". But `client._req` re-authenticates on a 401, and `Client.authenticate` calls `_die`. `SystemExit` is not caught by `except Exception`.

Fix: catch `(Exception, SystemExit)` and return None. The PowerShell counterpart's `Invoke-Api` has no re-auth, so it is not affected.

### N3. The attention trailer's heading misdescribes a FEATURE OMITTED line

`install.py:3705`, `install.ps1:2522`. The trailer heading says "(nothing failed, but content on the instance did not change)". A FEATURE OMITTED note goes under that heading, but the report *was* imported, without the element.

Fix: reword the heading in both templates to "nothing failed, but these need a look". Alternatively, print the omissions under their own short heading.

## Proven safe (walked, no finding)

- **Dimension 1, global and pak-specific leak.** The `bundle.json` addition only appears when a report sets `font_color`. Every current bundle's `bundle.json` is byte-identical to `origin/main` (confirmed). Neither template restates a version number (pinned by `test_floor_is_not_restated_in_either_template`). The floors come from `REPORT_FEATURE_MEASURED`.
- **Dimension 3, wire output.** The stripped XML equals `render_report_xml` of the `without_features` variant, for every version from `None` through 9.1.1. That covers 8.18.7.24000, 8.18.8 and 9.0.1, and three report shapes: colorize kept, the whole ContentFormatting removed, and two reports where only one is touched (pinned). The renderer never emits an empty `ContentFormatting`, so removing an emptied parent cannot also remove an existing one.
- **Live sync parity.** `_report_feature_plan` matches `apply_feature_fallback(..., "omit")` plus `feature_import_check` for every version in the test matrix, including `None`. The remedy text differs on purpose. An unreadable version behaves the same in both: an opted-in report is omitted, and a report without the opt-in warns and imports.
- **Version string shapes.** These use the same regex as the widget floors and `vcfcf_dashboards.client.get_ops_version`. `vRealize Operations Manager 8.6.2`, `VCF Operations 9.1.1-beta`, an empty string and None all read as unreadable (probe). This is conservative and consistent with live sync.
- **Duplicate-name refusal.** It is the same rule and text family as the factory's bundle-uninstall handler (`vcfcf_dashboards/handler.py:491-497`) and the lesson ("delete by id: a name can match several copies"). A normal install can produce such copies. The prefix migration investigation (`2026-11-18-dashboard-import-by-name-and-delete-noop.md` §1, §3) shows the pattern: rename a dashboard between versions, then re-import, and same-named copies appear. After that, uninstall exits 2 instead of silently deleting one copy and leaving the other. That is the honest outcome. W1(b) makes the remedy actionable.
- **Exit codes and wrappers.** qa-tester checks removal through the API, not through the exit code. No CI job runs the installers against an instance. 2 was already the uninstall failure code. Classifying "not found" by prefix covers every `<Type> not found: ` line both templates emit (grep), and uninstall warnings carry no bundle prefix, so the anchored match holds.
- **Backward compatibility.**
  - A new installer reading an old `bundle.json` sees no `features` and does nothing, without reading the version.
  - An old installer reading a new `bundle.json` ignores the extra keys and behaves as before #369. That only happens if someone mixes zips in one directory, and no bundle carries the element today.
- **The three edited harnesses.** The changes only add functions to load and a replayed `$script:SameIdCopyNote`. No assertion was removed or weakened.
- **Dimension 9, stale zips.** `CURRENT_TEMPLATE_VERSION` is bumped to `2026-12-14-1`, and the history entry says every `bundles/` manifest needs a rebuild.

## Not checked

- Windows PowerShell 5.1 and Windows itself: there is no runtime here (see B1).
- Live behaviour of anything: no instance.
- Release manifests under `bundles/releases/`. Their `bundle.json` was not regenerated, because the release loader needs the gitignored clones. The source grep shows no `font_color` in the content they pull from.
- `pak-compare`: not applicable, since no pak builder was touched.
