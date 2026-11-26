@echo off
setlocal
cd /d "%~dp0.."
echo Installing PyInstaller if missing...
python -m pip install --quiet pyinstaller
python -m PyInstaller --noconfirm packaging\JarvisAssistant.spec
if errorlevel 1 exit /b 1
call windows\build_exe.bat
if errorlevel 1 exit /b 1
echo Copying JarvisAssistant.exe launcher alongside standalone PyInstaller bundle...
copy /Y windows\JarvisAssistant.exe dist\JarvisAssistantEngine\JarvisAssistant.exe >nul
echo Standalone Windows package ready in: dist\JarvisAssistantEngine\JarvisAssistant.exe
