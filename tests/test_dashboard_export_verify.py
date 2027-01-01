"""`sync --verify-export`, and the ABSENT message that tells a broken export
from a missing dashboard.

A dashboard whose widget config the exporter cannot read (a `resource` array
keyed `resourceId`) makes the 9.1.1 exporter drop every dashboard of that
owner, but only once the dashboard is built. The export task still says
FINISHED / errorCode NONE and the zip's configuration.json still counts the
dashboards. So the check waits for the build and judges by what the zip
holds. Evidence:
knowledge/context/investigations/2027-01-01-alertlist-breaks-dashboard-export.md.

No live instance: the export is faked, zip by zip.
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vcfcf_core.dashboards import materialization as mat  # noqa: E402
from vcfcf_core.extractor import (  # noqa: E402
    dashboards_by_owner_from_export_zip,
    dashboards_from_export_zip,
)
from vcfcf_dashboards import cli as dash_cli  # noqa: E402
from vcfcf_dashboards import client as dash_client  # noqa: E402
from vcfcf_dashboards import handler as dash_handler  # noqa: E402

REAL_REPORT_MATERIALIZATION = dash_cli._report_materialization

OWNER = "33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348"
OTHER = "0a0a0a0a-0000-4000-8000-00000000000b"
ID_A = "3e6bc8bb-6c54-412b-ba81-e48958e9c139"
ID_B = "394910e0-34d8-4509-90b1-b8d0be740925"
ID_STOCK = "66ec0811-0000-4000-8000-000000000001"

ENTRY_KEYS = {
    "resource": [{"resourceKindKey": "vSphere World", "internalId": "resource:id:0_::_",
                  "adapterKindKey": "VMWARE", "identifiers": [], "name": "vSphere World"}],
    "uuid": "u",
}


def _built(did, name="x"):
    return {"id": did, "name": name, "importComplete": True, "entryKeys": None}


def _building(did, name="x"):
    return {"id": did, "name": name, "importComplete": False, "entryKeys": ENTRY_KEYS}


class _D:
    def __init__(self, did, name):
        self.id, self.name = did, name


SYNCED = [_D(ID_A, "Morning Coffee"), _D(ID_B, "Morning Coffee (pin probe)")]
WANTED = {d.id: d.name for d in SYNCED}


def _zip(by_owner: dict, configuration=None, sharings_only=()) -> bytes:
    """An export zip holding one inner zip per owner in ``by_owner``.

    ``configuration`` is written as configuration.json, so a test can make
    it claim dashboards the zip does not hold (as the product does).
    ``sharings_only`` owners get a dashboardsharings entry and no
    dashboards entry, which is what the broken export writes.
    """
    outer = io.BytesIO()
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("6844548499441080431L.v1", "owner")
        z.writestr("configuration.json", json.dumps(configuration or {"type": "CUSTOM"}))
        z.writestr("usermappings.json", "{}")
        for owner, dashboards in by_owner.items():
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as iz:
                iz.writestr("dashboard/dashboard.json",
                            json.dumps({"dashboards": dashboards, "entries": {}, "uuid": "u"}))
            z.writestr(f"dashboards/{owner}", inner.getvalue())
            z.writestr(f"dashboardsharings/{owner}", "[]")
        for owner in sharings_only:
            z.writestr(f"dashboardsharings/{owner}", "[]")
    return outer.getvalue()


# --- core: the by-owner reader --------------------------------------------------

def test_by_owner_reader_keys_on_the_zip_entries():
    blob = _zip({OWNER: [_built(ID_A), _built(ID_STOCK)], OTHER: [_built(ID_B)]})
    got = dashboards_by_owner_from_export_zip(blob)
    assert {k: [d["id"] for d in v] for k, v in got.items()} == {
        OWNER: [ID_A, ID_STOCK], OTHER: [ID_B]}
    assert [d["id"] for d in dashboards_from_export_zip(blob)] == [ID_A, ID_STOCK, ID_B]


def test_by_owner_reader_ignores_sharings_and_configuration_counts():
    """The broken state on 9.1.1: dashboardsharings/<owner> is still written
    and configuration.json still counts 235 dashboards for the owner."""
    blob = _zip({}, sharings_only=[OWNER], configuration={
        "dashboardsByOwner": [{"owner": OWNER, "count": 235}], "type": "ALL", "dashboards": 235})
    assert f"dashboardsharings/{OWNER}" in zipfile.ZipFile(io.BytesIO(blob)).namelist()
    assert dashboards_by_owner_from_export_zip(blob) == {}


# --- core: judging one export ---------------------------------------------------

def test_judge_ok_when_every_synced_id_is_built_under_the_owner():
    r = mat.judge_dashboard_export({OWNER: [_built(ID_A), _built(ID_B), _built(ID_STOCK)]}, OWNER, WANTED)
    assert r.ok and r.state == mat.EXPORT_OK
    assert (r.wanted, r.owner_total, r.missing, r.building) == (2, 3, [], [])
    assert "holds all 2 synced dashboard(s), built, under dashboards/" + OWNER in mat.describe_export_verify(r)


def test_judge_owner_missing_names_the_cause_and_says_the_export_is_broken():
    r = mat.judge_dashboard_export({OTHER: [_built(ID_STOCK)]}, OWNER, WANTED)
    assert not r.ok and r.state == mat.EXPORT_OWNER_MISSING
    msg = mat.describe_export_verify(r)
    assert f"holds no dashboards/{OWNER} entry" in msg
    assert "the export of every dashboard this owner has is broken" in msg
    assert "Probable cause" in msg
    assert "resourceId/resourceName instead of id/name" in msg
    assert 'JSONObject["id"] not found' in msg
    assert "still reports FINISHED" in msg and "configuration.json" in msg
    assert "'Morning Coffee', 'Morning Coffee (pin probe)'" in msg


def test_judge_an_empty_owner_entry_is_owner_missing():
    assert mat.judge_dashboard_export({OWNER: []}, OWNER, WANTED).state == mat.EXPORT_OWNER_MISSING


def test_judge_ids_under_another_owner_do_not_count():
    r = mat.judge_dashboard_export({OWNER: [_built(ID_A)], OTHER: [_built(ID_B)]}, OWNER, WANTED)
    assert r.state == mat.EXPORT_IDS_MISSING
    assert r.missing == [(ID_B, "Morning Coffee (pin probe)")]
    msg = mat.describe_export_verify(r)
    assert f"'Morning Coffee (pin probe)' ({ID_B})" in msg
    assert "Probable cause" in msg and "The owner's export itself works" in msg


def test_judge_building_concludes_nothing():
    r = mat.judge_dashboard_export({OWNER: [_built(ID_A), _building(ID_B)]}, OWNER, WANTED)
    assert r.state == mat.EXPORT_BUILDING and not r.ok
    assert r.building == [(ID_B, "Morning Coffee (pin probe)")]
    assert "would pass falsely" in mat.describe_export_verify(r)


def test_judge_compares_owner_and_ids_case_insensitively():
    r = mat.judge_dashboard_export(
        {OWNER.upper(): [_built(ID_A.upper()), _built(ID_B)]}, OWNER, WANTED)
    assert r.ok


# --- wrapper: wait for the build, then judge the same zip -----------------------

class _Clock:
    """A monotonic clock the sleep stub and the fake export advance."""

    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class _Exports:
    """Scripted exports: each call returns the next zip (last repeats); an
    Exception instance in the script is raised instead. ``cost_s`` is how
    long each export takes on ``clock``."""

    def __init__(self, monkeypatch, *script, clock=None, cost_s=0):
        self.script, self.calls, self.budgets = list(script), 0, []

        def _export(client, types, **kwargs):
            assert list(types) == ["DASHBOARDS"]
            self.budgets.append(kwargs.get("timeout_s"))
            if clock is not None:
                clock.now += cost_s
            item = self.script[min(self.calls, len(self.script) - 1)]
            self.calls += 1
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr(dash_client, "export_content_zip", _export)


def _verify(clock, timeout=720, poll=30):
    waits = []
    result = dash_client.verify_dashboard_export(
        object(), SYNCED, OWNER, timeout_s=timeout, poll_s=poll,
        on_wait=lambda n, e, t: waits.append((n, e, t)),
        _sleep=clock.sleep, _clock=clock,
    )
    return result, clock.slept, waits


def test_default_timeout_is_twelve_minutes():
    assert dash_client.EXPORT_VERIFY_TIMEOUT_DEFAULT_S == 720
    import inspect
    sig = inspect.signature(dash_client.verify_dashboard_export)
    assert sig.parameters["timeout_s"].default == 720


def test_waits_for_the_build_then_passes_on_the_zip_contents(monkeypatch):
    clock = _Clock()
    ex = _Exports(
        monkeypatch,
        _zip({OWNER: [_building(ID_A), _building(ID_B), _built(ID_STOCK)]}),
        _zip({OWNER: [_built(ID_A), _building(ID_B), _built(ID_STOCK)]}),
        _zip({OWNER: [_built(ID_A), _built(ID_B), _built(ID_STOCK)]}),
    )
    result, slept, waits = _verify(clock)
    assert result.ok and result.waited_s == 60
    assert slept == [30, 30] and ex.calls == 3
    assert waits == [(2, 0, 720), (1, 30, 720)]


def test_the_failing_state_export_breaks_once_the_dashboard_is_built(monkeypatch):
    """Right after the import the export works (dashboards still building);
    once built, the owner's entry is gone while configuration.json still
    counts the dashboards. Judged by the zip: FAILED, owner's export broken,
    at once, because the entry was seen earlier in this run."""
    clock = _Clock()
    lying = {"dashboardsByOwner": [{"owner": OWNER, "count": 236}], "type": "ALL", "dashboards": 236}
    ex = _Exports(
        monkeypatch,
        _zip({OWNER: [_building(ID_A), _building(ID_B), _built(ID_STOCK)]}),
        _zip({OWNER: [_building(ID_A), _building(ID_B), _built(ID_STOCK)]}),
        _zip({}, configuration=lying, sharings_only=[OWNER]),
    )
    result, slept, _waits = _verify(clock)
    assert result.state == mat.EXPORT_OWNER_MISSING and not result.ok
    assert result.waited_s == 60 and slept == [30, 30] and ex.calls == 3
    assert result.owner_seen_earlier is True
    msg = mat.describe_export_verify(result)
    assert "one of them broke the export when it finished building" in msg
    assert "after waiting 60 s for the build" in msg
    assert "installed earlier" not in msg


def test_an_owner_entry_never_seen_is_polled_to_the_deadline_before_it_fails(monkeypatch):
    """Review W4: an export already broken at the first read was not broken
    by dashboards this run just imported. Keep polling; fail only at the
    deadline, and do not blame this sync alone."""
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OTHER: [_built(ID_STOCK)]}))
    result, slept, waits = _verify(clock, timeout=100, poll=30)
    assert result.state == mat.EXPORT_OWNER_MISSING
    assert slept == [30, 30, 30, 10] and ex.calls == 5 and result.waited_s == 100
    assert result.owner_seen_earlier is False
    assert waits[0] == (2, 0, 100)
    msg = mat.describe_export_verify(result)
    assert "the export of every dashboard this owner has is broken" in msg
    assert "missing at every read of this run" in msg
    assert "already broken before this sync's dashboards were built" in msg
    assert "installed earlier may be the cause, as well as one of this sync's" in msg
    assert "first suspects" not in msg


def test_a_repair_sync_passes_when_the_owner_entry_comes_back(monkeypatch):
    """Re-syncing a fixed dashboard over its broken installed version: the
    export is broken at the first read and whole again after the rebuild."""
    clock = _Clock()
    _Exports(
        monkeypatch,
        _zip({OTHER: [_built(ID_STOCK)]}),
        _zip({OTHER: [_built(ID_STOCK)]}),
        _zip({OWNER: [_built(ID_A), _built(ID_B)], OTHER: [_built(ID_STOCK)]}),
    )
    result, slept, _waits = _verify(clock)
    assert result.ok and slept == [30, 30]


def test_a_missing_id_fails_at_once(monkeypatch):
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_building(ID_A), _built(ID_STOCK)]}))
    result, slept, _waits = _verify(clock)
    assert result.state == mat.EXPORT_IDS_MISSING
    assert result.missing == [(ID_B, "Morning Coffee (pin probe)")]
    assert slept == [] and ex.calls == 1


def test_still_building_at_the_timeout_is_not_a_pass(monkeypatch):
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}))
    result, slept, _waits = _verify(clock, timeout=100, poll=30)
    assert result.state == mat.EXPORT_BUILDING and not result.ok
    assert slept == [30, 30, 30, 10] and result.waited_s == 100
    assert ex.calls == 5


def test_the_timeout_is_a_wall_clock_deadline_that_counts_the_exports(monkeypatch):
    """Review W5: each export takes 50 s here. Counting only the sleeps
    would allow 5 reads (over 300 s); the deadline allows 2."""
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
                  clock=clock, cost_s=50)
    result, slept, waits = _verify(clock, timeout=100, poll=30)
    assert result.state == mat.EXPORT_BUILDING
    assert ex.calls == 2 and slept == [30]
    # elapsed is wall clock: the first export's 50 s are in it
    assert waits == [(1, 50, 100)]
    assert result.waited_s == 130
    # the first read always runs in full; later ones get only the time left
    assert ex.budgets == [180, 20]


def test_timeout_zero_reads_once(monkeypatch):
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}))
    result, slept, _waits = _verify(clock, timeout=0)
    assert result.state == mat.EXPORT_BUILDING and slept == [] and ex.calls == 1


def test_a_failed_read_is_retried_at_the_next_poll(monkeypatch):
    clock = _Clock()
    _Exports(
        monkeypatch,
        _zip({OWNER: [_building(ID_A), _building(ID_B)]}),
        dash_client.VCFOpsError("export busy"),
        _zip({OWNER: [_built(ID_A), _built(ID_B)]}),
    )
    result, slept, _waits = _verify(clock)
    assert result.ok and slept == [30, 30] and result.read_error == ""


def test_a_read_error_after_a_building_read_rides_on_the_verdict(monkeypatch):
    """Review N4: the BUILDING verdict is stale, and says so with the error."""
    clock = _Clock()
    _Exports(
        monkeypatch,
        _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
        dash_client.VCFOpsError("export zip download failed (503)"),
    )
    result, _slept, _waits = _verify(clock, timeout=60, poll=30)
    assert result.state == mat.EXPORT_BUILDING
    assert result.read_error == "export zip download failed (503)"
    msg = mat.describe_export_verify(result)
    assert "The export could not be read after that" in msg
    assert "export zip download failed (503)" in msg


def test_no_readable_export_at_all_raises(monkeypatch):
    clock = _Clock()
    _Exports(monkeypatch, dash_client.VCFOpsError("export zip download failed (500)"))
    with pytest.raises(dash_client.VCFOpsError, match="download failed"):
        _verify(clock, timeout=60, poll=30)
    assert clock.slept == [30, 30]


def test_an_unreadable_zip_is_a_read_error_not_an_owner_missing_verdict(monkeypatch):
    _Exports(monkeypatch, b"not a zip")
    with pytest.raises(dash_client.VCFOpsError, match="failed to parse dashboard export zip"):
        _verify(_Clock(), timeout=0)


def test_task_state_is_never_consulted(monkeypatch):
    """The client handed in has no usable methods: only the zip decides."""

    class _NoState:
        def __getattr__(self, name):
            raise AssertionError(f"verify touched client.{name}")

    clock = _Clock()
    monkeypatch.setattr(dash_client, "export_content_zip",
                        lambda c, types, **k: _zip({OTHER: [_built(ID_STOCK)]}))
    result = dash_client.verify_dashboard_export(
        _NoState(), SYNCED, OWNER, timeout_s=0, _sleep=clock.sleep, _clock=clock)
    assert result.state == mat.EXPORT_OWNER_MISSING


# --- CLI ------------------------------------------------------------------------

def _result(state, **kw):
    return mat.ExportVerifyResult(state=state, owner_user_id=OWNER, wanted=2, **kw)


def test_cli_ok_line(monkeypatch, capsys):
    def _fake(client, dashboards, owner, timeout_s=None, on_wait=None):
        on_wait(2, 0, timeout_s)
        assert owner == OWNER and timeout_s == 720
        return _result(mat.EXPORT_OK, owner_total=236, waited_s=390)

    monkeypatch.setattr(dash_cli, "verify_dashboard_export", _fake)
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER) == 0
    out = capsys.readouterr()
    assert "EXPORT VERIFY WAIT: 2 synced dashboard(s) not yet built in the export after 0 s" in out.out
    assert "EXPORT VERIFY OK: the DASHBOARDS export holds all 2 synced dashboard(s)" in out.out
    assert out.err == ""


@pytest.mark.parametrize("state, kw, label, needle", [
    (mat.EXPORT_OWNER_MISSING, {"missing": [(ID_A, "Morning Coffee")]}, "FAILED",
     "the export of every dashboard this owner has is broken"),
    (mat.EXPORT_IDS_MISSING, {"missing": [(ID_A, "Morning Coffee")], "owner_total": 234}, "FAILED",
     "but not 1 of the 2 synced"),
    (mat.EXPORT_BUILDING, {"building": [(ID_A, "Morning Coffee")], "waited_s": 720}, "UNVERIFIED",
     "nothing is concluded"),
])
def test_cli_failure_lines_are_errors_with_rc_1(monkeypatch, capsys, state, kw, label, needle):
    monkeypatch.setattr(dash_cli, "verify_dashboard_export", lambda *a, **k: _result(state, **kw))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER) == 1
    out = capsys.readouterr()
    assert f"ERROR: EXPORT VERIFY {label}: " in out.err and needle in out.err
    assert "EXPORT VERIFY OK" not in out.out


def test_cli_unreadable_export_is_unverified_not_a_pass(monkeypatch, capsys):
    def _boom(*a, **k):
        raise dash_client.VCFOpsError("export zip download failed (500)")

    monkeypatch.setattr(dash_cli, "verify_dashboard_export", _boom)
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER) == 1
    assert "ERROR: EXPORT VERIFY UNVERIFIED:" in capsys.readouterr().err


def test_cli_without_an_owner_id_is_unverified(capsys):
    assert dash_cli._report_export_verify(object(), SYNCED, None) == 1
    assert "EXPORT VERIFY UNVERIFIED" in capsys.readouterr().err


def test_cli_nothing_synced_says_the_check_was_skipped(capsys):
    """Review N2: a check that was asked for and did not run says so."""
    assert dash_cli._report_export_verify(object(), [], OWNER) == 0
    out = capsys.readouterr()
    assert out.out.startswith("EXPORT VERIFY SKIPPED: this sync carried no dashboards")
    assert out.err == ""


def test_cli_stale_building_verdict_carries_the_read_error(monkeypatch, capsys):
    monkeypatch.setattr(dash_cli, "verify_dashboard_export", lambda *a, **k: _result(
        mat.EXPORT_BUILDING, building=[(ID_A, "Morning Coffee")], waited_s=720,
        read_error="export zip download failed (503)"))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER) == 1
    err = capsys.readouterr().err
    assert "ERROR: EXPORT VERIFY UNVERIFIED:" in err and "download failed (503)" in err


def test_cli_flag_is_opt_in_and_wired():
    ns = dash_cli.build_parser().parse_args(["sync"])
    assert ns.verify_export is False and ns.verify_export_timeout == 720
    ns = dash_cli.build_parser().parse_args(["sync", "--verify-export", "--verify-export-timeout", "900"])
    assert ns.verify_export is True and ns.verify_export_timeout == 900
    with pytest.raises(SystemExit):
        dash_cli.build_parser().parse_args(["sync", "--verify-export-timeout", "-1"])


# --- MATERIALIZATION UNCHECKED (broken export) versus ABSENT (missing dashboard) -

def _materialize(monkeypatch, blob, owner=OWNER, dashboards=SYNCED):
    monkeypatch.setattr(dash_client, "export_content_zip", lambda c, types, **k: blob)
    statuses = dash_client.check_dashboard_materialization(
        object(), dashboards, recheck_wait_s=0, owner_user_id=owner)
    return {s.id: s for s in statuses}


def test_no_owner_entry_is_unchecked_and_says_the_export_is_broken(monkeypatch):
    """What fired falsely on four instances: the export dropped the owner, so
    every synced dashboard read as ABSENT while all of them were installed."""
    got = _materialize(monkeypatch, _zip({OTHER: [_built(ID_STOCK)]}))
    for did in (ID_A, ID_B):
        st = got[did]
        assert st.state == mat.UNCHECKED and st.owner_user_id == OWNER
        msg = mat.describe_status(st)
        assert f"returned no dashboards at all for owner {OWNER}" in msg
        assert "not evidence this dashboard is absent" in msg
        assert "export is broken" in msg
        assert "was in the import but is not on the instance" not in msg


def test_absent_with_a_populated_owner_entry_still_means_this_dashboard(monkeypatch):
    got = _materialize(monkeypatch, _zip({OWNER: [_built(ID_A), _built(ID_STOCK)]}))
    assert got[ID_A].state == mat.COMPLETE
    st = got[ID_B]
    assert st.state == mat.ABSENT
    msg = mat.describe_status(st)
    assert "was in the import but is not on the instance afterwards" in msg
    assert "no dashboards at all" not in msg


def test_without_an_owner_id_an_entirely_empty_export_is_the_signal(monkeypatch):
    got = _materialize(monkeypatch, _zip({}), owner=None)
    assert got[ID_A].state == mat.UNCHECKED
    assert "returned no dashboards at all." in mat.describe_status(got[ID_A])
    got = _materialize(monkeypatch, _zip({OTHER: [_built(ID_STOCK)]}), owner=None)
    assert got[ID_A].state == mat.ABSENT


def test_cli_and_handler_label_the_broken_export_line_unchecked(capsys):
    """Review N1: the label must not say ABSENT above a sentence that says
    the absence proves nothing."""
    st = mat.MaterializationStatus(id=ID_A, name="Morning Coffee", state=mat.UNCHECKED,
                                   owner_user_id=OWNER)
    assert dash_cli.report_materialization_statuses([st]) == 0
    err = capsys.readouterr().err
    assert "WARNING: MATERIALIZATION UNCHECKED: dashboard 'Morning Coffee'" in err
    assert "MATERIALIZATION ABSENT" not in err
    assert "the DASHBOARDS export returned no dashboards at all for owner" in err
    item = dash_handler._materialization_item(_D(ID_A, "Morning Coffee"), st)
    assert item.status == "warn" and item.message.startswith("MATERIALIZATION UNCHECKED:")
    assert "export is broken" in item.message


def test_cli_and_handler_pass_the_owner_to_the_check(monkeypatch):
    seen = {}

    def _fake(client, dashboards, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(dash_cli, "check_dashboard_materialization", _fake)
    dash_cli._report_materialization(object(), SYNCED, owner_user_id=OWNER)
    assert seen["owner_user_id"] == OWNER
    seen.clear()
    monkeypatch.setattr(dash_handler, "check_dashboard_materialization", _fake)
    dash_handler._materialization_by_id(object(), SYNCED, owner_user_id=OWNER)
    assert seen["owner_user_id"] == OWNER


# --- cmd_sync wiring ------------------------------------------------------------

MAT_CALLS: list = []


def _stub_sync(monkeypatch, tmp_path, **flags):
    import types

    MAT_CALLS.clear()

    api_result = {"state": "FINISHED", "operationSummaries": [
        {"contentType": "DASHBOARDS", "imported": 2, "skipped": 0, "failed": 0, "total": 2,
         "state": "FINISHED"}]}
    monkeypatch.setattr(dash_cli, "_load", lambda args: ([], list(SYNCED)))
    monkeypatch.setattr(dash_cli, "_resolve_import_navigations", lambda args, d: (0, None))
    monkeypatch.setattr(dash_cli, "_check_sm_referents_before_import", lambda *a, **k: 0)
    monkeypatch.setattr(dash_cli, "plan_dashboard_import", lambda c, d: (d, None, []))
    monkeypatch.setattr(dash_cli.VCFOpsClient, "from_env", classmethod(lambda cls, **kw: object()))
    monkeypatch.setattr(dash_cli, "get_current_user", lambda c: {"id": OWNER, "userName": "admin"})
    monkeypatch.setattr(dash_cli, "discover_marker_filename", lambda c: "1L.v1")
    monkeypatch.setattr(dash_cli, "build_import_zip", lambda *a, **k: b"zip")
    monkeypatch.setattr(dash_cli, "import_content_zip", lambda c, b: api_result)
    monkeypatch.setattr(dash_cli, "_run_dep_walker", lambda *a, **k: 0)
    monkeypatch.setattr(dash_cli, "_report_materialization",
                        lambda *a, **k: MAT_CALLS.append(k) or 0)
    return types.SimpleNamespace(
        views_dir=str(tmp_path / "views"), dashboards_dir=str(tmp_path / "dashboards"),
        profile=None, supermetrics_dir=str(tmp_path / "supermetrics"),
        auto_enable_metrics=False, skip_metric_check=True, **flags,
    )


def test_cmd_sync_passes_the_importing_user_to_the_materialization_check(monkeypatch, tmp_path):
    """Review W6: the owner keyword at the real call site. Without it the
    broken-export wording appears only when the whole export is empty."""
    args = _stub_sync(monkeypatch, tmp_path)
    assert dash_cli.cmd_sync(args) == 0
    assert [k.get("owner_user_id") for k in MAT_CALLS] == [OWNER]


def test_cmd_sync_owner_reaches_the_export_read(monkeypatch, tmp_path, capsys):
    """End to end through the real report and check: cmd_sync's user id is
    the owner looked for in the zip."""
    args = _stub_sync(monkeypatch, tmp_path, materialization_wait=0)
    monkeypatch.setattr(dash_cli, "_report_materialization", REAL_REPORT_MATERIALIZATION)
    monkeypatch.setattr(dash_client, "export_content_zip",
                        lambda c, types, **k: _zip({OTHER: [_built(ID_STOCK)]}))
    assert dash_cli.cmd_sync(args) == 0
    err = capsys.readouterr().err
    assert err.count("WARNING: MATERIALIZATION UNCHECKED: dashboard '") == 2
    assert f"for owner {OWNER}" in err and "MATERIALIZATION ABSENT" not in err


def test_sync_with_no_dashboards_prints_the_skipped_line(monkeypatch, tmp_path, capsys):
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=60)
    monkeypatch.setattr(dash_cli, "_load", lambda a: ([_D("v1", "A view")], []))
    monkeypatch.setattr(dash_cli, "_column_corpus",
                        lambda *a, **k: (type("C", (), {"resolver": lambda self: type("R", (), {"uuid_for": None})()})(), 0))
    assert dash_cli.cmd_sync(args) == 0
    assert "EXPORT VERIFY SKIPPED:" in capsys.readouterr().out


def test_sync_does_not_verify_the_export_unless_asked(monkeypatch, tmp_path):
    calls = []
    args = _stub_sync(monkeypatch, tmp_path)
    monkeypatch.setattr(dash_cli, "_report_export_verify", lambda *a, **k: calls.append(a) or 1)
    assert dash_cli.cmd_sync(args) == 0
    assert calls == []


def test_sync_verify_export_failure_fails_the_sync(monkeypatch, tmp_path, capsys):
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=60)
    seen = {}

    def _fake(client, dashboards, owner, timeout_s=None, on_wait=None):
        seen.update(owner=owner, timeout_s=timeout_s, ids=[d.id for d in dashboards])
        return _result(mat.EXPORT_OWNER_MISSING, missing=[(ID_A, "Morning Coffee")])

    monkeypatch.setattr(dash_cli, "verify_dashboard_export", _fake)
    assert dash_cli.cmd_sync(args) == 1
    assert seen == {"owner": OWNER, "timeout_s": 60, "ids": [ID_A, ID_B]}
    err = capsys.readouterr().err
    assert "ERROR: EXPORT VERIFY FAILED:" in err and "is broken" in err


def test_sync_verify_export_ok_keeps_rc_zero(monkeypatch, tmp_path, capsys):
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=720)
    monkeypatch.setattr(dash_cli, "verify_dashboard_export",
                        lambda *a, **k: _result(mat.EXPORT_OK, owner_total=236))
    assert dash_cli.cmd_sync(args) == 0
    assert "EXPORT VERIFY OK:" in capsys.readouterr().out
