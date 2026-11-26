"""
Device Manager Subsystem.
Cross-Platform Device Management, Enrollment, and Agentless Remote Unlocking
supporting Android, iOS, Windows, macOS, and Linux across USB, LAN, Bluetooth, and WAN.
"""

import os
import shutil

# Ensure ADB directory is automatically added to system PATH if not already present
try:
    if not shutil.which("adb"):
        from device_manager.transports.usb_transport import UsbTransport
        _adb_bin = UsbTransport()._find_adb_path()
        if _adb_bin != "adb" and os.path.isfile(_adb_bin):
            _adb_dir = os.path.dirname(_adb_bin)
            if _adb_dir not in os.environ.get("PATH", ""):
                os.environ["PATH"] = _adb_dir + os.pathsep + os.environ.get("PATH", "")
except Exception:
    pass

from device_manager.models import (
    DeviceRecord,
    LockSecurityType,
    LockState,
    Platform,
    TransportType,
    UnlockResult,
    UnlockStrategy,
)
from device_manager.vault import DeviceCredentialVault
from device_manager.manager import DeviceManager, get_device_manager

__all__ = [
    "DeviceManager",
    "get_device_manager",
    "DeviceRecord",
    "DeviceCredentialVault",
    "Platform",
    "TransportType",
    "LockSecurityType",
    "LockState",
    "UnlockStrategy",
    "UnlockResult",
]
