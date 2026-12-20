# Behaviour harness for the install.ps1 report feature floors (issue #369).
#
# Extracts the functions under test verbatim from the real template with the
# PowerShell AST, replays the script-scope constant they read, stubs the Suite
# API version read and the import, runs the cases of a JSON scenario file and
# writes what it observed as JSON for
# tests/test_install_report_feature_floors.py to compare with install.py.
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
    [Console]::Error.WriteLine($_.ScriptStackTrace)
    exit 1
}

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

$want = @(
    "Write-Ok", "Write-Warn", "Get-PropValue", "Get-PropList", "Get-StatusCode",
    "ConvertTo-VersionTuple", "Compare-VersionTuple", "ConvertFrom-ReleaseName",
    "Format-VersionTuple", "Get-OpsVersion", "Format-PyRepr",
    "Get-RfFloorSentence", "Test-RfRefusedOn", "Get-RfFirstThree", "Remove-RfElement", "Get-ReportFeaturePlan",
    "Test-ReportsHaveFeatures", "Invoke-ReportFeaturePreflight", "Install-Reports",
    "Add-ImportShortfalls", "Get-ImportCountFindings", "ConvertTo-WholeCount",
    "Get-ImportShortfallMessage", "Get-ImportUninterpretableMessage",
    "Get-StateWord", "Get-ImportStateMessage", "Get-ImportNotImportedMessage", "Get-ImportTypeVerdict", "Add-ImportUnconfirmed", "Get-ViewDefCount",
    # 2026-12-14 review: one shape table, judged against the count sent
    "Get-EntryCounts", "Get-StateKey", "Test-ShapeCounter", "Get-StrictImportShape", "Get-TailText",
    "Get-StrictCounts", "Get-StrictImportVerdict", "Get-CtxLicenseHint", "Add-ImportVerdict",
    "Get-ViewsNotImportedMessage", "Get-LostImportReason", "Get-AttentionHeading", "Get-AttentionDoneLine")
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
    if ($left -eq '$script:FeatureOmittedPrefix' -or $left -like '$script:Shortfall*' -or
        $left -eq '$script:UnconfirmedPrefix') {
        Invoke-Expression $a.Extent.Text
        $replayed++
    }
}
if ($replayed -lt 1) { throw "the FeatureOmittedPrefix constant was not found" }

$script:Failed = $null
function Write-Fail($msg) { $script:Failed = [string]$msg; throw "WRITE-FAIL" }

# --- stubs -------------------------------------------------------------------
$script:ReleaseName = ""
function Invoke-Api {
    param([string]$Method, [string]$Path)
    if ($Path -ne "/api/versions/current") { throw "unexpected Invoke-Api $Method $Path" }
    return [pscustomobject]@{ releaseName = $script:ReleaseName }
}
$script:StubFiles = @{}
function Load-RawTextFile($Path) { return $script:StubFiles[[string]$Path] }
function Test-Path { param($LiteralPath) return $script:StubFiles.ContainsKey([string]$LiteralPath) }
function Join-Path { param($Path, $ChildPath) return "$Path/$ChildPath" }
$script:SentXml = $null
function New-ReportsZip {
    param([string]$ReportsXml, [string]$Marker, [string]$OwnerId)
    $script:SentXml = $ReportsXml
    return [byte[]]@(1)
}
function Import-ContentZip {
    param($ZipBytes, $Label)
    # A healthy import of every report sent (the measured shape; install.py's
    # stub answers the same).
    $n = ([regex]::Matches([string]$script:SentXml, "<ReportDef ")).Count
    return [pscustomobject]@{ state = "FINISHED"; operationSummaries = @(
        [pscustomobject]@{ contentType = "REPORT_DEFINITIONS"; total = $n; imported = $n
            skipped = 0; failed = 0; state = "FINISHED" }) }
}

function Get-InfoLines([scriptblock]$Block) {
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($rec in @(& $Block 6>&1)) { $lines.Add([string]$rec) }
    return ,$lines.ToArray()
}

$scenario = Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8 | ConvertFrom-Json
$cases = New-Object System.Collections.Generic.List[object]

foreach ($case in @($scenario.cases)) {
    $v = $null
    if ($null -ne $case.version) { $v = [int[]]@($case.version) }
    $plan = Get-ReportFeaturePlan -Entry $case.entry -ReportsXml ([string]$case.xml) -Version $v
    $cases.Add([ordered]@{
        xml = $plan.Xml; notes = @($plan.Notes); refusal = $plan.Refusal; warning = $plan.Warning })
}

# Install-Reports with no preflight: it reads the version itself.
$inst = $scenario.install
$script:ReleaseName = [string]$inst.release_name
$script:StubFiles = @{ "/b/content/reports_content.xml" = [string]$inst.xml }
$ctx = @{
    BundleDir  = "/b"
    Manifest   = [pscustomobject]@{ content = [pscustomobject]@{ reports = $inst.entry } }
    Marker     = "m"
    OwnerId    = "u1"
    Warnings   = [System.Collections.Generic.List[string]]::new()
    Advisories = [System.Collections.Generic.List[string]]::new()
}
$lines = Get-InfoLines { Install-Reports $ctx }
$installOut = [ordered]@{
    sent_xml = $script:SentXml; lines = @($lines)
    warnings = @($ctx.Warnings); advisories = @($ctx.Advisories) }

# The preflight refuses before anything is imported.
$pre = $scenario.preflight
$script:ReleaseName = [string]$pre.release_name
$script:StubFiles = @{ "/p/content/reports_content.xml" = [string]$pre.xml }
$script:Failed = $null
$bundle = @{ Dir = "/p"; Manifest = [pscustomobject]@{ content = [pscustomobject]@{ reports = $pre.entry } } }
try {
    $null = Get-InfoLines { Invoke-ReportFeaturePreflight -Bundles @($bundle) }
} catch {
    if ([string]$_.Exception.Message -ne "WRITE-FAIL") { throw }
}
$preOut = [ordered]@{ failed = $script:Failed }

$out = [ordered]@{ cases = $cases.ToArray(); install = $installOut; preflight = $preOut }
$json = ConvertTo-Json -InputObject $out -Depth 20
[System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "HARNESS DONE"
