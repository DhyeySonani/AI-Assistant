$ErrorActionPreference = "Stop"
$AndroidDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AndroidDir

$GradleCmd = Get-Command gradle -ErrorAction SilentlyContinue
if (-not $GradleCmd -and (Test-Path ".\gradlew.bat")) {
    $GradleBin = ".\gradlew.bat"
} elseif ($GradleCmd) {
    $GradleBin = $GradleCmd.Source
} else {
    throw "Gradle and Android SDK build-tools were not found on this PC. Install Android Studio / JDK 17 + Android SDK Platform 34, then re-run build_apk.ps1."
}

& $GradleBin assembleDebug
$Apk = Get-ChildItem -Path ".\app\build\outputs\apk\debug\*.apk" | Select-Object -First 1
if (-not $Apk) {
    throw "APK build did not produce an output file."
}
Copy-Item $Apk.FullName (Join-Path $AndroidDir "JarvisAssistant.apk") -Force
Write-Host "Built APK cleanly: $(Join-Path $AndroidDir 'JarvisAssistant.apk')"
