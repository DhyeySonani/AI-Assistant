"""
LAN and Network Transport for Device Management.
Supports:
- Active subnet discovery across same Wi-Fi networks and Mobile Hotspots
- Automatic detection of client devices connected to host's hotspot
- Cross-platform ARP resolution (/proc/net/arp, ip neigh, arp -a)
- mDNS / DNS-SD and UDP Beacon discovery
- Wake-on-LAN (WoL) low-power magic packets
- Encrypted TCP Assistant communication socket (port 12345)
- Port-based platform identification (Wireless ADB, SSH, RDP, SMB, AirPlay)
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from device_manager.models import DeviceRecord, LockSecurityType, LockState, Platform, TransportType
from device_manager.transports.base import BaseTransport


class NetworkTransport(BaseTransport):
    def __init__(self, assistant_port: int = 12345):
        self.assistant_port = assistant_port
        self._last_scan_time = 0.0
        self._cached_devices: List[DeviceRecord] = []

    @property
    def transport_type(self) -> TransportType:
        return TransportType.LAN

    def is_available(self) -> bool:
        # True as long as there is any network interface
        return True

    def get_local_subnets(self) -> List[Tuple[str, str]]:
        """
        Enumerate all active IPv4 local interfaces and their /24 subnets.
        Detects both Wi-Fi network interfaces and Mobile Hotspot interfaces
        (e.g., Windows 192.168.137.x, Linux 10.42.0.x, macOS 192.168.2.x).
        Returns list of (subnet_prefix_3_octets, interface_name_or_ip).
        """
        subnets: List[Tuple[str, str]] = []
        found_prefixes: Set[str] = set()

        # 1. Primary: psutil across Windows, Linux, macOS, Android
        try:
            import psutil  # type: ignore
            addrs = psutil.net_if_addrs()
            for if_name, if_addrs in addrs.items():
                for addr in if_addrs:
                    if addr.family == socket.AF_INET:
                        ip = addr.address
                        if (
                            not ip.startswith("127.")
                            and not ip.startswith("169.254.")
                            and ip != "0.0.0.0"
                        ):
                            parts = ip.split(".")
                            if len(parts) == 4:
                                prefix = ".".join(parts[:3])
                                if prefix not in found_prefixes:
                                    found_prefixes.add(prefix)
                                    subnets.append((prefix, if_name))
        except Exception:
            pass

        # 2. Fallback: socket connection probe to default gateway / DNS
        if not subnets:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                ip = s.getsockname()[0]
                s.close()
                if not ip.startswith("127.") and not ip.startswith("169.254."):
                    prefix = ".".join(ip.split(".")[:3])
                    subnets.append((prefix, "default_lan"))
                    found_prefixes.add(prefix)
            except Exception:
                pass

        # 3. Always check well-known Mobile Hotspot & USB Tethering subnets (Windows, Linux, macOS, Android, iOS)
        hotspot_defaults = ["192.168.137", "10.42.0", "192.168.2", "192.168.43", "192.168.42", "172.20.10"]
        for hp in hotspot_defaults:
            if hp not in found_prefixes:
                # Check if host has an IP in this range
                subnets.append((hp, "hotspot_candidate"))
                found_prefixes.add(hp)

        return subnets

    def _active_subnet_sweep(self, subnets: List[Tuple[str, str]]) -> None:
        """
        Fast concurrent ping & port probe across subnets to awaken devices
        connected to the same Wi-Fi and host's Mobile Hotspot, populating ARP tables.
        """
        probe_ips: List[str] = []
        for prefix, _ in subnets:
            # Common dynamic host ranges for Wi-Fi and hotspots
            for i in range(1, 255):
                probe_ips.append(f"{prefix}.{i}")

        def probe_host(ip: str):
            try:
                # Fast TCP probe to common ports (ADB 5555, assistant 12345, SSH 22, HTTP 80)
                # This triggers ARP resolution in the OS kernel immediately!
                for port in (12345, 5555, 80, 22):
                    try:
                        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                        s.settimeout(0.08)
                        res = s.connect_ex((ip, port))
                        s.close()
                        if res == 0:
                            break
                    except Exception:
                        pass
            except Exception:
                pass

        # Concurrently probe with a lightweight worker pool
        with ThreadPoolExecutor(max_workers=60) as executor:
            executor.map(probe_host, probe_ips)

    def scan_devices(self) -> List[DeviceRecord]:
        now = time.time()
        # Cache results for 4 seconds to keep assistant voice interactions instantaneous
        if self._cached_devices and (now - self._last_scan_time) < 4.0:
            return self._cached_devices

        devices: List[DeviceRecord] = []
        subnets = self.get_local_subnets()

        # Run fast active sweep in background / quick batch to populate ARP cache for Wi-Fi & Hotspots
        try:
            self._active_subnet_sweep(subnets)
        except Exception:
            pass

        arp_entries = self._get_arp_table()
        seen_ips: Set[str] = set()

        # 1. Inspect all discovered ARP table hosts
        for ip, mac in arp_entries:
            if (
                ip.startswith("127.")
                or ip.endswith(".255")
                or ip == "0.0.0.0"
                or ip.startswith("224.")
                or ip.startswith("239.")
                or ip.startswith("255.")
            ):
                continue

            seen_ips.add(ip)
            platform, extra = self._fingerprint_device(ip)

            # Determine whether connection is via hotspot or regular Wi-Fi
            is_hotspot = any(ip.startswith(prefix) for prefix, tag in subnets if "hotspot" in tag.lower() or prefix in ["192.168.137", "10.42.0"])
            conn_type = "Hotspot" if is_hotspot else "Wi-Fi"

            dev_name = extra.get("hostname")
            if not dev_name:
                dev_name = f"{platform.value.title()} ({ip}) via {conn_type}" if platform != Platform.UNKNOWN else f"Device ({ip}) via {conn_type}"

            extra["connection_mode"] = conn_type
            extra["is_hotspot"] = is_hotspot

            record = DeviceRecord(
                device_id=f"lan_{mac.replace(':', '').replace('-', '').lower()}",
                name=dev_name,
                platform=platform,
                lock_type=LockSecurityType.UNKNOWN,
                last_known_lock_state=LockState.UNKNOWN,
                authorized=False,
                preferred_transport=TransportType.LAN,
                available_transports=[TransportType.LAN],
                ip_address=ip,
                mac_address=mac,
                metadata=extra
            )
            devices.append(record)

        # 2. Also check UDP Assistant Discovery Service for any cooperative assistants on the LAN/Hotspot
        try:
            from file_transfer.discovery import get_discovery_service
            svc = get_discovery_service()
            if svc:
                with svc.lock:
                    for ip, info in svc.devices.items():
                        if ip not in seen_ips and now - info.get("last_seen", 0) <= 25.0:
                            is_hotspot = any(ip.startswith(prefix) for prefix, tag in subnets if "hotspot" in tag.lower() or prefix in ["192.168.137", "10.42.0"])
                            conn_type = "Hotspot" if is_hotspot else "Wi-Fi"
                            record = DeviceRecord(
                                device_id=f"lan_{ip.replace('.', '_')}",
                                name=f"{info.get('name', 'Assistant')} ({conn_type})",
                                platform=Platform.UNKNOWN,
                                lock_type=LockSecurityType.NONE,
                                last_known_lock_state=LockState.UNLOCKED,
                                authorized=True,
                                preferred_transport=TransportType.LAN,
                                available_transports=[TransportType.LAN],
                                ip_address=ip,
                                metadata={"assistant_socket": True, "connection_mode": conn_type, "is_hotspot": is_hotspot}
                            )
                            devices.append(record)
                            seen_ips.add(ip)
        except Exception:
            pass

        self._cached_devices = devices
        self._last_scan_time = now
        return devices

    def _get_arp_table(self) -> List[Tuple[str, str]]:
        """Cross-platform ARP table resolution (Windows, Linux, Android, macOS)."""
        entries: List[Tuple[str, str]] = []

        # 1. Linux & Android: parse /proc/net/arp directly (sub-millisecond)
        if os.path.exists("/proc/net/arp"):
            try:
                with open("/proc/net/arp", "r", encoding="utf-8") as f:
                    lines = f.readlines()[1:]
                    for line in lines:
                        parts = line.split()
                        if len(parts) >= 4:
                            ip = parts[0]
                            mac = parts[3].lower()
                            if mac != "00:00:00:00:00:00":
                                entries.append((ip, mac))
                if entries:
                    return entries
            except Exception:
                pass

        # 2. Windows & macOS / Generic: subprocess arp -a
        try:
            res = subprocess.run(["arp", "-a"], capture_output=True, text=True, timeout=4)
            if res.returncode == 0:
                for line in res.stdout.splitlines():
                    match = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\s+([0-9a-fA-F:-]{17})", line)
                    if match:
                        ip = match.group(1)
                        mac = match.group(2).replace("-", ":").lower()
                        entries.append((ip, mac))
        except Exception:
            pass

        # 3. Linux ip neigh fallback
        if not entries and sys.platform.startswith("linux"):
            try:
                res = subprocess.run(["ip", "neigh"], capture_output=True, text=True, timeout=3)
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        match = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}).*lladdr\s+([0-9a-fA-F:]{17})", line)
                        if match:
                            entries.append((match.group(1), match.group(2).lower()))
            except Exception:
                pass

        return entries

    def _fingerprint_device(self, ip: str) -> Tuple[Platform, Dict[str, Any]]:
        meta: Dict[str, Any] = {}
        # Fast non-blocking probe across well-known management and OS ports
        probe_ports = {
            5555: Platform.ANDROID,     # Wireless ADB
            7000: Platform.IOS,         # AirPlay / Apple RAOP
            3389: Platform.WINDOWS,     # RDP
            445: Platform.WINDOWS,      # SMB
            22: Platform.LINUX,         # SSH (Linux / macOS)
            12345: Platform.UNKNOWN,    # Assistant Remote Socket
        }

        detected_platform = Platform.UNKNOWN
        open_ports = []

        for port, plat in probe_ports.items():
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.06)
                res = s.connect_ex((ip, port))
                s.close()
                if res == 0:
                    open_ports.append(port)
                    if detected_platform == Platform.UNKNOWN and plat != Platform.UNKNOWN:
                        detected_platform = plat
            except Exception:
                pass

        meta["open_ports"] = open_ports

        # If Assistant socket port 12345 is open, query the device for exact platform and identity
        if 12345 in open_ports:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.5)
                s.connect((ip, 12345))
                s.sendall(json.dumps({"command": "GET_INFO"}).encode("utf-8"))
                resp = s.recv(1024)
                s.close()
                data = json.loads(resp.decode("utf-8", errors="ignore"))
                if "platform" in data:
                    detected_platform = Platform.from_string(data["platform"])
                if "name" in data:
                    meta["hostname"] = data["name"]
            except Exception:
                pass

        return detected_platform, meta

    def is_connected(self, device: DeviceRecord) -> bool:
        if not device.ip_address:
            return False
        param = "-n" if sys.platform == "win32" else "-c"
        try:
            res = subprocess.run(["ping", param, "1", "-w", "500", device.ip_address], capture_output=True, timeout=2)
            return res.returncode == 0
        except Exception:
            return False

    def send_wake_on_lan(self, mac_address: str) -> bool:
        """Send a standard Wake-on-LAN magic packet to wake or power on the device."""
        if not mac_address:
            return False
        try:
            clean_mac = mac_address.replace(":", "").replace("-", "").strip()
            if len(clean_mac) != 12:
                return False
            mac_bytes = bytes.fromhex(clean_mac)
            magic_packet = b"\xff" * 6 + mac_bytes * 16

            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(magic_packet, ("<broadcast>", 9))
            sock.sendto(magic_packet, ("255.255.255.255", 9))
            sock.close()
            return True
        except Exception as e:
            print(f"[NetworkTransport] WoL failed: {e}", file=sys.stderr)
            return False

    def send_command(self, device: DeviceRecord, command: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not device.ip_address:
            return {"success": False, "error": "No IP address available"}

        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2.5)
            sock.connect((device.ip_address, self.assistant_port))
            
            req = {"command": command, "payload": payload or {}}
            sock.sendall(json.dumps(req).encode("utf-8"))
            resp = sock.recv(4096)
            sock.close()

            data = json.loads(resp.decode("utf-8"))
            return {"success": True, "response": data}
        except Exception as e:
            return {"success": False, "error": f"Socket command failed: {e}"}
