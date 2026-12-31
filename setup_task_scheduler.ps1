<#
.SYNOPSIS
    Регистрация единой задачи планировщика Windows (Task Scheduler) для трекера Pinnacle/Chainlink.
.DESCRIPTION
    Создаёт задачу PinnFeed_Tracker, которая каждые 5 минут (бессрочно, включая после перезагрузки ПК)
    вызывает `pythonw.exe main.py tick` в скрытом режиме (без мигающих окон консоли).
    Всю логику расписания (адаптивный опрос 15/30/60 мин, ночной режим с 03:00 МСК,
    ежечасные отчёты 19:55–02:55 МСК и утренняя статистика в 09:55 МСК) выполняет сам скрипт.
    Логи пишутся в data\tracker.log.
#>

param(
    [string]$ProjectDir = "D:\My_pin_project",
    [string]$PythonExe = "",
    [switch]$Unregister,
    [switch]$Status
)

$ErrorActionPreference = "Stop"

$TaskName = "PinnFeed_Tracker"
$LegacyTasks = @("PinnFeed_Poll", "PinnFeed_Report", "PinnFeed_Resolve")

if ($Status) {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -eq $t) {
        Write-Host "Task '$TaskName' is NOT registered."
        exit 1
    }
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "Task: $TaskName (State: $($t.State))"
    Write-Host "LastRunTime:    $($info.LastRunTime)"
    Write-Host "LastTaskResult: $($info.LastTaskResult)"
    Write-Host "NextRunTime:    $($info.NextRunTime)"
    exit 0
}

if ($Unregister) {
    foreach ($name in (@($TaskName) + $LegacyTasks)) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Write-Host "Removed task: $name"
        }
    }
    exit 0
}

# Remove old multi-task setup if present
foreach ($name in $LegacyTasks) {
    if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "Removed legacy task: $name"
    }
}

# Auto-detect pythonw.exe next to python.exe so no console window flashes
if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -ne $pyCmd) {
        $pyDir = Split-Path -Parent $pyCmd.Source
        $pywCandidate = Join-Path $pyDir "pythonw.exe"
        if (Test-Path $pywCandidate) {
            $PythonExe = $pywCandidate
        } else {
            $PythonExe = $pyCmd.Source
        }
    } else {
        $PythonExe = "pythonw.exe"
    }
}

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 4)

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "main.py tick" `
    -WorkingDirectory $ProjectDir

# Trigger 1: every 5 minutes indefinitely (no RepetitionDuration limit)
$RepeatTrigger = New-ScheduledTaskTrigger `
    -Once `
    -At (Get-Date).Date `
    -RepetitionInterval (New-TimeSpan -Minutes 5)

# Trigger 2: run immediately after user logon / PC reboot
$LogonTrigger = New-ScheduledTaskTrigger -AtLogOn

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($RepeatTrigger, $LogonTrigger) `
    -Settings $Settings `
    -Force | Out-Null

Write-Host "Registered: $TaskName"
Write-Host "Executable: $PythonExe"
Write-Host "Arguments:  main.py tick (WorkingDirectory: $ProjectDir)"
Write-Host "Schedule:   Every 5 minutes indefinitely + at logon (logs: $ProjectDir\data\tracker.log)"
Write-Host "Check:      powershell -ExecutionPolicy Bypass -File .\setup_task_scheduler.ps1 -Status"
Write-Host "Remove:     powershell -ExecutionPolicy Bypass -File .\setup_task_scheduler.ps1 -Unregister"
