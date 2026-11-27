$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
Write-Host 'Local UI uses the shared production service and database. Sign in with your website account.'
Write-Host 'Intraday2 (production-backed): http://127.0.0.1:8765/intraday2'
& "$PSScriptRoot/.venv/Scripts/python.exe" -m uvicorn dashboard.shared:app --host 127.0.0.1 --port 8765 --no-proxy-headers
exit $LASTEXITCODE
