#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
chmod +x JarvisAssistant.app/Contents/MacOS/JarvisAssistant
hdiutil create -volname "JarvisAssistant" -srcfolder "JarvisAssistant.app" -ov -format UDZO "JarvisAssistant.dmg"
echo "Built macOS installer image: $(pwd)/JarvisAssistant.dmg"
