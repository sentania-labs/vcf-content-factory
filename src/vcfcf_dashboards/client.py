"""Content Management import client for dashboards / view definitions.

Reuses the auth/session handling from vcfcf_supermetrics.client so we
have a single place that knows how to talk to the Suite API.
"""
from __future__ import annotations

import io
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


#: Severity of a counter shortfall per content type. DASHBOARDS, SUPER_METRICS,
#: VIEW_DEFINITIONS and REPORT_DEFINITIONS are errors: for each, a healthy
#: import result's ``total`` is measured to count the objects sent
#: (DASHBOARDS: ``investigations/2026-11-13-section-widget-on-8x-and-90.md``;
#: the other three: 9.0.2 ``imported 1 of total 1`` and the 8.18.7 round trip
#: ``total 16`` for 16 sent,
#: ``investigations/2026-12-14-devel-8-18-import-shortfall-expired-license.md``
#: §3 and §4). Every other type's shortfall is a loud warning that changes no
#: exit code or item status, because its ``total`` is not verified. The same
#: table is in install.py ``_SHORTFALL_SEVERITY`` and install.ps1
#: ``$script:ShortfallSeverity``.
SHORTFALL_SEVERITY = {
    "DASHBOARDS": "error",
    "REPORT_DEFINITIONS": "error",
    "SUPER_METRICS": "error",
    "VIEW_DEFINITIONS": "error",
}

#: Types for which ``imported < total`` is an error even when the counters
#: add up (the rest skipped or failed). Every factory import and both
#: installers send ``force=true``, under which every measured healthy import
#: of these types counted each object as imported (``skipped 0``); the
#: measured skips are failures (8.18.7 with an expired license: views and
#: reports ``skipped=N`` with type state ``FAILED``; a view description over
#: 1024 characters on 9.1: ``skipped=1``, task ``FAILED``). The SM
#: ghost-state skip is
#: retried by the caller first. DASHBOARDS is not here: its one demonstrated
#: ``force=true`` skip (an unmappable owner) stays the all-skipped advisory.
STRICT_IMPORT_TYPES = ("REPORT_DEFINITIONS", "SUPER_METRICS", "VIEW_DEFINITIONS")

#: Appended to an error for one of STRICT_IMPORT_TYPES. The license is the
#: inferred cause on 8.18.7 (timing and a 403 on super metric create), not a
#: proven one, and the wording says so.
EXPIRED_LICENSE_HINT = (
    "On Aria Operations 8.18.7 the same signatures came from an instance "
    "whose license had expired (inferred, not proven); check its license "
    "under Administration > Management > Licensing."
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


def import_count_findings(result: dict, content_types=None) -> list:
    """``[(severity, contentType, message), ...]`` for a content import result.

    Only a FINISHED task is checked (a FAILED one reports its own failure).
    Per summary:

    - a per-type ``state`` that is a non-empty string other than
      ``FINISHED``: an error, whatever the counters say (8.18.7 with an
      expired license: VIEW_DEFINITIONS and REPORT_DEFINITIONS
      ``imported=0 skipped=N`` with type state ``FAILED`` under a FINISHED
      task). An absent or empty state says nothing.

    Then, per summary that carries ``total``:

    - a counter that is not a whole number: a warning that the envelope
      cannot be read.
    - ``imported + skipped + failed < total``: objects the importer neither
      imported, skipped nor failed. On 8.18.7 and 9.0.2 a dashboard with a
      widget type the build does not know aborts the whole dashboards batch,
      and the task still reports FINISHED with ``imported=0 skipped=0
      failed=0`` and no message; 8.18.7 with an expired license does the
      same to super metrics. Severity from ``SHORTFALL_SEVERITY`` (default
      warning).
    - otherwise ``imported < total`` for a type in ``STRICT_IMPORT_TYPES``:
      an error (the rest were skipped or failed).

    The one definition of the check: every factory reader of a content
    import result calls it; the installer templates carry a pinned copy.
    Sorted by content type.
    """
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        return []
    wanted = tuple(content_types) if content_types else None
    found: dict = {}
    for s in result.get("operationSummaries") or []:
        if not isinstance(s, dict):
            continue
        ct = s.get("contentType") or "?"
        if not isinstance(ct, str):
            ct = "?"
        if wanted is not None and ct not in wanted:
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
        elif ct in STRICT_IMPORT_TYPES and imported < total:
            found[ct] = ("error", import_not_imported_message(ct, tuple(counts)))
    return [(sev, ct, msg) for ct, (sev, msg) in sorted(found.items())]


def _strict_tail(content_type: str) -> str:
    """What to say after an error for one of STRICT_IMPORT_TYPES (the same
    for each of them; the argument keeps the call sites uniform)."""
    return " " + EXPIRED_LICENSE_HINT


def _state_word(state) -> str:
    """A per-type state as printed: a plain word, else a placeholder (the
    server's text is never echoed beyond a short identifier)."""
    if isinstance(state, str) and re.fullmatch(r"[A-Za-z_]{1,%d}" % _STATE_WORD_MAX, state):
        return state
    return "an unrecognised value"


def import_state_message(content_type: str, state, summary: dict) -> str:
    """The text for a per-type state other than FINISHED under a FINISHED
    task. The installer templates carry the same text (pinned by a test)."""
    counts = [_whole(summary.get(k)) for k in ("total", "imported", "skipped", "failed")]
    shown = ""
    if summary.get("total") is not None and not any(c is False for c in counts):
        total, imported, skipped, failed = counts
        shown = (f" (imported={imported} skipped={skipped} failed={failed} "
                 f"of total {total})")
    head = (f"{content_type}: the import result gives this content type the "
            f"state {_state_word(state)}, not FINISHED{shown}, while the task "
            f"reported FINISHED.")
    if content_type in STRICT_IMPORT_TYPES:
        return head + _strict_tail(content_type)
    if content_type == "DASHBOARDS":
        return head + " Check which dashboards exist on the instance."
    return head + (" Check on the instance which objects exist, and report it "
                   "with the import envelope.")


def import_not_imported_message(content_type: str, counts) -> str:
    """The text for a STRICT_IMPORT_TYPES summary whose counters add up but
    import fewer than ``total``. Same text in the installer templates."""
    total, imported, skipped, failed = counts
    return (
        f"{content_type}: the import imported {imported} of {total} "
        f"(skipped={skipped} failed={failed}), and the task still reported "
        f"FINISHED. Under force=true, which this import sent, a healthy import "
        f"counts every object as imported." + _strict_tail(content_type)
    )


def import_type_verdict(result: dict, content_type: str, sent: int) -> tuple:
    """``(verdict, imported, message)`` for one content type of an import:
    whether to say it imported. *sent* is how many objects of that type the
    import carried.

    - ``("ok", imported, "")``: the type's summaries carry whole-number
      counters and ``imported`` equals ``total`` (or, with no ``total`` in
      the result, equals *sent*). Measured healthy: every type ``imported
      N of total N`` (9.0.2, 2026-12-14; DASHBOARDS also 8.18.7 and 9.0.2,
      2026-11-13).
    - ``("error", None, message)``: the task did not finish, or
      :func:`import_count_findings` has an error for the type.
    - ``("unconfirmed", None, message)``: the result does not say. No
      summary for the type, a counter that is not a whole number, no
      ``total`` and ``imported`` other than *sent*, ``imported`` above
      ``total``, ``total`` 0 for objects sent, or (DASHBOARDS only) some
      skipped. None of these shapes is measured; they are never "ok" and
      never an error.

    Never "ok" from *sent* alone. The installer templates carry a pinned copy.
    """
    ct = content_type
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        state = result.get("state") if isinstance(result, dict) else None
        return ("error", None,
                f"{ct}: the import task finished with the state "
                f"{_state_word(state)}, not FINISHED.")
    for sev, _ct, msg in import_count_findings(result, (ct,)):
        if sev == "error":
            return ("error", None, msg)
    entries = [s for s in result.get("operationSummaries") or []
               if isinstance(s, dict) and s.get("contentType") == ct]
    check = " Check on the instance which of them exist."
    if not entries:
        return ("unconfirmed", None,
                f"{ct}: not confirmed imported: the import result has no {ct} "
                f"summary, so it does not say whether the {sent} sent were "
                f"imported." + check)
    imported = 0
    total = 0
    has_total = True
    for s in entries:
        got = _whole(s.get("imported"))
        tot = s.get("total")
        tot_n = _whole(tot) if tot is not None else 0
        if got is False or tot_n is False:
            return ("unconfirmed", None,
                    f"{ct}: not confirmed imported: the import result's {ct} "
                    f"counters are not all whole numbers." + check)
        imported += got
        if tot is None:
            has_total = False
        else:
            total += tot_n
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


def expired_license_check(status, body, now_ms: int):
    """``(count, latest_expiry_ms or None)`` when ``GET
    /api/deployment/licenses`` clearly says every license has expired, else
    None (the check is skipped; it never blocks).

    Clear means: HTTP 200, a JSON object whose ``solutionLicenses`` is a
    non-empty list of objects, each of them expired. An entry is expired when
    one of its ``statuses`` strings contains ``expired`` (any case; 8.18.7:
    "License expired on Mon Dec 14 09:41:19 CST 2026"); an entry with no
    status strings is expired when its ``expirationDate`` (epoch ms) is in
    the past. 9.x answers 404 here (measured on 9.0.2 and 9.1.1).
    Never reads or returns the license key.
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
            expired = date_ok and date < now_ms
        if not expired:
            return None
        if date_ok and (latest is None or date > latest):
            latest = date
    return (len(lic), latest)


#: 9999-12-31T23:59:59.999Z; a larger expirationDate is not a date.
_MAX_EPOCH_MS = 253402300799999


def format_epoch_ms(ms) -> str:
    """``YYYY-MM-DD HH:MM UTC`` for an epoch-ms value, or "an unknown date"."""
    import datetime
    if ms is None:
        return "an unknown date"
    stamp = datetime.datetime.fromtimestamp(ms / 1000, tz=datetime.timezone.utc)
    return stamp.strftime("%Y-%m-%d %H:%M UTC")


def license_refusal_message(count: int, latest_ms, kinds: str, again: str) -> str:
    """The refusal for an instance whose every license has expired. *kinds*
    names what would have been imported; *again* is the retry step. The
    installer templates carry the same text (pinned by a test)."""
    return (
        f"refused before import: every license on this instance has expired "
        f"({count} license(s), the latest expired on {format_epoch_ms(latest_ms)}; "
        f"GET /api/deployment/licenses). After its license expired, an Aria "
        f"Operations 8.18.7 instance silently dropped super metrics, views and "
        f"report definitions from content imports while reporting them "
        f"finished; the license as the cause is inferred, not proven. Nothing "
        f"was imported ({kinds}). Apply a valid license (Administration > "
        f"Management > Licensing), then {again}."
    )


def expired_license_refusal(client: VCFOpsClient, kinds: str, again: str = "sync again"):
    """The refusal text when every license on the instance has expired, else
    None. Any failure to read or understand the answer returns None: this
    check never blocks on its own uncertainty (the import result check is
    what guarantees honesty)."""
    try:
        r = client._request("GET", "/api/deployment/licenses")
        status = r.status_code
        body = r.json() if status == 200 else None
        found = expired_license_check(status, body, int(time.time() * 1000))
    except Exception:  # noqa: BLE001  unreadable is "not a clear all-expired"
        return None
    if found is None:
        return None
    return license_refusal_message(found[0], found[1], kinds, again)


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


def import_shortfall_message(content_type: str, counts) -> str:
    """The text for one shortfall. The installer templates carry the same
    text verbatim (pinned by a test)."""
    total, imported, skipped, failed = counts
    missing = total - imported - skipped - failed
    head = (
        f"{content_type}: the import accounted for {total - missing} of "
        f"{total} (imported={imported} skipped={skipped} failed={failed}); "
        f"{missing} were neither imported, skipped nor failed, and the task "
        f"still reported FINISHED."
    )
    if content_type == "DASHBOARDS":
        return head + (
            " The likely cause is a widget type this instance's version "
            "cannot import (for example Section, measured failing on 8.18.7 "
            "and 9.0.2): one such dashboard makes the importer discard every "
            "dashboard in the same import, and view-bridge.log shows "
            "'restoreData failed to import Dashboards'. Check which dashboards "
            "exist on the instance."
        )
    if content_type in STRICT_IMPORT_TYPES:
        return head + _strict_tail(content_type)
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


def import_shortfall_errors(result: dict, content_types=None) -> list:
    """The error-severity messages of :func:`import_count_findings`."""
    return [m for sev, _ct, m in import_count_findings(result, content_types) if sev == "error"]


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
    from vcfcf_core.extractor import dashboards_from_export_zip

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
            exported = dashboards_from_export_zip(blob)
        except ValueError as e:
            raise VCFOpsError(str(e)) from e
        if "kinds" not in installed_cache and any(
            is_incomplete(d) for d in exported if str(d.get("id") or "").lower() in ids
        ):
            try:
                installed_cache["kinds"] = list_adapter_kind_keys(client)
            except VCFOpsError:
                installed_cache["kinds"] = None
        return classify_dashboards(exported, wanted, installed_cache.get("kinds"))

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
