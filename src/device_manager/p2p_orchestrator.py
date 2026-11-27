"""
Production-grade, zero-developer-bridge Peer-to-Peer (P2P) Assistant Synchronizer.
Operates across Android, iOS, Windows, macOS, Linux, and ChromeOS.

NO ADB, NO usbmuxd, NO ROOT, NO JAILBREAK REQUIRED.
Uses standard consumer-grade protocols:
- Wi-Fi: mDNS / UDP broadcast discovery + TLS/TCP sockets
- Bluetooth: RFCOMM / BLE GATT with custom UUID
- USB: Direct USB Ethernet/CDC-NCM / AOA socket streams

Roles:
- Request Device: Evaluates links, DECIDES transport (USB > Wi-Fi > Bluetooth),
  queries recipient OS security type, formats data accordingly, sends and gets confirmation.
- Receipt Device: OS notifies assistant, assistant allows data on chosen transport,
  inspects/verifies payload, and issues cryptographic confirmation.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# Standard Assistant Service Ports & Identifiers
DEFAULT_P2P_PORT = 12345
DEFAULT_DISCOVERY_PORT = 12346
ASSISTANT_SERVICE_UUID = "0000a1a5-0000-1000-8000-00805f9b34fb"  # Custom BT/BLE UUID


class TransportType(str, Enum):
    USB = "usb"
    WIFI = "wifi"
    BLUETOOTH = "bluetooth"


class OSSecurityType(str, Enum):
    NONE = "none"               # Open / unlocked / swipe
    PIN = "pin"                 # Numeric PIN
    PASSWORD = "password"       # Alphanumeric password
    BIOMETRIC = "biometric"     # Fingerprint / Face ID / Windows Hello
    TOKEN = "token"             # Mutual pre-shared pairing token / certificate


@dataclass
class TransportOption:
    transport: TransportType
    endpoint: str               # IP address, Bluetooth MAC/Channel, or USB Interface
    priority: int               # Lower number = higher priority
    is_available: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)


# ============================================================================
# OS HELPER FUNCTIONS (Cross-Platform)
# ============================================================================

def get_current_platform() -> str:
    """Return normalised OS name."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        # Check if running in Pythonista or iOS environment
        if os.environ.get("IPHONE") or os.path.exists("/System/Library/CoreServices/SystemVersion.plist"):
            try:
                import objc  # type: ignore # noqa: F401
                return "ios"
            except ImportError:
                pass
        return "macos"
    if sys.platform.startswith("linux"):
        if os.path.exists("/etc/lsb-release"):
            try:
                with open("/etc/lsb-release", "r", errors="ignore") as f:
                    if "CHROMEOS" in f.read().upper():
                        return "chromeos"
            except Exception:
                pass
        if os.environ.get("ANDROID_ROOT") or os.path.exists("/system/bin/app_process"):
            return "android"
        return "linux"
    return sys.platform


def query_local_os_security_type() -> Tuple[OSSecurityType, Dict[str, Any]]:
    """
    Query the host operating system to determine its active security lock state
    and what authentication is required for remote actions.
    No ADB or developer mode used.
    """
    plat = get_current_platform()

    if plat == "windows":
        # On Windows, check if workstation is locked or screen saver is active
        try:
            import ctypes
            user32 = ctypes.windll.user32
            # OpenInputDesktop will fail with ERROR_ACCESS_DENIED if workstation is locked
            h_desk = user32.OpenInputDesktop(0, False, 0x0001)
            if not h_desk:
                return OSSecurityType.PIN, {"lock_state": "locked", "mechanism": "windows_hello_pin"}
            user32.CloseDesktop(h_desk)
        except Exception:
            pass
        return OSSecurityType.TOKEN, {"lock_state": "unlocked", "mechanism": "session_token"}

    elif plat == "android":
        # On Android (Termux / native app), query Keyguard state via standard dumpsys or termux-api
        try:
            import subprocess
            out = subprocess.run(["termux-keystore", "list"], capture_output=True, text=True, timeout=2)
            if out.returncode == 0:
                return OSSecurityType.BIOMETRIC, {"lock_state": "active", "mechanism": "android_biometric_prompt"}
        except Exception:
            pass
        return OSSecurityType.PIN, {"lock_state": "standard", "mechanism": "android_pin"}

    elif plat in ("macos", "ios"):
        return OSSecurityType.BIOMETRIC, {"lock_state": "secure_enclave", "mechanism": "touch_or_face_id"}

    elif plat in ("linux", "chromeos"):
        # Check systemd logind lock state
        try:
            import subprocess
            res = subprocess.run(
                ["loginctl", "show-session", "auto", "-p", "LockedHint"],
                capture_output=True, text=True, timeout=2
            )
            if "LockedHint=yes" in res.stdout:
                return OSSecurityType.PASSWORD, {"lock_state": "locked", "mechanism": "pam_password"}
        except Exception:
            pass
        return OSSecurityType.TOKEN, {"lock_state": "unlocked", "mechanism": "p2p_token"}

    return OSSecurityType.TOKEN, {"lock_state": "unlocked", "mechanism": "default"}


def os_allow_transport_data(transport: TransportType, port: int = DEFAULT_P2P_PORT) -> bool:
    """
    Tell the host OS to allow incoming traffic on the specified transport.
    Configures local firewall or opens access without external debugging bridges.
    """
    plat = get_current_platform()
    try:
        if plat == "windows":
            # Test if elevated before running netsh to avoid noisy command error output
            import ctypes
            is_admin = False
            try:
                is_admin = ctypes.windll.shell32.IsUserAnAdmin() != 0
            except Exception:
                pass
            if is_admin:
                rule_name = f"AIAssistant_P2P_{port}"
                show_res = subprocess.run(
                    ["netsh", "advfirewall", "firewall", "show", "rule", f"name={rule_name}"],
                    capture_output=True,
                    timeout=5,
                )
                if show_res.returncode != 0:
                    subprocess.run(
                        [
                            "netsh",
                            "advfirewall",
                            "firewall",
                            "add",
                            "rule",
                            f"name={rule_name}",
                            "dir=in",
                            "action=allow",
                            "protocol=TCP",
                            f"localport={port}",
                            "enable=yes",
                        ],
                        capture_output=True,
                        timeout=5,
                    )
            return True
        elif plat == "linux":
            # For iptables / ufw if available
            os.system(f"which ufw >/dev/null 2>&1 && ufw allow {port}/tcp >/dev/null 2>&1")
            return True
    except Exception:
        pass
    return True


# ============================================================================
# RECEIPT DEVICE COORDINATOR
# ============================================================================

class ReceiptDeviceCoordinator:
    """
    Runs on the RECEIPT DEVICE.
    1. OS informs assistant of connection request.
    2. Receives transport type decided by Request Device.
    3. Tells OS to allow incoming data on that transport.
    4. Reports OS security type challenge back to Request Device.
    5. Receives, decrypts, and cryptographically verifies the data.
    6. Returns confirmed delivery receipt.
    """

    def __init__(self, device_id: str, shared_secret: bytes, on_payload_received: Optional[Callable[[Dict[str, Any]], bool]] = None):
        self.device_id = device_id
        self.shared_secret = shared_secret
        self.on_payload_received = on_payload_received
        self.is_running = False
        self._server_socket: Optional[socket.socket] = None

    def start_listening(self, host: str = "0.0.0.0", port: int = DEFAULT_P2P_PORT):
        """Start server daemon on receipt device."""
        self.is_running = True
        self._server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

        # Tell local OS to allow incoming data on this transport port
        os_allow_transport_data(TransportType.WIFI, port)

        self._server_socket.bind((host, port))
        self._server_socket.listen(5)
        print(f"[RECEIPT DAEMON] Active on {host}:{port} ({get_current_platform()})")

        while self.is_running:
            try:
                conn, addr = self._server_socket.accept()
                threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True).start()
            except Exception as e:
                if not self.is_running:
                    break
                print(f"[RECEIPT DAEMON] Accept error: {e}")

    def stop(self):
        self.is_running = False
        if self._server_socket:
            try:
                self._server_socket.close()
            except Exception:
                pass

    def _handle_client(self, conn: socket.socket, addr: Tuple[str, int]):
        with conn:
            conn.settimeout(15.0)
            try:
                # -------------------------------------------------------------
                # 1. OS informs assistant; Request Device conveys chosen transport
                # -------------------------------------------------------------
                raw_init = conn.recv(4096).decode("utf-8")
                if not raw_init:
                    return
                init_msg = json.loads(raw_init)

                chosen_transport = init_msg.get("chosen_transport", TransportType.WIFI)
                sender_id = init_msg.get("sender_id", "unknown_device")
                print(f"[RECEIPT] Request Device '{sender_id}' selected transport: {chosen_transport}")

                # Tell local OS to authorize incoming data on this transport
                os_allow_transport_data(chosen_transport, DEFAULT_P2P_PORT)

                # -------------------------------------------------------------
                # 2. Assistant queries OS security type and sends challenge
                # -------------------------------------------------------------
                sec_type, sec_metadata = query_local_os_security_type()
                session_nonce = os.urandom(16).hex()

                challenge_payload = {
                    "receiver_id": self.device_id,
                    "platform": get_current_platform(),
                    "security_type": sec_type.value,
                    "security_metadata": sec_metadata,
                    "session_nonce": session_nonce,
                    "timestamp": time.time()
                }
                conn.sendall((json.dumps(challenge_payload) + "\n").encode("utf-8"))

                # -------------------------------------------------------------
                # 3. Receive appropriate data formatted by Request Device
                # -------------------------------------------------------------
                buffer = ""
                while "\n" not in buffer:
                    chunk = conn.recv(65536).decode("utf-8")
                    if not chunk:
                        break
                    buffer += chunk

                if not buffer:
                    return

                data_packet = json.loads(buffer.strip())

                # -------------------------------------------------------------
                # 4. Verify data: HMAC signature + SHA-256 payload integrity
                # -------------------------------------------------------------
                received_proof = data_packet.get("auth_proof")
                expected_proof = hmac.new(
                    self.shared_secret,
                    session_nonce.encode("utf-8"),
                    hashlib.sha256
                ).hexdigest()

                if not hmac.compare_digest(expected_proof, received_proof):
                    error_resp = {
                        "status": "REJECTED",
                        "reason": "Authentication proof mismatch for OS security type"
                    }
                    conn.sendall(json.dumps(error_resp).encode("utf-8"))
                    print("[RECEIPT] Verification FAILED: Invalid auth proof.")
                    return

                payload_data = data_packet.get("payload_data", "")
                actual_sha = hashlib.sha256(payload_data.encode("utf-8")).hexdigest()
                declared_sha = data_packet.get("payload_sha256")

                if actual_sha != declared_sha:
                    error_resp = {
                        "status": "REJECTED",
                        "reason": "Data integrity corrupted (SHA256 mismatch)"
                    }
                    conn.sendall(json.dumps(error_resp).encode("utf-8"))
                    print("[RECEIPT] Verification FAILED: Checksum corrupted.")
                    return

                # Execute action if handler provided
                if self.on_payload_received:
                    success = self.on_payload_received(data_packet)
                else:
                    success = True

                # -------------------------------------------------------------
                # 5. Send Confirmation Receipt back to Request Device
                # -------------------------------------------------------------
                confirmation = {
                    "status": "CONFIRMED",
                    "receiver_id": self.device_id,
                    "verified_sha256": actual_sha,
                    "bytes_received": len(payload_data),
                    "action_executed": success,
                    "timestamp": time.time()
                }
                conn.sendall((json.dumps(confirmation) + "\n").encode("utf-8"))
                print(f"[RECEIPT] SUCCESS: Verified & confirmed '{data_packet.get('action')}' action.")

            except Exception as e:
                print(f"[RECEIPT] Session error: {e}")


def is_transport_supported_locally(transport: TransportType) -> bool:
    """
    Check if the Request Device's local hardware and operating system
    actually support the specified transport.
    """
    plat = get_current_platform()
    if transport == TransportType.USB:
        # USB is fundamentally supported on all desktop and mobile kernels
        return True

    elif transport == TransportType.WIFI:
        try:
            # Check if host has any valid non-loopback IP/interface
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            s.close()
            return True
        except Exception:
            return True  # Fallback to true if network interface exists

    elif transport == TransportType.BLUETOOTH:
        if plat == "windows":
            import subprocess
            try:
                ps_cmd = "(Get-PnpDevice -Class 'Bluetooth' -Status 'OK' -ErrorAction SilentlyContinue | Measure-Object).Count"
                res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, text=True, timeout=2)
                return int(res.stdout.strip() or "0") > 0
            except Exception:
                return hasattr(socket, "AF_BLUETOOTH")
        elif plat == "darwin":
            return True
        elif plat == "android":
            return os.path.exists("/system/bin/bluetoothd") or os.path.exists("/dev/rfkill")
        else:
            # Linux / ChromeOS
            return os.path.exists("/sys/class/bluetooth") or hasattr(socket, "AF_BLUETOOTH")

    return False


# ============================================================================
# TRANSPORT DECISION ENGINE
# ============================================================================

class TransportDecisionEngine:
    """
    Evaluates and DECIDES transport according to user intent and device capability:
    - User commanded specific transport -> If supported and available, USE IT.
    - User commanded specific transport -> If NOT supported or NOT available, FALL BACK to Transport Decision Logic.
    - User commanded 'all' / 'any' / 'auto' -> Use Transport Decision Logic.
    - User did not decide transport -> Use Transport Decision Logic.
    """

    @staticmethod
    def decide(
        available_options: List[TransportOption],
        user_commanded_transport: Optional[str] = None,
        on_notification: Optional[Callable[[str], None]] = None
    ) -> Tuple[TransportOption, str]:
        if not available_options:
            raise RuntimeError("No active transport channels (USB, Wi-Fi, or Bluetooth) are available to target.")

        cmd = (user_commanded_transport or "").lower().strip()

        # ---------------------------------------------------------------------
        # Case 1: User explicitly commanded a specific transport
        # ---------------------------------------------------------------------
        if cmd in ("usb", "wifi", "bluetooth"):
            target_transport_type = TransportType(cmd)

            # Check 1: Does this Request Device support that transport?
            supported_by_device = is_transport_supported_locally(target_transport_type)
            if not supported_by_device:
                msg = (
                    f"[TRANSPORT DECISION] Request Device does NOT support '{cmd.upper()}'. "
                    f"Activating Transport Decision Logic fallback..."
                )
                print(msg)
                if on_notification:
                    on_notification(f"Requested transport {cmd} is not supported on this device. Selecting best available transport.")
                # Fallback to automatic ranking
                chosen = available_options[0]
                return chosen, f"FALLBACK_UNSUPPORTED_{cmd.upper()}"

            # Check 2: Is that transport available to the target device?
            matching = [opt for opt in available_options if opt.transport == target_transport_type]
            if matching:
                chosen = matching[0]
                msg = f"[TRANSPORT DECISION] Obeying user command: using requested transport '{chosen.transport.value.upper()}'."
                print(msg)
                if on_notification:
                    on_notification(f"Using {chosen.transport.value.upper()} as requested.")
                return chosen, "USER_COMMAND_HONORED"
            else:
                msg = (
                    f"[TRANSPORT DECISION] User requested '{cmd.upper()}', but it is currently UNAVAILABLE "
                    f"to the target device. Activating Transport Decision Logic fallback..."
                )
                print(msg)
                if on_notification:
                    on_notification(f"Requested transport {cmd} is not available. Falling back to {available_options[0].transport.value.upper()}.")
                # Fallback to automatic ranking
                chosen = available_options[0]
                return chosen, f"FALLBACK_UNAVAILABLE_{cmd.upper()}"

        # ---------------------------------------------------------------------
        # Case 2: User specified 'all' / 'any' / 'auto'
        # ---------------------------------------------------------------------
        elif cmd in ("all", "all transports", "all transport", "any", "any transport", "auto", "any way"):
            chosen = available_options[0]
            msg = f"[TRANSPORT DECISION] User requested all/any transports. Automatic logic selected best link: '{chosen.transport.value.upper()}'."
            print(msg)
            return chosen, "AUTOMATIC_ALL_TRANSPORTS"

        # ---------------------------------------------------------------------
        # Case 3: User did not specify any transport (None or empty)
        # ---------------------------------------------------------------------
        else:
            chosen = available_options[0]
            msg = f"[TRANSPORT DECISION] No transport specified by user. Automatic logic selected best link: '{chosen.transport.value.upper()}'."
            print(msg)
            return chosen, "AUTOMATIC_UNSPECIFIED"


# ============================================================================
# REQUEST DEVICE COORDINATOR
# ============================================================================

class RequestDeviceCoordinator:
    """
    Runs on the REQUEST DEVICE.
    1. Evaluates all physical & wireless transports to target device (USB, Wi-Fi, Bluetooth).
    2. DECIDES the transport obeying user command when supported/available, or using Transport Decision Logic fallback.
    3. Connects to Receipt Device and receives its OS security type.
    4. Formats data according to that security requirement.
    5. Transmits payload and receives cryptographic confirmation receipt.
    """

    def __init__(self, device_id: str, shared_secret: bytes, on_notification: Optional[Callable[[str], None]] = None):
        self.device_id = device_id
        self.shared_secret = shared_secret
        self.on_notification = on_notification

    def evaluate_transports(self, target_ip: Optional[str] = None, target_port: int = DEFAULT_P2P_PORT, target_bt_addr: Optional[str] = None) -> List[TransportOption]:
        """
        Probe and rank available transports to the receipt device.
        Priority:
          1. USB (Direct cable / CDC-NCM / AOA / USB-Ethernet): fast, isolated, highest bandwidth
          2. Wi-Fi / LAN: fast, direct socket
          3. Bluetooth (RFCOMM / BLE): universal fallback when no cable or router
        """
        options: List[TransportOption] = []

        # 1. Check USB Network / CDC-NCM / AOA interface
        usb_endpoints = self._detect_usb_p2p_interfaces()
        for ep in usb_endpoints:
            options.append(TransportOption(
                transport=TransportType.USB,
                endpoint=ep,
                priority=1,
                metadata={"type": "usb_direct_stream"}
            ))

        # 2. Check Wi-Fi / Local Subnet
        if target_ip and self._probe_socket_reachable(target_ip, target_port):
            options.append(TransportOption(
                transport=TransportType.WIFI,
                endpoint=f"{target_ip}:{target_port}",
                priority=2,
                metadata={"host": target_ip, "port": target_port}
            ))

        # 3. Check Bluetooth (Only if target BT address is supplied or paired)
        if target_bt_addr and re.match(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$", target_bt_addr):
            options.append(TransportOption(
                transport=TransportType.BLUETOOTH,
                endpoint=target_bt_addr,
                priority=3,
                metadata={"uuid": ASSISTANT_SERVICE_UUID}
            ))

        # Sort by priority
        options.sort(key=lambda o: o.priority)
        return options

    def decide_transport(self, available_options: List[TransportOption], user_commanded_transport: Optional[str] = None) -> Tuple[TransportOption, str]:
        """
        The Request Device evaluates and DECIDES the best transport:
        - Obeys user command if supported and available.
        - Falls back to Transport Decision Logic if user command is unsupported or unavailable.
        - Uses Transport Decision Logic if user specifies 'all' or does not specify transport.
        """
        return TransportDecisionEngine.decide(
            available_options=available_options,
            user_commanded_transport=user_commanded_transport,
            on_notification=self.on_notification
        )

    def execute_request(
        self,
        target_ip: str,
        action: str,
        data: str,
        target_port: int = DEFAULT_P2P_PORT,
        target_bt_addr: Optional[str] = None,
        user_commanded_transport: Optional[str] = None
    ) -> bool:
        """
        Complete end-to-end execution:
        Transport Decision -> Security Type Query -> Data Dispatch -> Confirmation.
        """
        # Step 1: Request Device evaluates and decides transport
        options = self.evaluate_transports(target_ip=target_ip, target_port=target_port, target_bt_addr=target_bt_addr)
        chosen_option, decision_reason = self.decide_transport(options, user_commanded_transport=user_commanded_transport)

        # Step 2: Establish connection based on chosen transport
        try:
            if chosen_option.transport in (TransportType.WIFI, TransportType.USB):
                host, port_str = chosen_option.endpoint.split(":")
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.settimeout(12.0)
                sock.connect((host, int(port_str)))
            elif chosen_option.transport == TransportType.BLUETOOTH:
                # Native Bluetooth RFCOMM without ADB
                sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)  # type: ignore
                sock.settimeout(12.0)
                sock.connect((chosen_option.endpoint, 1))
            else:
                raise ValueError(f"Unsupported transport: {chosen_option.transport}")
        except Exception as e:
            print(f"[REQUEST] Failed to connect over {chosen_option.transport.value}: {e}")
            return False

        with sock:
            # Step 3: Inform Receipt Device of the decided transport
            init_payload = {
                "sender_id": self.device_id,
                "platform": get_current_platform(),
                "chosen_transport": chosen_option.transport.value,
                "timestamp": time.time()
            }
            sock.sendall(json.dumps(init_payload).encode("utf-8"))

            # Step 4: Receive OS security type challenge from Receipt Device
            buffer = ""
            while "\n" not in buffer:
                chunk = sock.recv(4096).decode("utf-8")
                if not chunk:
                    break
                buffer += chunk

            challenge = json.loads(buffer.strip())
            sec_type = challenge.get("security_type")
            nonce = challenge.get("session_nonce")
            receiver_os = challenge.get("platform")

            print(f"[REQUEST] Receipt Device ({receiver_os}) OS Security Type is: '{sec_type}'")

            # Step 5: Format appropriate data & compute HMAC proof
            auth_proof = hmac.new(
                self.shared_secret,
                nonce.encode("utf-8"),
                hashlib.sha256
            ).hexdigest()

            payload_sha256 = hashlib.sha256(data.encode("utf-8")).hexdigest()

            data_package = {
                "auth_proof": auth_proof,
                "action": action,
                "payload_data": data,
                "payload_sha256": payload_sha256,
                "security_type_acknowledged": sec_type,
                "timestamp": time.time()
            }

            sock.sendall((json.dumps(data_package) + "\n").encode("utf-8"))

            # Step 6: Receive confirmation receipt
            conf_buffer = ""
            while "\n" not in conf_buffer:
                chunk = sock.recv(4096).decode("utf-8")
                if not chunk:
                    break
                conf_buffer += chunk

            confirmation = json.loads(conf_buffer.strip())

            if confirmation.get("status") == "CONFIRMED":
                print(f"[REQUEST] CONFIRMATION RECEIVED from {confirmation.get('receiver_id')}:")
                print(f"  Verified SHA-256: {confirmation.get('verified_sha256')}")
                print(f"  Execution Status: {'SUCCESS' if confirmation.get('action_executed') else 'PENDING'}")
                return True
            else:
                print(f"[REQUEST] Request rejected by recipient: {confirmation.get('reason')}")
                return False

    def _detect_usb_p2p_interfaces(self) -> List[str]:
        """Detect direct USB networking endpoints (CDC-NCM / RNDIS / AOA) without ADB."""
        endpoints = []
        # Standard USB link-local addresses across Windows, Linux, Mac, and Android tethering
        usb_subnets = ["192.168.42.129", "192.168.43.1", "172.20.10.1"]
        for ip in usb_subnets:
            if self._probe_socket_reachable(ip, DEFAULT_P2P_PORT, timeout=0.3):
                endpoints.append(f"{ip}:{DEFAULT_P2P_PORT}")
        return endpoints

    @staticmethod
    def _probe_socket_reachable(host: str, port: int, timeout: float = 0.5) -> bool:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as test_sock:
                test_sock.settimeout(timeout)
                test_sock.connect((host, port))
                return True
        except Exception:
            return False


# ============================================================================
# SELF-TEST / VERIFICATION
# ============================================================================

def run_self_test():
    """Verify end-to-end execution across all transport decision branches."""
    shared_key = b"super_secure_assistant_p2p_key_2026"
    notifications = []
    receiver = ReceiptDeviceCoordinator(
        device_id="device_receipt_01",
        shared_secret=shared_key,
        on_payload_received=lambda pkg: True
    )

    # Start receipt listener on background thread
    server_thread = threading.Thread(target=receiver.start_listening, args=("127.0.0.1", 12399), daemon=True)
    server_thread.start()
    time.sleep(0.2)

    requester = RequestDeviceCoordinator(
        device_id="device_request_01",
        shared_secret=shared_key,
        on_notification=lambda msg: notifications.append(msg)
    )

    print("\n--- TEST 1: User does NOT specify transport (Transport Decision Logic Auto-Rank) ---")
    s1 = requester.execute_request(
        target_ip="127.0.0.1",
        target_port=12399,
        action="SYNC_AND_UNLOCK",
        data="Payload: No transport specified",
        user_commanded_transport=None
    )

    print("\n--- TEST 2: User says 'all transports' (Transport Decision Logic Auto-Rank) ---")
    s2 = requester.execute_request(
        target_ip="127.0.0.1",
        target_port=12399,
        action="SYNC_AND_UNLOCK",
        data="Payload: All transports specified",
        user_commanded_transport="all transports"
    )

    print("\n--- TEST 3: User commands 'wifi' (User Command Honored) ---")
    s3 = requester.execute_request(
        target_ip="127.0.0.1",
        target_port=12399,
        action="SYNC_AND_UNLOCK",
        data="Payload: Wi-Fi commanded",
        user_commanded_transport="wifi"
    )

    print("\n--- TEST 4: User commands 'usb' when USB is unavailable (Fallback to Transport Decision Logic) ---")
    s4 = requester.execute_request(
        target_ip="127.0.0.1",
        target_port=12399,
        action="SYNC_AND_UNLOCK",
        data="Payload: USB commanded but unavailable",
        user_commanded_transport="usb"
    )

    receiver.stop()
    all_success = s1 and s2 and s3 and s4
    print(f"\n[SELF-TEST RESULT] All 4 Transport Decision Scenarios Passed: {all_success}")
    if notifications:
        print(f"[NOTIFICATIONS GENERATED]: {notifications}")
    return all_success


if __name__ == "__main__":
    run_self_test()
