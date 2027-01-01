"""The bundle uninstall's in-use check and /ui/ session handling.

In-use check (issue #396). VCF Operations deletes a view a dashboard or
report still uses, and a custom group a policy, a dashboard or another group
still uses, without a word: uninstalling
``vm-snapshot-inventory-dashboard`` would delete the view ``[VCF CF] Morning
Coffee`` also shows. Both installers now look first and leave the object,
naming who uses it, and the run exits 3. The referrers come from one
scope-ALL content export, believed only when it is whole; any doubt leaves
the object in place (fail closed).

/ui/ session. The uninstall's session is logged out on every way out of the
delete phase (an open session holds the account's slot), and "UI session
closed" is printed only when the logout answered 302.

Every scenario runs through install.py and, under PowerShell, install.ps1's
own functions (``tests/fixtures/install_ps1_recs_inuse_harness.ps1``); lines
and Suite API calls must match. No live instance; the live proof and the
wire findings are in ``knowledge/context/api-surface/content_in_use_discovery.md``.
"""
from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from ps_runner import ps_exe  # noqa: E402,F401  (fixture)
from test_install_recommendations import (  # noqa: E402,F401
    BOTH_PARSERS, INSTALL_PS1, INSTALL_PY, both_uninstall, call_shape, flag_neutral,
    install_mod, needs_pwsh, ok, py_uninstall, run_harness,
)

OWNER = "33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348"
OWNER2 = "0a0a0a0a-0000-4000-8000-00000000000b"
VIEW = "38957c6d-0f1d-432e-85fb-683272cf3383"
VIEW_FREE = "11111111-0000-4000-8000-000000000001"
VIEW_REPORT = "22222222-0000-4000-8000-000000000002"
D_COFFEE = "3e6bc8bb-6c54-412b-ba81-e48958e9c139"
D_OWN = "9c6a3e0a-2c1b-4d7e-9b0a-9f4b6a2e5d13"
D_GROUP = "44444444-0000-4000-8000-000000000004"
D_VM = "55555555-0000-4000-8000-000000000005"
D_RECENT = "66666666-0000-4000-8000-000000000006"
D_STALLED = "77777777-0000-4000-8000-000000000007"
D_OTHER_OWNER = "88888888-0000-4000-8000-000000000008"
NOW = 1_800_000_000_000
MIN = 60_000
GROUP_KIND = ["Container", "Environment"]


def _dash(did, name, *configs, **extra):
    d = {"id": did, "name": name, "importComplete": True, "entryKeys": None,
         "lastUpdateTime": NOW - 90 * 24 * 60 * MIN,
         "widgets": [{"type": "View", "config": c} for c in configs]}
    d.update(extra)
    return d


def _unbuilt(did, name, age_min, resources=()):
    return _dash(did, name, {}, importComplete=False, lastUpdateTime=NOW - age_min * MIN,
                 entryKeys={"resourceKind": [], "resource": [
                     {"name": n, "adapterKindKey": a, "resourceKindKey": r, "internalId": "x"}
                     for n, a, r in resources]})


#: The export's resource table of the first owner: a custom group and a VM
#: that share one name.
ENTRIES = {"resource": [
    {"internalId": "resource:id:3_::_", "name": "Group A", "adapterKindKey": "Container",
     "resourceKindKey": "Environment", "identifiers": []},
    {"internalId": "resource:id:4_::_", "name": "Group A", "adapterKindKey": "VMWARE",
     "resourceKindKey": "VirtualMachine", "identifiers": []},
]}

COFFEE = _dash(D_COFFEE, "[VCF CF] Morning Coffee", {"viewDefinitionId": VIEW.upper()},
               namePath="VCF Content Factory")
COFFEE["name"] = "VCF Content Factory/[VCF CF] Morning Coffee"
OWN = _dash(D_OWN, "[VCF CF] VM Snapshot Inventory", {"viewDefinitionId": VIEW})
ON_GROUP = _dash(D_GROUP, "Group Board", {"resource": {"resourceId": "resource:id:3_::_"}})
ON_VM = _dash(D_VM, "VM Board", {"resource": {"resourceId": "resource:id:4_::_"}})
OTHER_OWNER = _dash(D_OTHER_OWNER, "Someone Else's", {"viewDefinitionId": "99999999-9999-4999-8999-999999999999"})
BUILT = [COFFEE, OWN, ON_GROUP, ON_VM]

REPORTS_XML = (
    '<?xml version="1.0" encoding="UTF-8"?><Content><Reports>'
    '<ReportDef id="AAAAAAAA-0000-4000-8000-00000000000A"><Title>Snapshots &amp; Space</Title>'
    f'<Sections><Section><ContentType>View</ContentType><ContentKey>{VIEW_REPORT}</ContentKey>'
    '</Section></Sections></ReportDef>'
    '<ReportDef id="bbbbbbbb-0000-4000-8000-00000000000b"><Title>Plain</Title></ReportDef>'
    '</Reports></Content>')
REPORT_A = "aaaaaaaa-0000-4000-8000-00000000000a"


def export_zip(path: Path, owners=None, reports_xml=REPORTS_XML, cfg=None, raw_members=None) -> str:
    """A scope-ALL DASHBOARDS + REPORT_DEFINITIONS export as the product
    writes it; *cfg* overrides configuration.json keys (None drops one)."""
    owners = {OWNER: BUILT, OWNER2: [OTHER_OWNER]} if owners is None else owners
    config = {"dashboards": sum(len(v) for v in owners.values()),
              "dashboardsByOwner": [{"owner": o, "count": len(v)} for o, v in owners.items()],
              "reports": len(re.findall("<ReportDef ", reports_xml or "")), "type": "ALL"}
    for k, v in (cfg or {}).items():
        if v is None:
            config.pop(k, None)
        else:
            config[k] = v
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for owner, dashboards in owners.items():
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as iz:
                iz.writestr("dashboard/dashboard.json", json.dumps(
                    {"entries": ENTRIES if owner == OWNER else {}, "dashboards": dashboards,
                     "uuid": "x"}))
            z.writestr(f"dashboards/{owner}", inner.getvalue())
        if reports_xml is not None:
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as iz:
                iz.writestr("content.xml", reports_xml)
            z.writestr("reports.zip", inner.getvalue())
        z.writestr("usermappings.json", "{}")
        if "__drop__" not in (cfg or {}):
            z.writestr("configuration.json", json.dumps(config))
        for name, blob in (raw_members or {}).items():
            z.writestr(name, blob)
    path.write_bytes(buf.getvalue())
    return str(path)


# --- 1. reading the export ----------------------------------------------------------

def _export_cases(tmp_path):
    views = [VIEW, VIEW_FREE, VIEW_REPORT]
    groups = [{"name": "Group A", "kind": GROUP_KIND}, {"name": "Group A", "kind": None},
              {"name": "Group Z", "kind": GROUP_KIND}]
    base = {"fn": "export", "view_ids": views, "groups": groups[:1] + groups[2:], "skip": [],
            "now_ms": NOW}
    with_unbuilt = {OWNER: BUILT + [
        _unbuilt(D_RECENT, "Just Imported", 5, [("Group A", "Container", "Environment")]),
        _unbuilt(D_STALLED, "Never Built", 40 * 24 * 60, [("Group A", "VMWARE", "VirtualMachine")]),
    ], OWNER2: [OTHER_OWNER]}
    no_json = io.BytesIO()
    with zipfile.ZipFile(no_json, "w") as z:
        z.writestr("readme.txt", "x")
    return [
        dict(base, id="whole", zip=export_zip(tmp_path / "whole.zip"), exact=True),
        dict(base, id="own-removed", zip=export_zip(tmp_path / "own.zip"), exact=True,
             skip=[D_OWN, D_COFFEE, REPORT_A, D_GROUP]),
        dict(base, id="unbuilt", zip=export_zip(tmp_path / "unbuilt.zip", with_unbuilt), exact=True),
        dict(base, id="unbuilt-clock-unknown", zip=export_zip(tmp_path / "unbuilt2.zip", with_unbuilt),
             now_ms=None, exact=True),
        dict(base, id="name-only-kind", groups=[groups[1]], zip=export_zip(tmp_path / "k.zip"),
             exact=True),
        dict(base, id="no-reports", zip=export_zip(tmp_path / "nr.zip", reports_xml=None), exact=True),
        # Not whole: every one of these must refuse, never read as "no referrer".
        dict(base, id="total-short", exact=True,
             zip=export_zip(tmp_path / "t.zip", cfg={"dashboards": 6})),
        dict(base, id="owner-dropped", exact=True,
             zip=export_zip(tmp_path / "o.zip", {OWNER2: [OTHER_OWNER]},
                            cfg={"dashboards": 1, "dashboardsByOwner": [
                                {"owner": OWNER2, "count": 1}, {"owner": OWNER.upper(), "count": 4}]})),
        dict(base, id="reports-short", exact=True,
             zip=export_zip(tmp_path / "r.zip", cfg={"reports": 3})),
        dict(base, id="reports-null", exact=True,
             zip=export_zip(tmp_path / "rn.zip", reports_xml=None, cfg={"reports": "2"})),
        # Review W3: no report count is "reports were not exported", never zero.
        dict(base, id="reports-uncounted", exact=True,
             zip=export_zip(tmp_path / "ru.zip", reports_xml=None, cfg={"reports": None})),
        dict(base, id="reports-uncounted-with-zip", exact=True,
             zip=export_zip(tmp_path / "ruz.zip", cfg={"reports": None})),
        dict(base, id="no-count", exact=True,
             zip=export_zip(tmp_path / "nc.zip", cfg={"dashboards": None})),
        dict(base, id="count-not-whole", exact=True,
             zip=export_zip(tmp_path / "nw.zip", cfg={"dashboards": 5.5})),
        dict(base, id="another-scope", exact=True,
             zip=export_zip(tmp_path / "sc.zip", cfg={"type": "CUSTOM"})),
        dict(base, id="no-scope", exact=True,
             zip=export_zip(tmp_path / "ns.zip", cfg={"type": None})),
        dict(base, id="no-configuration", exact=False,
             zip=export_zip(tmp_path / "ncfg.zip", cfg={"__drop__": None})),
        dict(base, id="member-not-a-zip", exact=False,
             zip=export_zip(tmp_path / "m.zip", raw_members={"dashboards/zzzz": b"not a zip"},
                            cfg={"dashboards": 5})),
        dict(base, id="member-without-json", exact=False,
             zip=export_zip(tmp_path / "mj.zip", raw_members={"dashboards/zzzz": no_json.getvalue()},
                            cfg={"dashboards": 5})),
        dict(base, id="not-a-zip", exact=False, zip=_write(tmp_path / "bad.zip", b"<html>no</html>")),
    ]


def _write(path: Path, blob: bytes) -> str:
    path.write_bytes(blob)
    return str(path)


def _py_export(mod, c):
    try:
        data = mod._inuse_read_export(Path(c["zip"]).read_bytes())
    except ValueError as exc:
        return {"error": str(exc)}
    skip = set(c["skip"])
    recent, stalled = mod._inuse_unbuilt(data, skip, c["now_ms"])
    return {"ok": {
        "dashboards": [[d["id"], d["name"], d["unbuilt"], d["updated_ms"]] for d in data["dashboards"]],
        "reports": [[r["id"], r["name"]] for r in data["reports"]],
        "views": {v: mod._inuse_view_referrers(data, v, skip) for v in c["view_ids"]},
        "groups": {g["name"]: mod._inuse_group_dashboards(data, g["name"], skip, g["kind"])
                   for g in c["groups"]},
        "recent": recent, "stalled": stalled}}


def test_export_reader_install_py(tmp_path, install_mod):
    got = {c["id"]: _py_export(install_mod, c) for c in _export_cases(tmp_path)}
    whole = got["whole"]["ok"]
    assert [d[:2] for d in whole["dashboards"]] == [
        [D_COFFEE, "[VCF CF] Morning Coffee"], [D_OWN, "[VCF CF] VM Snapshot Inventory"],
        [D_GROUP, "Group Board"], [D_VM, "VM Board"], [D_OTHER_OWNER, "Someone Else's"]]
    assert whole["reports"] == [[REPORT_A, "Snapshots & Space"],
                                ["bbbbbbbb-0000-4000-8000-00000000000b", "Plain"]]
    # The id is matched whatever its case; a report counts like a dashboard.
    assert whole["views"] == {
        VIEW: ["dashboard '[VCF CF] Morning Coffee'", "dashboard '[VCF CF] VM Snapshot Inventory'"],
        VIEW_FREE: [], VIEW_REPORT: ["report 'Snapshots & Space'"]}
    # The group's own resource token, not the VM of the same name.
    assert whole["groups"] == {"Group A": ["dashboard 'Group Board'"], "Group Z": []}
    assert whole["recent"] == [] and whole["stalled"] == []
    # What this run removes is not a referrer.
    own = got["own-removed"]["ok"]
    assert own["views"] == {VIEW: [], VIEW_FREE: [], VIEW_REPORT: []}
    assert own["groups"] == {"Group A": [], "Group Z": []}
    # Without the group's kind the name alone matches (the safe direction).
    assert got["name-only-kind"]["ok"]["groups"] == {
        "Group A": ["dashboard 'Group Board'", "dashboard 'VM Board'"]}
    # An unbuilt dashboard names the resources it waits to bind; its age
    # splits still-building from never-built, and an unknown clock is recent.
    unbuilt = got["unbuilt"]["ok"]
    assert unbuilt["recent"] == ["Just Imported"] and unbuilt["stalled"] == ["Never Built"]
    assert unbuilt["groups"]["Group A"] == ["dashboard 'Group Board'", "dashboard 'Just Imported'"]
    assert got["unbuilt-clock-unknown"]["ok"]["recent"] == ["Just Imported", "Never Built"]
    assert got["no-reports"]["ok"]["reports"] == []

    p = "the content export is not whole: "
    assert got["total-short"] == {"error": p + "configuration.json counts 6 dashboard(s) and the zip holds 5"}
    assert got["owner-dropped"] == {"error": (
        p + f"configuration.json counts 4 dashboard(s) for owner {OWNER} and the zip holds 0 (an "
        "exporter that cannot read one dashboard drops every dashboard of its owner)")}
    assert got["reports-short"] == {"error": p + "configuration.json counts 3 report(s) and the zip holds 2"}
    no_count = {"error": p + "configuration.json does not say how many reports it exported"}
    assert got["reports-null"] == got["reports-uncounted"] == got["reports-uncounted-with-zip"] == no_count
    assert got["no-count"] == {"error": p + "configuration.json does not say how many dashboards it exported"}
    assert got["count-not-whole"] == got["no-count"]
    assert got["another-scope"] == got["no-scope"] == {"error": (
        p + "configuration.json does not say it is a scope-ALL export (another content export "
        "may have replaced this one)")}
    assert got["no-configuration"]["error"].startswith(p + "configuration.json does not read (")
    assert got["member-not-a-zip"]["error"].startswith(p + "dashboards/zzzz does not read (")
    assert got["member-without-json"]["error"].startswith(p + "dashboards/zzzz does not read (")
    assert got["not-a-zip"]["error"].startswith(p + "it does not open as a zip (")


def _comparable(result, exact):
    """An error's text up to the interpreter's own exception detail."""
    if "error" in result and not exact:
        return {"error": result["error"].split(" (", 1)[0]}
    return result


@needs_pwsh
@BOTH_PARSERS
def test_export_reader_install_ps1_matches(tmp_path, install_mod, emulate51):
    cases = _export_cases(tmp_path)
    _, ps, _ = run_harness(tmp_path, {"mode": "pure", "cases": cases}, emulate51)
    for c in cases:
        want = _comparable(_py_export(install_mod, c), c["exact"])
        assert _comparable(ps[c["id"]], c["exact"]) == want, c["id"]


# --- 1b. the export call itself: one "last export" for everyone ---------------------

class _R:
    def __init__(self, status, body=None, content=b""):
        self.status_code, self._body, self.content = status, body, content
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        return self._body


def _export_client(mod, monkeypatch, statuses, downloads):
    """A Client whose export status answers come from *statuses* (the last
    repeats) and whose zip downloads answer *downloads* in turn."""
    c = getattr(mod, "_RealClient", mod.Client).__new__(getattr(mod, "_RealClient", mod.Client))
    c.base = "https://ops.example.test/suite-api"
    calls = []
    state = {"s": 0, "d": 0}

    def _req(method, path, **kw):
        calls.append(f"{method} {path}")
        if method == "POST":
            return _R(202, {})
        i = min(state["s"], len(statuses) - 1)
        state["s"] += 1
        return statuses[i]

    class _S:
        def get(self, url, **kw):
            calls.append("DOWNLOAD")
            i = min(state["d"], len(downloads) - 1)
            state["d"] += 1
            return downloads[i]
    c._req, c._session = _req, _S()
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    return c, calls


_BEFORE = _R(200, {"state": "FINISHED", "startTime": 100, "id": "a"})
_MINE = _R(200, {"state": "FINISHED", "startTime": 200, "id": "b"})
_ZIP = _R(200, content=b"PK\t")


def test_export_download_is_retried(install_mod, monkeypatch):
    """The download answered 400 for a few seconds after the export reported
    FINISHED (9.1.1, 2027-01-01): tried _EXPORT_ZIP_TRIES times."""
    assert install_mod._EXPORT_ZIP_TRIES == 5
    c, calls = _export_client(install_mod, monkeypatch, [_BEFORE, _BEFORE, _MINE],
                              [_R(400), _R(400), _ZIP])
    assert c.export_zip("ALL", ["DASHBOARDS"], "in-use check export", 5) == b"PK\t"
    assert calls.count("DOWNLOAD") == 3
    assert calls[-1] == "GET /api/content/operations/export"

    c, calls = _export_client(install_mod, monkeypatch, [_BEFORE, _BEFORE, _MINE], [_R(404)])
    with pytest.raises(RuntimeError, match=r"^export zip download failed \(404\)$"):
        c.export_zip("ALL", ["DASHBOARDS"], "in-use check export", 5)
    assert calls.count("DOWNLOAD") == 5


@pytest.mark.parametrize("after", [
    _R(200, {"state": "FINISHED", "startTime": 300, "id": "c"}),
    _R(200, {"state": "RUNNING", "startTime": 200, "id": "b"}),
    _R(503),
], ids=["newer", "running", "status"])
def test_an_export_another_one_replaced_is_not_returned(install_mod, monkeypatch, after):
    """The bytes downloaded may be the other export's (another scope, other
    content types): a "no referrer" read from them would be a guess."""
    c, _ = _export_client(install_mod, monkeypatch, [_BEFORE, _BEFORE, _MINE, after], [_ZIP])
    with pytest.raises(RuntimeError) as exc:
        c.export_zip("ALL", ["DASHBOARDS"], "dashboard export", 5)
    assert str(exc.value) == ("dashboard export was replaced by another content export before it "
                              "could be read (the instance keeps one at a time)")


# --- 2. custom group referrers from the Suite API ----------------------------------

def _group(gid, name, policy=None, rules=None):
    g = {"id": gid, "resourceKey": {"name": name, "adapterKindKey": "Container",
                                    "resourceKindKey": "Environment"},
         "membershipDefinition": {"rules": rules or []}}
    if policy:
        g["policy"] = policy
    return g


def _relation(name):
    return [{"resourceKindKey": {"resourceKind": "VirtualMachine", "adapterKind": "VMWARE"},
             "relationshipConditionRules": [{"relation": "DESCENDANT", "name": name,
                                             "compareOperator": "EQUALS"}]}]


GROUPS = [
    _group("ga", "Group A", policy="pol-1"),
    _group("gb", "Group B"),
    _group("gc", "Group C", rules=_relation("Group B")),
    _group("gd", "Group D", rules=_relation("Group B Extended")),
    _group("ge", "Group E", rules=_relation("Group A") + _relation("GB")),
]
POLICIES = {"pol-1": "Prod Policy"}
GROUP_REST_CASES = [
    {"id": "policy", "fn": "group_rest", "groups": GROUPS, "policies": POLICIES, "id_": "ga",
     "name": "Group A", "removing": ["Group A"]},
    {"id": "policy-name-unknown", "fn": "group_rest", "groups": GROUPS, "policies": {}, "id_": "GA",
     "name": "Group A", "removing": ["Group A", "Group E"]},
    {"id": "other-group", "fn": "group_rest", "groups": GROUPS, "policies": POLICIES, "id_": "gb",
     "name": "Group B", "removing": ["Group B"]},
    {"id": "referrer-also-removed", "fn": "group_rest", "groups": GROUPS, "policies": POLICIES,
     "id_": "gb", "name": "Group B", "removing": ["Group B", "Group C"]},
    {"id": "by-id", "fn": "group_rest", "groups": GROUPS, "policies": POLICIES, "id_": "GB",
     "name": "Unrelated", "removing": []},
    {"id": "unused", "fn": "group_rest", "groups": GROUPS, "policies": POLICIES, "id_": "gd",
     "name": "Group D", "removing": ["Group D"]},
    # The documented limit: only the exact name (or the id) in a rule is a
    # hit. Another case of the name is not.
    {"id": "other-case", "fn": "group_rest", "groups": GROUPS, "policies": POLICIES, "id_": "zz",
     "name": "group b", "removing": []},
]


def _py_group_rest(mod, c):
    return {"ok": mod._inuse_group_rest_referrers(c["groups"], c["policies"], c["id_"], c["name"],
                                                  set(c["removing"]))}


def test_group_referrers_install_py(install_mod):
    got = {c["id"]: _py_group_rest(install_mod, c)["ok"] for c in GROUP_REST_CASES}
    assert got["policy"] == ["policy 'Prod Policy'", "custom group 'Group E'"]
    assert got["policy-name-unknown"] == ["policy 'pol-1'"]
    # The exact name only: "Group B Extended" is another group.
    assert got["other-group"] == ["custom group 'Group C'"]
    assert got["referrer-also-removed"] == []
    assert got["by-id"] == ["custom group 'Group E'"]
    assert got["unused"] == []
    assert got["other-case"] == []


@needs_pwsh
@BOTH_PARSERS
def test_group_referrers_install_ps1_matches(tmp_path, install_mod, emulate51):
    ps_cases = [{"id": c["id"], "fn": "group_rest", "groups": c["groups"],
                 "policies": c["policies"], "gid": c["id_"], "name": c["name"],
                 "removing": c["removing"]} for c in GROUP_REST_CASES]
    _, ps, _ = run_harness(tmp_path, {"mode": "pure", "cases": ps_cases}, emulate51)
    for c in GROUP_REST_CASES:
        assert ps[c["id"]] == _py_group_rest(install_mod, c), c["id"]


# --- 3. the uninstall leaves what is in use, and exits 3 ---------------------------

V_USED = "[VCF CF] VM Snapshot Inventory"
V_FREE = "[VCF CF] Unused View"


def write_bundle(root: Path, slug="b", views=(), groups=(), dashboards=(), reports=()) -> Path:
    d = root / "bundles" / slug
    d.mkdir(parents=True, exist_ok=True)
    content = {}
    if views:
        content["views"] = {"file": "content/views_content.xml",
                            "items": [{"uuid": u, "name": n} for n, u in views]}
    if groups:
        content["customgroups"] = {"file": "content/customgroup.json",
                                   "items": [{"name": n} for n in groups]}
    if dashboards:
        content["dashboards"] = {"file": "content/dashboard.json",
                                 "items": [{"uuid": u, "name": n} for n, u in dashboards]}
    if reports:
        content["reports"] = {"file": "content/reports_content.xml",
                              "items": [{"uuid": u, "name": n} for n, u in reports]}
    (d / "bundle.json").write_text(json.dumps(
        {"name": slug, "display_name": "Probe Bundle", "description": "", "content": content}),
        encoding="utf-8")
    return d


def make_ui(scenario):
    class UI:
        def __init__(self, script):
            self.script = script
            self.deleted = set()

        def login(self):
            self.script.log("UI", "login")

        def logout(self):
            self.script.log("UI", "logout")
            return scenario.get("logout", 302) == 302

        def list_views(self):
            self.script.log("UI", "list views")
            if scenario.get("views_crash"):
                raise RuntimeError("simulated crash in the delete phase")
            return scenario["views"]

        def list_dashboards(self):
            self.script.log("UI", "list dashboards")
            if scenario.get("dashboard_list_error"):
                raise RuntimeError(scenario["dashboard_list_error"])
            return [d for d in scenario["listed_dashboards"]
                    if str(d["id"]).lower() not in self.deleted]

        def delete_dashboards(self, dashboards):
            # Answers success whatever it did; "undeletable" ids stay listed.
            ids = [str(uid).lower() for uid, _ in dashboards]
            self.script.log("UI", "delete dashboards " + ",".join(ids))
            keep = {str(i).lower() for i in scenario.get("undeletable") or ()}
            self.deleted.update(i for i in ids if i not in keep)
            return 200

        def list_reports(self):
            self.script.log("UI", "list reports")
            return scenario.get("reports") or []

        def delete_reports(self, reports):
            self.script.log("UI", "delete reports")

        def delete_view(self, view_id, name):
            self.script.log("UI", f"delete view {view_id}")
    return UI


def _scenario(tmp_path, zip_name="e.zip", owners=None, **over):
    owners = {OWNER: [COFFEE, ON_GROUP, ON_VM], OWNER2: [OTHER_OWNER]} if owners is None else owners
    s = {
        "routes": {
            "GET /api/resources/groups": ok({"groups": GROUPS, "pageInfo": {"totalCount": len(GROUPS)}}),
            "GET /api/policies": ok({"policySummaries": [{"id": "pol-1", "name": "Prod Policy"}]}),
            "DELETE /api/resources/groups/gd": ok("", 200),
            "DELETE /api/resources/groups/ga": ok("", 200),
            "DELETE /api/resources/groups/gb": ok("", 200),
        },
        "views": [{"name": V_USED, "id": VIEW}, {"name": V_FREE, "id": VIEW_FREE}],
        "listed_dashboards": [{"id": d["id"].upper(), "name": d["name"]}
                              for ds in owners.values() for d in ds],
        "export_zip": export_zip(tmp_path / zip_name, owners),
        "now_ms": NOW, "logout": 302, "force": False,
    }
    s.update(over)
    return s


def _bundle(tmp_path):
    return write_bundle(tmp_path, views=[(V_USED, VIEW), (V_FREE, VIEW_FREE)],
                        groups=["Group A", "Group B", "Group D"])


def _ui_calls(calls):
    return [p for m, p, _ in calls if m == "UI"]


USED_BY_COFFEE = (f"  KEPT  View '{V_USED}': still used by dashboard '[VCF CF] Morning Coffee', which "
                  f"this uninstall does not remove; use --force to delete without this check")


@needs_pwsh
def test_uninstall_leaves_what_other_content_uses(tmp_path, install_mod, monkeypatch, capsys):
    """The evidence case: the view Morning Coffee also shows stays, its
    referrer named; what nothing uses is removed; the run exits 3."""
    s = _scenario(tmp_path)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                                  3, make_ui(s))
    kept = [
        USED_BY_COFFEE,
        "  KEPT  Custom group 'Group A': still used by policy 'Prod Policy', custom group "
        "'Group E', dashboard 'Group Board', which this uninstall does not remove; use --force "
        "to delete without this check",
        "  KEPT  Custom group 'Group B': still used by custom group 'Group C', which this "
        "uninstall does not remove; use --force to delete without this check",
    ]
    assert lines[-4:] == ["Done. 3 item(s) were deliberately left on the instance (removed 2):"] + kept
    assert f"  OK  Deleted: {V_FREE}" in lines and "  OK  Deleted: Group D" in lines
    assert "  OK  UI session closed" in lines
    # Only the unused view and group were deleted; one export served both checks.
    assert _ui_calls(calls) == ["login", "list views", "list dashboards",
                                f"delete view {VIEW_FREE}", "logout"]
    assert [c for c in call_shape(calls) if c[0] in ("DELETE", "EXPORT")] == [
        ("EXPORT", "ALL DASHBOARDS,REPORT_DEFINITIONS"), ("DELETE", "/api/resources/groups/gd")]


@needs_pwsh
def test_force_skips_the_check(tmp_path, install_mod, monkeypatch, capsys):
    s = _scenario(tmp_path, force=True)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                                  0, make_ui(s))
    assert "(--force: views and custom groups are deleted without the in-use check)" in lines
    assert lines[-1] == "Done. All content removed successfully."
    assert not [c for c in call_shape(calls) if c[0] == "EXPORT"]
    assert len([c for c in call_shape(calls) if c[0] == "DELETE"]) == 3


FAIL_CLOSED = [
    # (id, scenario overrides, reason fragment, kept views, kept groups)
    ("export-fails", {"export_error": "in-use check export failed (500): boom"},
     "the in-use check could not be completed (in-use check export failed (500): boom), so "
     "nothing shows it is unused; run the uninstall again, or use --force", 2, 3),
    ("export-times-out", {"export_error": "in-use check export timed out; state=RUNNING"},
     "the in-use check could not be completed (in-use check export timed out; state=RUNNING)", 2, 3),
    ("ui-listing-fails", {"dashboard_list_error": "getDashboardList 'dashboards' is not a list"},
     "the in-use check could not be completed (getDashboardList 'dashboards' is not a list)", 2, 2),
]


@needs_pwsh
@pytest.mark.parametrize("case", FAIL_CLOSED, ids=[c[0] for c in FAIL_CLOSED])
def test_a_check_that_cannot_be_completed_leaves_everything(tmp_path, install_mod, monkeypatch,
                                                            capsys, case):
    _, over, reason, n_views, n_groups = case
    s = _scenario(tmp_path, **over)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                                  3, make_ui(s))
    kept = [ln for ln in lines if ln.startswith("  KEPT  ")]
    final = kept[len(kept) // 2:]
    assert len([k for k in final if k.startswith("  KEPT  View ")]) == n_views
    assert len([k for k in final if k.startswith("  KEPT  Custom group ")]) == n_groups
    assert reason in final[0]
    assert not [p for p in _ui_calls(calls) if p.startswith("delete view")]


@needs_pwsh
def test_an_export_that_is_not_whole_leaves_everything(tmp_path, install_mod, monkeypatch, capsys):
    """A broken exporter drops every dashboard of one owner and still
    reports FINISHED: the per-owner count is what shows it. Nothing read
    from such an export says a view is unused."""
    zip_path = export_zip(tmp_path / "dropped.zip", {OWNER2: [OTHER_OWNER]},
                          cfg={"dashboards": 1, "dashboardsByOwner": [
                              {"owner": OWNER2, "count": 1}, {"owner": OWNER, "count": 3}]})
    s = _scenario(tmp_path, export_zip=zip_path)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                                  3, make_ui(s))
    assert lines[-6] == "Done. NOTHING REMOVED: 5 item(s) were deliberately left on the instance (removed 0):"
    assert (f"the content export is not whole: configuration.json counts 3 dashboard(s) for owner "
            f"{OWNER} and the zip holds 0") in lines[-5]
    assert not [c for c in call_shape(calls) if c[0] == "DELETE"]


@needs_pwsh
def test_a_dashboard_the_ui_lists_and_the_export_lacks_leaves_the_views(tmp_path, install_mod,
                                                                        monkeypatch, capsys):
    s = _scenario(tmp_path)
    s["listed_dashboards"] = s["listed_dashboards"] + [
        {"id": "99999999-0000-4000-8000-000000000009", "name": "Listed Only"}]
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                              3, make_ui(s))
    final = lines[lines.index([ln for ln in lines if ln.startswith("Done.")][0]) + 1:]
    assert len([k for k in final if k.startswith("  KEPT  View ")]) == 2
    assert ("the content export is not whole: 1 dashboard(s) the UI lists are not in it "
            "(Listed Only)") in final[0]
    # Custom groups do not depend on the UI listing: the unused one goes.
    assert "  OK  Deleted: Group D" in lines


@needs_pwsh
def test_a_dashboard_still_building_leaves_the_views_until_it_has(tmp_path, install_mod, monkeypatch,
                                                                  capsys):
    """An unbuilt dashboard exports empty widget configs, so the views it
    uses cannot be read. One imported minutes ago will build shortly: the
    views wait for it."""
    owners = {OWNER: [ON_GROUP, _unbuilt(D_RECENT, "Just Imported", 5)], OWNER2: [OTHER_OWNER]}
    s = _scenario(tmp_path, owners=owners)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                                  3, make_ui(s))
    final = lines[lines.index([ln for ln in lines if ln.startswith("Done.")][0]) + 1:]
    views = [k for k in final if k.startswith("  KEPT  View ")]
    assert len(views) == 2
    assert ("1 dashboard(s) imported in the last 30 minutes have not finished building "
            "('Just Imported'), and the views an unbuilt dashboard uses cannot be read; run the "
            "uninstall again once they have built") in views[0]
    assert not [p for p in _ui_calls(calls) if p.startswith("delete view")]


@needs_pwsh
def test_a_dashboard_that_never_built_is_named_and_does_not_block(tmp_path, install_mod, monkeypatch,
                                                                   capsys):
    """Every lab has dashboards that never finished building (they wait on
    an adapter that is not installed). They can never be read, so they are
    named in a NOTE and the check goes on without them: the one stated gap
    of the check."""
    owners = {OWNER: [COFFEE, _unbuilt(D_STALLED, "Never Built", 40 * 24 * 60)], OWNER2: [OTHER_OWNER]}
    s = _scenario(tmp_path, owners=owners)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                                  3, make_ui(s))
    assert ("  NOTE  in-use check: 1 dashboard(s) never finished building and cannot be read "
            "('Never Built'); a view one of them uses is not detected") in lines
    assert USED_BY_COFFEE in lines and f"  OK  Deleted: {V_FREE}" in lines


@needs_pwsh
@pytest.mark.parametrize("answers,fragment", [
    ([{"status": 200, "body": {"groups": GROUPS, "pageInfo": {"totalCount": 5}}},
      {"status": 500, "body": ""}], "custom group list answered HTTP 500"),
    ([{"status": 200, "body": {"groups": GROUPS, "pageInfo": {"totalCount": 5}}},
      {"status": 200, "body": {"pageInfo": {"totalCount": 0}}}],
     "custom group list answer has no 'groups' list"),
], ids=["list-refused", "list-without-groups"])
def test_group_check_fails_closed_on_its_own_reads(tmp_path, install_mod, monkeypatch, capsys,
                                                   answers, fragment):
    s = _scenario(tmp_path)
    s["routes"]["GET /api/resources/groups"] = answers
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                                  [write_bundle(tmp_path, groups=["Group A", "Group D"])], 3)
    assert lines[-3] == "Done. NOTHING REMOVED: 2 item(s) were deliberately left on the instance (removed 0):"
    assert fragment in lines[-1] and "so nothing shows it is unused" in lines[-1]
    assert not [c for c in call_shape(calls) if c[0] == "DELETE"]


@needs_pwsh
def test_a_group_that_is_kept_keeps_the_groups_its_rules_name(tmp_path, install_mod, monkeypatch,
                                                              capsys):
    """Review W4. Bundle groups X, Y, Z: Z has a policy, Z's rule names Y,
    Y's rule names X. Z is left for its policy, so it is no longer "removed
    by this run": Y is then still in use, and so, a round later, is X.
    Before, "removing" was fixed up front and X and Y were deleted, leaving
    Z with a rule that named a group that no longer existed. Listed first
    to last so that one pass in order cannot get it right by accident."""
    groups = [_group("gx", "Group X"), _group("gy", "Group Y", rules=_relation("Group X")),
              _group("gz", "Group Z", policy="pol-1", rules=_relation("Group Y")),
              _group("gw", "Group W")]
    s = _scenario(tmp_path, owners={OWNER: [COFFEE], OWNER2: [OTHER_OWNER]})
    s["routes"]["GET /api/resources/groups"] = ok({"groups": groups, "pageInfo": {"totalCount": 4}})
    s["routes"]["DELETE /api/resources/groups/gw"] = ok("", 200)
    bundle = write_bundle(tmp_path, groups=["Group X", "Group Y", "Group Z", "Group W"])
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [bundle], 3)
    tail = "which this uninstall does not remove; use --force to delete without this check"
    assert lines[-4:] == [
        "Done. 3 item(s) were deliberately left on the instance (removed 1):",
        f"  KEPT  Custom group 'Group X': still used by custom group 'Group Y', {tail}",
        f"  KEPT  Custom group 'Group Y': still used by custom group 'Group Z', {tail}",
        f"  KEPT  Custom group 'Group Z': still used by policy 'Prod Policy', {tail}"]
    assert [c for c in call_shape(calls) if c[0] == "DELETE"] == [("DELETE", "/api/resources/groups/gw")]


@needs_pwsh
def test_groups_only_each_other_uses_are_all_removed(tmp_path, install_mod, monkeypatch, capsys):
    """The other side of the fixpoint: a chain nothing outside holds is
    removed whole."""
    groups = [_group("gx", "Group X"), _group("gy", "Group Y", rules=_relation("Group X"))]
    s = _scenario(tmp_path, owners={OWNER: [COFFEE], OWNER2: [OTHER_OWNER]})
    s["routes"]["GET /api/resources/groups"] = ok({"groups": groups, "pageInfo": {"totalCount": 2}})
    for gid in ("gx", "gy"):
        s["routes"][f"DELETE /api/resources/groups/{gid}"] = ok("", 200)
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                              [write_bundle(tmp_path, groups=["Group X", "Group Y"])], 0)
    assert lines[-1] == "Done. All content removed successfully."


def _page(n, total, start=0):
    return {"status": 200, "body": {"groups": [_group(f"g{i}", f"G{i}") for i in range(start, start + n)],
                                    "pageInfo": {"totalCount": total}}}


@needs_pwsh
@pytest.mark.parametrize("pages,error", [
    ([_page(2, 5), _page(2, 5, 2), _page(1, 5, 4)], None),
    ([_page(2, 5), _page(0, 5)], "custom group list ended at 2 of 5 group(s)"),
], ids=["short-pages-read-to-the-total", "list-ends-early"])
def test_the_group_list_is_whole_by_rows_collected(tmp_path, install_mod, monkeypatch, capsys,
                                                   pages, error):
    """Review N1. A server that returns fewer rows per page than asked
    must not be read as whole after one page (the old stop was page
    arithmetic against pageSize 1000); a list that ends before its total
    is refused."""
    s = _scenario(tmp_path, owners={OWNER: [COFFEE], OWNER2: [OTHER_OWNER]})
    s["routes"]["GET /api/resources/groups"] = (
        [{"status": 200, "body": {"groups": [_group("g4", "G4")], "pageInfo": {"totalCount": 1}}}]
        + pages)                                  # first answer: the name-to-id lookup
    s["routes"]["DELETE /api/resources/groups/g4"] = ok("", 200)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                                  [write_bundle(tmp_path, groups=["G4"])], 3 if error else 0)
    lists = [c for c in call_shape(calls) if c == ("GET", "/api/resources/groups")]
    assert len(lists) == 1 + len(pages)
    if error:
        assert f"the in-use check could not be completed ({error})" in lines[-1]
    else:
        assert "  OK  Deleted: G4" in lines


@needs_pwsh
def test_group_check_fails_closed_when_policies_cannot_be_read(tmp_path, install_mod, monkeypatch,
                                                               capsys):
    s = _scenario(tmp_path)
    s["routes"]["GET /api/policies"] = ok("", 403)
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                                  [write_bundle(tmp_path, groups=["Group D"])], 3)
    assert "policy list answered HTTP 403" in lines[-1]
    assert not [c for c in call_shape(calls) if c[0] == "DELETE"]


@needs_pwsh
def test_a_failure_still_exits_2_and_lists_what_was_kept(tmp_path, install_mod, monkeypatch, capsys):
    s = _scenario(tmp_path)
    s["routes"]["DELETE /api/resources/groups/gd"] = ok("", 500)
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [_bundle(tmp_path)],
                              2, make_ui(s))
    done = lines.index("Done with errors (1 delete failure(s)):")
    assert lines[done + 1] == "  WARN  Custom group delete returned HTTP 500 for 'Group D'"
    assert [ln for ln in lines[done + 2:] if ln.startswith("  KEPT  ")][0] == USED_BY_COFFEE


D_B = "abababab-0000-4000-8000-0000000000ab"
B_BOARD = _dash(D_B, "Bundle B Board", {"viewDefinitionId": VIEW})
CURRENT_USER = ok({"username": "admin"})


def _two_bundles(tmp_path):
    """Bundle A owns the view; bundle B, selected after it, owns a dashboard
    that shows that view."""
    a = write_bundle(tmp_path, "a", views=[(V_USED, VIEW)])
    b = write_bundle(tmp_path, "b", dashboards=[("Bundle B Board", D_B)])
    return [a, b]


@needs_pwsh
def test_a_later_bundles_dashboard_that_is_not_deleted_keeps_the_view(tmp_path, install_mod,
                                                                      monkeypatch, capsys):
    """Review W1. A dashboard is excused as a referrer only by being gone,
    never by being listed for removal: B's dashboard is refused (owned by
    another account, the measured case), so A's view must stay. Before, the
    view step ran first, skipped the dashboard as "being removed" and
    deleted the view it still shows."""
    owners = {OWNER: [B_BOARD, ON_GROUP], OWNER2: [OTHER_OWNER]}
    s = _scenario(tmp_path, owners=owners, undeletable=[D_B])
    s["listed_dashboards"] = [dict(d, owner="svc") if d["id"] == D_B.upper() else d
                              for d in s["listed_dashboards"]]
    s["routes"]["GET /api/auth/currentuser"] = CURRENT_USER
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                                  _two_bundles(tmp_path), 2, make_ui(s))
    kept = (f"  KEPT  View '{V_USED}': still used by dashboard 'Bundle B Board', which this "
            f"uninstall does not remove; use --force to delete without this check")
    assert kept in lines
    assert [ln for ln in lines if ln.startswith("  WARN  Dashboard NOT DELETED: 'Bundle B Board'")]
    assert not [p for p in _ui_calls(calls) if p.startswith("delete view")]
    # Every bundle's dashboards go before any bundle's views.
    steps = [ln for ln in lines if ln.startswith("[") and "Deleting" in ln]
    assert steps == ["[3/5] [Probe Bundle] Deleting dashboard(s) (1)...",
                     "[4/5] [Probe Bundle] Deleting view(s) (1)..."]
    ui = _ui_calls(calls)
    assert ui.index(f"delete dashboards {D_B}") < ui.index("list views")


@needs_pwsh
def test_a_later_bundles_dashboard_that_is_gone_frees_the_view(tmp_path, install_mod, monkeypatch,
                                                               capsys):
    """The same two bundles when B's dashboard delete works: it is gone
    from the listing and from the export taken afterwards, so the view is
    removed in the same run (uninstalling a zip of several bundles does not
    strand the views its own dashboards used)."""
    owners = {OWNER: [ON_GROUP], OWNER2: [OTHER_OWNER]}       # the export after the delete
    s = _scenario(tmp_path, owners=owners)
    s["listed_dashboards"] = s["listed_dashboards"] + [{"id": D_B.upper(), "name": "Bundle B Board"}]
    s["routes"]["GET /api/auth/currentuser"] = CURRENT_USER
    lines, calls = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                                  _two_bundles(tmp_path), 0, make_ui(s))
    assert "  OK  Deleted (gone from the listing): Bundle B Board" in lines
    assert f"  OK  Deleted: {V_USED}" in lines
    assert lines[-1] == "Done. All content removed successfully."


def test_nothing_is_excused_for_being_listed_for_removal(install_mod):
    """Review W1 and W2: the skip set is the dashboards verified gone by a
    re-listing, nothing else. Reports are never in it: the batch delete's
    answer is not a re-listing, and a report that is still there must count
    as a referrer (one that is gone is not in the export anyway)."""
    assert install_mod._inuse_skip_ids({"gone_ids": {D_OWN}, "later_ids": {D_COFFEE}}) == {D_OWN}
    assert install_mod._inuse_skip_ids({}) == set()
    assert install_mod._UNINSTALL_REFERRER_TYPES == ("dashboards", "reports")
    py = INSTALL_PY.read_text(encoding="utf-8")
    ps = INSTALL_PS1.read_text(encoding="utf-8")
    assert "later_ids" not in py and "LaterIds" not in ps
    assert py.count('ctx.setdefault("gone_ids", set()).add(') == 1
    assert ps.count('$Ctx["GoneIds"][') == 1
    reports_py = py[py.index("def _uninstall_reports("):py.index("def _uninstall_supermetrics(")]
    assert "gone_ids" not in reports_py
    assert '$script:UninstallReferrerTypes = @("dashboards", "reports")' in ps
    assert 'for phase in ("referrers", "rest"):' in py
    assert 'foreach ($phase in @("referrers", "rest")) {' in ps


@needs_pwsh
def test_a_report_still_in_the_export_keeps_the_view_it_shows(tmp_path, install_mod, monkeypatch,
                                                              capsys):
    """Review W2, end to end: the bundle lists the report that shows its
    view, the report batch delete answers success, and the export taken
    afterwards still holds the report. The view stays."""
    s = _scenario(tmp_path)
    s["views"] = [{"name": "[VCF CF] Report View", "id": VIEW_REPORT}]
    s["reports"] = [{"id": REPORT_A, "name": "Snapshots & Space"}]
    bundle = write_bundle(tmp_path, views=[("[VCF CF] Report View", VIEW_REPORT)],
                          reports=[("Snapshots & Space", REPORT_A)])
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s, [bundle], 3, make_ui(s))
    assert "  OK  Deleted: Snapshots & Space" in lines
    assert lines[-1] == ("  KEPT  View '[VCF CF] Report View': still used by report 'Snapshots & "
                         "Space', which this uninstall does not remove; use --force to delete "
                         "without this check")


# --- 4. the /ui/ session is closed on every way out, and said so truthfully ---------

class _Session:
    def __init__(self, status=None, exc=None):
        self.status, self.exc, self.calls = status, exc, []

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        return type("R", (), {"status_code": self.status})()


def _ui_client(mod, session):
    ui = mod.UIClient.__new__(mod.UIClient)
    ui._host, ui._session, ui._csrf_token = "ops.example.test", session, "csrf"
    return ui


@pytest.mark.parametrize("status,exc,confirmed", [
    (302, None, True), (200, None, False), (500, None, False),
    (None, ConnectionError("reset"), False), (None, TimeoutError("slow"), False),
], ids=["302", "200", "500", "connection-error", "timeout"])
def test_logout_is_confirmed_only_by_a_302(install_mod, status, exc, confirmed):
    session = _Session(status, exc)
    ui = _ui_client(install_mod, session)
    assert ui.logout() is confirmed
    url, kw = session.calls[0]
    assert url == "https://ops.example.test/ui/login.action"
    assert kw == {"params": {"mainAction": "logout"}, "allow_redirects": False,
                  "timeout": install_mod._UI_LOGOUT_TIMEOUT_S}
    # The session is dropped either way, and a second logout has nothing to do.
    assert ui._session is None and ui._csrf_token is None
    assert ui.logout() is True and len(session.calls) == 1


UNCONFIRMED = (
    "WARNING: the UI logout was not confirmed (no HTTP 302 from /ui/login.action?mainAction=logout "
    "on ops.example.test). The session may still be open: until the console times it out, UI "
    "logins as 'admin' may be refused (concurrentSessionDetected), and so may the next uninstall. "
    "If that happens, wait for the session timeout or end the session from the UI.")


@needs_pwsh
@pytest.mark.parametrize("answer", [200, 500, "throw"], ids=["200", "500", "no-answer"])
def test_an_unconfirmed_logout_is_a_warning_not_ok(tmp_path, install_mod, monkeypatch, capsys, answer):
    s = _scenario(tmp_path, logout=answer, force=True)
    lines, _ = both_uninstall(install_mod, monkeypatch, tmp_path, capsys, s,
                              [write_bundle(tmp_path, views=[(V_FREE, VIEW_FREE)])], 0, make_ui(s))
    assert UNCONFIRMED in lines and "  OK  UI session closed" not in lines
    # A consequence for the operator, not a failed uninstall.
    assert lines[-1] == "Done. All content removed successfully."


@needs_pwsh
def test_an_error_in_the_delete_phase_still_logs_out(tmp_path, install_mod, monkeypatch, capsys):
    """Nothing handles this error: without try/finally the session stayed
    open and the next login answered concurrentSessionDetected."""
    s = dict(_scenario(tmp_path, views_crash=True), mode="uninstall")
    bundle = write_bundle(tmp_path, views=[(V_FREE, VIEW_FREE)])
    s["bundle_dirs"] = [str(bundle)]
    code, lines, calls = py_uninstall(install_mod, monkeypatch, capsys, s, [bundle], make_ui(s))
    assert code == "crash: simulated crash in the delete phase"
    assert _ui_calls(calls) == ["login", "list views", "logout"]
    assert lines[-2:] == ["[4/4] Closing UI session...", "  OK  UI session closed"]

    ps_lines, _, ps_calls = run_harness(tmp_path, s, expect_rc=1)
    assert ps_lines == lines
    assert _ui_calls(ps_calls) == ["login", "list views",
                                   f"logout timeout={install_mod._UI_LOGOUT_TIMEOUT_S}"]


@pytest.mark.parametrize("raised", [KeyboardInterrupt, SystemExit])
def test_ctrl_c_and_a_fatal_exit_log_out_too(tmp_path, install_mod, monkeypatch, capsys, raised):
    s = _scenario(tmp_path, logout=200)
    ui_cls = make_ui(s)

    def boom(self):
        self.script.log("UI", "list views")
        raise raised()
    monkeypatch.setattr(ui_cls, "list_views", boom)
    script_calls = []

    def run():
        from test_install_recommendations import Script, fake_client
        script = Script(s["routes"])
        script_calls.append(script)
        monkeypatch.setattr(install_mod, "Client", lambda *a, **k: fake_client(install_mod, script, s))
        monkeypatch.setattr(install_mod, "UIClient", lambda *a, **k: ui_cls(script))
        bundle = write_bundle(tmp_path, views=[(V_FREE, VIEW_FREE)])
        manifest = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
        import argparse
        install_mod._run_uninstall(argparse.Namespace(force=False), "ops.example.test", "admin",
                                   "local", "not-a-credential", False,
                                   [{"slug": "b", "dir": bundle, "manifest": manifest}])
    client_cls = install_mod.Client
    try:
        with pytest.raises(raised):
            run()
    finally:
        monkeypatch.setattr(install_mod, "Client", client_cls)
    assert _ui_calls(script_calls[0].calls) == ["login", "list views", "logout"]
    assert UNCONFIRMED in capsys.readouterr().out


def test_both_uninstalls_wrap_the_delete_phase_and_report_through_one_function():
    py = INSTALL_PY.read_text(encoding="utf-8")
    body = py[py.index("def _run_uninstall("):]
    body = body[:body.index("\ndef ", 10)]
    assert re.search(r"try:\n.*?        for phase in \(\"referrers\", \"rest\"\):.*?"
                     r"    finally:\n        if needs_ui:.*?_report_ui_logout\(ui_client\.logout\(\), user, host\)",
                     body, re.S)
    assert '_ok("UI session closed")' not in body

    ps = INSTALL_PS1.read_text(encoding="utf-8")
    body = ps[ps.index("function Invoke-Uninstall {"):ps.index("# Entry point: discover bundles")]
    assert re.search(r"try \{\s+.*?foreach \(\$phase in @\(\"referrers\", \"rest\"\)\) \{.*?\} finally \{\s+if \(\$needUi\) \{.*?"
                     r"Write-UiLogoutResult \(Stop-UISession\)", body, re.S)
    assert 'Write-Ok "UI session closed"' not in body
    stop = ps[ps.index("function Stop-UISession {"):ps.index("function Get-UiLogoutUnconfirmedMessage")]
    # Through the helper that follows no redirect and reads the status on
    # both editions; the cmdlet threw on the 302 under PowerShell 7 and an
    # empty catch swallowed it.
    assert "Invoke-UiHttp -Method GET" in stop and "Invoke-WebRequest @p" not in stop
    assert "$done = ($r.Status -eq 302)" in stop
    assert f"$script:UiLogoutTimeoutS = {10}" in ps and "_UI_LOGOUT_TIMEOUT_S = 10" in py


@needs_pwsh
def test_logout_message_install_ps1_matches(tmp_path, install_mod):
    cases = [{"id": "admin", "fn": "logout_message", "host": "ops.example.test", "user": "admin"},
             {"id": "quote", "fn": "logout_message", "host": "h", "user": "o'brien"}]
    _, ps, _ = run_harness(tmp_path, {"mode": "pure", "cases": cases})
    for c in cases:
        assert ps[c["id"]] == {"ok": install_mod._UI_LOGOUT_UNCONFIRMED.format(
            host=c["host"], user=c["user"])}
    assert "WARNING: " + ps["admin"]["ok"] == UNCONFIRMED


# --- 5. exit codes are documented where the operator reads them ---------------------

def test_exit_3_is_documented_in_both_scripts_and_the_readme():
    py = INSTALL_PY.read_text(encoding="utf-8")
    ps = INSTALL_PS1.read_text(encoding="utf-8")
    readme = (INSTALL_PY.parent / "README_framework.md").read_text(encoding="utf-8")
    for text in (py, ps):
        assert re.search(r"3 -- uninstall only: nothing failed, but at least one listed item was", text)
    assert "sys.exit(3)" in py and "exit 3" in ps
    assert "| 3 |" in readme and "KEPT" in readme
    # Review W7: the README does not claim every product key is recognised.
    flat = " ".join(readme.split())
    assert "a key the builder recognized as a VCF Operations stock key" in flat
    assert "it is not complete" in flat
    # Review N6: the group-to-group limit is stated where the operator reads it.
    assert "exact name (same case) or its id" in flat
