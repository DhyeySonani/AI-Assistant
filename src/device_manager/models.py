"""
Data models and enumerations for Cross-Platform Device Management and Remote Unlocking.
Supports Android, iOS, Windows, macOS, and Linux across USB, LAN, Bluetooth, and WAN.
"""

from dataclasses import dataclass, field
from enum import Enum
import time
from typing import Any, Dict, List, Optional


class Platform(str, Enum):
    ANDROID = "android"
    IOS = "ios"
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"
    CHROMEOS = "chromeos"
    UNKNOWN = "unknown"

    @classmethod
    def from_string(cls, val: str) -> "Platform":
        if not val:
            return cls.UNKNOWN
        val = val.lower().strip()
        # 1. Check specific operating systems first
        if any(k in val for k in ["chromebook", "chromeos", "chrome os", "cros"]):
            return cls.CHROMEOS
        if any(k in val for k in ["iphone", "ipad", "ipod", "apple watch", "ios"]):
            return cls.IOS
        if any(k in val for k in ["android", "galaxy", "pixel", "redmi", "xiaomi", "oneplus"]):
            return cls.ANDROID
        if any(k in val for k in ["macos", "darwin", "macbook", "imac", "mac mini", "mac studio", "mac pro", "mac"]):
            return cls.MACOS
        if any(k in val for k in ["linux", "ubuntu", "debian", "fedora", "arch", "raspberry", "kali", "mint", "centos", "rhel"]):
            return cls.LINUX
        if any(k in val for k in ["windows", "win32", "surface", "win10", "win11"]):
            return cls.WINDOWS
        # 2. Fall back to generic device categories
        if any(k in val for k in ["phone", "mobile", "smartphone"]):
            return cls.ANDROID
        if any(k in val for k in ["pc", "laptop", "desktop"]):
            return cls.WINDOWS
        return cls.UNKNOWN


class TransportType(str, Enum):
    USB = "usb"
    LAN = "lan"
    BLUETOOTH_BLE = "bluetooth_ble"
    BLUETOOTH_RFCOMM = "bluetooth_rfcomm"
    BLUETOOTH_HID = "bluetooth_hid"
    CLOUD_RELAY = "cloud_relay"


class LockState(str, Enum):
    UNLOCKED = "unlocked"
    LOCKED = "locked"
    SCREEN_OFF = "screen_off"
    UNKNOWN = "unknown"


class LockSecurityType(str, Enum):
    NONE = "none"               # Swipe only or screen saver without password
    PIN = "pin"                 # Numeric PIN
    PASSWORD = "password"       # Alphanumeric Password
    PATTERN = "pattern"         # Grid pattern (Android)
    BIOMETRIC = "biometric"     # Fingerprint / Face ID / Windows Hello
    HARDWARE_TOKEN = "hardware" # YubiKey, Smart Card, FIDO2
    UNKNOWN = "unknown"


class UnlockStrategy(str, Enum):
    ZERO_CREDENTIAL = "zero_credential"
    VAULT_CREDENTIAL_INJECTION = "vault_credential_injection"
    INTERACTIVE_CREDENTIAL_PROMPT = "interactive_credential_prompt"
    BIOMETRIC_DEVICE_FALLBACK = "biometric_device_fallback"
    BLUETOOTH_HID_TYPING = "bluetooth_hid_typing"
    USB_AOA_HID = "usb_aoa_hid"
    TRUSTED_PROXIMITY = "trusted_proximity"
    SYSTEM_SESSION_API = "system_session_api"
    MDM_COMMAND = "mdm_command"
    WAKE_ON_LAN_ONLY = "wake_on_lan_only"
    MANUAL_PROMPT_REQUIRED = "manual_prompt_required"


@dataclass
class DeviceRecord:
    device_id: str                      # Unique hardware identifier (Serial, MAC, UUID)
    name: str                           # User-friendly name ("Dhyey's iPhone", "Work PC")
    platform: Platform = Platform.UNKNOWN
    lock_type: LockSecurityType = LockSecurityType.UNKNOWN
    last_known_lock_state: LockState = LockState.UNKNOWN
    authorized: bool = False            # Explicit owner enrollment flag
    has_stored_credentials: bool = False
    preferred_transport: Optional[TransportType] = None
    available_transports: List[TransportType] = field(default_factory=list)
    ip_address: Optional[str] = None
    mac_address: Optional[str] = None
    usb_serial: Optional[str] = None
    bluetooth_address: Optional[str] = None
    last_seen: float = field(default_factory=time.time)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device_id": self.device_id,
            "name": self.name,
            "platform": self.platform.value,
            "lock_type": self.lock_type.value,
            "last_known_lock_state": self.last_known_lock_state.value,
            "authorized": self.authorized,
            "has_stored_credentials": self.has_stored_credentials,
            "preferred_transport": self.preferred_transport.value if self.preferred_transport else None,
            "available_transports": [t.value for t in self.available_transports],
            "ip_address": self.ip_address,
            "mac_address": self.mac_address,
            "usb_serial": self.usb_serial,
            "bluetooth_address": self.bluetooth_address,
            "last_seen": self.last_seen,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DeviceRecord":
        return cls(
            device_id=data["device_id"],
            name=data.get("name", "Unknown Device"),
            platform=Platform(data.get("platform", Platform.UNKNOWN.value)),
            lock_type=LockSecurityType(data.get("lock_type", LockSecurityType.UNKNOWN.value)),
            last_known_lock_state=LockState(data.get("last_known_lock_state", LockState.UNKNOWN.value)),
            authorized=data.get("authorized", False),
            has_stored_credentials=data.get("has_stored_credentials", False),
            preferred_transport=TransportType(data["preferred_transport"]) if data.get("preferred_transport") else None,
            available_transports=[TransportType(t) for t in data.get("available_transports", [])],
            ip_address=data.get("ip_address"),
            mac_address=data.get("mac_address"),
            usb_serial=data.get("usb_serial"),
            bluetooth_address=data.get("bluetooth_address"),
            last_seen=data.get("last_seen", time.time()),
            metadata=data.get("metadata", {}),
        )


@dataclass
class UnlockResult:
    success: bool
    message: str
    device_id: str
    device_name: str
    platform: Platform
    method_used: Optional[UnlockStrategy] = None
    transport_used: Optional[TransportType] = None
    duration_seconds: float = 0.0
    details: Dict[str, Any] = field(default_factory=dict)
