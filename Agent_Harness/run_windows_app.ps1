$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "version_helpers.ps1")

$VersionInfo = Get-BuildVersionInfo -Root $PSScriptRoot
$ShortName = [string]$VersionInfo.ShortName
$Version = [string]$VersionInfo.Version

$ProjectRoot = $PSScriptRoot
$SourceDir = Join-Path $ProjectRoot "Harness_APP"
$BuildDir = Join-Path $ProjectRoot "build"
$ExePath = Join-Path $BuildDir "main.exe"

$env:Path = "D:\Qt6\Tools\mingw1510_64\bin;D:\Qt6\6.12.1\mingw_64\bin;" + $env:Path

if (!(Test-Path -LiteralPath (Join-Path $SourceDir "CMakeLists.txt"))) {
    throw "CMakeLists.txt not found: $SourceDir"
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "      $ShortName $Version App Build & Run      " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

if (!(Test-Path -LiteralPath $BuildDir)) {
    New-Item -ItemType Directory -Path $BuildDir | Out-Null
}

# Decide whether a rebuild is needed:
# If the exe exists and no source is newer than it, skip the build and launch.
# This lets you run this script from several terminals to start multiple app instances.
$NeedBuild = $true

if (Test-Path -LiteralPath $ExePath) {
    $ExeTime = (Get-Item -LiteralPath $ExePath).LastWriteTime

    $NewestSource = Get-ChildItem -LiteralPath $SourceDir -Recurse -File |
        Where-Object {
            $_.Extension -in ".cpp", ".h", ".txt", ".json", ".in"
        } |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1

    if ($NewestSource -and $NewestSource.LastWriteTime -le $ExeTime) {
        $NeedBuild = $false
    }
}

try {
    if ($NeedBuild) {
        Write-Host "`n[1/3] Configuring CMake..." -ForegroundColor Yellow

        cmake -S $SourceDir -B $BuildDir `
            -G "MinGW Makefiles" `
            -DCMAKE_BUILD_TYPE=Release

        if ($LASTEXITCODE -ne 0) {
            throw "CMake configuration failed."
        }

        Write-Host "`n[2/3] Building application..." -ForegroundColor Yellow

        cmake --build $BuildDir --parallel

        if ($LASTEXITCODE -ne 0) {
            throw "Build failed."
        }
    }
    else {
        Write-Host "`n[1/3] Already up to date, skipping build." -ForegroundColor DarkGray
        Write-Host "[2/3] Skipping build." -ForegroundColor DarkGray
    }

    if (!(Test-Path -LiteralPath $ExePath)) {
        throw "Executable not found: $ExePath"
    }

    Write-Host "`n[3/3] Starting application..." -ForegroundColor Green

    & $ExePath

    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Application exited with code $LASTEXITCODE."
    }
}
finally {
    Write-Host "`n[Build] Build directory retained: $BuildDir" -ForegroundColor Green
}
