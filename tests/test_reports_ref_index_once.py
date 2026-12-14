"""Issue #359: the report loader scans its view and dashboard directories
once per ``load_dir`` / ``load_bundle`` call, not once per report."""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from vcfcf_core.packaging import loader as bundle_loader
from vcfcf_core.reports import loader as core

N_REPORTS = 4


def _tree(tmp_path: Path) -> Path:
    (tmp_path / "views").mkdir()
    (tmp_path / "dashboards").mkdir()
    (tmp_path / "reports").mkdir()
    vid, did = str(uuid.uuid4()), str(uuid.uuid4())
    (tmp_path / "views" / "v.yaml").write_text(f"id: {vid}\nname: \"[VCF CF] V\"\n")
    (tmp_path / "dashboards" / "d.yaml").write_text(f"id: {did}\nname: \"[VCF CF] D\"\n")
    for i in range(N_REPORTS):
        (tmp_path / "reports" / f"r{i}.yaml").write_text(
            f"id: {uuid.uuid4()}\n"
            f"name: \"[VCF CF] R{i}\"\n"
            "subject_types:\n  - {adapter_kind: VMWARE, resource_kind: VirtualMachine}\n"
            "sections:\n"
            "  - {type: View, view: \"[VCF CF] V\"}\n"
            "  - {type: Dashboard, dashboard: \"[VCF CF] D\"}\n"
        )
    return tmp_path


@pytest.fixture
def scan_counts(monkeypatch):
    counts = {"views": 0, "dashboards": 0}
    real_v, real_d = core._build_view_index, core._build_dashboard_index

    def v(d):
        counts["views"] += 1
        return real_v(d)

    def d(d_):
        counts["dashboards"] += 1
        return real_d(d_)

    monkeypatch.setattr(core, "_build_view_index", v)
    monkeypatch.setattr(core, "_build_dashboard_index", d)
    return counts


def test_load_dir_scans_each_directory_once(tmp_path, scan_counts):
    root = _tree(tmp_path)
    reports = core.load_dir(root / "reports", root / "views", root / "dashboards")
    assert len(reports) == N_REPORTS
    assert scan_counts == {"views": 1, "dashboards": 1}
    for rd in reports:
        ids = {s.type: (s.view_id or s.dashboard_id) for s in rd.sections}
        assert ids["View"] and ids["Dashboard"]


def test_load_bundle_scans_each_directory_once(tmp_path, scan_counts):
    root = _tree(tmp_path)
    manifest = root / "bundle.yaml"
    manifest.write_text(
        "name: b\nfactory_native: true\nreports:\n"
        + "".join(f"  - reports/r{i}.yaml\n" for i in range(N_REPORTS))
    )
    b = bundle_loader.load_bundle(manifest)
    assert len(b.reports) == N_REPORTS
    assert scan_counts == {"views": 1, "dashboards": 1}


def test_load_file_keeps_scanning_without_an_index(tmp_path, scan_counts):
    root = _tree(tmp_path)
    core.load_file(root / "reports" / "r0.yaml", root / "views", root / "dashboards")
    assert scan_counts == {"views": 1, "dashboards": 1}
    idx = core.build_ref_index(root / "views", root / "dashboards")
    for i in range(N_REPORTS):
        core.load_file(root / "reports" / f"r{i}.yaml", root / "views",
                       root / "dashboards", ref_index=idx)
    assert scan_counts == {"views": 2, "dashboards": 2}
