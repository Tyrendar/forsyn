# Back up the Forsyn database to backups\forsyn-<timestamp>.sql.gz (plain SQL, gzip).
# pg_dump runs inside the container, so no PostgreSQL client is needed on Windows.
# Restore (into an empty database):
#   docker cp backups\<file>.sql.gz <container>:/tmp/restore.sql.gz
#   docker compose exec -T db sh -c 'gunzip -c /tmp/restore.sql.gz | psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force backups | Out-Null
$out = "backups\forsyn-$(Get-Date -Format 'yyyyMMdd-HHmmss').sql.gz"

docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner | gzip > /tmp/forsyn-backup.sql.gz'
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed (is the database running?)." }
$id = (docker compose ps -q db).Trim()
docker cp "${id}:/tmp/forsyn-backup.sql.gz" $out
if ($LASTEXITCODE -ne 0) { throw "Copying the backup out of the container failed." }
docker compose exec -T db rm -f /tmp/forsyn-backup.sql.gz | Out-Null
Write-Host "Backup written to $out ($([math]::Round((Get-Item $out).Length / 1MB, 1)) MB)"
