# iOS / iPadOS Distribution (`ios/`)

## Capabilities & Honest Apple Sandbox Boundaries
- **Bundled Native Swift Shell**: Unlike Windows/macOS/Linux (PyInstaller) and Android (Chaquopy), Apple iOS prohibits embedded third-party PyInstaller executables and dynamic JIT frameworks inside `.ipa` bundles.
- **Display-Off Execution**: Configured with `UIBackgroundModes` (`audio`, `processing`, `fetch`, `bluetooth-central`) and `AVAudioSession` (`.playAndRecord` + `.allowBluetooth` + `.mixWithOthers`) so active Web UI / audio sessions remain live when the screen locks.
- **Restart Trigger (`RestartAssistantIntent` & `jarvis://restart`)**: Map **Siri**, **Action Button**, or **Back Tap** -> *Restart Jarvis Assistant* (Apple reserves long-press Side/Power hardware button strictly for Siri/Power Off).
- **Building `.xcarchive` / `.ipa`**: Built automatically via macOS Xcode (`./build_ipa.sh` or `.github/workflows/build.yml`).
