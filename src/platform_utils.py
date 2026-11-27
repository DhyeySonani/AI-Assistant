"""Cross-platform OS detection, launching, networking, and storage helpers.

Supports Windows, macOS, Linux, ChromeOS (Chromebook/Crostini), Android (Termux/ADB),
and iOS/iPadOS (sandboxed Python runtimes + web UI fallback).
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Optional

SUPPORTED_OS_PROFILES = ("windows", "macos", "linux", "chromeos", "android", "ios")

_WIN_CONSOLE_PATCHED = False


def suppress_windows_console_popups() -> None:
    """Prevent child subprocesses (cmd/powershell/netsh/adb) from flashing console windows on Windows."""
    global _WIN_CONSOLE_PATCHED
    if _WIN_CONSOLE_PATCHED or sys.platform != "win32":
        return
    _WIN_CONSOLE_PATCHED = True
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    orig_init = subprocess.Popen.__init__

    def _patched_popen_init(self, *args, **kwargs):
        flags = kwargs.get("creationflags", 0) or 0
        if not (flags & create_new_console):
            kwargs["creationflags"] = flags | create_no_window
        if kwargs.get("startupinfo") is None and hasattr(subprocess, "STARTUPINFO"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0x00000001)
            si.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
            kwargs["startupinfo"] = si
        return orig_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _patched_popen_init  # type: ignore[method-assign]


if sys.platform == "win32":
    suppress_windows_console_popups()


def is_termux() -> bool:
    """Return True when running inside Android Termux."""
    return bool(
        os.environ.get("TERMUX_VERSION")
        or os.path.exists("/data/data/com.termux")
        or "com.termux" in os.environ.get("PREFIX", "")
    )


def get_os_profile() -> str:
    """Return normalized OS identifier: windows, macos, ios, android, chromeos, or linux."""
    plat = (sys.platform or "").lower()
    if plat == "win32":
        return "windows"

    if plat in ("ios", "iphoneos", "ipad"):
        return "ios"

    if plat == "darwin":
        if os.environ.get("PYTHONISTA_VERSION") or os.environ.get("A_SHELL") or os.environ.get("PYTO_VERSION"):
            return "ios"
        machine = (platform.machine() or "").lower()
        if any(tag in machine for tag in ("iphone", "ipad", "ipod")):
            return "ios"
        try:
            import objc  # type: ignore  # noqa: F401
            if "mobile" in os.path.expanduser("~").lower() or "/containers/data/application/" in os.path.expanduser("~").lower():
                return "ios"
        except Exception:
            pass
        return "macos"

    if plat.startswith("linux"):
        if (
            os.environ.get("ANDROID_ROOT")
            or os.environ.get("ANDROID_DATA")
            or is_termux()
            or os.path.exists("/system/bin/app_process")
        ):
            return "android"

        if (
            os.environ.get("CHROMEOS_RELEASE_VERSION")
            or os.path.exists("/dev/cros_ec")
            or os.path.exists("/mnt/chromeos")
        ):
            return "chromeos"

        if os.path.exists("/etc/lsb-release"):
            try:
                content = Path("/etc/lsb-release").read_text(errors="ignore").upper()
                if "CHROMEOS" in content or "CHROMIUMOS" in content:
                    return "chromeos"
            except Exception:
                pass
        return "linux"

    if os.path.exists("/system/bin/app_process"):
        return "android"
    return plat or "linux"


def is_mobile_or_sandboxed(profile: Optional[str] = None) -> bool:
    """Return True on iOS/iPadOS or Android where desktop GUI toolkits are unavailable."""
    prof = profile or get_os_profile()
    return prof in ("ios", "android")


def supports_desktop_qt(profile: Optional[str] = None) -> bool:
    """Return True when the platform typically supports desktop Qt windows."""
    prof = profile or get_os_profile()
    if prof in ("ios", "android"):
        return False
    if prof in ("linux", "chromeos"):
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return True
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return prof in ("windows", "macos")


def get_os_friendly_name(profile: Optional[str] = None) -> str:
    """Return human-readable host label for peer discovery & greeting messages."""
    prof = profile or get_os_profile()
    labels = {
        "windows": "Windows PC",
        "macos": "Mac",
        "ios": "iPhone / iPad (iOS)",
        "android": "Android Device",
        "chromeos": "Chromebook (ChromeOS)",
        "linux": "Linux PC",
    }
    return f"{platform.node()} ({labels.get(prof, prof.title())})"


def open_path_in_os(target: str | Path) -> bool:
    """Open a file, folder, application bundle, or URI cleanly across all 6 OSes."""
    prof = get_os_profile()
    target_str = str(target)
    try:
        if prof == "windows":
            os.startfile(target_str)  # type: ignore[attr-defined]
            return True
        if prof == "macos":
            subprocess.Popen(["open", target_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        if prof == "chromeos":
            for opener in ("garcon-url-handler", "xdg-open"):
                if shutil.which(opener):
                    subprocess.Popen([opener, target_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return True
        if prof == "android":
            if shutil.which("termux-open"):
                subprocess.Popen(["termux-open", target_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            if shutil.which("am"):
                subprocess.Popen(
                    ["am", "start", "-a", "android.intent.action.VIEW", "-d", target_str],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
        if prof == "ios":
            return bool(webbrowser.open(target_str))

        if shutil.which("xdg-open"):
            subprocess.Popen(["xdg-open", target_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        return bool(webbrowser.open(Path(target_str).resolve().as_uri() if Path(target_str).exists() else target_str))
    except Exception:
        return False


def open_settings_pane(pane: str = "general") -> bool:
    """Open OS Settings ('general', 'bluetooth', or 'wifi') across all 6 OSes."""
    prof = get_os_profile()
    pane_norm = (pane or "general").lower()
    try:
        if prof == "windows":
            uris = {
                "bluetooth": "ms-settings:bluetooth",
                "wifi": "ms-settings:network-wifi",
                "general": "ms-settings:",
            }
            os.startfile(uris.get(pane_norm, "ms-settings:"))  # type: ignore[attr-defined]
            return True

        if prof == "macos":
            if pane_norm == "bluetooth":
                pref = "/System/Library/PreferencePanes/Bluetooth.prefPane"
                cmd = ["open", pref] if os.path.exists(pref) else ["open", "x-apple.systempreferences:com.apple.BluetoothSettings"]
            elif pane_norm == "wifi":
                cmd = ["open", "x-apple.systempreferences:com.apple.NetworkSettings"]
            else:
                cmd = ["open", "-a", "System Settings"]
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True

        if prof == "chromeos":
            subpath = {"bluetooth": "bluetooth", "wifi": "networks?type=WiFi"}.get(pane_norm, "")
            chrome_url = f"chrome://os-settings/{subpath}".rstrip("/")
            for opener in ("google-chrome", "chromium", "garcon-url-handler", "xdg-open"):
                if shutil.which(opener):
                    subprocess.Popen([opener, chrome_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return True
            return False

        if prof == "android":
            actions = {
                "bluetooth": "android.settings.BLUETOOTH_SETTINGS",
                "wifi": "android.settings.WIFI_SETTINGS",
                "general": "android.settings.SETTINGS",
            }
            subprocess.Popen(
                ["am", "start", "-a", actions.get(pane_norm, "android.settings.SETTINGS")],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True

        if prof == "ios":
            uris = {
                "bluetooth": "App-Prefs:root=Bluetooth",
                "wifi": "App-Prefs:root=WIFI",
                "general": "App-Prefs:root",
            }
            return bool(webbrowser.open(uris.get(pane_norm, "App-Prefs:root")))

        # Desktop Linux
        cmds = {
            "bluetooth": [["gnome-control-center", "bluetooth"], ["blueman-manager"], ["systemsettings5", "kcm_bluetooth"]],
            "wifi": [["gnome-control-center", "wifi"], ["nm-connection-editor"], ["systemsettings5", "kcm_networkmanagement"]],
            "general": [["gnome-control-center"], ["unity-control-center"], ["systemsettings5"], ["xfce4-settings-manager"]],
        }.get(pane_norm, [["gnome-control-center"]])
        for cmd in cmds:
            if shutil.which(cmd[0]):
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
        return False
    except Exception:
        return False


def get_system_search_roots(user_home: Optional[Path] = None, project_root: Optional[Path] = None) -> list[Path]:
    """Return prioritized search roots appropriate for the active OS."""
    home = user_home or Path.home()
    prof = get_os_profile()
    roots: list[Path] = []

    def _add(p: Optional[Path]) -> None:
        if p and p not in roots:
            try:
                if p.exists():
                    roots.append(p)
            except Exception:
                pass

    _add(Path.cwd())
    if project_root:
        _add(project_root)
        _add(project_root / "src")
    for sub in ("Desktop", "Downloads", "Documents"):
        _add(home / sub)
    _add(home)

    if prof == "windows":
        import string
        skip_c = {
            "windows", "program files", "program files (x86)", "programdata", "appdata",
            "$recycle.bin", "system volume information", "$winreagent", "recovery", "msocache",
            "$sysreset", "config.msi", "documents and settings", "users", "inetpub",
            "perflogs", "onedrivetemp", "xboxgames", "intel", "inteloptanedata",
            "msys64", "python313", "python312", "python311",
        }
        for letter in string.ascii_uppercase:
            d = Path(f"{letter}:\\")
            if not d.exists():
                continue
            if letter != "C":
                _add(d)
            else:
                try:
                    for sub in d.iterdir():
                        low = sub.name.lower()
                        if sub.is_dir() and low not in skip_c and not low.startswith(("$", "mingw", "python")):
                            _add(sub)
                except Exception:
                    pass
    elif prof == "macos":
        _add(Path("/Volumes"))
        for sub in ("Desktop", "Documents", "Downloads"):
            _add(home / sub)
    elif prof == "chromeos":
        for p in (Path("/mnt/chromeos/MyFiles"), Path("/mnt/chromeos/GoogleDrive"), Path("/mnt/chromeos/removable"), home / "Downloads"):
            _add(p)
    elif prof == "android":
        for p in (Path("/sdcard"), Path("/sdcard/Download"), Path("/storage/emulated/0"), home / "storage" / "shared"):
            _add(p)
    elif prof == "ios":
        for sub in ("Documents", "Downloads", "Desktop"):
            _add(home / sub)
    else:
        for base in (Path("/media"), Path("/mnt"), Path("/run/media")):
            if base.exists():
                try:
                    for sub in base.iterdir():
                        _add(sub)
                except Exception:
                    pass

    return roots


def get_all_local_ips() -> set[str]:
    """Collect local IPv4 addresses across Windows, macOS, Linux, ChromeOS, Android, and iOS."""
    ips: set[str] = {"127.0.0.1", "0.0.0.0", "::1"}
    prof = get_os_profile()
    try:
        if prof == "windows":
            res = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=2.0)
            for m in re.findall(r"IPv4 Address[.\s:]+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", res.stdout):
                if m and not m.startswith("169.254."):
                    ips.add(m)
        elif prof in ("macos", "ios") and shutil.which("ifconfig"):
            res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=2.0)
            for m in re.findall(r"\binet\s+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", res.stdout):
                if m and not m.startswith("169.254."):
                    ips.add(m)
        elif shutil.which("ip"):
            res = subprocess.run(["ip", "-4", "addr", "show"], capture_output=True, text=True, timeout=2.0)
            for m in re.findall(r"\binet\s+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})/", res.stdout):
                if m and not m.startswith("169.254."):
                    ips.add(m)
        elif shutil.which("ifconfig"):
            res = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=2.0)
            for m in re.findall(r"\binet(?:\s+addr:|\s+)(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", res.stdout):
                if m and not m.startswith("169.254."):
                    ips.add(m)
    except Exception:
        pass
    return ips


def get_wifi_ssid_and_gateway() -> tuple[str, str]:
    """Return (connected_wifi_ssid, default_gateway_ip) across desktop and mobile OSes."""
    prof = get_os_profile()
    ssid = ""
    gateway = ""
    try:
        if prof == "windows":
            wres = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True, timeout=2.0)
            for line in wres.stdout.splitlines():
                m = re.match(r"^\s*SSID\s*:\s*(.+)$", line)
                if m:
                    ssid = m.group(1).strip()
                    break
            ires = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=2.0)
            gws = re.findall(r"Default Gateway[.\s:]+(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", ires.stdout)
            if gws:
                gateway = gws[0].strip()

        elif prof == "macos":
            if shutil.which("networksetup"):
                wres = subprocess.run(["networksetup", "-getairportnetwork", "en0"], capture_output=True, text=True, timeout=2.0)
                m = re.search(r"Current Wi-Fi Network:\s*(.+)", wres.stdout)
                if m:
                    ssid = m.group(1).strip()
            rres = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=2.0)
            gm = re.search(r"gateway:\s*(\d{1,3}(?:\.\d{1,3}){3})", rres.stdout)
            if gm:
                gateway = gm.group(1)

        elif prof == "android":
            if is_termux() and shutil.which("termux-wifi-connectioninfo"):
                import json
                info = json.loads(subprocess.run(["termux-wifi-connectioninfo"], capture_output=True, text=True, timeout=2.0).stdout or "{}")
                ssid = (info.get("ssid") or "").strip().strip('"')
                if ssid == "<unknown ssid>":
                    ssid = ""
            if shutil.which("ip"):
                rres = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=2.0)
                gm = re.search(r"default via (\d{1,3}(?:\.\d{1,3}){3})", rres.stdout)
                if gm:
                    gateway = gm.group(1)

        elif prof in ("linux", "chromeos"):
            if shutil.which("nmcli"):
                wres = subprocess.run(["nmcli", "-t", "-f", "active,ssid", "dev", "wifi"], capture_output=True, text=True, timeout=2.0)
                for line in wres.stdout.splitlines():
                    if line.startswith("yes:"):
                        ssid = line.split(":", 1)[1].strip()
                        break
            elif shutil.which("iwgetid"):
                ssid = subprocess.run(["iwgetid", "-r"], capture_output=True, text=True, timeout=2.0).stdout.strip()
            if shutil.which("ip"):
                rres = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=2.0)
                gm = re.search(r"default via (\d{1,3}(?:\.\d{1,3}){3})", rres.stdout)
                if gm:
                    gateway = gm.group(1)
    except Exception:
        pass
    return ssid, gateway


def get_arp_entries() -> list[tuple[str, str]]:
    """Return list of (ip, lower_colon_mac) from system ARP / neighbor table across OSes."""
    prof = get_os_profile()
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    mac_re = r"([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})"
    ip_re = r"(\d{1,3}(?:\.\d{1,3}){3})"

    def _add(ip: str, mac: str) -> None:
        norm = mac.replace("-", ":").lower()
        if len(norm) == 17 and norm != "ff:ff:ff:ff:ff:ff" and ip not in seen:
            seen.add(ip)
            entries.append((ip, norm))

    try:
        if prof == "windows":
            out = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=2.0).stdout
            for line in out.splitlines():
                m = re.match(rf"^\s*{ip_re}\s+{mac_re}\s+dynamic", line, re.IGNORECASE)
                if m:
                    _add(m.group(1), m.group(2))
        else:
            if shutil.which("ip"):
                out = subprocess.run(["ip", "-4", "neigh", "show"], capture_output=True, text=True, timeout=2.0).stdout
                for line in out.splitlines():
                    im = re.match(rf"^{ip_re}\b", line.strip())
                    mm = re.search(rf"\blladdr\s+{mac_re}", line)
                    if im and mm:
                        _add(im.group(1), mm.group(1))
            if not entries and os.path.exists("/proc/net/arp"):
                for line in Path("/proc/net/arp").read_text(errors="ignore").splitlines()[1:]:
                    parts = line.split()
                    if len(parts) >= 4:
                        _add(parts[0], parts[3])
            if not entries and shutil.which("arp"):
                out = subprocess.run(["arp", "-an"], capture_output=True, text=True, timeout=2.0).stdout
                for line in out.splitlines():
                    im = re.search(ip_re, line)
                    mm = re.search(mac_re, line)
                    if im and mm:
                        _add(im.group(1), mm.group(1))
    except Exception:
        pass
    return entries


def discover_usb_mounted_devices() -> list[dict]:
    """Discover non-Windows mounted MTP/USB volumes (Linux GVFS, macOS Volumes, ChromeOS removable/fuse, Android storage)."""
    prof = get_os_profile()
    found: list[dict] = []
    if prof == "windows":
        return found

    uid = os.getuid() if hasattr(os, "getuid") else 1000
    candidate_roots: list[Path] = []
    if prof == "linux":
        candidate_roots.extend([Path(f"/run/user/{uid}/gvfs"), Path(f"/run/media/{os.environ.get('USER', '')}"), Path("/media"), Path("/mnt")])
    elif prof == "chromeos":
        candidate_roots.extend([Path("/media/fuse"), Path("/mnt/chromeos/removable")])
    elif prof == "macos":
        candidate_roots.append(Path("/Volumes"))
    elif prof == "android":
        candidate_roots.append(Path("/storage"))

    ignore_names = {"macintosh hd", "recovery", "preboot", "vm", "emulated", "self"}
    for base in candidate_roots:
        try:
            if not base.exists() or not base.is_dir():
                continue
            for item in base.iterdir():
                if not item.is_dir() or item.name.lower() in ignore_names or item.name.startswith("."):
                    continue
                found.append({"Name": item.name, "Id": str(item), "Path": str(item), "Type": "USB_MOUNT"})
        except Exception:
            continue
    return found
