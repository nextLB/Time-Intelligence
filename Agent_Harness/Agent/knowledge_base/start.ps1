param([string]$Python="python", [switch]$Cpu, [switch]$SkipDocker)
$ErrorActionPreference="Stop"
Push-Location $PSScriptRoot
# 暂存当前显卡设置，服务退出时恢复，避免影响同一终端中的其他程序。
$old=$env:CUDA_VISIBLE_DEVICES
try {
    & $Python -B -c "import sys;sys.path.insert(0,'app');from kb_paths import MODELS;sys.exit(int(not all((MODELS/n/'model.safetensors').is_file() for n in ('embed','rerank'))))"
    if ($LASTEXITCODE) { throw "Run setup.ps1 first." }
    if (Get-NetTCPConnection -LocalPort 18104 -State Listen -ErrorAction SilentlyContinue) { throw "Port 18104 already in use." }
    if ($Cpu) { $env:CUDA_VISIBLE_DEVICES="-1" }
    # 使用外部 Milvus 时跳过 Windows 端的容器管理，启动后由服务检查连接。
    if ($SkipDocker -or !(Get-Command docker -ErrorAction SilentlyContinue)) {
        Write-Host "External Milvus mode. Run docker compose up -d --wait in WSL from knowledge_base (port 29531)."
    } else {
        docker compose -p ti-rag-demo -f compose.yaml up -d --wait --wait-timeout 180
        if ($LASTEXITCODE) { throw "Demo database unavailable." }
    }
    Write-Host "After startup open http://127.0.0.1:18104/   Ctrl+C to stop."
    & $Python -B -X utf8 app/server.py
    if ($LASTEXITCODE) { throw "Demo startup failed." }
} finally { $env:CUDA_VISIBLE_DEVICES=$old; Pop-Location }
