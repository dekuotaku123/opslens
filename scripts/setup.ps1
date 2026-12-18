<#
.SYNOPSIS
  One-time setup on Windows 11: infrastructure, backend venv, migrations, seed data, frontend deps.
  Safe to re-run (idempotent). Never deletes data.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#>
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root

if (-not (Test-Path ".env")) {
    throw ".env not found. Copy .env.example to .env and replace every 'change-me' value first."
}
if (Select-String -Path ".env" -Pattern "change-me" -Quiet) {
    Write-Warning ".env still contains 'change-me' placeholders. Replace them (passwords and FAULT_ADMIN_TOKEN)."
}

Write-Host "== 1/5 Starting infrastructure + synthetic services (docker compose) ==" -ForegroundColor Cyan
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose up failed" }

Write-Host "== 2/5 Waiting for PostgreSQL ==" -ForegroundColor Cyan
$deadline = (Get-Date).AddMinutes(2)
do {
    Start-Sleep -Seconds 2
    $state = docker inspect --format "{{.State.Health.Status}}" opslens-postgres-1 2>$null
} until ($state -eq "healthy" -or (Get-Date) -gt $deadline)
if ($state -ne "healthy") { throw "PostgreSQL did not become healthy (docker compose logs postgres)" }

Write-Host "== 3/5 Backend virtual environment (Python 3.12) ==" -ForegroundColor Cyan
Set-Location (Join-Path $Root "backend")
if (-not (Test-Path ".venv")) { py -3.12 -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip | Out-Null
# Exact, cross-platform pinned dependency set (generated with: uv pip compile --universal)
& .\.venv\Scripts\python.exe -m pip install -r requirements.lock
if ($LASTEXITCODE -ne 0) { throw "backend dependency installation failed" }
& .\.venv\Scripts\python.exe -m pip install --no-deps -e ".[dev]"
if ($LASTEXITCODE -ne 0) { throw "backend dependency installation failed" }

Write-Host "== 4/5 Database migrations + seed ==" -ForegroundColor Cyan
& .\.venv\Scripts\alembic.exe upgrade head
if ($LASTEXITCODE -ne 0) { throw "alembic upgrade failed" }
& .\.venv\Scripts\python.exe ..\scripts\seed.py

Write-Host "== 5/5 Frontend dependencies ==" -ForegroundColor Cyan
Set-Location (Join-Path $Root "frontend")
npm.cmd ci
if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }

Set-Location $Root
Write-Host ""
Write-Host "Setup complete. Start the app in two terminals:" -ForegroundColor Green
Write-Host "  cd backend;  .\.venv\Scripts\Activate.ps1;  uvicorn app.main:app --reload"
Write-Host "  cd frontend; npm run dev        ->  http://127.0.0.1:5173"
