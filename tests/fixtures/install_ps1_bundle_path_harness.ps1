# Behaviour harness: install.ps1's Invoke-Install through the REAL bundle path
# (Get-Bundles, the registry, Invoke-InstallBundle, Install-Dashboard and the
# summary), with only the network stubbed.  tests/test_install_bundle_path.py
# runs install.py's _run_install over the same bundle tree and compares the
# printed lines and the exit code.
#
# Two defects it guards (2026-12-14): a bundle with views and no dashboard
# imported nothing and printed "Done. All content installed successfully.";
# and the summary keyed its NOT CONFIRMED wording on the attention text,
# which Invoke-InstallBundle had already prefixed with "[<bundle>] ", so a
# real install never got it.
#
# The scenario: {"root": <extracted distribution tree>, "envelope": <the
# import result every Import-ContentZip returns>}.  Each import's label and
# zip member names are appended to <out.json> as they happen (the run can end
# in "exit 2", so nothing is written after it).
#
# Usage: <pwsh|powershell> -NoProfile -NonInteractive -ExecutionPolicy Bypass
#        -File <this> <install.ps1> <scenario.json> <out.json>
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

# Every function, verbatim.  The stubs below replace the network ones.
foreach ($f in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    Invoke-Expression $f.Extent.Text
}

# Every top-level $script: constant (the registry among them), replayed from
# the template.  One that needs the run's live state (a URL built from the
# host) may fail here; none of those is read on this path.
$replayed = 0
foreach ($a in $ast.EndBlock.Statements) {
    if ($a -isnot [System.Management.Automation.Language.AssignmentStatementAst]) { continue }
    if (-not $a.Left.Extent.Text.StartsWith('$script:')) { continue }
    try { Invoke-Expression $a.Extent.Text; $replayed++ } catch { }
}
if (@($script:ContentRegistry).Count -lt 5) { throw "the content registry was not replayed" }

$scenario = Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8 | ConvertFrom-Json
$ScriptDir = [string]$scenario.root
$script:Envelope = $scenario.envelope
$script:OpsHost = "ops.example.test"; $script:User = "admin"; $script:AuthSource = "Local"
$SkipSslVerify = $false
$SkipEnable = $true
$Force = $false
$SkipMaterializationCheck = [switch]$true
$MaterializationWait = [Nullable[int]]0
$IgnoreExpiredLicense = [switch]$false

function Authenticate { }
function Get-MarkerFilename { return "1L.v1" }
function Get-OwnerId { return "u1" }
function Invoke-LicensePreflight {
    param($Bundles, $Ignore)
    # install.py's preflight on a 404 (9.x): no hint, no note.
    return @{ LicenseHint = $false; Note = $null }
}
function Import-ContentZip {
    param([byte[]]$ZipBytes, [string]$Label, [int]$TimeoutSeconds = 180, [int]$Retries = 4)
    $ms = New-Object System.IO.MemoryStream(,$ZipBytes)
    $zip = New-Object System.IO.Compression.ZipArchive($ms, [System.IO.Compression.ZipArchiveMode]::Read)
    $names = @($zip.Entries | ForEach-Object { $_.FullName } | Sort-Object)
    $zip.Dispose()
    $script:Imports.Add([ordered]@{ label = $Label; members = $names })
    $json = ConvertTo-Json -InputObject $script:Imports.ToArray() -Depth 10
    [System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
    return $script:Envelope
}

$script:Imports = New-Object System.Collections.Generic.List[object]
[System.IO.File]::WriteAllText($OutPath, "[]", (New-Object System.Text.UTF8Encoding($false)))
$bundles = @(Get-Bundles)
Invoke-Install -SelectedBundles $bundles
exit 0
