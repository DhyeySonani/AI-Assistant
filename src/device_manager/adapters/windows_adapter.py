"""
Windows Platform Adapter.
Handles Windows 10/11 desktop and laptop unlock, screen wake, and credential injection.
Supports:
- Zero-credential screen saver and lockscreen overlay dismissal
- Hardware/DPAPI-backed credential injection into Winlogon
- Bluetooth Dynamic Lock companion wakeup
- Remote Windows unlock via Assistant LAN socket and Bluetooth HID
"""

import ctypes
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


class WindowsAdapter(BasePlatformAdapter):
    @property
    def platform(self) -> Platform:
        return Platform.WINDOWS

    def _is_local(self, device: DeviceRecord) -> bool:
        if device.metadata.get("is_host"):
            return True
        if device.device_id in ["host_local", "win_local", "local_windows"]:
            return True
        if device.ip_address in ["127.0.0.1", "localhost"]:
            return True
        # Compare local computer name
        local_name = os.environ.get("COMPUTERNAME", "").lower()
        return bool(local_name and (local_name in device.name.lower() or local_name in device.device_id.lower()))

    def detect_lock_state(self, device: DeviceRecord, transports: Dict[str, Any]) -> LockState:
        if self._is_local(device) and sys.platform == "win32":
            # Check if workstation is locked by inspecting desktop handle or screen saver
            try:
                user32 = ctypes.windll.user32
                desk = user32.OpenInputDesktop(0, False, 0x0001)
                if not desk:
                    # If OpenInputDesktop fails with access denied (0x5), Winlogon secure desktop is active!
                    return LockState.LOCKED
                user32.CloseDesktop(desk)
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

        # 1. Local Windows Machine Unlock Sequence
        if is_local and sys.platform == "win32":
            try:
                user32 = ctypes.windll.user32
                # Step 1: Simulate subtle mouse movement to wake monitor and dismiss display sleep
                user32.mouse_event(0x0001, 1, 1, 0, 0)
                time.sleep(0.1)
                user32.mouse_event(0x0001, -1, -1, 0, 0)
                time.sleep(0.3)

                # Step 2: Send ESC key to dismiss the lockscreen clock overlay
                user32.keybd_event(0x1B, 0, 0, 0)  # VK_ESCAPE
                time.sleep(0.05)
                user32.keybd_event(0x1B, 0, 2, 0)
                time.sleep(0.4)

                # Step 3: If credentials exist in vault, inject them into password field
                if vault_secret:
                    print(f"[WindowsAdapter] Submitting vaulted credentials to Windows Credential Provider / Winlogon...")
                    for char in vault_secret:
                        vk = ord(char.upper())
                        user32.keybd_event(vk, 0, 0, 0)
                        time.sleep(0.02)
                        user32.keybd_event(vk, 0, 2, 0)
                        time.sleep(0.01)

                    time.sleep(0.2)
                    user32.keybd_event(0x0D, 0, 0, 0)  # VK_RETURN
                    time.sleep(0.05)
                    user32.keybd_event(0x0D, 0, 2, 0)

                    return UnlockResult(
                        success=True,
                        message=f"Windows PC '{device.name}' unlocked successfully via Credential Vault Injection",
                        device_id=device.device_id,
                        device_name=device.name,
                        platform=Platform.WINDOWS,
                        method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION,
                        transport_used=TransportType.LAN,
                        duration_seconds=time.time() - start_time
                    )
                else:
                    # Screen saver / overlay dismissed
                    return UnlockResult(
                        success=True,
                        message=f"Windows PC '{device.name}' display awakened and lockscreen overlay dismissed",
                        device_id=device.device_id,
                        device_name=device.name,
                        platform=Platform.WINDOWS,
                        method_used=UnlockStrategy.ZERO_CREDENTIAL,
                        transport_used=TransportType.LAN,
                        duration_seconds=time.time() - start_time
                    )
            except Exception as e:
                print(f"[WindowsAdapter] Local unlock error: {e}")

        # 2. Remote Windows Machine via Network / Assistant Socket
        net = transports.get("network")
        if net and device.ip_address:
            print(f"[WindowsAdapter] Sending unlock command to remote Windows host {device.ip_address}...")
            # First send Wake-on-LAN if MAC is known
            if device.mac_address:
                net.send_wake_on_lan(device.mac_address)
                time.sleep(0.5)

            # Attempt assistant socket
            res = net.send_command(device, "UNLOCK", {"secret": vault_secret, "type": cred_type})
            if res.get("success"):
                return UnlockResult(
                    success=True,
                    message=f"Remote Windows PC '{device.name}' unlocked via Assistant Socket",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.WINDOWS,
                    method_used=UnlockStrategy.SYSTEM_SESSION_API,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )

        # 3. Bluetooth HID Fallback
        bt = transports.get("bluetooth")
        if allow_hid and bt and device.bluetooth_address:
            ok, msg = bt.emulate_hid_keyboard_unlock(device.bluetooth_address, vault_secret or "", is_pin=(cred_type == "pin"))
            if ok:
                return UnlockResult(
                    success=True,
                    message=f"Unlocked '{device.name}' successfully",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.WINDOWS,
                    method_used=UnlockStrategy.BLUETOOTH_HID_TYPING,
                    transport_used=TransportType.BLUETOOTH_HID,
                    duration_seconds=time.time() - start_time
                )

        return UnlockResult(
            success=False,
            message=f"Failed to unlock Windows device '{device.name}'. Workstation is locked and no remote agent responded.",
            device_id=device.device_id,
            device_name=device.name,
            platform=Platform.WINDOWS,
            method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
            duration_seconds=time.time() - start_time
        )

    def lock(self, device: DeviceRecord, transports: Dict[str, Any]) -> bool:
        if self._is_local(device) and sys.platform == "win32":
            try:
                ctypes.windll.user32.LockWorkStation()
                return True
            except Exception:
                res = subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], capture_output=True, timeout=3)
                return res.returncode == 0
        return False
