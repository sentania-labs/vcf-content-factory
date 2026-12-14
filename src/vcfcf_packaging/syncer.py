"""Bundle sync orchestrator for vcfcf_packaging.

This module drives the sync/uninstall workflow:
1. Load the bundle manifest.
2. Authenticate once (single session from env vars).
3. Discover available handlers (one pass, cached for the run).
   Before any handler runs, every @supermetric:"<name>" in the bundle's
   super metrics must resolve (bundle, then target); a missing referent is
   named and nothing is imported (issue #154).
4. For each content type in sync_order (or reverse for uninstall):
   - If the bundle has YAML paths for that type AND a handler is available:
     call handler.sync() / handler.delete().
   - If no handler is available for a type that has entries: WARN and skip.
5. WARN for manifest content sync never installs (builtin_metric_enables,
   recommendations in a bundle with no alerts, unknown keys that list
   entries), so nothing a manifest declares is dropped silently. A bundle's
   recommendations install with its alerts: the alerts handler imports them
   first and attaches them (issue #346).

Exit code contract:
    0, all items OK (or no items to process)
    1, fatal (auth failure, bundle load error)
    2, partial failure (at least one item failed; others may have succeeded)
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

from .handler import ContentHandler, DeleteResult, ItemResult, SyncResult, discover_handlers
from .stock_ids import import_allowlist
from .loader import Bundle, BundleValidationError, load_bundle, load_all_bundles
from .navigation import print_navigation_prerequisites


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _print_ok(msg: str) -> None:
    print(f"  OK    {msg}")


def _print_warn(msg: str) -> None:
    print(f"  WARN  {msg}")


def _print_fail(msg: str) -> None:
    print(f"  FAIL  {msg}", file=sys.stderr)


#: Content types bundle sync installs, in manifest-key form.  Each is a
#: Bundle attribute of the same name and has a handler (``vcfcf_*/handler.py``).
#: Reports were missing here, so a bundle's reports were silently never
#: synced (#232).
SYNC_CONTENT_TYPES = ("supermetrics", "customgroups", "views", "dashboards",
                      "symptoms", "alerts", "reports")

#: Manifest content the loader reads but bundle sync does not install.
#: Named with the reason so a sync never drops them silently (#232).
UNSYNCED_CONTENT_TYPES = {
    "recommendations": "bundle sync installs recommendations with the bundle's "
                       "alerts, and this bundle has none",
    "builtin_metric_enables": "bundle sync does not enable built-in metrics",
}

#: Every top-level manifest key the bundle loader reads.  A key outside this
#: set (``managementpacks:``, a typo such as ``report:``) is ignored by the
#: loader; sync warns when one lists entries (#232).
KNOWN_MANIFEST_KEYS = frozenset({
    "name", "description", "sync", "author", "license", "source",
    "factory_native", "display_name", "design", "released", "version",
    "stock_id_allowlist",  # not content: the stock-id guard's escape hatch (#345)
    *SYNC_CONTENT_TYPES, *UNSYNCED_CONTENT_TYPES,
})


def _get_yaml_paths_for_type(bundle: Bundle, content_type: str) -> List[str]:
    """Return the list of absolute YAML path strings for a content type.

    Every type reads ``source_path`` off the loaded objects on the Bundle.
    (Symptoms and alerts once read ``bundle.symptom_paths`` /
    ``bundle.alert_paths``, which the Bundle model never had, so every sync
    raised AttributeError before doing anything: #196.)
    """
    if content_type not in SYNC_CONTENT_TYPES:
        return []
    items = getattr(bundle, content_type, None) or []
    return [str(obj.source_path) for obj in items if obj.source_path]


def _unsynced_manifest_content(bundle: Bundle, bundle_path: str | Path) -> List[str]:
    """Describe manifest content that bundle sync will not install.

    Covers types the loader reads but sync has no handler for
    (:data:`UNSYNCED_CONTENT_TYPES`) and top-level keys the loader does not
    read at all whose value lists entries.  An empty list (``managementpacks:
    []``) drops nothing and is not reported.  An unreadable manifest yields
    nothing here; load_bundle has already reported it.
    """
    msgs: List[str] = []
    for key, reason in UNSYNCED_CONTENT_TYPES.items():
        if key == "recommendations" and getattr(bundle, "alerts", None):
            continue  # installed by the alerts handler (issue #346)
        n = len(getattr(bundle, key, None) or [])
        if n:
            msgs.append(f"'{key}': {n} entr{'y' if n == 1 else 'ies'} NOT installed ({reason})")
    try:
        import yaml
        raw = yaml.safe_load(Path(bundle_path).read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return msgs
    if not isinstance(raw, dict):
        return msgs
    for key in sorted(str(k) for k in raw):
        if key in KNOWN_MANIFEST_KEYS:
            continue
        val = raw.get(key)
        if isinstance(val, (list, dict)) and val:
            msgs.append(
                f"'{key}': unknown manifest key with {len(val)} entr"
                f"{'y' if len(val) == 1 else 'ies'}, NOT installed (bundle sync "
                f"handles {', '.join(SYNC_CONTENT_TYPES)})"
            )
    return msgs


def _get_names_for_type(bundle: Bundle, content_type: str) -> List[str]:
    """Return display names for all content items of a type in the bundle."""
    mapping = {
        "supermetrics": [sm.name for sm in bundle.supermetrics],
        "customgroups": [cg.name for cg in bundle.customgroups],
        "views": [v.name for v in bundle.views],
        "dashboards": [d.name for d in bundle.dashboards],
        "reports": [r.name for r in bundle.reports],
        # symptoms/alerts: names not available without the package loader;
        # the handler is responsible for resolving them from the YAML files.
        "symptoms": [],
        "alerts": [],
    }
    return mapping.get(content_type, [])


def _check_cross_bundle_sharing(
    bundle: Bundle,
    content_type: str,
    all_bundles: List[Bundle],
) -> List[str]:
    """Return YAML path strings that are shared with other sync-enabled bundles.

    Used during uninstall to warn before deleting content referenced in
    multiple bundles.  Only checks other bundles where sync_enabled=True.
    """
    our_paths = set(_get_yaml_paths_for_type(bundle, content_type))
    if not our_paths:
        return []
    shared: List[str] = []
    for other in all_bundles:
        if other is bundle:
            continue
        if not other.sync_enabled:
            continue
        other_paths = set(_get_yaml_paths_for_type(other, content_type))
        shared.extend(str(p) for p in our_paths & other_paths)
    return shared


def _authenticate():
    """Authenticate using env vars and return a VCFOpsClient.

    Raises SystemExit(1) on failure.
    """
    try:
        from vcfcf_supermetrics.client import VCFOpsClient, VCFOpsError
        client = VCFOpsClient.from_env()
        client.authenticate()
        return client
    except Exception as exc:  # noqa: BLE001
        print(f"FATAL: authentication failed: {exc}", file=sys.stderr)
        sys.exit(1)


def _check_sm_referents_before_import(bundle: Bundle, session) -> int:
    """Resolve every ``@supermetric:"<name>"`` in the bundle's super metrics
    before any handler imports anything (issue #154).

    Each referent must be in the bundle or on the target, the same order the
    SM push resolver uses; the views and dashboards that use those SMs import
    after them, so a missing referent stops the whole bundle.  Returns 1 and
    prints a FAIL line per problem, naming referrer and referent; 0 when
    every referent resolves.  Read-only: ``find_by_name`` lookups only.
    """
    sms = list(getattr(bundle, "supermetrics", None) or [])
    if not sms:
        return 0
    from vcfcf_common.dep_walker import check_sm_referents
    from vcfcf_core.supermetrics.crossref import (
        SuperMetricCrossRefError,
        sm_name_to_uuid_map,
    )

    try:
        name_map = sm_name_to_uuid_map(sms)
    except SuperMetricCrossRefError as exc:
        _print_fail(f"supermetrics: {exc}")
        _print_fail("bundle sync aborted before import; nothing was imported")
        return 1
    walk = check_sm_referents(session, sms, sm_name_map=name_map)
    if walk.ok:
        return 0
    for level, msg in walk.messages:
        if level == "ERROR":
            _print_fail(msg)
    _print_fail(
        "bundle sync aborted before import: unresolved super metric "
        "reference(s); nothing was imported"
    )
    return 1


# ---------------------------------------------------------------------------
# Sync one bundle
# ---------------------------------------------------------------------------

def _refuse_unimportable_widgets(bundle, session) -> bool:
    """True (after printing why) when the instance's version cannot import a
    widget type one of the bundle's dashboards uses (issue #199). Checked
    before anything of the bundle is imported: on 8.18.7 and 9.0.x one such
    dashboard loses every dashboard in the import while the task reports
    FINISHED."""
    dashboards = list(getattr(bundle, "dashboards", None) or [])
    if not dashboards:
        return False
    from vcfcf_dashboards.client import plan_dashboard_import
    # A dashboard with section_fallback: omit is checked as the dashboards
    # handler will import it (without its Sections below the floor); the
    # handler, which imports, says each omission, so it is said once.
    _planned, refusal, notes = plan_dashboard_import(
        session, dashboards, omission_notes=False)
    for note in notes:
        _print_warn(note)
    if refusal:
        print(f"FATAL: {refusal}", file=sys.stderr)
        return True
    return False


def _refuse_unimportable_reports(bundle, session) -> bool:
    """True (after printing why) when the instance's version refuses a
    report feature one of the bundle's reports keeps (CoverPage font_color
    on 8.18.7; ``vcfcf_reports.client.plan_report_import``). Checked before
    anything of the bundle is imported, as for widget types; a report that
    sets ``feature_fallback`` is checked as the reports handler will import
    it, and the handler, which imports, says each omission."""
    reports = list(getattr(bundle, "reports", None) or [])
    if not reports:
        return False
    from vcfcf_reports.client import plan_report_import
    _planned, refusal, notes = plan_report_import(session, reports, omission_notes=False)
    for note in notes:
        _print_warn(note)
    if refusal:
        print(f"FATAL: {refusal}", file=sys.stderr)
        return True
    return False


def sync_bundle(
    bundle_path: str | Path,
    handlers: Optional[List[ContentHandler]] = None,
    session=None,
) -> int:
    """Sync a single bundle.

    Args:
        bundle_path: Path to a bundles/*.yaml manifest.
        handlers: Pre-discovered handlers list (or None to discover now).
        session: Pre-authenticated VCFOpsClient (or None to authenticate now).

    Returns:
        0 on full success, 2 on partial failure, 1 on fatal.
    """
    try:
        bundle = load_bundle(bundle_path)
        # load_bundle already enforced carry-or-fail for named targets;
        # external (dashboard_id) targets are prerequisites, said aloud.
        print_navigation_prerequisites(bundle, str(bundle_path))
    except BundleValidationError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 1

    if handlers is None:
        handlers = discover_handlers()

    if session is None:
        session = _authenticate()

    handlers_by_type = {h.content_type: h for h in handlers}

    print(f"\nSyncing bundle: {bundle.name}")
    if bundle.description:
        first_line = bundle.description.splitlines()[0]
        print(f"  {first_line}")

    if _check_sm_referents_before_import(bundle, session):
        return 1
    if _refuse_unimportable_widgets(bundle, session):
        return 1
    if _refuse_unimportable_reports(bundle, session):
        return 1
    # Symptoms and alerts sync by name: warn on a stock name (#345 W8).
    from .stock_ids import warn_bundle_stock_names
    warn_bundle_stock_names(bundle)

    any_failure = False
    # Warn/skip counts per content type, for the end-of-run trailer. The
    # per-item warn lines print inline among the OK lines and scroll
    # away on a bundle with a dozen views, so a run that changed nothing
    # could end on a success exit code with no summary anywhere.
    warn_counts: Dict[str, int] = {}

    for handler in handlers:
        content_type = handler.content_type
        yaml_paths = _get_yaml_paths_for_type(bundle, content_type)
        if not yaml_paths:
            continue  # this bundle has no content of this type

        print(f"\n  [{content_type}] syncing {len(yaml_paths)} item(s)...")
        try:
            # A handler that can take the objects load_bundle already built
            # gets them, so it syncs with the bundle's own context
            # (factory_native prefix rule, resolved references) instead of
            # reloading the files with factory defaults (#232 review W4).
            # Every content import it makes is owned by this bundle: only
            # this manifest's stock_id_allowlist applies to it (#345).
            sync_loaded = getattr(handler, "sync_loaded", None)
            with import_allowlist(str(getattr(bundle, "source_path", None) or bundle_path),
                                  getattr(bundle, "stock_id_allowlist", None) or []):
                if callable(sync_loaded):
                    # The alerts handler installs the bundle's
                    # recommendations before the alerts that attach them.
                    extra = ({"recommendations": list(getattr(bundle, "recommendations", None) or [])}
                             if content_type == "alerts" else {})
                    result = sync_loaded(
                        list(getattr(bundle, content_type, None) or []), yaml_paths, session,
                        **extra,
                    )
                else:
                    result = handler.sync(yaml_paths, session)
        except Exception as exc:  # noqa: BLE001
            _print_fail(f"{content_type}: unexpected error: {exc}")
            any_failure = True
            continue

        for item in result.items:
            if item.status == "ok":
                _print_ok(item.name)
            elif item.status in ("skipped", "warn"):
                msg = f": {item.message}" if item.message else ""
                _print_warn(f"{item.name}{msg}")
                warn_counts[content_type] = warn_counts.get(content_type, 0) + 1
            else:
                msg = f": {item.message}" if item.message else ""
                _print_fail(f"{item.name}{msg}")
                any_failure = True

    # Warn about content types the bundle has entries for but no handler covers
    all_known_types = {h.content_type for h in handlers}
    for content_type in SYNC_CONTENT_TYPES:
        if content_type in all_known_types:
            continue
        yaml_paths = _get_yaml_paths_for_type(bundle, content_type)
        if yaml_paths:
            _print_warn(
                f"no handler for '{content_type}' ({len(yaml_paths)} file(s) skipped)"
            )
            warn_counts[content_type] = warn_counts.get(content_type, 0) + len(yaml_paths)

    # Manifest content sync does not install at all: say so (#232).
    for msg in _unsynced_manifest_content(bundle, bundle_path):
        _print_warn(f"manifest {msg}")
        warn_counts["not-synced"] = warn_counts.get("not-synced", 0) + 1

    if warn_counts:
        detail = ", ".join(
            f"{n} {ct}" for ct, n in sorted(warn_counts.items())
        )
        _print_warn(
            f"{sum(warn_counts.values())} item(s) need attention ({detail}); "
            f"see the WARN lines above before treating this sync as applied"
        )

    return 2 if any_failure else 0


# ---------------------------------------------------------------------------
# Sync all bundles
# ---------------------------------------------------------------------------

def sync_all_bundles(bundles_dir: str | Path = "bundles") -> int:
    """Sync all bundles in a directory where sync_enabled=True.

    Authenticates once and reuses the session across all bundles.

    Returns:
        0 on full success, 2 on any partial failures, 1 on fatal.
    """
    try:
        bundles = load_all_bundles(bundles_dir)
    except BundleValidationError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 1

    active = [b for b in bundles if b.sync_enabled]
    skipped = [b for b in bundles if not b.sync_enabled]

    if not active:
        print("No bundles to sync (all have sync: false or directory is empty).")
        return 0

    print(f"Found {len(active)} bundle(s) to sync"
          + (f", {len(skipped)} skipped (sync: false)" if skipped else "") + ".")
    for b in skipped:
        print(f"  SKIP  {b.name} (sync: false)")

    handlers = discover_handlers()
    session = _authenticate()

    overall_rc = 0
    for bundle in active:
        rc = sync_bundle(bundle.source_path, handlers=handlers, session=session)
        if rc > overall_rc:
            overall_rc = rc

    return overall_rc


# ---------------------------------------------------------------------------
# Uninstall one bundle
# ---------------------------------------------------------------------------

def uninstall_bundle(
    bundle_path: str | Path,
    force: bool = False,
    handlers: Optional[List[ContentHandler]] = None,
    session=None,
    all_bundles: Optional[List[Bundle]] = None,
) -> int:
    """Uninstall a single bundle (reverse sync_order).

    Args:
        bundle_path: Path to a bundles/*.yaml manifest.
        force: When True, skip cross-bundle sharing check and pass force=True
               to each handler's delete().
        handlers: Pre-discovered handlers (or None to discover now).
        session: Pre-authenticated VCFOpsClient (or None to authenticate now).
        all_bundles: All known bundles for cross-bundle sharing check.
            When None and force=False, sharing check is skipped.

    Returns:
        0 on full success, 2 on partial failure, 1 on fatal.
    """
    try:
        bundle = load_bundle(bundle_path)
    except BundleValidationError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 1

    if handlers is None:
        handlers = discover_handlers()

    if session is None:
        session = _authenticate()

    # Reverse sync order for uninstall
    handlers_in_unsync_order = sorted(handlers, key=lambda h: h.sync_order, reverse=True)

    print(f"\nUninstalling bundle: {bundle.name}")
    if force:
        print("  (--force: skipping cross-bundle sharing checks)")

    # Print what will be removed
    for content_type in ("reports", "alerts", "symptoms", "dashboards", "views",
                         "customgroups", "supermetrics"):
        names = _get_names_for_type(bundle, content_type)
        if names:
            print(f"  {content_type}: {', '.join(names)}")

    any_failure = False

    for handler in handlers_in_unsync_order:
        content_type = handler.content_type
        yaml_paths = _get_yaml_paths_for_type(bundle, content_type)
        if not yaml_paths:
            continue

        # Cross-bundle sharing check (skip if --force or no all_bundles provided)
        if not force and all_bundles:
            shared = _check_cross_bundle_sharing(bundle, content_type, all_bundles)
            if shared:
                _print_warn(
                    f"{content_type}: {len(shared)} file(s) shared with other "
                    f"sync-enabled bundle(s), skipping deletion. "
                    f"Use --force to override."
                )
                continue

        # For symptoms/alerts the handler resolves names from the YAML paths.
        # For the four core types we can pass display names instead.
        names = _get_names_for_type(bundle, content_type)
        if not names:
            # For types where we can't resolve names (symptoms/alerts without
            # their packages), pass yaml_paths as "names", the handler
            # is responsible for resolving.
            names = yaml_paths

        print(f"\n  [{content_type}] deleting {len(names)} item(s)...")
        # The alerts handler deletes the bundle's recommendations after the
        # alerts that used them (issue #346).
        extra = ({"recommendations": list(getattr(bundle, "recommendations", None) or [])}
                 if content_type == "alerts" else {})
        try:
            result = handler.delete(names, session, force=force, **extra)
        except Exception as exc:  # noqa: BLE001
            _print_fail(f"{content_type}: unexpected error: {exc}")
            any_failure = True
            continue

        for item in result.items:
            if item.status == "ok":
                _print_ok(item.name)
            elif item.status in ("skipped", "warn"):
                msg = f": {item.message}" if item.message else ""
                _print_warn(f"{item.name}{msg}")
            else:
                msg = f": {item.message}" if item.message else ""
                _print_fail(f"{item.name}{msg}")
                any_failure = True

    return 2 if any_failure else 0
