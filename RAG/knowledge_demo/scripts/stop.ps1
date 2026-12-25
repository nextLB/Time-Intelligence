$ErrorActionPreference="Stop"
if (Get-NetTCPConnection -LocalPort 18104 -State Listen -ErrorAction SilentlyContinue) {
    throw "Wait for active jobs, then press Ctrl+C in the server console first."
}
docker compose -p ti-rag-demo -f "$PSScriptRoot\..\compose.yaml" stop
if ($LASTEXITCODE) { throw "Could not stop demo containers." }

