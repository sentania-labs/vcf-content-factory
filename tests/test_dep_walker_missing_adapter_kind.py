"""Issue #347: one adapter kind's unreachable describe no longer aborts every
built-in metric enable.

A kind the target does not have installed (absent from GET
/api/adapterkinds) is a reported skip for that kind's metrics only, naming
the content that uses them; every other kind is still checked and enabled.
The sync's rc stays non-zero on a skip, and a describe failure for an
installed kind (or an unreadable adapter-kind list) stays an ERROR.
Recorded API shapes only; no live instance.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from vcfcf_common.dep_walker import report_walk, walk_and_check


def _resp(code, body=None):
    return SimpleNamespace(status_code=code, json=lambda: body or {}, text=str(body or ""))


class FakeClient:
    """statkeys per (adapter, resource) kind; /api/adapterkinds as recorded
    (operations-api.json ``adapter-kinds``)."""

    def __init__(self, statkeys, installed, kinds_code=200):
        self.statkeys = statkeys
        self.installed = installed
        self.kinds_code = kinds_code
        self.enabled = []
        self.requests = []

    def _request(self, method, path, **kw):
        self.requests.append(path)
        if path == "/api/adapterkinds":
            return _resp(self.kinds_code, {"adapter-kind": [{"key": k} for k in self.installed]})
        for (ak, rk), items in self.statkeys.items():
            if path == f"/api/adapterkinds/{ak}/resourcekinds/{rk}/statkeys":
                return _resp(200, {"resourceTypeAttributes": items})
        return _resp(404, {"message": "not found"})

    def enable_builtin_metrics_on_default_policy(self, entries):
        self.enabled.extend(entries)
        return {e["metric_key"]: False for e in entries}


def _col(attr, name):
    return SimpleNamespace(attribute=attr, display_name=name)


def _view(name, ak, rk, *attrs):
    return SimpleNamespace(name=name, adapter_kind=ak, resource_kind=rk, provenance="",
                           columns=[_col(a, a) for a in attrs])


VIEWS = [
    _view("[VCF CF] Host View", "VMWARE", "HostSystem", "cpu|ready_summation"),
    _view("[VCF CF] Project Cost", "CASAdapter", "Project", "cost|total"),
]
VMWARE_HOST = {("VMWARE", "HostSystem"): [{"key": "cpu|ready_summation", "defaultMonitored": False}]}


def _walk(client, auto=True):
    return walk_and_check(client=client, supermetrics=[], views=VIEWS, dashboards=[],
                          customgroups=[], auto_enable_metrics=auto)


def test_a_missing_kind_skips_only_its_own_metrics(capsys):
    client = FakeClient(VMWARE_HOST, installed=["VMWARE"])
    walk = _walk(client)
    # The VMWARE enable ran although CASAdapter's describe failed.
    assert client.enabled == [{"adapter_kind": "VMWARE", "resource_kind": "HostSystem",
                               "metric_key": "cpu|ready_summation"}]
    assert walk.ok
    assert [s.adapter_kind for s in walk.skipped_kinds] == ["CASAdapter"]
    skip = walk.skipped_kinds[0]
    assert skip.metric_keys == ["Project/cost|total"]
    assert skip.content == ["view '[VCF CF] Project Cost'"]
    # Reported loudly, and the rc says something was skipped.
    assert report_walk(walk) == 1
    err = capsys.readouterr().err
    assert "DEP-SKIP" in err and "'CASAdapter' is not installed" in err
    assert "[VCF CF] Project Cost" in err and "does not finish loading" in err
    assert "sync incomplete: built-in metric checks skipped" in err and "CASAdapter" in err


def test_without_auto_enable_the_other_kinds_gaps_are_still_reported():
    client = FakeClient(VMWARE_HOST, installed=["VMWARE"])
    walk = _walk(client, auto=False)
    assert [(g.adapter_kind, g.metric_key) for g in walk.metric_gaps] == [("VMWARE", "cpu|ready_summation")]
    assert walk.skipped_kinds and walk.ok


def test_an_installed_kind_whose_describe_fails_is_still_an_error(capsys):
    client = FakeClient(VMWARE_HOST, installed=["VMWARE", "CASAdapter"])
    walk = _walk(client)
    assert not walk.ok and not walk.skipped_kinds
    assert client.enabled, "the readable kind's enable still runs"
    assert report_walk(walk) == 1
    assert "describe endpoint unreachable for CASAdapter/Project" in capsys.readouterr().err


def test_an_unreadable_adapter_kind_list_is_an_error_not_a_skip(capsys):
    client = FakeClient(VMWARE_HOST, installed=[], kinds_code=500)
    walk = _walk(client)
    assert not walk.ok and not walk.skipped_kinds
    assert report_walk(walk) == 1
    assert "adapter-kind list could not be read" in capsys.readouterr().err


def test_every_kind_present_is_rc_0(capsys):
    statkeys = dict(VMWARE_HOST)
    statkeys[("CASAdapter", "Project")] = [{"key": "cost|total", "defaultMonitored": True}]
    client = FakeClient(statkeys, installed=["VMWARE", "CASAdapter"])
    walk = _walk(client)
    assert walk.ok and not walk.skipped_kinds
    assert "/api/adapterkinds" not in client.requests
    assert report_walk(walk) == 0


def test_dashboards_sync_walker_exits_1_on_a_skip(tmp_path, capsys):
    from vcfcf_dashboards import cli as dcli
    client = FakeClient(VMWARE_HOST, installed=["VMWARE"])
    rc = dcli._run_dep_walker(client, views=VIEWS, dashboards=[], auto_enable_metrics=True,
                              supermetrics_dir=str(tmp_path / "none"),
                              customgroups_dir=str(tmp_path / "none"))
    assert rc == 1
    assert client.enabled  # the VMWARE enable ran
    assert "DEP-SKIP" in capsys.readouterr().err


def test_supermetrics_sync_walker_exits_1_on_a_skip(capsys):
    from vcfcf_supermetrics import cli as scli
    sm = SimpleNamespace(id="5b9c8f2e-0000-4000-8000-000000000347", name="[VCF CF] Cost SM",
                         formula="sum(${adaptertype=CASAdapter, objecttype=Project, "
                                 "metric=cost|total, depth=1})",
                         resource_kinds=[{"adapter_kind_key": "CASAdapter", "resource_kind_key": "Project"}])
    client = FakeClient({}, installed=["VMWARE"])
    client.export_default_policy_xml = lambda: "<policy/>"
    client.verify_supermetrics_enabled = lambda xml, ids: {i: True for i in ids}
    assert scli._run_dep_walker_for_sms(client, [sm], auto_enable_metrics=True) == 1
    err = capsys.readouterr().err
    assert "'CASAdapter' is not installed" in err and "super metric '[VCF CF] Cost SM'" in err


def test_a_name_containing_quote_space_is_named_whole(capsys):
    """Review N2: the owning object comes from MetricRef.owner, not from
    re-parsing the source string, so a name with "' " is not cut short."""
    views = [_view("[VCF CF] Hosts' Ready", "CASAdapter", "Project", "cost|total")]
    client = FakeClient({}, installed=["VMWARE"])
    walk = walk_and_check(client=client, supermetrics=[], views=views, dashboards=[],
                          customgroups=[], auto_enable_metrics=True)
    assert walk.skipped_kinds[0].content == ["view '[VCF CF] Hosts' Ready'"]
