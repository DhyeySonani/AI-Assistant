"""
Android Platform Adapter.
Handles Android smartphone and tablet unlock across USB (ADB), Wireless ADB over Wi-Fi & Hotspot,
native local execution, and Bluetooth HID.
Supports:
- Zero-credential unlock for swipe / unencrypted keyguards
- Automated PIN & Password injection via Wireless ADB and USB ADB
- Device unlocking over same Wi-Fi and Mobile Hotspot
- Local Android host unlock (when running on device via Termux/Python)
- Gesture pattern simulation via touch coordinate swipes
- Assistant Remote Socket fallback
- Bluetooth HID Virtual Keyboard fallback for non-ADB connections
"""

import os
import re
import subprocess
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


class AndroidAdapter(BasePlatformAdapter):
    @property
    def platform(self) -> Platform:
        return Platform.ANDROID

    def _get_adb_path(self, transports: Optional[Dict[str, Any]] = None) -> str:
        """Resolve the path to the ADB binary, preferring detected transports if present."""
        if transports and "usb" in transports:
            usb_t = transports["usb"]
            if hasattr(usb_t, "_adb_path") and usb_t._adb_path:
                return usb_t._adb_path
        try:
            from device_manager.transports.usb_transport import UsbTransport
            return UsbTransport()._find_adb_path()
        except Exception:
            return "adb"

    def _kill_adb_server(self, adb_bin: str) -> None:
        """Keep ADB background daemon persistent across operations to eliminate 15s cold-start latency."""
        pass

    def _is_local(self, device: DeviceRecord) -> bool:
        if device.metadata.get("is_host"):
            return True
        if device.device_id in ["host_local", "win_local", "local_android"]:
            return True
        if device.ip_address in ["127.0.0.1", "localhost"]:
            return True
        return False

    def get_lock_details_from_serial(self, adb_bin: str, target_serial: str) -> Dict[str, Any]:
        """Fast and reliable keyguard and screen inspection via dumpsys window policy and biometric."""
        if not target_serial:
            return {"showing": False, "secure": False, "screen_off": False, "biometric": None, "adb_connected": False, "adb_unauthorized": False}

        # Check ADB responsiveness and authorization first
        adb_connected = False
        adb_unauthorized = False
        try:
            st_res = subprocess.run([adb_bin, "-s", target_serial, "get-state"], capture_output=True, text=True, timeout=4)
            st_all = ((st_res.stdout or "") + (st_res.stderr or "")).lower()
            if st_res.returncode == 0 and "device" in (st_res.stdout or "").lower():
                adb_connected = True
            elif "unauthorized" in st_all:
                adb_unauthorized = True
        except Exception:
            pass

        if not adb_connected:
            return {
                "showing": True,
                "secure": True,
                "screen_off": True,
                "biometric": None,
                "adb_connected": False,
                "adb_unauthorized": adb_unauthorized,
            }

        screen_off = False
        is_showing = False
        is_secure = False
        bio_modality = None

        try:
            # 1. dumpsys window policy (runs in ~0.2s, avoids expensive wakelock dump)
            w_res = None
            w_out = ""
            for _ in range(2):
                try:
                    w_res = subprocess.run(
                        [adb_bin, "-s", target_serial, "shell", "dumpsys", "window", "policy"],
                        capture_output=True,
                        text=True,
                        timeout=8
                    )
                    if w_res.returncode == 0 and w_res.stdout:
                        w_out = w_res.stdout
                        break
                except Exception:
                    pass
                time.sleep(0.3)
            w_lower = w_out.lower()

            # Screen power state detection
            if (
                "screenstate=screen_state_off" in w_lower
                or "interactivestate=interactive_state_sleep" in w_lower
                or "minteractivestate=interactive_state_sleep" in w_lower
                or "mscreenon = false" in w_lower
                or "misscreenon = false" in w_lower
            ):
                screen_off = True
            elif (
                "screenstate=screen_state_on" in w_lower
                or "interactivestate=interactive_state_awake" in w_lower
                or "minteractivestate=interactive_state_awake" in w_lower
                or "mscreenon = true" in w_lower
                or "misscreenon = true" in w_lower
            ):
                screen_off = False

            # Keyguard showing detection
            # e.g. "showing=true", "mIsShowing=true", "mKeyguardShowing=true", "isKeyguardLocked=true"
            if (
                re.search(r"\bshowing=(?:true|TRUE)\b", w_out)
                or re.search(r"\bmIsShowing=(?:true|TRUE)\b", w_out)
                or re.search(r"\bmKeyguardShowing=(?:true|TRUE)\b", w_out)
                or re.search(r"\bisKeyguardLocked=(?:true|TRUE)\b", w_out)
            ):
                is_showing = True
            elif "showing=false" in w_lower or "misshowing=false" in w_lower:
                is_showing = False

            # Secure lockscreen detection
            if (
                re.search(r"\bsecure=(?:true|TRUE)\b", w_out)
                or re.search(r"\bmSimSecure=(?:true|TRUE)\b", w_out)
            ):
                is_secure = True
        except Exception as e:
            print(f"[AndroidAdapter] Error reading window policy: {e}")

        try:
            # 2. Biometric modalities (<0.2s)
            b_res = subprocess.run(
                [adb_bin, "-s", target_serial, "shell", "dumpsys", "biometric"],
                capture_output=True,
                text=True,
                timeout=8
            )
            b_out = b_res.stdout
            if "modality 10" in b_out:
                bio_modality = "face_and_fingerprint"
            elif "modality 2" in b_out:
                bio_modality = "fingerprint"
            elif "modality 8" in b_out:
                bio_modality = "face"
        except Exception:
            pass

        return {
            "showing": is_showing,
            "secure": is_secure,
            "screen_off": screen_off,
            "biometric": bio_modality,
            "adb_connected": True,
            "adb_unauthorized": False,
        }

    def get_lock_details(self, device: DeviceRecord, transports: Dict[str, Any]) -> Dict[str, Any]:
        """Inspect device to detect whether screen is off, whether keyguard is showing,
        whether secure PIN/Password is enabled, and any active biometric modalities (face/fingerprint)."""
        adb_bin = self._get_adb_path(transports)
        target_serial = device.usb_serial or (device.ip_address + ":5555" if device.ip_address else None)
        return self.get_lock_details_from_serial(adb_bin, target_serial)

    def _wake_and_focus_bouncer(self, adb_bin: str, target_serial: str, swipe_if_needed: bool = True) -> None:
        """Ensure device display is awake and the PIN/password bouncer keypad is active."""
        # 1. Wake display using KEYCODE_WAKEUP (224) - safe non-toggling wakeup
        subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "keyevent", "224"], capture_output=True, timeout=8)
        time.sleep(0.15)

        # 2. Transition directly to credential pad via wm dismiss-keyguard
        subprocess.run([adb_bin, "-s", target_serial, "shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=8)
        time.sleep(0.15)

        # 3. Swipe up ONLY when explicitly requested (e.g. initial wake) and not already on bouncer
        if swipe_if_needed:
            width, height = 720, 1600
            try:
                sz_res = subprocess.run([adb_bin, "-s", target_serial, "shell", "wm", "size"], capture_output=True, text=True, timeout=5)
                sz_m = re.search(r"(\d+)x(\d+)", sz_res.stdout)
                if sz_m:
                    width, height = int(sz_m.group(1)), int(sz_m.group(2))
            except Exception:
                pass
            swipe_x = width // 2
            swipe_y1 = int(height * 0.875)
            swipe_y2 = int(height * 0.25)
            subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "swipe", str(swipe_x), str(swipe_y1), str(swipe_x), str(swipe_y2), "200"], capture_output=True, timeout=8)
            time.sleep(0.2)

    def _escape_adb_input_text(self, text: str) -> str:
        """Escape all shell-sensitive characters for Android 'input text' via ADB."""
        out = []
        shell_specials = set('\\"\'$`&;()<>|*~#?!^=,:[]{}')
        for ch in text:
            if ch == " ":
                out.append("%s")
            elif ch in shell_specials:
                out.append("\\" + ch)
            else:
                out.append(ch)
        return "".join(out)

    def _inject_credentials(self, adb_bin: str, target_serial: str, secret: str, cred_type: str) -> bool:
        """Inject credentials (PIN, password, or pattern) and verify if lockscreen dismissed."""
        if not secret:
            return False

        # Ensure screen is awake without swiping across the existing bouncer keyboard
        self._wake_and_focus_bouncer(adb_bin, target_serial, swipe_if_needed=False)

        # Retrieve screen dimensions for dynamic touch coordinates
        width, height = 720, 1600
        try:
            sz_res = subprocess.run([adb_bin, "-s", target_serial, "shell", "wm", "size"], capture_output=True, text=True, timeout=5)
            sz_m = re.search(r"(\d+)x(\d+)", sz_res.stdout)
            if sz_m:
                width, height = int(sz_m.group(1)), int(sz_m.group(2))
        except Exception:
            pass

        edittext_x = width // 2
        edittext_y = int(height * 0.37)
        ok_btn_x = int(width * 0.836)
        ok_btn_y = int(height * 0.818)

        if cred_type == "pattern":
            coords = secret.split()
            if len(coords) >= 4:
                subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "swipe"] + coords + ["250"], capture_output=True, timeout=10)
        else:
            # 1. Tap the passwordEntry field to ensure it is focused
            subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "tap", str(edittext_x), str(edittext_y)], capture_output=True, timeout=8)
            time.sleep(0.15)

            # 2. Clear any lingering characters in the input field
            subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "keyevent"] + ["67"] * 30, capture_output=True, timeout=8)
            time.sleep(0.1)

            # 3. Type credential directly via input text (properly escaped for all shell characters)
            safe_secret = self._escape_adb_input_text(secret)
            subprocess.run([adb_bin, "-s", target_serial, "shell", f"input text {safe_secret}"], capture_output=True, timeout=10)
            time.sleep(0.2)

            # 4. Submit via hardware Enter (66) and clicking on-screen OK button
            subprocess.run([adb_bin, "-s", target_serial, "shell", f"input keyevent 66; input tap {ok_btn_x} {ok_btn_y}"], capture_output=True, timeout=8)

            # 5. Poll for unlock completion (up to 2.5s) to allow Gatekeeper TEE verification and transition
            for _ in range(8):
                time.sleep(0.3)
                check = self.get_lock_details_from_serial(adb_bin, target_serial)
                if not check["showing"]:
                    subprocess.run([adb_bin, "-s", target_serial, "shell", "input keyevent 3"], capture_output=True, timeout=8)
                    return True

            # 6. Fallback for pure numeric KeyguardPinView (hardware keycodes 7-16) ONLY if text didn't work and still locked
            if secret.isdigit():
                self._wake_and_focus_bouncer(adb_bin, target_serial, swipe_if_needed=False)
                keycodes = " ".join([str(7 + int(ch)) for ch in secret] + ["66"])
                subprocess.run([adb_bin, "-s", target_serial, "shell", f"input keyevent {keycodes}; input tap {ok_btn_x} {ok_btn_y}"], capture_output=True, timeout=10)
                for _ in range(6):
                    time.sleep(0.3)
                    check = self.get_lock_details_from_serial(adb_bin, target_serial)
                    if not check["showing"]:
                        subprocess.run([adb_bin, "-s", target_serial, "shell", "input keyevent 3"], capture_output=True, timeout=8)
                        return True

        # Press HOME (3) to return to home screen
        subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "keyevent", "3"], capture_output=True, timeout=6)
        time.sleep(0.3)

        check = self.get_lock_details_from_serial(adb_bin, target_serial)
        return not check["showing"]

    def detect_lock_state(self, device: DeviceRecord, transports: Dict[str, Any]) -> LockState:
        # Check local Android device
        if self._is_local(device) and (os.path.exists("/system/build.prop") or os.environ.get("ANDROID_ROOT")):
            try:
                res = subprocess.run(["dumpsys", "window", "policy"], capture_output=True, text=True, timeout=3)
                out = res.stdout.lower()
                if "showing=false" in out or "mkeyguardshowing=false" in out or "iskeyguardlocked=false" in out:
                    return LockState.UNLOCKED
                if "showing=true" in out or "mkeyguardshowing=true" in out or "iskeyguardlocked=true" in out:
                    return LockState.LOCKED
            except Exception:
                pass

        details = self.get_lock_details(device, transports)
        if details["screen_off"]:
            return LockState.SCREEN_OFF
        if details["showing"]:
            return LockState.LOCKED
        return LockState.UNLOCKED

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

        # 1. Local Android Host Device Unlock Sequence (if running directly on Android device)
        if self._is_local(device) and (os.path.exists("/system/build.prop") or os.environ.get("ANDROID_ROOT")):
            try:
                print(f"[AndroidAdapter] Unlocking local Android host device '{device.name}'...")
                subprocess.run(["input", "keyevent", "KEYCODE_WAKEUP"], capture_output=True, timeout=3)
                time.sleep(0.2)
                subprocess.run(["wm", "dismiss-keyguard"], capture_output=True, timeout=3)
                subprocess.run(["input", "keyevent", "82"], capture_output=True, timeout=3)
                time.sleep(0.2)

                if vault_secret:
                    if cred_type in ["pin", "password"]:
                        subprocess.run(["input", "text", vault_secret], capture_output=True, timeout=3)
                        time.sleep(0.1)
                        subprocess.run(["input", "keyevent", "66"], capture_output=True, timeout=3)
                    elif cred_type == "pattern":
                        coords = vault_secret.split()
                        if len(coords) >= 4:
                            subprocess.run(["input", "swipe"] + coords + ["250"], capture_output=True, timeout=3)

                subprocess.run(["input", "swipe", "500", "1500", "500", "400", "150"], capture_output=True, timeout=3)
                time.sleep(0.2)
                subprocess.run(["input", "keyevent", "3"], capture_output=True, timeout=3)

                return UnlockResult(
                    success=True,
                    message=f"Local Android device '{device.name}' display awakened and unlocked",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.ANDROID,
                    method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION if vault_secret else UnlockStrategy.ZERO_CREDENTIAL,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )
            except Exception as e:
                print(f"[AndroidAdapter] Local Android unlock error: {e}")

        adb_bin = self._get_adb_path(transports)
        target_serial = device.usb_serial or (device.ip_address + ":5555" if device.ip_address else None)

        # 2. Remote Android via ADB (over USB or Wireless ADB on Wi-Fi / Hotspot)
        if target_serial:
            try:
                # If connecting over Wi-Fi or Hotspot, connect via adb connect first
                if device.ip_address and not device.usb_serial:
                    conn_mode = device.metadata.get("connection_mode", "Wi-Fi/Hotspot")
                    subprocess.run([adb_bin, "connect", target_serial], capture_output=True, timeout=5)

                conn_mode = "USB" if device.usb_serial else device.metadata.get("connection_mode", "Wi-Fi/Hotspot")

                # Verify ADB connectivity and authorization state
                details = self.get_lock_details_from_serial(adb_bin, target_serial)

                if details.get("adb_connected"):
                    # 1. Wake screen and focus bouncer
                    self._wake_and_focus_bouncer(adb_bin, target_serial)

                    # 2. Check if zero credential (swipe / Smart Lock) unlocked the device
                    check_details = self.get_lock_details_from_serial(adb_bin, target_serial)
                    if check_details.get("adb_connected") and not check_details["showing"]:
                        duration = time.time() - start_time
                        return UnlockResult(
                            success=True,
                            message=f"Android device '{device.name}' unlocked successfully via {conn_mode} ADB",
                            device_id=device.device_id,
                            device_name=device.name,
                            platform=Platform.ANDROID,
                            method_used=UnlockStrategy.ZERO_CREDENTIAL,
                            transport_used=TransportType.USB if device.usb_serial else TransportType.LAN,
                            duration_seconds=duration
                        )

                    # 3. If stored vault credential exists, inject credentials
                    if vault_secret:
                        unlocked = self._inject_credentials(adb_bin, target_serial, vault_secret, cred_type)
                        if unlocked:
                            duration = time.time() - start_time
                            return UnlockResult(
                                success=True,
                                message=f"Android device '{device.name}' unlocked successfully via stored credentials",
                                device_id=device.device_id,
                                device_name=device.name,
                                platform=Platform.ANDROID,
                                method_used=UnlockStrategy.VAULT_CREDENTIAL_INJECTION,
                                transport_used=TransportType.USB if device.usb_serial else TransportType.LAN,
                                duration_seconds=duration
                            )

                    # 4. Check if native Face Unlock succeeded (camera was activated by waking screen)
                    bio = check_details.get("biometric")
                    if bio in ["face", "face_and_fingerprint"]:
                        for _ in range(3):
                            time.sleep(0.5)
                            check = self.get_lock_details_from_serial(adb_bin, target_serial)
                            if check.get("adb_connected") and not check["showing"]:
                                duration = time.time() - start_time
                                return UnlockResult(
                                    success=True,
                                    message=f"Android device '{device.name}' unlocked via Face Recognition",
                                    device_id=device.device_id,
                                    device_name=device.name,
                                    platform=Platform.ANDROID,
                                    method_used=UnlockStrategy.BIOMETRIC_DEVICE_FALLBACK,
                                    transport_used=TransportType.USB if device.usb_serial else TransportType.LAN,
                                    duration_seconds=duration
                                )

                    # 5. Interactive Authentication: Ask user by GUI prompt card for PIN/Password
                    if interactive_prompt:
                        user_cred = interactive_prompt(device, "pin_password")
                        if user_cred:
                            cred_t = "pin" if user_cred.isdigit() else "password"
                            unlocked = self._inject_credentials(adb_bin, target_serial, user_cred, cred_t)
                            duration = time.time() - start_time
                            if unlocked:
                                return UnlockResult(
                                    success=True,
                                    message=f"Android device '{device.name}' unlocked successfully via PIN/password",
                                    device_id=device.device_id,
                                    device_name=device.name,
                                    platform=Platform.ANDROID,
                                    method_used=UnlockStrategy.INTERACTIVE_CREDENTIAL_PROMPT,
                                    transport_used=TransportType.USB if device.usb_serial else TransportType.LAN,
                                    duration_seconds=duration,
                                    details={"save_secret": user_cred, "cred_type": cred_t}
                                )

                    # 6. Fallback to connected device OS screen
                    duration = time.time() - start_time
                    bio_hint = ""
                    if bio == "fingerprint":
                        bio_hint = " or scan your fingerprint"
                    elif bio == "face":
                        bio_hint = " or glance at your camera"
                    elif bio == "face_and_fingerprint":
                        bio_hint = ", glance at your camera, or scan fingerprint"

                    return UnlockResult(
                        success=False,
                        message=f"Device '{device.name}' is awake at lockscreen. Please enter your PIN{bio_hint} directly on your device screen.",
                        device_id=device.device_id,
                        device_name=device.name,
                        platform=Platform.ANDROID,
                        method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
                        transport_used=TransportType.USB if device.usb_serial else TransportType.LAN,
                        duration_seconds=duration
                    )
                elif details.get("adb_unauthorized"):
                    duration = time.time() - start_time
                    return UnlockResult(
                        success=False,
                        message=f"Android device '{device.name}' is connected via USB, but USB debugging is unauthorized. Please tap 'Allow USB debugging' on your phone's screen.",
                        device_id=device.device_id,
                        device_name=device.name,
                        platform=Platform.ANDROID,
                        method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
                        transport_used=TransportType.USB,
                        duration_seconds=duration
                    )
            except Exception as e:
                pass

        # 3. Remote Android via Assistant Socket (over Wi-Fi or Hotspot)
        net = transports.get("network")
        if net and device.ip_address:
            res = net.send_command(device, "UNLOCK", {"secret": vault_secret, "type": cred_type})
            if res.get("success"):
                conn_mode = device.metadata.get("connection_mode", "Wi-Fi/Hotspot")
                return UnlockResult(
                    success=True,
                    message=f"Android device '{device.name}' unlocked via Assistant Socket over {conn_mode}",
                    device_id=device.device_id,
                    device_name=device.name,
                    platform=Platform.ANDROID,
                    method_used=UnlockStrategy.SYSTEM_SESSION_API,
                    transport_used=TransportType.LAN,
                    duration_seconds=time.time() - start_time
                )

        # 4. USB Android Open Accessory (AOA 2.0) HID Keystroke Injection (Zero Developer Options Required over USB)
        usb_t = transports.get("usb")
        if allow_hid and usb_t and hasattr(usb_t, "emulate_aoa_hid_unlock"):
            if not vault_secret and interactive_prompt:
                vault_secret = interactive_prompt(device, "pin_password")
                if vault_secret:
                    cred_type = "pin" if vault_secret.isdigit() else "password"

            if vault_secret:
                aoa_ok, aoa_msg = usb_t.emulate_aoa_hid_unlock(device, vault_secret, is_pin=(cred_type == "pin"))
                if aoa_ok:
                    duration = time.time() - start_time
                    return UnlockResult(
                        success=True,
                        message=f"Unlocked '{device.name}' successfully",
                        device_id=device.device_id,
                        device_name=device.name,
                        platform=Platform.ANDROID,
                        method_used=UnlockStrategy.USB_AOA_HID,
                        transport_used=TransportType.USB,
                        duration_seconds=duration,
                        details={"save_secret": vault_secret, "cred_type": cred_type}
                    )

        # 5. Bluetooth Fallback (Guarded: Target phone's Bluetooth might be turned OFF)
        bt = transports.get("bluetooth")
        bt_addr = device.bluetooth_address
        if not bt_addr and bt:
            # Fast, non-blocking check with quick exit if phone's Bluetooth is off
            try:
                for bt_dev in bt.scan_devices():
                    if bt_dev.platform == Platform.ANDROID and (
                        "phone" in bt_dev.name.lower() or
                        device.name.lower() in bt_dev.name.lower() or
                        bt_dev.name.lower() in device.name.lower()
                    ):
                        if bt_dev.metadata.get("present", True):
                            bt_addr = bt_dev.bluetooth_address
                            break
            except Exception:
                pass

        if allow_hid and bt and bt_addr:
            if not vault_secret and interactive_prompt:
                vault_secret = interactive_prompt(device, "pin_password")
                if vault_secret:
                    cred_type = "pin" if vault_secret.isdigit() else "password"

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
                        platform=Platform.ANDROID,
                        method_used=UnlockStrategy.BLUETOOTH_HID_TYPING,
                        transport_used=TransportType.BLUETOOTH_HID,
                        duration_seconds=duration,
                        details={"save_secret": vault_secret, "cred_type": cred_type}
                    )

        duration = time.time() - start_time
        return UnlockResult(
            success=False,
            message=f"Unable to unlock '{device.name}'.",
            device_id=device.device_id,
            device_name=device.name,
            platform=Platform.ANDROID,
            method_used=UnlockStrategy.MANUAL_PROMPT_REQUIRED,
            transport_used=TransportType.USB,
            duration_seconds=duration
        )

    def lock(self, device: DeviceRecord, transports: Dict[str, Any]) -> bool:
        if self._is_local(device) and (os.path.exists("/system/build.prop") or os.environ.get("ANDROID_ROOT")):
            res = subprocess.run(["input", "keyevent", "26"], capture_output=True, timeout=3)
            return res.returncode == 0

        adb_bin = self._get_adb_path(transports)
        target_serial = device.usb_serial or (device.ip_address + ":5555" if device.ip_address else None)
        if target_serial:
            try:
                details = self.get_lock_details_from_serial(adb_bin, target_serial)
                if details["screen_off"] and details["showing"]:
                    return True
                res = subprocess.run([adb_bin, "-s", target_serial, "shell", "input", "keyevent", "26"], capture_output=True, timeout=8)
                return res.returncode == 0
            except Exception:
                return False
        return False
