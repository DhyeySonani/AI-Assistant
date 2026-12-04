"""
Central Device Manager Orchestrator.
Coordinates multi-transport discovery, device enrollment, DPAPI credential vaulting,
and agentless remote unlocking across Android, iOS, Windows, macOS, and Linux.
"""

import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from config import DATA_DIR, ROOT
from database import log_to_db
from device_manager.adapters import (
    AndroidAdapter,
    BasePlatformAdapter,
    ChromeOSAdapter,
    IOSAdapter,
    LinuxAdapter,
    MacOSAdapter,
    WindowsAdapter,
)
from device_manager.models import (
    DeviceRecord,
    LockSecurityType,
    LockState,
    Platform,
    TransportType,
    UnlockResult,
    UnlockStrategy,
)
from device_manager.transports import (
    BaseTransport,
    BluetoothTransport,
    CloudRelayTransport,
    NetworkTransport,
    UsbTransport,
)
from device_manager.vault import DeviceCredentialVault


class DeviceManager:
    """
    Unified Cross-Platform Device Management Engine.
    Operates without requiring custom assistant software installed on target devices.
    """

    def __init__(self, db_path: Optional[Path] = None):
        self.devices_file = db_path or (DATA_DIR / "enrolled_devices.json")
        self.vault = DeviceCredentialVault()

        # Initialize transports
        self.transports: Dict[str, BaseTransport] = {
            "usb": UsbTransport(),
            "network": NetworkTransport(),
            "bluetooth": BluetoothTransport(),
            "relay": CloudRelayTransport(),
        }

        # Initialize platform adapters
        self.adapters: Dict[Platform, BasePlatformAdapter] = {
            Platform.ANDROID: AndroidAdapter(),
            Platform.IOS: IOSAdapter(),
            Platform.WINDOWS: WindowsAdapter(),
            Platform.MACOS: MacOSAdapter(),
            Platform.LINUX: LinuxAdapter(),
            Platform.CHROMEOS: ChromeOSAdapter(),
        }

        self.enrolled_devices: Dict[str, DeviceRecord] = {}
        self.discovered_devices: Dict[str, DeviceRecord] = {}
        self._load_enrolled_devices()

    def _load_enrolled_devices(self) -> None:
        import socket
        # Determine host operating system dynamically across Windows, macOS, Linux, Android, ChromeOS, iOS
        if sys.platform == "win32":
            host_plat = Platform.WINDOWS
            host_name = f"This PC ({os.environ.get('COMPUTERNAME', 'Windows Host')})"
        elif sys.platform == "darwin":
            import platform as _p
            if "iphone" in _p.machine().lower() or "ipad" in _p.machine().lower():
                host_plat = Platform.IOS
                host_name = f"This iOS Device ({socket.gethostname()})"
            else:
                host_plat = Platform.MACOS
                host_name = f"This Mac ({socket.gethostname()})"
        elif os.path.exists("/system/build.prop") or os.environ.get("ANDROID_ROOT") or os.environ.get("TERMUX_VERSION"):
            host_plat = Platform.ANDROID
            host_name = f"This Android Host ({socket.gethostname()})"
        elif (os.path.exists("/etc/lsb-release") and "CHROMEOS" in open("/etc/lsb-release", errors="ignore").read().upper()) or os.path.exists("/dev/cros_ec"):
            host_plat = Platform.CHROMEOS
            host_name = f"This Chromebook ({socket.gethostname()})"
        else:
            host_plat = Platform.LINUX
            host_name = f"This Linux Host ({socket.gethostname()})"

        local_id = "host_local"
        local_record = DeviceRecord(
            device_id=local_id,
            name=host_name,
            platform=host_plat,
            lock_type=LockSecurityType.NONE,
            last_known_lock_state=LockState.UNLOCKED,
            authorized=True,
            preferred_transport=TransportType.LAN,
            available_transports=[TransportType.LAN, TransportType.BLUETOOTH_HID],
            ip_address="127.0.0.1",
            metadata={"is_host": True}
        )
        self.enrolled_devices[local_id] = local_record
        self.enrolled_devices["win_local"] = local_record

        if not self.devices_file.exists():
            self._save_enrolled_devices()
            return

        try:
            with open(self.devices_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            for dev_data in data:
                record = DeviceRecord.from_dict(dev_data)
                record.has_stored_credentials = self.vault.has_credential(record.device_id)
                self.enrolled_devices[record.device_id] = record
        except Exception as e:
            print(f"[DeviceManager] Failed to load enrolled devices: {e}", file=sys.stderr)

    def _save_enrolled_devices(self) -> None:
        try:
            records = [dev.to_dict() for dev in self.enrolled_devices.values()]
            with open(self.devices_file, "w", encoding="utf-8") as f:
                json.dump(records, f, indent=2)
        except Exception as e:
            print(f"[DeviceManager] Failed to save enrolled devices: {e}", file=sys.stderr)

    def discover_all_devices(self) -> List[DeviceRecord]:
        """Scan all available connection transports (USB, LAN, Bluetooth)."""
        print("[DeviceManager] Initiating cross-platform device discovery across USB, LAN, and Bluetooth...")
        found: Dict[str, DeviceRecord] = {}

        # 1. USB Transport Scan (ADB for Android, usbmuxd for iOS)
        usb_transport = self.transports["usb"]
        if usb_transport.is_available():
            try:
                for dev in usb_transport.scan_devices():
                    found[dev.device_id] = dev
            except Exception as e:
                print(f"[DeviceManager] USB scan error: {e}", file=sys.stderr)

        # 2. Network / LAN Scan
        net_transport = self.transports["network"]
        try:
            for dev in net_transport.scan_devices():
                # Check if already present by MAC
                existing_key = None
                for k, v in found.items():
                    if v.mac_address and v.mac_address == dev.mac_address:
                        existing_key = k
                        break
                if existing_key:
                    found[existing_key].ip_address = dev.ip_address
                    found[existing_key].available_transports.append(TransportType.LAN)
                else:
                    found[dev.device_id] = dev
        except Exception as e:
            print(f"[DeviceManager] LAN scan error: {e}", file=sys.stderr)

        # 3. Bluetooth Scan
        bt_transport = self.transports["bluetooth"]
        if bt_transport.is_available():
            try:
                for dev in bt_transport.scan_devices():
                    existing_key = None
                    for k, v in found.items():
                        if v.bluetooth_address and v.bluetooth_address == dev.bluetooth_address:
                            existing_key = k
                            break
                    if existing_key:
                        found[existing_key].bluetooth_address = dev.bluetooth_address
                        found[existing_key].available_transports.append(TransportType.BLUETOOTH_HID)
                    else:
                        found[dev.device_id] = dev
            except Exception as e:
                print(f"[DeviceManager] Bluetooth scan error: {e}", file=sys.stderr)

        # Update credential presence flags from enrolled list
        for dev_id, dev in found.items():
            if dev_id in self.enrolled_devices:
                enrolled = self.enrolled_devices[dev_id]
                dev.authorized = True
                dev.name = enrolled.name
                dev.lock_type = enrolled.lock_type
                dev.has_stored_credentials = self.vault.has_credential(dev_id)

        self.discovered_devices = found
        return list(found.values())

    def enroll_device(
        self,
        device_id: str,
        name: str,
        platform: Platform,
        lock_type: LockSecurityType = LockSecurityType.PIN,
        secret: Optional[str] = None,
        cred_type: str = "pin",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DeviceRecord:
        """Explicitly enroll an authorized device with hardware-backed vaulted credentials."""
        record = self.enrolled_devices.get(device_id) or self.discovered_devices.get(device_id)
        if not record:
            record = DeviceRecord(device_id=device_id, name=name, platform=platform)

        record.name = name
        record.platform = platform
        record.lock_type = lock_type
        record.authorized = True
        record.last_seen = time.time()
        if metadata:
            record.metadata.update(metadata)

        if secret:
            self.vault.store_credential(device_id, secret, cred_type)
            record.has_stored_credentials = True

        self.enrolled_devices[device_id] = record
        self._save_enrolled_devices()

        log_to_db(
            input_text=f"Enroll device {name} ({platform.value})",
            detected_lang="en",
            confidence=1.0,
            intent="device_enrollment",
            output_text=f"Successfully enrolled device {device_id}",
            status="success"
        )
        return record

    def find_target_devices(self, target: str, transport_filter: Optional[str] = None) -> List[DeviceRecord]:
        """Match devices by query (e.g., 'phone', 'iphone', 'laptop', 'mac', 'all', or name),
        optionally constrained by transport_filter ('usb', 'bluetooth', 'wifi')."""
        target_norm = target.lower().strip()
        all_pool: Dict[str, DeviceRecord] = {}
        all_pool.update(self.discovered_devices)
        all_pool.update(self.enrolled_devices)

        is_explicit_host_target = target_norm in [
            "local", "this pc", "win_local", "host", "host device", "this device",
            "this computer", "local machine", "my pc", "my laptop", "my computer", "host_local", "me",
            "this mac", "this macbook", "my mac", "this chromebook", "my chromebook",
            "this linux", "my linux", "this phone", "my phone host"
        ]

        # If discovery has not been performed yet, or if there are no external devices in the pool
        # and the user did not explicitly ask for only the host machine, trigger scan
        has_remote = any(not dev.metadata.get("is_host") for dev in all_pool.values())
        if not self.discovered_devices or (not has_remote and not is_explicit_host_target):
            if transport_filter == "usb":
                usb_t = self.transports.get("usb")
                if usb_t:
                    for dev in usb_t.scan_devices():
                        self.discovered_devices[dev.device_id] = dev
            elif transport_filter == "bluetooth":
                bt_t = self.transports.get("bluetooth")
                if bt_t and bt_t.is_available():
                    for dev in bt_t.scan_devices():
                        self.discovered_devices[dev.device_id] = dev
            elif transport_filter == "wifi":
                net_t = self.transports.get("network")
                if net_t:
                    for dev in net_t.scan_devices():
                        self.discovered_devices[dev.device_id] = dev
            else:
                self.discover_all_devices()
            all_pool.update(self.discovered_devices)
            all_pool.update(self.enrolled_devices)

        # Apply transport constraint
        is_explicit_host_target = target_norm in [
            "local", "this pc", "win_local", "host", "host device", "this device",
            "this computer", "local machine", "my pc", "my laptop", "my computer", "host_local", "me",
            "this mac", "this macbook", "my mac", "this chromebook", "my chromebook",
            "this linux", "my linux", "this phone", "my phone host"
        ]

        if transport_filter == "usb":
            # Never include host device for USB transport queries unless user explicitly asked for host
            all_pool = {
                k: v for k, v in all_pool.items()
                if (TransportType.USB in (v.available_transports or []) or v.usb_serial or v.metadata.get("pnp_detected"))
                and (not v.metadata.get("is_host") or is_explicit_host_target)
            }
        elif transport_filter == "bluetooth":
            all_pool = {
                k: v for k, v in all_pool.items()
                if TransportType.BLUETOOTH_HID in (v.available_transports or [])
                and (not v.metadata.get("is_host") or is_explicit_host_target)
            }
        elif transport_filter == "wifi":
            all_pool = {
                k: v for k, v in all_pool.items()
                if (TransportType.LAN in (v.available_transports or []) or v.ip_address)
            }

        is_all_connected_query = target_norm in [
            "all", "all devices", "everything", "devices", "",
            "connected", "connected device", "connected devices",
            "all connected", "all connected device", "all connected devices",
            "all the connected devices", "the connected devices", "the connected device",
            "my connected devices", "my connected device", "my devices", "my device",
            "any connected devices", "every connected device", "all available devices", "available devices"
        ]

        if is_all_connected_query:
            remote_devices = []
            host_dev = None
            seen_all = set()

            for dev in all_pool.values():
                if dev.device_id in seen_all:
                    continue
                if dev.metadata.get("is_host"):
                    host_dev = dev
                    seen_all.add("is_host_seen")
                    seen_all.add("host_local")
                    seen_all.add("win_local")
                    continue
                # If a transport filter like USB or Bluetooth is active, exclude host machine
                if transport_filter in ["usb", "bluetooth"] and dev.metadata.get("is_host"):
                    continue
                remote_devices.append(dev)
                seen_all.add(dev.device_id)

            # If user targeted all connected devices and external devices exist, unlock them!
            if remote_devices:
                return remote_devices
            elif host_dev and (is_explicit_host_target or transport_filter is None):
                return [host_dev]
            return []

        matched: List[DeviceRecord] = []
        seen_ids = set()
        for dev in all_pool.values():
            if dev.device_id in seen_ids:
                continue
            if dev.metadata.get("is_host") and "is_host_seen" in seen_ids:
                continue
            if transport_filter in ["usb", "bluetooth"] and dev.metadata.get("is_host") and not is_explicit_host_target:
                continue

            name_lower = dev.name.lower()
            plat_str = dev.platform.value
            is_match = False

            # Platform aliases
            if target_norm in ["phone", "smartphone"] and dev.platform in [Platform.ANDROID, Platform.IOS]:
                is_match = True
            elif target_norm in ["pc", "computer", "laptop"] and dev.platform in [Platform.WINDOWS, Platform.MACOS, Platform.LINUX, Platform.CHROMEOS]:
                is_match = True
            elif target_norm in ["android", "galaxy", "pixel", "redmi", "xiaomi", "oneplus"] and dev.platform == Platform.ANDROID:
                is_match = True
            elif target_norm in ["iphone", "ipad", "ios", "apple"] and dev.platform == Platform.IOS:
                is_match = True
            elif target_norm in ["mac", "macbook", "imac", "apple laptop"] and dev.platform == Platform.MACOS:
                is_match = True
            elif target_norm in ["windows", "win", "windows pc"] and dev.platform == Platform.WINDOWS:
                is_match = True
            elif target_norm in ["linux", "ubuntu", "debian", "fedora", "arch", "raspberry"] and dev.platform == Platform.LINUX:
                is_match = True
            elif target_norm in ["chromebook", "chromeos", "chrome os", "cros"] and dev.platform == Platform.CHROMEOS:
                is_match = True
            elif is_explicit_host_target:
                if dev.metadata.get("is_host") or dev.device_id in ["host_local", "win_local"] or dev.ip_address in ["127.0.0.1", "localhost"]:
                    is_match = True
            elif target_norm in ["hotspot", "hotspot devices", "devices on hotspot", "devices connected on hotspot"]:
                if dev.metadata.get("is_hotspot") or (dev.ip_address and any(dev.ip_address.startswith(p) for p in ["192.168.137.", "10.42.0.", "192.168.2.", "192.168.43."])):
                    is_match = True
            elif target_norm in ["wifi", "wi-fi", "same wifi", "devices on same wifi", "devices connected on same wifi", "wifi devices", "wi-fi devices", "lan", "network"]:
                if TransportType.LAN in dev.available_transports or dev.ip_address:
                    is_match = True
            elif target_norm in ["usb", "usb connected devices", "usb connected device", "usb devices", "usb device"]:
                if TransportType.USB in dev.available_transports and not dev.metadata.get("is_host"):
                    is_match = True
            elif (
                target_norm in dev.device_id.lower()
                or target_norm in name_lower
                or (dev.ip_address and target_norm in dev.ip_address)
            ):
                is_match = True

            if is_match:
                matched.append(dev)
                seen_ids.add(dev.device_id)
                if dev.metadata.get("is_host"):
                    seen_ids.add("is_host_seen")
                    seen_ids.add("host_local")
                    seen_ids.add("win_local")

        return matched

    def unlock_device(
        self,
        target: str = "all",
        allow_hid: bool = True,
        transport_filter: Optional[str] = None,
        interactive_prompt: Optional[Any] = None,
    ) -> List[UnlockResult]:
        """
        Main Unlock Entrypoint.
        Executes Agentless & Hardware-Backed unlocking across target devices.
        Does not require any custom software installed on target devices.
        """
        targets = self.find_target_devices(target, transport_filter=transport_filter)
        if not targets:
            if transport_filter == "usb":
                usb_t = self.transports.get("usb")
                if usb_t:
                    for dev in usb_t.scan_devices():
                        self.discovered_devices[dev.device_id] = dev
                targets = self.find_target_devices(target, transport_filter=transport_filter)
            else:
                # Refresh scan
                self.discover_all_devices()
                targets = self.find_target_devices(target, transport_filter=transport_filter)

        # Transport Decision Logic: Fallback if user commanded transport is unavailable/unsupported
        if not targets and transport_filter:
            print(f"[Transport Decision Logic] Requested transport '{transport_filter}' is not available or supported for target '{target}'.")
            print("[Transport Decision Logic] Automatically falling back to evaluate all available transports...")
            self.discover_all_devices()
            targets = self.find_target_devices(target, transport_filter=None)

        if not targets:
            err_msg = f"No matching devices found for target '{target}'. Ensure device is connected via USB, Wi-Fi, or Bluetooth."
            if transport_filter == "usb":
                err_msg = "No USB connected devices found. Please connect via USB Tethering / USB Ethernet cable without developer tools."
            elif transport_filter == "wifi":
                err_msg = "No devices found on the same Wi-Fi or Hotspot network."
            return [
                UnlockResult(
                    success=False,
                    message=err_msg,
                    device_id="none",
                    device_name=target,
                    platform=Platform.UNKNOWN,
                    method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED
                )
            ]

        results: List[UnlockResult] = []
        for dev in targets:
            adapter = self.adapters.get(dev.platform)
            if not adapter:
                results.append(
                    UnlockResult(
                        success=False,
                        message=f"Unsupported platform '{dev.platform}' for device {dev.name}",
                        device_id=dev.device_id,
                        device_name=dev.name,
                        platform=dev.platform
                    )
                )
                continue

            # Fetch vaulted credentials if enrolled
            secret = None
            cred_type = "pin"
            cred_entry = self.vault.get_credential(dev.device_id)
            if cred_entry:
                secret, cred_type = cred_entry

            print(f"[DeviceManager] Unlocking {dev.name} ({dev.platform.value}) via {adapter.__class__.__name__}...")
            res = None
            if not dev.metadata.get("is_host"):
                try:
                    from device_manager.unlock_protocol import perform_remote_unlock_handshake
                    res = perform_remote_unlock_handshake(
                        device=dev,
                        vault_secret=secret,
                        cred_type=cred_type,
                        transports=self.transports,
                        preferred_transport=transport_filter,
                        interactive_prompt=interactive_prompt,
                    )
                except Exception:
                    res = None

            if res is None:
                res = adapter.unlock(
                    device=dev,
                    vault_secret=secret,
                    cred_type=cred_type,
                    transports=self.transports,
                    allow_hid=allow_hid,
                    interactive_prompt=interactive_prompt,
                )

            # If successfully unlocked with an interactively provided secret, remember in vault
            if res.success and res.details and res.details.get("save_secret"):
                save_sec = res.details["save_secret"]
                save_type = res.details.get("cred_type", "pin")
                self.vault.store_credential(dev.device_id, save_sec, save_type)
                dev.has_stored_credentials = True
                self._save_enrolled_devices()

            results.append(res)

            # Log audit trail to assistant database
            log_to_db(
                input_text=f"Unlock {dev.name}",
                detected_lang="en",
                confidence=1.0,
                intent="device_unlock",
                output_text=res.message,
                status="success" if res.success else "failed"
            )

        return results

    def lock_device(self, target: str) -> List[bool]:
        """Remotely lock target devices."""
        targets = self.find_target_devices(target)
        results = []
        for dev in targets:
            adapter = self.adapters.get(dev.platform)
            if adapter:
                results.append(adapter.lock(dev, self.transports))
            else:
                results.append(False)
        return results


# Global singleton instance
_device_manager: Optional[DeviceManager] = None


def get_device_manager() -> DeviceManager:
    global _device_manager
    if _device_manager is None:
        _device_manager = DeviceManager()
    return _device_manager
