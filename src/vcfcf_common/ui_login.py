"""The VCF Operations web-console (``/ui/``) login, for every factory caller.

One implementation of the three-step login that the pak installer, the
dashboard/view UI client and the extractor all perform (issue #318):

1. ``GET /ui/login.action?vcf=1`` seeds the ``JSESSIONID`` cookie.
   For a non-local auth source, ``GET /ui/login.action?mainAction=getAuthSources``
   (anonymous, same session) resolves the profile's source name to its id.
2. ``POST /ui/login.action`` (form). Body ``ok`` is success.
3. ``GET /ui/index.action`` without following the 302. This GET carries no
   form body and no credential, only the session cookies; it completes the
   session and sets the ``OPS_SESSION`` cookie.
4. The CSRF token (``secureToken``). Through 9.1.1 ``OPS_SESSION`` is base64
   JSON carrying it as ``csrfToken``. On 9.1.2 the cookie is opaque (base64
   of bytes that are not text, measured 2027-01-01), so when the cookie
   is not strictly that (standard padded base64 of a UTF-8 JSON object
   with a non-empty string ``csrfToken``) the token is taken from
   ``GET /ui/commonJS.action?mainAction=getApplicationGlobalData``
   (``secureToken``), which answers the same token on 9.1.1 and is the
   only source on 9.1.2. It answers 302 before step 3, so it cannot
   replace it.

A login the server accepted that then fails here, for any reason (no token,
a dropped connection, any other exception, Ctrl-C included), is logged out
before the error goes on: a session left open holds the account's slot, and
the next login answers ``concurrentSessionDetected`` until the console
times it out.

Wire format, measured on 8.18.7, 9.0.2 and 9.1.1:
``knowledge/context/wire-formats/auth_source_wire_formats.md`` §"Non-local UI
login (measured 2026-12-14)". The server reads only ``authSourceId``; for a
directory source it must be that source's id (a per-instance UUID), never
its name. Every refusal is the same answer (200, body ``?``), so the one
failure this module can name precisely is a source that is not on the
instance, and that is checked before any credential is posted.

Client rules (review 2026-12-14, same note §Client rules):

- Neither the lookup nor the login POST follows a redirect. A redirected
  POST (307/308) would re-send the password to the ``Location``, plain
  http included; a redirected lookup would resolve the id on another host.
- Never print unmatched answer text. A login answer reaches a message, an
  exception attribute or a ``repr`` only as a recognised token (``?``, a
  page keyword, a page marker's name) or as its kind and size ("an HTML
  page (N bytes)", "an unrecognised answer (N bytes)"), so an answer that
  echoes the form, literally, URL-encoded or cut mid-value, cannot leak the
  password (:func:`classify_answer`).

These are unsupported internal UI endpoints, not the Suite API.

Nothing here logs or prints. Exception messages name the host, the user,
the source and the server's source names; never the password, a cookie or
a token, and never the raw text of an answer that could echo the form.
"""
from __future__ import annotations

import base64
import json
import re
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

#: The UI form's id for the local-account entry (every version).
LOCAL_SOURCE_ID = "localItem"
#: The name the factory has always sent with ``localItem``. The server
#: ignores it (8.18.7 lists the entry as ``Local Users``).
LOCAL_SOURCE_NAME = "Local Account"
#: The Suite API's name for the local source.
SUITE_LOCAL_SOURCE = "Local"
#: Spellings of the local account (any case): the Suite API name, the UI
#: id, and the local entry's display names (``Local Users`` on 8.18.7,
#: ``Local Account`` on 9.x; review N1). None needs a lookup.
LOCAL_SPELLINGS = ("", "local", LOCAL_SOURCE_ID.lower(), "local users", "local account")
#: Source types the login page sends to a browser redirect flow instead of
#: this form (the page JS dispatch); they cannot log in here.
REDIRECT_SOURCE_TYPES = ("SSO_SAML", "VIDM", "VIDB")

#: Markers in an HTML answer the login page's JS acts on (it reloads).
_PAGE_MARKERS = {
    "<!-- SessionResolve_Page -->": (
        "the server answered its session-resolve page (the browser would reload "
        "to settle an existing session); the factory does not complete that step"),
    "<!-- Index_Page -->": (
        "the server answered its index page (the browser would reload); the login "
        "answer 'ok' never came"),
}
#: Meanings the login page's own JS gives other answers, matched by content
#: as the page does (not observed by the factory; mapped from the page
#: source and the wire note's answer table). Longest first so no key
#: shadows a longer one.
_BODY_MEANINGS = {
    "notAllowedInteractiveLogin": "this account may not log in interactively",
    "concurrentSessionDetected": ("another session for this user is active; the "
                                  "factory does not force a login"),
    "MultipleDomainsExist": ("the source spans several domains; give the user as "
                             "user@domain or dns.domain\\user"),
    "SourceUnavailable": "the auth source is unavailable on the server",
    "controllerDown": "the cluster controller is down",
    "forceLogin": ("another session for this user is active (answer 'forceLogin'); "
                   "the factory does not force a login"),
    "casaIsDown": "the cluster's CaSA service is down",
    "locked": "the account is locked",
    "role": "the password was accepted but the account holds no VCF Operations role",
}


class UILoginError(RuntimeError):
    """The ``/ui/`` login failed. ``posted`` says whether credentials were
    sent; ``body`` is the answer's label (:func:`classify_answer`): a
    recognised token, or the answer's kind and size; never its text."""

    def __init__(self, message: str, *, posted: bool, status: Optional[int] = None,
                 body: Optional[str] = None):
        super().__init__(message)
        self.posted = posted
        self.status = status
        self.body = body


def is_local_source(source: Optional[str]) -> bool:
    """True for an unset source, ``Local`` in any case, the UI id
    ``localItem``, or the local entry's display name (``Local Users``,
    ``Local Account``): the local account, which needs no lookup."""
    return (source or "").strip().lower() in LOCAL_SPELLINGS


def suite_auth_source(source: Optional[str]) -> str:
    """The Suite API ``authSource`` for a profile's source: the literal
    ``Local`` for any local spelling (review W2), else the name as given
    (``ad``), never the UI id."""
    return SUITE_LOCAL_SOURCE if is_local_source(source) else (source or "").strip()


def choose_auth_source(*, profile_source: Optional[str], profile_var: str,
                       profile_host: Optional[str], host_flag: Optional[str],
                       source_flag: Optional[str]) -> Tuple[str, str]:
    """Which auth source a CLI run logs in with, and where it came from.

    Review B1 (2026-12-14): ``--auth-source`` wins. Otherwise a ``--host``
    that differs from the profile's host does not inherit the profile's
    source (the profile does not describe that host): Local. Otherwise
    the profile's source (``--user``/``--password`` alone keep it), else
    the default Local. Returns ``(source, origin)``; *origin* is the text
    the login line shows.
    """
    flag = (source_flag or "").strip()
    if flag:
        return flag, "--auth-source"
    hflag = (host_flag or "").strip()
    prof = (profile_source or "").strip()
    if hflag and hflag.lower() != (profile_host or "").strip().lower():
        if prof and not is_local_source(prof):
            return (SUITE_LOCAL_SOURCE,
                    f"default: --host differs from the profile's host, so "
                    f"{profile_var}={prof!r} is not used; pass --auth-source to "
                    f"choose one")
        return SUITE_LOCAL_SOURCE, "default"
    if prof:
        return prof, profile_var
    return SUITE_LOCAL_SOURCE, "default"


def get_auth_sources(session, host: str) -> List[Dict[str, Any]]:
    """``GET /ui/login.action?mainAction=getAuthSources`` (anonymous): the
    sources the login page offers, each ``{"id", "name", "type"}``.

    Does not follow a redirect (review W2): the ids are per instance, so
    only this host's answer counts. Raises :class:`UILoginError` (nothing
    posted) when the answer is not HTTP 200 with a JSON list.
    """
    r = session.get(f"https://{host}/ui/login.action",
                    params={"mainAction": "getAuthSources"}, allow_redirects=False)
    status = getattr(r, "status_code", None)
    body = None
    if status == 200:
        try:
            body = r.json()
        except ValueError:
            body = None
    if status != 200 or not isinstance(body, list):
        raise UILoginError(
            f"could not read the auth sources on {host} (getAuthSources answered "
            f"HTTP {status}, not a JSON list); no credential was sent",
            posted=False, status=status)
    return [e for e in body if isinstance(e, dict)]


def _names(sources: List[Dict[str, Any]]) -> str:
    return ", ".join(repr(str(e.get("name"))) for e in sources) or "(none)"


def resolve_auth_source(sources: List[Dict[str, Any]], wanted: str,
                        host: str) -> Dict[str, Any]:
    """The one entry of *sources* named *wanted*: an exact match first, then
    a case-insensitive one. Raises :class:`UILoginError` (nothing posted)
    when none or several match, or the match is a redirect-flow source."""
    wanted = (wanted or "").strip()
    exact = [e for e in sources if str(e.get("name") or "") == wanted]
    matches = exact or [e for e in sources
                        if str(e.get("name") or "").lower() == wanted.lower()]
    if not matches:
        raise UILoginError(
            f"auth source {wanted!r} not found on {host}; available: "
            f"{_names(sources)}. Set the profile's AUTH_SOURCE to one of these "
            f"names. No credential was sent.", posted=False)
    if len(matches) > 1:
        how = "exactly" if exact else "ignoring case"
        raise UILoginError(
            f"auth source {wanted!r} not found on {host}: {len(matches)} sources "
            f"match it {how} ({_names(matches)}), so it does not name one; "
            f"available: {_names(sources)}. Set the profile's AUTH_SOURCE to the "
            f"exact name of one source. No credential was sent.", posted=False)
    entry = matches[0]
    stype = str(entry.get("type") or "")
    if stype.upper() in REDIRECT_SOURCE_TYPES:
        raise UILoginError(
            f"auth source {entry.get('name')!r} on {host} is type {stype}, which "
            f"logs in through a browser redirect, not the /ui/ login form the "
            f"factory uses; use a local account or a directory source (Active "
            f"Directory, LDAP, vCenter). No credential was sent.", posted=False)
    if not str(entry.get("id") or "").strip():
        raise UILoginError(
            f"auth source {entry.get('name')!r} on {host} has no id in "
            f"getAuthSources; no credential was sent.", posted=False)
    return entry


def login_form(user: str, password: str, entry: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The login POST fields. *entry* None is the local account, exactly the
    form the factory has always sent; otherwise the resolved source's id,
    name and type. The user string is sent unchanged."""
    if entry is None:
        sid, sname, stype = LOCAL_SOURCE_ID, LOCAL_SOURCE_NAME, ""
    else:
        sid = str(entry.get("id"))
        sname = str(entry.get("name") or "")
        stype = str(entry.get("type") or "")
    return {
        "mainAction": "login",
        "userName": user,
        "password": password,
        "authSourceId": sid,
        "authSourceName": sname,
        "authSourceType": stype,
        "forceLogin": "false",
        "timezone": "0",
        "languageCode": "us",
    }


def _size(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


def classify_answer(text: Optional[str]) -> Tuple[str, str]:
    """``(label, meaning)`` for a login answer that is not ``ok``; *label*
    is the only form of the answer that may reach a message, ``.body`` or
    a ``repr`` (review 2026-12-14 W1, and the template review after it).

    The label is the recognised token itself (``?``, a keyword such as
    ``role``, or an HTML page marker's name), or, for anything unmatched,
    its kind and size only: ``an HTML page (N bytes)`` or ``an unrecognised
    answer (N bytes)``. No unmatched answer text ever leaves this function,
    so a server or proxy that echoes the form (literally, URL-encoded, or
    cut mid-value) cannot leak the password through a message; the
    guarantee does not rest on redaction. *meaning* is the page JS's
    meaning for a recognised answer, else "".
    """
    raw = (text or "").strip()
    if raw == "?":
        return "?", ""
    # Matched by content, as the page JS does (review N2).
    for marker, meaning in _PAGE_MARKERS.items():
        if marker in raw:
            return marker.strip("<!-> "), meaning
    if raw.startswith("<"):
        return f"an HTML page ({_size(raw)} bytes)", ""
    for key, meaning in _BODY_MEANINGS.items():
        if key in raw:
            return key, meaning
    return f"an unrecognised answer ({_size(raw)} bytes)", ""


def safe_answer(text: Optional[str], password: Optional[str] = None) -> str:
    """The label of a login answer (:func:`classify_answer`); never its
    text. *password* is accepted for callers of the earlier signature and
    is not needed: no answer text is returned to redact."""
    return classify_answer(text)[0]


def _refusal_message(host: str, user: str, source: Optional[str], local: bool,
                     raw: str) -> str:
    where = f"UI login on {host} as {user!r}"
    src = SUITE_LOCAL_SOURCE if local else source
    label, meaning = classify_answer(raw)
    if label == "?":
        if local:
            return (f"{where} refused: credentials refused for source {src!r} (the "
                    f"local account). Check the profile's USER and PASSWORD.")
        return (f"{where} refused: credentials or user form refused for source "
                f"{src!r} (the server gives one answer for both). A NETBIOS "
                f"DOMAIN\\user name is refused; user@domain (UPN) works.")
    if meaning and label in {m.strip("<!-> ") for m in _PAGE_MARKERS}:
        return f"{where} (source {src!r}) not completed: {meaning}."
    if meaning:
        return f"{where} (source {src!r}) refused: {meaning} (answer {label!r})."
    return f"{where} (source {src!r}) failed: unexpected answer, {label}."


class UILoginResult(NamedTuple):
    """What a successful :func:`login` authenticated as.

    ``suite_source``: the Suite API ``authSource`` every client built after
    this login must use (Codex P2 on PR #390): ``Local`` when the name was
    a local spelling or resolved to the ``localItem`` entry (a localized
    display name included), else the source's name as the instance spells
    it. ``local``: the login was the local account. Carries no credential
    (``csrf_token`` is a session token; never print it)."""
    csrf_token: str
    suite_source: str
    local: bool


def _resolve_entry(session, host: str,
                   auth_source: Optional[str]) -> Optional[Dict[str, Any]]:
    """The source entry to log in with on *host*, or None for the local
    account (a local spelling, or a name the lookup resolves to
    ``localItem``). Raises :class:`UILoginError` (nothing posted)."""
    if is_local_source(auth_source):
        return None
    entry = resolve_auth_source(get_auth_sources(session, host), str(auth_source), host)
    if str(entry.get("id")) == LOCAL_SOURCE_ID:
        # A name that resolves to the local entry (a localized display
        # name, say) is the local account: post the legacy form (N1) and
        # hand the Suite API "Local" (Codex P2).
        return None
    return entry


def _suite_source_for(entry: Optional[Dict[str, Any]]) -> str:
    return SUITE_LOCAL_SOURCE if entry is None else str(entry.get("name") or "")


def lookup_suite_source(session, host: str, auth_source: Optional[str]) -> str:
    """The Suite API ``authSource`` for *auth_source* on *host*, for a Suite
    API client built without (or before) a ``/ui/`` login: ``Local`` for a
    local spelling (no request), else the anonymous ``getAuthSources``
    lookup's answer, the same resolution :func:`login` uses. Posts nothing.
    Raises :class:`UILoginError` (``posted=False``) as the login would."""
    if is_local_source(auth_source):
        return SUITE_LOCAL_SOURCE
    session.get(f"https://{host}/ui/login.action", params={"vcf": "1"})
    return _suite_source_for(_resolve_entry(session, host, auth_source))


def ui_login(session, host: str, user: str, password: str,
             auth_source: Optional[str] = SUITE_LOCAL_SOURCE) -> str:
    """:func:`login`, returning only the CSRF token."""
    return login(session, host, user, password, auth_source).csrf_token


def login(session, host: str, user: str, password: str,
          auth_source: Optional[str] = SUITE_LOCAL_SOURCE) -> UILoginResult:
    """Log *session* in to ``https://<host>/ui/``; return the CSRF token and
    the source that authenticated (:class:`UILoginResult`).

    *auth_source* is the profile's source name (``Local``/unset for the
    local account, or a directory source name such as ``ad``). A non-local
    name is looked up on this host in this call, every call: ids differ per
    instance and are never cached. Raises :class:`UILoginError`. A
    transport error before the POST (the seed or the lookup) propagates
    for the caller to word, with nothing sent; one from the POST on is a
    :class:`UILoginError` with ``posted=True`` (review N3).
    """
    import requests

    # Step 1: seed JSESSIONID (and, for a directory source, resolve its id
    # in the same session before any credential is posted).
    session.get(f"https://{host}/ui/login.action", params={"vcf": "1"})
    entry = _resolve_entry(session, host, auth_source)
    local = entry is None

    accepted = False
    try:
        # Step 2: the form. Never follow a redirect: a 307/308 would re-send
        # the password to the Location (review B2).
        r = session.post(f"https://{host}/ui/login.action",
                         data=login_form(user, password, entry), allow_redirects=False)
        status = getattr(r, "status_code", None)
        if status is not None and 300 <= status < 400:
            raise UILoginError(
                f"UI login on {host}: the login POST was redirected (HTTP {status}); "
                f"the redirect was not followed, so the credential went nowhere "
                f"else. Check the host name and any proxy or load balancer in front "
                f"of it.", posted=True, status=status)
        raw = (r.text or "").strip()
        if raw != "ok":
            raise UILoginError(
                _refusal_message(host, user, entry.get("name") if entry else None,
                                 local, raw),
                posted=True, status=status, body=classify_answer(raw)[0])
        accepted = True

        # Step 3: OPS_SESSION from the 302, never following it (the redirect
        # target clears the cookie). A GET with no body: cookies only.
        r = session.get(f"https://{host}/ui/index.action", allow_redirects=False)
        ops_cookie = r.cookies.get("OPS_SESSION") or session.cookies.get("OPS_SESSION")
        # Step 4: the token, from the cookie where it is readable (through
        # 9.1.1), else from the session's global data (9.1.2).
        csrf = _csrf_from_cookie(ops_cookie)
        global_status = None
        if not csrf:
            csrf, global_status = _csrf_from_global_data(session, host)
    except requests.exceptions.RequestException as exc:
        closed = _close_note(session, host) if accepted else ""
        raise UILoginError(
            f"connection to {host} failed during the /ui/ login, after the login "
            f"form was sent or while sending it ({type(exc).__name__}); the "
            f"server may have received the credential. Check the host and the "
            f"network, then retry.{closed}", posted=True) from None
    except BaseException:
        # Anything else once the server answered ok (a cookie jar holding
        # OPS_SESSION twice, Ctrl-C on a stalled answer, a bug here): the
        # session is open and the caller never gets it, so close it, then
        # let the exception go on unchanged.
        if accepted:
            _close_note(session, host)
        raise

    if not csrf:
        closed = _close_note(session, host)
        raise UILoginError(
            _no_token_message(host, bool(ops_cookie), global_status) + closed,
            posted=True)
    return UILoginResult(csrf, _suite_source_for(entry), local)


# --- the CSRF token ---------------------------------------------------------
# The bundle installers restate this block (install.py ``_ui_csrf_*`` /
# ``_ui_no_token_message`` / ``_ui_close_note``; install.ps1
# ``Get-UiCsrfFromCookie`` and friends) because they ship standalone.
# tests/test_ui_login_token_parity.py pins the three copies to one another,
# rule for rule and sentence for sentence: change them together.

#: The request that answers a logged-in session's token as ``secureToken``.
_GLOBAL_DATA = "commonJS.action?mainAction=getApplicationGlobalData"
#: Appended to a failure after the server answered ``ok``: what became of
#: the session that login opened.
_SESSION_CLOSED = " The session this login opened was logged out."
_SESSION_LEFT_OPEN = (
    " The session this login opened could not be logged out; it holds the "
    "account's slot until the console times it out, and a login before "
    "then may answer concurrentSessionDetected.")
#: Standard base64, padded; no other alphabet, no whitespace, no quoting.
_BASE64_RE = re.compile(r"[A-Za-z0-9+/]*={0,2}")
#: Seconds the cleanup logout may take. The login that failed may have
#: failed on a dead connection; its error must not wait minutes on this.
_LOGOUT_TIMEOUT_S = 10
#: Deepest nesting (objects and arrays open at once, the document's own
#: object included) a JSON text may have and still be read. Python's parser
#: gives up at its recursion limit and install.ps1's scanner has none, so
#: all three copies refuse at this fixed depth instead. The measured answer
#: nests 5 deep.
_JSON_MAX_DEPTH = 64
# A whole JSON string, or one bracket: what the depth count steps over.
_JSON_DEPTH_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}]')


def _json_too_deep(text: str) -> bool:
    """True when *text* opens more than ``_JSON_MAX_DEPTH`` containers at
    once. Counted on the text (brackets inside strings skipped), so a value
    a repeated key later replaces counts too, as it does for a scanner."""
    depth = 0
    for m in _JSON_DEPTH_RE.finditer(text):
        ch = m.group()
        if ch in "[{":
            depth += 1
            if depth > _JSON_MAX_DEPTH:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def _json_object_token(text: Optional[str], key: str) -> Optional[str]:
    """The non-empty string at *key* of the JSON object *text*, else None
    (not an object, not JSON, nested deeper than ``_JSON_MAX_DEPTH``, no
    such key, or a value that is not a non-empty string). The key matches
    exactly, case included."""
    if not isinstance(text, str) or not text.strip().startswith("{"):
        return None
    if _json_too_deep(text):
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):  # not JSON, or nested past reading
        return None
    token = data.get(key) if isinstance(data, dict) else None
    return token if isinstance(token, str) and token else None


def _csrf_from_cookie(cookie: Optional[str]) -> Optional[str]:
    """``csrfToken`` from an ``OPS_SESSION`` cookie that is base64 JSON (the
    form through 9.1.1), else None: no cookie, or one that is not that JSON
    (9.1.2, where the decoded bytes are not text).

    The value must be standard padded base64 (a length that is a multiple
    of four, nothing outside the alphabet) of UTF-8 text that is a JSON
    object. Anything else is "not that cookie", never half-read: the token
    then comes from the global data. Nothing of the cookie leaves this
    function but the token."""
    if not isinstance(cookie, str) or not cookie or len(cookie) % 4:
        return None
    if not _BASE64_RE.fullmatch(cookie):
        return None
    try:
        text = base64.b64decode(cookie).decode("utf-8")
    except ValueError:  # binascii.Error, UnicodeDecodeError
        return None
    return _json_object_token(text, "csrfToken")


def _global_data_token(status: Optional[int], text: Optional[str]) -> Optional[str]:
    """``secureToken`` from a ``getApplicationGlobalData`` answer: HTTP 200
    whose body is a JSON object carrying it, else None."""
    if status != 200:
        return None
    return _json_object_token(text, "secureToken")


def _csrf_from_global_data(session, host: str) -> Tuple[Optional[str], Optional[int]]:
    """``(secureToken, HTTP status)`` from ``GET /ui/commonJS.action?
    mainAction=getApplicationGlobalData`` in a logged-in session, after
    ``index.action`` (asked before it, the answer was 302 with no body).
    The token is None when the answer is not 200 JSON carrying one. No
    redirect is followed and nothing of the answer but the token is kept."""
    r = session.get(f"https://{host}/ui/commonJS.action",
                    params={"mainAction": "getApplicationGlobalData"},
                    allow_redirects=False)
    status = getattr(r, "status_code", None)
    return _global_data_token(status, getattr(r, "text", None)), status


def _no_token_message(host: str, had_cookie: bool, global_status: Optional[int]) -> str:
    """The failure when a login the server accepted yields no token. Names
    what was asked and the status; never a cookie or an answer's text."""
    if not had_cookie:
        return (f"OPS_SESSION cookie not received from /ui/index.action on {host}, "
                f"and {_GLOBAL_DATA} answered HTTP {global_status} without a "
                f"secureToken; check the credentials, the auth source and that "
                f"the account has UI access.")
    return (f"no CSRF token for the /ui/ session on {host}: the OPS_SESSION cookie "
            f"is not base64 JSON carrying csrfToken (the form through 9.1.1), and "
            f"{_GLOBAL_DATA} (the source on 9.1.2) answered HTTP {global_status} "
            f"without a secureToken.")


def _close_note(session, host: str) -> str:
    """Log out the session a failed login opened, and say in one sentence
    (for the error message) whether that worked. Logout answers 302. Bounded
    by ``_LOGOUT_TIMEOUT_S``; a logout that times out is "not logged out"."""
    try:
        r = session.get(f"https://{host}/ui/login.action",
                        params={"mainAction": "logout"}, allow_redirects=False,
                        timeout=_LOGOUT_TIMEOUT_S)
        done = getattr(r, "status_code", None) == 302
    except Exception:  # noqa: BLE001  best effort; the login error is the news
        done = False
    return _SESSION_CLOSED if done else _SESSION_LEFT_OPEN
