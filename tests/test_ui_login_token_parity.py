"""One token rule in three places: vcfcf_common.ui_login, the bundle
installer install.py, and install.ps1.

The installers ship standalone, so they restate the shared login's token
logic (which cookie is readable, what a getApplicationGlobalData answer
yields, the no-token sentences, the logout note). This file pins the three
copies to one another on the same inputs, PowerShell included.

Every cookie is synthetic: built here to the shapes measured on 9.1.1
(base64 of a JSON object) and 9.1.2 (base64 of bytes that are not text), see
knowledge/context/wire-formats/auth_source_wire_formats.md §"OPS_SESSION on
9.1.2". None is a recorded value; every credential is a placeholder.

install.ps1 reads JSON with its own scanner, not ConvertFrom-Json: the real
getApplicationGlobalData answer (about 200 KB, measured on 9.1.1) nests an
object with an empty key, which ConvertFrom-Json refuses outright (found
live on devel_9_1, 2027-01-01: the first port answered "no token" to a good
answer). BIG_GLOBAL below has that shape. The scanner must agree with
json.loads on what is JSON at all, so the matrix carries malformed documents
as well as well-formed ones. Nesting is capped at the same fixed depth (64)
in all three, so the copies also agree past the point where Python's parser
alone would give up and the scanner alone would not.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import requests

from ps_runner import ps_exe, run_ps_file  # noqa: F401  (ps_exe is a fixture)
from ui_login_fakes import FakeResp, FakeUIHttp, json_ops_session, opaque_ops_session
from vcfcf_common import ui_login as core

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = REPO / "src" / "vcfcf_packaging" / "templates"
PS_HARNESS = Path(__file__).parent / "fixtures" / "install_ps1_ui_login_harness.ps1"
needs_pwsh = pytest.mark.usefixtures("ps_exe")

HOST = "ops.example.test"
PW = "placeholder-never-printed"


def _b64(data) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
    return base64.b64encode(raw).decode()


#: (id, cookie, expected token). The expectation is stated, not derived, so
#: a rule change in all three copies at once still has to be written down.
COOKIES = [
    ("none", None, None),
    ("empty", "", None),
    ("json-token", _b64({"csrfToken": "t-1"}), "t-1"),
    ("json-token-among-keys", _b64({"isDark": False, "userName": "admin", "csrfToken": "t-2",
                                    "inactivityTimeout": 30}), "t-2"),
    ("json-9-1-1-shape", _b64({
        "isDark": False, "timePreference": 1, "ipfOptIn": False, "authSourceGroup": "local",
        "opsPlatformSessionId": "p" * 74, "hostTimezoneOffset": 0, "isSuperAdmin": True,
        "isAdmin": True, "userName": "admin", "locale": "en-US", "authSourceName": "Local",
        "userId": "0" * 36, "opsTrackerId": "1" * 36, "inactivityTimeout": 30,
        "isAnonymous": False, "csrfToken": "00000000-0000-4000-8000-00000000c5f1",
        "allowChangePassword": True, "authSourceType": "LOCAL", "opsUISessionId": "a" * 32}),
     "00000000-0000-4000-8000-00000000c5f1"),
    ("json-non-ascii", _b64({"userName": "Zoë", "csrfToken": "t-é"}), "t-é"),
    ("json-leading-whitespace", _b64(b'  \n{"csrfToken": "t-3"}\n'), "t-3"),
    ("opaque-628", opaque_ops_session(), None),
    ("opaque-64", opaque_ops_session(64), None),
    ("opaque-but-ascii", _b64(b"not json, just text"), None),
    ("no-token-key", _b64({"userName": "admin"}), None),
    ("wrong-key-case", _b64({"CSRFTOKEN": "t", "csrftoken": "u"}), None),
    ("secure-token-key", _b64({"secureToken": "t"}), None),
    ("empty-token", _b64({"csrfToken": ""}), None),
    ("number-token", _b64({"csrfToken": 7}), None),
    ("bool-token", _b64({"csrfToken": True}), None),
    ("null-token", _b64({"csrfToken": None}), None),
    ("list-token", _b64({"csrfToken": ["t"]}), None),
    ("object-token", _b64({"csrfToken": {"v": "t"}}), None),
    ("json-list", _b64(["csrfToken"]), None),
    ("json-list-of-objects", _b64([{"csrfToken": "t"}]), None),
    ("json-string", _b64(b'"csrfToken"'), None),
    ("json-number", _b64(b"7"), None),
    ("empty-object", _b64({}), None),
    ("truncated-json", _b64(b'{"csrfToken": "t'), None),
    ("utf16-json", _b64('{"csrfToken": "t"}'.encode("utf-16")), None),
    ("not-base64", "not base64 at all", None),
    ("bad-length", _b64({"csrfToken": "t-1"}).rstrip("=")[:-1], None),
    ("unpadded", "eyJjc3JmVG9rZW4iOiAidCJ9"[:-1], None),
    ("three-pads", "QUJD====", None),
    ("inner-padding", "QQ==" + _b64({"csrfToken": "t"}), None),
    ("urlsafe-alphabet", _b64({"csrfToken": "t"}) .replace("+", "-").replace("/", "_") + "-_-_", None),
    ("url-encoded-padding", _b64({"csrfToken": "tt"}).replace("=", "%3D"), None),
    ("quoted", '"' + _b64({"csrfToken": "t"}) + '"', None),
    ("inner-whitespace", _b64({"csrfToken": "t-1"})[:8] + " " + _b64({"csrfToken": "t-1"})[8:] + "===", None),
    ("trailing-newline", _b64({"csrfToken": "t-11"}) + "\n", None),
    ("jwt-like", ".".join([_b64({"alg": "none"}), _b64({"csrfToken": "t"}), "sig0"]), None),
    ("empty-key-beside-token", _b64(b'{"": 1, "csrfToken": "t-4"}'), "t-4"),
    ("case-colliding-keys", _b64(b'{"CSRFTOKEN": "no", "csrfToken": "t-5", "csrftoken": "no"}'), "t-5"),
    ("duplicate-token-last-wins", _b64(b'{"csrfToken": "a", "csrfToken": "t-6"}'), "t-6"),
    ("nested-token-only", _b64(b'{"session": {"csrfToken": "t"}}'), None),
    ("trailing-garbage", _b64(b'{"csrfToken": "t"} x'), None),
    ("trailing-comma", _b64(b'{"csrfToken": "t",}'), None),
]

#: (id, status, body text, expected token) for getApplicationGlobalData.
GLOBAL = [
    ("ok", 200, json.dumps({"secureToken": "g-1", "alertTypes": {}}), "g-1"),
    ("ok-pretty", 200, '\n {\n  "isLoggedIn" : true,\n  "secureToken" : "g-2"\n }\n', "g-2"),
    ("302-empty", 302, "", None),
    ("302-with-token", 302, json.dumps({"secureToken": "g"}), None),
    ("500", 500, "boom", None),
    ("401-with-token", 401, json.dumps({"secureToken": "g"}), None),
    ("none-status", None, json.dumps({"secureToken": "g"}), None),
    ("200-empty", 200, "", None),
    ("200-null-body", 200, None, None),
    ("200-html", 200, "<html>login</html>", None),
    ("200-js-bundle", 200, "var a = {secureToken: 'g'};", None),
    ("no-token-key", 200, json.dumps({"alertTypes": {}}), None),
    ("csrf-key-only", 200, json.dumps({"csrfToken": "g"}), None),
    ("wrong-key-case", 200, json.dumps({"securetoken": "g"}), None),
    ("empty-token", 200, json.dumps({"secureToken": ""}), None),
    ("number-token", 200, json.dumps({"secureToken": 5}), None),
    ("null-token", 200, json.dumps({"secureToken": None}), None),
    ("list", 200, json.dumps(["secureToken"]), None),
    ("list-of-objects", 200, json.dumps([{"secureToken": "g"}]), None),
    ("string", 200, '"secureToken"', None),
    ("truncated", 200, '{"secureToken": "g', None),
]


def _big_global(token="g-big"):
    """The measured shape: secureToken first, then dozens of scalar members,
    and a nested object of 1091 keys one of which is the empty string and
    several of which differ only in case; about 200 KB."""
    bundle = {f"msg.key.{i}": f'Text {i} with "quotes", a \\ and \u00e9 ' + "x" * 150
              for i in range(1085)}
    bundle.update({"": "empty key", "Yes": "Yes", "yes": "yes", "YES": "YES",
                   "secureToken": "nested-not-this", "csrfToken": "nested-not-this"})
    assert len(bundle) == 1091
    doc = {"secureToken": token, "alertTypes": {"type_15": {"key": 15, "name": "n",
           "subtypes": {"subtype_18": {"key": 18, "name": "s"}}}},
           "userName": "admin", "firstName": None, "vcfMode": True, "ratio": 1.5e-3,
           "list": [1, [2, {"secureToken": "in-a-list"}], "x"], "bundle": bundle}
    text = json.dumps(doc, ensure_ascii=False)
    assert len(text) > 190_000
    return text


#: More documents for the JSON reading itself, as global-data answers (the
#: cookie goes through the same reader). (id, text, expected token). Raw
#: strings: a backslash here is a backslash in the document.
JSON_DOCS = [
    ("big-measured-shape", _big_global(), "g-big"),
    ("big-token-last", json.dumps({"bundle": {"": 1, "a": 1, "A": 2}, "secureToken": "g-last"}),
     "g-last"),
    ("empty-key-top-level", r'{"": "x", "secureToken": "g"}', "g"),
    ("case-colliding-top-level",
     r'{"SecureToken": "no", "secureToken": "g", "SECURETOKEN": "no"}', "g"),
    ("duplicate-key-last-wins", r'{"secureToken": "first", "secureToken": "last"}', "last"),
    ("duplicate-key-last-not-a-string", r'{"secureToken": "first", "secureToken": 5}', None),
    ("duplicate-key-last-an-object", r'{"secureToken": "first", "secureToken": {"a": "b"}}', None),
    ("nested-only", r'{"a": {"secureToken": "g"}}', None),
    ("nested-then-top", r'{"a": {"secureToken": "no"}, "secureToken": "g"}', "g"),
    ("in-array-only", r'{"a": [{"secureToken": "no"}, "secureToken", ":", "g"]}', None),
    ("key-as-a-value", r'{"x": "secureToken", "y": "g"}', None),
    ("escaped-key", r'{"secure\u0054oken": "g"}', "g"),
    ("escaped-value", r'{"secureToken": "a\"b\\c\/d\n\t\b\f\r\u00e9\ud83d\ude00"}',
     'a"b\\c/d\n\t\b\f\r\u00e9\U0001F600'),
    ("structural-chars-in-strings", r'{"a": "}{][,:\"", "secureToken": "g}"}', "g}"),
    ("all-scalars",
     r'{"a": -0.5e+10, "b": true, "c": false, "d": null, "e": 0, "f": 12E3, "secureToken": "g"}', "g"),
    ("python-only-scalars", r'{"a": NaN, "b": Infinity, "c": -Infinity, "secureToken": "g"}', "g"),
    ("whitespace-everywhere", ' \r\n\t{ "secureToken" \n:\t"g" , "a" : [ ] , "b" : { } } \n', "g"),
    # Depth: 64 containers open at once (the document's object included) is
    # read, 65 is not, in every copy. Python alone would stop near its
    # recursion limit and the PowerShell scanner never.
    ("depth-64-arrays", '{"a": ' + "[" * 63 + "]" * 63 + ', "secureToken": "g"}', "g"),
    ("depth-65-arrays", '{"a": ' + "[" * 64 + "]" * 64 + ', "secureToken": "g"}', None),
    ("depth-64-objects", '{"secureToken": "g", "a": ' + '{"k": ' * 63 + "1" + "}" * 63 + "}", "g"),
    ("depth-65-objects", '{"secureToken": "g", "a": ' + '{"k": ' * 64 + "1" + "}" * 64 + "}", None),
    ("depth-65-mixed", '{"a": ' + '[{"k": ' * 32 + "1" + "}]" * 32 + ', "secureToken": "g"}', None),
    ("depth-64-mixed", '{"a": ' + '[{"k": ' * 31 + "[]" + "}]" * 31 + ', "secureToken": "g"}', "g"),
    ("depth-2000", '{"a": ' + "[" * 2000 + "]" * 2000 + ', "secureToken": "g"}', None),
    ("depth-100000", '{"secureToken": "g", "a": ' + "[" * 100000 + "]" * 100000 + "}", None),
    ("depth-65-in-a-replaced-value",
     '{"a": ' + "[" * 64 + "]" * 64 + ', "a": 1, "secureToken": "g"}', None),
    ("depth-65-after-the-token", '{"secureToken": "g", "z": ' + "[" * 64 + "]" * 64 + "}", None),
    ("wide-not-deep", '{"a": [' + ", ".join(["[[]]"] * 500) + '], "secureToken": "g"}', "g"),
    ("brackets-in-strings-are-not-depth",
     '{"a": "' + "[{" * 200 + '", "b": "\\\"' + "[" * 100 + '", "secureToken": "g"}', "g"),
    # Not JSON: no token, however plainly one can be seen.
    ("trailing-garbage", r'{"secureToken": "g"} x', None),
    ("two-documents", r'{"secureToken": "g"}{"a": 1}', None),
    ("truncated-after-token", r'{"secureToken": "g", "a": ', None),
    ("unclosed", r'{"secureToken": "g"', None),
    ("trailing-comma", r'{"secureToken": "g",}', None),
    ("leading-comma", r'{,"secureToken": "g"}', None),
    ("missing-comma", r'{"secureToken": "g" "a": 1}', None),
    ("missing-colon", r'{"secureToken" "g"}', None),
    ("single-quotes", r"{'secureToken': 'g'}", None),
    ("unquoted-key", r'{secureToken: "g"}', None),
    ("comment", r'{"secureToken": "g" /* c */}', None),
    ("mismatched-brackets", r'{"a": [1}, "secureToken": "g"]', None),
    ("leading-zero", r'{"a": 01, "secureToken": "g"}', None),
    ("bare-dot-number", r'{"a": 1., "secureToken": "g"}', None),
    ("plus-number", r'{"a": +1, "secureToken": "g"}', None),
    ("bad-escape", r'{"a": "\x41", "secureToken": "g"}', None),
    ("short-unicode-escape", r'{"a": "\u00e", "secureToken": "g"}', None),
    ("raw-newline-in-string", '{"a": "line\nbreak", "secureToken": "g"}', None),
    ("raw-tab-in-string", '{"a": "tab\there", "secureToken": "g"}', None),
    ("nbsp-before", '\u00a0{"secureToken": "g"}', None),
    ("bom-before", '\ufeff{"secureToken": "g"}', None),
    ("value-then-colon", r'{"secureToken": "g": "h"}', None),
    ("array-with-colon", r'{"a": ["x": 1], "secureToken": "g"}', None),
    ("object-without-values", r'{"a", "secureToken": "g"}', None),
    ("number-key", r'{1: "a", "secureToken": "g"}', None),
    ("lone-brace", "{", None),
    ("empty-object", "{}", None),
]
GLOBAL = GLOBAL + [(f"doc-{name}", 200, text, want) for name, text, want in JSON_DOCS]

MESSAGES = [
    {"host": HOST, "had_cookie": True, "status": 302},
    {"host": HOST, "had_cookie": True, "status": 200},
    {"host": HOST, "had_cookie": True, "status": None},
    {"host": HOST, "had_cookie": False, "status": 302},
    {"host": "ops-912.example", "had_cookie": False, "status": 500},
]


@pytest.fixture(scope="module")
def install_mod():
    spec = importlib.util.spec_from_file_location("_install_template_token", TEMPLATES / "install.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_token"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ps_token(tmp_path_factory):
    """install.ps1's answers for COOKIES, GLOBAL and MESSAGES, one pwsh run."""
    from ps_runner import require_ps
    require_ps()
    d = tmp_path_factory.mktemp("token")
    scen, out = d / "scenario.json", d / "out.json"
    scen.write_text(json.dumps({
        "mode": "token", "cookies": [c[1] for c in COOKIES],
        "global": [{"status": g[1], "text": g[2]} for g in GLOBAL],
        "messages": MESSAGES}), encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    rows = json.loads(out.read_text(encoding="utf-8-sig"))
    assert [r["kind"] for r in rows] == ["token"]
    return rows[0]["result"]


# --- the fixtures are what they claim ---------------------------------------------

def test_the_ids_are_unique_and_the_opaque_cookie_has_the_measured_shape():
    assert len({c[0] for c in COOKIES}) == len(COOKIES)
    assert len({g[0] for g in GLOBAL}) == len(GLOBAL)
    value = dict((c[0], c[1]) for c in COOKIES)["opaque-628"]
    raw = base64.b64decode(value, validate=True)
    assert len(value) == 840 and len(raw) == 628
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")


# --- the cookie -----------------------------------------------------------------

@pytest.mark.parametrize("name, cookie, want", COOKIES, ids=[c[0] for c in COOKIES])
def test_core_and_install_py_read_a_cookie_alike(install_mod, name, cookie, want):
    assert core._csrf_from_cookie(cookie) == want
    assert install_mod._ui_csrf_from_cookie(cookie) == want


@needs_pwsh
def test_install_ps1_reads_every_cookie_as_core_does(ps_token):
    got = dict(zip([c[0] for c in COOKIES], ps_token["cookies"]))
    assert got == {c[0]: core._csrf_from_cookie(c[1]) for c in COOKIES}
    assert got == {c[0]: c[2] for c in COOKIES}


# --- the global data answer --------------------------------------------------------

@pytest.mark.parametrize("name, status, text, want", GLOBAL, ids=[g[0] for g in GLOBAL])
def test_core_and_install_py_read_a_global_data_answer_alike(install_mod, name, status, text, want):
    assert core._global_data_token(status, text) == want
    assert install_mod._ui_global_data_token(status, text) == want


@needs_pwsh
def test_install_ps1_reads_every_global_data_answer_as_core_does(ps_token):
    got = dict(zip([g[0] for g in GLOBAL], ps_token["global"]))
    assert got == {g[0]: core._global_data_token(g[1], g[2]) for g in GLOBAL}
    assert got == {g[0]: g[3] for g in GLOBAL}


# --- the sentences -------------------------------------------------------------------

def test_core_and_install_py_carry_the_same_sentences(install_mod):
    assert install_mod._UI_GLOBAL_DATA == core._GLOBAL_DATA
    assert install_mod._UI_SESSION_CLOSED == core._SESSION_CLOSED
    assert install_mod._UI_SESSION_LEFT_OPEN == core._SESSION_LEFT_OPEN
    assert install_mod._UI_BASE64_RE.pattern == core._BASE64_RE.pattern
    assert install_mod._UI_JSON_MAX_DEPTH == core._JSON_MAX_DEPTH == 64
    assert install_mod._UI_JSON_DEPTH_RE.pattern == core._JSON_DEPTH_RE.pattern
    assert install_mod._UI_LOGOUT_TIMEOUT_S == core._LOGOUT_TIMEOUT_S == 10
    for m in MESSAGES:
        assert (install_mod._ui_no_token_message(m["host"], m["had_cookie"], m["status"])
                == core._no_token_message(m["host"], m["had_cookie"], m["status"]))


@needs_pwsh
def test_install_ps1_carries_the_same_sentences(ps_token):
    assert ps_token["global_data"] == core._GLOBAL_DATA
    assert ps_token["json_max_depth"] == core._JSON_MAX_DEPTH
    assert ps_token["session_closed"] == core._SESSION_CLOSED
    assert ps_token["session_left_open"] == core._SESSION_LEFT_OPEN
    assert ps_token["messages"] == [
        core._no_token_message(m["host"], m["had_cookie"], m["status"]) for m in MESSAGES]


def test_no_sentence_can_carry_a_cookie_or_an_answer():
    """The messages are built from the host, a flag and a status only."""
    import inspect
    assert list(inspect.signature(core._no_token_message).parameters) == [
        "host", "had_cookie", "global_status"]


# --- the whole login: core against install.py ----------------------------------------

class _Scenario:
    """One login scenario, expressed for both fakes."""

    def __init__(self, name, cookie, global_answer, logout=(302, ""), fail_at=None):
        self.name, self.cookie, self.global_answer = name, cookie, global_answer
        self.logout, self.fail_at = logout, fail_at


SCENARIOS = [
    _Scenario("json-cookie", json_ops_session({"csrfToken": "csrf-1"}), (302, "")),
    _Scenario("opaque-global-ok", opaque_ops_session(), (200, json.dumps({"secureToken": "csrf-g"}))),
    _Scenario("no-cookie-global-ok", None, (200, json.dumps({"secureToken": "csrf-g"}))),
    _Scenario("opaque-global-302", opaque_ops_session(), (302, "")),
    _Scenario("opaque-global-html", opaque_ops_session(), (200, "<html/>")),
    _Scenario("no-cookie-global-302", None, (302, "")),
    _Scenario("opaque-logout-200", opaque_ops_session(), (302, ""), logout=(200, "<html/>")),
    _Scenario("opaque-logout-throws", opaque_ops_session(), (302, ""), logout=None),
    _Scenario("index-throws", opaque_ops_session(), (302, ""), fail_at="index"),
    _Scenario("global-throws", opaque_ops_session(), (302, ""), fail_at="global"),
]


def _steps(path, params):
    if path == "/ui/index.action":
        return "index"
    if path == "/ui/commonJS.action":
        return "global"
    if (params or {}).get("mainAction") == "logout":
        return "logout"
    return None


def _run_core(sc):
    def _logout():
        if sc.logout is None:
            raise requests.exceptions.ConnectionError("gone")
        return FakeResp(sc.logout[0], sc.logout[1])

    http = FakeUIHttp({HOST: []}, ops_session=sc.cookie,
                      global_data=lambda host: FakeResp(sc.global_answer[0], sc.global_answer[1]),
                      logout_answer=_logout)
    real_get = http.get

    def get(url, params=None, allow_redirects=True, **kw):
        step = _steps("/" + url.split("://", 1)[1].partition("/")[2], params)
        if step and step == sc.fail_at:
            http.calls.append(("GET", HOST, url.split(HOST, 1)[1], dict(params or {})))
            raise requests.exceptions.ConnectionError("reset")
        return real_get(url, params=params, allow_redirects=allow_redirects, **kw)

    http.get = get
    token, message = None, None
    try:
        token = core.ui_login(http, HOST, "admin", PW)
    except core.UILoginError as exc:
        message = str(exc)
    steps = [s for s in (_steps(c[2], c[3]) for c in http.calls if c[0] == "GET") if s]
    return token, message, steps


def _run_install_py(install_mod, monkeypatch, capsys, sc):
    class Resp:
        def __init__(self, status, text, cookies=None):
            self.status_code, self.text, self.cookies = status, text, cookies or {}

    class Session:
        def __init__(self):
            self.calls, self.cookies = [], {}

        def get(self, url, params=None, **kw):
            step = _steps("/" + url.split("://", 1)[1].partition("/")[2], params)
            if step:
                self.calls.append(step)
            if step and step == sc.fail_at:
                raise requests.exceptions.ConnectionError("reset")
            if step == "index":
                return Resp(302, "", {"OPS_SESSION": sc.cookie} if sc.cookie else {})
            if step == "global":
                return Resp(*sc.global_answer)
            if step == "logout":
                if sc.logout is None:
                    raise requests.exceptions.ConnectionError("gone")
                return Resp(*sc.logout)
            return Resp(200, "<html/>")

        def post(self, url, data=None, **kw):
            return Resp(200, "ok")

    session = Session()
    monkeypatch.setattr(install_mod, "_new_session", lambda verify: session)
    ui = install_mod.UIClient(HOST, "admin", PW)
    message = None
    try:
        ui.login()
    except SystemExit:
        message = capsys.readouterr().err[len("ERROR: "):].rstrip("\n")
    return ui._csrf_token, message, session.calls


@pytest.mark.parametrize("sc", SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_core_and_install_py_log_in_alike(install_mod, monkeypatch, capsys, sc):
    """Same token, same requests after the POST (index, global data, logout)
    and, on failure, the same sentence about the token and the session. The
    connection-failure sentence itself is each caller's own; its logout note
    is shared."""
    core_token, core_msg, core_steps = _run_core(sc)
    py_token, py_msg, py_steps = _run_install_py(install_mod, monkeypatch, capsys, sc)
    assert core_token == py_token
    assert core_steps == py_steps
    assert (core_msg is None) == (py_msg is None)
    if core_msg is None:
        assert core_token and "logout" not in core_steps
        return
    assert core_steps[-1] == "logout"
    note = core._SESSION_CLOSED if sc.logout == (302, "") else core._SESSION_LEFT_OPEN
    assert core_msg.endswith(note) and py_msg.endswith(note)
    if sc.fail_at is None:
        assert core_msg == py_msg
    for text in (core_msg, py_msg):
        assert PW not in text and (sc.cookie or "no-cookie")[:16] not in text
