"""
macOS Platform Adapter (Agentless & Zero-Install).
Supports MacBook, iMac, and Mac mini remote management and unlocking WITHOUT requiring
any assistant software installed on the Mac, and supports local Mac host unlocking.
Uses:
- Local display wake and screensaver termination (when running on Mac host)
- Bluetooth HID Virtual Keyboard Profile (Stock macOS external keyboard input)
- Built-in macOS Remote Login (SSH) with AppleScript keystroke injection over Wi-Fi & Hotspot
- Assistant Remote Socket on port 12345
- Wake-on-LAN (WoL) low power network wake
- Native Screensaver termination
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


class MacOSAdapter(BasePlatformAdapter):
    @property
    def platform(self) -> Platform:
        return Platform.MACOS

    def _is_local(self, device: DeviceRecord) -> bool:
        if device.metadata.get("is_host"):
            return True
        if device.device_id in ["host_local", "win_local", "local_macos"]:
            return True
        if device.ip_address in ["127.0.0.1", "localhost"]:
            return True
        return False

    def detect_lock_state(self, device: DeviceRecord, transports: Dict[str, Any]) -> LockState:
        if self._is_local(device) and sys.platform == "darwin":
            try:
                res = subprocess.run(["pgrep", "ScreenSaverEngine"], capture_output=True, timeout=2)
                if res.returncode == 0:
                    return LockState.LOCKED
                return LockState.UNLOCKED
            except Exception:
                pass

        if device.ip_address and device.metadata.get("ssh_user"):
            ssh_user = device.metadata["ssh_user"]
            try:
                cmd = ["ssh", "-o", "ConnectTimeout=2", f"{ssh_user}@{device.ip_address}", "pgrep ScreenSaverEngine"]
                res = subprocess.run(cmd, capture_output=True, timeout=3)
                if res.returncode == 0:
                    return LockState.LOCKED
                return LockState.UNLOCKED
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

        # 1. Local Mac Host Machine Unlock Sequence
        if is_local and sys.platform == "darwin":
            try:
                print(f"[MacOSAdapter] Unlocking local Mac host '{device.name}'...")
                subprocess.run(["caffeinate", "-u", "-t", "2"], capture_output=True, timeout=3)
                subprocess.run(["killall", "ScreenSaverEngine"], capture_output=True, timeout=3)

                if vault_secret:
                    # Inject password via AppleScript into login window
                    as_cmd = f'tell application "System Events" to keystroke "{vault_secret}" & return'
                    subprocess.run(["osascript", "-e", as_cmd], capture_output=True, timeout=4)
                else:
                    as_cmd = 'tell application "System Events" to key code 123'
                    subprocess.run(["osascript", "-e", as_cmd], capture_output=True, timeout=3)

                return UnlockResult(
                    success=True,
                    message=f"macOS Host '{device.name}' display awakened and session unlocked",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.MACOS,
                    method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION if vault_secret else UnlockStrategy.ZERO_CREDENTIAL,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )
            except Exception as e:
                print(f"[MacOSAdapter] Local Mac unlock error: {e}")

        # 2. Remote Mac via Assistant Socket (over Wi-Fi or Hotspot)
        net = transports.get("network")
        if net and device.ip_address:
            # Wake-on-LAN first if MAC address is known
            if device.mac_address:
                net.send_wake_on_lan(device.mac_address)
                time.sleep(0.3)

            res = net.send_command(device, "UNLOCK", {"secret": vault_secret, "type": cred_type})
            if res.get("success"):
                conn_mode = device.metadata.get("connection_mode", "Wi-Fi/Hotspot")
                return UnlockResult(
                    success=True,
                    message=f"macOS device '{device.name}' unlocked via Assistant Socket over {conn_mode}",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.MACOS,
                    method_used=UnlockStrategy.SYSTEM_SESSION_API,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )

        # 3. Built-in macOS Remote Login (SSH) over Wi-Fi or Hotspot
        if net and device.ip_address:
            ssh_user = device.metadata.get("ssh_user")
            if ssh_user:
                conn_mode = device.metadata.get("connection_mode", "Wi-Fi/Hotspot")
                print(f"[MacOSAdapter] Connecting to Mac '{device.name}' via Remote Login (SSH) over {conn_mode}...")
                as_script = (
                    "killall ScreenSaverEngine 2>/dev/null; "
                    "caffeinate -u -t 2; "
                    "osascript -e 'tell application \"System Events\" to key code 123'"
                )
                if vault_secret:
                    as_script += f"; osascript -e 'tell application \"System Events\" to keystroke \"{vault_secret}\" & return'"

                try:
                    res = subprocess.run(
                        ["ssh", "-o", "ConnectTimeout=3", f"{ssh_user}@{device.ip_address}", as_script],
                        capture_output=True,
                        text=True,
                        timeout=5
                    )
                    if res.returncode == 0:
                        return UnlockResult(
                            success=True,
                            message=f"macOS device '{device.name}' display awakened via native Remote Login (SSH) over {conn_mode}",
                            device_id=device.device_id,
                            device_name=device.name,
                            platform=Platform.MACOS,
                            method_used=UnlockStrategy.SYSTEM_SESSION_API,
                            transport_used=TransportType.LAN,
                            duration_seconds=time.time() - start_time,
                            details={"agentless": True, "protocol": "macOS SSH Remote Login"}
                        )
                except Exception as e:
                    print(f"[MacOSAdapter] SSH attempt failed: {e}")

        # 4. Agentless Bluetooth HID Virtual Keyboard Keystroke Injection Fallback
        bt = transports.get("bluetooth")
        if allow_hid and bt and device.bluetooth_address:
            print(f"[MacOSAdapter] Initiating Agentless Bluetooth HID unlock for Mac '{device.name}'...")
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
                    platform=Platform.MACOS,
                    method_used=UnlockStrategy.BLUETOOTH_HID_TYPING,
                    transport_used=TransportType.BLUETOOTH_HID,
                    duration_seconds=duration,
                    details={"agentless": True, "transport": "Bluetooth HID"}
                )

        duration = time.time() - start_time
        return UnlockResult(
            success=False,
            message=(
                f"Cannot unlock Mac '{device.name}'. "
                "Ensure Mac is connected to the same Wi-Fi or Mobile Hotspot, paired via Bluetooth, or enable Remote Login (SSH) in macOS Sharing."
            ),
            device_id=device.device_id,
            device_name=device.name,
            platform=Platform.MACOS,
            method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
            duration_seconds=duration
        )

    def lock(self, device: DeviceRecord, transports: Dict[str, Any]) -> bool:
        if self._is_local(device) and sys.platform == "darwin":
            res = subprocess.run(["pmset", "displaysleepnow"], capture_output=True, timeout=3)
            return res.returncode == 0

        ssh_user = device.metadata.get("ssh_user")
        if device.ip_address and ssh_user:
            cmd = "pmset displaysleepnow"
            res = subprocess.run(["ssh", "-o", "ConnectTimeout=2", f"{ssh_user}@{device.ip_address}", cmd], capture_output=True, timeout=4)
            return res.returncode == 0
        return False
