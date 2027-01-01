# Behaviour harness for install.ps1's /ui/ login with an auth source
# (2026-12-14): local spellings post the legacy form with no lookup; any other
# source is resolved by name through getAuthSources before a credential is
# posted; refusals name the sources and send nothing; only the seed GET
# follows a redirect; the server's answer never reaches a message (kind and
# size only).
#
# The CSRF token (2027-01-01): from the OPS_SESSION cookie when it is base64
# JSON (through 9.1.1), else from getApplicationGlobalData (9.1.2, where the
# cookie is opaque); a failure after the server answered ok logs the session
# out.  Every cookie in a scenario is synthetic.
#
# Modes, chosen by the scenario's "mode":
#   "token":    the token functions alone, on the scenario's "cookies",
#               "global" answers and "messages", for the parity test with
#               install.py and vcfcf_common.ui_login.
#   "scripted": Invoke-UiHttp is replaced by a stub answering from the
#               scenario; Start-UISession runs as shipped.  Also writes the
#               login constants, for the parity test with install.py.
#   "real":     the template's own Invoke-UiHttp (System.Net.Http) runs
#               against the loopback server tests/test_install_ui_login_auth_source.py
#               starts, to prove a 3xx is returned, not followed, that
#               cookies ride the session's container, that the seed follows
#               redirects up to its limit, and which User-Agent is sent.
#
# "emulate51": true replaces ConvertFrom-Json with a proxy that passes
# -NoEnumerate, which is how Windows PowerShell 5.1 emits a top-level JSON
# array (one object, never enumerated), so a pwsh 7 host exercises the 5.1
# parse path.  On Windows PowerShell 5.1 itself the proxy is not defined:
# its ConvertFrom-Json already behaves that way and has no -NoEnumerate.
#
# Usage: <pwsh|powershell> -NoProfile -NonInteractive -ExecutionPolicy Bypass
#        -File <this> <install.ps1> <scenario.json> <out.json>
#
# pwsh 7 on the POSIX hosts; Windows PowerShell 5.1 is proven only by a
# windows-latest run with VCFCF_PS_EXE=powershell.  The password in every
# scenario is a placeholder, never a credential.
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

$want = @(
    "Get-PropValue", "Format-PyRepr", "Test-JsonObject", "Test-LocalAuthSource",
    "Resolve-AuthSource", "Get-PyStr", "Get-UiSourceNames", "Get-UiAuthSourceEntry",
    "Get-UiLoginBody", "Get-UiAnswerKind", "Get-UiRefusalMessage", "Close-UiHttp",
    "Start-UISession", "Invoke-UiHttp", "Invoke-UiSeed", "Get-UiUserAgent",
    "Authenticate", "ConvertTo-OneLine", "ConvertFrom-UiJsonString", "Get-UiJsonObjectToken",
    "Get-UiCsrfFromCookie",
    "Get-UiGlobalDataToken", "Get-UiNoTokenMessage", "Get-UiCloseNote")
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
    # By name: the functions also assign $script:UiHttp, and replaying those
    # would run a function body out of context.
    if (@('$script:LocalSpellings', '$script:UiRedirectSourceTypes', '$script:UiPageMarkers',
          '$script:UiBodyMeanings', '$script:UiSeedMaxRedirects', '$script:UiGlobalData',
          '$script:UiSessionClosed', '$script:UiSessionLeftOpen',
          '$script:UiJsonTokenRegex', '$script:UiJsonMaxDepth') -ccontains $left) {
        Invoke-Expression $a.Extent.Text
        $replayed++
    }
}
if ($replayed -ne 10) { throw "expected 10 replayed constants, found $replayed" }
$script:UiHttp = $null

$SkipSslVerify = $false
$script:Failed = $null
function Write-Fail($msg) { $script:Failed = [string]$msg; throw "WRITE-FAIL" }

$results = New-Object System.Collections.Generic.List[object]

if ($mode -eq "auth") {
    # The Suite API token request's failure line, against the loopback
    # server: one line, "Authentication failed (<status>): <answer>".
    $script:BaseUrl = "$([string]$scenario.base)/suite-api"
    $script:User = "admin"; $script:Password = "placeholder"; $script:AuthSource = "Local"
    $script:Token = $null
    foreach ($path in @($scenario.paths)) {
        $script:Failed = $null
        $script:BaseUrl = "$([string]$scenario.base)$path"
        try { Authenticate } catch {
            if ([string]$_.Exception.Message -ne "WRITE-FAIL") { throw }
        }
        $results.Add([ordered]@{ kind = "auth"; result = $script:Failed; token = $script:Token })
        $script:Token = $null
    }
} elseif ($mode -eq "token") {
    # The token functions alone.  $null stays $null through the JSON scenario.
    $cookieTokens = New-Object System.Collections.Generic.List[object]
    foreach ($c in @($scenario.cookies)) { $cookieTokens.Add((Get-UiCsrfFromCookie $c)) }
    $globalTokens = New-Object System.Collections.Generic.List[object]
    foreach ($g in @($scenario.global)) {
        $globalTokens.Add((Get-UiGlobalDataToken -Status $g.status -Text $g.text))
    }
    $messages = New-Object System.Collections.Generic.List[object]
    foreach ($m in @($scenario.messages)) {
        $messages.Add((Get-UiNoTokenMessage -OpsHost ([string]$m.host) `
            -HadCookie ([bool]$m.had_cookie) -GlobalStatus $m.status))
    }
    $results.Add([ordered]@{ kind = "token"; result = [ordered]@{
        cookies = $cookieTokens.ToArray(); global = $globalTokens.ToArray()
        messages = $messages.ToArray()
        global_data = $script:UiGlobalData
        json_max_depth = $script:UiJsonMaxDepth
        session_closed = $script:UiSessionClosed
        session_left_open = $script:UiSessionLeftOpen } })
} elseif ($mode -eq "real") {
    $webSession = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    $webSession.Cookies = New-Object System.Net.CookieContainer
    $script:WebSession = $webSession
    $base = [string]$scenario.base
    $r1 = Invoke-UiHttp -Method GET -Uri "$base/seed"
    $r2 = Invoke-UiHttp -Method GET -Uri "$base/redirect-get"
    $r3 = Invoke-UiHttp -Method POST -Uri "$base/redirect-post" -Body "a=1&b=two"
    $r4 = Invoke-UiSeed -Uri "$base/seed-redirect"
    $loop = $null
    $loopError = $null
    try { $null = Invoke-UiSeed -Uri "$base/seed-loop" } catch {
        $loop = "threw"
        # The whole chain, so a transport error is told from the limit.
        $loopError = ""
        $e = $_.Exception
        while ($null -ne $e) { $loopError += "[$($e.GetType().FullName)] $($e.Message) "; $e = $e.InnerException }
    }
    Close-UiHttp
    $err = $null
    try {
        Invoke-UiHttp -Method GET -Uri "http://127.0.0.1:1/closed" | Out-Null
    } catch {
        $err = "threw"
    }
    Close-UiHttp
    $results.Add([ordered]@{ kind = "real"; result = [ordered]@{
        statuses = @($r1.Status, $r2.Status, $r3.Status, $r4.Status)
        location = $r2.Location
        set_cookie = @($r1.SetCookie)
        loop = $loop
        loop_error = $loopError
        max_redirects = $script:UiSeedMaxRedirects
        closed = $err } })
} else {
    foreach ($case in @($scenario.cases)) {
        $script:Calls = New-Object System.Collections.Generic.List[object]
        $script:Case = $case
        function Invoke-UiHttp {
            param([string]$Method, [string]$Uri, [string]$Body = $null)
            if ($Uri.Contains("?vcf=1")) { $step = "seed" }
            elseif ($Uri.Contains("mainAction=getAuthSources")) { $step = "lookup" }
            elseif ($Uri.Contains("mainAction=logout")) { $step = "logout" }
            elseif ($Uri.EndsWith("/ui/commonJS.action?mainAction=getApplicationGlobalData")) { $step = "global" }
            elseif ($Uri.EndsWith("/ui/index.action")) { $step = "index" }
            elseif ($Method -eq "POST" -and $Uri.EndsWith("/ui/login.action")) { $step = "post" }
            else { throw "unexpected $Method $Uri" }
            $script:Calls.Add(@($Method, $step, $Body))
            $r = Get-PropValue $script:Case.responses $step
            if ($null -eq $r) { $r = [pscustomobject]@{ status = 200; content = "" } }
            if ((Get-PropValue $r "throw")) { throw "connection reset" }
            $sc = @()
            $raw = Get-PropValue $r "set_cookie"
            if ($raw) { $sc = @([string]$raw) }
            return @{ Status = [int]$r.status; Content = [string](Get-PropValue $r "content")
                SetCookie = $sc; Location = $null }
        }
        $script:OpsHost = "ops.example.test"
        $script:User = [string]$case.user
        $script:Password = [string]$case.password
        $script:AuthSource = Resolve-AuthSource ([string]$case.auth_source)
        $script:CsrfToken = $null
        $script:Failed = $null
        try {
            Start-UISession
        } catch {
            if ([string]$_.Exception.Message -ne "WRITE-FAIL") { throw }
        }
        # Not $calls: PowerShell names are case-insensitive, so that would be
        # $script:Calls itself.
        $seen = New-Object System.Collections.Generic.List[object]
        foreach ($c in $script:Calls) { $seen.Add(@($c[0], $c[1], $c[2])) }
        $results.Add([ordered]@{ kind = "case"; result = [ordered]@{
            resolved = $script:AuthSource; failed = $script:Failed
            csrf = $script:CsrfToken; calls = $seen.ToArray() } })
    }
    $results.Add([ordered]@{ kind = "constants"; result = [ordered]@{
        local_spellings = $script:LocalSpellings
        redirect_source_types = $script:UiRedirectSourceTypes
        page_markers = $script:UiPageMarkers
        body_meanings = $script:UiBodyMeanings
        seed_max_redirects = $script:UiSeedMaxRedirects
        emulated = $emulate51 } })
}

$json = ConvertTo-Json -InputObject $results.ToArray() -Depth 20
[System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "HARNESS DONE"
