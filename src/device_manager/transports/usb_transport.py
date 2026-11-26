"""
USB Transport for Device Management.
Supports:
- Android: ADB (Android Debug Bridge) over USB with RSA keypair authentication.
- iOS: usbmuxd (USB Multiplexor) over Apple Lockdown protocol / ideviceinfo / pymobiledevice3.
- Desktop / Embedded: Direct USB interface detection.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from device_manager.models import DeviceRecord, LockSecurityType, LockState, Platform, TransportType
from device_manager.transports.base import BaseTransport


def kill_adb_server(adb_path: Optional[str] = None) -> bool:
    """Terminate the background ADB server daemon across platforms to release system resources."""
    if not adb_path:
        try:
            adb_path = UsbTransport()._adb_path
        except Exception:
            adb_path = "adb"
    try:
        subprocess.run([adb_path, "kill-server"], capture_output=True, timeout=4)
    except Exception:
        pass

    # Ensure no lingering adb daemon process remains in background across Windows, macOS, Linux
    try:
        import psutil
        for p in psutil.process_iter(["name"]):
            name = (p.info.get("name") or "").lower()
            if name in ("adb", "adb.exe"):
                try:
                    p.kill()
                except Exception:
                    pass
    except Exception:
        pass
    return True


class UsbTransport(BaseTransport):
    # Known mobile USB Vendor IDs
    KNOWN_MOBILE_VIDS: Dict[str, str] = {
        "2717": "Xiaomi/Redmi",
        "04e8": "Samsung",
        "18d1": "Google",
        "05ac": "Apple",
        "0fce": "Sony",
        "2d95": "OnePlus",
        "04da": "Panasonic",
        "19d2": "ZTE",
        "12d1": "Huawei",
        "04c5": "Fujitsu",
    }

    def __init__(self):
        self._adb_path: str = self._find_adb_path()

    def kill_server(self) -> bool:
        """Terminate the background ADB server daemon to conserve CPU, memory, and USB endpoints."""
        try:
            res = subprocess.run([self._adb_path, "kill-server"], capture_output=True, timeout=5)
            return res.returncode == 0
        except Exception:
            return False

    def _find_adb_path(self) -> str:
        """Auto-detect the ADB executable path.

        Searches PATH first, then known installation locations across
        Windows, Linux, macOS, and Termux (Android). Falls back to the
        bare string "adb" if no executable is found.
        """
        # 1. Search PATH first (fastest, most reliable)
        found = shutil.which("adb")
        if found:
            return found

        # 2. Known fixed locations per platform
        candidates: List[str] = []

        if sys.platform == "win32":
            local_app = os.environ.get("LOCALAPPDATA", "")
            app_data = os.environ.get("APPDATA", "")
            candidates = [
                r"C:\Program Files\DroidCam\Client\data\obs-plugins\droidcam-obs\adb\adb.exe",
                os.path.join(local_app, "Android", "Sdk", "platform-tools", "adb.exe"),
                os.path.join(
                    app_data,
                    "npm",
                    "node_modules",
                    "expo-cli",
                    "node_modules",
                    "xdl",
                    "binaries",
                    "windows",
                    "adb",
                    "adb.exe",
                ),
            ]
        elif sys.platform == "darwin":
            candidates = [
                "/opt/homebrew/bin/adb",
                "/usr/local/bin/adb",
                os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
            ]
        else:
            # Linux / ChromeOS (Crostini) / Android (Termux)
            candidates = [
                "/usr/bin/adb",
                "/usr/local/bin/adb",
                "/home/linuxbrew/.linuxbrew/bin/adb",
                os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
                "/data/data/com.termux/files/usr/bin/adb",
                "/system/bin/adb",
                "/system/xbin/adb",
            ]

        for path in candidates:
            if path and os.path.isfile(path):
                adb_dir = os.path.dirname(path)
                if adb_dir not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = adb_dir + os.pathsep + os.environ.get("PATH", "")
                return path

        # 3. Fallback — let the OS resolve it at runtime
        return "adb"

    @property
    def transport_type(self) -> TransportType:
        return TransportType.USB

    def is_available(self) -> bool:
        """Return True if ADB was located (not just the bare fallback) or usbmuxd is running.

        Even when ADB reports no connected devices the transport is still
        considered available as long as the binary exists.
        """
        # If we found a real path (not the bare "adb" fallback) the transport is available
        adb_found = self._adb_path != "adb" or self._has_adb()
        return adb_found or self._has_usbmuxd()

    def _has_adb(self) -> bool:
        """Verify that the ADB binary at _adb_path is executable and responsive."""
        try:
            res = subprocess.run(
                [self._adb_path, "version"],
                capture_output=True,
                text=True,
                timeout=4,
            )
            return res.returncode == 0
        except Exception:
            return False

    def _has_usbmuxd(self) -> bool:
        """Check if usbmuxd TCP port 27015 is listening locally (standard on Windows/macOS/Linux)."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.5)
            res = s.connect_ex(("127.0.0.1", 27015))
            s.close()
            return res == 0
        except Exception:
            return False

    def scan_devices(self) -> List[DeviceRecord]:
        """Scan for all USB-connected devices across ADB (Android), iOS, RNDIS, and hardware bus across all host OSes."""
        devices: List[DeviceRecord] = []
        try:
            devices.extend(self._scan_adb_devices())
            devices.extend(self._scan_ios_usb_devices())

            # If devices were already detected via direct ADB or iOS protocols, return them
            if devices:
                return devices

            # Always scan RNDIS / tethering across Windows, Linux, macOS, Android, ChromeOS
            devices.extend(self._scan_rndis_devices())
            if devices:
                return devices

            # Host-native hardware USB enumeration fallback
            if sys.platform == "win32":
                devices.extend(self._scan_pnp_mobile_devices())
            elif sys.platform == "darwin":
                devices.extend(self._scan_macos_usb_devices())
            else:
                # Linux, ChromeOS, and Android (Termux)
                devices.extend(self._scan_linux_usb_devices())

            return devices
        except Exception:
            return devices

    def _scan_adb_devices(self) -> List[DeviceRecord]:
        """Enumerate Android devices visible to ADB over USB."""
        devices: List[DeviceRecord] = []
        if not self._has_adb():
            return devices

        try:
            res = subprocess.run(
                [self._adb_path, "devices", "-l"],
                capture_output=True,
                text=True,
                timeout=12,
            )
            if res.returncode != 0:
                return devices

            lines = res.stdout.strip().splitlines()
            for line in lines:
                line = line.strip()
                if not line or line.startswith("*") or "daemon" in line.lower() or "list of devices" in line.lower():
                    continue
                parts = line.split()
                if len(parts) < 2:
                    continue

                serial = parts[0]
                status = parts[1]

                # Extract model / device name
                model_match = re.search(r"model:(\S+)", line)
                model_name = model_match.group(1).replace("_", " ") if model_match else serial

                is_authorized = status == "device"
                record = DeviceRecord(
                    device_id=f"adb_{serial}",
                    name=f"Android ({model_name})",
                    platform=Platform.ANDROID,
                    lock_type=LockSecurityType.UNKNOWN,
                    last_known_lock_state=LockState.UNKNOWN,
                    authorized=is_authorized,
                    preferred_transport=TransportType.USB,
                    available_transports=[TransportType.USB],
                    usb_serial=serial,
                    metadata={"adb_status": status, "model": model_name, "raw_info": line},
                )
                devices.append(record)
        except Exception as e:
            print(f"[UsbTransport] Error scanning ADB devices: {e}", file=sys.stderr)

        return devices

    def _scan_ios_usb_devices(self) -> List[DeviceRecord]:
        """Enumerate Apple devices connected over USB via libimobiledevice or usbmuxd."""
        devices: List[DeviceRecord] = []

        # Check idevice_id or ideviceinfo if installed
        try:
            res = subprocess.run(["idevice_id", "-l"], capture_output=True, text=True, timeout=3)
            if res.returncode == 0:
                for udid in res.stdout.strip().splitlines():
                    udid = udid.strip()
                    if udid:
                        record = DeviceRecord(
                            device_id=f"ios_{udid}",
                            name=f"Apple Device ({udid[:8]}...)",
                            platform=Platform.IOS,
                            lock_type=LockSecurityType.PIN,
                            last_known_lock_state=LockState.LOCKED,
                            authorized=True,
                            preferred_transport=TransportType.USB,
                            available_transports=[TransportType.USB],
                            usb_serial=udid,
                            metadata={"udid": udid, "type": "ios_usbmuxd"},
                        )
                        devices.append(record)
                return devices
        except Exception:
            pass

        # Check usbmuxd socket directly if port 27015 is open
        if self._has_usbmuxd():
            # Standard Apple Mobile Device detection
            record = DeviceRecord(
                device_id="ios_usbmuxd_connected",
                name="Apple iPhone/iPad (USB Mux)",
                platform=Platform.IOS,
                lock_type=LockSecurityType.PIN,
                last_known_lock_state=LockState.LOCKED,
                authorized=True,
                preferred_transport=TransportType.USB,
                available_transports=[TransportType.USB],
                metadata={"usbmux_port": 27015},
            )
            devices.append(record)

        return devices

    def _scan_rndis_devices(self) -> List[DeviceRecord]:
        """Detect Android phones connected via USB tethering (RNDIS) across Windows, Linux, macOS, and ChromeOS."""
        devices: List[DeviceRecord] = []
        if sys.platform != "win32":
            try:
                if sys.platform == "darwin":
                    res = subprocess.run(["netstat", "-rn", "-f", "inet"], capture_output=True, text=True, timeout=3)
                    for line in res.stdout.splitlines():
                        if "default" in line and "en" in line:
                            parts = line.split()
                            if len(parts) >= 2:
                                gw_ip = parts[1]
                                try:
                                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                                    s.settimeout(0.3)
                                    if s.connect_ex((gw_ip, 5555)) == 0:
                                        s.close()
                                        devices.append(DeviceRecord(
                                            device_id=f"rndis_{gw_ip.replace('.', '_')}",
                                            name="Android Device (USB Tethering)",
                                            platform=Platform.ANDROID,
                                            authorized=True,
                                            ip_address=gw_ip,
                                            available_transports=[TransportType.USB, TransportType.LAN],
                                            metadata={"connection_mode": "USB Tethering"}
                                        ))
                                except Exception:
                                    pass
                else:
                    # Linux / ChromeOS
                    res = subprocess.run(["ip", "route", "show"], capture_output=True, text=True, timeout=3)
                    for line in res.stdout.splitlines():
                        if "default via" in line and any(iface in line for iface in ["usb", "rndis", "enx"]):
                            match = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", line)
                            if match:
                                gw_ip = match.group(1)
                                devices.append(DeviceRecord(
                                    device_id=f"rndis_{gw_ip.replace('.', '_')}",
                                    name="Android Device (USB Tethering)",
                                    platform=Platform.ANDROID,
                                    authorized=True,
                                    ip_address=gw_ip,
                                    available_transports=[TransportType.USB, TransportType.LAN],
                                    metadata={"connection_mode": "USB Tethering"}
                                ))
            except Exception:
                pass
            return devices

        ps_list_adapters = (
            "Get-NetAdapter | Where-Object { "
            "$_.InterfaceDescription -like '*NDIS*' -or "
            "$_.InterfaceDescription -like '*Remote NDIS*' -or "
            "$_.InterfaceDescription -like '*RNDIS*' -or "
            "$_.InterfaceDescription -like '*Android*' "
            "} | Select-Object Name,InterfaceDescription,Status | ConvertTo-Json"
        )

        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_list_adapters],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return devices

            raw = res.stdout.strip()
            # PowerShell returns a single object (not array) when only one adapter found
            if raw.startswith("{"):
                adapters = [json.loads(raw)]
            else:
                adapters = json.loads(raw)

            if not isinstance(adapters, list):
                adapters = [adapters]

            for adapter in adapters:
                adapter_name = adapter.get("Name", "")
                adapter_desc = adapter.get("InterfaceDescription", "")
                adapter_status = adapter.get("Status", "")

                # Only process active/connected adapters
                if adapter_status.lower() not in ("up", "connected"):
                    continue

                # Resolve the gateway IP for this adapter
                ps_get_gateway = (
                    f"Get-NetRoute -InterfaceAlias '{adapter_name}' "
                    f"-DestinationPrefix '0.0.0.0/0' | "
                    f"Select-Object -ExpandProperty NextHop"
                )
                try:
                    gw_res = subprocess.run(
                        ["powershell", "-NoProfile", "-Command", ps_get_gateway],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    gateway_ip = gw_res.stdout.strip()
                except Exception:
                    gateway_ip = ""

                if not gateway_ip:
                    continue

                record = DeviceRecord(
                    device_id=f"rndis_{gateway_ip}",
                    name="Android Phone (USB Tethering)",
                    platform=Platform.ANDROID,
                    ip_address=gateway_ip,
                    preferred_transport=TransportType.USB,
                    available_transports=[TransportType.USB, TransportType.LAN],
                    metadata={
                        "rndis": True,
                        "adapter_name": adapter_name,
                        "rndis_ip": gateway_ip,
                    },
                )
                devices.append(record)

                # Try to bring up ADB-over-TCP on the tethered device
                try:
                    subprocess.run(
                        [self._adb_path, "connect", f"{gateway_ip}:5555"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                except Exception:
                    pass

        except Exception as e:
            print(f"[UsbTransport] Error scanning RNDIS devices: {e}", file=sys.stderr)

        return devices

    def _scan_pnp_mobile_devices(self) -> List[DeviceRecord]:
        """Detect mobile USB devices on Windows via PnP (Plug and Play) enumeration.

        Matches Vendor IDs from KNOWN_MOBILE_VIDS against PnP device instance
        IDs (USB\\VID_XXXX form) to identify phones/tablets that may not yet
        have an ADB session but are physically plugged in.
        """
        devices: List[DeviceRecord] = []
        if sys.platform != "win32":
            return devices

        ps_pnp = (
            "Get-PnpDevice | Where-Object { "
            "$_.Class -eq 'AndroidUsbDeviceClass' -or "
            "$_.Class -eq 'USB' -or "
            "$_.InstanceId -like 'USB\\VID_*' "
            "} | Select-Object FriendlyName,InstanceId,Status | ConvertTo-Json"
        )

        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_pnp],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return devices

            raw = res.stdout.strip()
            if raw.startswith("{"):
                pnp_devices = [json.loads(raw)]
            else:
                pnp_devices = json.loads(raw)

            if not isinstance(pnp_devices, list):
                pnp_devices = [pnp_devices]

            for pnp_dev in pnp_devices:
                instance_id: str = pnp_dev.get("InstanceId", "") or ""
                name: str = pnp_dev.get("FriendlyName", "") or ""
                status: str = pnp_dev.get("Status", "") or ""

                # Only include physically connected, active devices
                if status.lower() in ("unknown", ""):
                    continue

                # Extract VID from InstanceId (e.g. USB\VID_18D1&PID_4EE2\...)
                vid_match = re.search(r"VID_([0-9A-Fa-f]{4})", instance_id)
                if not vid_match:
                    continue

                vid = vid_match.group(1).lower()
                vendor = self.KNOWN_MOBILE_VIDS.get(vid)
                if not vendor:
                    continue

                # Derive a stable device_id from the InstanceId
                safe_id = re.sub(r"[^A-Za-z0-9_]", "_", instance_id)
                display_name = name or f"{vendor} Device"

                # Extract hardware USB serial from InstanceId tail if available
                tail = instance_id.split("\\")[-1] if "\\" in instance_id else ""
                usb_serial = tail if (tail and "&" not in tail) else None

                record = DeviceRecord(
                    device_id=f"pnp_{safe_id}",
                    name=display_name,
                    platform=Platform.ANDROID if vendor != "Apple" else Platform.IOS,
                    preferred_transport=TransportType.USB,
                    available_transports=[TransportType.USB],
                    usb_serial=usb_serial,
                    metadata={
                        "vid": vid,
                        "pnp_detected": True,
                        "friendly_name": name,
                        "pnp_status": status,
                        "vendor": vendor,
                    },
                )
                devices.append(record)

        except Exception as e:
            print(f"[UsbTransport] Error scanning PnP mobile devices: {e}", file=sys.stderr)

        return devices

    def _scan_linux_usb_devices(self) -> List[DeviceRecord]:
        """Detect mobile USB devices on Linux, ChromeOS, and Android (Termux) via /sys/bus/usb/devices/ or lsusb."""
        devices: List[DeviceRecord] = []
        # 1. Direct sysfs scanning (fastest, pure-Python, zero external process overhead)
        sys_usb_path = Path("/sys/bus/usb/devices")
        if sys_usb_path.is_dir():
            try:
                for dev_dir in sys_usb_path.iterdir():
                    vendor_file = dev_dir / "idVendor"
                    product_file = dev_dir / "idProduct"
                    if vendor_file.is_file() and product_file.is_file():
                        vid = vendor_file.read_text(errors="ignore").strip().lower()
                        vendor = self.KNOWN_MOBILE_VIDS.get(vid)
                        if vendor:
                            prod_name = ""
                            prod_name_file = dev_dir / "product"
                            if prod_name_file.is_file():
                                prod_name = prod_name_file.read_text(errors="ignore").strip()
                            serial_val = ""
                            serial_file = dev_dir / "serial"
                            if serial_file.is_file():
                                serial_val = serial_file.read_text(errors="ignore").strip()

                            display_name = prod_name or f"{vendor} Device"
                            dev_id = f"usb_{vid}_{dev_dir.name}"
                            devices.append(DeviceRecord(
                                device_id=dev_id,
                                name=display_name,
                                platform=Platform.ANDROID if vendor != "Apple" else Platform.IOS,
                                preferred_transport=TransportType.USB,
                                available_transports=[TransportType.USB],
                                usb_serial=serial_val or None,
                                metadata={
                                    "vid": vid,
                                    "vendor": vendor,
                                    "sysfs_path": str(dev_dir),
                                    "raw_product": prod_name,
                                }
                            ))
                if devices:
                    return devices
            except Exception:
                pass

        # 2. Fallback to lsusb CLI
        try:
            res = subprocess.run(["lsusb"], capture_output=True, text=True, timeout=3)
            if res.returncode == 0:
                for line in res.stdout.strip().splitlines():
                    match = re.search(r"ID\s+([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\s*(.*)", line)
                    if match:
                        vid = match.group(1).lower()
                        pid = match.group(2).lower()
                        desc = match.group(3).strip()
                        vendor = self.KNOWN_MOBILE_VIDS.get(vid)
                        if vendor:
                            devices.append(DeviceRecord(
                                device_id=f"lsusb_{vid}_{pid}",
                                name=desc or f"{vendor} Device",
                                platform=Platform.ANDROID if vendor != "Apple" else Platform.IOS,
                                preferred_transport=TransportType.USB,
                                available_transports=[TransportType.USB],
                                metadata={"vid": vid, "pid": pid, "vendor": vendor, "lsusb_line": line}
                            ))
        except Exception:
            pass

        return devices

    def _scan_macos_usb_devices(self) -> List[DeviceRecord]:
        """Detect mobile USB devices on macOS via system_profiler SPUSBDataType."""
        devices: List[DeviceRecord] = []
        try:
            res = subprocess.run(["system_profiler", "SPUSBDataType", "-json"], capture_output=True, text=True, timeout=4)
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout.strip())
                items = data.get("SPUSBDataType", [])

                def extract_usb(node_list):
                    found = []
                    for node in node_list:
                        raw_vid = str(node.get("vendor_id", ""))
                        vid_m = re.search(r"0x([0-9a-fA-F]{4})", raw_vid)
                        if vid_m:
                            vid = vid_m.group(1).lower()
                            vendor = self.KNOWN_MOBILE_VIDS.get(vid)
                            if vendor:
                                name = node.get("_name", f"{vendor} Device")
                                serial = node.get("serial_num")
                                found.append(DeviceRecord(
                                    device_id=f"macos_usb_{vid}_{node.get('location_id', serial or name)}",
                                    name=name,
                                    platform=Platform.ANDROID if vendor != "Apple" else Platform.IOS,
                                    preferred_transport=TransportType.USB,
                                    available_transports=[TransportType.USB],
                                    usb_serial=serial,
                                    metadata={"vid": vid, "vendor": vendor, "location_id": node.get("location_id")}
                                ))
                        if "_items" in node:
                            found.extend(extract_usb(node["_items"]))
                    return found

                devices.extend(extract_usb(items))
        except Exception:
            pass
        return devices

    def is_connected(self, device: DeviceRecord) -> bool:
        """Return True if the device is currently reachable via USB."""
        if device.platform == Platform.ANDROID and device.usb_serial:
            res = subprocess.run(
                [self._adb_path, "-s", device.usb_serial, "get-state"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            return res.returncode == 0 and "device" in res.stdout
        return True

    def send_command(
        self,
        device: DeviceRecord,
        command: str,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Send a shell command to an Android device via ADB."""
        if device.platform == Platform.ANDROID and device.usb_serial:
            cmd = [self._adb_path, "-s", device.usb_serial, "shell"] + command.split()
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
                return {
                    "returncode": res.returncode,
                    "stdout": res.stdout,
                    "stderr": res.stderr,
                    "success": res.returncode == 0,
                }
            except Exception as e:
                return {"success": False, "error": str(e)}

        return {"success": False, "error": f"USB command not implemented for {device.platform}"}

    def emulate_aoa_hid_unlock(
        self,
        device: DeviceRecord,
        secret: str,
        is_pin: bool = True
    ) -> Tuple[bool, str]:
        """
        Android Open Accessory (AOA) 2.0 USB HID Keystroke Injection:
        Official Google USB accessory protocol standard built into the stock Android kernel.
        Allows the host to register as a USB HID Keyboard over endpoint 0 control transfers
        WITHOUT requiring Developer Options, USB Debugging, or custom APKs on the phone.
        Requires low-level USB access (libusb-1.0 / pyusb / WinUSB).
        """
        if not secret:
            return False, "No secret provided for USB AOA injection"

        try:
            import usb.core
            import usb.util

            vid_hex = device.metadata.get("vid")
            if not vid_hex:
                return False, "No USB Vendor ID available for AOA handshake"

            vid_int = int(vid_hex, 16)
            dev = usb.core.find(idVendor=vid_int)
            if dev is None:
                return False, f"USB device VID 0x{vid_hex} not found on bus"

            # 1. AOA 2.0 Get Protocol (Request 51)
            proto = dev.ctrl_transfer(0xC0, 51, 0, 0, 2)
            if len(proto) < 2 or (proto[0] | (proto[1] << 8)) < 2:
                return False, "Device does not support Android Open Accessory 2.0"

            # 2. Standard 8-byte USB Keyboard Report Descriptor
            REPORT_DESC = bytes([
                0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07,
                0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
                0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01,
                0x75, 0x08, 0x81, 0x01, 0x95, 0x06, 0x75, 0x08,
                0x15, 0x00, 0x25, 0x65, 0x05, 0x07, 0x19, 0x00,
                0x29, 0x65, 0x81, 0x00, 0xC0
            ])

            hid_id = 1
            # Register HID device (Request 54)
            dev.ctrl_transfer(0x40, 54, hid_id, len(REPORT_DESC), None)
            time.sleep(0.05)

            # Set HID report descriptor (Request 56)
            dev.ctrl_transfer(0x40, 56, hid_id, 0, REPORT_DESC)
            time.sleep(0.1)

            def send_key(keycode: int, modifier: int = 0):
                report_down = bytes([modifier, 0, keycode, 0, 0, 0, 0, 0])
                dev.ctrl_transfer(0x40, 57, hid_id, 0, report_down)
                time.sleep(0.02)
                report_up = bytes(8)
                dev.ctrl_transfer(0x40, 57, hid_id, 0, report_up)
                time.sleep(0.02)

            # Wake screen with Space (0x2C)
            send_key(0x2C)
            time.sleep(0.4)

            # Send secret keystrokes
            for ch in secret:
                if '1' <= ch <= '9':
                    kc = 0x1E + (ord(ch) - ord('1'))
                    send_key(kc)
                elif ch == '0':
                    send_key(0x27)
                elif 'a' <= ch.lower() <= 'z':
                    kc = 0x04 + (ord(ch.lower()) - ord('a'))
                    mod = 0x02 if ch.isupper() else 0
                    send_key(kc, mod)
                time.sleep(0.03)

            # Submit with Enter (0x28)
            time.sleep(0.15)
            send_key(0x28)

            # Unregister HID device (Request 55)
            try:
                dev.ctrl_transfer(0x40, 55, hid_id, 0, None)
            except Exception:
                pass

            return True, "Unlocked via USB Android Open Accessory (AOA 2.0) HID"
        except ImportError:
            return False, "USB AOA 2.0 requires pyusb with libusb-1.0 backend"
        except Exception as e:
            return False, f"USB AOA protocol failed: {e}"
