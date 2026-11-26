import os
import sys
import time
import re
import subprocess
import webbrowser
from typing import Optional
from pathlib import Path

from config import ROOT
from audio import play_beep
from asr import preprocess_audio
from database import log_to_db

def open_bluetooth_settings(assistant) -> bool:
    msg = "Opening Bluetooth settings"
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
    from platform_utils import open_settings_pane
    ok = open_settings_pane("bluetooth")
    if not ok:
        print("Failed to open Bluetooth settings: no settings handler available.", file=sys.stderr)
    return ok

def clean_bluetooth_device_name(raw_name: str) -> str:
    """Decode base64 or extract printable strings from Bluetooth device names."""
    if not raw_name:
        return "Bluetooth Device"
    import base64
    try:
        cleaned_b64 = raw_name.replace("-", "+").replace("_", "/")
        padding = len(cleaned_b64) % 4
        if padding:
            cleaned_b64 += "=" * (4 - padding)
        decoded = base64.b64decode(cleaned_b64, validate=False)
        printable = "".join(chr(b) if 32 <= b <= 126 else "\x00" for b in decoded)
        parts = [p.strip() for p in printable.split("\x00") if len(p.strip()) >= 3]
        if parts:
            return parts[-1]
    except Exception:
        pass
    return raw_name

def extract_bluetooth_device_name(text: str) -> Optional[str]:
    normalized = text.lower().strip()
    
    # Remove wake word if present
    from config import WAKE_WORDS
    wake_words_escaped = "|".join(re.escape(w) for w in WAKE_WORDS)
    normalized = re.sub(rf"\b({wake_words_escaped})\b", "", normalized).strip()
    
    # Strip polite prefixes
    normalized = re.sub(r"^(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|kindly\s+|help\s+me\s+|i\s+want\s+(?:you\s+)?to\s+|just\s+|now\s+)+", "", normalized).strip()
    normalized = re.sub(r"^(?:(?:hey|hi|hello|ok|okay)\s+)?(?:jarvis|assistant|computer)\b\s*", "", normalized).strip()

    # Never extract a device name if user is asking to list/show/scan devices or just turn on/off
    list_phrases = ["list", "show", "all devices", "paired devices", "available devices", "search", "scan"]
    if any(lp in normalized for lp in list_phrases) and not any(k in normalized for k in ["connect", "pair", "link"]):
        return None

    # Strip trailing transport phrases like "by bluetooth", "via bluetooth", "on bluetooth", "bluetooth"
    clean = re.sub(r"\b(?:by|via|on|with|over|through)?\s*(?:bluetooth|blue\s*tooth|bt)\b", "", normalized).strip()
    clean = re.sub(r"\s+", " ", clean).strip()

    # Match connect/pair/link commands and greedily extract the device name to the end of string
    patterns = [
        r"^(?:connect|pair|link)\s+(?:me\s+)?(?:to|with)?\s+(.+)$",
        r"^(?:connect|pair|link)\s+(.+)$",
    ]
    for pat in patterns:
        m = re.match(pat, clean)
        if m:
            device = m.group(1).strip()
            # Remove leading prepositions/articles
            device = re.sub(r"^(?:to|me to|me|on|via|with|my|the|a|an)\s+", "", device).strip()
            device = re.sub(r"\s+(?:by|via|on|with)$", "", device).strip()
            device = re.sub(r"\s+", " ", device).strip()
            ignore_list = {
                "settings", "bluetooth", "config", "setup", "on", "off", "enable", "disable", 
                "turn on", "turn off", "bluetooth settings", "general settings", "system settings",
                "all", "devices", "all devices", "to", ""
            }
            if device and device not in ignore_list:
                return device
                
    return None

def get_paired_bluetooth_devices() -> list[dict]:
    from platform_utils import get_os_profile
    prof = get_os_profile()
    devices = []
    
    if prof == "windows":
        try:
            script_path = ROOT / "src" / "bluetooth_connector.ps1"
            if not script_path.exists():
                script_path = Path(__file__).resolve().parent / "bluetooth_connector.ps1"
            import json
            res = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path), "-ListDevices"],
                capture_output=True,
                text=True,
                check=True,
                timeout=6.0
            )
            stdout = res.stdout.strip()
            if "STATUS: BLUETOOTH_OFF" in stdout:
                return None
            if stdout:
                raw_devices = json.loads(stdout)
                for d in raw_devices:
                    d["Name"] = clean_bluetooth_device_name(d.get("Name", ""))
                    devices.append(d)
        except Exception as e:
            print(f"Error listing Windows paired Bluetooth devices: {e}", file=sys.stderr)
            # Fast Registry fallback if PowerShell WinRT query timed out
            try:
                import winreg
                base = r"SYSTEM\CurrentControlSet\Services\BTHPORT\Parameters\Devices"
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as bk:
                    idx = 0
                    while True:
                        try:
                            mac_hex = winreg.EnumKey(bk, idx)
                            idx += 1
                            if len(mac_hex) == 12:
                                formatted_mac = ":".join(mac_hex[i:i+2] for i in range(0, 12, 2))
                                dev_name = formatted_mac
                                try:
                                    with winreg.OpenKey(bk, mac_hex) as dk:
                                        val, _ = winreg.QueryValueEx(dk, "Name")
                                        if isinstance(val, bytes):
                                            dev_name = val.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip() or formatted_mac
                                        elif val:
                                            dev_name = str(val).strip()
                                except Exception:
                                    pass
                                devices.append({
                                    "Name": clean_bluetooth_device_name(dev_name),
                                    "Id": formatted_mac,
                                    "Type": "Classic",
                                    "ConnectionStatus": "Disconnected",
                                })
                        except OSError:
                            break
            except Exception:
                pass
            
    elif prof == "macos":
        try:
            res = subprocess.run(["which", "blueutil"], capture_output=True, text=True)
            if res.returncode == 0:
                paired_res = subprocess.run(["blueutil", "--paired"], capture_output=True, text=True, check=True)
                for line in paired_res.stdout.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    addr_match = re.search(r"address:\s*([0-9a-fA-F:-]+)", line)
                    name_match = re.search(r"name:\s*\"([^\"]+)\"", line)
                    if addr_match:
                        addr = addr_match.group(1)
                        name = name_match.group(1) if name_match else addr
                        devices.append({"Name": name, "Id": addr, "Type": "Classic"})
        except Exception as e:
            print(f"Error listing macOS paired Bluetooth devices: {e}", file=sys.stderr)
            
    elif prof in ("linux", "chromeos"):
        try:
            import shutil
            if shutil.which("bluetoothctl"):
                res = subprocess.run(["bluetoothctl", "devices", "Paired"], capture_output=True, text=True)
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        line = line.strip()
                        if line.startswith("Device "):
                            parts = line.split(maxsplit=2)
                            if len(parts) >= 3:
                                devices.append({"Name": parts[2], "Id": parts[1], "Type": "Classic"})
        except Exception as e:
            print(f"Error listing {prof} paired Bluetooth devices: {e}", file=sys.stderr)

    # Android / iOS return paired list via OS Bluetooth APIs or empty list safely without bluetoothctl errors
    return devices

def get_match_score(target: str, candidate: str) -> int:
    t = re.sub(r"[^\w]", "", target.lower())
    c = re.sub(r"[^\w]", "", candidate.lower())
    if not t or not c:
        return 0
    if t == c:
        return 100
    if t in c:
        if len(t) >= 3 or t == c:
            return 100
    if c in t:
        if len(c) >= 3 or t == c:
            return 100
            
    import difflib
    ratio = difflib.SequenceMatcher(None, t, c).ratio()
    return round(ratio * 100)

def connect_to_bluetooth_device(device: dict, assistant) -> str:
    device_name = device.get("Name") or device.get("Id")
    device_id = device.get("Id")
    device_type = device.get("Type", "Classic")
    
    from platform_utils import get_os_profile
    prof = get_os_profile()

    if prof == "windows":
        try:
            script_path = ROOT / "src" / "bluetooth_connector.ps1"
            if not script_path.exists():
                script_path = Path(__file__).resolve().parent / "bluetooth_connector.ps1"
            res = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_path), "-ConnectId", device_id, "-Type", device_type],
                capture_output=True,
                text=True,
                check=True
            )
            for line in res.stdout.splitlines():
                line = line.strip()
                if line.startswith("STATUS:"):
                    return line[len("STATUS:"):].strip()
            return "FAILED"
        except Exception as e:
            print(f"Windows Bluetooth connection failed: {e}", file=sys.stderr)
            return "FAILED"
            
    elif prof == "macos":
        try:
            res = subprocess.run(["which", "blueutil"], capture_output=True, text=True)
            if res.returncode == 0:
                conn_res = subprocess.run(["blueutil", "--connect", device_id], capture_output=True, text=True)
                if conn_res.returncode == 0:
                    return "CONNECTED"
            return "FAILED"
        except Exception as e:
            print(f"macOS Bluetooth connection failed: {e}", file=sys.stderr)
            return "FAILED"
            
    elif prof in ("linux", "chromeos"):
        try:
            conn_res = subprocess.run(["bluetoothctl", "connect", device_id], capture_output=True, text=True)
            if conn_res.returncode == 0:
                return "CONNECTED"
            return "FAILED"
        except Exception as e:
            print(f"{prof} Bluetooth connection failed: {e}", file=sys.stderr)
            return "FAILED"

    else:
        from platform_utils import open_settings_pane
        open_settings_pane("bluetooth")
        return "FAILED"

def show_bluetooth_devices(assistant) -> bool:
    import commands
    devices = commands.get_paired_bluetooth_devices()
    if devices is None:
        msg = "Bluetooth is turned off. Please turn on Bluetooth in your system settings."
        assistant.display_output(f"\nSystem: {msg}")
        assistant.speaker.speak(msg, "en", allow_barge_in=True)
        if not assistant.speaker.interrupted:
            commands.open_bluetooth_settings(assistant)
        log_to_db("show bluetooth devices", "en", 1.0, "list_bluetooth", msg, "failed")
        return True
        
    assistant.display_output("\nSystem: Paired Bluetooth Devices:")
    option_sentences = []
    if devices:
        for dev in devices:
            name = dev.get("Name") or "Unknown Device"
            conn = dev.get("ConnectionStatus", "Disconnected")
            dtype = dev.get("Type", "Classic")
            assistant.display_output(f"  - {name} ({dtype}) | Status: {conn}")
            option_sentences.append(f"{name} is {conn}")
            
        msg = f"I found {len(devices)} paired Bluetooth devices. " + ", ".join(option_sentences[:5])
        if len(devices) > 5:
            msg += f", and {len(devices) - 5} more."
        else:
            msg += "."
    else:
        assistant.display_output("  No paired devices found.")
        msg = "There are no paired Bluetooth devices on your system."
        
    assistant.speaker.speak(msg, "en", allow_barge_in=True)
    
    # We do not automatically open settings if Bluetooth devices are successfully listed to keep focus on overlay
    
    log_to_db("show bluetooth devices", "en", 1.0, "list_bluetooth", f"Listed {len(devices) if devices else 0} devices", "success")
    return True

def disconnect_device(device: dict, assistant) -> str:
    from platform_utils import get_os_profile, open_settings_pane
    device_id = device.get("Id")
    prof = get_os_profile()
    
    if prof == "windows":
        try:
            script_path = ROOT / "src" / "bluetooth_connector.ps1"
            if not script_path.exists():
                script_path = Path(__file__).resolve().parent / "bluetooth_connector.ps1"
            res = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_path), "-Disconnect"],
                capture_output=True,
                text=True,
                check=True
            )
            for line in res.stdout.splitlines():
                line = line.strip()
                if line.startswith("STATUS:"):
                    return line[len("STATUS:"):].strip()
            return "FAILED"
        except Exception as e:
            print(f"Windows Bluetooth disconnect failed: {e}", file=sys.stderr)
            return "FAILED"
            
    elif prof == "macos":
        try:
            res = subprocess.run(["which", "blueutil"], capture_output=True, text=True)
            if res.returncode == 0:
                conn_res = subprocess.run(["blueutil", "--disconnect", device_id], capture_output=True, text=True)
                if conn_res.returncode == 0:
                    return "DISCONNECTED"
            return "FAILED"
        except Exception as e:
            print(f"macOS Bluetooth disconnect failed: {e}", file=sys.stderr)
            return "FAILED"
            
    elif prof == "android":
        try:
            subprocess.run(["cmd", "bluetooth_manager", "disable"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(1.0)
            subprocess.run(["cmd", "bluetooth_manager", "enable"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "DISCONNECTED"
        except Exception as e:
            print(f"Android Bluetooth disconnect failed: {e}", file=sys.stderr)
            return "FAILED"
            
    elif prof == "ios":
        open_settings_pane("bluetooth")
        return "DISCONNECTED"
        
    else:
        try:
            conn_res = subprocess.run(["bluetoothctl", "disconnect", device_id], capture_output=True, text=True)
            if conn_res.returncode == 0:
                return "DISCONNECTED"
            return "FAILED"
        except Exception as e:
            print(f"{prof} Bluetooth disconnect failed: {e}", file=sys.stderr)
            return "FAILED"

def disconnect_bluetooth_action(assistant) -> bool:
    msg = "Disconnecting Bluetooth."
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
    
    success = False
    if sys.platform in ("ios", "iphoneos"):
        webbrowser.open("App-Prefs:root=Bluetooth")
        success_msg = "Please disconnect your device manually in settings."
        assistant.speaker.speak(success_msg, "en", on_start_playing=lambda: print(f"System: {success_msg}\n"))
        log_to_db("disconnect bluetooth", "en", 1.0, "disconnect_bluetooth", success_msg, "success")
        return True
        
    import commands
    devices = commands.get_paired_bluetooth_devices()
    if devices is None:
        fail_msg = "Bluetooth is turned off."
        assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
        log_to_db("disconnect bluetooth", "en", 1.0, "disconnect_bluetooth", fail_msg, "failed")
        return True
        
    connected_devs = [d for d in devices if d.get("ConnectionStatus") == "Connected"] if devices else []
    
    if connected_devs:
        for dev in connected_devs:
            status = commands.disconnect_device(dev, assistant)
            if status == "DISCONNECTED":
                success = True
    else:
        if sys.platform == "win32" or os.environ.get("ANDROID_ROOT") or os.path.exists("/system/bin/am"):
            dummy_dev = {"Id": "dummy", "Name": "Bluetooth Radio"}
            status = commands.disconnect_device(dummy_dev, assistant)
            if status == "DISCONNECTED":
                success = True
        else:
            msg_no_conn = "No connected Bluetooth devices found."
            assistant.speaker.speak(msg_no_conn, "en", on_start_playing=lambda: print(f"System: {msg_no_conn}\n"))
            log_to_db("disconnect bluetooth", "en", 1.0, "disconnect_bluetooth", msg_no_conn, "success")
            return True
            
    if success:
        success_msg = "Successfully disconnected Bluetooth."
        assistant.speaker.speak(success_msg, "en", on_start_playing=lambda: print(f"System: {success_msg}\n"))
        log_to_db("disconnect bluetooth", "en", 1.0, "disconnect_bluetooth", success_msg, "success")
    else:
        fail_msg = "Failed to disconnect Bluetooth."
        assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
        log_to_db("disconnect bluetooth", "en", 1.0, "disconnect_bluetooth", fail_msg, "failed")
        
    return True

def _set_bluetooth_power(enable: bool, assistant) -> Optional[bool]:
    """Toggle system Bluetooth power across Windows, macOS, Android, iOS, ChromeOS, and Linux."""
    from platform_utils import get_os_profile, open_settings_pane
    prof = get_os_profile()
    action_flag = "-EnableBluetooth" if enable else "-DisableBluetooth"
    expected_status = "STATUS: ENABLED" if enable else "STATUS: DISABLED"
    action_label = "on" if enable else "off"

    if prof == "windows":
        try:
            script_path = ROOT / "src" / "bluetooth_connector.ps1"
            if not script_path.exists():
                script_path = Path(__file__).resolve().parent / "bluetooth_connector.ps1"
            res = subprocess.run(
                ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_path), action_flag],
                capture_output=True, text=True, check=True
            )
            return expected_status in res.stdout.strip()
        except Exception as e:
            print(f"Windows Bluetooth toggle ({action_label}) failed: {e}", file=sys.stderr)
            return False

    if prof == "macos":
        try:
            res = subprocess.run(["which", "blueutil"], capture_output=True, text=True)
            if res.returncode == 0:
                conn_res = subprocess.run(["blueutil", "-p", "1" if enable else "0"], capture_output=True, text=True)
                return conn_res.returncode == 0
        except Exception as e:
            print(f"macOS Bluetooth toggle ({action_label}) failed: {e}", file=sys.stderr)
        return False

    if prof == "android":
        try:
            subprocess.run(
                ["cmd", "bluetooth_manager", "enable" if enable else "disable"],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception as e:
            print(f"Android Bluetooth toggle ({action_label}) failed: {e}", file=sys.stderr)
            return False

    if prof == "ios":
        open_settings_pane("bluetooth")
        manual_msg = f"Please turn {action_label} Bluetooth manually in settings."
        assistant.speaker.speak(manual_msg, "en", on_start_playing=lambda: print(f"System: {manual_msg}\n"))
        log_to_db(f"turn {action_label} bluetooth", "en", 1.0, f"{'enable' if enable else 'disable'}_bluetooth", manual_msg, "success")
        return None

    try:
        conn_res = subprocess.run(["bluetoothctl", "power", action_label], capture_output=True, text=True)
        return conn_res.returncode == 0
    except Exception as e:
        print(f"{prof} Bluetooth toggle ({action_label}) failed: {e}", file=sys.stderr)
        return False


def disable_bluetooth(assistant) -> bool:
    msg = "Turning off Bluetooth."
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
    
    # Try stopping file transfer server and discovery service if running
    try:
        from file_transfer import stop_file_server
        from file_transfer.discovery import stop_discovery_service
        stop_file_server()
        stop_discovery_service()
    except Exception:
        pass
        
    result = _set_bluetooth_power(False, assistant)
    if result is None:
        return True
    if result:
        success_msg = "Bluetooth is now turned off."
        assistant.speaker.speak(success_msg, "en", on_start_playing=lambda: print(f"System: {success_msg}\n"))
        log_to_db("turn off bluetooth", "en", 1.0, "disable_bluetooth", success_msg, "success")
    else:
        fail_msg = "Failed to turn off Bluetooth. Please turn off Bluetooth in your system settings."
        assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
        import commands
        commands.open_bluetooth_settings(assistant)
        log_to_db("turn off bluetooth", "en", 1.0, "disable_bluetooth", fail_msg, "failed")
        
    return True

def enable_bluetooth(assistant) -> bool:
    msg = "Turning on Bluetooth."
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
    
    result = _set_bluetooth_power(True, assistant)
    if result is None:
        return True
    if result:
        success_msg = "Bluetooth is now turned on."
        assistant.speaker.speak(success_msg, "en", on_start_playing=lambda: print(f"System: {success_msg}\n"))
        log_to_db("turn on bluetooth", "en", 1.0, "enable_bluetooth", success_msg, "success")
        
        # Start file server and discovery service background threads
        try:
            from file_transfer import start_file_server
            from file_transfer.discovery import start_discovery_service
            start_file_server(assistant)
            start_discovery_service(assistant)
        except Exception as err:
            print(f"Failed to auto-start Bluetooth/Discovery services: {err}", file=sys.stderr)
    else:
        fail_msg = "Failed to turn on Bluetooth. Please turn on Bluetooth in your system settings."
        assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
        import commands
        commands.open_bluetooth_settings(assistant)
        log_to_db("turn on bluetooth", "en", 1.0, "enable_bluetooth", fail_msg, "failed")
        
    return True

def connect_bluetooth_device_by_name(device_name: str, assistant) -> bool:
    import commands
    devices = commands.get_paired_bluetooth_devices()
    if devices is None:
        # Bluetooth is off — auto-enable it first, then retry once
        enable_msg = "Bluetooth is off. Turning it on first."
        assistant.speaker.speak(enable_msg, "en", on_start_playing=lambda: print(f"System: {enable_msg}\n"))
        enable_bluetooth(assistant)
        import time
        time.sleep(1.5)  # Allow radio to stabilize
        devices = commands.get_paired_bluetooth_devices()
        if devices is None:
            fail_msg = "Could not turn on Bluetooth. Please enable it manually in your settings."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
            return True
        
    if not devices:
        msg = "There are no paired Bluetooth devices on your system."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", msg, "failed")
        return True
        
    scored_candidates = []
    for d in devices:
        name = d.get("Name") or ""
        if not name:
            continue
        score = commands.get_match_score(device_name, name)
        # Exclude raw MAC-style / hex-only device IDs from the candidate list
        name_alpha = re.sub(r"[^a-z ]", "", name.lower()).strip()
        if score >= 55 and len(name_alpha) >= 3:
            scored_candidates.append((score, d))
            
    scored_candidates.sort(key=lambda x: x[0], reverse=True)
    
    if not scored_candidates:
        msg = f"I could not find any paired Bluetooth device matching {device_name}."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", msg, "failed")
        return True
        
    top_score = scored_candidates[0][0]
    candidates = [item[1] for item in scored_candidates]
    
    direct_match = None
    if len(candidates) == 1:
        direct_match = candidates[0]
    elif top_score >= 75:
        if len(scored_candidates) == 1 or scored_candidates[1][0] < top_score:
            direct_match = candidates[0]
    elif len(scored_candidates) >= 2 and (top_score - scored_candidates[1][0]) >= 20:
        direct_match = candidates[0]
            
    if direct_match:
        tgt_name = direct_match.get("Name")
        
        msg = f"Attempting to connect to Bluetooth device {tgt_name}."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        
        status = commands.connect_to_bluetooth_device(direct_match, assistant)
        
        if status == "CONNECTED":
            success_msg = f"Successfully connected to {tgt_name}."
            assistant.speaker.speak(success_msg, "en", on_start_playing=lambda: print(f"System: {success_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", success_msg, "success")
        elif status == "ALREADY_CONNECTED":
            info_msg = f"{tgt_name} is already connected."
            assistant.speaker.speak(info_msg, "en", on_start_playing=lambda: print(f"System: {info_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", info_msg, "success")
        elif status == "BLUETOOTH_OFF":
            fail_msg = "Bluetooth is turned off. Please turn on Bluetooth in your system settings."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
        elif status == "TIMEOUT":
            fail_msg = f"Connection to {tgt_name} timed out. Please make sure the device's Bluetooth is on and in range."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
        else:
            fail_msg = f"Failed to connect to {tgt_name}."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
            
        return True

    option_sentences = []
    display_lines = [f"I found {len(candidates)} matching Bluetooth device(s):"]
    for i, dev in enumerate(candidates[:5]):
        label = f"Option {i + 1}: {dev.get('Name')} ({dev.get('Type', 'Classic')})"
        option_sentences.append(label)
        display_lines.append(f"  [{i + 1}] {dev.get('Name')} ({dev.get('Type', 'Classic')})")

    # Show options in GUI + terminal
    gui_text = "\n".join(display_lines)
    assistant.display_output(f"\nSystem: {gui_text}")
    print(f"\nSystem: {gui_text}\n")
    try:
        from web_ui import broadcast_event
        broadcast_event("status", {"status": "listening", "message": gui_text})
    except Exception:
        pass

    msg = f"I found {len(candidates)} matching Bluetooth devices. " + ". ".join(option_sentences) + ". Which option should I connect to?"
    assistant.speaker.speak(msg, "en", allow_barge_in=True)

    play_beep()
    print("Listening for choice...")
    choice_audio = assistant.capture_utterance()
    choice_audio = preprocess_audio(choice_audio)
    choice_text, choice_lang, choice_prob = assistant.whisper.transcribe(choice_audio)
    choice_text = choice_text.lower().strip()
    print(f"User chose: '{choice_text}'")
    assistant.display_output(f"You said: {choice_text}")

    if "cancel" in choice_text or "none" in choice_text or "exit" in choice_text:
        msg = "Cancelled connection."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True

    number_map = {
        "one": 1, "first": 1, "1": 1,
        "two": 2, "second": 2, "2": 2,
        "three": 3, "third": 3, "3": 3,
        "four": 4, "fourth": 4, "4": 4,
        "five": 5, "fifth": 5, "5": 5
    }

    selected_idx = None

    # Step 1: Explicit "option N" / "number N" / ordinal patterns — highest priority
    explicit_patterns = [
        r"\b(?:option|number|choice|pick|select)\s+(one|two|three|four|five|1|2|3|4|5)\b",
        r"\b(first|second|third|fourth|fifth)\b",
        r"\b(one|two|three|four|five)\b",
        r"(?<!\d)(1|2|3|4|5)(?!\d)",
    ]
    for pat in explicit_patterns:
        m = re.search(pat, choice_text)
        if m:
            val_str = m.group(1).lower()
            if val_str in number_map:
                selected_idx = number_map[val_str] - 1
                break

    # Step 2: Name matching — ONLY if no number was detected above
    if selected_idx is None:
        cleaned_choice = re.sub(r"^(connect|pair|link|choose|select|option|show|use)\s+(to|me to|me|on|via)?\s*", "", choice_text).strip()
        cleaned_choice = re.sub(r"[?,!:;\"'()\-।\.]", "", cleaned_choice).strip()
        if cleaned_choice and len(cleaned_choice) >= 3:
            best_choice_score = 0
            for idx, dev in enumerate(candidates[:5]):
                dev_name = dev.get("Name") or ""
                score = commands.get_match_score(cleaned_choice, dev_name)
                # Only match on actual device names, not random MAC-style IDs (hex strings < 6 real chars)
                name_words = re.sub(r"[^a-z ]", "", dev_name.lower()).strip()
                if score > best_choice_score and score >= 65 and len(name_words) >= 3:
                    best_choice_score = score
                    selected_idx = idx

    if selected_idx is not None and 0 <= selected_idx < len(candidates):
        chosen_device = candidates[selected_idx]
        tgt_name = chosen_device.get("Name")
        
        # Check if another device is currently connected
        already_connected_dev = None
        for d in devices:
            if d.get("ConnectionStatus") == "Connected" and d.get("Id") != chosen_device.get("Id"):
                already_connected_dev = d
                break
                
        if already_connected_dev:
            curr_name = already_connected_dev.get("Name") or already_connected_dev.get("Id")
            msg_switch = f"Disconnecting {curr_name} before connecting to {tgt_name}."
            assistant.speaker.speak(msg_switch, "en", on_start_playing=lambda: print(f"System: {msg_switch}\n"))
            commands.disconnect_device(already_connected_dev, assistant)
            time.sleep(1.5) # Allow transition time
            
        msg = f"Attempting to connect to Bluetooth device {tgt_name}."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        
        status = commands.connect_to_bluetooth_device(chosen_device, assistant)
        
        if status == "CONNECTED":
            success_msg = f"Successfully connected to {tgt_name}."
            assistant.speaker.speak(success_msg, "en", on_start_playing=lambda: print(f"System: {success_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", success_msg, "success")
        elif status == "ALREADY_CONNECTED":
            info_msg = f"{tgt_name} is already connected."
            assistant.speaker.speak(info_msg, "en", on_start_playing=lambda: print(f"System: {info_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", info_msg, "success")
        elif status == "BLUETOOTH_OFF":
            fail_msg = "Bluetooth is turned off. Please turn on Bluetooth in your system settings."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
        elif status == "TIMEOUT":
            fail_msg = f"Connection to {tgt_name} timed out. Please make sure the device's Bluetooth is on and in range."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
        else:
            fail_msg = f"Failed to connect to {tgt_name}."
            assistant.speaker.speak(fail_msg, "en", on_start_playing=lambda: print(f"System: {fail_msg}\n"))
            log_to_db(f"connect to {device_name} by bluetooth", "en", 1.0, "connect_bluetooth", fail_msg, "failed")
            
        return True
    else:
        msg = "Choice not recognized. Cancelling."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True
