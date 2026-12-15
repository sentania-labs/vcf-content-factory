# 2026-12-14: installer uninstall of a dashboard another administrator owns (8.18.7, 9.0.2, 9.1.1)

**Claim recorded here.** The distribution installers' uninstall (`install.py`
and `install.ps1`), run as local `admin`, cannot delete a bundle dashboard
listed as owned by a different administrator: the delete raises no error,
nothing is deleted, the dashboard is still listed on re-list, and the
installer reports it and exits 2. Until today this was measured only on 9.1.1
(`dashboard_delete_non_owner_2026-11-18.md`). Today's live QA ran it on
Aria Operations 8.18.7 (`devel_8_18`), VCF Operations 9.0.2 (`devel`) and VCF
Operations 9.1.1 (`devel_9_1`), with both installers. One direct measurement
on 9.0.2 (section 4) adds the HTTP status and response type the logs do not
carry.

**Answer.** On all three versions, with both installers, the non-owner delete
left the dashboard listed, and the run ended `Done with errors (1 delete
failure(s))`, exit 2. On 9.0.2 the direct measurement shows the non-owner
`deleteTab` answers HTTP 200 `application/json` (the full dashboard config) and
deletes nothing, and the owner's `deleteTab` then deletes it. For 9.1.1 the
QA run is confounded (section 3, an admin-owned copy under the same id
probably existed), so the 9.1.1 evidence remains the 2026-11-18 note.

> **Unsupported endpoints.** `deleteTab` and `getDashboardList` are Struts UI
> calls (`POST /ui/dashboard.action`), in neither OpenAPI spec, on the UI
> cookie session plus the `secureToken` form field. The
> `X-Ops-API-use-unsupported` header does not apply to them. They can change
> between releases without notice.

The QA agent's raw logs and helper scripts lived in session scratch and are
not committed; every line this note relies on is quoted below, so nothing
here depends on them (RULE-015). Times America/Chicago, from the log files'
modification times (end of each run).

## 1. Setup (from the QA helper script; the setup step itself was not logged)

There is no log of the setup import. What is known comes from the helper
script the QA agent wrote for A2/A3 and from the listings the uninstalls
printed:

- The helper loaded the distribution `install.py` as a module and, with the
  profile's AD account (`svc-vcf-cf@int.sentania.net`, Administrator role,
  Suite API token with `authSource` set to the AD source name), did:
  `Client.get_current_user()["id"]` as owner, `discover_marker_filename()`,
  read the bundle's `content/dashboard.json`, `_build_dashboard_zip("",
  dashboard_json, marker, owner, <AD user>, n_views=0, n_dashboards=1, ...)`,
  then **rewrote the marker file's content** to the unrelated UUID
  `00000000-0000-4000-8000-0000000000aa` and imported with
  `Client.import_content_zip` (`force=true`). With the marker content no
  longer equal to the owner id, the owner maps by `userName` to the AD
  account (the mapping rule in
  `2026-11-11-owner-mapping-dashboard-skip-reproduction.md`).
- An optional environment variable replaced the bundle dashboard's id
  `62652554-b2a7-46ef-a7cd-8163ab3b59f1` with another id (used for A3), and
  another skipped the marker rewrite.
- The dashboard is `[VCF CF] VKS Core Consumption` from the VKS Core
  Consumption Bundle.

The listings the uninstalls printed confirm the setup took effect: every A2
run lists the dashboard as `owner=svc-vcf-cf@int.sentania.net`. The import
envelopes of the setup step were not logged.

What preceded A2 on each instance, from the log timeline:

| Instance | Immediately before A2 | Consequence |
|---|---|---|
| 8.18.7 | A1 `install.ps1` uninstall, 18:49:38: `OK  Deleted (gone from the listing): [VCF CF] VKS Core Consumption` | no admin copy; the AD-owned dashboard was the only one |
| 9.0.2 | A1 `install.ps1` uninstall, 18:54:29: same `OK  Deleted (gone from the listing)` line | no admin copy |
| 9.1.1 | `A2_91_py_setup_install`, 18:42:19: a full bundle install **as `admin`** (`OK  Owner user ID: 33ebfccb-dc9f-4cc6-95d4-a9c8b4a1f348`, `OK  Imported 1 dashboard`) | an admin-owned record under the same id existed before the AD import; see section 3 |

## 2. A2: uninstall as `admin` of the AD-owned dashboard

Every A2 run printed `Authenticating as admin@<host> (auth: Local)` and
`OK  UI session established`. The dashboard step, verbatim (identical text in
every one of the six logs, `install.py` and `install.ps1`, all three
instances):

```
[3/7] [VKS Core Consumption Bundle] Deleting dashboard(s) (1)...
  WARN  Dashboard NOT DELETED: '[VCF CF] VKS Core Consumption' (62652554-b2a7-46ef-a7cd-8163ab3b59f1, owner=svc-vcf-cf@int.sentania.net) still listed after the delete (the server answered 200); likely cause: listed owner 'svc-vcf-cf@int.sentania.net' differs from session user 'admin'; on 9.1.1 only the owner's delete deletes (8.18.7 and 9.0.2 not measured). Delete it in the VCF Operations UI (Manage Dashboards) signed in as 'svc-vcf-cf@int.sentania.net', then run the uninstall again; a copy under the same id owned by another account also produces this: when two owners hold one id, each account lists only the other's copy, so deleting the session's own copy leaves its listing unchanged. A DASHBOARDS content export, or a listing as the owner, settles it
```

Closing lines and exit code per run:

| Instance | Installer | Ended (log mtime) | Other content in the same run | Closing | Exit |
|---|---|---|---|---|---|
| 8.18.7 | `install.py` | 18:50:09 | report, view, 8 SMs `not found (already removed?)` | `Done with errors (1 delete failure(s)):` + the WARN, `(10 item(s) were already absent)` | `EXIT=2` |
| 8.18.7 | `install.ps1` | 18:50:26 | same | same | `EXIT=2` |
| 9.0.2 | `install.py` | 18:55:24 | same | same | `EXIT=2` |
| 9.0.2 | `install.ps1` | 18:55:31 | same | same | `EXIT=2` |
| 9.1.1 | `install.py` | 18:45:26 | `OK  Deleted: [VCF CF] VKS Core Consumption Report`, `OK  Deleted: [VCF CF] VKS Core Consumption by vCenter`, 8 `OK  Deleted:` SM lines | `Done with errors (1 delete failure(s)):` + the WARN (no "already absent" line) | `EXIT=2` |
| 9.1.1 | `install.ps1` | 18:45:49 | report, view, 8 SMs `not found (already removed?)` | same as 8.18.7 | `EXIT=2` |

### What the logs show

- The re-list after the delete still contained id
  `62652554-b2a7-46ef-a7cd-8163ab3b59f1`, listed with owner
  `svc-vcf-cf@int.sentania.net`. The installer prints `NOT DELETED ... still
  listed after the delete` only from its post-delete `getDashboardList`
  (`_delete_dashboards_verified`, `remaining`); a failed re-list prints
  `Dashboard delete NOT VERIFIED` instead, which appears in no log.
- The delete request did not fail at the transport level. A raise there
  prints `Dashboard batch delete failed: ...`, which appears in no log. For
  `install.py` that means a 2xx status (`delete_dashboards` calls
  `raise_for_status()` and does not parse the body). For `install.ps1` it
  means a 2xx status **and** a JSON body (`Invoke-WebRequest` throws on
  non-2xx and `Invoke-DashboardAction` pipes the body to `ConvertFrom-Json`).
- The next run on the same instance (`install.ps1` after `install.py`) still
  found it listed, so it survived two non-owner uninstalls on each instance.
- Exit 2 every time, with the dashboard named in the closing list.

### What the logs do not show

- **The HTTP status code.** `(the server answered 200)` is fixed text in the
  warning template, not a value read from the response. The logs prove "2xx"
  (and, for `install.ps1`, "JSON body"), nothing finer. Section 4 measures it
  on 9.0.2.
- The response body of the delete.
- The setup import's envelope, or any listing taken as the AD account.
- Whether a second record under the same id existed (the installer warns
  about this case in the same line; only a DASHBOARDS export or a listing as
  each owner settles it, and neither was taken).

## 3. The 9.1.1 confound

On 9.1.1 the setup was a full bundle install as `admin` at 18:42:19, which
put an **admin-owned** `62652554-...` on the instance, followed by the AD
import with the rewritten marker. The 2026-11-18 note (Q5) measured that an
import mapped to a different owner adds a second record under the same id,
and that each account then lists only the other's copy. Consistent with that,
the 9.1.1 `install.py` run deleted the report, view and super metrics (they
came from the admin install), and its listing showed the AD-owned copy. So
the first 9.1.1 run may have deleted admin's own copy while its re-list showed
the AD copy (the "same id" case its warning names), and only the second run
(`install.ps1`) is a pure non-owner case, and only if the first run did
delete admin's copy. The logs cannot tell which. 8.18.7 and 9.0.2 do not have
this problem: each had just been cleaned by an A1 uninstall that verified the
dashboard gone.

The clean 9.1.1 measurement is the 2026-11-18 one (second local administrator
account, direct requests): a non-owner `deleteTab` is a 200 no-op.

## 4. Direct measurement on 9.0.2 (`devel`, 2026-12-14 ~20:36)

One probe dashboard, `[VCF CF] PROBE nonowner delete Dashboard`, id
`0e1a7a1e-5e1d-4c0f-9a00-0000000000d1`, one TextDisplay widget, rendered by
`vcfcf_core` (`load_dashboard`, `render_dashboards_bundle_json`) and zipped
by the installer template's `_build_dashboard_zip`.

1. **Import as the AD account** (profile `devel_ad`, Suite API token with the
   source name): owner id = the AD user's id (`66e95f59-...`), marker file
   content rewritten to `00000000-0000-4000-8000-0000000000aa`, as in the QA
   setup. Envelope: `DASHBOARDS total 1 imported 1 skipped 0 failed 0 state
   FINISHED`.
2. **Listing as local `admin`** (installer `UIClient`): `owner
   svc-vcf-cf@int.sentania.net`, `locked true`.
3. **Non-owner delete as local `admin`**, through the installer's own
   `UIClient.delete_dashboards` (the call `_delete_dashboards_verified`
   makes), response captured from the session:
   **HTTP 200, `application/json;charset=UTF-8`, 912,309 bytes, a JSON object
   with keys `dashboardConfig` and `interactionTypes`.** No exception.
4. **Re-list as `admin`**: still listed, same owner, `locked true`. Nothing
   deleted.
5. **Owner delete**: UI login as the AD account with the measured non-local
   shape (`getAuthSources`, then `authSourceId` = the AD source's UUID; body
   `ok`), listing as the AD account showed it `locked false`. The same
   `delete_dashboards` call answered **HTTP 200, `text/html;charset=UTF-8`,
   1,125 bytes** (body not captured).
6. **Re-list**: absent from the AD account's listing and from `admin`'s.

So on 9.0.2: the non-owner's `deleteTab` is the same 200-with-config no-op
measured on 9.1.1, and the owner's delete deletes. (The installers' own UI
login cannot sign in a non-Local user yet; step 5 used the shape recorded in
the PR #390 branch's `wire-formats/auth_source_wire_formats.md`, section
"Non-local UI login (measured 2026-12-14)".)

Side observation, not explained: the owner's successful delete answered
`text/html`, not the JSON config an owner's delete returned on 9.1.1 and that
`admin`'s owner deletes returned in today's A1 `install.ps1` runs (which
printed `Deleted (gone from the listing)`, so their body parsed as JSON). The
2026-11-18 note saw an HTML Struts error panel from a brand-new account's
first `deleteTab` calls, which deleted nothing; here an HTML answer came with
a real delete. If an owner's delete can answer HTML, `install.ps1`
(`ConvertFrom-Json` on the `deleteTab` body) would report `Dashboard batch
delete failed` for a delete that happened. Not measured through
`install.ps1`.

## 5. A3: two dashboards with the same name, different ids and owners

Setup (not logged): a second dashboard named `[VCF CF] VKS Core Consumption`
under id `11111111-2222-4333-8444-555555555555`. The uninstall listings show
it owned by `admin`, next to the AD-owned `62652554-...`. How the admin-owned
copy was imported is not in the logs.

Every A3 run, both installers, all three instances, printed verbatim:

```
[3/7] [VKS Core Consumption Bundle] Deleting dashboard(s) (1)...
  WARN  Dashboard '[VCF CF] VKS Core Consumption': 2 dashboards carry this name (11111111-2222-4333-8444-555555555555 (owner=admin), 62652554-b2a7-46ef-a7cd-8163ab3b59f1 (owner=svc-vcf-cf@int.sentania.net)); none deleted. In the VCF Operations UI (Manage Dashboards), delete the copies (they show under this name), each signed in as its owner, then run the uninstall again
```

and closed with `Done with errors (1 delete failure(s)):`, the same WARN,
`(10 item(s) were already absent)`, `EXIT=2`.

| Instance | `install.py` (ended) | `install.ps1` (ended) |
|---|---|---|
| 8.18.7 | 18:50:54, `EXIT=2` | 18:50:59, `EXIT=2` |
| 9.0.2 | 18:56:04, `EXIT=2` | 18:56:11, `EXIT=2` |
| 9.1.1 | 18:47:44, `EXIT=2` | 18:47:55, `EXIT=2` |

What this shows: by design the installers send **no** delete when two
listed dashboards share the bundle's name (`_uninstall_dashboards` skips to
the warning), so A3 measures the refusal, not a delete. Both copies were in
`admin`'s listing on all three versions, so a same-name dashboard under a
different id and a different owner coexists with the original. What it does
not show: any delete call, any re-list after one, or which copy a
name-keyed import would have replaced.

## 6. Clean-up

Section 4's probe dashboard: deleted by its owner, absent from both accounts'
listings, no other `PROBE` dashboard listed on `devel` afterwards. Import task
`FINISHED` (idle). UI sessions logged out (both accounts), the AD account's
Suite API token released, the `admin` token released. One AD Suite API login
and one AD UI login, both with the correct credentials and shape; no
failed attempt. The QA run's own dashboards (`62652554-...` and
`11111111-...`) are the QA agent's to clean up and were not touched here.

## Not determined

- The HTTP status of the non-owner delete on 8.18.7 (inferred 2xx from the
  installers' behaviour; not captured) and on 9.1.1 in today's run (the
  2026-11-18 note has it: 200).
- Whether today's first 9.1.1 run deleted admin's same-id copy (section 3).
- Why the AD owner's successful delete on 9.0.2 answered `text/html`, and what
  the body was.
- Whether `discardDashboards` (the administrator path found on 9.1.1) works on
  8.18.7 and 9.0.2.
