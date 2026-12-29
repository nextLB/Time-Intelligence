param([string]$Python="python", [string]$OfflineModels="", [switch]$SkipDocker)
$ErrorActionPreference="Stop"
Push-Location $PSScriptRoot
try {
    # 使用项目独立的虚拟环境，避免修改上级项目的依赖。
    $exe=".\.venv\Scripts\python.exe"
    if (!(Test-Path $exe)) {
        & $Python -m venv .venv
        if ($LASTEXITCODE) { throw "Failed to create venv. Use Python 3.13 x64." }
    }
    & $exe -c "import sys;sys.exit(0 if sys.version_info[:2]==(3,13) else 1)"
    if ($LASTEXITCODE) { throw "Please use Python 3.13 x64." }
    # 按已验证的版本约束安装依赖，随后检查依赖关系。
    & $exe -m pip install -r requirements.txt -c scripts/requirements-win-py313.lock
    if ($LASTEXITCODE) { throw "Dependency installation failed." }
    & $exe -m pip check
    if ($LASTEXITCODE) { throw "Dependency conflict." }
    # 提供离线目录时从本机复制模型，否则按需下载并核对权重。
    $options=@()
    if ($OfflineModels) { $options=@("--offline",$OfflineModels) }
    & $exe -X utf8 scripts/models.py @options
    if ($LASTEXITCODE) { throw "Model setup failed." }
    # 外部数据库模式只准备客户端环境，数据库由用户在 WSL 中单独启动。
    if ($SkipDocker -or !(Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host "External Milvus mode. Run docker compose up -d --wait in WSL from knowledge_demo (port 29531)."
        Write-Host "Python and models ready. Next: .\start.ps1 -Cpu -SkipDocker"
        return
    } else {
        docker compose -p ti-rag-demo -f compose.yaml up -d --wait --wait-timeout 180
        if ($LASTEXITCODE) { throw "Check Docker Desktop and port 29531." }
    }
    Write-Host "Ready. Run .\start.ps1 to start the server."
} finally { Pop-Location }


