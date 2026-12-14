# Framework review: alerts sync installs and attaches recommendations (#346)

- Branch `tooling/alerts-sync-recommendations`, commit `3f62bdc7` (on `0019b48e`), reviewed as `git diff origin/main...3f62bdc7`.
- Reviewer: `framework-reviewer`, 2026-12-14. Pre-PR, one round.
- Verdict: **CHANGES REQUESTED**. 1 BLOCKING, 4 WARNING, 2 NIT, and 2 follow-up issues for code this branch does not touch.

## What I re-ran

| Check | Result |
|---|---|
| Validation chain (7 packages, `PYTHONPATH=src`, system python3 3.14) | all exit 0 |
| Full suite | 4970 passed, 7 failed, 15 skipped, the same as tooling reported. Six failures are the real-repo release/packaging validate tests, which fail on `content/sdk-adapters/*/adapter.yaml` (gitignored clones, checked on one). The seventh is the Python 3.14 recursion test, which I did not chase. |
| Sync planner (`_plan`, no instance) over `content/alerts` + `content/recommendations` | 8 of 9 alerts plan. `vm_cpu_usage_alert.yaml` is refused (4 inline recommendations), as tooling said. |
| Same, over the 4 SDK-adapter alert dirs in the main checkout (prefix not enforced) | all plan, no refusals, no bare keys |
| Same, over the 3 bundles (`install_all`) | storage-path-monitoring: 1 alert, 1 recommendation, plans clean. The other two have no alerts. |
| Factory recommendation keys (27, factory + SDK) against the stock keys found in `reference/` (106) | no collision |
| Probe tests (scratch, with the branch's `FakeOps`): re-import that answers `skipped`; delete where GET-missing answers 500; failed import while the alert already has the key attached | results in B1, W1 and Q3 below |
| Zip-staling files | none touched (see Q8) |

No live instance. I did not run render-regression or pak-compare: no renderer or builder changed.

## Findings

### B1. A re-sync that the server reports as `skipped` fails every alert with recommendations

`src/vcfcf_core/alerts/recommendation_import.py:136` (`imported != total`) and `src/vcfcf_alerts/sync.py:108-112`.

**Authority:** `recommendation_sync_wire_format.md` §3 records the counters for a *first* import only (`imported 2 … total 2`). For re-import it records only that the text updated in place, with no counters, and its own "Implemented" section says the unchanged-text case was never measured. Lessons `unknown-widget-type-aborts-pak-dashboard-import.md` and `wire_formats.md` §imported=0/skipped>0 show that `skipped` is a real reply from this importer.

**What is wrong:** any summary where `imported != total` returns before the per-key GET runs and marks every key `not_installed`. Each alert that references a recommendation is then refused with "did not install".

**Failing scenario (I ran this):** the second `vcfcf_alerts sync` of unchanged content, with the server answering `FINISHED imported=0 skipped=1 total=1`. The key is on the instance and already attached. Result: exit 1, no GET, no PUT, and stderr reads `not synced: recommendation(s) Recommendation-df-VMWARE-Probe_Rec_One did not install`, which is false.

**Why this blocks:** before this change, an alert with recommendations could still be re-synced (thresholds, symptoms). If the server says `skipped`, it can never be updated again, and the only evidence is an analogy.

**Evidence either way:** none for recommendations. The closest is `investigations/2026-11-11-owner-mapping-dashboard-skip-reproduction.md`: the same view re-imported 8 times with `force=true` reported `imported 1` every time. That leans toward `imported`, but it is a different content type.

**Fix (safe whichever way the server answers):**
- Keep the checks that catch the measured failure: top-level `FINISHED`, every RECOMMENDATION_DEFINITIONS summary `FINISHED`, and `failed == 0`.
- Replace `imported == total == sent` with `imported + skipped == total == sent`. Keep `imported + skipped + failed < total` as a failure, per the lesson.
- When `skipped > 0`, emit a `warn` event ("N skipped by the importer: present, but the text may not have updated"), not `failed`, and go on to the per-key GET.
- Make the per-key read-back the authority for presence: it decides `not_installed`, not the counters.
- Add a test for the `skipped` case.
- Better still, measure one unchanged re-import on devel before merge and record its counters in the note.

### W1. `GET /api/recommendations/{key}` is unmeasured, and a non-404 "missing" fails a delete that worked

`src/vcfcf_alerts/client.py:141-150`, `src/vcfcf_alerts/sync.py:116, 238`.

**Authority:** the note records `GET /api/recommendations` (the list, §3, line 165) and never the by-key GET, in either its 200 or its missing case. `reference/docs/operations-api*.json` documents only `200` for `GET /api/recommendations/{id}`. Compare `/api/alertdefinitions/{id}`, which documents `404`. The note also records that the same family answers a PUT of an unknown id with `500 Internal Server error, cause unknown`.

**Failing scenario (I ran this):** `vcfcf_alerts delete` where the post-delete GET answers 500 for the missing key. The alert and the recommendation are both deleted, yet the command exits 1 with `read recommendation … failed (500)`.

In sync, a non-404 error on a present key fails closed: the alert is not PUT. That is safe but noisy.

**Fix:** verify presence and absence with the measured list endpoint, filtered by id (spec: `GET /api/recommendations?id=…`, repeatable). Present means the key is in `recommendations[]`. Keep the by-key GET out of the decision, or use it only as a fallback. Add a fake that answers 500 for a missing key. Record the by-key GET's answers in the note the next time an instance is up.

### W2. `validate` says nothing about four things sync now refuses

`src/vcfcf_alerts/cli.py:70-101` (`cmd_validate`).

**Authority:** RULE-005 (validate before install) and the factory's TOOLSET GAP convention against silent downgrades.

Sync now refuses, per alert:
- inline `{description:}` recommendations;
- priorities that do not start at 1 or have a gap;
- a reference to a non-factory (built-in) recommendation name;
- a bare explicit `id:`, for the whole run.

`validate` passes all four silently. `vm_cpu_usage_alert.yaml` validates OK today and only fails at sync. The inline text is dropped on every install path, the XML one included, so validate should have said so already.

**Fix:** in `cmd_validate`, call `d.recommendation_priority_map(rec_map)` for each alert, and `content_import_key_problem` for each repo recommendation. Print each problem as `WARN: sync will refuse: …`. Make it INVALID once the planned content commit has migrated `vm_cpu_usage_alert.yaml`, if the owner agrees, because the pak path tolerates some of these. Add a test.

### W3. "The stock-id guard runs" is true, but it checks nothing for recommendations, and sync now overwrites by key with `force=true`

`src/vcfcf_alerts/client.py:175` (docstring) and `recommendation_sync_wire_format.md:268`.

**Authority:** `stock_ids_baseline.json` `counts.recommendation.total = 0`, and the tier2 changelog for 1.0.29 says recommendations are "scanned but not checked".

**What I ran:** I built an import zip with key `Recommendation-df-VMWARE-StockLookingKey`. `refuse_stock_ids_in_zip` returned `[]`.

Stock keys of the same shape exist, for example `Recommendation-df-VMWARE-AddHosts` and `…-AddCPUToHost` in `reference/`. The factory derives keys as `Recommendation-df-<kind>-<slug of the name without its prefix>`, so a recommendation named `[VCF CF] AddHosts` would rewrite the stock recommendation's text on sync. An `id:` carried over by the offline importer would do the same. No current key collides (27 checked against the 106 found in `reference/`). This is new exposure on the sync path; the pak path already had it.

**Fix in this PR:**
- Correct both claims: the guard runs, but its baseline holds no recommendation ids.
- Add a pre-import check in `sync_alerts`, using one `list_alerts()` pass. If a key to be installed is already attached to an alert whose name is not factory-prefixed, refuse it ("in use by <alert>; importing would rewrite it").

Follow-up issue: add recommendation ids to the stock baseline. The guard and baseline are not touched by this branch.

### W4. Bundle uninstall now leaves recommendations behind, and still never deletes alerts

`src/vcfcf_alerts/handler.py:101-133` (`AlertsHandler.delete`) and `src/vcfcf_packaging/syncer.py:510-517`.

The alert half is **confirmed pre-existing**. `_get_names_for_type` returns `[]` for alerts, so the syncer passes YAML paths as names, and `find_by_name(path)` finds nothing. Every alert reports `skipped: not found on instance`. That code is unchanged on this branch.

What is new: bundle sync now installs the manifest's recommendations, and nothing on the uninstall side removes them. `handler.py` is touched by this branch, so per delegation step 9 fix it here rather than in a follow-up.

**Fix:** in `AlertsHandler.delete`, resolve a name that is a YAML path with `load_file(p).name`. Delete through `delete_alert_and_recommendations(client, ad, owned)`, where `owned` is the bundle's recommendation ids. Pass them through the same `recommendations=` extra the sync path uses, or load them from `content/recommendations`. Add a test.

### N1. In bundle mode, a missing reference is reported as "not in recommendations/"

`src/vcfcf_core/alerts/loader.py:437`.

In bundle sync, `rec_by_name` holds only the manifest's recommendations. An alert whose recommendation exists in `content/recommendations/` but is not listed in the manifest is refused with "which is not in recommendations/", which is false. (No current bundle hits this.)

**Fix:** let `sync_alerts`/`_plan` take a `source` label ("the bundle manifest's recommendations" or "recommendations/") for the message.

### N2. Two behaviours are untested

- A failed import while the alert already has that key attached must not PUT and must leave the attachment. This holds: my probe passes.
- The `skipped` re-import (B1) and the non-404 GET (W1).

**Fix:** add the attachment case to `tests/test_alerts_sync_recommendations.py`. The other two land with B1 and W1.

## Follow-up issues (code this branch does not touch)

1. **The distribution installer.** `templates/install.py` (`_alert_to_wire`) and `install.ps1` never install recommendations, and their alert PUT sends no map, so a bundle install strips any attachment (wire note §2 and its last line). No open issue tracks this; `gh issue list --search recommendation` shows only #346. It needs a templates change, a `CURRENT_TEMPLATE_VERSION` bump and a full rebuild when it is done.
2. **Recommendation ids in the stock-id baseline** (W3).

## The orchestrator's questions

1. **Re-sync idempotence.** The note has no evidence for recommendations. Re-import is recorded only as "updated in place", with no counters. The nearest analogue (views, `force=true`, 8 runs) reported `imported`. The check hard-fails; it does not degrade. Confirmed by running it: exit 1, no GET, no PUT. The safe formulation is in B1.
2. **The 404 assumption.** Not recorded, and the by-key GET is not recorded at all, neither 200 nor missing. In sync, a 500 or 400 raises, the key is marked missing and the alert is not PUT: fail-closed. In delete, the recommendation is deleted but the command reports FAILED and exits 1 (ran it). Fix in W1.
3. **Detach.**
   - Reported: in the CLI as a `detached <key> from <alert>` line on stdout with exit 0; in bundle sync as a WARN item counted in the trailer. That is clear enough given the owner decision.
   - Nothing the YAML declares gets detached. A failed import blocks every alert that references an uninstalled key, before any PUT (confirmed: no PUT, attachment unchanged). Alerts refused in `_plan` are never PUT. The read-back requires exactly the map that was sent.
   - Only alerts with no recommendations in their YAML are PUT without a map. That is the intended "YAML owns it" behaviour.
   - A crash mid-loop (a `requests` exception, pre-existing pattern) leaves the alerts not yet reached untouched.
4. **`to_wire` callers.**
   - Repo-wide `git grep` at `3f62bdc7`: the only production caller is `vcfcf_alerts/sync.py:168`, which passes the map.
   - Test callers `test_fidelity_review_fixes.py:502` and `test_report_alert_fidelity.py:208-209` use alerts without recommendations, and they pass. `test_alerts_sync_recommendations.py:384` asserts the raise.
   - The extractor, the importer and `vcfcf_packaging` do not call `AlertDef.to_wire`. `install.py` has its own `_alert_to_wire`, unchanged.
   - The kit: `alerts_loader.py`'s imports are unchanged (`content_ids`, `naming`, both already in the kit), and nothing in the kit calls `to_wire`. `recommendation_import.py` is not needed in the kit, and the kit's pak behaviour is unchanged (load_file only gains a counter).
   - Kit version: no bump is needed from this branch. After #386 lands (1.0.30 unreleased, plus its new `test_buildkit_version_changelog.py`), this branch rides 1.0.30 as a behaviour-neutral kit-file change. If it adds a tier2 changelog row at all, the row must not name a Buildkit version above `BUILDKIT_VERSION`, or that test fails.
5. **Inline recommendations.** `validate` says nothing. It should (W2).
6. **Bundle sync and uninstall.**
   - Installing every manifest recommendation is right: the manifest is the declaration, and the pak and zip paths ship them all.
   - A bundle with recommendations and no alerts still WARNs "NOT installed": loud, acceptable.
   - Uninstall deletes neither the alerts (pre-existing, confirmed) nor now the recommendations (W4).
7. **Stock keys.** Yes, a key that collides with a stock recommendation gets through: the guard's baseline has no recommendation ids (W3). A bare key cannot get through. It is refused before anything is sent: whole run in `_plan`, and again in `import_recommendations`; there is a test for it.
8. **Zip-staling files.** None. The diff does not touch `templates/`, `builder.py`, `discrete_builder.py`, `release_builder.py`, `assembly.py`, `dashboards/render.py` or `alerts/render.py`. `recommendation_import.py` only calls `render_alert_content_xml`. No rebuild and no `CURRENT_TEMPLATE_VERSION` bump.

## What I did not check

- Anything live. That includes the B1 counters, the by-key GET, and 9.1.1 behaviour, which the note itself only infers.
- The planner over the SDK-adapter alerts in their own repos with their own recommendation dirs. I ran it from the main checkout's clones only.
- `discover_marker_filename` / `get_current_user` behaviour. These are existing dashboards helpers, and the tests stub them.
- PR #386's content beyond its file list and its new version test.
