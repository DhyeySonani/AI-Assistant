# iOS / iPadOS Distribution (`ios/`)

## Capabilities & Honest Apple Sandbox Boundaries
- **Display-Off Execution**: Configured with `UIBackgroundModes` (`audio`, `processing`, `fetch`, `bluetooth-central`) and `AVAudioSession` (`.playAndRecord` + `.allowBluetooth` + `.mixWithOthers`) so active audio/Web UI tasks keep running when the iPhone/iPad screen locks.
- **Restart Trigger (`RestartAssistantIntent` & `jarvis://restart`)**:
  - **OS Sandbox Limit**: Apple reserves hardware long-press Side/Power button strictly for Siri and Slide-to-Power-Off (cannot be overridden by App Store or Python scripts).
  - **Sanctioned iOS Restart Path**: Invoke **"Hey Siri, Restart Jarvis Assistant"** (via `RestartAssistantIntent`), map iPhone **Action Button / Back Tap** -> Shortcuts -> *Restart Jarvis Assistant* (or open `jarvis://restart`), or launch Python in **a-Shell / Pyto** with `python interactive_speech_assistant.py --headless --text`.
- **Cold Boot Auto-Start**: Supported via **Shortcuts Personal Automation** (*When iPhone connects to Charger / App opens* or Apple Supervised MDM Single-App Mode).
- **Building `.ipa`**: Requires a Mac with Xcode (`./build_ipa.sh`). *(Note: Xcode is not available on Windows hosts.)*
