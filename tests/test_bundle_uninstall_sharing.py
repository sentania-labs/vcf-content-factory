"""Bundle uninstall: sharing guard and ownership (live run of #388, 2026-12-14,
and the framework review of the fix, packaging-uninstall-guard-2026-12-14.md).

On 8.18.7, 9.0.2 and 9.1.1 ``sync --uninstall bundles/storage-path-monitoring
.yaml`` exited 0, printed "N file(s) shared with other sync-enabled bundle(s),
skipping deletion" for every type, and deleted nothing: the guard compared
bundles by object identity, so the bundle's own manifest, loaded again by the
CLI, "shared" every file with itself. Once uninstall deletes for real it has
to prove each object is the bundle's before deleting it (B1), and must not
lose the sharing check when run from another directory (B2).

Everything below the handler interface is faked at the HTTP layer (alerts and
recommendations: the Suite API fake from the #388 tests) or at the client
call the handler makes (super metrics, symptoms, the UI client for views).
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

from test_alerts_sync_recommendations import FakeOps, _client  # noqa: E402

import vcfcf_dashboards.handler as dashboards_handler_mod  # noqa: E402
import vcfcf_symptoms.handler as symptoms_handler_mod  # noqa: E402
from vcfcf_alerts.client import VCFOpsAlertsClient  # noqa: E402
from vcfcf_alerts.handler import AlertsHandler  # noqa: E402
from vcfcf_alerts.loader import load_recommendations  # noqa: E402
from vcfcf_packaging import cli as packaging_cli  # noqa: E402
from vcfcf_packaging import syncer  # noqa: E402
from vcfcf_packaging.handler import ItemResult  # noqa: E402
from vcfcf_packaging.loader import load_bundle  # noqa: E402
from vcfcf_packaging.syncer import uninstall_bundle  # noqa: E402


def load_sharing_manifests(manifest):
    # Looked up per call so this module collects against older code too.
    return syncer.load_sharing_manifests(manifest)
from vcfcf_reports.handler import ReportsHandler  # noqa: E402
from vcfcf_supermetrics.handler import SuperMetricsHandler  # noqa: E402
from vcfcf_symptoms.handler import SymptomsHandler  # noqa: E402

FILES = {
    "supermetrics": ["host_storage_active_path_count.yaml", "cluster_storage_path_variance.yaml"],
    "symptoms": ["cluster_storage_paths_inconsistent.yaml"],
    "alerts": ["cluster_storage_path_inconsistency.yaml"],
    "recommendations": ["investigate_storage_path_degradation.yaml"],
}
SYM_NAME = "[VCF CF] Cluster Storage Paths Inconsistent"
ALERT_NAME = "[VCF CF] Storage Path Inconsistency in Cluster"
ALERT_ID = "AlertDefinition-98b5c920-0000-0000-0000-000000000001"
STOCK_SYMPTOM = "High Log Store Memory Pressure"   # a name in the stock baseline


def _manifest(**lists):
    extra = lists.pop("extra", {})
    return {"name": lists.pop("name"), "description": "d", **extra,
            **{k: [f"content/{k}/{f}" for f in v] for k, v in lists.items()}}


def _write(repo, rel, doc):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    return p


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """The storage-path-monitoring bundle, its release manifest, and its
    content copied from this repo; ``src/vcfcf_common`` marks the root."""
    (tmp_path / "src" / "vcfcf_common").mkdir(parents=True)
    for ctype, files in FILES.items():
        d = tmp_path / "content" / ctype
        d.mkdir(parents=True)
        for f in files:
            shutil.copy(REPO_ROOT / "content" / ctype / f, d / f)
    _write(tmp_path, "bundles/spm.yaml", _manifest(name="storage-path-monitoring", **FILES))
    _write(tmp_path, "bundles/releases/spm.yaml", {
        "name": "storage-path-monitoring", "version": "1.0", "description": "d",
        "artifacts": [{"source": "bundles/spm.yaml", "headline": True}],
        "deprecates": [], "release_notes": ""})
    monkeypatch.chdir(tmp_path)
    return tmp_path


class _SmSession:
    """The calls the super metrics handler's delete makes."""

    def __init__(self, entries, status=204):
        self.present = dict(entries)      # id -> name
        self.status = status

    def find_all_by_name(self, name):
        return [{"id": i, "name": n} for i, n in self.present.items() if n == name]

    def find_by_name(self, name):
        m = self.find_all_by_name(name)
        return m[0] if m else None

    def _request(self, method, path, **kw):
        assert method == "DELETE"
        sid = path.rsplit("/", 1)[1]
        status = self.status

        class R:
            status_code = status
            text = ""
        if status in (200, 204):
            self.present.pop(sid, None)
        return R()


class _SymClient:
    def __init__(self, names):
        self.present = {n: f"SymptomDefinition-{i}" for i, n in enumerate(names)}
        self.lookups = []

    def find_by_name(self, name):
        self.lookups.append(name)
        return {"id": self.present[name]} if name in self.present else None

    def delete_symptom(self, sid):
        self.present = {n: i for n, i in self.present.items() if i != sid}


def _instance(monkeypatch, repo, manifest="bundles/spm.yaml", sm_entries=None,
              sm_status=204, symptoms=None):
    """A fake instance holding everything the bundle installs."""
    b = load_bundle(repo / manifest)
    rec_key = load_recommendations(repo / "content" / "recommendations")[0].id
    fake = FakeOps(alerts=[{"id": ALERT_ID, "name": ALERT_NAME,
                            "states": [{"recommendationPriorityMap": {rec_key: 1}}]}],
                   recs={rec_key: "text"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    sym = _SymClient(symptoms if symptoms is not None else [s.name for s in b.symptoms])
    monkeypatch.setattr(symptoms_handler_mod.VCFOpsSymptomsClient, "from_env",
                        classmethod(lambda cls, **kw: sym))
    sms = _SmSession(sm_entries if sm_entries is not None
                     else {s.id: s.name for s in b.supermetrics}, status=sm_status)
    return fake, sym, sms, rec_key


HANDLERS = [SuperMetricsHandler(), SymptomsHandler(), AlertsHandler()]


def _uninstall(sms, manifest="bundles/spm.yaml", **kw):
    """Uninstall as the CLI does: the scan from the manifest's repo root."""
    return uninstall_bundle(manifest, handlers=HANDLERS, session=sms,
                            all_bundles=load_sharing_manifests(manifest), **kw)


# ---------------------------------------------------------------------------
# The live defect: a bundle with its own release manifest
# ---------------------------------------------------------------------------

def test_bundle_with_its_own_release_manifest_uninstalls_fully(repo, monkeypatch, capsys):
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert fake.alerts == {} and rec_key not in fake.recs
    assert sym.present == {} and sms.present == {}
    assert "WARN" not in out, out
    assert "removed 5, already absent 0, kept as shared 0" in out


def test_note_names_the_release_that_ships_this_bundle(repo, monkeypatch, capsys):
    """W6: the release decision is shown, for the bundle and for a file."""
    sm = FILES["supermetrics"][0]
    _write(repo, "bundles/releases/sm.yaml", {
        "name": "path-count-supermetric", "version": "1.0", "description": "d",
        "artifacts": [{"source": f"content/supermetrics/{sm}", "headline": True}]})
    _fake, _sym, sms, _ = _instance(monkeypatch, repo)
    _uninstall(sms)
    notes = [ln for ln in capsys.readouterr().out.splitlines() if "NOTE" in ln]
    assert any("'storage-path-monitoring'" in n and "ships this bundle" in n for n in notes)
    assert any("'path-count-supermetric'" in n and "removes it too" in n for n in notes)


def test_symptoms_are_deleted_by_name_not_path(repo, monkeypatch, capsys):
    _fake, sym, sms, _ = _instance(monkeypatch, repo)
    _uninstall(sms)
    assert sym.lookups == [SYM_NAME]


# ---------------------------------------------------------------------------
# Sharing
# ---------------------------------------------------------------------------

def test_file_shared_with_another_bundle_is_kept_and_sharer_named(repo, monkeypatch, capsys):
    shared_sm = FILES["supermetrics"][1]
    _write(repo, "bundles/other.yaml", _manifest(name="other-bundle", supermetrics=[shared_sm]))
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    kept_name = yaml.safe_load((repo / "content" / "supermetrics" / shared_sm).read_text())["name"]
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert list(sms.present.values()) == [kept_name]
    assert fake.alerts == {} and rec_key not in fake.recs and sym.present == {}
    line = next(ln for ln in out.splitlines() if "kept" in ln and kept_name in ln)
    assert line.lstrip().startswith("WARN  supermetrics:")
    assert "'other-bundle' (" in line and "other.yaml" in line
    assert "removed 4, already absent 0, kept as shared 1" in out
    assert "NOTHING REMOVED" not in out
    # N2: the "will delete" list does not name what is kept.
    assert not any(ln.lstrip().startswith("will delete") and kept_name in ln
                   for ln in out.splitlines())


def test_recommendation_shared_with_another_bundle_is_kept_and_named(repo, monkeypatch, capsys):
    _write(repo, "bundles/other.yaml",
           _manifest(name="other-bundle", recommendations=FILES["recommendations"]))
    fake, _sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert fake.alerts == {}
    assert rec_key in fake.recs
    assert ("DELETE", f"/api/recommendations/{rec_key}", None) not in fake.calls
    line = next(ln for ln in out.splitlines() if "kept" in ln and rec_key in ln)
    assert line.lstrip().startswith("WARN  recommendations:") and "'other-bundle'" in line


def test_everything_shared_says_nothing_removed_and_exits_3(repo, monkeypatch, capsys):
    _write(repo, "bundles/twin.yaml", _manifest(name="twin", **FILES))
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert ALERT_ID in fake.alerts and rec_key in fake.recs
    assert len(sms.present) == 2 and sym.present
    assert "NOTHING REMOVED" in out and "removed 0, already absent 0, kept as shared 5" in out


def test_third_party_project_counts_as_a_sharer(repo, monkeypatch, capsys):
    """W1: a third_party/*/PROJECT.yaml listing the file protects it."""
    sm = FILES["supermetrics"][0]
    _write(repo, "third_party/proj/PROJECT.yaml",
           _manifest(name="proj", supermetrics=[sm], extra={"factory_native": False}))
    _fake, _sym, sms, _ = _instance(monkeypatch, repo)
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 3 and len(sms.present) == 1
    assert "'proj' (" in out and "PROJECT.yaml" in out


def test_force_still_deletes_shared_content(repo, monkeypatch, capsys):
    _write(repo, "bundles/twin.yaml", _manifest(name="twin", **FILES))
    fake, _sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = uninstall_bundle("bundles/spm.yaml", force=True, handlers=HANDLERS, session=sms,
                          all_bundles=None)
    assert rc == 0, capsys.readouterr()
    assert fake.alerts == {} and rec_key not in fake.recs and not sms.present


def test_sync_disabled_bundle_does_not_protect(repo, monkeypatch, capsys):
    _write(repo, "bundles/off.yaml", _manifest(name="off", extra={"sync": False}, **FILES))
    _fake, _sym, sms, _ = _instance(monkeypatch, repo)
    assert _uninstall(sms) == 0


def test_release_manifest_is_recognised_by_path_not_content(repo, monkeypatch, capsys):
    """W5: one rule, by path. A manifest under bundles/releases/ protects
    nothing even when it lists content; an ordinary bundle that happens to
    carry an ``artifacts:`` key still protects what it lists."""
    sms_files = FILES["supermetrics"]
    _write(repo, "bundles/releases/listing.yaml", {
        **_manifest(name="listing-release", supermetrics=[sms_files[0]]),
        "version": "1.0", "artifacts": [{"source": "bundles/spm.yaml", "headline": True}]})
    _write(repo, "bundles/plain.yaml",
           _manifest(name="plain", supermetrics=[sms_files[1]], extra={"artifacts": []}))
    _fake, _sym, sms, _ = _instance(monkeypatch, repo)
    kept = yaml.safe_load((repo / "content" / "supermetrics" / sms_files[1]).read_text())["name"]
    rc = _uninstall(sms)
    assert rc == 3
    assert list(sms.present.values()) == [kept]


# ---------------------------------------------------------------------------
# B2: the scan comes from the manifest's repo, and an untrusted scan refuses
# ---------------------------------------------------------------------------

def test_cli_from_another_directory_still_checks_sharing(repo, monkeypatch, tmp_path_factory, capsys):
    _write(repo, "bundles/twin.yaml", _manifest(name="twin", **FILES))
    fake, _sym, sms, rec_key = _instance(monkeypatch, repo)
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))
    monkeypatch.setattr(packaging_cli, "DEFAULT_BUNDLES_DIR", "bundles")
    import vcfcf_packaging.handler as ph
    monkeypatch.setattr(ph, "discover_handlers", lambda: HANDLERS)
    monkeypatch.setattr(syncer, "_authenticate", lambda: sms)
    rc = packaging_cli.main(["sync", "--uninstall", str(repo / "bundles" / "spm.yaml")])
    assert rc == 3
    assert ALERT_ID in fake.alerts and rec_key in fake.recs and len(sms.present) == 2


@pytest.mark.parametrize("scan", ["none", "empty", "other-tree"])
def test_untrusted_scan_deletes_nothing(repo, monkeypatch, tmp_path_factory, capsys, scan):
    fake, sym, sms, _ = _instance(monkeypatch, repo)
    if scan == "none":
        all_bundles = None
    elif scan == "empty":
        all_bundles = []
    else:
        other = tmp_path_factory.mktemp("other")
        shutil.copytree(repo / "content", other / "content")
        (other / "src" / "vcfcf_common").mkdir(parents=True)
        _write(other, "bundles/x.yaml", _manifest(name="x", supermetrics=FILES["supermetrics"]))
        all_bundles = load_sharing_manifests(other / "bundles" / "x.yaml")
    rc = uninstall_bundle("bundles/spm.yaml", handlers=HANDLERS, session=sms,
                          all_bundles=all_bundles)
    assert rc == 1
    assert ALERT_ID in fake.alerts and len(sms.present) == 2 and sym.present
    assert "nothing deleted" in capsys.readouterr().err


def test_cli_refuses_when_other_bundles_cannot_be_read(repo, monkeypatch, capsys):
    """An unreadable manifest used to drop the check and delete everything;
    the refusal names the file (W3), even for a YAML parse error."""
    (repo / "bundles" / "zz-broken.yaml").write_text("name: broken\nsupermetrics: [a, b\n")
    called = []
    monkeypatch.setattr("vcfcf_packaging.syncer.uninstall_bundle",
                        lambda *a, **k: called.append(1) or 0)
    rc = packaging_cli.main(["sync", "--uninstall", "bundles/spm.yaml"])
    err = capsys.readouterr().err
    assert rc == 1 and not called
    assert "nothing deleted" in err and "zz-broken.yaml" in err


def test_release_manifest_uninstall_is_refused(repo, monkeypatch, capsys):
    _fake, _sym, sms, _ = _instance(monkeypatch, repo)
    rc = uninstall_bundle("bundles/releases/spm.yaml", handlers=HANDLERS, session=sms,
                          all_bundles=load_sharing_manifests("bundles/spm.yaml"))
    assert rc == 1 and "release manifest" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# B1: ownership before every delete
# ---------------------------------------------------------------------------

def test_same_named_super_metric_with_another_id_is_kept(repo, monkeypatch, capsys):
    b = load_bundle(repo / "bundles" / "spm.yaml")
    sm0, sm1 = b.supermetrics
    foreign = "aaaaaaaa-0000-0000-0000-000000000000"
    _fake, _sym, sms, _ = _instance(monkeypatch, repo,
                                    sm_entries={foreign: sm0.name, sm1.id: sm1.name})
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert sms.present == {foreign: sm0.name}
    line = next(ln for ln in out.splitlines() if foreign in ln)
    assert "not this bundle's copy" in line and sm0.id in line
    assert "kept as not this bundle's 1" in out


class _FakeUI:
    def __init__(self, views):
        self.views = list(views)          # [(id, name)]
        self.deleted = []

    def login(self):
        pass

    def logout(self):
        pass

    def list_views(self):
        return [{"id": i, "name": n} for i, n in self.views]

    def delete_view(self, vid, name):
        self.deleted.append(vid)


def _views_delete(monkeypatch, views, names, ids=None):
    ui = _FakeUI(views)
    monkeypatch.setattr(dashboards_handler_mod.VCFOpsUIClient, "from_env",
                        classmethod(lambda cls, **kw: ui))
    res = dashboards_handler_mod.ViewsHandler().delete(names, None, ids=ids)
    return ui, {i.name: i for i in res.items}


def test_duplicate_view_names_delete_none(monkeypatch):
    ui, items = _views_delete(monkeypatch, [("factory-view-uuid", "V"), ("upstream-uuid", "V")],
                              ["V"], ids={"V": "factory-view-uuid"})
    assert ui.deleted == []
    assert items["V"].status == "failed"
    assert "factory-view-uuid" in items["V"].message and "upstream-uuid" in items["V"].message


def test_view_with_another_id_is_kept(monkeypatch):
    ui, items = _views_delete(monkeypatch, [("upstream-uuid", "V")], ["V"],
                              ids={"V": "factory-view-uuid"})
    assert ui.deleted == []
    assert items["V"].outcome == "not_owned" and "upstream-uuid" in items["V"].message


def test_view_with_its_own_id_is_deleted(monkeypatch):
    ui, items = _views_delete(monkeypatch, [("Factory-View-UUID", "V")], ["V"],
                              ids={"V": "factory-view-uuid"})
    assert ui.deleted == ["Factory-View-UUID"] and items["V"].outcome == "removed"


def _third_party_bundle(repo, symptom_name):
    doc = yaml.safe_load((repo / "content/symptoms" / FILES["symptoms"][0]).read_text())
    doc["name"] = symptom_name
    _write(repo, "content/symptoms/tp.yaml", doc)
    return _write(repo, "bundles/tp.yaml", {
        "name": "tp", "description": "d", "factory_native": False,
        "symptoms": ["content/symptoms/tp.yaml"]})


def test_third_party_stock_named_symptom_is_kept(repo, monkeypatch, capsys):
    _third_party_bundle(repo, STOCK_SYMPTOM)
    _fake, sym, sms, _ = _instance(monkeypatch, repo, manifest="bundles/tp.yaml",
                                   symptoms=[STOCK_SYMPTOM])
    rc = _uninstall(sms, manifest="bundles/tp.yaml")
    out = capsys.readouterr().out
    assert rc == 3 and STOCK_SYMPTOM in sym.present and sym.lookups == []
    assert "stock symptom has this name" in out


def test_third_party_stock_named_symptom_deleted_with_force(repo, monkeypatch, capsys):
    _third_party_bundle(repo, STOCK_SYMPTOM)
    _fake, sym, sms, _ = _instance(monkeypatch, repo, manifest="bundles/tp.yaml",
                                   symptoms=[STOCK_SYMPTOM])
    rc = uninstall_bundle("bundles/tp.yaml", force=True, handlers=HANDLERS, session=sms)
    assert rc == 0 and sym.present == {}


def test_third_party_symptom_not_in_baseline_is_deleted(repo, monkeypatch, capsys):
    _third_party_bundle(repo, "Probe Third Party Symptom 7f3c")
    _fake, sym, sms, _ = _instance(monkeypatch, repo, manifest="bundles/tp.yaml",
                                   symptoms=["Probe Third Party Symptom 7f3c"])
    assert _uninstall(sms, manifest="bundles/tp.yaml") == 0 and sym.present == {}


def test_ownership_rules_without_an_instance(repo):
    """Name-only types in a third-party bundle with no baseline fail closed;
    an id-less YAML of an id type is kept; a factory bundle never deletes an
    unprefixed name-only object (no override)."""
    tp = type("B", (), {"factory_native": False})()
    fac = type("B", (), {"factory_native": True})()
    obj = type("O", (), {"name": "Some Group", "id": None})()
    refuse = syncer._ownership_refusal
    assert "no stock baseline" in refuse(tp, "customgroups", obj, False, None)
    assert refuse(tp, "customgroups", obj, True, None) is None
    # Recommendations are decided by key against the baseline (issue #394):
    # unloadable baseline keeps, a stock key keeps, any other key deletes,
    # and --force overrides the first two.
    rec = type("R", (), {"name": "Some Rec", "id": "Recommendation-df-VMWARE-AddCPUToHost"})()
    own = type("R", (), {"name": "Mine", "id": "Recommendation-df-ThirdParty-Probe_394"})()
    assert "did not load" in refuse(tp, "recommendations", rec, False, None)
    stock = syncer._stock_names()
    assert "Recommendation-df-VMWARE-AddCPUToHost".lower() in stock["recommendations"]
    assert "stock recommendation key" in refuse(tp, "recommendations", rec, False, stock)
    assert refuse(tp, "recommendations", own, False, stock) is None
    assert refuse(tp, "recommendations", rec, True, stock) is None
    assert "factory prefix" in refuse(fac, "recommendations", own, True, stock)
    assert "did not load" in refuse(tp, "symptoms", obj, False, None)
    assert "no id" in refuse(fac, "supermetrics", obj, False, None)
    assert refuse(fac, "supermetrics", obj, True, None) is None
    assert "factory prefix" in refuse(fac, "alerts", obj, True, None)


# ---------------------------------------------------------------------------
# W4: exit 0 only when every listed item is now absent
# ---------------------------------------------------------------------------

def test_super_metric_refused_as_in_use_exits_3(repo, monkeypatch, capsys):
    _fake, _sym, sms, _ = _instance(monkeypatch, repo, sm_status=409)
    rc = _uninstall(sms)
    out = capsys.readouterr().out
    assert rc == 3 and len(sms.present) == 2
    assert "kept as in use 2" in out


def test_reports_count_as_not_deletable_and_exit_3(repo, capsys):
    items = ReportsHandler().delete(["[VCF CF] R"], None).items
    counts = {k: 0 for k in syncer._SUMMARY_LABELS}
    for i in items:
        counts[syncer._delete_outcome(i)] += 1
    rc = syncer._uninstall_summary(type("B", (), {"name": "b"})(), counts, False)
    out = capsys.readouterr().out
    assert rc == 3 and "not deletable by uninstall 1" in out and "Reports" in out


def test_already_absent_is_exit_0(repo, monkeypatch, capsys):
    fake, sym, _sms, _ = _instance(monkeypatch, repo, sm_entries={}, symptoms=[])
    fake.alerts.clear()
    fake.recs.clear()
    rc = _uninstall(_SmSession({}))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "removed 0, already absent 5" in out


@pytest.mark.parametrize("kw,bucket", [
    ({"status": "ok"}, "removed"),
    ({"status": "skipped", "message": "not found on instance"}, "absent"),
    ({"status": "skipped", "message": "something unclassified"}, "other"),
    ({"status": "failed", "message": "boom"}, "failed"),
    ({"status": "skipped", "message": "k", "outcome": "in_use"}, "in_use"),
])
def test_delete_outcome_buckets(kw, bucket):
    assert syncer._delete_outcome(ItemResult("x", **kw)) == bucket


# ---------------------------------------------------------------------------
# N3: sync --all skips release manifests
# ---------------------------------------------------------------------------

def test_sync_all_skips_release_manifests(repo, monkeypatch, capsys):
    os.remove(repo / "bundles" / "spm.yaml")

    def no_auth():
        raise AssertionError("authenticated for a release manifest")
    monkeypatch.setattr(syncer, "_authenticate", no_auth)
    rc = syncer.sync_all_bundles("bundles")
    out = capsys.readouterr().out
    assert rc == 0
    assert "Skipping 1 release manifest" in out and "No bundles to sync" in out


@pytest.mark.xdist_group("real_corpus")
def test_real_repo_scan_works_from_another_directory(tmp_path, monkeypatch):
    """B2 on the real corpus: the vks bundle's report resolves its view from
    the repo root, not the working directory, so the scan loads from
    anywhere (it once failed, naming the report, from outside the repo)."""
    monkeypatch.chdir(tmp_path)
    names = {b.name for b in syncer.load_sharing_manifests(
        REPO_ROOT / "bundles" / "storage-path-monitoring.yaml")}
    assert {"storage-path-monitoring", "vks-core-consumption-bundle"} <= names
