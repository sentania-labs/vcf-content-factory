# Behaviour harness for install.ps1's import-result honesty (2026-12-14):
# OK only from the result's own count compared with the count sent, the
# strict types (super metrics, views, reports) judged by one shape table, the
# super metric ghost-state retry, the expired-license preflight (Date header,
# 401 re-auth, -IgnoreExpiredLicense), the attention heading, the
# symptom/alert delete status, and the uninstall closing line.
#
# Extracts the functions under test verbatim from the real template with the
# PowerShell AST, replays the script-scope constants they read, stubs the
# Suite API and the file reads, runs the cases in a JSON scenario file and
# writes what it observed as JSON for tests/test_install_import_honesty.py to
# compare with install.py and the factory.
#
# Usage: <pwsh|powershell> -NoProfile -NonInteractive -ExecutionPolicy Bypass
#        -File <this> <install.ps1> <scenario.json> <out.json>
#
# pwsh 7 on the POSIX hosts; Windows PowerShell 5.1 is proven only by a
# windows-latest run with VCFCF_PS_EXE=powershell.
param(
    [Parameter(Mandatory = $true)][string]$TemplatePath,
    [Parameter(Mandatory = $true)][string]$ScenarioPath,
    [Parameter(Mandatory = $true)][string]$OutPath
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

trap {
    [Console]::Error.WriteLine("HARNESS ERROR: $($_.Exception.Message)")
    [Console]::Error.WriteLine($_.InvocationInfo.PositionMessage)
    exit 1
}

try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }
if ($PSVersionTable.PSVersion.Major -lt 6) {
    try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch { }
}

$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($TemplatePath, [ref]$tokens, [ref]$errors)
if ($errors) { throw "install.ps1 has parse errors: $errors" }

$want = @(
    "Write-Ok", "Write-Warn", "Get-PropValue", "Get-PropList", "Get-StatusCode",
    "Get-ImportCountFindings", "ConvertTo-WholeCount", "Get-ImportShortfallMessage",
    "Get-ImportUninterpretableMessage", "Add-ImportShortfalls", "Get-LostImportLines",
    "Get-LostImportReason", "Get-StateWord", "Get-ImportStateMessage",
    "Get-ImportNotImportedMessage", "Get-EntryCounts", "Get-StateKey", "Test-ShapeCounter",
    "Get-StrictImportShape", "Get-TailText", "Get-StrictCounts", "Get-StrictImportVerdict",
    "Get-CtxLicenseHint", "Add-ImportVerdict", "Get-ViewsNotImportedMessage",
    "Get-ImportTypeVerdict", "Add-ImportUnconfirmed", "Get-ViewDefCount",
    "Install-Dashboard", "Install-Supermetrics", "Install-Reports", "Get-SmGhostStateSkipCount",
    "Get-AllSkippedSummaries", "Get-DashboardAdvisoryNames", "Get-BoundedNames",
    "Get-ViewAdvisoryNames", "Get-DashboardIdNames", "Test-ReportsHaveFeatures",
    "ConvertFrom-MatJson", "Test-MatMapping", "Get-MatJsonArray",
    "Get-RawMember", "Test-JsonObject", "Test-ExpiredLicense", "ConvertFrom-HttpDate",
    "Format-EpochMs", "Get-LicenseRefusalMessage", "Get-LicenseOverrideMessage",
    "Invoke-LicensePreflight", "Get-AttentionHeading", "Get-AttentionDoneLine",
    "Uninstall-Symptoms", "Uninstall-Alerts", "Assert-LookupOk", "Get-PageTotalCount",
    "Get-UninstallAbsentLine", "Write-OkRemoved")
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

$replayed = 0
$assignments = $ast.FindAll({
    param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst]
}, $true)
foreach ($a in $assignments) {
    $left = $a.Left.Extent.Text
    if ($left -like '$script:Shortfall*' -or $left -like '$script:Advisory*' -or
        $left -like '$script:License*' -or $left -eq '$script:UnconfirmedPrefix' -or
        $left -eq '$script:NotFoundPattern') {
        Invoke-Expression $a.Extent.Text
        $replayed++
    }
}
# ShortfallSeverity, ShortfallStrictTypes, ShortfallShapes,
# ShortfallLicenseHint, ShortfallNeutralTail, ShortfallPrefix,
# UnconfirmedPrefix, two Advisory bounds, LicenseMaxEpochMs,
# LicenseOverrideFlag, LicenseGatedKeys, NotFoundPattern.
if ($replayed -ne 13) { throw "expected 13 replayed constants, found $replayed" }

$script:Failed = $null
function Write-Fail($msg) { $script:Failed = [string]$msg; throw "WRITE-FAIL" }

# The license request: answers in order from the case's "answers"
# (@{ status; body; date; throw }).  Authenticate: counts, or fails like the
# real one (Write-Fail) when the case says so.
$script:ApiCalls = 0
$script:Auths = 0
$script:StubAnswers = @()
$script:AuthFails = $false
function Invoke-LicenseRequest {
    $a = $script:StubAnswers[$script:ApiCalls]
    $script:ApiCalls++
    if ((Get-PropValue $a "throw")) { throw "connection reset" }
    return @{ Status = [int]$a.status; Body = (Get-PropValue $a "body"); Date = (Get-PropValue $a "date") }
}
function Authenticate {
    $script:Auths++
    if ($script:AuthFails) { Write-Fail "Authentication failed: 401" }
}
# Symptom and alert uninstall: the listing, then a DELETE answering the
# case's status.
$script:DeleteStatus = 200
function Invoke-Api {
    param([string]$Method, [string]$Path, $Query = @{})
    if ($Method -eq "GET" -and $Path -eq "/api/symptomdefinitions") {
        return [pscustomobject]@{ symptomDefinitions = @([pscustomobject]@{ id = "s1"; name = "[VCF CF] S" })
            pageInfo = [pscustomobject]@{ totalCount = 1 } }
    }
    if ($Method -eq "GET" -and $Path -eq "/api/alertdefinitions") {
        return [pscustomobject]@{ alertDefinitions = @([pscustomobject]@{ id = "a1"; name = "[VCF CF] A" })
            pageInfo = [pscustomobject]@{ totalCount = 1 } }
    }
    if ($Method -eq "DELETE") {
        if ($script:DeleteStatus -eq 200 -or $script:DeleteStatus -eq 204) { return "" }
        return @{ __statusCode = $script:DeleteStatus; __body = "Internal Server Error" }
    }
    throw "unexpected Invoke-Api $Method $Path"
}
$script:StubFiles = @{}
function Load-RawTextFile($Path) { return $script:StubFiles[[string]$Path] }
function Test-Path { param($LiteralPath) return $script:StubFiles.ContainsKey([string]$LiteralPath) }
function Join-Path { param($Path, $ChildPath) return "$Path/$ChildPath" }
function Load-JsonFile($Path) { return ($script:StubFiles[[string]$Path] | ConvertFrom-Json) }
$script:StubImportResult = $null
function Get-DashboardIds { param($DashJson, $OwnerId) return @("id1") }
function New-DashboardZip {
    param($ViewsXml, $DashJson, $Marker, $OwnerId, $NViews, $NDashboards, $DashboardIds)
    $script:LastNViews = $NViews
    return [byte[]]@(1, 2)
}
# One answer per import, in order; the last repeats.
$script:ImportCalls = 0
function Import-ContentZip {
    param($ZipBytes, $Label)
    $list = @($script:StubImportResult)
    $r = $list[[Math]::Min($script:ImportCalls, $list.Count - 1)]
    $script:ImportCalls++
    return $r
}
function New-SmZip { param($SmDict, $Marker, $OwnerId) return [byte[]]@(1) }
function New-ReportsZip { param($ReportsXml, $Marker, $OwnerId) return [byte[]]@(1) }

function Get-InfoLines([scriptblock]$Block) {
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($rec in @(& $Block 6>&1)) { $lines.Add([string]$rec) }
    return ,$lines.ToArray()
}

$scenario = Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8 | ConvertFrom-Json
$results = New-Object System.Collections.Generic.List[object]

function ConvertTo-Hashtable($obj) {
    if ($null -eq $obj) { return $null }
    $h = @{}
    foreach ($p in $obj.PSObject.Properties) { $h[$p.Name] = $p.Value }
    return $h
}

foreach ($case in @($scenario.findings)) {
    $out = [System.Collections.Generic.List[object]]::new()
    $sent = ConvertTo-Hashtable (Get-PropValue $case "sent")
    foreach ($f in (Get-ImportCountFindings -Result $case.result -LicenseHint ([bool]$case.hint) -Sent $sent)) {
        $out.Add(@($f[0], $f[1], $f[2]))
    }
    $results.Add([ordered]@{ kind = "findings"; result = $out.ToArray() })
}

foreach ($case in @($scenario.verdicts)) {
    $v = Get-ImportTypeVerdict -Result $case.result -ContentType ([string]$case.ct) -Sent ([long]$case.sent) `
        -LicenseHint ([bool]$case.hint)
    $results.Add([ordered]@{ kind = "verdict"; result = @($v.Verdict, $v.Imported, $v.Message) })
}

foreach ($case in @($scenario.shapes)) {
    $counts = New-Object 'long[]' 4
    for ($i = 0; $i -lt 4; $i++) { $counts[$i] = [long]$case.counts[$i] }
    $results.Add([ordered]@{ kind = "shape"; result = (Get-StrictImportShape -ContentType ([string]$case.ct) `
        -State $case.state -Counts $counts) })
}
$results.Add([ordered]@{ kind = "shape_rows"; result = $script:ShortfallShapes })

foreach ($case in @($scenario.http_dates)) {
    $results.Add([ordered]@{ kind = "http_date"; result = (ConvertFrom-HttpDate $case) })
}

foreach ($case in @($scenario.attention)) {
    $a = @($case | ForEach-Object { [string]$_ })
    $results.Add([ordered]@{ kind = "attention"; result = @((Get-AttentionHeading -Advisories $a),
        (Get-AttentionDoneLine -Advisories $a)) })
}

foreach ($case in @($scenario.views_not_imported)) {
    $results.Add([ordered]@{ kind = "views_not_imported"; result = (Get-ViewsNotImportedMessage `
        -NDashboards ([int]$case.n) -ViewNames @($case.names | ForEach-Object { [string]$_ })) })
}

foreach ($case in @($scenario.uninstall_deletes)) {
    $script:DeleteStatus = [int]$case.status
    $ctx = @{ Names = @([string]$case.name); Warnings = [System.Collections.Generic.List[string]]::new()
        Removed = [System.Collections.Generic.List[string]]::new() }
    $fn = [string]$case.fn
    $lines = Get-InfoLines { & $fn $ctx }
    $results.Add([ordered]@{ kind = "uninstall_delete"; result = [ordered]@{
        warnings = @($ctx.Warnings); removed = @($ctx.Removed); lines = @($lines)
        not_found = @($ctx.Warnings | ForEach-Object { [bool]($_ -cmatch $script:NotFoundPattern) }) } })
}

foreach ($case in @($scenario.lost)) {
    $results.Add([ordered]@{ kind = "lost"; result = (Get-LostImportLines -Lost @([string]$case)) })
}

foreach ($case in @($scenario.licenses)) {
    $now = if ($null -eq $case.now) { $null } else { [long]$case.now }
    $r = Test-ExpiredLicense -Status ([int]$case.status) -Body $case.body -NowMs $now
    $res = if ($null -eq $r) { $null } else { @($r.Count, $r.Latest) }
    $results.Add([ordered]@{ kind = "license"; result = $res })
}

foreach ($case in @($scenario.epochs)) {
    $results.Add([ordered]@{ kind = "epoch"; result = (Format-EpochMs $case) })
}

foreach ($case in @($scenario.refusal_messages)) {
    $results.Add([ordered]@{ kind = "refusal_message"; result = (Get-LicenseRefusalMessage `
        -Count ([int]$case.count) -LatestMs $case.latest -Kinds ([string]$case.kinds) -Again ([string]$case.again) `
        -Override ([string]$case.override)) })
    $results.Add([ordered]@{ kind = "override_message"; result = (Get-LicenseOverrideMessage `
        -Count ([int]$case.count) -LatestMs $case.latest -Kinds ([string]$case.kinds) `
        -Override ([string]$case.override)) })
}

foreach ($case in @($scenario.preflights)) {
    $script:StubAnswers = @($case.answers)
    $script:AuthFails = [bool](Get-PropValue $case "auth_fails")
    $script:ApiCalls = 0
    $script:Auths = 0
    $script:Failed = $null
    $script:StubFiles = @{}
    $content = [ordered]@{}
    foreach ($k in @($case.keys)) {
        $script:StubFiles["/b/$k.x"] = "x"
        $content[[string]$k] = [pscustomobject]@{ file = "$k.x" }
    }
    $bundle = @{ Dir = "/b"; Manifest = [pscustomobject]@{ content = [pscustomobject]$content } }
    $ret = $null
    $lines = @()
    try {
        $lines = Get-InfoLines { $script:Ret = Invoke-LicensePreflight -Bundles @($bundle) -Ignore ([bool](Get-PropValue $case "ignore")) }
        $ret = $script:Ret
    } catch {
        if ([string]$_.Exception.Message -ne "WRITE-FAIL") { throw }
    }
    $hint = $null; $note = $null
    if ($null -ne $ret) { $hint = $ret.LicenseHint; $note = $ret.Note }
    $results.Add([ordered]@{ kind = "preflight"; result = [ordered]@{
        failed = $script:Failed; calls = $script:ApiCalls; auths = $script:Auths
        hint = $hint; note = $note; lines = @($lines) } })
}

foreach ($case in @($scenario.installs)) {
    $script:StubFiles = @{
        "/b/dash.json"    = '{"dashboards":[{"id":"id1","name":"[VCF CF] D"}]}'
        "/b/views.xml"    = [string]$case.views_xml
        "/b/sm.json"      = '{"i":{"name":"[VCF CF] SM"}}'
        "/b/reports.xml"  = '<Content><ReportDef id="r"/></Content>'
    }
    $script:StubImportResult = @($case.import_results)
    $script:ImportCalls = 0
    $script:LastNViews = $null
    $ctx = @{
        LicenseHint = [bool]$case.hint
        BundleDir  = "/b"
        Manifest   = ([pscustomobject]@{ content = [pscustomobject]@{
            dashboards   = [pscustomobject]@{ file = "dash.json" }
            views        = [pscustomobject]@{ file = "views.xml" }
            supermetrics = [pscustomobject]@{ file = "sm.json" }
            reports      = [pscustomobject]@{ file = "reports.xml" } } })
        Marker     = "m"
        OwnerId    = "u1"
        Warnings   = [System.Collections.Generic.List[string]]::new()
        Advisories = [System.Collections.Generic.List[string]]::new()
    }
    $fn = [string]$case.fn
    $lines = Get-InfoLines { & $fn $ctx }
    $results.Add([ordered]@{ kind = "install"; result = [ordered]@{
        warnings = @($ctx.Warnings); advisories = @($ctx.Advisories); lines = @($lines)
        imports = $script:ImportCalls; n_views = $script:LastNViews } })
}

foreach ($case in @($scenario.absent)) {
    $results.Add([ordered]@{ kind = "absent"; result = (Get-UninstallAbsentLine ([int]$case[0]) ([int]$case[1])) })
}

# Write-OkRemoved on a ctx that has no Removed list, and on one that shares
# the global list.
$bare = @{}
$null = Get-InfoLines { Write-OkRemoved $bare "Deleted: a" }
$shared = [System.Collections.Generic.List[string]]::new()
$c1 = @{ Removed = $shared }
$c2 = @{ Removed = $shared }
$null = Get-InfoLines { Write-OkRemoved $c1 "Deleted: a"; Write-OkRemoved $c2 "Deleted: b" }
$results.Add([ordered]@{ kind = "removed"; result = @($bare["Removed"].Count, $shared.Count) })

$json = ConvertTo-Json -InputObject $results.ToArray() -Depth 20
[System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "HARNESS DONE"
