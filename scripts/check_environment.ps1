<#
.SYNOPSIS
  OpsLens environment check for Windows 11. Read-only: installs nothing, changes nothing.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\check_environment.ps1
#>
$ErrorActionPreference = "Continue"
$Model = if ($env:OLLAMA_MODEL) { $env:OLLAMA_MODEL } else { "qwen3.5:4b" }
$failures = 0

function Report($Name, $Ok, $Detail, [switch]$Optional) {
    if ($Ok) { Write-Host ("[ OK ] {0,-24} {1}" -f $Name, $Detail) -ForegroundColor Green }
    elseif ($Optional) { Write-Host ("[WARN] {0,-24} {1}" -f $Name, $Detail) -ForegroundColor Yellow }
    else { Write-Host ("[FAIL] {0,-24} {1}" -f $Name, $Detail) -ForegroundColor Red; $script:failures++ }
}

function TryCmd([string]$Exe, [string[]]$CmdArgs) {
    try { $out = & $Exe @CmdArgs 2>&1 | Out-String; return @{ ok = ($LASTEXITCODE -eq 0); out = $out.Trim() } }
    catch { return @{ ok = $false; out = $_.Exception.Message } }
}

Write-Host "== OpsLens environment check ==" -ForegroundColor Cyan

$py = TryCmd "py" @("-3.12", "--version")
Report "Python 3.12" $py.ok $py.out

$docker = TryCmd "docker" @("version", "--format", "{{.Server.Version}}")
Report "Docker engine" $docker.ok ("server " + $docker.out)

$compose = TryCmd "docker" @("compose", "version", "--short")
Report "Docker Compose" $compose.ok $compose.out

$node = TryCmd "node" @("--version")
Report "Node.js" $node.ok $node.out

$npm = TryCmd "npm.cmd" @("--version")
Report "npm" $npm.ok $npm.out

$git = TryCmd "git" @("--version")
Report "Git" $git.ok $git.out -Optional

$ollama = TryCmd "ollama" @("--version")
Report "Ollama CLI" $ollama.ok $ollama.out

try {
    $ver = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3
    Report "Ollama server" $true ("version " + $ver.version + " (already running - do not start another)")
    $tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3
    $names = @($tags.models | ForEach-Object { $_.name })
    $installed = ($names -contains $Model) -or ($names -contains "$Model`:latest")
    if ($installed) { Report "Model $Model" $true "installed" }
    else { Report "Model $Model" $false ("missing. Run: ollama pull $Model   (installed: " + ($names -join ", ") + ")") }
} catch {
    Report "Ollama server" $false "not reachable on 127.0.0.1:11434 (start the Ollama app/service)"
}

if (Test-Path (Join-Path $PSScriptRoot "..\.env")) { Report ".env file" $true "present" }
else { Report ".env file" $false "missing. Copy .env.example to .env and replace every change-me value" }

$ports = @{ 5432 = "PostgreSQL"; 6379 = "Redis"; 9090 = "Prometheus"; 3100 = "Loki"; 3200 = "Tempo";
            4317 = "OTLP gRPC"; 4318 = "OTLP HTTP"; 8000 = "OpsLens API"; 5173 = "Frontend";
            8101 = "user-service"; 8102 = "order-service"; 8103 = "payment-service"; 8104 = "payment-worker" }
foreach ($p in ($ports.Keys | Sort-Object)) {
    $conn = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $proc = (Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue).ProcessName
        Report ("port $p") $true ("in use by '$proc' (" + $ports[$p] + ") - expected only if OpsLens is already running") -Optional
    }
}

$cs = Get-CimInstance Win32_ComputerSystem
$ramGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
Report "System RAM" ($ramGb -ge 15) ("$ramGb GB (target 16 GB)") -Optional
$gpu = TryCmd "nvidia-smi" @("--query-gpu=name,memory.total,memory.used", "--format=csv,noheader")
Report "NVIDIA GPU" $gpu.ok $gpu.out -Optional

Write-Host ""
if ($failures -eq 0) { Write-Host "Environment looks ready." -ForegroundColor Green; exit 0 }
Write-Host "$failures required check(s) failed. See docs\TROUBLESHOOTING.md." -ForegroundColor Red
exit 1
