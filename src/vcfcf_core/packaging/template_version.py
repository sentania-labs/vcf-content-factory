"""Canonical source of truth for the distribution template version.

Format: YYYY-MM-DD-N, where N increments if multiple template versions
ship on the same day.  Both the install-script template emitter and the
staleness-check CLI read from this single constant.

Bump this value whenever any of the following change:
  - vcfcf_packaging/templates/install.py
  - vcfcf_packaging/templates/install.ps1
  - vcfcf_packaging/builder.py  (output structure changes)
  - vcfcf_packaging/discrete_builder.py  (output structure changes)
  - vcfcf_packaging/release_builder.py  (output structure changes)
  - vcfcf_dashboards/render.py  (dashboard or view wire format changes)
  - vcfcf_core/alerts/render.py  (AlertContent.xml wire format changes)

This list is the same one CLAUDE.md carries under "After tooling changes";
keep the two in step.

History (most recent first):
  2027-01-01-3  install.py / install.ps1, and the bundle builder
                (assembly.py). Recommendations install (issue #393): the zip
                carries content/recommendations.json and each alert's
                recommendation keys; the installer imports them by content
                zip under the bundle's key, attaches them to each alert
                (recommendationPriorityMap), reads every key and attachment
                back, and uninstall deletes the ones the bundle owns, never
                forced. Uninstall checks a view or custom group for use by
                content it is not removing and leaves it, named, when used
                or when the check cannot be completed (issue #396); a run
                that left something and failed nothing exits 3 (new). A
                run over several bundles deletes every bundle's dashboards
                and reports before any view or custom group step, so the
                step order of a multi-bundle uninstall changed. The
                uninstall logs its /ui/ session out on every way out
                (try/finally) and says so only on a confirmed 302, else a
                WARNING. A dashboard still building after the wait with
                every adapter kind installed is a NOTE (MATERIALIZATION
                PENDING), not a WARNING; the default wait stays 180 s. The
                content export call (in-use check and materialization
                check) retries the zip download (400 just after FINISHED
                seen on 9.1.1) and refuses bytes when another export
                replaced its own. install.ps1 now reports an alert
                create or update the API refused (it printed OK). A
                bundle whose alert names a recommendation the bundle does
                not carry no longer builds. Every dist zip built before
                this is stale: rebuild every bundles/ manifest
                (content-packager)
  2027-01-01-2  install.py / install.ps1: the /ui/ login (uninstall of
                dashboards, views and reports) works on VCF Operations
                9.1.2, where the OPS_SESSION cookie no longer decodes to
                JSON: the CSRF token is read from the cookie when it is
                base64 JSON (through 9.1.1), else from the secureToken of
                GET /ui/commonJS.action?mainAction=getApplicationGlobalData
                after index.action. A login the server accepted that then
                fails (no token, or a dropped connection) is logged out
                before the error is printed, and the line says whether the
                logout answered 302; before, the session stayed open and the
                account's next logins answered concurrentSessionDetected.
                install.py also logs out on any other exception after ok,
                Ctrl-C included. The cleanup logout is given 10 s in
                install.py. Three old lines changed: "Failed to decode
                OPS_SESSION cookie" and "csrfToken not found in OPS_SESSION
                payload" are gone (install.ps1's could quote what it failed
                to parse), replaced by "no CSRF token for the /ui/ session
                on <host>: ..."; and "OPS_SESSION cookie not received --
                check credentials and auth source" now reads "OPS_SESSION
                cookie not received from /ui/index.action on <host>, and
                commonJS.action?mainAction=getApplicationGlobalData answered
                HTTP <status> without a secureToken; ...", printed after the
                global-data request and the logout. A JSON answer nested
                deeper than 64 is not read, in both.
                install.ps1 reads that JSON with its own scanner:
                ConvertFrom-Json refuses the global-data answer (an empty
                key). MATERIALIZATION INCOMPLETE / STALLED sentences agree
                in number ("the adapter kind VMWARE and the resource
                'vSphere World'"). Every bundle built before this cannot
                uninstall dashboards, views or reports on 9.1.2: rebuild.
  2027-01-01-1  dashboards render: an AlertList pinned to vSphere World
                renders config.resource as [{name, id}] with selfProvider
                true and mode "resource" (the old element carried
                resourceId/resourceName, which the 9.1.1 exporter cannot
                read: once such a dashboard is built, every dashboard of its
                owner drops out of the content export).  install.py /
                install.ps1: a dashboard missing from an export that holds
                nothing at all for the importing owner prints
                MATERIALIZATION UNCHECKED (the export is broken or empty),
                not ABSENT.  Every bundle built before this carries the old
                pinned shape or the old installer: rebuild.
  2026-12-14-3  install.py / install.ps1: a bundle with views and no
                dashboard imports its views (the step ran only on the
                dashboards key, so it imported nothing and said it had);
                the summary's NOT CONFIRMED wording is carried as a verdict,
                not read back out of the bundle-prefixed attention text; a
                license expiry date the platform cannot convert no longer
                crashes install.py on Windows (epoch plus a timedelta, out of
                range is "an unknown date" in both); a refused Suite API
                token request prints "Authentication failed (<status>):
                <answer>" on one line in both. install.ps1: the /ui/ login
                sends no content object on a GET (a [string] $null became "",
                and Windows PowerShell 5.1 refused every login GET with
                "Cannot send a content-body with this verb-type") and no
                Expect: 100-continue on the form; the uninstall step reads
                "(for dashboard/view/report delete)" as install.py does.
  2026-12-14-2  install.py / install.ps1: OK for an imported type only when
                the import result's own imported equals its total (or, with
                no total, the count sent); never from the count sent. A
                per-type state other than FINISHED is an error, and a
                SUPER_METRICS, VIEW_DEFINITIONS or REPORT_DEFINITIONS
                shortfall is an error like DASHBOARDS (exit 2, the run ends
                on "ERROR: <type> were not imported"). A result that does
                not say is a NOT CONFIRMED attention line (exit 0). On 8.x,
                a run carrying super metrics, views or reports is refused
                before import (exit 1) when every license on the instance
                has expired (GET /api/deployment/licenses; a 404 or an
                unclear answer never blocks). The /ui/ login resolves a
                non-local auth source by name through getAuthSources and
                posts its id; it stops before any credential is posted when
                the source is not found, ambiguous, unreadable or a
                browser-redirect type; it follows no redirect; and the
                server's answer never reaches a message raw. The uninstall
                counts what it removed, so its closing line no longer says
                everything was already absent when something was removed;
                the NOT DELETED remedy cites the non-owner delete as
                measured on 8.18.7, 9.0.2 and 9.1.1. install.ps1 checks the
                symptom and alert delete status as install.py does.
  2026-12-14-1  install.py / install.ps1: a dashboard uninstall re-lists after
                the UI delete (which answers HTTP 200 whether or not it
                deleted anything) and reports each dashboard deleted, still
                listed (with the listed owner as the likely cause) or not
                verified; any but deleted fails the run (exit 2), and the
                remedy is to delete it in the UI as its owner. A name
                matching several dashboards deletes none of them and lists
                each copy's id and owner; a dashboard list that is not a
                list stops the run (exit 1) in both installers; the
                already-absent class is keyed on its "<Type> not found: "
                prefix (issue #378). The attention trailer heading reads
                "nothing failed, but these need a look". Report feature floors at install time
                (issue #369): bundle.json's reports entry carries each
                report's floored features (CoverPage font_color) and the
                measured floor (assembly._build_reports_entry, from
                REPORT_FEATURE_MEASURED); both installers read the instance
                version and, as live sync does, leave the element out where
                the report sets feature_fallback omit (FEATURE OMITTED line,
                attention trailer), refuse before any import on a build
                measured to refuse it, and warn and import on an unmeasured
                or unreadable one. Every dist zip built before this is
                stale: rebuild every bundles/ manifest (content-packager)
  2026-11-13-1  install.py / install.ps1: on a FINISHED import, a DASHBOARDS
                summary whose imported + skipped + failed is below total is
                an ERROR (exit 2) and the run ends on "DASHBOARDS were not
                imported", not the "refresh after ~5 minutes" note; any other
                type's shortfall, or a counter that is not a whole number, is
                a WARN that changes nothing (its total is unverified). Before
                any import, an install whose dashboards carry Section is
                refused on a build measured not to import it (below 9.1.0)
                and warned on for the unmeasured 9.1.0, naming them (issue
                #199). Every dist zip built before this is stale: rebuild
                every bundles/ manifest (content-packager)
  2026-11-12-1  content prefix moved to [VCF CF] (from [VCF Content Factory]);
                zips built before carry the legacy names, and re-running one
                reverts the rename (UUID-keyed objects rename back in place,
                name-keyed ones get legacy twins). Bumped so check-staleness
                reports them stale. No template or wire-format change
  2026-11-11-1  install.py / install.ps1: the advisory for a skipped dashboard
                or view import no longer asserts the existing object was not
                updated. It says the import sent force=true, so the
                create-only cause does not apply; a dashboard skip is the
                unmappable usermappings.json owner (the dashboard was never
                created; check view-bridge.log) or unexplained, and a view
                skip is unexplained; both say to report it with the envelope
  2026-11-07-1  install.py / install.ps1: custom groups install before views +
                dashboards (install order 1.5, was 4) so a View widget pinned
                to a helper custom group by name binds at import, and uninstall
                before super metrics (uninstall order 38, was 50) (issue #302)
  2026-10-28-2  alerts/render.py: AlertContent.xml writes a metric_dynamic
                symptom condition in content-import form (type="dtmetric",
                operator above/below/abnormal), not the REST DT_ABOVE on
                type="metric" that the UI import rejected, silently dropping
                the symptom and its alerts. The scripted install path (REST
                symptoms.json) was always correct
  2026-10-28-1  install.py / install.ps1: alert subType defaults to 19 when
                absent or null (was 3, outside the 18-22 enum); out-of-enum
                values skip the alert with a warning. install.ps1 now skips
                an alert on any conversion error instead of aborting the run
                (as install.py already did), and reads optional symptom-set
                threshold fields StrictMode-safely (issue #282)
  2026-10-26-1  install.ps1: post-import dashboard materialization check
                (MATERIALIZATION lines, -SkipMaterializationCheck,
                -MaterializationWait; issue #255)
  2026-10-24-1  install.py: post-import dashboard materialization check
                (MATERIALIZATION lines, --skip-materialization-check,
                --materialization-wait; issue #244). README footers name
                vcfcf_packaging, not the removed vcfops_packaging (#159)
  2026-09-25-1  install.py: an explicit --skip-ssl-verify / VCFOPS_VERIFY_SSL=false
                is no longer overridden by REQUESTS_CA_BUNDLE (issue #174)
  2026-08-29-1  render.py: multi-subject view columns unbound by default,
                bound only via column `subject:` (view wire format change)
  2026-08-24-2  install.ps1: uninstall residual-else sites warn and continue
"""

CURRENT_TEMPLATE_VERSION = "2027-01-01-3"
