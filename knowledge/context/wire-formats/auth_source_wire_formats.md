# Auth-source wire formats: VCF Ops 9.0.2 (non-local UI login measured on 8.18.7, 9.0.2, 9.1.1)

Captured 2026-04-28 against `vcf-lab-operations-devel.int.sentania.net`
and `vcf-lab-operations.int.sentania.net`. Companion to
`context/auth_vidb_oauth_flow.md` (VIDB-specific deep-dive) and
the design plan `knowledge/designs/auth-source-support-v1.md`.

This file documents the **wire formats** for auth-source
discovery, Suite-API token acquisition, and UI session login.
For the VIDB OAuth flow (which this file does NOT duplicate) see
`auth_vidb_oauth_flow.md`.

## Canonical taxonomy: `GET /suite-api/api/auth/sourcetypes`

Anonymous-token-required. Returns the full list of sourceTypes
the platform supports, regardless of which are currently
configured on the cluster.

```
GET /suite-api/api/auth/sourcetypes
Authorization: OpsToken <any-valid-token>
Accept: application/json
```

Response (verbatim, both labs):

```json
{
  "sourceTypes": [
    {"id": "VC", ...},
    {"id": "OPEN_LDAP", ...},
    {"id": "ACTIVE_DIRECTORY", ...},
    {"id": "SSO_SAML", ...},
    {"id": "VIDM", ...},
    {"id": "CSP", ...},
    {"id": "VIDB", ...}
  ]
}
```

`Local` and `VC_GROUP` do not appear. `Local` is synthesized by
the UI as `{id: "localItem", name: "Local Account", type: null}`.
`VC_GROUP` is materialized server-side when 2+ VC sources are
configured (the "All vCenters" aggregate); it appears in
`/api/auth/sources` but not in `/api/auth/sourcetypes`.

## Configured sources: `GET /suite-api/api/auth/sources`

```
GET /suite-api/api/auth/sources
Authorization: OpsToken <token>
Accept: application/json
```

Response shape (one element per configured source):

```json
{
  "sources": [
    {
      "id": "<uuid>",
      "name": "<operator-chosen name>",
      "sourceType": {"id": "<TYPE>", "name": "<TYPE>"},
      "created": 0, "lastModified": 0,
      "links": [{"href": "/suite-api/api/auth/sources/<uuid>", "rel": "SELF"}],
      "property": [
        {"name": "host", "value": "..."},
        {"name": "domain", "value": "..."},
        {"name": "common-name", "value": "userPrincipalName"},
        ...
      ],
      "certificates": []
    }
  ]
}
```

`property` is sourceType-specific. AD sources expose `host`,
`port`, `domain`, `base-domain`, `user-name` (the bind user),
`user-search-criteria`, `member-attribute`, `common-name`
(typically `userPrincipalName`), etc. VC sources have an empty
`property` array. VIDB sources expose `issuer-url`, `host`,
`tenant`. **No source response includes credentials.**

Single-source detail at `GET /api/auth/sources/{id}` returns the
same shape (one element, not wrapped in `sources`).

## UI dropdown source list: `/ui/login.action?mainAction=getAuthSources`

**Anonymous** — no token required. Used by the login page JS
to populate the auth-source combo box. Returns a different,
**flatter** shape than `/api/auth/sources`, with two
modifications:

1. Adds a synthesized `Local Account` entry (always first):
   `{"id": "localItem", "name": "Local Account", "description": null, "type": null}`.
2. Renames `sourceType.id` to `type` (string-valued) and drops
   the wrapper.

```bash
curl -sk "https://<host>/ui/login.action?mainAction=getAuthSources"
```

Response (devel example):

```json
[
  {"id": "localItem", "name": "Local Account", "description": null, "type": null},
  {"id": "3cf94d2a-...1f82", "name": "ad", "description": null, "type": "ACTIVE_DIRECTORY"},
  {"id": "5f7e628e-...5586", "name": "All vCenters", "description": null, "type": "VC_GROUP"},
  {"id": "5aa31ee3-...c99d", "name": "vcf-lab-mgmt", "description": null, "type": "VC"},
  {"id": "5827d79e-...0484", "name": "vcf-lab-wld01", "description": null, "type": "VC"}
]
```

This is the right endpoint for an install script to discover the
`(authSourceId, authSourceName, authSourceType)` triplet that
the `/ui/login.action` form expects. Anonymous, fast, no
chicken-and-egg with token acquisition.

## Suite-API password grant: `POST /suite-api/api/auth/token/acquire`

```
POST /suite-api/api/auth/token/acquire
Content-Type: application/json
Accept: application/json

{"username": "<user>", "password": "<pwd>", "authSource": "<source-name>"}
```

Three observed outcome classes:

### Outcome A — token minted (200)

```json
{
  "token": "<id>::<id>",
  "validity": <epoch-ms>,
  "expiresAt": "Wednesday, April 29, 2026 at 12:31:12 AM Eastern Daylight Time",
  "roles": []
}
```

`roles` is the **server's** view of the user's effective roles
at token-mint time, which is `[]` for any first-time federated
principal until an admin assigns one. Token is still usable —
authorization happens per-call, not at mint time.

Confirmed for: `Local`, `VC`, `VC_GROUP`. Empirically expected
for `OPEN_LDAP` and `ACTIVE_DIRECTORY` when the principal is
provided in NETBIOS or DN form (devel-AD specifics not
verified end-to-end; see Outcome B' below).

Token is used as `Authorization: OpsToken <token>` on subsequent
`/suite-api/` calls.

### Outcome B — server refuses password, advertises challenge (401 HTML)

```
HTTP/1.1 401
WWW-Authenticate: OpsToken, VCToken, SSO2Token, CSPToken, VIDBToken
Content-Type: text/html

<!DOCTYPE html>...<title>Not Authorized</title>...
We apologize. You are not authorized for the request.
```

Server **did not attempt** password verification — it advertised
the auth schemes it would accept instead. The `WWW-Authenticate`
list is *generic* (same five schemes regardless of source) and
does NOT identify a single "right" pre-mint flow. You must infer
from `sourceType`:

| sourceType | Implied pre-mint |
|---|---|
| `VIDB` | OAuth code exchange via `/acs/*` (requires `client_secret` we don't have) |
| `SSO_SAML` | SAML2 bearer assertion against an external IdP STS, header `Authorization: SSO2Token <saml>` |
| `VIDM` | VIDM OAuth (similar shape to VIDB) |
| `CSP` | VMware Cloud Services token, header `Authorization: CSPToken <token>` |
| `ACTIVE_DIRECTORY` (UPN form) | unexpected — see "Server-side surprises" below |

Confirmed for: `VIDB` (prod, both this probe and the earlier
2026-04-23 probe), `ACTIVE_DIRECTORY` with UPN-form principal
(devel).

### Outcome B' — server attempted password, returned JSON refusal (401 JSON)

```json
{
  "type": "Error",
  "message": "The provided username/password or token is not valid. Please try again.",
  "httpStatusCode": 401, "apiErrorCode": 401
}
```

No `WWW-Authenticate` challenge. Server validated the password
against the auth source's bind path and rejected. Distinguishable
from Outcome B by:

1. `Content-Type: application/json` (vs. `text/html`).
2. No `WWW-Authenticate` header.
3. Body is JSON with `apiErrorCode`.

Confirmed for: `ACTIVE_DIRECTORY` with NETBIOS-form (`int\vcf`)
or DN-form (`CN=vcf,...`) principal on devel.

## UI session login: `POST /ui/login.action`

The framework's UI session client lives at
`src/vcfcf_packaging/templates/install.py:937-981`. The full form
contract:

```
POST /ui/login.action
Content-Type: application/x-www-form-urlencoded
Cookie: JSESSIONID=<seeded by prior GET /ui/login.action?vcf=1>

mainAction=login
&userName=<user>
&password=<pwd>
&authSourceId=<id>
&authSourceName=<name>
&authSourceType=<type>
&forceLogin=false
&timezone=0
&languageCode=us
```

**Implemented (issue #318, 2026-12-14).** Every factory `/ui/` login now
goes through one function, `vcfcf_common.ui_login.ui_login`, which follows
the spec at the end of **Non-local UI login (measured 2026-12-14)** below:
a Local profile (unset, `local` in any case, or `localItem`) posts the
`localItem` triplet exactly as before with no lookup; any other source is
resolved by name through `getAuthSources` on that host, in that session,
before any credential is posted. Callers: `installer._UISession` (pak
`install` and `uninstall`), `vcfcf_dashboards.ui_client.VCFOpsUIClient`
(and so `post_install`, `post_install_content` and the dashboards CLI's
`from_env`), and `vcfcf_extractor.extractor._build_ui_client` (the
extractor passes the run's source to its UI and Suite API clients). Every Suite API session a pak install opens (the
account watch's `account_restart.default_suite_factory`, the
`post_install` and `post_install_content` suite factories) sends the
profile's source **name**, or the literal `"Local"` for any local
spelling. Not yet live-verified with the factory code; the measurements
below were made with direct requests. The distribution installers
(`src/vcfcf_packaging/templates/install.py` and `install.ps1`) keep their
own copy of the login, which sends a non-Local source's **name** as
`authSourceId` (shape F4, refused): they are not fixed.

Field source: the page's own JS in
`/ui/login.action` body. The `authSourceType` value comes from
`/ui/login.action?mainAction=getAuthSources`'s `type` field; for
the synthesized local entry the `type` is null and the page JS sends
the literal `"LOCAL"` (the factory sends `""`). The server ignores
both `authSourceName` and `authSourceType` (measured 2026-12-14,
below), so neither difference matters.

The response is a tiny string body. Observed values:

| body | meaning | next step |
|---|---|---|
| `ok` | auth and role check passed | `GET /ui/index.action` (no redirect-follow) to receive `OPS_SESSION` cookie |
| `role` | password verified, principal has zero Ops roles | UI declines session; assign a role and retry |
| `forceLogin` | session conflict (another active session for same user) | retry with `forceLogin=true` |
| `?` | generic refusal (HTTP 200 JSON, no Set-Cookie): a wrong `authSourceId` (a name instead of the UUID, or `localItem` for a directory user), a user form the source rejects (NETBIOS `DOMAIN\user`), or a redirect-flow source (VIDB/SSO_SAML/VIDM) driven by form-POST. They cannot be told apart; see the 2026-12-14 section |
| (HTML page) | not yet observed for `/ui/login.action` itself, but `/ui/index.action` returns HTML on success |

**JS dispatch logic** (excerpted from the live page):

```js
var authSourceType = "LOCAL";
var source = this.authStore.getById(authSourceId);
if (source && !Ext.isEmpty(source.data.type)) {
    authSourceType = source.data.type;
}

if (authSourceType == 'SSO_SAML') { this.logInSSOUser(); return; }
if (authSourceType == 'VIDM')     { this.logInVidmUser(); return; }
if (authSourceType == 'VIDB')     { this.loginVIDBUser(); return; }

// else -- form POST with the triplet above
```

Key takeaway: **VC, VC_GROUP, ACTIVE_DIRECTORY, OPEN_LDAP, and
Local all use the same form-POST path**. Only SAML/VIDM/VIDB
divert to redirect handlers we cannot drive headlessly. The
form-POST path's `body=='ok'` is the only successful response;
anything else is a failure mode.

## Non-local UI login (measured 2026-12-14)

Measured by api-explorer for issue #318 on all three devel instances,
VMware Aria Operations 8.18.7 (build 25423534, profile `devel_8_18_ad`),
VCF Operations 9.0.2.0 (25431135, `devel_ad`) and VCF Operations
9.1.1.0 (25795063, `devel_9_1_ad`). Source: an `ACTIVE_DIRECTORY`
source named `ad` (LDAPS 636, `domain` property `int.sentania.net`,
`common-name` `userPrincipalName`), and an AD account imported from it
holding the Administrator role. The profile holds the user as a UPN
(`<user>@int.sentania.net`) and `VCFOPS_<P>_AUTH_SOURCE=ad`. Every
password, cookie value, CSRF token and session id below is redacted.
The 9.1.1 instance had been restored from its collector that day; it
behaved like the other two in every respect measured.

**Unsupported endpoints.** `/ui/login.action` and the other `/ui/*.action`
calls are internal UI endpoints, not the Suite API. They are not in
either OpenAPI spec, and the `X-Ops-API-use-unsupported` header does not
apply to them. They can change between releases.

### The form (Q1)

The login page (`GET /ui/login.action?vcf=1`, anonymous, HTTP 200) has
no `<input>` form that posts. The ExtJS `login(force)` function builds
the POST, and it is the same on all three builds except that 9.1.1 adds
`uri` (the page's `?uri=` parameter, null when absent). The auth-source
combo box is `displayField: 'name'`, `valueField: 'id'`, defaulting to
`localItem`, filled from `login.action?mainAction=getAuthSources`.
`authSourceId` is the combo's value, so it is the source's **id**
(a UUID). `authSourceName` is the combo's display text, and
`authSourceType` is the store record's `type` (`"LOCAL"` when null).
`vcf=1` is added when the page was loaded with `?vcf=1`. There is no
hidden field, no CSRF token and no login nonce. The only pre-login
state is the `JSESSIONID` cookie (Path `/ui`) set by the page GET.

The page JS maps answer bodies to messages: `ok`, a body containing
`<!-- SessionResolve_Page -->` or `<!-- Index_Page -->` (reload),
`locked`, `role`, `controllerDown`, `casaIsDown`,
`notAllowedInteractiveLogin`, `SourceUnavailable`,
`MultipleDomainsExist` (asks for `username@domain.com` or
`domain.com\username`), `concurrentSessionDetected` (re-post with
`forceLogin=true`), and anything else as "Incorrect user name/password".
A locked account is deliberately shown as an incorrect login.

The local entry's display name differs by build: `Local Users` on
8.18.7, `Local Account` on 9.0.2 and 9.1.1. The server ignores it.

**The request that succeeds** (all three versions):

```
GET  /ui/login.action?vcf=1                -> 200 text/html, Set-Cookie: JSESSIONID (Path=/ui)
GET  /ui/login.action?mainAction=getAuthSources   (anonymous)
     -> [{"id":"localItem","name":"Local Account","type":null},
         {"id":"<ad-source-uuid>","name":"ad","type":"ACTIVE_DIRECTORY"}, ...]
POST /ui/login.action
Content-Type: application/x-www-form-urlencoded
Cookie: JSESSIONID=<redacted>

mainAction=login
&userName=<user>@int.sentania.net
&password=<redacted>
&authSourceId=<ad-source-uuid>
&authSourceName=ad
&authSourceType=ACTIVE_DIRECTORY
&forceLogin=false&timezone=0&languageCode=us
```

Success: HTTP 200, `Content-Type: application/json;charset=UTF-8`, body
exactly `ok`, and a fresh `JSESSIONID` set. Then
`GET /ui/index.action` without following redirects answers 302 and sets
`JSESSIONID` and `OPS_SESSION`. Location is `../vcf-operations/ui/` on
9.0.2 and 9.1.1 and `../vcf-operations` on 8.18.7. `OPS_SESSION` decodes
to JSON carrying `csrfToken`, exactly as for a local login.
On 9.1.1 it also carries `authSourceName` (`ad`), `authSourceType`
(`Active Directory`), `authSourceGroup`, `isAdmin`, `isSuperAdmin`,
`email`, `firstName` and `lastName`; 8.18.7 and 9.0.2 carry neither. The
existing login code needs only `csrfToken`, so nothing changes after
the POST.

### Failure signatures (Q2)

One attempt per shape per instance, correct password every time. The
results were identical on 8.18.7, 9.0.2 and 9.1.1:

| Shape sent | Answer |
|---|---|
| page triplet: UUID id, name `ad`, type `ACTIVE_DIRECTORY`, UPN | `ok` |
| UUID id, name `AD` (wrong case), type `ACTIVE_DIRECTORY` | `ok` |
| UUID id, name `""`, type `""` | `ok` |
| UUID id, bare username (UPN without `@domain`) | `ok` |
| UUID id, `int.sentania.net\<user>` (DNS-domain backslash, the page's own hint) | `ok` |
| Local triplet (`localItem`, `Local Account`, `""`), AD UPN | `?` |
| source **name** as id: `authSourceId=ad`, name `ad`, type `ACTIVE_DIRECTORY` | `?` |
| today's `VCFOpsUIClient.from_env` shape: `authSourceId=ad`, name `Local Account`, type `""` | `?` |
| UUID id, NETBIOS `INT\<user>` | `?` |

Every failure is the same answer: HTTP 200,
`application/json;charset=UTF-8`, the one-character body `?`, and no
`Set-Cookie`. A wrong source, a wrong id and a wrong user form cannot be
told apart from the response. The client can separate them only by what
it sent: "source name not found in `getAuthSources`" is detectable
before the POST, and everything after that is "credentials or user form
refused". Not tried: a wrong password, to stay clear of AD lockout. No
answer contained `locked`, `role` or `concurrentSessionDetected`, and
no attempt was throttled.

What this shows:

- **The server keys on `authSourceId` alone.** The name and type fields are
  ignored. An empty name and type, or a wrong-case name, still log
  in. A source name or display name in the id field fails.
- **User form.** UPN, bare name and `dns.domain\user` log in, and all
  of them resolve to the one existing user record. The user list showed
  no new record afterwards on any instance. The NETBIOS `INT\user` form
  fails, which matches the 2026-04-28 devel observation above.
- **Session fields.** A bare-name or UPN login yields an `OPS_SESSION`
  `userName` equal to the UPN. The backslash form yields
  `int.sentania.net\<user>`.

### Discovery (Q3)

The profile holds only the source **name** (`ad`), and the form needs
the source **id**, so one lookup is required. Two anonymous endpoints
return it. Both answered without any authentication on all three
versions:

1. `GET /ui/login.action?mainAction=getAuthSources`: the flat list
   above. This is the one the page uses, so use it.
2. `GET /suite-api/api/auth/sources`: unauthenticated it answers 200
   with `id`, `name` and `sourceType` per source, and the `property`
   array is **empty**. With a token, `property` is filled.
   `GET /suite-api/api/auth/sourcetypes` is 401 unauthenticated.

Ids are per-instance: the `ad` source is `7b267617-…` on 8.18.7,
`3cf94d2a-…` on 9.0.2 and `4d4d7264-…` on 9.1.1. Never cache an id across
hosts.

The source name matched case-insensitively for the Suite API token
acquire: `authSource: "AD"` minted a token on all three versions. The UI
form never sees the name, so the client's own lookup decides how case
is handled. Matching case-insensitively, exact match first, keeps the
two paths consistent.

### Sessions after the login (Q4)

All calls below were measured read-only on all three versions with the
AD session. Every one answered the same as for a local session:

- `VCFOpsUIClient`: `getDashboardList` (209 to 224 dashboards),
  `getDashboardConfig`, `getResourceKindList` (VMWARE),
  `getSummaryTabId`, and the Ext.Direct `getGroupedViewDefinitionThumbnails`
  (6 groups).
- `_UISession` (installer): `solution.action getIntegrations` (JSON,
  no `errorMsg`); `clusterManagement.action isPakInstalling`
  (`{"isPakInstalling":false,"isPakUninstallActive":false}`);
  `getLatestInstalledSolutionStatuses` (empty 200 body, its documented
  at-rest answer).
- Not exercised because they write: `prepareFileUpload`, upload,
  `install`, `remove`, `deleteTab`, `deleteView`,
  `associateResourceKindDashboards`, and the watch's
  `PUT .../monitoringstate/start`.

Suite API, built exactly as `default_suite_factory` would be built with
`auth_source="ad"` (`VCFOpsClient(..., auth_source="ad",
auth_timeout=REQUEST_TIMEOUT_S)`):
`account_restart.read_accounts(client, ["VMWARE"])` read 3, 3 and 4
accounts, all `STARTED`, using `GET /api/adapters?adapterKindKey=` and
`GET /api/resources?resourceId=`. `GET /api/auth/currentuser` returned
`roleNames: ["Administrator"]`. The same AD user with
`authSource: "Local"` was refused with 401 JSON
(`"The provided username/password or token is not valid..."`, no
`WWW-Authenticate`). That is the failure #318 predicts for a non-Local
profile today.

The UPN token acquire succeeded on all three. The 2026-04-28 note below
(Server-side surprise 3: UPN form answered Outcome B on devel) did not
reproduce for this account and source.

### Per-version differences (Q5)

Only cosmetic differences were found:

- the local entry is named `Local Users` on 8.18.7 and `Local Account`
  on 9.0.2 and 9.1.1;
- 9.1.1's page JS adds a `uri` form field;
- the `index.action` 302 Location has no `/ui/` suffix on 8.18.7;
- `OPS_SESSION` on 9.1.1 carries extra identity fields, including
  `authSourceName` and `authSourceType`.

The protocol, the success body, the failure body and the discovery
endpoints are identical.

### Local path unchanged (Q6)

With the local-admin profiles (`devel_8_18`, `devel`, `devel_9_1`), the
unmodified `installer._UISession.login()` and
`VCFOpsUIClient.from_env(<profile>).login()` both logged in on all three.
Afterwards `getIntegrations`, `list_dashboards` and `list_views`
worked, and logout made the next call answer 302. This holds on 8.18.7
too, even though the factory sends `authSourceName=Local Account` where
that build shows `Local Users`, because the name is ignored.

### Logout

`GET /ui/login.action?mainAction=logout` (no redirect-follow) answers
302 to `login.action?skipSSO=true`. A Struts call that reuses the old
cookies afterwards answers 302 (login redirect), so the session is gone.

### What the client must do (spec for #318)

1. Resolve the profile's source. Unset or `local` (any case) means
   `authSourceId=localItem`, which is today's behaviour unchanged.
2. Otherwise `GET /ui/login.action?mainAction=getAuthSources`
   (anonymous; same session as the `?vcf=1` seed). Pick the entry whose
   `name` equals the source exactly, falling back to a case-insensitive
   match. If none match, or several match case-insensitively, stop
   before the POST: "auth source '<x>' not found on <host>; available:
   <names>". That is the only failure the client can name precisely.
3. If the entry's `type` is `SSO_SAML`, `VIDM` or `VIDB`, stop: those
   sources use browser redirect flows, not this form.
4. POST the form with `authSourceId=<entry.id>`,
   `authSourceName=<entry.name>` and `authSourceType=<entry.type>`
   (the page's values; the server ignores the last two) and the
   profile's user string unchanged. A UPN works.
5. Success is body `ok`. `?` means the credentials or the user form
   were refused for that source; say so, naming the source and noting
   that NETBIOS `DOMAIN\user` is refused while UPN works. A body
   containing `role`, `concurrentSessionDetected`, `SourceUnavailable`
   or `MultipleDomainsExist` maps to the page JS meanings above (not
   observed).
6. The `index.action` / `OPS_SESSION` / `csrfToken` step is unchanged.
7. Every Suite API session in the same run (the account watch's
   `default_suite_factory`, and `post_install` `suite_factory`) passes
   the profile's source **name** (`authSource: "ad"`), and the literal
   `"Local"` when the source is local in any case (review W2). Those
   sessions use the name, not the UUID.
8. The `post_install` `ui_factory` and `VCFOpsUIClient.from_env` must go
   through the same lookup. `from_env` today puts the source name in
   `authSourceId` with name `Local Account`. That is shape F4 in the
   table above, answered `?` on all three versions.

### Client rules (review 2026-12-14)

Rules every `/ui/` login client follows; `vcfcf_common.ui_login` does, and
the distribution installers (`src/vcfcf_packaging/templates/install.py`,
`install.ps1`) must adopt the same in their follow-up change:

1. **Never follow a redirect on the login POST.** `requests` (and
   PowerShell's `Invoke-WebRequest` unless `-MaximumRedirection 0`) keeps the
   method and body on 307/308, so a redirect re-sends the password to the
   `Location`, plain http and another host included. The measured server
   always answers the POST 200 (`ok` or `?`); any 3xx is a failure, reported
   without naming the `Location`.
2. **Never follow a redirect on `getAuthSources`.** Ids are per instance; only
   the target host's own HTTP 200 JSON list counts. Anything else stops the
   login before a credential is posted.
3. **Never print unmatched answer text.** A login answer that is not `?`, a
   recognised keyword (rule 4) or a page marker is reported by kind and
   size only: "an HTML page (N bytes)" or "an unrecognised answer (N
   bytes)", in every message, exception attribute and `repr`. Redaction is
   not enough: an answer can echo the form URL-encoded (`quote_plus`,
   `quote`) or cut mid-value, and redacting the literal password misses
   all of those (reproduced on the template copy). A recognised answer is
   named by its token only, never with the text around it.
4. **Match answers by content, as the page JS does**: the HTML markers
   `<!-- SessionResolve_Page -->` and `<!-- Index_Page -->`, then the keyword
   answers (`role`, `locked`, `forceLogin`, `concurrentSessionDetected`,
   `SourceUnavailable`, `MultipleDomainsExist`, ...) in a non-HTML body.
5. **The local entry by any name is local.** `Local`, `localItem`, `Local
   Users` (8.18.7) and `Local Account` (9.x) in any case post the `localItem`
   form with no lookup and send Suite API `authSource: "Local"`; a name that
   resolves to id `localItem` is posted as local too.
6. **A transport failure from the POST on is not "cannot connect":** the
   credential may already have reached the server; say so.
7. **Which source a CLI run uses:** `--auth-source` wins; else a `--host`
   that differs from the profile's host uses `Local` (the profile does not
   describe that host); else the profile's `AUTH_SOURCE`, also when only
   `--user`/`--password` are given; else `Local`. The login line names the
   source and where it came from. (`vcfcf_common.ui_login.choose_auth_source`;
   used by `vcfcf_managementpacks install`/`uninstall` and `vcfcf_extractor`.)
8. The `index.action` step after `ok` is a `GET` with no body that does not
   follow its 302; it sends only the session cookies.
9. **Downstream Suite API sessions use what the login authenticated as,
   never the profile string** (Codex P2 on PR #390). The login reports
   the source it used: `Local` when the name was a local spelling *or the
   lookup resolved it to the `localItem` entry* (a localized display name
   such as `Lokale Benutzer` is only recognisable through the lookup), else
   the source's `name` as the instance spells it (`AD` in the profile hands
   on `ad`). The account watch, the post-install checks and any session-user
   read build their Suite API client from that. A Suite API client built
   before or without a `/ui/` login (the extractor's) resolves the name with
   the same anonymous `getAuthSources` lookup, posting nothing. The Suite
   API matched the source name case-insensitively on all three versions
   (`AD` minted a token, Discovery above), so passing the instance's
   spelling changes nothing that was measured; it keeps the UI and Suite
   sides naming one source. For the local entry it matters: the Suite API
   was measured only with `Local`, never with a local display name, so the
   login's `Local` is the one value known to work.

### Attempts and cleanup

Per instance there were 10 UI login POSTs with the AD account:
1 success with reads, 8 shapes and 1 extra success for
`isPakInstalling`. There were 3 AD Suite API token acquires per
instance: `ad`, `AD` and `Local`. The local-admin profiles made
2 to 3 token acquires (source and user listing reads) and 2 UI logins
(Q6) per instance. Every UI session that answered `ok` was logged out,
and every token minted was released (HTTP 200). Nothing was created or
changed. The AD user's `lastLoginTime` advanced, which is the
platform's normal record of a login.

## OPS_SESSION cookie + CSRF token

After `body=='ok'`, fetch `/ui/index.action` **without following
redirects** (the cookie is set on the 302 itself and gets cleared
if you follow):

```
GET /ui/index.action HTTP/1.1
-> 302 / 
Set-Cookie: OPS_SESSION=<base64>; Path=/ui; Secure; HttpOnly
Set-Cookie: JSESSIONID=...
```

Decode the `OPS_SESSION` value (base64 → JSON) to extract
`csrfToken` for subsequent Struts/Ext.Direct calls. This part of
the protocol is identical regardless of authSourceType; the
hardcoded Local triplet is the only source-specific bit and
becomes a configurable input per `knowledge/designs/auth-source-support-v1.md`.

**That decode holds through 9.1.1 only.** See the next section.

### OPS_SESSION on 9.1.2 (measured 2027-01-01)

One login each on 9.1.1 (`devel_9_1`) and 9.1.2 (`prod`), local `admin`,
structure only (no cookie or token value was recorded):

| | 9.1.1 | 9.1.2 |
|---|---|---|
| `Set-Cookie` attributes | `Path`, `Max-Age`, `HttpOnly`, `Secure`, `SameSite` | same |
| Cookie path in the jar | `/vcf-operations` | same |
| Value length | 804 characters | 840 characters |
| Alphabet | letters, digits, `=` | letters, digits, `+`, `/`, `=` (standard base64, padded, not URL-encoded, not quoted, no `.` segments) |
| Decoded | 602 bytes, all printable, a JSON object | 628 bytes, 237 distinct byte values, 7.69 bits/byte, 35% printable; not UTF-8 from byte 1; not gzip, zlib or raw deflate |
| `csrfToken` readable | yes (36 characters, UUID form) | no |

The 9.1.1 JSON keys: `isDark`, `timePreference`, `ipfOptIn`,
`authSourceGroup`, `opsPlatformSessionId`, `hostTimezoneOffset`,
`isSuperAdmin`, `isAdmin`, `userName`, `locale`, `authSourceName`, `userId`,
`opsTrackerId`, `inactivityTimeout`, `isAnonymous`, `csrfToken`,
`allowChangePassword`, `authSourceType`, `opsUISessionId`.

So on 9.1.2 the cookie is opaque to a client. The byte statistics are those
of ciphertext, and 628 bytes is 26 more than the 9.1.1 payload, about the
overhead of a nonce and an authentication tag; that it is encrypted is an
inference from those numbers, not something observed. The cookie is
`HttpOnly` on both versions, so the console's own JavaScript never read it.

**Where the token is on every version:**

```
GET /ui/commonJS.action?mainAction=getApplicationGlobalData   (no redirect-follow)
-> 200 application/json  { "secureToken": "<36-char UUID>", "alertTypes": {...}, ... }
```

- Asked **after** `index.action` in a logged-in session. Asked after the
  login POST but before `index.action` it answers 302 with an empty body
  (9.1.1 and 9.1.2), so `index.action` is still a required step.
- On 9.1.1 its `secureToken` equals the cookie's `csrfToken`.
- On 9.1.2 `getDashboardList` with that token answered 200 with the list;
  with an empty or a wrong token it answered 400 with an empty body (same
  on 9.1.1).
- Once `commonJS.action` had been asked before it, `index.action` answered
  200 with the page (about 9 KB) instead of 302, and still set the cookie.
- Not measured on 8.18.7 or 9.0.2, where the cookie still decodes and the
  factory does not ask.

- The answer is about 200 KB (197,530 bytes on 9.1.1) and nests one object
  of 1,091 keys (the UI's message bundle) **one of which is the empty
  string**. Python's `json` reads it. PowerShell 7's `ConvertFrom-Json`
  refuses the whole document ("The provided JSON includes a property whose
  name is an empty string, this is only supported using the -AsHashTable
  switch", pwsh 7.7.1); `-AsHashtable` reads it but does not exist in
  Windows PowerShell 5.1, whose behaviour on this answer is not measured.
  `secureToken` is the first member.

An older note (`api-surface/pak_uninstall_api_exploration.md`) said this
request is "`/admin/` only". It is not, and that note is corrected:
`/ui/commonJS.action` answers it for a `/ui/` session.

**What the factory's logins do (all three copies, one rule):**
`vcfcf_common.ui_login.login()` (used by `VCFOpsUIClient`, the pak
installer's `_UISession` and the extractor) and the bundle installers'
own copies (`src/vcfcf_packaging/templates/install.py` `UIClient.login`,
`install.ps1` `Start-UISession`, from template `2027-01-01-2`) read
`csrfToken` from the cookie when it is a readable cookie, else ask the
request above.

- A readable cookie is standard padded base64 (length a multiple of four,
  nothing outside `A-Za-z0-9+/=`, no whitespace or quoting) of UTF-8 text
  that is a JSON object whose `csrfToken` is a non-empty string. Anything
  else is "not that cookie", never half-read. The cookies of 8.18.7, 9.0.2
  and 9.1.1 all pass (checked live 2027-01-01).
- A usable global-data answer is HTTP 200 whose body is a JSON object with
  a non-empty string `secureToken` at the top level. Keys match exactly,
  case included; of a repeated key the last counts.
- A JSON text that opens more than 64 objects and arrays at once (its own
  object included) is not read, in all three. The cap is fixed because the
  copies would otherwise stop at different depths: Python's parser at its
  recursion limit, the PowerShell scanner never. The measured answer nests
  5 deep.
- `install.ps1` reads both with a small scanner of its own
  (`Get-UiJsonObjectToken`) because of the empty key above. It checks the
  whole text is well-formed JSON and returns only the one string.
- `tests/test_ui_login_token_parity.py` pins the three copies to one
  another on the same synthetic cookies and answers, PowerShell included.
- Bundles built before template `2027-01-01-2` still decode the cookie
  only: their uninstall of dashboards, views or reports fails at the UI
  login on 9.1.2 and leaves that session open. Rebuilt bundles do not.

**A login that fails after `ok` must log out.** Before this fix the decode
error was raised with the session still open; the account's next logins
answered `concurrentSessionDetected` for over half an hour
(`investigations/2026-12-31-world-pin-9-1-2-vs-earlier.md` section 8 item
4). All three logins now log the session out on a failure after the POST
answered `ok`:

- No token, or a dropped connection: logged out, and the error line says
  whether the logout answered 302.
- Any other exception in the two Python copies (`ui_login.py`,
  `install.py`), Ctrl-C included, and a cookie jar that holds `OPS_SESSION`
  twice (`CookieConflictError`, which is not a `RequestException`): logged
  out, then the exception goes on unchanged.
- `install.ps1` catches every error the same way. It cannot catch Ctrl-C
  (PowerShell stops the pipeline without running `catch`), so an
  interrupted PowerShell login can still leave its session open.
- The cleanup logout is given 10 s in the Python copies (HttpClient's
  100 s default in `install.ps1`); one that times out is reported as "could
  not be logged out".

## Server-side surprises worth flagging

1. **VC password grant works without SAML pre-mint.** The Ops
   server proxies the password to vCenter SSO server-side and
   mints an OpsToken on success. We do not need a vCenter STS
   SOAP client to support `sourceType=VC` for either install or
   uninstall flows.

2. **VC_GROUP is a real, queryable source.** The synthesized
   "All vCenters" aggregate (`sourceType=VC_GROUP`) accepts both
   Suite-API password grant AND UI form-POST login. Operators
   with multiple vCenters federated to one Ops cluster should
   prefer it (single source name, validates against any
   constituent vC).

3. **AD UPN-form vs. NETBIOS-form routing inside Ops.** When the
   UPN suffix matches the AD source's configured `domain`
   property, the Suite-API token-acquire endpoint routes the
   request to a token-required SSO-bridge code path and returns
   Outcome B (refusal + WWW-Authenticate challenge). NETBIOS
   form lands on the standard LDAP-bind path. The UI form does
   not exhibit this routing — it accepts UPN and dispatches to
   AD-bind directly. This is observed behavior on devel; not
   yet confirmed against another AD source with a non-matching
   domain config. **Not reproduced 2026-12-14:** the UPN-form
   token acquire for the dedicated AD account answered 200 on
   8.18.7, 9.0.2 and 9.1.1 (see Non-local UI login).

4. **`roles=[]` at first login is normal**, not a credential
   problem. New federated principals show `roleNames=[]` in
   `/api/auth/users` until an admin assigns a role. The token is
   still issued; subsequent privileged calls return 403.

5. **Federated logins create user records as a side-effect.**
   Each `(authSource, principal)` pair gets its own user UUID in
   `/api/auth/users` on first authentication. This is consistent
   with how the UI works — opening a VCF Ops console for the
   first time as a federated user creates the same record.
   Probes against an AD/VIDB/VC source therefore generate
   user-record side-effects that are not "garbage" — they are
   the platform's normal record of who has authenticated.

## Cleanup notes

`POST /suite-api/api/auth/token/release` with the token in the
`Authorization` header invalidates a token. Probes during this
investigation released all minted tokens at the end of the run
(verified `200 OK` from the release endpoint). User records
created by federated authentication were **not** deleted — they
are legitimate side-effects of the auth contract and present
identically when an admin opens the UI.
