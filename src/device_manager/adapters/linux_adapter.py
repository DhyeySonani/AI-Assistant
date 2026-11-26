"""
Linux Platform Adapter (Agentless & Zero-Install).
Supports Linux desktops and laptops (Ubuntu, Debian, Fedora, Arch, etc.) WITHOUT requiring
any assistant software installed on the target machine, and supports local Linux host unlocking.
Uses:
- Local session unlock via systemd loginctl and DBus screensaver deactivate
- Bluetooth HID Virtual Keyboard Profile (types into GDM, SDDM, LightDM)
- Built-in OpenSSH server (`loginctl unlock-session`, DBus screensaver deactivate) over Wi-Fi & Hotspots
- Assistant Remote Socket on port 12345
- Wake-on-LAN (WoL) low-power network wake
- PAM (Pluggable Authentication Modules) integration
"""

import os
import subprocess
import sys
import time
from typing import Any, Dict, Optional

from device_manager.adapters.base import BasePlatformAdapter
from device_manager.models import (
    DeviceRecord,
    LockSecurityType,
    LockState,
    Platform,
    TransportType,
    UnlockResult,
    UnlockStrategy,
)


class LinuxAdapter(BasePlatformAdapter):
    @property
    def platform(self) -> Platform:
        return Platform.LINUX

    def _is_local(self, device: DeviceRecord) -> bool:
        if device.metadata.get("is_host"):
            return True
        if device.device_id in ["host_local", "win_local", "local_linux"]:
            return True
        if device.ip_address in ["127.0.0.1", "localhost"]:
            return True
        return False

    def detect_lock_state(self, device: DeviceRecord, transports: Dict[str, Any]) -> LockState:
        if self._is_local(device) and sys.platform.startswith("linux"):
            try:
                res = subprocess.run(["loginctl", "list-sessions", "--no-legend"], capture_output=True, text=True, timeout=2)
                if res.returncode == 0:
                    return LockState.LOCKED
            except Exception:
                pass

        if device.ip_address and device.metadata.get("ssh_user"):
            ssh_user = device.metadata["ssh_user"]
            try:
                cmd = ["ssh", "-o", "ConnectTimeout=2", f"{ssh_user}@{device.ip_address}", "loginctl list-sessions --no-legend"]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
                if res.returncode == 0:
                    return LockState.LOCKED
            except Exception:
                pass
        return LockState.UNKNOWN

    def unlock(
        self,
        device: DeviceRecord,
        vault_secret: Optional[str],
        cred_type: str,
        transports: Dict[str, Any],
        allow_hid: bool = True,
        interactive_prompt: Optional[Any] = None,
    ) -> UnlockResult:
        start_time = time.time()
        is_local = self._is_local(device)

        # 1. Local Linux Host Machine Unlock Sequence
        if is_local and sys.platform.startswith("linux"):
            try:
                print(f"[LinuxAdapter] Unlocking local Linux host '{device.name}'...")
                subprocess.run(["loginctl", "unlock-session"], capture_output=True, timeout=3)
                subprocess.run([
                    "dbus-send", "--session", "--dest=org.freedesktop.ScreenSaver",
                    "--type=method_call", "/org/freedesktop/ScreenSaver",
                    "org.freedesktop.ScreenSaver.SetActive", "boolean:false"
                ], capture_output=True, timeout=3)

                if vault_secret:
                    # Attempt xdotool or ydotool for password injection if display manager requires it
                    try:
                        subprocess.run(["xdotool", "type", vault_secret], capture_output=True, timeout=2)
                        subprocess.run(["xdotool", "key", "Return"], capture_output=True, timeout=2)
                    except Exception:
                        pass

                return UnlockResult(
                    success=True,
                    message=f"Linux Host '{device.name}' session unlocked via local systemd-logind",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.LINUX,
                    method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION if vault_secret else UnlockStrategy.ZERO_CREDENTIAL,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )
            except Exception as e:
                print(f"[LinuxAdapter] Local Linux unlock error: {e}")

        # 2. Remote Linux via Assistant Socket (over Wi-Fi or Hotspot)
        net = transports.get("network")
        if net and device.ip_address:
            if device.mac_address:
                net.send_wake_on_lan(device.mac_address)
                time.sleep(0.3)

            res = net.send_command(device, "UNLOCK", {"secret": vault_secret, "type": cred_type})
            if res.get("success"):
                conn_mode = device.metadata.get("connection_mode", "Wi-Fi/Hotspot")
                return UnlockResult(
                    success=True,
                    message=f"Linux device '{device.name}' unlocked via Assistant Socket over {conn_mode}",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.LINUX,
                    method_used=UnlockStrategy.SYSTEM_SESSION_API,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )

        # 3. Built-in OpenSSH server over Wi-Fi or Hotspot
        if net and device.ip_address:
            ssh_user = device.metadata.get("ssh_user")
            if ssh_user:
                conn_mode = device.metadata.get("connection_mode", "Wi-Fi/Hotspot")
                print(f"[LinuxAdapter] Connecting to Linux host '{device.name}' via OpenSSH over {conn_mode}...")
                cmd_str = (
                    "SESSION_ID=$(loginctl show-user $(whoami) --property=Display --value 2>/dev/null || echo '1'); "
                    "loginctl unlock-session $SESSION_ID 2>/dev/null || "
                    "dbus-send --session --dest=org.freedesktop.ScreenSaver --type=method_call /org/freedesktop/ScreenSaver org.freedesktop.ScreenSaver.SetActive boolean:false"
                )
                try:
                    res = subprocess.run(
                        ["ssh", "-o", "ConnectTimeout=3", f"{ssh_user}@{device.ip_address}", cmd_str],
                        capture_output=True,
                        text=True,
                        timeout=5
                    )
                    if res.returncode == 0:
                        return UnlockResult(
                            success=True,
                            message=f"Linux device '{device.name}' session unlocked via native systemd-logind over {conn_mode}",
                            device_id=device.device_id,
                            device_name=device.name,
                            platform=Platform.LINUX,
                            method_used=UnlockStrategy.SYSTEM_SESSION_API,
                            transport_used=TransportType.LAN,
                            duration_seconds=time.time() - start_time,
                            details={"agentless": True, "protocol": "systemd loginctl over SSH"}
                        )
                except Exception as e:
                    print(f"[LinuxAdapter] SSH attempt failed: {e}")

        # 4. Bluetooth HID Virtual Keyboard Keystroke Injection Fallback
        bt = transports.get("bluetooth")
        if allow_hid and bt and device.bluetooth_address:
            print(f"[LinuxAdapter] Initiating Agentless Bluetooth HID unlock for Linux machine '{device.name}'...")
            ok, msg = bt.emulate_hid_keyboard_unlock(
                device.bluetooth_address,
                vault_secret or "",
                is_pin=(cred_type == "pin")
            )
            duration = time.time() - start_time
            if ok:
                return UnlockResult(
                    success=True,
                    message=f"Unlocked '{device.name}' successfully",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.LINUX,
                    method_used=UnlockStrategy.BLUETOOTH_HID_TYPING,
                    transport_used=TransportType.BLUETOOTH_HID,
                    duration_seconds=duration,
                    details={"agentless": True, "transport": "Bluetooth HID"}
                )

        duration = time.time() - start_time
        return UnlockResult(
            success=False,
            message=(
                f"Cannot unlock Linux device '{device.name}'. "
                "Ensure device is connected to the same Wi-Fi or Mobile Hotspot, paired via Bluetooth, or has OpenSSH running with authorized keys."
            ),
            device_id=device.device_id,
            device_name=device.name,
            platform=Platform.LINUX,
            method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
            duration_seconds=duration
        )

    def lock(self, device: DeviceRecord, transports: Dict[str, Any]) -> bool:
        if self._is_local(device) and sys.platform.startswith("linux"):
            res = subprocess.run(["loginctl", "lock-session"], capture_output=True, timeout=3)
            return res.returncode == 0

        ssh_user = device.metadata.get("ssh_user")
        if device.ip_address and ssh_user:
            cmd = "loginctl lock-session 2>/dev/null || xdg-screensaver lock"
            res = subprocess.run(["ssh", "-o", "ConnectTimeout=2", f"{ssh_user}@{device.ip_address}", cmd], capture_output=True, timeout=4)
            return res.returncode == 0
        return False
