"""YAML -> in-memory dashboard / view definition models.

UUIDs are random uuid4 values stored in each view / dashboard YAML's
`id` field, minted on first validate and never touched again. This
matches the super metric loader's contract (see
`knowledge/context/authoring/uuids_and_cross_references.md`) and means rename-safe
install: changing a view or dashboard's name does not change its id,
so the existing server-side object is updated in place on re-sync.

This module is the parse and validate half (vcf-cf-tooling-core, M2 row 2).
It never writes: a YAML with no ``id`` is reported through the
``on_missing_id`` callback (the factory's ``vcfcf_dashboards.loader`` passes
its minting function; a library caller that omits it gets a
``DashboardValidationError``). Provenance likewise comes from the
``provenance_of`` callback, defaulting to ``""`` (unknown), because deriving
it needs a repo layout the library must not assume.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Union

import yaml

from vcfcf_core.naming import FACTORY_PREFIX, FACTORY_PREFIX_LABEL, framework_prefix_problem, has_factory_prefix, id_basis_name

from .yaml_utils import strict_load as _strict_load

# Stable namespace for derived UUIDs. Do NOT change once content has
# been deployed, every dashboard/view id is derived from this.
NS = uuid.UUID("4b8d2c10-1f9e-4f4f-9b90-0e8f6a8e2a12")


class DashboardValidationError(ValueError):
    pass


def stable_id(kind: str, name: str) -> str:
    return str(uuid.uuid5(NS, f"{kind}::{name}"))


# Transformation enum whitelist, verified against real exported view XML.
# See knowledge/context/wire-formats/view_column_wire_format.md §Per-column transformations.
# MIN/SUM/LAST/TIMESTAMP/TIME_POINT confirmed present in live 13.6 MB export
# (ops-recon 2026-05-27): MIN=15 uses, SUM=59, LAST=138, TIMESTAMP=24, TIME_POINT=12.
# STDDEV and HIGH_WATER_MARK confirmed absent (zero hits).
_VALID_TRANSFORMATIONS: set[str] = {
    "CURRENT", "NONE", "AVG", "MAX", "MIN", "SUM", "LAST",
    "PERCENTILE", "TIMESTAMP", "TIME_POINT",
    "TREND", "FORECAST", "TRANSFORM_EXPRESSION",
}

# Time-interval-selector unit whitelist.
_VALID_TIME_WINDOW_UNITS: set[str] = {
    "MONTHS", "WEEKS", "DAYS", "HOURS", "MINUTES", "YEARS",
}


@dataclass
class ViewTimeWindow:
    """View-wide aggregation time window, rendered as a time-interval-selector
    Control at the top of the Controls block.

    ``unit`` must be one of MONTHS, WEEKS, DAYS, HOURS, MINUTES, YEARS.
    ``count`` is a positive integer.

    This window applies to ALL aggregating columns in the view (AVG, MAX,
    PERCENTILE, TRANSFORM_EXPRESSION). Per-column time windows are not
    supported by VCF Ops, one view, one window.
    See knowledge/context/wire-formats/view_column_wire_format.md §Limitations.
    """
    unit: str   # MONTHS|WEEKS|DAYS|HOURS|MINUTES|YEARS
    count: int  # positive integer
    advanced_time_mode: bool = False
    # start_period/end_period: only observed pairing in the vendor corpus is
    # PREVIOUS/NOW (the sole advancedTimeMode=true control found across the
    # full reference corpus, "vSphere Cluster HA Admission Control status",
    # View - Set 3.xml, ViewDef fc64c67a-d5b0-4a03-a10b-767b9b247120). Left
    # free-form (not a closed enum) since the wider vocabulary is unknown,
    # see FB-011 / knowledge/context/feedback_queue.md. The renderer defaults
    # both to PREVIOUS/NOW when advanced_time_mode is true and these are
    # unset, since advanced mode with no range is the leading suspect for
    # the "View request timed out" bug.
    start_period: Optional[str] = None
    end_period: Optional[str] = None


@dataclass
class InstancedGroupSpec:
    """Instanced-group column config, one row/column-set per instance of a
    colon-syntax metric group (e.g. one row per license name under
    ``vCommunity|Licensing:<name>|...``).

    Vendor wire format (ground truth, RULE-016 read-only reference):
      reference/references/vmbro_vcf_operations_vcommunity/Management Pack/content/reports/
        ESXi Host License Information vCommunity.xml (Licensing group)
        ESXi Packages.xml                              (Packages group)
        Windows Services vCommunity.xml                (Guest OS|Services group)
      All three ship an ``attributes-selector`` Control whose first
      ``attributeInfos`` Item is a "driver" column carrying
      ``attributeKey=Instance Name``, ``isInstancedGroup=true``,
      ``showInstanceName``, ``instanceGroupName`` and ``keepInstanceSummary``.
      Every subsequent Item in the same view is a normal-looking column whose
      ``attributeKey`` embeds one *representative* instance name in the
      colon segment (e.g. ``vCommunity|Licensing:Evaluation Mode|Edition Key``,
      ``vCommunity|Configuration|Packages:atlantic|Package Name``,
      ``vCommunity|Guest OS|Services:DHCP Client|Service Name``). VCF Ops
      expands these into one row per instance found on the resource at
      render time, the embedded instance name is a *sample* used to
      identify the group+suffix pattern, not a filter.

    AMBIguity (flagged per brief, not guessed): whether the *value* of the
    embedded sample instance name matters to the server's instanced-group
    matching (vs. being purely cosmetic / first-seen-at-authoring-time) is
    not verifiable from static XML alone. This loader requires the author
    to supply ``sample_instance`` explicitly (no default) so the choice is
    visible in the YAML and in code review, rather than silently guessing
    a placeholder. Recommend confirming behavior against a live instance
    via api-explorer / ops-recon before relying on the exact string.

    ``name`` (-> instanceGroupName) is emitted verbatim. The vendor pak
    uses the literal ``GROUP_vCommunity`` for every one of its own
    user-defined instanced groups (Licensing, Packages, Guest OS Services)
    regardless of the underlying metric family, see the three files
    above. VMware's own built-in instanced groups use different literal
    tokens (``GROUP_net``, ``GROUP_cpu``, ``GROUP_disk``, ...; see
    ``View - Set 4.xml`` in the same directory). The factory does not
    validate ``name`` against a known enum, treat it as an opaque
    wire-format token the author supplies.

    Two column roles, distinguished by whether ``prefix``/``suffix`` are set:

    - Driver column (``prefix``/``suffix`` both unset): the single
      "Instance Name" pseudo-column that turns on instanced-group mode
      for the view. ``show_instance_name`` / ``keep_instance_summary``
      apply here.
    - Member column (``prefix`` AND ``suffix`` both set): a data column
      belonging to the group. The loader synthesizes the wire
      ``attributeKey`` as ``f"{prefix}:{sample_instance}|{suffix}"``.
      Authors must NOT also set ``attribute:`` on a member (or driver)
      column, see ``ViewDef.validate()`` for the rejection.
    """
    name: str
    prefix: Optional[str] = None
    suffix: Optional[str] = None
    sample_instance: Optional[str] = None
    show_instance_name: bool = True
    keep_instance_summary: bool = False

    @property
    def is_driver(self) -> bool:
        return not self.prefix and not self.suffix


@dataclass
class TimeSegmentSpec:
    """A time-segment ("Interval Breakdown") pseudo-column on a list view.

    Turns a list view into one row per time bucket (for example one row
    per month over a ``time_window`` of ``YEARS x 1``) instead of one row
    per object. The column carries no metric; the sibling metric columns
    are sampled once per bucket.

    Wire format (verbatim vendor export, RULE-016 read-only reference:
    reference/docs/extracted/view-time-segment/, column 0 of the
    ``[VCF Consumption Overview v2] VCF Licensing Overtime`` ViewDef)::

        <Property name="objectType" value="RESOURCE"/>
        <Property name="attributeKey" value="Interval Breakdown"/>
        <Property name="rollUpCount" value="0"/>
        <Property name="sortCriteria" value="false"/>
        <Property name="isTimeSegment" value="true"/>
        <Property name="breakdownBy" value="MONTHS"/>
        <Property name="startingOnUnit" value="WEEKS"/>
        <Property name="startingOnCount" value="1"/>
        <Property name="displayName" value="Month"/>

    No adapterKind/resourceKind/rollUpType/transformations/isProperty
    properties: the renderer emits exactly the nine above, in that order.
    ``attributeKey`` is the literal ``Interval Breakdown`` (synthesized by
    the loader, never author-supplied). Only ``breakdownBy=MONTHS`` with
    ``startingOnUnit=WEEKS`` / ``startingOnCount=1`` is evidence-backed;
    the other time units are accepted because they share the
    time-interval-selector enum, but are unverified on a live instance.
    Evidence exists only for list views; the loader rejects the column on
    distribution and trend views.

    YAML::

        columns:
          - display_name: Month
            time_segment:
              breakdown_by: MONTHS
              starting_on_unit: WEEKS    # optional, default WEEKS
              starting_on_count: 1       # optional, default 1
    """
    breakdown_by: str
    starting_on_unit: str = "WEEKS"
    starting_on_count: int = 1


def is_string_attribute(value) -> bool:
    """Whether a column's wire ``isStringAttribute`` value marks a string
    attribute column: exactly ``"true"`` (a ``"True"`` or a missing value is
    not). The one wire-side test every reverse path uses (``import-local``
    through ``importer.compare``, ``/extract``, ``reverse_local`` and
    ``dashboards.reverse``; issue #361): such a column becomes
    ``is_string_attribute: true`` and each of its bounds is kept as the wire
    string. The view loader then reads the YAML flag (:func:`numeric_bound`)."""
    return value == "true"


def numeric_bound(col: "ViewColumn", v) -> bool:
    """True when the color bound ``v`` of view column ``col`` is a number:
    set, not a bool, a number spelling, and not on a string attribute column
    (``is_string_attribute: true``, the wire's ``isStringAttribute="true"``),
    where VCF Ops matches every bound as text."""
    if v is None or isinstance(v, bool) or col.is_string_attribute:
        return False
    try:
        float(str(v))
        return True
    except ValueError:
        return False


@dataclass
class ViewColumn:
    attribute: str
    display_name: str
    unit: str = ""  # preferredUnitId, optional
    # Per-column metric transformation.
    # One of: CURRENT NONE AVG MAX PERCENTILE TREND FORECAST TRANSFORM_EXPRESSION
    # Default CURRENT matches the list-view default for existing views.
    transformation: Optional[str] = None
    # Required when transformation == "PERCENTILE". Range 1..99.
    percentile: Optional[int] = None
    # Required when transformation == "TRANSFORM_EXPRESSION".
    # Arbitrary arithmetic formula; only `avg` is bound as a symbol.
    transform_expression: Optional[str] = None
    # Required when transformation == "TIME_POINT".
    # The metric key whose extreme timestamp this column displays.
    metric_to_relate_with: Optional[str] = None
    # Display label for the related metric (shown in column header tooltip).
    localized_metric_to_relate_with: Optional[str] = None
    # Which extreme of the related metric to find: "MAX" or "MIN".
    operator_to_relate_with: Optional[str] = None
    # Per-column color thresholds. See knowledge/context/wire-formats/view_column_wire_format.md.
    # On an is_string_attribute column every bound is the exact text to
    # match (a str, rendered verbatim); elsewhere a number is a float
    # (numeric_bound). view_fidelity_wire_format.md §String-column bounds.
    yellow_bound: Optional[Union[float, str]] = None
    orange_bound: Optional[Union[float, str]] = None
    # red_bound accepts float for numeric, str for property-match (e.g. "Powered Off")
    red_bound: Optional[Union[float, str]] = None
    # Required when all three numeric bounds are set.
    # False = higher is worse (red=high). True = lower is worse (red=low).
    ascending_range: Optional[bool] = None
    # True when the attribute is a string property (e.g. VCF-CF Compliance|profile_name).
    # Controls isProperty and isStringAttribute in the rendered XML.
    # Default False preserves existing behaviour for numeric metric columns.
    is_property: bool = False
    is_string_attribute: bool = False
    # Instanced-group column config. When set, `attribute` is synthesized by
    # the loader (driver -> "Instance Name"; member ->
    # "{prefix}:{sample_instance}|{suffix}") and must not be author-supplied.
    # See InstancedGroupSpec docstring for the wire format and citations.
    instanced_group: Optional["InstancedGroupSpec"] = None
    # Time-segment ("Interval Breakdown") pseudo-column. When set,
    # `attribute` is synthesized by the loader as the literal
    # "Interval Breakdown" and the column renders the isTimeSegment wire
    # shape instead of a metric column. See TimeSegmentSpec.
    time_segment: Optional["TimeSegmentSpec"] = None
    # Per-column kind binding for multi-subject views (YAML `subject:` on
    # the column, `{adapter_kind, resource_kind}`). On the product the
    # column's adapterKind/resourceKind Properties are a kind FILTER, not
    # metadata: a bound column renders null on rows of every other subject
    # kind. So in a view with 2+ `subjects:` the renderer emits NO
    # adapterKind/resourceKind for a column unless this is set, and then
    # names exactly this kind (which must be one of the view's subjects).
    # Single-subject views ignore it (they always bind to their one kind).
    # Evidence: knowledge/context/api-surface/view_multi_subject_column_binding.md.
    subject: Optional["ViewSubject"] = None
    # Default sort (YAML `sort: asc | desc`, issue #175). The product keeps
    # a view's opening sort on the column, not on the dashboard widget:
    # `<Property name="sortCriteria" value="true|false"/>` (true ascending,
    # false descending), so every widget embedding the view opens sorted
    # this way. At most one column per view, list views only, not on
    # time_segment or instanced_group columns (see ViewDef.validate).
    # Wire format: knowledge/context/wire-formats/
    # dashboard_sort_color_default_summary_rows.md §#175.
    sort: Optional[str] = None
    # Per-column roll-up (YAML `roll_up_type`, `roll_up_count`,
    # `roll_up_unit`). None = the renderer's historical default for the
    # column kind (generic: AVG or NONE for super metrics, count 1;
    # instanced-group member: NONE, or absent on a property, count 0).
    # Wire format: knowledge/context/wire-formats/view_fidelity_wire_format.md.
    roll_up_type: Optional[str] = None
    roll_up_count: Optional[int] = None
    roll_up_unit: Optional[str] = None
    # `useSymptomThresholds` Property. Only `false` is evidenced.
    use_symptom_thresholds: Optional[bool] = None
    # addTimestampAsColumn / isShowRelativeTimestamp. None = the historical
    # `false` on both.
    add_timestamp_as_column: Optional[bool] = None
    show_relative_timestamp: Optional[bool] = None
    # Wire Properties this column must NOT emit (YAML `omit:`), by YAML
    # field name, from _COLUMN_OMITTABLE. Empty = emit every default.
    omit: List[str] = field(default_factory=list)
    # localizedAttributeName, distribution `additional_columns:` only
    # (YAML `localized_name`).
    localized_attribute_name: Optional[str] = None


# YAML `sort:` value -> sortCriteria wire value.
_COLUMN_SORT_CRITERIA: dict[str, str] = {"asc": "true", "desc": "false"}

# Roll-up vocabulary, every value in the vendor corpus (vmbro reference
# pak plus the 9.1.1 and 8.18.7 built-in view exports): rollUpType is AVG
# or NONE; rollUpUnit appears only beside rollUpType=AVG.
_VALID_ROLL_UP_TYPES: frozenset[str] = frozenset({"AVG", "NONE"})
_VALID_ROLL_UP_UNITS: frozenset[str] = frozenset({"MINUTES", "HOURS", "DAYS", "WEEKS", "MONTHS"})

# YAML column `omit:` names -> the wire Property name(s) they suppress.
# Each entry is a Property the product's own exports carry on some columns
# and leave out on others; `omit:` reproduces the leave-out exactly.
_COLUMN_OMITTABLE: dict[str, tuple[str, ...]] = {
    "roll_up_type": ("rollUpType",),
    "transformation": ("transformations",),
    "add_timestamp_as_column": ("addTimestampAsColumn",),
    "show_relative_timestamp": ("isShowRelativeTimestamp",),
    "ascending_range": ("ascendingRange",),
    "display_name": ("displayName",),
    "is_property": ("isProperty",),
    "subject": ("adapterKind", "resourceKind"),
}

# YAML view `omit:` names. `metadata` and `pagination` drop the whole
# control; `include_resource_creation_time` drops one metadata Property.
_VIEW_OMITTABLE: frozenset[str] = frozenset(
    {"metadata", "pagination", "include_resource_creation_time"}
)

# `<Usage>` values, in the order the product always emits them.
_USAGE_ORDER: tuple[str, ...] = ("dashboard", "report", "details", "content")
# The `<Usage>` sets the vendor corpora carry (9.1.1 851, 8.18.7 778,
# vCommunity 0.8.1 189 ViewDefs): all four (the default), and three
# subsets. No export drops `content`, and only the full set has `details`.
_USAGE_SETS: tuple[frozenset, ...] = (
    frozenset({"dashboard", "report", "details", "content"}),
    frozenset({"dashboard", "report", "content"}),
    frozenset({"report", "content"}),
    frozenset({"dashboard", "content"}),
)

# SubjectType `type=` values.
_VALID_SUBJECT_TYPES: frozenset[str] = frozenset({"descendant", "self"})
_DEFAULT_SUBJECT_TYPES: tuple[str, ...] = ("descendant", "self")

_HEX_COLOR_RE = re.compile(r"^[0-9A-Fa-f]{6}$")

# A super metric written as its raw wire key: a ``Super Metric|`` prefix
# (any case) or an ``sm_<uuid>`` anywhere in the attribute. Additional
# columns take only the ``supermetric:"<name>"`` form (cross-reference
# convention: by name, never raw UUID).
_SM_LITERAL_RE = re.compile(
    r"(?i)^\s*super\s*metric\s*\||(?:^|[^0-9a-z_])sm_[0-9a-f]{8}-?[0-9a-f]{4}"
)


@dataclass
class SummaryRow:
    """One summary (totals) row on a list view: one ``summaryInfos`` Item.

    YAML ``summary:`` takes any of three forms (issue #168):

    - ``true``: one row, label ``Summary``, ``SUM`` over every column.
    - one mapping: one row, unchanged from the original contract::

          summary:
            display_name: Total
            aggregation: SUM
            columns: [1, 2]

    - a list of mappings: one row per entry, rendered in authored order,
      each with its own label, aggregation and columns::

          summary:
            - display_name: Average
              aggregation: AVG
              columns: [1]
            - display_name: Worst
              aggregation: MAX
              columns: [1, 2]

    Per entry: ``display_name`` (default ``Summary``), ``aggregation``
    (default ``SUM``; one of ``SUM``, ``AVG``, ``MIN``, ``MAX``,
    ``DEVIATION``, every one seen in vendor exports, ``DEVIATION`` as the
    "Standard Deviation" row of the Oracle EM pak's ``Oracle Databases
    Overview`` list view) and ``columns`` (0-based column indexes; omitted
    means every column). ``COUNT`` is not accepted: no export carries it.

    On a ``presentation: list`` view each entry is an extra row under the
    data; on ``presentation: summary`` each entry becomes a column. Wire
    format: knowledge/context/wire-formats/
    dashboard_sort_color_default_summary_rows.md §#168.
    """
    display_name: str = "Summary"
    aggregation: str = "SUM"  # SUM, AVG, MIN, MAX, DEVIATION
    # Column indexes to aggregate. None = all columns.
    column_indexes: List[int] | None = None


# Summary-row aggregations the loader accepts: exactly the values seen in
# vendor exports (reference corpus including the tvs/ paks, and devel,
# 2026-10-23): SUM 58, AVG 29, MAX 15, MIN 9, DEVIATION 1 (Oracle EM pak,
# "Oracle Databases Overview"). COUNT appears in no export and is not
# accepted (RULE-002).
_VALID_SUMMARY_AGGREGATIONS: frozenset[str] = frozenset(
    {"SUM", "AVG", "MIN", "MAX", "DEVIATION"}
)


# Valid data_type values and their allowed presentation types.
_VALID_PRESENTATIONS: dict[str, set[str]] = {
    "list": {"list", "summary"},
    "distribution": {"bar-chart", "pie-chart", "donut-chart"},
    "trend": {"line-chart"},
}

# Attribute-name substrings (case-insensitive, matched anywhere in the
# `attribute:` key) that historically indicate a string/enum/boolean VCF Ops
# *resource property* rather than a genuine numeric metric. Used only to
# power the distribution-view "no data" validate-time WARNING below.
#
# Root cause: DEF-012, documented in
# knowledge/context/api-surface/distribution_view_no_data.md. A
# `data_type: distribution` column that is really a string property but is
# declared `is_property: false` (the default) renders with a fixed numeric
# histogram (buckets min/max/count) instead of a DISCRETE bucket set, the
# widget then queries the metric subsystem for a numeric metric that does
# not exist and silently shows "No data to display" / "Metrics displaying
# 0 of N". The fix shape is `is_property: true` + `is_string_attribute:
# true` + `buckets: {dynamic: true, calc_function: DISCRETE}`.
#
# This is deliberately an allowlist of *suspicion*, not a blocklist of
# certainty: a false negative (an unusual property name this list doesn't
# catch) is acceptable for a WARNING; a false positive on a genuinely
# numeric metric distribution is not. Calibrated against every real
# `data_type: distribution` view attribute in
# content/sdk-adapters/vcommunity-vsphere/views/ (2026-07-14, tooling),
# zero collisions with the numeric set (counts, sizes, GHz, percentages,
# reservations, limits, latencies, capacities, VMDK/RDM counts, datastore/
# host counts) while catching the version/model/enabled/policy/available/
# behavior/technology-shaped properties that produced DEF-012.
_DISTRIBUTION_PROPERTY_ATTR_HINTS = (
    "version", "model", "polic", "enabled", "available", "allow",
    "behavior", "technolo", "vendor", "status", "state", "capabilit",
    "name", "type", "mode", "level",
)


@dataclass
class BucketsConfig:
    """Bucketing configuration for distribution views.

    Two modes:
    - Fixed numeric histogram: is_dynamic=False + min_value/max_value/count
    - Discrete grouping: is_dynamic=True + calc_function="DISCRETE"
      (works for string properties)
    """
    count: int = 10
    min_value: float = 0.0
    max_value: float = 100.0
    is_dynamic: bool = False
    calc_function: str = "DISCRETE"  # used only when is_dynamic=True
    # Whether the YAML set `count` / `calc_function` explicitly. The
    # historical render emits bucketCount only in fixed mode and
    # dynamicCalcFunction only in dynamic mode; an explicit value is also
    # emitted in the other mode (vendor shape), an implicit one never is.
    count_set: bool = False
    calc_function_set: bool = False
    # Explicit bucket ranges (YAML `ranges:`) -> bucketInfos. Fixed mode
    # only; renders dynamicCalcFunction=SIMPLEMAXMIN, the only function
    # the vendor corpus pairs with bucketInfos.
    ranges: List["BucketRange"] = field(default_factory=list)
    # `isSum` Property; None = not emitted (historical).
    is_sum: Optional[bool] = None


@dataclass
class BucketRange:
    """One explicit distribution bucket: one ``bucketInfos`` Item."""
    start: Union[int, float]
    end: Union[int, float]
    color: Optional[str] = None  # bucketColor, RRGGBB without '#'


@dataclass
class SubjectFilterCondition:
    """One condition in a SubjectType metric/property filter.

    Vendor wire format (ground truth, RULE-016 read-only reference):
      reference/references/vmbro_vcf_operations_vcommunity/Management Pack/
        content/reports/View - Collection01.xml:7-9, ``VM Network Top
        Talkers``:
          <SubjectType adapterKind="VMWARE" filter="[[{&quot;condition&quot;:
            &quot;GREATER_THAN&quot;,&quot;transform&quot;:&quot;AVG&quot;,
            &quot;metricKey&quot;:&quot;net|usage_average&quot;,
            &quot;metricValue&quot;:{&quot;isStringMetric&quot;:false,
            &quot;value&quot;:12},&quot;businessHours&quot;:false,
            &quot;filterType&quot;:&quot;metrics&quot;}]]" resourceKind=
            "VirtualMachine" type="descendant"/>

    Decoded, the ``filter=`` attribute is a JSON array-of-arrays:
    the outer array is OR'd groups, each inner array is AND'd
    conditions within that group, confirmed by surveying every
    ``filter="..."`` occurrence across the vendor reference corpus
    (``View - Collection01.xml``, ``View - Set {1,2,3,4}.xml``,
    ``Dell EMC Server Details Workbench.xml``, ~35 unique filter
    strings total). Two AND'd conditions in one group:
      ``[[{mem|guestOSMemNotCollecting==1},{summary|running==1}]]``
    Multiple OR'd single-condition groups:
      ``[[{sys|poweredOn==0}],[{runtime|connectionState==notConnected}],
        ...]``

    Fields observed across the whole survey (fail-closed: only these
    are accepted; anything else the vendor corpus doesn't prove is
    rejected rather than silently passed through):
      - ``filterType``: ``"metrics"`` | ``"properties"``
      - ``metricKey``: the same colon/pipe metric-key syntax used
        elsewhere in this loader (e.g. ``net|usage_average``).
      - ``condition``: originally ``"EQUALS"`` | ``"NOT_EQUALS"`` |
        ``"GREATER_THAN"``; widened 2026-11-12 to the eight comparators
        the built-in view exports carry (see ``_VALID_CONDITIONS``).
      - ``metricValue``: ``{"isStringMetric": bool, "value": ...}``,
        ``isStringMetric`` is derived from the Python type of ``value``
        (str -> true, int/float -> false); every observed occurrence is
        consistent with this rule, including string-typed "true"/"false"
        literals (e.g. ``config|extraConfig|vcpu_hotadd == "true"`` has
        ``isStringMetric: true`` despite looking boolean).
      - ``transform`` (optional): ``"AVG"`` | ``"CURRENT"``, omitted
        entirely in several vendor examples; widened 2026-11-12 to
        ``LAST``/``SUM``/``MAX`` from the built-in exports.
      - ``businessHours`` (optional bool), omitted in several vendor
        examples; when present, always paired with a metrics-type,
        transform-bearing condition in the corpus (co-occurrence, not
        a proven hard requirement, the loader does not enforce the
        pairing since no counter-example was found to test against).

    Key order on the JSON object mirrors the ``VM Network Top Talkers``
    fixture exactly (``condition``, ``transform``, ``metricKey``,
    ``metricValue``, ``businessHours``, ``filterType``) so the byte-exact
    regression test can assert against the vendor XML verbatim, the
    corpus shows the key order varies vendor-side (JS object literal
    insertion order, not a schema constraint), so this is a rendering
    choice, not a proven requirement, but it keeps our one currently-
    ported fixture byte-identical to source.
    """
    filter_type: str          # "metrics" | "properties"
    metric_key: str
    condition: str             # see _VALID_CONDITIONS
    value: Union[str, int, float, None]
    transform: Optional[str] = None       # see _VALID_TRANSFORMS
    business_hours: Optional[bool] = None
    # Explicit isStringMetric, only for a null value (EXISTS/NOT_EXISTS),
    # where it cannot be derived from the value's type.
    string_metric: Optional[bool] = None

    _VALID_FILTER_TYPES = {"metrics", "properties"}
    # 2026-11-12 audit of every SubjectType filter in the 9.1.1 and 8.18.7
    # built-in view exports and the vCommunity 0.8.1 pak (1,161 conditions):
    # EQUALS, NOT_EQUALS, GREATER_THAN, LESS_THAN, CONTAINS, NOT_CONTAINS,
    # EXISTS, NOT_EXISTS. No other comparator appears.
    _VALID_CONDITIONS = {
        "EQUALS", "NOT_EQUALS", "GREATER_THAN", "LESS_THAN",
        "CONTAINS", "NOT_CONTAINS", "EXISTS", "NOT_EXISTS",
    }
    _VALUELESS_CONDITIONS = {"EXISTS", "NOT_EXISTS"}
    # Same audit: transform is absent, CURRENT, AVG, LAST, SUM or MAX.
    _VALID_TRANSFORMS = {"AVG", "CURRENT", "LAST", "SUM", "MAX"}

    @property
    def is_string_metric(self) -> bool:
        if self.value is None:
            return bool(self.string_metric)
        return isinstance(self.value, str)

    def validate(self, view_name: str) -> None:
        if not self.metric_key.strip():
            raise DashboardValidationError(
                f"view {view_name}: subject_filter condition missing metric_key"
            )
        if self.filter_type not in self._VALID_FILTER_TYPES:
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.filter_type must be one of "
                f"{sorted(self._VALID_FILTER_TYPES)}; got {self.filter_type!r}"
            )
        if self.condition not in self._VALID_CONDITIONS:
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.condition must be one of "
                f"{sorted(self._VALID_CONDITIONS)}; got {self.condition!r} "
                "(only these are proven present in the vendor reference "
                "corpus, fail closed rather than guess)"
            )
        if isinstance(self.value, bool):
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.value must not be a bare "
                "boolean, the vendor corpus only shows string \"true\"/"
                "\"false\" literals or numeric thresholds; use a quoted "
                "string if that's the intent"
            )
        if self.value is None:
            # A null value is the 8.18.7 built-in EXISTS shape
            # ({"isStringMetric":true,"value":null}); isStringMetric then
            # cannot be derived, so the author states it.
            if self.condition not in self._VALUELESS_CONDITIONS:
                raise DashboardValidationError(
                    f"view {view_name}: subject_filter.value is required for "
                    f"condition {self.condition!r}; only "
                    f"{sorted(self._VALUELESS_CONDITIONS)} accept value: null"
                )
            if not isinstance(self.string_metric, bool):
                raise DashboardValidationError(
                    f"view {view_name}: subject_filter condition "
                    f"{self.condition} with value: null needs string_metric: "
                    "true|false (the wire isStringMetric flag cannot be derived "
                    "from a null value)"
                )
        elif self.string_metric is not None:
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.string_metric is only valid "
                "with value: null; otherwise isStringMetric is derived from the "
                "value's type"
            )
        if self.value is not None and not isinstance(self.value, (str, int, float)):
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.value must be a string, "
                f"int, or float; got {type(self.value).__name__}"
            )
        if self.transform is not None and self.transform not in self._VALID_TRANSFORMS:
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.transform must be one of "
                f"{sorted(self._VALID_TRANSFORMS)} (or omitted); got {self.transform!r}"
            )
        if self.business_hours is not None and not isinstance(self.business_hours, bool):
            raise DashboardValidationError(
                f"view {view_name}: subject_filter.business_hours must be a bool "
                f"(unquoted true/false in YAML); got {type(self.business_hours).__name__} "
                f"{self.business_hours!r}, a quoted \"true\"/\"false\" string is not "
                "accepted and is not silently coerced"
            )


@dataclass
class ViewSubject:
    """One (adapter_kind, resource_kind) subject of a view (``subjects:``)."""
    adapter_kind: str
    resource_kind: str
    # SubjectType `type=` values for this kind, in emission order (YAML
    # `types:` on a `subjects:` entry). None = the view-level default.
    types: Optional[List[str]] = None

    @property
    def key(self) -> tuple:
        return (self.adapter_kind, self.resource_kind)


@dataclass
class ViewDef:
    name: str
    description: str
    adapter_kind: str
    resource_kind: str
    columns: List[ViewColumn]
    id: str = ""
    source_path: Path | None = None
    # Optional SubjectType metric/property filter, OR of AND-groups.
    # Applied identically to both the "descendant" and "self" SubjectType
    # elements (the vendor corpus always carries the same filter= value on
    # both). See SubjectFilterCondition docstring for the wire format.
    subject_filter: Optional[List[List["SubjectFilterCondition"]]] = None
    # Multi-subject views (YAML `subjects:`): every entry gets its own
    # descendant+self <SubjectType> pair, in authored order. Empty means
    # the single (adapter_kind, resource_kind) subject above; when set,
    # adapter_kind/resource_kind mirror subjects[0] so every other consumer
    # of the scalar pair keeps working unchanged. Columns of a multi-
    # subject view are NOT bound to subjects[0]: they carry no
    # adapterKind/resourceKind unless ViewColumn.subject names one kind
    # (see ViewColumn.subject).
    # The product treats a column's adapterKind/resourceKind as a kind
    # filter; vendor multi-subject views leave shared columns unbound.
    # Wire format: knowledge/context/wire-formats/view_column_wire_format.md.
    subjects: List[ViewSubject] = field(default_factory=list)
    # Summary (totals) rows in render order; empty = none. YAML accepts
    # true, one mapping, or a list of mappings (see SummaryRow).
    summary: List[SummaryRow] = field(default_factory=list)
    # "list" (default), "distribution", or "trend"
    data_type: str = "list"
    # Presentation type; default depends on data_type
    presentation: str = "list"
    # Distribution-view bucketing config (only relevant when data_type="distribution")
    buckets: BucketsConfig | None = None
    # Trend-view forecast horizon in days (0 = no forecast)
    forecast_days: int = 0
    # Metric transformations for trend views. May include "TREND", "FORECAST".
    # "NONE" and "CURRENT" are the list-view defaults.
    transformations: List[str] | None = None
    # View-wide aggregation time window. Applies to all aggregating columns.
    # Rendered as a time-interval-selector Control replacing the default 24h window.
    time_window: Optional[ViewTimeWindow] = None
    # metadata control ``hideObjectNameColumn``. False (the historical
    # hardcoded value) keeps the object-name column; true hides it, which
    # a time_segment list view wants (one row per bucket, not per object).
    # Wire evidence: reference/docs/extracted/view-time-segment/.
    hide_object_name: bool = False
    released: bool = False   # publish gate
    version: str = "1.0.0"  # internal semver
    # Optional list of custom group names this view is scoped to.
    # When set, the dependency walker surfaces these groups as deps.
    # YAML key: `customgroup:` (str or list[str]).
    customgroups: List[str] = field(default_factory=list)
    # Provenance: "factory", a third-party project slug, or "" (unknown).
    # Populated by the loader from source_path; never author-supplied.
    provenance: str = ""
    # --- Fidelity fields (2026-11-12). Every one defaults to the value
    # that reproduces the historical render exactly. Wire format:
    # knowledge/context/wire-formats/view_fidelity_wire_format.md.
    # SubjectType `type=` set for the scalar `subject:` (YAML
    # `subject.types`); None = descendant + self.
    subject_types: Optional[List[str]] = None
    # `<Usage>` values (YAML `usage:`); None = all four.
    usage: Optional[List[str]] = None
    # `<SubjectsGroupBy>` kind (YAML `group_by:`), list views only.
    group_by: Optional[ViewSubject] = None
    # pagination-control `size` (YAML `page_size:`); None = 500.
    page_size: Optional[int] = None
    # metadata `listTopResultSize` (YAML `top_n:`); None = -1 (all rows).
    top_n: Optional[int] = None
    # metadata `maxPointsCount`; None = 5000.
    max_points_count: Optional[int] = None
    # metadata `includeResourceCreationTime`; None = false.
    include_resource_creation_time: Optional[bool] = None
    # metadata `distributionColor` (RRGGBB); None = not emitted.
    distribution_color: Optional[str] = None
    # metadata `distributionAdditionalColumns` (YAML
    # `additional_columns:`), distribution views only.
    additional_columns: List[ViewColumn] = field(default_factory=list)
    # View-level `omit:` names, from _VIEW_OMITTABLE.
    omit: List[str] = field(default_factory=list)

    @property
    def subject_kinds(self) -> List[tuple]:
        """``[(adapter_kind, resource_kind), ...]`` in SubjectType emission
        order: ``subjects`` when declared, else the single scalar pair."""
        if self.subjects:
            return [sub.key for sub in self.subjects]
        return [(self.adapter_kind, self.resource_kind)]

    @property
    def subject_type_entries(self) -> List[tuple]:
        """``[(adapter_kind, resource_kind, [types...]), ...]``: the
        SubjectType elements to emit, in order. Defaults to descendant then
        self for every kind (the historical shape)."""
        default = list(self.subject_types or _DEFAULT_SUBJECT_TYPES)
        if self.subjects:
            return [
                (sub.adapter_kind, sub.resource_kind, list(sub.types or default))
                for sub in self.subjects
            ]
        return [(self.adapter_kind, self.resource_kind, default)]

    def validate(self, enforce_framework_prefix: bool = True, embedded_in_dashboard: bool = False) -> None:
        import warnings
        if not self.name.strip():
            raise DashboardValidationError("view: name is required")
        if enforce_framework_prefix and not has_factory_prefix(self.name):
            src = str(self.source_path) if self.source_path else self.name
            raise DashboardValidationError(framework_prefix_problem(self.name, src))
        if len(self.description) > 1024:
            raise DashboardValidationError(
                f"view {self.name}: description is {len(self.description)} characters, "
                f"exceeding the 1024-character limit. On VCF Operations 9.1, a "
                f"VIEW_DEFINITIONS content-zip import with a description over 1024 "
                f"characters fails SILENTLY server-side (state=FAILED, skipped=1, "
                f"empty errorMessages), see "
                f"knowledge/context/wire-formats/view_column_wire_format.md "
                f'"View-level field limits" and knowledge/context/known_limitations.md '
                f"§14. Shorten the description."
            )
        if not self.adapter_kind or not self.resource_kind:
            raise DashboardValidationError(
                f"view {self.name}: adapter_kind and resource_kind required"
            )
        if self.subjects:
            seen: set = set()
            for sub in self.subjects:
                if not sub.adapter_kind or not sub.resource_kind:
                    raise DashboardValidationError(
                        f"view {self.name}: every subjects entry requires adapter_kind "
                        f"and resource_kind"
                    )
                if sub.key in seen:
                    raise DashboardValidationError(
                        f"view {self.name}: duplicate subject "
                        f"{sub.adapter_kind}:{sub.resource_kind} in subjects"
                    )
                seen.add(sub.key)
            if self.subjects[0].key != (self.adapter_kind, self.resource_kind):
                raise DashboardValidationError(
                    f"view {self.name}: adapter_kind/resource_kind must mirror subjects[0]"
                )
        if not self.columns:
            raise DashboardValidationError(
                f"view {self.name}: at least one column required"
            )
        for c in self.columns:
            if not c.attribute or (not c.display_name and "display_name" not in c.omit):
                raise DashboardValidationError(
                    f"view {self.name}: column requires attribute and display_name"
                )
            if c.subject is not None:
                # Pseudo-columns have no adapterKind/resourceKind slot in
                # their wire shape: _xml_time_segment_item emits exactly the
                # nine vendor Properties and the instanced-group driver Item
                # returns before _xml_kind_binding_props. Accepting `subject:`
                # here would silently drop it at render time, so reject it
                # (Codex P2 on PR #150). Instanced-group MEMBER columns do
                # bind and are accepted. Boundary documented in
                # knowledge/context/api-surface/view_multi_subject_column_binding.md.
                if c.time_segment is not None:
                    raise DashboardValidationError(
                        f"view {self.name}: column {c.display_name!r} is a "
                        f"time_segment column and cannot set subject:; the "
                        f"isTimeSegment wire shape carries no adapterKind/"
                        f"resourceKind, so the binding would be silently "
                        f"dropped. Remove subject: from this column."
                    )
                if c.instanced_group is not None and c.instanced_group.is_driver:
                    raise DashboardValidationError(
                        f"view {self.name}: column {c.display_name!r} is an "
                        f"instanced_group driver column (Instance Name) and "
                        f"cannot set subject:; the driver Item carries no "
                        f"adapterKind/resourceKind, so the binding would be "
                        f"silently dropped. Set subject: on the group's member "
                        f"columns instead."
                    )
                if not self.subjects:
                    raise DashboardValidationError(
                        f"view {self.name}: column {c.display_name!r} sets subject: "
                        f"but the view declares no subjects: list; a per-column "
                        f"subject only means something on a multi-subject view"
                    )
                if c.subject.key not in self.subject_kinds:
                    raise DashboardValidationError(
                        f"view {self.name}: column {c.display_name!r} subject "
                        f"{c.subject.adapter_kind}:{c.subject.resource_kind} is not "
                        f"one of the view's subjects: "
                        + ", ".join(f"{ak}:{rk}" for ak, rk in self.subject_kinds)
                    )
            if c.time_segment is not None:
                self._validate_time_segment_column(c)
                continue
            self._validate_column(c)
            self._validate_column_fidelity(c)
        # Instanced-group cross-check: every member column's group `name`
        # must have a matching driver column somewhere in the same view.
        # Without the driver, VCF Ops has no isInstancedGroup/instanceGroupName
        # signal and the member columns render as ordinary (non-expanding)
        # single-instance columns, the exact bug this capability fixes.
        driver_names = {
            c.instanced_group.name
            for c in self.columns
            if c.instanced_group is not None and c.instanced_group.is_driver
        }
        for c in self.columns:
            ig = c.instanced_group
            if ig is not None and not ig.is_driver and ig.name not in driver_names:
                raise DashboardValidationError(
                    f"view {self.name}: column {c.display_name!r} belongs to "
                    f"instanced_group {ig.name!r} but no driver column "
                    f"(instanced_group with no prefix/suffix, name={ig.name!r}) "
                    "is present in this view. Add the 'Instance Name' driver "
                    "column first."
                )
        self._validate_column_sort()
        self._validate_fidelity()
        # SubjectType metric filter, OR of AND-groups.
        if self.subject_filter is not None:
            if not self.subject_filter:
                raise DashboardValidationError(
                    f"view {self.name}: subject_filter must not be an empty list"
                )
            for group in self.subject_filter:
                if not group:
                    raise DashboardValidationError(
                        f"view {self.name}: subject_filter group must not be empty"
                    )
                for cond in group:
                    cond.validate(self.name)
        if self.data_type not in _VALID_PRESENTATIONS:
            raise DashboardValidationError(
                f"view {self.name}: data_type must be one of "
                f"{sorted(_VALID_PRESENTATIONS.keys())}, got {self.data_type!r}"
            )
        allowed = _VALID_PRESENTATIONS[self.data_type]
        if self.presentation not in allowed:
            raise DashboardValidationError(
                f"view {self.name}: presentation {self.presentation!r} is not "
                f"valid for data_type {self.data_type!r}; allowed: {sorted(allowed)}"
            )
        for i, row in enumerate(self.summary):
            where = f"view {self.name}: summary row {i} ({row.display_name!r})"
            if row.aggregation not in _VALID_SUMMARY_AGGREGATIONS:
                raise DashboardValidationError(
                    f"{where}: aggregation {row.aggregation!r} must be one of "
                    f"{sorted(_VALID_SUMMARY_AGGREGATIONS)}"
                )
            if row.column_indexes is not None:
                idx = row.column_indexes
                if (
                    not isinstance(idx, list)
                    or not idx
                    or not all(
                        isinstance(n, int) and not isinstance(n, bool)
                        and 0 <= n < len(self.columns)
                        for n in idx
                    )
                ):
                    raise DashboardValidationError(
                        f"{where}: columns must be a non-empty list of 0-based "
                        f"column indexes below {len(self.columns)} (or omitted for "
                        f"every column); got {idx!r}"
                    )
        # Distribution-view "no data" footgun (DEF-012): a
        # property-looking attribute rendered with a fixed numeric histogram
        # (buckets not dynamic) instead of a DISCRETE bucket set silently
        # produces "No data to display". WARNING only, existing
        # intentionally-numeric distributions (buckets not set, or set
        # non-dynamic on purpose) must not break. See
        # knowledge/context/api-surface/distribution_view_no_data.md.
        #
        # The fully-fixed shape requires BOTH pieces on the property-hinted
        # column: `is_property: true` AND view-level dynamic DISCRETE
        # buckets (`buckets: {dynamic: true, calc_function: DISCRETE}`).
        # Either piece alone is a *partial* fix that still renders "No data
        # to display" (Codex PR #57 P2 finding, the original guard's
        # outer/column gates each independently suppressed on a partial
        # fix). `is_string_attribute` is deliberately NOT part of the
        # suppression condition: two legitimate vendor views (vSphere
        # Cluster Admission Control Policy, vSphere Cluster DRS Automation
        # Level, in content/sdk-adapters/vcommunity-vsphere/views/) use
        # is_property: true + is_string_attribute: false + dynamic DISCRETE
        # buckets and must not warn.
        if self.data_type == "distribution":
            buckets_dynamic_discrete = (
                self.buckets is not None
                and self.buckets.is_dynamic
                and self.buckets.calc_function == "DISCRETE"
            )
            for c in self.columns:
                attr_lower = c.attribute.lower()
                if attr_lower.startswith("supermetric:"):
                    continue
                if not any(hint in attr_lower for hint in _DISTRIBUTION_PROPERTY_ATTR_HINTS):
                    continue
                if c.is_property and buckets_dynamic_discrete:
                    # Fully-fixed shape, silent.
                    continue
                missing: list[str] = []
                if not c.is_property:
                    missing.append("is_property: true")
                if not buckets_dynamic_discrete:
                    missing.append(
                        "buckets: {dynamic: true, calc_function: DISCRETE}"
                    )
                warnings.warn(
                    f"view {self.name!r} column {c.display_name!r} "
                    f"(attribute {c.attribute!r}): data_type is "
                    "'distribution' and this attribute looks like a "
                    "string/enum resource property, but "
                    + " and ".join(missing)
                    + ", it will render as a fixed numeric histogram "
                    "(min/max/count) instead of a discrete bucket set, "
                    "which silently produces \"No data to display\" "
                    "(DEF-012; see knowledge/context/api-surface/"
                    "distribution_view_no_data.md). If this attribute "
                    "really is a string property, fix with: "
                    "is_property: true and "
                    "buckets: {dynamic: true, calc_function: DISCRETE} "
                    "(is_string_attribute is independent and does not "
                    "affect this warning). If it is genuinely numeric, "
                    "this warning is a false positive and can be ignored.",
                    UserWarning,
                    stacklevel=2,
                )
        # Time window validation
        if self.time_window is not None:
            tw = self.time_window
            if tw.unit not in _VALID_TIME_WINDOW_UNITS:
                raise DashboardValidationError(
                    f"view {self.name}: time_window.unit {tw.unit!r} is not valid; "
                    f"must be one of {sorted(_VALID_TIME_WINDOW_UNITS)}"
                )
            if tw.count <= 0:
                raise DashboardValidationError(
                    f"view {self.name}: time_window.count must be a positive integer, "
                    f"got {tw.count!r}"
                )
        # Warn if aggregating columns present but no time_window set
        _AGGREGATING = {"AVG", "MAX", "PERCENTILE", "TRANSFORM_EXPRESSION"}
        needs_window = any(
            (c.transformation or "CURRENT").upper() in _AGGREGATING
            for c in self.columns
        )
        if needs_window and self.time_window is None and not embedded_in_dashboard:
            warnings.warn(
                f"view {self.name!r}: one or more columns use an aggregating "
                "transformation (AVG/MAX/PERCENTILE/TRANSFORM_EXPRESSION) but "
                "no time_window is set. Columns will aggregate over the view's "
                "default window (typically 24 hours). Set time_window: "
                "{{unit: MONTHS, count: 6}} to make the window explicit.",
                UserWarning,
                stacklevel=2,
            )

    def _validate_time_segment_column(self, c: "ViewColumn") -> None:  # noqa: F821
        """A time_segment column carries nothing but its bucket spec.

        Evidence (reference/docs/extracted/view-time-segment/) exists only
        for list views, so the column is rejected elsewhere rather than
        guessed at. Metric-column fields (unit, transformation, bounds,
        is_property, instanced_group) have no place in the wire shape.
        """
        name_ctx = f"view {self.name!r} column {c.display_name!r}"
        ts = c.time_segment
        assert ts is not None
        if self.data_type != "list":
            raise DashboardValidationError(
                f"{name_ctx}: time_segment columns are only supported on "
                f"data_type: list views (got {self.data_type!r}); the only vendor "
                "evidence is on list views (reference/docs/extracted/view-time-segment/)."
            )
        if ts.breakdown_by not in _VALID_TIME_WINDOW_UNITS:
            raise DashboardValidationError(
                f"{name_ctx}: time_segment.breakdown_by {ts.breakdown_by!r} must be "
                f"one of {sorted(_VALID_TIME_WINDOW_UNITS)}"
            )
        if ts.starting_on_unit not in _VALID_TIME_WINDOW_UNITS:
            raise DashboardValidationError(
                f"{name_ctx}: time_segment.starting_on_unit {ts.starting_on_unit!r} must "
                f"be one of {sorted(_VALID_TIME_WINDOW_UNITS)}"
            )
        if ts.starting_on_count < 1:
            raise DashboardValidationError(
                f"{name_ctx}: time_segment.starting_on_count must be >= 1, "
                f"got {ts.starting_on_count}"
            )
        stray = [
            label for label, val in (
                ("unit", c.unit),
                ("transformation", c.transformation),
                ("percentile", c.percentile),
                ("transform_expression", c.transform_expression),
                ("yellow_bound", c.yellow_bound),
                ("orange_bound", c.orange_bound),
                ("red_bound", c.red_bound),
                ("ascending_range", c.ascending_range),
                ("instanced_group", c.instanced_group),
                ("sort", c.sort),
                ("roll_up_type", c.roll_up_type),
                ("roll_up_count", c.roll_up_count),
                ("roll_up_unit", c.roll_up_unit),
                ("use_symptom_thresholds", c.use_symptom_thresholds),
                ("add_timestamp_as_column", c.add_timestamp_as_column),
                ("show_relative_timestamp", c.show_relative_timestamp),
            ) if val not in (None, "")
        ]
        if c.is_property or c.is_string_attribute:
            stray.append("is_property/is_string_attribute")
        if c.omit:
            stray.append("omit")
        if stray:
            raise DashboardValidationError(
                f"{name_ctx}: time_segment columns carry no metric fields; "
                f"remove {', '.join(stray)}"
            )

    def _validate_column_sort(self) -> None:
        """Column ``sort:`` (issue #175, widened 2026-11-12): value, view
        type and column kind.

        Several sorted columns per view are the vendor shape (built-in
        exports carry up to 17 sortCriteria columns in one list view), as
        is sortCriteria on a distribution view's column and on an
        instanced-group driver or member column; all are accepted. Trend
        views carry no sortCriteria in any surveyed export, so sort stays
        rejected there. Which sorted column takes precedence is the
        product's behaviour and unverified live. Wire format:
        knowledge/context/wire-formats/view_fidelity_wire_format.md §Sort.
        """
        sorted_cols = [c for c in self.columns if c.sort is not None]
        sorted_cols += [c for c in self.additional_columns if c.sort is not None]
        if not sorted_cols:
            return
        for c in sorted_cols:
            name_ctx = f"view {self.name!r} column {c.display_name!r}"
            if c.sort not in _COLUMN_SORT_CRITERIA:
                raise DashboardValidationError(
                    f"{name_ctx}: sort must be 'asc' or 'desc', got {c.sort!r}"
                )
        if self.data_type == "trend":
            raise DashboardValidationError(
                f"view {self.name}: column sort is not supported on data_type: trend "
                f"views; no surveyed vendor export carries sortCriteria on a trend "
                f"view column, so its effect is unknown."
            )
        if any(c.time_segment is not None for c in self.columns):
            raise DashboardValidationError(
                f"view {self.name}: sort cannot be set on column "
                f"{sorted_cols[0].display_name!r}: the view has a time_segment "
                "column, which always carries sortCriteria=false (vendor shape); no "
                "export shows a second sorted column beside a time segment."
            )

    def _validate_column_fidelity(self, c: "ViewColumn") -> None:  # noqa: F821
        """Roll-up, timestamp, useSymptomThresholds and ``omit:`` on one
        attributeInfos column (not time_segment, validated elsewhere)."""
        name_ctx = f"view {self.name!r} column {c.display_name or c.attribute!r}"
        ig = c.instanced_group
        is_driver = ig is not None and ig.is_driver
        is_member = ig is not None and not ig.is_driver
        if is_driver:
            stray = [
                label for label, val in (
                    ("roll_up_type", c.roll_up_type),
                    ("roll_up_count", c.roll_up_count),
                    ("roll_up_unit", c.roll_up_unit),
                    ("use_symptom_thresholds", c.use_symptom_thresholds),
                    ("add_timestamp_as_column", c.add_timestamp_as_column),
                    ("show_relative_timestamp", c.show_relative_timestamp),
                ) if val is not None
            ]
            if stray:
                raise DashboardValidationError(
                    f"{name_ctx}: an instanced_group driver column (Instance Name) "
                    f"has a fixed wire shape and cannot set {', '.join(stray)}"
                )
        self._validate_roll_up(c, name_ctx)
        if c.use_symptom_thresholds is not None and c.use_symptom_thresholds is not False:
            raise DashboardValidationError(
                f"{name_ctx}: use_symptom_thresholds only accepts false; every "
                "vendor export carries useSymptomThresholds=false and none carries "
                "true, so its effect is unverified."
            )
        self._validate_column_omit(c, name_ctx, is_driver=is_driver, is_member=is_member)

    def _validate_roll_up(self, c: "ViewColumn", name_ctx: str) -> None:  # noqa: F821
        if c.roll_up_type is not None and c.roll_up_type not in _VALID_ROLL_UP_TYPES:
            raise DashboardValidationError(
                f"{name_ctx}: roll_up_type must be one of "
                f"{sorted(_VALID_ROLL_UP_TYPES)}, got {c.roll_up_type!r}"
            )
        if c.roll_up_count is not None and c.roll_up_count < 0:
            raise DashboardValidationError(
                f"{name_ctx}: roll_up_count must be >= 0, got {c.roll_up_count}"
            )
        if c.roll_up_unit is not None:
            if c.roll_up_unit not in _VALID_ROLL_UP_UNITS:
                raise DashboardValidationError(
                    f"{name_ctx}: roll_up_unit must be one of "
                    f"{sorted(_VALID_ROLL_UP_UNITS)}, got {c.roll_up_unit!r}"
                )
            if c.roll_up_type != "AVG":
                raise DashboardValidationError(
                    f"{name_ctx}: roll_up_unit needs roll_up_type: AVG; every vendor "
                    "export pairs rollUpUnit with rollUpType=AVG"
                )

    def _validate_column_omit(
        self, c: "ViewColumn", name_ctx: str, *, is_driver: bool, is_member: bool,  # noqa: F821
    ) -> None:
        """``omit:`` names must exist, be unique, name a Property this column
        would otherwise emit, and not contradict a field the author set."""
        if not c.omit:
            return
        seen: set = set()
        for name in c.omit:
            if name not in _COLUMN_OMITTABLE:
                raise DashboardValidationError(
                    f"{name_ctx}: omit entry {name!r} is not omittable; allowed: "
                    f"{sorted(_COLUMN_OMITTABLE)}"
                )
            if name in seen:
                raise DashboardValidationError(f"{name_ctx}: omit lists {name!r} twice")
            seen.add(name)
        if is_driver:
            bad = sorted(set(c.omit) - {"display_name"})
            if bad:
                raise DashboardValidationError(
                    f"{name_ctx}: an instanced_group driver column emits none of "
                    f"{bad}; only display_name can be omitted there"
                )

        def _numeric(v) -> bool:
            return numeric_bound(c, v)

        conflicts = {
            "roll_up_type": c.roll_up_type is not None or c.roll_up_unit is not None,
            "transformation": any(v is not None for v in (
                c.transformation, c.percentile, c.transform_expression,
                c.metric_to_relate_with, c.localized_metric_to_relate_with,
                c.operator_to_relate_with,
            )),
            "add_timestamp_as_column": c.add_timestamp_as_column is not None,
            "show_relative_timestamp": c.show_relative_timestamp is not None,
            "ascending_range": c.ascending_range is not None,
            "display_name": bool(c.display_name),
            "is_property": bool(c.is_property),
            "subject": c.subject is not None,
        }
        for name in c.omit:
            if conflicts[name]:
                raise DashboardValidationError(
                    f"{name_ctx}: omit: [{name}] contradicts the column's own "
                    f"{name} setting; drop one of them"
                )
        if "transformation" in c.omit and self.data_type == "trend":
            # A trend column's transformations Property is the view-level
            # stack (NONE/TREND/FORECAST); none of the 586 trend columns in
            # the 9.1.1, 8.18.7 and vCommunity 0.8.1 corpora lacks it.
            raise DashboardValidationError(
                f"{name_ctx}: omit: [transformation] on a trend view column; trend "
                "columns take the view-level transformations list, and no export "
                "has a trend column without one"
            )
        nothing = []
        if "roll_up_type" in c.omit and is_member and c.is_property:
            nothing.append("roll_up_type (a property member column emits no rollUpType)")
        if "ascending_range" in c.omit and not (
            _numeric(c.yellow_bound) or _numeric(c.orange_bound) or _numeric(c.red_bound)
        ):
            nothing.append("ascending_range (no numeric color bound is set)")
        if "subject" in c.omit and len(self.subject_kinds) > 1:
            nothing.append("subject (columns of a multi-subject view are unbound by default)")
        if nothing:
            raise DashboardValidationError(
                f"{name_ctx}: omit names a Property this column does not emit: "
                + "; ".join(nothing)
            )

    def _validate_additional_column(self, c: "ViewColumn") -> None:  # noqa: F821
        """One distribution ``additional_columns:`` entry: the metadata
        ``distributionAdditionalColumns`` Item shape, which carries no color
        bounds, time-point siblings, timestamps or group config."""
        name_ctx = f"view {self.name!r} additional column {c.display_name or c.attribute!r}"
        if not c.attribute or (not c.display_name and "display_name" not in c.omit):
            raise DashboardValidationError(
                f"{name_ctx}: additional column requires attribute and display_name"
            )
        if _SM_LITERAL_RE.search(c.attribute) or c.attribute.strip().lower().startswith("sm_"):
            # The vendor wire key is "Super Metric|sm_<uuid>" (vCommunity
            # 0.8.1 "vSphere Switch Version"); the YAML names the super
            # metric instead, like a `columns:` entry, and the renderer
            # resolves it. Every dependency walker and audit reads
            # additional_columns alongside columns, so the name form is
            # bundled and checked; a raw key would also be, but puts a UUID
            # in content YAML (cross-reference convention: by name).
            raise DashboardValidationError(
                f"{name_ctx}: attribute {c.attribute!r} is a raw super metric key; "
                f"additional_columns name a super metric as supermetric:\"<name>\" "
                f"(the super metric's display name), never 'Super Metric|sm_<uuid>' "
                f"or sm_<uuid>"
            )
        if not c.localized_attribute_name:
            raise DashboardValidationError(
                f"{name_ctx}: localized_name is required; every vendor "
                "distributionAdditionalColumns Item carries localizedAttributeName "
                "(the metric's own label, e.g. 'CPU|Usage')"
            )
        stray = [
            label for label, val in (
                ("yellow_bound", c.yellow_bound), ("orange_bound", c.orange_bound),
                ("red_bound", c.red_bound), ("ascending_range", c.ascending_range),
                ("transform_expression", c.transform_expression),
                ("metric_to_relate_with", c.metric_to_relate_with),
                # No distributionAdditionalColumns Item in the 9.1.1, 8.18.7
                # or vCommunity 0.8.1 corpora carries a time-point sibling.
                ("localized_metric_to_relate_with", c.localized_metric_to_relate_with),
                ("operator_to_relate_with", c.operator_to_relate_with),
                ("instanced_group", c.instanced_group), ("time_segment", c.time_segment),
                ("subject", c.subject), ("roll_up_unit", c.roll_up_unit),
                ("use_symptom_thresholds", c.use_symptom_thresholds),
                ("add_timestamp_as_column", c.add_timestamp_as_column),
            ) if val is not None
        ]
        if stray:
            raise DashboardValidationError(
                f"{name_ctx}: additional_columns entries do not carry "
                f"{', '.join(stray)} (not in the vendor distributionAdditionalColumns shape)"
            )
        if set(c.omit) - {"display_name"}:
            raise DashboardValidationError(
                f"{name_ctx}: additional_columns entries can only omit display_name"
            )
        transform = (c.transformation or "CURRENT").upper()
        if transform not in _VALID_TRANSFORMATIONS or transform in (
            "TIME_POINT", "TRANSFORM_EXPRESSION", "TREND", "FORECAST",
        ):
            raise DashboardValidationError(
                f"{name_ctx}: transformation {c.transformation!r} is not supported "
                "on an additional column"
            )
        if transform == "PERCENTILE":
            if c.percentile is None or not (1 <= c.percentile <= 99):
                raise DashboardValidationError(
                    f"{name_ctx}: transformation PERCENTILE requires percentile 1..99"
                )
        elif c.percentile is not None:
            raise DashboardValidationError(
                f"{name_ctx}: percentile is only valid with transformation: PERCENTILE"
            )
        self._validate_roll_up(c, name_ctx)

    def _validate_fidelity(self) -> None:
        """View-level fidelity fields (2026-11-12): SubjectType sets, Usage,
        group-by, pagination/metadata values, distribution additions,
        bucket extensions and ``omit:``. Each one a field the renderer
        honours for this view type, or a load error."""
        where = f"view {self.name}"

        def _types(types, ctx):
            if types is None:
                return
            if not types or any(t not in _VALID_SUBJECT_TYPES for t in types) \
                    or len(set(types)) != len(types):
                raise DashboardValidationError(
                    f"{where}: {ctx} must be a non-empty list of distinct values from "
                    f"{sorted(_VALID_SUBJECT_TYPES)}; got {types!r}"
                )

        _types(self.subject_types, "subject.types")
        for sub in self.subjects:
            _types(sub.types, f"subjects entry {sub.adapter_kind}:{sub.resource_kind} types")
        if self.usage is not None:
            if not self.usage or any(u not in _USAGE_ORDER for u in self.usage) \
                    or len(set(self.usage)) != len(self.usage):
                raise DashboardValidationError(
                    f"{where}: usage must be a non-empty list of distinct values from "
                    f"{list(_USAGE_ORDER)}; got {self.usage!r}"
                )
            if frozenset(self.usage) not in _USAGE_SETS:
                raise DashboardValidationError(
                    f"{where}: usage {self.usage!r} is not a set any vendor export "
                    "carries; use one of " + ", ".join(
                        str([u for u in _USAGE_ORDER if u in s]) for s in _USAGE_SETS
                    ) + " (or leave usage out for all four)"
                )
        if self.group_by is not None:
            if self.data_type != "list":
                raise DashboardValidationError(
                    f"{where}: group_by is only supported on data_type: list views; "
                    "every vendor SubjectsGroupBy sits on a list view"
                )
            if not self.group_by.adapter_kind or not self.group_by.resource_kind:
                raise DashboardValidationError(
                    f"{where}: group_by requires adapter_kind and resource_kind"
                )
        seen: set = set()
        for name in self.omit:
            if name not in _VIEW_OMITTABLE:
                raise DashboardValidationError(
                    f"{where}: omit entry {name!r} is not omittable at view level; "
                    f"allowed: {sorted(_VIEW_OMITTABLE)}"
                )
            if name in seen:
                raise DashboardValidationError(f"{where}: omit lists {name!r} twice")
            seen.add(name)
        if "pagination" in self.omit and self.data_type == "distribution":
            raise DashboardValidationError(
                f"{where}: omit: [pagination] on a distribution view, which renders "
                "no pagination control"
            )
        if "metadata" in self.omit and "include_resource_creation_time" in self.omit:
            raise DashboardValidationError(
                f"{where}: omit: [metadata] already drops include_resource_creation_time"
            )
        for label, val in (("page_size", self.page_size), ("top_n", self.top_n),
                           ("max_points_count", self.max_points_count)):
            if val is not None and val <= 0:
                raise DashboardValidationError(
                    f"{where}: {label} must be a positive integer, got {val}"
                )
        if self.page_size is not None:
            # Distribution views render no pagination control by default;
            # page_size adds one (20 built-in 9.1.1 distribution views and 11
            # in the vCommunity 0.8.1 pak carry it, sizes 25 and 50).
            if "pagination" in self.omit:
                raise DashboardValidationError(
                    f"{where}: page_size and omit: [pagination] contradict each other"
                )
        if self.top_n is not None and self.data_type != "list":
            raise DashboardValidationError(
                f"{where}: top_n is only supported on data_type: list views; every "
                "vendor listTopResultSize other than -1 sits on a list view"
            )
        if self.distribution_color is not None and not _HEX_COLOR_RE.match(self.distribution_color):
            raise DashboardValidationError(
                f"{where}: distribution_color must be six hex digits (RRGGBB, no '#'), "
                f"got {self.distribution_color!r}"
            )
        if self.additional_columns and self.data_type != "distribution":
            raise DashboardValidationError(
                f"{where}: additional_columns is only supported on data_type: "
                "distribution views (metadata distributionAdditionalColumns)"
            )
        if "metadata" in self.omit:
            set_fields = [
                label for label, val in (
                    ("top_n", self.top_n), ("max_points_count", self.max_points_count),
                    ("include_resource_creation_time", self.include_resource_creation_time),
                    ("distribution_color", self.distribution_color),
                    ("additional_columns", self.additional_columns or None),
                    ("hide_object_name", self.hide_object_name or None),
                ) if val is not None
            ]
            if set_fields:
                raise DashboardValidationError(
                    f"{where}: omit: [metadata] drops the metadata control, so "
                    f"{', '.join(set_fields)} would be silently lost; drop one"
                )
        if "include_resource_creation_time" in self.omit and \
                self.include_resource_creation_time is not None:
            raise DashboardValidationError(
                f"{where}: include_resource_creation_time and omit: "
                "[include_resource_creation_time] contradict each other"
            )
        for c in self.additional_columns:
            self._validate_additional_column(c)
        b = self.buckets
        if b is not None and (b.ranges or b.is_sum is not None
                              or (b.is_dynamic and b.count_set)
                              or (not b.is_dynamic and b.calc_function_set)):
            if self.data_type != "distribution":
                raise DashboardValidationError(
                    f"{where}: buckets ranges / is_sum / explicit count or calc_function "
                    "only render on data_type: distribution views"
                )
        if b is not None and not b.is_dynamic and b.calc_function_set \
                and b.calc_function != "SIMPLEMAXMIN":
            # Every fixed (isDynamic=false) buckets-control in the 9.1.1,
            # 8.18.7 and vCommunity 0.8.1 corpora (73 / 72 / 33) carries
            # dynamicCalcFunction=SIMPLEMAXMIN and nothing else.
            raise DashboardValidationError(
                f"{where}: buckets.calc_function {b.calc_function!r} with dynamic: "
                "false; a fixed buckets control takes only SIMPLEMAXMIN (the only "
                "value any vendor export pairs with isDynamic=false)"
            )
        if b is not None and b.count_set and b.count <= 0:
            raise DashboardValidationError(
                f"{where}: buckets.count must be a positive integer, got {b.count}"
            )
        if b is not None and b.ranges:
            if b.is_dynamic:
                raise DashboardValidationError(
                    f"{where}: buckets.ranges needs dynamic: false; every vendor "
                    "bucketInfos sits on a fixed (isDynamic=false) buckets control"
                )
            for i, r in enumerate(b.ranges):
                if not r.start < r.end:
                    raise DashboardValidationError(
                        f"{where}: buckets.ranges[{i}] start {r.start} must be below "
                        f"end {r.end}"
                    )
                if r.color is not None and not _HEX_COLOR_RE.match(r.color):
                    raise DashboardValidationError(
                        f"{where}: buckets.ranges[{i}].color must be six hex digits "
                        f"(RRGGBB, no '#'), got {r.color!r}"
                    )
                # Every bucketInfos list in the three corpora (68 / 67 / 29)
                # is ascending and non-overlapping; some leave gaps between
                # ranges, none overlaps.
                if i and r.start < b.ranges[i - 1].end:
                    raise DashboardValidationError(
                        f"{where}: buckets.ranges[{i}] start {r.start} is below the "
                        f"previous range's end {b.ranges[i - 1].end}; ranges must be "
                        "ascending and must not overlap"
                    )

    def _validate_column(self, c: "ViewColumn") -> None:  # noqa: F821
        """Per-column validation for transformation and threshold fields."""
        import warnings
        name_ctx = f"view {self.name!r} column {c.display_name!r}"

        # Transformation whitelist
        transform = (c.transformation or "CURRENT").upper()
        if transform not in _VALID_TRANSFORMATIONS:
            raise DashboardValidationError(
                f"{name_ctx}: transformation {c.transformation!r} is not valid. "
                f"Must be one of {sorted(_VALID_TRANSFORMATIONS)}. "
                "See knowledge/context/wire-formats/view_column_wire_format.md."
            )

        # Instanced-group member column transformation whitelist.
        # A survey of every isInstancedGroup Item across all reference/references/
        # vmbro_* content/reports/*.xml files (2026-07-10, tooling) found vendor
        # evidence for CURRENT, MAX, TRANSFORM_EXPRESSION, and TIMESTAMP on
        # instanced-group member columns (e.g. "View - Set 4.xml": "Windows CPU
        # Usage" MAX, "Linux Disk Performance" TRANSFORM_EXPRESSION, "VM
        # Snapshots List" TIMESTAMP), _xml_instanced_group_item() mirrors their
        # companion-property shape exactly (see that function's docstring).
        # PERCENTILE and TIME_POINT have NO vendor example on an instanced-group
        # member column anywhere in the surveyed corpus, despite both appearing
        # on plenty of *non*-instanced columns in the same files. Per the
        # framework's no-silent-downgrade posture, an unproven combination is
        # rejected here rather than guessed at render time, the importer's
        # actual behavior for e.g. a per-instance percentile is unknown.
        if (
            c.instanced_group is not None
            and not c.instanced_group.is_driver
            and transform in ("PERCENTILE", "TIME_POINT")
        ):
            raise DashboardValidationError(
                f"{name_ctx}: transformation {transform!r} is not supported on "
                "instanced_group member columns, no vendor XML example of this "
                "combination exists in the surveyed reference corpus (RULE-016), "
                "so the wire shape is unproven and the factory will not guess it. "
                "See knowledge/context/wire-formats/view_column_wire_format.md "
                "§ Instanced-group columns."
            )

        # PERCENTILE cross-validation
        if transform == "PERCENTILE":
            if c.percentile is None:
                raise DashboardValidationError(
                    f"{name_ctx}: transformation PERCENTILE requires percentile "
                    "field (integer 1..99)."
                )
            if not (1 <= c.percentile <= 99):
                raise DashboardValidationError(
                    f"{name_ctx}: percentile {c.percentile!r} out of range; "
                    "must be 1..99."
                )
        elif c.percentile is not None:
            raise DashboardValidationError(
                f"{name_ctx}: percentile field is only valid when "
                f"transformation == 'PERCENTILE', got {c.transformation!r}."
            )

        # TRANSFORM_EXPRESSION cross-validation
        if transform == "TRANSFORM_EXPRESSION":
            if not c.transform_expression:
                raise DashboardValidationError(
                    f"{name_ctx}: transformation TRANSFORM_EXPRESSION requires "
                    "transform_expression field (formula string using 'avg' symbol)."
                )
        elif c.transform_expression is not None:
            raise DashboardValidationError(
                f"{name_ctx}: transform_expression field is only valid when "
                f"transformation == 'TRANSFORM_EXPRESSION', got {c.transformation!r}."
            )

        # TIME_POINT cross-validation
        _time_point_fields = (
            c.metric_to_relate_with,
            c.localized_metric_to_relate_with,
            c.operator_to_relate_with,
        )
        if transform == "TIME_POINT":
            if not all(_time_point_fields):
                raise DashboardValidationError(
                    f"{name_ctx}: transformation TIME_POINT requires all three "
                    "fields: metric_to_relate_with, localized_metric_to_relate_with, "
                    "and operator_to_relate_with."
                )
            op = (c.operator_to_relate_with or "").upper()
            if op not in ("MAX", "MIN"):
                raise DashboardValidationError(
                    f"{name_ctx}: operator_to_relate_with must be 'MAX' or 'MIN', "
                    f"got {c.operator_to_relate_with!r}."
                )
        elif any(_time_point_fields):
            raise DashboardValidationError(
                f"{name_ctx}: metric_to_relate_with / localized_metric_to_relate_with "
                f"/ operator_to_relate_with are only valid when "
                f"transformation == 'TIME_POINT', got {c.transformation!r}."
            )

        # Color threshold validation
        # Determine which bounds are numeric vs string (every bound on a
        # string attribute column is a string: numeric_bound).
        def _is_numeric(v) -> bool:
            return numeric_bound(c, v)

        has_yellow = c.yellow_bound is not None
        has_orange = c.orange_bound is not None
        has_red = c.red_bound is not None
        red_is_string = has_red and not _is_numeric(c.red_bound)

        # String-only red_bound case (property-match coloring). Vendor
        # exports carry it both without ascendingRange and, more often, with
        # ascendingRange=true (22 columns in the vCommunity 0.8.1 pak, 59 in
        # the 9.1.1 built-ins, 2026-11-12 survey); no export carries false.
        # So ascending_range is optional here and only true is accepted.
        if red_is_string and not has_yellow and not has_orange:
            if c.ascending_range is not None and c.ascending_range is not True:
                raise DashboardValidationError(
                    f"{name_ctx}: with only a string red_bound (property-match "
                    "coloring) ascending_range may be omitted or true; no vendor "
                    "export carries ascendingRange=false on such a column."
                )
        elif has_yellow or has_orange or (has_red and not red_is_string):
            # Numeric bound case: require ascending_range when all three are set
            all_numeric_set = has_yellow and has_orange and has_red and not red_is_string
            if all_numeric_set and c.ascending_range is None and "ascending_range" not in c.omit:
                raise DashboardValidationError(
                    f"{name_ctx}: ascending_range is required when all three "
                    "numeric color bounds (yellow_bound, orange_bound, red_bound) "
                    "are set. Use False for higher-is-worse (CPU %, latency), "
                    "True for lower-is-worse (free capacity %, headroom)."
                )
            # Warn on inverted band ordering
            if (all_numeric_set and c.ascending_range is not None
                    and _is_numeric(c.yellow_bound) and _is_numeric(c.orange_bound)
                    and _is_numeric(c.red_bound)):
                y = float(str(c.yellow_bound))
                o = float(str(c.orange_bound))
                r = float(str(c.red_bound))
                if not c.ascending_range:
                    # Higher-is-worse: yellow < orange < red
                    if y >= o or o >= r:
                        warnings.warn(
                            f"{name_ctx}: ascending_range=False (higher-is-worse) "
                            f"expects yellow < orange < red, got "
                            f"yellow={y}, orange={o}, red={r}.",
                            UserWarning,
                            stacklevel=3,
                        )
                else:
                    # Lower-is-worse: yellow > orange > red
                    if y <= o or o <= r:
                        warnings.warn(
                            f"{name_ctx}: ascending_range=True (lower-is-worse) "
                            f"expects yellow > orange > red, got "
                            f"yellow={y}, orange={o}, red={r}.",
                            UserWarning,
                            stacklevel=3,
                        )


@dataclass
class WidgetResourceKindRef:
    adapter_kind: str
    resource_kind: str
    # pin: only. Display name of the container resource the importer must
    # resolve (``entries.resource[].name``). Empty (default) lets the
    # renderer pick it: the leaf-kind redirect table, then the world
    # display-name table, then the kind key. Set it when the world
    # singleton's display name differs from its kind key and the renderer
    # does not know the pair yet. Live-verified 2026-08-26 on devel 9.1.1
    # (knowledge/context/wire-formats/dashboard_view_pin_resolution.md): a
    # pin whose name is not a resource display name never binds and leaves
    # the dashboard stuck deferred (isLoading: true). Only world-singleton
    # pins are verified; the loader rejects a name on any leaf kind listed
    # in render._VIEW_PIN_CONTAINER (e.g. VMWARE/HostSystem) until a live
    # probe proves a leaf resource can be pinned by name.
    name: str = ""


@dataclass
class WidgetResourceRef:
    """A single named resource a widget binds to (``entries.resource[]``).

    ``name`` is the resource's display name on the target instance (for
    example ``License Usage`` for VMWARE_INFRA_HEALTH/LICENSE_USAGE_WORLD),
    which the importer resolves at install time. Used by resource-mode
    Scoreboards (``metric_mode: resource``).
    """
    adapter_kind: str
    resource_kind: str
    name: str


@dataclass
class MetricSpec:
    """One metric entry within a Scoreboard, MetricChart, or PropertyList widget.

    Maps to a single entry in ``metric.resourceKindMetrics[]``, or to one
    entry per listed kind on a dashboard whose ``summary_for`` names more
    than one kind (see ``Dashboard.summary_for``).

    Fields:
        adapter_kind:     VMWARE, NSXTAdapter, etc.
        resource_kind:    VirtualMachine, ClusterComputeResource, etc.
        metric_key:       Ops stat key, e.g. ``cpu|usage_average`` or
                          ``Super Metric|sm_<uuid>``.
        metric_name:      Display name for the metric (shown in legend/tile).
        unit_id:          Optional Ops unit ID string (e.g. ``"percent"``).
        unit:             Optional display unit string (e.g. ``"%"``).
        color_method:     0=custom thresholds, 1=no color, 2=dynamic,
                          3=custom thresholds as a percent of ``max_value``
                          (read-only; see below). Default 2.
        yellow_bound:     Threshold value when color_method=0.
        orange_bound:     Threshold value when color_method=0.
        red_bound:        Threshold value when color_method=0.

    Bound semantics (replayed against the product's own Scoreboard
    ``.action`` calls on a lab instance, 2026-08-25, not yet re-verified on
    a released version; lesson ``scoreboard-partial-bounds-render-unknown``):

    - With ``color_method: 0`` the three bounds are all-or-nothing. The
      server answers ``value: "?"`` / ``state: Unknown`` for a metric
      entry that carries only some of ``yellowBound`` / ``orangeBound`` /
      ``redBound``, even though the value exists. The loader therefore
      rejects a partial set; none at all is accepted and renders an
      uncolored tile.
    - Direction comes from bound order alone; there is no invert flag on
      the wire (issue #176). Ascending bounds (``yellow <= orange <=
      red``) mean higher is worse and are inclusive: ``>= yellow``
      Warning, ``>= orange`` Immediate, ``>= red`` Critical. "Red at
      >= 1" is ``(1, 1, 1)``. Descending bounds (``yellow >= orange >=
      red``) mean lower is worse: at or below ``yellow`` Warning, at or
      below ``orange`` Immediate, at or below ``red`` Critical (replayed
      on Scoreboard, 9.0.2, 2026-10-23; MetricChart is inferred from the
      same per-entry keys; exact-boundary inclusivity in this direction
      is untested). A lower-is-worse score tile::

          color_method: 0
          yellow_bound: 90     # below 90 Warning
          orange_bound: 80     # below 80 Immediate
          red_bound: 70        # below 70 Critical

      A mixed-order triple (for example ``70 / 50 / 90``) has no defined
      meaning, so the loader rejects it. Equal neighbours are allowed
      (``(1, 1, 1)`` is the vendor flag pattern). Wire format:
      knowledge/context/wire-formats/
      dashboard_sort_color_default_summary_rows.md §#176.
    - ``color_method: 3`` is how vendor exports express the same three
      bounds as a percent of ``max_value``. It is documented here for
      reading those exports only: the factory emits bounds solely for
      ``color_method: 0`` and nulls them for every other method, and the
      partial-set behaviour on 3 is unverified server-side. The loader
      rejects any bound supplied with ``color_method: 3`` so the author
      gets an error instead of an uncolored tile.
        label:            Short tile label override (Scoreboard). Optional.
        is_string_metric: True when the metric key returns a string property
                          (e.g. ``summary|parentVcenter``). Default False.
                          PropertyList commonly uses True; Scoreboard/MetricChart
                          default to False (backwards compatible).
        max_value:        Optional numeric ceiling for the tile, emitted as
                          the per-metric ``maxValue`` (stringified, e.g.
                          ``"100"``). Required for a readable gauge
                          (Scoreboard ``visual_theme: 9``), where it sets
                          the dial's full-scale value. ``None`` emits the
                          historical ``""``.
    """
    adapter_kind: str
    resource_kind: str
    metric_key: str
    metric_name: str
    unit_id: str = ""
    unit: str = ""
    color_method: int = 2  # dynamic by default
    yellow_bound: float | None = None
    orange_bound: float | None = None
    red_bound: float | None = None
    label: str = ""
    is_string_metric: bool = False
    max_value: float | None = None
    # Fidelity (dashboard_fidelity_wire_format.md): emitted only when set.
    link: Optional[str] = None             # entry link (default "")
    label_localized: Optional[str] = None  # labelLocalized
    label_orig: Optional[str] = None       # labelOrig
    metric_unit: Optional[str] = None      # metricUnit (older editor's unit key)
    def_unit: Optional[str] = None         # defUnit
    omit: List[str] = field(default_factory=list)  # METRIC_OMIT_KEYS
    # resourceKindName override: exports carry the kind's display name
    # ("Cluster Compute Resource"); the renderer otherwise writes the kind
    # key, or the world display name. Cosmetic, not a binding field.
    resource_kind_name: Optional[str] = None
    # `unit: ""` written explicitly renders unit "" (exports carry it) where
    # an absent unit renders null.
    unit_explicit_empty: bool = False


@dataclass
class ScoreboardConfig:
    """Type-specific config for a Scoreboard widget.

    ``visual_theme`` is 1..9: 1 Original, 2 Solid, 3 Default, 4 Simple,
    5 Pastel, 6 Shadow, 7 Outline, 8 Gradient (factory default), 9 Gauge.
    The widget resets anything outside 1..9 to 3, so the loader rejects
    it instead (source: the appliance's ``editors/Scoreboard.js`` and
    ``widgets/Scoreboard.js``, see knowledge/context/api-surface/
    dashboard_widgets_alertvolume_section_viewdetails.md §4).

    Gauge recipe (``visual_theme: 9``)
    ----------------------------------
    A gauge is a Scoreboard whose tiles render as dials; the editor's
    Score/Gauge toggle is literally ``visualTheme == 9``. Surveyed on 9.1.1
    (``getWidgetConfigs`` captures, 2026-08-25; see
    knowledge/context/wire-formats/dashboard_section_gauge_viewdetails.md):
    ``mode.layoutMode`` is ``"fixedView"`` and ``showMetricName`` is true
    on every one, both of which this renderer already emits. What makes a
    dial readable is per-metric:

    - ``max_value``: the dial's full-scale value (``maxValue`` on the
      wire, a string such as ``"100"``). When left unset the component
      falls back to 100 for a ``%`` unit and to **1** for anything else,
      so set it for every non-percentage metric or the dial is drawn
      against 1.
    - ``color_method: 0`` plus ``yellow_bound`` / ``orange_bound`` /
      ``red_bound``: the colored arcs (``colorMethod: 0`` with the three
      ``*Bound`` fields).
    - Optional gauge switches ``show_remaining``, ``show_percent_text``,
      ``focus_on_percent`` (all default false; emitted only on a gauge).
    - ``layout_mode``: ``fixedView`` (default) or ``floatingView``; not a
      gauge switch, it only controls row stretching vs scrolling.

    Minimal YAML::

        - id: cpu_gauge
          type: Scoreboard
          title: CPU Usage
          coords: {x: 1, y: 1, w: 3, h: 4}
          visual_theme: 9
          box_columns: 1
          metrics:
            - adapter_kind: VMWARE
              resource_kind: VirtualMachine
              metric_key: cpu|usage_average
              metric_name: CPU Usage
              unit: "%"
              max_value: 100
              color_method: 0
              yellow_bound: 70
              orange_bound: 85
              red_bound: 95

    Left at the historical defaults so existing output is byte-identical:
    the captures show ``oldMetricValues: false`` and ``roundDecimals:
    null`` on gauges. The all-three-or-none bound contract, and why
    ``colorMethod: 3`` (bounds as percent of ``maxValue``) is read-only
    for the factory, are documented on ``MetricSpec``.
    """
    metrics: List[MetricSpec] = field(default_factory=list)
    visual_theme: int = 8
    show_sparkline: bool = False
    period_length: str | None = None  # None, "dashboardTime", "last24Hour", etc.
    show_resource_name: bool = False
    show_metric_name: bool = True
    show_metric_unit: bool = True
    box_columns: int = 4
    box_height: float | None = None
    value_size: int = 24
    label_size: int = 12
    round_decimals: float | None = 1
    max_cell_count: int = 100
    # "fixedView" (default; rows stretch to fill the widget height) or
    # "floatingView" (boards keep box_height, body scrolls). Independent
    # of gauge vs score.
    layout_mode: str = "fixedView"
    # Gauge-only booleans (visual_theme 9). Emitted only for a gauge so
    # non-gauge output stays byte-identical; the component ignores them
    # on other themes anyway.
    show_remaining: bool = False
    show_percent_text: bool = False
    focus_on_percent: bool = False
    # ``resourceKind`` (default): metrics are resolved against the page
    # object / self-provider subject kind via ``resourceKindMetrics[]``.
    # ``resource``: every metric is pinned to ONE named resource via
    # ``resourceMetrics[]`` and ``entries.resource[]``; ``resource`` below
    # names it. Wire evidence: the ``License Overview`` widget of Scott's
    # public VCF License Consumption Overview export (six SMs pinned to the
    # single ``License Usage`` resource); see
    # knowledge/context/wire-formats/wire_formats.md §Scoreboard resource mode.
    metric_mode: str = "resourceKind"
    resource: "WidgetResourceRef | None" = None
    # ``showDT`` (dynamic-threshold colouring) and ``refreshContent``.
    # Defaults are the historical hardcoded values (false / true) so
    # existing output is byte-identical.
    show_dt: bool = False
    refresh_content: bool = True
    # oldMetricValues: historically always true; the product's own exports
    # carry false (every Scoreboard in the third-party corpus).
    old_metric_values: bool = True
    # ui.gauge_switches: true emits showRemaining / showPercentText /
    # focusOnPercent on a non-gauge too (exports carry them on themes 4 and
    # 8, where the component ignores them).
    gauge_switches_explicit: bool = False
    # pin_resource: render the widget pin as config.resource[] {name, id}
    # (a third-party self-provider Scoreboard pinned to vSphere World). Off
    # by default: resourceKind-mode Scoreboards in the repo carry a pin the
    # renderer has never emitted, and their output must not move.
    pin_resource: bool = False


# fixedSize: six third-party Scoreboards (themes 4 and 8).
_VALID_SCOREBOARD_LAYOUT_MODES = frozenset({"fixedView", "floatingView", "fixedSize"})
_VALID_SCOREBOARD_METRIC_MODES = frozenset({"resourceKind", "resource"})


@dataclass
class MetricChartConfig:
    """Type-specific config for a MetricChart widget."""
    metrics: List[MetricSpec] = field(default_factory=list)
    refresh_content: bool = True


@dataclass
class TextDisplayConfig:
    """Type-specific config for a TextDisplay widget."""
    html: str = "<br>"


@dataclass
class HealthChartConfig:
    """Type-specific config for a HealthChart widget.

    Uses a FLAT metric spec, a single metric key and resourceKindId
    referenced directly in config, not in a resourceKindMetrics[] array.
    This is different from Scoreboard/MetricChart which use the array pattern.

    Fields:
        adapter_kind:    Adapter kind key (e.g. VMWARE).
        resource_kind:   Resource kind key (e.g. VirtualMachine).
        metric_key:      Ops stat key (e.g. ``cpu|usage_average``).
        metric_name:     Short display name for the metric.
        metric_full_name: Full display name with unit suffix. Defaults to metric_name.
        mode:            ``all`` (interaction-driven), ``resource`` (pinned).
        depth:           Resource traversal depth. Default 1.
        chart_height:    Sparkline bar height in px. 135 or 190. Default 135.
        pagination_number: Page size. Default 15.
        sort_by_dir:     ``asc`` or ``desc``. Default ``asc``.
        yellow_bound:    Yellow threshold value. -2 for DT. Default -2.
        orange_bound:    Orange threshold value. Default -2.
        red_bound:       Red threshold value. Default -2.
        show_resource_name: Show resource name on bars. Default True.
    """
    adapter_kind: str = "VMWARE"
    resource_kind: str = ""
    metric_key: str = ""
    metric_name: str = ""
    metric_full_name: str = ""
    mode: str = "all"
    depth: int = 1
    chart_height: int = 135
    pagination_number: int = 15
    sort_by_dir: str = "asc"
    yellow_bound: float = -2
    orange_bound: float = -2
    red_bound: float = -2
    show_resource_name: bool = True


@dataclass
class ParetoAnalysisConfig:
    """Type-specific config for a ParetoAnalysis (Top-N) widget.

    Only Shape 1 (mode=all/resource) is supported for authoring. Shape 2
    (mode=metric with metricOption/tagOption) requires live-instance metric
    picker interaction and cannot be statically authored.

    Fields:
        adapter_kind:  Adapter kind key (e.g. VMWARE).
        resource_kind: Resource kind key (e.g. VirtualMachine).
        metric_key:    Ops stat key.
        metric_name:   Display name for the metric (shown as axis label).
        mode:          ``all`` (all resources of kind) or ``resource`` (pinned).
        top_n:         Number of top-ranked bars to show. Default 10.
        bottom_n:      If > 0, show bottom-N (lowest) instead of top-N.
        top_option:    ``metricsHighestUtilization`` (default) or
                       ``metricsLowestUtilization``.
        depth:         Resource traversal depth. Default 10.
        regeneration_time: Refresh cycle in minutes. Default 15.
        round_decimals: Decimal places. Default 1.
    """
    adapter_kind: str = "VMWARE"
    resource_kind: str = ""
    metric_key: str = ""
    metric_name: str = ""
    mode: str = "all"
    top_n: int = 10
    bottom_n: int = 0
    top_option: str = "metricsHighestUtilization"
    depth: int = 10
    regeneration_time: int = 15
    round_decimals: float = 1
    # Fidelity (dashboard_fidelity_wire_format.md §ParetoAnalysis).
    refresh_content: bool = True
    max_value_set: bool = False            # emit config.maxValue
    max_value: Optional[float] = None
    metric_label: Optional[str] = None     # config.metricName (default metric_name)
    metric_unit: Optional[tuple] = None    # (metricUnitId, metricUnitName)
    yellow_bound: Optional[float] = None
    orange_bound: Optional[float] = None
    red_bound: Optional[float] = None
    percentile_value: Optional[float] = None
    additional_columns: List["ParetoAdditionalColumn"] = field(default_factory=list)


@dataclass
class AlertListConfig:
    """Type-specific config for an AlertList widget.

    Displays a filterable alert grid. Typically interaction-driven (receives
    a resource from a picker), but can also operate in self-provider mode.

    Fields:
        criticality:   List of criticality level ints to include.
                       2=Warning, 3=Major, 4=Critical. Default [2, 3, 4].
        alert_types:   List of alert type code strings (e.g. "15_19").
                       Empty list = all types.
        status:        List of status ints. [] = all. [0] = active only.
        state:         List of state values. Usually [].
        alert_impact:  List of impact strings. [] = all. ["health"], etc.
        alert_action:  List of action values. Usually [].
        mode:          "all" (default). Rendered as "resource" when
                       pin_to_world is set.
        depth:         Resource traversal depth, 1 to 10. Default 1. The
                       server rejects 0 ("depth should be between 1 and
                       10") and the widget renders no list.
        relationship_mode: Wire ``config.relationshipMode`` array, built
                       from YAML ``relationship_mode`` names: parents=1,
                       children=-1, self=0, emitted in that order.
                       Default ``[-1, 0]`` (children plus self). Self and
                       parents together are rejected (the widget editor
                       makes them mutually exclusive). See
                       knowledge/context/investigations/2026-10-26-alertlist-depth-semantics.md.
    """
    criticality: List[int] = field(default_factory=lambda: [2, 3, 4])
    alert_types: List[str] = field(default_factory=list)
    status: List[int] = field(default_factory=list)
    state: List = field(default_factory=list)
    alert_impact: List[str] = field(default_factory=list)
    alert_action: List = field(default_factory=list)
    mode: str = "all"
    # depth and relationship_mode are validated ints when the loader built
    # the config. The reverse parser (reverse.py) instead carries the source
    # wire values through verbatim, valid or not, or None when the source
    # omits the key, so the extractor can emit them faithfully and the
    # loader rejects an inexpressible value at validate time.
    depth: int = 1
    alert_definitions: List[str] = field(default_factory=list)
    relationship_mode: List[int] = field(default_factory=lambda: [-1, 0])
    # When True, the list is scoped to vSphere World: the renderer emits the
    # shape the product editor saves for "selected objects", selfProvider:true
    # + mode:"resource" + resource:[{id:"resource:id:N_::_", name:"vSphere World"}]
    # (N from entries.resource), overriding the authored mode and
    # self_provider. Only alerts on objects under vSphere World (to depth)
    # are listed. The array element keys are id/name, never
    # resourceId/resourceName (those break the owner's dashboard export); see
    # knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.
    pin_to_world: bool = False


@dataclass
class PropertyListConfig:
    """Type-specific config for a PropertyList widget.

    Displays a vertical list of metric/property values for the selected
    resource. Structurally similar to Scoreboard but vertical and
    single-resource oriented. Typically interaction-driven (receives a
    resource from a View or ResourceList picker).

    Fields:
        properties:            List of MetricSpec entries to display. Set
                               ``is_string_metric: true`` on string property
                               keys (e.g. ``summary|parentVcenter``).
        visual_theme:          Display style integer. 0=default. Range 0–5.
        depth:                 Resource traversal depth. Default 1.
        show_metric_full_name: Show the full metric name in each row.
                               Default True.
    """
    properties: List[MetricSpec] = field(default_factory=list)
    visual_theme: int = 0
    depth: int = 1
    show_metric_full_name: bool = True


@dataclass
class HeatmapColorThreshold:
    """Color threshold band for a Heatmap tab.

    ``values`` are the lower-bound breakpoints; ``colors`` are the hex
    color strings for each band. Color count distribution observed on the
    live instance: 3 colors (59 tabs), 5 colors (18), 6 colors (10),
    4 colors (7). There is no strict relationship between values and colors
    length enforced by Ops, the UI sets them together.
    """
    min_value: float = 0
    max_value: Optional[float] = None
    values: List[float] = field(default_factory=lambda: [0, 50, 100])
    colors: List[str] = field(default_factory=lambda: ["#74B43B", "#ECC33E", "#DE3F30"])


@dataclass
class HeatmapTab:
    """One tab definition inside a Heatmap widget's ``configs[]`` array.

    Fields:
        name:              Tab display name.
        adapter_kind:      Adapter kind of the subject resource (e.g. VMWARE).
        resource_kind:     Resource kind to display as heatmap cells (e.g. VirtualMachine).
        color_by_key:      Metric key for cell coloring (e.g. ``cpu|usage_average``).
        color_by_label:    Display label for colorBy metric (e.g. ``CPU|Usage (%)``).
        size_by_key:       Metric key for cell sizing. ``None`` = uniform sizing.
        size_by_label:     Display label for sizeBy metric. ``""`` when uniform.
        group_by_adapter:  Adapter kind of the grouping parent resource. Defaults to
                           ``adapter_kind`` when not specified.
        group_by_kind:     Resource kind to group cells by (e.g. ClusterComputeResource).
                           ``None`` = no grouping (groupBy emitted as empty object).
        group_by_text:     Display text for the group kind (shown in UI).
        color:             Color threshold configuration.
        solid_coloring:    True = flat fill, False = gradient. Default False.
        focus_on_groups:   Zoom into groups on selection. Default True.
    """
    name: str = ""
    adapter_kind: str = "VMWARE"
    resource_kind: str = ""
    color_by_key: str = ""
    color_by_label: str = ""
    size_by_key: str | None = None
    size_by_label: str = ""
    group_by_adapter: str = ""
    group_by_kind: str = ""
    group_by_text: str = ""
    color: HeatmapColorThreshold = field(default_factory=HeatmapColorThreshold)
    solid_coloring: bool = False
    focus_on_groups: bool = True
    # Fidelity (dashboard_fidelity_wire_format.md §Heatmap).
    name_localized: Optional[str] = None
    name_orig: Optional[str] = None
    model_id: bool = False                 # emit the tab's extModel id
    tag_filter: Optional["TagFilterSpec"] = None
    filter_mode: Optional[str] = None      # tagPicker (default) | customFilter
    custom_filter: Optional[list] = None   # List[HeatmapFilterGroup]
    custom_filter_null: bool = False
    group_by_parent_text: Optional[str] = None
    omit: List[str] = field(default_factory=list)


@dataclass
class HeatmapConfig:
    """Type-specific config for a Heatmap (treemap) widget.

    Heatmap is the most complex widget type. Its ``configs[]`` array holds
    one entry per tab; tabs allow the user to switch between different metric
    views without navigating away from the dashboard.

    Fields:
        tabs:    One or more tab definitions. At least one required.
        mode:    ``"all"`` (all resources of kind, interaction-driven or self-provider).
                 Matches the outer config.mode field.
        depth:   Resource traversal depth. Default 10 (typical for Heatmap).
    """
    tabs: List[HeatmapTab] = field(default_factory=list)
    mode: str = "all"
    depth: int = 10
    selected_tab: int = 0                  # config.value


@dataclass
class ProblemAlertsListConfig:
    """Type-specific config for a ProblemAlertsList widget.

    Top problem alerts impacting a badge (health/risk/efficiency) for
    the selected resource or its descendants. Usually self-provider,
    pinned to a container resource like vSphere World.

    Fields:
        impacted_badge:      "health", "risk", "efficiency", or "" (all).
        triggered_object:    "children" (descendants) or "self". Default "children".
        top_issues_limit:    Max alerts to display. 0 = no limit (default).
    """
    impacted_badge: str = "health"
    triggered_object: str = "children"
    top_issues_limit: int = 0


@dataclass
class AlertVolumeConfig:
    """Type-specific config for an AlertVolume widget (wire type
    ``IntSummaryAlertVolume``, palette name "Alert Volume").

    Source: knowledge/context/api-surface/dashboard_widgets_alertvolume_section_viewdetails.md
    §1 (appliance widget + editor source on 9.1.1; the export form from the
    vendor dashboard templates under reference/docs/extracted/dashboard-widgets/).

    The stored config is ONLY ``title``, ``refreshContent``,
    ``refreshInterval``, ``selfProvider`` and, with self provider ON, a
    single-object ``resource: {resourceId, resourceName}`` (an object, not
    the array other widgets use). The 7-day window and "all criticalities"
    are hard-coded in the component: there is no time window, severity,
    or chart option anywhere in the config, so the loader rejects such
    YAML keys instead of silently dropping them.

    Self provider OFF (default) consumes a single incoming ``resourceId``
    interaction (exactly one selected resource; zero or many are ignored).
    Self provider ON requires ``pin`` to a container resource kind, the
    same way a self-provider View widget does.

    Fields:
        refresh_content:  ``refreshContent`` flag. Default False (the vendor
                          Home template's interaction-driven instance).
        refresh_interval: Seconds. Default 300.
    """
    refresh_content: bool = False
    refresh_interval: int = 300


# YAML keys an AlertVolume widget cannot honor: the component hard-codes a
# 7-day window and shows every criticality, and it carries no metrics.
_ALERT_VOLUME_FORBIDDEN_KEYS = (
    "criticality", "severity", "alert_types", "type_codes", "status", "state",
    "alert_impact", "alert_action", "alert_definitions", "time_window",
    "date_range", "period_length", "metrics", "view", "resource_kinds",
    "depth", "mode", "pin_to_world",
)


@dataclass
class ResourceRelationshipAdvancedConfig:
    """Type-specific config for a ResourceRelationshipAdvanced widget.

    Displays a relationship graph (topology tree) rooted at the selected
    resource, showing ancestors and/or descendants to a configurable depth.
    Typically interaction-driven (receives a resource selection from another
    widget such as ResourceList or View).

    Fields:
        resource_kinds:   List of resource kinds whose resources are eligible
                          as root nodes for the graph.  Each entry maps to one
                          ``resourceKind:id:N_::_`` synthetic ref in the wire
                          ``tagFilter.value.kind[]``.  When empty the widget
                          accepts any resource pushed via interaction.
        depth:            Traversal depth expressed as "<up>,<down>" string, e.g.
                          "0,2" (0 ancestors, 2 descendants) or "2,1".
                          Default "2,1".
        pagination_number: Number of rows per page. Default 5.
        self_provider:    When True the widget is self-provider (does not wait
                          for an incoming interaction). Default False.
    """
    resource_kinds: List[WidgetResourceKindRef] = field(default_factory=list)
    depth: str = "2,1"
    pagination_number: int = 5
    self_provider: bool = False


@dataclass
class SectionConfig:
    """Type-specific config for a Section widget (collapsible row header).

    A Section is a full-width, zero-height header row that groups the
    widgets beneath it; the Ops UI renders a collapse/expand chevron on
    it and hides the member widgets when collapsed. Source of truth:
    knowledge/context/api-surface/dashboard_widgets_alertvolume_section_viewdetails.md
    §3 (appliance ``widgets/Section.js`` + ``GridsterPanel.js`` on 9.1.1;
    the export form from the vendor dashboard templates under
    reference/docs/extracted/dashboard-widgets/).

    Export (import-bundle) shape::

        {"collapsed": false, "id": "<uuid>", "gridsterCoords": {"w": 12, "x": 1, "h": 1, "y": 5},
         "type": "Section", "title": "...",
         "config": {"title": "...", "titleLocalized": "...", "description": "", "widgets": ["<uuid>", ...]},
         "height": 0}

    ``gridsterW`` is always 12 and ``gridsterH`` always 1 (class statics),
    ``height`` is 0. ``config.widgets`` is the explicit membership list and
    is **authoritative at load**: only listed widgets are hidden when the
    Section collapses. The UI itself (re)computes that list after any
    layout edit as "every non-hidden widget below this Section, in
    gridsterY order, until the next Section". The loader mirrors that rule
    when ``widgets:`` is not authored: members are every non-Section widget
    whose ``coords.y`` is strictly between this Section's row and the next
    Section's row (by y), ordered by (y, x). Author ``widgets:`` explicitly
    to override.

    Fields:
        collapsed:   Initial collapsed state. Default False.
        member_ids:  Widget local ids that belong to this Section, either
                     authored (``widgets:``) or inferred by row order.
    """
    collapsed: bool = False
    member_ids: List[str] = field(default_factory=list)
    # True when ``widgets:`` was authored explicitly, False when inferred.
    explicit_members: bool = False


# The only link forms the widget's View Details click handler resolves.
_VIEW_DETAILS_PREFIXES = ("http://", "https://", "/ui/", "/vcf-operations/ui/")


# YAML keys that only make sense on a data widget. A Section carrying any of
# them is an authoring error (a Section has no subject, no data, and no
# interaction endpoints).
_SECTION_FORBIDDEN_KEYS = (
    "metrics", "view", "resource_kinds", "pin", "self_provider",
    "property_list", "configs", "metric_key", "resource_relationship_advanced",
    "column_preset", "relationship_mode", "view_details", "navigations",
)


# ResourceList "Show Columns" grid-state presets. Closed enum, see
# Widget.column_preset docstring-comment for why this isn't a raw-blob
# passthrough. Keys are the YAML-facing values; ``render.py`` maps
# "name-only" to the verbatim captured wire-format constant.
_SUPPORTED_COLUMN_PRESETS = frozenset({"name-only"})


# Keys a ``navigations:`` entry may carry. Anything else is a typo (for
# example ``dashbaord:``) and is rejected rather than silently ignored.
_NAVIGATION_KEYS = ("dashboard", "dashboard_id", "widgets", "widget_ids", "label")


@dataclass
class Navigation:
    """One Dashboard Navigation target of a widget (dashboard-to-dashboard
    drill-down: selecting an object in the source widget offers a jump to
    the target dashboard, optionally pre-selecting that object in named
    widgets there).

    Exactly one of ``dashboard`` (the target's exact name, the convention)
    and ``dashboard_id`` (raw UUID, for targets the factory does not own)
    is set. ``widgets`` are the target dashboard's LOCAL widget ids; the
    renderer resolves them to the target's ``Widget.widget_id``. A
    ``dashboard_id`` entry never carries ``widgets`` (the factory cannot
    know a foreign dashboard's widget ids). ``label`` is documentation
    only and is never rendered.

    Wire format (``dashboardNavigations``, keyed by source widget id):
    knowledge/context/wire-formats/dashboard_navigations.md.

    ``parse_dashboard_json`` (reverse.py) returns entries in the raw,
    unresolved form: ``dashboard_id`` set and ``widgets`` holding the
    target's reversed local ids. The extractor serializers turn those into
    the authored form against the extraction set.
    """
    dashboard: str = ""
    dashboard_id: str = ""
    widgets: List[str] = field(default_factory=list)
    label: str = ""
    # dashboard_id entries only: receiving widgets on the foreign target, by
    # raw widget UUID (a product-shipped dashboard's widget ids are fixed
    # content). 28 third-party navigations name one this way.
    widget_ids: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Dashboard and widget fidelity (2026-11-12). Every field below is optional
# and, when absent, renders exactly what the renderer emitted before. Wire
# format, evidence and YAML forms:
# knowledge/context/wire-formats/dashboard_fidelity_wire_format.md.
# Evidence corpora: the 9.0.2, 8.18.7 and 9.1.1 built-in dashboard exports of
# clean labs (180, 163 and 179 dashboards) and one third-party pak's 52
# dashboards. Every closed vocabulary below holds only values seen there.
# ---------------------------------------------------------------------------

#: Dashboard time range (``states[]`` key ``permDashboardTime_dashboard_<id>``)
#: -> the verbatim wire value the product writes for it. Seen in all four
#: corpora; the absolute-date form and the UI's ``ext-element-<n>`` residue
#: are not modeled.
DASHBOARD_TIME_RANGES: dict[str, str] = {
    "last10Minutes": "o%3AdateRange%3Ds%253Alast10Minutes%5EdateRangeText%3Ds%253A10M",
    "lastHour": "o%3AdateRange%3Ds%253AlastHour%5EdateRangeText%3Ds%253A1H",
    "last6Hour": "o%3AdateRange%3Ds%253Alast6Hour%5EdateRangeText%3Ds%253A6H",
    "last12Hour": "o%3AdateRange%3Ds%253Alast12Hour%5EdateRangeText%3Ds%253ALast%252012%2520hours",
    "last24Hour": "o%3AdateRange%3Ds%253Alast24Hour%5EdateRangeText%3Ds%253A24H",
    "last7Days": "o%3AdateRange%3Ds%253Alast7Days%5EdateRangeText%3Ds%253A7D",
    "last30Days": "o%3AdateRange%3Ds%253Alast30Days%5EdateRangeText%3Ds%253ALast%252030%2520days",
    "last90Days": "o%3AdateRange%3Ds%253Alast90Days%5EdateRangeText%3Ds%253ALast%252090%2520days",
    "currentMonth": "o%3AdateRange%3Ds%253AcurrentMonth%5EdateRangeText%3Ds%253ACurrent%2520month",
}

#: Widget ``states[]`` key prefixes per factory widget type. A key is always
#: ``<prefix>widget_<dashboard id>_<widget id>`` (no exception in any
#: corpus), so YAML names only the prefix and the renderer composes the rest.
WIDGET_STATE_PREFIXES: dict[str, frozenset] = {
    "AlertList": frozenset({
        "permAlertGrid_perm_", "permAlertListDateRangePicked_", "permDateFilter_",
        "permViewMode_", "perm_toolbarVisible_",
    }),
    "HealthChart": frozenset({"permDateRange_HealthChart_", "perm_toolbarVisible_"}),
    "Heatmap": frozenset({
        "permBtn_showTextBtn_perm_HeatMap_", "permBtn_zoomInBtn_HeatMap_",
        "permBtn_zoomInBtn_perm_HeatMap_", "perm_HeatMap_", "perm_toolbarVisible_",
    }),
    "MetricChart": frozenset({
        "permBtn_anomalies_permMetricChart_", "permBtn_dynamicThresholds_permMetricChart_",
        "permBtn_navigator_permMetricChart_", "permBtn_pan_permMetricChart_",
        "permBtn_realTime_permMetricChart_", "permBtn_showDataValues_permMetricChart_",
        "permBtn_showEntireDT_permMetricChart_", "permBtn_splitGraphs_permMetricChart_",
        "permBtn_stackedGraph_permMetricChart_", "permBtn_thresholds_permMetricChart_",
        "permBtn_trendLine_permMetricChart_", "permBtn_zoomAllGraphs_permMetricChart_",
        "permBtn_zoomTheView_permMetricChart_", "permChartHeight__permMetricChart_",
        "permDateRange1_permMetricChart_", "permDateRange2_permMetricChart_",
        "permDateRange3_permMetricChart_", "permMetricChart_", "perm_toolbarVisible_",
    }),
    "ParetoAnalysis": frozenset({"perm_toolbarVisible_"}),
    "PropertyList": frozenset({"permMetricListDataGrid_metricGrid_", "perm_toolbarVisible_"}),
    "ResourceList": frozenset({"permResGrid_", "perm_toolbarVisible_"}),
    "ResourceRelationshipAdvanced": frozenset({
        "perm_ResourceRelationshipTree_", "perm_ResourceRelationshipViewer_",
        "perm_toolbarVisible_", "perm_viewerType_",
    }),
    "Scoreboard": frozenset({"perm_toolbarVisible_"}),
    "View": frozenset({
        "permPageSize_", "permSelectedDate_", "permTableView_", "perm_isDashboardTime_",
        "perm_toolbarVisible_",
    }),
}

# A widget state value is an ExtJS state-provider string, URL-encoded once
# (b:, s:, o:, n:, a: after decoding) or, for the ResourceList grid, more
# than once. Only that alphabet is accepted. A list view's table state embeds
# the widget's own ``widget_<dashboard id>_<widget id>`` in its column ids;
# YAML writes that as ``{self}`` and the renderer expands it, so the value
# follows the widget's id.
_WIDGET_STATE_VALUE_RE = re.compile(r"^(?:[bsona]%3A|o%25)[A-Za-z0-9%._~*'()!/-]*$")
WIDGET_STATE_SELF_TOKEN = "{self}"

#: Wire config keys a widget ``omit:`` entry removes, per widget type. Each
#: is a key the renderer emits by default that some product export leaves out.
WIDGET_OMIT_KEYS: dict[str, dict[str, tuple]] = {
    "AlertList": {"alert_definitions": ("alertDefinitions",)},
    "ResourceRelationshipAdvanced": {
        "pagination_number": ("paginationNumber",),
        "select_first_row": ("selectFirstRow",),
    },
    "Scoreboard": {"sub_mode": ("metric", "subMode")},
    "MetricChart": {"sub_mode": ("metric", "subMode")},
}

#: Metric entry ``omit:`` (Scoreboard / MetricChart ``metrics:`` entries):
#: entry keys some exports leave out. ``unit`` drops ``unit`` and
#: ``metricUnitId`` together (they never appear apart in any corpus).
METRIC_OMIT_KEYS: dict[str, tuple] = {
    "label": ("label",),
    "max_value": ("maxValue",),
    "handle_old_coloring": ("handleOldColoring",),
    "unit": ("unit", "metricUnitId"),
    "link": ("link",),
}

#: Heatmap tab ``omit:`` entries.
HEATMAP_TAB_OMIT = frozenset({"tag_filter", "group_by_kind_keys", "color_min_value", "custom_filter"})

# Tag-picker filter values seen on the wire (``tagFilter.value.state`` and
# ``.status``): a third-party HealthChart and six built-in ResourceLists.
_TAG_FILTER_STATES = frozenset({"2"})
_TAG_FILTER_STATUSES = frozenset({"4"})

# Heatmap tab customFilter conditions seen on the wire.
_HEATMAP_FILTER_TYPES = frozenset({"properties", "metrics"})
_HEATMAP_FILTER_CONDITIONS = frozenset({"EQUALS", "GREATER_THAN"})

# Dashboard-level legacy layout values seen on the wire.
_COLUMN_PROPORTIONS = frozenset({"1", "1-1", "0.5", "0.5-0.5", "0.333-0.334-0.333", "0.95", "0"})
_COLUMN_COUNTS = frozenset({-1, 0, 1, 2, 3})
_DOC_CENTER_KEY_RE = re.compile(r"^vcom_\d+$")
# folder_in_name: the name without its "<name_path>/" prefix while namePath
# is still set (one third-party dashboard; such a dashboard does not land in
# the folder, see render._build_dashboard_obj).
DASHBOARD_OMIT_KEYS = frozenset({"temporary", "name_path", "folder_in_name", "widget_interactions"})
# Widget types an export carries collapsed: true on (built-ins: TextDisplay,
# View, MetricChart, Scoreboard, ResourceList, AlertList; Section has its own).
_COLLAPSIBLE_TYPES = frozenset({"TextDisplay", "View", "MetricChart", "Scoreboard", "ResourceList", "AlertList"})


@dataclass
class TagFilterSpec:
    """A widget's tag-picker filter (``config.tagFilter``), the same object
    a ResourceList renders from ``resource_kinds``. ``null_filter`` renders
    ``tagFilter: null`` explicitly (ResourceRelationshipAdvanced)."""
    resource_kinds: List[WidgetResourceKindRef] = field(default_factory=list)
    states: List[str] = field(default_factory=list)
    statuses: List[str] = field(default_factory=list)
    null_filter: bool = False


@dataclass
class HeatmapFilterCondition:
    """One ``filterTypes[]`` entry of a Heatmap tab custom filter."""
    filter_type: str
    metric_key: str
    metric_name: str
    condition: str
    value: object
    string_metric: bool
    metric_unit: Optional[str] = None


@dataclass
class HeatmapFilterGroup:
    """One ``customFilter.filter[]`` entry: conditions on one resource kind."""
    adapter_kind: str
    resource_kind: str
    conditions: List[HeatmapFilterCondition] = field(default_factory=list)


@dataclass
class ParetoAdditionalColumn:
    """One ``additionalColumns[]`` entry of a ParetoAnalysis widget."""
    metric_key: str
    metric_name: str
    label: str
    adapter_kind: str
    resource_kind: str


@dataclass
class WidgetUi:
    """UI persistence the product's own exports carry on a widget. Reproduced
    for fidelity; an author writing new content leaves this out. See
    dashboard_fidelity_wire_format.md §ui."""
    states: List[tuple] = field(default_factory=list)  # (prefix, wire value)
    height: Optional[int] = None
    state: Optional[str] = None
    tab_id: bool = False
    widget_id: bool = False
    config_key: bool = False
    legacy_xy: Optional[tuple] = None
    view_type: Optional[str] = None
    undefined: Optional[list] = None
    custom_filter_mode: Optional[str] = None
    blank_relationship_mode: bool = False
    visual_theme_false: bool = False
    empty_navigations: bool = False


@dataclass
class Widget:
    local_id: str  # author-supplied short id used for interaction wiring
    type: str  # ResourceList | View | TextDisplay | Scoreboard | MetricChart | HealthChart | ParetoAnalysis | AlertList | ProblemAlertsList | PropertyList | ResourceRelationshipAdvanced | Section
    title: str
    coords: dict  # {x, y, w, h}
    # Section only: collapsible row-header config. See SectionConfig.
    section_config: "SectionConfig | None" = None
    # Optional, any non-Section widget: copied verbatim into the widget
    # config's ``viewDetails`` field, the "View Details" link at the
    # bottom of the widget (every widget on 9.x carries one, ``""`` when
    # unset). ``None`` (default) emits nothing, so output for existing
    # content is byte-identical.
    #
    # Accepted forms are exactly what the product's click handler
    # understands (WidgetBase.createViewDetailsBottomBar, see
    # knowledge/context/api-surface/dashboard_widgets_alertvolume_section_viewdetails.md
    # §2): an absolute ``http://`` / ``https://`` URL (opens a new tab) or
    # a relative Angular shell route starting with ``/ui/`` or
    # ``/vcf-operations/ui/`` (navigates in place). Anything else is
    # handed to the router verbatim and does not resolve, so the loader
    # rejects it. Links are STATIC: there is no placeholder expansion on
    # the product side (no ``%resourceId%`` / ``{resourceId}``), so a
    # link to "the current object" cannot be expressed. Portable example,
    # another dashboard by its YAML id:
    #   view_details: "/ui/operate/dashboards/dashboards;tabId=<dashboard uuid>"
    # A resourceId-bearing route is instance-specific and does not survive
    # a move between instances.
    view_details: Optional[str] = None
    # Optional, any non-Section widget: Dashboard Navigation targets (see
    # Navigation). Empty (default) renders nothing, so output for existing
    # content is byte-identical: the dashboard's ``dashboardNavigations``
    # block stays ``{}`` unless at least one widget declares a target.
    navigations: List["Navigation"] = field(default_factory=list)
    # ResourceList only:
    resource_kinds: List[WidgetResourceKindRef] = field(default_factory=list)
    # ResourceList only: optional typed "Show Columns" grid-state preset.
    # Wire format: a top-level widget `states[]` array carrying a captured
    # ExtJS grid-state blob, keyed `permResGrid_widget_<dashUuid>_<widgetUuid>`.
    # See knowledge/context/api-surface/resourcelist_column_state_wire_format.md
    # for the full investigation, the blob is an internal, unpublished Ops
    # UI persistence artefact (no OpenAPI schema) reproduced verbatim from a
    # captured ground-truth export, not re-derived. Only "name-only" (h15 =
    # Name is the sole visible column) is verified; this is a closed enum by
    # design, extend it only after capturing and verifying a new preset the
    # same way, not by accepting arbitrary blobs. ``None`` (default) emits no
    # `states[]`, i.e. current/unchanged behavior (Ops falls back to its
    # built-in default column set).
    column_preset: str | None = None
    # View only:
    view_name: str = ""
    # View-widget self-provider: when true, the widget does not wait
    # for an incoming interaction and instead enumerates its subject.
    # Requires ``pin`` to a container resource kind (e.g. vSphere World)
    # whose descendants Ops walks to populate the list.
    self_provider: bool = False
    pin: WidgetResourceKindRef | None = None
    # Whether the widget auto-selects its first row and fires a
    # downstream resourceId interaction as soon as data loads. Wire
    # format: config.selectFirstRow.selectFirstRow (View and
    # ResourceList widgets). Defaults to True, the historical,
    # byte-identical-with-existing-content behavior. Set to False as a
    # strict opt-out on a *middle* tier of a picker -> intermediate view
    # -> terminal view drill chain when the intermediate view's
    # auto-select re-fires on every upstream refresh and permanently
    # pins the terminal widget to the intermediate view's first row,
    # this is what blocks a wider upstream selection (e.g. World/
    # vCenter) from ever reaching the terminal widget. See the CPU
    # Support Status v2 dashboard investigation
    # (knowledge/context/investigations/) and the vendor corpus, which
    # emits selectFirstRow:false 132 times vs true 16 times,
    # overwhelmingly the norm on multi-tier drill dashboards.
    select_first_row: bool = True
    # View only: ``config.chartViewItems`` (e.g. ``["legend"]`` to show the
    # legend on a trend view). Empty (default) is the historical output.
    chart_view_items: List[str] = field(default_factory=list)
    # Type-specific config for chart/text widgets
    scoreboard_config: ScoreboardConfig | None = None
    metric_chart_config: MetricChartConfig | None = None
    text_display_config: TextDisplayConfig | None = None
    health_chart_config: HealthChartConfig | None = None
    pareto_analysis_config: ParetoAnalysisConfig | None = None
    alert_list_config: AlertListConfig | None = None
    problems_alerts_list_config: ProblemAlertsListConfig | None = None
    heatmap_config: HeatmapConfig | None = None
    property_list_config: PropertyListConfig | None = None
    resource_relationship_advanced_config: ResourceRelationshipAdvancedConfig | None = None
    alert_volume_config: "AlertVolumeConfig | None" = None
    # Optional traversal mode for MetricChart widgets.
    # Maps to a scalar integer in config.relationshipMode (NOT an array).
    # ``None`` (default) → 0, no traversal.
    # ``"children"``     → -1, one line per child of the selected parent.
    # ``"parents"``      → 1, one line per parent of the selected child.
    # Other values are rejected at load time.
    relationship_mode: Optional[str] = None
    # Set by load_dashboard so widget UUIDs are namespaced by dashboard
    # name, otherwise two dashboards reusing the same local_id (e.g.
    # "vm_perf_view") generate identical widget UUIDs and their
    # interaction wiring collides in the rendered bundle.
    dashboard_name: str = ""
    # --- Fidelity fields (dashboard_fidelity_wire_format.md). None / empty
    # renders nothing new.
    description: Optional[str] = None        # config.description
    title_localized: Optional[str] = None    # config.titleLocalized
    collapsed: Optional[bool] = None         # widget collapsed, non-Section
    ui: Optional[WidgetUi] = None
    omit: List[str] = field(default_factory=list)
    # View: config.traversalSpecId (default null) and the pinned resource's
    # nested traversalSpecId (default "").
    traversal_spec_id: Optional[str] = None
    traversal_spec_id_set: bool = False
    pin_traversal_spec: Optional[str] = None
    # HealthChart / ParetoAnalysis / Heatmap: scalar relationshipMode
    # (-1 children); None keeps each type's historical value.
    scalar_relationship_mode: Optional[int] = None
    # HealthChart / Heatmap tab / ResourceRelationshipAdvanced tag filter.
    tag_filter: Optional[TagFilterSpec] = None
    # ui.empty_navigations: true renders {"<widget id>": []} (product exports
    # carry empty navigation lists). `navigations: []` stays the same as no
    # navigations, as it always rendered.
    navigations_explicit_empty: bool = False

    @property
    def widget_id(self) -> str:
        # id_basis_name: the legacy spelling of a factory name, so widget
        # UUIDs did not change when the prefix moved (2026-11-12).
        return stable_id("widget", f"{id_basis_name(self.dashboard_name)}::{self.local_id}")


@dataclass
class Interaction:
    from_local_id: str
    to_local_id: str
    type: str = "resourceId"


@dataclass
class Dashboard:
    name: str
    description: str
    widgets: List[Widget]
    interactions: List[Interaction]
    # Ops dashboard folder path, lands in the Ops UI's dashboard
    # sidebar under this folder. Default is the framework folder; can
    # be overridden per-dashboard if an author has a specific reason.
    # The loader sets it to the YAML string when one is given ("" is no
    # folder) and to the caller's default_name_path only when the key is
    # absent.
    name_path: str = "VCF Content Factory"
    # Whether the dashboard is shared with other Ops users. Defaults
    # to True, a dashboard nobody else can see defeats the purpose
    # of the framework. Can be overridden per-dashboard via YAML.
    shared: bool = True
    # Whether the dashboard is hidden in the Ops sidebar by default.
    # Factory dashboards default to visible (hidden: false) so users can find
    # them without extra configuration. Pak-shipped dashboards that must be
    # hidden on import (e.g. compliance) should set hidden: true explicitly
    # in their YAML.
    hidden: bool = False
    id: str = ""
    source_path: Path | None = None
    released: bool = False   # publish gate
    version: str = "1.0.0"  # internal semver
    # Provenance: "factory", a third-party project slug, or "" (unknown).
    # Populated by the loader from source_path; never author-supplied.
    provenance: str = ""
    # Summary-tab binding targets: a normalized list of
    # "<AdapterKind>:<ResourceKind>" strings (exactly two colon-separated
    # tokens each, raw describe.xml keys, not display names). YAML may
    # give one string, a comma-separated string, or a list; the loader
    # normalizes all three to this list (see normalize_summary_for). When
    # set, this dashboard is meant to render as the object Summary tab
    # for every listed kind (the product materializes one template copy
    # per kind), which means every widget must inherit the page object:
    # no self_provider, no pinned resources (vendor guideline for summary
    # dashboards). Bound either at install time from a pak
    # (content/dashboards/dashboards.properties, comma-joined, see
    # knowledge/context/api-surface/summary_dashboard_pak_binding.md) or
    # after a content-zip import via `bind-summary` (see
    # summary_dashboard_assignment.md and vcfcf_dashboards/summary_bind.py).
    #
    # Multi-kind fan-out (render-time, see render._fan_out_summary_specs):
    # the server shows only the resourceKindMetrics entries whose kind
    # matches the page object and hides the rest, with no wildcard kind.
    # So when this list has more than one kind, every Scoreboard /
    # MetricChart / PropertyList MetricSpec (self_provider false) whose
    # adapter_kind:resource_kind is one of the listed kinds is emitted
    # once per listed kind of the same adapter kind, in summary_for order.
    # A spec on an unlisted kind is author-pinned and passes through as
    # one entry. YAML stays single-entry. Not validated: a metric key that
    # does not exist on one of the listed kinds is a hidden entry on that
    # kind's page (the server drops it), not a loader error.
    summary_for: Optional[list[str]] = None
    # Fidelity (dashboard_fidelity_wire_format.md §Dashboard). None / False /
    # empty renders the historical bytes.
    time_range: Optional[str] = None       # DASHBOARD_TIME_RANGES key
    disabled: bool = False
    edit_allowed: Optional[bool] = None
    doc_center_key: Optional[str] = None
    column_proportion: Optional[str] = None
    column_count: Optional[int] = None
    omit: List[str] = field(default_factory=list)
    # ``section_fallback: omit``: where the target cannot import Section,
    # this dashboard may ship without its Section widgets (without_sections,
    # apply_section_fallback). None: the Sections always ship, and a target
    # that cannot import them is refused or warned on as before.
    section_fallback: Optional[str] = None

    @property
    def section_count(self) -> int:
        """Number of Section widgets on this dashboard."""
        return sum(1 for w in self.widgets if w.type == "Section")

    def without_sections(self) -> "Dashboard":
        """This dashboard with every Section widget removed (a new object;
        ``self`` is not changed). ``self`` when there is no Section.

        What refers to a Section: only its own ``config.widgets`` member list
        (``SectionConfig.member_ids``), which goes with it. ``validate()``
        rejects interactions to or from a Section and the renderer never
        offers a Section as a navigation receiver; interactions naming a
        removed id are dropped all the same. Every other widget keeps its
        local id, so its rendered uuid (dashboard name + local id), its
        interactions and the navigations naming it are unchanged.

        Rows close up: a Section occupies one grid row of its own (12 x 1,
        the loader rejects any widget starting on it). Each removed Section
        row that no remaining widget covers is closed, so every widget below
        moves up one row per closed row above it; a row a remaining widget
        still covers is left as it is. Rows are the rendered ones (y below 1
        counts as row 1, as the renderer clamps it), so a 0-based Section
        that renders on a widget's row is not closed. Closing only empty rows
        cannot create an overlap, and it keeps the layout gap-free, as every
        saved product
        layout is (reasoning: knowledge/context/wire-formats/
        dashboard_fidelity_wire_format.md §Section fallback).

        Members of a collapsed Section become visible; ``validate()`` rejects
        ``section_fallback`` when that makes two widgets overlap.
        """
        import bisect
        import dataclasses
        sections = [w for w in self.widgets if w.type == "Section"]
        if not sections:
            return self
        removed = {w.local_id for w in sections}
        rest = [w for w in self.widgets if w.type != "Section"]
        covered: set = set()
        for w in rest:
            top, height = _grid_rows(w)
            covered.update(range(top, top + height))
        closed = sorted({_grid_rows(s)[0] for s in sections} - covered)
        widgets = []
        for w in rest:
            top = _grid_rows(w)[0]
            shift = bisect.bisect_left(closed, top)
            widgets.append(
                w if shift == 0
                else dataclasses.replace(w, coords={**w.coords, "y": top - shift})
            )
        return dataclasses.replace(
            self,
            widgets=widgets,
            interactions=[ix for ix in self.interactions
                          if ix.from_local_id not in removed and ix.to_local_id not in removed],
        )

    def section_fallback_problems(self) -> List[str]:
        """Why ``section_fallback`` cannot apply to this dashboard as authored
        (empty when it can, or when the key is unset): pairs of widgets that
        overlap once the Sections are gone and one of them is a member of a
        collapsed Section (members of a collapsed Section keep rows that the
        widgets below it also use; with the Section gone they are shown)."""
        if self.section_fallback is None:
            return []
        hidden = {}
        for w in self.widgets:
            if w.type == "Section" and w.section_config is not None and w.section_config.collapsed:
                for mid in w.section_config.member_ids:
                    hidden.setdefault(mid, w.local_id)
        if not hidden:
            return []
        rest = self.without_sections().widgets
        out: List[str] = []
        for i, a in enumerate(rest):
            for b in rest[i + 1:]:
                if a.local_id not in hidden and b.local_id not in hidden:
                    continue
                if _widgets_overlap(a, b):
                    m = a if a.local_id in hidden else b
                    out.append(
                        f"section_fallback: omit: without its Sections, widgets "
                        f"{a.local_id!r} and {b.local_id!r} overlap; {m.local_id!r} is a "
                        f"member of collapsed Section {hidden[m.local_id]!r}, whose members "
                        f"sit on rows the widgets below it also use. Expand the Section "
                        f"(collapsed: false) and lay its members out without overlap, or "
                        f"remove section_fallback"
                    )
        return out

    @property
    def summary_kinds(self) -> "list[tuple[str, str]]":
        """``[(adapter_kind, resource_kind), ...]`` from ``summary_for``
        (empty when unset)."""
        if not self.summary_for:
            return []
        return [parse_summary_for(v) for v in self.summary_for]

    def widget_version_problems(self, target_version, ignore_types=()) -> List[str]:
        """Widget types this dashboard uses that ``target_version`` (the
        oldest VCF Ops build the artifact declares) cannot import (issue
        #199). The SDK pak build passes its oldest supported platform line
        (RULE-019) and fails on any problem. ``ignore_types``: types left
        out of the check (``build-sdk --sections ship`` passes Section, and
        says so per dashboard)."""
        from .widget_versions import widget_version_problems
        return widget_version_problems(
            ((w.local_id, w.type) for w in self.widgets if w.type not in ignore_types),
            target_version,
        )

    def omit_version_problems(self, target_version=None) -> List[str]:
        """``omit:`` entries (dashboard, widget, metric entry, Heatmap tab)
        whose floor in ``widget_versions`` is above ``target_version`` or
        unknown (W3, dashboard_fidelity_wire_format.md §Omit version floors).
        The SDK pak build passes its oldest supported line and fails on any;
        ``validate()`` warns with no target."""
        from .widget_versions import omit_version_problems
        from . import widget_versions as _wv
        src = str(self.source_path) if self.source_path else self.name
        head = f"{src}: dashboard {self.name!r}"
        entries = [(head, e, _wv.DASHBOARD_OMIT_MIN_OPS_VERSION.get(e)) for e in self.omit]
        for w in self.widgets:
            wh = f"{head}: widget {w.local_id!r}"
            entries += [(wh, e, _wv.WIDGET_OMIT_MIN_OPS_VERSION.get((w.type, e))) for e in w.omit]
            for cfg in (w.scoreboard_config, w.metric_chart_config):
                for m in (cfg.metrics if cfg is not None else []):
                    entries += [(f"{wh}: metric {m.metric_key!r}", e,
                                 _wv.METRIC_OMIT_MIN_OPS_VERSION.get(e)) for e in m.omit]
            if w.heatmap_config is not None:
                for tab in w.heatmap_config.tabs:
                    entries += [(f"{wh}: Heatmap tab {tab.name!r}", e,
                                 _wv.HEATMAP_TAB_OMIT_MIN_OPS_VERSION.get(e)) for e in tab.omit]
        return omit_version_problems(entries, target_version)

    def external_view_references(self, own_view_ids=()) -> List[tuple]:
        """``(content_type, id, where)`` for each View widget that names a
        view by raw id (the external-view passthrough) other than one of
        ``own_view_ids`` (the caller's loaded views), for the stock-id
        baseline check."""
        out: List[tuple] = []
        own = {str(i).lower() for i in own_view_ids}
        src = str(self.source_path) if self.source_path else self.name
        for w in self.widgets:
            if (w.type == "View" and w.view_name and _UUID_RE.match(w.view_name)
                    and w.view_name.lower() not in own):
                out.append(("view", w.view_name,
                            f"{src}: dashboard {self.name!r}: widget {w.local_id!r} view"))
        return out

    def validate(
        self,
        known_views: dict[str, ViewDef],
        enforce_framework_prefix: bool = True,
    ) -> None:
        """Check the cross-object invariants that ``load_dashboard()`` cannot.

        A View widget must name a view in ``known_views`` or carry a raw UUID
        (the external-view passthrough below).  There is deliberately no escape
        hatch for an unmatched bare name: a cross-pak reference is authored as
        the sibling view's UUID, which the passthrough already accepts, so a
        bare name that matches nothing is always a typo.
        """
        if not self.name.strip():
            raise DashboardValidationError("dashboard: name is required")
        _name_problem = dashboard_name_length_problem(self.name)
        if _name_problem:
            import warnings
            src = str(self.source_path) if self.source_path else self.name
            if has_factory_prefix(self.name):
                raise DashboardValidationError(f"{src}: {_name_problem}")
            warnings.warn(f"{src}: {_name_problem}", UserWarning, stacklevel=2)
        if self.summary_for is not None:
            try:
                normalize_summary_for(self.summary_for)
            except ValueError as exc:
                raise DashboardValidationError(f"dashboard {self.name}: {exc}") from None
            for w in self.widgets:
                if w.type == "Section":
                    continue
                pinned = (
                    w.self_provider
                    or w.pin is not None
                    or (w.alert_list_config is not None and w.alert_list_config.pin_to_world)
                    or (w.resource_relationship_advanced_config is not None
                        and w.resource_relationship_advanced_config.self_provider)
                )
                if pinned:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: summary_for dashboards "
                        f"inherit the page object, so every widget must have "
                        f"self_provider: false and no pin / pin_to_world (vendor summary "
                        f"dashboard guideline). Remove the pin and let the interaction "
                        f"wiring or the Summary page supply the resource."
                    )
        if enforce_framework_prefix and not has_factory_prefix(self.name):
            src = str(self.source_path) if self.source_path else self.name
            raise DashboardValidationError(framework_prefix_problem(self.name, src))
        _supported_types = (
            "ResourceList", "View", "TextDisplay", "Scoreboard", "MetricChart",
            "HealthChart", "ParetoAnalysis", "AlertList", "ProblemAlertsList",
            "Heatmap", "PropertyList", "ResourceRelationshipAdvanced",
            "Section", "AlertVolume",
        )
        # Issue #199: a widget type the target Ops build lacks aborts the whole
        # dashboard import. Content bundles declare no target VCF Ops
        # version, so this is a WARNING; the Tier 2 pak build gates it
        # against RULE-019's oldest line (widget_version_problems()), and
        # sync and bundle install refuse an instance measured not to import
        # it and warn on an unmeasured one (widget_versions.import_check).
        import warnings
        from .widget_versions import widget_version_problems
        for _problem in widget_version_problems(
            (w.local_id, w.type) for w in self.widgets
        ):
            src = str(self.source_path) if self.source_path else self.name
            if self.section_fallback is not None and "widget type Section " in _problem:
                _problem += (
                    " section_fallback: omit applies where a target version is known: "
                    "live sync and Tier 2 pak builds leave the Sections out below it; "
                    "content bundles declare no target, so their installers still refuse."
                )
            warnings.warn(f"{src}: dashboard {self.name!r}: {_problem}", UserWarning, stacklevel=2)
        # W3: an omit: entry no export at or below the oldest export read
        # shows absent. A warning here; the Tier 2 pak build gates it.
        for _problem in self.omit_version_problems():
            warnings.warn(_problem, UserWarning, stacklevel=2)
        seen: set[str] = set()
        for w in self.widgets:
            if w.local_id in seen:
                raise DashboardValidationError(
                    f"dashboard {self.name}: duplicate widget id {w.local_id}"
                )
            seen.add(w.local_id)
            if w.type not in _supported_types:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"unsupported type {w.type} (supported: {', '.join(_supported_types)})"
                )
            if w.type == "ResourceList" and not w.resource_kinds:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"ResourceList requires resource_kinds"
                )
            if w.column_preset is not None and w.column_preset not in _SUPPORTED_COLUMN_PRESETS:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"unsupported column_preset {w.column_preset!r} "
                    f"(supported: {', '.join(sorted(_SUPPORTED_COLUMN_PRESETS))})"
                )
            if w.column_preset is not None and w.type != "ResourceList":
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"column_preset is only supported on ResourceList widgets"
                )
            if w.type == "View":
                if not w.view_name:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: "
                        f"View requires 'view' (the view definition name)"
                    )
                # External view passthrough: a raw UUID that does not match any
                # bundled view is treated as an EXTERNAL reference (a platform-
                # or other-MP-provided view resolved at install time).  Only bare
                # names that fail to match are authoring mistakes.
                if (
                    w.view_name not in known_views
                    and not _UUID_RE.match(w.view_name)
                ):
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: "
                        f"unknown view '{w.view_name}'"
                    )
                # A view whose usage leaves out `dashboard` carries no
                # <Usage>dashboard</Usage>; what the product does with a View
                # widget on such a view is unverified, so it is an error.
                # ui.view_type caches the view's presentation type (LIST,
                # the only exported value, only ever beside a list view).
                ref_view = known_views.get(w.view_name)
                if (w.ui is not None and w.ui.view_type is not None and ref_view is not None
                        and getattr(ref_view, "data_type", "list") != "list"):
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: ui.view_type LIST "
                        f"names a {ref_view.data_type} view; product exports carry it only "
                        f"beside list views"
                    )
                ref_usage = getattr(known_views.get(w.view_name), "usage", None)
                if ref_usage is not None and "dashboard" not in ref_usage:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: view "
                        f"'{w.view_name}' has usage {list(ref_usage)!r}, which leaves "
                        f"out dashboard; add dashboard to the view's usage or drop "
                        f"usage to keep all four"
                    )
            if w.type == "Scoreboard" and w.scoreboard_config is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"Scoreboard requires at least one entry in 'metrics'"
                )
            if w.type == "MetricChart" and w.metric_chart_config is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"MetricChart requires at least one entry in 'metrics'"
                )
            if w.type == "TextDisplay" and w.text_display_config is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"TextDisplay requires 'text' or 'html' field"
                )
            if w.type == "HealthChart" and w.health_chart_config is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"HealthChart requires 'metric_key', 'adapter_kind', and 'resource_kind'"
                )
            if w.type == "ParetoAnalysis" and w.pareto_analysis_config is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"ParetoAnalysis requires 'metric_key', 'adapter_kind', and 'resource_kind'"
                )
            if w.type == "AlertVolume":
                if w.alert_volume_config is None:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: AlertVolume is missing its config"
                    )
                if w.self_provider and w.pin is None:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: "
                        f"AlertVolume with self_provider=true requires a 'pin' resource kind"
                    )
            if w.type == "View" and w.self_provider and w.pin is None:
                # Without a pin the renderer emits selfProvider:false and the
                # widget imports unbound ("Select the widget source...").
                # There is no "all objects" source for a View widget; see
                # knowledge/context/wire-formats/view_widget_all_objects_of_kind.md.
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"View with self_provider=true requires a 'pin' resource; "
                    f"without one the widget imports unbound. To list every "
                    f"object of a kind, pin to a helper custom group whose rule "
                    f"sets all_of_kind: true (pin adapter_kind: Container, "
                    f"resource_kind: <group type>, name: <group name>), see "
                    f"knowledge/context/wire-formats/view_widget_all_objects_of_kind.md"
                )
            if w.type == "ProblemAlertsList" and w.self_provider and w.pin is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"ProblemAlertsList with self_provider=true requires a 'pin' resource kind"
                )
            if w.type == "Heatmap":
                if w.heatmap_config is None or not w.heatmap_config.tabs:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: "
                        f"Heatmap requires at least one entry in 'configs'"
                    )
                for tab in w.heatmap_config.tabs:
                    if not tab.resource_kind:
                        raise DashboardValidationError(
                            f"dashboard {self.name}: widget {w.local_id}: "
                            f"Heatmap tab '{tab.name}' requires 'resource_kind'"
                        )
                    if not tab.color_by_key:
                        raise DashboardValidationError(
                            f"dashboard {self.name}: widget {w.local_id}: "
                            f"Heatmap tab '{tab.name}' requires 'color_by_key'"
                        )
            if w.type == "PropertyList" and (
                w.property_list_config is None or not w.property_list_config.properties
            ):
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: "
                    f"PropertyList requires at least one entry in 'properties'"
                )
        section_ids = {w.local_id for w in self.widgets if w.type == "Section"}
        for w in self.widgets:
            if w.type != "Section":
                continue
            if w.section_config is None:
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: Section is missing its config"
                )
            if (w.resource_kinds or w.view_name or w.pin is not None or w.self_provider
                    or w.scoreboard_config or w.metric_chart_config or w.heatmap_config
                    or w.property_list_config or w.view_details is not None
                    or w.navigations):
                raise DashboardValidationError(
                    f"dashboard {self.name}: widget {w.local_id}: a Section must not "
                    f"carry metrics, views, resource kinds, pins, self_provider, "
                    f"view_details, or navigations"
                )
            for mid in w.section_config.member_ids:
                if mid not in seen:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: Section member "
                        f"{mid!r} is not a widget on this dashboard"
                    )
                if mid in section_ids:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: Section member "
                        f"{mid!r} is itself a Section; Sections do not nest"
                    )
        for ix in self.interactions:
            if ix.from_local_id not in seen or ix.to_local_id not in seen:
                raise DashboardValidationError(
                    f"dashboard {self.name}: interaction references unknown widget"
                )
            if ix.from_local_id in section_ids or ix.to_local_id in section_ids:
                raise DashboardValidationError(
                    f"dashboard {self.name}: interaction {ix.from_local_id} -> "
                    f"{ix.to_local_id} references a Section; Sections carry no interactions"
                )
        # After the Section checks above: the Section-less variant must not
        # stack a collapsed Section's members on the widgets below it.
        _fallback_problems = self.section_fallback_problems()
        if _fallback_problems:
            raise DashboardValidationError(
                f"dashboard {self.name}: " + "; ".join(_fallback_problems))
        # Self-targeting navigation is allowed (the product allows it), but
        # a widget cannot name itself as a receiver on its own dashboard.
        for w in self.widgets:
            for nav in w.navigations:
                if nav.dashboard == self.name and w.local_id in nav.widgets:
                    raise DashboardValidationError(
                        f"dashboard {self.name}: widget {w.local_id}: navigation to "
                        f"its own dashboard names the widget itself as a receiver; "
                        f"a widget cannot pass its selection to itself"
                    )


_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


def _rendered_box(w: "Widget") -> "tuple[int, int, int, int]":
    """``(x, y, w, h)`` of a widget as the renderer writes it: the coords go
    through ``render._clamp_gridster_floor`` itself (DEF-013: x and y to at
    least 1; w and h untouched, no right-edge clamp), so the Section
    fallback can never disagree with the wire when the clamp changes. A
    missing w or h counts as 1. Section coords are already 12 x 1 here (the
    loader stores them so, as the renderer writes them)."""
    from .render import _clamp_gridster_floor
    c = _clamp_gridster_floor(w.coords)
    return (int(c.get("x", 1)), int(c.get("y", 1)),
            max(1, int(c.get("w", 1))), max(1, int(c.get("h", 1))))


def _grid_rows(w: "Widget") -> "tuple[int, int]":
    """``(top row, height in rows)`` as rendered (``_rendered_box``)."""
    _x, y, _w, h = _rendered_box(w)
    return y, h


def _widgets_overlap(a: "Widget", b: "Widget") -> bool:
    """Whether two widgets overlap as rendered (``_rendered_box``)."""
    ax, ay, aw, ah = _rendered_box(a)
    bx, by, bw, bh = _rendered_box(b)
    return ay < by + bh and by < ay + ah and ax < bx + bw and bx < ax + aw


def apply_section_fallback(
    dashboards: Iterable["Dashboard"],
    target_version,
    sections: str = "auto",
    unknown_target: str = "ship",
) -> "tuple[list[Dashboard], list[str]]":
    """``(dashboards, notes)`` for an output whose lowest target is
    *target_version*: each dashboard that sets ``section_fallback: omit``
    and carries Sections is replaced by ``without_sections()`` when
    ``widget_versions.section_omission_reason`` says so, with one note per
    omission naming the dashboard, the count and the reason. A dashboard
    without the key is returned as it is, the same object; so is every
    dashboard when nothing is omitted. With ``sections="ship"`` a note is
    also returned for each dashboard that keeps Sections on a target below
    the Section floor. Arguments: ``section_omission_reason``.
    """
    from . import widget_versions as _wv
    out: List[Dashboard] = []
    notes: List[str] = []
    for d in dashboards:
        count = d.section_count
        reason = (_wv.section_omission_reason(target_version, d.section_fallback,
                                              sections, unknown_target)
                  if count else None)
        if reason is not None:
            out.append(d.without_sections())
            notes.append(_wv.section_omitted_note(d.name, count, reason))
            continue
        if (count and sections == "ship" and target_version is not None
                and _wv.parse_ops_version(target_version) < _wv.section_ship_floor()):
            notes.append(_wv.section_kept_below_floor_note(d.name, count, target_version))
        out.append(d)
    return out, notes


#: Longest dashboard name the VCF Operations dashboard editor will save
#: (UI error "The maximum length for this field is 50").  The content-import
#: API accepts longer names, so an over-length dashboard installs but no edit
#: to it can be saved until it is renamed.  Seen on devel 2026-10-12 on the
#: compliance Environment Overview; issue #198.  The 9-character framework
#: prefix "[VCF CF] " leaves 41 characters for the title.
DASHBOARD_NAME_MAX_LEN = 50


def dashboard_name_length_problem(name: str) -> Optional[str]:
    """Return a message when *name* exceeds ``DASHBOARD_NAME_MAX_LEN``, else None.

    ``Dashboard.validate`` raises it as an ERROR for a factory-prefixed name
    (the ``[VCF CF] `` prefix leaves a 41-character title budget, and no
    factory or factory-pak dashboard needs more) and emits it as a WARNING
    for any other name: third-party and ``content_naming: unprefixed``
    content keeps its upstream names, some of them longer.
    """
    if len(name) <= DASHBOARD_NAME_MAX_LEN:
        return None
    budget = ""
    if has_factory_prefix(name):
        budget = (
            f' With the "{FACTORY_PREFIX_LABEL}" prefix the title may be at most '
            f"{DASHBOARD_NAME_MAX_LEN - len(FACTORY_PREFIX)} characters."
        )
    return (
        f'dashboard name "{name}" is {len(name)} characters; the VCF Operations '
        f"dashboard editor caps the name at {DASHBOARD_NAME_MAX_LEN} and refuses to "
        f"save any edit until it is shortened (the import API still accepts it).{budget} "
        f"Shorten the name; renaming an installed dashboard ships a new one "
        f"beside the old (issue #198)."
    )


def parse_summary_for(value: str) -> tuple[str, str]:
    """Split ``"<AdapterKind>:<ResourceKind>"`` into its two tokens.

    Exactly two non-empty colon-separated tokens; the server-side pak
    installer silently skips anything else (``objectTypes.size() != 2``),
    so the loader fails loudly instead.
    """
    if not isinstance(value, str):
        raise ValueError(
            f"summary_for must be a string \"<AdapterKind>:<ResourceKind>\"; "
            f"got {type(value).__name__} {value!r}"
        )
    parts = value.split(":")
    if len(parts) != 2 or not all(p.strip() for p in parts):
        raise ValueError(
            f"summary_for must be exactly \"<AdapterKind>:<ResourceKind>\" "
            f"(two non-empty colon-separated tokens); got {value!r}"
        )
    return parts[0].strip(), parts[1].strip()


def normalize_summary_for(value) -> list[str]:
    """Normalize a YAML ``summary_for`` value to a list of ``"AK:RK"``.

    Accepts one string, a comma-separated string (the same shape the pak
    installer parses from ``dashboards.properties``), or a YAML list of
    strings. Every entry is parsed with :func:`parse_summary_for` and
    re-joined with the tokens stripped (the installer splits on ``:``
    without trimming, so inner whitespace would bind nothing, silently).
    Order is preserved; a kind listed twice in one dashboard is an error.
    """
    if isinstance(value, str):
        items = [v for v in value.split(",")]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(
            f"summary_for must be a string \"<AdapterKind>:<ResourceKind>\" (or a "
            f"comma-separated string / YAML list of them); got {type(value).__name__} {value!r}"
        )
    if not items:
        raise ValueError("summary_for must list at least one \"<AdapterKind>:<ResourceKind>\"")
    out: list[str] = []
    for item in items:
        ak, rk = parse_summary_for(item)
        key = f"{ak}:{rk}"
        if key in out:
            raise ValueError(f"summary_for lists {key!r} more than once")
        out.append(key)
    return out


def check_unique_summary_for(dashboards: Iterable["Dashboard"]) -> None:
    """Reject two dashboards claiming the same ``summary_for`` kind.

    The check is per kind, not per dashboard: a resource kind has one
    Summary tab. In a pak both lines would land in ``dashboards.properties``
    and the installer's directory order would pick the winner; in
    ``bind-summary`` the second plan would overwrite the first and orphan
    its template. Fail at load instead.
    """
    owners: dict[str, "Dashboard"] = {}
    for d in dashboards:
        for kind in d.summary_for or []:
            prior = owners.get(kind)
            if prior is not None:
                raise DashboardValidationError(
                    f"summary_for {kind!r} is claimed by both dashboard "
                    f"{prior.name!r} ({prior.source_path}) and {d.name!r} ({d.source_path}); "
                    f"a resource kind has one Summary tab"
                )
            owners[kind] = d


IdMinter = Callable[[Path], str]
ProvenanceFn = Callable[[Path], str]


def check_dashboard_navigations(
    dashboards: Iterable["Dashboard"],
    corpus: Optional[Iterable["Dashboard"]] = None,
    unloadable: Optional[Iterable[str]] = None,
) -> List[str]:
    """Resolve every ``navigations:`` target of ``dashboards`` against
    ``corpus`` and return one error string per bad reference (empty list =
    all clear).

    ``corpus`` is the set of dashboards a target name may resolve to (the
    factory passes every dashboard in the repo: ``content/dashboards/``
    plus ``third_party/*/dashboards/``); the ``dashboards`` themselves are
    always part of it, so self-targeting resolves. ``None`` means only
    ``dashboards``.

    Errors: a ``dashboard`` name that matches no dashboard, a name that
    matches two dashboards with different ids (the reference is
    ambiguous), a ``widgets`` entry that is not a non-Section widget on the
    target, and a ``dashboard_id`` that is the id of a dashboard in the
    corpus (the factory owns it, so it must be referenced by name, which is
    what keeps it under the bundle carry-or-fail rule). Any other
    ``dashboard_id`` is external by definition. The product itself
    tolerates dangling targets silently, which is exactly why the factory
    must not.

    ``unloadable`` names dashboard YAMLs the caller could not load; a
    "does not exist" error lists them, since the target may be one of them.
    """
    dashboards = list(dashboards)
    by_name: dict[str, list["Dashboard"]] = {}
    seen_ids: set[tuple[str, str]] = set()
    for d in list(corpus or []) + dashboards:
        key = (d.name, d.id)
        if key in seen_ids:
            continue
        seen_ids.add(key)
        by_name.setdefault(d.name, []).append(d)
    by_id = {
        (m.id or "").lower(): m
        for ms in by_name.values() for m in ms if m.id
    }
    skipped = sorted(set(unloadable or []))
    skipped_note = (
        f"; {len(skipped)} dashboard YAML(s) failed to load and were not searched: "
        f"{', '.join(skipped)}"
        if skipped else ""
    )
    errors: List[str] = []
    for d in dashboards:
        for w in d.widgets:
            for nav in w.navigations:
                if nav.dashboard_id:
                    owned = by_id.get(nav.dashboard_id.lower())
                    if owned is not None:
                        errors.append(
                            f"dashboard {d.name!r}: widget {w.local_id!r}: navigation "
                            f"dashboard_id {nav.dashboard_id} is the repo dashboard "
                            f"{owned.name!r}; use dashboard: \"{owned.name}\" instead "
                            f"(dashboard_id is only for dashboards the factory does not own)"
                        )
                    continue
                matches = by_name.get(nav.dashboard) or []
                if not matches:
                    errors.append(
                        f"dashboard {d.name!r}: widget {w.local_id!r}: navigation target "
                        f"dashboard {nav.dashboard!r} does not exist (no dashboard has "
                        f"that exact name; names are case- and prefix-sensitive)"
                        f"{skipped_note}"
                    )
                    continue
                if len({m.id for m in matches}) > 1:
                    errors.append(
                        f"dashboard {d.name!r}: widget {w.local_id!r}: navigation target "
                        f"dashboard {nav.dashboard!r} is ambiguous: "
                        f"{len(matches)} dashboards carry that name"
                    )
                    continue
                target = matches[0]
                receivers = {tw.local_id for tw in target.widgets if tw.type != "Section"}
                for lid in nav.widgets:
                    if lid not in receivers:
                        errors.append(
                            f"dashboard {d.name!r}: widget {w.local_id!r}: navigation to "
                            f"dashboard {nav.dashboard!r} names receiving widget {lid!r}, "
                            f"which is not a widget on that dashboard (its widget ids: "
                            f"{', '.join(sorted(receivers)) or 'none'})"
                        )
    return errors


def split_navigation_targets(dashboards: Iterable["Dashboard"]) -> "tuple[List[str], List[str]]":
    """Navigation targets that a set of dashboards does not carry itself.

    Returns ``(outside, external)``, each a list of human-readable lines:
    ``outside`` for every ``dashboard:`` target whose name is not one of
    ``dashboards`` (the import would ship a link to a dashboard it never
    creates), ``external`` for every ``dashboard_id`` target (external by
    definition: it must already exist on the target instance). Used by the
    bundle carry-or-fail rule and the dashboards CLI package / sync.
    """
    dashboards = list(dashboards)
    carried = {d.name for d in dashboards}
    outside: List[str] = []
    external: List[str] = []
    for d in dashboards:
        for w in d.widgets:
            for nav in w.navigations:
                if nav.dashboard_id:
                    label = f" ({nav.label})" if nav.label else ""
                    external.append(
                        f"dashboard {d.name!r} widget {w.local_id!r} navigates to external "
                        f"dashboard {nav.dashboard_id}{label}; it must already exist on "
                        f"the target instance"
                    )
                elif nav.dashboard not in carried:
                    outside.append(
                        f"dashboard {d.name!r} widget {w.local_id!r} navigates to "
                        f"{nav.dashboard!r}, which is not in this import"
                    )
    return outside, external


# AlertList ``relationship_mode`` names -> wire ints, in render order
# (parents, children, self). Order matches the existing default [-1, 0]
# and Heatmap's [1, -1, 0]. Source: the 9.0.2 widget editor
# (Ext.vcops.dashboard.widget.editor.AlertList), replayed live in
# knowledge/context/investigations/2026-10-26-alertlist-depth-semantics.md.
_ALERT_LIST_RELATIONSHIP_MODES = (("parents", 1), ("children", -1), ("self", 0))
_ALERT_LIST_DEPTH_MIN = 1
_ALERT_LIST_DEPTH_MAX = 10


def _parse_alert_list_relationship_mode(w: dict) -> List[int]:
    """Parse an AlertList ``relationship_mode`` into the wire int array.

    Accepts a single name or a list of names from ``self``, ``children``,
    ``parents``. Omitted means ``[-1, 0]`` (children plus self), the value
    the renderer always emitted before this option existed.
    """
    wid = w.get("id", "?")
    raw = w.get("relationship_mode")
    if raw is None:
        return [-1, 0]
    names = [raw] if isinstance(raw, str) else raw
    if not isinstance(names, list) or not names:
        raise DashboardValidationError(
            f"widget {wid!r}: AlertList relationship_mode must be one of "
            f"'self', 'children', 'parents' or a non-empty list of them, "
            f"got {raw!r}"
        )
    valid = dict(_ALERT_LIST_RELATIONSHIP_MODES)
    chosen = set()
    for n in names:
        key = n.strip().lower() if isinstance(n, str) else None
        if key not in valid:
            raise DashboardValidationError(
                f"widget {wid!r}: AlertList relationship_mode entry {n!r} "
                f"is not one of 'self', 'children', 'parents'"
            )
        if key in chosen:
            raise DashboardValidationError(
                f"widget {wid!r}: AlertList relationship_mode lists {key!r} twice"
            )
        chosen.add(key)
    if "self" in chosen and "parents" in chosen:
        raise DashboardValidationError(
            f"widget {wid!r}: AlertList relationship_mode cannot combine "
            f"'self' and 'parents' (the widget editor makes them mutually "
            f"exclusive); use [self, children], [parents, children], or one alone"
        )
    return [v for k, v in _ALERT_LIST_RELATIONSHIP_MODES if k in chosen]


def _alert_list_world_pin_warnings(w: dict) -> "list[str]":
    """What a ``pin_to_world`` AlertList overrides, ignores or leaves at a
    default that shows almost nothing. One sentence each; the pin itself
    still renders (selfProvider true, mode "resource", vSphere World).
    """
    wid = w.get("id", "?")
    head = f"widget {wid!r}: AlertList pin_to_world"
    out: list[str] = []
    mode = w.get("mode")
    if mode is not None and str(mode).strip() != "resource":
        out.append(
            f"{head} overrides the authored mode {mode!r}: the widget renders "
            f"mode 'resource' (it reads the pinned object only in that mode). "
            f"Remove `mode:` or write `mode: resource`."
        )
    if "self_provider" in w and w.get("self_provider") is False:
        out.append(
            f"{head} overrides the authored self_provider: false: the widget "
            f"renders selfProvider true (the product allows a pinned object "
            f"only on a self provider). Remove `self_provider:`."
        )
    if w.get("pin") is not None:
        out.append(
            f"{head} ignores the authored `pin:` block {w.get('pin')!r}: the "
            f"list is pinned to VMWARE / vSphere World and nothing else. "
            f"Remove `pin:`."
        )
    if w.get("depth") is None:
        out.append(
            f"{head} has no authored `depth`, so it renders depth 1: only "
            f"alerts on vSphere World and the objects directly under it are "
            f"listed, which is almost nothing. Author `depth` (5 reaches "
            f"VMs; 10 is the maximum)."
        )
    return out


def _parse_alert_list_depth(w: dict) -> int:
    """Parse an AlertList ``depth``; the server accepts only 1 to 10."""
    wid = w.get("id", "?")
    depth = w.get("depth", 1)
    # Strict: a YAML integer only. bool is an int subclass; strings and
    # floats ("5", 3.0) are rejected rather than coerced.
    if not isinstance(depth, int) or isinstance(depth, bool):
        raise DashboardValidationError(
            f"widget {wid!r}: AlertList depth must be an integer from "
            f"{_ALERT_LIST_DEPTH_MIN} to {_ALERT_LIST_DEPTH_MAX}, got {depth!r}"
        )
    if not _ALERT_LIST_DEPTH_MIN <= depth <= _ALERT_LIST_DEPTH_MAX:
        raise DashboardValidationError(
            f"widget {wid!r}: AlertList depth must be from "
            f"{_ALERT_LIST_DEPTH_MIN} to {_ALERT_LIST_DEPTH_MAX}, got {depth}. "
            f"The server rejects anything else ('depth should be between 1 "
            f"and 10') and the widget renders no list."
        )
    return depth


def _parse_navigations(w: dict) -> List["Navigation"]:
    """Parse one widget's optional ``navigations:`` list (shape only; name
    and receiving-widget resolution is ``check_dashboard_navigations``)."""
    wid = w.get("id", "?")
    raw = w.get("navigations")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DashboardValidationError(
            f"widget {wid!r}: navigations must be a list of targets; "
            f"got {type(raw).__name__} {raw!r}"
        )
    out: List[Navigation] = []
    for i, entry in enumerate(raw):
        where = f"widget {wid!r}: navigations[{i}]"
        if not isinstance(entry, dict):
            raise DashboardValidationError(
                f"{where} must be a mapping with 'dashboard' or 'dashboard_id'; got {entry!r}"
            )
        unknown = [k for k in entry if k not in _NAVIGATION_KEYS]
        if unknown:
            raise DashboardValidationError(
                f"{where}: unknown key(s) {', '.join(map(str, unknown))} "
                f"(allowed: {', '.join(_NAVIGATION_KEYS)})"
            )
        has_name = "dashboard" in entry
        has_id = "dashboard_id" in entry
        if has_name == has_id:
            raise DashboardValidationError(
                f"{where}: set exactly one of 'dashboard' (target name, the convention) "
                f"or 'dashboard_id' (raw UUID, for dashboards the factory does not own)"
            )
        name = ""
        dash_id = ""
        if has_name:
            name_raw = entry["dashboard"]
            if not isinstance(name_raw, str) or not name_raw.strip():
                raise DashboardValidationError(
                    f"{where}: dashboard must be a non-empty string (the target's exact name)"
                )
            name = name_raw.strip()
        else:
            id_raw = entry["dashboard_id"]
            dash_id = str(id_raw).strip().lower() if isinstance(id_raw, str) else ""
            if not _UUID_RE.match(dash_id):
                raise DashboardValidationError(
                    f"{where}: dashboard_id must be a dashboard UUID; got {id_raw!r}"
                )
            if "widgets" in entry:
                raise DashboardValidationError(
                    f"{where}: widgets is not allowed on a dashboard_id entry: the factory "
                    f"cannot know a foreign dashboard's widget ids. Drop widgets, or target "
                    f"a factory dashboard by name with 'dashboard:'"
                )
        widgets_raw = entry.get("widgets")
        targets: List[str] = []
        if widgets_raw is not None:
            if not isinstance(widgets_raw, list) or not all(
                isinstance(x, str) and x.strip() for x in widgets_raw
            ):
                raise DashboardValidationError(
                    f"{where}: widgets must be a list of the target dashboard's widget "
                    f"ids; got {widgets_raw!r}"
                )
            for x in widgets_raw:
                x = x.strip()
                if x in targets:
                    raise DashboardValidationError(f"{where}: widgets lists {x!r} more than once")
                targets.append(x)
        label_raw = entry.get("label")
        if label_raw is not None and not isinstance(label_raw, str):
            raise DashboardValidationError(
                f"{where}: label must be a string (documentation only); got {label_raw!r}"
            )
        widget_ids: List[str] = []
        if "widget_ids" in entry:
            if not has_id:
                raise DashboardValidationError(
                    f"{where}: widget_ids (raw widget UUIDs) is only for a dashboard_id target; "
                    f"a named target takes widgets (local ids)"
                )
            raw_ids = entry["widget_ids"]
            if not isinstance(raw_ids, list) or not all(
                isinstance(x, str) and _UUID_RE.match(x.strip().lower()) for x in raw_ids
            ):
                raise DashboardValidationError(f"{where}: widget_ids must be a list of widget UUIDs; got {raw_ids!r}")
            widget_ids = [x.strip().lower() for x in raw_ids]
            if len(set(widget_ids)) != len(widget_ids):
                raise DashboardValidationError(f"{where}: widget_ids lists a widget twice")
        out.append(Navigation(
            dashboard=name,
            dashboard_id=dash_id,
            widgets=targets,
            label=(label_raw or "").strip(),
            widget_ids=widget_ids,
        ))
    return out


def _resolve_id(path: Path, data: dict, on_missing_id: Optional[IdMinter]) -> str:
    """The object's ``id`` from ``data``, validated as a uuid4.

    A missing ``id`` is handed to ``on_missing_id`` (the factory mints one
    into the file and returns it); with no callback it is an error, because
    this module never writes to its input.
    """
    obj_id = str(data.get("id", "") or "").strip().lower()
    source = "id"
    if not obj_id:
        if on_missing_id is None:
            raise DashboardValidationError(
                f"{path}: missing id (a uuid4); pass on_missing_id= to mint one"
            )
        # The callback's return gets the same normalize-and-validate path as
        # a YAML id: whatever it hands back lands in ViewDef.id / Dashboard.id
        # and is emitted on the wire, so a malformed value is an error here,
        # not a blank object downstream.
        obj_id = str(on_missing_id(path) or "").strip().lower()
        source = f"on_missing_id ({getattr(on_missing_id, '__name__', on_missing_id)!s})"
    if not _UUID_RE.match(obj_id):
        raise DashboardValidationError(
            f"{path}: {source} gave '{obj_id}', which is not a valid uuid4"
        )
    return obj_id


def _provenance(path: Path, provenance_of: Optional[ProvenanceFn]) -> str:
    return provenance_of(path) if provenance_of is not None else ""


def _summary_row_from_mapping(raw: dict) -> SummaryRow:
    return SummaryRow(
        display_name=str(raw.get("display_name", "Summary")).strip(),
        aggregation=str(raw.get("aggregation", "SUM")).strip().upper(),
        column_indexes=raw.get("columns"),
    )


def _load_summary_rows(path: Path, raw) -> List[SummaryRow]:
    """Parse YAML ``summary:`` (``true``, one mapping, or a list of
    mappings) into summary rows in authored order. See SummaryRow."""
    if raw is None or raw is False:
        return []
    if raw is True:
        return [SummaryRow()]
    if isinstance(raw, dict):
        return [_summary_row_from_mapping(raw)]
    if isinstance(raw, list):
        if not raw:
            raise DashboardValidationError(
                f"{path}: summary must not be an empty list; omit it for no summary row"
            )
        rows = []
        for i, entry in enumerate(raw):
            if not isinstance(entry, dict):
                raise DashboardValidationError(
                    f"{path}: summary[{i}] must be a mapping with display_name, "
                    f"aggregation and columns; got {type(entry).__name__} {entry!r}"
                )
            rows.append(_summary_row_from_mapping(entry))
        return rows
    raise DashboardValidationError(
        f"{path}: summary must be true, a mapping, or a list of mappings; "
        f"got {type(raw).__name__} {raw!r}"
    )


def _opt_bool(raw: dict, key: str, ctx: str) -> Optional[bool]:
    """``raw[key]`` as a bool, or None when absent. A quoted "true" is a
    load error, never coerced (same posture as subject_filter.business_hours)."""
    v = raw.get(key)
    if v is None:
        return None
    if not isinstance(v, bool):
        raise DashboardValidationError(
            f"{ctx}: {key} must be a bool (unquoted true/false), got "
            f"{type(v).__name__} {v!r}"
        )
    return v


def _opt_int(raw: dict, key: str, ctx: str) -> Optional[int]:
    v = raw.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int):
        raise DashboardValidationError(
            f"{ctx}: {key} must be an integer, got {type(v).__name__} {v!r}"
        )
    return v


def _opt_upper(raw: dict, key: str, ctx: str) -> Optional[str]:
    v = raw.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise DashboardValidationError(
            f"{ctx}: {key} must be a string, got {type(v).__name__} {v!r}"
        )
    return v.strip().upper()


def _opt_str_list(raw: dict, key: str, ctx: str) -> Optional[List[str]]:
    v = raw.get(key)
    if v is None:
        return None
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise DashboardValidationError(
            f"{ctx}: {key} must be a list of strings, got {v!r}"
        )
    return [x.strip() for x in v]


def load_view(
    path: Path,
    enforce_framework_prefix: bool = True,
    embedded_in_dashboard: bool = False,
    on_missing_id: Optional[IdMinter] = None,
    provenance_of: Optional[ProvenanceFn] = None,
) -> ViewDef:
    try:
        data = _strict_load(path.read_text()) or {}
    except yaml.constructor.ConstructorError as exc:
        raise DashboardValidationError(
            f"{path}: {exc}"
        ) from exc
    view_id = _resolve_id(path, data, on_missing_id)
    def _load_column(c: dict) -> "ViewColumn":
        transform_raw = c.get("transformation")
        transform_expr = c.get("transform_expression")
        # Convenience: if transform_expression is set but transformation isn't,
        # auto-set transformation to TRANSFORM_EXPRESSION.
        if transform_expr and not transform_raw:
            transform_raw = "TRANSFORM_EXPRESSION"
        transformation = str(transform_raw).strip().upper() if transform_raw else None

        percentile_raw = c.get("percentile")
        percentile = int(percentile_raw) if percentile_raw is not None else None

        def _maybe_float(v):
            """Return float if numeric string/number, else return as-is string."""
            if v is None:
                return None
            if isinstance(v, (int, float)):
                return float(v)
            s = str(v).strip()
            try:
                return float(s)
            except ValueError:
                return s  # string-match bound (e.g. "Powered Off")

        def _text_bound(key):
            """A bound on a string attribute column: VCF Ops matches it as
            text, so it is the exact string written (``"0"`` stays ``0``,
            never ``0.0``). An unquoted YAML number or bool there would be
            respelled, so it is an error. The message never echoes the
            parsed value: YAML has already rewritten the author's text
            (``Off`` is False, ``010`` is 8), so a spelling built from it
            would be a different match string."""
            v = c.get(key)
            if v is None or isinstance(v, str):
                return v
            what = ("a boolean (YAML reads unquoted yes/no/on/off/true/false that way)"
                    if isinstance(v, bool) else "a number")
            raise DashboardValidationError(
                f"{bound_ctx}: {key} is unquoted and YAML read it as {what}; on a string "
                f"attribute column (is_string_attribute: true) a bound is the exact text "
                f"VCF Ops matches, so put the exact text in quotes (e.g. {key}: \"...\")"
            )

        bound_ctx = f"{path}: view column {c.get('display_name') or c.get('attribute')!r}"
        is_string_attr = _opt_bool(c, "is_string_attribute", bound_ctx) or False
        if is_string_attr:
            yellow = _text_bound("yellow_bound")
            orange = _text_bound("orange_bound")
            red = _text_bound("red_bound")
        else:
            yellow = _maybe_float(c.get("yellow_bound"))
            orange = _maybe_float(c.get("orange_bound"))
            red = _maybe_float(c.get("red_bound")) if c.get("red_bound") is not None else None
            # For string red_bound, _maybe_float returns the string itself
            if "red_bound" in c and isinstance(c["red_bound"], str):
                red = c["red_bound"].strip()

        ascending_raw = c.get("ascending_range")
        ascending = bool(ascending_raw) if ascending_raw is not None else None

        mtrw_raw = c.get("metric_to_relate_with")
        lmtrw_raw = c.get("localized_metric_to_relate_with")
        otrw_raw = c.get("operator_to_relate_with")
        metric_to_relate_with = str(mtrw_raw).strip() if mtrw_raw else None
        localized_metric_to_relate_with = str(lmtrw_raw).strip() if lmtrw_raw else None
        operator_to_relate_with = str(otrw_raw).strip().upper() if otrw_raw else None

        # Instanced-group column: `attribute` is loader-synthesized, not
        # author-supplied. See InstancedGroupSpec docstring for the wire
        # format this mirrors.
        ig_raw = c.get("instanced_group")
        instanced_group: Optional[InstancedGroupSpec] = None
        attribute_raw = c.get("attribute")
        # Time-segment column: `attribute` is the literal "Interval
        # Breakdown", synthesized here. See TimeSegmentSpec.
        ts_raw = c.get("time_segment")
        time_segment: Optional[TimeSegmentSpec] = None
        if ts_raw is not None:
            if not isinstance(ts_raw, dict):
                raise DashboardValidationError(
                    "view column: time_segment must be a mapping "
                    f"(breakdown_by, starting_on_unit, starting_on_count), got {ts_raw!r}."
                )
            if attribute_raw:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: time_segment columns must "
                    "not also set `attribute`; the attributeKey is always the literal "
                    "'Interval Breakdown' and is synthesized by the loader."
                )
            if ig_raw is not None:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: time_segment and "
                    "instanced_group are mutually exclusive."
                )
            bb = str(ts_raw.get("breakdown_by", "") or "").strip().upper()
            if not bb:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: time_segment.breakdown_by "
                    "is required (e.g. MONTHS)."
                )
            sou = str(ts_raw.get("starting_on_unit", "WEEKS") or "WEEKS").strip().upper()
            soc_raw = ts_raw.get("starting_on_count", 1)
            if isinstance(soc_raw, bool) or not isinstance(soc_raw, int):
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: time_segment.starting_on_count "
                    f"must be an integer; got {soc_raw!r}"
                )
            time_segment = TimeSegmentSpec(
                breakdown_by=bb, starting_on_unit=sou, starting_on_count=soc_raw,
            )
            attribute_raw = "Interval Breakdown"
        if ig_raw is not None:
            if not isinstance(ig_raw, dict):
                raise DashboardValidationError(
                    "view column: instanced_group must be a mapping "
                    f"(name, prefix, suffix, sample_instance, ...), got {ig_raw!r}."
                )
            if attribute_raw:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: instanced_group columns "
                    "must not also set `attribute`, the attributeKey is synthesized "
                    "by the loader (driver -> 'Instance Name'; member -> "
                    "'{prefix}:{sample_instance}|{suffix}'). Setting `attribute` "
                    "here would hardcode a single instance and defeat the "
                    "one-row-per-instance expansion. Use `prefix`/`suffix`/"
                    "`sample_instance` on the instanced_group block instead."
                )
            ig_name = str(ig_raw.get("name", "") or "").strip()
            if not ig_name:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: instanced_group.name is required."
                )
            ig_prefix = ig_raw.get("prefix")
            ig_suffix = ig_raw.get("suffix")
            ig_prefix = str(ig_prefix).strip() if ig_prefix else None
            ig_suffix = str(ig_suffix).strip() if ig_suffix else None
            if bool(ig_prefix) != bool(ig_suffix):
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: instanced_group.prefix and "
                    "instanced_group.suffix must both be set (member column) or both "
                    "unset (driver column)."
                )
            ig_sample = ig_raw.get("sample_instance")
            ig_sample = str(ig_sample).strip() if ig_sample else None
            instanced_group = InstancedGroupSpec(
                name=ig_name,
                prefix=ig_prefix,
                suffix=ig_suffix,
                sample_instance=ig_sample,
                show_instance_name=bool(ig_raw.get("show_instance_name", True)),
                keep_instance_summary=bool(ig_raw.get("keep_instance_summary", False)),
            )
            if instanced_group.is_driver:
                attribute = "Instance Name"
            else:
                if not instanced_group.sample_instance:
                    raise DashboardValidationError(
                        f"view column {c.get('display_name')!r}: instanced_group member "
                        "columns require sample_instance (a representative instance name "
                        "embedded in the synthesized attributeKey; see InstancedGroupSpec "
                        "docstring, the factory does not guess this value)."
                    )
                attribute = f"{instanced_group.prefix}:{instanced_group.sample_instance}|{instanced_group.suffix}"
        else:
            attribute = str(attribute_raw or "").strip()

        col_subject: Optional[ViewSubject] = None
        col_subject_raw = c.get("subject")
        if col_subject_raw is not None:
            if not isinstance(col_subject_raw, dict):
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: subject must be a "
                    f"mapping {{adapter_kind, resource_kind}}, got {col_subject_raw!r}"
                )
            unknown = set(col_subject_raw) - {"adapter_kind", "resource_kind"}
            if unknown:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: subject has unknown "
                    f"key(s) {sorted(unknown)}"
                )
            cs_ak = str(col_subject_raw.get("adapter_kind", "") or "").strip()
            cs_rk = str(col_subject_raw.get("resource_kind", "") or "").strip()
            if not cs_ak or not cs_rk:
                raise DashboardValidationError(
                    f"view column {c.get('display_name')!r}: subject requires both "
                    f"adapter_kind and resource_kind"
                )
            col_subject = ViewSubject(adapter_kind=cs_ak, resource_kind=cs_rk)

        sort_raw = c.get("sort")
        if sort_raw is not None and not isinstance(sort_raw, str):
            raise DashboardValidationError(
                f"view column {c.get('display_name')!r}: sort must be 'asc' or "
                f"'desc'; got {type(sort_raw).__name__} {sort_raw!r}"
            )
        col_sort = sort_raw.strip().lower() if sort_raw is not None else None

        col_ctx = f"{path}: view column {c.get('display_name') or attribute!r}"
        omit_raw = c.get("omit")
        if omit_raw is None:
            col_omit: List[str] = []
        elif isinstance(omit_raw, list) and all(isinstance(x, str) for x in omit_raw):
            col_omit = [x.strip() for x in omit_raw]
        else:
            raise DashboardValidationError(
                f"{col_ctx}: omit must be a list of field names, got {omit_raw!r}"
            )
        localized_raw = c.get("localized_name")
        if localized_raw is not None and not isinstance(localized_raw, str):
            raise DashboardValidationError(
                f"{col_ctx}: localized_name must be a string, got {localized_raw!r}"
            )

        return ViewColumn(
            attribute=attribute,
            display_name=str(c.get("display_name", "") or "").strip(),
            unit=str(c.get("unit", "") or "").strip(),
            transformation=transformation,
            percentile=percentile,
            transform_expression=str(transform_expr).strip() if transform_expr else None,
            metric_to_relate_with=metric_to_relate_with,
            localized_metric_to_relate_with=localized_metric_to_relate_with,
            operator_to_relate_with=operator_to_relate_with,
            yellow_bound=yellow,
            orange_bound=orange,
            red_bound=red,
            ascending_range=ascending,
            is_property=bool(c.get("is_property", False)),
            is_string_attribute=is_string_attr,
            instanced_group=instanced_group,
            time_segment=time_segment,
            subject=col_subject,
            sort=col_sort,
            roll_up_type=_opt_upper(c, "roll_up_type", col_ctx),
            roll_up_count=_opt_int(c, "roll_up_count", col_ctx),
            roll_up_unit=_opt_upper(c, "roll_up_unit", col_ctx),
            use_symptom_thresholds=_opt_bool(c, "use_symptom_thresholds", col_ctx),
            add_timestamp_as_column=_opt_bool(c, "add_timestamp_as_column", col_ctx),
            show_relative_timestamp=_opt_bool(c, "show_relative_timestamp", col_ctx),
            omit=col_omit,
            localized_attribute_name=localized_raw.strip() if localized_raw else None,
        )

    cols = [_load_column(c) for c in (data.get("columns") or [])]
    for c in cols:
        if c.localized_attribute_name is not None:
            raise DashboardValidationError(
                f"{path}: column {c.display_name!r}: localized_name is only valid on "
                f"additional_columns entries"
            )
    addl_raw = data.get("additional_columns")
    if addl_raw is not None and (not isinstance(addl_raw, list) or not addl_raw
                                 or not all(isinstance(x, dict) for x in addl_raw)):
        raise DashboardValidationError(
            f"{path}: additional_columns must be a non-empty list of column mappings"
        )
    additional_columns = [_load_column(c) for c in (addl_raw or [])]
    subj = data.get("subject") or {}
    if not isinstance(subj, dict):
        raise DashboardValidationError(f"{path}: subject must be a mapping")

    # subjects: N (adapter_kind, resource_kind) pairs, one SubjectType pair
    # each, in authored order. Mutually exclusive with the scalar
    # subject.adapter_kind / subject.resource_kind (subject.filter may
    # still accompany it; the filter applies to every SubjectType).
    subjects_raw = data.get("subjects")
    view_subjects: List[ViewSubject] = []
    if subjects_raw is not None:
        if not isinstance(subjects_raw, list) or not subjects_raw:
            raise DashboardValidationError(
                f"{path}: subjects must be a non-empty list of "
                f"{{adapter_kind, resource_kind}} mappings"
            )
        if subj.get("adapter_kind") or subj.get("resource_kind"):
            raise DashboardValidationError(
                f"{path}: subjects and subject.adapter_kind/resource_kind are mutually "
                f"exclusive; declare the kinds in one place"
            )
        for entry in subjects_raw:
            if not isinstance(entry, dict):
                raise DashboardValidationError(
                    f"{path}: subjects entry must be a mapping, got {entry!r}"
                )
            unknown = set(entry) - {"adapter_kind", "resource_kind", "types"}
            if unknown:
                raise DashboardValidationError(
                    f"{path}: subjects entry has unknown key(s) {sorted(unknown)}"
                )
            view_subjects.append(ViewSubject(
                adapter_kind=str(entry.get("adapter_kind", "") or "").strip(),
                resource_kind=str(entry.get("resource_kind", "") or "").strip(),
                types=_opt_str_list(entry, "types", f"{path}: subjects entry"),
            ))
    if view_subjects:
        subject_adapter_kind = view_subjects[0].adapter_kind
        subject_resource_kind = view_subjects[0].resource_kind
    else:
        subject_adapter_kind = str(subj.get("adapter_kind", "")).strip()
        subject_resource_kind = str(subj.get("resource_kind", "")).strip()

    def _load_filter_condition(raw: dict) -> "SubjectFilterCondition":
        if not isinstance(raw, dict):
            raise DashboardValidationError(
                f"{path}: subject.filter condition must be a mapping, got {raw!r}"
            )

        # Coerce-before-validate ordering bug (Codex P2, PR #47): the loader
        # must NOT type-coerce a field into a value that happens to already
        # be valid before SubjectFilterCondition.validate() gets a chance to
        # reject the wrong type. `bool(raw["business_hours"])` was the
        # concrete instance, bool() of ANY truthy value (including the
        # string "false") is True, so a quoted `business_hours: "false"`
        # silently became `True` instead of failing validation, and the
        # renderer emitted `"businessHours":true`. Fixed by passing raw
        # values straight through (preserving their original type) and
        # letting `validate()` do the sole type check.
        #
        # For the string-typed fields (filter_type/metric_key/condition/
        # transform) the same failure *shape* (str(x) coincidentally
        # equalling a valid enum token) cannot happen for any YAML-typed
        # value, but a non-str input was still being silently stringified
        # here rather than reported with a clear type error, fixed the
        # same way: reject non-str values at load time instead of masking
        # them via str().
        def _str_field(key: str, upper: bool = False) -> str:
            v = raw.get(key)
            if v is None:
                return ""
            if not isinstance(v, str):
                raise DashboardValidationError(
                    f"{path}: subject.filter.{key} must be a string; got "
                    f"{type(v).__name__} ({v!r})"
                )
            v = v.strip()
            return v.upper() if upper else v

        transform = None
        if "transform" in raw and raw.get("transform") is not None:
            transform = _str_field("transform", upper=True) or None

        business_hours = None
        if "business_hours" in raw and raw.get("business_hours") is not None:
            business_hours = raw["business_hours"]  # type preserved; validate() rejects non-bool

        return SubjectFilterCondition(
            filter_type=_str_field("filter_type"),
            metric_key=_str_field("metric_key"),
            condition=_str_field("condition", upper=True),
            value=raw.get("value"),
            transform=transform,
            business_hours=business_hours,
            # type preserved; validate() rejects non-bool
            string_metric=raw.get("string_metric"),
        )

    # subject.filter, flat list of condition mappings (single implicit AND
    # group) or a nested list-of-lists (explicit OR-of-AND groups), mirroring
    # the vendor JSON shape 1:1. See SubjectFilterCondition docstring.
    subject_filter: Optional[List[List["SubjectFilterCondition"]]] = None
    sf_raw = subj.get("filter")
    if sf_raw is not None:
        if not isinstance(sf_raw, list) or not sf_raw:
            raise DashboardValidationError(
                f"{path}: subject.filter must be a non-empty list"
            )
        if isinstance(sf_raw[0], list):
            # Explicit OR-of-AND groups.
            subject_filter = [
                [_load_filter_condition(c) for c in group]
                for group in sf_raw
            ]
        else:
            # Flat list -> single AND group.
            subject_filter = [[_load_filter_condition(c) for c in sf_raw]]

    summary = _load_summary_rows(path, data.get("summary"))

    # data_type and presentation, defaults depend on each other
    data_type = str(data.get("data_type", "list") or "list").strip().lower()
    # Derive default presentation from data_type when not explicitly set
    _default_presentation = {
        "list": "list",
        "distribution": "bar-chart",
        "trend": "line-chart",
    }
    presentation_raw = data.get("presentation")
    if presentation_raw is None:
        presentation = _default_presentation.get(data_type, "list")
    else:
        presentation = str(presentation_raw).strip().lower()

    # Buckets config for distribution views
    buckets = None
    buckets_raw = data.get("buckets")
    if buckets_raw is not None:
        if isinstance(buckets_raw, dict):
            b_ctx = f"{path}: buckets"
            ranges_raw = buckets_raw.get("ranges")
            ranges: List[BucketRange] = []
            if ranges_raw is not None:
                if not isinstance(ranges_raw, list) or not ranges_raw:
                    raise DashboardValidationError(
                        f"{b_ctx}.ranges must be a non-empty list of "
                        f"{{start, end, color}} mappings"
                    )
                for i, r in enumerate(ranges_raw):
                    if not isinstance(r, dict) or set(r) - {"start", "end", "color"}:
                        raise DashboardValidationError(
                            f"{b_ctx}.ranges[{i}] must be a mapping of start, end and "
                            f"optional color; got {r!r}"
                        )
                    for k in ("start", "end"):
                        if isinstance(r.get(k), bool) or not isinstance(r.get(k), (int, float)):
                            raise DashboardValidationError(
                                f"{b_ctx}.ranges[{i}].{k} must be a number, got {r.get(k)!r}"
                            )
                    color = r.get("color")
                    if color is not None and not isinstance(color, str):
                        raise DashboardValidationError(
                            f"{b_ctx}.ranges[{i}].color must be a quoted RRGGBB string, "
                            f"got {color!r}"
                        )
                    ranges.append(BucketRange(start=r["start"], end=r["end"], color=color))
            buckets = BucketsConfig(
                count=int(buckets_raw.get("count", 10)),
                min_value=float(buckets_raw.get("min_value", 0.0)),
                max_value=float(buckets_raw.get("max_value", 100.0)),
                is_dynamic=bool(buckets_raw.get("dynamic", False)),
                calc_function=str(buckets_raw.get("calc_function", "DISCRETE")).strip().upper(),
                count_set="count" in buckets_raw,
                calc_function_set="calc_function" in buckets_raw,
                ranges=ranges,
                is_sum=_opt_bool(buckets_raw, "is_sum", b_ctx),
            )
    elif data_type == "distribution":
        # Apply sensible defaults when distribution view has no explicit buckets
        buckets = BucketsConfig()

    # Trend-view fields
    forecast_days = int(data.get("forecast_days", 0) or 0)
    transformations_raw = data.get("transformations")
    transformations = None
    if transformations_raw is not None:
        transformations = [str(t).strip().upper() for t in (transformations_raw or [])]

    # View-level time window (time-interval-selector)
    time_window = None
    tw_raw = data.get("time_window")
    if tw_raw is not None and isinstance(tw_raw, dict):
        tw_unit = str(tw_raw.get("unit", "")).strip().upper()
        tw_count = int(tw_raw.get("count", 0))
        tw_adv = bool(tw_raw.get("advanced_time_mode", False))
        tw_start_raw = tw_raw.get("start_period")
        tw_end_raw = tw_raw.get("end_period")
        tw_start = str(tw_start_raw).strip().upper() if tw_start_raw else None
        tw_end = str(tw_end_raw).strip().upper() if tw_end_raw else None
        time_window = ViewTimeWindow(
            unit=tw_unit,
            count=tw_count,
            advanced_time_mode=tw_adv,
            start_period=tw_start,
            end_period=tw_end,
        )

    released_raw = data.get("released", False)
    released = bool(released_raw) if isinstance(released_raw, bool) else False
    version = str(data.get("version", "1.0.0") or "1.0.0").strip() or "1.0.0"

    # customgroup: str | list[str], names of custom groups this view is scoped to.
    cg_raw = data.get("customgroup")
    if cg_raw is None:
        view_customgroups: List[str] = []
    elif isinstance(cg_raw, str):
        view_customgroups = [cg_raw.strip()] if cg_raw.strip() else []
    elif isinstance(cg_raw, list):
        view_customgroups = [str(x).strip() for x in cg_raw if str(x).strip()]
    else:
        view_customgroups = []

    hide_object_name_raw = data.get("hide_object_name", False)
    if not isinstance(hide_object_name_raw, bool):
        raise DashboardValidationError(
            f"{path}: hide_object_name must be a bool (unquoted true/false in "
            f"YAML); got {type(hide_object_name_raw).__name__} "
            f"{hide_object_name_raw!r}"
        )

    ctx = str(path)
    group_by: Optional[ViewSubject] = None
    gb_raw = data.get("group_by")
    if gb_raw is not None:
        if not isinstance(gb_raw, dict) or set(gb_raw) - {"adapter_kind", "resource_kind"}:
            raise DashboardValidationError(
                f"{path}: group_by must be a mapping {{adapter_kind, resource_kind}}, "
                f"got {gb_raw!r}"
            )
        group_by = ViewSubject(
            adapter_kind=str(gb_raw.get("adapter_kind", "") or "").strip(),
            resource_kind=str(gb_raw.get("resource_kind", "") or "").strip(),
        )
    color_raw = data.get("distribution_color")
    if color_raw is not None and not isinstance(color_raw, str):
        raise DashboardValidationError(
            f"{path}: distribution_color must be a quoted RRGGBB string, got {color_raw!r}"
        )

    v = ViewDef(
        id=view_id,
        name=str(data.get("name", "")).strip(),
        description=str(data.get("description", "") or "").strip(),
        adapter_kind=subject_adapter_kind,
        resource_kind=subject_resource_kind,
        columns=cols,
        source_path=path,
        subject_filter=subject_filter,
        subjects=view_subjects,
        summary=summary,
        data_type=data_type,
        presentation=presentation,
        buckets=buckets,
        forecast_days=forecast_days,
        transformations=transformations,
        time_window=time_window,
        hide_object_name=hide_object_name_raw,
        released=released,
        version=version,
        customgroups=view_customgroups,
        provenance=_provenance(path, provenance_of),
        subject_types=_opt_str_list(subj, "types", f"{ctx}: subject"),
        usage=_opt_str_list(data, "usage", ctx),
        group_by=group_by,
        page_size=_opt_int(data, "page_size", ctx),
        top_n=_opt_int(data, "top_n", ctx),
        max_points_count=_opt_int(data, "max_points_count", ctx),
        include_resource_creation_time=_opt_bool(data, "include_resource_creation_time", ctx),
        distribution_color=color_raw.strip() if color_raw is not None else None,
        additional_columns=additional_columns,
        omit=_opt_str_list(data, "omit", ctx) or [],
    )
    try:
        v.validate(enforce_framework_prefix=enforce_framework_prefix, embedded_in_dashboard=embedded_in_dashboard)
    except DashboardValidationError as exc:
        # validate() names the view and field, not the file; say which file.
        msg = str(exc)
        if msg.startswith(f"{path}"):
            raise
        raise DashboardValidationError(f"{path}: {msg}") from exc
    return v


def _fid_err(wid, msg: str) -> DashboardValidationError:
    return DashboardValidationError(f"widget {wid!r}: {msg}")


def _opt_text(raw: dict, key: str, wid) -> Optional[str]:
    """An optional string field kept verbatim (no strip: titles and
    descriptions round-trip byte for byte)."""
    if key not in raw:
        return None
    v = raw[key]
    if not isinstance(v, str):
        raise _fid_err(wid, f"{key} must be a string; got {type(v).__name__} {v!r}")
    return v


def _parse_omit_list(raw, allowed, ctx: str) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise DashboardValidationError(f"{ctx}: omit must be a list of names; got {raw!r}")
    bad = [x for x in raw if x not in allowed]
    if bad:
        allowed_s = ", ".join(sorted(allowed)) if allowed else "nothing on this widget type"
        raise DashboardValidationError(
            f"{ctx}: omit {bad!r} is not supported here (allowed: {allowed_s})"
        )
    if len(set(raw)) != len(raw):
        raise DashboardValidationError(f"{ctx}: omit lists a name twice: {raw!r}")
    return list(raw)


def _parse_tag_filter(raw, wid, allow_null: bool = False) -> TagFilterSpec:
    """``tag_filter:`` -> TagFilterSpec. ``null`` is accepted only where a
    product export carries ``tagFilter: null`` beside a default the
    renderer would otherwise fill (``allow_null``)."""
    if raw is None:
        if not allow_null:
            raise _fid_err(wid, "tag_filter: null is not supported on this widget type")
        return TagFilterSpec(null_filter=True)
    if not isinstance(raw, dict):
        raise _fid_err(wid, f"tag_filter must be a mapping; got {raw!r}")
    stray = sorted(set(raw) - {"resource_kinds", "states", "statuses"})
    if stray:
        raise _fid_err(wid, f"tag_filter: unknown key(s) {stray}; allowed resource_kinds, states, statuses")
    kinds = []
    for rk in raw.get("resource_kinds") or []:
        if not isinstance(rk, dict) or not rk.get("adapter_kind") or not rk.get("resource_kind"):
            raise _fid_err(wid, f"tag_filter.resource_kinds entries need adapter_kind and resource_kind; got {rk!r}")
        kinds.append(WidgetResourceKindRef(str(rk["adapter_kind"]).strip(), str(rk["resource_kind"]).strip()))
    out = {}
    for key, vocab in (("states", _TAG_FILTER_STATES), ("statuses", _TAG_FILTER_STATUSES)):
        vals = raw.get(key) or []
        if not isinstance(vals, list):
            raise _fid_err(wid, f"tag_filter.{key} must be a list")
        vals = [str(v) for v in vals]
        bad = [v for v in vals if v not in vocab]
        if bad:
            raise _fid_err(
                wid, f"tag_filter.{key} {bad!r} not supported; only {sorted(vocab)} appear in "
                f"product exports"
            )
        out[key] = vals
    if not (kinds or out["states"] or out["statuses"]):
        raise _fid_err(wid, "tag_filter needs at least one of resource_kinds, states, statuses")
    return TagFilterSpec(resource_kinds=kinds, states=out["states"], statuses=out["statuses"])


def _parse_widget_ui(raw, widget_type: str, wid) -> Optional[WidgetUi]:
    """``ui:`` -> WidgetUi (UI persistence carried for fidelity)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _fid_err(wid, f"ui must be a mapping; got {raw!r}")
    allowed = {"states", "height", "state", "tab_id", "widget_id", "config_key", "legacy_xy",
               "custom_filter_mode"}
    if widget_type != "Section":
        allowed.add("empty_navigations")
    if widget_type == "View":
        allowed.add("view_type")
    if widget_type == "HealthChart":
        allowed.add("undefined")
    if widget_type == "ResourceRelationshipAdvanced":
        allowed |= {"blank_relationship_mode", "visual_theme_false"}
    if widget_type == "Scoreboard":
        allowed.add("gauge_switches")
    stray = sorted(set(raw) - allowed)
    if stray:
        raise _fid_err(wid, f"ui: {stray} not supported on {widget_type} (allowed: {sorted(allowed)})")
    ui = WidgetUi()
    prefixes = WIDGET_STATE_PREFIXES.get(widget_type, frozenset())
    for i, st in enumerate(raw.get("states") or []):
        if not isinstance(st, dict) or set(st) != {"key", "value"}:
            raise _fid_err(wid, f"ui.states[{i}] must be {{key, value}}; got {st!r}")
        key, value = st["key"], st["value"]
        if key not in prefixes:
            raise _fid_err(
                wid, f"ui.states[{i}].key {key!r} is not a {widget_type} state seen in product "
                f"exports (allowed: {sorted(prefixes) or 'none'}); the key is the prefix before "
                f"widget_<dashboard id>_<widget id>, which the renderer adds"
            )
        if not isinstance(value, str) or not _WIDGET_STATE_VALUE_RE.match(
            value.replace(WIDGET_STATE_SELF_TOKEN, "widget_self")
        ):
            raise _fid_err(
                wid, f"ui.states[{i}].value must be the URL-encoded ExtJS state string the "
                f"product writes (starts b%3A, s%3A, o%3A, n%3A or a%3A); got {value!r}"
            )
        ui.states.append((key, value))
    keys = [k for k, _ in ui.states]
    if len(set(keys)) != len(keys):
        raise _fid_err(wid, "ui.states lists a key twice")
    if "height" in raw:
        h = raw["height"]
        if isinstance(h, bool) or not isinstance(h, int) or h < 0:
            raise _fid_err(wid, f"ui.height must be an integer >= 0; got {h!r}")
        ui.height = h
    if "state" in raw:
        if raw["state"] != "":
            raise _fid_err(wid, "ui.state accepts only \"\" (the only value in product exports)")
        ui.state = ""
    for flag in ("tab_id", "widget_id", "config_key", "blank_relationship_mode", "visual_theme_false",
                 "gauge_switches", "empty_navigations"):
        if flag in raw:
            if raw[flag] is not True:
                raise _fid_err(wid, f"ui.{flag} accepts only true (omit it otherwise)")
            if flag != "gauge_switches":   # carried on ScoreboardConfig
                setattr(ui, flag, True)
    if "legacy_xy" in raw:
        xy = raw["legacy_xy"]
        if (not isinstance(xy, dict) or set(xy) != {"x", "y"}
                or not all(isinstance(xy[k], int) and not isinstance(xy[k], bool) for k in ("x", "y"))):
            raise _fid_err(wid, f"ui.legacy_xy must be {{x: <int>, y: <int>}}; got {xy!r}")
        ui.legacy_xy = (xy["x"], xy["y"])
    if "view_type" in raw:
        if raw["view_type"] != "LIST":
            raise _fid_err(wid, "ui.view_type accepts only LIST (the only value in product exports)")
        ui.view_type = "LIST"
    if "undefined" in raw:
        und = raw["undefined"]
        if not isinstance(und, list) or not all(
            isinstance(e, dict) and set(e) == {"id", "name"}
            and all(isinstance(e[k], str) for k in ("id", "name")) for e in und
        ):
            raise _fid_err(wid, f"ui.undefined must be a list of {{id, name}} strings; got {und!r}")
        ui.undefined = [dict(e) for e in und]
    if "custom_filter_mode" in raw:
        if raw["custom_filter_mode"] != "tagPicker":
            raise _fid_err(wid, "ui.custom_filter_mode accepts only tagPicker")
        if widget_type not in ("HealthChart", "ResourceRelationshipAdvanced", "AlertList"):
            raise _fid_err(wid, f"ui.custom_filter_mode is not seen on {widget_type} widgets")
        ui.custom_filter_mode = "tagPicker"
    return ui


def _parse_heatmap_custom_filter(raw, wid) -> list:
    groups = []
    if not isinstance(raw, list) or not raw:
        raise _fid_err(wid, "Heatmap custom_filter must be a non-empty list (or null)")
    for g in raw:
        if not isinstance(g, dict) or set(g) - {"adapter_kind", "resource_kind", "conditions"}:
            raise _fid_err(wid, f"custom_filter entry must be {{adapter_kind, resource_kind, conditions}}; got {g!r}")
        conds = []
        for c in g.get("conditions") or []:
            allowed = {"filter_type", "metric_key", "metric_name", "condition", "value",
                       "string_metric", "metric_unit"}
            if not isinstance(c, dict) or set(c) - allowed:
                raise _fid_err(wid, f"custom_filter condition keys must be within {sorted(allowed)}; got {c!r}")
            ft, cond = c.get("filter_type"), c.get("condition")
            if ft not in _HEATMAP_FILTER_TYPES:
                raise _fid_err(wid, f"custom_filter filter_type must be one of {sorted(_HEATMAP_FILTER_TYPES)}; got {ft!r}")
            if cond not in _HEATMAP_FILTER_CONDITIONS:
                raise _fid_err(wid, f"custom_filter condition must be one of {sorted(_HEATMAP_FILTER_CONDITIONS)}; got {cond!r}")
            if not c.get("metric_key") or "value" not in c or not isinstance(c.get("string_metric"), bool):
                raise _fid_err(wid, "custom_filter condition needs metric_key, value and string_metric (bool)")
            mu = c.get("metric_unit")
            if mu is not None and not isinstance(mu, str):
                raise _fid_err(wid, "custom_filter metric_unit must be a string or null")
            conds.append(HeatmapFilterCondition(
                filter_type=ft, metric_key=str(c["metric_key"]),
                metric_name=str(c.get("metric_name", c["metric_key"])), condition=cond,
                value=c["value"], string_metric=c["string_metric"], metric_unit=mu,
            ))
        if not conds or not g.get("adapter_kind") or not g.get("resource_kind"):
            raise _fid_err(wid, "custom_filter entry needs adapter_kind, resource_kind and conditions")
        groups.append(HeatmapFilterGroup(str(g["adapter_kind"]), str(g["resource_kind"]), conds))
    return groups


def widget_extra_metric_refs(w: "Widget") -> List[tuple]:
    """Metric keys a widget names outside its main metric surface, as
    ``(metric_key, adapter_kind, resource_kind, where)``: ParetoAnalysis
    ``additional_columns`` and Heatmap tab ``custom_filter`` conditions.
    Every dependency walker over loaded YAML that reads widget metric keys
    calls this (dep_walker, packaging.deps), so a super metric or a built-in
    key named only there is seen. The exception is the vcfcf_extractor
    enablement walk: its widgets come from reverse.py, which never fills
    these two fields, so it has nothing to read here."""
    out: List[tuple] = []
    pa = w.pareto_analysis_config
    if pa is not None:
        for col in pa.additional_columns:
            out.append((col.metric_key, col.adapter_kind, col.resource_kind,
                        f"additional column {col.label!r}"))
    hm = w.heatmap_config
    if hm is not None:
        for tab in hm.tabs:
            for g in tab.custom_filter or []:
                for c in g.conditions:
                    out.append((c.metric_key, g.adapter_kind, g.resource_kind,
                                f"Heatmap tab {tab.name!r} custom filter"))
    return out


def load_dashboard(
    path: Path,
    enforce_framework_prefix: bool = True,
    default_name_path: str = "VCF Content Factory",
    on_missing_id: Optional[IdMinter] = None,
    provenance_of: Optional[ProvenanceFn] = None,
) -> Dashboard:
    """Load one dashboard YAML. Every ``DashboardValidationError`` names the
    file; widget-level errors also name the dashboard (``<path>: dashboard
    '<name>': widget '<id>': ...``)."""
    try:
        return _load_dashboard(
            path, enforce_framework_prefix=enforce_framework_prefix,
            default_name_path=default_name_path, on_missing_id=on_missing_id,
            provenance_of=provenance_of,
        )
    except DashboardValidationError as exc:
        msg = str(exc)
        if msg.startswith(str(path)):
            raise
        name = ""
        try:
            name = str((_strict_load(Path(path).read_text()) or {}).get("name", "") or "").strip()
        except Exception:
            pass
        head = f"{path}: dashboard {name!r}: " if name and not msg.startswith("dashboard ") else f"{path}: "
        raise DashboardValidationError(head + msg) from exc


def _load_dashboard(
    path: Path,
    enforce_framework_prefix: bool = True,
    default_name_path: str = "VCF Content Factory",
    on_missing_id: Optional[IdMinter] = None,
    provenance_of: Optional[ProvenanceFn] = None,
) -> Dashboard:
    try:
        data = _strict_load(path.read_text()) or {}
    except yaml.constructor.ConstructorError as exc:
        raise DashboardValidationError(
            f"{path}: {exc}"
        ) from exc
    dash_id = _resolve_id(path, data, on_missing_id)
    widgets: List[Widget] = []
    for w in data.get("widgets", []) or []:
        rks = [
            WidgetResourceKindRef(
                adapter_kind=str(rk["adapter_kind"]).strip(),
                resource_kind=str(rk["resource_kind"]).strip(),
            )
            for rk in (w.get("resource_kinds") or [])
        ]
        pin_raw = w.get("pin")
        pin = None
        if pin_raw:
            pin_name_raw = pin_raw.get("name", "")
            if pin_name_raw is not None and not isinstance(pin_name_raw, str):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: pin.name must be a string (the "
                    f"container resource's display name); got {pin_name_raw!r}"
                )
            pin_ak = str(pin_raw["adapter_kind"]).strip()
            pin_rk = str(pin_raw["resource_kind"]).strip()
            pin_name = str(pin_name_raw or "").strip()
            if pin_name:
                # Local import: render.py owns the leaf-kind redirect table
                # and imports nothing from this module at import time, but
                # keep the dependency one-directional at module load.
                from .render import _VIEW_PIN_CONTAINER
                if (pin_ak, pin_rk) in _VIEW_PIN_CONTAINER:
                    raise DashboardValidationError(
                        f"widget {w.get('id', '?')!r}: pin.name is not supported on "
                        f"leaf kind {pin_ak}/{pin_rk}: pinning a single leaf resource by "
                        f"name is not live-verified (only world-singleton pins by display "
                        f"name are), see knowledge/context/wire-formats/"
                        f"dashboard_view_pin_resolution.md. Drop pin.name to pin the "
                        f"{_VIEW_PIN_CONTAINER[(pin_ak, pin_rk)][1]!r} container instead."
                    )
            pin = WidgetResourceKindRef(
                adapter_kind=pin_ak,
                resource_kind=pin_rk,
                name=pin_name,
            )
        widget_type = str(w["type"]).strip()
        _wid = w.get("id", "?")
        # pin.traversal_spec: the pinned resource's nested traversalSpecId
        # (default ""). Authored explicitly only; never inferred (see the
        # NOTE above render._resolve_view_pin).
        pin_traversal_spec = None
        if pin_raw and "traversal_spec" in pin_raw:
            pin_traversal_spec = pin_raw.get("traversal_spec")
            if not isinstance(pin_traversal_spec, str) or not pin_traversal_spec.strip():
                raise _fid_err(_wid, "pin.traversal_spec must be a non-empty string")
            if widget_type != "View" or not bool(w.get("self_provider", False)):
                raise _fid_err(
                    _wid, "pin.traversal_spec is only rendered on a self_provider View widget"
                )

        # Widget-level sort keys (issue #175). Only HealthChart has a sort
        # on the wire (sortByDir); a View widget carries none, its opening
        # sort lives on the view column. These keys were parsed nowhere and
        # silently dropped, so reject them instead.
        stray_sort = [
            k for k in ("sort_by_column", "sort_by_dir")
            if k in w and not (k == "sort_by_dir" and widget_type == "HealthChart")
        ]
        if stray_sort:
            raise DashboardValidationError(
                f"widget {w.get('id', '?')!r}: {', '.join(stray_sort)} is not supported "
                f"on {widget_type} widgets and would be silently dropped. A View "
                f"widget opens in its view's default sort: set `sort: asc` or "
                f"`sort: desc` on one column of the view YAML instead (see "
                f"knowledge/context/wire-formats/"
                f"dashboard_sort_color_default_summary_rows.md §#175)."
            )

        select_first_row_raw = w.get("select_first_row", True)
        if not isinstance(select_first_row_raw, bool):
            raise DashboardValidationError(
                f"widget '{w.get('id', '')}': select_first_row must be a bool "
                f"(unquoted true/false in YAML); got {type(select_first_row_raw).__name__} "
                f"{select_first_row_raw!r}"
            )
        cvi_raw = w.get("chart_view_items")
        chart_view_items: List[str] = []
        if cvi_raw is not None:
            if widget_type != "View":
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: chart_view_items is only valid on View widgets"
                )
            if not isinstance(cvi_raw, list) or not all(isinstance(x, str) and x.strip() for x in cvi_raw):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: chart_view_items must be a list of "
                    f"non-empty strings (e.g. [legend]); got {cvi_raw!r}"
                )
            chart_view_items = [x.strip() for x in cvi_raw]

        # --- Parse view_details (any widget) ---
        view_details_raw = w.get("view_details")
        if view_details_raw is not None:
            if not isinstance(view_details_raw, str):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: view_details must be a string; "
                    f"got {type(view_details_raw).__name__} {view_details_raw!r}"
                )
            view_details_raw = view_details_raw.strip()
            if view_details_raw and not view_details_raw.startswith(_VIEW_DETAILS_PREFIXES):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: view_details {view_details_raw!r} must "
                    f"start with one of {list(_VIEW_DETAILS_PREFIXES)} (absolute URL, or a "
                    f"relative Angular route such as "
                    f"/ui/operate/dashboards/dashboards;tabId=<uuid>); the product hands "
                    f"anything else to its router verbatim and it does not resolve. "
                    f"No placeholder expansion exists, links are static."
                )

        # --- Parse navigations (any non-Section widget; Section rejects
        # the key through _SECTION_FORBIDDEN_KEYS below) ---
        navigations = _parse_navigations(w) if widget_type != "Section" else []

        # --- Parse AlertVolume config ---
        alert_volume_config = None
        if widget_type == "AlertVolume":
            bad = [k for k in _ALERT_VOLUME_FORBIDDEN_KEYS if k in w]
            if bad:
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: AlertVolume does not support "
                    f"{', '.join(bad)}: the widget hard-codes a 7-day window and shows "
                    f"every criticality; its config is only title, refresh_content, "
                    f"refresh_interval, self_provider and pin"
                )
            rc_raw = w.get("refresh_content", False)
            if not isinstance(rc_raw, bool):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: refresh_content must be a bool; "
                    f"got {type(rc_raw).__name__} {rc_raw!r}"
                )
            alert_volume_config = AlertVolumeConfig(
                refresh_content=rc_raw,
                refresh_interval=int(w.get("refresh_interval", 300)),
            )

        # --- Parse Section config ---
        section_config = None
        if widget_type == "Section":
            bad = [k for k in _SECTION_FORBIDDEN_KEYS if k in w]
            if bad:
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: Section must not carry "
                    f"{', '.join(bad)} (a Section is a row header with no data)"
                )
            collapsed_raw = w.get("collapsed", False)
            if not isinstance(collapsed_raw, bool):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: collapsed must be a bool "
                    f"(unquoted true/false in YAML); got {type(collapsed_raw).__name__} "
                    f"{collapsed_raw!r}"
                )
            members_raw = w.get("widgets")
            if members_raw is not None and not isinstance(members_raw, list):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: Section widgets must be a list of widget ids"
                )
            section_config = SectionConfig(
                collapsed=collapsed_raw,
                member_ids=[str(m).strip() for m in (members_raw or [])],
                explicit_members=members_raw is not None,
            )
            # A Section spans the whole 12-column row; any other x would
            # overflow the grid once w is forced to 12. Only y is authored.
            sec_x = (w.get("coords") or {}).get("x", 1)
            if sec_x != 1:
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: a Section is full width and starts at "
                    f"x: 1 (got x: {sec_x!r}); author only coords.y"
                )
        elif "widgets" in w or ("collapsed" in w and widget_type not in _COLLAPSIBLE_TYPES):
            raise DashboardValidationError(
                f"widget {w.get('id', '?')!r}: collapsed / widgets are only "
                f"supported on Section widgets (collapsed also on "
                f"{', '.join(sorted(_COLLAPSIBLE_TYPES))}), got type {widget_type!r}"
            )
        widget_collapsed = None
        if widget_type != "Section" and "collapsed" in w:
            # Widget-level collapsed state; the renderer otherwise emits
            # false. Accepted on the types product exports carry
            # collapsed: true on.
            if not isinstance(w["collapsed"], bool):
                raise _fid_err(_wid, f"collapsed must be a bool; got {w['collapsed']!r}")
            widget_collapsed = w["collapsed"]

        # --- Parse TextDisplay config ---
        text_display_config = None
        if widget_type == "TextDisplay":
            html_content = str(w.get("html") or w.get("text") or "<br>").strip()
            text_display_config = TextDisplayConfig(html=html_content)

        # --- Parse metric specs helper (shared by Scoreboard, MetricChart, PropertyList) ---
        def _parse_metric_specs(raw_metrics: list) -> List[MetricSpec]:
            specs = []
            for m in (raw_metrics or []):
                color_method_raw = m.get("color_method", 2)
                try:
                    color_method = int(color_method_raw)
                except (TypeError, ValueError):
                    color_method = 2
                yellow = m.get("yellow_bound")
                orange = m.get("orange_bound")
                red = m.get("red_bound")
                if color_method == 0:
                    # All three or none: a partial set makes the server
                    # answer "?" / Unknown for the tile (see MetricSpec).
                    missing = [
                        name for name, val in (
                            ("yellow_bound", yellow),
                            ("orange_bound", orange),
                            ("red_bound", red),
                        ) if val is None
                    ]
                    if 0 < len(missing) < 3:
                        raise DashboardValidationError(
                            f"widget {w.get('id', '?')!r}: metric "
                            f"{m.get('metric_key', '?')!r}: color_method 0 "
                            f"needs all three bounds or none; missing "
                            f"{', '.join(missing)}. A partial set renders "
                            f"the tile as '?' / Unknown on the server."
                        )
                    string_bounds = all(isinstance(v, str) for v in (yellow, orange, red))
                    if not missing and string_bounds and not bool(m.get("is_string_metric", False)):
                        raise _fid_err(
                            _wid, f"metric {m.get('metric_key', '?')!r}: string bounds (property "
                            f"match coloring) need is_string_metric: true"
                        )
                    if not missing and not string_bounds and any(isinstance(v, str) for v in (yellow, orange, red)):
                        raise _fid_err(
                            _wid, f"metric {m.get('metric_key', '?')!r}: bounds are all numbers "
                            f"or all strings (string-property match coloring), not a mix"
                        )
                    if not missing and not string_bounds:
                        # Direction is bound order alone (issue #176):
                        # ascending = higher is worse, descending = lower
                        # is worse. A triple that is neither has no
                        # defined meaning (see MetricSpec).
                        y, o, r = (float(yellow), float(orange), float(red))
                        if not (y <= o <= r or y >= o >= r):
                            raise DashboardValidationError(
                                f"widget {w.get('id', '?')!r}: metric "
                                f"{m.get('metric_key', '?')!r}: bounds "
                                f"yellow={yellow}, orange={orange}, red={red} "
                                f"are in mixed order. Use ascending bounds "
                                f"(yellow <= orange <= red) when higher is "
                                f"worse, or descending (yellow >= orange >= "
                                f"red) when lower is worse."
                            )
                elif color_method == 3:
                    # The renderer nulls every bound for any method other
                    # than 0, so bounds on 3 would silently vanish and the
                    # author would get an uncolored tile (see MetricSpec).
                    supplied = [
                        name for name, val in (
                            ("yellow_bound", yellow),
                            ("orange_bound", orange),
                            ("red_bound", red),
                        ) if val is not None
                    ]
                    if supplied:
                        raise DashboardValidationError(
                            f"widget {w.get('id', '?')!r}: metric "
                            f"{m.get('metric_key', '?')!r}: color_method 3 "
                            f"(percent-of-max thresholds) is not emitted by "
                            f"the factory; the renderer drops "
                            f"{', '.join(supplied)}. Use color_method 0 "
                            f"with absolute bounds."
                        )
                max_value_raw = m.get("max_value")
                if max_value_raw is not None:
                    if isinstance(max_value_raw, bool) or not isinstance(max_value_raw, (int, float)):
                        raise DashboardValidationError(
                            f"widget {w.get('id', '?')!r}: metric "
                            f"{m.get('metric_key', '?')!r}: max_value must be a number; "
                            f"got {type(max_value_raw).__name__} {max_value_raw!r}"
                        )
                for _k in ("link", "label_localized", "label_orig", "metric_unit", "def_unit",
                           "resource_kind_name"):
                    if _k in m and not isinstance(m[_k], str):
                        raise _fid_err(_wid, f"metric {m.get('metric_key', '?')!r}: {_k} must be a string")
                m_omit = _parse_omit_list(
                    m.get("omit"), METRIC_OMIT_KEYS,
                    f"widget {_wid!r} metric {m.get('metric_key', '?')!r}",
                )
                if "link" in m_omit and "link" in m:
                    raise _fid_err(_wid, f"metric {m.get('metric_key', '?')!r}: omit link contradicts link")
                if "label" in m_omit and m.get("label"):
                    raise _fid_err(_wid, f"metric {m.get('metric_key', '?')!r}: omit label contradicts label")
                if "max_value" in m_omit and max_value_raw is not None:
                    raise _fid_err(_wid, f"metric {m.get('metric_key', '?')!r}: omit max_value contradicts max_value")
                if "unit" in m_omit and ("unit" in m or m.get("unit_id")):
                    raise _fid_err(_wid, f"metric {m.get('metric_key', '?')!r}: omit unit contradicts unit / unit_id")
                specs.append(MetricSpec(
                    link=m.get("link"),
                    label_localized=m.get("label_localized"),
                    label_orig=m.get("label_orig"),
                    metric_unit=m.get("metric_unit"),
                    def_unit=m.get("def_unit"),
                    resource_kind_name=m.get("resource_kind_name"),
                    omit=m_omit,
                    adapter_kind=str(m.get("adapter_kind", "")).strip(),
                    resource_kind=str(m.get("resource_kind", "")).strip(),
                    metric_key=str(m.get("metric_key", "")).strip(),
                    metric_name=str(m.get("metric_name", m.get("metric_key", ""))).strip(),
                    # -1 (int) is the product's "Auto / default unit" id, kept
                    # as the number it is on the wire.
                    unit_id=(-1 if (m.get("unit_id") == -1 and not isinstance(m.get("unit_id"), bool))
                             else str(m.get("unit_id", "") or "").strip()),
                    unit=str(m.get("unit", "") or "").strip(),
                    color_method=color_method,
                    # String bounds (property match coloring) stay strings.
                    yellow_bound=(yellow if isinstance(yellow, str) else float(yellow)) if yellow is not None else None,
                    orange_bound=(orange if isinstance(orange, str) else float(orange)) if orange is not None else None,
                    red_bound=(red if isinstance(red, str) else float(red)) if red is not None else None,
                    unit_explicit_empty=("unit" in m and m["unit"] == ""),
                    label=str(m.get("label", "") or "").strip(),
                    is_string_metric=bool(m.get("is_string_metric", False)),
                    max_value=float(max_value_raw) if max_value_raw is not None else None,
                ))
            return specs

        # --- Parse Scoreboard config ---
        scoreboard_config = None
        if widget_type == "Scoreboard":
            raw_metrics = w.get("metrics") or []
            metric_mode = str(w.get("metric_mode", "resourceKind") or "resourceKind").strip()
            if metric_mode not in _VALID_SCOREBOARD_METRIC_MODES:
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: Scoreboard metric_mode must be one of "
                    f"{sorted(_VALID_SCOREBOARD_METRIC_MODES)}; got {metric_mode!r}"
                )
            sb_resource = None
            res_raw = w.get("resource")
            if metric_mode == "resource":
                if not bool(w.get("self_provider", False)):
                    # The only wire evidence (wire_formats.md, Scoreboard
                    # resource mode) has selfProvider: true; a non-self-
                    # provider resourceMetrics[] widget is an unverified
                    # shape, so refuse it rather than emit it.
                    raise DashboardValidationError(
                        f"widget {w.get('id', '?')!r}: Scoreboard metric_mode: resource "
                        "requires self_provider: true (the pinned resource is the "
                        "widget's own provider; a non-self-provider resource-mode "
                        "Scoreboard has no wire evidence yet)"
                    )
                if not isinstance(res_raw, dict):
                    raise DashboardValidationError(
                        f"widget {w.get('id', '?')!r}: Scoreboard metric_mode: resource "
                        "requires a resource: {adapter_kind, resource_kind, name} block "
                        "naming the one resource every metric is pinned to"
                    )
                missing = [k for k in ("adapter_kind", "resource_kind", "name")
                           if not str(res_raw.get(k, "") or "").strip()]
                if missing:
                    raise DashboardValidationError(
                        f"widget {w.get('id', '?')!r}: Scoreboard resource block is missing "
                        f"{', '.join(missing)}; name is the resource's display name on the "
                        "target instance (e.g. 'License Usage')"
                    )
                sb_resource = WidgetResourceRef(
                    adapter_kind=str(res_raw["adapter_kind"]).strip(),
                    resource_kind=str(res_raw["resource_kind"]).strip(),
                    name=str(res_raw["name"]).strip(),
                )
                # In resource mode every metric lives on the pinned
                # resource; adapter_kind/resource_kind default to it and
                # may not disagree with it.
                filled = []
                for m in raw_metrics:
                    m = dict(m)
                    m.setdefault("adapter_kind", sb_resource.adapter_kind)
                    m.setdefault("resource_kind", sb_resource.resource_kind)
                    if (str(m["adapter_kind"]).strip(), str(m["resource_kind"]).strip()) != (
                        sb_resource.adapter_kind, sb_resource.resource_kind
                    ):
                        raise DashboardValidationError(
                            f"widget {w.get('id', '?')!r}: metric "
                            f"{m.get('metric_key', '?')!r} names kind "
                            f"{m['adapter_kind']}/{m['resource_kind']} but metric_mode: "
                            f"resource pins every metric to the widget's resource "
                            f"({sb_resource.adapter_kind}/{sb_resource.resource_kind})"
                        )
                    filled.append(m)
                raw_metrics = filled
            elif res_raw is not None:
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: Scoreboard resource: block is only "
                    "valid with metric_mode: resource"
                )
            specs = _parse_metric_specs(raw_metrics)
            if metric_mode == "resource":
                for _spec in specs:
                    if _spec.resource_kind_name is not None:
                        # Resource-mode entries carry no resourceKindName
                        # (render._render_resource_metric_spec), so it would
                        # render nothing.
                        raise _fid_err(
                            _wid, f"metric {_spec.metric_key!r}: resource_kind_name is not "
                            f"rendered with metric_mode: resource (those entries carry no "
                            f"resourceKindName); remove it"
                        )
            scoreboard_config = ScoreboardConfig(
                metrics=specs,
                metric_mode=metric_mode,
                resource=sb_resource,
                visual_theme=int(w.get("visual_theme", 8)),
                show_sparkline=bool(w.get("show_sparkline", False)),
                period_length=w.get("period_length") or None,
                show_resource_name=bool(w.get("show_resource_name", False)),
                show_metric_name=bool(w.get("show_metric_name", True)),
                show_metric_unit=bool(w.get("show_metric_unit", True)),
                box_columns=int(w.get("box_columns", 4)),
                box_height=float(w["box_height"]) if w.get("box_height") is not None else None,
                value_size=int(w.get("value_size", 24)),
                label_size=int(w.get("label_size", 12)),
                # An explicit `round_decimals: null` is a real wire value
                # (roundDecimals: null, the widget's own "no rounding"
                # setting); only an ABSENT key falls back to 1.
                round_decimals=(
                    (float(w["round_decimals"]) if w["round_decimals"] is not None else None)
                    if "round_decimals" in w else 1
                ),
                max_cell_count=int(w.get("max_cell_count", 100)),
                layout_mode=str(w.get("layout_mode", "fixedView") or "fixedView").strip(),
                show_remaining=bool(w.get("show_remaining", False)),
                show_percent_text=bool(w.get("show_percent_text", False)),
                focus_on_percent=bool(w.get("focus_on_percent", False)),
                show_dt=bool(w.get("show_dt", False)),
                refresh_content=bool(w.get("refresh_content", True)),
                old_metric_values=bool(w.get("old_metric_values", True)),
                # Gauge switches on other themes are residue the component
                # ignores: emitted only via ui.gauge_switches.
                gauge_switches_explicit=bool((w.get("ui") or {}).get("gauge_switches", False))
                if isinstance(w.get("ui"), dict) else False,
            )
            if "old_metric_values" in w and not isinstance(w["old_metric_values"], bool):
                raise _fid_err(_wid, "old_metric_values must be a bool")
            if scoreboard_config.gauge_switches_explicit and scoreboard_config.visual_theme == 9:
                raise _fid_err(_wid, "ui.gauge_switches is for non-gauge themes; a gauge always emits them")
            if "pin_resource" in w:
                if w["pin_resource"] is not True:
                    raise _fid_err(_wid, "pin_resource accepts only true (omit it otherwise)")
                if metric_mode != "resourceKind" or pin is None or not bool(w.get("self_provider", False)):
                    raise _fid_err(
                        _wid, "pin_resource needs metric_mode resourceKind, self_provider: true and a pin"
                    )
                scoreboard_config.pin_resource = True
            if not (1 <= scoreboard_config.visual_theme <= 9):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: Scoreboard visual_theme must be 1..9 "
                    f"(9 = Gauge); got {scoreboard_config.visual_theme}"
                )
            if scoreboard_config.layout_mode not in _VALID_SCOREBOARD_LAYOUT_MODES:
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: Scoreboard layout_mode must be one of "
                    f"{sorted(_VALID_SCOREBOARD_LAYOUT_MODES)}; got {scoreboard_config.layout_mode!r}"
                )

        # --- Parse MetricChart config ---
        metric_chart_config = None
        if widget_type == "MetricChart":
            raw_metrics = w.get("metrics") or []
            specs = _parse_metric_specs(raw_metrics)
            mc_rc = w.get("refresh_content", True)
            if not isinstance(mc_rc, bool):
                raise _fid_err(_wid, "refresh_content must be a bool")
            metric_chart_config = MetricChartConfig(metrics=specs, refresh_content=mc_rc)

        # --- Parse relationship_mode (MetricChart scalar; AlertList's
        # array form is parsed with its config below) ---
        raw_rm = w.get("relationship_mode")
        scalar_relationship_mode: Optional[int] = None
        if raw_rm is not None and widget_type in ("HealthChart", "ParetoAnalysis", "Heatmap"):
            # Scalar relationshipMode -1 (children), the only non-default
            # value product exports carry on these three types.
            if str(raw_rm).strip().lower() != "children":
                raise _fid_err(
                    _wid, f"relationship_mode on {widget_type} accepts only children "
                    f"(relationshipMode -1, the only non-default value in product exports); "
                    f"got {raw_rm!r}"
                )
            scalar_relationship_mode = -1
            raw_rm = None
        if raw_rm is not None and widget_type != "AlertList":
            if widget_type != "MetricChart":
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: relationship_mode is only "
                    f"supported on MetricChart and AlertList widgets (and children on "
                    f"HealthChart, ParetoAnalysis, Heatmap), got type {widget_type!r}"
                )
            rm_str = str(raw_rm).strip().lower()
            if rm_str not in ("children", "parents"):
                raise DashboardValidationError(
                    f"widget {w.get('id', '?')!r}: relationship_mode must be "
                    f"'children', 'parents', or omitted, got {raw_rm!r}"
                )
            relationship_mode: Optional[str] = rm_str
        else:
            relationship_mode = None

        # --- Parse HealthChart config ---
        health_chart_config = None
        if widget_type == "HealthChart":
            mk = str(w.get("metric_key", "") or "").strip()
            rk = str(w.get("resource_kind", "") or "").strip()
            ak = str(w.get("adapter_kind", "VMWARE") or "VMWARE").strip()
            mn = str(w.get("metric_name", mk) or mk).strip()
            mfn = str(w.get("metric_full_name", mn) or mn).strip()
            health_chart_config = HealthChartConfig(
                adapter_kind=ak,
                resource_kind=rk,
                metric_key=mk,
                metric_name=mn,
                metric_full_name=mfn,
                mode=str(w.get("mode", "all") or "all").strip(),
                depth=int(w.get("depth", 1)),
                chart_height=int(w.get("chart_height", 135)),
                pagination_number=int(w.get("pagination_number", 15)),
                sort_by_dir=str(w.get("sort_by_dir", "asc") or "asc").strip(),
                yellow_bound=float(w["yellow_bound"]) if w.get("yellow_bound") is not None else -2,
                orange_bound=float(w["orange_bound"]) if w.get("orange_bound") is not None else -2,
                red_bound=float(w["red_bound"]) if w.get("red_bound") is not None else -2,
                show_resource_name=bool(w.get("show_resource_name", True)),
            )

        # --- Parse AlertList config ---
        alert_list_config = None
        if widget_type == "AlertList":
            raw_criticality = w.get("criticality")
            if raw_criticality is None:
                criticality = [2, 3, 4]
            else:
                criticality = [int(c) for c in raw_criticality]
            raw_types = w.get("alert_types") or w.get("type_codes") or []
            raw_alert_defs = w.get("alert_definitions") or []
            if not isinstance(raw_alert_defs, list):
                raise ValueError(
                    f"Widget '{w.get('title', '?')}': alert_definitions must be a list, "
                    f"got {type(raw_alert_defs).__name__}"
                )
            for i, entry in enumerate(raw_alert_defs):
                if not isinstance(entry, str):
                    raise ValueError(
                        f"Widget '{w.get('title', '?')}': alert_definitions[{i}] must be "
                        f"a string (alert definition id), got {type(entry).__name__}"
                    )
            if bool(w.get("pin_to_world", False)):
                import warnings
                for _problem in _alert_list_world_pin_warnings(w):
                    warnings.warn(_problem, UserWarning, stacklevel=2)
            alert_list_config = AlertListConfig(
                criticality=criticality,
                alert_types=[str(t).strip() for t in raw_types],
                status=[int(s) for s in (w.get("status") or [])],
                state=list(w.get("state") or []),
                alert_impact=[str(a).strip() for a in (w.get("alert_impact") or [])],
                alert_action=list(w.get("alert_action") or []),
                mode=str(w.get("mode", "all") or "all").strip(),
                depth=_parse_alert_list_depth(w),
                alert_definitions=list(raw_alert_defs),
                relationship_mode=_parse_alert_list_relationship_mode(w),
                pin_to_world=bool(w.get("pin_to_world", False)),
            )

        # --- Parse ProblemAlertsList config ---
        problems_alerts_list_config = None
        if widget_type == "ProblemAlertsList":
            problems_alerts_list_config = ProblemAlertsListConfig(
                impacted_badge=str(w.get("impacted_badge", "health") or "health").strip(),
                triggered_object=str(w.get("triggered_object", "children") or "children").strip(),
                top_issues_limit=int(w.get("top_issues_limit", 0) or 0),
            )

        # --- Parse Heatmap config ---
        heatmap_config = None
        if widget_type == "Heatmap":
            mode = str(w.get("mode", "all") or "all").strip()
            depth = int(w.get("depth", 10))
            tabs: list = []
            for raw_tab in (w.get("configs") or []):
                # Color threshold: author specifies values + colors arrays, or
                # min_value/max_value scalars. Full form or shorthand accepted.
                raw_color = raw_tab.get("color") or {}
                raw_thresholds = raw_color.get("thresholds") or {}
                color = HeatmapColorThreshold(
                    min_value=float(raw_color.get("min_value", raw_color.get("minValue", 0))),
                    max_value=(
                        float(_mv)
                        if (_mv := raw_color.get("max_value", raw_color.get("maxValue"))) is not None
                        else None
                    ),
                    values=list(raw_thresholds.get("values", [0, 50, 100])),
                    colors=list(raw_thresholds.get("colors", ["#74B43B", "#ECC33E", "#DE3F30"])),
                )
                # colorBy and sizeBy: simple {key, label} maps
                raw_cb = raw_tab.get("color_by") or raw_tab.get("colorBy") or {}
                color_by_key = str(raw_cb.get("metric_key", raw_cb.get("metricKey", ""))).strip()
                color_by_label = str(raw_cb.get("label", raw_cb.get("value", color_by_key))).strip()
                raw_sb = raw_tab.get("size_by") or raw_tab.get("sizeBy") or {}
                size_by_key_raw = raw_sb.get("metric_key", raw_sb.get("metricKey"))
                size_by_key = str(size_by_key_raw).strip() if size_by_key_raw is not None else None
                size_by_label = str(raw_sb.get("label", raw_sb.get("value", "")) or "").strip()
                # groupBy: what parent resource kind to group cells by
                raw_gb = raw_tab.get("group_by") or raw_tab.get("groupBy") or {}
                group_by_kind = str(raw_gb.get("resource_kind", raw_gb.get("resourceKind", "")) or "").strip()
                group_by_adapter = str(raw_gb.get("adapter_kind", raw_gb.get("adapterKind", "")) or "").strip()
                group_by_text = str(raw_gb.get("text", "") or "").strip()
                tab_ak = str(raw_tab.get("adapter_kind", w.get("adapter_kind", "VMWARE")) or "VMWARE").strip()
                tabs.append(HeatmapTab(
                    name=str(raw_tab.get("name", "")).strip(),
                    adapter_kind=tab_ak,
                    resource_kind=str(raw_tab.get("resource_kind", raw_tab.get("resourceKind", "")) or "").strip(),
                    color_by_key=color_by_key,
                    color_by_label=color_by_label,
                    size_by_key=size_by_key,
                    size_by_label=size_by_label,
                    group_by_adapter=group_by_adapter or tab_ak,
                    group_by_kind=group_by_kind,
                    group_by_text=group_by_text,
                    color=color,
                    solid_coloring=bool(raw_tab.get("solid_coloring", raw_tab.get("solidColoring", False))),
                    focus_on_groups=bool(raw_tab.get("focus_on_groups", raw_tab.get("focusOnGroups", True))),
                ))
                _tab = tabs[-1]
                _tctx = f"widget {_wid!r} Heatmap tab {_tab.name!r}"
                _tab.name_localized = _opt_text(raw_tab, "name_localized", _wid)
                _tab.name_orig = _opt_text(raw_tab, "name_orig", _wid)
                _tab.group_by_parent_text = _opt_text(raw_gb, "parent_text", _wid)
                if "model_id" in raw_tab:
                    if raw_tab["model_id"] is not True:
                        raise DashboardValidationError(f"{_tctx}: model_id accepts only true")
                    _tab.model_id = True
                if "tag_filter" in raw_tab:
                    _tab.tag_filter = _parse_tag_filter(raw_tab["tag_filter"], _wid, allow_null=True)
                if "filter_mode" in raw_tab:
                    if raw_tab["filter_mode"] not in ("tagPicker", "customFilter"):
                        raise DashboardValidationError(
                            f"{_tctx}: filter_mode must be tagPicker or customFilter"
                        )
                    _tab.filter_mode = raw_tab["filter_mode"]
                if "custom_filter" in raw_tab:
                    if raw_tab["custom_filter"] is None:
                        _tab.custom_filter_null = True
                    else:
                        _tab.custom_filter = _parse_heatmap_custom_filter(raw_tab["custom_filter"], _wid)
                _tab.omit = _parse_omit_list(raw_tab.get("omit"), HEATMAP_TAB_OMIT, _tctx)
                if "tag_filter" in _tab.omit and _tab.tag_filter is not None:
                    raise DashboardValidationError(f"{_tctx}: omit tag_filter contradicts tag_filter")
                if "custom_filter" in _tab.omit and "custom_filter" in raw_tab:
                    raise DashboardValidationError(f"{_tctx}: omit custom_filter contradicts custom_filter")
                if "group_by_kind_keys" in _tab.omit and not group_by_kind:
                    raise DashboardValidationError(
                        f"{_tctx}: omit group_by_kind_keys needs group_by.resource_kind (the "
                        f"self-grouping block always carries both keys)"
                    )
            heatmap_config = HeatmapConfig(tabs=tabs, mode=mode, depth=depth)
            if "selected_tab" in w:
                st_raw = w["selected_tab"]
                if isinstance(st_raw, bool) or not isinstance(st_raw, int) or not 0 <= st_raw < max(len(tabs), 1):
                    raise _fid_err(_wid, f"selected_tab must be a tab index (0..{len(tabs) - 1}); got {st_raw!r}")
                heatmap_config.selected_tab = st_raw

        # --- Parse PropertyList config ---
        property_list_config = None
        if widget_type == "PropertyList":
            raw_pl = w.get("property_list") or {}
            raw_properties = raw_pl.get("properties") or []
            props = _parse_metric_specs(raw_properties)
            property_list_config = PropertyListConfig(
                properties=props,
                visual_theme=int(raw_pl.get("visual_theme", 0)),
                depth=int(raw_pl.get("depth", 1)),
                show_metric_full_name=bool(raw_pl.get("show_metric_full_name", True)),
            )

        # --- Parse ResourceRelationshipAdvanced config ---
        resource_relationship_advanced_config = None
        if widget_type == "ResourceRelationshipAdvanced":
            raw_rra = w.get("resource_relationship_advanced") or {}
            rra_rks_raw = raw_rra.get("resource_kinds") or []
            rra_rks = [
                WidgetResourceKindRef(
                    adapter_kind=str(rk["adapter_kind"]).strip(),
                    resource_kind=str(rk["resource_kind"]).strip(),
                )
                for rk in rra_rks_raw
            ]
            resource_relationship_advanced_config = ResourceRelationshipAdvancedConfig(
                resource_kinds=rra_rks,
                depth=str(raw_rra.get("depth", "2,1")).strip(),
                pagination_number=int(raw_rra.get("pagination_number", 5)),
                self_provider=bool(raw_rra.get("self_provider", False)),
            )

        # --- Parse ParetoAnalysis config ---
        pareto_analysis_config = None
        if widget_type == "ParetoAnalysis":
            mk = str(w.get("metric_key", "") or "").strip()
            rk = str(w.get("resource_kind", "") or "").strip()
            ak = str(w.get("adapter_kind", "VMWARE") or "VMWARE").strip()
            mn = str(w.get("metric_name", mk) or mk).strip()
            # bottom_n > 0 means show lowest, which maps to metricsLowestUtilization
            bottom_n = int(w.get("bottom_n", 0))
            top_n = int(w.get("top_n", 10))
            default_top_option = (
                "metricsLowestUtilization" if bottom_n > 0
                else "metricsHighestUtilization"
            )
            pareto_analysis_config = ParetoAnalysisConfig(
                adapter_kind=ak,
                resource_kind=rk,
                metric_key=mk,
                metric_name=mn,
                mode=str(w.get("mode", "all") or "all").strip(),
                top_n=top_n,
                bottom_n=bottom_n,
                top_option=str(w.get("top_option", default_top_option) or default_top_option).strip(),
                depth=int(w.get("depth", 10)),
                regeneration_time=int(w.get("regeneration_time", 15)),
                round_decimals=float(w.get("round_decimals", 1)),
            )
            _pa = pareto_analysis_config
            if "refresh_content" in w:
                if not isinstance(w["refresh_content"], bool):
                    raise _fid_err(_wid, "refresh_content must be a bool")
                _pa.refresh_content = w["refresh_content"]
            if "max_value" in w:
                mv = w["max_value"]
                if mv is not None and (isinstance(mv, bool) or not isinstance(mv, (int, float))):
                    raise _fid_err(_wid, f"max_value must be a number or null; got {mv!r}")
                _pa.max_value_set, _pa.max_value = True, mv
            _pa.metric_label = _opt_text(w, "metric_label", _wid)
            if "metric_unit" in w:
                mu = w["metric_unit"]
                if not isinstance(mu, dict) or set(mu) != {"id", "name"} or not isinstance(mu["name"], str) \
                        or not (isinstance(mu["id"], str) or (isinstance(mu["id"], int) and not isinstance(mu["id"], bool))):
                    raise _fid_err(_wid, f"metric_unit must be {{id: <unit id or -1>, name: <label>}}; got {mu!r}")
                _pa.metric_unit = (mu["id"], mu["name"])
            bounds = [w.get(k) for k in ("yellow_bound", "orange_bound", "red_bound")]
            if any(b is not None for b in bounds):
                if any(b is None or isinstance(b, bool) or not isinstance(b, (int, float)) for b in bounds):
                    raise _fid_err(
                        _wid, "ParetoAnalysis yellow_bound / orange_bound / red_bound are written "
                        "all three together (as in every product export) and must be numbers"
                    )
                _pa.yellow_bound, _pa.orange_bound, _pa.red_bound = bounds
            if "percentile_value" in w:
                pv = w["percentile_value"]
                if isinstance(pv, bool) or not isinstance(pv, (int, float)) or not 0 < pv <= 100:
                    raise _fid_err(_wid, f"percentile_value must be a number in (0, 100]; got {pv!r}")
                if _pa.top_option != "percentile":
                    raise _fid_err(_wid, "percentile_value needs top_option: percentile")
                _pa.percentile_value = pv
            for i, col in enumerate(w.get("additional_columns") or []):
                if not isinstance(col, dict) or set(col) - {"metric_key", "metric_name", "label",
                                                             "adapter_kind", "resource_kind"} \
                        or not col.get("metric_key"):
                    raise _fid_err(
                        _wid, f"additional_columns[{i}] must carry metric_key and may carry "
                        f"metric_name, label, adapter_kind, resource_kind; got {col!r}"
                    )
                _pa.additional_columns.append(ParetoAdditionalColumn(
                    metric_key=str(col["metric_key"]).strip(),
                    metric_name=str(col.get("metric_name", col["metric_key"])),
                    label=str(col.get("label", "")),
                    adapter_kind=str(col.get("adapter_kind", ak)).strip(),
                    resource_kind=str(col.get("resource_kind", rk)).strip(),
                ))

        # --- Fidelity fields common to every widget type ---
        w_omit = _parse_omit_list(
            w.get("omit"), WIDGET_OMIT_KEYS.get(widget_type, {}), f"widget {_wid!r}"
        )
        if "alert_definitions" in w_omit and w.get("alert_definitions"):
            raise _fid_err(_wid, "omit alert_definitions contradicts alert_definitions")
        if "select_first_row" in w_omit and "select_first_row" in w:
            raise _fid_err(_wid, "omit select_first_row contradicts select_first_row")
        if "pagination_number" in w_omit and "pagination_number" in (w.get("resource_relationship_advanced") or {}):
            raise _fid_err(_wid, "omit pagination_number contradicts pagination_number")
        traversal_spec_id = None
        traversal_spec_id_set = False
        if "traversal_spec_id" in w:
            if widget_type != "View":
                raise _fid_err(_wid, "traversal_spec_id is only rendered on View widgets")
            traversal_spec_id = w["traversal_spec_id"]
            if traversal_spec_id is not None and not isinstance(traversal_spec_id, str):
                raise _fid_err(_wid, "traversal_spec_id must be a string or null")
            traversal_spec_id_set = True
        tag_filter = None
        if "tag_filter" in w:
            if widget_type == "HealthChart":
                tag_filter = _parse_tag_filter(w["tag_filter"], _wid)
            elif widget_type == "ResourceRelationshipAdvanced":
                if w["tag_filter"] is not None:
                    raise _fid_err(
                        _wid, "on ResourceRelationshipAdvanced only tag_filter: null is accepted; "
                        "the kind filter comes from resource_relationship_advanced.resource_kinds"
                    )
                if (resource_relationship_advanced_config or ResourceRelationshipAdvancedConfig()).resource_kinds:
                    raise _fid_err(_wid, "tag_filter: null contradicts resource_kinds")
                tag_filter = TagFilterSpec(null_filter=True)
            else:
                raise _fid_err(_wid, f"tag_filter is not supported on {widget_type} widgets")
        widget_ui = _parse_widget_ui(w.get("ui"), widget_type, _wid)
        if widget_ui is not None and widget_ui.empty_navigations and navigations:
            raise _fid_err(_wid, "ui.empty_navigations contradicts navigations")
        if (widget_ui is not None and widget_type == "ResourceList" and w.get("column_preset")
                and any(k == "permResGrid_" for k, _ in widget_ui.states)):
            raise _fid_err(_wid, "ui.states permResGrid_ contradicts column_preset (both set the grid state)")

        widgets.append(
            Widget(
                description=_opt_text(w, "description", _wid),
                title_localized=_opt_text(w, "title_localized", _wid),
                collapsed=widget_collapsed,
                ui=widget_ui,
                omit=w_omit,
                traversal_spec_id=traversal_spec_id,
                traversal_spec_id_set=traversal_spec_id_set,
                pin_traversal_spec=pin_traversal_spec,
                scalar_relationship_mode=scalar_relationship_mode,
                tag_filter=tag_filter,
                local_id=str(w["id"]).strip(),
                type=widget_type,
                title=str(w.get("title", "")).strip(),
                coords=(
                    # Section: always full width (12 columns), one grid row.
                    # Only x/y are author-controlled.
                    {**dict(w.get("coords") or {"x": 1, "y": 1}), "w": 12, "h": 1}
                    if widget_type == "Section"
                    else dict(w.get("coords") or {"x": 1, "y": 1, "w": 6, "h": 6})
                ),
                section_config=section_config,
                view_details=view_details_raw,
                navigations=navigations,
                navigations_explicit_empty=bool(widget_ui and widget_ui.empty_navigations),
                resource_kinds=rks,
                view_name=str(w.get("view", "") or "").strip(),
                self_provider=bool(w.get("self_provider", False)),
                pin=pin,
                select_first_row=select_first_row_raw,
                chart_view_items=chart_view_items,
                scoreboard_config=scoreboard_config,
                metric_chart_config=metric_chart_config,
                text_display_config=text_display_config,
                health_chart_config=health_chart_config,
                pareto_analysis_config=pareto_analysis_config,
                alert_list_config=alert_list_config,
                problems_alerts_list_config=problems_alerts_list_config,
                heatmap_config=heatmap_config,
                property_list_config=property_list_config,
                resource_relationship_advanced_config=resource_relationship_advanced_config,
                alert_volume_config=alert_volume_config,
                relationship_mode=relationship_mode,
                column_preset=(str(w["column_preset"]).strip() if w.get("column_preset") else None),
            )
        )
    # Section membership by row order when not authored explicitly (the
    # same rule the UI's GridsterPanel.syncSectionWidgets applies): each
    # Section owns every non-Section widget whose row lies strictly
    # between its own row and the next Section's row, ordered by (y, x).
    def _y(wd: Widget) -> int:
        return int(wd.coords.get("y", 1))

    def _x(wd: Widget) -> int:
        return int(wd.coords.get("x", 1))

    sections_by_row = sorted((w for w in widgets if w.type == "Section"), key=_y)
    # A Section owns its whole row: any other widget on that row would
    # overlap it and belong to no Section, silently.
    for sec in sections_by_row:
        for other in widgets:
            if other is not sec and _y(other) == _y(sec):
                raise DashboardValidationError(
                    f"widget {other.local_id!r} shares row y: {_y(sec)} with Section "
                    f"{sec.local_id!r}; a Section owns its whole row, move one of them"
                )
    for i, sec in enumerate(sections_by_row):
        if sec.section_config is None or sec.section_config.explicit_members:
            continue
        upper = _y(sections_by_row[i + 1]) if i + 1 < len(sections_by_row) else None
        members = [
            w for w in widgets
            if w.type != "Section" and _y(w) > _y(sec) and (upper is None or _y(w) < upper)
        ]
        members.sort(key=lambda wd: (_y(wd), _x(wd)))
        sec.section_config.member_ids = [w.local_id for w in members]
    interactions = [
        Interaction(
            from_local_id=str(ix["from"]).strip(),
            to_local_id=str(ix["to"]).strip(),
            type=str(ix.get("type", "resourceId")).strip(),
        )
        for ix in (data.get("interactions") or [])
    ]
    name = str(data.get("name", "")).strip()
    for w in widgets:
        w.dashboard_name = name
    # name_path: a YAML string, even "", is the author's folder and wins
    # over default_name_path; only an absent (or null) key takes the
    # caller's default. Every entry point (factory validate, bundles, paks,
    # the buildkit) passes its own default, so an explicit "" is the one way
    # to say "no folder" that renders the same through all of them.
    name_path_raw = data.get("name_path")
    name_path_explicit = isinstance(name_path_raw, str)
    if name_path_explicit:
        name_path = name_path_raw.strip()
    else:
        name_path = str(name_path_raw or "").strip() or default_name_path
    shared_raw = data.get("shared")
    shared = True if shared_raw is None else bool(shared_raw)
    hidden_raw = data.get("hidden")
    # Default hidden=False so factory dashboards are visible immediately after
    # import. Pak-shipped dashboards that need to be hidden on import (e.g.
    # compliance) must set hidden: true explicitly in their YAML.
    hidden = False if hidden_raw is None else bool(hidden_raw)
    released_raw = data.get("released", False)
    released = bool(released_raw) if isinstance(released_raw, bool) else False
    version = str(data.get("version", "1.0.0") or "1.0.0").strip() or "1.0.0"
    summary_for_raw = data.get("summary_for")
    summary_for: Optional[list[str]] = None
    if summary_for_raw is not None:
        try:
            # Stored as a normalized list (one string, comma string and
            # YAML list all collapse to the same shape; tokens stripped).
            summary_for = normalize_summary_for(summary_for_raw)
        except ValueError as exc:
            raise DashboardValidationError(f"{path}: {exc}") from None

    # --- Dashboard-level fidelity fields ---
    time_range = data.get("time_range")
    if time_range is not None and time_range not in DASHBOARD_TIME_RANGES:
        raise DashboardValidationError(
            f"{path}: time_range {time_range!r} is not one the product writes; use one of "
            f"{sorted(DASHBOARD_TIME_RANGES)}"
        )
    disabled_raw = data.get("disabled", False)
    if not isinstance(disabled_raw, bool):
        raise DashboardValidationError(f"{path}: disabled must be a bool")
    edit_allowed = data.get("edit_allowed")
    if edit_allowed is not None and edit_allowed is not True:
        raise DashboardValidationError(f"{path}: edit_allowed accepts only true (the only exported value)")
    doc_center_key = data.get("doc_center_key")
    if doc_center_key is not None and (not isinstance(doc_center_key, str)
                                       or not _DOC_CENTER_KEY_RE.match(doc_center_key)):
        raise DashboardValidationError(f"{path}: doc_center_key must look like vcom_<digits>; got {doc_center_key!r}")
    column_proportion = data.get("column_proportion")
    if column_proportion is not None and column_proportion not in _COLUMN_PROPORTIONS:
        raise DashboardValidationError(
            f"{path}: column_proportion must be one of {sorted(_COLUMN_PROPORTIONS)} (quoted); got {column_proportion!r}"
        )
    column_count = data.get("column_count")
    if column_count is not None and (isinstance(column_count, bool) or column_count not in _COLUMN_COUNTS):
        raise DashboardValidationError(f"{path}: column_count must be one of {sorted(_COLUMN_COUNTS)}; got {column_count!r}")
    section_fallback = data.get("section_fallback")
    if section_fallback is not None:
        from . import widget_versions as _wv
        if not isinstance(section_fallback, str) or section_fallback not in _wv.SECTION_FALLBACK_VALUES:
            raise DashboardValidationError(
                f"{path}: section_fallback must be one of "
                f"{', '.join(_wv.SECTION_FALLBACK_VALUES)}; got {section_fallback!r}"
            )
        # Meaningless without a Section, so an error, as an omit: entry that
        # contradicts the YAML is (precedent: omit folder_in_name).
        if not any(w.type == "Section" for w in widgets):
            raise DashboardValidationError(
                f"{path}: section_fallback: {section_fallback} says what to do with this "
                f"dashboard's Section widgets, and it has none; remove the key"
            )
    dash_omit =_parse_omit_list(data.get("omit"), DASHBOARD_OMIT_KEYS, str(path))
    # The two folder omits are checked against the YAML alone, never the
    # caller's default folder, so a file loads the same way in every entry
    # point (Codex P2 on PR 356).
    if "folder_in_name" in dash_omit and "name_path" in dash_omit:
        raise DashboardValidationError(f"{path}: omit folder_in_name and name_path together is meaningless")
    if "folder_in_name" in dash_omit and not (name_path_explicit and name_path):
        raise DashboardValidationError(
            f"{path}: omit folder_in_name needs a name_path set in the YAML (the folder the "
            f"name leaves out); the loader's default folder differs between entry points"
        )
    if "widget_interactions" in dash_omit and interactions:
        raise DashboardValidationError(f"{path}: omit widget_interactions contradicts interactions")
    if "name_path" in dash_omit and not (name_path_explicit and not name_path):
        where = (f"would otherwise be placed in {name_path!r}" if name_path_explicit
                 else "takes the entry point's default folder when name_path is absent")
        raise DashboardValidationError(
            f"{path}: omit name_path needs an empty folder (name_path: \"\") in the YAML; "
            f"the dashboard {where}"
        )

    return Dashboard(
        time_range=time_range,
        disabled=disabled_raw,
        edit_allowed=edit_allowed,
        doc_center_key=doc_center_key,
        column_proportion=column_proportion,
        column_count=column_count,
        omit=dash_omit,
        section_fallback=section_fallback,
        id=dash_id,
        name=name,
        description=str(data.get("description", "") or "").strip(),
        widgets=widgets,
        interactions=interactions,
        name_path=name_path,
        shared=shared,
        hidden=hidden,
        source_path=path,
        released=released,
        version=version,
        provenance=_provenance(path, provenance_of),
        summary_for=summary_for,
    )


def load_all(
    views_dir: Path,
    dashboards_dir: Path,
    enforce_framework_prefix: bool = True,
    default_name_path: str = "VCF Content Factory",
    on_missing_id: Optional[IdMinter] = None,
    provenance_of: Optional[ProvenanceFn] = None,
) -> tuple[list[ViewDef], list[Dashboard]]:
    views = [
        load_view(p, enforce_framework_prefix=enforce_framework_prefix,
                  on_missing_id=on_missing_id, provenance_of=provenance_of)
        for p in sorted(views_dir.rglob("*.y*ml"))
    ] if views_dir.exists() else []
    by_name = {v.name: v for v in views}
    dashboards: List[Dashboard] = []
    if dashboards_dir.exists():
        for p in sorted(dashboards_dir.rglob("*.y*ml")):
            d = load_dashboard(p, enforce_framework_prefix=enforce_framework_prefix, default_name_path=default_name_path,
                               on_missing_id=on_missing_id, provenance_of=provenance_of)
            d.validate(by_name, enforce_framework_prefix=enforce_framework_prefix)
            dashboards.append(d)
    check_unique_summary_for(dashboards)
    return views, dashboards
