param(
    [int]$Port = 5173
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
$FrontendDir = Join-Path $RepoRoot "frontend"
$NodeModules = Join-Path $FrontendDir "node_modules"

if (-not (Test-Path $NodeModules)) {
    Write-Error "Frontend dependencies not found at '$NodeModules'. Run: cd frontend; npm install"
    exit 1
}

Write-Host "Starting TripMate AI Frontend (Vite) at http://localhost:$Port ..." -ForegroundColor Cyan
Write-Host "Proxying /api requests to http://127.0.0.1:8000" -ForegroundColor DarkGray

Push-Location $FrontendDir
try {
    npm run dev -- --port $Port
}
finally {
    Pop-Location
}

