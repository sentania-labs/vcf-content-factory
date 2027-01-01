"""Alert sync with recommendations, shared by ``vcfcf_alerts sync`` and the
bundle-sync handler (issue #346).

The hybrid ``knowledge/context/wire-formats/recommendation_sync_wire_format.md``
recommends:

1. Refuse, before anything is sent, every alert whose recommendations do not
   resolve to keys with valid priorities, and the whole run when a
   recommendation key has no ``Recommendation-df-`` / ``-ud-`` prefix (content
   import fails the whole file on one, silently). Then, after reading the
   instance's symptoms and still before any import, refuse every alert whose
   body cannot be built (a symptom not on the instance), and leave out each
   recommendation only refused alerts use, so a refused alert orphans none.
2. Import the recommendations by content zip (REST cannot create one under
   the factory's key) and require the RECOMMENDATION_DEFINITIONS summary to
   be FINISHED with ``imported == total``; then GET each key.
3. Sync each alert by REST as before, with ``recommendationPriorityMap``
   carrying the YAML's keys and priorities on POST and PUT.
4. Read each alert back and require exactly the map sent.

The YAML owns the attachment. A PUT replaces it with the map sent, so an
alert with no recommendations in its YAML sends no map, and a recommendation
attached on the instance but not named in the YAML is detached. Each such
detachment is reported (a ``warn`` event), never done silently.

Delete: the alert first, then each factory recommendation it had attached,
unforced; a 500 "is referenced by" means another alert still uses it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from vcfcf_core.alerts.recommendation_import import (
    content_import_key_problem,
    priority_map_mismatch,
    attached_recommendation_keys,
    recommendation_import_problems,
    recommendation_import_skipped,
)
from vcfcf_core.naming import is_factory_name

from .client import VCFOpsAlertsError
from .loader import AlertValidationError


@dataclass
class SyncEvent:
    """One line of a sync or delete report.

    status: ``ok``, ``warn`` (done, needs a look: a detachment), ``info``
    (context, e.g. the import summary) or ``failed``. kind: ``alert``,
    ``recommendation``, ``import``, ``symptoms`` or ``detach``. ident: the
    alert id or recommendation key, when there is one.
    """
    status: str
    kind: str
    name: str
    message: str = ""
    ident: str = ""
    action: str = ""


def failed(events: Iterable[SyncEvent]) -> bool:
    return any(e.status == "failed" for e in events)


def _plan(alerts, recommendations, install_all: bool, source: Optional[str] = None):
    """(maps, recs_to_install, events, abort) with no instance call.

    maps: alert name -> priority map, for every alert that resolves.
    abort: a recommendation to be sent has a key content import refuses.
    """
    rec_by_name = {r.name: r for r in recommendations}
    events: List[SyncEvent] = []
    maps: Dict[str, Dict[str, int]] = {}
    for a in alerts:
        try:
            maps[a.name] = a.recommendation_priority_map(rec_by_name, source=source)
        except AlertValidationError as exc:
            events.append(SyncEvent("failed", "alert", a.name, str(exc)))
    if install_all:
        to_install = list(recommendations)
    else:
        wanted = {k for m in maps.values() for k in m}
        to_install = [r for r in recommendations if r.id in wanted]
    abort = False
    for r in to_install:
        problem = content_import_key_problem(r.id)
        if problem:
            abort = True
            events.append(SyncEvent("failed", "recommendation", r.name,
                                    f"{problem}. Nothing was sent.", ident=r.id))
    return maps, to_install, events, abort


def _drop_refused_only(to_install, maps: Dict[str, Dict[str, int]], sendable: Set[str]):
    """``(to_install, skipped)``: ``to_install`` without each recommendation
    that only refused alerts reference (an alert in ``maps``, alert name to
    the keys it references, not in ``sendable``), and those as
    ``(recommendation, [alert name, ...])``.

    A recommendation no alert references stays: bundle sync installs every
    one its manifest lists, and only a refusal decides one is not needed.
    """
    used = {k for n, m in maps.items() if n in sendable for k in m}
    refused_users: Dict[str, List[str]] = {}
    for n, m in maps.items():
        if n not in sendable:
            for k in m:
                refused_users.setdefault(k, []).append(n)
    keep, skipped = [], []
    for r in to_install:
        if r.id in refused_users and r.id not in used:
            skipped.append((r, sorted(refused_users[r.id])))
        else:
            keep.append(r)
    return keep, skipped


def _install_recommendations(client, recs) -> Tuple[List[SyncEvent], Set[str]]:
    """Import ``recs`` and verify each key. Returns events and the keys that
    did not install."""
    events: List[SyncEvent] = []
    keys = {r.id for r in recs}
    try:
        result = client.import_recommendations(recs)
    except VCFOpsAlertsError as exc:
        events.append(SyncEvent("failed", "import", "recommendation import", str(exc)))
        return events, keys
    for s in (result or {}).get("operationSummaries") or []:
        if isinstance(s, dict) and s.get("contentType") == "RECOMMENDATION_DEFINITIONS":
            events.append(SyncEvent(
                "info", "import", "RECOMMENDATION_DEFINITIONS",
                f"state={s.get('state')} imported={s.get('imported')} "
                f"skipped={s.get('skipped')} failed={s.get('failed')} total={s.get('total')}"))
    problems = recommendation_import_problems(result, len(recs))
    if problems:
        for p in problems:
            events.append(SyncEvent("failed", "import", "recommendation import", p))
        return events, keys
    skipped = recommendation_import_skipped(result)
    if skipped:
        # Never observed on 8.18.7 or 9.0.2 (force=true re-imports, changed
        # or not, report imported); tolerated because 9.1.1 and force=false
        # are unmeasured. Present is decided by the read-back below.
        events.append(SyncEvent(
            "warn", "import", "recommendation import",
            f"{skipped} of {len(recs)} skipped by the importer: present if the "
            f"read-back finds them, but their text may not have been updated"))
    missing: Set[str] = set()
    for r in recs:
        try:
            found = client.get_recommendation(r.id)
        except VCFOpsAlertsError as exc:
            # Not 200 and not 404: an error, never taken as present or absent.
            events.append(SyncEvent("failed", "recommendation", r.name, str(exc), ident=r.id))
            missing.add(r.id)
            continue
        if found is None:
            events.append(SyncEvent(
                "failed", "recommendation", r.name,
                "the import finished, but GET /api/recommendations/"
                f"{r.id} answers 404", ident=r.id))
            missing.add(r.id)
        else:
            events.append(SyncEvent("ok", "recommendation", r.name, "present on the instance",
                                    ident=r.id, action="imported"))
    return events, missing


def _foreign_attachments(client, keys: Set[str], factory_alert_names: Set[str]):
    """``{key: [alert name, ...]}`` for each of ``keys`` already attached
    to an alert the factory does not define (name not factory-prefixed and
    not among the alerts being synced). One ``list_alerts`` pass.

    The stock-id guard's baseline holds only the recommendation keys seen
    on two instances (#394), so this is still what stops an import
    (``force=true``, upsert by key) from rewriting a recommendation someone
    else owns under any other key."""
    out: Dict[str, List[str]] = {}
    for ad in client.list_alerts():
        name = ad.get("name") or ""
        if is_factory_name(name) or name in factory_alert_names:
            continue
        # Every state: a later severity's map counts as much as the first.
        for key in attached_recommendation_keys(ad):
            if key in keys:
                out.setdefault(key, []).append(name or ad.get("id", "?"))
    return out


def sync_alerts(client, alerts, recommendations, *, install_all: bool = False,
                recommendation_source: Optional[str] = None) -> List[SyncEvent]:
    """Install the recommendations, then each alert with its attachment,
    then check each attachment. ``recommendations`` is every Recommendation
    the alerts may reference; only the referenced ones are imported unless
    ``install_all`` (bundle sync, which installs what the manifest lists).
    Either way a recommendation that only refused alerts use (a symptom not
    on the instance, say) is not imported; it is reported ``skipped``.
    ``recommendation_source`` names where they came from in a missing-
    reference message. Any ``failed`` event means the sync did not fully
    apply."""
    alerts = list(alerts)
    recommendations = list(recommendations)
    maps, to_install, events, abort = _plan(alerts, recommendations, install_all,
                                            recommendation_source)
    if abort:
        return events

    try:
        sym_map = client.get_symptom_name_to_id_map()
    except VCFOpsAlertsError as exc:
        events.append(SyncEvent("failed", "symptoms", "symptom resolution", str(exc)))
        return events

    # Which alerts can be sent is settled before anything is imported: an
    # alert whose body cannot be built (a symptom not on the instance, most
    # often) is refused here, and a recommendation only refused alerts use
    # is not imported, so a refused alert leaves nothing orphaned behind.
    rec_by_name = {r.name: r for r in recommendations}
    wires: Dict[str, dict] = {}
    for a in alerts:
        if a.name not in maps:
            continue  # refused in _plan
        try:
            wires[a.name] = a.to_wire(sym_map, rec_by_name)
        except AlertValidationError as exc:
            events.append(SyncEvent("failed", "alert", a.name, f"not synced: {exc}"))
    # Every alert's references, the refused ones' too: an alert refused in
    # _plan (a reference the set does not define, legacy inline text) has no
    # map, but the references that do resolve still name recommendations
    # only it may use.
    refs: Dict[str, Dict[str, int]] = {}
    for a in alerts:
        refs[a.name] = maps.get(a.name) or {
            rec_by_name[ref.name].id: ref.priority
            for ref in (getattr(a, "recommendations", None) or []) if ref.name in rec_by_name}
    to_install, skipped = _drop_refused_only(to_install, refs, set(wires))
    for r, users in skipped:
        events.append(SyncEvent(
            "warn", "recommendation", r.name,
            f"not imported: only {', '.join(users)} use{'s' if len(users) == 1 else ''} "
            f"it, and {'it is' if len(users) == 1 else 'they are'} refused above",
            ident=r.id, action="skipped"))

    not_installed: Set[str] = set()
    if to_install:
        try:
            foreign = _foreign_attachments(client, {r.id for r in to_install},
                                           {a.name for a in alerts})
        except VCFOpsAlertsError as exc:
            events.append(SyncEvent("failed", "import", "recommendation import",
                                    f"cannot check who uses the keys, nothing imported: {exc}"))
            foreign, to_install = {}, []
            not_installed = {k for m in maps.values() for k in m}
        for r in [r for r in to_install if r.id in foreign]:
            events.append(SyncEvent(
                "failed", "recommendation", r.name,
                f"key already attached to {', '.join(sorted(foreign[r.id]))}, an alert the "
                f"factory does not define; importing would rewrite that recommendation. "
                f"Not sent", ident=r.id))
            not_installed.add(r.id)
        to_install = [r for r in to_install if r.id not in foreign]
    if to_install:
        rec_events, missing = _install_recommendations(client, to_install)
        events.extend(rec_events)
        not_installed |= missing

    for a in alerts:
        if a.name not in wires:
            continue  # refused in _plan or above
        want = maps[a.name]
        blocked = sorted(k for k in want if k in not_installed)
        if blocked:
            events.append(SyncEvent(
                "failed", "alert", a.name,
                f"not synced: recommendation(s) {', '.join(blocked)} did not install"))
            continue
        wire = wires[a.name]
        try:
            existing = client.find_by_name(a.name)
            if existing:
                result = client.update_alert(existing["id"], wire)
                action, aid = "updated", existing["id"]
            else:
                result = client.create_alert(wire)
                action, aid = "created", (result or {}).get("id")
        except VCFOpsAlertsError as exc:
            events.append(SyncEvent("failed", "alert", a.name, str(exc)))
            continue
        n = len(want)
        events.append(SyncEvent(
            "ok", "alert", a.name,
            f"recommendations: {n} attached" if n else "recommendations: none",
            ident=aid or "", action=action))
        if existing:
            # The PUT replaces every state with the one sent, so a key in any
            # earlier state that is not in the YAML is detached.
            for key in sorted(attached_recommendation_keys(existing) - set(want)):
                events.append(SyncEvent(
                    "warn", "detach", a.name,
                    "was attached on the instance and is not named in the YAML",
                    ident=key, action="detached"))
        if not aid:
            events.append(SyncEvent("failed", "alert", a.name,
                                    f"{action}, but the response carries no id to read back"))
            continue
        try:
            back = client.get_alert(aid)
        except VCFOpsAlertsError as exc:
            events.append(SyncEvent("failed", "alert", a.name,
                                    f"{action}, but the read-back failed: {exc}", ident=aid))
            continue
        mismatch = priority_map_mismatch(want, back)
        if mismatch:
            events.append(SyncEvent("failed", "alert", a.name,
                                    f"{action}, but {mismatch}", ident=aid))
    return events


_REFERENCED_BY = re.compile(r"is referenced by Alert Definition\(s\)\s*\[\s*(.*?)\s*\]")


def delete_recommendation(client, key: str, *, check_absent: bool = False) -> SyncEvent:
    """Delete one factory recommendation, unforced, and say what happened.

    action ``deleted`` (DELETE answered and the by-key GET now answers 404),
    ``kept`` (500 "is referenced by": another alert still uses it, not an
    error; the alerts it names are quoted) or ``absent`` (``check_absent``
    and the by-key GET already answered 404 before the DELETE). Anything
    else is ``failed``: a survivor after DELETE, or a status that is neither
    200 nor 404 on the GET. Never ``force``: it leaves a dangling id in every
    alert that uses the key.
    """
    try:
        if check_absent and client.get_recommendation(key) is None:
            return SyncEvent("info", "recommendation", key, "already absent",
                             ident=key, action="absent")
        outcome, text = client.delete_recommendation(key)
        if outcome == "referenced":
            m = _REFERENCED_BY.search(text or "")
            who = f"referenced by {m.group(1)}" if m and m.group(1) else f"server: {text}"
            return SyncEvent("info", "recommendation", key,
                             f"kept: another alert still uses it ({who})",
                             ident=key, action="kept")
        if client.get_recommendation(key) is not None:
            return SyncEvent("failed", "recommendation", key,
                             "DELETE answered success but it is still on the instance",
                             ident=key)
    except VCFOpsAlertsError as exc:
        return SyncEvent("failed", "recommendation", key, str(exc), ident=key)
    return SyncEvent("ok", "recommendation", key, "", ident=key, action="deleted")


def delete_alert_and_recommendations(client, alert: dict, owned_keys: Set[str],
                                     keep: Iterable[str] = ()) -> List[SyncEvent]:
    """Delete ``alert`` (an instance alert body with ``id`` and ``states``),
    then each recommendation it had attached (any state) whose key is in
    ``owned_keys`` (the factory's), via :func:`delete_recommendation`.
    Recommendations the factory does not define are kept. A key in ``keep``
    (one the caller keeps and has already reported, such as a recommendation
    another bundle lists) is left alone and not reported again."""
    keep = set(keep)
    events: List[SyncEvent] = []
    name, aid = alert.get("name", "?"), alert["id"]
    attached = sorted(attached_recommendation_keys(alert))  # all states
    try:
        client.delete_alert(aid)
    except VCFOpsAlertsError as exc:
        events.append(SyncEvent("failed", "alert", name, str(exc), ident=aid))
        return events
    events.append(SyncEvent("ok", "alert", name, "", ident=aid, action="deleted"))
    for key in attached:
        if key in keep:
            continue
        if key not in owned_keys:
            events.append(SyncEvent("info", "recommendation", key,
                                    "kept: not a recommendation the factory defines",
                                    ident=key, action="kept"))
            continue
        events.append(delete_recommendation(client, key))
    return events


def format_event(e: SyncEvent) -> Optional[str]:
    """The CLI line for ``e`` (stdout unless ``failed``)."""
    if e.status == "failed":
        what = f"recommendation {e.name} ({e.ident})" if e.kind == "recommendation" and e.ident \
            and e.ident != e.name else e.name
        return f"FAILED   {what}: {e.message}"
    if e.kind == "import" and e.status == "warn":
        return f"WARN     {e.name}: {e.message}"
    if e.kind == "import":
        return f"  {e.name:27s} {e.message}"
    if e.kind == "detach":
        return f"detached  {e.ident}  from {e.name}: {e.message}"
    if e.kind == "recommendation":
        label = e.name if e.name != e.ident else ""
        tail = f"  {e.message}" if e.message else ""
        return f"{(e.action or 'ok'):8s}  {e.ident}  {label}{tail}".rstrip()
    tail = f"  {e.message}" if e.message else ""
    return f"{(e.action or e.status):8s}  {e.ident}  {e.name}{tail}"
