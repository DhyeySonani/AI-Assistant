$ErrorActionPreference = "SilentlyContinue"
Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "JarvisAssistant"
Unregister-ScheduledTask -TaskName "JarvisAssistantAutoStart" -Confirm:$false
Stop-Process -Name "JarvisAssistant" -Force
Write-Host "Removed JarvisAssistant Windows startup entries."
