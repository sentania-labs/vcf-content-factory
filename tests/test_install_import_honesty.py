"""Import-result honesty in the installers and the factory sync (2026-12-14).

Spec: knowledge/context/investigations/2026-12-14-devel-8-18-import-shortfall-expired-license.md
section 6, the framework review of 2026-12-14
(knowledge/context/reviews/framework/packaging-installer-import-honesty-auth-source-2026-12-14.md)
and the re-import measurement
(knowledge/context/investigations/2026-12-14-content-import-reimport-envelopes.md).
These tests pin:

- SUPER_METRICS, VIEW_DEFINITIONS and REPORT_DEFINITIONS are judged by one
  shape table (per implementation) against the number of objects the import
  carried, never the server's ``total``: healthy is state FINISHED, nothing
  skipped or failed, imported equal to sent; anything else is an error, but
  more imported than sent is only not confirmed;
- the 8.18.7 license hint only on its measured signatures, and only where
  the instance could be 8.x (the licenses endpoint did not answer 404);
- the super metric ghost-state retry on any skip, judged on the retry;
- the views count the installers write into configuration.json is the true
  one;
- the 8.x expired-license preflight refuses before import, takes "now" from
  the server's Date header, can be overridden (--ignore-expired-license,
  -IgnoreExpiredLicense, VCFOPS_IGNORE_EXPIRED_LICENSE=1), and a 404 or any
  unclear answer never blocks;
- an error verdict is an ERROR (exit 2) whose closing line says what was
  found; a NOT CONFIRMED line keeps the attention list from saying nothing
  failed; dashboards whose views were not imported are not a clean success;
- a symptom or alert DELETE that fails is a warning that fails the
  uninstall;
- install.ps1 prints the same text as install.py for every case.

The envelopes below are the measured ones (devel_8_18 2026-12-14, 8.18.7
with an expired evaluation license; the 9.0.2 and 9.1.1 healthy imports and
re-imports the same day). The license answers marked "constructed" are not
measured: no instance with a valid license answered this endpoint here.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import types
import zipfile
from pathlib import Path

import pytest

from ps_runner import ps_exe, run_ps_file  # noqa: F401  (ps_exe is a fixture)
from vcfcf_dashboards import client as dash_client
from vcfcf_dashboards.client import (
    expired_license_check,
    format_epoch_ms,
    http_date_ms,
    import_count_findings,
    import_type_verdict,
    license_override_message,
    license_refusal_message,
    strict_import_shape,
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


def _verbatim(line):
    return json.loads(line)


#: Re-import envelopes, verbatim from
#: investigations/2026-12-14-content-import-reimport-envelopes.md (one per
#: shape; the note has 27). (label, envelope, content type, objects sent).
REIMPORT = [
    ("902 sm first", _verbatim('{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301828486,"endTime":1797301828615,"errorCode":"NONE"}'), "SUPER_METRICS", 1),
    ("902 sm identical", _verbatim('{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301830605,"endTime":1797301830705,"errorCode":"NONE"}'), "SUPER_METRICS", 1),
    ("902 sm one existing one new", _verbatim('{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301834863,"endTime":1797301834945,"errorCode":"NONE"}'), "SUPER_METRICS", 2),
    ("911 sm reimport after delete", _verbatim('{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"SUPER_METRICS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301979784,"endTime":1797301979846,"errorCode":"NONE"}'), "SUPER_METRICS", 1),
    ("902 view changed", _verbatim('{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301843565,"endTime":1797301843755,"errorCode":"NONE"}'), "VIEW_DEFINITIONS", 1),
    # The installer zip said "views": 1 for two views: total 1, imported 2.
    ("911 view one existing one new, installer zip", _verbatim('{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301991020,"endTime":1797301991189,"errorCode":"NONE"}'), "VIEW_DEFINITIONS", 2),
    ("902 view two new, sync zip", _verbatim('{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"VIEW_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797302053990,"endTime":1797302054154,"errorCode":"NONE"}'), "VIEW_DEFINITIONS", 2),
    ("911 report identical", _verbatim('{"operationSummaries":[{"type":"import","imported":1,"skipped":0,"failed":0,"total":1,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348","type":"IMPORT","state":"FINISHED","startTime":1797301997292,"endTime":1797301997454,"errorCode":"NONE"}'), "REPORT_DEFINITIONS", 1),
    ("902 report one existing one new", _verbatim('{"operationSummaries":[{"type":"import","imported":2,"skipped":0,"failed":0,"total":2,"infoMessages":[],"errorMessages":[],"contentType":"REPORT_DEFINITIONS","state":"FINISHED"}],"errorMessages":[],"id":"29c1613f-3bbe-4aa0-8236-2c74db22c661","type":"IMPORT","state":"FINISHED","startTime":1797301857913,"endTime":1797301858036,"errorCode":"NONE"}'), "REPORT_DEFINITIONS", 2),
]

#: The same installer view zip losing two of three views: total 1 (the old
#: hard-coded count), imported 1. Constructed, not measured.
VIEW_ONE_OF_THREE = _env("VIEW_DEFINITIONS", 1, 1, 0, 0, "FINISHED")

#: GET /api/deployment/licenses on devel_8_18 (license key omitted there too).
M818_LICENSES = {"solutionLicenses": [{
    "productName": "vRealize Operations Manager Evaluation",
    "expirationDate": 1797262879987,
    "capacity": "unlimited Virtual Machines",
    "edition": "ENTERPRISE",
    "licenseType": "EVALUATION",
    "statuses": ["License expired on Mon Dec 14 09:41:19 CST 2026"]}]}
NOW = 1797300000000  # after the measured expiry
#: The server's Date header for NOW.
NOW_DATE = "Tue, 15 Dec 2026 02:00:00 GMT"
#: Constructed, not measured: a license that reads as valid (no instance
#: with a valid license answered this endpoint during this work).
VALID_LICENSES = {"solutionLicenses": [{"expirationDate": NOW + 10**9,
                                        "statuses": ["License is valid"]}]}


def _dash_and_view(view_env, dash=(1, 1, 0, 0, "FINISHED")):
    """The dashboards import carries the views; one envelope, two types."""
    t, i, s, f, st = dash
    env = dict(view_env)
    env["operationSummaries"] = [
        {"contentType": "DASHBOARDS", "total": t, "imported": i, "skipped": s, "failed": f, "state": st},
        *view_env["operationSummaries"]]
    return env


# --- factory: the shape table and verdicts -----------------------------------

class TestFactoryVerdicts:
    @pytest.mark.parametrize("env,ct", [(M818_SM, "SUPER_METRICS"), (M818_SM16, "SUPER_METRICS"),
                                        (M818_VIEW, "VIEW_DEFINITIONS"),
                                        (M818_VIEW11, "VIEW_DEFINITIONS"),
                                        (M818_REPORT, "REPORT_DEFINITIONS")])
    def test_measured_818_envelopes_are_errors(self, env, ct):
        n = env["operationSummaries"][0]["total"]
        findings = import_count_findings(env, None, True, {ct: n})
        assert [(s, c) for s, c, _m in findings] == [("error", ct)]
        verdict, imported, msg = import_type_verdict(env, ct, n)
        assert verdict == "error" and imported is None
        assert msg == findings[0][2]
        assert msg.endswith(dash_client.EXPIRED_LICENSE_HINT)
        # Known not to be 8.x (the licenses endpoint answered 404): no hint.
        neutral = import_type_verdict(env, ct, n, license_hint=False)[2]
        assert neutral.endswith(dash_client.NEUTRAL_IMPORT_TAIL) and "license" not in neutral

    def test_818_sm_counts_nothing(self):
        msg = import_type_verdict(M818_SM, "SUPER_METRICS", 1)[2]
        assert msg.startswith("SUPER_METRICS: the import imported 0 of the 1 sent "
                              "(skipped=0 failed=0), and the task still reported FINISHED.")

    def test_a_partial_skip_never_gets_the_license_hint(self):
        """W1: a skip of some, not all, is not a measured license signature."""
        env = _env("SUPER_METRICS", 2, 1, 1, 0, "FINISHED")
        verdict, _n, msg = import_type_verdict(env, "SUPER_METRICS", 2)
        assert verdict == "error"
        assert msg.startswith("SUPER_METRICS: the import imported 1 of the 2 sent (skipped=1 failed=0), "
                              "and the task still reported FINISHED. Under force=true")
        assert "license" not in msg

    @pytest.mark.parametrize("label,env,ct,sent", REIMPORT, ids=[r[0] for r in REIMPORT])
    def test_measured_healthy_imports_and_reimports_are_ok(self, label, env, ct, sent):
        assert import_count_findings(env, None, True, {ct: sent}) == []
        assert import_type_verdict(env, ct, sent) == ("ok", sent, "")

    def test_two_views_with_total_one_is_ok(self):
        """The measured installer-zip shape: total 1 (the old hard-coded
        views count), imported 2, two sent."""
        env = REIMPORT[5][1]
        assert import_type_verdict(env, "VIEW_DEFINITIONS", 2) == ("ok", 2, "")

    def test_one_of_three_views_with_total_one_is_an_error(self):
        verdict, _n, msg = import_type_verdict(VIEW_ONE_OF_THREE, "VIEW_DEFINITIONS", 3)
        assert verdict == "error"
        assert msg.startswith("VIEW_DEFINITIONS: the import imported 1 of the 3 sent "
                              "(skipped=0 failed=0; the result's total says 1)")
        assert import_count_findings(VIEW_ONE_OF_THREE, None, True, {"VIEW_DEFINITIONS": 3})[0][0] == "error"

    def test_unmeasured_shapes(self):
        bare = {"state": "FINISHED"}
        no_total = {"state": "FINISHED", "operationSummaries": [
            {"contentType": "SUPER_METRICS", "imported": 1, "skipped": 0, "failed": 0}]}
        over = _env("SUPER_METRICS", 1, 2, 0, 0, "FINISHED")
        bad = _env("SUPER_METRICS", 1, "one", 0, 0, "FINISHED")
        empty = _env("SUPER_METRICS", 0, 0, 0, 0, "FINISHED")
        assert import_type_verdict(bare, "SUPER_METRICS", 1)[0] == "unconfirmed"
        assert import_type_verdict(no_total, "SUPER_METRICS", 1) == ("ok", 1, "")
        assert import_type_verdict(no_total, "SUPER_METRICS", 2)[0] == "error"
        assert import_type_verdict(over, "SUPER_METRICS", 1)[0] == "unconfirmed"
        assert import_type_verdict(bad, "SUPER_METRICS", 1)[0] == "unconfirmed"
        assert import_type_verdict(empty, "SUPER_METRICS", 1)[0] == "error"

    def test_the_table_is_one_place(self):
        rows = dash_client.STRICT_IMPORT_SHAPES
        assert rows[0][:6] == ("*", "FINISHED", "sent", "0", "0", "ok")
        assert rows[-1][:7] == ("*", "*", "*", "*", "*", "error", "neutral")
        assert strict_import_shape("SUPER_METRICS", None, (3, 3, 0, 0)) == ("ok", "")
        assert strict_import_shape("VIEW_DEFINITIONS", "FAILED", (2, 0, 2, 0)) == ("error", "license")
        assert strict_import_shape("VIEW_DEFINITIONS", "FAILED", (2, 0, 1, 0)) == ("error", "neutral")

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


def test_sm_client_retries_on_a_partial_skip(monkeypatch):
    """W1: two of five super metrics in ghost state report imported=3
    skipped=2; the client retries once and returns the retry's result."""
    from vcfcf_supermetrics import client as sm_client
    answers = [_env("SUPER_METRICS", 5, 3, 2, 0, "FINISHED"), _env("SUPER_METRICS", 5, 5, 0, 0, "FINISHED")]
    calls = []
    monkeypatch.setattr(dash_client, "get_current_user", lambda c: {"id": "u1"})
    monkeypatch.setattr(dash_client, "discover_marker_filename", lambda c: "1L.v1")
    monkeypatch.setattr(dash_client, "import_content_zip",
                        lambda c, b: calls.append(b) or answers[len(calls) - 1])
    client = sm_client.VCFOpsClient.__new__(sm_client.VCFOpsClient)
    client._marker_filename = None
    sms = [{"id": f"id{i}", "name": f"[VCF CF] SM{i}", "formula": "1"} for i in range(5)]
    result = client.import_supermetrics_bundle(sms)
    assert len(calls) == 2 and calls[0] == calls[1]
    assert result is answers[1]


# --- factory: the license check ---------------------------------------------

LICENSE_CASES = [
    (200, M818_LICENSES, NOW, (1, 1797262879987)),
    (404, None, NOW, None),                                   # 9.0.2 / 9.1.1
    (200, {"solutionLicenses": []}, NOW, None),
    (200, {"solutionLicenses": [M818_LICENSES["solutionLicenses"][0],
                                {"expirationDate": NOW + 10**9, "statuses": []}]}, NOW, None),
    (200, {"solutionLicenses": [{"expirationDate": NOW - 1}]}, NOW, (1, NOW - 1)),  # no status text
    # N4: no server time: an entry without status text is unclear.
    (200, {"solutionLicenses": [{"expirationDate": NOW - 1}]}, None, None),
    (200, M818_LICENSES, None, (1, 1797262879987)),          # the status text needs no clock
    (200, VALID_LICENSES, NOW, None),                         # constructed
    (200, {"solutionLicenses": [{"statuses": ["EXPIRED"]}]}, NOW, (1, None)),
    (200, {"solutionLicenses": [{"expirationDate": True}]}, NOW, None),
    (200, {"solutionLicenses": "x"}, NOW, None),
    (200, ["not", "an", "object"], NOW, None),
    (500, M818_LICENSES, NOW, None),
]


@pytest.mark.parametrize("status,body,now,want", LICENSE_CASES)
def test_expired_license_check(status, body, now, want, install_mod):
    assert expired_license_check(status, body, now) == want
    assert install_mod._expired_license_check(status, body, now) == want


HTTP_DATES = [NOW_DATE, "Mon, 14 Dec 2026 15:41:19 GMT", "", "yesterday", None,
              "Tue, 15 Dec 2026 02:00:00"]


@pytest.mark.parametrize("value", HTTP_DATES)
def test_http_date(value, install_mod):
    want = {NOW_DATE: NOW, "Mon, 14 Dec 2026 15:41:19 GMT": 1797262879000}.get(value)
    assert http_date_ms(value) == want
    assert install_mod._http_date_ms(value) == want


REFUSAL = ("refused before import: every license on this instance has expired (1 license(s), "
           "the latest expired on 2026-12-14 15:41 UTC; GET /api/deployment/licenses). After its "
           "license expired, an Aria Operations 8.18.7 instance silently dropped super metrics, "
           "views and report definitions from content imports while reporting them finished; "
           "the license as the cause is inferred, not proven. Nothing was imported (super "
           "metrics, views). Apply a valid license (Administration > Management > Licensing), "
           "then run the installer again. To import anyway and let the import result decide, "
           "run it again with --ignore-expired-license.")
OVERRIDE = ("every license on this instance has expired (1 license(s), the latest expired on "
            "2026-12-14 15:41 UTC; GET /api/deployment/licenses). On Aria Operations 8.18.7 that "
            "went with super metrics, views and report definitions silently dropped from imports "
            "(inferred, not proven). Going ahead because --ignore-expired-license is set: super "
            "metrics, views are imported and the import result decides.")


def test_license_refusal_and_override_text(install_mod):
    args = (1, 1797262879987, "super metrics, views", "run the installer again",
            "run it again with --ignore-expired-license")
    assert license_refusal_message(*args) == install_mod._license_refusal_message(*args) == REFUSAL
    oargs = (1, 1797262879987, "super metrics, views", "--ignore-expired-license")
    assert license_override_message(*oargs) == install_mod._license_override_message(*oargs) == OVERRIDE
    assert format_epoch_ms(None) == install_mod._format_epoch_ms(None) == "an unknown date"


@pytest.mark.parametrize("ms,want", [
    (0, "1970-01-01 00:00 UTC"),
    (-1, "1969-12-31 23:59 UTC"),
    (-62135596800000, "0001-01-01 00:00 UTC"),
    (253402300799999, "9999-12-31 23:59 UTC"),
    (-62135596800001, "an unknown date"),
    (253402300800000, "an unknown date"),
    (10 ** 20, "an unknown date"),
    (-(10 ** 20), "an unknown date"),
])
def test_format_epoch_ms_any_value_on_any_platform(install_mod, ms, want):
    """No platform clock call: fromtimestamp raised OSError on Windows for a
    negative value and one past the year 3000, which crashed install.py
    there. Year 1 is zero-padded (strftime's %Y is not, on glibc), as .NET
    prints it."""
    assert install_mod._format_epoch_ms(ms) == format_epoch_ms(ms) == want


class _Resp:
    def __init__(self, status, body, date=None):
        self.status_code = status
        self._body = body
        self.headers = {"Date": date} if date else {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class TestFactoryLicensePreflight:
    def _check(self, status, body, date=NOW_DATE):
        return dash_client.license_preflight(types.SimpleNamespace(
            _request=lambda m, p: _Resp(status, body, date)))

    def test_expired_found_with_the_server_time(self):
        assert self._check(200, M818_LICENSES).found == (1, 1797262879987)
        assert self._check(200, {"solutionLicenses": [{"expirationDate": NOW - 1}]}).found == (1, NOW - 1)
        assert self._check(200, {"solutionLicenses": [{"expirationDate": NOW - 1}]}, None).found is None

    def test_404_means_not_8x(self):
        lic = self._check(404, None)
        assert lic.found is None and lic.could_be_8x is False
        assert self._check(200, VALID_LICENSES).could_be_8x is True

    def test_override_both_ways(self, monkeypatch):
        lic = self._check(200, M818_LICENSES)
        monkeypatch.delenv(dash_client.LICENSE_OVERRIDE_ENV, raising=False)
        refusal = lic.refusal("super metrics")
        assert refusal.endswith("To import anyway and let the import result decide, set "
                                "VCFOPS_IGNORE_EXPIRED_LICENSE=1 and sync again.")
        assert lic.warning("super metrics") is None
        monkeypatch.setenv(dash_client.LICENSE_OVERRIDE_ENV, "1")
        assert lic.refusal("super metrics") is None
        assert lic.warning("super metrics").endswith(
            "Going ahead because VCFOPS_IGNORE_EXPIRED_LICENSE=1 is set: super metrics are "
            "imported and the import result decides.")


class TestFactoryHandlersRefuse:
    def _session(self, status, body, envelope=None):
        return types.SimpleNamespace(
            _request=lambda m, p: _Resp(status, body, NOW_DATE),
            import_supermetrics_bundle=(lambda b: envelope) if envelope else
            (lambda b: pytest.fail("nothing may be imported")))

    def _sm(self, monkeypatch):
        from vcfcf_supermetrics import handler as sm_handler
        sm = types.SimpleNamespace(id="i", name="[VCF CF] SM", formula="1", description="",
                                   unit_id="", resource_kinds=[])
        monkeypatch.setattr(sm_handler, "load_file", lambda p: sm)
        return sm_handler

    def test_supermetrics_refused_on_an_expired_instance(self, monkeypatch, tmp_path):
        monkeypatch.delenv(dash_client.LICENSE_OVERRIDE_ENV, raising=False)
        sm_handler = self._sm(monkeypatch)
        result = sm_handler.SuperMetricsHandler().sync(
            [str(tmp_path / "s.yaml")], self._session(200, M818_LICENSES))
        assert [i.status for i in result.items] == ["failed"]
        assert result.items[0].message.startswith(
            "refused before import: every license on this instance has expired")
        assert result.items[0].message.endswith(
            "then sync again. To import anyway and let the import result decide, set "
            "VCFOPS_IGNORE_EXPIRED_LICENSE=1 and sync again.")

    def test_supermetrics_override_imports_and_the_result_decides(self, monkeypatch, tmp_path, capsys):
        monkeypatch.setenv(dash_client.LICENSE_OVERRIDE_ENV, "1")
        sm_handler = self._sm(monkeypatch)
        ok = sm_handler.SuperMetricsHandler().sync(
            [str(tmp_path / "s.yaml")], self._session(200, M818_LICENSES, C902_SM))
        assert [i.status for i in ok.items] == ["ok"]
        assert "WARNING: every license on this instance has expired" in capsys.readouterr().err
        bad = sm_handler.SuperMetricsHandler().sync(
            [str(tmp_path / "s.yaml")], self._session(200, M818_LICENSES, M818_SM))
        assert [i.status for i in bad.items] == ["failed"]

    def test_supermetrics_9x_404_imports(self, monkeypatch, tmp_path):
        sm_handler = self._sm(monkeypatch)
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(404, None),
                                        import_supermetrics_bundle=lambda b: C902_SM)
        result = sm_handler.SuperMetricsHandler().sync([str(tmp_path / "s.yaml")], session)
        assert [i.status for i in result.items] == ["ok"]

    def test_supermetrics_9x_failure_has_no_license_hint(self, monkeypatch, tmp_path):
        sm_handler = self._sm(monkeypatch)
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(404, None),
                                        import_supermetrics_bundle=lambda b: M818_SM)
        result = sm_handler.SuperMetricsHandler().sync([str(tmp_path / "s.yaml")], session)
        assert "license" not in result.items[0].message

    def test_supermetrics_818_envelope_fails(self, monkeypatch, tmp_path):
        """No license answer at all (the check cannot run): the result
        check still fails the item."""
        sm_handler = self._sm(monkeypatch)
        session = types.SimpleNamespace(import_supermetrics_bundle=lambda b: M818_SM)
        result = sm_handler.SuperMetricsHandler().sync([str(tmp_path / "s.yaml")], session)
        assert [i.status for i in result.items] == ["failed"]
        assert result.items[0].message.startswith(
            "IMPORT SHORTFALL: SUPER_METRICS: the import imported 0 of the 1 sent")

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
        monkeypatch.delenv(dash_client.LICENSE_OVERRIDE_ENV, raising=False)
        from vcfcf_reports import handler as rp_handler
        monkeypatch.setattr(rp_handler, "import_reports_zip",
                            lambda s, b: pytest.fail("nothing may be imported"))
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(200, M818_LICENSES, NOW_DATE))
        rd = types.SimpleNamespace(name="[VCF CF] Report", features_used=lambda: [])
        result = rp_handler.ReportsHandler().sync_loaded([rd], [], session)
        assert [i.status for i in result.items] == ["failed"]
        assert "(report definitions)" in result.items[0].message

    def _views(self, monkeypatch, tmp_path, envelope, session, n=1):
        from vcfcf_dashboards import handler as dash_handler
        views = [types.SimpleNamespace(name=f"[VCF CF] Stub View {i}") for i in range(n)]
        paths = [str(tmp_path / f"v{i}.yaml") for i in range(n)]
        by_path = dict(zip(paths, views))
        monkeypatch.setattr(dash_handler, "load_view", lambda p: by_path[str(p)])
        monkeypatch.setattr(dash_handler, "_sm_resolver_or_fail", lambda *a: (lambda n: None))
        monkeypatch.setattr(dash_handler, "get_current_user", lambda s: {"id": "u1"})
        monkeypatch.setattr(dash_handler, "discover_marker_filename", lambda s: "1L.v1")
        monkeypatch.setattr(dash_handler, "build_import_zip", lambda *a, **k: b"zip")
        monkeypatch.setattr(dash_handler, "import_content_zip", lambda *a, **k: envelope)
        return dash_handler.ViewsHandler().sync(paths, session)

    def test_views_818_envelope_fails_and_902_is_ok(self, monkeypatch, tmp_path):
        bad = self._views(monkeypatch, tmp_path, M818_VIEW, object())
        assert [i.status for i in bad.items] == ["failed"]
        good = self._views(monkeypatch, tmp_path, C902_VIEW, object())
        assert [i.status for i in good.items] == ["ok"]

    def test_views_compared_with_the_count_sent(self, monkeypatch, tmp_path):
        good = self._views(monkeypatch, tmp_path, REIMPORT[5][1], object(), n=2)
        assert [i.status for i in good.items] == ["ok", "ok"]
        bad = self._views(monkeypatch, tmp_path, VIEW_ONE_OF_THREE, object(), n=3)
        assert [i.status for i in bad.items] == ["failed"] * 3

    def test_views_refused_on_an_expired_instance(self, monkeypatch, tmp_path):
        monkeypatch.delenv(dash_client.LICENSE_OVERRIDE_ENV, raising=False)
        session = types.SimpleNamespace(_request=lambda m, p: _Resp(200, M818_LICENSES, NOW_DATE))
        result = self._views(monkeypatch, tmp_path, None, session)
        assert [i.status for i in result.items] == ["failed"]
        assert "(views)" in result.items[0].message


def test_dashboards_with_missing_views_are_not_a_clean_success():
    """N8, factory: the message a dashboard item gets when the views it
    shows, shipped in the same import, were not imported."""
    from vcfcf_dashboards.handler import views_not_imported_message
    assert views_not_imported_message(["[VCF CF] V1", "[VCF CF] V2"]) == (
        "imported, but the views it shows, shipped in the same import, were not imported: "
        "[VCF CF] V1, [VCF CF] V2 (see VIEW_DEFINITIONS above). Those widgets stay empty "
        "until the views exist.")


# --- install.py ---------------------------------------------------------------

ONE_VIEW = '<Content><Views><ViewDef id="v1"><Title>[VCF CF] V</Title></ViewDef></Views></Content>'
TWO_VIEWS = ('<Content><Views><ViewDef id="v1"><Title>[VCF CF] V</Title></ViewDef>'
             '<ViewDef id="v2"><Title>[VCF CF] W</Title></ViewDef></Views></Content>')
THREE_VIEWS = TWO_VIEWS.replace("</Views>", '<ViewDef id="v3"><Title>[VCF CF] X</Title></ViewDef></Views>')


def _install_ctx(tmp_path, api_results, views_xml=ONE_VIEW, hint=True):
    bundle_dir = tmp_path / "bundle"
    (bundle_dir / "content").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "content" / "dash.json").write_text(json.dumps(
        {"dashboards": [{"id": "id1", "name": "[VCF CF] D"}]}))
    (bundle_dir / "content" / "views.xml").write_text(views_xml)
    (bundle_dir / "content" / "sm.json").write_text(json.dumps({"i": {
        "name": "[VCF CF] SM", "formula": "1", "description": "", "unitId": "", "resourceKinds": []}}))
    (bundle_dir / "content" / "reports.xml").write_text('<Content><ReportDef id="r"/></Content>')
    answers = list(api_results)

    class _Client:
        blobs = []

        def import_content_zip(self, blob, label):
            self.blobs.append(blob)
            return answers[min(len(self.blobs) - 1, len(answers) - 1)]

    return {"client": _Client(), "ui_client": None, "marker": "1L.v1",
            "owner_id": "00000000-0000-0000-0000-000000000001", "username": "admin",
            "args": types.SimpleNamespace(), "warnings": [], "advisories": [],
            "license_hint": hint, "bundle_dir": bundle_dir,
            "manifest": {"content": {"dashboards": {"file": "content/dash.json"},
                                     "views": {"file": "content/views.xml"},
                                     "supermetrics": {"file": "content/sm.json"},
                                     "reports": {"file": "content/reports.xml"}}}}


# (python fn, ps fn, import results in order, views xml, license hint,
#  expected kind, OK line, imports sent)
INSTALL_CASES = [
    ("_install_supermetrics", "Install-Supermetrics", [M818_SM], ONE_VIEW, True, "error", None, 1),
    ("_install_supermetrics", "Install-Supermetrics", [C902_SM], ONE_VIEW, True, "ok",
     "Imported 1 super metric(s)", 1),
    ("_install_dashboards", "Install-Dashboard", [_dash_and_view(M818_VIEW)], ONE_VIEW, True,
     "views-lost", None, 1),
    ("_install_dashboards", "Install-Dashboard", [_dash_and_view(C902_VIEW)], ONE_VIEW, True, "ok",
     "Imported 1 view(s)", 1),
    ("_install_reports", "Install-Reports", [M818_REPORT], ONE_VIEW, True, "error", None, 1),
    ("_install_reports", "Install-Reports", [C902_REPORT], ONE_VIEW, True, "ok",
     "Imported 1 report definition(s)", 1),
    ("_install_supermetrics", "Install-Supermetrics", [{"state": "FINISHED"}], ONE_VIEW, True,
     "unconfirmed", None, 1),
    # N1: a task state other than FINISHED is an error, not NOT CONFIRMED.
    ("_install_supermetrics", "Install-Supermetrics", [{"state": "FAILED"}], ONE_VIEW, True,
     "error", None, 1),
    # W1: the ghost retry on a partial skip; healed, then not healed.
    ("_install_supermetrics", "Install-Supermetrics",
     [_env("SUPER_METRICS", 1, 0, 1, 0, "FINISHED"), C902_SM], ONE_VIEW, True, "ok",
     "Imported 1 super metric(s)", 2),
    ("_install_supermetrics", "Install-Supermetrics",
     [_env("SUPER_METRICS", 1, 0, 1, 0, "FINISHED")], ONE_VIEW, True, "error", None, 2),
    # W2: two views, total 1 (the measured installer shape), and 1 of 3.
    ("_install_dashboards", "Install-Dashboard", [_dash_and_view(REIMPORT[5][1])], TWO_VIEWS, True,
     "ok", "Imported 2 view(s)", 1),
    ("_install_dashboards", "Install-Dashboard", [_dash_and_view(VIEW_ONE_OF_THREE)], THREE_VIEWS,
     True, "views-lost", None, 1),
    # Known not to be 8.x: the same failure, no license hint.
    ("_install_reports", "Install-Reports", [M818_REPORT], ONE_VIEW, False, "error", None, 1),
]


@pytest.mark.parametrize("py_fn,_ps_fn,envs,views_xml,hint,want,ok_line,imports", INSTALL_CASES)
def test_install_py_prints_ok_only_from_the_result(install_mod, tmp_path, capsys, py_fn, _ps_fn,
                                                   envs, views_xml, hint, want, ok_line, imports):
    ctx = _install_ctx(tmp_path, envs, views_xml, hint)
    getattr(install_mod, py_fn)(ctx)
    out = capsys.readouterr().out
    oks = [ln for ln in out.splitlines() if ln.startswith("  OK  ")]
    assert len(ctx["client"].blobs) == imports
    if want in ("error", "views-lost"):
        assert len(ctx["warnings"]) == 1 and ctx["warnings"][0].startswith("IMPORT SHORTFALL: ")
        assert "  ERROR  " + ctx["warnings"][0] in out
        assert oks == []
        assert ("license" in ctx["warnings"][0]) == (hint and envs[-1] in (M818_SM, M818_REPORT,
                                                                           _dash_and_view(M818_VIEW)))
        if want == "views-lost":
            # N8: the dashboards imported, their views did not: a WARN and an
            # attention line naming the views, never "Imported 1 dashboard(s)".
            assert len(ctx["advisories"]) == 1
            assert ctx["advisories"][0].startswith(
                "Imported 1 dashboard(s), but the views shipped with them were not imported: ")
            assert "  WARN  " + ctx["advisories"][0] in out
    elif want == "ok":
        assert ctx["warnings"] == [] and ctx["advisories"] == []
        assert f"  OK  {ok_line}" in oks
    else:
        assert ctx["warnings"] == [] and oks == []
        assert ctx["advisories"] and ctx["advisories"][0].startswith("NOT CONFIRMED: ")


@pytest.mark.parametrize("views_xml,want", [(ONE_VIEW, 1), (TWO_VIEWS, 2), (THREE_VIEWS, 3)])
def test_install_py_writes_the_true_view_count(install_mod, tmp_path, views_xml, want):
    """configuration.json "views" is what the server reports as the
    VIEW_DEFINITIONS total: the count the zip carries, not 1."""
    ctx = _install_ctx(tmp_path, [_dash_and_view(C902_VIEW)], views_xml)
    install_mod._install_dashboards(ctx)
    with zipfile.ZipFile(io.BytesIO(ctx["client"].blobs[0])) as z:
        config = json.loads(z.read("configuration.json"))
    assert config["views"] == want and config["dashboards"] == 1


LOST_LINES = [
    ("DASHBOARDS: the import accounted for 0 of 2 (imported=0 skipped=0 failed=0); x",
     "the import accounted for fewer dashboards than it carried, most likely because one of "
     "them uses a widget type this VCF Operations version cannot import"),
    ("SUPER_METRICS: the import accounted for 0 of 2 (x",
     "the import result accounted for fewer of them than it carried, although the task "
     "reported FINISHED"),
    ("SUPER_METRICS: the import imported 0 of the 1 sent (x",
     "the import result shows fewer imported than it carried (the rest skipped or failed), "
     "although the task reported FINISHED"),
    ("VIEW_DEFINITIONS: the import result gives this content type the state FAILED, not FINISHED (x",
     "the import result gives them the state FAILED, although the task reported FINISHED"),
    ("REPORT_DEFINITIONS: the import task finished with the state FAILED, not FINISHED.",
     "the import task finished with the state FAILED"),
    ("REPORTS: something else", "the import result does not show them imported"),
]


@pytest.mark.parametrize("finding,why", LOST_LINES)
def test_install_py_lost_lines_say_what_was_found(install_mod, finding, why):
    """N2: the closing ERROR line names the kind of finding."""
    ct = finding.split(":", 1)[0]
    assert install_mod._lost_import_lines([f"IMPORT SHORTFALL: {finding}"]) == [
        "", f"ERROR: {ct} were not imported: {why} (see IMPORT SHORTFALL above). Waiting or "
            "refreshing will not bring them back."]


#: (the run had a NOT CONFIRMED verdict, heading, closing line). The verdict
#: is carried on its own, never read back out of the attention text.
ATTENTION = [
    (False, "(nothing failed, but these need a look)",
     "Done. No failures, but see the attention list at the end of this output."),
    (True, "(no failure was reported, but these need a look)",
     "Done. No failure was reported, but not every import is confirmed; see the attention list "
     "at the end of this output."),
]


@pytest.mark.parametrize("unconfirmed,heading,done", ATTENTION)
def test_attention_heading(install_mod, unconfirmed, heading, done):
    """N3: after a NOT CONFIRMED verdict the run never says nothing failed."""
    assert install_mod._attention_heading(unconfirmed) == heading
    assert install_mod._attention_done_line(unconfirmed) == done


class _LicClient:
    """GET /api/deployment/licenses answers in order: (status, body, date) or
    an exception instance."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def _req(self, method, path):
        assert (method, path) == ("GET", "/api/deployment/licenses")
        a = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        if isinstance(a, BaseException):
            raise a
        return _Resp(*a)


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
        c = _LicClient((200, M818_LICENSES, NOW_DATE))
        with pytest.raises(SystemExit) as exc:
            install_mod._preflight_license(c, [_bundle(tmp_path, ["supermetrics", "dashboards", "views"])])
        assert exc.value.code == 1
        assert capsys.readouterr().err == f"ERROR: {REFUSAL}\n"

    def test_the_override_warns_and_goes_ahead(self, install_mod, tmp_path, capsys):
        c = _LicClient((200, M818_LICENSES, NOW_DATE))
        hint, note = install_mod._preflight_license(
            c, [_bundle(tmp_path, ["supermetrics", "views"])], ignore=True)
        assert (hint, note) == (True, OVERRIDE)
        assert f"  WARN  {OVERRIDE}" in capsys.readouterr().out

    def test_the_flag_is_parsed(self):
        src = (TEMPLATES / "install.py").read_text(encoding="utf-8")
        assert 'ap.add_argument("--ignore-expired-license", action="store_true",' in src
        assert ('_preflight_license(\n        client, selected_bundles, bool(getattr(args, '
                '"ignore_expired_license", False)))') in src

    def test_404_means_no_license_hint(self, install_mod, tmp_path):
        c = _LicClient((404, None, NOW_DATE))
        assert install_mod._preflight_license(c, [_bundle(tmp_path, ["supermetrics"])]) == (False, None)

    def test_no_server_time_skips_a_date_only_answer(self, install_mod, tmp_path):
        """N4: without a Date header, a license with no status text is unclear."""
        c = _LicClient((200, {"solutionLicenses": [{"expirationDate": NOW - 1}]}, None))
        assert install_mod._preflight_license(c, [_bundle(tmp_path, ["supermetrics"])]) == (True, None)

    @pytest.mark.parametrize("answer", [
        (200, VALID_LICENSES, NOW_DATE),                         # constructed
        (200, ValueError("not json"), NOW_DATE),
        ConnectionError("reset"),
    ])
    def test_unclear_never_blocks(self, install_mod, tmp_path, answer):
        c = _LicClient(answer)
        assert install_mod._preflight_license(c, [_bundle(tmp_path, ["supermetrics"])]) == (True, None)
        assert c.calls == 1

    def test_a_failed_reauthentication_stops_the_run(self, install_mod, tmp_path):
        """N5: Client._req re-authenticates on a 401 and _die()s when that
        fails; the preflight no longer swallows it."""
        c = _LicClient(SystemExit(1))
        with pytest.raises(SystemExit):
            install_mod._preflight_license(c, [_bundle(tmp_path, ["supermetrics"])])

    def test_no_gated_type_asks_nothing(self, install_mod, tmp_path):
        c = _LicClient((200, M818_LICENSES, NOW_DATE))
        assert install_mod._preflight_license(c, [_bundle(tmp_path, ["dashboards", "symptoms"])]) == (True, None)
        assert c.calls == 0

    def test_runs_before_any_import(self):
        src = (TEMPLATES / "install.py").read_text(encoding="utf-8")
        body = src[src.index("def _run_install("):]
        assert body.index("_preflight_license(") < body.index("_install_one_bundle(")
        ps = (TEMPLATES / "install.ps1").read_text(encoding="utf-8")
        body = ps[ps.index("function Invoke-Install {"):ps.index("function Invoke-Uninstall {")]
        assert body.index("Invoke-LicensePreflight -Bundles $SelectedBundles") < body.index("Invoke-InstallBundle")


class _DeleteSuite:
    """Suite API client for the symptom and alert uninstall: one listed
    definition each, and a DELETE answering *status*."""

    def __init__(self, status):
        self.status = status

    def _req(self, method, path, **kw):
        if method == "GET" and path == "/api/symptomdefinitions":
            return types.SimpleNamespace(status_code=200, json=lambda: {
                "symptomDefinitions": [{"id": "s1", "name": "[VCF CF] S"}], "pageInfo": {"totalCount": 1}})
        if method == "GET" and path == "/api/alertdefinitions":
            return types.SimpleNamespace(status_code=200, json=lambda: {
                "alertDefinitions": [{"id": "a1", "name": "[VCF CF] A"}], "pageInfo": {"totalCount": 1}})
        assert method == "DELETE"
        return types.SimpleNamespace(status_code=self.status, json=lambda: {})


UNINSTALL_DELETES = [("_uninstall_symptoms", "Uninstall-Symptoms", "[VCF CF] S", 500),
                     ("_uninstall_symptoms", "Uninstall-Symptoms", "[VCF CF] S", 204),
                     ("_uninstall_alerts", "Uninstall-Alerts", "[VCF CF] A", 500),
                     ("_uninstall_alerts", "Uninstall-Alerts", "[VCF CF] A", 200)]


def _py_uninstall_delete(install_mod, fn, name, status):
    ctx = {"client": _DeleteSuite(status), "names": [name], "warnings": [], "removed": []}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        getattr(install_mod, fn)(ctx)
    return ctx, [ln for ln in buf.getvalue().splitlines() if ln.strip()]


@pytest.mark.parametrize("fn,_ps,name,status", UNINSTALL_DELETES)
def test_install_py_symptom_alert_delete_status(install_mod, fn, _ps, name, status):
    """N9: a DELETE that fails is a warning the closing line counts as a
    failure (it is not an "already absent" line), so the run exits 2."""
    ctx, _lines = _py_uninstall_delete(install_mod, fn, name, status)
    if status in (200, 204):
        assert ctx["warnings"] == [] and ctx["removed"] == [f"Deleted: {name}"]
    else:
        kind = "Symptom" if "symptom" in fn else "Alert"
        assert ctx["warnings"] == [f"{kind} delete failed for '{name}' ({status})"]
        assert not install_mod._NOT_FOUND_RE.match(ctx["warnings"][0])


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
    (M818_SM, "SUPER_METRICS", 1, True), (M818_SM16, "SUPER_METRICS", 16, True),
    (M818_VIEW, "VIEW_DEFINITIONS", 1, True), (M818_VIEW11, "VIEW_DEFINITIONS", 11, True),
    (M818_REPORT, "REPORT_DEFINITIONS", 1, True), (M818_REPORT, "REPORT_DEFINITIONS", 1, False),
    (C902_SM, "SUPER_METRICS", 1, True), (C902_VIEW, "VIEW_DEFINITIONS", 1, True),
    (C902_REPORT, "REPORT_DEFINITIONS", 1, True),
    ({"state": "FINISHED"}, "DASHBOARDS", 1, True),
    ({"state": "FAILED"}, "SUPER_METRICS", 1, True),
    ({"state": "FINISHED", "operationSummaries": [
        {"contentType": "SUPER_METRICS", "imported": 2}]}, "SUPER_METRICS", 3, True),
    ({"state": "FINISHED", "operationSummaries": [
        {"contentType": "SUPER_METRICS", "imported": 1}]}, "SUPER_METRICS", 1, True),
    (_env("SUPER_METRICS", 1, 2, 0, 0, "FINISHED"), "SUPER_METRICS", 1, True),
    (_env("SUPER_METRICS", 0, 0, 0, 0, "FINISHED"), "SUPER_METRICS", 1, True),
    (_env("SUPER_METRICS", 1, "x", 0, 0, "FINISHED"), "SUPER_METRICS", 1, True),
    (_env("SUPER_METRICS", 1, "x", 0, 0, "FAILED"), "SUPER_METRICS", 1, True),
    (_env("DASHBOARDS", 2, 1, 1, 0, "FINISHED"), "DASHBOARDS", 2, True),
    (_env("DASHBOARDS", 1, 1, 0, 0, "RUNNING"), "DASHBOARDS", 1, True),
    (_env("REPORTS", 1, 1, 0, 0, "weird state!"), "REPORTS", 1, True),
    (_env("SUPER_METRICS", 2, 1, 1, 0, "FINISHED"), "SUPER_METRICS", 2, True),
    (_env("VIEW_DEFINITIONS", 3, 2, 0, 1, "FINISHED"), "VIEW_DEFINITIONS", 3, True),
    (VIEW_ONE_OF_THREE, "VIEW_DEFINITIONS", 3, True),
    ({"state": "FINISHED", "operationSummaries": [
        {"contentType": "SUPER_METRICS", "total": 1, "imported": 1, "skipped": 0, "failed": 0},
        {"contentType": "SUPER_METRICS", "total": 1, "imported": 0, "skipped": 0, "failed": 0,
         "state": "FAILED"}]}, "SUPER_METRICS", 2, True),
] + [(env, ct, sent, True) for _l, env, ct, sent in REIMPORT]

#: Findings cases: (envelope, sent or None, license hint).
FINDING_CASES = [(env, {ct: n} if ct in dash_client.STRICT_IMPORT_TYPES else None, hint)
                 for env, ct, n, hint in VERDICT_CASES] + [
    (env, None, True) for env, _ct, _n, _h in VERDICT_CASES[:6]]

SHAPE_CASES = [("SUPER_METRICS", None, [1, 1, 0, 0]), ("SUPER_METRICS", "FINISHED", [1, 0, 0, 0]),
               ("VIEW_DEFINITIONS", "FAILED", [11, 0, 11, 0]), ("VIEW_DEFINITIONS", "FAILED", [3, 0, 1, 0]),
               ("REPORT_DEFINITIONS", "", [2, 3, 0, 0]), ("REPORT_DEFINITIONS", "FINISHED", [2, 2, 1, 0])]


@needs_pwsh
def test_install_ps1_matches_install_py(tmp_path, install_mod):
    lost = [f"IMPORT SHORTFALL: {f}" for f, _w in LOST_LINES]
    # The negative and the out-of-range values crashed install.py on Windows
    # (fromtimestamp raised OSError); kept so that cannot come back.
    epochs = [1797262879987, None, 0, 253402300799999, -1, -62135596800000,
              -62135596800001, 253402300800000, 10 ** 20]
    refusals = [{"count": 1, "latest": 1797262879987, "kinds": "super metrics, views",
                 "again": "run the installer again",
                 "override": "run it again with -IgnoreExpiredLicense"},
                {"count": 2, "latest": None, "kinds": "report definitions",
                 "again": "run the installer again", "override": "-IgnoreExpiredLicense"}]
    expired = {"status": 200, "body": M818_LICENSES, "date": NOW_DATE}
    preflights = [
        {"answers": [expired], "keys": ["supermetrics", "views"]},
        {"answers": [expired], "keys": ["reports"]},
        {"answers": [expired], "keys": ["reports"], "ignore": True},
        {"answers": [{"status": 404, "body": None}], "keys": ["supermetrics"]},
        {"answers": [{"status": 200, "body": VALID_LICENSES, "date": NOW_DATE}], "keys": ["views"]},
        {"answers": [{"status": 200, "body": {"solutionLicenses": [{"expirationDate": NOW - 1}]}}],
         "keys": ["views"]},
        {"answers": [{"throw": True}], "keys": ["supermetrics"]},
        {"answers": [expired], "keys": ["dashboards"]},
        # N5: a 401 re-authenticates once; a failed re-authentication stops.
        {"answers": [{"status": 401, "body": None}, expired], "keys": ["supermetrics"]},
        {"answers": [{"status": 401, "body": None}, expired], "keys": ["supermetrics"],
         "auth_fails": True},
    ]
    absent = [[0, 2], [3, 1]]
    scenario = {
        "findings": [{"result": env, "sent": sent, "hint": hint} for env, sent, hint in FINDING_CASES],
        "verdicts": [{"result": r, "ct": ct, "sent": n, "hint": h} for r, ct, n, h in VERDICT_CASES],
        "shapes": [{"ct": ct, "state": st, "counts": c} for ct, st, c in SHAPE_CASES],
        "http_dates": HTTP_DATES,
        "attention": [a for a, _h, _d in ATTENTION],
        "views_not_imported": [{"n": 1, "names": ["[VCF CF] V", "[VCF CF] W"]}, {"n": 2, "names": []}],
        "uninstall_deletes": [{"fn": ps, "name": name, "status": st}
                              for _py, ps, name, st in UNINSTALL_DELETES],
        "lost": lost,
        "licenses": [{"status": s, "body": b, "now": n} for s, b, n, _w in LICENSE_CASES],
        "epochs": epochs,
        "refusal_messages": refusals,
        "preflights": preflights,
        "installs": [{"fn": ps, "import_results": envs, "views_xml": vx, "hint": h}
                     for _py, ps, envs, vx, h, _w, _ok, _n in INSTALL_CASES],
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

    for (env, sent, hint), got in zip(FINDING_CASES, by["findings"]):
        want = [list(f) for f in install_mod._import_count_findings(env, None, hint, sent)]
        assert (got or []) == want, (env, sent)
        assert want == [list(f) for f in import_count_findings(env, None, hint, sent)], (env, sent)
    for (env, ct, n, hint), got in zip(VERDICT_CASES, by["verdict"]):
        want = install_mod._import_type_verdict(env, ct, n, hint)
        assert tuple(got) == want, (env, ct)
        assert want == import_type_verdict(env, ct, n, hint)
    for (ct, st, c), got in zip(SHAPE_CASES, by["shape"]):
        assert tuple(got) == install_mod._strict_import_shape(ct, st, tuple(c)) == \
            strict_import_shape(ct, st, tuple(c)), (ct, st, c)
    # One table, the same rows in all three places.
    assert [tuple(r) for r in by["shape_rows"][0]] == list(install_mod._STRICT_IMPORT_SHAPES) \
        == list(dash_client.STRICT_IMPORT_SHAPES)
    for value, got in zip(HTTP_DATES, by["http_date"]):
        assert got == install_mod._http_date_ms(value), value
    for (adv, heading, done), got in zip(ATTENTION, by["attention"]):
        assert got == [heading, done]
    assert by["views_not_imported"] == [
        install_mod._views_not_imported_message(1, ["[VCF CF] V", "[VCF CF] W"]),
        install_mod._views_not_imported_message(2, [])]
    for (py, _ps, name, status), got in zip(UNINSTALL_DELETES, by["uninstall_delete"]):
        ctx, lines = _py_uninstall_delete(install_mod, py, name, status)
        assert list(got["warnings"] or []) == ctx["warnings"], (py, status)
        assert list(got["removed"] or []) == ctx["removed"], (py, status)
        assert [ln for ln in got["lines"] if ln.strip()] == lines, (py, status)
        assert list(got["not_found"] or []) == [False] * len(ctx["warnings"])
    for line, got in zip(lost, by["lost"]):
        assert list(got) == install_mod._lost_import_lines([line])
    for (status, body, now, want), got in zip(LICENSE_CASES, by["license"]):
        assert (tuple(got) if got is not None else None) == want, (status, body, now)
    for ms, got in zip(epochs, by["epoch"]):
        assert got == install_mod._format_epoch_ms(ms)
    for r, got in zip(refusals, by["refusal_message"]):
        assert got == install_mod._license_refusal_message(
            r["count"], r["latest"], r["kinds"], r["again"], r["override"])
    for r, got in zip(refusals, by["override_message"]):
        assert got == install_mod._license_override_message(
            r["count"], r["latest"], r["kinds"], r["override"])
    ps_refusal = install_mod._license_refusal_message(
        1, 1797262879987, "super metrics, views", "run the installer again",
        "run it again with -IgnoreExpiredLicense")
    got = by["preflight"]
    assert got[0]["failed"] == ps_refusal and got[0]["calls"] == 1
    assert got[1]["failed"].endswith("Nothing was imported (report definitions). Apply a valid "
                                     "license (Administration > Management > Licensing), then run "
                                     "the installer again. To import anyway and let the import "
                                     "result decide, run it again with -IgnoreExpiredLicense.")
    override_note = install_mod._license_override_message(
        1, 1797262879987, "report definitions", "-IgnoreExpiredLicense")
    assert got[2]["failed"] is None and got[2]["hint"] is True and got[2]["note"] == override_note
    assert f"  WARN  {override_note}" in got[2]["lines"]
    assert got[3]["failed"] is None and got[3]["hint"] is False and got[3]["note"] is None
    for g in got[4:7]:
        assert g["failed"] is None and g["hint"] is True and g["note"] is None
    assert got[7]["calls"] == 0 and got[7]["hint"] is True
    assert got[8]["auths"] == 1 and got[8]["calls"] == 2
    assert got[8]["failed"] == install_mod._license_refusal_message(
        1, 1797262879987, "super metrics", "run the installer again",
        "run it again with -IgnoreExpiredLicense")
    assert got[9]["auths"] == 1 and got[9]["calls"] == 1
    assert got[9]["failed"] == "Authentication failed: 401"
    for idx, (case, got_i) in enumerate(zip(INSTALL_CASES, by["install"])):
        py, _ps, envs, vx, hint, _w, _ok, imports = case
        ctx = _install_ctx(tmp_path / f"i{idx}", envs, vx, hint)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            getattr(install_mod, py)(ctx)
        assert got_i["warnings"] == ctx["warnings"], case
        assert got_i["advisories"] == ctx["advisories"], case
        assert [ln for ln in got_i["lines"] if ln.strip()] == \
            [ln for ln in buf.getvalue().splitlines() if ln.strip()], case
        assert got_i["imports"] == len(ctx["client"].blobs) == imports, case
        if py == "_install_dashboards":
            with zipfile.ZipFile(io.BytesIO(ctx["client"].blobs[0])) as z:
                assert got_i["n_views"] == json.loads(z.read("configuration.json"))["views"]
    for (r, n), got_a in zip(absent, by["absent"]):
        assert got_a == install_mod._uninstall_absent_line(r, n)
    assert by["removed"] == [[1, 2]]
