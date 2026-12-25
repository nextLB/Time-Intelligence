param([string]$Python="python", [string]$OfflineModels="", [switch]$SkipDocker)
$ErrorActionPreference="Stop"
Push-Location $PSScriptRoot
try {
    $exe=".\.venv\Scripts\python.exe"
    if (!(Test-Path $exe)) {
        & $Python -m venv .venv
        if ($LASTEXITCODE) { throw "Failed to create venv. Use Python 3.13 x64." }
    }
    & $exe -c "import sys;sys.exit(0 if sys.version_info[:2]==(3,13) else 1)"
    if ($LASTEXITCODE) { throw "Please use Python 3.13 x64." }
    & $exe -m pip install -r requirements.txt -c scripts/requirements-win-py313.lock
    if ($LASTEXITCODE) { throw "Dependency installation failed." }
    & $exe -m pip check
    if ($LASTEXITCODE) { throw "Dependency conflict." }
    $options=@()
    if ($OfflineModels) { $options=@("--offline",$OfflineModels) }
    & $exe -X utf8 scripts/models.py @options
    if ($LASTEXITCODE) { throw "Model setup failed." }
    if ($SkipDocker -or !(Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host "External Milvus mode. Run docker compose up -d --wait in WSL from knowledge_demo (port 29531)."
        Write-Host "Python and models ready. Next: .\start.ps1 -Cpu -SkipDocker"
        return
    } else {
        docker compose -p ti-rag-demo -f compose.yaml up -d --wait --wait-timeout 180
        if ($LASTEXITCODE) { throw "Check Docker Desktop and port 29531." }
    }
    Write-Host "Ready. Run .\start.ps1 to build the sample library and start the server."
} finally { Pop-Location }


