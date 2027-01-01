"""Stock recommendation ids in the stock-content baseline (issue #394).

A recommendation is deleted by its key, and a REST delete of a stock one
takes effect, so the baseline must know which keys VCF Operations ships.
This file pins:

1. The generator pieces the recommendation section needed: inventories
   whose ids hold spaces, the adapter-kind exclusion read from the key, the
   factory keys collected from recommendation YAML (tree and git history),
   and the single-type update that leaves every other type untouched.
2. The committed baseline itself: recommendations are there, per version,
   and no factory or excluded-pak key is among them.
3. What the bundle uninstall does with that: a third-party bundle's
   recommendation under a stock key is kept.

No live instance: every input is a fixture or the committed file.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vcfcf_core.stock_ids import generate as gen  # noqa: E402
from vcfcf_core.stock_ids import guard  # noqa: E402
from vcfcf_packaging import stock_ids as ps  # noqa: E402

STOCK_KEY = "Recommendation-df-VMWARE-AddCPUToHost"
#: A key whose adapter-kind segment holds spaces: split at the tab, not the
#: first blank.
SPACED_KEY = "Recommendation-df-vCenter Operations Adapter-Check_the_collector"


def _obs(rid, instance, version, name=""):
    return gen.Observation("recommendation", rid, name, instance, version)


# --- inventories ------------------------------------------------------------------

def test_tab_inventory_keeps_an_id_with_spaces():
    text = f"# GET /api/recommendations\n{SPACED_KEY}\tCheck the collector first\n{STOCK_KEY}\t\n"
    obs = gen.parse_inventory(text, "recommendation", "lab-a", "9.1.1")
    assert [(o.id, o.name) for o in obs] == [
        (SPACED_KEY, "Check the collector first"), (STOCK_KEY, "")]


def test_whitespace_inventory_is_read_as_before():
    obs = gen.parse_inventory("AlertDefinition-x  An alert\n", "alert", "lab-a", "9.1.1")
    assert [(o.id, o.name) for o in obs] == [("AlertDefinition-x", "An alert")]


@pytest.mark.parametrize("ctype", [t for t in gen.CONTENT_TYPES if t != "recommendation"])
def test_the_tab_split_is_for_recommendations_only(ctype):
    """Review N5. Every other type's id never holds a space, and its
    inventories are split at the first whitespace as they always were: a
    tab inside the name does not move the split, and an id followed by a
    blank is not glued to the start of a name that holds a tab."""
    obs = gen.parse_inventory("id-1 Name with\ta tab\nid-2\tTabbed name\n", ctype, "lab-a", "9.1.1")
    assert [(o.id, o.name) for o in obs] == [("id-1", "Name with\ta tab"), ("id-2", "Tabbed name")]
    # The same first line read as a recommendation splits at the tab.
    rec = gen.parse_inventory("id-1 Name with\ta tab\n", "recommendation", "lab-a", "9.1.1")
    assert [(o.id, o.name) for o in rec] == [("id-1 Name with", "a tab")]


# --- which recommendation is product-shipped ----------------------------------------

def test_kind_segment_of_the_key_is_what_is_excluded():
    assert gen.excluded_recommendation_kind(
        "Recommendation-df-vcfcf_compliance-Fix_it", ["vcfcf_"]) == "vcfcf_"
    assert gen.excluded_recommendation_kind(
        "recommendation-df-VCFCF_compliance-Fix_it", ["vcfcf_"]) == "vcfcf_"
    assert gen.excluded_recommendation_kind(STOCK_KEY, ["vcfcf_", "unifi_controller"]) is None
    # A user-defined key carries no adapter kind: nothing to read.
    assert gen.excluded_recommendation_kind(
        "Recommendation-ud-0b5a7f0e-0000-4000-8000-000000000001", ["0b5a"]) is None


def test_the_rule_for_a_stock_recommendation():
    """Stock: seen on two instances, and not a factory key, a marked name or
    an excluded pak's key. The key grammar decides nothing: a
    Recommendation-ud-<uuid> key seen on two instances is product-shipped."""
    ud = "Recommendation-ud-0b5a7f0e-0000-4000-8000-000000000001"
    # One instance is one version: A 8.18.7, B 9.0.2, C 9.1.1, D 9.1.2.
    obs = [
        _obs(STOCK_KEY, "A", "8.18.7"), _obs(STOCK_KEY, "C", "9.1.1"),
        _obs(ud, "C", "9.1.1"), _obs(ud, "D", "9.1.2"),
        _obs("Recommendation-df-VMWARE-Only_here", "C", "9.1.1"),
        _obs("Recommendation-df-vcfcf_compliance-Fix_it", "B", "9.0.2"),
        _obs("Recommendation-df-vcfcf_compliance-Fix_it", "C", "9.1.1"),
        _obs("Recommendation-df-VMWARE-Ours", "B", "9.0.2"),
        _obs("Recommendation-df-VMWARE-Ours", "C", "9.1.1"),
        _obs("Recommendation-df-VMWARE-Marked", "B", "9.0.2", "vCommunity: do this"),
        _obs("Recommendation-df-VMWARE-Marked", "C", "9.1.1", "vCommunity: do this"),
    ]
    build = gen.build_baseline(
        obs, factory_ids=["recommendation-df-vmware-ours"],
        exclude_name_markers=list(gen.DEFAULT_NAME_MARKERS) + ["vCommunity"],
        exclude_adapter_kind_prefixes=["vcfcf_"])
    ids = build.baseline["ids"]["recommendation"]
    assert set(ids) == {STOCK_KEY, ud}
    assert ids[STOCK_KEY]["versions"] == ["8.18.7", "9.1.1"]
    reasons = {c.id: c.reason for c in build.candidates}
    assert "adapter kind segment of the key" in reasons["Recommendation-df-vcfcf_compliance-Fix_it"]
    assert "factory id" in reasons["Recommendation-df-VMWARE-Ours"]
    assert "marker" in reasons["Recommendation-df-VMWARE-Marked"]
    assert "Recommendation-df-VMWARE-Only_here" in reasons


# --- factory keys -----------------------------------------------------------------

def test_recommendation_key_of_a_yaml():
    assert ps._recommendation_key_of(
        "name: '[VCF CF] Investigate Storage Path Degradation'\nadapter_kind: VMWARE\n"
        "description: x\n") == "Recommendation-df-VMWARE-Investigate_Storage_Path_Degradation"
    assert ps._recommendation_key_of("id: Recommendation-df-X-y\nname: n\n") == "Recommendation-df-X-y"
    assert ps._recommendation_key_of("name: no kind\n") is None
    assert ps._recommendation_key_of("- a list\n") is None
    assert ps._recommendation_key_of("{not: [yaml") is None


def test_factory_keys_come_from_recommendation_directories_only(tmp_path):
    (tmp_path / "content" / "recommendations").mkdir(parents=True)
    (tmp_path / "content" / "alerts").mkdir(parents=True)
    (tmp_path / "content" / "recommendations" / "a.yaml").write_text(
        "name: '[VCF CF] Do A'\nadapter_kind: VMWARE\ndescription: d\n", encoding="utf-8")
    (tmp_path / "content" / "alerts" / "b.yaml").write_text(
        "name: '[VCF CF] Not a recommendation'\nadapter_kind: VMWARE\n", encoding="utf-8")
    assert ps._recommendation_keys_in_tree(tmp_path) == {"recommendation-df-vmware-do_a"}
    ids, notes = ps.collect_factory_ids([tmp_path], [], None)
    assert "recommendation-df-vmware-do_a" in ids
    assert any("recommendation" in n for n in notes)


def test_factory_keys_include_a_recommendation_renamed_since(tmp_path):
    """A recommendation renamed or deleted in the repo keeps its old key on
    every instance it was installed on, so history is read too."""
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test",
                        "-c", "commit.gpgsign=false", *args],
                       cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    rec = tmp_path / "content" / "recommendations" / "r.yaml"
    rec.parent.mkdir(parents=True)
    rec.write_text("name: '[VCF CF] Old Name'\nadapter_kind: VMWARE\ndescription: d\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    rec.write_text("name: '[VCF CF] New Name'\nadapter_kind: VMWARE\ndescription: d\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "two")
    rec.unlink()
    git("add", "-A")
    git("commit", "-q", "-m", "three")
    assert ps._recommendation_keys_in_git_history(tmp_path) == {
        "recommendation-df-vmware-old_name", "recommendation-df-vmware-new_name"}
    assert ps._recommendation_keys_in_tree(tmp_path) == set()


# --- the single-type update ---------------------------------------------------------

def _base() -> dict:
    view_obs = [gen.Observation("view", "v1", "Two", "A", "8.18.7"),
                gen.Observation("view", "v1", "Two", "B", "9.0.2")]
    return gen.build_baseline(
        view_obs, generated="2026-12-01",
        sources=[{"instance": "A", "version": "8.18.7", "kind": "content export",
                  "definitions": {"view": 1}}]).baseline


def _update(version_b="9.1.2") -> dict:
    return gen.build_baseline(
        [_obs(STOCK_KEY, "A", "8.18.7"), _obs(STOCK_KEY, "D", version_b)],
        generated="2027-01-01",
        sources=[{"instance": "D", "version": version_b, "kind": "recommendation inventory",
                  "definitions": {"recommendation": 1}}]).baseline


def test_update_replaces_one_type_and_nothing_else():
    base = _base()
    before = json.dumps({k: base[k] for k in ("generated", "rule")}, sort_keys=True)
    merged = gen.merge_type_update(base, _update(), "recommendation")
    assert merged["ids"]["view"] == base["ids"]["view"]
    assert merged["counts"]["view"] == base["counts"]["view"]
    assert json.dumps({k: merged[k] for k in ("generated", "rule")}, sort_keys=True) == before
    assert list(merged["ids"]["recommendation"]) == [STOCK_KEY]
    assert merged["counts"]["recommendation"]["by_version"] == {"8.18.7": 1, "9.1.2": 1}
    assert merged["updates"] == [{
        "type": "recommendation", "generated": "2027-01-01",
        "rule": merged["updates"][0]["rule"],
        "sources": [{"instance": "D", "version": "9.1.2", "kind": "recommendation inventory",
                     "definitions": {"recommendation": 1}}]}]
    # The loader reads it, and the update's version is one the other types
    # were never measured on.
    b = guard.parse_baseline(gen.render_baseline_json(merged))
    assert b.lookup("recommendation", STOCK_KEY).versions == ("8.18.7", "9.1.2")
    assert guard._baseline_versions_for(b, "recommendation") == ["9.1.2"]
    assert "9.1.2" not in guard._baseline_versions_for(b, "view")


def test_a_second_update_replaces_the_first_and_its_sources():
    once = gen.merge_type_update(_base(), _update("9.1.2"), "recommendation")
    twice = gen.merge_type_update(once, _update("9.1.3"), "recommendation")
    assert len(twice["updates"]) == 1
    assert [s["version"] for s in twice["sources"]] == ["8.18.7", "9.1.3"]
    assert twice["counts"]["recommendation"]["by_version"] == {"8.18.7": 1, "9.1.3": 1}


def test_update_refuses_ids_of_another_type():
    foreign = gen.build_baseline(
        [gen.Observation("view", "v9", "n", "A", "8.18.7"),
         gen.Observation("view", "v9", "n", "B", "9.0.2")]).baseline
    with pytest.raises(ValueError):
        gen.merge_type_update(_base(), foreign, "recommendation")


def _args(**kw):
    base = dict(export=None, inventory=None, custom_export=None, known_content=None,
                exclude_content=None, factory_tree=None, factory_artifacts=None,
                factory_git=None, exclude_name=None, exclude_adapter_kind=None,
                installed_threshold=gen.DEFAULT_INSTALLED_THRESHOLD, generated="2027-01-01",
                out=None, candidates_out=None, only_type=None, base=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_cli_update_mode(tmp_path, capsys):
    base = tmp_path / "base.json"
    base.write_text(gen.render_baseline_json(_base()), encoding="utf-8")
    for label in ("a", "b"):
        (tmp_path / f"{label}.txt").write_text(f"{STOCK_KEY}\tAdd CPU\n{SPACED_KEY}\t\n", encoding="utf-8")
    out = tmp_path / "out.json"
    inv = [f"9.1.1=lab-a=recommendation={tmp_path / 'a.txt'}",
           f"9.1.2=lab-b=recommendation={tmp_path / 'b.txt'}"]
    assert ps.cmd_stock_id_baseline(_args(
        inventory=inv, only_type="recommendation", base=str(base), out=str(out))) == 0
    written = json.loads(out.read_text(encoding="utf-8"))
    # The spaced key has an empty name: "<id><TAB>" still splits at the tab.
    assert set(written["ids"]["recommendation"]) == {STOCK_KEY, SPACED_KEY}
    assert written["ids"]["view"] == _base()["ids"]["view"]
    assert "recommendation replaced" in capsys.readouterr().out

    # --only-type and --base go together; the inputs hold that type only.
    assert ps.cmd_stock_id_baseline(_args(inventory=inv, only_type="recommendation",
                                          out=str(out))) == 1
    (tmp_path / "alerts.txt").write_text("AlertDefinition-x  n\n", encoding="utf-8")
    assert ps.cmd_stock_id_baseline(_args(
        inventory=inv + [f"9.1.1=lab-a=alert={tmp_path / 'alerts.txt'}"],
        only_type="recommendation", base=str(base), out=str(out))) == 1
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    assert ps.cmd_stock_id_baseline(_args(
        inventory=inv, only_type="recommendation", base=str(tmp_path / "broken.json"),
        out=str(out))) == 1
    err = capsys.readouterr().err
    assert "go together" in err and "also hold alert" in err and "--base" in err


# --- the committed baseline ---------------------------------------------------------

@pytest.fixture
def committed():
    guard._CACHE.clear()
    yield guard.load_baseline()
    guard._CACHE.clear()


def test_committed_baseline_holds_recommendations_per_version(committed):
    raw = json.loads(guard.default_baseline_path().read_text(encoding="utf-8"))
    by_version = raw["counts"]["recommendation"]["by_version"]
    assert set(by_version) == {"8.18.7", "9.0.2", "9.1.1", "9.1.2"}
    assert all(n > 300 for n in by_version.values()), by_version
    assert committed.count("recommendation") == raw["counts"]["recommendation"]["total"] > 800
    assert committed.lookup("recommendation", STOCK_KEY) is not None
    assert "recommendation" not in guard.unchecked_types(committed)
    # 9.1.2 is measured for recommendations only: no other type claims it.
    assert guard._baseline_versions_for(committed, "recommendation") == [
        "8.18.7", "9.0.2", "9.1.1", "9.1.2"]
    for ctype in ("view", "dashboard", "report", "symptom", "alert", "supermetric"):
        assert "9.1.2" not in guard._baseline_versions_for(committed, ctype), ctype
    assert [u["type"] for u in raw["updates"]] == ["recommendation"]


def test_committed_baseline_holds_no_factory_or_pak_recommendation(committed):
    keys = [guard.normalize_id(e.id) for e in committed.entries() if e.type == "recommendation"]
    factory = ps._recommendation_keys_in_tree(REPO_ROOT / "content")
    assert factory, "the repo has recommendation YAML"
    assert not factory & set(keys)
    for prefix in ("vcfcf_", "unifi_controller", "synology_diskstation", "vcommunity"):
        assert not [k for k in keys if k.startswith("recommendation-df-" + prefix)], prefix
    assert all(k.startswith(("recommendation-df-", "recommendation-ud-")) for k in keys)


def test_committed_baseline_holds_no_retired_pak_recommendation(committed):
    """Review W5. The recommendation section was generated with a checkout
    of the retired vsanperf pak as a factory tree; nothing in this repo
    produces that pak's keys any more. Run without that checkout, the
    documented command calls its recommendation stock (the key has the
    VMWARE kind segment and is on two labs). The committed list is what
    notices such a key arriving in a regenerated baseline."""
    listed = [ln.strip() for ln in (REPO_ROOT / "tests" / "fixtures" /
                                    "retired_pak_recommendation_keys.txt").read_text(
                                        encoding="utf-8").splitlines()
              if ln.strip() and not ln.startswith("#")]
    assert "Recommendation-df-VMWARE-vSAN_Enable_Performance_Service" in listed
    for key in listed:
        assert committed.lookup("recommendation", key) is None, key
        assert committed.lookup("recommendation", key.lower()) is None, key


def test_a_factory_recommendation_passes_the_guard_and_a_stock_key_does_not(committed):
    ok = guard.Definition("recommendation",
                          "Recommendation-df-VMWARE-Investigate_Storage_Path_Degradation", "", "r.yaml")
    bad = guard.Definition("recommendation", STOCK_KEY, "", "r.yaml")
    assert guard.find_stock_hits([ok], committed) == []
    hits = guard.find_stock_hits([bad], committed)
    assert len(hits) == 1 and "8.18.7" in guard.format_hit(hits[0])
