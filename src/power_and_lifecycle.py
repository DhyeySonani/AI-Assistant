"""Cross-platform sleep/display-off keep-awake, global Alt+A restart hotkey, and boot autostart registration."""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from config import ROOT
from platform_utils import get_os_profile, is_termux

RESTART_EXIT_CODE = 42
_SLEEP_INHIBIT_PROC: Optional[subprocess.Popen] = None
_HOTKEY_THREAD: Optional[threading.Thread] = None
_HOTKEY_STOP = threading.Event()
_WIN_HOTKEY_THREAD_ID: Optional[int] = None


def keep_system_awake_in_background(enable: bool = True) -> bool:
    """Keep background AI, socket servers, and transfers alive during display-off / idle sleep."""
    global _SLEEP_INHIBIT_PROC
    prof = get_os_profile()

    if prof == "windows":
        try:
            import ctypes
            ES_CONTINUOUS = 0x80000000
            ES_SYSTEM_REQUIRED = 0x00000001
            ES_AWAYMODE_REQUIRED = 0x00000040
            k32 = ctypes.windll.kernel32
            if not enable:
                k32.SetThreadExecutionState(ES_CONTINUOUS)
                return True
            # Keep system & background audio/network active even if user locks/turns off display or triggers away sleep
            res = k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED)
            if not res:
                res = k32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            return bool(res)
        except Exception:
            return False

    if not enable:
        if _SLEEP_INHIBIT_PROC is not None:
            try:
                _SLEEP_INHIBIT_PROC.terminate()
            except Exception:
                pass
            _SLEEP_INHIBIT_PROC = None
        if prof == "android" and is_termux() and shutil.which("termux-wake-unlock"):
            try:
                subprocess.run(["termux-wake-unlock"], capture_output=True, timeout=2)
            except Exception:
                pass
        return True

    if prof == "macos":
        if _SLEEP_INHIBIT_PROC is None or _SLEEP_INHIBIT_PROC.poll() is not None:
            if shutil.which("caffeinate"):
                try:
                    # -i prevents idle system sleep while still allowing display to turn off
                    _SLEEP_INHIBIT_PROC = subprocess.Popen(
                        ["caffeinate", "-i", "-s", "-w", str(os.getpid())],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    atexit.register(lambda: keep_system_awake_in_background(False))
                    return True
                except Exception:
                    return False
        return True

    if prof in ("linux", "chromeos"):
        if _SLEEP_INHIBIT_PROC is None or _SLEEP_INHIBIT_PROC.poll() is not None:
            if shutil.which("systemd-inhibit"):
                try:
                    _SLEEP_INHIBIT_PROC = subprocess.Popen(
                        [
                            "systemd-inhibit",
                            "--what=idle:sleep:handle-lid-switch",
                            "--who=JarvisAssistant",
                            "--why=Keep voice and file transfer servers active",
                            "--mode=block",
                            "sleep",
                            "infinity",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    atexit.register(lambda: keep_system_awake_in_background(False))
                    return True
                except Exception:
                    pass
        return False

    if prof == "android":
        if is_termux() and shutil.which("termux-wake-lock"):
            try:
                subprocess.run(["termux-wake-lock"], capture_output=True, timeout=2)
                atexit.register(lambda: keep_system_awake_in_background(False))
                return True
            except Exception:
                pass
        return False

    return False


def stop_desktop_restart_hotkey() -> None:
    """Stop active background Alt+A global hotkey listener cleanly."""
    global _HOTKEY_THREAD, _WIN_HOTKEY_THREAD_ID
    _HOTKEY_STOP.set()
    if sys.platform == "win32" and _WIN_HOTKEY_THREAD_ID is not None:
        try:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(_WIN_HOTKEY_THREAD_ID, 0x0012, 0, 0)  # WM_QUIT
        except Exception:
            pass
    _WIN_HOTKEY_THREAD_ID = None
    _HOTKEY_THREAD = None


def start_desktop_restart_hotkey(on_restart: Callable[[], None]) -> bool:
    """Register global Alt+A hotkey to restart assistant on Windows, Linux, ChromeOS, and macOS."""
    global _HOTKEY_THREAD
    # If native/python supervisor owns the global Alt+A hotkey, skip duplicate OS registration
    if os.environ.get("JARVIS_SUPERVISED") == "1":
        return False
    if _HOTKEY_THREAD is not None and _HOTKEY_THREAD.is_alive():
        return True

    prof = get_os_profile()
    if prof not in ("windows", "linux", "chromeos", "macos"):
        return False

    _HOTKEY_STOP.clear()
    ready = threading.Event()
    status = {"ok": False}

    def _win32_loop():
        global _WIN_HOTKEY_THREAD_ID
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            _WIN_HOTKEY_THREAD_ID = int(k32.GetCurrentThreadId())

            MOD_ALT = 0x0001
            MOD_NOREPEAT = 0x4000
            VK_A = 0x41
            HOTKEY_ID = 0x4A41
            WM_HOTKEY = 0x0312

            ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, MOD_ALT | MOD_NOREPEAT, VK_A))
            if not ok:
                # Fallback without MOD_NOREPEAT on older builds
                ok = bool(user32.RegisterHotKey(None, HOTKEY_ID, MOD_ALT, VK_A))
            status["ok"] = ok
            ready.set()
            if not ok:
                return

            msg = wintypes.MSG()
            try:
                while not _HOTKEY_STOP.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                    if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                        threading.Thread(target=on_restart, daemon=True).start()
                    user32.TranslateMessage(ctypes.byref(msg))
                    user32.DispatchMessageW(ctypes.byref(msg))
            finally:
                user32.UnregisterHotKey(None, HOTKEY_ID)
        except Exception:
            ready.set()

    def _x11_loop():
        try:
            import ctypes
            libx11 = None
            for cand in ("libX11.so.6", "libX11.so"):
                try:
                    libx11 = ctypes.CDLL(cand)
                    break
                except OSError:
                    continue
            if libx11 is None:
                ready.set()
                return

            display = os.environ.get("DISPLAY")
            dpy = libx11.XOpenDisplay(display.encode() if display else None)
            if not dpy:
                ready.set()
                return

            libx11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            libx11.XDefaultRootWindow.restype = ctypes.c_ulong
            root_win = libx11.XDefaultRootWindow(dpy)
            keycode = libx11.XKeysymToKeycode(dpy, 0x0061)  # XK_a
            Mod1Mask = 1 << 3  # Alt
            for extra in (0, 1 << 1, 1 << 4, (1 << 1) | (1 << 4)):  # plain, CapsLock, NumLock, both
                libx11.XGrabKey(dpy, keycode, Mod1Mask | extra, root_win, True, 1, 1)
            libx11.XSync(dpy, False)
            status["ok"] = True
            ready.set()

            buf = (ctypes.c_byte * 256)()
            while not _HOTKEY_STOP.is_set():
                if libx11.XPending(dpy) > 0:
                    libx11.XNextEvent(dpy, ctypes.byref(buf))
                    ev_type = int.from_bytes(bytes(buf[:4]), sys.byteorder, signed=True)
                    if ev_type == 2:  # KeyPress
                        threading.Thread(target=on_restart, daemon=True).start()
                else:
                    time.sleep(0.08)
            libx11.XCloseDisplay(dpy)
        except Exception:
            ready.set()

    def _macos_loop():
        try:
            from pynput import keyboard  # type: ignore
            status["ok"] = True
            ready.set()
            with keyboard.GlobalHotKeys({"<alt>+a": on_restart}) as listener:
                while not _HOTKEY_STOP.is_set():
                    time.sleep(0.2)
                listener.stop()
        except Exception:
            ready.set()

    target = _win32_loop if prof == "windows" else (_macos_loop if prof == "macos" else _x11_loop)
    t = threading.Thread(target=target, daemon=True, name="JarvisRestartHotkeyThread")
    _HOTKEY_THREAD = t
    t.start()
    ready.wait(timeout=1.0)
    return status["ok"]


def trigger_clean_restart(assistant=None) -> None:
    """Shut down servers/locks cleanly and re-launch assistant process (or signal supervisor via exit 42)."""
    try:
        if assistant is not None:
            assistant.shutdown_flag = True
    except Exception:
        pass
    try:
        stop_desktop_restart_hotkey()
    except Exception:
        pass
    try:
        from file_transfer import stop_file_server
        from file_transfer.discovery import stop_discovery_service
        stop_file_server()
        stop_discovery_service()
    except Exception:
        pass
    try:
        from memory_watchdog import stop_memory_watchdog
        stop_memory_watchdog()
    except Exception:
        pass
    try:
        from process_tree import kill_all_child_processes
        kill_all_child_processes()
    except Exception:
        pass

    if os.environ.get("JARVIS_SUPERVISED") == "1":
        os._exit(RESTART_EXIT_CODE)
        return

    # Standalone self-respawn when not wrapped by supervisor
    try:
        args = [a for a in sys.argv[1:] if a != "--restart"]
        if getattr(sys, "frozen", False):
            subprocess.Popen([sys.executable, *args], cwd=str(Path(sys.executable).resolve().parent))
        else:
            entry = str(ROOT / "interactive_speech_assistant.py")
            subprocess.Popen([sys.executable, entry, *args], cwd=str(ROOT))
    except Exception:
        pass
    os._exit(0)
    return


def _unblock_windows_binaries(folder: Path) -> None:
    """Remove Zone.Identifier Mark-of-the-Web ADS so Windows does not prompt on every startup."""
    if sys.platform != "win32" or not folder.exists():
        return
    try:
        for p in folder.rglob("*"):
            if p.is_file() and p.suffix.lower() in {".exe", ".dll", ".pyd", ".ps1", ".bat"}:
                ads = f"{p}:Zone.Identifier"
                try:
                    if os.path.exists(ads):
                        os.remove(ads)
                except Exception:
                    pass
    except Exception:
        pass


def install_autostart(project_root: Optional[Path] = None) -> tuple[bool, str]:
    """Install boot/login auto-start entry for the current OS."""
    root = Path(project_root or ROOT).resolve()
    prof = get_os_profile()

    if prof == "windows":
        try:
            import winreg
            exe_candidates = [
                root / "windows" / "JarvisAssistant.exe",
                Path(sys.executable).parent / "JarvisAssistant.exe",
                Path(sys.executable).parent.parent / "JarvisAssistant.exe",
            ]
            exe = next((c for c in exe_candidates if c.exists()), None)
            if exe is not None:
                _unblock_windows_binaries(exe.parent)
                cmd = f'"{exe}"'
            elif getattr(sys, "frozen", False):
                _unblock_windows_binaries(Path(sys.executable).parent)
                cmd = f'"{sys.executable}"'
            else:
                pyw = Path(sys.executable).with_name("pythonw.exe")
                py_bin = str(pyw if pyw.exists() else sys.executable)
                sup = root / "src" / "platform_supervisor.py"
                cmd = f'"{py_bin}" "{sup}"'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "JarvisAssistant", 0, winreg.REG_SZ, cmd)
            return True, f"Registered HKCU Startup Run key: {cmd}"
        except Exception as e:
            return False, f"Windows Startup registration failed: {e}"

    if prof in ("linux", "chromeos"):
        try:
            autostart_dir = Path.home() / ".config" / "autostart"
            autostart_dir.mkdir(parents=True, exist_ok=True)
            is_frozen = getattr(sys, "frozen", False)
            standalone_bin = next(
                (c for c in (
                    Path(sys.executable) if is_frozen else None,
                    root / "jarvis-assistant",
                    root / "dist" / "jarvis-assistant",
                ) if c is not None and c.exists() and c.is_file()),
                None,
            )
            sup = root / "src" / "platform_supervisor.py"
            exec_cmd = f'"{standalone_bin}"' if (is_frozen or standalone_bin) else f'"{sys.executable}" "{sup}"'
            svc_exec = f'"{standalone_bin}" --headless' if (is_frozen or standalone_bin) else f'"{sys.executable}" "{sup}" --headless'
            work_dir = standalone_bin.parent if (is_frozen and standalone_bin) else root

            desktop_path = autostart_dir / "jarvis-assistant.desktop"
            desktop_path.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=Jarvis Assistant\n"
                f"Exec={exec_cmd}\n"
                f"Path={work_dir}\n"
                "X-GNOME-Autostart-enabled=true\n"
                "Terminal=false\n",
                encoding="utf-8",
            )
            svc_dir = Path.home() / ".config" / "systemd" / "user"
            svc_dir.mkdir(parents=True, exist_ok=True)
            svc_path = svc_dir / "jarvis-assistant.service"
            svc_path.write_text(
                "[Unit]\nDescription=Jarvis Cross-Platform Voice & File Assistant\nAfter=graphical-session.target network.target\n\n"
                "[Service]\nType=simple\n"
                f"WorkingDirectory={work_dir}\n"
                f"ExecStart={svc_exec}\n"
                "Restart=always\nRestartSec=2\n\n"
                "[Install]\nWantedBy=default.target\n",
                encoding="utf-8",
            )
            return True, f"Installed XDG autostart ({desktop_path}) and systemd user unit ({svc_path})"
        except Exception as e:
            return False, f"{prof} autostart install failed: {e}"

    if prof == "macos":
        try:
            la_dir = Path.home() / "Library" / "LaunchAgents"
            la_dir.mkdir(parents=True, exist_ok=True)
            plist_path = la_dir / "com.jarvis.assistant.plist"
            is_frozen = getattr(sys, "frozen", False)
            sup = root / "src" / "platform_supervisor.py"
            prog_args = (
                f"    <string>{sys.executable}</string>\n"
                if is_frozen
                else f"    <string>{sys.executable}</string>\n    <string>{sup}</string>\n"
            )
            work_dir = Path(sys.executable).resolve().parent if is_frozen else root
            plist_path.write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0">\n<dict>\n'
                "  <key>Label</key><string>com.jarvis.assistant</string>\n"
                "  <key>ProgramArguments</key>\n  <array>\n"
                f"{prog_args}"
                "  </array>\n"
                f"  <key>WorkingDirectory</key><string>{work_dir}</string>\n"
                "  <key>RunAtLoad</key><true/>\n"
                "  <key>KeepAlive</key><true/>\n"
                "</dict>\n</plist>\n",
                encoding="utf-8",
            )
            return True, f"Installed macOS LaunchAgent ({plist_path})"
        except Exception as e:
            return False, f"macOS LaunchAgent install failed: {e}"

    if prof == "android":
        try:
            boot_dir = Path.home() / ".termux" / "boot"
            boot_dir.mkdir(parents=True, exist_ok=True)
            boot_sh = boot_dir / "jarvis-assistant.sh"
            boot_sh.write_text(
                "#!/data/data/com.termux/files/usr/bin/sh\n"
                "termux-wake-lock\n"
                f'cd "{root}"\n'
                f'exec "{sys.executable}" "{root / "interactive_speech_assistant.py"}" --headless --text\n',
                encoding="utf-8",
            )
            boot_sh.chmod(0o755)
            return True, f"Installed Termux:Boot autostart script ({boot_sh})"
        except Exception as e:
            return False, f"Android Termux:Boot install failed: {e}"

    return False, "iOS requires installing the native iOS wrapper in ios/ via Xcode (Apple Shortcuts automation triggers restart)."


def uninstall_autostart() -> tuple[bool, str]:
    """Remove boot/login auto-start entry for the current OS."""
    prof = get_os_profile()
    if prof == "windows":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, "JarvisAssistant")
                except FileNotFoundError:
                    pass
            return True, "Removed Windows HKCU Startup entry."
        except Exception as e:
            return False, f"Failed removing Windows Startup entry: {e}"
    if prof in ("linux", "chromeos"):
        for p in (Path.home() / ".config" / "autostart" / "jarvis-assistant.desktop", Path.home() / ".config" / "systemd" / "user" / "jarvis-assistant.service"):
            p.unlink(missing_ok=True)
        return True, "Removed Linux/ChromeOS autostart & systemd user unit."
    if prof == "macos":
        (Path.home() / "Library" / "LaunchAgents" / "com.jarvis.assistant.plist").unlink(missing_ok=True)
        return True, "Removed macOS LaunchAgent."
    if prof == "android":
        (Path.home() / ".termux" / "boot" / "jarvis-assistant.sh").unlink(missing_ok=True)
        return True, "Removed Termux:Boot startup script."
    return False, "No OS startup hook registered on iOS."
