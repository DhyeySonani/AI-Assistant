#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v xcodebuild >/dev/null 2>&1; then
    echo "Error: Xcode / macOS required to compile and sign iOS .ipa packages." >&2
    exit 1
fi
xcodebuild -scheme JarvisAssistantIOS -sdk iphoneos -configuration Release archive -archivePath ./JarvisAssistant.xcarchive
echo "Archive built: ./JarvisAssistant.xcarchive (export signed .ipa via Xcode Organizer or -exportArchive)."
