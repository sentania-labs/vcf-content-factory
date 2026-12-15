# Framework review: bundle uninstall sharing guard and orphan recommendations

- Branch: `tooling/bundle-uninstall-guard-and-orphan-recommendations`, commit `5bd1965e` on `origin/main` (`fd78a863`)
- Area: `src/vcfcf_packaging/syncer.py`, `src/vcfcf_packaging/cli.py`, `src/vcfcf_alerts/{sync,handler,cli}.py`
- Reviewer: `framework-reviewer`, 2026-12-14, one round (CLAUDE.md delegation step 9)
- Verdict: **CHANGES REQUESTED** (2 BLOCKING, 8 WARNING, 3 NIT)

## Checks re-run

| Check | Result |
|---|---|
| Seven validators (`supermetrics dashboards customgroups symptoms alerts reports managementpacks`) | all exit 0 |
| `vcfcf_packaging validate` | exit 1, only `synology-diskstation-managementpack.yaml`: gitignored `content/sdk-adapters/synology` clone missing in the worktree (environment) |
| `pytest tests` (system python 3.14, `PYTHONPATH=src`) | 5140 passed, 15 skipped, 6 failed, 134 deselected. The six are `test_release_naming_phase_v2_item1.py` (5) and `test_validator_phase2.py` (1), all real-repo packaging validate tests that need the missing pak clones. Matches tooling's numbers. |
| Render regression / pak-compare | n/a: no renderer, builder or template touched |
| Reviewer probes (scratch tests run against the worktree, not committed) | 7 probes, results cited per finding below |

Zip staleness (dimension 9): no file in the CLAUDE.md "After tooling changes" list changed, `template_version.py` untouched, and the only kit-vendored module (`vcfcf_packaging/defects.py`, via `vcfcf_managementpacks/buildkit.py`) is untouched. No rebuild, no version bump needed. Confirmed from the diff stat.

## The two root-cause claims

Both confirmed. `other is bundle` against a separately loaded list made every file share with itself; the new test pins it through `load_all_bundles` as the CLI calls it. Symptoms were passed as YAML paths and looked up as names. The per-file guard, the recommendation keep-set threaded into the alerts handler, and the fail-closed sibling load all do what the brief says on the paths the tests cover.

## BLOCKING

### B1. Uninstall now deletes by display name with no ownership check

`src/vcfcf_packaging/syncer.py:582-596` (names only reach the handlers), `src/vcfcf_dashboards/handler.py:257-273` (views), `src/vcfcf_symptoms/handler.py:88-101`, `src/vcfcf_customgroups/handler.py:103-113`, `src/vcfcf_alerts/handler.py:164-174`.

Authority: `knowledge/lessons/pak-content-must-not-reuse-stock-ids.md` ("check bundled ids against the target before install and uninstall"); `knowledge/lessons/pak-install-success-says-nothing-about-content.md` (a deleted symptom id can never be created again on that instance); `knowledge/context/stock_id_guard.md` (symptoms and alerts match by name; a stock name is only a sync warning); RULE-009.

Before this change, default uninstall deleted nothing, and only `--force` reached these handlers. Now every default uninstall does, and every handler matches on name alone:

- **Views** (`by_name = {name: id}`): duplicate names collapse to the last one listed, which is then deleted and reported `ok`. **Confirmed by running**: a fake UI listing `factory-view-uuid` and `upstream-author-uuid` under one name. The handler deleted `upstream-author-uuid`. A realistic way to get there: `third_party/idps-planner` is `factory_native: false` with unprefixed view names ("IDPS Planner Host Metrics"). A port mints new ids, so a user who also runs upstream IDPS Planner has two same-named views, and uninstalling the factory copy deletes either of them.
- **Super metrics, views, dashboards** carry factory UUIDs in YAML (RULE-007), but the id is never compared. If the bundle's copy is not on the instance and one same-named object with a different id is, that object is deleted. The SM handler is saved only by a 409 and the dashboard handler only by its duplicate-name refusal. Inferred from the code.
- **Symptoms and alerts** (server-assigned ids, name is the only key): a `factory_native: false` bundle whose symptom or alert has a stock name (sync only warns, `warn_bundle_stock_names`) now deletes VMware's stock definition. For a symptom that is permanent on the instance (tombstoned id). The current corpus has no hit: I checked idps-planner against the baseline, and no third-party project has symptoms or alerts. So this is latent, not live. Inferred from the code.
- **Custom groups**: first `Container` group with the name. The same exposure exists for unprefixed third-party groups. Inferred.

Fix:
1. For id-bearing types, `uninstall_bundle` passes `{name: yaml id}`, and the SM, view and dashboard handlers delete only the instance object whose id equals the YAML id. A same-named object with another id is reported `kept: not this bundle's copy (id …)` and counted as not removed. Also make the views handler refuse duplicate names the way the dashboards handler does.
2. For name-only types (symptoms, alerts, custom groups): in a `factory_native` bundle, require `is_factory_name(name)`. In a `factory_native: false` bundle, keep any symptom or alert whose name is in the stock baseline (reuse the lookup in `report_stock_name_collisions`) unless `--force`, and say why.
3. Tests: duplicate-name view, id-mismatch SM, stock-named third-party symptom.

### B2. The sharing guard is skipped silently when `bundles/` is not under the working directory

`src/vcfcf_packaging/cli.py:783`, `src/vcfcf_packaging/syncer.py:569`, `src/vcfcf_packaging/loader.py:111-113`.

`load_all_bundles("bundles")` returns `[]` when `./bundles` does not exist, and `if not force and all_bundles:` treats `[]` as "no check". No message is printed. This is the silent-skip class the change set out to close: it made a load failure fatal and left the empty scan open. **Confirmed by running**: from a different working directory, with a twin bundle listing every file, `sync --uninstall /abs/path/bundles/spm.yaml` received `all_bundles == []`, deleted all 5 items, and exited 0.

Fix: resolve the bundles directory from the manifest's repo root (`_find_repo_root(Path(manifest).parent) / "bundles"`), not from the working directory. In `uninstall_bundle` with `force=False`, refuse with exit 1 when `all_bundles is None`, and when the manifest sits under that bundles directory but its own resolved path is not in `all_bundles` (proof the scan read the wrong tree). Add a test that changes directory away from the repo.

## WARNING

### W1. Third-party projects are never counted as sharers

`src/vcfcf_packaging/syncer.py:171-186`; the CLI only scans `bundles/`. `vcfcf_extractor` writes `third_party/<slug>/PROJECT.yaml` by default (`src/vcfcf_extractor/cli.py:293`), `load_bundle` syncs one, and the core loader documents third-party bundles that carry a factory dashboard. Scenario: a factory dashboard listed by both a bundle and a project is deleted when the bundle is uninstalled, while the project still lists it. Inferred. Fix: load `third_party/*/PROJECT.yaml` into the sharer set with the same fail-closed rule.

### W2. Defect 2 is still open for alerts refused in `_plan` (bundle sync)

`src/vcfcf_alerts/sync.py:98-118`. `_drop_refused_only` only sees alerts in `maps`. An alert refused in `_plan` is not in `maps`, so a recommendation only it uses is still imported under `install_all`, and it is still orphaned. Examples of such a refusal: a recommendation missing from the manifest, or legacy inline recommendations. **Confirmed by running**: an alert referencing R2 (in the manifest) and a recommendation not in the manifest was refused, and R2 was imported. Fix: build `refused_users` from the plan-refused alerts too, resolving each `a.recommendations` reference through `rec_by_name` (the ones that resolve), and add that test.

### W3. The fatal sibling-load message does not always name the bad file

`src/vcfcf_packaging/cli.py:783-789`. For a YAML parse error the text is `in "<unicode string>", line 2` with no path. **Confirmed by running**: `bundles/zz-broken.yaml` was not named. Fix: load per file in the CLI, or in `load_all_bundles`, and prefix the error with the manifest path. Assert the filename in `test_cli_refuses_when_other_bundles_cannot_be_read`.

### W4. Exit 0 is documented as "everything removed or already absent". It is not.

`src/vcfcf_packaging/syncer.py:20-26, 512-515, 626-651`, help text at `cli.py:1728`, and the wire note. An SM the server refuses with 409 (in use), every report (no delete API), a recommendation kept as referenced, and "not found" all exit 0. **Confirmed by running**: two SMs answering 409 gave rc 0, both left, "not removed for another reason 2". Fix: state the contract truthfully everywhere: 0 = nothing failed and nothing kept as shared, and items left for other reasons are counted in the summary line. Or move those to exit 3 and document that. Pick one and pin it with a test.

### W5. The release-manifest filter is a second recognizer, and it is dead code

`src/vcfcf_packaging/syncer.py:158-168` against `src/vcfcf_packaging/cli.py:95` (a path-based recognizer with the same name):

- All 14 manifests in `bundles/releases/` load as `sync_enabled` bundles with zero content (confirmed by running), so they could never protect a file.
- `test_release_manifest_of_another_item_does_not_protect` passes with `_is_release_manifest` patched to always return False (confirmed by running), so it pins the loader, not the filter.
- An ordinary bundle with an `artifacts:` key loses protection: a sharing bundle with `artifacts: []` let the shared SM be deleted, rc 0 (confirmed by running).

Fix: drop the filter, or use one path-based recognizer (`bundles/releases/`) shared with `cli.py`. Rewrite the test to pin whichever rule is kept.

### W6. The release decision is defensible, but it is invisible to the user

Q2. Scenario: the vks-core-consumption-dashboard release zip was installed with `install.py`, and the vks bundle was synced. Both deliver the same dashboard id and name. Uninstalling the bundle removes the dashboard, then the view, then the 8 SMs: the 409 stops applying once the view is gone, because the order is dashboards, views, SMs. The release install is removed entirely and nothing mentions it. Not protecting is right: the guard cannot know a zip was installed, and protecting would make that bundle impossible to uninstall without `--force`. But today the only explanation is in the wire note and a test docstring. Fix: during uninstall, print a NOTE naming each release manifest whose `artifacts[].source` is this bundle's manifest or one of its files ("also shipped by release X; if you installed that zip, it is removed too"), and add one sentence to the `--uninstall` help.

### W7. Content used outside any bundle: views and custom groups have no in-use protection

Views have no server-side refusal. `knowledge/context/investigations/2026-11-16-builtin-view-restore-sources.md` and the vCommunity stock-view incident show that deleting a view leaves dependent dashboards with "The view does not exist". Scenario: a user's own dashboard uses a view from the bundle; uninstall deletes the view, the dashboard breaks, exit 0. Custom groups: same, inferred. Fix: at minimum, say it in the `--uninstall` help and the wire note. The code fix: before the views delete, list the instance dashboards (the dashboards handler already fetches the list) and keep a view referenced by a dashboard not deleted in this run, reported as `kept: used by dashboard <name>`.

### W8. The agent that runs this CLI is not told about it

Q5. No agent prompt, slash command, skill, CI workflow or script reads `vcfcf_packaging sync --uninstall`'s exit code. Verified by grep: the only caller is the new test. So nothing misfires on exit 3 today. But `.claude/agents/content-installer.md:52-79`, the agent that runs sync and delete, lists neither `vcfcf_packaging sync [--uninstall]` nor `vcfcf_alerts delete`. Fix (orchestrator-owned, `.claude/`): add both, with the meaning of 0/2/3/1, and say that 3 is an intentional partial result whose `kept` lines go in the report, not a failure.

## NIT

- **N1.** `src/vcfcf_alerts/cli.py:300-311`: `delete <name>` for an alert not on the instance now exits 0 (it was "not found", exit 1) whenever its YAML names a recommendation, even when every key is already absent and nothing happened. Fix: when every key comes back `absent`, print `not found: <name> (its recommendations are already absent)` and return 1. Note the changed meaning in the wire note.
- **N2.** `src/vcfcf_packaging/syncer.py:530-536`: the up-front list under "Uninstalling bundle" includes items that will be kept as shared, which reads as "will be removed". Fix: print it after the sharing check, or label the shared ones.
- **N3.** `src/vcfcf_packaging/syncer.py:451-490` (Q8, confirmed by running): `sync --all` syncs all 14 release manifests as empty bundles. Each prints `WARN manifest 'artifacts': unknown manifest key ... NOT installed` and a "need attention" trailer, then exits 0. This change neither helps nor hurts. Fix: skip release manifests in `sync_all_bundles` with the single recognizer from W5.

## Answers to the brief's questions

1. **What uninstall can now delete, and what stops it.**
   - Super metrics: deleted by name. Another bundle: per-file guard. Used by a user's view: server 409, kept, exit 0. Name collision: refused only on an exact-name duplicate, otherwise deleted (B1).
   - Views: deleted by name. Another bundle: guard. Used by a user's dashboard: nothing stops it (W7). Duplicate name: arbitrary pick (B1, confirmed).
   - Dashboards: deleted by name with a verified delete. Duplicate name: refused (failed). A non-owner copy: reported failed.
   - Custom groups: deleted by name, no in-use check.
   - Symptoms: deleted by name. Used by a user's alert: server behaviour not verified (no live instance). Stock name: deleted (B1).
   - Alerts: deleted by name. Stock name: deleted (B1).
   - Recommendations: unforced. A referenced one is kept (info), and only factory keys are touched.
   - Reports: never deleted (skipped).
2. **The release decision**: correct in substance, but it is enforced by the loader, not by the filter (W5), and it is not shown to the user (W6).
3. **Release recognition**: by an `artifacts:` key in the raw YAML. A bundle with that key loses protection (confirmed). The reverse cannot lose anything, because a release never contributes content (W5).
4. **Load failure**: every exception from `load_all_bundles` is fatal now, but a YAML parse error does not name the file (W3), and the empty-scan path skips silently (B2). `all_bundles=None` with `force=False` also skips. The only caller is the CLI.
5. **Exit 3**: no consumer misfires. content-installer should be told (W8).
6. **Defect 2**: I found no ordering in which an alert passes the plan, its recommendation import fails, and the alert is PUT anyway. `not_installed` covers a whole-import failure, per-key read-back misses and foreign-attachment refusals, and the `blocked` check runs before the PUT. The reverse case also holds: a recommendation is dropped only when no sendable alert uses it, so an unrelated refusal cannot block another alert. Gap: alerts refused in `_plan` (W2).
7. **`vcfcf_alerts delete` for an absent alert**: it touches only factory keys from that alert's YAML, unforced. A server "is referenced by" is classified `kept` (info, rc 0), covered by `test_delete_orphan_kept_when_another_alert_uses_it`. A typo with no YAML is still "not found", exit 1. A stale YAML can at worst remove a factory recommendation a bundle installed with no alert attached. The message is clear, but the exit-code change is not documented (N1).
8. **`sync --all`**: yes, confirmed. Unchanged by this branch (N3).
9. **Kit-vendored or zip-staling files**: none changed.

## Not checked

- Live behaviour of `DELETE /api/symptomdefinitions/{id}` and custom-group delete when in use (no instance).
- Whether `deleteView` refuses a view used by a dashboard on 8.18.7, 9.0.2 or 9.1.1. W7 relies on the documented investigations, not on a fresh run.
- The six failing real-repo packaging tests, beyond confirming that they fail on the missing gitignored pak clones.
