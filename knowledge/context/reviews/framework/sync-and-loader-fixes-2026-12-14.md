# Framework review: sync and loader fixes (#359, #361, #350, #347)

- **Branch:** `tooling/sync-and-loader-fixes`, diff `origin/main...HEAD` (base `a8a126d1`)
- **Commits:** `6220fee9` (#359), `2b4228e5` (#361), `d0732377` (#350), `7ba7d898` (#347)
- **Reviewer:** framework-reviewer (RULE-013 blanket gate), one round
- **Date:** 2026-12-14
- **Verdict:** CHANGES REQUESTED
- **Findings:** 1 BLOCKING / 2 WARNING / 3 NIT
- **Surfaces:** `vcfcf_common/dep_walker.py`, `vcfcf_core/dashboards/{loader,reverse}.py`,
  `vcfcf_core/extractor/{extractor,reverse_local}.py`, `vcfcf_core/importer/compare.py`,
  `vcfcf_core/packaging/loader.py`, `vcfcf_core/reports/loader.py`,
  `vcfcf_dashboards/cli.py`, `vcfcf_managementpacks/sdk_builder.py`,
  `vcfcf_reports/loader.py`, `vcfcf_supermetrics/cli.py`

## Checks re-run (independent)

- **Validate chain x7** (worktree, `PYTHONPATH=src`): supermetrics, dashboards,
  customgroups, symptoms, alerts, reports, managementpacks, all rc 0. Tree clean
  afterwards (no minted ids).
- **Full suite, branch:** 7 failed / 4969 passed / 15 skipped / 134 deselected.
  The 7: `test_dashboard_import_all_skipped::...recursionerror` (pre-existing),
  five in `test_release_naming_phase_v2_item1.py` and one in
  `test_validator_phase2.py`, all real-repo tests that need the gitignored
  `content/sdk-adapters/` clones (the release-manifest validate fails on
  `content/sdk-adapters/synology/adapter.yaml`).
- **Full suite, origin/main** (`git archive origin/main` into scratch, same
  interpreter): 7 failed / 4946 passed / 15 skipped / 134 deselected, the same 7 tests failing. Delta: +23 passes, the four new test files.
- **New tests:** the four new files, 23 passed.
- **Render regression:** `vcfcf_dashboards package` built with origin/main
  `src/` and with the branch `src/` over the same content: every zip member
  byte-identical (the only name difference is the time-derived `*L.v1`
  marker). Reports: `load_dir` + `render_report_xml` on both, same hash, view
  id resolved the same.
- **Bundles:** `vcfcf_packaging validate` output identical on base and
  branch (three content bundles OK; release manifests fail on the missing
  synology clone on both).
- **#350 against the real paks:** `_project_lib_sdk_problems` on all nine
  clones in the main checkout (read-only): none has a `lib/` jar, all clean.
- **pak-compare:** n/a (no pak build in this change).

## Protected files and staleness signals

No file on the CLAUDE.md "After tooling changes" list changed (templates,
`builder.py`, `discrete_builder.py`, `release_builder.py`,
`core/packaging/assembly.py`, `core/dashboards/render.py`,
`core/alerts/render.py`). No distribution rebuild and no
`CURRENT_TEMPLATE_VERSION` bump needed: confirmed from the diff stat and the
byte-identical package output above.

The **buildkit** is a different signal and is not clean: see W2.

## Findings

### B1 (BLOCKING): #361 reverse paths still drop `isProperty="true"`, so the issue's round-trip acceptance fails for real string columns

- **Where:** `src/vcfcf_core/extractor/extractor.py:531`,
  `src/vcfcf_core/extractor/reverse_local.py:389`,
  `src/vcfcf_core/dashboards/reverse.py:496` and `:578`; the test fixture
  `tests/test_reverse_string_attribute_bounds.py:31-38`.
- **Authority:** issue #361 acceptance ("a round trip of a synthetic string
  column with bounds `"0"`, `"1"` and `"none"` renders byte-identical");
  `view_fidelity_wire_format.md` §String-column bounds; reference ground
  truth; `importer/views.py:259-262` (the import-local path, which carries it).
- **What is wrong:** the reference corpus has 605 columns with
  `isStringAttribute="true"`; 582 of them also carry `isProperty="true"`, 23
  carry `isProperty="false"` (count over `reference/references/**/*.xml`).
  The branch's test uses `is_string_attribute: true` with no `is_property`,
  i.e. the 4% shape, so it round-trips. The dominant shape does not: all
  three reverse paths still drop `isProperty`, and the re-render says
  `isProperty="false"`. A property attribute read as a metric shows nothing,
  so the bound fix lands on a column that is empty after extraction.
- **Inside the diff?** Yes. The three functions the branch edits are the
  ones that build the column; `isProperty` is read from the same `props`
  dict a few lines from the added `isStringAttribute` code, and the wire doc
  hunk the branch writes names the loss. Per CLAUDE.md step 9 and
  `knowledge/lessons/deferred-nit-becomes-the-codex-finding.md`, fix it here.
- **Failing scenario (confirmed by running):** render a view with
  `attribute: summary|version`, `is_property: true`, `is_string_attribute: true`,
  bounds `"0"`, `"1"`, `"none"`; reverse through `/extract`
  (`_parse_view_def_element` + `_write_view_yaml`), `reverse_local` and
  `dashboards.reverse.parse_view_xml_element`; re-render. All three: not
  byte-identical; source `isProperty="true"`, re-render `isProperty="false"`.
- **Fix:** in each of the three column builders, carry
  `isProperty="true"` as the importer does: extractor and reverse_local
  `if props.get("isProperty") == "true": col["is_property"] = True`;
  `dashboards/reverse.py` pass `is_property=(props.get("isProperty") == "true")`
  to `ViewColumn`. Change the test fixture's string column to
  `is_property: true` (keep a second string column with `is_property` unset
  so the rare shape stays pinned), and drop the "still drop a column's
  `isProperty`" sentence from `view_fidelity_wire_format.md` §String-column
  bounds. The test module docstring's "renders byte-identical" claim is only true once the fixture carries `is_property: true`. Re-check the repo views still package byte-identical (they do not
  go through these paths, so they should).

### W1 (WARNING): #350 check misses SDK classes in a multi-release jar's versioned directory

- **Where:** `src/vcfcf_managementpacks/sdk_builder.py:1521`.
- **Authority:** issue #350 ("refuse any project `lib/` jar that contains
  `com/integrien/alive/common/adapter3/` classes").
- **What is wrong:** the match is `n.startswith(_SDK_CLASS_PREFIX)`. A jar
  with `Multi-Release: true` and the SDK classes only under
  `META-INF/versions/<N>/com/integrien/alive/common/adapter3/` passes the
  check, and javac `--release 11` compiles against it.
- **Failing scenario (confirmed by running):** built such a jar from a stub
  `com.integrien.alive.common.adapter3.AdapterBase` (javac 17,
  `--release 11`), put it in `proj/lib/mr.jar`: `_project_lib_sdk_problems`
  returns `[]`; `javac --release 11 -cp proj/lib/mr.jar` compiles a class
  that calls `AdapterBase.v()`. A release build would compile against and
  ship it.
- **Fix:** normalise the entry name before the test, e.g.
  `name = re.sub(r"^META-INF/versions/\d+/", "", n)` and match `name`; add a
  test with an MR-only stub entry.

### W2 (WARNING): kit behaviour changed after the published 1.0.29 with no `BUILDKIT_VERSION` bump or changelog row

- **Where:** `src/vcfcf_managementpacks/buildkit.py:104`
  (`BUILDKIT_VERSION = "1.0.29"`); `knowledge/context/tier2_architecture.md`
  §Changelog.
- **Authority:** `buildkit.py:100` ("bump when kit contents change in a
  meaningful way"); the changelog convention in `tier2_architecture.md`,
  where every kit-affecting row carries a **Versioning** and **Adapter
  adoption** note; dimension 9 (the signal about the artifact, PR #105).
- **What is wrong:** `sdk-buildkit-v1.0.29` was published 2026-11-16
  (`gh release list`); since then only text changes have touched kit
  sources. This branch is the first behaviour change: the kit ships
  `sdk_builder.py` (new release-build refusal, #350), `dashboard_loader.py`
  and `reports_loader.py` (#361, #359). The factory still stamps 1.0.29 on
  the framework jar's `Implementation-Version` (`_framework_version`), so a
  factory-mode build with the #350 refusal and the published kit without it
  report the same version. The new `tier2_architecture.md` paragraph
  documents the check but adds no changelog row, so a pak repo reading the
  changelog cannot tell which kit refuses a `lib/` SDK jar.
- **Fix:** bump `BUILDKIT_VERSION` to `1.0.30`; add a §Changelog row dated
  today: what #350 refuses and where (build-sdk, validate-sdk), **Versioning:**
  1.0.30, **Adapter adoption:** none (no registered pak has a `lib/` jar;
  checked against all nine clones). Mention the #359/#361 loader changes the
  kit picks up. If the owner prefers not to bump, the row must say "not
  bumped" explicitly, as earlier rows do.

### N1 (NIT): #347 exit code on a skip: keep it, but say so

- **Where:** `src/vcfcf_common/dep_walker.py:174` (`report_walk`).
- **Authority:** issue #347 Expected ("its exit status says whether anything
  the instance could have accepted was left undone").
- **Analysis (by reading every caller):** the only callers are
  `vcfcf_dashboards sync` (`cli.py:685`, combined as
  `dep_rc or mat_rc or short_rc`) and `vcfcf_supermetrics sync`
  (`cli.py:149`); both run the walker last, so nothing in either CLI now
  stops earlier or later. A SKIP only arises where `_fetch_describe` failed,
  which was rc 1 before the branch, and an installed kind or an unreadable
  `/api/adapterkinds` stays an ERROR, so the CLI rc is unchanged in every
  case. `vcfcf_packaging sync` (bundle sync) does not run the metric check
  (it imports only `check_sm_referents`), and the bundle installer template
  enables from the manifest through `enable_builtin_metrics_on_default_policy`,
  not this walker, so neither changes. What does change: enables for the
  other kinds now run in an rc-1 run, on the SKIP path and also on the
  installed-kind ERROR path (tested by
  `test_an_installed_kind_whose_describe_fails_is_still_an_error`). That is
  the issue's intent, and the enable is idempotent on re-run.
  The issue's wording reads as rc 0 when only uninstallable work was left;
  the branch returns 1, which matches the same CLI's
  `MATERIALIZATION STALLED` (rc 1 for an adapter kind the target lacks).
  Keeping 1 is the safer contract, but it departs from the issue's sentence
  without saying so.
- **Fix:** state the choice in the PR body ("#347: a skip keeps rc 1, same
  as before and as MATERIALIZATION STALLED; enables for every other kind now
  run"). Orchestrator side, not `tooling`: add one line to
  `.claude/agents/content-installer.md` §CLI commands saying an rc 1 whose
  stderr carries only `DEP-SKIP` lines means the content imported and every
  enable the instance could take ran.

### N2 (NIT): `_content_of` truncates a name containing `' `

- **Where:** `src/vcfcf_common/dep_walker.py:150`.
- **Scenario (confirmed by running):**
  `_content_of("view '[VCF CF] Hosts' Ready' column 'x'")` returns
  `view '[VCF CF] Hosts'`. No repo content has such a name; third-party
  content can.
- **Fix:** anchor on the suffixes the core builds (` column '`, ` widget '`,
  ` formula`, end of string) with a greedy group, or carry the owning object
  name on `MetricRef` instead of re-parsing the source string.

### N3 (NIT): #350 jar with a manifest `Class-Path` reaches an unchecked file

- **Where:** `src/vcfcf_managementpacks/sdk_builder.py:1517-1522`.
- **Scenario (confirmed by running):** `lib/cp.jar` with
  `Class-Path: ../../ext/notlib.zip`, where the zip holds the SDK classes:
  the check passes `cp.jar` (no SDK classes in it), and javac follows the
  manifest and compiles against the zip. Compile-time only (the zip is not
  bundled), and it needs deliberate construction.
- **Fix:** for each lib jar, read `META-INF/MANIFEST.MF` `Class-Path`;
  resolve each entry relative to the jar; any entry that exists and is not
  itself one of the checked `lib/*.jar` files gets the same SDK-class scan
  (or is reported as a problem). Missing entries can be ignored, as javac
  does.

## Answers to the brief's specific questions

- **#347 exit 1 on a skip:** see N1. No caller changes behaviour; rc is
  unchanged in every case; enables now continue past a failed kind.
- **#361 `isProperty`:** inside the code this branch touches; B1.
- **#359 callers still on the slow path:** the issue's named scope is
  covered (`load_dir`, so `vcfcf_reports validate` with no paths, and
  `load_bundle`, so `bundles/` manifests; both verified by the new tests and
  by identical render output). Remaining per-call scans, all in files the
  branch does not touch: `vcfcf_reports/cli.py:46` (`_collect` with
  explicit file paths), `vcfcf_reports/handler.py:48,61`
  (`ReportsHandler.validate`/`sync`; no live caller found: bundle sync uses
  `sync_loaded`, and nothing calls `handler.validate`),
  `vcfcf_extractor/importer.py:531` (import-local's factory-layout reload,
  `load_report` per report over full view/dashboard trees, the same
  R x (V+D) shape the issue measured), `importer.py:375` (stub index, cheap
  but now superseded by `ref_index`), and `sdk_builder.py:2540` (one call per
  bundled report). **Follow-up issue**, not a finding: CLAUDE.md step 9.
  Recommended content: pass one `build_ref_index` to each loop, and replace
  the stub-directory workaround at `importer.py:361-373`.
- **#350 odd jars:** no crash on any case tried. Directory named `*.jar`
  (javac does compile against it): reported "cannot be read", so a release
  refuses. Broken symlink, zero-byte, truncated: reported, refused in
  release. Nested jar (`BOOT-INF`-style): not reported, but javac does not
  read nested jars (confirmed), so not a vector. Multi-release: W1.
  Manifest `Class-Path`: N3. Exception coverage is `OSError` and
  `BadZipFile`; nothing tried raised anything else.
- **Protected files:** none changed; no distribution rebuild. The buildkit
  version is the signal that does need attention (W2).

## Dimension walk

1. **Global-default leak (`00d3382`):** clear. No renderer change; the
   package zip is byte-identical on the import path.
2. **Key collisions (`6c59f6b`):** clear. No key derivation touched.
3. **Wire conformance:** B1 (reverse paths emit `isProperty="false"` for a
   wire `isProperty="true"` string column).
4. **Loader/validator:** `RefIndex` gives the same `{name: id}` maps as the
   per-call scan; built after views/dashboards load in `load_bundle`, so
   minted ids are seen; reports never mint into those directories. Corpus
   validates unchanged.
5. **Render regression:** clean (dashboards package and reports).
6. **Builder/pak:** #350 only reads; no pak bytes change.
7. **Corpus regression:** validate chain rc 0; suite delta is +23 passes,
   same 7 failures as base.
8. **Silent downgrade:** none introduced; B1 is a pre-existing loss in
   touched code that the branch's claim covers up.
9. **Staleness signal:** templates clean; buildkit W2.
10. **Test coverage:** all four changes have tests; the #361 fixture is the
    gap (B1), the #350 tests lack the MR case (W1).

## Not checked

- Live behaviour of anything (no instance): `/api/adapterkinds` against a
  real target with an adapter missing, and whether
  `enable_builtin_metrics_on_default_policy` (used by the bundle installer
  template) fails a whole batch when one entry names an uninstalled adapter
  kind. That would be the bundle-installer half of #347 and is outside the
  diff (protected template).
- A real buildkit assembly (`assemble_buildkit`) from the branch; the
  vendored copies were checked only by reading the import rewrites.
- The seven failing tests on a tree with the sdk-adapter clones.
- Dashboard scoreboard `isStringMetric` bounds in `dashboards/reverse.py`
  `_to_bound`, also floated; not a view column and not in #361.
