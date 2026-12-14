"""Load and validate alert definition YAML definitions.

Alert definitions are identified by name (not UUID) — the VCF Ops API
assigns the id server-side on create.  Sync matches by name.  An optional
`id:` (UUID) keeps a ported alert's content-import id (XML path only).

YAML schema (see .claude/agents/alert-author.md for the full spec):

    name: "[VCF CF] VM CPU Critically High"
    description: >
      Why this alert exists.
    adapter_kind: VMWARE
    resource_kind: VirtualMachine
    type: 16          # 15=Application, 16=Virtualization, 17=Hardware, 18=Storage, 19=Network
    sub_type: 19      # 18=Availability, 19=Performance, 20=Capacity, 21=Compliance, 22=Configuration
    wait_cycles: 1
    cancel_cycles: 1
    criticality: CRITICAL   # CRITICAL, IMMEDIATE, WARNING, INFO, SYMPTOM_BASED

    impact:
      badge: HEALTH         # HEALTH, RISK, EFFICIENCY

    symptom_sets:
      operator: ALL         # ALL or ANY between symptom sets
      sets:
        - defined_on: SELF  # SELF, PARENT, CHILD, DESCENDANT, ANCESTOR
          operator: ALL     # ALL or ANY within this set
          symptoms:
            - name: "[VCF CF] VM CPU Usage Critical"
            - name: "[VCF CF] VM CPU Ready High"
          # For non-SELF scoping, optional threshold:
          # threshold_type: COUNT   # COUNT, PERCENT, ANY, ALL
          # threshold_value: 3

    recommendations:
      - name: "[VCF CF] VM CPU Remediation"
        priority: 1

The alert loader validates:
  1. Required fields are present and non-empty.
  2. All symptom references are grounded — either in the local
     symptoms/ directory OR explicitly flagged as built-in.
  3. Operators and criticality values are in the accepted sets.
  4. Symptom name uniqueness within a set (duplicate references are
     allowed by the API but are almost always a YAML authoring mistake).
  5. Recommendation references are grounded — all names with the
     [VCF CF] prefix must exist in the local
     recommendations/ directory.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
import yaml.constructor
import yaml.resolver

from vcfcf_core.content_ids import recommendation_key_problem
from vcfcf_core.naming import (
    framework_prefix_problem,
    has_factory_prefix,
    is_factory_name,
    legacy_reference_hint,
    strip_factory_prefix,
)


def _strict_load(stream):
    """yaml.safe_load replacement that raises on duplicate mapping keys."""
    class _StrictKeyLoader(yaml.SafeLoader):
        pass

    def _no_duplicates(loader, node, deep=False):
        mapping = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in mapping:
                raise yaml.constructor.ConstructorError(
                    None, None,
                    f"duplicate key '{key}' found at {key_node.start_mark}",
                    key_node.start_mark,
                )
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    _StrictKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        _no_duplicates,
    )
    return yaml.load(stream, Loader=_StrictKeyLoader)



class AlertValidationError(ValueError):
    pass


# Wire criticality values.  API uses AUTO for SYMPTOM_BASED.
CRITICALITY_MAP = {
    "CRITICAL": "CRITICAL",
    "IMMEDIATE": "IMMEDIATE",
    "WARNING": "WARNING",
    "INFO": "INFORMATION",
    "INFORMATION": "INFORMATION",
    "SYMPTOM_BASED": "AUTO",
    "AUTO": "AUTO",
}

BADGE_MAP = {
    "HEALTH": "HEALTH",
    "RISK": "RISK",
    "EFFICIENCY": "EFFICIENCY",
}

RELATIONS = {"SELF", "PARENT", "CHILD", "DESCENDANT", "ANCESTOR"}
OPERATORS = {"ALL", "ANY"}
THRESHOLD_TYPES = {"COUNT", "PERCENT", "ANY", "ALL"}

# Alert type: the REST schema accepts any int32 (no enum in the OpenAPI
# spec), so only a positive integer is required.
VALID_TYPES = None   # any positive int accepted
# Alert subtype: the vendor alertDefinitionSchema.xsd (integration SDK,
# reference/references/vmware-vcf-operations-integration-sdk) and the
# internal API's BuilderAlertSubType both enumerate exactly these five; the
# reference corpus and the compliance pak use only 18-22.  The 1-5 values
# this loader once documented are not subtypes the platform defines.
VALID_SUBTYPES = {
    18: "Availability",
    19: "Performance",
    20: "Capacity",
    21: "Compliance",
    22: "Configuration",
}

_ALERT_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
# Recommendation key grammar (an XML xs:ID, and the product's
# Recommendation-df- / Recommendation-ud- prefix rule): vcfcf_core.content_ids.


def _opt_bool_field(data: dict, key: str, path) -> bool:
    raw = data.get(key, False)
    if not isinstance(raw, bool):
        raise AlertValidationError(f"{path}: {key} must be a bool (unquoted true/false)")
    return raw


# ---------------------------------------------------------------------------
# Recommendation dataclass
# ---------------------------------------------------------------------------

@dataclass
class Recommendation:
    """A standalone recommendation definition loaded from recommendations/*.yaml.

    YAML schema:
        name: "[VCF CF] VM CPU Remediation"
        description: |
          Investigate the VM's CPU workload...
        adapter_kind: VMWARE
    """
    name: str
    description: str
    adapter_kind: str
    source_file: Optional[Path] = None
    version: str = "1.0.0"  # internal semver (released not applicable to recommendations)
    # YAML `id:` (alert_fidelity_wire_format.md): the content-import key kept
    # from a source, replacing the derived Recommendation-df-<kind>-<slug>.
    explicit_id: Optional[str] = None

    @property
    def id(self) -> str:
        """Deterministic ID matching AlertContent.xml ref= convention.

        Pattern: Recommendation-df-<adapter_kind>-<slug>
        where <slug> is the name with the factory prefix stripped (either
        spelling, so the id survives the 2026-11-12 prefix move) and
        spaces/special chars replaced with underscores.
        """
        stripped = strip_factory_prefix(self.name)
        # Replace characters outside [A-Za-z0-9_-] with underscore
        slug = re.sub(r"[^\w\-]", "_", stripped)
        # Collapse consecutive underscores
        slug = re.sub(r"_+", "_", slug).strip("_")
        # A YAML `id:` (explicit_id) is the key itself; it wins over the
        # derived form everywhere the key is read (render, validate, stock guard).
        return self.explicit_id or f"Recommendation-df-{self.adapter_kind}-{slug}"


@dataclass
class RecommendationRef:
    """A reference from an alert to a recommendation by name + priority."""
    name: str
    priority: int


# ---------------------------------------------------------------------------
# Alert dataclass
# ---------------------------------------------------------------------------

@dataclass
class AlertDef:
    name: str
    adapter_kind: str
    resource_kind: str
    criticality: str        # normalised to wire value
    impact_badge: str       # HEALTH, RISK, EFFICIENCY
    symptom_sets: dict      # raw symptom_sets dict from YAML
    type: int = 16
    sub_type: int = 19
    wait_cycles: int = 1
    cancel_cycles: int = 1
    description: str = ""
    recommendations: List[RecommendationRef] = field(default_factory=list)
    source_path: Optional[Path] = None
    released: bool = False   # publish gate
    version: str = "1.0.0"  # internal semver
    # Fidelity (alert_fidelity_wire_format.md). id: a UUID rendered as
    # AlertDefinition-<uuid> in place of the derived id. disable_in_base_policy:
    # disableInBasePolicy="true" (content-import XML only).
    id: Optional[str] = None
    disable_in_base_policy: bool = False
    # Legacy inline ``recommendations: [{description: ...}]`` entries: no
    # install path renders them, so the REST body refuses an alert that has
    # any rather than install it without them (issue #346).
    inline_recommendations: int = 0

    def validate(self, enforce_framework_prefix: bool = True) -> None:
        if not self.name or not self.name.strip():
            raise AlertValidationError("name is required")
        if enforce_framework_prefix and not has_factory_prefix(self.name):
            src = str(self.source_path) if self.source_path else self.name
            raise AlertValidationError(framework_prefix_problem(self.name, src))
        if not self.adapter_kind:
            raise AlertValidationError(f"{self.name}: adapter_kind is required")
        if not self.resource_kind:
            raise AlertValidationError(f"{self.name}: resource_kind is required")
        if self.criticality not in CRITICALITY_MAP.values():
            raise AlertValidationError(
                f"{self.name}: criticality must be one of "
                f"{sorted(set(CRITICALITY_MAP))}; got {self.criticality!r}"
            )
        if self.impact_badge not in BADGE_MAP:
            raise AlertValidationError(
                f"{self.name}: impact.badge must be one of "
                f"{sorted(BADGE_MAP)}; got {self.impact_badge!r}"
            )
        if not isinstance(self.type, int) or self.type < 1:
            raise AlertValidationError(
                f"{self.name}: type must be a positive integer; "
                f"got {self.type!r}"
            )
        if not isinstance(self.sub_type, int) or self.sub_type not in VALID_SUBTYPES:
            allowed = ", ".join(f"{k}={v}" for k, v in VALID_SUBTYPES.items())
            src = f"{self.source_path}: " if self.source_path else ""
            raise AlertValidationError(
                f"{src}{self.name}: sub_type must be one of {allowed}; "
                f"got {self.sub_type!r}"
            )
        if self.wait_cycles < 1:
            raise AlertValidationError(
                f"{self.name}: wait_cycles must be >= 1"
            )
        if self.cancel_cycles < 1:
            raise AlertValidationError(
                f"{self.name}: cancel_cycles must be >= 1"
            )
        if self.id is not None and not _ALERT_UUID_RE.match(self.id):
            src = f"{self.source_path}: " if self.source_path else ""
            raise AlertValidationError(
                f"{src}{self.name}: id must be a UUID (rendered AlertDefinition-<uuid>); got {self.id!r}"
            )
        self._validate_symptom_sets(self.symptom_sets)

    def _validate_symptom_sets(self, ss: dict) -> None:
        tag = f"{self.name}: symptom_sets"
        if not isinstance(ss, dict):
            raise AlertValidationError(f"{tag} must be a mapping")
        top_op = (ss.get("operator") or "").upper()
        if top_op not in OPERATORS:
            raise AlertValidationError(
                f"{tag}.operator must be ALL or ANY; got {top_op!r}"
            )
        sets = ss.get("sets") or []
        if not sets:
            raise AlertValidationError(
                f"{tag}: at least one set is required"
            )
        for i, s in enumerate(sets):
            self._validate_set(f"{tag}.sets[{i}]", s)

    def _validate_set(self, tag: str, s: dict) -> None:
        if not isinstance(s, dict):
            raise AlertValidationError(f"{tag} must be a mapping")
        defined_on = (s.get("defined_on") or "").upper()
        if defined_on not in RELATIONS:
            raise AlertValidationError(
                f"{tag}.defined_on must be one of {sorted(RELATIONS)}; "
                f"got {defined_on!r}"
            )
        op = (s.get("operator") or "").upper()
        if op not in OPERATORS:
            raise AlertValidationError(
                f"{tag}.operator must be ALL or ANY; got {op!r}"
            )
        symptoms = s.get("symptoms") or []
        if not symptoms:
            raise AlertValidationError(
                f"{tag}: at least one symptom reference is required"
            )
        for j, sym in enumerate(symptoms):
            if not isinstance(sym, dict):
                raise AlertValidationError(
                    f"{tag}.symptoms[{j}] must be a mapping with a 'name' key"
                )
            sym_name = sym.get("name", "")
            if not sym_name:
                raise AlertValidationError(
                    f"{tag}.symptoms[{j}]: name is required"
                )
        # Validate threshold fields for non-SELF relations
        if defined_on != "SELF":
            tt = s.get("threshold_type")
            if tt and tt not in THRESHOLD_TYPES:
                raise AlertValidationError(
                    f"{tag}.threshold_type must be one of "
                    f"{sorted(THRESHOLD_TYPES)}; got {tt!r}"
                )

    def validate_symptom_refs(self, repo_symptom_names: set[str]) -> None:
        """Secondary validation: check that all referenced symptom names
        exist in the local symptoms/ directory.  Built-in symptoms (those
        NOT carrying the factory prefix) are exempt — the loader
        cannot enumerate built-ins without a live instance connection.

        Call this from the CLI after loading the full symptoms dir.
        """
        for s in (self.symptom_sets.get("sets") or []):
            for sym in (s.get("symptoms") or []):
                name = sym.get("name", "")
                if is_factory_name(name):
                    if name not in repo_symptom_names:
                        raise AlertValidationError(
                            f"{self.name}: references symptom "
                            f"{name!r} which is not in symptoms/. "
                            f"Sync the symptom first, or check the name."
                            f"{legacy_reference_hint(name)}"
                        )

    def validate_recommendation_refs(
        self, recommendation_map: Dict[str, "Recommendation"]
    ) -> None:
        """Validate that all recommendation references resolve.

        Only references with the factory prefix (either spelling) are checked —
        built-in recommendation names are exempt (cannot enumerate without
        a live instance).

        Raises AlertValidationError with the source file path and missing
        recommendation name on failure.
        """
        for ref in self.recommendations:
            if is_factory_name(ref.name):
                if ref.name not in recommendation_map:
                    src = f" ({self.source_path})" if self.source_path else ""
                    raise AlertValidationError(
                        f"{self.name}{src}: references recommendation "
                        f"{ref.name!r} which is not in recommendations/. "
                        f"Create the recommendation file first."
                        f"{legacy_reference_hint(ref.name)}"
                    )

    def xml_symptom_set_problems(self) -> List[str]:
        """Symptom-set thresholds the content-import XML cannot carry.

        Product exports (8.18.7, 9.0.2, 9.1.1 built-in alertdefs.xml) write
        a population condition as ``aggregation`` plus, for count and
        percent, ``aggregationOperator`` and ``value``. ``threshold_type:
        ANY`` / ``ALL`` render as ``aggregation="any"`` / ``"all"``. COUNT
        and PERCENT need an ``aggregationOperator``, which the YAML has no
        field for, and a ``threshold_value`` means nothing without them, so
        the XML path refuses those rather than dropping them. A threshold on
        a SELF set is ignored by the REST path too, so it is refused here.
        """
        src = self.source_path or self.name
        out: List[str] = []
        for i, s in enumerate((self.symptom_sets or {}).get("sets") or []):
            if not isinstance(s, dict):
                continue
            tt, tv = s.get("threshold_type"), s.get("threshold_value")
            if tt is None and tv is None:
                continue
            where = f"{src}: alert {self.name!r}: symptom_sets.sets[{i}]"
            if (s.get("defined_on") or "SELF").upper() == "SELF":
                out.append(f"{where}: threshold_type / threshold_value apply to PARENT, "
                           f"CHILD, DESCENDANT and ANCESTOR sets only; remove them from this "
                           f"SELF set")
            elif tv is not None or str(tt).upper() in ("COUNT", "PERCENT"):
                out.append(f"{where}: threshold_type {tt!r} / threshold_value {tv!r} is not "
                           f"rendered on the content-import XML path (pak builds, "
                           f"AlertContent.xml in bundles): COUNT and PERCENT need an "
                           f"aggregationOperator the YAML cannot express, so the XML would "
                           f"drop the threshold. Use threshold_type ANY or ALL with no "
                           f"threshold_value")
        return out

    def recommendation_priority_map(
        self, recommendation_map: Dict[str, "Recommendation"],
        source: Optional[str] = None,
    ) -> Dict[str, int]:
        """``{recommendation key: priority}`` for the REST alert body.

        ``recommendation_map`` maps recommendation name to Recommendation.
        The REST body carries keys, not names, and the Suite API has no
        name lookup for recommendations, so every reference must resolve
        here, built-in names included. Priorities follow the measured
        Suite API rule: they start at 1 and leave no gap (equal priorities
        are allowed); anything else is a 400 (apiErrorCode 1501). Raises
        AlertValidationError instead of dropping a reference. ``source``
        names where ``recommendation_map`` came from in that message
        (default ``recommendations/``).
        Wire format: knowledge/context/wire-formats/recommendation_sync_wire_format.md.
        """
        src = self.source_path or self.name
        if self.inline_recommendations:
            raise AlertValidationError(
                f"{src}: alert {self.name!r} has {self.inline_recommendations} inline "
                f"recommendation(s) in the legacy {{description: ...}} form, which no "
                f"install path renders; move each to recommendations/ and reference "
                f"it by name and priority"
            )
        out: Dict[str, int] = {}
        for ref in self.recommendations:
            rec = recommendation_map.get(ref.name)
            if rec is None:
                where = (f"not in {source or 'recommendations/'}" if is_factory_name(ref.name) else
                         "not a recommendation the factory defines (a built-in "
                         "recommendation has no name the Suite API can look up, so "
                         "the REST body cannot reference it)")
                raise AlertValidationError(
                    f"{src}: alert {self.name!r} references recommendation "
                    f"{ref.name!r}, which is {where}"
                    f"{legacy_reference_hint(ref.name)}"
                )
            if rec.id in out:
                raise AlertValidationError(
                    f"{src}: alert {self.name!r} references recommendation "
                    f"{ref.name!r} ({rec.id}) more than once"
                )
            out[rec.id] = ref.priority
        priorities = sorted(set(out.values()))
        if priorities and priorities != list(range(1, len(priorities) + 1)):
            raise AlertValidationError(
                f"{src}: alert {self.name!r}: recommendation priorities {priorities} "
                f"must start at 1 and leave no gap (equal priorities are allowed); "
                f"the Suite API refuses anything else (400, apiErrorCode 1501)"
            )
        return out

    def to_wire(
        self,
        symptom_name_to_id: dict[str, str],
        recommendation_map: Optional[Dict[str, "Recommendation"]] = None,
    ) -> dict:
        """Serialize to the JSON body for POST /api/alertdefinitions.

        symptom_name_to_id: mapping from symptom display name to its
        server-assigned id.  Provided by the client at sync time after
        fetching the symptom list from the instance.

        recommendation_map: recommendation name to Recommendation. Required
        when the alert has recommendations; their keys and priorities go in
        the state's ``recommendationPriorityMap``
        (:meth:`recommendation_priority_map`). An alert without
        recommendations carries no map, which the Suite API reads as
        "attach none": a PUT replaces the attachment with exactly the map
        sent (recommendation_sync_wire_format.md §2).
        """
        if self.disable_in_base_policy:
            # The Suite API alert-definition schema has no such field, so the
            # REST path (sync, bundle install.py) would ship it enabled.
            raise AlertValidationError(
                f"{self.source_path or self.name}: disable_in_base_policy is only "
                f"rendered on the content-import XML path (pak builds, AlertContent.xml); "
                f"the REST alert-definition body has no such field, so this install "
                f"path would ship the alert enabled"
            )
        top_op = (self.symptom_sets.get("operator") or "ALL").upper()
        sets = self.symptom_sets.get("sets") or []

        wire_sets = [_set_to_wire(s, symptom_name_to_id, self.name) for s in sets]

        # Build the base-symptom-set. If there is exactly one set and the
        # top-level operator is trivially satisfied, we can use SYMPTOM_SET
        # directly. If multiple sets exist, wrap in a composite.
        if len(wire_sets) == 1:
            base_symptom_set = wire_sets[0]
        else:
            base_symptom_set = {
                "type": "SYMPTOM_SET_COMPOSITE",
                "operator": "AND" if top_op == "ALL" else "OR",
                "symptom-sets": wire_sets,
            }

        if recommendation_map is None and (self.recommendations or self.inline_recommendations):
            raise AlertValidationError(
                f"{self.source_path or self.name}: alert {self.name!r} has recommendations; "
                f"to_wire needs the recommendation map to attach them"
            )
        priority_map = self.recommendation_priority_map(recommendation_map or {})

        state: dict = {
            "severity": self.criticality,
            "base-symptom-set": base_symptom_set,
            "impact": {
                "impactType": "BADGE",
                "detail": self.impact_badge,
            },
        }
        if priority_map:
            state["recommendationPriorityMap"] = priority_map

        body: dict = {
            "name": self.name,
            "description": self.description,
            "adapterKindKey": self.adapter_kind,
            "resourceKindKey": self.resource_kind,
            "waitCycles": self.wait_cycles,
            "cancelCycles": self.cancel_cycles,
            "type": self.type,
            "subType": self.sub_type,
            "states": [state],
        }
        return body


def _set_to_wire(s: dict, symptom_name_to_id: dict[str, str], alert_name: str) -> dict:
    """Convert a single symptom set to its API wire representation."""
    defined_on = (s.get("defined_on") or "SELF").upper()
    op = (s.get("operator") or "ALL").upper()
    symptom_wire_op = "AND" if op == "ALL" else "OR"

    symptom_ids: List[str] = []
    for sym in (s.get("symptoms") or []):
        sym_name = sym.get("name", "")
        sid = symptom_name_to_id.get(sym_name)
        if sid is None:
            raise AlertValidationError(
                f"{alert_name}: symptom {sym_name!r} not found on instance; "
                f"sync symptoms first"
            )
        symptom_ids.append(sid)

    wire: dict = {
        "type": "SYMPTOM_SET",
        "relation": defined_on,
        "symptomSetOperator": symptom_wire_op,
        "symptomDefinitionIds": symptom_ids,
    }

    # Threshold for non-SELF population conditions
    tt = s.get("threshold_type")
    tv = s.get("threshold_value")
    if defined_on != "SELF" and tt:
        wire["aggregation"] = tt
        if tv is not None:
            wire["value"] = float(tv)

    return wire


# ---------------------------------------------------------------------------
# Recommendation loading
# ---------------------------------------------------------------------------

def load_recommendation_file(path: str | Path, enforce_framework_prefix: bool = True) -> Recommendation:
    """Load a single recommendation YAML file."""
    path = Path(path)
    try:
        data = _strict_load(path.read_text()) or {}
    except yaml.constructor.ConstructorError as exc:
        raise AlertValidationError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise AlertValidationError(f"{path}: expected a YAML mapping")

    name = str(data.get("name", "")).strip()
    if not name:
        raise AlertValidationError(f"{path}: 'name' is required")
    if enforce_framework_prefix and not has_factory_prefix(name):
        raise AlertValidationError(framework_prefix_problem(name, str(path)))
    description = str(data.get("description", "") or "").strip()
    if not description:
        raise AlertValidationError(f"{path}: 'description' is required")
    adapter_kind = str(data.get("adapter_kind", "") or "").strip()
    if not adapter_kind:
        raise AlertValidationError(f"{path}: 'adapter_kind' is required")

    version = str(data.get("version", "1.0.0") or "1.0.0").strip() or "1.0.0"

    explicit_id = None
    if "id" in data:
        explicit_id = data["id"]
        problem = recommendation_key_problem(explicit_id)
        if problem:
            raise AlertValidationError(
                f"{path}: id must be a recommendation key, rendered as the Recommendation key "
                f"and every alert's ref: {problem}"
            )

    return Recommendation(
        name=name,
        description=description,
        adapter_kind=adapter_kind,
        source_file=path,
        version=version,
        explicit_id=explicit_id,
    )


def load_recommendations(directory: str | Path, enforce_framework_prefix: bool = True) -> List[Recommendation]:
    """Load all recommendation YAML files from a directory.

    Following the pattern of load_symptoms() / load_alerts():
    - Skips non-YAML files (e.g. .gitkeep)
    - Raises on duplicate names
    - Returns an empty list if the directory does not exist
    """
    directory = Path(directory)
    if not directory.exists():
        return []
    out: List[Recommendation] = []
    seen: Dict[str, Path] = {}
    for p in sorted(directory.rglob("*.y*ml")):
        rec = load_recommendation_file(p, enforce_framework_prefix=enforce_framework_prefix)
        if rec.name in seen:
            raise AlertValidationError(
                f"duplicate recommendation name '{rec.name}' "
                f"in {p} and {seen[rec.name]}"
            )
        seen[rec.name] = p
        out.append(rec)
    _raise_on_id_collisions(recommendations=out)
    return out


def resolve_alert_recommendations(
    alert: AlertDef,
    recommendation_map: Dict[str, Recommendation],
) -> List[Tuple[int, Recommendation]]:
    """Resolve an alert's recommendation refs to (priority, Recommendation) pairs.

    Called at validate/render time.  Raises AlertValidationError for any
    factory-prefixed recommendation name that is not in the map.

    Returns:
        List of (priority, Recommendation) tuples, sorted by priority.
    """
    result: List[Tuple[int, Recommendation]] = []
    for ref in alert.recommendations:
        rec = recommendation_map.get(ref.name)
        if rec is None:
            if is_factory_name(ref.name):
                src = f" ({alert.source_path})" if alert.source_path else ""
                raise AlertValidationError(
                    f"{alert.name}{src}: references recommendation "
                    f"{ref.name!r} which is not in recommendations/. "
                    f"Create the recommendation file first."
                    f"{legacy_reference_hint(ref.name)}"
                )
            # Non-VCF prefix: treat as built-in, skip resolution
            continue
        result.append((ref.priority, rec))
    result.sort(key=lambda t: t[0])
    return result


# ---------------------------------------------------------------------------
# Alert file / dir loading
# ---------------------------------------------------------------------------


def _sub_type(raw):
    """``sub_type`` from YAML: 19 (Performance) only when absent or null.

    An explicit value, 0 included, is kept so ``validate`` rejects it.  An
    integer string ("19", or any Unicode decimal digits int() reads) becomes
    the int; anything else (a bool, a float, other text, and strings such as
    a superscript digit or "--19" that isdigit() passes but int() refuses) is
    returned as-is and fails the enum check.
    """
    if raw is None:
        return 19
    if isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        try:
            return int(raw.strip())
        except ValueError:
            return raw
    return raw


def load_file(path: str | Path, enforce_framework_prefix: bool = True) -> AlertDef:
    path = Path(path)
    try:
        data = _strict_load(path.read_text()) or {}
    except yaml.constructor.ConstructorError as exc:
        raise AlertValidationError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise AlertValidationError(f"{path}: expected a YAML mapping")

    raw_criticality = str(data.get("criticality", "") or "").strip().upper()
    wire_criticality = CRITICALITY_MAP.get(raw_criticality, raw_criticality)

    raw_badge = str(
        (data.get("impact") or {}).get("badge", "") or ""
    ).strip().upper()

    # Parse recommendations as list of RecommendationRef objects.
    # Supports two forms:
    #   New form: {name: "...", priority: 1}  — references a standalone
    #       recommendations/*.yaml by name; validated at cross-ref time.
    #   Legacy form: {description: "..."}  — inline text from old alert YAML.
    #       These are accepted but produce no RecommendationRef; the inline
    #       text is dropped at XML render time, and REST sync refuses the
    #       alert (inline_recommendations).  Existing alert YAMLs with this
    #       form still validate without error.
    raw_recs = data.get("recommendations") or []
    if not isinstance(raw_recs, list):
        raise AlertValidationError(f"{path}: recommendations must be a list")

    rec_refs: List[RecommendationRef] = []
    inline_recs = 0
    for i, r in enumerate(raw_recs):
        if not isinstance(r, dict):
            raise AlertValidationError(
                f"{path}: recommendations[{i}] must be a mapping"
            )
        rec_name = str(r.get("name", "") or "").strip()
        if not rec_name:
            # Legacy inline-description form: no cross-ref, and no install
            # path renders it. Counted so the REST body can refuse the alert
            # rather than install it without them (issue #346).
            inline_recs += 1
            continue
        rec_priority = r.get("priority", 1)
        try:
            rec_priority = int(rec_priority)
        except (TypeError, ValueError):
            raise AlertValidationError(
                f"{path}: recommendations[{i}]: 'priority' must be an integer"
            )
        rec_refs.append(RecommendationRef(name=rec_name, priority=rec_priority))

    released_raw = data.get("released", False)
    released = bool(released_raw) if isinstance(released_raw, bool) else False
    version = str(data.get("version", "1.0.0") or "1.0.0").strip() or "1.0.0"

    ad = AlertDef(
        name=str(data.get("name", "")).strip(),
        description=str(data.get("description", "") or "").strip(),
        adapter_kind=str(data.get("adapter_kind", "") or "").strip(),
        resource_kind=str(data.get("resource_kind", "") or "").strip(),
        type=int(data.get("type", 16) or 16),
        sub_type=_sub_type(data.get("sub_type")),
        wait_cycles=int(data.get("wait_cycles", 1) or 1),
        cancel_cycles=int(data.get("cancel_cycles", 1) or 1),
        criticality=wire_criticality,
        impact_badge=raw_badge,
        symptom_sets=dict(data.get("symptom_sets") or {}),
        recommendations=rec_refs,
        source_path=path,
        released=released,
        version=version,
        # The author's case is kept (alert_fidelity_wire_format.md §Ids);
        # duplicate checks compare case-insensitively.
        id=(str(data["id"]).strip() if data.get("id") is not None else None),
        disable_in_base_policy=_opt_bool_field(data, "disable_in_base_policy", path),
        inline_recommendations=inline_recs,
    )
    try:
        ad.validate(enforce_framework_prefix=enforce_framework_prefix)
    except AlertValidationError as exc:
        # Field errors name the alert; prefix the file so every message
        # names both (some already start with the path).
        if str(exc).startswith(str(path)):
            raise
        raise AlertValidationError(f"{path}: {exc}") from None
    return ad


def load_dir(directory: str | Path, enforce_framework_prefix: bool = True) -> List[AlertDef]:
    directory = Path(directory)
    if not directory.exists():
        return []
    out: List[AlertDef] = []
    seen: dict[str, Path] = {}
    for p in sorted(directory.rglob("*.y*ml")):
        ad = load_file(p, enforce_framework_prefix=enforce_framework_prefix)
        if ad.name in seen:
            raise AlertValidationError(
                f"duplicate alert name '{ad.name}' "
                f"in {p} and {seen[ad.name]}"
            )
        seen[ad.name] = p
        out.append(ad)
    _raise_on_id_collisions(alerts=out)
    return out


def _raise_on_id_collisions(**objs) -> None:
    """Two definitions that render under one id (case-insensitive) collide
    on content import: the later silently replaces the earlier. B2 of the
    2026-11-12 fidelity review; the render path runs the same check over
    its combined inputs."""
    from .render import rendered_id_collisions
    problems = rendered_id_collisions(**objs)
    if problems:
        raise AlertValidationError("\n".join(problems))
