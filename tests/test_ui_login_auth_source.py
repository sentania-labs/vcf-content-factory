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
