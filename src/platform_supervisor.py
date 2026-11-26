"""Cross-platform watchdog supervisor for Jarvis Assistant.

Features:
- Auto-starts on OS login / boot
- Keeps CPU/audio/Wi-Fi/BT active during display-off & sleep idle (keep_system_awake_in_background)
- Registers global Alt+A hotkey on Windows/Linux/ChromeOS/macOS to cleanly force-restart assistant
- Respawns assistant automatically on restart exit code (42) or unexpected crash
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
ROOT_DIR = SRC_DIR.parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from power_and_lifecycle import (
    RESTART_EXIT_CODE,
    keep_system_awake_in_background,
    start_desktop_restart_hotkey,
    stop_desktop_restart_hotkey,
)


class AssistantSupervisor:
    def __init__(self, extra_args: list[str] | None = None):
        self.extra_args = list(extra_args or [])
        self.running = True
        self._lock = threading.Lock()
        self._restart_requested = threading.Event()
        self._child: subprocess.Popen | None = None

    def _spawn_child(self) -> subprocess.Popen:
        env = os.environ.copy()
        env["JARVIS_SUPERVISED"] = "1"
        cmd = [sys.executable, str(ROOT_DIR / "interactive_speech_assistant.py"), *self.extra_args]
        kwargs: dict = {"cwd": str(ROOT_DIR), "env": env}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.Popen(cmd, **kwargs)

    def _terminate_child(self) -> None:
        with self._lock:
            proc = self._child
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def request_restart(self) -> None:
        self._restart_requested.set()
        self._terminate_child()

    def stop(self) -> None:
        self.running = False
        self._terminate_child()
        stop_desktop_restart_hotkey()
        keep_system_awake_in_background(False)

    def run(self) -> int:
        keep_system_awake_in_background(True)
        # Ensure supervisor cleanly terminates on signals
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, lambda *_: self.stop())
                except Exception:
                    pass

        # Temporarily clear JARVIS_SUPERVISED for self, since Supervisor owns global Alt+A
        os.environ.pop("JARVIS_SUPERVISED", None)
        start_desktop_restart_hotkey(self.request_restart)

        while self.running:
            self._restart_requested.clear()
            with self._lock:
                self._child = self._spawn_child()
            rc = self._child.wait()
            if not self.running:
                break
            if rc == 0 and not self._restart_requested.is_set():
                # Clean explicit user exit
                break
            time.sleep(0.4 if self._restart_requested.is_set() or rc == RESTART_EXIT_CODE else 1.5)

        stop_desktop_restart_hotkey()
        keep_system_awake_in_background(False)
        return 0


def main() -> int:
    return AssistantSupervisor(extra_args=sys.argv[1:]).run()


if __name__ == "__main__":
    raise SystemExit(main())
