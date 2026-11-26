# Android Distribution (`android/`)

## 1. Native Android APK Project (`JarvisAssistant.apk`)
- **Boot / Reboot Auto-Start**: `BootReceiver` handles `BOOT_COMPLETED`, `LOCKED_BOOT_COMPLETED`, `QUICKBOOT_POWERON`, and starts `AssistantForegroundService` (`START_STICKY`).
- **Runs While Display Is OFF**: `AssistantForegroundService` runs as a `microphone|dataSync` foreground service holding `PARTIAL_WAKE_LOCK` and `WIFI_MODE_FULL_LOW_LATENCY`, with battery-optimization exemption prompt on launch.
- **Long-Press Power Button Restart**: Implements Android's official Digital Assistant pipeline (`JarvisVoiceInteractionService`, `ACTION_ASSIST`, `VOICE_COMMAND`).
  1. Build APK on a machine with **Android SDK Platform 34 + JDK 17** using `build_apk.ps1` / `./build_apk.sh` (outputs `android/JarvisAssistant.apk`). *(Note: Android SDK & JDK were not installed on the current Windows host, so the buildable Kotlin project and build scripts are included.)*
  2. Install APK (`adb install android/JarvisAssistant.apk`).
  3. On Android phone: **Settings -> Apps -> Default apps -> Digital assistant app -> Jarvis Assistant**, and **Settings -> System -> Gestures -> Press & hold power button -> Digital assistant**. Long-pressing Power now triggers `JarvisVoiceInteractionSessionService` to restart/open the assistant.

## 2. Direct Python Engine on Android (Termux + Termux:Boot)
- Copy `termux_boot_start.sh` to `~/.termux/boot/jarvis-assistant.sh` (`chmod +x`).
- Holds `termux-wake-lock` automatically on boot so background audio, Web UI (`:8000`), and Wi-Fi transfers keep running with the display OFF.
