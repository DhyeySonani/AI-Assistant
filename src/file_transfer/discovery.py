import socket
import json
import threading
import time
import sys
import re
from typing import Optional
from pathlib import Path
from file_transfer.bluetooth_adapter import clean_mac_address

# Keep track of active discovery service instance globally
_global_discovery = None

def start_discovery_service(assistant=None):
    global _global_discovery
    if _global_discovery is not None and _global_discovery.running:
        return
    _global_discovery = AssistantDiscoveryService()
    _global_discovery.start()

def stop_discovery_service():
    global _global_discovery
    if _global_discovery is not None:
        _global_discovery.stop()
        _global_discovery = None

def get_discovery_service():
    global _global_discovery
    if _global_discovery is None or not _global_discovery.running:
        start_discovery_service()
    return _global_discovery

class AssistantDiscoveryService:
    def __init__(self, port=12346):
        self.port = port
        self.running = False
        self.devices = {}  # IP -> {"name": ..., "last_seen": ...}
        self.lock = threading.Lock()
        self.adv_thread = None
        self.lis_thread = None

    def start(self):
        self.running = True
        self.adv_thread = threading.Thread(target=self.advertise_loop, daemon=True)
        self.adv_thread.start()
        self.lis_thread = threading.Thread(target=self.listen_loop, daemon=True)
        self.lis_thread.start()

    def stop(self):
        self.running = False
        try:
            temp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            temp_sock.sendto(b"SHUTDOWN", ("127.0.0.1", self.port))
            temp_sock.close()
        except Exception:
            pass
        if self.adv_thread:
            self.adv_thread.join(timeout=1.0)
        if self.lis_thread:
            self.lis_thread.join(timeout=1.0)

    def advertise_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(1.0)
        while self.running:
            try:
                msg = {
                    "assistant_active": True,
                    "device_name": socket.gethostname()
                }
                sock.sendto(json.dumps(msg).encode('utf-8'), ('255.255.255.255', self.port))
            except Exception:
                pass
            for _ in range(30):
                if not self.running:
                    break
                time.sleep(0.1)
        sock.close()

    def listen_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('0.0.0.0', self.port))
        except Exception as e:
            print(f"[Discovery] Failed to bind listener on port {self.port}: {e}")
            sock.close()
            return

        sock.settimeout(1.0)
        while self.running:
            try:
                data, addr = sock.recvfrom(1024)
                if not self.running:
                    break
                if data == b"SHUTDOWN":
                    continue
                try:
                    msg = json.loads(data.decode('utf-8', errors='ignore'))
                    if msg.get("assistant_active"):
                        beacon_name = (msg.get("device_name") or "").strip()
                        if is_self_device(addr[0], beacon_name):
                            continue
                        with self.lock:
                            self.devices[addr[0]] = {
                                "name": beacon_name or addr[0],
                                "ip": addr[0],
                                "last_seen": time.time()
                            }
                except Exception:
                    pass
            except socket.timeout:
                continue
            except Exception:
                break
        sock.close()

    def get_discovered_lan_devices(self) -> list[dict]:
        # 1. Start with UDP-discovered active assistants (excluding self and routers)
        now = time.time()
        active = []
        with self.lock:
            expired = [ip for ip, info in self.devices.items() if now - info["last_seen"] > 15.0]
            for ip in expired:
                del self.devices[ip]
            for ip, info in self.devices.items():
                dname = info.get("name") or ip
                if is_self_device(ip, dname):
                    continue
                if is_likely_router_ip(ip, dname, assistant_installed=True):
                    continue
                active.append({
                    "Name": f"{dname} (LAN Assistant)",
                    "Id": ip,
                    "Type": "LAN",
                    "ConnectionStatus": "Connected",
                    "assistant_installed": True
                })
        
        # 2. Run fast multi-threaded active subnet pinger to find other local devices
        lan_hosts = scan_lan_subnet()
        existing_ips = {d["Id"] for d in active}
        for host in lan_hosts:
            if host["Id"] not in existing_ips:
                active.append({
                    "Name": host["Name"],
                    "Id": host["Id"],
                    "Type": "LAN",
                    "ConnectionStatus": "Connected",
                    "assistant_installed": host["assistant_installed"],
                    "is_hotspot_peer": bool(host.get("is_hotspot_peer", False))
                })
        return active

def is_receiver_assistant_available(target_device: dict) -> bool:
    """Determine whether the target device is running the assistant."""
    dtype = target_device.get("Type")
    target_id = target_device.get("Id", "")
    
    if "assistant_installed" in target_device:
        return bool(target_device["assistant_installed"])

    if dtype == "LAN":
        svc = get_discovery_service()
        if svc:
            with svc.lock:
                if target_id in svc.devices:
                    return True
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1.5)
            s.connect((target_id, 12345))
            s.sendall(b"PROBE_ASSISTANT")
            resp = s.recv(1024)
            s.close()
            if b"ASSISTANT_READY" in resp:
                return True
        except Exception:
            pass
        return False

    if (dtype in ("Classic", "LE") or ":" in target_id) and not target_device.get("skip_assistant_probe"):
        if hasattr(socket, 'AF_BLUETOOTH') and hasattr(socket, 'BTPROTO_RFCOMM'):
            target_mac = clean_mac_address(target_id)
            if target_mac and ":" in target_mac:
                try:
                    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                    s.settimeout(0.8)
                    s.connect((target_mac, 1))
                    s.sendall(b"PROBE_ASSISTANT")
                    resp = s.recv(1024)
                    s.close()
                    if b"ASSISTANT_READY" in resp:
                        return True
                except Exception:
                    pass
                    
    if target_id == "localhost" or target_id == "127.0.0.1":
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1.0)
            s.connect(("localhost", 12345))
            s.sendall(b"PROBE_ASSISTANT")
            resp = s.recv(1024)
            s.close()
            if b"ASSISTANT_READY" in resp:
                return True
        except Exception:
            pass
            
    return False

def get_local_ip() -> str:
    """Get primary local network interface IP address."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip

def get_local_ips() -> set[str]:
    """Return all local IP addresses assigned to this host across all OSes."""
    ips = {"127.0.0.1", "0.0.0.0", "::1"}
    primary = get_local_ip()
    if primary:
        ips.add(primary)
    try:
        _, _, addr_list = socket.gethostbyname_ex(socket.gethostname())
        for ip in addr_list:
            if ip:
                ips.add(ip)
    except Exception:
        pass
    try:
        from platform_utils import get_all_local_ips
        ips.update(get_all_local_ips())
    except Exception:
        pass
    return ips

def _get_local_subnet_prefixes() -> list[str]:
    """Return all active private /24 subnet prefixes across Wi-Fi and Mobile Hotspot interfaces."""
    prefixes = []
    primary = get_local_ip()
    all_ips = get_local_ips()
    ordered = ([primary] if primary and primary != "127.0.0.1" else []) + sorted(all_ips)
    for ip in ordered:
        if not ip or ip in ("127.0.0.1", "0.0.0.0") or ip.startswith("169.254.") or ":" in ip:
            continue
        parts = ip.split(".")
        if len(parts) == 4:
            pref = ".".join(parts[:3])
            if pref not in prefixes:
                prefixes.append(pref)
    return prefixes

def is_hotspot_ip(ip: str, subnet_prefixes: Optional[list[str]] = None) -> bool:
    """Return True if IP belongs to a Windows Mobile Hotspot (192.168.137.x) or phone hotspot (192.168.43.x / 172.20.10.x)."""
    if not ip:
        return False
    if ip.startswith(("192.168.137.", "192.168.43.", "172.20.10.")):
        return True
    return False

def is_self_device(ip: str, name: str = "") -> bool:
    """Return True if the IP or hostname belongs to this local machine."""
    if ip and ip in get_local_ips():
        return True
    clean_name = (name or "").replace(" (LAN Assistant)", "").strip().lower()
    local_host = socket.gethostname().strip().lower()
    if clean_name and local_host and clean_name == local_host:
        return True
    return False

def is_likely_router_ip(ip: str, name: str = "", assistant_installed: bool = False) -> bool:
    """Return True if the IP/name is a home/ISP router gateway rather than a peer target device."""
    if assistant_installed or not ip:
        return False
    # Common phone hotspot gateways use 192.168.43.1 (Android) or 172.20.10.1 (iOS)
    if ip.startswith(("192.168.43.", "172.20.10.")):
        return False
    # PC Windows Mobile Hotspot interface IP itself is 192.168.137.1, clients are .2-.254
    if ip == "192.168.137.1":
        return True
    if ip.startswith("192.168.137."):
        return False
    name_low = (name or "").lower()
    router_keywords = (
        "reliance", "router", "gateway", "broadcom", "tplink", "tp-link",
        "dlink", "d-link", "netgear", "tenda", "openwrt", "asusrouter",
        "jio", "airtel", "actcorp", "broadband"
    )
    if any(rk in name_low for rk in router_keywords):
        return True
    if ip.endswith(".1") or ip.endswith(".254"):
        mac = get_arp_mac(ip)
        vendor = None
        if mac:
            oui = ":".join(mac.split(":")[:3]).lower()
            vendor = _VENDOR_OUIs.get(oui)
        mobile_vendors = {"Xiaomi", "Samsung", "Apple", "Google", "OnePlus", "Oppo", "Realme", "Motorola", "Vivo"}
        if vendor in mobile_vendors:
            return False
        if not name_low or name_low.startswith("device ("):
            return True
    return False

_DEVICE_NAME_CACHE = {}
_DEVICE_CACHE_FILE = Path.home() / ".jarvis_device_cache.json"
_KNOWN_DEVICES_CACHE = {"devices": [], "timestamp": 0}
_GENERIC_HOSTNAMES = {"unknown", "localhost", "broadcom", "reliance.reliance", "gateway", "router", "device"}
_CACHE_LOADED_STATE = {"path": None, "mtime": None}

def _load_device_cache():
    global _DEVICE_NAME_CACHE
    cache_path = str(_DEVICE_CACHE_FILE)
    cur_mtime = _DEVICE_CACHE_FILE.stat().st_mtime if _DEVICE_CACHE_FILE.exists() else None
    if _CACHE_LOADED_STATE["path"] == cache_path and _CACHE_LOADED_STATE["mtime"] == cur_mtime:
        return
    _CACHE_LOADED_STATE["path"] = cache_path
    _CACHE_LOADED_STATE["mtime"] = cur_mtime
    if _DEVICE_CACHE_FILE.exists():
        try:
            with open(_DEVICE_CACHE_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                cleaned = {}
                migrated = False
                for ip, val in raw.items():
                    if isinstance(val, dict) and val.get("verified") and val.get("name"):
                        cleaned[ip] = {
                            "name": str(val["name"]).strip(),
                            "mac": str(val.get("mac") or "").lower().strip(),
                            "verified": True,
                        }
                    else:
                        migrated = True
                _DEVICE_NAME_CACHE.clear()
                _DEVICE_NAME_CACHE.update(cleaned)
                if migrated:
                    _save_device_cache()
        except Exception:
            pass

def _save_device_cache():
    try:
        with open(_DEVICE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_DEVICE_NAME_CACHE, f, indent=2)
        _CACHE_LOADED_STATE["path"] = str(_DEVICE_CACHE_FILE)
        _CACHE_LOADED_STATE["mtime"] = _DEVICE_CACHE_FILE.stat().st_mtime if _DEVICE_CACHE_FILE.exists() else None
    except Exception:
        pass

def verify_lan_device_identity(ip: str, name: str, mac: Optional[str] = None):
    """Persist a MAC-verified IP -> device name mapping (never persists generic/fallback labels)."""
    if not ip or not name:
        return
    clean_name = str(name).strip()
    low = clean_name.lower()
    if (
        not clean_name
        or low.startswith("device (")
        or " phone (" in low
        or " device (" in low
        or low in _GENERIC_HOSTNAMES
    ):
        return
    _load_device_cache()
    resolved_mac = (mac or get_arp_mac(ip) or "").lower().strip()
    if not resolved_mac:
        return
    _DEVICE_NAME_CACHE[ip] = {
        "name": clean_name,
        "mac": resolved_mac,
        "verified": True,
    }
    _save_device_cache()

def get_arp_mac(ip: str) -> Optional[str]:
    """Retrieve MAC address for a given IP from system ARP / neighbor table across OSes."""
    try:
        from platform_utils import get_arp_entries
        for entry_ip, mac in get_arp_entries():
            if entry_ip == ip:
                return mac
    except Exception:
        pass
    return None

_VENDOR_OUIs = {
    # Xiaomi
    "00:9e:c8": "Xiaomi", "0c:ed:c8": "Xiaomi", "14:f6:5a": "Xiaomi", "18:59:36": "Xiaomi",
    "28:6c:07": "Xiaomi", "34:80:b3": "Xiaomi", "34:ce:00": "Xiaomi", "38:a4:ed": "Xiaomi",
    "50:64:2b": "Xiaomi", "58:44:98": "Xiaomi", "64:09:80": "Xiaomi", "68:ab:1e": "Xiaomi",
    "74:23:44": "Xiaomi", "7c:1d:d9": "Xiaomi", "80:35:c1": "Xiaomi", "84:f1:47": "Xiaomi",
    "88:c9:d0": "Xiaomi", "94:65:2d": "Xiaomi", "9c:99:a0": "Xiaomi", "a4:c3:f0": "Xiaomi",
    "ac:c1:ee": "Xiaomi", "b0:e3:92": "Xiaomi", "bc:f2:af": "Xiaomi", "c4:0b:cb": "Xiaomi",
    "d4:97:0b": "Xiaomi", "dc:52:85": "Xiaomi", "e4:aa:ec": "Xiaomi", "f4:f5:db": "Xiaomi",
    "fc:e5:57": "Xiaomi",
    # Samsung
    "00:07:ab": "Samsung", "00:12:47": "Samsung", "00:16:32": "Samsung", "00:21:19": "Samsung",
    "08:08:c2": "Samsung", "08:37:3d": "Samsung", "14:49:e0": "Samsung", "14:7d:c5": "Samsung",
    "1c:5a:3e": "Samsung", "24:4b:81": "Samsung", "24:fc:e5": "Samsung", "34:23:ba": "Samsung",
    "38:01:46": "Samsung", "44:80:eb": "Samsung", "50:32:75": "Samsung", "50:85:69": "Samsung",
    "60:6c:66": "Samsung", "68:eb:ae": "Samsung", "78:47:1d": "Samsung", "88:36:5f": "Samsung",
    "94:35:0a": "Samsung", "a0:82:1f": "Samsung", "a8:06:00": "Samsung", "b0:c4:e7": "Samsung",
    "c0:97:27": "Samsung", "cc:07:ab": "Samsung", "d0:59:e4": "Samsung", "e4:7c:f9": "Samsung",
    "f4:7b:5e": "Samsung",
    # Apple
    "00:03:93": "Apple", "00:05:02": "Apple", "00:0a:27": "Apple", "00:0a:95": "Apple",
    "00:0d:93": "Apple", "00:10:fa": "Apple", "00:14:51": "Apple", "00:16:cb": "Apple",
    "00:17:f2": "Apple", "00:19:e3": "Apple", "00:1b:63": "Apple", "00:1c:b3": "Apple",
    "00:1d:4f": "Apple", "00:1e:52": "Apple", "00:1e:c2": "Apple", "00:21:e9": "Apple",
    "00:23:12": "Apple", "00:23:32": "Apple", "00:23:6c": "Apple", "00:24:36": "Apple",
    "00:25:00": "Apple", "00:25:4b": "Apple", "00:26:08": "Apple", "00:26:4a": "Apple",
    "00:26:b0": "Apple", "04:0c:ce": "Apple", "04:15:52": "Apple", "04:26:65": "Apple",
    "04:48:9a": "Apple", "04:54:53": "Apple", "08:66:98": "Apple", "0c:bc:9f": "Apple",
    "10:1c:0c": "Apple", "10:93:97": "Apple", "14:10:9f": "Apple", "18:af:61": "Apple",
    "20:76:8f": "Apple", "24:a0:74": "Apple", "28:0b:5c": "Apple", "28:cf:e9": "Apple",
    "2c:f0:ee": "Apple", "30:d9:d9": "Apple", "34:08:bc": "Apple", "38:ca:da": "Apple",
    "3c:07:54": "Apple", "40:a6:d9": "Apple", "44:fb:42": "Apple", "48:d7:05": "Apple",
    "4c:32:75": "Apple", "50:bc:96": "Apple", "54:26:96": "Apple", "58:55:ca": "Apple",
    "5c:95:ae": "Apple", "60:03:08": "Apple", "64:76:ba": "Apple", "68:96:7b": "Apple",
    "6c:40:08": "Apple", "70:cd:60": "Apple", "74:e1:b6": "Apple", "78:7e:61": "Apple",
    "7c:01:91": "Apple", "80:49:71": "Apple", "84:fc:ac": "Apple", "88:66:5a": "Apple",
    "8c:85:90": "Apple", "90:fd:61": "Apple", "94:e9:6a": "Apple", "98:d6:bb": "Apple",
    "9c:20:7b": "Apple", "a0:ed:cd": "Apple", "a4:d1:8c": "Apple", "a8:5b:78": "Apple",
    "ac:63:be": "Apple", "b0:34:95": "Apple", "b4:18:d1": "Apple", "b8:78:2e": "Apple",
    "bc:52:b7": "Apple", "c0:84:7d": "Apple", "c4:b3:01": "Apple", "c8:6f:1d": "Apple",
    "cc:08:8d": "Apple", "d0:23:db": "Apple", "d4:61:9d": "Apple", "d8:96:95": "Apple",
    "dc:2b:61": "Apple", "e0:66:78": "Apple", "e4:ce:8f": "Apple", "e8:80:2e": "Apple",
    "ec:35:86": "Apple", "f0:18:98": "Apple", "f4:37:b7": "Apple", "f8:27:93": "Apple",
    "fc:25:3f": "Apple",
    # Google
    "00:1a:11": "Google", "3c:5a:37": "Google", "54:60:09": "Google", "70:3e:ac": "Google",
    "8c:84:01": "Google", "94:eb:cd": "Google", "a4:77:33": "Google", "d8:6c:63": "Google",
    "f4:03:04": "Google", "f4:f5:e8": "Google",
    # OnePlus / Oppo / Realme
    "90:00:4e": "OnePlus", "98:ff:d0": "OnePlus", "a4:3b:b6": "OnePlus", "dc:6d:cd": "OnePlus",
    "e8:b4:c8": "OnePlus", "1c:77:f6": "Oppo", "24:df:6a": "Oppo", "4c:20:b8": "Oppo",
    "50:01:d9": "Oppo", "98:0d:2e": "Realme",
    # Motorola
    "00:0c:e5": "Motorola", "00:14:9a": "Motorola", "14:1a:a3": "Motorola", "14:30:04": "Motorola",
    "40:88:05": "Motorola", "80:6c:1b": "Motorola", "84:7a:88": "Motorola", "9c:d9:17": "Motorola",
    # Vivo
    "00:e0:4c": "Vivo", "48:5f:99": "Vivo", "78:1f:db": "Vivo", "84:2e:27": "Vivo",
    # Huawei / Honor
    "00:18:82": "Huawei", "00:1e:10": "Huawei", "00:25:9e": "Huawei", "04:25:c5": "Huawei",
    "04:f9:38": "Huawei", "10:1b:54": "Huawei", "20:0b:c7": "Huawei", "38:f8:89": "Huawei"
}

_KNOWN_NAMES_FILE = Path.home() / ".jarvis_known_devices.json"

def remember_known_device_name(device_name: str) -> None:
    """Persist a known non-generic peer device name for passive LAN IP enrichment without scanning Bluetooth."""
    if not device_name:
        return
    clean = device_name.replace(" (LAN Assistant)", "").strip()
    low = clean.lower()
    if (
        not clean
        or len(clean) < 2
        or low.startswith(("device (", "xiaomi phone (", "samsung phone (", "apple phone (", "google phone ("))
        or any(s in low for s in ("reliance", "router", "gateway", "jackpods", "headset", "headphone", "earbuds", "bluetooth device"))
    ):
        return
    try:
        names = []
        if _KNOWN_NAMES_FILE.exists():
            with open(_KNOWN_NAMES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    names = [str(x).strip() for x in data if str(x).strip()]
        if not any(n.lower() == low for n in names):
            names.append(clean)
            with open(_KNOWN_NAMES_FILE, "w", encoding="utf-8") as f:
                json.dump(names[-20:], f, indent=2)
            _KNOWN_DEVICES_CACHE["timestamp"] = 0
    except Exception:
        pass

def get_known_mobile_devices() -> list[str]:
    """Retrieve known mobile/client device names passively from cache and connected WPD (never scanning Bluetooth)."""
    now = time.time()
    if _KNOWN_DEVICES_CACHE["devices"] and (now - _KNOWN_DEVICES_CACHE["timestamp"] < 60.0):
        return _KNOWN_DEVICES_CACHE["devices"]

    candidates = []
    # 1. Previously known peer names cached on disk (avoids waking/scanning Bluetooth during Wi-Fi checks)
    if _KNOWN_NAMES_FILE.exists():
        try:
            with open(_KNOWN_NAMES_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                if isinstance(saved, list):
                    for s in saved:
                        s_str = str(s).strip()
                        if s_str and s_str not in candidates:
                            candidates.append(s_str)
        except Exception:
            pass

    # 2. Verified cached IP->name entries already resolved earlier
    _load_device_cache()
    for entry in _DEVICE_NAME_CACHE.values():
        if isinstance(entry, dict):
            if not entry.get("verified"):
                continue
            cached_name = entry.get("name", "")
        else:
            cached_name = str(entry)
        cn = (cached_name or "").strip()
        if (
            cn
            and not cn.lower().startswith("device (")
            and not any(s in cn.lower() for s in ("desktop", "laptop", "reliance", "router", "gateway"))
            and cn not in candidates
        ):
            candidates.append(cn)

    # 3. Connected WPD/USB devices only if already active (very fast)
    if not candidates:
        try:
            from mtp_gui import MTPBackend
            wpd_devs = MTPBackend.get_connected_devices()
            for wd in wpd_devs:
                if wd and wd not in candidates:
                    candidates.append(wd)
        except Exception:
            pass

    _KNOWN_DEVICES_CACHE["devices"] = candidates
    _KNOWN_DEVICES_CACHE["timestamp"] = now
    return candidates

def resolve_lan_device_name(ip: str) -> str:
    """
    Resolve a human-friendly device name for a LAN IP.
    Priority hierarchy:
    1. Local machine check
    2. Persistent Cache check
    3. Fast Reverse DNS (socket.gethostbyaddr) with 0.8s timeout
    4. NetBIOS Name Query (UDP 137)
    5. mDNS PTR Query (UDP 5353)
    6. Cross-reference with User's Paired / Connected Devices (WPD / Bluetooth) & MAC OUI
    7. Fallback to Vendor Device ({ip}) or Device ({ip})
    """
    if not ip or ip == "127.0.0.1":
        return socket.gethostname()
        
    local_ip = get_local_ip()
    if ip == local_ip:
        return socket.gethostname()

    _load_device_cache()
    cur_mac = get_arp_mac(ip)
    cached_entry = _DEVICE_NAME_CACHE.get(ip)
    if isinstance(cached_entry, dict) and cached_entry.get("verified") and cached_entry.get("name"):
        cached_mac = (cached_entry.get("mac") or "").lower().strip()
        if cached_mac and cur_mac:
            if cached_mac == cur_mac:
                return cached_entry["name"]
            # MAC changed on DHCP lease -> evict stale entry so another phone isn't mislabeled
            _DEVICE_NAME_CACHE.pop(ip, None)
            _save_device_cache()

    resolved_name = None
    verified_identity = False

    # Step 1: Fast Reverse DNS (run in quick thread with 0.8s timeout)
    dns_res = [None]
    def dns_worker():
        try:
            h, _, _ = socket.gethostbyaddr(ip)
            if h and h.strip() and h.strip() != ip:
                dns_res[0] = h.strip()
        except Exception:
            pass
            
    th = threading.Thread(target=dns_worker, daemon=True)
    th.start()
    th.join(timeout=0.8)
    
    if dns_res[0]:
        clean = dns_res[0]
        for suffix in [".lan", ".local", ".home", ".domain", ".gateway"]:
            if clean.lower().endswith(suffix):
                clean = clean[:-len(suffix)]
        if clean and clean.lower() not in _GENERIC_HOSTNAMES:
            resolved_name = clean
            verified_identity = True

    # Step 2: NetBIOS Node Status (UDP 137)
    if not resolved_name or resolved_name.lower().startswith("device ("):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.15)
                query = b"\x82\x28\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00\x00!\x00\x01"
                s.sendto(query, (ip, 137))
                resp, _ = s.recvfrom(1024)
                if len(resp) >= 73:
                    num_names = resp[56]
                    if num_names > 0:
                        nb_name = resp[57:72].decode("latin1", errors="ignore").strip()
                        if nb_name and not nb_name.startswith("\x00") and nb_name.lower() not in _GENERIC_HOSTNAMES:
                            resolved_name = nb_name
                            verified_identity = True
        except Exception:
            pass

    # Step 3: mDNS PTR query (UDP 5353)
    if not resolved_name or resolved_name.lower().startswith("device ("):
        try:
            import struct
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.15)
                parts = ip.split(".")[::-1]
                qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in parts) + b"\x07in-addr\x04arpa\x00"
                packet = struct.pack(">HHHHHH", 0x1234, 0x0000, 1, 0, 0, 0) + qname + struct.pack(">HH", 12, 1)
                s.sendto(packet, (ip, 5353))
                resp, _ = s.recvfrom(1024)
                if resp and b".local" in resp:
                    idx = resp.find(b".local")
                    start = max(0, idx - 40)
                    chunk = resp[start:idx].decode("latin1", errors="ignore")
                    m = re.findall(r"[a-zA-Z0-9_\-]+", chunk)
                    if m and m[-1].lower() not in _GENERIC_HOSTNAMES:
                        resolved_name = m[-1]
                        verified_identity = True
        except Exception:
            pass

    # Step 4: Cross-reference with Connected/Paired devices ONLY when hardware OUI confirms vendor (never guess randomized MACs)
    is_gateway = ip.endswith(".1")
    if not is_gateway and (not resolved_name or resolved_name.lower().startswith("device (") or resolved_name.lower() in _GENERIC_HOSTNAMES):
        try:
            mac = cur_mac
            vendor = None
            is_randomized_mac = bool(mac and len(mac) >= 2 and mac[1].lower() in ("2", "6", "a", "e"))
            if mac and not is_randomized_mac:
                oui = ":".join(mac.split(":")[:3]).lower()
                vendor = _VENDOR_OUIs.get(oui)

            if vendor:
                candidate_devices = get_known_mobile_devices()
                vendor_matches = []
                v_low = vendor.lower()
                for cand in candidate_devices:
                    c_low = cand.lower()
                    if (
                        v_low in c_low
                        or ("xiaomi" in v_low and any(k in c_low for k in ("redmi", "poco", "xiaomi")))
                        or ("samsung" in v_low and ("samsung" in c_low or "galaxy" in c_low))
                        or ("apple" in v_low and any(k in c_low for k in ("iphone", "ipad", "apple")))
                    ):
                        vendor_matches.append(cand)
                if len(vendor_matches) == 1:
                    resolved_name = vendor_matches[0]
                    verified_identity = True
                else:
                    resolved_name = f"{vendor} Phone ({ip})"
        except Exception:
            pass

    if mcast_hints := getattr(resolve_lan_device_name, "_pending_hints", None):
        if isinstance(mcast_hints, dict) and ip in mcast_hints and not resolved_name:
            resolved_name = mcast_hints[ip]
            verified_identity = True

    if not resolved_name:
        resolved_name = f"Device ({ip})"

    if verified_identity and cur_mac:
        verify_lan_device_identity(ip, resolved_name, mac=cur_mac)
    return resolved_name

def _probe_ssdp_and_mdns_hints(timeout: float = 0.7) -> dict[str, str]:
    """Send lightweight SSDP + mDNS multicast probes to learn friendly device names on Wi-Fi."""
    hints: dict[str, str] = {}
    # 1. Multicast mDNS query (_services._dns-sd._udp.local + _googlecast._tcp.local)
    try:
        import struct
        def _dns_label(name: str) -> bytes:
            return b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".")) + b"\x00"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as ms:
            ms.settimeout(min(0.45, timeout))
            for svc_name in ("_services._dns-sd._udp.local", "_googlecast._tcp.local", "_device-info._tcp.local"):
                pkt = struct.pack(">HHHHHH", 0x0000, 0x0000, 1, 0, 0, 0) + _dns_label(svc_name) + struct.pack(">HH", 12, 1)
                try:
                    ms.sendto(pkt, ("224.0.0.251", 5353))
                except Exception:
                    pass
            end_m = time.time() + min(0.45, timeout)
            while time.time() < end_m:
                try:
                    data, addr = ms.recvfrom(2048)
                    ip = addr[0]
                    if ip not in hints:
                        raw_txt = data.decode("latin1", errors="ignore")
                        m = re.findall(r"fn=([A-Za-z0-9 _\-\']{2,40})|md=([A-Za-z0-9 _\-\']{2,40})|([A-Za-z0-9\-]{3,32})\.local", raw_txt)
                        for g1, g2, g3 in m:
                            cand = (g1 or g2 or g3).strip()
                            if cand and not cand.startswith("_") and cand.lower() not in _GENERIC_HOSTNAMES:
                                hints[ip] = cand
                                break
                except socket.timeout:
                    break
                except Exception:
                    break
    except Exception:
        pass

    # 2. SSDP UPnP multicast M-SEARCH
    try:
        import urllib.request
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as s:
            s.settimeout(timeout)
            msg = (
                "M-SEARCH * HTTP/1.1\r\n"
                "HOST: 239.255.255.250:1900\r\n"
                "MAN: \"ssdp:discover\"\r\n"
                "MX: 1\r\n"
                "ST: ssdp:all\r\n\r\n"
            ).encode("ascii")
            s.sendto(msg, ("239.255.255.250", 1900))
            end_t = time.time() + timeout
            seen_locs = set()
            while time.time() < end_t:
                try:
                    data, addr = s.recvfrom(2048)
                    ip = addr[0]
                    text = data.decode("utf-8", errors="ignore")
                    loc_m = re.search(r"LOCATION:\s*(http://[^\r\n]+)", text, re.IGNORECASE)
                    if loc_m:
                        loc = loc_m.group(1).strip()
                        if (ip, loc) not in seen_locs:
                            seen_locs.add((ip, loc))
                            if ip not in hints and len(seen_locs) <= 8:
                                try:
                                    with urllib.request.urlopen(loc, timeout=0.35) as resp:
                                        xml_raw = resp.read(8192).decode("utf-8", errors="ignore")
                                    fn = re.search(r"<friendlyName>([^<]+)</friendlyName>", xml_raw)
                                    mn = re.search(r"<modelName>([^<]+)</modelName>", xml_raw)
                                    cand = (mn.group(1) if mn else (fn.group(1) if fn else "")).strip()
                                    if cand and cand.lower() not in _GENERIC_HOSTNAMES:
                                        hints[ip] = cand
                                except Exception:
                                    pass
                except socket.timeout:
                    break
                except Exception:
                    break
    except Exception:
        pass
    return hints


def get_connected_wifi_ssid_and_gateway() -> tuple[str, str]:
    """Return (connected_wifi_ssid, default_gateway_ip) for detecting tethered phone hotspots across OSes."""
    try:
        from platform_utils import get_wifi_ssid_and_gateway
        return get_wifi_ssid_and_gateway()
    except Exception:
        return "", ""


def scan_lan_subnet() -> list[dict]:
    """
    Perform a fast multi-threaded scan across ALL local Wi-Fi and Mobile Hotspot /24 subnets.
    Uses ICMP ping + TCP wake probe + post-ping ARP sweep so sleeping/ICMP-silent phones are still detected.
    """
    import subprocess
    import concurrent.futures

    prefixes = _get_local_subnet_prefixes()
    if not prefixes:
        return []
    local_ips = get_local_ips()
    mcast_hints = _probe_ssdp_and_mdns_hints(timeout=0.55)

    active_by_ip: dict[str, dict] = {}
    lock = threading.Lock()

    def _inspect_and_add(ip: str, hint_name: str = ""):
        if not ip or ip in local_ips or ip in active_by_ip:
            return
        name = hint_name or resolve_lan_device_name(ip)
        if hint_name and name.startswith("Device ("):
            name = hint_name
        assistant_installed = False
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.15)
                s.connect((ip, 12345))
                s.sendall(b"PROBE_ASSISTANT")
                resp = s.recv(1024)
                if b"ASSISTANT_READY" in resp:
                    assistant_installed = True
        except Exception:
            pass

        if is_self_device(ip, name):
            return
        if is_likely_router_ip(ip, name, assistant_installed=assistant_installed):
            return

        with lock:
            if ip not in active_by_ip:
                active_by_ip[ip] = {
                    "Name": name,
                    "Id": ip,
                    "Type": "LAN",
                    "assistant_installed": assistant_installed,
                    "is_hotspot_peer": is_hotspot_ip(ip),
                }

    def ping_worker(ip):
        if ip in local_ips:
            return
        try:
            if sys.platform == "win32":
                cmd = ["ping", "-n", "1", "-w", "220", ip]
            else:
                cmd = ["ping", "-c", "1", "-W", "1", ip]

            res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0:
                _inspect_and_add(ip, mcast_hints.get(ip, ""))
            elif is_hotspot_ip(ip):
                # Trigger fast 1ms non-blocking UDP wake so ARP resolves without blocking TCP timeouts
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as ws:
                        ws.sendto(b"\x00", (ip, 5353))
                except Exception:
                    pass
        except Exception:
            pass

    candidate_ips = []
    for subnet_prefix in prefixes[:3]:
        for i in range(1, 255):
            ip = f"{subnet_prefix}.{i}"
            if ip not in local_ips:
                candidate_ips.append(ip)

    with concurrent.futures.ThreadPoolExecutor(max_workers=96) as executor:
        list(executor.map(ping_worker, candidate_ips))

    # Post-ping ARP / Neighbor table sweep across all OSes: catches phones even when ICMP is blocked
    try:
        from platform_utils import get_arp_entries
        for arp_ip, _ in get_arp_entries():
            if arp_ip not in local_ips and arp_ip not in active_by_ip and any(arp_ip.startswith(p + ".") for p in prefixes):
                _inspect_and_add(arp_ip, mcast_hints.get(arp_ip, ""))
    except Exception:
        pass

    for hip, hname in mcast_hints.items():
        if hip not in local_ips and hip not in active_by_ip:
            _inspect_and_add(hip, hname)

    return list(active_by_ip.values())
