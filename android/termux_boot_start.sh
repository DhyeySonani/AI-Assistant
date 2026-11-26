#!/data/data/com.termux/files/usr/bin/sh
# Install into ~/.termux/boot/jarvis-assistant.sh for automatic boot/reboot startup & display-off persistence
if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock
fi

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
PROJECT_ROOT="${JARVIS_ROOT:-$SCRIPT_DIR/..}"
if [ ! -f "$PROJECT_ROOT/interactive_speech_assistant.py" ] && [ -f "$HOME/AI_assistant/interactive_speech_assistant.py" ]; then
    PROJECT_ROOT="$HOME/AI_assistant"
fi

if [ "$1" = "--restart" ]; then
    pkill -f "interactive_speech_assistant.py" 2>/dev/null || true
    pkill -f "platform_supervisor.py" 2>/dev/null || true
    sleep 1
fi

cd "$PROJECT_ROOT" || exit 1
nohup python src/platform_supervisor.py --headless --text >/dev/null 2>&1 &
