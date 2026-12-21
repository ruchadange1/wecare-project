<#
 Starts the three WeCare services in their own windows (local development / demo):
   1. AI service     http://127.0.0.1:8000
   2. Upload backend http://localhost:4000
   3. Page server    http://localhost:5500   (upload page + dashboard)
 Run from the wecare-upload-system folder:   .\run-local.ps1
 Strapi is optional for this flow (the backend skips the mirror when it is not configured).
#>
param([string]$AiDir = "C:\Teqsys\wecare-ai-service")
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not (Test-Path (Join-Path $AiDir ".env")))        { Write-Host "Missing $AiDir\.env  (see RUN_LOCAL.md step 3)" -ForegroundColor Red; exit 1 }
if (-not (Test-Path (Join-Path $here "server\.env")))  { Write-Host "Missing server\.env  (see RUN_LOCAL.md step 4)" -ForegroundColor Red; exit 1 }
if (-not (Test-Path (Join-Path $here "server\node_modules"))) { Write-Host "Run 'npm install' in the server folder first." -ForegroundColor Red; exit 1 }

Start-Process powershell -ArgumentList '-NoExit','-Command',"cd '$AiDir'; .\venv\Scripts\Activate.ps1; python -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
Start-Process powershell -ArgumentList '-NoExit','-Command',"cd '$here\server'; npm start"
Start-Process powershell -ArgumentList '-NoExit','-Command',"cd '$here\public'; python -m http.server 5500"

Write-Host "Starting... waiting 8 seconds, then opening the upload page." -ForegroundColor Green
Start-Sleep -Seconds 8
Start-Process "http://localhost:5500/index.html"
Write-Host "Dashboard: http://localhost:5500/dashboard.html   (close the three windows to stop)"
