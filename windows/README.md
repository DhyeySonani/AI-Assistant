# Windows Distribution (`windows/`)

- **`JarvisAssistant.exe`**: Native Win32 launcher & supervisor.
  - Auto-starts `interactive_speech_assistant.py` without spawning extra console windows.
  - Global **`Alt + A`** hotkey restarts the assistant anytime from any app.
  - Calls `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)` and listens to `WM_POWERBROADCAST` so background voice/file servers stay alive during display-off & Modern Standby sleep.
- **`install_windows.bat` / `install_windows_startup.ps1`**: Registers login/restart autostart (`HKCU\...\Run` + battery-tolerant Scheduled Task) and launches `JarvisAssistant.exe`.
- **`uninstall_windows_startup.ps1`**: Removes startup hooks and stops the supervisor.
- **`build_exe.bat`**: Rebuilds `JarvisAssistant.exe` cleanly via MinGW-w64 `gcc`.
