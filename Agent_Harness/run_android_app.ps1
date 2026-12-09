<#
.SYNOPSIS
Build the Harness application as an Android APK (arm64-v8a).

.DESCRIPTION
This script cross-compiles Harness_APP with the Qt for Android kit and
writes everything into build\android-arm64. It does not touch the Windows
desktop build (run_windows_app.ps1 or the existing build\main.exe).

Prerequisites (Qt 6.12.x):
  * Qt for Android kit: Qt 6.12.1 > Android arm64-v8a
  * JDK 21 or newer
  * Android SDK platform 37 and build-tools 37.0.0
  * Android NDK 30.0.16248370
  * Android platform-tools (adb, optional, for -Install)

Install the Qt kit with MaintenanceTool, then let Qt Creator's Android
setup wizard configure the SDK/NDK, or install them manually with sdkmanager.

.PARAMETER QtAndroidKit
Qt for Android kit directory.
Default: D:\Qt6\6.12.1\android_arm64_v8a

.PARAMETER QtHostPath
Host Qt desktop kit used during cross-compilation.
Default: D:\Qt6\6.12.1\mingw_64

.PARAMETER JdkHome
JDK 21+ home directory. If omitted, JAVA_HOME and common install paths are
checked.

.PARAMETER AndroidSdk
Android SDK root. If omitted, ANDROID_SDK_ROOT, ANDROID_HOME and
%LOCALAPPDATA%\Android\Sdk are checked.

.PARAMETER NdkVersion
NDK version under <AndroidSdk>\ndk.
Default: 30.0.16248370

.PARAMETER BuildType
CMake build type: Debug (default), RelWithDebInfo or Release.
Use Debug for sideloading; Release APKs may need signing.

.PARAMETER Clean
Delete build\android-arm64 before configuring.

.PARAMETER Install
Install the generated APK to a connected device with adb.

.PARAMETER DeviceSerial
Optional adb device serial (needed when several devices are connected).

.EXAMPLE
.\run_android_app.ps1

.EXAMPLE
.\run_android_app.ps1 -Install

.EXAMPLE
.\run_android_app.ps1 -Clean -Install -DeviceSerial R58M123456A
#>

[CmdletBinding()]
param(
    [string]$QtAndroidKit = "D:\Qt6\6.12.1\android_arm64_v8a",
    [string]$QtHostPath = "D:\Qt6\6.12.1\mingw_64",
    [string]$JdkHome = "",
    [string]$AndroidSdk = "",
    [string]$NdkVersion = "30.0.16248370",
    [ValidateSet("Debug", "RelWithDebInfo", "Release")]
    [string]$BuildType = "Debug",
    [switch]$Clean,
    [switch]$Install,
    [string]$DeviceSerial = ""
)

$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "version_helpers.ps1")

$VersionInfo = Get-BuildVersionInfo -Root $PSScriptRoot
$ShortName = [string]$VersionInfo.ShortName
$Version = [string]$VersionInfo.Version

$ProjectRoot = $PSScriptRoot
$SourceDir = Join-Path $ProjectRoot "Harness_APP"
$BuildDir = Join-Path $ProjectRoot "build\android-arm64"
$CMakeLists = Join-Path $SourceDir "CMakeLists.txt"


# ============================================================
# Helper functions
# ============================================================

function Fail {
    param([string]$Message)

    Write-Host ""
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}


function Test-JavaHome {
    param([string]$Path)

    if ([string]::IsNullOrWhiteSpace($Path)) {
        return $false
    }

    $java = Join-Path $Path "bin\java.exe"
    $javac = Join-Path $Path "bin\javac.exe"

    return (Test-Path -LiteralPath $java) -and
           (Test-Path -LiteralPath $javac)
}


function Resolve-JdkHome {
    param([string]$Explicit)

    if (-not [string]::IsNullOrWhiteSpace($Explicit)) {
        if (Test-JavaHome $Explicit) {
            return $Explicit
        }

        Fail "JDK not found or incomplete: $Explicit (need bin\java.exe and bin\javac.exe)."
    }

    if ($env:JAVA_HOME -and (Test-JavaHome $env:JAVA_HOME)) {
        return $env:JAVA_HOME
    }

    $javaCommand = Get-Command "java.exe" -ErrorAction SilentlyContinue

    if ($javaCommand -and $javaCommand.Source) {
        $name = Split-Path -Leaf $javaCommand.Source

        if ($name -ieq "java.exe") {
            $candidate = Split-Path (Split-Path $javaCommand.Source -Parent) -Parent

            if (Test-JavaHome $candidate) {
                return $candidate
            }
        }
    }

    $localAppData = [Environment]::GetFolderPath("LocalApplicationData")
    $userProfile = [Environment]::GetFolderPath("UserProfile")

    $patterns = @(
        "C:\Program Files\Eclipse Adoptium\jdk-21*",
        "C:\Program Files\Java\jdk-21*",
        "C:\Program Files\Microsoft\jdk-21*",
        (Join-Path $localAppData "Programs\Eclipse Adoptium\jdk-21*"),
        (Join-Path $userProfile ".jdks\jdk-21*")
    )

    foreach ($pattern in $patterns) {
        $directories = Get-ChildItem -Path $pattern -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending

        foreach ($directory in $directories) {
            if (Test-JavaHome $directory.FullName) {
                return $directory.FullName
            }
        }
    }

    Fail "JDK 21+ not found. Install it and set JAVA_HOME, or pass -JdkHome."
}


function Resolve-AndroidSdk {
    param([string]$Explicit)

    $candidates = @()

    if (-not [string]::IsNullOrWhiteSpace($Explicit)) {
        $candidates += $Explicit
    }

    if ($env:ANDROID_SDK_ROOT) {
        $candidates += $env:ANDROID_SDK_ROOT
    }

    if ($env:ANDROID_HOME) {
        $candidates += $env:ANDROID_HOME
    }

    $localAppData = [Environment]::GetFolderPath("LocalApplicationData")
    $candidates += (Join-Path $localAppData "Android\Sdk")

    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath (Join-Path $candidate "platform-tools\adb.exe")) {
            return $candidate
        }
    }

    Fail "Android SDK not found. Install command-line tools and pass -AndroidSdk, or set ANDROID_SDK_ROOT."
}


function Resolve-Tool {
    param(
        [string]$Name,
        [string[]]$PreferredDirs
    )

    foreach ($directory in $PreferredDirs) {
        $candidate = Join-Path $directory $Name

        if (Test-Path -LiteralPath $candidate) {
            return $candidate
        }
    }

    $command = Get-Command $Name -ErrorAction SilentlyContinue

    if ($command -and $command.Source) {
        return $command.Source
    }

    return $null
}


# ============================================================
# Validate inputs
# ============================================================

if (-not (Test-Path -LiteralPath $CMakeLists)) {
    Fail "CMakeLists.txt not found: $CMakeLists"
}

if (-not (Test-Path -LiteralPath $SourceDir)) {
    Fail "Source directory not found: $SourceDir"
}


# --- Qt Android kit ---------------------------------------------------------

$QtConfig = Join-Path $QtAndroidKit "lib\cmake\Qt6\Qt6Config.cmake"

if (-not (Test-Path -LiteralPath $QtConfig)) {
    Fail @"
Qt for Android kit not found at:
  $QtAndroidKit

Install it with MaintenanceTool:
  Qt 6.12.1 > Android arm64-v8a

Or pass the correct path with -QtAndroidKit.
"@
}

$QtCMake = Join-Path $QtAndroidKit "bin\qt-cmake.bat"

if (-not (Test-Path -LiteralPath $QtCMake)) {
    $qtCmakeCandidates = Get-ChildItem `
        -Path (Join-Path $QtAndroidKit "bin") `
        -Filter "qt-cmake*" `
        -File `
        -ErrorAction SilentlyContinue |
        Where-Object { $_.Extension -in ".bat", ".cmd" }

    if ($qtCmakeCandidates) {
        $QtCMake = $qtCmakeCandidates[0].FullName
    }
}

if (-not (Test-Path -LiteralPath $QtCMake)) {
    Fail "qt-cmake wrapper not found under $QtAndroidKit\bin."
}


# --- Qt host kit ------------------------------------------------------------

$QtHostConfig = Join-Path $QtHostPath "lib\cmake\Qt6\Qt6Config.cmake"

if (-not (Test-Path -LiteralPath $QtHostConfig)) {
    Fail @"
Host Qt kit not found at:
  $QtHostPath

Keep the Windows MinGW kit installed, or pass -QtHostPath.
"@
}


# --- JDK / SDK / NDK --------------------------------------------------------

$JdkHome = Resolve-JdkHome $JdkHome
$AndroidSdk = Resolve-AndroidSdk $AndroidSdk

$NdkRoot = Join-Path (Join-Path $AndroidSdk "ndk") $NdkVersion

if (-not (Test-Path -LiteralPath $NdkRoot)) {
    Fail @"
Android NDK not found at:
  $NdkRoot

Install it with sdkmanager:
  sdkmanager "ndk;$NdkVersion"

Or pass a different version with -NdkVersion.
"@
}

$platformCandidates = @(
    (Join-Path $AndroidSdk "platforms\android-37.0"),
    (Join-Path $AndroidSdk "platforms\android-37")
)

if (-not ($platformCandidates | Where-Object { Test-Path -LiteralPath $_ })) {
    Write-Warning "Missing Android SDK platform: platforms\android-37.0 (or android-37)"
    Write-Warning "Install it with: android sdk install platforms/android-37.0"
}

$buildToolsPath = Join-Path $AndroidSdk "build-tools\37.0.0"

if (-not (Test-Path -LiteralPath $buildToolsPath)) {
    Write-Warning "Missing Android SDK component: build-tools\37.0.0"
    Write-Warning "Install it with: android sdk install build-tools/37.0.0"
}


# --- CMake / Ninja ----------------------------------------------------------

$CMakeExe = Resolve-Tool "cmake.exe" @("D:\Qt6\Tools\CMake_64\bin")

if (-not $CMakeExe) {
    Fail "cmake.exe not found. Install it with the Qt installer, or add it to PATH."
}

$NinjaExe = Resolve-Tool "ninja.exe" @("D:\Qt6\Tools\Ninja")

if (-not $NinjaExe) {
    Fail "ninja.exe not found. Install it with the Qt installer, or add it to PATH."
}


# ============================================================
# Environment
# ============================================================

$env:JAVA_HOME = $JdkHome
$env:ANDROID_SDK_ROOT = $AndroidSdk
$env:ANDROID_HOME = $AndroidSdk
$env:ANDROID_NDK_ROOT = $NdkRoot
$env:ANDROID_NDK_HOME = $NdkRoot

$extraPath = @(
    (Split-Path $CMakeExe -Parent),
    (Split-Path $NinjaExe -Parent),
    (Join-Path $JdkHome "bin")
) -join ";"

$env:Path = $extraPath + ";" + $env:Path


# ============================================================
# Clean / configure / build
# ============================================================

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "     $ShortName $Version Android APK Build     " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "Source      : $SourceDir" -ForegroundColor Gray
Write-Host "Build dir   : $BuildDir" -ForegroundColor Gray
Write-Host "Qt Android  : $QtAndroidKit" -ForegroundColor Gray
Write-Host "Qt host     : $QtHostPath" -ForegroundColor Gray
Write-Host "JDK         : $JdkHome" -ForegroundColor Gray
Write-Host "Android SDK : $AndroidSdk" -ForegroundColor Gray
Write-Host "Android NDK : $NdkRoot" -ForegroundColor Gray
Write-Host "Build type  : $BuildType" -ForegroundColor Gray
Write-Host ""

if ($Clean -and (Test-Path -LiteralPath $BuildDir)) {
    Write-Host "[1/3] Removing old Android build directory..." -ForegroundColor Yellow
    Remove-Item -LiteralPath $BuildDir -Recurse -Force
}
else {
    Write-Host "[1/3] Reusing Android build directory (use -Clean for a fresh build)." -ForegroundColor DarkGray
}

Write-Host "[2/3] Configuring with Qt for Android..." -ForegroundColor Yellow

$configureArgs = @(
    "-S", $SourceDir,
    "-B", $BuildDir,
    "-GNinja",
    "-DCMAKE_BUILD_TYPE=$BuildType",
    "-DCMAKE_MAKE_PROGRAM=$NinjaExe",
    "-DQT_HOST_PATH=$QtHostPath",
    "-DANDROID_SDK_ROOT=$AndroidSdk",
    "-DANDROID_NDK_ROOT=$NdkRoot"
)

& $QtCMake @configureArgs

if ($LASTEXITCODE -ne 0) {
    Fail "CMake configuration failed."
}

Write-Host ""
Write-Host "[3/3] Building APK..." -ForegroundColor Yellow

& $CMakeExe --build $BuildDir --target apk --parallel

if ($LASTEXITCODE -ne 0) {
    Fail "APK build failed."
}


# ============================================================
# Locate / install the APK
# ============================================================

$apk = Get-ChildItem `
    -LiteralPath $BuildDir `
    -Recurse `
    -File `
    -Filter "*.apk" `
    -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1

if (-not $apk) {
    Fail "Build finished but no APK was found under $BuildDir."
}

Write-Host ""
Write-Host "Android build finished." -ForegroundColor Green
Write-Host "APK : $($apk.FullName)" -ForegroundColor Green
Write-Host "Size: $([math]::Round($apk.Length / 1MB, 1)) MB" -ForegroundColor Green

# Copy an additional versioned APK for archives.
$DistDir = Join-Path $ProjectRoot "dist"

if (!(Test-Path -LiteralPath $DistDir)) {
    New-Item -ItemType Directory -Path $DistDir | Out-Null
}

$VersionedApk = Join-Path $DistDir `
    "$($VersionInfo.PackageName)_$Version.apk"

Copy-Item -LiteralPath $apk.FullName `
    -Destination $VersionedApk `
    -Force

Write-Host "Versioned APK: $VersionedApk" -ForegroundColor Green

if ($BuildType -eq "Release") {
    Write-Warning "Release APKs may need signing before they can be installed."
    Write-Warning "Use the default Debug build for sideloading."
}

if ($Install) {
    $AdbExe = Join-Path $AndroidSdk "platform-tools\adb.exe"

    if (-not (Test-Path -LiteralPath $AdbExe)) {
        $adbCommand = Get-Command "adb.exe" -ErrorAction SilentlyContinue

        if ($adbCommand -and $adbCommand.Source) {
            $AdbExe = $adbCommand.Source
        }
    }

    if (-not (Test-Path -LiteralPath $AdbExe)) {
        Fail "adb.exe not found. Install Android SDK platform-tools."
    }

    $installArgs = @()

    if (-not [string]::IsNullOrWhiteSpace($DeviceSerial)) {
        $installArgs += @("-s", $DeviceSerial)
    }

    $installArgs += @("install", "-r", $apk.FullName)

    Write-Host ""
    Write-Host "Installing APK to the connected device..." -ForegroundColor Yellow

    & $AdbExe @installArgs

    if ($LASTEXITCODE -ne 0) {
        Fail "adb install failed. Check the device connection and USB debugging."
    }
}

Write-Host ""
Write-Host "Manual install:" -ForegroundColor Gray
Write-Host "  adb install -r `"$($apk.FullName)`"" -ForegroundColor Gray
Write-Host ""
Write-Host "Reminder: for Wi-Fi use, the app must connect to the PC's LAN IP" -ForegroundColor Yellow
Write-Host "(for example 192.168.0.97), not 127.0.0.1, and the Python engine" -ForegroundColor Yellow
Write-Host "must listen on 0.0.0.0 (or the same LAN IP) instead of 127.0.0.1." -ForegroundColor Yellow
