# ============================================================
# version_helpers.ps1
#
# Load build_version_info.json and verify that
#   engine_version_info.json
#   harness_version_info.json
#   build_version_info.json
# share the same Version.
# ============================================================

function Read-VersionInfo {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "Version file not found: $Path"
    }

    $data = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 |
        ConvertFrom-Json

    if ($null -eq $data) {
        throw "Version file is empty: $Path"
    }

    if ([string]::IsNullOrWhiteSpace([string]$data.Version)) {
        throw "Version file is missing Version: $Path"
    }

    return $data
}

function Get-BuildVersionInfo {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Root,

        [switch]$AllowVersionMismatch
    )

    $build = Read-VersionInfo `
        (Join-Path $Root "build_version_info.json")

    foreach ($field in @("ProductName", "ShortName", "PackageName")) {
        if ([string]::IsNullOrWhiteSpace([string]$build.$field)) {
            throw "build_version_info.json is missing $field"
        }
    }

    $engineRelative = [string]$build.EngineVersionFile
    $harnessRelative = [string]$build.HarnessVersionFile

    if ([string]::IsNullOrWhiteSpace($engineRelative) -or
        [string]::IsNullOrWhiteSpace($harnessRelative)) {
        throw "build_version_info.json is missing EngineVersionFile or HarnessVersionFile"
    }

    $engine = Read-VersionInfo `
        (Join-Path $Root $engineRelative)

    $harness = Read-VersionInfo `
        (Join-Path $Root $harnessRelative)

    $buildVersion = [string]$build.Version
    $engineVersion = [string]$engine.Version
    $harnessVersion = [string]$harness.Version

    if ($engineVersion -ne $buildVersion -or
        $harnessVersion -ne $buildVersion) {

        $message = "Version mismatch: engine=$engineVersion, harness=$harnessVersion, build=$buildVersion"

        if ($AllowVersionMismatch) {
            Write-Warning $message
        } else {
            throw $message
        }
    }

    return $build
}
