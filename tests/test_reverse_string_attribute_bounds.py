"""Issue #361: /extract (``extractor``), ``reverse_local`` and
``dashboards.reverse`` carry ``isStringAttribute="true"`` and keep each bound
on such a column as the wire string, with the same test ``import-local``
uses (one definition: ``dashboards.loader.is_string_attribute``).

Round trip: a synthetic view with a string attribute column (bounds ``"0"``,
``"1"`` and ``"none"``) and a numeric column renders, reverses through each
path and renders again byte-identical. All fixtures are synthetic.
"""
from __future__ import annotations

import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

from vcfcf_core.dashboards.loader import is_string_attribute, load_view
from vcfcf_core.dashboards.render import render_views_xml
from vcfcf_core.importer import compare

VID = "7a000000-0000-4000-8000-000000000361"

SOURCE = textwrap.dedent(f"""\
    id: {VID}
    name: Probe String Bounds 361
    description: synthetic string-bound round trip
    subject:
      adapter_kind: VMWARE
      resource_kind: ClusterComputeResource
    columns:
    - attribute: config|policies|security|vlan_id
      display_name: VLAN
      is_string_attribute: true
      yellow_bound: "0"
      orange_bound: "1"
      red_bound: "none"
      ascending_range: true
    - attribute: cpu|usage_average
      display_name: CPU
      unit: percent
      yellow_bound: 70
      orange_bound: 80
      red_bound: 90
      ascending_range: false
    """)


@pytest.fixture
def source(tmp_path):
    p = tmp_path / "src.yaml"
    p.write_text(SOURCE)
    view = load_view(p, enforce_framework_prefix=False)
    xml = render_views_xml([view])
    elem = next(e for e in ET.fromstring(xml.encode()).iter("ViewDef") if e.get("id") == VID)
    return xml, elem


def _render_yaml(path: Path) -> str:
    return render_views_xml([load_view(path, enforce_framework_prefix=False)])


def _string_col(doc: dict) -> dict:
    return next(c for c in doc["columns"] if c["attribute"] == "config|policies|security|vlan_id")


def test_one_definition_of_the_test():
    assert compare.is_string_attribute is is_string_attribute
    assert is_string_attribute("true") and not is_string_attribute("True")
    assert not is_string_attribute(None) and not is_string_attribute("false")


def test_extract_path_round_trips_string_bounds(source, tmp_path):
    from vcfcf_core.extractor.extractor import _parse_view_def_element, _write_view_yaml
    xml, elem = source
    out = tmp_path / "extract.yaml"
    _write_view_yaml(out, _parse_view_def_element(elem))
    col = _string_col(yaml.safe_load(out.read_text()))
    assert col["is_string_attribute"] is True
    assert (col["yellow_bound"], col["orange_bound"], col["red_bound"]) == ("0", "1", "none")
    assert _render_yaml(out) == xml


def test_reverse_local_path_round_trips_string_bounds(source, tmp_path):
    from vcfcf_core.extractor.reverse_local import _parse_view_xml_to_dict, _write_view_yaml
    xml, elem = source
    out = tmp_path / "local.yaml"
    _write_view_yaml(out, _parse_view_xml_to_dict(elem), {})
    col = _string_col(yaml.safe_load(out.read_text()))
    assert col["is_string_attribute"] is True
    assert (col["yellow_bound"], col["orange_bound"], col["red_bound"]) == ("0", "1", "none")
    assert _render_yaml(out) == xml


def test_dashboards_reverse_path_round_trips_string_bounds(source):
    from vcfcf_core.dashboards.reverse import parse_view_xml_element
    xml, elem = source
    vd = parse_view_xml_element(elem)
    c = next(c for c in vd.columns if c.attribute == "config|policies|security|vlan_id")
    assert c.is_string_attribute is True
    assert (c.yellow_bound, c.orange_bound, c.red_bound) == ("0", "1", "none")
    n = next(c for c in vd.columns if c.attribute == "cpu|usage_average")
    assert n.is_string_attribute is False
    assert (n.yellow_bound, n.orange_bound, n.red_bound) == (70.0, 80.0, 90.0)
    assert render_views_xml([vd]) == xml
