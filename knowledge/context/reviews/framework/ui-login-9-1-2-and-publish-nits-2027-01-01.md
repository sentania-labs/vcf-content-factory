# Framework review: /ui/ login on 9.1.2, verify-export wording, README retired dates

- Date: 2027-01-01
- Branch: `tooling/ui-login-and-publish-nits` (uncommitted working tree) against `main` `1cee2f4e`
- Gate: RULE-013, one round
- Verdict: **APPROVE** (0 BLOCKING / 2 WARNING / 5 NIT)

## What was reviewed

Every `src/vcfcf_*/` file in the diff, plus the tests and the wire-format
note it leans on:

| Area | Files |
|---|---|
| /ui/ login token | `src/vcfcf_common/ui_login.py`, `src/vcfcf_packaging/templates/install.py`, `src/vcfcf_packaging/templates/install.ps1` |
| verify-export / materialization wording | `src/vcfcf_core/dashboards/materialization.py`, `src/vcfcf_dashboards/cli.py`, `src/vcfcf_dashboards/client.py`, both templates |
| README retired dates | `src/vcfcf_packaging/readme_gen.py` |
| Version stamp | `src/vcfcf_core/packaging/template_version.py` |
| Docstring only | `src/vcfcf_dashboards/ui_client.py`, `src/vcfcf_extractor/extractor.py`, `src/vcfcf_managementpacks/installer.py` |

Authority for the login: `knowledge/context/wire-formats/auth_source_wire_formats.md`
section "OPS_SESSION on 9.1.2"; logout form:
`knowledge/context/api-surface/vcf_operations_api_surface.md` ("Logout: GET
/ui/login.action?mainAction=logout (returns 302)"); secrets: RULE-008.

## Checks re-run (by this reviewer, not taken from the author)

| Check | Result |
|---|---|
| Seven-package validate chain | all seven rc 0; working tree unchanged afterwards |
| Full suite, as CI runs it (`-n auto --dist=loadgroup --override-ini="addopts=" -m ""`) | 5908 passed, 66 skipped, 0 failed |
| Changed-area tests alone with `-rs` (7 files) | 406 passed, 0 skipped: the pwsh parity tests ran, they were not skipped |
| PowerShell scanner timing (pwsh 7, functions extracted from the template) | 224 KB measured-shape answer 460 ms; 385 KB dense-token document 718 ms; one 2.4 MB string 294 ms. No backtracking blow-up. |
| Scanner vs `json.loads`, 20 extra edge documents of my own | same answer on every one |
| `_git_retired_add_dates` against the real dist clone (read-only `git log`) | runs; see W2 for what it showed |
| Render regression / pak-compare | not applicable: no renderer or builder touched |

The system `python3` has no pytest. The suite was run from a throwaway venv
in scratch space built from `requirements.txt` + `requirements-dev.txt`.
Windows PowerShell 5.1 was not available; the 5.1 statements below are from
reading the code, not from a run.

## Findings

### WARNING

**W1. A login the server accepted can still be left open: the two Python
copies only close it on `RequestException`.**
`src/vcfcf_common/ui_login.py:400-417`,
`src/vcfcf_packaging/templates/install.py:1386-1409`.

Authority: `auth_source_wire_formats.md` states "All three logins now log
the session out on any failure after the POST answered ok". That holds for
`install.ps1` (its `catch` takes everything, then `if ($fail -and
$accepted)` logs out). It does not hold for the Python copies, whose
handler is `except requests.exceptions.RequestException`.

Shown with the repo's own fake (`tests/ui_login_fakes.FakeUIHttp`, opaque
cookie, exception raised at the global-data GET):

```
CookieConflictError is RequestException: False
escaped: CookieConflictError | logouts: 0 | still logged in: True
escaped: KeyboardInterrupt   | logouts: 0 | still logged in: True
```

Concrete scenarios:

- `session.cookies.get("OPS_SESSION")` (`ui_login.py:405`, `install.py:1394`)
  raises `requests.cookies.CookieConflictError` when the jar holds the name
  under two paths or domains. It is a `RuntimeError`, so it passes the
  handler, the session stays open, and in `VCFOpsUIClient.login` it is not
  a `UILoginError` either, so the operator gets a traceback and then
  `concurrentSessionDetected` on the next login.
- Ctrl-C between `ok` and the return. None of these sessions sets a timeout,
  so a stalled `index.action` or a stalled 200 KB global-data answer leaves
  Ctrl-C as the only way out, and that is exactly the window in which the
  session is open and unclosed.

Not a regression (main leaks on every failure here), but the claim and the
code disagree and the three copies diverge. Smallest fix: in both Python
copies, close on anything once `accepted` is true, e.g. `except
BaseException: _close_note(...); raise` around steps 3 and 4 (keep the
worded `RequestException` branch as is), and add one test per copy that
raises a non-requests exception after `ok` and asserts one logout.

**W2. "README row wins" freezes dates the old mtime bug already wrote.**
`src/vcfcf_packaging/readme_gen.py:966` (precedence in
`_collect_retired_rows`), docstring at `:914-925`.

The change treats git as better than mtime, then never asks git when the
README has a date. The published README already carries drifted dates.
Read-only check of the local dist clone
(`../vcf-content-factory-bundles`, full history, not shallow):

| Row | README says | git add under `retired/` |
|---|---|---|
| `management-packs/synology-diskstation-managementpack.zip` | 2026-07-07 | 2026-06-11 UTC (commit `6fd82af`, "2 retired") |
| `management-packs/unifi-controller-managementpack.zip` | 2026-07-07 | 2026-06-11 UTC |
| `management-packs/unifi-network-integration-managementpack.zip` | 2026-05-20 | 2026-05-20 |
| `ThirdPartyContent/dashboards/idps-planner.zip` | 2026-04-28 | 2026-04-28 |

The 07-07 value was written by publish `f1b2a5a` (2026-07-08, "0 retired"):
the bug this change fixes. With the new order those two rows say
2026-07-07 forever, and any other clone-time date already published is
kept the same way. The test
`test_the_readme_row_wins_and_git_is_not_asked` pins that order.

Smallest fix: when git can answer and the clone is not shallow (`git
rev-parse --is-shallow-repository` is `false`), take the git add date first
and the README row second; keep README-first only for a shallow clone or
no git. That also removes the "shallow clone reads the boundary commit"
caveat as a silent case. If README-first is a deliberate choice, say so in
the docstring and correct the two rows by hand once.

### NIT

**N1. The cleanup logout has no timeout.** `ui_login.py:522`,
`install.py:1286`. After a dropped connection the error now waits on a
second request with no bound (the OS connect timeout on a black-holed
host, about two minutes) before it prints. A short `timeout=` on the
logout GET only would keep the error prompt. `install.ps1` is bounded by
HttpClient's 100 s default.

**N2. Stale docstring in a touched file.**
`src/vcfcf_managementpacks/installer.py:420-421` still says "CSRF token
comes from the base64-decoded OPS_SESSION cookie"; the `login()` docstring
60 lines below was corrected, this one was not.

**N3. Template-version history entry lists two of the three retired
messages.** `src/vcfcf_core/packaging/template_version.py:31-33` names
"Failed to decode OPS_SESSION cookie" and "csrfToken not found in
OPS_SESSION payload" as gone. "OPS_SESSION cookie not received -- check
credentials and auth source" also changed (new wording, and it now comes
after one more request and a logout). An operator grepping for the old
line finds nothing. The rest of the entry checks out against the diff.

**N4. `_git_retired_add_dates` edge cases, all ending in a wrong-but-plausible
date rather than an error.** `readme_gen.py:855-901`.
- `core.quotePath=false` stops octal-quoting of non-ASCII only. A name with
  `"`, `\` or a control character is still C-quoted by git, and `ln.strip()`
  (`:896`) drops leading or trailing spaces, so such a path never matches
  its key and the row is dated today on every run until a README row exists.
- A dist directory that is not a repo but sits inside another work tree
  passes `rev-parse --is-inside-work-tree`, so its rows are dated today
  instead of by mtime. `git rev-parse --show-toplevel` compared with
  `dist_repo` would tell the two apart.
- A file committed under `retired/` once, deleted, and moved back by the
  publish in progress gets the old commit's date, not today: the lookup
  cannot see that the current copy is uncommitted.
- Subprocess use itself is sound: argument list, no shell, `cwd` only,
  60 s timeout, `OSError`/`SubprocessError` caught, falls back to mtime.

**N5. One divergence left between the scanner and `json.loads`.** Past
Python's recursion limit `_json_object_token` answers None
(`RecursionError`) while `Get-UiJsonObjectToken` (explicit stack) still
answers the token. The parity matrix stops at depth 200. Harmless for the
real answer; worth one sentence where the rule is documented, since the
doc says "one rule".

## What was hunted and found sound

- **Redirects.** Every new request (`commonJS.action`, the cleanup logout)
  passes `allow_redirects=False` in both Python copies; `install.ps1` goes
  through `Invoke-UiHttp` (`AllowAutoRedirect = $false`). A test pins it
  (`test_the_global_data_request_follows_no_redirect_and_carries_no_credential`).
- **Logout raising.** `_close_note` / `_ui_close_note` catch `Exception`,
  `Get-UiCloseNote` catches all; each then reports "could not be logged
  out". A refused or unsent login is not logged out (tested).
- **RULE-008.** No cookie, token or answer text reaches a message: the
  no-token sentence takes host, a flag and a status only; the connection
  error carries the exception's type name only; the old `install.ps1`
  "Failed to decode OPS_SESSION cookie: $_" (which could quote the payload)
  is gone. Fixtures are synthetic (arithmetic byte sequence, placeholder
  UUID `00000000-0000-4000-8000-00000000c5f1`, placeholder passwords). The
  wire note records structure and key names, no values.
- **The PowerShell scanner.** Escapes, `\uXXXX` and surrogate pairs,
  structural characters inside strings, `secureToken` as a nested key, as a
  value, in an array, duplicated, case-colliding, empty key: all agree with
  `json.loads`. Malformed documents (trailing comma, garbage, two
  documents, bad numbers, raw control characters, BOM, NBSP) answer null.
  The string alternation is unambiguous, so matching is linear. Constructs
  used (`Stack[string]`, scriptblock `MatchEvaluator`, `switch
  -CaseSensitive`, `if` as an assignment value, `-ceq`) all exist in 5.1;
  not run on 5.1.
- **Cookie path on 8.18.7 / 9.0.2 / 9.1.1.** A readable cookie costs no
  extra request (tested in all three copies). The decode is stricter than
  the old lenient `b64decode`, but a cookie that fails it now falls through
  to the global-data request instead of failing the login, so strictness
  cannot break a version that worked. The doc records the three versions'
  cookies as checked live; that is the author's measurement, not mine.
- **`ExportVerifyResult`.** `reads` is appended last with a default; the
  only constructors (`materialization.py:363`, one test helper) use
  keywords. `reads == 1` implies no sleep (every sleep is followed by a
  read), so "at the first read, with no wait" cannot be said after a wait.
- **The "resolves the warning" tail.** Only on `EXPORT VERIFY OK`, only for
  names whose state was `INCOMPLETE` (the state printed as
  `MATERIALIZATION INCOMPLETE`), and both checks use the same dashboard
  list and the same `is_incomplete` rule.
- **Anchors `00d3382` / `6c59f6b`.** No renderer default, coordinate
  convention or key derivation is touched; nothing here reaches the
  content-import path.

## Stale-zip discipline

`src/vcfcf_packaging/templates/` changed, and `CURRENT_TEMPLATE_VERSION`
was bumped to `2027-01-01-2` with a history entry, so already distributed
bundles will report stale. Every dist zip is stale until rebuilt: the PR
must carry the `content-packager` rebuild of every manifest in `bundles/`
(CLAUDE.md "After tooling changes").

## If shipped as-is

Rebuilt bundles and the factory CLIs log in on 9.1.2 and close the session
on the failures that are likely in practice. An operator who interrupts a
stalled login with Ctrl-C on the Python installer can still lock the
account out for the console's session timeout (W1), and the dist README
keeps two retired dates that are about four weeks late (W2).
