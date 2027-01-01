"""The installers' /ui/ login with a non-local auth source (2026-12-14).

Rules (stated in install.py's /ui/ login block and install.ps1's twin):

- a local spelling posts the legacy ``localItem`` form, byte for byte, with
  no lookup;
- any other source is resolved by name (exact, then case-insensitive)
  through the anonymous ``getAuthSources`` list in the same session, and the
  form carries its id, name and type;
- not found, ambiguous, unreadable, or a redirect-flow type (SSO_SAML, VIDM,
  VIDB) stops before any credential is posted, names the sources, and says
  "No credential was sent";
- the seed GET (no credential) follows redirects, in both installers, up to
  requests' limit of 30; neither the lookup nor the POST follows one; a 3xx
  on the POST is an error that does not name the Location;
- ``?`` is "credentials or user form refused" with the UPN hint;
- an answer the installer does not recognise is reported by kind and size
  only, never its text (so no echo of the password in any encoding);
- a connection failure after the POST started is not "cannot connect".

install.py is driven through a fake requests session; install.ps1 through a
stub of its HTTP seam (Invoke-UiHttp), and once through the real seam
against a loopback server. The two must print the same text.

The password below is a placeholder, never a credential (RULE-008).
"""
from __future__ import annotations

import base64
import http.server
import importlib.util
import json
import re
import sys
import threading
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus

import pytest
import requests

from ps_runner import ps_exe, run_ps_file  # noqa: F401  (ps_exe is a fixture)

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = REPO / "src" / "vcfcf_packaging" / "templates"
PS_HARNESS = Path(__file__).parent / "fixtures" / "install_ps1_ui_login_harness.ps1"
needs_pwsh = pytest.mark.usefixtures("ps_exe")

HOST = "ops.example.test"
PW = "placeholder-Pw&1 x"  # not a secret: exercises form encoding and redaction
OPS = base64.b64encode(json.dumps({"csrfToken": "csrf-1"}).encode()).decode()
INDEX_OK = {"status": 302, "content": "", "set_cookie": f"OPS_SESSION={OPS}; Path=/; Secure"}

SOURCES = [
    {"id": "localItem", "name": "Local Users", "type": ""},
    {"id": "5e1f0c3a-ad", "name": "ad", "type": "ACTIVE_DIRECTORY"},
    {"id": "ldap-1", "name": "Corp LDAP", "type": "OPEN_LDAP"},
    {"id": "sso-1", "name": "sso", "type": "SSO_SAML"},
    {"id": "", "name": "broken", "type": "ACTIVE_DIRECTORY"},
    {"id": "x1", "name": "Dup", "type": "ACTIVE_DIRECTORY"},
    {"id": "x2", "name": "dup", "type": "ACTIVE_DIRECTORY"},
    {"id": "x3", "name": "twin", "type": "ACTIVE_DIRECTORY"},
    {"id": "x4", "name": "twin", "type": "ACTIVE_DIRECTORY"},
    {"id": "localItem", "name": "Builtin", "type": ""},
]
LOOKUP_OK = {"status": 200, "content": json.dumps(SOURCES)}


#: getApplicationGlobalData as measured: 302 with no body unless the session
#: is logged in and index.action was asked; then JSON carrying secureToken.
GLOBAL_302 = {"status": 302, "content": ""}
GLOBAL_OK = {"status": 200, "content": json.dumps({"secureToken": "csrf-g", "alertTypes": {}})}
LOGOUT_302 = {"status": 302, "content": ""}


def _opaque_cookie(size=628):
    """Shaped like 9.1.2's OPS_SESSION (standard padded base64 of bytes that
    are not text); synthetic, as tests/ui_login_fakes.opaque_ops_session."""
    raw = bytearray((i * 167 + 13) % 256 for i in range(size))
    raw[1] = 0xFF
    return base64.b64encode(bytes(raw)).decode()


INDEX_OPAQUE = {"status": 302, "content": "",
                "set_cookie": f"OPS_SESSION={_opaque_cookie()}; Path=/vcf-operations; Secure"}


def _case(name, auth_source, user="admin", lookup=None, post=None, index=None, seed=None,
          global_data=None, logout=None):
    responses = {"seed": seed or {"status": 200, "content": "<html/>"},
                 "lookup": lookup or LOOKUP_OK,
                 "post": post or {"status": 200, "content": "ok"},
                 "index": index or INDEX_OK,
                 "global": global_data or GLOBAL_302,
                 "logout": logout or LOGOUT_302}
    return {"name": name, "auth_source": auth_source, "user": user, "password": PW,
            "responses": responses}


CASES = [
    _case("local-unset", ""),
    _case("local-word", "LOCAL"),
    _case("local-users", "Local Users"),
    _case("local-account", " local account "),
    _case("local-item", "localItem"),
    _case("ad", "ad", user="svc@corp.example"),
    _case("ad-case", "AD", user="svc@corp.example"),
    _case("name-is-local-entry", "Builtin"),
    _case("not-found", "ldap"),
    _case("ambiguous-exact", "twin"),
    _case("ambiguous-case", "DUP"),
    _case("sso", "SSO"),
    _case("no-id", "broken"),
    _case("lookup-500", "ad", lookup={"status": 500, "content": "oops"}),
    _case("lookup-html", "ad", lookup={"status": 200, "content": "<html>login</html>"}),
    _case("lookup-object", "ad", lookup={"status": 200, "content": '{"a": 1}'}),
    _case("lookup-redirect", "ad", lookup={"status": 302, "content": ""}),
    _case("post-307", "ad", post={"status": 307, "content": ""}),
    _case("post-q-dir", "ad", user="CORP\\svc", post={"status": 200, "content": "?"}),
    _case("post-q-local", "", post={"status": 200, "content": "?"}),
    _case("post-html-echo", "ad",
          post={"status": 200, "content": f"<html><input value='{PW}'></html>"}),
    _case("post-text-echo", "ad", post={"status": 200, "content": f"bad\n{PW} answer"}),
    _case("post-quote-plus-echo", "ad",
          post={"status": 200, "content": f"userName=admin&password={quote_plus(PW)}"}),
    _case("post-quote-echo", "ad", post={"status": 200, "content": f"pw={quote(PW)}"}),
    _case("post-partial-echo", "ad", post={"status": 200, "content": f"pw={PW[:9]}..."}),
    _case("lookup-zero", "ad", lookup={"status": 200, "content": "[]"}),
    _case("lookup-one", "ad", lookup={"status": 200, "content": json.dumps([SOURCES[1]])}),
    _case("lookup-two", "ad", lookup={"status": 200, "content": json.dumps(SOURCES[:2])}),
    _case("lookup-one-missing", "ldap", lookup={"status": 200, "content": json.dumps([SOURCES[1]])}),
    _case("post-locked", "ad", post={"status": 200, "content": "locked"}),
    _case("post-session-page", "ad",
          post={"status": 200, "content": "<html><!-- SessionResolve_Page --></html>"}),
    _case("post-throws", "ad", post={"throw": True}),
    _case("seed-throws", "ad", seed={"throw": True}),
    _case("lookup-throws", "ad", lookup={"throw": True}),
    _case("index-throws", "ad", index={"throw": True}),
    _case("no-ops-session", "", index={"status": 200, "content": ""}),
    # 9.1.2: the cookie is opaque; the token is getApplicationGlobalData's.
    _case("opaque-cookie", "", index=INDEX_OPAQUE, global_data=GLOBAL_OK),
    _case("opaque-cookie-ad", "ad", user="svc@corp.example", index=INDEX_OPAQUE,
          global_data=GLOBAL_OK),
    _case("no-cookie-global-ok", "", index={"status": 200, "content": "<html/>"},
          global_data=GLOBAL_OK),
    # No token anywhere: the accepted session is logged out, and the line says so.
    _case("opaque-global-302", "", index=INDEX_OPAQUE),
    _case("opaque-global-html", "", index=INDEX_OPAQUE,
          global_data={"status": 200, "content": "<html>login</html>"}),
    _case("opaque-global-no-token", "", index=INDEX_OPAQUE,
          global_data={"status": 200, "content": '{"alertTypes": {}}'}),
    _case("opaque-global-500", "", index=INDEX_OPAQUE,
          global_data={"status": 500, "content": "boom"}),
    _case("opaque-global-throws", "", index=INDEX_OPAQUE, global_data={"throw": True}),
    _case("no-token-logout-200", "", index=INDEX_OPAQUE,
          logout={"status": 200, "content": "<html/>"}),
    _case("no-token-logout-throws", "", index=INDEX_OPAQUE, logout={"throw": True}),
]

LEGACY_FORM = {
    "mainAction": "login", "userName": "admin", "password": PW,
    "authSourceId": "localItem", "authSourceName": "Local Account", "authSourceType": "",
    "forceLogin": "false", "timezone": "0", "languageCode": "us",
}


@pytest.fixture(scope="module")
def install_mod():
    spec = importlib.util.spec_from_file_location("_install_template_uilogin", TEMPLATES / "install.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_uilogin"] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeResp:
    def __init__(self, spec):
        self.status_code = int(spec.get("status", 200))
        self.text = spec.get("content", "")
        self.cookies = {}
        sc = spec.get("set_cookie")
        if sc:
            k, v = sc.split(";", 1)[0].split("=", 1)
            self.cookies[k] = v

    def json(self):
        return json.loads(self.text)


class _FakeSession:
    def __init__(self, case):
        self.case = case
        self.calls = []
        self.cookies = {}

    def _answer(self, method, step, body, kwargs):
        self.calls.append((method, step, body, kwargs.get("allow_redirects", True)))
        spec = self.case["responses"][step]
        if spec.get("throw"):
            raise requests.exceptions.ConnectionError("connection reset")
        return _FakeResp(spec)

    def get(self, url, params=None, **kwargs):
        if params == {"vcf": "1"}:
            step = "seed"
        elif params == {"mainAction": "getAuthSources"}:
            step = "lookup"
        elif params == {"mainAction": "logout"} and url.endswith("/ui/login.action"):
            step = "logout"
        elif (params == {"mainAction": "getApplicationGlobalData"}
              and url.endswith("/ui/commonJS.action")):
            step = "global"
        elif url.endswith("/ui/index.action"):
            step = "index"
        else:
            raise AssertionError(url)
        return self._answer("GET", step, None, kwargs)

    def post(self, url, data=None, **kwargs):
        assert url == f"https://{HOST}/ui/login.action"
        return self._answer("POST", "post", data, kwargs)


def _run_py(install_mod, monkeypatch, capsys, case):
    session = _FakeSession(case)
    monkeypatch.setattr(install_mod, "_new_session", lambda verify: session)
    src = install_mod._resolve_auth_source(case["auth_source"])
    ui = install_mod.UIClient(HOST, case["user"], case["password"], auth_source=src)
    failed = None
    try:
        ui.login()
    except SystemExit as exc:
        assert exc.code == 1
        err = capsys.readouterr().err
        assert err.startswith("ERROR: ")
        failed = err[len("ERROR: "):].rstrip("\n")
    return {"resolved": src, "failed": failed, "csrf": ui._csrf_token, "calls": session.calls}


def _by_name(name):
    return next(c for c in CASES if c["name"] == name)


# --- install.py ---------------------------------------------------------------

@pytest.mark.parametrize("name", ["local-unset", "local-word", "local-users", "local-account",
                                  "local-item"])
def test_local_spellings_post_the_legacy_form_without_lookup(install_mod, monkeypatch, capsys, name):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["resolved"] == "Local" and got["failed"] is None and got["csrf"] == "csrf-1"
    assert [c[1] for c in got["calls"]] == ["seed", "post", "index"]
    assert got["calls"][1][2] == LEGACY_FORM


@pytest.mark.parametrize("name", ["ad", "ad-case"])
def test_a_directory_source_posts_its_id_name_and_type(install_mod, monkeypatch, capsys, name):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"] is None and got["csrf"] == "csrf-1"
    assert [c[1] for c in got["calls"]] == ["seed", "lookup", "post", "index"]
    form = got["calls"][2][2]
    assert (form["authSourceId"], form["authSourceName"], form["authSourceType"]) == (
        "5e1f0c3a-ad", "ad", "ACTIVE_DIRECTORY")
    # The seed follows redirects (no credential); no step after it does.
    assert got["calls"][0][3] is True
    assert [c[3] for c in got["calls"][1:]] == [False, False, False]


@pytest.mark.parametrize("name", ["lookup-one", "lookup-two"])
def test_a_short_source_list_still_resolves(install_mod, monkeypatch, capsys, name):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"] is None
    assert got["calls"][2][2]["authSourceId"] == "5e1f0c3a-ad"


def test_a_name_resolving_to_the_local_entry_posts_the_legacy_form(install_mod, monkeypatch, capsys):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name("name-is-local-entry"))
    assert got["failed"] is None and got["calls"][2][2] == LEGACY_FORM


REFUSALS = {
    "not-found": "UI login: auth source 'ldap' not found on ops.example.test; available: "
                 "'Local Users', 'ad', 'Corp LDAP', 'sso', 'broken', 'Dup', 'dup', 'twin', 'twin', "
                 "'Builtin'. Give one of these names as the auth source. No credential was sent.",
    "ambiguous-exact": "UI login: auth source 'twin' does not name one source on ops.example.test: "
                       "2 sources match it exactly ('twin', 'twin'); available: ",
    "ambiguous-case": "UI login: auth source 'DUP' does not name one source on ops.example.test: "
                      "2 sources match it ignoring case ('Dup', 'dup'); available: ",
    "sso": "UI login: auth source 'sso' on ops.example.test is type SSO_SAML, which logs in "
           "through a browser redirect, not the /ui/ login form this installer uses; use a "
           "local account or a directory source (Active Directory, LDAP, vCenter). Available: ",
    "no-id": "UI login: auth source 'broken' on ops.example.test has no id in getAuthSources; "
             "available: ",
    "lookup-500": "UI login: could not read the auth sources on ops.example.test (getAuthSources "
                  "answered HTTP 500, not a JSON list), so the available sources are unknown. "
                  "No credential was sent.",
    "lookup-html": "UI login: could not read the auth sources on ops.example.test (getAuthSources "
                   "answered HTTP 200, not a JSON list)",
    "lookup-object": "UI login: could not read the auth sources on ops.example.test (getAuthSources "
                     "answered HTTP 200, not a JSON list)",
    "lookup-redirect": "UI login: could not read the auth sources on ops.example.test "
                       "(getAuthSources answered HTTP 302, not a JSON list)",
    "seed-throws": "UI login: cannot connect to ops.example.test. No credential was sent.",
    "lookup-zero": "UI login: auth source 'ad' not found on ops.example.test; available: (none). "
                   "Give one of these names as the auth source. No credential was sent.",
    "lookup-one-missing": "UI login: auth source 'ldap' not found on ops.example.test; available: "
                          "'ad'. Give one of these names as the auth source. No credential was "
                          "sent.",
    "lookup-throws": "UI login: cannot connect to ops.example.test. No credential was sent.",
}


@pytest.mark.parametrize("name,want", sorted(REFUSALS.items()))
def test_refusals_send_no_credential(install_mod, monkeypatch, capsys, name, want):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"].startswith(want)
    assert got["failed"].endswith("No credential was sent.")
    assert "post" not in [c[1] for c in got["calls"]]


POST_FAILURES = {
    "post-307": "UI login on ops.example.test: the login POST was redirected (HTTP 307); the "
                "redirect was not followed, so the credential went nowhere else. Check the host "
                "name and any proxy or load balancer in front of it.",
    "post-q-dir": "UI login on ops.example.test as 'CORP\\\\svc' refused: credentials or user form "
                  "refused for source 'ad' (the server gives one answer for both). A NETBIOS "
                  "DOMAIN\\user name is refused; user@domain (UPN) works.",
    "post-q-local": "UI login on ops.example.test as 'admin' refused: credentials refused for "
                    "source 'Local' (the local account). Check the user name and password.",
    "post-locked": "UI login on ops.example.test as 'admin' (source 'ad') refused: the account "
                   "is locked (answer 'locked').",
    "post-session-page": "UI login on ops.example.test as 'admin' (source 'ad') not completed: "
                         "the server answered its session-resolve page",
    "post-throws": "UI login: the connection to ops.example.test failed after the login form was "
                   "sent or while sending it; the server may have received the credential. "
                   "Check the host and the network, then retry.",
    "index-throws": "UI login: the connection to ops.example.test failed after the login form "
                    "was sent",
    "no-ops-session": "OPS_SESSION cookie not received from /ui/index.action on "
                      "ops.example.test, and commonJS.action?mainAction=getApplicationGlobalData "
                      "answered HTTP 302 without a secureToken; check the credentials, the auth "
                      "source and that the account has UI access. The session this login opened "
                      "was logged out.",
}


@pytest.mark.parametrize("name,want", sorted(POST_FAILURES.items()))
def test_post_failures(install_mod, monkeypatch, capsys, name, want):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"].startswith(want), got["failed"]
    assert "No credential was sent" not in got["failed"]


ECHOES = ["post-html-echo", "post-text-echo", "post-quote-plus-echo", "post-quote-echo",
          "post-partial-echo"]


def _echo_message(case):
    body = case["responses"]["post"]["content"].strip()
    size = len(body.encode("utf-8"))
    kind = f"an HTML page ({size} bytes)" if body.startswith("<") else \
        f"an unrecognised answer ({size} bytes)"
    return (f"UI login on ops.example.test as 'admin' (source 'ad') failed: the server "
            f"answered {kind}, not 'ok'; it is not shown, because it could echo the login "
            f"form.")


@pytest.mark.parametrize("name", ECHOES)
def test_the_answer_never_carries_the_password(install_mod, monkeypatch, capsys, name):
    """Literal, quote_plus, quote and partial echoes: the message is exactly
    the kind and the byte count, so no encoding of the password and no part of
    the answer can be in it (no redaction is relied on)."""
    case = _by_name(name)
    got = _run_py(install_mod, monkeypatch, capsys, case)
    assert got["failed"] == _echo_message(case)
    for form in (PW, quote_plus(PW), quote(PW), PW[:9]):
        assert form not in got["failed"]


def test_suite_api_token_login_uses_the_same_name(install_mod):
    for raw, want in (("", "Local"), ("LOCAL", "Local"), ("Local Users", "Local"),
                      ("localItem", "Local"), (" ad ", "ad"), ("Corp LDAP", "Corp LDAP")):
        assert install_mod._resolve_auth_source(raw) == want


# --- install.ps1 ----------------------------------------------------------------

def _ps_body_fields(body):
    return {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}


@needs_pwsh
@pytest.mark.parametrize("emulate51", [False, True], ids=["native", "emulate-5.1"])
def test_install_ps1_matches_install_py(tmp_path, install_mod, monkeypatch, capsys, emulate51):
    """Every case through install.ps1 and install.py. emulate-5.1 runs the
    template under a ConvertFrom-Json that never enumerates a top-level
    array, as Windows PowerShell 5.1 does: the zero-, one- and two-source
    lookups are the cases that broke there."""
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps({"mode": "scripted", "cases": CASES, "emulate51": emulate51}),
                    encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    rows = json.loads(out.read_text(encoding="utf-8-sig"))
    assert rows[-1]["kind"] == "constants" and rows[-1]["result"]["emulated"] is emulate51
    got_all = [r["result"] for r in rows if r["kind"] == "case"]
    assert len(got_all) == len(CASES)
    for case, ps in zip(CASES, got_all):
        py = _run_py(install_mod, monkeypatch, capsys, case)
        assert ps["resolved"] == py["resolved"], case["name"]
        assert ps["failed"] == py["failed"], case["name"]
        assert ps["csrf"] == py["csrf"], case["name"]
        assert [c[1] for c in ps["calls"]] == [c[1] for c in py["calls"]], case["name"]
        for ps_call, py_call in zip(ps["calls"], py["calls"]):
            if py_call[1] == "post":
                assert _ps_body_fields(ps_call[2]) == py_call[2], case["name"]
        if ps["failed"]:
            assert PW not in ps["failed"]


@needs_pwsh
def test_install_ps1_local_form_is_byte_for_byte_the_legacy_one(tmp_path):
    """The exact string install.ps1 posted before this change."""
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps({"mode": "scripted", "cases": [_by_name("local-users")]}),
                    encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    calls = json.loads(out.read_text(encoding="utf-8-sig"))[0]["result"]["calls"]
    assert calls[1][2] == ("mainAction=login&userName=admin"
                           "&password=placeholder-Pw%261%20x&authSourceId=localItem"
                           "&authSourceName=Local+Account&authSourceType="
                           "&forceLogin=false&timezone=0&languageCode=us")


@needs_pwsh
def test_the_two_templates_carry_the_same_login_rules(tmp_path, install_mod):
    """The login constants of install.ps1 against install.py's, value for
    value, so the two copies cannot drift apart."""
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps({"mode": "scripted", "cases": []}), encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    got = json.loads(out.read_text(encoding="utf-8-sig"))[-1]["result"]
    assert got["local_spellings"] == list(install_mod._LOCAL_SPELLINGS)
    assert got["redirect_source_types"] == list(install_mod._UI_REDIRECT_SOURCE_TYPES)
    assert got["page_markers"] == [list(m) for m in install_mod._UI_PAGE_MARKERS]
    assert got["body_meanings"] == [list(m) for m in install_mod._UI_BODY_MEANINGS]
    # requests.Session's redirect limit, which install.py's seed GET runs under.
    assert got["seed_max_redirects"] == requests.Session().max_redirects == 30


AUTH_REFUSAL_LINE = '{"message":"Invalid username or password.","httpStatusCode":401}'
AUTH_REFUSAL_PRETTY = ('{\n  "message" : "Invalid username or password.",\n'
                       '  "httpStatusCode" : 401\n}\n')


class _Handler(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def log_message(self, *a):  # keep pytest output clean
        pass

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else ""
        type(self).hits.append((self.command, self.path, self.headers.get("Content-Type"),
                                self.headers.get("Cookie"), body, self.headers.get("User-Agent"),
                                self.headers.get("Content-Length"), self.headers.get("Expect"),
                                self.headers.get("Transfer-Encoding")))

    def do_GET(self):
        self._record()
        if self.path == "/seed":
            self.send_response(200)
            self.send_header("Set-Cookie", "JSESSIONID=abc; Path=/")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path == "/redirect-get":
            self.send_response(302)
            self.send_header("Location", "/target")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path in ("/seed-redirect", "/seed-loop"):
            self.send_response(302)
            self.send_header("Location", "/seed" if self.path == "/seed-redirect" else "/seed-loop")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_POST(self):
        self._record()
        if self.path == "/ok/suite-api/api/auth/token/acquire":
            body = b'{"token":"t-1","validity":1,"expiresAt":"x","roles":[]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.endswith("/api/auth/token/acquire"):
            # A pretty-printed refusal (multi-line), and a one-line one.
            body = (AUTH_REFUSAL_PRETTY if self.path.startswith("/pretty/")
                    else AUTH_REFUSAL_LINE).encode()
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(307)
        self.send_header("Location", "/target")
        self.send_header("Content-Length", "0")
        self.end_headers()


@needs_pwsh
def test_install_ps1_http_seam_follows_no_redirect(tmp_path):
    """The shipped Invoke-UiHttp on a real socket: a 302 on a GET and a 307
    on a POST come back as statuses, /target is never requested, the
    session's cookie rides the next request, the form goes out with no
    charset, and a refused connection throws (Start-UISession turns that
    into its own message). Invoke-UiSeed follows a redirect, and gives up
    after 30 as requests does. Every request carries the cmdlets' product
    token as its User-Agent, nothing more."""
    _Handler.hits = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        scen = tmp_path / "scenario.json"
        out = tmp_path / "out.json"
        scen.write_text(json.dumps({"mode": "real",
                                    "base": f"http://127.0.0.1:{server.server_address[1]}"}),
                        encoding="utf-8")
        proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    finally:
        server.shutdown()
        server.server_close()
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    res = json.loads(out.read_text(encoding="utf-8-sig"))[0]["result"]
    assert res["statuses"] == [200, 302, 307, 200]
    assert res["location"].endswith("/target")
    assert res["closed"] == "threw"
    assert res["loop"] == "threw"
    paths = [h[1] for h in _Handler.hits]
    assert paths[5:] == ["/seed-loop"] * 31, res["loop_error"]
    assert paths[:5] == ["/seed", "/redirect-get", "/redirect-post", "/seed-redirect", "/seed"]
    assert paths[5:] == ["/seed-loop"] * 31
    assert "/target" not in paths
    agents = {h[5] for h in _Handler.hits}
    assert len(agents) == 1
    agent = agents.pop()
    assert re.fullmatch(r"(Windows)?PowerShell/[0-9][0-9A-Za-z.\-]*", agent), agent
    assert _Handler.hits[1][3] == "JSESSIONID=abc"
    post = _Handler.hits[2]
    assert post[2] == "application/x-www-form-urlencoded" and post[4] == "a=1&b=two"
    # Windows PowerShell 5.1 (.NET Framework) refuses a GET that carries a
    # content object ("Cannot send a content-body with this verb-type"); .NET
    # sends one as Content-Length: 0 with a form Content-Type, which this
    # catches on every host. Every GET goes out with no body headers.
    gets = [h for h in _Handler.hits if h[0] == "GET"]
    assert len(gets) == len(_Handler.hits) - 1
    for h in gets:
        assert (h[2], h[6], h[8], h[4]) == (None, None, None, ""), h
    # No "Expect: 100-continue" on the form (.NET Framework adds it by default;
    # install.py sends none).
    assert post[7] is None


def _serve():
    _Handler.hits = []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _py_auth_failure(install_mod, base, capsys):
    client = install_mod.Client("127.0.0.1", "admin", "placeholder", "Local", False)
    client.base = base
    with pytest.raises(SystemExit) as exc:
        client.authenticate()
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR: ") and err.count("\n") == 1, err
    return err[len("ERROR: "):].rstrip("\n")


@needs_pwsh
def test_install_ps1_token_failure_matches_install_py(tmp_path, install_mod, capsys):
    """A refused Suite API token request prints one line in both installers:
    "Authentication failed (401): <answer>", the answer on one line even when
    the server pretty-prints it (live QA: install.ps1 printed "Authentication
    failed:" and then the JSON over several lines)."""
    server = _serve()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        scen = tmp_path / "scenario.json"
        out = tmp_path / "out.json"
        paths = ["/suite-api", "/pretty/suite-api"]
        scen.write_text(json.dumps({"mode": "auth", "base": base, "paths": paths}),
                        encoding="utf-8")
        proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
        rows = json.loads(out.read_text(encoding="utf-8-sig"))
        got = [r["result"] for r in rows]
        want = [_py_auth_failure(install_mod, base + p, capsys) for p in paths]
        # The success path still takes the token (Invoke-WebRequest now).
        scen.write_text(json.dumps({"mode": "auth", "base": base, "paths": ["/ok/suite-api"]}),
                        encoding="utf-8")
        proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
        assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
        ok = json.loads(out.read_text(encoding="utf-8-sig"))[0]
        client = install_mod.Client("127.0.0.1", "admin", "placeholder", "Local", False)
        client.base = base + "/ok/suite-api"
        client.authenticate()
    finally:
        server.shutdown()
        server.server_close()
    one = ('Authentication failed (401): {"message":"Invalid username or password.",'
           '"httpStatusCode":401}')
    pretty = ('Authentication failed (401): { "message" : "Invalid username or password.", '
              '"httpStatusCode" : 401 }')
    assert want == [one, pretty]
    assert got == want
    assert ok["result"] is None and ok["token"] == client._token == "t-1"


def test_one_line_rule(install_mod):
    assert install_mod._one_line(None) == ""
    assert install_mod._one_line("  a\r\n  b \n\n c  ") == "a b c"
    assert install_mod._one_line("a  b") == "a  b"


# --- the CSRF token: cookie (through 9.1.1) or global data (9.1.2) ------------------

CLOSED = " The session this login opened was logged out."
LEFT_OPEN = (" The session this login opened could not be logged out; it holds the account's "
             "slot until the console times it out, and a login before then may answer "
             "concurrentSessionDetected.")
NO_TOKEN = ("no CSRF token for the /ui/ session on ops.example.test: the OPS_SESSION cookie is "
            "not base64 JSON carrying csrfToken (the form through 9.1.1), and "
            "commonJS.action?mainAction=getApplicationGlobalData (the source on 9.1.2) answered "
            "HTTP {status} without a secureToken.")


def test_a_json_cookie_needs_no_extra_request(install_mod, monkeypatch, capsys):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name("local-unset"))
    assert got["csrf"] == "csrf-1"
    assert [c[1] for c in got["calls"]] == ["seed", "post", "index"]


@pytest.mark.parametrize("name, steps", [
    ("opaque-cookie", ["seed", "post", "index", "global"]),
    ("opaque-cookie-ad", ["seed", "lookup", "post", "index", "global"]),
    ("no-cookie-global-ok", ["seed", "post", "index", "global"]),
])
def test_an_opaque_cookie_takes_the_token_from_global_data(install_mod, monkeypatch, capsys,
                                                           name, steps):
    """9.1.2: asked after index.action, without a redirect, and no logout."""
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"] is None and got["csrf"] == "csrf-g"
    assert [c[1] for c in got["calls"]] == steps
    assert got["calls"][-1][2] is None and got["calls"][-1][3] is False


@pytest.mark.parametrize("name, status", [
    ("opaque-global-302", 302), ("opaque-global-html", 200),
    ("opaque-global-no-token", 200), ("opaque-global-500", 500)])
def test_no_token_anywhere_logs_the_session_out(install_mod, monkeypatch, capsys, name, status):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["csrf"] is None
    assert got["failed"] == NO_TOKEN.format(status=status) + CLOSED
    assert [c[1] for c in got["calls"]] == ["seed", "post", "index", "global", "logout"]
    assert got["calls"][-1][3] is False  # the logout follows no redirect
    assert _opaque_cookie()[:16] not in got["failed"] and PW not in got["failed"]


@pytest.mark.parametrize("name", ["index-throws", "opaque-global-throws"])
def test_a_dropped_connection_after_ok_logs_the_session_out(install_mod, monkeypatch, capsys, name):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"] == (
        "UI login: the connection to ops.example.test failed after the login form was sent "
        "or while sending it; the server may have received the credential. Check the host "
        "and the network, then retry." + CLOSED)
    assert [c[1] for c in got["calls"]][-1] == "logout"


@pytest.mark.parametrize("name", ["no-token-logout-200", "no-token-logout-throws"])
def test_a_logout_that_does_not_answer_302_is_reported_as_left_open(install_mod, monkeypatch,
                                                                    capsys, name):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    assert got["failed"] == NO_TOKEN.format(status=302) + LEFT_OPEN


@pytest.mark.parametrize("name", ["post-q-local", "post-307", "post-throws", "post-locked",
                                  "not-found"])
def test_a_login_that_was_not_accepted_is_not_logged_out(install_mod, monkeypatch, capsys, name):
    got = _run_py(install_mod, monkeypatch, capsys, _by_name(name))
    steps = [c[1] for c in got["calls"]]
    assert "logout" not in steps and "global" not in steps and "index" not in steps
    assert "logged out" not in got["failed"]


# --- any exception after ok closes the session (review W1) -------------------------

class _Conflict(RuntimeError):
    """Stands in for requests.cookies.CookieConflictError, which is a
    RuntimeError and not a RequestException."""


def _login_raising(install_mod, monkeypatch, case, step, error):
    session = _FakeSession(case)
    real = session._answer

    def answer(method, this_step, body, kwargs):
        if this_step == step:
            session.calls.append((method, this_step, body, kwargs.get("allow_redirects", True)))
            raise error
        return real(method, this_step, body, kwargs)

    session._answer = answer
    monkeypatch.setattr(install_mod, "_new_session", lambda verify: session)
    ui = install_mod.UIClient(HOST, "admin", PW)
    with pytest.raises(type(error)) as ei:
        ui.login()
    return ui, session, ei.value


@pytest.mark.parametrize("error", [_Conflict("two OPS_SESSION cookies"), KeyboardInterrupt(),
                                   ValueError("a bug")],
                         ids=["cookie-conflict", "ctrl-c", "other-exception"])
@pytest.mark.parametrize("step", ["index", "global"])
def test_install_py_any_exception_after_ok_logs_the_session_out(install_mod, monkeypatch,
                                                                 capsys, error, step):
    ui, session, raised = _login_raising(install_mod, monkeypatch, _by_name("opaque-cookie"),
                                         step, error)
    assert raised is error                          # not reworded, not swallowed
    assert [c[1] for c in session.calls][-1] == "logout"
    assert [c[1] for c in session.calls].count("logout") == 1
    assert ui._csrf_token is None and ui._session is None
    assert capsys.readouterr().err == ""            # the exception is the report


@pytest.mark.parametrize("error", [_Conflict("x"), KeyboardInterrupt()], ids=["error", "ctrl-c"])
def test_install_py_an_exception_before_ok_closes_nothing(install_mod, monkeypatch, error):
    _ui, session, _ = _login_raising(install_mod, monkeypatch, _by_name("opaque-cookie"),
                                     "post", error)
    assert "logout" not in [c[1] for c in session.calls]


def test_install_py_cleanup_logout_is_bounded(install_mod, monkeypatch, capsys):
    """Review N1."""
    session = _FakeSession(_by_name("opaque-global-302"))
    seen = []
    real_get = session.get

    def spy(url, params=None, **kwargs):
        seen.append((params, dict(kwargs)))
        return real_get(url, params=params, **kwargs)

    session.get = spy
    monkeypatch.setattr(install_mod, "_new_session", lambda verify: session)
    with pytest.raises(SystemExit):
        install_mod.UIClient(HOST, "admin", PW).login()
    capsys.readouterr()
    assert seen[-1] == ({"mainAction": "logout"},
                        {"allow_redirects": False, "timeout": install_mod._UI_LOGOUT_TIMEOUT_S})
    assert 0 < install_mod._UI_LOGOUT_TIMEOUT_S <= 30
