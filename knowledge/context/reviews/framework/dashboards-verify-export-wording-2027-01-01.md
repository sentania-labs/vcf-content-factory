# Framework review: `sync --verify-export` attribution, wait line, deadline floor

- Date: 2027-01-01
- Branch: `tooling/verify-export-wording`, uncommitted working tree against `origin/main` (5e659ebd)
- Scope: `git diff origin/main -- src tests` (4 files: `src/vcfcf_core/dashboards/materialization.py`, `src/vcfcf_dashboards/cli.py`, `src/vcfcf_dashboards/client.py`, `tests/test_dashboard_export_verify.py`)
- Area: `src/vcfcf_dashboards/` (client, cli), `src/vcfcf_core/dashboards/materialization.py`
- Verdict: **APPROVE** (0 BLOCKING, 2 WARNING, 4 NIT)

The three claimed changes do what they say on the three live sequences, and
no path was found that passes a broken export. Two reporting gaps remain,
both in code this branch wrote.

## Checks re-run

| Check | Result |
|---|---|
| Test suite (`pytest tests -n auto --dist=loadgroup`) | 5527 passed, 66 skipped, 0 failed |
| Seven-package validate chain | all seven rc 0 |
| Render regression | n/a: no render, loader or builder path in the diff |
| pak-compare | n/a |
| Replay probe (fake clock, real `verify_dashboard_export` and `describe_export_verify`, 23 sequences) | results below |

## Claims, checked

**1. Attribution.** Each sentence is emitted only when its evidence holds.

| Sequence | Prior reads | Verdict | Sentence |
|---|---|---|---|
| Live run 1 (`control_run1.log`): present after import, gone after the 180 s wait, gone at every verify read | `[True, False]` | FAILED on verify's first read, 1 read, no WAIT line | seen, then gone |
| Live run 3 (`sync_broken3_devel_9_1.log`, `--skip-materialization-check`): building for 12 reads, then gone | none | FAILED at the 13th read | seen, then gone |
| Good case (`sync_devel_9_1.log`): building, then built | `[True, True]` | OK, output line identical in form to the live one | n/a |
| Repair re-sync over an already-broken owner, export restored at the rebuild | `[False]` | OK after polling | n/a |
| Repair re-sync that never recovers | `[False]` | FAILED at the deadline | "most likely broken before", names an earlier dashboard and this sync's, neither as certain |
| Already-broken owner, check skipped or import changed no dashboards | none or `[]` | FAILED at the deadline | "cannot tell", claims neither |
| `[False, True]`, then gone | | FAILED at once | seen, then gone (the missing-after-import flag is masked, correctly) |

"Seen, then gone" says "probable cause", not certain. "Missing after import"
is only set when `prior[0]` is False and no read of the run, the check's or
verify's, ever held the entry, so "at every read since" is true of every
read that succeeded. The materialization check appends only on a successful
read and only when it has an owner id; the bundle-sync handler does not pass
`owner_reads` and is unaffected.

**2. Wait line.** Owner-missing wording is printed only when the latest
successful read was owner-missing. The building line is byte-identical to
`origin/main`.

**3. Floor.** The first read runs before any deadline arithmetic, so zero
reads is impossible. Every early exit returns the last read's own state or
raises; none returns OK unless a zip held every synced dashboard built.
Timeout 0, 20 and 45 each read once: building gives UNVERIFIED rc 1, built
gives OK. A 170 s first read against a 180 s timeout reads once and reports
UNVERIFIED. `export_content_zip` raises its timeout only after
`monotonic() > deadline`, so the `>= budget` test for a cut-off read holds
against the real helper, not just the fixture.

**`on_wait` signature.** The only caller of `verify_dashboard_export` is
`cli._report_export_verify`. `handler.py`, `vcfcf_managementpacks/post_install.py`
and `templates/install.py` use the materialization check's two-argument
`on_wait`, which did not change.

**Templates and stamp.** Nothing under `src/vcfcf_packaging/` or
`src/vcfcf_core/packaging/` changed; `templates/install.py` carries its own
materialization code and has no export verification. No rebuild, no
`CURRENT_TEMPLATE_VERSION` bump needed.

**Existing tests.** The edits to existing tests follow the stated behavior
change (one read fewer, 30 s shorter, new wording). No assertion on verdict,
label or exit code was removed or loosened.

## Findings

### W1. The cut-off rule forgets earlier real failures, and hides long hangs

`src/vcfcf_dashboards/client.py:1198` and `:1226`. Authority: the field's own
contract at `src/vcfcf_core/dashboards/materialization.py:309` ("Set when the
reads after the one this verdict came from failed"), and the brief's claim 3
("when the *only* failure was the deadline cutting off the last poll").

`cut_off` is decided from the last failure alone. Probe: good read at 0 s,
two fast 503s, final read runs its 30 s budget out. Result: `read_error ==
""`, and the message reports a 100 s old reading as "after waiting 101 s"
with no tail. On `origin/main` the tail was there. Two reads failed for a
real reason and the verdict says nothing.

Same rule, second effect: any read in the last 180 s of the window is
"capped". A read started at 600 s with 120 s of budget that hangs the whole
120 s (an export measured at 14 to 18 s) is also dropped without a word.
With the floor in place a cut-off read always had at least about 30 s, so
"only times out and tells nothing" no longer describes it.

Fix: remember the last failure that was not a cut-off since the last good
read, and report that one when the final read is cut off. For the cut-off
itself, say the reading's age rather than nothing, in wording that does not
blame the export (for example "the last read was still running at the
deadline, so this reading is N s old"). Add a test for good, 503, cut-off.

### W2. "Seen, then gone" now fails on verify's first read, from one reading

`src/vcfcf_dashboards/client.py:1203-1207`. Authority: the new WAIT line
itself (`cli.py:762`, "still polling in case it is a transient read") and
`export_content_zip` (`client.py:860-921`), whose download is "the last
export" with no operation id, so a concurrent export by anyone else on the
instance can be what comes back.

Probe: prior `[True, True]`, verify reads missing once, then building, then
built. Result: FAILED rc 1 after 16 s, "one of this sync's dashboards is the
probable cause". On `origin/main` the same sequence polled on and ended OK,
because verify had not yet seen the entry itself. Fail-at-once on a single
reading already existed for reads 2 to N; this diff extends it to read 1,
which is every default run. No transient owner-missing read has been
observed (the one odd capture in the scratch run was an HTTP 400 body, which
the real code raises on), so this is a WARNING, not a blocker. But the no-
prior path tolerates a transient and the seen-earlier path does not, and the
tool's own wording says transients are expected.

Fix: on seen-then-gone, take one confirming read before failing (after
`poll_s`, or at once if less than a poll is left). Costs about 45 s on the
failing path only. Test: missing once then back must end OK; missing twice
must still fail without polling to the deadline.

### N1. WAIT line after a failed first read still says "not yet built"

`client.py:1218-1219`, `cli.py:768`. When no read has succeeded yet,
`owner_missing` is False and the line reads "N synced dashboard(s) not yet
built in the export", which is the same kind of misstatement this branch
fixes. Also the docstring (`client.py:1149`) says "the latest read"; it is
the latest successful one. Fix: tell `on_wait` the latest read failed and
give it its own wording.

### N2. Floor is off by under a second on a real clock

`client.py:1186`, `:1213`. After the shortened last sleep the budget is
`int(deadline - now)`, which is 29 once any time passes, so "none starts with
less than `min_read_s`" holds only on the fake clock. Fix: round the budget
up, or compare against the floor with a one-second tolerance in the doc.

### N3. New dataclass field inserted mid-signature

`materialization.py:308`. `owner_missing_after_import` sits before
`read_error`, which shifts the positional order of `ExportVerifyResult`, a
class the core wheel exports. Every in-repo construction uses keywords, so
nothing breaks here. Fix: move the field after `read_error`.

### N4. Test gaps

No test for `[False, True]` then gone, for `owner_reads_before=[]`, or for
the "import changed no dashboards" path handing verify an empty list. All
three behave correctly in the probe; they are just unpinned.

## If shipped as-is

Verdicts and exit codes are right on every sequence tried. An operator
whose export fails intermittently near the end of the window gets a stale
verdict with no note that it is stale (W1), and a single odd export read at
the start of verification fails a good sync and points at its dashboards
(W2).
