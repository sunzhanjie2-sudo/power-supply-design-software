#requires -Version 5.1
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
. (Join-Path $root 'tools/release_retention.ps1')
$scratch = Join-Path $root ('artifacts/release-retention-test-' + [guid]::NewGuid().ToString('N'))
$releaseRoot = Join-Path $scratch 'releases/Windows-x64'
New-Item -ItemType Directory -Path $releaseRoot -Force | Out-Null

function New-FakePackage([string]$id, [string]$target) {
    $folder = Join-Path $releaseRoot ($id + '/' + $portableBundles[$target])
    $assets = New-Item -ItemType Directory -Path (Join-Path $folder '_internal') -Force
    $boot = Join-Path $folder $portableExecutables[$target]
    $lib = Join-Path $assets.FullName 'base_library.zip'
    Set-Content -LiteralPath $boot -Value 'boot' -Encoding ASCII
    Set-Content -LiteralPath $lib -Value 'library' -Encoding ASCII
    $files = foreach ($path in @($boot, $lib)) {
        [ordered]@{path=$path.Substring($folder.Length + 1); bytes=(Get-Item -LiteralPath $path).Length;
                   sha256=(Get-FileHash -LiteralPath $path).Hash}
    }
    [ordered]@{schema='power-design.release.v1'; id=$id; target=$target; architecture='Windows-x64'; files=@($files)} |
        ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $folder 'manifest.json') -Encoding UTF8
    return $folder
}

try {
    New-Item -ItemType Directory -Path (Join-Path $scratch 'packaging') | Out-Null
    Copy-Item -LiteralPath (Join-Path $root 'packaging/DELIVERY_README.md') -Destination (Join-Path $scratch 'packaging')
    $oldDesktop = New-FakePackage '20261206-previous' 'desktop'
    $oldWeb = New-FakePackage '20261206-previous' 'web'
    $currentDesktop = New-FakePackage '2026.12.06.2' 'desktop'
    $currentWeb = New-FakePackage '2026.12.06.1' 'web'
    $nextWeb = New-FakePackage '2026.12.06.3' 'web'
    $manualBuild = New-FakePackage 'local-debug' 'desktop'
    $custom = New-FakePackage '20261206-custom' 'desktop'
    Set-Content -LiteralPath (Join-Path $custom 'saved-project.json') -Value '{}' -Encoding ASCII
    $modified = New-FakePackage '20261206-customized-assets' 'desktop'
    Set-Content -LiteralPath (Join-Path $modified '_internal/base_library.zip') -Value 'custom!' -Encoding ASCII

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = Join-Path $releaseRoot '20261206-previous.zip'
    [IO.Compression.ZipFile]::CreateFromDirectory((Split-Path -Parent $oldDesktop), $archive,
        [IO.Compression.CompressionLevel]::Fastest, $true)
    $zipDirectory = New-Item -ItemType Directory -Path (Join-Path (Split-Path -Parent $modified) 'packages')
    $privateArchive = Join-Path $zipDirectory.FullName 'PowerDesignDesktop-20261206-customized-assets-Windows-x64.zip'
    [IO.Compression.ZipFile]::CreateFromDirectory($modified, $privateArchive,
        [IO.Compression.CompressionLevel]::Fastest, $true)

    $active = @{desktop='2026.12.06.2'; web='2026.12.06.1'}
    $removed = @(Remove-ObsoletePackages $releaseRoot $scratch $active)
    if ($removed.Count -ne 3 -or $removed.Kind -notcontains 'zip') { throw 'Expected two retired folders and one ZIP.' }
    foreach ($path in @($oldDesktop, $oldWeb, $archive)) {
        if (Test-Path -LiteralPath $path) { throw "Obsolete package remains: $path" }
    }
    foreach ($path in @($currentDesktop, $currentWeb, $nextWeb, $manualBuild, $custom, $modified, $privateArchive)) {
        if (-not (Test-Path -LiteralPath $path)) { throw "Unexpected removal: $path" }
    }
    if (@(Remove-ObsoletePackages $releaseRoot $scratch $active).Count) { throw 'Cleanup was not idempotent.' }
    'Release retention check passed.'
} finally {
    $scratchItem = Get-Item -LiteralPath $scratch -Force
    $verified = Assert-ReleasePath $scratchItem (Join-Path $root 'artifacts')
    if ($scratchItem.Name -notmatch '^release-retention-test-[0-9a-f]{32}$') { throw 'Unexpected fixture directory.' }
    $lastFixtureFiles = @(Get-RegularPackageFiles $verified)
    Remove-Item -LiteralPath $verified -Recurse -Force
}
