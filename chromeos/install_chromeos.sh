#!/usr/bin/env bash
set -euo pipefail
CROS_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(dirname "$CROS_DIR")"

mkdir -p "$HOME/.config/autostart" "$HOME/.config/systemd/user"
LAUNCH_EXEC="python3 \"$ROOT_DIR/src/platform_supervisor.py\""
SVC_EXEC="/usr/bin/env python3 \"$ROOT_DIR/src/platform_supervisor.py\" --headless"
WORK_DIR="$ROOT_DIR"
for bin in "$ROOT_DIR/jarvis-assistant" "$ROOT_DIR/dist/jarvis-assistant" "$CROS_DIR/jarvis-assistant"; do
    if [ -x "$bin" ]; then
        LAUNCH_EXEC="\"$bin\""
        SVC_EXEC="\"$bin\" --headless"
        WORK_DIR="$(dirname "$bin")"
        break
    fi
done

cat > "$HOME/.config/autostart/jarvis-chromeos.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Jarvis Assistant (ChromeOS)
Path=$WORK_DIR
Exec=$LAUNCH_EXEC
X-GNOME-Autostart-enabled=true
Terminal=false
EOF

cat > "$HOME/.config/systemd/user/jarvis-assistant.service" <<EOF
[Unit]
Description=Jarvis Assistant (ChromeOS Crostini)
After=default.target network.target

[Service]
Type=simple
WorkingDirectory=$WORK_DIR
ExecStart=$SVC_EXEC
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
EOF

if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload || true
    systemctl --user enable --now jarvis-assistant.service || true
fi
echo "Installed ChromeOS Crostini startup service and Alt+A X11/Wayland restart supervisor."
