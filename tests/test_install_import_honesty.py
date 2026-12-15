"""Import-result honesty in the installers and the factory sync (2026-12-14).

Spec: knowledge/context/investigations/2026-12-14-devel-8-18-import-shortfall-expired-license.md
section 6. On Aria Operations 8.18.7 with an expired license, super metric,
view and report imports landed nothing while the task reported FINISHED, and
both installers printed OK from the count they sent. These tests pin:

- OK only when the result's own ``imported`` equals its ``total`` (or, with
  no total, the count sent); never from the count sent alone;
- a per-type state other than FINISHED is an error;
- SUPER_METRICS, VIEW_DEFINITIONS and REPORT_DEFINITIONS shortfalls are
  errors (exit 2) and end the run on ``ERROR: <type> were not imported``;
- the 8.x expired-license preflight refuses before import, and a 404 (9.x)
  or any unclear answer never blocks;
- the uninstall closing line never says everything was already absent when
  something was removed;
- install.ps1 prints the same text as install.py for every case.

The envelopes below are the measured ones (devel_8_18 2026-12-14, 8.18.7
with an expired evaluation license; the 9.0.2 controls the same day).
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import types
from pathlib import Path

import pytest

from ps_runner import ps_exe, run_ps_file  # noqa: F401  (ps_exe is a fixture)
from vcfcf_dashboards import client as dash_client
from vcfcf_dashboards.client import (
    expired_license_check,
    format_epoch_ms,
    import_count_findings,
    import_shortfall_message,
    import_type_verdict,
    license_refusal_message,
)

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = REPO / "src" / "vcfcf_packaging" / "templates"
PS_HARNESS = Path(__file__).parent / "fixtures" / "install_ps1_import_honesty_harness.ps1"

needs_pwsh = pytest.mark.usefixtures("ps_exe")


@pytest.fixture(scope="module")
def install_mod():
    spec = importlib.util.spec_from_file_location("_install_template_honesty", TEMPLATES / "install.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_honesty"] = mod
    spec.loader.exec_module(mod)
    return mod


def _env(ct, total, imported, skipped, failed, state):
    return {"state": "FINISHED", "errorCode": "NONE", "errorMessages": [],
            "operationSummaries": [{"contentType": ct, "total": total, "imported": imported,
                                    "skipped": skipped, "failed": failed, "state": state}]}


# Measured on 8.18.7 (expired license), section 3 of the investigation.
M818_SM = _env("SUPER_METRICS", 1, 0, 0, 0, "FINISHED")
M818_SM16 = _env("SUPER_METRICS", 16, 0, 0, 0, "FINISHED")
M818_VIEW = _env("VIEW_DEFINITIONS", 1, 0, 1, 0, "FAILED")
M818_VIEW11 = _env("VIEW_DEFINITIONS", 11, 0, 11, 0, "FAILED")
M818_REPORT = _env("REPORT_DEFINITIONS", 1, 0, 1, 0, "FAILED")
# Measured on 9.0.2 (healthy controls).
C902_SM = _env("SUPER_METRICS", 1, 1, 0, 0, "FINISHED")
C902_VIEW = _env("VIEW_DEFINITIONS", 1, 1, 0, 0, "FINISHED")
C902_REPORT = _env("REPORT_DEFINITIONS", 1, 1, 0, 0, "FINISHED")

#: GET /api/deployment/licenses on devel_8_18 (license key omitted there too).
M818_LICENSES = {"solutionLicenses": [{
    "productName": "vRealize Operations Manager Evaluation",
    "expirationDate": 1797262879987,
    "capacity": "unlimited Virtual Machines",
    "edition": "ENTERPRISE",
    "licenseType": "EVALUATION",
    "statuses": ["License expired on Mon Dec 14 09:41:19 CST 2026"]}]}
NOW = 1797300000000  # after the measured expiry


def _dash_and_view(view_env, dash=(1, 1, 0, 0, "FINISHED")):
    """The dashboards import carries the views; one envelope, two types."""
    t, i, s, f, st = dash
    env = dict(view_env)
    env["operationSummaries"] = [
        {"contentType": "DASHBOARDS", "total": t, "imported": i, "skipped": s, "failed": f, "state": st},
        *view_env["operationSummaries"]]
    return env


# --- factory: findings and verdicts ------------------------------------------

class TestFactoryVerdicts:
    @pytest.mark.parametrize("env,ct", [(M818_SM, "SUPER_METRICS"), (M818_SM16, "SUPER_METRICS"),
                                        (M818_VIEW, "VIEW_DEFINITIONS"),
                                        (M818_VIEW11, "VIEW_DEFINITIONS"),
                                        (M818_REPORT, "REPORT_DEFINITIONS")])
    def test_measured_818_envelopes_are_errors(self, env, ct):
        findings = import_count_findings(env)
        assert [(s, c) for s, c, _m in findings] == [("error", ct)]
        verdict, imported, msg = import_type_verdict(env, ct, env["operationSummaries"][0]["total"])
        assert verdict == "error" and imported is None
        assert msg == findings[0][2]
        assert "license had expired (inferred, not proven)" in msg

    def test_818_sm_counts_nothing(self):
        """0+0+0 short of total 1: the shortfall rule, now error severity."""
        msg = import_count_findings(M818_SM)[0][2]
        assert msg.startswith("SUPER_METRICS: the import accounted for 0 of 1 "
                              "(imported=0 skipped=0 failed=0)")

    def test_a_skip_under_force_is_not_imported(self):
        """Counters add up to total but imported is short: under force=true
        every measured healthy import counted every object as imported."""
        msg = import_count_findings(_env("SUPER_METRICS", 2, 1, 1, 0, "FINISHED"))[0][2]
        assert msg.startswith("SUPER_METRICS: the import imported 1 of 2 (skipped=1 failed=0), "
                              "and the task still reported FINISHED. Under force=true")

    def test_818_view_state_failed(self):
        msg = import_count_findings(M818_VIEW)[0][2]
        assert msg.startswith("VIEW_DEFINITIONS: the import result gives this content type the "
                              "state FAILED, not FINISHED (imported=0 skipped=1 failed=0 of total 1), "
                              "while the task reported FINISHED.")

    @pytest.mark.parametrize("env,ct", [(C902_SM, "SUPER_METRICS"), (C902_VIEW, "VIEW_DEFINITIONS"),
                                        (C902_REPORT, "REPORT_DEFINITIONS")])
    def test_902_controls_are_ok(self, env, ct):
        assert import_count_findings(env) == []
        assert import_type_verdict(env, ct, 1) == ("ok", 1, "")

    def test_unmeasured_shapes_are_unconfirmed_not_errors(self):
        bare = {"state": "FINISHED"}
        no_total = {"state": "FINISHED", "operationSummaries": [
            {"contentType": "SUPER_METRICS", "imported": 1, "skipped": 0, "failed": 0}]}
        over = _env("SUPER_METRICS", 1, 2, 0, 0, "FINISHED")
        bad = _env("SUPER_METRICS", 1, "one", 0, 0, "FINISHED")
        empty = _env("SUPER_METRICS", 0, 0, 0, 0, "FINISHED")
        assert import_type_verdict(bare, "SUPER_METRICS", 1)[0] == "unconfirmed"
        assert import_type_verdict(no_total, "SUPER_METRICS", 1) == ("ok", 1, "")
        assert import_type_verdict(no_total, "SUPER_METRICS", 2)[0] == "unconfirmed"
        assert import_type_verdict(over, "SUPER_METRICS", 1)[0] == "unconfirmed"
        assert import_type_verdict(bad, "SUPER_METRICS", 1)[0] == "unconfirmed"
        assert import_type_verdict(empty, "SUPER_METRICS", 1)[0] == "unconfirmed"

    def test_top_level_not_finished_is_an_error(self):
        env = dict(C902_SM, state="FAILED")
        assert import_type_verdict(env, "SUPER_METRICS", 1) == (
            "error", None, "SUPER_METRICS: the import task finished with the state FAILED, not FINISHED.")

    def test_a_state_word_never_echoes_odd_text(self):
        env = _env("SUPER_METRICS", 1, 1, 0, 0, "FAILED <script>")
        assert "an unrecognised value" in import_count_findings(env)[0][2]

    def test_dashboard_unknown_state_keeps_its_own_tail(self):
        env = _env("DASHBOARDS", 1, 1, 0, 0, "RUNNING")
        msg = import_count_findings(env)[0][2]
        assert msg.endswith("Check which dashboards exist on the instance.")
        assert "license" not in msg


# --- factory: the license check ---------------------------------------------

LICENSE_CASES = [
    (200, M818_LICENSES, (1, 1797262879987)),
    (404, None, None),                                   # 9.0.2 / 9.1.1
    (200, {"solutionLicenses": []}, None),
    (200, {"solutionLicenses": [M818_LICENSES["solutionLicenses"][0],
                                {"expirationDate": NOW + 10**9, "statuses": []}]}, None),  # one valid
    (200, {"solutionLicenses": [{"expirationDate": NOW - 1}]}, (1, NOW - 1)),  # no status text
    (200, {"solutionLicenses": [{"statuses": ["License is valid"]}]}, None),
    (200, {"solutionLicenses": [{"statuses": ["EXPIRED"]}]}, (1, None)),
    (200, {"solutionLicenses": [{"expirationDate": True}]}, None),
    (200, {"solutionLicenses": "x"}, None),
    (200, ["not", "an", "object"], None),
    (500, M818_LICENSES, None),
]


@pytest.mark.parametrize("status,body,want", LICENSE_CASES)
def test_expired_license_check(status, body, want, install_mod):
    assert expired_license_check(status, body, NOW) == want
    assert install_mod._expired_license_check(status, body, NOW) == want


def test_license_refusal_text(install_mod):
    want = ("refused before import: every license on this instance has expired (1 license(s), "
            "the latest expired on 2026-12-14 15:41 UTC; GET /api/deployment/licenses). After its "
            "license expired, an Aria Operations 8.18.7 instance silently dropped super metrics, "
            "views and report definitions from content imports while reporting them finished; "
            "the license as the cause is inferred, not proven. Nothing was imported (super "
            "metrics, views). Apply a valid license (Administration > Management > Licensing), "
            "then run the installer again.")
    assert license_refusal_message(1, 1797262879987, "super metrics, views",
                                   "run the installer again") == want
    assert install_mod._license_refusal_message(1, 1797262879987, "super metrics, views",
                                                "run the installer again") == want
    assert format_epoch_ms(None) == install_mod._format_epoch_ms(None) == "an unknown date"


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class TestFactoryHandlersRefuse:
    def _session(self, status, body):
        return types.SimpleNamespace(
            _request=lambda m, p: _Resp(status, body),
            import_supermetrics_bundle=lambda b: pytest.fail("nothing may be imported"))

    def test_supermetrics_refused_on_an_expired_instance(self, monkeypatch, tmp_path):
        from vcfcf_supermetrics import handler as sm_handler
        sm = types.SimpleNamespace(id="i", name="[VCF CF] SM", formula="1", description="",
                                   unit_id="", resource_kinds=[])
        monkeypatch.setattr(sm_handler, "load_file", lambda p: sm)
        result = sm_handler.SuperMetricsHandler().sync(
            [str(tmp_path / "s.yaml")], self._session(200, M818_LICENSES))
        assert [i.status for i in result.items] == ["failed"]
        assert result.items[0].message.startswith(
            "refused before import: every license on this instance has expired")
        assert result.items[0].message.endswith("then sync again.")

    def test_supermetrics_9x_404_imports(self, monkeypatch, tmp_path):
        from vcfcf_supermetrics import handler as sm_handler
        sm = types.SimpleNamespace(id="i", name="[VCF CF] SM", formula="1", description="",
                                   unit_id="", resource_kinds=[])
        monkeypatch.setattr(sm_handler, "load_file", lambda p: sm)
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(404, None),
                                        import_supermetrics_bundle=lambda b: C902_SM)
        result = sm_handler.SuperMetricsHandler().sync([str(tmp_path / "s.yaml")], session)
        assert [i.status for i in result.items] == ["ok"]

    def test_supermetrics_818_envelope_fails(self, monkeypatch, tmp_path):
        """No license answer at all (the check cannot run): the result
        check still fails the item."""
        from vcfcf_supermetrics import handler as sm_handler
        sm = types.SimpleNamespace(id="i", name="[VCF CF] SM", formula="1", description="",
                                   unit_id="", resource_kinds=[])
        monkeypatch.setattr(sm_handler, "load_file", lambda p: sm)
        session = types.SimpleNamespace(import_supermetrics_bundle=lambda b: M818_SM)
        result = sm_handler.SuperMetricsHandler().sync([str(tmp_path / "s.yaml")], session)
        assert [i.status for i in result.items] == ["failed"]
        assert result.items[0].message.startswith(
            "IMPORT SHORTFALL: SUPER_METRICS: the import accounted for 0 of 1")

    def _reports(self, monkeypatch, envelope, session):
        from vcfcf_reports import handler as rp_handler
        monkeypatch.setattr(rp_handler, "get_current_user", lambda s: {"id": "u1"})
        monkeypatch.setattr(rp_handler, "discover_marker_filename", lambda s: "1L.v1")
        monkeypatch.setattr(rp_handler, "build_import_zip", lambda *a, **k: b"zip")
        monkeypatch.setattr(rp_handler, "import_reports_zip", lambda s, b: envelope)
        rd = types.SimpleNamespace(name="[VCF CF] Report", features_used=lambda: [])
        return rp_handler.ReportsHandler().sync_loaded([rd], [], session)

    def test_reports_818_envelope_fails_and_902_is_ok(self, monkeypatch):
        bad = self._reports(monkeypatch, M818_REPORT, object())
        assert [i.status for i in bad.items] == ["failed"]
        assert "state FAILED" in bad.items[0].message
        good = self._reports(monkeypatch, C902_REPORT, object())
        assert [i.status for i in good.items] == ["ok"]

    def test_reports_refused_on_an_expired_instance(self, monkeypatch):
        from vcfcf_reports import handler as rp_handler
        monkeypatch.setattr(rp_handler, "import_reports_zip",
                            lambda s, b: pytest.fail("nothing may be imported"))
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(200, M818_LICENSES))
        rd = types.SimpleNamespace(name="[VCF CF] Report", features_used=lambda: [])
        result = rp_handler.ReportsHandler().sync_loaded([rd], [], session)
        assert [i.status for i in result.items] == ["failed"]
        assert "(report definitions)" in result.items[0].message

    def _views(self, monkeypatch, tmp_path, envelope, session):
        from vcfcf_dashboards import handler as dash_handler
        view = types.SimpleNamespace(name="[VCF CF] Stub View")
        monkeypatch.setattr(dash_handler, "load_view", lambda p: view)
        monkeypatch.setattr(dash_handler, "_sm_resolver_or_fail", lambda *a: (lambda n: None))
        monkeypatch.setattr(dash_handler, "get_current_user", lambda s: {"id": "u1"})
        monkeypatch.setattr(dash_handler, "discover_marker_filename", lambda s: "1L.v1")
        monkeypatch.setattr(dash_handler, "build_import_zip", lambda *a, **k: b"zip")
        monkeypatch.setattr(dash_handler, "import_content_zip", lambda *a, **k: envelope)
        return dash_handler.ViewsHandler().sync([str(tmp_path / "v.yaml")], session)

    def test_views_818_envelope_fails_and_902_is_ok(self, monkeypatch, tmp_path):
        bad = self._views(monkeypatch, tmp_path, M818_VIEW, object())
        assert [i.status for i in bad.items] == ["failed"]
        good = self._views(monkeypatch, tmp_path, C902_VIEW, object())
        assert [i.status for i in good.items] == ["ok"]

    def test_views_refused_on_an_expired_instance(self, monkeypatch, tmp_path):
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(200, M818_LICENSES))
        result = self._views(monkeypatch, tmp_path, None, session)
        assert [i.status for i in result.items] == ["failed"]
        assert "(views)" in result.items[0].message


# --- install.py ---------------------------------------------------------------

def _install_ctx(tmp_path, api_result):
    bundle_dir = tmp_path / "bundle"
    (bundle_dir / "content").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "content" / "dash.json").write_text(json.dumps(
        {"dashboards": [{"id": "id1", "name": "[VCF CF] D"}]}))
    (bundle_dir / "content" / "views.xml").write_text(
        '<Content><Views><ViewDef id="v1"><Title>[VCF CF] V</Title></ViewDef></Views></Content>')
    (bundle_dir / "content" / "sm.json").write_text(json.dumps({"i": {
        "name": "[VCF CF] SM", "formula": "1", "description": "", "unitId": "", "resourceKinds": []}}))
    (bundle_dir / "content" / "reports.xml").write_text('<Content><ReportDef id="r"/></Content>')

    class _Client:
        def import_content_zip(self, blob, label):
            return api_result

    return {"client": _Client(), "ui_client": None, "marker": "1L.v1",
            "owner_id": "00000000-0000-0000-0000-000000000001", "username": "admin",
            "args": types.SimpleNamespace(), "warnings": [], "advisories": [],
            "bundle_dir": bundle_dir,
            "manifest": {"content": {"dashboards": {"file": "content/dash.json"},
                                     "views": {"file": "content/views.xml"},
                                     "supermetrics": {"file": "content/sm.json"},
                                     "reports": {"file": "content/reports.xml"}}}}


INSTALL_CASES = [
    ("_install_supermetrics", "Install-Supermetrics", M818_SM, "error", None),
    ("_install_supermetrics", "Install-Supermetrics", C902_SM, "ok", "Imported 1 super metric(s)"),
    ("_install_dashboards", "Install-Dashboard", _dash_and_view(M818_VIEW), "error", "Imported 1 dashboard(s)"),
    ("_install_dashboards", "Install-Dashboard", _dash_and_view(C902_VIEW), "ok", "Imported 1 view(s)"),
    ("_install_reports", "Install-Reports", M818_REPORT, "error", None),
    ("_install_reports", "Install-Reports", C902_REPORT, "ok", "Imported 1 report definition(s)"),
    ("_install_supermetrics", "Install-Supermetrics", {"state": "FINISHED"}, "unconfirmed", None),
]


@pytest.mark.parametrize("py_fn,_ps_fn,env,want,ok_line", INSTALL_CASES)
def test_install_py_prints_ok_only_from_the_result(install_mod, tmp_path, capsys,
                                                   py_fn, _ps_fn, env, want, ok_line):
    ctx = _install_ctx(tmp_path, env)
    getattr(install_mod, py_fn)(ctx)
    out = capsys.readouterr().out
    oks = [ln for ln in out.splitlines() if ln.startswith("  OK  ")]
    if want == "error":
        assert len(ctx["warnings"]) == 1 and ctx["warnings"][0].startswith("IMPORT SHORTFALL: ")
        assert "  ERROR  " + ctx["warnings"][0] in out
        # Only the co-shipped type that did import gets an OK.
        assert oks == ([f"  OK  {ok_line}"] if ok_line else [])
    elif want == "ok":
        assert ctx["warnings"] == [] and ctx["advisories"] == []
        assert f"  OK  {ok_line}" in oks
    else:
        assert ctx["warnings"] == [] and oks == []
        assert ctx["advisories"] and ctx["advisories"][0].startswith("NOT CONFIRMED: ")


def test_install_py_lost_lines_for_the_strict_types(install_mod):
    for ct in ("SUPER_METRICS", "VIEW_DEFINITIONS", "REPORT_DEFINITIONS"):
        lines = install_mod._lost_import_lines([f"IMPORT SHORTFALL: {ct}: x"])
        assert lines == ["", f"ERROR: {ct} were not imported: the import result shows fewer "
                             "imported than it carried, although the task reported FINISHED "
                             "(see IMPORT SHORTFALL above). Waiting or refreshing will not "
                             "bring them back."]


class _LicClient:
    def __init__(self, status, body, exc=None):
        self.status, self.body, self.exc, self.calls = status, body, exc, 0

    def _req(self, method, path):
        assert (method, path) == ("GET", "/api/deployment/licenses")
        self.calls += 1
        if self.exc:
            raise self.exc
        return _Resp(self.status, self.body)


def _bundle(tmp_path, keys):
    d = tmp_path / "b"
    d.mkdir(exist_ok=True)
    content = {}
    for k in keys:
        (d / f"{k}.x").write_text("x")
        content[k] = {"file": f"{k}.x"}
    return {"dir": d, "name": "b", "manifest": {"content": content}}


class TestInstallPyLicensePreflight:
    def test_818_refuses_the_run(self, install_mod, tmp_path, capsys):
        c = _LicClient(200, M818_LICENSES)
        with pytest.raises(SystemExit) as exc:
            install_mod._preflight_license(c, [_bundle(tmp_path, ["supermetrics", "dashboards", "views"])])
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert err.startswith("ERROR: refused before import: every license on this instance has expired "
                              "(1 license(s), the latest expired on 2026-12-14 15:41 UTC;")
        assert "Nothing was imported (super metrics, views)." in err

    @pytest.mark.parametrize("client", [
        _LicClient(404, None),                                  # 9.0.2 / 9.1.1
        _LicClient(200, {"solutionLicenses": [{"statuses": ["License is valid"]}]}),
        _LicClient(200, ValueError("not json")),
        _LicClient(0, None, exc=ConnectionError("reset")),
    ])
    def test_unclear_never_blocks(self, install_mod, tmp_path, client):
        install_mod._preflight_license(client, [_bundle(tmp_path, ["supermetrics"])])
        assert client.calls == 1

    def test_no_gated_type_asks_nothing(self, install_mod, tmp_path):
        c = _LicClient(200, M818_LICENSES)
        install_mod._preflight_license(c, [_bundle(tmp_path, ["dashboards", "symptoms"])])
        assert c.calls == 0

    def test_runs_before_any_import(self):
        src = (TEMPLATES / "install.py").read_text(encoding="utf-8")
        body = src[src.index("def _run_install("):]
        assert body.index("_preflight_license(client, selected_bundles)") < body.index("_install_one_bundle(")
        ps = (TEMPLATES / "install.ps1").read_text(encoding="utf-8")
        body = ps[ps.index("function Invoke-Install {"):ps.index("function Invoke-Uninstall {")]
        assert body.index("Invoke-LicensePreflight -Bundles $SelectedBundles") < body.index("Invoke-InstallBundle")


@pytest.mark.parametrize("removed,not_found,want", [
    (0, 2, "Done. All targeted content was already absent (2 item(s) not found)."),
    (3, 1, "Done. Removed 3 item(s); 1 item(s) were already absent (not found)."),
])
def test_uninstall_absent_line(install_mod, removed, not_found, want):
    assert install_mod._uninstall_absent_line(removed, not_found) == want


def test_uninstall_counts_removals_across_bundles(install_mod, capsys):
    shared = []
    a, b = {"removed": shared}, {"removed": shared}
    install_mod._ok_removed(a, "Deleted: x")
    install_mod._ok_removed(b, "Deleted: y")
    bare = {}
    install_mod._ok_removed(bare, "Deleted: z")
    assert len(shared) == 2 and bare["removed"] == ["Deleted: z"]
    assert "  OK  Deleted: x" in capsys.readouterr().out


# --- install.ps1 parity ---------------------------------------------------------

VERDICT_CASES = [
    (M818_SM, "SUPER_METRICS", 1), (M818_SM16, "SUPER_METRICS", 16),
    (M818_VIEW, "VIEW_DEFINITIONS", 1), (M818_VIEW11, "VIEW_DEFINITIONS", 11),
    (M818_REPORT, "REPORT_DEFINITIONS", 1),
    (C902_SM, "SUPER_METRICS", 1), (C902_VIEW, "VIEW_DEFINITIONS", 1),
    (C902_REPORT, "REPORT_DEFINITIONS", 1),
    ({"state": "FINISHED"}, "DASHBOARDS", 1),
    ({"state": "FAILED"}, "SUPER_METRICS", 1),
    ({"state": "FINISHED", "operationSummaries": [
        {"contentType": "SUPER_METRICS", "imported": 2}]}, "SUPER_METRICS", 3),
    ({"state": "FINISHED", "operationSummaries": [
        {"contentType": "SUPER_METRICS", "imported": 1}]}, "SUPER_METRICS", 1),
    (_env("SUPER_METRICS", 1, 2, 0, 0, "FINISHED"), "SUPER_METRICS", 1),
    (_env("SUPER_METRICS", 0, 0, 0, 0, "FINISHED"), "SUPER_METRICS", 1),
    (_env("SUPER_METRICS", 1, "x", 0, 0, "FINISHED"), "SUPER_METRICS", 1),
    (_env("DASHBOARDS", 2, 1, 1, 0, "FINISHED"), "DASHBOARDS", 2),
    (_env("DASHBOARDS", 1, 1, 0, 0, "RUNNING"), "DASHBOARDS", 1),
    (_env("REPORTS", 1, 1, 0, 0, "weird state!"), "REPORTS", 1),
    (_env("SUPER_METRICS", 2, 1, 1, 0, "FINISHED"), "SUPER_METRICS", 2),
    (_env("VIEW_DEFINITIONS", 3, 2, 0, 1, "FINISHED"), "VIEW_DEFINITIONS", 3),
]


@needs_pwsh
def test_install_ps1_matches_install_py(tmp_path, install_mod):
    lost = [f"IMPORT SHORTFALL: {ct}: x" for ct in
            ("DASHBOARDS", "SUPER_METRICS", "VIEW_DEFINITIONS", "REPORT_DEFINITIONS")]
    epochs = [1797262879987, None, 0, 253402300799999]
    refusals = [{"count": 1, "latest": 1797262879987, "kinds": "super metrics, views",
                 "again": "run the installer again"},
                {"count": 2, "latest": None, "kinds": "report definitions",
                 "again": "run the installer again"}]
    preflights = [
        {"status": 200, "body": M818_LICENSES, "throw": False, "keys": ["supermetrics", "views"]},
        {"status": 200, "body": M818_LICENSES, "throw": False, "keys": ["reports"]},
        {"status": 404, "body": None, "throw": False, "keys": ["supermetrics"]},
        {"status": 200, "body": {"solutionLicenses": [{"statuses": ["ok"]}]}, "throw": False,
         "keys": ["views"]},
        {"status": 200, "body": None, "throw": True, "keys": ["supermetrics"]},
        {"status": 200, "body": M818_LICENSES, "throw": False, "keys": ["dashboards"]},
    ]
    absent = [[0, 2], [3, 1]]
    scenario = {
        "findings": [v[0] for v in VERDICT_CASES],
        "verdicts": [{"result": r, "ct": ct, "sent": n} for r, ct, n in VERDICT_CASES],
        "lost": lost,
        # An expired-at date in the past for every case: NOW is fixed.
        "licenses": [{"status": s, "body": b, "now": NOW} for s, b, _w in LICENSE_CASES],
        "epochs": epochs,
        "refusal_messages": refusals,
        "preflights": preflights,
        "installs": [{"fn": ps, "import_result": env} for _py, ps, env, _w, _ok in INSTALL_CASES],
        "absent": absent,
    }
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps(scenario), encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    results = json.loads(out.read_text(encoding="utf-8-sig"))
    by = {}
    for r in results:
        by.setdefault(r["kind"], []).append(r["result"])

    for (env, _ct, _n), got in zip(VERDICT_CASES, by["findings"]):
        assert (got or []) == [list(f) for f in install_mod._import_count_findings(env)], env
        assert (got or []) == [list(f) for f in import_count_findings(env)], env
    for (env, ct, n), got in zip(VERDICT_CASES, by["verdict"]):
        want = install_mod._import_type_verdict(env, ct, n)
        assert tuple(got) == want, (env, ct)
        assert want == import_type_verdict(env, ct, n)
    for line, got in zip(lost, by["lost"]):
        assert list(got) == install_mod._lost_import_lines([line])
    for (status, body, want), got in zip(LICENSE_CASES, by["license"]):
        assert (tuple(got) if got is not None else None) == want, (status, body)
    for ms, got in zip(epochs, by["epoch"]):
        assert got == install_mod._format_epoch_ms(ms)
    for r, got in zip(refusals, by["refusal_message"]):
        assert got == install_mod._license_refusal_message(r["count"], r["latest"], r["kinds"], r["again"])
    for idx, (case, got) in enumerate(zip(preflights, by["preflight"])):
        (tmp_path / f"p{idx}").mkdir()
        bundle = _bundle(tmp_path / f"p{idx}", case["keys"])
        client = _LicClient(case["status"], case["body"],
                            exc=ConnectionError("reset") if case["throw"] else None)
        try:
            install_mod._preflight_license(client, [bundle])
            want_failed = None
        except SystemExit:
            want_failed = install_mod._license_refusal_message(
                *install_mod._expired_license_check(case["status"], case["body"], NOW),
                ", ".join(label for key, label in install_mod._LICENSE_GATED_KEYS
                          if key in case["keys"]),
                "run the installer again")
        assert got["failed"] == want_failed, case
        assert got["calls"] == client.calls, case
    for idx, ((py, _ps, env, _w, _ok), got) in enumerate(zip(INSTALL_CASES, by["install"])):
        ctx = _install_ctx(tmp_path / f"i{idx}", env)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            getattr(install_mod, py)(ctx)
        assert got["warnings"] == ctx["warnings"], py
        assert got["advisories"] == ctx["advisories"], py
        assert [ln for ln in got["lines"] if ln.strip()] == \
            [ln for ln in buf.getvalue().splitlines() if ln.strip()], py
    for (r, n), got in zip(absent, by["absent"]):
        assert got == install_mod._uninstall_absent_line(r, n)
    assert by["removed"] == [[1, 2]]


def test_shortfall_message_for_the_strict_types_is_not_a_warning():
    for ct in ("SUPER_METRICS", "VIEW_DEFINITIONS", "REPORT_DEFINITIONS"):
        msg = import_shortfall_message(ct, (2, 1, 0, 0))
        assert "warning, not a failure" not in msg and "has not been verified" not in msg
        assert msg.endswith(dash_client.EXPIRED_LICENSE_HINT)
