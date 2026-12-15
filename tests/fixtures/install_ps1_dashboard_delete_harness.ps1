# Behaviour harness for the install.ps1 verified dashboard delete (issue #378).
#
# Extracts the functions under test verbatim from the real template with the
# PowerShell AST, replays the script-scope constants they read, stubs the UI
# dashboard.action and the Suite API currentuser read, runs each case of a
# JSON scenario file through Uninstall-Dashboards, and writes the observed
# warnings and OK lines as JSON for tests/test_install_dashboard_delete_verify.py
# to compare with install.py.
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

$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($TemplatePath, [ref]$tokens, [ref]$errors)
if ($errors) { throw "install.ps1 has parse errors: $errors" }

$want = @(
    "Write-Ok", "Write-Warn", "Get-PropValue", "Get-StatusCode",
    "Get-AllDashboards", "Format-PyRepr", "Get-SessionUserName",
    "Get-DashboardDeleteBlockers", "Invoke-VerifiedDashboardDelete", "Uninstall-Dashboards",
    "Write-OkRemoved", "Remove-Dashboards")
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
    if ($left -eq '$script:SameIdCopyNote' -or $left -eq '$script:NotFoundPattern') {
        Invoke-Expression $a.Extent.Text
        $replayed++
    }
}
if ($replayed -ne 2) { throw "expected 2 replayed constants, found $replayed" }

$script:Failed = $null
function Write-Fail($msg) { $script:Failed = [string]$msg; throw "WRITE-FAIL" }

# --- stubs -------------------------------------------------------------------
# State per case: the live dashboard list, the ids a deleteTab really removes,
# and what every listing after the first answers instead ("after").
$script:State = @()
$script:Deletable = @()
$script:After = $null
$script:HasAfter = $false
$script:Lists = 0
$script:Sent = New-Object System.Collections.Generic.List[object]
$script:SessionUser = $null
$script:CsrfToken = "csrf"

function ConvertTo-Thumbs($list) {
    return ,@($list | ForEach-Object { ($_ | ConvertTo-Json -Compress -Depth 5) | ConvertFrom-Json })
}

function Invoke-DashboardAction {
    param([hashtable]$FormFields)
    $action = $FormFields["mainAction"]
    if ($action -eq "getDashboardList") {
        $script:Lists++
        # *_raw: the JSON text of a malformed 'dashboards' value (W2).
        if ($script:Lists -eq 1 -and $null -ne $script:BeforeRaw) {
            return ('{"dashboards":' + $script:BeforeRaw + '}' | ConvertFrom-Json)
        }
        if ($script:Lists -gt 1 -and $null -ne $script:AfterRaw) {
            return ('{"dashboards":' + $script:AfterRaw + '}' | ConvertFrom-Json)
        }
        if ($script:Lists -gt 1 -and $script:HasAfter) {
            if ($script:After -is [string] -and $script:After -eq "no-key") {
                return ('{"other":1}' | ConvertFrom-Json)
            }
            return [pscustomobject]@{ dashboards = (ConvertTo-Thumbs $script:After) }
        }
        return [pscustomobject]@{ dashboards = (ConvertTo-Thumbs $script:State) }
    }
    throw "unexpected mainAction $action"
}

# The template's own Remove-Dashboards runs; its transport is this stub.  The
# answer is 200 with the case's body: JSON config (a non-owner's no-op, and
# an owner's delete on 9.1.1) or an HTML page (an owner's delete that worked
# on 9.0.2, 2026-12-14).
$script:DeleteAnswer = '{"dashboardConfig":{}}'
function Invoke-DashboardActionRaw {
    param([hashtable]$FormFields)
    if ($FormFields["mainAction"] -ne "deleteTab") { throw "unexpected raw $($FormFields['mainAction'])" }
    if ($script:DeleteRaises) { throw "deleteTab answered HTTP 500" }
    $tabs = $FormFields["tabIds"] | ConvertFrom-Json
    $ids = @($tabs | ForEach-Object { [string]$_.tabId })
    $script:Sent.Add(@($ids))
    $script:State = @($script:State | Where-Object {
        -not (($ids -contains [string]$_.id) -and ($script:Deletable -contains [string]$_.id)) })
    return @{ Status = 200; Content = $script:DeleteAnswer }
}

function Invoke-Api {
    param([string]$Method, [string]$Path)
    if ($Path -ne "/api/auth/currentuser") { throw "unexpected Invoke-Api $Method $Path" }
    if ($null -eq $script:SessionUser) { return @{ __statusCode = 500; __body = "" } }
    return [pscustomobject]@{ username = $script:SessionUser }
}

function Get-InfoLines([scriptblock]$Block) {
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($rec in @(& $Block 6>&1)) { $lines.Add([string]$rec) }
    return ,$lines.ToArray()
}

$scenario = Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8 | ConvertFrom-Json
$results = New-Object System.Collections.Generic.List[object]

foreach ($case in @($scenario.cases)) {
    $script:State = @($case.dashboards)
    $script:Deletable = @($case.deletable | ForEach-Object { [string]$_ })
    # A flag, not "$null -ne $script:After": an empty after-list is a real
    # case, and "$null -ne @()" is an empty (falsy) filter result.
    $script:After = $null
    $script:HasAfter = $false
    $afterProp = $case.PSObject.Properties["after"]
    if ($null -ne $afterProp) {
        $v = $afterProp.Value
        if ($v -is [string]) { $script:After = $v; $script:HasAfter = $true }
        elseif ($v -is [System.Array]) { $script:After = $v; $script:HasAfter = $true }
    }
    $script:BeforeRaw = $null
    $script:AfterRaw = $null
    $script:DeleteRaises = $false
    $script:DeleteAnswer = '{"dashboardConfig":{}}'
    $da = $case.PSObject.Properties["delete_answer"]
    if ($null -ne $da -and $da.Value -eq "html") { $script:DeleteAnswer = "<html><body>ok</body></html>" }
    foreach ($k in @("before_raw", "after_raw", "delete")) {
        $prop = $case.PSObject.Properties[$k]
        if ($null -eq $prop -or $null -eq $prop.Value) { continue }
        if ($k -eq "before_raw") { $script:BeforeRaw = [string]$prop.Value }
        if ($k -eq "after_raw") { $script:AfterRaw = [string]$prop.Value }
        if ($k -eq "delete") { $script:DeleteRaises = ([string]$prop.Value -eq "raise") }
    }
    $script:Failed = $null
    $script:Lists = 0
    $script:Sent = New-Object System.Collections.Generic.List[object]
    $script:SessionUser = $case.session_user
    $ctx = @{
        Names    = @($case.names)
        Warnings = [System.Collections.Generic.List[string]]::new()
    }
    $lines = @()
    try {
        $lines = Get-InfoLines { Uninstall-Dashboards $ctx }
    } catch {
        if ([string]$_.Exception.Message -ne "WRITE-FAIL") { throw }
    }
    $results.Add([ordered]@{
        failed   = $script:Failed
        warnings = @($ctx.Warnings)
        lines    = @($lines)
        sent     = $script:Sent.ToArray()
    })
}

$classified = New-Object System.Collections.Generic.List[object]
foreach ($line in @($scenario.classify)) {
    $classified.Add([bool]([string]$line -cmatch $script:NotFoundPattern))
}

$out = [ordered]@{ cases = $results.ToArray(); classify = $classified.ToArray() }
$json = ConvertTo-Json -InputObject $out -Depth 20
[System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "HARNESS DONE"
