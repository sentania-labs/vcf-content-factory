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
_NETBIOS = re.compile(r"^[A-Za-z0-9_-]+\\")  # INT\user, not int.example.net\user


class _Cookies(dict):
    pass


class FakeResp:
    def __init__(self, status=200, text="", body=None, cookies=None):
        self.status_code = status
        self.text = text if body is None else json.dumps(body)
        self._body = body
        self.cookies = _Cookies(cookies or {})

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
    """

    def __init__(self, sources, *, local_users=("admin",), refuse_all=False):
        self.sources = sources
        self.local_users = set(local_users)
        self.refuse_all = refuse_all
        self.calls = []
        self.cookies = _Cookies()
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
            src = self.sources.get(host)
            if src is None:
                return FakeResp(200, "<html>login</html>")
            return FakeResp(200, body=src)
        if path == "/ui/login.action":
            return FakeResp(200, "<html>login page</html>")
        if path == "/ui/index.action":
            payload = base64.b64encode(json.dumps({"csrfToken": DUMMY_CSRF}).encode())
            return FakeResp(302, "", cookies={"OPS_SESSION": payload.decode()})
        return FakeResp(404, "")

    def post(self, url, data=None, **kw):
        host, path = self._split(url)
        form = dict(data or {})
        self.calls.append(("POST", host, path, form))
        if path != "/ui/login.action":
            return FakeResp(404, "")
        return FakeResp(200, "ok" if self._accepts(host, form) else "?")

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

    def lookups(self):
        return [c for c in self.calls
                if c[0] == "GET" and c[3].get("mainAction") == "getAuthSources"]
