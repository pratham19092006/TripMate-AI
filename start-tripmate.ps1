param(
    [switch]$ReloadBackend
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
$BackendScript = Join-Path $RepoRoot "start-backend.ps1"
$FrontendScript = Join-Path $RepoRoot "start-frontend.ps1"

if (-not (Test-Path $BackendScript) -or -not (Test-Path $FrontendScript)) {
    Write-Error "Required startup scripts (start-backend.ps1 / start-frontend.ps1) were not found."
    exit 1
}

$BackendArgs = "-NoExit -ExecutionPolicy Bypass -File `"$BackendScript`""
if ($ReloadBackend) {
    $BackendArgs += " -Reload"
}
$FrontendArgs = "-NoExit -ExecutionPolicy Bypass -File `"$FrontendScript`""

Write-Host "Launching TripMate AI Backend and Frontend windows..." -ForegroundColor Cyan
$BackendProc = Start-Process -FilePath "powershell.exe" -ArgumentList $BackendArgs -WorkingDirectory $RepoRoot -PassThru

$Ready = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $Resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 2
        if ($Resp.StatusCode -eq 200) {
            $Ready = $true
            break
        }
    }
    catch {
        Start-Sleep -Milliseconds 500
    }
}

if ($Ready) {
    Write-Host "Backend is ready (PID $($BackendProc.Id)). Launching Frontend..." -ForegroundColor Green
}
else {
    Write-Warning "Backend did not respond on /api/health within 15s; launching Frontend window anyway (check the Backend window for details)."
}

$FrontendProc = Start-Process -FilePath "powershell.exe" -ArgumentList $FrontendArgs -WorkingDirectory $RepoRoot -PassThru

Write-Host ""
Write-Host "TripMate AI Local URLs:" -ForegroundColor White
Write-Host "  Frontend UI:     http://localhost:5173" -ForegroundColor Green
Write-Host "  Backend API:     http://127.0.0.1:8000" -ForegroundColor Green
Write-Host "  Swagger UI:      http://127.0.0.1:8000/docs" -ForegroundColor Green
Write-Host "  Provider Health: http://127.0.0.1:8000/api/providers/health" -ForegroundColor Green
Write-Host ""
Write-Host "Stop either service cleanly by pressing Ctrl+C inside its terminal window (Backend PID: $($BackendProc.Id), Frontend PID: $($FrontendProc.Id))." -ForegroundColor DarkGray

