"""Distribution installers verify a dashboard delete by re-listing (issue #378).

The UI ``deleteTab`` answers HTTP 200 whether or not it deleted anything: on
9.1.1 only the owner's delete deletes, and a non-owner's is a 200 no-op
(knowledge/lessons/ui-delete-200-is-not-a-delete.md). PR #379 made
``vcfcf_dashboards delete-dashboard``, ``cleanup-legacy-prefix`` and the
bundle-uninstall handler re-list; ``install.py`` / ``install.ps1`` printed
"Deleted" on the 200 and exited 0. Now both re-list, report a survivor or an
unverifiable delete as a failure, and the uninstall exits 2.

Three layers, fakes only, no live instance:

1. install.py behaviour, through ``_uninstall_dashboards`` and
   ``_run_uninstall`` (the exit code).
2. install.py parity with the factory's ``VCFOpsUIClient.delete_dashboards_verified``,
   ``dashboard_delete_blockers`` and ``SAME_ID_COPY_NOTE``.
3. install.ps1 under ``pwsh``: the same cases through the template's own
   ``Uninstall-Dashboards``, compared line for line with install.py.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from vcfcf_dashboards.ui_client import (  # noqa: E402
    SAME_ID_COPY_NOTE,
    UIClientError,
    VCFOpsUIClient,
    dashboard_delete_blockers,
)

from ps_runner import ps_exe, run_ps_file  # noqa: E402,F401  (ps_exe is a fixture)

TEMPLATES = SRC / "vcfcf_packaging" / "templates"
PS_HARNESS = Path(__file__).resolve().parent / "fixtures" / "install_ps1_dashboard_delete_harness.ps1"
needs_pwsh = pytest.mark.usefixtures("ps_exe")

U1 = "11111111-1111-1111-1111-111111111111"
U2 = "22222222-2222-2222-2222-222222222222"
U3 = "33333333-3333-3333-3333-333333333333"


@pytest.fixture(scope="module")
def install_mod():
    path = TEMPLATES / "install.py"
    spec = importlib.util.spec_from_file_location("_install_template_delete", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_install_template_delete"] = mod
    spec.loader.exec_module(mod)
    return mod


def _d(uid, name, owner="admin", **kw):
    return {"id": uid, "name": name, "owner": owner, **kw}


class FakeUI:
    """deleteTab answers 200 always; only ids in *deletable* go away.
    *after*: what every listing after the first answers instead of the real
    state: a list, or an exception instance to raise."""

    def __init__(self, dashboards, deletable, after=None, delete_error=None,
                 before_raw=None, after_raw=None, parse=None):
        self.dashboards = [dict(d) for d in dashboards]
        self.deletable = set(deletable)
        self.after = after
        self.delete_error = delete_error
        # *_raw: a malformed 'dashboards' value, read through *parse* (the
        # template's strict reader), as the real client does.
        self.before_raw = before_raw
        self.after_raw = after_raw
        self.parse = parse
        self.sent = []
        self.lists = 0

    def _raw(self, value):
        return self.parse(SimpleNamespace(json=lambda: {"dashboards": value}))

    def list_dashboards(self):
        self.lists += 1
        if self.lists == 1 and self.before_raw is not None:
            return self._raw(self.before_raw)
        if self.lists > 1 and self.after_raw is not None:
            return self._raw(self.after_raw)
        if self.lists > 1 and self.after is not None:
            if isinstance(self.after, Exception):
                raise self.after
            return [dict(d) for d in self.after]
        return [dict(d) for d in self.dashboards]

    # The factory client's spelling, so the same fake drives its method.
    list_dashboards_strict = list_dashboards

    def delete_dashboards(self, targets):
        if self.delete_error is not None:
            raise self.delete_error
        self.sent.append([t[0] for t in targets])
        ids = {t[0] for t in targets}
        self.dashboards = [d for d in self.dashboards
                           if not (d["id"] in ids and d["id"] in self.deletable)]
        return 200  # install.py's UIClient.delete_dashboards returns the status

    def login(self):
        pass

    def logout(self):
        pass


class FakeSuite:
    """Suite API client: only /api/auth/currentuser is read."""

    def __init__(self, user="admin"):
        self.user = user

    def _req(self, method, path, **kw):
        assert path == "/api/auth/currentuser", path
        if self.user is None:
            return SimpleNamespace(status_code=500, json=lambda: {})
        return SimpleNamespace(status_code=200, json=lambda: {"username": self.user, "id": "u"})

    def authenticate(self):
        pass


def _run(install_mod, ui, names, user="admin", capsys=None):
    ctx = {"ui_client": ui, "client": FakeSuite(user), "names": list(names), "warnings": []}
    install_mod._uninstall_dashboards(ctx)
    return ctx["warnings"]


# --- 1. install.py behaviour ----------------------------------------------------

def test_non_owner_survivor_is_a_failure_not_deleted(install_mod, capsys):
    """The #378 case: a 200 that deleted nothing is never "Deleted"."""
    ui = FakeUI([_d(U1, "[VCF CF] A", owner="other-admin")], deletable=[])
    warnings = _run(install_mod, ui, ["[VCF CF] A"])
    out = capsys.readouterr().out
    assert ui.sent == [[U1]]
    assert "Deleted" not in out.replace("NOT DELETED", "")
    assert len(warnings) == 1
    w = warnings[0]
    assert w.startswith(f"Dashboard NOT DELETED: '[VCF CF] A' ({U1}, owner=other-admin) "
                        "still listed after the delete (the delete answered HTTP 200); likely cause: ")
    assert ("listed owner 'other-admin' differs from session user 'admin'; only "
            "the owner's delete deletes (measured on 8.18.7, 9.0.2 and 9.1.1)") in w
    assert ("Delete it in the VCF Operations UI (Manage Dashboards) signed in as "
            "'other-admin', then run the uninstall again") in w
    assert "Run the uninstall signed in as" not in w  # the uninstall refuses non-admin
    assert w.endswith(SAME_ID_COPY_NOTE)
    assert f"  WARN  {w}" in out


def test_owner_delete_is_verified_gone(install_mod, capsys):
    ui = FakeUI([_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] Other")], deletable=[U1])
    warnings = _run(install_mod, ui, ["[VCF CF] A"])
    assert warnings == []
    assert "  OK  Deleted (gone from the listing): [VCF CF] A" in capsys.readouterr().out
    assert ui.lists == 2  # listed before and after


def test_survivor_owned_by_session_user_says_cause_unknown(install_mod):
    ui = FakeUI([_d(U1, "[VCF CF] A", owner="admin")], deletable=[])
    (w,) = _run(install_mod, ui, ["[VCF CF] A"])
    assert ("cause unknown: the listed owner is the session user 'admin', whose delete "
            "deletes on 9.0.2 and 9.1.1") in w


class _HtmlSession:
    """deleteTab answers 200 text/html (an owner's delete that worked on
    9.0.2, 2026-12-14 non-owner note section 4); *deletes* says whether it
    really removed the dashboard."""

    def __init__(self, ui, deletes):
        self.ui, self.deletes = ui, deletes

    def post(self, url, data=None, **kw):
        assert data["mainAction"] == "deleteTab"
        ids = [t["tabId"] for t in json.loads(data["tabIds"])]
        if self.deletes:
            self.ui.dashboards = [d for d in self.ui.dashboards if d["id"] not in ids]

        def _no_json():
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return SimpleNamespace(status_code=200, headers={"Content-Type": "text/html;charset=UTF-8"},
                               text="<html><body>ok</body></html>", json=_no_json,
                               raise_for_status=lambda: None)


@pytest.mark.parametrize("deletes", [True, False], ids=["gone", "still-listed"])
def test_an_html_200_answer_is_judged_by_the_relist(install_mod, capsys, deletes):
    """The delete's verdict comes from the re-list, never from the answer's
    content type: the shipped UIClient.delete_dashboards with an HTML 200."""
    listing = FakeUI([_d(U1, "[VCF CF] A", owner="admin")], deletable=[])
    ui = install_mod.UIClient("ops.example.test", "admin", "placeholder")
    ui._session = _HtmlSession(listing, deletes)
    ui._csrf_token = "csrf"
    ui.list_dashboards = listing.list_dashboards
    warnings = _run(install_mod, ui, ["[VCF CF] A"])
    out = capsys.readouterr().out
    if deletes:
        assert warnings == []
        assert "  OK  Deleted (gone from the listing): [VCF CF] A" in out
    else:
        assert len(warnings) == 1
        assert warnings[0].startswith(f"Dashboard NOT DELETED: '[VCF CF] A' ({U1}, owner=admin) "
                                      "still listed after the delete (the delete answered HTTP 200)")
    assert "batch delete failed" not in out


def test_factory_delete_accepts_an_html_200(monkeypatch):
    """The factory client too: an HTML 200 is not a failed delete."""
    listing = FakeUI([_d(U1, "[VCF CF] A")], deletable=[])
    ui = VCFOpsUIClient.__new__(VCFOpsUIClient)
    ui._host = "ops.example.test"
    session = _HtmlSession(listing, True)
    monkeypatch.setattr(ui, "_require_auth", lambda: (session, "csrf"), raising=False)
    monkeypatch.setattr(ui, "list_dashboards_strict", listing.list_dashboards, raising=False)
    res = ui.delete_dashboards_verified([(U1, "[VCF CF] A")], before=[_d(U1, "[VCF CF] A")])
    assert res.deleted == [(U1, "[VCF CF] A")] and res.remaining == []


def test_survivor_with_unreadable_session_user(install_mod):
    ui = FakeUI([_d(U1, "[VCF CF] A", owner="other")], deletable=[])
    (w,) = _run(install_mod, ui, ["[VCF CF] A"], user=None)
    assert ("cause unknown: the session user could not be read (/api/auth/currentuser), "
            "so the listed owner was not compared") in w


def test_unreadable_after_listing_is_not_verified(install_mod):
    ui = FakeUI([_d(U1, "[VCF CF] A")], deletable=[U1],
                after=RuntimeError("getDashboardList answer has no 'dashboards' key"))
    (w,) = _run(install_mod, ui, ["[VCF CF] A"])
    assert w == (f"Dashboard delete NOT VERIFIED: '[VCF CF] A' ({U1}): the listing after the "
                 "delete could not be read: getDashboardList answer has no 'dashboards' key")


def test_after_listing_that_lost_a_non_target_is_not_trusted(install_mod):
    ui = FakeUI([_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] Other")], deletable=[U1], after=[])
    (w,) = _run(install_mod, ui, ["[VCF CF] A"])
    assert w == (f"Dashboard delete NOT VERIFIED: '[VCF CF] A' ({U1}): the listing after the "
                 "delete lost 1 dashboard(s) that were not targets, so it cannot be trusted")


def test_same_named_copies_are_refused_and_nothing_is_sent(install_mod):
    ui = FakeUI([_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] A", owner="ops-team")],
                deletable=[U1, U2])
    (w,) = _run(install_mod, ui, ["[VCF CF] A"])
    assert ui.sent == []
    assert w == (f"Dashboard '[VCF CF] A': 2 dashboards carry this name ({U1} (owner=admin), "
                 f"{U2} (owner=ops-team)); none deleted. In the VCF Operations UI (Manage "
                 "Dashboards), delete the copies (they show under this name), each signed in "
                 "as its owner, then run the uninstall again")


def test_failed_delete_call_is_a_failure(install_mod):
    ui = FakeUI([_d(U1, "[VCF CF] A")], deletable=[U1],
                delete_error=RuntimeError("deleteTab answered HTTP 500"))
    (w,) = _run(install_mod, ui, ["[VCF CF] A"])
    assert w == "Dashboard batch delete failed: deleteTab answered HTTP 500"


@pytest.mark.parametrize("raw", ["oops", {"x": 1}, 7])
def test_non_list_before_listing_stops_the_run(install_mod, raw):
    ui = FakeUI([], [], before_raw=raw, parse=install_mod._dashboards_from_list_answer)
    with pytest.raises(SystemExit) as exc:
        _run(install_mod, ui, ["[VCF CF] A"])
    assert exc.value.code == 1


def test_session_user_read_never_exits(install_mod):
    """A 401 re-auth inside _req can _die; the owner is then unknown, not fatal."""
    class Dying(FakeSuite):
        def _req(self, method, path, **kw):
            raise SystemExit(1)
    assert install_mod._session_user_name(Dying()) is None


def test_unreadable_before_listing_stops_the_run(install_mod, monkeypatch):
    class Broken(FakeUI):
        def list_dashboards(self):
            raise RuntimeError("getDashboardList answered non-JSON: x")
    with pytest.raises(SystemExit) as exc:
        _run(install_mod, Broken([], []), ["[VCF CF] A"])
    assert exc.value.code == 1


@pytest.mark.parametrize("body, ok", [
    ({"dashboards": []}, True),
    ({"dashboards": [{"id": U1}]}, True),
    ({"other": 1}, False),
    ({"dashboards": None}, False),
    ([], False),
])
def test_listing_is_strict(install_mod, body, ok):
    resp = SimpleNamespace(json=lambda: body)
    if ok:
        assert install_mod._dashboards_from_list_answer(resp) == body["dashboards"]
    else:
        with pytest.raises(RuntimeError):
            install_mod._dashboards_from_list_answer(resp)

    def bad():
        raise ValueError("Expecting value")
    with pytest.raises(RuntimeError, match="non-JSON"):
        install_mod._dashboards_from_list_answer(SimpleNamespace(json=bad))


def _bundle(tmp_path, names):
    d = tmp_path / "b"
    d.mkdir(exist_ok=True)
    manifest = {"name": "b", "content": {"dashboards": {
        "file": "content/dashboard.json", "items": [{"name": n} for n in names]}}}
    return {"dir": d, "manifest": manifest}


def _uninstall(install_mod, monkeypatch, tmp_path, ui, names):
    monkeypatch.setattr(install_mod, "Client", lambda *a, **k: FakeSuite("admin"))
    monkeypatch.setattr(install_mod, "UIClient", lambda *a, **k: ui)
    args = SimpleNamespace(force=False)
    install_mod._run_uninstall(args, "ops.test", "admin", "Local", "pw", True,
                               [_bundle(tmp_path, names)])


def test_uninstall_exits_2_when_a_dashboard_survives(install_mod, monkeypatch, tmp_path, capsys):
    """Fails before #378: the run printed "Deleted" and "Done. All content
    removed successfully." and exited 0."""
    ui = FakeUI([_d(U1, "[VCF CF] A", owner="other-admin")], deletable=[])
    with pytest.raises(SystemExit) as exc:
        _uninstall(install_mod, monkeypatch, tmp_path, ui, ["[VCF CF] A"])
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert "Done with errors (1 delete failure(s)):" in out
    assert "All content removed successfully" not in out


def test_uninstall_survivor_named_not_found_still_exits_2(install_mod, monkeypatch, tmp_path):
    """The already-absent class is keyed on its prefix: a survivor whose name
    contains "not found" must not read as already absent."""
    ui = FakeUI([_d(U1, "[VCF CF] Page not found", owner="x")], deletable=[])
    with pytest.raises(SystemExit) as exc:
        _uninstall(install_mod, monkeypatch, tmp_path, ui, ["[VCF CF] Page not found"])
    assert exc.value.code == 2


def test_uninstall_failed_delete_call_exits_2(install_mod, monkeypatch, tmp_path, capsys):
    ui = FakeUI([_d(U1, "[VCF CF] A")], deletable=[U1],
                delete_error=RuntimeError("deleteTab answered HTTP 500"))
    with pytest.raises(SystemExit) as exc:
        _uninstall(install_mod, monkeypatch, tmp_path, ui, ["[VCF CF] A"])
    assert exc.value.code == 2
    assert "Dashboard batch delete failed: deleteTab answered HTTP 500" in capsys.readouterr().out


def test_uninstall_clean_delete_exits_0(install_mod, monkeypatch, tmp_path, capsys):
    ui = FakeUI([_d(U1, "[VCF CF] A")], deletable=[U1])
    _uninstall(install_mod, monkeypatch, tmp_path, ui, ["[VCF CF] A"])
    assert "Done. All content removed successfully." in capsys.readouterr().out


def test_already_absent_still_exits_0(install_mod, monkeypatch, tmp_path, capsys):
    ui = FakeUI([], deletable=[])
    _uninstall(install_mod, monkeypatch, tmp_path, ui, ["[VCF CF] A"])
    assert "All targeted content was already absent (1 item(s) not found)" in capsys.readouterr().out


# --- 2. parity with the factory -------------------------------------------------

def test_same_id_copy_note_matches_the_factory(install_mod):
    assert install_mod._SAME_ID_COPY_NOTE == SAME_ID_COPY_NOTE


@pytest.mark.parametrize("entry, user", [
    (_d(U1, "a", owner="admin"), "admin"),
    (_d(U1, "a", owner="Admin"), "admin"),
    (_d(U1, "a", owner="other"), "admin"),
    (_d(U1, "a", owner="o'brien"), "admin"),
    (_d(U1, "a", owner=""), "admin"),
    (_d(U1, "a", owner="other"), None),
    ({"id": U1}, "admin"),
])
def test_blockers_match_the_factory(install_mod, entry, user):
    assert install_mod._dashboard_delete_blockers(entry, user) == dashboard_delete_blockers(entry, user)


PARITY = [
    ([_d(U1, "A")], [U1], None),
    ([_d(U1, "A", owner="x")], [], None),
    ([_d(U1, "A"), _d(U2, "B")], [U1], []),
    ([_d(U1, "A")], [U1], "raise"),
    ([_d(U1, "A"), _d(U2, "B"), _d(U3, "C")], [U1, U2], None),
]


@pytest.mark.parametrize("dashboards, deletable, after", PARITY)
def test_verified_delete_matches_the_factory(install_mod, dashboards, deletable, after):
    targets = [(d["id"], d["name"]) for d in dashboards[:2]] + [("44444444-4444-4444-4444-444444444444", "gone")]

    def fresh():
        a = UIClientError("boom") if after == "raise" else after
        return FakeUI(dashboards, deletable, after=a)

    ui1 = fresh()
    mine = install_mod._delete_dashboards_verified(ui1, targets, ui1.list_dashboards())
    ui2 = fresh()
    core = VCFOpsUIClient.delete_dashboards_verified(ui2, targets, before=ui2.list_dashboards_strict())
    assert mine["deleted"] == core.deleted
    assert mine["remaining"] == core.remaining
    assert mine["unlisted"] == core.unlisted
    assert mine["unverifiable"] == core.unverifiable
    assert bool(mine["note"]) == bool(core.note)
    assert ui1.sent == ui2.sent


# --- 3. install.ps1 (pwsh) ------------------------------------------------------

PS_CASES = [
    {"dashboards": [_d(U1, "[VCF CF] A", owner="other-admin")], "deletable": [],
     "names": ["[VCF CF] A"], "session_user": "admin"},
    {"dashboards": [_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] Other")], "deletable": [U1],
     "names": ["[VCF CF] A"], "session_user": "admin"},
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [],
     "names": ["[VCF CF] A"], "session_user": "admin"},
    {"dashboards": [_d(U1, "[VCF CF] A", owner="other")], "deletable": [],
     "names": ["[VCF CF] A"], "session_user": None},
    {"dashboards": [_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] Other")], "deletable": [U1],
     "names": ["[VCF CF] A"], "session_user": "admin", "after": []},
    {"dashboards": [_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] A")], "deletable": [U1, U2],
     "names": ["[VCF CF] A"], "session_user": "admin"},
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [U1],
     "names": ["[VCF CF] A", "[VCF CF] Missing"], "session_user": "admin"},
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [U1],
     "names": ["[VCF CF] A"], "session_user": "admin", "after": "no-key"},
    # N1: the deleteTab call itself fails.
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [U1],
     "names": ["[VCF CF] A"], "session_user": "admin", "delete": "raise"},
    # W1: two copies, two owners.
    {"dashboards": [_d(U1, "[VCF CF] A"), _d(U2, "[VCF CF] A", owner="ops-team")],
     "deletable": [U1, U2], "names": ["[VCF CF] A"], "session_user": "admin"},
    # 2026-12-14 review W6: an HTML 200 answer, deleted and not deleted.
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [U1],
     "names": ["[VCF CF] A"], "session_user": "admin", "delete_answer": "html"},
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [],
     "names": ["[VCF CF] A"], "session_user": "admin", "delete_answer": "html"},
] + [
    # W2: a 'dashboards' value that is not a list, before and after the delete.
    {"dashboards": [_d(U1, "[VCF CF] A")], "deletable": [U1], "names": ["[VCF CF] A"],
     "session_user": "admin", where: raw}
    for where in ("before_raw", "after_raw") for raw in ('"oops"', '{"x":1}', "7")
]

CLASSIFY = [
    "Dashboard not found: [VCF CF] A",
    "Custom group not found: x",
    "Super metric not found: y",
    "Dashboard NOT DELETED: '[VCF CF] Page not found' (x, owner=o) still listed",
    "Dashboard delete NOT VERIFIED: 'x' (y): not found anywhere",
    "View delete failed for 'not found': boom",
]


def _py_case(install_mod, case, capsys):
    after = case.get("after")
    if after == "no-key":
        after = RuntimeError("getDashboardList answer has no 'dashboards' key")
    ui = FakeUI(case["dashboards"], case["deletable"], after=after,
                delete_error=(RuntimeError("deleteTab answered HTTP 500")
                              if case.get("delete") == "raise" else None),
                before_raw=json.loads(case["before_raw"]) if "before_raw" in case else None,
                after_raw=json.loads(case["after_raw"]) if "after_raw" in case else None,
                parse=install_mod._dashboards_from_list_answer)
    capsys.readouterr()
    failed = None
    try:
        warnings = _run(install_mod, ui, case["names"], user=case["session_user"])
    except SystemExit as exc:
        failed, warnings = exc.code, []
    cap = capsys.readouterr()
    lines = [ln for ln in cap.out.splitlines() if ln.strip()]
    return {"warnings": warnings, "lines": lines, "sent": ui.sent, "failed": failed,
            "err": cap.err}


@needs_pwsh
def test_install_ps1_matches_install_py(tmp_path, install_mod, capsys):
    scen = tmp_path / "scenario.json"
    out = tmp_path / "out.json"
    scen.write_text(json.dumps({"cases": PS_CASES, "classify": CLASSIFY}), encoding="utf-8")
    proc = run_ps_file(PS_HARNESS, [TEMPLATES / "install.ps1", scen, out])
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    got = json.loads(out.read_text(encoding="utf-8-sig"))
    assert len(got["cases"]) == len(PS_CASES)
    for case, ps in zip(PS_CASES, got["cases"]):
        py = _py_case(install_mod, case, capsys)
        ps_sent = [list(s) if isinstance(s, list) else [s] for s in (ps["sent"] or [])]
        assert ps_sent == py["sent"], case
        if "before_raw" in case:
            # Both stop before any delete: install.py exits 1, install.ps1
            # Write-Fails (exit 1), naming the same reason.
            assert py["failed"] == 1 and "getDashboardList 'dashboards' is not a list" in py["err"]
            assert ps["failed"] == "getDashboardList 'dashboards' is not a list", case
            assert py["sent"] == [] and ps_sent == []
            continue
        assert ps["failed"] is None and py["failed"] is None, case
        if case.get("after") == "no-key":
            # Same outcome; the reason quotes each side's own listing error.
            prefix = f"Dashboard delete NOT VERIFIED: '[VCF CF] A' ({U1}): the listing after the delete could not be read: "
            assert len(ps["warnings"]) == 1 and ps["warnings"][0].startswith(prefix)
            assert "Dashboard list failed" in ps["warnings"][0]
            assert len(py["warnings"]) == 1 and py["warnings"][0].startswith(prefix)
            continue
        assert list(ps["warnings"] or []) == py["warnings"], case
        assert [ln for ln in (ps["lines"] or []) if ln.strip()] == py["lines"], case
    want = [bool(install_mod._NOT_FOUND_RE.match(s)) for s in CLASSIFY]
    assert want == [True, True, True, False, False, False]
    assert got["classify"] == want
