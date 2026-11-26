#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [ -x "./gradlew" ]; then
    ./gradlew assembleDebug
elif command -v gradle >/dev/null 2>&1; then
    gradle assembleDebug
else
    echo "Error: Gradle/Android SDK not found. Install Android Studio or Android Command Line Tools + JDK 17." >&2
    exit 1
fi
cp -f app/build/outputs/apk/debug/*.apk ./JarvisAssistant.apk
echo "Built APK: $(pwd)/JarvisAssistant.apk"
