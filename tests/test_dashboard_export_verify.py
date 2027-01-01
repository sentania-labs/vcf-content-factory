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


OWNER_MISSING_WAITS: list = []
READ_FAILED_WAITS: list = []


def _verify(clock, timeout=720, poll=30, **kw):
    """``waits`` is ``(count, elapsed, timeout)`` per wait line; the fourth
    on_wait argument (owner entry missing) lands in OWNER_MISSING_WAITS and
    the fifth (the read just made failed) in READ_FAILED_WAITS."""
    waits = []
    OWNER_MISSING_WAITS.clear()
    READ_FAILED_WAITS.clear()

    def _on_wait(n, e, t, owner_missing, read_failed):
        waits.append((n, e, t))
        OWNER_MISSING_WAITS.append(owner_missing)
        READ_FAILED_WAITS.append(read_failed)

    result = dash_client.verify_dashboard_export(
        object(), SYNCED, OWNER, timeout_s=timeout, poll_s=poll,
        on_wait=_on_wait, _sleep=clock.sleep, _clock=clock, **kw,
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
    without polling to the deadline, because the entry was seen earlier in
    this run and a second read confirmed it gone."""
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
    assert result.waited_s == 90 and slept == [30, 30, 30] and ex.calls == 4
    assert result.owner_seen_earlier is True
    msg = mat.describe_export_verify(result)
    assert "The entry was there earlier in this run, after the import, and is gone now" in msg
    assert "one of this sync's dashboards is the probable cause" in msg
    assert "after waiting 90 s for the build" in msg
    assert "installed earlier" not in msg


def test_an_owner_entry_never_seen_is_polled_to_the_deadline_before_it_fails(monkeypatch):
    """Review W4: an export already broken at the first read was not broken
    by dashboards this run just imported. Keep polling; fail only at the
    deadline, and do not blame this sync alone."""
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OTHER: [_built(ID_STOCK)]}))
    result, slept, waits = _verify(clock, timeout=100, poll=30)
    assert result.state == mat.EXPORT_OWNER_MISSING
    # reads at 0, 30, 60 and 70 s: the last sleep is cut so the final read
    # starts with the 30 s floor left, and none starts after that
    assert slept == [30, 30, 10] and ex.calls == 4 and result.waited_s == 70
    assert result.owner_seen_earlier is False and result.owner_missing_after_import is False
    assert waits[0] == (2, 0, 100)
    assert OWNER_MISSING_WAITS == [True, True, True]
    msg = mat.describe_export_verify(result)
    assert "the export of every dashboard this owner has is broken" in msg
    # no read of this run predates verify's own: say only what is known
    assert "The entry was missing at every read this verification made" in msg
    assert "cannot tell a dashboard of this owner installed earlier from one of this sync's" in msg
    assert "already broken" not in msg and "most likely broken" not in msg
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
    assert slept == [30, 30, 10] and result.waited_s == 70
    assert ex.calls == 4


def test_the_timeout_is_a_wall_clock_deadline_that_counts_the_exports(monkeypatch):
    """Review W5: each export takes 50 s here. Counting only the sleeps
    would allow 5 reads (over 300 s); the deadline allows 2. The sleep
    before the second is cut to 20 s so it starts with the 30 s floor left."""
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
                  clock=clock, cost_s=50)
    result, slept, waits = _verify(clock, timeout=100, poll=30)
    assert result.state == mat.EXPORT_BUILDING
    assert ex.calls == 2 and slept == [20]
    # elapsed is wall clock: the first export's 50 s are in it
    assert waits == [(1, 50, 100)]
    assert result.waited_s == 120
    # the first read always runs in full; later ones get only the time left
    assert ex.budgets == [180, 30]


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
    assert clock.slept == [30]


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


# --- first live run, 2027-01-01: three messages that were wrong or misleading ----

BROKEN = _zip({}, sharings_only=[OWNER])


def test_a_build_that_landed_before_verify_started_is_still_seen_then_gone(monkeypatch):
    """Live run 1: the entry was in the export right after the import, the
    build landed during the 180 s materialization wait, and every read verify
    made found it gone. With the post-import read as the first observation
    that is "seen, then gone": the check's second read and verify's first
    are two missing reads in a row, so it fails on verify's first read and
    does not blame an earlier-installed dashboard."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN)
    result, slept, _waits = _verify(clock, owner_reads_before=[True, False])
    assert result.state == mat.EXPORT_OWNER_MISSING
    assert result.owner_seen_earlier is True and result.owner_missing_after_import is False
    assert ex.calls == 1 and slept == []
    msg = mat.describe_export_verify(result)
    assert "The entry was there earlier in this run, after the import, and is gone now" in msg
    assert "installed earlier" not in msg and "already broken" not in msg


def test_an_entry_already_missing_right_after_the_import_says_so(monkeypatch):
    """The post-import read found the entry missing too: the export was most
    likely broken before this sync's build, and the run polls to the deadline."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN)
    result, _slept, _waits = _verify(clock, timeout=100, poll=30, owner_reads_before=[False, False])
    assert ex.calls == 4
    assert result.owner_seen_earlier is False and result.owner_missing_after_import is True
    msg = mat.describe_export_verify(result)
    assert "already missing at the first read after the import, before the wait for the build" in msg
    assert "most likely broken before this sync's dashboards were built" in msg
    assert "installed earlier may be the cause, as well as one of this sync's" in msg


def test_the_materialization_check_records_the_owner_entry_at_each_read(monkeypatch):
    """The evidence: present right after the import, gone after the wait."""
    blobs = [_zip({OWNER: [_building(ID_A), _building(ID_B), _built(ID_STOCK)]}), BROKEN]
    monkeypatch.setattr(dash_client, "export_content_zip", lambda c, types, **k: blobs.pop(0))
    monkeypatch.setattr(dash_client, "list_adapter_kind_keys", lambda c: {"VMWARE"})
    reads: list = []
    statuses = dash_client.check_dashboard_materialization(
        object(), SYNCED, recheck_wait_s=180, _sleep=lambda s: None,
        owner_user_id=OWNER, owner_reads=reads)
    assert reads == [True, False]
    assert {s.state for s in statuses} == {mat.UNCHECKED}


def test_cmd_sync_hands_the_post_import_reads_to_verify(monkeypatch, tmp_path, capsys):
    """End to end, run 1: real materialization report and check, real verify.
    The sync fails on the first verify read and attributes it correctly."""
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=720,
                      materialization_wait=180)
    monkeypatch.setattr(dash_cli, "_report_materialization", REAL_REPORT_MATERIALIZATION)
    monkeypatch.setattr(dash_client, "list_adapter_kind_keys", lambda c: {"VMWARE"})
    real_check = dash_client.check_dashboard_materialization
    monkeypatch.setattr(dash_cli, "check_dashboard_materialization",
                        lambda *a, **k: real_check(*a, _sleep=lambda s: None, **k))
    blobs = [_zip({OWNER: [_building(ID_A), _building(ID_B), _built(ID_STOCK)]})]
    monkeypatch.setattr(dash_client, "export_content_zip",
                        lambda c, types, **k: blobs.pop(0) if blobs else BROKEN)
    assert dash_cli.cmd_sync(args) == 1
    out = capsys.readouterr()
    assert "MATERIALIZATION WAIT: 2 dashboard(s) still building" in out.out
    assert "EXPORT VERIFY WAIT" not in out.out
    assert "ERROR: EXPORT VERIFY FAILED:" in out.err
    assert "The entry was there earlier in this run, after the import, and is gone now" in out.err
    assert "installed earlier" not in out.err


def test_cmd_sync_without_the_materialization_check_claims_no_earlier_read(monkeypatch, tmp_path, capsys):
    """Live run 3 (--skip-materialization-check): verify's reads are all there is."""
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=0,
                      skip_materialization_check=True)
    monkeypatch.setattr(dash_client, "export_content_zip", lambda c, types, **k: BROKEN)
    assert dash_cli.cmd_sync(args) == 1
    err = capsys.readouterr().err
    assert "The entry was missing at every read this verification made" in err
    assert "already broken" not in err and "most likely broken" not in err


def test_the_wait_line_says_the_owner_entry_is_missing_not_not_yet_built(monkeypatch, capsys):
    """Live runs 1 and 3 printed "not yet built" for twelve minutes while the
    owner's entry was missing altogether."""
    clock = _Clock()
    _Exports(monkeypatch, BROKEN)
    real = dash_client.verify_dashboard_export
    monkeypatch.setattr(dash_cli, "verify_dashboard_export",
                        lambda *a, **k: real(*a, poll_s=30, _sleep=clock.sleep, _clock=clock, **k))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER, timeout_s=100) == 1
    out = capsys.readouterr()
    lines = [ln for ln in out.out.splitlines() if ln.startswith("EXPORT VERIFY WAIT:")]
    assert len(lines) == 3
    assert lines[0] == (
        f"EXPORT VERIFY WAIT: owner entry dashboards/{OWNER} missing from the export "
        "after 0 s, so none of the 2 synced dashboard(s) can be checked; still polling "
        "in case it is a transient read or a repair not yet rebuilt (up to 100 s)")
    assert "not yet built in the export" not in out.out
    assert "ERROR: EXPORT VERIFY FAILED:" in out.err


def test_the_wait_line_for_dashboards_still_building_is_unchanged(monkeypatch, capsys):
    clock = _Clock()
    _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
             _zip({OWNER: [_built(ID_A), _built(ID_B)]}))
    real = dash_client.verify_dashboard_export
    monkeypatch.setattr(dash_cli, "verify_dashboard_export",
                        lambda *a, **k: real(*a, _sleep=clock.sleep, _clock=clock, **k))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == ("EXPORT VERIFY WAIT: 1 synced dashboard(s) not yet built in the "
                      "export after 0 s; polling (up to 720 s)")
    assert out[1].startswith("EXPORT VERIFY OK: ") and out[1].endswith("after waiting 30 s for the build")


def test_no_read_starts_with_less_than_the_floor_left(monkeypatch):
    """Live run 1: the last poll started 5 s before the deadline and could
    only time out. Exports cost 16 s here, as measured."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN, clock=clock, cost_s=16)
    result, slept, _waits = _verify(clock, timeout=720, poll=30)
    assert dash_client.EXPORT_VERIFY_MIN_READ_S == 30
    assert all(b >= 30 for b in ex.budgets)
    # the final read started with exactly the floor left and finished in time
    assert ex.budgets[-1] == 30 and result.waited_s == 706
    assert sum(slept) + 16 * ex.calls == 706
    assert result.read_error == ""
    assert "could not be read after that" not in mat.describe_export_verify(result)


def test_a_final_read_cut_off_by_the_deadline_leaves_no_read_error_tail(monkeypatch):
    """The export outlasts the time left: that timeout is the deadline, not
    news about the export. The earlier verdict stands with no read-error
    tail, only how old the reading is."""
    clock = _Clock()

    def _export(client, types, timeout_s=None, **kw):
        _export.calls += 1
        if _export.calls == 1:
            return BROKEN
        clock.now += timeout_s  # runs its whole budget out
        raise dash_client.VCFOpsError("dashboard export verification timed out; state=RUNNING")

    _export.calls = 0
    monkeypatch.setattr(dash_client, "export_content_zip", _export)
    result, slept, _waits = _verify(clock, timeout=60, poll=30)
    assert _export.calls == 2 and slept == [30]
    assert result.state == mat.EXPORT_OWNER_MISSING and result.read_error == ""
    msg = mat.describe_export_verify(result)
    assert result.reading_age_s == 60
    assert "timed out" not in msg and "could not be read after that" not in msg
    assert msg.endswith("Synced: 'Morning Coffee', 'Morning Coffee (pin probe)'. The last read was "
                        "still running when the time ran out, so this reading is 60 s old.")


def test_a_real_read_error_on_the_final_read_still_rides_on_the_verdict(monkeypatch):
    """Deadline-limited but failed at once: the export's error, so it is kept."""
    clock = _Clock()
    _Exports(monkeypatch, BROKEN, dash_client.VCFOpsError("export zip download failed (503)"))
    result, _slept, _waits = _verify(clock, timeout=60, poll=30)
    assert result.state == mat.EXPORT_OWNER_MISSING
    assert result.read_error == "export zip download failed (503)"


def test_a_timeout_below_the_floor_reads_once(monkeypatch):
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}))
    result, slept, _waits = _verify(clock, timeout=20)
    assert result.state == mat.EXPORT_BUILDING and slept == [] and ex.calls == 1


# --- framework review 2027-01-01 (W1, W2, N1, N2, N4) ---------------------------

def _scripted(monkeypatch, clock, *script):
    """Each item is a zip, an Exception to raise at once, or "cut": run the
    whole budget out, then time out as export_content_zip does."""
    state = {"calls": 0, "budgets": []}

    def _export(client, types, timeout_s=None, **kw):
        item = script[min(state["calls"], len(script) - 1)]
        state["calls"] += 1
        state["budgets"].append(timeout_s)
        if isinstance(item, str):
            clock.now += timeout_s
            raise dash_client.VCFOpsError("dashboard export verification timed out; state=RUNNING")
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(dash_client, "export_content_zip", _export)
    return state


def test_a_real_failure_before_the_cut_off_read_is_still_reported(monkeypatch):
    """W1: good read, a 503, then the final read cut off by the deadline. The
    503 is the export's own failure and rides on the verdict with the age."""
    clock = _Clock()
    st = _scripted(monkeypatch, clock, _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
                   dash_client.VCFOpsError("export zip download failed (503)"), "cut")
    result, slept, _waits = _verify(clock, timeout=90, poll=30)
    assert st["calls"] == 3 and slept == [30, 30]
    assert result.state == mat.EXPORT_BUILDING
    assert result.read_error == "export zip download failed (503)"
    assert result.reading_age_s == 90
    msg = mat.describe_export_verify(result)
    assert "The export could not be read after that" in msg and "(503)" in msg
    assert "timed out; state=RUNNING" not in msg


def test_a_late_read_that_hangs_its_whole_budget_states_the_age_of_the_reading(monkeypatch):
    """W1: a read given 120 s that runs all of it out is not dropped in
    silence; the message says how old the reading is and blames nothing."""
    clock = _Clock()
    st = _scripted(monkeypatch, clock, _zip({OWNER: [_built(ID_A), _building(ID_B)]}), "cut")
    result, _slept, _waits = _verify(clock, timeout=150, poll=30)
    assert st["budgets"] == [180, 120]
    assert result.read_error == "" and result.reading_age_s == 150
    msg = mat.describe_export_verify(result)
    assert msg.endswith("The last read was still running when the time ran out, "
                        "so this reading is 150 s old.")
    assert "could not be read" not in msg


def test_a_verdict_from_the_last_read_has_no_age(monkeypatch):
    clock = _Clock()
    _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}))
    result, _slept, _waits = _verify(clock, timeout=100, poll=30)
    assert result.reading_age_s == 0
    assert "s old" not in mat.describe_export_verify(result)


def test_one_missing_read_after_a_sighting_does_not_fail_the_sync(monkeypatch):
    """W2: the check saw the entry at both its reads; verify's first read
    comes back without it (someone else's export), the next ones are fine."""
    clock = _Clock()
    ex = _Exports(
        monkeypatch, BROKEN,
        _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
        _zip({OWNER: [_built(ID_A), _built(ID_B)]}),
    )
    result, slept, _waits = _verify(clock, owner_reads_before=[True, True])
    assert result.ok and ex.calls == 3 and slept == [30, 30]
    assert OWNER_MISSING_WAITS == [True, False]


def test_two_missing_reads_after_a_sighting_fail_early(monkeypatch):
    """W2: confirmed at the next poll, not at the deadline."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN)
    result, slept, _waits = _verify(clock, owner_reads_before=[True, True])
    assert result.state == mat.EXPORT_OWNER_MISSING and result.owner_seen_earlier is True
    assert ex.calls == 2 and slept == [30] and result.waited_s == 30
    assert "The entry was there earlier in this run, after the import, and is gone now" in (
        mat.describe_export_verify(result))


def test_the_confirming_read_runs_at_once_when_no_poll_is_left(monkeypatch):
    """W2: timeout 0 reads once, plus the one confirming read."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN, _zip({OWNER: [_built(ID_A), _built(ID_B)]}))
    result, slept, _waits = _verify(clock, timeout=0, owner_reads_before=[True, True])
    assert result.ok and ex.calls == 2 and slept == []
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN)
    result, slept, _waits = _verify(clock, timeout=0, owner_reads_before=[True, True])
    assert result.state == mat.EXPORT_OWNER_MISSING and ex.calls == 2 and slept == []


def test_missing_then_seen_by_the_check_then_gone_is_seen_then_gone(monkeypatch):
    """N4: prior reads [False, True]: the sighting wins over the first read."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN)
    result, slept, _waits = _verify(clock, owner_reads_before=[False, True])
    assert ex.calls == 2 and slept == [30]
    assert result.owner_seen_earlier is True and result.owner_missing_after_import is False
    msg = mat.describe_export_verify(result)
    assert "The entry was there earlier in this run, after the import, and is gone now" in msg
    assert "already missing at the first read after the import" not in msg


def test_an_empty_list_of_earlier_reads_is_no_earlier_read(monkeypatch):
    """N4: [] (the check ran no read) is the same as not passing any."""
    clock = _Clock()
    ex = _Exports(monkeypatch, BROKEN)
    result, _slept, _waits = _verify(clock, timeout=100, poll=30, owner_reads_before=[])
    assert ex.calls == 4
    assert result.owner_seen_earlier is False and result.owner_missing_after_import is False
    assert "The entry was missing at every read this verification made" in (
        mat.describe_export_verify(result))


def test_an_import_that_changed_no_dashboards_hands_verify_an_empty_list(monkeypatch, tmp_path, capsys):
    """N4: MATERIALIZATION SKIPPED runs no export read, so verify gets []."""
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=60)
    monkeypatch.setattr(dash_cli, "import_content_zip", lambda c, b: {
        "state": "FINISHED", "operationSummaries": [
            {"contentType": "DASHBOARDS", "imported": 0, "skipped": 2, "failed": 0, "total": 2,
             "state": "FINISHED"}]})
    seen = {}

    def _fake(client, dashboards, owner, **kw):
        seen.update(kw)
        return _result(mat.EXPORT_OK, owner_total=236)

    monkeypatch.setattr(dash_cli, "verify_dashboard_export", _fake)
    dash_cli.cmd_sync(args)
    assert MAT_CALLS == []
    assert "MATERIALIZATION SKIPPED: the import changed no dashboards" in capsys.readouterr().out
    assert seen["owner_reads_before"] == []


def test_the_wait_line_after_a_failed_read_does_not_say_not_yet_built(monkeypatch, capsys):
    """N1: nothing was read, so nothing is known to be "not yet built"."""
    clock = _Clock()
    _Exports(monkeypatch, dash_client.VCFOpsError("export busy"),
             _zip({OWNER: [_built(ID_A), _built(ID_B)]}))
    real = dash_client.verify_dashboard_export
    monkeypatch.setattr(dash_cli, "verify_dashboard_export",
                        lambda *a, **k: real(*a, _sleep=clock.sleep, _clock=clock, **k))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == ("EXPORT VERIFY WAIT: the DASHBOARDS export could not be read at 0 s, so "
                      "nothing was learned about the 2 synced dashboard(s) on that read; "
                      "retrying (up to 720 s)")
    assert out[1].startswith("EXPORT VERIFY OK: ")


def test_a_failed_read_after_a_good_one_is_flagged_to_on_wait(monkeypatch):
    clock = _Clock()
    _Exports(monkeypatch, BROKEN, dash_client.VCFOpsError("export busy"),
             _zip({OWNER: [_built(ID_A), _built(ID_B)]}))
    result, _slept, waits = _verify(clock)
    assert result.ok
    assert READ_FAILED_WAITS == [False, True] and OWNER_MISSING_WAITS == [True, False]
    assert [w[0] for w in waits] == [2, 2]


def test_the_final_budget_is_the_floor_on_a_real_clock(monkeypatch):
    """N2: a real clock moves between the sleep and the read; int() then gave
    a 29 s budget. Rounded up, and never below the floor."""
    clock = _Clock()

    def _sleep(seconds):
        clock.sleep(seconds)
        clock.now += 0.25  # time passes before the next read starts

    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}))
    dash_client.verify_dashboard_export(
        object(), SYNCED, OWNER, timeout_s=100, poll_s=30, _sleep=_sleep, _clock=clock)
    assert len(ex.budgets) >= 3 and all(b >= 30 for b in ex.budgets)


def test_the_result_keeps_its_positional_field_order():
    """N3: new fields go after read_error."""
    import dataclasses
    names = [f.name for f in dataclasses.fields(mat.ExportVerifyResult)]
    assert names[:9] == ["state", "owner_user_id", "wanted", "owner_total", "missing",
                         "building", "waited_s", "owner_seen_earlier", "read_error"]


# --- CLI ------------------------------------------------------------------------

def _result(state, **kw):
    return mat.ExportVerifyResult(state=state, owner_user_id=OWNER, wanted=2, **kw)


def test_cli_ok_line(monkeypatch, capsys):
    def _fake(client, dashboards, owner, timeout_s=None, on_wait=None, **kw):
        on_wait(2, 0, timeout_s, False, False)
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

    def _fake(client, dashboards, owner, timeout_s=None, on_wait=None, **kw):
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


# --- wording: what was observed (first read vs. a wait) ---------------------------

def test_built_at_the_first_read_is_not_worded_as_a_wait(monkeypatch):
    """Live, 2027-01-01: the build was done before verify started, the one
    export read took 6 s, and the line said "after waiting 6 s for the
    build". Nothing was waited for."""
    clock = _Clock()
    ex = _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _built(ID_B), _built(ID_STOCK)]}),
                  clock=clock, cost_s=6)
    result, slept, waits = _verify(clock)
    assert result.ok and ex.calls == 1 and slept == [] and waits == []
    assert result.reads == 1 and result.waited_s == 6
    msg = mat.describe_export_verify(result)
    assert msg == (
        f"the DASHBOARDS export holds all 2 synced dashboard(s), built, under "
        f"dashboards/{OWNER} (3 dashboard(s) in that entry) at the first read, "
        f"with no wait for the build")
    assert "after waiting" not in msg


def test_a_verdict_after_polling_still_says_how_long_it_waited(monkeypatch):
    clock = _Clock()
    _Exports(monkeypatch, _zip({OWNER: [_built(ID_A), _building(ID_B)]}),
             _zip({OWNER: [_built(ID_A), _built(ID_B)]}), clock=clock, cost_s=6)
    result, slept, _waits = _verify(clock)
    assert result.ok and result.reads == 2 and slept == [30] and result.waited_s == 42
    msg = mat.describe_export_verify(result)
    assert msg.endswith("after waiting 42 s for the build") and "first read" not in msg


def test_a_failed_first_read_counts_as_a_read(monkeypatch):
    """Retried after a poll: the verdict is not from the first read."""
    clock = _Clock()
    _Exports(monkeypatch, dash_client.VCFOpsError("export failed"),
             _zip({OWNER: [_built(ID_A), _built(ID_B)]}), clock=clock, cost_s=6)
    result, slept, _waits = _verify(clock)
    assert result.ok and result.reads == 2 and slept == [30]
    assert "after waiting 42 s for the build" in mat.describe_export_verify(result)


@pytest.mark.parametrize("state, kw, needle", [
    (mat.EXPORT_IDS_MISSING, {"missing": [(ID_A, "Morning Coffee")], "owner_total": 234},
     "with 234 dashboard(s) at the first read, with no wait for the build, but not 1 of the 2 synced"),
    (mat.EXPORT_BUILDING, {"building": [(ID_A, "Morning Coffee")]},
     "had not finished building at the first read, with no wait for the build: 'Morning Coffee'."),
    (mat.EXPORT_OWNER_MISSING, {"missing": [(ID_A, "Morning Coffee")]},
     f"holds no dashboards/{OWNER} entry at the first read, with no wait for the build: the export"),
])
def test_every_first_read_verdict_is_worded_as_a_first_read(state, kw, needle):
    msg = mat.describe_export_verify(_result(state, reads=1, waited_s=6, **kw))
    assert needle in msg and "after waiting" not in msg


def test_a_result_with_no_read_count_keeps_the_elapsed_wording():
    """``reads`` 0 is "not recorded" (a result not from the wrapper)."""
    assert mat.describe_export_verify(_result(mat.EXPORT_OK, waited_s=390)).endswith(
        "after waiting 390 s for the build")
    assert mat.describe_export_verify(_result(mat.EXPORT_OK, owner_total=5)).endswith(
        "(5 dashboard(s) in that entry)")


# --- wording: singular and plural agree -------------------------------------------

def _status(state, kinds, resources, missing=()):
    return mat.MaterializationStatus(
        id=ID_A, name="Morning Coffee", state=state, pending_adapter_kinds=list(kinds),
        missing_adapter_kinds=list(missing), pending_resources=list(resources),
        checked_after_s=180)


def test_one_adapter_kind_and_one_resource_read_in_the_singular():
    """Live, 2027-01-01: "adapter kinds VMWARE and the resources 'vSphere World'"."""
    msg = mat.describe_status(_status(mat.INCOMPLETE, ["VMWARE"], ["vSphere World"]))
    assert "It waits on the adapter kind VMWARE and the resource 'vSphere World'. " in msg
    assert "check that the named resource exists on this instance." in msg
    assert "adapter kinds VMWARE" not in msg and "the resources" not in msg


@pytest.mark.parametrize("kinds, resources, waits_on, check", [
    (["NSXTAdapter", "VMWARE"], ["NSX World", "vSphere World"],
     "It waits on the adapter kinds NSXTAdapter, VMWARE and the resources 'NSX World', 'vSphere World'. ",
     "check that the named resources exist on this instance."),
    (["NSXTAdapter", "VMWARE"], ["vSphere World"],
     "It waits on the adapter kinds NSXTAdapter, VMWARE and the resource 'vSphere World'. ",
     "check that the named resource exists on this instance."),
    (["VMWARE"], ["NSX World", "vSphere World"],
     "It waits on the adapter kind VMWARE and the resources 'NSX World', 'vSphere World'. ",
     "check that the named resources exist on this instance."),
    (["VMWARE"], [], "It waits on the adapter kind VMWARE. ",
     "check that the named resources exist on this instance."),
    ([], [], "It waits on the adapter kinds (none named). ",
     "check that the named resources exist on this instance."),
], ids=["many-many", "many-one", "one-many", "one-none", "none-none"])
def test_incomplete_sentence_agrees_in_number(kinds, resources, waits_on, check):
    msg = mat.describe_status(_status(mat.INCOMPLETE, kinds, resources))
    assert waits_on in msg and msg.endswith(check)


@pytest.mark.parametrize("resources, tail", [
    (["vSphere World"], " It also binds the resource 'vSphere World'."),
    (["NSX World", "vSphere World"], " It also binds the resources 'NSX World', 'vSphere World'."),
    ([], "re-importing does not help."),
])
def test_stalled_sentence_agrees_in_number(resources, tail):
    msg = mat.describe_status(_status(mat.STALLED, ["mpb_x"], resources, missing=["mpb_x"]))
    assert msg.endswith(tail)


# --- EXPORT VERIFY OK after a MATERIALIZATION INCOMPLETE warning --------------------

@pytest.mark.parametrize("names, tail", [
    (["Morning Coffee"],
     ". This resolves the MATERIALIZATION INCOMPLETE warning above for 'Morning Coffee': "
     "it has finished building since"),
    (["Morning Coffee", "Morning Coffee (pin probe)"],
     ". This resolves the 2 MATERIALIZATION INCOMPLETE warnings above, for 'Morning Coffee', "
     "'Morning Coffee (pin probe)': they have finished building since"),
])
def test_the_ok_line_says_an_earlier_incomplete_warning_is_resolved(monkeypatch, capsys, names, tail):
    monkeypatch.setattr(dash_cli, "verify_dashboard_export",
                        lambda *a, **k: _result(mat.EXPORT_OK, owner_total=236, reads=1, waited_s=6))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER, incomplete_before=names) == 0
    out = capsys.readouterr()
    (line,) = out.out.splitlines()
    assert line.startswith("EXPORT VERIFY OK: the DASHBOARDS export holds all 2 synced dashboard(s)")
    assert line.endswith("at the first read, with no wait for the build" + tail)
    assert out.err == ""


@pytest.mark.parametrize("names", [None, []])
def test_the_ok_line_says_nothing_of_a_warning_that_was_not_printed(monkeypatch, capsys, names):
    monkeypatch.setattr(dash_cli, "verify_dashboard_export",
                        lambda *a, **k: _result(mat.EXPORT_OK, owner_total=236))
    assert dash_cli._report_export_verify(object(), SYNCED, OWNER, incomplete_before=names) == 0
    out = capsys.readouterr().out
    assert "MATERIALIZATION" not in out and "resolves" not in out


def test_a_failed_verify_does_not_claim_the_warning_resolved(monkeypatch, capsys):
    monkeypatch.setattr(dash_cli, "verify_dashboard_export", lambda *a, **k: _result(
        mat.EXPORT_BUILDING, building=[(ID_A, "Morning Coffee")], waited_s=720))
    assert dash_cli._report_export_verify(
        object(), SYNCED, OWNER, incomplete_before=["Morning Coffee"]) == 1
    out = capsys.readouterr()
    assert "resolves" not in out.out + out.err


def test_cmd_sync_incomplete_then_verify_ok_says_the_warning_is_resolved(monkeypatch, tmp_path, capsys):
    """End to end, the run seen live: one dashboard still building after the
    materialization re-check (WARNING: MATERIALIZATION INCOMPLETE), built by
    the time verify read the export (EXPORT VERIFY OK)."""
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=720,
                      materialization_wait=180)
    monkeypatch.setattr(dash_cli, "_report_materialization", REAL_REPORT_MATERIALIZATION)
    monkeypatch.setattr(dash_client, "list_adapter_kind_keys", lambda c: {"VMWARE"})
    real_check = dash_client.check_dashboard_materialization
    monkeypatch.setattr(dash_cli, "check_dashboard_materialization",
                        lambda *a, **k: real_check(*a, _sleep=lambda s: None, **k))
    half = _zip({OWNER: [_building(ID_A, "Morning Coffee"), _built(ID_B), _built(ID_STOCK)]})
    done = _zip({OWNER: [_built(ID_A), _built(ID_B), _built(ID_STOCK)]})
    blobs = [half, half]
    monkeypatch.setattr(dash_client, "export_content_zip",
                        lambda c, types, **k: blobs.pop(0) if blobs else done)
    assert dash_cli.cmd_sync(args) == 0
    out = capsys.readouterr()
    warning = [ln for ln in out.err.splitlines() if "MATERIALIZATION INCOMPLETE" in ln]
    assert len(warning) == 1
    assert warning[0].startswith(
        "WARNING: MATERIALIZATION INCOMPLETE: dashboard 'Morning Coffee' had not finished "
        "building 180 s after the import. It waits on the adapter kind VMWARE and the "
        "resource 'vSphere World'. ")
    ok = [ln for ln in out.out.splitlines() if ln.startswith("EXPORT VERIFY OK:")]
    assert len(ok) == 1
    assert ok[0].endswith(
        "at the first read, with no wait for the build. This resolves the MATERIALIZATION "
        "INCOMPLETE warning above for 'Morning Coffee': it has finished building since")


def test_cmd_sync_with_nothing_incomplete_keeps_the_plain_ok_line(monkeypatch, tmp_path, capsys):
    args = _stub_sync(monkeypatch, tmp_path, verify_export=True, verify_export_timeout=720,
                      materialization_wait=0)
    monkeypatch.setattr(dash_cli, "_report_materialization", REAL_REPORT_MATERIALIZATION)
    done = _zip({OWNER: [_built(ID_A), _built(ID_B), _built(ID_STOCK)]})
    monkeypatch.setattr(dash_client, "export_content_zip", lambda c, types, **k: done)
    assert dash_cli.cmd_sync(args) == 0
    out = capsys.readouterr()
    assert "MATERIALIZATION OK: 2 of 2" in out.out
    assert "resolves" not in out.out and "INCOMPLETE" not in out.out + out.err
