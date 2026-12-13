# Helpers for retiring generated packages after a successful publication.
$portableBundles = @{desktop = 'PowerDesignDesktop'; web = 'PowerDesignWeb'}
$portableExecutables = @{desktop = 'SwitchingPowerSupplyDesign_V0.exe'; web = 'PowerDesignWeb.exe'}

function Get-ReleaseOrder([string]$id) {
    if ($id -match '^\d{4}\.\d{2}\.\d{2}\.\d{1,5}$') { return [version]$id }
    if ($id -match '^(\d{4})(\d{2})(\d{2})(?:[-_][a-zA-Z0-9_-]+)?$') {
        return [version]($Matches[1] + '.' + $Matches[2] + '.' + $Matches[3] + '.0')
    }
    return $null
}

function Test-OldRelease([string]$id, [string]$active) {
    $oldOrder = Get-ReleaseOrder $id
    $activeOrder = Get-ReleaseOrder $active
    return $null -ne $oldOrder -and $null -ne $activeOrder -and $oldOrder -lt $activeOrder
}

function Assert-ReleasePath([System.IO.FileSystemInfo]$item, [string]$root) {
    $resolved = (Resolve-Path -LiteralPath $item.FullName).Path
    if (-not $resolved.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase) -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unsafe release path: $resolved"
    }
    return $resolved
}

function Get-RegularPackageFiles([string]$folder) {
    $directories = [Collections.Generic.Stack[string]]::new()
    $directories.Push($folder)
    while ($directories.Count) {
        foreach ($item in Get-ChildItem -LiteralPath ($directories.Pop()) -Force) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Package contains a link: $($item.FullName)" }
            if ($item.PSIsContainer) { $directories.Push($item.FullName) }
            else { $item }
        }
    }
}

function Get-PackageFileMap($manifest, [string]$id, [string]$part) {
    if ($manifest.schema -ne 'power-design.release.v1' -or $manifest.id -ne $id -or
        $manifest.target -ne $part -or $manifest.architecture -ne 'Windows-x64') {
        throw "Unexpected $part manifest for $id."
    }
    $expected = @{}
    foreach ($entry in $manifest.files) {
        $path = ([string]$entry.path).Replace('\', '/')
        if ($expected.ContainsKey($path) -or $path -match '(^|/)\.{1,2}(/|$)|//|:' -or
            ($path -cnotin @($portableExecutables[$part], 'README.txt', 'StartWeb.cmd', $portableQrPath) -and
             -not $path.StartsWith('_internal/', [StringComparison]::Ordinal))) {
            throw "Unrecognized or private package entry: $path"
        }
        $expected[$path] = $entry
    }
    if (-not $expected.ContainsKey($portableExecutables[$part]) -or -not $expected.ContainsKey('_internal/base_library.zip')) {
        throw "Incomplete executable manifest for $id/$part."
    }
    return $expected
}

function Assert-PackageFile($file, $expected, [string]$relative) {
    if ($null -eq $expected -or $file.Length -ne $expected.bytes -or
        ($relative -eq $portableQrPath -and $expected.sha256 -ne $originalQrHash)) {
        throw "File requires preservation: $relative"
    }
    $stream = if ($file -is [IO.FileInfo]) { $file.OpenRead() } else { $file.Open() }
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '')
        if ($expected.sha256 -ne $digest) { throw "File was modified: $relative" }
    } finally { $stream.Dispose(); $hash.Dispose() }
}

function Get-OldFolderSize([string]$folder, [string]$id, [string]$part) {
    $files = @(Get-RegularPackageFiles $folder)
    $manifestPath = Join-Path $folder 'manifest.json'
    $expected = Get-PackageFileMap (Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json) $id $part
    $bytes = 0L
    foreach ($file in $files) {
        if ($file.FullName -ne $manifestPath) {
            $relative = $file.FullName.Substring($folder.Length + 1).Replace('\', '/')
            Assert-PackageFile $file $expected[$relative] $relative
        }
        $bytes += $file.Length
    }
    return $bytes
}

function Test-OldArchive([string]$file, [string]$id, [string[]]$parts, [switch]$Combined) {
    $zip = [IO.Compression.ZipFile]::OpenRead($file)
    try {
        $prefix = if ($Combined) { "$id/" } else { '' }
        $archiveFiles = @{}
        foreach ($entry in $zip.Entries) {
            $name = $entry.FullName.Replace('\', '/')
            if ($name.EndsWith('/')) { continue }
            if ($archiveFiles.ContainsKey($name)) { throw "Duplicate ZIP entry: $name" }
            $archiveFiles[$name] = $entry
        }
        $expected = @{}
        if ($Combined) { $expected[$prefix + 'README.md'] = $deliveryReadme }
        $manifests = @()
        foreach ($part in $parts) {
            $base = $prefix + $portableBundles[$part] + '/'
            $name = $base + 'manifest.json'
            $entry = $archiveFiles[$name]
            if ($null -eq $entry) { continue }
            $reader = [IO.StreamReader]::new($entry.Open())
            try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json }
            finally { $reader.Dispose() }
            $table = Get-PackageFileMap $manifest $id $part
            foreach ($key in $table.Keys) { $expected[$base + $key] = $table[$key] }
            $manifests += $name
        }
        if (-not $manifests.Count) { throw 'No verified portable manifest in ZIP.' }
        foreach ($name in $archiveFiles.Keys) {
            if ($name -in $manifests) { continue }
            $relative = if ($name.EndsWith('/' + $portableQrPath)) { $portableQrPath } else { $name }
            Assert-PackageFile $archiveFiles[$name] $expected[$name] $relative
            $expected.Remove($name)
        }
        if ($Combined) { $expected.Remove($prefix + 'README.md') }
        if ($expected.Count) { throw 'ZIP is missing files declared in its manifest.' }
    } finally { $zip.Dispose() }
}

function Remove-ObsoleteArchive($item, [string]$id, [string[]]$parts, [switch]$Combined) {
    try {
        $path = Assert-ReleasePath $item $releaseRoot
        Test-OldArchive $path $id $parts -Combined:$Combined
        $bytes = $item.Length
        $sidecar = Get-Item -LiteralPath ($path + '.sha256') -Force -ErrorAction SilentlyContinue
        if ($sidecar -and ($sidecar.PSIsContainer -or $sidecar.Length -gt 1000 -or
                ($sidecar.Attributes -band [IO.FileAttributes]::ReparsePoint))) { throw 'Unexpected ZIP checksum file.' }
        if ($sidecar) {
            $recorded = (Get-Content -LiteralPath $sidecar.FullName -Raw -Encoding ASCII).Trim()
            if ($recorded -ne (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash) { throw 'ZIP checksum differs.' }
        }
        Remove-Item -LiteralPath $path -Force
        if ($sidecar) { Remove-Item -LiteralPath $sidecar.FullName -Force; $bytes += $sidecar.Length }
        [pscustomobject]@{Path=$path; Kind='zip'; Bytes=$bytes}
    } catch { Write-Warning "Retained $($item.FullName). $($_.Exception.Message)" }
}

function Remove-ObsoletePackages([string]$releaseRoot, [string]$projectRoot, [hashtable]$active) {
    # Every removal is below the resolved Windows release root. Verify tracked
    # files once, then inspect the managed manifest and payload of each package.
    if (Test-Path -LiteralPath (Join-Path $projectRoot '.git')) {
        $tracked = @(git -C $projectRoot ls-files -- 'releases/Windows-x64')
        if ($LASTEXITCODE -ne 0 -or $tracked.Count) { throw 'Unexpected Git-tracked paths inside Windows releases.' }
    }
    $portableQrPath = 'user_data/examples/90W_QR_L6565_252_442V.json'
    $originalQr = Join-Path $projectRoot 'examples/90W_QR_L6565_252_442V.json'
    $originalQrHash = if (Test-Path -LiteralPath $originalQr -PathType Leaf) { (Get-FileHash -LiteralPath $originalQr).Hash }
    $readme = Get-Item -LiteralPath (Join-Path $projectRoot 'packaging/DELIVERY_README.md')
    $deliveryReadme = @{bytes=$readme.Length; sha256=(Get-FileHash -LiteralPath $readme.FullName).Hash}
    $retentionFloor = @{}
    foreach ($part in $active.Keys) {
        $path = Join-Path $releaseRoot ($active[$part] + '/' + $portableBundles[$part])
        if ((Test-Path -LiteralPath (Join-Path $path $portableExecutables[$part]) -PathType Leaf) -and
             (Test-Path -LiteralPath (Join-Path $path '_internal/base_library.zip') -PathType Leaf)) {
            $retentionFloor[$part] = $active[$part]
        } else { Write-Warning "Missing current $part package. Retaining older $part packages." }
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    foreach ($versionFolder in Get-ChildItem -LiteralPath $releaseRoot -Directory -Force) {
        $id = $versionFolder.Name
        $retiredParts = @($retentionFloor.Keys | Where-Object { Test-OldRelease $id $retentionFloor[$_] })
        if (-not $retiredParts.Count) { continue }
        try { $versionPath = Assert-ReleasePath $versionFolder $releaseRoot }
        catch { Write-Warning $_; continue }
        foreach ($part in $retiredParts) {
            $folder = Get-Item -LiteralPath (Join-Path $versionPath $portableBundles[$part]) -Force -ErrorAction SilentlyContinue
            if (-not $folder -or -not $folder.PSIsContainer) { continue }
            try {
                $path = Assert-ReleasePath $folder $releaseRoot
                $bytes = Get-OldFolderSize $path $id $part
                $processName = [IO.Path]::GetFileNameWithoutExtension($portableExecutables[$part])
                $exe = Join-Path $path $portableExecutables[$part]
                $running = @(Get-Process -Name $processName -ErrorAction SilentlyContinue | Where-Object { -not $_.Path -or $_.Path -eq $exe })
                if ($running.Count) { throw 'An executable from this package may be in use.' }
                Remove-Item -LiteralPath $path -Recurse -Force
                [pscustomobject]@{Path=$path; Kind=$part; Bytes=$bytes}
            } catch { Write-Warning "Retained $($folder.FullName). $($_.Exception.Message)" }
        }
        $packages = Get-Item -LiteralPath (Join-Path $versionPath 'packages') -Force -ErrorAction SilentlyContinue
        if ($packages -and $packages.PSIsContainer) {
            try { $packagePath = Assert-ReleasePath $packages $releaseRoot }
            catch { Write-Warning $_; continue }
            foreach ($part in $retiredParts) {
                $zipName = $portableBundles[$part] + "-${id}-Windows-x64.zip"
                $zip = Get-Item -LiteralPath (Join-Path $packagePath $zipName) -Force -ErrorAction SilentlyContinue
                if ($zip -and -not $zip.PSIsContainer) { Remove-ObsoleteArchive $zip $id @($part) }
            }
            if (-not @(Get-ChildItem -LiteralPath $packagePath -Force).Count) { Remove-Item -LiteralPath $packagePath }
        }
        $left = @(Get-ChildItem -LiteralPath $versionPath -Force)
        if ($left.Count -eq 1 -and $left[0].Name -ceq 'README.md' -and -not $left[0].PSIsContainer -and
            -not ($left[0].Attributes -band [IO.FileAttributes]::ReparsePoint) -and
            (Get-FileHash -LiteralPath $left[0].FullName).Hash -eq $deliveryReadme.sha256) {
            Remove-Item -LiteralPath $left[0].FullName
        }
        if (-not @(Get-ChildItem -LiteralPath $versionPath -Force).Count) { Remove-Item -LiteralPath $versionPath }
    }
    foreach ($zip in Get-ChildItem -LiteralPath $releaseRoot -Filter '*.zip' -File -Force) {
        $id = $zip.BaseName
        $retiredParts = @($retentionFloor.Keys | Where-Object { Test-OldRelease $id $retentionFloor[$_] })
        if ($retiredParts.Count) { Remove-ObsoleteArchive $zip $id $retiredParts -Combined }
    }
}
