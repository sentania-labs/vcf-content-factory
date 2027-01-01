"""The README's Retired dates do not come from working-tree mtimes.

A fresh clone stamps every file with the clone time, so a date read from a
retired zip's mtime is rewritten to the clone's date at the next publish
(seen 2027-01-01, and already written into two published rows on
2026-07-08). The date is, in order:

1. the date of the git commit that added the file under ``retired/`` (git
   can answer, the file is in HEAD, the clone is not shallow);
2. the date the README already records (first in a shallow clone and
   without git);
3. in a shallow clone, the git add date when that commit is not the
   clone's boundary;
4. today, for a file of a git work tree that HEAD does not hold;
5. the mtime, when nothing else is known.

Real git repositories in ``tmp_path``; commit dates are fixed through
GIT_AUTHOR_DATE / GIT_COMMITTER_DATE. No network.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from vcfcf_packaging import readme_gen
from vcfcf_packaging.readme_gen import (
    _collect_retired_rows,
    _existing_retired_dates,
    _git_retired,
    _git_unquote,
    update_readme_release,
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

TODAY = "2027-01-01"
HEADER = "| Name | Subdir | Retired | Reason | Download |\n|---|---|---|---|---|\n"
REASON = "stale: no source release manifest"


def _git(repo: Path, *args: str, date: str = "") -> str:
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    proc = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=str(repo), env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _row(name: str, subdir: str, date: str) -> str:
    return f"| {name} | {subdir} | {date} | {REASON} | [Download](retired/{subdir}/{name}) |\n"


def _readme(*rows: str) -> str:
    retired = HEADER + "".join(rows) if rows else "_No retired artifacts._\n"
    return ("# Dist\n\nIntro kept verbatim.\n\n<!-- AUTO:START release-catalog -->\n"
            "\n## Bundles\n_No releases yet._\n\n## Retired\n" + retired +
            "<!-- AUTO:END -->\n\nFooter kept verbatim.\n")


def _retire(repo: Path, subdir: str, name: str, body: bytes = b"zip") -> Path:
    path = repo / "retired" / subdir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def _commit(repo: Path, message: str, date: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message, date=date)


def _set_mtime(path: Path, iso_date: str) -> None:
    stamp = time.mktime(time.strptime(iso_date + " 12:00", "%Y-%m-%d %H:%M"))
    os.utime(path, (stamp, stamp))


def _dates(rows: list) -> dict:
    return {f"{r['subdir']}/{r['name']}": r["retired_date"] for r in rows}


def _existing(repo: Path) -> dict:
    return _existing_retired_dates((repo / "README.md").read_text(encoding="utf-8"))


def _added(repo: Path) -> dict:
    info = _git_retired(repo)
    return {k: v[0] for k, v in info.added.items()}


def _retired_table(readme: Path) -> list:
    text = readme.read_text(encoding="utf-8")
    body = text[text.index("## Retired"):text.index("<!-- AUTO:END -->")]
    return [ln for ln in body.splitlines() if ln.startswith("| ") and "Download](" in ln]


def _init(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    return repo


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch, tmp_path):
    monkeypatch.setattr(readme_gen, "_today_utc", lambda: TODAY)
    # A tmp dir is never read as part of some repository above tmp_path.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))


def _make_origin(repo: Path, bundle_row="2026-07-09", dashboard_row="2026-03-04") -> Path:
    """A dist repo: old-dashboard.zip retired 2026-03-04, old-bundle-1.2.zip
    retired 2026-07-09 (the commit dates), and a README whose rows say
    *dashboard_row* / *bundle_row*."""
    _init(repo)
    _retire(repo, "dashboards", "old-dashboard.zip")
    (repo / "README.md").write_text(_readme(), encoding="utf-8")
    _commit(repo, "retire old-dashboard", "2026-03-04T10:00:00+00:00")
    _retire(repo, "bundles", "old-bundle-1.2.zip")
    _commit(repo, "retire old-bundle", "2026-07-09T10:00:00+00:00")
    # The catalog as the generator lays it out, then the rows as given.
    readme = repo / "README.md"
    update_readme_release(readme, dist_repo=repo, releases=[])
    text = readme.read_text(encoding="utf-8")
    text = text.replace(_row("old-bundle-1.2.zip", "bundles", "2026-07-09"),
                        _row("old-bundle-1.2.zip", "bundles", bundle_row))
    text = text.replace(_row("old-dashboard.zip", "dashboards", "2026-03-04"),
                        _row("old-dashboard.zip", "dashboards", dashboard_row))
    readme.write_text(text, encoding="utf-8")
    _commit(repo, "readme", "2026-07-09T11:00:00+00:00")
    return repo


@pytest.fixture
def origin(tmp_path) -> Path:
    return _make_origin(tmp_path / "origin")


ROWS_GIT = ["| old-bundle-1.2.zip | bundles | 2026-07-09 | " + REASON
            + " | [Download](retired/bundles/old-bundle-1.2.zip) |",
            "| old-dashboard.zip | dashboards | 2026-03-04 | " + REASON
            + " | [Download](retired/dashboards/old-dashboard.zip) |"]


# --- the fresh clone ------------------------------------------------------------

def test_a_fresh_clone_with_readme_rows_keeps_every_date(origin, tmp_path):
    """The bug: every mtime is the clone time. With the rows present (and
    true), nothing may change, byte for byte."""
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    now = time.time()
    for z in (clone / "retired").rglob("*.zip"):
        assert abs(z.stat().st_mtime - now) < 3600  # the precondition: clone-time mtimes
    readme = clone / "README.md"
    before = readme.read_bytes()
    assert update_readme_release(readme, dist_repo=clone, releases=[]) is False
    assert readme.read_bytes() == before
    assert _retired_table(readme) == ROWS_GIT
    assert TODAY not in readme.read_text(encoding="utf-8")


def test_a_fresh_clone_whose_readme_lost_its_rows_reads_the_dates_from_git(origin, tmp_path):
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    readme = clone / "README.md"
    readme.write_text(_readme(), encoding="utf-8")
    assert update_readme_release(readme, dist_repo=clone, releases=[]) is True
    assert _retired_table(readme) == ROWS_GIT


def test_a_date_an_old_mtime_publish_wrote_is_corrected_from_git(tmp_path):
    """Review W2: the published README already carries clone-time dates
    (two rows said 2026-07-07 for files retired 2026-06-11). Git is asked
    first, so such a row is corrected rather than kept for ever."""
    origin = _make_origin(tmp_path / "origin", bundle_row="2026-08-30", dashboard_row="2026-08-30")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", str(origin), str(clone))
    readme = clone / "README.md"
    assert _existing(clone) == {"bundles/old-bundle-1.2.zip": "2026-08-30",
                                "dashboards/old-dashboard.zip": "2026-08-30"}
    assert update_readme_release(readme, dist_repo=clone, releases=[]) is True
    assert _retired_table(readme) == ROWS_GIT
    # And it is stable from there.
    assert update_readme_release(readme, dist_repo=clone, releases=[]) is False


def test_a_committed_file_without_a_row_gets_its_commit_date_not_its_mtime(origin):
    z = _retire(origin, "views", "old-view.zip")
    _commit(origin, "retire old-view", "2026-11-20T08:00:00+00:00")
    _set_mtime(z, "2020-02-02")
    assert _dates(_collect_retired_rows(origin, [], _existing(origin))) == {
        "bundles/old-bundle-1.2.zip": "2026-07-09", "dashboards/old-dashboard.zip": "2026-03-04",
        "views/old-view.zip": "2026-11-20"}


# --- the shallow clone: the README is the record -----------------------------------

def _shallow(tmp_path: Path, origin: Path, depth: int) -> Path:
    clone = tmp_path / f"shallow{depth}"
    _git(tmp_path, "clone", "-q", "--depth", str(depth), origin.as_uri(), str(clone))
    assert _git(clone, "rev-parse", "--is-shallow-repository").strip() == "true"
    return clone


def test_a_shallow_clone_keeps_the_readme_rows(tmp_path):
    """Depth 1: the one commit "adds" every file, so git's date is the date
    the history was cut, not when anything was retired."""
    origin = _make_origin(tmp_path / "origin", bundle_row="2026-07-08", dashboard_row="2026-03-01")
    clone = _shallow(tmp_path, origin, 1)
    info = _git_retired(clone)
    assert info.shallow and len(info.boundary) == 1
    assert {v[0] for v in info.added.values()} == {"2026-07-09"}   # both "added" by the boundary
    readme = clone / "README.md"
    before = readme.read_bytes()
    assert update_readme_release(readme, dist_repo=clone, releases=[]) is False
    assert readme.read_bytes() == before
    assert _dates(_collect_retired_rows(clone, [], _existing(clone))) == {
        "bundles/old-bundle-1.2.zip": "2026-07-08", "dashboards/old-dashboard.zip": "2026-03-01"}


def test_a_shallow_clone_without_rows_never_takes_the_boundary_commits_date(tmp_path):
    origin = _make_origin(tmp_path / "origin")
    clone = _shallow(tmp_path, origin, 1)
    for z in (clone / "retired").rglob("*.zip"):
        _set_mtime(z, "2024-08-08")
    assert _dates(_collect_retired_rows(clone, [], {})) == {
        "bundles/old-bundle-1.2.zip": "2024-08-08", "dashboards/old-dashboard.zip": "2024-08-08"}


def test_a_shallow_clone_uses_an_add_it_can_see(tmp_path):
    """Depth 2 of three commits: the bundle's add (second commit) is inside
    the clone; the dashboard's is behind the boundary."""
    origin = _make_origin(tmp_path / "origin")
    _retire(origin, "views", "newer.zip")
    _commit(origin, "retire newer", "2026-11-20T08:00:00+00:00")
    clone = _shallow(tmp_path, origin, 2)
    for z in (clone / "retired").rglob("*.zip"):
        _set_mtime(z, "2024-08-08")
    assert _dates(_collect_retired_rows(clone, [], {})) == {
        "views/newer.zip": "2026-11-20",
        "bundles/old-bundle-1.2.zip": "2024-08-08", "dashboards/old-dashboard.zip": "2024-08-08"}
    # A row, where there is one, still comes first in a shallow clone.
    assert _dates(_collect_retired_rows(clone, [], {"views/newer.zip": "2026-11-19"}))[
        "views/newer.zip"] == "2026-11-19"


# --- the git date -----------------------------------------------------------------

def test_the_date_is_the_commit_that_put_the_file_under_retired_not_its_first_commit(tmp_path):
    """Published in March, moved to retired/ in September: retired in September."""
    repo = _init(tmp_path / "repo")
    (repo / "dashboards").mkdir()
    (repo / "dashboards" / "thing.zip").write_bytes(b"same bytes before and after the move")
    _commit(repo, "publish thing", "2026-03-04T10:00:00+00:00")
    (repo / "retired" / "dashboards").mkdir(parents=True)
    _git(repo, "mv", "dashboards/thing.zip", "retired/dashboards/thing.zip")
    _commit(repo, "retire thing", "2026-09-15T10:00:00+00:00")
    assert _added(repo) == {"dashboards/thing.zip": "2026-09-15"}
    assert _dates(_collect_retired_rows(repo, [])) == {"dashboards/thing.zip": "2026-09-15"}


def test_a_file_retired_twice_carries_the_later_date(tmp_path):
    repo = _init(tmp_path / "repo")
    z = _retire(repo, "dashboards", "thing.zip")
    _commit(repo, "retire", "2026-03-04T10:00:00+00:00")
    z.unlink()
    (repo / "keep.txt").write_text("x")
    _commit(repo, "unretire", "2026-04-01T10:00:00+00:00")
    _retire(repo, "dashboards", "thing.zip")
    _commit(repo, "retire again", "2026-10-10T10:00:00+00:00")
    assert _added(repo) == {"dashboards/thing.zip": "2026-10-10"}


def test_a_later_change_to_a_retired_file_does_not_move_its_date(tmp_path):
    repo = _init(tmp_path / "repo")
    z = _retire(repo, "dashboards", "thing.zip")
    _commit(repo, "retire", "2026-03-04T10:00:00+00:00")
    z.write_bytes(b"rebuilt")
    _commit(repo, "touch", "2026-12-12T10:00:00+00:00")
    assert _added(repo) == {"dashboards/thing.zip": "2026-03-04"}


def test_the_commit_date_is_read_in_utc_whatever_the_zone(tmp_path, monkeypatch):
    repo = _init(tmp_path / "repo")
    _retire(repo, "dashboards", "late.zip")
    _commit(repo, "retire late", "2026-05-01T23:30:00-06:00")  # 05:30 UTC on the 2nd
    for zone in ("America/Chicago", "Asia/Tokyo", "UTC"):
        monkeypatch.setenv("TZ", zone)
        assert _added(repo) == {"dashboards/late.zip": "2026-05-02"}


# --- names git prints its own way (review N4) -------------------------------------------

ODD_NAMES = [
    "their dash (v2) \u00e9.zip",          # non-ASCII: octal-quoted without core.quotePath=false
    'say "hi".zip',                         # a double quote: C-quoted
    "back\\slash.zip",                      # a backslash: C-quoted
    "tab\there.zip",                        # a control character: C-quoted
    " leading space.zip",                   # not quoted, and must not be stripped
    "two  spaces  inside.zip",
    '"quoted whole".zip',
    "\u00e9\"\\ mix\t.zip",
]


def test_odd_file_names_match_their_commit(tmp_path):
    repo = _init(tmp_path / "repo")
    for name in ODD_NAMES:
        _set_mtime(_retire(repo, "ThirdPartyContent/dashboards", name), "2020-02-02")
    _commit(repo, "retire odd names", "2026-06-06T10:00:00+00:00")
    want = {f"ThirdPartyContent/dashboards/{n}": "2026-06-06" for n in ODD_NAMES}
    assert _added(repo) == want
    # Through the whole lookup too: none falls to "today" or to its mtime.
    assert _dates(_collect_retired_rows(repo, [])) == want


@pytest.mark.parametrize("printed, path", [
    ("retired/dashboards/plain.zip", "retired/dashboards/plain.zip"),
    (" retired/lead.zip ", " retired/lead.zip "),
    ('"retired/a\\"b.zip"', 'retired/a"b.zip'),
    ('"retired/a\\\\b.zip"', "retired/a\\b.zip"),
    ('"retired/a\\tb\\nc.zip"', "retired/a\tb\nc.zip"),
    ('"retired/\\303\\251.zip"', "retired/\u00e9.zip"),
    ('"retired/\\1x.zip"', "retired/\x01x.zip"),
    ('"', '"'),
    ("", ""),
    ('"unterminated', '"unterminated'),
])
def test_git_unquote(printed, path):
    assert _git_unquote(printed) == path


# --- no commit yet, and no git -------------------------------------------------------

def test_a_file_retired_by_the_publish_in_progress_is_dated_today(origin, monkeypatch):
    """Moved into retired/ by this run, committed after the README is
    written: its commit will carry today's date. Its mtime (the day the zip
    was built, or the clone time) says nothing."""
    z = _retire(origin, "views", "just-retired.zip")
    _set_mtime(z, "2024-08-08")
    readme = origin / "README.md"
    assert update_readme_release(readme, dist_repo=origin, releases=[]) is True
    assert _retired_table(readme) == ROWS_GIT + [
        _row("just-retired.zip", "views", TODAY).rstrip("\n")]
    # Committed that day, the next run reads the same date from git on any later day.
    _commit(origin, "publish", "2027-01-01T15:00:00+00:00")
    monkeypatch.setattr(readme_gen, "_today_utc", lambda: "2027-06-30")
    assert update_readme_release(readme, dist_repo=origin, releases=[]) is False


def test_a_file_staged_but_not_committed_is_not_committed(origin):
    _retire(origin, "views", "staged.zip")
    _git(origin, "add", "-A")
    assert "views/staged.zip" not in _git_retired(origin).committed
    assert _dates(_collect_retired_rows(origin, [], _existing(origin)))["views/staged.zip"] == TODAY


def test_a_file_re_retired_by_this_publish_after_an_old_delete_is_dated_today(tmp_path):
    """Review N4: an old commit held it under retired/, a later one removed
    it, and the publish in progress moved it back. The log's old add is not
    this copy's."""
    repo = _init(tmp_path / "repo")
    z = _retire(repo, "dashboards", "thing.zip")
    (repo / "keep.txt").write_text("x")
    _commit(repo, "retire", "2026-03-04T10:00:00+00:00")
    z.unlink()
    _commit(repo, "unretire", "2026-04-01T10:00:00+00:00")
    _set_mtime(_retire(repo, "dashboards", "thing.zip"), "2024-08-08")
    info = _git_retired(repo)
    assert info.committed == set() and info.added == {}
    assert _dates(_collect_retired_rows(repo, [])) == {"dashboards/thing.zip": TODAY}
    # Once committed, it is that commit's date.
    _commit(repo, "retire again", "2026-10-10T10:00:00+00:00")
    assert _dates(_collect_retired_rows(repo, [])) == {"dashboards/thing.zip": "2026-10-10"}


def test_a_repository_with_no_commits_dates_its_files_today(tmp_path):
    repo = _init(tmp_path / "repo")
    _set_mtime(_retire(repo, "dashboards", "thing.zip"), "2024-08-08")
    info = _git_retired(repo)
    assert info is not None and info.committed == set() and not info.shallow
    assert _dates(_collect_retired_rows(repo, [])) == {"dashboards/thing.zip": TODAY}


def test_outside_a_git_work_tree_the_readme_row_then_the_mtime(tmp_path):
    dist = tmp_path / "plain"
    _set_mtime(_retire(dist, "dashboards", "thing.zip"), "2024-08-08")
    _set_mtime(_retire(dist, "dashboards", "with-row.zip"), "2024-08-08")
    assert _git_retired(dist) is None
    assert _dates(_collect_retired_rows(dist, [], {"dashboards/with-row.zip": "2026-03-01"})) == {
        "dashboards/thing.zip": "2024-08-08", "dashboards/with-row.zip": "2026-03-01"}


def test_a_plain_directory_inside_another_work_tree_is_not_that_repository(tmp_path):
    """Review N4: a dist directory that is not a repository but sits inside
    one (ignored or untracked there) must not be dated by the outer repo:
    its files would all read as "not committed", so dated today."""
    outer = _init(tmp_path / "outer")
    (outer / "file.txt").write_text("x")
    _commit(outer, "outer", "2026-01-01T10:00:00+00:00")
    dist = outer / "build" / "dist"
    _set_mtime(_retire(dist, "dashboards", "thing.zip"), "2024-08-08")
    assert _git(dist, "rev-parse", "--is-inside-work-tree").strip() == "true"  # the trap
    assert _git_retired(dist) is None
    assert _dates(_collect_retired_rows(dist, [])) == {"dashboards/thing.zip": "2024-08-08"}
    # Even when the outer repository tracks those very files.
    _commit(outer, "track the dist dir", "2026-02-02T10:00:00+00:00")
    assert _git_retired(dist) is None
    assert _dates(_collect_retired_rows(dist, [])) == {"dashboards/thing.zip": "2024-08-08"}


@pytest.mark.parametrize("error", [FileNotFoundError("git"), PermissionError("git"),
                                   subprocess.TimeoutExpired("git", 60)])
def test_without_a_usable_git_the_readme_row_then_the_mtime(origin, monkeypatch, error):
    def _no_git(*a, **k):
        raise error

    z = _retire(origin, "views", "no-row.zip")
    _set_mtime(z, "2024-08-08")
    existing = dict(_existing(origin), **{"bundles/old-bundle-1.2.zip": "2026-07-08"})
    monkeypatch.setattr(readme_gen.subprocess, "run", _no_git)
    assert _git_retired(origin) is None
    assert _dates(_collect_retired_rows(origin, [], existing)) == {
        "bundles/old-bundle-1.2.zip": "2026-07-08", "dashboards/old-dashboard.zip": "2026-03-04",
        "views/no-row.zip": "2024-08-08"}


def test_a_git_command_that_fails_midway_is_no_git(origin, monkeypatch):
    real = readme_gen.subprocess.run

    def flaky(args, **kw):
        if "log" in args:
            return subprocess.CompletedProcess(args, 128, "", "fatal: bad object")
        return real(args, **kw)

    monkeypatch.setattr(readme_gen.subprocess, "run", flaky)
    assert _git_retired(origin) is None


def test_the_git_lookup_runs_once_for_any_number_of_rows(origin, monkeypatch):
    for i in range(4):
        _retire(origin, "views", f"v{i}.zip")
    _commit(origin, "retire four", "2026-11-20T08:00:00+00:00")
    calls = []
    real = readme_gen._git_retired
    monkeypatch.setattr(readme_gen, "_git_retired", lambda d: calls.append(d) or real(d))
    rows = _collect_retired_rows(origin, [])
    assert len(rows) == 6 and len(calls) == 1


def test_no_retired_directory_asks_git_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(readme_gen, "_git_retired",
                        lambda d: (_ for _ in ()).throw(AssertionError("asked")))
    (tmp_path / "d").mkdir()
    assert _collect_retired_rows(tmp_path / "d", []) == []


# --- reading the README's own rows ----------------------------------------------------

def test_existing_rows_are_read_from_the_retired_table_only():
    text = (
        "| not-in-a-section.zip | dashboards | 2001-01-01 | x | y |\n"
        "<!-- AUTO:START bundles -->\n## Retired\n" + HEADER
        + _row("other-section.zip", "dashboards", "2002-02-02") + "<!-- AUTO:END -->\n"
        "<!-- AUTO:START release-catalog -->\n"
        "\n## Dashboards\n| Name | Released | Description | Download | Install |\n"
        "|---|---|---|---|---|\n| live.zip | 2026-01-01 | 2003-03-03 | d | i |\n"
        "\n## Retired\n" + HEADER
        + _row("kept.zip", "dashboards", "2026-03-01")
        + _row("a\\|b.zip", "ThirdPartyContent/dashboards", "2026-04-02")
        + _row("no-date.zip", "views", "-")
        + _row("bad-date.zip", "views", "March 2026")
        + "| short | row |\n"
        + "<!-- AUTO:END -->\n")
    assert _existing_retired_dates(text) == {
        "dashboards/kept.zip": "2026-03-01",
        "ThirdPartyContent/dashboards/a|b.zip": "2026-04-02"}


@pytest.mark.parametrize("text", ["", "# no markers\n", _readme()])
def test_a_readme_with_no_retired_rows_gives_no_dates(text):
    assert _existing_retired_dates(text) == {}


def test_content_outside_the_markers_is_untouched(origin):
    readme = origin / "README.md"
    _retire(origin, "views", "new.zip")
    update_readme_release(readme, dist_repo=origin, releases=[])
    text = readme.read_text(encoding="utf-8")
    assert text.startswith("# Dist\n\nIntro kept verbatim.\n\n<!-- AUTO:START release-catalog -->")
    assert text.endswith("<!-- AUTO:END -->\n\nFooter kept verbatim.\n")
