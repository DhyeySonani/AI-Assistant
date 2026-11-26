#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if command -v gcc >/dev/null 2>&1; then
    gcc -O2 jarvis_launcher.c -o jarvis-assistant -lX11 -pthread
    chmod +x jarvis-assistant
    echo "Built native Linux binary: $(pwd)/jarvis-assistant"
else
    echo "gcc / libx11-dev not found; install build-essential libx11-dev first." >&2
    exit 1
fi
