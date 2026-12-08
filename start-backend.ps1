param(
    [switch]$Reload,
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$RepoRoot = $PSScriptRoot
$BackendDir = Join-Path $RepoRoot "backend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$DataDir = Join-Path $BackendDir "data"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Backend virtual environment not found at '$VenvPython'. Create it with: cd backend; python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt"
    exit 1
}

if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir | Out-Null
}

$EnvFile = Join-Path $RepoRoot ".env"
$EnvExample = Join-Path $RepoRoot ".env.example"
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Write-Warning "No root .env found. Core planning, profiles, saved trips, and keyless Open-Meteo still work; copy .env.example to .env to add LLM/Geoapify/transport API keys."
}

Write-Host "Starting TripMate AI Backend at http://$($BindHost):$Port ..." -ForegroundColor Cyan
Write-Host "API Docs: http://$($BindHost):$Port/docs | Health: http://$($BindHost):$Port/api/health" -ForegroundColor DarkGray

Push-Location $BackendDir
try {
    $UvicornArgs = @("-m", "uvicorn", "app.main:app", "--host", $BindHost, "--port", "$Port")
    if ($Reload) {
        $UvicornArgs += "--reload"
    }
    & $VenvPython @UvicornArgs
}
finally {
    Pop-Location
}

