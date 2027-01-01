"""A `pin_to_world` AlertList renders the product's array form, and the
render-time guard rejects any widget that mixes the two resource forms.

Product rule, measured on 9.0.2 and 9.1.1 stock content
(knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md):
an array element of `config.resource` is `{id, name}`; a single object is
`{resourceId, resourceName}`. The renderer used to write
`[{resourceId, resourceName}]` with a literal slot 0 for a pinned AlertList;
the 9.1.1 exporter then threw `JSONObject["id"] not found` and dropped every
dashboard of that owner from the export while reporting FINISHED.

The pinned form is the investigation's variant B, the one the product editor
saves for "selected objects": selfProvider true, mode "resource".
"""
from __future__ import annotations

import json
import warnings
from pathlib import Path

import pytest
import yaml

OWNER = "00000000-0000-0000-0000-000000000001"
WORLD_ROW = {
    "resourceKindKey": "vSphere World", "internalId": "resource:id:0_::_",
    "adapterKindKey": "VMWARE", "identifiers": [], "name": "vSphere World",
}


def _pinned(**extra) -> dict:
    w = {
        "id": "active_alerts", "type": "AlertList",
        "title": "Active Critical and Immediate Alerts",
        "coords": {"x": 1, "y": 6, "w": 7, "h": 7},
        "pin_to_world": True, "criticality": [3, 4], "status": [0], "depth": 10,
        "relationship_mode": ["children", "self"],
    }
    w.update(extra)
    return w


def _dashboard(tmp_path: Path, widgets: list, name: str = "d"):
    from vcfcf_core.dashboards.loader import load_dashboard

    p = tmp_path / f"{name}.yaml"
    p.write_text(yaml.safe_dump({
        "id": "11111111-2222-4333-8444-555555555555",
        "name": "[VCF CF] World Pin Test", "description": "", "widgets": widgets,
    }, sort_keys=False))
    d = load_dashboard(p)
    return d


def _render(tmp_path: Path, widgets: list, views: dict | None = None, name: str = "d") -> dict:
    from vcfcf_core.dashboards.render import render_dashboards_bundle_json

    d = _dashboard(tmp_path, widgets, name)
    d.validate(views or {})
    return json.loads(render_dashboards_bundle_json([d], views or {}, OWNER))


def _alert_cfg(bundle: dict) -> dict:
    (cfg,) = [w["config"] for w in bundle["dashboards"][0]["widgets"] if w["type"] == "AlertList"]
    return cfg


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

def test_sole_pinned_alertlist_gets_a_slot_and_its_entries_row(tmp_path):
    """The AlertList is the only pinned widget: it must register vSphere
    World itself (it used to write slot 0 and register nothing, so the
    bundle had no entries.resource at all)."""
    bundle = _render(tmp_path, [_pinned()])
    assert bundle["entries"]["resource"] == [WORLD_ROW]
    # Variant B of the investigation; the element's key order (name, id) is
    # the 9.1.1 editor's own saved form. Key order is compared.
    assert json.dumps(_alert_cfg(bundle)) == json.dumps({
        "refreshInterval": 300,
        "resource": [{"name": "vSphere World", "id": "resource:id:0_::_"}],
        "refreshContent": {"refreshContent": False},
        "relationshipMode": {"relationshipMode": [-1, 0]},
        "selfProvider": {"selfProvider": True},
        "title": "Active Critical and Immediate Alerts",
        "mode": "resource",
        "filterMode": "tagPicker",
        "tagFilter": None,
        "depth": 10,
        "customFilter": {"filter": [], "excludedResources": None, "includedResources": None},
        "criticalityLevel": [3, 4],
        "type": [],
        "status": [0],
        "state": [],
        "alertImpact": [],
        "alertAction": [],
        "alertDefinitions": [],
    })


def test_pinned_alertlist_shares_the_world_row_with_a_pinned_view(tmp_path):
    from vcfcf_core.dashboards.loader import load_view

    vp = tmp_path / "view.yaml"
    vp.write_text(yaml.safe_dump({
        "id": "22222222-2222-4333-8444-555555555555",
        "name": "[VCF CF] World Pin Probe View",
        "subject": {"adapter_kind": "VMWARE", "resource_kind": "HostSystem"},
        "columns": [{"attribute": "cpu|usage_average", "display_name": "CPU"}],
    }))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        view = load_view(vp)
    bundle = _render(tmp_path, [
        _pinned(),
        {"id": "v", "type": "View", "title": "Hosts", "coords": {"x": 8, "y": 6, "w": 5, "h": 7},
         "view": view.name, "self_provider": True,
         "pin": {"adapter_kind": "VMWARE", "resource_kind": "vSphere World"}},
    ], {view.name: view})
    assert bundle["entries"]["resource"] == [WORLD_ROW]
    alert, view_w = bundle["dashboards"][0]["widgets"]
    # Same placeholder, each under its own form's key.
    assert alert["config"]["resource"] == [{"id": "resource:id:0_::_", "name": "vSphere World"}]
    assert view_w["config"]["resource"]["resourceId"] == "resource:id:0_::_"
    assert view_w["config"]["resource"]["resourceName"] == "vSphere World"


def test_pinned_alertlist_does_not_take_another_widgets_slot(tmp_path):
    """Slot 0 belongs to another resource: the AlertList must get its own
    slot, not be pinned to whatever sits in slot 0."""
    bundle = _render(tmp_path, [
        _pinned(),
        {"id": "pal", "type": "ProblemAlertsList", "title": "Top", "self_provider": True,
         "coords": {"x": 8, "y": 6, "w": 5, "h": 7},
         "pin": {"adapter_kind": "vcfcf_compliance", "resource_kind": "ComplianceWorld"}},
    ])
    rows = {r["internalId"]: (r["adapterKindKey"], r["name"]) for r in bundle["entries"]["resource"]}
    assert rows == {
        "resource:id:0_::_": ("vcfcf_compliance", "ComplianceWorld"),
        "resource:id:1_::_": ("VMWARE", "vSphere World"),
    }
    assert _alert_cfg(bundle)["resource"] == [{"id": "resource:id:1_::_", "name": "vSphere World"}]


def _load_warnings(tmp_path, widget) -> list:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _dashboard(tmp_path, [widget], name="w")
    return [str(c.message) for c in caught if "pin_to_world" in str(c.message)]


def test_pin_overrides_authored_mode_and_self_provider_and_says_so(tmp_path):
    """Existing content says `mode: all` beside the pin; the widget reads
    config.resource only in mode "resource", so the pin wins, with a
    warning per overridden field (review W2)."""
    widget = _pinned(mode="all", self_provider=False)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        cfg = _alert_cfg(_render(tmp_path, [widget]))
    assert cfg["mode"] == "resource"
    assert cfg["selfProvider"] == {"selfProvider": True}
    got = _load_warnings(tmp_path, widget)
    assert len(got) == 2
    assert "widget 'active_alerts': AlertList pin_to_world overrides the authored mode 'all'" in got[0]
    assert "overrides the authored self_provider: false" in got[1]


def test_pin_block_beside_pin_to_world_is_ignored_with_a_warning(tmp_path):
    """compliance-overview.yaml pins HostSystem beside pin_to_world."""
    widget = _pinned(self_provider=True, pin={"adapter_kind": "NSXTAdapter", "resource_kind": "NSXT World"})
    (got,) = _load_warnings(tmp_path, widget)
    assert "ignores the authored `pin:` block" in got and "NSXT World" in got
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        bundle = _render(tmp_path, [widget])
    assert bundle["entries"]["resource"] == [WORLD_ROW]


def test_pin_without_an_authored_depth_warns(tmp_path):
    """Review W3: the default depth of 1 reaches only the World's direct
    children, so a pinned list with no depth shows almost nothing."""
    widget = _pinned()
    del widget["depth"]
    (got,) = _load_warnings(tmp_path, widget)
    assert "has no authored `depth`, so it renders depth 1" in got
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert _alert_cfg(_render(tmp_path, [widget]))["depth"] == 1


@pytest.mark.parametrize("extra", [
    {},                                            # morning_coffee.yaml
    {"mode": "resource", "self_provider": True},   # what extract and import-local write
    {"depth": 1},                                  # an authored 1 is a choice
])
def test_a_clean_pin_loads_without_warnings(tmp_path, extra):
    assert _load_warnings(tmp_path, _pinned(**extra)) == []


def test_unpinned_alertlist_never_gets_the_pin_warnings(tmp_path):
    w = {"id": "a", "type": "AlertList", "title": "A", "coords": {"x": 1, "y": 1, "w": 6, "h": 6},
         "mode": "all", "self_provider": False}
    assert _load_warnings(tmp_path, w) == []


@pytest.mark.parametrize("self_provider", [True, False])
def test_unpinned_alertlist_is_unchanged(tmp_path, self_provider):
    w = _pinned(self_provider=self_provider)
    del w["pin_to_world"]
    bundle = _render(tmp_path, [w])
    cfg = _alert_cfg(bundle)
    assert cfg["resource"] == []
    assert cfg["mode"] == "all"
    assert cfg["selfProvider"] == {"selfProvider": self_provider}
    assert "resource" not in bundle["entries"]


# ---------------------------------------------------------------------------
# Render-time guard
# ---------------------------------------------------------------------------

def _dash(resource, wtype="AlertList") -> list:
    return [{"name": "D", "widgets": [{"title": "W", "type": wtype, "config": {"resource": resource}}]}]


@pytest.mark.parametrize("resource", [
    [],
    None,
    [{"id": "resource:id:0_::_", "name": "vSphere World"}],
    [{"name": "License Usage", "id": "resource:id:3_::_"}],
    {"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"},
    # stock View pins carry id beside resourceId
    {"id": "x", "resourceId": "resource:id:0_::_", "resourceName": "vSphere World",
     "resourceKindId": "k", "traversalSpecId": ""},
    # stock TopologyGraph carries resourceName alone
    {"resourceName": "vSphere World"},
    {},
])
def test_guard_accepts_the_forms_stock_content_uses(resource):
    from vcfcf_core.dashboards.render import widget_resource_shape_problems

    assert widget_resource_shape_problems(_dash(resource)) == []


@pytest.mark.parametrize("resource, needle", [
    ([{"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}], "carries resourceId, resourceName"),
    ([{"id": "a", "name": "n"}, {"resourceId": "b"}], "resource[1] carries resourceId"),
    ([{"id": "a", "resourceName": "n"}], "carries resourceName"),
    ([{"name": "vSphere World"}], "resource[0] has no id"),
    ([{"id": None, "name": "vSphere World"}], "resource[0] has no id (a non-empty string is required; got None)"),
    ([{"id": "", "name": "vSphere World"}], "resource[0] has no id"),
    ([{"id": 7, "name": "vSphere World"}], "got 7"),
    (["resource:id:0_::_"], "not an {id, name} object"),
    ({"id": "resource:id:0_::_", "name": "vSphere World"}, "single object carrying id, name without resourceId"),
    ({"id": "resource:id:0_::_", "resourceName": "vSphere World"}, "without resourceId"),
])
def test_guard_flags_mixed_forms(resource, needle):
    from vcfcf_core.dashboards.render import widget_resource_shape_problems

    (problem,) = widget_resource_shape_problems(_dash(resource))
    assert needle in problem
    assert "dashboard 'D' widget 'W' (AlertList)" in problem


def test_widget_without_config_or_resource_key_is_ignored():
    from vcfcf_core.dashboards.render import widget_resource_shape_problems

    assert widget_resource_shape_problems([{"name": "D", "widgets": [
        {"title": "a", "type": "Section"},
        {"title": "b", "type": "TextDisplay", "config": {}},
        {"title": "c", "type": "X", "config": None},
    ]}]) == []


def test_render_fails_loudly_on_a_mixed_form(tmp_path, monkeypatch):
    """The guard is an error at render time, not a warning: the old shape
    can no longer leave the renderer."""
    from vcfcf_core.dashboards import render
    from vcfcf_core.dashboards.loader import DashboardValidationError

    real = render._alert_list_widget

    def _old_shape(w, resource_index):
        out = real(w, resource_index)
        out["config"]["resource"] = [
            {"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}
        ]
        return out

    monkeypatch.setattr(render, "_alert_list_widget", _old_shape)
    d = _dashboard(tmp_path, [_pinned()])
    with pytest.raises(render.WidgetResourceShapeError, match="carries resourceId, resourceName") as exc:
        render.render_dashboards_bundle_json([d], {}, OWNER)
    assert isinstance(exc.value, DashboardValidationError)
    assert "dashboard export" in str(exc.value)


# ---------------------------------------------------------------------------
# Extractor round trip
# ---------------------------------------------------------------------------

def _extract(bundle: dict) -> tuple[dict, list]:
    """Exported dashboard -> reverse parser -> extractor YAML for the AlertList."""
    from vcfcf_core.dashboards.reverse import parse_dashboard_json
    from vcfcf_core.extractor.extractor import _widget_to_yaml_dict

    dash_json = dict(bundle["dashboards"][0])
    dash_json["entries"] = bundle["entries"]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        dash = parse_dashboard_json(dash_json, {})
    (w,) = [w for w in dash.widgets if w.type == "AlertList"]
    return _widget_to_yaml_dict(w, {}), [str(c.message) for c in caught]


def test_extract_recognises_the_product_form_and_render_is_stable(tmp_path):
    first = _render(tmp_path, [_pinned()])
    wyaml, warned = _extract(first)
    assert wyaml["pin_to_world"] is True
    assert not [m for m in warned if "resource pin" in m]
    wyaml = dict(wyaml)
    wyaml["id"] = "active_alerts"
    second = _render(tmp_path, [wyaml], name="rt")
    assert json.dumps(_alert_cfg(second)) == json.dumps(_alert_cfg(first))
    assert second["entries"] == first["entries"]
    # and again: extract of the re-render is the same YAML
    again, _ = _extract(second)
    assert {k: v for k, v in again.items() if k != "id"} == {k: v for k, v in wyaml.items() if k != "id"}


def test_extract_resolves_the_world_by_entries_not_by_slot_number(tmp_path):
    bundle = _render(tmp_path, [
        _pinned(),
        {"id": "pal", "type": "ProblemAlertsList", "title": "Top", "self_provider": True,
         "coords": {"x": 8, "y": 6, "w": 5, "h": 7},
         "pin": {"adapter_kind": "vcfcf_compliance", "resource_kind": "ComplianceWorld"}},
    ])
    assert _alert_cfg(bundle)["resource"][0]["id"] == "resource:id:1_::_"
    wyaml, _ = _extract(bundle)
    assert wyaml["pin_to_world"] is True


@pytest.mark.parametrize("patch, why", [
    # the stock 9.1.1 pinned AlertList: another world, selfProvider false, mode all
    ({"selfProvider": {"selfProvider": False}, "mode": "all"}, "mode all does not scope the list"),
    ({"mode": "all"}, "mode all does not scope the list"),
    ({"resource": [{"id": "resource:id:7_::_", "name": "vSphere World"}]}, "no entries row"),
    ({"resource": [{"id": "resource:id:0_::_", "name": "a"}, {"id": "resource:id:0_::_", "name": "b"}]},
     "two objects"),
    ({"resource": {"resourceId": "resource:id:0_::_", "resourceName": "vSphere World"}}, "object form"),
])
def test_extract_does_not_claim_a_pin_it_cannot_model(tmp_path, patch, why):
    bundle = _render(tmp_path, [_pinned()])
    _alert_cfg(bundle).update(patch)
    wyaml, warned = _extract(bundle)
    assert "pin_to_world" not in wyaml, why
    assert any("the pin is not carried" in m for m in warned), why


def test_extract_does_not_pin_to_a_different_world(tmp_path):
    bundle = _render(tmp_path, [_pinned()])
    bundle["entries"]["resource"][0].update(
        {"resourceKindKey": "vSAN World", "name": "vSAN World", "adapterKindKey": "VirtualAndPhysicalSANAdapter"})
    wyaml, warned = _extract(bundle)
    assert "pin_to_world" not in wyaml
    assert any("the pin is not carried" in m for m in warned)


def test_extract_of_an_unpinned_alertlist_says_nothing(tmp_path):
    w = _pinned()
    del w["pin_to_world"]
    wyaml, warned = _extract(_render(tmp_path, [w]))
    assert "pin_to_world" not in wyaml
    assert not [m for m in warned if "resource pin" in m]
