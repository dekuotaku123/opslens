<#
.SYNOPSIS
  Shut down the OpsLens development stack safely.
  1) clears every active fault through the backend (if running) and verifies cleanup,
  2) stops the Docker containers (data volumes are KEPT).
  -ResetData additionally deletes all Docker volumes after an explicit confirmation.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\stop.ps1
  powershell -ExecutionPolicy Bypass -File scripts\stop.ps1 -ResetData
#>
param([switch]$ResetData, [string]$Api = "http://127.0.0.1:8000/api/v1")
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $Root

Write-Host "== Clearing scenarios / faults ==" -ForegroundColor Cyan
try {
    $result = Invoke-RestMethod -Method Post -Uri "$Api/scenarios/payment-latency/reset" -TimeoutSec 15
    $result.cleared | Format-List | Out-String | Write-Host
    $scenarios = (Invoke-RestMethod -Uri "$Api/scenarios" -TimeoutSec 5).items
    $active = 0
    foreach ($s in $scenarios) {
        $st = Invoke-RestMethod -Uri "$Api/scenarios/$($s.id)/status" -TimeoutSec 10
        foreach ($svc in $st.active_faults.PSObject.Properties) {
            if (@($svc.Value.PSObject.Properties).Count -gt 0) { $active++; Write-Warning "$($s.id): $($svc.Name) still has active faults" }
        }
    }
    if ($active -eq 0) { Write-Host "No active faults remain." -ForegroundColor Green }
} catch {
    Write-Warning "Backend not reachable; faults (if any) expire automatically via their TTL in each service."
}

Write-Host "== Stopping containers (volumes kept) ==" -ForegroundColor Cyan
docker compose --profile grafana stop

if ($ResetData) {
    $answer = Read-Host "This DELETES all OpsLens Docker volumes (incidents, telemetry, shop data). Type DELETE to confirm"
    if ($answer -ceq "DELETE") {
        docker compose --profile grafana down -v
        Write-Host "Volumes removed. Run scripts\setup.ps1 to recreate." -ForegroundColor Yellow
    } else {
        Write-Host "Reset cancelled; data kept."
    }
}
Write-Host "Stop the backend (uvicorn) and frontend (npm run dev) terminals with Ctrl+C. Ollama is left running."
