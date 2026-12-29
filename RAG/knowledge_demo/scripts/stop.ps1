$ErrorActionPreference="Stop"
# 先确认应用已停止，再关闭本项目的容器并保留数据卷。
if (Get-NetTCPConnection -LocalPort 18104 -State Listen -ErrorAction SilentlyContinue) {
    throw "Wait for active jobs, then press Ctrl+C in the server console first."
}
docker compose -p ti-rag-demo -f "$PSScriptRoot\..\compose.yaml" stop
if ($LASTEXITCODE) { throw "Could not stop demo containers." }

