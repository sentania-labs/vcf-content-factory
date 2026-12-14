"""Load and validate bundle manifests (M2 row 3: the parse half).

A bundle manifest lists the YAML files that make up a distributable
package. The loader validates all referenced files exist, then loads each
content object using the core per-type loaders.

This module never guesses a repo root, never scans the working directory,
and never writes to its input. ``load_bundle`` takes the root that
repo-relative references resolve against (``repo_root``), the directories
report sections resolve view and dashboard names against
(``report_views_dir`` / ``report_dashboards_dir``; default: ``views/`` and
``dashboards/`` beside the manifest, the PROJECT.yaml layout), and the two
callbacks the per-type loaders take (``on_missing_id`` mints an id for a
YAML that has none, ``provenance_of`` classifies a file). With no callbacks
a YAML with no ``id`` fails validation and ``provenance`` is ``""``.
``load_all_bundles`` takes its directory as a required argument. The
factory wrapper (``vcfcf_packaging.loader``) keeps the pre-row-3 signatures:
it sniffs the repo root, resolves reports against ``content/views`` and
``content/dashboards`` under the working directory, mints, derives
provenance, and defaults the bundles directory to ``bundles``.

Schema
------
name:         str  (required)
description:  str  (optional)
released:     bool (optional, default false)
              When true, this bundle is included in /publish output.
version:      str  (optional, default "1.0.0")
              Internal semver used by /publish for duplicate-version guard.
              Required when released: true.
sync:         bool (optional, default true)
              When false, ``sync --all`` skips this bundle.
supermetrics: list[path]   (optional)
customgroups: list[path]   (optional)
views:        list[path]   (optional)
dashboards:   list[path]   (optional)
symptoms:         list[path]   (optional) -- requires vcfcf_symptoms package
alerts:           list[path]   (optional) -- requires vcfcf_alerts package
reports:          list[path]   (optional) -- requires vcfcf_reports package
recommendations:  list[path]   (optional) -- recommendation definitions under
                               recommendations/*.yaml.  Loaded and validated
                               at bundle load time; included in AlertContent.xml.
builtin_metric_enables: list (optional) -- built-in metrics to enable on the
                               Default Policy at install time.  Each entry:
                               adapter_kind: str (required) -- e.g. "VMWARE"
                               resource_kind: str (required) -- e.g. "VirtualMachine"
                               metric_key: str (required) -- e.g. "net|packetsPerSec"
                               reason: str (optional) -- human-readable explanation

Attribution and provenance (all optional; for extracted/third-party bundles):
author:         str  (optional) -- attribution line, e.g. "Scott Bowe"
license:        str  (optional) -- SPDX id or free-form, e.g. "MIT", "Proprietary"
source:         dict (optional) -- provenance block:
                               url: str           -- source URL
                               version: str       -- version string
                               captured_at: str   -- ISO date of extraction
                               captured_from_host: str -- source instance hostname
factory_native: bool (optional, default true)
                               False = extracted/third-party content; skips
                               [VCF CF] prefix enforcement and
                               uses display_name for the zip filename.
display_name:   str  (optional) -- explicit display name for README and zip
                               filename when factory_native is False.
design:         str  (optional) -- path to design artifact (relative to repo
                               root), e.g. "knowledge/designs/capacity-assessment.md".
                               When absent, the builder tries the convention-
                               based path "knowledge/designs/<bundle-name>.md".

All content-type keys are optional.  A bundle may contain only super
metrics, only dashboards, or any subset of the supported types.

All content types listed in the manifest are fully parsed and validated
at load time.  Missing files or invalid YAML raise BundleValidationError.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import yaml

from ..common.provenance import provenance_from_path as _provenance_from_path
from ..supermetrics.loader import SuperMetricDef, load_file as load_sm
from ..dashboards.loader import (
    ViewDef, Dashboard, load_view, load_dashboard, check_dashboard_navigations,
    split_navigation_targets,
)
from ..customgroups.loader import CustomGroupDef, load_file as load_cg
from ..reports.loader import ReportDef, build_ref_index, load_file as load_report
from ..symptoms.loader import SymptomDef, load_file as load_symptom
from ..stock_ids.guard import AllowlistEntry, StockIdAllowlistError, parse_allowlist
from ..alerts.loader import (
    AlertDef, load_file as load_alert,
    Recommendation, load_recommendation_file,
)

IdMinter = Callable[[Path], str]
ProvenanceFn = Callable[[Path], str]


class BundleValidationError(ValueError):
    pass


def check_bundle_dashboard_navigations(dashboards: List[Dashboard], context: str) -> List[str]:
    """Enforce the bundle-must-carry-targets rule for Dashboard Navigation.

    Every ``navigations: - dashboard: <name>`` target of a dashboard in
    ``dashboards`` must itself be one of ``dashboards`` (the jump would
    otherwise point at a dashboard the import never creates, and the
    product tolerates that silently), and every receiving widget it names
    must be on that target. Raises ``BundleValidationError`` naming each
    missing dashboard (``context`` labels the bundle).

    Returns the ``dashboard_id`` targets as human-readable prerequisite
    lines (external by definition: they must already exist on the target
    instance). The caller decides how to report them; this function never
    prints.
    """
    outside, prereqs = split_navigation_targets(dashboards)
    if outside:
        raise BundleValidationError(
            f"{context}: Dashboard Navigation target(s) missing from the bundle "
            f"(add each named dashboard to the bundle, or remove the navigation):\n"
            + "\n".join(f"  - {m}" for m in outside)
        )
    errors = check_dashboard_navigations(dashboards)
    if errors:
        raise BundleValidationError(
            f"{context}: Dashboard Navigation error(s):\n"
            + "\n".join(f"  - {e}" for e in errors)
        )
    return prereqs


@dataclass
class BuiltinMetricEnable:
    """A single built-in metric enablement declaration."""
    adapter_kind: str
    resource_kind: str
    metric_key: str
    reason: str = ""


def parse_builtin_metric_enables(
    raw: "list | None",
    path: "str | Path",
    *,
    exc: type = BundleValidationError,
) -> "List[BuiltinMetricEnable]":
    """Validate and parse a raw ``builtin_metric_enables:`` YAML list.

    Shared by ``load_bundle`` (this module) and ``vcfcf_packaging.releases.
    load_release`` (which carries the same-shaped field, "same entry shape as
    the bundle manifest field"), previously duplicated byte-for-byte in both
    modules modulo the exception class raised on validation failure
    (issue #77).

    Args:
        raw:  The raw value of the ``builtin_metric_enables:`` YAML key
              (``None``/absent is treated as an empty list).
        path: Source file path, used only in error messages.
        exc:  Exception class to raise on validation failure, callers pass
              their own module's validation error class
              (``BundleValidationError`` / ``ReleaseValidationError``) so
              error handling stays consistent with the rest of that module.

    Returns:
        A list of validated ``BuiltinMetricEnable`` instances.
    """
    raw = raw or []
    if not isinstance(raw, list):
        raise exc(
            f"{path}: 'builtin_metric_enables' must be a list, got {type(raw).__name__}"
        )
    result: "List[BuiltinMetricEnable]" = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise exc(
                f"{path}: builtin_metric_enables[{i}] must be a mapping, "
                f"got {type(entry).__name__}"
            )
        for required_field in ("adapter_kind", "resource_kind", "metric_key"):
            val = entry.get(required_field)
            if not val or not isinstance(val, str) or not val.strip():
                raise exc(
                    f"{path}: builtin_metric_enables[{i}].{required_field} "
                    f"is required and must be a non-empty string"
                )
        reason = entry.get("reason", "") or ""
        if not isinstance(reason, str):
            raise exc(
                f"{path}: builtin_metric_enables[{i}].reason must be a string"
            )
        result.append(BuiltinMetricEnable(
            adapter_kind=entry["adapter_kind"].strip(),
            resource_kind=entry["resource_kind"].strip(),
            metric_key=entry["metric_key"].strip(),
            reason=reason.strip(),
        ))
    return result


def render_bme_items(bmes: "List[BuiltinMetricEnable]") -> list:
    """Render a list of BuiltinMetricEnable into the wire-format dict shape.

    Shared by both build paths that emit ``builtin_metric_enables``,
    ``builder.py`` (bundle headlines) and ``discrete_builder.py`` (component
    headlines), so the ``content/builtin_metric_enables.json`` payload and
    the ``bundle.json`` content-block ``items`` list stay byte-identical
    between the two builders without relying on four independent copies of
    the same list comprehension staying in sync by hand.

    ``name`` (= ``metric_key``) is the uninstall-name contract read by
    ``templates/install.py``'s registry predicate
    (``item["name"]``, see ``_install_builtin_metric_enables`` and
    ``_uninstall_builtin_metric_enables_note``).
    """
    return [
        {
            "name": bme.metric_key,       # uninstall-name contract
            "adapter_kind": bme.adapter_kind,
            "resource_kind": bme.resource_kind,
            "metric_key": bme.metric_key,
            **({"reason": bme.reason} if bme.reason else {}),
        }
        for bme in bmes
    ]


@dataclass
class Bundle:
    name: str
    description: str
    sync_enabled: bool                           # False means skip in --all
    supermetrics: List[SuperMetricDef]
    views: List[ViewDef]
    dashboards: List[Dashboard]
    customgroups: List[CustomGroupDef]
    reports: List[ReportDef] = field(default_factory=list)
    symptoms: List[SymptomDef] = field(default_factory=list)
    alerts: List[AlertDef] = field(default_factory=list)
    recommendations: List[Recommendation] = field(default_factory=list)
    builtin_metric_enables: List[BuiltinMetricEnable] = field(default_factory=list)
    source_path: Optional[Path] = None
    # Resolved absolute paths to the SM YAML files declared in this bundle's
    # manifest.  Preserved so the renderer can scope SM name resolution to
    # exactly the SMs in this bundle, preventing cross-bundle UUID leakage.
    sm_paths: List[Path] = field(default_factory=list)
    # Attribution and provenance fields (all optional; default to empty/True
    # so existing factory-native manifests load unchanged).
    author: str = ""
    license: str = ""
    source: dict = field(default_factory=dict)
    factory_native: bool = True
    display_name: str = ""
    design: str = ""  # explicit design artifact path from manifest (optional)
    released: bool = False   # publish gate, True means include in /publish output
    version: str = "1.0.0"  # internal semver for duplicate-version guard
    # Explicit escape hatch for content shipped under a VCF Operations
    # stock id (#345): manifest ``stock_id_allowlist`` entries, each with a
    # required reason. Absent by default.
    stock_id_allowlist: List[AllowlistEntry] = field(default_factory=list)


def load_bundle(
    path: str | Path,
    *,
    repo_root: Optional["str | Path"] = None,
    report_views_dir: Optional["str | Path"] = None,
    report_dashboards_dir: Optional["str | Path"] = None,
    on_missing_id: Optional[IdMinter] = None,
    provenance_of: Optional[ProvenanceFn] = None,
    report_dirs: Optional[Callable[[], Tuple[Path, Path]]] = None,
) -> Bundle:
    """Load a bundle manifest YAML and resolve all referenced content objects.

    Validates that all referenced files exist and loads each using the
    appropriate per-type loader (which also validates the content).

    Args:
        path: Path to a bundle manifest file (``bundles/*.yaml`` or a
            project's ``PROJECT.yaml``).
        repo_root: Root that repo-relative file references resolve against,
            tried before the manifest's own directory. None means only
            manifest-relative references resolve.
        report_views_dir, report_dashboards_dir: Directories report sections
            resolve view and dashboard names against. Default: ``views/``
            and ``dashboards/`` beside the manifest.
        on_missing_id: Callback minting an id for a super metric, view,
            dashboard or report YAML that has none; None means such a YAML
            fails validation.
        provenance_of: Callback classifying a file's provenance; None means
            ``""`` on every loaded object.
        report_dirs: Callback returning ``(views_dir, dashboards_dir)`` for
            report sections, called once after the views and dashboards
            loaded (so ids minted into them are seen) and before the first
            report; it replaces ``report_views_dir`` /
            ``report_dashboards_dir``. None keeps those.

    Returns:
        A populated Bundle dataclass.

    Raises:
        BundleValidationError: if the manifest is invalid or any referenced
            file is missing or fails content validation.
    """
    path = Path(path)
    if not path.exists():
        raise BundleValidationError(f"bundle manifest not found: {path}")

    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise BundleValidationError(f"{path}: expected a YAML mapping")

    name = str(data.get("name", "")).strip()
    if not name:
        raise BundleValidationError(f"{path}: 'name' is required")

    description = str(data.get("description", "") or "").strip()

    # sync: default true; explicit false means skip in --all
    sync_raw = data.get("sync", True)
    if not isinstance(sync_raw, bool):
        raise BundleValidationError(
            f"{path}: 'sync' must be a boolean (true/false), got {sync_raw!r}"
        )
    sync_enabled = bool(sync_raw)

    # factory_native is read early because it controls SM prefix enforcement
    # during content loading below.  Full validation with a clear error
    # message is done again later (after all paths are resolved).
    factory_native_raw = data.get("factory_native", True)
    factory_native = bool(factory_native_raw) if isinstance(factory_native_raw, bool) else True

    # Resolve file references: absolute, then relative to ``repo_root`` (the
    # common case, "content/supermetrics/foo.yaml"), then relative to the
    # manifest's own directory. The factory wrapper supplies the root; here
    # nothing walks up looking for one.
    root = Path(repo_root) if repo_root is not None else None

    def _resolve(ref: str) -> Path:
        p = Path(ref)
        if p.is_absolute() and p.exists():
            return p
        tried: list[Path] = []
        if root is not None:
            candidate = root / p
            tried.append(candidate)
            if candidate.exists():
                return candidate
        candidate2 = path.parent / p
        tried.append(candidate2)
        if candidate2.exists():
            return candidate2
        raise BundleValidationError(
            f"{path}: referenced file not found: {ref!r} "
            f"(tried {' and '.join(str(t) for t in tried)})"
        )

    views_dir_for_reports = Path(report_views_dir) if report_views_dir is not None else path.parent / "views"
    dashboards_dir_for_reports = (
        Path(report_dashboards_dir) if report_dashboards_dir is not None else path.parent / "dashboards"
    )

    # PROJECT.yaml auto-discovery: when no explicit content lists are given,
    # scan the project's type subdirectories relative to PROJECT.yaml's parent.
    # This supports the v3 layout where third_party/<project>/PROJECT.yaml
    # implies content by file presence in its type subdirs.
    _CONTENT_LIST_KEYS = {
        "supermetrics", "views", "dashboards", "customgroups",
        "reports", "symptoms", "alerts", "recommendations",
    }
    is_project_yaml = path.name == "PROJECT.yaml"
    has_explicit_lists = any(data.get(k) for k in _CONTENT_LIST_KEYS)
    if is_project_yaml and not has_explicit_lists:
        project_dir = path.parent
        def _discover_type(type_name: str) -> list:
            # Entries are relative to the project directory, never joined on
            # the manifest path as given: a relative manifest path
            # ("proj/PROJECT.yaml") would otherwise yield "proj/views/x.yaml",
            # which _resolve() below treats as manifest-relative and turns
            # into "proj/proj/views/x.yaml" (Codex round on PR #163).
            type_dir = project_dir / type_name
            if not type_dir.exists():
                return []
            return sorted(str(p.relative_to(project_dir)) for p in type_dir.rglob("*.y*ml"))
        # Inject discovered file lists into data for downstream loading.
        for k in _CONTENT_LIST_KEYS:
            discovered = _discover_type(k)
            if discovered:
                data[k] = discovered

    # Validate and load builtin_metric_enables (inline list, not file paths).
    builtin_metric_enables = parse_builtin_metric_enables(
        data.get("builtin_metric_enables"), path, exc=BundleValidationError
    )

    sm_paths = [_resolve(r) for r in (data.get("supermetrics") or [])]
    view_paths = [_resolve(r) for r in (data.get("views") or [])]
    dash_paths = [_resolve(r) for r in (data.get("dashboards") or [])]
    cg_paths = [_resolve(r) for r in (data.get("customgroups") or [])]
    report_paths = [_resolve(r) for r in (data.get("reports") or [])]
    symptom_paths = [_resolve(r) for r in (data.get("symptoms") or [])]
    alert_paths = [_resolve(r) for r in (data.get("alerts") or [])]
    recommendation_paths = [_resolve(r) for r in (data.get("recommendations") or [])]

    # Load and validate each content object.
    # For third-party (factory_native=False) bundles, SM names are not required
    # to carry the "[VCF CF]" prefix, they use the original author's
    # naming convention.  Skip prefix enforcement for those bundles.
    try:
        supermetrics = [
            load_sm(p, enforce_framework_prefix=factory_native,
                    on_missing_id=on_missing_id, provenance_of=provenance_of)
            for p in sm_paths
        ]
    except Exception as e:
        raise BundleValidationError(f"{path}: super metric error: {e}") from e

    try:
        views = [
            load_view(p, enforce_framework_prefix=factory_native,
                      on_missing_id=on_missing_id, provenance_of=provenance_of)
            for p in view_paths
        ]
    except Exception as e:
        raise BundleValidationError(f"{path}: view error: {e}") from e

    # Folder default and prefix rule are decided PER FILE, from the file's
    # own provenance, not per manifest: a factory dashboard carried by a
    # third-party bundle (an extracted bundle carrying a repo-owned
    # Dashboard Navigation target) keeps the "VCF Content Factory" folder
    # it has from its own home, so installing that bundle never moves the
    # existing dashboard (same id) out of the folder; a third-party
    # dashboard gets the empty default (only an explicit name_path: places
    # it in a folder). A file of unknown provenance follows the manifest.
    def _dash_is_factory(p: Path) -> bool:
        if provenance_of is not None:
            prov = provenance_of(p)
        elif root is not None:
            prov = _provenance_from_path(p, root)
        else:
            prov = ""
        return factory_native if not prov else prov == "factory"

    dash_factory = {str(p): _dash_is_factory(p) for p in dash_paths}
    try:
        dashboards = [
            load_dashboard(p, enforce_framework_prefix=dash_factory[str(p)],
                           default_name_path="VCF Content Factory" if dash_factory[str(p)] else "",
                           on_missing_id=on_missing_id, provenance_of=provenance_of)
            for p in dash_paths
        ]
    except Exception as e:
        raise BundleValidationError(f"{path}: dashboard error: {e}") from e

    # Cross-validate dashboards against loaded views
    views_by_name = {v.name: v for v in views}
    for p, d in zip(dash_paths, dashboards):
        try:
            d.validate(views_by_name, enforce_framework_prefix=dash_factory[str(p)])
        except Exception as e:
            raise BundleValidationError(
                f"{path}: dashboard '{d.name}' cross-validation error: {e}"
            ) from e
    # Dashboard Navigation: every named target must ship in this bundle.
    check_bundle_dashboard_navigations(dashboards, str(path))

    try:
        customgroups = [
            load_cg(p, enforce_framework_prefix=factory_native, provenance_of=provenance_of)
            for p in cg_paths
        ]
    except Exception as e:
        raise BundleValidationError(f"{path}: custom group error: {e}") from e

    if report_dirs is not None and report_paths:
        views_dir_for_reports, dashboards_dir_for_reports = report_dirs()
    try:
        # One scan of the name directories for every report (issue #359).
        report_index = (build_ref_index(views_dir_for_reports, dashboards_dir_for_reports)
                        if report_paths else None)
        reports = [
            load_report(p, views_dir=views_dir_for_reports, dashboards_dir=dashboards_dir_for_reports,
                        enforce_framework_prefix=factory_native, on_missing_id=on_missing_id,
                        ref_index=report_index)
            for p in report_paths
        ]
    except Exception as e:
        raise BundleValidationError(f"{path}: report error: {e}") from e

    try:
        symptoms = [load_symptom(p, enforce_framework_prefix=factory_native) for p in symptom_paths]
    except Exception as e:
        raise BundleValidationError(f"{path}: symptom error: {e}") from e

    try:
        alerts = [load_alert(p, enforce_framework_prefix=factory_native) for p in alert_paths]
    except Exception as e:
        raise BundleValidationError(f"{path}: alert error: {e}") from e

    try:
        recommendations = [load_recommendation_file(p, enforce_framework_prefix=factory_native) for p in recommendation_paths]
    except Exception as e:
        raise BundleValidationError(f"{path}: recommendation error: {e}") from e

    # --- Attribution and provenance fields (all optional) ---
    author = str(data.get("author", "") or "").strip()
    license_field = str(data.get("license", "") or "").strip()

    source_raw = data.get("source")
    if source_raw is not None and not isinstance(source_raw, dict):
        raise BundleValidationError(
            f"{path}: 'source' must be a mapping, got {type(source_raw).__name__}"
        )
    source = dict(source_raw) if source_raw else {}

    factory_native_raw = data.get("factory_native", True)
    if not isinstance(factory_native_raw, bool):
        raise BundleValidationError(
            f"{path}: 'factory_native' must be a boolean (true/false), "
            f"got {factory_native_raw!r}"
        )
    factory_native = bool(factory_native_raw)

    display_name = str(data.get("display_name", "") or "").strip()

    design = str(data.get("design", "") or "").strip()

    # --- Release fields (publish gate) ---
    released_raw = data.get("released", False)
    if not isinstance(released_raw, bool):
        raise BundleValidationError(
            f"{path}: 'released' must be a boolean (true/false), got {released_raw!r}"
        )
    released = bool(released_raw)

    version = str(data.get("version", "1.0.0") or "1.0.0").strip()
    if not version:
        version = "1.0.0"

    try:
        stock_id_allowlist = parse_allowlist(data.get("stock_id_allowlist"), str(path))
    except StockIdAllowlistError as e:
        raise BundleValidationError(str(e)) from e

    return Bundle(
        name=name,
        description=description,
        sync_enabled=sync_enabled,
        supermetrics=supermetrics,
        views=views,
        dashboards=dashboards,
        customgroups=customgroups,
        reports=reports,
        symptoms=symptoms,
        alerts=alerts,
        recommendations=recommendations,
        builtin_metric_enables=builtin_metric_enables,
        source_path=path,
        sm_paths=sm_paths,
        author=author,
        license=license_field,
        source=source,
        factory_native=factory_native,
        display_name=display_name,
        design=design,
        released=released,
        version=version,
        stock_id_allowlist=stock_id_allowlist,
    )


def load_all_bundles(
    bundles_dir: str | Path,
    *,
    repo_root: Optional["str | Path"] = None,
    report_views_dir: Optional["str | Path"] = None,
    report_dashboards_dir: Optional["str | Path"] = None,
    on_missing_id: Optional[IdMinter] = None,
    provenance_of: Optional[ProvenanceFn] = None,
) -> List[Bundle]:
    """Load all bundle manifests from a directory (keyword arguments as
    ``load_bundle``)."""
    bundles_dir = Path(bundles_dir)
    if not bundles_dir.exists():
        return []
    bundles = []
    for p in sorted(bundles_dir.rglob("*.y*ml")):
        bundles.append(load_bundle(
            p, repo_root=repo_root,
            report_views_dir=report_views_dir, report_dashboards_dir=report_dashboards_dir,
            on_missing_id=on_missing_id, provenance_of=provenance_of,
        ))
    return bundles
