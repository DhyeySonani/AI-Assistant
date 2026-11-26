# Chromebook / ChromeOS Distribution (`chromeos/`)

- Run `./install_chromeos.sh` inside your Chromebook **Linux Development Environment (Crostini)** terminal.
- Auto-starts on Crostini container boot via `systemd --user` (`Restart=always`) + XDG autostart.
- Uses `systemd-inhibit --what=idle:sleep` to stay active when screen dims/locks.
- Global **`Alt + A`** (inside Linux/XWayland or ChromeOS shelf shortcut bound to `python3 src/platform_supervisor.py`) cleanly restarts the assistant.
