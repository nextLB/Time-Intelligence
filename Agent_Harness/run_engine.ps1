param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "version_helpers.ps1")

$VersionInfo = Get-BuildVersionInfo -Root $PSScriptRoot
$ShortName = [string]$VersionInfo.ShortName
$Version = [string]$VersionInfo.Version

$ProjectRoot = $PSScriptRoot
$AgentDir = Join-Path $ProjectRoot "Agent"
$EngineScript = Join-Path $AgentDir "main.py"

if (!(Test-Path -LiteralPath $EngineScript)) {
    throw "Engine script not found: $EngineScript"
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "       $ShortName $Version Python Engine       " -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "Script: $EngineScript" -ForegroundColor Gray
Write-Host "Python: $Python" -ForegroundColor Gray
Write-Host "Listening: 127.0.0.1:9000" -ForegroundColor Gray
Write-Host "Type 'stop' and press Enter to quit." -ForegroundColor Gray
Write-Host ""

Push-Location -LiteralPath $AgentDir

try {
    & $Python $EngineScript
}
finally {
    Pop-Location
    Write-Host ""
    Write-Host "Python engine stopped." -ForegroundColor Yellow
}
