#!/usr/bin/env bash
set -euo pipefail
LINUX_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$LINUX_DIR")"

mkdir -p "$HOME/.config/autostart" "$HOME/.config/systemd/user"
if [ -f "$LINUX_DIR/build_linux.sh" ] && command -v gcc >/dev/null 2>&1; then
    bash "$LINUX_DIR/build_linux.sh" || true
fi

LAUNCH_CMD="python3 \"$ROOT_DIR/src/platform_supervisor.py\""
SVC_CMD="/usr/bin/env python3 \"$ROOT_DIR/src/platform_supervisor.py\""
WORK_DIR="$ROOT_DIR"
for bin in "$ROOT_DIR/jarvis-assistant" "$ROOT_DIR/dist/jarvis-assistant" "$LINUX_DIR/jarvis-assistant"; do
    if [ -x "$bin" ]; then
        LAUNCH_CMD="\"$bin\""
        SVC_CMD="\"$bin\" --headless"
        WORK_DIR="$(dirname "$bin")"
        break
    fi
done

cat > "$HOME/.config/autostart/jarvis-assistant.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Jarvis Assistant
Path=$WORK_DIR
Exec=$LAUNCH_CMD
X-GNOME-Autostart-enabled=true
Terminal=false
EOF

cat > "$HOME/.config/systemd/user/jarvis-assistant.service" <<EOF
[Unit]
Description=Jarvis Assistant Supervisor
After=graphical-session.target network.target

[Service]
Type=simple
WorkingDirectory=$WORK_DIR
ExecStart=$SVC_CMD
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
EOF

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload || true
    systemctl --user enable --now jarvis-assistant.service || true
fi
echo "Linux autostart, systemd --user daemon, and Alt+A supervisor installed."
