"""Recommendations by content-zip import, and the checks around it (issue #346).

Pure: builds the import zip and reads the import result and alert read-back;
no I/O. The factory REST side (``vcfcf_alerts``) sends and polls.

Measured on 8.18.7 and 9.0.2 (``knowledge/context/wire-formats/
recommendation_sync_wire_format.md``):

- ``POST /api/recommendations`` refuses any ``id`` and assigns
  ``Recommendation-ud-<uuid>``, so REST cannot create a recommendation under
  the factory's key. A content import of ``recommendationdefs.xml`` keeps
  the key as sent and upserts on it.
- A key without the ``Recommendation-df-`` / ``Recommendation-ud-`` prefix
  fails the whole file without a word: the summary says ``state: FAILED``,
  ``failed: 0``, ``errorMessages: []``, under a top-level ``FINISHED``. The
  zip builder refuses such a key, and the result check reads each summary's
  ``state`` and requires ``imported + skipped == total`` with no failures;
  presence is then read back per key.
- An alert's attachment is ``states[].recommendationPriorityMap``, one map
  per state (the schema allows one state per severity; the factory writes
  one); the key is absent on read-back when nothing is attached.
"""
from __future__ import annotations

import io
import json
import zipfile
from typing import Dict, Iterable, List, Optional, Set

from vcfcf_core.alerts.render import render_alert_content_xml
from vcfcf_core.content_ids import (
    RECOMMENDATION_PAK_PREFIX,
    RECOMMENDATION_USER_PREFIX,
    recommendation_key_problem,
)

#: ``operationSummaries[].contentType`` of a recommendation import.
RECOMMENDATION_CONTENT_TYPE = "RECOMMENDATION_DEFINITIONS"
#: The member name a RECOMMENDATION_DEFINITIONS export writes.
RECOMMENDATION_MEMBER = "recommendationdefs.xml"


def content_import_key_problem(key) -> Optional[str]:
    """Why ``key`` cannot be sent in a recommendation content import, or None.

    Stricter than the YAML rule (:func:`recommendation_key_problem`, which
    accepts a bare key because the pak path imports one): content import
    fails the whole ``recommendationdefs.xml`` on a bare key, and reports it
    only as a FAILED summary with ``failed: 0``.
    """
    problem = recommendation_key_problem(key)
    if problem:
        return problem
    if not key.startswith((RECOMMENDATION_PAK_PREFIX, RECOMMENDATION_USER_PREFIX)):
        return (
            f"recommendation key {key!r} has no {RECOMMENDATION_PAK_PREFIX!r} or "
            f"{RECOMMENDATION_USER_PREFIX!r} prefix. A content import fails the whole "
            f"recommendation file on such a key and reports it only as state FAILED "
            f"with failed 0 (measured 8.18.7 and 9.0.2), so it is refused before "
            f"anything is sent. A bare key installs only through a pak"
        )
    return None


def build_recommendation_import_zip(
    recommendations: Iterable,
    owner_user_id: str,
    marker_filename: str,
) -> bytes:
    """The content zip ``POST /api/content/operations/import`` takes for
    ``recommendations`` (Recommendation objects): the marker, whose content
    is the owner user uuid; ``configuration.json`` with the count; and
    ``recommendationdefs.xml`` (the renderer's ``<Recommendations>`` block,
    the export's shape). Raises ValueError on an empty list or a key
    :func:`content_import_key_problem` refuses, before anything is built.
    """
    recs = list(recommendations)
    if not recs:
        raise ValueError("no recommendations to import")
    problems = [p for p in (content_import_key_problem(r.id) for r in recs) if p]
    if problems:
        raise ValueError("\n".join(problems))
    xml = render_alert_content_xml([], [], recommendations=recs)
    config = {"recommendations": len(recs), "type": "CUSTOM"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(marker_filename, owner_user_id)
        z.writestr("configuration.json", json.dumps(config, indent=3))
        z.writestr(RECOMMENDATION_MEMBER, xml)
    return buf.getvalue()


def _count(value):
    """A summary counter as an int, or None when it is not a whole number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


def recommendation_import_problems(result, sent: int) -> List[str]:
    """Every reason the import ``result`` does not show that all ``sent``
    recommendations reached the importer cleanly; empty when it does.

    Accepted: top-level ``state`` FINISHED, and every
    RECOMMENDATION_DEFINITIONS summary (at least one) with ``state``
    FINISHED, ``failed == 0`` and ``imported + skipped == total == sent``.
    ``failed: 0`` alone proves nothing: the bare-key failure reports it under
    a FAILED summary state. ``skipped`` was not observed on 8.18.7 or 9.0.2
    (five ``force=true`` imports, new, identical and changed, all reported
    ``imported == total``); it is accepted because 9.1.1 and ``force=false``
    are unmeasured. A skip is surfaced by :func:`recommendation_import_skipped`,
    and presence is decided by reading each key back, not by these counters.
    """
    if not isinstance(result, dict):
        return [f"the import returned no readable result ({result!r})"]
    out: List[str] = []
    if result.get("state") != "FINISHED":
        out.append(f"the import task ended in state {result.get('state')!r}, not FINISHED"
                   f" (errorCode {result.get('errorCode')!r})")
    summaries = _summaries(result)
    if not summaries:
        out.append(f"the import result has no {RECOMMENDATION_CONTENT_TYPE} summary, so "
                   f"nothing shows the recommendations imported")
    for s in summaries:
        counts = {k: s.get(k) for k in ("total", "imported", "skipped", "failed")}
        shown = " ".join(f"{k}={v}" for k, v in counts.items())
        msgs = s.get("errorMessages") or []
        tail = f"; errorMessages: {msgs}" if msgs else "; no error message"
        if s.get("state") != "FINISHED":
            out.append(f"{RECOMMENDATION_CONTENT_TYPE} summary state {s.get('state')!r} "
                       f"({shown}){tail}. A FAILED summary with failed=0 is how a key "
                       f"the importer refuses shows up: none of the file was created")
            continue
        # total and imported must be present; an absent skipped or failed is 0.
        total, imported = _count(counts["total"]), _count(counts["imported"])
        skipped = 0 if counts["skipped"] is None else _count(counts["skipped"])
        failed = 0 if counts["failed"] is None else _count(counts["failed"])
        if None in (total, imported, skipped, failed):
            out.append(f"{RECOMMENDATION_CONTENT_TYPE} summary counters are not whole "
                       f"numbers ({shown}){tail}")
        elif failed:
            out.append(f"{RECOMMENDATION_CONTENT_TYPE}: {failed} failed ({shown}){tail}")
        elif imported + skipped != total or total != sent:
            out.append(f"{RECOMMENDATION_CONTENT_TYPE}: imported {imported} + skipped "
                       f"{skipped} of total {total}, {sent} sent ({shown}){tail}")
    return out


def recommendation_import_skipped(result) -> int:
    """How many recommendations the RECOMMENDATION_DEFINITIONS summaries
    report skipped (0 when unreadable). A skipped key may be present with
    its old text; the caller warns and reads the key back."""
    n = 0
    for s in _summaries(result):
        c = _count(s.get("skipped")) if s.get("skipped") is not None else 0
        n += c or 0
    return n


def _summaries(result) -> list:
    if not isinstance(result, dict):
        return []
    return [s for s in (result.get("operationSummaries") or [])
            if isinstance(s, dict) and s.get("contentType") == RECOMMENDATION_CONTENT_TYPE]


def _state_map(state) -> Dict[str, int]:
    """One state's ``recommendationPriorityMap``; ``{}`` when the key is
    absent, which is how the server shows "nothing attached"."""
    if not isinstance(state, dict):
        return {}
    got = state.get("recommendationPriorityMap") or {}
    return dict(got) if isinstance(got, dict) else {}


def attached_recommendation_keys(alert: dict) -> Set[str]:
    """Every recommendation key attached to ``alert`` (a ``GET
    /api/alertdefinitions/{id}`` body or a list item), across **all** its
    states. The alert-definition schema allows one state per severity, each
    with its own ``recommendationPriorityMap``; reading only the first would
    miss a key attached in a later one."""
    keys: Set[str] = set()
    states = (alert or {}).get("states") or []
    if isinstance(states, list):
        for state in states:
            keys.update(_state_map(state))
    return keys


def priority_map_mismatch(sent: Optional[Dict[str, int]], alert: dict) -> Optional[str]:
    """Why the read-back ``alert`` does not carry exactly the ``sent`` map,
    or None. ``sent`` None or ``{}`` expects nothing attached.

    The factory writes exactly one state (``AlertDef.to_wire``), so the
    read-back must have exactly one: a different count is a mismatch named
    as such, never compared against the first state alone."""
    want = dict(sent or {})
    states = (alert or {}).get("states")
    if not isinstance(states, list) or not states:
        return "the read-back alert has no states, so its recommendations cannot be checked"
    if len(states) != 1:
        maps = [_state_map(st) for st in states]
        return (f"the read-back alert has {len(states)} states, the factory writes one; "
                f"per-state recommendationPriorityMap {maps}, sent {want}")
    got = _state_map(states[0])
    if got == want:
        return None
    missing = sorted(k for k in want if k not in got)
    extra = sorted(k for k in got if k not in want)
    moved = sorted(k for k in want if k in got and got[k] != want[k])
    parts = []
    if missing:
        parts.append(f"not attached: {', '.join(missing)}")
    if extra:
        parts.append(f"attached but not sent: {', '.join(extra)}")
    if moved:
        parts.append("priority differs: " + ", ".join(f"{k} sent {want[k]} read {got[k]!r}"
                                                       for k in moved))
    return f"recommendationPriorityMap read back {got}, sent {want} ({'; '.join(parts)})"
