"""Both installers through the REAL bundle path: bundle discovery, the
content registry, the per-bundle install, and the summary, with only the
network stubbed (2026-12-14).

Two defects this guards:

- A bundle with views and no dashboard imported nothing (the views ship in
  the dashboards step, which ran only on the dashboards key) and still
  printed "Done. All content installed successfully." (live QA on 9.0.2 and
  9.1.1; reproduced on main's template too). Now the views import alone and
  get the same OK / NOT CONFIRMED / ERROR verdict as with a dashboard.
- The summary keyed its NOT CONFIRMED wording on the attention text, which
  the per-bundle step had already prefixed with "[<bundle>] ", so a real
  install with an unconfirmed import still said "nothing failed" (Codex P2 on
  PR #392). The verdict is now carried on its own; these runs go through the
  prefixing step, not the helpers alone.

install.ps1 runs the same tree through tests/fixtures/install_ps1_bundle_path_harness.ps1
and must print the same lines and exit the same way.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

from ps_runner import ps_exe, run_ps_file  # noqa: F401  (ps_exe is a fixture)

REPO = Path(__file__).resolve().parents[1]
TEMPLATES = REPO / "src" / "vcfcf_packaging" / "templates"
PS_HARNESS = Path(__file__).parent / "fixtures" / "install_ps1_bundle_path_harness.ps1"

needs_pwsh = pytest.mark.usefixtures("ps_exe")

VIEWS_XML = ('<?xml version="1.0" encoding="UTF-8"?>\n<Content><Views>'
             '<ViewDef id="v-1"><Title>[VCF CF] Probe View</Title></ViewDef>'
             '</Views></Content>\n')


def _env(*summaries):
    return {"state": "FINISHED", "errorCode": "NONE", "errorMessages": [],
            "operationSummaries": list(summaries), "type": "IMPORT"}


def _views(total, imported):
    return {"contentType": "VIEW_DEFINITIONS", "total": total, "imported": imported,
            "skipped": 0, "failed": 0, "state": "FINISHED", "errorMessages": [],
            "infoMessages": [], "type": "import"}


#: (id, import result, exit code, closing line, attention heading or None)
CASES = [
    ("confirmed", _env(_views(1, 1)), 0, "Done. All content installed successfully.", None),
    ("not-confirmed", _env(), 0,
     "Done. No failure was reported, but not every import is confirmed; see the attention "
     "list at the end of this output.",
     "1 item(s) need attention (no failure was reported, but these need a look):"),
    ("lost", _env(_views(1, 0)), 2, "Done with 1 warning(s):", None),
]


@pytest.fixture(scope="module")
def install_mod():
    spec = importlib.util.spec_from_file_location("_install_template_bundle_path",
                                                  TEMPLATES / "install.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_bundle_path"] = mod
    spec.loader.exec_module(mod)
    return mod


def _views_only_tree(root: Path) -> Path:
    """The layout the builder writes for a bundle with views and nothing else
    (vcfcf_core.packaging.assembly: bundles/<slug>/bundle.json and
    content/views_content.xml)."""
    b = root / "bundles" / "views-only-probe"
    (b / "content").mkdir(parents=True)
    (b / "content" / "views_content.xml").write_text(VIEWS_XML, encoding="utf-8")
    (b / "bundle.json").write_text(json.dumps({
        "name": "views-only-probe", "display_name": "Views Only Probe", "description": "",
        "content": {"views": {"file": "content/views_content.xml",
                              "items": [{"uuid": "v-1", "name": "[VCF CF] Probe View"}]}}}),
        encoding="utf-8")
    return root


class _Resp:
    status_code = 404
    headers: dict = {}

    def json(self):
        return None


def _run_py(install_mod, monkeypatch, capsys, root, envelope):
    sent = []

    class _Client:
        def __init__(self, *a, **k):
            self._user = "admin"

        def authenticate(self):
            pass

        def discover_marker_filename(self):
            return "1L.v1"

        def get_current_user(self):
            return {"id": "u1"}

        def _req(self, method, path, **kw):
            assert (method, path) == ("GET", "/api/deployment/licenses")
            return _Resp()  # 9.x: no license endpoint

        def import_content_zip(self, blob, label):
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                sent.append({"label": label, "members": sorted(z.namelist())})
            return json.loads(json.dumps(envelope))

    monkeypatch.setattr(install_mod, "Client", _Client)
    monkeypatch.setattr(install_mod, "SCRIPT_DIR", root)
    code = 0
    try:
        install_mod._run_install(
            argparse.Namespace(skip_enable=True, force=False, ignore_expired_license=False,
                               skip_materialization_check=True, materialization_wait=0),
            "ops.example.test", "admin", "Local", "pw", False, install_mod._discover_bundles())
    except SystemExit as exc:
        code = exc.code
    return code, [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()], sent


@pytest.mark.parametrize("name,envelope,code,done,heading", CASES, ids=[c[0] for c in CASES])
def test_install_py_views_only_bundle(install_mod, monkeypatch, capsys, tmp_path,
                                      name, envelope, code, done, heading):
    got_code, lines, sent = _run_py(install_mod, monkeypatch, capsys,
                                    _views_only_tree(tmp_path), envelope)
    # The views are sent, alone: no dashboard members in the zip.
    assert sent == [{"label": "views",
                     "members": ["1L.v1", "configuration.json", "views.zip"]}]
    assert got_code == code
    assert done in lines
    assert "Done. All content installed successfully." not in lines or name == "confirmed"
    if heading:
        assert heading in lines
        # The attention line carries the bundle prefix; the wording did not
        # depend on reading it.
        assert any(ln.startswith("  ATTENTION  [Views Only Probe] NOT CONFIRMED: ")
                   for ln in lines)
        assert "(nothing failed, but these need a look)" not in " ".join(lines)
        assert "Done. No failures, but see the attention list" not in " ".join(lines)
    if name == "confirmed":
        assert "  OK  Imported 1 view(s)" in lines


@needs_pwsh
@pytest.mark.parametrize("name,envelope,code,done,heading", CASES, ids=[c[0] for c in CASES])
def test_install_ps1_matches_install_py(install_mod, monkeypatch, capsys, tmp_path,
                                        name, envelope, code, done, heading):
    root = _views_only_tree(tmp_path / "tree")
    py_code, py_lines, py_sent = _run_py(install_mod, monkeypatch, capsys, root, envelope)
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps({"root": str(root), "envelope": envelope}), encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert "HARNESS ERROR" not in proc.stderr, proc.stderr
    assert proc.returncode == py_code == code, f"{proc.stdout}\n{proc.stderr}"
    ps_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert ps_lines == py_lines
    assert json.loads(out.read_text(encoding="utf-8-sig")) == py_sent
