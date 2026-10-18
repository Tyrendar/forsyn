# Start Forsyn locally: database, migrations, API and UI (each server in its own window).
# Usage (from the repo root):  powershell -ExecutionPolicy Bypass -File scripts\start.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".env")) { throw "Missing .env: copy .env.example to .env and set POSTGRES_PASSWORD / DATABASE_URL." }

docker compose up -d --wait db
if ($LASTEXITCODE -ne 0) { throw "PostgreSQL did not start (is Docker Desktop running?)." }

& "$root\backend\.venv\Scripts\alembic.exe" -c "$root\backend\alembic.ini" upgrade head
if ($LASTEXITCODE -ne 0) { throw "Database migration failed." }

# Loopback only: never bind the API or UI to 0.0.0.0.
Start-Process powershell -WorkingDirectory "$root\backend" -ArgumentList "-NoExit", "-Command",
  ".venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
Start-Process powershell -WorkingDirectory "$root\frontend" -ArgumentList "-NoExit", "-Command", "npm run dev"

Write-Host "Forsyn starting: UI http://localhost:5173  API http://127.0.0.1:8000/docs"
