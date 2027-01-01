# Behaviour harness for three things install.ps1 gained with template
# 2027-01-01-3, each pinned to install.py by the Python tests that drive it:
#
#   - recommendations (issue #393): Install-Alerts imports the bundle's
#     recommendations, attaches them to each alert and reads both back;
#     Uninstall-Recommendations deletes the ones the bundle owns.
#   - the in-use check (issue #396): a view or custom group other content
#     still uses is left, named, and the uninstall exits 3.
#   - the uninstall's /ui/ session: closed on every way out, and reported
#     closed only on a confirmed 302.
#
# Modes, chosen by the scenario's "mode":
#   "pure":      one template function per case, no I/O.
#   "install":   Install-Alerts as shipped, against scripted Suite API
#                answers.
#   "uninstall": Invoke-Uninstall as shipped (its exit code is this
#                process's), against scripted answers, a scripted export zip
#                and a scripted logout answer.
#
# Scripted answers ("routes"): "<METHOD> <path>" -> a list of
# { status; body } consumed in order, the last one repeating.  A call with no
# route is a harness error, so nothing the template sends goes unseen.  Every
# call is appended to <out>.calls as one JSON line.
#
# "emulate51": true replaces ConvertFrom-Json with a proxy that passes
# -NoEnumerate, which is how Windows PowerShell 5.1 emits a top-level JSON
# array (one object, never enumerated), so a pwsh 7 host exercises the 5.1
# parse path of alerts.json and recommendations.json.
#
# Usage: <pwsh|powershell> -NoProfile -NonInteractive -ExecutionPolicy Bypass
#        -File <this> <install.ps1> <scenario.json> <out.json>
#
# pwsh 7 on the POSIX hosts; Windows PowerShell 5.1 is proven only by a
# windows-latest run with VCFCF_PS_EXE=powershell.  No credential appears in
# any scenario.
param(
    [Parameter(Mandatory = $true)][string]$TemplatePath,
    [Parameter(Mandatory = $true)][string]$ScenarioPath,
    [Parameter(Mandatory = $true)][string]$OutPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
if ($PSVersionTable.PSVersion.Major -lt 6) {
    try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
}
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($TemplatePath, [ref]$tokens, [ref]$errors)
if ($errors) { throw "install.ps1 has parse errors: $errors" }

$scenario = Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8 | ConvertFrom-Json
$mode = [string]$scenario.mode
$emulate51 = [bool](Get-Member -InputObject $scenario -Name "emulate51") -and [bool]$scenario.emulate51
if ($emulate51 -and $PSVersionTable.PSVersion.Major -ge 6) {
    # Defined after the scenario is read, so only the template's code sees it.
    function ConvertFrom-Json {
        param([Parameter(ValueFromPipeline = $true)]$InputObject)
        process {
            Microsoft.PowerShell.Utility\ConvertFrom-Json -InputObject $InputObject -NoEnumerate
        }
    }
}

# Everything the three modes run, as shipped.  Not in the list, and so
# replaced by the stubs below: Invoke-Api, Invoke-ApiText, Import-ContentZip,
# Export-ContentZip, Get-ServerTimeMs, Authenticate, Start-UISession,
# Invoke-UiHttp, Close-UiHttp, Get-AllViews, Get-AllDashboards, Remove-View,
# Remove-Dashboards, Get-AllReports, Remove-Reports.
$want = @(
    "Write-Ok", "Write-Warn", "Write-Step", "Get-PropValue", "Get-PropList", "Get-PageTotalCount",
    "Get-StatusCode", "Assert-LookupOk", "Load-JsonFile", "ConvertTo-OneLine", "Format-PyRepr",
    "Test-MatMapping", "Get-MatMembers", "Get-MatJsonArray", "ConvertFrom-MatJson",
    "Test-MatIncomplete", "Get-MatQuoted",
    # the registry loop
    "Get-BundleDisplayName", "Get-BundleUninstallNames", "Invoke-UninstallBundle",
    "Invoke-Uninstall", "Write-OkRemoved",
    "Uninstall-Dashboards", "Invoke-VerifiedDashboardDelete", "Get-DashboardDeleteBlockers",
    "Uninstall-Reports",
    "Get-SessionUserName",
    "Get-UninstallAbsentLine", "Get-GroupName", "Find-CustomGroupIds", "Remove-CustomGroup",
    "Uninstall-Alerts", "Uninstall-Views", "Uninstall-CustomGroups", "Uninstall-Symptoms",
    # alerts
    "Get-AlertSubType", "ConvertTo-AlertWire", "Install-Alerts",
    # shared by the new code
    "Write-Kept", "Test-FactoryName", "New-OrdinalTable",
    # recommendations (issue #393)
    "Get-BundleRecommendations", "Get-RecommendationsXml", "New-RecommendationsZip", "New-ZipBytes",
    "Get-AlertPriorityMap", "Get-AttachedRecommendationKeys", "Format-PriorityMap",
    "Get-PriorityMapMismatch", "Get-RecsDropRefusedOnly", "Get-AllAlertDefinitions",
    "Get-RecommendationPath", "Test-RecommendationPresent", "Add-InstallFailure",
    "Install-Recommendations", "Uninstall-Recommendations",
    # the import verdict Install-Recommendations reports through
    "Get-ImportCountFindings", "ConvertTo-WholeCount", "Get-ImportShortfallMessage",
    "Get-ImportUninterpretableMessage", "Add-ImportShortfalls", "Get-StateWord",
    "Get-ImportStateMessage", "Get-ImportNotImportedMessage", "Get-ImportTypeVerdict",
    "Add-ImportUnconfirmed", "Get-EntryCounts", "Get-StateKey", "Test-ShapeCounter",
    "Get-StrictImportShape", "Get-TailText", "Get-StrictCounts", "Get-StrictImportVerdict",
    "Get-CtxLicenseHint", "Add-ImportVerdict",
    # the in-use check (issue #396)
    "Test-InUseWhole", "ConvertFrom-InUseXmlText", "Get-InUseMember", "Read-InUseZipEntryText",
    "Read-InUseInnerZipText", "Read-InUseExport", "Get-InUseDashboardText",
    "Get-InUseViewReferrers", "Get-InUseUnbuilt", "Test-InUseSameKind", "Get-InUseGroupDashboards",
    "Test-InUseMentions", "Get-InUseGroupRestReferrers", "Get-InUseGroupKind",
    "Get-CustomGroupsWithPolicy", "Get-PolicyNames", "Get-InUseSkipIds", "Get-InUseData",
    "Get-InUseUncheckedReason", "Get-InUseViewBlocks", "Get-InUseGroupBlocks",
    # the /ui/ logout
    "Stop-UISession", "Get-UiLogoutUnconfirmedMessage", "Write-UiLogoutResult")
$found = New-Object System.Collections.Generic.List[string]
$fns = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)
foreach ($f in $fns) {
    if ($want -contains $f.Name) {
        Invoke-Expression $f.Extent.Text
        $found.Add($f.Name)
    }
}
foreach ($w in $want) {
    if ($found -notcontains $w) { throw "function $w not found in install.ps1" }
}

# Script-scope constants are replayed from the template's own AST, never
# restated here.  By name or prefix, and top-level only: replaying an
# assignment made inside a function would run it out of context.
$replayed = 0
foreach ($st in $ast.EndBlock.Statements) {
    if ($st -isnot [System.Management.Automation.Language.AssignmentStatementAst]) { continue }
    $left = $st.Left.Extent.Text
    if ($left -like '$script:Rec*' -or $left -like '$script:InUse*' -or
        $left -like '$script:Shortfall*' -or $left -eq '$script:UnconfirmedPrefix' -or
        $left -eq '$script:NotFoundPattern' -or $left -eq '$script:UiLogoutTimeoutS' -or
        $left -eq '$script:ContentRegistry' -or $left -like '$script:Mat*' -or
        $left -eq '$script:ExpiredLicenseHint' -or $left -eq '$script:NeutralImportTail' -or
        $left -eq '$script:StrictImportTypes' -or $left -eq '$script:UninstallReferrerTypes' -or
        $left -eq '$script:SameIdCopyNote') {
        Invoke-Expression $st.Extent.Text
        $replayed++
    }
}
if ($replayed -lt 12) { throw "expected the Rec*/InUse*/registry constants, replayed $replayed" }

# --- scripted Suite API ---------------------------------------------------------
$script:CallsPath = "$OutPath.calls"
Set-Content -LiteralPath $script:CallsPath -Value "" -Encoding UTF8 -NoNewline
$script:Cursor = @{}
$script:BaseUrl = "https://ops.example.test/suite-api"
$script:OpsHost = "ops.example.test"
$script:User = "admin"
$script:AuthSource = "local"
$script:Token = "t"
$script:WebSession = $null
$script:CsrfToken = $null
$SkipSslVerify = $false

function Add-Call {
    param([string]$Method, [string]$Path, $Body = $null)
    $line = [ordered]@{ method = $Method; path = $Path }
    if ($null -ne $Body) { $line["body"] = ($Body | Microsoft.PowerShell.Utility\ConvertTo-Json -Depth 20 -Compress) }
    Add-Content -LiteralPath $script:CallsPath -Encoding UTF8 `
        -Value ($line | Microsoft.PowerShell.Utility\ConvertTo-Json -Depth 5 -Compress)
}

function Get-Route {
    param([string]$Method, [string]$Path)
    $key = "$Method $Path"
    $prop = $null
    if ($null -ne $scenario.PSObject.Properties["routes"]) { $prop = $scenario.routes.PSObject.Properties[$key] }
    if ($null -eq $prop) { throw "HARNESS: no scripted answer for '$key'" }
    $answers = @($prop.Value)
    $i = 0
    if ($script:Cursor.ContainsKey($key)) { $i = $script:Cursor[$key] }
    $script:Cursor[$key] = $i + 1
    if ($i -ge $answers.Count) { $i = $answers.Count - 1 }
    return $answers[$i]
}

function Get-RouteText {
    param($Answer)
    $body = $Answer.body
    if ($null -eq $body) { return "" }
    if ($body -is [string]) { return $body }
    return ($body | Microsoft.PowerShell.Utility\ConvertTo-Json -Depth 30 -Compress)
}

function Invoke-Api {
    param([string]$Method, [string]$Path, [hashtable]$Headers = @{}, [object]$Body = $null,
          [hashtable]$Query = @{})
    Add-Call $Method $Path $Body
    $a = Get-Route $Method $Path
    if ([int]$a.status -ge 200 -and [int]$a.status -lt 300) {
        # What Invoke-RestMethod hands back: the parsed answer.
        $text = Get-RouteText $a
        if (-not $text) { return "" }
        return (Microsoft.PowerShell.Utility\ConvertFrom-Json -InputObject $text)
    }
    return @{ __statusCode = [int]$a.status; __body = (Get-RouteText $a); __error = $null }
}

function Invoke-ApiText {
    param([string]$Method, [string]$Path, [object]$Body = $null)
    Add-Call $Method $Path $Body
    $a = Get-Route $Method $Path
    return @{ Status = [int]$a.status; Text = (Get-RouteText $a) }
}

function Import-ContentZip {
    param([byte[]]$ZipBytes, [string]$Label, [int]$TimeoutSeconds = 180, [int]$Retries = 4)
    # The zip the template built is saved, so the test reads what was sent.
    [System.IO.File]::WriteAllBytes("$OutPath.import.zip", $ZipBytes)
    Add-Call "IMPORT" $Label
    return $scenario.import_result
}

function Export-ContentZip {
    param([string]$Scope, [string[]]$ContentTypes, [string]$Label, [int]$TimeoutSeconds = 180)
    Add-Call "EXPORT" "$Scope $($ContentTypes -join ',')"
    if ($null -ne $scenario.PSObject.Properties["export_error"] -and $scenario.export_error) {
        throw [string]$scenario.export_error
    }
    return ,([System.IO.File]::ReadAllBytes([string]$scenario.export_zip))
}

function Get-ServerTimeMs {
    if ($null -eq $scenario.PSObject.Properties["now_ms"]) { return $null }
    return $scenario.now_ms
}

function Authenticate { Add-Call "AUTH" "token" }
function Start-UISession {
    Add-Call "UI" "login"
    $script:WebSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    $script:CsrfToken = "csrf"
}
function Close-UiHttp { }
function Invoke-UiHttp {
    param([string]$Method, [string]$Uri, [string]$Body, [int]$TimeoutSeconds = 0)
    Add-Call "UI" "logout timeout=$TimeoutSeconds"
    $answer = [string]$scenario.logout
    if ($answer -eq "throw") { throw "connection reset" }
    return @{ Status = [int]$answer; Content = ""; SetCookie = @(); Location = $null }
}
function Get-AllViews {
    Add-Call "UI" "list views"
    if ($null -ne $scenario.PSObject.Properties["views_crash"] -and $scenario.views_crash) {
        # Not a delete failure the uninstall catches: an error nothing
        # handles (the try/finally must still log out).
        throw [System.InvalidOperationException]::new("simulated crash in the delete phase")
    }
    return ,@($scenario.views)
}
function Get-AllDashboards {
    param([switch]$Strict)
    Add-Call "UI" "list dashboards"
    if ($null -ne $scenario.PSObject.Properties["dashboard_list_error"] -and $scenario.dashboard_list_error) {
        throw [string]$scenario.dashboard_list_error
    }
    # Unrolled, as the template's own function returns it.  A dashboard a
    # delete removed is no longer listed.
    return @($scenario.listed_dashboards | Where-Object {
        -not $script:DeletedDashboards.ContainsKey(([string]$_.id).ToLowerInvariant()) })
}
$script:DeletedDashboards = @{}
function Remove-Dashboards {
    param([object[]]$Dashboards)
    # The UI delete answers success whatever it did.  Ids in the scenario's
    # "undeletable" stay listed (a dashboard another account owns).
    $ids = @($Dashboards | ForEach-Object { ([string]$_.id).ToLowerInvariant() })
    Add-Call "UI" "delete dashboards $($ids -join ',')"
    $keep = @()
    if ($null -ne $scenario.PSObject.Properties["undeletable"]) {
        $keep = @($scenario.undeletable | ForEach-Object { ([string]$_).ToLowerInvariant() })
    }
    foreach ($id in $ids) { if ($keep -notcontains $id) { $script:DeletedDashboards[$id] = $true } }
    return 200
}
function Get-AllReports {
    Add-Call "UI" "list reports"
    if ($null -eq $scenario.PSObject.Properties["reports"]) { return @() }
    return @($scenario.reports)
}
function Remove-Reports {
    param($Reports)
    Add-Call "UI" "delete reports"
}
function Remove-View {
    param($ViewId, $ViewName)
    Add-Call "UI" "delete view $ViewId"
}

function Out-Result($Value) {
    $Value | Microsoft.PowerShell.Utility\ConvertTo-Json -Depth 30 |
        Set-Content -LiteralPath $OutPath -Encoding UTF8
}

function ConvertTo-Set($Items) {
    $t = New-OrdinalTable
    foreach ($i in @($Items)) { if ($null -ne $i) { $t[[string]$i] = $true } }
    return $t
}

switch ($mode) {
    "pure" {
        $results = [ordered]@{}
        foreach ($c in $scenario.cases) {
            $r = $null
            try {
                switch ([string]$c.fn) {
                    "priority_map" {
                        $m = Get-AlertPriorityMap -AlertData $c.alert -KnownKeys (ConvertTo-Set $c.known)
                        $pairs = @(); foreach ($k in $m.Keys) { $pairs += ,@($k, $m[$k]) }
                        $r = @{ ok = $pairs }
                    }
                    "mismatch" {
                        $sent = [ordered]@{}
                        foreach ($p in $c.sent.PSObject.Properties) { $sent[$p.Name] = [int]$p.Value }
                        $r = @{ ok = (Get-PriorityMapMismatch -Sent $sent -Alert $c.alert) }
                    }
                    "attached" {
                        # Assigned, then wrapped: the template's list functions
                        # return their array whole.
                        $keys = Get-AttachedRecommendationKeys $c.alert
                        $r = @{ ok = @($keys) }
                    }
                    "drop" {
                        $refs = New-OrdinalTable
                        foreach ($p in $c.refs.PSObject.Properties) { $refs[$p.Name] = @($p.Value) }
                        $d = Get-RecsDropRefusedOnly -Recs @($c.recs) -Refs $refs -Sendable (ConvertTo-Set $c.sendable)
                        $r = @{ ok = @{
                            keep    = @($d.Keep | ForEach-Object { $_.key })
                            skipped = @($d.Skipped | ForEach-Object { ,@($_.Rec.key, @($_.Users)) }) } }
                    }
                    "rec_xml" { $r = @{ ok = (Get-RecommendationsXml @($c.recs)) } }
                    "factory_name" { $r = @{ ok = (Test-FactoryName $c.name) } }
                    "logout_message" {
                        $r = @{ ok = (Get-UiLogoutUnconfirmedMessage -OpsHost $c.host -User $c.user) }
                    }
                    "group_rest" {
                        $policies = New-OrdinalTable
                        foreach ($p in $c.policies.PSObject.Properties) { $policies[$p.Name] = [string]$p.Value }
                        $refs = Get-InUseGroupRestReferrers -Groups @($c.groups) -Policies $policies `
                            -GroupId $c.gid -GroupName $c.name -Removing (ConvertTo-Set $c.removing)
                        $r = @{ ok = @($refs) }
                    }
                    "export" {
                        $data = Read-InUseExport -ZipBytes ([System.IO.File]::ReadAllBytes([string]$c.zip))
                        $skip = ConvertTo-Set $c.skip
                        $views = [ordered]@{}
                        foreach ($v in @($c.view_ids)) {
                            $refs = Get-InUseViewReferrers -Data $data -ViewId $v -SkipIds $skip
                            $views[[string]$v] = @($refs)
                        }
                        $groups = [ordered]@{}
                        foreach ($g in @($c.groups)) {
                            $refs = Get-InUseGroupDashboards -Data $data `
                                -GroupName $g.name -SkipIds $skip -Kind $g.kind
                            $groups[[string]$g.name] = @($refs)
                        }
                        $u = Get-InUseUnbuilt -Data $data -SkipIds $skip -NowMs $c.now_ms
                        $r = @{ ok = [ordered]@{
                            dashboards = @($data.Dashboards | ForEach-Object {
                                ,@($_.Id, $_.Name, [bool]$_.Unbuilt, $_.UpdatedMs) })
                            reports    = @($data.Reports | ForEach-Object { ,@($_.Id, $_.Name) })
                            views      = $views
                            groups     = $groups
                            recent     = @($u.Recent)
                            stalled    = @($u.Stalled) } }
                    }
                    default { throw "HARNESS: unknown fn $($c.fn)" }
                }
            } catch {
                $r = @{ error = $_.Exception.Message }
            }
            $results[[string]$c.id] = $r
        }
        Out-Result $results
    }
    "install" {
        $ctx = @{
            BundleDir  = [string]$scenario.bundle_dir
            Manifest   = (Get-Content -LiteralPath (Join-Path $scenario.bundle_dir "bundle.json") -Raw -Encoding UTF8 |
                          Microsoft.PowerShell.Utility\ConvertFrom-Json)
            Marker     = "marker.v1"
            OwnerId    = "owner-1"
            Warnings   = [System.Collections.Generic.List[string]]::new()
            Advisories = [System.Collections.Generic.List[string]]::new()
            Unconfirmed = [System.Collections.Generic.List[string]]::new()
        }
        $lines = @(Install-Alerts $ctx 6>&1 | ForEach-Object { "$_" })
        Out-Result ([ordered]@{
            lines = $lines; warnings = @($ctx.Warnings); advisories = @($ctx.Advisories) })
    }
    "uninstall" {
        $Force = [bool]$scenario.force
        $bundles = @()
        foreach ($dir in @($scenario.bundle_dirs)) {
            $bundles += @{
                Slug = (Split-Path -Leaf $dir); Dir = [string]$dir
                Manifest = (Get-Content -LiteralPath (Join-Path $dir "bundle.json") -Raw -Encoding UTF8 |
                            Microsoft.PowerShell.Utility\ConvertFrom-Json)
            }
        }
        # The template's own exit code is this process's.
        Invoke-Uninstall -SelectedBundles $bundles
    }
    default { throw "unknown mode '$mode'" }
}
Write-Host "HARNESS DONE"
