"""Recommendations in the bundle installers (issue #393).

Before template 2027-01-01-3 a bundle's zip carried its recommendations only
in the drag-drop AlertContent.xml: install.py and install.ps1 created the
alert without them (measured on 9.1.1: ``storage-path-monitoring`` installed
its alert with no ``[VCF CF] Investigate Storage Path Degradation``). Now:

1. The builder ships ``content/recommendations.json`` and the key of every
   recommendation an alert references, and refuses a bundle whose alert
   names a recommendation it does not carry.
2. Both installers import the recommendations by content zip (the only path
   that keeps the key), attach them through ``recommendationPriorityMap``,
   read each key and each attachment back, and never report an alert whose
   recommendations did not install as installed.
3. Uninstall deletes only the recommendations the bundle owns, unforced.

Every scenario runs through install.py and, under PowerShell, through
install.ps1's own functions (``tests/fixtures/install_ps1_recs_inuse_harness.ps1``),
natively and with the Windows PowerShell 5.1 JSON emulation; the printed
lines, the recorded warnings and the Suite API calls must match. No live
instance: every answer is scripted. The live proof is in
``knowledge/context/wire-formats/recommendation_sync_wire_format.md``.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ps_runner import ps_exe, run_ps_file  # noqa: E402,F401  (ps_exe is a fixture)

TEMPLATES = SRC / "vcfcf_packaging" / "templates"
INSTALL_PY = TEMPLATES / "install.py"
INSTALL_PS1 = TEMPLATES / "install.ps1"
HARNESS = Path(__file__).resolve().parent / "fixtures" / "install_ps1_recs_inuse_harness.ps1"

needs_pwsh = pytest.mark.usefixtures("ps_exe")
BOTH_PARSERS = pytest.mark.parametrize("emulate51", [False, True], ids=["native", "emulate-5.1"])

KEY = "Recommendation-df-VMWARE-Investigate_Storage_Path_Degradation"
KEY2 = "Recommendation-df-VMWARE-Second_Step"
REC = "[VCF CF] Investigate Storage Path Degradation"
REC2 = "[VCF CF] Second Step"
ALERT = "[VCF CF] Storage Path Inconsistency in Cluster"
SYMPTOM = "[VCF CF] Cluster Storage Paths Inconsistent"
REC_PATH = "/api/recommendations/" + KEY
REC2_PATH = "/api/recommendations/" + KEY2


@pytest.fixture(scope="module")
def install_mod():
    spec = importlib.util.spec_from_file_location("_install_template_recs", INSTALL_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_recs"] = mod
    spec.loader.exec_module(mod)
    mod._RealClient = mod.Client   # the fakes subclass it while Client is replaced
    return mod


# --- scripted Suite API, shared with test_install_in_use_check.py -------------------

class Resp:
    def __init__(self, status, body):
        self.status_code = int(status)
        self._body = body
        self.headers = {}

    @property
    def text(self):
        if self._body is None:
            return ""
        return self._body if isinstance(self._body, str) else json.dumps(self._body)

    def json(self):
        return json.loads(self.text)


class Script:
    """``"<METHOD> <path>" -> [{status, body}, ...]`` consumed in order, the
    last answer repeating; an unscripted call fails the test. The harness
    reads the same table."""

    def __init__(self, routes):
        self.routes = routes
        self.cursor = {}
        self.calls = []

    def answer(self, method, path, body=None):
        self.calls.append((method, path, body))
        key = f"{method} {path}"
        assert key in self.routes, f"no scripted answer for {key!r}"
        answers = self.routes[key]
        i = self.cursor.get(key, 0)
        self.cursor[key] = i + 1
        a = answers[min(i, len(answers) - 1)]
        return Resp(a["status"], a.get("body"))

    def log(self, method, path):
        self.calls.append((method, path, None))


def fake_client(mod, script, scenario, sent_zips=None):
    class Fake(getattr(mod, "_RealClient", mod.Client)):
        def __init__(self):  # no network, no credentials
            pass

        def _req(self, method, path, **kw):
            return script.answer(method, path, kw.get("json"))

        def authenticate(self):
            script.log("AUTH", "token")

        def import_content_zip(self, zip_bytes, label):
            if sent_zips is not None:
                sent_zips.append(zip_bytes)
            script.log("IMPORT", label)
            return scenario.get("import_result")

        def export_zip(self, scope, content_types, label, timeout_s=180):
            script.log("EXPORT", f"{scope} {','.join(content_types)}")
            if scenario.get("export_error"):
                raise RuntimeError(scenario["export_error"])
            return Path(scenario["export_zip"]).read_bytes()

        def server_time_ms(self):
            return scenario.get("now_ms")

    return Fake()


def run_harness(tmp_path, scenario, emulate51=False, expect_rc=0):
    """(stdout lines, out.json or None, [(method, path, body), ...])."""
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps(dict(scenario, emulate51=emulate51)), encoding="utf-8")
    proc = run_ps_file(HARNESS, [INSTALL_PS1, scen, out])
    assert proc.returncode == expect_rc, f"rc {proc.returncode}:\n{proc.stdout}\n{proc.stderr}"
    calls = []
    calls_file = Path(str(out) + ".calls")
    for line in calls_file.read_text(encoding="utf-8-sig").splitlines():
        if line.strip():
            row = json.loads(line)
            body = json.loads(row["body"]) if row.get("body") else None
            calls.append((row["method"], row["path"], body))
    result = json.loads(out.read_text(encoding="utf-8-sig")) if out.exists() else None
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip() and ln != "HARNESS DONE"]
    return lines, result, calls


def flag_neutral(lines):
    """install.py names its flag --force, install.ps1 -Force; nothing else in
    a compared line differs."""
    return [ln.replace("--force", "-Force") for ln in lines]


def call_shape(calls, skip=("UI",)):
    """Calls as (method, path), without the /ui/ ones: the template's UI
    functions are stubbed at different depths in the two languages."""
    return [(m, p) for m, p, _ in calls if m not in skip]


# --- bundle fixtures -----------------------------------------------------------------

def rec_entry(key=KEY, name=REC, text="<p>Check the paths.</p>"):
    elem = ET.Element("Recommendation", {"key": key})
    ET.SubElement(elem, "Description").text = text
    return {"key": key, "name": name, "xml": ET.tostring(elem, encoding="unicode")}


def alert_entry(name=ALERT, recs=((REC, 1, KEY),), symptom=SYMPTOM):
    return {
        "name": name, "description": "d", "adapter_kind": "VMWARE",
        "resource_kind": "ClusterComputeResource", "type": 18, "sub_type": 18,
        "wait_cycles": 1, "cancel_cycles": 1, "criticality": "WARNING", "impact_badge": "RISK",
        "symptom_sets": {"operator": "ALL", "sets": [
            {"defined_on": "SELF", "operator": "ALL", "symptoms": [{"name": symptom}]}]},
        "recommendations": [{"name": n, "priority": p, "key": k} for n, p, k in recs],
    }


def write_bundle(root: Path, alerts=None, recs=None, items=None, **manifest_extra) -> Path:
    """A bundle directory as the builder lays it out."""
    d = root / "bundles" / "b"
    (d / "content").mkdir(parents=True, exist_ok=True)
    content = {}
    if alerts is not None:
        (d / "content" / "alerts.json").write_text(json.dumps(alerts), encoding="utf-8")
        content["alerts"] = {"file": "content/alerts.json",
                             "items": [{"name": a["name"]} for a in alerts]}
    if recs is not None:
        (d / "content" / "recommendations.json").write_text(json.dumps(recs), encoding="utf-8")
        content["recommendations"] = {
            "file": "content/recommendations.json",
            "items": items if items is not None else [{"name": r["name"], "key": r["key"]} for r in recs]}
    manifest = {"name": "b", "display_name": "Probe Bundle", "description": "", "content": content}
    manifest.update(manifest_extra)
    (d / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
    return d


def ok(body=None, status=200):
    return [{"status": status, "body": body}]


def alert_list(*alerts):
    return ok({"alertDefinitions": list(alerts), "pageInfo": {"totalCount": len(alerts)}})


SYMPTOMS = ok({"symptomDefinitions": [{"name": SYMPTOM, "id": "SymptomDefinition-1"}],
               "pageInfo": {"totalCount": 1}})


def import_ok(n=1, **over):
    summary = {"type": "import", "imported": n, "skipped": 0, "failed": 0, "total": n,
               "contentType": "RECOMMENDATION_DEFINITIONS", "state": "FINISHED",
               "infoMessages": [], "errorMessages": []}
    summary.update(over)
    return {"state": "FINISHED", "errorCode": "NONE", "operationSummaries": [summary]}


def read_back(pmap, alert_id="AlertDefinition-1"):
    state = {"severity": "WARNING"}
    if pmap is not None:
        state["recommendationPriorityMap"] = pmap
    return ok({"id": alert_id, "name": ALERT, "states": [state]})


def py_install(mod, bundle_dir, scenario, capsys):
    script = Script(scenario["routes"])
    sent = []
    ctx = {
        "bundle_dir": bundle_dir,
        "manifest": json.loads((bundle_dir / "bundle.json").read_text(encoding="utf-8")),
        "client": fake_client(mod, script, scenario, sent),
        "marker": "marker.v1", "owner_id": "owner-1",
        "warnings": [], "advisories": [], "unconfirmed": [],
    }
    capsys.readouterr()
    mod._install_alerts(ctx)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    return {"lines": lines, "warnings": ctx["warnings"], "advisories": ctx["advisories"]}, script.calls, sent


def both_install(mod, tmp_path, capsys, scenario, bundle_dir, emulate51):
    """Run one install scenario through both installers and require the same
    lines, warnings, advisories and Suite API calls. Returns install.py's."""
    scenario = dict(scenario, mode="install", bundle_dir=str(bundle_dir))
    got, calls, sent = py_install(mod, bundle_dir, scenario, capsys)
    _, ps, ps_calls = run_harness(tmp_path, scenario, emulate51)
    ps_lines = [ln for block in ps["lines"] for ln in block.splitlines() if ln.strip()]
    assert ps_lines == got["lines"]
    assert ps["warnings"] == got["warnings"]
    assert ps["advisories"] == got["advisories"]
    assert call_shape(ps_calls) == call_shape(calls)
    # What each alert write carried for its recommendations.
    def maps(cs):
        return [(m, b.get("name"), (b.get("states") or [{}])[0].get("recommendationPriorityMap"))
                for m, p, b in cs if m in ("POST", "PUT") and p == "/api/alertdefinitions"]
    assert maps(ps_calls) == maps(calls)
    got["calls"] = calls
    got["sent"] = sent
    got["ps_zip"] = Path(str(tmp_path / "out.json") + ".import.zip")
    return got


# --- 1. the builder ships what the installers need ----------------------------------

def _loaded_bundle():
    from vcfcf_core.alerts.loader import AlertDef, Recommendation, RecommendationRef
    rec = Recommendation(REC, "<p>One & two</p>\nline", "VMWARE")
    alert = SimpleNamespace(
        name=ALERT, description="d", adapter_kind="VMWARE", resource_kind="ClusterComputeResource",
        type=18, sub_type=18, wait_cycles=1, cancel_cycles=1, criticality="WARNING",
        impact_badge="RISK", symptom_sets={}, recommendations=[RecommendationRef(REC, 1)],
        inline_recommendations=0, source_path="a.yaml")
    alert.recommendation_priority_map = lambda m, source=None: AlertDef.recommendation_priority_map(
        alert, m, source)
    return rec, alert


def test_builder_payloads_carry_keys_and_the_rendered_element():
    from vcfcf_core.alerts.render import render_alert_content_xml
    from vcfcf_core.packaging import assembly

    rec, alert = _loaded_bundle()
    assert rec.id == KEY
    payload = assembly._render_alerts_payload([alert], [rec])
    assert payload[0]["recommendations"] == [{"name": REC, "priority": 1, "key": KEY}]
    recs = assembly._render_recommendations_payload([rec])
    assert [(r["key"], r["name"]) for r in recs] == [(KEY, REC)]
    # The element is the one the factory's own renderer writes for the key.
    factory = ET.fromstring(render_alert_content_xml([], [], recommendations=[rec]).split("?>", 1)[1])
    want = factory.find("Recommendations/Recommendation")
    mine = ET.fromstring(recs[0]["xml"])
    assert mine.attrib == want.attrib == {"key": KEY}
    assert mine.find("Description").text == want.find("Description").text == "<p>One & two</p>\nline"
    assert assembly._recommendation_items([rec]) == [{"name": REC, "key": KEY}]


def test_builder_marks_a_stock_key():
    from vcfcf_core.alerts.loader import Recommendation
    from vcfcf_core.packaging import assembly

    stock = Recommendation("Add CPU", "d", "VMWARE", explicit_id="Recommendation-df-VMWARE-AddCPUToHost")
    assert assembly._recommendation_items([stock]) == [
        {"name": "Add CPU", "key": "Recommendation-df-VMWARE-AddCPUToHost", "stock": True}]


def test_builder_refuses_when_the_stock_baseline_does_not_load(monkeypatch):
    """Review N4: an item left unmarked would be deleted by a third-party
    uninstall, so an unloadable baseline refuses the build, as a
    BundleValidationError (not a traceback). A bundle without
    recommendations does not need the baseline here."""
    from vcfcf_core.alerts.loader import Recommendation
    from vcfcf_core.packaging import assembly
    from vcfcf_core.packaging.loader import BundleValidationError
    from vcfcf_core.stock_ids import guard

    def broken(path=None):
        raise guard.StockIdBaselineError("stock_ids_baseline.json: not JSON")
    monkeypatch.setattr(guard, "load_baseline", broken)
    assert assembly._recommendation_items([]) == []
    with pytest.raises(BundleValidationError) as exc:
        assembly._recommendation_items([Recommendation(REC, "d", "VMWARE")])
    assert str(exc.value) == ("cannot mark the bundle's recommendations against the stock-content "
                              "baseline: stock_ids_baseline.json: not JSON")


def test_builder_refuses_an_alert_naming_a_recommendation_the_bundle_lacks():
    """The installer has no name lookup for recommendations: a reference it
    cannot resolve to a key would ship the alert without it, silently."""
    from vcfcf_core.alerts.loader import AlertValidationError
    from vcfcf_core.packaging import assembly

    _, alert = _loaded_bundle()
    with pytest.raises(AlertValidationError) as exc:
        assembly._render_alerts_payload([alert], [])
    assert REC in str(exc.value) and "this bundle's recommendations" in str(exc.value)


def test_built_zip_of_a_real_bundle(tmp_path, install_mod):
    """storage-path-monitoring, the bundle #393 was measured on, built from
    the tree: the zip carries the recommendation, its key on the alert, and
    the installer's import zip holds what the factory's own sync would send."""
    from vcfcf_core.alerts.recommendation_import import build_recommendation_import_zip
    from vcfcf_alerts.loader import load_recommendation_file
    from vcfcf_packaging.builder import build_bundle

    out = build_bundle(REPO_ROOT / "bundles" / "storage-path-monitoring.yaml", tmp_path,
                       live_describe=False)
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
        base = "bundles/storage-path-monitoring/"
        assert base + "content/recommendations.json" in names
        manifest = json.loads(z.read(base + "bundle.json"))
        recs = json.loads(z.read(base + "content/recommendations.json"))
        alerts = json.loads(z.read(base + "content/alerts.json"))
    assert manifest["content"]["recommendations"] == {
        "file": "content/recommendations.json", "items": [{"name": REC, "key": KEY}]}
    assert alerts[0]["recommendations"] == [{"name": REC, "priority": 1, "key": KEY}]
    rec = load_recommendation_file(
        REPO_ROOT / "content" / "recommendations" / "investigate_storage_path_degradation.yaml")
    mine = install_mod._build_recommendations_zip(recs, "marker.v1", "owner-1")
    theirs = build_recommendation_import_zip([rec], "owner-1", "marker.v1")

    def parsed(blob):
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            root = ET.fromstring(z.read("recommendationdefs.xml"))
            return (sorted(z.namelist()), json.loads(z.read("configuration.json")),
                    z.read("marker.v1").decode(),
                    [(r.get("key"), r.find("Description").text) for r in root.iter("Recommendation")])
    assert parsed(mine) == parsed(theirs)


# --- 2. pure rules, both installers -------------------------------------------------

PURE_CASES = [
    {"id": "map", "fn": "priority_map", "known": [KEY, KEY2],
     "alert": alert_entry(recs=((REC, 1, KEY), (REC2, 2, KEY2)))},
    {"id": "map-equal-priorities", "fn": "priority_map", "known": [KEY, KEY2],
     "alert": alert_entry(recs=((REC, 1, KEY), (REC2, 1, KEY2)))},
    {"id": "map-none", "fn": "priority_map", "known": [KEY], "alert": alert_entry(recs=())},
    {"id": "map-gap", "fn": "priority_map", "known": [KEY, KEY2],
     "alert": alert_entry(recs=((REC, 1, KEY), (REC2, 3, KEY2)))},
    {"id": "map-from-2", "fn": "priority_map", "known": [KEY], "alert": alert_entry(recs=((REC, 2, KEY),))},
    {"id": "map-unknown-key", "fn": "priority_map", "known": [KEY2], "alert": alert_entry()},
    {"id": "map-no-key", "fn": "priority_map", "known": [KEY],
     "alert": dict(alert_entry(), recommendations=[{"name": REC, "priority": 1}])},
    {"id": "map-twice", "fn": "priority_map", "known": [KEY],
     "alert": alert_entry(recs=((REC, 1, KEY), (REC, 1, KEY)))},
    {"id": "map-zero", "fn": "priority_map", "known": [KEY], "alert": alert_entry(recs=((REC, 0, KEY),))},
    {"id": "map-text-priority", "fn": "priority_map", "known": [KEY],
     "alert": alert_entry(recs=((REC, "1", KEY),))},
    {"id": "map-quote-in-name", "fn": "priority_map", "known": [],
     "alert": alert_entry(recs=(("It's here", 1, KEY),))},
    # Review N3: keys are case-sensitive in both installers.
    {"id": "map-keys-differ-in-case", "fn": "priority_map", "known": [KEY, KEY.lower()],
     "alert": alert_entry(recs=((REC, 1, KEY), (REC2, 2, KEY.lower())))},
    {"id": "same", "fn": "mismatch", "sent": {KEY: 1},
     "alert": {"states": [{"recommendationPriorityMap": {KEY: 1}}]}},
    {"id": "same-empty", "fn": "mismatch", "sent": {}, "alert": {"states": [{"severity": "INFO"}]}},
    {"id": "missing", "fn": "mismatch", "sent": {KEY: 1, KEY2: 2},
     "alert": {"states": [{"recommendationPriorityMap": {KEY2: 2}}]}},
    {"id": "extra", "fn": "mismatch", "sent": {},
     "alert": {"states": [{"recommendationPriorityMap": {KEY: 1}}]}},
    {"id": "priority-differs", "fn": "mismatch", "sent": {KEY: 1},
     "alert": {"states": [{"recommendationPriorityMap": {KEY: 2}}]}},
    {"id": "two-states", "fn": "mismatch", "sent": {KEY: 1},
     "alert": {"states": [{"recommendationPriorityMap": {KEY: 1}}, {"severity": "INFO"}]}},
    {"id": "no-states", "fn": "mismatch", "sent": {KEY: 1}, "alert": {"name": "x"}},
    {"id": "attached", "fn": "attached",
     "alert": {"states": [{"recommendationPriorityMap": {KEY: 1}},
                          {"recommendationPriorityMap": {KEY: 1, KEY2: 2}}, {"severity": "INFO"}]}},
    {"id": "attached-none", "fn": "attached", "alert": {"states": [{"severity": "INFO"}]}},
    {"id": "drop", "fn": "drop", "recs": [rec_entry(), rec_entry(KEY2, REC2), rec_entry("K3", "Unused")],
     "refs": {"Sent": [KEY], "Refused B": [KEY, KEY2], "Refused A": [KEY2]}, "sendable": ["Sent"]},
    {"id": "drop-nothing", "fn": "drop", "recs": [rec_entry()], "refs": {"Sent": [KEY]},
     "sendable": ["Sent"]},
    {"id": "xml", "fn": "rec_xml", "recs": [rec_entry(text="<p>a & b</p>\nline"), rec_entry(KEY2, REC2)]},
    {"id": "factory", "fn": "factory_name", "name": "[VCF CF] x"},
    {"id": "factory-legacy", "fn": "factory_name", "name": "[VCF Content Factory] x"},
    {"id": "factory-no-space", "fn": "factory_name", "name": "[VCF CF]x"},
    {"id": "factory-no", "fn": "factory_name", "name": "Vendor thing"},
    {"id": "factory-case", "fn": "factory_name", "name": "[vcf cf] x"},
]


def _py_pure(mod, c):
    try:
        if c["fn"] == "priority_map":
            m = mod._alert_priority_map(c["alert"], set(c["known"]))
            return {"ok": [[k, v] for k, v in m.items()]}
        if c["fn"] == "mismatch":
            return {"ok": mod._priority_map_mismatch(c["sent"], c["alert"])}
        if c["fn"] == "attached":
            return {"ok": sorted(mod._attached_recommendation_keys(c["alert"]))}
        if c["fn"] == "drop":
            keep, skipped = mod._recs_drop_refused_only(
                c["recs"], {k: set(v) for k, v in c["refs"].items()}, set(c["sendable"]))
            return {"ok": {"keep": [r["key"] for r in keep],
                           "skipped": [[r["key"], users] for r, users in skipped]}}
        if c["fn"] == "rec_xml":
            blob = mod._build_recommendations_zip(c["recs"], "m", "o")
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                return {"ok": z.read("recommendationdefs.xml").decode("utf-8")}
        if c["fn"] == "factory_name":
            return {"ok": mod._is_factory_name(c["name"])}
    except ValueError as exc:
        return {"error": str(exc)}
    raise AssertionError(c["fn"])


def test_pure_rules_install_py(install_mod):
    got = {c["id"]: _py_pure(install_mod, c) for c in PURE_CASES}
    assert got["map"] == {"ok": [[KEY, 1], [KEY2, 2]]}
    assert got["map-equal-priorities"] == {"ok": [[KEY, 1], [KEY2, 1]]}
    assert got["map-none"] == {"ok": []}
    assert got["map-keys-differ-in-case"] == {"ok": [[KEY, 1], [KEY.lower(), 2]]}
    assert got["map-gap"] == {"error": "recommendation priorities [1, 3] must start at 1 and leave no gap"}
    assert "must start at 1" in got["map-from-2"]["error"]
    for cid in ("map-unknown-key", "map-no-key"):
        assert got[cid] == {"error": f"recommendation {REC!r} is not in this bundle's recommendations"}
    assert "referenced twice" in got["map-twice"]["error"]
    for cid in ("map-zero", "map-text-priority"):
        assert "not a whole number from 1" in got[cid]["error"]
    assert got["map-quote-in-name"]["error"].startswith('recommendation "It\'s here" ')
    assert got["same"] == got["same-empty"] == {"ok": None}
    assert got["missing"]["ok"] == (
        f'recommendationPriorityMap read back {{"{KEY2}": 2}}, sent {{"{KEY}": 1, "{KEY2}": 2}}')
    assert got["extra"]["ok"] == f'recommendationPriorityMap read back {{"{KEY}": 1}}, sent {{}}'
    assert "read back" in got["priority-differs"]["ok"]
    assert got["two-states"]["ok"] == "the read-back alert has 2 state(s), the installer writes one"
    assert got["no-states"]["ok"] == "the read-back alert has 0 state(s), the installer writes one"
    assert got["attached"] == {"ok": sorted([KEY, KEY2])} and got["attached-none"] == {"ok": []}
    # A recommendation only refused alerts use is dropped; one a sent alert
    # also uses, or no alert uses, stays.
    assert got["drop"] == {"ok": {"keep": [KEY, "K3"], "skipped": [[KEY2, ["Refused A", "Refused B"]]]}}
    assert got["drop-nothing"] == {"ok": {"keep": [KEY], "skipped": []}}
    root = ET.fromstring(got["xml"]["ok"].split("?>", 1)[1])
    assert [(r.get("key"), r.find("Description").text) for r in root.iter("Recommendation")] == [
        (KEY, "<p>a & b</p>\nline"), (KEY2, "<p>Check the paths.</p>")]
    assert [got[c]["ok"] for c in ("factory", "factory-legacy", "factory-no-space", "factory-no",
                                   "factory-case")] == [True, True, False, False, False]


@needs_pwsh
@BOTH_PARSERS
def test_pure_rules_install_ps1_matches(tmp_path, install_mod, emulate51):
    _, ps, _ = run_harness(tmp_path, {"mode": "pure", "cases": PURE_CASES}, emulate51)
    for c in PURE_CASES:
        want = _py_pure(install_mod, c)
        got = ps[c["id"]]
        if c["fn"] == "attached":
            got = {"ok": sorted(got["ok"])}
        assert got == want, c["id"]


def test_the_two_templates_state_the_same_constants():
    py = INSTALL_PY.read_text(encoding="utf-8")
    ps = INSTALL_PS1.read_text(encoding="utf-8")
    assert '_REC_CONTENT_TYPE = "RECOMMENDATION_DEFINITIONS"' in py
    assert '$script:RecContentType = "RECOMMENDATION_DEFINITIONS"' in ps
    assert '_REC_MEMBER = "recommendationdefs.xml"' in py and '$script:RecMember = "recommendationdefs.xml"' in ps
    for text in (py, ps):
        assert "/api/recommendations/" in text


# --- 3. install, both installers ----------------------------------------------------

def _create_routes(**over):
    routes = {
        "GET /api/symptomdefinitions": SYMPTOMS,
        "GET /api/alertdefinitions": alert_list(),
        "GET " + REC_PATH: ok({"id": KEY}),
        "POST /api/alertdefinitions": ok({"id": "AlertDefinition-1"}, 201),
        "GET /api/alertdefinitions/AlertDefinition-1": read_back({KEY: 1}),
    }
    routes.update(over)
    return routes


@needs_pwsh
@BOTH_PARSERS
def test_install_creates_the_alert_with_its_recommendation(tmp_path, install_mod, capsys, emulate51):
    bundle = write_bundle(tmp_path, [alert_entry()], [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(), "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"] == [
        "  OK  Imported 1 recommendation(s)",
        f"  OK  Recommendation present: {REC} ({KEY})",
        f"  OK  Created: {ALERT}",
        f"  OK  Recommendations attached to {ALERT}: 1",
    ]
    assert got["warnings"] == [] and got["advisories"] == []
    assert call_shape(got["calls"]) == [
        ("GET", "/api/symptomdefinitions"),
        ("GET", "/api/alertdefinitions"),          # who already uses these keys
        ("IMPORT", "recommendations"),
        ("GET", REC_PATH),                         # presence by key, not by counters
        ("GET", "/api/alertdefinitions"),          # upsert lookup
        ("POST", "/api/alertdefinitions"),
        ("GET", "/api/alertdefinitions/AlertDefinition-1"),   # the attachment, read back
    ]
    posted = [b for m, p, b in got["calls"] if m == "POST"][0]
    assert posted["states"][0]["recommendationPriorityMap"] == {KEY: 1}
    # Both installers sent the same import zip content.
    def parsed(blob):
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            root = ET.fromstring(z.read("recommendationdefs.xml"))
            return (sorted(z.namelist()), json.loads(z.read("configuration.json")),
                    z.read("marker.v1").decode(),
                    [(r.get("key"), r.find("Description").text) for r in root.iter("Recommendation")])
    assert parsed(got["sent"][0]) == parsed(got["ps_zip"].read_bytes()) == (
        ["configuration.json", "marker.v1", "recommendationdefs.xml"],
        {"recommendations": 1, "type": "CUSTOM"}, "owner-1", [(KEY, "<p>Check the paths.</p>")])


@needs_pwsh
@BOTH_PARSERS
def test_update_replaces_the_attachment_and_says_what_it_detached(tmp_path, install_mod, capsys, emulate51):
    """A PUT replaces the attachment with exactly the map sent, so a
    recommendation attached on the instance and not in the bundle goes, and
    the run says so (a line in the attention list, not a failure)."""
    other = "Recommendation-ud-11111111-2222-4333-8444-555555555555"
    existing = {"id": "AlertDefinition-1", "name": ALERT,
                "states": [{"recommendationPriorityMap": {KEY: 1, other: 2}}]}
    routes = _create_routes(**{"GET /api/alertdefinitions": alert_list(existing),
                               "PUT /api/alertdefinitions": ok({"id": "AlertDefinition-1"})})
    bundle = write_bundle(tmp_path, [alert_entry()], [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": routes, "import_result": import_ok()}, bundle, emulate51)
    note = (f"Alert '{ALERT}': recommendation {other} was attached on the instance "
            f"and is not in this bundle; the update detached it")
    assert got["lines"][2:] == [f"  OK  Updated: {ALERT}", f"  WARN  {note}",
                                f"  OK  Recommendations attached to {ALERT}: 1"]
    assert got["advisories"] == [note] and got["warnings"] == []
    put = [b for m, p, b in got["calls"] if m == "PUT"][0]
    assert put["id"] == "AlertDefinition-1"
    assert put["states"][0]["recommendationPriorityMap"] == {KEY: 1}


FAILURES = [
    # (id, route overrides, import result, expected lines after the fixed head, writes an alert)
    ("attachment-not-read-back",
     {"GET /api/alertdefinitions/AlertDefinition-1": read_back(None)}, import_ok(),
     [f"  OK  Created: {ALERT}",
      f"  WARN  Alert '{ALERT}': recommendationPriorityMap read back {{}}, sent {{\"{KEY}\": 1}}"], True),
    ("read-back-refused",
     {"GET /api/alertdefinitions/AlertDefinition-1": ok("nope", 500)}, import_ok(),
     [f"  OK  Created: {ALERT}",
      f"  WARN  Alert '{ALERT}': the read-back answered HTTP 500, so its recommendations are "
      f"not confirmed"], True),
    ("key-absent-after-import",
     {"GET " + REC_PATH: ok("", 404)}, import_ok(),
     [f"  WARN  Recommendation '{REC}' ({KEY}) is not on the instance after the import "
      f"(GET answered 404)",
      f"  WARN  Alert '{ALERT}' not installed: recommendation(s) {KEY} did not install"], False),
    ("key-read-fails",
     {"GET " + REC_PATH: ok("", 503)}, import_ok(),
     [f"  WARN  Recommendation '{REC}' ({KEY}) not confirmed: GET recommendation {KEY} answered "
      f"HTTP 503, neither 200 (present) nor 404 (absent)",
      f"  WARN  Alert '{ALERT}' not installed: recommendation(s) {KEY} did not install"], False),
    ("alert-create-refused",
     {"POST /api/alertdefinitions": ok('{"message":"bad"}', 400)}, import_ok(),
     [f"  WARN  Alert create failed for '{ALERT}' (400): {{\"message\":\"bad\"}}"], True),
]


@needs_pwsh
@BOTH_PARSERS
@pytest.mark.parametrize("case", FAILURES, ids=[c[0] for c in FAILURES])
def test_install_failures_are_errors_never_ok(tmp_path, install_mod, capsys, emulate51, case):
    _, over, result, tail, writes = case
    bundle = write_bundle(tmp_path, [alert_entry()], [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(**over), "import_result": result}, bundle, emulate51)
    assert got["lines"][0] == "  OK  Imported 1 recommendation(s)"
    assert got["lines"][-len(tail):] == tail
    assert got["warnings"], "a failure must reach the exit code (exit 2)"
    assert f"  OK  Recommendations attached to {ALERT}: 1" not in got["lines"]
    assert bool([c for c in got["calls"] if c[0] == "POST"]) is writes


@needs_pwsh
@BOTH_PARSERS
def test_a_failed_import_installs_no_alert_that_needs_it(tmp_path, install_mod, capsys, emulate51):
    """A key the importer refuses fails the whole file as state FAILED with
    failed=0. A key found afterwards would be an earlier install's, so it is
    not read back and the alert is not written."""
    failed = import_ok(imported=0, state="FAILED")
    bundle = write_bundle(tmp_path, [alert_entry()], [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(), "import_result": failed}, bundle, emulate51)
    assert got["lines"][0].startswith("  ERROR  IMPORT SHORTFALL: RECOMMENDATION_DEFINITIONS")
    assert got["lines"][-1] == (f"  WARN  Alert '{ALERT}' not installed: recommendation(s) "
                                f"{KEY} did not install")
    assert call_shape(got["calls"]) == [
        ("GET", "/api/symptomdefinitions"), ("GET", "/api/alertdefinitions"),
        ("IMPORT", "recommendations")]
    assert len(got["warnings"]) == 2


@needs_pwsh
@BOTH_PARSERS
def test_a_key_someone_else_uses_is_not_imported(tmp_path, install_mod, capsys, emulate51):
    """The import upserts by key (force=true): a key already attached to an
    alert that is not the factory's and not this bundle's is another
    author's recommendation, and importing would rewrite its text."""
    vendor = {"id": "AlertDefinition-9", "name": "Vendor Alert",
              "states": [{"recommendationPriorityMap": {KEY: 1}}]}
    ours = {"id": "AlertDefinition-8", "name": "[VCF CF] Another Factory Alert",
            "states": [{"recommendationPriorityMap": {KEY: 1}}]}
    routes = _create_routes(**{"GET /api/alertdefinitions": alert_list(vendor, ours)})
    bundle = write_bundle(tmp_path, [alert_entry()], [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": routes, "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"] == [
        f"  WARN  Recommendation '{REC}' ({KEY}) not imported: the key is already attached to "
        f"Vendor Alert, an alert this bundle does not define; importing would rewrite that "
        f"recommendation",
        f"  WARN  Alert '{ALERT}' not installed: recommendation(s) {KEY} did not install"]
    assert not [c for c in got["calls"] if c[0] in ("IMPORT", "POST", "PUT")]

    # A factory alert using the key is the factory's own: it imports.
    routes = _create_routes(**{"GET /api/alertdefinitions": alert_list(ours)})
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": routes, "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"][0] == "  OK  Imported 1 recommendation(s)" and got["warnings"] == []


@needs_pwsh
@BOTH_PARSERS
def test_the_collision_check_fails_closed(tmp_path, install_mod, capsys, emulate51):
    routes = _create_routes(**{"GET /api/alertdefinitions": ok("", 500)})
    bundle = write_bundle(tmp_path, [alert_entry()], [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": routes, "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"] == [
        "  WARN  Recommendations not imported: cannot check who already uses their keys "
        "(alert definition list answered HTTP 500). Nothing was sent",
        f"  WARN  Alert '{ALERT}' not installed: recommendation(s) {KEY} did not install"]
    assert not [c for c in got["calls"] if c[0] in ("IMPORT", "POST", "PUT")]


@needs_pwsh
@BOTH_PARSERS
def test_a_key_the_importer_refuses_is_never_sent(tmp_path, install_mod, capsys, emulate51):
    bare = "Investigate_Storage_Paths"
    bundle = write_bundle(tmp_path, [alert_entry(recs=((REC, 1, bare),))], [rec_entry(bare)])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(), "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"][0] == (
        f"  WARN  Recommendations not imported: key(s) {bare} have no Recommendation-df- or "
        f"Recommendation-ud- prefix, and a content import fails the whole file on such a key "
        f"while reporting failed=0. Nothing was sent")
    assert not [c for c in got["calls"] if c[0] in ("IMPORT", "POST", "PUT")]


@needs_pwsh
@BOTH_PARSERS
def test_a_priority_the_api_refuses_skips_the_alert_and_its_recommendation(
        tmp_path, install_mod, capsys, emulate51):
    """Priorities 1 and 3 are a 400 on the Suite API. The alert is refused
    before anything is imported, and the recommendation only it uses is not
    imported, so the refused alert leaves nothing behind."""
    alerts = [alert_entry(recs=((REC, 1, KEY), (REC2, 3, KEY2)))]
    bundle = write_bundle(tmp_path, alerts, [rec_entry(), rec_entry(KEY2, REC2)])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(), "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"] == [
        f"  WARN  Alert '{ALERT}' wire conversion failed: recommendation priorities [1, 3] must "
        f"start at 1 and leave no gap",
        f"  WARN  Recommendation '{REC}' ({KEY}) not imported: only {ALERT} uses it, and it is "
        f"not installed (above)",
        f"  WARN  Recommendation '{REC2}' ({KEY2}) not imported: only {ALERT} uses it, and it is "
        f"not installed (above)"]
    assert call_shape(got["calls"]) == [("GET", "/api/symptomdefinitions")]
    assert len(got["warnings"]) == 1


@needs_pwsh
@BOTH_PARSERS
def test_bundles_without_recommendations_install_as_before(tmp_path, install_mod, capsys, emulate51):
    bundle = write_bundle(tmp_path, [alert_entry(recs=())])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(), "import_result": None}, bundle, emulate51)
    assert got["lines"] == [f"  OK  Created: {ALERT}"]
    assert call_shape(got["calls"]) == [
        ("GET", "/api/symptomdefinitions"), ("GET", "/api/alertdefinitions"),
        ("POST", "/api/alertdefinitions")]
    posted = [b for m, p, b in got["calls"] if m == "POST"][0]
    assert "recommendationPriorityMap" not in posted["states"][0]


@needs_pwsh
@BOTH_PARSERS
def test_a_recommendation_no_alert_uses_still_installs(tmp_path, install_mod, capsys, emulate51):
    """A bundle lists it, so it ships: with no alerts at all the alerts step
    still runs (the registry's also-key) and imports it."""
    bundle = write_bundle(tmp_path, None, [rec_entry()])
    got = both_install(install_mod, tmp_path, capsys,
                       {"routes": _create_routes(), "import_result": import_ok()}, bundle, emulate51)
    assert got["lines"] == ["  OK  Imported 1 recommendation(s)",
                            f"  OK  Recommendation present: {REC} ({KEY})"]
    manifest = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    entry = [e for e in install_mod._CONTENT_REGISTRY if e["content_type"] == "alerts"][0]
    assert install_mod._bundle_runs_entry({"dir": bundle, "manifest": manifest}, entry)
    ps = INSTALL_PS1.read_text(encoding="utf-8")
    assert 'AlsoKeys       = @("recommendations")' in ps


# --- 4. uninstall, both installers --------------------------------------------------

def py_uninstall(mod, monkeypatch, capsys, scenario, bundle_dirs, ui=None):
    """Run install.py's _run_uninstall: (exit code or 'crash', lines, calls)."""
    script = Script(scenario.get("routes") or {})
    client = fake_client(mod, script, scenario)   # before Client is replaced: it subclasses it
    ui_client = ui(script) if ui else None
    monkeypatch.setattr(mod, "Client", lambda *a, **k: client)
    monkeypatch.setattr(mod, "UIClient", lambda *a, **k: ui_client)
    bundles = [{"slug": Path(d).name, "dir": Path(d),
                "manifest": json.loads((Path(d) / "bundle.json").read_text(encoding="utf-8"))}
               for d in bundle_dirs]
    capsys.readouterr()
    code = 0
    try:
        mod._run_uninstall(argparse.Namespace(force=bool(scenario.get("force"))),
                           "ops.example.test", "admin", "local", "not-a-credential", False, bundles)
    except SystemExit as exc:
        code = exc.code
    except RuntimeError as exc:
        code = f"crash: {exc}"
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    return code, lines, script.calls


def both_uninstall(mod, monkeypatch, tmp_path, capsys, scenario, bundle_dirs, expect, ui=None):
    scenario = dict(scenario, mode="uninstall", bundle_dirs=[str(d) for d in bundle_dirs],
                    force=bool(scenario.get("force")))
    code, lines, calls = py_uninstall(mod, monkeypatch, capsys, scenario, bundle_dirs, ui)
    assert code == expect, lines
    ps_lines, _, ps_calls = run_harness(tmp_path, scenario, expect_rc=expect)
    assert flag_neutral(ps_lines) == flag_neutral(lines)
    assert call_shape(ps_calls) == call_shape(calls)
    return lines, calls


def _rec_uninstall(tmp_path, items=None, **extra):
    return write_bundle(tmp_path, None, [rec_entry()], items, **extra)


@needs_pwsh
def test_uninstall_deletes_the_bundles_own_recommendation(tmp_path, install_mod, monkeypatch, capsys):
    routes = {"GET " + REC_PATH: [{"status": 200, "body": {"id": KEY}}, {"status": 404, "body": ""}],
              "DELETE " + REC_PATH: ok("", 204)}
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, {"routes": routes},
                                  [_rec_uninstall(tmp_path)], 0)
    assert f"  OK  Deleted: {REC}" in lines and lines[-1] == "Done. All content removed successfully."
    # Present, deleted without force, then confirmed gone.
    assert call_shape(calls) == [("AUTH", "token"), ("GET", REC_PATH), ("DELETE", REC_PATH),
                                 ("GET", REC_PATH)]


@needs_pwsh
def test_uninstall_keeps_a_recommendation_another_alert_uses(tmp_path, install_mod, monkeypatch, capsys):
    """The instance refuses the unforced delete and names the alerts; the
    uninstall never forces it (a forced delete leaves a dangling key in
    every alert that used it). Left on purpose: exit 3."""
    refusal = ('{"message":"Recommendation with id ' + KEY + ' is referenced by Alert '
               'Definition(s) [Other Alert, Third Alert] and cannot be deleted"}')
    routes = {"GET " + REC_PATH: ok({"id": KEY}), "DELETE " + REC_PATH: ok(refusal, 500)}
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, {"routes": routes},
                                  [_rec_uninstall(tmp_path)], 3)
    kept = (f"  KEPT  Recommendation '{REC}' ({KEY}): still used by alert definition(s) "
            f"Other Alert, Third Alert, which this uninstall does not remove")
    assert lines[-2:] == [
        "Done. NOTHING REMOVED: 1 item(s) were deliberately left on the instance (removed 0):", kept]
    assert [c for c in call_shape(calls) if c[0] == "DELETE"] == [("DELETE", REC_PATH)]
    # Nothing was sent with force: the one DELETE carries no query at all.
    assert "?" not in REC_PATH


OWNERSHIP = [
    # (id, items, manifest extra, force, exit, kept fragment or None, deletes)
    ("factory-bundle-unprefixed-name", [{"name": "Vendor advice", "key": KEY}], {}, False, 3,
     "a factory bundle deletes a recommendation only when its name carries the factory prefix", False),
    ("factory-bundle-unprefixed-name-forced", [{"name": "Vendor advice", "key": KEY}], {}, True, 3,
     "a factory bundle deletes a recommendation only when", False),
    ("third-party-stock-key", [{"name": "Vendor advice", "key": KEY, "stock": True}],
     {"factory_native": False}, False, 3, "its key is a VCF Operations stock recommendation key", False),
    ("third-party-stock-key-forced", [{"name": "Vendor advice", "key": KEY, "stock": True}],
     {"factory_native": False}, True, 0, None, True),
    ("third-party-own-key", [{"name": "Vendor advice", "key": KEY}],
     {"factory_native": False}, False, 0, None, True),
]


@needs_pwsh
@pytest.mark.parametrize("case", OWNERSHIP, ids=[c[0] for c in OWNERSHIP])
def test_uninstall_deletes_only_what_the_bundle_owns(tmp_path, install_mod, monkeypatch, capsys, case):
    _, items, extra, force, code, kept, deletes = case
    routes = {"GET " + REC_PATH: [{"status": 200, "body": {"id": KEY}}, {"status": 404, "body": ""}],
              "DELETE " + REC_PATH: ok("", 200)}
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys,
                                  {"routes": routes, "force": force},
                                  [_rec_uninstall(tmp_path, items, **extra)], code)
    assert bool([c for c in calls if c[0] == "DELETE"]) is deletes
    if kept:
        assert kept in lines[-1] and lines[-1].startswith("  KEPT  Recommendation 'Vendor advice'")
        assert not [c for c in calls if c[0] in ("GET", "DELETE")], "kept without touching the instance"
    else:
        assert "  OK  Deleted: Vendor advice" in lines


@needs_pwsh
def test_uninstall_reports_absent_and_failed_deletes(tmp_path, install_mod, monkeypatch, capsys):
    bundle = _rec_uninstall(tmp_path)
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys,
                              {"routes": {"GET " + REC_PATH: ok("", 404)}}, [bundle], 0)
    assert f"  WARN  Recommendation not found (already removed?): {REC}" in lines
    assert lines[-1] == "Done. All targeted content was already absent (1 item(s) not found)."

    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys,
                              {"routes": {"GET " + REC_PATH: ok({"id": KEY}),
                                          "DELETE " + REC_PATH: ok("", 503)}}, [bundle], 2)
    assert lines[-1] == (f"  WARN  Recommendation delete failed for '{REC}' ({KEY}): "
                         f"DELETE answered HTTP 503")

    # A 200 that deleted nothing is a failure, not a removal.
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys,
                              {"routes": {"GET " + REC_PATH: ok({"id": KEY}),
                                          "DELETE " + REC_PATH: ok("", 200)}}, [bundle], 2)
    assert lines[-1].endswith("DELETE answered success but it is still on the instance")

    # The presence read failing is a failure too, never "not found".
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys,
                                  {"routes": {"GET " + REC_PATH: ok("", 500)}}, [bundle], 2)
    assert "neither 200 (present) nor 404 (absent)" in lines[-1]
    assert not [c for c in calls if c[0] == "DELETE"]


def test_recommendations_uninstall_straight_after_alerts():
    """The instance refuses a recommendation an alert still uses, so the
    bundle's alerts go first."""
    import re
    py = INSTALL_PY.read_text(encoding="utf-8")
    ps = INSTALL_PS1.read_text(encoding="utf-8")
    assert re.search(r'"uninstall_fn": _uninstall_recommendations,.*?"uninstall_order": 36,', py, re.S)
    assert re.search(r'UninstallFn    = "Uninstall-Recommendations".*?UninstallOrder = 36', ps, re.S)
    assert "Symptom|Alert|Recommendation|Dashboard" in py and "Symptom|Alert|Recommendation|Dashboard" in ps
