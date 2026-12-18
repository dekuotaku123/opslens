<#
.SYNOPSIS
  Run demo scenarios end to end through the real OpsLens API and verify the results
  against the independent fixtures (tests\scenarios\fixtures).
.PARAMETER Scenario
  payment-latency | db-pool-exhaustion | memory-pressure | queue-backlog | deployment-regression | all
.PARAMETER Mode
  live (local Ollama model) or deterministic_demo. Default: backend AGENT_MODE.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\demo.ps1 -Scenario payment-latency -Mode live
#>
param(
    [string]$Scenario = "payment-latency",
    [ValidateSet("", "live", "deterministic_demo")][string]$Mode = "",
    [string]$Api = "http://127.0.0.1:8000/api/v1"
)
$ErrorActionPreference = "Stop"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
$Python = Join-Path $Root "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { throw "backend venv not found - run scripts\setup.ps1 first" }

try { Invoke-RestMethod -Uri "$Api/health" -TimeoutSec 3 | Out-Null }
catch { throw "OpsLens backend is not running at $Api (cd backend; uvicorn app.main:app)" }

$argsList = @((Join-Path $Root "scripts\run_scenario.py"), "--api", $Api, "--scenario", $Scenario)
if ($Mode) { $argsList += @("--mode", $Mode) }
try {
    & $Python @argsList
    $code = $LASTEXITCODE
} finally {
    # Never leave a fault active, even on Ctrl+C.
    try { Invoke-RestMethod -Method Post -Uri "$Api/scenarios/payment-latency/reset" -TimeoutSec 10 | Out-Null } catch { }
}
exit $code
