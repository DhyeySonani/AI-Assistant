"""
Memory Watchdog — Cross-Platform Background Thread for System RAM Monitoring.
When usage exceeds the configured threshold it silently kills low-priority processes
(browser renderers, non-essential background processes) so the assistant keeps
running smoothly without disk-swap thrashing or system freezes.

Cross-platform support:
  - Windows (taskkill, GlobalMemoryStatusEx, psutil)
  - Linux & Android (kill/os.kill, /proc/meminfo, ps, psutil)
  - macOS (kill/os.kill, sysctl, vm_stat, psutil)

SILENT OPERATION:
  As requested, background task terminations are executed completely silently
  without disturbing or speaking to the user. All actions are logged to debug/info logs.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# --- Configuration -----------------------------------------------------------
MEMORY_HIGH_WATERMARK = 90.0   # % RAM — start killing low-priority processes
MEMORY_LOW_WATERMARK  = 80.0   # % RAM — stop killing once back below this
POLL_INTERVAL_SECONDS = 10     # check every N seconds
KILL_COOLDOWN_SECONDS = 5      # wait between kills

# Process names (lowercase substrings) considered safe to terminate across OSs.
# Ordered from most-to-least dispensable.
KILLABLE_PROCESS_NAMES: list[str] = [
    # Browser render processes (biggest RAM consumers on Windows/Linux/macOS)
    "chrome",
    "msedge",
    "firefox",
    "brave",
    "opera",
    "vivaldi",
    "chromium",
    "webcontent",
    "safari",
    # Heavy productivity apps (not system-critical)
    "slack",
    "teams",
    "discord",
    "zoom",
    "spotify",
    "skype",
    "notion",
    # Indexing / telemetry background processes
    "searchindexer",
    "wsappx",
    "msdtc",
    "smartscreen",
    "gamingservices",
    "gamingservicesnet",
    "tracker-miner",
    "baloo_file",
    "mds",
    "mdworker",
    # Update / store agents
    "wuauclt",
    "musnotification",
    "windowspackagemanagerserver",
    "winstore.app",
    "packagekitd",
    # GPU overlay / helpers that are non-critical
    "nvdisplay.container",
    "nvcontainer",
    "amdow",
    # Developer tools & heavy background helpers when idle
    "node",
    "npm",
    "gulp",
    "vsls-agent",
    "jdtls",
    "pylsp",
    # Mail / calendar clients
    "hxoutlook",
    "hxaccounts",
    "thunderbird",
]

# Process names that must NEVER be killed regardless of memory pressure.
PROTECTED_PROCESS_NAMES: set[str] = {
    # Windows core
    "system",
    "smss",
    "wininit",
    "winlogon",
    "csrss",
    "services",
    "lsass",
    "svchost",
    "dwm",
    "audiodg",
    "conhost",
    "explorer",
    # Linux & Android core
    "systemd",
    "init",
    "kthreadd",
    "systemd-journald",
    "systemd-udevd",
    "dbus-daemon",
    "gnome-shell",
    "xorg",
    "wayland",
    "pipewire",
    "pulseaudio",
    "zygote",
    "zygote64",
    "surfaceflinger",
    "system_server",
    "audioserver",
    "servicemanager",
    # macOS core
    "launchd",
    "kernel_task",
    "windowserver",
    "finder",
    "dock",
    "coreaudiod",
    # Assistant processes & essential development tools
    "python",
    "pythonw",
    "python3",
    "piper",
    "pyside6",
    "sh",
    "bash",
    "zsh",
    "sshd",
    "adb",
}
# -----------------------------------------------------------------------------


def _get_memory_percent() -> float:
    """Return current RAM usage as a percentage (0–100) across any platform."""
    # 1. Primary: psutil (works on Windows, Linux, macOS, Android/Termux)
    try:
        import psutil  # type: ignore
        return float(psutil.virtual_memory().percent)
    except Exception:
        pass

    # 2. Windows Fallback via Win32 ctypes
    if sys.platform == "win32":
        try:
            return _win32_memory_percent()
        except Exception:
            pass

    # 3. Linux & Android Fallback via /proc/meminfo
    if sys.platform.startswith("linux") or os.path.exists("/proc/meminfo"):
        try:
            mem_total = 0.0
            mem_avail = 0.0
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        key = parts[0].strip()
                        val = float(parts[1].replace("kB", "").strip())
                        if key == "MemTotal":
                            mem_total = val
                        elif key in ["MemAvailable", "MemFree"]:
                            if mem_avail == 0.0:
                                mem_avail = val
            if mem_total > 0:
                used = mem_total - mem_avail
                return (used / mem_total) * 100.0
        except Exception:
            pass

    # 4. macOS Fallback via sysctl & vm_stat
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=2).stdout.strip()
            total_bytes = float(out) if out else 0.0
            vm_out = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=2).stdout
            page_size = 4096
            free_pages = 0
            for line in vm_out.splitlines():
                if "Pages free:" in line or "Pages speculative:" in line:
                    val = re.sub(r"[^\d]", "", line)
                    if val:
                        free_pages += int(val)
            free_bytes = free_pages * page_size
            if total_bytes > 0:
                return ((total_bytes - free_bytes) / total_bytes) * 100.0
        except Exception:
            pass

    return 0.0


def _win32_memory_percent() -> float:
    """Read Windows MEMORYSTATUSEX without psutil."""
    import ctypes
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength",                ctypes.c_ulong),
            ("dwMemoryLoad",            ctypes.c_ulong),
            ("ullTotalPhys",            ctypes.c_ulonglong),
            ("ullAvailPhys",            ctypes.c_ulonglong),
            ("ullTotalPageFile",        ctypes.c_ulonglong),
            ("ullAvailPageFile",        ctypes.c_ulonglong),
            ("ullTotalVirtual",         ctypes.c_ulonglong),
            ("ullAvailVirtual",         ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
    return float(stat.dwMemoryLoad)


def _list_candidate_processes() -> list[tuple[int, str, float]]:
    """
    Return (pid, name, memory_mb) for processes that are safe to terminate,
    sorted by memory usage descending (biggest first).
    Cross-platform across Windows, Linux, Android, and macOS.
    """
    own_pid = os.getpid()
    candidates: list[tuple[int, str, float]] = []

    # 1. Primary: psutil
    try:
        import psutil  # type: ignore
        for proc in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                pid  = proc.info["pid"]
                name = (proc.info["name"] or "").lower()
                mem  = (proc.info["memory_info"].rss / 1_048_576) if proc.info.get("memory_info") else 0.0
                if pid == own_pid:
                    continue
                if any(p in name for p in PROTECTED_PROCESS_NAMES):
                    continue
                if any(k in name for k in KILLABLE_PROCESS_NAMES):
                    candidates.append((pid, name, mem))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        candidates.sort(key=lambda x: x[2], reverse=True)
        return candidates
    except ImportError:
        pass

    # 2. Windows Fallback: tasklist
    if sys.platform == "win32":
        candidates = _win32_list_candidates(own_pid)
    else:
        # 3. Linux / macOS / Android Fallback: ps -eo pid,rss,comm
        candidates = _posix_list_candidates(own_pid)

    candidates.sort(key=lambda x: x[2], reverse=True)
    return candidates


def _win32_list_candidates(own_pid: int) -> list[tuple[int, str, float]]:
    """Enumerate processes via Windows tasklist when psutil is unavailable."""
    try:
        out = subprocess.run(
            ["tasklist", "/fo", "csv", "/nh"],
            capture_output=True, text=True, timeout=5
        ).stdout
        candidates: list[tuple[int, str, float]] = []
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) < 5:
                continue
            name = parts[0].lower()
            try:
                pid = int(parts[1])
            except ValueError:
                continue
            mem_str = parts[4].replace(",", "").replace("\xa0", "").replace(" K", "").strip()
            try:
                mem_mb = int(mem_str) / 1024.0
            except ValueError:
                mem_mb = 0.0
            if pid == own_pid:
                continue
            if any(p in name for p in PROTECTED_PROCESS_NAMES):
                continue
            if any(k in name for k in KILLABLE_PROCESS_NAMES):
                candidates.append((pid, name, mem_mb))
        return candidates
    except Exception:
        return []


def _posix_list_candidates(own_pid: int) -> list[tuple[int, str, float]]:
    """Enumerate processes on Linux, Android, and macOS using ps."""
    candidates: list[tuple[int, str, float]] = []
    try:
        out = subprocess.run(
            ["ps", "-eo", "pid,rss,comm"],
            capture_output=True, text=True, timeout=5
        ).stdout
        for line in out.splitlines()[1:]:
            parts = line.strip().split(None, 2)
            if len(parts) < 3:
                continue
            try:
                pid = int(parts[0])
                rss_kb = float(parts[1])
                name = parts[2].lower()
            except ValueError:
                continue
            if pid == own_pid:
                continue
            if any(p in name for p in PROTECTED_PROCESS_NAMES):
                continue
            if any(k in name for k in KILLABLE_PROCESS_NAMES):
                candidates.append((pid, name, rss_kb / 1024.0))
    except Exception:
        pass
    return candidates


def _kill_process(pid: int, name: str) -> bool:
    """Attempt to terminate a process by PID across any OS. Returns True on success."""
    # 1. psutil
    try:
        import psutil  # type: ignore
        p = psutil.Process(pid)
        p.terminate()
        try:
            p.wait(timeout=2)
            return True
        except Exception:
            p.kill()
            return True
    except ImportError:
        pass
    except Exception:
        pass

    # 2. Windows Fallback: taskkill
    if sys.platform == "win32":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=5)
            return True
        except Exception:
            return False

    # 3. Linux / macOS / Android Fallback: signal / kill -9
    try:
        os.kill(pid, signal.SIGKILL)
        return True
    except Exception:
        try:
            subprocess.run(["kill", "-9", str(pid)], capture_output=True, timeout=3)
            return True
        except Exception:
            return False


class MemoryWatchdog(threading.Thread):
    """
    Daemon thread that silently monitors system RAM usage and relieves memory
    pressure by terminating low-priority background processes.
    SILENT OPERATION: Does not speak or alert the user when terminating tasks.
    """

    def __init__(
        self,
        high_watermark: float = MEMORY_HIGH_WATERMARK,
        low_watermark: float = MEMORY_LOW_WATERMARK,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        notify_callback: Optional[callable] = None,
    ) -> None:
        super().__init__(daemon=True, name="MemoryWatchdog")
        self.high_watermark = high_watermark
        self.low_watermark  = low_watermark
        self.poll_interval  = poll_interval
        # Note: notify_callback is retained for interface compatibility,
        # but per user instructions background terminations operate silently without alerting user.
        self.notify_callback = notify_callback
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        relieving = False
        while not self._stop_event.is_set():
            try:
                mem_pct = _get_memory_percent()

                if mem_pct >= self.high_watermark and not relieving:
                    relieving = True
                    self._relieve_pressure(mem_pct)

                elif relieving and mem_pct < self.low_watermark:
                    relieving = False

                elif relieving:
                    # Still above low watermark — keep killing
                    self._relieve_pressure(mem_pct)

            except Exception as exc:
                logger.debug("[MemoryWatchdog] Error during check: %s", exc)

            self._stop_event.wait(self.poll_interval)

    def _relieve_pressure(self, current_pct: float) -> None:
        """Kill candidate processes silently to bring memory below high watermark."""
        candidates = _list_candidate_processes()
        if not candidates:
            return

        killed_names: list[str] = []
        for pid, name, mem_mb in candidates:
            mem_now = _get_memory_percent()
            if mem_now < self.high_watermark:
                break  # already recovered
            if _kill_process(pid, name):
                killed_names.append(f"{name} ({mem_mb:.0f} MB)")
                time.sleep(KILL_COOLDOWN_SECONDS)

        if killed_names:
            # Silent logging: do NOT speak or disturb user with voice/popups
            logger.info("[MemoryWatchdog] Silently relieved memory pressure. Terminated: %s", ", ".join(killed_names))
            try:
                from database import log_to_db
                log_to_db(
                    input_text="system_memory_watchdog",
                    detected_lang="en",
                    confidence=1.0,
                    intent="memory_management",
                    output_text=f"Silently terminated: {', '.join(killed_names)}",
                    status="success"
                )
            except Exception:
                pass


# Global watchdog instance
_watchdog: Optional[MemoryWatchdog] = None


def start_memory_watchdog(notify_callback: Optional[callable] = None) -> MemoryWatchdog:
    """Start (or return existing) global memory watchdog thread (silent operation)."""
    global _watchdog
    if _watchdog is None or not _watchdog.is_alive():
        _watchdog = MemoryWatchdog(notify_callback=None)
        _watchdog.start()
    return _watchdog


def stop_memory_watchdog() -> None:
    global _watchdog
    if _watchdog and _watchdog.is_alive():
        _watchdog.stop()
        _watchdog = None
