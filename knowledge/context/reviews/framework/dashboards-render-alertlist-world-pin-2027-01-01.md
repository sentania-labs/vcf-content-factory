# Framework review: world-pinned AlertList resource shape, render guard, `sync --verify-export`

- Date: 2027-01-01
- Branch: `tooling/alertlist-resource-shape`, uncommitted working tree against `origin/main` (24357e31)
- Scope: `git diff origin/main -- src tests` plus untracked `tests/test_dashboard_alertlist_world_pin.py` and `tests/test_dashboard_export_verify.py`
- Area: `src/vcfcf_core/dashboards/` (render, loader, reverse, materialization), `src/vcfcf_core/extractor/`, `src/vcfcf_core/importer/`, `src/vcfcf_dashboards/` (cli, client, handler)
- Verdict: **CHANGES REQUESTED** (1 BLOCKING, 6 WARNING, 4 NIT)

The render fix itself is correct and matches the product's own editor output.
The blocker is the staleness stamp, not the code.

## Checks re-run

| Check | Result |
|---|---|
| Test suite (`pytest tests -n auto --dist=loadgroup`, fresh venv from `requirements*.txt`) | 5473 passed, 67 skipped, 0 failed |
| Seven-package validate chain | all seven rc 0 |
| Render regression, base vs tree | 140 renders (77 dashboards: `content/`, compliance, vcommunity-java, idps-planner, `tests/fixtures`; each alone, each pak dir again with `owning_adapter_kind`, each group as one bundle). 132 byte-identical. The 8 that differ are the 4 dashboards with a `pin_to_world` AlertList and the bundles holding them |
| pak-compare | n/a (no builder change) |

What differs in those 8, in full: on the pinned AlertList,
`config.resource[0]` `{resourceId, resourceName}` to `{name, id}`,
`selfProvider` false to true, `mode` "all" to "resource"; and
`entries.resource` gains the vSphere World row where no other widget had
registered it (the fixture). Nothing else moved, on the standalone path or
the pak path. Unpinned AlertLists are byte-identical.

Rendered pinned config against the editor-saved config in
`ui-truth/step4.zz.json`: `resource`, `selfProvider`, `mode` and the
element's key order are the same.

## Claims verified

- **Slots.** Probed on the tree: AlertList alone gets slot 0 and its own
  `entries.resource` row; beside a resource-mode Scoreboard bundle (License
  Usage, NSX World, Automation World at 0 to 2) it gets slot 3 in either
  dashboard order; listed before a View pinned to ComplianceWorld and a View
  pinned to HostSystem (redirected to the World) it shares the World's slot 1
  and ComplianceWorld keeps 0. No other widget's slot moves (second-pass
  registration). On `origin/main` the License bundle case pinned the
  AlertList to License Usage; that latent defect is fixed.
- **Guard.** `widget_resource_shape_problems` over 262 dashboards in
  `reference/references`, `reference/docs` and `tests/fixtures`: 0 problems.
  The shape tally there agrees with the rule (arrays `{id, name}`, objects
  `{resourceId, resourceName}` with optional `id`, one TopologyGraph with
  `resourceName` only). It fires on the real defect shape (covered by
  `test_render_fails_loudly_on_a_mixed_form`).
- **Round trip.** The editor-saved dashboard converts to `pin_to_world: true`
  through both `parse_dashboard_json` and `import-local`; a non-World or
  half-matching pin is warned (extract) or stopped (import-local), never
  mapped to the pin.
- **Core API.** Against `origin/main` the three modules the migrator imports
  change only by one added function
  (`dashboards_by_owner_from_export_zip`); `dashboards_from_export_zip`
  keeps its signature, order and skips. Other signature changes are
  keyword-with-default additions. Note, not from this diff: the underscore
  readers `_dashboards_from_export_zip` etc. that `core-v0.1.0` carried were
  already removed on main (#165).
- **Edited tests.** The four edits are signature-only (mocks accept the new
  keyword); no assertion was removed. See W6 for what they no longer pin.

## Findings

### BLOCKING

**B1. `CURRENT_TEMPLATE_VERSION` not bumped for a dashboard wire-format change.**
`src/vcfcf_core/packaging/template_version.py:132` (still `2026-12-14-3`).
Authority: that file's own bump list ("render.py (dashboard or view wire
format changes)", precedent `2026-08-29-1`), CLAUDE.md "After tooling
changes", review dimension 9 (PR #105 provenance). `render.py` changes what
a `pin_to_world` AlertList emits. Any bundle built before this change that
carries one holds the export-breaking shape and `check-staleness` will keep
calling it current, so nobody is told to rebuild. No manifest under
`bundles/` references such a dashboard today, but `pin_to_world` has been
loadable on main, so other clones can have built one. Fix: bump to
`2027-01-01-1` with a history line, and flag the `content-packager` rebuild
of every manifest. If W1 is fixed in the templates, the same bump covers it.

### WARNING

**W1. `install.py` / `install.ps1` still make the false statement this change removes from `sync`.**
`src/vcfcf_packaging/templates/install.py:2948-2954`, docstring at 2911.
Authority: investigation 2027-01-01 sections 5 and 9;
`dashboard_import_two_phase_materialization.md` (which admits it: "still
print the old sentence in both cases"). On an instance whose owner export is
broken, a distributed bundle's installer reports every dashboard as "was in
the import but is not on the instance afterwards". The template has no
owner-empty branch and no export verification, and its docstring "Same
sentences as ...describe_status" is no longer true. Documented, so a
WARNING, not a silent downgrade. Fix: port the owner-empty branch (the
template's export reader has to keep the owner key) to both templates, extend
`tests/test_install_materialization.py` parity, bump the template version
(B1). The bundle-sync handler also has no `--verify-export` equivalent; say
so or add it.

**W2. The pin overrides authored `mode` and `self_provider` with no warning.**
`src/vcfcf_core/dashboards/loader.py:5140`, `render.py:2360-2367`.
Authority: review dimension 8; CLAUDE.md "never silently downgrade". Probed:
`pin_to_world: true` with `self_provider: false`, `mode: all` loads,
validates and renders `selfProvider: true`, `mode: "resource"` with zero
warnings. `compliance-overview.yaml` authors exactly `mode: all` beside the
pin. A `pin:` block on the same widget (that file pins HostSystem; a probe
pinned NSX-T World) is also ignored without a word. Fix: loader warning when
`pin_to_world` is set and `mode` is authored other than "resource",
`self_provider` is authored false, or a `pin:` block is present.

**W3. Default `depth` with `pin_to_world` now renders a near-empty list, silently.**
`loader.py:5140` (depth defaults to 1). Authority: investigation 7b (depth
1 returned 1 alert group against 25 at depth 5 and 32 unscoped);
`view_dashboard_design_guide.md` ("Always author `depth`"). Until this
change the pin did not scope anything, so a pinned list with no `depth`
showed every alert on the instance; it now shows the World's direct children
only. The docs say so; nothing at load time does. Fix: loader warning when
`pin_to_world` is set and `depth` is not authored.

**W4. `EXPORT VERIFY FAILED` at the first read blames this sync on no evidence, and does not wait.**
`src/vcfcf_dashboards/client.py:1149`, `materialization.py:366`. Authority:
investigation section 4 (the export works until a dashboard is built, so an
export already broken at the first read was not broken by dashboards this
run just imported). The message says "The dashboards of this sync are the
first suspects". The case that matters is the repair: re-syncing a fixed
dashboard over its installed broken version. Whether the owner export
recovers at import or only at the rebuild is not measured (section 9 covers
delete only). If it is the rebuild, the repair sync fails at once and tells
the operator the fix did not work. Fix: when the owner entry is missing and
was never seen, keep polling to the timeout and report then; at minimum word
it as "already broken before this sync's dashboards were built".

**W5. `--verify-export-timeout` is not a wall-clock bound.**
`client.py:1135-1157`. `elapsed` counts only the sleeps. Each read is a full
export with its own two 180 s deadlines, and the default allows 25 reads, so
the worst case is hours, not 720 s; the `after N s` in the WAIT and verdict
lines undercounts the same way. Not a hang (every loop terminates). Fix:
measure with `time.monotonic()` against a deadline; inject the clock for the
tests.

**W6. The owner wiring at the two real call sites is not pinned, and the verify step is fixture-only.**
`tests/test_dashboard_export_verify.py:447`,
`tests/test_section_fallback.py:692,747`,
`tests/test_import_shortfall_and_widget_floor.py:276`. Every test that runs
`cmd_sync` or `DashboardsHandler.sync` replaces the materialization call
with a mock that swallows `**k`, so nothing fails if either site stops
passing `owner_user_id` (the broken-export wording would then appear only
when the whole export is empty, which a second owner prevents). Add an
assertion on the keyword at both sites. Separately, the doc states the
verify step was "not yet run against a live instance", and it exports with
`scope: CUSTOM` where the investigation measured `scope: ALL`: it needs one
live pass (good dashboard to OK, the old shape to FAILED) before anyone
relies on it.

### NIT

- **N1.** `materialization.py:247`, `cli.py:834`: the owner-empty line is
  still labelled `MATERIALIZATION ABSENT:` while its text says "not evidence
  this dashboard is absent". A grep on the label reads the opposite of the
  sentence. `UNCHECKED` fits.
- **N2.** `cli.py:731`: `--verify-export` on a views-only sync returns 0 and
  prints nothing. One `EXPORT VERIFY SKIPPED:` line would say the check that
  was asked for did not run.
- **N3.** `render.py:3081`: the guard accepts an array element whose `id` is
  present but null or empty. The exporter reads `id` as a value, so require a
  non-empty string (inferred from the log line, not measured).
- **N4.** `client.py:1139-1141`: when a later read fails after an earlier
  BUILDING read, the stale BUILDING verdict is returned and the read error is
  dropped. Carry the last error into the UNVERIFIED line.

## If shipped as-is

New renders are right: a pinned AlertList no longer breaks the owner's
export and lists what the pin says. But a bundle already built with the old
shape keeps reporting current, the distributed installer still calls every
dashboard absent on an instance with a broken export, and an author whose
pinned list had no `depth` gets a nearly empty widget with no message.
