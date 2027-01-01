# Behaviour harness for the install.ps1 materialization check (issue #255).
#
# Extracts the functions under test verbatim from the real template with the
# PowerShell AST, stubs the Suite API reads, runs one task described by a JSON
# scenario file, and writes the observed result as JSON for
# tests/test_install_ps1_materialization.py to compare against the core
# classifier (vcfcf_core.dashboards.materialization) and install.py.
#
# Usage: <pwsh|powershell> -NoProfile -NonInteractive -ExecutionPolicy Bypass
#        -File <this> <install.ps1> <scenario.json> <out.json>
# (tests/ps_runner.py builds that line; VCFCF_PS_EXE picks the interpreter.)
#
# Written for pwsh 7 and Windows PowerShell 5.1.  The POSIX hosts only have
# pwsh 7; 5.1 is proven only by a windows-latest run with
# VCFCF_PS_EXE=powershell.  Results go to <out.json> (UTF-8, no BOM), never
# through stdout, so console encoding cannot corrupt them.
param(
    [Parameter(Mandatory = $true)][string]$TemplatePath,
    [Parameter(Mandatory = $true)][string]$ScenarioPath,
    [Parameter(Mandatory = $true)][string]$OutPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

trap {
    # Name the failing line: a bare message is useless from a test log.
    [Console]::Error.WriteLine("HARNESS ERROR: $($_.Exception.Message)")
    [Console]::Error.WriteLine($_.InvocationInfo.PositionMessage)
    [Console]::Error.WriteLine($_.ScriptStackTrace)
    exit 1
}

# 5.1 writes the OEM code page to a redirected stdout; pin UTF-8 so the
# printed lines the tests read round-trip (Python decodes as UTF-8).
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

# Windows PowerShell 5.1 ships an ETS Count property on System.Array that
# makes ConvertTo-Json emit {"value": [...], "Count": n} for some arrays.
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
    "Write-Ok", "Write-Warn", "Write-Step", "Get-PropValue", "Get-PropList", "Get-StatusCode",
    "Get-MaterializationWait", "ConvertFrom-MatJson", "Test-MatMapping", "Get-MatMembers", "Get-MatJsonArray",
    "ConvertFrom-DashboardExportZip", "Get-MatPendingResources", "Get-MatPendingKinds",
    "Test-MatIncomplete", "Test-MatOwnerExportEmpty", "Get-MatClassification", "Complete-MatStatuses",
    "Get-MatQuoted", "Get-MatTheResources", "Get-MatDescription", "Get-DashboardIdNames",
    "Export-DashboardsZip", "Export-ContentZip", "Get-AdapterKindKeys", "Read-MatState",
    "Test-MatPending", "Get-MatNotesHeading", "Get-MatPendingSentence",
    "Invoke-MaterializationCheck", "Invoke-MaterializationReport",
    "Write-MaterializationTrailer", "Write-AdvisoryTrailer",
    "Install-Dashboard", "Get-AllSkippedSummaries", "Get-DashboardAdvisoryNames",
    "Get-BoundedNames", "Get-ViewAdvisoryNames", "Invoke-Install",
    # issue #199: the shortfall check and the widget-floor preflight
    "Get-ImportCountFindings", "ConvertTo-WholeCount", "Get-ImportShortfallMessage", "Get-ImportUninterpretableMessage", "Add-ImportShortfalls", "Get-LostImportLines",
    "Invoke-WidgetFloorPreflight", "Get-DashboardWidgetPairs", "Get-OpsVersion",
    "ConvertFrom-ReleaseName", "ConvertTo-VersionTuple", "Compare-VersionTuple",
    "Format-VersionTuple", "Get-ImportCheck",
    # issue #369: the report feature preflight Invoke-Install runs
    "Invoke-ReportFeaturePreflight", "Test-ReportsHaveFeatures",
    # 2026-12-14: OK only from the result's own count; the license preflight
    "Get-StateWord", "Get-ImportStateMessage", "Get-ImportNotImportedMessage", "Get-ImportTypeVerdict", "Add-ImportUnconfirmed", "Get-ViewDefCount",
    # 2026-12-14 review: one shape table, judged against the count sent
    "Get-EntryCounts", "Get-StateKey", "Test-ShapeCounter", "Get-StrictImportShape", "Get-TailText",
    "Get-StrictCounts", "Get-StrictImportVerdict", "Get-CtxLicenseHint", "Add-ImportVerdict",
    "Get-ViewsNotImportedMessage", "Get-LostImportReason", "Get-AttentionHeading", "Get-AttentionDoneLine",
    "Invoke-LicensePreflight", "Get-RawMember", "Test-JsonObject",
    "Test-ExpiredLicense", "Format-EpochMs", "Get-LicenseRefusalMessage")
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
# restated here, so a drifted constant fails the parity test.
$assignments = $ast.FindAll({
    param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst]
}, $true)
$replayed = 0
foreach ($a in $assignments) {
    $left = $a.Left.Extent.Text
    if ($left -like '$script:Mat*' -or $left -like '$script:Advisory*' -or
        $left -like '$script:Shortfall*' -or $left -like '$script:WidgetType*' -or
        $left -eq '$script:ImportLossSentence' -or $left -eq '$script:VersionUnreadableNote' -or
        $left -eq '$script:UnconfirmedPrefix' -or $left -like '$script:License*') {
        Invoke-Expression $a.Extent.Text
        $replayed++
    }
}
if ($replayed -lt 10) { throw "expected the Mat*/Advisory* constants, replayed $replayed" }

# Parsed with the template's own reader, so date-like strings in a scenario
# stay strings on pwsh 7.5+ exactly as they do in the shipped code.
$scenario = ConvertFrom-MatJson (Get-Content -LiteralPath $ScenarioPath -Raw -Encoding UTF8)

# --- stubs ------------------------------------------------------------------
# The export queue: each item is a zip path (bytes returned) or an object
# {"error": "..."} (thrown, as the real Export-DashboardsZip throws).
$script:ExportQueue = New-Object System.Collections.Generic.List[object]
$script:ExportCalls = 0
$script:KindsCalls = 0
$script:Slept = New-Object System.Collections.Generic.List[int]
$script:StubKinds = $null
$script:StubKindsError = $false

function Load-ExportQueue($Items) {
    $script:ExportQueue.Clear()
    foreach ($i in @($Items)) { $script:ExportQueue.Add($i) }
}

function Export-DashboardsZip {
    $script:ExportCalls++
    $item = $script:ExportQueue[0]
    $script:ExportQueue.RemoveAt(0)
    if ($item -is [string]) { return ,[System.IO.File]::ReadAllBytes($item) }
    throw [string](Get-PropValue $item "error")
}

function Get-AdapterKindKeys {
    $script:KindsCalls++
    if ($script:StubKindsError) { throw "adapterkinds read failed (403)" }
    $set = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::Ordinal)
    foreach ($k in @($script:StubKinds)) { $null = $set.Add([string]$k) }
    return ,$set
}

$sleepFn = { param($s) $script:Slept.Add([int]$s) }

function ConvertTo-Pairs($Wanted) {
    $pairs = New-Object System.Collections.Generic.List[object]
    foreach ($p in @($Wanted)) { $pairs.Add(@([string]$p[0], [string]$p[1])) }
    return ,$pairs
}

function ConvertTo-StatusJson($Statuses) {
    $out = New-Object System.Collections.Generic.List[object]
    foreach ($st in $Statuses) {
        $out.Add([ordered]@{
            id = $st.Id; name = $st.Name; state = $st.State
            pending = @($st.Pending); missing = @($st.Missing); resources = @($st.Resources)
            after = $st.After; kinds_known = $st.KindsKnown
            describe = (Get-MatDescription $st)
        })
    }
    return ,$out.ToArray()
}

function Get-InfoLines([scriptblock]$Block) {
    # Run $Block, returning the Write-Host lines it printed.  The block keeps
    # its own results in script scope so they do not mix with the lines.
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($rec in @(& $Block 6>&1)) { $lines.Add([string]$rec) }
    return ,$lines.ToArray()
}

$result = $null
switch ($scenario.mode) {
    "classify" {
        $cases = New-Object System.Collections.Generic.List[object]
        foreach ($c in @($scenario.cases)) {
            $wanted = New-Object System.Collections.Specialized.OrderedDictionary ([System.StringComparer]::Ordinal)
            foreach ($p in @($c.wanted)) { $wanted[[string]$p[0]] = [string]$p[1] }
            $kinds = $null
            if (-not $c.kinds_unknown) { $kinds = @($c.kinds) }
            # Optional scenario keys (StrictMode: read through the property table).
            $ownerEmpty = $false; $ownerId = ""
            if ($c.PSObject.Properties["owner_empty"]) { $ownerEmpty = [bool]$c.owner_empty }
            if ($c.PSObject.Properties["owner_id"]) { $ownerId = [string]$c.owner_id }
            $st = Get-MatClassification -Exported @($c.exported) -Wanted $wanted -InstalledKinds $kinds `
                -OwnerExportEmpty $ownerEmpty -OwnerUserId $ownerId
            $st = Complete-MatStatuses -Statuses $st -After ([int]$c.after)
            $cases.Add((ConvertTo-StatusJson $st))
        }
        $result = $cases.ToArray()
    }
    "exportzip" {
        $dashes = ConvertFrom-DashboardExportZip -ZipBytes ([System.IO.File]::ReadAllBytes($scenario.good))
        $ids = @($dashes | ForEach-Object { [string](Get-PropValue $_ "id") })
        $err = ""
        try {
            $null = ConvertFrom-DashboardExportZip -ZipBytes ([System.Text.Encoding]::ASCII.GetBytes("not a zip"))
        } catch {
            $err = $_.Exception.Message
        }
        # Each badly shaped export: the error text, or "" plus the ids read.
        $bad = New-Object System.Collections.Generic.List[object]
        foreach ($path in @($scenario.bad)) {
            $e = ""; $got = @()
            try {
                $d = ConvertFrom-DashboardExportZip -ZipBytes ([System.IO.File]::ReadAllBytes([string]$path))
                $got = @($d | ForEach-Object { [string](Get-PropValue $_ "id") })
            } catch {
                $e = $_.Exception.Message
            }
            $bad.Add([ordered]@{ error = $e; ids = $got })
        }
        $result = [ordered]@{ ids = $ids; error = $err; bad = $bad.ToArray() }
    }
    "wait" {
        $waits = New-Object System.Collections.Generic.List[int]
        foreach ($c in @($scenario.cases)) {
            [System.Environment]::SetEnvironmentVariable("VCFCF_MATERIALIZATION_WAIT_S", [string]$c.env)
            $req = $null
            if ($null -ne $c.req) { $req = [int]$c.req }
            $waits.Add((Get-MaterializationWait $req))
        }
        $result = $waits.ToArray()
    }
    "idnames" {
        $all = New-Object System.Collections.Generic.List[object]
        foreach ($doc in @($scenario.docs)) {
            $pairs = New-Object System.Collections.Generic.List[object]
            foreach ($p in (Get-DashboardIdNames -DashJson ([string]$doc) -OwnerId "u1")) {
                $pairs.Add(@($p[0], $p[1]))
            }
            $all.Add($pairs.ToArray())
        }
        $result = $all.ToArray()
    }
    "check" {
        Load-ExportQueue $scenario.exports
        $script:StubKinds = @($scenario.kinds)
        $script:StubKindsError = [bool]$scenario.kinds_error
        $pairs = ConvertTo-Pairs $scenario.dashboards
        $script:Out = $null
        if ($scenario.fn -eq "report") {
            $req = $null
            if ($null -ne $scenario.requested_wait) { $req = [int]$scenario.requested_wait }
            $skip = [bool]$scenario.skip
            $script:OwnerId = ""
            if ($scenario.PSObject.Properties["owner_id"]) { $script:OwnerId = [string]$scenario.owner_id }
            $lines = Get-InfoLines {
                $script:Out = Invoke-MaterializationReport -Dashboards $pairs -Skip:$skip `
                    -RequestedWait $req -SleepFn $sleepFn -OwnerId $script:OwnerId
            }
            $result = [ordered]@{
                warnings = @($script:Out.Warnings); notes = @($script:Out.Notes)
                lines = $lines; slept = @($script:Slept); export_calls = $script:ExportCalls
                kinds_calls = $script:KindsCalls
            }
        } else {
            $lines = Get-InfoLines {
                $script:Out = Invoke-MaterializationCheck -Dashboards $pairs `
                    -WaitSeconds ([int]$scenario.wait) -SleepFn $sleepFn
            }
            $result = [ordered]@{
                statuses = (ConvertTo-StatusJson $script:Out); lines = $lines
                slept = @($script:Slept); export_calls = $script:ExportCalls
                kinds_calls = $script:KindsCalls
            }
        }
    }
    "client" {
        # The two real Suite API readers, against a stubbed Invoke-Api.  Their
        # harness stubs above are replaced by the template's own definitions.
        foreach ($f in $fns) {
            if ($f.Name -eq "Export-DashboardsZip" -or $f.Name -eq "Export-ContentZip" -or
                $f.Name -eq "Get-AdapterKindKeys") {
                Invoke-Expression $f.Extent.Text
            }
        }
        $script:Calls = New-Object System.Collections.Generic.List[string]
        $script:ExportPolls = 0
        # The template's own try count; no pause between tries here.
        $script:ExportZipTries = 5
        $script:ExportZipRetryS = 0
        $script:Downloads = 0
        function Get-ScenarioInt($Name, $Default) {
            if ($null -eq $scenario.PSObject.Properties[$Name]) { return $Default }
            return [int]$scenario.$Name
        }
        $script:BaseUrl = "https://ops.example.test/suite-api"
        $script:Token = "t"
        $SkipSslVerify = $false
        function Invoke-Api {
            param([string]$Method, [string]$Path, [hashtable]$Headers = @{}, [object]$Body = $null, [hashtable]$Query = @{})
            $script:Calls.Add("$Method $Path")
            if ($Path -eq "/api/adapterkinds") {
                if ($scenario.kinds_status -ne 200) { return @{ __statusCode = [int]$scenario.kinds_status; __body = "no" } }
                return ('{"adapter-kind":[{"key":"VMWARE"},{"name":"no key"},{"key":"mpb_rubrik"}]}' | ConvertFrom-Json)
            }
            if ($Method -eq "POST") {
                if ($scenario.post_status -ne 200) { return @{ __statusCode = [int]$scenario.post_status; __body = ("x" * 400) } }
                $script:Posted = $Body
                return ('{}' | ConvertFrom-Json)
            }
            $script:ExportPolls++
            if ($script:ExportPolls -le 2) { return ('{"state":"FINISHED","startTime":100,"id":"a"}' | ConvertFrom-Json) }
            # After a download: the status read that shows whether the
            # export is still this run ("replaced": another one took over).
            if ($script:Downloads -gt 0 -and $null -ne $scenario.PSObject.Properties["replaced"]) {
                switch ([string]$scenario.replaced) {
                    "newer"   { return ('{"state":"FINISHED","startTime":300,"id":"c"}' | ConvertFrom-Json) }
                    "running" { return ('{"state":"RUNNING","startTime":200,"id":"b"}' | ConvertFrom-Json) }
                    "status"  { return @{ __statusCode = 503; __body = "no" } }
                }
            }
            return ('{"state":"FINISHED","startTime":200,"id":"b"}' | ConvertFrom-Json)
        }
        $script:ProgressSeen = ""
        function Invoke-WebRequest {
            param($Uri, $Method, $Headers, [switch]$UseBasicParsing, [switch]$SkipCertificateCheck, $OutFile)
            $script:Calls.Add("DOWNLOAD $Uri basic=$UseBasicParsing")
            $script:ProgressSeen = [string]$ProgressPreference
            $script:Downloads++
            # "download_ok_on": the try that answers 200 (earlier ones 400).
            $okOn = Get-ScenarioInt "download_ok_on" 0
            if ($okOn -gt 0) {
                if ($script:Downloads -lt $okOn) {
                    $ex = New-Object System.Exception "Response status code does not indicate success"
                    Add-Member -InputObject $ex -MemberType NoteProperty -Name Response `
                        -Value ([pscustomobject]@{ StatusCode = [System.Net.HttpStatusCode]400 })
                    throw $ex
                }
                [System.IO.File]::WriteAllBytes($OutFile, [byte[]](80, 75, 9))
                return
            }
            if ($scenario.download_status -eq -1) {
                throw (New-Object System.Exception "connection reset")
            }
            if ($scenario.download_status -ne 200) {
                # The shape both runtimes give: an exception whose .Response
                # carries .StatusCode (HttpResponseMessage / HttpWebResponse).
                $ex = New-Object System.Exception "Response status code does not indicate success"
                Add-Member -InputObject $ex -MemberType NoteProperty -Name Response `
                    -Value ([pscustomobject]@{ StatusCode = [System.Net.HttpStatusCode][int]$scenario.download_status })
                throw $ex
            }
            [System.IO.File]::WriteAllBytes($OutFile, [byte[]](80, 75, 9))
        }
        $kinds = $null; $kindsErr = ""
        try { $kinds = Get-AdapterKindKeys } catch { $kindsErr = $_.Exception.Message }
        $kindsType = ""
        if ($null -ne $kinds) { $kindsType = $kinds.GetType().Name }
        $bytes = $null; $exportErr = ""; $posted = ""
        try {
            $bytes = Export-DashboardsZip -TimeoutSeconds 5
            $posted = ($script:Posted | ConvertTo-Json -Compress)
        } catch { $exportErr = $_.Exception.Message }
        $kindsOut = @()
        if ($null -ne $kinds) {
            $kindsOut = New-Object string[] $kinds.Count
            $kinds.CopyTo($kindsOut)
            [System.Array]::Sort($kindsOut, [System.StringComparer]::Ordinal)
        }
        $bytesOut = @()
        if ($null -ne $bytes) { $bytesOut = @($bytes | ForEach-Object { [int]$_ }) }
        $result = [ordered]@{
            kinds = $kindsOut; kinds_type = $kindsType; kinds_error = $kindsErr; bytes = $bytesOut
            progress_during = $script:ProgressSeen; progress_after = [string]$ProgressPreference
            export_error = $exportErr; posted = $posted; calls = $script:Calls.ToArray()
        }
    }
    "dashboard" {
        # Install-Dashboard records only what the import changed.
        $script:StubImportResult = $scenario.import_result
        function Load-RawTextFile($Path) { return [string]$scenario.dash_json }
        function Get-DashboardIds { param($DashJson, $OwnerId) return @("id1") }
        function New-DashboardZip {
            param($ViewsXml, $DashJson, $Marker, $OwnerId, $NViews, $NDashboards, $DashboardIds)
            return [byte[]]@(1, 2)
        }
        function Import-ContentZip { param($ZipBytes, $Label) return $script:StubImportResult }
        function Join-Path { param($Path, $ChildPath) return $ChildPath }
        $recorded = [System.Collections.Generic.List[object]]::new()
        $ctx = @{
            BundleDir  = "/b"
            Manifest   = ([pscustomobject]@{ content = [pscustomobject]@{
                dashboards = [pscustomobject]@{ file = "/b/dash.json" } } })
            Marker     = "m"
            OwnerId    = "u1"
            Warnings   = [System.Collections.Generic.List[string]]::new()
            Advisories = [System.Collections.Generic.List[string]]::new()
            Names      = @()
            ImportedDashboards = $recorded
        }
        $null = Get-InfoLines { Install-Dashboard $ctx }
        $pairs = New-Object System.Collections.Generic.List[object]
        foreach ($p in $recorded) { $pairs.Add(@($p[0], $p[1])) }
        $result = [ordered]@{ recorded = $pairs.ToArray(); warnings = $ctx.Warnings.Count }
    }
    "install" {
        # Invoke-Install end to end with every Suite API step stubbed.  It ends
        # in "exit 2" when a warning (STALLED) is present, so the out file is
        # written BEFORE it runs and the exit code is the observable.
        Load-ExportQueue $scenario.exports
        $script:StubKinds = @($scenario.kinds)
        $script:ContentRegistry = @()
        $script:OpsHost = "ops.example.test"; $script:User = "admin"; $script:AuthSource = "local"
        $SkipMaterializationCheck = [switch][bool]$scenario.skip
        $MaterializationWait = [Nullable[int]]0
        $IgnoreExpiredLicense = [switch]$false
        function Authenticate { }
        function Get-MarkerFilename { return "1L.v1" }
        function Get-OwnerId { return "u1" }
        function Invoke-InstallBundle {
            param($Bundle, $GlobalCtx, [ref]$Step, $TotalSteps)
            foreach ($p in @($scenario.dashboards)) {
                $GlobalCtx.ImportedDashboards.Add(@([string]$p[0], [string]$p[1]))
            }
            foreach ($a in @($scenario.advisories)) { $GlobalCtx.Advisories.Add([string]$a) }
            $w = [System.Collections.Generic.List[string]]::new()
            foreach ($x in @($scenario.warnings)) { $w.Add([string]$x) }
            return $w
        }
        Set-Content -LiteralPath $OutPath -Value '{"started": true}' -Encoding UTF8
        Invoke-Install -SelectedBundles @(@{ Dir = "/b"; Manifest = $null; Name = "b" })
        exit 0
    }
    default { throw "unknown mode $($scenario.mode)" }
}

$json = ConvertTo-Json -InputObject $result -Depth 20
[System.IO.File]::WriteAllText($OutPath, $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "HARNESS DONE"
