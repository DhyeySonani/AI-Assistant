"""
Zero-CPU USB & WPD Device Monitor and OS AutoPlay Guard.
Ensures that while the Assistant is running:
1. Windows AutoPlay dialogs do not hijack connected USB phones/drives.
2. Newly plugged-in USB portable/storage devices are detected via lightweight Win32 CfgMgr32
   or WM_DEVICECHANGE events (no PowerShell polling loops) and routed to the Assistant UI.
"""

import atexit
import re
import subprocess
import sys
import threading
import time
from typing import Optional


class USBDeviceMonitor:
    def __init__(self, assistant):
        self.assistant = assistant
        self.running = False
        self._thread: Optional[threading.Thread] = None
        self._known_wpd_ids: set[str] = set()
        self._wake_event = threading.Event()
        self._prev_autoplay: Optional[tuple] = None
        self._autoplay_modified = False
        self._last_prompted: dict[str, float] = {}

    def start(self):
        if self.running or sys.platform != "win32":
            return
        self.running = True
        self._suppress_os_autoplay()
        atexit.register(self._restore_os_autoplay)
        self._known_wpd_ids = set(self._get_present_wpd_ids())
        self._thread = threading.Thread(target=self._watch_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False
        self._wake_event.set()
        self._restore_os_autoplay()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def notify_device_change(self):
        """Called by Qt WM_DEVICECHANGE handler for immediate zero-poll wakeup."""
        self._wake_event.set()

    def _suppress_os_autoplay(self):
        """Disable Windows AutoPlay popups while Assistant owns USB handling."""
        if sys.platform != "win32":
            return
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\AutoplayHandlers"
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
                try:
                    prev_val, prev_type = winreg.QueryValueEx(k, "DisableAutoplay")
                    self._prev_autoplay = (prev_val, prev_type)
                except FileNotFoundError:
                    self._prev_autoplay = None
                if not self._prev_autoplay or self._prev_autoplay[0] != 1:
                    winreg.SetValueEx(k, "DisableAutoplay", 0, winreg.REG_DWORD, 1)
                    self._autoplay_modified = True
        except Exception:
            pass

    def _restore_os_autoplay(self):
        if sys.platform != "win32" or not self._autoplay_modified:
            return
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\AutoplayHandlers"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE) as k:
                if self._prev_autoplay is None:
                    try:
                        winreg.DeleteValue(k, "DisableAutoplay")
                    except FileNotFoundError:
                        pass
                else:
                    winreg.SetValueEx(k, "DisableAutoplay", 0, self._prev_autoplay[1], self._prev_autoplay[0])
        except Exception:
            pass
        self._autoplay_modified = False

    @staticmethod
    def _get_present_wpd_ids() -> list[str]:
        """Query present WPD / USB storage device instance IDs via CfgMgr32.dll (<1 ms, zero subprocess)."""
        if sys.platform != "win32":
            return []
        try:
            import ctypes
            from ctypes import wintypes

            cfg = ctypes.windll.CfgMgr32
            cfg.CM_Get_Device_ID_List_SizeW.argtypes = [ctypes.POINTER(wintypes.ULONG), wintypes.LPCWSTR, wintypes.ULONG]
            cfg.CM_Get_Device_ID_List_SizeW.restype = wintypes.DWORD
            cfg.CM_Get_Device_ID_ListW.argtypes = [wintypes.LPCWSTR, ctypes.c_wchar_p, wintypes.ULONG, wintypes.ULONG]
            cfg.CM_Get_Device_ID_ListW.restype = wintypes.DWORD

            CM_GETIDLIST_FILTER_PRESENT = 0x00000100
            CM_GETIDLIST_FILTER_ENUMERATOR = 0x00000001
            flags = CM_GETIDLIST_FILTER_PRESENT | CM_GETIDLIST_FILTER_ENUMERATOR

            out_ids = []
            for enum_name in ("WPD", "USBSTOR", "SWD\\WPDBUSENUM"):
                size = wintypes.ULONG(0)
                if cfg.CM_Get_Device_ID_List_SizeW(ctypes.byref(size), enum_name, flags) != 0 or size.value <= 2:
                    continue
                buf = ctypes.create_unicode_buffer(size.value)
                if cfg.CM_Get_Device_ID_ListW(enum_name, buf, size.value, flags) == 0:
                    raw = ctypes.wstring_at(buf, size.value)
                    for item in raw.split("\x00"):
                        s = item.strip()
                        if s:
                            out_ids.append(s)
            return out_ids
        except Exception:
            return []

    @staticmethod
    def _lookup_friendly_name_from_registry(instance_id: str) -> str:
        """Resolve friendly USB device name straight from HKLM Enum Registry without PowerShell."""
        if sys.platform != "win32" or not instance_id:
            return "USB Device"
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Enum\{instance_id}") as k:
                for val_name in ("FriendlyName", "DeviceDesc"):
                    try:
                        val, _ = winreg.QueryValueEx(k, val_name)
                        if val:
                            text = str(val).split(";")[-1].strip()
                            if text and "MTP" not in text.upper():
                                return text
                    except FileNotFoundError:
                        continue
        except Exception:
            pass
        # Check parent USB\VID_... if WPDBUSENUM wraps VID/PID
        m = re.search(r"VID_[0-9A-Fa-f]{4}&PID_[0-9A-Fa-f]{4}", instance_id)
        if m:
            try:
                from device_manager.transports.usb_transport import UsbTransport
                vid = m.group(0)[4:8].lower()
                vendor = UsbTransport.KNOWN_MOBILE_VIDS.get(vid)
                if vendor:
                    return f"{vendor} USB Device"
            except Exception:
                pass
        return "USB Device"

    def _handle_new_usb_device(self, dev_id: str):
        now = time.time()
        if now - self._last_prompted.get(dev_id, 0.0) < 5.0:
            return
        self._last_prompted[dev_id] = now
        dev_name = self._lookup_friendly_name_from_registry(dev_id)
        if dev_name == "USB Device":
            try:
                from mtp_gui import MTPBackend
                devs = MTPBackend.get_connected_devices()
                if devs:
                    dev_name = devs[0]
            except Exception:
                pass

        # Best-effort ADB reverse tunnel if authorized ADB is present so phone-to-PC socket works
        try:
            from device_manager.transports.usb_transport import UsbTransport
            adb_bin = UsbTransport()._find_adb_path()
            res = subprocess.run([adb_bin, "devices"], capture_output=True, text=True, timeout=1.5)
            for line in res.stdout.splitlines()[1:]:
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == "device":
                    subprocess.run([adb_bin, "-s", parts[0], "reverse", "tcp:12345", "tcp:12345"], capture_output=True, timeout=1.5)
                    break
        except Exception:
            pass

        if getattr(self.assistant, "input_paused", False):
            return

        print(f"\n[USB Monitor] Detected connected USB device: {dev_name}")
        try:
            from file_transfer import prompt_incoming_transfer_decision, _is_qt_signal
            signals = getattr(self.assistant, "signals", None)
            has_gui = _is_qt_signal(getattr(signals, "mtp_browser_requested", None))
            if not has_gui:
                return
            accepted, _, _ = prompt_incoming_transfer_decision(
                self.assistant,
                "USB",
                dev_name,
                f"Open {dev_name} storage to Receive / Manage files",
                None,
                timeout_val=45.0,
            )
            if accepted and signals and hasattr(signals, "mtp_browser_requested"):
                signals.mtp_browser_requested.emit(dev_name, None, None)
        except Exception:
            pass

    def _watch_loop(self):
        while self.running:
            self._wake_event.wait(timeout=3.0)
            self._wake_event.clear()
            if not self.running:
                break
            try:
                current = set(self._get_present_wpd_ids())
                added = current - self._known_wpd_ids
                self._known_wpd_ids = current
                if added:
                    first_id = next(iter(added))
                    threading.Thread(target=self._handle_new_usb_device, args=(first_id,), daemon=True).start()
            except Exception:
                pass
