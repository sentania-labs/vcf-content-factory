"""Classify imported dashboards by phase-2 materialization state (issue #167).

A content import materializes a dashboard in two phases. Phase 1, inside
the import operation, writes the record and parks the bundle's portability
tokens in ``entryKeys`` with ``importComplete: false``. Phase 2 runs later,
resolves the tokens to instance-local ids, clears ``entryKeys`` and sets
``importComplete: true``. Phase 2 cannot resolve a resource kind whose
adapter is not installed, and then the dashboard stays half-built for good
while the import envelope still reports FINISHED.

Evidence and wire shape:
``knowledge/context/api-surface/dashboard_import_two_phase_materialization.md``.
In a DASHBOARDS export each dashboard record carries ``importComplete`` and
``entryKeys``; ``entryKeys`` is null once phase 2 is done, otherwise
``{"resourceKind": [{"resourceKindKey", "internalId", "adapterKindKey"}],
"resource": [{..., "adapterKindKey", "name"}], "uuid": ...}``.

Pure functions: dashboard dicts and adapter-kind keys in, statuses out. The
live export and the adapter-kind read live in ``vcfcf_dashboards.client``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, List, Mapping, Optional

#: Phase 2 done: nothing to say.
COMPLETE = "complete"
#: Intermediate, first read only: phase 2 pending and every adapter kind it
#: waits on is installed. Often still running right after an import, but
#: NOT reliably transient: the 8.18.7 corpus export
#: (``scott-8.18.7-2026-09-14.zip``) has a dashboard incomplete for 19 days
#: with all four of its adapter kinds installed. Callers re-check and turn
#: whatever is still settling into :data:`INCOMPLETE` via
#: :func:`finalize_statuses`; it is never reported as fine.
SETTLING = "settling"
#: Final: still incomplete after the re-check (or with no re-check), every
#: pending adapter kind installed or unknown. Reported, naming the pending
#: adapter kinds and the ``entryKeys.resource`` names.
INCOMPLETE = "incomplete"
#: Phase 2 pending on at least one adapter kind the target does not have:
#: it will never complete until that adapter is installed.
STALLED = "stalled"
#: The dashboard was in the import but is not in the export, which does hold
#: other dashboards of the importing owner.
ABSENT = "absent"
#: The dashboard is not in the export and the export held no dashboards at
#: all for the importing owner (or none at all when the owner is not known).
#: The absence then says the export is broken, or the owner owns nothing,
#: not that this dashboard is missing: nothing could be checked.
UNCHECKED = "unchecked"


@dataclass
class MaterializationStatus:
    id: str
    name: str
    state: str
    pending_adapter_kinds: List[str] = field(default_factory=list)
    missing_adapter_kinds: List[str] = field(default_factory=list)
    #: ``entryKeys.resource[].name``: specific resources phase 2 must find.
    pending_resources: List[str] = field(default_factory=list)
    #: Seconds between the first read and the read this status came from.
    checked_after_s: int = 0
    #: False when the target's adapter kinds could not be read, so "every
    #: pending adapter kind is installed" is unknown rather than true.
    adapter_kinds_known: bool = True
    #: UNCHECKED only: the owner whose export entry was looked for ("" when
    #: not known).
    owner_user_id: str = ""


def pending_resource_names(dashboard: Mapping) -> List[str]:
    """Names in a dashboard's ``entryKeys.resource`` list (order kept, unique).

    These are specific resources (e.g. "License Usage", "NSX World") the
    dashboard binds to; phase 2 must resolve each on the target.
    """
    entry_keys = dashboard.get("entryKeys")
    if not isinstance(entry_keys, Mapping):
        return []
    names: List[str] = []
    for item in entry_keys.get("resource") or []:
        if isinstance(item, Mapping):
            n = str(item.get("name") or "").strip()
            if n and n not in names:
                names.append(n)
    return names


def pending_adapter_kinds(dashboard: Mapping) -> List[str]:
    """Adapter kinds named in a dashboard's ``entryKeys`` (sorted, unique).

    Empty when ``entryKeys`` is null or carries no ``adapterKindKey``.
    """
    entry_keys = dashboard.get("entryKeys")
    if not isinstance(entry_keys, Mapping):
        return []
    kinds = set()
    for value in entry_keys.values():
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, Mapping):
                ak = str(item.get("adapterKindKey") or "").strip()
                if ak:
                    kinds.add(ak)
    return sorted(kinds)


def is_incomplete(dashboard: Mapping) -> bool:
    """True while phase 2 has not finished.

    ``entryKeys`` non-null is the primary signal (it was non-null on exactly
    the incomplete dashboards across the recorded export); an explicit
    ``importComplete: false`` counts too.
    """
    return dashboard.get("entryKeys") is not None or dashboard.get("importComplete") is False


def classify_dashboards(
    exported: Iterable[Mapping],
    wanted: Mapping[str, str],
    installed_adapter_kinds: Optional[Iterable[str]],
    owner_export_empty: bool = False,
    owner_user_id: str = "",
) -> List[MaterializationStatus]:
    """One status per dashboard in ``wanted`` (``{id: display name}``).

    ``exported`` is the dashboard records from a DASHBOARDS export.
    ``installed_adapter_kinds`` is the target's adapter-kind keys, or None
    when they could not be read; then an incomplete dashboard is reported as
    settling with its pending kinds, never as stalled on a guess.
    ``owner_export_empty`` says the export held no dashboards at all for the
    importing owner ``owner_user_id``; a dashboard missing from such an
    export is UNCHECKED, not ABSENT, so the report tells a broken export
    from a missing dashboard.
    Ids compare case-insensitively.
    """
    by_id = {}
    for d in exported:
        did = str(d.get("id") or "").strip().lower()
        if did:
            by_id[did] = d
    installed = (
        {str(k) for k in installed_adapter_kinds}
        if installed_adapter_kinds is not None else None
    )
    out: List[MaterializationStatus] = []
    for raw_id, name in wanted.items():
        did = str(raw_id).strip().lower()
        d = by_id.get(did)
        if d is None:
            out.append(MaterializationStatus(
                id=did, name=name,
                state=UNCHECKED if owner_export_empty else ABSENT,
                owner_user_id=str(owner_user_id or "") if owner_export_empty else "",
            ))
            continue
        if not is_incomplete(d):
            out.append(MaterializationStatus(id=did, name=name, state=COMPLETE))
            continue
        pending = pending_adapter_kinds(d)
        missing = [k for k in pending if installed is not None and k not in installed]
        out.append(MaterializationStatus(
            id=did, name=name,
            state=STALLED if missing else SETTLING,
            pending_adapter_kinds=pending,
            missing_adapter_kinds=missing,
            pending_resources=pending_resource_names(d),
            adapter_kinds_known=installed is not None,
        ))
    return out


def finalize_statuses(
    statuses: Iterable[MaterializationStatus], checked_after_s: int
) -> List[MaterializationStatus]:
    """Turn every remaining SETTLING into INCOMPLETE, stamping the wait.

    Call this on the last read (after the re-check, or on the only read when
    no re-check runs). A dashboard is never reported as fine merely because
    every adapter it waits on is installed.
    """
    out: List[MaterializationStatus] = []
    for st in statuses:
        st.checked_after_s = int(checked_after_s)
        if st.state == SETTLING:
            st.state = INCOMPLETE
        out.append(st)
    return out


#: What a broken owner export is and its probable (one measured) cause, shared by the
#: ABSENT message and the export verification. Evidence:
#: knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.
EXPORT_BROKEN_CAUSE = (
    "A broken export drops every dashboard of one owner, stock ones "
    "included, while the export task still reports FINISHED with no error "
    "and configuration.json still counts them. Probable cause: a built "
    "dashboard of that owner has a widget config the exporter cannot read, "
    "a 'resource' array whose elements carry resourceId/resourceName "
    "instead of id/name (view-bridge log: 'failed to export Dashboards for "
    "user <id>. Error: JSONObject[\"id\"] not found'). Deleting the "
    "offending dashboard makes the next export whole again."
)


def _quoted(names: Iterable[str]) -> str:
    return ", ".join(f"'{n}'" for n in names)


def _the_resources(names: List[str]) -> str:
    """``the resource 'A'`` or ``the resources 'A', 'B'``."""
    noun = "resource" if len(names) == 1 else "resources"
    return f"the {noun} {_quoted(names)}"


def describe_status(status: MaterializationStatus) -> str:
    """One operator-facing sentence for a non-complete status ("" if complete)."""
    resources = (
        f" It also binds {_the_resources(status.pending_resources)}."
        if status.pending_resources else ""
    )
    if status.state == STALLED:
        kinds = ", ".join(status.missing_adapter_kinds)
        verb = "is" if len(status.missing_adapter_kinds) == 1 else "are"
        return (
            f"dashboard '{status.name}' is installed but cannot finish "
            f"building: it is waiting on {kinds}, which {verb} not installed "
            f"on this instance. Its widgets that use those resource kinds "
            f"stay empty until the adapter is installed; re-importing does "
            f"not help.{resources}"
        )
    if status.state in (INCOMPLETE, SETTLING):
        kinds = ", ".join(status.pending_adapter_kinds) or "(none named)"
        kind_noun = (
            "adapter kind" if len(status.pending_adapter_kinds) == 1 else "adapter kinds"
        )
        res = (
            f" and {_the_resources(status.pending_resources)}"
            if status.pending_resources else ""
        )
        named = (
            "the named resource exists"
            if len(status.pending_resources) == 1 else
            "the named resources exist"
        )
        installed = (
            "Every adapter kind is installed, so it may still finish"
            if status.adapter_kinds_known else
            "The installed adapter kinds could not be read, so a missing "
            "adapter is not ruled out; it may still finish"
        )
        return (
            f"dashboard '{status.name}' had not finished building "
            f"{status.checked_after_s} s after the import. It waits on the "
            f"{kind_noun} {kinds}{res}. {installed} (the background pass "
            f"can take about 20 minutes; opening it once in the UI is "
            f"faster), but it does not always: a factory dashboard stayed "
            f"incomplete for 19 days with every adapter installed. If it is "
            f"still incomplete later, check that {named} "
            f"on this instance."
        )
    if status.state == UNCHECKED:
        owner = f" for owner {status.owner_user_id}" if status.owner_user_id else ""
        return (
            f"dashboard '{status.name}' ({status.id}) could not be checked: "
            f"the DASHBOARDS export returned no dashboards at all{owner}. "
            f"That is not evidence this dashboard is absent. Either the "
            f"owner's dashboard export is broken or the owner owns no "
            f"dashboards. {EXPORT_BROKEN_CAUSE} Look for the dashboard in "
            f"the UI to tell the two apart."
        )
    if status.state == ABSENT:
        return (
            f"dashboard '{status.name}' ({status.id}) was in the import but is "
            f"not on the instance afterwards. The importer can drop a whole "
            f"dashboard silently (for example a widget type this Ops build "
            f"lacks); check the instance."
        )
    return ""


# --------------------------------------------------------------------------
# Export verification: does the owner's DASHBOARDS export still hold every
# synced dashboard once they are built?
# --------------------------------------------------------------------------

#: Every synced dashboard is in the owner's export entry and built.
EXPORT_OK = "ok"
#: The export holds no ``dashboards/<owner>`` entry (or an empty one): the
#: owner's export is broken.
EXPORT_OWNER_MISSING = "owner_missing"
#: The owner's entry is there but lacks some synced dashboards.
EXPORT_IDS_MISSING = "ids_missing"
#: Every synced dashboard is in the export but some are still building, so
#: nothing can be concluded yet (the export works until a dashboard is built).
EXPORT_BUILDING = "building"


@dataclass
class ExportVerifyResult:
    state: str
    owner_user_id: str
    #: Number of synced dashboards looked for.
    wanted: int = 0
    #: Dashboards in the owner's export entry, whatever their ids.
    owner_total: int = 0
    #: ``(id, name)`` of synced dashboards not in the owner's entry.
    missing: List[tuple] = field(default_factory=list)
    #: ``(id, name)`` of synced dashboards in the entry but still building.
    building: List[tuple] = field(default_factory=list)
    #: Seconds from the start of the verification to its end: the export
    #: reads themselves plus any sleeps between them. With one read it is
    #: only how long that read took, not a wait for the build.
    waited_s: int = 0
    #: True when an earlier read in the same run held the owner's entry (a
    #: verification read, or the materialization check's reads right after
    #: the import): the export broke during this run.
    owner_seen_earlier: bool = False
    #: Set when reads after the one this verdict came from failed for a
    #: reason of their own: the last such error, so the verdict is known to
    #: be older than the wait. A read the deadline cut off is not one.
    read_error: str = ""
    #: True when the run's first read after the import (the materialization
    #: check's, before any wait for the build) already lacked the owner's
    #: entry and no later read held it. False also means "no such read".
    owner_missing_after_import: bool = False
    #: Seconds between the read this verdict came from and the end of the
    #: verification, when a later read did not finish (failed, or was still
    #: running at the deadline); 0 when the verdict is from the last read.
    reading_age_s: int = 0
    #: Export reads the verification started, failed ones included; 0 when
    #: not recorded (a result that did not come from
    #: ``verify_dashboard_export``). 1 means nothing was waited for: the
    #: verdict is what the first read found.
    reads: int = 0

    @property
    def ok(self) -> bool:
        return self.state == EXPORT_OK


def judge_dashboard_export(
    by_owner: Mapping[str, Iterable[Mapping]],
    owner_user_id: str,
    wanted: Mapping[str, str],
) -> ExportVerifyResult:
    """Judge one DASHBOARDS export by what the zip holds, nothing else.

    ``by_owner`` is ``dashboards_by_owner_from_export_zip(zip)``; ``wanted``
    is ``{dashboard id: name}`` for the dashboards just synced under
    ``owner_user_id``. The export task's state and the zip's
    ``configuration.json`` counts are deliberately not inputs: both report
    success when the exporter dropped an owner.
    Ids and the owner compare case-insensitively.
    """
    owner = str(owner_user_id or "").strip().lower()
    owned: list = []
    for key, dashboards in by_owner.items():
        if str(key).strip().lower() == owner:
            owned.extend(dashboards)
    result = ExportVerifyResult(
        state=EXPORT_OK, owner_user_id=str(owner_user_id or ""),
        wanted=len(wanted), owner_total=len(owned),
    )
    if not owned:
        result.state = EXPORT_OWNER_MISSING
        result.missing = [(str(i).strip().lower(), n) for i, n in wanted.items()]
        return result
    by_id = {str(d.get("id") or "").strip().lower(): d for d in owned}
    for raw_id, name in wanted.items():
        did = str(raw_id).strip().lower()
        d = by_id.get(did)
        if d is None:
            result.missing.append((did, name))
        elif is_incomplete(d):
            result.building.append((did, name))
    if result.missing:
        result.state = EXPORT_IDS_MISSING
    elif result.building:
        result.state = EXPORT_BUILDING
    return result


def describe_export_verify(result: ExportVerifyResult) -> str:
    """One operator-facing paragraph for an export verification verdict."""
    where = f"dashboards/{result.owner_user_id}"
    if result.reads == 1:
        # One read, no sleep: whatever it found was already so when the
        # verification started. waited_s is then only that read's duration.
        waited = " at the first read, with no wait for the build"
    elif result.waited_s:
        waited = f" after waiting {result.waited_s} s for the build"
    else:
        waited = ""
    stale = (
        f" The export could not be read after that, so this is the last "
        f"reading, not the current one: {result.read_error}"
        if result.read_error else
        # No error to report: the deadline cut the last read off. Say how
        # old the reading is without blaming the export.
        f" The last read was still running when the time ran out, so this "
        f"reading is {result.reading_age_s} s old."
        if result.reading_age_s else ""
    )
    if result.state == EXPORT_OK:
        return (
            f"the DASHBOARDS export holds all {result.wanted} synced "
            f"dashboard(s), built, under {where} "
            f"({result.owner_total} dashboard(s) in that entry){waited}"
        )
    names = _quoted(n for _i, n in result.missing)
    if result.state == EXPORT_OWNER_MISSING:
        if result.owner_seen_earlier:
            when = (
                " The entry was there earlier in this run, after the import, "
                "and is gone now, so the export broke during this run: one of "
                "this sync's dashboards is the probable cause (the export "
                "works until a dashboard is built and breaks when it finishes "
                "building)."
            )
        elif result.owner_missing_after_import:
            when = (
                " The entry was already missing at the first read after the "
                "import, before the wait for the build, and at every read "
                "since, so the export was most likely broken before this "
                "sync's dashboards were built: a dashboard of this owner "
                "installed earlier may be the cause, as well as one of this "
                "sync's (a re-sync over an installed broken version included)."
            )
        else:
            # Only what is known: no read of this run predates the wait.
            when = (
                " The entry was missing at every read this verification made, "
                "and this run has no earlier read to compare with, so this "
                "cannot tell a dashboard of this owner installed earlier from "
                "one of this sync's (a re-sync over an installed broken "
                "version included): either may be the cause."
            )
        return (
            f"the DASHBOARDS export holds no {where} entry{waited}: the "
            f"export of every dashboard this owner has is broken. Backups, "
            f"/extract, content migration and the factory's own post-import "
            f"checks see none of them. {EXPORT_BROKEN_CAUSE}{when} Synced: "
            f"{names}.{stale}"
        )
    if result.state == EXPORT_IDS_MISSING:
        ids = ", ".join(f"'{n}' ({i})" for i, n in result.missing)
        return (
            f"the DASHBOARDS export holds {where} with {result.owner_total} "
            f"dashboard(s){waited}, but not {len(result.missing)} of the "
            f"{result.wanted} synced: {ids}. Probable cause: the importer "
            f"dropped the dashboard without a word (for example a widget "
            f"type this Ops build lacks), or it was deleted or is owned by "
            f"another account. The owner's export itself works.{stale}"
        )
    names = _quoted(n for _i, n in result.building)
    return (
        f"{len(result.building)} of {result.wanted} synced dashboard(s) "
        f"had not finished building{waited}: {names}. The export works "
        f"until a dashboard is built, so a check now would pass falsely and "
        f"nothing is concluded. The build is a periodic server job (about "
        f"every ten minutes); verify again later or raise the timeout.{stale}"
    )
