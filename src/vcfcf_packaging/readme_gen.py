"""README auto-generation helper for the bundles distribution repo.

Regenerates per-section tables in a README.md between marker pairs:

    <!-- AUTO:START <section-name> -->
    | Name | Version | Description |
    |---|---|---|
    | ... |
    <!-- AUTO:END -->

Sections supported (factory-repo content flags, original update_readme):
    bundles                -- released bundle manifests (bundles/*.yaml, factory_native=True)
    third-party-bundles    -- released third-party bundle manifests (bundles/third_party/*.yaml)
    management-packs       -- released management pack YAMLs (managementpacks/*.yaml)
    dashboards             -- individually released dashboards
    supermetrics           -- individually released super metrics
    views                  -- individually released views
    reports                -- individually released reports
    alerts                 -- individually released alerts
    customgroups           -- individually released custom groups

Sections supported (release manifests, update_readme_release / Phase 3):
    release-catalog        -- per-subdir tables generated from bundles/releases/*.yaml manifests
                             (bundles, dashboards, views, supermetrics, customgroups,
                              reports, management-packs) + retired section.

Empty section = blank body between markers (no table header emitted if no items).

Usage (CLI)::

    python3 -m vcfcf_packaging update-readme <readme-path> [--repo-root <path>]

Usage (programmatic)::

    from vcfcf_packaging.readme_gen import update_readme
    changed = update_readme(Path("../vcf-content-factory-bundles/README.md"))

    # Phase 3, release-manifest-driven generation:
    from vcfcf_packaging.readme_gen import update_readme_release
    changed = update_readme_release(
        Path("../vcf-content-factory-bundles/README.md"),
        dist_repo=Path("../vcf-content-factory-bundles/"),
        releases=releases,
    )
"""
from __future__ import annotations

import datetime
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

from vcfcf_core.naming import FACTORY_PREFIX

_REPO_ROOT = Path(__file__).parent.parent.parent

# Marker pattern: <!-- AUTO:START <section> --> ... <!-- AUTO:END -->
_MARKER_RE = re.compile(
    r"(<!-- AUTO:START (\S+) -->)(.*?)(<!-- AUTO:END -->)",
    re.DOTALL,
)


# ---------------------------------------------------------------------------
# Section data collectors
# ---------------------------------------------------------------------------

def _collect_bundles(repo_root: Path) -> list[dict]:
    """Collect released factory-native bundle manifests."""
    from .loader import load_bundle, BundleValidationError
    bundles_dir = repo_root / "bundles"
    if not bundles_dir.exists():
        return []
    items = []
    for p in sorted(bundles_dir.glob("*.y*ml")):
        try:
            b = load_bundle(p)
        except BundleValidationError:
            continue
        if b.released and b.factory_native:
            display = b.display_name or _slug_to_display_name(b.name)
            items.append({
                "name": f"{FACTORY_PREFIX}{display}",
                "version": b.version or "1.0.0",
                "description": (b.description or "").splitlines()[0].strip() if b.description else "",
            })
    return items


def _collect_third_party_bundles(repo_root: Path) -> list[dict]:
    """Collect released third-party bundle manifests (PROJECT.yaml files)."""
    from .loader import load_bundle, BundleValidationError
    tp_dir = repo_root / "third_party"
    if not tp_dir.exists():
        return []
    items = []
    # Each third-party project has a PROJECT.yaml at its root.
    for p in sorted(tp_dir.rglob("PROJECT.yaml")):
        try:
            b = load_bundle(p)
        except BundleValidationError:
            continue
        if b.released:
            name = b.display_name or _slug_to_display_name(b.name)
            items.append({
                "name": name,
                "version": b.version or "1.0.0",
                "description": (b.description or "").splitlines()[0].strip() if b.description else "",
            })
    return items


def _collect_management_packs(repo_root: Path) -> list[dict]:
    """Collect released management pack definitions."""
    from vcfcf_managementpacks.loader import load_dir, ManagementPackValidationError
    mp_dir = repo_root / "content" / "managementpacks"
    if not mp_dir.exists():
        return []
    items = []
    try:
        mps = load_dir(mp_dir)
    except Exception:
        return []
    for mp in mps:
        if mp.released:
            items.append({
                "name": mp.name,
                "version": mp.version or "1.0.0",
                "description": (mp.description or "").splitlines()[0].strip() if mp.description else "",
            })
    return items


def _collect_dashboards(repo_root: Path) -> list[dict]:
    """Collect individually released dashboards."""
    from vcfcf_dashboards.loader import load_all, DashboardValidationError
    vd = repo_root / "content" / "views"
    dd = repo_root / "content" / "dashboards"
    if not dd.exists():
        return []
    try:
        _, dashboards = load_all(vd, dd)
    except DashboardValidationError:
        return []
    items = []
    for d in dashboards:
        if d.released:
            items.append({
                "name": d.name,
                "version": d.version or "1.0.0",
                "description": (d.description or "").splitlines()[0].strip() if d.description else "",
            })
    return sorted(items, key=lambda x: x["name"])


def _collect_supermetrics(repo_root: Path) -> list[dict]:
    """Collect individually released super metrics."""
    from vcfcf_supermetrics.loader import load_dir
    sm_dir = repo_root / "content" / "supermetrics"
    if not sm_dir.exists():
        return []
    try:
        sms = load_dir(sm_dir)
    except Exception:
        return []
    items = []
    for sm in sms:
        if sm.released:
            items.append({
                "name": sm.name,
                "version": sm.version or "1.0.0",
                "description": (sm.description or "").splitlines()[0].strip() if sm.description else "",
            })
    return sorted(items, key=lambda x: x["name"])


def _collect_views(repo_root: Path) -> list[dict]:
    """Collect individually released views."""
    from vcfcf_dashboards.loader import load_view, DashboardValidationError
    views_dir = repo_root / "content" / "views"
    if not views_dir.exists():
        return []
    items = []
    for p in sorted(views_dir.rglob("*.y*ml")):
        try:
            v = load_view(p)
        except DashboardValidationError:
            continue
        if v.released:
            items.append({
                "name": v.name,
                "version": v.version or "1.0.0",
                "description": (v.description or "").splitlines()[0].strip() if v.description else "",
            })
    return sorted(items, key=lambda x: x["name"])


def _collect_reports(repo_root: Path) -> list[dict]:
    """Collect individually released reports."""
    from vcfcf_reports.loader import load_dir, ReportValidationError
    r_dir = repo_root / "content" / "reports"
    if not r_dir.exists():
        return []
    try:
        reports = load_dir(r_dir, views_dir=repo_root / "content" / "views", dashboards_dir=repo_root / "content" / "dashboards")
    except ReportValidationError:
        return []
    items = []
    for r in reports:
        if r.released:
            items.append({
                "name": r.name,
                "version": r.version or "1.0.0",
                "description": (r.description or "").splitlines()[0].strip() if r.description else "",
            })
    return sorted(items, key=lambda x: x["name"])


def _collect_alerts(repo_root: Path) -> list[dict]:
    """Collect individually released alerts."""
    from vcfcf_alerts.loader import load_dir, AlertValidationError
    a_dir = repo_root / "content" / "alerts"
    if not a_dir.exists():
        return []
    try:
        alerts = load_dir(a_dir)
    except AlertValidationError:
        return []
    items = []
    for a in alerts:
        if a.released:
            items.append({
                "name": a.name,
                "version": a.version or "1.0.0",
                "description": (a.description or "").splitlines()[0].strip() if a.description else "",
            })
    return sorted(items, key=lambda x: x["name"])


def _collect_customgroups(repo_root: Path) -> list[dict]:
    """Collect individually released custom groups."""
    from vcfcf_customgroups.loader import load_dir, CustomGroupValidationError
    cg_dir = repo_root / "content" / "customgroups"
    if not cg_dir.exists():
        return []
    try:
        cgs = load_dir(cg_dir)
    except CustomGroupValidationError:
        return []
    items = []
    for cg in cgs:
        if cg.released:
            items.append({
                "name": cg.name,
                "version": cg.version or "1.0.0",
                "description": (cg.description or "").splitlines()[0].strip() if cg.description else "",
            })
    return sorted(items, key=lambda x: x["name"])


_SECTION_COLLECTORS = {
    "bundles": _collect_bundles,
    "third-party-bundles": _collect_third_party_bundles,
    "management-packs": _collect_management_packs,
    "dashboards": _collect_dashboards,
    "supermetrics": _collect_supermetrics,
    "views": _collect_views,
    "reports": _collect_reports,
    "alerts": _collect_alerts,
    "customgroups": _collect_customgroups,
}


# ---------------------------------------------------------------------------
# Table rendering
# ---------------------------------------------------------------------------

def _render_table(items: list[dict]) -> str:
    """Render a Markdown table for a section. Returns empty string if no items."""
    if not items:
        return ""
    lines = [
        "| Name | Version | Description |",
        "|---|---|---|",
    ]
    for item in items:
        name = item["name"].replace("|", "\\|")
        version = item["version"].replace("|", "\\|")
        description = item["description"].replace("|", "\\|")
        lines.append(f"| {name} | {version} | {description} |")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def update_readme(
    readme_path: Path,
    repo_root: Optional[Path] = None,
) -> bool:
    """Regenerate AUTO sections in a README.md file.

    Args:
        readme_path: Path to the README.md to update (in the bundles repo).
        repo_root: Path to the factory repo root. Defaults to the package parent.

    Returns:
        True if the file was modified, False if no changes were needed.
    """
    if repo_root is None:
        repo_root = _REPO_ROOT

    readme_path = Path(readme_path)
    if not readme_path.exists():
        raise FileNotFoundError(f"README not found: {readme_path}")

    content = readme_path.read_text(encoding="utf-8")
    original = content

    def _replace(m: re.Match) -> str:
        open_marker = m.group(1)   # <!-- AUTO:START <section> -->
        section_name = m.group(2)
        close_marker = m.group(4)  # <!-- AUTO:END -->

        collector = _SECTION_COLLECTORS.get(section_name)
        if collector is None:
            # Unknown section, leave unchanged
            return m.group(0)

        items = collector(repo_root)
        table = _render_table(items)
        if table:
            body = f"\n{table}"
        else:
            body = ""
        return f"{open_marker}{body}{close_marker}"

    updated = _MARKER_RE.sub(_replace, content)
    if updated != original:
        readme_path.write_text(updated, encoding="utf-8")
        return True
    return False


# ---------------------------------------------------------------------------
# Display-name helper (mirrors builder.py)
# ---------------------------------------------------------------------------
_ACRONYMS = frozenset({
    "vks", "vm", "vms", "sm", "sms", "vcf", "cpu", "gpu",
    "ram", "mem", "ha", "drs", "nsx", "esxi", "vcsa",
})


def _slug_to_display_name(slug: str) -> str:
    parts = slug.replace("_", "-").split("-")
    result = []
    for part in parts:
        if not part:
            continue
        if part.lower() in _ACRONYMS:
            result.append(part.upper())
        else:
            result.append(part.capitalize())
    return " ".join(result)


# ---------------------------------------------------------------------------
# Phase 3, release-manifest-driven README generation
# ---------------------------------------------------------------------------

# Canonical display name for each dist subdir.
_SUBDIR_HEADING: dict[str, str] = {
    "bundles":         "Bundles",
    "dashboards":      "Dashboards",
    "views":           "Views",
    "supermetrics":    "Super Metrics",
    "customgroups":    "Custom Groups",
    "reports":         "Reports",
    "management-packs": "Management Packs",
}

# Ordered iteration order for factory-native section rendering.
_SUBDIR_ORDER = [
    "bundles",
    "dashboards",
    "views",
    "supermetrics",
    "customgroups",
    "reports",
    "management-packs",
]

# Third-party subdir heading labels (sub-path -> heading text).
_THIRD_PARTY_SUBDIR_HEADING: dict[str, str] = {
    "ThirdPartyContent/dashboards": "Dashboards",
    "ThirdPartyContent/bundles":    "Bundles",
}

# Ordered iteration order for third-party sub-sections.
_THIRD_PARTY_SUBDIR_ORDER = [
    "ThirdPartyContent/dashboards",
    "ThirdPartyContent/bundles",
]


def _first_sentence(desc: str) -> str:
    """Return the first sentence of a release description.

    A naive ``desc.split(".")[0]`` truncates at *any* period, including
    periods embedded in URLs (e.g. ``https://knowledge.broadcom.com/...``),
    which are not followed by whitespace. Sentence boundaries are only
    periods followed by whitespace or the end of the string, so URL dots
    (which are always immediately followed by another URL character) are
    never mistaken for a sentence end.
    """
    desc = (desc or "").strip()
    if not desc:
        return ""
    match = re.search(r"\.(?:\s|$)", desc)
    if match:
        return desc[: match.start() + 1].strip()
    # No sentence-ending period found, use the whole description.
    return desc if desc.endswith(".") else desc + "."


def _render_release_table(rows: list[dict]) -> str:
    """Render the per-subdir release table for factory-native content.

    Each row dict has keys: name, released, description, download, install.
    (Version is internal-only; it is not shown in the consumer-facing catalog.)
    Returns empty string if rows is empty.
    """
    if not rows:
        return ""
    lines = [
        "| Name | Released | Description | Download | Install |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        name = str(row.get("name", "")).replace("|", "\\|")
        released = str(row.get("released", "")).replace("|", "\\|")
        description = str(row.get("description", "")).replace("|", "\\|")
        download = str(row.get("download", "")).replace("|", "\\|")
        install = str(row.get("install", "")).replace("|", "\\|")
        lines.append(f"| {name} | {released} | {description} | {download} | {install} |")
    return "\n".join(lines) + "\n"


def _render_third_party_table(rows: list[dict]) -> str:
    """Render the per-subdir release table for third-party content.

    Third-party rows carry additional License and Authors columns read from
    the bundle YAML's ``license:`` and ``author:`` fields.

    Shape: Name | Version | Released | Description | License | Authors | Download | Install

    Returns empty string if rows is empty.
    """
    if not rows:
        return ""
    lines = [
        "| Name | Version | Released | Description | License | Authors | Download | Install |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        name = str(row.get("name", "")).replace("|", "\\|")
        version = str(row.get("version", "")).replace("|", "\\|")
        released = str(row.get("released", "")).replace("|", "\\|")
        description = str(row.get("description", "")).replace("|", "\\|")
        license_val = str(row.get("license", "")).replace("|", "\\|")
        authors = str(row.get("authors", "")).replace("|", "\\|")
        download = str(row.get("download", "")).replace("|", "\\|")
        install = str(row.get("install", "")).replace("|", "\\|")
        lines.append(
            f"| {name} | {version} | {released} | {description} "
            f"| {license_val} | {authors} | {download} | {install} |"
        )
    return "\n".join(lines) + "\n"


def _load_bundle_yaml_for_release(artifact) -> dict:
    """Load the raw bundle YAML dict for a release artifact, or return {}."""
    try:
        import yaml as _yaml
        data = _yaml.safe_load(artifact.source_path.read_text()) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_pointer_latest_url(zip_path: Path) -> "Optional[str]":
    """If ``zip_path`` is a pointer zip, return its ``latest_release_url``; else None.

    A pointer zip contains a ``pointer.json`` member with
    ``{"type": "sdk-pak-pointer", "latest_release_url": "..."}`` at its root.
    Any zip that is absent, unreadable, or lacks that structure returns None.

    .. deprecated::
        The publish pipeline no longer writes pointer zips to the dist repo.
        SDK MP rows are now rendered via ``_resolve_sdk_pointer_for_artifact``
        which reads the registry directly.  This function is retained as a
        fallback for reading any legacy pointer zips that may still exist in
        the dist repo's ``management-packs/`` directory until the stale-zip
        sweep retires them.
    """
    import json
    import zipfile as _zf
    if not zip_path.exists():
        return None
    try:
        with _zf.ZipFile(zip_path, "r") as zf:
            if "pointer.json" not in zf.namelist():
                return None
            data = json.loads(zf.read("pointer.json").decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if data.get("type") != "sdk-pak-pointer":
            return None
        return data.get("latest_release_url") or None
    except Exception:
        return None


def _is_sdk_adapter_artifact(artifact) -> bool:
    """Return True iff this release artifact's source is under sdk-adapters/."""
    try:
        return artifact.source_path.parent.parent.name == "sdk-adapters"
    except Exception:
        return False


def _resolve_sdk_pointer_for_artifact(artifact) -> "Optional[dict]":
    """Look up managed-paks registry for an SDK adapter artifact.

    Returns the pointer-info dict (same shape as ``_resolve_sdk_mp_pointer``)
    or None if the adapter is not registered.  Does NOT raise, the caller
    falls back to the normal table row if None is returned.
    """
    try:
        from .managed_paks import (
            lookup_by_adapter_name,
            derived_latest_release_url,
            derived_api_latest_url,
        )
        adapter_name = artifact.source_path.parent.name
        pak = lookup_by_adapter_name(adapter_name)
        if pak is None:
            return None
        return {
            "type": "sdk-pak-pointer",
            "adapter_name": pak.name,
            "adapter_kind": pak.adapter_kind,
            "remote": pak.remote,
            "latest_release_url": derived_latest_release_url(pak),
            "api_latest_url": derived_api_latest_url(pak),
            "asset_glob": "*.pak",
        }
    except Exception:
        return None


def _render_sdk_mp_table(rows: list[dict]) -> str:
    """Render the SDK adapter management-packs subsection table.

    Each row has: name, released, description, repo, latest_release_url.

    Schema: Name | Released | Description | Download
    - Name links to the pak's GitHub repo page (living README lives there).
    - Download links to releases/latest (always the current pak).
    No version column, "latest" is evergreen by design.
    Returns empty string if rows is empty.
    """
    if not rows:
        return ""
    lines = [
        "| Name | Released | Description | Download |",
        "|---|---|---|---|",
    ]
    for row in rows:
        raw_name = str(row.get("name", "")).replace("|", "\\|")
        released = str(row.get("released", "")).replace("|", "\\|")
        description = str(row.get("description", "")).replace("|", "\\|")
        repo = str(row.get("repo", ""))
        latest = str(row.get("latest_release_url", ""))
        # Name links to the pak repo page (primary, GitHub renders the pak README there).
        if repo:
            name_cell = f"[{raw_name}]({repo})"
        else:
            name_cell = raw_name
        # Download links to releases/latest (evergreen, never pins a version).
        if latest:
            download_cell = f"[Download latest]({latest})"
        else:
            download_cell = "_not registered_"
        lines.append(f"| {name_cell} | {released} | {description} | {download_cell} |")
    return "\n".join(lines) + "\n"


def _render_release_catalog(
    dist_repo: Path, releases: list, existing_retired_dates: Optional[dict] = None,
) -> str:
    """Render the full release-catalog AUTO section body.

    Produces factory-native per-subdir H2 sections, a Third-Party Content
    H2 section with sub-sections, and a Retired section.

    Args:
        dist_repo: Root of the distribution repo (for mtime lookups and retired/ scan).
        releases:  List of ReleaseDef objects (already loaded, selftest skipped).
        existing_retired_dates: ``{"<subdir>/<zip name>": "YYYY-MM-DD"}`` from
                   the README being regenerated (``_existing_retired_dates``);
                   the second source of a Retired date, after git
                   (``_collect_retired_rows``).

    Returns:
        The markdown body to insert between the AUTO markers (without the markers).
    """
    from .release_builder import _artifact_dest_subdir, _zip_filename

    # Build the set of manifest paths that are deprecated by another manifest.
    # Deprecated releases are shown only in the Retired section, they must not
    # also appear in the active catalog tables.
    deprecated_manifest_paths: set[Path] = set()
    for r in releases:
        for dep_path in r.deprecates:
            deprecated_manifest_paths.add(dep_path.resolve())

    # Group releases by subdir, factory-native, third-party, and SDK MPs separately.
    # SDK adapter (Tier 2) pointer releases are tracked separately from Tier 1
    # management-packs so they can be rendered in a dedicated README subsection.
    by_subdir: dict[str, list] = {s: [] for s in _SUBDIR_ORDER}
    by_third_party: dict[str, list] = {s: [] for s in _THIRD_PARTY_SUBDIR_ORDER}
    sdk_mp_rows: list[dict] = []  # SDK pointer releases, README entry only

    for r in releases:
        # Skip releases that are deprecated by another manifest, they belong
        # only in the Retired section.
        if r.manifest_path.resolve() in deprecated_manifest_paths:
            continue
        for a in r.artifacts:
            if not a.headline:
                continue
            subdir = _artifact_dest_subdir(a)

            # Versionless consumer artifact filename (used for mtime lookup on
            # normal artifacts; SDK pointers have no on-disk zip).
            filename = _zip_filename(r.name)
            zip_path = dist_repo / subdir / filename

            # Release date: prefer the stable release_date field stamped in the
            # manifest at /release time.  Fall back to zip mtime only if the
            # field is absent (pre-existing manifests that were never re-released).
            if r.release_date:
                released_date = r.release_date
            elif zip_path.exists():
                mtime = zip_path.stat().st_mtime
                released_date = (
                    __import__("datetime")
                    .datetime
                    .utcfromtimestamp(mtime)
                    .strftime("%Y-%m-%d")
                )
            else:
                released_date = "-"

            # Description: first sentence of the release manifest description.
            # _first_sentence() treats a period as a sentence boundary only
            # when followed by whitespace or end-of-string, so URLs embedded
            # in the description (e.g. Broadcom KB links) are never split
            # mid-URL.
            first_sentence = _first_sentence(r.description or "")

            # SDK adapter (Tier 2) releases are pointer-only: no zip lives in
            # the dist repo.  Build a dedicated row for the SDK MPs subsection,
            # using registry data for the repo page and latest-release links.
            if _is_sdk_adapter_artifact(a):
                _ptr = _resolve_sdk_pointer_for_artifact(a)
                if _ptr is not None:
                    _repo_url = _ptr["remote"]
                    _latest_url = _ptr["latest_release_url"]
                    sdk_mp_rows.append({
                        "name": r.name,
                        "released": released_date,
                        "description": first_sentence,
                        "repo": _repo_url,
                        "latest_release_url": _latest_url,
                    })
                else:
                    # Registry lookup failed, add a degraded row so the release
                    # still appears rather than silently disappearing.
                    sdk_mp_rows.append({
                        "name": r.name,
                        "released": released_date,
                        "description": first_sentence,
                        "repo": "",
                        "latest_release_url": "",
                    })
                break  # one entry per release

            # Non-SDK artifact: check for a legacy pointer zip on disk
            # (backward-compat fallback until the stale-zip sweep retires it).
            zip_path_on_disk = dist_repo / subdir / filename
            _latest_url_legacy = _extract_pointer_latest_url(zip_path_on_disk)
            if _latest_url_legacy is not None:
                # Legacy pointer zip still present (pre-retirement).
                download_cell = f"[GitHub Release]({_latest_url_legacy})"
                install_cell = "See GitHub Release page"
            else:
                # Normal artifact: local download + install script.
                zip_url = f"{subdir}/{filename}"
                download_cell = f"[Download]({zip_url})"
                if subdir == "management-packs" or subdir.endswith("/management-packs"):
                    install_cell = "UI: Administration → Solutions"
                else:
                    install_cell = "`python3 install.py`"

            if subdir in by_third_party:
                # Third-party row, load license + author from bundle YAML.
                bundle_data = _load_bundle_yaml_for_release(a)
                by_third_party[subdir].append({
                    "name": r.name,
                    "version": r.version,
                    "released": released_date,
                    "description": first_sentence,
                    "license": bundle_data.get("license", "") or "",
                    "authors": bundle_data.get("author", "") or "",
                    "download": download_cell,
                    "install": install_cell,
                })
            else:
                if subdir not in by_subdir:
                    by_subdir[subdir] = []
                by_subdir[subdir].append({
                    "name": r.name,
                    # version is intentionally omitted, internal-only field;
                    # the catalog table does not show version to consumers.
                    "released": released_date,
                    "description": first_sentence,
                    "download": download_cell,
                    "install": install_cell,
                })
            break  # one entry per release (first headline wins for catalog row)

    # Build the retired section.
    retired_rows = _collect_retired_rows(dist_repo, releases, existing_retired_dates)

    # Render factory-native sections.
    parts: list[str] = []
    for subdir in _SUBDIR_ORDER:
        rows = by_subdir.get(subdir, [])
        heading = _SUBDIR_HEADING.get(subdir, subdir.title())
        parts.append(f"\n## {heading}\n")
        table = _render_release_table(rows)
        if table:
            parts.append(table)
        else:
            parts.append("_No releases yet._\n")

        # SDK MP subsection, appended immediately after the Management Packs
        # Tier 1 table so it reads as "Management Packs → SDK Adapters".
        if subdir == "management-packs" and sdk_mp_rows:
            parts.append("\n### SDK Adapter Management Packs\n")
            parts.append(
                "_These management packs are built and released independently "
                "by their own CI pipeline. The pak binary lives on the pak's own "
                "GitHub repo, click the pak name or 'Download latest' to get the "
                "current release. No version is pinned here; the link always "
                "resolves to the latest published release._\n"
            )
            parts.append(_render_sdk_mp_table(sdk_mp_rows))

    # Render third-party section (only if any third-party releases exist).
    has_third_party = any(rows for rows in by_third_party.values())
    if has_third_party:
        parts.append("\n## Third-Party Content\n")
        parts.append(
            "_Content authored by the community and packaged here for convenience. "
            "License and authorship information is shown per item._\n"
        )
        for subdir in _THIRD_PARTY_SUBDIR_ORDER:
            rows = by_third_party.get(subdir, [])
            if not rows:
                continue
            sub_heading = _THIRD_PARTY_SUBDIR_HEADING.get(subdir, subdir.title())
            parts.append(f"\n### {sub_heading}\n")
            table = _render_third_party_table(rows)
            if table:
                parts.append(table)

    # Retired section.
    parts.append("\n## Retired\n")
    if retired_rows:
        lines = [
            "| Name | Subdir | Retired | Reason | Download |",
            "|---|---|---|---|---|",
        ]
        for row in retired_rows:
            name = str(row.get("name", "")).replace("|", "\\|")
            subdir_val = str(row.get("subdir", "")).replace("|", "\\|")
            retired_date = str(row.get("retired_date", "-")).replace("|", "\\|")
            reason = str(row.get("reason", "")).replace("|", "\\|")
            # Download link uses retired/<subdir>/<filename> path.
            zip_name = str(row.get("name", ""))
            download_cell = f"[Download](retired/{subdir_val}/{zip_name})"
            lines.append(f"| {name} | {subdir_val} | {retired_date} | {reason} | {download_cell} |")
        parts.append("\n".join(lines) + "\n")
    else:
        parts.append("_No retired artifacts._\n")

    return "\n" + "".join(parts)


_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# A table cell boundary: a pipe the renderer did not escape.
_CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")


def _today_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def _existing_retired_dates(readme_text: str) -> dict:
    """Dates already recorded in a README's Retired table.

    Reads the ``## Retired`` table of the ``release-catalog`` AUTO section as
    ``_render_release_catalog`` writes it (``| Name | Subdir | Retired |
    Reason | Download |``) and returns ``{"<subdir>/<zip name>": date}`` for
    every row whose date is a ``YYYY-MM-DD``. A README without the section
    or the table gives ``{}``.
    """
    dates: dict = {}
    for m in _MARKER_RE.finditer(readme_text or ""):
        if m.group(2) != "release-catalog":
            continue
        in_retired = False
        for line in m.group(3).splitlines():
            stripped = line.strip()
            if stripped.startswith("## "):
                in_retired = stripped == "## Retired"
                continue
            if not in_retired or not stripped.startswith("|"):
                continue
            cells = [c.strip().replace("\\|", "|") for c in _CELL_SPLIT_RE.split(stripped)]
            # A leading and a trailing pipe give an empty first and last cell.
            if len(cells) < 5:
                continue
            name, subdir, date = cells[1], cells[2], cells[3]
            if name and subdir and _ISO_DATE_RE.fullmatch(date):
                dates[f"{subdir}/{name}"] = date
    return dates


class _RetiredGit:
    """What git knows about the files under ``retired/`` of one dist repo.

    ``committed``: keys (``"<subdir>/<zip name>"``) that are in ``HEAD``.
    ``added``: for those, ``(date, commit)`` of the newest commit that added
    the path under ``retired/``; the date is the committer date in UTC.
    ``shallow``: the clone is shallow, and ``boundary`` holds its boundary
    commits: what such a commit "adds" is only where the history was cut.
    """

    def __init__(self, committed: set, added: dict, shallow: bool, boundary: set):
        self.committed = committed
        self.added = added
        self.shallow = shallow
        self.boundary = boundary


_GIT_C_ESCAPES = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t",
                  "v": "\v", '"': '"', "\\": "\\"}


def _git_unquote(name: str) -> str:
    r"""A path as ``git log --name-only`` prints it, back to the path.

    With ``core.quotePath=false`` git still wraps a name holding a double
    quote, a backslash or a control character in double quotes with C
    escapes (``\"``, ``\\``, ``\t``, ``\NNN`` octal bytes). Any other name
    comes back unchanged, edge spaces included.
    """
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    out = bytearray()
    body = name[1:-1]
    i = 0
    while i < len(body):
        ch = body[i]
        if ch != "\\" or i + 1 >= len(body):
            out += ch.encode("utf-8", "surrogateescape")
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in "01234567":
            j = i + 1
            while j < len(body) and j < i + 4 and body[j] in "01234567":
                j += 1
            out.append(int(body[i + 1:j], 8) & 0xFF)
            i = j
        else:
            out += _GIT_C_ESCAPES.get(nxt, nxt).encode("utf-8", "surrogateescape")
            i += 2
    return out.decode("utf-8", "surrogateescape")


def _git_retired(dist_repo: Path) -> Optional[_RetiredGit]:
    """Ask git about ``retired/`` in *dist_repo*; None when git cannot answer.

    Git cannot answer when there is no ``git`` executable, when *dist_repo*
    is not the top level of a git work tree (a plain directory that merely
    sits inside some other repository is not that repository's business),
    or when a git command fails or times out. A repository with no commits
    answers with nothing committed.

    A move into ``retired/`` counts as an add (rename detection is off), and
    of several adds of one path the newest counts. Only a path that is in
    ``HEAD`` is "committed": a file moved back under ``retired/`` by the
    publish in progress, after an older commit removed it, is not, whatever
    the log says about its past.
    """
    env = dict(os.environ, TZ="UTC", LC_ALL="C")
    base = ["git", "-c", "core.quotePath=false", "-c", "log.showSignature=false"]

    def _run(args: list):
        try:
            return subprocess.run(
                base + args, cwd=str(dist_repo), env=env, capture_output=True,
                text=True, encoding="utf-8", errors="surrogateescape", timeout=60,
            )
        except (OSError, subprocess.SubprocessError):
            return None

    top = _run(["rev-parse", "--show-toplevel"])
    if top is None or top.returncode != 0:
        return None
    try:
        # One trailing newline is git's; the path itself may end in a space.
        top_path = top.stdout[:-1] if top.stdout.endswith("\n") else top.stdout
        if Path(top_path).resolve() != Path(dist_repo).resolve():
            return None
    except (OSError, ValueError):
        return None

    shallow_out = _run(["rev-parse", "--is-shallow-repository"])
    if shallow_out is None or shallow_out.returncode != 0:
        return None
    shallow = shallow_out.stdout.strip() == "true"
    boundary: set = set()
    if shallow:
        where = _run(["rev-parse", "--git-path", "shallow"])
        if where is None or where.returncode != 0:
            return None
        try:
            shallow_file = Path(dist_repo) / where.stdout.rstrip("\n")
            boundary = {ln.strip() for ln in shallow_file.read_text().splitlines() if ln.strip()}
        except OSError:
            return None

    committed: set = set()
    tree = _run(["ls-tree", "-r", "-z", "--name-only", "HEAD", "--", "retired"])
    if tree is None:
        return None
    if tree.returncode == 0:  # non-zero: no commits yet, so nothing is committed
        for path in tree.stdout.split("\x00"):
            if path.startswith("retired/"):
                committed.add(path[len("retired/"):])

    added: dict = {}
    if committed:
        log = _run([
            "log", "--no-renames", "--diff-filter=A", "--name-only",
            "--format=%x00%H %cd", "--date=format-local:%Y-%m-%d", "--", "retired",
        ])
        if log is None or log.returncode != 0:
            return None
        # Newest commit first: the first date seen for a path is its last add.
        for block in log.stdout.split("\x00")[1:]:
            lines = block.split("\n")
            head = lines[0].split(" ")
            if len(head) != 2 or not _ISO_DATE_RE.fullmatch(head[1]):
                continue
            for line in lines[1:]:
                if not line:
                    continue
                path = _git_unquote(line)
                if path.startswith("retired/"):
                    key = path[len("retired/"):]
                    if key in committed:
                        added.setdefault(key, (head[1], head[0]))
    return _RetiredGit(committed, added, shallow, boundary)


def _retired_date(key: str, zip_path: Path, existing_dates: dict,
                  git: Optional[_RetiredGit]) -> str:
    """The Retired date of one file under ``retired/``; see
    ``_collect_retired_rows`` for the order and why."""
    row = existing_dates.get(key)

    def _mtime() -> str:
        return (datetime.datetime
                .fromtimestamp(zip_path.stat().st_mtime, datetime.timezone.utc)
                .strftime("%Y-%m-%d"))

    if git is None:
        return row or _mtime()
    add = git.added.get(key) if key in git.committed else None
    if add and not git.shallow:
        return add[0]
    if row:
        return row
    if add and add[1] not in git.boundary:
        return add[0]  # shallow, but this add is inside the history we have
    if key not in git.committed:
        return _today_utc()
    # Committed, and the commit that added it cannot be seen (cut off by a
    # shallow clone): nothing better than the file itself is left.
    return _mtime()


def _collect_retired_rows(
    dist_repo: Path, releases: list, existing_dates: Optional[dict] = None,
) -> list[dict]:
    """Collect rows for the Retired section.

    Scans retired/<subdir>/ directories.  For each zip, checks whether a
    release manifest's deprecates: list references it (to produce a reason);
    otherwise marks it as "stale: no source release manifest".

    The retired date does not come from the working tree's mtimes when
    anything better is known (a fresh clone stamps every file with the clone
    time, and a publish from one wrote that date into the README: review W2,
    2027-01-01). In order:

    1. the date of the git commit that added the file under ``retired/``,
       when git can answer for *dist_repo*, the file is in ``HEAD`` and the
       clone is not shallow. This is first, ahead of the README, so a date
       an earlier publish derived from an mtime is corrected, not kept;
    2. the date the README already records for that file
       (``existing_dates``, keyed ``"<subdir>/<zip name>"``). First in a
       shallow clone and where there is no git: there it is the only record;
    3. in a shallow clone, the git add date when that commit is inside the
       history the clone has (not its boundary commit, which "adds"
       everything);
    4. today (UTC), when *dist_repo* is a git work tree and the file is not
       in ``HEAD``: it is being retired by the publish in progress, and
       that is the date its commit will carry. A file an old commit once
       held under ``retired/`` and later removed is not in ``HEAD`` either;
    5. the file's mtime (UTC), when git cannot answer, or the add is cut
       off by a shallow clone and no README row exists.
    """
    from .release_builder import _artifact_dest_subdir, _zip_filename
    from .releases import load_release

    # Build a reverse map: zip filename -> deprecating release name.
    # Register both the versionless name and the legacy versioned name so the
    # map works regardless of when the deprecated zip was published.
    deprecated_by: dict[str, str] = {}
    for r in releases:
        if not r.deprecates:
            continue
        for dep_manifest_path in r.deprecates:
            try:
                dep_rel = load_release(dep_manifest_path)
            except Exception:
                continue
            for a in dep_rel.artifacts:
                if not a.headline:
                    continue
                subdir = _artifact_dest_subdir(a)
                versionless_name = _zip_filename(dep_rel.name)
                versioned_name = f"{dep_rel.name}-{dep_rel.version}.zip"
                for filename in (versionless_name, versioned_name):
                    deprecated_by[f"{subdir}/{filename}"] = r.name

    retired_dir = dist_repo / "retired"
    if not retired_dir.exists():
        return []

    existing_dates = existing_dates or {}
    git: Optional[_RetiredGit] = None
    git_asked = False

    rows = []
    all_subdirs = list(_SUBDIR_ORDER) + list(_THIRD_PARTY_SUBDIR_ORDER)
    for subdir in all_subdirs:
        sub_retired = retired_dir / subdir
        if not sub_retired.exists():
            continue
        for zip_path in sorted(sub_retired.glob("*.zip")):
            key = f"{subdir}/{zip_path.name}"
            if not git_asked:
                git = _git_retired(dist_repo)  # once, and only when a row needs it
                git_asked = True
            retired_date = _retired_date(key, zip_path, existing_dates, git)
            reason = (
                f"deprecated by {deprecated_by[key]!r}"
                if key in deprecated_by
                else "stale: no source release manifest"
            )
            rows.append({
                "name": zip_path.name,
                "subdir": subdir,
                "retired_date": retired_date,
                "reason": reason,
            })
    return rows


def update_readme_release(
    readme_path: Path,
    dist_repo: Path,
    releases: list,
) -> bool:
    """Regenerate the ``release-catalog`` AUTO section in a README.md.

    Unlike ``update_readme()`` (which reads from factory repo content flags),
    this function builds the catalog from a pre-loaded list of ReleaseDef
    objects (from the publish orchestrator) and looks up zip mtime from
    the dist repo. A Retired row's date comes from git where git can say,
    else from the date this README already records (``_collect_retired_rows``).

    The README must contain:

        <!-- AUTO:START release-catalog -->
        ...
        <!-- AUTO:END -->

    Content outside the markers is preserved verbatim.

    Args:
        readme_path: Path to the README.md in the dist repo.
        dist_repo:   Root of the dist repo (for mtime + retired/ lookups).
        releases:    List of ReleaseDef objects (selftest fixture excluded).

    Returns:
        True if the file was modified, False if unchanged.

    Raises:
        FileNotFoundError: if readme_path does not exist.
        ValueError:        if no ``release-catalog`` AUTO marker is found.
    """
    readme_path = Path(readme_path)
    if not readme_path.exists():
        raise FileNotFoundError(f"README not found: {readme_path}")

    content = readme_path.read_text(encoding="utf-8")
    original = content

    # Check marker exists.
    if "<!-- AUTO:START release-catalog -->" not in content:
        raise ValueError(
            f"No '<!-- AUTO:START release-catalog -->' marker found in {readme_path}. "
            f"Add the marker pair to enable auto-generation."
        )

    catalog_body = _render_release_catalog(
        dist_repo, releases, existing_retired_dates=_existing_retired_dates(content),
    )

    def _replace(m: re.Match) -> str:
        section_name = m.group(2)
        if section_name != "release-catalog":
            return m.group(0)
        open_marker = m.group(1)
        close_marker = m.group(4)
        return f"{open_marker}{catalog_body}{close_marker}"

    updated = _MARKER_RE.sub(_replace, content)
    if updated != original:
        readme_path.write_text(updated, encoding="utf-8")
        return True
    return False
