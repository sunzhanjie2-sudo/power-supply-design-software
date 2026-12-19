#requires -Version 5.1
[CmdletBinding()]
param([ValidateSet('all','desktop','web')][string]$Target='all',
      [string]$Python, [switch]$IncludePersonalQr, [switch]$SkipFrontend,
      [switch]$UseBuiltPackages)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'release_retention.ps1')
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not $Python) { $Python = Join-Path $projectRoot '.venv-web/Scripts/python.exe' }
$releaseVersion = & $Python (Join-Path $projectRoot 'app_release.py')
if ($LASTEXITCODE -ne 0 -or -not (Get-ReleaseOrder $releaseVersion)) { throw 'Invalid version in CHANGELOG.md.' }

function Test-ExecutableStartup([IO.FileInfo]$exe, [string]$part, [string]$version) {
    $arguments = '--release-check'
    if ($part -eq 'web') {
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
        $listener.Start()
        try { $port = $listener.LocalEndpoint.Port }
        finally { $listener.Stop() }
        $arguments = "--port $port"
    }
    $process = Start-Process -FilePath $exe.FullName -ArgumentList $arguments -WorkingDirectory $exe.DirectoryName -WindowStyle Hidden -PassThru
    try {
        if ($part -eq 'desktop') {
            if (-not $process.WaitForExit(30 * 1000) -or $process.ExitCode -ne 0) { throw 'Desktop workspace failed to start.' }
        } else {
            $url = "http://127.0.0.1:$port"
            $deadline = [DateTime]::UtcNow.AddSeconds(35)
            $health = $null
            do {
                $process.Refresh()
                if ($process.HasExited) { throw 'Local web service quit during startup.' }
                try { $health = Invoke-RestMethod "$url/api/health" -TimeoutSec 2 }
                catch { Start-Sleep -Milliseconds 200 }
            } until ($health -or [DateTime]::UtcNow -ge $deadline)
            if (-not $health.local_only -or $health.release_version -cne $version) { throw 'Local web release check failed.' }
            if ($env:POWER_DESIGN_KERNEL -eq 'cpp' -and $health.calculation_kernel -ne 'cpp') {
                throw 'Local web did not load the C++ kernel.'
            }
            $changes = Invoke-WebRequest "$url/help/changes.html" -UseBasicParsing -TimeoutSec 5
            $page = Invoke-WebRequest "$url/" -UseBasicParsing -TimeoutSec 5
            if ($changes.StatusCode -ne 200 -or -not $changes.Content.Contains($version) -or $page.StatusCode -ne 200) {
                throw 'Local web version history or workspace is unavailable.'
            }
        }
    } finally {
        $process.Refresh()
        if (-not $process.HasExited) { $process.Kill(); [void]$process.WaitForExit(5000) }
        $process.Dispose()
    }
}

# Refuse redirectors in the releases path before creating or deleting anything.
$releaseRoot = $projectRoot
foreach ($name in @('releases', 'Windows-x64')) {
    $path = Join-Path $releaseRoot $name
    if (-not (Test-Path -LiteralPath $path)) { New-Item -ItemType Directory -Path $path | Out-Null }
    $releaseRoot = Assert-ReleasePath (Get-Item -LiteralPath $path -Force) $releaseRoot
}
$lockPath = Join-Path $releaseRoot '.publish.lock'
$statePath = Join-Path $releaseRoot 'current.json'
foreach ($path in @($lockPath, $statePath)) {
    if (Test-Path -LiteralPath $path) { [void](Assert-ReleasePath (Get-Item -LiteralPath $path -Force) $releaseRoot) }
}
$lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
try {
    $active = @{}
    if (Test-Path -LiteralPath $statePath) {
        $state = Get-Content -LiteralPath $statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($state.schema -ne 'power-design.current-release.v1' -or -not $state.packages) { throw 'Invalid current.json.' }
        foreach ($entry in $state.packages.PSObject.Properties) {
            if (-not $portableBundles.ContainsKey($entry.Name) -or -not (Get-ReleaseOrder $entry.Value)) { throw 'Invalid package in current.json.' }
            $active[$entry.Name] = [string]$entry.Value
        }
    }
    $parts = if ($Target -eq 'all') { @('desktop', 'web') } else { @($Target) }
    foreach ($part in $parts) {
        if (Test-OldRelease $releaseVersion $active[$part]) { throw "Refusing to replace the newer $part release $($active[$part])." }
    }
    if (-not $UseBuiltPackages) {
        & (Join-Path $PSScriptRoot 'build_release.ps1') -Target $Target -ReleaseId $releaseVersion -Python $Python `
            -IncludePersonalQr:$IncludePersonalQr -SkipFrontend:$SkipFrontend
    }

    $versionPath = Assert-ReleasePath (Get-Item -LiteralPath (Join-Path $releaseRoot $releaseVersion) -Force) $releaseRoot
    $notesHash = (Get-FileHash -LiteralPath (Join-Path $projectRoot 'CHANGELOG.md') -Algorithm SHA256).Hash
    foreach ($part in $parts) {
        $folder = Assert-ReleasePath (Get-Item -LiteralPath (Join-Path $versionPath $portableBundles[$part]) -Force) $releaseRoot
        $files = @(Get-RegularPackageFiles $folder)
        $manifest = Get-Content -LiteralPath (Join-Path $folder 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($manifest.id -cne $releaseVersion -or $manifest.version -cne $releaseVersion -or $manifest.target -ne $part) {
            throw "Expected built package $part $releaseVersion."
        }
        $exe = Get-Item -LiteralPath (Join-Path $folder $portableExecutables[$part])
        $notes = Join-Path $folder '_internal/resources/help/library/CHANGELOG.md'
        if ($exe.VersionInfo.ProductVersion -cne $releaseVersion -or (Get-FileHash -LiteralPath $notes -Algorithm SHA256).Hash -ne $notesHash) {
            throw "Built $part release version or changelog differs from the source."
        }
        $verified = & (Join-Path $PSScriptRoot 'release_manifest.ps1') -Folder $folder
        if (-not $verified.Verified -or $verified.Files + 1 -ne $files.Count) { throw "Incomplete or altered $part bundle." }
        Test-ExecutableStartup $exe $part $releaseVersion
        $active[$part] = $releaseVersion
        Write-Output "Startup and package verified: $($exe.FullName)"
    }

    $stage = Join-Path $releaseRoot ('.current-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [ordered]@{schema='power-design.current-release.v1'; packages=$active} |
            ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $stage -Encoding UTF8
        if (Test-Path -LiteralPath $statePath) { [IO.File]::Replace($stage, $statePath, [NullString]::Value) }
        else { [IO.File]::Move($stage, $statePath) }
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage }
    }
    Write-Output "Current release registry: $statePath"
    $removed = @(Remove-ObsoletePackages $releaseRoot $projectRoot $active)
    $removed | Format-Table -AutoSize Kind, @{Name='MiB'; Expression={[Math]::Round($_.Bytes / 1MB, 2)}}, Path
    $bytes = ($removed | Measure-Object -Property Bytes -Sum).Sum
    Write-Output ('Retired {0} portable folders/ZIPs ({1:N2} MiB, {2} bytes).' -f $removed.Count, ($bytes / 1MB), [long]$bytes)
} finally { $lock.Dispose() }
