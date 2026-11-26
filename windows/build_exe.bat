@echo off
setlocal
cd /d "%~dp0"
set "GCC=C:\msys64\ucrt64\bin\gcc.exe"
if not exist "%GCC%" set "GCC=gcc"
"%GCC%" -O2 -mwindows -municode -static -Wall -Wextra JarvisAssistant.c -o JarvisAssistant.exe -luser32 -lkernel32 -lshell32
if errorlevel 1 (
    echo Build failed! Ensure MSYS2 ucrt64 gcc is installed.
    exit /b 1
)
echo Built JarvisAssistant.exe successfully.
