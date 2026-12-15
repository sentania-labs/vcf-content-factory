"""Issue #318: the shared /ui/ login honours a profile's non-Local auth source.

The HTTP layer is faked from the answers recorded in
knowledge/context/wire-formats/auth_source_wire_formats.md §"Non-local UI
login (measured 2026-12-14)" (tests/ui_login_fakes.py). Placeholder
credentials only.
"""
from __future__ import annotations

import pytest

from ui_login_fakes import (DUMMY_CSRF, SOURCES_8_18, SOURCES_9_0, SOURCES_9_1,
                            FakeUIHttp)
from vcfcf_common.ui_login import (UILoginError, is_local_source,
                                   suite_auth_source, ui_login)

H818, H902, H911 = "ops-818.example", "ops-902.example", "ops-911.example"
PW = "pw-318-placeholder-never-printed"
UPN = "svc-ops@int.example.net"

_LEGACY_LOCAL_FORM = {
    "mainAction": "login", "userName": "admin", "password": PW,
    "authSourceId": "localItem", "authSourceName": "Local Account",
    "authSourceType": "", "forceLogin": "false", "timezone": "0",
    "languageCode": "us",
}


def _http(**kw):
    return FakeUIHttp({H818: SOURCES_8_18, H902: SOURCES_9_0, H911: SOURCES_9_1}, **kw)


def _id(sources):
    return next(e["id"] for e in sources if e["name"] == "ad")


# ---------------------------------------------------------------------------
# Local: unchanged, no lookup
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("source", [None, "", "Local", " LOCAL ", "local", "localItem"])
def test_local_profile_sends_localitem_with_no_lookup(source):
    http = _http()
    assert ui_login(http, H902, "admin", PW, source) == DUMMY_CSRF
    assert http.lookups() == []
    assert [c[3] for c in http.logins()] == [_LEGACY_LOCAL_FORM]
    # Seed, POST, index: the three steps as before.
    assert [(c[0], c[2]) for c in http.calls] == [
        ("GET", "/ui/login.action"), ("POST", "/ui/login.action"),
        ("GET", "/ui/index.action")]


def test_local_refusal_names_the_local_source_not_netbios():
    http = _http()
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, "nobody", PW, "Local")
    msg = str(ei.value)
    assert msg == (f"UI login on {H902} as 'nobody' refused: credentials refused for "
                   f"source 'Local' (the local account). Check the profile's USER "
                   f"and PASSWORD.")
    assert ei.value.posted and PW not in msg


# ---------------------------------------------------------------------------
# Non-local: lookup, then POST the source's id
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("host, sources", [(H818, SOURCES_8_18), (H902, SOURCES_9_0),
                                           (H911, SOURCES_9_1)])
def test_ad_resolves_to_the_uuid_and_posts_it(host, sources):
    http = _http()
    assert ui_login(http, host, UPN, PW, "ad") == DUMMY_CSRF
    # The lookup runs in the same session, right after the ?vcf=1 seed.
    assert http.calls[0][3] == {"vcf": "1"}
    assert http.calls[1][3] == {"mainAction": "getAuthSources"}
    (form,) = [c[3] for c in http.logins()]
    assert form["authSourceId"] == _id(sources)
    assert form["authSourceName"] == "ad"
    assert form["authSourceType"] == "ACTIVE_DIRECTORY"
    assert form["userName"] == UPN  # unchanged


def test_case_insensitive_match():
    http = _http()
    ui_login(http, H902, UPN, PW, "AD")
    (form,) = [c[3] for c in http.logins()]
    assert form["authSourceId"] == _id(SOURCES_9_0)
    assert form["authSourceName"] == "ad"


def test_exact_match_wins_over_a_case_variant():
    sources = [{"id": "localItem", "name": "Local Account", "type": None},
               {"id": "id-upper", "name": "AD", "type": "ACTIVE_DIRECTORY"},
               {"id": "id-lower", "name": "ad", "type": "ACTIVE_DIRECTORY"}]
    http = FakeUIHttp({H902: sources})
    ui_login(http, H902, UPN, PW, "AD")
    assert http.logins()[0][3]["authSourceId"] == "id-upper"


@pytest.mark.parametrize("user", [UPN, "svc-ops", "int.example.net\\svc-ops"])
def test_user_forms_the_server_accepts_log_in(user):
    http = _http()
    ui_login(http, H911, user, PW, "ad")
    assert http.logins()[0][3]["userName"] == user


def test_not_found_names_the_available_sources_and_posts_nothing():
    http = _http()
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "corp-ldap")
    assert str(ei.value) == (
        f"auth source 'corp-ldap' not found on {H902}; available: 'Local Account', "
        f"'ad'. Set the profile's AUTH_SOURCE to one of these names. No credential "
        f"was sent.")
    assert not ei.value.posted
    assert http.logins() == []
    assert not any(c[0] == "GET" and c[2] == "/ui/index.action" for c in http.calls)


@pytest.mark.parametrize("sources, how", [
    ([{"id": "a", "name": "AD", "type": "ACTIVE_DIRECTORY"},
      {"id": "b", "name": "Ad", "type": "ACTIVE_DIRECTORY"}], "ignoring case"),
    ([{"id": "a", "name": "ad", "type": "ACTIVE_DIRECTORY"},
      {"id": "b", "name": "ad", "type": "OPEN_LDAP"}], "exactly"),
])
def test_ambiguous_match_posts_nothing(sources, how):
    sources = [{"id": "localItem", "name": "Local Account", "type": None}] + sources
    http = FakeUIHttp({H902: sources})
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    msg = str(ei.value)
    assert msg.startswith(f"auth source 'ad' not found on {H902}: 2 sources match it {how}")
    assert "available: 'Local Account'" in msg and "No credential was sent." in msg
    assert http.logins() == [] and not ei.value.posted


@pytest.mark.parametrize("stype", ["SSO_SAML", "VIDM", "VIDB"])
def test_redirect_flow_sources_are_refused_before_the_post(stype):
    sources = SOURCES_9_0 + [{"id": "sso-1", "name": "sso", "type": stype}]
    http = FakeUIHttp({H902: sources})
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "sso")
    assert str(ei.value) == (
        f"auth source 'sso' on {H902} is type {stype}, which logs in through a "
        f"browser redirect, not the /ui/ login form the factory uses; use a local "
        f"account or a directory source (Active Directory, LDAP, vCenter). No "
        f"credential was sent.")
    assert http.logins() == []


def test_question_mark_is_refused_for_source_with_the_netbios_hint():
    http = _http()
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, "INT\\svc-ops", PW, "ad")
    msg = str(ei.value)
    assert msg == (
        f"UI login on {H902} as 'INT\\\\svc-ops' refused: credentials or user form "
        f"refused for source 'ad' (the server gives one answer for both). A NETBIOS "
        f"DOMAIN\\user name is refused; user@domain (UPN) works.")
    assert ei.value.posted and ei.value.body == "?"
    assert PW not in msg


def test_unreadable_source_list_posts_nothing():
    http = FakeUIHttp({H902: None})
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    assert "could not read the auth sources on" in str(ei.value)
    assert http.logins() == [] and not ei.value.posted


def test_ids_are_not_reused_across_hosts():
    http = _http()
    for host in (H818, H902, H911, H902):
        ui_login(http, host, UPN, PW, "ad")
    assert [c[1] for c in http.lookups()] == [H818, H902, H911, H902]
    assert [(c[1], c[3]["authSourceId"]) for c in http.logins()] == [
        (H818, _id(SOURCES_8_18)), (H902, _id(SOURCES_9_0)),
        (H911, _id(SOURCES_9_1)), (H902, _id(SOURCES_9_0))]


def test_no_failure_message_carries_the_password():
    msgs = []
    for source, user in (("corp", UPN), ("ad", "INT\\x"), ("Local", "nobody")):
        try:
            ui_login(_http(), H902, user, PW, source)
        except UILoginError as e:
            msgs.append(str(e))
    assert len(msgs) == 3 and not any(PW in m for m in msgs)


def test_suite_source_helpers():
    assert [suite_auth_source(s) for s in (None, "", "Local", " LOCAL ", "localItem",
                                           "ad", " ad ", "AD")] == \
        ["Local", "Local", "Local", "Local", "Local", "ad", "ad", "AD"]
    assert is_local_source(" local ") and not is_local_source("ad")


# ---------------------------------------------------------------------------
# Every caller goes through the shared login
# ---------------------------------------------------------------------------

def test_dashboard_ui_client_from_env_resolves_a_non_local_source(monkeypatch):
    """VCFOpsUIClient.from_env used to send the source NAME as authSourceId
    with name 'Local Account' (shape F4, refused on every version)."""
    import os
    from vcfcf_common import _env
    from vcfcf_dashboards import ui_client
    monkeypatch.setattr(_env, "_LOADED", True)
    for key in [k for k in os.environ if k.startswith("VCFOPS_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("VCFOPS_DEVEL_AD_HOST", H902)
    monkeypatch.setenv("VCFOPS_DEVEL_AD_USER", UPN)
    monkeypatch.setenv("VCFOPS_DEVEL_AD_PASSWORD", PW)
    monkeypatch.setenv("VCFOPS_DEVEL_AD_AUTH_SOURCE", "ad")
    http = _http()
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    c = ui_client.VCFOpsUIClient.from_env("devel_ad")
    c.login()
    assert c._csrf_token == DUMMY_CSRF
    assert http.logins()[0][3]["authSourceId"] == _id(SOURCES_9_0)


def test_dashboard_ui_client_wraps_a_refusal_in_uiclienterror(monkeypatch):
    from vcfcf_dashboards import ui_client
    http = _http()
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    c = ui_client.VCFOpsUIClient(H902, UPN, PW, auth_source="corp")
    with pytest.raises(ui_client.UIClientError) as ei:
        c.login()
    assert "auth source 'corp' not found" in str(ei.value)
    assert http.logins() == []


def test_dashboard_ui_client_default_is_local(monkeypatch):
    from vcfcf_dashboards import ui_client
    http = _http()
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    ui_client.VCFOpsUIClient(H902, "admin", PW).login()
    assert http.lookups() == [] and http.logins()[0][3] == _LEGACY_LOCAL_FORM


def test_installer_session_resolves_its_source(monkeypatch):
    from vcfcf_common import client as common_client
    from vcfcf_managementpacks import installer
    http = _http()
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    ui = installer._UISession(H911, UPN, PW, verify_ssl=True, auth_source="ad")
    ui.login()
    assert ui._csrf == DUMMY_CSRF
    assert http.logins()[0][3]["authSourceId"] == _id(SOURCES_9_1)


def test_installer_session_default_is_the_legacy_local_form(monkeypatch):
    from vcfcf_common import client as common_client
    from vcfcf_managementpacks import installer
    http = _http()
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    installer._UISession(H902, "admin", PW).login()
    assert http.lookups() == [] and http.logins()[0][3] == _LEGACY_LOCAL_FORM


def test_installer_session_refusal_is_a_runtimeerror(monkeypatch):
    from vcfcf_common import client as common_client
    from vcfcf_managementpacks import installer
    monkeypatch.setattr(common_client, "new_session", lambda v: _http())
    with pytest.raises(RuntimeError, match="not found on"):
        installer._UISession(H902, UPN, PW, auth_source="corp").login()


def test_extractor_ui_client_uses_the_shared_local_login(monkeypatch):
    from vcfcf_common import client as common_client
    from vcfcf_extractor import extractor
    http = _http()
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    s, host, csrf = extractor._build_ui_client(H902, "admin", PW, True)
    assert (s, host, csrf) == (http, H902, DUMMY_CSRF)
    assert http.lookups() == [] and http.logins()[0][3] == _LEGACY_LOCAL_FORM


# ---------------------------------------------------------------------------
# Review 2026-12-14: redirects, echoed answers, lookup shapes, local display
# names, answer matching, transport failures, the extractor
# ---------------------------------------------------------------------------

from ui_login_fakes import FakeResp  # noqa: E402


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("source, user", [("Local", "admin"), ("ad", UPN)])
def test_redirected_login_post_is_not_followed(status, source, user):
    """B2: requests re-sends the body on 307/308; the POST must not follow."""
    http = _http(post_answer=lambda form: FakeResp(
        status, "", headers={"Location": "http://elsewhere.example/steal"}))
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, user, PW, source)
    assert len(http.posts()) == 1 and http.posts()[0][1] == H902
    assert ei.value.posted and ei.value.status == status
    msg = str(ei.value)
    assert f"the login POST was redirected (HTTP {status})" in msg
    assert "elsewhere" not in msg and PW not in msg


def test_index_step_is_a_get_without_body_or_credential():
    seen = []

    class _Rec(FakeUIHttp):
        def get(self, url, params=None, allow_redirects=True, **kw):
            seen.append((url, params, allow_redirects, sorted(kw)))
            return super().get(url, params=params, allow_redirects=allow_redirects, **kw)

    http = _Rec({H902: SOURCES_9_0})
    ui_login(http, H902, UPN, PW, "ad")
    index = [x for x in seen if x[0].endswith("/ui/index.action")]
    assert index == [(f"https://{H902}/ui/index.action", None, False, [])]
    assert all(PW not in repr(x) for x in seen)


@pytest.mark.parametrize("answer", [
    "<html><body>you sent password={pw}&userName=x</body></html>",
    "error: password={pw} rejected",
])
def test_an_echoed_answer_never_carries_the_password(monkeypatch, answer):
    """W1: a proxy page or answer that echoes the form."""
    http = _http(post_answer=lambda form: FakeResp(200, answer.format(pw=form["password"])))
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    assert PW not in str(ei.value) and PW not in (ei.value.body or "")
    if answer.startswith("<"):
        assert "an HTML page (" in str(ei.value) and "you sent" not in str(ei.value)
    else:
        assert ei.value.body.startswith("an unrecognised answer (")
    # And through the dashboards client, whose callers print .body.
    from vcfcf_dashboards import ui_client
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    with pytest.raises(ui_client.UIClientError) as ei2:
        ui_client.VCFOpsUIClient(H902, UPN, PW, auth_source="ad").login()
    assert PW not in str(ei2.value) and PW not in (ei2.value.body or "")


def test_redirected_lookup_is_not_followed():
    """W2: the id must come from this host."""
    evil = [{"id": "evil-id", "name": "ad", "type": "ACTIVE_DIRECTORY"}]

    def lookup(host):
        if host == H902:
            return FakeResp(302, "", headers={"Location": "https://evil.example/x"})
        return FakeResp(200, body=evil)

    http = _http(lookup_answer=lookup)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    assert "could not read the auth sources on" in str(ei.value)
    assert "HTTP 302" in str(ei.value)
    assert http.posts() == [] and not ei.value.posted


@pytest.mark.parametrize("answer", [
    FakeResp(500, "oops"),
    FakeResp(200, body={"sources": [{"id": "x", "name": "ad"}]}),
    FakeResp(200, body=[]),
    FakeResp(200, body=["ad"]),
    FakeResp(200, body=[{"id": None, "name": "ad", "type": "ACTIVE_DIRECTORY"}]),
    FakeResp(200, body=[{"id": "s1", "name": "ad", "type": "sso_saml"}]),
])
def test_lookup_shapes_stop_with_nothing_posted(answer):
    """W4: every unusable getAuthSources answer stops before the POST."""
    http = _http(lookup_answer=lambda host: answer)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    assert not ei.value.posted and http.posts() == []
    assert "No credential was sent" in str(ei.value) or "no credential was sent" in str(ei.value)


@pytest.mark.parametrize("name", ["Local Users", "Local Account", "local users"])
@pytest.mark.parametrize("sources", [SOURCES_8_18, SOURCES_9_0], ids=["8.18", "9.x"])
def test_local_display_names_are_local_on_both_versions(name, sources):
    """N1: the local entry's display name on either build is the local account."""
    http = FakeUIHttp({H902: sources})
    ui_login(http, H902, "admin", PW, name)
    assert http.lookups() == []
    assert [c[3] for c in http.logins()] == [_LEGACY_LOCAL_FORM]
    assert suite_auth_source(name) == "Local"


def test_a_name_resolving_to_localitem_posts_the_legacy_form():
    sources = [{"id": "localItem", "name": "Lokale Benutzer", "type": None}]
    http = FakeUIHttp({H902: sources})
    ui_login(http, H902, "admin", PW, "Lokale Benutzer")
    assert [c[3] for c in http.logins()] == [_LEGACY_LOCAL_FORM]


@pytest.mark.parametrize("answer, expect", [
    ("forceLogin", "the factory does not force a login"),
    ("concurrentSessionDetected;", "another session for this user is active"),
    ("role.", "holds no VCF Operations role"),
    ("<html><!-- SessionResolve_Page --></html>", "session-resolve page"),
    ("<html><!-- Index_Page --></html>", "its index page"),
    ("<html>a page that mentions role and locked</html>", "an HTML page ("),
])
def test_answers_are_matched_by_content(answer, expect):
    """N2: the page JS matches answers by content; HTML only by its markers."""
    http = _http(post_answer=lambda form: FakeResp(200, answer))
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    assert expect in str(ei.value)


def test_transport_failure_after_the_post_says_so():
    """N3: a dropped connection on the POST is not 'cannot connect'."""
    import requests

    def boom(form):
        raise requests.exceptions.ConnectionError("reset by peer")

    http = _http(post_answer=boom)
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW, "ad")
    msg = str(ei.value)
    assert ei.value.posted
    assert "failed during the /ui/ login, after the login form was sent" in msg
    assert "may have received the credential" in msg and PW not in msg


def test_installer_connect_failure_before_the_post_says_nothing_was_sent(monkeypatch):
    import requests
    from vcfcf_common import client as common_client
    from vcfcf_managementpacks import installer

    class _Down(FakeUIHttp):
        def get(self, *a, **k):
            raise requests.exceptions.ConnectionError("refused")

    monkeypatch.setattr(common_client, "new_session", lambda v: _Down({}))
    with pytest.raises(RuntimeError, match=r"no credential was sent"):
        installer._UISession(H902, "admin", PW).login()


# --- W3: the extractor passes the run's source to both of its clients -------

def _extractor_args(**kw):
    import argparse
    base = dict(profile="devel", host=None, user=None, password=None,
                no_verify_ssl=False, auth_source=None)
    base.update(kw)
    return argparse.Namespace(**base)


def _extractor_env(monkeypatch, source="ad"):
    import os
    from vcfcf_common import _env
    monkeypatch.setattr(_env, "_LOADED", True)
    for key in [k for k in os.environ if k.startswith("VCFOPS_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("VCFOPS_DEVEL_HOST", H902)
    monkeypatch.setenv("VCFOPS_DEVEL_USER", UPN)
    monkeypatch.setenv("VCFOPS_DEVEL_PASSWORD", PW)
    if source is not None:
        monkeypatch.setenv("VCFOPS_DEVEL_AUTH_SOURCE", source)


@pytest.mark.parametrize("kw, want", [
    ({}, "ad"),
    ({"user": "other@int.example.net"}, "ad"),
    ({"host": "ops-other.example", "user": "admin"}, "Local"),
    ({"user": "admin", "auth_source": "Local"}, "Local"),
])
def test_extractor_credentials_carry_the_auth_source(monkeypatch, capsys, kw, want):
    from vcfcf_extractor import cli as xcli
    _extractor_env(monkeypatch)
    *_, source = xcli._resolve_credentials(_extractor_args(**kw))
    assert source == want
    assert PW not in capsys.readouterr().out


def test_extractor_unset_source_is_local_and_silent(monkeypatch, capsys):
    from vcfcf_extractor import cli as xcli
    _extractor_env(monkeypatch, source=None)
    *_, source = xcli._resolve_credentials(_extractor_args())
    assert source == "Local" and "Auth source" not in capsys.readouterr().out


def test_extractor_clients_get_the_source(monkeypatch):
    from vcfcf_common import client as common_client
    from vcfcf_extractor import extractor
    http = _http()
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    extractor._build_ui_client(H902, UPN, PW, True, "ad")
    assert http.logins()[0][3]["authSourceId"] == _id(SOURCES_9_0)
    c = extractor._build_sm_client(H902, UPN, PW, True, "ad")
    assert c._auth_source == "ad"
    assert extractor._build_sm_client(H902, "admin", PW, True, " LOCAL ")._auth_source == "Local"


def test_extractor_list_dashboards_passes_the_source(monkeypatch):
    from vcfcf_extractor import extractor
    seen = []

    def fake_build(host, user, password, verify_ssl, auth_source="Local"):
        seen.append(auth_source)
        raise RuntimeError("stop")

    monkeypatch.setattr(extractor, "_build_ui_client", fake_build)
    assert extractor.list_dashboards(host=H902, user=UPN, password=PW, verify_ssl=True,
                                     auth_source="ad") == 1
    assert seen == ["ad"]


# ---------------------------------------------------------------------------
# Codex P2 on PR #390: every Suite API client built after the login uses the
# source the login authenticated as, not the profile string
# ---------------------------------------------------------------------------

from vcfcf_common.ui_login import login, lookup_suite_source  # noqa: E402

#: A localized local entry (the name is outside LOCAL_SPELLINGS, so only the
#: lookup knows it is the local account).
SOURCES_LOCALIZED = [
    {"id": "localItem", "name": "Lokale Benutzer", "type": None},
    {"id": "4d4d7264-0000-4000-8000-0000000000de", "name": "ad",
     "type": "ACTIVE_DIRECTORY"},
]


@pytest.mark.parametrize("source, sources, want_local, want_suite", [
    ("Lokale Benutzer", SOURCES_LOCALIZED, True, "Local"),
    ("lokale benutzer", SOURCES_LOCALIZED, True, "Local"),
    ("Local Users", SOURCES_8_18, True, "Local"),
    ("AD", SOURCES_9_0, False, "ad"),
    ("ad", SOURCES_9_0, False, "ad"),
])
def test_login_result_names_the_source_that_authenticated(source, sources, want_local,
                                                          want_suite):
    http = FakeUIHttp({H902: sources})
    result = login(http, H902, "admin" if want_local else UPN, PW, source)
    assert (result.local, result.suite_source) == (want_local, want_suite)
    assert result.csrf_token == DUMMY_CSRF
    # The lookup-only form (a Suite API client built without a login) agrees
    # and posts nothing.
    http2 = FakeUIHttp({H902: sources})
    assert lookup_suite_source(http2, H902, source) == want_suite
    assert http2.posts() == []


def test_dashboard_ui_client_exposes_the_authenticated_source(monkeypatch):
    from vcfcf_dashboards import ui_client
    http = FakeUIHttp({H902: SOURCES_LOCALIZED})
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    c = ui_client.VCFOpsUIClient(H902, "admin", PW, auth_source="Lokale Benutzer")
    assert c.suite_source is None
    c.login()
    assert c.suite_source == "Local"
    assert http.logins()[0][3] == _LEGACY_LOCAL_FORM


def _record_suite_clients(monkeypatch):
    from vcfcf_common import client as common_client
    built = []

    class _Client:
        def __init__(self, **kw):
            built.append(kw["auth_source"])

    monkeypatch.setattr(common_client, "VCFOpsClient", _Client)
    return built


@pytest.mark.parametrize("profile_source, sources, want", [
    ("Lokale Benutzer", SOURCES_LOCALIZED, "Local"),
    ("AD", SOURCES_9_0, "ad"),
])
def test_post_install_dashboards_suite_uses_the_login_result(monkeypatch, profile_source,
                                                             sources, want):
    from vcfcf_dashboards import ui_client
    from vcfcf_managementpacks import post_install
    http = FakeUIHttp({H902: sources}, local_users=("admin", UPN))
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    built = _record_suite_clients(monkeypatch)
    monkeypatch.setattr(post_install, "read_pak_dashboards",
                        lambda p, warn=None: [__import__("types").SimpleNamespace(id="d1", name="D1")])
    monkeypatch.setattr(post_install, "read_pak_bindings", lambda p, d, warn=None: [])

    def check(ui, dashboards, *, adapter_kinds, **kw):
        adapter_kinds()
        return [], []

    monkeypatch.setattr(post_install, "check_pak_dashboards", check)
    post_install.report_pak_dashboards("x.pak", host=H902, user=UPN, password=PW,
                                       verify_ssl=True, auth_source=profile_source)
    assert built == [want]


@pytest.mark.parametrize("profile_source, sources, want", [
    ("Lokale Benutzer", SOURCES_LOCALIZED, "Local"),
    ("AD", SOURCES_9_0, "ad"),
])
def test_post_install_content_suite_uses_the_login_result(monkeypatch, profile_source,
                                                          sources, want):
    import types
    from vcfcf_dashboards import ui_client
    from vcfcf_managementpacks import post_install_content as pic
    http = FakeUIHttp({H902: sources}, local_users=("admin", UPN))
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    built = _record_suite_clients(monkeypatch)
    inv = types.SimpleNamespace(views=["v"], reports=[], symptoms=[], alerts=[])
    monkeypatch.setattr(pic._pak_content, "read_pak_content_inventory", lambda p: inv)
    monkeypatch.setattr(pic, "check_installed_content", lambda *a, **k: 0)
    pic.report_pak_content("x.pak", host=H902, user=UPN, password=PW, verify_ssl=True,
                           auth_source=profile_source)
    assert built == [want]
    assert len(http.logins()) == 1


@pytest.mark.parametrize("profile_source, sources, want", [
    ("Lokale Benutzer", SOURCES_LOCALIZED, "Local"),
    ("AD", SOURCES_9_0, "ad"),
    ("Local", SOURCES_9_0, "Local"),
])
def test_extractor_suite_client_resolves_like_the_login(monkeypatch, profile_source,
                                                        sources, want):
    from vcfcf_common import client as common_client
    from vcfcf_extractor import extractor
    http = FakeUIHttp({H902: sources})
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    c = extractor._build_sm_client(H902, UPN, PW, True, profile_source)
    assert c._auth_source == want
    assert http.posts() == []
    if profile_source == "Local":
        assert http.calls == []  # a local spelling needs no request


def test_dashboards_session_user_uses_the_login_result(monkeypatch):
    """delete-dashboard reads /api/auth/currentuser after its UI login; that
    Suite API client takes the login's source, not the profile string."""
    import os
    from vcfcf_common import _env
    from vcfcf_dashboards import cli as dcli
    monkeypatch.setattr(_env, "_LOADED", True)
    for key in [k for k in os.environ if k.startswith("VCFOPS_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("VCFOPS_DEVEL_HOST", H902)
    monkeypatch.setenv("VCFOPS_DEVEL_USER", "admin")
    monkeypatch.setenv("VCFOPS_DEVEL_PASSWORD", PW)
    monkeypatch.setenv("VCFOPS_DEVEL_AUTH_SOURCE", "Lokale Benutzer")
    built = []

    class _Client:
        def __init__(self, **kw):
            built.append(kw["auth_source"])

    monkeypatch.setattr(dcli, "VCFOpsClient", _Client)
    monkeypatch.setattr(dcli, "get_current_user", lambda c: {"username": "admin"})
    assert dcli._session_user("devel", "devel", "Local") == "admin"
    assert built == ["Local"]



# ---------------------------------------------------------------------------
# Template review follow-up: no unmatched answer text reaches any output, so
# an encoded or partial echo of the form cannot leak the password
# ---------------------------------------------------------------------------

from urllib.parse import quote, quote_plus  # noqa: E402

PW_SPECIAL = "S3c$t!pw@1 x&y=z"
_ECHOES = {
    "literal": lambda form: f"bad request: password={form['password']}",
    "quote_plus": lambda form: f"bad request: password={quote_plus(form['password'])}",
    "quote": lambda form: f"bad request: password={quote(form['password'], safe='')}",
    # The urlencoded form body cut mid-value, as a proxy error might echo it.
    "partial": lambda form: ("error near: userName=u&password="
                             + quote_plus(form["password"])[:9]),
    "html": lambda form: f"<html><pre>password={quote_plus(form['password'])}</pre></html>",
}


def _forms_of(pw):
    return {pw, quote_plus(pw), quote(pw, safe=""), quote_plus(pw)[:9], pw[:9]}


def _assert_clean(text, pw=PW_SPECIAL):
    for leaked in _forms_of(pw):
        assert leaked not in (text or ""), leaked


@pytest.mark.parametrize("kind", sorted(_ECHOES))
def test_echoed_password_in_any_form_never_leaks(kind, monkeypatch, capsys):
    http = _http(post_answer=lambda form: FakeResp(200, _ECHOES[kind](form)))
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW_SPECIAL, "ad")
    for t in (str(ei.value), ei.value.body, repr(ei.value), repr(ei.value.args)):
        _assert_clean(t)
    want = "an HTML page (" if kind == "html" else "an unrecognised answer ("
    assert ei.value.body.startswith(want) and want in str(ei.value)
    # Through the dashboards client.
    from vcfcf_dashboards import ui_client
    monkeypatch.setattr(ui_client, "new_session", lambda v: http)
    with pytest.raises(ui_client.UIClientError) as e2:
        ui_client.VCFOpsUIClient(H902, UPN, PW_SPECIAL, auth_source="ad").login()
    for t in (str(e2.value), e2.value.body, repr(e2.value)):
        _assert_clean(t)
    # Through the installer's wrapper, which prints and exits.
    from vcfcf_common import client as common_client
    from vcfcf_managementpacks import installer
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    with pytest.raises(RuntimeError) as e3:
        installer._UISession(H902, UPN, PW_SPECIAL, auth_source="ad").login()
    _assert_clean(str(e3.value))
    with pytest.raises(SystemExit):
        installer._abort(str(e3.value))
    out = capsys.readouterr()
    _assert_clean(out.out + out.err)


@pytest.mark.parametrize("kind", sorted(_ECHOES))
def test_extractor_login_failure_never_leaks(kind, monkeypatch, capsys):
    from vcfcf_common import client as common_client
    from vcfcf_extractor import extractor
    http = _http(post_answer=lambda form: FakeResp(200, _ECHOES[kind](form)))
    monkeypatch.setattr(common_client, "new_session", lambda v: http)
    assert extractor.list_dashboards(host=H902, user=UPN, password=PW_SPECIAL,
                                     verify_ssl=True, auth_source="ad") == 1
    out = capsys.readouterr()
    _assert_clean(out.out + out.err)


def test_a_keyword_answer_names_only_the_keyword():
    http = _http(post_answer=lambda form: FakeResp(
        200, f"role password={quote_plus(form['password'])}"))
    with pytest.raises(UILoginError) as ei:
        ui_login(http, H902, UPN, PW_SPECIAL, "ad")
    assert ei.value.body == "role" and "(answer 'role')" in str(ei.value)
    _assert_clean(str(ei.value))
