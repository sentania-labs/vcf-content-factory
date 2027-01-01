<#
.SYNOPSIS
    VCF Operations content installer/uninstaller.

.DESCRIPTION
    Installs or uninstalls one or more content bundles found in the bundles\
    subdirectory (or a legacy top-level content\ directory).  When multiple
    bundles are present, an interactive checklist is shown so the operator can
    select which bundles to install or uninstall.

    Run without -Uninstall (or with -Install) to install content.
    Run with -Uninstall to remove all content these bundles installed.

    Supports interactive prompts, CLI parameters, and environment variables.
    Parameters take precedence over environment variables; both take
    precedence over interactive prompts.

    Compatible with PowerShell 5.1 and PowerShell 7+.

    Exit codes:
      0 -- success
      1 -- fatal error (auth failure, unexpected API error)
      2 -- partial failure (some items skipped or failed; others succeeded)
      3 -- uninstall only: nothing failed, but at least one listed item was
           deliberately left on the instance (a view or custom group other
           content still uses, a recommendation another alert still uses or
           that is not this bundle's to delete). Each is named on a KEPT line.

.PARAMETER OpsHost
    VCF Operations hostname or IP address. Env: VCFOPS_HOST.

.PARAMETER User
    VCF Operations username. Env: VCFOPS_USER. Default: admin.

.PARAMETER Password
    VCF Operations password. Env: VCFOPS_PASSWORD.

.PARAMETER AuthSource
    Auth source: 'local' or a domain name like 'corp.example.com'.
    Env: VCFOPS_AUTH_SOURCE. Default: Local.

.PARAMETER SkipSslVerify
    Disable TLS certificate verification. For lab use only.
    Env: VCFOPS_VERIFY_SSL=false.

.PARAMETER SkipEnable
    (Install mode) Skip enabling super metrics on the Default Policy.

.PARAMETER SkipMaterializationCheck
    (Install mode) Skip the post-import check that each dashboard finished
    building (one dashboard export plus an adapter-kind read). Default:
    check, and exit 2 when a dashboard waits on an adapter that is not
    installed. Same as install.py --skip-materialization-check.

.PARAMETER IgnoreExpiredLicense
    (Install mode) On an instance whose every license reads as expired,
    import anyway (a warning and an attention line instead of the refusal);
    the import result then decides. Same as install.py
    --ignore-expired-license.

.PARAMETER MaterializationWait
    (Install mode) Seconds to wait before the one re-check of dashboards
    still building (default 180, or VCFCF_MATERIALIZATION_WAIT_S; capped at
    900; 0 reports at once). The server builds imported dashboards on a job
    that runs roughly every 10 minutes, so 720 waits one out; a dashboard
    still building after the wait is a NOTE (MATERIALIZATION PENDING), not a
    failure. Same as install.py --materialization-wait.

.PARAMETER Install
    Install mode (default).

.PARAMETER Uninstall
    Uninstall mode: delete all content in selected bundles from the instance.
    Note: Uninstall requires the 'admin' account for dashboard/view cleanup.

.PARAMETER Force
    With -Uninstall: skip the in-use check on views and custom groups and
    delete a third-party bundle's recommendation even when its key is a
    stock key. Without it, a view or custom group other content still uses
    is left in place and named, and the uninstall exits 3.

.EXAMPLE
    .\install.ps1

.EXAMPLE
    .\install.ps1 -OpsHost ops.example.com -User admin -Password secret

.EXAMPLE
    .\install.ps1 -Uninstall

.EXAMPLE
    .\install.ps1 -Uninstall -Force

.EXAMPLE
    $env:VCFOPS_HOST="ops.example.com"; $env:VCFOPS_USER="admin"; $env:VCFOPS_PASSWORD="secret"; .\install.ps1
#>
[CmdletBinding()]
param(
    [string]$OpsHost    = $env:VCFOPS_HOST,
    [string]$User       = $env:VCFOPS_USER,
    [string]$Password   = $env:VCFOPS_PASSWORD,
    [string]$AuthSource = $env:VCFOPS_AUTH_SOURCE,
    [switch]$SkipSslVerify = ($env:VCFOPS_VERIFY_SSL -eq 'false'),
    [switch]$SkipEnable,
    [switch]$SkipMaterializationCheck,
    [switch]$IgnoreExpiredLicense,
    # Nullable so "not given" stays distinct from 0 and falls through to the
    # VCFCF_MATERIALIZATION_WAIT_S override, as install.py's default=None does.
    [Nullable[int]]$MaterializationWait = $null,
    [switch]$Install,
    [switch]$Uninstall,
    [switch]$Force
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Install -and $Uninstall) {
    Write-Error "ERROR: -Install and -Uninstall are mutually exclusive."
    exit 1
}
if ($Force -and -not $Uninstall) {
    Write-Error "ERROR: -Force is only valid with -Uninstall."
    exit 1
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

# Tracks whether the interactive SSL prompt (in Get-Credentials) chose to
# disable verification.  Initialized to $false; Get-Credentials sets it to
# $true if the user answers 'n'.
#
# This deliberately does NOT share a name with the -SkipSslVerify parameter.
# In a script, param() variables already live in the script scope, so the
# former "$script:SkipSslVerify = $false" here was the SAME variable as the
# switch the operator passed on the command line, and it overwrote it before
# any call site could read it.  That made "if ($SkipSslVerify)" below dead
# code and made the post-prompt guard "$script:SkipSslVerify -and -not
# $SkipSslVerify" a self-cancelling "X -and -not X": -SkipSslVerify and
# VCFOPS_VERIFY_SSL=false were silently ignored on every path.
$script:SslPromptDeclined = $false

# ---------------------------------------------------------------------------
# TLS protocol: force TLS 1.2 on Windows PowerShell 5.1
# ---------------------------------------------------------------------------
# Windows PowerShell 5.1 runs on .NET Framework, which inherits a default
# protocol list that on many machines still resolves to SSL3/TLS 1.0.  VCF
# Operations requires TLS 1.2 or later, so without this every request fails at
# connection time.  PowerShell 7+ runs on .NET Core and negotiates the system
# default, so this is deliberately scoped to Major -lt 6.
#
# This runs unconditionally and before the first request.  It used to be nested
# inside the -SkipSslVerify branch, which meant the operator doing the MORE
# secure thing (valid certificate, no bypass flag) was the only one who never
# got TLS 1.2.  Protocol selection and certificate verification are unrelated
# concerns and must not be gated on each other.
#
# -bor rather than assignment, so an explicitly-configured protocol list is
# preserved.  Where the current value is SystemDefault (0, the .NET Framework
# 4.7+ default) the result is TLS 1.2 only: OS-negotiated TLS 1.3 is
# deliberately traded away.  That tradeoff is accepted rather than made
# conditional -- pinning wrongly costs one installer process TLS 1.3, skipping
# wrongly costs a hard connection failure, and SecurityProtocol -eq 0 is not a
# reliable proxy for healthy OS negotiation on a hardened box.
if ($PSVersionTable.PSVersion.Major -lt 6) {
    [System.Net.ServicePointManager]::SecurityProtocol =
        [System.Net.ServicePointManager]::SecurityProtocol -bor [System.Net.SecurityProtocolType]::Tls12
}

# ---------------------------------------------------------------------------
# SSL: disable verification if requested (lab use only)
# ---------------------------------------------------------------------------
function Disable-CertificateValidationLegacy {
    # Windows PowerShell 5.1 / .NET Framework only.  PS 7+ call sites pass
    # -SkipCertificateCheck (or a per-handler callback) instead.
    #
    # Add-Type cannot redefine a type that already exists in the session, so
    # the class is created once and the policy is re-applied on later calls.
    # That constraint is what produced the former TrustAllCertsVcf /
    # TrustAllCertsVcf2 pair; a type-existence guard removes the need for a
    # second near-identical class.
    if ($PSVersionTable.PSVersion.Major -ge 6) { return }
    if (-not ('TrustAllCertsVcf' -as [type])) {
        Add-Type @"
using System.Net;
using System.Security.Cryptography.X509Certificates;
public class TrustAllCertsVcf : ICertificatePolicy {
    public bool CheckValidationResult(ServicePoint sp, X509Certificate cert,
        WebRequest req, int problem) { return true; }
}
"@
    }
    [System.Net.ServicePointManager]::CertificatePolicy = New-Object TrustAllCertsVcf
}

if ($SkipSslVerify) {
    Write-Warning "TLS certificate verification disabled."
    Disable-CertificateValidationLegacy
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
function Write-Step($n, $total, $msg) {
    Write-Host ""
    Write-Host "[$n/$total] $msg"
}

function Write-Ok($msg) {
    Write-Host "  OK  $msg"
}

function Write-Warn($msg) {
    Write-Host "  WARN  $msg"
}

function Write-Fail($msg) {
    Write-Error "ERROR: $msg"
    exit 1
}

function Get-PropValue {
    param($Object, [string]$Name)
    # StrictMode-safe member read: returns $null when the member is absent
    # rather than throwing PropertyNotFoundException.
    #
    # Set-StrictMode -Version Latest plus $ErrorActionPreference='Stop' turns
    # "$response.someMissingField" into a terminating error.  On the import
    # path that aborts the installer AFTER content has already landed on the
    # instance, leaving a partial install with a raw stack trace -- the exact
    # failure the advisory work exists to prevent.  install.py cannot hit this
    # because it reads the same envelope with dict.get().
    #
    # Handles both shapes Invoke-Api can return: a PSCustomObject from
    # ConvertFrom-Json, or the plain hashtable it builds on an HTTP error.
    #
    # Note for callers: an array-valued member returns the array, which the
    # pipeline may unwrap to a bare element when it holds exactly one item.
    # Wrap in @( ) before iterating.
    if ($null -eq $Object) { return $null }
    if ($Object -is [System.Collections.IDictionary]) {
        if ($Object.Contains($Name)) { return $Object[$Name] }
        return $null
    }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $null }
    return $prop.Value
}

function Get-PropList {
    param($Object, [string]$Name)
    # StrictMode-safe read of a collection-valued member.  ALWAYS returns an
    # array, so callers can both iterate it and read .Count without special
    # cases.  Three shapes collapse to an empty array: member absent, member
    # null, member an empty collection.
    #
    # Why this exists separately from Get-PropValue: a function returning a
    # one-element array yields the bare element, and returning an empty array
    # yields $null.  Paging loops in this file use .Count on the returned list
    # as the "did this page have anything" test, and $null.Count / a scalar's
    # .Count would either throw under StrictMode or read 1 for an empty page.
    # The unary comma is load-bearing: PowerShell unrolls an array on return,
    # which would turn @() back into $null and a 1-element array back into a
    # bare object.  ,$array wraps it so the unroll yields the array itself.
    $raw = Get-PropValue $Object $Name
    if ($null -eq $raw) { return ,@() }
    return ,@($raw)
}

function Get-PageTotalCount {
    param($Response)
    # StrictMode-safe read of pageInfo.totalCount, the bound every paging loop
    # in this file uses.  Returns 0 when either hop is missing, which ends the
    # loop -- the outcome the old `if ($r.pageInfo)` guards intended but could
    # not reach, because the guard's own dot-access threw first on an error
    # envelope.  Callers that prefer a page-size fallback to 0 apply it
    # themselves; 0 here means "the server did not tell us".
    $pageInfo = Get-PropValue $Response "pageInfo"
    if ($null -eq $pageInfo) { return 0 }
    $raw = Get-PropValue $pageInfo "totalCount"
    if (-not $raw) { return 0 }
    return [int]$raw
}

function Assert-LookupOk {
    param($Response, [string]$What)
    # Guards the ONE failure mode the #109 sweep introduced.
    #
    # Get-PropList deliberately returns @() for an error envelope.  That is
    # right for a reader and wrong for a DECISION: an empty list from a failed
    # request is indistinguishable from a genuine "no such object", so a caller
    # that branches on emptiness will take the not-found branch on a lookup it
    # knows failed.  Where that branch CREATES something, a transient 500 on
    # the lookup produces a duplicate object and prints OK.  Where it DELETES
    # or reports, it produces a confident false claim about instance state.
    #
    # Before the sweep these sites threw PropertyNotFoundException, which was
    # ugly but safe.  Any converted lookup whose result drives a mutation or a
    # state claim must therefore check the status BEFORE acting on emptiness.
    # Refusing to act is the only safe answer: we do not know what is there.
    $sc = Get-StatusCode $Response
    if ($sc -eq 200) { return }
    # "this step stopped before acting", NOT "nothing was created, deleted, or
    # modified".  The stronger claim is true at all nine current call sites
    # only because every one of them guards BEFORE its mutation; it would
    # become a lie the first time someone placed the guard after one, and a
    # false reassurance in a failure message is worse than none.  This wording
    # stays true wherever the guard is placed.
    Write-Fail ("$What failed (HTTP $sc); refusing to act on an incomplete " +
        "lookup -- this step stopped before acting")
}

function Get-ExtDirectResult {
    param($Response, [string]$What, [switch]$Fatal, [switch]$RequireResult)
    # The Ext.Direct sibling of Get-PropValue + Assert-LookupOk (#116).
    #
    # The #109 sweep put every Invoke-Api-derived read onto Get-PropValue.  The
    # UI Ext.Direct path was not in that sweep and has the same StrictMode
    # exposure, plus one the API path does not have.  These responses come from
    # Invoke-WebRequest + ConvertFrom-Json, i.e. a THIRD envelope shape:
    #
    #     [ { "type":"rpc", "tid":1, "result": {...} } ]
    #
    # an ARRAY of envelopes, where the callers read $result[0].type.  So there
    # are two independent failures in front of each read, not one:
    #
    #   1. $result[0] is an index into a possibly-empty array.  An error page,
    #      a redirect to the login form, or a bare `{}` all yield something
    #      that indexes to nothing.  Routing the member read through
    #      Get-PropValue and stopping there only converts a
    #      PropertyNotFoundException into an IndexOutOfRangeException.
    #   2. .type / .result are absent members under Set-StrictMode.
    #
    # Both are guarded here.  Get-PropValue does the member reads, so this is
    # an extension of the existing helper rather than a second idiom for the
    # same job.
    #
    # -RequireResult is deliberately a SEPARATE switch from -Fatal even though
    # today's four call sites happen to set both or neither.  They answer
    # different questions and must not be merged:
    #
    #   -Fatal          how to report:  Write-Fail (exit) vs throw (the
    #                   caller's try/catch downgrades it to a per-item warning)
    #   -RequireResult  whether an ABSENT `result` member is an error at all.
    #                   For the two list callers it is: they feed a name->id
    #                   map that an uninstall then branches on, so degrading a
    #                   broken envelope to "no such content" prints
    #                   "not found (already removed?)" about content that is
    #                   still there.  Same class as Assert-LookupOk.  For the
    #                   two delete callers it is not: they discard the result,
    #                   and demanding one would invent a new failure on a
    #                   currently working path.
    #
    # -RequireResult rejects a null VALUE as well as an absent member.  Both
    # thumbnail endpoints answer with an object, never null, so a null result
    # is "the server did not answer the question we asked" and not a legitimate
    # empty list -- and Get-AllReports goes on to dereference it, which would
    # be a raw null-reference exception mid-uninstall.  A real empty instance
    # still passes: it arrives as an object whose collections are empty.
    $fail = {
        param([string]$Message)
        if ($Fatal) { Write-Fail $Message }
        throw $Message
    }

    # @($null) is a ONE-element array containing $null, not an empty one, so
    # the null case cannot be folded into the Count check below.
    if ($null -eq $Response) {
        & $fail "$What failed: the UI API returned no response body"
    }
    $envelopes = @($Response)
    if ($envelopes.Count -eq 0) {
        & $fail "$What failed: the UI API returned an empty response envelope"
    }
    $first = $envelopes[0]
    if ($null -eq $first) {
        & $fail "$What failed: the UI API returned an empty response envelope"
    }

    # ENUMERATE the types we accept; everything else is unknown, and unknown is
    # never the reassuring branch.
    #
    # This block previously tested only `$type -eq "exception"` and fell
    # through on anything else.  That made a malformed-but-parseable envelope
    # such as [{}] a SUCCESS: Get-PropValue reads the absent member as "", the
    # exception test misses, and because Remove-View and Remove-Reports
    # deliberately omit -RequireResult the helper then returns cleanly -- so
    # the uninstall printed "Deleted" for a delete the server never
    # acknowledged.  Before this guard existed, StrictMode threw on the
    # missing .type and the caller reported a warning.  Loud-but-correct had
    # become quiet-and-wrong, i.e. this guard had introduced a narrower
    # instance of the exact defect it was written to close (Codex P2, PR #123).
    #
    # Ext.Direct defines exactly two envelope types, and every success
    # recorded in knowledge/context/api-surface/dashboard_delete_api.md
    # carries type "rpc" -- including the result-less deleteReportDefinitions
    # success at line 94, which is the case -RequireResult is omitted for.
    # So "rpc" is the whole accept list, and the residual bucket refuses.
    $hasType = $false
    if ($first -is [System.Collections.IDictionary]) {
        $hasType = $first.Contains("type")
    } elseif ($null -ne $first.PSObject.Properties["type"]) {
        $hasType = $true
    }
    $type = [string](Get-PropValue $first "type")
    if ($type -eq "exception") {
        $msg = [string](Get-PropValue $first "message")
        if (-not $msg) { $msg = "no message supplied" }
        & $fail "$What failed: $msg"
    }
    if ($type -ne "rpc") {
        # Absent and empty are reported differently on purpose: "absent" tells
        # the operator the envelope was malformed, "''" tells them the server
        # sent the member and left it blank.  Those are different bugs.
        $shown = if (-not $hasType) { "absent" } else { "'$type'" }
        & $fail ("$What failed: the UI API returned an envelope whose type is " +
            "$shown (expected 'rpc'); refusing to report success for a call " +
            "the server did not acknowledge")
    }

    # Deliberately NOT `Get-PropValue $first "result"`, and this is the one
    # read in the file where that helper is the wrong tool.  Get-PropValue
    # returns its value, and PowerShell unrolls a returned array: a result
    # list holding exactly one report arrives as a bare object, and an empty
    # one arrives as $null, which -RequireResult below would then refuse on a
    # perfectly healthy empty instance.  Get-PropValue's own header documents
    # that caveat.  A property read straight into a variable does not unroll,
    # so the payload survives with its shape intact.  `type` and `message`
    # above are scalars and go through the helper as normal.
    $payload = $null
    if ($first -is [System.Collections.IDictionary]) {
        if ($first.Contains("result")) { $payload = $first["result"] }
    } else {
        $resultProp = $first.PSObject.Properties["result"]
        if ($null -ne $resultProp) { $payload = $resultProp.Value }
    }
    if ($RequireResult -and $null -eq $payload) {
        # Unknown is never the reassuring branch: an envelope with neither an
        # exception nor a result told us nothing, and the caller's next move is
        # a claim about what exists on the instance.
        & $fail ("$What failed: the UI API returned an unrecognised response " +
            "envelope (type='$type', no result payload); refusing to treat " +
            "that as an empty list")
    }
    # The unary comma is load-bearing for collection-valued payloads, and its
    # absence would be a silent behaviour change from the `$result[0].result`
    # this replaced.  PowerShell unrolls an array on return, so a bare
    # `return $payload` turns a 1-element result list into a bare element and
    # an empty one into $null -- Get-AllReports' `$raw -is [System.Array]`
    # branch would then miss, and it would fall through to the property probe
    # on an object that is not one.  Direct assignment never had that problem.
    # Scalars and PSCustomObjects are returned plainly: wrapping those would
    # hand callers a 1-element array instead of the object.
    if ($null -ne $payload -and
        $payload -is [System.Collections.IEnumerable] -and
        $payload -isnot [string]) {
        return ,$payload
    }
    return $payload
}

# Spellings of the local account, any case: unset, the Suite API name, the UI
# form id, and the login page's display names ("Local Users" on 8.18.7,
# "Local Account" on 9.x).  None needs a lookup.  Same list as install.py
# _LOCAL_SPELLINGS.
$script:LocalSpellings = @("", "local", "localitem", "local users", "local account")

function Test-LocalAuthSource($raw) {
    $v = if ($null -eq $raw) { "" } else { ([string]$raw).Trim().ToLowerInvariant() }
    return $script:LocalSpellings -contains $v
}

function Resolve-AuthSource($raw) {
    # Returns the canonical value used by the Suite API ('Local' for any local
    # spelling, else the name as given, trimmed).  The Suite API token login
    # sends this name; the UI login posts 'localItem' for 'Local' and
    # otherwise resolves the name to the source's id on the instance
    # (Start-UISession).
    if (Test-LocalAuthSource $raw) { return 'Local' }
    return ([string]$raw).Trim()
}

function Load-JsonFile($Path) {
    # -Encoding UTF8 is load-bearing, not decoration (#119).  Get-Content with
    # no -Encoding defaults to the system ANSI code page on Windows PowerShell
    # 5.1 (.NET Framework) and to UTF-8 on PowerShell 7 (.NET Core), so the
    # same installer reading the same bundle decodes differently depending on
    # which PowerShell the customer happens to run.  The failure is NOT a
    # crash: on 5.1 a UTF-8 bundle carrying a non-ASCII content name decodes
    # to mojibake that ConvertFrom-Json parses happily, and the install
    # succeeds with corrupted names on the instance.
    #
    # On READ, -Encoding UTF8 only selects the decoder; the BOM-vs-no-BOM
    # difference 5.1 has for -Encoding UTF8 is a WRITE-side behaviour (5.1
    # emits a BOM, 7 does not).  Reads go through a StreamReader that strips a
    # leading BOM either way, so both a BOM'd and a bare UTF-8 file read
    # identically here.  Any future WRITE site in this file must pin its
    # encoding explicitly rather than copying this argument.
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Load-RawTextFile($Path) {
    # NOT a Get-Content site on purpose (#119).  [System.IO.File]::ReadAllText
    # already defaults to UTF-8 with BOM detection on BOTH .NET Framework and
    # .NET Core, so it has never had the 5.1/7 split above.  Recorded so
    # nobody "fixes" it into inconsistency with the -Encoding UTF8 sites.
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    return [System.IO.File]::ReadAllText($Path)
}

# ---------------------------------------------------------------------------
# Bundle discovery and selection
# ---------------------------------------------------------------------------
function Get-Bundles {
    <#
    .SYNOPSIS
        Discover bundle entries from the bundles\ subtree.

    Returns a list of hashtables: {Slug, Dir, Manifest}.

    Fallback: if no bundles\ subtree exists but a legacy top-level bundle.json
    + content\ exist, synthesise a single in-memory entry for backwards
    compatibility (one-release transition; removable later).
    #>
    $entries = [System.Collections.Generic.List[hashtable]]::new()
    $bundlesRoot = Join-Path $ScriptDir "bundles"

    if (Test-Path -LiteralPath $bundlesRoot) {
        $bundleJsonFiles = Get-ChildItem -LiteralPath $bundlesRoot -Filter "bundle.json" -Recurse -ErrorAction SilentlyContinue |
            Sort-Object FullName
        foreach ($f in $bundleJsonFiles) {
            # Only direct children: bundles/<slug>/bundle.json
            if ($f.Directory.Parent.FullName -ne $bundlesRoot) { continue }
            $slug = $f.Directory.Name
            try {
                # -Encoding UTF8: see Load-JsonFile (#119).
                $manifest = Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
            } catch {
                Write-Host "  WARN  Could not parse $($f.FullName): $_ -- skipping"
                continue
            }
            $entries.Add(@{ Slug = $slug; Dir = $f.Directory.FullName; Manifest = $manifest })
        }
    }

    if ($entries.Count -eq 0) {
        # Legacy fallback: flat content\ layout with top-level bundle.json
        $legacyManifest = Join-Path $ScriptDir "bundle.json"
        $legacyContent  = Join-Path $ScriptDir "content"
        if ((Test-Path -LiteralPath $legacyManifest) -and (Test-Path -LiteralPath $legacyContent)) {
            # -Encoding UTF8: see Load-JsonFile (#119).
            try   { $manifest = Get-Content -LiteralPath $legacyManifest -Raw -Encoding UTF8 | ConvertFrom-Json }
            catch { $manifest = [PSCustomObject]@{ name = "bundle"; description = ""; content = [PSCustomObject]@{} } }
            $entries.Add(@{ Slug = $manifest.name; Dir = $ScriptDir; Manifest = $manifest })
        } elseif (Test-Path -LiteralPath $legacyContent) {
            $manifest = [PSCustomObject]@{
                name        = "bundle"
                description = ""
                content     = [PSCustomObject]@{}
            }
            $entries.Add(@{ Slug = "bundle"; Dir = $ScriptDir; Manifest = $manifest })
        }
    }

    return $entries
}

function Get-BundleDisplayName {
    <#
    .SYNOPSIS
        Return the human-readable display name for a bundle.

    Reads Manifest.display_name when present (set by builder at package time).
    Falls back to Manifest.name for legacy zips built before the display_name
    field was introduced.
    #>
    param($Bundle)
    if ($Bundle.Manifest.display_name) { return $Bundle.Manifest.display_name }
    if ($Bundle.Manifest.name)         { return $Bundle.Manifest.name }
    return $Bundle.Slug
}

function Select-Bundles {
    param(
        [object[]]$Bundles,
        [string]$Mode = "install"
    )

    if ($Bundles.Count -eq 1) {
        $b = $Bundles[0]
        $bname = Get-BundleDisplayName $b
        $bdesc = if ($b.Manifest.description) { " -- $($b.Manifest.description)" } else { "" }
        Write-Host ""
        Write-Host "  Bundle: $bname$bdesc"
        return $Bundles
    }

    Write-Host ""
    Write-Host "Select bundles to $Mode (all selected by default):"
    Write-Host "  Toggle: enter comma-separated numbers (e.g. '2' or '1,3')"
    Write-Host "  Commands: 'all' to select all, 'none' to deselect all, Enter to proceed"

    $selected = @($true) * $Bundles.Count
    for ($i = 0; $i -lt $Bundles.Count; $i++) { $selected[$i] = $true }

    while ($true) {
        Write-Host ""
        for ($i = 0; $i -lt $Bundles.Count; $i++) {
            $b     = $Bundles[$i]
            $mark  = if ($selected[$i]) { "*" } else { " " }
            $bname = Get-BundleDisplayName $b
            $bdesc = if ($b.Manifest.description) { " -- $($b.Manifest.description)" } else { "" }
            $nItems = 0
            if ($b.Manifest.content) {
                foreach ($prop in $b.Manifest.content.PSObject.Properties) {
                    $items = $prop.Value.items
                    if ($items) { $nItems += @($items).Count }
                }
            }
            $detail = if ($nItems -gt 0) { "($nItems items)" } else { "(no items)" }
            Write-Host "  [$mark] $($i+1). $bname $detail$bdesc"
        }

        $raw = Read-Host "`nToggle [1..N / all / none / Enter to proceed]"
        $raw = $raw.Trim().ToLower()

        if ($raw -eq "") { break }
        elseif ($raw -eq "all")  { for ($i = 0; $i -lt $Bundles.Count; $i++) { $selected[$i] = $true  } }
        elseif ($raw -eq "none") { for ($i = 0; $i -lt $Bundles.Count; $i++) { $selected[$i] = $false } }
        else {
            foreach ($tok in ($raw -split ",")) {
                $tok = $tok.Trim()
                if ($tok -match '^\d+$') {
                    $idx = [int]$tok - 1
                    if ($idx -ge 0 -and $idx -lt $Bundles.Count) {
                        $selected[$idx] = -not $selected[$idx]
                    } else {
                        Write-Host "  (ignoring out-of-range index $tok)"
                    }
                } elseif ($tok -ne "") {
                    Write-Host "  (unrecognised token '$tok' -- ignored)"
                }
            }
        }
    }

    $chosen = [System.Collections.Generic.List[hashtable]]::new()
    for ($i = 0; $i -lt $Bundles.Count; $i++) {
        if ($selected[$i]) { $chosen.Add($Bundles[$i]) }
    }
    if ($chosen.Count -eq 0) {
        Write-Host "  No bundles selected. Exiting."
        exit 0
    }
    return $chosen
}

function Show-SelectionSummary {
    param($SelectedBundles, [string]$Mode)
    Write-Host ""
    Write-Host "Will $Mode $($SelectedBundles.Count) bundle(s):"
    foreach ($b in $SelectedBundles) {
        $bname = Get-BundleDisplayName $b
        $bdesc = if ($b.Manifest.description) { " -- $($b.Manifest.description)" } else { "" }
        $parts = @()
        if ($b.Manifest.content) {
            foreach ($prop in $b.Manifest.content.PSObject.Properties) {
                $items = $prop.Value.items
                $count = if ($items) { @($items).Count } else { 0 }
                if ($count -gt 0) { $parts += "$count $($prop.Name)" }
            }
        }
        $summary = if ($parts.Count -gt 0) { $parts -join ", " } else { "no items" }
        Write-Host "  - $bname$bdesc"
        Write-Host "    Contents: $summary"
    }
}

# ---------------------------------------------------------------------------
# Registry helpers
# ---------------------------------------------------------------------------
function Test-BundleHasKey {
    param($Bundle, [string]$ManifestKey)
    if (-not $ManifestKey) { return $false }
    $content = $Bundle.Manifest.content
    if (-not $content) { return $false }
    # PSObject.Properties probe is StrictMode-safe; dot-notation throws on missing key.
    $prop = $content.PSObject.Properties[$ManifestKey]
    if (-not $prop) { return $false }
    $section = $prop.Value
    if (-not $section) { return $false }
    $rel = $section.file
    if (-not $rel) { return $false }
    return Test-Path -LiteralPath (Join-Path $Bundle.Dir $rel)
}

function Test-BundleRunsEntry {
    param($Bundle, $Entry)
    # install.py _bundle_runs_entry: the entry's install step runs for this
    # bundle when it has an install function and the bundle carries its
    # ManifestKey or one of its AlsoKeys.
    if ($null -eq $Entry.InstallFn -or $null -eq $Entry.ManifestKey) { return $false }
    $keys = @($Entry.ManifestKey)
    if ($Entry.ContainsKey("AlsoKeys") -and $null -ne $Entry["AlsoKeys"]) { $keys += @($Entry["AlsoKeys"]) }
    foreach ($k in $keys) {
        if (Test-BundleHasKey -Bundle $Bundle -ManifestKey $k) { return $true }
    }
    return $false
}

function Get-BundleUninstallNames {
    param($Bundle, [string]$ContentType)
    $content = $Bundle.Manifest.content
    if (-not $content) { return @() }
    # PSObject.Properties probe is StrictMode-safe; dot-notation throws on missing key.
    $prop = $content.PSObject.Properties[$ContentType]
    if (-not $prop) { return @() }
    $section = $prop.Value
    if (-not $section -or -not $section.items) { return @() }
    return @($section.items | Where-Object { $_.name } | ForEach-Object { $_.name })
}

# ---------------------------------------------------------------------------
# Interactive credential prompts
# ---------------------------------------------------------------------------
function Get-Credentials {
    param([string]$Mode = "installer")
    Write-Host ""
    Write-Host "VCF Content Factory -- $Mode"
    Write-Host "Press Enter to accept [defaults] shown in brackets."
    Write-Host ""

    if (-not $script:OpsHost) {
        $script:OpsHost = Read-Host "VCF Operations host"
        if (-not $script:OpsHost) { Write-Fail "Host is required." }
    }

    # Prompt for SSL verification only when neither -SkipSslVerify nor
    # VCFOPS_VERIFY_SSL=false was supplied.  $SkipSslVerify already merges
    # both sources, so $false here means neither was set by the caller.
    if (-not $SkipSslVerify) {
        $sslAns = Read-Host "Verify SSL certificate? [Y/n]"
        if ($sslAns -eq 'n' -or $sslAns -eq 'no' -or $sslAns -eq 'N' -or $sslAns -eq 'No') {
            # Recorded under its own name; the caller promotes it to the real
            # $SkipSslVerify switch after Get-Credentials returns.
            $script:SslPromptDeclined = $true
        }
    }

    if (-not $script:User) {
        $inp = Read-Host "Username [admin]"
        $script:User = if ($inp) { $inp } else { "admin" }
    }

    # Auth-source support contract (see README_framework.md "Authentication"):
    # Supported: Local (recommended), vCenter SSO (VC/VC_GROUP), Active Directory
    # (UPN form), LDAP (per spec; untested by us).  Not supported: VIDB ("VCF SSO")
    # and VIDM (Workspace ONE Access) -- both are federated SSO sources that refuse
    # programmatic password grants.  Use a Local service account for those deployments.
    if (-not $script:AuthSource) {
        $inp = Read-Host ("Auth source name (or 'local'). Type 'local' for local accounts;" +
            " for non-local sources, type the auth-source name as configured" +
            " in VCF Operations (e.g. your vCenter SSO source, AD source, or" +
            " LDAP source). VIDB and VIDM are not supported -- use a local" +
            " account. [local]")
        $script:AuthSource = $inp
    }
    $script:AuthSource = Resolve-AuthSource $script:AuthSource

    if (-not $script:Password) {
        $secPw = Read-Host "Password" -AsSecureString
        $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secPw)
        $script:Password = [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        if (-not $script:Password) { Write-Fail "Password is required." }
    }
}

# ---------------------------------------------------------------------------
# Suite API helpers
# ---------------------------------------------------------------------------
$script:Token   = $null
$script:BaseUrl = $null

function Invoke-Api {
    param(
        [string]$Method,
        [string]$Path,
        [hashtable]$Headers = @{},
        [object]$Body = $null,
        [hashtable]$Query = @{}
    )

    $uri = "$script:BaseUrl$Path"
    if ($Query.Count -gt 0) {
        $qs = ($Query.GetEnumerator() | ForEach-Object { "$($_.Key)=$([uri]::EscapeDataString([string]$_.Value))" }) -join "&"
        $uri = "${uri}?${qs}"
    }

    $allHeaders = @{
        "Accept"       = "application/json"
        "Content-Type" = "application/json"
    }
    if ($script:Token) {
        $allHeaders["Authorization"] = "vRealizeOpsToken $script:Token"
    }
    foreach ($k in $Headers.Keys) { $allHeaders[$k] = $Headers[$k] }

    $params = @{
        Method  = $Method
        Uri     = $uri
        Headers = $allHeaders
    }
    if ($null -ne $Body) {
        $params["Body"] = ($Body | ConvertTo-Json -Depth 20 -Compress)
    }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
        $params["SkipCertificateCheck"] = $true
    }

    try {
        return Invoke-RestMethod @params
    } catch {
        $statusCode = $_.Exception.Response.StatusCode.value__
        $responseBody = ""
        try {
            $reader = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
            $responseBody = $reader.ReadToEnd()
        } catch {}
        return @{ __statusCode = $statusCode; __body = $responseBody; __error = $_ }
    }
}

function Get-StatusCode($resp) {
    # [System.Collections.IDictionary] and .Contains(), NOT [hashtable] and
    # .ContainsKey(): this must classify an envelope exactly the way
    # Get-PropValue does, because this diff routes the same object through
    # both.  A shape one of them treats as an error envelope and the other
    # as a PSCustomObject is how a "checked the status" guard silently stops
    # guarding.
    if ($resp -is [System.Collections.IDictionary] -and $resp.Contains("__statusCode")) {
        return [int]$resp["__statusCode"]
    }
    return 200
}

function Authenticate {
    $body = @{
        username   = $script:User
        password   = $script:Password
        authSource = $script:AuthSource
    }
    $allHeaders = @{
        "Accept"       = "application/json"
        "Content-Type" = "application/json"
    }
    $params = @{
        Method          = "POST"
        Uri             = "$script:BaseUrl/api/auth/token/acquire"
        Headers         = $allHeaders
        Body            = ($body | ConvertTo-Json -Compress)
        UseBasicParsing = $true
    }
    # install.py Client.authenticate: anything but a 200 is "Authentication
    # failed (<status>): <answer>" on one line, the answer as the server sent
    # it.  Invoke-WebRequest, not Invoke-RestMethod: on PowerShell 7 a refused
    # request's body reaches the error record re-formatted (a one-line JSON
    # answer comes back indented over several lines) and the response is
    # disposed, so the raw text is only kept with -SkipHttpErrorCheck (6+).
    # On Windows PowerShell 5.1 a non-2xx throws, and ErrorDetails carries
    # the body as sent.  With no HTTP answer at all (a transport error) the
    # line is the exception's own message.
    if ($PSVersionTable.PSVersion.Major -ge 6) {
        $params["SkipHttpErrorCheck"] = $true
        if ($SkipSslVerify) { $params["SkipCertificateCheck"] = $true }
    }
    $fail = $null
    $status = $null
    $text = ""
    try {
        $resp = Invoke-WebRequest @params
        $status = [int]$resp.StatusCode
        $text = [string]$resp.Content
    } catch {
        $err = $_
        $respProp = $err.Exception.PSObject.Properties["Response"]
        if ($null -ne $respProp -and $null -ne $respProp.Value) {
            try { $status = [int]$respProp.Value.StatusCode } catch { $status = $null }
        }
        if ($null -eq $status) {
            $fail = "Authentication failed: $(ConvertTo-OneLine $err.Exception.Message)"
        } elseif ($null -ne $err.ErrorDetails -and $err.ErrorDetails.Message) {
            $text = [string]$err.ErrorDetails.Message
        } else {
            try {
                $reader = New-Object System.IO.StreamReader($respProp.Value.GetResponseStream())
                $text = $reader.ReadToEnd()
            } catch { $text = "" }
        }
    }
    if (-not $fail -and $status -ne 200) {
        $fail = "Authentication failed (${status}): $(ConvertTo-OneLine $text)"
    }
    if (-not $fail) {
        $token = $null
        try { $token = Get-PropValue ($text | ConvertFrom-Json) "token" } catch { $token = $null }
        if ($token -is [string] -and $token) {
            $script:Token = $token
        } else {
            $fail = "Authentication failed: the token answer is not JSON with a token"
        }
    }
    if ($fail) { Write-Fail $fail }
}

function ConvertTo-OneLine {
    param([string]$Text)
    # install.py _one_line: trimmed, each line break (and the blanks around
    # it) one space, so a pretty-printed answer is one message line.
    if ($null -eq $Text) { return "" }
    return ($Text.Trim() -replace '\s*[\r\n]+\s*', ' ')
}

function Get-OwnerId {
    # Extracted from Invoke-Install so the missing-id guard below is reachable
    # from the test harness.  Inline in a 200-line install driver it was
    # unreachable, i.e. an untested guard, which is how guards rot.
    $currentUser = Get-CurrentUser
    $ownerId = Get-PropValue $currentUser "id"
    if (-not $ownerId) {
        Write-Fail "/api/auth/currentuser returned no user id; cannot stamp content ownership"
    }
    return $ownerId
}

function Get-CurrentUser {
    $resp = Invoke-Api -Method GET -Path "/api/auth/currentuser"
    if ((Get-StatusCode $resp) -ne 200) { Write-Fail "currentuser failed: $(Get-PropValue $resp '__body')" }
    return $resp
}

function Get-MarkerFilename {
    param([int]$TimeoutSeconds = 120)

    $deadline = [System.DateTime]::UtcNow.AddSeconds($TimeoutSeconds)

    # Every read of an export-status envelope below goes through Get-PropValue.
    # An error envelope (the hashtable Invoke-Api builds on an HTTP failure) has
    # none of these members, and a raw dot-access on it is a terminating error
    # under StrictMode.  In the try/catch loops that surfaced as a misleading
    # "timed out" after the full timeout; at the uncaught site it was a crash.
    #
    # This first loop waits for any PRIOR export to finish before the probe
    # POST below starts one of ours.  Its exit condition is therefore a state
    # claim about the instance, and Get-PropValue's safe default (empty string
    # for a member that is not there) is indistinguishable from a legitimate
    # idle answer.  Without the status gate, one transient 5xx -- whose error
    # envelope carries no "state" at all -- read as "nothing is running", the
    # probe POST overlapped a live export, and the install died task-busy.
    # Same class as the create-on-failed-lookup guard (Assert-LookupOk), one
    # layer down: this is a POLL, not a pre-mutation lookup.
    #
    # Assert-LookupOk is deliberately NOT used here.  It refuses on the first
    # non-200, which is right before a mutation and wrong for a poll whose
    # whole job is to outlast a transient.  An unknown status keeps polling
    # and, only at the deadline, fails with a sentence naming what we last
    # saw.  Structure and behaviour match install.py:360-368 line for line;
    # the two installers drifting here is its own defect class.
    #
    # BOUNDARY (matches install.py:362-365, do not "fix" without fixing both):
    # a 200 whose body carries no "state" IS treated as idle.  That is the
    # never-exported instance, and refusing there would burn the full timeout
    # and then abort first install on a clean box.  Only a non-200 means "we
    # do not know".
    $lastSeen = "no status response yet"
    while ($true) {
        try {
            $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
            $sc = Get-StatusCode $g
            if ($sc -eq 200) {
                $st = [string](Get-PropValue $g "state")
                $lastSeen = "state=$st"
                if ($st -ne "RUNNING" -and $st -ne "INITIALIZED") { break }
            } else {
                $lastSeen = "HTTP $sc"
            }
        } catch {
            $lastSeen = "status request threw: $_"
        }
        if ([System.DateTime]::UtcNow -gt $deadline) { Write-Fail "Timed out waiting for prior export to finish (last seen: $lastSeen)" }
        Start-Sleep -Seconds 2
    }

    $priorStart = 0
    try {
        $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
        $priorStartRaw = Get-PropValue $g "startTime"
        if ($priorStartRaw) { $priorStart = [long]$priorStartRaw }
    } catch {}

    $exportBody = @{ scope = "CUSTOM"; contentTypes = @("SUPER_METRICS") }
    $r = Invoke-Api -Method POST -Path "/api/content/operations/export" -Body $exportBody
    $sc = Get-StatusCode $r
    if ($sc -ne 200 -and $sc -ne 202) { Write-Fail "Marker-probe export failed ($sc): $(Get-PropValue $r '__body')" }

    $deadline = [System.DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ($true) {
        $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
        $st = [string](Get-PropValue $g "state")
        $startTimeRaw = Get-PropValue $g "startTime"
        $startTime = if ($startTimeRaw) { [long]$startTimeRaw } else { 0 }
        if ($startTime -gt $priorStart -and $st -like "FINI*") { break }
        # $st is "" for an error envelope as well as for a 200 that omits the
        # member, so the timeout sentence names the HTTP status too; "state="
        # alone sent an operator looking at the wrong thing.  Unlike
        # install.py:383, a non-200 here keeps polling rather than dying on
        # the first transient: this loop is already past the probe POST, the
        # export is running, and outlasting a blip is the recoverable answer.
        $sc = Get-StatusCode $g
        if ([System.DateTime]::UtcNow -gt $deadline) { Write-Fail "Marker-probe export timed out; state=$st (last status HTTP $sc)" }
        Start-Sleep -Seconds 2
    }

    $zipUri = "$script:BaseUrl/api/content/operations/export/zip"
    $zipParams = @{ Uri = $zipUri; Method = "GET" }
    if ($script:Token) { $zipParams["Headers"] = @{ Authorization = "vRealizeOpsToken $script:Token" } }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $zipParams["SkipCertificateCheck"] = $true }

    $tmpZip = [System.IO.Path]::GetTempFileName() + ".zip"
    Invoke-WebRequest @zipParams -OutFile $tmpZip

    $zip = [System.IO.Compression.ZipFile]::OpenRead($tmpZip)
    $marker = $null
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName.EndsWith("L.v1")) { $marker = $entry.FullName; break }
    }
    $zip.Dispose()
    Remove-Item -LiteralPath $tmpZip -Force

    if (-not $marker) { Write-Fail "Export zip did not contain a *L.v1 marker file" }
    return $marker
}

function Write-ImportSummaryWarnings {
    param($Status)
    # Reports per-content-type summaries that failed, skipped anything, or
    # ended in an unexpected state, even when the top-level state is FINISHED.
    #
    # The condition is deliberately identical to install.py:454, including the
    # skipped>0 term.  Narrowing it here (to imported=0 only) looked like a
    # cry-wolf fix and was a regression: the named, per-content-type advisory
    # that replaced it covers DASHBOARDS and VIEW_DEFINITIONS ONLY, so
    # SUPER_METRICS and REPORTS were left with no signal at all.  An operator
    # whose super metrics all skipped got "OK  Imported 4 super metric(s)" as
    # the last line over an instance that did not change.
    #
    # If this line is ever narrowed, narrow install.py:454 in the same commit.
    # The two installers drifting is the defect class this whole area exists
    # to close.
    #
    # Split out of Import-ContentZip so it can be exercised without an
    # appliance: this runs after content has been imported, so any error
    # escaping it leaves a partial install.  Every read is probe-based; a
    # status envelope with no operationSummaries is normal, not exceptional.
    $summaries = Get-PropValue $Status "operationSummaries"
    if (-not $summaries) { return }
    foreach ($os in @($summaries)) {
        if ($null -eq $os) { continue }
        $osState = [string](Get-PropValue $os "state")
        $osFailedRaw = Get-PropValue $os "failed"
        $osFailed = if ($osFailedRaw) { [int]$osFailedRaw } else { 0 }
        $osSkippedRaw = Get-PropValue $os "skipped"
        $osSkipped = if ($osSkippedRaw) { [int]$osSkippedRaw } else { 0 }
        $osImported = Get-PropValue $os "imported"
        $osType = [string](Get-PropValue $os "contentType")
        if (($osState -ne "FINISHED" -and $osState -ne "") -or $osFailed -gt 0 -or $osSkipped -gt 0) {
            Write-Host ("WARN: content type ${osType}: " +
                "imported=$osImported skipped=$osSkipped failed=$osFailed state=$osState")
        }
    }
}

function Import-ContentZip {
    param(
        [byte[]]$ZipBytes,
        [string]$Label,
        [int]$TimeoutSeconds = 180,
        [int]$Retries = 4
    )

    $priorEnd = 0
    try {
        $pre = Invoke-Api -Method GET -Path "/api/content/operations/import"
        $priorEndRaw = Get-PropValue $pre "endTime"
        if ($priorEndRaw) { $priorEnd = [long]$priorEndRaw }
    } catch {}

    $importUri = "$script:BaseUrl/api/content/operations/import?force=true"

    Add-Type -AssemblyName System.Net.Http

    $success = $false
    for ($attempt = 1; $attempt -le $Retries; $attempt++) {
        $handler = New-Object System.Net.Http.HttpClientHandler
        if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
            # PS 7+ / .NET Core: set the callback directly on the handler.
            # PS 5.1 / .NET Framework: ServicePointManager (set at script startup)
            # covers HttpClient too, so no per-handler callback is needed.
            $handler.ServerCertificateCustomValidationCallback = [System.Net.Http.HttpClientHandler]::DangerousAcceptAnyServerCertificateValidator
        }
        $httpClient = New-Object System.Net.Http.HttpClient($handler)
        if ($script:Token) {
            $httpClient.DefaultRequestHeaders.Add("Authorization", "vRealizeOpsToken $script:Token")
        }

        $content = New-Object System.Net.Http.MultipartFormDataContent
        $fileContent = New-Object System.Net.Http.ByteArrayContent(,$ZipBytes)
        $fileContent.Headers.ContentType = [System.Net.Http.Headers.MediaTypeHeaderValue]::Parse("application/zip")
        $content.Add($fileContent, "contentFile", "content.zip")

        try {
            $response = $httpClient.PostAsync($importUri, $content).Result
            # $response.StatusCode is System.Net.HttpStatusCode (enum); cast to int.
            # Guard against null in case the task returned without a response.
            if ($null -eq $response) { Write-Fail "Import POST for $Label returned null response" }
            $statusCode = [int]$response.StatusCode
            if ($statusCode -eq 403) {
                $wait = [Math]::Pow(2, $attempt)
                Write-Host "    [retry $attempt/$Retries] 403 task busy, waiting ${wait}s..."
                Start-Sleep -Seconds $wait
                $httpClient.Dispose()
                continue
            }
            if ($statusCode -ne 200 -and $statusCode -ne 202) {
                $body = $response.Content.ReadAsStringAsync().Result
                Write-Fail "Import POST failed for $Label ($statusCode): $body"
            }
            $success = $true
            $httpClient.Dispose()
            break
        } catch {
            $httpClient.Dispose()
            Write-Fail "Import POST for $Label threw: $_"
        }
    }
    if (-not $success) { Write-Fail "Import POST for $Label failed after $Retries retries (task busy)" }

    $deadline = [System.DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    $sc = 0
    while ($true) {
        $s = Invoke-Api -Method GET -Path "/api/content/operations/import"
        # Probe-safe reads: the status envelope is not guaranteed to carry
        # every field, and a dot-access on a missing one is a terminating
        # error here (see Get-PropValue).
        #
        # $sc is read for the timeout sentence only (#121).  This loop
        # deliberately keeps polling on a non-200, exactly as the marker-probe
        # loop above does: the import is already running on the instance by
        # this point, so outlasting a transient blip is the recoverable
        # answer.  That tolerance is what makes the status worth naming --
        # a run that 503'd for the whole timeout looks identical, from the
        # message alone, to one that never started.
        $sc = Get-StatusCode $s
        $state = [string](Get-PropValue $s "state")
        $endTimeRaw = Get-PropValue $s "endTime"
        $endTime = if ($endTimeRaw) { [long]$endTimeRaw } else { 0 }
        if ($endTime -gt $priorEnd -and $state -ne "RUNNING" -and $state -ne "INITIALIZED") {
            if ($state.ToUpper() -like "*FAIL*") { Write-Fail "Import of $Label finished with state=$state" }
            Write-ImportSummaryWarnings -Status $s
            # Returns the import-status object so callers can inspect
            # operationSummaries.  Call sites that do not need it must assign
            # to $null: an uncaptured return value would join the calling
            # function's output stream.
            return $s
        }
        # "state=" alone is not a verdict: an empty $state means BOTH "a 200
        # that omitted the member" and "we never got a usable answer at all",
        # and an operator reading the first meaning goes looking at the wrong
        # thing.  Name the last-seen HTTP status too, the same way the
        # marker-probe timeout above does (#121).
        if ([System.DateTime]::UtcNow -gt $deadline) { Write-Fail "Import of $Label timed out; state=$state (last status HTTP $sc)" }
        Start-Sleep -Seconds 2
    }
}

function Get-DefaultPolicyId {
    # This is the site the #109 review measured throwing: on an error envelope
    # $resp.policySummaries is a PropertyNotFoundException, and this runs at
    # InstallOrder 3 via Install-SmEnable, i.e. AFTER content has landed.  The
    # operator got a raw .NET stack trace over a half-modified instance where
    # the Write-Fail below is the sentence they can act on.
    $resp = Invoke-Api -Method GET -Path "/api/policies"
    foreach ($p in (Get-PropList $resp "policySummaries")) {
        if ($null -eq $p) { continue }
        if (Get-PropValue $p "defaultPolicy") { return (Get-PropValue $p "id") }
    }
    $sc = Get-StatusCode $resp
    Write-Fail "No default policy found in /api/policies (HTTP $sc)"
}

function Get-SupermetricsByName {
    param([string[]]$Names)
    $found = @{}
    $page = 0; $pageSize = 1000
    $target = [System.Collections.Generic.HashSet[string]]::new($Names)
    do {
        $resp = Invoke-Api -Method GET -Path "/api/supermetrics" -Query @{ page = "$page"; pageSize = "$pageSize" }
        # Callers treat an absent name as "not on the instance" and either skip
        # the enable or report "already removed".  Both are state claims.
        Assert-LookupOk -Response $resp -What "Super metric lookup"
        $items = Get-PropList $resp "superMetrics"
        foreach ($sm in $items) {
            if ($null -eq $sm) { continue }
            $smName = [string](Get-PropValue $sm "name")
            if ($smName -and $target.Contains($smName)) { $found[$smName] = Get-PropValue $sm "id" }
        }
        $total = Get-PageTotalCount $resp
        if ($total -eq 0) { $total = $items.Count }
        $page++
    } while (($page * $pageSize) -lt $total -and $items.Count -gt 0)
    return $found
}

function Import-PolicyZip {
    param([byte[]]$ZipBytes)
    # POST /api/policies/import?forceImport=true as multipart/form-data.
    # The session-level Content-Type header must NOT be application/json for
    # multipart uploads -- we use Invoke-RestMethod with -Form which sets the
    # correct boundary automatically.
    $uri = "$script:BaseUrl/api/policies/import?forceImport=true"
    Add-Type -AssemblyName System.Net.Http
    $content = New-Object System.Net.Http.MultipartFormDataContent
    $byteArray = New-Object System.Net.Http.ByteArrayContent(,$ZipBytes)
    $byteArray.Headers.ContentType = [System.Net.Http.Headers.MediaTypeHeaderValue]::Parse("application/zip")
    $content.Add($byteArray, "policy", "exportedPolicies.zip")

    $handler = New-Object System.Net.Http.HttpClientHandler
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
        # PS 7+ / .NET Core: set the callback directly on the handler.
        # PS 5.1 / .NET Framework: ServicePointManager (set at script startup)
        # covers HttpClient too, so no per-handler callback is needed.
        $handler.ServerCertificateCustomValidationCallback = [System.Net.Http.HttpClientHandler]::DangerousAcceptAnyServerCertificateValidator
    }
    $httpClient = New-Object System.Net.Http.HttpClient($handler)
    $httpClient.DefaultRequestHeaders.Add("Authorization", "vRealizeOpsToken $script:Token")
    $httpClient.DefaultRequestHeaders.Add("Accept", "application/json")

    try {
        $response = $httpClient.PostAsync($uri, $content).GetAwaiter().GetResult()
        $statusCode = [int]$response.StatusCode
        if ($statusCode -notin @(200, 201, 204)) {
            $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            throw "Policy import failed ($statusCode): $body"
        }
    } finally {
        $httpClient.Dispose()
        $handler.Dispose()
    }
}

function Enable-SupermetricOnDefaultPolicy {
    param($SmId, $SmName, $ResourceKinds, $PolicyId)

    # Step 1: resource-kind assignment via PUT /internal/supermetrics/assign
    # (without policyIds -- that variant does not enable content-zip SMs).
    # This wires the SM to the adapter/resource kind so it appears in views.
    $assignBody = @{
        superMetricId    = $SmId
        resourceKindKeys = @($ResourceKinds | ForEach-Object {
            @{
                adapterKind  = if ($_.adapterKindKey) { $_.adapterKindKey } else { $_.adapterKind }
                resourceKind = if ($_.resourceKindKey) { $_.resourceKindKey } else { $_.resourceKind }
            }
        })
    }
    $assignUri = "$script:BaseUrl/internal/supermetrics/assign"
    $assignHeaders = @{
        "Accept"                    = "application/json"
        "Content-Type"              = "application/json"
        "Authorization"             = "vRealizeOpsToken $script:Token"
        "X-Ops-API-use-unsupported" = "true"
    }
    $assignParams = @{
        Method  = "PUT"
        Uri     = $assignUri
        Headers = $assignHeaders
        Body    = ($assignBody | ConvertTo-Json -Depth 10 -Compress)
    }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $assignParams["SkipCertificateCheck"] = $true }
    try {
        Invoke-RestMethod @assignParams | Out-Null
    } catch {
        throw "Resource-kind assignment for SM '$SmName' failed: $_"
    }

    # Step 2: policy enablement via export -> edit XML -> import.
    # Export the Default Policy ZIP, remove any stale entry for this SM from
    # ALL <SuperMetrics> blocks (makes the method idempotent/self-healing),
    # then inject a fresh <SuperMetric enabled="true" id="..."/> under each
    # matching <SuperMetrics adapterKind="X" resourceKind="Y"> block, and
    # re-import the modified ZIP.
    $policyXml = Export-DefaultPolicyXml -PolicyId $PolicyId

    [xml]$doc = $policyXml

    # Purge stale entries for this SM from all SuperMetrics blocks.
    $staleNodes = @($doc.GetElementsByTagName("SuperMetric") |
        Where-Object { $_.GetAttribute("id") -eq $SmId })
    foreach ($node in $staleNodes) {
        $node.ParentNode.RemoveChild($node) | Out-Null
    }

    # Locate or create the correct <SuperMetrics adapterKind resourceKind> block
    # for each resource kind and inject a fresh enabled entry.
    $pkgSettings = $doc.GetElementsByTagName("PackageSettings") | Select-Object -First 1
    if (-not $pkgSettings) {
        $policyElem = $doc.GetElementsByTagName("Policy") | Select-Object -First 1
        if (-not $policyElem) { throw "Policy XML has no <Policy> element -- cannot inject SM '$SmName'" }
        $pkgSettings = $doc.CreateElement("PackageSettings")
        $policyElem.AppendChild($pkgSettings) | Out-Null
    }

    foreach ($rk in $ResourceKinds) {
        $ak = if ($rk.adapterKindKey) { $rk.adapterKindKey } else { $rk.adapterKind }
        $rkKey = if ($rk.resourceKindKey) { $rk.resourceKindKey } else { $rk.resourceKind }

        $smBlock = $null
        foreach ($candidate in @($pkgSettings.GetElementsByTagName("SuperMetrics"))) {
            if ($candidate.GetAttribute("adapterKind") -eq $ak -and
                $candidate.GetAttribute("resourceKind") -eq $rkKey) {
                $smBlock = $candidate
                break
            }
        }
        if (-not $smBlock) {
            $smBlock = $doc.CreateElement("SuperMetrics")
            $smBlock.SetAttribute("adapterKind", $ak)
            $smBlock.SetAttribute("resourceKind", $rkKey)
            $pkgSettings.AppendChild($smBlock) | Out-Null
        }

        $newEntry = $doc.CreateElement("SuperMetric")
        $newEntry.SetAttribute("enabled", "true")
        $newEntry.SetAttribute("id", $SmId)
        $smBlock.AppendChild($newEntry) | Out-Null
    }

    # Rebuild the policy ZIP with the edited XML and re-import.
    $editedXml = $doc.OuterXml
    if (-not $editedXml.StartsWith("<?xml")) {
        $editedXml = '<?xml version="1.0" encoding="UTF-8"?>' + "`n" + $editedXml
    }
    $editedXmlBytes = [System.Text.Encoding]::UTF8.GetBytes($editedXml)

    # Re-export raw ZIP to get the original filename (and any other entries).
    $tmpZip = [System.IO.Path]::GetTempFileName() + ".zip"
    try {
        $exportUri = "$script:BaseUrl/api/policies/export?id=$([uri]::EscapeDataString($PolicyId))"
        $exportHeaders = @{
            "Authorization" = "vRealizeOpsToken $script:Token"
            "Accept"        = "application/zip"
        }
        $exportParams = @{
            Method  = "GET"
            Uri     = $exportUri
            Headers = $exportHeaders
        }
        if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $exportParams["SkipCertificateCheck"] = $true }
        if ($PSVersionTable.PSVersion.Major -ge 6) {
            Invoke-WebRequest @exportParams -OutFile $tmpZip | Out-Null
        } else {
            Invoke-WebRequest @exportParams -OutFile $tmpZip -UseBasicParsing | Out-Null
        }

        # Read original ZIP to discover the XML filename and other entries.
        $ms = New-Object System.IO.MemoryStream
        $origZip = [System.IO.Compression.ZipFile]::OpenRead($tmpZip)
        try {
            $xmlEntryName = $null
            $otherEntries = @{}
            foreach ($entry in $origZip.Entries) {
                if ($entry.Name -like "*.xml") {
                    $xmlEntryName = $entry.FullName
                } else {
                    $reader = New-Object System.IO.BinaryReader($entry.Open())
                    try { $otherEntries[$entry.FullName] = $reader.ReadBytes([int]$entry.Length) }
                    finally { $reader.Dispose() }
                }
            }
            if (-not $xmlEntryName) { throw "Policy export ZIP contained no XML file" }
        } finally { $origZip.Dispose() }

        # Build new ZIP with edited XML.
        $outZip = New-Object System.IO.Compression.ZipArchive($ms, [System.IO.Compression.ZipArchiveMode]::Create, $true)
        try {
            $xmlEntry = $outZip.CreateEntry($xmlEntryName, [System.IO.Compression.CompressionLevel]::Optimal)
            $xmlStream = $xmlEntry.Open()
            $xmlStream.Write($editedXmlBytes, 0, $editedXmlBytes.Length)
            $xmlStream.Dispose()
            foreach ($name in $otherEntries.Keys) {
                $e = $outZip.CreateEntry($name, [System.IO.Compression.CompressionLevel]::Optimal)
                $s = $e.Open()
                $s.Write($otherEntries[$name], 0, $otherEntries[$name].Length)
                $s.Dispose()
            }
        } finally { $outZip.Dispose() }

        Import-PolicyZip -ZipBytes $ms.ToArray()
    } finally {
        $ms.Dispose()
        if (Test-Path -LiteralPath $tmpZip) { Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue }
    }
}

function Enable-BuiltinMetricsOnDefaultPolicy {
    param(
        [object[]]$Entries,   # each: @{adapter_kind; resource_kind; metric_key}
        [string]$PolicyId
    )
    # Group entries by (adapter_kind, resource_kind).
    $grouped = @{}
    foreach ($e in $Entries) {
        $gkey = "$($e.adapter_kind)|$($e.resource_kind)"
        if (-not $grouped.ContainsKey($gkey)) {
            $grouped[$gkey] = @{ AdapterKind = $e.adapter_kind; ResourceKind = $e.resource_kind; Keys = [System.Collections.Generic.List[string]]::new() }
        }
        $grouped[$gkey].Keys.Add($e.metric_key)
    }
    $allKeys = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($e in $Entries) { [void]$allKeys.Add($e.metric_key) }

    # Export policy and parse XML.
    $policyXml = Export-DefaultPolicyXml -PolicyId $PolicyId
    [xml]$doc = $policyXml

    # Record which keys were already enabled before our edit.
    $alreadyEnabled = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($node in @($doc.GetElementsByTagName("Metric"))) {
        $mid = $node.GetAttribute("id")
        if ($allKeys.Contains($mid) -and $node.GetAttribute("enabled").ToLower() -eq "true") {
            [void]$alreadyEnabled.Add($mid)
        }
    }

    # Purge any existing <Metric id=...> entries for keys being injected.
    $staleNodes = @($doc.GetElementsByTagName("Metric") |
        Where-Object { $allKeys.Contains($_.GetAttribute("id")) })
    foreach ($node in $staleNodes) {
        $node.ParentNode.RemoveChild($node) | Out-Null
    }

    # Locate or create PackageSettings.
    $pkgSettings = $doc.GetElementsByTagName("PackageSettings") | Select-Object -First 1
    if (-not $pkgSettings) {
        $policyElem = $doc.GetElementsByTagName("Policy") | Select-Object -First 1
        if (-not $policyElem) { throw "Policy XML has no <Policy> element -- cannot inject built-in metrics" }
        $pkgSettings = $doc.CreateElement("PackageSettings")
        $policyElem.AppendChild($pkgSettings) | Out-Null
    }

    # Inject fresh <Metrics> blocks with <Metric> entries.
    foreach ($gkey in $grouped.Keys) {
        $g = $grouped[$gkey]
        $ak = $g.AdapterKind
        $rkKey = $g.ResourceKind

        $metricsBlock = $null
        foreach ($candidate in @($pkgSettings.GetElementsByTagName("Metrics"))) {
            if ($candidate.GetAttribute("adapterKind") -eq $ak -and
                $candidate.GetAttribute("resourceKind") -eq $rkKey) {
                $metricsBlock = $candidate
                break
            }
        }
        if (-not $metricsBlock) {
            $metricsBlock = $doc.CreateElement("Metrics")
            $metricsBlock.SetAttribute("adapterKind", $ak)
            $metricsBlock.SetAttribute("resourceKind", $rkKey)
            $pkgSettings.AppendChild($metricsBlock) | Out-Null
        }

        foreach ($mk in $g.Keys) {
            $newEntry = $doc.CreateElement("Metric")
            $newEntry.SetAttribute("enabled", "true")
            $newEntry.SetAttribute("id", $mk)
            $metricsBlock.AppendChild($newEntry) | Out-Null
        }
    }

    # Rebuild ZIP and re-import.
    $editedXml = $doc.OuterXml
    if (-not $editedXml.StartsWith("<?xml")) {
        $editedXml = '<?xml version="1.0" encoding="UTF-8"?>' + "`n" + $editedXml
    }
    $editedXmlBytes = [System.Text.Encoding]::UTF8.GetBytes($editedXml)

    $tmpZip = [System.IO.Path]::GetTempFileName() + ".zip"
    $ms = New-Object System.IO.MemoryStream
    try {
        $exportUri = "$script:BaseUrl/api/policies/export?id=$([uri]::EscapeDataString($PolicyId))"
        $exportHeaders = @{
            "Authorization" = "vRealizeOpsToken $script:Token"
            "Accept"        = "application/zip"
        }
        $exportParams = @{
            Method  = "GET"
            Uri     = $exportUri
            Headers = $exportHeaders
        }
        if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $exportParams["SkipCertificateCheck"] = $true }
        if ($PSVersionTable.PSVersion.Major -ge 6) {
            Invoke-WebRequest @exportParams -OutFile $tmpZip | Out-Null
        } else {
            Invoke-WebRequest @exportParams -OutFile $tmpZip -UseBasicParsing | Out-Null
        }

        $origZip = [System.IO.Compression.ZipFile]::OpenRead($tmpZip)
        $xmlEntryName = $null
        $otherEntries = @{}
        try {
            foreach ($entry in $origZip.Entries) {
                if ($entry.Name -like "*.xml") {
                    $xmlEntryName = $entry.FullName
                } else {
                    $reader = New-Object System.IO.BinaryReader($entry.Open())
                    try { $otherEntries[$entry.FullName] = $reader.ReadBytes([int]$entry.Length) }
                    finally { $reader.Dispose() }
                }
            }
            if (-not $xmlEntryName) { throw "Policy export ZIP contained no XML file" }
        } finally { $origZip.Dispose() }

        $outZip = New-Object System.IO.Compression.ZipArchive($ms, [System.IO.Compression.ZipArchiveMode]::Create, $true)
        try {
            $xmlEntry = $outZip.CreateEntry($xmlEntryName, [System.IO.Compression.CompressionLevel]::Optimal)
            $xmlStream = $xmlEntry.Open()
            $xmlStream.Write($editedXmlBytes, 0, $editedXmlBytes.Length)
            $xmlStream.Dispose()
            foreach ($ename in $otherEntries.Keys) {
                $e = $outZip.CreateEntry($ename, [System.IO.Compression.CompressionLevel]::Optimal)
                $s = $e.Open()
                $s.Write($otherEntries[$ename], 0, $otherEntries[$ename].Length)
                $s.Dispose()
            }
        } finally { $outZip.Dispose() }

        Import-PolicyZip -ZipBytes $ms.ToArray()
    } finally {
        $ms.Dispose()
        if (Test-Path -LiteralPath $tmpZip) { Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue }
    }

    # NOTE: comma operator required, returning a HashSet (IEnumerable) without it causes
    # PowerShell to enumerate the collection through the pipeline, yielding AutomationNull
    # (empty), a bare string (1 item), or Object[] (N items) instead of the HashSet.
    # Same pattern as New-ZipBytes (line 1148) and New-DashboardZip (line 1235).
    # Bug class: PS function return unwrap; see memory/feedback_ps_function_return_unwrap.md
    return ,$alreadyEnabled
}

function Export-DefaultPolicyXml {
    param([string]$PolicyId)
    $uri = "$script:BaseUrl/api/policies/export?id=$([uri]::EscapeDataString($PolicyId))"
    $headers = @{
        "Authorization" = "vRealizeOpsToken $script:Token"
        "Accept"        = "application/zip"
    }
    $params = @{
        Method  = "GET"
        Uri     = $uri
        Headers = $headers
    }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $params["SkipCertificateCheck"] = $true }
    $tmpZip = [System.IO.Path]::GetTempFileName() + ".zip"
    try {
        if ($PSVersionTable.PSVersion.Major -ge 6) {
            Invoke-WebRequest @params -OutFile $tmpZip | Out-Null
        } else {
            # PS 5.1: Invoke-WebRequest needs custom cert callback
            Invoke-WebRequest @params -OutFile $tmpZip -UseBasicParsing | Out-Null
        }
        $zip = [System.IO.Compression.ZipFile]::OpenRead($tmpZip)
        try {
            foreach ($entry in $zip.Entries) {
                if ($entry.Name -like "*.xml") {
                    $reader = New-Object System.IO.StreamReader($entry.Open())
                    try { return $reader.ReadToEnd() }
                    finally { $reader.Dispose() }
                }
            }
            throw "Policy export ZIP contained no XML file"
        } finally { $zip.Dispose() }
    } finally {
        if (Test-Path -LiteralPath $tmpZip) { Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue }
    }
}

function Test-SupermetricsEnabled {
    param([string]$PolicyXml, [string[]]$SmIds)
    [xml]$doc = $PolicyXml
    $enabledIds = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($node in $doc.GetElementsByTagName("SuperMetric")) {
        if ($node.GetAttribute("enabled").ToLower() -eq "true") {
            [void]$enabledIds.Add($node.GetAttribute("id"))
        }
    }
    $result = @{}
    foreach ($id in $SmIds) {
        $result[$id] = $enabledIds.Contains($id)
    }
    return $result
}

function Get-GroupName {
    param($Group)
    # /api/resources/groups nests the display name two levels deep, so BOTH
    # hops need the StrictMode-safe reader: a group whose envelope omits
    # resourceKey throws on the first dot, before the .name is ever reached.
    $rk = Get-PropValue $Group "resourceKey"
    if ($null -eq $rk) { return $null }
    return Get-PropValue $rk "name"
}

function Upsert-CustomGroup {
    param($Payload)
    $name = $Payload.resourceKey.name
    $resp = Invoke-Api -Method GET -Path "/api/resources/groups" -Query @{ name = $name; pageSize = "100" }
    # This lookup chooses between PUT and POST.  Falling through to POST on a
    # failed lookup creates a SECOND custom group with the same name and
    # reports success.  Stop instead.
    Assert-LookupOk -Response $resp -What "Custom group lookup for '$name'"
    $existingId = $null
    foreach ($g in (Get-PropList $resp "groups")) {
        if ($null -eq $g) { continue }
        if ((Get-GroupName $g) -eq $name) { $existingId = Get-PropValue $g "id"; break }
    }
    if ($existingId) {
        $r = Invoke-Api -Method PUT -Path "/api/resources/groups/$existingId" -Body $Payload
        $sc = Get-StatusCode $r
        if ($sc -eq 500) {
            # The custom group PUT endpoint sometimes returns 500 even when the
            # update was applied (server-side race condition). Verify via GET
            # before treating as fatal.
            $chk = Invoke-Api -Method GET -Path "/api/resources/groups" -Query @{ name = $name; pageSize = "100" }
            # "the group exists, so the 500 was spurious" is a claim about the
            # instance.  If the verification lookup itself failed we cannot
            # make it, and must not silently downgrade to "PUT failed".
            Assert-LookupOk -Response $chk -What "Custom group PUT verification lookup for '$name'"
            $stillExists = $false
            foreach ($g in (Get-PropList $chk "groups")) {
                if ($null -eq $g) { continue }
                if ((Get-GroupName $g) -eq $name) { $stillExists = $true; break }
            }
            if ($stillExists) {
                Write-Warn "Custom group PUT returned 500 but group exists -- treating as success: $name"
            } else {
                Write-Fail "Custom group PUT failed ($sc)"
            }
        } elseif ($sc -ne 200 -and $sc -ne 201 -and $sc -ne 204) {
            Write-Fail "Custom group PUT failed ($sc)"
        }
    } else {
        $r = Invoke-Api -Method POST -Path "/api/resources/groups" -Body $Payload
        $sc = Get-StatusCode $r
        if ($sc -ne 200 -and $sc -ne 201) { Write-Fail "Custom group POST failed ($sc)" }
    }
}

# Uninstall: Suite API delete helpers
function Remove-Supermetric {
    param([string]$SmId)
    $resp = Invoke-Api -Method DELETE -Path "/api/supermetrics/$SmId"
    return Get-StatusCode $resp
}

function Find-CustomGroupIds {
    param([string[]]$Names)
    $found = @{}
    $target = [System.Collections.Generic.HashSet[string]]::new($Names)
    $page = 0; $pageSize = 1000
    do {
        $resp = Invoke-Api -Method GET -Path "/api/resources/groups" `
            -Query @{ page = "$page"; pageSize = "$pageSize" }
        Assert-LookupOk -Response $resp -What "Custom group lookup"
        $groups = Get-PropList $resp "groups"
        if ($groups.Count -eq 0) { break }
        foreach ($g in $groups) {
            if ($null -eq $g) { continue }
            $n = [string](Get-GroupName $g)
            if ($n -and $target.Contains($n)) { $found[$n] = Get-PropValue $g "id" }
        }
        $total = Get-PageTotalCount $resp
        if ($total -eq 0) { $total = $groups.Count }
        $page++
    } while (($page * $pageSize) -lt $total -and $groups.Count -gt 0)
    return $found
}

function Remove-CustomGroup {
    param([string]$GroupId)
    $resp = Invoke-Api -Method DELETE -Path "/api/resources/groups/$GroupId"
    return Get-StatusCode $resp
}

# ---------------------------------------------------------------------------
# Content-zip builders (install mode)
# ---------------------------------------------------------------------------
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

function New-ZipBytes {
    param([hashtable]$Entries)
    $ms = New-Object System.IO.MemoryStream
    $zip = New-Object System.IO.Compression.ZipArchive($ms, [System.IO.Compression.ZipArchiveMode]::Create, $true)
    foreach ($key in $Entries.Keys) {
        $val = $Entries[$key]
        $entry = $zip.CreateEntry($key, [System.IO.Compression.CompressionLevel]::Optimal)
        $stream = $entry.Open()
        if ($val -is [string]) {
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($val)
            $stream.Write($bytes, 0, $bytes.Length)
        } elseif ($val -is [byte[]]) {
            $stream.Write($val, 0, $val.Length)
        }
        $stream.Close()
    }
    $zip.Dispose()
    return ,$ms.ToArray()
}

function New-SmZip {
    param($SmDict, $Marker, $OwnerId)
    $entries = @{
        $Marker              = $OwnerId
        "supermetrics.json"  = ($SmDict | ConvertTo-Json -Depth 20)
        "configuration.json" = (@{ superMetrics = (@($SmDict.PSObject.Properties.Name).Count); type = "ALL" } | ConvertTo-Json -Compress)
    }
    return New-ZipBytes $entries
}

function New-ViewsInnerZip {
    param([string]$XmlText)
    return New-ZipBytes @{ "content.xml" = $XmlText }
}

function New-DashboardInnerZip {
    param([string]$DashJson)
    $entries = @{
        "dashboard/dashboard.json"                        = $DashJson
        "dashboard/resources/resources.properties"        = ""
        "dashboard/resources/resources_es.properties"     = ""
        "dashboard/resources/resources_fr.properties"     = ""
        "dashboard/resources/resources_ja.properties"     = ""
    }
    return New-ZipBytes $entries
}

function New-DashboardZip {
    param($ViewsXml, $DashJson, $Marker, $OwnerId, $NViews, $NDashboards, $DashboardIds)

    # No dashboard (a views-only bundle): no dashboard members, as install.py
    # _build_dashboard_zip.
    $hasDash = [bool]$DashJson
    $innerDash = $null
    if ($hasDash) {
        $patchedJson = $DashJson -replace "PLACEHOLDER_USER_ID", $OwnerId
        $innerDash = New-DashboardInnerZip -DashJson $patchedJson
    }

    $sharingList = @(@{
        groupName  = "Everyone"
        sourceType = "LOCAL"
        dashboards = @($DashboardIds | ForEach-Object { @{ dashboardId = $_ } })
    })

    $userMappings = @{
        sources = @()
        users   = @(@{ userName = $script:User; userId = $OwnerId })
    }

    $config = @{ type = "CUSTOM" }
    if ($NViews -gt 0) { $config["views"] = $NViews }
    if ($hasDash -and $NDashboards -gt 0) {
        $config["dashboards"] = $NDashboards
        $config["dashboardsByOwner"] = @(@{ owner = $OwnerId; count = $NDashboards })
    }

    $ms = New-Object System.IO.MemoryStream
    $outerZip = New-Object System.IO.Compression.ZipArchive($ms, [System.IO.Compression.ZipArchiveMode]::Create, $true)

    $e = $outerZip.CreateEntry($Marker, [System.IO.Compression.CompressionLevel]::Optimal)
    $s = $e.Open()
    $b = [System.Text.Encoding]::UTF8.GetBytes($OwnerId)
    $s.Write($b, 0, $b.Length); $s.Close()

    if ($NViews -gt 0 -and $ViewsXml) {
        $viewsInner = New-ViewsInnerZip -XmlText $ViewsXml
        $e = $outerZip.CreateEntry("views.zip", [System.IO.Compression.CompressionLevel]::Optimal)
        $s = $e.Open(); $s.Write($viewsInner, 0, $viewsInner.Length); $s.Close()
    }

    if ($hasDash) {
        $outerZip.CreateEntry("dashboards/") | Out-Null
        $outerZip.CreateEntry("dashboardsharings/") | Out-Null

        $e = $outerZip.CreateEntry("dashboards/$OwnerId", [System.IO.Compression.CompressionLevel]::Optimal)
        $s = $e.Open(); $s.Write($innerDash, 0, $innerDash.Length); $s.Close()

        $sharingJson = [System.Text.Encoding]::UTF8.GetBytes(($sharingList | ConvertTo-Json -Depth 10))
        $e = $outerZip.CreateEntry("dashboardsharings/$OwnerId", [System.IO.Compression.CompressionLevel]::Optimal)
        $s = $e.Open(); $s.Write($sharingJson, 0, $sharingJson.Length); $s.Close()

        $umJson = [System.Text.Encoding]::UTF8.GetBytes(($userMappings | ConvertTo-Json -Depth 10))
        $e = $outerZip.CreateEntry("usermappings.json", [System.IO.Compression.CompressionLevel]::Optimal)
        $s = $e.Open(); $s.Write($umJson, 0, $umJson.Length); $s.Close()
    }

    $cfgJson = [System.Text.Encoding]::UTF8.GetBytes(($config | ConvertTo-Json -Depth 10 -Compress))
    $e = $outerZip.CreateEntry("configuration.json", [System.IO.Compression.CompressionLevel]::Optimal)
    $s = $e.Open(); $s.Write($cfgJson, 0, $cfgJson.Length); $s.Close()

    $outerZip.Dispose()
    return ,$ms.ToArray()
}

function Get-DashboardIds {
    param([string]$DashJson, [string]$OwnerId)
    $patchedJson = $DashJson -replace "PLACEHOLDER_USER_ID", $OwnerId
    $data = $patchedJson | ConvertFrom-Json
    return @($data.dashboards | Where-Object { $_.id } | ForEach-Object { $_.id })
}

# ---------------------------------------------------------------------------
# Advisory helpers (parity with install.py: _bounded_names,
# _extract_dashboard_names, _extract_view_names, _all_skipped_summaries)
# ---------------------------------------------------------------------------
# Bounds for the content names interpolated into the "NOT updated" advisory.
# That string prints twice (inline WARN plus the ATTENTION trailer), so a
# single pathological name or a bundle carrying dozens of objects must not
# fill the operator's screen.  Deliberately re-stated rather than imported:
# this script ships standalone inside every bundle zip.
#
# CALLING CONVENTION for the three name helpers below: each returns a
# comma-wrapped array, so a one-name or zero-name result survives the pipeline
# as an array rather than unwrapping to a bare string or $null.  Assign the
# result directly.  Do NOT write @(Get-BoundedNames ...): wrapping an already
# comma-wrapped return produces a one-element array whose single element is
# the real array, and .Count then reads 1 for every input.
$script:AdvisoryNameMaxChars = 120
$script:AdvisoryNamesMax = 20

function Get-BoundedNames {
    param([object[]]$Names)
    # Coerce, clip and cap content names bound for an advisory line.
    # Never throws: every caller runs AFTER content has been imported, so an
    # escaping error from a message-decoration helper would abort the
    # installer mid-run and leave a partial install.
    $out = New-Object System.Collections.Generic.List[string]
    try {
        foreach ($name in $Names) {
            $text = [string]$name
            if ($text.Length -gt $script:AdvisoryNameMaxChars) {
                $text = $text.Substring(0, $script:AdvisoryNameMaxChars) + "..."
            }
            $out.Add($text)
        }
    } catch {
        return ,@()
    }
    if ($out.Count -gt $script:AdvisoryNamesMax) {
        $extra = $out.Count - $script:AdvisoryNamesMax
        $kept = $out.GetRange(0, $script:AdvisoryNamesMax)
        $kept.Add("and $extra more")
        return ,$kept.ToArray()
    }
    # Comma-wrapped: PowerShell unwraps single-element collections on return.
    return ,$out.ToArray()
}

function Get-DashboardAdvisoryNames {
    param([string]$DashJson, [string]$OwnerId)
    # Names of the dashboards in a rendered dashboard.json, best effort.
    $names = New-Object System.Collections.Generic.List[string]
    try {
        $patched = $DashJson -replace "PLACEHOLDER_USER_ID", $OwnerId
        $data = $patched | ConvertFrom-Json
        if ($null -eq $data) { return ,@() }
        # ConvertFrom-Json happily returns an array, a string or a number.
        # PSObject.Properties probe is StrictMode-safe; dot-notation throws.
        $prop = $data.PSObject.Properties["dashboards"]
        if (-not $prop -or $null -eq $prop.Value) { return ,@() }
        # Must be a JSON array.  A string or a lone object here means the
        # document is not what the renderer emits, and naming "?" would be
        # worse than naming nothing: install.py returns [] for the same input
        # and the advisory falls back to the generic word "dashboard".
        if ($prop.Value -isnot [System.Array]) { return ,@() }
        foreach ($d in @($prop.Value)) {
            $name = ""
            if ($null -ne $d) {
                $nameProp = $d.PSObject.Properties["name"]
                if ($nameProp -and $nameProp.Value) { $name = [string]$nameProp.Value }
                if (-not $name) {
                    $idProp = $d.PSObject.Properties["id"]
                    if ($idProp -and $idProp.Value) { $name = [string]$idProp.Value }
                }
            }
            if (-not $name) { $name = "?" }
            $names.Add($name)
        }
    } catch {
        return ,@()
    }
    $bounded = Get-BoundedNames -Names $names.ToArray()
    return ,$bounded
}

function Get-ViewAdvisoryNames {
    param([string]$ViewsXml)
    # Titles of the views in a rendered views_content.xml, best effort.
    # Walks every ViewDef and takes its direct <Title> child, falling back to
    # a name attribute -- the same extraction install.py performs.  A real
    # parse (rather than a regex) ignores attributes on <Title> and hands back
    # decoded text, so a view named "CPU & Memory" prints that way instead of
    # "CPU &amp; Memory" beside the unescaped dashboard names.
    $names = New-Object System.Collections.Generic.List[string]
    try {
        if (-not $ViewsXml) { return ,@() }
        $doc = New-Object System.Xml.XmlDocument
        # No external entity resolution: this parses a file off disk.
        $doc.XmlResolver = $null
        $doc.LoadXml($ViewsXml)
        foreach ($viewDef in $doc.SelectNodes("//ViewDef")) {
            $name = ""
            $titleNode = $viewDef.SelectSingleNode("Title")
            if ($null -ne $titleNode) { $name = ([string]$titleNode.InnerText).Trim() }
            if (-not $name) { $name = ([string]$viewDef.GetAttribute("name")).Trim() }
            if (-not $name) { $name = "unnamed view" }
            $names.Add($name)
        }
    } catch {
        return ,@()
    }
    $bounded = Get-BoundedNames -Names $names.ToArray()
    return ,$bounded
}

function Get-AllSkippedSummaries {
    param($Result, [string[]]$ContentTypes)
    # Returns @{ contentType = @{ Imported = N; Skipped = N } } for the
    # per-content-type summaries that imported nothing while skipping
    # something.  A FINISHED import with imported=0/skipped=N left the
    # instance unchanged, so it must not be reported as a clean install.
    #
    # imported=0 AND skipped>0 is the whole test for the ADVISORY: a re-sync
    # that imports 1 and skips 1 is not an advisory and must stay quiet here.
    # This is a narrower test than the mid-stream WARN in
    # Write-ImportSummaryWarnings, deliberately: this line names the affected
    # objects and is the last thing the operator reads, so it must only fire
    # when the instance genuinely did not change.
    #
    # Hashtable return survives the pipeline intact (no unwrap).
    $flagged = @{}
    if ($null -eq $Result) { return $flagged }
    $summaries = Get-PropValue $Result "operationSummaries"
    if (-not $summaries) { return $flagged }
    foreach ($entry in @($summaries)) {
        if ($null -eq $entry) { continue }
        $ct = [string](Get-PropValue $entry "contentType")
        if (-not $ct) { $ct = "?" }
        if ($ContentTypes -and $ContentTypes.Count -gt 0 -and ($ContentTypes -notcontains $ct)) { continue }
        $imported = 0
        $skipped = 0
        try {
            $impRaw = Get-PropValue $entry "imported"
            if ($null -ne $impRaw) { $imported = [int]$impRaw }
            $skpRaw = Get-PropValue $entry "skipped"
            if ($null -ne $skpRaw) { $skipped = [int]$skpRaw }
        } catch {
            continue
        }
        if ($imported -eq 0 -and $skipped -gt 0) {
            $flagged[$ct] = @{ Imported = $imported; Skipped = $skipped }
        }
    }
    return $flagged
}

function Get-SmGhostStateSkipCount {
    param($Result)
    # Returns the number of skipped super metrics in the import result, or 0.
    # Non-zero means "retry the same zip once"; the verdict is then taken from
    # the retry's result.
    #
    # Ghost state: an SM row exists in the DB but never fully registered in the
    # internal SM catalog (typically a previous partial import).  The importer
    # then treats it as already-present and skips it, so GET /{id} works while
    # the list API and the assign endpoint do not see it -- an enable call
    # 404s.  A second import of the same zip re-registers it.  Bisected and
    # documented at knowledge/context/wire-formats/wire_formats.md, section
    # "SM ghost state".  Any skip, not only all of them: a five-SM bundle with
    # two in ghost state reports imported=3 skipped=2.
    #
    # SUPER_METRICS ONLY, and this is evidence, not caution.  #114 bisected the
    # identical imported=0/skipped>0 signature on the DASHBOARDS and
    # VIEW_DEFINITIONS paths and reproduced ONE cause: create-only mode
    # (force=false), where the skip is idempotent and a retry is a guaranteed
    # no-op that still costs a round trip plus a 30s import-busy backoff.
    #
    # READ THAT AS A CAUSE, NOT AS THE MEANING OF THE SIGNATURE.  force=false
    # was the only trigger #114 could reproduce, and this installer hard-codes
    # force=true (see Import-ContentZip).  Per
    # knowledge/context/api-surface/content_import_skip_semantics.md, a
    # force=true occurrence is "unexplained, not benign, and should be treated
    # as a new finding" -- three contexts were never tested (UI-locked
    # dashboards, non-admin importing another user's content, pak-supplied
    # solution content).  So the reason NOT to retry dashboards is not "we know
    # it is harmless"; it is that no evidence says a retry would help, and #114
    # showed it demonstrably does not for the one cause we understand.  If you
    # ever see this signature on a force=true dashboard import, investigate it
    # -- do not reach for this function.
    #
    # Do not widen the contentType test here, and do not call this from
    # Install-Dashboard.
    #
    # Mirrors install.py _sm_skipped_count exactly (a counter that is not a
    # whole number counts 0).  If one side changes, change both.
    if ($null -eq $Result) { return 0 }
    $totalSkipped = [long]0
    foreach ($entry in (Get-PropList $Result "operationSummaries")) {
        if ($null -eq $entry -or $entry -is [string] -or $entry -is [System.ValueType]) { continue }
        $ct = Get-PropValue $entry "contentType"
        if (-not ($ct -is [string] -and $ct -ceq "SUPER_METRICS")) { continue }
        $skp = ConvertTo-WholeCount (Get-PropValue $entry "skipped")
        if (-not ($skp -is [bool])) { $totalSkipped += [long]$skp }
    }
    return $totalSkipped
}

# ---------------------------------------------------------------------------
# Import result counters and widget-type floors (issue #199).  Parity with
# install.py _SHORTFALL_SEVERITY, _STRICT_IMPORT_SHAPES, _whole,
# _strict_import_shape, _import_count_findings, _import_shortfall_message,
# _import_uninterpretable_message, _record_import_shortfalls,
# _lost_import_lines, _parse_release_name, _dashboard_widget_pairs,
# _import_check and _preflight_widget_floors, which re-state the factory's
# vcfcf_dashboards.client and vcfcf_core.dashboards.widget_versions; this
# script ships standalone.  tests/test_import_shortfall_and_widget_floor.py
# and tests/test_install_import_honesty.py pin the texts.  If one side
# changes, change both.
# ---------------------------------------------------------------------------
# A DASHBOARDS shortfall is an error (exit 2); every other non-strict type's
# is a warning that changes no exit code.  The strict types (super metrics,
# views, reports) are judged by $script:ShortfallShapes alone.
$script:ShortfallSeverity = @{
    "DASHBOARDS" = "error"
}
$script:ShortfallStrictTypes = @("REPORT_DEFINITIONS", "SUPER_METRICS", "VIEW_DEFINITIONS")
# Every import-result shape a strict type is judged by, in one place; the
# first matching row decides.  The counters are the type's summaries summed,
# compared with the number of objects this installer put in the zip ("sent");
# the result's total is not used (for views it is the configuration.json
# "views" count, which this installer wrote as 1 until 2026-12-14).  Columns:
# content type ("*" any strict type), per-type state ("FINISHED" also matches
# an absent or empty state; "*" any), imported, skipped, failed ("sent"
# equal to the count sent, "0", ">sent", "*" any), verdict, tail ("license":
# the measured 8.18.7 expired-license signature; "neutral"; "" for none),
# evidence.  A newly measured healthy shape is one more row above the last.
# Same rows as install.py _STRICT_IMPORT_SHAPES.
$script:ShortfallShapes = @(
    ,@("*", "FINISHED", "sent", "0", "0", "ok", "",
        ("healthy: 9.0.2 and 9.1.1, first import, identical re-import, edited " +
         "re-import, one existing plus one new; SM deleted then re-imported " +
         "(investigations/2026-12-14-content-import-reimport-envelopes.md)"))
    ,@("SUPER_METRICS", "FINISHED", "0", "0", "0", "error", "license",
        ("8.18.7, every license expired: 1 and 16 sent, nothing counted " +
         "(investigations/2026-12-14-devel-8-18-import-shortfall-expired-license.md)"))
    ,@("VIEW_DEFINITIONS", "FAILED", "0", "sent", "0", "error", "license",
        "8.18.7, every license expired: 1 and 11 sent, all skipped (same note)")
    ,@("REPORT_DEFINITIONS", "FAILED", "0", "sent", "0", "error", "license",
        "8.18.7, every license expired: 1 sent, skipped (same note)")
    ,@("*", "FINISHED", ">sent", "0", "0", "unconfirmed", "",
        "unmeasured: more imported than sent, nothing skipped or failed")
    ,@("*", "*", "*", "*", "*", "error", "neutral",
        ("anything else: fewer imported than sent, a skip or a failure under " +
         "force=true, or a type state other than FINISHED; no healthy import or " +
         "re-import of it is measured"))
)
$script:ShortfallLicenseHint = ("On Aria Operations 8.18.7 the same signature came from an instance " +
    "whose license had expired (inferred, not proven); check its license " +
    "under Administration > Management > Licensing.")
$script:ShortfallNeutralTail = ("Check on the instance which objects exist, and report it with the " +
    "import envelope.")
$script:ShortfallPrefix = "IMPORT SHORTFALL: "
$script:UnconfirmedPrefix = "NOT CONFIRMED: "
$script:WidgetTypeFloors = @{ "Section" = @(9, 1, 1) }
$script:WidgetTypeRefuseBelow = @{ "Section" = @(9, 1, 0) }
$script:ImportLossSentence = ("the importer then aborts on that dashboard: a content import (sync, " +
    "bundle install) loses EVERY dashboard in the same import (measured with " +
    "one owner, which every factory import has), a pak install every " +
    "dashboard in the same content/dashboards directory, and the task still " +
    "reports FINISHED with nothing failed")
$script:VersionUnreadableNote = ("could not read the instance version (GET /api/versions/current), " +
    "so the widget-type floors were not checked before import; a " +
    "dashboard with a widget type this build cannot import loses every " +
    "dashboard in the import, which the import result check reports.")

function ConvertTo-WholeCount {
    param($Value)
    # Same rule as install.py _whole: an integer (not a boolean) >= 0 or a
    # string of ASCII digits is the count; $null is 0; anything else returns
    # $false ("not a count").  Never throws.
    if ($null -eq $Value) { return 0 }
    if ($Value -is [bool]) { return $false }
    if ($Value -is [int] -or $Value -is [long] -or $Value -is [int16] -or $Value -is [byte]) {
        if ([long]$Value -ge 0) { return [long]$Value }
        return $false
    }
    if ($Value -is [string] -and $Value -cmatch '^[0-9]+\z') {
        $parsed = [long]0
        if ([long]::TryParse($Value, [System.Globalization.NumberStyles]::None,
                [System.Globalization.CultureInfo]::InvariantCulture, [ref]$parsed)) { return $parsed }
    }
    return $false
}

function Get-EntryCounts {
    param($Entry)
    # @(total, imported, skipped, failed) as longs, or $null when one is not
    # a whole number.
    $counts = New-Object 'long[]' 4
    $i = 0
    foreach ($k in @("total", "imported", "skipped", "failed")) {
        $c = ConvertTo-WholeCount (Get-PropValue $Entry $k)
        if ($c -is [bool]) { return $null }
        $counts[$i] = [long]$c
        $i++
    }
    return ,$counts
}

function Get-StateKey {
    param($State)
    # install.py _state_key: an absent, empty or non-string state reads as FINISHED.
    if ($State -is [string] -and $State) { return $State }
    return "FINISHED"
}

function Test-ShapeCounter {
    param([string]$Pattern, [long]$Value, [long]$Sent)
    if ($Pattern -ceq "*") { return $true }
    if ($Pattern -ceq "sent") { return $Value -eq $Sent }
    if ($Pattern -ceq ">sent") { return $Value -gt $Sent }
    return $Value -eq [long]$Pattern
}

function Get-StrictImportShape {
    param([string]$ContentType, $State, [long[]]$Counts)
    # install.py _strict_import_shape: @(verdict, tail) from the first
    # $script:ShortfallShapes row that matches.  $Counts is @(sent, imported,
    # skipped, failed).
    $key = Get-StateKey $State
    foreach ($row in $script:ShortfallShapes) {
        if ($row[0] -cne "*" -and $row[0] -cne $ContentType) { continue }
        if ($row[1] -cne "*" -and $row[1] -cne $key) { continue }
        if ((Test-ShapeCounter $row[2] $Counts[1] $Counts[0]) -and
            (Test-ShapeCounter $row[3] $Counts[2] $Counts[0]) -and
            (Test-ShapeCounter $row[4] $Counts[3] $Counts[0])) {
            return ,@($row[5], $row[6])
        }
    }
    return ,@("error", "neutral")
}

function Get-TailText {
    param([string]$Tail, [bool]$LicenseHint)
    # install.py _tail_text: the license hint only for its measured signature,
    # and only when the instance could be 8.x.
    if ($Tail -ceq "license" -and $LicenseHint) { return " " + $script:ShortfallLicenseHint }
    return " " + $script:ShortfallNeutralTail
}

function Get-ImportShortfallMessage {
    param([string]$ContentType, [long[]]$Counts, $Tail = $null)
    $total = $Counts[0]; $imp = $Counts[1]; $skp = $Counts[2]; $fail = $Counts[3]
    $missing = $total - $imp - $skp - $fail
    $head = ("${ContentType}: the import accounted for $($total - $missing) of " +
        "$total (imported=$imp skipped=$skp failed=$fail); " +
        "$missing were neither imported, skipped nor failed, and the task " +
        "still reported FINISHED.")
    if ($null -ne $Tail) { return $head + $Tail }
    if ($ContentType -ceq "DASHBOARDS") {
        return $head + (" The likely cause is a widget type this instance's version " +
            "cannot import (for example Section, measured failing on 8.18.7 " +
            "and 9.0.2): one such dashboard makes the importer discard every " +
            "dashboard in the same import, and view-bridge.log shows " +
            "'restoreData failed to import Dashboards'. Check which dashboards " +
            "exist on the instance.")
    }
    return $head + (" What total counts for $ContentType has not been verified (no " +
        "healthy $ContentType import result with a total is recorded), so " +
        "this is a warning, not a failure. Check on the instance which " +
        "objects exist, and report it with the import envelope.")
}

function Get-ImportUninterpretableMessage {
    param([string]$ContentType)
    return ("${ContentType}: the import result carries a total but its counters " +
        "are not all whole numbers, so whether everything imported cannot be " +
        "told from it. Check on the instance which objects exist, and report " +
        "it with the import envelope.")
}

function Get-StateWord {
    param($State)
    # install.py _state_word: a plain word, else a placeholder.
    if ($State -is [string] -and $State -cmatch '^[A-Za-z_]{1,40}\z') { return $State }
    return "an unrecognised value"
}

function Get-ImportStateMessage {
    param([string]$ContentType, $State, $Entry, $Tail = $null)
    # install.py _import_state_message: a per-type state other than FINISHED
    # under a FINISHED task.
    $shown = ""
    if ($null -ne (Get-PropValue $Entry "total")) {
        $counts = Get-EntryCounts $Entry
        if ($null -ne $counts) {
            $shown = " (imported=$($counts[1]) skipped=$($counts[2]) failed=$($counts[3]) of total $($counts[0]))"
        }
    }
    $head = ("${ContentType}: the import result gives this content type the " +
        "state $(Get-StateWord $State), not FINISHED$shown, while the task " +
        "reported FINISHED.")
    if ($null -ne $Tail) { return $head + $Tail }
    if ($ContentType -ceq "DASHBOARDS") { return $head + " Check which dashboards exist on the instance." }
    return $head + " " + $script:ShortfallNeutralTail
}

function Get-ImportNotImportedMessage {
    param([string]$ContentType, [long]$Sent, $Counts, $Tail = $null)
    # install.py _import_not_imported_message.  $Counts is @(total, imported,
    # skipped, failed); total ($null when absent) is shown only when it
    # differs from $Sent.
    if ($null -eq $Tail) { $Tail = " " + $script:ShortfallNeutralTail }
    $note = ""
    if ($null -ne $Counts[0] -and [long]$Counts[0] -ne $Sent) { $note = "; the result's total says $($Counts[0])" }
    return ("${ContentType}: the import imported $($Counts[1]) of the $Sent sent " +
        "(skipped=$($Counts[2]) failed=$($Counts[3])$note), and the task still " +
        "reported FINISHED. Under force=true, which this import sent, no " +
        "measured healthy import or re-import left an object of this type " +
        "skipped, failed or not imported." + $Tail)
}

function Get-StrictCounts {
    param([object[]]$Entries)
    # install.py _strict_counts: @(stateEntry, total, imported, skipped,
    # failed) summed over one strict type's summaries; stateEntry is the first
    # whose state is not FINISHED (else the first).  $null when a counter is
    # not a whole number; total is $null when a summary has none.
    $stateEntry = $Entries[0]
    foreach ($e in $Entries) {
        if ((Get-StateKey (Get-PropValue $e "state")) -cne "FINISHED") { $stateEntry = $e; break }
    }
    $sums = New-Object 'long[]' 4
    $hasTotal = $true
    foreach ($e in $Entries) {
        $c = Get-EntryCounts $e
        if ($null -eq $c) { return $null }
        if ($null -eq (Get-PropValue $e "total")) { $hasTotal = $false }
        for ($i = 0; $i -lt 4; $i++) { $sums[$i] += $c[$i] }
    }
    $total = if ($hasTotal) { $sums[0] } else { $null }
    return ,@($stateEntry, $total, $sums[1], $sums[2], $sums[3])
}

function Get-StrictImportVerdict {
    param([string]$ContentType, [object[]]$Entries, [long]$Sent, [bool]$LicenseHint = $true)
    # install.py _strict_import_verdict: @(verdict, message) for a strict
    # type's summaries (non-empty) and the count this installer sent: "ok"
    # (empty message), "error", "unconfirmed" or "unreadable" (a counter that
    # is not a whole number).  The one rule: $script:ShortfallShapes.
    $ct = $ContentType
    $agg = Get-StrictCounts -Entries $Entries
    if ($null -eq $agg) {
        foreach ($e in $Entries) {
            $st = Get-PropValue $e "state"
            if ((Get-StateKey $st) -cne "FINISHED") {
                return ,@("error", (Get-ImportStateMessage -ContentType $ct -State $st -Entry @{} `
                    -Tail (" " + $script:ShortfallNeutralTail)))
            }
        }
        return ,@("unreadable", (Get-ImportUninterpretableMessage -ContentType $ct))
    }
    $stateEntry = $agg[0]
    $state = Get-PropValue $stateEntry "state"
    $counts = New-Object 'long[]' 4
    $counts[0] = $Sent; $counts[1] = $agg[2]; $counts[2] = $agg[3]; $counts[3] = $agg[4]
    $shape = Get-StrictImportShape -ContentType $ct -State $state -Counts $counts
    if ($shape[0] -ceq "ok") { return ,@("ok", "") }
    if ($shape[0] -ceq "unconfirmed") {
        return ,@("unconfirmed", ("${ct}: not confirmed imported: the import result says " +
            "imported=$($agg[2]) for the $Sent sent, none skipped or failed; more " +
            "imported than sent is not a measured shape. Check on the instance " +
            "which of them exist."))
    }
    $text = Get-TailText -Tail $shape[1] -LicenseHint $LicenseHint
    if ((Get-StateKey $state) -cne "FINISHED") {
        return ,@("error", (Get-ImportStateMessage -ContentType $ct -State $state -Entry $stateEntry -Tail $text))
    }
    return ,@("error", (Get-ImportNotImportedMessage -ContentType $ct -Sent $Sent `
        -Counts @($agg[1], $agg[2], $agg[3], $agg[4]) -Tail $text))
}

function Get-ImportCountFindings {
    param($Result, [string[]]$ContentTypes = @(), [bool]$LicenseHint = $true, $Sent = $null)
    # @( @(severity, contentType, message), ... ) for a FINISHED import result,
    # sorted by content type (ordinal); install.py _import_count_findings.
    # Strict types by Get-StrictImportVerdict against $Sent[type] (without
    # one, the summed total stands in, and a type with no total and state
    # FINISHED is not judged); for the others a per-type state other than
    # FINISHED is an error, and counters short of total are a lost batch
    # (DASHBOARDS: an unknown widget type on 8.18.7 and 9.0.2) or a warning.
    # A FAILED task reports its own failure.  Never throws.
    $found = @{}
    if ($null -eq $Result) { return ,@() }
    if ([string](Get-PropValue $Result "state") -cne "FINISHED") { return ,@() }
    $strict = @{}
    $strictOrder = [System.Collections.Generic.List[string]]::new()
    foreach ($entry in (Get-PropList $Result "operationSummaries")) {
        if ($null -eq $entry -or $entry -is [string] -or $entry -is [System.ValueType]) { continue }
        $ctRaw = Get-PropValue $entry "contentType"
        $ct = if ($ctRaw -is [string] -and $ctRaw) { $ctRaw } else { "?" }
        if ($ContentTypes -and $ContentTypes.Count -gt 0 -and ($ContentTypes -notcontains $ct)) { continue }
        if ($script:ShortfallStrictTypes -ccontains $ct) {
            if (-not $strict.ContainsKey($ct)) {
                $strict[$ct] = [System.Collections.Generic.List[object]]::new()
                $strictOrder.Add($ct)
            }
            $strict[$ct].Add($entry)
            continue
        }
        $stateRaw = Get-PropValue $entry "state"
        if ($stateRaw -is [string] -and $stateRaw -and $stateRaw -cne "FINISHED") {
            $found[$ct] = @("error", $ct, (Get-ImportStateMessage -ContentType $ct -State $stateRaw -Entry $entry))
            continue
        }
        if ($null -eq (Get-PropValue $entry "total")) { continue }
        $counts = Get-EntryCounts $entry
        if ($null -eq $counts) {
            $found[$ct] = @("warning", $ct, (Get-ImportUninterpretableMessage -ContentType $ct))
            continue
        }
        if (($counts[1] + $counts[2] + $counts[3]) -lt $counts[0]) {
            $sev = "warning"
            if ($script:ShortfallSeverity.ContainsKey($ct)) { $sev = $script:ShortfallSeverity[$ct] }
            $found[$ct] = @($sev, $ct, (Get-ImportShortfallMessage -ContentType $ct -Counts $counts))
        }
    }
    foreach ($ct in $strictOrder) {
        $entries = $strict[$ct].ToArray()
        $n = $null
        if ($Sent -is [System.Collections.IDictionary] -and $Sent.Contains($ct)) { $n = [long]$Sent[$ct] }
        if ($null -eq $n) {
            $agg = Get-StrictCounts -Entries $entries
            if ($null -eq $agg) { $n = [long]0 }
            elseif ($null -eq $agg[1]) {
                if ((Get-StateKey (Get-PropValue $agg[0] "state")) -ceq "FINISHED") { continue }
                $n = [long]$agg[2]
            } else { $n = [long]$agg[1] }
        }
        $v = Get-StrictImportVerdict -ContentType $ct -Entries $entries -Sent $n -LicenseHint $LicenseHint
        if ($v[0] -ceq "error") { $found[$ct] = @("error", $ct, $v[1]) }
        elseif ($v[0] -ceq "unreadable") { $found[$ct] = @("warning", $ct, $v[1]) }
    }
    [string[]]$keys = @($found.Keys)
    [Array]::Sort($keys, [System.StringComparer]::Ordinal)
    $out = [System.Collections.Generic.List[object]]::new()
    foreach ($k in $keys) { $out.Add($found[$k]) }
    return ,$out.ToArray()
}

function Get-CtxLicenseHint {
    param($Ctx)
    # False only when the license preflight found the instance is not 8.x.
    if ($Ctx -is [System.Collections.IDictionary] -and $Ctx.Contains("LicenseHint") -and
        $null -ne $Ctx["LicenseHint"]) { return [bool]$Ctx["LicenseHint"] }
    return $true
}

function Add-ImportShortfalls {
    param($Ctx, $Result, $Sent = $null)
    # Print every finding.  Errors print as ERROR and go to $Ctx.Warnings
    # (exit 2); warnings print as WARN and change nothing.  $Sent is
    # @{ contentType = objects this installer put in the zip } for the strict
    # types.  Returns the content types with an error.
    $errors = [System.Collections.Generic.List[string]]::new()
    foreach ($f in (Get-ImportCountFindings -Result $Result -LicenseHint (Get-CtxLicenseHint $Ctx) -Sent $Sent)) {
        if ($f[0] -ceq "error") {
            Write-Host "  ERROR  $($script:ShortfallPrefix)$($f[2])"
            $Ctx.Warnings.Add($script:ShortfallPrefix + $f[2])
            $errors.Add($f[1])
        } else {
            Write-Warn ($script:ShortfallPrefix + $f[2])
        }
    }
    return ,$errors.ToArray()
}

function Get-ImportTypeVerdict {
    param($Result, [string]$ContentType, [long]$Sent, [bool]$LicenseHint = $true)
    # install.py _import_type_verdict: @{ Verdict; Imported; Message }.  "ok"
    # only when the result says so (strict types: $script:ShortfallShapes;
    # others: imported equals total; no total: imported equals the count
    # sent); "error" when the task did not finish or the findings have an
    # error for it; "unconfirmed" when the result does not say.  Never "ok"
    # from the count sent alone.  Never throws.
    $ct = $ContentType
    $state = if ($null -ne $Result) { Get-PropValue $Result "state" } else { $null }
    if ($null -eq $Result -or -not ($state -is [string] -and $state -ceq "FINISHED")) {
        return @{ Verdict = "error"; Imported = $null
            Message = "${ct}: the import task finished with the state $(Get-StateWord $state), not FINISHED." }
    }
    $check = " Check on the instance which of them exist."
    $entries = [System.Collections.Generic.List[object]]::new()
    foreach ($e in (Get-PropList $Result "operationSummaries")) {
        if ($null -eq $e -or $e -is [string] -or $e -is [System.ValueType] -or $e -is [System.Array]) { continue }
        $ectRaw = Get-PropValue $e "contentType"
        if ($ectRaw -is [string] -and $ectRaw -ceq $ct) { $entries.Add($e) }
    }
    if ($entries.Count -eq 0) {
        return @{ Verdict = "unconfirmed"; Imported = $null
            Message = ("${ct}: not confirmed imported: the import result has no $ct " +
                "summary, so it does not say whether the $Sent sent were imported." + $check) }
    }
    if ($script:ShortfallStrictTypes -ccontains $ct) {
        $v = Get-StrictImportVerdict -ContentType $ct -Entries $entries.ToArray() -Sent $Sent -LicenseHint $LicenseHint
        if ($v[0] -ceq "ok") { return @{ Verdict = "ok"; Imported = $Sent; Message = "" } }
        if ($v[0] -ceq "unreadable") {
            return @{ Verdict = "unconfirmed"; Imported = $null
                Message = ("${ct}: not confirmed imported: the import result's $ct " +
                    "counters are not all whole numbers." + $check) }
        }
        return @{ Verdict = $v[0]; Imported = $null; Message = $v[1] }
    }
    foreach ($f in (Get-ImportCountFindings -Result $Result -ContentTypes @($ct) -LicenseHint $LicenseHint)) {
        if ($f[0] -ceq "error") { return @{ Verdict = "error"; Imported = $null; Message = $f[2] } }
    }
    $sums = New-Object 'long[]' 4
    $hasTotal = $true
    foreach ($e in $entries) {
        $counts = Get-EntryCounts $e
        if ($null -eq $counts) {
            return @{ Verdict = "unconfirmed"; Imported = $null
                Message = ("${ct}: not confirmed imported: the import result's $ct " +
                    "counters are not all whole numbers." + $check) }
        }
        if ($null -eq (Get-PropValue $e "total")) { $hasTotal = $false }
        for ($i = 0; $i -lt 4; $i++) { $sums[$i] += $counts[$i] }
    }
    $total = $sums[0]; $imported = $sums[1]
    if (-not $hasTotal) {
        if ($imported -eq $Sent) { return @{ Verdict = "ok"; Imported = $imported; Message = "" } }
        return @{ Verdict = "unconfirmed"; Imported = $null
            Message = ("${ct}: not confirmed imported: the import result has no total " +
                "for $ct and says imported=$imported of the $Sent sent." + $check) }
    }
    if ($imported -eq $total -and -not ($total -eq 0 -and $Sent -gt 0)) {
        return @{ Verdict = "ok"; Imported = $imported; Message = "" }
    }
    return @{ Verdict = "unconfirmed"; Imported = $null
        Message = ("${ct}: not confirmed imported: the import result says " +
            "imported=$imported of total $total for the $Sent sent." + $check) }
}

function Add-ImportUnconfirmed {
    param($Ctx, [string]$Message)
    # install.py _record_unconfirmed: a WARN and a line in the attention list
    # (neither OK nor an error).  The verdict is carried on its own in
    # $Ctx.Unconfirmed, shared by every bundle of a run: the attention line
    # is re-worded on its way to the summary (Invoke-InstallBundle puts the
    # bundle name in front), so the summary must not read it back out.
    Write-Warn ($script:UnconfirmedPrefix + $Message)
    if ($null -ne $Ctx["Advisories"]) { $Ctx.Advisories.Add($script:UnconfirmedPrefix + $Message) }
    if ($null -ne $Ctx["Unconfirmed"]) { $Ctx.Unconfirmed.Add($Message) }
}

function Add-ImportVerdict {
    param($Ctx, $Verdict, [string]$OkText)
    # install.py _record_verdict: OK, an error (exit 2, like a shortfall), or
    # NOT CONFIRMED (attention list).  $OkText's {n} is the count imported.
    # Returns $true when it was OK.
    if ($Verdict.Verdict -ceq "ok") {
        Write-Ok ($OkText.Replace("{n}", [string]$Verdict.Imported))
        return $true
    }
    if ($Verdict.Verdict -ceq "error") {
        Write-Host "  ERROR  $($script:ShortfallPrefix)$($Verdict.Message)"
        $Ctx.Warnings.Add($script:ShortfallPrefix + $Verdict.Message)
        return $false
    }
    Add-ImportUnconfirmed -Ctx $Ctx -Message $Verdict.Message
    return $false
}

function Get-ViewsNotImportedMessage {
    param($NDashboards, [string[]]$ViewNames)
    # install.py _views_not_imported_message.
    $named = if ($ViewNames -and $ViewNames.Count -gt 0) { $ViewNames -join ", " } else { "view(s)" }
    return ("Imported $NDashboards dashboard(s), but the views shipped with " +
        "them were not imported: $named. Widgets that show those views " +
        "stay empty until the views exist.")
}

function Get-ViewDefCount {
    param([string]$ViewsXml)
    # install.py _count_view_defs: the VIEW_DEFINITIONS count sent.
    if (-not $ViewsXml) { return 0 }
    return ([regex]::Matches($ViewsXml, '<ViewDef[\s>/]')).Count
}

function Get-LostImportReason {
    param([string]$ContentType, [string]$Finding)
    # install.py _lost_import_reason: why a type was not imported, from what
    # was found.
    $m = [regex]::Match($Finding, 'the state ([A-Za-z_]{1,40}|an unrecognised value), not FINISHED')
    $word = if ($m.Success) { $m.Groups[1].Value } else { "an unrecognised value" }
    if ($Finding.StartsWith("the import accounted for ", [System.StringComparison]::Ordinal)) {
        if ($ContentType -ceq "DASHBOARDS") {
            return ("the import accounted for fewer dashboards than it carried, " +
                "most likely because one of them uses a widget type this VCF " +
                "Operations version cannot import")
        }
        return ("the import result accounted for fewer of them than it carried, " +
            "although the task reported FINISHED")
    }
    if ($Finding.StartsWith("the import imported ", [System.StringComparison]::Ordinal)) {
        return ("the import result shows fewer imported than it carried (the " +
            "rest skipped or failed), although the task reported FINISHED")
    }
    if ($Finding.StartsWith("the import result gives this content type the state ", [System.StringComparison]::Ordinal)) {
        return "the import result gives them the state $word, although the task reported FINISHED"
    }
    if ($Finding.StartsWith("the import task finished with the state ", [System.StringComparison]::Ordinal)) {
        return "the import task finished with the state $word"
    }
    return "the import result does not show them imported"
}

function Get-LostImportLines {
    param([string[]]$Lost)
    # The closing lines of a run with error-severity findings, as install.py
    # _lost_import_lines: one per content type, with what was found.
    $lines = [System.Collections.Generic.List[string]]::new()
    foreach ($w in $Lost) {
        $rest = $w.Substring($script:ShortfallPrefix.Length)
        $at = $rest.IndexOf(": ", [System.StringComparison]::Ordinal)
        if ($at -ge 0) { $ct = $rest.Substring(0, $at); $finding = $rest.Substring($at + 2) }
        else { $ct = $rest; $finding = "" }
        $why = ((Get-LostImportReason -ContentType $ct -Finding $finding) +
            " (see IMPORT SHORTFALL above). Waiting or refreshing will not bring them back.")
        $lines.Add("ERROR: $ct were not imported: $why")
    }
    if ($lines.Count -gt 0) { $lines.Insert(0, "") }
    return ,$lines.ToArray()
}

function ConvertTo-VersionTuple {
    param($Value)
    # "9.0.2.0" or @(9,0,2,0) -> @(9,0,2): trailing zeros dropped, as in
    # install.py _version_tuple.
    $parts = [System.Collections.Generic.List[int]]::new()
    if ($Value -is [System.Array]) {
        foreach ($v in $Value) { $parts.Add([int]$v) }
    } else {
        foreach ($v in ([string]$Value).Split(".")) { $parts.Add([int]$v) }
    }
    while ($parts.Count -gt 1 -and $parts[$parts.Count - 1] -eq 0) { $parts.RemoveAt($parts.Count - 1) }
    return ,$parts.ToArray()
}

function Compare-VersionTuple {
    param([int[]]$A, [int[]]$B)
    # -1 / 0 / 1, Python tuple ordering (a shorter prefix sorts first).
    $n = [Math]::Min($A.Count, $B.Count)
    for ($i = 0; $i -lt $n; $i++) {
        if ($A[$i] -lt $B[$i]) { return -1 }
        if ($A[$i] -gt $B[$i]) { return 1 }
    }
    if ($A.Count -lt $B.Count) { return -1 }
    if ($A.Count -gt $B.Count) { return 1 }
    return 0
}

function ConvertFrom-ReleaseName {
    param($ReleaseName)
    # The product version in a /api/versions/current releaseName: the first
    # dotted ASCII number after "Operations" and whitespace, ending at
    # whitespace or the end (install.py _RELEASE_NAME_VERSION_RE).  $null when
    # there is none.  Never throws.
    if (-not ($ReleaseName -is [string])) { return $null }
    $m = [regex]::Match($ReleaseName, 'Operations[ \t\r\n]+([0-9]+(?:\.[0-9]+)+)(?=[ \t\r\n]|\z)')
    if (-not $m.Success) { return $null }
    return ,(ConvertTo-VersionTuple $m.Groups[1].Value)
}

function Format-VersionTuple {
    param([int[]]$V)
    # At least three parts, as install.py _format_version.
    $parts = [System.Collections.Generic.List[int]]::new()
    foreach ($p in $V) { $parts.Add($p) }
    while ($parts.Count -lt 3) { $parts.Add(0) }
    return ($parts.ToArray() -join ".")
}

function Get-OpsVersion {
    # Product version of the instance, or $null when it cannot be read.
    try {
        $resp = Invoke-Api -Method GET -Path "/api/versions/current"
        if ((Get-StatusCode $resp) -ne 200) { return $null }
        $v = ConvertFrom-ReleaseName (Get-PropValue $resp "releaseName")
        if ($null -eq $v) { return $null }
        return ,$v
    } catch {
        return $null
    }
}

function Get-DashboardWidgetPairs {
    param([string]$DashJson)
    # @( @(name, @( @(widget id, type), ... )), ... ) from a rendered
    # dashboard.json.  Never throws (unreadable yields an empty array).
    $out = [System.Collections.Generic.List[object]]::new()
    try {
        $data = ConvertFrom-MatJson $DashJson
        if (-not (Test-MatMapping $data)) { return ,$out.ToArray() }
        foreach ($d in (Get-MatJsonArray $data "dashboards")) {
            if (-not (Test-MatMapping $d)) { continue }
            $widgets = [System.Collections.Generic.List[object]]::new()
            foreach ($w in (Get-MatJsonArray $d "widgets")) {
                if (-not (Test-MatMapping $w)) { continue }
                $wid = [string](Get-PropValue $w "id"); if (-not $wid) { $wid = "?" }
                $widgets.Add(@($wid, [string](Get-PropValue $w "type")))
            }
            $name = [string](Get-PropValue $d "name")
            if (-not $name) { $name = [string](Get-PropValue $d "id") }
            if (-not $name) { $name = "?" }
            $out.Add(@($name, $widgets.ToArray()))
        }
    } catch {
        return ,@()
    }
    return ,$out.ToArray()
}

function Get-ImportCheck {
    param([object[]]$Dashboards, $InstanceVersion)
    # Same rule and texts as install.py _import_check: @{ Refusal; Warning }.
    $have = ConvertTo-VersionTuple $InstanceVersion
    $refused = [System.Collections.Generic.List[string]]::new()
    $unverified = [System.Collections.Generic.List[string]]::new()
    $refusedTypes = @{}
    $unverifiedTypes = @{}
    foreach ($pair in $Dashboards) {
        $bad = [System.Collections.Generic.List[string]]::new()
        $unsure = [System.Collections.Generic.List[string]]::new()
        foreach ($w in $pair[1]) {
            $wtype = [string]$w[1]
            if (-not $script:WidgetTypeFloors.ContainsKey($wtype)) { continue }
            $floor = ConvertTo-VersionTuple $script:WidgetTypeFloors[$wtype]
            if ((Compare-VersionTuple $have $floor) -ge 0) { continue }
            $below = $null
            if ($script:WidgetTypeRefuseBelow.ContainsKey($wtype)) {
                $below = ConvertTo-VersionTuple $script:WidgetTypeRefuseBelow[$wtype]
            }
            if ($null -ne $below -and (Compare-VersionTuple $have $below) -lt 0) {
                $refusedTypes[$wtype] = @(,$below) + @(,$floor)
                $bad.Add("$($w[0]) ($wtype)")
            } else {
                $b = if ($null -ne $below) { $below } else { $floor }
                $unverifiedTypes[$wtype] = @(,$b) + @(,$floor)
                $unsure.Add("$($w[0]) ($wtype)")
            }
        }
        if ($bad.Count -gt 0) { $refused.Add("'$($pair[0])' (widget(s) $($bad -join ', '))") }
        if ($unsure.Count -gt 0) { $unverified.Add("'$($pair[0])' (widget(s) $($unsure -join ', '))") }
    }
    $haveS = Format-VersionTuple $have
    if ($refused.Count -gt 0) {
        [string[]]$types = @($refusedTypes.Keys)
        [Array]::Sort($types, [System.StringComparer]::Ordinal)
        $why = @($types | ForEach-Object {
            "$_ is measured not to import below $(Format-VersionTuple $refusedTypes[$_][0]) and " +
            "proven to import from $(Format-VersionTuple $refusedTypes[$_][1])" }) -join ", "
        $top = $null
        foreach ($t in $types) {
            $f = $refusedTypes[$t][1]
            if ($null -eq $top -or (Compare-VersionTuple $f $top) -gt 0) { $top = $f }
        }
        return @{ Warning = $null; Refusal = ("refused before import: this instance is VCF Operations ${haveS}; " +
            "$why. Dashboards carrying it: $($refused -join '; '). On this " +
            "build $($script:ImportLossSentence), so the import was not sent. Remove " +
            "those widgets or install on VCF Operations " +
            "$(Format-VersionTuple $top) or later (issue #199).") }
    }
    if ($unverified.Count -gt 0) {
        [string[]]$types = @($unverifiedTypes.Keys)
        [Array]::Sort($types, [System.StringComparer]::Ordinal)
        $why = @($types | ForEach-Object {
            "$_ is proven to import from $(Format-VersionTuple $unverifiedTypes[$_][1]) and measured " +
            "not to import below $(Format-VersionTuple $unverifiedTypes[$_][0])" }) -join ", "
        return @{ Refusal = $null; Warning = ("this instance is VCF Operations $haveS, which is unverified: " +
            "$why. Dashboards carrying it: $($unverified -join '; '). Importing " +
            "anyway; if this build cannot import it, $($script:ImportLossSentence), " +
            "and the import result check reports the loss (issue #199).") }
    }
    return @{ Refusal = $null; Warning = $null }
}

function Invoke-WidgetFloorPreflight {
    param([object[]]$Bundles)
    # Refuse the install, before anything is imported, when the instance's
    # version is measured not to import a widget type a selected bundle's
    # dashboards use.  An unmeasured or unreadable version is a WARN: the
    # import goes ahead and the shortfall check reports a loss.
    $pairs = [System.Collections.Generic.List[object]]::new()
    foreach ($b in $Bundles) {
        $content = Get-PropValue (Get-PropValue $b "Manifest") "content"
        $entry = Get-PropValue $content "dashboards"
        $file = Get-PropValue $entry "file"
        if (-not $file) { continue }
        $path = Join-Path (Get-PropValue $b "Dir") $file
        if (-not (Test-Path -LiteralPath $path)) { continue }
        foreach ($pair in (Get-DashboardWidgetPairs -DashJson (Load-RawTextFile $path))) { $pairs.Add($pair) }
    }
    $any = $false
    foreach ($pair in $pairs) {
        foreach ($w in $pair[1]) { if ($script:WidgetTypeFloors.ContainsKey([string]$w[1])) { $any = $true } }
    }
    if (-not $any) { return }
    $version = Get-OpsVersion
    if ($null -eq $version) {
        Write-Warn $script:VersionUnreadableNote
        return
    }
    $check = Get-ImportCheck -Dashboards $pairs.ToArray() -InstanceVersion $version
    if ($check.Refusal) { Write-Fail $check.Refusal }
    if ($check.Warning) { Write-Warn $check.Warning }
}

# ---------------------------------------------------------------------------
# Report feature floors (issue #369)
#
# An element the report renderer emits only when the YAML sets it, and that an
# older product's report schema refuses: CoverPage <FontColor> is refused on an
# older build (the template is silently not created).  The bundle's XML is
# rendered with no target, so the installer applies the rule live sync
# applies, by the instance's version: a report whose feature_fallback says
# omit ships without the element below the floor (or when the version cannot
# be read), saying so; a report without it is refused, before anything is
# imported, on a build measured to refuse it, and warned on and imported on
# an unmeasured one.  The floor data (floor build, refused builds, element)
# comes from bundle.json, which the builder writes from the factory's one
# measured table, so no version number is restated here.  Same rule and
# texts as install.py's _report_feature_plan, re-stated because this script
# ships standalone; tests/test_install_report_feature_floors.py pins them
# together.  If one side changes, change both.
# ---------------------------------------------------------------------------
$script:FeatureOmittedPrefix = "FEATURE OMITTED: "

function Get-RfFloorSentence {
    param($Info)
    # install.py _rf_floor_sentence.
    # foreach, never a pipe: Get-PropList returns its array as ONE pipeline
    # object, so "Get-PropList ... | ForEach-Object" would see the whole list.
    $parts = [System.Collections.Generic.List[string]]::new()
    foreach ($r in (Get-PropList $Info "refused")) { $parts.Add((Format-VersionTuple (ConvertTo-VersionTuple ([string]$r)))) }
    $refused = $parts.ToArray() -join ", "
    $s = "$(Format-VersionTuple (ConvertTo-VersionTuple ([string](Get-PropValue $Info 'floor')))), " +
        "the first VCF Operations build proven to import it"
    if ($refused) { $s += " (refused on $refused)" }
    return $s
}

function Test-RfRefusedOn {
    param($Info, [int[]]$Version)
    # install.py _rf_refused_on: at or below the highest refused build, first
    # three components.
    $refused = Get-PropList $Info "refused"
    if ($refused.Count -eq 0) { return $false }
    $t = Get-RfFirstThree (ConvertTo-VersionTuple $Version)
    $top = $null
    foreach ($r in $refused) {
        $rt = Get-RfFirstThree (ConvertTo-VersionTuple ([string]$r))
        if ($null -eq $top -or (Compare-VersionTuple $rt $top) -gt 0) { $top = $rt }
    }
    return ((Compare-VersionTuple $t $top) -le 0)
}

function Get-RfFirstThree {
    param([int[]]$V)
    # The first three components, zero-padded (8.18.7.24000 -> 8.18.7).
    $out = [System.Collections.Generic.List[int]]::new()
    foreach ($p in $V) { $out.Add($p) }
    while ($out.Count -lt 3) { $out.Add(0) }
    return ,([int[]]$out.GetRange(0, 3).ToArray())
}

function Remove-RfElement {
    param([string]$Xml, [string]$ReportId, [string]$WirePath)
    # install.py _rf_strip: @{ Xml; Count }.  Removes every WirePath element
    # from the ReportDef with that id, and a parent the removal left empty.
    $parts = @(([string]$WirePath).Split("/") | Where-Object { $_ })
    if ($parts.Count -eq 0 -or -not $ReportId) { return @{ Xml = $Xml; Count = 0 } }
    $opts = [System.Text.RegularExpressions.RegexOptions]::Singleline
    $m = [regex]::Match($Xml, '<ReportDef id="' + [regex]::Escape($ReportId) + '"[^>]*>.*?</ReportDef>', $opts)
    if (-not $m.Success) { return @{ Xml = $Xml; Count = 0 } }
    $elem = [regex]::Escape($parts[$parts.Count - 1])
    $pattern = "<$elem(?:\s[^>]*)?(?:/>|>.*?</$elem>)"
    $n = [regex]::Matches($m.Value, $pattern, $opts).Count
    $span = [regex]::Replace($m.Value, $pattern, "", $opts)
    if ($n -gt 0 -and $parts.Count -gt 1) {
        $parent = [regex]::Escape($parts[$parts.Count - 2])
        $span = [regex]::Replace($span, "<$parent(?:\s[^>]*)?>\s*</$parent>", "")
    }
    return @{ Xml = ($Xml.Substring(0, $m.Index) + $span + $Xml.Substring($m.Index + $m.Length)); Count = $n }
}

function Get-ReportFeaturePlan {
    param($Entry, [string]$ReportsXml, $Version)
    # install.py _report_feature_plan: @{ Xml; Notes; Refusal; Warning }.
    $notes = [System.Collections.Generic.List[string]]::new()
    $floors = Get-PropValue $Entry "feature_floors"
    $items = [System.Collections.Generic.List[object]]::new()
    foreach ($it in (Get-PropList $Entry "items")) { if ($null -ne $it) { $items.Add($it) } }
    $any = $false
    foreach ($it in $items) { if ($null -ne (Get-PropValue $it "features")) { $any = $true } }
    if (-not $any) { return @{ Xml = $ReportsXml; Notes = $notes.ToArray(); Refusal = $null; Warning = $null } }
    $haveVersion = $null -ne $Version
    if ($haveVersion) { $Version = ConvertTo-VersionTuple $Version }
    $kept = [System.Collections.Generic.List[object]]::new()
    foreach ($item in $items) {
        $name = [string](Get-PropValue $item "name")
        if (-not $name) { $name = [string](Get-PropValue $item "uuid") }
        if (-not $name) { $name = "?" }
        $feats = Get-PropValue $item "features"
        if ($null -eq $feats) { continue }
        [string[]]$featNames = @($feats.PSObject.Properties | ForEach-Object { $_.Name })
        if ($feats -is [System.Collections.IDictionary]) { [string[]]$featNames = @($feats.Keys) }
        [Array]::Sort($featNames, [System.StringComparer]::Ordinal)
        $itemKept = [System.Collections.Generic.List[object]]::new()
        foreach ($feature in $featNames) {
            $info = Get-PropValue $feats $feature
            $sections = [System.Collections.Generic.List[int]]::new()
            foreach ($i in (Get-PropList $info "sections")) { $sections.Add([int]$i) }
            $floor = Get-PropValue $floors $feature
            $reason = $null
            if ((Get-PropValue $info "fallback") -eq "omit" -and $null -ne $floor) {
                if (-not $haveVersion) {
                    $reason = ("the target version could not be read, and $feature needs " +
                        "VCF Operations $(Get-RfFloorSentence $floor)")
                } elseif ((Compare-VersionTuple $Version (ConvertTo-VersionTuple ([string](Get-PropValue $floor 'floor')))) -lt 0) {
                    $reason = ("the target is VCF Operations $(Format-VersionTuple $Version), below " +
                        "$(Get-RfFloorSentence $floor)")
                }
            }
            if ($null -ne $reason) {
                $strip = Remove-RfElement -Xml $ReportsXml -ReportId ([string](Get-PropValue $item "uuid")) `
                    -WirePath ([string](Get-PropValue $floor "wire_path"))
                if ($strip.Count -gt 0 -and $strip.Count -eq $sections.Count) {
                    $ReportsXml = $strip.Xml
                    $notes.Add("$($script:FeatureOmittedPrefix)report $(Format-PyRepr $name): $feature " +
                        "($(Get-PropValue $floor 'wire'), $($sections.Count) section(s)) left out " +
                        "(feature_fallback: ${feature}: omit): $reason.")
                    continue
                }
                # The element was not where bundle.json says: keep the XML as
                # it is and let the check below judge what ships.
            }
            foreach ($i in $sections) { $itemKept.Add([pscustomobject]@{ I = $i; F = $feature }) }
        }
        # Objects, not 2-element arrays: a pipeline unrolls a lone array.
        foreach ($k in @($itemKept | Sort-Object -CaseSensitive -Property I, F)) {
            $kept.Add(@($name, $k.I, $k.F))
        }
    }
    if ($kept.Count -eq 0) { return @{ Xml = $ReportsXml; Notes = $notes.ToArray(); Refusal = $null; Warning = $null } }
    if (-not $haveVersion) {
        $set = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
        foreach ($k in $kept) { $null = $set.Add([string]$k[0]) }
        [string[]]$names = @($set)
        [Array]::Sort($names, [System.StringComparer]::Ordinal)
        $quoted = @($names | ForEach-Object { Format-PyRepr $_ }) -join ", "
        return @{ Xml = $ReportsXml; Notes = $notes.ToArray(); Refusal = $null; Warning = (
            "could not read the instance version (GET /api/versions/current), so the report " +
            "feature floors were not checked: $quoted carry a " +
            "feature an older build refuses; a refused report template is dropped from the " +
            "import, which the import result check reports.") }
    }
    $refused = [System.Collections.Generic.List[object]]::new()
    $unmeasured = [System.Collections.Generic.List[object]]::new()
    foreach ($k in $kept) {
        $f = [string]$k[2]
        $floor = Get-PropValue $floors $f
        if ($null -eq $floor) { continue }
        if ((Compare-VersionTuple $Version (ConvertTo-VersionTuple ([string](Get-PropValue $floor 'floor')))) -ge 0) { continue }
        $where = "report $(Format-PyRepr ([string]$k[0])) sections[$($k[1])] $f ($(Get-PropValue $floor 'wire'))"
        if (Test-RfRefusedOn -Info $floor -Version $Version) { $refused.Add(@($where, $f)) } else { $unmeasured.Add(@($where, $f)) }
    }
    $have = Format-VersionTuple $Version
    if ($refused.Count -gt 0) {
        $set = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
        foreach ($r in $refused) { $null = $set.Add([string]$r[1]) }
        [string[]]$feats = @($set)
        [Array]::Sort($feats, [System.StringComparer]::Ordinal)
        $top = $null
        foreach ($f in $feats) {
            $ft = ConvertTo-VersionTuple ([string](Get-PropValue (Get-PropValue $floors $f) 'floor'))
            if ($null -eq $top -or (Compare-VersionTuple $ft $top) -gt 0) { $top = $ft }
        }
        $floorText = @($feats | ForEach-Object { "$_ $(Get-RfFloorSentence (Get-PropValue $floors $_))" }) -join "; "
        return @{ Xml = $ReportsXml; Notes = $notes.ToArray(); Warning = $null; Refusal = (
            "this instance is VCF Operations $have, which refuses " +
            (@($refused | ForEach-Object { $_[0] }) -join "; ") +
            ": floor $floorText. " +
            "A pak install loses each such template; a content import sends every report in " +
            "one content.xml, which the schema check may refuse whole (unmeasured). Nothing " +
            "was imported. Install on VCF Operations $(Format-VersionTuple $top) or later, or ask " +
            "the bundle's author for a build whose report sets feature_fallback: " +
            "{$($feats[0]): omit} (issue #369).") }
    }
    if ($unmeasured.Count -gt 0) {
        return @{ Xml = $ReportsXml; Notes = $notes.ToArray(); Refusal = $null; Warning = (
            "this instance is VCF Operations $have, below the floor of " +
            (@($unmeasured | ForEach-Object { $_[0] }) -join "; ") +
            "; whether this build imports it is unmeasured. Importing anyway; if it does " +
            "not, the import result check reports the loss.") }
    }
    return @{ Xml = $ReportsXml; Notes = $notes.ToArray(); Refusal = $null; Warning = $null }
}

function Test-ReportsHaveFeatures {
    param($Entry)
    foreach ($it in (Get-PropList $Entry "items")) {
        if ($null -ne $it -and $null -ne (Get-PropValue $it "features")) { return $true }
    }
    return $false
}

function Invoke-ReportFeaturePreflight {
    param([object[]]$Bundles)
    # install.py _preflight_report_features: before anything is imported,
    # refuse when a selected bundle's report keeps a feature this instance's
    # version is measured to refuse (issue #369), and warn on an unmeasured
    # or unreadable version.  Returns @{ Read; Version }: Read is $false when
    # no report sets a floored feature (no version request is made).
    $plans = [System.Collections.Generic.List[object]]::new()
    foreach ($b in $Bundles) {
        $content = Get-PropValue (Get-PropValue $b "Manifest") "content"
        $entry = Get-PropValue $content "reports"
        $file = Get-PropValue $entry "file"
        if (-not $file -or -not (Test-ReportsHaveFeatures $entry)) { continue }
        $path = Join-Path (Get-PropValue $b "Dir") $file
        if (-not (Test-Path -LiteralPath $path)) { continue }
        $plans.Add(@($entry, (Load-RawTextFile $path)))
    }
    if ($plans.Count -eq 0) { return @{ Read = $false; Version = $null } }
    $version = Get-OpsVersion
    $warnings = [System.Collections.Generic.List[string]]::new()
    foreach ($p in $plans) {
        $plan = Get-ReportFeaturePlan -Entry $p[0] -ReportsXml ([string]$p[1]) -Version $version
        if ($plan.Refusal) { Write-Fail ("refused before import: " + $plan.Refusal) }
        if ($plan.Warning -and -not $warnings.Contains($plan.Warning)) { $warnings.Add($plan.Warning) }
    }
    foreach ($w in $warnings) { Write-Warn $w }
    return @{ Read = $true; Version = $version }
}

# ---------------------------------------------------------------------------
# Expired-license preflight (8.x).  install.py _expired_license_check,
# _http_date_ms, _format_epoch_ms, _license_refusal_message,
# _license_override_message and _preflight_license, which re-state the
# factory's vcfcf_dashboards.client; this script ships standalone.  Measured
# on Aria Operations 8.18.7 (2026-12-14): after its only license expired, the
# instance dropped every super metric, view and report definition from a
# content import while the task reported FINISHED (the license as the cause
# is inferred, not proven).  Only a clear "every license expired" refuses,
# and -IgnoreExpiredLicense turns that into a warning; a 404 (9.0.2 and
# 9.1.1, measured) also means no 8.18.7 hint on any import message; any
# other answer skips the check.
# ---------------------------------------------------------------------------
$script:LicenseMaxEpochMs = [long]253402300799999
$script:LicenseOverrideFlag = "-IgnoreExpiredLicense"
$script:LicenseGatedKeys = @(
    @("supermetrics", "super metrics"),
    @("views", "views"),
    @("reports", "report definitions"))

function Get-RawMember {
    param($Object, [string]$Name)
    # A member read that keeps an array an array (Get-PropValue's return
    # unrolls a one-element array); $null when absent.
    if ($null -eq $Object) { return $null }
    if ($Object -is [System.Collections.IDictionary]) {
        if ($Object.Contains($Name)) { return ,$Object[$Name] }
        return $null
    }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return $null }
    return ,$prop.Value
}

function Test-JsonObject {
    param($Value)
    # A parsed JSON object (not null, a string, a number, a boolean or an array).
    return -not ($null -eq $Value -or $Value -is [string] -or $Value -is [System.ValueType] -or
        $Value -is [System.Array])
}

function Test-ExpiredLicense {
    param($Status, $Body, $NowMs)
    # install.py _expired_license_check: @{ Count; Latest } when every license
    # has expired, else $null.  An entry with no status text needs the
    # server's time ($NowMs, from the response Date header); with $null it is
    # unclear and the check is skipped.  Never reads the license key.
    if ($Status -ne 200 -or -not (Test-JsonObject $Body)) { return $null }
    $lic = Get-RawMember $Body "solutionLicenses"
    if ($lic -isnot [System.Array] -or $lic.Count -eq 0) { return $null }
    $latest = $null
    foreach ($entry in $lic) {
        if (-not (Test-JsonObject $entry)) { return $null }
        $statuses = Get-RawMember $entry "statuses"
        $texts = @()
        if ($statuses -is [System.Array]) { $texts = @($statuses | Where-Object { $_ -is [string] }) }
        $date = Get-PropValue $entry "expirationDate"
        $dateOk = (($date -is [int] -or $date -is [long]) -and [long]$date -gt 0 -and
            [long]$date -lt $script:LicenseMaxEpochMs)
        if ($texts.Count -gt 0) {
            $expired = $false
            foreach ($t in $texts) { if ($t.ToLowerInvariant().Contains("expired")) { $expired = $true } }
        } else {
            $expired = $dateOk -and $null -ne $NowMs -and [long]$date -lt [long]$NowMs
        }
        if (-not $expired) { return $null }
        if ($dateOk -and ($null -eq $latest -or [long]$date -gt $latest)) { $latest = [long]$date }
    }
    return @{ Count = $lic.Count; Latest = $latest }
}

function ConvertFrom-HttpDate {
    param($Value)
    # install.py _http_date_ms: epoch ms from an HTTP Date header (RFC 1123,
    # GMT), or $null.  The client clock is never used in its place.
    if (-not ($Value -is [string]) -or -not $Value.Trim()) { return $null }
    $parsed = [DateTime]::MinValue
    $styles = [System.Globalization.DateTimeStyles]::AdjustToUniversal -bor
        [System.Globalization.DateTimeStyles]::AssumeUniversal
    if (-not [DateTime]::TryParseExact($Value.Trim(), "r",
            [System.Globalization.CultureInfo]::InvariantCulture, $styles, [ref]$parsed)) {
        return $null
    }
    $epoch = New-Object DateTime 1970, 1, 1, 0, 0, 0, ([DateTimeKind]::Utc)
    return [long][Math]::Floor(($parsed - $epoch).TotalMilliseconds)
}

function Format-EpochMs {
    param($Ms)
    # install.py _format_epoch_ms.
    if ($null -eq $Ms) { return "an unknown date" }
    # Epoch arithmetic, not DateTimeOffset.FromUnixTimeMilliseconds: that is
    # .NET 4.6+, and Windows PowerShell 5.1 can run on 4.5.
    # A value outside DateTime's range (years 1 to 9999, the same as Python's
    # datetime), or one a long cannot hold, is an unknown date there and
    # here; install.py adds a timedelta to the epoch for the same reason
    # (fromtimestamp raises OSError on Windows for a negative value).
    $epoch = New-Object DateTime 1970, 1, 1, 0, 0, 0, ([DateTimeKind]::Utc)
    try {
        $stamp = $epoch.AddMilliseconds([double][long]$Ms)
    } catch {
        return "an unknown date"
    }
    return $stamp.ToString(
        "yyyy-MM-dd HH:mm 'UTC'", [System.Globalization.CultureInfo]::InvariantCulture)
}

function Get-LicenseRefusalMessage {
    param([int]$Count, $LatestMs, [string]$Kinds, [string]$Again, [string]$Override)
    # install.py _license_refusal_message.
    return ("refused before import: every license on this instance has expired " +
        "($Count license(s), the latest expired on $(Format-EpochMs $LatestMs); " +
        "GET /api/deployment/licenses). After its license expired, an Aria " +
        "Operations 8.18.7 instance silently dropped super metrics, views and " +
        "report definitions from content imports while reporting them " +
        "finished; the license as the cause is inferred, not proven. Nothing " +
        "was imported ($Kinds). Apply a valid license (Administration > " +
        "Management > Licensing), then $Again. To import anyway and let the " +
        "import result decide, $Override.")
}

function Get-LicenseOverrideMessage {
    param([int]$Count, $LatestMs, [string]$Kinds, [string]$Override)
    # install.py _license_override_message.
    return ("every license on this instance has expired ($Count license(s), the " +
        "latest expired on $(Format-EpochMs $LatestMs); GET " +
        "/api/deployment/licenses). On Aria Operations 8.18.7 that went with " +
        "super metrics, views and report definitions silently dropped from " +
        "imports (inferred, not proven). Going ahead because $Override is " +
        "set: $Kinds are imported and the import result decides.")
}

function Invoke-LicenseRequest {
    # GET /api/deployment/licenses: @{ Status; Body; Date }.  Invoke-WebRequest,
    # not Invoke-Api, because the refusal needs the server's Date header.  A
    # non-2xx answer throws on both editions; its status is read from the
    # exception and its body is not needed.
    $params = @{
        Method          = "GET"
        Uri             = "$script:BaseUrl/api/deployment/licenses"
        Headers         = @{ "Accept" = "application/json"
                             "Authorization" = "vRealizeOpsToken $script:Token" }
        UseBasicParsing = $true
    }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
        $params["SkipCertificateCheck"] = $true
    }
    try {
        $r = Invoke-WebRequest @params
    } catch {
        $code = $null
        try { $code = [int]$_.Exception.Response.StatusCode } catch { }
        return @{ Status = $code; Body = $null; Date = $null }
    }
    $date = $r.Headers["Date"]
    if ($date -is [System.Array]) { $date = if ($date.Count -gt 0) { [string]$date[0] } else { $null } }
    # One assignment, then the value: a top-level JSON array must not reach
    # @() whole (Windows PowerShell 5.1 emits it as one object).
    $body = ConvertFrom-Json -InputObject ([string]$r.Content)
    return @{ Status = [int]$r.StatusCode; Body = $body; Date = $date }
}

function Invoke-LicensePreflight {
    param([object[]]$Bundles, [bool]$Ignore = $false)
    # install.py _preflight_license: before anything is imported, refuse the
    # run (exit 1) when a selected bundle carries super metrics, views or
    # reports and every license on the instance has expired.  The whole run,
    # not those types alone: the views ship in the dashboards' own import, and
    # dashboards without their views install broken.  With $Ignore
    # (-IgnoreExpiredLicense) the refusal is a WARN and an attention line
    # instead, and the import result decides.  Any request failure or unclear
    # answer skips the check.  A 401 re-authenticates once (as install.py's
    # client does); a failed re-authentication stops the run.
    #
    # Returns @{ LicenseHint; Note }: LicenseHint is $false only when the
    # endpoint answered 404, as 9.0.2 and 9.1.1 do (measured); Note is the
    # attention line or $null.
    $none = @{ LicenseHint = $true; Note = $null }
    $kinds = [System.Collections.Generic.List[string]]::new()
    foreach ($pair in $script:LicenseGatedKeys) {
        foreach ($b in $Bundles) {
            # Test-BundleHasKey's test, read StrictMode-safe (a bundle may
            # carry no manifest content at all).
            $content = Get-PropValue (Get-PropValue $b "Manifest") "content"
            $file = Get-PropValue (Get-PropValue $content $pair[0]) "file"
            if ($file -and (Test-Path -LiteralPath (Join-Path (Get-PropValue $b "Dir") $file))) {
                $kinds.Add($pair[1]); break
            }
        }
    }
    if ($kinds.Count -eq 0) { return $none }
    $found = $null
    try { $r = Invoke-LicenseRequest } catch { return $none }
    if ($r.Status -eq 401) {
        # Outside any try: Write-Fail under ErrorActionPreference Stop throws
        # before it exits, and a catch here would swallow the failed login.
        Authenticate
        try { $r = Invoke-LicenseRequest } catch { return $none }
    }
    if ($r.Status -eq 404) { return @{ LicenseHint = $false; Note = $null } }
    try {
        $found = Test-ExpiredLicense -Status $r.Status -Body $r.Body -NowMs (ConvertFrom-HttpDate $r.Date)
    } catch {
        return $none
    }
    if ($null -eq $found) { return $none }
    if ($Ignore) {
        $note = Get-LicenseOverrideMessage -Count $found.Count -LatestMs $found.Latest `
            -Kinds ($kinds -join ", ") -Override $script:LicenseOverrideFlag
        Write-Warn $note
        return @{ LicenseHint = $true; Note = $note }
    }
    Write-Fail (Get-LicenseRefusalMessage -Count $found.Count -LatestMs $found.Latest `
        -Kinds ($kinds -join ", ") -Again "run the installer again" `
        -Override "run it again with $($script:LicenseOverrideFlag)")
}

function Get-AttentionHeading {
    param([bool]$Unconfirmed)
    # install.py _attention_heading: when an import was NOT CONFIRMED (the
    # run's verdict, not its text) the installer does not know whether
    # something failed, so it does not say nothing did.
    if ($Unconfirmed) { return "(no failure was reported, but these need a look)" }
    return "(nothing failed, but these need a look)"
}

function Get-AttentionDoneLine {
    param([bool]$Unconfirmed)
    # install.py _attention_done_line.
    if ($Unconfirmed) {
        return ("Done. No failure was reported, but not every import is " +
            "confirmed; see the attention list at the end of this output.")
    }
    return "Done. No failures, but see the attention list at the end of this output."
}

function Write-AdvisoryTrailer {
    param([object[]]$Advisories, [bool]$Unconfirmed = $false)
    # Trailer printed in BOTH summary branches.  Without it, a run whose
    # dashboard import changed nothing ends on "Done. All content installed
    # successfully.", which is the green-while-broken defect this check exists
    # to kill, relocated to the summary.  The last line is what an operator
    # remembers.  Advisories never touch the exit code.
    if ($null -eq $Advisories -or $Advisories.Count -eq 0) { return }
    Write-Host ""
    Write-Host ("$($Advisories.Count) item(s) need attention " +
        "$(Get-AttentionHeading -Unconfirmed $Unconfirmed):")
    foreach ($a in $Advisories) { Write-Host "  ATTENTION  $a" }
}

# ---------------------------------------------------------------------------
# Post-import dashboard materialization check (issue #255, port of #244)
#
# A FINISHED dashboard import only covers phase 1: the record is written, and
# each widget's settings are resolved later by a background pass.  A dashboard
# waiting on an adapter that is not installed never finishes.  This is the
# factory's vcfcf_core.dashboards.materialization classifier and the export
# reader from vcfcf_core.extractor, deliberately re-stated rather than
# imported: this script ships standalone inside every bundle zip.  It mirrors
# install.py's _mat_* helpers line for line, and
# tests/test_install_ps1_materialization.py pins it to the core classifier on
# every state and every report sentence.  If one side changes, change both.
#
# Parity details that are easy to lose in a port:
# - Sorting and set membership are ORDINAL (case-sensitive, culture-free),
#   because Python's sorted() and set are.  Sort-Object and @{} are not.
# - Every collection-returning function comma-wraps its return (see
#   Get-PropList for why).
# ---------------------------------------------------------------------------
$script:MatComplete   = "complete"
$script:MatSettling   = "settling"
$script:MatIncomplete = "incomplete"
$script:MatStalled    = "stalled"
$script:MatAbsent     = "absent"
# Not in the export, and the export held no dashboards at all for the
# importing owner: the export is broken or empty, nothing could be checked.
$script:MatUnchecked  = "unchecked"

# Same default, cap and environment override as the factory CLI.
$script:MatWaitDefaultS = 180
$script:MatWaitMaxS     = 900
$script:MatWaitEnv      = "VCFCF_MATERIALIZATION_WAIT_S"

function Get-MaterializationWait {
    param($Requested = $null)
    # -MaterializationWait, else VCFCF_MATERIALIZATION_WAIT_S, else 180;
    # clamped to 0..900.  An unparseable env value falls back to the default.
    $value = $null
    if ($null -ne $Requested) { $value = [long]$Requested }
    if ($null -eq $value) {
        $raw = [string][System.Environment]::GetEnvironmentVariable($script:MatWaitEnv)
        $raw = $raw.Trim()
        # Python's int() accepts single underscores between digits ("1_000").
        if ($raw -match '^[+-]?[0-9]+(_[0-9]+)+$') { $raw = $raw.Replace("_", "") }
        if ($raw) {
            $parsed = [long]0
            if ([long]::TryParse($raw, [System.Globalization.NumberStyles]::AllowLeadingSign,
                    [System.Globalization.CultureInfo]::InvariantCulture, [ref]$parsed)) {
                $value = $parsed
            } elseif ($raw -match '^[+-]?[0-9]+$') {
                # Too large for a long: Python's int() still parses it, and
                # the clamp below then lands on the matching bound.
                if ($raw.StartsWith("-")) { $value = [long]0 } else { $value = [long]$script:MatWaitMaxS }
            }
        }
    }
    if ($null -eq $value) { $value = [long]$script:MatWaitDefaultS }
    return [int][Math]::Max([long]0, [Math]::Min($value, [long]$script:MatWaitMaxS))
}

function Test-MatMapping {
    param($Value)
    # Python's isinstance(x, Mapping): a JSON object, never an array or scalar.
    if ($null -eq $Value) { return $false }
    if ($Value -is [System.Collections.IDictionary]) { return $true }
    return ($Value -is [System.Management.Automation.PSCustomObject])
}

function Get-MatMembers {
    param($Value)
    # (name, value) pairs of a JSON object in document order, either shape.
    $out = [System.Collections.Generic.List[object]]::new()
    if ($Value -is [System.Collections.IDictionary]) {
        foreach ($k in $Value.Keys) { $out.Add(@($k, $Value[$k])) }
    } else {
        foreach ($p in $Value.PSObject.Properties) { $out.Add(@($p.Name, $p.Value)) }
    }
    return ,$out.ToArray()
}

function Get-MatJsonArray {
    param($Object, [string]$Name)
    # The member as an array when it IS a JSON array (Python's isinstance(x,
    # list)), otherwise an empty array.  Not built on Get-PropValue: its
    # return unwraps a one-element array to the bare element, which would
    # read a one-item list as "not a list".
    $value = $null
    if ($Object -is [System.Collections.IDictionary]) {
        if ($Object.Contains($Name)) { $value = $Object[$Name] }
    } elseif ($null -ne $Object) {
        $prop = $Object.PSObject.Properties[$Name]
        if ($null -ne $prop) { $value = $prop.Value }
    }
    if ($value -is [System.Array] -or $value -is [System.Collections.IList]) { return ,@($value) }
    return ,@()
}

function ConvertFrom-MatJson {
    param([string]$Text)
    # ConvertFrom-Json that keeps ISO-8601-looking strings as strings.  pwsh 7
    # coerces them to DateTime (a resource named "2024-01-01T00:00:00Z" would
    # print as a localized date); Windows PowerShell 5.1 and Python never do.
    # -DateKind exists from pwsh 7.5, so it is probed rather than assumed;
    # 7.0-7.4 keep the coercion, a cosmetic difference in a name only.
    $cmd = Get-Command ConvertFrom-Json
    if ($PSVersionTable.PSVersion.Major -ge 7 -and $cmd.Parameters.ContainsKey("DateKind")) {
        return ($Text | ConvertFrom-Json -DateKind String)
    }
    return ($Text | ConvertFrom-Json)
}

function ConvertFrom-DashboardExportZip {
    param([byte[]]$ZipBytes, $OwnerCounts = $null)
    # Dashboard objects from a DASHBOARDS export (one inner zip per owner,
    # named dashboards/<owner id>).  When -OwnerCounts is a hashtable it is
    # filled with lower-cased owner id -> dashboards read for that owner
    # (install.py _mat_dashboards_by_owner_from_export_zip): an owner whose
    # dashboards the exporter failed to write has no key, whatever the
    # export task's state says.
    # Same structure as install.py _mat_dashboards_from_export_zip: a member
    # that is not a zip, or carries no dashboard/dashboard.json, is skipped;
    # anything else unreadable throws "failed to parse dashboard export zip:
    # ..." so the run prints UNCHECKED rather than a false ABSENT.  That
    # includes a dashboard.json ConvertFrom-Json cannot parse: on PowerShell
    # that is far more often a shape it rejects and Python accepts (keys that
    # differ only in case, an empty key) than truly broken JSON.
    $result = [System.Collections.Generic.List[object]]::new()
    $outer = $null
    $prefix = "failed to parse dashboard export zip: "
    try {
        try {
            $outerStream = New-Object System.IO.MemoryStream(,$ZipBytes)
            $outer = New-Object System.IO.Compression.ZipArchive($outerStream, [System.IO.Compression.ZipArchiveMode]::Read)
        } catch {
            throw "$prefix$($_.Exception.Message)"
        }
        foreach ($entry in $outer.Entries) {
            $name = $entry.FullName
            if (-not $name.StartsWith("dashboards/", [System.StringComparison]::Ordinal) -or
                $name.EndsWith("/", [System.StringComparison]::Ordinal)) { continue }
            # Reading the outer member is outside the skip-on-error try, as in
            # install.py (zf.read sits outside its inner try).
            $buf = New-Object System.IO.MemoryStream
            try {
                $es = $entry.Open()
                try { $es.CopyTo($buf) } finally { $es.Dispose() }
            } catch {
                throw "$prefix${name}: $($_.Exception.Message)"
            }
            $buf.Position = 0
            $text = $null
            $inner = $null
            try {
                $inner = New-Object System.IO.Compression.ZipArchive($buf, [System.IO.Compression.ZipArchiveMode]::Read)
                $djEntry = $inner.GetEntry("dashboard/dashboard.json")
                if ($null -eq $djEntry) { continue }
                $js = $djEntry.Open()
                try {
                    # UTF-8 with BOM detection, the same decode json.loads(bytes) does.
                    $reader = New-Object System.IO.StreamReader($js, [System.Text.Encoding]::UTF8, $true)
                    $text = $reader.ReadToEnd()
                } finally { $js.Dispose() }
            } catch {
                continue
            } finally {
                if ($null -ne $inner) { $inner.Dispose() }
            }
            # Checked on the text: ConvertFrom-Json on pwsh 7 enumerates a
            # top-level array, and a one-element one would come back as a
            # bare object that passes the object test below.
            if (-not ([string]$text).TrimStart().StartsWith("{", [System.StringComparison]::Ordinal)) {
                throw "$prefix${name}: dashboard.json is not an object"
            }
            try {
                $dj = ConvertFrom-MatJson $text
            } catch {
                throw "$prefix${name}: dashboard/dashboard.json: $($_.Exception.Message)"
            }
            if (-not (Test-MatMapping $dj)) { throw "$prefix${name}: dashboard.json is not an object" }
            # Python: dj.get("dashboards") or [], then dict(dash) per element.
            # A falsy value yields nothing; a list must hold objects; any other
            # truthy value fails.  Read in place (a function return would
            # unwrap a one-element array).
            $value = $null
            if ($dj -is [System.Collections.IDictionary]) {
                if ($dj.Contains("dashboards")) { $value = $dj["dashboards"] }
            } else {
                $prop = $dj.PSObject.Properties["dashboards"]
                if ($null -ne $prop) { $value = $prop.Value }
            }
            $ownerKey = $name.Substring("dashboards/".Length).Trim().ToLowerInvariant()
            if ($null -ne $OwnerCounts -and -not $OwnerCounts.ContainsKey($ownerKey)) { $OwnerCounts[$ownerKey] = 0 }
            if ($value -is [System.Array] -or $value -is [System.Collections.IList]) {
                foreach ($dash in $value) {
                    if (-not (Test-MatMapping $dash)) { throw "$prefix${name}: a dashboards[] element is not an object" }
                    $result.Add($dash)
                    if ($null -ne $OwnerCounts) { $OwnerCounts[$ownerKey] = [int]$OwnerCounts[$ownerKey] + 1 }
                }
            } elseif (Test-MatMapping $value) {
                $members = Get-MatMembers $value
                if ($members.Count -gt 0) { throw "$prefix${name}: dashboards is not a list" }
            } elseif ($value) {
                throw "$prefix${name}: dashboards is not a list"
            }
        }
    } finally {
        if ($null -ne $outer) { $outer.Dispose() }
    }
    return ,$result.ToArray()
}

function Get-MatPendingResources {
    param($Dashboard)
    $names = New-Object System.Collections.Generic.List[string]
    $entryKeys = Get-PropValue $Dashboard "entryKeys"
    if (-not (Test-MatMapping $entryKeys)) { return ,$names.ToArray() }
    # Only a JSON array is walked, as Python's "for item in ... or []" over a
    # list; any other shape yields no names there either.
    foreach ($item in (Get-MatJsonArray $entryKeys "resource")) {
        if (-not (Test-MatMapping $item)) { continue }
        $raw = Get-PropValue $item "name"
        $n = ""
        if ($raw) { $n = ([string]$raw).Trim() }
        if ($n -and -not $names.Contains($n)) { $names.Add($n) }
    }
    return ,$names.ToArray()
}

function Get-MatPendingKinds {
    param($Dashboard)
    $kinds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    $entryKeys = Get-PropValue $Dashboard "entryKeys"
    if (-not (Test-MatMapping $entryKeys)) { return ,([string[]]@()) }
    foreach ($member in (Get-MatMembers $entryKeys)) {
        $value = $member[1]
        if ($value -isnot [System.Array] -and $value -isnot [System.Collections.IList]) { continue }
        foreach ($item in $value) {
            if (-not (Test-MatMapping $item)) { continue }
            $raw = Get-PropValue $item "adapterKindKey"
            $ak = ""
            if ($raw) { $ak = ([string]$raw).Trim() }
            if ($ak) { $null = $kinds.Add($ak) }
        }
    }
    $sorted = New-Object string[] $kinds.Count
    $kinds.CopyTo($sorted)
    [System.Array]::Sort($sorted, [System.StringComparer]::Ordinal)
    return ,$sorted
}

function Test-MatIncomplete {
    param($Dashboard)
    # entryKeys non-null is the primary signal; an explicit importComplete:
    # false (a real boolean, as Python's "is False") counts too.
    # Read in place, not through Get-PropValue: its return would turn an
    # empty JSON array (non-null in Python) into $null.
    $entryKeys = $null
    if ($Dashboard -is [System.Collections.IDictionary]) {
        if ($Dashboard.Contains("entryKeys")) { $entryKeys = $Dashboard["entryKeys"] }
    } elseif ($null -ne $Dashboard) {
        $prop = $Dashboard.PSObject.Properties["entryKeys"]
        if ($null -ne $prop) { $entryKeys = $prop.Value }
    }
    if ($null -ne $entryKeys) { return $true }
    $ic = Get-PropValue $Dashboard "importComplete"
    return ($ic -is [bool] -and -not $ic)
}

function Test-MatOwnerExportEmpty {
    param($OwnerCounts, [string]$OwnerId)
    # True when the export holds no dashboards at all for $OwnerId (no entry,
    # or an empty one); with no owner id, when it holds none at all.
    # install.py _mat_owner_export_empty.
    $owner = ([string]$OwnerId).Trim().ToLowerInvariant()
    if ($owner) {
        return (-not ($OwnerCounts.ContainsKey($owner) -and [int]$OwnerCounts[$owner] -gt 0))
    }
    foreach ($k in @($OwnerCounts.Keys)) { if ([int]$OwnerCounts[$k] -gt 0) { return $false } }
    return $true
}

function Get-MatClassification {
    param($Exported, $Wanted, $InstalledKinds, [bool]$OwnerExportEmpty = $false, [string]$OwnerUserId = "")
    # One status hashtable per (id -> name) in $Wanted, an ordered dictionary
    # with an ordinal comparer.  $InstalledKinds $null means the adapter kinds
    # could not be read: never stalled on a guess.  A dashboard missing from
    # an export that held nothing at all for the importing owner is
    # unchecked, not absent.
    $byId = New-Object 'System.Collections.Generic.Dictionary[string,object]' ([System.StringComparer]::Ordinal)
    foreach ($d in @($Exported)) {
        if ($null -eq $d) { continue }
        $rawId = Get-PropValue $d "id"
        $did = ""
        if ($rawId) { $did = ([string]$rawId).Trim().ToLowerInvariant() }
        if ($did) { $byId[$did] = $d }
    }
    $installed = $null
    if ($null -ne $InstalledKinds) {
        $installed = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
        foreach ($k in $InstalledKinds) { $null = $installed.Add([string]$k) }
    }
    $out = [System.Collections.Generic.List[object]]::new()
    foreach ($key in $Wanted.Keys) {
        $did = ([string]$key).Trim().ToLowerInvariant()
        $st = @{
            Id = $did; Name = [string]$Wanted[$key]; State = $script:MatComplete
            Pending = [string[]]@(); Missing = [string[]]@(); Resources = [string[]]@()
            After = 0; KindsKnown = $true; Owner = ""
        }
        $d = $null
        if ($byId.ContainsKey($did)) { $d = $byId[$did] }
        if ($null -eq $d -and $OwnerExportEmpty) {
            $st.State = $script:MatUnchecked
            $st.Owner = [string]$OwnerUserId
        } elseif ($null -eq $d) {
            $st.State = $script:MatAbsent
        } elseif (Test-MatIncomplete $d) {
            $st.Pending = Get-MatPendingKinds $d
            $missing = New-Object System.Collections.Generic.List[string]
            foreach ($k in $st.Pending) {
                if ($null -ne $installed -and -not $installed.Contains($k)) { $missing.Add($k) }
            }
            $st.Missing = $missing.ToArray()
            $st.Resources = Get-MatPendingResources $d
            $st.KindsKnown = ($null -ne $installed)
            if ($missing.Count -gt 0) { $st.State = $script:MatStalled } else { $st.State = $script:MatSettling }
        }
        $out.Add($st)
    }
    return ,$out.ToArray()
}

function Complete-MatStatuses {
    param($Statuses, [int]$After)
    # Turn every remaining SETTLING into INCOMPLETE, stamping the wait.
    foreach ($st in $Statuses) {
        $st.After = [int]$After
        if ($st.State -eq $script:MatSettling) { $st.State = $script:MatIncomplete }
    }
    return ,$Statuses
}

function Get-MatQuoted {
    param($Names)
    return ((@($Names) | ForEach-Object { "'$_'" }) -join ", ")
}

# Same text as vcfcf_core.dashboards.materialization.EXPORT_BROKEN_CAUSE.
$script:MatExportBrokenCause = ("A broken export drops every dashboard of one owner, stock ones " +
    "included, while the export task still reports FINISHED with no error " +
    "and configuration.json still counts them. Probable cause: a built " +
    "dashboard of that owner has a widget config the exporter cannot read, " +
    "a 'resource' array whose elements carry resourceId/resourceName " +
    "instead of id/name (view-bridge log: 'failed to export Dashboards for " +
    "user <id>. Error: JSONObject[`"id`"] not found'). Deleting the " +
    "offending dashboard makes the next export whole again.")

function Get-MatTheResources {
    param($Names)
    # "the resource 'A'" or "the resources 'A', 'B'".
    $noun = "resources"
    if (@($Names).Count -eq 1) { $noun = "resource" }
    return "the $noun $(Get-MatQuoted $Names)"
}

function Get-MatDescription {
    param($Status)
    # Same sentences as vcfcf_core.dashboards.materialization.describe_status,
    # state for state, the unchecked (export returned nothing for the owner)
    # one included.
    $resources = ""
    if (@($Status.Resources).Count -gt 0) {
        $resources = " It also binds $(Get-MatTheResources $Status.Resources)."
    }
    if ($Status.State -eq $script:MatStalled) {
        $kinds = @($Status.Missing) -join ", "
        $verb = "are"
        if (@($Status.Missing).Count -eq 1) { $verb = "is" }
        return ("dashboard '$($Status.Name)' is installed but cannot finish " +
            "building: it is waiting on $kinds, which $verb not installed " +
            "on this instance. Its widgets that use those resource kinds " +
            "stay empty until the adapter is installed; re-importing does " +
            "not help.$resources")
    }
    if ($Status.State -eq $script:MatIncomplete -or $Status.State -eq $script:MatSettling) {
        $kinds = @($Status.Pending) -join ", "
        if (-not $kinds) { $kinds = "(none named)" }
        $res = ""
        if (@($Status.Resources).Count -gt 0) {
            $res = " and $(Get-MatTheResources $Status.Resources)"
        }
        $kindNoun = "adapter kinds"
        if (@($Status.Pending).Count -eq 1) { $kindNoun = "adapter kind" }
        $named = "the named resources exist"
        if (@($Status.Resources).Count -eq 1) { $named = "the named resource exists" }
        if ($Status.KindsKnown) {
            $installedText = "Every adapter kind is installed, so it may still finish"
        } else {
            $installedText = ("The installed adapter kinds could not be read, so a missing " +
                "adapter is not ruled out; it may still finish")
        }
        return ("dashboard '$($Status.Name)' had not finished building " +
            "$($Status.After) s after the import. It waits on the " +
            "$kindNoun $kinds$res. $installedText (the background pass " +
            "can take about 20 minutes; opening it once in the UI is " +
            "faster), but it does not always: a factory dashboard stayed " +
            "incomplete for 19 days with every adapter installed. If it is " +
            "still incomplete later, check that $named " +
            "on this instance.")
    }
    if ($Status.State -eq $script:MatUnchecked) {
        $owner = ""
        if ($Status.Owner) { $owner = " for owner $($Status.Owner)" }
        return ("dashboard '$($Status.Name)' ($($Status.Id)) could not be checked: " +
            "the DASHBOARDS export returned no dashboards at all$owner. " +
            "That is not evidence this dashboard is absent. Either the " +
            "owner's dashboard export is broken or the owner owns no " +
            "dashboards. $($script:MatExportBrokenCause) Look for the dashboard in " +
            "the UI to tell the two apart.")
    }
    if ($Status.State -eq $script:MatAbsent) {
        return ("dashboard '$($Status.Name)' ($($Status.Id)) was in the import but is " +
            "not on the instance afterwards. The importer can drop a whole " +
            "dashboard silently (for example a widget type this Ops build " +
            "lacks); check the instance.")
    }
    return ""
}

function Get-DashboardIdNames {
    param([string]$DashJson, [string]$OwnerId)
    # (id, name) pairs for the dashboards in a rendered dashboard.json, best
    # effort; the name drops the namePath folder prefix.  Never throws: it
    # runs after the import, where an exception would leave a partial install.
    $out = [System.Collections.Generic.List[object]]::new()
    try {
        $data = ConvertFrom-MatJson ($DashJson -replace "PLACEHOLDER_USER_ID", $OwnerId)
        if (-not (Test-MatMapping $data)) { return ,$out.ToArray() }
        foreach ($d in (Get-MatJsonArray $data "dashboards")) {
            if (-not (Test-MatMapping $d)) { continue }
            $id = Get-PropValue $d "id"
            if (-not $id) { continue }
            $rawName = Get-PropValue $d "name"
            $name = [string]$id
            if ($rawName) { $name = [string]$rawName }
            $path = [string](Get-PropValue $d "namePath")
            if ($path -and $name.StartsWith($path + "/", [System.StringComparison]::Ordinal)) {
                $name = $name.Substring($path.Length + 1)
            }
            if ($name.Length -gt $script:AdvisoryNameMaxChars) {
                $name = $name.Substring(0, $script:AdvisoryNameMaxChars) + "..."
            }
            $out.Add(@([string]$id, $name))
        }
    } catch {
        return ,@()
    }
    return ,$out.ToArray()
}

function Export-DashboardsZip {
    param([int]$TimeoutSeconds = 180)
    # One CUSTOM DASHBOARDS export (read-only: it creates no content).  Used
    # only by the advisory materialization check, so every failure throws
    # instead of Write-Fail.
    return ,(Export-ContentZip -Scope "CUSTOM" -ContentTypes @("DASHBOARDS") `
        -Label "dashboard export" -TimeoutSeconds $TimeoutSeconds)
}

# Tries, and seconds between them, for the export zip download.
$script:ExportZipTries = 5
$script:ExportZipRetryS = 2

function Export-ContentZip {
    param([string]$Scope, [string[]]$ContentTypes, [string]$Label, [int]$TimeoutSeconds = 180)
    # One content export of $ContentTypes in $Scope (CUSTOM or ALL);
    # read-only: it creates no content.  Every failure throws (never
    # Write-Fail), named with $Label.  Same sequence as install.py
    # Client.export_zip: wait for any export in flight, snapshot
    # startTime, POST, poll for a newer FINISHED run.
    #
    # The instance keeps one "last export" for everyone.  So the download is
    # retried briefly (it answered 400 for a few seconds after FINISHED on
    # 9.1.1, 2027-01-01), and the status is read again afterwards: when it
    # is no longer this run, another export replaced it and the bytes may be
    # that one's, so the call throws.
    $deadline = [System.DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ($true) {
        $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
        if ((Get-StatusCode $g) -eq 200) {
            $st = [string](Get-PropValue $g "state")
            if ($st -ne "RUNNING" -and $st -ne "INITIALIZED") { break }
        }
        if ([System.DateTime]::UtcNow -gt $deadline) { throw "timed out waiting for a prior export to finish" }
        Start-Sleep -Seconds 2
    }
    $priorStart = [long]0
    $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
    if ((Get-StatusCode $g) -eq 200) {
        $raw = Get-PropValue $g "startTime"
        if ($raw) { $priorStart = [long]$raw }
    }
    $r = Invoke-Api -Method POST -Path "/api/content/operations/export" `
        -Body @{ scope = $Scope; contentTypes = @($ContentTypes) }
    $sc = Get-StatusCode $r
    if ($sc -ne 200 -and $sc -ne 202) {
        $body = [string](Get-PropValue $r "__body")
        if ($body.Length -gt 300) { $body = $body.Substring(0, 300) }
        throw "$Label failed ($sc): $body"
    }
    $deadline = [System.DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
    while ($true) {
        $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
        $sc = Get-StatusCode $g
        if ($sc -ne 200) { throw "export status failed ($sc)" }
        $st = [string](Get-PropValue $g "state")
        $startRaw = Get-PropValue $g "startTime"
        $start = [long]0
        if ($startRaw) { $start = [long]$startRaw }
        if ($start -gt $priorStart -and $st.StartsWith("FINI", [System.StringComparison]::Ordinal)) { break }
        if ([System.DateTime]::UtcNow -gt $deadline) { throw "$Label timed out; state=$st" }
        Start-Sleep -Seconds 2
    }
    $mineId = [string](Get-PropValue $g "id")
    $mineStart = $start
    $zipParams = @{ Uri = "$script:BaseUrl/api/content/operations/export/zip"; Method = "GET"; UseBasicParsing = $true }
    if ($script:Token) { $zipParams["Headers"] = @{ Authorization = "vRealizeOpsToken $script:Token" } }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $zipParams["SkipCertificateCheck"] = $true }
    $tmpZip = [System.IO.Path]::GetTempFileName()
    # Windows PowerShell 5.1 renders a progress bar for -OutFile that slows a
    # large download markedly; a CUSTOM DASHBOARDS export covers every user's
    # dashboards.  Silenced for this call only, then restored.
    $savedProgress = $ProgressPreference
    try {
        try {
            $ProgressPreference = 'SilentlyContinue'
            for ($try = 1; $true; $try++) {
                try {
                    Invoke-WebRequest @zipParams -OutFile $tmpZip
                    break
                } catch {
                    if ($try -lt $script:ExportZipTries) {
                        Start-Sleep -Seconds $script:ExportZipRetryS
                        continue
                    }
                    # Same text as install.py ("export zip download failed (404)")
                    # when the server answered; the exception message otherwise.
                    # Both runtimes expose .Response.StatusCode (HttpResponseMessage on
                    # pwsh 7, HttpWebResponse on 5.1); probed StrictMode-safely.
                    $detail = $_.Exception.Message
                    $respProp = $_.Exception.PSObject.Properties["Response"]
                    if ($null -ne $respProp -and $null -ne $respProp.Value) {
                        $codeProp = $respProp.Value.PSObject.Properties["StatusCode"]
                        if ($null -ne $codeProp -and $null -ne $codeProp.Value) { $detail = [string][int]$codeProp.Value }
                    }
                    throw "export zip download failed ($detail)"
                }
            }
        } finally {
            $ProgressPreference = $savedProgress
        }
        $bytes = [System.IO.File]::ReadAllBytes($tmpZip)
    } finally {
        Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue
    }
    $g = Invoke-Api -Method GET -Path "/api/content/operations/export"
    $afterId = $null; $afterStart = [long]-1; $afterState = ""
    if ((Get-StatusCode $g) -eq 200) {
        $afterId = [string](Get-PropValue $g "id")
        $raw = Get-PropValue $g "startTime"
        if ($raw) { $afterStart = [long]$raw }
        $afterState = [string](Get-PropValue $g "state")
    }
    if ($afterId -cne $mineId -or $afterStart -ne $mineStart -or
            -not $afterState.StartsWith("FINI", [System.StringComparison]::Ordinal)) {
        throw ("$Label was replaced by another content export before it could be read " +
            "(the instance keeps one at a time)")
    }
    return ,$bytes
}

function Get-AdapterKindKeys {
    # Adapter-kind keys installed on the target (GET /api/adapterkinds).
    $r = Invoke-Api -Method GET -Path "/api/adapterkinds"
    $sc = Get-StatusCode $r
    if ($sc -ne 200) { throw "adapterkinds read failed ($sc)" }
    $keys = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    foreach ($ak in (Get-PropList $r "adapter-kind")) {
        if (-not (Test-MatMapping $ak)) { continue }
        $k = Get-PropValue $ak "key"
        if ($k) { $null = $keys.Add([string]$k) }
    }
    return ,$keys
}

function Read-MatState {
    param($Wanted, $Ids, $KindsCache, [string]$OwnerId = "")
    # One export read, classified.  The adapter kinds are read at most once
    # per check, and only when a dashboard this run imported is incomplete;
    # a failed read is cached as $null ("unknown"), never as "none".
    $ownerCounts = @{}
    try {
        $exported = ConvertFrom-DashboardExportZip -ZipBytes (Export-DashboardsZip) -OwnerCounts $ownerCounts
    } catch {
        throw $_.Exception.Message
    }
    if (-not $KindsCache.ContainsKey("Kinds")) {
        $anyIncomplete = $false
        foreach ($d in $exported) {
            $rawId = Get-PropValue $d "id"
            $lid = ""
            if ($rawId) { $lid = ([string]$rawId).ToLowerInvariant() }
            if ($Ids.Contains($lid) -and (Test-MatIncomplete $d)) { $anyIncomplete = $true; break }
        }
        if ($anyIncomplete) {
            try {
                $KindsCache["Kinds"] = Get-AdapterKindKeys
            } catch {
                $KindsCache["Kinds"] = $null
            }
        }
    }
    $kinds = $null
    if ($KindsCache.ContainsKey("Kinds")) { $kinds = $KindsCache["Kinds"] }
    return ,(Get-MatClassification -Exported $exported -Wanted $Wanted -InstalledKinds $kinds `
        -OwnerExportEmpty (Test-MatOwnerExportEmpty -OwnerCounts $ownerCounts -OwnerId $OwnerId) `
        -OwnerUserId $OwnerId)
}

function Invoke-MaterializationCheck {
    param($Dashboards, [int]$WaitSeconds, [scriptblock]$SleepFn = $null, [string]$OwnerId = "")
    # Final status per imported dashboard: one export, at most one re-check.
    # -OwnerId is the importing user's id: a dashboard missing from an export
    # that holds nothing at all for that owner is unchecked, not absent.
    # Throws when the first export fails; a failed re-check or adapter-kind
    # read degrades (first read stands, or "not ruled out").
    $wanted = New-Object System.Collections.Specialized.OrderedDictionary ([System.StringComparer]::Ordinal)
    foreach ($pair in $Dashboards) { $wanted[[string]$pair[0]] = [string]$pair[1] }
    $ids = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    foreach ($key in $wanted.Keys) { $null = $ids.Add(([string]$key).ToLowerInvariant()) }
    $kindsCache = @{}

    $statuses = Read-MatState -Wanted $wanted -Ids $ids -KindsCache $kindsCache -OwnerId $OwnerId
    $settling = @($statuses | Where-Object { $_.State -eq $script:MatSettling })
    if ($settling.Count -eq 0 -or $WaitSeconds -le 0) {
        return ,(Complete-MatStatuses -Statuses $statuses -After 0)
    }
    Write-Host ("MATERIALIZATION WAIT: $($settling.Count) dashboard(s) still building; " +
        "re-checking once in $WaitSeconds s")
    if ($null -ne $SleepFn) { $null = & $SleepFn $WaitSeconds } else { Start-Sleep -Seconds $WaitSeconds }
    try {
        $statuses = Read-MatState -Wanted $wanted -Ids $ids -KindsCache $kindsCache -OwnerId $OwnerId
    } catch {
        # The re-check is best effort: the first read stands.
        return ,(Complete-MatStatuses -Statuses $statuses -After 0)
    }
    return ,(Complete-MatStatuses -Statuses $statuses -After $WaitSeconds)
}

function Invoke-MaterializationReport {
    param($Dashboards, [switch]$Skip, $RequestedWait = $null, [scriptblock]$SleepFn = $null,
          [string]$OwnerId = "")
    # Run the check and print its lines.  Returns @{ Warnings; Notes }.
    # Warnings (STALLED: waiting on an adapter that is not installed) fail the
    # install (exit 2).  Notes (INCOMPLETE, ABSENT, UNCHECKED) do not, but
    # they print in the end-of-run attention list.  UNCHECKED is the check
    # itself failing, or (one line per dashboard) the export holding nothing
    # at all for -OwnerId.
    $result = @{
        Warnings = [System.Collections.Generic.List[string]]::new()
        Notes    = [System.Collections.Generic.List[string]]::new()
    }
    # Counted with a plain loop on purpose: "@($Dashboards).Count" throws
    # "Argument types do not match" under pwsh 7.5 when the list was built
    # with New-Object (a PSObject-wrapped List[object]); measured, see
    # knowledge/context/authoring/guide_powershell.md.
    if ($Skip.IsPresent) { return $result }
    $count = 0
    if ($null -ne $Dashboards) { foreach ($pair in $Dashboards) { $count++ } }
    if ($count -eq 0) { return $result }
    try {
        $statuses = Invoke-MaterializationCheck -Dashboards $Dashboards `
            -WaitSeconds (Get-MaterializationWait $RequestedWait) -SleepFn $SleepFn -OwnerId $OwnerId
    } catch {
        $line = ("MATERIALIZATION UNCHECKED: could not check whether the " +
            "imported dashboards finished building: $($_.Exception.Message)")
        Write-Host "WARNING: $line"
        $result.Notes.Add($line)
        return $result
    }
    $done = @($statuses | Where-Object { $_.State -eq $script:MatComplete }).Count
    if ($done -gt 0) {
        Write-Host "MATERIALIZATION OK: $done of $(@($statuses).Count) dashboard(s) finished building"
    }
    foreach ($st in $statuses) {
        if ($st.State -eq $script:MatComplete) { continue }
        if (Test-MatPending $st) {
            # Not yet built with nothing missing: the normal state for about
            # 12 minutes after an import, so a NOTE, not a WARNING.
            $line = $script:MatPendingPrefix + (Get-MatPendingSentence $st)
            Write-Host "NOTE: $line"
            $result.Notes.Add($line)
            continue
        }
        $line = "MATERIALIZATION $($st.State.ToUpperInvariant()): $(Get-MatDescription $st)"
        Write-Host "WARNING: $line"
        if ($st.State -eq $script:MatStalled) { $result.Warnings.Add($line) } else { $result.Notes.Add($line) }
    }
    return $result
}

# A dashboard that had not finished building when the installer stopped
# waiting, with every adapter kind it needs installed (install.py
# _MAT_PENDING_PREFIX).
$script:MatPendingPrefix = "MATERIALIZATION PENDING: "

function Get-MatPendingSentence {
    param($Status)
    # install.py _mat_pending_sentence: what to say about a dashboard that is
    # only "not yet built" (Test-MatPending): that this is the normal state,
    # for how long, and how to re-check.
    $resources = @($Status.Resources)
    $later = "open it once in the UI"
    if ($resources.Count -gt 0) {
        $verb = "exist"
        if ($resources.Count -eq 1) { $verb = "exists" }
        $later = "check that $(Get-MatTheResources $resources) $verb on this instance"
    }
    return ("dashboard '$($Status.Name)' is installed but was not yet built " +
        "$($Status.After) s after the import. This is normal for about 12 " +
        "minutes: VCF Operations builds imported dashboards on a background " +
        "job that runs roughly every 10 minutes, and every adapter kind this " +
        "dashboard needs is installed. To check, open it in the UI (that " +
        "also builds it at once), or install with a wait of 720 seconds " +
        "(install.py --materialization-wait 720, install.ps1 " +
        "-MaterializationWait 720). If it is still not built after about 20 " +
        "minutes, $later.")
}

function Test-MatPending {
    param($Status)
    # install.py _mat_is_pending: only "not yet built": incomplete, the
    # installed adapter kinds were read, and none it waits on is missing.
    return ($Status.State -eq $script:MatIncomplete -and [bool]$Status.KindsKnown -and
            @($Status.Missing).Count -eq 0)
}

function Get-MatNotesHeading {
    param([object[]]$Notes)
    # install.py _mat_notes_heading.
    $allPending = $true
    foreach ($n in $Notes) {
        if (-not ([string]$n).StartsWith($script:MatPendingPrefix, [System.StringComparison]::Ordinal)) { $allPending = $false }
    }
    if ($allPending) {
        return ("$($Notes.Count) dashboard(s) were still building when the installer stopped " +
            "waiting (installed; normal for about 12 minutes after an import):")
    }
    return ("$($Notes.Count) dashboard(s) need a later look " +
        "(installed, but not confirmed finished building):")
}

function Write-MaterializationTrailer {
    param([object[]]$Notes)
    # Printed in BOTH summary branches, before the advisory trailer, exactly
    # as install.py's _print_advisories does.  Notes never touch the exit code.
    if ($null -eq $Notes -or $Notes.Count -eq 0) { return }
    Write-Host ""
    Write-Host (Get-MatNotesHeading $Notes)
    foreach ($n in $Notes) {
        $tag = "ATTENTION"
        if (([string]$n).StartsWith($script:MatPendingPrefix, [System.StringComparison]::Ordinal)) { $tag = "NOTE" }
        Write-Host "  $tag  $n"
    }
}

function New-ReportsZip {
    param([string]$ReportsXml, [string]$Marker, [string]$OwnerId)
    # Build inner reports.zip containing content.xml
    $innerEntries = @{ "content.xml" = $ReportsXml }
    $innerBytes = New-ZipBytes $innerEntries

    # Count ReportDef elements
    $nReports = ([regex]::Matches($ReportsXml, "<ReportDef ")).Count
    $config = @{ reports = $nReports; type = "CUSTOM" } | ConvertTo-Json -Compress

    $outerEntries = @{
        $Marker              = $OwnerId
        "reports.zip"        = $innerBytes
        "configuration.json" = $config
    }
    return New-ZipBytes $outerEntries
}

# ---------------------------------------------------------------------------
# UI session helpers (uninstall mode: dashboard + view delete)
# ---------------------------------------------------------------------------
$script:WebSession = $null
$script:CsrfToken  = $null
$script:UiTid      = 1

# /ui/ login rules (install.py's _ui_* helpers, re-stated: this script ships
# standalone; tests/test_install_ui_login_auth_source.py pins the two copies
# together).  A local spelling posts the localItem form; any other source is
# looked up by name in the anonymous getAuthSources list and posted by id;
# nothing after the seed follows a redirect; no answer text reaches a message.
$script:UiRedirectSourceTypes = @("SSO_SAML", "VIDM", "VIDB")
$script:UiPageMarkers = @(
    @("<!-- SessionResolve_Page -->",
      ("the server answered its session-resolve page (the browser would reload " +
       "to settle an existing session); the installer does not complete that step")),
    @("<!-- Index_Page -->",
      ("the server answered its index page (the browser would reload); the login " +
       "answer 'ok' never came")))
$script:UiBodyMeanings = @(
    @("notAllowedInteractiveLogin", "this account may not log in interactively"),
    @("concurrentSessionDetected", ("another session for this user is active; the " +
        "installer does not force a login")),
    @("MultipleDomainsExist", ("the source spans several domains; give the user as " +
        "user@domain or dns.domain\user")),
    @("SourceUnavailable", "the auth source is unavailable on the server"),
    @("controllerDown", "the cluster controller is down"),
    @("forceLogin", ("another session for this user is active (answer 'forceLogin'); " +
        "the installer does not force a login")),
    @("casaIsDown", "the cluster's CaSA service is down"),
    @("locked", "the account is locked"),
    @("role", "the password was accepted but the account holds no VCF Operations role"))

function Get-PyStr($Value) {
    # Python str() of a parsed JSON scalar, for names in messages.
    if ($null -eq $Value) { return "None" }
    if ($Value -is [bool]) { if ($Value) { return "True" } else { return "False" } }
    return [string]$Value
}

function Get-UiSourceNames {
    param([object[]]$Sources)
    $names = @($Sources | ForEach-Object { Format-PyRepr (Get-PyStr (Get-PropValue $_ "name")) })
    if ($names.Count -eq 0) { return "(none)" }
    return $names -join ", "
}

function Get-UiAuthSourceEntry {
    param($Status, [string]$Text, [string]$Wanted, [string]$OpsHost)
    # install.py _ui_auth_source_entry: @{ Entry; Refusal } for the one
    # getAuthSources entry named $Wanted (exact, then case-insensitive).
    # Every refusal is before any credential is posted and says so.
    $list = $null
    if ($Status -eq 200 -and $Text -and $Text.TrimStart().StartsWith("[")) {
        # Assign first, then wrap.  @(ConvertFrom-Json ...) is wrong on Windows
        # PowerShell 5.1, which emits a top-level JSON array as ONE object:
        # the wrap then holds the whole list as a single element.  Assigned,
        # the value is the array itself (5.1), the elements (7), or one object
        # for a one-element list (7); @() makes each of them the list.
        try {
            $parsed = ConvertFrom-Json -InputObject $Text
            $list = @($parsed)
        } catch { $list = $null }
    }
    if ($null -eq $list) {
        return @{ Entry = $null; Refusal = ("UI login: could not read the auth sources on " +
            "$OpsHost (getAuthSources answered HTTP $Status, not a JSON list), so the " +
            "available sources are unknown. No credential was sent.") }
    }
    $sources = @($list | Where-Object { Test-JsonObject $_ })
    $w = if ($null -eq $Wanted) { "" } else { $Wanted.Trim() }
    $nameOf = { param($e) $n = Get-PropValue $e "name"; if ($null -eq $n -or ($n -is [bool] -and -not $n)) { "" } else { Get-PyStr $n } }
    $exact = @($sources | Where-Object { (& $nameOf $_) -ceq $w })
    $matched = $exact
    if ($exact.Count -eq 0) {
        $matched = @($sources | Where-Object { (& $nameOf $_).ToLowerInvariant() -ceq $w.ToLowerInvariant() })
    }
    $names = Get-UiSourceNames $sources
    if ($matched.Count -eq 0) {
        return @{ Entry = $null; Refusal = ("UI login: auth source $(Format-PyRepr $w) not found " +
            "on ${OpsHost}; available: $names. Give one of these names as the auth " +
            "source. No credential was sent.") }
    }
    if ($matched.Count -gt 1) {
        $how = if ($exact.Count -gt 0) { "exactly" } else { "ignoring case" }
        return @{ Entry = $null; Refusal = ("UI login: auth source $(Format-PyRepr $w) does not " +
            "name one source on ${OpsHost}: $($matched.Count) sources match it $how " +
            "($(Get-UiSourceNames $matched)); available: $names. Give the exact name of " +
            "one source. No credential was sent.") }
    }
    $entry = $matched[0]
    $ename = Format-PyRepr (Get-PyStr (Get-PropValue $entry "name"))
    $typeRaw = Get-PropValue $entry "type"
    $stype = if ($null -eq $typeRaw -or ($typeRaw -is [bool] -and -not $typeRaw)) { "" } else { Get-PyStr $typeRaw }
    if ($script:UiRedirectSourceTypes -contains $stype.ToUpperInvariant()) {
        return @{ Entry = $null; Refusal = ("UI login: auth source $ename on $OpsHost is type " +
            "$stype, which logs in through a browser redirect, not the /ui/ login form " +
            "this installer uses; use a local account or a directory source (Active " +
            "Directory, LDAP, vCenter). Available: $names. No credential was sent.") }
    }
    $idRaw = Get-PropValue $entry "id"
    $id = if ($null -eq $idRaw -or ($idRaw -is [bool] -and -not $idRaw)) { "" } else { Get-PyStr $idRaw }
    if (-not $id.Trim()) {
        return @{ Entry = $null; Refusal = ("UI login: auth source $ename on $OpsHost has no " +
            "id in getAuthSources; available: $names. No credential was sent.") }
    }
    return @{ Entry = $entry; Refusal = $null }
}

function Get-UiLoginBody {
    param([string]$User, [string]$Password, $Entry)
    # install.py _ui_login_form.  $Entry $null is the local account: exactly
    # the form this installer has always sent, byte for byte.
    if ($null -eq $Entry) {
        return ("mainAction=login" +
            ("&userName="     + [uri]::EscapeDataString($User)) +
            ("&password="     + [uri]::EscapeDataString($Password)) +
            ("&authSourceId=" + [uri]::EscapeDataString("localItem")) +
            "&authSourceName=Local+Account" +
            "&authSourceType=" +
            "&forceLogin=false" +
            "&timezone=0" +
            "&languageCode=us")
    }
    $nameRaw = Get-PropValue $Entry "name"
    $typeRaw = Get-PropValue $Entry "type"
    $sname = if ($null -eq $nameRaw) { "" } else { Get-PyStr $nameRaw }
    $stype = if ($null -eq $typeRaw) { "" } else { Get-PyStr $typeRaw }
    return ("mainAction=login" +
        ("&userName="       + [uri]::EscapeDataString($User)) +
        ("&password="       + [uri]::EscapeDataString($Password)) +
        ("&authSourceId="   + [uri]::EscapeDataString((Get-PyStr (Get-PropValue $Entry "id")))) +
        ("&authSourceName=" + [uri]::EscapeDataString($sname)) +
        ("&authSourceType=" + [uri]::EscapeDataString($stype)) +
        "&forceLogin=false" +
        "&timezone=0" +
        "&languageCode=us")
}

function Get-UiAnswerKind {
    param([string]$Text)
    # install.py _ui_answer_kind: an answer the login page does not recognise,
    # described by kind and size only.  Its text is never shown: it could echo
    # the form, password included, in any encoding.
    $body = if ($null -eq $Text) { "" } else { $Text.Trim() }
    $size = [System.Text.Encoding]::UTF8.GetByteCount($body)
    if ($body.StartsWith("<")) { return "an HTML page ($size bytes)" }
    return "an unrecognised answer ($size bytes)"
}

function Get-UiRefusalMessage {
    param([string]$OpsHost, [string]$User, $Entry, [bool]$Local, [string]$Raw)
    # install.py _ui_refusal_message: why the login answer was not 'ok': only
    # a key it matched, or its kind and size, never its text.
    $where = "UI login on $OpsHost as $(Format-PyRepr $User)"
    $src = if ($Local) { "Local" } else { Get-PyStr (Get-PropValue $Entry "name") }
    $srcR = Format-PyRepr $src
    if ($Raw -ceq "?") {
        if ($Local) {
            return ("$where refused: credentials refused for source 'Local' (the " +
                "local account). Check the user name and password.")
        }
        return ("$where refused: credentials or user form refused for source " +
            "$srcR (the server gives one answer for both). A NETBIOS " +
            "DOMAIN\user name is refused; user@domain (UPN) works.")
    }
    foreach ($m in $script:UiPageMarkers) {
        if ($Raw.Contains($m[0])) { return "$where (source $srcR) not completed: $($m[1])." }
    }
    if (-not $Raw.StartsWith("<")) {
        foreach ($m in $script:UiBodyMeanings) {
            if ($Raw.Contains($m[0])) {
                return "$where (source $srcR) refused: $($m[1]) (answer $(Format-PyRepr $m[0]))."
            }
        }
    }
    return ("$where (source $srcR) failed: the server answered " +
        "$(Get-UiAnswerKind -Text $Raw), not 'ok'; it is not shown, because it " +
        "could echo the login form.")
}

$script:UiHttp = $null

function Invoke-UiHttp {
    param([string]$Method, [string]$Uri, [string]$Body, [int]$TimeoutSeconds = 0)
    # The /ui/ login's HTTP seam: one request that never follows a redirect
    # (a 307/308 would re-send the password to the Location), sharing the
    # session's cookie container.  Start-UISession follows the seed GET's
    # redirects itself; nothing else is followed.  Returns
    # @{ Status; Content; SetCookie; Location }; throws on a transport error.
    #
    # Why HttpClient and not the cmdlets: Invoke-WebRequest
    # -MaximumRedirection 0 answers a 3xx differently on the two editions
    # (5.1 returns the response, with an error only under the default
    # ErrorAction; 7 throws, with the response on the exception).  One
    # HttpClient with
    # AllowAutoRedirect off gives the status, the Location and the body the
    # same way on both, on any status.
    #
    # TLS and certificates.  Windows PowerShell 5.1: HttpClientHandler on .NET
    # Framework runs on HttpWebRequest, so the startup settings apply to it:
    # ServicePointManager.SecurityProtocol with Tls12 added, and, under
    # -SkipSslVerify, the ServicePointManager.CertificatePolicy that
    # Disable-CertificateValidationLegacy installs (a compiled class, so no
    # runspace is needed on the thread that calls it).  PowerShell 7:
    # SocketsHttpHandler negotiates TLS with the OS, and -SkipSslVerify sets
    # DangerousAcceptAnyServerCertificateValidator on this handler (a
    # compiled delegate for the same reason; a scriptblock callback fails on a
    # thread-pool thread).
    #
    # User-Agent: the product token the cmdlets in this script send
    # (WindowsPowerShell/<version> on 5.1, PowerShell/<version> on 7), with
    # the platform and culture comment left out.  Nothing names a person or
    # a site.
    if ($null -eq $script:UiHttp) {
        Add-Type -AssemblyName System.Net.Http
        $handler = New-Object System.Net.Http.HttpClientHandler
        $handler.AllowAutoRedirect = $false
        $handler.UseCookies = $true
        $handler.CookieContainer = $script:WebSession.Cookies
        if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
            $handler.ServerCertificateCustomValidationCallback = [System.Net.Http.HttpClientHandler]::DangerousAcceptAnyServerCertificateValidator
        }
        $script:UiHttp = New-Object System.Net.Http.HttpClient($handler)
        $null = $script:UiHttp.DefaultRequestHeaders.UserAgent.TryParseAdd((Get-UiUserAgent))
        # .NET Framework (5.1) sends "Expect: 100-continue" on a POST by
        # default and holds the form until the server answers it or a timer
        # runs out; install.py sends no Expect, and neither does this.
        $script:UiHttp.DefaultRequestHeaders.ExpectContinue = $false
    }
    $req = New-Object System.Net.Http.HttpRequestMessage(
        (New-Object System.Net.Http.HttpMethod($Method)), $Uri)
    # Content only when a body was passed.  Not "$null -ne $Body": a [string]
    # parameter turns $null into "", so every GET carried an empty content
    # object, which .NET Framework refuses ("Cannot send a content-body with
    # this verb-type") and .NET sends as Content-Length: 0 with a form
    # Content-Type.  That broke every /ui/ login on Windows PowerShell 5.1.
    if ($PSBoundParameters.ContainsKey("Body")) {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Body)
        $req.Content = New-Object System.Net.Http.ByteArrayContent(,$bytes)
        $req.Content.Headers.ContentType =
            New-Object System.Net.Http.Headers.MediaTypeHeaderValue("application/x-www-form-urlencoded")
    }
    if ($TimeoutSeconds -gt 0) {
        # A bound on this one request (the logout); a request that runs past
        # it throws, like any transport error.
        $cts = New-Object System.Threading.CancellationTokenSource
        try {
            $cts.CancelAfter([TimeSpan]::FromSeconds($TimeoutSeconds))
            $resp = $script:UiHttp.SendAsync($req, $cts.Token).GetAwaiter().GetResult()
        } finally { $cts.Dispose() }
    } else {
        $resp = $script:UiHttp.SendAsync($req).GetAwaiter().GetResult()
    }
    $setCookie = @()
    $vals = $null
    if ($resp.Headers.TryGetValues("Set-Cookie", [ref]$vals)) { $setCookie = @($vals) }
    $location = $null
    if ($null -ne $resp.Headers.Location) {
        $location = (New-Object System.Uri((New-Object System.Uri($Uri)), $resp.Headers.Location)).AbsoluteUri
    }
    return @{
        Status    = [int]$resp.StatusCode
        Content   = $resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        SetCookie = $setCookie
        Location  = $location
    }
}

function Get-UiUserAgent {
    # The cmdlets' product token: WindowsPowerShell/<version> on 5.1,
    # PowerShell/<version> on 7.
    $product = if ($PSVersionTable.PSVersion.Major -ge 6) { "PowerShell" } else { "WindowsPowerShell" }
    return "$product/$($PSVersionTable.PSVersion)"
}

# The seed GET's redirect limit: the number of redirects install.py's
# requests session follows before it gives up (30).
$script:UiSeedMaxRedirects = 30

function Invoke-UiSeed {
    param([string]$Uri)
    # The seed GET (it carries no credential), following redirects as
    # install.py's requests session does: up to $script:UiSeedMaxRedirects,
    # then a transport error.  Every later step follows none.
    $next = $Uri
    for ($hop = 0; $hop -le $script:UiSeedMaxRedirects; $hop++) {
        $r = Invoke-UiHttp -Method GET -Uri $next
        if ($r.Status -lt 300 -or $r.Status -ge 400 -or -not $r.Location) { return $r }
        $next = $r.Location
    }
    throw "too many redirects on the seed GET"
}

function Close-UiHttp {
    if ($null -ne $script:UiHttp) {
        try { $script:UiHttp.Dispose() } catch {}
        $script:UiHttp = $null
    }
}

# --- the /ui/ session's CSRF token ------------------------------------------
# Same rules and sentences as install.py (_ui_csrf_from_cookie,
# _ui_global_data_token, _ui_no_token_message, _ui_close_note) and
# vcfcf_common.ui_login; tests/test_ui_login_token_parity.py pins the three.
#
# Through VCF Operations 9.1.1 the OPS_SESSION cookie is base64 JSON carrying
# csrfToken.  On 9.1.2 it is opaque (base64 of bytes that are not text), and
# the token is the secureToken of
# GET /ui/commonJS.action?mainAction=getApplicationGlobalData, asked after
# index.action (before it the answer is 302).
$script:UiGlobalData = "commonJS.action?mainAction=getApplicationGlobalData"
$script:UiSessionClosed = " The session this login opened was logged out."
$script:UiSessionLeftOpen = (" The session this login opened could not be logged out; it holds the " +
    "account's slot until the console times it out, and a login before " +
    "then may answer concurrentSessionDetected.")

# One JSON token at the current position: a string, a structural character,
# or a scalar.  JSON whitespace only (space, tab, CR, LF); a string holds no
# raw control character; the scalars are json.loads' (NaN and the infinities
# included), so the reading below agrees with Python's on what is JSON.
$script:UiJsonTokenRegex = New-Object System.Text.RegularExpressions.Regex(
    ('\G[ \t\n\r]*(?:(?<s>"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*")' +
     '|(?<p>[{}\[\]:,])' +
     '|(?<l>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?(?![0-9A-Za-z.+])|true|false|null|NaN|-?Infinity))'),
    [System.Text.RegularExpressions.RegexOptions]::CultureInvariant)

# Deepest nesting (objects and arrays open at once, the document's own
# object included) a JSON text may have and still be read.  install.py's
# parser gives up at Python's recursion limit and this scanner has none, so
# both refuse at this fixed depth instead.  The measured answer nests 5 deep.
$script:UiJsonMaxDepth = 64

function ConvertFrom-UiJsonString {
    param([string]$Quoted)
    # The value of one JSON string token (its quotes included).
    $inner = $Quoted.Substring(1, $Quoted.Length - 2)
    if ($inner.IndexOf([char]92) -lt 0) { return $inner }
    return [regex]::Replace($inner, '\\(u[0-9a-fA-F]{4}|.)', {
        param($m)
        $e = $m.Groups[1].Value
        switch -CaseSensitive ([string]$e[0]) {
            'u' { return [string][char][Convert]::ToInt32($e.Substring(1), 16) }
            'b' { return [string][char]8 }
            'f' { return [string][char]12 }
            'n' { return [string][char]10 }
            'r' { return [string][char]13 }
            't' { return [string][char]9 }
            default { return $e }
        }
    })
}

function Get-UiJsonObjectToken {
    param($Text, [string]$Key)
    # The non-empty string at $Key of the JSON object $Text, else $null (not
    # an object, not JSON, nested deeper than $script:UiJsonMaxDepth, no such
    # key, or a value that is not a non-empty string).  The key matches
    # exactly, case included; of a repeated key the last one counts.  Same answers as install.py _ui_json_object_token
    # (json.loads).
    #
    # Read by a small scanner, not ConvertFrom-Json.  The answer of
    # getApplicationGlobalData (about 200 KB) nests an object with an empty
    # key, which ConvertFrom-Json refuses outright, as it does keys that
    # differ only in case; -AsHashtable is not in Windows PowerShell 5.1.
    # The scanner checks the whole text is one well-formed JSON value and
    # builds nothing but the one string asked for.
    if (-not ($Text -is [string])) { return $null }
    if (-not $Text.Trim().StartsWith("{")) { return $null }
    $rx = $script:UiJsonTokenRegex
    $pos = 0
    $stack = New-Object System.Collections.Generic.Stack[string]   # "o" / "a" per open container
    # What may come next: v(alue), k(ey), K (key or "}"), V (value or "]"),
    # c(olon), n (comma or the container's end), e(nd of text).
    $expect = "v"
    $pendingKey = $null     # the key just read at the top level, when it is $Key
    $found = $false
    $token = $null
    while ($true) {
        $m = $rx.Match($Text, $pos)
        if (-not $m.Success) { break }
        $pos = $m.Index + $m.Length
        $isValueStart = $false
        if ($m.Groups["s"].Success) {
            if ($expect -ceq "k" -or $expect -ceq "K") {
                $pendingKey = $false
                if ($stack.Count -eq 1) {
                    $pendingKey = ((ConvertFrom-UiJsonString $m.Groups["s"].Value) -ceq $Key)
                }
                $expect = "c"
                continue
            }
            if ($expect -cne "v" -and $expect -cne "V") { return $null }
            if ($stack.Count -eq 1 -and $pendingKey) {
                $found = $true
                $token = ConvertFrom-UiJsonString $m.Groups["s"].Value
            }
            $isValueStart = $true
        } elseif ($m.Groups["l"].Success) {
            if ($expect -cne "v" -and $expect -cne "V") { return $null }
            if ($stack.Count -eq 1 -and $pendingKey) { $found = $true; $token = $null }
            $isValueStart = $true
        } else {
            $ch = $m.Groups["p"].Value
            if ($ch -ceq "{" -or $ch -ceq "[") {
                if ($expect -cne "v" -and $expect -cne "V") { return $null }
                if ($stack.Count -eq 1 -and $pendingKey) { $found = $true; $token = $null }
                if ($stack.Count -ge $script:UiJsonMaxDepth) { return $null }
                if ($ch -ceq "{") { $stack.Push("o"); $expect = "K" } else { $stack.Push("a"); $expect = "V" }
                $pendingKey = $false
                continue
            }
            if ($ch -ceq ":") {
                if ($expect -cne "c") { return $null }
                $expect = "v"
                continue
            }
            if ($ch -ceq ",") {
                if ($expect -cne "n" -or $stack.Count -eq 0) { return $null }
                if ($stack.Peek() -ceq "o") { $expect = "k" } else { $expect = "v" }
                continue
            }
            # "}" or "]": closes the innermost container, which must match.
            if ($stack.Count -eq 0) { return $null }
            $kind = $stack.Peek()
            if ($ch -ceq "}") {
                if ($kind -cne "o" -or ($expect -cne "K" -and $expect -cne "n")) { return $null }
            } else {
                if ($kind -cne "a" -or ($expect -cne "V" -and $expect -cne "n")) { return $null }
            }
            $null = $stack.Pop()
            if ($stack.Count -eq 0) { $expect = "e" } else { $expect = "n" }
            continue
        }
        if ($isValueStart) {
            # A scalar or a string stood where a value belongs.
            $pendingKey = $false
            if ($stack.Count -eq 0) { $expect = "e" } else { $expect = "n" }
        }
    }
    # Every token read: nothing but whitespace may be left, and the one
    # value must be complete.
    if ($expect -cne "e") { return $null }
    if ($Text.Substring($pos).Trim(" `t`r`n".ToCharArray()).Length -ne 0) { return $null }
    if ($found -and ($token -is [string]) -and $token.Length -gt 0) { return $token }
    return $null
}

function Get-UiCsrfFromCookie {
    param($Cookie)
    # csrfToken from an OPS_SESSION cookie that is standard padded base64 of
    # UTF-8 JSON (through 9.1.1), else $null (9.1.2: the decoded bytes are not
    # text).  Nothing of the cookie leaves this function but the token, and
    # no error text either: a parser's message can quote what it could not
    # read.
    if (-not ($Cookie -is [string]) -or $Cookie.Length -eq 0) { return $null }
    if (($Cookie.Length % 4) -ne 0) { return $null }
    if ($Cookie -cnotmatch '\A[A-Za-z0-9+/]*={0,2}\z') { return $null }
    $text = $null
    try {
        $bytes = [Convert]::FromBase64String($Cookie)
        # Throwing decoder: GetString on the default encoding replaces bad
        # bytes instead of refusing them.
        $utf8 = New-Object System.Text.UTF8Encoding($false, $true)
        $text = $utf8.GetString($bytes)
    } catch { return $null }
    return (Get-UiJsonObjectToken -Text $text -Key "csrfToken")
}

function Get-UiGlobalDataToken {
    param($Status, $Text)
    # secureToken from a getApplicationGlobalData answer: HTTP 200 whose body
    # is a JSON object carrying it, else $null.
    if ($Status -ne 200) { return $null }
    return (Get-UiJsonObjectToken -Text $Text -Key "secureToken")
}

function Get-UiNoTokenMessage {
    param([string]$OpsHost, [bool]$HadCookie, $GlobalStatus)
    # The failure when a login the server accepted yields no token.  Names
    # what was asked and the status; never a cookie or an answer's text.
    $status = if ($null -eq $GlobalStatus) { "None" } else { [string]$GlobalStatus }
    if (-not $HadCookie) {
        return ("OPS_SESSION cookie not received from /ui/index.action on $OpsHost, " +
            "and $($script:UiGlobalData) answered HTTP $status without a " +
            "secureToken; check the credentials, the auth source and that " +
            "the account has UI access.")
    }
    return ("no CSRF token for the /ui/ session on ${OpsHost}: the OPS_SESSION cookie " +
        "is not base64 JSON carrying csrfToken (the form through 9.1.1), and " +
        "$($script:UiGlobalData) (the source on 9.1.2) answered HTTP $status " +
        "without a secureToken.")
}

function Get-UiCloseNote {
    param([string]$OpsHost)
    # Log out the session a failed login opened (a session left open holds
    # the account's slot: the next login answers concurrentSessionDetected),
    # and say whether that worked.  Logout answers 302; it is not followed.
    $done = $false
    try {
        $r = Invoke-UiHttp -Method GET -Uri "https://$OpsHost/ui/login.action?mainAction=logout"
        $done = ($r.Status -eq 302)
    } catch { $done = $false }
    if ($done) { return $script:UiSessionClosed }
    return $script:UiSessionLeftOpen
}

function Start-UISession {
    # The /ui/ login.  A local source posts the localItem form exactly as
    # before, with no lookup.  Any other source is resolved by name through
    # the anonymous getAuthSources list, in this session, before any
    # credential is posted; the form then carries the source's id (the server
    # reads only authSourceId).  Only the seed GET, which carries no
    # credential, follows a redirect (as install.py does); the lookup and the
    # POST follow none.  No answer text that could echo the form reaches a
    # message.  The token comes from the OPS_SESSION cookie when it is base64
    # JSON, else from getApplicationGlobalData; a failure after the server
    # answered ok logs the session out and says whether the logout answered
    # 302.  Same rules and texts as install.py UIClient.login.
    $cookieContainer = New-Object System.Net.CookieContainer
    $webSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    $webSession.Cookies = $cookieContainer
    $script:WebSession = $webSession
    Close-UiHttp

    $opsHost = $script:OpsHost
    $loginUri = "https://$opsHost/ui/login.action"
    $local = Test-LocalAuthSource $script:AuthSource

    # Step 1: seed JSESSIONID, and resolve a directory source in the same
    # session.  Nothing has been sent that carries a credential.  Write-Fail
    # stays outside every try: a failure recorded inside is raised after it.
    $entry = $null
    $fail = $null
    try {
        $null = Invoke-UiSeed -Uri "${loginUri}?vcf=1"
        if (-not $local) {
            $r = Invoke-UiHttp -Method GET -Uri "${loginUri}?mainAction=getAuthSources"
            $text = if ($r.Status -eq 200) { [string]$r.Content } else { "" }
            $found = Get-UiAuthSourceEntry -Status $r.Status -Text $text `
                -Wanted ([string]$script:AuthSource) -OpsHost $opsHost
            if ($found.Refusal) {
                $fail = $found.Refusal
            } elseif ((Get-PyStr (Get-PropValue $found.Entry "id")) -ceq "localItem") {
                # A name that resolves to the local entry is the local
                # account: the legacy form.
                $local = $true
            } else {
                $entry = $found.Entry
            }
        }
    } catch {
        $fail = "UI login: cannot connect to $opsHost. No credential was sent."
    }
    if ($fail) { Close-UiHttp; Write-Fail $fail }

    # Step 2: the form; Step 3: index.action without the redirect (OPS_SESSION
    # is set on the 302 and cleared if it is followed); Step 4: the token,
    # from the cookie where it is readable (through 9.1.1), else from the
    # session's global data (9.1.2).
    $accepted = $false
    $token = $null
    try {
        $resp = Invoke-UiHttp -Method POST -Uri $loginUri `
            -Body (Get-UiLoginBody -User $script:User -Password $script:Password -Entry $entry)
        if ($resp.Status -ge 300 -and $resp.Status -lt 400) {
            $fail = ("UI login on ${opsHost}: the login POST was redirected (HTTP " +
                "$($resp.Status)); the redirect was not followed, so the credential " +
                "went nowhere else. Check the host name and any proxy or load " +
                "balancer in front of it.")
        } else {
            $raw = if ($null -eq $resp.Content) { "" } else { ([string]$resp.Content).Trim() }
            if ($raw -cne "ok") {
                $fail = Get-UiRefusalMessage -OpsHost $opsHost -User $script:User -Entry $entry `
                    -Local $local -Raw $raw
            } else {
                $accepted = $true
                $index = Invoke-UiHttp -Method GET -Uri "https://$opsHost/ui/index.action"
                $opsCookie = $null
                foreach ($c in $script:WebSession.Cookies.GetCookies("https://$opsHost/")) {
                    if ($c.Name -eq "OPS_SESSION") { $opsCookie = $c.Value; break }
                }
                if (-not $opsCookie) {
                    foreach ($sc in @($index.SetCookie)) {
                        if ("$sc" -match "OPS_SESSION=([^;]+)") { $opsCookie = $Matches[1]; break }
                    }
                }
                $token = Get-UiCsrfFromCookie $opsCookie
                if (-not $token) {
                    $g = Invoke-UiHttp -Method GET -Uri "https://$opsHost/ui/$($script:UiGlobalData)"
                    $token = Get-UiGlobalDataToken -Status $g.Status -Text $g.Content
                    if (-not $token) {
                        $fail = Get-UiNoTokenMessage -OpsHost $opsHost `
                            -HadCookie ([bool]$opsCookie) -GlobalStatus $g.Status
                    }
                }
            }
        }
    } catch {
        $fail = ("UI login: the connection to $opsHost failed after the login form " +
            "was sent or while sending it; the server may have received the " +
            "credential. Check the host and the network, then retry.")
    }
    # A login the server accepted must not be left open when it cannot be used.
    if ($fail -and $accepted) { $fail += (Get-UiCloseNote -OpsHost $opsHost) }
    Close-UiHttp
    if ($fail) { Write-Fail $fail }
    $script:CsrfToken = $token
}

# Seconds the uninstall's logout may take (install.py _UI_LOGOUT_TIMEOUT_S).
$script:UiLogoutTimeoutS = 10

function Stop-UISession {
    # Log the /ui/ session out and say whether the server confirmed it
    # (install.py UIClient.logout).  $true: the logout answered 302 (the
    # redirect to the login page, the test the login's own cleanup uses), or
    # there was no session.  $false: any other status, or no answer within
    # $script:UiLogoutTimeoutS; the session may still be open and hold the
    # account's slot.  Never throws: it runs on every way out of an uninstall.
    #
    # Through Invoke-UiHttp, which follows no redirect and reads the status
    # on both editions.  Invoke-WebRequest -MaximumRedirection 0 throws on
    # the 302 on PowerShell 7, which made a confirmed logout and a failed
    # one look the same.
    if (-not $script:WebSession) { return $true }
    $done = $false
    try {
        $r = Invoke-UiHttp -Method GET `
            -Uri "https://$($script:OpsHost)/ui/login.action?mainAction=logout" `
            -TimeoutSeconds $script:UiLogoutTimeoutS
        $done = ($r.Status -eq 302)
    } catch { $done = $false }
    try { Close-UiHttp } catch {}
    $script:WebSession = $null
    $script:CsrfToken  = $null
    return $done
}

# The consequence of a /ui/ session that was not confirmed closed
# (install.py _UI_LOGOUT_UNCONFIRMED).
function Get-UiLogoutUnconfirmedMessage {
    param([string]$OpsHost, [string]$User)
    return ("the UI logout was not confirmed (no HTTP 302 from /ui/login.action?" +
        "mainAction=logout on $OpsHost). The session may still be open: until the " +
        "console times it out, UI logins as $(Format-PyRepr $User) may be refused " +
        "(concurrentSessionDetected), and so may the next uninstall. If that " +
        "happens, wait for the session timeout or end the session from the UI.")
}

function Write-UiLogoutResult {
    param([bool]$Confirmed)
    # install.py _report_ui_logout: OK only when the logout was confirmed,
    # else a WARNING naming the consequence.
    if ($Confirmed) {
        Write-Ok "UI session closed"
    } else {
        Write-Host ("WARNING: " + (Get-UiLogoutUnconfirmedMessage -OpsHost $script:OpsHost -User $script:User))
    }
}

function Invoke-DashboardActionRaw {
    param([hashtable]$FormFields)
    # One dashboard.action POST: @{ Status; Content }, the body unparsed.
    # Throws on a non-2xx answer (Invoke-WebRequest does, on both editions).
    $body = ($FormFields.GetEnumerator() | ForEach-Object {
        "$([uri]::EscapeDataString($_.Key))=$([uri]::EscapeDataString([string]$_.Value))"
    }) -join "&"
    $p = @{
        UseBasicParsing = $true
        Uri             = "https://$($script:OpsHost)/ui/dashboard.action"
        Method          = "POST"
        ContentType     = "application/x-www-form-urlencoded"
        Body            = $body
        WebSession      = $script:WebSession
    }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
        $p["SkipCertificateCheck"] = $true
    }
    $resp = Invoke-WebRequest @p
    return @{ Status = [int]$resp.StatusCode; Content = [string]$resp.Content }
}

function Invoke-DashboardAction {
    param([hashtable]$FormFields)
    # A dashboard.action call whose answer is read: the body parsed as JSON.
    $raw = Invoke-DashboardActionRaw -FormFields $FormFields
    return $raw.Content | ConvertFrom-Json
}

function Get-AllDashboards {
    # -Strict: throw instead of Write-Fail, for the listing taken after a
    # delete, where an unreadable answer makes that delete unverifiable
    # rather than ending the run (issue #378).
    param([switch]$Strict)
    $result = Invoke-DashboardAction -FormFields @{
        mainAction           = "getDashboardList"
        secureToken          = $script:CsrfToken
        currentComponentInfo = "TODO"
        globalDate           = '{"dateRange":"last6Hour"}'
    }
    # dashboard.action is NOT Ext.Direct: it answers with a single object, not
    # an array of envelopes, so Get-ExtDirectResult does not apply here.  The
    # StrictMode exposure is the same though ($result.dashboards throws when
    # the member is absent), and so is the decision hazard: this list feeds a
    # name->id map that Uninstall-Dashboards branches on, and degrading a
    # broken response to an empty list prints "not found (already removed?)"
    # about dashboards that are still on the instance (#116).
    #
    # The read is a direct property probe, not Get-PropValue, for the same
    # reason as in Get-ExtDirectResult: Get-PropValue RETURNS its value and
    # PowerShell unrolls a returned array, so a genuinely empty instance
    # ("dashboards":[]) would come back as $null and be refused as broken.
    # Measured, not assumed.  Probing PSObject.Properties distinguishes the
    # member being absent from its value being an empty list.
    $dashboards = $null
    if ($null -ne $result) {
        if ($result -is [System.Collections.IDictionary]) {
            if ($result.Contains("dashboards")) { $dashboards = $result["dashboards"] }
        } else {
            $dashProp = $result.PSObject.Properties["dashboards"]
            if ($null -ne $dashProp) { $dashboards = $dashProp.Value }
        }
    }
    if ($null -eq $dashboards) {
        $why = ("Dashboard list failed: the UI API response carried no " +
            "'dashboards' field; refusing to treat that as an empty dashboard list")
        if ($Strict) { throw $why }
        Write-Fail $why
    }
    # A string, object or number is not a listing either (install.py
    # _dashboards_from_list_answer); an empty JSON array arrives as Object[]
    # on 5.1 and 7 alike.
    if ($dashboards -isnot [System.Array]) {
        $why = "getDashboardList 'dashboards' is not a list"
        if ($Strict) { throw $why }
        Write-Fail $why
    }
    return @($dashboards | Where-Object { $_ })
}

function Remove-Dashboards {
    param([object[]]$Dashboards)
    $tabIds = ($Dashboards | ForEach-Object {
        '{"tabId":"' + $_.id + '","tabName":"' + ($_.name -replace '"','\"') + '"}'
    }) -join ","
    $tabIdsJson = "[$tabIds]"
    # The answer is not parsed, and its content type decides nothing: a
    # non-owner's no-op answered 200 JSON, and an owner's delete that worked
    # answered 200 text/html on 9.0.2
    # (investigations/2026-12-14-dashboard-delete-non-owner-three-versions.md
    # section 4).  The re-list decides.  Returns the HTTP status, for the
    # message.  Same as install.py UIClient.delete_dashboards.
    $r = Invoke-DashboardActionRaw -FormFields @{
        mainAction           = "deleteTab"
        tabIds               = $tabIdsJson
        secureToken          = $script:CsrfToken
        currentComponentInfo = "TODO"
        globalDate           = '{"dateRange":"last6Hour"}'
    }
    return $r.Status
}

function Get-NextTid {
    $t = $script:UiTid
    $script:UiTid++
    return $t
}

function Invoke-ExtDirect {
    param([object[]]$Calls)
    $p = @{
        UseBasicParsing = $true
        Uri             = "https://$($script:OpsHost)/ui/vcops/services/router"
        Method          = "POST"
        ContentType     = "application/json"
        Body            = ($Calls | ConvertTo-Json -Depth 10 -Compress)
        Headers         = @{ secureToken = $script:CsrfToken }
        WebSession      = $script:WebSession
    }
    if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) {
        $p["SkipCertificateCheck"] = $true
    }
    $resp = Invoke-WebRequest @p
    return $resp.Content | ConvertFrom-Json
}

function Get-AllViews {
    $tid = Get-NextTid
    $result = Invoke-ExtDirect -Calls @(@{
        action = "viewServiceController"
        method = "getGroupedViewDefinitionThumbnails"
        data   = @(@{ start = 0; limit = 500 })
        type   = "rpc"
        tid    = $tid
    })
    $allViews = [System.Collections.Generic.List[object]]::new()
    # -RequireResult: this list feeds Uninstall-Views' name->id map, so an
    # unreadable envelope must stop the run rather than degrade to "no views
    # exist" and print "not found (already removed?)" (#116).
    $grouped = Get-ExtDirectResult -Response $result -What "View list" -Fatal -RequireResult
    # API returns a dict keyed by view type (LIST, IMAGE, etc.),
    # each value is a dict keyed by subject name (HostSystem, etc.),
    # each subject value is a list of view objects.
    if ($grouped -is [PSCustomObject]) {
        foreach ($typeProp in $grouped.PSObject.Properties) {
            $subjectMap = $typeProp.Value
            if ($subjectMap -is [PSCustomObject]) {
                foreach ($subjectProp in $subjectMap.PSObject.Properties) {
                    $viewList = $subjectProp.Value
                    if ($viewList -is [System.Array]) {
                        foreach ($v in $viewList) { $allViews.Add($v) }
                    } else {
                        # Residual else (#124): warn and continue, never abort.
                        # Recon could not observe an empty subject list on a
                        # live instance (the endpoint ignores all filters), so
                        # a hard refusal here would guess in the dangerous
                        # direction and could block every uninstall.  Name the
                        # shape, make no claim about what it means, keep going.
                        $shape = if ($null -eq $viewList) { "null" } else { $viewList.GetType().Name }
                        Write-Warn ("view subject '$($subjectProp.Name)' under view type " +
                            "'$($typeProp.Name)' came back in an unrecognised shape " +
                            "($shape); continuing, but content may be under-reported")
                    }
                }
            } else {
                # Residual else (#124): same warn-and-continue reasoning as the
                # subject-list branch above.  This value is one view TYPE's
                # subject map; dropping it silently under-reports every view of
                # that type, and refusing would abort the entire uninstall.
                $shape = if ($null -eq $subjectMap) { "null" } else { $subjectMap.GetType().Name }
                Write-Warn ("view type '$($typeProp.Name)' came back in an unrecognised " +
                    "shape ($shape); continuing, but content may be under-reported")
            }
        }
    } else {
        # The residual else, and it must not carry a confident sentence.
        # -RequireResult closes absent, null, and empty-envelope.  It does NOT
        # close WRONG SHAPE: a present result that is a string, a bool, or an
        # array falls straight through the -is test above, and without this
        # branch Get-AllViews would return an empty list.  Uninstall-Views then
        # prints "View not found (already removed?)" about views that are
        # still on the instance -- the exact sentence
        # knowledge/lessons/unenumerated-exit-status-is-not-a-verdict.md lists
        # as an instance of this defect.  An unenumerated shape is unknown, and
        # unknown is never the reassuring branch.
        $shape = if ($null -eq $grouped) { "null" } else { $grouped.GetType().Name }
        Write-Fail ("View list failed: the UI API returned a result of an " +
            "unrecognised shape ($shape, expected an object keyed by view " +
            "type); refusing to treat that as an empty view list")
    }
    return $allViews
}

function Remove-View {
    param([string]$ViewId, [string]$ViewName)
    $tid = Get-NextTid
    # data shape: array containing one dict; viewDefIds is a JSON-stringified
    # array of {id, name} objects. Sending a bare UUID (old shape) crashes the
    # server handler and returns type:exception "Internal server error."
    # See knowledge/context/api-surface/dashboard_delete_api.md section 2026-04-11 update.
    $innerJson = ConvertTo-Json @(@{ id = $ViewId; name = $ViewName }) -Compress
    $result = Invoke-ExtDirect -Calls @(@{
        action = "viewServiceController"
        method = "deleteView"
        data   = @(@{ viewDefIds = $innerJson })
        type   = "rpc"
        tid    = $tid
    })
    # No -Fatal: Uninstall-Views catches this and downgrades it to a per-view
    # warning so one undeletable view does not abandon the rest of the
    # uninstall.  No -RequireResult: the result payload is discarded, and
    # demanding one would invent a failure on a working path (#116).
    $null = Get-ExtDirectResult -Response $result -What "deleteView $ViewId"
}

function Get-AllReports {
    $tid = Get-NextTid
    $result = Invoke-ExtDirect -Calls @(@{
        action = "reportServiceController"
        method = "getReportDefinitionThumbnails"
        data   = @(@{
            contentFilter   = @{ isTenant = $false }
            resourceContext = $null
            page            = 1
            start           = 0
            limit           = 500
            sort            = @(@{ property = "creationTime"; direction = "DESC" })
        })
        type   = "rpc"
        tid    = $tid
    })
    # -RequireResult: same reasoning as Get-AllViews -- this feeds
    # Uninstall-Reports' name->id map (#116).
    $raw = Get-ExtDirectResult -Response $result -What "Report list" -Fatal -RequireResult
    # getReportDefinitionThumbnails returns:
    #   {"records":[...], "total":N, "metaData":{...}, "success":true}
    if ($raw -is [System.Array]) { return $raw }
    foreach ($key in @("records","data","items","reportDefinitions","reports")) {
        # PSObject.Properties probe is StrictMode-safe; dot-notation throws on missing key.
        $keyProp = $raw.PSObject.Properties[$key]
        if ($keyProp) {
            $val = $keyProp.Value
            if ($null -ne $val -and $val -is [System.Array]) { return $val }
        }
    }
    # Fallback: flatten any array properties one level deep
    $items = [System.Collections.Generic.List[object]]::new()
    if ($raw -is [PSCustomObject]) {
        $sawArrayProp = $false
        foreach ($prop in $raw.PSObject.Properties) {
            if ($prop.Value -is [System.Array]) {
                $sawArrayProp = $true
                foreach ($item in $prop.Value) { $items.Add($item) }
            }
        }
        if (-not $sawArrayProp) {
            # Residual else (#124): an object with none of the recognised keys
            # and no array-valued property at all.  The one observed honest
            # empty case carries records:[] and returns above, so this shape is
            # unenumerated; but the production filter's empty case has not been
            # observed, so returning the empty list with a warning beats a hard
            # refusal that would abort the entire uninstall.  Name what was
            # seen, claim nothing about what it means.
            $keyNames = @($raw.PSObject.Properties | ForEach-Object { $_.Name }) -join ", "
            Write-Warn ("report list came back in an unrecognised shape (object with " +
                "keys: $keyNames; none recognised, none array-valued); " +
                "continuing, but content may be under-reported")
        }
    } else {
        # Same residual-else defect as Get-AllViews, one function over.  A
        # string or bool result reaches here (a bare array already returned
        # above, which is a legitimate shape), and returning the empty $items
        # would make Uninstall-Reports claim "already removed?" about reports
        # that are still there.
        $shape = if ($null -eq $raw) { "null" } else { $raw.GetType().Name }
        Write-Fail ("Report list failed: the UI API returned a result of an " +
            "unrecognised shape ($shape, expected an object or an array); " +
            "refusing to treat that as an empty report list")
    }
    return $items
}

function Remove-Reports {
    param([object[]]$Reports)
    $tid = Get-NextTid
    # data shape: BARE DICT (not array), reportDefIds is a JSON-stringified
    # array of {id, name} objects. This differs from deleteView which wraps
    # data in an array. See knowledge/context/api-surface/dashboard_delete_api.md section 2026-04-11 update.
    $innerJson = ConvertTo-Json @($Reports | ForEach-Object {
        @{ id = $_.Uuid; name = $_.Name }
    }) -Compress
    $result = Invoke-ExtDirect -Calls @(@{
        action = "reportServiceController"
        method = "deleteReportDefinitions"
        data   = @{ reportDefIds = $innerJson }
        type   = "rpc"
        tid    = $tid
    })
    # No -Fatal / no -RequireResult: same reasoning as Remove-View (#116).
    $null = Get-ExtDirectResult -Response $result -What "deleteReportDefinitions"
}

# ---------------------------------------------------------------------------
# Content type registry (PowerShell)
#
# Each hashtable entry describes one content type.  The install and uninstall
# flows iterate this registry rather than containing hard-coded if/elif chains.
# To add a new content type, add an entry here.  No other changes required.
#
# Entry keys:
#   ContentType     string   key in manifest content map (for uninstall names)
#   ManifestKey     string   key in manifest.content (for install detection; $null = uninstall-only)
#   AlsoKeys        string[] optional: more keys, any of which also runs the step (Test-BundleRunsEntry)
#   InstallLabel    string   human-readable step description for install
#   InstallFn       string   name of a function to call for install (or $null)
#   InstallOrder    number   sorted numerically, lower runs first during install
#   UninstallLabel  string   human-readable step description for uninstall
#   UninstallFn     string   name of a function to call for uninstall (or $null)
#   UninstallOrder  number   sorted numerically, lower runs first during uninstall
#   NeedsUi        bool     true = requires Start-UISession before running
# ---------------------------------------------------------------------------

# Install order (Sort-Object on InstallOrder; list position is not the order):
# supermetrics 1, customgroups 1.5, views+dashboards 2, sm_enable 3,
# builtin_metric_enables 3.5, reports 5, symptoms 6, alerts 7. install.py must
# match (tests/test_installer_install_order.py).
$script:ContentRegistry = @(
    @{
        ContentType    = "supermetrics"
        ManifestKey    = "supermetrics"
        InstallLabel   = "Importing super metrics..."
        InstallFn      = "Install-Supermetrics"
        InstallOrder   = 1
        UninstallLabel = "Deleting super metric(s)..."
        UninstallFn    = "Uninstall-Supermetrics"
        UninstallOrder = 40
        NeedsUi        = $false
    },
    @{
        ContentType    = "views_and_dashboards"
        ManifestKey    = "dashboards"
        # Or by views alone: a bundle with views and no dashboard.
        AlsoKeys       = @("views")
        InstallLabel   = "Importing view + dashboard..."
        InstallFn      = "Install-Dashboard"
        InstallOrder   = 2
        UninstallLabel = $null
        UninstallFn    = $null
        UninstallOrder = $null
        NeedsUi        = $false
    },
    @{
        ContentType    = "sm_enable"
        ManifestKey    = "supermetrics"
        InstallLabel   = "Enabling super metrics on Default Policy..."
        InstallFn      = "Install-SmEnable"
        InstallOrder   = 3
        UninstallLabel = $null
        UninstallFn    = $null
        UninstallOrder = $null
        NeedsUi        = $false
    },
    @{
        ContentType    = "builtin_metric_enables"
        ManifestKey    = "builtin_metric_enables"
        InstallLabel   = "Enabling built-in metric(s) on Default Policy..."
        InstallFn      = "Install-BuiltinMetricEnables"
        InstallOrder   = 3.5
        # Uninstall does NOT disable built-in metrics (Default Policy is shared state).
        # The note function prints a reminder without modifying the policy.
        UninstallLabel = "Noting built-in metric(s) enabled by this bundle..."
        UninstallFn    = "Uninstall-BuiltinMetricEnablesNote"
        UninstallOrder = 45
        NeedsUi        = $false
    },
    @{
        ContentType    = "customgroups"
        ManifestKey    = "customgroups"
        InstallLabel   = "Upserting custom group(s)..."
        InstallFn      = "Install-CustomGroups"
        # 1.5: after super metrics (1), which a group rule may reference, and
        # BEFORE dashboards (2). A View widget pinned to a helper custom group
        # binds the pin by display name at dashboard import, so the group must
        # already exist or the dashboard stays deferred (#302). Matches the
        # factory syncer, which creates groups first.
        InstallOrder   = 1.5
        UninstallLabel = "Deleting custom group(s)..."
        UninstallFn    = "Uninstall-CustomGroups"
        # 38: before super metrics (40), the reverse of install, as the
        # factory syncer uninstalls (reverse sync_order).
        UninstallOrder = 38
        NeedsUi        = $false
    },
    @{
        ContentType    = "reports"
        ManifestKey    = "reports"
        InstallLabel   = "Importing report definition(s)..."
        InstallFn      = "Install-Reports"
        InstallOrder   = 5
        UninstallLabel = $null
        UninstallFn    = $null
        UninstallOrder = $null
        NeedsUi        = $false
        # Uninstall handled by the uninstall-only "reports" entry below.
    },
    @{
        ContentType    = "symptoms"
        ManifestKey    = "symptoms"
        InstallLabel   = "Upserting symptom definition(s)..."
        InstallFn      = "Install-Symptoms"
        InstallOrder   = 6
        UninstallLabel = "Deleting symptom definition(s)..."
        UninstallFn    = "Uninstall-Symptoms"
        UninstallOrder = 55
        NeedsUi        = $false
    },
    @{
        ContentType    = "alerts"
        ManifestKey    = "alerts"
        # Or by recommendations alone: they install in this step, before the
        # alerts that attach them (issue #393).
        AlsoKeys       = @("recommendations")
        InstallLabel   = "Upserting alert definition(s)..."
        InstallFn      = "Install-Alerts"
        InstallOrder   = 7
        UninstallLabel = "Deleting alert definition(s)..."
        UninstallFn    = "Uninstall-Alerts"
        UninstallOrder = 35
        NeedsUi        = $false
    },
    @{
        ContentType    = "recommendations"
        ManifestKey    = $null    # uninstall-only; installed by the alerts step
        InstallLabel   = $null
        InstallFn      = $null
        InstallOrder   = $null
        UninstallLabel = "Deleting recommendation(s)..."
        UninstallFn    = "Uninstall-Recommendations"
        # 36: straight after the alerts (35) that used them; the instance
        # refuses a recommendation an alert still uses.
        UninstallOrder = 36
        NeedsUi        = $false
    },
    # Uninstall-only entries for dashboards, reports, and views.
    # Order: dashboards first (10), then reports (15, since reports reference views),
    # then views (20). All require the admin UI session via SPA Ext.Direct.
    @{
        ContentType    = "dashboards"
        ManifestKey    = $null
        InstallLabel   = $null
        InstallFn      = $null
        InstallOrder   = $null
        UninstallLabel = "Deleting dashboard(s)..."
        UninstallFn    = "Uninstall-Dashboards"
        UninstallOrder = 10
        NeedsUi        = $true
    },
    @{
        ContentType    = "reports"
        ManifestKey    = $null
        InstallLabel   = $null
        InstallFn      = $null
        InstallOrder   = $null
        UninstallLabel = "Deleting report definition(s)..."
        UninstallFn    = "Uninstall-Reports"
        UninstallOrder = 15
        NeedsUi        = $true
    },
    @{
        ContentType    = "views"
        ManifestKey    = $null
        InstallLabel   = $null
        InstallFn      = $null
        InstallOrder   = $null
        UninstallLabel = "Deleting view(s)..."
        UninstallFn    = "Uninstall-Views"
        UninstallOrder = 20
        NeedsUi        = $true
    }
)

# ---------------------------------------------------------------------------
# Per-type install functions (called by the registry loop)
# ---------------------------------------------------------------------------

function Install-Supermetrics($Ctx) {
    $smFile = Join-Path $Ctx.BundleDir $Ctx.Manifest.content.supermetrics.file
    $smDict = Load-JsonFile $smFile
    $smZip = New-SmZip -SmDict $smDict -Marker $Ctx.Marker -OwnerId $Ctx.OwnerId
    $importResult = Import-ContentZip -ZipBytes $smZip -Label "super metrics"

    # Ghost-state recovery, ported from install.py:_install_supermetrics.  The
    # drift this closes: the Python installer self-heals here and the
    # PowerShell one did not, so a Windows operator got a clean-looking install
    # whose SMs are readable by id but invisible to list and assign.
    # See Get-SmGhostStateSkipCount for why this is SUPER_METRICS only.
    $ghostSkipped = Get-SmGhostStateSkipCount -Result $importResult
    if ($ghostSkipped -gt 0) {
        Write-Host ("    [ghost-state recovery] $ghostSkipped SM(s) skipped on first " +
            "import, retrying to re-register in SM catalog...")
        $importResult = Import-ContentZip -ZipBytes $smZip -Label "super metrics (retry)"
    }

    $smCount = @($smDict.PSObject.Properties.Name).Count
    $short = Add-ImportShortfalls -Ctx $Ctx -Result $importResult -Sent @{ "SUPER_METRICS" = $smCount }
    if ($short -contains "SUPER_METRICS") { return }
    # OK only from the result's own count, and only when the shape table says so.
    $v = Get-ImportTypeVerdict -Result $importResult -ContentType "SUPER_METRICS" -Sent $smCount `
        -LicenseHint (Get-CtxLicenseHint $Ctx)
    $null = Add-ImportVerdict -Ctx $Ctx -Verdict $v -OkText "Imported {n} super metric(s)"
}

function Install-Dashboard($Ctx) {
    # A bundle with views and no dashboard imports its views alone, in the
    # same zip shape less the dashboard members (install.py does the same).
    # Before 2026-12-14 this step ran only on the dashboards key, so such a
    # bundle imported nothing and said it had.
    $dashJson = ""
    $dashProp = $Ctx.Manifest.content.PSObject.Properties["dashboards"]
    if ($dashProp -and $dashProp.Value) {
        $dashFile = Join-Path $Ctx.BundleDir $dashProp.Value.file
        $dashJson = Load-RawTextFile $dashFile
    }

    $viewsXml = ""
    $viewsProp = $Ctx.Manifest.content.PSObject.Properties["views"]
    if ($viewsProp -and $viewsProp.Value) {
        $viewsFile = Join-Path $Ctx.BundleDir $viewsProp.Value.file
        if (Test-Path -LiteralPath $viewsFile) { $viewsXml = Load-RawTextFile $viewsFile }
    }

    $dashIds = @()
    if ($dashJson) { $dashIds = Get-DashboardIds -DashJson $dashJson -OwnerId $Ctx.OwnerId }
    # The true count: configuration.json's "views" is what the server reports
    # as VIEW_DEFINITIONS total (measured, 2026-12-14 re-import note).  It was
    # 1 whatever the bundle carried.  The dashboards count stays 1: its effect
    # on DASHBOARDS total is unmeasured.  Same as install.py.
    $nViews = 0
    if ($viewsXml) {
        $nViews = Get-ViewDefCount -ViewsXml $viewsXml
        if ($nViews -lt 1) { $nViews = 1 }
    }
    $dashZip = New-DashboardZip -ViewsXml $viewsXml -DashJson $dashJson -Marker $Ctx.Marker `
        -OwnerId $Ctx.OwnerId -NViews $nViews -NDashboards 1 -DashboardIds $dashIds
    $importLabel = if ($dashJson) { "dashboard + view" } else { "views" }
    $importResult = Import-ContentZip -ZipBytes $dashZip -Label $importLabel

    # A FINISHED import that imported nothing and skipped everything did not
    # put this run's content on the instance (the dashboard may be the old
    # one, or absent).  Previously only the top-level state was consulted, so this was reported
    # as a clean install.
    #
    # Attribution is PER CONTENT TYPE.  This zip always carries two of them,
    # so flagging the dashboard because the co-shipped view was skipped (or
    # vice versa) would be a false statement contradicted by the same
    # envelope.  Each type gets its own line, and the type that imported
    # normally still gets its success line.
    $flagged = Get-AllSkippedSummaries -Result $importResult -ContentTypes @("DASHBOARDS", "VIEW_DEFINITIONS")
    # Counters short of total are an error (exit 2): a dashboards batch lost
    # to an unknown widget type reports imported=skipped=failed=0, which the
    # all-skipped advisory below does not see.
    $short = Add-ImportShortfalls -Ctx $Ctx -Result $importResult `
        -Sent @{ "VIEW_DEFINITIONS" = (Get-ViewDefCount -ViewsXml $viewsXml) }
    # Not "the existing dashboard was NOT updated": under the owner-mapping
    # cause the dashboard was never created, and this import sends
    # force=true, so the create-only cause does not apply.  Same text as
    # install.py and the factory's skipped_import_advice.
    $dashSkipTail = (" " +
        "This import sent force=true, so the create-only cause " +
        "(force=false, which leaves an existing dashboard as it was) does " +
        "not apply. The one demonstrated cause under force=true is an owner" +
        " in usermappings.json that maps to no user on the target; the " +
        "dashboard was then never created. Look in view-bridge.log for " +
        "'restoreData failed to map Dashboard. File: <ownerId>' and check " +
        "whether the dashboard exists on the instance. Without that log " +
        "line the skip is unexplained: report it with the import envelope.")
    $viewSkipTail = (" " +
        "This import sent force=true, so the create-only cause " +
        "(force=false, which leaves an existing view as it was) does not " +
        "apply, and an unmapped owner skips dashboards, not views. A view " +
        "skip under force=true is unexplained: check whether the view " +
        "exists on the instance and holds this version, and report the skip" +
        " with the import envelope.")

    if ($dashJson -and ($short -contains "DASHBOARDS")) {
        # The by-id existence check at the end of the run names the absent
        # dashboards.
        if ($Ctx.ContainsKey("ImportedDashboards") -and $null -ne $Ctx["ImportedDashboards"]) {
            foreach ($pair in (Get-DashboardIdNames -DashJson $dashJson -OwnerId $Ctx.OwnerId)) {
                $Ctx["ImportedDashboards"].Add($pair)
            }
        }
    }
    if (-not $dashJson) {
        # No dashboard was sent: nothing to report for DASHBOARDS.
    } elseif ($flagged.ContainsKey("DASHBOARDS")) {
        $counts = $flagged["DASHBOARDS"]
        $dashNames = Get-DashboardAdvisoryNames -DashJson $dashJson -OwnerId $Ctx.OwnerId
        $named = if ($dashNames.Count -gt 0) { $dashNames -join ", " } else { "dashboard" }
        $advisory = ("Import changed no dashboards (DASHBOARDS imported=$($counts.Imported) " +
            "skipped=$($counts.Skipped)): " +
            "$named." + $dashSkipTail)
        Write-Warn $advisory
        $Ctx.Advisories.Add($advisory)
    } elseif (-not ($short -contains "DASHBOARDS")) {
        # OK only from the result's own count, and only when it equals total.
        $v = Get-ImportTypeVerdict -Result $importResult -ContentType "DASHBOARDS" -Sent @($dashIds).Count `
            -LicenseHint (Get-CtxLicenseHint $Ctx)
        if ($v.Verdict -ceq "ok" -and $nViews -gt 0 -and ($short -contains "VIEW_DEFINITIONS")) {
            # The dashboards imported, the views shipped with them did not:
            # not a clean success (their view widgets stay empty).
            $message = Get-ViewsNotImportedMessage -NDashboards $v.Imported `
                -ViewNames (Get-ViewAdvisoryNames -ViewsXml $viewsXml)
            Write-Warn $message
            $Ctx.Advisories.Add($message)
        } else {
            $null = Add-ImportVerdict -Ctx $Ctx -Verdict $v -OkText "Imported {n} dashboard(s)"
        }
        # Post-import materialization check (#255) runs once at the end of
        # the run.  A dashboard the import skipped is not what this run put on
        # the instance, so it is not checked (same rule as install.py).
        if ($Ctx.ContainsKey("ImportedDashboards") -and $null -ne $Ctx["ImportedDashboards"]) {
            foreach ($pair in (Get-DashboardIdNames -DashJson $dashJson -OwnerId $Ctx.OwnerId)) {
                $Ctx["ImportedDashboards"].Add($pair)
            }
        }
    }

    if ($nViews -gt 0 -and -not ($short -contains "VIEW_DEFINITIONS")) {
        if ($flagged.ContainsKey("VIEW_DEFINITIONS")) {
            $counts = $flagged["VIEW_DEFINITIONS"]
            $viewNames = Get-ViewAdvisoryNames -ViewsXml $viewsXml
            $named = if ($viewNames.Count -gt 0) { $viewNames -join ", " } else { "view(s)" }
            $advisory = ("Import changed no views (VIEW_DEFINITIONS imported=$($counts.Imported) " +
                "skipped=$($counts.Skipped)): " +
                "$named." + $viewSkipTail)
            Write-Warn $advisory
            $Ctx.Advisories.Add($advisory)
        } else {
            $v = Get-ImportTypeVerdict -Result $importResult -ContentType "VIEW_DEFINITIONS" `
                -Sent (Get-ViewDefCount -ViewsXml $viewsXml) -LicenseHint (Get-CtxLicenseHint $Ctx)
            $null = Add-ImportVerdict -Ctx $Ctx -Verdict $v -OkText "Imported {n} view(s)"
        }
    }

    # Deliberately NOT added to $Ctx.Warnings: that list drives exit 2, and
    # this class of finding must not fail an install that genuinely succeeded.
    # Advisories print as a trailer in BOTH summary branches instead, so the
    # operator's last line is never an unqualified "all successful" over a
    # warning saying content was not updated.
}

function Install-SmEnable($Ctx) {
    if ($SkipEnable) {
        Write-Host "  (-SkipEnable set: skipping)"
        return
    }
    $smFile = Join-Path $Ctx.BundleDir $Ctx.Manifest.content.supermetrics.file
    $smDict = Load-JsonFile $smFile
    # smDict is keyed by UUID: {uuid: {name, formula, description, unitId, resourceKinds}}
    $smMeta = @($smDict.PSObject.Properties | ForEach-Object { $_.Value })
    $names = @($smMeta | ForEach-Object { $_.name })
    $smResolveAttempts = 3; $smResolveDelay = 5
    $serverIds = @{}
    for ($attempt = 1; $attempt -le $smResolveAttempts; $attempt++) {
        $serverIds = Get-SupermetricsByName -Names $names
        $missing = @($names | Where-Object { -not $serverIds.ContainsKey($_) })
        if ($missing.Count -eq 0) { break }
        if ($attempt -lt $smResolveAttempts) {
            Write-Host "    [resolve $attempt/$smResolveAttempts] $($missing.Count) SM(s) not queryable yet, waiting ${smResolveDelay}s..."
            Start-Sleep -Seconds $smResolveDelay
        }
    }
    # Build unverified map: {server_id -> @{Name; ResourceKinds}}
    $unverified = @{}
    foreach ($sm in $smMeta) {
        $smName = $sm.name
        $smId = $serverIds[$smName]
        if (-not $smId) {
            $warn = "Could not resolve ID for '$smName' -- skipping enable"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
            continue
        }
        $unverified[$smId] = @{ Name = $smName; ResourceKinds = $sm.resourceKinds }
    }

    if ($unverified.Count -eq 0) { return }

    $smEnableAttempts = 3
    $smEnableVerifyDelay = 2
    $policyId = Get-DefaultPolicyId

    for ($attempt = 1; $attempt -le $smEnableAttempts; $attempt++) {
        # Assign all unverified
        $assignErrors = @{}
        foreach ($smId in @($unverified.Keys)) {
            $entry = $unverified[$smId]
            try {
                Enable-SupermetricOnDefaultPolicy -SmId $smId -SmName $entry.Name `
                    -ResourceKinds $entry.ResourceKinds -PolicyId $policyId
            } catch {
                $assignErrors[$smId] = $_.ToString()
            }
        }

        Start-Sleep -Seconds $smEnableVerifyDelay

        # Export + verify
        $verifyFailed = $false
        try {
            $policyXml = Export-DefaultPolicyXml -PolicyId $policyId
            $status = Test-SupermetricsEnabled -PolicyXml $policyXml -SmIds @($unverified.Keys)
        } catch {
            Write-Warn "Policy export failed on attempt ${attempt}: $_"
            if ($attempt -lt $smEnableAttempts) { continue }
            foreach ($smId in @($unverified.Keys)) {
                $warn = "Enable FAILED for '$($unverified[$smId].Name)': could not verify"
                Write-Warn $warn
                $Ctx.Warnings.Add($warn)
            }
            $verifyFailed = $true
            break
        }

        # Partition results
        $stillPending = @{}
        foreach ($smId in @($unverified.Keys)) {
            $entry = $unverified[$smId]
            if ($assignErrors.ContainsKey($smId)) {
                $warn = $assignErrors[$smId]
                Write-Warn $warn
                $Ctx.Warnings.Add($warn)
            } elseif ($status[$smId]) {
                Write-Ok "Enabled: $($entry.Name)"
            } else {
                if ($attempt -lt $smEnableAttempts) {
                    $stillPending[$smId] = $entry
                } else {
                    $warn = "Enable FAILED for '$($entry.Name)': assign returned 200 but SM not in Default Policy after $smEnableAttempts attempts"
                    Write-Warn $warn
                    $Ctx.Warnings.Add($warn)
                }
            }
        }

        $unverified = $stillPending
        if ($unverified.Count -eq 0) { break }
        Write-Host "    [enable-verify $attempt/$smEnableAttempts] $($unverified.Count) SM(s) not verified, retrying..."
    }
}

function Install-BuiltinMetricEnables($Ctx) {
    if ($SkipEnable) {
        Write-Host "  (-SkipEnable set: skipping)"
        return
    }
    $bmeProp = $Ctx.Manifest.content.PSObject.Properties["builtin_metric_enables"]
    if (-not $bmeProp) { return }
    $bmeSection = $bmeProp.Value
    if (-not $bmeSection -or -not $bmeSection.items) { return }
    $items = @($bmeSection.items)
    if ($items.Count -eq 0) { return }

    $entries = [System.Collections.Generic.List[object]]::new()
    foreach ($item in $items) {
        $ak = $item.adapter_kind
        $rk = $item.resource_kind
        $mk = $item.metric_key
        if (-not $ak -or -not $rk -or -not $mk) {
            Write-Warn "Skipping malformed builtin_metric_enables entry: $($item | ConvertTo-Json -Compress)"
            continue
        }
        $entries.Add(@{ adapter_kind = $ak; resource_kind = $rk; metric_key = $mk })
    }
    if ($entries.Count -eq 0) { return }

    $policyId = Get-DefaultPolicyId
    try {
        $alreadyEnabled = Enable-BuiltinMetricsOnDefaultPolicy -Entries @($entries) -PolicyId $policyId
    } catch {
        $warn = "Built-in metric enable failed: $_"
        Write-Warn $warn
        $Ctx.Warnings.Add($warn)
        return
    }

    foreach ($entry in $entries) {
        $mk = $entry.metric_key
        $ak = $entry.adapter_kind
        $rk = $entry.resource_kind
        if ($alreadyEnabled.Contains($mk)) {
            Write-Ok "Already enabled: $ak/$rk $mk"
        } else {
            Write-Ok "Enabled: $ak/$rk $mk"
        }
    }
}

function Uninstall-BuiltinMetricEnablesNote($Ctx) {
    # Built-in metric enables are NOT reversed on uninstall (Default Policy is
    # shared state).  This function prints a note so operators can decide if
    # they want to disable the metrics manually via the UI.
    $bmeProp = $Ctx.Manifest.content.PSObject.Properties["builtin_metric_enables"]
    if (-not $bmeProp) { return }
    $bmeSection = $bmeProp.Value
    if (-not $bmeSection -or -not $bmeSection.items) { return }
    $items = @($bmeSection.items)
    if ($items.Count -eq 0) { return }
    Write-Host "  NOTE: the following built-in metrics were enabled by this bundle and"
    Write-Host "  remain enabled in the Default Policy (policy is shared state):"
    foreach ($item in $items) {
        $ak = $item.adapter_kind
        $rk = $item.resource_kind
        $mk = $item.metric_key
        $reason = $item.reason
        $suffix = if ($reason) { "  # $reason" } else { "" }
        Write-Host "    $ak/$rk $mk$suffix"
    }
    Write-Host "  To disable, edit the Default Policy in the VCF Ops UI."
}

function Install-CustomGroups($Ctx) {
    $cgFile = Join-Path $Ctx.BundleDir $Ctx.Manifest.content.customgroups.file
    $cgData = Load-JsonFile $cgFile
    if ($cgData -isnot [System.Array]) { $cgData = @($cgData) }
    foreach ($cg in $cgData) {
        $cgName = $cg.resourceKey.name
        Upsert-CustomGroup -Payload $cg
        Write-Ok "Upserted: $cgName"
    }
}

function Install-Reports($Ctx) {
    $entry = $Ctx.Manifest.content.reports
    $reportsFile = Join-Path $Ctx.BundleDir $entry.file
    $reportsXml = Load-RawTextFile $reportsFile
    # Report feature floors (issue #369): the version the preflight read, or
    # read here when no preflight ran; omissions are printed and listed in
    # the attention trailer, never silent.
    if (Test-ReportsHaveFeatures $entry) {
        $read = $Ctx["ReportFeatureVersion"]
        $preflighted = ($null -ne $read -and $read.Read)
        $version = if ($preflighted) { $read.Version } else { Get-OpsVersion }
        $plan = Get-ReportFeaturePlan -Entry $entry -ReportsXml $reportsXml -Version $version
        if ($plan.Refusal) {
            $warn = "Reports not imported: " + $plan.Refusal
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
            return
        }
        if ($plan.Warning -and -not $preflighted) { Write-Warn $plan.Warning }
        foreach ($note in $plan.Notes) {
            Write-Host "  NOTE  $note"
            if ($null -ne $Ctx["Advisories"]) { $Ctx.Advisories.Add($note) }
        }
        $reportsXml = $plan.Xml
    }
    $reportsZip = New-ReportsZip -ReportsXml $reportsXml -Marker $Ctx.Marker -OwnerId $Ctx.OwnerId
    $importResult = Import-ContentZip -ZipBytes $reportsZip -Label "reports"
    $nReports = ([regex]::Matches($reportsXml, "<ReportDef ")).Count
    $short = Add-ImportShortfalls -Ctx $Ctx -Result $importResult -Sent @{ "REPORT_DEFINITIONS" = $nReports }
    if ($short -contains "REPORT_DEFINITIONS") { return }
    # OK only from the result's own count, compared with the count sent.
    $v = Get-ImportTypeVerdict -Result $importResult -ContentType "REPORT_DEFINITIONS" -Sent $nReports `
        -LicenseHint (Get-CtxLicenseHint $Ctx)
    $null = Add-ImportVerdict -Ctx $Ctx -Verdict $v -OkText "Imported {n} report definition(s)"
    # Note: report uninstall (like dashboard and view uninstall) requires the
    # admin UI session via the SPA Ext.Direct path. Run --uninstall as admin.
}

function Install-Symptoms($Ctx) {
    $symFile = Join-Path $Ctx.BundleDir $Ctx.Manifest.content.symptoms.file
    $symptoms = Load-JsonFile $symFile
    foreach ($payload in $symptoms) {
        $name = $payload.name
        # Find existing by name
        $existing = $null
        $page = 0; $pageSize = 1000
        :outer do {
            $r = Invoke-Api -Method GET -Path "/api/symptomdefinitions" -Query @{ page = "$page"; pageSize = "$pageSize" }
            # Chooses between updating the existing symptom and creating a
            # new one, so an empty-on-error result creates a DUPLICATE by name.
            #
            # Sequence, stated precisely because it is easy to get wrong: on
            # main this loop THREW under StrictMode (both on an error envelope
            # and on a 200 missing the member).  The #109 sweep turned that
            # crash into a silent duplicate-create.  This guard turns it into a
            # refusal.  Net against main it is crash -> sentence; there was
            # never a window where main created duplicates here.
            #
            # BOUNDARY, deliberately left as-is: a 200 carrying
            # "symptomDefinitions": null still falls through to create, exactly
            # as on main.  null and [] both legitimately mean "empty instance",
            # so refusing on either would break first install on a clean box.
            # Only a non-200 is treated as "we do not know".
            Assert-LookupOk -Response $r -What "Symptom lookup for '$name'"
            foreach ($sd in (Get-PropList $r "symptomDefinitions")) {
                if ($null -eq $sd) { continue }
                if ((Get-PropValue $sd "name") -eq $name) { $existing = $sd; break outer }
            }
            $total = Get-PageTotalCount $r
            $page++
        } while (($page * $pageSize) -lt $total)

        if ($existing) {
            $payload | Add-Member -NotePropertyName "id" -NotePropertyValue (Get-PropValue $existing "id") -Force
            $r = Invoke-Api -Method PUT -Path "/api/symptomdefinitions" -Body $payload
            Write-Ok "Updated: $name"
        } else {
            $r = Invoke-Api -Method POST -Path "/api/symptomdefinitions" -Body $payload
            Write-Ok "Created: $name"
        }
    }
}

# ---------------------------------------------------------------------------
# Deliberately-left items (exit 3), shared by the uninstall steps
# ---------------------------------------------------------------------------

function Write-Kept($Ctx, [string]$Msg) {
    # install.py _kept: an uninstall line for an item left on the instance on
    # purpose (still used by other content, or not this bundle's to delete).
    # Not a failure: the run exits 3 when nothing failed and something was kept.
    Write-Host "  KEPT  $Msg"
    if ($null -eq $Ctx["Kept"]) { $Ctx["Kept"] = [System.Collections.Generic.List[string]]::new() }
    $Ctx["Kept"].Add($Msg)
}

function Test-FactoryName {
    param($Name)
    # install.py _is_factory_name: either spelling of the factory name prefix.
    if (-not ($Name -is [string])) { return $false }
    return ($Name.StartsWith("[VCF CF] ", [System.StringComparison]::Ordinal) -or
            $Name.StartsWith("[VCF Content Factory]", [System.StringComparison]::Ordinal))
}

function New-OrdinalTable {
    # A case-sensitive hashtable: names and keys compare as install.py's
    # dict and set do (a PowerShell @{} is case-insensitive).
    return (New-Object System.Collections.Hashtable ([System.StringComparer]::Ordinal))
}

function Invoke-ApiText {
    param([string]$Method, [string]$Path, [object]$Body = $null)
    # One Suite API call whose status and answer text are both read:
    # @{ Status; Text }.  Invoke-Api keeps no error body on PowerShell 7 (its
    # exception carries no response stream there), and the recommendation
    # delete is decided by the text of a 500.  Status 0: no HTTP answer.
    $params = @{
        Method          = $Method
        Uri             = "$script:BaseUrl$Path"
        Headers         = @{ "Accept" = "application/json"; "Content-Type" = "application/json" }
        UseBasicParsing = $true
    }
    if ($script:Token) { $params.Headers["Authorization"] = "vRealizeOpsToken $script:Token" }
    if ($null -ne $Body) {
        # Bytes, not a string: Windows PowerShell 5.1 sends a string body in
        # ISO-8859-1, which mangles a non-ASCII alert name.
        $params["Body"] = [System.Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 20 -Compress))
    }
    if ($PSVersionTable.PSVersion.Major -ge 6) {
        $params["SkipHttpErrorCheck"] = $true
        if ($SkipSslVerify) { $params["SkipCertificateCheck"] = $true }
    }
    try {
        $r = Invoke-WebRequest @params
        return @{ Status = [int]$r.StatusCode; Text = [string]$r.Content }
    } catch {
        $err = $_
        $status = 0
        $text = ""
        $respProp = $err.Exception.PSObject.Properties["Response"]
        if ($null -ne $respProp -and $null -ne $respProp.Value) {
            try { $status = [int]$respProp.Value.StatusCode } catch { $status = 0 }
            if ($null -ne $err.ErrorDetails -and $err.ErrorDetails.Message) {
                $text = [string]$err.ErrorDetails.Message
            } else {
                try {
                    $reader = New-Object System.IO.StreamReader($respProp.Value.GetResponseStream())
                    $text = $reader.ReadToEnd()
                } catch { $text = "" }
            }
        }
        if ($status -eq 0) { $text = [string]$err.Exception.Message }
        return @{ Status = $status; Text = $text }
    }
}

# ---------------------------------------------------------------------------
# Recommendations (issue #393)
#
# The mechanism "python3 -m vcfcf_alerts sync" uses, re-stated because this
# script ships standalone, and the same as install.py's: recommendations go in
# by content zip, which keeps the bundle's key and updates in place (REST POST
# refuses any id); the alert carries them in
# states[0].recommendationPriorityMap on POST and PUT, and a PUT replaces the
# attachment with exactly the map sent; each key and each attachment is read
# back.  Delete is never forced: a forced delete leaves a dangling key in
# every alert that used it.  Wire format:
# knowledge/context/wire-formats/recommendation_sync_wire_format.md.
# tests/test_install_recommendations.py pins this to install.py.
# ---------------------------------------------------------------------------
$script:RecContentType = "RECOMMENDATION_DEFINITIONS"
$script:RecMember = "recommendationdefs.xml"
$script:RecXmlHead = "<?xml version=`"1.0`" encoding=`"UTF-8`"?>`n<alertContent>`n    <Recommendations>`n"
$script:RecXmlTail = "    </Recommendations>`n</alertContent>`n"
$script:RecReferencedPattern = 'is referenced by Alert Definition\(s\)\s*\[\s*(.*?)\s*\]'

function Get-BundleRecommendations($Ctx) {
    # install.py _bundle_recommendations: the bundle's recommendations,
    # @{ key; name; xml } each (content/recommendations.json, written by the
    # bundle builder); empty when the bundle ships none.
    $out = [System.Collections.Generic.List[object]]::new()
    $content = Get-PropValue $Ctx.Manifest "content"
    $entry = Get-PropValue $content "recommendations"
    $rel = Get-PropValue $entry "file"
    if (-not $rel) { return ,$out.ToArray() }
    $path = Join-Path $Ctx.BundleDir $rel
    if (-not (Test-Path -LiteralPath $path)) { return ,$out.ToArray() }
    $data = Load-JsonFile $path
    foreach ($r in @($data)) {
        if ($null -eq $r) { continue }
        if ((Get-PropValue $r "key") -and (Get-PropValue $r "xml")) { $out.Add($r) }
    }
    return ,$out.ToArray()
}

function Get-RecommendationsXml {
    param($Recs)
    $sb = New-Object System.Text.StringBuilder
    $null = $sb.Append($script:RecXmlHead)
    foreach ($r in $Recs) {
        $null = $sb.Append("        " + ([string](Get-PropValue $r "xml")).Trim() + "`n")
    }
    $null = $sb.Append($script:RecXmlTail)
    return $sb.ToString()
}

function New-RecommendationsZip {
    param($Recs, [string]$Marker, [string]$OwnerId)
    # The content zip a recommendation import takes: the marker (owner
    # uuid), configuration.json with the count, and recommendationdefs.xml.
    $count = 0
    foreach ($r in $Recs) { $count++ }
    $entries = @{
        $Marker              = $OwnerId
        "configuration.json" = (@{ recommendations = $count; type = "CUSTOM" } | ConvertTo-Json -Compress)
    }
    $entries[$script:RecMember] = (Get-RecommendationsXml $Recs)
    return New-ZipBytes $entries
}

function Get-AlertPriorityMap {
    param($AlertData, $KnownKeys)
    # install.py _alert_priority_map: ordered key -> priority for an alert
    # payload's recommendations ([{name, priority, key}]).  Throws for a
    # reference the bundle does not define, a repeated key, or priorities
    # that do not start at 1 and run without a gap (the Suite API answers
    # 400 apiErrorCode 1501 for those); the caller skips the alert.
    # Ordered and case-sensitive, as install.py's dict is ([ordered]@{} is
    # case-insensitive: two keys differing only in case would collapse).
    $out = New-Object System.Collections.Specialized.OrderedDictionary ([System.StringComparer]::Ordinal)
    $seen = New-OrdinalTable
    foreach ($ref in (Get-PropList $AlertData "recommendations")) {
        if (-not (Test-MatMapping $ref)) { throw "a recommendations entry is not an object" }
        $key = Get-PropValue $ref "key"
        $prio = Get-PropValue $ref "priority"
        $label = Format-PyRepr ([string](Get-PropValue $ref "name"))
        if (-not ($key -is [string]) -or -not $key -or -not $KnownKeys.ContainsKey($key)) {
            throw "recommendation $label is not in this bundle's recommendations"
        }
        if (-not ($prio -is [int] -or $prio -is [long]) -or $prio -lt 1) {
            throw "recommendation $label has a priority that is not a whole number from 1"
        }
        if ($seen.ContainsKey($key)) { throw "recommendation $label is referenced twice" }
        $seen[$key] = $true
        $out[$key] = [int]$prio
    }
    $all = @($out.Values | Sort-Object)
    $levels = @($all | Select-Object -Unique)
    for ($i = 0; $i -lt $levels.Count; $i++) {
        if ($levels[$i] -ne ($i + 1)) {
            throw "recommendation priorities [$($all -join ', ')] must start at 1 and leave no gap"
        }
    }
    return $out
}

function Get-AttachedRecommendationKeys {
    param($Alert)
    # install.py _attached_recommendation_keys: every recommendation key
    # attached to an alert body, in any state.
    $keys = [System.Collections.Generic.List[string]]::new()
    foreach ($state in (Get-PropList $Alert "states")) {
        $got = Get-PropValue $state "recommendationPriorityMap"
        if (Test-MatMapping $got) {
            foreach ($m in (Get-MatMembers $got)) {
                if (-not $keys.Contains([string]$m[0])) { $keys.Add([string]$m[0]) }
            }
        }
    }
    return ,$keys.ToArray()
}

function Format-PriorityMap {
    param($Map)
    # Python json.dumps(map, sort_keys=True) for a key -> number map.
    $pairs = New-OrdinalTable
    if ($null -ne $Map -and (Test-MatMapping $Map)) {
        foreach ($m in (Get-MatMembers $Map)) { $pairs[[string]$m[0]] = $m[1] }
    }
    $names = [string[]]@($pairs.Keys)
    [Array]::Sort($names, [System.StringComparer]::Ordinal)
    $parts = foreach ($n in $names) { '"' + $n + '": ' + [string]$pairs[$n] }
    return "{" + (@($parts) -join ", ") + "}"
}

function Get-PriorityMapMismatch {
    param($Sent, $Alert)
    # install.py _priority_map_mismatch: why the read-back alert does not
    # carry exactly the sent map, or $null.  The installer writes one state.
    $states = Get-PropList $Alert "states"
    if ($states.Count -ne 1 -or -not (Test-MatMapping $states[0])) {
        return "the read-back alert has $($states.Count) state(s), the installer writes one"
    }
    $got = Get-PropValue $states[0] "recommendationPriorityMap"
    if (-not (Test-MatMapping $got)) { $got = @{} }
    $a = Format-PriorityMap $got
    $b = Format-PriorityMap $Sent
    if ($a -ceq $b) { return $null }
    return "recommendationPriorityMap read back $a, sent $b"
}

function Get-RecsDropRefusedOnly {
    param($Recs, $Refs, $Sendable)
    # install.py _recs_drop_refused_only: @{ Keep; Skipped } where Skipped is
    # each recommendation only refused alerts reference, with those alerts.
    # $Refs: alert name -> keys it references; $Sendable: the alerts that
    # will be sent.  A recommendation no alert references stays.
    $used = New-OrdinalTable
    $refused = New-OrdinalTable
    foreach ($n in $Refs.Keys) {
        foreach ($k in @($Refs[$n])) {
            if ($Sendable.ContainsKey($n)) { $used[$k] = $true }
            else {
                if (-not $refused.ContainsKey($k)) { $refused[$k] = [System.Collections.Generic.List[string]]::new() }
                $refused[$k].Add([string]$n)
            }
        }
    }
    $keep = [System.Collections.Generic.List[object]]::new()
    $skipped = [System.Collections.Generic.List[object]]::new()
    foreach ($r in $Recs) {
        $key = [string](Get-PropValue $r "key")
        if ($refused.ContainsKey($key) -and -not $used.ContainsKey($key)) {
            $users = [string[]]@($refused[$key])
            [Array]::Sort($users, [System.StringComparer]::Ordinal)
            $skipped.Add(@{ Rec = $r; Users = $users })
        } else {
            $keep.Add($r)
        }
    }
    return @{ Keep = $keep.ToArray(); Skipped = $skipped.ToArray() }
}

function Get-AllAlertDefinitions {
    # Every alert definition.  Throws on a failed page: a partial list must
    # never read as "nobody uses this key".
    $out = [System.Collections.Generic.List[object]]::new()
    $page = 0
    while ($true) {
        $r = Invoke-Api -Method GET -Path "/api/alertdefinitions" -Query @{ page = "$page"; pageSize = "1000" }
        $sc = Get-StatusCode $r
        if ($sc -ne 200) { throw "alert definition list answered HTTP $sc" }
        foreach ($ad in (Get-PropList $r "alertDefinitions")) {
            if ($null -ne $ad) { $out.Add($ad) }
        }
        $total = Get-PageTotalCount $r
        if ((($page + 1) * 1000) -ge $total) { break }
        $page++
    }
    return ,$out.ToArray()
}

function Get-RecommendationPath {
    param([string]$Key)
    return "/api/recommendations/" + [uri]::EscapeDataString($Key)
}

function Test-RecommendationPresent {
    param([string]$Key)
    # $true on 200, $false on 404; any other status throws (it is never read
    # as present or as absent).
    $r = Invoke-ApiText -Method GET -Path (Get-RecommendationPath $Key)
    if ($r.Status -eq 200) { return $true }
    if ($r.Status -eq 404) { return $false }
    throw ("GET recommendation $Key answered HTTP $($r.Status), neither " +
        "200 (present) nor 404 (absent)")
}

function Add-InstallFailure($Ctx, [string]$Msg) {
    Write-Warn $Msg
    $Ctx.Warnings.Add($Msg)
}

function Install-Recommendations {
    param($Ctx, $Recs, $BundleAlertNames)
    # install.py _install_recommendations: import $Recs and read each key
    # back.  Returns the set (ordinal hashtable) of keys that are not
    # confirmed on the instance; every reason is printed and recorded.
    $notInstalled = New-OrdinalTable
    $keys = New-OrdinalTable
    foreach ($r in $Recs) { $keys[[string](Get-PropValue $r "key")] = $true }
    $bare = [string[]]@($keys.Keys | Where-Object {
        -not $_.StartsWith("Recommendation-df-", [System.StringComparison]::Ordinal) -and
        -not $_.StartsWith("Recommendation-ud-", [System.StringComparison]::Ordinal) })
    if ($bare.Count -gt 0) {
        [Array]::Sort($bare, [System.StringComparer]::Ordinal)
        Add-InstallFailure $Ctx ("Recommendations not imported: key(s) $($bare -join ', ') have no " +
            "Recommendation-df- or Recommendation-ud- prefix, and a content import fails " +
            "the whole file on such a key while reporting failed=0. Nothing was sent")
        return $keys
    }
    # A key already attached to an alert that is neither a factory alert nor
    # one of this bundle's is someone else's recommendation: the import
    # (force=true, upsert by key) would rewrite its text.
    $existing = $null
    try {
        $existing = Get-AllAlertDefinitions
    } catch {
        Add-InstallFailure $Ctx ("Recommendations not imported: cannot check who already uses their keys " +
            "($($_.Exception.Message)). Nothing was sent")
        return $keys
    }
    $foreign = New-OrdinalTable
    foreach ($ad in $existing) {
        $adName = [string](Get-PropValue $ad "name")
        if ((Test-FactoryName $adName) -or $BundleAlertNames.ContainsKey($adName)) { continue }
        foreach ($key in (Get-AttachedRecommendationKeys $ad)) {
            if (-not $keys.ContainsKey($key)) { continue }
            if (-not $foreign.ContainsKey($key)) { $foreign[$key] = [System.Collections.Generic.List[string]]::new() }
            $who = $adName
            if (-not $who) { $who = [string](Get-PropValue $ad "id") }
            if (-not $who) { $who = "?" }
            $foreign[$key].Add($who)
        }
    }
    $send = [System.Collections.Generic.List[object]]::new()
    foreach ($r in $Recs) {
        $key = [string](Get-PropValue $r "key")
        if ($foreign.ContainsKey($key)) {
            $who = [string[]]@($foreign[$key])
            [Array]::Sort($who, [System.StringComparer]::Ordinal)
            Add-InstallFailure $Ctx ("Recommendation '$(Get-PropValue $r "name")' ($key) not imported: the key is " +
                "already attached to $($who -join ', '), an alert this " +
                "bundle does not define; importing would rewrite that recommendation")
            $notInstalled[$key] = $true
        } else {
            $send.Add($r)
        }
    }
    if ($send.Count -eq 0) { return $notInstalled }
    $zipBytes = New-RecommendationsZip -Recs $send -Marker $Ctx.Marker -OwnerId $Ctx.OwnerId
    $result = Import-ContentZip -ZipBytes $zipBytes -Label "recommendations"
    $short = Add-ImportShortfalls -Ctx $Ctx -Result $result
    $failedImport = ($short -contains $script:RecContentType)
    if (-not $failedImport) {
        $v = Get-ImportTypeVerdict -Result $result -ContentType $script:RecContentType -Sent $send.Count `
            -LicenseHint (Get-CtxLicenseHint $Ctx)
        $null = Add-ImportVerdict -Ctx $Ctx -Verdict $v -OkText "Imported {n} recommendation(s)"
        # A key found now would be one from an earlier install, with its old
        # text: not this bundle's recommendation.
        $failedImport = ($v.Verdict -ceq "error")
    }
    if ($failedImport) {
        foreach ($r in $send) { $notInstalled[[string](Get-PropValue $r "key")] = $true }
        return $notInstalled
    }
    # Presence is decided by reading each key back, never by the counters.
    foreach ($r in $send) {
        $key = [string](Get-PropValue $r "key")
        $name = [string](Get-PropValue $r "name")
        $present = $false
        try {
            $present = Test-RecommendationPresent $key
        } catch {
            Add-InstallFailure $Ctx "Recommendation '$name' ($key) not confirmed: $($_.Exception.Message)"
            $notInstalled[$key] = $true
            continue
        }
        if ($present) {
            Write-Ok "Recommendation present: $name ($key)"
        } else {
            Add-InstallFailure $Ctx ("Recommendation '$name' ($key) is not on the instance " +
                "after the import (GET answered 404)")
            $notInstalled[$key] = $true
        }
    }
    return $notInstalled
}

function Uninstall-Recommendations($Ctx) {
    # install.py _uninstall_recommendations: delete the recommendations this
    # bundle owns, after its alerts.  A factory bundle deletes only a
    # recommendation whose name carries the factory prefix (no override); a
    # third-party bundle (factory_native: false) keeps one the builder marked
    # stock (its key is in the stock-content baseline) unless -Force.  Never
    # forced on the wire: a recommendation another alert still uses is
    # refused by the instance (500 "is referenced by") and kept, the alerts
    # named.
    $nativeRaw = Get-PropValue $Ctx.Manifest "factory_native"
    $factoryNative = -not ($nativeRaw -is [bool] -and -not $nativeRaw)
    $entry = Get-PropValue (Get-PropValue $Ctx.Manifest "content") "recommendations"
    foreach ($item in (Get-PropList $entry "items")) {
        $name = Get-PropValue $item "name"
        $key = Get-PropValue $item "key"
        if (-not $name -or -not $key) { continue }
        $label = "'$name' ($key)"
        if ($factoryNative -and -not (Test-FactoryName $name)) {
            Write-Kept $Ctx ("Recommendation ${label}: a factory bundle deletes a recommendation " +
                "only when its name carries the factory prefix, and this one does not")
            continue
        }
        if (-not $factoryNative -and (Get-PropValue $item "stock") -and -not $Ctx.Force) {
            Write-Kept $Ctx ("Recommendation ${label}: its key is a VCF Operations stock " +
                "recommendation key; use -Force if it is this bundle's own")
            continue
        }
        try {
            if (-not (Test-RecommendationPresent $key)) {
                Write-Warn "Recommendation not found (already removed?): $name"
                $Ctx.Warnings.Add("Recommendation not found: $name")
                continue
            }
            $r = Invoke-ApiText -Method DELETE -Path (Get-RecommendationPath $key)
            if ($r.Status -eq 500 -and $r.Text.Contains("is referenced by")) {
                $who = "another alert"
                $m = [regex]::Match($r.Text, $script:RecReferencedPattern)
                if ($m.Success -and $m.Groups[1].Value) { $who = $m.Groups[1].Value }
                Write-Kept $Ctx ("Recommendation ${label}: still used by alert definition(s) " +
                    "$who, which this uninstall does not remove")
                continue
            }
            if ($r.Status -ne 200 -and $r.Status -ne 204) { throw "DELETE answered HTTP $($r.Status)" }
            if (Test-RecommendationPresent $key) {
                throw "DELETE answered success but it is still on the instance"
            }
        } catch {
            $warn = "Recommendation delete failed for ${label}: $($_.Exception.Message)"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
            continue
        }
        Write-OkRemoved $Ctx "Deleted: $name"
    }
}

# ---------------------------------------------------------------------------
# In-use check before a view or custom group is deleted (issue #396)
#
# The instance deletes a view a dashboard or report still uses, and a custom
# group a policy, a dashboard or another group still uses, without a word
# (the group delete measured on 8.18.7, 9.0.2 and 9.1.1: policy assigned and
# named by another group's rule, DELETE answered 200).  So the uninstall
# looks first.
#
# Referrers are read from one scope-ALL content export of DASHBOARDS and
# REPORT_DEFINITIONS (about 10 s; stock content included), taken after this
# bundle's own dashboards and reports are gone, plus two Suite API lists for
# custom groups.  The export is believed only when it is whole: its
# configuration.json counts dashboards per owner and reports, and each count
# must equal what the zip holds (a broken exporter drops every dashboard of
# an owner while still counting them).  For a view, every dashboard the UI
# lists must also be in the export.  Any doubt leaves the object in place.
#
# What it cannot read: a dashboard that has not finished building exports its
# widgets with empty configs.  One imported in the last
# $script:InUseBuildWindowS seconds will build shortly, so views are left
# until it has; an older one never will (it waits on an adapter that is not
# installed), so it is named in a NOTE and does not block.
#
# Same rules and sentences as install.py (_inuse_*);
# tests/test_install_in_use_check.py pins the two together.
# ---------------------------------------------------------------------------
$script:InUseExportTypes = @("DASHBOARDS", "REPORT_DEFINITIONS")
$script:InUseExportScope = "ALL"
$script:InUseExportTimeoutS = 300
$script:InUseBuildWindowS = 1800
$script:InUseForceHint = "use -Force to delete without this check"

function Test-InUseWhole {
    param($Value)
    return (($Value -is [int] -or $Value -is [long]) -and $Value -ge 0)
}

function ConvertFrom-InUseXmlText {
    param([string]$Text)
    foreach ($pair in @(@("&lt;", "<"), @("&gt;", ">"), @("&quot;", '"'), @("&apos;", "'"), @("&amp;", "&"))) {
        $Text = $Text.Replace($pair[0], $pair[1])
    }
    return $Text.Trim()
}

function Get-InUseMember {
    param($Object, [string]$Name)
    # A JSON member read in place: $null when absent.  Not Get-PropValue,
    # whose return unwraps a one-element array.
    if ($Object -is [System.Collections.IDictionary]) {
        if ($Object.Contains($Name)) { return ,$Object[$Name] }
        return ,$null
    }
    if ($null -eq $Object) { return ,$null }
    $prop = $Object.PSObject.Properties[$Name]
    if ($null -eq $prop) { return ,$null }
    return ,$prop.Value
}

function Read-InUseZipEntryText {
    param($Archive, [string]$Name)
    # The member's text (UTF-8, BOM detected), or $null when there is none.
    $entry = $Archive.GetEntry($Name)
    if ($null -eq $entry) { return $null }
    $s = $entry.Open()
    try {
        $reader = New-Object System.IO.StreamReader($s, [System.Text.Encoding]::UTF8, $true)
        return $reader.ReadToEnd()
    } finally { $s.Dispose() }
}

function Read-InUseInnerZipText {
    param($OuterEntry, [string]$InnerName)
    # Text of one member of a zip stored as a member of the export zip.
    $buf = New-Object System.IO.MemoryStream
    $es = $OuterEntry.Open()
    try { $es.CopyTo($buf) } finally { $es.Dispose() }
    $buf.Position = 0
    $inner = New-Object System.IO.Compression.ZipArchive($buf, [System.IO.Compression.ZipArchiveMode]::Read)
    try {
        $text = Read-InUseZipEntryText -Archive $inner -Name $InnerName
        if ($null -eq $text) { throw "it holds no $InnerName" }
        return $text
    } finally { $inner.Dispose() }
}

function Read-InUseExport {
    param([byte[]]$ZipBytes)
    # install.py _inuse_read_export: dashboards and reports of a scope-ALL
    # export; throws "the content export is not whole: ..." when it is not.
    # Returns @{ Dashboards; Reports; Owners }.  A dashboard is @{ Id; Name;
    # Owner; Obj; Unbuilt; UpdatedMs; Pending } (its text is made on demand,
    # Get-InUseDashboardText); Owners maps an owner id to @{ Raw; Tokens }:
    # the owner's dashboard.json lower-cased, and its resource-name ->
    # @{ Token; Adapter; Resource } table.  A report is @{ Id; Name; Text }.
    $prefix = "the content export is not whole: "
    $dashboards = [System.Collections.Generic.List[object]]::new()
    $reports = [System.Collections.Generic.List[object]]::new()
    $owners = New-OrdinalTable
    $perOwner = New-OrdinalTable
    $outer = $null
    $fail = $null
    try {
        try {
            $ms = New-Object System.IO.MemoryStream(,$ZipBytes)
            $outer = New-Object System.IO.Compression.ZipArchive($ms, [System.IO.Compression.ZipArchiveMode]::Read)
        } catch {
            $fail = "it does not open as a zip ($($_.Exception.Message))"
        }
        $cfg = $null
        if (-not $fail) {
            try {
                $cfgText = Read-InUseZipEntryText -Archive $outer -Name "configuration.json"
                if ($null -eq $cfgText) { throw "there is none" }
                $cfg = ConvertFrom-MatJson $cfgText
            } catch {
                $fail = "configuration.json does not read ($($_.Exception.Message))"
            }
            if (-not $fail -and (-not (Test-MatMapping $cfg) -or
                    -not ([string]$cfgText).TrimStart().StartsWith("{", [System.StringComparison]::Ordinal))) {
                $fail = "configuration.json is not an object"
            }
            if (-not $fail) {
                $scope = Get-InUseMember $cfg "type"
                if ($scope -isnot [string] -or $scope -cne $script:InUseExportScope) {
                    $fail = ("configuration.json does not say it is a scope-ALL export (another " +
                        "content export may have replaced this one)")
                }
            }
        }
        if (-not $fail) {
            foreach ($entry in $outer.Entries) {
                $name = $entry.FullName
                if (-not $name.StartsWith("dashboards/", [System.StringComparison]::Ordinal) -or
                    $name.EndsWith("/", [System.StringComparison]::Ordinal)) { continue }
                $owner = $name.Substring("dashboards/".Length).Trim().ToLowerInvariant()
                $text = $null
                $dj = $null
                try {
                    $text = Read-InUseInnerZipText -OuterEntry $entry -InnerName "dashboard/dashboard.json"
                    $dj = ConvertFrom-MatJson $text
                } catch {
                    $fail = "$name does not read ($($_.Exception.Message))"
                    break
                }
                $owned = $null
                if (([string]$text).TrimStart().StartsWith("{", [System.StringComparison]::Ordinal)) {
                    $owned = Get-InUseMember $dj "dashboards"
                }
                $isList = ($owned -is [System.Array] -or $owned -is [System.Collections.IList])
                if ($isList) {
                    foreach ($d in $owned) { if (-not (Test-MatMapping $d)) { $isList = $false; break } }
                }
                if (-not $isList) { $fail = "$name holds no dashboards list"; break }
                $tokens = New-OrdinalTable
                $entries = Get-InUseMember $dj "entries"
                if (Test-MatMapping $entries) {
                    foreach ($item in (Get-MatJsonArray $entries "resource")) {
                        if (-not (Test-MatMapping $item)) { continue }
                        $iname = Get-InUseMember $item "name"
                        $itoken = Get-InUseMember $item "internalId"
                        if (-not ($iname -is [string]) -or -not ($itoken -is [string])) { continue }
                        if (-not $tokens.ContainsKey($iname)) { $tokens[$iname] = [System.Collections.Generic.List[object]]::new() }
                        $tokens[$iname].Add(@{
                            Token    = $itoken.ToLowerInvariant()
                            Adapter  = [string](Get-InUseMember $item "adapterKindKey")
                            Resource = [string](Get-InUseMember $item "resourceKindKey")
                        })
                    }
                }
                if (-not $owners.ContainsKey($owner)) {
                    $owners[$owner] = @{ Raw = $text.ToLowerInvariant(); Tokens = $tokens }
                    $perOwner[$owner] = 0
                }
                foreach ($d in $owned) {
                    $perOwner[$owner] = [int]$perOwner[$owner] + 1
                    $rawId = Get-InUseMember $d "id"
                    $did = ""
                    if ($rawId) { $did = ([string]$rawId).Trim().ToLowerInvariant() }
                    $dname = [string](Get-InUseMember $d "name")
                    if (-not $dname) { $dname = [string]$rawId }
                    if (-not $dname) { $dname = "?" }
                    $path = [string](Get-InUseMember $d "namePath")
                    if ($path -and $dname.StartsWith($path + "/", [System.StringComparison]::Ordinal)) {
                        $dname = $dname.Substring($path.Length + 1)
                    }
                    $pending = [System.Collections.Generic.List[object]]::new()
                    $ek = Get-InUseMember $d "entryKeys"
                    if (Test-MatMapping $ek) {
                        foreach ($item in (Get-MatJsonArray $ek "resource")) {
                            if (-not (Test-MatMapping $item)) { continue }
                            $pname = Get-InUseMember $item "name"
                            if (-not $pname) { continue }
                            $pending.Add(@{
                                Name     = [string]$pname
                                Adapter  = [string](Get-InUseMember $item "adapterKindKey")
                                Resource = [string](Get-InUseMember $item "resourceKindKey")
                            })
                        }
                    }
                    $updated = Get-InUseMember $d "lastUpdateTime"
                    if (-not (Test-InUseWhole $updated)) { $updated = $null }
                    $dashboards.Add(@{
                        Id = $did; Name = $dname; Owner = $owner; Obj = $d; Text = $null
                        Unbuilt = [bool](Test-MatIncomplete $d); UpdatedMs = $updated
                        Pending = $pending.ToArray()
                    })
                }
            }
        }
        if (-not $fail) {
            $total = Get-InUseMember $cfg "dashboards"
            if (-not (Test-InUseWhole $total)) {
                $fail = "configuration.json does not say how many dashboards it exported"
            } elseif ($total -ne $dashboards.Count) {
                $fail = "configuration.json counts $total dashboard(s) and the zip holds $($dashboards.Count)"
            }
        }
        if (-not $fail) {
            foreach ($row in (Get-MatJsonArray $cfg "dashboardsByOwner")) {
                if (-not (Test-MatMapping $row)) { continue }
                $owner = ([string](Get-InUseMember $row "owner")).Trim().ToLowerInvariant()
                $want = Get-InUseMember $row "count"
                $have = 0
                if ($perOwner.ContainsKey($owner)) { $have = [int]$perOwner[$owner] }
                if (-not (Test-InUseWhole $want) -or $have -ne $want) {
                    $fail = ("configuration.json counts $want dashboard(s) for " +
                        "owner $owner and the zip holds $have (an " +
                        "exporter that cannot read one dashboard drops every dashboard " +
                        "of its owner)")
                    break
                }
            }
        }
        if (-not $fail) {
            $xml = ""
            $repEntry = $outer.GetEntry("reports.zip")
            if ($null -ne $repEntry) {
                try {
                    $xml = Read-InUseInnerZipText -OuterEntry $repEntry -InnerName "content.xml"
                } catch {
                    $fail = "reports.zip does not read ($($_.Exception.Message))"
                }
            }
        }
        if (-not $fail) {
            $opts = [System.Text.RegularExpressions.RegexOptions]::Singleline
            foreach ($m in [regex]::Matches($xml, '<ReportDef\b[^>]*>.*?</ReportDef>', $opts)) {
                $block = $m.Value
                $rid = ""
                $im = [regex]::Match($block, '<ReportDef\b[^>]*?\bid="([^"]*)"')
                if ($im.Success) { $rid = $im.Groups[1].Value.Trim().ToLowerInvariant() }
                $rname = ""
                $tm = [regex]::Match($block, '<Title\b[^>]*>(.*?)</Title>', $opts)
                if ($tm.Success) { $rname = ConvertFrom-InUseXmlText $tm.Groups[1].Value }
                if (-not $rname) { $rname = $rid }
                if (-not $rname) { $rname = "?" }
                $reports.Add(@{ Id = $rid; Name = $rname; Text = $block.ToLowerInvariant() })
            }
            # Required like the dashboard count: an export that asked for
            # report definitions always has the product's own, so no count
            # means the reports were not exported, not that there are none.
            $wantReports = Get-InUseMember $cfg "reports"
            if (-not (Test-InUseWhole $wantReports)) {
                $fail = "configuration.json does not say how many reports it exported"
            } elseif ($wantReports -ne $reports.Count) {
                $fail = "configuration.json counts $wantReports report(s) and the zip holds $($reports.Count)"
            }
        }
    } finally {
        if ($null -ne $outer) { $outer.Dispose() }
    }
    if ($fail) { throw "$prefix$fail" }
    return @{ Dashboards = $dashboards.ToArray(); Reports = $reports.ToArray(); Owners = $owners; NowMs = $null }
}

function Get-InUseDashboardText {
    param($Dashboard)
    # The dashboard's JSON lower-cased, made once (an id is searched in it).
    if ($null -eq $Dashboard.Text) {
        $Dashboard.Text = ($Dashboard.Obj | ConvertTo-Json -Depth 100 -Compress).ToLowerInvariant()
    }
    return $Dashboard.Text
}

function Get-InUseViewReferrers {
    param($Data, [string]$ViewId, $SkipIds)
    # install.py _inuse_view_referrers: dashboards and reports that carry
    # $ViewId, as "dashboard '<name>'" / "report '<name>'"; ids in $SkipIds
    # (what this run removes) are not referrers.
    $out = [System.Collections.Generic.List[string]]::new()
    $needle = ([string]$ViewId).Trim().ToLowerInvariant()
    if (-not $needle) { return ,$out.ToArray() }
    # An owner whose whole file does not hold the id has no referrer; only
    # the others have their dashboards looked at one by one.
    $hitOwners = New-OrdinalTable
    foreach ($o in $Data.Owners.Keys) {
        if ($Data.Owners[$o].Raw.Contains($needle)) { $hitOwners[$o] = $true }
    }
    foreach ($d in $Data.Dashboards) {
        if (-not $hitOwners.ContainsKey($d.Owner) -or $SkipIds.ContainsKey($d.Id)) { continue }
        if ((Get-InUseDashboardText $d).Contains($needle)) { $out.Add("dashboard '$($d.Name)'") }
    }
    foreach ($r in $Data.Reports) {
        if ($SkipIds.ContainsKey($r.Id)) { continue }
        if ($r.Text.Contains($needle)) { $out.Add("report '$($r.Name)'") }
    }
    return ,$out.ToArray()
}

function Get-InUseUnbuilt {
    param($Data, $SkipIds, $NowMs)
    # install.py _inuse_unbuilt: @{ Recent; Stalled } names of the unbuilt
    # dashboards this run does not remove.  Recent: last updated within
    # $script:InUseBuildWindowS of $NowMs, or either time unknown.
    $recent = [System.Collections.Generic.List[string]]::new()
    $stalled = [System.Collections.Generic.List[string]]::new()
    foreach ($d in $Data.Dashboards) {
        if (-not $d.Unbuilt -or $SkipIds.ContainsKey($d.Id)) { continue }
        if ($null -eq $NowMs -or $null -eq $d.UpdatedMs -or
                (([long]$NowMs - [long]$d.UpdatedMs) -lt ([long]$script:InUseBuildWindowS * 1000))) {
            $recent.Add($d.Name)
        } else {
            $stalled.Add($d.Name)
        }
    }
    return @{ Recent = $recent.ToArray(); Stalled = $stalled.ToArray() }
}

function Test-InUseSameKind {
    param($Kind, [string]$Adapter, [string]$Resource)
    # install.py _inuse_same_kind: an unknown side matches.
    if ($null -eq $Kind -or -not $Kind[0] -or -not $Kind[1] -or -not $Adapter -or -not $Resource) { return $true }
    return ($Adapter -ceq [string]$Kind[0] -and $Resource -ceq [string]$Kind[1])
}

function Get-InUseGroupDashboards {
    param($Data, [string]$GroupName, $SkipIds, $Kind = $null)
    # install.py _inuse_group_dashboards: dashboards bound to the custom
    # group: a built one carries the export token of that resource, an
    # unbuilt one lists it among the resources it waits to bind.
    $out = [System.Collections.Generic.List[string]]::new()
    foreach ($d in $Data.Dashboards) {
        if ($SkipIds.ContainsKey($d.Id)) { continue }
        $hit = $false
        if ($d.Unbuilt) {
            foreach ($p in $d.Pending) {
                if ($p.Name -ceq $GroupName -and (Test-InUseSameKind $Kind $p.Adapter $p.Resource)) { $hit = $true; break }
            }
        } else {
            $tokens = $Data.Owners[$d.Owner].Tokens
            if ($tokens.ContainsKey($GroupName)) {
                foreach ($t in $tokens[$GroupName]) {
                    if (-not (Test-InUseSameKind $Kind $t.Adapter $t.Resource)) { continue }
                    if ((Get-InUseDashboardText $d).Contains($t.Token)) { $hit = $true; break }
                }
            }
        }
        if ($hit) { $out.Add("dashboard '$($d.Name)'") }
    }
    return ,$out.ToArray()
}

function Test-InUseMentions {
    param($Value, $Needles)
    # install.py _inuse_mentions: any string anywhere in $Value equals one
    # of $Needles.
    if ($Value -is [string]) { return $Needles.ContainsKey($Value) }
    if ($null -eq $Value) { return $false }
    if (Test-MatMapping $Value) {
        foreach ($m in (Get-MatMembers $Value)) {
            if (Test-InUseMentions $m[1] $Needles) { return $true }
        }
        return $false
    }
    if ($Value -is [System.Array] -or $Value -is [System.Collections.IList]) {
        foreach ($v in $Value) {
            if (Test-InUseMentions $v $Needles) { return $true }
        }
    }
    return $false
}

function Get-InUseGroupRestReferrers {
    param($Groups, $Policies, [string]$GroupId, [string]$GroupName, $Removing)
    # install.py _inuse_group_rest_referrers: the policy assigned to the
    # group, and every other custom group (not in $Removing) whose membership
    # definition names it or its id.
    $out = [System.Collections.Generic.List[string]]::new()
    $gid = $GroupId.Trim().ToLowerInvariant()
    $needles = New-OrdinalTable
    $needles[$GroupName] = $true; $needles[$gid] = $true; $needles[$GroupId] = $true
    foreach ($g in $Groups) {
        $thisId = ([string](Get-PropValue $g "id")).Trim().ToLowerInvariant()
        $name = [string](Get-PropValue (Get-PropValue $g "resourceKey") "name")
        if ($thisId -ceq $gid) {
            $policyId = Get-PropValue $g "policy"
            if ($policyId) {
                $policyName = [string]$policyId
                if ($Policies.ContainsKey([string]$policyId)) { $policyName = [string]$Policies[[string]$policyId] }
                $out.Add("policy '$policyName'")
            }
            continue
        }
        if ($Removing.ContainsKey($name)) { continue }
        if (Test-InUseMentions (Get-InUseMember $g "membershipDefinition") $needles) {
            $out.Add("custom group '$name'")
        }
    }
    return ,$out.ToArray()
}

function Get-InUseGroupKind {
    param($Groups, [string]$GroupId)
    $gid = $GroupId.Trim().ToLowerInvariant()
    foreach ($g in $Groups) {
        if (([string](Get-PropValue $g "id")).Trim().ToLowerInvariant() -ceq $gid) {
            $key = Get-PropValue $g "resourceKey"
            return @([string](Get-PropValue $key "adapterKindKey"), [string](Get-PropValue $key "resourceKindKey"))
        }
    }
    return $null
}

function Get-CustomGroupsWithPolicy {
    # Every custom group, each with the id of the policy assigned to it under
    # "policy" when one is (GET /api/resources/groups?includePolicy=true;
    # without the parameter, and on the by-id GET, the field is absent:
    # measured 8.18.7, 9.0.2, 9.1.1).  Throws on any answer that is not a 200.
    $out = [System.Collections.Generic.List[object]]::new()
    $page = 0; $pageSize = 1000; $seen = 0
    while ($true) {
        $r = Invoke-Api -Method GET -Path "/api/resources/groups" `
            -Query @{ includePolicy = "true"; page = "$page"; pageSize = "$pageSize" }
        $sc = Get-StatusCode $r
        if ($sc -ne 200) { throw "custom group list answered HTTP $sc" }
        if ($null -eq $r -or $null -eq (Get-InUseMember $r "groups")) {
            throw "custom group list answer has no 'groups' list"
        }
        $groups = Get-PropList $r "groups"
        foreach ($g in $groups) { if ($null -ne $g) { $out.Add($g) } }
        $seen += $groups.Count
        # By rows collected, not by page arithmetic: a server that returns
        # fewer rows per page than asked must not read as whole.
        $total = Get-PageTotalCount $r
        if ($total -le 0 -or $seen -ge $total) { break }
        if ($groups.Count -eq 0) { throw "custom group list ended at $seen of $total group(s)" }
        $page++
    }
    return ,$out.ToArray()
}

function Get-PolicyNames {
    # policy id -> name (GET /api/policies).  Throws on any answer that is
    # not a 200 with a policySummaries list.
    $r = Invoke-Api -Method GET -Path "/api/policies"
    $sc = Get-StatusCode $r
    if ($sc -ne 200) { throw "policy list answered HTTP $sc" }
    if ($null -eq $r -or $null -eq (Get-InUseMember $r "policySummaries")) {
        throw "policy list answer has no 'policySummaries' list"
    }
    $out = New-OrdinalTable
    foreach ($p in (Get-PropList $r "policySummaries")) {
        $id = Get-PropValue $p "id"
        if (-not $id) { continue }
        $name = Get-PropValue $p "name"
        if (-not $name) { $name = $id }
        $out[[string]$id] = [string]$name
    }
    return $out
}

function Get-ServerTimeMs {
    # The instance's clock as epoch ms, from the Date header of
    # GET /api/versions/current; $null when it cannot be read.
    try {
        $params = @{
            Method          = "GET"
            Uri             = "$script:BaseUrl/api/versions/current"
            Headers         = @{ "Accept" = "application/json"
                                 "Authorization" = "vRealizeOpsToken $script:Token" }
            UseBasicParsing = $true
        }
        if ($SkipSslVerify -and $PSVersionTable.PSVersion.Major -ge 6) { $params["SkipCertificateCheck"] = $true }
        $r = Invoke-WebRequest @params
        $date = $r.Headers["Date"]
        if ($date -is [System.Array]) { $date = if ($date.Count -gt 0) { [string]$date[0] } else { $null } }
        return (ConvertFrom-HttpDate $date)
    } catch {
        return $null
    }
}

function Get-InUseSkipIds($Ctx) {
    # Dashboard ids this run has verified gone (re-listed after the delete).
    # Nothing is excused for being listed for removal.
    $skip = New-OrdinalTable
    $set = $Ctx["GoneIds"]
    if ($null -ne $set) { foreach ($k in $set.Keys) { $skip[[string]$k] = $true } }
    return $skip
}

function Get-InUseData {
    param($Ctx, $ListedDashboards = $null)
    # install.py _inuse_data: the export for this bundle's in-use checks,
    # taken once per bundle.  Every dashboard in $ListedDashboards (the UI
    # listing) must be in it.  Throws on any doubt; the caller leaves the
    # objects in place.
    $data = $Ctx["InUseData"]
    if ($null -eq $data) {
        $zip = Export-ContentZip -Scope $script:InUseExportScope -ContentTypes $script:InUseExportTypes `
            -Label "in-use check export" -TimeoutSeconds $script:InUseExportTimeoutS
        $data = Read-InUseExport -ZipBytes $zip
        $data.NowMs = Get-ServerTimeMs
        $Ctx["InUseData"] = $data
    }
    if ($null -ne $ListedDashboards) {
        $have = New-OrdinalTable
        foreach ($d in $data.Dashboards) { $have[$d.Id] = $true }
        $missing = [System.Collections.Generic.List[string]]::new()
        foreach ($d in $ListedDashboards) {
            $id = [string](Get-PropValue $d "id")
            if (-not $id) { continue }
            if (-not $have.ContainsKey($id.Trim().ToLowerInvariant())) {
                $n = [string](Get-PropValue $d "name")
                if (-not $n) { $n = $id }
                $missing.Add($n)
            }
        }
        if ($missing.Count -gt 0) {
            $shown = @($missing | Select-Object -First 3) -join ", "
            $more = ""
            if ($missing.Count -gt 3) { $more = ", ..." }
            throw ("the content export is not whole: $($missing.Count) dashboard(s) " +
                "the UI lists are not in it ($shown$more)")
        }
    }
    return $data
}

function Get-InUseUncheckedReason {
    param([string]$Detail)
    return ("the in-use check could not be completed ($(ConvertTo-OneLine $Detail)), so nothing " +
        "shows it is unused; run the uninstall again, or $($script:InUseForceHint)")
}

function Get-InUseViewBlocks {
    param($Ctx, $Found)
    # install.py _inuse_view_blocks: view name -> why it is left, for the
    # views in $Found (@{ Name; Id } each) that must not be deleted.  Empty
    # with -Force.
    $out = New-OrdinalTable
    $count = 0
    foreach ($f in $Found) { $count++ }
    if ($Ctx.Force -or $count -eq 0) { return $out }
    $data = $null
    try {
        $listed = @(Get-AllDashboards -Strict)
        $data = Get-InUseData -Ctx $Ctx -ListedDashboards $listed
    } catch {
        $why = Get-InUseUncheckedReason $_.Exception.Message
        foreach ($f in $Found) { $out[$f.Name] = $why }
        return $out
    }
    $skip = Get-InUseSkipIds $Ctx
    $unbuilt = Get-InUseUnbuilt -Data $data -SkipIds $skip -NowMs $data.NowMs
    if ($unbuilt.Recent.Count -gt 0) {
        $why = ("$($unbuilt.Recent.Count) dashboard(s) imported in the last " +
            "$([int]($script:InUseBuildWindowS / 60)) minutes have not finished building " +
            "($(Get-MatQuoted $unbuilt.Recent)), and the views an unbuilt dashboard uses cannot be " +
            "read; run the uninstall again once they have built (about 12 minutes " +
            "after an import, or open each once in the UI), or $($script:InUseForceHint)")
        foreach ($f in $Found) { $out[$f.Name] = $why }
        return $out
    }
    if ($unbuilt.Stalled.Count -gt 0) {
        Write-Host ("  NOTE  in-use check: $($unbuilt.Stalled.Count) dashboard(s) never finished building " +
            "and cannot be read ($(Get-MatQuoted $unbuilt.Stalled)); a view one of them uses is " +
            "not detected")
    }
    foreach ($f in $Found) {
        $users = Get-InUseViewReferrers -Data $data -ViewId $f.Id -SkipIds $skip
        if ($users.Count -gt 0) {
            $out[$f.Name] = ("still used by $($users -join ', '), which this uninstall does not " +
                "remove; $($script:InUseForceHint)")
        }
    }
    return $out
}

function Get-InUseGroupBlocks {
    param($Ctx, $Found)
    # install.py _inuse_group_blocks: group name -> why it is left, for the
    # custom groups in $Found (@{ Name; Id } each).  Empty with -Force.
    $out = New-OrdinalTable
    $count = 0
    foreach ($f in $Found) { $count++ }
    if ($Ctx.Force -or $count -eq 0) { return $out }
    $groups = $null; $policies = $null; $data = $null
    try {
        $groups = Get-CustomGroupsWithPolicy
        $policies = Get-PolicyNames
        $data = Get-InUseData -Ctx $Ctx
    } catch {
        $why = Get-InUseUncheckedReason $_.Exception.Message
        foreach ($f in $Found) { $out[$f.Name] = $why }
        return $out
    }
    $skip = Get-InUseSkipIds $Ctx
    $removing = New-OrdinalTable
    foreach ($f in $Found) { $removing[$f.Name] = $true }
    # To a fixpoint: a group that is left stops being "removed by this run",
    # so a group its rules name is then still in use, and is left too.
    # Repeated until a round leaves no further group.
    $changed = $true
    while ($changed) {
        $changed = $false
        foreach ($f in $Found) {
            if ($out.ContainsKey($f.Name)) { continue }
            $users = [System.Collections.Generic.List[string]]::new()
            foreach ($u in (Get-InUseGroupRestReferrers -Groups $groups -Policies $policies `
                    -GroupId $f.Id -GroupName $f.Name -Removing $removing)) { $users.Add($u) }
            foreach ($u in (Get-InUseGroupDashboards -Data $data -GroupName $f.Name -SkipIds $skip `
                    -Kind (Get-InUseGroupKind $groups $f.Id))) { $users.Add($u) }
            if ($users.Count -gt 0) {
                $out[$f.Name] = ("still used by $($users -join ', '), which this uninstall does not " +
                    "remove; $($script:InUseForceHint)")
                $removing.Remove($f.Name)
                $changed = $true
            }
        }
    }
    return $out
}

function Install-Alerts($Ctx) {
    # Install the bundle's recommendations (content zip), then each alert
    # with its recommendations attached, then read each attachment back
    # (issue #393; install.py _install_alerts, the order and checks of
    # vcfcf_alerts.sync.sync_alerts).  The bundle owns the attachment: the PUT
    # replaces it with exactly the map sent, so a recommendation attached on
    # the instance that the bundle does not name is detached, and said so.
    $alerts = @()
    $alertEntry = Get-PropValue (Get-PropValue $Ctx.Manifest "content") "alerts"
    $alertRel = Get-PropValue $alertEntry "file"
    if ($alertRel) {
        # One assignment, then @(): Windows PowerShell 5.1 emits a top-level
        # JSON array as one object, which @() around the call would wrap whole.
        $loaded = Load-JsonFile (Join-Path $Ctx.BundleDir $alertRel)
        if ($null -ne $loaded) { $alerts = @($loaded) }
    }
    $recs = Get-BundleRecommendations $Ctx
    $knownKeys = New-OrdinalTable
    foreach ($r in $recs) { $knownKeys[[string](Get-PropValue $r "key")] = $true }

    # Build symptom name -> id map
    $symptomMap = @{}
    $page = 0; $pageSize = 1000
    do {
        $r = Invoke-Api -Method GET -Path "/api/symptomdefinitions" -Query @{ page = "$page"; pageSize = "$pageSize" }
        # An empty-on-error map would make every alert report "could not
        # resolve symptom references", which is a false diagnosis.
        Assert-LookupOk -Response $r -What "Symptom lookup (alert cross-reference)"
        foreach ($sd in (Get-PropList $r "symptomDefinitions")) {
            if ($null -eq $sd) { continue }
            $sdName = Get-PropValue $sd "name"
            $sdId = Get-PropValue $sd "id"
            if ($sdName -and $sdId) { $symptomMap[$sdName] = $sdId }
        }
        $total = Get-PageTotalCount $r
        $page++
    } while (($page * $pageSize) -lt $total)

    # Every alert's body is built before anything is imported: an alert that
    # cannot be sent (a symptom not on the instance) is refused here, and a
    # recommendation only refused alerts use is not imported, so a refused
    # alert leaves nothing behind.
    $wires = New-OrdinalTable
    $maps = New-OrdinalTable
    $refs = New-OrdinalTable
    $bundleAlertNames = New-OrdinalTable
    foreach ($alertData in $alerts) {
        $name = [string]$alertData.name
        $bundleAlertNames[$name] = $true
        $refKeys = [System.Collections.Generic.List[string]]::new()
        foreach ($ref in (Get-PropList $alertData "recommendations")) {
            $k = Get-PropValue $ref "key"
            if ($k -is [string] -and $knownKeys.ContainsKey($k)) { $refKeys.Add($k) }
        }
        $refs[$name] = $refKeys.ToArray()
        # Build wire format with resolved symptom IDs
        $wire = $null
        $pmap = $null
        try {
            $wire = ConvertTo-AlertWire -AlertData $alertData -SymptomMap $symptomMap
            $pmap = Get-AlertPriorityMap -AlertData $alertData -KnownKeys $knownKeys
        } catch {
            Add-InstallFailure $Ctx "Alert '$name' wire conversion failed: $($_.Exception.Message)"
            continue
        }
        if (-not $wire) {
            Write-Warn "Alert '$name': could not resolve symptom references"
            $Ctx.Warnings.Add("Alert '$name': symptom resolution failed")
            continue
        }
        if ($pmap.Count -gt 0) { $wire.states[0]["recommendationPriorityMap"] = $pmap }
        $wires[$name] = $wire
        $maps[$name] = $pmap
    }

    $split = Get-RecsDropRefusedOnly -Recs $recs -Refs $refs -Sendable $wires
    foreach ($sk in $split.Skipped) {
        $users = @($sk.Users)
        $verb = "use"; $they = "they are"
        if ($users.Count -eq 1) { $verb = "uses"; $they = "it is" }
        Write-Warn ("Recommendation '$(Get-PropValue $sk.Rec "name")' ($(Get-PropValue $sk.Rec "key")) not imported: only " +
            "$($users -join ', ') $verb it, and $they not installed (above)")
    }
    $notInstalled = New-OrdinalTable
    if (@($split.Keep).Count -gt 0) {
        $notInstalled = Install-Recommendations -Ctx $Ctx -Recs $split.Keep -BundleAlertNames $bundleAlertNames
    }

    foreach ($alertData in $alerts) {
        $name = [string]$alertData.name
        if (-not $wires.ContainsKey($name)) { continue }   # refused above
        $wire = $wires[$name]
        $want = $maps[$name]
        $blocked = [string[]]@($want.Keys | Where-Object { $notInstalled.ContainsKey($_) })
        if ($blocked.Count -gt 0) {
            [Array]::Sort($blocked, [System.StringComparer]::Ordinal)
            Add-InstallFailure $Ctx ("Alert '$name' not installed: recommendation(s) $($blocked -join ', ') " +
                "did not install")
            continue
        }

        # Upsert by name
        $existing = $null
        $page = 0
        :outer2 do {
            $r = Invoke-Api -Method GET -Path "/api/alertdefinitions" -Query @{ page = "$page"; pageSize = "1000" }
            # Chooses between updating the existing alert and creating a new
            # one, so an empty-on-error result creates a DUPLICATE by name.
            # Same sequence and same null-vs-[] boundary as Install-Symptoms
            # above; see the comment there.
            Assert-LookupOk -Response $r -What "Alert lookup for '$name'"
            foreach ($ad in (Get-PropList $r "alertDefinitions")) {
                if ($null -eq $ad) { continue }
                if ((Get-PropValue $ad "name") -eq $name) { $existing = $ad; break outer2 }
            }
            $total = Get-PageTotalCount $r
            $page++
        } while (($page * 1000) -lt $total)

        $alertId = $null
        if ($existing) {
            $wire["id"] = Get-PropValue $existing "id"
            $r = Invoke-ApiText -Method PUT -Path "/api/alertdefinitions" -Body $wire
            if ($r.Status -ne 200) {
                Add-InstallFailure $Ctx "Alert update failed for '$name' ($($r.Status)): $($r.Text)"
                continue
            }
            $alertId = Get-PropValue $existing "id"
            Write-Ok "Updated: $name"
            # Assigned first: the function returns its array whole, and a
            # pipeline straight off the call would see one object.
            $attached = Get-AttachedRecommendationKeys $existing
            $detached = [string[]]@($attached | Where-Object { -not $want.Contains($_) })
            [Array]::Sort($detached, [System.StringComparer]::Ordinal)
            foreach ($key in $detached) {
                $note = ("Alert '$name': recommendation $key was attached on the instance " +
                    "and is not in this bundle; the update detached it")
                Write-Warn $note
                if ($null -ne $Ctx["Advisories"]) { $Ctx.Advisories.Add($note) }
            }
        } else {
            $r = Invoke-ApiText -Method POST -Path "/api/alertdefinitions" -Body $wire
            if ($r.Status -ne 200 -and $r.Status -ne 201) {
                Add-InstallFailure $Ctx "Alert create failed for '$name' ($($r.Status)): $($r.Text)"
                continue
            }
            try { $alertId = Get-PropValue ($r.Text | ConvertFrom-Json) "id" } catch { $alertId = $null }
            Write-Ok "Created: $name"
        }

        if (@($recs).Count -eq 0) { continue }   # a bundle without recommendations: nothing to read back
        # The attachment is what the instance says it is, not what was sent.
        if (-not $alertId) {
            Add-InstallFailure $Ctx ("Alert '$name': the answer carries no id, so its recommendations " +
                "cannot be read back")
            continue
        }
        $r = Invoke-ApiText -Method GET -Path "/api/alertdefinitions/$alertId"
        if ($r.Status -ne 200) {
            Add-InstallFailure $Ctx ("Alert '$name': the read-back answered HTTP $($r.Status), so its " +
                "recommendations are not confirmed")
            continue
        }
        $readBack = $null
        try { $readBack = $r.Text | ConvertFrom-Json } catch { $readBack = $null }
        $mismatch = Get-PriorityMapMismatch -Sent $want -Alert $readBack
        if ($mismatch) {
            Add-InstallFailure $Ctx "Alert '${name}': $mismatch"
        } elseif ($want.Count -gt 0) {
            Write-Ok "Recommendations attached to ${name}: $($want.Count)"
        }
    }
}

# Alert subType enum.  Restated from vcfcf_core.alerts.loader.VALID_SUBTYPES
# (and install.py's _ALERT_SUBTYPES) because this script ships standalone;
# tests/test_install_alert_subtype.py pins the copies in step.  Wire format:
# knowledge/context/wire-formats/alertdef_symptomset_import.md
# section "Alert subType enum".
function Get-AlertSubType {
    param($AlertData)
    # 19 (Performance) only when absent or null.  An integer string becomes
    # the int; anything outside 18-22 (0, a bool, a float, other text) throws
    # so the caller skips the alert with a warning, as validate would reject it.
    $raw = Get-PropValue $AlertData "sub_type"
    if ($null -eq $raw) { return 19 }
    $value = $null
    if ($raw -is [string]) {
        # \d is any Unicode decimal digit, as Python's int() accepts, so
        # U+0661 U+0669 (Arabic-Indic 19) agrees with the loader.  Digits are summed
        # by hand because [long] parses ASCII only; the sum stops once it is
        # out of range, so an over-Int64 string gets the enum message below
        # instead of a cast error.
        $t = $raw.Trim()
        if ($t -match '^-?\d+$') {
            $n = 0
            foreach ($ch in $t.TrimStart('-').ToCharArray()) {
                $n = $n * 10 + [System.Globalization.CharUnicodeInfo]::GetDecimalDigitValue($ch)
                if ($n -gt 1000) { break }
            }
            $value = if ($t.StartsWith('-')) { -$n } else { $n }
        }
    } elseif ($raw -is [int] -or $raw -is [long]) {
        $value = [long]$raw
    }
    if ($null -eq $value -or $value -lt 18 -or $value -gt 22) {
        throw "sub_type must be one of 18=Availability, 19=Performance, 20=Capacity, 21=Compliance, 22=Configuration; got '$raw'"
    }
    return [int]$value
}

function ConvertTo-AlertWire {
    param($AlertData, [hashtable]$SymptomMap)
    $subType = Get-AlertSubType $AlertData
    $ss = $AlertData.symptom_sets
    $topOp = if ($ss.operator) { $ss.operator.ToUpper() } else { "ALL" }
    $wireSets = @()
    foreach ($s in $ss.sets) {
        $definedOn = if ($s.defined_on) { $s.defined_on.ToUpper() } else { "SELF" }
        $op = if ($s.operator) { $s.operator.ToUpper() } else { "ALL" }
        $symptomIds = @()
        foreach ($sym in $s.symptoms) {
            $sid = $SymptomMap[$sym.name]
            if (-not $sid) { return $null }
            $symptomIds += $sid
        }
        $wireSet = @{
            type = "SYMPTOM_SET"
            relation = $definedOn
            symptomSetOperator = if ($op -eq "ALL") { "AND" } else { "OR" }
            symptomDefinitionIds = $symptomIds
        }
        # Both threshold fields are optional in the loader; a direct read of
        # an absent one throws under StrictMode.
        $thresholdType = Get-PropValue $s "threshold_type"
        $thresholdValue = Get-PropValue $s "threshold_value"
        if ($definedOn -ne "SELF" -and $thresholdType) {
            $wireSet["aggregation"] = $thresholdType
            if ($null -ne $thresholdValue) { $wireSet["value"] = [double]$thresholdValue }
        }
        $wireSets += $wireSet
    }
    $baseSS = if ($wireSets.Count -eq 1) { $wireSets[0] }
              else { @{ type = "SYMPTOM_SET_COMPOSITE"; operator = if ($topOp -eq "ALL") { "AND" } else { "OR" }; "symptom-sets" = $wireSets } }
    $state = @{
        severity = if ($AlertData.criticality) { $AlertData.criticality } else { "AUTO" }
        "base-symptom-set" = $baseSS
        impact = @{ impactType = "BADGE"; detail = if ($AlertData.impact_badge) { $AlertData.impact_badge } else { "HEALTH" } }
    }
    return @{
        name = $AlertData.name
        description = if ($AlertData.description) { $AlertData.description } else { "" }
        adapterKindKey = $AlertData.adapter_kind
        resourceKindKey = $AlertData.resource_kind
        waitCycles = if ($AlertData.wait_cycles) { $AlertData.wait_cycles } else { 1 }
        cancelCycles = if ($AlertData.cancel_cycles) { $AlertData.cancel_cycles } else { 1 }
        type = if ($AlertData.type) { $AlertData.type } else { 16 }
        subType = $subType
        states = @($state)
    }
}

function Uninstall-Symptoms($Ctx) {
    $names = $Ctx.Names
    $symIds = @{}
    $page = 0; $pageSize = 1000
    do {
        $r = Invoke-Api -Method GET -Path "/api/symptomdefinitions" -Query @{ page = "$page"; pageSize = "$pageSize" }
        # Absence here is reported to the operator as "already removed?".
        Assert-LookupOk -Response $r -What "Symptom lookup (uninstall)"
        foreach ($sd in (Get-PropList $r "symptomDefinitions")) {
            if ($null -eq $sd) { continue }
            $sdName = Get-PropValue $sd "name"
            $sdId = Get-PropValue $sd "id"
            if ($sdName -and $sdId -and ($names -contains $sdName)) { $symIds[$sdName] = $sdId }
        }
        $total = Get-PageTotalCount $r
        $page++
    } while (($page * $pageSize) -lt $total)
    foreach ($name in $names) {
        $sid = $symIds[$name]
        if (-not $sid) {
            Write-Warn "Symptom not found (already removed?): $name"
            $Ctx.Warnings.Add("Symptom not found: $name")
            continue
        }
        $r = Invoke-Api -Method DELETE -Path "/api/symptomdefinitions/$sid"
        $sc = Get-StatusCode $r
        if ($sc -eq 200 -or $sc -eq 204) {
            Write-OkRemoved $Ctx "Deleted: $name"
        } else {
            $warn = "Symptom delete failed for '$name' ($sc)"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        }
    }
}

function Uninstall-Alerts($Ctx) {
    $names = $Ctx.Names
    $alertIds = @{}
    $page = 0
    do {
        $r = Invoke-Api -Method GET -Path "/api/alertdefinitions" -Query @{ page = "$page"; pageSize = "1000" }
        # Absence here is reported to the operator as "already removed?".
        Assert-LookupOk -Response $r -What "Alert lookup (uninstall)"
        foreach ($ad in (Get-PropList $r "alertDefinitions")) {
            if ($null -eq $ad) { continue }
            $adName = Get-PropValue $ad "name"
            $adId = Get-PropValue $ad "id"
            if ($adName -and $adId -and ($names -contains $adName)) { $alertIds[$adName] = $adId }
        }
        $total = Get-PageTotalCount $r
        $page++
    } while (($page * 1000) -lt $total)
    foreach ($name in $names) {
        $aid = $alertIds[$name]
        if (-not $aid) {
            Write-Warn "Alert not found (already removed?): $name"
            $Ctx.Warnings.Add("Alert not found: $name")
            continue
        }
        $r = Invoke-Api -Method DELETE -Path "/api/alertdefinitions/$aid"
        $sc = Get-StatusCode $r
        if ($sc -eq 200 -or $sc -eq 204) {
            Write-OkRemoved $Ctx "Deleted: $name"
        } else {
            $warn = "Alert delete failed for '$name' ($sc)"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        }
    }
}

# ---------------------------------------------------------------------------
# Per-type uninstall functions (called by the registry loop)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Verified dashboard delete (issue #378)
#
# The UI deleteTab answers HTTP 200 whether or not it deleted anything: only
# the owner's delete deletes, and a non-owner's (the built-in admin account
# included) is a 200 no-op (measured on 8.18.7, 9.0.2 and 9.1.1: 9.1.1 in
# investigations/dashboard_delete_non_owner_2026-11-18.md, 8.18.7 and 9.0.2 in
# investigations/2026-12-14-dashboard-delete-non-owner-three-versions.md).
# Its content type decides nothing either.  So the uninstall re-lists and reports
# each dashboard deleted, still listed, or not verified, and a survivor fails
# the run (exit 2).  Same rule and texts as install.py's _uninstall_dashboards
# (and the factory's vcfcf_dashboards.ui_client), re-stated because this
# script ships standalone; tests/test_install_dashboard_delete_verify.py pins
# them together.  If one side changes, change both.
# ---------------------------------------------------------------------------
$script:SameIdCopyNote = ("a copy under the same id owned by another account also produces this: when " +
    "two owners hold one id, each account lists only the other's copy, so deleting " +
    "the session's own copy leaves its listing unchanged. A DASHBOARDS content " +
    "export, or a listing as the owner, settles it")

function Format-PyRepr {
    param([string]$Value)
    # Python repr() of a printable str, for the messages install.py prints
    # with !r: backslashes doubled; single quotes unless the value holds a
    # single quote and no double quote; otherwise a single quote is escaped.
    $v = $Value -replace '\\', '\\'
    if ($Value.Contains("'") -and -not $Value.Contains('"')) { return '"' + $v + '"' }
    return "'" + ($v -replace "'", "\'") + "'"
}

function Get-SessionUserName {
    # The /api/auth/currentuser account name (username, else userName), the
    # identity a listed dashboard owner is compared with; $null when it cannot
    # be read.  Never throws, never exits.
    try {
        $resp = Invoke-Api -Method GET -Path "/api/auth/currentuser"
        if ((Get-StatusCode $resp) -ne 200) { return $null }
        foreach ($key in @("username", "userName")) {
            $name = Get-PropValue $resp $key
            if ($name -is [string] -and $name.Trim()) { return $name }
        }
    } catch {
        return $null
    }
    return $null
}

function Get-DashboardDeleteBlockers {
    param($Entry, $SessionUser)
    # install.py _dashboard_delete_blockers: the listed owner differing from
    # the session user (case-insensitive).  That list has at most one entry,
    # so this returns it as one string, or "" when either is unknown.
    $owner = ([string](Get-PropValue $Entry "owner")).Trim()
    if (-not $owner -or -not $SessionUser -or
        $owner.ToLowerInvariant() -eq ([string]$SessionUser).Trim().ToLowerInvariant()) {
        return ""
    }
    return ("listed owner $(Format-PyRepr $owner) differs from session user " +
        "$(Format-PyRepr ([string]$SessionUser)); only the owner's delete deletes " +
        "(measured on 8.18.7, 9.0.2 and 9.1.1)")
}

function Invoke-VerifiedDashboardDelete {
    param([object[]]$Dashboards, [object[]]$Before)
    # install.py _delete_dashboards_verified: delete, re-list, and say per id
    # what happened.  Ids compare case-insensitively.  A delete call that
    # throws propagates.  Only Deleted is success.
    $result = @{
        Deleted      = [System.Collections.Generic.List[object]]::new()
        Remaining    = [System.Collections.Generic.List[object]]::new()
        Unlisted     = [System.Collections.Generic.List[object]]::new()
        Unverifiable = [System.Collections.Generic.List[object]]::new()
        Note         = ""
        Status       = $null
    }
    if ($null -eq $Dashboards -or $Dashboards.Count -eq 0) { return $result }
    $beforeIds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    foreach ($d in $Before) {
        $id = [string](Get-PropValue $d "id")
        if ($id) { $null = $beforeIds.Add($id.ToLowerInvariant()) }
    }
    $targetIds = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    foreach ($t in $Dashboards) { $null = $targetIds.Add(([string]$t.id).ToLowerInvariant()) }
    $status = Remove-Dashboards -Dashboards $Dashboards
    if ($status -is [int]) { $result.Status = $status }
    $listed = [System.Collections.Generic.List[object]]::new()
    foreach ($t in $Dashboards) {
        if ($beforeIds.Contains(([string]$t.id).ToLowerInvariant())) { $listed.Add($t) } else { $result.Unlisted.Add($t) }
    }
    try {
        $afterList = @(Get-AllDashboards -Strict)
    } catch {
        foreach ($t in $listed) { $result.Unverifiable.Add($t) }
        $result.Note = "the listing after the delete could not be read: $($_.Exception.Message)"
        return $result
    }
    $after = @{}
    foreach ($d in $afterList) {
        $id = [string](Get-PropValue $d "id")
        if ($id) { $after[$id.ToLowerInvariant()] = $d }
    }
    $vanished = 0
    foreach ($id in $beforeIds) {
        if (-not $targetIds.Contains($id) -and -not $after.ContainsKey($id)) { $vanished++ }
    }
    if ($vanished -gt 0) {
        foreach ($t in $listed) { $result.Unverifiable.Add($t) }
        $result.Note = ("the listing after the delete lost $vanished dashboard(s) " +
            "that were not targets, so it cannot be trusted")
        return $result
    }
    foreach ($t in $listed) {
        $key = ([string]$t.id).ToLowerInvariant()
        if ($after.ContainsKey($key)) { $result.Remaining.Add($after[$key]) } else { $result.Deleted.Add($t) }
    }
    return $result
}

function Uninstall-Dashboards($Ctx) {
    # Delete the bundle's dashboards by id and verify each by re-listing
    # (issue #378).  A dashboard still listed after the delete, or one whose
    # delete cannot be verified, is a failure (exit 2), never "Deleted".
    $names  = $Ctx.Names
    $allDash = @(Get-AllDashboards)
    $idsByName = @{}
    $ownerOf = @{}
    foreach ($d in $allDash) {
        # Get-PropValue, not dot-access: these are ConvertFrom-Json objects
        # from the UI API, and a thumbnail missing either member is a
        # PropertyNotFoundException that aborts the uninstall partway (#116).
        $dname = Get-PropValue $d "name"
        $did = Get-PropValue $d "id"
        if ($dname -and $did) {
            if (-not $idsByName.ContainsKey($dname)) {
                $idsByName[$dname] = [System.Collections.Generic.List[string]]::new()
            }
            $idsByName[$dname].Add([string]$did)
            $dOwner = [string](Get-PropValue $d "owner")
            if (-not $dOwner) { $dOwner = "-" }
            $ownerOf[[string]$did] = $dOwner
        }
    }
    $toDelete = [System.Collections.Generic.List[object]]::new()
    foreach ($name in $names) {
        if (-not $idsByName.ContainsKey($name)) {
            Write-Warn "Dashboard not found (already removed?): $name"
            $Ctx.Warnings.Add("Dashboard not found: $name")
            continue
        }
        $ids = $idsByName[$name]
        if ($ids.Count -gt 1) {
            # A name-keyed import leaves same-named copies; deleting one of
            # them would leave the other behind under a "Deleted" line.
            # The UI shows no ids, so each copy is named with its owner.
            $copies = @($ids | ForEach-Object { "$_ (owner=$($ownerOf[$_]))" }) -join ", "
            $warn = ("Dashboard '$name': $($ids.Count) dashboards carry this name " +
                "($copies); none deleted. In the VCF Operations UI (Manage " +
                "Dashboards), delete the copies (they show under this name), each " +
                "signed in as its owner, then run the uninstall again")
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
            continue
        }
        $toDelete.Add(@{ id = $ids[0]; name = $name })
    }
    if ($toDelete.Count -eq 0) { return }
    $sessionUser = Get-SessionUserName
    try {
        $res = Invoke-VerifiedDashboardDelete -Dashboards $toDelete.ToArray() -Before $allDash
    } catch {
        $warn = "Dashboard batch delete failed: $_"
        Write-Warn $warn
        $Ctx.Warnings.Add($warn)
        return
    }
    foreach ($d in $res.Deleted) {
        Write-OkRemoved $Ctx "Deleted (gone from the listing): $($d.name)"
        if ($null -ne $Ctx["GoneIds"]) { $Ctx["GoneIds"][([string]$d.id).Trim().ToLowerInvariant()] = $true }
    }
    foreach ($e in $res.Remaining) {
        $eOwner = [string](Get-PropValue $e "owner")
        $why = [string](Get-DashboardDeleteBlockers -Entry $e -SessionUser $sessionUser)
        if ($why) {
            # Not "run the uninstall as the owner": the uninstall refuses any
            # account but admin for dashboards.
            $cause = ("; likely cause: $why. Delete it in the VCF Operations UI (Manage " +
                "Dashboards) signed in as $(Format-PyRepr $eOwner), then run the uninstall again")
        } elseif ($null -eq $sessionUser) {
            $cause = ("; cause unknown: the session user could not be read " +
                "(/api/auth/currentuser), so the listed owner was not compared")
        } else {
            $cause = ("; cause unknown: the listed owner is the session user " +
                "$(Format-PyRepr ([string]$sessionUser)), whose delete deletes on 9.0.2 and 9.1.1")
        }
        $ownerShown = if ($eOwner) { $eOwner } else { "-" }
        $answered = if ($null -ne $res.Status) { " (the delete answered HTTP $($res.Status))" } else { "" }
        $warn = ("Dashboard NOT DELETED: '$(Get-PropValue $e 'name')' ($(Get-PropValue $e 'id'), " +
            "owner=$ownerShown) still listed after the delete$answered$cause; " +
            "$($script:SameIdCopyNote)")
        Write-Warn $warn
        $Ctx.Warnings.Add($warn)
    }
    foreach ($t in @($res.Unverifiable) + @($res.Unlisted)) {
        $reason = if ($res.Note) { $res.Note } else { "not listed before the delete" }
        $warn = "Dashboard delete NOT VERIFIED: '$($t.name)' ($($t.id)): $reason"
        Write-Warn $warn
        $Ctx.Warnings.Add($warn)
    }
}

function Write-OkRemoved($Ctx, [string]$Msg) {
    # install.py _ok_removed: an uninstall OK line for an item this run
    # removed, counted so the closing line never says everything was already
    # absent when something was removed.
    Write-Ok $Msg
    if ($null -eq $Ctx["Removed"]) { $Ctx["Removed"] = [System.Collections.Generic.List[string]]::new() }
    $Ctx["Removed"].Add($Msg)
}

function Get-UninstallAbsentLine([int]$Removed, [int]$NotFound) {
    # install.py _uninstall_absent_line: the closing line of an uninstall with
    # no failure and some items not found.
    if ($Removed -gt 0) {
        return ("Done. Removed $Removed item(s); $NotFound item(s) were " +
            "already absent (not found).")
    }
    return "Done. All targeted content was already absent ($NotFound item(s) not found)."
}

# An uninstall warning that says the item was already absent (every
# "<Type> not found: <name>" line the uninstall functions add).
$script:NotFoundPattern = '^(?:Symptom|Alert|Recommendation|Dashboard|View|Report|Super metric|Custom group) not found: '

function Uninstall-Views($Ctx) {
    $names = $Ctx.Names
    $allViews = Get-AllViews
    # Build name -> {Id, Name} map (keep Name for the delete shape).
    $viewByName = @{}
    foreach ($v in $allViews) {
        # $v.viewDefinitionKey was the worst of the #116 sites: the if/else
        # exists precisely BECAUSE some thumbnails carry viewDefinitionKey and
        # some carry only id, so under StrictMode the condition itself throws
        # on every view of the second kind -- an uninstall that dies with a
        # raw PropertyNotFoundException before deleting anything.
        $vkey = Get-PropValue $v "viewDefinitionKey"
        $vid = if ($vkey) { $vkey } else { Get-PropValue $v "id" }
        $vname = Get-PropValue $v "name"
        if ($vname -and $vid) { $viewByName[$vname] = @{ Id = $vid; Name = $vname } }
    }
    $found = [System.Collections.Generic.List[object]]::new()
    foreach ($name in $names) {
        $entry = $viewByName[$name]
        if (-not $entry) {
            Write-Warn "View not found (already removed?): $name"
            $Ctx.Warnings.Add("View not found: $name")
            continue
        }
        $found.Add(@{ Name = [string]$name; Id = [string]$entry.Id })
    }
    # Issue #396: a view a dashboard or report outside this uninstall still
    # uses is left, the referrers named (exit 3); so is every view when the
    # check itself cannot be completed.
    $blocks = Get-InUseViewBlocks -Ctx $Ctx -Found $found
    foreach ($f in $found) {
        $name = $f.Name
        $entry = $viewByName[$name]
        if ($blocks.ContainsKey($name)) {
            Write-Kept $Ctx "View '$name': $($blocks[$name])"
            continue
        }
        try {
            Remove-View -ViewId $entry.Id -ViewName $entry.Name
            Write-OkRemoved $Ctx "Deleted: $name"
        } catch {
            $warn = "View delete failed for '$name': $_"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        }
    }
}

function Uninstall-Reports($Ctx) {
    $names = $Ctx.Names
    $allReports = Get-AllReports
    $reportByName = @{}
    foreach ($r in $allReports) {
        # Get-PropValue: see Uninstall-Dashboards (#116).
        $rname = Get-PropValue $r "name"
        $rid   = Get-PropValue $r "id"
        if ($rname -and $rid) { $reportByName[$rname] = $rid }
    }
    $toDelete = [System.Collections.Generic.List[object]]::new()
    foreach ($name in $names) {
        if ($reportByName.ContainsKey($name)) {
            $toDelete.Add(@{ Uuid = $reportByName[$name]; Name = $name })
        } else {
            Write-Warn "Report not found (already removed?): $name"
            $Ctx.Warnings.Add("Report not found: $name")
        }
    }
    if ($toDelete.Count -gt 0) {
        try {
            Remove-Reports -Reports $toDelete
            foreach ($r in $toDelete) {
                Write-OkRemoved $Ctx "Deleted: $($r.Name)"
            }
            # Not recorded as gone for the in-use check: the batch delete's
            # answer is not a re-listing.  A report that is really gone is
            # not in the export taken afterwards; one that is still there
            # must count as a referrer.
        } catch {
            $warn = "Report batch delete failed: $_"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        }
    }
}

function Uninstall-Supermetrics($Ctx) {
    $names = $Ctx.Names
    $smIds = Get-SupermetricsByName -Names $names
    foreach ($name in $names) {
        $smId = $smIds[$name]
        if (-not $smId) {
            Write-Warn "Super metric not found (already removed?): $name"
            $Ctx.Warnings.Add("Super metric not found: $name")
            continue
        }
        $sc = Remove-Supermetric -SmId $smId
        if ($sc -eq 200 -or $sc -eq 204) {
            Write-OkRemoved $Ctx "Deleted: $name"
        } elseif ($sc -eq 409) {
            $warn = "Skipped: $name (referenced by other content; use -Force to override)"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        } else {
            $warn = "Super metric delete returned HTTP $sc for '$name'"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        }
    }
}

function Uninstall-CustomGroups($Ctx) {
    $names = $Ctx.Names
    $cgIds = Find-CustomGroupIds -Names $names
    $found = [System.Collections.Generic.List[object]]::new()
    foreach ($name in $names) {
        $cgId = $cgIds[$name]
        if (-not $cgId) {
            Write-Warn "Custom group not found (already removed?): $name"
            $Ctx.Warnings.Add("Custom group not found: $name")
            continue
        }
        $found.Add(@{ Name = [string]$name; Id = [string]$cgId })
    }
    # Issue #396: a group a policy, a dashboard or another custom group
    # outside this uninstall still uses is left, the referrers named.
    $blocks = Get-InUseGroupBlocks -Ctx $Ctx -Found $found
    foreach ($f in $found) {
        $name = $f.Name
        $cgId = $f.Id
        if ($blocks.ContainsKey($name)) {
            Write-Kept $Ctx "Custom group '$name': $($blocks[$name])"
            continue
        }
        $sc = Remove-CustomGroup -GroupId $cgId
        if ($sc -eq 200 -or $sc -eq 204) {
            Write-OkRemoved $Ctx "Deleted: $name"
        } else {
            $warn = "Custom group delete returned HTTP $sc for '$name'"
            Write-Warn $warn
            $Ctx.Warnings.Add($warn)
        }
    }
}

# ---------------------------------------------------------------------------
# Per-bundle install / uninstall helpers
# ---------------------------------------------------------------------------

function Invoke-InstallBundle {
    param($Bundle, $GlobalCtx, [ref]$Step, $TotalSteps)
    $manifest = $Bundle.Manifest
    $bname = Get-BundleDisplayName $Bundle

    $active = @($script:ContentRegistry | Where-Object {
        Test-BundleRunsEntry -Bundle $Bundle -Entry $_
    } | Sort-Object { $_.InstallOrder })

    $warnings = [System.Collections.Generic.List[string]]::new()
    # Advisories are collected separately from warnings: they never affect the
    # exit code.  They are handed to the caller through $GlobalCtx rather than
    # the return value so this function's return shape stays a plain warnings
    # list (a second returned object would be flattened into the same stream).
    $advisories = [System.Collections.Generic.List[string]]::new()
    $ctx = @{
        BundleDir  = $Bundle.Dir
        Manifest   = $manifest
        Marker     = $GlobalCtx.Marker
        OwnerId    = $GlobalCtx.OwnerId
        Warnings   = $warnings
        Advisories = $advisories
        Names      = @()
        # Shared with $GlobalCtx (same List object), so every bundle's
        # dashboards land in one end-of-run materialization check.
        ImportedDashboards = $null
        # Shared with $GlobalCtx too: every NOT CONFIRMED verdict of the run.
        Unconfirmed = $null
    }
    if ($GlobalCtx.ContainsKey("ImportedDashboards")) {
        $ctx.ImportedDashboards = $GlobalCtx["ImportedDashboards"]
    }
    if ($GlobalCtx.ContainsKey("Unconfirmed")) {
        $ctx.Unconfirmed = $GlobalCtx["Unconfirmed"]
    }
    $ctx.ReportFeatureVersion = $GlobalCtx["ReportFeatureVersion"]
    $ctx.LicenseHint = $GlobalCtx["LicenseHint"]

    foreach ($entry in $active) {
        $Step.Value++
        Write-Step $Step.Value $TotalSteps "[$bname] $($entry.InstallLabel)"
        & $entry.InstallFn $ctx
    }
    # $null -ne, not truthiness: an empty collection is falsy in PowerShell,
    # so a plain "if ($GlobalCtx.Advisories)" would drop every advisory from
    # the first bundle that produced one.
    if ($null -ne $GlobalCtx.Advisories) {
        foreach ($a in $advisories) { $GlobalCtx.Advisories.Add("[$bname] $a") }
    }
    return $warnings
}

# The content types that can use a view or a custom group.  A run removes
# these for EVERY selected bundle before it checks any view or custom group
# for use (issue #396): a dashboard of a later bundle is excused as a
# referrer only by being gone, never by being listed for removal (its delete
# can be refused, and the view it shows would already be deleted).
$script:UninstallReferrerTypes = @("dashboards", "reports")

function Invoke-UninstallBundle {
    param($Bundle, $GlobalCtx, [ref]$Step, $TotalSteps, [string]$Phase = "")
    # install.py _uninstall_one_bundle.  -Phase "referrers" runs only the
    # dashboard and report steps, "rest" every other step, "" all in order.
    $manifest = $Bundle.Manifest
    $bname = Get-BundleDisplayName $Bundle

    $active = @($script:ContentRegistry | Where-Object {
        $_.UninstallFn -ne $null -and $_.UninstallOrder -ne $null -and
        (@(Get-BundleUninstallNames -Bundle $Bundle -ContentType $_.ContentType).Count -gt 0) -and
        ($Phase -eq "" -or
            (($script:UninstallReferrerTypes -ccontains $_.ContentType) -eq ($Phase -eq "referrers")))
    } | Sort-Object { $_.UninstallOrder })

    $warnings = [System.Collections.Generic.List[string]]::new()
    # Shared with the global ctx (same list) so the closing line counts every
    # bundle's removals; a caller without one gets its own.
    $removed = $null
    if ($null -ne $GlobalCtx -and $GlobalCtx -is [System.Collections.IDictionary]) { $removed = $GlobalCtx["Removed"] }
    if ($null -eq $removed) { $removed = [System.Collections.Generic.List[string]]::new() }
    $ctx = @{
        BundleDir = $Bundle.Dir
        Manifest  = $manifest
        Warnings  = $warnings
        Force     = $Force
        Names     = @()
        Removed   = $removed
    }
    # Shared with the global ctx, like Removed: what was deliberately left
    # (exit 3), and the dashboard ids this run has verified gone (the in-use
    # check does not count them as referrers).
    foreach ($shared in @("Kept", "GoneIds")) {
        if ($null -ne $GlobalCtx -and $GlobalCtx -is [System.Collections.IDictionary] -and
                $null -ne $GlobalCtx[$shared]) {
            $ctx[$shared] = $GlobalCtx[$shared]
        }
    }
    if ($null -eq $ctx["Kept"]) { $ctx["Kept"] = [System.Collections.Generic.List[string]]::new() }
    if ($null -eq $ctx["GoneIds"]) { $ctx["GoneIds"] = New-OrdinalTable }

    foreach ($entry in $active) {
        $names = @(Get-BundleUninstallNames -Bundle $Bundle -ContentType $entry.ContentType)
        if ($names.Count -eq 0) { continue }
        $Step.Value++
        $label = $entry.UninstallLabel -replace '\.\.\.', " ($($names.Count))..."
        Write-Step $Step.Value $TotalSteps "[$bname] $label"
        $ctx.Names = $names
        & $entry.UninstallFn $ctx
    }
    return $warnings
}

# ---------------------------------------------------------------------------
# Install flow
# ---------------------------------------------------------------------------
function Invoke-Install {
    param($SelectedBundles)

    # Count total steps
    $totalContentSteps = 0
    foreach ($b in $SelectedBundles) {
        $totalContentSteps += @($script:ContentRegistry | Where-Object {
            Test-BundleRunsEntry -Bundle $b -Entry $_
        }).Count
    }
    $TOTAL = 3 + $totalContentSteps

    Write-Host ""
    Write-Host "Installing $($SelectedBundles.Count) bundle(s) onto $($script:OpsHost)..."

    $step = 0

    $step++
    Write-Step $step $TOTAL "Authenticating as $($script:User)@$($script:OpsHost) (auth: $($script:AuthSource)) ..."
    Authenticate
    Write-Ok "Authenticated"

    $step++
    Write-Step $step $TOTAL "Discovering instance marker filename..."
    $marker = Get-MarkerFilename
    Write-Ok "Marker: $marker"

    $step++
    Write-Step $step $TOTAL "Resolving current user ID..."
    $ownerId = Get-OwnerId
    Write-Ok "Owner user ID: $ownerId"

    # Before anything is imported: a widget type this instance's version
    # cannot import loses every dashboard in the import (issue #199).
    Invoke-WidgetFloorPreflight -Bundles $SelectedBundles
    # And a report feature this version refuses loses its template (#369).
    $reportFeatureVersion = Invoke-ReportFeaturePreflight -Bundles $SelectedBundles
    # And an 8.x instance whose every license expired drops super metrics,
    # views and reports while reporting the import finished.
    $license = Invoke-LicensePreflight -Bundles $SelectedBundles -Ignore ([bool]$IgnoreExpiredLicense)

    $allAdvisories = [System.Collections.Generic.List[string]]::new()
    if ($license.Note) { $allAdvisories.Add($license.Note) }
    $globalCtx = @{
        Marker     = $marker
        OwnerId    = $ownerId
        Advisories = $allAdvisories
        # (id, name) of every dashboard this run imported, for the
        # end-of-run materialization check.
        ImportedDashboards = [System.Collections.Generic.List[object]]::new()
        # @{ Read; Version } from the report feature preflight (issue #369).
        ReportFeatureVersion = $reportFeatureVersion
        # $false when the instance is known not to be 8.x (no 8.18.7 hint).
        LicenseHint = $license.LicenseHint
        # Every NOT CONFIRMED verdict of the run (Add-ImportUnconfirmed); the
        # summary's wording keys on this, never on the attention text.
        Unconfirmed = [System.Collections.Generic.List[string]]::new()
    }

    $allWarnings = [System.Collections.Generic.List[string]]::new()
    $stepRef = [ref]$step
    foreach ($b in $SelectedBundles) {
        $warnings = Invoke-InstallBundle -Bundle $b -GlobalCtx $globalCtx -Step $stepRef -TotalSteps $TOTAL
        $step = $stepRef.Value
        foreach ($w in $warnings) { $allWarnings.Add($w) }
    }

    # Post-import materialization check (#255, parity with install.py #244).
    # STALLED lines join the warnings (exit 2); the rest are attention notes.
    $mat = Invoke-MaterializationReport -Dashboards $globalCtx.ImportedDashboards `
        -Skip:$SkipMaterializationCheck -RequestedWait $MaterializationWait -OwnerId ([string]$ownerId)
    foreach ($w in $mat.Warnings) { $allWarnings.Add($w) }
    $matNotes = $mat.Notes.ToArray()
    $unconfirmed = $globalCtx.Unconfirmed.Count -gt 0

    Write-Host ""
    if ($allWarnings.Count -gt 0) {
        # Materialization lines are classified by their prefix, never by the
        # substring test: a dashboard or resource name containing "enable" or
        # "resolve" must not read as a super metric enable failure.  Enable
        # warnings print first, then the rest, as install.py does.
        $enableWarns = [System.Collections.Generic.List[string]]::new()
        $enableSet = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
        foreach ($w in $allWarnings) {
            if (-not $w.StartsWith("MATERIALIZATION ", [System.StringComparison]::Ordinal) -and
                ($w -like "*enable*" -or $w -like "*resolve*")) {
                $enableWarns.Add($w)
                $null = $enableSet.Add($w)
            }
        }
        $otherWarns = [System.Collections.Generic.List[string]]::new()
        foreach ($w in $allWarnings) { if (-not $enableSet.Contains($w)) { $otherWarns.Add($w) } }
        # An error-severity import shortfall: the content is not on the
        # instance and will not appear, so the run must not end on the
        # "expected, refresh after ~5 minutes" note (install.py does the same).
        $lost = [System.Collections.Generic.List[string]]::new()
        foreach ($w in $otherWarns) {
            if ($w.StartsWith($script:ShortfallPrefix, [System.StringComparison]::Ordinal)) { $lost.Add($w) }
        }
        Write-Host "Done with $($enableWarns.Count + $otherWarns.Count) warning(s):"
        foreach ($w in $enableWarns) { Write-Host "  WARN  $w" }
        foreach ($w in $otherWarns) {
            if ($lost.Contains($w)) { Write-Host "  ERROR  $w" } else { Write-Host "  WARN  $w" }
        }
        if ($enableWarns.Count -gt 0) {
            Write-Host "Content was imported but one or more super metrics could not be enabled."
        }
        Write-Host ""
        if ($lost.Count -eq 0) {
            Write-Host "NOTE: VCF Operations needs roughly 5 minutes to finish ingesting and"
            Write-Host "configuring imported content. Until that completes:"
            Write-Host "  - Dashboards may render with empty widgets"
            Write-Host "  - View columns may show 'No data'"
            Write-Host "  - Newly enabled super metrics will report no values"
            Write-Host "This is expected. Refresh after ~5 minutes."
        }
        Write-MaterializationTrailer -Notes $matNotes
        Write-AdvisoryTrailer -Advisories $allAdvisories.ToArray() -Unconfirmed $unconfirmed
        foreach ($line in (Get-LostImportLines -Lost $lost.ToArray())) { Write-Host $line }
        exit 2
    } else {
        if ($allAdvisories.Count -gt 0 -or $matNotes.Count -gt 0) {
            # Not "below": the 5-minute NOTE block prints between this line
            # and the advisories, so the list is seven lines away, not
            # immediately under.  The ordering is deliberate (NOTE is
            # boilerplate, the advisory is the delta and must be the last
            # thing the operator reads), so the wording moves.
            Write-Host (Get-AttentionDoneLine -Unconfirmed $unconfirmed)
        } else {
            Write-Host "Done. All content installed successfully."
        }
        Write-Host ""
        Write-Host "NOTE: VCF Operations needs roughly 5 minutes to finish ingesting and"
        Write-Host "configuring imported content. Until that completes:"
        Write-Host "  - Dashboards may render with empty widgets"
        Write-Host "  - View columns may show 'No data'"
        Write-Host "  - Newly enabled super metrics will report no values"
        Write-Host "This is expected. Refresh after ~5 minutes."
        Write-MaterializationTrailer -Notes $matNotes
        Write-AdvisoryTrailer -Advisories $allAdvisories.ToArray() -Unconfirmed $unconfirmed
    }
}

# ---------------------------------------------------------------------------
# Uninstall flow
# ---------------------------------------------------------------------------
function Invoke-Uninstall {
    param($SelectedBundles)

    # Check if any bundle needs UI (dashboards/views) across all selected.
    $needUi = $false
    foreach ($b in $SelectedBundles) {
        foreach ($e in $script:ContentRegistry) {
            if ($e.NeedsUi -and $e.UninstallFn -ne $null) {
                if (@(Get-BundleUninstallNames -Bundle $b -ContentType $e.ContentType).Count -gt 0) {
                    $needUi = $true; break
                }
            }
        }
        if ($needUi) { break }
    }

    # Dashboard, view, and report deletion goes through the UI layer which is
    # locked to the admin account.  The early guard in the entry point catches
    # this when the user is already known; this guard covers the interactive
    # case where the user was entered at the Get-Credentials prompt.
    if ($needUi -and $script:User -ne "admin") {
        Write-Error ("ERROR: Dashboard, view, and report uninstall requires the 'admin' account.`n" +
                     "       VCF Ops locks imported content to admin ownership. Only the`n" +
                     "       admin user's UI session can delete them.`n" +
                     "       Re-run with -User admin (or set `$env:VCFOPS_USER='admin').")
        exit 1
    }

    # Count total steps
    $totalContentSteps = 0
    foreach ($b in $SelectedBundles) {
        $totalContentSteps += @($script:ContentRegistry | Where-Object {
            $_.UninstallFn -ne $null -and $_.UninstallOrder -ne $null -and
            (@(Get-BundleUninstallNames -Bundle $b -ContentType $_.ContentType).Count -gt 0)
        }).Count
    }

    $TOTAL = 1 + $totalContentSteps
    if ($needUi) { $TOTAL += 2 }

    Write-Host ""
    Write-Host "Uninstalling $($SelectedBundles.Count) bundle(s) from $($script:OpsHost)..."
    if ($Force) { Write-Host "(-Force: views and custom groups are deleted without the in-use check)" }
    Write-Host "Content to remove:"
    foreach ($b in $SelectedBundles) {
        $bname = Get-BundleDisplayName $b
        Write-Host "  Bundle: $bname"
        foreach ($e in $script:ContentRegistry) {
            if ($e.UninstallFn -ne $null -and $e.UninstallOrder -ne $null) {
                $names = @(Get-BundleUninstallNames -Bundle $b -ContentType $e.ContentType)
                if ($names.Count -gt 0) {
                    Write-Host "    $($e.ContentType.Substring(0,1).ToUpper() + $e.ContentType.Substring(1)) ($($names.Count)): $($names -join ', ')"
                }
            }
        }
    }

    $hasAnything = $false
    foreach ($b in $SelectedBundles) {
        foreach ($e in $script:ContentRegistry) {
            if ($e.UninstallFn -ne $null -and @(Get-BundleUninstallNames -Bundle $b -ContentType $e.ContentType).Count -gt 0) {
                $hasAnything = $true; break
            }
        }
        if ($hasAnything) { break }
    }
    if (-not $hasAnything) {
        Write-Host "  (nothing to remove -- bundles contain no removable content)"
        exit 0
    }

    $allWarnings = [System.Collections.Generic.List[string]]::new()
    $step = 0

    $step++
    Write-Step $step $TOTAL "Authenticating as $($script:User)@$($script:OpsHost) (auth: $($script:AuthSource)) ..."
    Authenticate
    Write-Ok "Authenticated"

    if ($needUi) {
        $step++
        Write-Step $step $TOTAL "Starting UI session (for dashboard/view/report delete)..."
        Start-UISession
        Write-Ok "UI session established"
    }

    $globalCtx = @{
        Force   = $Force
        Removed = [System.Collections.Generic.List[string]]::new()
        # Every item deliberately left on the instance (exit 3).
        Kept    = [System.Collections.Generic.List[string]]::new()
        # Dashboard ids this run has verified gone (in-use check).
        GoneIds = (New-OrdinalTable)
    }
    $stepRef = [ref]$step
    # Everything from the login on runs under try/finally: an open /ui/
    # session holds the account's slot (the next login answers
    # concurrentSessionDetected), so every way out, an unhandled error, a
    # fatal exit and Ctrl-C included, logs out and says how that went.
    try {
        # Every bundle's dashboards and reports first, then everything
        # else: see $script:UninstallReferrerTypes.
        foreach ($phase in @("referrers", "rest")) {
            foreach ($b in $SelectedBundles) {
                $warnings = Invoke-UninstallBundle -Bundle $b -GlobalCtx $globalCtx -Step $stepRef `
                    -TotalSteps $TOTAL -Phase $phase
                $step = $stepRef.Value
                foreach ($w in $warnings) { $allWarnings.Add($w) }
            }
        }
    } finally {
        if ($needUi) {
            # Always the last step, also when an error cut the deletes short.
            Write-Step $TOTAL $TOTAL "Closing UI session..."
            Write-UiLogoutResult (Stop-UISession)
        }
    }

    $kept = $globalCtx.Kept
    $failures = @($allWarnings | Where-Object { $_ -cnotmatch $script:NotFoundPattern })
    Write-Host ""
    if ($kept.Count -gt 0 -and $failures.Count -eq 0) {
        # Nothing failed, but something listed is still there on purpose.
        $lead = ""
        if ($globalCtx.Removed.Count -eq 0) { $lead = "NOTHING REMOVED: " }
        Write-Host ("Done. $lead$($kept.Count) item(s) were deliberately left on the instance " +
            "(removed $($globalCtx.Removed.Count)):")
        foreach ($k in $kept) { Write-Host "  KEPT  $k" }
        exit 3
    }
    if ($allWarnings.Count -gt 0) {
        # By the "<Type> not found: " prefix, never a substring: a failure line
        # quoting a content name that contains "not found" must not read as
        # already absent and exit 0 (issue #378; install.py _NOT_FOUND_RE).
        $notFound     = @($allWarnings | Where-Object { $_ -cmatch $script:NotFoundPattern })
        $realFailures = @($allWarnings | Where-Object { $_ -cnotmatch $script:NotFoundPattern })
        if ($realFailures.Count -gt 0) {
            Write-Host "Done with errors ($($realFailures.Count) delete failure(s)):"
            foreach ($w in $realFailures) { Write-Host "  WARN  $w" }
            foreach ($k in $kept) { Write-Host "  KEPT  $k" }
            if ($notFound.Count -gt 0) {
                Write-Host "  ($($notFound.Count) item(s) were already absent)"
            }
            exit 2
        } else {
            Write-Host (Get-UninstallAbsentLine $globalCtx.Removed.Count $notFound.Count)
        }
    } else {
        Write-Host "Done. All content removed successfully."
    }
}

# ---------------------------------------------------------------------------
# Entry point: discover bundles, select, resolve credentials, fork on mode
# ---------------------------------------------------------------------------

$script:OpsHost  = $OpsHost
$script:User     = $User
$script:Password = $Password
$script:AuthSource = $AuthSource

$allBundles = @(Get-Bundles)
if ($allBundles.Count -eq 0) {
    Write-Error "ERROR: No bundles found. Expected bundles\<slug>\bundle.json or a legacy content\ directory."
    exit 1
}

$modeLabel = if ($Uninstall) { "uninstall" } else { "install" }
$selected = @(Select-Bundles -Bundles $allBundles -Mode $modeLabel)
Show-SelectionSummary -SelectedBundles $selected -Mode $modeLabel

# Early admin-guard: if any selected bundle requires the UI session
# (dashboards/views/reports uninstall), check the user before prompting for
# credentials or printing any further output.  When the user is already known
# from -User / VCFOPS_USER, this fires immediately after bundle selection.
# When the user is not yet known (interactive), Invoke-Uninstall enforces it
# a second time after Get-Credentials resolves the interactive value.
if ($Uninstall) {
    $_uiNeeded = $false
    foreach ($_b in $selected) {
        foreach ($_e in $script:ContentRegistry) {
            if ($_e.NeedsUi -and $_e.UninstallFn -ne $null) {
                if (@(Get-BundleUninstallNames -Bundle $_b -ContentType $_e.ContentType).Count -gt 0) {
                    $_uiNeeded = $true; break
                }
            }
        }
        if ($_uiNeeded) { break }
    }
    if ($_uiNeeded -and $script:User -and $script:User -ne "admin") {
        Write-Error ("ERROR: Dashboard, view, and report uninstall requires the 'admin' account.`n" +
                     "       VCF Ops locks imported content to admin ownership. Only the`n" +
                     "       admin user's UI session can delete them.`n" +
                     "       Re-run with -User admin (or set `$env:VCFOPS_USER='admin').")
        exit 1
    }
}

$credMode = if ($Uninstall) { "uninstaller" } else { "installer" }
Get-Credentials -Mode $credMode

# If the interactive SSL prompt in Get-Credentials was declined, promote that
# answer to the real -SkipSslVerify switch (every per-request PS 7+ call site
# reads $SkipSslVerify) and apply the same bypass logic that ran earlier for
# the flag.  This block cannot have run already: the prompt only appears when
# $SkipSslVerify was $false.
if ($script:SslPromptDeclined) {
    Set-Variable -Name SkipSslVerify -Value ([switch]$true) -Scope Script
    Write-Warning "TLS certificate verification disabled."
    Disable-CertificateValidationLegacy
}

$script:BaseUrl = "https://$($script:OpsHost)/suite-api"

if ($Uninstall) {
    Invoke-Uninstall -SelectedBundles $selected
} else {
    Invoke-Install -SelectedBundles $selected
}
