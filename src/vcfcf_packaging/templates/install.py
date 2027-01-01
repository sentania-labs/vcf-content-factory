#!/usr/bin/env python3
"""VCF Operations content installer/uninstaller.

Installs or uninstalls one or more content bundles found in the bundles/
subdirectory (or a legacy top-level content/ directory).  When multiple
bundles are present, an interactive checklist is shown so the operator can
select which bundles to install or uninstall.

Usage (install, fully interactive -- prompts for all credentials):
    python3 install.py
    python3 install.py --install

Usage (uninstall):
    python3 install.py --uninstall
    python3 install.py --uninstall --force   # skip dependency checks

Note: Uninstall requires the 'admin' account for dashboard/view cleanup.

Usage (explicit flags):
    python3 install.py --host ops.example.com --user admin --password secret
    python3 install.py --uninstall --host ops.example.com --user admin --password secret

Usage (env vars):
    VCFOPS_HOST=ops.example.com VCFOPS_USER=admin VCFOPS_PASSWORD=secret python3 install.py

Args take precedence over env vars; env vars take precedence over interactive prompts.

Exit codes:
    0 -- success (all content installed/removed)
    1 -- fatal error (auth failure, unexpected API error)
    2 -- partial failure (some items skipped or failed; others succeeded)
    3 -- uninstall only: nothing failed, but at least one listed item was
         deliberately left on the instance (a view or custom group other
         content still uses, a recommendation another alert still uses or
         that is not this bundle's to delete). Each is named on a KEPT line.

Requires Python 3.8+. Uses only stdlib plus `requests` (auto-installed
into a temporary venv if not already available).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import io
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Narration must never be able to fail an install (issue #118).
#
# #101 pinned encoding= on this file's text I/O. That covers files only. This
# installer also PRINTS bundle-sourced content names -- view names, dashboard
# names -- and on a customer's native-Windows box with stdout redirected to a
# file or a pipe, Python encodes stdout with the locale encoding (cp1252 on a
# US box). A content name carrying a character outside cp1252 then raises
# UnicodeEncodeError *after the object has already been created on the
# instance*: the work succeeded and the report of it crashed, leaving the
# operator with a traceback over a partially narrated install.
#
# errors="replace" is the load-bearing half. Pinning utf-8 alone would still
# raise on a surrogate or an unencodable code point; "replace" guarantees the
# print always completes. A mangled character in a printed name is cosmetic.
# A traceback after a successful import is not.
#
# stderr gets the same treatment: _die() writes there, and a message about a
# failure must not itself fail.
#
# This runs at import time, before _bootstrap_requests(), because the
# bootstrap prints a temp-directory path that can carry a non-ASCII Windows
# username -- so main() would already be too late.
def _pin_stdio_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        # hasattr guard: sys.stdout is only guaranteed to be a TextIOWrapper
        # when it is a real stream. Under a capture harness, or when stdout is
        # closed, it may be some other file-like object with no reconfigure().
        # Failing to pin is the status quo ante; raising here would break the
        # installer on the very platforms it already worked on.
        try:
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


_pin_stdio_encoding()


# ---------------------------------------------------------------------------
# Bootstrap: ensure `requests` is available. If not, create a temp venv,
# install it, and re-exec this script inside the venv with all original args.
# ---------------------------------------------------------------------------
def _bootstrap_requests() -> None:
    try:
        import requests  # noqa: F401
        return
    except ImportError:
        pass

    import tempfile, venv
    venv_dir = Path(tempfile.mkdtemp(prefix="vcfops_install_venv_"))
    print(f"[bootstrap] Creating venv at {venv_dir} to install requests...")
    venv.create(str(venv_dir), with_pip=True)
    pip = venv_dir / "bin" / "pip"
    if not pip.exists():
        pip = venv_dir / "Scripts" / "pip.exe"
    subprocess.check_call([str(pip), "install", "--quiet", "requests"])
    python = venv_dir / "bin" / "python3"
    if not python.exists():
        python = venv_dir / "Scripts" / "python.exe"
    # Pass all original args through to the re-exec'd interpreter so flags
    # and env vars survive the bootstrap boundary.
    os.execv(str(python), [str(python)] + sys.argv)

_bootstrap_requests()

import requests  # noqa: E402 -- after bootstrap
import urllib3   # noqa: E402


class _VerifyRespectingSession(requests.Session):
    """requests.Session whose verify=False is not overridden by the environment.

    Plain requests lets REQUESTS_CA_BUNDLE / CURL_CA_BUNDLE replace
    Session.verify = False when a request does not pass verify= itself, so
    --skip-ssl-verify (or VCFOPS_VERIFY_SSL=false) silently turns validation back on
    against the exported bundle. Here a session set to verify=False stays
    False; verify=True still honours the env bundle. Mirrors
    vcfcf_common.client.VerifyRespectingSession (this script is standalone).
    """

    def merge_environment_settings(self, url, proxies, stream, verify, cert):
        if verify is None and self.verify is False:
            verify = False
        return super().merge_environment_settings(url, proxies, stream, verify, cert)


def _new_session(verify_ssl: bool) -> "requests.Session":
    s = _VerifyRespectingSession()
    s.verify = verify_ssl
    return s


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
SCRIPT_DIR = Path(__file__).parent


def _load_json_from_path(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def _bundle_display_name(bundle: Dict) -> str:
    """Return the human-readable display name for a bundle.

    Reads manifest["display_name"] when present (set by builder at package
    time).  Falls back to manifest["name"] for legacy zips built before the
    display_name field was introduced.
    """
    manifest = bundle["manifest"]
    return manifest.get("display_name") or manifest.get("name") or bundle["slug"]


# ---------------------------------------------------------------------------
# Bundle discovery and selection
# ---------------------------------------------------------------------------
def _discover_bundles() -> List[Dict]:
    """Discover bundle entries from the bundles/ subtree.

    Returns a list of dicts:
        {"slug": str, "dir": Path, "manifest": dict}

    Fallback: if no bundles/ subtree exists but a legacy top-level bundle.json
    + content/ exist, synthesise a single in-memory entry for backwards
    compatibility (one-release transition; removable later).
    """
    bundles_root = SCRIPT_DIR / "bundles"
    entries: List[Dict] = []

    if bundles_root.exists():
        for bundle_json_path in sorted(bundles_root.glob("*/bundle.json")):
            slug = bundle_json_path.parent.name
            try:
                manifest = json.loads(bundle_json_path.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"  WARN  Could not parse {bundle_json_path}: {exc} -- skipping")
                continue
            entries.append({
                "slug": slug,
                "dir": bundle_json_path.parent,
                "manifest": manifest,
            })

    if not entries:
        # Legacy fallback: flat content/ layout with top-level bundle.json.
        legacy_manifest_path = SCRIPT_DIR / "bundle.json"
        legacy_content_dir = SCRIPT_DIR / "content"
        if legacy_manifest_path.exists() and legacy_content_dir.exists():
            try:
                manifest = json.loads(legacy_manifest_path.read_text(encoding="utf-8"))
            except Exception:
                manifest = {"name": "bundle", "description": "", "content": {}}
            # Synthesise a content map pointing to the legacy content/ directory.
            # Rewrite file paths to be relative to SCRIPT_DIR so the install
            # handlers can resolve them via bundle_dir / file.
            content = manifest.get("content") or {}
            for key, section in content.items():
                rel = section.get("file", "")
                if rel and not rel.startswith("content/"):
                    section["file"] = f"content/{rel}"
            entries.append({
                "slug": manifest.get("name", "bundle"),
                "dir": SCRIPT_DIR,
                "manifest": manifest,
            })
        elif legacy_content_dir.exists():
            # Minimal fallback with no manifest at all, synthesise from files.
            manifest = {"name": "bundle", "description": "", "content": {}}
            legacy_files = {
                "supermetrics": "supermetrics.json",
                "views": "views_content.xml",
                "dashboards": "dashboard.json",
                "customgroups": "customgroup.json",
                "symptoms": "symptoms.json",
                "alerts": "alerts.json",
                "reports": "reports_content.xml",
            }
            content: dict = {}
            for key, fname in legacy_files.items():
                if (legacy_content_dir / fname).exists():
                    content[key] = {"file": f"content/{fname}", "items": []}
            manifest["content"] = content
            entries.append({
                "slug": "bundle",
                "dir": SCRIPT_DIR,
                "manifest": manifest,
            })

    return entries


def _select_bundles(bundles: List[Dict], mode: str) -> List[Dict]:
    """Interactive multi-select checklist for bundles.

    Single bundle: auto-select and return it without prompting.
    Multiple bundles: print checklist (all checked by default),
    accept comma-separated toggle indices, 'all', 'none', or empty to proceed.

    Returns the list of selected bundle dicts.
    """
    if len(bundles) == 1:
        b = bundles[0]
        name = _bundle_display_name(b)
        desc = b["manifest"].get("description", "")
        print(f"\n  Bundle: {name}" + (f" -- {desc}" if desc else ""))
        return bundles

    print(f"\nSelect bundles to {mode} (all selected by default):")
    print("  Toggle: enter comma-separated numbers (e.g. '2' or '1,3')")
    print("  Commands: 'all' to select all, 'none' to deselect all, Enter to proceed")
    print()

    selected = [True] * len(bundles)

    while True:
        for i, b in enumerate(bundles, 1):
            mark = "*" if selected[i - 1] else " "
            name = _bundle_display_name(b)
            desc = b["manifest"].get("description", "")
            n_items = sum(
                len(s.get("items", []))
                for s in b["manifest"].get("content", {}).values()
            )
            detail = f"{n_items} items" if n_items else "no items"
            suffix = f" ({detail})" + (f" -- {desc}" if desc else "")
            print(f"  [{mark}] {i}. {name}{suffix}")

        raw = input("\nToggle [1..N / all / none / Enter to proceed]: ").strip().lower()
        if raw == "":
            break
        elif raw == "all":
            selected = [True] * len(bundles)
        elif raw == "none":
            selected = [False] * len(bundles)
        else:
            for tok in raw.split(","):
                tok = tok.strip()
                if tok.isdigit():
                    idx = int(tok) - 1
                    if 0 <= idx < len(bundles):
                        selected[idx] = not selected[idx]
                    else:
                        print(f"  (ignoring out-of-range index {tok})")
                elif tok:
                    print(f"  (unrecognised token {tok!r} -- ignored)")
        print()

    chosen = [b for b, s in zip(bundles, selected) if s]
    if not chosen:
        print("  No bundles selected. Exiting.")
        sys.exit(0)
    return chosen


def _print_selection_summary(bundles: List[Dict], mode: str) -> None:
    """Print a summary of selected bundles before install/uninstall."""
    print(f"\nWill {mode} {len(bundles)} bundle(s):")
    for b in bundles:
        name = _bundle_display_name(b)
        desc = b["manifest"].get("description", "")
        content = b["manifest"].get("content", {})
        parts: List[str] = []
        for key, section in content.items():
            count = len(section.get("items", []))
            if count:
                parts.append(f"{count} {key}")
        summary = ", ".join(parts) if parts else "no items"
        print(f"  - {name}" + (f" -- {desc}" if desc else ""))
        print(f"    Contents: {summary}")


def _die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def _one_line(text) -> str:
    """*text* trimmed, each line break (and the blanks around it) one space,
    so a pretty-printed server answer is one message line. install.ps1
    ConvertTo-OneLine is the same rule."""
    return re.sub(r"\s*[\r\n]+\s*", " ", (text or "").strip())


def _ok(msg: str) -> None:
    print(f"  OK  {msg}")


def _warn(msg: str) -> None:
    print(f"  WARN  {msg}")


def _verify_supermetrics_enabled(policy_xml: str, sm_ids: list) -> dict:
    """Check which SM IDs appear as enabled in policy XML."""
    root = ET.fromstring(policy_xml)
    enabled_ids = set()
    for elem in root.iter("SuperMetric"):
        if elem.get("enabled", "").lower() == "true":
            enabled_ids.add(elem.get("id", ""))
    return {sm_id: sm_id in enabled_ids for sm_id in sm_ids}


def _step(n: int, total: int, msg: str) -> None:
    print(f"\n[{n}/{total}] {msg}")


#: Spellings of the local account, any case: unset, the Suite API name, the
#: UI form id, and the login page's display names ("Local Users" on 8.18.7,
#: "Local Account" on 9.x). None needs a lookup. Same list as install.ps1
#: $script:LocalSpellings (pinned by tests/test_install_ui_login_auth_source.py).
_LOCAL_SPELLINGS = ("", "local", "localitem", "local users", "local account")


def _is_local_source(source) -> bool:
    return (source or "").strip().lower() in _LOCAL_SPELLINGS


def _resolve_auth_source(raw: str) -> str:
    """Normalise the user-supplied auth source string (--auth-source,
    VCFOPS_AUTH_SOURCE, or the prompt).

    Any local spelling (unset, 'local' in any case, 'localItem', 'Local
    Users', 'Local Account') -> 'Local', the Suite API's name for it.
    Anything else (a directory source name such as 'ad') -> stripped, as
    given. The Suite API token login sends this name; the UI login posts
    'localItem' for 'Local' and otherwise resolves the name to the source's
    id on the instance (UIClient.login).
    """
    if _is_local_source(raw):
        return "Local"
    return raw.strip()


#: Tries, and seconds between them, for the export zip download.
_EXPORT_ZIP_TRIES = 5
_EXPORT_ZIP_RETRY_S = 2


# ---------------------------------------------------------------------------
# VCF Ops Suite API client (thin wrapper around requests.Session)
# ---------------------------------------------------------------------------
class Client:
    def __init__(self, host: str, user: str, password: str,
                 auth_source: str = "Local", verify_ssl: bool = True):
        self.base = f"https://{host}/suite-api"
        self._user = user
        self._password = password
        self._auth_source = auth_source
        self._session = _new_session(verify_ssl)
        self._session.headers.update({
            "Accept": "application/json",
            "Content-Type": "application/json",
        })
        self._token: Optional[str] = None

    def authenticate(self) -> None:
        r = self._session.post(
            f"{self.base}/api/auth/token/acquire",
            json={"username": self._user, "password": self._password,
                  "authSource": self._auth_source},
        )
        if r.status_code != 200:
            _die(f"Authentication failed ({r.status_code}): {_one_line(r.text)}")
        try:
            token = r.json()["token"]
        except (ValueError, KeyError, TypeError):
            token = None
        if not isinstance(token, str) or not token:
            _die("Authentication failed: the token answer is not JSON with a token")
        self._token = token
        self._session.headers["Authorization"] = f"vRealizeOpsToken {self._token}"

    def _req(self, method: str, path: str, **kw) -> requests.Response:
        if not self._token:
            self.authenticate()
        r = self._session.request(method, f"{self.base}{path}", **kw)
        if r.status_code == 401:
            self._token = None
            self.authenticate()
            r = self._session.request(method, f"{self.base}{path}", **kw)
        return r

    def get_current_user(self) -> dict:
        r = self._req("GET", "/api/auth/currentuser")
        if r.status_code != 200:
            _die(f"currentuser failed ({r.status_code}): {r.text}")
        return r.json()

    def get_ops_version(self):
        """Product version from GET /api/versions/current releaseName, or
        None when it cannot be read (same rule as the factory's
        vcfcf_dashboards.client.get_ops_version)."""
        try:
            r = self._req("GET", "/api/versions/current")
            if r.status_code != 200:
                return None
            return _parse_release_name((r.json() or {}).get("releaseName"))
        except Exception:  # noqa: BLE001
            return None

    def discover_marker_filename(self, timeout_s: int = 120) -> str:
        """Discover the target's *L.v1 marker filename via a throwaway export.

        The importer rejects bundles whose marker filename does not match
        the server's own value. The value has been identical on every
        instance examined (8.18.7 to 9.1.1), but is read from the target
        as insurance. Snapshot startTime before POST so a stale
        FINISHED state from a prior export isn't mistaken for our new one.
        """
        deadline = time.monotonic() + timeout_s
        # This loop deliberately keeps polling through a non-200 rather than
        # dying on the first transient, so at timeout `st` is not evidence of
        # anything: it holds the last value seen on a 200, or "" if there
        # never was one. Naming the last-seen signal is what tells an operator
        # whether the API was returning 500s the whole time or genuinely
        # reported a stuck export. install.ps1's sibling loop got this in
        # #120; this is the Python half of the same parity (issue #121).
        last_seen = "no status response yet"
        while True:
            g = self._req("GET", "/api/content/operations/export")
            if g.status_code == 200:
                st = (g.json() or {}).get("state", "")
                last_seen = f"state={st}"
                if st not in ("RUNNING", "INITIALIZED"):
                    break
            else:
                last_seen = f"HTTP {g.status_code}"
            if time.monotonic() > deadline:
                _die("Timed out waiting for prior export to finish "
                     f"(last seen: {last_seen})")
            time.sleep(2)

        prior_start = 0
        g = self._req("GET", "/api/content/operations/export")
        if g.status_code == 200:
            prior_start = (g.json() or {}).get("startTime") or 0

        r = self._req("POST", "/api/content/operations/export",
                      json={"scope": "CUSTOM", "contentTypes": ["SUPER_METRICS"]})
        if r.status_code not in (200, 202):
            _die(f"Marker-probe export failed ({r.status_code}): {r.text}")

        deadline = time.monotonic() + timeout_s
        while True:
            g = self._req("GET", "/api/content/operations/export")
            if g.status_code != 200:
                _die(f"Export status check failed ({g.status_code}): {g.text}")
            body = g.json() or {}
            st = body.get("state", "")
            start_time = body.get("startTime") or 0
            if start_time > prior_start and st.startswith("FINI"):
                break
            if time.monotonic() > deadline:
                _die(f"Marker-probe export timed out; state={st}")
            time.sleep(2)

        z = self._session.get(f"{self.base}/api/content/operations/export/zip")
        if z.status_code != 200:
            _die(f"Export zip download failed ({z.status_code})")
        with zipfile.ZipFile(io.BytesIO(z.content)) as zf:
            for name in zf.namelist():
                if name.endswith("L.v1"):
                    return name
        _die("Export zip did not contain a *L.v1 marker file")
        return ""  # unreachable

    def import_content_zip(self, zip_bytes: bytes, label: str,
                           timeout_s: int = 180, retries: int = 4) -> None:
        """POST a content-zip to the import endpoint and poll until done.

        A 403 'task already running' is retried with exponential backoff.
        endTime is snapshotted before POST so the poll can distinguish our
        import from a prior already-FINISHED one.
        """
        pre = self._req("GET", "/api/content/operations/import")
        prior_end = 0
        if pre.status_code == 200:
            prior_end = (pre.json() or {}).get("endTime") or 0

        for attempt in range(1, retries + 1):
            r = self._session.post(
                f"{self.base}/api/content/operations/import",
                headers={"Content-Type": None},
                params={"force": "true"},
                files={"contentFile": ("content.zip", zip_bytes, "application/zip")},
            )
            if r.status_code == 403:
                wait = 2 ** attempt
                print(f"    [retry {attempt}/{retries}] 403 task busy, waiting {wait}s...")
                time.sleep(wait)
                continue
            if r.status_code not in (200, 202):
                _die(f"Import POST failed for {label} ({r.status_code}): {r.text}")
            break
        else:
            _die(f"Import POST for {label} failed after {retries} retries (task busy)")

        deadline = time.monotonic() + timeout_s
        while True:
            s = self._req("GET", "/api/content/operations/import")
            if s.status_code != 200:
                _die(f"Import status check failed ({s.status_code}): {s.text}")
            body = s.json()
            state = body.get("state", "")
            end_time = body.get("endTime") or 0
            if end_time > prior_end and state not in ("RUNNING", "INITIALIZED"):
                if "FAIL" in state.upper():
                    _die(f"Import of {label} finished with state={state}")
                # Check per-content-type summaries for partial failures even
                # when the top-level state is FINISHED.
                for os_entry in body.get("operationSummaries") or []:
                    os_state = os_entry.get("state", "")
                    os_failed = os_entry.get("failed", 0) or 0
                    os_skipped = os_entry.get("skipped", 0) or 0
                    os_imported = os_entry.get("imported", 0) or 0
                    ct = os_entry.get("contentType", "?")
                    if os_state not in ("FINISHED", "") or os_failed > 0 or os_skipped > 0:
                        print(
                            f"WARN: content type {ct}: "
                            f"imported={os_imported} skipped={os_skipped} "
                            f"failed={os_failed} state={os_state}"
                        )
                return body
            if time.monotonic() > deadline:
                _die(f"Import of {label} did not finish in {timeout_s}s; state={state}")
            time.sleep(2)
        return {}  # unreachable; satisfies type checkers

    def export_dashboards_zip(self, timeout_s: int = 180) -> bytes:
        """One CUSTOM DASHBOARDS export (read-only: it creates no content).

        Used only by the post-install materialization check, which is
        advisory, so every failure raises RuntimeError instead of _die().
        """
        return self.export_zip("CUSTOM", ["DASHBOARDS"], "dashboard export", timeout_s)

    def export_zip(self, scope: str, content_types: List[str], label: str,
                   timeout_s: int = 180) -> bytes:
        """One content export of *content_types* in *scope* (CUSTOM or ALL);
        read-only: it creates no content. Every failure raises RuntimeError
        (never _die()), named with *label*. Same sequence as the factory's
        export_content_zip: wait for any export in flight, snapshot
        startTime, POST, poll for a newer FINISHED run.

        The instance keeps one "last export" for everyone. So the download
        is retried briefly (it answered 400 for a few seconds after
        FINISHED on 9.1.1, 2027-01-01), and the status is read again
        afterwards: when it is no longer this run, another export replaced
        it and the bytes may be that one's, so the call raises.
        """
        deadline = time.monotonic() + timeout_s
        while True:
            g = self._req("GET", "/api/content/operations/export")
            if g.status_code == 200:
                if (g.json() or {}).get("state", "") not in ("RUNNING", "INITIALIZED"):
                    break
            if time.monotonic() > deadline:
                raise RuntimeError("timed out waiting for a prior export to finish")
            time.sleep(2)
        prior_start = 0
        g = self._req("GET", "/api/content/operations/export")
        if g.status_code == 200:
            prior_start = (g.json() or {}).get("startTime") or 0
        r = self._req("POST", "/api/content/operations/export",
                      json={"scope": scope, "contentTypes": list(content_types)})
        if r.status_code not in (200, 202):
            raise RuntimeError(f"{label} failed ({r.status_code}): {r.text[:300]}")
        deadline = time.monotonic() + timeout_s
        while True:
            g = self._req("GET", "/api/content/operations/export")
            if g.status_code != 200:
                raise RuntimeError(f"export status failed ({g.status_code})")
            body = g.json() or {}
            if (body.get("startTime") or 0) > prior_start and \
                    str(body.get("state", "")).startswith("FINI"):
                break
            if time.monotonic() > deadline:
                raise RuntimeError(f"{label} timed out; state={body.get('state')}")
            time.sleep(2)
        mine = (body.get("id"), body.get("startTime"))
        for attempt in range(_EXPORT_ZIP_TRIES):
            z = self._session.get(f"{self.base}/api/content/operations/export/zip")
            if z.status_code == 200:
                break
            if attempt + 1 < _EXPORT_ZIP_TRIES:
                time.sleep(_EXPORT_ZIP_RETRY_S)
        if z.status_code != 200:
            raise RuntimeError(f"export zip download failed ({z.status_code})")
        g = self._req("GET", "/api/content/operations/export")
        after = (g.json() or {}) if g.status_code == 200 else {}
        if (after.get("id"), after.get("startTime")) != mine or \
                not str(after.get("state", "")).startswith("FINI"):
            raise RuntimeError(f"{label} was replaced by another content export before it "
                               f"could be read (the instance keeps one at a time)")
        return z.content

    def list_custom_groups_with_policy(self) -> List[Dict[str, Any]]:
        """Every custom group, each with the id of the policy assigned to it
        under ``policy`` when one is (``GET /api/resources/groups?
        includePolicy=true``; without the parameter, and on the by-id GET,
        the field is absent: measured 8.18.7, 9.0.2, 9.1.1). Raises
        RuntimeError on any answer that is not a 200 with a groups list."""
        out: List[Dict[str, Any]] = []
        page, page_size, seen = 0, 1000, 0
        while True:
            r = self._req("GET", "/api/resources/groups",
                          params={"includePolicy": "true", "page": page, "pageSize": page_size})
            if r.status_code != 200:
                raise RuntimeError(f"custom group list answered HTTP {r.status_code}")
            body = r.json()
            groups = body.get("groups") if isinstance(body, dict) else None
            if not isinstance(groups, list):
                raise RuntimeError("custom group list answer has no 'groups' list")
            out.extend(g for g in groups if isinstance(g, dict))
            seen += len(groups)
            # By rows collected, not by page arithmetic: a server that
            # returns fewer rows per page than asked must not read as whole.
            total = _inuse_whole((body.get("pageInfo") or {}).get("totalCount")
                                 if isinstance(body.get("pageInfo"), dict) else None)
            if not total or seen >= total:
                return out
            if not groups:
                raise RuntimeError(f"custom group list ended at {seen} of {total} group(s)")
            page += 1

    def list_policy_names(self) -> Dict[str, str]:
        """``{policy id: name}`` (``GET /api/policies``). Raises RuntimeError
        on any answer that is not a 200 with a policySummaries list."""
        r = self._req("GET", "/api/policies")
        if r.status_code != 200:
            raise RuntimeError(f"policy list answered HTTP {r.status_code}")
        body = r.json()
        rows = body.get("policySummaries") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise RuntimeError("policy list answer has no 'policySummaries' list")
        return {str(p.get("id")): str(p.get("name") or p.get("id"))
                for p in rows if isinstance(p, dict) and p.get("id")}

    def server_time_ms(self):
        """The instance's clock as epoch ms, from the Date header of
        ``GET /api/versions/current``; None when it cannot be read."""
        try:
            r = self._req("GET", "/api/versions/current")
            return _http_date_ms(r.headers.get("Date"))
        except Exception:  # noqa: BLE001
            return None

    def list_adapter_kind_keys(self) -> set:
        """Adapter-kind keys installed on the target (GET /api/adapterkinds)."""
        r = self._req("GET", "/api/adapterkinds")
        if r.status_code != 200:
            raise RuntimeError(f"adapterkinds read failed ({r.status_code})")
        return {
            str(ak.get("key"))
            for ak in ((r.json() or {}).get("adapter-kind") or [])
            if isinstance(ak, dict) and ak.get("key")
        }

    def get_default_policy_id(self) -> str:
        r = self._req("GET", "/api/policies")
        if r.status_code != 200:
            _die(f"Policy list failed ({r.status_code}): {r.text}")
        for p in r.json().get("policySummaries") or []:
            if p.get("defaultPolicy"):
                return p["id"]
        _die("No default policy found in /api/policies")
        return ""

    def list_supermetrics_by_name(self, names: List[str]) -> Dict[str, str]:
        """Return {name: id} for the given SM names (case-sensitive exact match).

        Uses the server-resolved ID for the enable step, the content-zip
        importer may assign a different server-side ID than the UUID in the
        YAML, so we resolve by name after import rather than trusting the
        pre-import UUID.
        """
        found: Dict[str, str] = {}
        page, page_size = 0, 1000
        target = set(names)
        while True:
            r = self._req("GET", "/api/supermetrics",
                          params={"page": page, "pageSize": page_size})
            if r.status_code != 200:
                _die(f"Super metric list failed ({r.status_code}): {r.text}")
            body = r.json()
            items = body.get("superMetrics") or []
            for sm in items:
                if sm.get("name") in target:
                    found[sm["name"]] = sm["id"]
            info = body.get("pageInfo") or {}
            total = info.get("totalCount", len(items))
            if (page + 1) * page_size >= total or not items:
                break
            page += 1
        return found

    def enable_sm_on_default_policy(self, sm_id: str, sm_name: str,
                                    resource_kinds: list) -> None:
        """Assign a super metric to resource kinds and enable it in the
        Default Policy.

        Two-step approach required for content-zip-imported SMs:

        Step 1: resource-kind assignment via PUT /internal/supermetrics/assign
          (without policyIds).  Wires the SM to adapter/resource kind so it
          appears in views.  The policyIds variant does NOT enable content-zip
          SMs on any policy, it is a no-op for this import path.

        Step 2: policy enablement via policy export -> edit XML -> re-import.
          Stale entries for this SM are removed from ALL <SuperMetrics> blocks
          before injecting fresh ones, making this call idempotent/self-healing.
        """
        import re as _re

        policy_id = self.get_default_policy_id()

        # Step 1: resource-kind assignment (no policyIds).
        normalised_rks = [
            {
                "adapterKind": rk.get("adapterKindKey") or rk.get("adapterKind"),
                "resourceKind": rk.get("resourceKindKey") or rk.get("resourceKind"),
            }
            for rk in resource_kinds
        ]
        body = {
            "superMetricId": sm_id,
            "resourceKindKeys": normalised_rks,
        }
        r = self._req(
            "PUT",
            "/internal/supermetrics/assign",
            json=body,
            headers={"X-Ops-API-use-unsupported": "true"},
        )
        if r.status_code != 200:
            raise RuntimeError(
                f"Resource-kind assignment for SM '{sm_name}' failed "
                f"({r.status_code}): {r.text}"
            )

        # Step 2: policy export -> edit XML -> re-import.
        r = self._req(
            "GET", "/api/policies/export",
            params={"id": policy_id},
            headers={"Accept": "application/zip"},
        )
        if r.status_code != 200:
            raise RuntimeError(
                f"Policy export failed ({r.status_code}): {r.text}"
            )

        zip_bytes = r.content
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            xml_names = [n for n in zf.namelist() if n.endswith(".xml")]
            if not xml_names:
                raise RuntimeError("Policy export ZIP contained no XML file")
            xml_name = xml_names[0]
            raw_xml = zf.read(xml_name)
            other_files = {n: zf.read(n) for n in zf.namelist() if n != xml_name}

        # Register namespaces so round-trip preserves prefixes.
        for prefix, uri in _re.findall(
            r'xmlns(?::([A-Za-z_][A-Za-z0-9_.-]*))?=["\']([^"\']+)["\']',
            raw_xml.decode("utf-8"),
        ):
            ET.register_namespace(prefix if prefix else "", uri)

        root = ET.fromstring(raw_xml)

        # Locate <PackageSettings>.
        pkg_settings = root.find(".//{*}PackageSettings")
        if pkg_settings is None:
            pkg_settings = root.find(".//PackageSettings")
        if pkg_settings is None:
            policy_elem = root.find(".//{*}Policy")
            if policy_elem is None:
                policy_elem = root.find(".//Policy")
            if policy_elem is None:
                raise RuntimeError(
                    f"Policy XML has no <Policy> element, cannot inject SM '{sm_name}'"
                )
            pkg_settings = ET.SubElement(policy_elem, "PackageSettings")

        # Purge stale entries for this SM from ALL SuperMetrics blocks.
        all_sm_blocks = (
            pkg_settings.findall("{*}SuperMetrics")
            or pkg_settings.findall("SuperMetrics")
        )
        for block in all_sm_blocks:
            for entry in list(block):
                entry_tag = (
                    entry.tag.split("}")[-1] if "}" in entry.tag else entry.tag
                )
                if entry_tag == "SuperMetric" and entry.get("id") == sm_id:
                    block.remove(entry)

        # Inject fresh enabled entries for each resource kind.
        for rk in normalised_rks:
            adapter_kind = rk["adapterKind"]
            resource_kind = rk["resourceKind"]

            sm_block = None
            for candidate in (
                pkg_settings.findall("{*}SuperMetrics")
                or pkg_settings.findall("SuperMetrics")
            ):
                if (
                    candidate.get("adapterKind") == adapter_kind
                    and candidate.get("resourceKind") == resource_kind
                ):
                    sm_block = candidate
                    break

            if sm_block is None:
                sm_block = ET.SubElement(
                    pkg_settings,
                    "SuperMetrics",
                    {"adapterKind": adapter_kind, "resourceKind": resource_kind},
                )

            ET.SubElement(sm_block, "SuperMetric", {"enabled": "true", "id": sm_id})

        # Serialise and rebuild ZIP.
        edited_xml = ET.tostring(root, encoding="unicode", xml_declaration=False)
        if not edited_xml.startswith("<?xml"):
            edited_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + edited_xml
        edited_xml_bytes = edited_xml.encode("utf-8")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(xml_name, edited_xml_bytes)
            for name, data in other_files.items():
                zf.writestr(name, data)
        zip_out = buf.getvalue()

        # POST the rebuilt ZIP to /api/policies/import?forceImport=true.
        # Must not send Content-Type: application/json for multipart uploads.
        saved_ct = self._session.headers.pop("Content-Type", None)
        try:
            r = self._session.post(
                f"{self.base}/api/policies/import",
                params={"forceImport": "true"},
                files={"policy": ("exportedPolicies.zip", zip_out, "application/zip")},
            )
        finally:
            if saved_ct is not None:
                self._session.headers["Content-Type"] = saved_ct
        if r.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"Policy import failed for SM '{sm_name}' ({r.status_code}): {r.text}"
            )

    def enable_builtin_metrics_on_default_policy(
        self,
        entries: list,
    ) -> dict:
        """Enable built-in object-type metrics on the Default Policy.

        Injects <Metrics adapterKind=... resourceKind=...><Metric enabled="true"
        id=.../>...</Metrics> blocks into exportedPolicies.xml under
        <PackageSettings>, then re-imports the ZIP.  Idempotent: stale <Metric>
        entries for keys being injected are purged before fresh entries are
        written.  Entries for keys NOT being touched are preserved.

        Args:
            entries: list of dicts with keys adapter_kind, resource_kind,
                     metric_key (all str).

        Returns:
            dict mapping metric_key -> bool (True = was already enabled before
            this call).
        """
        import re as _re
        from collections import defaultdict

        if not entries:
            return {}

        grouped: dict = defaultdict(list)
        for e in entries:
            grouped[(e["adapter_kind"], e["resource_kind"])].append(e["metric_key"])

        all_keys = {e["metric_key"] for e in entries}
        policy_id = self.get_default_policy_id()

        # Export ZIP.
        r = self._req(
            "GET", "/api/policies/export",
            params={"id": policy_id},
            headers={"Accept": "application/zip"},
        )
        if r.status_code != 200:
            raise RuntimeError(
                f"Policy export failed ({r.status_code}): {r.text}"
            )

        zip_bytes = r.content
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            xml_names = [n for n in zf.namelist() if n.endswith(".xml")]
            if not xml_names:
                raise RuntimeError("Policy export ZIP contained no XML file")
            xml_name = xml_names[0]
            raw_xml = zf.read(xml_name)
            other_files = {n: zf.read(n) for n in zf.namelist() if n != xml_name}

        for prefix, uri in _re.findall(
            r'xmlns(?::([A-Za-z_][A-Za-z0-9_.-]*))?=["\']([^"\']+)["\']',
            raw_xml.decode("utf-8"),
        ):
            ET.register_namespace(prefix if prefix else "", uri)

        root = ET.fromstring(raw_xml)

        pkg_settings = root.find(".//{*}PackageSettings")
        if pkg_settings is None:
            pkg_settings = root.find(".//PackageSettings")
        if pkg_settings is None:
            policy_elem = root.find(".//{*}Policy")
            if policy_elem is None:
                policy_elem = root.find(".//Policy")
            if policy_elem is None:
                raise RuntimeError(
                    "Policy XML has no <Policy> element -- cannot inject built-in metrics"
                )
            pkg_settings = ET.SubElement(policy_elem, "PackageSettings")

        # Check which keys were already enabled before our edit.
        already_enabled: set = set()
        for block in (
            pkg_settings.findall("{*}Metrics") or pkg_settings.findall("Metrics")
        ):
            for elem in list(block):
                tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
                if tag == "Metric":
                    mid = elem.get("id", "")
                    if mid in all_keys and elem.get("enabled", "").lower() == "true":
                        already_enabled.add(mid)

        # Purge stale <Metric> entries for keys being injected.
        for block in (
            pkg_settings.findall("{*}Metrics") or pkg_settings.findall("Metrics")
        ):
            for elem in list(block):
                tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
                if tag == "Metric" and elem.get("id", "") in all_keys:
                    block.remove(elem)

        # Inject fresh entries grouped by (adapter_kind, resource_kind).
        for (adapter_kind, resource_kind), metric_keys in grouped.items():
            metrics_block = None
            for candidate in (
                pkg_settings.findall("{*}Metrics") or pkg_settings.findall("Metrics")
            ):
                if (
                    candidate.get("adapterKind") == adapter_kind
                    and candidate.get("resourceKind") == resource_kind
                ):
                    metrics_block = candidate
                    break
            if metrics_block is None:
                metrics_block = ET.SubElement(
                    pkg_settings,
                    "Metrics",
                    {"adapterKind": adapter_kind, "resourceKind": resource_kind},
                )
            for metric_key in metric_keys:
                ET.SubElement(
                    metrics_block,
                    "Metric",
                    {"enabled": "true", "id": metric_key},
                )

        # Serialise and rebuild ZIP.
        edited_xml = ET.tostring(root, encoding="unicode", xml_declaration=False)
        if not edited_xml.startswith("<?xml"):
            edited_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + edited_xml
        edited_xml_bytes = edited_xml.encode("utf-8")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(xml_name, edited_xml_bytes)
            for name, data in other_files.items():
                zf.writestr(name, data)
        zip_out = buf.getvalue()

        # POST rebuilt ZIP.
        saved_ct = self._session.headers.pop("Content-Type", None)
        try:
            r = self._session.post(
                f"{self.base}/api/policies/import",
                params={"forceImport": "true"},
                files={"policy": ("exportedPolicies.zip", zip_out, "application/zip")},
            )
        finally:
            if saved_ct is not None:
                self._session.headers["Content-Type"] = saved_ct
        if r.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"Policy import for built-in metrics failed ({r.status_code}): {r.text}"
            )

        return {key: key in already_enabled for key in all_keys}

    def export_default_policy_xml(self, policy_id: str) -> str:
        """Export a policy and return the raw XML from the ZIP."""
        r = self._req(
            "GET", "/api/policies/export",
            params={"id": policy_id},
            headers={"Accept": "application/zip"},
        )
        if r.status_code != 200:
            raise RuntimeError(
                f"Policy export failed ({r.status_code}): {r.text}")
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            for name in zf.namelist():
                if name.endswith(".xml"):
                    return zf.read(name).decode("utf-8")
        raise RuntimeError("Policy export ZIP contained no XML file")

    def upsert_custom_group(self, payload: dict) -> None:
        name = payload["resourceKey"]["name"]
        r = self._req("GET", "/api/resources/groups",
                      params={"name": name, "pageSize": 100})
        if r.status_code != 200:
            _die(f"Custom group list failed ({r.status_code}): {r.text}")
        existing_id = None
        for g in r.json().get("groups") or []:
            if (g.get("resourceKey") or {}).get("name") == name:
                existing_id = g["id"]
                break
        if existing_id:
            r = self._req("PUT", f"/api/resources/groups/{existing_id}", json=payload)
            if r.status_code == 500:
                # The custom group PUT endpoint sometimes returns 500 even when
                # the update was applied. Verify by fetching the group before
                # treating it as fatal.
                chk = self._req("GET", "/api/resources/groups",
                                params={"name": name, "pageSize": 100})
                found = any(
                    (g.get("resourceKey") or {}).get("name") == name
                    for g in (chk.json().get("groups") or [])
                ) if chk.status_code == 200 else False
                if found:
                    _warn(f"Custom group PUT returned 500 but group exists, treating as success: {name}")
                else:
                    _die(f"Custom group PUT failed ({r.status_code}): {r.text}")
            elif r.status_code not in (200, 201, 204):
                _die(f"Custom group PUT failed ({r.status_code}): {r.text}")
        else:
            r = self._req("POST", "/api/resources/groups", json=payload)
            if r.status_code not in (200, 201):
                _die(f"Custom group POST failed ({r.status_code}): {r.text}")

    # ------------------------------------------------------------------
    # Uninstall helpers
    # ------------------------------------------------------------------

    def find_supermetric_ids(self, names: List[str]) -> Dict[str, str]:
        """Return {name: id} for super metrics matching any of the given names."""
        return self.list_supermetrics_by_name(names)

    def delete_supermetric(self, sm_id: str) -> int:
        """DELETE /api/supermetrics/{id}. Returns HTTP status code."""
        r = self._req("DELETE", f"/api/supermetrics/{sm_id}")
        return r.status_code

    def find_customgroup_ids(self, names: List[str]) -> Dict[str, str]:
        """Return {name: id} for custom groups matching any of the given names."""
        found: Dict[str, str] = {}
        target = set(names)
        page, page_size = 0, 1000
        while True:
            r = self._req("GET", "/api/resources/groups",
                          params={"page": page, "pageSize": page_size})
            if r.status_code != 200:
                _die(f"Custom group list failed ({r.status_code}): {r.text}")
            body = r.json()
            groups = body.get("groups") or []
            for g in groups:
                n = (g.get("resourceKey") or {}).get("name", "")
                if n in target:
                    found[n] = g["id"]
            info = body.get("pageInfo") or {}
            total = info.get("totalCount", len(groups))
            if (page + 1) * page_size >= total or not groups:
                break
            page += 1
        return found

    def delete_customgroup(self, group_id: str) -> int:
        """DELETE /api/resources/groups/{groupId}. Returns HTTP status code."""
        r = self._req("DELETE", f"/api/resources/groups/{group_id}")
        return r.status_code


# ---------------------------------------------------------------------------
# /ui/ login rules. This template ships standalone; install.ps1 carries the
# same rules and texts, and tests/test_install_ui_login_auth_source.py pins
# the two together.
# The rules, each stated where it is applied below: a local spelling posts
# the localItem form; any other source is looked up by name in the anonymous
# getAuthSources list and posted by id; nothing follows a redirect after the
# seed; no answer text reaches a message. Auth sources in general:
# knowledge/context/wire-formats/auth_source_wire_formats.md.
# ---------------------------------------------------------------------------
#: Source types the login page sends to a browser redirect flow.
_UI_REDIRECT_SOURCE_TYPES = ("SSO_SAML", "VIDM", "VIDB")
#: Markers in an HTML answer the login page's JS acts on.
_UI_PAGE_MARKERS = (
    ("<!-- SessionResolve_Page -->",
     "the server answered its session-resolve page (the browser would reload "
     "to settle an existing session); the installer does not complete that step"),
    ("<!-- Index_Page -->",
     "the server answered its index page (the browser would reload); the login "
     "answer 'ok' never came"),
)
#: Meanings the login page's JS gives other answers, matched by content.
_UI_BODY_MEANINGS = (
    ("notAllowedInteractiveLogin", "this account may not log in interactively"),
    ("concurrentSessionDetected", "another session for this user is active; the "
                                  "installer does not force a login"),
    ("MultipleDomainsExist", "the source spans several domains; give the user as "
                             "user@domain or dns.domain\\user"),
    ("SourceUnavailable", "the auth source is unavailable on the server"),
    ("controllerDown", "the cluster controller is down"),
    ("forceLogin", "another session for this user is active (answer 'forceLogin'); "
                   "the installer does not force a login"),
    ("casaIsDown", "the cluster's CaSA service is down"),
    ("locked", "the account is locked"),
    ("role", "the password was accepted but the account holds no VCF Operations role"),
)


def _ui_source_names(sources) -> str:
    return ", ".join(repr(str(e.get("name"))) for e in sources) or "(none)"


def _ui_auth_source_entry(status, body, wanted: str, host: str):
    """``(entry, None)`` for the one getAuthSources entry named *wanted*
    (exact, then case-insensitive), or ``(None, refusal)``. Every refusal is
    before any credential is posted and says so."""
    if status != 200 or not isinstance(body, list):
        return None, (f"UI login: could not read the auth sources on {host} "
                      f"(getAuthSources answered HTTP {status}, not a JSON list), "
                      f"so the available sources are unknown. No credential was sent.")
    sources = [e for e in body if isinstance(e, dict)]
    wanted = (wanted or "").strip()
    exact = [e for e in sources if str(e.get("name") or "") == wanted]
    matches = exact or [e for e in sources
                        if str(e.get("name") or "").lower() == wanted.lower()]
    names = _ui_source_names(sources)
    if not matches:
        return None, (f"UI login: auth source {wanted!r} not found on {host}; "
                      f"available: {names}. Give one of these names as the auth "
                      f"source. No credential was sent.")
    if len(matches) > 1:
        how = "exactly" if exact else "ignoring case"
        return None, (f"UI login: auth source {wanted!r} does not name one source on "
                      f"{host}: {len(matches)} sources match it {how} "
                      f"({_ui_source_names(matches)}); available: {names}. Give the "
                      f"exact name of one source. No credential was sent.")
    entry = matches[0]
    stype = str(entry.get("type") or "")
    if stype.upper() in _UI_REDIRECT_SOURCE_TYPES:
        return None, (f"UI login: auth source {str(entry.get('name'))!r} on {host} is "
                      f"type {stype}, which logs in through a browser redirect, not "
                      f"the /ui/ login form this installer uses; use a local account "
                      f"or a directory source (Active Directory, LDAP, vCenter). "
                      f"Available: {names}. No credential was sent.")
    if not str(entry.get("id") or "").strip():
        return None, (f"UI login: auth source {str(entry.get('name'))!r} on {host} has "
                      f"no id in getAuthSources; available: {names}. No credential "
                      f"was sent.")
    return entry, None


def _ui_login_form(user: str, password: str, entry) -> Dict[str, str]:
    """The login POST fields. *entry* None is the local account: exactly the
    form this installer has always sent."""
    if entry is None:
        sid, sname, stype = "localItem", "Local Account", ""
    else:
        sid = str(entry.get("id"))
        sname = str(entry.get("name") or "")
        stype = str(entry.get("type") or "")
    return {
        "mainAction": "login",
        "userName": user,
        "password": password,
        "authSourceId": sid,
        "authSourceName": sname,
        "authSourceType": stype,
        "forceLogin": "false",
        "timezone": "0",
        "languageCode": "us",
    }


def _ui_answer_kind(text) -> str:
    """An answer the login page does not recognise, described by kind and
    size only. Its text is never shown: it could echo the form, password
    included, in any encoding."""
    body = (text or "").strip()
    size = len(body.encode("utf-8", "replace"))
    if body.startswith("<"):
        return f"an HTML page ({size} bytes)"
    return f"an unrecognised answer ({size} bytes)"


def _ui_refusal_message(host: str, user: str, entry, local: bool, raw: str) -> str:
    """Why the login answer was not 'ok': only a key it matched, or its kind
    and size, never its text."""
    where = f"UI login on {host} as {user!r}"
    src = "Local" if local else str(entry.get("name"))
    if raw == "?":
        if local:
            return (f"{where} refused: credentials refused for source 'Local' (the "
                    f"local account). Check the user name and password.")
        return (f"{where} refused: credentials or user form refused for source "
                f"{src!r} (the server gives one answer for both). A NETBIOS "
                f"DOMAIN\\user name is refused; user@domain (UPN) works.")
    for marker, meaning in _UI_PAGE_MARKERS:
        if marker in raw:
            return f"{where} (source {src!r}) not completed: {meaning}."
    if not raw.startswith("<"):
        for key, meaning in _UI_BODY_MEANINGS:
            if key in raw:
                return f"{where} (source {src!r}) refused: {meaning} (answer {key!r})."
    return (f"{where} (source {src!r}) failed: the server answered "
            f"{_ui_answer_kind(raw)}, not 'ok'; it is not shown, because it "
            f"could echo the login form.")


# --- the /ui/ session's CSRF token ------------------------------------------
# Same rules and sentences as vcfcf_common.ui_login (_csrf_from_cookie,
# _global_data_token, _no_token_message, _close_note) and install.ps1
# (Get-UiCsrfFromCookie, Get-UiGlobalDataToken, Get-UiNoTokenMessage,
# Get-UiCloseNote); tests/test_ui_login_token_parity.py pins the three.
#
# Through VCF Operations 9.1.1 the OPS_SESSION cookie is base64 JSON carrying
# csrfToken. On 9.1.2 it is opaque (base64 of bytes that are not text), and
# the token is the secureToken of
# GET /ui/commonJS.action?mainAction=getApplicationGlobalData, asked after
# index.action (before it the answer is 302).
_UI_GLOBAL_DATA = "commonJS.action?mainAction=getApplicationGlobalData"
_UI_SESSION_CLOSED = " The session this login opened was logged out."
_UI_SESSION_LEFT_OPEN = (
    " The session this login opened could not be logged out; it holds the "
    "account's slot until the console times it out, and a login before "
    "then may answer concurrentSessionDetected.")
# Standard base64, padded; no other alphabet, no whitespace, no quoting.
_UI_BASE64_RE = re.compile(r"[A-Za-z0-9+/]*={0,2}")
# Seconds the cleanup logout may take: the failed login's error must not
# wait minutes on a dead connection.
_UI_LOGOUT_TIMEOUT_S = 10
# Deepest nesting (objects and arrays open at once, the document's own
# object included) a JSON text may have and still be read; all three copies
# refuse past it, since Python's parser and install.ps1's scanner would
# otherwise give up at different depths. The measured answer nests 5 deep.
_UI_JSON_MAX_DEPTH = 64
# A whole JSON string, or one bracket: what the depth count steps over.
_UI_JSON_DEPTH_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[\[\]{}]')


def _ui_json_too_deep(text: str) -> bool:
    """True when *text* opens more than _UI_JSON_MAX_DEPTH containers at
    once, counted on the text (brackets inside strings skipped)."""
    depth = 0
    for m in _UI_JSON_DEPTH_RE.finditer(text):
        ch = m.group()
        if ch in "[{":
            depth += 1
            if depth > _UI_JSON_MAX_DEPTH:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def _ui_json_object_token(text, key: str) -> Optional[str]:
    """The non-empty string at *key* of the JSON object *text*, else None
    (nested deeper than _UI_JSON_MAX_DEPTH included). The key matches
    exactly, case included."""
    if not isinstance(text, str) or not text.strip().startswith("{"):
        return None
    if _ui_json_too_deep(text):
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):  # not JSON, or nested past reading
        return None
    token = data.get(key) if isinstance(data, dict) else None
    return token if isinstance(token, str) and token else None


def _ui_csrf_from_cookie(cookie) -> Optional[str]:
    """csrfToken from an OPS_SESSION cookie that is standard padded base64
    of UTF-8 JSON (through 9.1.1), else None (9.1.2: the decoded bytes are
    not text). Nothing of the cookie leaves this function but the token."""
    if not isinstance(cookie, str) or not cookie or len(cookie) % 4:
        return None
    if not _UI_BASE64_RE.fullmatch(cookie):
        return None
    try:
        text = base64.b64decode(cookie).decode("utf-8")
    except ValueError:  # binascii.Error, UnicodeDecodeError
        return None
    return _ui_json_object_token(text, "csrfToken")


def _ui_global_data_token(status, text) -> Optional[str]:
    """secureToken from a getApplicationGlobalData answer: HTTP 200 whose
    body is a JSON object carrying it, else None."""
    if status != 200:
        return None
    return _ui_json_object_token(text, "secureToken")


def _ui_no_token_message(host: str, had_cookie: bool, global_status) -> str:
    """The failure when a login the server accepted yields no token. Names
    what was asked and the status; never a cookie or an answer's text."""
    if not had_cookie:
        return (f"OPS_SESSION cookie not received from /ui/index.action on {host}, "
                f"and {_UI_GLOBAL_DATA} answered HTTP {global_status} without a "
                f"secureToken; check the credentials, the auth source and that "
                f"the account has UI access.")
    return (f"no CSRF token for the /ui/ session on {host}: the OPS_SESSION cookie "
            f"is not base64 JSON carrying csrfToken (the form through 9.1.1), and "
            f"{_UI_GLOBAL_DATA} (the source on 9.1.2) answered HTTP {global_status} "
            f"without a secureToken.")


def _ui_close_note(session, host: str) -> str:
    """Log out the session a failed login opened (a session left open holds
    the account's slot: the next login answers concurrentSessionDetected),
    and say whether that worked. Logout answers 302. Bounded by
    _UI_LOGOUT_TIMEOUT_S; a logout that times out is "not logged out"."""
    try:
        r = session.get(f"https://{host}/ui/login.action",
                        params={"mainAction": "logout"}, allow_redirects=False,
                        timeout=_UI_LOGOUT_TIMEOUT_S)
        done = r.status_code == 302
    except Exception:  # best effort; the login failure is the news
        done = False
    return _UI_SESSION_CLOSED if done else _UI_SESSION_LEFT_OPEN


# ---------------------------------------------------------------------------
# UI session client (dashboards + views delete)
# ---------------------------------------------------------------------------
class UIClient:
    """Minimal UI-session client for dashboard and view delete.

    Authentication flow:
      1. GET /ui/login.action?vcf=1  -- seeds JSESSIONID
      2. POST /ui/login.action (form creds) -- validates credentials
      3. GET /ui/index.action (no redirect) -- completes the session, sets
         OPS_SESSION
      4. the CSRF token: OPS_SESSION's csrfToken where the cookie is base64
         JSON (through 9.1.1), else secureToken from
         GET /ui/commonJS.action?mainAction=getApplicationGlobalData (9.1.2)

    A login the server accepted that then fails, for any reason (Ctrl-C
    included), is logged out before the error goes on.

    See knowledge/context/api-surface/dashboard_delete_api.md for full protocol documentation.
    """

    def __init__(self, host: str, user: str, password: str,
                 auth_source: str = "Local", verify_ssl: bool = True):
        self._host = host
        self._user = user
        self._password = password
        # The source name as the Suite API takes it ("Local" or e.g. "ad");
        # login() maps it to the form's authSourceId.
        self._auth_source = auth_source
        self._verify_ssl = verify_ssl
        self._session: Optional[requests.Session] = None
        self._csrf_token: Optional[str] = None
        self._tid = 1

    def login(self) -> None:
        """The /ui/ login.

        A local source posts the localItem form exactly as before, with no
        lookup. Any other source is resolved by name through the anonymous
        getAuthSources list, in this session, before any credential is
        posted; the form then carries the source's id (the server reads only
        authSourceId; a name there is refused with '?'). Neither the lookup
        nor the POST follows a redirect: a 307/308 would re-send the
        password to the Location. The seed GET does follow one (it carries
        no credential, and the installers have always followed it there);
        install.ps1 does the same. No answer text that could echo the form
        reaches a message. The token comes from the OPS_SESSION cookie when
        it is base64 JSON, else from getApplicationGlobalData; a failure
        after the server answered ok logs the session out and says whether
        the logout answered 302."""
        s = _new_session(self._verify_ssl)
        host = self._host
        url = f"https://{host}/ui/login.action"
        local = _is_local_source(self._auth_source)

        # Step 1: seed JSESSIONID, and resolve a directory source in the
        # same session. Nothing has been sent that carries a credential.
        entry = None
        try:
            # Redirects followed, as install.ps1 does: no credential here.
            s.get(url, params={"vcf": "1"}, allow_redirects=True)
            if not local:
                r = s.get(url, params={"mainAction": "getAuthSources"},
                          allow_redirects=False)
                status = r.status_code
                try:
                    body = r.json() if status == 200 else None
                except ValueError:
                    body = None
                entry, refusal = _ui_auth_source_entry(status, body, self._auth_source, host)
                if refusal:
                    _die(refusal)
                if str(entry.get("id")) == "localItem":
                    # A name that resolves to the local entry is the local
                    # account: the legacy form.
                    entry, local = None, True
        except requests.exceptions.RequestException:
            _die(f"UI login: cannot connect to {host}. No credential was sent.")

        # Step 2: the form; never follow a redirect.
        accepted = False
        try:
            resp = s.post(url, data=_ui_login_form(self._user, self._password, entry),
                          allow_redirects=False)
            if 300 <= resp.status_code < 400:
                _die(f"UI login on {host}: the login POST was redirected (HTTP "
                     f"{resp.status_code}); the redirect was not followed, so the "
                     f"credential went nowhere else. Check the host name and any "
                     f"proxy or load balancer in front of it.")
            raw = (resp.text or "").strip()
            if raw != "ok":
                _die(_ui_refusal_message(host, self._user, entry, local, raw))
            accepted = True
            # Step 3: hit index.action WITHOUT following the 302 redirect.
            # OPS_SESSION cookie is set on the 302 response and cleared if
            # the redirect is followed. A GET with no body: cookies only.
            resp = s.get(
                f"https://{self._host}/ui/index.action",
                allow_redirects=False,
            )
            ops_cookie = resp.cookies.get("OPS_SESSION") or s.cookies.get("OPS_SESSION")
            # Step 4: the token, from the cookie where it is readable
            # (through 9.1.1), else from the session's global data (9.1.2).
            csrf_token = _ui_csrf_from_cookie(ops_cookie)
            global_status = None
            if not csrf_token:
                resp = s.get(f"https://{self._host}/ui/commonJS.action",
                             params={"mainAction": "getApplicationGlobalData"},
                             allow_redirects=False)
                global_status = resp.status_code
                csrf_token = _ui_global_data_token(global_status, resp.text)
        except requests.exceptions.RequestException:
            closed = _ui_close_note(s, host) if accepted else ""
            _die(f"UI login: the connection to {host} failed after the login form "
                 f"was sent or while sending it; the server may have received the "
                 f"credential. Check the host and the network, then retry.{closed}")
        except BaseException:
            # Anything else once the server answered ok (a cookie jar
            # holding OPS_SESSION twice, Ctrl-C on a stalled answer): the
            # session is open and nothing will use it, so close it, then
            # let the exception go on unchanged. A refusal's exit gets here
            # too, with nothing accepted and so nothing to close.
            if accepted:
                _ui_close_note(s, host)
            raise
        if not csrf_token:
            closed = _ui_close_note(s, host)
            _die(_ui_no_token_message(host, bool(ops_cookie), global_status) + closed)

        self._session = s
        self._csrf_token = csrf_token

    def logout(self) -> bool:
        """Log the /ui/ session out and say whether the server confirmed it.

        True: the logout answered 302 (the redirect to the login page, the
        same test the login's own cleanup uses), or there was no session.
        False: any other status, or no answer within _UI_LOGOUT_TIMEOUT_S;
        the session may still be open and hold the account's slot. Never
        raises: it runs on every way out of an uninstall.
        """
        if self._session is None:
            return True
        try:
            r = self._session.get(
                f"https://{self._host}/ui/login.action",
                params={"mainAction": "logout"},
                allow_redirects=False,
                timeout=_UI_LOGOUT_TIMEOUT_S,
            )
            return r.status_code == 302
        except Exception:  # noqa: BLE001
            return False
        finally:
            self._session = None
            self._csrf_token = None

    def list_dashboards(self) -> List[Dict[str, Any]]:
        """Return all dashboards visible to the authenticated user.

        Strict (issue #378): an answer that is not JSON or carries no
        ``dashboards`` list raises :class:`RuntimeError`, never reads as
        empty, because the delete is verified by this listing and an empty
        list read from a broken answer would "prove" every delete."""
        assert self._session and self._csrf_token
        resp = self._session.post(
            f"https://{self._host}/ui/dashboard.action",
            data={
                "mainAction": "getDashboardList",
                "secureToken": self._csrf_token,
                "currentComponentInfo": "TODO",
                "globalDate": json.dumps({"dateRange": "last6Hour"}),
            },
        )
        resp.raise_for_status()
        return _dashboards_from_list_answer(resp)

    def delete_dashboards(self, dashboards: List[Tuple[str, str]]) -> None:
        """Delete dashboards by (uuid, name) tuples.

        HTTP 200 is not a delete: only the owner's ``deleteTab`` deletes,
        and a non-owner's answers 200 and deletes nothing (8.18.7, 9.0.2 and
        9.1.1). The answer's content type decides nothing either (an owner's
        delete that worked answered 200 text/html on 9.0.2), so the body is
        not read. Returns the HTTP status, for the message. Call
        :func:`_delete_dashboards_verified`, which re-lists."""
        assert self._session and self._csrf_token
        tab_ids = [{"tabId": uid, "tabName": name} for uid, name in dashboards]
        resp = self._session.post(
            f"https://{self._host}/ui/dashboard.action",
            data={
                "mainAction": "deleteTab",
                "tabIds": json.dumps(tab_ids),
                "secureToken": self._csrf_token,
                "currentComponentInfo": "TODO",
                "globalDate": json.dumps({"dateRange": "last6Hour"}),
            },
        )
        resp.raise_for_status()
        return resp.status_code

    def _ext_direct_url(self) -> str:
        """Return the Ext.Direct router URL.

        Empirically verified 2026-04-11: /ui/vcops/services/router is the
        correct working URL. The SPA context at
        /vcf-operations/plug/ops/vcops/services/router returns HTTP 400
        because the session JSESSIONID cookie is scoped to /ui, not to the
        /vcf-operations/ path.

        The real fix for the prior "everything returns 500" bug was the
        data shape for deleteView: the old code sent a bare UUID string;
        the correct shape uses viewDefIds with a JSON-stringified [{id,name}]
        array. See knowledge/context/api-surface/dashboard_delete_api.md §2026-04-11 update.
        """
        return f"https://{self._host}/ui/vcops/services/router"

    def list_views(self) -> List[Dict[str, Any]]:
        """List all view definitions via Ext.Direct RPC."""
        assert self._session and self._csrf_token
        tid = self._next_tid()
        resp = self._session.post(
            self._ext_direct_url(),
            json=[{
                "action": "viewServiceController",
                "method": "getGroupedViewDefinitionThumbnails",
                "data": [{"start": 0, "limit": 500}],
                "type": "rpc",
                "tid": tid,
            }],
            headers={"secureToken": self._csrf_token},
        )
        resp.raise_for_status()
        result = resp.json()
        if result[0].get("type") == "exception":
            _die(f"View list failed: {result[0].get('message')}")
        grouped = result[0].get("result") or {}
        views: List[Dict[str, Any]] = []
        # API returns a dict keyed by view type (LIST, IMAGE, etc.),
        # each value is a dict keyed by subject name (HostSystem, etc.),
        # each subject value is a list of view objects.
        if isinstance(grouped, dict):
            for view_type_group in grouped.values():
                if isinstance(view_type_group, dict):
                    for subject_views in view_type_group.values():
                        if isinstance(subject_views, list):
                            views.extend(subject_views)
        return views

    def delete_view(self, view_uuid: str, view_name: str) -> None:
        """Delete a view by UUID + name via Ext.Direct RPC.

        The data shape for deleteView is an array containing one dict whose
        'viewDefIds' value is a JSON-stringified array of {id, name} objects:
            "data": [{"viewDefIds": "[{\"id\":\"...\",\"name\":\"...\"}]"}]
        Both id and name are required. Sending a bare UUID (old shape) causes
        the handler to return type:exception "Internal server error."
        See knowledge/context/api-surface/dashboard_delete_api.md §2026-04-11 update.
        """
        assert self._session and self._csrf_token
        tid = self._next_tid()
        json_payload = json.dumps([{"id": view_uuid, "name": view_name}])
        resp = self._session.post(
            self._ext_direct_url(),
            json=[{
                "action": "viewServiceController",
                "method": "deleteView",
                "data": [{"viewDefIds": json_payload}],
                "type": "rpc",
                "tid": tid,
            }],
            headers={"secureToken": self._csrf_token},
        )
        resp.raise_for_status()
        result = resp.json()
        if result[0].get("type") == "exception":
            raise RuntimeError(f"deleteView {view_uuid!r} failed: {result[0].get('message')}")

    def list_reports(self) -> List[Dict[str, Any]]:
        """List all report definitions via Ext.Direct RPC.

        Uses getReportDefinitionThumbnails. Returns a flat list of report
        dicts, each containing at least 'id' and 'name'. Response structure
        is {"records": [...], "total": N, ...} inside the result field.
        """
        assert self._session and self._csrf_token
        tid = self._next_tid()
        resp = self._session.post(
            self._ext_direct_url(),
            json=[{
                "action": "reportServiceController",
                "method": "getReportDefinitionThumbnails",
                "data": [{
                    "contentFilter": {"isTenant": False},
                    "resourceContext": None,
                    "page": 1,
                    "start": 0,
                    "limit": 500,
                    "sort": [{"property": "creationTime", "direction": "DESC"}],
                }],
                "type": "rpc",
                "tid": tid,
            }],
            headers={"secureToken": self._csrf_token},
        )
        resp.raise_for_status()
        result = resp.json()
        if result[0].get("type") == "exception":
            _die(f"Report list failed: {result[0].get('message')}")
        raw = result[0].get("result") or {}
        # getReportDefinitionThumbnails returns:
        #   {"records": [...], "total": N, "metaData": {...}, "success": true}
        # Walk common shapes in priority order.
        if isinstance(raw, list):
            return raw
        for key in ("records", "data", "items", "reportDefinitions", "reports"):
            if isinstance(raw.get(key), list):
                return raw[key]
        # Fallback: flatten any lists found one level deep
        report_items: List[Dict[str, Any]] = []
        if isinstance(raw, dict):
            for v in raw.values():
                if isinstance(v, list):
                    report_items.extend(v)
        return report_items

    def delete_reports(self, reports: List[Tuple[str, str]]) -> None:
        """Delete report definitions by (uuid, name) tuples via Ext.Direct RPC.

        The data shape for deleteReportDefinitions is a BARE DICT (not an
        array) whose 'reportDefIds' value is a JSON-stringified array of
        {id, name} objects:
            "data": {"reportDefIds": "[{\"id\":\"...\",\"name\":\"...\"}]"}
        This differs from deleteView which wraps data in an array of one dict.
        Success response is {"type":"rpc"} with no "result" key.
        See knowledge/context/api-surface/dashboard_delete_api.md §2026-04-11 update.
        """
        assert self._session and self._csrf_token
        tid = self._next_tid()
        json_payload = json.dumps([{"id": uid, "name": name} for uid, name in reports])
        resp = self._session.post(
            self._ext_direct_url(),
            json=[{
                "action": "reportServiceController",
                "method": "deleteReportDefinitions",
                "data": {"reportDefIds": json_payload},  # BARE DICT, not array
                "type": "rpc",
                "tid": tid,
            }],
            headers={"secureToken": self._csrf_token},
        )
        resp.raise_for_status()
        result = resp.json()
        if result[0].get("type") == "exception":
            raise RuntimeError(
                f"deleteReportDefinitions failed: {result[0].get('message')}"
            )

    def _next_tid(self) -> int:
        tid = self._tid
        self._tid += 1
        return tid


# ---------------------------------------------------------------------------
# Content-zip builders (install mode)
# ---------------------------------------------------------------------------
def _build_sm_zip(supermetrics_dict: dict, marker: str, owner_id: str) -> bytes:
    """Build SM content-zip from a dict keyed by UUID (wire format)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(marker, owner_id)
        z.writestr("supermetrics.json", json.dumps(supermetrics_dict, indent=2))
        z.writestr(
            "configuration.json",
            json.dumps({"superMetrics": len(supermetrics_dict), "type": "ALL"}, indent=2),
        )
    return buf.getvalue()


def _build_views_inner_zip(xml_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("content.xml", xml_text)
    return buf.getvalue()


def _build_dashboard_inner_zip(dashboard_json: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("dashboard/dashboard.json", dashboard_json)
        for lang in ("", "_es", "_fr", "_ja"):
            z.writestr(f"dashboard/resources/resources{lang}.properties", "")
    return buf.getvalue()


def _build_dashboard_zip(views_xml: str, dashboard_json: str,
                         marker: str, owner_id: str, username: str,
                         n_views: int, n_dashboards: int,
                         dashboard_ids: list) -> bytes:
    """Build combined views+dashboard content-zip with correct wire format."""
    config: dict = {"type": "CUSTOM"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as outer:
        outer.writestr(marker, owner_id)

        if views_xml:
            outer.writestr("views.zip", _build_views_inner_zip(views_xml))
            config["views"] = n_views

        if dashboard_json:
            outer.writestr(zipfile.ZipInfo("dashboards/"), b"")
            outer.writestr(zipfile.ZipInfo("dashboardsharings/"), b"")

            patched_json = dashboard_json.replace("PLACEHOLDER_USER_ID", owner_id)
            outer.writestr(
                f"dashboards/{owner_id}",
                _build_dashboard_inner_zip(patched_json),
            )
            outer.writestr(
                f"dashboardsharings/{owner_id}",
                json.dumps([
                    {
                        "groupName": "Everyone",
                        "sourceType": "LOCAL",
                        "dashboards": [{"dashboardId": did} for did in dashboard_ids],
                    }
                ]),
            )
            outer.writestr(
                "usermappings.json",
                json.dumps({
                    "sources": [],
                    "users": [{"userName": username, "userId": owner_id}],
                }, indent=2),
            )
            config["dashboards"] = n_dashboards
            config["dashboardsByOwner"] = [{"owner": owner_id, "count": n_dashboards}]

        outer.writestr("configuration.json", json.dumps(config, indent=2))

    return buf.getvalue()


_VIEW_DEF_RE = re.compile(r"<ViewDef[\s>/]")


def _count_view_defs(views_xml) -> int:
    """How many <ViewDef> elements a rendered views_content.xml carries (the
    VIEW_DEFINITIONS count sent; unbounded, unlike the advisory names)."""
    return len(_VIEW_DEF_RE.findall(views_xml or ""))


def _extract_dashboard_ids(dashboard_json: str) -> list:
    data = json.loads(dashboard_json)
    return [d["id"] for d in (data.get("dashboards") or []) if d.get("id")]


# Bounds for the content names interpolated into the "NOT updated"
# advisory. That string prints twice (inline WARN plus the ATTENTION
# trailer), so a single pathological name or a bundle carrying dozens of
# objects must not fill the operator's screen. Same echo-safe discipline
# as the doctor's _clip, deliberately re-stated rather than imported:
# this template ships standalone inside every bundle zip.
_ADVISORY_NAME_MAX_CHARS = 120
_ADVISORY_NAMES_MAX = 20


def _bounded_names(names) -> list:
    """Coerce, clip and cap content names bound for an advisory line.

    Shared by _extract_dashboard_names and _extract_view_names so both
    halves of the "the existing X was NOT updated: <names>" sentence
    behave alike.

    The str() coercion is load-bearing, not defensive tidying: the
    advisory is built with ", ".join(...) OUTSIDE any try, so a non-string
    name (JSON permits {"name": 123}) raised TypeError and aborted the
    installer AFTER content had already been imported, leaving a partial
    install. A decoration helper must never be able to do that.

    Carries its own try for the same reason. Both current callers are
    already safe (one calls inside its try, the other pre-filters), so
    this is unreachable today, but this is now a SHARED helper: a third
    caller passing a non-iterable, or an element whose __str__ raises,
    would otherwise reintroduce exactly the crash class above.
    """
    out: list = []
    try:
        for name in names:
            if not isinstance(name, str):
                name = str(name)
            if len(name) > _ADVISORY_NAME_MAX_CHARS:
                name = name[:_ADVISORY_NAME_MAX_CHARS] + "..."
            out.append(name)
    except Exception:  # noqa: BLE001
        return []
    if len(out) > _ADVISORY_NAMES_MAX:
        extra = len(out) - _ADVISORY_NAMES_MAX
        out = out[:_ADVISORY_NAMES_MAX] + [f"and {extra} more"]
    return out


def _extract_dashboard_names(dashboard_json: str) -> list:
    """Names of the dashboards in a rendered dashboard.json, best effort.

    Same never-raise contract as _extract_view_names, and deliberately
    the same bare `except Exception` as that sibling rather than a
    narrower tuple. `except (TypeError, ValueError)` was not wide enough:
    json.loads raises RecursionError on deeply nested input, and
    RecursionError subclasses RuntimeError, not ValueError, so it escaped
    to the post-import call site. Every caller of this function runs
    AFTER content has been imported, so an escaping exception leaves a
    partial install; that consequence, not the odds, sets the width.
    """
    try:
        data = json.loads(dashboard_json)
        # json.loads happily returns a list, a string or a number, none
        # of which have .get; that AttributeError is not a ValueError.
        if not isinstance(data, dict):
            return []
        entries = data.get("dashboards") or []
        # Without this, a string value iterates character by character
        # and yields one "?" per character: no exception, but the
        # operator reads "NOT updated: ?, ?, ?, ?".
        if not isinstance(entries, list):
            return []
        names = [
            (d.get("name") or d.get("id") or "?") if isinstance(d, dict) else "?"
            for d in entries
        ]
    except Exception:  # noqa: BLE001
        return []
    return _bounded_names(names)


def _extract_view_names(views_xml) -> list:
    """Titles of the views in a rendered views_content.xml, best effort.

    Parses with xml.etree.ElementTree (stdlib) exactly the way
    vcfcf_packaging/audit.py reads view titles: walk every ViewDef, take
    its <Title> child text, fall back to a name attribute. The renderer
    emits <Title> once per ViewDef and nowhere else, so extraction is 1:1
    with views.

    A real parse buys three things the previous regex did not have: it is
    linear (the regex rescanned to end-of-string from every unclosed
    <Title>), it ignores attributes on <Title> (the pre-DEF-018
    localizationKey form extracted nothing), and it hands back decoded
    text, so a view named "CPU & Memory" prints that way instead of
    "CPU &amp; Memory" beside the unescaped dashboard names.

    Never raises: this is a message-decoration helper on the install
    path, so a malformed document (ParseError), a non-str argument, or
    undecodable text degrades to "no names" rather than failing an
    install that otherwise succeeded.
    """
    names: list = []
    try:
        if not views_xml:
            return []
        root = ET.fromstring(views_xml)
        for viewdef in root.iter("ViewDef"):
            title_el = viewdef.find("Title")
            name = (title_el.text or "").strip() if title_el is not None else ""
            if not name:
                name = (viewdef.get("name") or "").strip()
            if not name:
                name = "unnamed view"
            names.append(name)
    except Exception:  # noqa: BLE001
        return []
    return _bounded_names(names)


def _all_skipped_summaries(result: dict, content_types) -> dict:
    """{contentType: (imported, skipped)} for summaries that imported
    nothing while skipping something.

    A FINISHED import with imported=0/skipped=N left the instance
    unchanged, so it must not be reported as a clean install.
    """
    flagged = {}
    for entry in (result or {}).get("operationSummaries") or []:
        ct = entry.get("contentType") or "?"
        if content_types and ct not in content_types:
            continue
        try:
            imported = int(entry.get("imported") or 0)
            skipped = int(entry.get("skipped") or 0)
        except (TypeError, ValueError):
            continue
        if imported == 0 and skipped > 0:
            flagged[ct] = (imported, skipped)
    return flagged


#: The factory's vcfcf_dashboards.client import-result rule re-stated (this
#: template ships standalone; tests/test_install_import_honesty.py and
#: tests/test_import_shortfall_and_widget_floor.py pin the two together, and
#: install.ps1 carries the same rows and texts). The docstrings below are the
#: factory's.
#: Severity of a counter shortfall for the types not in _STRICT_IMPORT_TYPES.
#: DASHBOARDS is an error: a healthy import result's ``total`` is measured to
#: count the dashboards sent
#: (``investigations/2026-11-13-section-widget-on-8x-and-90.md``). Every other
#: type's shortfall is a loud warning that changes no exit code or item
#: status, because its ``total`` is not verified. The strict types are judged
#: by _STRICT_IMPORT_SHAPES instead. The same table is in install.py
#: ``_SHORTFALL_SEVERITY`` and install.ps1 ``$script:ShortfallSeverity``.
_SHORTFALL_SEVERITY = {
    "DASHBOARDS": "error",
}

#: The types whose import result is judged by _STRICT_IMPORT_SHAPES, against
#: the number of objects the import carried. Every factory import and both
#: installers send ``force=true``.
_STRICT_IMPORT_TYPES = ("REPORT_DEFINITIONS", "SUPER_METRICS", "VIEW_DEFINITIONS")

#: Every import-result shape a _STRICT_IMPORT_TYPES type is judged by, in one
#: place: the first row that matches decides. The counters are the type's
#: summaries summed, compared with *sent*, the number of objects of that type
#: the import carried; the result's ``total`` is not used (for views it is
#: the ``views`` count the zip's configuration.json declares, which the
#: installers wrote as 1 whatever they carried until 2026-12-14). Columns:
#: content type (``*`` any strict type), per-type state (``FINISHED`` also
#: matches an absent or empty state; ``*`` any), imported, skipped, failed
#: (``sent`` equal to the count sent, ``0``, ``>sent``, ``*`` any), verdict
#: (``ok``, ``error``, ``unconfirmed``), tail (``license``: the measured 8.18.7
#: expired-license signature; ``neutral``; empty for no message), evidence.
#: A newly measured healthy shape is one more row above the last, with its
#: fixture in tests/test_install_import_honesty.py. install.py
#: ``_STRICT_IMPORT_SHAPES`` and install.ps1 ``$script:ShortfallShapes`` carry
#: the same rows.
_STRICT_IMPORT_SHAPES = (
    ("*", "FINISHED", "sent", "0", "0", "ok", "",
     "healthy: 9.0.2 and 9.1.1, first import, identical re-import, edited "
     "re-import, one existing plus one new; SM deleted then re-imported "
     "(investigations/2026-12-14-content-import-reimport-envelopes.md)"),
    ("SUPER_METRICS", "FINISHED", "0", "0", "0", "error", "license",
     "8.18.7, every license expired: 1 and 16 sent, nothing counted "
     "(investigations/2026-12-14-devel-8-18-import-shortfall-expired-license.md)"),
    ("VIEW_DEFINITIONS", "FAILED", "0", "sent", "0", "error", "license",
     "8.18.7, every license expired: 1 and 11 sent, all skipped (same note)"),
    ("REPORT_DEFINITIONS", "FAILED", "0", "sent", "0", "error", "license",
     "8.18.7, every license expired: 1 sent, skipped (same note)"),
    ("*", "FINISHED", ">sent", "0", "0", "unconfirmed", "",
     "unmeasured: more imported than sent, nothing skipped or failed"),
    ("*", "*", "*", "*", "*", "error", "neutral",
     "anything else: fewer imported than sent, a skip or a failure under "
     "force=true, or a type state other than FINISHED; no healthy import or "
     "re-import of it is measured"),
)

#: Appended to an error whose shape is a measured 8.18.7 expired-license
#: signature (_STRICT_IMPORT_SHAPES tail ``license``), when the instance could
#: be 8.x. The license is the inferred cause (timing and a 403 on super metric
#: create), not a proven one, and the wording says so.
_EXPIRED_LICENSE_HINT = (
    "On Aria Operations 8.18.7 the same signature came from an instance "
    "whose license had expired (inferred, not proven); check its license "
    "under Administration > Management > Licensing."
)

#: Appended to any other error for a strict type.
_NEUTRAL_IMPORT_TAIL = (
    "Check on the instance which objects exist, and report it with the "
    "import envelope."
)

#: The per-type ``state`` text shown in a message: a plain word, else a
#: placeholder.
_STATE_WORD_RE = re.compile(r"[A-Za-z_]{1,40}")


def _whole(value):
    """A JSON counter as an int: an int (not bool) or a string of ASCII
    digits; ``None`` (absent) is 0; anything else is not a count (returns
    the sentinel ``False``). install.py and install.ps1 apply the same rule."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value if value >= 0 else False
    if isinstance(value, str) and value and all("0" <= c <= "9" for c in value):
        return int(value)
    return False


def _state_key(state) -> str:
    """A per-type state as the shape table reads it: an absent, empty or
    non-string state says nothing, so it reads as FINISHED."""
    return state if isinstance(state, str) and state else "FINISHED"


def _shape_counter_matches(pattern: str, value: int, sent: int) -> bool:
    if pattern == "*":
        return True
    if pattern == "sent":
        return value == sent
    if pattern == ">sent":
        return value > sent
    return value == int(pattern)


def _strict_import_shape(content_type: str, state, counts) -> tuple:
    """``(verdict, tail)`` from the first _STRICT_IMPORT_SHAPES row matching
    a strict type's result. *counts* is ``(sent, imported, skipped,
    failed)``, whole numbers."""
    sent, imported, skipped, failed = counts
    key = _state_key(state)
    for ct, st, imp, skp, fld, verdict, tail, _evidence in _STRICT_IMPORT_SHAPES:
        if ct not in ("*", content_type):
            continue
        if st != "*" and st != key:
            continue
        if (_shape_counter_matches(imp, imported, sent)
                and _shape_counter_matches(skp, skipped, sent)
                and _shape_counter_matches(fld, failed, sent)):
            return verdict, tail
    return "error", "neutral"  # unreachable: the last row matches everything


def _tail_text(tail: str, license_hint: bool) -> str:
    """The sentence after a strict-type error. The license hint only for its
    measured signature, and only when the instance could be 8.x."""
    if tail == "license" and license_hint:
        return " " + _EXPIRED_LICENSE_HINT
    return " " + _NEUTRAL_IMPORT_TAIL


def _strict_counts(entries):
    """``(state_entry, total, imported, skipped, failed)`` summed over one
    strict type's summaries; *state_entry* is the first summary whose state
    is not FINISHED (else the first). ``None`` when a counter is not a whole
    number; *total* is None when a summary has none."""
    state_entry = next((e for e in entries if _state_key(e.get("state")) != "FINISHED"),
                       entries[0])
    sums = [0, 0, 0, 0]
    has_total = True
    for e in entries:
        counts = [_whole(e.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            return None
        if e.get("total") is None:
            has_total = False
        sums = [a + b for a, b in zip(sums, counts)]
    return (state_entry, sums[0] if has_total else None, sums[1], sums[2], sums[3])


def _strict_import_verdict(content_type: str, entries, sent: int,
                          license_hint: bool = True) -> tuple:
    """``(verdict, message)`` for a strict type's summaries (non-empty) and
    the number of its objects the import carried: ``ok`` (empty message),
    ``error``, ``unconfirmed``, or ``unreadable`` (a counter that is not a
    whole number). The one rule: _STRICT_IMPORT_SHAPES."""
    ct = content_type
    agg = _strict_counts(entries)
    if agg is None:
        state = next((e.get("state") for e in entries
                      if _state_key(e.get("state")) != "FINISHED"), None)
        if state is not None:
            return ("error", _import_state_message(ct, state, {}, tail=" " + _NEUTRAL_IMPORT_TAIL))
        return ("unreadable", _import_uninterpretable_message(ct))
    state_entry, total, imported, skipped, failed = agg
    state = state_entry.get("state")
    verdict, tail = _strict_import_shape(ct, state, (sent, imported, skipped, failed))
    if verdict == "ok":
        return ("ok", "")
    if verdict == "unconfirmed":
        return ("unconfirmed",
                f"{ct}: not confirmed imported: the import result says "
                f"imported={imported} for the {sent} sent, none skipped or "
                f"failed; more imported than sent is not a measured shape. "
                f"Check on the instance which of them exist.")
    text = _tail_text(tail, license_hint)
    if _state_key(state) != "FINISHED":
        return ("error", _import_state_message(ct, state, state_entry, tail=text))
    return ("error", _import_not_imported_message(ct, sent, (total, imported, skipped, failed),
                                                 tail=text))


def _import_count_findings(result: dict, content_types=None, license_hint: bool = True,
                          sent=None) -> list:
    """``[(severity, contentType, message), ...]`` for a content import result.

    Only a FINISHED task is checked (a FAILED one reports its own failure).
    A _STRICT_IMPORT_TYPES type is judged by :func:`_strict_import_verdict`
    against ``sent[type]``, the number of its objects the import carried (an
    ``error`` is a finding; counters that are not whole numbers are a
    warning). Without a count in *sent*, its summed ``total`` stands in (the
    factory's sync builders write the true count there), and a type with no
    total is not judged here. For the other types:

    - a per-type ``state`` that is a non-empty string other than
      ``FINISHED``: an error, whatever the counters say.
    - a counter that is not a whole number (with a total): a warning that
      the envelope cannot be read.
    - ``imported + skipped + failed < total``: objects the importer neither
      imported, skipped nor failed. On 8.18.7 and 9.0.2 a dashboard with a
      widget type the build does not know aborts the whole dashboards batch,
      and the task still reports FINISHED with ``imported=0 skipped=0
      failed=0`` and no message. Severity from ``_SHORTFALL_SEVERITY``
      (default warning).

    *license_hint* False (the instance is known not to be 8.x) keeps the
    8.18.7 expired-license hint off every message.

    The one definition of the check: every factory reader of a content
    import result calls it; the installer templates carry a pinned copy.
    Sorted by content type.
    """
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        return []
    wanted = tuple(content_types) if content_types else None
    sent = sent or {}
    found: dict = {}
    strict: dict = {}
    for s in result.get("operationSummaries") or []:
        if not isinstance(s, dict):
            continue
        ct = s.get("contentType") or "?"
        if not isinstance(ct, str):
            ct = "?"
        if wanted is not None and ct not in wanted:
            continue
        if ct in _STRICT_IMPORT_TYPES:
            strict.setdefault(ct, []).append(s)
            continue
        state = s.get("state")
        if isinstance(state, str) and state and state != "FINISHED":
            found[ct] = ("error", _import_state_message(ct, state, s))
            continue
        if s.get("total") is None:
            continue
        counts = [_whole(s.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            found[ct] = ("warning", _import_uninterpretable_message(ct))
            continue
        total, imported, skipped, failed = counts
        if imported + skipped + failed < total:
            severity = _SHORTFALL_SEVERITY.get(ct, "warning")
            found[ct] = (severity, _import_shortfall_message(ct, tuple(counts)))
    for ct, entries in strict.items():
        n = sent.get(ct)
        if n is None:
            agg = _strict_counts(entries)
            if agg is not None and agg[1] is None:
                if _state_key(agg[0].get("state")) == "FINISHED":
                    continue
                n = agg[2]
            elif agg is not None:
                n = agg[1]
            else:
                n = 0
        verdict, msg = _strict_import_verdict(ct, entries, n, license_hint)
        if verdict == "error":
            found[ct] = ("error", msg)
        elif verdict == "unreadable":
            found[ct] = ("warning", msg)
    return [(sev, ct, msg) for ct, (sev, msg) in sorted(found.items())]


def _state_word(state) -> str:
    """A per-type state as printed: a plain word, else a placeholder (the
    server's text is never echoed beyond a short identifier)."""
    if isinstance(state, str) and _STATE_WORD_RE.fullmatch(state):
        return state
    return "an unrecognised value"


def _import_state_message(content_type: str, state, summary: dict, tail=None) -> str:
    """The text for a per-type state other than FINISHED under a FINISHED
    task. *tail* None: the per-type default. The installer templates carry
    the same text (pinned by a test)."""
    counts = [_whole(summary.get(k)) for k in ("total", "imported", "skipped", "failed")]
    shown = ""
    if summary.get("total") is not None and not any(c is False for c in counts):
        total, imported, skipped, failed = counts
        shown = (f" (imported={imported} skipped={skipped} failed={failed} "
                 f"of total {total})")
    head = (f"{content_type}: the import result gives this content type the "
            f"state {_state_word(state)}, not FINISHED{shown}, while the task "
            f"reported FINISHED.")
    if tail is not None:
        return head + tail
    if content_type == "DASHBOARDS":
        return head + " Check which dashboards exist on the instance."
    return head + " " + _NEUTRAL_IMPORT_TAIL


def _import_not_imported_message(content_type: str, sent: int, counts,
                                tail: str = " " + _NEUTRAL_IMPORT_TAIL) -> str:
    """The text for a strict type whose result is not the healthy shape:
    fewer imported than sent, or a skip or a failure. *counts* is ``(total,
    imported, skipped, failed)``; *total* (None when absent) is shown only
    when it differs from *sent*. Same text in the installer templates."""
    total, imported, skipped, failed = counts
    note = "" if total is None or total == sent else f"; the result's total says {total}"
    return (
        f"{content_type}: the import imported {imported} of the {sent} sent "
        f"(skipped={skipped} failed={failed}{note}), and the task still "
        f"reported FINISHED. Under force=true, which this import sent, no "
        f"measured healthy import or re-import left an object of this type "
        f"skipped, failed or not imported." + tail
    )


def _import_type_verdict(result: dict, content_type: str, sent: int,
                        license_hint: bool = True) -> tuple:
    """``(verdict, imported, message)`` for one content type of an import:
    whether to say it imported. *sent* is how many objects of that type the
    import carried.

    - ``("ok", imported, "")``: strict types, _STRICT_IMPORT_SHAPES says
      ``ok`` (state FINISHED, nothing skipped or failed, ``imported`` equal
      to *sent*); other types, whole-number counters and ``imported`` equal
      to ``total`` (with no ``total``, to *sent*), never for ``total`` 0
      with objects sent.
    - ``("error", None, message)``: the task did not finish, or the type's
      result is an error (strict: the table; others:
      :func:`_import_count_findings`).
    - ``("unconfirmed", None, message)``: the result does not say (no
      summary for the type, a counter that is not a whole number, a shape
      the table calls ``unconfirmed``, or, for a non-strict type,
      ``imported`` other than ``total``). Never "ok" and never an error.

    Never "ok" from *sent* alone. The installer templates carry a pinned copy.
    """
    ct = content_type
    if not isinstance(result, dict) or result.get("state") != "FINISHED":
        state = result.get("state") if isinstance(result, dict) else None
        return ("error", None,
                f"{ct}: the import task finished with the state "
                f"{_state_word(state)}, not FINISHED.")
    entries = [s for s in result.get("operationSummaries") or []
               if isinstance(s, dict) and s.get("contentType") == ct]
    check = " Check on the instance which of them exist."
    if not entries:
        return ("unconfirmed", None,
                f"{ct}: not confirmed imported: the import result has no {ct} "
                f"summary, so it does not say whether the {sent} sent were "
                f"imported." + check)
    if ct in _STRICT_IMPORT_TYPES:
        verdict, msg = _strict_import_verdict(ct, entries, sent, license_hint)
        if verdict == "ok":
            return ("ok", sent, "")
        if verdict == "unreadable":
            return ("unconfirmed", None,
                    f"{ct}: not confirmed imported: the import result's {ct} "
                    f"counters are not all whole numbers." + check)
        return (verdict, None, msg)
    for sev, _ct, msg in _import_count_findings(result, (ct,), license_hint):
        if sev == "error":
            return ("error", None, msg)
    sums = [0, 0, 0, 0]  # total, imported, skipped, failed
    has_total = True
    for s in entries:
        counts = [_whole(s.get(k)) for k in ("total", "imported", "skipped", "failed")]
        if any(c is False for c in counts):
            return ("unconfirmed", None,
                    f"{ct}: not confirmed imported: the import result's {ct} "
                    f"counters are not all whole numbers." + check)
        if s.get("total") is None:
            has_total = False
        sums = [a + b for a, b in zip(sums, counts)]
    total, imported, skipped, failed = sums
    if not has_total:
        if imported == sent:
            return ("ok", imported, "")
        return ("unconfirmed", None,
                f"{ct}: not confirmed imported: the import result has no total "
                f"for {ct} and says imported={imported} of the {sent} sent." + check)
    if imported == total and not (total == 0 and sent > 0):
        return ("ok", imported, "")
    return ("unconfirmed", None,
            f"{ct}: not confirmed imported: the import result says "
            f"imported={imported} of total {total} for the {sent} sent." + check)


#: Prefix of a not-confirmed import in ctx["advisories"] (no exit-code change).
_UNCONFIRMED_PREFIX = "NOT CONFIRMED: "


def _record_unconfirmed(ctx: Dict, message: str) -> None:
    """A type the import result does not confirm: a WARN, and a line in the
    attention list (it is neither OK nor an error). The verdict is carried
    on its own in ctx["unconfirmed"], shared by every bundle of a run: the
    attention line is re-worded on its way to the summary (the bundle name
    is put in front), so the summary must not read it back out of the text."""
    _warn(_UNCONFIRMED_PREFIX + message)
    ctx.setdefault("advisories", []).append(_UNCONFIRMED_PREFIX + message)
    ctx.setdefault("unconfirmed", []).append(message)


def _record_verdict(ctx: Dict, verdict: tuple, ok_text: str) -> bool:
    """Report one type's verdict: OK, an error (exit 2, like a shortfall),
    or NOT CONFIRMED (attention list). True when it was OK."""
    kind, imported, message = verdict
    if kind == "ok":
        _ok(ok_text.format(n=imported))
        return True
    if kind == "error":
        print(f"  ERROR  {_SHORTFALL_PREFIX}{message}")
        ctx["warnings"].append(_SHORTFALL_PREFIX + message)
        return False
    _record_unconfirmed(ctx, message)
    return False


def _import_shortfall_message(content_type: str, counts, tail=None) -> str:
    """Same text as vcfcf_dashboards.client.import_shortfall_message."""
    total, imported, skipped, failed = counts
    missing = total - imported - skipped - failed
    head = (
        f"{content_type}: the import accounted for {total - missing} of "
        f"{total} (imported={imported} skipped={skipped} failed={failed}); "
        f"{missing} were neither imported, skipped nor failed, and the task "
        f"still reported FINISHED."
    )
    if tail is not None:
        return head + tail
    if content_type == "DASHBOARDS":
        return head + (
            " The likely cause is a widget type this instance's version "
            "cannot import (for example Section, measured failing on 8.18.7 "
            "and 9.0.2): one such dashboard makes the importer discard every "
            "dashboard in the same import, and view-bridge.log shows "
            "'restoreData failed to import Dashboards'. Check which dashboards "
            "exist on the instance."
        )
    return head + (
        f" What total counts for {content_type} has not been verified (no "
        f"healthy {content_type} import result with a total is recorded), so "
        f"this is a warning, not a failure. Check on the instance which "
        f"objects exist, and report it with the import envelope."
    )


def _import_uninterpretable_message(content_type: str) -> str:
    """Same text as vcfcf_dashboards.client.import_uninterpretable_message."""
    return (
        f"{content_type}: the import result carries a total but its counters "
        f"are not all whole numbers, so whether everything imported cannot be "
        f"told from it. Check on the instance which objects exist, and report "
        f"it with the import envelope."
    )


#: Prefix of an error-severity shortfall in ctx["warnings"]; the run summary
#: keys on it to end on "not imported" instead of "refresh after 5 minutes".
_SHORTFALL_PREFIX = "IMPORT SHORTFALL: "


_FINDING_STATE_RE = re.compile(r"the state ([A-Za-z_]{1,40}|an unrecognised value), not FINISHED")


def _lost_import_reason(ct: str, finding: str) -> str:
    """Why a type was not imported, from what was found (its message after
    "<CT>: "): a shortfall, fewer imported, a per-type state, or the task's
    state."""
    m = _FINDING_STATE_RE.search(finding)
    word = m.group(1) if m else "an unrecognised value"
    if finding.startswith("the import accounted for "):
        if ct == "DASHBOARDS":
            return ("the import accounted for fewer dashboards than it carried, "
                    "most likely because one of them uses a widget type this VCF "
                    "Operations version cannot import")
        return ("the import result accounted for fewer of them than it carried, "
                "although the task reported FINISHED")
    if finding.startswith("the import imported "):
        return ("the import result shows fewer imported than it carried (the "
                "rest skipped or failed), although the task reported FINISHED")
    if finding.startswith("the import result gives this content type the state "):
        return (f"the import result gives them the state {word}, although the "
                f"task reported FINISHED")
    if finding.startswith("the import task finished with the state "):
        return f"the import task finished with the state {word}"
    return "the import result does not show them imported"


def _lost_import_lines(lost) -> list:
    """The closing lines of a run with error-severity findings: one per
    content type, saying it was not imported and what was found."""
    lines = []
    for w in lost:
        ct, _sep, finding = w[len(_SHORTFALL_PREFIX):].partition(": ")
        why = (_lost_import_reason(ct, finding) + " (see IMPORT SHORTFALL above). "
               "Waiting or refreshing will not bring them back.")
        lines.append(f"ERROR: {ct} were not imported: {why}")
    if lines:
        lines.insert(0, "")
    return lines


def _record_import_shortfalls(ctx: Dict, result: dict, sent=None) -> list:
    """Print every finding. Errors print as ERROR and go to ctx["warnings"]
    (exit 2); warnings print as WARN and change nothing. *sent* is
    ``{contentType: objects this installer put in the zip}`` for the strict
    types. Returns the content types with an error."""
    errors = []
    for sev, ct, msg in _import_count_findings(result, None, ctx.get("license_hint", True), sent):
        if sev == "error":
            print(f"  ERROR  {_SHORTFALL_PREFIX}{msg}")
            ctx["warnings"].append(_SHORTFALL_PREFIX + msg)
            errors.append(ct)
        else:
            _warn(_SHORTFALL_PREFIX + msg)
    return errors


# Widget-type floors and the sentence for what a dashboard carrying one costs:
# the factory's vcfcf_core.dashboards.widget_versions (WIDGET_TYPE_MIN_OPS_VERSION
# entries with a floor, WIDGET_TYPE_REFUSE_BELOW_OPS_VERSION,
# IMPORT_LOSS_SENTENCE), re-stated; a parity test pins them. Refused below
# the measured-failing version, warned on between it and the proven floor.
_WIDGET_TYPE_FLOORS = {"Section": (9, 1, 1)}
_WIDGET_TYPE_REFUSE_BELOW = {"Section": (9, 1, 0)}
_IMPORT_LOSS_SENTENCE = (
    "the importer then aborts on that dashboard: a content import (sync, "
    "bundle install) loses EVERY dashboard in the same import (measured with "
    "one owner, which every factory import has), a pak install every "
    "dashboard in the same content/dashboards directory, and the task still "
    "reports FINISHED with nothing failed"
)
_VERSION_UNREADABLE_NOTE = (
    "could not read the instance version (GET /api/versions/current), "
    "so the widget-type floors were not checked before import; a "
    "dashboard with a widget type this build cannot import loses every "
    "dashboard in the import, which the import result check reports."
)
#: Same pattern as widget_versions.RELEASE_NAME_VERSION_RE.
_RELEASE_NAME_VERSION_RE = re.compile(
    r"Operations[ \t\r\n]+([0-9]+(?:\.[0-9]+)+)(?=[ \t\r\n]|\Z)"
)


def _version_tuple(value) -> tuple:
    parts = [int(p) for p in (value if isinstance(value, tuple) else str(value).split("."))]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _format_version(v) -> str:
    parts = list(v) + [0] * (3 - len(v))
    return ".".join(str(p) for p in parts)


def _parse_release_name(release_name):
    """Same rule as widget_versions.parse_release_name. Never raises."""
    if not isinstance(release_name, str):
        return None
    m = _RELEASE_NAME_VERSION_RE.search(release_name)
    return _version_tuple(m.group(1)) if m else None


def _dashboard_widget_pairs(dashboard_json: str) -> list:
    """[(name, [(widget id, type), ...])] from a rendered dashboard.json.
    Never raises (an unreadable file yields [])."""
    try:
        data = json.loads(dashboard_json)
        out = []
        for d in (data.get("dashboards") or []) if isinstance(data, dict) else []:
            if not isinstance(d, dict):
                continue
            widgets = [
                (str(w.get("id") or "?"), str(w.get("type") or ""))
                for w in (d.get("widgets") or []) if isinstance(w, dict)
            ]
            out.append((str(d.get("name") or d.get("id") or "?"), widgets))
        return out
    except Exception:  # noqa: BLE001
        return []


def _import_check(dashboards, instance_version):
    """Same rule and texts as widget_versions.import_check: (refusal, warning)."""
    have = _version_tuple(instance_version)
    refused, unverified = [], []
    refused_types, unverified_types = {}, {}
    for name, widgets in dashboards:
        bad, unsure = [], []
        for local_id, wtype in widgets:
            floor = _WIDGET_TYPE_FLOORS.get(wtype)
            if floor is None or have >= _version_tuple(floor):
                continue
            floor = _version_tuple(floor)
            below = _WIDGET_TYPE_REFUSE_BELOW.get(wtype)
            if below is not None and have < _version_tuple(below):
                refused_types[wtype] = (_version_tuple(below), floor)
                bad.append(f"{local_id} ({wtype})")
            else:
                unverified_types[wtype] = (_version_tuple(below) if below else floor, floor)
                unsure.append(f"{local_id} ({wtype})")
        if bad:
            refused.append(f"'{name}' (widget(s) {', '.join(bad)})")
        if unsure:
            unverified.append(f"'{name}' (widget(s) {', '.join(unsure)})")
    have_s = _format_version(have)
    if refused:
        why = ", ".join(
            f"{t} is measured not to import below {_format_version(b)} and "
            f"proven to import from {_format_version(f)}"
            for t, (b, f) in sorted(refused_types.items())
        )
        top = max(f for _b, f in refused_types.values())
        return (
            f"refused before import: this instance is VCF Operations {have_s}; "
            f"{why}. Dashboards carrying it: {'; '.join(refused)}. On this "
            f"build {_IMPORT_LOSS_SENTENCE}, so the import was not sent. Remove "
            f"those widgets or install on VCF Operations "
            f"{_format_version(top)} or later (issue #199).",
            None,
        )
    if unverified:
        why = ", ".join(
            f"{t} is proven to import from {_format_version(f)} and measured "
            f"not to import below {_format_version(b)}"
            for t, (b, f) in sorted(unverified_types.items())
        )
        return (
            None,
            f"this instance is VCF Operations {have_s}, which is unverified: "
            f"{why}. Dashboards carrying it: {'; '.join(unverified)}. Importing "
            f"anyway; if this build cannot import it, {_IMPORT_LOSS_SENTENCE}, "
            f"and the import result check reports the loss (issue #199).",
        )
    return None, None


def _preflight_widget_floors(client, bundles: List[Dict]) -> None:
    """Refuse the install, before anything is imported, when the instance's
    version is measured not to import a widget type a selected bundle's
    dashboards use. An unmeasured or unreadable version is a WARN: the
    import goes ahead and the shortfall check reports a loss."""
    pairs = []
    for bundle in bundles:
        content = (bundle.get("manifest") or {}).get("content") or {}
        entry = content.get("dashboards")
        if not isinstance(entry, dict) or not entry.get("file"):
            continue
        try:
            text = (Path(bundle["dir"]) / entry["file"]).read_text(encoding="utf-8")
        except OSError:
            continue
        pairs.extend(_dashboard_widget_pairs(text))
    if not any(_WIDGET_TYPE_FLOORS.get(t) for _n, ws in pairs for _i, t in ws):
        return
    version = client.get_ops_version()
    if version is None:
        _warn(_VERSION_UNREADABLE_NOTE)
        return
    refusal, warning = _import_check(pairs, version)
    if refusal:
        _die(refusal)
    if warning:
        _warn(warning)


# ---------------------------------------------------------------------------
# Report feature floors (issue #369)
#
# An element the report renderer emits only when the YAML sets it, and that
# an older product's report schema refuses: CoverPage <FontColor> is refused
# on an older build (the template is silently not created). Which builds is
# bundle.json's to say, not this file's. The bundle's XML is rendered with no target, so the installer applies the
# rule live sync applies, by the instance's version: a report whose
# feature_fallback says omit ships without the element below the floor (or
# when the version cannot be read), saying so; a report without it is
# refused, before anything is imported, on a build measured to refuse it, and
# warned on and imported on an unmeasured one. The floor data (floor build,
# refused builds, element) comes from bundle.json (the builder writes it from
# vcfcf_core.reports.loader.REPORT_FEATURE_MEASURED), so no version number is
# restated here. The rule and texts are vcfcf_core.reports.loader's
# feature_fallback_variant and feature_import_check, deliberately re-stated:
# this template ships standalone. tests/test_install_report_feature_floors.py
# pins them together, and install.ps1 to this file.
# ---------------------------------------------------------------------------
_FEATURE_OMITTED_PREFIX = "FEATURE OMITTED: "


def _rf_floor_sentence(info: Dict[str, Any]) -> str:
    """Same text as loader._feature_floor_sentence, from a feature_floors entry."""
    refused = ", ".join(_format_version(_version_tuple(r)) for r in info.get("refused") or [])
    return (f"{_format_version(_version_tuple(info['floor']))}, the first VCF Operations "
            f"build proven to import it" + (f" (refused on {refused})" if refused else ""))


def _rf_refused_on(info: Dict[str, Any], version) -> bool:
    """Same rule as loader.feature_refused_on: at or below the highest
    refused build, first three components (8.18.7.24000 is 8.18.7)."""
    refused = info.get("refused") or []
    if not refused:
        return False
    t = tuple(list(_version_tuple(version)) + [0, 0])[:3]
    return t <= max(tuple(list(_version_tuple(r)) + [0, 0])[:3] for r in refused)


def _rf_strip(reports_xml: str, report_id: str, wire_path: str) -> Tuple[str, int]:
    """``(xml, n)``: *reports_xml* with every ``wire_path`` element (for
    example ``ContentFormatting/FontColor``) removed from the ReportDef whose
    id is *report_id*, and a parent left empty by that removed too (the
    renderer emits no empty ContentFormatting, so the result is what the
    factory renders without the feature). ``n``: elements removed (0 when
    the ReportDef is not found). Text outside that ReportDef is unchanged."""
    parts = [p for p in str(wire_path or "").split("/") if p]
    if not parts or not report_id:
        return reports_xml, 0
    elem = re.escape(parts[-1])
    m = re.search(r'<ReportDef id="' + re.escape(str(report_id)) + r'"[^>]*>.*?</ReportDef>',
                  reports_xml, re.S)
    if not m:
        return reports_xml, 0
    span, n = re.subn(r"<%s(?:\s[^>]*)?(?:/>|>.*?</%s>)" % (elem, elem), "", m.group(0), flags=re.S)
    if n and len(parts) > 1:
        parent = re.escape(parts[-2])
        span = re.sub(r"<%s(?:\s[^>]*)?>\s*</%s>" % (parent, parent), "", span)
    return reports_xml[:m.start()] + span + reports_xml[m.end():], n


def _report_feature_plan(entry: Dict[str, Any], reports_xml: str, version):
    """``(xml, notes, refusal, warning)`` for importing a bundle's reports
    into an instance at *version* (a tuple; None when unreadable).

    ``xml``: the reports XML, each report whose ``feature_fallback`` omits a
    feature this instance is below the floor of (or whose version is
    unreadable) without that element. ``notes``: one ``FEATURE OMITTED``
    line per omission. ``refusal``: a kept feature on a build measured to
    refuse it; the caller must import nothing. ``warning``: a kept feature on
    an unmeasured build or an unreadable version; the import goes ahead.
    Nothing changes, and all but ``xml`` are empty, when no report sets a
    floored feature."""
    floors = entry.get("feature_floors") or {}
    items = [i for i in (entry.get("items") or []) if isinstance(i, dict)]
    if not any(i.get("features") for i in items):
        return reports_xml, [], None, None
    notes: List[str] = []
    kept: List[Tuple[str, int, str]] = []
    for item in items:
        name = str(item.get("name") or item.get("uuid") or "?")
        feats = item.get("features") or {}
        item_kept: List[Tuple[int, str]] = []
        for feature in sorted(feats):
            info = feats[feature] or {}
            sections = [int(i) for i in (info.get("sections") or [])]
            floor = floors.get(feature)
            reason = None
            if info.get("fallback") == "omit" and floor:
                if version is None:
                    reason = (f"the target version could not be read, and {feature} needs "
                              f"VCF Operations {_rf_floor_sentence(floor)}")
                elif _version_tuple(version) < _version_tuple(floor["floor"]):
                    reason = (f"the target is VCF Operations "
                              f"{_format_version(_version_tuple(version))}, below "
                              f"{_rf_floor_sentence(floor)}")
            if reason is not None:
                stripped, n = _rf_strip(reports_xml, str(item.get("uuid") or ""),
                                        floor.get("wire_path") or "")
                if n and n == len(sections):
                    reports_xml = stripped
                    notes.append(
                        f"{_FEATURE_OMITTED_PREFIX}report {name!r}: {feature} ({floor['wire']}, "
                        f"{len(sections)} section(s)) left out (feature_fallback: {feature}: "
                        f"omit): {reason}.")
                    continue
                # The element was not where bundle.json says: keep the XML
                # as it is and let the check below judge what ships.
            item_kept.extend((i, feature) for i in sections)
        kept.extend((name, i, f) for i, f in sorted(item_kept))
    if not kept:
        return reports_xml, notes, None, None
    if version is None:
        names = sorted({n for n, _i, _f in kept})
        return reports_xml, notes, None, (
            f"could not read the instance version (GET /api/versions/current), so the report "
            f"feature floors were not checked: {', '.join(repr(n) for n in names)} carry a "
            f"feature an older build refuses; a refused report template is dropped from the "
            f"import, which the import result check reports.")
    refused, unmeasured = [], []
    for name, i, f in kept:
        floor = floors.get(f)
        if not floor or _version_tuple(version) >= _version_tuple(floor["floor"]):
            continue
        where = f"report {name!r} sections[{i}] {f} ({floor['wire']})"
        (refused if _rf_refused_on(floor, version) else unmeasured).append((where, f))
    have = _format_version(_version_tuple(version))
    if refused:
        feats = sorted({f for _w, f in refused})
        top = max((_version_tuple(floors[f]["floor"]) for f in feats))
        return reports_xml, notes, (
            f"this instance is VCF Operations {have}, which refuses "
            + "; ".join(w for w, _f in refused)
            + f": floor {'; '.join(f + ' ' + _rf_floor_sentence(floors[f]) for f in feats)}. "
            f"A pak install loses each such template; a content import sends every report in "
            f"one content.xml, which the schema check may refuse whole (unmeasured). Nothing "
            f"was imported. Install on VCF Operations {_format_version(top)} or later, or ask "
            f"the bundle's author for a build whose report sets feature_fallback: "
            f"{{{feats[0]}: omit}} (issue #369)."
        ), None
    if unmeasured:
        return reports_xml, notes, None, (
            f"this instance is VCF Operations {have}, below the floor of "
            + "; ".join(w for w, _f in unmeasured)
            + "; whether this build imports it is unmeasured. Importing anyway; if it does "
            "not, the import result check reports the loss.")
    return reports_xml, notes, None, None


def _bundle_reports_entry(bundle: Dict) -> Optional[Dict[str, Any]]:
    content = (bundle.get("manifest") or {}).get("content") or {}
    entry = content.get("reports")
    return entry if isinstance(entry, dict) and entry.get("file") else None


def _preflight_report_features(client, bundles: List[Dict]):
    """Before anything is imported: refuse the install when a selected
    bundle's report keeps a feature this instance's version is measured to
    refuse (issue #369), and warn on an unmeasured or unreadable version.
    Returns ``(read, version)``: ``read`` is False when no report sets a
    floored feature (no version request is made)."""
    plans = []
    for bundle in bundles:
        entry = _bundle_reports_entry(bundle)
        if not entry or not any(isinstance(i, dict) and i.get("features")
                                for i in entry.get("items") or []):
            continue
        try:
            xml = (Path(bundle["dir"]) / entry["file"]).read_text(encoding="utf-8")
        except OSError:
            continue
        plans.append((entry, xml))
    if not plans:
        return False, None
    version = client.get_ops_version()
    warnings: List[str] = []
    for entry, xml in plans:
        _xml, _notes, refusal, warning = _report_feature_plan(entry, xml, version)
        if refusal:
            _die("refused before import: " + refusal)
        if warning and warning not in warnings:
            warnings.append(warning)
    for w in warnings:
        _warn(w)
    return True, version


# ---------------------------------------------------------------------------
# Expired-license preflight (8.x)
#
# Measured on Aria Operations 8.18.7 (2026-12-14): after its only license
# expired, the instance dropped every super metric, view and report
# definition from a content import while the task reported FINISHED. That
# the license is the cause is inferred (timing, and a 403 on super metric
# create for every administrator), not proven. The factory's
# vcfcf_dashboards.client expired_license_check, format_epoch_ms and
# license_refusal_message, re-stated (parity test). Only a clear "every
# license expired" refuses; a 404 (9.x) or any other answer skips the check.
# The import result check is what guarantees an honest report.
# ---------------------------------------------------------------------------
_MAX_EPOCH_MS = 253402300799999
#: Manifest key -> what the refusal calls it, in the order it lists them.
_LICENSE_GATED_KEYS = (("supermetrics", "super metrics"), ("views", "views"),
                       ("reports", "report definitions"))


def _expired_license_check(status, body, now_ms):
    """Same rule as vcfcf_dashboards.client.expired_license_check:
    (count, latest expiry ms or None) when every license has expired, else
    None. An entry with no status text needs the server's time (*now_ms*,
    from the response Date header); without it that entry is unclear and
    the check is skipped. Never reads the license key."""
    if status != 200 or not isinstance(body, dict):
        return None
    lic = body.get("solutionLicenses")
    if not isinstance(lic, list) or not lic:
        return None
    latest = None
    for entry in lic:
        if not isinstance(entry, dict):
            return None
        statuses = entry.get("statuses")
        texts = [t for t in statuses if isinstance(t, str)] if isinstance(statuses, list) else []
        date = entry.get("expirationDate")
        date_ok = (isinstance(date, int) and not isinstance(date, bool)
                   and 0 < date < _MAX_EPOCH_MS)
        if texts:
            expired = any("expired" in t.lower() for t in texts)
        else:
            expired = date_ok and now_ms is not None and date < now_ms
        if not expired:
            return None
        if date_ok and (latest is None or date > latest):
            latest = date
    return (len(lic), latest)


def _http_date_ms(value):
    """Same rule as vcfcf_dashboards.client.http_date_ms: epoch ms from an
    HTTP Date header, or None."""
    from email.utils import parsedate_to_datetime
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if stamp is None or stamp.tzinfo is None:
        return None
    return int(stamp.timestamp() * 1000)


def _format_epoch_ms(ms) -> str:
    """Same text as vcfcf_dashboards.client.format_epoch_ms."""
    import datetime
    if ms is None:
        return "an unknown date"
    # Epoch plus a timedelta, not fromtimestamp: Windows rejects a negative
    # timestamp and one past the year 3000 with OSError (EINVAL). The range
    # is datetime's (years 1 to 9999), which is also .NET DateTime's, so
    # install.ps1 Format-EpochMs prints the same for the same value; outside
    # it the date is unknown. No strftime: %Y is not zero-padded on glibc.
    try:
        stamp = (datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
                 + datetime.timedelta(milliseconds=ms))
    except (OverflowError, TypeError, ValueError):
        return "an unknown date"
    return (f"{stamp.year:04d}-{stamp.month:02d}-{stamp.day:02d} "
            f"{stamp.hour:02d}:{stamp.minute:02d} UTC")


def _license_refusal_message(count: int, latest_ms, kinds: str, again: str,
                             override: str) -> str:
    """Same text as vcfcf_dashboards.client.license_refusal_message."""
    return (
        f"refused before import: every license on this instance has expired "
        f"({count} license(s), the latest expired on {_format_epoch_ms(latest_ms)}; "
        f"GET /api/deployment/licenses). After its license expired, an Aria "
        f"Operations 8.18.7 instance silently dropped super metrics, views and "
        f"report definitions from content imports while reporting them "
        f"finished; the license as the cause is inferred, not proven. Nothing "
        f"was imported ({kinds}). Apply a valid license (Administration > "
        f"Management > Licensing), then {again}. To import anyway and let the "
        f"import result decide, {override}."
    )


def _license_override_message(count: int, latest_ms, kinds: str, override: str) -> str:
    """Same text as vcfcf_dashboards.client.license_override_message."""
    return (
        f"every license on this instance has expired ({count} license(s), the "
        f"latest expired on {_format_epoch_ms(latest_ms)}; GET "
        f"/api/deployment/licenses). On Aria Operations 8.18.7 that went with "
        f"super metrics, views and report definitions silently dropped from "
        f"imports (inferred, not proven). Going ahead because {override} is "
        f"set: {kinds} are imported and the import result decides."
    )


#: The flag that turns the license refusal into a warning.
_LICENSE_OVERRIDE_FLAG = "--ignore-expired-license"


def _preflight_license(client, bundles: List[Dict], ignore: bool = False) -> tuple:
    """Before anything is imported: when a selected bundle carries super
    metrics, views or reports and every license on the instance has
    expired, refuse the run (exit 1). The whole run, not those types alone:
    the views ship in the dashboards' own import, and dashboards without
    their views install broken. With *ignore* (--ignore-expired-license) the
    refusal is a WARN and an attention line instead, and the import result
    decides. Any request failure or unclear answer skips the check; a 401
    whose re-authentication fails stops the run (as everywhere else in this
    installer).

    Returns (could_be_8x, attention line or None). could_be_8x is False only
    when the endpoint answered 404, as 9.0.2 and 9.1.1 do (measured): then
    no import message carries the 8.18.7 license hint."""
    kinds = [label for key, label in _LICENSE_GATED_KEYS
             if any(_bundle_has_key(b, key) for b in bundles)]
    if not kinds:
        return True, None
    try:
        r = client._req("GET", "/api/deployment/licenses")
        status = r.status_code
        if status == 404:
            return False, None
        body = r.json() if status == 200 else None
        found = _expired_license_check(status, body, _http_date_ms(r.headers.get("Date")))
    except Exception:  # noqa: BLE001 - unclear, never a block (SystemExit passes)
        return True, None
    if found is None:
        return True, None
    if ignore:
        note = _license_override_message(found[0], found[1], ", ".join(kinds),
                                         _LICENSE_OVERRIDE_FLAG)
        _warn(note)
        return True, note
    _die(_license_refusal_message(found[0], found[1], ", ".join(kinds),
                                  "run the installer again",
                                  f"run it again with {_LICENSE_OVERRIDE_FLAG}"))


# ---------------------------------------------------------------------------
# Post-import dashboard materialization check (issue #244)
#
# A FINISHED dashboard import only covers phase 1: the record is written,
# and each widget's settings are resolved later by a background pass. A
# dashboard waiting on an adapter that is not installed never finishes.
# This is the factory's vcfcf_core.dashboards.materialization classifier
# and the export reader from vcfcf_core.extractor, deliberately re-stated
# rather than imported: this template ships standalone inside every bundle
# zip. tests/test_install_materialization.py pins that the two agree on
# every state and every report sentence.
# ---------------------------------------------------------------------------
_MAT_COMPLETE = "complete"
_MAT_SETTLING = "settling"
_MAT_INCOMPLETE = "incomplete"
_MAT_STALLED = "stalled"
_MAT_ABSENT = "absent"
#: Not in the export, and the export held no dashboards at all for the
#: importing owner: the export is broken or empty, nothing could be checked.
_MAT_UNCHECKED = "unchecked"

#: Same default, cap and environment override as the factory CLI.
_MAT_WAIT_DEFAULT_S = 180
_MAT_WAIT_MAX_S = 900
_MAT_WAIT_ENV = "VCFCF_MATERIALIZATION_WAIT_S"


def _mat_wait(requested=None) -> int:
    value = requested
    if value is None:
        raw = os.environ.get(_MAT_WAIT_ENV, "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError:
                value = None
    if value is None:
        value = _MAT_WAIT_DEFAULT_S
    return max(0, min(int(value), _MAT_WAIT_MAX_S))


def _mat_dashboards_by_owner_from_export_zip(outer_zip: bytes) -> dict:
    """``{owner user id: [dashboard dicts]}`` from a DASHBOARDS export (one
    inner zip per owner, named ``dashboards/<owner id>``). An owner whose
    dashboards the exporter failed to write has no key, whatever the export
    task's state says."""
    result: dict = {}
    try:
        with zipfile.ZipFile(io.BytesIO(outer_zip)) as zf:
            for name in zf.namelist():
                if not name.startswith("dashboards/") or name.endswith("/"):
                    continue
                try:
                    with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                        if "dashboard/dashboard.json" not in inner.namelist():
                            continue
                        dj = json.loads(inner.read("dashboard/dashboard.json"))
                except Exception:  # noqa: BLE001
                    continue
                owned = result.setdefault(name[len("dashboards/"):], [])
                for dash in (dj.get("dashboards") or []):
                    owned.append(dict(dash))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"failed to parse dashboard export zip: {e}") from e
    return result


def _mat_dashboards_from_export_zip(outer_zip: bytes) -> list:
    """Dashboard dicts from a DASHBOARDS export, every owner."""
    return [d for owned in _mat_dashboards_by_owner_from_export_zip(outer_zip).values()
            for d in owned]


def _mat_owner_export_empty(by_owner: dict, owner_id) -> bool:
    """True when the export holds no dashboards at all for ``owner_id`` (no
    entry, or an empty one); with no owner id, when it holds none at all."""
    owner = str(owner_id or "").strip().lower()
    if owner:
        return not any(owned for key, owned in by_owner.items()
                       if str(key).strip().lower() == owner)
    return not any(by_owner.values())


def _mat_pending_resources(dashboard: dict) -> list:
    entry_keys = dashboard.get("entryKeys")
    if not isinstance(entry_keys, dict):
        return []
    names: list = []
    for item in entry_keys.get("resource") or []:
        if isinstance(item, dict):
            n = str(item.get("name") or "").strip()
            if n and n not in names:
                names.append(n)
    return names


def _mat_pending_kinds(dashboard: dict) -> list:
    entry_keys = dashboard.get("entryKeys")
    if not isinstance(entry_keys, dict):
        return []
    kinds = set()
    for value in entry_keys.values():
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, dict):
                ak = str(item.get("adapterKindKey") or "").strip()
                if ak:
                    kinds.add(ak)
    return sorted(kinds)


def _mat_is_incomplete(dashboard: dict) -> bool:
    return dashboard.get("entryKeys") is not None or dashboard.get("importComplete") is False


def _mat_classify(exported, wanted: Dict[str, str], installed_kinds,
                  owner_export_empty: bool = False, owner_user_id: str = "") -> list:
    """One status dict per (id -> name) in ``wanted``; installed_kinds None
    means the adapter kinds could not be read (never stalled on a guess).
    A dashboard missing from an export that held nothing at all for the
    importing owner is unchecked, not absent."""
    by_id = {}
    for d in exported:
        did = str(d.get("id") or "").strip().lower()
        if did:
            by_id[did] = d
    installed = {str(k) for k in installed_kinds} if installed_kinds is not None else None
    out: list = []
    for raw_id, name in wanted.items():
        did = str(raw_id).strip().lower()
        st = {"id": did, "name": name, "state": _MAT_COMPLETE, "pending": [],
              "missing": [], "resources": [], "after": 0,
              "kinds_known": installed is not None, "owner": ""}
        d = by_id.get(did)
        if d is None and owner_export_empty:
            st["state"] = _MAT_UNCHECKED
            st["owner"] = str(owner_user_id or "")
        elif d is None:
            st["state"] = _MAT_ABSENT
        elif _mat_is_incomplete(d):
            st["pending"] = _mat_pending_kinds(d)
            st["missing"] = [k for k in st["pending"]
                             if installed is not None and k not in installed]
            st["resources"] = _mat_pending_resources(d)
            st["state"] = _MAT_STALLED if st["missing"] else _MAT_SETTLING
        out.append(st)
    return out


def _mat_finalize(statuses: list, after: int) -> list:
    for st in statuses:
        st["after"] = int(after)
        if st["state"] == _MAT_SETTLING:
            st["state"] = _MAT_INCOMPLETE
    return statuses


def _mat_quoted(names) -> str:
    return ", ".join(f"'{n}'" for n in names)


#: Same text as vcfcf_core.dashboards.materialization.EXPORT_BROKEN_CAUSE.
_MAT_EXPORT_BROKEN_CAUSE = (
    "A broken export drops every dashboard of one owner, stock ones "
    "included, while the export task still reports FINISHED with no error "
    "and configuration.json still counts them. Probable cause: a built "
    "dashboard of that owner has a widget config the exporter cannot read, "
    "a 'resource' array whose elements carry resourceId/resourceName "
    "instead of id/name (view-bridge log: 'failed to export Dashboards for "
    "user <id>. Error: JSONObject[\"id\"] not found'). Deleting the "
    "offending dashboard makes the next export whole again."
)


def _mat_the_resources(names) -> str:
    """``the resource 'A'`` or ``the resources 'A', 'B'``."""
    noun = "resource" if len(names) == 1 else "resources"
    return f"the {noun} {_mat_quoted(names)}"


def _mat_describe(st: dict) -> str:
    """Same sentences as vcfcf_core.dashboards.materialization.describe_status,
    state for state, the unchecked (export returned nothing for the owner)
    one included; tests/test_install_materialization.py pins it."""
    resources = (
        f" It also binds {_mat_the_resources(st['resources'])}."
        if st["resources"] else ""
    )
    if st["state"] == _MAT_STALLED:
        kinds = ", ".join(st["missing"])
        verb = "is" if len(st["missing"]) == 1 else "are"
        return (
            f"dashboard '{st['name']}' is installed but cannot finish "
            f"building: it is waiting on {kinds}, which {verb} not installed "
            f"on this instance. Its widgets that use those resource kinds "
            f"stay empty until the adapter is installed; re-importing does "
            f"not help.{resources}"
        )
    if st["state"] in (_MAT_INCOMPLETE, _MAT_SETTLING):
        kinds = ", ".join(st["pending"]) or "(none named)"
        kind_noun = "adapter kind" if len(st["pending"]) == 1 else "adapter kinds"
        res = (
            f" and {_mat_the_resources(st['resources'])}"
            if st["resources"] else ""
        )
        named = (
            "the named resource exists"
            if len(st["resources"]) == 1 else
            "the named resources exist"
        )
        installed = (
            "Every adapter kind is installed, so it may still finish"
            if st["kinds_known"] else
            "The installed adapter kinds could not be read, so a missing "
            "adapter is not ruled out; it may still finish"
        )
        return (
            f"dashboard '{st['name']}' had not finished building "
            f"{st['after']} s after the import. It waits on the "
            f"{kind_noun} {kinds}{res}. {installed} (the background pass "
            f"can take about 20 minutes; opening it once in the UI is "
            f"faster), but it does not always: a factory dashboard stayed "
            f"incomplete for 19 days with every adapter installed. If it is "
            f"still incomplete later, check that {named} "
            f"on this instance."
        )
    if st["state"] == _MAT_UNCHECKED:
        owner = f" for owner {st['owner']}" if st.get("owner") else ""
        return (
            f"dashboard '{st['name']}' ({st['id']}) could not be checked: "
            f"the DASHBOARDS export returned no dashboards at all{owner}. "
            f"That is not evidence this dashboard is absent. Either the "
            f"owner's dashboard export is broken or the owner owns no "
            f"dashboards. {_MAT_EXPORT_BROKEN_CAUSE} Look for the dashboard in "
            f"the UI to tell the two apart."
        )
    if st["state"] == _MAT_ABSENT:
        return (
            f"dashboard '{st['name']}' ({st['id']}) was in the import but is "
            f"not on the instance afterwards. The importer can drop a whole "
            f"dashboard silently (for example a widget type this Ops build "
            f"lacks); check the instance."
        )
    return ""


def _extract_dashboard_id_names(dashboard_json: str) -> List[Tuple[str, str]]:
    """(id, name) per dashboard in a rendered dashboard.json, best effort.

    The name drops the ``namePath`` folder prefix. Never raises: it runs
    after the import, where an exception would leave a partial install.
    """
    try:
        data = json.loads(dashboard_json)
        if not isinstance(data, dict) or not isinstance(data.get("dashboards"), list):
            return []
        out: List[Tuple[str, str]] = []
        for d in data["dashboards"]:
            if not isinstance(d, dict) or not d.get("id"):
                continue
            name = str(d.get("name") or d["id"])
            path = str(d.get("namePath") or "")
            if path and name.startswith(path + "/"):
                name = name[len(path) + 1:]
            if len(name) > _ADVISORY_NAME_MAX_CHARS:
                name = name[:_ADVISORY_NAME_MAX_CHARS] + "..."
            out.append((str(d["id"]), name))
        return out
    except Exception:  # noqa: BLE001
        return []


def _check_materialization(client: "Client", dashboards: List[Tuple[str, str]],
                           wait_s: int, _sleep=time.sleep, owner_id=None) -> List[dict]:
    """Final status per imported dashboard: one export, at most one re-check.

    ``owner_id`` is the importing user's id: a dashboard missing from an
    export that holds nothing at all for that owner is unchecked (the
    export is broken or empty), not absent.

    Raises RuntimeError when the first export fails; a failed re-check or
    adapter-kind read degrades (first read stands, or "not ruled out").
    """
    wanted = {i: n for i, n in dashboards}
    ids = {str(i).lower() for i in wanted}
    kinds_cache: Dict[str, Any] = {}

    def _read() -> list:
        try:
            by_owner = _mat_dashboards_by_owner_from_export_zip(client.export_dashboards_zip())
        except ValueError as e:
            raise RuntimeError(str(e)) from e
        exported = [d for owned in by_owner.values() for d in owned]
        if "kinds" not in kinds_cache and any(
            _mat_is_incomplete(d) for d in exported
            if str(d.get("id") or "").lower() in ids
        ):
            try:
                kinds_cache["kinds"] = client.list_adapter_kind_keys()
            except Exception:  # noqa: BLE001
                kinds_cache["kinds"] = None
        return _mat_classify(
            exported, wanted, kinds_cache.get("kinds"),
            owner_export_empty=_mat_owner_export_empty(by_owner, owner_id),
            owner_user_id=str(owner_id or ""),
        )

    statuses = _read()
    settling = [s for s in statuses if s["state"] == _MAT_SETTLING]
    if not settling or wait_s <= 0:
        return _mat_finalize(statuses, 0)
    print(f"MATERIALIZATION WAIT: {len(settling)} dashboard(s) still building; "
          f"re-checking once in {wait_s} s", flush=True)
    _sleep(wait_s)
    try:
        statuses = _read()
    except Exception:  # noqa: BLE001  the re-check is best effort
        return _mat_finalize(statuses, 0)
    return _mat_finalize(statuses, wait_s)


def _report_materialization(client: "Client", dashboards: List[Tuple[str, str]],
                            args: argparse.Namespace, owner_id=None) -> Tuple[List[str], List[str]]:
    """Run the check and print its lines. Returns (warnings, notes).

    ``warnings`` (STALLED: waiting on an adapter that is not installed)
    fail the install (exit 2). ``notes`` (INCOMPLETE, ABSENT, UNCHECKED)
    do not, but they print in the end-of-run attention list. UNCHECKED is
    the check itself failing, or (one line per dashboard) the export
    holding nothing at all for ``owner_id``.
    """
    if getattr(args, "skip_materialization_check", False) or not dashboards:
        return [], []
    try:
        statuses = _check_materialization(
            client, dashboards, _mat_wait(getattr(args, "materialization_wait", None)),
            owner_id=owner_id,
        )
    except Exception as e:  # noqa: BLE001  advisory check
        line = (f"MATERIALIZATION UNCHECKED: could not check whether the "
                f"imported dashboards finished building: {e}")
        print(f"WARNING: {line}")
        return [], [line]
    warnings: List[str] = []
    notes: List[str] = []
    done = sum(1 for st in statuses if st["state"] == _MAT_COMPLETE)
    if done:
        print(f"MATERIALIZATION OK: {done} of {len(statuses)} dashboard(s) finished building")
    for st in statuses:
        if st["state"] == _MAT_COMPLETE:
            continue
        if _mat_is_pending(st):
            # Not yet built with nothing missing: the normal state for about
            # 12 minutes after an import, so a NOTE, not a WARNING.
            line = _MAT_PENDING_PREFIX + _mat_pending_sentence(st)
            print(f"NOTE: {line}")
            notes.append(line)
            continue
        line = f"MATERIALIZATION {st['state'].upper()}: {_mat_describe(st)}"
        print(f"WARNING: {line}")
        (warnings if st["state"] == _MAT_STALLED else notes).append(line)
    return warnings, notes


#: A dashboard that had not finished building when the installer stopped
#: waiting, with every adapter kind it needs installed.
_MAT_PENDING_PREFIX = "MATERIALIZATION PENDING: "


def _mat_pending_sentence(st: dict) -> str:
    """What to say about a dashboard that is only "not yet built"
    (:func:`_mat_is_pending`). The installer's own wording (the factory's
    sync prints describe_status under a WARNING): it says this is the
    normal state, for how long, and how to re-check. install.ps1
    Get-MatPendingSentence is the same text."""
    if st["resources"]:
        verb = "exists" if len(st["resources"]) == 1 else "exist"
        later = f"check that {_mat_the_resources(st['resources'])} {verb} on this instance"
    else:
        later = "open it once in the UI"
    return (
        f"dashboard '{st['name']}' is installed but was not yet built "
        f"{st['after']} s after the import. This is normal for about 12 "
        f"minutes: VCF Operations builds imported dashboards on a background "
        f"job that runs roughly every 10 minutes, and every adapter kind this "
        f"dashboard needs is installed. To check, open it in the UI (that "
        f"also builds it at once), or install with a wait of 720 seconds "
        f"(install.py --materialization-wait 720, install.ps1 "
        f"-MaterializationWait 720). If it is still not built after about 20 "
        f"minutes, {later}."
    )


def _mat_is_pending(st: dict) -> bool:
    """True for a status that is only "not yet built": incomplete, the
    installed adapter kinds were read, and none it waits on is missing."""
    return (st["state"] == _MAT_INCOMPLETE and bool(st.get("kinds_known"))
            and not st.get("missing"))


def _mat_notes_heading(notes: List[str]) -> str:
    """The attention-list heading for the materialization notes."""
    n = len(notes)
    if all(a.startswith(_MAT_PENDING_PREFIX) for a in notes):
        return (f"{n} dashboard(s) were still building when the installer stopped "
                f"waiting (installed; normal for about 12 minutes after an import):")
    return (f"{n} dashboard(s) need a later look "
            f"(installed, but not confirmed finished building):")


# ---------------------------------------------------------------------------
# Interactive credential prompts (shared by install and uninstall)
# ---------------------------------------------------------------------------
def _prompt_credentials(args: argparse.Namespace, mode: str) -> tuple:
    """Resolve host, user, auth_source, password, and skip_ssl.

    Priority order: CLI arg > env var > interactive prompt.
    Returns (host, user, auth_source, password, skip_ssl) as plain strings/bool.
    """
    print()
    print(f"VCF Content Factory -- {mode}")
    print("Press Enter to accept [defaults] shown in brackets.")
    print()

    host = args.host
    if not host:
        host = input("VCF Operations host: ").strip()
        if not host:
            _die("Host is required.")

    # Prompt for SSL verification only when neither --skip-ssl-verify nor
    # VCFOPS_VERIFY_SSL=false was supplied (args.skip_ssl_verify already
    # merges both sources, so False here means neither was set).
    skip_ssl = args.skip_ssl_verify
    if not skip_ssl:
        ssl_ans = input("Verify SSL certificate? [Y/n]: ").strip()
        if ssl_ans.lower() in ("n", "no"):
            skip_ssl = True

    user = args.user
    if not user:
        user = input("Username [admin]: ").strip() or "admin"

    # Auth-source support contract (see README_framework.md "Authentication"):
    # Supported: Local (recommended), vCenter SSO (VC/VC_GROUP), Active Directory
    # (UPN form), LDAP (per spec; untested by us).  Not supported: VIDB ("VCF SSO")
    # and VIDM (Workspace ONE Access), both are federated SSO sources that refuse
    # programmatic password grants.  Use a Local service account for those deployments.
    auth_source_raw = args.auth_source
    if not auth_source_raw:
        auth_source_raw = input(
            "Auth source name (or 'local'). Type 'local' for local accounts;"
            " for non-local sources, type the auth-source name as configured"
            " in VCF Operations (e.g. your vCenter SSO source, AD source, or"
            " LDAP source). VIDB and VIDM are not supported -- use a local"
            " account. [local]: "
        ).strip()
    auth_source = _resolve_auth_source(auth_source_raw)

    password = args.password
    if not password:
        password = getpass.getpass("Password: ")
        if not password:
            _die("Password is required.")

    return host, user, auth_source, password, skip_ssl


# ---------------------------------------------------------------------------
# Content type registry
#
# Each entry describes one content type.  The registry drives BOTH install and
# uninstall iteration, replacing the previous hard-coded if/elif chains.
#
# Adding a new content type (e.g. "symptoms") means adding a single entry
# here, the install/uninstall loops below require no changes.
#
# Registry entry keys:
#   content_type   str   key in bundle.json content map (e.g. "supermetrics")
#   manifest_key   str   same as content_type; key in manifest["content"]
#   also_keys      tuple optional: more keys, any of which also runs the step
#   install_fn     callable(ctx) -> None   runs the install step
#   uninstall_fn   callable(ctx) -> None  runs the uninstall step
#   install_label  str   human-readable step label for install
#   uninstall_label str  human-readable step label for uninstall
#   install_order  number  sorted numerically, lower runs first (install)
#   uninstall_order number sorted numerically, lower runs first (uninstall = reverse install order)
#   needs_ui       bool  True if this type requires UIClient
#
# Detection predicate (install): manifest["content"].get(manifest_key), or of
#   one of also_keys, exists AND its file resolves on disk under bundle_dir
#   (_bundle_runs_entry).
# Detection predicate (uninstall): manifest["content"].get(content_type) has
#   items with names.
#
# The "ctx" object passed to each function is a plain dict with:
#   client        Client            authenticated Suite API client
#   ui_client     UIClient | None   authenticated UI session client (or None)
#   marker        str               instance marker filename
#   owner_id      str               current user UUID
#   args          argparse.Namespace
#   warnings      List[str]         accumulate WARN strings here
#   bundle_dir    Path              resolved bundle directory
#   manifest      dict              the bundle's manifest (bundle.json)
# ---------------------------------------------------------------------------

def _install_supermetrics(ctx: Dict) -> None:
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    sm_file = bundle_dir / manifest["content"]["supermetrics"]["file"]
    sm_dict = _load_json_from_path(sm_file)
    sm_zip = _build_sm_zip(sm_dict, ctx["marker"], ctx["owner_id"])
    result = ctx["client"].import_content_zip(sm_zip, "super metrics") or {}

    # Ghost-state recovery: the content-zip importer will "skip" an SM that
    # already exists in the DB but failed to fully register in the internal SM
    # catalog (e.g. from a previous partial import).  Such SMs are queryable by
    # GET /{id} but absent from the list API and invisible to the assign endpoint,
    # so a subsequent enable call returns 404.  A second import re-registers the
    # SM fully.  Any SM skipped can be one in ghost state (a five-SM bundle
    # with two of them reports imported=3 skipped=2), so retry once on any
    # skip; the verdict is taken from the retry's result.
    skipped = _sm_skipped_count(result)
    if skipped > 0:
        print(f"    [ghost-state recovery] {skipped} SM(s) skipped on first "
              f"import, retrying to re-register in SM catalog...")
        result = ctx["client"].import_content_zip(sm_zip, "super metrics (retry)") or {}

    if "SUPER_METRICS" in _record_import_shortfalls(ctx, result, {"SUPER_METRICS": len(sm_dict)}):
        return
    # OK only from the result's own count, and only when the shape table says so.
    _record_verdict(ctx, _import_type_verdict(result, "SUPER_METRICS", len(sm_dict),
                                              ctx.get("license_hint", True)),
                    "Imported {n} super metric(s)")


def _sm_skipped_count(result) -> int:
    """SUPER_METRICS skipped across the result's summaries (0 when unreadable);
    same rule as install.ps1 Get-SmGhostStateSkipCount."""
    total = 0
    for s in (result or {}).get("operationSummaries") or []:
        if isinstance(s, dict) and s.get("contentType") == "SUPER_METRICS":
            n = _whole(s.get("skipped"))
            if n is not False:
                total += n
    return total


def _views_not_imported_message(n_dashboards, view_names) -> str:
    """Dashboards imported while the views shipped with them were not; same
    text as install.ps1 Get-ViewsNotImportedMessage."""
    named = ", ".join(view_names) if view_names else "view(s)"
    return (f"Imported {n_dashboards} dashboard(s), but the views shipped with "
            f"them were not imported: {named}. Widgets that show those views "
            f"stay empty until the views exist.")


def _install_dashboards(ctx: Dict) -> None:
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    # A bundle with views and no dashboard imports its views alone, in the
    # same zip shape less the dashboard members (the factory's view sync
    # sends that shape). Before 2026-12-14 this step ran only on the
    # dashboards key, so such a bundle imported nothing and said it had.
    dash_json = ""
    if (manifest.get("content") or {}).get("dashboards"):
        dash_file = bundle_dir / manifest["content"]["dashboards"]["file"]
        dash_json = dash_file.read_text(encoding="utf-8")

    # Views XML (in same bundle content dir, via views manifest key if present)
    views_xml = ""
    if "views" in manifest.get("content", {}):
        views_file = bundle_dir / manifest["content"]["views"]["file"]
        if views_file.exists():
            views_xml = views_file.read_text(encoding="utf-8")

    owner_id = ctx["owner_id"]
    dash_ids = (_extract_dashboard_ids(dash_json.replace("PLACEHOLDER_USER_ID", owner_id))
                if dash_json else [])
    # The true count: configuration.json's "views" is what the server reports
    # as VIEW_DEFINITIONS total (measured, 2026-12-14 re-import note). It was
    # 1 whatever the bundle carried. The dashboards count stays 1: its effect
    # on DASHBOARDS total is unmeasured.
    n_views = (_count_view_defs(views_xml) or 1) if views_xml else 0
    dash_zip = _build_dashboard_zip(
        views_xml, dash_json, ctx["marker"], owner_id, ctx["username"],
        n_views=n_views, n_dashboards=1, dashboard_ids=dash_ids,
    )
    result = ctx["client"].import_content_zip(
        dash_zip, "dashboard + view" if dash_json else "views") or {}

    # A FINISHED import that imported nothing and skipped everything did
    # not put this run's content on the instance (the dashboard may be the
    # old one, or absent). Previously only the top-level state was consulted, so this was
    # reported as a clean install.
    #
    # Attribution is PER CONTENT TYPE. This zip always carries two of
    # them, so flagging the dashboard because the co-shipped view was
    # skipped (or vice versa) would be a false statement contradicted by
    # the same envelope. Each type gets its own line, and the type that
    # imported normally still gets its success line.
    flagged = _all_skipped_summaries(result, ("DASHBOARDS", "VIEW_DEFINITIONS"))
    # Counters short of total are an error (exit 2): a dashboards batch lost
    # to an unknown widget type reports imported=skipped=failed=0, which the
    # all-skipped advisory below does not see.
    short = _record_import_shortfalls(ctx, result, {"VIEW_DEFINITIONS": _count_view_defs(views_xml)})
    dash_names = _extract_dashboard_names(
        dash_json.replace("PLACEHOLDER_USER_ID", owner_id)
    ) if dash_json else []
    # Not "the existing dashboard was NOT updated": under the owner-mapping
    # cause the dashboard was never created, and this import sends
    # force=true, so the create-only cause does not apply. Same text as the
    # factory's vcfcf_dashboards.client.skipped_import_advice and install.ps1.
    dash_skip_tail = " " + (
        "This import sent force=true, so the create-only cause "
        "(force=false, which leaves an existing dashboard as it was) does "
        "not apply. The one demonstrated cause under force=true is an owner"
        " in usermappings.json that maps to no user on the target; the "
        "dashboard was then never created. Look in view-bridge.log for "
        "'restoreData failed to map Dashboard. File: <ownerId>' and check "
        "whether the dashboard exists on the instance. Without that log "
        "line the skip is unexplained: report it with the import envelope."
    )
    view_skip_tail = " " + (
        "This import sent force=true, so the create-only cause "
        "(force=false, which leaves an existing view as it was) does not "
        "apply, and an unmapped owner skips dashboards, not views. A view "
        "skip under force=true is unexplained: check whether the view "
        "exists on the instance and holds this version, and report the skip"
        " with the import envelope."
    )

    if dash_json and ("DASHBOARDS" not in flagged or "DASHBOARDS" in short):
        # Post-import materialization check (#244) runs once at the end of
        # the run. A dashboard the import skipped is not what this run put
        # on the instance, so it is not checked (same rule as the factory).
        # After a shortfall it runs: it is the by-id existence check that
        # names the absent dashboards.
        ctx.setdefault("imported_dashboards", []).extend(
            _extract_dashboard_id_names(dash_json.replace("PLACEHOLDER_USER_ID", owner_id))
        )

    if not dash_json:
        pass  # no dashboard was sent: nothing to report for DASHBOARDS
    elif "DASHBOARDS" in flagged:
        imp, skp = flagged["DASHBOARDS"]
        advisory = (
            f"Import changed no dashboards (DASHBOARDS imported={imp} "
            f"skipped={skp}): "
            f"{', '.join(dash_names) if dash_names else 'dashboard'}."
            + dash_skip_tail
        )
        _warn(advisory)
        ctx.setdefault("advisories", []).append(advisory)
    elif "DASHBOARDS" not in short:
        # OK only from the result's own count, and only when it equals total.
        verdict = _import_type_verdict(result, "DASHBOARDS", len(dash_ids),
                                       ctx.get("license_hint", True))
        if verdict[0] == "ok" and n_views and "VIEW_DEFINITIONS" in short:
            # The dashboards imported, the views shipped with them did not:
            # not a clean success (their view widgets stay empty).
            message = _views_not_imported_message(verdict[1], _extract_view_names(views_xml))
            _warn(message)
            ctx.setdefault("advisories", []).append(message)
        else:
            _record_verdict(ctx, verdict, "Imported {n} dashboard(s)")

    if n_views and "VIEW_DEFINITIONS" not in short:
        if "VIEW_DEFINITIONS" in flagged:
            imp, skp = flagged["VIEW_DEFINITIONS"]
            view_names = _extract_view_names(views_xml)
            named = ", ".join(view_names) if view_names else "view(s)"
            advisory = (
                f"Import changed no views (VIEW_DEFINITIONS imported={imp} "
                f"skipped={skp}): "
                f"{named}." + view_skip_tail
            )
            _warn(advisory)
            ctx.setdefault("advisories", []).append(advisory)
        else:
            _record_verdict(ctx, _import_type_verdict(
                result, "VIEW_DEFINITIONS", _count_view_defs(views_xml),
                ctx.get("license_hint", True)), "Imported {n} view(s)")

    # Deliberately NOT appended to ctx["warnings"]: that list drives
    # sys.exit(2), and this class must not fail an install that genuinely
    # succeeded. It goes to ctx["advisories"] instead, which prints as a
    # trailer in BOTH summary branches so the operator's last line is
    # never an unqualified "all successful" over a WARN saying content
    # was not updated.


def _install_sm_enable(ctx: Dict) -> None:
    args = ctx["args"]
    if args.skip_enable:
        print("  (--skip-enable set: skipping)")
        return
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    sm_file = bundle_dir / manifest["content"]["supermetrics"]["file"]
    sm_dict = _load_json_from_path(sm_file)
    # sm_dict is keyed by UUID: {uuid: {name, formula, description, unitId, resourceKinds}}
    sm_entries = list(sm_dict.values())
    names = [sm["name"] for sm in sm_entries]
    SM_RESOLVE_ATTEMPTS = 3
    SM_RESOLVE_DELAY = 5
    server_ids: Dict[str, str] = {}
    for attempt in range(1, SM_RESOLVE_ATTEMPTS + 1):
        server_ids = ctx["client"].list_supermetrics_by_name(names)
        missing = [n for n in names if n not in server_ids]
        if not missing:
            break
        if attempt < SM_RESOLVE_ATTEMPTS:
            print(f"    [resolve {attempt}/{SM_RESOLVE_ATTEMPTS}] "
                  f"{len(missing)} SM(s) not queryable yet, "
                  f"waiting {SM_RESOLVE_DELAY}s...")
            time.sleep(SM_RESOLVE_DELAY)

    # Build unverified map: {server_id: (name, resource_kinds)}
    unverified = {}
    for sm in sm_entries:
        name = sm["name"]
        sm_id = server_ids.get(name)
        if not sm_id:
            warn = f"Could not resolve ID for '{name}' -- skipping enable"
            _warn(warn)
            ctx["warnings"].append(warn)
            continue
        unverified[sm_id] = (name, sm["resourceKinds"])

    if not unverified:
        return

    SM_ENABLE_ATTEMPTS = 3
    SM_ENABLE_VERIFY_DELAY = 2
    policy_id = ctx["client"].get_default_policy_id()

    for attempt in range(1, SM_ENABLE_ATTEMPTS + 1):
        assign_errors = {}
        for sm_id, (name, rk) in list(unverified.items()):
            try:
                ctx["client"].enable_sm_on_default_policy(sm_id, name, rk)
            except RuntimeError as exc:
                assign_errors[sm_id] = str(exc)

        time.sleep(SM_ENABLE_VERIFY_DELAY)

        try:
            policy_xml = ctx["client"].export_default_policy_xml(policy_id)
            status = _verify_supermetrics_enabled(
                policy_xml, list(unverified.keys()))
        except RuntimeError as exc:
            _warn(f"Policy export failed on attempt {attempt}: {exc}")
            if attempt < SM_ENABLE_ATTEMPTS:
                continue
            for sm_id, (name, _) in unverified.items():
                warn = f"Enable FAILED for '{name}': could not verify"
                _warn(warn)
                ctx["warnings"].append(warn)
            break

        still_pending = {}
        for sm_id, (name, rk) in list(unverified.items()):
            if sm_id in assign_errors:
                warn = assign_errors[sm_id]
                _warn(warn)
                ctx["warnings"].append(warn)
            elif status.get(sm_id):
                _ok(f"Enabled: {name}")
            else:
                if attempt < SM_ENABLE_ATTEMPTS:
                    still_pending[sm_id] = (name, rk)
                else:
                    warn = (f"Enable FAILED for '{name}': assign returned 200 "
                            f"but SM not in Default Policy after "
                            f"{SM_ENABLE_ATTEMPTS} attempts")
                    _warn(warn)
                    ctx["warnings"].append(warn)

        unverified = still_pending
        if not unverified:
            break
        print(f"    [enable-verify {attempt}/{SM_ENABLE_ATTEMPTS}] "
              f"{len(unverified)} SM(s) not verified, retrying...")


def _install_builtin_metric_enables(ctx: Dict) -> None:
    """Enable built-in object-type metrics on the Default Policy.

    Reads manifest["content"]["builtin_metric_enables"]["items"], a list of
    dicts with adapter_kind, resource_kind, metric_key.  No-ops cleanly when
    the section is absent (most bundles won't have it).
    """
    args = ctx["args"]
    if args.skip_enable:
        print("  (--skip-enable set: skipping)")
        return

    manifest = ctx["manifest"]
    content = manifest.get("content") or {}
    bme_section = content.get("builtin_metric_enables")
    if not bme_section:
        return

    items = bme_section.get("items") or []
    if not items:
        return

    # Build entries list for the client method.
    entries = []
    for item in items:
        ak = item.get("adapter_kind", "")
        rk = item.get("resource_kind", "")
        mk = item.get("metric_key", "")
        if not (ak and rk and mk):
            _warn(f"Skipping malformed builtin_metric_enables entry: {item!r}")
            continue
        entries.append({"adapter_kind": ak, "resource_kind": rk, "metric_key": mk})

    if not entries:
        return

    try:
        result = ctx["client"].enable_builtin_metrics_on_default_policy(entries)
    except RuntimeError as exc:
        warn = f"Built-in metric enable failed: {exc}"
        _warn(warn)
        ctx["warnings"].append(warn)
        return

    for item in entries:
        mk = item["metric_key"]
        ak = item["adapter_kind"]
        rk = item["resource_kind"]
        was_already = result.get(mk, False)
        if was_already:
            _ok(f"Already enabled: {ak}/{rk} {mk}")
        else:
            _ok(f"Enabled: {ak}/{rk} {mk}")


def _install_customgroups(ctx: Dict) -> None:
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    cg_file = bundle_dir / manifest["content"]["customgroups"]["file"]
    cg_data = _load_json_from_path(cg_file)
    if isinstance(cg_data, dict):
        cg_data = [cg_data]
    for cg_payload in cg_data:
        cg_name = cg_payload["resourceKey"]["name"]
        ctx["client"].upsert_custom_group(cg_payload)
        _ok(f"Upserted: {cg_name}")


def _install_symptoms(ctx: Dict) -> None:
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    sym_file = bundle_dir / manifest["content"]["symptoms"]["file"]
    symptoms = _load_json_from_path(sym_file)
    for payload in symptoms:
        name = payload.get("name", "unknown")
        existing = None
        # Search by name
        page, page_size = 0, 1000
        while True:
            r = ctx["client"]._req("GET", "/api/symptomdefinitions",
                                   params={"page": page, "pageSize": page_size})
            if r.status_code != 200:
                _warn(f"Symptom list failed ({r.status_code})")
                break
            body = r.json()
            for sd in body.get("symptomDefinitions") or []:
                if sd.get("name") == name:
                    existing = sd
                    break
            if existing:
                break
            info = body.get("pageInfo") or {}
            total = info.get("totalCount", 0)
            if (page + 1) * page_size >= total:
                break
            page += 1

        if existing:
            payload["id"] = existing["id"]
            r = ctx["client"]._req("PUT", "/api/symptomdefinitions", json=payload)
            if r.status_code != 200:
                warn = f"Symptom update failed for '{name}' ({r.status_code}): {r.text}"
                _warn(warn)
                ctx["warnings"].append(warn)
                continue
            _ok(f"Updated: {name}")
        else:
            r = ctx["client"]._req("POST", "/api/symptomdefinitions", json=payload)
            if r.status_code not in (200, 201):
                warn = f"Symptom create failed for '{name}' ({r.status_code}): {r.text}"
                _warn(warn)
                ctx["warnings"].append(warn)
                continue
            _ok(f"Created: {name}")


def _install_alerts(ctx: Dict) -> None:
    """Install the bundle's recommendations (content zip), then each alert
    with its recommendations attached, then read each attachment back
    (issue #393; the order and checks of vcfcf_alerts.sync.sync_alerts).

    The bundle owns the attachment: the PUT replaces it with exactly the
    map sent, so a recommendation attached on the instance that the bundle
    does not name is detached, and said so (a line in the attention list).
    """
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    alert_rel = ((manifest.get("content") or {}).get("alerts") or {}).get("file")
    alerts = _load_json_from_path(bundle_dir / alert_rel) if alert_rel else []
    recs = _bundle_recommendations(ctx)
    known_keys = {r["key"] for r in recs}

    def fail(msg: str) -> None:
        _warn(msg)
        ctx["warnings"].append(msg)

    # Resolve symptom name → server ID map
    symptom_map: Dict[str, str] = {}
    page, page_size = 0, 1000
    while True:
        r = ctx["client"]._req("GET", "/api/symptomdefinitions",
                               params={"page": page, "pageSize": page_size})
        if r.status_code != 200:
            _warn(f"Symptom list for alert resolution failed ({r.status_code})")
            break
        body = r.json()
        for sd in body.get("symptomDefinitions") or []:
            if sd.get("name") and sd.get("id"):
                symptom_map[sd["name"]] = sd["id"]
        info = body.get("pageInfo") or {}
        total = info.get("totalCount", 0)
        if (page + 1) * page_size >= total:
            break
        page += 1

    # Every alert's body is built before anything is imported: an alert that
    # cannot be sent (a symptom not on the instance) is refused here, and a
    # recommendation only refused alerts use is not imported, so a refused
    # alert leaves nothing behind.
    wires: Dict[str, dict] = {}
    maps: Dict[str, Dict[str, int]] = {}
    refs: Dict[str, set] = {}
    for alert_data in alerts:
        name = alert_data.get("name", "unknown")
        refs[name] = {ref.get("key") for ref in alert_data.get("recommendations") or []
                      if isinstance(ref, dict) and ref.get("key") in known_keys}
        try:
            wire = _alert_to_wire(alert_data, symptom_map)
            pmap = _alert_priority_map(alert_data, known_keys)
        except Exception as exc:
            fail(f"Alert '{name}' wire conversion failed: {exc}")
            continue
        if pmap:
            wire["states"][0]["recommendationPriorityMap"] = pmap
        wires[name] = wire
        maps[name] = pmap

    to_install, skipped = _recs_drop_refused_only(recs, refs, set(wires))
    for rec, users in skipped:
        _warn(f"Recommendation '{rec.get('name')}' ({rec['key']}) not imported: only "
              f"{', '.join(users)} use{'s' if len(users) == 1 else ''} it, and "
              f"{'it is' if len(users) == 1 else 'they are'} not installed (above)")
    not_installed: set = set()
    if to_install:
        not_installed = _install_recommendations(
            ctx, to_install, {a.get("name") for a in alerts})

    for alert_data in alerts:
        name = alert_data.get("name", "unknown")
        if name not in wires:
            continue  # refused above
        wire = wires[name]
        want = maps[name]
        blocked = sorted(k for k in want if k in not_installed)
        if blocked:
            fail(f"Alert '{name}' not installed: recommendation(s) {', '.join(blocked)} "
                 f"did not install")
            continue

        # Upsert by name
        existing = None
        page = 0
        while True:
            r = ctx["client"]._req("GET", "/api/alertdefinitions",
                                   params={"page": page, "pageSize": 1000})
            if r.status_code != 200:
                break
            body = r.json()
            for ad in body.get("alertDefinitions") or []:
                if ad.get("name") == name:
                    existing = ad
                    break
            if existing:
                break
            info = body.get("pageInfo") or {}
            total = info.get("totalCount", 0)
            if (page + 1) * 1000 >= total:
                break
            page += 1

        if existing:
            wire["id"] = existing["id"]
            r = ctx["client"]._req("PUT", "/api/alertdefinitions", json=wire)
            if r.status_code != 200:
                fail(f"Alert update failed for '{name}' ({r.status_code}): {r.text}")
                continue
            alert_id = existing["id"]
            _ok(f"Updated: {name}")
            for key in sorted(_attached_recommendation_keys(existing) - set(want)):
                note = (f"Alert '{name}': recommendation {key} was attached on the instance "
                        f"and is not in this bundle; the update detached it")
                _warn(note)
                ctx.setdefault("advisories", []).append(note)
        else:
            r = ctx["client"]._req("POST", "/api/alertdefinitions", json=wire)
            if r.status_code not in (200, 201):
                fail(f"Alert create failed for '{name}' ({r.status_code}): {r.text}")
                continue
            try:
                alert_id = (r.json() or {}).get("id")
            except ValueError:
                alert_id = None
            _ok(f"Created: {name}")

        if not recs:
            continue  # a bundle without recommendations: nothing to read back
        # The attachment is what the instance says it is, not what was sent.
        if not alert_id:
            fail(f"Alert '{name}': the answer carries no id, so its recommendations "
                 f"cannot be read back")
            continue
        r = ctx["client"]._req("GET", f"/api/alertdefinitions/{alert_id}")
        if r.status_code != 200:
            fail(f"Alert '{name}': the read-back answered HTTP {r.status_code}, so its "
                 f"recommendations are not confirmed")
            continue
        mismatch = _priority_map_mismatch(want, r.json())
        if mismatch:
            fail(f"Alert '{name}': {mismatch}")
        elif want:
            _ok(f"Recommendations attached to {name}: {len(want)}")


# Alert subType enum.  Restated from vcfcf_core.alerts.loader.VALID_SUBTYPES
# because this script ships standalone in distribution zips and cannot import
# the factory (tests/test_install_alert_subtype.py pins the two in step).
# Wire format: knowledge/context/wire-formats/alertdef_symptomset_import.md
# section "Alert subType enum".
_ALERT_SUBTYPES = {
    18: "Availability",
    19: "Performance",
    20: "Capacity",
    21: "Compliance",
    22: "Configuration",
}
_ALERT_SUBTYPE_DEFAULT = 19


def _alert_sub_type(raw: Any) -> int:
    """``subType`` for an alert payload, with the core loader's rules.

    19 (Performance) only when absent or null; an integer string becomes the
    int; anything outside 18-22 (0, a bool, a float, other text) raises
    ValueError so the caller skips the alert with a warning, as ``validate``
    would have rejected it.
    """
    if raw is None:
        return _ALERT_SUBTYPE_DEFAULT
    value = raw
    if isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        try:
            value = int(raw.strip())
        except ValueError:  # isdigit() passes superscripts and "--19"; int() does not
            pass
    if isinstance(value, bool) or not isinstance(value, int) or value not in _ALERT_SUBTYPES:
        allowed = ", ".join(f"{k}={v}" for k, v in _ALERT_SUBTYPES.items())
        raise ValueError(f"sub_type must be one of {allowed}; got {raw!r}")
    return value


def _alert_to_wire(alert_data: dict, symptom_map: Dict[str, str]) -> dict:
    """Convert the stored alert payload to API wire format with resolved symptom IDs."""
    sub_type = _alert_sub_type(alert_data.get("sub_type"))
    ss = alert_data.get("symptom_sets") or {}
    top_op = (ss.get("operator") or "ALL").upper()
    sets = ss.get("sets") or []

    wire_sets = []
    for s in sets:
        defined_on = (s.get("defined_on") or "SELF").upper()
        op = (s.get("operator") or "ALL").upper()
        symptom_ids = []
        for sym in s.get("symptoms") or []:
            sym_name = sym.get("name", "")
            sid = symptom_map.get(sym_name)
            if not sid:
                raise RuntimeError(f"symptom '{sym_name}' not found on instance")
            symptom_ids.append(sid)
        wire_set: dict = {
            "type": "SYMPTOM_SET",
            "relation": defined_on,
            "symptomSetOperator": "AND" if op == "ALL" else "OR",
            "symptomDefinitionIds": symptom_ids,
        }
        tt = s.get("threshold_type")
        tv = s.get("threshold_value")
        if defined_on != "SELF" and tt:
            wire_set["aggregation"] = tt
            if tv is not None:
                wire_set["value"] = float(tv)
        wire_sets.append(wire_set)

    if len(wire_sets) == 1:
        base_ss = wire_sets[0]
    else:
        base_ss = {
            "type": "SYMPTOM_SET_COMPOSITE",
            "operator": "AND" if top_op == "ALL" else "OR",
            "symptom-sets": wire_sets,
        }

    state = {
        "severity": alert_data.get("criticality", "AUTO"),
        "base-symptom-set": base_ss,
        "impact": {
            "impactType": "BADGE",
            "detail": alert_data.get("impact_badge", "HEALTH"),
        },
    }

    return {
        "name": alert_data["name"],
        "description": alert_data.get("description", ""),
        "adapterKindKey": alert_data.get("adapter_kind", ""),
        "resourceKindKey": alert_data.get("resource_kind", ""),
        "waitCycles": alert_data.get("wait_cycles", 1),
        "cancelCycles": alert_data.get("cancel_cycles", 1),
        "type": alert_data.get("type", 16),
        "subType": sub_type,
        "states": [state],
    }


def _uninstall_symptoms(ctx: Dict) -> None:
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    # Build name→id map
    sym_ids: Dict[str, str] = {}
    page, page_size = 0, 1000
    while True:
        r = ctx["client"]._req("GET", "/api/symptomdefinitions",
                               params={"page": page, "pageSize": page_size})
        if r.status_code != 200:
            break
        body = r.json()
        for sd in body.get("symptomDefinitions") or []:
            if sd.get("name") in names and sd.get("id"):
                sym_ids[sd["name"]] = sd["id"]
        info = body.get("pageInfo") or {}
        total = info.get("totalCount", 0)
        if (page + 1) * page_size >= total:
            break
        page += 1
    for name in names:
        sid = sym_ids.get(name)
        if not sid:
            _warn(f"Symptom not found (already removed?): {name}")
            warnings.append(f"Symptom not found: {name}")
            continue
        r = ctx["client"]._req("DELETE", f"/api/symptomdefinitions/{sid}")
        if r.status_code in (200, 204):
            _ok_removed(ctx, f"Deleted: {name}")
        else:
            warn = f"Symptom delete failed for '{name}' ({r.status_code})"
            _warn(warn)
            warnings.append(warn)


def _uninstall_alerts(ctx: Dict) -> None:
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    alert_ids: Dict[str, str] = {}
    page = 0
    while True:
        r = ctx["client"]._req("GET", "/api/alertdefinitions",
                               params={"page": page, "pageSize": 1000})
        if r.status_code != 200:
            break
        body = r.json()
        for ad in body.get("alertDefinitions") or []:
            if ad.get("name") in names and ad.get("id"):
                alert_ids[ad["name"]] = ad["id"]
        info = body.get("pageInfo") or {}
        total = info.get("totalCount", 0)
        if (page + 1) * 1000 >= total:
            break
        page += 1
    for name in names:
        aid = alert_ids.get(name)
        if not aid:
            _warn(f"Alert not found (already removed?): {name}")
            warnings.append(f"Alert not found: {name}")
            continue
        r = ctx["client"]._req("DELETE", f"/api/alertdefinitions/{aid}")
        if r.status_code in (200, 204):
            _ok_removed(ctx, f"Deleted: {name}")
        else:
            warn = f"Alert delete failed for '{name}' ({r.status_code})"
            _warn(warn)
            warnings.append(warn)


def _build_reports_zip(reports_xml: str, marker: str, owner_id: str) -> bytes:
    """Build a reports content-zip from the reports XML string."""
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", zipfile.ZIP_DEFLATED) as inner:
        inner.writestr("content.xml", reports_xml)
    inner_bytes = inner_buf.getvalue()

    n_reports = reports_xml.count("<ReportDef ")

    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w", zipfile.ZIP_DEFLATED) as outer:
        outer.writestr(marker, owner_id)
        outer.writestr("reports.zip", inner_bytes)
        outer.writestr(
            "configuration.json",
            json.dumps({"reports": n_reports, "type": "CUSTOM"}, indent=2),
        )
    return outer_buf.getvalue()


def _install_reports(ctx: Dict) -> None:
    bundle_dir = ctx["bundle_dir"]
    manifest = ctx["manifest"]
    entry = manifest["content"]["reports"]
    reports_file = bundle_dir / entry["file"]
    reports_xml = reports_file.read_text(encoding="utf-8")
    # Report feature floors (issue #369): the version the preflight read, or
    # read here when no preflight ran; omissions are printed and listed in
    # the attention trailer, never silent.
    if any(isinstance(i, dict) and i.get("features") for i in entry.get("items") or []):
        read = ctx.get("report_feature_version")
        version = read[1] if read and read[0] else ctx["client"].get_ops_version()
        reports_xml, notes, refusal, warning = _report_feature_plan(entry, reports_xml, version)
        if refusal:
            warn = "Reports not imported: " + refusal
            _warn(warn)
            ctx["warnings"].append(warn)
            return
        if warning and not (read and read[0]):
            _warn(warning)
        for note in notes:
            print(f"  NOTE  {note}")
            ctx.setdefault("advisories", []).append(note)
    reports_zip = _build_reports_zip(reports_xml, ctx["marker"], ctx["owner_id"])
    result = ctx["client"].import_content_zip(reports_zip, "reports") or {}
    n_reports = reports_xml.count("<ReportDef ")
    if "REPORT_DEFINITIONS" in _record_import_shortfalls(ctx, result, {"REPORT_DEFINITIONS": n_reports}):
        return
    # OK only from the result's own count, compared with the count sent.
    _record_verdict(ctx, _import_type_verdict(result, "REPORT_DEFINITIONS", n_reports,
                                              ctx.get("license_hint", True)),
                    "Imported {n} report definition(s)")
    # Note: report uninstall (like view and dashboard uninstall) requires the
    # admin UI session via the SPA Ext.Direct path. Run --uninstall as admin.


# ---------------------------------------------------------------------------
# Verified dashboard delete (issue #378)
#
# The UI deleteTab answers HTTP 200 whether or not it deleted anything: only
# the owner's delete deletes, and a non-owner's (the built-in admin account
# included) is a 200 no-op (measured on 8.18.7, 9.0.2 and 9.1.1: 9.1.1 in
# investigations/dashboard_delete_non_owner_2026-11-18.md, 8.18.7 and 9.0.2 in
# investigations/2026-12-14-dashboard-delete-non-owner-three-versions.md). Its
# content type decides nothing either. So the uninstall re-lists and
# reports each dashboard deleted, still listed, or not verified, and a
# survivor fails the run (exit 2). The factory's
# vcfcf_dashboards.ui_client (delete_dashboards_verified,
# dashboard_delete_blockers, SAME_ID_COPY_NOTE) and the bundle-uninstall
# handler's messages, deliberately re-stated rather than imported: this
# template ships standalone. tests/test_install_dashboard_delete_verify.py
# pins the two together. Lesson: knowledge/lessons/ui-delete-200-is-not-a-delete.md.
# ---------------------------------------------------------------------------

#: Same text as vcfcf_dashboards.ui_client.SAME_ID_COPY_NOTE.
_SAME_ID_COPY_NOTE = (
    "a copy under the same id owned by another account also produces this: when "
    "two owners hold one id, each account lists only the other's copy, so deleting "
    "the session's own copy leaves its listing unchanged. A DASHBOARDS content "
    "export, or a listing as the owner, settles it")


def _dashboards_from_list_answer(resp) -> List[Dict[str, Any]]:
    """The ``dashboards`` list of a ``getDashboardList`` answer, strictly
    (vcfcf_dashboards.ui_client._dashboards_from_body). Raises RuntimeError
    when the body is not JSON, not an object, or has no ``dashboards`` list."""
    try:
        body = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"getDashboardList answered non-JSON: {exc}") from None
    if not isinstance(body, dict) or "dashboards" not in body:
        raise RuntimeError("getDashboardList answer has no 'dashboards' key")
    if not isinstance(body["dashboards"], list):
        raise RuntimeError("getDashboardList 'dashboards' is not a list")
    return body["dashboards"]


def _dashboard_delete_blockers(entry: Dict[str, Any], session_user) -> List[str]:
    """Same rule and text as vcfcf_dashboards.ui_client.dashboard_delete_blockers:
    the listed owner differing from the session user (case-insensitive), the
    one measured reason a deleteTab is ignored. [] when either is unknown."""
    owner = str(entry.get("owner") or "").strip()
    if not (owner and session_user and owner.lower() != session_user.strip().lower()):
        return []
    return [f"listed owner {owner!r} differs from session user {session_user!r}; only "
            f"the owner's delete deletes (measured on 8.18.7, 9.0.2 and 9.1.1)"]


def _session_user_name(client) -> Optional[str]:
    """The ``/api/auth/currentuser`` account name (``username``, else
    ``userName``), the identity a listed dashboard ``owner`` is compared
    with; None when it cannot be read. Never raises, never exits."""
    try:
        r = client._req("GET", "/api/auth/currentuser")
        if r.status_code != 200:
            return None
        body = r.json()
        if isinstance(body, dict):
            for key in ("username", "userName"):
                name = body.get(key)
                if isinstance(name, str) and name.strip():
                    return name
    except (Exception, SystemExit):  # noqa: BLE001 - a 401 re-auth can _die; unknown, not fatal
        return None
    return None


def _delete_dashboards_verified(ui_client, dashboards: List[Tuple[str, str]],
                                before: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Delete *dashboards*, re-list, and say per id what happened (same rule
    as VCFOpsUIClient.delete_dashboards_verified). *before* is the strict
    listing taken before the delete. Returns ``deleted`` [(id, name)],
    ``remaining`` [listing entry], ``unlisted`` [(id, name)] (not listed
    before: its absence proves nothing), ``unverifiable`` [(id, name)] and
    ``note`` (why the after-listing is not trusted). A delete call that
    raises propagates. Only ``deleted`` is success."""
    result: Dict[str, Any] = {"deleted": [], "remaining": [], "unlisted": [],
                              "unverifiable": [], "note": "", "status": None}
    if not dashboards:
        return result
    before_ids = {str(d.get("id") or "").lower() for d in before if d.get("id")}
    target_ids = {str(uid).lower() for uid, _ in dashboards}
    status = ui_client.delete_dashboards(list(dashboards))
    if isinstance(status, int) and not isinstance(status, bool):
        result["status"] = status
    listed = [(uid, name) for uid, name in dashboards if str(uid).lower() in before_ids]
    result["unlisted"] = [(uid, name) for uid, name in dashboards
                          if str(uid).lower() not in before_ids]
    try:
        after_list = ui_client.list_dashboards()
    except Exception as exc:  # noqa: BLE001 - every listed target is then unverifiable
        result["unverifiable"] = listed
        result["note"] = f"the listing after the delete could not be read: {exc}"
        return result
    after = {str(d.get("id") or "").lower(): d for d in after_list if d.get("id")}
    vanished = sorted(before_ids - target_ids - set(after))
    if vanished:
        result["unverifiable"] = listed
        result["note"] = (f"the listing after the delete lost {len(vanished)} dashboard(s) "
                          f"that were not targets, so it cannot be trusted")
        return result
    for uid, name in listed:
        entry = after.get(str(uid).lower())
        if entry is None:
            result["deleted"].append((uid, name))
        else:
            result["remaining"].append(entry)
    return result


def _ok_removed(ctx: Dict, msg: str) -> None:
    """An uninstall OK line for an item this run removed; counted so the
    closing line never says everything was already absent when something
    was removed."""
    _ok(msg)
    ctx.setdefault("removed", []).append(msg)


#: An uninstall warning that says the item was already absent (every
#: ``<Type> not found: <name>`` line the uninstall functions append).
_NOT_FOUND_RE = re.compile(
    r"^(?:Symptom|Alert|Recommendation|Dashboard|View|Report|Super metric|Custom group) "
    r"not found: ")


def _uninstall_dashboards(ctx: Dict) -> None:
    """Delete the bundle's dashboards by id and verify each by re-listing
    (issue #378). A dashboard still listed after the delete, or one whose
    delete cannot be verified, is a failure (exit 2), never "Deleted"."""
    ui_client = ctx["ui_client"]
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    try:
        all_dashboards = ui_client.list_dashboards()
    except Exception as exc:  # noqa: BLE001
        _die(f"Dashboard list failed: {exc}; refusing to treat that as an empty "
             f"dashboard list")
    by_name: Dict[str, List[str]] = {}
    owner_of: Dict[str, str] = {}
    for d in all_dashboards:
        if d.get("name") and d.get("id"):
            by_name.setdefault(d["name"], []).append(str(d["id"]))
            owner_of[str(d["id"])] = str(d.get("owner") or "-")
    to_delete: List[Tuple[str, str]] = []
    for name in names:
        ids = by_name.get(name) or []
        if not ids:
            _warn(f"Dashboard not found (already removed?): {name}")
            warnings.append(f"Dashboard not found: {name}")
            continue
        if len(ids) > 1:
            # A name-keyed import leaves same-named copies; deleting one of
            # them would leave the other behind under a "Deleted" line.
            # The UI shows no ids, so each copy is named with its owner.
            copies = ", ".join(f"{i} (owner={owner_of.get(i, '-')})" for i in ids)
            warn = (f"Dashboard '{name}': {len(ids)} dashboards carry this name "
                    f"({copies}); none deleted. In the VCF Operations UI (Manage "
                    f"Dashboards), delete the copies (they show under this name), each "
                    f"signed in as its owner, then run the uninstall again")
            _warn(warn)
            warnings.append(warn)
            continue
        to_delete.append((ids[0], name))
    if not to_delete:
        return
    session_user = _session_user_name(ctx["client"]) if ctx.get("client") else None
    try:
        res = _delete_dashboards_verified(ui_client, to_delete, all_dashboards)
    except Exception as exc:  # noqa: BLE001
        warn = f"Dashboard batch delete failed: {exc}"
        _warn(warn)
        warnings.append(warn)
        return
    for uid, name in res["deleted"]:
        _ok_removed(ctx, f"Deleted (gone from the listing): {name}")
        ctx.setdefault("gone_ids", set()).add(str(uid).strip().lower())
    for e in res["remaining"]:
        why = _dashboard_delete_blockers(e, session_user)
        if why:
            # Not "run the uninstall as the owner": the uninstall refuses any
            # account but admin for dashboards.
            cause = (f"; likely cause: {'; '.join(why)}. Delete it in the VCF Operations "
                     f"UI (Manage Dashboards) signed in as {e.get('owner')!r}, then run "
                     f"the uninstall again")
        elif session_user is None:
            cause = ("; cause unknown: the session user could not be read "
                     "(/api/auth/currentuser), so the listed owner was not compared")
        else:
            cause = (f"; cause unknown: the listed owner is the session user "
                     f"{session_user!r}, whose delete deletes on 9.0.2 and 9.1.1")
        answered = (f" (the delete answered HTTP {res['status']})"
                    if res["status"] is not None else "")
        warn = (f"Dashboard NOT DELETED: '{e.get('name')}' ({e.get('id')}, "
                f"owner={e.get('owner') or '-'}) still listed after the delete"
                f"{answered}{cause}; {_SAME_ID_COPY_NOTE}")
        _warn(warn)
        warnings.append(warn)
    for uid, name in res["unverifiable"] + res["unlisted"]:
        warn = (f"Dashboard delete NOT VERIFIED: '{name}' ({uid}): "
                + (res["note"] or "not listed before the delete"))
        _warn(warn)
        warnings.append(warn)


def _uninstall_views(ctx: Dict) -> None:
    ui_client = ctx["ui_client"]
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    all_views = ui_client.list_views()
    view_by_name: Dict[str, str] = {
        v.get("name", ""): v.get("viewDefinitionKey", v.get("id", ""))
        for v in all_views
        if v.get("name") and (v.get("viewDefinitionKey") or v.get("id"))
    }
    found: List[Tuple[str, str]] = []
    for name in names:
        view_id = view_by_name.get(name)
        if not view_id:
            _warn(f"View not found (already removed?): {name}")
            warnings.append(f"View not found: {name}")
            continue
        found.append((name, view_id))
    # Issue #396: a view a dashboard or report outside this uninstall still
    # uses is left, the referrers named (exit 3); so is every view when the
    # check itself cannot be completed.
    blocks = _inuse_view_blocks(ctx, found)
    for name, view_id in found:
        if name in blocks:
            _kept(ctx, f"View '{name}': {blocks[name]}")
            continue
        try:
            ui_client.delete_view(view_id, name)
            _ok_removed(ctx, f"Deleted: {name}")
        except RuntimeError as exc:
            warn = f"View delete failed for '{name}': {exc}"
            _warn(warn)
            warnings.append(warn)


def _uninstall_reports(ctx: Dict) -> None:
    """Delete report definitions via the UI session (SPA Ext.Direct path).

    Report delete requires admin UI session (same constraint as dashboards
    and views -- the needs_ui guard in the registry enforces this).
    """
    ui_client = ctx["ui_client"]
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    all_reports = ui_client.list_reports()
    report_by_name: Dict[str, str] = {
        r.get("name", ""): r.get("id", "")
        for r in all_reports
        if r.get("name") and r.get("id")
    }
    to_delete: List[Tuple[str, str]] = []
    for name in names:
        report_id = report_by_name.get(name)
        if not report_id:
            _warn(f"Report not found (already removed?): {name}")
            warnings.append(f"Report not found: {name}")
            continue
        to_delete.append((report_id, name))
    if to_delete:
        try:
            ui_client.delete_reports(to_delete)
            for rid, name in to_delete:
                _ok_removed(ctx, f"Deleted: {name}")
            # Not recorded as gone for the in-use check: the batch delete's
            # answer is not a re-listing. A report that is really gone is
            # not in the export taken afterwards; one that is still there
            # must count as a referrer.
        except RuntimeError as exc:
            warn = f"Report batch delete failed: {exc}"
            _warn(warn)
            warnings.append(warn)


def _uninstall_supermetrics(ctx: Dict) -> None:
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    force: bool = ctx["force"]
    sm_ids = ctx["client"].find_supermetric_ids(names)
    for name in names:
        sm_id = sm_ids.get(name)
        if not sm_id:
            _warn(f"Super metric not found (already removed?): {name}")
            warnings.append(f"Super metric not found: {name}")
            continue
        sc = ctx["client"].delete_supermetric(sm_id)
        if sc in (200, 204):
            _ok_removed(ctx, f"Deleted: {name}")
        elif sc == 409:
            warn = f"Skipped: {name} (referenced by other content; use --force to override)"
            _warn(warn)
            warnings.append(warn)
        else:
            warn = f"Super metric delete returned HTTP {sc} for '{name}'"
            _warn(warn)
            warnings.append(warn)


def _uninstall_builtin_metric_enables_note(ctx: Dict) -> None:
    """Print a note listing built-in metrics this bundle enabled.

    Built-in metric enables are intentionally NOT reversed on uninstall:
    the Default Policy is shared state and other bundles or the operator
    may depend on the same metric being active.  This function prints a
    human-readable reminder so operators can make an informed decision.
    """
    manifest = ctx["manifest"]
    content = manifest.get("content") or {}
    bme_section = content.get("builtin_metric_enables")
    if not bme_section:
        return
    items = bme_section.get("items") or []
    if not items:
        return
    print("  NOTE: the following built-in metrics were enabled by this bundle and")
    print("  remain enabled in the Default Policy (policy is shared state):")
    for item in items:
        ak = item.get("adapter_kind", "?")
        rk = item.get("resource_kind", "?")
        mk = item.get("metric_key", "?")
        reason = item.get("reason", "")
        suffix = f"  # {reason}" if reason else ""
        print(f"    {ak}/{rk} {mk}{suffix}")
    print("  To disable, edit the Default Policy in the VCF Ops UI.")


def _uninstall_customgroups(ctx: Dict) -> None:
    names: List[str] = ctx["names"]
    warnings = ctx["warnings"]
    cg_ids = ctx["client"].find_customgroup_ids(names)
    found: List[Tuple[str, str]] = []
    for name in names:
        cg_id = cg_ids.get(name)
        if not cg_id:
            _warn(f"Custom group not found (already removed?): {name}")
            warnings.append(f"Custom group not found: {name}")
            continue
        found.append((name, cg_id))
    # Issue #396: a group a policy, a dashboard or another custom group
    # outside this uninstall still uses is left, the referrers named.
    blocks = _inuse_group_blocks(ctx, found)
    for name, cg_id in found:
        if name in blocks:
            _kept(ctx, f"Custom group '{name}': {blocks[name]}")
            continue
        sc = ctx["client"].delete_customgroup(cg_id)
        if sc in (200, 204):
            _ok_removed(ctx, f"Deleted: {name}")
        else:
            warn = f"Custom group delete returned HTTP {sc} for '{name}'"
            _warn(warn)
            warnings.append(warn)


# ---------------------------------------------------------------------------
# Deliberately-left items (exit 3), shared by the uninstall steps
# ---------------------------------------------------------------------------

def _kept(ctx: Dict, msg: str) -> None:
    """An uninstall line for an item left on the instance on purpose (still
    used by other content, or not this bundle's to delete). Not a failure:
    the run exits 3 when nothing failed and something was kept."""
    print(f"  KEPT  {msg}")
    ctx.setdefault("kept", []).append(msg)


#: Both spellings of the factory name prefix (vcfcf_core.naming:
#: has_factory_prefix or has_legacy_prefix).
_FACTORY_NAME_PREFIXES = ("[VCF CF] ", "[VCF Content Factory]")


def _is_factory_name(name) -> bool:
    return isinstance(name, str) and name.startswith(_FACTORY_NAME_PREFIXES)


# ---------------------------------------------------------------------------
# Recommendations (issue #393)
#
# The mechanism `python3 -m vcfcf_alerts sync` uses (vcfcf_alerts.sync and
# vcfcf_core.alerts.recommendation_import), re-stated because this template
# ships standalone: recommendations go in by content zip, which keeps the
# bundle's key and updates in place (REST POST refuses any id); the alert
# carries them in states[0].recommendationPriorityMap on POST and PUT, and a
# PUT replaces the attachment with exactly the map sent; each key and each
# attachment is read back. Delete is never forced: a forced delete leaves a
# dangling key in every alert that used it. Wire format:
# knowledge/context/wire-formats/recommendation_sync_wire_format.md.
# tests/test_install_recommendations.py pins the two together.
# ---------------------------------------------------------------------------
_REC_CONTENT_TYPE = "RECOMMENDATION_DEFINITIONS"
_REC_MEMBER = "recommendationdefs.xml"
_REC_KEY_PREFIXES = ("Recommendation-df-", "Recommendation-ud-")
_REC_XML_HEAD = '<?xml version="1.0" encoding="UTF-8"?>\n<alertContent>\n    <Recommendations>\n'
_REC_XML_TAIL = '    </Recommendations>\n</alertContent>\n'
_REC_REFERENCED_RE = re.compile(r"is referenced by Alert Definition\(s\)\s*\[\s*(.*?)\s*\]")


def _bundle_recommendations(ctx: Dict) -> List[Dict[str, Any]]:
    """The bundle's recommendations, ``[{key, name, xml}, ...]``
    (content/recommendations.json, written by the bundle builder: ``xml`` is
    the rendered ``<Recommendation key=...>`` element). [] when the bundle
    ships none."""
    entry = (ctx["manifest"].get("content") or {}).get("recommendations") or {}
    rel = entry.get("file")
    if not rel or not (ctx["bundle_dir"] / rel).exists():
        return []
    data = _load_json_from_path(ctx["bundle_dir"] / rel)
    return [r for r in (data if isinstance(data, list) else [])
            if isinstance(r, dict) and r.get("key") and r.get("xml")]


def _build_recommendations_zip(recs: List[Dict[str, Any]], marker: str, owner_id: str) -> bytes:
    """The content zip a recommendation import takes: the marker (owner
    uuid), configuration.json with the count, and recommendationdefs.xml."""
    xml = _REC_XML_HEAD + "".join(f"        {r['xml'].strip()}\n" for r in recs) + _REC_XML_TAIL
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(marker, owner_id)
        z.writestr("configuration.json",
                   json.dumps({"recommendations": len(recs), "type": "CUSTOM"}, indent=3))
        z.writestr(_REC_MEMBER, xml)
    return buf.getvalue()


def _alert_priority_map(alert_data: dict, known_keys) -> Dict[str, int]:
    """``{recommendation key: priority}`` for an alert payload's
    ``recommendations`` (``[{name, priority, key}]``). Raises ValueError for
    a reference the bundle does not define, a repeated key, or priorities
    that do not start at 1 and run without a gap (the Suite API answers 400
    apiErrorCode 1501 for those); the caller skips the alert."""
    out: Dict[str, int] = {}
    for ref in alert_data.get("recommendations") or []:
        if not isinstance(ref, dict):
            raise ValueError("a recommendations entry is not an object")
        key, prio = ref.get("key"), ref.get("priority")
        label = repr(str(ref.get("name") or ""))
        if not isinstance(key, str) or not key or key not in known_keys:
            raise ValueError(f"recommendation {label} is not in this bundle's recommendations")
        if isinstance(prio, bool) or not isinstance(prio, int) or prio < 1:
            raise ValueError(f"recommendation {label} has a priority that is not a whole "
                             f"number from 1")
        if key in out:
            raise ValueError(f"recommendation {label} is referenced twice")
        out[key] = prio
    levels = sorted(set(out.values()))
    if levels and levels != list(range(1, len(levels) + 1)):
        raise ValueError(f"recommendation priorities {sorted(out.values())} must start at 1 "
                         f"and leave no gap")
    return out


def _attached_recommendation_keys(alert) -> set:
    """Every recommendation key attached to an alert body, in any state."""
    keys: set = set()
    states = alert.get("states") if isinstance(alert, dict) else None
    for state in states if isinstance(states, list) else []:
        got = state.get("recommendationPriorityMap") if isinstance(state, dict) else None
        if isinstance(got, dict):
            keys.update(got)
    return keys


def _priority_map_mismatch(sent: Dict[str, int], alert) -> Optional[str]:
    """Why the read-back *alert* does not carry exactly the *sent* map, or
    None. The installer writes one state; any other count is a mismatch."""
    states = alert.get("states") if isinstance(alert, dict) else None
    if not isinstance(states, list) or len(states) != 1 or not isinstance(states[0], dict):
        n = len(states) if isinstance(states, list) else 0
        return f"the read-back alert has {n} state(s), the installer writes one"
    got = states[0].get("recommendationPriorityMap") or {}
    if not isinstance(got, dict):
        got = {}
    if got == dict(sent or {}):
        return None
    return (f"recommendationPriorityMap read back {json.dumps(got, sort_keys=True)}, "
            f"sent {json.dumps(dict(sent or {}), sort_keys=True)}")


def _recs_drop_refused_only(recs: List[Dict[str, Any]], refs: Dict[str, set], sendable: set):
    """``(to_install, skipped)``: *recs* without each one only refused
    alerts reference (*refs*: alert name -> keys it references; *sendable*:
    the alerts that will be sent), and those as ``(rec, [alert name, ...])``.
    A recommendation no alert references stays: the bundle lists it."""
    used = {k for n, keys in refs.items() if n in sendable for k in keys}
    refused: Dict[str, List[str]] = {}
    for n, keys in refs.items():
        if n not in sendable:
            for k in keys:
                refused.setdefault(k, []).append(n)
    keep, skipped = [], []
    for r in recs:
        if r["key"] in refused and r["key"] not in used:
            skipped.append((r, sorted(refused[r["key"]])))
        else:
            keep.append(r)
    return keep, skipped


def _list_alert_definitions(client) -> List[Dict[str, Any]]:
    """Every alert definition. Raises RuntimeError on a failed page: a
    partial list must never read as "nobody uses this key"."""
    out: List[Dict[str, Any]] = []
    page = 0
    while True:
        r = client._req("GET", "/api/alertdefinitions", params={"page": page, "pageSize": 1000})
        if r.status_code != 200:
            raise RuntimeError(f"alert definition list answered HTTP {r.status_code}")
        body = r.json()
        rows = body.get("alertDefinitions") or []
        out.extend(a for a in rows if isinstance(a, dict))
        total = (body.get("pageInfo") or {}).get("totalCount", 0)
        if (page + 1) * 1000 >= total:
            return out
        page += 1


def _rec_path(key: str) -> str:
    from urllib.parse import quote
    return f"/api/recommendations/{quote(key, safe='')}"


def _recommendation_present(client, key: str) -> bool:
    """True on 200, False on 404; any other status raises RuntimeError (it
    is never read as present or as absent)."""
    r = client._req("GET", _rec_path(key))
    if r.status_code == 200:
        return True
    if r.status_code == 404:
        return False
    raise RuntimeError(f"GET recommendation {key} answered HTTP {r.status_code}, neither "
                       f"200 (present) nor 404 (absent)")


def _install_recommendations(ctx: Dict, recs: List[Dict[str, Any]], bundle_alert_names) -> set:
    """Import *recs* and read each key back. Returns the keys that are not
    confirmed on the instance; every reason is printed and recorded."""
    def fail(msg: str) -> None:
        _warn(msg)
        ctx["warnings"].append(msg)

    keys = {r["key"] for r in recs}
    bare = sorted(k for k in keys if not k.startswith(_REC_KEY_PREFIXES))
    if bare:
        fail(f"Recommendations not imported: key(s) {', '.join(bare)} have no "
             f"Recommendation-df- or Recommendation-ud- prefix, and a content import fails "
             f"the whole file on such a key while reporting failed=0. Nothing was sent")
        return keys
    # A key already attached to an alert that is neither a factory alert nor
    # one of this bundle's is someone else's recommendation: the import
    # (force=true, upsert by key) would rewrite its text.
    try:
        existing = _list_alert_definitions(ctx["client"])
    except Exception as exc:  # noqa: BLE001
        fail(f"Recommendations not imported: cannot check who already uses their keys "
             f"({exc}). Nothing was sent")
        return keys
    foreign: Dict[str, List[str]] = {}
    for ad in existing:
        name = ad.get("name") or ""
        if _is_factory_name(name) or name in bundle_alert_names:
            continue
        for key in _attached_recommendation_keys(ad):
            if key in keys:
                foreign.setdefault(key, []).append(name or str(ad.get("id") or "?"))
    not_installed: set = set()
    for r in recs:
        if r["key"] in foreign:
            fail(f"Recommendation '{r.get('name')}' ({r['key']}) not imported: the key is "
                 f"already attached to {', '.join(sorted(foreign[r['key']]))}, an alert this "
                 f"bundle does not define; importing would rewrite that recommendation")
            not_installed.add(r["key"])
    recs = [r for r in recs if r["key"] not in foreign]
    if not recs:
        return not_installed
    zip_bytes = _build_recommendations_zip(recs, ctx["marker"], ctx["owner_id"])
    result = ctx["client"].import_content_zip(zip_bytes, "recommendations") or {}
    if _REC_CONTENT_TYPE in _record_import_shortfalls(ctx, result):
        return not_installed | {r["key"] for r in recs}
    verdict = _import_type_verdict(result, _REC_CONTENT_TYPE, len(recs),
                                   ctx.get("license_hint", True))
    _record_verdict(ctx, verdict, "Imported {n} recommendation(s)")
    if verdict[0] == "error":
        # A key found now would be one from an earlier install, with its
        # old text: not this bundle's recommendation.
        return not_installed | {r["key"] for r in recs}
    # Presence is decided by reading each key back, never by the counters.
    for r in recs:
        try:
            present = _recommendation_present(ctx["client"], r["key"])
        except Exception as exc:  # noqa: BLE001
            fail(f"Recommendation '{r.get('name')}' ({r['key']}) not confirmed: {exc}")
            not_installed.add(r["key"])
            continue
        if present:
            _ok(f"Recommendation present: {r.get('name')} ({r['key']})")
        else:
            fail(f"Recommendation '{r.get('name')}' ({r['key']}) is not on the instance "
                 f"after the import (GET answered 404)")
            not_installed.add(r["key"])
    return not_installed


def _uninstall_recommendations(ctx: Dict) -> None:
    """Delete the recommendations this bundle owns, after its alerts.

    Ownership (the bundle-uninstall rule of `vcfcf_packaging sync
    --uninstall`): a factory bundle deletes only a recommendation whose
    name carries the factory prefix (no override); a third-party bundle
    (``factory_native: false``) keeps one the builder marked ``stock`` (its
    key is in the stock-content baseline) unless --force. Never forced on
    the wire: a recommendation another alert still uses is refused by the
    instance (500 "is referenced by") and kept, the alerts named.
    """
    client = ctx["client"]
    warnings = ctx["warnings"]
    manifest = ctx["manifest"]
    factory_native = manifest.get("factory_native", True) is not False
    entry = (manifest.get("content") or {}).get("recommendations") or {}
    for item in entry.get("items") or []:
        name, key = item.get("name"), item.get("key")
        if not name or not key:
            continue
        label = f"'{name}' ({key})"
        if factory_native and not _is_factory_name(name):
            _kept(ctx, f"Recommendation {label}: a factory bundle deletes a recommendation "
                       f"only when its name carries the factory prefix, and this one does not")
            continue
        if not factory_native and item.get("stock") and not ctx.get("force"):
            _kept(ctx, f"Recommendation {label}: its key is a VCF Operations stock "
                       f"recommendation key; use --force if it is this bundle's own")
            continue
        try:
            if not _recommendation_present(client, key):
                _warn(f"Recommendation not found (already removed?): {name}")
                warnings.append(f"Recommendation not found: {name}")
                continue
            r = client._req("DELETE", _rec_path(key))
            if r.status_code == 500 and "is referenced by" in (r.text or ""):
                m = _REC_REFERENCED_RE.search(r.text or "")
                who = m.group(1) if m and m.group(1) else "another alert"
                _kept(ctx, f"Recommendation {label}: still used by alert definition(s) "
                           f"{who}, which this uninstall does not remove")
                continue
            if r.status_code not in (200, 204):
                raise RuntimeError(f"DELETE answered HTTP {r.status_code}")
            if _recommendation_present(client, key):
                raise RuntimeError("DELETE answered success but it is still on the instance")
        except Exception as exc:  # noqa: BLE001
            warn = f"Recommendation delete failed for {label}: {exc}"
            _warn(warn)
            warnings.append(warn)
            continue
        _ok_removed(ctx, f"Deleted: {name}")


# ---------------------------------------------------------------------------
# In-use check before a view or custom group is deleted (issue #396)
#
# The instance deletes a view a dashboard or report still uses, and a custom
# group a policy, a dashboard or another group still uses, without a word
# (the group delete measured on 8.18.7, 9.0.2 and 9.1.1: policy assigned and
# named by another group's rule, DELETE answered 200). So the uninstall
# looks first.
#
# Referrers are read from one scope-ALL content export of DASHBOARDS and
# REPORT_DEFINITIONS (about 10 s; stock content included), taken after this
# bundle's own dashboards and reports are gone, plus two Suite API lists for
# custom groups. The export is believed only when it is whole: its
# configuration.json counts dashboards per owner and reports, and each count
# must equal what the zip holds (a broken exporter drops every dashboard of
# an owner while still counting them). For a view, every dashboard the UI
# lists must also be in the export. Any doubt leaves the object in place.
#
# What it cannot read: a dashboard that has not finished building exports
# its widgets with empty configs. One imported in the last
# _INUSE_BUILD_WINDOW_S seconds will build shortly, so views are left until
# it has; an older one never will (it waits on an adapter that is not
# installed), so it is named in a NOTE and does not block.
# ---------------------------------------------------------------------------
_INUSE_EXPORT_TYPES = ["DASHBOARDS", "REPORT_DEFINITIONS"]
_INUSE_EXPORT_SCOPE = "ALL"
_INUSE_EXPORT_TIMEOUT_S = 300
_INUSE_BUILD_WINDOW_S = 1800
_INUSE_REPORT_RE = re.compile(r"<ReportDef\b[^>]*>.*?</ReportDef>", re.S)
_INUSE_REPORT_ID_RE = re.compile(r'<ReportDef\b[^>]*?\bid="([^"]*)"')
_INUSE_TITLE_RE = re.compile(r"<Title\b[^>]*>(.*?)</Title>", re.S)


def _inuse_xml_text(text: str) -> str:
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        text = text.replace(a, b)
    return text.strip()


def _inuse_whole(value) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _inuse_read_export(outer_zip: bytes) -> Dict[str, Any]:
    """Dashboards and reports of a scope-ALL export, or ValueError when the
    export is not whole (see the section comment).

    Returns ``{"dashboards": [...], "reports": [...]}``. A dashboard is
    ``{id, name, text, unbuilt, updated_ms, pending, tokens}``: ``text`` its
    JSON lower-cased (an id is searched in it), ``unbuilt`` True while its
    widget configs are not written, ``pending`` the resources an unbuilt
    dashboard waits to bind as ``(name, adapter kind, resource kind)``,
    ``tokens`` the export's ``{resource name: [(internalId, adapter kind,
    resource kind), ...]}`` table for its owner (a built dashboard refers
    to a resource by that token). A report is ``{id, name, text}``.
    """
    def bad(msg: str) -> ValueError:
        return ValueError(f"the content export is not whole: {msg}")

    try:
        zf = zipfile.ZipFile(io.BytesIO(outer_zip))
    except Exception as exc:  # noqa: BLE001
        raise bad(f"it does not open as a zip ({exc})") from None
    dashboards: List[Dict[str, Any]] = []
    reports: List[Dict[str, Any]] = []
    per_owner: Dict[str, int] = {}
    with zf:
        names = zf.namelist()
        try:
            cfg = json.loads(zf.read("configuration.json"))
        except Exception as exc:  # noqa: BLE001
            raise bad(f"configuration.json does not read ({exc})") from None
        if not isinstance(cfg, dict):
            raise bad("configuration.json is not an object")
        if cfg.get("type") != _INUSE_EXPORT_SCOPE:
            raise bad("configuration.json does not say it is a scope-ALL export (another "
                      "content export may have replaced this one)")
        for name in names:
            if not name.startswith("dashboards/") or name.endswith("/"):
                continue
            owner = name[len("dashboards/"):].strip().lower()
            try:
                with zipfile.ZipFile(io.BytesIO(zf.read(name))) as inner:
                    dj = json.loads(inner.read("dashboard/dashboard.json"))
            except Exception as exc:  # noqa: BLE001
                raise bad(f"{name} does not read ({exc})") from None
            owned = dj.get("dashboards") if isinstance(dj, dict) else None
            if not isinstance(owned, list) or not all(isinstance(d, dict) for d in owned):
                raise bad(f"{name} holds no dashboards list")
            tokens: Dict[str, List[Tuple[str, str, str]]] = {}
            entries = dj.get("entries")
            for item in (entries.get("resource") if isinstance(entries, dict) else None) or []:
                if (isinstance(item, dict) and isinstance(item.get("name"), str)
                        and isinstance(item.get("internalId"), str)):
                    tokens.setdefault(item["name"], []).append(
                        (item["internalId"].lower(), str(item.get("adapterKindKey") or ""),
                         str(item.get("resourceKindKey") or "")))
            per_owner[owner] = per_owner.get(owner, 0) + len(owned)
            for d in owned:
                name_ = str(d.get("name") or d.get("id") or "?")
                path = str(d.get("namePath") or "")
                if path and name_.startswith(path + "/"):
                    name_ = name_[len(path) + 1:]
                ek = d.get("entryKeys")
                pending = [(str(i.get("name")), str(i.get("adapterKindKey") or ""),
                            str(i.get("resourceKindKey") or ""))
                           for i in (ek.get("resource") or [])
                           if isinstance(i, dict) and i.get("name")] if isinstance(ek, dict) else []
                dashboards.append({
                    "id": str(d.get("id") or "").strip().lower(),
                    "name": name_,
                    "text": json.dumps(d).lower(),
                    "unbuilt": _mat_is_incomplete(d),
                    "updated_ms": _inuse_whole(d.get("lastUpdateTime")),
                    "pending": pending,
                    "tokens": tokens,
                })
        total = _inuse_whole(cfg.get("dashboards"))
        if total is None:
            raise bad("configuration.json does not say how many dashboards it exported")
        if total != len(dashboards):
            raise bad(f"configuration.json counts {total} dashboard(s) and the zip holds "
                      f"{len(dashboards)}")
        by_owner = cfg.get("dashboardsByOwner")
        for row in by_owner if isinstance(by_owner, list) else []:
            if not isinstance(row, dict):
                continue
            owner = str(row.get("owner") or "").strip().lower()
            want = _inuse_whole(row.get("count"))
            if want is None or per_owner.get(owner, 0) != want:
                raise bad(f"configuration.json counts {row.get('count')} dashboard(s) for "
                          f"owner {owner} and the zip holds {per_owner.get(owner, 0)} (an "
                          f"exporter that cannot read one dashboard drops every dashboard "
                          f"of its owner)")
        xml = ""
        if "reports.zip" in names:
            try:
                with zipfile.ZipFile(io.BytesIO(zf.read("reports.zip"))) as inner:
                    xml = inner.read("content.xml").decode("utf-8", "replace")
            except Exception as exc:  # noqa: BLE001
                raise bad(f"reports.zip does not read ({exc})") from None
        for block in _INUSE_REPORT_RE.findall(xml):
            rid = _INUSE_REPORT_ID_RE.search(block)
            title = _INUSE_TITLE_RE.search(block)
            rid_text = rid.group(1).strip().lower() if rid else ""
            reports.append({
                "id": rid_text,
                "name": (_inuse_xml_text(title.group(1)) if title else "") or rid_text or "?",
                "text": block.lower(),
            })
        # Required like the dashboard count: an export that asked for report
        # definitions always has the product's own, so no count means the
        # reports were not exported, not that there are none.
        want_reports = _inuse_whole(cfg.get("reports"))
        if want_reports is None:
            raise bad("configuration.json does not say how many reports it exported")
        if want_reports != len(reports):
            raise bad(f"configuration.json counts {want_reports} report(s) and the zip "
                      f"holds {len(reports)}")
    return {"dashboards": dashboards, "reports": reports}


def _inuse_view_referrers(data: Dict[str, Any], view_id: str, skip_ids) -> List[str]:
    """Dashboards and reports in *data* that carry *view_id*, as
    ``dashboard '<name>'`` / ``report '<name>'``; ids in *skip_ids* (what
    this run removes) are not referrers."""
    needle = str(view_id).strip().lower()
    out: List[str] = []
    if not needle:
        return out
    for d in data["dashboards"]:
        if d["id"] not in skip_ids and needle in d["text"]:
            out.append(f"dashboard '{d['name']}'")
    for r in data["reports"]:
        if r["id"] not in skip_ids and needle in r["text"]:
            out.append(f"report '{r['name']}'")
    return out


def _inuse_unbuilt(data: Dict[str, Any], skip_ids, now_ms) -> Tuple[List[str], List[str]]:
    """``(still building, never built)`` names of the unbuilt dashboards in
    *data* that this run does not remove. Still building: last updated
    within _INUSE_BUILD_WINDOW_S of *now_ms*, or either time unknown."""
    recent: List[str] = []
    stalled: List[str] = []
    for d in data["dashboards"]:
        if not d["unbuilt"] or d["id"] in skip_ids:
            continue
        age_ms = None if now_ms is None or d["updated_ms"] is None else now_ms - d["updated_ms"]
        if age_ms is None or age_ms < _INUSE_BUILD_WINDOW_S * 1000:
            recent.append(d["name"])
        else:
            stalled.append(d["name"])
    return recent, stalled


def _inuse_same_kind(kind, adapter: str, resource: str) -> bool:
    """True when an export resource entry's kinds are the group's *kind*
    ``(adapter kind, resource kind)``; an unknown side matches."""
    if not kind or not kind[0] or not kind[1] or not adapter or not resource:
        return True
    return (adapter, resource) == tuple(kind)


def _inuse_group_dashboards(data: Dict[str, Any], group_name: str, skip_ids,
                            kind=None) -> List[str]:
    """Dashboards in *data* bound to the custom group *group_name* (a
    resource of *kind*): a built one carries the export token of that
    resource, an unbuilt one lists it among the resources it waits to bind."""
    out: List[str] = []
    for d in data["dashboards"]:
        if d["id"] in skip_ids:
            continue
        if d["unbuilt"]:
            hit = any(n == group_name and _inuse_same_kind(kind, a, r)
                      for n, a, r in d["pending"])
        else:
            hit = any(t in d["text"] and _inuse_same_kind(kind, a, r)
                      for t, a, r in d["tokens"].get(group_name, ()))
        if hit:
            out.append(f"dashboard '{d['name']}'")
    return out


def _inuse_group_kind(groups, group_id: str):
    """``(adapter kind, resource kind)`` of the group in the list, or None."""
    gid = str(group_id).strip().lower()
    for g in groups:
        if str(g.get("id") or "").strip().lower() == gid:
            key = g.get("resourceKey") or {}
            return (str(key.get("adapterKindKey") or ""), str(key.get("resourceKindKey") or ""))
    return None


def _inuse_mentions(value, needles) -> bool:
    """True when any string anywhere in *value* equals one of *needles*."""
    if isinstance(value, str):
        return value in needles
    if isinstance(value, dict):
        return any(_inuse_mentions(v, needles) for v in value.values())
    if isinstance(value, list):
        return any(_inuse_mentions(v, needles) for v in value)
    return False


def _inuse_group_rest_referrers(groups, policies: Dict[str, str], group_id: str,
                                group_name: str, removing_names) -> List[str]:
    """The policy assigned to the group, and every other custom group (not
    in *removing_names*) whose membership definition names it or its id."""
    out: List[str] = []
    gid = str(group_id).strip().lower()
    needles = {group_name, gid, str(group_id)}
    for g in groups:
        this_id = str(g.get("id") or "").strip().lower()
        name = str((g.get("resourceKey") or {}).get("name") or "")
        if this_id == gid:
            pid = g.get("policy")
            if pid:
                out.append(f"policy '{policies.get(str(pid), str(pid))}'")
            continue
        if name in removing_names:
            continue
        if _inuse_mentions(g.get("membershipDefinition"), needles):
            out.append(f"custom group '{name}'")
    return out


def _inuse_skip_ids(ctx: Dict) -> set:
    """Dashboard ids this run has verified gone (re-listed after the
    delete). Nothing is excused for being listed for removal."""
    return set(ctx.get("gone_ids") or ())


def _inuse_data(ctx: Dict, listed_dashboards=None) -> Dict[str, Any]:
    """The export for this bundle's in-use checks, taken once per bundle.
    *listed_dashboards* (the UI listing) must all be in it. Raises on any
    doubt; the caller leaves the objects in place."""
    data = ctx.get("inuse_data")
    if data is None:
        data = _inuse_read_export(ctx["client"].export_zip(
            _INUSE_EXPORT_SCOPE, _INUSE_EXPORT_TYPES, "in-use check export",
            _INUSE_EXPORT_TIMEOUT_S))
        data["now_ms"] = ctx["client"].server_time_ms()
        ctx["inuse_data"] = data
    if listed_dashboards is not None:
        have = {d["id"] for d in data["dashboards"]}
        missing = [str(d.get("name") or d.get("id")) for d in listed_dashboards
                   if d.get("id") and str(d["id"]).strip().lower() not in have]
        if missing:
            raise ValueError(f"the content export is not whole: {len(missing)} dashboard(s) "
                             f"the UI lists are not in it ({', '.join(missing[:3])}"
                             f"{', ...' if len(missing) > 3 else ''})")
    return data


_INUSE_FORCE_HINT = "use --force to delete without this check"


def _inuse_view_blocks(ctx: Dict, found: List[Tuple[str, str]]) -> Dict[str, str]:
    """``{view name: why it is left}`` for the views in *found* ``[(name,
    id)]`` that must not be deleted. Empty with --force."""
    if ctx.get("force") or not found:
        return {}
    try:
        data = _inuse_data(ctx, ctx["ui_client"].list_dashboards())
    except Exception as exc:  # noqa: BLE001 - fail closed
        why = (f"the in-use check could not be completed ({_one_line(str(exc))}), so nothing "
               f"shows it is unused; run the uninstall again, or {_INUSE_FORCE_HINT}")
        return {name: why for name, _ in found}
    skip = _inuse_skip_ids(ctx)
    recent, stalled = _inuse_unbuilt(data, skip, data.get("now_ms"))
    if recent:
        why = (f"{len(recent)} dashboard(s) imported in the last "
               f"{_INUSE_BUILD_WINDOW_S // 60} minutes have not finished building "
               f"({_mat_quoted(recent)}), and the views an unbuilt dashboard uses cannot be "
               f"read; run the uninstall again once they have built (about 12 minutes "
               f"after an import, or open each once in the UI), or {_INUSE_FORCE_HINT}")
        return {name: why for name, _ in found}
    if stalled:
        print(f"  NOTE  in-use check: {len(stalled)} dashboard(s) never finished building "
              f"and cannot be read ({_mat_quoted(stalled)}); a view one of them uses is "
              f"not detected")
    out: Dict[str, str] = {}
    for name, view_id in found:
        users = _inuse_view_referrers(data, view_id, skip)
        if users:
            out[name] = (f"still used by {', '.join(users)}, which this uninstall does not "
                         f"remove; {_INUSE_FORCE_HINT}")
    return out


def _inuse_group_blocks(ctx: Dict, found: List[Tuple[str, str]]) -> Dict[str, str]:
    """``{group name: why it is left}`` for the custom groups in *found*
    ``[(name, id)]`` that must not be deleted. Empty with --force."""
    if ctx.get("force") or not found:
        return {}
    try:
        groups = ctx["client"].list_custom_groups_with_policy()
        policies = ctx["client"].list_policy_names()
        data = _inuse_data(ctx)
    except Exception as exc:  # noqa: BLE001 - fail closed
        why = (f"the in-use check could not be completed ({_one_line(str(exc))}), so nothing "
               f"shows it is unused; run the uninstall again, or {_INUSE_FORCE_HINT}")
        return {name: why for name, _ in found}
    skip = _inuse_skip_ids(ctx)
    # To a fixpoint: a group that is left stops being "removed by this
    # run", so a group its rules name is then still in use, and is left
    # too. Repeated until a round leaves no further group.
    removing = {name for name, _ in found}
    out: Dict[str, str] = {}
    changed = True
    while changed:
        changed = False
        for name, gid in found:
            if name in out:
                continue
            users = (_inuse_group_rest_referrers(groups, policies, gid, name, removing)
                     + _inuse_group_dashboards(data, name, skip, _inuse_group_kind(groups, gid)))
            if users:
                out[name] = (f"still used by {', '.join(users)}, which this uninstall does "
                             f"not remove; {_INUSE_FORCE_HINT}")
                removing.discard(name)
                changed = True
    return out


# ---------------------------------------------------------------------------
# Registry helpers: detection predicates using the new manifest_key pattern
# ---------------------------------------------------------------------------

def _bundle_has_key(bundle: Dict, manifest_key: str) -> bool:
    """True if the bundle manifest has the given content key AND its file exists."""
    manifest = bundle["manifest"]
    content = manifest.get("content") or {}
    section = content.get(manifest_key)
    if not section:
        return False
    rel = section.get("file", "")
    if not rel:
        return False
    return (bundle["dir"] / rel).exists()


def _bundle_runs_entry(bundle: Dict, entry: Dict) -> bool:
    """True if this registry entry's install step runs for the bundle: it
    has an install function and the bundle carries its manifest key or one
    of its also_keys."""
    if entry["install_fn"] is None or entry["manifest_key"] is None:
        return False
    keys = (entry["manifest_key"],) + tuple(entry.get("also_keys") or ())
    return any(_bundle_has_key(bundle, k) for k in keys)


def _bundle_uninstall_names(bundle: Dict, content_type: str) -> List[str]:
    """Return the list of names to uninstall for a given content type."""
    content = bundle["manifest"].get("content") or {}
    section = content.get(content_type) or {}
    return [item["name"] for item in (section.get("items") or []) if item.get("name")]


# Registry: sorted by install_order at run time (list position is not the order).
# Install order: supermetrics 1, customgroups 1.5, views+dashboards 2, sm_enable 3,
# builtin_metric_enables 3.5, reports 5, symptoms 6, alerts 7. install.ps1 must
# match (tests/test_installer_install_order.py).
# To add a new content type, append an entry here.  No other changes needed.
_CONTENT_REGISTRY: List[Dict] = [
    {
        "content_type": "supermetrics",
        "manifest_key": "supermetrics",
        "install_label": "Importing super metrics...",
        "install_fn": _install_supermetrics,
        "install_order": 1,
        "uninstall_label": "Deleting super metric(s)...",
        "uninstall_fn": _uninstall_supermetrics,
        "uninstall_order": 40,
        "needs_ui": False,
    },
    {
        "content_type": "views_and_dashboards",  # synthetic: triggered by dashboards key
        "manifest_key": "dashboards",
        # Or by views alone: a bundle with views and no dashboard.
        "also_keys": ("views",),
        "install_label": "Importing view + dashboard...",
        "install_fn": _install_dashboards,
        "install_order": 2,
        "uninstall_label": None,
        "uninstall_fn": None,
        "uninstall_order": None,
        "needs_ui": False,
    },
    {
        "content_type": "sm_enable",  # synthetic: triggered by supermetrics key
        "manifest_key": "supermetrics",
        "install_label": "Enabling super metrics on Default Policy...",
        "install_fn": _install_sm_enable,
        "install_order": 3,
        "uninstall_label": None,
        "uninstall_fn": None,
        "uninstall_order": None,
        "needs_ui": False,
    },
    {
        "content_type": "builtin_metric_enables",
        "manifest_key": "builtin_metric_enables",
        "install_label": "Enabling built-in metric(s) on Default Policy...",
        "install_fn": _install_builtin_metric_enables,
        "install_order": 3.5,  # after sm_enable (3), before reports (5)
        # Uninstall prints a console note but does NOT disable built-in metrics:
        # Default Policy is shared state; other bundles or the operator may rely
        # on the same metric.  A future --revert-metric-enables flag can add the
        # disable path if explicitly requested.
        "uninstall_label": "Noting built-in metric(s) enabled by this bundle...",
        "uninstall_fn": _uninstall_builtin_metric_enables_note,
        "uninstall_order": 45,  # after custom group uninstall (38) and SM uninstall (40)
        "needs_ui": False,
    },
    {
        "content_type": "customgroups",
        "manifest_key": "customgroups",
        "install_label": "Upserting custom group(s)...",
        "install_fn": _install_customgroups,
        # 1.5: after super metrics (1), which a group rule may reference, and
        # BEFORE dashboards (2). A View widget pinned to a helper custom group
        # binds the pin by display name at dashboard import, so the group must
        # already exist or the dashboard stays deferred (#302). Matches the
        # factory syncer, which creates groups first.
        "install_order": 1.5,
        "uninstall_label": "Deleting custom group(s)...",
        "uninstall_fn": _uninstall_customgroups,
        # 38: before super metrics (40), the reverse of install, as the
        # factory syncer uninstalls (reverse sync_order).
        "uninstall_order": 38,
        "needs_ui": False,
    },
    {
        "content_type": "reports",
        "manifest_key": "reports",
        "install_label": "Importing report definition(s)...",
        "install_fn": _install_reports,
        "install_order": 5,
        "uninstall_label": None,
        "uninstall_fn": None,
        "uninstall_order": None,
        "needs_ui": False,
        # Uninstall is handled by a separate uninstall-only registry entry below.
    },
    {
        "content_type": "symptoms",
        "manifest_key": "symptoms",
        "install_label": "Upserting symptom definition(s)...",
        "install_fn": _install_symptoms,
        "install_order": 6,
        "uninstall_label": "Deleting symptom definition(s)...",
        "uninstall_fn": _uninstall_symptoms,
        "uninstall_order": 55,
        "needs_ui": False,
    },
    {
        "content_type": "alerts",
        "manifest_key": "alerts",
        # Or by recommendations alone: they install in this step, before the
        # alerts that attach them (issue #393).
        "also_keys": ("recommendations",),
        "install_label": "Upserting alert definition(s)...",
        "install_fn": _install_alerts,
        "install_order": 7,
        "uninstall_label": "Deleting alert definition(s)...",
        "uninstall_fn": _uninstall_alerts,
        "uninstall_order": 35,
        "needs_ui": False,
    },
    {
        "content_type": "recommendations",
        "manifest_key": None,    # uninstall-only; installed by the alerts step
        "install_label": None,
        "install_fn": None,
        "install_order": None,
        "uninstall_label": "Deleting recommendation(s)...",
        "uninstall_fn": _uninstall_recommendations,
        # 36: straight after the alerts (35) that used them; the instance
        # refuses a recommendation an alert still uses.
        "uninstall_order": 36,
        "needs_ui": False,
    },
    # Uninstall-only entries for dashboards, reports, and views (reverse of install):
    # Order: dashboards first (10), then reports (15, since reports reference views),
    # then views (20). All require the admin UI session via SPA Ext.Direct.
    {
        "content_type": "dashboards",
        "manifest_key": None,    # uninstall-only; no install predicate
        "install_label": None,
        "install_fn": None,
        "install_order": None,
        "uninstall_label": "Deleting dashboard(s)...",
        "uninstall_fn": _uninstall_dashboards,
        "uninstall_order": 10,
        "needs_ui": True,
    },
    {
        "content_type": "reports",
        "manifest_key": None,    # uninstall-only; install is handled above
        "install_label": None,
        "install_fn": None,
        "install_order": None,
        "uninstall_label": "Deleting report definition(s)...",
        "uninstall_fn": _uninstall_reports,
        "uninstall_order": 15,
        "needs_ui": True,
    },
    {
        "content_type": "views",
        "manifest_key": None,
        "install_label": None,
        "install_fn": None,
        "install_order": None,
        "uninstall_label": "Deleting view(s)...",
        "uninstall_fn": _uninstall_views,
        "uninstall_order": 20,
        "needs_ui": True,
    },
]


# ---------------------------------------------------------------------------
# Per-bundle install / uninstall
# ---------------------------------------------------------------------------

def _install_one_bundle(bundle: Dict, global_ctx: Dict, step_base: int,
                        total_steps: int) -> Tuple[int, List[str], List[str]]:
    """Install one bundle.  Returns (steps_used, warnings, advisories).

    ``warnings`` fail the install (exit 2).  ``advisories`` do not: they
    are things the operator must SEE but that did not break anything,
    e.g. an import that finished without changing existing content.
    They are printed as a trailer in BOTH summary branches so the last
    line an operator reads is never an unqualified "all successful"
    while a WARN above it says content was not updated.
    """
    manifest = bundle["manifest"]
    bundle_dir = bundle["dir"]
    name = _bundle_display_name(bundle)

    active = [e for e in _CONTENT_REGISTRY if _bundle_runs_entry(bundle, e)]
    active.sort(key=lambda e: e["install_order"])

    warnings: List[str] = []
    advisories: List[str] = []
    ctx: Dict = {
        **global_ctx,
        "bundle_dir": bundle_dir,
        "manifest": manifest,
        "warnings": warnings,
        "advisories": advisories,
        "names": [],
    }

    step = step_base
    for entry in active:
        step += 1
        _step(step, total_steps, f"[{name}] {entry['install_label']}")
        entry["install_fn"](ctx)

    return step - step_base, warnings, [f"[{name}] {a}" for a in advisories]


#: The content types that can use a view or a custom group. A run removes
#: these for EVERY selected bundle before it checks any view or custom
#: group for use (issue #396): a dashboard of a later bundle is excused as
#: a referrer only by being gone, never by being listed for removal (its
#: delete can be refused, and the view it shows would already be deleted).
_UNINSTALL_REFERRER_TYPES = ("dashboards", "reports")


def _uninstall_one_bundle(bundle: Dict, global_ctx: Dict, step_base: int,
                          total_steps: int, phase: Optional[str] = None) -> Tuple[int, List[str]]:
    """Uninstall one bundle.  Returns (steps_used, warnings).

    *phase* ``"referrers"`` runs only the dashboard and report steps,
    ``"rest"`` every other step, None all of them in order."""
    manifest = bundle["manifest"]
    name = _bundle_display_name(bundle)

    active = [
        e for e in _CONTENT_REGISTRY
        if e["uninstall_fn"] is not None
        and e["uninstall_order"] is not None
        and _bundle_uninstall_names(bundle, e["content_type"])
        and (phase is None
             or (e["content_type"] in _UNINSTALL_REFERRER_TYPES) == (phase == "referrers"))
    ]
    active.sort(key=lambda e: e["uninstall_order"])

    warnings: List[str] = []
    ctx: Dict = {
        **global_ctx,
        "bundle_dir": bundle["dir"],
        "manifest": manifest,
        "warnings": warnings,
        "names": [],
    }
    # Shared with global_ctx (same list) so the closing line counts every
    # bundle's removals; a caller without one gets its own.
    ctx.setdefault("removed", [])

    step = step_base
    for entry in active:
        names = _bundle_uninstall_names(bundle, entry["content_type"])
        if not names:
            continue
        step += 1
        label = entry["uninstall_label"].replace("...", f" ({len(names)})...")
        _step(step, total_steps, f"[{name}] {label}")
        ctx["names"] = names
        entry["uninstall_fn"](ctx)

    return step - step_base, warnings


# ---------------------------------------------------------------------------
# Install flow
# ---------------------------------------------------------------------------
def _run_install(args: argparse.Namespace, host: str, user: str,
                 auth_source: str, password: str, verify_ssl: bool,
                 selected_bundles: List[Dict]) -> None:

    # Count active entries per bundle for total step count
    total_content_steps = 0
    for bundle in selected_bundles:
        total_content_steps += sum(
            1 for e in _CONTENT_REGISTRY if _bundle_runs_entry(bundle, e))

    TOTAL_STEPS = 3 + total_content_steps   # auth + marker + owner + content
    print(f"\nInstalling {len(selected_bundles)} bundle(s) onto {host}...")

    client = Client(host, user, password, auth_source, verify_ssl)
    step = 0

    step += 1
    _step(step, TOTAL_STEPS, f"Authenticating as {user}@{host} (auth: {auth_source}) ...")
    client.authenticate()
    _ok("Authenticated")

    step += 1
    _step(step, TOTAL_STEPS, "Discovering instance marker filename...")
    marker = client.discover_marker_filename()
    _ok(f"Marker: {marker}")

    step += 1
    _step(step, TOTAL_STEPS, "Resolving current user ID...")
    owner_id = client.get_current_user()["id"]
    _ok(f"Owner user ID: {owner_id}")

    # Before anything is imported: a widget type this instance's version
    # cannot import loses every dashboard in the import (issue #199).
    _preflight_widget_floors(client, selected_bundles)
    # And a report feature this version refuses loses its template (#369).
    report_feature_version = _preflight_report_features(client, selected_bundles)
    # And an 8.x instance whose every license expired drops super metrics,
    # views and reports while reporting the import finished.
    license_hint, license_note = _preflight_license(
        client, selected_bundles, bool(getattr(args, "ignore_expired_license", False)))

    global_ctx: Dict = {
        "client": client,
        "ui_client": None,
        "marker": marker,
        "owner_id": owner_id,
        "username": client._user,
        "args": args,
        "force": False,
        # Shared by every bundle's ctx (a shallow copy keeps this list).
        "imported_dashboards": [],
        # (read, version) from the report feature preflight (issue #369).
        "report_feature_version": report_feature_version,
        # False when the instance is known not to be 8.x (no 8.18.7 hint).
        "license_hint": license_hint,
        # Every NOT CONFIRMED verdict of the run (_record_unconfirmed); the
        # summary's wording keys on this, never on the attention text.
        "unconfirmed": [],
    }

    all_warnings: List[str] = []
    all_advisories: List[str] = [license_note] if license_note else []
    for bundle in selected_bundles:
        used, warnings, advisories = _install_one_bundle(
            bundle, global_ctx, step, TOTAL_STEPS
        )
        step += used
        all_warnings.extend(warnings)
        all_advisories.extend(advisories)

    mat_warnings, mat_notes = _report_materialization(
        client, global_ctx["imported_dashboards"], args, owner_id=owner_id
    )
    all_warnings.extend(mat_warnings)
    unconfirmed = bool(global_ctx["unconfirmed"])

    def _print_advisories() -> None:
        """Trailer printed in BOTH summary branches.

        Without it, a run whose dashboard import changed nothing ends on
        "Done. All content installed successfully.", which is the
        reports-green-while-broken defect this check exists to kill,
        relocated to the summary. The last line is what an operator
        remembers. Advisories never touch the exit code.
        """
        if mat_notes:
            print()
            print(_mat_notes_heading(mat_notes))
            for a in mat_notes:
                print(f"  {'NOTE' if a.startswith(_MAT_PENDING_PREFIX) else 'ATTENTION'}  {a}")
        if not all_advisories:
            return
        print()
        print(f"{len(all_advisories)} item(s) need attention "
              f"{_attention_heading(unconfirmed)}:")
        for a in all_advisories:
            print(f"  ATTENTION  {a}")

    print()
    # Materialization lines are classified by their prefix, never by the
    # substring test below: a dashboard or resource name containing
    # "enable" or "resolve" must not read as a super metric enable failure.
    enable_warnings = [
        w for w in all_warnings
        if not w.startswith("MATERIALIZATION ")
        and ("enable" in w.lower() or "resolve" in w.lower())
    ]
    other_warnings = [w for w in all_warnings if w not in enable_warnings]
    if enable_warnings or other_warnings:
        total = len(enable_warnings) + len(other_warnings)
        # An error-severity import shortfall (W4): the content is not on the
        # instance and will not appear, so the run must not end on the
        # "expected, refresh after ~5 minutes" note; it ends on what was lost.
        lost = [w for w in other_warnings if w.startswith(_SHORTFALL_PREFIX)]
        print(f"Done with {total} warning(s):")
        for w in enable_warnings + other_warnings:
            print(f"  {'ERROR' if w in lost else 'WARN'}  {w}")
        if enable_warnings:
            print("Content was imported but one or more super metrics could not be enabled.")
        print()
        if not lost:
            print("NOTE: VCF Operations needs roughly 5 minutes to finish ingesting and")
            print("configuring imported content. Until that completes:")
            print("  - Dashboards may render with empty widgets")
            print("  - View columns may show 'No data'")
            print("  - Newly enabled super metrics will report no values")
            print("This is expected. Refresh after ~5 minutes.")
        _print_advisories()
        for line in _lost_import_lines(lost):
            print(line)
        sys.exit(2)
    else:
        if all_advisories or mat_notes:
            # N-18: not "below". The 5-minute NOTE block prints between
            # this line and the advisories, so the list is seven lines
            # away, not immediately under. The ordering is deliberate
            # (NOTE is boilerplate, the advisory is the delta and must be
            # the last thing the operator reads), so the wording moves.
            print(_attention_done_line(unconfirmed))
        else:
            print("Done. All content installed successfully.")
        print()
        print("NOTE: VCF Operations needs roughly 5 minutes to finish ingesting and")
        print("configuring imported content. Until that completes:")
        print("  - Dashboards may render with empty widgets")
        print("  - View columns may show 'No data'")
        print("  - Newly enabled super metrics will report no values")
        print("This is expected. Refresh after ~5 minutes.")
        _print_advisories()


def _attention_heading(unconfirmed: bool) -> str:
    """The attention list's heading. When an import was NOT CONFIRMED
    (*unconfirmed*, the run's verdict, not its text) the installer does not
    know whether something failed, so it does not say nothing did."""
    if unconfirmed:
        return "(no failure was reported, but these need a look)"
    return "(nothing failed, but these need a look)"


def _attention_done_line(unconfirmed: bool) -> str:
    """The closing line of a run with an attention list and no failure."""
    if unconfirmed:
        return ("Done. No failure was reported, but not every import is "
                "confirmed; see the attention list at the end of this output.")
    return "Done. No failures, but see the attention list at the end of this output."


# ---------------------------------------------------------------------------
# Uninstall flow
# ---------------------------------------------------------------------------
def _run_uninstall(args: argparse.Namespace, host: str, user: str,
                   auth_source: str, password: str, verify_ssl: bool,
                   selected_bundles: List[Dict]) -> None:
    force = args.force

    # Determine if any bundle needs UI session (dashboards/views/reports).
    needs_ui = any(
        e["needs_ui"] and e["uninstall_fn"] is not None
        and _bundle_uninstall_names(bundle, e["content_type"])
        for bundle in selected_bundles
        for e in _CONTENT_REGISTRY
    )

    # Admin guard is enforced in main() before credentials are prompted.
    # _run_uninstall trusts that user=="admin" when needs_ui is True.

    # Count total uninstall steps
    total_content_steps = 0
    for bundle in selected_bundles:
        for e in _CONTENT_REGISTRY:
            if e["uninstall_fn"] is not None and e["uninstall_order"] is not None:
                if _bundle_uninstall_names(bundle, e["content_type"]):
                    total_content_steps += 1

    n_steps = 1 + total_content_steps
    if needs_ui:
        n_steps += 2  # ui_auth + ui_logout

    print(f"\nUninstalling {len(selected_bundles)} bundle(s) from {host}...")
    if force:
        print("(--force: views and custom groups are deleted without the in-use check)")
    print("Content to remove:")
    for bundle in selected_bundles:
        bname = _bundle_display_name(bundle)
        print(f"  Bundle: {bname}")
        for e in _CONTENT_REGISTRY:
            if e["uninstall_fn"] is not None and e["uninstall_order"] is not None:
                names = _bundle_uninstall_names(bundle, e["content_type"])
                if names:
                    print(f"    {e['content_type'].capitalize()} ({len(names)}): {', '.join(names)}")

    # Check that any bundle has something to remove
    has_anything = any(
        _bundle_uninstall_names(bundle, e["content_type"])
        for bundle in selected_bundles
        for e in _CONTENT_REGISTRY
        if e["uninstall_fn"] is not None
    )
    if not has_anything:
        print("  (nothing to remove -- bundles contain no removable content)")
        sys.exit(0)

    warnings_all: List[str] = []
    step = 0

    suite_client = Client(host, user, password, auth_source, verify_ssl)
    ui_client = UIClient(host, user, password, auth_source, verify_ssl)

    step += 1
    _step(step, n_steps, f"Authenticating as {user}@{host} (auth: {auth_source}) ...")
    suite_client.authenticate()
    _ok("Authenticated")

    if needs_ui:
        step += 1
        _step(step, n_steps, "Starting UI session (for dashboard/view/report delete)...")
        ui_client.login()
        _ok("UI session established")

    global_ctx: Dict = {
        "client": suite_client,
        "ui_client": ui_client if needs_ui else None,
        "marker": None,
        "owner_id": None,
        "args": args,
        "force": force,
        # Every item this run removed (shared by every bundle's ctx).
        "removed": [],
        # Every item deliberately left on the instance (exit 3).
        "kept": [],
        # Dashboard ids this run has verified gone (in-use check).
        "gone_ids": set(),
    }

    # Everything from the login on runs under try/finally: an open /ui/
    # session holds the account's slot (the next login answers
    # concurrentSessionDetected), so every way out, an unhandled error, a
    # fatal exit and Ctrl-C included, logs out and says how that went.
    try:
        # Every bundle's dashboards and reports first, then everything
        # else: see _UNINSTALL_REFERRER_TYPES.
        for phase in ("referrers", "rest"):
            for bundle in selected_bundles:
                used, warnings = _uninstall_one_bundle(bundle, global_ctx, step, n_steps, phase)
                step += used
                warnings_all.extend(warnings)
    finally:
        if needs_ui:
            # Always the last step, also when an error cut the deletes short.
            _step(n_steps, n_steps, "Closing UI session...")
            _report_ui_logout(ui_client.logout(), user, host)

    kept = global_ctx["kept"]
    print()
    if kept and not [w for w in warnings_all if not _NOT_FOUND_RE.match(w)]:
        # Nothing failed, but something listed is still there on purpose.
        lead = "NOTHING REMOVED: " if not global_ctx["removed"] else ""
        print(f"Done. {lead}{len(kept)} item(s) were deliberately left on the instance "
              f"(removed {len(global_ctx['removed'])}):")
        for k in kept:
            print(f"  KEPT  {k}")
        sys.exit(3)
    if warnings_all:
        # By the "<Type> not found: " prefix, never a substring: a failure
        # line quoting a content name that contains "not found" must not
        # read as already absent and exit 0 (issue #378).
        not_found = [w for w in warnings_all if _NOT_FOUND_RE.match(w)]
        real_failures = [w for w in warnings_all if not _NOT_FOUND_RE.match(w)]
        if real_failures:
            print(f"Done with errors ({len(real_failures)} delete failure(s)):")
            for w in real_failures:
                print(f"  WARN  {w}")
            for k in kept:
                print(f"  KEPT  {k}")
            if not_found:
                print(f"  ({len(not_found)} item(s) were already absent)")
            sys.exit(2)
        else:
            print(_uninstall_absent_line(len(global_ctx["removed"]), len(not_found)))
    else:
        print("Done. All content removed successfully.")


#: The consequence of a /ui/ session that was not confirmed closed.
_UI_LOGOUT_UNCONFIRMED = (
    "the UI logout was not confirmed (no HTTP 302 from /ui/login.action?"
    "mainAction=logout on {host}). The session may still be open: until the "
    "console times it out, UI logins as {user!r} may be refused "
    "(concurrentSessionDetected), and so may the next uninstall. If that "
    "happens, wait for the session timeout or end the session from the UI.")


def _report_ui_logout(confirmed: bool, user: str, host: str) -> None:
    """The closing line of the UI session: OK only when the logout was
    confirmed, else a WARNING naming the consequence."""
    if confirmed:
        _ok("UI session closed")
    else:
        print("WARNING: " + _UI_LOGOUT_UNCONFIRMED.format(host=host, user=user))


def _uninstall_absent_line(removed: int, not_found: int) -> str:
    """The closing line of an uninstall with no failure and some items not
    found: never "all already absent" when this run removed something."""
    if removed:
        return (f"Done. Removed {removed} item(s); {not_found} item(s) were "
                f"already absent (not found).")
    return f"Done. All targeted content was already absent ({not_found} item(s) not found)."


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(
        description="Install or uninstall VCF Content Factory bundles.\n"
                    "Run with no arguments for interactive install prompts.\n"
                    "Use --uninstall to remove all content these bundles installed.\n"
                    "Note: Uninstall requires the 'admin' account for dashboard/view cleanup.")
    ap.add_argument("--install", action="store_true",
                    help="Install mode (default when no mode flag is given)")
    ap.add_argument("--uninstall", action="store_true",
                    help="Uninstall mode: delete all content in selected bundles from the instance")
    ap.add_argument("--force", action="store_true",
                    help="With --uninstall: skip the in-use check on views and custom "
                         "groups (issue #396) and delete a third-party bundle's "
                         "recommendation even when its key is a stock key. Without it, a "
                         "view or custom group other content still uses is left in place "
                         "and named, and the uninstall exits 3")
    ap.add_argument("--host",
                    default=os.environ.get("VCFOPS_HOST"),
                    help="VCF Ops hostname or IP (env: VCFOPS_HOST)")
    ap.add_argument("--user",
                    default=os.environ.get("VCFOPS_USER"),
                    help="VCF Ops username (env: VCFOPS_USER)")
    ap.add_argument("--password",
                    default=os.environ.get("VCFOPS_PASSWORD"),
                    help="VCF Ops password (env: VCFOPS_PASSWORD)")
    ap.add_argument("--auth-source",
                    default=os.environ.get("VCFOPS_AUTH_SOURCE", ""),
                    help="Auth source: 'local' or a domain name like corp.example.com "
                         "(env: VCFOPS_AUTH_SOURCE, default: Local)")
    ap.add_argument("--skip-ssl-verify", action="store_true",
                    default=(os.environ.get("VCFOPS_VERIFY_SSL", "true").lower() == "false"),
                    help="Disable TLS certificate verification (lab use only)")
    ap.add_argument("--skip-enable", action="store_true",
                    help="(install mode) Skip enabling super metrics on Default Policy")
    ap.add_argument("--ignore-expired-license", action="store_true",
                    help="On an instance whose every license reads as expired, "
                         "import anyway (a warning instead of a refusal); the "
                         "import result then decides")
    ap.add_argument("--skip-materialization-check", action="store_true",
                    help="(install mode) Skip the post-import check that each dashboard "
                         "finished building (one dashboard export plus an adapter-kind "
                         "read). Default: check, and exit 2 when a dashboard waits on "
                         "an adapter that is not installed.")
    ap.add_argument("--materialization-wait", type=int, default=None, metavar="SECONDS",
                    help="(install mode) Seconds to wait before the one re-check of "
                         "dashboards still building (default 180, or "
                         "VCFCF_MATERIALIZATION_WAIT_S; capped at 900; 0 reports at once). "
                         "The server builds imported dashboards on a job that runs roughly "
                         "every 10 minutes, so 720 waits one out; a dashboard still "
                         "building after the wait is a NOTE (MATERIALIZATION PENDING), "
                         "not a failure")
    args = ap.parse_args()

    if args.uninstall and args.install:
        _die("--install and --uninstall are mutually exclusive.")
    if args.force and not args.uninstall:
        _die("--force is only valid with --uninstall.")

    # Discover bundles before prompting for credentials.
    bundles = _discover_bundles()
    if not bundles:
        _die("No bundles found. Expected bundles/<slug>/bundle.json or a legacy content/ directory.")

    mode = "uninstall" if args.uninstall else "install"
    selected = _select_bundles(bundles, mode)
    _print_selection_summary(selected, mode)

    # Early admin-guard: if any selected bundle requires the UI session
    # (dashboards/views/reports), check the user before prompting for
    # credentials or printing any further output.  When the user is already
    # known from --user / VCFOPS_USER, this fires immediately after bundle
    # selection so the operator sees the error before any credential prompts.
    # When the user is not yet known (interactive), the check is deferred to
    # after _prompt_credentials below.
    if args.uninstall:
        _ui_needed = any(
            e["needs_ui"] and e["uninstall_fn"] is not None
            and _bundle_uninstall_names(bundle, e["content_type"])
            for bundle in selected
            for e in _CONTENT_REGISTRY
        )
        if _ui_needed and args.user and args.user != "admin":
            print(
                "ERROR: Dashboard, view, and report uninstall requires the 'admin' account.\n"
                "       VCF Ops locks imported content to admin ownership. Only the\n"
                "       admin user's UI session can delete them.\n"
                "       Re-run with --user admin (or set VCFOPS_USER=admin).",
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        _ui_needed = False

    cred_mode = "uninstaller" if args.uninstall else "installer"
    host, user, auth_source, password, skip_ssl = _prompt_credentials(args, cred_mode)

    # Post-credentials admin guard: covers the interactive case where user
    # was not set via --user / VCFOPS_USER and was entered at the prompt.
    if args.uninstall and _ui_needed and user != "admin":
        print(
            "ERROR: Dashboard, view, and report uninstall requires the 'admin' account.\n"
            "       VCF Ops locks imported content to admin ownership. Only the\n"
            "       admin user's UI session can delete them.\n"
            "       Re-run with --user admin (or set VCFOPS_USER=admin).",
            file=sys.stderr,
        )
        sys.exit(1)

    if skip_ssl:
        print("WARNING: TLS certificate verification disabled.")
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    verify_ssl = not skip_ssl

    if args.uninstall:
        _run_uninstall(args, host, user, auth_source, password, verify_ssl, selected)
    else:
        _run_install(args, host, user, auth_source, password, verify_ssl, selected)


if __name__ == "__main__":
    main()
