"""Issue #361: /extract (``extractor``), ``reverse_local`` and
``dashboards.reverse`` carry ``isStringAttribute="true"`` and keep each bound
on such a column as the wire string, with the same test ``import-local``
uses (one definition: ``dashboards.loader.is_string_attribute``).

Round trip: a synthetic view with two string attribute columns (bounds
``"0"``, ``"1"`` and ``"none"``), one a property column (``isProperty="true"``,
the shape of 582 of the 605 such columns in ``reference/``) and one not, and a
numeric column renders, reverses through each path and renders again
byte-identical. All fixtures are synthetic.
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
    - attribute: summary|version
      display_name: Version
      is_property: true
      is_string_attribute: true
      yellow_bound: "0"
      orange_bound: "1"
      red_bound: "none"
      ascending_range: true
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


PROP, PLAIN = "summary|version", "config|policies|security|vlan_id"


def _check_string_cols(cols) -> None:
    """cols: {attribute: (is_property, is_string_attribute, bounds)}."""
    assert cols[PROP] == (True, True, ("0", "1", "none"))
    assert cols[PLAIN] == (False, True, ("0", "1", "none"))


def _dict_cols(doc: dict) -> dict:
    return {c["attribute"]: (c.get("is_property", False), c.get("is_string_attribute", False),
                             (c.get("yellow_bound"), c.get("orange_bound"), c.get("red_bound")))
            for c in doc["columns"]}


def test_one_definition_of_the_test():
    assert compare.is_string_attribute is is_string_attribute
    assert is_string_attribute("true") and not is_string_attribute("True")
    assert not is_string_attribute(None) and not is_string_attribute("false")


def test_extract_path_round_trips_string_bounds(source, tmp_path):
    from vcfcf_core.extractor.extractor import _parse_view_def_element, _write_view_yaml
    xml, elem = source
    out = tmp_path / "extract.yaml"
    _write_view_yaml(out, _parse_view_def_element(elem))
    _check_string_cols(_dict_cols(yaml.safe_load(out.read_text())))
    assert _render_yaml(out) == xml


def test_reverse_local_path_round_trips_string_bounds(source, tmp_path):
    from vcfcf_core.extractor.reverse_local import _parse_view_xml_to_dict, _write_view_yaml
    xml, elem = source
    out = tmp_path / "local.yaml"
    _write_view_yaml(out, _parse_view_xml_to_dict(elem), {})
    _check_string_cols(_dict_cols(yaml.safe_load(out.read_text())))
    assert _render_yaml(out) == xml


def test_dashboards_reverse_path_round_trips_string_bounds(source):
    from vcfcf_core.dashboards.reverse import parse_view_xml_element
    xml, elem = source
    vd = parse_view_xml_element(elem)
    _check_string_cols({c.attribute: (c.is_property, c.is_string_attribute,
                                      (c.yellow_bound, c.orange_bound, c.red_bound))
                        for c in vd.columns})
    n = next(c for c in vd.columns if c.attribute == "cpu|usage_average")
    assert n.is_string_attribute is False and n.is_property is False
    assert (n.yellow_bound, n.orange_bound, n.red_bound) == (70.0, 80.0, 90.0)
    assert render_views_xml([vd]) == xml
