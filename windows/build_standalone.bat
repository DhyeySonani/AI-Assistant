@echo off
setlocal
cd /d "%~dp0.."
echo Installing PyInstaller if missing...
python -m pip install --quiet pyinstaller
set JARVIS_ONEFILE=1
python -m PyInstaller --noconfirm packaging\JarvisAssistant.spec
if errorlevel 1 exit /b 1
echo Standalone Windows executable ready: dist\JarvisAssistant.exe (no Python required)
