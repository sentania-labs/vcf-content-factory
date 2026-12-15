"""Bundle uninstall's cross-bundle sharing guard (live run of #388, 2026-12-14).

On 8.18.7, 9.0.2 and 9.1.1 ``sync --uninstall bundles/storage-path-monitoring
.yaml`` exited 0, printed "N file(s) shared with other sync-enabled bundle(s),
skipping deletion" for every type, and deleted nothing. The guard compared
bundles by object identity, and the CLI loads ``all_bundles`` separately, so
the uninstalled bundle's own manifest was in it as a different object and
every file "shared" with itself. Symptoms would not have been deleted either:
uninstall passed their YAML paths and the symptoms handler looks a path up
as a name.

Everything below the handler interface is faked at the HTTP layer (alerts and
recommendations: the Suite API fake from the #388 tests) or at the client
call the handler makes (super metrics, symptoms).
"""
from __future__ import annotations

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

import vcfcf_symptoms.handler as symptoms_handler_mod  # noqa: E402
from vcfcf_alerts.client import VCFOpsAlertsClient  # noqa: E402
from vcfcf_alerts.handler import AlertsHandler  # noqa: E402
from vcfcf_alerts.loader import load_recommendations  # noqa: E402
from vcfcf_packaging import cli as packaging_cli  # noqa: E402
from vcfcf_packaging.loader import load_all_bundles  # noqa: E402
from vcfcf_packaging.syncer import uninstall_bundle  # noqa: E402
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


def _manifest(**lists):
    return {"name": lists.pop("name"), "description": "d",
            **{k: [f"content/{k}/{f}" for f in v] for k, v in lists.items()}}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """The storage-path-monitoring bundle, its release manifest, and its
    content copied from this repo."""
    for ctype, files in FILES.items():
        d = tmp_path / "content" / ctype
        d.mkdir(parents=True)
        for f in files:
            shutil.copy(REPO_ROOT / "content" / ctype / f, d / f)
    (tmp_path / "bundles" / "releases").mkdir(parents=True)
    (tmp_path / "bundles" / "spm.yaml").write_text(yaml.safe_dump(
        _manifest(name="storage-path-monitoring", **FILES)))
    (tmp_path / "bundles" / "releases" / "spm.yaml").write_text(yaml.safe_dump({
        "name": "storage-path-monitoring", "version": "1.0", "description": "d",
        "artifacts": [{"source": "bundles/spm.yaml", "headline": True}],
        "deprecates": [], "release_notes": ""}))
    monkeypatch.chdir(tmp_path)
    return tmp_path


class _SmSession:
    """The two calls the super metrics handler's delete makes."""

    def __init__(self, names):
        self.present = {n: f"sm-{i}" for i, n in enumerate(names)}
        self.deleted = []

    def find_by_name(self, name):
        return {"id": self.present[name]} if name in self.present else None

    def _request(self, method, path, **kw):
        assert method == "DELETE"
        sid = path.rsplit("/", 1)[1]
        self.deleted.append(sid)
        self.present = {n: i for n, i in self.present.items() if i != sid}

        class R:
            status_code = 204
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


def _instance(monkeypatch, repo):
    """A fake instance holding everything the bundle installs."""
    from vcfcf_packaging.loader import load_bundle
    b = load_bundle(repo / "bundles" / "spm.yaml")
    rec_key = load_recommendations(repo / "content" / "recommendations")[0].id
    fake = FakeOps(alerts=[{"id": ALERT_ID, "name": ALERT_NAME,
                            "states": [{"recommendationPriorityMap": {rec_key: 1}}]}],
                   recs={rec_key: "text"})
    monkeypatch.setattr(VCFOpsAlertsClient, "from_env",
                        classmethod(lambda cls, **kw: _client(fake)))
    sym = _SymClient([s.name for s in b.symptoms])
    monkeypatch.setattr(symptoms_handler_mod.VCFOpsSymptomsClient, "from_env",
                        classmethod(lambda cls, **kw: sym))
    sms = _SmSession([s.name for s in b.supermetrics])
    return fake, sym, sms, rec_key


HANDLERS = [SuperMetricsHandler(), SymptomsHandler(), AlertsHandler()]


def _uninstall(repo, sms):
    return uninstall_bundle("bundles/spm.yaml", handlers=HANDLERS, session=sms,
                            all_bundles=load_all_bundles("bundles"))  # as the CLI loads it


def test_bundle_with_its_own_release_manifest_uninstalls_fully(repo, monkeypatch, capsys):
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = _uninstall(repo, sms)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert fake.alerts == {}
    assert rec_key not in fake.recs
    assert sym.present == {}
    assert sms.present == {}
    assert "WARN" not in out, out
    assert "removed 5, kept as shared 0" in out


def test_symptoms_are_deleted_by_name_not_path(repo, monkeypatch, capsys):
    fake, sym, sms, _ = _instance(monkeypatch, repo)
    _uninstall(repo, sms)
    assert sym.lookups == [SYM_NAME]


def test_file_shared_with_another_bundle_is_kept_and_sharer_named(repo, monkeypatch, capsys):
    shared_sm = FILES["supermetrics"][1]
    (repo / "bundles" / "other.yaml").write_text(yaml.safe_dump(
        _manifest(name="other-bundle", supermetrics=[shared_sm])))
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    kept_name = yaml.safe_load((repo / "content" / "supermetrics" / shared_sm).read_text())["name"]
    rc = _uninstall(repo, sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert list(sms.present) == [kept_name]           # only the shared SM survives
    assert fake.alerts == {} and rec_key not in fake.recs and sym.present == {}
    line = next(ln for ln in out.splitlines() if "kept" in ln and kept_name in ln)
    assert line.lstrip().startswith("WARN  supermetrics:")
    assert "'other-bundle' (" in line and "other.yaml" in line
    assert "removed 4, kept as shared 1" in out
    assert "NOTHING REMOVED" not in out


def test_recommendation_shared_with_another_bundle_is_kept_and_named(repo, monkeypatch, capsys):
    (repo / "bundles" / "other.yaml").write_text(yaml.safe_dump(
        _manifest(name="other-bundle", recommendations=FILES["recommendations"])))
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = _uninstall(repo, sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert fake.alerts == {}                           # the alert still goes
    assert rec_key in fake.recs                        # its recommendation stays
    assert ("DELETE", f"/api/recommendations/{rec_key}", None) not in fake.calls
    line = next(ln for ln in out.splitlines() if "kept" in ln and rec_key in ln)
    assert line.lstrip().startswith("WARN  recommendations:") and "'other-bundle'" in line


def test_everything_shared_says_nothing_removed_and_exits_3(repo, monkeypatch, capsys):
    (repo / "bundles" / "twin.yaml").write_text(yaml.safe_dump(
        _manifest(name="twin", **FILES)))
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = _uninstall(repo, sms)
    out = capsys.readouterr().out
    assert rc == 3
    assert ALERT_ID in fake.alerts and rec_key in fake.recs
    assert len(sms.present) == 2 and sym.present
    assert "NOTHING REMOVED" in out and "removed 0, kept as shared 5" in out


def test_force_still_deletes_shared_content(repo, monkeypatch, capsys):
    (repo / "bundles" / "twin.yaml").write_text(yaml.safe_dump(
        _manifest(name="twin", **FILES)))
    fake, sym, sms, rec_key = _instance(monkeypatch, repo)
    rc = uninstall_bundle("bundles/spm.yaml", force=True, handlers=HANDLERS, session=sms,
                          all_bundles=None)
    assert rc == 0, capsys.readouterr()
    assert fake.alerts == {} and rec_key not in fake.recs and not sms.present


def test_sync_disabled_bundle_does_not_protect(repo, monkeypatch, capsys):
    doc = _manifest(name="off", **FILES)
    doc["sync"] = False
    (repo / "bundles" / "off.yaml").write_text(yaml.safe_dump(doc))
    fake, sym, sms, _ = _instance(monkeypatch, repo)
    assert _uninstall(repo, sms) == 0


def test_release_manifest_of_another_item_does_not_protect(repo, monkeypatch, capsys):
    """Decision: a release manifest names what a release ships; sync never
    installs one (the bundle loader reads no content from it), so it is not a
    sharer, even when its artifact is a file this bundle lists."""
    sm = FILES["supermetrics"][0]
    (repo / "bundles" / "releases" / "sm.yaml").write_text(yaml.safe_dump({
        "name": "path-count-supermetric", "version": "1.0", "description": "d",
        "artifacts": [{"source": f"content/supermetrics/{sm}", "headline": True}]}))
    fake, sym, sms, _ = _instance(monkeypatch, repo)
    assert _uninstall(repo, sms) == 0
    assert not sms.present


def test_cli_refuses_when_other_bundles_cannot_be_read(repo, monkeypatch, capsys):
    """An unreadable manifest used to drop the check and delete everything."""
    (repo / "bundles" / "broken.yaml").write_text("name: broken\nsupermetrics: [content/nope.yaml]\n")
    called = []
    monkeypatch.setattr("vcfcf_packaging.syncer.uninstall_bundle",
                        lambda *a, **k: called.append(1) or 0)
    rc = packaging_cli.main(["sync", "--uninstall", "bundles/spm.yaml"])
    assert rc == 1 and not called
    assert "nothing deleted" in capsys.readouterr().err
