param(
    [switch]$LaunchNow
)
$ErrorActionPreference = "Stop"
$WinDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RootDir = Split-Path -Parent $WinDir
$ExePath = Join-Path $WinDir "JarvisAssistant.exe"

if (-not (Test-Path $ExePath)) {
    throw "Missing $ExePath. Run build_exe.bat first."
}

# 0. Remove Mark-of-the-Web (Zone.Identifier) so Windows does not show Security Warning on startup
Get-ChildItem -Path $WinDir -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue
$DistDir = Join-Path $RootDir "dist"
if (Test-Path $DistDir) {
    Get-ChildItem -Path $DistDir -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue
}

# 1. Register Run key so assistant starts immediately at login / start / restart
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
New-Item -Path $RunKey -Force | Out-Null
Set-ItemProperty -Path $RunKey -Name "JarvisAssistant" -Value "`"$ExePath`""

# 2. Register Scheduled Task for logon + wake/unlock resiliency without Admin prompt
$Action = New-ScheduledTaskAction -Execute $ExePath -WorkingDirectory $RootDir
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "JarvisAssistantAutoStart" -Action $Action -Trigger $TriggerLogon -Settings $Settings -Force | Out-Null

Write-Host "Installed Windows Startup & Sleep-Resilient Supervisor: $ExePath"
Write-Host "Global Restart Hotkey: Alt + A"

if ($LaunchNow) {
    Start-Process -FilePath $ExePath -WorkingDirectory $RootDir
}
