# Registra uma Tarefa Agendada silenciosa no Windows para sincronizar
# a telemetria local de tokens de IA para o GitHub todo dia às 23:30.
#
# Uso:
#   powershell -ExecutionPolicy Bypass -File scripts/install_sync_task.ps1
# Para remover depois:
#   Unregister-ScheduledTask -TaskName "EitoTavs-AI-Telemetry-Sync" -Confirm:$false

$TaskName = "EitoTavs-AI-Telemetry-Sync"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ScriptPath = Join-Path $RepoRoot "scripts\collect_ai_usage.py"
$PythonExe = (Get-Command pythonw.exe -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
if (-not $PythonExe) {
    $PythonExe = (Get-Command python.exe -ErrorAction Stop | Select-Object -First 1 -ExpandProperty Source)
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "`"$ScriptPath`" --push" `
    -WorkingDirectory $RepoRoot

$Triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "12:00"),
    (New-ScheduledTaskTrigger -Daily -At "23:30")
)
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Triggers `
    -Settings $Settings `
    -Description "Sincroniza totais agregados de tokens de IA para o perfil GitHub @eitotavs (2x/dia)." `
    -Force | Out-Null

Write-Host "Tarefa agendada '$TaskName' instalada com sucesso (diária às 12:00 e 23:30)."
Write-Host "Para testar agora: Start-ScheduledTask -TaskName '$TaskName'"
