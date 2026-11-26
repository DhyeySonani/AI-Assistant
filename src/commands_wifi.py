"""
Cross-platform Wi-Fi connection commands for the voice assistant.

Supports:
  - Windows   : netsh wlan
  - macOS     : networksetup / airport
  - Linux     : nmcli / iwlist fallback
  - Android   : Termux API (termux-wifi-*) with cmd-wifi shell fallback
  - iOS       : Settings deep-link (sandboxed); NEHotspotNetwork via
                Pythonista objc-bridge on jailbroken / Pythonista-runtime devices

Priority logic:
  1. Saved/known networks present in scan → connect silently.
  2. No saved network → list networks, ask user to choose,
     capture password via voice if required.

Security rules enforced:
  - Saved passwords are NEVER read aloud, printed, or written to logs.
  - Passwords go directly to OS CLI tools or in-memory objects only.
  - Temp credential files (Windows XML) are deleted immediately after use.
  - OS credential storage is used whenever possible.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from typing import Optional


# ---------------------------------------------------------------------------
# Platform detection helper
# ---------------------------------------------------------------------------

def _platform() -> str:
    """Return normalised platform identifier."""
    try:
        from platform_utils import get_os_profile
        return get_os_profile()
    except Exception:
        return sys.platform


def _is_termux() -> bool:
    """Return True when running inside Termux (Android)."""
    try:
        from platform_utils import is_termux
        return is_termux()
    except Exception:
        return os.path.exists("/data/data/com.termux") or "com.termux" in os.environ.get("PREFIX", "")


# ---------------------------------------------------------------------------
# Wi-Fi adapter state (enabled / disabled) + auto-enable
# ---------------------------------------------------------------------------

def _get_wifi_interface_name_windows() -> str:
    """Return the first Wi-Fi adapter name reported by netsh (e.g. 'Wi-Fi')."""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            m = re.match(r"\s*Name\s*:\s*(.*)", line)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return "Wi-Fi"


def is_wifi_enabled() -> bool:
    """
    Return True if the Wi-Fi radio / adapter is currently ON.
    Checks adapter state, not just association status.
    """
    plat = _platform()
    try:
        if plat == "windows":
            result = subprocess.run(
                ["netsh", "wlan", "show", "interfaces"],
                capture_output=True, text=True, timeout=10
            )
            out = result.stdout.lower()
            # No wireless interface present at all
            if "there is no wireless interface" in out or "no wireless interface" in out:
                return False
            # Windows taskbar toggle → "Radio status: Software Off"
            # Device Manager disable → "hardware disabled" / "software disabled"
            # Check all known off-state keywords:
            off_keywords = [
                "software off", "hardware off",
                "software disabled", "hardware disabled",
                "radio off",
            ]
            if any(kw in out for kw in off_keywords):
                return False
            # Empty output (service stopped or adapter removed)
            if not out.strip():
                return False
            return True

        elif plat == "macos":
            iface = _get_macos_wifi_interface() if "_get_macos_wifi_interface" in dir() else "en0"
            result = subprocess.run(
                ["networksetup", "-getairportpower", iface],
                capture_output=True, text=True, timeout=10
            )
            return "on" in result.stdout.lower()

        elif plat == "android":
            if _is_termux():
                import json
                result = subprocess.run(
                    ["termux-wifi-connectioninfo"],
                    capture_output=True, text=True, timeout=10
                )
                data = json.loads(result.stdout)
                # supplicant_state is DISCONNECTED/COMPLETED/etc.; ip means connected
                return data.get("supplicant_state", "") != ""
            # Fallback: dumpsys
            result = subprocess.run(
                ["dumpsys", "wifi"], capture_output=True, text=True, timeout=10
            )
            return "Wi-Fi is enabled" in result.stdout or "mWifiState=enabled" in result.stdout

        elif plat == "ios":
            # Cannot query radio state programmatically in sandboxed iOS
            return True  # Assume on; scan will return empty if truly off

        else:  # linux
            result = subprocess.run(
                ["nmcli", "radio", "wifi"],
                capture_output=True, text=True, timeout=10
            )
            return "enabled" in result.stdout.lower()

    except Exception as e:
        print(f"[WiFi] Could not check Wi-Fi state: {e}", file=sys.stderr)
        return True  # Assume enabled; let scan reveal the truth


def enable_wifi() -> bool:
    """
    Programmatically enable the Wi-Fi radio / adapter.
    Returns True if the enable command succeeded (or was not needed).
    """
    plat = _platform()
    try:
        if plat == "windows":
            iface = _get_wifi_interface_name_windows()

            # Method 1: PowerShell radio management API (via temporary script)
            # This is the correct way to reverse a soft-radio-off (taskbar toggle).
            # It uses the Windows Runtime (WinRT) Radio API.
            import tempfile
            import os

            ps_script_content = (
                "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
                "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | ? { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]\n"
                "Function Await($WinRtTask, $ResultType) {\n"
                "    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)\n"
                "    $netTask = $asTask.Invoke($null, @($WinRtTask))\n"
                "    $netTask.Wait(-1) | Out-Null\n"
                "    $netTask.Result\n"
                "}\n"
                "[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null\n"
                "Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null\n"
                "$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])\n"
                "$wifi = $radios | ? { $_.Kind -eq 'WiFi' }\n"
                "if ($wifi) {\n"
                "    $res = Await ($wifi.SetStateAsync('On')) ([Windows.Devices.Radios.RadioAccessStatus])\n"
                "    Write-Output \"Result: $res\"\n"
                "} else {\n"
                "    Write-Output \"NoWifi\"\n"
                "}\n"
            )

            try:
                fd, path = tempfile.mkstemp(suffix=".ps1", text=True)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(ps_script_content)
                    
                    subprocess.run(
                        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path],
                        capture_output=True, text=True, timeout=25
                    )
                finally:
                    try:
                        os.remove(path)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[WiFi] Failed to run PowerShell script: {e}", file=sys.stderr)

            # Method 2: netsh interface enable (adapter-level, no-admin often works)
            subprocess.run(
                ["netsh", "interface", "set", "interface", iface, "admin=enabled"],
                capture_output=True, timeout=15
            )

            # Method 3: PowerShell Enable-NetAdapter (may silently fail without elevation)
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 f"Enable-NetAdapter -Name '{iface}' -Confirm:$false -ErrorAction SilentlyContinue"],
                capture_output=True, timeout=15
            )

            # Ensure WLAN AutoConfig is running
            subprocess.run(
                ["netsh", "wlan", "set", "autoconfig", "enabled=yes", f"interface={iface}"],
                capture_output=True, timeout=10
            )

            # Give the radio extra time to associate (soft-off takes longer to recover)
            time.sleep(5)
            return True

        elif plat == "macos":
            try:
                iface = _get_macos_wifi_interface()
            except Exception:
                iface = "en0"
            result = subprocess.run(
                ["networksetup", "-setairportpower", iface, "on"],
                capture_output=True, text=True, timeout=15
            )
            time.sleep(2)
            return result.returncode == 0

        elif plat == "android":
            if _is_termux():
                result = subprocess.run(
                    ["termux-wifi-enable", "true"],
                    capture_output=True, text=True, timeout=15
                )
                time.sleep(3)
                return result.returncode == 0
            # Android shell (root / ADB)
            for cmd in [
                ["svc", "wifi", "enable"],
                ["cmd", "wifi", "set-wifi-enabled", "enabled"],
                ["settings", "put", "global", "wifi_on", "1"],
            ]:
                try:
                    r = subprocess.run(cmd, capture_output=True, timeout=10)
                    if r.returncode == 0:
                        time.sleep(3)
                        return True
                except Exception:
                    continue
            return False

        elif plat == "ios":
            # Cannot enable Wi-Fi programmatically on stock iOS
            _ios_open_wifi_settings()
            return False

        else:  # linux
            result = subprocess.run(
                ["nmcli", "radio", "wifi", "on"],
                capture_output=True, text=True, timeout=15
            )
            time.sleep(2)
            return result.returncode == 0

    except Exception as e:
        print(f"[WiFi] Enable Wi-Fi error: {e}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Network scanning
# ---------------------------------------------------------------------------

def _scan_windows() -> list[dict]:
    """
    Return available Wi-Fi networks on Windows via `netsh wlan show networks`.
    Each dict has keys: ssid, signal (int 0-100), saved (bool).
    """
    networks: list[dict] = []
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "networks", "mode=bssid"],
            capture_output=True, text=True, timeout=15
        )
        lines = result.stdout.splitlines()
        current: dict = {}
        for line in lines:
            line = line.strip()
            ssid_match = re.match(r"SSID\s+\d+\s*:\s*(.*)", line)
            sig_match = re.match(r"Signal\s*:\s*(\d+)%", line)
            if ssid_match:
                if current.get("ssid"):
                    networks.append(current)
                current = {"ssid": ssid_match.group(1).strip(), "signal": 0, "saved": False}
            elif sig_match and current:
                current["signal"] = int(sig_match.group(1))
        if current.get("ssid"):
            networks.append(current)
    except Exception as e:
        print(f"[WiFi] Windows scan error: {e}", file=sys.stderr)

    # Mark saved profiles
    saved_ssids = _get_saved_ssids_windows()
    for net in networks:
        net["saved"] = net["ssid"] in saved_ssids

    return networks


def _get_saved_ssids_windows() -> set[str]:
    """Return the set of SSID names for which Windows has saved profiles."""
    saved: set[str] = set()
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "profiles"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            m = re.match(r"\s*All User Profile\s*:\s*(.*)", line)
            if m:
                saved.add(m.group(1).strip())
    except Exception as e:
        print(f"[WiFi] Could not retrieve saved profiles: {e}", file=sys.stderr)
    return saved


def _get_last_connected_windows() -> Optional[str]:
    """Return the SSID of the most recently connected network on Windows."""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            m = re.match(r"\s*SSID\s*:\s*(.*)", line)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return None


def _scan_macos() -> list[dict]:
    """Return available Wi-Fi networks on macOS via airport."""
    networks: list[dict] = []
    airport = "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport"
    try:
        result = subprocess.run(
            [airport, "-s"],
            capture_output=True, text=True, timeout=15
        )
        lines = result.stdout.splitlines()
        # Skip header line
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 3:
                continue
            # airport -s format: SSID  BSSID  RSSI  CHANNEL  HT  CC  SECURITY
            ssid = parts[0]
            try:
                rssi = int(parts[2])
                # Convert RSSI (-100 to 0 dBm) → 0-100 signal score
                signal = max(0, min(100, 2 * (rssi + 100)))
            except (ValueError, IndexError):
                signal = 0
            networks.append({"ssid": ssid, "signal": signal, "saved": False})
    except Exception as e:
        print(f"[WiFi] macOS scan error: {e}", file=sys.stderr)

    saved_ssids = _get_saved_ssids_macos()
    for net in networks:
        net["saved"] = net["ssid"] in saved_ssids
    return networks


def _get_saved_ssids_macos() -> set[str]:
    """Return saved Wi-Fi SSIDs from the macOS preferred networks list."""
    saved: set[str] = set()
    try:
        # Get the Wi-Fi interface name first
        iface_result = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True, text=True, timeout=10
        )
        iface = "Wi-Fi"
        for line in iface_result.stdout.splitlines():
            if "Wi-Fi" in line or "AirPort" in line:
                m = re.search(r"Device:\s*(\w+)", iface_result.stdout)
                if m:
                    iface = m.group(1)
                break

        result = subprocess.run(
            ["networksetup", "-listpreferredwirelessnetworks", iface],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            ssid = line.strip()
            if ssid and not ssid.lower().startswith("preferred networks"):
                saved.add(ssid)
    except Exception as e:
        print(f"[WiFi] macOS saved SSIDs error: {e}", file=sys.stderr)
    return saved


def _get_last_connected_macos() -> Optional[str]:
    """Return the SSID of the currently connected Wi-Fi network on macOS."""
    try:
        airport = "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport"
        result = subprocess.run([airport, "-I"], capture_output=True, text=True, timeout=10)
        for line in result.stdout.splitlines():
            m = re.match(r"\s*SSID:\s*(.*)", line)
            if m:
                return m.group(1).strip()
    except Exception:
        pass
    return None


def _scan_linux() -> list[dict]:
    """Return available Wi-Fi networks on Linux via nmcli."""
    networks: list[dict] = []
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "SSID,SIGNAL,IN-USE", "device", "wifi", "list"],
            capture_output=True, text=True, timeout=15
        )
        for line in result.stdout.splitlines():
            parts = line.split(":")
            if len(parts) < 3:
                continue
            ssid = parts[0].strip()
            if not ssid:
                continue
            try:
                signal = int(parts[1])
            except ValueError:
                signal = 0
            networks.append({"ssid": ssid, "signal": signal, "saved": False})
    except FileNotFoundError:
        # Fallback: iwlist
        try:
            result = subprocess.run(
                ["iwlist", "scan"],
                capture_output=True, text=True, timeout=15
            )
            current: dict = {}
            for line in result.stdout.splitlines():
                line = line.strip()
                ssid_m = re.search(r'ESSID:"(.*?)"', line)
                qual_m = re.search(r"Quality=(\d+)/(\d+)", line)
                if ssid_m:
                    if current.get("ssid"):
                        networks.append(current)
                    current = {"ssid": ssid_m.group(1), "signal": 0, "saved": False}
                elif qual_m and current:
                    current["signal"] = int(int(qual_m.group(1)) / int(qual_m.group(2)) * 100)
            if current.get("ssid"):
                networks.append(current)
        except Exception as e:
            print(f"[WiFi] Linux iwlist scan error: {e}", file=sys.stderr)
    except Exception as e:
        print(f"[WiFi] Linux nmcli scan error: {e}", file=sys.stderr)

    saved_ssids = _get_saved_ssids_linux()
    for net in networks:
        net["saved"] = net["ssid"] in saved_ssids
    return networks


def _get_saved_ssids_linux() -> set[str]:
    """Return saved Wi-Fi SSIDs via nmcli connection show."""
    saved: set[str] = set()
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            if "802-11-wireless" in line or "wifi" in line:
                saved.add(line.split(":")[0].strip())
    except Exception as e:
        print(f"[WiFi] Linux saved SSIDs error: {e}", file=sys.stderr)
    return saved


def _get_last_connected_linux() -> Optional[str]:
    """Return the currently active Wi-Fi SSID on Linux."""
    try:
        result = subprocess.run(
            ["nmcli", "-t", "-f", "NAME,TYPE,STATE", "connection", "show", "--active"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            if "802-11-wireless" in line or "wifi" in line:
                return line.split(":")[0].strip()
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Android helpers  (Termux API + cmd-wifi fallback)
# ---------------------------------------------------------------------------

def _scan_android() -> list[dict]:
    """
    Scan Wi-Fi networks on Android.
    Strategy:
      1. termux-wifi-scaninfo (Termux API) → JSON with ssid + level (RSSI).
      2. cmd wifi list-scan-results (Android 10+ shell, no Termux needed).
      3. dumpsys wifi fallback.
    """
    import json
    networks: list[dict] = []

    # --- Strategy 1: Termux API ---
    if _is_termux():
        try:
            result = subprocess.run(
                ["termux-wifi-scaninfo"],
                capture_output=True, text=True, timeout=20
            )
            data = json.loads(result.stdout)
            for ap in data:
                ssid = ap.get("ssid", "").strip()
                if not ssid:
                    continue
                rssi = ap.get("level", -100)
                signal = max(0, min(100, 2 * (rssi + 100)))
                networks.append({"ssid": ssid, "signal": signal, "saved": False})
        except Exception as e:
            print(f"[WiFi-Android] termux-wifi-scaninfo error: {e}", file=sys.stderr)

    # --- Strategy 2: cmd wifi list-scan-results (Android 10+, needs shell) ---
    if not networks:
        try:
            result = subprocess.run(
                ["cmd", "wifi", "list-scan-results"],
                capture_output=True, text=True, timeout=15
            )
            for line in result.stdout.splitlines():
                # Typical format: BSSID  Frequency  RSSI  SSID  ...
                parts = line.strip().split()
                if len(parts) < 4:
                    continue
                try:
                    rssi = int(parts[2])
                    ssid = " ".join(parts[3:])
                    if not ssid or ssid == "<unknown ssid>":
                        continue
                    signal = max(0, min(100, 2 * (rssi + 100)))
                    networks.append({"ssid": ssid, "signal": signal, "saved": False})
                except (ValueError, IndexError):
                    continue
        except Exception as e:
            print(f"[WiFi-Android] cmd wifi error: {e}", file=sys.stderr)

    # --- Strategy 3: dumpsys wifi (broader Android support) ---
    if not networks:
        try:
            result = subprocess.run(
                ["dumpsys", "wifi"],
                capture_output=True, text=True, timeout=20
            )
            for line in result.stdout.splitlines():
                m = re.search(r'SSID: "?(.*?)"?,.*RSSI: (-?\d+)', line)
                if m:
                    ssid = m.group(1).strip()
                    rssi = int(m.group(2))
                    if ssid:
                        signal = max(0, min(100, 2 * (rssi + 100)))
                        networks.append({"ssid": ssid, "signal": signal, "saved": False})
        except Exception as e:
            print(f"[WiFi-Android] dumpsys wifi error: {e}", file=sys.stderr)

    # Mark saved profiles
    saved_ssids = _get_saved_ssids_android()
    for net in networks:
        net["saved"] = net["ssid"] in saved_ssids
    return networks


def _get_saved_ssids_android() -> set[str]:
    """Return saved Wi-Fi SSIDs on Android."""
    saved: set[str] = set()

    # Termux API: current connection info gives us only the active one;
    # wpa_cli list_networks gives the full saved list.
    for cmd in [
        ["wpa_cli", "-i", "wlan0", "list_networks"],
        ["wpa_cli", "list_networks"],
    ]:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            for line in result.stdout.splitlines()[1:]:  # skip header
                parts = line.split("\t")
                if len(parts) >= 2:
                    ssid = parts[1].strip()
                    if ssid:
                        saved.add(ssid)
            if saved:
                return saved
        except Exception:
            continue

    # Fallback: cmd wifi list-networks (Android 10+)
    try:
        result = subprocess.run(
            ["cmd", "wifi", "list-networks"],
            capture_output=True, text=True, timeout=10
        )
        for line in result.stdout.splitlines():
            m = re.search(r'SSID:\s*"?(.*?)"?\s*,', line)
            if m:
                saved.add(m.group(1).strip())
    except Exception:
        pass
    return saved


def _get_current_ssid_android() -> Optional[str]:
    """Return the currently connected Wi-Fi SSID on Android."""
    # Termux API
    if _is_termux():
        try:
            import json
            result = subprocess.run(
                ["termux-wifi-connectioninfo"],
                capture_output=True, text=True, timeout=10
            )
            data = json.loads(result.stdout)
            return data.get("ssid", "").strip('"') or None
        except Exception:
            pass

    # Shell fallback
    for cmd in [["wpa_cli", "-i", "wlan0", "status"], ["wpa_cli", "status"]]:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            for line in result.stdout.splitlines():
                m = re.match(r"ssid=(.*)", line)
                if m:
                    return m.group(1).strip()
        except Exception:
            pass

    try:
        result = subprocess.run(
            ["dumpsys", "wifi"],
            capture_output=True, text=True, timeout=15
        )
        m = re.search(r'mWifiInfo.*?SSID: "?(.*?)"?,', result.stdout)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return None


def _connect_android_saved(ssid: str) -> bool:
    """
    Connect to a saved Wi-Fi network on Android.
    Tries wpa_cli first, then cmd wifi.
    """
    # Find network id via wpa_cli
    for wpa_cmd in [
        ["wpa_cli", "-i", "wlan0", "list_networks"],
        ["wpa_cli", "list_networks"],
    ]:
        try:
            result = subprocess.run(wpa_cmd, capture_output=True, text=True, timeout=10)
            net_id = None
            for line in result.stdout.splitlines()[1:]:
                parts = line.split("\t")
                if len(parts) >= 2 and parts[1].strip() == ssid:
                    net_id = parts[0].strip()
                    break
            if net_id:
                iface = "-i" if "wlan0" in wpa_cmd else ""
                sel_cmd = ["wpa_cli"]
                if iface:
                    sel_cmd += ["-i", "wlan0"]
                sel_cmd += ["select_network", net_id]
                subprocess.run(sel_cmd, capture_output=True, timeout=15)
                return True
        except Exception:
            pass

    # cmd wifi connect-network (Android 10+, open networks or known PSK)
    try:
        result = subprocess.run(
            ["cmd", "wifi", "connect-network", ssid, "open"],
            capture_output=True, text=True, timeout=20
        )
        return result.returncode == 0
    except Exception:
        pass
    return False


def _connect_android_new(ssid: str, password: str) -> bool:
    """
    Connect to a new WPA2 Wi-Fi network on Android.
    Uses cmd wifi (Android 10+) — password is passed as an argument, not logged.
    """
    try:
        result = subprocess.run(
            ["cmd", "wifi", "connect-network", ssid, "wpa2", password],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0:
            return True
    except Exception as e:
        print(f"[WiFi-Android] cmd wifi connect-network error: {e}", file=sys.stderr)

    # Fallback: wpa_cli add_network / set_network sequence
    try:
        for wpa_prefix in [["wpa_cli", "-i", "wlan0"], ["wpa_cli"]]:
            try:
                add_r = subprocess.run(
                    wpa_prefix + ["add_network"],
                    capture_output=True, text=True, timeout=10
                )
                net_id = add_r.stdout.strip().splitlines()[-1].strip()
                if not net_id.isdigit():
                    continue

                cmds = [
                    wpa_prefix + ["set_network", net_id, "ssid", f'\'{ssid}\''],
                    wpa_prefix + ["set_network", net_id, "psk", f'\'{password}\''],
                    wpa_prefix + ["set_network", net_id, "key_mgmt", "WPA-PSK"],
                    wpa_prefix + ["enable_network", net_id],
                    wpa_prefix + ["select_network", net_id],
                    wpa_prefix + ["save_config"],
                ]
                for c in cmds:
                    subprocess.run(c, capture_output=True, timeout=10)
                return True
            except Exception:
                continue
    except Exception as e:
        print(f"[WiFi-Android] wpa_cli sequence error: {e}", file=sys.stderr)
    return False


# ---------------------------------------------------------------------------
# iOS helpers  (Pythonista / sandboxed Python)
# ---------------------------------------------------------------------------

def _ios_open_wifi_settings() -> None:
    """Open the iOS Wi-Fi settings panel via URL scheme."""
    import webbrowser
    webbrowser.open("App-Prefs:root=WIFI")


def _scan_ios() -> list[dict]:
    """
    Attempt to scan Wi-Fi networks on iOS.

    On stock iOS (sandboxed Python / Pythonista), scanning is not permitted.
    On jailbroken devices or in Pythonista with the Entitlement Editor tweak,
    NEHotspotNetwork.scanForNetworksWithCompletionHandler_ may succeed.

    Returns an empty list if scanning is not available; the caller will
    fall through to the Settings deep-link flow.
    """
    networks: list[dict] = []
    try:
        import objc  # type: ignore
        from Foundation import NSRunLoop, NSDate  # type: ignore
        NetworkExtension = objc.loadBundle(
            "NetworkExtension",
            bundle_path="/System/Library/Frameworks/NetworkExtension.framework"
        )
        NEHotspotNetwork = objc.lookUpClass("NEHotspotNetwork")  # type: ignore

        scan_results: list = []
        done = [False]

        def _handler(result, error):  # type: ignore
            if result:
                scan_results.extend(result)
            done[0] = True

        NEHotspotNetwork.scanForNetworksWithCompletionHandler_(_handler)

        # Spin run-loop up to 10 s waiting for callback
        deadline = time.time() + 10
        while not done[0] and time.time() < deadline:
            NSRunLoop.mainRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.5))

        for net in scan_results:
            try:
                ssid = str(net.SSID())
                signal = int(net.signalStrength() * 100)
                networks.append({"ssid": ssid, "signal": signal, "saved": net.isKnown()})
            except Exception:
                pass
    except Exception:
        pass  # Sandboxed — expected to fail silently
    return networks


def _get_current_ssid_ios() -> Optional[str]:
    """Return current Wi-Fi SSID on iOS via NEHotspotNetwork or CNCopyCurrentNetworkInfo."""
    # CNCopyCurrentNetworkInfo requires the com.apple.developer.networking.wifi-info entitlement
    try:
        import ctypes
        SystemConfiguration = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/SystemConfiguration.framework/SystemConfiguration"
        )
        # Only works in App context with the entitlement
    except Exception:
        pass

    # Pythonista objc bridge fallback
    try:
        import objc  # type: ignore
        CNCopyCurrentNetworkInfo = objc.lookUpClass("CWWiFiClient")  # type: ignore
        client = CNCopyCurrentNetworkInfo.sharedWiFiClient()
        iface = client.interface()
        if iface:
            return str(iface.ssid())
    except Exception:
        pass
    return None


def _connect_ios_saved(ssid: str) -> bool:
    """
    Attempt to connect to a known (saved) network on iOS.
    NEHotspotConfigurationManager requires the com.apple.developer.networking.HotspotConfiguration
    entitlement — available in App Store apps and jailbroken devices.
    """
    try:
        import objc  # type: ignore
        from Foundation import NSRunLoop, NSDate  # type: ignore
        NetworkExtension = objc.loadBundle(
            "NetworkExtension",
            bundle_path="/System/Library/Frameworks/NetworkExtension.framework"
        )
        NEHotspotConfigurationManager = objc.lookUpClass("NEHotspotConfigurationManager")  # type: ignore
        manager = NEHotspotConfigurationManager.sharedManager()

        done = [False]
        success = [False]

        def _handler(error):  # type: ignore
            success[0] = (error is None)
            done[0] = True

        manager.applyConfiguration_completionHandler_(
            objc.lookUpClass("NEHotspotConfiguration").alloc().initWithSSID_(ssid),
            _handler
        )

        deadline = time.time() + 15
        while not done[0] and time.time() < deadline:
            NSRunLoop.mainRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.5))

        return success[0]
    except Exception:
        return False


def _connect_ios_new(ssid: str, password: str) -> bool:
    """
    Connect to a WPA2 network on iOS using NEHotspotConfigurationManager.
    Password is held only in memory and passed to the objc bridge — never logged.
    """
    try:
        import objc  # type: ignore
        from Foundation import NSRunLoop, NSDate  # type: ignore
        objc.loadBundle(
            "NetworkExtension",
            bundle_path="/System/Library/Frameworks/NetworkExtension.framework"
        )
        NEHotspotConfiguration = objc.lookUpClass("NEHotspotConfiguration")  # type: ignore
        NEHotspotConfigurationManager = objc.lookUpClass("NEHotspotConfigurationManager")  # type: ignore

        config = NEHotspotConfiguration.alloc().initWithSSID_passphrase_isWEP_(
            ssid, password, False
        )
        config.setJoinOnce_(False)  # Save credentials for future
        manager = NEHotspotConfigurationManager.sharedManager()

        done = [False]
        success = [False]

        def _handler(error):  # type: ignore
            success[0] = (error is None)
            done[0] = True

        manager.applyConfiguration_completionHandler_(config, _handler)

        deadline = time.time() + 20
        while not done[0] and time.time() < deadline:
            NSRunLoop.mainRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.5))

        return success[0]
    except Exception as e:
        print(f"[WiFi-iOS] NEHotspotConfiguration error: {e}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Public scanner entry point
# ---------------------------------------------------------------------------

def scan_wifi_networks() -> list[dict]:
    """Scan and return available Wi-Fi networks, sorted by signal strength (desc)."""
    plat = _platform()
    if plat == "windows":
        networks = _scan_windows()
    elif plat == "macos":
        networks = _scan_macos()
    elif plat == "android":
        networks = _scan_android()
    elif plat == "ios":
        networks = _scan_ios()  # may return [] on sandboxed devices
    else:
        networks = _scan_linux()

    # De-duplicate SSIDs (keep strongest signal per SSID)
    seen: dict[str, dict] = {}
    for net in networks:
        ssid = net["ssid"]
        if ssid not in seen or net["signal"] > seen[ssid]["signal"]:
            seen[ssid] = net

    result = sorted(seen.values(), key=lambda n: n["signal"], reverse=True)
    return result


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------

def _connect_windows_saved(ssid: str) -> bool:
    """Connect to a saved Windows Wi-Fi profile by SSID name."""
    try:
        result = subprocess.run(
            ["netsh", "wlan", "connect", f"name={ssid}"],
            capture_output=True, text=True, timeout=20
        )
        return "successfully" in result.stdout.lower() or result.returncode == 0
    except Exception as e:
        print(f"[WiFi] Windows connect error: {e}", file=sys.stderr)
        return False


def _connect_windows_new(ssid: str, password: str) -> bool:
    """
    Connect to a new Windows Wi-Fi network using a temporary XML profile.
    The password is written to a temp file and immediately deleted so it is
    never visible in command-line history or logs.
    """
    import tempfile
    import xml.sax.saxutils as saxutils

    ssid_hex = ssid.encode("utf-8").hex()
    safe_ssid = saxutils.escape(ssid)
    safe_pass = saxutils.escape(password)

    profile_xml = f"""<?xml version="1.0"?>
<WLANProfile xmlns="http://www.microsoft.com/networking/WLAN/profile/v1">
    <name>{safe_ssid}</name>
    <SSIDConfig>
        <SSID>
            <hex>{ssid_hex}</hex>
            <name>{safe_ssid}</name>
        </SSID>
    </SSIDConfig>
    <connectionType>ESS</connectionType>
    <connectionMode>auto</connectionMode>
    <MSM>
        <security>
            <authEncryption>
                <authentication>WPA2PSK</authentication>
                <encryption>AES</encryption>
                <useOneX>false</useOneX>
            </authEncryption>
            <sharedKey>
                <keyType>passPhrase</keyType>
                <protected>false</protected>
                <keyMaterial>{safe_pass}</keyMaterial>
            </sharedKey>
        </security>
    </MSM>
</WLANProfile>"""

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".xml", delete=False, encoding="utf-8"
        ) as tmp:
            tmp.write(profile_xml)
            tmp_path = tmp.name

        add_result = subprocess.run(
            ["netsh", "wlan", "add", "profile", f"filename={tmp_path}"],
            capture_output=True, text=True, timeout=15
        )
        if add_result.returncode != 0:
            return False

        conn_result = subprocess.run(
            ["netsh", "wlan", "connect", f"name={ssid}"],
            capture_output=True, text=True, timeout=20
        )
        return "successfully" in conn_result.stdout.lower() or conn_result.returncode == 0

    except Exception as e:
        print(f"[WiFi] Windows new connection error: {e}", file=sys.stderr)
        return False
    finally:
        # Always delete the temp XML so the password is not left on disk
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _connect_macos_saved(ssid: str) -> bool:
    """Connect to a preferred (saved) network on macOS."""
    try:
        iface = _get_macos_wifi_interface()
        result = subprocess.run(
            ["networksetup", "-setairportnetwork", iface, ssid],
            capture_output=True, text=True, timeout=30
        )
        return result.returncode == 0
    except Exception as e:
        print(f"[WiFi] macOS saved connect error: {e}", file=sys.stderr)
        return False


def _connect_macos_new(ssid: str, password: str) -> bool:
    """Connect to a new Wi-Fi network on macOS. Password passed directly to networksetup (not logged)."""
    try:
        iface = _get_macos_wifi_interface()
        result = subprocess.run(
            ["networksetup", "-setairportnetwork", iface, ssid, password],
            capture_output=True, text=True, timeout=30
        )
        return result.returncode == 0
    except Exception as e:
        print(f"[WiFi] macOS new connect error: {e}", file=sys.stderr)
        return False


def _get_macos_wifi_interface() -> str:
    """Return the macOS Wi-Fi interface name (e.g. 'en0')."""
    try:
        result = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True, text=True, timeout=10
        )
        lines = result.stdout.splitlines()
        for i, line in enumerate(lines):
            if "Wi-Fi" in line or "AirPort" in line:
                for j in range(i + 1, min(i + 4, len(lines))):
                    m = re.search(r"Device:\s*(\w+)", lines[j])
                    if m:
                        return m.group(1)
    except Exception:
        pass
    return "en0"


def _connect_linux_saved(ssid: str) -> bool:
    """Connect to a saved nmcli connection by SSID."""
    try:
        result = subprocess.run(
            ["nmcli", "connection", "up", ssid],
            capture_output=True, text=True, timeout=30
        )
        return result.returncode == 0
    except Exception as e:
        print(f"[WiFi] Linux saved connect error: {e}", file=sys.stderr)
        return False


def _connect_linux_new(ssid: str, password: str) -> bool:
    """Connect to a new Wi-Fi network on Linux via nmcli. Password is not logged."""
    try:
        result = subprocess.run(
            ["nmcli", "device", "wifi", "connect", ssid, "password", password],
            capture_output=True, text=True, timeout=30
        )
        return result.returncode == 0
    except Exception as e:
        print(f"[WiFi] Linux new connect error: {e}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# Verify connectivity after connection attempt
# ---------------------------------------------------------------------------

def _verify_connection(ssid: str, timeout: float = 12.0) -> bool:
    """Poll until connected to `ssid` or timeout elapses."""
    deadline = time.time() + timeout
    plat = _platform()
    while time.time() < deadline:
        connected_ssid = None
        try:
            if plat == "windows":
                connected_ssid = _get_last_connected_windows()
            elif plat == "macos":
                connected_ssid = _get_last_connected_macos()
            elif plat == "android":
                connected_ssid = _get_current_ssid_android()
            elif plat == "ios":
                connected_ssid = _get_current_ssid_ios()
            else:
                connected_ssid = _get_last_connected_linux()
        except Exception:
            pass
        if connected_ssid and connected_ssid.lower() == ssid.lower():
            return True
        time.sleep(1.5)
    return False


# ---------------------------------------------------------------------------
# Connect with saved credentials
# ---------------------------------------------------------------------------

def _connect_saved(ssid: str) -> bool:
    plat = _platform()
    if plat == "windows":
        return _connect_windows_saved(ssid)
    elif plat == "macos":
        return _connect_macos_saved(ssid)
    elif plat == "android":
        return _connect_android_saved(ssid)
    elif plat == "ios":
        return _connect_ios_saved(ssid)
    else:
        return _connect_linux_saved(ssid)


def _connect_new(ssid: str, password: str) -> bool:
    plat = _platform()
    if plat == "windows":
        return _connect_windows_new(ssid, password)
    elif plat == "macos":
        return _connect_macos_new(ssid, password)
    elif plat == "android":
        return _connect_android_new(ssid, password)
    elif plat == "ios":
        return _connect_ios_new(ssid, password)
    else:
        return _connect_linux_new(ssid, password)


# ---------------------------------------------------------------------------
# Intent detection
# ---------------------------------------------------------------------------

WIFI_CONNECT_KEYWORDS = [
    "connect to wi-fi", "connect to wifi", "connect to wi fi",
    "connect me to wi-fi", "connect me to wifi", "connect me to wi fi",
    "join wi-fi", "join wifi", "join a wi-fi", "join a wifi",
    "connect internet", "connect to internet", "connect to the internet",
    "connect to network", "join network", "turn on wifi", "turn on wi-fi",
    "enable wifi", "enable wi-fi",
    "activate wifi", "activate wi-fi", "activate wi fi",
    "start wifi", "start wi-fi", "start wi fi",
    "wifi on", "wi-fi on", "wi fi on",
    "turn wifi on", "turn wi-fi on", "turn wi fi on",
    "switch on wifi", "switch on wi-fi", "switch on wi fi",
    # Hindi / Gujarati phonetic variants
    "वाईफाई कनेक्ट", "wifi connect", "इंटरनेट कनेक्ट",
    "વાઈફાઈ કનેક્ટ", "ઇન્ટરનેટ", "wifi कनेक्ट करो",
]


def is_wifi_connect_command(text: str) -> bool:
    """Return True if `text` is a Wi-Fi connection command."""
    normalized = text.lower().strip()
    normalized = re.sub(r"[^\w\s\-]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    
    # Check verb + noun combinations for flexible commands like "switch to Sukla 4G Wi-Fi"
    verbs = ["connect", "join", "switch", "change", "enable", "activate", "start", "turn"]
    nouns = ["wifi", "wi-fi", "wi fi", "internet", "network"]
    
    has_verb = any(v in normalized for v in verbs)
    has_noun = any(n in normalized for n in nouns)
    if has_verb and has_noun:
        return True
        
    return any(kw in normalized for kw in WIFI_CONNECT_KEYWORDS)


# ---------------------------------------------------------------------------
# Password capture via voice
# ---------------------------------------------------------------------------

def _capture_password_voice(ssid: str, assistant) -> Optional[str]:
    """
    Ask the user to say the password for `ssid` and return what was
    transcribed. Returns None if the user cancels.
    """
    from asr import preprocess_audio
    from audio import play_beep

    prompt = f"What is the password for {ssid}?"
    assistant.speaker.speak(
        prompt, "en",
        on_start_playing=lambda: print(f"System: {prompt}")
    )
    play_beep()
    print("Listening for password...")

    try:
        audio = assistant.capture_utterance(timeout=20)
        audio = preprocess_audio(audio)
        raw, _, _ = assistant.whisper.transcribe(audio)
        password = raw.strip()
        # Do NOT print the password
        if not password or any(kw in password.lower() for kw in ["cancel", "stop", "never mind", "no"]):
            return None
        return password
    except TimeoutError:
        return None
    except Exception as e:
        print(f"[WiFi] Password capture error: {e}", file=sys.stderr)
        return None


def _ask_network_choice(networks: list[dict], assistant) -> Optional[dict]:
    """
    List available networks (without saved passwords), ask the user which one
    they want, and return the chosen network dict or None on cancel.
    """
    from asr import preprocess_audio
    from audio import play_beep

    numbered = []
    for i, net in enumerate(networks[:9], start=1):
        numbered.append(f"{i}. {net['ssid']}")
    options_text = ", ".join(f"Option {n}" for n in range(1, len(numbered) + 1))

    print("\nSystem: Available Wi-Fi networks:")
    for item in numbered:
        print(f"  {item}")

    list_str = ". ".join(numbered)
    prompt = (
        f"I couldn't find any available saved Wi-Fi networks. "
        f"Available networks are: {list_str}. "
        f"Which network would you like to connect to?"
    )
    assistant.speaker.speak(
        prompt, "en",
        on_start_playing=lambda: print(f"\nSystem: Which network would you like to connect to?")
    )
    play_beep()
    print("Listening for network choice...")

    try:
        audio = assistant.capture_utterance(timeout=20)
        audio = preprocess_audio(audio)
        choice_text, _, _ = assistant.whisper.transcribe(audio)
        choice_text = choice_text.lower().strip()
        print(f"[WiFi] User chose: '{choice_text}'")
    except TimeoutError:
        return None
    except Exception:
        return None

    if any(kw in choice_text for kw in ["cancel", "stop", "never mind", "none"]):
        return None

    # Number → index
    number_map = {
        "one": 1, "first": 1, "1": 1,
        "two": 2, "second": 2, "2": 2,
        "three": 3, "third": 3, "3": 3,
        "four": 4, "fourth": 4, "4": 4,
        "five": 5, "fifth": 5, "5": 5,
        "six": 6, "sixth": 6, "6": 6,
        "seven": 7, "seventh": 7, "7": 7,
        "eight": 8, "eighth": 8, "8": 8,
        "nine": 9, "ninth": 9, "9": 9,
    }
    selected_idx = None
    for word, val in number_map.items():
        if re.search(rf"\b{re.escape(word)}\b", choice_text):
            if 1 <= val <= len(networks):
                selected_idx = val - 1
                break

    # Fuzzy SSID match if no number detected
    if selected_idx is None:
        best_score = -1
        for i, net in enumerate(networks[:9]):
            ssid_lower = net["ssid"].lower()
            # Simple substring match score
            score = 0
            for word in choice_text.split():
                if word in ssid_lower:
                    score += len(word)
            if score > best_score:
                best_score = score
                selected_idx = i
        if best_score == 0:
            selected_idx = None

    if selected_idx is not None and 0 <= selected_idx < len(networks):
        return networks[selected_idx]
    return None


def _find_mentioned_ssid(command_text: str, networks: list[dict]) -> Optional[dict]:
    """Find a network in the scan results whose SSID is mentioned in the command_text."""
    cmd_lower = command_text.lower().strip()
    
    # Try exact substring match first
    for net in networks:
        ssid_lower = net["ssid"].lower()
        if ssid_lower in cmd_lower:
            return net
            
    # Try fuzzy/word overlap if exact match not found (e.g. "sukla 4g" vs "shukla 4g")
    import re
    def normalize_word(w):
        w = w.lower()
        replacements = [("sh", "s"), ("c", "k"), ("ph", "f"), ("v", "w")]
        for a, b in replacements:
            w = w.replace(a, b)
        return re.sub(r"[^\w]", "", w)
        
    cmd_words = [normalize_word(w) for w in cmd_lower.split() if w]
    
    best_match = None
    best_match_score = 0
    
    for net in networks:
        ssid_words = [normalize_word(w) for w in net["ssid"].lower().split() if w]
        if not ssid_words:
            continue
        matches = sum(1 for w in ssid_words if w in cmd_words)
        match_ratio = matches / len(ssid_words)
        if match_ratio >= 0.7 and match_ratio > best_match_score:
            best_match_score = match_ratio
            best_match = net
            
    return best_match


# ---------------------------------------------------------------------------
# Main entry point: execute_wifi_connect_command
# ---------------------------------------------------------------------------

def execute_wifi_connect_command(assistant, command_text: Optional[str] = None) -> bool:
    """
    Full Wi-Fi connection workflow for the voice assistant.

    Priority 1: Saved networks → connect silently.
    Priority 2: No saved network → ask user, capture password via voice.
    """
    plat = _platform()

    # --- iOS sandboxed fallback: scanning not permitted ---
    # On stock iOS (Pythonista without HotspotConfiguration entitlement),
    # no programmatic scan or connection API is available.  We open the
    # Wi-Fi settings panel and ask the user to connect manually.
    if plat == "ios":
        ios_nets = _scan_ios()
        if not ios_nets:
            msg = (
                "Wi-Fi scanning is restricted on this iOS device. "
                "I am opening Wi-Fi settings so you can connect manually. "
                "Please select your network and enter the password there."
            )
            assistant.speaker.speak(
                msg, "en",
                on_start_playing=lambda: print(f"System: {msg}\n")
            )
            _ios_open_wifi_settings()
            return True
        # If scan succeeded (jailbroken / entitled runtime), fall through
        # to the normal priority-1 / priority-2 flow below using ios_nets.
        networks = ios_nets
    else:
        # -----------------------------------------------------------------
        # Scan first (pass 1).  If empty, Wi-Fi may be toggled off even
        # though the adapter still appears in netsh — auto-enable and retry.
        # -----------------------------------------------------------------
        wifi_was_enabled = is_wifi_enabled()

        if not wifi_was_enabled:
            # Definitively off — enable silently without speaking to the user
            print("System: Wi-Fi is currently disabled. Enabling programmatically...")
            enable_wifi()

        print("System: Scanning for available Wi-Fi networks...")
        networks = scan_wifi_networks()

        # Pass 2: scan returned empty but we thought WiFi was on →
        # Windows taskbar toggle may have put radio in limbo; try enabling.
        if not networks and wifi_was_enabled:
            print("System: No networks found. Attempting silent radio enable and rescanning...")
            enable_wifi()
            networks = scan_wifi_networks()

    if not networks:
        msg = (
            "I couldn't find any Wi-Fi networks nearby. "
            "Please make sure Wi-Fi is enabled and that you are within range of a network."
        )
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True

    # --- Priority 0: Check for explicitly mentioned SSID in command text ---
    if command_text:
        mentioned_net = _find_mentioned_ssid(command_text, networks)
        if mentioned_net:
            ssid = mentioned_net["ssid"]
            print(f"System: User explicitly requested network: {ssid}")
            if mentioned_net["saved"]:
                msg = f"Connecting to {ssid}..."
                assistant.speaker.speak(
                    msg, "en",
                    on_start_playing=lambda: print(f"System: {msg}")
                )
                ok = _connect_saved(ssid)
                if ok and _verify_connection(ssid):
                    msg_ok = f"Connected successfully to {ssid}."
                    assistant.speaker.speak(
                        msg_ok, "en",
                        on_start_playing=lambda m=msg_ok: print(f"System: {m}\n")
                    )
                    return True
                print(f"System: Connection to saved network {ssid} failed. Falling back to default list.")
            else:
                # Prompt for password directly for this specific network
                password = _capture_password_voice(ssid, assistant)
                if password is not None:
                    msg_try = f"Connecting to {ssid}."
                    assistant.speaker.speak(
                        msg_try, "en",
                        on_start_playing=lambda m=msg_try: print(f"System: {m}")
                    )
                    ok = _connect_new(ssid, password)
                    if ok and _verify_connection(ssid):
                        msg_ok = f"Connected successfully to {ssid}."
                        assistant.speaker.speak(
                            msg_ok, "en",
                            on_start_playing=lambda m=msg_ok: print(f"System: {m}\n")
                        )
                        return True
                    print(f"System: Connection to new network {ssid} failed. Falling back to default list.")

    # --- Priority 1: saved networks ---
    saved_nets = [n for n in networks if n["saved"]]

    # Build priority order: strongest signal first; if equal signal, last-connected goes first
    plat = _platform()
    try:
        last_connected: Optional[str] = None
        if plat == "windows":
            last_connected = _get_last_connected_windows()
        elif plat == "macos":
            last_connected = _get_last_connected_macos()
        elif plat == "android":
            last_connected = _get_current_ssid_android()
        elif plat == "ios":
            last_connected = _get_current_ssid_ios()
        else:
            last_connected = _get_last_connected_linux()
    except Exception:
        last_connected = None

    def saved_priority_key(net: dict):
        # Higher = more preferred
        recency_bonus = 10 if last_connected and net["ssid"] == last_connected else 0
        return net["signal"] + recency_bonus

    saved_nets.sort(key=saved_priority_key, reverse=True)

    for candidate in saved_nets:
        ssid = candidate["ssid"]
        msg = f"I found a previously saved Wi-Fi network named {ssid}. Connecting now."
        assistant.speaker.speak(
            msg, "en",
            on_start_playing=lambda m=msg: print(f"System: {m}")
        )

        ok = _connect_saved(ssid)
        if ok:
            verified = _verify_connection(ssid)
            if verified:
                msg_ok = f"Connected successfully to {ssid}."
                assistant.speaker.speak(
                    msg_ok, "en",
                    on_start_playing=lambda m=msg_ok: print(f"System: {m}\n")
                )
                return True

        msg_fail = f"Unable to connect to {ssid}."
        print(f"System: {msg_fail}")
        # Try next saved network silently

    # If we had saved candidates but all failed
    if saved_nets:
        msg = "All saved networks failed to connect."
        print(f"System: {msg}")

    # --- Priority 2: ask user for a network ---
    unsaved_nets = [n for n in networks if not n["saved"]]

    # Show all networks (unsaved) for user selection
    if not unsaved_nets:
        # Edge case: all networks are saved but connection kept failing
        unsaved_nets = networks  # allow re-try with any listed network

    if not unsaved_nets:
        msg = "No Wi-Fi networks are available. Please check your Wi-Fi adapter."
        assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
        return True

    # Retry loop for choosing network + entering password
    max_retries = 3
    for attempt in range(max_retries):
        chosen = _ask_network_choice(unsaved_nets, assistant)
        if chosen is None:
            msg = "Wi-Fi connection cancelled."
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
            return True

        ssid = chosen["ssid"]

        # Capture password via voice
        password = _capture_password_voice(ssid, assistant)
        if password is None:
            msg = "No password received. Wi-Fi connection cancelled."
            assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
            return True

        # Connect
        msg_try = f"Connecting to {ssid}."
        assistant.speaker.speak(
            msg_try, "en",
            on_start_playing=lambda m=msg_try: print(f"System: {m}")
        )
        ok = _connect_new(ssid, password)

        if ok:
            verified = _verify_connection(ssid)
            if verified:
                msg_ok = f"Connected successfully to {ssid}."
                assistant.speaker.speak(
                    msg_ok, "en",
                    on_start_playing=lambda m=msg_ok: print(f"System: {m}\n")
                )
                return True

        # Connection failed
        msg_fail = f"Unable to connect to {ssid}. Would you like to try again or choose another network?"
        assistant.speaker.speak(
            msg_fail, "en",
            on_start_playing=lambda m=msg_fail: print(f"System: {m}")
        )

        from audio import play_beep
        from asr import preprocess_audio

        play_beep()
        print("Listening for response...")
        try:
            audio = assistant.capture_utterance(timeout=10)
            audio = preprocess_audio(audio)
            resp, _, _ = assistant.whisper.transcribe(audio)
            resp = resp.lower().strip()
            print(f"[WiFi] User response: '{resp}'")

            if any(kw in resp for kw in ["cancel", "stop", "no", "never mind"]):
                msg = "Wi-Fi connection cancelled."
                assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
                return True
            # "try again" → continue loop with same network
            if "again" in resp or "retry" in resp or "same" in resp:
                unsaved_nets = [chosen] + [n for n in unsaved_nets if n["ssid"] != ssid]
            # otherwise loop and ask again which network they want
        except (TimeoutError, Exception):
            pass

    # All retries exhausted
    msg = "Wi-Fi connection failed after multiple attempts."
    assistant.speaker.speak(msg, "en", on_start_playing=lambda: print(f"System: {msg}\n"))
    return True


def is_connected_to_internet() -> bool:
    """Check if the system has an active internet connection by trying to connect to Google or Cloudflare."""
    import socket
    try:
        socket.setdefaulttimeout(3.0)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("1.1.1.1", 53))
        s.close()
        return True
    except Exception:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.connect(("www.google.com", 80))
            s.close()
            return True
        except Exception:
            return False


def ensure_internet_connection(assistant, detected_lang: str = "en") -> bool:
    """
    Verify internet connectivity. If offline, attempt automatic recovery:
      - Windows/macOS/Linux: Run Wi-Fi connect flow.
      - Android/iOS: Turn on Mobile Data first, fall back to Wi-Fi if unsuccessful.
    """
    if is_connected_to_internet():
        return True

    def speak_msg(text: str):
        translated = text
        if detected_lang != "en" and getattr(assistant, "translator", None) is not None:
            try:
                translated = assistant.get_translation(text, "en", detected_lang)
            except Exception:
                pass
        assistant.speaker.speak(translated, detected_lang, on_start_playing=lambda: print(f"System: {translated}\n"))

    speak_msg("You are not connected to the internet. Attempting to connect automatically...")

    plat = _platform()

    if plat in ("android", "ios"):
        speak_msg("Attempting to enable mobile data...")
        connected = False
        if plat == "android":
            commands_to_try = [
                ["svc", "data", "enable"],
                ["settings", "put", "global", "mobile_data", "1"],
                ["cmd", "phone", "data", "enable"]
            ]
            for cmd in commands_to_try:
                try:
                    subprocess.run(cmd, capture_output=True, timeout=10)
                except Exception:
                    pass
            for _ in range(5):
                time.sleep(1)
                if is_connected_to_internet():
                    connected = True
                    break
        elif plat == "ios":
            import webbrowser
            try:
                webbrowser.open("App-Prefs:root=MOBILE_DATA_SETTINGS_ID")
            except Exception:
                try:
                    webbrowser.open("App-Prefs:root=CELLULAR")
                except Exception:
                    pass
            speak_msg("Please enable mobile data in the settings screen that was just opened.")
            for _ in range(10):
                time.sleep(1)
                if is_connected_to_internet():
                    connected = True
                    break

        if connected:
            speak_msg("Connected to the internet successfully via mobile data.")
            return True

        speak_msg("Could not connect via mobile data. Attempting to connect to Wi-Fi...")
        execute_wifi_connect_command(assistant)
    else:
        execute_wifi_connect_command(assistant)

    if is_connected_to_internet():
        speak_msg("Connected to the internet successfully.")
        return True
    else:
        speak_msg("Failed to establish an internet connection. Please connect manually.")
        return False


def unlock_local_device() -> bool:
    """Unlock the local device's screen/session based on the platform without passwords."""
    import sys
    import subprocess
    import os
    import time
    plat = sys.platform
    
    # Determine if Android
    is_android = os.environ.get("ANDROID_ROOT") or os.path.exists("/system/bin/app_process")
    
    try:
        if is_android:
            # Android local zero-credential bypass
            subprocess.run(["input", "keyevent", "KEYCODE_WAKEUP"], capture_output=True, timeout=5)
            time.sleep(0.5)
            subprocess.run(["wm", "dismiss-keyguard"], capture_output=True, timeout=5)
            subprocess.run(["input", "keyevent", "82"], capture_output=True, timeout=5)
            # Simulate a swipe up gesture fallback for Smart Lock
            subprocess.run(["input", "swipe", "500", "1500", "500", "500", "200"], capture_output=True, timeout=5)
            time.sleep(0.5)
            # Best-effort settings overrides
            subprocess.run(["locksettings", "set-disabled", "true"], capture_output=True, timeout=5)
            subprocess.run(["locksettings", "clear"], capture_output=True, timeout=5)
            # Return Home
            subprocess.run(["input", "keyevent", "3"], capture_output=True, timeout=5)
            return True
        elif plat == "win32":
            # Windows keypress simulation to dismiss lockscreen overlay
            ps_code = '[void][System.Reflection.Assembly]::LoadWithPartialName("System.Windows.Forms"); [System.Windows.Forms.SendKeys]::SendWait("{ESC}")'
            subprocess.run(["powershell", "-Command", ps_code], capture_output=True, timeout=5)
            return True
        elif plat == "darwin":
            # macOS AppleScript wake and screensaver termination
            subprocess.run(["killall", "ScreenSaverEngine"], capture_output=True, timeout=5)
            as_code = 'tell application "System Events" to key code 123'  # left arrow
            subprocess.run(["osascript", "-e", as_code], capture_output=True, timeout=5)
            return True
        else:
            # Linux session unlock and keypress
            subprocess.run(["loginctl", "unlock-session"], capture_output=True, timeout=5)
            subprocess.run(["xdotool", "key", "Escape"], capture_output=True, timeout=5)
            return True
    except Exception as e:
        print(f"[Unlock] Failed to unlock local device: {e}", file=sys.stderr)
        return False


def get_mac_from_arp(ip_address: str) -> Optional[str]:
    """Retrieve MAC address for a given IP address using the OS ARP table."""
    import subprocess
    import re
    import sys
    plat = sys.platform
    try:
        if plat == "win32":
            res = subprocess.run(["arp", "-a", ip_address], capture_output=True, text=True, timeout=5)
            m = re.search(r"([0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2}[-:][0-9a-fA-F]{2})", res.stdout)
            if m:
                return m.group(1).replace("-", ":").lower()
        else:
            res = subprocess.run(["arp", "-an"], capture_output=True, text=True, timeout=5)
            for line in res.stdout.splitlines():
                if ip_address in line:
                    m = re.search(r"([0-9a-fA-F]{2}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2})", line)
                    if m:
                        return m.group(1).lower()
    except Exception:
        pass
    return None


def send_wake_on_lan(mac_address: str) -> bool:
    """Send a Wake-on-LAN magic packet to wake up a remote computer/device."""
    import socket
    clean_mac = mac_address.replace(":", "").replace("-", "").replace(".", "")
    if len(clean_mac) != 12:
        return False
    try:
        data = bytes.fromhex("FF" * 6 + clean_mac * 16)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(data, ("255.255.255.255", 9))
        sock.sendto(data, ("255.255.255.255", 7))
        sock.close()
        return True
    except Exception:
        return False


def try_adb_unlock_over_wifi(ip: str) -> bool:
    """Attempt to connect and unlock an Android device over Wi-Fi ADB without passwords."""
    import socket
    import subprocess
    import time
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        res = s.connect_ex((ip, 5555))
        s.close()
        if res != 0:
            return False
    except Exception:
        return False
        
    try:
        subprocess.run(["adb", "connect", f"{ip}:5555"], capture_output=True, timeout=5)
        devices_res = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=5)
        serial = f"{ip}:5555"
        if serial in devices_res.stdout:
            # Wake screen
            subprocess.run(["adb", "-s", serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP"], capture_output=True, timeout=5)
            time.sleep(0.5)
            # Dismiss keyguard
            subprocess.run(["adb", "-s", serial, "shell", "wm", "dismiss-keyguard"], capture_output=True, timeout=5)
            subprocess.run(["adb", "-s", serial, "shell", "input", "keyevent", "82"], capture_output=True, timeout=5)
            # Swipe up for Smart Lock / swipe lock screen
            subprocess.run(["adb", "-s", serial, "shell", "input", "swipe", "500", "1500", "500", "500", "200"], capture_output=True, timeout=5)
            time.sleep(0.8)
            # Locksettings overrides
            subprocess.run(["adb", "-s", serial, "shell", "locksettings", "set-disabled", "true"], capture_output=True, timeout=5)
            subprocess.run(["adb", "-s", serial, "shell", "locksettings", "clear"], capture_output=True, timeout=5)
            # Go Home
            subprocess.run(["adb", "-s", serial, "shell", "input", "keyevent", "3"], capture_output=True, timeout=5)
            time.sleep(0.5)
            # Disconnect
            subprocess.run(["adb", "disconnect", serial], capture_output=True, timeout=5)
            return True
    except Exception:
        pass
    return False


