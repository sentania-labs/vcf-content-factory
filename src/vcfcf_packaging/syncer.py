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
    3, uninstall only: nothing failed, but at least one listed item is still
       on the instance: kept as shared with another sync-enabled bundle, kept
       as not this bundle's copy (id mismatch, unprovable ownership), refused
       by the instance as in use, or of a type uninstall cannot delete
       (reports). Each is named with its reason and counted in the summary;
       NOTHING REMOVED leads the last line when nothing was removed. Exit 0
       on uninstall means every listed item is now absent.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict, List, Optional

from .handler import ContentHandler, DeleteResult, ItemResult, SyncResult, discover_handlers
from .stock_ids import import_allowlist
from .loader import Bundle, BundleValidationError, load_bundle, load_all_bundles
from .navigation import print_navigation_prerequisites
from .releases import is_release_manifest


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


def _path_key(path) -> str:
    """A manifest or content file's identity for the sharing check: its
    resolved path."""
    try:
        return str(Path(path).resolve())
    except (OSError, RuntimeError, TypeError):
        return str(path)


class SharingScanError(Exception):
    """The manifests an uninstall checks for sharing could not all be read."""


def _repo_root_of(manifest) -> Path:
    """The repo root a manifest belongs to (the bundle loader's own rule),
    never the working directory."""
    from .loader import _find_repo_root
    return _find_repo_root(Path(manifest).resolve().parent)


def sharing_manifest_paths(root: Path) -> List[Path]:
    """Every manifest under ``root`` whose content a sync can install: each
    bundle under ``bundles/`` (release manifests excepted:
    :func:`releases.is_release_manifest`) and each third-party project's
    ``third_party/*/PROJECT.yaml``."""
    root = Path(root)
    paths = [p for p in sorted((root / "bundles").rglob("*.y*ml"))
             if not is_release_manifest(p)]
    paths += sorted((root / "third_party").glob("*/PROJECT.yaml"))
    return paths


def load_sharing_manifests(manifest) -> List[Bundle]:
    """Load :func:`sharing_manifest_paths` of ``manifest``'s repo root, each
    on its own so an error names its file. Raises :class:`SharingScanError`
    on the first that does not load: an unread manifest is a sharer nobody
    checked."""
    out: List[Bundle] = []
    for p in sharing_manifest_paths(_repo_root_of(manifest)):
        try:
            out.append(load_bundle(p))
        except Exception as exc:  # noqa: BLE001
            raise SharingScanError(f"{p}: {exc}") from exc
    return out


def _scan_problem(bundle: Bundle, all_bundles: Optional[List[Bundle]]) -> Optional[str]:
    """Why the sharing scan cannot be trusted, or None. A scan that is
    missing, empty, or lacks the uninstalled manifest itself read the wrong
    tree (once: ``bundles`` relative to the working directory, which found
    nothing elsewhere and let every shared file be deleted)."""
    if not all_bundles:
        return ("no manifests were scanned for shared content"
                if all_bundles is None else
                "the scan for shared content found no manifests")
    own = _path_key(bundle.source_path)
    if own not in {_path_key(o.source_path) for o in all_bundles}:
        return (f"the scan for shared content did not include {bundle.source_path} "
                f"itself, so it read another tree")
    return None


def _sharing_bundles(bundle: Bundle, all_bundles: List[Bundle]) -> List[Bundle]:
    """The bundles the uninstall of ``bundle`` must not take content from.

    Another bundle is a different manifest (by resolved path, never object
    identity: ``all_bundles`` is loaded separately, so the uninstalled
    bundle's own manifest is in it as a different object, which once made
    every file share with itself and uninstall delete nothing), with
    ``sync`` enabled, that is not a release manifest (by path, the one
    rule). A release manifest names what a release ships; sync never
    installs one, so no copy on the instance depends on it, and a bundle's
    own release must not block it (the uninstall says so: a NOTE per
    release that ships this content).
    """
    own = _path_key(bundle.source_path)
    return [o for o in all_bundles
            if o.sync_enabled
            and _path_key(o.source_path) != own
            and not is_release_manifest(o.source_path)]


def _bundle_label(b: Bundle) -> str:
    return f"'{b.name}' ({b.source_path})"


def _check_cross_bundle_sharing(
    bundle: Bundle,
    content_type: str,
    all_bundles: List[Bundle],
) -> Dict[str, List[str]]:
    """``{yaml path: [sharing bundle label, ...]}`` for each of the bundle's
    files of ``content_type`` another sync-enabled bundle also lists
    (:func:`_sharing_bundles`). ``recommendations`` is matched by key."""
    if content_type == "recommendations":
        ours = {r.id: r for r in (getattr(bundle, "recommendations", None) or [])}
        out: Dict[str, List[str]] = {}
        for other in _sharing_bundles(bundle, all_bundles):
            for r in getattr(other, "recommendations", None) or []:
                if r.id in ours:
                    out.setdefault(r.id, []).append(_bundle_label(other))
        return out
    our_paths = {_path_key(p): p for p in _get_yaml_paths_for_type(bundle, content_type)}
    out = {}
    for other in _sharing_bundles(bundle, all_bundles):
        for p in _get_yaml_paths_for_type(other, content_type):
            key = _path_key(p)
            if key in our_paths:
                out.setdefault(our_paths[key], []).append(_bundle_label(other))
    return out


#: Types whose YAML carries the id the instance keeps (RULE-007): deleted
#: only as the object with that id.
ID_TYPES = ("supermetrics", "views", "dashboards")

_SINGULAR = {"supermetrics": "super metric", "views": "view", "dashboards": "dashboard",
             "customgroups": "custom group", "symptoms": "symptom", "alerts": "alert",
             "reports": "report", "recommendations": "recommendation"}


def _stock_names() -> Optional[Dict[str, set]]:
    """``{"symptoms": names, "alerts": names, "recommendations": keys}`` from
    the stock baseline, or None when it does not load (callers then keep,
    fail closed). Symptoms and alerts are deleted by name, so their stock
    names are what matters; a recommendation is deleted by its key, so its
    stock keys are (comparison form, ``normalize_id``; issue #394)."""
    from .stock_ids import StockIdBaselineError, load_baseline
    from vcfcf_core.stock_ids.guard import normalize_id
    try:
        baseline = load_baseline()
    except StockIdBaselineError:
        return None
    out: Dict[str, set] = {"symptoms": set(), "alerts": set(), "recommendations": set()}
    for e in baseline.entries():
        if e.type == "symptom" and e.name:
            out["symptoms"].add(e.name)
        elif e.type == "alert" and e.name:
            out["alerts"].add(e.name)
        elif e.type == "recommendation":
            out["recommendations"].add(normalize_id(e.id))
    return out


def _ownership_refusal(bundle: Bundle, content_type: str, obj, force: bool,
                       stock: "Optional[Dict[str, set]] | str") -> Optional[str]:
    """Why ``obj`` is not deleted because it cannot be proved the bundle's
    own, or None to delete it.

    - Super metrics, views, dashboards: the handler deletes only the
      instance object with the YAML id. A YAML with no id is kept (name
      alone proves nothing) unless ``--force``.
    - Symptoms, alerts, custom groups (no stable id on the instance; deleted
      by name) and recommendations (deleted by key): a factory bundle
      deletes only factory-prefixed names (no override). A third-party
      bundle keeps a symptom or alert whose name is in the stock baseline, a
      recommendation whose key is in it (issue #394), and every custom group
      (the baseline has none), unless ``--force``.
    - Reports: never deleted (no delete API); the handler says so.
    """
    what = _SINGULAR.get(content_type, content_type)
    if content_type in ID_TYPES:
        if not getattr(obj, "id", None) and not force:
            return (f"kept: the YAML carries no id to prove the {what} on the instance "
                    f"is this bundle's; use --force to delete it by name")
        return None
    if content_type == "reports":
        return None
    from vcfcf_core.naming import is_factory_name
    if getattr(bundle, "factory_native", True):
        if not is_factory_name(obj.name):
            return (f"kept: a factory bundle deletes a {what} by name only when the name "
                    f"carries the factory prefix, and this one does not")
        return None
    if force:
        return None
    if content_type in ("symptoms", "alerts"):
        if not isinstance(stock, dict):
            return (f"kept: the stock baseline did not load, so this {what} name cannot "
                    f"be checked against stock content; use --force to delete it")
        if obj.name in stock[content_type]:
            return (f"kept: a VCF Operations stock {what} has this name, and a {what} is "
                    f"deleted by name; use --force if it is this bundle's own")
        return None
    if content_type == "recommendations":
        if not isinstance(stock, dict):
            return (f"kept: the stock baseline did not load, so this {what} key cannot "
                    f"be checked against stock content; use --force to delete it")
        from vcfcf_core.stock_ids.guard import normalize_id
        if normalize_id(obj.id) in stock.get("recommendations", ()):
            return (f"kept: its key {obj.id} is a VCF Operations stock {what} key; use "
                    f"--force if it is this bundle's own")
        return None
    return (f"kept: a {what} is deleted by name, and there is no stock baseline for "
            f"{content_type}, so a third-party bundle's {what} cannot be proved its own; "
            f"use --force to delete it")


def _release_notes(bundle: Bundle, root: Path) -> List[str]:
    """One NOTE per release manifest whose artifact is this bundle's
    manifest or one of its files: a release's zip installs that same
    content, and this uninstall removes it too (release manifests do not
    protect content; see :func:`_sharing_bundles`)."""
    import yaml
    ours: Dict[str, str] = {_path_key(bundle.source_path): "this bundle"}
    for ct in SYNC_CONTENT_TYPES:
        for o in getattr(bundle, ct, None) or []:
            if getattr(o, "source_path", None):
                ours[_path_key(o.source_path)] = f"{_SINGULAR.get(ct, ct)} {o.name}"
    for r in getattr(bundle, "recommendations", None) or []:
        if getattr(r, "source_file", None):
            ours[_path_key(r.source_file)] = f"recommendation {r.name}"
    notes: List[str] = []
    rel_dir = Path(root) / "bundles" / "releases"
    for p in sorted(rel_dir.glob("*.y*ml")) if rel_dir.is_dir() else []:
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001  a NOTE, not a gate
            continue
        if not isinstance(raw, dict):
            continue
        for a in raw.get("artifacts") or []:
            src = a.get("source") if isinstance(a, dict) else None
            if not src:
                continue
            hit = ours.get(_path_key(Path(root) / src))
            if hit:
                notes.append(
                    f"release '{raw.get('name', p.stem)}' ({p}) ships {hit}: content "
                    f"installed from that release's zip is the same content, and this "
                    f"uninstall removes it too")
    return notes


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

    # Release manifests install nothing (the loader reads no content from
    # one); syncing each as an empty bundle only printed a false WARN.
    releases = [b for b in bundles if is_release_manifest(b.source_path)]
    bundles = [b for b in bundles if not is_release_manifest(b.source_path)]
    if releases:
        print(f"Skipping {len(releases)} release manifest(s): sync installs nothing from one.")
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

    Before anything is deleted, each item must be the bundle's own and not
    another bundle's: see :func:`_ownership_refusal` (super metrics, views
    and dashboards are deleted only as the instance object with the YAML id)
    and :func:`_check_cross_bundle_sharing`. What is kept is said, with the
    reason, before the deletes start.

    Args:
        bundle_path: Path to a bundles/*.yaml manifest (or a PROJECT.yaml).
        force: Skip the sharing check; delete id-less YAML objects, and a
            third-party bundle's name-only objects, by name; pass force=True
            to each handler's delete(). Never deletes a super metric, view
            or dashboard whose instance id differs from the YAML id, nor a
            factory bundle's unprefixed name-only object.
        handlers: Pre-discovered handlers (or None to discover now).
        session: Pre-authenticated VCFOpsClient (or None to authenticate now).
        all_bundles: The manifests checked for sharing
            (:func:`load_sharing_manifests`). Without ``force`` it must be
            given, non-empty, and contain ``bundle_path`` itself; otherwise
            nothing is deleted and the result is 1.

    Returns (:func:`_uninstall_summary`): 0 when every listed item is now
    absent from the instance (removed, or already absent); 3 when nothing
    failed but something listed is still there (kept as shared, not this
    bundle's copy, refused as in use, a type uninstall cannot delete); 2 on
    any failure; 1 on fatal (nothing deleted).
    """
    try:
        bundle = load_bundle(bundle_path)
    except BundleValidationError as exc:
        print(f"FATAL: {exc}", file=sys.stderr)
        return 1
    if is_release_manifest(bundle_path):
        print(f"FATAL: {bundle_path} is a release manifest: sync installs nothing "
              f"from one, so there is nothing to uninstall. Uninstall the bundle or "
              f"the file it ships.", file=sys.stderr)
        return 1
    if not force:
        problem = _scan_problem(bundle, all_bundles)
        if problem:
            print(f"FATAL: {problem}; nothing deleted. Shared content cannot be "
                  f"protected without it (use --force to delete without the check).",
                  file=sys.stderr)
            return 1

    if handlers is None:
        handlers = discover_handlers()

    # Reverse sync order for uninstall
    handlers_in_unsync_order = sorted(handlers, key=lambda h: h.sync_order, reverse=True)

    print(f"\nUninstalling bundle: {bundle.name}")
    if force:
        print("  (--force: skipping cross-bundle sharing checks)")
    for note in _release_notes(bundle, _repo_root_of(bundle_path)):
        print(f"  NOTE  {note}")

    counts: Dict[str, int] = {k: 0 for k in _SUMMARY_LABELS}
    any_failure = False
    stock: "Optional[Dict[str, set]] | str" = "unloaded"

    # What is kept and why, per type, before anything is deleted (and
    # before the list of what will be deleted, so it never lists an item
    # that is then kept).
    plans = []
    for handler in handlers_in_unsync_order:
        content_type = handler.content_type
        if not _get_yaml_paths_for_type(bundle, content_type):
            continue
        objs = [o for o in (getattr(bundle, content_type, None) or [])]
        recs = (list(getattr(bundle, "recommendations", None) or [])
                if content_type == "alerts" else [])
        shared: Dict[str, List[str]] = {}
        shared_recs: Dict[str, List[str]] = {}
        if not force:
            shared = _check_cross_bundle_sharing(bundle, content_type, all_bundles)
            if recs:
                shared_recs = _check_cross_bundle_sharing(bundle, "recommendations", all_bundles)
        if (stock == "unloaded" and not force and not getattr(bundle, "factory_native", True)
                and content_type in ("symptoms", "alerts")):
            stock = _stock_names()
        kept: List[tuple] = []          # (type, label, outcome, reason)
        names: List[str] = []
        ids: Dict[str, str] = {}
        for o in objs:
            p = str(o.source_path)
            label = f"{o.name} ({p})"
            if p in shared:
                kept.append((content_type, label, "shared",
                             f"kept: also listed by sync-enabled bundle "
                             f"{', '.join(shared[p])}. Use --force to delete it anyway."))
                continue
            why = _ownership_refusal(bundle, content_type, o, force, stock)
            if why:
                kept.append((content_type, label, "not_owned", why))
                continue
            # Every handler deletes by display name (symptoms were once
            # passed YAML paths, looked up as names and never found).
            names.append(o.name)
            if content_type in ID_TYPES and getattr(o, "id", None):
                ids[o.name] = str(o.id)
        keep_recs = set()
        for r in recs:
            label = f"{r.name} ({r.id})"
            if r.id in shared_recs:
                kept.append(("recommendations", label, "shared",
                             f"kept: also listed by sync-enabled bundle "
                             f"{', '.join(shared_recs[r.id])}. Use --force to delete it anyway."))
                keep_recs.add(r.id)
                continue
            why = _ownership_refusal(bundle, "recommendations", r, force, stock)
            if why:
                kept.append(("recommendations", label, "not_owned", why))
                keep_recs.add(r.id)
        plans.append((handler, content_type, names, ids, recs, keep_recs, kept))

    for _h, content_type, names, _i, recs, keep_recs, _k in plans:
        if names:
            print(f"  will delete {content_type}: {', '.join(names)}")
        rec_names = [r.name for r in recs if r.id not in keep_recs]
        if rec_names:
            print(f"  will delete recommendations (with the alerts): {', '.join(rec_names)}")
    for _h, _c, _n, _i, _r, _kr, kept in plans:
        for ct, label, outcome, reason in kept:
            _print_warn(f"{ct}: {label}: {reason}")
            counts[outcome] += 1

    if session is None and any(names or [r for r in recs if r.id not in keep_recs]
                               for _h, _c, names, _i, recs, keep_recs, _k in plans):
        session = _authenticate()

    for handler, content_type, names, ids, recs, keep_recs, _kept in plans:
        if not names and not [r for r in recs if r.id not in keep_recs]:
            continue
        print(f"\n  [{content_type}] deleting {len(names)} item(s)...")
        extra: dict = {}
        if content_type in ID_TYPES and ids:
            extra["ids"] = ids
        if content_type == "alerts":
            # The alerts handler deletes the bundle's recommendations after
            # the alerts that used them (issue #346); a kept one it leaves.
            extra["recommendations"] = recs
            if keep_recs:
                extra["keep_recommendations"] = keep_recs
        try:
            result = handler.delete(names, session, force=force, **extra)
        except Exception as exc:  # noqa: BLE001
            _print_fail(f"{content_type}: unexpected error: {exc}")
            any_failure = True
            counts["failed"] += len(names)
            continue

        for item in result.items:
            outcome = _delete_outcome(item)
            msg = f": {item.message}" if item.message else ""
            if outcome == "failed":
                _print_fail(f"{item.name}{msg}")
                any_failure = True
            elif outcome == "removed":
                _print_ok(item.name)
            elif outcome in ("absent", "info"):
                print(f"  INFO  {item.name}{msg}")
            else:
                _print_warn(f"{item.name}{msg}")
            if outcome != "info":
                counts[outcome] += 1

    return _uninstall_summary(bundle, counts, any_failure)


#: Summary buckets, in print order. ``other`` is a handler answer that left
#: the item on the instance for a reason it did not classify.
_SUMMARY_LABELS = {
    "removed": "removed",
    "absent": "already absent",
    "shared": "kept as shared",
    "not_owned": "kept as not this bundle's",
    "in_use": "kept as in use",
    "unsupported": "not deletable by uninstall",
    "other": "not removed for another reason",
    "failed": "failed",
}

#: Buckets that leave a listed item on the instance without a failure: exit 3.
_LEFT_ON_INSTANCE = ("shared", "not_owned", "in_use", "unsupported", "other")


def _delete_outcome(item: ItemResult) -> str:
    """The summary bucket of one handler delete item."""
    if item.status == "failed":
        return "failed"
    if getattr(item, "outcome", ""):
        return item.outcome
    msg = item.message or ""
    if item.status == "ok" and msg in ("", "deleted"):
        return "removed"
    if msg.startswith("not found") or msg == "already absent":
        return "absent"
    return "other"


def _uninstall_summary(bundle: Bundle, counts: Dict[str, int], any_failure: bool) -> int:
    """Print the closing lines of an uninstall and return its exit code.

    Exit contract: 2 when anything failed; else 3 when any listed item is
    still on the instance for a non-failure reason (each counted under its
    reason, and named on a line above); else 0 (every listed item is now
    absent: removed or already absent). NOTHING REMOVED leads the last line
    when something is left and nothing was removed.
    """
    parts = ", ".join(f"{label} {counts.get(k, 0)}" for k, label in _SUMMARY_LABELS.items())
    print(f"\n  Uninstall summary ({bundle.name}): {parts}")
    left = sum(counts.get(k, 0) for k in _LEFT_ON_INSTANCE)
    if counts.get("unsupported"):
        _print_warn(f"{counts['unsupported']} item(s) uninstall cannot delete (reports have "
                    f"no delete API): remove them in the UI, Administration > Content > Reports")
    if left:
        lead = "NOTHING REMOVED: " if counts.get("removed", 0) == 0 else ""
        detail = ", ".join(f"{_SUMMARY_LABELS[k]} {counts[k]}"
                           for k in _LEFT_ON_INSTANCE if counts.get(k))
        _print_warn(f"{lead}{left} listed item(s) are still on the instance ({detail}); "
                    f"see the lines above for each one's reason")
    if any_failure:
        return 2
    return 3 if left else 0
