# Instala a tarefa agendada silenciosa no Windows para enviar telemetria ao Cloudflare Worker a cada 20 minutos
# Uso: powershell -ExecutionPolicy Bypass -File scripts/install_live_task.ps1

$ErrorActionPreference = "Stop"

$TaskName = "EitoTavs-AI-Telemetry-Live"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ScriptPath = Join-Path $RepoRoot "scripts\collect_ai_usage.py"

$PywCmd = (Get-Command pythonw.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $PywCmd) {
    $PyCmd = (Get-Command python.exe -ErrorAction Stop | Select-Object -First 1).Source
    $Candidate = Join-Path (Split-Path $PyCmd -Parent) "pythonw.exe"
    if (Test-Path $Candidate) { $PywCmd = $Candidate } else { $PywCmd = $PyCmd }
}

$Action = New-ScheduledTaskAction `
    -Execute $PywCmd `
    -Argument "`"$ScriptPath`" --cloudflare" `
    -WorkingDirectory $RepoRoot

# Dispara a cada 20 minutos indefinidamente (e ao fazer logon)
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$TriggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 20)

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
    -Hidden

$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($TriggerLogon, $TriggerRepeat) `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Envia telemetria de IA (JSON + SVGs dark/light) para o Cloudflare Worker a cada 20 min quando houver mudanca." `
    -Force | Out-Null

Write-Host "[OK] Tarefa '$TaskName' instalada com sucesso!"
Write-Host "     Executavel: $PywCmd"
Write-Host "     Frequencia: a cada 20 minutos (silencioso, so envia quando houver tokens novos)"
Write-Host "     Log local:  $(Join-Path $RepoRoot 'scripts\.live.log')"
