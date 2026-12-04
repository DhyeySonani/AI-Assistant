#!/usr/bin/env bash
set -euo pipefail
MAC_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$MAC_DIR")"
chmod +x "$MAC_DIR/JarvisAssistant.app/Contents/MacOS/JarvisAssistant"
if [ -x "$ROOT_DIR/dist/JarvisAssistant.app/Contents/MacOS/JarvisAssistant" ]; then
    "$ROOT_DIR/dist/JarvisAssistant.app/Contents/MacOS/JarvisAssistant" --install-autostart || true
else
    python3 "$ROOT_DIR/interactive_speech_assistant.py" --install-autostart
fi
launchctl load -w "$HOME/Library/LaunchAgents/com.jarvis.assistant.plist" || true
echo "Installed macOS LaunchAgent (RunAtLoad + KeepAlive) and caffeinate sleep-resilient runner."
