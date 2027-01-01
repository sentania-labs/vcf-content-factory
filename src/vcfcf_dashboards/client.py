"""Content Management import client for dashboards / view definitions.

Reuses the auth/session handling from vcfcf_supermetrics.client so we
have a single place that knows how to talk to the Suite API.
"""
from __future__ import annotations

import io
import math
import re
import time
import zipfile

from vcfcf_common.client import VCFOpsClient, VCFOpsError


# Content types this package imports, as they appear in the import
# result's ``operationSummaries[].contentType``.
DASHBOARD_CONTENT_TYPES = ("DASHBOARDS", "VIEW_DEFINITIONS")


def all_skipped_content_types(result: dict, content_types=None) -> dict:
    """Content types the importer imported NOTHING for while skipping some.

    Returns ``{contentType: (imported, skipped)}`` for every summary
    where ``imported == 0 and skipped > 0``, i.e. the import ran to
    FINISHED but changed nothing. Callers must not report such a run as
    a plain success: the operator's edits did not land on the instance.

    Scope note: the automatic re-import that recovers this signal is
    bisected for SUPER_METRICS only (see the SM ghost-state section in
    knowledge/context/wire-formats/wire_formats.md). Nothing here claims
    the same cause or the same remedy applies to other content types;
    this helper only reports the counts.
    """
    wanted = tuple(content_types) if content_types else None
    flagged: dict = {}
    for s in (result or {}).get("operationSummaries") or []:
        ct = s.get("contentType") or "?"
        if wanted is not None and ct not in wanted:
            continue
        try:
            imported = int(s.get("imported") or 0)
            skipped = int(s.get("skipped") or 0)
        except (TypeError, ValueError):
            continue
        if imported == 0 and skipped > 0:
            flagged[ct] = (imported, skipped)
    return flagged


#: Severity of a counter shortfall for the types not in STRICT_IMPORT_TYPES.
#: DASHBOARDS is an error: a healthy import result's ``total`` is measured to
#: count the dashboards sent
#: (``investigations/2026-11-13-section-widget-on-8x-and-90.md``). Every other
#: type's shortfall is a loud warning that changes no exit code or item
#: status, because its ``total`` is not verified. The strict types are judged
#: by STRICT_IMPORT_SHAPES instead. The same table is in install.py
#: ``_SHORTFALL_SEVERITY`` and install.ps1 ``$script:ShortfallSeverity``.
SHORTFALL_SEVERITY = {
    "DASHBOARDS": "error",
}

#: The types whose import result is judged by STRICT_IMPORT_SHAPES, against
#: the number of objects the import carried. Every factory import and both
#: installers send ``force=true``.
STRICT_IMPORT_TYPES = ("REPORT_DEFINITIONS", "SUPER_METRICS", "VIEW_DEFINITIONS")

#: Every import-result shape a STRICT_IMPORT_TYPES type is judged by, in one
#: place: the first row that matches decides. The counters are the type's
#: summaries summed, compared with *sent*, the number of objects of that type
#: the import carried; the result's ``total`` is not used (for views it is
#: the ``views`` count the zip's configuration.json declares, which the
#: installers wrote as 1 whatever they carried until 2026-12-14). Columns:
#: content type (``*`` any strict type), per-type state (``FINISHED`` also
#: matches an absent or empty state; ``*`` any), imported, skipped, failed
#: (``sent`` equal to the count sent, ``0``, ``>sent``, ``*`` any), verdict
#: (``ok``, ``error``, ``unconfirmed``), tail (``license``: the measured 8.18.7
#: expired-license signature; ``neutral``; empty for no message), evidence.
#: A newly measured healthy shape is one more row above the last, with its
#: fixture in tests/test_install_import_honesty.py. install.py
#: ``_STRICT_IMPORT_SHAPES`` and install.ps1 ``$script:ShortfallShapes`` carry
#: the same rows.
STRICT_IMPORT_SHAPES = (
    ("*", "FINISHED", "sent", "0", "0", "ok", "",
     "healthy: 9.0.2 and 9.1.1, first import, identical re-import, edited "
     "re-import, one existing plus one new; SM deleted then re-imported "
     "(investigations/2026-12-14-content-import-reimport-envelopes.md)"),
    ("SUPER_METRICS", "FINISHED", "0", "0", "0", "error", "license",
     "8.18.7, every license expired: 1 and 16 sent, nothing counted "
     "(investigations/2026-12-14-devel-8-18-import-shortfall-expired-license.md)"),
    ("VIEW_DEFINITIONS", "FAILED", "0", "sent", "0", "error", "license",
     "8.18.7, every license expired: 1 and 11 sent, all skipped (same note)"),
    ("REPORT_DEFINITIONS", "FAILED", "0", "sent", "0", "error", "license",
     "8.18.7, every license expired: 1 sent, skipped (same note)"),
    ("*", "FINISHED", ">sent", "0", "0", "unconfirmed", "",
     "unmeasured: more imported than sent, nothing skipped or failed"),
    ("*", "*", "*", "*", "*", "error", "neutral",
     "anything else: fewer imported than sent, a skip or a failure under "
     "force=true, or a type state other than FINISHED; no healthy import or "
     "re-import of it is measured"),
)

#: Appended to an error whose shape is a measured 8.18.7 expired-license
#: signature (STRICT_IMPORT_SHAPES tail ``license``), when the instance could
#: be 8.x. The license is the inferred cause (timing and a 403 on super metric
#: create), not a proven one, and the wording says so.
EXPIRED_LICENSE_HINT = (
    "On Aria Operations 8.18.7 the same signature came from an instance "
    "whose license had expired (inferred, not proven); check its license "
    "under Administration > Management > Licensing."
)

#: Appended to any other error for a strict type.
NEUTRAL_IMPORT_TAIL = (
    "Check on the instance which objects exist, and report it with the "
    "import envelope."
)

#: The per-type ``state`` text shown in a message: a plain word, else this.
_STATE_WORD_MAX = 40


def _whole(value):
    """A JSON counter as an int: an int (not bool) or a string of ASCII
    digits; ``None`` (absent) is 0; anything else is not a count (returns
    the sentinel ``False``). install.py and install.ps1 apply the same rule."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value if value >= 0 else False
    if isinstance(value, str) and value and all("0" <= c <= "9" for c in value):
        return int(value)
    return False


def _state_key(state) -> str:
    """A per-type state as the shape table reads it: an absent, empty or
    non-string state says nothing, so it reads as FINISHED."""
    return state if isinstance(state, str) and state else "FINISHED"


def _shape_counter_matches(pattern: str, value: int, sent: int) -> bool:
    if pattern == "*":
        return True
    if pattern == "sent":
        return value == sent
    if pattern == ">sent":
        return value > sent
    return value == int(pattern)


def strict_import_shape(content_type: str, state, counts) -> tuple:
    """``(verdict, tail)`` from the first STRICT_IMPORT_SHAPES row matching
    a strict type's result. *counts* is ``(sent, imported, skipped,
    failed)``, whole numbers."""
    sent, imported, skipped, failed = counts
    key = _state_key(state)
    for ct, st, imp, skp, fld, verdict, tail, _evidence in STRICT_IMPORT_SHAPES:
        if ct not in ("*", content_type):
            continue
        if st != "*" and st != key:
            continue
        if (_shape_counter_matches(imp, imported, sent)
                and _shape_counter_matches(skp, skipped, sent)
                and _shape_counter_matches(fld, failed, sent)):
            return verdict, tail
    return "error", "neutral"  # unreachable: the last row matches everything


def _tail_text(tail: str, license_hint: bool) -> str:
    """The sentence after a strict-type error. The license hint only for its
    measured signature, and only when the instance could be 8.x."""
    if tail == "license" and license_hint:
        return " " + EXPIRED_LICENSE_HINT
    return " " + NEUTRAL_IMPORT_TAIL


def _strict_counts(entries):
    """``(state_entry, total, imported, skipped, failed)`` summed over one
    strict type's summaries; *state_entry* is the first summary whose state
    is not FINISHED (else the first). ``None`` when a counter is not a whole
    number; *total* is None when a summary has none."""
    state_entry = next((e for e in entries if _state_key(e.get("state")) != "FINISHED"),
                       entries[0])
    sums = [0, 0, 0, 0]
    has_total = True
    for e in entries:
        counts = [_whole(e.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            return None
        if e.get("total") is None:
            has_total = False
        sums = [a + b for a, b in zip(sums, counts)]
    return (state_entry, sums[0] if has_total else None, sums[1], sums[2], sums[3])


def strict_import_verdict(content_type: str, entries, sent: int,
                          license_hint: bool = True) -> tuple:
    """``(verdict, message)`` for a strict type's summaries (non-empty) and
    the number of its objects the import carried: ``ok`` (empty message),
    ``error``, ``unconfirmed``, or ``unreadable`` (a counter that is not a
    whole number). The one rule: STRICT_IMPORT_SHAPES."""
    ct = content_type
    agg = _strict_counts(entries)
    if agg is None:
        state = next((e.get("state") for e in entries
                      if _state_key(e.get("state")) != "FINISHED"), None)
        if state is not None:
            return ("error", import_state_message(ct, state, {}, tail=" " + NEUTRAL_IMPORT_TAIL))
        return ("unreadable", import_uninterpretable_message(ct))
    state_entry, total, imported, skipped, failed = agg
    state = state_entry.get("state")
    verdict, tail = strict_import_shape(ct, state, (sent, imported, skipped, failed))
    if verdict == "ok":
        return ("ok", "")
    if verdict == "unconfirmed":
        return ("unconfirmed",
                f"{ct}: not confirmed imported: the import result says "
                f"imported={imported} for the {sent} sent, none skipped or "
                f"failed; more imported than sent is not a measured shape. "
                f"Check on the instance which of them exist.")
    text = _tail_text(tail, license_hint)
    if _state_key(state) != "FINISHED":
        return ("error", import_state_message(ct, state, state_entry, tail=text))
    return ("error", import_not_imported_message(ct, sent, (total, imported, skipped, failed),
                                                 tail=text))


def import_count_findings(result: dict, content_types=None, license_hint: bool = True,
                          sent=None) -> list:
    """``[(severity, contentType, message), ...]`` for a content import result.

    Only a FINISHED task is checked (a FAILED one reports its own failure).
    A STRICT_IMPORT_TYPES type is judged by :func:`strict_import_verdict`
    against ``sent[type]``, the number of its objects the import carried (an
    ``error`` is a finding; counters that are not whole numbers are a
    warning). Without a count in *sent*, its summed ``total`` stands in (the
    factory's sync builders write the true count there), and a type with no
    total is not judged here. For the other types:

    - a per-type ``state`` that is a non-empty string other than
      ``FINISHED``: an error, whatever the counters say.
    - a counter that is not a whole number (with a total): a warning that
      the envelope cannot be read.
    - ``imported + skipped + failed < total``: objects the importer neither
      imported, skipped nor failed. On 8.18.7 and 9.0.2 a dashboard with a
      widget type the build does not know aborts the whole dashboards batch,
      and the task still reports FINISHED with ``imported=0 skipped=0
      failed=0`` and no message. Severity from ``SHORTFALL_SEVERITY``
      (default warning).

    *license_hint* False (the instance is known not to be 8.x) keeps the
    8.18.7 expired-license hint off every message.

    The one definition of the check: every factory reader of a content
    import result calls it; the installer templates carry a pinned copy.
    Sorted by content type.
    """
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        return []
    wanted = tuple(content_types) if content_types else None
    sent = sent or {}
    found: dict = {}
    strict: dict = {}
    for s in result.get("operationSummaries") or []:
        if not isinstance(s, dict):
            continue
        ct = s.get("contentType") or "?"
        if not isinstance(ct, str):
            ct = "?"
        if wanted is not None and ct not in wanted:
            continue
        if ct in STRICT_IMPORT_TYPES:
            strict.setdefault(ct, []).append(s)
            continue
        state = s.get("state")
        if isinstance(state, str) and state and state != "FINISHED":
            found[ct] = ("error", import_state_message(ct, state, s))
            continue
        if s.get("total") is None:
            continue
        counts = [_whole(s.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            found[ct] = ("warning", import_uninterpretable_message(ct))
            continue
        total, imported, skipped, failed = counts
        if imported + skipped + failed < total:
            severity = SHORTFALL_SEVERITY.get(ct, "warning")
            found[ct] = (severity, import_shortfall_message(ct, tuple(counts)))
    for ct, entries in strict.items():
        n = sent.get(ct)
        if n is None:
            agg = _strict_counts(entries)
            if agg is not None and agg[1] is None:
                if _state_key(agg[0].get("state")) == "FINISHED":
                    continue
                n = agg[2]
            elif agg is not None:
                n = agg[1]
            else:
                n = 0
        verdict, msg = strict_import_verdict(ct, entries, n, license_hint)
        if verdict == "error":
            found[ct] = ("error", msg)
        elif verdict == "unreadable":
            found[ct] = ("warning", msg)
    return [(sev, ct, msg) for ct, (sev, msg) in sorted(found.items())]


def _state_word(state) -> str:
    """A per-type state as printed: a plain word, else a placeholder (the
    server's text is never echoed beyond a short identifier)."""
    if isinstance(state, str) and re.fullmatch(r"[A-Za-z_]{1,%d}" % _STATE_WORD_MAX, state):
        return state
    return "an unrecognised value"


def import_state_message(content_type: str, state, summary: dict, tail=None) -> str:
    """The text for a per-type state other than FINISHED under a FINISHED
    task. *tail* None: the per-type default. The installer templates carry
    the same text (pinned by a test)."""
    counts = [_whole(summary.get(k)) for k in ("total", "imported", "skipped", "failed")]
    shown = ""
    if summary.get("total") is not None and not any(c is False for c in counts):
        total, imported, skipped, failed = counts
        shown = (f" (imported={imported} skipped={skipped} failed={failed} "
                 f"of total {total})")
    head = (f"{content_type}: the import result gives this content type the "
            f"state {_state_word(state)}, not FINISHED{shown}, while the task "
            f"reported FINISHED.")
    if tail is not None:
        return head + tail
    if content_type == "DASHBOARDS":
        return head + " Check which dashboards exist on the instance."
    return head + " " + NEUTRAL_IMPORT_TAIL


def import_not_imported_message(content_type: str, sent: int, counts,
                                tail: str = " " + NEUTRAL_IMPORT_TAIL) -> str:
    """The text for a strict type whose result is not the healthy shape:
    fewer imported than sent, or a skip or a failure. *counts* is ``(total,
    imported, skipped, failed)``; *total* (None when absent) is shown only
    when it differs from *sent*. Same text in the installer templates."""
    total, imported, skipped, failed = counts
    note = "" if total is None or total == sent else f"; the result's total says {total}"
    return (
        f"{content_type}: the import imported {imported} of the {sent} sent "
        f"(skipped={skipped} failed={failed}{note}), and the task still "
        f"reported FINISHED. Under force=true, which this import sent, no "
        f"measured healthy import or re-import left an object of this type "
        f"skipped, failed or not imported." + tail
    )


def import_type_verdict(result: dict, content_type: str, sent: int,
                        license_hint: bool = True) -> tuple:
    """``(verdict, imported, message)`` for one content type of an import:
    whether to say it imported. *sent* is how many objects of that type the
    import carried.

    - ``("ok", imported, "")``: strict types, STRICT_IMPORT_SHAPES says
      ``ok`` (state FINISHED, nothing skipped or failed, ``imported`` equal
      to *sent*); other types, whole-number counters and ``imported`` equal
      to ``total`` (with no ``total``, to *sent*), never for ``total`` 0
      with objects sent.
    - ``("error", None, message)``: the task did not finish, or the type's
      result is an error (strict: the table; others:
      :func:`import_count_findings`).
    - ``("unconfirmed", None, message)``: the result does not say (no
      summary for the type, a counter that is not a whole number, a shape
      the table calls ``unconfirmed``, or, for a non-strict type,
      ``imported`` other than ``total``). Never "ok" and never an error.

    Never "ok" from *sent* alone. The installer templates carry a pinned copy.
    """
    ct = content_type
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        state = result.get("state") if isinstance(result, dict) else None
        return ("error", None,
                f"{ct}: the import task finished with the state "
                f"{_state_word(state)}, not FINISHED.")
    entries = [s for s in result.get("operationSummaries") or []
               if isinstance(s, dict) and s.get("contentType") == ct]
    check = " Check on the instance which of them exist."
    if not entries:
        return ("unconfirmed", None,
                f"{ct}: not confirmed imported: the import result has no {ct} "
                f"summary, so it does not say whether the {sent} sent were "
                f"imported." + check)
    if ct in STRICT_IMPORT_TYPES:
        verdict, msg = strict_import_verdict(ct, entries, sent, license_hint)
        if verdict == "ok":
            return ("ok", sent, "")
        if verdict == "unreadable":
            return ("unconfirmed", None,
                    f"{ct}: not confirmed imported: the import result's {ct} "
                    f"counters are not all whole numbers." + check)
        return (verdict, None, msg)
    for sev, _ct, msg in import_count_findings(result, (ct,), license_hint):
        if sev == "error":
            return ("error", None, msg)
    sums = [0, 0, 0, 0]  # total, imported, skipped, failed
    has_total = True
    for s in entries:
        counts = [_whole(s.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            return ("unconfirmed", None,
                    f"{ct}: not confirmed imported: the import result's {ct} "
                    f"counters are not all whole numbers." + check)
        if s.get("total") is None:
            has_total = False
        sums = [a + b for a, b in zip(sums, counts)]
    total, imported, skipped, failed = sums
    if not has_total:
        if imported == sent:
            return ("ok", imported, "")
        return ("unconfirmed", None,
                f"{ct}: not confirmed imported: the import result has no total "
                f"for {ct} and says imported={imported} of the {sent} sent." + check)
    if imported == total and not (total == 0 and sent > 0):
        return ("ok", imported, "")
    return ("unconfirmed", None,
            f"{ct}: not confirmed imported: the import result says "
            f"imported={imported} of total {total} for the {sent} sent." + check)


def expired_license_check(status, body, now_ms):
    """``(count, latest_expiry_ms or None)`` when ``GET
    /api/deployment/licenses`` clearly says every license has expired, else
    None (the check is skipped; it never blocks).

    Clear means: HTTP 200, a JSON object whose ``solutionLicenses`` is a
    non-empty list of objects, each of them expired. An entry is expired when
    one of its ``statuses`` strings contains ``expired`` (any case; 8.18.7:
    "License expired on Mon Dec 14 09:41:19 CST 2026"). An entry with no
    status strings is expired when its ``expirationDate`` (epoch ms) is before
    *now_ms*, the server's time (the response ``Date`` header); with no
    server time (*now_ms* None) that entry is unclear and the check is
    skipped: the client clock is never the judge. 9.x answers 404 here
    (measured on 9.0.2 and 9.1.1). Never reads or returns the license key.
    """
    if status != 200 or not isinstance(body, dict):
        return None
    lic = body.get("solutionLicenses")
    if not isinstance(lic, list) or not lic:
        return None
    latest = None
    for entry in lic:
        if not isinstance(entry, dict):
            return None
        statuses = entry.get("statuses")
        texts = [t for t in statuses if isinstance(t, str)] if isinstance(statuses, list) else []
        date = entry.get("expirationDate")
        date_ok = (isinstance(date, int) and not isinstance(date, bool)
                   and 0 < date < _MAX_EPOCH_MS)
        if texts:
            expired = any("expired" in t.lower() for t in texts)
        else:
            expired = date_ok and now_ms is not None and date < now_ms
        if not expired:
            return None
        if date_ok and (latest is None or date > latest):
            latest = date
    return (len(lic), latest)


#: 9999-12-31T23:59:59.999Z; a larger expirationDate is not a date.
_MAX_EPOCH_MS = 253402300799999


def http_date_ms(value):
    """Epoch ms from an HTTP ``Date`` header (RFC 1123), or None."""
    from email.utils import parsedate_to_datetime
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if stamp is None or stamp.tzinfo is None:
        return None
    return int(stamp.timestamp() * 1000)


def format_epoch_ms(ms) -> str:
    """``YYYY-MM-DD HH:MM UTC`` for an epoch-ms value, or "an unknown date"."""
    import datetime
    if ms is None:
        return "an unknown date"
    # Epoch plus a timedelta, not fromtimestamp: Windows rejects a negative
    # timestamp and one past the year 3000 with OSError (EINVAL). The range
    # is datetime's (years 1 to 9999), which is also .NET DateTime's, so
    # install.ps1's Format-EpochMs prints the same for the same value; outside
    # it the date is unknown. No strftime: %Y is not zero-padded on glibc.
    try:
        stamp = (datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
                 + datetime.timedelta(milliseconds=ms))
    except (OverflowError, TypeError, ValueError):
        return "an unknown date"
    return (f"{stamp.year:04d}-{stamp.month:02d}-{stamp.day:02d} "
            f"{stamp.hour:02d}:{stamp.minute:02d} UTC")


#: Setting this to 1 lets a sync go ahead on an instance whose every license
#: reads as expired (the cause is inferred, not proven): the refusal becomes
#: a warning and the import result decides.
LICENSE_OVERRIDE_ENV = "VCFOPS_IGNORE_EXPIRED_LICENSE"


def license_refusal_message(count: int, latest_ms, kinds: str, again: str,
                            override: str) -> str:
    """The refusal for an instance whose every license has expired. *kinds*
    names what would have been imported; *again* is the retry step;
    *override* says how to go ahead anyway. The installer templates carry
    the same text (pinned by a test)."""
    return (
        f"refused before import: every license on this instance has expired "
        f"({count} license(s), the latest expired on {format_epoch_ms(latest_ms)}; "
        f"GET /api/deployment/licenses). After its license expired, an Aria "
        f"Operations 8.18.7 instance silently dropped super metrics, views and "
        f"report definitions from content imports while reporting them "
        f"finished; the license as the cause is inferred, not proven. Nothing "
        f"was imported ({kinds}). Apply a valid license (Administration > "
        f"Management > Licensing), then {again}. To import anyway and let the "
        f"import result decide, {override}."
    )


def license_override_message(count: int, latest_ms, kinds: str, override: str) -> str:
    """The warning that replaces the refusal when the override is set.
    Same text in the installer templates (pinned by a test)."""
    return (
        f"every license on this instance has expired ({count} license(s), the "
        f"latest expired on {format_epoch_ms(latest_ms)}; GET "
        f"/api/deployment/licenses). On Aria Operations 8.18.7 that went with "
        f"super metrics, views and report definitions silently dropped from "
        f"imports (inferred, not proven). Going ahead because {override} is "
        f"set: {kinds} are imported and the import result decides."
    )


class LicenseCheck:
    """What the license preflight learned. ``found``: ``(count,
    latest_expiry_ms)`` when every license reads as expired, else None.
    ``could_be_8x``: False only when the licenses endpoint answered 404, as
    9.0.2 and 9.1.1 do (measured), so the 8.18.7 hint stays off."""

    def __init__(self, found=None, could_be_8x=True):
        self.found = found
        self.could_be_8x = could_be_8x

    def refusal(self, kinds: str, again: str = "sync again"):
        """The refusal text, or None. None also when the override is set."""
        if self.found is None or license_override_set():
            return None
        return license_refusal_message(self.found[0], self.found[1], kinds, again,
                                       f"set {LICENSE_OVERRIDE_ENV}=1 and {again}")

    def warning(self, kinds: str):
        """The warning to print when the override let the sync go ahead."""
        if self.found is None or not license_override_set():
            return None
        return license_override_message(self.found[0], self.found[1], kinds,
                                        f"{LICENSE_OVERRIDE_ENV}=1")


def license_preflight(client: VCFOpsClient) -> LicenseCheck:
    """Read ``GET /api/deployment/licenses`` before a sync of super metrics,
    views or reports. Any failure to read or understand the answer finds
    nothing: this check never blocks on its own uncertainty (the import
    result check is what guarantees honesty). "Now" is the response's
    ``Date`` header, never the client clock."""
    try:
        r = client._request("GET", "/api/deployment/licenses")
        status = r.status_code
        if status == 404:
            return LicenseCheck(None, could_be_8x=False)
        body = r.json() if status == 200 else None
        headers = getattr(r, "headers", None) or {}
        return LicenseCheck(expired_license_check(status, body,
                                                  http_date_ms(headers.get("Date"))))
    except Exception:  # noqa: BLE001  unreadable is "not a clear all-expired"
        return LicenseCheck()


def license_override_set() -> bool:
    """True when the operator set the sync override."""
    import os
    return os.environ.get(LICENSE_OVERRIDE_ENV, "").strip() == "1"


def import_shortfalls(result: dict, content_types=None) -> dict:
    """``{contentType: (total, imported, skipped, failed)}`` for the
    summaries of a FINISHED result whose whole-number counters fall short of
    ``total`` (the counts behind :func:`import_count_findings`)."""
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        return {}
    wanted = tuple(content_types) if content_types else None
    short: dict = {}
    for s in result.get("operationSummaries") or []:
        if not isinstance(s, dict) or s.get("total") is None:
            continue
        ct = s.get("contentType") or "?"
        if not isinstance(ct, str):
            ct = "?"
        if wanted is not None and ct not in wanted:
            continue
        counts = [_whole(s.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            continue
        if counts[1] + counts[2] + counts[3] < counts[0]:
            short[ct] = tuple(counts)
    return short


def import_shortfall_message(content_type: str, counts, tail=None) -> str:
    """The text for one shortfall of a non-strict type (strict types are
    judged against the count sent, by :func:`strict_import_verdict`). *tail*
    None: the per-type default. The installer templates carry the same text
    verbatim (pinned by a test)."""
    total, imported, skipped, failed = counts
    missing = total - imported - skipped - failed
    head = (
        f"{content_type}: the import accounted for {total - missing} of "
        f"{total} (imported={imported} skipped={skipped} failed={failed}); "
        f"{missing} were neither imported, skipped nor failed, and the task "
        f"still reported FINISHED."
    )
    if tail is not None:
        return head + tail
    if content_type == "DASHBOARDS":
        return head + (
            " The likely cause is a widget type this instance's version "
            "cannot import (for example Section, measured failing on 8.18.7 "
            "and 9.0.2): one such dashboard makes the importer discard every "
            "dashboard in the same import, and view-bridge.log shows "
            "'restoreData failed to import Dashboards'. Check which dashboards "
            "exist on the instance."
        )
    return head + (
        f" What total counts for {content_type} has not been verified (no "
        f"healthy {content_type} import result with a total is recorded), so "
        f"this is a warning, not a failure. Check on the instance which "
        f"objects exist, and report it with the import envelope."
    )


def import_uninterpretable_message(content_type: str) -> str:
    """The text for a summary whose counters are not whole numbers."""
    return (
        f"{content_type}: the import result carries a total but its counters "
        f"are not all whole numbers, so whether everything imported cannot be "
        f"told from it. Check on the instance which objects exist, and report "
        f"it with the import envelope."
    )


def import_shortfall_errors(result: dict, content_types=None, license_hint: bool = True,
                            sent=None) -> list:
    """The error-severity messages of :func:`import_count_findings`; *sent*
    is ``{contentType: objects carried}`` for the strict types."""
    return [m for sev, _ct, m in import_count_findings(result, content_types, license_hint, sent)
            if sev == "error"]


def import_shortfall_warnings(result: dict, content_types=None) -> list:
    """The warning-severity messages of :func:`import_count_findings`."""
    return [m for sev, _ct, m in import_count_findings(result, content_types) if sev == "warning"]


def print_import_count_warnings(result: dict, content_types=None) -> int:
    """Print every warning-severity finding (``WARNING: IMPORT SHORTFALL:``,
    stderr) and return how many. Warnings change no exit code or status."""
    import sys
    warns = import_shortfall_warnings(result, content_types)
    for msg in warns:
        print(f"WARNING: IMPORT SHORTFALL: {msg}", file=sys.stderr)
    return len(warns)


def get_ops_version(client: VCFOpsClient):
    """The instance's product version from ``GET /api/versions/current``
    ``releaseName`` (an int tuple), or None when it cannot be read."""
    from vcfcf_core.dashboards.widget_versions import parse_release_name
    try:
        r = client._request("GET", "/api/versions/current")
        if r.status_code != 200:
            return None
        return parse_release_name((r.json() or {}).get("releaseName"))
    except Exception:  # noqa: BLE001  unreadable is reported by the caller
        return None


def plan_dashboard_import(client: VCFOpsClient, dashboards, *, omission_notes: bool = True) -> "tuple":
    """``(dashboards, refusal, notes)`` for a content import of ``dashboards``
    on ``client``: what to import, whether to import at all, what to say.

    ``dashboards``: the input, except that each dashboard setting
    ``section_fallback: omit`` is its Section-less variant when the instance
    is below the Section floor (9.1.1, ``widget_versions.section_ship_floor``)
    or its version cannot be read (``unknown_target="omit"``: leaving header
    rows out of a dashboard whose author accepted that is cheaper than a
    lost batch). ``refusal``: a widget type left in is below its
    measured-failing version (``widget_versions.import_check``); the caller
    must not import. ``notes``: one ``SECTIONS OMITTED`` line per omitted
    dashboard, then any WARNING (unmeasured version, 9.1.0 for Section; or
    version unreadable) under which the import goes ahead with the import
    result check as the backstop. No request is made and nothing changes
    when no dashboard carries a floored widget type. ``omission_notes=False``
    leaves the ``SECTIONS OMITTED`` lines out of ``notes`` for a caller that
    only checks and is followed by one that imports and says them (bundle
    sync's preflight before the dashboards handler), so each is said once.
    """
    from vcfcf_core.dashboards.loader import apply_section_fallback
    from vcfcf_core.dashboards.widget_versions import (
        WIDGET_TYPE_MIN_OPS_VERSION,
        import_check,
    )
    dashboards = list(dashboards)

    def _pairs(ds):
        return [(d.name, [(w.local_id, w.type) for w in d.widgets]) for d in ds]

    def _floored(pairs):
        return any(
            WIDGET_TYPE_MIN_OPS_VERSION.get(t) is not None
            for _n, ws in pairs for _i, t in ws
        )

    if not _floored(_pairs(dashboards)):
        return dashboards, None, []
    version = get_ops_version(client)
    planned, notes = apply_section_fallback(dashboards, version, unknown_target="omit")
    if not omission_notes:
        notes = []
    pairs = _pairs(planned)
    if not _floored(pairs):
        return planned, None, notes
    if version is None:
        return planned, None, notes + [VERSION_UNREADABLE_NOTE]
    refusal, warning = import_check(pairs, version)
    return planned, refusal, notes + ([warning] if warning else [])


#: Same text in install.py and install.ps1.
VERSION_UNREADABLE_NOTE = (
    "could not read the instance version (GET /api/versions/current), "
    "so the widget-type floors were not checked before import; a "
    "dashboard with a widget type this build cannot import loses every "
    "dashboard in the import, which the import result check reports."
)


def skipped_import_advice(content_type: str) -> str:
    """What an ``imported=0 / skipped=N`` result for ``content_type`` means
    for the request every factory import sends, ``force=true``
    (``import_content_zip``; the installer templates send the same).

    ``force=false`` (create-only) is named only to rule it out. It never
    asserts the skipped object exists: under the owner-mapping cause a
    dashboard was never created. Evidence and the "unexplained" rule:
    ``knowledge/context/api-surface/content_import_skip_semantics.md``.
    The installer templates carry the same two texts verbatim (pinned by
    a test).
    """
    if content_type == "DASHBOARDS":
        return (
            "This import sent force=true, so the create-only cause "
            "(force=false, which leaves an existing dashboard as it was) does "
            "not apply. The one demonstrated cause under force=true is an owner"
            " in usermappings.json that maps to no user on the target; the "
            "dashboard was then never created. Look in view-bridge.log for "
            "'restoreData failed to map Dashboard. File: <ownerId>' and check "
            "whether the dashboard exists on the instance. Without that log "
            "line the skip is unexplained: report it with the import envelope."
        )
    if content_type == "VIEW_DEFINITIONS":
        return (
            "This import sent force=true, so the create-only cause "
            "(force=false, which leaves an existing view as it was) does not "
            "apply, and an unmapped owner skips dashboards, not views. A view "
            "skip under force=true is unexplained: check whether the view "
            "exists on the instance and holds this version, and report the skip"
            " with the import envelope."
        )
    return (
        "The cause is not known for this content type. Check on the instance "
        "whether the object exists and holds this version, and report the "
        "skip with the import envelope."
    )


def get_current_user(client: VCFOpsClient) -> dict:
    """Return ``{id, username, firstName, lastName}`` for the
    authenticated user. Used by the sync path so generated content
    bundles can be owned by the real importing user rather than a
    synthetic placeholder."""
    r = client._request("GET", "/api/auth/currentuser")
    if r.status_code != 200:
        raise VCFOpsError(f"currentuser failed ({r.status_code}): {r.text}")
    return r.json()


def current_user_name(user: dict, default: str = "admin") -> str:
    """Return the account name from a ``/api/auth/currentuser`` body.

    The key is ``username`` (lower-case n): the ``user`` schema in the
    8.18, 9.0 and 9.1 Suite API specs under ``reference/docs/`` names
    it so, and a 9.0.2 response was observed with it on 2026-11-11.
    ``userName`` is the spelling the content-zip ``usermappings.json``
    and the ``/ui/`` login form use, not this endpoint; it is accepted
    second only so a body that ever carries it is not misread.
    ``default`` is the last resort, for a body with neither key.
    """
    if isinstance(user, dict):
        for key in ("username", "userName"):
            name = user.get(key)
            if isinstance(name, str) and name.strip():
                return name
    return default


def discover_marker_filename(client: VCFOpsClient, timeout_s: int = 120) -> str:
    """Return the ``<digits>L.v1`` marker filename this VCF Ops
    instance stamps onto every content export.

    The importer rejects bundles whose marker filename does not match
    the server's own value (verified by probing: 6844548499441080431L.v1
    imports fine, 6844548499441080432L.v1 returns INVALID_FILE_FORMAT).

    The filename is not a per-instance fingerprint. It was
    byte-identical (6844548499441080431L.v1) in five exports from four
    instances on 8.18.7, 9.0.2 and 9.1.1; only the file's content (the
    owner user uuid) varies (issue #166). It is not proven constant on
    every build, so it is still read from the target as insurance, by
    triggering a tiny SUPER_METRICS export, downloading the resulting
    zip, and reading the one entry that ends in ``L.v1``.

    There is no dedicated endpoint for it (checked /api/versions,
    /api/deployment/*, /api/cluster*) so a throwaway export is the
    cheapest reliable source.

    startTime is snapshotted before the POST so the completion poll
    can distinguish the new export from a prior already-FINISHED one.
    Without this, a stale FINISHED state from a previous run causes the
    poll to exit immediately and the zip download returns 400 because
    the prior zip was already consumed."""
    blob = export_content_zip(
        client, ["SUPER_METRICS"], timeout_s=timeout_s, label="marker-probe export"
    )
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for name in zf.namelist():
            if name.endswith("L.v1"):
                return name
    raise VCFOpsError("export zip did not contain a *L.v1 marker file")


def export_content_zip(
    client: VCFOpsClient,
    content_types: list,
    timeout_s: int = 120,
    label: str = "export",
) -> bytes:
    """Run one CUSTOM content export and return the outer zip bytes.

    Waits for any export already in flight (only one may run at a time),
    snapshots the prior export's startTime, POSTs, then polls until an
    export that started after the snapshot reaches FINISHED. ``label``
    prefixes the error messages.
    """
    client._ensure_auth()
    # Wait for any export already in flight; only one may run at a time.
    deadline = time.monotonic() + timeout_s
    while True:
        g = client._request("GET", "/api/content/operations/export")
        if g.status_code == 200:
            st = (g.json() or {}).get("state", "")
            if st != "RUNNING" and st != "INITIALIZED":
                break
        if time.monotonic() > deadline:
            raise VCFOpsError("timed out waiting for prior export to finish")
        time.sleep(2)

    # Snapshot startTime of any prior export so the poll loop can
    # require start_time > prior_start_time, preventing a stale
    # FINISHED state from a previous run from being mistaken for ours.
    prior_start_time = 0
    g = client._request("GET", "/api/content/operations/export")
    if g.status_code == 200:
        prior_start_time = (g.json() or {}).get("startTime") or 0

    r = client._request(
        "POST",
        "/api/content/operations/export",
        json={"scope": "CUSTOM", "contentTypes": list(content_types)},
    )
    if r.status_code not in (200, 202):
        raise VCFOpsError(f"{label} failed ({r.status_code}): {r.text}")

    deadline = time.monotonic() + timeout_s
    while True:
        g = client._request("GET", "/api/content/operations/export")
        if g.status_code != 200:
            raise VCFOpsError(f"export status failed ({g.status_code}): {g.text}")
        body = g.json() or {}
        st = body.get("state", "")
        start_time = body.get("startTime") or 0
        # Require both a fresh startTime and a finished state so we
        # do not mistake the prior export's FINISHED state for ours.
        if start_time > prior_start_time and st.startswith("FINI"):
            break
        if time.monotonic() > deadline:
            raise VCFOpsError(f"{label} timed out; state={st}")
        time.sleep(2)

    z = client._session.get(f"{client.base}/api/content/operations/export/zip")
    if z.status_code != 200:
        raise VCFOpsError(f"export zip download failed ({z.status_code})")
    return z.content


def list_adapter_kind_keys(client: VCFOpsClient) -> set:
    """Adapter-kind keys installed on the target (GET /api/adapterkinds).

    Response shape per operations-api.json ``adapter-kinds``:
    ``{"adapter-kind": [{"key": "VMWARE", ...}, ...]}``.
    """
    r = client._request("GET", "/api/adapterkinds")
    if r.status_code != 200:
        raise VCFOpsError(f"adapterkinds read failed ({r.status_code}): {r.text[:300]}")
    body = r.json() or {}
    return {
        str(ak.get("key"))
        for ak in (body.get("adapter-kind") or [])
        if isinstance(ak, dict) and ak.get("key")
    }


#: Seconds to wait before the one re-check of dashboards still building
#: after the first read (issue #167). Phase 2 is observed at ~3 minutes after
#: a dashboard is first opened and up to ~20 minutes for the background pass
#: (knowledge/context/api-surface/ui_deep_links.md), so 180 s matches the
#: faster cadence without holding a sync for the slow one. Only paid when the
#: first read finds a dashboard still building.
MATERIALIZATION_RECHECK_DEFAULT_S = 180
#: Upper bound on the re-check wait, whatever is asked for, so a sync cannot
#: hang on it.
MATERIALIZATION_RECHECK_MAX_S = 900
#: Environment override for the wait (seconds), for the bundle-sync path,
#: which has no CLI flag of its own. A CLI flag wins over it.
MATERIALIZATION_RECHECK_ENV = "VCFCF_MATERIALIZATION_WAIT_S"


def materialization_recheck_wait(requested=None) -> int:
    """Re-check wait in seconds: ``requested``, else the env override, else
    the default; clamped to 0..MATERIALIZATION_RECHECK_MAX_S. 0 disables the
    re-check (anything still building is then reported at once)."""
    import os

    value = requested
    if value is None:
        raw = os.environ.get(MATERIALIZATION_RECHECK_ENV, "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError:
                value = None
    if value is None:
        value = MATERIALIZATION_RECHECK_DEFAULT_S
    return max(0, min(int(value), MATERIALIZATION_RECHECK_MAX_S))


def check_dashboard_materialization(
    client: VCFOpsClient,
    dashboards: list,
    recheck_wait_s=None,
    on_wait=None,
    _sleep=time.sleep,
    owner_user_id=None,
    owner_reads=None,
) -> list:
    """Phase-2 state of each just-imported dashboard (issue #167).

    One DASHBOARDS export (read-only: it creates no content) gives each
    dashboard's ``importComplete`` / ``entryKeys``; when any is incomplete,
    one GET /api/adapterkinds names which pending adapter kinds the target
    lacks (STALLED). If any is incomplete with every pending adapter kind
    installed, it waits ``recheck_wait_s`` (see
    :func:`materialization_recheck_wait`), calling ``on_wait(count,
    seconds)`` first, and exports once more. Whatever is still building
    after that is INCOMPLETE: never reported as fine, because a dashboard
    can stay half-built for weeks with every adapter installed.

    ``owner_user_id`` is the importing user's id, when the caller has it. A
    dashboard missing from the export is ABSENT; when the export holds no
    dashboards at all for that owner (or none at all, when the owner is not
    given) the status is UNCHECKED instead, because then the
    export is broken or empty and the absence proves nothing about this
    dashboard (a world-pinned AlertList in the wrong shape did exactly that
    on four instances, 2026-12-31).

    ``owner_reads``, when a list is passed with ``owner_user_id``, gets one
    bool appended per successful export read, oldest first: whether that
    export held a non-empty entry for the owner. The first is the run's
    earliest post-import observation; ``verify_dashboard_export`` takes the
    list as ``owner_reads_before``.

    ``dashboards`` is anything with ``.id`` and ``.name``. Returns
    :class:`vcfcf_core.dashboards.materialization.MaterializationStatus`
    per dashboard, never in the SETTLING state. Raises VCFOpsError when the
    first export fails; a failed re-check export or adapter-kind read
    degrades (the first read stands, or "not ruled out") rather than
    guessing. See
    knowledge/context/api-surface/dashboard_import_two_phase_materialization.md.
    """
    from vcfcf_core.dashboards.materialization import (
        SETTLING,
        classify_dashboards,
        finalize_statuses,
        is_incomplete,
    )
    from vcfcf_core.extractor import dashboards_by_owner_from_export_zip

    wanted = {d.id: d.name for d in dashboards if getattr(d, "id", None)}
    if not wanted:
        return []
    ids = {str(i).lower() for i in wanted}
    installed_cache: dict = {}

    def _read() -> list:
        blob = export_content_zip(
            client, ["DASHBOARDS"], timeout_s=180,
            label="dashboard materialization export",
        )
        try:
            by_owner = dashboards_by_owner_from_export_zip(blob)
        except ValueError as e:
            raise VCFOpsError(str(e)) from e
        exported = [d for ds in by_owner.values() for d in ds]
        owner = str(owner_user_id or "").strip().lower()
        if owner:
            owner_empty = not any(
                ds for key, ds in by_owner.items() if str(key).strip().lower() == owner
            )
            if owner_reads is not None:
                owner_reads.append(not owner_empty)
        else:
            owner_empty = not exported
        if "kinds" not in installed_cache and any(
            is_incomplete(d) for d in exported if str(d.get("id") or "").lower() in ids
        ):
            try:
                installed_cache["kinds"] = list_adapter_kind_keys(client)
            except VCFOpsError:
                installed_cache["kinds"] = None
        return classify_dashboards(
            exported, wanted, installed_cache.get("kinds"),
            owner_export_empty=owner_empty, owner_user_id=str(owner_user_id or ""),
        )

    statuses = _read()
    wait = materialization_recheck_wait(recheck_wait_s)
    settling = [s for s in statuses if s.state == SETTLING]
    if not settling or wait <= 0:
        return finalize_statuses(statuses, 0)
    if on_wait is not None:
        on_wait(len(settling), wait)
    _sleep(wait)
    try:
        statuses = _read()
    except VCFOpsError:
        # The re-check is best effort: report from the first read.
        return finalize_statuses(statuses, 0)
    return finalize_statuses(statuses, wait)


#: Seconds the export verification waits for the synced dashboards to finish
#: building. The build is a periodic server job, seen about every ten minutes
#: (waits of 246 to 570 s measured on 9.1.1), so 12 minutes covers one cycle.
EXPORT_VERIFY_TIMEOUT_DEFAULT_S = 720
#: Seconds between reads while dashboards are still building.
EXPORT_VERIFY_POLL_S = 30
#: Least time that must be left before the deadline for another read to
#: start. A DASHBOARDS export took 14 to 18 s on 9.1.1; one started with less
#: left only times out ("state=RUNNING") and tells nothing.
EXPORT_VERIFY_MIN_READ_S = 30


def verify_dashboard_export(
    client: VCFOpsClient,
    dashboards: list,
    owner_user_id: str,
    timeout_s: int = EXPORT_VERIFY_TIMEOUT_DEFAULT_S,
    poll_s: int = EXPORT_VERIFY_POLL_S,
    on_wait=None,
    _sleep=time.sleep,
    _clock=time.monotonic,
    owner_reads_before=None,
    min_read_s: int = EXPORT_VERIFY_MIN_READ_S,
):
    """Prove the owner's DASHBOARDS export still holds every synced dashboard
    once they are built. Opt-in: it can take the whole ``timeout_s``.

    A dashboard whose widget config the exporter cannot read makes it drop
    every dashboard of that owner from the export, but only once the
    dashboard is built; until then the export works and a check passes
    falsely. So this polls a DASHBOARDS export every ``poll_s`` seconds until
    each synced dashboard is in the ``dashboards/<owner>`` entry and built
    (``importComplete`` not false and ``entryKeys`` null, the export's side
    of ``getDashboardList``'s ``isLoading: false``). The verdict and the
    built state come from the same zip: a zip that holds the built dashboard
    is the exporter having read its built config.

    It stops early on: every synced dashboard built (OK); a synced id
    missing from an owner entry that is there; the owner entry gone after an
    earlier read of this run held it (the export broke during the run), once
    a second read in a row confirms it. One missing read is not enough: the
    export download is "the last export" with no operation id, so another
    user's export can be what came back. The confirming read runs at the
    next poll, or at once when the deadline leaves no room for one. An owner
    entry never seen is polled to the deadline before it fails: whether
    re-syncing a fixed dashboard over its broken installed version restores
    the export at the import or only at the rebuild is not measured.

    ``owner_reads_before`` is the owner-entry presence at this run's earlier
    export reads, oldest first (``check_dashboard_materialization``'s
    ``owner_reads``). The build can land before this function's first read
    (during the materialization wait), so without them "seen, then gone"
    would be missed. Any True counts as the entry seen earlier; trailing
    False values count as missing reads already made (so ``[True, False]``
    plus one missing read here is confirmed); a first value of False with
    none True sets ``owner_missing_after_import``. With no earlier reads the
    result claims neither.

    ``timeout_s`` is a wall-clock deadline (``_clock``, monotonic) that
    covers the exports as well as the sleeps: each export after the first is
    given only the time left, rounded up and never less than ``min_read_s``,
    and none is started once less than that is left (the last sleep is
    shortened so a final read starts with that much, and the loop ends up to
    ``min_read_s`` before the deadline). The one exception is the confirming
    read above. The first read always runs, with the export's usual 180 s
    limit per phase, so the worst case is ``timeout_s`` plus one export.

    Judged by the zip contents only, never by the export task's state or
    ``configuration.json`` counts (both report success when an owner was
    dropped). A read that fails is retried at the next poll; when no read at
    all succeeds the last error is raised as VCFOpsError. When reads after
    the last good one did not finish, the result carries ``reading_age_s``,
    and ``read_error`` holds the last failure among them that was the
    export's own. A deadline-limited read that used up its whole budget is
    the deadline cutting it off, not news about the export: it is never the
    ``read_error``, and does not displace an earlier one.

    ``on_wait(still_waiting_count, elapsed_s, timeout_s, owner_missing,
    read_failed)`` is called before each sleep. ``read_failed`` is True when
    the read just made failed (the count is then every synced dashboard);
    otherwise ``owner_missing`` is True when that read held no entry for the
    owner. Returns
    :class:`vcfcf_core.dashboards.materialization.ExportVerifyResult`.
    Evidence: knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.
    """
    from vcfcf_core.dashboards.materialization import (
        EXPORT_BUILDING,
        EXPORT_OWNER_MISSING,
        judge_dashboard_export,
    )
    from vcfcf_core.extractor import dashboards_by_owner_from_export_zip

    wanted = {d.id: d.name for d in dashboards if getattr(d, "id", None)}
    timeout_s = max(0, int(timeout_s))
    poll_s = max(1, int(poll_s))
    start = _clock()
    deadline = start + timeout_s

    def _read(export_timeout_s: int):
        blob = export_content_zip(
            client, ["DASHBOARDS"], timeout_s=export_timeout_s,
            label="dashboard export verification",
        )
        try:
            by_owner = dashboards_by_owner_from_export_zip(blob)
        except ValueError as e:
            raise VCFOpsError(str(e)) from e
        return judge_dashboard_export(by_owner, owner_user_id, wanted)

    prior = [bool(seen) for seen in (owner_reads_before or [])]
    owner_seen = any(prior)
    missing_after_import = bool(prior) and not prior[0]
    # Owner-missing reads in a row, the run's earlier reads included.
    missing_streak = 0
    for seen in reversed(prior):
        if seen:
            break
        missing_streak += 1
    min_read_s = max(0, int(min_read_s))
    result = None
    result_at = start
    last_error = None       # last failure since the last good read, any kind
    export_error = None     # last one of those that was not a deadline cut-off
    unfinished = False      # a read since the last good one did not finish
    confirm_pending = False
    late_confirm_done = False
    first = True
    reads = 0
    while True:
        # The first read always runs; later ones get only the time left,
        # rounded up so a real clock does not shave the floor to 29 s.
        if first:
            budget = 180
        else:
            budget = max(1, min(180, max(min_read_s, math.ceil(deadline - _clock()))))
        capped = not first and budget < 180
        first = False
        read_start = _clock()
        reads += 1
        try:
            fresh = _read(budget)
        except VCFOpsError as e:
            read_failed = True
            unfinished = True
            last_error = e
            # A deadline-limited read that ran its budget out was cut off by
            # the deadline; that is not a finding about the export.
            if not (capped and _clock() - read_start >= budget):
                export_error = e
        else:
            read_failed = False
            unfinished = False
            last_error = export_error = None
            result = fresh
            result_at = _clock()
            confirm_pending = False
            if result.state == EXPORT_OWNER_MISSING:
                missing_streak += 1
                result.owner_seen_earlier = owner_seen
                result.owner_missing_after_import = missing_after_import and not owner_seen
                if owner_seen:
                    # Seen, then gone: fail early, but not on one reading.
                    if missing_streak >= 2:
                        break
                    confirm_pending = True
            else:
                missing_streak = 0
                owner_seen = True
                if result.state != EXPORT_BUILDING:
                    break
        # Never start a read that cannot finish: the last sleep is cut so the
        # final read starts with min_read_s left, and none starts with less.
        pause = min(poll_s, deadline - _clock() - min_read_s)
        if pause <= 0:
            if confirm_pending and not late_confirm_done:
                # No room for a poll: take the one confirming read at once.
                late_confirm_done = True
                continue
            break
        if on_wait is not None:
            if read_failed or result is None:
                waiting = len(wanted)
            else:
                waiting = len(result.building) or len(result.missing)
            owner_missing = not read_failed and result is not None and result.state == EXPORT_OWNER_MISSING
            on_wait(waiting, int(_clock() - start), timeout_s, owner_missing, read_failed)
        _sleep(pause)
    if result is None:
        # No read succeeded in the whole window.
        raise last_error
    end = _clock()
    result.waited_s = int(end - start)
    result.reads = reads
    if unfinished:
        result.reading_age_s = max(1, int(end - result_at))
        if export_error is not None:
            result.read_error = str(export_error)
    return result


def import_content_zip(client: VCFOpsClient, zip_bytes: bytes, timeout_s: int = 180) -> dict:
    """POST a multi-content ZIP to /api/content/operations/import and
    poll until the operation finishes.

    The endpoint is multipart/form-data with a single ``contentFile``
    field. The session's default JSON Content-Type header has to be
    suppressed so requests can set the multipart boundary.

    The POST response's ``id`` is a *stable pipeline id* for the content
    importer, not a per-operation id, every import on a given instance
    returns the same id. The GET status endpoint returns the summary of
    the last import operation. To tell "our" import apart from a prior
    one, snapshot ``endTime`` before POST and poll until it advances.

    Every factory content import goes through here, so the stock-id guard
    (#345) runs here too: a zip that defines content under a VCF Operations
    stock id is refused before anything is sent (it would overwrite the
    stock object), as is any import when the guard cannot run.
    """
    from vcfcf_packaging.stock_ids import StockIdRefused, refuse_stock_ids_in_zip
    try:
        refuse_stock_ids_in_zip(zip_bytes, "content import")
    except StockIdRefused as exc:
        raise VCFOpsError(str(exc)) from exc

    client._ensure_auth()

    # Snapshot the current import state so we can detect when the server
    # records OUR new run. A fresh instance reports no prior import, in
    # which case endTime is 0 and any advance means our run finished.
    pre = client._request("GET", "/api/content/operations/import")
    prior_end = 0
    if pre.status_code == 200:
        prior_end = (pre.json() or {}).get("endTime") or 0

    url = f"{client.base}/api/content/operations/import"
    # The session has a default `Content-Type: application/json` header
    # for the JSON endpoints. Override with None so requests can set the
    # multipart boundary itself; otherwise the server returns 500.
    r = client._session.post(
        url,
        headers={"Content-Type": None},
        params={"force": "true"},
        files={"contentFile": ("content.zip", zip_bytes, "application/zip")},
    )
    if r.status_code not in (200, 202):
        raise VCFOpsError(f"import failed ({r.status_code}): {r.text}")

    # Poll until a run that started after our POST shows up as finished.
    deadline = time.monotonic() + timeout_s
    while True:
        s = client._request("GET", "/api/content/operations/import")
        if s.status_code != 200:
            raise VCFOpsError(f"import status check failed ({s.status_code}): {s.text}")
        body = s.json()
        state = body.get("state", "")
        end_time = body.get("endTime") or 0
        if end_time > prior_end and state not in ("RUNNING", "INITIALIZED"):
            return body
        if time.monotonic() > deadline:
            raise VCFOpsError(f"import did not finish within {timeout_s}s; last state={state}")
        time.sleep(2)
