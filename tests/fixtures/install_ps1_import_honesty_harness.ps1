# Behaviour harness for install.ps1's import-result honesty (2026-12-14):
# OK only from the result's own count, a per-type state other than FINISHED
# as an error, the strict types (super metrics, views, reports) at error
# severity, the expired-license preflight, and the uninstall closing line.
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
    "Get-StateWord", "Get-ImportStateMessage", "Get-ImportNotImportedMessage",
    "Get-ImportTypeVerdict", "Add-ImportUnconfirmed", "Get-ViewDefCount",
    "Install-Dashboard", "Install-Supermetrics", "Install-Reports", "Get-SmGhostStateSkipCount",
    "Get-AllSkippedSummaries", "Get-DashboardAdvisoryNames", "Get-BoundedNames",
    "Get-ViewAdvisoryNames", "Get-DashboardIdNames", "Test-ReportsHaveFeatures",
    "ConvertFrom-MatJson", "Test-MatMapping", "Get-MatJsonArray",
    "Get-RawMember", "Test-JsonObject", "Test-ExpiredLicense", "Format-EpochMs",
    "Get-LicenseRefusalMessage", "Invoke-LicensePreflight",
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
        $left -like '$script:License*' -or $left -eq '$script:UnconfirmedPrefix') {
        Invoke-Expression $a.Extent.Text
        $replayed++
    }
}
# ShortfallSeverity, ShortfallStrictTypes, ShortfallLicenseHint,
# ShortfallPrefix, UnconfirmedPrefix, two Advisory bounds, LicenseMaxEpochMs,
# LicenseGatedKeys.
if ($replayed -ne 9) { throw "expected 9 replayed constants, found $replayed" }

$script:Failed = $null
function Write-Fail($msg) { $script:Failed = [string]$msg; throw "WRITE-FAIL" }

$script:ApiCalls = 0
$script:StubApi = $null
function Invoke-Api {
    param([string]$Method, [string]$Path)
    if ($Path -ne "/api/deployment/licenses") { throw "unexpected Invoke-Api $Method $Path" }
    $script:ApiCalls++
    $s = $script:StubApi
    if ($s.throw) { throw "connection reset" }
    if ([int]$s.status -ne 200) { return @{ __statusCode = [int]$s.status; __body = "Page Not Found" } }
    return $s.body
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
    return [byte[]]@(1, 2)
}
function Import-ContentZip { param($ZipBytes, $Label) return $script:StubImportResult }
function New-SmZip { param($SmDict, $Marker, $OwnerId) return [byte[]]@(1) }
function New-ReportsZip { param($ReportsXml, $Marker, $OwnerId) return [byte[]]@(1) }

function Get-InfoLines([scriptblock]$Block) {
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($rec in @(& $Block 6>&1)) { $lines.Add([string]$rec) }
    return ,$lines.ToArray()
}

$scenario = Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8 | ConvertFrom-Json
$results = New-Object System.Collections.Generic.List[object]

foreach ($case in @($scenario.findings)) {
    $out = [System.Collections.Generic.List[object]]::new()
    foreach ($f in (Get-ImportCountFindings -Result $case)) { $out.Add(@($f[0], $f[1], $f[2])) }
    $results.Add([ordered]@{ kind = "findings"; result = $out.ToArray() })
}

foreach ($case in @($scenario.verdicts)) {
    $v = Get-ImportTypeVerdict -Result $case.result -ContentType ([string]$case.ct) -Sent ([long]$case.sent)
    $results.Add([ordered]@{ kind = "verdict"; result = @($v.Verdict, $v.Imported, $v.Message) })
}

foreach ($case in @($scenario.lost)) {
    $results.Add([ordered]@{ kind = "lost"; result = (Get-LostImportLines -Lost @([string]$case)) })
}

foreach ($case in @($scenario.licenses)) {
    $r = Test-ExpiredLicense -Status ([int]$case.status) -Body $case.body -NowMs ([long]$case.now)
    $res = if ($null -eq $r) { $null } else { @($r.Count, $r.Latest) }
    $results.Add([ordered]@{ kind = "license"; result = $res })
}

foreach ($case in @($scenario.epochs)) {
    $results.Add([ordered]@{ kind = "epoch"; result = (Format-EpochMs $case) })
}

foreach ($case in @($scenario.refusal_messages)) {
    $results.Add([ordered]@{ kind = "refusal_message"; result = (Get-LicenseRefusalMessage `
        -Count ([int]$case.count) -LatestMs $case.latest -Kinds ([string]$case.kinds) -Again ([string]$case.again)) })
}

foreach ($case in @($scenario.preflights)) {
    $script:StubApi = $case
    $script:ApiCalls = 0
    $script:Failed = $null
    $script:StubFiles = @{}
    $content = [ordered]@{}
    foreach ($k in @($case.keys)) {
        $script:StubFiles["/b/$k.x"] = "x"
        $content[[string]$k] = [pscustomobject]@{ file = "$k.x" }
    }
    $bundle = @{ Dir = "/b"; Manifest = [pscustomobject]@{ content = [pscustomobject]$content } }
    try {
        Invoke-LicensePreflight -Bundles @($bundle)
    } catch {
        if ([string]$_.Exception.Message -ne "WRITE-FAIL") { throw }
    }
    $results.Add([ordered]@{ kind = "preflight"; result = [ordered]@{
        failed = $script:Failed; calls = $script:ApiCalls } })
}

foreach ($case in @($scenario.installs)) {
    $script:StubFiles = @{
        "/b/dash.json"    = '{"dashboards":[{"id":"id1","name":"[VCF CF] D"}]}'
        "/b/views.xml"    = '<Content><Views><ViewDef id="v1"><Title>[VCF CF] V</Title></ViewDef></Views></Content>'
        "/b/sm.json"      = '{"i":{"name":"[VCF CF] SM"}}'
        "/b/reports.xml"  = '<Content><ReportDef id="r"/></Content>'
    }
    $script:StubImportResult = $case.import_result
    $ctx = @{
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
        warnings = @($ctx.Warnings); advisories = @($ctx.Advisories); lines = @($lines) } })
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
