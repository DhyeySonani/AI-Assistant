#!/usr/bin/env bash
set -euo pipefail
MAC_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$MAC_DIR")"
cd "$MAC_DIR"

if [ -d "$ROOT_DIR/dist/JarvisAssistant.app" ]; then
    hdiutil create -volname "JarvisAssistant" -srcfolder "$ROOT_DIR/dist/JarvisAssistant.app" -ov -format UDZO "JarvisAssistant.dmg"
else
    chmod +x JarvisAssistant.app/Contents/MacOS/JarvisAssistant
    hdiutil create -volname "JarvisAssistant" -srcfolder "JarvisAssistant.app" -ov -format UDZO "JarvisAssistant.dmg"
fi
echo "Built macOS standalone installer image: $(pwd)/JarvisAssistant.dmg"
