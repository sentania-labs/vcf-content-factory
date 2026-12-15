"""``vcfcf_alerts sync`` installs and attaches recommendations (issue #346).

The HTTP layer is faked at the requests-session level, with request and
response bodies taken from
``knowledge/context/wire-formats/recommendation_sync_wire_format.md``
(8.18.7 and 9.0.2, 2026-12-14). Everything above the session (the alerts
client, ``import_content_zip``, the sync orchestration, the CLI) is the real
code. Only the marker discovery (a throwaway export) and the current-user
read are stubbed.
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import vcfcf_dashboards.client as dash_client  # noqa: E402
from vcfcf_alerts import cli as alerts_cli  # noqa: E402
from vcfcf_alerts.client import VCFOpsAlertsClient  # noqa: E402
from vcfcf_alerts.handler import AlertsHandler  # noqa: E402
from vcfcf_alerts.loader import AlertValidationError, load_file, load_recommendations  # noqa: E402


def _ri():
    """The new core module, imported per test so the behaviour tests still
    run (and fail) against the code before #346."""
    import vcfcf_core.alerts.recommendation_import as ri
    return ri

MARKER = "6844548499441080431L.v1"
OWNER = "11111111-2222-3333-4444-555555555555"
SYM_ID = "SymptomDefinition-50a25b29-0000-0000-0000-000000000001"
SYM = "[VCF CF] Probe Symptom"
ALERT_ID = "AlertDefinition-98b5c920-0000-0000-0000-000000000001"
R1 = "[VCF CF] Probe Rec One"
R2 = "[VCF CF] Probe Rec Two"
K1 = "Recommendation-df-VMWARE-Probe_Rec_One"
K2 = "Recommendation-df-VMWARE-Probe_Rec_Two"
UI_KEY = "Recommendation-ud-33d921df-1600-4225-9e45-b57d02754147"


# ---------------------------------------------------------------------------
# Fake Suite API
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, status, body=None, text=None):
        self.status_code = status
        self._body = body
        self.text = text if text is not None else json.dumps(body) if body is not None else ""
        self.content = b""

    def json(self):
        return self._body


class FakeOps:
    """The Suite API endpoints alert sync touches, with recorded bodies."""

    def __init__(self, *, import_summary=None, alerts=None, recs=None,
                 readback_override=None, referenced=(), bykey_status=None):
        self.headers = {}
        self.calls = []          # (method, path, body)
        self.alerts = {a["id"]: a for a in (alerts or [])}
        self.recs = dict(recs or {})            # key -> description
        self.import_summary = import_summary    # None: import as sent
        self.readback_override = readback_override
        self.referenced = set(referenced)
        # Force GET /api/recommendations/{key} to answer this status (an
        # unexpected answer; measured answers are 200 present, 404 absent).
        self.bykey_status = bykey_status
        self.imported_zip = None
        self._import_end = 0
        self._last_import = None

    # requests.Session surface
    def request(self, method, url, **kw):
        path = url.split("/suite-api", 1)[1]
        return self._route(method, path, kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def _route(self, method, path, kw):
        body = kw.get("json")
        self.calls.append((method, path.split("?")[0], body))
        if path == "/api/symptomdefinitions" and method == "GET":
            return _Resp(200, {"symptomDefinitions": [{"id": SYM_ID, "name": SYM}],
                               "pageInfo": {"totalCount": 1}})
        if path == "/api/content/operations/import":
            if method == "GET":
                if self._last_import is None:
                    return _Resp(200, {"state": "FINISHED", "endTime": 0})
                return _Resp(200, self._last_import)
            return self._do_import(kw)
        if path == "/api/recommendations" and method == "GET":
            # The list form, filtered by repeatable id (spec; measured list).
            ids = (kw.get("params") or {}).get("id")
            ids = [ids] if isinstance(ids, str) else list(ids or self.recs)
            return _Resp(200, {"recommendations": [
                {"id": k, "description": self.recs[k]} for k in ids if k in self.recs]})
        if path.startswith("/api/recommendations/"):
            key = path.rsplit("/", 1)[1]
            if method == "GET":
                if self.bykey_status is not None:
                    return _Resp(self.bykey_status, {"message": "Internal Server error, cause unknown."})
                if key in self.recs:
                    return _Resp(200, {"id": key, "description": self.recs[key]})
                return _Resp(404, {"message": f"No such Recommendation - {key}."})
            if method == "DELETE":
                if key in self.referenced:
                    return _Resp(500, text=json.dumps({"moreInformation": [{
                        "name": "errorMessage",
                        "value": f"Recommendation x is referenced by Alert Definition(s) "
                                 f"[ Other ] and cannot be deleted"}]}))
                self.recs.pop(key, None)
                return _Resp(204)
        if path == "/api/alertdefinitions" and method == "GET":
            return _Resp(200, {"alertDefinitions": list(self.alerts.values()),
                               "pageInfo": {"totalCount": len(self.alerts)}})
        if path == "/api/alertdefinitions" and method == "POST":
            stored = dict(body, id=ALERT_ID)
            self.alerts[ALERT_ID] = stored
            return _Resp(201, stored)
        if path == "/api/alertdefinitions" and method == "PUT":
            self.alerts[body["id"]] = dict(body)
            return _Resp(200, body)
        if path.startswith("/api/alertdefinitions/"):
            aid = path.rsplit("/", 1)[1]
            if method == "GET":
                a = self.alerts.get(aid)
                if self.readback_override is not None:
                    a = self.readback_override(a)
                return _Resp(200, a) if a else _Resp(404)
            if method == "DELETE":
                self.alerts.pop(aid, None)
                return _Resp(204)
        raise AssertionError(f"unexpected call {method} {path}")

    def _do_import(self, kw):
        blob = kw["files"]["contentFile"][1]
        assert kw["params"] == {"force": "true"}
        self.imported_zip = blob
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            xml = z.read("recommendationdefs.xml").decode()
        import xml.etree.ElementTree as ET
        keys = [(e.get("key"), (e.findtext("Description") or ""))
                for e in ET.fromstring(xml).iter("Recommendation")]
        self._import_end += 1
        if self.import_summary is None:
            for k, d in keys:
                self.recs[k] = d
            summary = {"contentType": "RECOMMENDATION_DEFINITIONS", "state": "FINISHED",
                       "imported": len(keys), "skipped": 0, "failed": 0,
                       "total": len(keys), "errorMessages": []}
        else:
            summary = self.import_summary
        self._last_import = {"state": "FINISHED", "errorCode": "NONE",
                             "endTime": self._import_end,
                             "operationSummaries": [summary]}
        return _Resp(200, {"id": "pipeline"})

    def sent(self, method, path):
        return [b for m, p, b in self.calls if m == method and p == path]


def _client(fake):
    c = VCFOpsAlertsClient(host="ops.test", username="u", password="p")
    c._session = fake
    c._token = "t"
    return c


@pytest.fixture(autouse=True)
def _stub_marker_and_owner(monkeypatch):
    monkeypatch.setattr(dash_client, "discover_marker_filename", lambda client, **kw: MARKER)
    monkeypatch.setattr(dash_client, "get_current_user", lambda client: {"id": OWNER})


# ---------------------------------------------------------------------------
# Content on disk
# ---------------------------------------------------------------------------

def _alert_doc(name="[VCF CF] Probe Alert", recs=None):
    doc = {
        "name": name, "description": "probe", "adapter_kind": "VMWARE",
        "resource_kind": "VirtualMachine", "type": 15, "sub_type": 19,
        "criticality": "WARNING", "impact": {"badge": "HEALTH"},
        "symptom_sets": {"operator": "ALL", "sets": [{
            "defined_on": "SELF", "operator": "ALL", "symptoms": [{"name": SYM}]}]},
    }
    if recs is not None:
        doc["recommendations"] = recs
    return doc


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "content" / "alerts").mkdir(parents=True)
    rd = tmp_path / "content" / "recommendations"
    rd.mkdir(parents=True)
    for fname, name in (("one.yaml", R1), ("two.yaml", R2)):
        (rd / fname).write_text(yaml.safe_dump(
            {"name": name, "description": f"{name} text", "adapter_kind": "VMWARE"}))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _write_alert(root, doc, fname="a.yaml"):
    p = root / "content" / "alerts" / fname
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    return p


def _run_sync(monkeypatch, fake, argv=("sync",)):
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    return alerts_cli.main(list(argv))


TWO_RECS = [{"name": R2, "priority": 1}, {"name": R1, "priority": 2}]


# ---------------------------------------------------------------------------
# 1. Bare key refused before anything is sent
# ---------------------------------------------------------------------------

def test_bare_key_refused_before_any_call(repo, monkeypatch, capsys):
    (repo / "content" / "recommendations" / "one.yaml").write_text(yaml.safe_dump(
        {"name": R1, "description": "x", "adapter_kind": "VMWARE", "id": "probe346v902bare"}))
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1
    assert fake.calls == []
    assert "probe346v902bare" in err and "Nothing was sent" in err


def test_content_import_key_problem():
    content_import_key_problem = _ri().content_import_key_problem
    build_recommendation_import_zip = _ri().build_recommendation_import_zip
    assert content_import_key_problem(K1) is None
    assert content_import_key_problem(UI_KEY) is None
    assert "prefix" in content_import_key_problem("probe346v902bare")
    with pytest.raises(ValueError):
        build_recommendation_import_zip([type("R", (), {"id": "bare", "description": "d"})()],
                                        OWNER, MARKER)


# ---------------------------------------------------------------------------
# 2. Import result: the silent FAILED / failed: 0 summary is an error
# ---------------------------------------------------------------------------

SILENT_FAIL = {"contentType": "RECOMMENDATION_DEFINITIONS", "state": "FAILED",
               "imported": 0, "skipped": 0, "failed": 0, "total": 1, "errorMessages": []}


def test_silent_failed_summary_is_an_error():
    recommendation_import_problems = _ri().recommendation_import_problems
    result = {"state": "FINISHED", "errorCode": "NONE", "operationSummaries": [SILENT_FAIL]}
    problems = recommendation_import_problems(result, 1)
    assert problems and "FAILED" in problems[0]


def test_import_result_rules():
    recommendation_import_problems = _ri().recommendation_import_problems
    ok = {"contentType": "RECOMMENDATION_DEFINITIONS", "state": "FINISHED",
          "imported": 2, "skipped": 0, "failed": 0, "total": 2, "errorMessages": []}
    assert recommendation_import_problems({"state": "FINISHED", "operationSummaries": [ok]}, 2) == []
    assert recommendation_import_problems({"state": "FINISHED", "operationSummaries": [ok]}, 3)
    # imported + skipped short of total (one neither imported nor skipped).
    short = dict(ok, imported=1, skipped=0)
    assert recommendation_import_problems({"state": "FINISHED", "operationSummaries": [short]}, 2)
    assert recommendation_import_problems({"state": "FINISHED", "operationSummaries": []}, 2)
    assert recommendation_import_problems({"state": "FAILED", "operationSummaries": [ok]}, 2)


def test_sync_exits_nonzero_on_silent_failed_import(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps(import_summary=SILENT_FAIL)
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 1
    assert "state 'FAILED'" in err
    # The alert that needs the recommendation is not sent.
    assert fake.sent("POST", "/api/alertdefinitions") == []
    assert fake.sent("PUT", "/api/alertdefinitions") == []
    assert "did not install" in err


# ---------------------------------------------------------------------------
# 3. Import zip shape and per-recommendation verification
# ---------------------------------------------------------------------------

def test_import_zip_shape_and_verify(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=TWO_RECS))
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    with zipfile.ZipFile(io.BytesIO(fake.imported_zip)) as z:
        names = set(z.namelist())
        assert names == {MARKER, "configuration.json", "recommendationdefs.xml"}
        assert z.read(MARKER).decode() == OWNER
        assert json.loads(z.read("configuration.json")) == {"recommendations": 2, "type": "CUSTOM"}
        xml = z.read("recommendationdefs.xml").decode()
    assert f'key="{K1}"' in xml and f'key="{K2}"' in xml and "<alertContent>" in xml
    gets = [p for m, p, _ in fake.calls if m == "GET" and p.startswith("/api/recommendations/")]
    assert sorted(gets) == sorted([f"/api/recommendations/{K1}", f"/api/recommendations/{K2}"])
    assert f"imported  {K1}  {R1}" in out and f"imported  {K2}  {R2}" in out


def test_verify_404_after_import_is_an_error(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps()
    orig = fake._do_import

    def lose_it(kw):
        r = orig(kw)
        fake.recs.pop(K1, None)
        return r
    fake._do_import = lose_it
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "answers 404" in err
    assert fake.sent("POST", "/api/alertdefinitions") == []


# ---------------------------------------------------------------------------
# 4. recommendationPriorityMap on POST and PUT
# ---------------------------------------------------------------------------

def test_map_on_post(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=TWO_RECS))
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    (body,) = fake.sent("POST", "/api/alertdefinitions")
    assert body["states"][0]["recommendationPriorityMap"] == {K2: 1, K1: 2}
    assert "id" not in body
    assert f"created   {ALERT_ID}  [VCF CF] Probe Alert  recommendations: 2 attached" in out


def test_map_on_put(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=TWO_RECS))
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"severity": "WARNING"}]}
    fake = FakeOps(alerts=[existing])
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    (body,) = fake.sent("PUT", "/api/alertdefinitions")
    assert body["id"] == ALERT_ID
    assert body["states"][0]["recommendationPriorityMap"] == {K2: 1, K1: 2}
    assert f"updated   {ALERT_ID}" in out


def test_priority_gap_refused_before_sending(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 2}]))
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "start at 1" in err
    assert fake.sent("POST", "/api/alertdefinitions") == []
    assert fake.imported_zip is None


def test_legacy_inline_recommendations_refused(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"description": "do a thing"}]))
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "legacy" in err
    assert fake.sent("POST", "/api/alertdefinitions") == []


def test_to_wire_without_map_refuses_alert_with_recommendations(repo):
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    ad = load_file(p)
    with pytest.raises(AlertValidationError):
        ad.to_wire({SYM: SYM_ID})


# ---------------------------------------------------------------------------
# 5. No recommendations: no map, and stale attachments detached out loud
# ---------------------------------------------------------------------------

def test_alert_without_recommendations_syncs_with_no_map(repo, monkeypatch, capsys):
    """Decision: the YAML owns the attachment. An alert without
    recommendations sends no map (the server's own "none attached" shape),
    and nothing is imported."""
    _write_alert(repo, _alert_doc())
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    (body,) = fake.sent("POST", "/api/alertdefinitions")
    assert "recommendationPriorityMap" not in body["states"][0]
    assert fake.imported_zip is None
    assert "recommendations: none" in out


def test_put_detaching_unowned_recommendation_is_reported(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc())
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"severity": "WARNING",
                            "recommendationPriorityMap": {UI_KEY: 1}}]}
    fake = FakeOps(alerts=[existing], recs={UI_KEY: "ui"})
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    (body,) = fake.sent("PUT", "/api/alertdefinitions")
    assert "recommendationPriorityMap" not in body["states"][0]
    assert f"detached  {UI_KEY}  from [VCF CF] Probe Alert" in out


# ---------------------------------------------------------------------------
# 6. Read-back mismatch exits non-zero
# ---------------------------------------------------------------------------

def test_readback_missing_map_exits_nonzero(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=TWO_RECS))

    def strip(a):
        a = json.loads(json.dumps(a))
        a["states"][0].pop("recommendationPriorityMap", None)
        return a
    fake = FakeOps(readback_override=strip)
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1
    assert "not attached" in err and K1 in err


def test_readback_different_priority_exits_nonzero(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=TWO_RECS))

    def swap(a):
        a = json.loads(json.dumps(a))
        a["states"][0]["recommendationPriorityMap"] = {K1: 1, K2: 2}
        return a
    fake = FakeOps(readback_override=swap)
    rc = _run_sync(monkeypatch, fake)
    assert rc == 1
    assert "priority differs" in capsys.readouterr().err


def test_priority_map_mismatch_absent_key_is_empty():
    priority_map_mismatch = _ri().priority_map_mismatch
    assert priority_map_mismatch({}, {"states": [{"severity": "WARNING"}]}) is None
    assert priority_map_mismatch(None, {"states": [{}]}) is None
    assert priority_map_mismatch({K1: 1}, {"states": [{}]})
    assert priority_map_mismatch({}, {"states": [{"recommendationPriorityMap": {K1: 1}}]})
    assert priority_map_mismatch({}, {})


# ---------------------------------------------------------------------------
# 7. Delete order: alert, then each owned recommendation, never forced
# ---------------------------------------------------------------------------

def test_delete_order_and_no_force(repo, monkeypatch, capsys):
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1, K2: 2, UI_KEY: 3}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a", K2: "b", UI_KEY: "c"}, referenced={K2})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert"])
    out, err = capsys.readouterr()
    assert rc == 0, err
    deletes = [p for m, p, _ in fake.calls if m == "DELETE"]
    assert deletes == [f"/api/alertdefinitions/{ALERT_ID}",
                       f"/api/recommendations/{K1}", f"/api/recommendations/{K2}"]
    # K1 deleted and confirmed gone; K2 kept (another alert uses it);
    # the UI recommendation is not the factory's and is not touched.
    assert K1 not in fake.recs and K2 in fake.recs and UI_KEY in fake.recs
    assert f"deleted   {K1}" in out
    assert "kept: another alert still uses it (referenced by Other)" in out
    assert "not a recommendation the factory defines" in out


def test_delete_never_sends_force(repo, monkeypatch):
    fake = FakeOps(recs={K1: "a"})
    c = _client(fake)
    seen = []
    orig = fake.request

    def spy(method, url, **kw):
        seen.append((url, kw.get("params")))
        return orig(method, url, **kw)
    fake.request = spy
    c.delete_recommendation(K1)
    assert seen and all("force" not in url and not params for url, params in seen)


def test_delete_survivor_is_an_error(repo, monkeypatch, capsys):
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a"})
    orig = fake._route

    def sticky(method, path, kw):
        if method == "DELETE" and path.startswith("/api/recommendations/"):
            fake.calls.append((method, path, None))
            return _Resp(204)
        return orig(method, path, kw)
    fake._route = sticky
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert"])
    assert rc == 1
    assert "still on the instance" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Bundle sync shares the path
# ---------------------------------------------------------------------------

def test_bundle_handler_installs_bundle_recommendations(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    recs = load_recommendations(repo / "content" / "recommendations")
    fake = FakeOps()
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().sync_loaded([load_file(p)], [str(p)], object(),
                                         recommendations=recs)
    statuses = {i.name: i.status for i in result.items}
    assert all(s == "ok" for s in statuses.values()), result.items
    # install_all: both bundle recommendations are imported, one attached.
    with zipfile.ZipFile(io.BytesIO(fake.imported_zip)) as z:
        xml = z.read("recommendationdefs.xml").decode()
    assert K1 in xml and K2 in xml
    (body,) = fake.sent("POST", "/api/alertdefinitions")
    assert body["states"][0]["recommendationPriorityMap"] == {K1: 1}


def test_bundle_syncer_passes_recommendations_and_stops_warning(repo, monkeypatch, capsys):
    from vcfcf_packaging.handler import SyncResult
    from vcfcf_packaging.syncer import sync_bundle

    sym = repo / "content" / "symptoms" / "s.yaml"
    sym.parent.mkdir(parents=True)
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    manifest = repo / "bundles" / "b.yaml"
    manifest.parent.mkdir()
    manifest.write_text(yaml.safe_dump({
        "name": "b", "description": "d",
        "alerts": ["content/alerts/a.yaml"],
        "recommendations": ["content/recommendations/one.yaml"],
    }))
    got = {}

    class _H:
        content_type, sync_order = "alerts", 6

        def sync_loaded(self, items, paths, session, recommendations=None):
            got["recs"] = [r.name for r in recommendations]
            return SyncResult(content_type="alerts")

    rc = sync_bundle(manifest.relative_to(repo), handlers=[_H()], session=object())
    out = capsys.readouterr().out
    assert rc == 0
    assert got["recs"] == [R1]
    assert "'recommendations'" not in out


# ---------------------------------------------------------------------------
# Review round (framework-reviewer, 2026-12-14)
# ---------------------------------------------------------------------------

def _skipped_summary(n):
    return {"contentType": "RECOMMENDATION_DEFINITIONS", "state": "FINISHED",
            "imported": 0, "skipped": n, "failed": 0, "total": n, "errorMessages": []}


def test_b1_skipped_reimport_still_updates_the_alert(repo, monkeypatch, capsys):
    """Re-import of unchanged text may answer skipped (unmeasured): a WARN,
    the keys are read back, and the alert is still PUT."""
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "already there"},
                   import_summary=_skipped_summary(1))
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert "WARN     recommendation import: 1 of 1 skipped" in out
    (body,) = fake.sent("PUT", "/api/alertdefinitions")
    assert body["states"][0]["recommendationPriorityMap"] == {K1: 1}


def test_b1_skipped_but_absent_is_an_error(repo, monkeypatch, capsys):
    """The read-back, not the counters, decides presence."""
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps(import_summary=_skipped_summary(1))
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "answers 404" in err
    assert fake.sent("POST", "/api/alertdefinitions") == []


def test_b1_failed_counter_and_shortfall_are_errors():
    rip = _ri().recommendation_import_problems
    base = dict(_skipped_summary(2), imported=1, skipped=1)
    assert rip({"state": "FINISHED", "operationSummaries": [base]}, 2) == []
    assert rip({"state": "FINISHED", "operationSummaries": [dict(base, failed=1, total=3)]}, 3)
    assert rip({"state": "FINISHED", "operationSummaries": [dict(base, skipped=0)]}, 2)


def test_w1_bykey_500_after_import_is_an_error_naming_the_status(repo, monkeypatch, capsys):
    """Only 200 and 404 are measured answers; a 500 is neither present nor
    absent and is reported as an error naming it."""
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps(bykey_status=500)
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "answered 500" in err
    assert fake.sent("POST", "/api/alertdefinitions") == []


def test_w1_delete_404_after_delete_is_success(repo, monkeypatch, capsys):
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert"])
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert K1 not in fake.recs and f"deleted   {K1}" in out


def test_w1_delete_500_on_reread_is_an_error_not_gone(repo, monkeypatch, capsys):
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a"}, bykey_status=500)
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert"])
    out, err = capsys.readouterr()
    assert rc == 1 and "answered 500" in err
    assert f"deleted   {K1}" not in out


def _validate(capsys):
    rc = alerts_cli.main(["validate"])
    out, err = capsys.readouterr()
    return rc, err


def test_w2_validate_warns_on_inline_recommendations(repo, capsys):
    _write_alert(repo, _alert_doc(recs=[{"description": "do a thing"}]))
    rc, err = _validate(capsys)
    assert rc == 0
    assert "WARN: sync will refuse:" in err and "inline" in err


def test_w2_validate_warns_on_priority_gap(repo, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 2}]))
    rc, err = _validate(capsys)
    assert rc == 0 and "WARN: sync will refuse:" in err and "start at 1" in err


def test_w2_validate_warns_on_builtin_reference(repo, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": "Restart the VM", "priority": 1}]))
    rc, err = _validate(capsys)
    assert rc == 0 and "WARN: sync will refuse:" in err and "built-in" in err


def test_w2_validate_warns_on_bare_id(repo, capsys):
    (repo / "content" / "recommendations" / "one.yaml").write_text(yaml.safe_dump(
        {"name": R1, "description": "x", "adapter_kind": "VMWARE", "id": "probe346bare"}))
    _write_alert(repo, _alert_doc())
    rc, err = _validate(capsys)
    assert rc == 0 and "WARN: sync will refuse:" in err and "probe346bare" in err


def test_w2_validate_is_quiet_on_clean_alerts(repo, capsys):
    _write_alert(repo, _alert_doc(recs=TWO_RECS))
    rc, err = _validate(capsys)
    assert rc == 0 and "sync will refuse" not in err


def test_w3_key_attached_to_foreign_alert_is_refused(repo, monkeypatch, capsys):
    """A factory key already used by a non-factory alert (a stock key the
    baseline does not cover) is not imported, and the alert needing it is
    not sent."""
    _write_alert(repo, _alert_doc(recs=TWO_RECS))
    stock = {"id": "AlertDefinition-stock-1", "name": "Host has too few CPUs",
             "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[stock], recs={K1: "stock text"})
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1
    assert "Host has too few CPUs" in err and "would rewrite" in err
    with zipfile.ZipFile(io.BytesIO(fake.imported_zip)) as z:
        xml = z.read("recommendationdefs.xml").decode()
    assert K1 not in xml and K2 in xml
    assert fake.recs[K1] == "stock text"
    assert fake.sent("POST", "/api/alertdefinitions") == []


def test_w3_key_on_factory_alert_is_fine(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    other = {"id": "AlertDefinition-x", "name": "[VCF CF] Other Alert",
             "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[other], recs={K1: "a"})
    rc = _run_sync(monkeypatch, fake)
    assert rc == 0, capsys.readouterr().err


def test_w4_bundle_uninstall_deletes_alert_and_owned_recommendations(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=TWO_RECS))
    recs = load_recommendations(repo / "content" / "recommendations")
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K2: 1, K1: 2}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a", K2: "b"}, referenced={K2})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().delete([str(p)], object(), force=True, recommendations=recs)
    assert all(i.status == "ok" for i in result.items), result.items
    assert ALERT_ID not in fake.alerts
    assert K1 not in fake.recs and K2 in fake.recs
    deletes = [q for m, q, _ in fake.calls if m == "DELETE"]
    assert deletes[0] == f"/api/alertdefinitions/{ALERT_ID}"
    assert all("force" not in q for q in deletes)


def test_w4_syncer_uninstall_passes_bundle_recommendations(repo, monkeypatch, capsys):
    from vcfcf_packaging.handler import DeleteResult
    from vcfcf_packaging.syncer import uninstall_bundle

    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    manifest = repo / "bundles" / "b.yaml"
    manifest.parent.mkdir()
    manifest.write_text(yaml.safe_dump({
        "name": "b", "description": "d",
        "alerts": ["content/alerts/a.yaml"],
        "recommendations": ["content/recommendations/one.yaml"],
    }))
    got = {}

    class _H:
        content_type, sync_order = "alerts", 6

        def delete(self, names, session, force=False, recommendations=None):
            got["recs"] = [r.id for r in recommendations]
            return DeleteResult(content_type="alerts")

    from vcfcf_packaging.syncer import load_sharing_manifests
    rel = manifest.relative_to(repo)
    rc = uninstall_bundle(rel, handlers=[_H()], session=object(),
                          all_bundles=load_sharing_manifests(rel))
    assert rc == 0 and got["recs"] == [K1]


def test_n1_bundle_missing_reference_names_the_manifest(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps()
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().sync_loaded([load_file(p)], [str(p)], object(),
                                         recommendations=[])
    msgs = " ".join(i.message for i in result.items if i.status == "failed")
    assert "bundle manifest" in msgs and "not in recommendations/" not in msgs


def test_n2_failed_import_with_key_attached_leaves_attachment(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "old"},
                   import_summary=dict(SILENT_FAIL))
    rc = _run_sync(monkeypatch, fake)
    assert rc == 1
    assert fake.sent("PUT", "/api/alertdefinitions") == []
    assert fake.alerts[ALERT_ID]["states"][0]["recommendationPriorityMap"] == {K1: 1}


# ---------------------------------------------------------------------------
# Every state, not states[0] (Codex review of PR #388)
# ---------------------------------------------------------------------------

def test_factory_alerts_write_one_state(repo):
    """The read-back's single-state rule rests on this."""
    p = _write_alert(repo, _alert_doc(recs=TWO_RECS))
    recs = load_recommendations(repo / "content" / "recommendations")
    wire = load_file(p).to_wire({SYM: SYM_ID}, {r.name: r for r in recs})
    assert len(wire["states"]) == 1


def test_w3_key_in_second_state_of_foreign_alert_is_refused(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    stock = {"id": "AlertDefinition-stock-2", "name": "Host CPU stock alert",
             "states": [{"severity": "WARNING"},
                        {"severity": "CRITICAL", "recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[stock], recs={K1: "stock text"})
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "Host CPU stock alert" in err and "would rewrite" in err
    assert fake.imported_zip is None
    assert fake.recs[K1] == "stock text"
    assert fake.sent("POST", "/api/alertdefinitions") == []


def test_readback_with_two_states_is_a_mismatch(repo, monkeypatch, capsys):
    """A first state that matches must not hide a second state."""
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))

    def add_state(a):
        a = json.loads(json.dumps(a))
        a["states"].append({"severity": "CRITICAL", "recommendationPriorityMap": {K2: 1}})
        return a
    fake = FakeOps(readback_override=add_state)
    rc = _run_sync(monkeypatch, fake)
    err = capsys.readouterr().err
    assert rc == 1 and "2 states" in err


def test_detach_reports_keys_from_every_prior_state(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc())
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"severity": "WARNING"},
                           {"severity": "CRITICAL", "recommendationPriorityMap": {UI_KEY: 1}}]}
    fake = FakeOps(alerts=[existing], recs={UI_KEY: "ui"})
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert f"detached  {UI_KEY}  from [VCF CF] Probe Alert" in out


def test_delete_removes_recommendation_attached_only_in_later_state(repo, monkeypatch, capsys):
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"severity": "WARNING", "recommendationPriorityMap": {K1: 1}},
                           {"severity": "CRITICAL", "recommendationPriorityMap": {K2: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a", K2: "b"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert"])
    assert rc == 0, capsys.readouterr().err
    assert K1 not in fake.recs and K2 not in fake.recs


def test_bundle_uninstall_removes_recommendation_in_later_state(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=TWO_RECS))
    recs = load_recommendations(repo / "content" / "recommendations")
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"severity": "WARNING"},
                           {"severity": "CRITICAL", "recommendationPriorityMap": {K2: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K2: "b"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().delete([str(p)], object(), recommendations=recs)
    assert all(i.status == "ok" for i in result.items), result.items
    assert K2 not in fake.recs


# ---------------------------------------------------------------------------
# Bundle uninstall mirrors bundle install (Codex review of PR #388, round 2)
# ---------------------------------------------------------------------------

def _uninstall(repo, monkeypatch, fake, alert_paths):
    recs = load_recommendations(repo / "content" / "recommendations")
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().delete([str(p) for p in alert_paths], object(),
                                    recommendations=recs)
    return {i.name: (i.status, i.message) for i in result.items}


def test_uninstall_removes_unattached_manifest_recommendation(repo, monkeypatch):
    """Two manifest recommendations, one attached: both go."""
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a", K2: "b"})
    items = _uninstall(repo, monkeypatch, fake, [p])
    assert all(st == "ok" for st, _ in items.values()), items
    assert K1 not in fake.recs and K2 not in fake.recs
    assert items[f"recommendation {K2}"] == ("ok", "deleted")
    assert all("force" not in q for m, q, _ in fake.calls if m == "DELETE")


def test_uninstall_with_alert_already_gone_still_removes_recommendations(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=TWO_RECS))
    fake = FakeOps(recs={K1: "a", K2: "b"})
    items = _uninstall(repo, monkeypatch, fake, [p])
    assert items["[VCF CF] Probe Alert"][0] == "skipped"
    assert K1 not in fake.recs and K2 not in fake.recs
    assert items[f"recommendation {K1}"] == ("ok", "deleted")


def test_uninstall_keeps_manifest_recommendation_used_elsewhere(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    existing = {"id": ALERT_ID, "name": "[VCF CF] Probe Alert",
                "states": [{"recommendationPriorityMap": {K1: 1}}]}
    fake = FakeOps(alerts=[existing], recs={K1: "a", K2: "b"}, referenced={K2})
    items = _uninstall(repo, monkeypatch, fake, [p])
    assert K2 in fake.recs
    st, msg = items[f"recommendation {K2}"]
    assert st == "ok" and msg.startswith("kept") and "Other" in msg


def test_uninstall_reports_already_absent_recommendation(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps(recs={K1: "a"})
    items = _uninstall(repo, monkeypatch, fake, [p])
    assert items[f"recommendation {K2}"] == ("ok", "already absent")
    assert ("DELETE", f"/api/recommendations/{K2}", None) not in fake.calls


def test_uninstall_survivor_is_a_failure(repo, monkeypatch):
    p = _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]))
    fake = FakeOps(recs={K1: "a", K2: "b"})
    orig = fake._route

    def sticky(method, path, kw):
        if method == "DELETE" and path.startswith("/api/recommendations/"):
            fake.calls.append((method, path, None))
            return _Resp(204)
        return orig(method, path, kw)
    fake._route = sticky
    items = _uninstall(repo, monkeypatch, fake, [p])
    assert items[f"recommendation {K1}"][0] == "failed"


# ---------------------------------------------------------------------------
# A refused alert orphans no recommendation (live run of #388, 2026-12-14:
# six Synology alerts refused for symptoms not on the instance, their six
# recommendations imported anyway and left attached to nothing)
# ---------------------------------------------------------------------------

MISSING_SYM = "[VCF CF] Probe Symptom Not On Instance"


def _alert_missing_symptom(name="[VCF CF] Probe Alert Two", recs=None):
    doc = _alert_doc(name=name, recs=recs)
    doc["symptom_sets"]["sets"][0]["symptoms"] = [{"name": MISSING_SYM}]
    return doc


def _imported_keys(fake):
    if fake.imported_zip is None:
        return set()
    with zipfile.ZipFile(io.BytesIO(fake.imported_zip)) as z:
        xml = z.read("recommendationdefs.xml").decode()
    return {k for k in (K1, K2) if k in xml}


def test_alert_with_missing_symptom_does_not_import_its_recommendation(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]), "a.yaml")
    _write_alert(repo, _alert_missing_symptom(recs=[{"name": R2, "priority": 1}]), "b.yaml")
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    out, err = capsys.readouterr()
    assert rc == 1                                  # the refused alert is a failure
    assert _imported_keys(fake) == {K1}             # the syncable alert still gets its own
    assert K2 not in fake.recs
    (body,) = fake.sent("POST", "/api/alertdefinitions")
    assert body["name"] == "[VCF CF] Probe Alert"
    assert MISSING_SYM in err and "[VCF CF] Probe Alert Two" in err
    assert f"skipped   {K2}  {R2}  not imported: only [VCF CF] Probe Alert Two uses it" in out


def test_every_alert_refused_imports_nothing(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_missing_symptom(recs=[{"name": R2, "priority": 1}]), "b.yaml")
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    assert rc == 1
    assert fake.imported_zip is None
    assert ("POST", "/api/content/operations/import", None) not in fake.calls
    assert fake.sent("POST", "/api/alertdefinitions") == []


def test_recommendation_shared_with_a_syncable_alert_is_still_imported(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_doc(recs=[{"name": R1, "priority": 1}]), "a.yaml")
    _write_alert(repo, _alert_missing_symptom(recs=[{"name": R1, "priority": 1}]), "b.yaml")
    fake = FakeOps()
    rc = _run_sync(monkeypatch, fake)
    out = capsys.readouterr().out
    assert rc == 1
    assert _imported_keys(fake) == {K1}
    assert "not imported" not in out


def test_bundle_sync_skips_recommendation_only_a_refused_alert_uses(repo, monkeypatch):
    """Bundle sync installs every manifest recommendation, except one only
    refused alerts use; an unreferenced one is still installed."""
    a = _write_alert(repo, _alert_doc(), "a.yaml")
    b = _write_alert(repo, _alert_missing_symptom(recs=[{"name": R2, "priority": 1}]), "b.yaml")
    recs = load_recommendations(repo / "content" / "recommendations")
    fake = FakeOps()
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().sync_loaded([load_file(a), load_file(b)], [str(a), str(b)],
                                         object(), recommendations=recs)
    items = {i.name: (i.status, i.message) for i in result.items}
    assert _imported_keys(fake) == {K1}            # R1: listed, used by no alert
    st, msg = items[f"recommendation {R2} ({K2})"]
    assert st == "warn" and "not imported" in msg
    assert items["[VCF CF] Probe Alert Two"][0] == "failed"
    assert items["[VCF CF] Probe Alert"][0] == "ok"


def test_delete_removes_recommendations_of_an_alert_not_on_the_instance(repo, monkeypatch, capsys):
    """How an orphan left by an earlier sync is removed: delete by the alert's
    name, which is not on the instance; its YAML names the recommendation."""
    _write_alert(repo, _alert_missing_symptom(recs=TWO_RECS), "b.yaml")
    fake = FakeOps(recs={K1: "orphan"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert Two"])
    out, err = capsys.readouterr()
    assert rc == 0, err
    assert K1 not in fake.recs
    assert f"deleted   {K1}" in out and f"absent    {K2}" in out
    assert all("force" not in q for m, q, _ in fake.calls if m == "DELETE")


def test_delete_orphan_kept_when_another_alert_uses_it(repo, monkeypatch, capsys):
    _write_alert(repo, _alert_missing_symptom(recs=[{"name": R1, "priority": 1}]), "b.yaml")
    fake = FakeOps(recs={K1: "x"}, referenced={K1})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert Two"])
    assert rc == 0 and K1 in fake.recs
    assert "kept" in capsys.readouterr().out


def test_delete_unknown_alert_still_not_found(repo, monkeypatch, capsys):
    fake = FakeOps(recs={K1: "x"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] No Such Alert"])
    assert rc == 1 and "not found" in capsys.readouterr().err
    assert K1 in fake.recs


def test_alert_refused_in_plan_does_not_import_its_resolvable_recommendation(repo, monkeypatch):
    """W2 (framework review): an alert refused before the symptom check (a
    reference the manifest does not define) still names, through its other
    references, recommendations only it uses; they are not imported."""
    a = _write_alert(repo, _alert_doc(), "a.yaml")
    b = _write_alert(repo, _alert_doc(name="[VCF CF] Probe Alert Two", recs=[
        {"name": R2, "priority": 1}, {"name": "[VCF CF] Not In Manifest", "priority": 2}]),
        "b.yaml")
    recs = [r for r in load_recommendations(repo / "content" / "recommendations")]
    fake = FakeOps()
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    result = AlertsHandler().sync_loaded([load_file(a), load_file(b)], [str(a), str(b)],
                                         object(), recommendations=recs)
    items = {i.name: (i.status, i.message) for i in result.items}
    assert _imported_keys(fake) == {K1}            # R1: listed, no alert uses it
    assert K2 not in fake.recs
    st, msg = items[f"recommendation {R2} ({K2})"]
    assert st == "warn" and "[VCF CF] Probe Alert Two" in msg
    assert items["[VCF CF] Probe Alert Two"][0] == "failed"


def test_delete_absent_alert_with_absent_recommendations_is_not_found(repo, monkeypatch, capsys):
    """N1: nothing on the instance and nothing done is still "not found"."""
    _write_alert(repo, _alert_missing_symptom(recs=TWO_RECS), "b.yaml")
    fake = FakeOps(recs={})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    rc = alerts_cli.main(["delete", "[VCF CF] Probe Alert Two"])
    err = capsys.readouterr().err
    assert rc == 1 and "not found: [VCF CF] Probe Alert Two" in err and "already absent" in err
    assert not [c for c in fake.calls if c[0] == "DELETE"]
