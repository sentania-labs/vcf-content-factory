"""Distribution installers apply the report feature floor at install time (issue #369).

8.18.7 refuses a report template whose CoverPage carries ``<FontColor>`` and
the template is silently not created; 9.0.2 and 9.1.1 import it
(knowledge/context/wire-formats/template_fidelity_wire_format.md §Feature
version floors). Live sync and Tier 2 pak builds gate on
``REPORT_FEATURE_MEASURED`` with the ``feature_fallback: {font_color: omit}``
opt-in; ``install.py`` / ``install.ps1`` imported the pre-rendered XML as it
was. Now the builder writes the per-report features and the measured floor
into bundle.json, and both installers apply live sync's rule by the
instance's version: omit (and say so) where the report opts in, refuse
before anything is imported on a build measured to refuse it, warn and
import on an unmeasured or unreadable one.

Layers, fakes only, no live instance:

1. The builder's bundle.json entry carries the floor from the one table.
2. install.py's plan matches ``apply_feature_fallback(..., "omit")`` +
   ``feature_import_check`` on every version: the same XML (byte for byte,
   the factory's render of the variant), the same notes and warnings, the
   same refusal up to the installer's own remedy.
3. install.py entry points: the 8.18.7 omission through ``_install_reports``
   (the zip it sends), the refusal before any import through ``_run_install``.
4. install.ps1 under ``pwsh``: the same plans, compared with install.py.
"""
from __future__ import annotations

import argparse
import importlib.util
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

from vcfcf_core.packaging.assembly import _build_reports_entry  # noqa: E402
from vcfcf_core.reports import loader as rl  # noqa: E402
from vcfcf_core.reports.loader import (  # noqa: E402
    ReportDef,
    ReportSettings,
    Section,
    SubjectType,
    apply_feature_fallback,
    feature_import_check,
)
from vcfcf_core.reports.render import render_report_xml  # noqa: E402

from ps_runner import ps_exe, run_ps_file  # noqa: E402,F401  (ps_exe is a fixture)

TEMPLATES = SRC / "vcfcf_packaging" / "templates"
PS_HARNESS = Path(__file__).resolve().parent / "fixtures" / "install_ps1_report_feature_harness.ps1"
needs_pwsh = pytest.mark.usefixtures("ps_exe")

R1 = "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c41"
R2 = "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c42"
R3 = "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c43"
R4 = "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c44"
VIEW = "5a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c40"


@pytest.fixture(scope="module")
def install_mod():
    path = TEMPLATES / "install.py"
    spec = importlib.util.spec_from_file_location("_install_template_rf", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_rf"] = mod
    spec.loader.exec_module(mod)
    return mod


def _rd(rid, name, *, font_color=None, colorize=None, fallback=None):
    sections = [Section(type="CoverPage", cover_colorize=colorize, font_color=font_color),
                Section(type="TableOfContents"),
                Section(type="View", view_name="v", view_id=VIEW)]
    return ReportDef(
        name=name, description="probe",
        subject_types=[SubjectType("VMWARE", "VirtualMachine", "self")],
        sections=sections, settings=ReportSettings(), id=rid,
        feature_fallback={"font_color": fallback} if fallback else {},
    )


#: Opted-in with colorize kept; opted-in with font_color alone (the whole
#: ContentFormatting goes); not opted in; no floored feature.
OMIT_BOTH = _rd(R1, "[VCF CF] Omit Both", font_color="000000", colorize=False, fallback="omit")
OMIT_ONLY = _rd(R2, "[VCF CF] Omit Only", font_color="1A2B3C", fallback="omit")
KEEP = _rd(R3, "[VCF CF] Keep", font_color="000000", colorize=True)
PLAIN = _rd(R4, "[VCF CF] Plain", colorize=False)

SETS = {
    "opted_in": [OMIT_BOTH, OMIT_ONLY, PLAIN],
    "mixed": [OMIT_BOTH, KEEP, PLAIN, OMIT_ONLY],
    "kept_only": [KEEP],
    "plain": [PLAIN],
    # Python repr() quoting, re-stated in install.ps1 (Format-PyRepr).
    "quoted": [_rd(R1, "[VCF CF] Ops' \\ Cover", font_color="000000", fallback="omit"),
               _rd(R3, "[VCF CF] Both ' and \" quotes", font_color="000000")],
}
VERSIONS = [None, (8, 17), (8, 18, 7), (8, 18, 7, 24000), (8, 18, 8), (9,), (9, 0, 1),
            (9, 0, 2), (9, 1, 1)]


def _refusal_head(text):
    """The factory's refusal up to its remedy; the installer's remedy differs
    (the operator cannot edit the YAML)."""
    cut = text.index("Nothing was imported.") + len("Nothing was imported.")
    return text[:cut]


# --- 1. builder ---------------------------------------------------------------

def test_entry_carries_features_and_the_measured_floor():
    entry = _build_reports_entry(SETS["mixed"])
    by_name = {i["name"]: i for i in entry["items"]}
    assert by_name["[VCF CF] Omit Both"]["features"] == {"font_color": {"sections": [0], "fallback": "omit"}}
    assert by_name["[VCF CF] Keep"]["features"] == {"font_color": {"sections": [0], "fallback": None}}
    assert "features" not in by_name["[VCF CF] Plain"]
    floor = entry["feature_floors"]["font_color"]
    assert floor["floor"] == ".".join(map(str, rl.REPORT_FEATURE_MIN_OPS_VERSION["font_color"]))
    assert floor["refused"] == [".".join(map(str, v)) for v in rl.REPORT_FEATURE_MEASURED["font_color"]["refused"]]
    assert floor["wire"] == rl.REPORT_FEATURE_WIRE["font_color"]
    assert floor["wire_path"] == rl.REPORT_FEATURE_WIRE_PATH["font_color"]


def test_entry_without_a_floored_feature_is_unchanged():
    assert _build_reports_entry([PLAIN]) == {
        "file": "content/reports_content.xml",
        "items": [{"uuid": R4, "name": "[VCF CF] Plain"}],
    }


def test_floor_is_not_restated_in_either_template():
    """The version numbers come from bundle.json, not a second copy."""
    for name in ("install.py", "install.ps1"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        section = text[text.index("Report feature floors (issue #369)"):]
        end = section.index("function Install-Reports" if name.endswith(".ps1")
                            else "def _preflight_report_features")
        section = section[:end]
        for pattern in (r"8,\s*18", r"9,\s*0,\s*2", r"[\"']8\.18\.7[\"']", r"[\"']9\.0\.2[\"']"):
            assert not re.search(pattern, section), (name, pattern)


# --- 2. install.py parity with the factory --------------------------------------

@pytest.mark.parametrize("set_name", sorted(SETS))
@pytest.mark.parametrize("version", VERSIONS, ids=str)
def test_plan_matches_live_sync(install_mod, set_name, version):
    reports = SETS[set_name]
    entry = _build_reports_entry(reports)
    xml, notes, refusal, warning = install_mod._report_feature_plan(
        entry, render_report_xml(reports), version)
    planned, core_notes = apply_feature_fallback(reports, version, unknown_target="omit")
    core_refusal, core_warning = feature_import_check(planned, version)
    assert xml == render_report_xml(planned)
    assert notes == core_notes
    assert warning == core_warning
    if core_refusal is None:
        assert refusal is None
    else:
        assert refusal.startswith(_refusal_head(core_refusal))
        assert refusal.endswith("Install on VCF Operations 9.0.2 or later, or ask the bundle's "
                                "author for a build whose report sets feature_fallback: "
                                "{font_color: omit} (issue #369).")


def test_8_18_7_opted_in_ships_without_fontcolor(install_mod):
    """The #369 case: the element is gone and the omission is named."""
    reports = SETS["opted_in"]
    xml, notes, refusal, warning = install_mod._report_feature_plan(
        _build_reports_entry(reports), render_report_xml(reports), (8, 18, 7))
    assert "FontColor" not in xml
    assert "<ColorizeListView>false</ColorizeListView>" in xml  # colorize kept
    assert refusal is None and warning is None
    assert notes[0].startswith("FEATURE OMITTED: report '[VCF CF] Omit Both': font_color "
                               "(<FontColor> in the CoverPage <ContentFormatting>, 1 section(s)) "
                               "left out (feature_fallback: font_color: omit): the target is VCF "
                               "Operations 8.18.7, below 9.0.2")
    assert len(notes) == 2


def test_strip_touches_only_the_named_report(install_mod):
    reports = [OMIT_BOTH, KEEP]
    xml = render_report_xml(reports)
    out, n = install_mod._rf_strip(xml, R1, "ContentFormatting/FontColor")
    assert n == 1
    assert out == render_report_xml([OMIT_BOTH.without_features(["font_color"]), KEEP])
    assert install_mod._rf_strip(xml, "no-such-id", "ContentFormatting/FontColor") == (xml, 0)


# --- 3. install.py entry points -------------------------------------------------

class _Client:
    version = None

    def __init__(self, *a, **k):
        self._user = "admin"
        self.version_calls = 0
        self.sent = []

    def authenticate(self):
        return None

    def discover_marker_filename(self):
        return "1L.v1"

    def get_current_user(self):
        return {"id": "u1"}

    def get_ops_version(self):
        self.version_calls += 1
        return _Client.version

    def import_content_zip(self, zip_bytes, label, **kw):
        self.sent.append((label, zip_bytes))
        return {"state": "FINISHED", "operationSummaries": [
            {"contentType": "REPORT_DEFINITIONS", "imported": 3, "skipped": 0, "failed": 0,
             "total": 3, "state": "FINISHED"}]}


def _bundle(tmp_path, reports):
    d = tmp_path / "bundle"
    (d / "content").mkdir(parents=True, exist_ok=True)
    (d / "content" / "reports_content.xml").write_text(render_report_xml(reports), encoding="utf-8")
    return {"dir": d, "name": "b",
            "manifest": {"content": {"reports": _build_reports_entry(reports)}}}


def _sent_xml(client):
    (label, blob), = client.sent
    assert label == "reports"
    outer = zipfile.ZipFile(io.BytesIO(blob))
    inner = zipfile.ZipFile(io.BytesIO(outer.read("reports.zip")))
    return inner.read("content.xml").decode("utf-8")


@pytest.mark.parametrize("version, has_font_color", [((8, 18, 7), False), ((9, 1, 1), True),
                                                     (None, False)])
def test_install_reports_sends_the_planned_xml(install_mod, tmp_path, capsys, version, has_font_color):
    """Fails before #369: 8.18.7 was sent <FontColor> and lost the template."""
    _Client.version = version
    client = _Client()
    bundle = _bundle(tmp_path, SETS["opted_in"])
    ctx = {"client": client, "bundle_dir": bundle["dir"], "manifest": bundle["manifest"],
           "marker": "1L.v1", "owner_id": "u1", "warnings": [], "advisories": []}
    install_mod._install_reports(ctx)
    sent = _sent_xml(client)
    assert ("<FontColor>" in sent) is has_font_color
    out = capsys.readouterr().out
    if has_font_color:
        assert ctx["advisories"] == [] and "FEATURE OMITTED" not in out
    else:
        assert len(ctx["advisories"]) == 2
        assert all(a.startswith("FEATURE OMITTED: ") for a in ctx["advisories"])
        assert f"  NOTE  {ctx['advisories'][0]}" in out
    assert ctx["warnings"] == []


def _run_install(install_mod, monkeypatch, tmp_path, version, reports, one_bundle=None):
    _Client.version = version
    monkeypatch.setattr(install_mod, "Client", _Client)
    monkeypatch.setattr(install_mod, "_install_one_bundle",
                        one_bundle or (lambda *a: pytest.fail("nothing may be imported")))
    monkeypatch.setattr(install_mod, "_report_materialization", lambda *a, **k: ([], []))
    return install_mod._run_install(argparse.Namespace(skip_enable=True, force=False),
                                    "ops.example.test", "admin", "local", "pw", False,
                                    [_bundle(tmp_path, reports)])


def test_run_install_refuses_before_any_import(install_mod, monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        _run_install(install_mod, monkeypatch, tmp_path, (8, 18, 7), SETS["mixed"])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert ("ERROR: refused before import: this instance is VCF Operations 8.18.7, which "
            "refuses report '[VCF CF] Keep' sections[0] font_color") in err
    assert "Nothing was imported." in err


def test_run_install_warns_on_unmeasured_and_imports(install_mod, monkeypatch, tmp_path, capsys):
    ran = []
    _run_install(install_mod, monkeypatch, tmp_path, (9, 0, 1), SETS["kept_only"],
                 one_bundle=lambda *a: ran.append(a[1]["report_feature_version"]) or (0, [], []))
    assert ran == [(True, (9, 0, 1))]
    assert ("WARN  this instance is VCF Operations 9.0.1, below the floor of report "
            "'[VCF CF] Keep' sections[0] font_color") in capsys.readouterr().out


def test_run_install_without_floored_features_reads_no_version(install_mod, monkeypatch, tmp_path):
    seen = []
    _run_install(install_mod, monkeypatch, tmp_path, (8, 18, 7), SETS["plain"],
                 one_bundle=lambda *a: seen.append(a[1]["report_feature_version"]) or (0, [], []))
    assert seen == [(False, None)]


# --- 4. install.ps1 (pwsh) ------------------------------------------------------

@needs_pwsh
def test_install_ps1_matches_install_py(tmp_path, install_mod):
    cases = []
    for set_name in sorted(SETS):
        reports = SETS[set_name]
        for v in VERSIONS:
            cases.append({"entry": _build_reports_entry(reports), "xml": render_report_xml(reports),
                          "version": list(v) if v is not None else None})
    install_bundle = _bundle(tmp_path, SETS["opted_in"])
    scenario = {
        "cases": cases,
        "install": {"entry": install_bundle["manifest"]["content"]["reports"],
                    "xml": render_report_xml(SETS["opted_in"]),
                    "release_name": "vRealize Operations 8.18.7.24000"},
        "preflight": {"entry": _build_reports_entry(SETS["mixed"]),
                      "xml": render_report_xml(SETS["mixed"]),
                      "release_name": "VCF Operations 8.18.7.0"},
    }
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps(scenario), encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    got = json.loads(out.read_text(encoding="utf-8-sig"))
    assert len(got["cases"]) == len(cases)
    for case, ps in zip(cases, got["cases"]):
        v = tuple(case["version"]) if case["version"] is not None else None
        xml, notes, refusal, warning = install_mod._report_feature_plan(case["entry"], case["xml"], v)
        label = (case["entry"]["items"][0]["name"], v)
        assert ps["xml"] == xml, label
        assert list(ps["notes"] or []) == notes, label
        assert ps["refusal"] == refusal, label
        assert ps["warning"] == warning, label

    inst = got["install"]
    assert "<FontColor>" not in inst["sent_xml"]
    assert len(inst["advisories"]) == 2 and all(a.startswith("FEATURE OMITTED: ") for a in inst["advisories"])
    assert any(ln == f"  NOTE  {inst['advisories'][0]}" for ln in inst["lines"])
    assert inst["warnings"] == []

    pre = got["preflight"]
    _xml, _n, want_refusal, _w = install_mod._report_feature_plan(
        scenario["preflight"]["entry"], scenario["preflight"]["xml"], (8, 18, 7))
    assert pre["failed"] == "refused before import: " + want_refusal


def test_attention_heading_is_true_for_an_omission(install_mod, capsys):
    """A FEATURE OMITTED note goes in the attention trailer, and that report
    WAS imported, so the heading must not say content did not change (N3)."""
    for name in ("install.py", "install.ps1"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert "content on the instance did not change" not in text, name
        assert "(nothing failed, but these need a look)" in text, name
