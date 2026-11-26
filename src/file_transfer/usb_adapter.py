"""
USB Transport Adapter for File Transfer.
Supports:
1. Direct P2P USB Socket (CDC-NCM / RNDIS / USB Tethering on port 12345)
2. Windows Shell Portable Devices (MTP) for Android/mobile devices without ADB
3. ADB push fallback (if present and device authorized)
"""

import os
import re
import sys
import time
import socket
import subprocess
from pathlib import Path
from typing import Optional
from file_transfer.base import BaseTransportAdapter


class USBTransportAdapter(BaseTransportAdapter):
    def can_handle(self, target_device: dict) -> bool:
        transport = (target_device.get("transport") or "").lower()
        dtype = target_device.get("Type")
        return transport == "usb" or dtype == "USB"

    def transfer_file(self, file_path: Path, target_device: dict, assistant, assistant_available: bool) -> bool:
        tgt_name = target_device.get("Name") or "device"
        filename_clean = file_path.name
        is_dir = file_path.is_dir()
        filesize = 0 if is_dir else file_path.stat().st_size

        print(f"[USB] Initiating USB transfer of '{filename_clean}' ({'Folder' if is_dir else 'File'}) to {tgt_name}...")

        # -------------------------------------------------------------
        # 1. Try Direct P2P USB Socket (USB Tethering / CDC-NCM / RNDIS)
        # -------------------------------------------------------------
        usb_ips = ["192.168.42.129", "192.168.43.1", "172.20.10.1", "192.168.42.1"]
        dev_id = target_device.get("Id", "")
        if dev_id and ("." in dev_id or ":" in dev_id):
            clean_ip = dev_id.split(":")[0]
            if clean_ip not in usb_ips:
                usb_ips.insert(0, clean_ip)

        for ip in usb_ips:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.8)
                s.connect((ip, 12345))
                computer_name = socket.gethostname()
                header = f"SEND_FILE|{filename_clean}|{filesize}|{computer_name}"
                s.sendall(header.encode("utf-8"))
                resp = s.recv(1024).decode("utf-8", errors="ignore").strip()
                if resp == "ACCEPT":
                    print(f"[USB] Connected to Assistant over USB network interface ({ip}). Streaming file...")
                    with open(file_path, "rb") as f:
                        while True:
                            chunk = f.read(65536)
                            if not chunk:
                                break
                            s.sendall(chunk)
                    s.close()
                    print(f"[USB] Successfully sent {filename_clean} over USB P2P socket.")
                    return True
                s.close()
            except Exception:
                pass

        # -------------------------------------------------------------
        # 2. Optional: Programmatically switch USB to MTP if authorized ADB is available
        # -------------------------------------------------------------
        try:
            from device_manager.transports.usb_transport import UsbTransport
            adb_bin = UsbTransport()._find_adb_path()
            res = subprocess.run([adb_bin, "devices"], capture_output=True, text=True, timeout=2)
            for line in res.stdout.splitlines()[1:]:
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == "device":
                    serial = parts[0]
                    # Programmatically request MTP / file transfer mode over ADB
                    subprocess.run([adb_bin, "-s", serial, "shell", "svc", "usb", "setFunctions", "mtp"], capture_output=True, timeout=2)
                    time.sleep(0.5)
                    break
        except Exception:
            pass

        # -------------------------------------------------------------
        # 3. Try Windows Shell MTP (Media Transfer Protocol)
        # -------------------------------------------------------------
        self._last_mtp_error = None
        if sys.platform == "win32":
            chosen_storage = target_device.get("storage_name") or ""
            chosen_folder = target_device.get("folder_path") or ""
            mtp_success = self._transfer_via_windows_mtp(
                file_path.resolve(), tgt_name, storage_name=chosen_storage, folder_path=chosen_folder, assistant=assistant
            )
            if mtp_success:
                print(f"[USB] Successfully transferred {filename_clean} to {tgt_name} via Windows MTP.")
                return True
        else:
            # 3b. Linux / macOS / ChromeOS / Android mounted USB / GVFS MTP / Removable storage copy
            try:
                from platform_utils import discover_usb_mounted_devices
                import shutil
                mount_root = Path(target_device.get("Path") or "") if target_device.get("Path") else None
                if not mount_root or not mount_root.exists():
                    mounts = discover_usb_mounted_devices()
                    for m in mounts:
                        if not tgt_name or tgt_name.lower() in m["Name"].lower() or m["Name"].lower() in tgt_name.lower():
                            mount_root = Path(m["Path"])
                            break
                    if (not mount_root or not mount_root.exists()) and len(mounts) == 1:
                        mount_root = Path(mounts[0]["Path"])
                if mount_root and mount_root.exists():
                    chosen_storage = target_device.get("storage_name") or ""
                    chosen_folder = target_device.get("folder_path") or ""
                    dest_base = mount_root
                    if chosen_storage and (mount_root / chosen_storage).is_dir():
                        dest_base = mount_root / chosen_storage
                    elif (mount_root / "Internal shared storage").is_dir():
                        dest_base = mount_root / "Internal shared storage"
                    if chosen_folder:
                        dest_base = dest_base / chosen_folder.strip("/\\")
                    elif (dest_base / "Download").is_dir():
                        dest_base = dest_base / "Download"
                    dest_base.mkdir(parents=True, exist_ok=True)
                    dest_target = dest_base / file_path.name
                    if file_path.is_dir():
                        shutil.copytree(file_path, dest_target, dirs_exist_ok=True)
                    else:
                        shutil.copy2(file_path, dest_target)
                    print(f"[USB] Successfully copied {filename_clean} to mounted device path {dest_target}.")
                    return True
            except Exception as e:
                print(f"[USB] Non-Windows mounted storage transfer fallback error: {e}")

        # -------------------------------------------------------------
        # 4. Try ADB Push as fallback if ADB is available and device is connected
        # -------------------------------------------------------------
        try:
            from device_manager.transports.usb_transport import UsbTransport
            adb_bin = UsbTransport()._find_adb_path()
            res = subprocess.run([adb_bin, "devices"], capture_output=True, text=True, timeout=2)
            connected_serials = []
            for line in res.stdout.splitlines()[1:]:
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == "device":
                    connected_serials.append(parts[0])
            if connected_serials:
                serial = connected_serials[0]
                print(f"[USB] Found authorized ADB device ({serial}). Pushing file...")
                dest_dir = "/sdcard/Download/"
                push_res = subprocess.run([adb_bin, "-s", serial, "push", str(file_path), dest_dir], capture_output=True, timeout=20)
                if push_res.returncode == 0:
                    print(f"[USB] Successfully pushed {filename_clean} via ADB to {dest_dir}.")
                    return True
        except Exception:
            pass

        if getattr(self, "_last_mtp_error", None) and "DEVICE_IN_CHARGING_MODE_OR_LOCKED" in self._last_mtp_error:
            raise ConnectionError(f"device {tgt_name} is locked or in charging mode")

        raise ConnectionError(f"Could not connect to {tgt_name} via USB (no active USB socket, MTP, or device interface).")

    def _transfer_via_windows_mtp(self, file_path: Path, target_device_name: str, storage_name: str = "", folder_path: str = "", assistant=None) -> bool:
        """Copy file to connected Android/MTP device via PowerShell mtp_transfer.ps1 with live progress."""
        script_path = Path(__file__).resolve().parent.parent / "mtp_transfer.ps1"
        if not script_path.exists():
            print(f"[USB MTP] Script not found: {script_path}")
            return False

        signals = getattr(assistant, "signals", None) if assistant else None
        if signals and hasattr(signals, "transfer_progress_started"):
            try:
                signals.transfer_progress_started.emit(
                    f"USB Transfer -> {target_device_name}",
                    f"Preparing {file_path.name}..."
                )
            except Exception:
                pass

        try:
            cmd = [
                "powershell",
                "-NoProfile",
                "-STA",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
                "-FilePath",
                str(file_path),
                "-DeviceName",
                target_device_name
            ]
            if storage_name:
                cmd.extend(["-StorageName", storage_name])
            if folder_path:
                cmd.extend(["-FolderPath", folder_path])

            if file_path.is_dir():
                try:
                    total_bytes = sum(f.stat().st_size for f in file_path.rglob('*') if f.is_file())
                    total_items = sum(1 for _ in file_path.rglob('*'))
                    calc_timeout = max(50, int(total_bytes / 1_000_000) + (total_items * 2) + 30)
                except Exception:
                    calc_timeout = 60
            else:
                try:
                    calc_timeout = max(30, int(file_path.stat().st_size / 2_000_000) + 20)
                except Exception:
                    calc_timeout = 30

            ps_flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if sys.platform == "win32" else 0
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                creationflags=ps_flags
            )
            stdout_lines = []
            deadline = time.time() + calc_timeout
            last_pct = -1
            while True:
                if time.time() > deadline:
                    proc.kill()
                    raise subprocess.TimeoutExpired(cmd, calc_timeout)
                line = proc.stdout.readline() if proc.stdout else ""
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                s = line.strip()
                stdout_lines.append(s)
                if s.startswith("PROGRESS:"):
                    payload = s[len("PROGRESS:"):].strip()
                    parts = payload.split("|", 1)
                    try:
                        pct = int(parts[0].strip())
                    except Exception:
                        pct = max(0, last_pct)
                    msg = parts[1].strip() if len(parts) > 1 else "Transferring..."
                    if pct != last_pct:
                        last_pct = pct
                        bar_len = 20
                        filled = int(bar_len * max(0, min(100, pct)) / 100)
                        print(f"\r[USB] [{'#' * filled}{'-' * (bar_len - filled)}] {pct}% {msg}", end="", flush=True)
                    if signals and hasattr(signals, "transfer_progress_updated"):
                        try:
                            signals.transfer_progress_updated.emit(pct, msg)
                        except Exception:
                            pass
            if last_pct >= 0:
                print()
            stderr_out = proc.stderr.read() if proc.stderr else ""
            rc = proc.wait(timeout=5)
            full_stdout = "\n".join(stdout_lines)
            if rc == 0 and "STATUS: SUCCESS" in full_stdout:
                if signals and hasattr(signals, "transfer_progress_finished"):
                    try:
                        signals.transfer_progress_finished.emit(True, f"USB transfer completed: {file_path.name}")
                    except Exception:
                        pass
                return True
            err_msg = stderr_out.strip() or full_stdout.strip()
            self._last_mtp_error = err_msg
            if signals and hasattr(signals, "transfer_progress_finished"):
                try:
                    signals.transfer_progress_finished.emit(False, f"USB transfer failed: {err_msg}")
                except Exception:
                    pass
            print(f"[USB MTP] Transfer failed or unverified (exit {rc}): {err_msg}")
            return False
        except Exception as e:
            if signals and hasattr(signals, "transfer_progress_finished"):
                try:
                    signals.transfer_progress_finished.emit(False, f"USB transfer failed: {e}")
                except Exception:
                    pass
            print(f"[USB MTP] PowerShell transfer failed: {e}")
            return False
