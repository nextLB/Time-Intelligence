# ============================================================
# package_windows.ps1
#
# Build and package the Windows Qt client for LAN distribution.
#
# Before running this script:
#   Edit Harness_APP/main.cpp and set the backend server address:
#
#       BackendController controller(
#           "192.168.x.x",
#           9000,
#           &window
#       );
#
# What this script does:
#   1. Builds Harness_APP in Release mode (unless -SkipBuild).
#   2. Creates dist\HarnessApp.
#   3. Copies main.exe.
#   4. Runs windeployqt to copy Qt DLLs and plugins.
#   5. Optionally creates a timestamped ZIP of the folder.
#
# The Python engine, RAG data, account database and .env are NOT
# packaged. They stay on your LAN server.
#
# Examples:
#   .\package_windows.ps1
#   .\package_windows.ps1 -Zip
#   .\package_windows.ps1 -SkipBuild -Zip
# ============================================================

[CmdletBinding()]
param(
    [switch]$SkipBuild,

    [switch]$Zip
)

$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "version_helpers.ps1")

$VersionInfo = Get-BuildVersionInfo -Root $PSScriptRoot
$ProductName = [string]$VersionInfo.ProductName
$ShortName = [string]$VersionInfo.ShortName
$Version = [string]$VersionInfo.Version
$PackageName = [string]$VersionInfo.PackageName

# ------------------------------------------------------------
# Paths
# ------------------------------------------------------------

$ProjectRoot = $PSScriptRoot
$SourceDir = Join-Path $ProjectRoot "Harness_APP"

# Use a separate build directory so packaging does not conflict with
# a client instance currently running from build\main.exe.
$BuildDir = Join-Path $ProjectRoot "build\package"

$DistRoot = Join-Path $ProjectRoot "dist"
$AppDir = Join-Path $DistRoot $PackageName
$ExePath = Join-Path $BuildDir "main.exe"

$QtRoot = "D:\Qt6\6.12.1\mingw_64"
$QtBin = Join-Path $QtRoot "bin"
$WindeployQt = Join-Path $QtBin "windeployqt.exe"

$MinGwBin = "D:\Qt6\Tools\mingw1510_64\bin"
$CMakeExe = "D:\Qt6\Tools\CMake_64\bin\cmake.exe"

# ------------------------------------------------------------
# Validate inputs
# ------------------------------------------------------------

if (-not (Test-Path -LiteralPath (Join-Path $SourceDir "CMakeLists.txt"))) {
    throw "CMakeLists.txt not found: $SourceDir"
}

if (-not (Test-Path -LiteralPath $WindeployQt)) {
    throw "windeployqt.exe not found: $WindeployQt"
}

if (-not (Test-Path -LiteralPath $CMakeExe)) {
    $CMakeExe = "cmake"
}

# Remind the packager about the compiled-in server address.
$MainCpp = Join-Path $SourceDir "main.cpp"

if (Test-Path -LiteralPath $MainCpp) {
    $MainCppText = Get-Content -LiteralPath $MainCpp -Raw

    if ($MainCppText -match '"127\.0\.0\.1"') {
        Write-Warning "Harness_APP/main.cpp still contains 127.0.0.1."
        Write-Warning "If clients should connect over the LAN, edit the server address before packaging."
    }
}

$env:Path = "$MinGwBin;$QtBin;" + $env:Path

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "   $ShortName $Version Windows Client Package  " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "Source     : $SourceDir" -ForegroundColor Gray
Write-Host "Build dir  : $BuildDir" -ForegroundColor Gray
Write-Host "Package dir: $AppDir" -ForegroundColor Gray
Write-Host ""

# ------------------------------------------------------------
# Build
# ------------------------------------------------------------

if ($SkipBuild) {
    if (!(Test-Path -LiteralPath $ExePath)) {
        throw "Executable not found: $ExePath"
    }

    $ExeTime = (Get-Item -LiteralPath $ExePath).LastWriteTime
    $HarnessVersionFile = Join-Path $SourceDir `
        "version\harness_version_info.json"
    $VersionTime = (Get-Item -LiteralPath $HarnessVersionFile).LastWriteTime

    if ($VersionTime -gt $ExeTime) {
        throw "harness_version_info.json is newer than main.exe. Rebuild or remove -SkipBuild."
    }

    Write-Host "[1/3] Skipping build (-SkipBuild)." -ForegroundColor DarkGray
} else {
    Write-Host "[1/3] Configuring CMake..." -ForegroundColor Yellow

    & $CMakeExe -S $SourceDir -B $BuildDir `
        -G "MinGW Makefiles" `
        -DCMAKE_BUILD_TYPE=Release

    if ($LASTEXITCODE -ne 0) {
        throw "CMake configuration failed."
    }

    Write-Host "[2/3] Building Release..." -ForegroundColor Yellow

    & $CMakeExe --build $BuildDir --parallel

    if ($LASTEXITCODE -ne 0) {
        throw "Build failed."
    }
}

if (-not (Test-Path -LiteralPath $ExePath)) {
    throw "Executable not found: $ExePath"
}

# ------------------------------------------------------------
# Create clean package folder
# ------------------------------------------------------------

Write-Host "[3/3] Creating package folder..." -ForegroundColor Yellow

if (Test-Path -LiteralPath $AppDir) {
    Remove-Item -LiteralPath $AppDir -Recurse -Force
}

New-Item -ItemType Directory -Path $AppDir -Force | Out-Null

Copy-Item -LiteralPath $ExePath -Destination $AppDir

# Small deployment note for testers.
$ReadmePath = Join-Path $AppDir "README.txt"

@"
$ProductName $Version - Windows Client
===================================

The server address is compiled into main.exe.
Before packaging, edit:

  Harness_APP\main.cpp

  BackendController controller(
      "192.168.x.x",
      9000,
      &window
  );

How to run
----------
1. Make sure the Python engine is running on the server.
2. Make sure this PC can reach the server on the configured TCP port.
3. Double-click main.exe.
"@ | Set-Content -LiteralPath $ReadmePath -Encoding ASCII

$VersionFilePath = Join-Path $AppDir "version.txt"
"$ProductName $Version" |
    Set-Content -LiteralPath $VersionFilePath -Encoding ASCII

# ------------------------------------------------------------
# Deploy Qt runtime and plugins
# ------------------------------------------------------------

Write-Host "Deploying Qt runtime and plugins..." -ForegroundColor Yellow

Push-Location $AppDir

try {
    & $WindeployQt `
        --release `
        --compiler-runtime `
        --no-translations `
        main.exe

    if ($LASTEXITCODE -ne 0) {
        throw "windeployqt failed with exit code $LASTEXITCODE."
    }
}
finally {
    Pop-Location
}

$PlatformPlugin = Join-Path $AppDir "platforms\qwindows.dll"

if (-not (Test-Path -LiteralPath $PlatformPlugin)) {
    throw "Qt platform plugin was not deployed: $PlatformPlugin"
}

# ------------------------------------------------------------
# Summary
# ------------------------------------------------------------

$TotalBytes = (Get-ChildItem -LiteralPath $AppDir -Recurse -File |
    Measure-Object -Property Length -Sum).Sum

$TotalMb = [math]::Round($TotalBytes / 1MB, 1)

Write-Host ""
Write-Host "Package created successfully." -ForegroundColor Green
Write-Host "Folder : $AppDir" -ForegroundColor Green
Write-Host "Size   : $TotalMb MB" -ForegroundColor Green

if ($Zip) {
    $Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $ZipPath = Join-Path $DistRoot `
        "${PackageName}_${Version}_$Stamp.zip"

    Compress-Archive `
        -Path (Join-Path $AppDir "*") `
        -DestinationPath $ZipPath `
        -Force

    Write-Host "ZIP    : $ZipPath" -ForegroundColor Green
}

Write-Host ""
Write-Host "Server checklist:" -ForegroundColor Yellow
Write-Host "  1. Harness_APP/main.cpp: set the server LAN IP before packaging." -ForegroundColor Gray
Write-Host "  2. Agent/config.py: HOST must listen on 0.0.0.0 (or the LAN IP)." -ForegroundColor Gray
Write-Host "  3. Allow inbound TCP 9000 in Windows Firewall (Private profile)." -ForegroundColor Gray
Write-Host "  4. Start the Python engine before testers connect." -ForegroundColor Gray
Write-Host "  5. Do not expose TCP 9000 directly to the public internet." -ForegroundColor Gray
Write-Host ""
