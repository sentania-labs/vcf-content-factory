# Framework review: installer recommendations, stock recommendation keys, uninstall in-use check

- **Date:** 2027-01-01
- **Branch:** `tooling/installer-recommendations-and-in-use` (uncommitted working tree) against `main` d960df75
- **Issues:** #393, #394, #396
- **Area:** `src/vcfcf_packaging/templates/` (install.py, install.ps1, README_framework.md), `src/vcfcf_core/packaging/assembly.py`, `src/vcfcf_core/stock_ids/`, `src/vcfcf_packaging/{stock_ids,syncer,cli}.py`, `src/vcfcf_alerts/`
- **Verdict:** APPROVE (0 BLOCKING / 7 WARNING / 6 NIT)

No live instance was touched. Nothing under `src/` was edited. The only
file this review wrote is this report.

## What was re-run

| Check | Result |
|---|---|
| Test suite, default selection | 5923 passed, 67 skipped, 134 deselected (slow) |
| Test suite, `-m slow` | 134 passed |
| Changed and new tests alone, `-rs` | 245 passed, none skipped (pwsh 7.7.1 harness ran) |
| Seven-package validate chain | all seven exit 0; `vcfcf_packaging validate` OK |
| Build every manifest (3 in `bundles/`, 14 in `bundles/releases/`) to scratch, cache-only, `VCFOPS_*` unset | all 17 build; `dist/` and `adapter_describe_cache/` untouched (`git status` identical before and after) |
| Baseline, other sections | only removed lines in the diff are the five zero-count lines for `recommendation`; every other id line is unchanged |
| Baseline, regeneration | byte-identical to the committed file with the documented command, the four holding inventories, and a real checkout of the retired vsanperf repo (commit 1c843a56). See W5 for what happens without that checkout |
| 9.1.1 vs 9.1.2 captures | separate: 1073 and 950 keys, 158 only on lab-c, 35 only on lab-d. Both versions count 915 because the section is exactly 378 (all four) + 303 (b, c, d) + 234 (c, d) + 13 (a, b) |
| Baseline content scan | no factory, pak, lab-name or secret-looking entry in the 928 keys or their names |
| Secrets (RULE-008) | none in the new tests, fixtures or docs; hosts are `ops.example.test`, tokens are `"t"` / `"csrf"` |
| install.ps1 | ASCII only, LF only; `exit` inside `try` runs `finally` (checked in pwsh) |
| Windows PowerShell 5.1 | not run here; CI has a `windows-latest` / `powershell` leg that runs the same harness tests |

Python came from a throwaway venv in scratch (the repo has no `.venv`).

## Claims checked

- **A (#394):** confirmed. 928 keys, counts and version tags match the inputs key for key. Rule as described.
- **B (#393):** confirmed in both installers. Import by content zip, key read-back, map on POST and PUT, map read-back, alert withheld when its recommendation did not install, unforced delete. A built `storage-path-monitoring.zip` carries `content/recommendations.json`, a `key` on each alert reference, and `{name, key}` items in `bundle.json`. A bundle whose alert names a recommendation it lacks raises `BundleValidationError`. No manifest in the repo is affected.
- **C (#396):** confirmed, with the holes in W1 to W4.
- **D:** confirmed. `NOTE: MATERIALIZATION PENDING` only when incomplete, adapter kinds known, none missing. Default wait still 180 s.
- **E:** confirmed. OK only on a 302, WARNING otherwise, delete phase under `try/finally` in both scripts, login outside it with nothing that can throw in between.
- **Template version:** `CURRENT_TEMPLATE_VERSION` is `2027-01-01-3`, a fresh build stamps it, and the history entry matches the diff. It says every dist zip is stale and names `content-packager`. The rebuild still has to be delegated.
- **Escape anchors:** render path untouched. The standalone content-import path gains one file (`recommendations.json`) and one key per alert reference; nothing pak-specific leaks global. No new key derivation.

## WARNING

### W1. Dashboards of later bundles are excused as referrers before they are gone

`install.py:5202` (`_inuse_skip_ids`), `install.py:5836`; `install.ps1:6532`, `install.ps1:7755`.
Authority: `knowledge/context/api-surface/content_in_use_discovery.md` ("any doubt leaves the object in place"), issue #396.

`later_ids` is every dashboard and report the not-yet-processed bundles
*list*, not ones this run has removed. Scenario: one zip, bundles A and B
selected, B's dashboard D uses a view V that A lists. A's view step skips D
(it is in `later_ids`) and deletes V. B's dashboard delete then leaves D in
place, which is the measured case for a dashboard owned by another account
(installed as a service user, uninstalled as admin). D stays with a dead
widget. The run exits 2 for D, but V is gone, which is the failure #396
exists to stop. Nothing documents this.

Fix: delete every selected bundle's dashboards and reports first, then run
the view and group steps, so a referrer is excused only when verified gone.
Or drop `later_ids` and accept a KEPT when bundles are uninstalled together.

### W2. Report ids are marked gone without being verified

`install.py:4552`; `install.ps1:7309`.

`gone_ids` is described as "verified gone". That holds for dashboards (they
are re-listed). Reports are added as soon as the batch delete call returns.
The in-use export is taken after the deletes, so a report that is really
gone is not in it and needs no skip entry. The entry only ever matters for
a report that is still there, and then it hides that report as a referrer
and the view it shows is deleted.

Fix: do not add reports to `gone_ids`. Let the export be the truth.

### W3. An export with no report count is accepted as zero reports

`install.py:5090`; `install.ps1:6303`.

`dashboards` must be present and whole; `reports` defaults to 0 when the
key is missing. Probe: a `type: ALL` export with no `reports` key and no
`reports.zip` is accepted and returns zero reports, so every report
referrer is invisible. A scope-ALL export that asked for
`REPORT_DEFINITIONS` always has stock reports (79 on the labs), so a
missing key means reports were not exported.

Fix: require `reports` the same way `dashboards` is required.

### W4. A group kept in the same step still excuses itself as a referrer

`install.py:5195`, `install.py:5280`; `install.ps1:6446`, `install.ps1:6651`.

`removing` is every found group in the bundle, fixed before any verdict.
Probe: bundle groups A and B, B's rule names A, B has a policy. B is KEPT
for the policy. A has no referrer (B is in `removing`) and is deleted. B
stays on the instance with a rule naming a group that no longer exists.

Fix: compute to a fixpoint. A group that is blocked leaves `removing`, then
re-check the rest.

### W5. The baseline's inputs are local-only and the doc does not say so in RULE-015 terms; one exclusion depends on an unregistered clone

`knowledge/context/stock_id_guard.md:450-451`; `tests/test_stock_id_recommendations.py` (`test_committed_baseline_holds_no_factory_or_pak_recommendation`).
Authority: `knowledge/rules/cited-artifacts-reproducible.md` (RULE-015).

The four inventories live in "the maintainer's baseline-inputs archive" and
`$VSANPERF` is "a clone of the retired" repo, which is in no fetch
registry. That follows how the 2026-11-12 inputs are handled (variables for
local paths), but RULE-015 asks the citing doc to say outright that the
artifact is local-only and the file is not reproducible from a clone. The
new section says a *full* regeneration is not reproducible; it does not say
the recommendation update is not either.

It matters in practice. Run without the vsanperf tree, the same command
writes 929 keys: `Recommendation-df-VMWARE-vSAN_Enable_Performance_Service`
(the retired pak's recommendation, on lab-b and lab-c) comes out as stock.
Its key has the `VMWARE` kind segment and the 80-character description cut
ends at "The VCF Content Fact", so neither the kind rule nor the name
marker catches it. Only the factory-key set from that one clone does. The
committed test rebuilds factory keys from the tree, which has no vsanperf,
so it would not notice this key arriving.

Fix: state the local-only status explicitly, record the vsanperf commit
(1c843a56) in the command section, and commit a small list of retired-pak
recommendation keys that the test asserts are absent from the section.

### W6. `qa-tester` still describes the old installer contract

`.claude/agents/qa-tester.md:51-57` (orchestrator-owned, not in the diff).

Step 3 says INCOMPLETE and STALLED are findings; there is now a PENDING
note that is not one. Step 6 says "check all content removed"; an
uninstall can now exit 3 with KEPT lines, and it will whenever any other
dashboard on the lab was imported in the last 30 minutes and has not
built. Unchanged, the agent will report a correct run as a failure or
reach for `--force`.

Fix: update the prompt in the orchestrator's half of the PR.

### W7. The shipped README overstates the stock-key protection

`src/vcfcf_packaging/templates/README_framework.md:310`.

"a recommendation under a key VCF Operations ships is left unless
`--force`" is true only for the 928 keys the builder's baseline knew at
build time. A key seen on one lab only (569 of them, including everything
that exists only in 8.18.7 or only in 9.0.2) is not marked, and a
third-party uninstall deletes it if no alert still uses it.
`stock_id_guard.md` says this plainly; the file an operator actually reads
does not. Nothing fails dangerously here: explicit ids are refused by the
builder, so a bundle key equals a stock key only by name coincidence, and
the delete is never forced.

Fix: say "a key the builder recognized as a VCF Operations stock key" and
add one sentence that the list is not complete.

## NIT

- **N1.** `install.py:677` and `Get-CustomGroupsWithPolicy` stop on `(page + 1) * pageSize >= total`. If a server ever returns fewer than 1000 rows per page, the list is partial and read as whole. Stop on rows collected against `totalCount`.
- **N2.** `knowledge/context/known_limitations.md` section 3 dropped "not measured on 9.1.1 or 9.1.2" from the `vcfcf_alerts sync` sentence. The wire doc still says the REST create and update were not re-measured on 9.1.1. Keep the caveat for the sync path.
- **N3.** `install.ps1:5746` builds the priority map in `[ordered]@{}`, which is case-insensitive; install.py's dict is not. Two keys differing only in case collapse in ps1. Use an ordinal-keyed ordered dictionary.
- **N4.** `assembly.py:268` calls `load_baseline()` bare. A baseline that does not load surfaces as a traceback, not a `BundleValidationError`.
- **N5.** `generate.py:196`: the first-tab split now applies to every type's inventory, not just recommendations. A whitespace-separated line with a tab inside the name would now split differently. Scope it to the tab-first case or note it.
- **N6.** README "Not covered" should add that another group is found only when its rule carries the exact name or id (a CONTAINS rule or a different case is not a hit; `install.py:5169`).

## Accepted as documented

- A view used only by a dashboard that never finished building is not detected; the run prints a NOTE and can exit 0. Stated in the README, the discovery doc and the code. The 30-minute window rests on measured behavior (`dashboard_import_two_phase_materialization.md`: import resets `lastUpdateTime`).
- Single-version recommendations are not stock; a third-party pak on two labs counts as stock. Both in `stock_id_guard.md` "Known holes".
- Not measured on 9.1.2 (in-use check) or through the installers on 8.18.7. Said in every doc that touches it.

## Outside the diff (follow-up issue, not this PR)

`install.py:4191` (`_uninstall_alerts`) deletes every listed alert by name
with no ownership check. The recommendation step leans on "the instance
refuses a recommendation an alert still uses", and that backstop is only as
good as the alert step before it.

## If shipped as-is

Single-bundle installs and uninstalls behave as claimed. An operator who
uninstalls several bundles at once, or a bundle with interdependent groups,
can still lose a view or group that surviving content uses, in the cases
W1, W2 and W4 describe.
