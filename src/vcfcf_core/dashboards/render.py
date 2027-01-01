"""Render in-memory models to the wire formats VCF Operations expects.

View definitions are XML (`content.xml`); dashboards are JSON
(`dashboard/dashboard.json`). Both formats were learned by reverse
engineering an export from a live VCF Ops 9 instance plus reference
content from the AriaOperationsContent and operations_dashboards
GitHub repos.

This module deliberately produces the *minimum viable* shape, only
the fields the importer demonstrably needs for the v1 widget set
(ResourceList + View) and a list-style view definition. Every other
property is omitted, defaulted, or left empty.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import time
import uuid
from typing import Callable, Iterable, Mapping, Optional
from xml.sax.saxutils import escape

from .loader import (
    Dashboard, DashboardValidationError, Interaction, MetricSpec, ViewDef, ViewColumn, ViewTimeWindow, Widget,
    WidgetResourceRef,
    SubjectFilterCondition,
    MetricChartConfig, ScoreboardConfig, TextDisplayConfig,
    HealthChartConfig, ParetoAnalysisConfig,
    AlertListConfig, ProblemAlertsListConfig,
    HeatmapConfig, HeatmapTab, HeatmapColorThreshold,
    PropertyListConfig, ResourceRelationshipAdvancedConfig,
    _UUID_RE as _VIEW_UUID_RE,
    _COLUMN_SORT_CRITERIA,
    _COLUMN_OMITTABLE,
    _USAGE_ORDER,
    DASHBOARD_TIME_RANGES, METRIC_OMIT_KEYS, WIDGET_OMIT_KEYS, WIDGET_STATE_SELF_TOKEN,
)


class UnresolvedDashboardNavigationError(ValueError):
    """A widget's ``navigations:`` entry names a dashboard (or a receiving
    widget on it) that is not among the dashboards the renderer was given.

    The product imports a dangling target without complaint and the jump
    then goes nowhere, so the renderer refuses instead. Pass every
    dashboard a target may resolve to through ``known_dashboards``.
    """


class WidgetResourceShapeError(DashboardValidationError):
    """A rendered widget ``config.resource`` mixes the array and object forms.

    Product rule (every stock widget on 9.0.2 and 9.1.1): an array element
    is ``{id, name}``; a single object is ``{resourceId, resourceName}``. An
    array element keyed ``resourceId`` imports and draws, then makes the
    exporter throw ``JSONObject["id"] not found`` and drop every dashboard of
    that owner from the export while the export task reports FINISHED. See
    knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.
    """


class UnresolvedViewReferenceError(ValueError):
    """A View widget names a view that is neither loaded nor a raw UUID.

    Raised by the renderer instead of writing the bare name into
    ``viewDefinitionId`` (the product accepts the import and then reports
    "view does not exist" for the widget, see
    ``knowledge/lessons/dashboard-import-without-views-corrupts-refs.md``).
    """


def adapter_kind_prefix(adapter_kind: str) -> str:
    """The six-character numeric prefix that leads every ``resourceKindId``.

    ``"0020"`` plus the adapter-kind key length as two digits (``VMWARE``
    -> ``002006``, ``unifi_controller`` -> ``002016``), identical to the
    server's ``IdGeneratorUtil.toID``. Used by pinned View / Scoreboard
    widgets, Heatmap ``groupBy.id`` and (via ``summary_bind``) Summary-tab
    bindings.

    This replaced a closed table harvested from reference bundles, which
    broke every render naming an adapter kind outside it (an SDK pak's own
    kind). Every harvested entry (VMWARE 002006, Container 002009,
    CASAdapter 002010, NSXTAdapter 002011, KubernetesAdapter 002017,
    VMWARE_INFRA_HEALTH 002019, VrAdapter 002009) matches the formula, as
    do all 363 resource kinds on the devel instance
    (knowledge/context/api-surface/summary_dashboard_assignment.md). In the
    reference corpus (files and nested pak/zip members) 50 of 51 adapter
    kinds match; the one exception is a vendor typo in the DellEMC
    OpenManage Enterprise pak (``002015`` for the 18-character
    ``DELLEMCOME_ADAPTER``), outranked by the server's own generator and
    the 363-kind devel check.

    Lives here rather than in summary_bind so the sdk-buildkit's flat copy
    of this module (dashboard_render.py) needs no extra sibling.

    Unverified above 99 characters (the ``004null`` groupBy form hints at a
    three-digit length encoding server-side), and ASCII keys are assumed:
    Python ``len`` counts code points where Java counts UTF-16 units.
    Raises ``ValueError`` for an empty key, a non-ASCII key, or one longer
    than 99 characters rather than guess.
    """
    if not adapter_kind:
        raise ValueError("resourceKindId prefix: adapter kind is empty")
    if not adapter_kind.isascii():
        raise ValueError(
            f"resourceKindId prefix: adapter kind {adapter_kind!r} is not "
            f"ASCII; the length encoding is only verified for ASCII keys"
        )
    if len(adapter_kind) > 99:
        raise ValueError(
            f"resourceKindId prefix: adapter kind {adapter_kind!r} is "
            f"{len(adapter_kind)} characters; the encoding is only "
            f"verified for the two-digit length field (at most 99)"
        )
    return f"0020{len(adapter_kind):02d}"

# When a self-provider View (or ProblemAlertsList) widget is pinned to a leaf
# resource kind, one where no single resource carries the kind name as its
# display name, the importer cannot resolve "entries.resource[name=<kind>]"
# because the resource doesn't exist under that name on the instance.  The
# correct container to pin to is the adapter's world singleton, which always
# exists.  This table maps (adapter_kind, leaf_resource_kind) to the
# (container_adapter_kind, container_resource_kind, container_resource_name)
# that the importer CAN resolve.
#
# Evidence: VCFAutomation dashboard pins Views to "Automation World"; idps-
# planner pins to "vSphere World"; AppOSUCP pins to "Universe".  In every
# confirmed working case the resource entry name matches an actual resource
# display name on the target instance.
#
# Extend this table when new leaf kinds are pinned:
#   key:   (adapter_kind, leaf_resource_kind)
#   value: (container_adapter_kind, container_resource_kind, container_resource_name)
_VIEW_PIN_CONTAINER: dict[tuple[str, str], tuple[str, str, str]] = {
    # VMWARE leaf kinds → vSphere World container
    ("VMWARE", "HostSystem"):        ("VMWARE", "vSphere World", "vSphere World"),
    ("VMWARE", "VirtualMachine"):    ("VMWARE", "vSphere World", "vSphere World"),
    ("VMWARE", "Datastore"):         ("VMWARE", "vSphere World", "vSphere World"),
    ("VMWARE", "ClusterComputeResource"): ("VMWARE", "vSphere World", "vSphere World"),
    ("VMWARE", "Datacenter"):        ("VMWARE", "vSphere World", "vSphere World"),
    # World singletons pass through unchanged (no entry needed, the helper
    # falls back to (adapter_kind, resource_kind, resource_kind) for unknowns)
}

# World singletons whose DISPLAY NAME differs from their kind key. The
# importer resolves `entries.resource[].name` against resource display
# names, never kind keys: live-verified 2026-08-26 on devel 9.1.1 with two
# throwaway dashboards pinned to NSXTAdapter/NSXT World, name "NSX World"
# materialized in ~2 min with a concrete resourceId, name "NSXT World" never
# materialized (isLoading: true, skeleton config). See
# knowledge/context/wire-formats/dashboard_view_pin_resolution.md.
#
#   key:   (adapter_kind, resource_kind)      value: display name
#
# "NSX World" is live-verified on 9.1.1; "Automation World" and
# "License Usage" come from the public VCF License Consumption Overview
# export (entries.resource[].name) and the VCFAutomation reference
# dashboard. An author can override any of these, or supply a name for an
# unlisted kind, with `pin: {..., name: <display name>}`.
_WORLD_DISPLAY_NAME: dict[tuple[str, str], str] = {
    ("NSXTAdapter", "NSXT World"): "NSX World",
    ("CASAdapter", "CAS World"): "Automation World",
    ("VMWARE_INFRA_HEALTH", "LICENSE_USAGE_WORLD"): "License Usage",
}

# NOTE on nested config.resource.traversalSpecId (removed enrichment,
# 2026-07-13): an earlier revision of this module carried a
# `_VIEW_PIN_TRAVERSAL_SPEC` table that filled in a known-good traversal
# spec string (e.g. "vSphere Hosts and Clusters-VMWARE-vSphere World") for
# self-provider pinned View/ProblemAlertsList widgets keyed on the
# *container* resource (adapter_kind, resource_kind). That was wrong: a
# traversal spec constrains the VIEW SUBJECT's hierarchy, not just the pin
# container, so container-keyed injection misfires whenever a view's
# subject isn't in the hierarchy the spec describes. Concretely,
# `content/dashboards/vks_core_consumption.yaml` pins a View to VMWARE/
# vSphere World, but the view's subject
# (`content/views/vks_core_consumption_by_vcenter.yaml`) is
# `VMwareAdapter Instance`, not in the "Hosts and Clusters" hierarchy the
# spec traverses, and the checked-in WORKING export of that exact widget
# (`knowledge/context/exports/working_dashboards.json` ~L412-424) carries
# an EMPTY nested `traversalSpecId`. Emitting the spec string there would
# have been a wire-format regression on real, shipped, working content.
#
# Decision: emit `config.resource.traversalSpecId: ""` unconditionally.
# Binding is provided by `selfProvider` + the bound `resource` entry, not
# by this field. Evidence an empty string is itself proven-working (not a
# fallback/downgrade): the vendor's own "ESXi Host Details Dashboard.json"
# ships five pinned View widgets with an empty nested traversalSpecId; our
# own checked-in VKS working export (cited above) does the same; and the
# api-explorer's content-import round-trips succeeded either way. No
# evidence anywhere shows the spec string is REQUIRED for a pin to bind,
# only that one vendor export (Cluster Performance 2.0.json) happens to
# carry one for a widget whose view subject IS in the Hosts-and-Clusters
# hierarchy. If a future visual QA pass shows a specific widget failing to
# scope data without a spec string, add a narrowly-scoped, evidence-backed
# mechanism then (keyed on view subject, not container), not a blanket
# container-keyed table.
#
# Evidence: knowledge/context/api-surface/dashboard_selfprovider_pin_wire_format.md


def _resolve_view_pin(
    adapter_kind: str,
    resource_kind: str,
    name: str = "",
) -> tuple[str, str, str]:
    """Return (container_adapter_kind, container_resource_kind, container_resource_name)
    for a self-provider View/ProblemAlertsList widget pin.

    The name is what the importer resolves (``entries.resource[name=...]``
    against resource DISPLAY names, live-verified 2026-08-26; a name that
    is not a display name never binds). Resolution order:

    1. explicit ``name`` (the YAML ``pin.name`` override), used verbatim
       with the authored kind (world singletons only: the loader rejects a
       name on a leaf kind in _VIEW_PIN_CONTAINER, unverified live);
    2. leaf kinds registered in _VIEW_PIN_CONTAINER, redirected to their
       world-singleton container (no resource carries a leaf kind key as
       its display name);
    3. world singletons whose display name differs from the kind key
       (_WORLD_DISPLAY_NAME);
    4. otherwise the kind key, which is the display name for the common
       world singletons (vSphere World, ComplianceWorld, VRMS World, ...).
    """
    if name:
        return (adapter_kind, resource_kind, name)
    container = _VIEW_PIN_CONTAINER.get((adapter_kind, resource_kind))
    if container is not None:
        return container
    display = _WORLD_DISPLAY_NAME.get((adapter_kind, resource_kind))
    if display is not None:
        return (adapter_kind, resource_kind, display)
    # World/singleton convention: the resource's display name equals the kind
    # name (e.g., ComplianceWorld resource is named "ComplianceWorld").
    return (adapter_kind, resource_kind, resource_kind)


def _self_provider_pin_container(
    w: "Widget",
    cfg_adapter_kind: str = "",
    cfg_resource_kind: str = "",
) -> tuple[str, str, str] | None:
    """Resolve the container pin for a self-provider widget.

    Prefers an explicit ``w.pin`` (the generic ``pin:`` YAML block used by
    View/ProblemAlertsList), an explicit pin is always honored, whatever
    kind it names.

    Falls back to the widget's own declared ``adapter_kind``/
    ``resource_kind`` (e.g. a self-provider HealthChart's
    ``health_chart_config``) ONLY when that kind already resolves to itself
    through ``_resolve_view_pin``, i.e. it's already a world/singleton
    container (`vSphere World`, `ComplianceWorld`, etc.), not a leaf kind
    that `_resolve_view_pin` would redirect (e.g. VMWARE `HostSystem` →
    `vSphere World`). There is no vendor evidence for silently world-pinning
    a self-provider HealthChart authored on a leaf kind, that redirect is
    only proven for View/ProblemAlertsList widgets carrying an *explicit*
    `pin:` block. Without this gate, a future self-provider HealthChart on a
    leaf kind (any `mode`) would silently become world-pinned with no basis.

    Returns None when no pin applies (not self-provider, no resource kind
    declared, or an implicit leaf-kind fallback that isn't gated), the
    caller keeps the historic ``resource: []`` shape in that case.
    """
    if w.pin:
        return _resolve_view_pin(w.pin.adapter_kind, w.pin.resource_kind, w.pin.name)
    if cfg_adapter_kind and cfg_resource_kind:
        resolved = _resolve_view_pin(cfg_adapter_kind, cfg_resource_kind)
        _, resolved_kind, _ = resolved
        if resolved_kind == cfg_resource_kind:
            return resolved
    return None


# ---------------- View definition (XML) ----------------

def _subject_filter_json(groups: list[list["SubjectFilterCondition"]]) -> str:
    """Render a ViewDef.subject_filter (OR-of-AND groups) to the vendor JSON
    string that goes verbatim into a SubjectType ``filter="..."`` attribute.

    Key order per condition object mirrors the vendor ``VM Network Top
    Talkers`` fixture exactly (``condition``, ``transform``, ``metricKey``,
    ``metricValue``, ``businessHours``, ``filterType``), see
    SubjectFilterCondition docstring in loader.py for the citation and the
    caveat that vendor key order otherwise varies (not schema-significant).
    """
    def _cond_dict(c: "SubjectFilterCondition") -> dict:
        d: dict = {"condition": c.condition}
        if c.transform is not None:
            d["transform"] = c.transform
        d["metricKey"] = c.metric_key
        d["metricValue"] = {"isStringMetric": c.is_string_metric, "value": c.value}
        if c.business_hours is not None:
            d["businessHours"] = c.business_hours
        d["filterType"] = c.filter_type
        return d

    payload = [[_cond_dict(c) for c in group] for group in groups]
    return json.dumps(payload, separators=(",", ":"))


def _xml_property(name: str, value: str, localization_key: Optional[str] = None) -> str:
    if localization_key:
        return (
            f'<Property localizationKey="{escape(localization_key, {chr(34): "&quot;"})}"'
            f' name="{escape(name, {chr(34): "&quot;"})}"'
            f' value="{escape(value, {chr(34): "&quot;"})}"/>'
        )
    return f'<Property name="{escape(name, {chr(34): "&quot;"})}" value="{escape(value, {chr(34): "&quot;"})}"/>'


# The platform's ViewDef Localization Property `key` attribute is XSD-capped
# at maxLength=64 (`#AnonType_keyPropertyLocaleLocalizationViewDefViewsContent`).
# This helper is dormant for view columns today (displayName carries no
# localizationKey, see the module docstring note near _xml_column below),
# but the twin in vcfcf_managementpacks/sdk_builder.py hit a real 69-char
# key that aborted a whole colocated content/reports/ batch. Capped here too
# so this class of bug can't resurface if column localizationKeys are ever
# re-enabled or this helper reused elsewhere. See the 2026-07-10 addendum in
# knowledge/context/investigations/sdk_pak_content_import_gap.md.
_LOCALIZATION_KEY_MAX_LEN = 64


def _cap_localization_key(key: str, max_len: int = _LOCALIZATION_KEY_MAX_LEN) -> str:
    """Deterministically shorten *key* to at most *max_len* chars.

    A blind truncate risks two long attribute keys colliding on the same
    truncated prefix, Java properties would then silently keep only the
    last-written line, dropping a column's localized label. To preserve
    uniqueness, an over-length key is shortened to a prefix of the original
    plus an underscore and an 8-hex-char SHA-1 digest of the *full* original
    key, so two keys sharing a long common prefix still diverge in their
    hash suffix.
    """
    if len(key) <= max_len:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
    prefix_len = max_len - len(digest) - 1  # -1 for the separating "_"
    return f"{key[:prefix_len]}_{digest}"


def _attribute_to_localization_key(attribute: str) -> str:
    """Convert an attribute key to a Java-properties-compatible localizationKey.

    The localizationKey is used in both the rendered view XML (on the
    displayName Property element) and the content.properties bundle, so they
    must match exactly.

    Removes the 'Super Metric|' prefix, replaces '|' with '_', spaces with '_',
    and strips non-(alphanumeric/hyphen/underscore) characters. The result is
    capped at ``_LOCALIZATION_KEY_MAX_LEN`` chars (platform XSD maxLength=64);
    see ``_cap_localization_key``.

    Examples:
        "VCF-CF Compliance|score"       → "VCF-CF_Compliance_score"
        "Summary|total_hosts"           → "Summary_total_hosts"
        "Super Metric|sm_abc123"        → "sm_abc123"
    """
    key = attribute
    if key.startswith("Super Metric|"):
        key = key[len("Super Metric|"):]
    key = key.replace("|", "_").replace(" ", "_")
    key = "".join(c for c in key if c.isalnum() or c in "-_")
    return _cap_localization_key(key)


def _num_str(v) -> str:
    """A YAML number as the wire string: ints stay integral (``25``, not
    ``25.0``), floats use Python's repr."""
    return str(v)


def _drop_omitted(props: list[str], omit: Iterable[str]) -> list[str]:
    """Remove the Properties a column's ``omit:`` names (YAML field names,
    mapped to wire names by ``_COLUMN_OMITTABLE``). An empty ``omit`` is
    the identity, so every historical render is untouched."""
    wire = {w for name in omit for w in _COLUMN_OMITTABLE[name]}
    if not wire:
        return props
    keep = []
    for p in props:
        m = re.match(r'<Property(?: localizationKey="[^"]*")? name="([^"]+)"', p)
        if m and m.group(1) in wire:
            continue
        keep.append(p)
    return keep


def _xml_buckets_control(view: ViewDef) -> str:
    """Emit the buckets-control XML element for distribution views.

    Historical shapes are unchanged: dynamic -> isDynamic +
    dynamicCalcFunction; fixed -> isDynamic, minValue, maxValue,
    bucketCount. The 2026-11-12 fidelity fields only add Properties when
    the YAML sets them: an explicit ``count`` in dynamic mode, an explicit
    ``calc_function`` in fixed mode, ``ranges`` (bucketInfos, which also
    drops the implicit bucketCount and pins SIMPLEMAXMIN, the vendor
    pairing) and ``is_sum``. Wire format:
    knowledge/context/wire-formats/view_fidelity_wire_format.md §Buckets.
    """
    from .loader import BucketsConfig
    b = view.buckets or BucketsConfig()
    is_sum = (
        f'<Property name="isSum" value="{_bool_str(b.is_sum)}"/>'
        if b.is_sum is not None else ""
    )
    if b.is_dynamic:
        count = f'<Property name="bucketCount" value="{b.count}"/>' if b.count_set else ""
        return (
            '<Control id="buckets-control_id_1" type="buckets-control" visible="false">'
            '<Property name="isDynamic" value="true"/>'
            f'<Property name="dynamicCalcFunction" value="{escape(b.calc_function, {chr(34): "&quot;"})}"/>'
            f"{count}{is_sum}"
            "</Control>"
        )
    else:
        calc = ""
        if b.ranges:
            calc = '<Property name="dynamicCalcFunction" value="SIMPLEMAXMIN"/>'
        elif b.calc_function_set:
            calc = f'<Property name="dynamicCalcFunction" value="{escape(b.calc_function, {chr(34): "&quot;"})}"/>'
        count = (
            f'<Property name="bucketCount" value="{b.count}"/>'
            if (not b.ranges or b.count_set) else ""
        )
        infos = ""
        if b.ranges:
            items = []
            for r in b.ranges:
                color = (
                    _xml_property("bucketColor", r.color) if r.color is not None else ""
                )
                items.append(
                    "<Item><Value>"
                    + _xml_property("startValue", _num_str(r.start))
                    + _xml_property("endValue", _num_str(r.end))
                    + color
                    + "</Value></Item>"
                )
            infos = '<Property name="bucketInfos"><List>' + "".join(items) + "</List></Property>"
        return (
            '<Control id="buckets-control_id_1" type="buckets-control" visible="false">'
            '<Property name="isDynamic" value="false"/>'
            f'<Property name="minValue" value="{b.min_value}"/>'
            f'<Property name="maxValue" value="{b.max_value}"/>'
            f"{count}{calc}{infos}{is_sum}"
            "</Control>"
        )


def _xml_time_interval_selector(view: ViewDef, control_id: str = "time-interval-selector_id_1") -> str:
    """Emit the time-interval-selector Control.

    When ``view.time_window`` is set the control uses those values.
    Otherwise falls back to the prior default (HOURS/24).

    ``startPeriod``/``endPeriod`` (FB-011): the vendor wire format pairs
    ``advancedTimeMode=true`` with a ``startPeriod``/``endPeriod`` range,
    across the full reference corpus (250+ time-interval-selector controls
    surveyed) the *only* control with ``advancedTimeMode=true`` carries
    ``startPeriod=PREVIOUS``/``endPeriod=NOW`` ("vSphere Cluster HA
    Admission Control status", View - Set 3.xml, ViewDef
    fc64c67a-d5b0-4a03-a10b-767b9b247120). No vendor evidence of
    advancedTimeMode=true without a range, or of a range value other than
    PREVIOUS/NOW. We therefore default start_period/end_period to
    PREVIOUS/NOW whenever advanced_time_mode is true and the author left
    them unset, advanced mode with no defined range is the leading
    suspect for the "View request timed out" bug this control produced
    (knowledge/context/feedback_queue.md FB-011). Authors may still set
    explicit values in time_window.start_period/end_period to override.
    The properties are omitted entirely when advanced_time_mode is false,
    matching every non-advanced vendor control observed.

    The control always sits at the top of the <Controls> block.
    See knowledge/context/wire-formats/view_column_wire_format.md §Per-column transformations.
    """
    if view.time_window is not None:
        tw = view.time_window
        adv = "true" if tw.advanced_time_mode else "false"
        unit = escape(tw.unit, {chr(34): "&quot;"})
        count = str(tw.count)
        start_period = tw.start_period
        end_period = tw.end_period
        if tw.advanced_time_mode:
            start_period = start_period or "PREVIOUS"
            end_period = end_period or "NOW"
    else:
        adv = "false"
        unit = "HOURS"
        count = "24"
        start_period = None
        end_period = None
    period_props = ""
    if adv == "true":
        period_props = (
            f'<Property name="startPeriod" value="{escape(start_period, {chr(34): "&quot;"})}"/>'
            f'<Property name="endPeriod" value="{escape(end_period, {chr(34): "&quot;"})}"/>'
        )
    return (
        f'<Control id="{control_id}" type="time-interval-selector" visible="false">'
        f'<Property name="advancedTimeMode" value="{adv}"/>'
        f'<Property name="unit" value="{unit}"/>'
        f'<Property name="count" value="{count}"/>'
        f'{period_props}'
        f'</Control>'
    )


def _xml_transformations_block(view: ViewDef) -> str:
    """Build the <Property name="transformations"> XML block.

    List views use CURRENT. Trend views use NONE + TREND, and optionally
    FORECAST when forecast_days > 0. Authors may also supply an explicit
    transformations list via the YAML.
    """
    if view.transformations:
        items = "".join(
            f'<Item value="{escape(t, {chr(34): "&quot;"})}"/>'
            for t in view.transformations
        )
        return f'<Property name="transformations"><List>{items}</List></Property>'
    if view.data_type == "trend":
        # NONE = raw data points; TREND = trend line; FORECAST = projection
        transforms = ["NONE", "TREND"]
        if view.forecast_days and view.forecast_days > 0:
            transforms.append("FORECAST")
        items = "".join(f'<Item value="{t}"/>' for t in transforms)
        return f'<Property name="transformations"><List>{items}</List></Property>'
    # Default: CURRENT (list and distribution views)
    return '<Property name="transformations"><List><Item value="CURRENT"/></List></Property>'


def _xml_instanced_group_item(view: ViewDef, col) -> str:
    """Render an instanced-group driver or member column Item.

    Wire format ground truth (RULE-016 read-only vendor reference):
      reference/references/vmbro_vcf_operations_vcommunity/Management Pack/content/reports/
        ESXi Host License Information vCommunity.xml:36-222 (Licensing, no driver displayName)
        ESXi Packages.xml:36-146                            (Packages, driver has displayName)
        Windows Services vCommunity.xml:36-188              (Guest OS|Services, driver has displayName)

    Driver Item property order (all three files, identical):
      objectType, attributeKey="Instance Name", rollUpCount="0",
      isInstancedGroup="true", showInstanceName, instanceGroupName,
      keepInstanceSummary, [displayName]
    The License view's driver omits displayName; the other two include it
    ("Instance" / "Service"). Since this loader always has a non-empty
    display_name (required field on every ViewColumn), always emitting it
    matches the two-of-three observed variant and is harmless, VCF Ops
    accepts a displayName on the driver as evidenced by those exports.

    Member Item property order (all three files, identical):
      objectType, attributeKey, isStringAttribute, adapterKind, resourceKind,
      [rollUpType, metric columns only, e.g. "NONE" for Remaining Days;
       property columns (isProperty=true) omit rollUpType entirely],
      rollUpCount="0", [transformExpression], transformations=[CURRENT],
      isProperty, [color bounds], displayName, addTimestampAsColumn="false",
      isShowRelativeTimestamp="false".

    AMBIGUITY: whether rollUpType-omission-for-properties is specific to
    this pak's instanced-group columns or a broader vCommunity-pak-wide
    convention (ESXi Host Details vCommunity.xml:44-76 shows the same
    omission on a *non*-instanced property column) was not resolved here,
    out of scope for this instanced-group capability. Only the
    instanced-group code path below mirrors it; the generic
    _xml_attribute_item() path is untouched.

    Non-CURRENT transformations on member columns (2026-07-10 follow-up,
    Codex P2 on PR #46): a full survey of every isInstancedGroup Item across
    all reference/references/vmbro_* content/reports/*.xml files found
    additional vendor evidence beyond the three files above,
    "View - Set 4.xml" (same vmbro_vcf_operations_vcommunity pak) bundles
    several *other* instanced-group views whose member columns use MAX,
    TRANSFORM_EXPRESSION, and TIMESTAMP:
      "Windows CPU Usage", cpu:0|Percent.DPC.Time, transform=MAX,
        rollUpType="NONE", plus yellowBound/orangeBound/redBound/
        ascendingRange color bounds (same shape this function already
        supports).
      "Linux Disk Performance", diskio:dm-0|read.time,
        transform=TRANSFORM_EXPRESSION, transformExpression=
        "(current-first)/60000" emitted as a sibling Property
        **immediately before** the transformations Property (same
        ordering as the generic _xml_attribute_item() path),
        rollUpType="NONE".
      "VM Snapshots List", diskspace:262|snapshot:snapshot-1|accessTime,
        transform=TIMESTAMP, rollUpType="NONE", no extra sibling
        properties (matches the generic path's TIMESTAMP handling).
    Critically, **every** non-property instanced-group member column found
    in this wider survey, CURRENT, MAX, TRANSFORM_EXPRESSION, and
    TIMESTAMP alike, carries rollUpType="NONE". There is no vendor
    evidence anywhere in the corpus for a non-"NONE" rollUpType on an
    instanced-group member column; the previous "AVG" fallback for
    non-CURRENT/NONE transforms here was an unproven guess (not vendor
    evidence) and is corrected below.

    No vendor example of PERCENTILE or TIME_POINT on an instanced-group
    member column was found anywhere in the surveyed corpus (both DO
    appear on plenty of *non*-instanced columns in the same files, so
    their absence here is not merely "these files don't use that
    transformation", it's specific to instanced-group columns). Per the
    framework's no-silent-downgrade posture, `ViewDef._validate_column`
    rejects both on instanced_group member columns rather than guessing
    their wire shape.
    """
    ig = col.instanced_group
    props = [_xml_property("objectType", "RESOURCE")]
    if ig.is_driver:
        props.append(_xml_property("attributeKey", "Instance Name"))
        props.append(_xml_property("rollUpCount", "0"))
        # Driver sort (2026-11-12): the vendor position is right after
        # rollUpCount, before isInstancedGroup (vCommunity 0.8.1 "ESXi
        # Network Interfaces", sortCriteria=true on the GROUP_net driver).
        if col.sort is not None:
            props.append(_xml_property("sortCriteria", _COLUMN_SORT_CRITERIA[col.sort]))
        props.append(_xml_property("isInstancedGroup", "true"))
        props.append(_xml_property("showInstanceName", "true" if ig.show_instance_name else "false"))
        props.append(_xml_property("instanceGroupName", ig.name))
        props.append(_xml_property("keepInstanceSummary", "true" if ig.keep_instance_summary else "false"))
        props.append(_xml_property("displayName", col.display_name))
        props = _drop_omitted(props, col.omit)
        return "<Item><Value>" + "".join(props) + "</Value></Item>"

    # Member column.
    props.append(_xml_property("attributeKey", col.attribute))
    # preferredUnitId, same field/YAML convention as the generic column
    # path (`col.unit` / `unit:` in YAML), same emission position
    # (immediately after attributeKey, before isStringAttribute). Vendor-
    # confirmed on an instanced-group member column: reference/references/
    # vmbro_vcf_operations_vcommunity/Management Pack/content/reports/
    # View - Set 4.xml:22141-22150 ("VM Snapshots List") carries
    # attributeKey="diskspace:262|snapshot:snapshot-1|used",
    # preferredUnitId="gb" in this exact position. That vendor item also
    # carries an `id` attribute (an export-time internal reference) between
    # attributeKey and preferredUnitId, which the factory deliberately
    # omits (see prior instanced-group review).
    if col.unit:
        props.append(_xml_property("preferredUnitId", col.unit))
    props.append(_xml_property("isStringAttribute", "true" if col.is_string_attribute else "false"))
    # adapterKind/resourceKind are the view's own subject kind, matching
    # every observed instanced-group member column (all three cited files
    # carry the same adapterKind/resourceKind as their <SubjectType>). On a
    # multi-subject view they are omitted unless the column names a
    # subject (see _column_kind_binding).
    props.extend(_xml_kind_binding_props(view, col))
    transform = (col.transformation or "CURRENT").upper()
    if col.roll_up_type is not None:
        # Explicit roll-up (2026-11-12) replaces the default below.
        props.append(_xml_property("rollUpType", col.roll_up_type))
        if col.roll_up_unit is not None:
            props.append(_xml_property("rollUpUnit", col.roll_up_unit))
    elif not col.is_property:
        # Every non-property instanced-group member column found in the
        # vendor survey, CURRENT, MAX, TRANSFORM_EXPRESSION, TIMESTAMP,
        # carries rollUpType="NONE" (see docstring). No vendor evidence
        # supports a different rollUpType here for any transformation.
        props.append(_xml_property("rollUpType", "NONE"))
    props.append(_xml_property(
        "rollUpCount", str(col.roll_up_count) if col.roll_up_count is not None else "0"
    ))
    # transformExpression is a sibling Property emitted immediately before
    # the transformations block, matches both the generic column path
    # ordering and the vendor's "Linux Disk Performance" instanced example
    # (see docstring). PERCENTILE/TIME_POINT companion properties are not
    # handled here: ViewDef._validate_column rejects those transformations
    # on instanced_group member columns before render is ever reached.
    if transform == "TRANSFORM_EXPRESSION" and col.transform_expression:
        props.append(_xml_property("transformExpression", col.transform_expression))
    props.append(
        f'<Property name="transformations"><List><Item value="{escape(transform, {chr(34): "&quot;"})}"/></List></Property>'
    )
    # Member sort (2026-11-12): same position as a generic column, after
    # transformations and before isProperty (9.1.1 built-in instanced
    # views, e.g. stats|Interface:eth0|TxDroppedPPS under GROUP_stats).
    if col.sort is not None:
        props.append(_xml_property("sortCriteria", _COLUMN_SORT_CRITERIA[col.sort]))
    props.append(_xml_property("isProperty", "true" if col.is_property else "false"))

    def _bound_str(v) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, float):
            return str(v)
        return str(v)

    has_yellow = col.yellow_bound is not None
    has_orange = col.orange_bound is not None
    has_red = col.red_bound is not None
    if has_yellow:
        props.append(_xml_property("yellowBound", _bound_str(col.yellow_bound)))
    if has_orange:
        props.append(_xml_property("orangeBound", _bound_str(col.orange_bound)))
    if has_red:
        props.append(_xml_property("redBound", _bound_str(col.red_bound)))
    if col.ascending_range is not None:
        props.append(_xml_property("ascendingRange", "true" if col.ascending_range else "false"))
    if col.use_symptom_thresholds is not None:
        props.append(_xml_property("useSymptomThresholds", _bool_str(col.use_symptom_thresholds)))

    props.append(_xml_property("displayName", col.display_name))
    props += _xml_timestamp_props(col)
    props = _drop_omitted(props, col.omit)
    return "<Item><Value>" + "".join(props) + "</Value></Item>"


def _xml_timestamp_props(col) -> list[str]:
    """addTimestampAsColumn and isShowRelativeTimestamp, historically both
    ``false``; ``add_timestamp_as_column`` / ``show_relative_timestamp``
    override the value, ``omit:`` drops the Property."""
    ats = col.add_timestamp_as_column
    rel = col.show_relative_timestamp
    return [
        _xml_property("addTimestampAsColumn", _bool_str(bool(ats))),
        _xml_property("isShowRelativeTimestamp", _bool_str(bool(rel))),
    ]


def _xml_time_segment_item(col) -> str:
    """Render a time-segment ("Interval Breakdown") pseudo-column.

    Exactly the nine Properties, in the order, of the vendor export in
    reference/docs/extracted/view-time-segment/ (column 0 of the
    ``VCF Licensing Overtime`` list view). No adapterKind/resourceKind,
    no rollUpType, no transformations, no isProperty, no
    addTimestampAsColumn/isShowRelativeTimestamp: the segment column is
    not a metric column and the export carries none of them.
    """
    ts = col.time_segment
    props = [
        _xml_property("objectType", "RESOURCE"),
        _xml_property("attributeKey", "Interval Breakdown"),
        _xml_property("rollUpCount", "0"),
        _xml_property("sortCriteria", "false"),
        _xml_property("isTimeSegment", "true"),
        _xml_property("breakdownBy", ts.breakdown_by),
        _xml_property("startingOnUnit", ts.starting_on_unit),
        _xml_property("startingOnCount", str(ts.starting_on_count)),
        _xml_property("displayName", col.display_name),
    ]
    return "<Item><Value>" + "".join(props) + "</Value></Item>"


def _column_kind_binding(view: ViewDef, col) -> tuple[str, str] | None:
    """The (adapterKind, resourceKind) a column's Item should bind to, or
    None to emit neither Property.

    On the product the two per-column Properties are a kind FILTER: a bound
    column renders null on rows of every other subject kind. Vendor
    multi-subject views leave the shared columns unbound and bind only the
    columns that belong to one kind (not necessarily the first). Wire
    format: knowledge/context/wire-formats/view_column_wire_format.md.

    - Single-subject view: bind to the one kind (unchanged, byte-identical
      to the historical output).
    - Multi-subject view (2+ `subjects:`): unbound by default; bound to
      `col.subject` when the author set one (the loader has already checked
      it is one of the view's subjects).
    """
    if len(view.subject_kinds) > 1:
        return col.subject.key if col.subject is not None else None
    return (view.adapter_kind, view.resource_kind)


def _xml_kind_binding_props(view: ViewDef, col) -> list[str]:
    binding = _column_kind_binding(view, col)
    if binding is None:
        return []
    return [_xml_property("adapterKind", binding[0]), _xml_property("resourceKind", binding[1])]


# View-column super metric cross-reference, supermetric:"<name>". Token
# case-insensitive, quoted name case-sensitive. See _xml_attribute_item.
#
# The GATE regex is deliberately wider than the REF regex. Anything that
# looks like an SM reference (optional ``@``, any case, optional whitespace
# before the colon, quoted or not) enters the SM branch, where only the
# well-formed shape resolves and everything else is a hard error. Without
# the wide gate a loose spelling (``supermetric: "X"``, ``supermetric:X``)
# falls through to the plain-metric branch and ships as a literal
# attributeKey with rollUpType AVG, while ``vcfcf_packaging.deps._is_sm_ref``
# (prefix-only, lowercased) has already waved it through as an SM ref:
# green audit, blank column (review of #146, WARNING 1).
#
# ``@supermetric:"X"`` (the formula-form token) is accepted in a column as
# well-formed: deps.py already treats it as an SM reference, so the two
# stay in agreement and the ``@`` is forgiven the same way token case is.
_SM_COLUMN_PREFIX_RE = re.compile(r"(?i:@?supermetric)\s*:")
_SM_COLUMN_REF_RE = re.compile(r'''(?i:@?supermetric):["'](.+?)["']$''')

# ``(view, sm_name) -> uuid | None``: per-view super metric resolution
# (issue #270). See render_view_def_fragments.
SmResolver = Callable[[ViewDef, str], Optional[str]]


def _column_attribute_key(
    view: ViewDef,
    raw: str,
    where: str,
    sm_map: dict[str, str] | None = None,
    sm_scope_active: bool = False,
    bundle_context: str | None = None,
    sm_resolver: "SmResolver | None" = None,
) -> tuple[str, str]:
    """``(attributeKey, default rollUpType)`` for a column attribute: a
    ``supermetric:"<name>"`` resolved to ``Super Metric|sm_<uuid>``, a bare
    ``sm_<uuid>`` prefixed, anything else verbatim. ``where`` names the
    column in errors (``column 3``, ``additional column 0``). Shared by
    ``columns:`` and distribution ``additional_columns:``, so both resolve a
    name the same way."""
    # Super metric columns live in their own namespace and need the
    # "Super Metric|sm_<uuid>" attributeKey form, bare "sm_<uuid>"
    # renders as a blank column in the UI. Reference: exported views
    # from the sentania/AriaOperationsContent VCF License Consumption
    # bundle. Super metric columns also use rollUpType=NONE, not AVG.
    if _SM_COLUMN_PREFIX_RE.match(raw):
        # Author wrote supermetric:"<name>", resolve to sm_<uuid> using
        # the SM name map built from supermetrics/ YAML at render time.
        # The token is matched case-insensitively (issue #146): the loader
        # and vcfcf_packaging.deps._is_sm_ref already lowercase before
        # comparing, so a mis-cased token such as SuperMetric:"X" passed
        # every gate and reached the wire as a literal attributeKey, a
        # blank column with no diagnostic. The captured NAME stays
        # case-sensitive: SM display names are exact, only the token
        # spelling is forgiving (same boundary as SM_CROSSREF_RE in
        # vcfcf_supermetrics.crossref).
        m = _SM_COLUMN_REF_RE.match(raw)
        if m:
            sm_name = m.group(1)
            if sm_resolver is not None:
                # Per-view resolution (issue #270): the caller scopes the
                # name to the view's own content set. An ambiguous name is
                # the resolver's ValueError, re-raised with the column.
                try:
                    sm_id = sm_resolver(view, sm_name)
                except ValueError as exc:
                    raise ValueError(
                        f'View "{view.name}" {where}: {exc}'
                    ) from exc
            else:
                sm_id = (sm_map or {}).get(sm_name)
            if sm_id:
                attribute_key = f"Super Metric|sm_{sm_id}"
            else:
                if sm_resolver is not None:
                    raise ValueError(
                        f'View "{view.name}" {where} references super metric '
                        f'"{sm_name}" which could not be resolved to a UUID in '
                        f"the view's own content set or the factory set."
                    )
                if sm_scope_active:
                    ctx = bundle_context or "(unknown bundle)"
                    raise ValueError(
                        f'View "{view.name}" references super metric "{sm_name}" '
                        f"which is not in the bundle scope for {ctx!r}. "
                        f"Either add the SM to the bundle's `supermetrics:` manifest "
                        f"list, or remove the reference from the view."
                    )
                raise ValueError(
                    f'View "{view.name}" {where} references super metric '
                    f'"{sm_name}" which could not be resolved to a UUID. '
                    f"Ensure the SM YAML exists in content/supermetrics/ and "
                    f"has a valid id field."
                )
        else:
            raise ValueError(
                f'View "{view.name}" {where} has malformed supermetric '
                f'reference: {raw!r}. Expected supermetric:"<name>" '
                f"(quoted, no space after the colon)."
            )
        roll_up_type = "NONE"
    elif raw.startswith("sm_"):
        attribute_key = f"Super Metric|{raw}"
        roll_up_type = "NONE"
    elif raw.startswith("Super Metric|"):
        attribute_key = raw
        roll_up_type = "NONE"
    else:
        attribute_key = raw
        roll_up_type = "AVG"
    return attribute_key, roll_up_type


def _xml_attribute_item(
    view: ViewDef,
    col,
    idx: int,
    sm_map: dict[str, str] | None = None,
    sm_scope_active: bool = False,
    bundle_context: str | None = None,
    sm_resolver: "SmResolver | None" = None,
) -> str:
    # Instanced-group columns (driver + member) have their own wire shape,
    # distinct from every other column kind rendered below. Handle them
    # first and return early. See InstancedGroupSpec in loader.py for the
    # vendor XML citations this mirrors.
    if getattr(col, "instanced_group", None) is not None:
        return _xml_instanced_group_item(view, col)
    if getattr(col, "time_segment", None) is not None:
        return _xml_time_segment_item(col)

    attribute_key, roll_up_type = _column_attribute_key(
        view, col.attribute, f"column {idx}", sm_map, sm_scope_active,
        bundle_context, sm_resolver,
    )
    props = [
        _xml_property("objectType", "RESOURCE"),
        _xml_property("attributeKey", attribute_key),
    ]
    if col.unit:
        props.append(_xml_property("preferredUnitId", col.unit))
    props.append(_xml_property("isStringAttribute", "true" if col.is_string_attribute else "false"))
    # adapterKind/resourceKind: the one subject kind on a single-subject
    # view; on a multi-subject view omitted (column resolves against every
    # kind) unless the column names a subject. See _column_kind_binding.
    props.extend(_xml_kind_binding_props(view, col))
    # Roll-up: the historical AVG/NONE + count 1 unless the YAML sets
    # roll_up_type / roll_up_unit / roll_up_count (2026-11-12). rollUpUnit
    # sits between rollUpType and rollUpCount, the vendor order.
    if col.roll_up_type is not None:
        roll_up_type = col.roll_up_type
    props.append(_xml_property("rollUpType", roll_up_type))
    if col.roll_up_unit is not None:
        props.append(_xml_property("rollUpUnit", col.roll_up_unit))
    props.append(_xml_property(
        "rollUpCount", str(col.roll_up_count) if col.roll_up_count is not None else "1"
    ))
    # Per-column transformation block.
    # Trend views retain the view-level stacked list (NONE/TREND/FORECAST);
    # all other view types get a per-column single-item transformations block.
    if view.data_type == "trend":
        props.append(_xml_transformations_block(view))
    else:
        # Emit per-transformation sibling properties BEFORE the transformations
        # block (matches exported order: knowledge/context/wire-formats/view_column_wire_format.md).
        transform = (col.transformation or "CURRENT").upper()
        if transform == "PERCENTILE" and col.percentile is not None:
            props.append(_xml_property("percentile", str(col.percentile)))
        if transform == "TRANSFORM_EXPRESSION" and col.transform_expression:
            props.append(_xml_property("transformExpression", col.transform_expression))
        if transform == "TIME_POINT":
            # Three required siblings: metricToRelateWith, localizedMetricToRelateWith,
            # operatorToRelateWith. Wire format confirmed by ops-recon 2026-05-27
            # (12 live uses). See knowledge/context/wire-formats/view_column_wire_format.md.
            if col.metric_to_relate_with:
                props.append(_xml_property("metricToRelateWith", col.metric_to_relate_with))
            if col.localized_metric_to_relate_with:
                props.append(_xml_property("localizedMetricToRelateWith", col.localized_metric_to_relate_with))
            if col.operator_to_relate_with:
                props.append(_xml_property("operatorToRelateWith", col.operator_to_relate_with))
        props.append(
            f'<Property name="transformations">'
            f'<List><Item value="{escape(transform, {chr(34): "&quot;"})}"/></List>'
            f'</Property>'
        )
    # Default sort (issue #175): after transformations, before isProperty,
    # the vendor position. true = ascending, false = descending; absent =
    # no sort. Wire format: knowledge/context/wire-formats/
    # dashboard_sort_color_default_summary_rows.md §#175.
    if getattr(col, "sort", None) is not None:
        props.append(_xml_property("sortCriteria", _COLUMN_SORT_CRITERIA[col.sort]))
    props.append(_xml_property("isProperty", "true" if col.is_property else "false"))
    # Color bound Properties, emitted between isProperty and displayName
    # in order: yellow, orange, red, ascendingRange.
    # See knowledge/context/wire-formats/view_column_wire_format.md §Per-column color thresholds.
    def _bound_str(v) -> str:
        """Coerce a bound value to its wire-format string representation."""
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, float):
            # Preserve sub-integer notation as observed in real exports (e.g. ".1")
            return str(v)
        return str(v)

    has_yellow = col.yellow_bound is not None
    has_orange = col.orange_bound is not None
    has_red = col.red_bound is not None

    if has_yellow:
        props.append(_xml_property("yellowBound", _bound_str(col.yellow_bound)))
    if has_orange:
        props.append(_xml_property("orangeBound", _bound_str(col.orange_bound)))
    if has_red:
        props.append(_xml_property("redBound", _bound_str(col.red_bound)))
    # ascendingRange: emitted whenever set. A string-only red_bound
    # (property-match) column historically could not set it (the loader
    # rejected it); since 2026-11-12 it may set true, the dominant vendor
    # shape, which renders here.
    if col.ascending_range is not None:
        props.append(_xml_property("ascendingRange", "true" if col.ascending_range else "false"))
    # useSymptomThresholds: after the bounds, before displayName (vendor
    # order, vCommunity 0.8.1 "VM CPU Utilization").
    if col.use_symptom_thresholds is not None:
        props.append(_xml_property("useSymptomThresholds", _bool_str(col.use_symptom_thresholds)))

    # displayName is emitted as a plain name/value Property with no
    # localizationKey.  Real VCF Ops exports (brockpeterson_operations_dashboards,
    # AriaOperationsContent, every reference checked) never carry a
    # localizationKey on displayName.  Emitting one caused collision for
    # transformed columns of the same metric (e.g. cpu|demandPct → AVG, MAX,
    # P95 all resolved to "cpu_demandPct"), making them indistinguishable in
    # environments that honour localizationKey.  The factory's content.properties
    # files are empty, so the key served no purpose anyway.
    props.append(_xml_property("displayName", col.display_name))
    props += _xml_timestamp_props(col)
    # Trend views additionally carry a forecastDays attribute on each metric
    if view.data_type == "trend" and view.forecast_days and view.forecast_days > 0:
        props.append(_xml_property("forecastDays", str(view.forecast_days)))
    props = _drop_omitted(props, col.omit)
    return "<Item><Value>" + "".join(props) + "</Value></Item>"


def _xml_additional_column_item(
    view: ViewDef,
    col,
    idx: int = 0,
    sm_map: dict[str, str] | None = None,
    sm_scope_active: bool = False,
    bundle_context: str | None = None,
    sm_resolver: "SmResolver | None" = None,
) -> str:
    """One metadata ``distributionAdditionalColumns`` Item (YAML
    ``additional_columns:``). Vendor order (vCommunity 0.8.1 "VM Disk
    Latency Distribution", "VM with RDM disks"): objectType, attributeKey,
    [preferredUnitId], localizedAttributeName, isStringAttribute,
    adapterKind, resourceKind, [rollUpType], rollUpCount, [percentile],
    [transformations], [sortCriteria], isProperty, displayName,
    [isShowRelativeTimestamp]. Optional Properties render only when the
    YAML sets them; rollUpCount defaults to 0, the only vendor value.
    A ``supermetric:"<name>"`` attribute resolves exactly as in a
    ``columns:`` entry (the loader rejects the raw key forms here); its
    rollUpType still renders only when the YAML sets one."""
    attribute_key, _ = _column_attribute_key(
        view, col.attribute, f"additional column {idx}", sm_map,
        sm_scope_active, bundle_context, sm_resolver,
    )
    props = [
        _xml_property("objectType", "RESOURCE"),
        _xml_property("attributeKey", attribute_key),
    ]
    if col.unit:
        props.append(_xml_property("preferredUnitId", col.unit))
    props.append(_xml_property("localizedAttributeName", col.localized_attribute_name))
    props.append(_xml_property("isStringAttribute", _bool_str(col.is_string_attribute)))
    props.extend(_xml_kind_binding_props(view, col))
    if col.roll_up_type is not None:
        props.append(_xml_property("rollUpType", col.roll_up_type))
    props.append(_xml_property(
        "rollUpCount", str(col.roll_up_count) if col.roll_up_count is not None else "0"
    ))
    if col.transformation is not None:
        transform = col.transformation.upper()
        if transform == "PERCENTILE" and col.percentile is not None:
            props.append(_xml_property("percentile", str(col.percentile)))
        props.append(
            f'<Property name="transformations"><List><Item value="{escape(transform, {chr(34): "&quot;"})}"/></List></Property>'
        )
    if col.sort is not None:
        props.append(_xml_property("sortCriteria", _COLUMN_SORT_CRITERIA[col.sort]))
    props.append(_xml_property("isProperty", _bool_str(col.is_property)))
    props.append(_xml_property("displayName", col.display_name))
    if col.show_relative_timestamp is not None:
        props.append(_xml_property("isShowRelativeTimestamp", _bool_str(col.show_relative_timestamp)))
    props = _drop_omitted(props, col.omit)
    return "<Item><Value>" + "".join(props) + "</Value></Item>"


def _render_summary_infos(view: ViewDef) -> str:
    """Render the summaryInfos XML block: one ``<Item>`` per summary row,
    in authored order, inside a single ``summaryInfos`` List (issue #168;
    vendor shape in knowledge/context/wire-formats/
    dashboard_sort_color_default_summary_rows.md). A one-row view renders
    byte-identical to the pre-#168 single-row output."""
    if not view.summary:
        return ""
    items = []
    for row in view.summary:
        indexes = row.column_indexes
        if indexes is None:
            indexes = list(range(len(view.columns)))
        idx_items = "".join(f'<Item value="{i}"/>' for i in indexes)
        items.append(
            '<Item><Value>'
            f'{_xml_property("displayName", row.display_name)}'
            f'{_xml_property("aggregation", row.aggregation)}'
            f'<Property name="attributeIndexes"><List>{idx_items}</List></Property>'
            '</Value></Item>'
        )
    return '<Property name="summaryInfos"><List>' + "".join(items) + '</List></Property>'


def _bool_str(v: bool) -> str:
    return "true" if v else "false"


def _xml_pagination_control(view: ViewDef) -> str:
    """pagination-control: start 0, size ``page_size`` (historically 500);
    empty when the view omits it (vCommunity 0.8.1 trend and list views
    ship without one)."""
    if "pagination" in view.omit:
        return ""
    size = view.page_size if view.page_size is not None else 500
    return (
        '<Control id="pagination-control_id_1" type="pagination-control" visible="true">'
        '<Property name="start" value="0"/>'
        f'<Property name="size" value="{size}"/>'
        "</Control>"
    )


def _xml_metadata_control(
    view: ViewDef,
    sm_map: dict[str, str] | None = None,
    sm_scope_active: bool = False,
    bundle_context: str | None = None,
    sm_resolver: "SmResolver | None" = None,
) -> str:
    """metadata control. Historical bytes when no fidelity field is set:
    maxPointsCount 5000, hideObjectNameColumn, listTopResultSize -1,
    includeResourceCreationTime false. ``distribution_color`` adds
    distributionColor after maxPointsCount and ``additional_columns`` adds
    distributionAdditionalColumns last (vendor order); ``omit:`` drops the
    whole control or includeResourceCreationTime. Wire format:
    knowledge/context/wire-formats/view_fidelity_wire_format.md §Metadata."""
    if "metadata" in view.omit:
        return ""
    max_points = view.max_points_count if view.max_points_count is not None else 5000
    top_n = view.top_n if view.top_n is not None else -1
    color = (
        _xml_property("distributionColor", view.distribution_color)
        if view.distribution_color is not None else ""
    )
    irct = ""
    if "include_resource_creation_time" not in view.omit:
        irct = (
            '<Property name="includeResourceCreationTime" '
            f'value="{_bool_str(bool(view.include_resource_creation_time))}"/>'
        )
    addl = ""
    if view.additional_columns:
        addl = (
            '<Property name="distributionAdditionalColumns"><List>'
            + "".join(
                _xml_additional_column_item(
                    view, c, i, sm_map, sm_scope_active, bundle_context, sm_resolver
                )
                for i, c in enumerate(view.additional_columns)
            )
            + "</List></Property>"
        )
    return (
        '<Control id="metadata_id_1" type="metadata" visible="false">'
        f'<Property name="maxPointsCount" value="{max_points}"/>'
        f"{color}"
        f'<Property name="hideObjectNameColumn" value="{_bool_str(view.hide_object_name)}"/>'
        f'<Property name="listTopResultSize" value="{top_n}"/>'
        f"{irct}{addl}"
        "</Control>"
    )


def _render_view_def_fragment(
    view: ViewDef,
    sm_map: dict[str, str] | None = None,
    sm_scope_active: bool = False,
    bundle_context: str | None = None,
    sm_resolver: "SmResolver | None" = None,
) -> str:
    items = "".join(
        _xml_attribute_item(
            view, c, i, sm_map, sm_scope_active, bundle_context, sm_resolver
        )
        for i, c in enumerate(view.columns)
    )

    # Shared header elements.
    # DEF-018: <Title> and <Description> are emitted as plain elements with
    # NO localizationKey attribute. VCF Ops 8.18's server-side view importer
    # (ViewDefinitionDataServiceImpl.validate) hard-rejects a ViewDef whose
    # Title/Description carry a localizationKey that has no backing
    # content.properties bundle in the SAME import unit, and our
    # content-import zips (dist/**/Views.zip, built by
    # vcfcf_dashboards/packager.py) ship no localization properties files at
    # all. 9.1 tolerates the dangling reference and falls back to the inline
    # text, which is what masked this for 9.1-only testing. Reference-corpus
    # scan (all zips under reference/references/, including nested zips):
    # 934 Title/Description elements total, 14 carry localizationKey, and
    # every one of those 14 lives in an import unit that also ships
    # resources/content.properties in the same unit (e.g.
    # AriaOperationsContent/VM Encryption Reporting/Views.zip,
    # AriaOperationsContent/Cost Reporting/Cost Reporting.zip::Views.zip, and
    # four brockpeterson_operations_dashboards view zips). Zero vendor units
    # carry the key without a bundle, localizationKey on Title/Description
    # is bundle-coupled, never dangling. Our content-import zips ship no
    # properties bundle, so this renderer emits plain elements to match. The
    # one place a matching content.properties bundle IS
    # shipped (vcfcf_managementpacks/sdk_builder.py's per-view
    # content/reports/<slug>/resources/content.properties) no longer needs
    # the localizationKey to resolve anything since the inline text is
    # always present; it is left in place as a harmless, already-populated
    # resources/ subdirectory (spec A3 still wants that directory non-empty).
    desc_elem = f'<Description>{escape(view.description)}</Description>'
    # Optional SubjectType metric/property filter, applied identically to
    # both the "descendant" and "self" SubjectType elements (matches the
    # vendor corpus, which always carries the same filter= value on both).
    if view.subject_filter:
        filter_json = _subject_filter_json(view.subject_filter)
        filter_attr = f' filter="{escape(filter_json, {chr(34): "&quot;"})}"'
    else:
        filter_attr = ""
    # One descendant+self pair per subject kind, in authored order. Vendor
    # multi-subject views carry exactly this shape (descendant then self
    # per kind, kinds in sequence): reference/docs/extracted/
    # view-multi-subject/. A single-subject view emits the same two
    # elements it always has.
    # `types:` (2026-11-12) narrows or reorders the pair per kind; the
    # default is descendant then self.
    subject_types = "".join(
        f'<SubjectType adapterKind="{escape(ak, {chr(34): "&quot;"})}"{filter_attr} resourceKind="{escape(rk, {chr(34): "&quot;"})}" type="{t}"/>'
        for ak, rk, types in view.subject_type_entries
        for t in types
    )
    # <SubjectsGroupBy> sits after the SubjectTypes, before <Usage>
    # (vCommunity 0.8.1 "VM Shares by RP"; 14 built-in list views).
    group_by = ""
    if view.group_by is not None:
        group_by = (
            f'<SubjectsGroupBy adapterKind="{escape(view.group_by.adapter_kind, {chr(34): "&quot;"})}"'
            f' resourceKind="{escape(view.group_by.resource_kind, {chr(34): "&quot;"})}"/>'
        )
    # <Usage>: the YAML subset, always in the product's own order.
    usage_values = (
        [u for u in _USAGE_ORDER if u in view.usage] if view.usage is not None
        else list(_USAGE_ORDER)
    )
    header = (
        f'<ViewDef id="{view.id}">'
        f'<Title>{escape(view.name)}</Title>'
        + desc_elem
        + subject_types
        + group_by
        + "".join(f"<Usage>{u}</Usage>" for u in usage_values)
    )

    # Time-interval control appears in all view types.
    # Uses view.time_window when set, otherwise defaults to HOURS/24.
    time_control = _xml_time_interval_selector(view)

    # Attributes-selector is common to all view types
    attr_control = (
        '<Control id="attributes-selector_id_1" type="attributes-selector" visible="false">'
        f'<Property name="attributeInfos"><List>{items}</List></Property>'
        "</Control>"
    )

    if view.data_type == "distribution":
        # Distribution view: buckets-control instead of pagination/summary
        buckets_ctrl = _xml_buckets_control(view)
        metadata_ctrl = _xml_metadata_control(
            view, sm_map, sm_scope_active, bundle_context, sm_resolver
        )
        # No pagination control unless page_size asks for one (vendor
        # order: buckets, pagination, metadata).
        pagination_ctrl = _xml_pagination_control(view) if view.page_size is not None else ""
        controls = (
            "<Controls>"
            + time_control
            + attr_control
            + buckets_ctrl
            + pagination_ctrl
            + metadata_ctrl
            + "</Controls>"
        )
        data_provider = '<DataProviders><DataProvider dataType="distribution-view" id="distribution-view_id_1"/></DataProviders>'
        presentation = f'<Presentation type="{escape(view.presentation, {chr(34): "&quot;"})}"/>'

    elif view.data_type == "trend":
        # Trend view: pagination-control (same as list), no summary
        pagination_ctrl = _xml_pagination_control(view)
        metadata_ctrl = _xml_metadata_control(
            view, sm_map, sm_scope_active, bundle_context, sm_resolver
        )
        controls = (
            "<Controls>"
            + time_control
            + attr_control
            + pagination_ctrl
            + metadata_ctrl
            + "</Controls>"
        )
        data_provider = '<DataProviders><DataProvider dataType="trend-view" id="trend-view_id_1"/></DataProviders>'
        presentation = f'<Presentation type="{escape(view.presentation, {chr(34): "&quot;"})}"/>'

    else:
        # List view (default): pagination-control + optional summary row
        summary = _render_summary_infos(view)
        # Re-render attr_control with summary inline (summary belongs inside
        # attributes-selector for list views per the wire format)
        attr_control = (
            '<Control id="attributes-selector_id_1" type="attributes-selector" visible="false">'
            f'<Property name="attributeInfos"><List>{items}</List></Property>'
            f'{summary}'
            "</Control>"
        )
        pagination_ctrl = _xml_pagination_control(view)
        metadata_ctrl = _xml_metadata_control(
            view, sm_map, sm_scope_active, bundle_context, sm_resolver
        )
        controls = (
            "<Controls>"
            + time_control
            + attr_control
            + pagination_ctrl
            + metadata_ctrl
            + "</Controls>"
        )
        data_provider = '<DataProviders><DataProvider dataType="list-view" id="list-view_id_1"/></DataProviders>'
        presentation = f'<Presentation type="{escape(view.presentation, {chr(34): "&quot;"})}"/>'

    return header + controls + data_provider + presentation + "</ViewDef>"


def render_view_def_fragments(
    views: list[ViewDef],
    sm_map: Optional[Mapping[str, str]] = None,
    bundle_context: Optional[str] = None,
    owning_adapter_kind: Optional[str] = None,
    owning_resource_kind: Optional[str] = None,
    sm_scope_active: bool = False,
    sm_resolver: "SmResolver | None" = None,
) -> str:
    """Render one or more ViewDefs into bare ``<ViewDef>...</ViewDef>``
    fragments (no ``<?xml?>`` prolog, no ``<Content><Views>`` wrapper).

    This is the shared building block behind :func:`render_views_xml`. It
    also lets callers that need to co-bundle ViewDefs inside another
    document's ``<Content>`` element (e.g. ``vcfcf_managementpacks``
    embedding a report's referenced views in the same ``<Content>`` as its
    ``<ReportDef>``, matching the vendor TVS pak shape, see
    ``knowledge/context/investigations/sdk_pak_content_import_gap.md``)
    reuse the exact same rendering path as standalone view subdirs, instead
    of hand-rolling a second XML emitter that could drift.

    Args:
        views: ViewDef objects to render.
        sm_map: Super metric name to uuid map used to resolve
            ``supermetric:"<name>"`` column references. The caller builds it;
            this module never looks for SM YAML on disk. The factory's
            ``vcfcf_supermetrics.loader.sm_id_map`` produces it from a bundle
            or pak scope. None is an empty map. A render whose views come from
            more than one content set uses ``sm_resolver`` instead.
        sm_scope_active: Bundle-scoped mode. Any ``supermetric:"<name>"``
            reference absent from ``sm_map`` raises ``ValueError`` with a
            message naming the view, the reference, and the bundle context.
            When False (native, unscoped mode) an unresolved reference is
            still an error, worded for the repo tree.
        bundle_context: Human-readable bundle name used in scoped-mode error
            messages (e.g. ``'"idps-planner" (factory_native=False)'``).
            Ignored when ``sm_scope_active`` is False.
        owning_adapter_kind: When provided (alongside ``owning_resource_kind``),
            emit an additional ``<SubjectType>`` element on every ViewDef
            binding the view to the pak's owning adapter namespace.  Required
            for the platform's content importer to file the view under the
            owning adapter; without it the importer drops the view silently.
            Spec ref: knowledge/context/cleanroom-spec/spec/18-pak-content-bundle.md §A2.
        owning_resource_kind: The "World" ResourceKind for the owning adapter
            (the type=1 ResourceKind in describe.xml by convention).  Must be
            supplied together with ``owning_adapter_kind``; ignored when
            ``owning_adapter_kind`` is None.
        sm_resolver: Per-view resolution, ``(view, name) -> uuid | None``,
            for a render whose views come from more than one content set
            (issue #270: a third-party view's column must bind to its own
            project's SM, not a same-named factory one). When given it is
            the only source; ``sm_map`` must then be None. ``None`` from it
            is an unresolved reference (``ValueError``); a ``ValueError``
            it raises (an ambiguous name) is re-raised naming the column.
            ``vcfcf_core.supermetrics.column_resolver.SmColumnResolver.uuid_for``
            is the implementation.

    Returns:
        Concatenated ``<ViewDef>...</ViewDef>`` fragments (no wrapper).

    Raises:
        ValueError: when a ``supermetric:"<name>"`` column references an SM
            not present in ``sm_map`` (or that ``sm_resolver`` does not
            resolve, or reports as ambiguous).
    """
    if sm_resolver is not None and sm_map:
        raise ValueError("render_view_def_fragments: pass sm_map or sm_resolver, not both")
    sm_map = dict(sm_map or {})

    emit_owning_subject = bool(owning_adapter_kind and owning_resource_kind)

    def _fragment_with_owning(v: ViewDef) -> str:
        frag = _render_view_def_fragment(
            v, sm_map, sm_scope_active, bundle_context, sm_resolver
        )
        if not emit_owning_subject:
            return frag
        # Inject the owning-adapter SubjectType immediately after the existing
        # SubjectType elements (before the first <Usage> tag).
        # Spec A2: every ViewDef must include a <SubjectType> whose adapterKind
        # matches the owning adapter so the importer can file it correctly.
        owning_st = (
            f'<SubjectType adapterKind="{escape(owning_adapter_kind, {chr(34): "&quot;"})}"'
            f' resourceKind="{escape(owning_resource_kind, {chr(34): "&quot;"})}"'
            f' type="descendant"/>'
        )
        # Insert just before the first <Usage> element, or before
        # <SubjectsGroupBy> when the view has one, so every SubjectType
        # still precedes the group-by element (the vendor order).
        usage_pos = frag.find("<SubjectsGroupBy ")
        if usage_pos == -1:
            usage_pos = frag.find("<Usage>")
        if usage_pos == -1:
            # Fallback: append before closing </ViewDef>
            frag = frag[:-len("</ViewDef>")] + owning_st + "</ViewDef>"
        else:
            frag = frag[:usage_pos] + owning_st + frag[usage_pos:]
        return frag

    return "".join(_fragment_with_owning(v) for v in views)


def render_views_xml(
    views: list[ViewDef],
    sm_map: Optional[Mapping[str, str]] = None,
    bundle_context: Optional[str] = None,
    owning_adapter_kind: Optional[str] = None,
    owning_resource_kind: Optional[str] = None,
    sm_scope_active: bool = False,
    sm_resolver: "SmResolver | None" = None,
) -> str:
    """Render one or more ViewDefs into the single content.xml the
    VCF Ops content importer expects inside views.zip.

    Thin wrapper around :func:`render_view_def_fragments` that adds the
    ``<?xml?>`` prolog and the ``<Content><Views>...</Views></Content>``
    envelope. See that function for the full argument/return docs.
    """
    fragments = render_view_def_fragments(
        views,
        sm_map=sm_map,
        bundle_context=bundle_context,
        owning_adapter_kind=owning_adapter_kind,
        owning_resource_kind=owning_resource_kind,
        sm_scope_active=sm_scope_active,
        sm_resolver=sm_resolver,
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f"<Content><Views>{fragments}</Views></Content>"
    )


# ---------------- Dashboard (JSON) ----------------


def _clamp_gridster_floor(coords: dict) -> dict:
    """Normalize an authored ``coords: {x, y, w, h}`` block into a wire-valid
    ``gridsterCoords``.

    The dashboard grid is **1-indexed**: every ``gridsterCoords`` observed
    across the entire known-good corpus (vendor MP exports under
    ``reference/references/``, over 100 widgets surveyed, plus every
    ``knowledge/context/exports/*.json`` capture) uses ``x >= 1`` and
    ``y >= 1``. None use 0 for either axis.

    DEF-013: an authored ``coords`` block using 0-based x/y (e.g.
    ``{x: 0, y: 0, ...}``, the natural DX default for someone thinking in
    array-index terms) produces a dashboard where the picker/top widget
    renders *below* a widget declared later in y-order, an inverted
    vertical stack relative to the authored layout. 0 is outside the grid's
    valid coordinate space; downstream the UI's placement engine appears to
    treat it as unset/auto rather than "first row", so the widget falls
    back to flow order instead of the declared position. Clamping to the
    grid's 1-indexed floor here fixes the wire output without an author
    having to know this quirk, and without touching any authored YAML.

    Only the floor is clamped (``max(1, x)`` / ``max(1, y)``), relative
    ordering of already-valid (>=1) coordinates in the same dashboard is
    left untouched, so multi-row layouts that were already 1-indexed are
    unaffected. This is deliberately NOT a reintroduction of the
    `_gridster_coords()` helper deleted in 00d3382 (see
    ``tests/test_renderer_regression_phase16.py`` Test A), that helper
    unconditionally shifted every x/y by +1 regardless of whether the input
    was already 1-based, corrupting valid layouts. This helper is a no-op
    (`max(1, v) == v`) for every coordinate that was already >= 1, and only
    changes values that are provably out-of-grid (< 1).
    """
    c = dict(coords)
    c["x"] = max(1, c.get("x", 1))
    c["y"] = max(1, c.get("y", 1))
    return c


# Verbatim ExtJS grid-state blob for a ResourceList "Show Columns ->
# Name only" preset (h15 = Name; the sole hidden=b:0 column). This is NOT
# the raw capture from the live dashboard, the raw capture left 5
# columns (h2, h4, h5, h6, h14) with no `hidden` attribute at all, and an
# unflagged column defaults to VISIBLE (empirically confirmed on
# vcf-lab-operations-devel 2026-07-22; an earlier draft of this doc
# wrongly assumed default-hidden). A truly Name-only blob must carry an
# explicit `^hidden=b:1^width=n:100` on every non-Name column, no column
# may rely on an implicit default. This constant is the raw capture with
# that explicit hidden flag patched onto those 5 columns; every other
# byte is byte-identical to the ground-truth capture (see the decode/
# diff in the wire-format doc's §1 CORRECTION).
#
# Captured ground truth, decode grammar, and the empirical default-
# visible correction:
# knowledge/context/api-surface/resourcelist_column_state_wire_format.md
# Column ids are generic (h1..h47, resourceRating), they do not embed
# any widget/dashboard UUID, so this value is a reusable constant across
# every ResourceList widget. Only the sibling `key` is per-widget. This
# is an internal, unpublished Ops UI (ExtJS) persistence artefact with no
# OpenAPI schema; paste verbatim, do not re-derive the multi-pass
# URL-encoding (see the doc's "Encoding note").
#
# PRINCIPLE: never rely on default-hidden (or any other implicit
# default) for this blob. Every column except the requested-visible set
# must carry an explicit `hidden=b:1`, an unflagged column is not a
# hidden column, it is a visible one.
_RESOURCE_LIST_COLUMN_STATE_NAME_ONLY = (
    "o%2525253Acolumns%2525253Da%2525253Ao%2525253Aid%2525253Ds%2525253Ah1%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah2%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah3%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah4%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah5%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah6%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah7%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah8%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah9%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah10%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah11%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah12%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah13%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah14%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah15%2525255Ehidden%2525253Db%2525253A0%2525255Eo%2525253Aid%2525253Ds%2525253Ah16%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253AresourceRating%2525255Ehidden%2525253Db%2525253A1%2525255Eo%2525253Aid%2525253Ds%2525253Ah18%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah19%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah20%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah21%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah22%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah23%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah24%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah25%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah26%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah27%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah28%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah29%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah30%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah31%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah32%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah33%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah34%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah35%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah36%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah37%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah38%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah39%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah40%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah41%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah42%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah43%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah44%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah45%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah46%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100%2525255Eo%2525253Aid%2525253Ds%2525253Ah47%2525255Ehidden%2525253Db%2525253A1%2525255Ewidth%2525253Dn%2525253A100"
)


def _resource_list_widget(
    w: Widget, kind_index: dict[tuple[str, str], int], dashboard_id: str = "",
) -> dict:
    kinds = [
        f"resourceKind:id:{kind_index[(rk.adapter_kind, rk.resource_kind)]}_::_"
        for rk in w.resource_kinds
    ]
    widget_json = {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "ResourceList",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "resource": [],
            "refreshContent": {"refreshContent": False},
            "relationshipMode": {"relationshipMode": 0},
            "additionalColumns": [],
            "title": w.title,
            "mode": "all",
            "filterMode": "tagPicker",
            "tagFilter": {
                "path": [f"/source/kind/kind:{k}" for k in kinds],
                "value": {
                    "bus": [], "adapterKind": [], "kind": kinds,
                    "exclaim": False, "healthRange": [], "maintenanceSchedule": [],
                    "adapterInstance": [], "collector": [], "tier": [],
                    "state": [], "tag": [], "day": [], "status": [],
                },
            },
            "depth": 1,
            "customFilter": {"filter": [], "excludedResources": None, "includedResources": None},
            "selectFirstRow": {"selectFirstRow": w.select_first_row},
            "selfProvider": {"selfProvider": False},
        },
        "height": 600,
    }
    if w.column_preset == "name-only":
        widget_json["states"] = [
            {
                "value": _RESOURCE_LIST_COLUMN_STATE_NAME_ONLY,
                "key": f"permResGrid_widget_{dashboard_id}_{w.widget_id}",
            }
        ]
    return widget_json


def _view_widget(w: Widget, view: "ViewDef | str", kind_index: dict[tuple[str, str], int],
                  resource_index: dict[tuple[str, str], int]) -> dict:
    # A self-provider View widget enumerates its own subject set instead
    # of waiting for an incoming interaction. Ops requires the widget to
    # be pinned to a container resource, typically `vSphere World` for
    # VMWARE subjects, whose descendants the view walks.
    #
    # The `resourceKindId` field format is `<6-digit prefix><adapterKey>
    # <resourceKey>`. The 6-digit prefix is **per adapter kind**, not
    # dashboard-local, it's a stable Ops-internal identifier that is
    # the same across every instance and every dashboard. Harvested
    # empirically from the reference bundles (brockpeterson +
    # AriaOperationsContent + tkopton) by grepping every dashboard.json
    # for `resourceKindId` values. A dashboard that emits a wrong
    # prefix (e.g. `000000`) installs cleanly but the widget fails to
    # render at view time with no diagnostic.
    # External view passthrough: when `view` is a raw UUID string (not a bundled
    # ViewDef), the platform resolves it at install time.  Emit the UUID verbatim
    # as viewDefinitionId. `self_provider`+`pin` is honored on this branch too,
    # the vendor's own Cluster Performance 2.0.json export pins its "vSphere
    # Clusters" widget (an external built-in UUID) exactly this way
    # (selfProvider:true + bound vSphere World resource entry); a bare
    # early-return here previously discarded a declared self_provider+pin
    # silently, which is the wire-format delta behind the live
    # "Select the widget source…" symptom on that widget.
    view_def_id = view if isinstance(view, str) else view.id

    if w.self_provider and w.pin:
        # Resolve the pin to a container resource that will exist on the
        # target instance.  The importer matches entries.resource[].name
        # against resource DISPLAY names (live-verified 2026-08-26, see
        # _WORLD_DISPLAY_NAME): leaf kinds (e.g. VMWARE/HostSystem) redirect
        # to their world-singleton container, worlds whose display name
        # differs from the kind key get the display name, and pin.name
        # overrides everything.
        c_adapter, c_kind, c_name = _resolve_view_pin(
            w.pin.adapter_kind, w.pin.resource_kind, w.pin.name
        )
        container_key = (c_adapter, c_kind, c_name)
        prefix = adapter_kind_prefix(c_adapter)
        # Widget config.resource.resourceId is 0-indexed, matching the
        # entries.resource[].internalId values (resource:id:0_::_, etc.).
        # The Ext.vcops.chrome.model.Resource-N id is 1-based in exports
        # but Ops reassigns it on import, any positive integer works.
        res_idx = resource_index[container_key]
        # Nested traversalSpecId is unconditionally empty, see the NOTE
        # above `_resolve_view_pin` for why a container-keyed enrichment
        # here was wrong and was removed. Top-level traversalSpecId (below)
        # is always null and refreshContent is always false, matching the
        # vendor bytes (Cluster Performance 2.0.json "vSphere Clusters" and
        # our own checked-in VKS working export agree on both).
        resource = {
            "resourceId": f"resource:id:{res_idx}_::_",
            # "" unless the YAML names one (pin.traversal_spec, never inferred).
            "traversalSpecId": w.pin_traversal_spec if w.pin_traversal_spec is not None else "",
            "resourceName": c_name,
            "resourceKindId": f"{prefix}{c_adapter}{c_kind}",
            "id": f"Ext.vcops.chrome.model.Resource-{res_idx + 1}",
        }
        self_provider_flag = True
    else:
        resource = None
        self_provider_flag = False
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "View",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "resource": resource,
            # Historical value null; the product's exports also carry "" or
            # a spec name (traversal_spec_id).
            "traversalSpecId": w.traversal_spec_id if w.traversal_spec_id_set else None,
            # Vendor bytes: refreshContent is always false on this widget
            # type, self-provider or not.
            "refreshContent": {"refreshContent": False},
            "isUpdatedView": True,
            "chartViewItems": list(w.chart_view_items),
            "selectFirstRow": {"selectFirstRow": w.select_first_row},
            "selfProvider": {"selfProvider": self_provider_flag},
            "title": w.title,
            "viewDefinitionId": view_def_id,
        },
        "height": 600,
    }


def _tag_filter_json(tf, kind_index: dict[tuple[str, str], int]):
    """``config.tagFilter`` from a TagFilterSpec (same object a ResourceList
    renders from resource_kinds); ``None`` for ``tag_filter: null``."""
    if tf.null_filter:
        return None
    kinds = [
        f"resourceKind:id:{kind_index[(k.adapter_kind, k.resource_kind)]}_::_"
        for k in tf.resource_kinds
    ]
    path = (
        [f"/source/kind/kind:{k}" for k in kinds]
        + [f"/source/state/state:{s}" for s in tf.states]
        + [f"/source/status/status:{s}" for s in tf.statuses]
    )
    return {
        "path": path,
        "value": {
            "bus": [], "adapterKind": [], "kind": kinds,
            "exclaim": False, "healthRange": [], "maintenanceSchedule": [],
            "adapterInstance": [], "collector": [], "tier": [],
            "state": list(tf.states), "tag": [], "day": [], "status": list(tf.statuses),
        },
    }


def _num_json(v):
    """A YAML number as the product writes it: integral floats as ints."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _apply_metric_entry_fidelity(entry: dict, spec: "MetricSpec") -> dict:
    """Per-entry fidelity fields (dashboard_fidelity_wire_format.md): set only
    when authored, so existing entries are untouched."""
    if spec.link is not None:
        entry["link"] = spec.link
    if spec.label_localized is not None:
        entry["labelLocalized"] = spec.label_localized
    if spec.label_orig is not None:
        entry["labelOrig"] = spec.label_orig
    if spec.metric_unit is not None:
        entry["metricUnit"] = spec.metric_unit
    if spec.def_unit is not None:
        entry["defUnit"] = spec.def_unit
    if spec.resource_kind_name is not None and "resourceKindName" in entry:
        entry["resourceKindName"] = spec.resource_kind_name
    if spec.unit_explicit_empty:
        entry["unit"] = ""
    for name in spec.omit:
        for key in METRIC_OMIT_KEYS[name]:
            entry.pop(key, None)
    return entry


def _apply_widget_fidelity(widget_json: dict, w: Widget, dashboard_id: str) -> dict:
    """Widget fields common to every type, applied after the type renderer.
    Each is emitted only when authored (dashboard_fidelity_wire_format.md)."""
    cfg = widget_json["config"]
    if w.description is not None:
        cfg["description"] = w.description
    if w.title_localized is not None:
        cfg["titleLocalized"] = w.title_localized
    if w.collapsed is not None:
        widget_json["collapsed"] = w.collapsed
    for name in w.omit:
        path = WIDGET_OMIT_KEYS[w.type][name]
        node = cfg
        for key in path[:-1]:
            node = node.get(key, {})
        node.pop(path[-1], None)
    ui = w.ui
    if ui is None:
        return widget_json
    if ui.states:
        own = f"widget_{dashboard_id}_{w.widget_id}"
        # Appended after any state the type renderer wrote (a ResourceList
        # column_preset); the loader rejects a second permResGrid_ state.
        widget_json["states"] = list(widget_json.get("states") or []) + [
            {"value": value.replace(WIDGET_STATE_SELF_TOKEN, own), "key": f"{prefix}{own}"}
            for prefix, value in ui.states
        ]
    if ui.height is not None:
        widget_json["height"] = ui.height
    if ui.state is not None:
        widget_json["state"] = ui.state
    if ui.tab_id:
        widget_json["tabId"] = dashboard_id
    if ui.widget_id:
        cfg["widgetId"] = w.widget_id
    if ui.config_key:
        cfg["key"] = widget_json["type"]   # the wire type (AlertVolume: IntSummaryAlertVolume)
    if ui.legacy_xy is not None:
        widget_json["x"], widget_json["y"] = ui.legacy_xy
    if ui.view_type is not None:
        cfg["viewType"] = ui.view_type
    if ui.undefined is not None:
        cfg["undefined"] = [dict(e) for e in ui.undefined]
    if ui.custom_filter_mode is not None:
        cfg.setdefault("customFilter", {})["filterMode"] = ui.custom_filter_mode
    if ui.blank_relationship_mode:
        cfg["relationshipMode"] = ""
    if ui.visual_theme_false:
        cfg["visualTheme"] = False
    return widget_json


def _max_value_str(v: "float | None") -> str:
    """Per-metric ``maxValue``: ``""`` when unset, else the number as the
    UI text field would hold it (``"100"``, not ``"100.0"``)."""
    if v is None:
        return ""
    if float(v).is_integer():
        return str(int(v))
    return repr(float(v))


def _fan_out_summary_specs(
    specs: list[MetricSpec],
    summary_kinds: "list[tuple[str, str]] | None",
    self_provider: bool,
) -> list[MetricSpec]:
    """Expand metric specs over a multi-kind ``summary_for`` list.

    Live-proven (knowledge/context/api-surface/
    dashboard_widgets_alertvolume_section_viewdetails.md, "Widgets bound to
    many resource kinds"): with self-provider off the server keeps only the
    ``resourceKindMetrics[]`` entries whose ``resourceKindId`` equals the
    page object's kind and hides the rest; there is no wildcard kind. So a
    dashboard bound to K kinds needs each metric once per kind.

    Rule: when the dashboard lists more than one kind and the widget is
    not self-provider, every spec whose ``(adapter_kind, resource_kind)``
    is one of the listed kinds becomes one spec per listed kind of the
    same adapter kind, in ``summary_for`` order, differing only in
    ``resource_kind``. A spec whose kind is not listed is author-pinned
    (a child kind, for example) and passes through untouched. Single-kind
    and non-summary dashboards return ``specs`` as-is.
    """
    # self_provider: the loader already rejects self_provider on summary_for
    # dashboards (load_dashboard raises first); this is a second fence for
    # direct callers, not the primary gate. Keep both.
    if not summary_kinds or len(summary_kinds) < 2 or self_provider:
        return specs
    out: list[MetricSpec] = []
    for spec in specs:
        key = (spec.adapter_kind, spec.resource_kind)
        if key in summary_kinds:
            for ak, rk in summary_kinds:
                if ak == spec.adapter_kind:
                    out.append(dataclasses.replace(spec, adapter_kind=ak, resource_kind=rk))
        else:
            out.append(spec)
    return out


def _ext_model_id(widget_id: str, seq: int) -> str:
    """Per-widget, per-sequence ``id`` for Scoreboard / MetricChart metric
    entries: ``extModel<0..99999>-<seq>``.

    The numeric part is derived from a sha1 digest of the widget id, not
    from ``hash()``: str hashing is salted per interpreter process
    (PYTHONHASHSEED), so the previous ``abs(hash(widget_id)) % 100000``
    changed on every run and defeated byte-comparison render regression on
    the content-import path (issue #147). Same shape as before (up to five
    digits, ``% 100000``), so the wire form is unchanged; only the value is
    now stable.
    """
    digest = hashlib.sha1(widget_id.encode("utf-8")).hexdigest()
    return f"extModel{int(digest[:8], 16) % 100000}-{seq}"


def _render_resource_metric_spec(
    specs: list[MetricSpec],
    resource: "WidgetResourceRef",
    resource_index: dict[tuple[str, str, str], int],
    widget_id: str,
) -> dict:
    """Build the ``metric`` object of a resource-mode Scoreboard.

    Every entry goes in ``resourceMetrics[]`` and points at the one pinned
    resource through ``resourceId`` (an ``entries.resource[]`` synthetic
    ref), ``resourceName`` (its display name) and the literal
    ``resourceKindId`` (``<prefix><adapterKind><resourceKind>``, same form
    as a pinned View widget). No ``resourceKindName``, no ``subMode``, and
    ``resourceKindMetrics`` is empty: shape mirrors the ``License
    Overview`` widget of the public VCF License Consumption Overview
    export (knowledge/context/wire-formats/wire_formats.md §Scoreboard
    resource mode).
    """
    prefix = adapter_kind_prefix(resource.adapter_kind)
    res_idx = resource_index[(resource.adapter_kind, resource.resource_kind, resource.name)]
    res_metrics = []
    for seq, spec in enumerate(specs, start=1):
        entry: dict = {
            "metricKey": spec.metric_key,
            "metricName": spec.metric_name,
            "isStringMetric": spec.is_string_metric,
            "resourceId": f"resource:id:{res_idx}_::_",
            "resourceName": resource.name,
            "resourceKindId": f"{prefix}{resource.adapter_kind}{resource.resource_kind}",
            "colorMethod": spec.color_method,
            "handleOldColoring": False,
            "id": _ext_model_id(widget_id, seq),
            "label": spec.label,
            "link": "",
            "maxValue": _max_value_str(spec.max_value),
            "metricUnitId": spec.unit_id or None,
            "unit": spec.unit or None,
        }
        if spec.color_method == 0:
            entry["yellowBound"] = spec.yellow_bound
            entry["orangeBound"] = spec.orange_bound
            entry["redBound"] = spec.red_bound
        else:
            entry["yellowBound"] = None
            entry["orangeBound"] = None
            entry["redBound"] = None
        res_metrics.append(_apply_metric_entry_fidelity(entry, spec))
    return {
        "mode": "resource",
        "resourceMetrics": res_metrics,
        "resourceKindMetrics": [],
    }


def _render_metric_spec(
    specs: list[MetricSpec],
    kind_index: dict[tuple[str, str], int],
    widget_id: str,
) -> dict:
    """Build the ``metric`` object shared by Scoreboard and MetricChart widgets.

    Each MetricSpec entry is mapped to one ``resourceKindMetrics[]`` entry
    (after any ``summary_for`` fan-out, see ``_fan_out_summary_specs``; the
    sequence suffix on ``id`` runs over the expanded list, so fanned entries
    keep unique ids).
    The ``resourceKindId`` references the kind_index table that is stored in
    ``entries.resourceKind[]`` in the dashboard bundle JSON.

    The ``id`` field within each entry must be unique per widget; we use
    ``extModel<hash>-<seq>`` where <hash> is a short numeric digest of the
    widget_id (``_ext_model_id``) so that IDs are byte-identical across
    renders, and across interpreter runs, for the same content.
    """
    rk_metrics = []
    for seq, spec in enumerate(specs, start=1):
        key = (spec.adapter_kind, spec.resource_kind)
        rk_id = f"resourceKind:id:{kind_index[key]}_::_"
        entry: dict = {
            "metricKey": spec.metric_key,
            "metricName": spec.metric_name,
            "isStringMetric": spec.is_string_metric,
            "resourceKindId": rk_id,
            # Cosmetic (not a binding field): exports carry the kind's
            # display name here ("NSX World" for NSXT World), which for the
            # world singletons is the same table _resolve_view_pin uses.
            "resourceKindName": _WORLD_DISPLAY_NAME.get(key, spec.resource_kind),
            "colorMethod": spec.color_method,
            "handleOldColoring": False,
            # Stable per-widget, per-sequence ID (sha1-derived, see
            # _ext_model_id; issue #147).
            "id": _ext_model_id(widget_id, seq),
            "label": spec.label,
            "link": "",
            # Gauge full-scale value; a string on the wire ("100"). "" when
            # unset, the historical output.
            "maxValue": _max_value_str(spec.max_value),
        }
        if spec.unit_id:
            entry["metricUnitId"] = spec.unit_id
        else:
            entry["metricUnitId"] = None
        if spec.unit:
            entry["unit"] = spec.unit
        else:
            entry["unit"] = None
        if spec.color_method == 0:
            entry["yellowBound"] = spec.yellow_bound
            entry["orangeBound"] = spec.orange_bound
            entry["redBound"] = spec.red_bound
        else:
            entry["yellowBound"] = None
            entry["orangeBound"] = None
            entry["redBound"] = None
        rk_metrics.append(_apply_metric_entry_fidelity(entry, spec))
    return {
        "mode": "resourceKind",
        "resourceMetrics": [],
        "resourceKindMetrics": rk_metrics,
        "subMode": "resourceKindAll",
    }


def _text_display_widget(w: Widget) -> dict:
    """Render a TextDisplay (static HTML) widget."""
    cfg = w.text_display_config
    assert cfg is not None
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "TextDisplay",
        "title": w.title,
        "config": {
            "editorData": cfg.html,
            "locationFile": "",
            "locationUrl": "",
            "refreshInterval": 300,
            "refreshContent": {"refreshContent": False},
            "title": w.title,
            "viewModeHTML": True,
        },
        "height": 600,
    }


def _section_widget(w: Widget, widget_id_by_local: dict[str, str]) -> dict:
    """Render a Section (collapsible full-width row header).

    Shape follows the Suite API export form verbatim (see ``SectionConfig``
    in loader.py and the vendor dashboard templates under
    reference/docs/extracted/dashboard-widgets/): the
    ``config`` block carries ``title`` / ``titleLocalized`` /
    ``description`` and the ``widgets[]`` membership list (member widget
    UUIDs), which the UI treats as authoritative at load.
    ``gridsterCoords`` is always 12 wide and 1 high, ``height`` is 0. The
    export's optional ``config.widgetId`` and ``state`` are not emitted
    (documented as ignored noise; no other factory widget emits ``state``).
    """
    cfg = w.section_config
    assert cfg is not None
    coords = _clamp_gridster_floor(w.coords)
    coords["w"] = 12
    coords["h"] = 1
    return {
        "collapsed": cfg.collapsed,
        "id": w.widget_id,
        "gridsterCoords": coords,
        "type": "Section",
        "title": w.title,
        "config": {
            "title": w.title,
            "titleLocalized": w.title,
            "description": "",
            "widgets": [widget_id_by_local[m] for m in cfg.member_ids],
        },
        "height": 0,
    }


def _scoreboard_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
    summary_kinds: "list[tuple[str, str]] | None" = None,
    resource_index: "dict[tuple[str, str, str], int] | None" = None,
) -> dict:
    """Render a Scoreboard (KPI tiles) widget."""
    cfg = w.scoreboard_config
    assert cfg is not None
    if cfg.metric_mode == "resource" and cfg.resource is not None:
        metric_obj = _render_resource_metric_spec(
            cfg.metrics, cfg.resource, resource_index or {}, w.widget_id
        )
    else:
        specs = _fan_out_summary_specs(cfg.metrics, summary_kinds, w.self_provider)
        metric_obj = _render_metric_spec(specs, kind_index, w.widget_id)
    self_provider_flag = w.self_provider
    # Gauge (visualTheme 9) switches; the component ignores them on other
    # themes, so they are only emitted for a gauge to keep existing output
    # byte-identical.
    gauge_keys = (
        {
            "showRemaining": cfg.show_remaining,
            "showPercentText": cfg.show_percent_text,
            "focusOnPercent": cfg.focus_on_percent,
        }
        if cfg.visual_theme == 9 or cfg.gauge_switches_explicit
        else {}
    )
    # A self-provider resourceKind-mode Scoreboard pinned to a container
    # (third-party export: vSphere World) carries it as config.resource[],
    # the HealthChart shape. Unpinned output is unchanged.
    sb_resource: list = []
    if cfg.pin_resource:
        c_adapter, c_kind, c_name = _resolve_view_pin(w.pin.adapter_kind, w.pin.resource_kind, w.pin.name)
        res_idx = (resource_index or {})[(c_adapter, c_kind, c_name)]
        sb_resource = [{"name": c_name, "id": f"resource:id:{res_idx}_::_"}]
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "Scoreboard",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "metric": metric_obj,
            "resource": sb_resource,
            "refreshContent": {"refreshContent": cfg.refresh_content},
            "relationshipMode": {"relationshipMode": 0},
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            "selfProvider": {"selfProvider": self_provider_flag},
            "title": w.title,
            "depth": 1,
            "resInteractionMode": None,
            "visualTheme": cfg.visual_theme,
            "mode": {"layoutMode": cfg.layout_mode},
            "showResourceName": {"showResourceName": cfg.show_resource_name},
            "showMetricName": {"showMetricName": cfg.show_metric_name},
            "showMetricUnit": {"showMetricUnit": cfg.show_metric_unit},
            "showDT": {"showDT": cfg.show_dt},
            "showSparkline": {"showSparkline": cfg.show_sparkline},
            "periodLength": cfg.period_length,
            "maxCellCount": cfg.max_cell_count,
            "oldMetricValues": cfg.old_metric_values,
            "roundDecimals": cfg.round_decimals,
            "valueSize": cfg.value_size,
            "labelSize": cfg.label_size,
            "boxHeight": cfg.box_height,
            "boxColumns": cfg.box_columns,
            **gauge_keys,
        },
        "height": 600,
    }


def _metric_chart_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
    summary_kinds: "list[tuple[str, str]] | None" = None,
) -> dict:
    """Render a MetricChart (time-series line chart) widget.

    MetricChart ``config.relationshipMode`` is a **scalar integer** wrapped in
    the outer object: ``{"relationshipMode": <int>}``.  Allowed values:

    - ``0``, no traversal (default).
    - ``-1``, children/descendants (one line per child of the selected parent).
    - ``1``, parents/ancestors (one line per parent of the selected child).

    Verified against 146 live MetricChart widgets: zero use any array form.
    The array form ``[1, -1, 0]`` is Heatmap/AlertList-only and causes a 500
    on MetricChart.  See knowledge/context/api-surface/widget_types_survey.md §MetricChart.
    """
    cfg = w.metric_chart_config
    assert cfg is not None
    specs = _fan_out_summary_specs(cfg.metrics, summary_kinds, w.self_provider)
    metric_obj = _render_metric_spec(specs, kind_index, w.widget_id)
    self_provider_flag = w.self_provider
    relationship_mode_val = {
        "children": -1,
        "parents": 1,
    }.get(w.relationship_mode, 0)
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "MetricChart",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "metric": metric_obj,
            "resource": [],
            "refreshContent": {"refreshContent": cfg.refresh_content},
            "relationshipMode": {"relationshipMode": relationship_mode_val},
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            "selfProvider": {"selfProvider": self_provider_flag},
            "title": w.title,
            "depth": 1,
            "resInteractionMode": None,
        },
        "height": 600,
    }


def _health_chart_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
    resource_index: dict[tuple[str, str], int],
) -> dict:
    """Render a HealthChart (ranked health-bar) widget.

    Uses a FLAT metric spec, metricKey and resourceKindId are top-level
    config fields, NOT inside a metric.resourceKindMetrics[] array. This
    is the key structural difference from Scoreboard and MetricChart.

    A self-provider HealthChart (``self_provider: true``) must be pinned to
    a container resource the same way a self-provider View is, the vendor
    wire format is ``selfProvider:true`` + ``resource:[{"name","id"}]``
    (NOT the impossible ``selfProvider:true`` + ``resource:[]``, which
    causes the UI to list every resource on the instance instead of just
    the pinned container). The binding is derived from ``w.pin`` if set, else
    from the widget's own declared ``adapter_kind``/``resource_kind``, see
    ``_self_provider_pin_container``.

    Wire format reference: knowledge/context/api-surface/widget_types_survey.md §HealthChart;
    knowledge/context/api-surface/dashboard_selfprovider_pin_wire_format.md §HealthChart.
    """
    cfg = w.health_chart_config
    assert cfg is not None
    key = (cfg.adapter_kind, cfg.resource_kind)
    rk_id = f"resourceKind:id:{kind_index[key]}_::_"
    resource_list: list = []
    if w.self_provider:
        container = _self_provider_pin_container(w, cfg.adapter_kind, cfg.resource_kind)
        if container is not None:
            c_adapter, c_kind, c_name = container
            res_idx = resource_index[(c_adapter, c_kind, c_name)]
            resource_list = [{"name": c_name, "id": f"resource:id:{res_idx}_::_"}]
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "HealthChart",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "resource": resource_list,
            "refreshContent": {"refreshContent": False},
            "relationshipMode": {"relationshipMode": (
                w.scalar_relationship_mode if w.scalar_relationship_mode is not None else 0
            )},
            "selfProvider": {"selfProvider": w.self_provider},
            "title": w.title,
            "mode": cfg.mode,
            "filterMode": "tagPicker",
            "tagFilter": _tag_filter_json(w.tag_filter, kind_index) if w.tag_filter else None,
            "depth": cfg.depth,
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            # Flat metric spec, these are direct config fields, not nested
            "metricKey": cfg.metric_key,
            "metricName": cfg.metric_name,
            "metricFullName": cfg.metric_full_name or cfg.metric_name,
            "resourceKindId": rk_id,
            "metricUnit": {"metricUnitId": -1, "metricUnitName": "Default Unit"},
            "metricType": {"metricType": "custom"},
            "chartHeight": cfg.chart_height,
            "yellowBound": cfg.yellow_bound,
            "orangeBound": cfg.orange_bound,
            "redBound": cfg.red_bound,
            "sortBy": "metricValue",
            "sortByDir": {"orderByDir": cfg.sort_by_dir},
            "paginationNumber": cfg.pagination_number,
            "showResourceName": {"showResourceName": cfg.show_resource_name},
            "showMetricLabel": {"showMetricLabel": False},
            "metricLabel": "",
            "selectFirstRow": {"selectFirstRow": False},
        },
        "height": 600,
    }


def _pareto_analysis_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
) -> dict:
    """Render a ParetoAnalysis (Top-N bar chart) widget, Shape 1 only.

    Shape 1 covers mode=all and mode=resource. It uses a flat
    ``metric: {metricKey, name}`` field and a ``resourceKind: [{id}]``
    array referencing entries.resourceKind[]. This is structurally
    different from MetricChart's metric.resourceKindMetrics[] pattern.

    Shape 2 (mode=metric, metricOption/tagOption) requires live-instance
    metric-picker interaction and is not supported for static authoring.

    Wire format reference: knowledge/context/api-surface/widget_types_survey.md §ParetoAnalysis.
    """
    cfg = w.pareto_analysis_config
    assert cfg is not None
    key = (cfg.adapter_kind, cfg.resource_kind)
    rk_id = f"resourceKind:id:{kind_index[key]}_::_"
    bars_count = cfg.bottom_n if cfg.bottom_n > 0 else cfg.top_n
    widget_json = {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "ParetoAnalysis",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "resource": [],
            "refreshContent": {"refreshContent": cfg.refresh_content},
            "relationshipMode": {"relationshipMode": (
                w.scalar_relationship_mode if w.scalar_relationship_mode is not None else [-1, 0]
            )},
            "selfProvider": {"selfProvider": w.self_provider},
            "title": w.title,
            "mode": cfg.mode,
            "filterMode": "tagPicker",
            "tagFilter": None,
            "depth": cfg.depth,
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            "filterOldMetrics": {"filterOldMetrics": False},
            "topOption": cfg.top_option,
            "barsCount": bars_count,
            "roundDecimals": cfg.round_decimals,
            "regenerationTime": cfg.regeneration_time,
            "percentileValue": _num_json(cfg.percentile_value),
            "metricName": cfg.metric_label if cfg.metric_label is not None else cfg.metric_name,
            "metricUnit": (
                {"metricUnitId": cfg.metric_unit[0], "metricUnitName": cfg.metric_unit[1]}
                if cfg.metric_unit is not None
                else {"metricUnitId": -1, "metricUnitName": "Auto"}
            ),
            "additionalColumns": [
                {
                    "boxLabel": col.label,
                    "metricKey": col.metric_key,
                    "metricName": col.metric_name,
                    "resourceKindId": (
                        f"resourceKind:id:{kind_index[(col.adapter_kind, col.resource_kind)]}_::_"
                    ),
                }
                for col in cfg.additional_columns
            ],
            # Flat metric spec, {metricKey, name} NOT the array pattern
            "metric": {
                "metricKey": cfg.metric_key,
                "name": cfg.metric_name,
            },
            "resourceKind": [{"id": rk_id}],
        },
        "height": 600,
    }
    pc = widget_json["config"]
    if cfg.max_value_set:
        pc["maxValue"] = _num_json(cfg.max_value)
    if cfg.yellow_bound is not None:
        pc["yellowBound"] = _num_json(cfg.yellow_bound)
        pc["orangeBound"] = _num_json(cfg.orange_bound)
        pc["redBound"] = _num_json(cfg.red_bound)
    return widget_json


#: The resource a ``pin_to_world`` AlertList is scoped to, as the
#: ``entries.resource`` key (adapter kind, resource kind, display name).
ALERT_LIST_WORLD_PIN = ("VMWARE", "vSphere World", "vSphere World")


def _alert_list_widget(
    w: Widget,
    resource_index: dict[tuple[str, str, str], int],
) -> dict:
    """Render an AlertList (alert grid) widget.

    Typically interaction-driven, receives a resource selection from another
    widget (e.g. ResourceList or View) and shows that resource's alerts.
    Can also be self-provider when self_provider=True is set on the widget.

    The ``type`` field in the config is the alert type codes array and is
    distinct from the top-level widget type field. To avoid naming collision
    the loader stores it as ``alert_types``.

    ``pin_to_world`` mode (cfg.pin_to_world=True):
        Emits the shape the product's own editor saves for "selected
        objects": ``selfProvider: true``, ``mode: "resource"`` and
        ``resource: [{"name": "vSphere World", "id": "resource:id:N_::_"}]``,
        where N is the vSphere World slot in ``resource_index`` (the bundle
        renderer registers it, so ``entries.resource`` carries the row).
        The list then shows only alerts on objects under vSphere World, to
        ``depth``. ``config.resource`` is read by the widget only in mode
        "resource", so the pin overrides the authored ``mode`` and
        ``self_provider``. Confirmed against a widget authored in the 9.1.1
        editor (same three keys, same element; it exported cleanly once
        built). ``depth``, criticality and status stay as authored: the
        editor's own default depth of 1 reaches only the World's direct
        children.

        The array form takes ``id`` / ``name``. ``resourceId`` /
        ``resourceName`` are the single-object form's keys (View,
        ProblemAlertsList); inside an array they break the dashboard export
        for the whole owner. See
        knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.

    ``relationshipMode`` is an int array (parents=1, children=-1, self=0);
    default ``[-1, 0]``. ``depth`` is 1 to 10 (the loader enforces it; the
    server throws on 0). See
    knowledge/context/investigations/2026-10-26-alertlist-depth-semantics.md.

    Wire format reference: knowledge/context/api-surface/widget_types_survey.md §AlertList.
    """
    cfg = w.alert_list_config
    assert cfg is not None

    if cfg.pin_to_world:
        res_idx = resource_index[ALERT_LIST_WORLD_PIN]
        self_provider_obj = {"selfProvider": True}
        # name then id: the element as the 9.1.1 editor saves it.
        resource_obj: list = [
            {"name": ALERT_LIST_WORLD_PIN[2], "id": f"resource:id:{res_idx}_::_"}
        ]
        mode = "resource"
    else:
        self_provider_obj = {"selfProvider": w.self_provider}
        resource_obj = []
        mode = cfg.mode

    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "AlertList",
        "title": w.title,
        "config": {
            "refreshInterval": 300,
            "resource": resource_obj,
            "refreshContent": {"refreshContent": False},
            "relationshipMode": {"relationshipMode": list(cfg.relationship_mode)},
            "selfProvider": self_provider_obj,
            "title": w.title,
            "mode": mode,
            "filterMode": "tagPicker",
            "tagFilter": None,
            "depth": cfg.depth,
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            "criticalityLevel": cfg.criticality,
            "type": cfg.alert_types,
            "status": cfg.status,
            "state": cfg.state,
            "alertImpact": cfg.alert_impact,
            "alertAction": cfg.alert_action,
            "alertDefinitions": [{"id": d} for d in cfg.alert_definitions],
        },
        "height": 600,
    }


def _problem_alerts_list_widget(
    w: Widget,
    resource_index: dict[tuple[str, str], int],
) -> dict:
    """Render a ProblemAlertsList (top problem alerts badge summary) widget.

    Usually self-provider, pinned to a container resource (e.g. vSphere World)
    whose descendants Ops evaluates for badge impact. Non-self-provider mode
    is interaction-driven: resource=null and selfProvider=false.

    Wire format reference: knowledge/context/api-surface/widget_types_survey.md §ProblemAlertsList.
    """
    cfg = w.problems_alerts_list_config
    assert cfg is not None

    if w.self_provider and w.pin:
        # Use the resolved container resource (same pattern as _view_widget).
        # Leaf-kind pins (e.g. VMWARE/HostSystem) must redirect to the world
        # singleton so the importer can find the resource by name.
        c_adapter, c_kind, c_name = _resolve_view_pin(
            w.pin.adapter_kind, w.pin.resource_kind, w.pin.name
        )
        container_key = (c_adapter, c_kind, c_name)
        res_idx = resource_index[container_key]
        resource_obj = {
            "resourceId": f"resource:id:{res_idx}_::_",
            "resourceName": c_name,
        }
        self_provider_flag = True
        refresh_content = True
    else:
        resource_obj = None
        self_provider_flag = False
        refresh_content = True

    config: dict = {
        "refreshInterval": 300,
        "resource": resource_obj,
        "refreshContent": {"refreshContent": refresh_content},
        "selfProvider": {"selfProvider": self_provider_flag},
        "title": w.title,
        "impactedBadge": cfg.impacted_badge,
        "triggeredObject": {"triggeredObject": cfg.triggered_object},
    }
    if cfg.top_issues_limit > 0:
        config["topIssuesDisplayLimit"] = cfg.top_issues_limit

    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "ProblemAlertsList",
        "title": w.title,
        "config": config,
        "height": 600,
    }


def _alert_volume_widget(
    w: Widget,
    resource_index: dict[tuple[str, str], int],
) -> dict:
    """Render an AlertVolume widget (wire type ``IntSummaryAlertVolume``).

    Shape is the Suite API export form verbatim (see ``AlertVolumeConfig``
    in loader.py): config is only refreshInterval, refreshContent,
    selfProvider, title, and with self provider ON a single-object
    ``resource: {resourceId, resourceName}`` bound through the shared
    ``entries.resource`` table. With self provider OFF the ``resource`` key
    is omitted, matching the vendor Home template.
    """
    cfg = w.alert_volume_config
    assert cfg is not None
    config: dict = {"refreshInterval": cfg.refresh_interval}
    if w.self_provider and w.pin:
        c_adapter, c_kind, c_name = _resolve_view_pin(
            w.pin.adapter_kind, w.pin.resource_kind, w.pin.name
        )
        res_idx = resource_index[(c_adapter, c_kind, c_name)]
        config["resource"] = {
            "resourceId": f"resource:id:{res_idx}_::_",
            "resourceName": c_name,
        }
    config["refreshContent"] = {"refreshContent": cfg.refresh_content}
    config["selfProvider"] = {"selfProvider": bool(w.self_provider and w.pin)}
    config["title"] = w.title
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "IntSummaryAlertVolume",
        "title": w.title,
        "config": config,
        "height": 600,
    }


def _heatmap_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
) -> dict:
    """Render a Heatmap (treemap) widget.

    Structural notes from wire format analysis (knowledge/context/api-surface/widget_types_survey.md):

    1. ``configs[]`` holds one entry per tab. Each tab defines a subject
       resource kind (``resourceKind``), a colorBy metric, an optional sizeBy
       metric (null key = uniform sizing), and a groupBy parent resource kind.

    2. ``configs[].resourceKind`` uses ``resourceKind:id:N_::_`` referencing
       the shared ``entries.resourceKind[]`` table (same kind_index as other
       widgets). The subject kind and the groupBy kind each get their own slot.

    3. ``groupBy.id`` format is ``004null<6-digit-prefix><adapterKind><resourceKind>``.
       The ``004null`` prefix is fixed. The 6-digit numeric prefix is the same
       per-adapter-kind value used in other widget types (computed by
       ``adapter_kind_prefix``). Example: ``004null002006VMWAREClusterComputeResource``.

    4. ``groupBy.typeId`` uses ``resourceKind:id:N_::_`` and MUST appear in
       ``entries.resourceKind[]``, the kind_index pass adds it automatically.

    5. When ``group_by_kind`` is empty, ``groupBy`` is emitted as a
       **self-grouping** block using the subject resource kind.  An empty
       ``{}`` causes ``HeatMapAction.initParam`` to throw JSONException
       because it calls ``groupBy.getString("type")`` unconditionally.
       See knowledge/lessons/heatmap-empty-groupby-crashes-renderer.md.

    6. ``value`` (selected tab index) is always 0; authors control default
       tab by ordering configs[].

    7. ``relationshipMode`` uses the array form ``[1, -1, 0]`` (observed in
       65/70 live Heatmap instances; consistent with AlertList and ParetoAnalysis).

    Wire format reference: knowledge/context/api-surface/widget_types_survey.md §Heatmap.
    """
    cfg = w.heatmap_config
    assert cfg is not None

    configs_json = []
    for tab in cfg.tabs:
        subj_key = (tab.adapter_kind, tab.resource_kind)
        subj_rk_id = f"resourceKind:id:{kind_index[subj_key]}_::_"

        # colorBy, always present
        color_by: dict = {
            "metricKey": tab.color_by_key,
            "value": tab.color_by_label or tab.color_by_key,
        }

        # sizeBy, None key means uniform cell sizing (no size metric)
        size_by: dict = {
            "metricKey": tab.size_by_key,
            "value": tab.size_by_label if tab.size_by_key is not None else "",
        }

        # groupBy, when no grouping kind is specified, emit a self-grouping block
        # using the subject resource kind itself.  Ops requires all 9 keys to be
        # present; an empty {} causes HeatMapAction.initParam to throw
        # JSONException("type not found") and the widget returns blank.
        # Corpus reference: idps-planner "VM by Host PPS" tab uses HostSystem as
        # both subject and groupBy (resourceKind:id:1_::_, id=004null002006VMWAREHostSystem).
        # Fix documented in knowledge/lessons/heatmap-empty-groupby-crashes-renderer.md.
        if tab.group_by_kind:
            gb_adapter = tab.group_by_adapter or tab.adapter_kind
            gb_kind = tab.group_by_kind
        else:
            # Self-grouping: use the subject kind as the single swim-lane group.
            gb_adapter = tab.adapter_kind
            gb_kind = tab.resource_kind
        gb_prefix = adapter_kind_prefix(gb_adapter)
        gb_key = (gb_adapter, gb_kind)
        gb_rk_id = f"resourceKind:id:{kind_index[gb_key]}_::_"
        # groupBy.id format: 004null + 6-digit adapter prefix + adapterKind + resourceKind
        # This is a stable Ops-internal composite ID; the format is documented in
        # knowledge/context/api-surface/widget_types_survey.md §Heatmap / §Gotchas #7.
        gb_id = f"004null{gb_prefix}{gb_adapter}{gb_kind}"
        gb_text = (tab.group_by_text or gb_kind) if tab.group_by_kind else tab.resource_kind
        group_by: dict = {
            "resourceKind": gb_kind,
            "adapterKind": gb_adapter,
            "typeId": gb_rk_id,
            "type": "resourceKind",
            "text": gb_text,
            "originalText": gb_text,
            "id": gb_id,
            "parentText": tab.group_by_parent_text if tab.group_by_parent_text is not None else gb_adapter,
            "parentId": gb_adapter,
        }
        if "group_by_kind_keys" in tab.omit:
            group_by.pop("resourceKind")
            group_by.pop("adapterKind")

        color_obj: dict = {
            "minValue": tab.color.min_value,
            "thresholds": {
                "values": tab.color.values,
                "colors": tab.color.colors,
            },
        }
        if tab.color.max_value is not None:
            color_obj["maxValue"] = tab.color.max_value
        if "color_min_value" in tab.omit:
            color_obj.pop("minValue")

        tab_json = {
            "name": tab.name,
            "resourceKind": subj_rk_id,
            "colorBy": color_by,
            "sizeBy": size_by,
            "groupBy": group_by,
            "thenBy": None,
            "color": color_obj,
            "focusOnGroups": tab.focus_on_groups,
            "relationalGrouping": False,
            "solidColoring": tab.solid_coloring,
            "mode": {"mode": False},
            "attributeKind": {"value": ""},
            "filterMode": tab.filter_mode or "tagPicker",
            "tagFilter": _tag_filter_json(tab.tag_filter, kind_index) if tab.tag_filter else None,
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
        }
        if tab.custom_filter_null:
            tab_json["customFilter"] = None
        elif tab.custom_filter:
            tab_json["customFilter"]["filter"] = [
                {
                    "resourceKind": f"{adapter_kind_prefix(g.adapter_kind)}{g.adapter_kind}{g.resource_kind}",
                    "resourceKindId": f"{adapter_kind_prefix(g.adapter_kind)}{g.adapter_kind}{g.resource_kind}",
                    "filterTypes": [
                        {
                            "condition": c.condition,
                            "metricName": c.metric_name,
                            "metricKey": c.metric_key,
                            "metricValue": {"isStringMetric": c.string_metric, "value": c.value},
                            "isStringMetric": c.string_metric,
                            "filterType": c.filter_type,
                            "metricUnit": c.metric_unit,
                        }
                        for c in g.conditions
                    ],
                }
                for g in tab.custom_filter
            ]
        if "tag_filter" in tab.omit:
            tab_json.pop("tagFilter")
        if "custom_filter" in tab.omit:
            tab_json.pop("customFilter")
        if tab.name_localized is not None:
            tab_json["nameLocalized"] = tab.name_localized
        if tab.name_orig is not None:
            tab_json["nameOrig"] = tab.name_orig
        if tab.model_id:
            tab_json["id"] = _ext_model_id(w.widget_id, len(configs_json) + 1)
        configs_json.append(tab_json)

    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "Heatmap",
        "title": w.title,
        "config": {
            "mode": cfg.mode,
            "depth": cfg.depth,
            "selfProvider": {"selfProvider": w.self_provider},
            "refreshInterval": 300,
            "refreshContent": {"refreshContent": False},
            "resource": [],
            "relationshipMode": {"relationshipMode": (
                w.scalar_relationship_mode if w.scalar_relationship_mode is not None else [1, -1, 0]
            )},
            "title": w.title,
            "configs": configs_json,
            "value": cfg.selected_tab,
        },
        "height": 600,
    }


def _property_list_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
    summary_kinds: "list[tuple[str, str]] | None" = None,
) -> dict:
    """Render a PropertyList (vertical property/metric details panel) widget.

    Displays a list of metric or property values for the selected resource.
    Structurally similar to Scoreboard, both use the same
    ``metric.resourceKindMetrics[]`` envelope via ``_render_metric_spec()``.

    Key differences from Scoreboard:
    - Always interaction-driven (``selfProvider: false``); no self-provider mode
      observed across 47 live + 67 reference samples.
    - Uses ``showMetricFullName: {"metricFullName": <bool>}`` (inner key is
      ``metricFullName``, not ``showMetricFullName``, verified from reference
      exports in ``reference/references/vmbro_vcf_operations_vcommunity/``).
    - ``relationshipMode`` is a plain integer ``0``, not wrapped in an object
      (verified from reference samples).
    - String properties use ``isStringMetric: true`` on their metric entries;
      authors set ``is_string_metric: true`` per entry in the YAML.

    Wire format reference: knowledge/context/api-surface/widget_renderer_scope.md
    §PropertyList and knowledge/context/api-surface/widget_types_survey.md §PropertyList.
    """
    cfg = w.property_list_config
    assert cfg is not None
    # PropertyList is always selfProvider:false, so it always fans out.
    specs = _fan_out_summary_specs(cfg.properties, summary_kinds, False)
    metric_obj = _render_metric_spec(specs, kind_index, w.widget_id)
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "PropertyList",
        "title": w.title,
        "config": {
            "visualTheme": cfg.visual_theme,
            "depth": cfg.depth,
            "refreshInterval": 300,
            "metric": metric_obj,
            "resource": [],
            "refreshContent": {"refreshContent": True},
            "relationshipMode": {"relationshipMode": 0},
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            "selfProvider": {"selfProvider": False},
            "title": w.title,
            "showMetricFullName": {"metricFullName": cfg.show_metric_full_name},
            "resInteractionMode": None,
        },
        "height": 600,
    }


def _resource_relationship_advanced_widget(
    w: Widget,
    kind_index: dict[tuple[str, str], int],
) -> dict:
    """Render a ResourceRelationshipAdvanced (topology tree) widget.

    Displays a relationship graph rooted at the selected resource.
    The ``tagFilter`` shape mirrors ResourceList, ``tagFilter.value.kind[]``
    holds ``resourceKind:id:N_::_`` synthetic refs from the kind_index table.
    When ``resource_kinds`` is empty the filter lists are also empty (the
    widget accepts any resource pushed via interaction).

    ``depth`` is a ``"<up>,<down>"`` string (e.g. ``"0,2"`` or ``"2,1"``).

    Wire format reference: reference/references/vmbro_vcf_operations_vcommunity/
    Management Pack/content/dashboards/vSphere Resource Management.json
    and VM Performance 2.0.json.
    """
    cfg = w.resource_relationship_advanced_config
    assert cfg is not None
    kinds = [
        f"resourceKind:id:{kind_index[(rk.adapter_kind, rk.resource_kind)]}_::_"
        for rk in cfg.resource_kinds
    ]
    return {
        "collapsed": False,
        "id": w.widget_id,
        "gridsterCoords": _clamp_gridster_floor(w.coords),
        "type": "ResourceRelationshipAdvanced",
        "title": w.title,
        "config": {
            "resourceId": None,
            "refreshInterval": 300,
            "traversalSpecId": "",
            "refreshContent": {"refreshContent": False},
            "resourceName": None,
            "title": w.title,
            "filterMode": "tagPicker",
            "tagFilter": None if (w.tag_filter is not None and w.tag_filter.null_filter) else {
                "path": [f"/source/kind/kind:{k}" for k in kinds],
                "value": {
                    "bus": [], "adapterKind": [], "kind": kinds,
                    "exclaim": False, "healthRange": [], "maintenanceSchedule": [],
                    "adapterInstance": [], "collector": [], "tier": [],
                    "state": [], "tag": [], "day": [], "status": [],
                },
            },
            "paginationNumber": cfg.pagination_number,
            "depth": cfg.depth,
            "customFilter": {
                "filter": [], "excludedResources": None, "includedResources": None,
            },
            "selectFirstRow": {"selectFirstRow": w.select_first_row},
            "selfProvider": {"selfProvider": cfg.self_provider},
        },
        "height": 600,
    }


def _render_dashboard_navigations(
    dashboard: Dashboard,
    targets_by_name: Mapping[str, "list[Dashboard]"],
) -> dict:
    """``dashboardNavigations`` for one dashboard: source widget id to a
    list of ``{"id": <target dashboard id>, "widgets": [{"interactionType":
    "resourceId", "id": <receiving widget id>}]}`` in authored order.
    Empty dict when no widget declares navigations (the historical output).

    Names resolve through ``targets_by_name`` (name to the distinct
    dashboards carrying it; more than one id is ambiguous and raises,
    never a silent pick); receiving widgets resolve to
    the target's ``Widget.widget_id`` (stable, derived from the target
    dashboard's name and the local id). ``dashboard_id`` targets pass
    through verbatim with ``widgets: []``. Wire format:
    knowledge/context/wire-formats/dashboard_navigations.md.
    """
    out: dict = {}
    for w in dashboard.widgets:
        if w.navigations_explicit_empty and w.type != "Section":
            out[w.widget_id] = []
            continue
        if not w.navigations or w.type == "Section":
            continue
        entries = []
        for nav in w.navigations:
            if nav.dashboard_id:
                entries.append({"id": nav.dashboard_id, "widgets": [
                    {"interactionType": "resourceId", "id": uid} for uid in nav.widget_ids
                ]})
                continue
            candidates = targets_by_name.get(nav.dashboard) or []
            if not candidates:
                raise UnresolvedDashboardNavigationError(
                    f"dashboard {dashboard.name!r} widget {w.local_id!r}: navigation "
                    f"target dashboard {nav.dashboard!r} is not a loaded dashboard; "
                    f"render it alongside its targets (same bundle) or pass them "
                    f"as known_dashboards"
                )
            if len(candidates) > 1:
                raise UnresolvedDashboardNavigationError(
                    f"dashboard {dashboard.name!r} widget {w.local_id!r}: navigation "
                    f"target dashboard {nav.dashboard!r} is ambiguous: "
                    f"{len(candidates)} dashboards with different ids carry that name "
                    f"({', '.join(c.id for c in candidates)})"
                )
            target = candidates[0]
            receivers = {tw.local_id: tw for tw in target.widgets if tw.type != "Section"}
            widgets = []
            for lid in nav.widgets:
                tw = receivers.get(lid)
                if tw is None:
                    raise UnresolvedDashboardNavigationError(
                        f"dashboard {dashboard.name!r} widget {w.local_id!r}: navigation "
                        f"to dashboard {nav.dashboard!r} names receiving widget {lid!r}, "
                        f"which is not a widget on that dashboard"
                    )
                if target.name == dashboard.name and lid == w.local_id:
                    raise UnresolvedDashboardNavigationError(
                        f"dashboard {dashboard.name!r} widget {w.local_id!r}: a widget "
                        f"cannot name itself as a receiver on its own dashboard"
                    )
                widgets.append({"interactionType": "resourceId", "id": tw.widget_id})
            entries.append({"id": target.id, "widgets": widgets})
        out[w.widget_id] = entries
    return out


def _build_dashboard_obj(
    dashboard: Dashboard,
    views_by_name: dict[str, ViewDef],
    kind_index: dict[tuple[str, str], int],
    resource_index: dict[tuple[str, str], int],
    owner_user_id: str,
    targets_by_name: Optional[Mapping[str, "list[Dashboard]"]] = None,
) -> dict:
    widgets_json = []
    widget_id_by_local = {w.local_id: w.widget_id for w in dashboard.widgets}
    for w in dashboard.widgets:
        if w.type == "ResourceList":
            widgets_json.append(_resource_list_widget(w, kind_index, dashboard.id))
        elif w.type == "View":
            # Resolve to a bundled ViewDef when available; fall back to the raw
            # UUID for external (platform/other-MP) views.  The fallback is
            # gated on the same anchored UUID regex loader.validate() uses:
            # a bare name that is not in views_by_name means the caller
            # rendered the dashboard without loading its views, and writing
            # the name into viewDefinitionId imports cleanly but the widget
            # then reports "view does not exist" (a dashboard rendered without
            # its views leaked view names into viewDefinitionId; see
            # knowledge/context/wire-formats/view_column_wire_format.md).
            _view_ref: "ViewDef | str" = views_by_name.get(w.view_name, w.view_name)
            if _view_ref is w.view_name and _view_ref not in views_by_name:
                if not _VIEW_UUID_RE.match(w.view_name):
                    raise UnresolvedViewReferenceError(
                        f"dashboard {dashboard.name!r} widget {w.local_id!r}: "
                        f"view {w.view_name!r} is not a loaded view and is not a "
                        f"UUID; load the referenced views alongside the dashboard "
                        f"(same views/ tree, same bundle) before rendering"
                    )
                import sys as _sys
                if _VIEW_UUID_RE.match(w.view_name or ""):
                    _msg = f"external view UUID {w.view_name!r}, emitted verbatim"
                else:
                    _msg = (
                        f"view {w.view_name!r} is not a bundled view and is not a "
                        f"UUID, emitting it verbatim into viewDefinitionId; the "
                        f"widget will render blank unless the platform resolves "
                        f"that string"
                    )
                print(
                    f"  INFO: dashboard {w.dashboard_name!r} widget {w.local_id!r}: "
                    f"{_msg}",
                    file=_sys.stderr,
                )
            widgets_json.append(_view_widget(w, _view_ref, kind_index, resource_index))
        elif w.type == "TextDisplay":
            widgets_json.append(_text_display_widget(w))
        elif w.type == "Scoreboard":
            widgets_json.append(
                _scoreboard_widget(w, kind_index, dashboard.summary_kinds, resource_index)
            )
        elif w.type == "MetricChart":
            widgets_json.append(_metric_chart_widget(w, kind_index, dashboard.summary_kinds))
        elif w.type == "HealthChart":
            widgets_json.append(_health_chart_widget(w, kind_index, resource_index))
        elif w.type == "ParetoAnalysis":
            widgets_json.append(_pareto_analysis_widget(w, kind_index))
        elif w.type == "AlertList":
            widgets_json.append(_alert_list_widget(w, resource_index))
        elif w.type == "ProblemAlertsList":
            widgets_json.append(_problem_alerts_list_widget(w, resource_index))
        elif w.type == "Heatmap":
            widgets_json.append(_heatmap_widget(w, kind_index))
        elif w.type == "PropertyList":
            widgets_json.append(_property_list_widget(w, kind_index, dashboard.summary_kinds))
        elif w.type == "ResourceRelationshipAdvanced":
            widgets_json.append(_resource_relationship_advanced_widget(w, kind_index))
        elif w.type == "Section":
            widgets_json.append(_section_widget(w, widget_id_by_local))
        elif w.type == "AlertVolume":
            widgets_json.append(_alert_volume_widget(w, resource_index))
        # viewDetails passthrough: emitted only when authored, so content
        # without it renders byte-identically. Sections never carry one
        # (loader rejects it).
        if w.view_details is not None and w.type != "Section" and widgets_json:
            widgets_json[-1]["config"]["viewDetails"] = w.view_details
        # Fidelity fields common to every type (no-op when none is authored).
        if widgets_json:
            _apply_widget_fidelity(widgets_json[-1], w, dashboard.id)

    interactions_json = [
        {
            "widgetIdProvider": widget_id_by_local[ix.from_local_id],
            "type": ix.type,
            "widgetIdReceiver": widget_id_by_local[ix.to_local_id],
        }
        for ix in dashboard.interactions
    ]

    # Use 0 for creationTime/lastUpdateTime: VCF Ops overwrites both fields
    # on import, so the values in the bundle are placeholder only.  A constant
    # zero makes the output deterministic across repeated builds of the same
    # content, which keeps git diffs clean on idempotent re-publishes.
    now_ms = 0
    obj = {
        # Default dashboards to shared so other Ops users can see them.
        # The framework's audience is "an average vSphere admin needs
        # to find and use this", private-to-author dashboards defeat
        # the point. Can be overridden per-dashboard via the YAML's
        # `shared:` field.
        "shared": dashboard.shared,
        "temporary": False,
        # Whether the dashboard is hidden in the Ops sidebar after import.
        # Factory dashboards default to visible (hidden: false). Pak-shipped
        # dashboards that need to be hidden (e.g. compliance) set hidden: true
        # explicitly in their YAML; that value is faithfully passed through here.
        "hidden": getattr(dashboard, "hidden", False),
        "creationTime": now_ms,
        "autoswitchEnabled": False,
        "importAttempts": 0,
        "lastUpdateUserId": owner_user_id,
        "columnProportion": "1",
        "importComplete": True,
        "description": dashboard.description,
        "columnCount": 1,
        "userId": owner_user_id,
        "states": [],
        "homeTab": False,
        # Ops folders: the dashboard's `name` field carries a leading
        # "<folder>/" segment, and `namePath` mirrors the folder. This
        # matches the pattern in the vROpsTOP + Troubleshooting VMs +
        # tkopton reference bundles. Ops renders the dashboard in the
        # sidebar under the folder, showing only the portion after the
        # slash as the visible name. `namePath` alone (without the
        # slash in `name`) does NOT place the dashboard in a folder.
        "name": f"{dashboard.name_path}/{dashboard.name}" if dashboard.name_path else dashboard.name,
        "namePath": dashboard.name_path,
        "gridsterMaxColumns": 12,
        "rank": 0,
        "disabled": False,
        "id": dashboard.id,
        "locked": False,
        "dashboardNavigations": _render_dashboard_navigations(
            dashboard, targets_by_name if targets_by_name is not None else {}
        ),
        "widgetInteractions": interactions_json,
        "lastUpdateTime": now_ms,
        "widgets": widgets_json,
    }
    # Dashboard fidelity fields (dashboard_fidelity_wire_format.md); each is
    # emitted only when authored.
    if dashboard.time_range is not None:
        obj["states"] = [{
            "key": f"permDashboardTime_dashboard_{dashboard.id}",
            "value": DASHBOARD_TIME_RANGES[dashboard.time_range],
        }]
    if dashboard.disabled:
        obj["disabled"] = True
    if dashboard.edit_allowed is not None:
        obj["editAllowed"] = dashboard.edit_allowed
    if dashboard.doc_center_key is not None:
        obj["docCenterKey"] = dashboard.doc_center_key
    if dashboard.column_proportion is not None:
        obj["columnProportion"] = dashboard.column_proportion
    if dashboard.column_count is not None:
        obj["columnCount"] = dashboard.column_count
    if "temporary" in dashboard.omit:
        obj.pop("temporary")
    if "name_path" in dashboard.omit:
        obj.pop("namePath")
    if "folder_in_name" in dashboard.omit:
        obj["name"] = dashboard.name
    if "widget_interactions" in dashboard.omit:
        obj.pop("widgetInteractions")
    return obj


def widget_resource_shape_problems(dashboards_json: Iterable[Mapping]) -> "list[str]":
    """Widget ``config.resource`` values that mix the array and object forms.

    ``dashboards_json`` is rendered (or exported) dashboard dicts. Returns one
    sentence per offending widget, empty when all are well formed. The rule,
    without exception across the stock dashboards of 9.0.2 and 9.1.1:

    - an array element is ``{id, name}``: it must be an object whose
      ``id`` is a non-empty string (the exporter reads it as a value;
      inferred from its ``JSONObject["id"] not found``, not measured for
      null or "") and must carry neither ``resourceId`` nor
      ``resourceName``;
    - a single object is ``{resourceId, resourceName}`` (stock View pins add
      an ``id`` beside ``resourceId``; a stock TopologyGraph carries
      ``resourceName`` alone): it must not carry ``id`` or ``name`` without
      ``resourceId``.

    ``null``, ``[]`` and a missing key are fine. Evidence:
    knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.
    """
    problems: list[str] = []
    for d in dashboards_json:
        for w in d.get("widgets") or []:
            cfg = w.get("config")
            if not isinstance(cfg, Mapping) or "resource" not in cfg:
                continue
            res = cfg["resource"]
            where = (
                f"dashboard {d.get('name')!r} widget {w.get('title')!r} "
                f"({w.get('type')})"
            )
            if isinstance(res, list):
                for i, el in enumerate(res):
                    if not isinstance(el, Mapping):
                        problems.append(
                            f"{where}: resource[{i}] is {el!r}, not an {{id, name}} object"
                        )
                        continue
                    wrong = [k for k in ("resourceId", "resourceName") if k in el]
                    if wrong:
                        problems.append(
                            f"{where}: resource[{i}] carries {', '.join(wrong)} "
                            f"(the single-object form's keys; an array element "
                            f"takes id and name)"
                        )
                    elif not isinstance(el.get("id"), str) or not el["id"]:
                        problems.append(
                            f"{where}: resource[{i}] has no id (a non-empty "
                            f"string is required; got {el.get('id')!r})"
                        )
            elif isinstance(res, Mapping):
                wrong = [k for k in ("id", "name") if k in res]
                if wrong and "resourceId" not in res:
                    problems.append(
                        f"{where}: resource is a single object carrying "
                        f"{', '.join(wrong)} without resourceId (the array "
                        f"form's keys; a single object takes resourceId and "
                        f"resourceName)"
                    )
    return problems


def render_dashboards_bundle_json(
    dashboards: list[Dashboard],
    views_by_name: dict[str, ViewDef],
    owner_user_id: str,
    owning_adapter_kind: Optional[str] = None,
    known_dashboards: Optional[Iterable[Dashboard]] = None,
) -> str:
    """Render all of an owner's dashboards into the single
    dashboard/dashboard.json the VCF Ops content importer expects
    inside dashboards/<ownerUserId>. The `entries.resourceKind` table
    is a shared synthetic-id lookup for every resource kind referenced
    by any ResourceList widget across the bundle.

    Args:
        dashboards: Dashboard objects to render.
        views_by_name: ViewDef lookup keyed by name (for View-type widgets).
        owner_user_id: UUID string placed in ``userId`` / ``lastUpdateUserId``.
        owning_adapter_kind: When provided, populate ``entries.adapterKind``
            with a single binding entry and set ``dashboards[].adapterName``
            to this value.  Required for the platform's DashboardImporter to
            associate the dashboard with the owning adapter; without it the
            importer silently drops the dashboard.
            Spec ref: knowledge/context/cleanroom-spec/spec/18-pak-content-bundle.md §A1.
        known_dashboards: Extra dashboards a ``navigations: - dashboard:``
            name may resolve to (for example every dashboard in the repo when
            rendering one). The rendered ``dashboards`` are always part of
            the set. A referenced name that resolves to nothing, or to two
            dashboards with different ids, raises
            ``UnresolvedDashboardNavigationError``.
    """
    # Name to the distinct dashboards (by id) carrying it; the rendered
    # object is kept when the same dashboard also arrives via known.
    targets_by_name: dict[str, list[Dashboard]] = {}
    for d in list(dashboards) + list(known_dashboards or []):
        bucket = targets_by_name.setdefault(d.name, [])
        if all((b.id or "").lower() != (d.id or "").lower() for b in bucket):
            bucket.append(d)
    kind_index: dict[tuple[str, str], int] = {}
    for d in dashboards:
        for w in d.widgets:
            # ResourceList widgets contribute their explicit resource_kinds
            for rk in w.resource_kinds:
                key = (rk.adapter_kind, rk.resource_kind)
                if key not in kind_index:
                    kind_index[key] = len(kind_index)
            # Scoreboard and MetricChart widgets contribute kinds via metric
            # specs, after the multi-kind summary_for fan-out so every fanned
            # kind gets an entries.resourceKind[] slot.
            if (
                w.type == "Scoreboard" and w.scoreboard_config
                and w.scoreboard_config.metric_mode != "resource"
            ):
                for spec in _fan_out_summary_specs(
                    w.scoreboard_config.metrics, d.summary_kinds, w.self_provider
                ):
                    key = (spec.adapter_kind, spec.resource_kind)
                    if key not in kind_index:
                        kind_index[key] = len(kind_index)
            elif w.type == "MetricChart" and w.metric_chart_config:
                for spec in _fan_out_summary_specs(
                    w.metric_chart_config.metrics, d.summary_kinds, w.self_provider
                ):
                    key = (spec.adapter_kind, spec.resource_kind)
                    if key not in kind_index:
                        kind_index[key] = len(kind_index)
            # HealthChart and ParetoAnalysis use a flat single metric spec,
            # one (adapter_kind, resource_kind) pair per widget
            elif w.type == "HealthChart" and w.health_chart_config:
                key = (w.health_chart_config.adapter_kind, w.health_chart_config.resource_kind)
                if key not in kind_index:
                    kind_index[key] = len(kind_index)
                for rk in (w.tag_filter.resource_kinds if w.tag_filter else []):
                    key = (rk.adapter_kind, rk.resource_kind)
                    if key not in kind_index:
                        kind_index[key] = len(kind_index)
            elif w.type == "ParetoAnalysis" and w.pareto_analysis_config:
                key = (w.pareto_analysis_config.adapter_kind, w.pareto_analysis_config.resource_kind)
                if key not in kind_index:
                    kind_index[key] = len(kind_index)
                for col in w.pareto_analysis_config.additional_columns:
                    key = (col.adapter_kind, col.resource_kind)
                    if key not in kind_index:
                        kind_index[key] = len(kind_index)
            elif w.type == "Heatmap" and w.heatmap_config:
                # Each tab contributes two kinds: the subject resource kind and
                # the groupBy resource kind. Both must appear in entries.resourceKind[]
                # so configs[].resourceKind and groupBy.typeId resolve correctly.
                for tab in w.heatmap_config.tabs:
                    subj_key = (tab.adapter_kind, tab.resource_kind)
                    if subj_key not in kind_index:
                        kind_index[subj_key] = len(kind_index)
                    if tab.group_by_kind:
                        gb_adapter = tab.group_by_adapter or tab.adapter_kind
                        gb_key = (gb_adapter, tab.group_by_kind)
                        if gb_key not in kind_index:
                            kind_index[gb_key] = len(kind_index)
                    for rk in (tab.tag_filter.resource_kinds if tab.tag_filter else []):
                        tf_key = (rk.adapter_kind, rk.resource_kind)
                        if tf_key not in kind_index:
                            kind_index[tf_key] = len(kind_index)
            elif w.type == "PropertyList" and w.property_list_config:
                for spec in _fan_out_summary_specs(
                    w.property_list_config.properties, d.summary_kinds, False
                ):
                    key = (spec.adapter_kind, spec.resource_kind)
                    if key not in kind_index:
                        kind_index[key] = len(kind_index)
            elif w.type == "ResourceRelationshipAdvanced" and w.resource_relationship_advanced_config:
                for rk in w.resource_relationship_advanced_config.resource_kinds:
                    key = (rk.adapter_kind, rk.resource_kind)
                    if key not in kind_index:
                        kind_index[key] = len(kind_index)
    # Build resource index for self-provider pinned View, ProblemAlertsList,
    # AlertVolume, and HealthChart widgets, pinned Scoreboards and
    # ``pin_to_world`` AlertLists.  Those are the widgets that reference
    # entries.resource[] in their widget configs; other self-provider types
    # (MetricChart, Heatmap, an unpinned Scoreboard or AlertList) use
    # "resource": [] and don't need an entry here.
    #
    # IMPORTANT: the key is the CONTAINER resource, not the raw pin target.
    # When the YAML pins a View to a leaf kind (e.g. VMWARE/HostSystem), the
    # importer cannot resolve "entries.resource[name='HostSystem']" because no
    # resource on the instance carries that name.  _resolve_view_pin redirects
    # leaf-kind pins to the adapter's world singleton (e.g. "vSphere World")
    # which DOES exist on every vSphere-connected instance.  For world kinds
    # (e.g. vcfcf_compliance/ComplianceWorld) the kind name equals the resource
    # name, so _resolve_view_pin returns them unchanged.
    #
    # HealthChart widgets don't require a ``pin:`` block, a self-provider
    # HealthChart's own ``adapter_kind``/``resource_kind`` (already required
    # for the metric's resourceKindId) doubles as the implicit pin target via
    # ``_self_provider_pin_container``. An explicit ``pin:`` still wins if set.
    #
    # The resource_index maps (container_adapter_kind, container_resource_kind)
    # to a 0-based slot matching entries.resource[].internalId.
    # resource_name_map stores the display name for each container key, which
    # may differ from the resource_kind (e.g. "Virtual Machines" vs
    # "VirtualMachine" for a custom group).
    #
    # The key is the (adapter_kind, resource_kind, display name) triple: a
    # resource-mode Scoreboard pins by display name ("License Usage") and
    # must not share a slot with a kind-named pin of the same kind.
    resource_index: dict[tuple[str, str, str], int] = {}
    for d in dashboards:
        for w in d.widgets:
            container = None
            if w.self_provider and w.type in ("View", "ProblemAlertsList", "AlertVolume") and w.pin:
                container = _resolve_view_pin(w.pin.adapter_kind, w.pin.resource_kind, w.pin.name)
            elif w.self_provider and w.type == "HealthChart" and w.health_chart_config:
                cfg = w.health_chart_config
                container = _self_provider_pin_container(
                    w, cfg.adapter_kind, cfg.resource_kind
                )
            elif (
                w.type == "Scoreboard" and w.scoreboard_config
                and w.scoreboard_config.metric_mode == "resource"
                and w.scoreboard_config.resource is not None
            ):
                r = w.scoreboard_config.resource
                container = (r.adapter_kind, r.resource_kind, r.name)
            elif w.type == "Scoreboard" and w.scoreboard_config and w.scoreboard_config.pin_resource:
                container = _resolve_view_pin(w.pin.adapter_kind, w.pin.resource_kind, w.pin.name)
            if container is not None:
                if container not in resource_index:
                    resource_index[container] = len(resource_index)
    # A pin_to_world AlertList binds vSphere World through the same table.
    # Registered in a second pass so every other widget keeps the slot it
    # had before AlertList pins were registered here (the AlertList used to
    # write slot 0 literally and register nothing).
    if ALERT_LIST_WORLD_PIN not in resource_index and any(
        w.type == "AlertList" and w.alert_list_config and w.alert_list_config.pin_to_world
        for d in dashboards for w in d.widgets
    ):
        resource_index[ALERT_LIST_WORLD_PIN] = len(resource_index)

    entries_resource_kind = [
        {
            "resourceKindKey": rk_kind,
            "internalId": f"resourceKind:id:{idx}_::_",
            "adapterKindKey": rk_adapter,
        }
        for (rk_adapter, rk_kind), idx in kind_index.items()
    ]
    entries_resource = [
        {
            "resourceKindKey": res_kind,
            "internalId": f"resource:id:{idx}_::_",
            "adapterKindKey": res_adapter,
            "identifiers": [],
            "name": res_name,
        }
        for (res_adapter, res_kind, res_name), idx in resource_index.items()
    ]
    entries: dict = {"resourceKind": entries_resource_kind}
    # A1: emit entries.adapterKind when an owning adapter is specified.
    # The importer uses this to bind the dashboard to the adapter's content
    # namespace; without it the dashboard is silently dropped on pak install.
    # Spec ref: knowledge/context/cleanroom-spec/spec/18-pak-content-bundle.md §A1.
    if owning_adapter_kind:
        entries["adapterKind"] = [
            {
                "internalId": "adapterKind:id:0_::_",
                "adapterKindKey": owning_adapter_kind,
            }
        ]
    if entries_resource:
        entries["resource"] = entries_resource
    # Derive the envelope UUID deterministically from the sorted dashboard
    # IDs so that repeated builds of identical content yield the same bytes.
    # The envelope UUID is an import-session identifier only, VCF Ops does
    # not persist it after import.
    _id_seed = ",".join(sorted(d.id for d in dashboards)).encode()
    _envelope_uuid = str(uuid.UUID(bytes=hashlib.sha256(_id_seed).digest()[:16], version=4))

    def _build_dashboard_with_adapter(d: Dashboard) -> dict:
        obj = _build_dashboard_obj(
            d, views_by_name, kind_index, resource_index, owner_user_id,
            targets_by_name=targets_by_name,
        )
        # A1: set adapterName on each dashboard object so the importer can file it.
        if owning_adapter_kind:
            obj["adapterName"] = owning_adapter_kind
        return obj

    dashboards_json = [_build_dashboard_with_adapter(d) for d in dashboards]
    problems = widget_resource_shape_problems(dashboards_json)
    if problems:
        raise WidgetResourceShapeError(
            "rendered widget config.resource breaks the product's shape rule "
            "(an array element is {id, name}; a single object is {resourceId, "
            "resourceName}). Importing it would break the dashboard export "
            "for the whole owner: " + "; ".join(problems)
        )
    return json.dumps(
        {
            "uuid": _envelope_uuid,
            "entries": entries,
            "dashboards": dashboards_json,
        }
    )
