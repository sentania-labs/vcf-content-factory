"""The /ui/ login's CSRF token across versions.

Through 9.1.1 the ``OPS_SESSION`` cookie is base64 JSON carrying
``csrfToken``. On 9.1.2 it is opaque (base64 of bytes that are not text),
and the token comes from ``commonJS.action?mainAction=
getApplicationGlobalData`` (``secureToken``). Measured 2027-01-01:
knowledge/context/wire-formats/auth_source_wire_formats.md
§"OPS_SESSION on 9.1.2".

Every cookie here is synthetic, built to the measured shape
(tests/ui_login_fakes.py); none is a recorded value. Placeholder
credentials only.
"""
from __future__ import annotations

import base64
import json

import pytest
import requests

from ui_login_fakes import (DUMMY_CSRF, SOURCES_9_1, FakeResp, FakeUIHttp,
                            json_ops_session, opaque_ops_session)
from vcfcf_common.ui_login import (UILoginError, _csrf_from_cookie, login,
                                   ui_login)

HOST = "ops-912.example"
PW = "pw-placeholder-never-printed"
UPN = "svc-ops@int.example.net"
LOGGED_OUT = "The session this login opened was logged out."
NOT_LOGGED_OUT = "could not be logged out"


def _http(**kw):
    return FakeUIHttp({HOST: SOURCES_9_1}, **kw)


# --- the fixtures have the measured shapes -----------------------------------

def test_the_opaque_fixture_has_the_measured_9_1_2_shape():
    value = opaque_ops_session()
    # 840 characters, a multiple of four, the standard alphabet with + and /.
    assert len(value) == 840 and len(value) % 4 == 0
    assert "+" in value and "/" in value and value.endswith("=")
    assert "%" not in value and "." not in value and '"' not in value
    raw = base64.b64decode(value, validate=True)
    assert len(raw) == 628
    with pytest.raises(UnicodeDecodeError) as ei:
        raw.decode("utf-8")
    assert ei.value.start == 1
    # Not text in any wrapper: nearly every byte value, under half printable.
    assert len(set(raw)) > 230
    assert sum(32 <= b < 127 for b in raw) / len(raw) < 0.5
    # It is what the old decode raised on.
    with pytest.raises(UnicodeDecodeError):
        json.loads(raw)


def test_the_json_fixture_has_the_shape_through_9_1_1():
    value = json_ops_session()
    assert json.loads(base64.b64decode(value, validate=True)) == {"csrfToken": DUMMY_CSRF}


# --- reading the cookie -------------------------------------------------------

@pytest.mark.parametrize("cookie", [
    None, "", opaque_ops_session(), opaque_ops_session(64), "not base64 at all",
    base64.b64encode(b"[1, 2]").decode(),
    base64.b64encode(b"\"text\"").decode(),
    json_ops_session({"userName": "admin"}),
    json_ops_session({"csrfToken": ""}),
    json_ops_session({"csrfToken": 7}),
], ids=["none", "empty", "opaque-628", "opaque-64", "not-base64", "json-list",
        "json-string", "no-token-key", "empty-token", "non-string-token"])
def test_a_cookie_without_a_readable_token_reads_as_none(cookie):
    assert _csrf_from_cookie(cookie) is None


def test_a_json_cookie_yields_its_token():
    assert _csrf_from_cookie(json_ops_session({"csrfToken": "t-1", "userName": "admin"})) == "t-1"


# --- the login -----------------------------------------------------------------

def test_a_readable_cookie_needs_no_extra_request():
    """Through 9.1.1: seed, POST, index. No global-data call, no logout."""
    http = _http()
    assert ui_login(http, HOST, "admin", PW) == DUMMY_CSRF
    assert http.global_data_calls() == [] and http.logouts() == []
    assert [(c[0], c[2]) for c in http.calls] == [
        ("GET", "/ui/login.action"), ("POST", "/ui/login.action"),
        ("GET", "/ui/index.action")]


@pytest.mark.parametrize("source, user", [("Local", "admin"), ("ad", UPN)])
def test_an_opaque_cookie_takes_the_token_from_global_data(source, user):
    """9.1.2: the token comes from getApplicationGlobalData, asked after
    index.action (before it the answer is 302), and nothing is logged out."""
    http = _http(ops_session=opaque_ops_session())
    result = login(http, HOST, user, PW, source)
    assert result.csrf_token == DUMMY_CSRF
    assert result.local is (source == "Local")
    tail = [(c[0], c[2]) for c in http.calls][-2:]
    assert tail == [("GET", "/ui/index.action"), ("GET", "/ui/commonJS.action")]
    assert http.global_data_calls()[0][3] == {"mainAction": "getApplicationGlobalData"}
    assert http.logouts() == []
    assert http.logged_in


def test_the_global_data_request_follows_no_redirect_and_carries_no_credential():
    http = _http(ops_session=opaque_ops_session())
    seen = []
    real_get = http.get

    def spy(url, params=None, allow_redirects=True, **kw):
        seen.append((url, dict(params or {}), allow_redirects, sorted(kw)))
        return real_get(url, params=params, allow_redirects=allow_redirects, **kw)

    http.get = spy
    ui_login(http, HOST, "admin", PW)
    assert seen[-1] == (f"https://{HOST}/ui/commonJS.action",
                        {"mainAction": "getApplicationGlobalData"}, False, [])


def test_no_cookie_at_all_still_takes_the_token_from_global_data():
    http = _http(ops_session=None)
    assert ui_login(http, HOST, "admin", PW) == DUMMY_CSRF


@pytest.mark.parametrize("answer, status", [
    (lambda host: FakeResp(302, ""), 302),
    (lambda host: FakeResp(200, "<html>login</html>"), 200),
    (lambda host: FakeResp(200, body={"alertTypes": {}}), 200),
    (lambda host: FakeResp(200, body={"secureToken": ""}), 200),
    (lambda host: FakeResp(200, body=["secureToken"]), 200),
    (lambda host: FakeResp(500, "boom"), 500),
], ids=["302", "html", "no-token-key", "empty-token", "json-list", "500"])
def test_no_token_anywhere_logs_the_session_out_and_says_so(answer, status):
    """The 2026-12-31 leak: a login the server accepted must not be left
    open when the token cannot be had, or the account's next login answers
    concurrentSessionDetected."""
    cookie = opaque_ops_session()
    http = _http(ops_session=cookie, global_data=answer)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "admin", PW)
    msg = str(ei.value)
    assert ei.value.posted
    assert f"no CSRF token for the /ui/ session on {HOST}" in msg
    assert f"answered HTTP {status} without a secureToken" in msg
    assert LOGGED_OUT in msg
    assert len(http.logouts()) == 1 and http.calls[-1] == http.logouts()[0]
    assert not http.logged_in
    # Nothing of the cookie, and no credential, reaches the message.
    assert cookie not in msg and cookie[:16] not in msg and PW not in msg


def test_no_cookie_and_no_token_keeps_the_cookie_wording_and_logs_out():
    http = _http(ops_session=None, global_data=lambda host: FakeResp(302, ""))
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "admin", PW)
    msg = str(ei.value)
    assert f"OPS_SESSION cookie not received from /ui/index.action on {HOST}" in msg
    assert LOGGED_OUT in msg and len(http.logouts()) == 1


@pytest.mark.parametrize("logout", [
    lambda: FakeResp(200, "<html>still here</html>"),
    lambda: (_ for _ in ()).throw(requests.exceptions.ConnectionError("gone")),
], ids=["not-a-302", "connection-error"])
def test_a_logout_that_does_not_answer_302_is_reported_as_left_open(logout):
    http = _http(ops_session=opaque_ops_session(),
                 global_data=lambda host: FakeResp(302, ""), logout_answer=logout)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "admin", PW)
    msg = str(ei.value)
    assert NOT_LOGGED_OUT in msg and "concurrentSessionDetected" in msg
    assert LOGGED_OUT not in msg


@pytest.mark.parametrize("fail_at", ["/ui/index.action", "/ui/commonJS.action"])
def test_a_dropped_connection_after_ok_logs_the_session_out(fail_at):
    http = _http(ops_session=opaque_ops_session())
    real_get = http.get

    def flaky(url, params=None, allow_redirects=True, **kw):
        if url.endswith(fail_at):
            http.calls.append(("GET", HOST, fail_at, dict(params or {})))
            raise requests.exceptions.ConnectionError("reset by peer")
        return real_get(url, params=params, allow_redirects=allow_redirects, **kw)

    http.get = flaky
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "admin", PW)
    msg = str(ei.value)
    assert ei.value.posted
    assert "failed during the /ui/ login, after the login form was sent" in msg
    assert LOGGED_OUT in msg and len(http.logouts()) == 1


def test_a_refused_login_is_not_logged_out():
    """Nothing was opened, so nothing is closed (and no extra request)."""
    http = _http(ops_session=opaque_ops_session())
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "nobody", PW)
    assert http.logouts() == [] and http.global_data_calls() == []
    assert "logged out" not in str(ei.value)


def test_a_dropped_login_post_is_not_logged_out():
    def boom(form):
        raise requests.exceptions.ConnectionError("reset by peer")

    http = _http(post_answer=boom)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "admin", PW)
    assert http.logouts() == [] and "logged out" not in str(ei.value)


# --- the callers ----------------------------------------------------------------

def test_dashboard_ui_client_logs_in_on_an_opaque_cookie(monkeypatch):
    import vcfcf_dashboards.ui_client as uc

    http = _http(ops_session=opaque_ops_session())
    monkeypatch.setattr(uc, "new_session", lambda verify=True: http)
    client = uc.VCFOpsUIClient(HOST, "admin", PW)
    client.login()
    assert client._require_auth() == (http, DUMMY_CSRF)
    assert client.suite_source == "Local"
    client.logout()
    assert len(http.logouts()) == 1 and not http.logged_in


def test_dashboard_ui_client_failure_is_a_uiclienterror_with_the_session_closed(monkeypatch):
    import vcfcf_dashboards.ui_client as uc

    http = _http(ops_session=opaque_ops_session(),
                 global_data=lambda host: FakeResp(302, ""))
    monkeypatch.setattr(uc, "new_session", lambda verify=True: http)
    client = uc.VCFOpsUIClient(HOST, "admin", PW)
    with pytest.raises(uc.UIClientError) as ei:
        client.login()
    assert LOGGED_OUT in str(ei.value)
    assert len(http.logouts()) == 1 and not http.logged_in


def test_installer_session_logs_in_on_an_opaque_cookie(monkeypatch):
    import vcfcf_managementpacks.installer as inst
    from vcfcf_common import client as common_client

    http = _http(ops_session=opaque_ops_session())
    monkeypatch.setattr(common_client, "new_session", lambda verify=True: http)
    sess = inst._UISession(HOST, "admin", PW)
    sess.login()
    assert sess._csrf == DUMMY_CSRF


# --- any exception after ok closes the session (review W1) -------------------------

class _Conflict(RuntimeError):
    """Stands in for requests.cookies.CookieConflictError (a RuntimeError,
    not a RequestException): the jar holds OPS_SESSION under two paths."""


@pytest.mark.parametrize("error", [_Conflict("two OPS_SESSION cookies"), KeyboardInterrupt(),
                                   ValueError("a bug"), SystemExit(3)],
                         ids=["cookie-conflict", "ctrl-c", "other-exception", "system-exit"])
@pytest.mark.parametrize("fail_at", ["/ui/index.action", "/ui/commonJS.action"])
def test_any_exception_after_ok_logs_the_session_out_and_goes_on_unchanged(error, fail_at):
    http = _http(ops_session=opaque_ops_session())
    real_get = http.get

    def get(url, params=None, allow_redirects=True, **kw):
        if url.endswith(fail_at):
            raise error
        return real_get(url, params=params, allow_redirects=allow_redirects, **kw)

    http.get = get
    with pytest.raises(type(error)) as ei:
        ui_login(http, HOST, "admin", PW)
    assert ei.value is error                       # not reworded, not wrapped
    assert len(http.logouts()) == 1 and not http.logged_in


def test_the_real_cookie_conflict_error_is_not_a_request_exception():
    """Why the worded branch alone was not enough."""
    assert not issubclass(requests.cookies.CookieConflictError,
                          requests.exceptions.RequestException)


@pytest.mark.parametrize("error", [_Conflict("x"), KeyboardInterrupt()], ids=["error", "ctrl-c"])
def test_an_exception_before_ok_closes_nothing(error):
    def boom(form):
        raise error

    http = _http(post_answer=boom)
    with pytest.raises(type(error)):
        ui_login(http, HOST, "admin", PW)
    assert http.logouts() == []


def test_the_cleanup_logout_is_bounded_and_follows_no_redirect():
    """Review N1: after a dead connection the error must not wait minutes."""
    from vcfcf_common.ui_login import _LOGOUT_TIMEOUT_S

    http = _http(ops_session=opaque_ops_session(), global_data=lambda host: FakeResp(302, ""))
    seen = []
    real_get = http.get

    def spy(url, params=None, allow_redirects=True, **kw):
        seen.append((dict(params or {}), allow_redirects, dict(kw)))
        return real_get(url, params=params, allow_redirects=allow_redirects, **kw)

    http.get = spy
    with pytest.raises(UILoginError):
        ui_login(http, HOST, "admin", PW)
    assert seen[-1] == ({"mainAction": "logout"}, False, {"timeout": _LOGOUT_TIMEOUT_S})
    assert 0 < _LOGOUT_TIMEOUT_S <= 30


def test_a_logout_that_times_out_is_reported_as_left_open():
    def slow():
        raise requests.exceptions.ReadTimeout("no answer")

    http = _http(ops_session=opaque_ops_session(), global_data=lambda host: FakeResp(302, ""),
                 logout_answer=slow)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, HOST, "admin", PW)
    assert NOT_LOGGED_OUT in str(ei.value)
