"""The VCF Operations web-console (``/ui/``) login, for every factory caller.

One implementation of the three-step login that the pak installer, the
dashboard/view UI client and the extractor all perform (issue #318):

1. ``GET /ui/login.action?vcf=1`` seeds the ``JSESSIONID`` cookie.
   For a non-local auth source, ``GET /ui/login.action?mainAction=getAuthSources``
   (anonymous, same session) resolves the profile's source name to its id.
2. ``POST /ui/login.action`` (form). Body ``ok`` is success.
3. ``GET /ui/index.action`` without following the 302: its ``OPS_SESSION``
   cookie is base64 JSON carrying ``csrfToken``.

Wire format, measured on 8.18.7, 9.0.2 and 9.1.1:
``knowledge/context/wire-formats/auth_source_wire_formats.md`` §"Non-local UI
login (measured 2026-12-14)". The server reads only ``authSourceId``; for a
directory source it must be that source's id (a per-instance UUID), never
its name. Every refusal is the same answer (200, body ``?``), so the one
failure this module can name precisely is a source that is not on the
instance, and that is checked before any credential is posted.

These are unsupported internal UI endpoints, not the Suite API.

Nothing here logs, prints or puts a credential, cookie or token into an
exception message: failures name the host, the user and the source only.
"""
from __future__ import annotations

import base64
import json
from typing import Any, Dict, List, Optional

#: The UI form's id for the local-account entry (every version).
LOCAL_SOURCE_ID = "localItem"
#: The name the factory has always sent with ``localItem``. The server
#: ignores it (8.18.7 lists the entry as ``Local Users``).
LOCAL_SOURCE_NAME = "Local Account"
#: The Suite API's name for the local source.
SUITE_LOCAL_SOURCE = "Local"
#: Source types the login page sends to a browser redirect flow instead of
#: this form (the page JS dispatch); they cannot log in here.
REDIRECT_SOURCE_TYPES = ("SSO_SAML", "VIDM", "VIDB")

#: Meanings the login page's own JS gives other answer bodies (not observed
#: by the factory; mapped from the page source).
_BODY_MEANINGS = {
    "role": "the password was accepted but the account holds no VCF Operations role",
    "locked": "the account is locked",
    "concurrentSessionDetected": "another session for this user is active",
    "SourceUnavailable": "the auth source is unavailable on the server",
    "MultipleDomainsExist": ("the source spans several domains; give the user as "
                             "user@domain or dns.domain\\user"),
    "controllerDown": "the cluster controller is down",
    "casaIsDown": "the cluster's CaSA service is down",
    "notAllowedInteractiveLogin": "this account may not log in interactively",
}


class UILoginError(RuntimeError):
    """The ``/ui/`` login failed. ``posted`` says whether credentials were
    sent; ``body`` is the server's login answer when there was one."""

    def __init__(self, message: str, *, posted: bool, status: Optional[int] = None,
                 body: Optional[str] = None):
        super().__init__(message)
        self.posted = posted
        self.status = status
        self.body = body


def is_local_source(source: Optional[str]) -> bool:
    """True for an unset source, ``Local`` in any case, or the UI id
    ``localItem``: the local account, which needs no lookup."""
    return (source or "").strip().lower() in ("", "local", LOCAL_SOURCE_ID.lower())


def suite_auth_source(source: Optional[str]) -> str:
    """The Suite API ``authSource`` for a profile's source: the literal
    ``Local`` for any local spelling (review W2), else the name as given
    (``ad``), never the UI id."""
    return SUITE_LOCAL_SOURCE if is_local_source(source) else (source or "").strip()


def get_auth_sources(session, host: str) -> List[Dict[str, Any]]:
    """``GET /ui/login.action?mainAction=getAuthSources`` (anonymous): the
    sources the login page offers, each ``{"id", "name", "type"}``.

    Raises :class:`UILoginError` (nothing posted) when the answer cannot be
    read as that list.
    """
    r = session.get(f"https://{host}/ui/login.action",
                    params={"mainAction": "getAuthSources"})
    status = getattr(r, "status_code", None)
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


def _refusal_message(host: str, user: str, source: Optional[str], local: bool,
                     body: str) -> str:
    where = f"UI login on {host} as {user!r}"
    src = SUITE_LOCAL_SOURCE if local else source
    if body == "?":
        if local:
            return (f"{where} refused: credentials refused for source {src!r} (the "
                    f"local account). Check the profile's USER and PASSWORD.")
        return (f"{where} refused: credentials or user form refused for source "
                f"{src!r} (the server gives one answer for both). A NETBIOS "
                f"DOMAIN\\user name is refused; user@domain (UPN) works.")
    for key, meaning in _BODY_MEANINGS.items():
        if body == key:
            return f"{where} (source {src!r}) refused: {meaning} (answer {key!r})."
    return f"{where} (source {src!r}) failed: unexpected answer {body[:200]!r}."


def ui_login(session, host: str, user: str, password: str,
             auth_source: Optional[str] = SUITE_LOCAL_SOURCE) -> str:
    """Log *session* in to ``https://<host>/ui/`` and return the CSRF token.

    *auth_source* is the profile's source name (``Local``/unset for the
    local account, or a directory source name such as ``ad``). A non-local
    name is looked up on this host in this call, every call: ids differ per
    instance and are never cached. Raises :class:`UILoginError`; transport
    errors (``requests`` exceptions) propagate for the caller to word.
    """
    local = is_local_source(auth_source)
    # Step 1: seed JSESSIONID (and, for a directory source, resolve its id
    # in the same session before any credential is posted).
    session.get(f"https://{host}/ui/login.action", params={"vcf": "1"})
    entry = None
    if not local:
        entry = resolve_auth_source(get_auth_sources(session, host),
                                    str(auth_source), host)

    # Step 2: the form.
    r = session.post(f"https://{host}/ui/login.action",
                     data=login_form(user, password, entry))
    body = (r.text or "").strip()
    if body != "ok":
        raise UILoginError(
            _refusal_message(host, user, entry.get("name") if entry else None,
                             local, body),
            posted=True, status=getattr(r, "status_code", None), body=body[:200])

    # Step 3: OPS_SESSION from the 302, never following it (the redirect
    # target clears the cookie).
    r = session.get(f"https://{host}/ui/index.action", allow_redirects=False)
    ops_cookie = r.cookies.get("OPS_SESSION") or session.cookies.get("OPS_SESSION")
    if not ops_cookie:
        raise UILoginError(
            f"OPS_SESSION cookie not received from /ui/index.action on {host}; "
            f"check the credentials, the auth source and that the account has "
            f"UI access.", posted=True)
    try:
        ops_data = json.loads(base64.b64decode(ops_cookie))
    except Exception as exc:  # noqa: BLE001  names the failure, not the cookie
        raise UILoginError(f"Failed to decode the OPS_SESSION cookie from {host}: "
                           f"{type(exc).__name__}", posted=True) from None
    csrf = ops_data.get("csrfToken") if isinstance(ops_data, dict) else None
    if not csrf:
        raise UILoginError(
            f"csrfToken not found in the OPS_SESSION payload from {host}; keys "
            f"present: {sorted(ops_data) if isinstance(ops_data, dict) else []}",
            posted=True)
    return csrf
