# VCF Content Factory: Distribution Package

This archive is a VCF Content Factory distribution package.  It may contain
one or more **bundles**, each of which packages a set of super metrics, views,
dashboards, custom groups, symptoms, alerts, and/or report definitions for a
specific use-case.

---

## Package layout

```
install.py          Python installer (recommended)
install.ps1         PowerShell installer
README.md           This file
LICENSE
bundles/
  <bundle-slug>/
    bundle.json     Bundle metadata and content manifest
    README.md       Bundle-specific description and instructions
    supermetric.json        Drag-drop: Super Metrics > Import
    customgroup.json        Drag-drop: Custom Groups > Import
    Views.zip               Drag-drop: Views > Import
    Dashboard.zip           Drag-drop: Dashboards > Import
    Reports.zip             Drag-drop: Reports > Import
    AlertContent.xml        Drag-drop: Alerts/Symptoms/Recommendations import
    content/                Installer source (read by install.py at runtime)
      supermetrics.json
      dashboard.json
      views_content.xml
      customgroup.json
      symptoms.json
      alerts.json
      reports_content.xml
```

Not all bundles include every file, only those relevant to the bundle's
content are present.

---

## Authentication

The install scripts authenticate to VCF Operations using local accounts and
auth-source-attached identity providers that support server-side password
validation.

**Supported** (programmatic install):
- **Local**, a local VCF Ops admin or service account (recommended)
- **vCenter SSO** (`VC` / `VC_GROUP`), vCenter SSO credentials, configured
  as an auth source in VCF Ops
- **Active Directory**, domain credentials in UPN form
  (`user@corp.example.com`)
- **LDAP**, per the VCF Operations Suite API documentation; bind-validatable
  LDAP credentials should work, but this path is not yet covered by our
  test matrix

**Not supported** (use a Local service account instead):
- **VCF Identity Broker** ("VCF SSO" / `VIDB`), federated SSO; the Suite API
  refuses programmatic password authentication for VIDB-typed sources. A
  future VCF Operations release is expected to address this; check Broadcom
  support documentation for updates.
- **VMware Identity Manager / Workspace ONE Access** (`VIDM`), federated SSO;
  programmatic password authentication was empirically refused on the
  Ops versions we tested. Treat as unsupported until verified against your
  specific environment.

If your VCF Operations instance is configured only with `VIDB` or `VIDM`
auth sources, create a local service account for automation use.

**Giving the auth source.**  `--auth-source` / `VCFOPS_AUTH_SOURCE` / the
prompt take the source's name as VCF Operations shows it.  Unset, `local`,
`Local Users`, `Local Account` and `localItem` (any case) all mean the local
account.  The uninstall's UI sign-in looks any other name up on the instance
first (exact, then ignoring case) and stops, before sending the password,
when the name matches no source or several, when the list cannot be read,
or when the source signs in through a browser redirect (SSO_SAML, VIDM,
VIDB); the message lists the available sources and says no credential was
sent.  Give a directory user as `user@domain` (UPN): a `DOMAIN\user` name
is refused.

**Known limit: the Suite API sign-in sends the name as typed.**  Before any
UI sign-in, both installers sign in to the Suite API with the auth source
exactly as given (the local spellings above become `Local`).  A local
source's name in another language, which only the UI's lookup recognises,
is sent to the Suite API unchanged, and how the Suite API answers that is
not measured.  For a local account, give `Local` (or leave the auth source
unset).

> The auth-source landscape evolves with each Ops release. Watch this
> README and the framework's documentation for updates.

---

## Install paths

### Automated install (recommended)

The Python installer handles all content types in the correct order,
stamps instance-specific values at install time, enables super metrics on
the Default Policy, and verifies enablement.

```
python3 install.py
```

PowerShell equivalent (PS 5.1+ compatible):

```powershell
.\install.ps1
```

Both scripts:
- Prompt interactively for host, user, auth source, and password.
- Accept CLI flags (`--host`, `--user`, `--password`, `--auth-source`).
- Accept environment variables (`VCFOPS_HOST`, `VCFOPS_USER`,
  `VCFOPS_PASSWORD`, `VCFOPS_AUTH_SOURCE`).
- Support `--uninstall` / `-Uninstall` to remove all content.
- Support `--ignore-expired-license` / `-IgnoreExpiredLicense` (see
  "Expired license" below).
- Exit 0 on success (possibly with an attention list at the end); 1 when
  the installer refuses before importing anything (the instance's version
  is below a measured floor for content in the bundle, every license on an
  8.x instance has expired and the bundle carries super metrics, views or
  reports, a UI sign-in cannot proceed, or the dashboard list cannot be
  read on uninstall); 2 on partial failure, which includes any content type
  the import result shows as not imported (the run then ends on
  `ERROR: <type> were not imported`).

**OK means the instance said so.**  For super metrics, views and report
definitions, a content type prints `OK  Imported N ...` only when the import
result gives it the state FINISHED, nothing skipped or failed, and an
imported count equal to the number of objects the installer put in the
import.  The result's own `total` is not used for these three types: on a
healthy re-import it can differ from what was sent (measured on 9.0.2 and
9.1.1, 2026-12-14).  Anything else is an error (exit 2), except more
imported than sent, which is not a measured shape.  For dashboards, the
imported count is compared with the result's total; fewer is an error.  A
result that does not say (no summary for the type, a count that is not a
number, more imported than sent) is listed as `NOT CONFIRMED` in the
attention list and does not change the exit code: check on the instance
which objects exist.  Dashboards imported while the views shipped with
them were not are listed in the attention list too: their view widgets
stay empty until the views exist.

**Expired license (8.x).**  On Aria Operations 8.18.7, an instance whose
license had expired dropped super metrics, views and report definitions
from content imports while reporting them finished (the license as the
cause is inferred, not proven).  Before importing, the installer reads the
instance's licenses; when every one has expired and the bundle carries
those types, it refuses before importing anything and exits 1.  Apply a
valid license (Administration > Management > Licensing) and run it again.
To import anyway, run it again with `--ignore-expired-license`
(`install.py`) or `-IgnoreExpiredLicense` (`install.ps1`): the refusal is
then a `WARN` and an attention-list line, the import goes ahead, and the
import result decides as above.  The refusal message names the flag.  A
VCF Operations 9.x instance answers that request 404; the check is then
skipped, and an import failure carries no license hint.  The installer
takes the time from the server's `Date` header; without one, a license
whose only sign of expiry is its date is not counted as expired.

**Report elements an older version refuses.**  Some report template
elements (the cover page font colour, `<FontColor>`) are refused by older
VCF Operations versions, which then silently skip the whole template.  The
installer reads the instance's version first.  Where the report's author
allowed it, the element is left out on such a version, and the run prints
`NOTE  FEATURE OMITTED: ...` and repeats it in the attention list at the
end; the report is installed without that element.  Where the author did
not, the installer refuses before importing anything and exits 1.  The
drag-drop `Reports.zip` is not adjusted: imported by hand on such a version,
that template is lost.  Use the installer there.

When multiple bundles are present (multiple zips extracted into the same
directory), the installer presents a checklist of discovered bundles
(all pre-selected) and prompts for confirmation.

Run with `--help` (Python) or `-?` (PowerShell) for all options.

> **Policy enablement caveat.** The install script enables imported super
> metrics on the **Default Policy** only. If your deployment uses
> non-default, non-inheriting policies, you may need to manually enable the
> imported super metrics in those policies, otherwise dashboard cells and
> view columns that depend on those metrics will appear blank for resources
> scoped under those policies. Check `Administration > Policies` after
> install to confirm enablement on every policy that needs to see the
> bundle's data.

### Manual drag-drop import

Each bundle subdirectory ships community-convention artifacts for per-object
UI import in the VCF Operations web console.  Navigate to the bundle
directory and drag the relevant file into the matching UI dialog:

| File | VCF Ops UI location |
|---|---|
| `supermetric.json` | Administration > Super Metrics > Import |
| `Views.zip` | Manage > Views > Import |
| `Dashboard.zip` | Manage > Dashboards > Import |
| `customgroup.json` | Environment > Custom Groups > Import |
| `AlertContent.xml` | Alerts > Alert Definitions > Import |
| `Reports.zip` | Administration > Content > Reports > Import |

**Why manual import is limited:**

The installer handles steps that cannot be pre-baked into the drag-drop
artifacts:

- **Instance marker file**: The VCF Ops content-zip importer requires a
  per-instance marker file (a filename that ends `L.v1`) to be present in
  the outer zip.  This value is instance-specific and is discovered by the
  installer at runtime.  Drag-drop zips cannot carry this value.

- **Owner UUID stamping**: Dashboard JSON embeds the importing user's UUID.
  The installer resolves the real UUID at runtime; the drag-drop
  `Dashboard.zip` uses the nil UUID (`00000000-0000-0000-0000-000000000000`)
  as a best-effort placeholder that the UI may replace on import.

- **Super metric policy enablement**: After importing super metrics the
  installer automatically enables them on the Default Policy via the internal
  API.  Manual import requires a separate enablement step in
  Administration > Policies > Default Policy > Super Metrics.

- **Symptom/alert REST ordering**: The installer syncs symptoms before
  alerts (alerts reference symptoms by server-assigned ID).  When importing
  manually, import symptoms first, then alerts.

---

## Uninstall

To remove all content installed by this package:

```
python3 install.py --uninstall
```

```powershell
.\install.ps1 -Uninstall
```

**Admin account required for dashboards and views.**  VCF Ops locks
imported dashboards and views to the `admin` account.  Only the admin
user's UI session can delete them.  Re-run with `--user admin`
(or `VCFOPS_USER=admin`) if your install used a different account.

Report definitions are deleted via the Ext.Direct UI session endpoint
(same mechanism as dashboards and views). The `admin` account is required.

**Dashboard deletes are verified.**  The UI delete call answers success
whether or not it removed anything (a dashboard owned by another account
is left in place), so the uninstaller lists the dashboards again afterwards.
A dashboard still listed is reported as `NOT DELETED`, with its listed
owner, and the run exits 2.  A delete by an account other than the
dashboard's owner deleted nothing on 8.18.7 and 9.0.2 (2026-12-14) and on
9.1.1 (2026-11-18); an owner's delete that worked answered 200 with an
HTML page on 9.0.2, so only the second listing decides.  Delete it in the VCF Operations UI (Manage
Dashboards) signed in as that owner, then run the uninstall again.

**Same-named dashboard copies are not deleted.**  When several dashboards
carry one of the bundle's dashboard names, the uninstaller deletes none of
them, lists each copy's id and owner, and exits 2.  Delete the copies in
Manage Dashboards (they show under that name), each signed in as its owner,
then run the uninstall again.

---

## Source

This package was generated by the
[sentania-labs/vcf-content-factory](https://github.com/sentania-labs/vcf-content-factory)
framework (VCF Content Factory).  The authoritative YAML source for all
content in this package lives in that repository.  Administrators who
prefer to audit or customise content before importing can find the full
YAML definitions there.

---

## Requirements

- Python 3.8+ **or** PowerShell 5.1+
- Network access to your VCF Operations instance
- VCF Operations account with write access to content and policies

---

_Generated by vcfcf_packaging._
