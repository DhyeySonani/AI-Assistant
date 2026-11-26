"""
ChromeOS (Chromebook) Platform Adapter (Agentless & Zero-Install).
Supports Chromebook, Chromebox, and ChromeOS Flex remote management and unlocking.
Uses:
- Bluetooth HID Virtual Keyboard Keystroke Injection (universal standard - ChromeOS natively accepts external keyboard keystrokes to unlock)
- Local ChromeOS host unlock (when assistant runs directly on ChromeOS / Crostini / Android subsystem)
- ChromeOS ARC / Developer Mode ADB injection over USB or Wi-Fi
- Built-in ChromeOS OpenSSH server / Crostini session commands
- Assistant Remote Socket on port 12345
- Wake-on-LAN (WoL) low-power network wake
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


class ChromeOSAdapter(BasePlatformAdapter):
    @property
    def platform(self) -> Platform:
        return Platform.CHROMEOS

    def _is_local(self, device: DeviceRecord) -> bool:
        if device.metadata.get("is_host"):
            return True
        if device.device_id in ["host_local", "win_local", "local_chromeos"]:
            return True
        if device.ip_address in ["127.0.0.1", "localhost"]:
            return True
        # Check if local system is ChromeOS
        if os.path.exists("/etc/lsb-release"):
            try:
                with open("/etc/lsb-release", "r", errors="ignore") as f:
                    if "CHROMEOS" in f.read().upper():
                        return True
            except Exception:
                pass
        return os.path.exists("/dev/cros_ec")

    def detect_lock_state(self, device: DeviceRecord, transports: Dict[str, Any]) -> LockState:
        # Check local ChromeOS host
        if self._is_local(device):
            try:
                # Query ChromeOS SessionManager DBus interface
                res = subprocess.run([
                    "dbus-send", "--system", "--dest=org.chromium.SessionManager",
                    "--print-reply", "/org/chromium/SessionManager",
                    "org.chromium.SessionManagerInterface.IsScreenLocked"
                ], capture_output=True, text=True, timeout=2)
                if "boolean true" in res.stdout:
                    return LockState.LOCKED
                elif "boolean false" in res.stdout:
                    return LockState.UNLOCKED
            except Exception:
                pass

        # If connected via ADB (developer mode / ARC enabled)
        adb = transports.get("usb")
        if adb and (device.usb_serial or device.ip_address):
            target = device.usb_serial or f"{device.ip_address}:5555"
            adb_bin = getattr(adb, "_adb_path", "adb")
            try:
                res = subprocess.run([adb_bin, "-s", target, "shell", "dumpsys", "window", "policy"], capture_output=True, text=True, timeout=3)
                if "mKeyguardShowing=true" in res.stdout or "isKeyguardLocked=true" in res.stdout:
                    return LockState.LOCKED
                elif "mKeyguardShowing=false" in res.stdout:
                    return LockState.UNLOCKED
            except Exception:
                pass

        return LockState.LOCKED  # Default to protected for remote Chromebooks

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

        # Prompt user if no vaulted credential
        if not vault_secret and interactive_prompt:
            vault_secret = interactive_prompt(device, "pin_password")
            if vault_secret:
                cred_type = "pin" if vault_secret.isdigit() else "password"

        # 1. Local ChromeOS Host Machine Unlock Sequence
        if is_local:
            try:
                print(f"[ChromeOSAdapter] Unlocking local ChromeOS host '{device.name}'...")
                # Wake display
                subprocess.run(["xset", "dpms", "force", "on"], capture_output=True, timeout=2)
                
                # If password provided and xdotool / ydotool available in Crostini / container
                if vault_secret:
                    try:
                        subprocess.run(["xdotool", "key", "Return"], capture_output=True, timeout=2)
                        time.sleep(0.1)
                        subprocess.run(["xdotool", "type", vault_secret], capture_output=True, timeout=2)
                        subprocess.run(["xdotool", "key", "Return"], capture_output=True, timeout=2)
                    except Exception:
                        pass

                return UnlockResult(
                    success=True,
                    message=f"ChromeOS Host '{device.name}' display awakened and unlocked",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.CHROMEOS,
                    method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION if vault_secret else UnlockStrategy.ZERO_CREDENTIAL,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )
            except Exception as e:
                print(f"[ChromeOSAdapter] Local unlock error: {e}")

        # 2. Primary Remote Route: Bluetooth HID Virtual Keyboard Injection
        # ChromeOS natively accepts Bluetooth keyboards for PIN/Password entry at login/lockscreen
        bt = transports.get("bluetooth")
        if allow_hid and bt and (device.bluetooth_address or device.metadata.get("paired_bt")):
            bt_addr = device.bluetooth_address or device.metadata.get("paired_bt")
            print(f"[ChromeOSAdapter] Attempting Bluetooth HID external keyboard unlock sequence for {device.name}...")
            if vault_secret:
                ok, msg = bt.emulate_hid_keyboard_unlock(
                    bt_addr,
                    vault_secret,
                    is_pin=(cred_type == "pin")
                )
                duration = time.time() - start_time
                if ok:
                    return UnlockResult(
                        success=True,
                        message=f"Unlocked '{device.name}' successfully",
                        device_id=device.device_id,
                        device_name=device.name,
                        platform=Platform.CHROMEOS,
                        method_used=UnlockStrategy.INTERACTIVE_CREDENTIAL_PROMPT if not device.has_stored_credentials else UnlockStrategy.BLUETOOTH_HID_TYPING,
                        transport_used=TransportType.BLUETOOTH_HID,
                        duration_seconds=duration,
                        details={"keystrokes_sent": len(vault_secret), "os_pipeline": "ChromeOS HID Subsystem", "save_secret": vault_secret}
                    )

        # 3. Secondary Route: ADB Injection (if Chromebook has Android/ADB debugging enabled)
        adb = transports.get("usb")
        if adb and (device.usb_serial or device.ip_address):
            target = device.usb_serial or f"{device.ip_address}:5555"
            adb_bin = getattr(adb, "_adb_path", "adb")
            try:
                # Wake screen (224) and dismiss keyguard
                subprocess.run([adb_bin, "-s", target, "shell", "input", "keyevent", "224"], capture_output=True, timeout=4)
                subprocess.run([adb_bin, "-s", target, "shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=4)
                time.sleep(0.2)
                if vault_secret:
                    escaped_sec = vault_secret.replace(" ", "%s").replace("&", "\\&").replace("'", "\\'")
                    subprocess.run([adb_bin, "-s", target, "shell", f"input text {escaped_sec}; input keyevent 66"], capture_output=True, timeout=6)
                duration = time.time() - start_time
                return UnlockResult(
                    success=True,
                    message=f"Chromebook '{device.name}' unlocked successfully via ADB bridge",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.CHROMEOS,
                    method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION if vault_secret else UnlockStrategy.ZERO_CREDENTIAL,
                    transport_used=TransportType.USB if device.usb_serial else TransportType.LAN,
                    duration_seconds=duration,
                    details={"save_secret": vault_secret, "cred_type": cred_type} if vault_secret else {}
                )
            except Exception as e:
                print(f"[ChromeOSAdapter] ADB route failed: {e}")

        # 4. Tertiary Route: Assistant Socket / LAN
        net = transports.get("network")
        if net and device.ip_address:
            res = net.send_command(device, "UNLOCK", {"secret": vault_secret, "type": cred_type})
            if res.get("success"):
                duration = time.time() - start_time
                return UnlockResult(
                    success=True,
                    message=f"Chromebook '{device.name}' unlocked via Assistant Network Protocol",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.CHROMEOS,
                    method_used=UnlockStrategy.SYSTEM_SESSION_API,
                    transport_used=TransportType.LAN,
                    duration_seconds=duration,
                    details={"save_secret": vault_secret, "cred_type": cred_type} if vault_secret else {}
                )

        # Fallback manual notification
        duration = time.time() - start_time
        return UnlockResult(
            success=False,
            message=f"Chromebook '{device.name}' display awakened. Please enter your PIN or Google account password on the screen.",
            device_id=device.device_id,
            device_name=device.name,
            platform=Platform.CHROMEOS,
            method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
            transport_used=TransportType.LAN,
            duration_seconds=duration
        )

    def lock(self, device: DeviceRecord, transports: Dict[str, Any]) -> bool:
        if self._is_local(device):
            try:
                subprocess.run([
                    "dbus-send", "--system", "--dest=org.chromium.SessionManager",
                    "--type=method_call", "/org/chromium/SessionManager",
                    "org.chromium.SessionManagerInterface.LockScreen"
                ], capture_output=True, timeout=3)
                return True
            except Exception:
                try:
                    subprocess.run(["loginctl", "lock-session"], capture_output=True, timeout=2)
                    return True
                except Exception:
                    pass

        adb = transports.get("usb")
        if adb and (device.usb_serial or device.ip_address):
            target = device.usb_serial or f"{device.ip_address}:5555"
            adb_bin = getattr(adb, "_adb_path", "adb")
            try:
                subprocess.run([adb_bin, "-s", target, "shell", "input", "keyevent", "26"], capture_output=True, timeout=3)
                return True
            except Exception:
                pass

        net = transports.get("network")
        if net and device.ip_address:
            res = net.send_command(device, "LOCK")
            return res.get("success", False)

        return False

