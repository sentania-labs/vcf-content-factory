# Framework review: shared `/ui/` login honours the profile auth source (#318)

- Branch `tooling/ui-login-auth-source`, commit `2060fc00` on `13fa733f`
  (api-explorer wire note), base `origin/main` (`fd78a863`).
- Reviewer: `framework-reviewer`, 2026-12-14. One round (CLAUDE.md
  delegation step 9): every finding below is to be fixed before the PR.
- Spec: issue #318; `knowledge/context/wire-formats/auth_source_wire_formats.md`
  §"Non-local UI login (measured 2026-12-14)"; prior review
  `small-fixes-2026-11-11.md` B1/W2.

## Verdict: CHANGES REQUESTED

2 BLOCKING / 4 WARNING / 3 NIT.

The core of the change is right and I could not break it: a Local
profile posts byte-identical form bodies to `origin/main` for every
local spelling; a non-local source is resolved on the target host in the
seeded session; not-found, ambiguous, SSO-type, null-id and every
unreadable `getAuthSources` shape stop with `posted=False` and no POST
(run, see Checks). No cache of a resolved id exists. TLS `verify` is the
same object on the lookup and the post. The prior B1/W2 are resolved for
the profile path.

What blocks is one behaviour change at the edge (CLI overrides inherit a
profile's directory source with no way out) and one pre-existing
credential-forwarding hole that this branch now owns as the single login
for directory passwords (the POST follows 307/308 redirects with the
password in the body).

## BLOCKING

### B1. CLI `--host` / `--user` overrides inherit the profile's directory source; no `--auth-source`, no break-glass Local login

`src/vcfcf_managementpacks/installer.py:243-251` (`_resolve_credentials`),
used by `install_pak` (`:1225`) and `uninstall_pak` (`:1518`); parsers in
`src/vcfcf_managementpacks/cli.py:1324-1350` (install) and `:1520-1550`
(uninstall). Authority: the shared reviewer doctrine (prove every path);
prior review `small-fixes-2026-11-11.md` B1, whose failing scenario is
exactly this invocation; RULE-008 spirit (a credential goes only where the
operator intends).

`auth` is taken from the resolved profile regardless of which of
host/user/password came from flags. Confirmed by running
`_resolve_credentials('ops-b.example', 'admin', '<pw>')` with
`VCFOPS_DEVEL_HOST=ops-a.example`, `VCFOPS_DEVEL_AUTH_SOURCE=ad`: returns
`host='ops-b.example', user='admin', ProfileAuth(source='ad', profile='devel')`.

Failing scenarios:
1. Break-glass. The default profile names `ad`; the directory is down or
   the service account is locked, so the operator runs
   `install X.pak --user admin --password <local admin pw>`. On `origin/main`
   this was a Local login and it worked (it is the very scenario prior-B1
   cited as working). Now `ui_login` resolves `ad`, posts the *local admin
   password* to the `ad` source, the server binds it against the directory
   (an AD lockout counter for any AD account named `admin`, and the local
   password handed to the directory), and the answer `?` is reported with
   a NETBIOS hint that points the wrong way. There is no flag to choose
   Local. The only escape is undocumented: a `--profile` that does not
   resolve falls back to Local with a warning.
2. Other host. `--host ops-b` with a default profile for `ops-a` that
   names `ad`: the profile's source is applied to a host the profile does
   not describe. If `ops-b` also has a source named `ad` (common across a
   fleet on one directory), the credential is posted to it.

Nothing a user would read says this: `install --help` / `uninstall --help`
mention only `--host/--user/--password`; `.env.example` shows
`AUTH_SOURCE=Local` only; the new rule lives in a docstring.

Fix (smallest correct):
- Add `--auth-source NAME` to `install` and `uninstall`; pass it into
  `_resolve_credentials`, where it overrides the profile's source
  (`Local` is a valid value). The login line already names the source;
  make it say where it came from (flag vs `VCFOPS_<P>_AUTH_SOURCE`).
- When `--host` is given and differs from the profile's host, do not
  inherit the profile's source: use `Local` unless `--auth-source` is
  passed, and say so on the login line.
- Help text for `--user` and `--auth-source`: "the user logs in against
  the profile's AUTH_SOURCE unless --auth-source is given".
- Tests: (a) profile `ad` + `--user admin --auth-source Local` posts the
  legacy `localItem` form and the watch uses `"Local"`; (b) profile `ad`
  for host A + `--host B` posts `localItem` to B, no lookup; (c) profile
  `ad` + `--user` only keeps `ad` (the intended default).

### B2. The login POST follows 307/308 redirects with the password in the body, to any host and over plain http

`src/vcfcf_common/ui_login.py:205-206`. Authority: RULE-008
(`knowledge/rules/`), the brief's credential-destination requirement; the
module's own claim that the lookup and post go to one host.

`session.post(...)` uses requests' default `allow_redirects=True`.
requests (2.32.5 here, `SessionRedirectMixin.resolve_redirects`) drops the
body for 301/302/303 but keeps method and body for 307/308, strips only
`Authorization`, and does not refuse an https to http downgrade.
Confirmed by running a scripted transport adapter on a real
`new_session()`: a 307 `Location: http://evil.example/steal` from the
login POST produced a second POST to `http://evil.example/steal` carrying
`password=...` in clear, for both a directory source and the Local path.

Pre-existing in all three copies this module replaces, so not a
regression, but this branch makes `ui_login` the one path for every
`/ui/` credential and now feeds it directory (enterprise-wide) passwords.
A load balancer or reverse proxy that answers 307/308 to an http or
different-host URL (a real misconfiguration, no attacker needed, and
with `VERIFY_SSL=true`) sends the password where the operator never
pointed it. The server is measured to answer the POST with 200 always
(`ok` or `?`), so not following costs nothing.

Fix: `session.post(..., allow_redirects=False)`; if `300 <= status < 400`,
raise `UILoginError(f"UI login on {host}: the login POST was redirected
(HTTP {status}); the redirect was not followed.", posted=True,
status=status)` without naming the Location. Teach `FakeUIHttp.post` to
honour `allow_redirects` and add a test that a 307 yields exactly one
POST. (The distribution-template follow-up must do the same; see below.)

## WARNING

### W1. An unexpected login answer is copied into the exception message and `.body`; a body that echoes the form leaks the password

`src/vcfcf_common/ui_login.py:182` (message) and `:212` (`body=body[:200]`),
and through `UIClientError(str(exc), body=exc.body)` at
`src/vcfcf_dashboards/ui_client.py:287`. Authority: RULE-008; the module
docstring's own promise (lines 23-24). Confirmed by running: a POST answer
`<html>you sent password=<pw></html>` produced a `UILoginError` whose
`str()` and `.body` both contain the password, which every caller prints
to stderr (`_abort(str(e))`, CLI error lines).

Pre-existing (the old code printed the whole `r.text!r`), and VCF Ops has
not been seen echoing, but the HTML branch of the answer table is
"not yet observed" and a proxy error page can reflect a request.
`test_no_failure_message_carries_the_password` passes only because its
fake never echoes.

Fix: in `ui_login`, before using `body`, `if password: body =
body.replace(password, "<redacted>")`; and for a body that starts with
`<` report "an HTML page (N bytes)" rather than its text. Add a test with
an echoing fake asserting the password is in neither `str(e)` nor `e.body`.

### W2. `getAuthSources` follows redirects, so the id can come from a different host

`src/vcfcf_common/ui_login.py:90-91`. Confirmed by running: a 302 from the
lookup to `https://evil.example/x` returning a JSON list was accepted and
its id posted (to the right host). The credential still goes to the
profile's host, so this is steering, not exposure; but the resolution is
meant to be "on this host" (wire doc §Discovery: ids are per-instance).
Fix: `allow_redirects=False`; any non-200 is the existing "could not read
the auth sources ... no credential was sent" error. Test it.

### W3. The extractor posts a directory profile's password to the Local login

`src/vcfcf_extractor/cli.py:348-395` (`_resolve_credentials` reads the
profile's USER/PASSWORD but drops its AUTH_SOURCE), consumed at
`src/vcfcf_extractor/extractor.py:571,650,662`;
`_build_ui_client` at `extractor.py:76-106`. Authority: the brief's own
rule ("falling back to Local for a profile that names a non-Local source
would send a directory password to the local login; that must not
happen"). Inferred by reading (no extractor run).

A profile with `AUTH_SOURCE=ad` and a UPN user, used with
`python3 -m vcfcf_extractor`, sends that directory password to the local
`localItem` login (and the Suite API client defaults to `Local` too). It
fails with "credentials refused for source 'Local' (the local account).
Check the profile's USER and PASSWORD", which points the operator at the
wrong thing. The docstring now calls this consistent ("the two agree");
it is consistent, and consistently wrong for a non-Local profile, and it
is the one `/ui/` caller left that ignores the profile while every other
one honours it. Pre-existing, but in code this branch rewrote.

Fix: return `creds.auth_source` from the extractor's
`_resolve_credentials` (same `--host`-override rule as B1), pass it to
`_build_ui_client(..., auth_source=...)` and
`VCFOpsClient(..., auth_source=suite_auth_source(...))` in
`_build_sm_client`. Test both factories receive it.

### W4. Test gaps on the stop-before-post paths and the override

`tests/test_ui_login_auth_source.py:164-169` covers only an HTML answer.
Not covered: HTTP non-200, JSON of the wrong shape (dict), an empty list,
a list of non-dicts, an entry with `id: null`, a lower-case `sso_saml`.
I ran all of these (all stop, `posted=False`, no POST), so this is
coverage, not behaviour. `tests/ui_login_fakes.py:96` (`FakeUIHttp.post`)
swallows `allow_redirects` in `**kw`, so B2's fix cannot be tested until
the fake models it. No test pins the CLI-override behaviour (B1).
Fix: parametrize `test_unreadable_source_list_posts_nothing` over those
shapes; add the B1, B2, W1, W2 tests above.

## NIT

### N1. A profile that names the local entry by its display name

`src/vcfcf_common/ui_login.py:70-80`. `AUTH_SOURCE=Local Users` (8.18.7's
label) or `Local Account` (9.x) is not "local", so it takes the lookup
path. On the matching build the UI login resolves to `localItem` and
works, but `suite_auth_source` sends `"Local Users"` to the Suite API
(the watch then reports UNCHECKED); on the other build the install now
stops "not found", where `origin/main` logged in. Fix: in `ui_login`,
treat a resolved entry whose id is `localItem` as local (post the legacy
form), and have `suite_auth_source` map `local users` / `local account`
to `"Local"`.

### N2. Answer mapping uses equality; the page JS matches by content

`src/vcfcf_common/ui_login.py:179-182`. The wire doc §The form lists
`<!-- SessionResolve_Page -->` / `<!-- Index_Page -->` (reload) and
`forceLogin` (answer table) which fall through to "unexpected answer".
Fix: substring match for the HTML markers, and add `forceLogin` to
`_BODY_MEANINGS`.

### N3. "Cannot connect" after the credential may have been sent

`src/vcfcf_managementpacks/installer.py:480-487` and
`src/vcfcf_extractor/extractor.py:105-111`. The `ConnectionError` wrapper
now spans the POST too, so a reset mid-POST reads as "Cannot connect ...
check VCFOPS_HOST". Fix: let `ui_login` raise its own error for a
transport failure after the POST (`posted=True`), or word the wrapper
"Connection to <host> failed during the /ui/ login".

## Answers to the brief's questions

1. **Credential exposure.** Password: only in the POST body. Not in any
   message `ui_login` builds, except W1 (server echo). `requests`
   exception `str()` names the URL and query (`vcf=1`,
   `mainAction=getAuthSources`), never the body; `PreparedRequest` repr is
   `<PreparedRequest [POST]>`. No logging handler, hook or
   `http.client.debuglevel` anywhere in `src/` (grepped). Cookie,
   `OPS_SESSION`, `csrfToken`: the decode failure names only the exception
   type (`from None`), the missing-token message lists key names only.
   Retries: none at this layer. Redirects: B2 (POST), W2 (lookup).
   Fixtures: `tests/ui_login_fakes.py` and the new tests use placeholders
   and a dummy CSRF. Failure messages name host, user and source (plus the
   source list from the server) and nothing else, W1 aside.
2. **Destination.** Host is fixed by the caller; the lookup response cannot
   change the POST URL. Same `Session`, same `verify` (run: `verify=False`
   on all four requests for a False profile; the CA bundle on all four for
   True; `new_session` keeps explicit False over `REQUESTS_CA_BUNDLE`). The
   server id is not validated as a UUID but is form-encoded safely (run:
   id `u&authSourceId=localItem&password=x` became
   `authSourceId=u%26authSourceId%3DlocalItem%26password%3Dx`). The POST
   does follow 307/308 with the body: B2.
3. **"No credential was sent."** True for not-found, ambiguous (exact and
   case-insensitive), SSO_SAML/VIDM/VIDB (any case), null id, HTTP 500,
   HTML, JSON dict, empty list, list of strings: each run, zero POSTs,
   `posted=False`. No path falls back to `localItem` or to posting the
   name. (The extractor's unconditional Local is W3, a different path.)
   A transport error on the lookup propagates before any POST.
4. **Local path.** Byte-identical: `requests` encodes
   `login_form(u, p, None)` to exactly the body of the `origin/main`
   installer dict (run). `None`, `''`, `Local`, `local`, `LOCAL`,
   ` Local `, `localItem` are all local; 8.18.7's `Local Users` naming is
   irrelevant on that path (the name field is ignored, wire doc §Q6).
   `VCFOpsUIClient(auth_source="localItem")` default and the old
   `from_env` mapping produce the same form. Display-name spellings: N1.
5. **`--user` with a non-Local profile.** B1. Inheriting the profile's
   source when only `--user/--password` are overridden is a defensible
   default for a directory user switching accounts, but not without an
   `--auth-source` escape, not for a different `--host`, and not
   undocumented.
6. **Call sites.** No remaining `localItem` form or hard-coded `"Local"`
   login outside `ui_login.py` in `src/` except the extractor (W3) and the
   out-of-scope templates. `default_suite_factory` is called only via
   `installer.py:1217-1235` (wrapped with the profile's suite name when it
   is the default); injected factories are test-only. `VCFOpsUIClient` is
   reached via `from_env` from `dashboards/cli.py:1187,1247,1302`,
   `handler.py:231,463`, `common/legacy_cleanup.py:566` (not in the brief's
   list; it now gains the lookup, correctly), and the two post-install
   factories. No `scripts/` caller.
7. **Account watch.** It runs only after a successful login with the same
   source name, and every failure line carries `_watch_note` for a
   non-Local profile (`installer.py:1287-1289,1446-1451`, and
   `session_note` into `restart_failed_accounts`). Construction does not
   authenticate, so an auth failure surfaces as the loud
   `ACCOUNTS UNCHECKED ... (Suite API auth source 'ad')`. No silent path
   found; N1 is the one way the UI and Suite sides can disagree, and it
   is loud.
8. **Ids across hosts.** No module or instance cache; `ui_login` looks up
   on every call; `_UISession` and `VCFOpsUIClient` build a fresh session
   per `login()`. `test_ids_are_not_reused_across_hosts` pins it.
9. **Kit / zip-staling files.** None changed: no file under
   `src/vcfcf_packaging/templates/`, no builder, `assembly.py`, any
   `render.py`, `template_version.py`, or any source listed in
   `src/vcfcf_managementpacks/buildkit.py`'s vendored map;
   `BUILDKIT_VERSION` untouched. No rebuild or template-version bump is
   owed by this branch.

## For the distribution-template follow-up (not counted here)

`src/vcfcf_packaging/templates/install.py:1067-1069` maps only the exact
string `Local` to `localItem` (`local`/`LOCAL` post `authSourceId=local`);
`install.ps1:3169` uses `-eq 'Local'`, which is case-insensitive in
PowerShell, so the two templates already disagree on `local`. The
follow-up must: reuse `is_local_source` semantics in both; do the
`getAuthSources` lookup with the same stop-before-post rules; not follow
redirects on either the lookup or the POST (`Invoke-WebRequest
-MaximumRedirection 0` in PowerShell, which otherwise re-posts on
307/308 too); redact the password from any echoed answer; send the Suite
name (`Local` literal) on the Suite side; and bump
`CURRENT_TEMPLATE_VERSION` in `src/vcfcf_packaging/template_version.py`
alongside the full `content-packager` rebuild, or no distributed bundle
will report itself stale.

## Checks re-run

- Validation chain (seven packages, `PYTHONPATH=src`, system python3
  3.14): all exit 0.
- Targeted: `tests/test_ui_login_auth_source.py` +
  `tests/test_install_account_restart.py`: 125 passed.
- Full suite: 5163 passed / 6 failed / 15 skipped (134 deselected), matching tooling. The six are the real-repo release/bundle validation tests in `test_release_naming_phase_v2_item1.py` (5) and `test_validator_phase2.py` (1); none touch auth.
- Probe script (scripted transport adapter on a real `new_session()`):
  stop-before-post shapes, form-encoding of a hostile id, lookup redirect,
  POST 307 (http and cross-host), echoed answer, transport error after
  POST, verify propagation; and `_resolve_credentials` with a `--host`
  and `--user` override. Results quoted above.
- Render regression / pak-compare: n/a (no renderer, builder or template
  touched).

## Not checked

- No live instance: nothing about the real server's redirect or echo
  behaviour is measured; B2 and W1 are about what the client does if it
  happens.
- The extractor end to end (W3 is from reading).
- `requests` versions other than 2.32.5 (older versions also keep the
  body on 307/308).
- The six suite failures tooling attributes to missing pak clones were
  not re-run against the main checkout's clones.
