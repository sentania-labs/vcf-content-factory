"""A fake of the VCF Ops ``/ui/`` login HTTP layer (issue #318).

Built from the answers recorded in
``knowledge/context/wire-formats/auth_source_wire_formats.md`` §"Non-local UI
login (measured 2026-12-14)": ``getAuthSources`` answers anonymously with
``[{id, name, type}]``; the server keys on ``authSourceId`` alone (the name
and type are ignored); success is body ``ok`` then an ``OPS_SESSION`` cookie
from ``index.action``; every refusal is HTTP 200, body ``?``, no cookie;
NETBIOS ``DOMAIN\\user`` is refused while UPN, the bare name and
``dns.domain\\user`` log in. Ids differ per instance.

Every credential here is a placeholder; the CSRF token is a dummy.
"""
from __future__ import annotations

import base64
import json
import re

#: Per-instance source lists as each build answers getAuthSources (the
#: local entry's name differs; the AD ids are per-instance placeholders
#: carrying the measured prefixes).
SOURCES_8_18 = [
    {"id": "localItem", "name": "Local Users", "type": None},
    {"id": "7b267617-0000-4000-8000-000000000818", "name": "ad",
     "type": "ACTIVE_DIRECTORY"},
]
SOURCES_9_0 = [
    {"id": "localItem", "name": "Local Account", "type": None},
    {"id": "3cf94d2a-0000-4000-8000-000000000902", "name": "ad",
     "type": "ACTIVE_DIRECTORY"},
]
SOURCES_9_1 = [
    {"id": "localItem", "name": "Local Account", "type": None},
    {"id": "4d4d7264-0000-4000-8000-000000000911", "name": "ad",
     "type": "ACTIVE_DIRECTORY"},
]

DUMMY_CSRF = "csrf-dummy"


def json_ops_session(payload=None) -> str:
    """An ``OPS_SESSION`` value of the form through 9.1.1: standard base64 of
    a JSON object carrying ``csrfToken`` (measured on 9.1.1: 804 characters,
    letters, digits and ``=`` padding, decoding to 602 bytes of JSON)."""
    payload = {"csrfToken": DUMMY_CSRF} if payload is None else payload
    return base64.b64encode(json.dumps(payload).encode()).decode()


def opaque_ops_session(size: int = 628) -> str:
    """An ``OPS_SESSION`` value shaped like 9.1.2's (measured 2027-01-01, see
    auth_source_wire_formats.md §"OPS_SESSION on 9.1.2"): standard base64,
    padded, of *size* bytes that are not text (not UTF-8 from the second
    byte on, nearly every byte value present). Synthetic: a fixed arithmetic
    sequence, never a recorded cookie."""
    raw = bytearray((i * 167 + 13) % 256 for i in range(size))
    raw[1] = 0xFF  # where the measured cookie stops being UTF-8
    return base64.b64encode(bytes(raw)).decode()
_NETBIOS = re.compile(r"^[A-Za-z0-9_-]+\\")  # INT\user, not int.example.net\user


class _Cookies(dict):
    pass


class FakeResp:
    def __init__(self, status=200, text="", body=None, cookies=None, headers=None):
        self.status_code = status
        self.text = text if body is None else json.dumps(body)
        self._body = body
        self.cookies = _Cookies(cookies or {})
        self.headers = dict(headers or {})

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


class FakeUIHttp:
    """One fake ``requests.Session`` that answers for several hosts.

    ``sources``: host -> getAuthSources list (None: the host answers HTML,
    as a build without the action would). ``local_users``: user names the
    local account accepts. ``calls``: every request as
    ``(method, host, path, params_or_form)``.

    ``post_answer(form) -> FakeResp`` and ``lookup_answer(host) -> FakeResp``
    replace the measured answers (an echoing proxy page, a redirect, a
    malformed source list). Both requests honour ``allow_redirects`` the
    way ``requests`` does: a 3xx with a ``Location`` is followed when it is
    True, and a 307/308 re-sends the POST body, recorded as a second call.

    ``ops_session``: the cookie ``index.action`` sets (default: the base64
    JSON of builds through 9.1.1; :func:`opaque_ops_session` for 9.1.2;
    None for no cookie). ``global_data(host) -> FakeResp`` replaces the
    answer of ``commonJS.action?mainAction=getApplicationGlobalData``, which
    by default is what was measured on 9.1.1 and 9.1.2: 302 until
    ``index.action`` has been requested in a logged-in session, then JSON
    carrying ``secureToken``. ``logout_answer() -> FakeResp`` replaces the
    302 that logout answers. After a logout the session is gone.
    """

    _DEFAULT = object()

    def __init__(self, sources, *, local_users=("admin",), refuse_all=False,
                 post_answer=None, lookup_answer=None, ops_session=_DEFAULT,
                 global_data=None, logout_answer=None):
        self.sources = sources
        self.local_users = set(local_users)
        self.refuse_all = refuse_all
        self.post_answer = post_answer
        self.lookup_answer = lookup_answer
        self.ops_session = (json_ops_session() if ops_session is self._DEFAULT
                            else ops_session)
        self.global_data = global_data
        self.logout_answer = logout_answer
        self.logged_in = False   # the login POST answered ok
        self.indexed = False     # index.action was requested while logged in
        self.calls = []
        self.cookies = _Cookies()
        self.headers = {}
        self.verify = False

    @staticmethod
    def _split(url):
        rest = url.split("://", 1)[1]
        host, _, path = rest.partition("/")
        return host, "/" + path

    def get(self, url, params=None, allow_redirects=True, **kw):
        host, path = self._split(url)
        params = dict(params or {})
        self.calls.append(("GET", host, path, params))
        if path == "/ui/login.action" and params.get("mainAction") == "getAuthSources":
            if self.lookup_answer is not None:
                r = self.lookup_answer(host)
                if allow_redirects and 300 <= r.status_code < 400 and "Location" in r.headers:
                    return self.get(r.headers["Location"], params=params,
                                    allow_redirects=allow_redirects)
                return r
            src = self.sources.get(host)
            if src is None:
                return FakeResp(200, "<html>login</html>")
            return FakeResp(200, body=src)
        if path == "/ui/login.action" and params.get("mainAction") == "logout":
            if self.logout_answer is not None:
                return self.logout_answer()
            self.logged_in = self.indexed = False
            return FakeResp(302, "", headers={"Location": "login.action?skipSSO=true"})
        if path == "/ui/login.action":
            return FakeResp(200, "<html>login page</html>")
        if path == "/ui/index.action":
            self.indexed = self.logged_in
            cookies = {"OPS_SESSION": self.ops_session} if self.ops_session else {}
            return FakeResp(302, "", cookies=cookies)
        if (path == "/ui/commonJS.action"
                and params.get("mainAction") == "getApplicationGlobalData"):
            if self.global_data is not None:
                return self.global_data(host)
            if not (self.logged_in and self.indexed):
                return FakeResp(302, "")
            return FakeResp(200, body={"secureToken": DUMMY_CSRF, "alertTypes": {}})
        return FakeResp(404, "")

    def post(self, url, data=None, allow_redirects=True, **kw):
        host, path = self._split(url)
        form = dict(data or {})
        self.calls.append(("POST", host, path, form))
        if self.post_answer is not None:
            r = self.post_answer(form)
            if (allow_redirects and r.status_code in (307, 308)
                    and "Location" in r.headers):
                # requests keeps the method and the body on 307/308.
                self.calls.append(("POST", self._split(r.headers["Location"])[0],
                                   self._split(r.headers["Location"])[1], form))
                self.logged_in = True
                return FakeResp(200, "ok")
            self.logged_in = r.status_code == 200 and (r.text or "").strip() == "ok"
            return r
        if path != "/ui/login.action":
            return FakeResp(404, "")
        self.logged_in = self._accepts(host, form)
        return FakeResp(200, "ok" if self.logged_in else "?")

    def _accepts(self, host, form):
        if self.refuse_all:
            return False
        sid, user = form.get("authSourceId"), form.get("userName", "")
        if sid == "localItem":
            return user in self.local_users
        ids = {e["id"] for e in (self.sources.get(host) or [])
               if e.get("type") not in (None, "SSO_SAML", "VIDM", "VIDB")}
        return sid in ids and not _NETBIOS.match(user)

    # helpers for assertions
    def logins(self):
        return [c for c in self.calls if c[0] == "POST" and c[2] == "/ui/login.action"]

    def logouts(self):
        return [c for c in self.calls
                if c[0] == "GET" and c[3].get("mainAction") == "logout"]

    def global_data_calls(self):
        return [c for c in self.calls if c[2] == "/ui/commonJS.action"]

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]

    def lookups(self):
        return [c for c in self.calls
                if c[0] == "GET" and c[3].get("mainAction") == "getAuthSources"]
