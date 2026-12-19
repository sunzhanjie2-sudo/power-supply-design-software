#requires -Version 5.1
<# Build self-contained Windows x64 folders. Never bundles the virtualenv or
   node_modules; never overwrites a release directory. Run from any directory. #>
[CmdletBinding()]
param([ValidateSet('web','desktop','all')][string]$Target='all',
      [ValidatePattern('^[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*$')][string]$ReleaseId,
      [string]$Python='', [switch]$SkipFrontend,
      [switch]$IncludePersonalQr)
$ErrorActionPreference='Stop'
$projectRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if (-not $Python) { $Python=Join-Path $projectRoot '.venv-web/Scripts/python.exe' }
$personalQr=Join-Path $projectRoot 'examples/90W_QR_L6565_252_442V.json'
if ($IncludePersonalQr -and -not (Test-Path -LiteralPath $personalQr -PathType Leaf)) {
    throw 'Personal QR example is missing from the local project.'
}
function Run-Checked([string]$program,[string[]]$arguments) {
    & $program @arguments
    if ($LASTEXITCODE -ne 0) { throw "$program failed: $LASTEXITCODE" }
}
Push-Location $projectRoot
try {
    $projectVersion = & $Python (Join-Path $projectRoot 'app_release.py')
    if ($LASTEXITCODE -ne 0) { throw 'Correct the version entry in CHANGELOG.md before building.' }
    if (-not $ReleaseId) { $ReleaseId=$projectVersion }
    $releaseRoot=Join-Path $projectRoot ('releases/Windows-x64/'+$ReleaseId)
    $targets=if($Target -eq 'all'){@('desktop','web')}else{@($Target)}
    foreach ($part in $targets) {
        $folderName=if($part -eq 'desktop'){'PowerDesignDesktop'}else{'PowerDesignWeb'}
        $folder=Join-Path $releaseRoot $folderName
        if (Test-Path -LiteralPath $folder) { throw "Release exists; choose a new ReleaseId: $folder" }
    }
    Run-Checked $Python @('-c','import PyInstaller; import sys; assert sys.maxsize>2**32')
    if ($env:POWER_DESIGN_KERNEL -ne 'python') {
        $zig = Join-Path $projectRoot 'artifacts/cxx-toolchain/ziglang/zig.exe'
        if ($env:CXX -or (Test-Path -LiteralPath $zig) -or (Get-Command cl.exe,g++.exe -ErrorAction SilentlyContinue)) {
            Run-Checked $Python @((Join-Path $projectRoot 'tools/build_power_kernel.py'))
        }
        Run-Checked $Python @('-c','import power_kernel as k; print("Solver:", k.BACKEND, k.FALLBACK_REASON)')
    }
    if ($Target -ne 'desktop' -and -not $SkipFrontend) {
        Push-Location (Join-Path $projectRoot 'web_app/frontend')
        try {
            Run-Checked 'npm.cmd' @('run','build')
            if (Test-Path -LiteralPath 'vite.pcs.config.ts') {Run-Checked 'npx.cmd' @('--no-install','vite','build','--config','vite.pcs.config.ts')}
        } finally { Pop-Location }
    }
    foreach ($part in $targets) {
        $folderName=if($part -eq 'desktop'){'PowerDesignDesktop'}else{'PowerDesignWeb'}
        $folder=Join-Path $releaseRoot $folderName
        if (Test-Path -LiteralPath $folder) { throw "Release exists; choose a new ReleaseId: $folder" }
        Run-Checked $Python @('-m','PyInstaller','--noconfirm','--distpath',$releaseRoot,
            '--workpath',(Join-Path $projectRoot ('artifacts/build/'+$ReleaseId+'/'+$part)),
            (Join-Path $projectRoot ('packaging/'+$part+'.spec')))
        $readme=if($part -eq 'web'){'WEB_README.txt'}else{'DESKTOP_README.txt'}
        Copy-Item -LiteralPath (Join-Path $projectRoot ('packaging/'+$readme)) -Destination (Join-Path $folder 'README.txt')
        if ($part -eq 'web') {
            Copy-Item -LiteralPath (Join-Path $projectRoot 'packaging/StartWeb.cmd') -Destination (Join-Path $folder 'StartWeb.cmd')
        }
        if ($IncludePersonalQr) {
            $localExamples=Join-Path $folder 'user_data/examples'
            New-Item -ItemType Directory -Path $localExamples -Force | Out-Null
            Copy-Item -LiteralPath $personalQr -Destination $localExamples
            $biasSummary=Join-Path $projectRoot 'user_data/qr_startup_personal.json'
            if (Test-Path -LiteralPath $biasSummary -PathType Leaf) {
                $biasFolder=Join-Path $folder '_internal/user_data'
                New-Item -ItemType Directory -Path $biasFolder -Force | Out-Null
                Copy-Item -LiteralPath $biasSummary -Destination $biasFolder
            }
        }
        & (Join-Path $PSScriptRoot 'release_manifest.ps1') -Folder $folder -Write -Target $part -ReleaseId $ReleaseId -Version $projectVersion
        Write-Output "Built complete portable folder: $folder"
    }
    $deliveryReadme=Join-Path $releaseRoot 'README.md'
    if (-not (Test-Path -LiteralPath $deliveryReadme)) {
        Copy-Item -LiteralPath (Join-Path $projectRoot 'packaging/DELIVERY_README.md') -Destination $deliveryReadme
    }
} finally { Pop-Location }
