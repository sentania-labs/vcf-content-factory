"""Management pack install and uninstall via VCF Ops /ui/ session API.

Implements the two scripted flows using the /ui/ SPA Struts layer:
  - Install:   login → prepareFileUpload → upload → trigger install → poll → logout
  - Uninstall: login → getIntegrations → isUnremovable guard → remove → poll → logout

Both flows run through a single _UISession.  The former dual-session design
(_AdminSession for install, _UISession for uninstall) was eliminated after
knowledge/context/api-surface/pak_ui_upload_investigation.md §"Live-source findings (2026-04-16,
second pass)" confirmed that /ui/admin/services/solution/upload is a live
endpoint backed by the same Java handler as /admin/admin/services/solution/upload,
and that /ui/solution.action exposes the full install lifecycle mainAction surface
including getLatestInstalledSolutionStatuses.

Both flows use undocumented internal Struts endpoints; they are not part of
any public VCF Ops REST API contract.  All path handling mirrors what the
/ui/ SPA JavaScript client does.

PakId namespace split (important):
  - Upload response (install):  compressed, e.g. "BroadcomSecurityAdvisories-1016"
    Returned by the upload endpoint and used for install and status polling.
  - UI side (uninstall):        short/display form, e.g. "Broadcom Security Advisories"
    Returned by getIntegrations; required for the remove mainAction.
  The two forms are NOT interchangeable.  Passing the wrong form to remove
  returns {} silently and does nothing.  This module always looks up the
  correct form from the appropriate endpoint before issuing a mutating call.
  Switching from /admin/ to /ui/ for upload does NOT collapse this split —
  the upload endpoint returns the same compressed pakId regardless of which
  servlet context serves it.  See knowledge/context/api-surface/pak_ui_upload_investigation.md
  §"Upload response shape".

CREDENTIALS (primary env vars — matches the rest of the factory):
  VCFOPS_HOST          hostname or IP of the VCF Ops instance
  VCFOPS_USER          admin-privileged username
  VCFOPS_PASSWORD      password for VCFOPS_USER

BACKWARD COMPAT (old names still accepted, emit a deprecation warning):
  VCFOPS_ADMIN         → fallback for VCFOPS_USER  (deprecated)
  VCFOPS_ADMINPASSWORD → fallback for VCFOPS_PASSWORD  (deprecated)
"""
from __future__ import annotations

import functools
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, NamedTuple, Optional, Tuple

try:
    import requests
    import urllib3
except ImportError as _e:
    raise ImportError(
        "The 'requests' package is required for pak install/uninstall. "
        "Install it with: pip install requests"
    ) from _e

# ---------------------------------------------------------------------------
# Defaults
# ---------------------------------------------------------------------------
POLL_INTERVAL = 5          # seconds between status polls
POLL_TIMEOUT = 300         # uninstall: seconds before giving up
#: Install: seconds the CLI polls isPakInstalling before it stops waiting.
#: 1800 since 2026-10-26: compliance build 100 on devel_8_18 and devel_9_1
#: was still installing at the old 300 s and finished minutes later.  Devel
#: lines can be under contention.  Override: ``--install-timeout`` or
#: :data:`INSTALL_TIMEOUT_ENV`.  Subprocess wrappers that invoke
#: ``vcfcf_managementpacks install`` must set their own timeout HIGHER than
#: this plus the account read before the upload (normally seconds; about
#: 90 s if the Suite API stalls: one token request and two reads, 30 s
#: each), the account restart (a 300 s deadline, up to about 360 s if the
#: server rejects the session token in its last seconds: the client's
#: re-auth and retried call, 30 s each, run past it) and up to 900 s for
#: the dashboard checks, or they kill the CLI while the server is still
#: installing.
INSTALL_POLL_TIMEOUT = 1800
#: Environment override for :data:`INSTALL_POLL_TIMEOUT` (whole seconds, > 0).
INSTALL_TIMEOUT_ENV = "VCFCF_INSTALL_TIMEOUT_S"
#: Exit code when the poll ran out while the server still reported
#: ``isPakInstalling=true``: not a failure, the install is still running and
#: the post-install checks did not run.  Distinct from 1 (install failed),
#: 2 (usage) and 3 (installed, post-install check failed).
INSTALL_STILL_RUNNING_RC = 4
UPLOAD_POLL_INTERVAL = 3   # seconds between upload-progress polls
#: (connect, read) timeout in seconds for one /ui/solution.action request.
#: getIntegrations returns ~590 KB on a populated instance, so the read
#: allowance is generous; it exists so one hung socket cannot hold a poll or
#: verify loop forever (issue #235).  The read timeout bounds each socket
#: read, not the whole response: a server that trickles bytes can still run
#: longer, a server that goes silent cannot.
SOLUTION_ACTION_TIMEOUT: Tuple[float, float] = (10.0, 120.0)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _abort(msg: str) -> None:
    """Print a clear error to stderr and exit non-zero."""
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def _warn(msg: str) -> None:
    print(f"WARN: {msg}", file=sys.stderr)


def _info(msg: str) -> None:
    print(msg)


def resolve_install_timeout(requested: Optional[int] = None) -> int:
    """Install poll timeout in seconds: ``requested``, else
    :data:`INSTALL_TIMEOUT_ENV`, else :data:`INSTALL_POLL_TIMEOUT`.  An env
    value that is not a positive whole number warns and falls back to the
    default."""
    if requested is not None:
        return int(requested)
    raw = os.environ.get(INSTALL_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            value = 0
        if value > 0:
            return value
        _warn(
            f"{INSTALL_TIMEOUT_ENV}={raw!r} is not a positive number of "
            f"seconds; the install waits the default {INSTALL_POLL_TIMEOUT}s."
        )
    return INSTALL_POLL_TIMEOUT


#: Raw PAK Manager error key for a refused unsigned pak (CaSA
#: errors.properties; the product UI bundle has no translation for it).
UNSIGNED_PAK_ERROR_KEY = "unsigned_pak_installation.not.allowed"

#: Operator-facing explanation for the unsigned-pak gate (issue #216).
#: knowledge/context/investigations/2026-10-14-unsigned-pak-policy-9-1-1.md
UNSIGNED_PAK_BLOCKED_MSG = (
    "This VCF Operations cluster does not allow unsigned pak installation, "
    "and this pak is unsigned (every factory pak is). Fresh 9.0 and 9.1 "
    "installs ship with the setting off. To allow it:\n"
    "  1. Log in to https://<primary node>/admin as the built-in admin user.\n"
    "  2. Administrator Settings, Security Settings.\n"
    "  3. Click 'Activate Unsigned PAK Installation' (9.0: 'Enable Unsigned "
    "PAK Installation'). It is refused while any cluster node is down.\n"
    "  4. Re-run this install.\n"
    "This is a cluster-wide security control: it allows any unsigned pak, "
    "not only this one. The factory never changes it for you. You may turn "
    "it off again after the install. See Getting_Started.md, 'Installing "
    "paks: allow unsigned paks first'."
)


def _pak_is_signed(pak_path: Path) -> bool:
    """True when the pak carries a signature at its outer zip root.

    A signed pak has ``signature.mf`` and a non-empty ``signature.cert``
    beside manifest.txt (knowledge/context/mpb/mpb_pak_signing_chain.md).
    Factory paks carry neither.  Community paks (vCommunity) ship
    ``signature.mf`` with a zero-byte ``signature.cert`` and are unsigned,
    so an empty cert counts as unsigned.  An unreadable zip counts as
    unsigned; the manifest parse reports it.
    """
    try:
        with zipfile.ZipFile(pak_path) as zf:
            names = set(zf.namelist())
            if not {"signature.mf", "signature.cert"} <= names:
                return False
            return zf.getinfo("signature.cert").file_size > 0
    except (zipfile.BadZipFile, OSError):
        return False


def _parse_unsigned_policy(body: Dict[str, Any]) -> Optional[bool]:
    """Read ``isUnsignedPakInstallationAllowed`` from a getIntegrations reply.

    Returns True / False when the key is present (9.0 and 9.1), None when it
    is absent or unrecognisable.  8.18 has no such key and no cluster gate
    (it warns and asks for confirmation instead), so None means "no gate
    reported", never "refused" (issue #216, 8.18.7 recon 2026-10-15).
    """
    if "isUnsignedPakInstallationAllowed" not in body:
        return None
    val = body["isUnsignedPakInstallationAllowed"]
    if isinstance(val, bool):
        return val
    if isinstance(val, str) and val.strip().lower() in ("true", "false"):
        return val.strip().lower() == "true"
    return None


def _check_json_error(body: Dict[str, Any], context: str) -> None:
    """Raise RuntimeError if the response body contains an errorMsg key.

    Both /admin/ and /ui/ Struts handlers use the same convention:
      - success: {} or {... no errorMsg key ...}
      - failure: {"errorMsg": "<reason>"}
    NOTE: 'success: true' may be present even on failure (upload endpoint).
    """
    err = body.get("errorMsg")
    if err:
        raise RuntimeError(f"{context}: {err}")


def _resolve_credentials(
    host: Optional[str],
    user: Optional[str],
    password: Optional[str],
    profile: Optional[str] = None,
    auth_source: Optional[str] = None,
) -> Tuple[str, str, str, bool, "ProfileAuth"]:
    """Resolve host/user/password/verify_ssl from args then the active credential profile.

    Resolution order:
      1. Explicit CLI flags (--host / --user / --password) — highest priority.
      2. Active credential profile (VCFOPS_<PROFILE>_* env vars, resolved via
         --profile flag > VCFOPS_PROFILE env var > "devel" default).

    Returns (host, user, password, verify_ssl, auth).  Calls _abort() if any
    required value is missing after all sources are tried.

    ``auth`` (:class:`ProfileAuth`) is the auth source the /ui/ login, the
    account watch and the post-install checks all use (issue #318), chosen
    by :func:`vcfcf_common.ui_login.choose_auth_source` (review B1):
    ``auth_source`` (--auth-source) wins; a ``host`` (--host) that differs
    from the profile's host does not inherit the profile's source and gets
    ``Local``; otherwise the profile's VCFOPS_<PROFILE>_AUTH_SOURCE (also
    when only --user/--password are given); else ``Local``. ``auth.origin``
    says which, for the login line.

    verify_ssl reflects the profile's VCFOPS_<PROFILE>_VERIFY_SSL setting
    (parsed by resolve_profile_credentials — falsey values "false" / "0" /
    "no" / "off" all map to False).  The caller is responsible for combining
    this with any explicit --skip-ssl-verify CLI flag; the canonical merge is:
        effective_skip = skip_ssl_verify_flag or (not verify_ssl)
    which means the CLI flag can only force-skip, never force-verify.
    """
    from vcfcf_common._env import load_dotenv, resolve_profile_credentials
    load_dotenv()

    from vcfcf_common.ui_login import choose_auth_source

    # Resolve profile credentials as the fallback layer.
    profile_verify_ssl = True  # safe default: verify unless told otherwise
    profile_name = (profile or "").strip().lower()
    profile_source = ""
    try:
        creds = resolve_profile_credentials(profile, default="devel")
        profile_host = creds.host
        profile_user = creds.user
        profile_password = creds.password
        profile_verify_ssl = creds.verify_ssl
        profile_name = creds.profile_name
        # resolve_profile_credentials fills an unset AUTH_SOURCE with
        # "Local"; only a set variable is "from the profile" on the login line.
        if os.environ.get(f"VCFOPS_{profile_name.upper()}_AUTH_SOURCE", "").strip():
            profile_source = (creds.auth_source or "").strip()
    except ValueError as e:
        _warn(f"Could not resolve profile credentials: {e}")
        profile_host = profile_user = profile_password = ""
    source, origin = choose_auth_source(
        profile_source=profile_source,
        profile_var=(f"VCFOPS_{profile_name.upper()}_AUTH_SOURCE" if profile_name
                     else "the profile's AUTH_SOURCE"),
        profile_host=profile_host, host_flag=host, source_flag=auth_source)
    auth = ProfileAuth(source, profile_name, origin,
                       bool((host or "").strip() or (user or "").strip()
                            or (auth_source or "").strip()))

    # CLI flags override profile values.
    host = (host or "").strip() or profile_host
    user = (user or "").strip() or profile_user
    password = (password or "").strip() or profile_password

    missing = []
    if not host:
        missing.append("VCFOPS_DEVEL_HOST (or --host)")
    if not user:
        missing.append("VCFOPS_DEVEL_USER (or --user)")
    if not password:
        missing.append("VCFOPS_DEVEL_PASSWORD (or --password)")
    if missing:
        _abort(
            f"Missing required credentials: {', '.join(missing)}.\n"
            f"  Set them in .env or pass as CLI flags (--host, --user, --password).\n"
            f"  Use --profile to select a different credential profile."
        )

    return host, user, password, profile_verify_ssl, auth


class ProfileAuth(NamedTuple):
    """The auth source a run uses and the profile it came from (issue #318).
    ``origin``: where the source came from (``--auth-source``, the profile
    variable, or ``default``); ``overridden``: whether --host, --user or
    --auth-source was given. Carries no credential."""
    source: str
    profile: str
    origin: str = "default"
    overridden: bool = False

    @property
    def is_local(self) -> bool:
        from vcfcf_common.ui_login import is_local_source
        return is_local_source(self.source)

    @property
    def suite_source(self) -> str:
        """The Suite API ``authSource`` for this profile: ``Local`` for any
        local spelling, else the source name (never the UI id)."""
        from vcfcf_common.ui_login import suite_auth_source
        return suite_auth_source(self.source)



# Every session one install opens authenticates against the profile's auth
# source (issue #318): the /ui/ login resolves the source name to its id on
# the target (vcfcf_common.ui_login), and the account watch and the
# post-install checks pass the same name to the Suite API, so the watch runs
# exactly when the login it follows succeeded. A Local profile is unchanged.
def _watch_note(suite_source: str) -> str:
    """Added to the account watch's failure lines when the Suite API session
    is not Local: the source it used. Empty for Local."""
    return "" if suite_source == "Local" else f" (Suite API auth source {suite_source!r})"


def _source_label(auth: ProfileAuth) -> str:
    """`` (auth source 'ad' from VCFOPS_P_AUTH_SOURCE)`` on the login line:
    the source and where it came from, for a non-Local source or whenever
    --host, --user or --auth-source was given (review B1). A plain Local
    profile run prints nothing new."""
    if auth.is_local and not auth.overridden:
        return ""
    return f" (auth source {auth.source!r} from {auth.origin})"


# ---------------------------------------------------------------------------
# Manifest parsing (offline — no network)
# ---------------------------------------------------------------------------

def _parse_manifest_txt(pak_path: Path) -> Dict[str, str]:
    """Extract key=value pairs from manifest.txt inside a .pak zip file.

    Corresponds to knowledge/context/api-surface/pak_install_api_exploration.md pre-flight check:
    parse manifest before uploading to catch obviously-broken paks early.

    Returns a dict of all key=value pairs.  Raises RuntimeError on bad pak.
    """
    try:
        with zipfile.ZipFile(pak_path, "r") as zf:
            names = zf.namelist()
            # manifest.txt may be at root or inside a subdirectory
            manifest_names = [n for n in names if n == "manifest.txt"
                              or n.endswith("/manifest.txt")]
            if not manifest_names:
                raise RuntimeError(
                    f"manifest.txt not found in {pak_path.name}. "
                    f"Files present: {names[:20]}"
                )
            manifest_name = manifest_names[0]
            raw = zf.read(manifest_name).decode("utf-8", errors="replace")
    except zipfile.BadZipFile as e:
        raise RuntimeError(
            f"{pak_path.name} is not a valid zip/pak file: {e}"
        ) from e

    # Modern MPB-built paks (e.g. Rubrik, Synology) use JSON format;
    # legacy paks use key=value.  Both expose 'name' and 'version' at the
    # top level so the caller's manifest.get('name') / manifest.get('version')
    # works without any special-casing there.
    result: Dict[str, str] = {}
    if raw.strip().startswith("{"):
        # JSON manifest.txt (MPB >= some version)
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"manifest.txt in {pak_path.name} looks like JSON but could not "
                f"be parsed: {e}"
            ) from e
        # Flatten all top-level string/int/bool values to strings.
        # Also capture adapter_kinds (list) as a comma-joined string so
        # install_pak() can extract the expected adapterKind for post-
        # install verification without needing the raw parsed object.
        for k, v in parsed.items():
            if isinstance(v, (str, int, float, bool)):
                result[str(k)] = str(v)
            elif k == "adapter_kinds" and isinstance(v, list):
                result["adapter_kinds"] = ",".join(str(x) for x in v)
    else:
        # Legacy key=value manifest.txt
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, _, v = line.partition("=")
                result[k.strip()] = v.strip()
    return result


# ---------------------------------------------------------------------------
# UI session (/ui/ — ExtJS SPA, handles full pak lifecycle)
# ---------------------------------------------------------------------------

class _UISession:
    """Encapsulates authentication and request helpers for the /ui/ Struts context.

    This single session class drives the complete pak install + uninstall
    lifecycle.  It supersedes the former dual-session design where _AdminSession
    handled install and _UISession handled uninstall.

    AUTH PATTERN
    The /ui/ context is the main VCF Ops ExtJS SPA.  It uses a JSESSIONID scoped
    to /ui/ (separate from the /admin/ context).  The CSRF token comes from
    the shared login (vcfcf_common.ui_login): the OPS_SESSION cookie's
    csrfToken after GET /ui/index.action where that cookie is base64 JSON
    (through 9.1.1), else the secureToken of /ui/commonJS.action
    getApplicationGlobalData (9.1.2, where the cookie is opaque).

    CSRF is injected by the SPA's commonJS.action Ext.Ajax requestbefore hook
    as both a form field (secureToken=<csrf>) and a header (secureToken: <csrf>).
    Most POSTs use the form-field form only (identical to the admin-side pattern).
    EXCEPTION: /ui/admin/services/solution/upload requires secureToken as BOTH
    a request header AND a form field — empirically confirmed by qa-tester
    (2026-04-17); without the header the upload endpoint returns HTTP 500.
    See upload_pak() for the explicit header injection.

    INSTALL WIRE FORMAT
    Upload endpoint:  POST /ui/admin/services/solution/upload
                          ?uploadId=<epoch_ms>
                          &ignoreSignatureChecking=<bool>
      Form fields:    solution=@<file>.pak  (multipart)
                      forceUpload=<bool>
                      forceContent=<bool>
                      secureToken=<csrf>
    (Note: ignoreSignatureChecking is on the QUERY STRING for the /ui/ path;
    on the /admin/ path it was a form field.  This mirrors the SPA wire format
    exactly per knowledge/context/api-surface/pak_ui_upload_investigation.md §"Wire format".)

    prepareFileUpload:  POST /ui/utility.action  mainAction=prepareFileUpload
    install trigger:    POST /ui/solution.action  mainAction=install
                             (+ optional forceContentUpdate=true)
    status polling:     POST /ui/solution.action
                             mainAction=getLatestInstalledSolutionStatuses
    (NOTE: getLatestInstalledSolutionStatuses on /ui/solution.action is used in
    the uninstall flow documented in
    knowledge/context/api-surface/pak_uninstall_api_exploration.md.  The install-side exercising of this
    endpoint via /ui/ is implicit from the shared wizard code that backs both
    /ui/ and /admin/ — it has NOT been independently exercised end-to-end for
    install status from the /ui/ side.  Live verification is pending
    authorization.)

    UNINSTALL WIRE FORMAT
    getIntegrations:  POST /ui/solution.action  mainAction=getIntegrations
    remove:           POST /ui/solution.action  mainAction=remove
                           pakId=<short-display-form>  version=<ver>

    Documented in knowledge/context/api-surface/pak_ui_upload_investigation.md (install) and
    knowledge/context/api-surface/pak_uninstall_api_exploration.md (uninstall).
    Also see knowledge/context/api-surface/dashboard_delete_api.md Authentication flow for the
    identical /ui/ login pattern used elsewhere in the factory.
    """

    def __init__(self, host: str, user: str, password: str,
                 verify_ssl: bool = True, auth_source: str = "Local"):
        self._host = host
        self._user = user
        self._password = password
        self._verify_ssl = verify_ssl
        # The profile's source NAME (issue #318); ui_login resolves it to the
        # source's id on this host at each login.
        self._auth_source = auth_source
        self._session: Optional[requests.Session] = None
        self._csrf: Optional[str] = None
        #: The Suite API source the login authenticated as ("Local", or the
        #: source's name as the instance spells it); None before login().
        self.suite_source: Optional[str] = None

    def login(self) -> None:
        """Three-step /ui/ login: JSESSIONID seed → credentials → OPS_SESSION CSRF.

        Step 1:  GET /ui/login.action?vcf=1 to seed JSESSIONID scoped to /ui;
                 for a non-local auth source, getAuthSources resolves its id.
        Step 2:  POST /ui/login.action with full credential form.
        Step 3:  GET /ui/index.action (no redirect) to receive OPS_SESSION cookie;
                 the CSRF token is its csrfToken where the cookie is base64
                 JSON (through 9.1.1), else the secureToken of commonJS
                 getApplicationGlobalData (9.1.2). All of it is
                 vcfcf_common.ui_login.login(); nothing is decoded here.

        IMPORTANT: do NOT follow the 302 redirect from index.action.
        Following it invalidates OPS_SESSION (the redirect target sets
        OPS_SESSION=x with a past expiry).
        """
        if not self._verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        from vcfcf_common.client import new_session
        from vcfcf_common.ui_login import login as ui_login

        # new_session: an explicit verify_ssl=False must beat REQUESTS_CA_BUNDLE (#174).
        s = new_session(self._verify_ssl)
        # The shared /ui/ login (issue #318): a non-local source is resolved
        # to its id on this host before any credential is posted. Its
        # UILoginError is a RuntimeError, the type every caller handles.
        try:
            result = ui_login(s, self._host, self._user, self._password,
                              self._auth_source)
        except requests.exceptions.ConnectionError as e:
            # Only the seed GET or the source lookup raise here (ui_login
            # reports a failure from the POST on itself): nothing was sent.
            raise RuntimeError(
                f"Cannot connect to {self._host} (no credential was sent): {e}. "
                f"Check VCFOPS_HOST and network connectivity."
            ) from e

        self._session = s
        self._csrf = result.csrf_token
        self.suite_source = result.suite_source

    def logout(self) -> None:
        """Clean logout from /ui/ session."""
        if self._session is None:
            return
        try:
            self._session.get(
                f"https://{self._host}/ui/login.action",
                params={"mainAction": "logout"},
                allow_redirects=False,
            )
        except Exception:
            pass
        finally:
            self._session = None
            self._csrf = None

    def solution_action(self, _timeout: Optional[float] = None,
                        **kwargs) -> Dict[str, Any]:
        """POST /ui/solution.action with arbitrary form fields + CSRF.

        Every request carries a timeout (issue #235): ``_timeout`` seconds
        when given (a caller with its own deadline passes what is left of
        it), else :data:`SOLUTION_ACTION_TIMEOUT`.  A timeout surfaces as
        RuntimeError, the error type the install and verify paths handle.
        """
        assert self._session is not None, "call login() first"
        timeout: Any = SOLUTION_ACTION_TIMEOUT
        if _timeout is not None:
            timeout = (min(SOLUTION_ACTION_TIMEOUT[0], _timeout), _timeout)
        try:
            r = self._session.post(
                f"https://{self._host}/ui/solution.action",
                data={"secureToken": self._csrf or "", **kwargs},
                timeout=timeout,
            )
        except requests.exceptions.Timeout as e:
            raise RuntimeError(
                f"/ui/solution.action mainAction={kwargs.get('mainAction')!r} "
                f"timed out (timeout={timeout}s): {e}"
            ) from e
        r.raise_for_status()
        if not r.text.strip():
            return {}
        return r.json()

    # ------------------------------------------------------------------
    # Install-side methods
    # ------------------------------------------------------------------

    def prepare_upload(self) -> None:
        """POST /ui/utility.action mainAction=prepareFileUpload.

        Must be called immediately before the multipart upload.
        Mirrors the admin-side prepareFileUpload step documented in
        knowledge/context/api-surface/pak_install_api_exploration.md step 3.

        /ui/utility.action is a registered Struts handler on the /ui/ side
        (proven by the SPA bundle grep in knowledge/context/api-surface/pak_ui_upload_investigation.md
        §"prepareFileUpload precursor").  Not live-tested via this code path;
        proven only from JS source inspection.
        """
        assert self._session is not None
        r = self._session.post(
            f"https://{self._host}/ui/utility.action",
            data={
                "mainAction": "prepareFileUpload",
                "secureToken": self._csrf or "",
            },
        )
        if not r.ok:
            raise RuntimeError(
                f"prepareFileUpload returned HTTP {r.status_code}. "
                f"Response body: {r.text[:2000]}"
            )
        body = r.json()
        if not body.get("success"):
            raise RuntimeError(f"prepareFileUpload failed: {body}")

    def upload_pak(self, pak_path: Path, force_upload: bool = True,
                   force_content: bool = False,
                   ignore_signature: bool = True) -> Dict[str, Any]:
        """POST /ui/admin/services/solution/upload?uploadId=<epoch_ms>&ignoreSignatureChecking=<bool>

        Multipart body: solution=@<file>.pak, forceUpload, forceContent, secureToken.
        Request headers: secureToken=<csrf> (REQUIRED — upload endpoint is uniquely
        strict; form-field-only returns HTTP 500), accept=application/json (advisory).

        KEY DIFFERENCE FROM /admin/ PATH: ignoreSignatureChecking is on the
        QUERY STRING here, not in the form body.  This mirrors the SPA's exact
        wire format (knowledge/context/api-surface/pak_ui_upload_investigation.md §"Wire format",
        uploadSolution() at part4 offset 487784).

        Returns the full JSON response including pakId (compressed form,
        e.g. "BroadcomSecurityAdvisories-1016").  The pakId namespace does
        NOT change just because we're using the /ui/ path — see module docstring.

        force_upload=True is appropriate for factory use.
        ignore_signature=True is appropriate for unsigned development paks.
        force_content=False (default) matches the SPA default for fresh installs.
        """
        assert self._session is not None
        upload_id = str(int(time.time() * 1000))

        # The /ui/admin/services/solution/upload endpoint requires secureToken
        # as a REQUEST HEADER in addition to the form body field.  All other
        # solution.action POSTs work with form-field-only, but this servlet is
        # uniquely strict — without the header it returns HTTP 500 regardless
        # of credentials, pak, or other params.  Empirically confirmed by
        # qa-tester (2026-04-17 run /tmp/qa-run-1776427320/): every upload
        # attempt without the header returned HTTP 500; every attempt with it
        # returned HTTP 200 with a clean success response.
        # Reference: knowledge/context/api-surface/pak_ui_upload_investigation.md §"CSRF placement"
        # (the SPA's Ext.Ajax.request hook always injects secureToken as both
        # header and form param; Ext.form.Panel.submit() injects form-param only
        # — upload uses a form submit, so the header must be set explicitly here).
        upload_headers = {
            "secureToken": self._csrf or "",
            "accept": "application/json, text/javascript, */*; q=0.01",
        }

        with open(pak_path, "rb") as fh:
            files = {
                "solution": (pak_path.name, fh, "application/octet-stream"),
            }
            data = {
                "forceUpload": "true" if force_upload else "false",
                "forceContent": "true" if force_content else "false",
                "secureToken": self._csrf or "",
            }
            r = self._session.post(
                f"https://{self._host}/ui/admin/services/solution/upload",
                params={
                    "uploadId": upload_id,
                    "ignoreSignatureChecking": "true" if ignore_signature else "false",
                },
                headers=upload_headers,
                files=files,
                data=data,
            )

        if not r.ok:
            raise RuntimeError(
                f"Upload returned HTTP {r.status_code}. "
                f"Response body (first 2000 chars): {r.text[:2000]}"
            )
        try:
            body = r.json()
        except Exception:
            raise RuntimeError(
                f"Upload returned non-JSON (status {r.status_code}): "
                f"{r.text[:500]}"
            )

        # NOTE: upload returns {"success":true, "errorMsg":"..."} on rejection.
        # "success":true does NOT mean the pak was accepted; check errorMsg.
        err = body.get("errorMsg")
        if err:
            if UNSIGNED_PAK_ERROR_KEY in str(err):
                # The appliance does not translate this key; say what it
                # means and how to fix it (issue #216).
                raise RuntimeError(
                    f"Pak upload rejected by PAK Manager: {err}\n"
                    f"{UNSIGNED_PAK_BLOCKED_MSG}"
                )
            raise RuntimeError(f"Pak upload rejected by PAK Manager: {err}")

        if not body.get("pakId"):
            raise RuntimeError(
                f"Upload succeeded but no pakId in response. "
                f"Response: {json.dumps(body)[:500]}"
            )

        return body

    def trigger_install(self, pak_id: str) -> None:
        """POST /ui/solution.action mainAction=install pakId=<id> forceContentUpdate=true.

        pak_id is the compressed form (e.g. "BroadcomSecurityAdvisories-1016")
        returned by the upload endpoint.

        The SPA wizard relies on server-side session state for pakId (it does
        not always pass it explicitly).  Passing it explicitly via pakId param
        is safe — the handler accepts it and being unambiguous is better for
        scripted use.  See knowledge/context/api-surface/pak_ui_upload_investigation.md
        §"Post-upload install handoff".

        Success shape: {} (empty dict, no errorMsg key).
        Failure shape: {"errorMsg": "..."}.
        """
        body = self.solution_action(
            mainAction="install",
            pakId=pak_id,
            forceContentUpdate="true",
        )
        _check_json_error(body, f"install mainAction for pakId={pak_id}")

    def get_installed_statuses(self) -> Dict[str, Any]:
        """POST /ui/solution.action mainAction=getLatestInstalledSolutionStatuses.

        NOTE: NON-FUNCTIONAL on VCF Ops 9.0.2.  Returns empty body at rest and
        {"pakInstalling": True, "solutionStatuses": []} during operations; never
        transitions to a terminal state.  Kept for reference only.
        Use is_pak_installing() for reliable polling on 9.0.2.
        Confirmed non-functional by qa-tester 2026-04-17 10-cycle run.
        """
        return self.solution_action(
            mainAction="getLatestInstalledSolutionStatuses"
        )

    def is_pak_installing(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        """POST /ui/clusterManagement.action mainAction=isPakInstalling.

        Every request carries a timeout (as :meth:`solution_action` does,
        issue #235): the :data:`SOLUTION_ACTION_TIMEOUT` connect timeout and
        a read timeout of :data:`SOLUTION_ACTION_TIMEOUT`'s read value,
        capped at ``timeout`` seconds (the wait left) when given.  A stalled
        socket then raises into the caller's retry path instead of holding
        the wait past its deadline.

        Returns {"isPakInstalling": bool, "isPakUninstallActive": bool}.
        Both fields transition correctly on VCF Ops 9.0.2 — confirmed working
        by qa-tester 2026-04-17 10-cycle run.

        Terminal conditions:
          - Install done:   not isPakInstalling
          - Uninstall done: not isPakInstalling AND not isPakUninstallActive
        """
        assert self._session is not None
        read = SOLUTION_ACTION_TIMEOUT[1]
        if timeout is not None:
            read = max(0.001, min(read, timeout))
        r = self._session.post(
            f"https://{self._host}/ui/clusterManagement.action",
            data={
                "mainAction": "isPakInstalling",
                "secureToken": self._csrf or "",
            },
            timeout=(SOLUTION_ACTION_TIMEOUT[0], read),
        )
        if not r.ok:
            raise RuntimeError(
                f"isPakInstalling returned HTTP {r.status_code}. "
                f"Response body: {r.text[:2000]}"
            )
        try:
            return r.json()
        except Exception:
            raise RuntimeError(
                f"isPakInstalling returned non-JSON (status {r.status_code}): "
                f"{r.text[:500]}"
            )

    # ------------------------------------------------------------------
    # Uninstall-side methods
    # ------------------------------------------------------------------

    def get_integrations(self, timeout: Optional[float] = None) -> list:
        """POST /ui/solution.action mainAction=getIntegrations.

        ``timeout`` (seconds) overrides the default request timeout; the
        post-install settle loop passes what is left of its window.

        Returns the installedMPs[] list.  Each entry has:
          - pakId (str): UI short form, e.g. "Broadcom Security Advisories"
          - name (str): display name (often same as pakId on /ui/ side)
          - version (str): e.g. "1.0.1.6"
          - isUnremovable (bool): True for built-in paks (vSAN, vCenter, NSX, etc.)
          - adapter_kind (str): e.g. "mpb_broadcom_security_advisories"
        """
        body = self.solution_action(_timeout=timeout, mainAction="getIntegrations")
        return body.get("installedMPs", [])

    def get_unsigned_pak_policy(self) -> Optional[bool]:
        """Read the cluster's "Allow Unsigned PAK Installation" switch.

        POST /ui/solution.action mainAction=getIntegrations, key
        ``isUnsignedPakInstallationAllowed`` (the same read the product UI's
        Repository page makes; works as any user with repository access).
        Returns True / False on 9.0 and 9.1, None when the key is absent or
        the route answers 404: 8.18.7 has no such switch, no such key, and
        404s on the CaSA allow_unsigned_pak routes, so "not there" means no
        gate on this platform, never "refused".  Read-only: the factory
        never changes the switch.
        """
        try:
            body = self.solution_action(mainAction="getIntegrations")
        except requests.exceptions.HTTPError as e:
            if getattr(e.response, "status_code", None) == 404:
                return None
            raise
        return _parse_unsigned_policy(body)

    def remove_pak(self, short_pak_id: str, version: str) -> None:
        """POST /ui/solution.action mainAction=remove pakId=<short> version=<ver>.

        short_pak_id: the UI-side short form (from getIntegrations .pakId field),
                      e.g. "Broadcom Security Advisories".
                      NOT the compressed form "BroadcomSecurityAdvisories-1016".

        Passing the wrong pakId form returns {} silently and does nothing —
        this is why we always resolve via getIntegrations first.

        Success shape: {} (empty body, no errorMsg key).
        Failure shape: {"errorMsg": "..."}.
        """
        body = self.solution_action(
            mainAction="remove",
            pakId=short_pak_id,
            version=version,
        )
        _check_json_error(body, f"remove mainAction for pakId={short_pak_id!r}")


# ---------------------------------------------------------------------------
# Post-install adapter registration verification
# ---------------------------------------------------------------------------

#: How long the version check keeps re-reading getIntegrations after
#: isPakInstalling flips False, in case the installed version lags the task
#: end by a poll or two.  A failed apply never converges, so this only delays
#: the loud failure; it never turns a failure into a pass.
VERSION_SETTLE_TIMEOUT = 30


def _normalize_version(v: Any) -> str:
    """Normalize a pak version for comparison.

    Strips whitespace and trailing ``.0`` components so ``1.0.0.90`` and
    ``1.0.0.90.0`` compare equal; any non-numeric version is compared as the
    stripped string.
    """
    s = str(v or "").strip()
    parts = s.split(".")
    if s and all(p.isdigit() for p in parts):
        nums = [str(int(p)) for p in parts]
        while len(nums) > 1 and nums[-1] == "0":
            nums.pop()
        return ".".join(nums)
    return s


def _expected_pak_version(manifest: Dict[str, str], server_version: str) -> str:
    """Return the version the install must land: manifest first, upload reply second."""
    for candidate in (manifest.get("version", ""), server_version):
        c = str(candidate or "").strip()
        if c and c != "(unknown)":
            return c
    return ""


def _verify_adapter_registered(
    ui: "_UISession",
    manifest: Dict[str, str],
    server_name: str,
    server_version: str,
    settle_timeout: int = VERSION_SETTLE_TIMEOUT,
    settle_interval: int = POLL_INTERVAL,
) -> None:
    """Verify that the pak just uploaded is the one installed after isPakInstalling=False.

    The silent-fail pattern (Synology Gap 2): VCF Ops accepts the pak upload,
    triggers install, and flips isPakInstalling=False in ~35s, but without
    valid adapters.zip directory entries the adapter kind is never extracted
    or registered.  isPakInstalling=False alone is not sufficient to confirm
    a successful install.

    The upgrade silent-fail pattern (issue #202): on an upgrade the adapter
    kind is already registered with isInstalled=true by the PRIOR build, so
    presence alone proves nothing.  Compliance build 90 over 89 on devel
    (2026-10-13): the pak manager's apply_adapter step failed ("Failed to
    install solution", describe rejected), the distributed task ended in
    ERROR, the controller kept 0.0.0.89, and this check used to print
    "OK: Install completed and verified ... 0.0.0.90".

    This function calls getIntegrations (POST /ui/solution.action
    mainAction=getIntegrations; installedMPs[] entries carry pakId, name,
    version, isInstalled, adapterKind) and checks that:
      1. The expected adapterKind (from manifest adapter_kinds[0]) appears in
         installedMPs[] with isInstalled=true.
      2. The matched entry's ``version`` equals the version of the pak just
         uploaded (manifest ``version``, falling back to the upload reply's
         solutionVersion).  A mismatch is re-read for up to
         *settle_timeout* seconds, then aborts.  An entry with no (or a
         blank) ``version`` is not a mismatch: WARN and report "version
         unverified" (no shape without the field is recorded; 8.18 is
         unchecked).  A version match is necessary, not sufficient: see
         knowledge/context/api-surface/pak_install_api_exploration.md.
      3. If manifest does not declare adapter_kinds, fall back to matching by
         pak name and emit WARN instead of hard-fail; a name match whose
         version differs still aborts.

    On success: prints "OK: Install completed and verified" and returns.
    On verification failure: calls _abort() with the diagnosis.
    On getIntegrations call failure: emits WARN and returns (defensive:
      network failure should not mask a potentially successful install).
    """
    # Extract expected adapterKind from manifest adapter_kinds (first entry).
    # _parse_manifest_txt stores the list as a comma-joined string.
    raw_ak_field = manifest.get("adapter_kinds", "").strip()
    expected_ak = raw_ak_field.split(",")[0].strip() if raw_ak_field else ""
    expected_version = _expected_pak_version(manifest, server_version)

    def _find(installed: list) -> Optional[Dict[str, Any]]:
        if expected_ak:
            for entry in installed:
                # getIntegrations returns adapterKind (camelCase) on VCF Ops 9.0.2
                ak_val = str(entry.get("adapterKind", "")).strip().lower()
                if ak_val == expected_ak.lower():
                    return entry
            return None
        want = server_name.strip().lower()
        for entry in installed:
            if (str(entry.get("name", "")).strip().lower() == want
                    or str(entry.get("pakId", "")).strip().lower() == want):
                return entry
        return None

    def _installed_version(entry: Dict[str, Any]) -> str:
        return str(entry.get("version") or "").strip()

    def _version_mismatch(entry: Dict[str, Any]) -> bool:
        """True only when both versions are known and differ.  An entry with
        no (or a blank) ``version`` is unverifiable, not a mismatch: no
        getIntegrations shape without the field is recorded (8.18 unchecked),
        so it must not be read as a failed apply."""
        got = _installed_version(entry)
        if not expected_version or not got:
            return False
        return _normalize_version(got) != _normalize_version(expected_version)

    try:
        installed = ui.get_integrations()
    except Exception as e:
        _warn(
            f"Post-install verification: getIntegrations call failed ({e}). "
            f"Cannot confirm adapter registration; check Admin UI > "
            f"Software Updates > Solutions manually."
        )
        _info(f"OK: Install completed (unverified): {server_name} {server_version}")
        return

    matched = _find(installed)

    # Give the installed version a short window to catch up with the task end.
    if matched is not None and _version_mismatch(matched):
        deadline = time.time() + settle_timeout
        while time.time() < deadline:
            time.sleep(max(0.0, min(settle_interval, deadline - time.time())))
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            # Each re-read gets only what is left of the window, so one hung
            # socket cannot hold the verify past settle_timeout (issue #235).
            try:
                installed = ui.get_integrations(timeout=remaining)
            except Exception as e:
                _warn(f"getIntegrations re-read failed (will retry): {e}")
                continue
            matched = _find(installed)
            if matched is None or not _version_mismatch(matched):
                break

    def _abort_version_mismatch(entry: Dict[str, Any], label: str) -> None:
        _abort(
            f"Install task completed (isPakInstalling=False) but {label} is "
            f"installed at version {str(entry.get('version', '')).strip()!r}, "
            f"not the uploaded pak's version {expected_version!r} "
            f"(re-read for {settle_timeout}s). The pak manager most likely "
            f"failed to apply the adapter (apply_adapter 'Failed to install "
            f"solution') and the controller kept the prior build. Check the "
            f"pak repository .results file and the install task in Admin UI > "
            f"Software Updates > Solutions; for a rejected describe run "
            f"validate-sdk on the adapter project (issue #202)."
        )

    if expected_ak:
        if matched is None:
            _abort(
                f"Install task completed (isPakInstalling=False) but adapter kind "
                f"'{expected_ak}' was NOT found in getIntegrations installedMPs[]. "
                f"This is the silent-fail pattern: pak upload and install task "
                f"completed but the adapter kind was never registered. "
                f"Root cause: inspect the pak's adapters.zip directory entries "
                f"and manifest.txt adapter_kinds declaration. "
                f"The adapters.zip must contain explicit directory entries for "
                f"'<adapter_dir>/' (e.g. '{expected_ak}_adapter3/'); Python's "
                f"zipfile does not emit these automatically when writing file members."
            )

        if not matched.get("isInstalled", False):
            _abort(
                f"Install task completed but adapter kind '{expected_ak}' has "
                f"isInstalled=false in getIntegrations. "
                f"This may indicate a partial or failed registration. "
                f"Check Admin UI > Software Updates > Solutions."
            )

        if not expected_version or not _installed_version(matched):
            if not expected_version:
                _warn(
                    "Post-install verification: neither manifest.txt nor the upload "
                    "reply carried a version; cannot confirm the installed build "
                    "is the one just uploaded."
                )
            else:
                _warn(
                    f"Post-install verification: the getIntegrations entry for "
                    f"adapter kind '{expected_ak}' carries no version; cannot "
                    f"confirm the installed build is {expected_version!r}."
                )
            _info(
                f"OK: Install completed (version unverified): {server_name} "
                f"(adapterKind={expected_ak!r} isInstalled=true)"
            )
            return

        if _version_mismatch(matched):
            _abort_version_mismatch(matched, f"adapter kind '{expected_ak}'")

        # Success
        _info(
            f"OK: Install completed and verified: {server_name} {expected_version} "
            f"(adapterKind={expected_ak!r} isInstalled=true "
            f"version={str(matched.get('version', '')).strip()!r})"
        )
    else:
        # No adapter_kinds in manifest: fall back to name match with WARN
        _warn(
            "Post-install verification: manifest does not declare adapter_kinds. "
            "Cannot verify adapterKind registration; matching by pak name only."
        )
        if matched is not None:
            if _version_mismatch(matched):
                _abort_version_mismatch(matched, f"pak '{server_name}'")
            if expected_version and not _installed_version(matched):
                _warn(
                    f"Post-install verification: the getIntegrations entry for "
                    f"'{server_name}' carries no version; cannot confirm the "
                    f"installed build is {expected_version!r}."
                )
            _info(
                f"OK: Install completed (name-only verification): "
                f"{server_name} {server_version}"
            )
        else:
            _warn(
                f"Post-install: pak name '{server_name}' not found in "
                f"getIntegrations; install may have silently failed. "
                f"Check Admin UI > Software Updates > Solutions."
            )


# ---------------------------------------------------------------------------
# Unsigned-pak preflight (issue #216)
# ---------------------------------------------------------------------------

def _preflight_stock_ids(pak_path: Path, allow: bool) -> None:
    """Refuse a pak that defines content under stock ids (issue #345).

    VCF Operations tracks pak content by id: installing overwrites the stock
    object with the pak's copy, and uninstalling the pak deletes it. A pak
    the factory built passed this check in build-sdk; a third-party pak did
    not. ``allow`` (``--allow-stock-ids``) installs anyway with a warning.
    The check fails closed: no baseline, or a pak member the scanner cannot
    read, no install (``allow`` does not cover either).
    """
    from vcfcf_core.stock_ids import guard as _stock_ids

    try:
        baseline = _stock_ids.load_baseline()
    except _stock_ids.StockIdBaselineError as exc:
        _abort(f"stock-id guard cannot run, install refused: {exc}")
    check = _stock_ids.check_paths([pak_path], baseline)
    report = "\n".join(check.lines)
    if check.unreadable:
        # Unread is not checked, and --allow-stock-ids does not cover it:
        # the same fail-closed posture as a missing baseline.
        _abort(
            f"{pak_path.name}: the stock-id guard cannot read "
            f"{len(check.unreadable)} item(s) in the pak, so it cannot check them; "
            f"install refused:\n{report}"
        )
    total = check.hits
    if not total:
        return
    if allow:
        _warn(
            f"{pak_path.name} defines {total} definition(s) under VCF Operations "
            f"stock ids; installing anyway (--allow-stock-ids). Installing "
            f"overwrites these stock objects and uninstalling the pak deletes "
            f"them:\n{report}"
        )
        return
    _abort(
        f"{pak_path.name} defines {total} definition(s) under VCF Operations "
        f"stock ids (issue #345). Installing would overwrite these stock "
        f"objects and uninstalling the pak would delete them:\n{report}\n"
        f"Install refused. Fix the pak (mint its own ids), or pass "
        f"--allow-stock-ids to install it anyway."
    )


def _preflight_unsigned_policy(ui: "_UISession", pak_path: Path) -> None:
    """Abort before upload when the cluster refuses an unsigned pak.

    - Signed pak: no check; the server verifies the signature itself.
    - Switch reads False (9.0 / 9.1 default): abort with the admin-UI steps.
    - Switch reads True: proceed.
    - Key absent (8.18, no cluster gate) or the read fails: proceed.  A
      failed read must not block an install the cluster may allow; if the
      cluster does refuse, upload_pak translates the raw error into the
      same message.
    Never changes the switch.
    """
    if _pak_is_signed(pak_path):
        return
    try:
        allowed = ui.get_unsigned_pak_policy()
    except Exception as e:
        _warn(
            f"Could not read the cluster's unsigned-pak setting ({e}); "
            f"continuing with the upload."
        )
        return
    if allowed is False:
        _abort(UNSIGNED_PAK_BLOCKED_MSG)
    if allowed is None:
        _info(
            "      Unsigned pak; this instance reports no cluster-wide unsigned-pak "
            "gate (8.x behaviour). Signature checking is bypassed for this upload."
        )
    else:
        _info("      Unsigned pak; the cluster allows unsigned pak installation.")


# ---------------------------------------------------------------------------
# Public install function
# ---------------------------------------------------------------------------

def install_pak(
    pak_path: str,
    host: Optional[str] = None,
    user: Optional[str] = None,
    password: Optional[str] = None,
    skip_ssl_verify: bool = False,
    wait: bool = True,
    poll_interval: int = POLL_INTERVAL,
    poll_timeout: Optional[int] = None,
    profile: Optional[str] = None,
    materialization_check: bool = True,
    materialization_wait: Optional[int] = None,
    summary_rebind: bool = True,
    restart_failed: bool = True,
    suite_factory=None,
    allow_stock_ids: bool = False,
    content_check: bool = True,
    auth_source: Optional[str] = None,
) -> int:
    """Install a .pak file onto a VCF Ops instance via the /ui/ SPA Struts layer.

    All steps run through a single _UISession — no /admin/ session required.

    Steps executed:
      0:   _preflight_stock_ids(): a pak that defines content under VCF
           Operations stock ids stops here, listing them, unless
           ``allow_stock_ids`` (issue #345); offline, before any login
      1:   Manifest parse (offline preflight)
      2:   _UISession.login()  (3-step /ui/ login + OPS_SESSION CSRF)
      2a:  _preflight_unsigned_policy(): an unsigned pak on a cluster whose
           "Allow Unsigned PAK Installation" switch is off stops here with
           the fix (issue #216)
      2b:  account_restart.read_accounts(): each adapter instance of the
           pak's adapter kinds and its state before the install (only with
           ``wait`` and ``restart_failed``)
      3:   _UISession.prepare_upload()  (/ui/utility.action prepareFileUpload)
      4:   _UISession.upload_pak()  (/ui/admin/services/solution/upload)
      5:   _UISession.trigger_install()  (/ui/solution.action mainAction=install)
      6:   Poll _UISession.get_installed_statuses() until completed
      6a:  _verify_adapter_registered(): adapter kind present, isInstalled=true,
           and installed version == the uploaded pak's version (issue #202)
      7:   _UISession.logout()
      7a:  account_restart.restart_failed_accounts(): watch the pak's
           accounts, send Start monitoring (twice at most) to each the
           install left FAILED or STOPPED (not those stopped or in
           maintenance before it; FAILED only for one with no usable state
           from before), and print each one's final state (lesson
           remote-collector-upgrade-start-race). Only with ``wait`` and
           ``restart_failed``; adds about 2 minutes when the kind has
           accounts.
      8:   post_install.report_pak_dashboards(): did each dashboard the pak
           ships finish building (issue #244)? Only with ``wait`` and
           ``materialization_check``. When the pak binds Summary dashboards
           it waits for the sources and binds again any copy the server
           cloned before the source finished (#200); with
           ``summary_rebind=False`` it only reads each Summary copy and
           reports it.
      9:   post_install_content.report_pak_content(): is every view, report
           template, symptom and alert the pak ships on the instance, and does
           each alert still name all its symptoms and inline conditions
           (2026-11-14)? Only with ``wait`` and ``content_check``; re-reads
           every 30 s for up to 120 s while something is missing.

    Returns 0, or ``post_install.POST_INSTALL_FAILED_RC`` (3) when the pak
    installed but a post-install dashboard or content check failed (content
    the pak ships is missing, step 9) or an account that
    was collecting, or already FAILED, before the install is not STARTED
    (``ACCOUNT NOT STARTED``), or
    :data:`INSTALL_STILL_RUNNING_RC` (4) when ``poll_timeout`` ran out while
    the server still reported the install running (the post-install checks
    did not run). A failed install exits 1 through ``_abort``.

    ``poll_timeout`` None resolves through :func:`resolve_install_timeout`
    (env :data:`INSTALL_TIMEOUT_ENV`, default :data:`INSTALL_POLL_TIMEOUT`).

    Credentials resolve order: CLI flags > VCFOPS_USER/VCFOPS_PASSWORD env vars >
    legacy VCFOPS_ADMIN/VCFOPS_ADMINPASSWORD env vars (deprecated, warn).
    """
    from .account_restart import (
        default_suite_factory, pak_adapter_kinds, read_accounts,
        restart_failed_accounts,
    )

    p = Path(pak_path)
    installed = False
    still_running = False
    accounts_before = None
    if suite_factory is None:
        suite_factory = default_suite_factory
    if not p.exists():
        _abort(f"Pak file not found: {pak_path}")
    if not p.is_file():
        _abort(f"Not a file: {pak_path}")
    _preflight_stock_ids(p, allow_stock_ids)

    host, user, password, profile_verify_ssl, auth = _resolve_credentials(
        host, user, password, profile=profile, auth_source=auth_source
    )
    # Issue #318: the /ui/ login, the account watch and the post-install
    # checks all use the profile's auth source; a non-Local one is named on
    # the login line and on the watch's failure lines. A Local profile prints
    # nothing new.
    # The Suite API source is the one the /ui/ login authenticated as
    # (Codex P2 on PR #390): set after the login below.
    default_suite = suite_factory is default_suite_factory
    # CLI --skip-ssl-verify forces skip; profile VERIFY_SSL=false also forces skip.
    # An explicit CLI flag takes precedence but the profile fills in when no flag
    # was passed.  Default (no flag, no profile setting) is to verify SSL.
    effective_verify_ssl = not (skip_ssl_verify or not profile_verify_ssl)

    # Pre-flight: parse manifest.txt to get declared name + version
    _info(f"[1/6] Parsing manifest from {p.name} ...")
    try:
        manifest = _parse_manifest_txt(p)
    except RuntimeError as e:
        _abort(str(e))

    pak_name = manifest.get("name", "(unknown)")
    pak_version = manifest.get("version", "(unknown)")
    _info(f"      name={pak_name!r}  version={pak_version!r}")
    pak_size_mb = p.stat().st_size / (1024 * 1024)
    _info(f"      size={pak_size_mb:.1f} MB")
    adapter_kinds = pak_adapter_kinds(manifest)

    # UI session login
    _info(f"[2/6] Authenticating to /ui/ on {host} as {user!r}"
          f"{_source_label(auth)} ...")
    ui = _UISession(
        host=host,
        user=user,
        password=password,
        verify_ssl=effective_verify_ssl,
        auth_source=auth.source,
    )
    try:
        ui.login()
    except RuntimeError as e:
        _abort(str(e))
    # Every Suite API session and post-install check from here on uses the
    # source the login authenticated as: "Local" when the name resolved to
    # the local entry (a localized display name included), else the
    # instance's spelling of the source (Codex P2 on PR #390).
    suite_source = getattr(ui, "suite_source", None) or auth.suite_source
    watch_note = _watch_note(suite_source)
    if default_suite:
        suite_factory = functools.partial(default_suite_factory,
                                          auth_source=suite_source)

    try:
        # Unsigned-pak preflight (issue #216): stop before uploading when the
        # cluster refuses unsigned paks, with the fix rather than the raw key.
        _preflight_unsigned_policy(ui, p)

        # Accounts before the install (lesson
        # remote-collector-upgrade-start-race): which ones the user had
        # stopped, so the post-install restart leaves them alone.
        if wait and restart_failed and adapter_kinds:
            try:
                suite = suite_factory(host, user, password, effective_verify_ssl)
                accounts_before = read_accounts(suite, adapter_kinds)
                _info(f"      {len(accounts_before)} adapter instance(s) of "
                      f"{', '.join(adapter_kinds)} before the install"
                      + (": " + ", ".join(f"{a.name}={a.state}"
                                          for a in accounts_before.values())
                         if accounts_before else ""))
            except Exception as e:  # noqa: BLE001  the install goes ahead
                _warn(f"Could not read the pak's accounts before the install"
                      f"{watch_note} ({e}); after it, only FAILED accounts will "
                      f"be started.")
                accounts_before = None

        # prepare upload
        _info("[3/6] Preparing upload slot (/ui/utility.action prepareFileUpload) ...")
        try:
            ui.prepare_upload()
        except RuntimeError as e:
            _abort(str(e))

        # upload
        _info(f"[4/6] Uploading {p.name} to /ui/admin/services/solution/upload ...")
        try:
            upload_result = ui.upload_pak(
                p,
                force_upload=True,
                ignore_signature=True,
            )
        except RuntimeError as e:
            _abort(str(e))

        pak_id = upload_result["pakId"]
        server_name = upload_result.get("solutionName", pak_name)
        server_version = upload_result.get("solutionVersion", pak_version)
        cluster_offline = upload_result.get("clusterBringOffline", False)
        cluster_restart = upload_result.get("clusterRestartRequired", False)

        _info(f"      Upload accepted: pakId={pak_id!r}")
        _info(f"      Server name: {server_name!r}  version: {server_version!r}")
        if cluster_offline:
            _warn("Cluster will be taken offline during install.")
        if cluster_restart:
            _warn("Cluster restart will be required after install.")

        # trigger install
        _info("[5/6] Triggering install (/ui/solution.action mainAction=install) ...")
        try:
            ui.trigger_install(pak_id)
        except RuntimeError as e:
            _abort(str(e))

        # poll until done
        if wait:
            poll_timeout = resolve_install_timeout(poll_timeout)
            _info(
                f"[6/6] Waiting for install to complete "
                f"(timeout {poll_timeout}s, poll every {poll_interval}s) ..."
            )
            # Use isPakInstalling (clusterManagement.action) — confirmed working
            # on VCF Ops 9.0.2.  getLatestInstalledSolutionStatuses is non-functional
            # on 9.0.2 (returns empty solutionStatuses[], never transitions).
            deadline = time.time() + poll_timeout
            last_state = "(unknown)"
            # Exit 4 ("still running") needs evidence: the most recent poll
            # succeeded and read an explicit isPakInstalling true.  A poll
            # that raised, or answered without a boolean isPakInstalling,
            # is a failed poll and clears that evidence.
            last_poll_read_installing = False
            failed_polls = 0          # consecutive, since the last good poll
            last_error = ""
            while time.time() < deadline:
                remaining = deadline - time.time()
                try:
                    status = ui.is_pak_installing(timeout=remaining)
                    installing = (status.get("isPakInstalling")
                                  if isinstance(status, dict) else None)
                    if not isinstance(installing, bool):
                        raise RuntimeError(
                            f"isPakInstalling answer has no boolean "
                            f"isPakInstalling: {str(status)[:200]}"
                        )
                except Exception as e:
                    last_poll_read_installing = False
                    failed_polls += 1
                    last_error = str(e)
                    _warn(f"Status poll failed (will retry): {e}")
                    time.sleep(poll_interval)
                    continue

                failed_polls = 0
                last_error = ""
                uninstall_active = status.get("isPakUninstallActive", False)
                last_state = (
                    f"pakInstalling={installing}  "
                    f"pakUninstallActive={uninstall_active}"
                )
                _info(f"      {last_state}")

                if not installing:
                    _verify_adapter_registered(
                        ui, manifest, server_name, server_version,
                        settle_interval=poll_interval,
                    )
                    installed = True
                    break

                last_poll_read_installing = True
                time.sleep(poll_interval)

            if not installed and not last_poll_read_installing:
                # No evidence the install is running: the last poll failed
                # (or none ran).  Status unknown, the pre-2026-10-26 exit 1.
                _abort(
                    f"Install status unknown after {poll_timeout}s: the last "
                    f"{failed_polls} status poll(s) failed. Last error: "
                    f"{last_error or '(no poll ran)'}\n"
                    f"Last good status: {last_state}\n"
                    f"The install may still be running on the server, or may "
                    f"have failed. Check Admin UI > Software Updates > "
                    f"Solutions before reinstalling."
                )
            if not installed:
                # The poll ran out, the install did not fail: on 2026-10-26
                # compliance 0.0.0.100 was still installing at 300 s on
                # devel_8_18 and devel_9_1 and finished minutes later.
                still_running = True
                print(
                    f"INSTALL STILL RUNNING: {server_name} {server_version} "
                    f"(pakId={pak_id}) was still installing on {host} when the "
                    f"{poll_timeout}s wait ran out. Last known status: "
                    f"{last_state}\n"
                    f"This is not a failure; do not reinstall. Check progress in "
                    f"the Admin UI (Software Updates > Solutions) until it "
                    f"shows version {server_version}. The post-install "
                    f"dashboard materialization check and Summary repair did "
                    f"NOT run, and no command runs them on their own against an "
                    f"installed pak: check the pak's dashboards and Summary tabs "
                    f"by hand, or next time pass a longer --install-timeout "
                    f"(or {INSTALL_TIMEOUT_ENV}).",
                    file=sys.stderr,
                )
        else:
            _info(
                f"[6/6] Install triggered (--no-wait set). "
                f"Check Admin UI > Software Updates > Solutions for status."
            )

    finally:
        # logout
        ui.logout()

    if still_running:
        return INSTALL_STILL_RUNNING_RC
    if not installed:
        return 0
    # Accounts the install left FAILED (lesson
    # remote-collector-upgrade-start-race): on a remote collector or Cloud
    # Proxy the start is sent before the collector loads the new jar.
    accounts_rc = 0
    if not restart_failed:
        _info("Account restart skipped (--no-restart-failed): on a remote "
              "collector or Cloud Proxy, check each account's state and start "
              "any the install left FAILED.")
    elif adapter_kinds:
        try:
            suite = suite_factory(host, user, password, effective_verify_ssl)
        except Exception as e:  # noqa: BLE001  reported, install not in doubt
            print(f"WARNING: ACCOUNTS UNCHECKED: could not open a Suite API "
                  f"session{watch_note} ({e}).", file=sys.stderr)
        else:
            accounts_rc = restart_failed_accounts(suite, adapter_kinds,
                                                  accounts_before,
                                                  session_note=watch_note)
    dashboards_rc = 0
    if materialization_check:
        # Post-install (issues #244, #200): the install finishing says nothing
        # about whether the pak's dashboards, or the Summary copies the server
        # cloned from them, finished building.
        from .post_install import report_pak_dashboards

        dashboards_rc = report_pak_dashboards(
            p, host=host, user=user, password=password,
            verify_ssl=effective_verify_ssl, wait_s=materialization_wait,
            summary_rebind=summary_rebind, auth_source=suite_source,
        )
    content_rc = 0
    if content_check:
        # Post-install (2026-11-14): the install finishing says nothing about
        # whether the views, reports, symptoms and alerts the pak ships were
        # imported; the pak installer drops them silently.
        from .post_install_content import report_pak_content

        content_rc = report_pak_content(
            p, host=host, user=user, password=password,
            verify_ssl=effective_verify_ssl, auth_source=suite_source,
        )
    return content_rc or dashboards_rc or accounts_rc


# ---------------------------------------------------------------------------
# Public uninstall function
# ---------------------------------------------------------------------------

def uninstall_pak(
    adapter_kind_or_pak_name: str,
    host: Optional[str] = None,
    user: Optional[str] = None,
    password: Optional[str] = None,
    skip_ssl_verify: bool = False,
    wait: bool = True,
    allow_builtin: bool = False,
    poll_interval: int = POLL_INTERVAL,
    poll_timeout: int = POLL_TIMEOUT,
    profile: Optional[str] = None,
    auth_source: Optional[str] = None,
) -> None:
    """Uninstall a management pack from a VCF Ops instance.

    All steps run through a single _UISession.  The former design spun up
    a separate _AdminSession for status polling after issuing remove; that
    second session has been eliminated since /ui/solution.action exposes
    getLatestInstalledSolutionStatuses on the /ui/ side.

    Steps executed:
      1:  _UISession.login()  (/ui/ session + OPS_SESSION CSRF)
      2:  _UISession.get_integrations()  (resolve name → short pakId + version)
      3:  isUnremovable guard (MANDATORY — server does NOT enforce this)
      4:  _UISession.remove_pak()
      5:  Poll _UISession.get_installed_statuses() until completed
      6:  _UISession.logout()

    The isUnremovable guard is the most critical safety feature.  Bypassing
    it by sending remove against a built-in pak (vSAN, vCenter, NSX, etc.)
    partially deregisters the adapter kind and leaves the instance in a stuck
    state requiring manual recovery.  See knowledge/context/api-surface/pak_uninstall_api_exploration.md
    Safety-critical section for the full incident report.

    Credentials resolve order: CLI flags > active credential profile env vars.
    """
    host, user, password, profile_verify_ssl, auth = _resolve_credentials(
        host, user, password, profile=profile, auth_source=auth_source
    )
    # CLI --skip-ssl-verify forces skip; profile VERIFY_SSL=false also forces skip.
    # An explicit CLI flag takes precedence but the profile fills in when no flag
    # was passed.  Default (no flag, no profile setting) is to verify SSL.
    effective_verify_ssl = not (skip_ssl_verify or not profile_verify_ssl)

    # Step 1: UI session login (the profile's auth source; issue #318)
    _info(f"[1/5] Authenticating to /ui/ on {host} as {user!r}"
          f"{_source_label(auth)} ...")
    ui = _UISession(
        host=host,
        user=user,
        password=password,
        verify_ssl=effective_verify_ssl,
        auth_source=auth.source,
    )
    try:
        ui.login()
    except RuntimeError as e:
        _abort(str(e))

    try:
        # Step 2: resolve pak name → (short UI pakId, version)
        _info("[2/5] Fetching installed management packs ...")
        try:
            installed = ui.get_integrations()
        except RuntimeError as e:
            _abort(str(e))

        target = _find_installed_entry(installed, adapter_kind_or_pak_name)

        if target is None:
            _info(
                f"OK: '{adapter_kind_or_pak_name}' is not currently installed "
                f"(nothing to remove)."
            )
            return

        short_pak_id = target["pakId"]
        version = target.get("version", "")
        display_name = target.get("name", short_pak_id)
        is_unremovable = bool(target.get("isUnremovable", False))

        _info(
            f"      Found: name={display_name!r}  pakId={short_pak_id!r}  "
            f"version={version!r}  isUnremovable={is_unremovable}"
        )

        # Step 3: MANDATORY isUnremovable guard
        # The server does NOT enforce this flag; the UI disables the remove
        # button for built-in paks but the mainAction=remove handler accepts
        # ANY pakId regardless.  See knowledge/context/api-surface/pak_uninstall_api_exploration.md
        # Safety-critical section.
        if is_unremovable and not allow_builtin:
            print(
                f"\nABORT: {display_name} is marked isUnremovable=true.  "
                f"Built-in solutions cannot be\n"
                f"safely uninstalled via the factory.  The server does NOT "
                f"enforce this flag;\n"
                f"sending the remove call anyway will run uninstall against "
                f"the built-in and\n"
                f"leave the instance in a stuck state that requires manual "
                f"recovery.\n\n"
                f"If you are absolutely certain this is what you want "
                f"(e.g. reinstalling a\n"
                f"built-in after a known-good snapshot), pass --allow-builtin.",
                file=sys.stderr,
            )
            sys.exit(2)

        if is_unremovable and allow_builtin:
            _warn(
                f"--allow-builtin set: proceeding with removal of "
                f"isUnremovable=true pak '{display_name}'. "
                f"This may damage the instance."
            )

        # Step 4: issue remove
        _info(f"[3/5] Issuing remove for '{display_name}' version {version!r} ...")
        try:
            ui.remove_pak(short_pak_id, version)
        except RuntimeError as e:
            _abort(str(e))
        _info("      Remove accepted by server.")

        # Step 5: poll via the same UI session
        if wait:
            _info(
                f"[4/5] Waiting for uninstall to complete "
                f"(timeout {poll_timeout}s, poll every {poll_interval}s) ..."
            )
            _poll_uninstall_completion(
                ui,
                display_name,
                poll_interval=poll_interval,
                poll_timeout=poll_timeout,
            )
        else:
            _info(
                "[4/5] Uninstall triggered (--no-wait set). "
                "Check Admin UI > Software Updates > Solutions for status."
            )

        _info(f"[5/5] Logging out.")

    finally:
        ui.logout()


def _find_installed_entry(
    installed: list,
    adapter_kind_or_pak_name: str,
) -> Optional[Dict[str, Any]]:
    """Resolve a user-supplied name to an installedMPs[] entry.

    Matches (case-insensitive) against:
      1. entry['pakId']       — the short UI-side pakId
      2. entry['name']        — display name
      3. entry['adapterKind'] — adapter kind key (camelCase, as returned by getIntegrations)
      4. entry['adapter_kind'] — legacy snake_case fallback (not returned by getIntegrations
                                  on VCF Ops 9.0.2; kept for forward-compat in case a future
                                  API version normalises casing differently)

    NOTE: getIntegrations returns adapterKind (camelCase) on VCF Ops 9.0.2.
    Checking only adapter_kind (snake_case) caused silent no-match on every
    uninstall-by-adapter-kind call.  Fix confirmed by qa-tester 2026-04-17.

    Returns the matched entry dict, or None if not found.
    """
    query = adapter_kind_or_pak_name.strip().lower()
    for entry in installed:
        if (
            str(entry.get("pakId", "")).strip().lower() == query
            or str(entry.get("name", "")).strip().lower() == query
            or str(entry.get("adapterKind", "")).strip().lower() == query   # camelCase (real field)
            or str(entry.get("adapter_kind", "")).strip().lower() == query  # snake_case (legacy fallback)
        ):
            return entry
    return None


def _poll_uninstall_completion(
    ui: _UISession,
    target_name: str,
    poll_interval: int,
    poll_timeout: int,
) -> None:
    """Poll /ui/clusterManagement.action isPakInstalling until uninstall is done.

    Runs on the same _UISession that issued the remove — no second session needed.

    Uses isPakInstalling (clusterManagement.action) which is confirmed working on
    VCF Ops 9.0.2.  getLatestInstalledSolutionStatuses was previously used here
    but is non-functional on 9.0.2 (returns empty solutionStatuses[], never
    transitions).  Confirmed non-functional by qa-tester 2026-04-17 10-cycle run.

    Terminal condition: not isPakInstalling AND not isPakUninstallActive.
    Both must be False to confirm uninstall completion — isPakInstalling alone
    going False can be a transient state during the uninstall sequence.
    """
    deadline = time.time() + poll_timeout
    last_state = "(unknown)"

    while time.time() < deadline:
        try:
            status = ui.is_pak_installing()
        except Exception as e:
            _warn(f"Status poll failed (will retry): {e}")
            time.sleep(poll_interval)
            continue

        installing = status.get("isPakInstalling", True)
        uninstall_active = status.get("isPakUninstallActive", True)
        last_state = (
            f"pakInstalling={installing}  pakUninstallActive={uninstall_active}"
        )
        _info(f"      {last_state}")

        if not installing and not uninstall_active:
            _info(f"OK: Uninstall completed: {target_name}")
            return

        time.sleep(poll_interval)

    _abort(
        f"Uninstall timed out after {poll_timeout}s. "
        f"Last known status: {last_state}\n"
        f"The uninstall may still be running on the server. "
        f"Check Admin UI > Software Updates > Solutions."
    )
