"""CLI entry point for vcfcf_packaging.

Commands:
    build   bundles/*.yaml       Build bundle into dist/<slug>.zip (flat)
    build   bundles/releases/*.yaml  Build release into dist/<subdir>/<slug>.zip (routed)
    build   --all                Build all bundles/*.yaml
    build-discrete <type> <name> Build a self-contained discrete artifact zip
    validate bundles/*.yaml      Validate without building
    list                         List available bundle manifests
    sync bundles/*.yaml          Sync one bundle to the instance
    sync --all                   Sync all bundles where sync != false
    sync --uninstall bundles/..  Uninstall one bundle from the instance
    sync --uninstall --force ..  Force-uninstall (skip sharing checks)
    refresh-describe             Refresh adapter describe-surface cache
    analyze  <bundle-dir>        Analyze a staged bundle directory for deps
    release <type> <name>        Materialize a release manifest + flip released flag
    publish                      Build released items and push to distribution repo
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import os

from .builder import build_bundle
from .loader import BundleValidationError, load_bundle, load_all_bundles

DEFAULT_BUNDLES_DIR = "bundles"
DEFAULT_OUTPUT_DIR = "dist"


def cmd_build(args) -> int:
    from .audit import AuditError
    from .describe import DescribeCacheError

    if args.all:
        bundles_dir = Path(DEFAULT_BUNDLES_DIR)
        manifests = sorted(bundles_dir.glob("*.y*ml")) if bundles_dir.exists() else []
        if not manifests:
            print(f"No bundle manifests found in {DEFAULT_BUNDLES_DIR}/", file=sys.stderr)
            return 1
    elif args.manifests:
        manifests = [Path(p) for p in args.manifests]
    else:
        print("Specify a manifest file or --all", file=sys.stderr)
        return 1

    # Resolve audit mode from flags.
    audit_mode = "auto"
    if getattr(args, "strict_deps", False):
        audit_mode = "strict"
    elif getattr(args, "lax_deps", False):
        audit_mode = "lax"

    live_describe = not getattr(args, "no_live_describe", False)
    skip_audit = getattr(args, "skip_audit", False)

    rc = 0
    for manifest in manifests:
        manifest = Path(manifest)
        try:
            if _is_release_manifest(manifest):
                outs = _build_release_to_dist(
                    manifest,
                    DEFAULT_OUTPUT_DIR,
                    skip_audit=skip_audit,
                    audit_mode=audit_mode,
                    live_describe=live_describe,
                )
                for out in outs:
                    print(f"built  {out}")
            else:
                out = build_bundle(
                    manifest,
                    output_dir=DEFAULT_OUTPUT_DIR,
                    audit_mode=audit_mode,
                    live_describe=live_describe,
                    skip_audit=skip_audit,
                )
                print(f"built  {out}")
        except (AuditError, DescribeCacheError) as e:
            print(f"AUDIT FAILED  {manifest}:\n{e}", file=sys.stderr)
            rc = 1
        except BundleValidationError as e:
            print(f"INVALID  {manifest}: {e}", file=sys.stderr)
            rc = 1
        except Exception as e:
            print(f"FAILED   {manifest}: {e}", file=sys.stderr)
            rc = 1
    return rc


def _is_release_manifest(manifest: Path) -> bool:
    """Return True if the manifest path lives under bundles/releases/
    (``vcfcf_packaging.releases.is_release_manifest``, the one rule)."""
    from .releases import is_release_manifest
    return is_release_manifest(manifest)


def _build_release_to_dist(
    manifest: Path,
    output_dir: "str | Path",
    *,
    skip_audit: bool = False,
    audit_mode: str = "auto",
    live_describe: bool = True,
) -> "list[Path]":
    """Build a release manifest and write artifacts to dist/<subdir>/<slug>.zip.

    Uses the same routing helpers as /publish so the output paths match
    exactly what the distribution repo receives.  Returns a list of the
    paths written under output_dir.
    """
    import shutil
    import tempfile
    from .release_builder import build_release

    output_dir = Path(output_dir)

    with tempfile.TemporaryDirectory(prefix="vcfcf_build_release_") as tmp_str:
        tmp_dir = Path(tmp_str)
        artifacts = build_release(
            release_path=manifest,
            output_dir=tmp_dir,
            skip_audit=skip_audit,
            audit_mode=audit_mode,
            live_describe=live_describe,
        )

        written: list[Path] = []
        for art in artifacts:
            if art.is_sdk_pointer:
                # SDK pointer release: no zip is built (release_builder sets
                # zip_path=None). Report the pointer instead of copying a
                # file, mirroring the publish codepath (publish.py).
                pointer = art.pointer_info or {}
                print(
                    f"pointer  {art.release_name} v{art.release_version} -> "
                    f"{pointer.get('remote', art.headline_source)} "
                    f"(SDK pointer release, no zip built)"
                )
                continue
            dest_dir = output_dir / art.dest_subdir
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_file = dest_dir / art.zip_path.name
            shutil.copy2(str(art.zip_path), str(dest_file))
            written.append(dest_file)

    return written


def cmd_validate(args) -> int:
    from .releases import (
        load_all_releases,
        validate_flag_state,
        check_bundle_release_collision,
        check_release_naming_convention,
        ReleaseValidationError,
    )

    rc = 0

    # --- Bundle manifest validation ---
    # When no manifests are given on the command line, auto-scan bundles/.
    manifests = list(args.manifests or [])
    if not manifests:
        bundles_dir = Path(DEFAULT_BUNDLES_DIR)
        if bundles_dir.exists():
            manifests = sorted(str(p) for p in bundles_dir.glob("*.y*ml"))
        if not manifests:
            print("(no bundle manifests found)")

    for p in manifests:
        try:
            bundle = load_bundle(p)
            sync_note = "" if bundle.sync_enabled else "  [sync: false]"
            print(f"OK  {p}{sync_note}")
            parts = []
            if bundle.supermetrics:
                parts.append(f"{len(bundle.supermetrics)} super metric(s)")
            if bundle.views:
                parts.append(f"{len(bundle.views)} view(s)")
            if bundle.dashboards:
                parts.append(f"{len(bundle.dashboards)} dashboard(s)")
            if bundle.customgroups:
                parts.append(f"{len(bundle.customgroups)} custom group(s)")
            if bundle.symptoms:
                parts.append(f"{len(bundle.symptoms)} symptom(s)")
            if bundle.alerts:
                parts.append(f"{len(bundle.alerts)} alert(s)")
            print(f"    {', '.join(parts) if parts else '(empty bundle)'}")
            # Symptoms and alerts install by name: a stock name overwrites
            # the stock object whatever its id (#345 W8). A warning.
            from .stock_ids import warn_bundle_stock_names
            warn_bundle_stock_names(bundle)
        except BundleValidationError as e:
            print(f"INVALID  {p}: {e}", file=sys.stderr)
            rc = 1

    # --- Release manifest validation ---
    # Scan bundles/releases/ if it exists; graceful no-op if it doesn't.
    releases_dir = Path("bundles") / "releases"
    if not releases_dir.exists():
        return rc

    print()
    print("Release manifests:")

    repo_root = Path.cwd()
    try:
        releases = load_all_releases(releases_dir, repo_root=repo_root)
    except ReleaseValidationError as e:
        print(f"FAIL  bundles/releases/: {e}")
        return 1

    if not releases:
        print("  (no release manifests found in bundles/releases/)")
        return rc

    for r in releases:
        artifact_summary = ", ".join(
            f"{a.source}" + (" [headline]" if a.headline else "")
            for a in r.artifacts
        )
        print(f"  OK  {r.manifest_path.name}  ({r.name} v{r.version})")
        print(f"      {artifact_summary}")

    # Flag-state consistency check.
    flag_errors = validate_flag_state(releases, repo_root)
    if flag_errors:
        print()
        for err in flag_errors:
            print(f"  FAIL  {err}")
        print(f"FAIL  {len(flag_errors)} flag-state error(s) in release manifests")
        rc = 1
    else:
        print(f"  OK  {len(releases)} release manifest(s) valid, flag-state clean")

    # --- Slug collision check: bundles/ vs bundles/releases/ ---
    bundles_dir = Path(DEFAULT_BUNDLES_DIR)
    collision_errors = check_bundle_release_collision(bundles_dir, releases)
    if collision_errors:
        print()
        for err in collision_errors:
            print(f"  FAIL  {err}")
        print(f"FAIL  {len(collision_errors)} bundle/release slug collision(s)")
        rc = 1

    # --- Naming convention WARN ---
    naming_warnings = check_release_naming_convention(releases)
    if naming_warnings:
        print()
        for w in naming_warnings:
            print(f"  {w}")

    # --- PROJECT.yaml validation (third_party/) ---
    third_party_dir = Path("third_party")
    if third_party_dir.exists():
        from .project import load_all_projects, ProjectValidationError
        print()
        print("Third-party PROJECT.yaml files:")
        try:
            projects = load_all_projects(third_party_dir)
            if not projects:
                print("  (no third-party projects found)")
            else:
                for proj in projects:
                    print(f"  OK  {proj.source_path.parent.name}/PROJECT.yaml  "
                          f"({proj.display_name}, license={proj.license})")
                print(f"  OK  {len(projects)} project(s) valid")
        except ProjectValidationError as e:
            print(f"  FAIL  {e}")
            rc = 1

    return rc


def cmd_list(args) -> int:
    bundles_dir = Path(DEFAULT_BUNDLES_DIR)
    if not bundles_dir.exists():
        print(f"No {DEFAULT_BUNDLES_DIR}/ directory found.")
        return 0

    manifests = sorted(bundles_dir.glob("*.y*ml"))
    if not manifests:
        print(f"No bundle manifests found in {DEFAULT_BUNDLES_DIR}/")
        return 0

    for p in manifests:
        try:
            bundle = load_bundle(p)
            sync_tag = "" if bundle.sync_enabled else "  [sync: false]"
            print(f"{bundle.name}{sync_tag}")
            print(f"  manifest: {p}")
            parts = []
            if bundle.supermetrics:
                parts.append(f"SMs:{len(bundle.supermetrics)}")
            if bundle.views:
                parts.append(f"views:{len(bundle.views)}")
            if bundle.dashboards:
                parts.append(f"dashboards:{len(bundle.dashboards)}")
            if bundle.customgroups:
                parts.append(f"groups:{len(bundle.customgroups)}")
            if bundle.symptoms:
                parts.append(f"symptoms:{len(bundle.symptoms)}")
            if bundle.alerts:
                parts.append(f"alerts:{len(bundle.alerts)}")
            print(f"  {', '.join(parts) if parts else '(empty)'}")
            if bundle.description:
                desc = bundle.description.strip().splitlines()[0]
                print(f"  description: {desc}")
        except BundleValidationError as e:
            print(f"  [INVALID: {e}]")
    return 0


def cmd_refresh_describe(args) -> int:
    """Refresh the adapter describe-surface cache against the live instance."""
    from .describe import make_cache, DescribeCacheError

    _profile = getattr(args, "profile", None)
    if _profile:
        os.environ["VCFOPS_PROFILE"] = _profile.upper()

    kinds_arg = getattr(args, "kind", None) or []
    kinds: list[tuple[str, str]] | None = None
    if kinds_arg:
        kinds = []
        for kv in kinds_arg:
            if ":" not in kv:
                print(f"--kind must be in ADAPTER:RESOURCE format, got {kv!r}", file=sys.stderr)
                return 1
            ak, _, rk = kv.partition(":")
            kinds.append((ak.strip(), rk.strip()))

    cache = make_cache(live=True)
    if cache._client is None:
        print(
            "ERROR: VCFOPS_HOST, VCFOPS_USER, and VCFOPS_PASSWORD env vars are required "
            "for refresh-describe.",
            file=sys.stderr,
        )
        return 1

    try:
        cache.refresh_all(kinds=kinds, prune=bool(getattr(args, "prune", False)))
    except DescribeCacheError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_analyze(args) -> int:
    """Analyze a staged bundle directory for metric dependencies."""
    import json as _json
    from .audit import analyze_staged_bundle, AuditError, print_audit_summary
    from .describe import make_cache, DescribeCacheError

    _profile = getattr(args, "profile", None)
    if _profile:
        os.environ["VCFOPS_PROFILE"] = _profile.upper()

    bundle_dir = Path(args.bundle_dir)
    if not bundle_dir.exists():
        print(f"ERROR: bundle directory not found: {bundle_dir}", file=sys.stderr)
        return 1
    # Fail before any describe/live work: a zip path, an extracted pak or
    # any other non-bundle directory used to exit 0 with "no metric
    # references found", which reads as "nothing needs enabling"
    # (issue #85). Same predicate the library gate uses, so the operator
    # sees one wording no matter which caller trips it.
    from .audit import staged_bundle_problem
    problem = staged_bundle_problem(bundle_dir)
    if problem:
        print(f"ERROR: {problem}", file=sys.stderr)
        return 1

    live_describe = not getattr(args, "no_live_describe", False)
    cache = make_cache(live=live_describe)

    # Auto-refresh relevant pairs if live mode.
    if live_describe and cache._client is not None:
        content_dir = bundle_dir / "content"
        # Parse supermetrics.json to discover kind pairs needed
        sm_path = content_dir / "supermetrics.json"
        pairs: set[tuple[str, str]] = set()
        if sm_path.exists():
            from .deps import _refs_from_formula
            sm_data: dict = _json.loads(sm_path.read_text(encoding="utf-8"))
            for sm_obj in sm_data.values():
                try:
                    for ref in _refs_from_formula(
                        sm_obj.get("formula", ""), "",
                        sm_obj.get("resourceKinds"),
                    ):
                        pairs.add((ref.adapter_kind, ref.resource_kind))
                except AuditError:
                    # Unauditable ${this, ...} ref (no resourceKinds in the
                    # wire object): skip pair discovery for this SM; the
                    # analyze_staged_bundle() call below re-raises it with
                    # the full error surface.
                    continue
        for ak, rk in sorted(pairs):
            try:
                cache.refresh(ak, rk)
            except DescribeCacheError as exc:
                print(f"  WARN: {exc}", file=sys.stderr)

    try:
        result = analyze_staged_bundle(bundle_dir, cache)
    except (AuditError, DescribeCacheError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    # Print human-readable summary to stderr.
    print_audit_summary(result, "analyze")

    # Emit JSON to stdout, shaped as builtin_metric_enables items list.
    output_items = []
    for r in result.needs_enable:
        output_items.append({
            "adapter_kind": r.adapter_kind,
            "resource_kind": r.resource_kind,
            "metric_key": r.metric_key,
            "reason": f"Auto-detected: referenced by {r.source_desc}, defaultMonitored=false",
        })

    print(_json.dumps(output_items, indent=2))

    return 0 if not result.unknown else 1


def cmd_update_readme(args) -> int:
    """Regenerate AUTO sections in a distribution repo README.md."""
    from .readme_gen import update_readme
    readme_path = Path(args.readme_path)
    repo_root = Path(args.repo_root) if getattr(args, "repo_root", None) else None
    try:
        changed = update_readme(readme_path, repo_root=repo_root)
        if changed:
            print(f"updated  {readme_path}")
        else:
            print(f"no changes  {readme_path}")
        return 0
    except FileNotFoundError as e:
        print(f"ERROR  {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"FAILED  {e}", file=sys.stderr)
        return 1


def cmd_build_discrete(args) -> int:
    """Build a self-contained discrete artifact zip for a single released content item."""
    from .audit import AuditError
    from .describe import DescribeCacheError
    from .discrete_builder import build_discrete, DiscreteBuilderError
    from .release_builder import find_builtin_metric_enables_for_discrete_item

    output_dir = getattr(args, "output_dir", "dist/discrete") or "dist/discrete"

    audit_mode = "auto"
    if getattr(args, "strict_deps", False):
        audit_mode = "strict"
    elif getattr(args, "lax_deps", False):
        audit_mode = "lax"
    live_describe = not getattr(args, "no_live_describe", False)
    skip_audit = getattr(args, "skip_audit", False)

    # A discrete item has no bundle YAML of its own to carry
    # `builtin_metric_enables:`, when it ships as a release headline, that
    # declaration lives on the release manifest instead (see
    # release_builder.find_builtin_metric_enables_for_discrete_item). Thread
    # it through here the same way the release/publish path already does
    # (release_builder._build_component_headline), so --strict-deps can see
    # declarations an operator has already made.
    builtin_metric_enables = find_builtin_metric_enables_for_discrete_item(
        content_type=args.content_type,
        item_name=args.item_name,
    )

    try:
        out = build_discrete(
            content_type=args.content_type,
            item_name=args.item_name,
            output_dir=output_dir,
            audit_mode=audit_mode,
            live_describe=live_describe,
            skip_audit=skip_audit,
            builtin_metric_enables=builtin_metric_enables,
        )
        print(f"built  {out}")
        return 0
    except (AuditError, DescribeCacheError) as e:
        print(f"AUDIT FAILED  {e}", file=sys.stderr)
        return 1
    except DiscreteBuilderError as e:
        print(f"ERROR  {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"FAILED  {e}", file=sys.stderr)
        return 1


def cmd_check_staleness(args) -> int:
    """Check whether a distribution zip's template version matches current."""
    import json as _json
    import zipfile as _zf
    from .template_version import CURRENT_TEMPLATE_VERSION

    zip_path = Path(args.zip_path)
    if not zip_path.exists():
        print(f"ERROR: file not found: {zip_path}", file=sys.stderr)
        return 1

    try:
        with _zf.ZipFile(zip_path, "r") as z:
            if "vcfops_manifest.json" not in z.namelist():
                print(
                    f"UNKNOWN -- bundle zip has no template version marker "
                    f"(pre-versioning era): {zip_path}"
                )
                return 0
            manifest_data = _json.loads(z.read("vcfops_manifest.json").decode("utf-8"))
    except _zf.BadZipFile as exc:
        print(f"ERROR: not a valid zip file: {zip_path}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: could not read zip: {zip_path}: {exc}", file=sys.stderr)
        return 1

    bundle_version = manifest_data.get("template_version")
    if not bundle_version:
        print(
            f"UNKNOWN -- bundle zip has no template version marker "
            f"(pre-versioning era): {zip_path}"
        )
        return 0

    if bundle_version == CURRENT_TEMPLATE_VERSION:
        print(
            f"OK -- bundle template version matches current "
            f"({CURRENT_TEMPLATE_VERSION}): {zip_path}"
        )
        return 0
    else:
        print(
            f"STALE -- bundle template is {bundle_version}, "
            f"current is {CURRENT_TEMPLATE_VERSION}. "
            f"Rebuild to pick up framework hardening: {zip_path}"
        )
        return 1


#: The sdk-template clone, relative to the factory root.  The template repo
#: is deliberately not a registered managed pak (managed_paks.md), but new
#: paks are instantiated from it, so its vendored gate is checked too.
_SDK_TEMPLATE_CLONE = "content/sdk-adapters/template/"


def cmd_vendor_defect_gate(args) -> int:
    """Write or check the ``ci/defect_gate.py`` a pak repo vendors (#226).

    ``--out PATH`` writes the copy generated from this checkout's
    ``vcfcf_packaging/defects.py``.  ``--check PATH [PATH ...]`` exits 1 when
    any copy is unreadable, hand-edited, or stale against this checkout's
    module, naming which; 0 when every copy is exactly what it generates.
    ``--check`` with no PATH checks the live managed paks, read through the
    managed-paks registry reader (retired paks excluded), plus the
    sdk-template clone; a clone that is not present is skipped.
    """
    from . import defects

    source = Path(defects.__file__).read_text(encoding="utf-8")
    if args.check is not None:
        rc = 0
        if args.check:
            targets = [(Path(raw), False) for raw in args.check]
        else:
            from .managed_paks import load_registry as _load_paks
            root = Path(defects.__file__).resolve().parents[2]
            clones = [pak.target for pak in _load_paks()] + [_SDK_TEMPLATE_CLONE]
            targets = [
                (root / clone / "ci" / defects.VENDORED_GATE_NAME, True)
                for clone in clones
            ]
        checked = 0
        for path, optional in targets:
            if optional and not path.parent.parent.is_dir():
                print(f"SKIP {path}: clone not present")
                continue
            checked += 1
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                print(f"FAIL {path}: unreadable ({type(exc).__name__})")
                rc = 1
                continue
            problem = defects.verify_vendored_text(text, source)
            if problem is None:
                print(f"OK   {path}")
            else:
                print(f"FAIL {path}: {problem}")
                rc = 1
        if not checked:
            print("nothing checked: no pak clone is present")
        return rc

    out = Path(args.out)
    try:
        out.write_text(defects.vendored_gate_text(source), encoding="utf-8")
    except OSError as exc:
        print(f"ERROR: cannot write {out} ({type(exc).__name__}: {exc})",
              file=sys.stderr)
        return 1
    print(f"wrote {out} (generated from {Path(defects.__file__).name})")
    return 0


def cmd_defect_gate(args) -> int:
    """Run the defect gate and exit 0 (clean), 1 (malformed registry), or 2 (blocked).

    Three usage modes (exactly one must be provided):
      --pak <name>       check a managed pak by name
      --all              check every artifact for open blocking defects
      <type> <name>      check a content item by type and slug (filename stem)

    The <type>/<slug> form matches the Affects: token in knowledge/context/defects.md
    exactly.  Pass the slug (filename stem of the source YAML), not the
    display name.
    """
    from .defects import (
        gate_pak, gate_item, gate_all, format_defect_line,
        local_registry_hint, DefectRegistryError,
    )

    # Validate that exactly one mode was selected.
    has_all = getattr(args, "all", False)
    pak_name = getattr(args, "pak", None)
    content_type = getattr(args, "content_type", None)
    item_name = getattr(args, "item_name", None)
    has_item = bool(content_type or item_name)

    # Count active modes.
    n_modes = sum([bool(has_all), bool(pak_name), has_item])
    if n_modes == 0:
        print(
            "ERROR: specify one of: --pak <name>, --all, or <type> <name>",
            file=sys.stderr,
        )
        return 1
    if n_modes > 1:
        print(
            "ERROR: --pak, --all, and <type> <name> are mutually exclusive",
            file=sys.stderr,
        )
        return 1
    if has_item and not (content_type and item_name):
        print(
            "ERROR: <type> <name> requires both arguments",
            file=sys.stderr,
        )
        return 1

    try:
        # --- --all mode ---
        if has_all:
            blockers = gate_all()
            if not blockers:
                print("no open blocking defects")
                return 0
            for entry in blockers:
                print(format_defect_line(entry))
            print(
                f"\n{len(blockers)} open blocking defect(s) found. "
                f"See RULE-012 and knowledge/context/defects.md."
            )
            _hint = local_registry_hint()
            if _hint:
                print(_hint)
            return 2

        # --- --pak <name> mode ---
        if pak_name:
            blockers = gate_pak(pak_name)
            if not blockers:
                print(f"no open blocking defects affecting {pak_name}")
                return 0
            for entry in blockers:
                print(format_defect_line(entry))
            print(
                f"\n{len(blockers)} open blocking defect(s) block release of {pak_name!r}. "
                f"Refused by RULE-012. See knowledge/context/defects.md."
            )
            _hint = local_registry_hint()
            if _hint:
                print(_hint)
            return 2

        # --- <type> <name> mode (content item) ---
        # content_type and item_name are both non-None here (validated above).
        blockers = gate_item(content_type, item_name)
        token = f"{content_type}/{item_name}"
        if not blockers:
            print(f"no open blocking defects affecting {token}")
            return 0
        for entry in blockers:
            print(format_defect_line(entry))
        print(
            f"\n{len(blockers)} open blocking defect(s) block release of {token!r}. "
            f"Refused by RULE-012. See knowledge/context/defects.md."
        )
        _hint = local_registry_hint()
        if _hint:
            print(_hint)
        return 2

    except FileNotFoundError as exc:
        # Backstop only. An absent registry warns and passes inside the gate
        # helpers now, so this branch is unreachable through them; it stays
        # so a future direct load_registry() call cannot turn a missing file
        # into a traceback out of a CLI command.
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except DefectRegistryError as exc:
        # Registry file present but unreadable. A malformed ENTRY no longer
        # arrives here: it is isolated to the scope it names.
        print(f"ERROR: defect registry unreadable: {exc}", file=sys.stderr)
        return 1


def cmd_sync(args) -> int:
    # Import here to avoid pulling in requests at module import time
    from .syncer import sync_bundle, sync_all_bundles, uninstall_bundle
    from .handler import discover_handlers

    # Propagate --profile into VCFOPS_PROFILE so that VCFOpsClient.from_env()
    # inside the syncer picks up the right profile.  Only override if the user
    # explicitly passed --profile; if VCFOPS_PROFILE is already set, the syncer
    # will inherit it naturally without any override here.
    _profile = getattr(args, "profile", None)
    if _profile:
        os.environ["VCFOPS_PROFILE"] = _profile.upper()

    force = getattr(args, "force", False)
    uninstall = getattr(args, "uninstall", False)

    if args.all:
        if uninstall:
            print("--uninstall --all is not supported. "
                  "Specify a manifest path to uninstall.", file=sys.stderr)
            return 1
        return sync_all_bundles(DEFAULT_BUNDLES_DIR)

    if not args.manifests:
        print("Specify a manifest file or --all", file=sys.stderr)
        return 1

    if len(args.manifests) > 1:
        print("Specify exactly one manifest file (or --all)", file=sys.stderr)
        return 1

    manifest_path = args.manifests[0]

    if uninstall:
        # Load all bundles for cross-bundle sharing awareness
        # The manifests checked for shared content, found from the
        # manifest's own repo root (not the working directory), each loaded
        # on its own so a bad one is named.
        all_bundles = None
        if not force:
            from .syncer import SharingScanError, load_sharing_manifests
            try:
                all_bundles = load_sharing_manifests(manifest_path)
            except SharingScanError as exc:
                # Unchecked sharing would delete what another bundle uses;
                # never fall back to deleting without the check.
                print(f"FATAL: cannot check which content other bundles share, "
                      f"nothing deleted: {exc}. Fix the manifest or use --force.",
                      file=sys.stderr)
                return 1
        handlers = discover_handlers()
        return uninstall_bundle(
            manifest_path,
            force=force,
            handlers=handlers,
            all_bundles=all_bundles,
        )

    handlers = discover_handlers()
    return sync_bundle(manifest_path, handlers=handlers)


def cmd_release(args) -> int:
    """Materialize a release manifest and flip released: true on the source YAML."""
    import re
    import subprocess
    import yaml

    repo_root = Path.cwd()

    # -----------------------------------------------------------------------
    # Validate type argument, symptoms and alerts unsupported in v1.
    # -----------------------------------------------------------------------
    content_type = args.content_type
    _SUPPORTED = {"dashboard", "view", "supermetric", "customgroup", "report", "bundle", "managementpack", "sdk-adapter"}
    _UNSUPPORTED_V1 = {"symptom", "symptoms", "alert", "alerts"}
    if content_type in _UNSUPPORTED_V1:
        print(
            f"ERROR: '{content_type}' is not supported as a standalone release type in v1.\n"
            f"  Symptoms and alerts ship inside bundles.  Use a bundle headline instead.",
            file=sys.stderr,
        )
        return 1
    if content_type not in _SUPPORTED:
        print(
            f"ERROR: unknown content type {content_type!r}.  "
            f"Supported: {', '.join(sorted(_SUPPORTED))}",
            file=sys.stderr,
        )
        return 1

    # -----------------------------------------------------------------------
    # Resolve <name> to source YAML path.
    #   Priority: exact path -> filename stem -> display name match.
    #   Special case for sdk-adapter: <name> is the adapter directory name
    #   (e.g. "unifi"), resolved to content/sdk-adapters/<name>/adapter.yaml.
    # -----------------------------------------------------------------------
    name_arg = args.name

    # Map type -> directory
    _TYPE_TO_DIR = {
        "dashboard":      "content/dashboards",
        "view":           "content/views",
        "supermetric":    "content/supermetrics",
        "customgroup":    "content/customgroups",
        "report":         "content/reports",
        "bundle":         "bundles",
        "managementpack": "content/managementpacks",
        "sdk-adapter":    "content/sdk-adapters",
    }
    content_dir = _TYPE_TO_DIR[content_type]

    # -----------------------------------------------------------------------
    # sdk-adapter: resolve <name> as a directory under content/sdk-adapters/
    # -----------------------------------------------------------------------
    if content_type == "sdk-adapter":
        # name_arg may be: a directory name ("unifi"), or a direct path to adapter.yaml.
        candidate = Path(name_arg)
        if candidate.is_absolute() and candidate.exists() and candidate.name == "adapter.yaml":
            source_path = candidate.resolve()
        else:
            # Try name_arg as an exact path first (relative)
            rel = repo_root / candidate
            if rel.exists() and rel.suffix in (".yaml", ".yml"):
                source_path = rel.resolve()
            else:
                # Treat name_arg as a directory name under content/sdk-adapters/
                adapter_candidate = repo_root / "content" / "sdk-adapters" / name_arg / "adapter.yaml"
                if adapter_candidate.exists():
                    source_path = adapter_candidate.resolve()
                else:
                    print(
                        f"ERROR: could not resolve '{name_arg}' to an sdk-adapter.\n"
                        f"  Tried: {adapter_candidate}",
                        file=sys.stderr,
                    )
                    return 1

        if not source_path.exists():
            print(f"ERROR: source file not found: {source_path}", file=sys.stderr)
            return 1

        # Compute slug from the adapter's name field.
        try:
            adapter_data = yaml.safe_load(source_path.read_text()) or {}
            adapter_name = str(adapter_data.get("name", "")).strip()
        except Exception as e:
            print(f"ERROR: could not read adapter.yaml {source_path}: {e}", file=sys.stderr)
            return 1

        if not adapter_name:
            print(f"ERROR: adapter.yaml {source_path} has no 'name:' field", file=sys.stderr)
            return 1

        explicit_slug = getattr(args, "slug", None)
        if explicit_slug:
            slug = explicit_slug
        else:
            # Strip the "VCF Content Factory " prefix if present, slugify the rest.
            _prefix = "VCF Content Factory "
            display = adapter_name
            if display.startswith(_prefix):
                display = display[len(_prefix):]
            slug = re.sub(r"[^a-z0-9]+", "-", display.lower()).strip("-")
            slug = f"{slug}-managementpack"

        # Jump directly to version/manifest computation (skip the general resolution
        # block below which does not apply to sdk-adapter).
        releases_dir = repo_root / "bundles" / "releases"
        releases_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = releases_dir / f"{slug}.yaml"

        explicit_version = getattr(args, "version", None)
        if explicit_version:
            version = explicit_version
        elif manifest_path.exists():
            try:
                existing = yaml.safe_load(manifest_path.read_text()) or {}
                existing_version = str(existing.get("version", "1.0")).strip()
                major, minor = existing_version.split(".")
                version = f"{major}.{int(minor) + 1}"
            except Exception:
                version = "1.0"
        else:
            version = "1.0"

        if explicit_version and manifest_path.exists():
            try:
                existing = yaml.safe_load(manifest_path.read_text()) or {}
                if (
                    str(existing.get("name", "")).strip() == slug
                    and str(existing.get("version", "")).strip() == version
                ):
                    print(
                        f"ERROR: release manifest {manifest_path} already at version {version}. "
                        f"No-op release attempt.",
                        file=sys.stderr,
                    )
                    return 1
            except Exception:
                pass

        description = str(adapter_data.get("description", "")).strip()
        if not description:
            description = f"Discrete release of {slug}"

        release_notes = ""
        notes_file = getattr(args, "notes", None)
        if notes_file:
            notes_path = Path(notes_file)
            if not notes_path.exists():
                print(f"ERROR: --notes file not found: {notes_path}", file=sys.stderr)
                return 1
            release_notes = notes_path.read_text(encoding="utf-8")

        deprecates_slugs = list(getattr(args, "deprecates", None) or [])
        deprecates_paths: list[str] = []
        for dep_slug in deprecates_slugs:
            dep_path = releases_dir / f"{dep_slug}.yaml"
            if not dep_path.exists():
                print(
                    f"ERROR: --deprecates target not found: bundles/releases/{dep_slug}.yaml",
                    file=sys.stderr,
                )
                return 1
            deprecates_paths.append(f"bundles/releases/{dep_slug}.yaml")

        # --- RULE-012: Defect gate for sdk-adapter (gate by pak name = dir name) ---
        from .defects import gate_pak as _gate_pak, format_defect_line as _fmt_defect
        from .defects import DefectRegistryError as _DefectRegistryError
        from .defects import local_registry_hint as _local_hint
        try:
            _sdk_pak_name = source_path.parent.name  # e.g. "synology", "unifi"
            _sdk_blockers = _gate_pak(_sdk_pak_name)
            if _sdk_blockers:
                for _e in _sdk_blockers:
                    print(_fmt_defect(_e), file=sys.stderr)
                print(
                    f"\n{len(_sdk_blockers)} open blocking defect(s) block release of "
                    f"{_sdk_pak_name!r}. Refused by RULE-012. See knowledge/context/defects.md.",
                    file=sys.stderr,
                )
                _sdk_hint = _local_hint()
                if _sdk_hint:
                    print(_sdk_hint, file=sys.stderr)
                return 2
        except (FileNotFoundError, _DefectRegistryError) as _exc:
            print(f"ERROR: defect gate failed: {_exc}", file=sys.stderr)
            return 1

        try:
            source_rel = str(source_path.relative_to(repo_root))
        except ValueError:
            source_rel = str(source_path)

        import datetime as _dt
        today = _dt.date.today().isoformat()

        manifest_data = {
            "name": slug,
            "version": version,
            "description": description,
            "release_date": today,
            "release_notes": release_notes,
            "artifacts": [
                {
                    "source": source_rel,
                    "headline": True,
                }
            ],
            "deprecates": deprecates_paths,
        }

        manifest_path.write_text(
            yaml.dump(manifest_data, default_flow_style=False, allow_unicode=True),
            encoding="utf-8",
        )

        # Flip released: true on adapter.yaml.
        adapter_data["released"] = True
        source_path.write_text(
            yaml.dump(adapter_data, default_flow_style=False, allow_unicode=True),
            encoding="utf-8",
        )

        validate_result = subprocess.run(
            [sys.executable, "-m", "vcfcf_packaging", "validate"],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        if validate_result.returncode != 0:
            print(
                f"ERROR: validation failed after writing release manifest.\n"
                f"stdout:\n{validate_result.stdout}\n"
                f"stderr:\n{validate_result.stderr}",
                file=sys.stderr,
            )
            return 1

        commit_sha = None
        no_commit = getattr(args, "no_commit", False)
        if not no_commit:
            r = subprocess.run(
                ["git", "add", str(manifest_path), str(source_path)],
                capture_output=True,
                text=True,
                cwd=str(repo_root),
            )
            if r.returncode != 0:
                print(f"ERROR: git add failed: {r.stderr.strip()}", file=sys.stderr)
                return 1

            commit_msg = f"release: {slug} {version}"
            r = subprocess.run(
                ["git", "commit", "-m", commit_msg],
                capture_output=True,
                text=True,
                cwd=str(repo_root),
            )
            if r.returncode != 0:
                if "nothing to commit" in r.stdout + r.stderr:
                    pass
                else:
                    print(f"ERROR: git commit failed: {r.stdout.strip()} {r.stderr.strip()}", file=sys.stderr)
                    return 1
            else:
                r2 = subprocess.run(
                    ["git", "rev-parse", "--short", "HEAD"],
                    capture_output=True,
                    text=True,
                    cwd=str(repo_root),
                )
                commit_sha = r2.stdout.strip() if r2.returncode == 0 else None

        print(f"release manifest : {manifest_path.relative_to(repo_root)}")
        print(f"source flagged   : {source_rel}  (released: true)")
        print(f"version          : {version}")
        if deprecates_paths:
            print(f"deprecates       : {', '.join(deprecates_paths)}")
        if commit_sha:
            print(f"commit           : {commit_sha}")
        elif no_commit:
            print("commit           : skipped (--no-commit)")

        return 0

    source_path: Path | None = None

    # 1. Exact path given (absolute or relative)
    candidate = Path(name_arg)
    if candidate.is_absolute() and candidate.exists():
        source_path = candidate
    elif not candidate.is_absolute():
        # Could be a relative path like dashboards/foo.yaml
        rel = repo_root / candidate
        if rel.exists() and rel.suffix in (".yaml", ".yml"):
            source_path = rel

    # 2. Filename stem (e.g. "demand_driven_capacity_v2" -> dashboards/demand_driven_capacity_v2.yaml)
    if source_path is None:
        stem_candidate = repo_root / content_dir / (name_arg + ".yaml")
        if stem_candidate.exists():
            source_path = stem_candidate
        else:
            stem_candidate_yml = repo_root / content_dir / (name_arg + ".yml")
            if stem_candidate_yml.exists():
                source_path = stem_candidate_yml

    # 3. Display name match, scan all YAMLs in the directory for matching name: field
    if source_path is None:
        search_dir = repo_root / content_dir
        if search_dir.exists():
            for yaml_file in sorted(search_dir.glob("*.y*ml")):
                try:
                    data = yaml.safe_load(yaml_file.read_text()) or {}
                    if isinstance(data, dict):
                        file_name = str(data.get("name", "")).strip()
                        if file_name == name_arg:
                            source_path = yaml_file
                            break
                except Exception:
                    continue

    # 4. Third-party project search, scan third_party/*/<type>/ directories.
    #    Only for discrete content types (not bundles, those still use bundles/ or PROJECT.yaml).
    _THIRD_PARTY_TYPE_DIR = {
        "dashboard":      "dashboards",
        "view":           "views",
        "supermetric":    "supermetrics",
        "customgroup":    "customgroups",
        "report":         "reports",
        "managementpack": "managementpacks",
    }
    if source_path is None and content_type in _THIRD_PARTY_TYPE_DIR:
        tp_type_subdir = _THIRD_PARTY_TYPE_DIR[content_type]
        tp_root = repo_root / "third_party"
        if tp_root.exists():
            # Iterate over project directories in sorted order for determinism.
            for project_dir in sorted(p for p in tp_root.iterdir() if p.is_dir()):
                type_dir = project_dir / tp_type_subdir
                if not type_dir.exists():
                    continue
                # Filename stem match
                if source_path is None:
                    sc = type_dir / (name_arg + ".yaml")
                    if sc.exists():
                        source_path = sc
                        break
                    sc_yml = type_dir / (name_arg + ".yml")
                    if sc_yml.exists():
                        source_path = sc_yml
                        break
                # Display name match
                if source_path is None:
                    for yaml_file in sorted(type_dir.glob("*.y*ml")):
                        try:
                            data = yaml.safe_load(yaml_file.read_text()) or {}
                            if isinstance(data, dict):
                                file_name = str(data.get("name", "")).strip()
                                if file_name == name_arg:
                                    source_path = yaml_file
                                    break
                        except Exception:
                            continue
                if source_path is not None:
                    break

    if source_path is None:
        print(
            f"ERROR: could not resolve '{name_arg}' to a {content_type} YAML file.\n"
            f"  Tried: path, {content_dir}/{name_arg}.yaml, display name match in {content_dir}/",
            file=sys.stderr,
        )
        return 1

    source_path = source_path.resolve()
    if not source_path.exists():
        print(f"ERROR: source file not found: {source_path}", file=sys.stderr)
        return 1

    # -----------------------------------------------------------------------
    # Compute release slug.
    #
    # Convention: <content-stem>-<type>  (snake_case → kebab, lowercase).
    # Exception:  for `bundle` type the source slug already encodes identity;
    #             we do NOT add a -bundle suffix automatically.
    # Override:   --slug <name> bypasses the default entirely.
    # -----------------------------------------------------------------------
    explicit_slug = getattr(args, "slug", None)
    if explicit_slug:
        slug = explicit_slug
    else:
        stem_kebab = source_path.stem.replace("_", "-").lower()
        if content_type == "bundle":
            # Bundles: use the stem as-is (user authors them as foo-bundle.yaml
            # if they want the convention; we don't auto-add the suffix here).
            slug = stem_kebab
        else:
            slug = f"{stem_kebab}-{content_type}"

    # -----------------------------------------------------------------------
    # Compute version.
    # -----------------------------------------------------------------------
    releases_dir = repo_root / "bundles" / "releases"
    releases_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = releases_dir / f"{slug}.yaml"

    explicit_version = getattr(args, "version", None)
    if explicit_version:
        version = explicit_version
    elif manifest_path.exists():
        # Auto-bump minor from existing manifest.
        try:
            existing = yaml.safe_load(manifest_path.read_text()) or {}
            existing_version = str(existing.get("version", "1.0")).strip()
            major, minor = existing_version.split(".")
            version = f"{major}.{int(minor) + 1}"
        except Exception:
            version = "1.0"
    else:
        version = "1.0"

    # -----------------------------------------------------------------------
    # No-op guard: if --version given and manifest already has that exact version.
    # -----------------------------------------------------------------------
    if explicit_version and manifest_path.exists():
        try:
            existing = yaml.safe_load(manifest_path.read_text()) or {}
            if (
                str(existing.get("name", "")).strip() == slug
                and str(existing.get("version", "")).strip() == version
            ):
                print(
                    f"ERROR: release manifest {manifest_path} already at version {version}. "
                    f"No-op release attempt.",
                    file=sys.stderr,
                )
                return 1
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Load description from source YAML (fall back to stub).
    # -----------------------------------------------------------------------
    try:
        source_data = yaml.safe_load(source_path.read_text()) or {}
        description = str(source_data.get("description", "")).strip()
    except Exception:
        description = ""
    if not description:
        description = f"Discrete release of {slug}"

    # -----------------------------------------------------------------------
    # Load release notes from --notes file if provided.
    # -----------------------------------------------------------------------
    release_notes = ""
    notes_file = getattr(args, "notes", None)
    if notes_file:
        notes_path = Path(notes_file)
        if not notes_path.exists():
            print(f"ERROR: --notes file not found: {notes_path}", file=sys.stderr)
            return 1
        release_notes = notes_path.read_text(encoding="utf-8")

    # -----------------------------------------------------------------------
    # Validate --deprecates targets.
    # -----------------------------------------------------------------------
    deprecates_slugs = list(getattr(args, "deprecates", None) or [])
    deprecates_paths: list[str] = []
    for dep_slug in deprecates_slugs:
        dep_path = releases_dir / f"{dep_slug}.yaml"
        if not dep_path.exists():
            print(
                f"ERROR: --deprecates target not found: bundles/releases/{dep_slug}.yaml",
                file=sys.stderr,
            )
            return 1
        deprecates_paths.append(f"bundles/releases/{dep_slug}.yaml")

    # -----------------------------------------------------------------------
    # RULE-012: Defect gate, refuse before writing anything on disk.
    # For sdk-adapter type the gate was already run above (in the sdk-adapter
    # branch).  Here we gate the general content types.
    # For bundle type we also gate by the bundle slug (checked against
    # Affects: tokens in the defect registry).
    # TOOLSET GAP: bundles can reference content/managementpacks/*.yaml via
    # their managementpacks: field, but those are Tier 1 MP YAML files, not
    # the same as Tier 2 SDK adapter names registered in managed_paks.md.
    # There is no reliable path from a bundle's managementpacks: entry to a
    # managed-pak name without a separate lookup table.  The gate therefore
    # checks the bundle slug itself (as a factory:<slug> or bundle/<slug>
    # token if registered) but does NOT automatically cascade to managed paks
    # referenced inside the bundle.  Register a separate DEF-NNN with
    # Affects: <pak-name> to gate the pak independently.
    # -----------------------------------------------------------------------
    from .defects import gate_item as _gate_item, format_defect_line as _fmt_dl
    from .defects import DefectRegistryError as _DRE
    from .defects import local_registry_hint as _rel_local_hint
    try:
        _gate_blockers: list = []
        if content_type == "sdk-adapter":
            # Already handled in the sdk-adapter branch above.
            pass
        elif content_type == "bundle":
            # Gate the bundle slug as a content item.
            _gate_blockers = _gate_item("bundle", source_path.stem)
        else:
            # Gate by <content_type>/<slug> (slug = filename stem of source YAML).
            _gate_blockers = _gate_item(content_type, source_path.stem)

        if _gate_blockers:
            for _e in _gate_blockers:
                print(_fmt_dl(_e), file=sys.stderr)
            print(
                f"\n{len(_gate_blockers)} open blocking defect(s) block this release. "
                f"Refused by RULE-012. See knowledge/context/defects.md.",
                file=sys.stderr,
            )
            _rel_hint = _rel_local_hint()
            if _rel_hint:
                print(_rel_hint, file=sys.stderr)
            return 2
    except (FileNotFoundError, _DRE) as _exc:
        print(f"ERROR: defect gate failed: {_exc}", file=sys.stderr)
        return 1

    # -----------------------------------------------------------------------
    # Build release manifest dict.
    # -----------------------------------------------------------------------
    # Compute source path relative to repo root for the manifest.
    try:
        source_rel = str(source_path.relative_to(repo_root))
    except ValueError:
        source_rel = str(source_path)

    import datetime as _dt
    today = _dt.date.today().isoformat()

    manifest_data = {
        "name": slug,
        "version": version,
        "description": description,
        "release_date": today,
        "release_notes": release_notes,
        "artifacts": [
            {
                "source": source_rel,
                "headline": True,
            }
        ],
        "deprecates": deprecates_paths,
    }

    # -----------------------------------------------------------------------
    # Write release manifest.
    # -----------------------------------------------------------------------
    manifest_path.write_text(
        yaml.dump(manifest_data, default_flow_style=False, allow_unicode=True),
        encoding="utf-8",
    )

    # -----------------------------------------------------------------------
    # Flip released: true on source YAML.
    # -----------------------------------------------------------------------
    try:
        raw_source = source_path.read_text(encoding="utf-8")
        source_loaded = yaml.safe_load(raw_source) or {}
    except Exception as e:
        print(f"ERROR: could not read source YAML {source_path}: {e}", file=sys.stderr)
        return 1

    source_loaded["released"] = True
    source_path.write_text(
        yaml.dump(source_loaded, default_flow_style=False, allow_unicode=True),
        encoding="utf-8",
    )

    # -----------------------------------------------------------------------
    # Run validators to confirm both files load cleanly.
    # -----------------------------------------------------------------------
    validate_result = subprocess.run(
        [sys.executable, "-m", "vcfcf_packaging", "validate"],
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if validate_result.returncode != 0:
        print(
            f"ERROR: validation failed after writing release manifest.\n"
            f"stdout:\n{validate_result.stdout}\n"
            f"stderr:\n{validate_result.stderr}",
            file=sys.stderr,
        )
        return 1

    # -----------------------------------------------------------------------
    # Commit (unless --no-commit).
    # -----------------------------------------------------------------------
    commit_sha = None
    no_commit = getattr(args, "no_commit", False)
    if not no_commit:
        # Stage the two files.
        r = subprocess.run(
            ["git", "add", str(manifest_path), str(source_path)],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        if r.returncode != 0:
            print(f"ERROR: git add failed: {r.stderr.strip()}", file=sys.stderr)
            return 1

        commit_msg = f"release: {slug} {version}"
        r = subprocess.run(
            ["git", "commit", "-m", commit_msg],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        if r.returncode != 0:
            if "nothing to commit" in r.stdout + r.stderr:
                pass  # Already committed, that's fine.
            else:
                print(f"ERROR: git commit failed: {r.stdout.strip()} {r.stderr.strip()}", file=sys.stderr)
                return 1
        else:
            # Grab the new HEAD SHA.
            r2 = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                cwd=str(repo_root),
            )
            commit_sha = r2.stdout.strip() if r2.returncode == 0 else None

    # -----------------------------------------------------------------------
    # Summary.
    # -----------------------------------------------------------------------
    print(f"release manifest : {manifest_path.relative_to(repo_root)}")
    print(f"source flagged   : {source_rel}  (released: true)")
    print(f"version          : {version}")
    if deprecates_paths:
        print(f"deprecates       : {', '.join(deprecates_paths)}")
    if commit_sha:
        print(f"commit           : {commit_sha}")
    elif no_commit:
        print("commit           : skipped (--no-commit)")

    return 0


def cmd_bundle(args) -> int:
    """Interactive bundle composer, produces bundles/<slug>.yaml."""
    from .composer import compose_bundle

    slug = getattr(args, "name", None) or None
    dry_run = getattr(args, "dry_run", False)
    force = getattr(args, "force", False)

    return compose_bundle(
        slug=slug,
        dry_run=dry_run,
        force=force,
    )


def cmd_publish(args) -> int:
    """Run the publish orchestrator."""
    from .publish import publish, PublishError, PublishResult

    factory_repo = Path.cwd().resolve()

    dist_repo_arg = getattr(args, "dist_repo", None)
    if dist_repo_arg:
        dist_repo = Path(dist_repo_arg).resolve()
    else:
        dist_repo = (factory_repo / ".." / "vcf-content-factory-bundles").resolve()

    dry_run = getattr(args, "dry_run", False)
    force = getattr(args, "force", False)
    no_push = getattr(args, "no_push", False)
    push_direct = getattr(args, "push", False)   # --push flag: direct push to main
    auto_merge = getattr(args, "auto_merge", False)

    # --push and --auto-merge are mutually exclusive.
    if push_direct and auto_merge:
        print("ERROR: --push and --auto-merge are mutually exclusive.", file=sys.stderr)
        return 1

    # use_pr=True unless --push was explicitly requested.
    use_pr = not push_direct

    try:
        result = publish(
            factory_repo=factory_repo,
            dist_repo=dist_repo,
            dry_run=dry_run,
            force=force,
            no_push=no_push,
            use_pr=use_pr,
            auto_merge=auto_merge,
            skip_audit=getattr(args, "skip_audit", False),
        )
    except PublishError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1

    # Print human-readable summary.
    prefix = "[DRY RUN] " if dry_run else ""
    print(f"{prefix}Publish complete.")
    print(f"  built   : {len(result.built)}")
    for p in result.built:
        print(f"    {p}")
    print(f"  skipped : {len(result.skipped)}")
    for p in result.skipped:
        print(f"    {p}")
    print(f"  retired : {len(result.retired)}")
    for p in result.retired:
        print(f"    {p}")
    if result.readme_path:
        print(f"  readme  : {result.readme_path}")
    if result.commit_sha:
        print(f"  commit  : {result.commit_sha}")
    else:
        print(f"  commit  : {'none (dry-run)' if dry_run else 'none (nothing changed)'}")
    print(f"  pushed  : {result.pushed}")
    if result.release_branch:
        print(f"  branch  : {result.release_branch}")
    if result.pr_url:
        print(f"  pr      : {result.pr_url}")

    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="vcfcf_packaging")
    sub = p.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser(
        "build",
        help=(
            "build manifests into distributable zips. "
            "bundles/releases/*.yaml -> dist/<subdir>/<slug>.zip (routed, matches /publish). "
            "bundles/*.yaml  -> dist/<slug>.zip (flat)."
        ),
    )
    pb.add_argument("manifests", nargs="*",
                    help="path(s) to bundle or release manifest YAML files")
    pb.add_argument("--all", action="store_true",
                    help=f"build all bundle manifests in {DEFAULT_BUNDLES_DIR}/")
    _dep_group = pb.add_mutually_exclusive_group()
    _dep_group.add_argument(
        "--strict-deps", action="store_true",
        help="fail build if any defaultMonitored=false metric is not declared in manifest",
    )
    _dep_group.add_argument(
        "--lax-deps", action="store_true",
        help="log defaultMonitored=false metrics but do not fail or auto-add",
    )
    pb.add_argument(
        "--no-live-describe", action="store_true",
        help="use describe cache only; do not refresh against live instance",
    )
    pb.add_argument(
        "--skip-audit", action="store_true",
        help="skip dependency audit entirely; metric references are NOT validated. "
             "Use only when describe cache cannot be refreshed and content is known correct.",
    )
    pb.set_defaults(func=cmd_build)

    pur = sub.add_parser(
        "update-readme",
        help="regenerate AUTO:START/END sections in a distribution repo README.md",
    )
    pur.add_argument(
        "readme_path",
        help="path to the README.md file to update",
    )
    pur.add_argument(
        "--repo-root",
        default=None,
        help="path to the factory repo root (default: auto-detected from package location)",
    )
    pur.set_defaults(func=cmd_update_readme)

    pbd = sub.add_parser(
        "build-discrete",
        help="build a self-contained discrete artifact zip for a single released content item",
    )
    pbd.add_argument(
        "content_type",
        choices=["supermetric", "dashboard", "view", "report", "alert", "customgroup"],
        help="type of content item to package",
    )
    pbd.add_argument(
        "item_name",
        help="exact name of the content item (the 'name:' field in its YAML)",
    )
    pbd.add_argument(
        "--output-dir",
        default="dist/discrete",
        help="output directory for the built zip (default: dist/discrete)",
    )
    _bd_dep_group = pbd.add_mutually_exclusive_group()
    _bd_dep_group.add_argument(
        "--strict-deps", action="store_true",
        help="fail build if any defaultMonitored=false metric is not declared",
    )
    _bd_dep_group.add_argument(
        "--lax-deps", action="store_true",
        help="log defaultMonitored=false metrics but do not fail or auto-add",
    )
    pbd.add_argument(
        "--no-live-describe", action="store_true",
        help="use describe cache only; do not refresh against a live instance. "
             "By default (this flag unset) build-discrete behaves like 'build': "
             "if VCFOPS_HOST/USER/PASSWORD are set it contacts the configured "
             "instance and MERGES its describe surface into the tracked "
             "knowledge/context/adapter_describe_cache/<ak>/<rk>.json cache "
             "files for every adapter/resource kind pair this item references "
             "(live keys added/updated, keys the instance does not report are "
             "retained; see refresh-describe --prune). "
             "That means build output (which metrics get auto-added to "
             "builtin_metric_enables, or whether --strict-deps fails) can "
             "change between runs with no code change, if the live describe "
             "surface changed. Pass this flag for a fully offline, "
             "repo-state-preserving build.",
    )
    pbd.add_argument(
        "--skip-audit", action="store_true",
        help="skip dependency audit entirely; metric references are NOT validated. "
             "Use only when describe cache cannot be refreshed and content is known correct.",
    )
    pbd.set_defaults(func=cmd_build_discrete)

    pv = sub.add_parser("validate", help="validate bundle manifest(s) and release manifests")
    pv.add_argument("manifests", nargs="*",
                    help="path(s) to bundle manifest YAML files; "
                         "omit to auto-scan bundles/ and bundles/releases/")
    pv.set_defaults(func=cmd_validate)

    pl = sub.add_parser("list", help="list available bundle manifests")
    pl.set_defaults(func=cmd_list)

    prd = sub.add_parser(
        "refresh-describe",
        help="refresh adapter describe-surface cache from live VCF Ops instance",
    )
    prd.add_argument(
        "--kind",
        action="append",
        metavar="ADAPTER:RESOURCE",
        help="refresh a specific adapter/resource-kind pair (repeatable); "
             "default: refresh all cached pairs",
    )
    prd.add_argument(
        "--profile",
        metavar="NAME",
        default=None,
        help=("credential profile to use (prod or devel; any further profile is named "
              "from its VCFOPS_<NAME>_* prefix, lowercased, e.g. devel_9_1; default: 'prod')"),
    )
    prd.add_argument(
        "--prune",
        action="store_true",
        help="remove cached keys the live instance does not report. Default "
             "is merge: live keys are added/updated, keys absent from the "
             "live response are retained and listed in a WARN, so a cache "
             "file grounded on more than one platform release keeps the "
             "other release's keys (issue #143). --prune re-grounds the "
             "file on this one instance.",
    )
    prd.set_defaults(func=cmd_refresh_describe)

    pa = sub.add_parser(
        "analyze",
        help="analyze a staged bundle directory for metric dependencies",
    )
    pa.add_argument(
        "bundle_dir",
        help="path to a staged bundle directory (containing content/ subdirectory)",
    )
    pa.add_argument(
        "--no-live-describe", action="store_true",
        help="use describe cache only; do not refresh against live instance",
    )
    pa.add_argument(
        "--profile",
        metavar="NAME",
        default=None,
        help=("credential profile to use (prod or devel; any further profile is named "
              "from its VCFOPS_<NAME>_* prefix, lowercased, e.g. devel_9_1; default: 'prod')"),
    )
    pa.set_defaults(func=cmd_analyze)

    pcs = sub.add_parser(
        "check-staleness",
        help="check whether a distribution zip's template version matches current",
    )
    pcs.add_argument(
        "zip_path",
        help="path to a distribution zip file built by vcfcf_packaging",
    )
    pcs.set_defaults(func=cmd_check_staleness)

    ps = sub.add_parser(
        "sync",
        help="sync bundle content to a VCF Ops instance, or uninstall it",
    )
    ps.add_argument(
        "manifests",
        nargs="*",
        metavar="MANIFEST",
        help="path to a bundle manifest YAML file",
    )
    ps.add_argument(
        "--all",
        action="store_true",
        help=f"sync all manifests in {DEFAULT_BUNDLES_DIR}/ where sync != false",
    )
    ps.add_argument(
        "--uninstall",
        action="store_true",
        help="uninstall (delete) the bundle's content from the instance. Kept, "
             "named and counted: an item another sync-enabled bundle or "
             "third_party project lists; a super metric, view or dashboard whose "
             "instance id is not the YAML's; a name-only item (symptom, alert, "
             "custom group) that cannot be proved the bundle's; a third-party "
             "bundle's recommendation under a VCF Operations stock key; "
             "one the instance refuses as in use; reports (no delete API). Exit 0 "
             "every listed item is now absent, 3 something listed is still there, "
             "2 a failure, 1 nothing deleted. A release manifest protects nothing: "
             "content installed from a release zip that ships this bundle or its "
             "files is removed too (a NOTE names each such release). Views and "
             "custom groups are not checked for use by content outside bundles "
             "(the distribution installers' uninstall does check): a dashboard "
             "of your own that uses a bundle view loses it",
    )
    ps.add_argument(
        "--force",
        action="store_true",
        help="with --uninstall: skip the cross-bundle sharing check, and delete by "
             "name an item whose ownership cannot be proved (an id-less YAML, a "
             "third-party bundle's symptom, alert or custom group, or its "
             "recommendation under a stock key). "
             "Never deletes a super metric, view or dashboard whose instance id is "
             "not the YAML's, nor a factory bundle's unprefixed name-only item",
    )
    ps.add_argument(
        "--profile",
        metavar="NAME",
        default=None,
        help=("credential profile to use (prod or devel; any further profile is named "
              "from its VCFOPS_<NAME>_* prefix, lowercased, e.g. devel_9_1; "
              "default: 'devel' for sync/uninstall)"),
    )
    ps.set_defaults(func=cmd_sync)

    # -----------------------------------------------------------------------
    # release <type> <name>
    # -----------------------------------------------------------------------
    pr = sub.add_parser(
        "release",
        help="materialize a release manifest and flip the source's released flag",
    )
    pr.add_argument(
        "content_type",
        metavar="type",
        help=(
            "content type: dashboard, view, supermetric, customgroup, report, bundle, "
            "managementpack, sdk-adapter. "
            "(symptoms and alerts are not supported in v1)"
        ),
    )
    pr.add_argument(
        "name",
        help=(
            "the slug (filename stem), display name, or path to the source YAML. "
            "Examples: demand_driven_capacity_v2 | "
            "\"[VCF CF] Demand-Driven Capacity Planning v2\" | "
            "dashboards/demand_driven_capacity_v2.yaml"
        ),
    )
    pr.add_argument(
        "--version",
        default=None,
        metavar="X.Y",
        help=(
            "release version (major.minor format, e.g. 1.0). "
            "If omitted, auto-bumps minor from existing manifest, or defaults to 1.0."
        ),
    )
    pr.add_argument(
        "--notes",
        default=None,
        metavar="FILE",
        help="path to a markdown file whose contents become the release_notes field",
    )
    pr.add_argument(
        "--deprecates",
        action="append",
        default=None,
        metavar="SLUG",
        help=(
            "slug of a prior release manifest to mark deprecated (repeatable). "
            "Each slug must match an existing bundles/releases/<slug>.yaml file."
        ),
    )
    pr.add_argument(
        "--slug",
        default=None,
        metavar="SLUG",
        help=(
            "explicit release manifest slug (overrides the default "
            "<content-stem>-<type> naming convention). "
            "Use for grandfathering existing names or one-off overrides."
        ),
    )
    pr.add_argument(
        "--no-commit",
        action="store_true",
        help="stage files but do not commit (default is to commit)",
    )
    pr.set_defaults(func=cmd_release)

    # -----------------------------------------------------------------------
    # bundle <name>
    # -----------------------------------------------------------------------
    pbun = sub.add_parser(
        "bundle",
        help="interactive bundle composer, walks you through picking components and writes bundles/<name>.yaml",
    )
    pbun.add_argument(
        "name",
        nargs="?",
        default=None,
        help="bundle slug (kebab-case filename stem, e.g. 'my-bundle'). Prompts if omitted.",
    )
    pbun.add_argument(
        "--dry-run",
        action="store_true",
        help="print proposed YAML to stdout without writing to disk",
    )
    pbun.add_argument(
        "--force",
        action="store_true",
        help="overwrite existing bundles/<name>.yaml if it already exists",
    )
    pbun.set_defaults(func=cmd_bundle)

    # -----------------------------------------------------------------------
    # defect-gate [--pak <name> | --all | <type> <name>]
    # -----------------------------------------------------------------------
    pdg = sub.add_parser(
        "defect-gate",
        help=(
            "check knowledge/context/defects.md for open blocking defects. "
            "Exit 0 = clean; exit 2 = blocked; exit 1 = malformed registry.\n"
            "Usage forms:\n"
            "  defect-gate --pak <name>       check a managed pak\n"
            "  defect-gate --all              check every artifact\n"
            "  defect-gate <type> <name>      check a content item by type and slug"
        ),
    )
    pdg.add_argument(
        "--pak",
        metavar="NAME",
        default=None,
        help="check a managed pak by name (e.g. synology, unifi, compliance)",
    )
    pdg.add_argument(
        "--all",
        action="store_true",
        default=False,
        help="list every open blocking defect across all artifacts",
    )
    pdg.add_argument(
        "content_type",
        nargs="?",
        default=None,
        metavar="type",
        help="content type for item check (e.g. dashboard, view)",
    )
    pdg.add_argument(
        "item_name",
        nargs="?",
        default=None,
        metavar="name",
        help="slug (filename stem) of the content item",
    )
    pdg.set_defaults(func=cmd_defect_gate)

    # -----------------------------------------------------------------------
    # vendor-defect-gate (--out PATH | --check PATH [PATH ...])
    # -----------------------------------------------------------------------
    pvdg = sub.add_parser(
        "vendor-defect-gate",
        help=(
            "write or check the ci/defect_gate.py a pak repo vendors, generated "
            "from vcfcf_packaging/defects.py with a checksum header (#226)"
        ),
    )
    _vdg_mode = pvdg.add_mutually_exclusive_group(required=True)
    _vdg_mode.add_argument(
        "--out",
        metavar="PATH",
        default=None,
        help="write the generated copy to PATH (e.g. <pak>/ci/defect_gate.py)",
    )
    _vdg_mode.add_argument(
        "--check",
        metavar="PATH",
        nargs="*",
        default=None,
        help=(
            "exit 1 unless every PATH is exactly what this checkout generates; "
            "with no PATH, check the live managed paks' clones and the "
            "sdk-template clone"
        ),
    )
    pvdg.set_defaults(func=cmd_vendor_defect_gate)

    # -----------------------------------------------------------------------
    # stock-id-check PATH ... / stock-id-baseline ... (#345)
    # -----------------------------------------------------------------------
    from .stock_ids import add_parsers as _add_stock_id_parsers
    _add_stock_id_parsers(sub)

    # -----------------------------------------------------------------------
    # publish
    # -----------------------------------------------------------------------
    ppub = sub.add_parser(
        "publish",
        help="build all released items and publish to the distribution repo via PR (default) or direct push",
    )
    ppub.add_argument(
        "--dry-run",
        action="store_true",
        help="show what would be built/published without writing anything",
    )
    ppub.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing zip at the same release name but different version",
    )
    ppub.add_argument(
        "--skip-audit",
        action="store_true",
        help="skip dependency audit entirely; metric references are NOT validated. "
             "Use only when describe cache cannot be refreshed and content is known correct.",
    )
    ppub.add_argument(
        "--no-push",
        action="store_true",
        help=(
            "build and commit to a release branch locally but do not push "
            "and do not open a PR (lets you inspect the branch before publishing)"
        ),
    )

    # PR-mode flags (--pr / --push are mutually exclusive).
    _pr_group = ppub.add_mutually_exclusive_group()
    _pr_group.add_argument(
        "--pr",
        action="store_true",
        default=False,
        dest="pr",
        help=(
            "open a PR against the dist repo's main branch (default behaviour; "
            "this flag is a no-op provided for explicitness)"
        ),
    )
    _pr_group.add_argument(
        "--push",
        action="store_true",
        default=False,
        dest="push",
        help=(
            "direct push to main (legacy/owner fast-path). "
            "Skips PR creation. Mutually exclusive with --pr and --auto-merge."
        ),
    )

    ppub.add_argument(
        "--auto-merge",
        action="store_true",
        dest="auto_merge",
        help=(
            "after opening the PR, immediately enable auto-merge "
            "(gh pr merge --auto --merge). "
            "Implies PR mode. Mutually exclusive with --push."
        ),
    )
    ppub.add_argument(
        "--dist-repo",
        default=None,
        metavar="PATH",
        help=(
            "path to the distribution repo root "
            "(default: ../vcf-content-factory-bundles/ relative to factory repo)"
        ),
    )
    ppub.set_defaults(func=cmd_publish)

    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
